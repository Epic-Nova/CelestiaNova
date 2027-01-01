# Publishing a dashboard extension

A source checkout contains index.ts and extension.json. Build the Web Foundation first.
Use a clean output directory for each immutable version. The build tool bundles the
typed SDK and the hook. No remote dependencies execute in the portal document.

~~~sh
node Nova-Web-Foundation/scripts/build-dashboard-extension.mjs Nova-Dashboard-DNS
cd CelestiaNova/Tools/DeploymentKit
python3 nova_extension.py pack ../../../Nova-Dashboard-DNS/dist /private/outbox/dns-1.0.0 --channel canary
~~~

Add --content with a reviewed directory to include extension resources in the same
archive. Keep credentials, user data and build caches out of it. Review the
package digest before authorizing a signature. The existing private package
registry uses a pinned OpenPGP signing key. Sign release.json as release.asc
with celestia_release.py sign-yubikey or the registered release process.
An SSH PIV identity alone does not provide an OpenPGP signing key.
Use a Package Service running the updated deployment validator.

~~~sh
python3 nova_extension.py publish /private/outbox/dns-1.0.0 --client /private/packages.json
python3 nova_extension.py upload ../../../Nova-Dashboard-DNS/dist --client /private/storage-client.json
python3 nova_extension.py approve ../../../Nova-Dashboard-DNS/dist --client /private/storage-client.json
~~~

Publish calls CelestiaNova --package-admin with the configured mTLS outbox.
The separate upload sends the browser artifact to the object store. The approval
step checks the uploaded digest, obtains a signed envelope and atomically stages
the catalog. Run a single catalog writer. Review and mount this file read-only in
the portal as NOVA_DASHBOARD_CATALOG with NOVA_NETWORK set to the matching ID.
An absent catalog keeps the standard UI. Retain the previous catalog for rollback.
The validity window is 30 days. Reapprove before expiry. Removing an entry
withdraws the extension from subsequent page loads.

## Provisioning the transfer service

Use a private venv with requirements-cloud.txt. The Storage and KeyForge modules
are independent Linux sidecars. Place dashboard_signing.py on the Storage
import path for its Unix client. Only the KeyForge user owns the signing key.
Run dashboard_signing.py with a restricted JSON file containing key, socket,
storage_uid, storage_gid, approvals and initialize. Set initialize to true for
the first start only. Pin the printed public PEM in signer_public_key. Share a
private runtime directory for the Unix socket. Run storage_transfers.py with a
separate service account and its own read-only JSON configuration. Deploy under
service supervision, restrict network ingress to the private clients and mount
the signing socket without mounting the signer key.

The approvals file holds a releases array of complete reviewed extension objects
from dist/extension.json with publisher, network, environment and deployment
added. KeyForge accepts an exact match and checks the caller UID. The client's
issuer identity is the SHA-256 fingerprint of the DER mTLS certificate. Maintain
this mapping from reviewed Nova roles and remove it immediately on revocation.
These are service credentials, independent of browser login.

~~~json
{
  "bind":"127.0.0.1","port":9448,"ca":"/tls/ca.pem","cert":"/tls/storage.pem","key":"/tls/storage.key",
  "signing_socket":"/run/nova/sign.sock",
  "origin":{"backend":"local","endpoint":"https://objects.internal","region":"eu-central-1",
    "buckets":{"dashboard":"nova-public","cdn":"nova-public","package":"nova-private","spds":"nova-private"}},
  "clients":{"<DER fingerprint>":{"id":"release-team","roles":["release-manager"],
    "destinations":[["main","production","release"]],"kinds":["dashboard"],
    "operations":["upload","verify","approve"],"modules":["net.epicnova.dashboard.dns"],
    "approved_digests":["<script sha256>"]}}
}
~~~

Set credentials for the S3-compatible origin only in the Storage process.
Use a dedicated bucket policy that supports SHA-256 checksums, conditional
creation and HTTPS. The application cannot select the backend. The local
S3-compatible origin is the default choice. AWS needs backend aws, explicit
allow_aws_storage and a positive monthly_budget_cents. The budget value is
an enablement check, not an AWS billing limit. Scope IAM and provider quotas
separately. There is no automatic cloud failover on an origin outage.
Private package staging namespaces include the developer ID. SPDS files require
a spds-workload with an operator-pinned application and account. Authoritative
SPDS item grants remain in NovaStorageService.

~~~json
{
 "storage":"https://storage.internal:9448","ca":"/tls/ca.pem","key":"/tls/client.key","cert":"/tls/client.pem",
 "object_origin":"https://objects.internal","object_ca":"/tls/ca.pem","network":"main",
 "environment":"production","deployment":"release","signer_public_key":"/tls/dashboard.pub",
 "catalog":"/private/portal/catalog.json"
}
~~~

POST /storage/v1/transfers accepts operation upload, verify, download or approve,
kind, network, environment, deployment, size and sha256. Dashboard requests
also carry extension metadata. Transfer tickets expire after 120 seconds. Send
the exact returned headers on PUT. Never log the URL. Check the SHA-256 on GET.
Browser scripts use anonymous GET /dashboard/{sha256}.js on cdn.epicnova.net.
Store only reviewed public code there. Private releases and user objects must
never be publicly readable.

## DNS and TLS

In the authorized Cloudflare zone point cdn.epicnova.net at the actual CDN
ingress (A or a CNAME, AAAA only for a tested IPv6 route). Provision public
HTTPS and use Full (strict) if proxying. Configure config/dashboard-cdn.nginx.conf
for the real origin hostname and trust root. The exact prefix may be public
read-only on the origin through the ingress. Test the hash URL and the portal's
CORS origin before enabling a catalog. Do not direct it at the private dashboard.
No DNS record or deployment is changed by the build.
