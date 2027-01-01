# WireGuard profiles for Nova ID accounts

The optional listener gives each enrolled device HTTPS access to the private dashboard at `10.77.240.1`. SSH and the Stalwart admin site remain restricted to the original owner tunnel. Keep the bootstrap WireGuard file and hardware key available for administration.

## Operator approval and downloads

Install the [coordinated Owner 2.0.8 update](../../../../../../Docs/OWNER-UPDATE-2.0.8.md) before testing enrollment. Under **Connect to Celestia**, the **Stay connected for one hour** switch applies to this signed-in browser on the home network. Turn it off for a five-minute connection. The portal renews short access tokens only within the original approval window. Disconnecting, signing out or changing networks ends the approval.

Each device needs a fresh Nova ID authenticator code. If you just signed in, wait for the next code. Check the browser downloads and refresh the device list after any interruption. If a device exists and you lost its private file, revoke just that device before creating its replacement.

## Team Dashboard delivery

**Download later** is the default. The operator reserves a device and address. The recipient signs in to the Team Dashboard with a recent Nova ID session and collects the profile on a browser with WebCrypto X25519 support. The browser sends the public key for activation and saves the private file locally. Check the recipient has both team dashboard and VPN download permissions. A personal reservation also offers direct collection in the portal.

New profiles use DNS server 10.77.240.1 through the tunnel. This address also serves HTTPS. Only dashboard peers can reach the private resolver through WireGuard. Other queries can be forwarded via the host resolver while connected. Managed desktop scripts use a local hosts entry instead. For existing iPhone team tunnels set the DNS server after installing the update and import the verified CA separately.

Owner 2.0.8 lists assigned devices separately from one-time downloads. The local `celestia-vpn-team.socket` exposes the device name and tunnel address for the signed-in Nova ID. The account that issued an assignment cannot see that assignment as its own. A missing worker is reported separately from an empty device list.

**Download setup scripts (ZIP)** retrieves the protected CDN object `cdn:Protected/novaverse/team/vpn/setup.zip` through the authenticated team route. The scripts need a separate device profile and internal CA certificate. Downloading them leaves any personal offer intact. See the [installation and verification steps](../../../../../../Docs/OWNER-UPDATE-2.0.8.md).

After the update, check portal enrollment with `python3 upgrade_auth.py --check-2fa`. A person with the [appropriate staff grants](../../../../../../Docs/OWNER-UPDATE-2.0.5.md) can sign in to NovaVerse before receiving network access. The team grants do not issue a peer or grant portal administration.

