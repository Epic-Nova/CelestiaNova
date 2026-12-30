package main

import (
	"bytes"
	"fmt"
	"io"
	"os"

	"github.com/coredns/coredns/core/dnsserver"
	"github.com/coredns/coredns/coremain"
	"github.com/coredns/coredns/plugin"

	// Restrict the custom server to the plugins used by the orchestrator.
	_ "github.com/coredns/coredns/plugin/bind"
	_ "github.com/coredns/coredns/plugin/cache"
	_ "github.com/coredns/coredns/plugin/errors"
	_ "github.com/coredns/coredns/plugin/file"
	_ "github.com/coredns/coredns/plugin/health"
	_ "github.com/coredns/coredns/plugin/metrics"
	_ "github.com/coredns/coredns/plugin/ready"
	_ "github.com/coredns/coredns/plugin/reload"
	_ "github.com/coredns/coredns/plugin/template"
	_ "github.com/coredns/coredns/plugin/timeouts"
	_ "github.com/coredns/coredns/plugin/tls"
	_ "github.com/coredns/rrl/plugins/rrl"
	_ "github.com/dragoangel/coredns-redis-cache-plugin"
)

const redisFile = "/run/secrets/redis-password"

func loadCredentials() error {
	// CoreDNS expands the placeholder in memory at parse time. Never pass the
	// value through Compose, command arguments, a shell, or a generated file.
	if err := os.Unsetenv("CELESTIA_DNS_REDIS_PASSWORD"); err != nil {
		return err
	}
	file, err := os.Open(redisFile)
	if err == nil {
		defer file.Close()
		input, err := io.ReadAll(io.LimitReader(file, 515))
		if err != nil {
			return err
		}
		value := bytes.TrimSuffix(bytes.TrimSuffix(input, []byte("\n")), []byte("\r"))
		if len(value) < 16 || len(value) > 512 {
			return fmt.Errorf("invalid redis-password length")
		}
		for _, b := range value {
			if b < 33 || b > 126 || bytes.IndexByte([]byte("\\\"$#{}"), b) != -1 {
				return fmt.Errorf("unsafe redis-password character")
			}
		}
		if err := os.Setenv("CELESTIA_DNS_REDIS_PASSWORD", string(value)); err != nil {
			return err
		}
	} else if !os.IsNotExist(err) {
		return err
	}
	return nil
}

func main() {
	if err := loadCredentials(); err != nil {
		fmt.Fprintln(os.Stderr, "CoreDNS credential setup failed.", err)
		os.Exit(1)
	}
	if len(os.Args) > 1 && os.Args[1] == "catalog" {
		if catalog(os.Args[2:]) != nil {
			fmt.Fprintln(os.Stderr, pgError)
			os.Exit(1)
		}
		return
	}
	if len(os.Args) > 1 && os.Args[1] == "snapshot" {
		if err := snapshot(os.Args[2:]); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		return
	}
	// Enforce limits on both cache hits and authoritative file replies.
	plugin.Register("nova_geo", setupGeo)
	dnsserver.Directives = append([]string{"rrl", "nova_geo"}, dnsserver.Directives...)
	plugin.Register("nova_postgres", setupPostgres)
	dnsserver.Directives = append(dnsserver.Directives, "nova_postgres")
	coremain.Run()
}
