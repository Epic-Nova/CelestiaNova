package main

import (
	"context"
	"encoding/json"
	"net"
	"net/netip"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"github.com/coredns/caddy"
	"github.com/coredns/coredns/core/dnsserver"
	"github.com/coredns/coredns/plugin"
	"github.com/miekg/dns"
)

var healthDir = "/run/celestia-dns-edge"

var geoLabel = regexp.MustCompile("^[a-z0-9][a-z0-9-]{0,31}$")

type edge struct{ node, region string }
type healthLease struct {
	Schema  int    `json:"schema_version"`
	Region  string `json:"region"`
	Node    string `json:"node"`
	Address string `json:"address"`
	Healthy bool   `json:"healthy"`
	Checked int64  `json:"checked_at"`
	Expires int64  `json:"expires_at"`
}

type liveSet map[netip.Addr]int64
type geo struct {
	next      plugin.Handler
	ttl       uint32
	names     map[string]bool
	endpoints map[netip.Addr]edge
	prefixes  map[netip.Prefix]string
	live      atomic.Pointer[liveSet]
}

func (g *geo) Name() string { return "nova_geo" }

func parseGeo(c *caddy.Controller) (*geo, error) {
	g := &geo{names: make(map[string]bool), endpoints: make(map[netip.Addr]edge), prefixes: make(map[netip.Prefix]string)}
	nodes, regions := map[string]bool{}, map[string]bool{}
	if !c.Next() || len(c.RemainingArgs()) != 0 {
		return nil, c.ArgErr()
	}
	for c.NextBlock() {
		key := c.Val()
		args := c.RemainingArgs()
		switch key {
		case "name":
			if len(args) != 1 || !dns.IsFqdn(args[0]) || len(g.names) >= 32 {
				return nil, c.ArgErr()
			}
			name := strings.ToLower(args[0])
			if _, ok := dns.IsDomainName(name); !ok || g.names[name] {
				return nil, c.ArgErr()
			}
			g.names[name] = true
		case "ttl":
			if len(args) != 1 || g.ttl != 0 {
				return nil, c.ArgErr()
			}
			ttl, err := strconv.ParseUint(args[0], 10, 32)
			if err != nil || ttl < 1 || ttl > 60 {
				return nil, c.ArgErr()
			}
			g.ttl = uint32(ttl)
		case "endpoint":
			if len(args) != 3 || !geoLabel.MatchString(args[0]) || !geoLabel.MatchString(args[1]) || nodes[args[0]] || len(nodes) >= 64 {
				return nil, c.ArgErr()
			}
			ip, err := netip.ParseAddr(args[2])
			if err != nil || ip.Zone() != "" || ip.Is4In6() || ip.String() != args[2] || g.endpoints[ip].node != "" {
				return nil, c.ArgErr()
			}
			nodes[args[0]] = true
			regions[args[1]] = true
			g.endpoints[ip] = edge{args[0], args[1]}
		case "prefix":
			if len(args) != 2 || len(g.prefixes) >= 4096 || !geoLabel.MatchString(args[1]) {
				return nil, c.ArgErr()
			}
			p, err := netip.ParsePrefix(args[0])
			if err != nil || p.Masked() != p || p.Addr().Is4In6() || g.prefixes[p] != "" {
				return nil, c.ArgErr()
			}
			g.prefixes[p] = args[1]
		default:
			return nil, c.ArgErr()
		}
	}
	if c.Next() || len(g.names) == 0 || len(g.prefixes) == 0 || g.ttl == 0 {
		return nil, c.ArgErr()
	}
	for _, region := range g.prefixes {
		if !regions[region] {
			return nil, c.ArgErr()
		}
	}
	return g, nil
}

// A single Caddy instance can serve many zones and both plain DNS and DoT.
// The PostgreSQL reader must see only its own block's installed policy.
type geoConfigKey struct{ config *dnsserver.Config }

