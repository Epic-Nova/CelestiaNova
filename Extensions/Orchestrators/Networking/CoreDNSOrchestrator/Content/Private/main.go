package main

import (
	"github.com/coredns/coredns/core/dnsserver"
	"github.com/coredns/coredns/coremain"
	_ "github.com/coredns/coredns/plugin/acl"
	_ "github.com/coredns/coredns/plugin/bind"
	_ "github.com/coredns/coredns/plugin/errors"
	_ "github.com/coredns/coredns/plugin/forward"
	_ "github.com/coredns/coredns/plugin/hosts"
	_ "github.com/kinjelom/coredns-recursor"
	_ "github.com/openshift/coredns-mdns/v4"
)

func main() {
	dnsserver.Directives = append(dnsserver.Directives, "mdns", "recursor")
	coremain.Run()
}
