# Rotating the Auth API application key

The owner deployment can rotate Laravel's `APP_KEY` for one stock `auth-api` container using the MariaDB orchestrator's [Rust coordinator](../../../../Database/MariaDBOrchestrator/Content/InfrastructureBoot/rotate-auth-key.rs). The worker is optional. It starts disabled and turns off after a successful change or successful rollback. This is a supervised maintenance operation. Do not schedule it alongside a deployment, backup, second replica or independent database writer.

## Prepare

1. Test on a clone first. Verify that a consistent backup of the Auth database, the server's environment and the previous key material can be restored together. Store it separately with restricted access. Keep the original owner VPN, YubiKey and provider console available. Budget for an Auth outage, InnoDB undo space and a full scan of the supported tables. The worker checks for at least 64 MiB free and 32 available inodes on the filesystems holding the vault, environment, journal, Docker data and stock MariaDB data. This minimum allows for recovery metadata. Budget additional database space based on the clone test.
2. Install [owner management](OWNER-CONTROLS.md) first. On the Mac, in this directory, run `python3 enable_rotation.py --install-rust`. This gets the two Laravel source files from the exact Auth revision in the bundled owner example using local Git access. The server compiles the coordinator with Ubuntu rustc. Omit the flag if rustc is already installed. No keys are changed during installation.
3. In the top-right menu select **Advanced**. Under **Network management → KeyForge → auth-api** select **Save running key in KeyForge** if the key exists only in the running process. This imports the current server key without showing it in the browser. Choose **Create key version** then **Assign version**. Selecting **current** cancels a staged assignment. Staging is available for other Laravel services too. Only the supported Auth schema has a data migration worker.
4. Under **Rotation settings** turn on **Enable Auth key rotation**. Select **Check encrypted records**, review and confirm. Refresh the KeyForge inventory. A successful check is valid for 15 minutes for this container, image, old key and assigned version. No timer initiates rotation. The worker repeats this check before stopping Auth and once more with writers offline. A new blocker during shutdown restores the original service before any database writes.
5. During the maintenance window stop external writers and drain login and mail work. Select **Rotate Auth key**, acknowledge the verified backup and confirm within 30 seconds. The acknowledgement records the operator's decision. It does not create or validate a backup. Reconnect after Auth comes back, check **Completed**, verify login, the previous 2FA flow and a protected object. Update disaster recovery references and protect the stopped prior container and retired key under the backup retention policy. The original Mac setup files are not updated automatically and must not be used to overwrite the new server key.

## Data boundary

The host supplies the two keys over standard input. The reviewed Laravel adapter runs as www-data in a temporary Auth replica with HTTP, schedulers and workers stopped. A single database transaction re-encrypts supported Laravel envelopes in AttachedData, TemporarilyAttachedData and HostedProviderCredentialInvocations. The inner bytes, including any independently sealed KeyForge payload, survive unchanged. The job neither asks for an end user's TOTP nor authorizes profile export. Ordinary Laravel-only values are decrypted in memory. The worker does not add an extra layer to legacy data.

The worker refuses unknown encrypted formats, unsupported tables or connections, active login challenges, pending owner activations or device logins, and outstanding encrypted mail work. Wait for legitimate operations to finish or resolve the queue issue before rechecking. A pending code derived with the old key cannot be migrated like ciphertext. Do not clear queues or disable 2FA to pass the check. Browser cookies and sessions may need a fresh sign-in.

The owner host is trusted. Root and Docker administrators can access the running application's environment. The worker stores a private journal in `/var/lib/celestia-owner-rotation/job.json` with identifiers, status and counts. Recovery needs the preceding stopped container, the staged version, the server env and both versions in the local KeyForge vault. Protect these together. A root administrator should remove retired copies only after a restore test and retention review.

## Recovery

Use the Mac owner VPN and original SSH identity, even if the portal is unavailable.

```sh
python3 enable_rotation.py --status
```

**Blocked** means preflight failed before the change. **Rolled back** means the worker restored the previous service and verified an HTTP response. **Recovery required** or interrupted maintenance needs an operator. Inspect the host state and confirm no other writer has started.

The journal records the exact replacement container before it can accept requests. After this point, **Starting new Auth** or **Recovery required · resume** allows only `--resume`. This starts or probes that same container and completes the key binding without further database changes. Similarly, **Restarting previous Auth** or **Recovery required · rollback** allows only `--rollback`. It retries the original service and its readiness check without repeating database work.

For interrupted maintenance before either service startup phase, choose one direction.

* `python3 enable_rotation.py --resume` rechecks both versions, migrates remaining old records, verifies with the new key and starts Auth.
* `python3 enable_rotation.py --rollback` restores the old encryption layer, env, binding and container while maintenance is still active.

Both paths hold the same deployment lock and refuse a completed job. If the previous key, original container or journal is damaged, stop and restore the matched backup. Never change just the environment file.
