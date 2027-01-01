# Personal WireGuard profiles for the owner dashboard

The optional listener gives each enrolled device HTTPS access to the private dashboard at `10.77.240.1`. SSH and the Stalwart admin site remain restricted to the original owner tunnel. Keep the bootstrap WireGuard file and hardware key available for administration.

## Enable on an existing Ubuntu 22.04 host

Use the owner Mac with its original WireGuard connection, hardware key, current backup and a private terminal. Schedule a short Primary restart. Complete the [portal and control upgrade](OWNER-CONTROLS.md) first. From this scripts directory run

```sh
python3 enable_vpn.py
```

This checks the locked bootstrap, installed image identities and owner UUID. It adds a separate `wg-cn-vpn` interface and server key, verifies and updates the managed nftables baseline, grants the new subnet access to the dashboard nginx host and enables the authenticated worker socket. Existing bootstrap peer, routes, SSH settings and other virtual hosts remain unchanged. The installer refuses customized or conflicting installations and attempts to restore the previous controls if setup fails. Keep console access available during the upgrade.

Allow inbound UDP 51821 at the hosting provider for the new listener. The host needs a free `10.77.241.0/24` subnet and the stock dashboard on `10.77.240.1:443`. The client route covers only that one address. Leave the owner VPN port unchanged.

## First authenticator

Skip this step if your Nova ID already has an authenticator. For the initial owner without one, run

```sh
python3 enable_vpn.py --enroll
```

This is a separate, explicit change to future **Nova ID sign-ins**. Enlarge the terminal, confirm enrollment, enter your current Nova ID password, scan the QR code in a trusted authenticator and verify its six-digit code. Keep the authenticator safe. Never record the QR code or send it to support. The command uses the existing Nova ID provider and its enrollment checks over the pinned owner SSH connection. Only this CLI process enables enrollment. It cannot replace an existing authenticator. The deployed Auth release must support Nova ID account settings and the installed password and TOTP providers.

## Create and revoke

1. Sign in, approve operator access and open [VPN profiles](https://dashboard.network.epicnova.net/network/control/vpn/).
2. Choose **New VPN profile**. Pick a unique device name of up to 32 ASCII letters, digits, hyphens or underscores. Use a fresh code from your own authenticator. A code consumed during login or enrollment cannot be reused.
3. Save the private `.conf` once. Import it into WireGuard on the named device using a secure transfer if necessary. Keep it out of backups shared with other users. Configure trusted private DNS or a hosts entry for `dashboard.network.epicnova.net` pointing to `10.77.240.1` and verify the internal CA fingerprint before trusting it there. Test from another device. Both tunnel types route the same dashboard address.
4. For a lost file, failed transfer or retired device, refresh the list and choose **Revoke device** on that entry. Review and confirm, then create a replacement if needed. Revoking the tunnel currently in use can disconnect the browser before it receives the confirmation.

The host retains public peer keys and device assignments in `/var/lib/celestia-vpn/peers.json`. It restores these on interface startup. It keeps no copy of a device private key. Up to 16 profiles per account and five creation attempts per minute are allowed. The older [KeyForge download adapter](../deploy/celestia/dashboard_keys.md) remains available for separately assigned, sealed resources.

## Operator checks

The stock installation grants the initial owner only. Primary checks the current operator, internal network and VPN grant. A root-only host policy independently lists permitted account UUIDs in `/etc/celestia-owner/vpn/policy.json`. The worker associates devices with the requesting account. A separate service revalidates the operator session and role inside Auth API and atomically consumes a fresh TOTP for each new profile. No browser input selects an account, route, endpoint, role or key.

Revoking a dashboard role prevents further actions. Separately revoke active peers before withdrawing access. For emergency withdrawal remove the UUID from the root policy and run `sudo /usr/bin/python3 -IB /etc/celestia-owner/vpn/owner_vpn.py --sync` on the host. This removes its peers from persistent and live state. To suspend all device access, stop `celestia-vpn.socket`, `celestia-vpn.service` and `wg-quick@wg-cn-vpn.service` together. Keep the independent owner interface running.

Check `sudo /usr/local/sbin/celestia-bootstrap verify` for the expected `locked` result. Check `systemctl is-active celestia-vpn.socket celestia-vpn-auth.socket wg-quick@wg-cn-vpn.service` and `sudo wg show wg-cn-vpn latest-handshakes` privately. The worker starts on demand. If the owner Primary is recreated from an older image, reapply the control upgrade before using the VPN menu.
