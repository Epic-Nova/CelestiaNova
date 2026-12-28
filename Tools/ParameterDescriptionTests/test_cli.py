#!/usr/bin/env python3
"""Check packaged Celestia parameter introspection and rejected declarations."""

import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile


def run(executable, *arguments):
    return subprocess.run(
        [str(executable), *arguments], capture_output=True, text=True, timeout=10
    )


def describe(executable, extension):
    result = run(executable, "--describe-parameters", extension, "--json")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def require_rejection(executable, extension, error):
    result = run(executable, "--describe-parameters", extension, "--json")
    assert result.returncode != 0 and not result.stdout, result.stdout
    assert error in result.stderr, result.stderr
    assert "sample-secret" not in result.stderr, result.stderr


def write_descriptor(root, name, schema):
    (root / f"{name}.json").write_text(
        json.dumps({"id": name, "file": f"lib{name}.so", "parameterSchema": schema}),
        encoding="utf-8",
    )


def check_inheritance(executable):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        extensions = root / "Extensions"
        extensions.mkdir()
        # The host resolves the executable before locating its descriptors.
        # Preserve its packaged library path while isolating the test schemas.
        (root / "bin").mkdir()
        launcher = root / "bin/CelestiaNova"
        shutil.copy2(executable, launcher)
        (root / "Binaries").symlink_to(executable.parent.parent / "Binaries", target_is_directory=True)

        inherited = {
            "key": "EXAMPLE",
            "label": "Example",
            "type": "boolean",
            "description": "Example item.",
            "secret": False,
            "injection": {"kind": "env-file", "target": "EXAMPLE"},
        }
        write_descriptor(extensions, "base", {"schema_version": 1, "required": [inherited]})
        write_descriptor(extensions, "child", {"schema_version": 1, "parents": ["base"]})
        assert describe(launcher, "child")["required"] == [inherited]

        with_default = {**inherited, "default": False}
        write_descriptor(
            extensions,
            "default-child",
            {"schema_version": 1, "parents": ["base"], "required": [with_default]},
        )
        assert describe(launcher, "default-child")["required"] == [with_default]
        write_descriptor(
            extensions,
            "conflicting-default",
            {"schema_version": 1, "parents": ["default-child"],
             "required": [{**inherited, "default": True}]},
        )
        require_rejection(launcher, "conflicting-default", "Conflicting parameter declaration")
        write_descriptor(
            extensions,
            "invalid-default",
            {"schema_version": 1, "required": [{**inherited, "default": "false"}]},
        )
        require_rejection(launcher, "invalid-default", "Invalid parameter default")
        write_descriptor(
            extensions,
            "secret-default",
            {"schema_version": 1,
             "required": [{**inherited, "type": "string", "secret": True, "default": "sample-secret"}]},
        )
        require_rejection(launcher, "secret-default", "Invalid parameter default")

        write_descriptor(
            extensions,
            "collision",
            {"schema_version": 1, "parents": ["base"], "optional": [inherited]},
        )
        require_rejection(launcher, "collision", "Conflicting parameter declaration")

        write_descriptor(
            extensions, "cycle-a", {"schema_version": 1, "parents": ["cycle-b"]}
        )
        write_descriptor(
            extensions, "cycle-b", {"schema_version": 1, "parents": ["cycle-a"]}
        )
        require_rejection(launcher, "cycle-a", "inheritance cycle")

        write_descriptor(
            extensions,
            "value",
            {"schema_version": 1, "required": [{**inherited, "value": "sample-secret"}]},
        )
        require_rejection(launcher, "value", "Unsupported metadata property")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python3 test_cli.py /path/to/packaged/bin/CelestiaNova")

    executable_path = Path(sys.argv[1]).resolve(strict=True)
    auth = describe(executable_path, "novaauthenticationproviderservice")
    assert auth["schema_version"] == 1
    assert auth["extension_id"] == "novaauthenticationproviderservice"
    required = {field["key"]: field for field in auth["required"]}
    assert required["APP_KEY"]["secret"] is True
    assert required["INFRA_AUTH_JWK_FILE"]["injection"] == {
        "kind": "file-path",
        "target": "INFRA_AUTH_JWK_FILE",
        "reference": "keyforge://auth-api/signing-jwk",
    }
    for identifier in [
        "novagatewayservice", "novaapiservice", "keyforge", "mariadborchestrator",
        "redisorchestrator", "rabbitmqorchestrator", "novacdnservice", "wireguardorchestrator",
    ]:
        report = describe(executable_path, identifier)
        assert report["extension_id"] == identifier
        assert isinstance(report["required"], list) and isinstance(report["optional"], list)

    mail = describe(executable_path, "stalwartorchestrator")
    assert {"WIREGUARD_PRIVATE_KEY", "STALWART_MAIL_ADDRESS", "KEYFORGE_PKI_ROOT"} <= {
        field["key"] for field in mail["required"]}
    assert "CELESTIA_COREDNS_RUNTIME_ROOT" in {
        field["key"] for field in describe(executable_path, "corednsorchestrator")["optional"]}
    require_rejection(executable_path, "unknown-extension", "Unknown extension")
    if os.name != "nt":
        check_inheritance(executable_path)
    print("Packaged parameter metadata and rejection checks passed.")
