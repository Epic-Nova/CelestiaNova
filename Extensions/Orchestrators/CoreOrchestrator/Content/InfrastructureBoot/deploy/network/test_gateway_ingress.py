"""Verify the two TLS roles and matching DNS, inventory and Traefik examples offline."""

import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


NETWORK = Path(__file__).resolve().parent
ASSETS = NETWORK.parents[1]
BASE = ("compose.yaml", "deploy/gateway-runtime.compose.yaml")
PRODUCTION = (*BASE, "deploy/gateway-production.compose.yaml")
DIRECT = "deploy/gateway-direct.compose.yaml"
PROXY = "deploy/gateway-host-proxy.compose.yaml"
CA = "deploy/gateway-private-ca.compose.yaml"


def compose(workspace, files, values, *, succeeds=True):
    command = [
        "docker", "compose", "--env-file", str(workspace / "empty.env"),
        "--project-directory", str(workspace), "-p", "gateway-ingress-test",
    ]
    for file in files:
        command.extend(("-f", str(ASSETS / file)))
    result = subprocess.run([*command, "config", "--format", "json"], env={**os.environ, "COMPOSE_PROFILES": "", **values},
                            capture_output=True, text=True, timeout=20)
    if not succeeds:
        assert result.returncode != 0
        return result.stderr
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["services"]


def published_ports(services):
    return {service: [(port["host_ip"], str(port["published"]), port["target"])
                      for port in details["ports"]]
            for service, details in services.items() if details.get("ports")}


def mounts(detail):
    return {mount["target"]: mount for mount in detail["volumes"]}