For an immediate download that needs a separate encrypted handoff, run `python3 publish_vpn.py "$HOME/Downloads/vpn-DEVICEID.conf"` with the actual one-time device file in a private owner terminal. Confirm the recipient UUID. Share the handoff key, ZIP checksum and CA fingerprint separately with that person through a trusted channel. They sign in to NovaVerse within ten minutes of redemption and open [Team Dashboard](https://epicnova.net/dashboard). The encrypted offer expires after 30 minutes or one download. The tunnel remains active until revoked. Never distribute the owner profile, the owner update or any signing key.

## Enable on an existing Ubuntu 22.04 host

Use the owner workstation with its original WireGuard connection, hardware key, current backup and a private terminal. Complete the [portal and control upgrade](OWNER-CONTROLS.md) first. The VPN menu can appear before the optional enrollment service is installed. Check its status from this scripts directory.

```sh
python3 enable_vpn.py --check
```

The read-only check distinguishes an absent or outdated installation, a failing worker and an owner access denial. It checks the current administrator role, the host and Primary grants, authenticator enrollment, socket access from the Primary and consistency of live peers with the saved assignments. It never requests a code, issues a profile or repairs peers. Check the owner grant or restore missing files before retrying a broken installation.

To enable a new listener or upgrade known worker versions, run

```sh
python3 enable_vpn.py
```

The installer checks the locked bootstrap, installed image identities and owner UUID. The first install adds a separate `wg-cn-vpn` interface and server key, verifies and updates the managed nftables baseline, grants the new subnet access to the dashboard nginx host and enables the authenticated worker socket. Allow for a brief Primary restart. Existing bootstrap peer, routes, SSH settings and other virtual hosts remain unchanged.

On an existing installation the upgrade replaces recognized worker versions and restarts the request service. It retains the WireGuard interface, server key, devices and policy. The installer refuses customized or conflicting installations and attempts to restore the previous controls if setup fails. Keep console access available during the upgrade. Repeat the check and refresh the VPN page. An older worker supports personal profiles until upgraded.

Allow inbound UDP 51821 at the hosting provider for the new listener. The host needs a free `10.77.241.0/24` subnet and the stock dashboard on `10.77.240.1:443`. The client route covers only that one address. Leave the owner VPN port unchanged.

## First authenticator

Skip this step if your Nova ID already has an authenticator. For the initial owner without one, run

```sh
python3 enable_vpn.py --enroll
```

This is a separate, explicit change to future **Nova ID sign-ins**. Enlarge the terminal, confirm enrollment, enter your current Nova ID password, scan the QR code in a trusted authenticator and verify its six-digit code. Keep the authenticator safe. Never record the QR code or send it to support. The command uses the existing Nova ID provider and its enrollment checks over the pinned owner SSH connection. Only this CLI process enables enrollment. It cannot replace an existing authenticator. The deployed Auth release must support Nova ID account settings and the installed password and TOTP providers.

## Create and revoke

1. Sign in as the network owner, approve operator access and open [VPN profiles](https://dashboard.network.epicnova.net/network/control/vpn/).
2. Choose **New VPN profile**. Select **My account** or **Another account**. For a recipient, enter their verified primary email or account UUID. They need an active Nova ID account with a verified primary email. They can receive the profile before they have portal access. No portal membership, dashboard grants or administrator rights are added.
3. Pick a unique device name of up to 32 ASCII letters, digits, hyphens or underscores. Use a fresh six-digit code from **your own** authenticator. A code consumed during login or enrollment cannot be reused. If issuance is denied, check the target account, device name and owner authorization before retrying with a fresh code.
4. For **Download later**, confirm the reservation and collect it in NovaVerse. For **Download now**, save the one-time `.conf` in a private location. Check the assigned name, email and UUID in the device list. Verify the recipient independently and deliver the file through a secure out-of-band channel. Never put it in a ticket, shared chat or ordinary email. After import into WireGuard, remove transfer copies. Anyone with a copy can use that tunnel until it is revoked.
5. On the named device configure trusted private DNS or a hosts entry for `dashboard.network.epicnova.net` pointing to `10.77.240.1`. Verify the internal CA fingerprint before trusting it there. Test from another device. Both tunnel types route the same dashboard address.
6. For a lost file, interrupted transfer, account closure or retired device, refresh the list and choose **Revoke device** on that entry. Verify the recipient and device in the confirmation before proceeding. Revoke a profile before replacing it. Revoking the tunnel currently in use can disconnect the browser before it receives the confirmation.

The host retains public peer keys and assignments in the private `/var/lib/celestia-vpn/peers.json`. For assigned devices this includes the issuing administrator and the recipient's UUID, verified email and first active profile name at issue time. Name and email changes are not synchronized. Existing personal entries remain valid. The worker restores peers on interface startup and keeps no device private key. Each issuer and each recipient can have up to 16 profiles. Issuance is limited to five attempts per minute per administrator. The older [KeyForge download adapter](../deploy/celestia/dashboard_keys.md) remains available for separately assigned, sealed resources.

## Operator checks

The stock installation grants the initial owner only. The Primary checks the current operator, internal network and VPN grant. The root-only host policy in `/etc/celestia-owner/vpn/policy.json` lists permitted **issuers**. Recipients need no entry there. Only the issuer manages the profiles they created. A separate service revalidates the operator session and role inside Auth API, resolves the target through the private Auth CLI and atomically consumes a fresh issuer TOTP for each new profile. The host chooses routes, endpoints and keys.

Revoking a dashboard role prevents further actions. Separately revoke active peers before withdrawing access. For emergency withdrawal remove the UUID from the root policy and run `sudo /usr/bin/python3 -IB /etc/celestia-owner/vpn/owner_vpn.py --sync` on the host. This removes its peers from persistent and live state. To suspend all device access, stop `celestia-vpn.socket`, `celestia-vpn.service` and `wg-quick@wg-cn-vpn.service` together. Keep the independent owner interface running.

Check `sudo /usr/local/sbin/celestia-bootstrap verify` for the expected `locked` result. Check `systemctl is-active celestia-vpn.socket celestia-vpn-auth.socket wg-quick@wg-cn-vpn.service` and `sudo wg show wg-cn-vpn latest-handshakes` privately. The worker starts on demand. If the owner Primary is recreated from an older image, reapply the control upgrade before using the VPN menu.
