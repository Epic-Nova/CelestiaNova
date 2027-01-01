# NovaVerse sign-in and team inbox on Ubuntu 22.04

This procedure updates an existing stock owner installation of `epicnova.net`. The current native owner installer also configures sign-in when the plan uses both reviewed website and Auth API revisions. A custom source, hostname or Docker recipe needs its own review.

## Check the installation

Connect the owner WireGuard tunnel and hardware key. In this directory on the Mac, run the following command. Append the private owner workspace path if it differs from `~/.celestia-owner`.

```sh
python3 upgrade_novaverse.py --check
```

This checks installed revisions, the private Auth route and website settings. On a configured site it verifies the client registration, TLS and the published sign-in and provider contracts. It does not build, migrate, submit a login or change configuration. A missing setting or mismatched release returns a nonzero exit status.

Older installs supplied only the website application key. A missing Auth URL caused configuration errors. Sending website requests to the public Auth listener also failed because that listener reserves `/api/v1/` for the network portal.

## Upgrade in order

Schedule a maintenance window. Keep the provider console available and verify a restorable backup of the MariaDB databases, the protected owner directory and KeyForge material. Keep the NovaVerse application key, previous decryption keys and client identity with that backup. Inbox ciphertext is bound to the exact client and site key.

```sh
python3 upgrade_auth.py --apply
python3 upgrade_novaverse.py --apply
python3 upgrade_novaverse.py --check
```

Run each command after the previous one succeeds. Both upgrades use the pinned commits in [the owner example](../examples/ubuntu22-owner.infraboot). When a reviewed commit is available only in a local repository, append `--checkout /path/to/Auth-API` or `--checkout /path/to/Novaverse-Website` to the corresponding apply command. Only the pinned Git tree and its reviewed build recipe are transferred.

The Auth upgrade prepares a private website client and allowlists it for the inbox. The website upgrade checks or creates that application registration, temporarily restricts website traffic to the origin, runs pending migrations with the migration account and verifies the replacement. It tests TLS, the same-origin browser configuration, rejection of an unissued authorization code by the authenticated client, and a read for a nonexistent inbox entry. No user password or live message is needed. Verify normal sign-in and any enrolled second factor at `https://epicnova.net/login`.

## Grant team access

To add only the original installation owner while keeping existing team subjects, use `python3 upgrade_novaverse.py --apply --include-owner`. This reads the initial account ID from the protected installation marker. Only grant it if that person should be able to read and reply to team correspondence. They still need a verified Nova ID session.

A new verified Nova ID can create a regular member. Email alone cannot claim an existing local account. To set the team's full list of verified Nova ID account UUIDs, include one `--team-subject` per person. Use actual account identifiers in place of the variables below.

```sh
python3 upgrade_novaverse.py --apply --team-subject "$ACCOUNT_ONE" --team-subject "$ACCOUNT_TWO"
```

Omit those options to preserve the installed list. Use `--clear-team-subjects` with `--apply` to clear it. These changes do not grant portal, administrator or account-settings privileges. An ordinary new sign-in receives no team grant by default. On a fresh install an explicit comma-separated `EPICNOVA_TEAM_SUBJECTS` in the website environment is also supported.

Check the team inbox as an approved member and as an ordinary account. Confirm that existing tickets and replies are readable. The migration copies existing correspondence into encrypted MariaDB attachments, retaining the original columns for recovery. New correspondence uses attachments. After verification and a fresh backup, an operator may explicitly clear the verified legacy plaintext using `php artisan inbox:purge-legacy` inside the running NovaVerse container. This separate cleanup is irreversible. SMTP configuration and delivery are separate steps in [the Stalwart submission guide](OWNER-SUBMISSION.md).

## Boundaries and recovery

- The website uses the Auth hostname with verified HTTPS on the private application bridge. The single additional firewall rule permits only `172.30.241.22` to reach `172.30.241.1:443`. nginx limits that source to the login contracts, challenge steps, exchange and inbox read/store routes. The public Auth restriction, VPN, SSH and DNS settings stay intact.
- The server keeps the client in root-only `/etc/celestia-owner/novaverse-client.json`. The website gets a read-only secret file. The portal uses its own credentials. Protect backups and stopped containers. Never post Docker inspection output, the credential file, environment files or application keys in a support thread.
- An ordinary migration or health-check failure restores the previous website container, environment, nginx configuration and firewall. The paired Auth upgrade, reserved client, completed database changes and verified copies remain available for retry. The helper does not delete applications or downgrade a database. A successful replacement retains the previous stopped container.
- If the helper reports a conflicting client, restore the matching original credentials and database together. Do not generate a replacement client for existing attachments. After new writes or legacy cleanup, use a coordinated, tested data restore for a rollback. A previous container alone cannot reconstruct later correspondence.
