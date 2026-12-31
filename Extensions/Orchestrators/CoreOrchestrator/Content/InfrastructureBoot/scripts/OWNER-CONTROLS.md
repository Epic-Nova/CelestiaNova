# Upgrade an existing Ubuntu owner dashboard

Use the Mac checkout on feature/mail-dns-keyforge. Connect WireGuard, insert the enrolled hardware key and ensure you have a current host backup. Schedule a short portal and control-plane interruption. No new installation or activation code is needed.

```sh
cd ~/Documents/CelestiaNova
git pull --ff-only
cd Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts
python3 upgrade_portal.py && python3 upgrade_controls.py
```

The first command fetches the reviewed portal commit with local Git credentials and builds it on the server. It checks the stock deployment settings and the Nova ID session endpoint, preserving the previous stopped container for recovery. The second updates known Primary dashboard module revisions, projects package and source metadata from the installed Plan and reloads the Primary. Existing Cloudflare delegation stays public. Legacy Epic Nova Cloudflare pairs move to the separate public delegation field with mirai as the staged target. Neither command changes registrar records.

Each upgrade has separate recovery. If only the Primary update fails, the portal can remain upgraded. Check its output before retrying. The Primary module repair lives in its writable container layer. Reapply after recreation from the old image, or use the updated owner image. Do not copy dashboard-owner.json or installed.json into a public directory.

## Locate the controls

1. Reopen [Network control](https://dashboard.network.epicnova.net/network/control/) and approve the operator session.
2. Open [Packages → Installed](https://dashboard.network.epicnova.net/network/packages/). Search for NovaVerse and select **Use for website**. The optional loose archive store still needs its own configured volume.
3. Choose **Packages** or **Git sources**. The choices represent the server's installed images and the exact Git revisions used to build them. A new hostname needs a registered zone and a matching Plan route. Registration issues a DNS challenge. For existing projects use **Websites → Assign source**. Verify the digest or commit and approve. A changed pin or DNS mismatch blocks the assignment.
4. The link persists in the website record. Linking an already routed application preserves the running container. A different repository, new commit, or route change requires a deployment. Static websites keep the separate ZIP and HTML release workflow.
5. [Auth API](https://dashboard.network.epicnova.net/network/auth/) reads the signed-in account's published schema. Network administrators get their permitted server profiles. Platform administration still requires platform grants. Other service workspaces require an advertised contract and a reachable service. VPN and certificate downloads require configured KeyForge workers.
