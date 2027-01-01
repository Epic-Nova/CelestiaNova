# NovaVerse team notices through Stalwart

Use the owner Mac with WireGuard connected and the hardware key available. Run these commands from this scripts directory after the paired Auth API and NovaVerse upgrades. They accept the owner workspace as an optional positional argument and default to `~/.celestia-owner`.

## Check the connection before entering a password

```sh
python3 check_submission.py
```

The check uses pinned owner SSH. Inside the installed NovaVerse container it checks the private mapping, connects directly to `172.30.240.14:465` and verifies the certificate for `mlsrv1.epicnova.net` with that container's CA bundle. It uses implicit TLS and sends only `EHLO` and `QUIT`. Success reports the certificate expiry and the availability of SMTP password authentication. No credentials are needed and no settings change.

* **Mapping or mount failure** — Check `python3 upgrade_novaverse.py` and complete the paired upgrade. Keep the private mapping inside NovaVerse. The Mac's VPN override points to the administration proxy on a different address.
* **Connection failure** — Check that Stalwart is running on `cn-data` and its `submissions` listener accepts implicit TLS on port 465. No new public listener or firewall opening is required.
* **TLS failure** — Check the server clock, hostname, certificate dates and chain using the steps below. Keep certificate and hostname verification enabled.
* **SMTP failure** — Check the service greeting and submission policy. The secure listener must advertise `AUTH PLAIN` or `AUTH LOGIN`.

## Provide a trusted certificate only if needed

The stock bootstrap skips certificate issuance. The private HTTPS certificate installed by `enable_mail.py` covers the administration proxy. Stalwart serves its own certificates on SMTP, IMAP and other TLS listeners. If the check succeeds, keep the current certificate and renewal schedule.

1. Follow [the private mail dashboard setup](OWNER-CONTROLS.md) and run `python3 enable_mail.py --check`. After HTTPS verification, open [Stalwart administration](https://mlsrv1.epicnova.net/admin/) over the VPN.
2. Review the existing certificates, their subject alternative names (SANs), the default hostname and certificate, and any automatic renewals. Back up the current configuration securely. Stalwart 1.4 shares its certificate selection across listeners. With no configured or matching default it can serve the first available certificate to clients without a matching server name. Plan any change against the existing public mail names and preserve their coverage.
3. For manual installation, obtain a dedicated publicly trusted certificate covering `mlsrv1.epicnova.net` from your approved CA. DNS validation avoids redirecting ports 80 or 443. In Stalwart's **Certificates** collection add the PEM certificate chain, leaf first followed by intermediates, and its matching private key in **Private Key**. Keep the key in the protected administrator session. Preserve the existing default and other certificate entries. Schedule renewal and reimport before expiry.
4. If Stalwart already manages DNS for this domain and is authorized to renew certificates, you can instead select an **ACME provider** using DNS-01 under the domain's automatic certificate management. Include `mlsrv1.epicnova.net` explicitly in the SAN list and retain all previously required names. An empty list can request the apex and wildcard. DNS-01 requires a configured DNS provider and automatic DNS management. Review the scope of DNS access and records before saving. Keep the manual method if these prerequisites are absent.
5. After import or issuance, use Stalwart's **Reload TLS certificates** action if needed. Re-run `python3 check_submission.py` and confirm the expiry. Verify existing public mail names still present their expected chains after any change. Repeat after renewal.

## Prepare the sender and delivery

1. In Stalwart's directory, confirm the hosted domain is enabled. Create a dedicated individual account with a primary mailbox such as `support@epicnova.net`. Replace this placeholder with a real lowercase address at `epicnova.net` for the stock deployment. Use the same address for authentication and From. Give it ordinary mail access without administrative rights. Arrange for replies and bounces to be monitored.
2. Sign in as the sender and create an **App Password** for NovaVerse. The credential needs authentication and email sending permissions (`authenticate` and `emailSend`). If you restrict source IPs, the stock website uses `172.30.240.11`. Save the generated value in a password manager. Keep the account password, administrator credentials and Nova ID client secret separate.
3. Verify external delivery with the mail and DNS owners before enabling the timer. The bootstrap skips DKIM generation and MX publication. Check the DNS-only mail host A record, working IPv6 before advertising AAAA, matching reverse DNS and SMTP greeting, inbound MX routing for replies and bounces, and outbound TCP 25 for direct delivery or the approved relay route. Authorize the real sender in the domain's single SPF record. Configure DKIM signing and publish the generated public key at the selector's `_domainkey` record. Check DMARC alignment with the From domain and review reports. Preserve existing senders and routing.
4. Run `python3 enable_novaverse_mail.py --queue` to count waiting replies, team notifications and deliveries that reached the retry limit. This works even before mailbox enrollment and prints no message data. Review pending team notices. **Applying enables real delivery**, including eligible queued notices. Substitute the dedicated mailbox for the example below and enter the app password only at the hidden prompt.

```sh
python3 enable_novaverse_mail.py --mailbox support@epicnova.net --apply
```

The installer checks SMTP login before saving the configuration and enabling the delivery timer. For rotation, apply again with the same mailbox and a fresh app password. Revoke the old app password after verification.

Run the following command to verify the configured credentials and timer. It sends no test message. A successful login establishes submission access. External delivery still depends on routing, DNS and recipient policy.

```sh
python3 enable_novaverse_mail.py
```

## Follow a conversation

The team inbox at [epicnova.net/inbox](https://epicnova.net/inbox) records replies and delivery state separately. The contact receives the reply. A teammate replying on someone else's assigned ticket also triggers a notice to the assignee. New tickets, inbound replies, assignments and status changes use verified team grants and omit private text from notices. Current assignment and eligibility are checked at delivery.

The `celestia-novaverse-inbox.timer` unit invokes `php artisan inbox:deliver-mail` every minute. The worker claims due rows, skips stale changes and retries temporary failures after 1, 5, 15, 60 and 240 minutes. A delivery accepted just before a connection drops may reach the recipient twice. Fix the SMTP fault before manually requesting `php artisan inbox:deliver-mail --retry-failed` inside the site container. That command can send real messages. Incoming IMAP ingestion remains separate.
