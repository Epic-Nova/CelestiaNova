"""One immutable release per extension, with separate package and object transports."""

import argparse
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

import celestia_release as release


def check(condition):
    if not condition:
        raise ValueError("Invalid release, destination or transport")


def metadata(src):
    spec = json.loads((src / "extension.json").read_text())
    check(re.fullmatch("[a-f0-9]{64}", spec["sha256"]) and spec["schema"] == 2)
    script = src / (spec["sha256"] + ".js")
    check(
        script.is_file()
        and not script.is_symlink()
        and 0 < script.stat().st_size <= 262144
        and release.sha256_file(script) == spec["sha256"]
    )
    return spec, script


def pack(src, out, content=None, channel="canary"):
    spec, script = metadata(src)
    check(not out.exists() and not (src / "extension.json").is_symlink())
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        base = Path(tmp)
        stage = base / "source"
        stage.mkdir()
        shutil.copyfile(script, stage / script.name)
        shutil.copyfile(src / "extension.json", stage / "extension.json")
        if content:
            check(not content.is_symlink() and content.is_dir())
            for path in content.rglob("*"):
                check(
                    not path.is_symlink()
                    and not path.name.startswith(".")
                    and path.suffix.lower()
                    not in (".key", ".pem", ".pfx", ".p12", ".env", ".kdbx")
                    and path.name
                    not in ("owner.json", "id_rsa", "id_ed25519", "credentials")
                )
                if path.is_file():
                    target = stage / "content" / path.relative_to(content)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(path, target)
        deployment = {
            "schemaVersion": "1.0",
            "packageId": spec["id"],
            "version": spec["version"],
            "runtime": {
                "kind": "dashboard-extension",
                "surface": spec["surface"],
                "sha256": spec["sha256"],
            },
            "artifacts": [],
            "operations": [],
            "healthChecks": [{"kind": "extension-digest"}],
            "secrets": {"mode": "external-env-file", "requiredKeys": []},
        }
        manifest = base / "deployment.json"
        manifest.write_bytes(release.canonical_json(deployment))
        bundle = base / "outbox"
        bundle.mkdir()
        result = release.pack(
            stage,
            manifest,
            bundle / "package.zip",
            bundle / "release.json",
            channel,
            "web",
            "1.0.0",
            30,
        )
        release.safe_extract(bundle / "package.zip", base / "check")
        bundle.rename(out)
        return result


def publish(out, cfg, executable):
    config = json.loads(cfg.read_text())
    check(
        out.resolve().parent == Path(config["outbox"]).resolve()
        and not out.is_symlink()
    )
    check((out / "release.asc").stat().st_size > 0)
    with tempfile.TemporaryDirectory() as work:
        action = Path(work) / "action.json"
        action.write_text(
            json.dumps({"actions": [{"operation": "publish", "bundle": out.name}]})
        )
        subprocess.run(
            [
                executable,
                "--run-once",
                "--load-extension",
                "novapackageservice",
                "--package-admin",
                str(action),
            ],
            check=True,
            env={**os.environ, "CELESTIA_PACKAGE_CONFIG": str(cfg.resolve())},
        )


def exchange(origin, path, context, method, body, headers):
    url = urlsplit(origin)
    check(
        url.scheme == "https" and url.hostname and not url.username and not url.fragment
    )
    conn = http.client.HTTPSConnection(
        url.hostname, url.port, context=context, timeout=60
    )
    try:
        conn.request(method, path, body, headers)
        reply = conn.getresponse()
        data = reply.read(65537)
        check(200 <= reply.status < 300 and len(data) <= 65536)
        return data
    finally:
        conn.close()


def ticket(cfg, request):
    ctx = ssl.create_default_context(cafile=cfg["ca"])
    ctx.load_cert_chain(cfg["cert"], cfg["key"])
    payload = json.dumps(request).encode()
    return json.loads(
        exchange(
            cfg["storage"],
            "/storage/v1/transfers",
            ctx,
            "POST",
            payload,
            {"Content-Type": "application/json"},
        )
    )


