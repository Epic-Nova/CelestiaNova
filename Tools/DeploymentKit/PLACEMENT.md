# Review a fleet placement

The owner approves a limited set of releases and destinations. The authenticated network operator selects a host in **Network management → Services → Deploy … → Review placement**. Choose Auto for the recommended destination. The confirmation shows the service, network, environment, deployment, package version, SHA-256, host and any new capacity estimate. The management worker accepts only the initial account. The Services view also requires management and package access to the internal network.

## Enable on the owner host

Install the matching Package Service, Registry, primary and client code together. Upgrade the dashboard controls with the existing upgrade_controls.py --management command from the enrolled Mac. Copy the reviewed checkout to the owner host with Tools/DeploymentKit present. As root, run the following from the InfrastructureBoot directory. This is separate from approving a service image build catalog.

~~~sh
python3 scripts/enable_services.py --placement /etc/celestia-owner/placement-policy.json
python3 -IB /usr/local/lib/celestia-owner/owner_placement.py --preview dns
~~~

Use a root-owned policy and private client files. Never grant the web container access to the Docker socket or provider credentials. Example values below are placeholders. The inventory producer publishes a fresh root-owned JSON object by atomic rename at inventory_file. Its keys are enrolled hosts. Each value contains the target network, environment and deployment, roles and runtimes arrays, free cpu_millis, memory_mib, disk_mib, latency_ms, observed_at in Unix seconds, healthy and draining booleans. If inventory_file is absent, values come from hosts. Empty, stale or mismatched inventory with scaling disabled leaves the action unavailable.

~~~json
{
  "package_client": "/etc/celestia-owner/package-reader.json",
  "fleet_client": "/etc/celestia-owner/fleet-client.json",
  "max_age_seconds": 120,
  "inventory_file": "/var/lib/celestia-owner-builds/observations.json",
  "hosts": {},
  "offerings": {
    "dns": {
      "network": "internal", "environment": "development", "deployment": "alpha",
      "role": "dns", "package": "net.epicnova.dns", "channel": "beta",
      "version": "1.0.0", "sha256": "REPLACE_WITH_THE_APPROVED_64_HEX_DIGEST",
      "runtime": "docker", "cpu_millis": 500, "memory_mib": 512, "disk_mib": 1024
    }
  },
  "scaling": {"enabled": false, "allow_aws": false, "providers": [], "max_nodes": 0, "monthly_budget_cents": 0},
  "capacity": {}
}
~~~

Both mTLS client files need ca_file, cert and key. The catalog reader has origin and catalog_token_file. The Fleet client has primaries, a current lease_file or election reader, fleet_registry and view_token_file. Grant the client only its approved hosts and assign/reconcile. Assignment pins the same target as primary approval. Confirmed requires the matching active version and SHA-256 from the registry. A production offering additionally requires production_approved to be true. The package publication gate is separate.

## Optional capacity

Auto ranks fresh, healthy, non-draining hosts by available capacity and latency. It prefers existing hosts, then approved Proxmox capacity, then approved AWS capacity. Manual choice only lists eligible existing hosts. Each new destination must have a unique ID under capacity and the same scope, roles, runtimes and resource fields as a host plus provider and cost_cents. The operator must explicitly enable scaling and list providers. The limits are conservative reservations based on operator estimates. They are not a cloud billing cap. Retire reservations only after reconciling actual provider resources.

- proxmox-vm and proxmox-lxc need origin, ca, token_file, node, template and vmid. The worker clones a full template, waits for completion, starts the clone and waits for enrollment. Use restricted template permissions and single-use enrollment. Never clone a live host identity.
- ec2 needs allow_aws, region, launch_template and a pinned template_version. Require IMDSv2 and a private network in the template. Use fresh enrollment at boot.
- fargate needs allow_aws, region, cluster, a versioned task_definition, package_sha256, subnets and security_groups. The approved task must pin the image built for that digest and include a health check. The worker starts one task without a public IP. AWS requires boto3 on the system Python and a scoped workload identity.

The timer polls receipts every minute. A crash during a provider request, an expired proposal or a stale digest leads to Review. Inspect the provider, Fleet and /var/lib/celestia-owner-builds/queue/placements.json before resolving it. An ambiguous request is never resubmitted automatically. The local tests cover the Primary review, worker, simulated providers and an mTLS package and registry pair. A live provider, an inventory exporter and production credentials are operator dependencies.
