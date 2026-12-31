# Secure a new Ubuntu 22.04 host from macOS

This helper performs the initial SSH and WireGuard handoff. Run it from a trusted checkout in the **InfrastructureBoot** directory. Keep an independent provider console open until you have tested the final SSH session. Use a fresh Ubuntu 22.04 host with Python 3, a directly assigned public IPv4 address, initial SSH password access on TCP 22, and UDP 51820 allowed in the provider firewall. Review the [server firewall and recovery policy](../server-bootstrap/README.md) first. Check for local routes conflicting with `10.77.240.1` or `10.77.240.2`.

## Server identity in the Mac wizard

After the YubiKey step, select **Fetch from server** and enter the server’s public IPv4. Celestia fetches a candidate Ed25519 key from TCP 22 without logging in. In the independent provider console run:

```sh
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub -E sha256
```

Compare the complete SHA256 fingerprint. Cancel on any difference. Confirmation saves the public line to `~/.celestia-owner/host.pub` on your Mac with mode 0600. Existing pins are never replaced. **Choose public key file** remains available for manual enrollment.

Choose **Prepare new server** and enter the initial SSH username. After preflight and host verification, OpenSSH opens the masked **Server password** dialog for that account. The password travels directly to OpenSSH through its private pipe. It stays out of the plan, process arguments, environment and logs. A different host key blocks login. The standalone CLI below retains its native OpenSSH password prompt.

## Local prerequisites

Use the WireGuard app for macOS, Python 3.10 or later, WireGuard tools, and FIDO-enabled OpenSSH. Some Apple builds lack the built-in security key provider. With Homebrew:

```sh
brew install python openssh wireguard-tools openssl@3 yubico-piv-tool
export PATH="$(brew --prefix openssl@3)/bin:$(brew --prefix openssh)/bin:$(brew --prefix python)/libexec/bin:$(brew --prefix wireguard-tools)/bin:$PATH"
ssh -V
python3 --version
umask 077
mkdir -p "$HOME/.ssh"
mkdir -m 700 "$HOME/.celestia-owner"
BOOT=scripts/mac-bootstrap/bootstrap.py
PIN="$HOME/.celestia-owner/host.pub"
```

From the provider's independent console, copy the **public** line in `/etc/ssh/ssh_host_ed25519_key.pub` to `$PIN` on your Mac. Confirm its fingerprint independently with `ssh-keygen -lf "$PIN"` and the same command against that public key on the server. An unauthenticated network scan cannot establish this trust. The two addresses use the same verified key. A mismatch stops the connection.

## Existing PIV authentication certificate (slot 9a)

In Plan select **Set up server → Use existing PIV 9a certificate**. Connect only the intended card. Compare the SHA-256 fingerprint with your enrollment record. Use the **PIV smart card PIN** in the masked prompt and touch if requested. Cancel if unsure to avoid using up PIN attempts. Separate operations may prompt again. The wizard opens the masked PIV dialog before invoking `ssh-add`. Only a confirmed 6–8 byte PIN goes through the anonymous pipe to the isolated OpenSSH process. Cancel before submission to avoid a card login. A failure at `pin-dialog` precedes provider authentication. A failure at `login` alone does not establish that the PIN was rejected. Check remaining retries with `ykman piv info` before trying again.

The wizard reads 9a, checks its dates and digital signature usage when present, then tests a signature before server preparation. It accepts P-256, P-384 or RSA 2048+ with SHA-2. It creates no key on the card. Only the public SSH identity is saved under `keys/piv-9a-*.pub`. Use that exact path for `KEY` in the bootstrap commands below. By default each operation starts a temporary private agent with Homebrew YKCS11, pins the selected public identity and disables agent forwarding.

SSH trusts the approved public key directly. No CA chain or revocation check is performed. The server cannot check X.509 expiry or the card’s PIN and touch policy. Check that policy independently before choosing PIV. Keep the provider console open. This option enrolls a fresh host and does not rotate existing access.

## FIDO2 alternative

