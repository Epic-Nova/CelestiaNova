# Edit an Ubuntu owner plan

In the disconnected Celestia Nova client, choose **Plan**. Use an existing absolute workspace directory and an absolute path ending in `.infraboot`. Use a directory you own with no symbolic links or group/world write access. For a new file, set **Trusted catalog** to `owner`, leave **Offerings** empty and press **Create new plan**. The local preset includes all required infrastructure placements.

Choose **Edit services**. The list shows services with editable source settings. An asterisk marks enabled services that still need values. Use the arrow keys to select a service, Enter to edit, Space to toggle its enabled status and Tab to move through fields. The editor keeps changes in memory across selections. Reference a public or private GitHub repository by its credential-free HTTPS or SSH clone URL. Pin a commit with the full lowercase 40-character hash. Set the build context, Dockerfile or preset recipe, domain and container port. The environment file field is a workspace-relative reference such as `env/api.env`. The editor never opens that file. Keep credentials and environment contents outside the plan.

**Save draft** updates the plan atomically and preserves the original graph and catalog pin. On Unix, the editor requires a private file and writes mode `0600`. Use **Discard** or Escape to exit without saving. If another program changed the plan, return to **Plan** and reopen the new version before editing again. **Validate plan** checks the saved topology and source formats through InfrastructureBoot. A valid draft may still have missing source values. Deployment requires every enabled service to be complete.

To test after a Linux Production build, run these commands from the CelestiaNova root:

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
