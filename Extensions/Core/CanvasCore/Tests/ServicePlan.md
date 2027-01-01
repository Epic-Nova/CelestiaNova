# Edit an Ubuntu owner plan

**Shared repositories** · Select **F3 Pin Git** from the Plan form after saving a private `owner.infraboot`. This resolves missing revisions once per repository and branch and asks before saving. For the [Portfolio preset](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/MAC-SETUP.md#portfolio-aus-einem-monorepo), verify `Backend` and `Frontend` against the same commit of `master`. The installed client test cancels before Git access and checks that the file is unchanged.

From the source root run [`bash Celestia.command`](../../../../Celestia.command) to build the native client. Open **Plan** to inspect the [service map](../../../../Docs/CLIENT-MODI.md#karte-und-liste). Select **F2 → Import .infraboot** to use an external file. On macOS choose the file in the system dialog, or enter a new absolute path under **Plan file** before importing. On Linux the path is required. Celestia selects the `owner` catalog and saves a private working copy named `owner.infraboot`. A conflicting draft in that workspace is preserved. Choose a separate folder per server.

To create a plan from scratch, choose **Plan → F2**. Use an existing absolute workspace directory and an absolute path ending in `.infraboot`. Use a directory you own with mode `0700` and no symbolic links. For a new file, set **Trusted catalog** to `owner`, leave **Offerings** empty and press **Create new plan**. The local preset includes all required infrastructure placements.

Choose **Edit services**. Choose a service with the arrow keys when **Service** has focus. **Missing** identifies required fields on an enabled service. Enter moves to **Configuration depth**. Use the arrow keys to select **Auto** (the default), **Minimal**, **Normal**, **Intermediate** or **Advanced**. Tab moves through the form. Space toggles **Enabled** on Git applications. Fixed infrastructure roles remain enabled. The [shipped profile rules](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/owner-profiles.json) define defaults and requirements per service. The editor keeps changes in memory across selections. Reference a public or private GitHub repository by its credential-free HTTPS or SSH clone URL. Pin a commit with the full lowercase 40-character hash. Set the build context, Dockerfile or preset recipe, domain and container port. The environment file field is a workspace-relative reference such as `env/api.env`. The editor never opens that file. Keep credentials and environment contents outside the plan.

On an owner container, **Normal** exposes CPU shares and **Intermediate** adds the restart policy. **Advanced** on Laravel opens **APP_KEY · KeyForge**. Choose **Assign existing key** to require the service credential, or **Create if missing** to provision one during setup. Only the service reference and policy enter the plan. A conflicting key stops setup. Local development plans retain depth selections while their installed extension bindings control runtime values.

**Save draft** updates the plan atomically and preserves the original graph and catalog pin. On Unix, the editor requires a private file and writes mode `0600`. Use **Discard** or Escape to exit without saving. If another program changed the plan, return to **Plan** and reopen the new version before editing again. **Validate plan** checks the saved topology and source formats through InfrastructureBoot. A valid draft may still have missing source values. Deployment requires every enabled service to be complete.

**Prepare files** generates missing operator templates in the private workspace. **Set up server** returns the terminal to the packaged installer for interactive authorization. See the [Ubuntu setup guide](../../../Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/MAC-SETUP.md). On macOS or Linux, test the installation in a temporary directory. The menu test cancels before SSH and leaves saved desktop sessions alone.

```sh
bash Celestia.command --test
```

For tests using a full Linux Production build, run the following from the source root.

```sh
tests="$(mktemp -d)"
c++ -std=c++20 -ISource/Public -ISource/ThirdParty \
  Extensions/Core/CanvasCore/Tests/ServicePlanTests.cpp -o "$tests/plan-test"
mkdir -m 700 "$tests/work"
"$tests/plan-test" \
  Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/examples/ubuntu22-owner.infraboot \
  "$tests/work"
python3 -B Extensions/Core/CanvasCore/Tests/ClientMenuPty.py --planner
```
