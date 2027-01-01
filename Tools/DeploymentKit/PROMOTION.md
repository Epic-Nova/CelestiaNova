# Promote a single service

Use a private development catalog for the first upload. The artifact stays byte-identical across the ladder. The signed channel belongs to the artifact. The destination comes from the listener configuration. Testing uses the existing staging environment key. Canary is a restricted production cohort, not a second stable channel.

| Step | Evidence added to all previous checks |
|---|---|
| development/testing | Unit tests and signed artifact |
| development/alpha | Integration and migrations |
| development/beta | API contracts and dependency scan |
| development/release | Reproducible build |
| staging/testing | Clean installation and regression |
| staging/alpha | Cross-service tests and permissions |
| staging/beta | Load and restore |
| staging/release | Rollback and acceptance |
| production/canary | Health report from a separate monitor after at least five minutes |
| production/release | Explicit approval from a Release Manager other than the original uploader |

## Server configuration

Run isolated NovaPackageService listeners on the same trusted host. Give each a **separate** package database, storage root, private mTLS port, scoped fleet, catalog and upload bearer. Set promotion_stage on each to its exact table identifier and promotion_policy to the same absolute mode-0600 policy file. Use a private local directory on one filesystem. The ledger uses SQLite transactions with the stage catalog and must not be shared over NFS. Retain the default rollback journal. The initial gate creates the candidates and promotion_events tables. Stop old write listeners before enabling the chain. An older installation without both settings is a standalone registry, outside the chain. Do not mix its releases into a managed Fleet.

The policy has a database (dedicated absolute SQLite file) and clients keyed by lowercase SHA-256 of DER client certificates. Each client object contains id (stable Nova account ID across devices), role, token_file (unique private bearer file), services (package IDs) and stages (table identifiers). Keep these grants in the operator-controlled policy. One package ID must identify exactly one deployable service. Never issue an automated publisher, CI or monitor credential to a developer.

- developer and trusted-developer upload the first signed version and can advance their own version within Development. A release-manager can advance later stages. Every transition requires grants to both stages.
- ci attests a complete list of booleans from trusted test infrastructure. monitor attests the cumulative checks and observed health in the canary cohort. A report failure supersedes a prior pass. Retain the actual test reports by hash in your trusted evidence store. The registry checks issuer, shape, step, hash and freshness. It does not execute the tests.
- publisher transfers the exact same signed ZIP to the approved next listener. A promotion changes eligibility only. The next step cannot start before the receiving registry validates and accepts the artifact. Use the existing package publish command against that listener. An S3 staging upload alone never enables deployment.
- Only a release-manager with a distinct subject ID can approve the final step. Use a personal interactive credential, never an automation identity. Approval requires the latest healthy proof, no older than five minutes. Other evidence expires after 24 hours.

From Tools/DeploymentKit, use a private client JSON with origin, ca_file, cert, key and promotion_token_file. Replace all placeholder values.

~~~sh
python3 nova_promote.py status --client CLIENT --service net.epicnova.auth --version 1.0.0 --sha256 HASH
python3 nova_promote.py attest --client CI --service net.epicnova.auth --version 1.0.0 --sha256 HASH --stage development/testing --proof REPORT_HASH --checks checks.json
python3 nova_promote.py promote --client CLIENT --service net.epicnova.auth --version 1.0.0 --sha256 HASH --stage development/testing --proof REPORT_HASH
~~~

Status lists the required checks. Submit exactly one service and the SHA-256 of the reviewed evidence. Use approve instead of promote for production/canary. Do not rebuild a tested version to change its environment. A changed package needs a new version starting at development/testing. Keep real deployment credentials and production data outside the sandbox.
