# Local extension menus

Open **Extensions** from the disconnected client or select a responsibility on a managed machine. CanvasCore opens the extension's declared menu when one exists. AegisCore and MeshCore use the network chooser. CanvasCore opens device settings. Other modules use [the local explorer](../Source/ExtensionExplorer.h).

The explorer reads the selected module's health provider and registered dependencies. **Connections** shows both directions. Opening a dependency checks its loaded state without starting it. **Configuration inputs** shows field names, types and protection flags from the extension's parameter schema. It does not read settings or default values. If an extension exposes no live health check, the status explicitly says so.

| Provider | Interaction |
| --- | --- |
| CoreOrchestrator | Open Plan, compare setup depths and review lifecycle requirements. |
| CoreDNS | Edit the active primary zone revision in the existing schema editor. A replica or conflicting revision rejects publication. |
| Stalwart | Select a locally deployed profile to list or manage domains, mailboxes and aliases through the private API. |
| Fleet Registry | Inspect host roles, compare deployed and target versions, assign a role or ask the primary to reconcile it. |
| Packages | Look up a role's release or publish an approved bundle. |
| KeyForge | Generate and discard a local login challenge. No verifier or session is displayed. |
| SignalCore | Read notification counts by severity without exposing messages. |
| ValveCore and Firewall | Inspect active rate policies or local ingress state without spending a request. |
| Docker | Explicitly confirm the fixed, local bootstrap operation. |

The editor buttons require [the typed provider interface](../Source/LocalManagementEditor.h) on a supported platform. They open with **Cancel** focused. In the schema editor, press **s** to validate and **y** to submit, or **q** and **y** to discard. The provider checks local access again before applying a draft. Mail, Fleet and Packages require Linux. DNS editor support follows the existing non-Windows provider.

The CLI reference is read-only. Browsing an argument cannot send it to the shell or invoke the extension. SyncForge's update check may schedule an installer, so it remains a CLI operation. Services that expose only metadata or no management contract retain an inspection view.

## Checks

From the repository root, set `BIN` to an absolute Linux Production binaries directory containing `Libraries/libNovaCore-Production.so`. Use a private temporary directory for the standalone test.

```sh
WORK=$(mktemp -d)
c++ -std=c++17 -I Source/Public -I Source/ThirdParty \
  Extensions/Core/CanvasCore/Tests/ExtensionExplorerTests.cpp \
  -L "$BIN/Libraries" -Wl,-rpath,"$BIN/Libraries" -lNovaCore-Production \
  -o "$WORK/extension-explorer"
"$WORK/extension-explorer"
python3 -B Extensions/Core/CanvasCore/Tests/ExtensionServicePty.py --binaries "$BIN"
```

[ExtensionExplorerTests.cpp](ExtensionExplorerTests.cpp) scans the source descriptors, verifies native menu ownership, and exercises every fallback with a minimal provider. It checks editor confirmation, cancellation and loss of local mode with simulated providers. [ExtensionServicePty.py](ExtensionServicePty.py) opens both real private service editors in isolated terminals without a worker or credentials and discards the drafts. It requires the two service libraries alongside the minimal client modules. [ClientMenuPty.py](ClientMenuPty.py) covers the installed minimal client via `--installed-client PREFIX`. None of these tests verifies a live deployment or writes to a real service.
