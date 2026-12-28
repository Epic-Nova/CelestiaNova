"""Fresh cluster, fail-closed bootstrap, reuse and protected key import.

Optional second argument: Auth-API checkout with Composer dependencies, for
an offline interop test in two PHP processes. Set CELESTIA_TEST_PHP to a
local PHP 8.4 executable with mbstring or use the preloaded Docker image.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def laravel(vendor, path, operation, data):
    php = r"""
        require $argv[2];
        $key=base64_decode(substr(file_get_contents($argv[3]),7),true);
        $crypt=new Illuminate\Encryption\Encrypter($key,'AES-256-CBC');
        $input=stream_get_contents(STDIN);
        echo $argv[1]=='encrypt' ? $crypt->encryptString($input) : $crypt->decryptString($input);
    """
    if cli := os.environ.get("CELESTIA_TEST_PHP"):
        return subprocess.run([cli, "-r", php, operation, vendor / "autoload.php", path],
                              timeout=30, input=data, capture_output=True, check=True).stdout
    return subprocess.run(["docker", "run", "--rm", "-i", "--network=none", "--read-only", "--pull=never",
                           "-v", f"{vendor}:/app/vendor:ro", "-v", f"{path}:/run/app-key:ro",
                           "--entrypoint", "php", "laravelsail/php84-composer:latest", "-r", php, operation,
                           "/app/vendor/autoload.php", "/run/app-key"],
                          timeout=120, input=data, capture_output=True, check=True).stdout


def run(root, package):
    seeds, old = root / "seeds", root / "old"
    seeds.mkdir()
    old.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("KEYFORGE_", "CELESTIA_"))}
    env.update(KEYFORGE_SEED_ROOT=str(seeds), KEYFORGE_IMPORT_DIRECTORY=str(old),
               CELESTIA_LOG_DIRECTORY=str(root / "logs"))

    def seed(cluster, provision, fail=False):
        plan = root / "plan"
        plan.write_text(json.dumps(dict(service="authkey", cluster=cluster, provision=provision)))
        cmd = [package / "bin/CelestiaNova", "--run-once", "--load-extension", "keyforge",
               "--status-file", root / "status", "--keyforge-seed", plan]
        result = subprocess.run(cmd, text=True, capture_output=True, timeout=30, cwd=package, env=env)
        assert result.returncode == int(fail) and "base64:" not in result.stdout + result.stderr
        if not fail:
            directory = seeds / ("authkey-" + cluster)
            assert json.loads((directory / "auth-bindings.json").read_text()) == {
                "APP_KEY": f"keyforge://content/auth-api/{cluster}/app-key"}
            return directory / f"keyforge_content-auth-api-{cluster}-app-key"

    shared = seed("stage", "new")
    original = shared.read_bytes()
    assert original == seed("stage", "new").read_bytes()
    assert original != seed("other", "new").read_bytes()
    seed("stage", "import", fail=True)
    (old / "auth-app-key").write_bytes(b"bad")
    seed("restore", "import", fail=True)
    (old / "auth-app-key").write_bytes(original)
    restored = seed("restore", "import")
    assert restored.read_bytes() == original
    module = Path(__file__).resolve().parents[3] / "Orchestrators/CoreOrchestrator/Content/InfrastructureBoot/scripts/auth-key.mjs"
    check = """
        import assert from 'node:assert/strict';
        import {writeFileSync} from 'node:fs';
        const {sharedAuthKey,verifyExistingAuthKey}=await import(process.argv[1]);
        const key = sharedAuthKey();
        assert.equal(key.length,51);
        assert.throws(() => sharedAuthKey({CELESTIA_AUTH_CLUSTER:'stage'}));
        assert.throws(() => sharedAuthKey({...process.env, CELESTIA_AUTH_CLUSTER:'other'}));
        writeFileSync('auth.env','APP_KEY='+key+'\\n',{mode:0o600});
        verifyExistingAuthKey('auth.env',key);
        assert.throws(() => verifyExistingAuthKey('auth.env','different'));
    """
    subprocess.run(["node", "--input-type=module", "-e", check, module.as_uri()], cwd=root,
                   env=dict(env, CREDENTIALS_DIRECTORY=str(shared.parent), CELESTIA_AUTH_CLUSTER="stage"), check=True)
    print("Shared Auth key, independent cluster, retained key, protected import and bootstrap passed.")
    if len(sys.argv) > 2:
        vendor = Path(sys.argv[2]).resolve() / "vendor"
        profile = b"[Interface]\n# offline-test\n[Peer]\n"
        sealed = laravel(vendor, shared, "encrypt", profile)
        assert profile not in sealed and laravel(vendor, restored, "decrypt", sealed) == profile
        print("Laravel encryption across two isolated PHP processes passed.")


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp), Path(sys.argv[1]).resolve())
