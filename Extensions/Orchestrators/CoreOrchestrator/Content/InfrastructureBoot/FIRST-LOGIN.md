# First administrator and DNS cutover

[Keep Cloudflare authoritative during setup](CLOUDFLARE.md) for a staged migration.
[Upgrade an existing owner dashboard](scripts/OWNER-CONTROLS.md) to use installed packages and Git sources.


This flow targets a fresh Ubuntu 22.04 owner install. Start with the [Mac setup guide](MAC-SETUP.md). The [example](examples/ubuntu22-owner.infraboot) pins the [Auth API](https://github.com/Epic-Nova/Auth-API/commit/7bf1a1c82fba9758ef8f829fe176c72d8acca8ad) and [network portal](https://github.com/Epic-Nova/Nova-Web-Foundation/commit/3033c7c68a2030d6172fb217abac0420331a7c3a). For an existing server, follow the [coordinated upgrade](../../../../../Docs/OWNER-UPDATE.md) with its paired NovaVerse revision and migrations. The installer will refuse to overwrite it.

## Before installing

1. Build the [Celestia role image](deploy/celestia/README.md#single-server-owner-plan) from this revision with the native API, authentication provider and CoreDNS extensions. Pin the reviewed image digest in the private `owner.json`. Provide the other role digests, [hosted providers](scripts/OWNER-PROVIDERS.md) including password preparation, credentials and TLS chains. Check the Gateway supports `credential.prepare` and Mesh control. The existing provider CA must cover the Primary certificate with SAN `celestia`. The client certificate on Gateway must be valid for client authentication.
2. Open **Plan → Set up server** with the private `owner.infraboot`. Verify the SSH fingerprint with the provider. Enter the first administrator email when prompted. On the preceding stock release the wizard proposes updating the two Git pins for approval. Custom sources stay pinned and must implement the same contract. With the current paired versions you can leave the email blank and supply it after installation. Keep the plan private. No password, PIN or activation code belongs there.
3. Keep the existing DNS provider. For the default plan add an A record for `auth.api.epicnova.net` pointing to the server IPv4, TTL 300. If it already serves live traffic, verify the new TLS endpoint before moving traffic. Check conflicting AAAA or CNAME entries. The dashboard needs private resolution only. With WireGuard connected, set VPN DNS or add `10.77.240.1 dashboard.network.epicnova.net` to the Mac's `/etc/hosts`. Trust the verified public internal CA for portal HTTPS. Leave NS, DS and MX alone for now.
4. Keep the provider console open during SSH hardening. Import the private owner WireGuard profile locally. Complete installation before switching website records. A successful install is required for activation.

## First sign-in

Plan uses pinned owner SSH over WireGuard to issue a **10-digit code**. Preserve leading zeroes. It is shown once and lasts 30 minutes or five incorrect submissions. Reopen **Set up server** on the matching installation and select **Issue a replacement code** if needed. This invalidates the previous code. A deferred installation binds the email on first successful issuance. Reissue only works for that same unclaimed account.

Open the [private dashboard](https://dashboard.network.epicnova.net/network/control/?setup=dns). Enter the reserved email, the code and a new password. Sign in normally after activation. The operator confirms the email address out of band. There is no email delivery or public race to claim administrator rights. Only the reserved account gets `com.epicnova.roles.network-administrator` upon successful activation. An existing account, including a soft-deleted one, blocks bootstrap. The Auth database stores a keyed code digest. The server-generated UUID also identifies the dashboard operator. Separate grants are required for later operators and per-instance traffic actions.

## Dashboard and delegation

The owner deployment serves the [schema menus](deploy/celestia/dashboard-menus.json) from a single private Primary. This configuration is for one server. Configure distributed HA separately.

* **DNS** edits the PostgreSQL catalog through the Primary with revision checks. Copy and compare all existing records. Test SOA, NS, address, mail and TXT answers directly on every authoritative server via UDP and TCP. Configure glue for in-zone nameservers and coordinate DNSSEC before touching DS. The default `mirai.epicnova.net` alone is insufficient. Supply a second independently hosted authoritative server. Only then change the registrar delegation or parent NS. Keep the previous service running until TTLs expire. The guide compares observed and intended nameservers. It cannot certify zone contents or change registrar records.
* **Packages** displays the pinned role images and digests. Live package feeds and host commands need [worker profiles](deploy/celestia/dashboard_ops.md).
* **Sites** supports validated static releases. Register an allowed hostname, review the proposed DNS records and TXT challenge, verify DNS, upload built HTML or ZIP, and publish. The private read-only [origin](deploy/celestia/dashboard_origin.md) gets only the releases subtree on a dedicated internal Docker network. Public HTTPS requires an explicit route and matching certificate. Dynamic applications still use the Git deployment path.
* For an existing host follow the [owner upgrade](scripts/OWNER-CONTROLS.md). The optional [personal VPN worker](scripts/OWNER-VPN.md) issues device profiles for dashboard access with fresh personal TOTP. Public records can be maintained using the [Cloudflare worker](scripts/OWNER-DNS.md) while the CoreDNS catalog is staged separately.
* **Preassigned VPN and certificate downloads** require the [KeyForge download worker](deploy/celestia/dashboard_keys.md), sealed device profiles, an independent approval issuer and fresh personal 2FA. Add the worker binding described in the [image guide](deploy/celestia/README.md#optional-private-bindings) to `secrets/celestia/dashboard-workers.json` before deployment. The receiver checks the local socket under `/run/keyforge-download` (worker UID 10002, group 10001, directory 0750, socket 0660). Ensure the worker starts before the container on reboot. Assign profiles to the UUID in the server's private installed marker. Never distribute the bootstrap owner's profile. The menu reports unavailable when unprovisioned.

## Optional policies in private owner.json

Merge the following example into the existing object before deployment. Replace every example value. The most specific zone governs access. Up to 32 zones and 64 explicit static HTTPS hosts are supported. Allowed networks are `internal`, `first`, `second` and `third`. Keep private zones out of the public DNS catalog. For each static hostname supply `secrets/edge/site-<hostname>.crt` and the matching `.key`. Omit `dashboard_hosts` for DNS-only onboarding. Names added later require a reviewed edge route and certificate update.

```json
{
  "dashboard_zones": {
    "example.org": {
      "network": "first",
      "nameservers": ["ns1.example.org", "ns2.example.org"],
      "addresses": ["192.0.2.10"],
      "subdomains": true
    }
  },
  "dashboard_hosts": ["www.example.org"]
}
```

## Verification boundary

Tests cover the Linux client through the pre-SSH menus, private plan edits, the code handoff with simulated SSH, Auth claim and role checks, portal schema flows, loopback control TLS, native DNS rendering and KeyForge downloads with a test issuer. A full Mac-to-Ubuntu deployment with live PostgreSQL, hosted password preparation, real 2FA and registrar cutover still needs staging verification.