def verify_compose(workspace, health_host):
    base_values = {
        "CELESTIA_INFRASTRUCTURE_ASSETS": str(ASSETS),
        "CELESTIA_GATEWAY_RELEASE_DIRECTORY": str(workspace / "release"),
        "CELESTIA_GATEWAY_STATE_DIRECTORY": str(workspace / "state"),
        "CELESTIA_GATEWAY_VERIFIER_TOKEN_FILE": str(workspace / "verifier.token"),
        "CELESTIA_INSTANCE_INVENTORY_FILE": str(NETWORK / "gateway-inventory.example.json"),
        "CELESTIA_GATEWAY_INGRESS_ADDRESS": "192.0.2.10",
        "CELESTIA_GATEWAY_TLS_CERT_FILE": str(workspace / "tls" / "gateway-chain.pem"),
        "CELESTIA_GATEWAY_TLS_KEY_FILE": str(workspace / "tls" / "gateway-key.pem"),
        "CELESTIA_GATEWAY_TLS_HEALTH_HOST": health_host,
        "CELESTIA_HOST_PROXY_ROUTES_FILE": str(NETWORK / "host-proxy.routes.example.yml"),
        "CELESTIA_HOST_PROXY_CERT_DIRECTORY": str(workspace / "tls"),
        "CELESTIA_GATEWAY_CA_BUNDLE": str(workspace / "trust-bundle.pem"),
        "GATEWAY_AUTHORITY_URL": "https://authority.internal.example.test",
        "GATEWAY_PRIMARY_CATALOG_URL": "https://primary.internal.example.test/catalog",
        "GATEWAY_CATALOG_ENVIRONMENT": "development",
        "GATEWAY_CATALOG_DEPLOYMENT": "testing",
    }
    (workspace / "empty.env").touch()
    (workspace / ".runtime").mkdir()
    (workspace / ".runtime" / "auth.env").touch()
    direct = compose(workspace, (*PRODUCTION, DIRECT, CA), base_values)
    assert published_ports(direct) == {"gateway-runtime": [("192.0.2.10", "443", 8090)]}
    assert all("traefik" not in service.get("image", "") for service in direct.values())
    gateway = direct["gateway-runtime"]
    assert not gateway.get("depends_on")
    assert gateway["environment"]["GATEWAY_ALLOW_INTERNAL_HTTP"] == "false"
    assert gateway["environment"]["GATEWAY_AUTHORITY_URL"] == base_values["GATEWAY_AUTHORITY_URL"]
    assert gateway["environment"]["GATEWAY_PRIMARY_CATALOG_URL"] == base_values["GATEWAY_PRIMARY_CATALOG_URL"]
    assert gateway["environment"]["GATEWAY_CATALOG_ENVIRONMENT"] == "development"
    assert gateway["environment"]["GATEWAY_CATALOG_DEPLOYMENT"] == "testing"
    assert gateway["environment"]["GATEWAY_DEFAULT_HOST"] == health_host
    assert set(gateway["networks"]) == {"edge"}
    assert gateway["healthcheck"]["test"][-2:] == [
        f"{health_host}:443:127.0.0.1:8090", f"https://{health_host}/gateway/v1/status",
    ]
    assert "--insecure" not in gateway["healthcheck"]["test"]
    for setting in ("GATEWAY_TLS_CERT_FILE", "GATEWAY_TLS_KEY_FILE", "SSL_CERT_FILE", "CURL_CA_BUNDLE"):
        assert mounts(gateway)[gateway["environment"][setting]]["read_only"]
    assert mounts(gateway)["/run/secrets/workload-verifier-token"]["read_only"]
    assert mounts(gateway)["/etc/celestia/instances.json"]["read_only"]
    assert "Set the provisioned Gateway PEM private key" in compose(
        workspace, (*PRODUCTION, DIRECT), {**base_values, "CELESTIA_GATEWAY_TLS_KEY_FILE": ""}, succeeds=False,
    )

    proxied = compose(workspace, (*PRODUCTION, PROXY), base_values)
    assert published_ports(proxied) == {"gateway-host-proxy": [("192.0.2.10", "443", 8443)]}
    assert "GATEWAY_TLS_CERT_FILE" not in proxied["gateway-runtime"]["environment"]
    assert proxied["gateway-runtime"]["healthcheck"]["test"][-1] == "http://127.0.0.1:8090/gateway/v1/status"
    proxy = proxied["gateway-host-proxy"]
    assert set(proxy["networks"]) == {"edge"}
    assert set(proxy["depends_on"]) == {"gateway-runtime"}
    assert set(mounts(proxy)) == {"/etc/traefik/traefik.yml", "/etc/traefik/routes.yml", "/run/tls"}
    assert all(mount["read_only"] for mount in mounts(proxy).values())

    dev_values = {**base_values, "CELESTIA_INSTANCE_INVENTORY_FILE": "", "INFRA_GATEWAY_PORT": "",
                  **dict.fromkeys(("MARIADB_ROOT_PASSWORD", "MARIADB_USER", "MARIADB_PASSWORD",
                                   "REDIS_PASSWORD", "RABBITMQ_USER", "RABBITMQ_PASSWORD"), "placeholder")}
    dev = compose(workspace, (*BASE, "deploy/datastores.compose.yaml", "deploy/network.compose.yaml",
                             "deploy/auth.compose.yaml", "deploy/providers.compose.yaml", "deploy/dev-auth.compose.yaml"),
                  {**dev_values, "COMPOSE_PROFILES": "native,providers"})
    # The optional collector is packaged separately from the native release.
    pulse = ASSETS.parents[3] / 'Core/PulseCore/Content/Traefik'
    if pulse.is_dir():
        mounts_dir = str(workspace / "observations")
        with_probe = compose(workspace, (*PRODUCTION, PROXY, pulse/'pulse.compose.yaml'),
                             {**base_values, "PULSE_SNAPSHOT_DIR": mounts_dir})
        dev_probe = compose(workspace, (*BASE, "deploy/datastores.compose.yaml", "deploy/network.compose.yaml",
                            "deploy/auth.compose.yaml", "deploy/providers.compose.yaml", "deploy/dev-auth.compose.yaml",
                            pulse/'pulse-network.compose.yaml'),
                            {**dev_values, "COMPOSE_PROFILES": "native,providers", "PULSE_SNAPSHOT_DIR": mounts_dir})
        for config, original, service in ((with_probe, proxied, "gateway-host-proxy"),(dev_probe, dev, "gateway")):
            reader = config['pulse-traefik']
            assert reader['network_mode'] == 'service:' + service
            assert reader['read_only'] and reader['user'] == '10001:10001'
            assert published_ports(config) == published_ports(original)
            assert set(mounts(reader)) == {'/out'} and mounts(reader)['/out']['source'] == mounts_dir
        assert mounts(dev_probe['celestia-primary'])['/run/secrets/pulse-traefik/local']['read_only']
    assert published_ports(dev)["gateway"] == [("127.0.0.1", "18080", 8080)]
    assert not dev["gateway-runtime"].get("ports")
    assert dev["gateway-runtime"]["environment"]["GATEWAY_INSTANCE_DEV_HTTP_PORT"] == "18080"
    assert "gateway-host-proxy" not in dev


