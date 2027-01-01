# Public DNS records on an Ubuntu owner

The **DNS** menu shows separate Cloudflare and CoreDNS resources. Cloudflare rows write to the active public zone. CoreDNS rows edit the independent PostgreSQL catalog, including the future SOA, NS and site records. Neither copies the other automatically. Changing registrar delegation, DNSSEC signing, firewall rules or Cloudflare account settings is outside these controls.

## Enable the broker

Connect the owner VPN and use the pinned owner workspace. Run from the InfrastructureBoot directory. Existing installations first need the updated Primary controls.

```sh
python3 scripts/upgrade_controls.py
```

If a dedicated broker is already installed, use `python3 scripts/enable_dns.py --upgrade` to retain the host token, allowed zones and current read/write policy. The public TLS token and a delegation entry by themselves do not establish this broker. For first enrollment follow the steps below.

The zone must be present in the dashboard policy, belong to a public network and have the exact active Cloudflare nameserver pair approved. For the standard epicnova.net deployment, if necessary, use `python3 scripts/repair_portal.py --cloudflare NS1 NS2` with the actual pair from the provider. This preserves the future CoreDNS delegation. A zone without `subdomains: true` permits only its apex.

Create a dedicated Cloudflare API token scoped to the listed zones, with **Zone Read** and **DNS Read** for inspection or **Zone Read** and **DNS Edit** for changes. Never use a Global API key or the TLS renewal token. Copy the zone ID from the Cloudflare zone overview. Replace the example ID and repeat `--zone` for every approved zone.

```sh
python3 scripts/enable_dns.py --zone epicnova.net=0123456789abcdef0123456789abcdef --read-only
```

Enter the token at the hidden prompt. The installer uses the pinned SSH connection and private standard input. It checks the owner, image, delegation and API inventory before installing the worker. First installation restarts the Primary and checks that the records can be listed through the dashboard socket. It makes no DNS writes. Read permission can be verified without making changes. The first actual edit also checks the provider's write permission.

For write access, or to replace the token, repeat the complete zone list with `--replace` and the desired permissions. Omitting `--read-only` enables edits. Reapply the explicit list after changing site grants or adding delegated child zones.

```sh
python3 scripts/enable_dns.py --replace --zone epicnova.net=0123456789abcdef0123456789abcdef
```

The root-only token and policy live under `/etc/celestia-owner/dns`. Systemd loads them into the isolated broker. Only the Primary UID can call the Unix socket. The broker checks the installation owner, network and explicit zone policy again. It excludes other configured child zones, the private portal, wildcard records covering those exclusions and ACME challenges. Provider-managed or unsupported formats appear read-only. For immediate suspension stop both units with `sudo systemctl disable --now celestia-owner-dns.socket` and `sudo systemctl stop celestia-owner-dns.service`, then revoke the token at Cloudflare.

## Review and apply

Open [Network management → DNS](https://dashboard.network.epicnova.net/network/control/dns/). Select the zone and provider, then use the type list, search and proxy filters. Expand a name for all its values and comments. **Managed by Cloudflare** shows locked provider rows and authority information, including assigned or observed NS and a seven-field SOA when observed. Unsupported values and inaccessible operations remain read-only. Private or out-of-scope records stay excluded.

Use **Add record** or **Edit** on the page. The editor expands the selected type into separate fields. For example, SRV has priority, weight, port and target. On CoreDNS, **Edit SOA** exposes the primary server, responsible mailbox, default TTL, refresh, retry, expiry and negative cache TTL. The serial follows the server revision. Review the inline preview before confirming. The table below describes how the field values appear in DNS text format. Use `@`, a relative owner name or the complete DNS name. Enter international names in ASCII Punycode. The editor keeps the record type fixed for replacements. Use `1` for automatic TTL or 60–86400 seconds. The proxy option applies to A, AAAA and CNAME and sets automatic TTL. Keep **DNS only** for hostnames requiring the actual address, including Nova Login and direct mail endpoints.

| Type | Owner | Example value |
| --- | --- | --- |
| A | www | 1.1.1.1 |
| MX | @ | 10 mail.example.org |
| TXT | @ | v=spf1 include:example.org -all |
| SRV | _sip._tcp | 10 5 5060 sip.example.org |
| CAA | @ | 0 issue letsencrypt.org |

Plain TXT values are quoted and split into DNS strings of up to 255 bytes. Existing quoted strings can be supplied explicitly. The dashboard request limit is 2048 bytes. Record values are limited to 1024 bytes and comments to 100 bytes. The broker supports 1024 combined zone and record rows. Records exceeding the editor's limits remain read-only.

Review the full name, target, proxy and TTL before confirmation. Views may be cached for 15 seconds. The one-use preview expires after 30 seconds. On confirmation, the broker re-reads the active zone and the complete record revision, makes one provider request, then checks the result by reading the records back. A concurrent change can occur between provider calls. If the operation times out or cannot be verified, refresh and check Cloudflare before retrying. Public resolvers can retain cached answers until the previous TTL expires.
