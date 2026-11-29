# Auth provider placement

The Primary's private POST /providers/v1/ensure accepts an authenticated
JSON body with just the approved provider_id. It requires an independent
Gateway-to-Primary bearer, loaded from a file. When the provider has started
on a compatible remote host it returns an exact readiness binding.

    {
      "state": "ready",
      "host_id": "provider-node-a",
      "provider_id": "com.epicnova.authentication_provider.password",
      "version": "1.0.0",
      "sha256": "<approved entrypoint SHA-256>"
    }

Gateway uses its own host policy and separate credential to invoke the
provider. The Primary will return 503 with state initializing or unavailable
when the readiness binding is missing. An unapproved provider returns 404.
Provider invocation requests and credentials stay with Gateway and the host.

Mount an operator-managed v1 placement manifest at CELESTIA_PROVIDER_HOSTS_FILE.
The following structure illustrates a single approved host and package.

    {
      "schema_version": 1,
      "hosts": [
        {
          "host_id": "provider-node-a",
          "origin": "https://provider-node-a.internal:8094",
          "token_file": "/run/credentials/primary-to-provider-node-a",
          "ca_file": "/run/credentials/provider-ca.pem"
        }
      ],
      "packages": [
        {
          "provider_id": "com.epicnova.authentication_provider.password",
          "version": "1.0.0",
          "sha256": "<replace with 64 lowercase hex characters>",
          "hosts": ["provider-node-a"]
        }
      ]
    }

Use the authproviders.php84 capability on the host's live Auth registry
heartbeat. The existing Auth instance data must show a healthy, unexpired row
for the approved host ID. The Primary checks membership using KeyForge's
mesh.registry.read permission, refreshes it every 10 seconds, and expires its
view after 15 seconds or at the heartbeat expiry, whichever comes first.
Registry-reported endpoints are unused. The configured host must respond to
POST /providers-host/v1/ensure with the approved {provider_id,version,sha256}
body and its independent Primary-to-host bearer. A ready provider is checked
on every ensure. If the assigned host becomes unavailable, the next eligible
candidate is tried. The manifest permits up to eight hosts overall and up to
two candidates per approved Password or TOTP package. The Primary ID and
known Primary origin cannot be host candidates.

Set CELESTIA_PROVIDER_PRIMARY_NODE_ID and CELESTIA_PROVIDER_PRIMARY_TOKEN_FILE
when activating placement. Bearer files contain 43 base64url characters.
Mount the roster and credentials in operator-controlled locations. The listener
uses CELESTIA_PROVIDER_PRIMARY_BIND and CELESTIA_PROVIDER_PRIMARY_PORT
(default 127.0.0.1:8093). Configure CELESTIA_PROVIDER_PRIMARY_ORIGIN to identify
the Primary's published private control origin. Production access on a network
interface needs CELESTIA_PROVIDER_PRIMARY_TLS_CERT and
CELESTIA_PROVIDER_PRIMARY_TLS_KEY. Primary-to-host traffic requires HTTPS.
Both CELESTIA_LOCAL_INTEGRATION=1 and CELESTIA_LOCAL_TEST_MODE=1 enable the
isolated Compose origin http://provider-host:8094 and plaintext access to
the Primary listener.

Set CELESTIA_PROVIDER_AUTH_REGISTRY_ORIGIN to the fixed Auth HTTPS origin.
For explicit local test mode it defaults to CELESTIA_AUTH_API_BASE_URL.
CELESTIA_PROVIDER_REGISTRY_OAUTH_APPLICATION and
CELESTIA_PROVIDER_REGISTRY_OAUTH_AUTHORITY default to
celestianova-local-registry and auth-api-local. Their two OAuth credentials
come from KeyForge references oauth/<authority>/<application>/client-id and
oauth/<authority>/<application>/client-secret. The read-only access token
requests the celestianova audience.

Start this listener on the Primary role only. The provider host runs the
host adapter as a separate service. Keep both private and mount each token
only where that hop needs it. The existing Auth component health reporting
and public catalog declarations are independent of placement.

The Gateway forwards `credential.v1` verification and Password document
preparation only to an approved stable 1.x provider release from 1.3.0.
The assigned version and SHA-256 identify the exact package at the host.
For Dev Compose, `CELESTIA_PROVIDER_RELEASE_DIRECTORY` selects a staged
release's manifests and packages. The service credentials still mount from
the existing operator workspace credential directory.
