# Upgrade an existing Ubuntu owner dashboard

For the coordinated Auth API, NovaVerse, Portal and Stalwart steps, start with the [existing server update](../../../../../../Docs/OWNER-CONTROLS-UPDATE.md). The commands here cover only the Portal and Primary.

Use the Mac checkout on feature/mail-dns-keyforge. Connect WireGuard, insert the enrolled hardware key and ensure you have a current host backup. Schedule a short portal and control-plane interruption. No new installation or activation code is needed.

```sh
cd ~/Documents/CelestiaNova
git pull --ff-only
cd Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts
python3 upgrade_portal.py && python3 upgrade_controls.py --management
```

The first command fetches the reviewed portal commit with local Git credentials and builds it on the server. It checks the stock deployment settings and the Nova ID session endpoint, preserving the previous stopped container for recovery. The second updates known Primary dashboard module revisions, projects package and source metadata from the installed Plan and reloads the Primary. Existing Cloudflare delegation stays public. Legacy Epic Nova Cloudflare pairs move to the separate public delegation field with mirai as the staged target. Neither command changes registrar records.

Each upgrade has separate recovery. If only the Primary update fails, the portal can remain upgraded. Check its output before retrying. The Primary module repair lives in its writable container layer. Reapply after recreation from the old image, or use the updated owner image. Do not copy dashboard-owner.json or installed.json into a public directory.

## Retry after a management socket failure

If the portal upgrade succeeded and the Primary rollback finished, update the Mac checkout and retry only `python3 upgrade_controls.py --management`. No new portal image or activation code is needed. The installer checks the socket owner, group and mode before restarting the Primary. On Ubuntu 22.04 the new socket units assign the numeric container group after binding, so the host does not need a group named or numbered 10001. Do not make the socket world-writable.

If starting the socket fails again, capture the **Server diagnostics before rollback** lines. To see the previous attempt on the Ubuntu host even after the installer removed the unit, use `sudo journalctl -u celestia-owner-management.socket --no-pager -n 30`. A partial installation or an unknown module needs inspection before retrying. Keep the existing backups.

## Owner controls

The management option enables a host socket for the original owner. It validates the container and assigned image before changing a restart policy or CPU shares. Docker hosts without CPU shares only offer restart settings. Keep the Docker socket off the portal. The top-right menu contains **Control depth**, **Settings** and **Sign out**. **Auto** is the compact view. **Minimal**, **Normal**, **Intermediate** and **Advanced** progressively expose schema fields. The depth changes presentation only.

