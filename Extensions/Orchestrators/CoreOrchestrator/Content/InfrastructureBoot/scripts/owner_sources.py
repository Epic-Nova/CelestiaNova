"""Resolve a reviewed commit on the Mac. No Git credential or dotenv enters a build context."""
import contextlib
import gzip
import io
import json
import os
import posixpath
from owner_language import tr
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
TREE = re.compile(r"(https://github\.com/[a-zA-Z0-9_-]+/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*)/tree/([A-Za-z0-9_][A-Za-z0-9_.-]*)/(.+)")
CONTEXT = re.compile(r"(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*/)*[a-zA-Z0-9_][a-zA-Z0-9_.-]*")
SHA = re.compile("[0-9a-f]{40}")
MAX_BYTES = 512 * 1024 * 1024


class BuildInputError(ValueError):
    """Safe preflight diagnostics, restricted to validated paths and known filenames."""


def check_draft(workspace, path, *, summary=False):
    """Use the same value-free diagnostics as Canvas. Never echo Node stderr."""
    try:
        args = ["node", HERE/"control.mjs", workspace, "owner-check", path, "owner"]
        if summary:
            args.append("profile-summary")
        proc = subprocess.run(args,
                              cwd=HERE, capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
    except FileNotFoundError:
        raise BuildInputError(tr('Install Node.js 22+ and reopen the menu.', "Node.js fehlt. Installiere Node.js 22+ und öffne das Menü erneut.")) from None
    except subprocess.TimeoutExpired:
        raise BuildInputError(tr('Local plan validation timed out.', "Die lokale Planprüfung hat zu lange gedauert.")) from None
    line = proc.stdout.removesuffix(b"\n")
    if summary and proc.returncode == 0 and len(line)<65536:
        return json.loads(line)
    if len(line) < 1024 and all(32 <= ch <= 126 for ch in line):
        if proc.returncode == 0 and line.startswith(b"Plan validated. "):
            return
        if proc.returncode == 1 and line.startswith(b"Plan rejected. "):
            raise BuildInputError(line.decode("ascii"))
    raise BuildInputError(tr('Plan validation unavailable. Check Node.js 22+ and rebuild Celestia.', "Planprüfung nicht verfügbar. Prüfe Node.js 22+ und baue Celestia neu."))


def git(*args, directory=None):
    command = ["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.allow=never",
               "-c", "protocol.https.allow=always", "-c", "protocol.ssh.allow=always",
               "-c", "http.followRedirects=false", *args]
    return subprocess.check_output(command, cwd=directory, timeout=300,
        stderr=subprocess.DEVNULL if os.environ.get('CELESTIA_OWNER_CANVAS')=='1' else None)


def head(repo, branch=None):
    if not REPO.fullmatch(repo):
        raise ValueError("Expected a GitHub clone URL without credentials")
    if branch is not None and (not CONTEXT.fullmatch(branch) or '..' in branch or
                               any(part.endswith(('.', '.lock')) for part in branch.split('/'))):
        raise ValueError("Invalid Git branch")
    ref = "refs/heads/"+branch if branch else "HEAD"
    answer = git("ls-remote", "--exit-code", repo, ref).decode("ascii").split()
    if len(answer)!=2 or not SHA.fullmatch(answer[0]) or answer[1]!=ref:
        raise ValueError("Review the remote revision")
    return answer[0]


def location(source):
    repo = source["repository"]
    link = TREE.fullmatch(repo)
    if link:
        base, branch, folder = link.groups()
        if not CONTEXT.fullmatch(folder):
            raise ValueError("Invalid project directory")
        return base+".git", branch, folder
    if not REPO.fullmatch(repo):
        raise ValueError("Invalid GitHub repository")
    branch = "master" if repo.endswith(("/Epgenix/Portfolio.git", ":Epgenix/Portfolio.git")) else None
    return repo, branch, source["context"]


def recipes(recipe, api_domain=''):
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
                    # An upgrade may apply pending migrations, never repeat first-owner seeds.
                    header=b'#!/bin/sh\nset -eu\n'
                    if not data.startswith(header):
                        raise ValueError("Check Auth migration header")
                    data=header+b"""if [ "${CELESTIA_AUTH_REPLICA:-}" = migrate ]; then
    for db in AuthConnection RestrictionsConnection; do
        php artisan migrate --database="$db" --path="database/migrations/$db" --force --no-interaction
    done
    php artisan infra:seed-auth --reconcile-owner --no-interaction
    php artisan auth:permissions --sync --no-interaction
    php artisan nova:publish-api-schema --no-interaction
    exit 0
fi
"""+data[len(header):]
                yield name, data
                fields=[f for f in fields if not f.startswith("--chmod=")]
                fields[-2] = ".celestia/" + name
                lines[i] = "COPY " + " ".join(fields)
        # One-off migration job uses separate credentials. Long-lived replicas never run migrations.
        yield "Dockerfile", ("\n".join(lines)+"\n").encode()
    elif recipe == "@celestia/astro":
        if api_domain and not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]*\.)+[a-z]{2,63}",api_domain):
            raise ValueError("Invalid public API domain")
        origin = "https://"+api_domain if api_domain else ""
        # Include only the reviewed public origin in the build digest. Never pass dotenv to Docker build.
        template = (HERE/"owner/astro.Dockerfile").read_bytes()
        yield "Dockerfile", template.replace(b"ARG PUBLIC_API_URL\n",b"ARG PUBLIC_API_URL="+origin.encode("ascii")+b"\n")
        yield "astro-nginx.conf", (HERE/"owner/astro-nginx.conf").read_bytes()
    elif recipe in ("@celestia/laravel", "@celestia/portal"):
        kind = recipe.split("/")[1]
        yield "Dockerfile", (HERE/"owner"/(kind+".Dockerfile")).read_bytes()
        if kind == "laravel":
            for name in ("nginx.conf", "supervisor.conf"):
                yield name, (HERE/"owner"/name).read_bytes()


