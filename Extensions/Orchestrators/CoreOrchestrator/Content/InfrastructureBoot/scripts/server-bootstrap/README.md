# Ubuntu 22.04 owner handoff

Start with the [Mac setup guide](../mac-bootstrap/README.md). The Mac helper sends this script to one fresh Ubuntu Server 22.04 LTS VM over a pinned SSH connection. Keep an independent provider console open through the final SSH test. Run this **before** deploying services.

## Host requirements

- One directly assigned public IPv4 address, systemd, OpenSSH on TCP 22, kernel WireGuard and nftables support. A floating IP handled by provider NAT does not meet the direct-address check.
- The initial SSH account is root or an existing account with noninteractive sudo. Allow TCP 22 only from the operator's current network in the provider firewall and UDP 51820 or the selected custom port from the Mac. Remove the public SSH exception at the provider after confirmation.
- Use a fresh image with UFW and firewalld inactive, iptables-nft and no custom SSH key providers. Reconcile pre-existing firewall policy at the console before enrollment. This installer owns its own inet table and replaces the SSH configuration at lockdown. Existing listeners and forwarding paths outside the allowlist become unreachable. DNS must bind the public IP explicitly to coexist with the systemd-resolved stub.
- Reserve 10.77.240.1 and 10.77.240.2. The Mac and VM must route these addresses without conflicts.
- **PIV 9a** requires explicit enrollment by the Mac wizard. Only the approved public key from the WireGuard owner address is authorized. RSA uses SHA-2. SSH sees a regular public key and cannot enforce hardware origin, PIN, touch, certificate expiry or revocation. Remove the authorized key independently if access must end.
- **FIDO2** remains the default. Set a PIN on the FIDO2 key. The server requires the enrolled SK public key, authenticator verification and user presence. It does not attest a specific hardware manufacturer.

## Sequence and recovery

1. **Prepare** installs required packages, creates the locked-password owner account and a private WireGuard configuration, and applies the firewall. The existing public SSH login still works on the public IPv4. The owner can run only the commit and confirmation helpers via sudo. The server receives public keys and returns a profile template. The Mac supplies the device private key locally. A retry with identical inputs reuses the enrolled keys.
2. **Commit** runs through the first authenticated tunnel session. The helper checks an actual SSH daemon ancestor's connected socket, the configured WireGuard peer and its address. It saves the previous SSH configuration, arms the 120-second systemd rollback timer, closes public SSH and restricts SSH to the owner's hardware key over WireGuard. Password, keyboard-interactive, root, other users and SSH forwarding are disabled.
3. **Confirm** requires a new SSH connection opened after the listener switched. The helper checks the active address, configuration, kernel firewall fingerprint and deadline before granting the owner unrestricted noninteractive sudo for deployment. Treat this account as equivalent to root. Keep its credentials private and retain provider console recovery.

If the second connection fails, allow two minutes plus service startup time. The timer restores the previous SSH file and prepared firewall, retaining the VPN and restricted owner. A boot guard restores this state on reboot during a pending change. The normal rollback restores **public IPv4 SSH**, not every previous host setting. Keep the provider source filter in place. Inspect `systemctl status celestia-bootstrap-rollback.service` at the console and retry the Mac commit. A confirmed lock is permanent. Loss of the key or VPN after confirmation requires provider console recovery. No fallback password is installed.

## Network policy after confirmation

| Path | Allowed |
| --- | --- |
| Mac 10.77.240.2 → VM 10.77.240.1 via wg-celestia | SSH TCP 22 and dashboard HTTPS TCP 443 |
| Public IPv4 on the assigned interface | WireGuard UDP, DNS UDP and TCP 53, HTTP/S TCP 80 and 443, mail TCP 25, 110, 143, 465, 587, 993, 995 and 4190 |
| Public IPv4 to Docker | Only the same service ports, same protocol and port on both sides of DNAT. No public SSH or WireGuard forwarding |
| br-cn-portal 172.30.242.10 → public host IPv4 | HTTPS TCP 443 to reach Auth via the host listener. The WireGuard address remains blocked |
| br-cn-data 172.30.240.0/24 → 172.30.240.1 | TCP 3306 and 5432, still subject to database authorization |
| br-cn-app 172.30.241.13 and 172.30.241.14 → 172.30.241.1 | TCP 443 to the private Auth listener for Celestia Primary and the provider host |
| br-cn-app 172.30.241.22 → 172.30.241.1 | TCP 443 only with [NovaVerse login](../OWNER-NOVAVERSE.md) enabled. nginx limits the website to sign-in and inbox routes. |
| Docker networks | IPv4 egress, replies and same-bridge traffic within br-cn-app, br-cn-data or br-cn-portal |
| Other ingress and forwarding | Default drop for IPv4 and IPv6 with loopback, return traffic, DHCP and limited ICMP control exceptions |

The dashboard must bind only 10.77.240.1:443, never a wildcard or public Docker mapping. Order the private listener after wg-quick@wg-celestia.service and celestia-bootstrap-firewall.service. The firewall blocks non-tunnel traffic to the control address before destination NAT. Keep the deployment's separate application login and network authorization checks.

## Verification

Run `python3 -B -m unittest -v test_server_bootstrap` from this directory. The offline tests use temporary files, a public-only synthetic FIDO key, OpenSSH configuration inspection when available, and simulated transitions. They do not authenticate a physical key or deploy a VM. Validate a real deployment from the Mac, a second public network and the provider console, including the rollback path, reboot, wrong key rejection and dashboard isolation.

After confirmation, the Mac and the Ubuntu installer run `sudo -n /usr/local/sbin/celestia-bootstrap verify` to check the live SSH policy, WireGuard interface and firewall against the locked state. An active oneshot unit alone cannot establish that its rules remain loaded. An older installation without a saved firewall fingerprint requires review through the provider console. The app and portal bridges continue to deny access to the owner's WireGuard address.
