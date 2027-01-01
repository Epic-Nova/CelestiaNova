"""Disposable browser-test backend. A real mTLS Primary with local test claims only."""
import base64
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import ssl
import sys
import tempfile
import time
from unittest.mock import patch

import test_mesh_control as mesh
import dashboard
import dashboard_ops
import dashboard_keys
import dashboard_sites
from server_registry import write_json


def sample(root):
    networks = {
        "internal": dict(party="internal", label="Core infrastructure", owner="Network operations"),
        "first": dict(party="first", label="Epic Nova", owner="Epic Nova"),
        "partner": dict(party="second", label="Partner sandbox", owner="Studio"),
        "client": dict(party="third", label="Demo tenant", owner="Customer"),
    }
    sites = root / "sites"
    sites.mkdir(mode=0o700)
    cfg = dict(schema_version=1, networks=networks, operators={mesh.OWNER: dict(
        networks=list(networks), keys=True, packages=True, owner_routes=True, menus=["vpn", "certificates"], sites=["client"], profiles={})},
        sites=dict(root=str(sites), integrations={"legal_url": "https://legal.example.test/banner",
                  "account_url": "https://portal.example.test/network/?account-settings=open"},
                  zones={"customer.test": dict(network="client", subdomains=True,
                         addresses=["192.0.2.10"], nameservers=["ns1.example.test", "ns2.example.test"])}),
        packages={"stalwart":"sha256:"+64*"d", "novaverse":"sha256:" + 64*"a"},
        catalog=dict(version=1, mail_admin=True, packages={"stalwart":dict(digest="sha256:"+64*"d"), "novaverse": dict(domain="app.customer.test", digest="sha256:" + 64*"a",
                    repository="https://github.com/Test/Website.git", ref=40*"b", context=".")}),
        delegation=str(root/"delegation.json"),
        operations={"profiles": {}})
    for i, (network, kind, label) in enumerate([
        ("internal", "gateways", "Frankfurt ingress"), ("internal", "gateways", "Amsterdam ingress"),
        ("first", "mail", "mail.example.test"), ("first", "dns", "ns.example.test"),
        ("first", "backups", "Encrypted backups"), ("partner", "dns", "partner.example.test"),
        ("client", "dns", "customer.test"), ("internal", "fleet", "Ubuntu base"),
        ("internal", "backups", "Staging mirror"), ("partner", "fleet", "Studio API")]):
        key = "test" + str(i)
        folder = root / key
        folder.mkdir(mode=0o700)
        profile = dict(network=network, kind=kind, label=label, directory=str(folder), commands=[])
        cfg["operations"]["profiles"][key] = profile
        cfg["operators"][mesh.OWNER]["profiles"][key] = []
    observe(cfg)
    return cfg


def owner_servers(cfg, registry):
    """Opt-in owner ACL and pinned release fixtures. No server starts pre-approved."""
    registry.config["owner_account"] = mesh.OWNER
    grant = cfg["operators"][mesh.OWNER]
    grant.update(servers=True, storage=True)
    grant["menus"].extend(["servers", "storage"])
    for ring in ("second", "third"):
        cfg["networks"][ring] = dict(party=ring, label=ring.capitalize() + " party")
        grant["networks"].append(ring)
    catalog = cfg["catalog"]
    for role, pin in (("cdn", "c"), ("package-service", "e")):
        image = "sha256:" + pin * 64
        cfg["packages"][role] = image
        catalog["packages"][role] = dict(digest=image)
    catalog["containers"] = {"novaverse": "cn-owner-novaverse", "cdn": "cn-storage-cdn-1",
                              "package-service": "cn-owner-package-service"}
    catalog["service_access"] = dict(cdn=dict(state="configured", tested=True, api_access="vpn",
        delivery_access="public", public_urls=["https://cdn.epicnova.net"], vpn_urls=[],
        vpn_profile="storage", vpn_scope="Shared", vpn_ip="10.77.242.1"))


def observe(cfg):
    """Match the worker's full revision format and refresh interval for long browser tests."""
    now = int(time.time())
    for key, profile in cfg["operations"]["profiles"].items():
        binding = dashboard_ops.binding(profile)
        status = "degraded" if profile["label"] == "Staging mirror" else "healthy"
        write_json(Path(profile["directory"]) / "snapshot.json", dict(
            binding=binding, profile=key, revision=dashboard_ops.digest([binding, status, "1.0.0"]),
            status=status, observed=now, attributes=[{"label": "Version", "value": "1.0.0"}],
            detail="Test deployment", actions=[]))


