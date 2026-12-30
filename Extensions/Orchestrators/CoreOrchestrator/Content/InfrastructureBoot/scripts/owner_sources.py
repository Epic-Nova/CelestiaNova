"""Resolve a reviewed commit on the Mac. No Git credential or dotenv enters a build context."""
import io
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
EXT = HERE.parents[4]
AUTH = EXT / "Services/NovaServices/NovaAuthenticationProviderService/Content/InfrastructureBoot"
LARAVEL = EXT / "Orchestrators/Hosting/Frameworks/LaravelOrchestrator/Content/InfrastructureBoot"
REPO = re.compile(r"(?:https://github\.com/|git@github\.com:)[a-zA-Z0-9_-]+/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\.git")
MAX_BYTES = 512 * 1024 * 1024


def git(*args, directory=None):
    command = ["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.allow=never",
               "-c", "protocol.https.allow=always", "-c", "protocol.ssh.allow=always",
               "-c", "http.followRedirects=false", *args]
    return subprocess.check_output(command, cwd=directory, timeout=300)


def head(repo):
    if not REPO.fullmatch(repo):
        raise ValueError("Expected a GitHub clone URL without credentials")
    value = git("ls-remote", "--exit-code", repo, "HEAD").split()[0].decode("ascii")
    if not re.fullmatch("[0-9a-f]{40}", value):
        raise ValueError("Review the remote HEAD")
    return value


def recipes(recipe):
    if recipe == "@celestia/auth":
        lines = (AUTH / "Dockerfile").read_text().splitlines()
        for i, line in enumerate(lines):
            match = re.match(r"COPY --from=(auth_runtime|laravel_runtime) (.*)", line)
            if match:
                folder = AUTH if match[1] == "auth_runtime" else LARAVEL
                fields = match[2].split()
                name = fields[-2]
                data=(folder/name).read_bytes()
                if name=="run-auth.sh":
                    # Preserve the project's complete first-run setup, then stop
                    # the one-shot job before supervisord takes over.
                    footer=b'exec supervisord -c /etc/auth-supervisord.conf'
                    if not data.rstrip().endswith(footer):
                        raise ValueError("Check Auth migration entrypoint")
                    data=data.rstrip()[:-len(footer)]+b'exit 0\n'
                yield name, data
                fields=[f for f in fields if not f.startswith("--chmod=")]
                fields[-2] = ".celestia/" + name
                lines[i] = "COPY " + " ".join(fields)
        # One-off migration job uses separate credentials. Long-lived replicas never run migrations.
        yield "Dockerfile", ("\n".join(lines)+"\n").encode()
    elif recipe in ("@celestia/laravel", "@celestia/portal"):
        kind = recipe.split("/")[1]
        yield "Dockerfile", (HERE/"owner"/(kind+".Dockerfile")).read_bytes()
        if kind == "laravel":
            for name in ("nginx.conf", "supervisor.conf"):
                yield name, (HERE/"owner"/name).read_bytes()


def context(repository, source, result):
    commit = source["ref"]
    tree = commit if source["context"] == "." else commit+":"+source["context"]
    recipe = source["dockerfile"]
    custom = recipe.startswith("@celestia/")
    found = False
    if not re.fullmatch("[0-9a-f]{40}",commit) or git("rev-parse","--verify","FETCH_HEAD^{commit}",directory=repository).decode().strip() != commit:
        raise ValueError("Git returned the wrong revision")
    for line in git("ls-tree","-r",tree,directory=repository).splitlines():
        # This repository ships an optional operator-only gitlink. It must not
        # enter the Laravel image or cause a second remote to receive credentials.
        if line.startswith(b"160000 ") and not (source["repository"].endswith("Epic-Nova/Everything-Gorgeous.git")
                and line == b"160000 commit 4774de861c59291c2c8a2d043049249ffcf21e0c\tscripts"):
            raise ValueError("Package submodules before deployment")
    with tempfile.TemporaryFile() as raw:
        subprocess.run(["git","archive","--format=tar",tree],cwd=repository,stdout=raw,timeout=300,check=True)
        if raw.tell() > MAX_BYTES:
            raise ValueError("Build context exceeds 512 MiB")
        raw.seek(0)
        with tarfile.open(fileobj=raw) as src, tarfile.open(result,"w") as out:
            for item in src:
                path = PurePosixPath(item.name)
                if path.is_absolute() or {"..",".git",".celestia"}.intersection(path.parts) or not (item.isdir() or item.isfile()):
                    raise ValueError("Refusing special path or symlink in build context")
                if item.isdir():
                    continue
                if path.name.startswith(".env") or path.name in (".gitmodules",".npmrc",".netrc","auth.json","id_rsa","id_ed25519") or path.suffix in (".key",".p12",".pfx"):
                    continue
                found |= item.name == recipe
                item.mode &= 0o755
                item.uid = item.gid = 0
                out.addfile(item,src.extractfile(item))
            if custom:
                for name, data in recipes(recipe):
                    found |= name=="Dockerfile"
                    entry = tarfile.TarInfo(".celestia/"+name)
                    entry.mode=0o755 if name.endswith(".sh") else 0o644
                    entry.size = len(data)
                    out.addfile(entry,io.BytesIO(data))
    if not found:
        raise ValueError("Missing selected Dockerfile")
    return ".celestia/Dockerfile" if custom else recipe


def fetch(source, result):
    repo, commit = source["repository"], source["ref"]
    if not REPO.fullmatch(repo) or not re.fullmatch("[0-9a-f]{40}",commit):
        raise ValueError("Use a GitHub clone URL and a pinned Git commit")
    with tempfile.TemporaryDirectory() as work:
        git("init","-q","--bare",directory=work)
        git("fetch","--no-tags","--depth=1",repo,commit,directory=work)
        return context(work,source,result)