def verify_names():
    plan = json.loads((NETWORK / "gateway-dns.example.json").read_text(encoding="utf-8"))
    zone, = plan["zones"]
    origin = zone["name"]
    alias_records = {f"{record['name']}.{origin}": record["value"] for record in zone["records"]
                     if record["type"] == "CNAME"}
    ingress_host, = set(alias_records.values())
    address_records = [record for record in zone["records"] if record["type"] in {"A", "AAAA"}]
    assert address_records
    assert {f"{record['name']}.{origin}" for record in address_records} == {ingress_host}
    assert {ipaddress.ip_address(record["value"]).version for record in address_records} == {4, 6}

    inventory = json.loads((NETWORK / "gateway-inventory.example.json").read_text(encoding="utf-8"))
    pool, = inventory["shared_routes"]
    assert len(inventory["instances"]) == 2
    private_upstreams = {item["route"]["upstream"] for item in inventory["instances"]}
    assert len(private_upstreams) == 2 and all(origin.startswith("https://") for origin in private_upstreams)
    for item in inventory["instances"]:
        assert item["service"] == pool["service"]
        assert (item["route"]["environment"], item["route"]["deployment"]) == (pool["environment"], pool["deployment"])
    registered = {item["route"]["public_origin"].removeprefix("https://") for item in inventory["instances"]}
    shared = {item["hostname"] for item in inventory["shared_routes"]}
    assert set(alias_records) == registered | shared

    static = (NETWORK / "host-proxy.yml").read_text(encoding="utf-8")
    proxy_routes = (NETWORK / "host-proxy.routes.example.yml").read_text(encoding="utf-8")
    assert "/etc/traefik/routes.yml" in static
    assert "docker:" not in static
    host_matchers = set(re.findall(r"Host\(`([a-z0-9.-]+)`\)", proxy_routes))
    assert host_matchers == {*alias_records, ingress_host}
    assert "HostRegexp" not in proxy_routes
    assert "passHostHeader: true" in proxy_routes
    assert "sniStrict: true" in proxy_routes
    assert "retry" not in proxy_routes.lower()
    assert 'Method(`POST`) && Path(`/api/auth/v1/native-login/device-token`)' in proxy_routes
    assert "serversTransport: local-device-poll" in proxy_routes
    assert "responseHeaderTimeout: 25s" in proxy_routes
    assert "responseHeaderTimeout: 10s" in proxy_routes
    assert "writeTimeout: 30s" in static

    if len(sys.argv) > 1:
        rendered = json.loads(subprocess.check_output(
            [sys.argv[1], "plan", str(NETWORK / "gateway-dns.example.json")], text=True, timeout=5,
        ))
        text = rendered["zones"][f"{origin}.zone"]
        for hostname, target in alias_records.items():
            owner = hostname.removesuffix(f".{origin}")
            assert f"{owner} 60 IN CNAME {target}." in text.splitlines()
    return ingress_host


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="gateway-ingress-test-") as tmp:
        verify_compose(Path(tmp), verify_names())
    print("Dedicated Gateway TLS, optional Traefik TLS, Dev routing and DNS alignment passed.")