def direct_upload(cfg, request, path):
    result = ticket(cfg, dict(request, operation="upload"))
    url = urlsplit(result["url"])
    check(
        "https://" + url.netloc == cfg["object_origin"]
        and url.scheme == "https"
        and url.path.startswith("/")
    )
    headers = result["headers"]
    check(set(headers) == {"Content-Length", "x-amz-checksum-sha256", "If-None-Match"})
    with path.open("rb") as source:
        exchange(
            result["url"],
            url.path + ("?" + url.query if url.query else ""),
            ssl.create_default_context(cafile=cfg.get("object_ca")),
            "PUT",
            source,
            headers,
        )
    verified = ticket(cfg, dict(request, operation="verify"))
    check(verified["verified"] is True and verified["sha256"] == request["sha256"])
    return verified


def stage(cfg, source, kind, approve=False):
    data = {name: cfg[name] for name in ("network", "environment", "deployment")}
    data["kind"] = kind
    if kind == "dashboard":
        data["extension"], source = metadata(source)
    check(source.is_file() and not source.is_symlink())
    data.update(sha256=release.sha256_file(source), size=source.stat().st_size)
    if not approve:
        return direct_upload(cfg, data, source)

    from cryptography.hazmat.primitives.serialization import load_pem_public_key
    import base64

    envelope = ticket(cfg, dict(data, operation="approve"))
    public = Path(cfg["signer_public_key"]).read_text()
    load_pem_public_key(public.encode()).verify(
        base64.b64decode(envelope["signature"], validate=True),
        envelope["manifest"].encode(),
    )
    manifest = json.loads(envelope["manifest"])
    check(
        all(
            manifest[k] == v
            for k, v in {
                **data["extension"],
                **{k: data[k] for k in ("network", "environment", "deployment")},
            }.items()
        )
    )
    dest = Path(cfg["catalog"])
    catalog = (
        json.loads(dest.read_text())
        if dest.exists()
        else {"policy": {"grants": []}, "key": public, "releases": {}}
    )
    check(catalog["key"] == public)
    grant = {
        name: manifest[name]
        for name in ("surface", "publisher", "id", "sha256", "capabilities")
    }
    surface = grant["surface"]
    catalog["policy"]["grants"] = [
        g for g in catalog["policy"]["grants"] if g["surface"] != surface
    ] + [grant]
    catalog["releases"][surface] = envelope
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as handle:
        handle.write(release.canonical_json(catalog))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(handle.name, dest)
    return {
        "approved": manifest["id"],
        "surface": surface,
        "digest": manifest["sha256"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    builder = commands.add_parser("pack")
    builder.add_argument("source", type=Path)
    builder.add_argument("outbox", type=Path)
    builder.add_argument("--content", type=Path)
    builder.add_argument(
        "--channel", choices=sorted(release.ALLOWED_CHANNELS), default="canary"
    )
    pub = commands.add_parser("publish")
    pub.add_argument("outbox", type=Path)
    pub.add_argument("--client", type=Path, required=True)
    pub.add_argument("--celestia", default="CelestiaNova")
    for action in ("upload", "approve"):
        cmd = commands.add_parser(action)
        cmd.add_argument("--client", type=Path, required=True)
        cmd.add_argument("source", type=Path)
        if action == "upload":
            cmd.add_argument(
                "--kind",
                choices=["dashboard", "package", "cdn", "spds"],
                default="dashboard",
            )
    args = parser.parse_args()
    if args.action == "pack":
        result = pack(args.source, args.outbox, args.content, args.channel)
    elif args.action == "publish":
        publish(args.outbox, args.client, args.celestia)
        return
    else:
        result = stage(
            json.loads(args.client.read_text()),
            args.source,
            getattr(args, "kind", "dashboard"),
            args.action == "approve",
        )
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except (
        OSError,
        ValueError,
        KeyError,
        release.ReleaseError,
        http.client.HTTPException,
        subprocess.CalledProcessError,
    ) as error:
        sys.exit(
            "Extension operation failed ("
            + type(error).__name__
            + "). Check scope, release, signing and origin."
        )
