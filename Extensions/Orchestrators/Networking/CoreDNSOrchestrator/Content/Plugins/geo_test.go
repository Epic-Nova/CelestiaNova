package main

import (
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/coredns/caddy"
	"github.com/miekg/dns"
)

const config = `nova_geo {
 ttl 10
 endpoint fra-a fra 192.0.2.10
 endpoint iad-a iad 198.51.100.10
 endpoint fra-v6 fra 2001:db8::1
 name gateway.example.
 prefix 127.0.0.0/8 fra
 prefix 127.0.0.2/32 iad
 prefix 2001:db8::/32 iad
}`

type writer struct {
	dns.ResponseWriter
	ip     string
	result *dns.Msg
}

func (w *writer) RemoteAddr() net.Addr      { return &net.TCPAddr{IP: net.ParseIP(w.ip), Port: 443} }
func (w *writer) WriteMsg(m *dns.Msg) error { w.result = m; return nil }

func TestGeo(t *testing.T) {
	g, err := parseGeo(caddy.NewTestController("dns", config))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	now := time.Now().Unix()
	for ip, ep := range g.endpoints {
		text := fmt.Sprintf(`{"schema_version":1,"node":%q,"region":%q,"address":%q,"healthy":true,"checked_at":%d,"expires_at":%d}`, ep.node, ep.region, ip.String(), now, now+6)
		if err := os.WriteFile(filepath.Join(dir, ep.node+".json"), []byte(text), 0600); err != nil {
			t.Fatal(err)
		}
	}
	g.refresh(dir, now)
	query := new(dns.Msg).SetQuestion("api.example.", dns.TypeA)
	response := new(dns.Msg).SetReply(query)
	for _, text := range []string{"api.example. 180 IN CNAME gateway.example.", "gateway.example. 60 IN A 192.0.2.10", "gateway.example. 2 IN A 198.51.100.10", "gateway.example. 60 IN A 192.0.2.66", "gateway.example. 60 IN AAAA 2001:db8::1"} {
		rr, err := dns.NewRR(text)
		if err != nil {
			t.Fatal(err)
		}
		response.Answer = append(response.Answer, rr)
	}
	original := response.String()
	check := func(ip, expected string) {
		t.Helper()
		capture := &writer{ip: ip}
		w := &geoWriter{capture, g}
		if err := w.WriteMsg(response); err != nil {
			t.Fatal(err)
		}
		var got []string
		var ttl uint32
		for _, rr := range capture.result.Answer {
			if addr := address(rr); addr.IsValid() {
				got = append(got, addr.String())
				if rr.Header().Rrtype == dns.TypeA {
					if ttl != 0 && ttl != rr.Header().Ttl {
						t.Fatal("inconsistent TTL")
					}
					ttl = rr.Header().Ttl
				}
				if rr.Header().Ttl > 6 {
					t.Fatal("TTL exceeds health lease")
				}
			}
		}
		if strings.Join(got, ",") != expected || (expected == "") != (capture.result.Rcode == dns.RcodeServerFailure) {
			t.Fatal(ip, expected, capture.result)
		}
		if original != response.String() {
			t.Fatal("mutated cached reply")
		}
	}
	check("127.0.0.1", "192.0.2.10,2001:db8::1")
	check("127.0.0.2", "198.51.100.10,2001:db8::1")
	check("2001:db8::2", "198.51.100.10,2001:db8::1")
	check("10.0.0.5", "192.0.2.10,198.51.100.10,2001:db8::1")
	if err := os.Rename(filepath.Join(dir, "fra-a.json"), filepath.Join(dir, "iad-a.json")); err != nil {
		t.Fatal(err)
	}
	g.refresh(dir, now)
	check("127.0.0.1", "")
	g.refresh(dir, now+6)
	if len(*g.live.Load()) != 0 {
		t.Fatal("stale leases")
	}
}
func TestInvalidGeo(t *testing.T) {
	for _, pair := range [][2]string{{"127.0.0.0/8", "127.0.0.1/8"}, {"127.0.0.2/32 iad", "127.0.0.2/32 unknown"}, {"iad-a", "../iad-a"}, {"ttl 10", "ttl 0"}, {"iad-a", "fra-a"}, {"ttl 10", "ttl 20\n ttl 20"}} {
		if _, err := parseGeo(caddy.NewTestController("dns", strings.Replace(config, pair[0], pair[1], 1))); err == nil {
			t.Fatal(pair)
		}
	}
}

func TestPostgresPolicyBarrier(t *testing.T) {
	const catalog = `{
		"names":["gateway","@"],"ttl":10,
		"prefixes":{"2001:db8::/32":"iad","127.0.0.2/32":"iad","127.0.0.0/8":"fra"},
		"endpoints":[
			{"node":"fra-v6","region":"fra","address":"2001:db8::1"},
			{"node":"iad-a","region":"iad","address":"198.51.100.10"},
			{"node":"fra-a","region":"fra","address":"192.0.2.10"}
		]} `
	zone := databaseZone{origin: "example"}
	if !zone.policyMatches([]byte("null")) || zone.policyMatches(nil) || zone.policyMatches([]byte(catalog)) {
		t.Fatal("unfiltered reader accepted missing zone or an active policy")
	}
	g, err := parseGeo(caddy.NewTestController("dns", strings.Replace(config, "name gateway.", "name example.\n name gateway.", 1)))
	if err != nil {
		t.Fatal(err)
	}
	zone.policy = g
	if !zone.policyMatches([]byte(catalog)) || zone.policyMatches([]byte("null")) {
		t.Fatal("filtered reader failed to match active policy or accepted removal")
	}
	for _, edit := range [][2]string{
		{"gateway", "other"}, {"gateway", "@"}, {`"ttl":10`, `"ttl":11`},
		{"127.0.0.0/8", "127.0.0.0/16"}, {"fra-v6", "iad-v6"}, {"2001:db8::1", "2001:db8::2"},
		{`"region":"fra"`, `"region":"iad"`}, {`"ttl":10`, `"ttl":10,"new":true`},
	} {
		if zone.policyMatches([]byte(strings.Replace(catalog, edit[0], edit[1], 1))) {
			t.Fatalf("reader accepted changed policy %v", edit)
		}
	}
}
