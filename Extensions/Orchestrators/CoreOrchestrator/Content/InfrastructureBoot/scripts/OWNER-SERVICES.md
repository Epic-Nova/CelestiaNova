# Building a service image

The Services wizard is available to the installed owner after a host administrator approves at least one service. Each entry represents one Celestia Nova service extension. The owner chooses a service name, executable, arguments, ContentForge packages and environment references. The result is a local Docker image tagged `celestia-local/<service>:<build-id>`. Refresh Services for the image ID. Deployment, networking, registry publication and switching traffic are separate operator decisions.

## Prepare a Shipping bundle

On a trusted Linux builder with the usual native release dependencies, run the following from the InfrastructureBoot scripts directory. Use a fresh output directory and a checkout matching the deployment architecture and runtime ABI.

```sh
export CELESTIA_SERVICE_EXTENSION=novagameserverservice
export workspace=/absolute/path/to/operator-workspace
bash build-native-role.sh service "$workspace" "$workspace/$CELESTIA_SERVICE_EXTENSION"
sha256sum "$workspace/$CELESTIA_SERVICE_EXTENSION/SHA256SUMS"
```

CMake selects the service, ContentForge, KeyForge and their transitive dependencies. The release includes the Celestia Nova binary, extension descriptors, libraries, content and `shipping-extensions.json`. Record the digest of the checksum manifest separately. Only approve public release assets suitable for image layers.

## Enable the wizard on the host

1. Install the owner management socket using `upgrade_controls.py --management`. Use a trusted root-owned copy of this scripts directory on the owner host. The installer needs the adjacent `owner_services.py` and `service_runtime.py`.
2. Create `/var/lib/celestia-owner-builds` and its `releases` and `packages` subdirectories as root with mode 0700. Copy the verified bundle under `releases/novagameserverservice/` including `SHA256SUMS`. Make all inputs root-owned and remove group and other write access. Preserve executable bits. Symlinks and hardlinks are rejected.
3. Copy the desired verified artifacts from ContentForge's runtime `packages/` cache under `packages/` with their original lowercase SHA-256 filenames. Supported archive types are `.tgz` and `.tar`. Each catalog name becomes a package root. Archives must contain ordinary files and directories, with relative paths and executable bits on binaries. The selected archives together may contain at most 10,000 entries and 2 GiB of expanded data. Allow sufficient temporary space for release staging, extraction and Docker storage.
4. Choose a trusted digest-pinned Linux base containing Python 3.10 or later on PATH, compatible native libraries, and the dependencies required by your service and executable. Preload it on the owner host. The container runs as UID and GID 10001.
5. Save a root-owned policy outside the bundle. Replace the three digest placeholders with the independently approved values. Choose `internal`, `first`, `second` or `third` for the target network. For a reviewed extension that can be built in several rings use a list such as `"network": ["second", "third"]`. The catalog can expose up to 32 extension and ring combinations. Each ring has its own approval and build receipt. An image build does not assign a remote host.

```json
{
  "novagameserverservice": {
    "network": "internal",
    "base": "registry.example.org/runtime/python@sha256:<base-digest>",
    "release": "<digest-of-SHA256SUMS>",
    "packages": {
      "game": "<archive-digest>.tgz"
    },
    "binaries": ["contentforge://game/bin/server"],
    "env": {
      "MATCH_TOKEN": ["keyforge://games/match-token"],
      "MAP_FILE": ["contentforge://game/maps/island.dat"]
    }
  }
}
```

Run `sudo python3 -IB enable_services.py /absolute/path/to/policy.json`. The installer verifies the release and packages, registers the one-shot systemd worker and publishes the approved catalog. Repeat to replace the policy. To disable builds, wait for the worker to finish and move `/var/lib/celestia-owner-builds/catalog.json` outside that directory. Existing built images are unaffected.

## Wizard fields and operation

- **Service name** accepts up to 48 lowercase letters, digits and hyphens, beginning with a letter.
- **Server binary** selects one approved executable. For an extension that handles its own processes, the administrator can specify `"binaries": ["Built-in"]`.
- **Packages** lists the approved package IDs, separated by commas. Keep the packages used by the binary, arguments and environment. Use `none` for a service with no content.
- **Public arguments** accepts a JSON array such as `["--map","contentforge://game/maps/island.dat","--players","16"]`. Each element is a distinct argument. Arguments are public image metadata. Never include a password, token or private key.
- **Environment references** accepts a JSON object such as `{"MATCH_TOKEN":"keyforge://games/match-token","MAP_FILE":"contentforge://game/maps/island.dat"}`. Each variable and reference must match its approved choices. Secrets remain outside the build context.

The management broker rechecks ownership, the reviewed catalog revision and selections. A single worker verifies the bundle and package digests again and resolves ContentForge paths under `/opt/contentforge/<package>/`. The fixed Dockerfile checks the extension as the unprivileged runtime user with build networking disabled. If a job fails or times out, check the selected package paths, base ABI, disk space and approval digests, then refresh and submit a new review. The dashboard receives only the build status, local tag and image ID.

For a separate deployment, supply only the chosen KeyForge credentials through read-only mounts under `/run/credentials`. Linux KeyForge flattens slashes to hyphens, so `keyforge://games/match-token` maps to `/run/credentials/keyforge_games-match-token`. Credential files must be owned by UID 10001 with mode 0400 or 0600. The entrypoint resolves them at startup. Built-in services receive the selected arguments directly. For a separate server binary, the entrypoint passes its path and JSON argument list to Celestia via `CELESTIA_SERVICE_BINARY` and `CELESTIA_SERVICE_ARGUMENTS`, waits for the selected extension's running status, then launches the executable without a shell. It stops both processes when either exits.

Run `python3 -B -m unittest test_owner_services` in this directory for isolated tests. They exercise package verification, the generated context, sensitive input restrictions and process startup with fixture executables. They substitute the Docker and systemd commands and leave the installed host unchanged.

## Verification boundary

The generated runtime check also passed with Debian 13, Python 3.13, the native Celestia executable, 15 game-service modules and a fixture package in an isolated staging directory. A full Docker build ran out of test storage. Starting directly below a writable temporary ancestor correctly failed the native trust check. The final image and its start as UID 10001 in the approved, root-owned installation still require staging verification. Keep the existing path checks in place. Confirm the service status and mounted inputs before routing traffic.