Use a FIDO2 PIN and a dedicated OpenSSH security-key identity enrolled with `verify-required`. The server enforces both user verification and presence. If you already have the local handle, set `KEY` to its path. To recover handles for existing resident credentials, insert only the intended YubiKey and run:

```sh
python3 "$BOOT" identity --directory "$HOME/.ssh/celestia-sk"
ls "$HOME/.ssh/celestia-sk"
```

OpenSSH imports **all** discoverable SSH handles into a new private directory. Protect these files with a passphrase. The signing secret stays on the authenticator. Check the matching `.pub` fingerprints, then choose its handle, for example `KEY="$HOME/.ssh/celestia-sk/id_ed25519_sk_rk"`. A YubiKey without an existing SSH credential needs enrollment first. The following example creates a **new** credential. Use an unused application name and decline replacement prompts.

```sh
KEY="$HOME/.ssh/celestia-owner"
ssh-keygen -t ed25519-sk -O resident -O verify-required -O application=ssh:celestia-owner -f "$KEY"
```

## Prepare, activate and confirm

Use your own host and IPv4. For an IPv4 literal as `--host`, omit `--public-ip`. For a DNS name both must identify the same host. An existing account such as `--bootstrap-user ubuntu` requires SSH password login **and** passwordless `sudo -n /bin/bash` for the one-time setup. The default initial user is `root`.

```sh
python3 "$BOOT" prepare --host "$SERVER" --public-ip "$PUBLIC_IPV4" \
  --identity "$KEY" --host-key "$PIN" --output "$HOME/.celestia-owner/owner.conf"
```

The YubiKey signs a local challenge. Type the initial server password directly at the OpenSSH terminal prompt. Never put it in a plan, environment variable, command or chat. The Mac generates a WireGuard key locally and sends only the peer public key. An interrupted prepare leaves a private `.owner.conf.pending` recovery file. Retry with **identical** arguments. The helper refuses to overwrite an existing profile.

1. In WireGuard, choose **Import tunnel(s) from file**. Press **⌘⇧G** in the file chooser and enter `~/.celestia-owner`. Select `owner.conf`, authorize the VPN and activate it. The profile routes only `10.77.240.1/32`. The file contains the private **VPN** key. Keep it out of shared folders, source control, support logs and cloud sync.
2. Keep the provider console open. Run `commit` with the YubiKey connected. The first owner SSH login over the tunnel arms the server's 120-second rollback. Approve the second fresh login promptly to confirm lockdown.
3. Reconnect once through the same pinned SSH path. Verify that only your intended VPN routes and administrator account work before closing recovery access.

```sh
python3 "$BOOT" commit --identity "$KEY" --host-key "$PIN"
python3 "$BOOT" ssh --identity "$KEY" --host-key "$PIN"
```

For service deployment set `identity` and `host_key` in the protected workspace's `owner.json` to the same absolute paths as `$KEY` and `$PIN`. The owner is `celestia-admin@10.77.240.1:22`. The assigned Mac source address is `10.77.240.2`. Both login attempts require the security key. No SSH agent, password fallback, shared SSH connection or forwarding is enabled. If confirmation fails, inspect the server from the independent console. A dropped response can leave the result uncertain. Check rollback and actual access before retrying. Keep the console recovery process available after setup, particularly for a lost YubiKey.

The local tests run without any host login, device access or network changes:

```sh
python3 -B -m unittest discover -s scripts/mac-bootstrap -v
```


### Optional PIV 9a session

Choose **Remember PIV 9a for 10 minutes** in the wizard, review the certificate and confirm. **Reuse authorized YubiKey · PIV 9a** checks the card and tests a new signature for the same workspace. The deadline runs from agent startup and survives closing setup. Reuse does not extend it. **Lock PIV session now** closes the socket early. Existing SSH connections stay open.

Only use this on a trusted local account. Other processes under your user ID could use the agent to request signatures from keys exposed by the PKCS#11 provider. No PIN is saved. Keep the card connected and follow its touch policy. Lock before switching cards. FIDO2, host key checks and independent SSH connections are unchanged.
