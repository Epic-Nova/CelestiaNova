# Use Cloudflare now and migrate to CoreDNS later

Leave the existing Cloudflare delegation and DNSSEC settings in place. In the [VPN dashboard](https://dashboard.network.epicnova.net/network/control/?setup=dns), choose **Later** to defer migration. Cloudflare remains the live public editor. Dashboard zone edits go to the staged CoreDNS database. There is no automatic synchronization.

## Existing server

On your Mac connect WireGuard and insert your YubiKey. From the updated CelestiaNova checkout run

```sh
python3 Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/cloudflare_plan.py
```

This uses the existing pinned owner connection. It prints the installed application names and IPv4 from the server. It makes no DNS or server changes. It excludes the portal, mail and sites added after installation. Review each name against its own zone in Cloudflare. Do not import the console output as a zone file.

### Public web

Use **DNS only** and TTL 300 seconds. Replace conflicting CNAMEs and check for stale AAAA records. Publish IPv6 only when the service actually accepts it. Check existing production traffic before changing an address.

| Name in epicnova.net | Type | Target | When |
|---|---|---|---|
| auth.api | A | Server public IPv4 | Nova Login and Rust gateway |
| @ | A | Server public IPv4 | NovaVerse ready |
| docs | A | Server public IPv4 | Document Center ready |
| vpn | A | Server public IPv4 | Optional if WireGuard clients use this hostname |

Use the printed hostnames for any custom domains, portfolio and API applications. Add www or other aliases only after configuring their origin routes and certificates. Keep dashboard.network.epicnova.net at 10.77.240.1 in private VPN DNS or local hosts only. Keep databases, broker and KeyForge private.

Before switching any public name test the origin from outside the VPN with a normal public trust store. For example, with SERVER_IP set to the public IPv4, run

```sh
curl -Iv --resolve "auth.api.epicnova.net:443:$SERVER_IP" https://auth.api.epicnova.net/
```

Check TLS and the actual application endpoint separately. A gateway root may return 404. Install publicly trusted certificates on public listeners, for example via ACME DNS-01. A private KeyForge issuer alone will fail on ordinary visitor devices. Preserve internal trust for service connections during rotation. Cloudflare DNS only provides no TLS termination.

### Mail cutover

Keep existing MX records until Stalwart has the domain, users, signing, valid TLS, inbound and outbound TCP 25 and tested delivery. For the default mail host add a DNS-only A record for mlsrv1 pointing to the mail IPv4. Set the IP provider PTR to mlsrv1.epicnova.net and use the same SMTP greeting. At cutover use MX @ priority 10 targeting mlsrv1.epicnova.net. Publish the exact DKIM selector and TXT from Stalwart, one SPF TXT covering all sending services and a monitoring DMARC TXT at _dmarc starting with v=DMARC1; p=none. Include a monitored reporting address when available. Check mail delivery and authentication headers before enforcing rejection.

## Site publishing with the updated Primary and portal

The public records above work independently of the portal upgrade. A Git pull on the Mac alone does not upgrade running containers. For dashboard site verification deploy the updated Celestia Primary and portal via the release workflow. Do not repeat initial installation. For a fresh install configure dashboard_zones in private owner.json. For an existing installation merge the same zone property under zones in the server's /etc/celestia-owner/secrets/celestia/dashboard-owner.json and reload the updated Primary. Preserve file permissions, account, other zones, addresses and future nameservers. Back up the configuration first.

Add only this property to the relevant public zone policy, replacing both examples with the exact assigned pair in lowercase without trailing dots.

```json
"cloudflare_nameservers": ["alice.ns.cloudflare.com", "bob.ns.cloudflare.com"]
```

Keep nameservers set to the future CoreDNS hosts. The portal compares the observed NS set to the Cloudflare pair. For each new website manually publish the exact A and AAAA set from the site panel and its TXT challenge at _celestia.<hostname> in Cloudflare. Use DNS only. Proxied addresses fail the exact address check. Verify the origin route and TLS separately.

## Later cutover

1. Export Cloudflare records. Copy all live records including MX, DKIM, SPF, DMARC, CAA, verification TXT, subdelegations and changes made during staging. Recreate any provider-specific behavior before moving.
2. Run at least two independent authoritative servers. Check authoritative SOA, NS, serials and service answers on each over UDP and TCP 53. Register glue where needed. A single default host is insufficient.
3. Coordinate DNSSEC with the registrar. Avoid stale parent DS records. Keep Cloudflare serving during propagation. Change the registrar delegation only when ready.
4. Remove cloudflare_nameservers from the active policy and reload the Primary. Verify public delegation, DNSSEC, web, mail and challenges from independent resolvers. Site verification may pause during NS propagation. Retain the old zone and rollback settings through TTL expiry.

## Existing Epic Nova installation with the default mirai target

If the portal expects only mirai.epicnova.net, confirm your assigned nameservers in Cloudflare first. Run this from the Mac checkout with WireGuard connected. Replace the example pair with the assigned names.

```sh
python3 Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/repair_portal.py --cloudflare alice.ns.cloudflare.com bob.ns.cloudflare.com
```

The helper checks the observed delegation inside the Primary, updates its private zone policy and briefly restarts only that container. Reconnect and reload the dashboard. The legacy portal collapses the guide on a fresh matched session. The updated portal also remembers Later in this browser per zone and target.

Legacy builds share one nameserver list between verification and the zone editor. Pause CoreDNS editing on those builds. Run the same command after upgrading to separate the staged mirai target from the live pair. Use --restore-mirai instead of --cloudflare with the same pair to revert to the single original target. This changes no registrar records. Configure a second independent authoritative server before any real migration.
