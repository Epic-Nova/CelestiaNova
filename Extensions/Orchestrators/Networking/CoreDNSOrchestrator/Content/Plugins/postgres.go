package main

import (
	"bytes"
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"net/netip"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"github.com/coredns/caddy"
	"github.com/coredns/coredns/core/dnsserver"
	"github.com/coredns/coredns/plugin"
	"github.com/coredns/coredns/plugin/file"
	"github.com/lib/pq"
	"github.com/miekg/dns"
)

var pgDir = "/run/secrets/"

var pgError = errors.New("DNS PostgreSQL operation failed; verify tunnel, credentials and generation")
var clusterName = regexp.MustCompile("^[a-z0-9]{1,24}$")

type pgEndpoint struct {
	Namespace string
	Host      string
	Address   string
	Port      uint16
}

// Fix the TCP destination independently of the name checked by TLS. This also
// avoids resolving the DNS database through the server that's starting up.
func postgres(access string) (*sql.DB, error) {
	if access == "reader" && os.Getenv("CELESTIA_OWNER_DB") == "1" {
		for name, value := range map[string]string{
			"PGHOST": "172.30.240.1", "PGPORT": "5432", "PGDATABASE": "nova_dns",
			"PGUSER": "nova_dns_reader", "PGSSLMODE": "verify-full",
			"PGSSLROOTCERT": "/run/celestia/db-ca.crt",
		} {
			if os.Getenv(name) != value {
				return nil, pgError
			}
		}
		if len(os.Getenv("PGPASSWORD")) < 32 {
			return nil, pgError
		}
		return openPool("host=172.30.240.1 port=5432 dbname=nova_dns user=nova_dns_reader sslmode=verify-full sslrootcert=/run/celestia/db-ca.crt connect_timeout=2")
	}
	var cfg pgEndpoint
	raw, err := os.ReadFile(pgDir + "postgres.json")
	if err != nil || json.Unmarshal(raw, &cfg) != nil || !clusterName.MatchString(cfg.Namespace) || cfg.Port == 0 ||
		cfg.Host == "" || strings.ContainsAny(cfg.Host, ":/@?, \t\r\n") {
		return nil, pgError
	}
	addr, err := netip.ParseAddr(cfg.Address)
	if err != nil || !addr.Is4() || (!addr.IsLoopback() && cfg.Address != "10.76.20.1") {
		return nil, pgError
	}
	password, err := os.ReadFile(pgDir + "postgres-password")
	if err != nil || len(password) < 16 || len(password) > 512 {
		return nil, pgError
	}
	database := "nova_dns_" + cfg.Namespace
	u := url.URL{Scheme: "postgres", Host: cfg.Host + ":" + strconv.Itoa(int(cfg.Port)), Path: "/" + database,
		User: url.UserPassword(database+"_"+access, string(password))}
	q := u.Query()
	q.Set("hostaddr", cfg.Address)
	q.Set("sslmode", "verify-full")
	q.Set("sslrootcert", pgDir+"postgres-ca.pem")
	q.Set("connect_timeout", "2")
	q.Set("application_name", "celestia-dns-"+access)
	u.RawQuery = q.Encode()
	return openPool(u.String())
}

func openPool(dsn string) (*sql.DB, error) {
	connector, err := pq.NewConnector(dsn)
	if err != nil {
		return nil, pgError
	}
	db := sql.OpenDB(connector)
	db.SetMaxOpenConns(8)
	db.SetMaxIdleConns(4)
	db.SetConnMaxLifetime(10 * time.Minute)
	return db, nil
}

// One statement replaces both the editable plan and the wire representation.
// The database arbitrates competing publishers, even across primary failover.
func catalog(args []string) error {
	if len(args) != 1 || (args[0] != "publish" && args[0] != "read") {
		return pgError
	}
	access := "reader"
	if args[0] == "publish" {
		access = "writer"
	}
	db, err := postgres(access)
	if err != nil {
		return err
	}
	defer db.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	var rev int64
	if access == "writer" {
		var payload struct {
			Revision int64
			Zones    json.RawMessage
			Rendered map[string]string
		}
		raw, err := os.ReadFile(snapshotPath)
		if err != nil || len(raw) > 4<<20 || json.Unmarshal(raw, &payload) != nil || payload.Revision <= 0 ||
			payload.Revision > 2147483646 || payload.Rendered == nil {
			return pgError
		}
		for name, zone := range payload.Rendered {
			if _, err = loadZone(name, zone, payload.Revision); err != nil {
				return pgError
			}
		}
		rendered, err := json.Marshal(payload.Rendered)
		if err != nil {
			return pgError
		}
		err = db.QueryRowContext(ctx, `UPDATE dns.catalog SET revision=revision+1, zones=$1::jsonb, rendered=$2::jsonb
    WHERE singleton AND revision=$3 RETURNING revision`, string(payload.Zones), string(rendered), payload.Revision-1).Scan(&rev)
		if err != nil || rev != payload.Revision {
			return pgError
		}
	} else {
		var zones json.RawMessage
		if err = db.QueryRowContext(ctx, "SELECT revision,zones FROM dns.catalog WHERE singleton").Scan(&rev, &zones); err != nil {
			return pgError
		}
		data, err := json.Marshal(map[string]any{"revision": rev, "zones": zones})
		if err != nil || len(data) > maxSnapshot || receive(string(data)) != nil {
			return pgError
		}
	}
	_, err = fmt.Printf("{\"revision\":%d}\n", rev)
	return err
}

type databaseZone struct {
	db     *sql.DB
	origin string
	policy *geo
	parsed atomic.Pointer[file.Zone]
}
type poolKey struct{}