func setupGeo(c *caddy.Controller) error {
	g, err := parseGeo(c)
	if err != nil {
		return plugin.Error("nova_geo", err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	c.OnStartup(func() error {
		g.refresh(healthDir, time.Now().Unix())
		go func() {
			ticker := time.NewTicker(time.Second)
			defer ticker.Stop()
			for {
				select {
				case <-ctx.Done():
					return
				case <-ticker.C:
					g.refresh(healthDir, time.Now().Unix())
				}
			}
		}()
		return nil
	})
	c.OnShutdown(func() error { cancel(); return nil })
	config := dnsserver.GetConfig(c)
	c.Set(geoConfigKey{config}, g)
	config.AddPlugin(func(next plugin.Handler) plugin.Handler { g.next = next; return g })
	return nil
}

// The lease producer verifies the SSH identity. Even an invalid or stale
// mirror cannot insert a new DNS destination. No disk reads on the query path.
func (g *geo) refresh(dir string, now int64) {
	active := make(liveSet)
	for addr, ep := range g.endpoints {
		path := filepath.Join(dir, ep.node+".json")
		info, err := os.Lstat(path)
		if err != nil || !info.Mode().IsRegular() || info.Size() > 4096 || info.Mode().Perm()&0022 != 0 {
			continue
		}
		raw, err := os.ReadFile(path)
		var lease healthLease
		if err == nil && len(raw) <= 4096 && json.Unmarshal(raw, &lease) == nil && lease.Healthy && lease.Schema == 1 &&
			lease.Node == ep.node && lease.Region == ep.region && lease.Address == addr.String() &&
			lease.Checked <= now && lease.Expires > now && lease.Expires-lease.Checked == 6 {
			active[addr] = lease.Expires
		}
	}
	g.live.Store(&active)
}

// Only the recursive resolver's network address is trusted. Client-subnet
// options are deliberately ignored, including on an otherwise valid cache hit.
func (g *geo) region(remote net.Addr) string {
	if remote == nil {
		return ""
	}
	host, _, err := net.SplitHostPort(remote.String())
	if err != nil {
		return ""
	}
	ip, err := netip.ParseAddr(host)
	if err != nil {
		return ""
	}
	ip = ip.Unmap()
	for n := ip.BitLen(); n >= 0; n-- {
		if region := g.prefixes[netip.PrefixFrom(ip, n).Masked()]; region != "" {
			return region
		}
	}
	return ""
}

type geoWriter struct {
	dns.ResponseWriter
	g *geo
}

func (g *geo) ServeDNS(ctx context.Context, w dns.ResponseWriter, r *dns.Msg) (int, error) {
	if len(r.Question) != 1 || r.Question[0].Qtype == dns.TypeAXFR || r.Question[0].Qtype == dns.TypeIXFR {
		return dns.RcodeRefused, nil
	}
	return plugin.NextOrFailure(g.Name(), g.next, ctx, &geoWriter{w, g}, r)
}

func address(rr dns.RR) netip.Addr {
	var raw net.IP
	switch v := rr.(type) {
	case *dns.A:
		raw = v.A.To4()
	case *dns.AAAA:
		raw = v.AAAA.To16()
	}
	ip, _ := netip.AddrFromSlice(raw)
	return ip
}

func (w *geoWriter) WriteMsg(m *dns.Msg) error {
	if m.Rcode != dns.RcodeSuccess {
		return w.ResponseWriter.WriteMsg(m)
	}
	g := w.g
	type key struct {
		name string
		kind uint16
	}
	type choices struct {
		local, remote bool
		ttl           uint32
	}
	ready := g.live.Load()
	now := time.Now().Unix()
	var region string
	picks := map[key]choices{}
	signed := m.AuthenticatedData || m.IsTsig() != nil
	for _, section := range [][]dns.RR{m.Answer, m.Ns, m.Extra} {
		for _, rr := range section {
			h := rr.Header()
			k := key{strings.ToLower(h.Name), h.Rrtype}
			if !g.names[k.name] {
				continue
			}
			if sig, ok := rr.(*dns.RRSIG); ok && (sig.TypeCovered == dns.TypeA || sig.TypeCovered == dns.TypeAAAA) {
				signed = true
			}
			if h.Rrtype != dns.TypeA && h.Rrtype != dns.TypeAAAA {
				continue
			}
			if len(picks) == 0 {
				region = g.region(w.RemoteAddr())
			}
			p := picks[k]
			ip := address(rr)
			if ready != nil && (*ready)[ip] > now {
				// RFC 2181: one conservative TTL for the entire owner/type.
				if !p.local && !p.remote {
					p.ttl = g.ttl
				}
				p.ttl = min(p.ttl, h.Ttl, uint32((*ready)[ip]-now))
				if g.endpoints[ip].region == region {
					p.local = true
				} else {
					p.remote = true
				}
			}
			picks[k] = p
		}
	}
	if len(picks) == 0 {
		return w.ResponseWriter.WriteMsg(m)
	}
	// Always copy. The inner Redis writer can still be serializing the
	// unfiltered answer, and a cached answer can serve multiple regions.
	out := m.Copy()
	filter := func(section []dns.RR, required bool) ([]dns.RR, bool) {
		keep := section[:0]
		for _, rr := range section {
			h := rr.Header()
			if p, ok := picks[key{strings.ToLower(h.Name), h.Rrtype}]; ok {
				if required && !p.local && !p.remote {
					return nil, false
				}
				ip := address(rr)
				if ready == nil || (*ready)[ip] <= now || (p.local && g.endpoints[ip].region != region) {
					continue
				}
				h.Ttl = p.ttl
			}
			keep = append(keep, rr)
		}
		return keep, true
	}
	var ok bool
	out.Answer, ok = filter(out.Answer, true)
	out.Ns, _ = filter(out.Ns, false)
	out.Extra, _ = filter(out.Extra, false)
	if !ok || signed {
		out.Rcode = dns.RcodeServerFailure
		out.AuthenticatedData = false
		out.Answer, out.Ns, out.Extra = nil, nil, nil
	}
	return w.ResponseWriter.WriteMsg(out)
}

func (w *geoWriter) Write(buf []byte) (int, error) {
	var m dns.Msg
	if err := m.Unpack(buf); err != nil {
		return 0, err
	}
	if err := w.WriteMsg(&m); err != nil {
		return 0, err
	}
	return len(buf), nil
}