@contextlib.contextmanager
def docker_context(path):
    # Buildx sniffs stdin before applying --file. A leading Git PAX header
    # can look like a plaintext Dockerfile. Give every archive gzip magic,
    # without embedding a local filename or clock in its content digest.
    with path.open('wb') as raw, gzip.GzipFile(filename='', mode='wb', fileobj=raw,
                                               compresslevel=1, mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode='w|') as archive:
            yield archive


PORTAL_SRC = "apps/network-portal/src/"
SCHEMA_IMPORT = re.compile(
    rb"""\b(?:from\s*|import\s*(?:\(\s*)?)['"]((?:\.\.?/)+schemas/[A-Za-z0-9._/-]+\.json)['"]"""
)


def check_portal_schemas(archive):
    """Check literal schema imports in the filtered tar, never in the working tree."""
    files = {member.name: member for member in archive if member.isfile()}
    for name, module in files.items():
        if not name.startswith(PORTAL_SRC) or not name.endswith((".ts", ".js", ".astro", ".mjs", ".tsx")):
            continue
        with archive.extractfile(module) as stream:
            for path in SCHEMA_IMPORT.findall(stream.read()):
                target = posixpath.normpath(posixpath.join(posixpath.dirname(name), path.decode("ascii")))
                if target not in files:
                    # Credential exclusions always win, even for nested UI files.
                    raise BuildInputError(tr(
                        "A portal schema is missing from the filtered build. Check the release and reserved filenames.",
                        "Im gefilterten Portal-Build fehlt ein Schema. Prüfe die Version und reservierte Dateinamen."))


GATEWAY_REPORTER = b"""
[program:gateway-status]
directory=/srv/site
command=/bin/sh /srv/site/scripts/gateway-status.sh
autorestart=true
stopasgroup=true
killasgroup=true
redirect_stderr=true
stdout_logfile=/dev/fd/1
stdout_logfile_maxbytes=0
"""