func setupPostgres(c *caddy.Controller) error {
	if !c.Next() || !c.NextArg() {
		return c.ArgErr()
	}
	config := dnsserver.GetConfig(c)
	policy, _ := c.Get(geoConfigKey{config}).(*geo)
	zone := &databaseZone{origin: c.Val(), policy: policy}
	if c.NextArg() && (c.Val() != "geo" || policy == nil || c.NextArg()) {
		return c.ArgErr()
	}
	if c.Next() {
		return c.ArgErr()
	}
	db, _ := c.Get(poolKey{}).(*sql.DB)
	if db == nil {
		var err error
		db, err = postgres("reader")
		if err != nil {
			return err
		}
		c.Set(poolKey{}, db)
		c.OnShutdown(db.Close)
	}
	zone.db = db
	config.AddPlugin(func(plugin.Handler) plugin.Handler { return zone })
	return nil
}

// Compare the policy by value, independent of JSONB ordering. The catalog can
// advance ahead of a replica's Corefile. Never serve a new RRset through an
// old filter, or through an unfiltered block, even for the first publication.
func (p *databaseZone) policyMatches(raw []byte) bool {
	g := p.policy
	if g == nil {
		return string(raw) == "null"
	}
	var policy struct {
		TTL       uint32
		Names     []string
		Prefixes  map[string]string
		Endpoints []struct{ Node, Region, Address string }
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.DisallowUnknownFields()
	if decoder.Decode(&policy) != nil || policy.TTL != g.ttl || len(policy.Names) != len(g.names) ||
		len(policy.Prefixes) != len(g.prefixes) || len(policy.Endpoints) != len(g.endpoints) {
		return false
	}
	names := make(map[string]bool)
	for _, owner := range policy.Names {
		fqdn := dns.Fqdn(p.origin)
		if owner != "@" {
			fqdn = owner + "." + fqdn
		}
		if !g.names[fqdn] || names[fqdn] {
			return false
		}
		names[fqdn] = true
	}
	for prefix, region := range g.prefixes {
		if policy.Prefixes[prefix.String()] != region {
			return false
		}
	}
	seen := make(map[netip.Addr]bool)
	for _, endpoint := range policy.Endpoints {
		ip, err := netip.ParseAddr(endpoint.Address)
		entry, ok := g.endpoints[ip]
		if err != nil || !ok || seen[ip] || entry != (edge{endpoint.Node, endpoint.Region}) {
			return false
		}
		seen[ip] = true
	}
	return true
}

// Parse only the in-database zone. miekg/dns disables $INCLUDE by default.
func loadZone(name, text string, rev int64) (*file.Zone, error) {
	origin := dns.Fqdn(name)
	z := file.NewZone(origin, "")
	parser := dns.NewZoneParser(strings.NewReader(text), origin, "")
	for rr, ok := parser.Next(); ok; rr, ok = parser.Next() {
		if !dns.IsSubDomain(origin, rr.Header().Name) {
			return nil, pgError
		}
		if soa, ok := rr.(*dns.SOA); ok && (z.SOA != nil || !strings.EqualFold(soa.Hdr.Name, origin) || int64(soa.Serial) != rev) {
			return nil, pgError
		}
		if err := z.Insert(rr); err != nil {
			return nil, pgError
		}
	}
	if parser.Err() != nil || z.SOA == nil || len(z.NS) == 0 {
		return nil, pgError
	}
	return z, nil
}

func (p *databaseZone) Name() string { return "nova_postgres" }
func (p *databaseZone) ServeDNS(ctx context.Context, w dns.ResponseWriter, r *dns.Msg) (int, error) {
	if len(r.Question) != 1 || r.Opcode != dns.OpcodeQuery || r.Question[0].Qtype == dns.TypeAXFR || r.Question[0].Qtype == dns.TypeIXFR {
		return dns.RcodeRefused, nil
	}
	// Redis is upstream in the plugin chain. A parsed tree may only be reused
	// after PostgreSQL has confirmed its generation for this specific miss.
	z := p.parsed.Load()
	var previous int64 = -1
	if z != nil {
		previous = int64(z.SOA.Serial)
	}
	ctx, cancel := context.WithTimeout(ctx, 1500*time.Millisecond)
	defer cancel()
	var rev int64
	var wire, policy []byte
	// One statement, one snapshot. On ordinary misses with unchanged generation
	// both CASEs take the cheap branch, without expanding the JSONB catalog.
	err := p.db.QueryRowContext(ctx, `SELECT revision, CASE WHEN revision=$1 THEN '' ELSE rendered->>$2 END,
    CASE WHEN revision=$1 THEN '' ELSE
        (SELECT COALESCE(z->'geoDNS', 'null'::jsonb)::text FROM jsonb_array_elements(zones) z
         WHERE lower(rtrim(z->>'name','.'))=$2)
    END FROM dns.catalog WHERE singleton`, previous, p.origin).Scan(&rev, &wire, &policy)
	if err != nil || rev < previous || rev <= 0 {
		return dns.RcodeServerFailure, pgError
	}
	if rev != previous {
		if len(bytes.TrimSpace(wire)) == 0 {
			return dns.RcodeRefused, nil
		}
		if !p.policyMatches(policy) {
			return dns.RcodeServerFailure, pgError
		}
		next, err := loadZone(p.origin, string(wire), rev)
		if err != nil {
			return dns.RcodeServerFailure, pgError
		}
		p.parsed.CompareAndSwap(z, next)
		z = next
	}
	fqdn := dns.Fqdn(p.origin)
	backend := file.File{Zones: file.Zones{Names: []string{fqdn}, Z: map[string]*file.Zone{fqdn: z}}}
	return backend.ServeDNS(ctx, w, r)
}