def serve():
    with tempfile.TemporaryDirectory() as work, ExitStack() as cleanup:
        root = Path(work)
        path = root / "dashboard.json"
        cfg = sample(root)
        with patch.dict(os.environ, CELESTIA_DASHBOARD_FILE=str(path)), mesh.fixture() as (env, server, auth, acl):
            if os.environ.get("TEST_OWNER_SERVERS") == "1":
                owner_servers(cfg, server.control.registry)
                # Isolated fixture for the authenticated worker recipe form. The real TLS
                # handshake and proof renewal are covered by test_dashboard_servers.
                import dashboard_servers as hosts
                registry = server.control.registry
                registry.config["listener"] = dict(enrollment_ca="a"*64)
                data = hosts.inventory(registry)
                now = registry.now()
                data["servers"]["edge-01"] = dict(site="fra-1", rings=["first", "third"], fingerprint="b"*64,
                    proof=dict(at=now, until=now+900, authority="a"*64))
                hosts.save(registry, data, registry.snapshot(primary=True)["term"])
            if os.environ.get("TEST_OWNER_MANAGEMENT"):
                import dashboard_traefik
                reader = root / 'pulse-traefik'
                (reader / 'ingress').mkdir(parents=True)
                cleanup.enter_context(patch.object(dashboard_traefik, 'ROOT', reader))
                collect = dashboard_traefik.observations
                def measurements():
                    # Refresh the passive host fixture even for slow browser runs.
                    timestamp = int(time.time()*1000)
                    data = [2,60,120,4,6,.042,.1]
                    write_json(reader/'ingress/samples-v1.json',dict(version=1,streams=[
                        ['traefik.gateway-tls',key,dashboard_traefik.UNITS[key],[[timestamp,value]]]
                        for key,value in zip(('state','window','requests','http.4xx','http.5xx',
                                              'duration.mean','duration.p95.upper'),data)]))
                    return collect()
                cleanup.enter_context(patch.object(dashboard_traefik, 'observations', measurements))
                grant = cfg["operators"][mesh.OWNER]
                grant.update(management=True, vpn=True, mail=True, ingress=True)
                grant["menus"].append("gateways")
                cfg["packages"]["auth-api"]="sha256:"+64*"f"
                # Exercise the actual DNS schema, prepare, one-use approval and readback
                # with an isolated upstream in place of a Cloudflare account.
                sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'scripts'))
                import dashboard_dns
                from test_owner_dns import SCHEMA, POLICY, FakeApi, dns
                from test_owner_dns import values, body
                public=FakeApi()
                for i, (name,kind,value) in enumerate((
                        ('api','A','1.1.1.1'), ('www','AAAA','2606:4700:4700::1111'),
                        ('assets','CNAME','edge.example.net'), ('@','MX','10 mail.example.net'),
                        ('_submission._tcp','SRV','10 5 587 mail.example.net'),
                        ('managed','CNAME','managed-origin.example.net')),4):
                    record=body(values(name=name,type=kind,value=value))
                    public.rows.append(dict(record,id=str(i)*32,modified_on='2027-01-01',locked=name=='managed'))
                broker=dns.Broker(SCHEMA,dict(POLICY,account=mesh.OWNER),public)
                cfg['operators'][mesh.OWNER]['sites'].append('first')
                cfg['operators'][mesh.OWNER]['dns']=['first']
                cleanup.enter_context(patch.object(dashboard_dns,'rpc',lambda ops, account, **command:
                    broker.handle(dict(networks=ops['dns'],account=account,**command))))
                devices = []
                def vpn(account, **change):
                    assert account == mesh.OWNER
                    if not change:
                        return dict(available=True,assignment=True,devices=devices)
                    assert change["jti"] == auth.claims["jti"]
                    if change["command"]=="vpn.create":
                        assert change["device"]=="lab" and change["otp"]=="000000"
                        target = None
                        if change.get("target"):
                            assert change["target"] == "alice@example.test"
                            target = dict(id="10000000-0000-0000-0000-000000000001", name="Alice", email=change["target"])
                        devices.append(dict(device="lab",id="b"*64,address="10.77.241.2/32",target=target))
                        return dict(filename="vpn-123456789ab.conf",data=base64.b64encode(b"[Interface]\n# lab").decode())
                    assert change["command"]=="vpn.revoke" and change["id"]=="b"*64
                    devices.clear()
                    return dict(revoked=True)
                cleanup.enter_context(patch.object(dashboard_keys, "_vpn_request",vpn))
                domains = {"customer.test": dict(present=True, users=["alice"], revision="a"*64),
                           "example.test": dict(present=False, users=[], revision="b"*64)}
                def services(account, **change):
                    assert account == mesh.OWNER
                    if change.get("mail") == "view":
                        return domains
                    if change.get("mail") == "apply":
                        domain = domains[change["domain"]]
                        assert change["revision"] == domain["revision"] and change["until"] > time.time()
                        action, fields = change["action"], change["fields"]
                        domain["revision"] = dashboard_ops.digest(domain)
                        if action == "mail.domain-create":
                            assert not domain["present"] and not fields
                            domain["present"] = True
                            return dict(message="Created mail domain.")
                        assert domain["present"]
                        if action == "mail.user-create":
                            assert fields["name"] not in domain["users"]
                            domain["users"].append(fields["name"])
                            return dict(message="Created mailbox.", credential="Z"*43)
                        assert action == "mail.user-password" and fields["user"] in domain["users"]
                        return dict(message="Changed mailbox password.", credential="Z"*43)
                    if change.get("services")=="view":
                        from owner_services import resource
                        spec = dict(network='internal',name='Test service',dependencies=['KeyForge','ContentForge'],
                                    binaries=['Built-in'],packages={'game':'local'},env={'TOKEN':['keyforge://test/token']})
                        return [resource('test',spec,{})]
                    if change.get("action")=="build.image":
                        assert change["fields"]==dict(name='sample',args='[]',binary='Built-in',packages='game',
                                                      env='{"TOKEN":"keyforge://test/token"}')
                        return "Test image built."
                    if change:
                        if change["role"]=="auth-api":
                            assert change["action"]=="rotation.run" and change["fields"]=={"backup":"On"}
                            return "Rotation approved in test vault."
                        assert change["role"] == "novaverse" and change["action"] == "forge.create"
                        assert change["fields"] == {"alias":"rotation-2"}
                        return "Version created in test vault."
                    return {"novaverse": dict(weight=1024, supports_weight=True, restart="unless-stopped", status="running",
                             health="healthy", versions={"current":"0000111122223333", "next":"1111222233334444"},
                             candidate="", revision="c"*64),
                            "auth-api":dict(weight=1024, supports_weight=True, restart="unless-stopped", status="running",
                             health="healthy", versions={"current":"0000111122223333", "next":"1111222233334444"},
                             candidate="next", revision="d"*64,
                             rotation=dict(status="Checked",busy=False,enabled=True,ready=True,count=17))}
                cleanup.enter_context(patch.object(dashboard, "management", services))
            verification = {}
            if os.environ.get("CELESTIA_TEST_RUNTIME"):
                from test_dashboard_keys import KeyForgeLab
                lab = KeyForgeLab(cleanup)
                lab.start(auth.claims["jti"], include_root=True)
                cfg["keys"] = lab.worker
                verification = dict(otp=lab.issuer.code, profileDigest=lab.profile_digest)
            else:
                authority = root / "certs" / "authority"
                authority.mkdir(parents=True)
                authority.parent.chmod(0o700)
                cert = Path(env["GATEWAY_MESH_CA_FILE"]).read_bytes()
                (authority / "ca.pem").write_bytes(cert)
                digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.decode())).hexdigest()
                cfg["keys"] = dict(root=str(root), pki=str(authority.parent), roots={"first": digest})
                write_json(root / "policy.json", dict(networks={"first": {mesh.OWNER: ["network-admin"]}}))
            write_json(path, cfg)
            server.control.registry.commit_observations([
                (("auth-api", row["id"]), (2, row["instance_revision"]), "healthy", "1.0.0", int(time.time()))
                for row in server.control.registry.snapshot()["instances"]])
            encoded = base64.urlsafe_b64encode(json.dumps(auth.claims).encode()).decode().rstrip("=")
            mesh.TOKEN = "fixture." + encoded + ".signature"

            def lookup(name, record):
                if record == "NS":
                    return {"ns1.example.test", "ns2.example.test"}
                if record == "A":
                    return {"192.0.2.10"}
                if record == "TXT":
                    domain = name.removeprefix("_celestia.")
                    return {json.loads((root / "sites" / domain / "site.json").read_text())["challenge"]}
                return set()

            with patch.object(dashboard_sites, "lookup", lookup):
                print(json.dumps(dict(env=env, token=mesh.TOKEN, account=mesh.OWNER, **verification)), flush=True)
                while not select.select([sys.stdin], [], [], 30)[0]:
                    observe(cfg)


if __name__ == "__main__":
    def terminate(signum, frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, terminate)
    os.umask(0o077)
    serve()
