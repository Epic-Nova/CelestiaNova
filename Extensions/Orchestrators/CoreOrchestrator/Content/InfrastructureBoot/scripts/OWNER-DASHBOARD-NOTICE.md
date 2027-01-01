# Public VPN notice for the owner dashboard

On the public IPv4 address, HTTPS requests for `dashboard.network.epicnova.net` get an Epic Nova **403** page. It directs visitors to the operator of the Epic Nova network for a personal VPN profile. The public page checks the private listener up to three times using a hash-approved script and credential-free, same-origin HEAD requests to `/_nova/vpn-ready`. Only a private HTTP 200 response carrying `X-Nova-Route: private` triggers a reload of the original URL. The public listener has no upstream. The VPN instructions remain available without JavaScript. nginx serves the [Rust Gateway export](owner/dashboard.html) locally. This works with the installed Gateway image.

The real dashboard remains on `10.77.240.1:443` through WireGuard. Preserve its private KeyForge certificate, owner DNS mapping and existing peer access rules. Keep the Stalwart admin mapping separate. **A public DNS answer while connected to WireGuard still leads to the 403 notice.** Use VPN-scoped DNS or the existing private hosts entry for the dashboard. A permanent hosts override also applies when disconnected.

## Enable on an existing or fresh Ubuntu 22.04 owner

Leave public DNS unpublished until verification succeeds. Use the reviewed scripts on the owner Mac, with WireGuard connected and the hardware key available. Append the owner workspace path to either command if it differs from `~/.celestia-owner`. Choose one renewal method.

### Cloudflare DNS-01

When Cloudflare is authoritative for `_acme-challenge.dashboard.network.epicnova.net`, run the following command after the standard owner install.

```sh
python3 cloudflare_tls.py --dashboard
```

Provide the Let's Encrypt email and confirm the terms. Enter a dedicated Cloudflare token at the hidden prompt. Scope **Zone Read** and **DNS Edit** to the authoritative zone only. The tool installs Certbot, checks staging, then requests a separate public certificate for this single name. It creates temporary TXT challenges. The apex and www certificate, private dashboard identity, VPN and mail listeners stay independent.

The server stores ACME state, the sealed token and its local wrapping key under root-only `/etc/celestia-owner/dashboard-tls`. Treat this directory and its backups as credentials. Root can decrypt the token. The `celestia-dashboard-tls.timer` unit checks twice daily. Inspect `sudo journalctl -u celestia-dashboard-tls.service` for failures. Repeat the command to refresh the token or the public page.

### Externally renewed public certificate

Use this method when the challenge name is delegated to another provider, including a CoreDNS child zone. Obtain a public certificate for the exact dashboard name through that zone's issuer. Keep the private portal key separate. In your private owner workspace, place the leaf-first PEM full chain in `secrets/edge/dashboard-notice.crt` and the matching unencrypted PEM key in `secrets/edge/dashboard-notice.key`. Set both files to mode `0600`.

```sh
python3 cloudflare_tls.py --dashboard --certificate-files
```

This also installs replacement certificates. Renew externally and rerun before expiry. The helper verifies Ubuntu public trust, hostname, expiry and key separation, and refuses to overwrite an active Cloudflare-managed lineage. For a fresh install with a pair already prepared, set `"dashboard_notice": true` in the private `owner.json` before deployment. Otherwise the fresh installer leaves the public listener off.

## Verify and publish

The helper checks the stock private ACL, tests nginx, reloads it and verifies the actual certificate and complete 403 response at both `/` and `/network/control/`. A failed activation restores the earlier listener and certificate files. Review any custom listener or renewal failure before publishing.

Check the origin independently from a machine without private DNS overrides. Set `PUBLIC_IPV4` to the server's public address.

```sh
name=dashboard.network.epicnova.net
curl -sS --noproxy '*' --resolve "$name:443:$PUBLIC_IPV4" -D - -o /dev/null "https://$name/network/control/"
```

Expect HTTP 403, `X-Nova-Error: vpn_profile_required`, and `Cache-Control: private, no-store`. Use normal certificate verification. Check the real dashboard and mail administration from the owner VPN before publishing.

In the authoritative DNS zone, publish **one DNS-only A record** for `dashboard.network.epicnova.net` pointing to the same public IPv4. In the Cloudflare `epicnova.net` zone use the label `dashboard.network`. In a delegated `network.epicnova.net` zone use `dashboard`. Keep the Cloudflare proxy off so nginx sees each TCP peer. Omit AAAA on this IPv4-only listener. The dashboard DNS broker protects this name, so publish it directly through the authoritative DNS provider. Repeat the check without `--resolve` after propagation.

The public listener has no upstream. It applies shared nginx limits of 3 requests per second per peer with burst 6 and 30 per second overall with burst 60. Excess requests get 429 and a one-second retry delay. Forwarded address headers convey no access. To withdraw public discovery, remove only the public A record. Existing clients can still reach the static 403 by IP and hostname until the public listener is removed.