def context(repository, source, result, *, api_domain=''):
    commit = source["ref"]
    if source["context"] != "." and not CONTEXT.fullmatch(source["context"]):
        raise ValueError("Expected a relative Git build context")
    tree = commit if source["context"] == "." else commit+":"+source["context"]
    recipe = source["dockerfile"]
    custom = recipe.startswith("@celestia/")
    found = False
    if not SHA.fullmatch(commit) or git("rev-parse","--verify","FETCH_HEAD^{commit}",directory=repository).decode().strip() != commit:
        raise ValueError("Git returned the wrong revision")
    try:
        kind = git("cat-file","-t",tree,directory=repository).strip()
    except subprocess.CalledProcessError:
        raise BuildInputError("Build folder not found. Check spelling and case: "+source["context"]) from None
    if kind != (b"commit" if tree==commit else b"tree"):
        raise BuildInputError("Expected a project folder: "+source["context"])
    required = {
        "@celestia/astro": {"package.json","package-lock.json"},
        "@celestia/laravel": {"composer.json","artisan","public/index.php"},
    }.get(recipe,set())
    # Novaverse imports this document via Vite. Its unanchored export-ignore
    # rule also hides the nested changelog. Restore only this regular Git blob.
    legal = "Legal/CHANGELOG.md"
    restore = False
    novaverse = (source.get("repository") in ("https://github.com/Epic-Nova/Novaverse-Website.git",
                                              "git@github.com:Epic-Nova/Novaverse-Website.git")
                 and tree == commit and recipe == "@celestia/laravel")
    reporter_files = {"scripts/gateway-status.sh", "app/Console/Commands/ReportCelestiaGateway.php"}
    for line in git("ls-tree","-r",tree,directory=repository).splitlines():
        if novaverse and line.startswith(b"100644 blob ") and line.endswith(b"\t"+legal.encode()):
            restore = True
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
        with tarfile.open(fileobj=raw) as src, docker_context(result) as out:
            for item in src:
                path = PurePosixPath(item.name)
                if path.is_absolute() or {"..",".git",".celestia"}.intersection(path.parts) or not (item.isdir() or item.isfile()):
                    raise ValueError("Refusing special path or symlink in build context")
                if item.isdir():
                    continue
                if path.name.startswith(".env") or path.name in (".gitmodules",".npmrc",".netrc","auth.json","id_rsa","id_ed25519") or path.suffix in (".key",".p12",".pfx"):
                    continue
                if item.name == legal:
                    restore = False
                found |= item.name == recipe
                required.discard(item.name)
                reporter_files.discard(item.name)
                # Git archives of a subtree otherwise carry the time of extraction.
                if tree != commit:
                    item.mtime = 0
                    item.pax_headers.pop("mtime",None)
                item.mode &= 0o755
                item.uid = item.gid = 0
                out.addfile(item,src.extractfile(item))
            if restore:
                content = git("cat-file","blob",commit+":"+legal,directory=repository)
                entry = tarfile.TarInfo(legal)
                entry.size = len(content)
                out.addfile(entry,io.BytesIO(content))
            if required:
                raise BuildInputError("Missing files in "+source["context"]+": "+", ".join(sorted(required)))
            if custom:
                for name, data in recipes(recipe,api_domain):
                    if novaverse and not reporter_files and name == "supervisor.conf":
                        data += GATEWAY_REPORTER
                    found |= name=="Dockerfile"
                    entry = tarfile.TarInfo(".celestia/"+name)
                    entry.mode=0o755 if name.endswith(".sh") else 0o644
                    entry.size = len(data)
                    out.addfile(entry,io.BytesIO(data))
    if not found:
        raise BuildInputError("Missing selected Dockerfile in "+source["context"])
    if recipe == "@celestia/portal":
        with tarfile.open(result, "r:gz") as archive:
            check_portal_schemas(archive)
    return ".celestia/Dockerfile" if custom else recipe


class Snapshots:
    """Share only the bare Git objects within one private preflight or deployment."""
    def __init__(self, directory):
        self.directory = directory
        self.revisions = {}

    def local(self, source, result, checkout):
        """Use a reviewed commit from a local checkout, never its working tree or config."""
        path = Path(checkout).expanduser().resolve(strict=True)
        if not path.is_dir() or not REPO.fullmatch(source["repository"]) or not SHA.fullmatch(source["ref"]):
            raise ValueError("Expected a local Git directory and pinned release")
        bare = Path(tempfile.mkdtemp(dir=self.directory))
        git("init", "-q", "--bare", directory=bare)
        git("-c", "protocol.file.allow=always", "fetch", "--no-tags", "--depth=1", "--",
            str(path), source["ref"], directory=bare)
        return context(bare, source, result)

    def fetch(self, source, result, *, api_domain=''):
        repo, commit = source["repository"], source["ref"]
        if not REPO.fullmatch(repo) or not SHA.fullmatch(commit):
            raise ValueError("Use a GitHub clone URL and a pinned Git commit")
        if (repo,commit) not in self.revisions:
            work = Path(tempfile.mkdtemp(dir=self.directory))
            git("init","-q","--bare",directory=work)
            git("fetch","--no-tags","--depth=1",repo,commit,directory=work)
            self.revisions[repo,commit] = work
        return context(self.revisions[repo,commit],source,result,api_domain=api_domain)