* [Network management](https://dashboard.network.epicnova.net/network/management/) requires current network administrator rights. It includes internal and first-party services, first-party websites and infrastructure workspaces. The **Websites** and **Services** categories use second-party networks. The operator session and grants still apply.
* [APIs](https://dashboard.network.epicnova.net/network/apis/) lists Auth API and Storage API under First Party. The CTO Employee API shows its operations when published by a second-party deployment.
* [Settings](https://dashboard.network.epicnova.net/network/settings/) opens the general Nova ID dialog via **Epic Nova**. The Auth API must publish OAuth management for the signed-in platform administrator. Its schema supplies list, create, update and delete. Use a unique random 32–72 character client secret stored in a password manager. The API hashes the supplied secret. Scopes and audiences take JSON lists. A network administrator role alone does not grant platform administration.
* [KeyForge](https://dashboard.network.epicnova.net/network/control/keyforge/) in Advanced lets you adopt the running Laravel APP_KEY, generate named versions and stage a version by reference. No active application key changes until a separate reviewed rotation. See [Auth rotation and recovery](OWNER-ROTATION.md).
* [Personal VPN](OWNER-VPN.md), [public Cloudflare DNS](OWNER-DNS.md) and [service image builds](OWNER-SERVICES.md) each require their own opt-in host setup. Upgrade alone does not open a new port, switch DNS, build unapproved software or rotate credentials.

## Locate the controls

1. Reopen [Network control](https://dashboard.network.epicnova.net/network/control/) and approve the operator session.
2. Open [Packages → Installed](https://dashboard.network.epicnova.net/network/packages/). Search for NovaVerse and select **Use for website**. The optional loose archive store still needs its own configured volume.
3. Choose **Packages** or **Git sources**. The choices represent the server's installed images and the exact Git revisions used to build them. A new hostname needs a registered zone and a matching Plan route. Registration issues a DNS challenge. For existing projects use **Websites → Assign source**. Verify the digest or commit and approve. A changed pin or DNS mismatch blocks the assignment.
4. The link persists in the website record. Linking an already routed application preserves the running container. A different repository, new commit, or route change requires a deployment. Static websites keep the separate ZIP and HTML release workflow.
5. [Auth API](https://dashboard.network.epicnova.net/network/auth/) reads the signed-in account's published schema. Network administrators get their permitted server profiles. Platform administration still requires platform grants. Other service workspaces require an advertised contract and a reachable service. Enable [VPN enrollment](OWNER-VPN.md) to issue dashboard WireGuard profiles. The separate KeyForge worker handles sealed resources and certificate downloads.

## Team correspondence

Open the [NovaVerse inbox](https://epicnova.net/inbox) with an approved Nova ID. Review [inbox migration and team grants](OWNER-NOVAVERSE.md) and [outbound Stalwart mail](OWNER-SUBMISSION.md) before enabling real delivery. Stalwart administration remains on the owner VPN.

## Services and private Mail dashboard

**Live services** includes the installed Plan inventory. Unreported means that no live probe is attached to that inventory row. Use the package details for pinned versions, the domain links for configured sites and the service links for available controls. An operator grant and a configured worker are still required for actions.

For the standard Epic Nova owner deployment, enable Stalwart from the same scripts directory with WireGuard active and your hardware key inserted. This is optional and can run after both upgrades.

```sh
python3 enable_mail.py && python3 upgrade_controls.py
```

This checks Stalwart's private HTTP health and web admin bundle, issues a server certificate via the installed KeyForge CA and reloads the owner nginx service. It accepts HTTPS only on 10.77.240.1 from the owner peer 10.77.240.2. Retain the internal CA trust on your Mac. If the bundle check fails, check Stalwart's outbound access to GitHub. Schedule certificate renewal before expiry. This helper does not automate renewal.

On the owner Mac use private DNS or edit `/etc/hosts` with `sudo nano /etc/hosts`. Keep one mapping for this name.

```text
10.77.240.1 mlsrv1.epicnova.net
```

Verify with `dscacheutil -q host -a name mlsrv1.epicnova.net`. This override also affects mail clients using this hostname on that Mac. Prefer VPN-scoped DNS if you use it for IMAP or SMTP. Leave public A, MX, PTR and Cloudflare delegation unchanged.

Open [Mail](https://dashboard.network.epicnova.net/network/control/mail/), approve operator access and select **Open mail dashboard**. Check HTTPS before signing in. The [native dashboard](https://mlsrv1.epicnova.net/admin/) uses Stalwart credentials. For a fresh owner setup the account is `admin@epicnova.net`. Its initial password is stored on the server in the root-only `/etc/celestia-owner/mail-setup/admin.json`. Read it only in a private administrator session and rotate it. Never paste the file into a ticket or chat.

Run `python3 enable_mail.py --check` from the Mac for a read-only diagnosis. It compares system DNS with the VPN address, then independently tests HTTPS using the private IP and the original hostname for certificate verification. It sends no login data. If only DNS fails, correct the private mapping. If TLS fails, verify the mail listener and CA before entering credentials.

Network management links to dedicated pages at `/network/control/{section}/` for instances, services, sites, dns, mail, vpn, certificates, keyforge, gateways, fleet and backups. These views share the Primary's permission checks. Installed roles can appear before runtime telemetry. Empty sections do not grant any commands.

After the VPN listener is verified, use `python3 enable_mail.py --configure-mac` on your Mac to check private HTTPS and optionally append the missing hosts entry. The prompt from sudo is for the local Mac administrator password. The command refuses conflicting entries. Remove the line marked `# Celestia Mail` to undo the override. Skip this option if you use the public hostname for IMAP or SMTP.

## Public HTTPS for NovaVerse

With WireGuard and the owner YubiKey connected run `python3 cloudflare_tls.py` from this directory on the Mac. Use a Cloudflare API token scoped to epicnova.net with Zone DNS Edit and Zone Read. Enter the token at the hidden prompt only. The existing owner admin connection carries it over SSH. Re-run to replace the token.

The Ubuntu host installs Certbot and its Cloudflare plugin. It checks DNS-01 in staging before production, imports the certificate into KeyForge and verifies both origin hostnames after nginx reload. A failed origin check restores the previous nginx configuration. Keep the apex A record pointing at the server and www as a CNAME to the apex. The command creates temporary challenge records only. Use Cloudflare Full (strict) after verifying all proxied origins in that zone. Private endpoints retain internal TLS.

The root-only /etc/celestia-owner/public-tls directory contains the separate encrypted token, local wrapping key and ACME state. Protect its backups as secrets. Server root can decrypt the token. The systemd timer celestia-public-tls.timer checks twice daily. Inspect sudo journalctl -u celestia-public-tls.service for failures. Use this timer rather than manually renewing this isolated lineage. Replace DNS validation before moving authoritative DNS away from Cloudflare.

For a healthy gateway that returns catalog_unavailable at /, run
`python3 repair_portal.py --repair-catalog` from the Mac scripts directory.
The stock owner repair checks the private Primary bridge, briefly replaces the gateway
using its installed image and verifies the catalog and status from the portal.
The prior container is retained for rollback. Port 19080 stays internal.
Run `python3 repair_portal.py --check-services` afterwards. Auth discovery
with an operator session can differ from these unsigned probes.
