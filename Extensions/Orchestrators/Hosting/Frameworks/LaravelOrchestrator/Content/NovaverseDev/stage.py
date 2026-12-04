import argparse
import json
import os
import re
import secrets as random_secrets
import shutil
from pathlib import Path


DEPLOY_FILES = ("compose.yaml", "Novaverse.Dockerfile", ".dockerignore", "fpm.conf", "nginx.conf", "start.php")
WEBSITE_DIRECTORIES = ("app", "bootstrap", "config", "database", "lang", "Legal", "public", "resources", "routes")
WEBSITE_FILES = ("artisan", "composer.json", "composer.lock")
PRIVATE_FILES = ("app-key", "client-id", "client-secret")
GENERATED_CREDENTIALS = ("status-reporter-token", "site-db-password", "status-db-password", "status-redis-password")


def runtime_path(path):
    name = path.as_posix()
    drive = re.fullmatch(r"([A-Za-z]):(/[A-Za-z0-9._/-]+)", name)
    if drive:
        name = "/mnt/" + drive[1].lower() + drive[2]
    if not re.fullmatch(r"/[A-Za-z0-9._/-]+", name):
        raise ValueError("Select a workspace at a portable Linux or Windows drive path.")
    return name


def checked_directory(value):
    path = Path(value).resolve(strict=True)
    if not path.is_dir():
        raise ValueError("Select an existing workspace directory.")
    runtime_path(path)
    return path


def is_link(path):
    return path.is_symlink() or path.is_junction()


def exclude(path, entries):
    folder = Path(path)
    return {
        name for name in entries if is_link(folder / name)
        or name.startswith((".env", ".git", ".DS_Store"))
        or name.endswith((".key", ".pem", ".pfx", ".p12")) or ".sqlite" in name
        or name == "node_modules" or (folder.name == "bootstrap" and name == "cache")
        or (folder.name == "public" and name in ("hot", "storage"))
    }


def stage(source, bundle, work, secrets, project, port, php_image, enable_native_device_approval):
    source, bundle, work, secrets = map(checked_directory, (source, bundle, work, secrets))
    if not re.fullmatch(r"novaverse-dev(?:-[a-z0-9]{1,24})?", project) or not 1024 <= port <= 65535:
        raise ValueError("Select a dedicated Novaverse Dev project and an unprivileged loopback port.")
    if not re.fullmatch(r"[a-z0-9][a-z0-9./_-]*:[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", php_image):
        raise ValueError("Select a trusted, explicitly tagged PHP runtime image.")
    if any(secrets.is_relative_to(path) or path.is_relative_to(secrets) for path in (work, bundle)):
        raise ValueError("Keep runtime credentials outside the build and release directories.")
    if work.is_relative_to(source) or source.is_relative_to(work) or any(work.iterdir()):
        raise ValueError("Select a new empty staging directory outside the website source.")
    for name in PRIVATE_FILES:
        path = secrets / name
        if is_link(path) or not path.is_file() or not 1 <= path.stat().st_size <= 4096:
            raise ValueError("The selected credentials directory is incomplete.")
    for name in GENERATED_CREDENTIALS:
        path = secrets / name
        if not path.exists() and not is_link(path):
            try:
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(descriptor, "w", encoding="ascii") as output:
                    output.write(random_secrets.token_hex(32) + "\n")
        if is_link(path) or not path.is_file() or path.stat().st_size not in (64, 65) \
                or re.fullmatch(r"[a-f0-9]{64}\n?", path.read_text(encoding="ascii")) is None:
            raise ValueError("A Novaverse database or status credential is invalid.")
    for name in (*WEBSITE_FILES, "public/build/manifest.json"):
        path = source / name
        if is_link(path) or not path.is_file():
            raise ValueError("The source must include the Composer lockfile and built public assets.")

    pack_dir = bundle / "Content" / "ContentPacks"
    pack_dir.mkdir(parents=True, exist_ok=True)
    manifest = pack_dir / "NovaverseDev.json"
    if manifest.exists() or is_link(manifest):
        raise ValueError("Select a separate release bundle without a registered Novaverse Dev pack.")
    review = Path(__file__).resolve().parent
    context = work / "context"
    context.mkdir()
    site = context / "site"
    site.mkdir()
    for name in WEBSITE_DIRECTORIES:
        candidate = source / name
        if is_link(candidate) or not candidate.is_dir():
            raise ValueError("The prepared website contains an invalid application directory.")
        shutil.copytree(candidate, site / name, ignore=exclude)
    for name in WEBSITE_FILES:
        shutil.copy2(source / name, site / name)
    # Reuse the same project entry files LaravelOrchestrator checks for Laravel releases.
    shutil.copy2(source / "composer.json", context / "composer.json")
    shutil.copy2(source / "artisan", context / "artisan")
    for name in DEPLOY_FILES:
        shutil.copy2(review / name, context / name)

    configuration = work / "compose.env"
    with configuration.open("x", encoding="ascii") as output:
        output.write(
            f"NOVAVERSE_DEV_PROJECT={project}\nNOVAVERSE_DEV_PORT={port}\n"
            f"NOVAVERSE_DEV_PHP_IMAGE={php_image}\nNOVAVERSE_DEV_SECRETS_DIRECTORY={runtime_path(secrets)}\n"
            f"NOVAVERSE_DEV_NATIVE_DEVICE_APPROVAL={str(enable_native_device_approval).lower()}\n"
        )
    with manifest.open("x", encoding="utf-8") as output:
        json.dump({
            "id": "novaverse-dev",
            "name": "Novaverse Dev",
            "version": "0.1.0",
            "framework": "laravel",
            "source": {"type": "local-path", "path": runtime_path(context), "base": "application-root"},
            "deployment": {
                "orchestrator": "laravelorchestrator", "composeFile": "compose.yaml", "primaryService": "web",
                "healthEndpoint": "/up", "environment": "local-development",
                "runtimeAdapter": "immutable-php-fpm-nginx", "productionEligible": False,
            },
            "localDevelopment": {"environmentFile": runtime_path(configuration), "base": "application-root"},
        }, output, indent=2)
        output.write("\n")
    print(f"Registered Dev pack at {manifest}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Register a prepared Novaverse website as an isolated Celestia Laravel ContentForge pack.")
    parser.add_argument("--source", required=True)
    parser.add_argument("--bundle", required=True)
    parser.add_argument("--work", required=True)
    parser.add_argument("--secrets", required=True)
    parser.add_argument("--project", default="novaverse-dev")
    parser.add_argument("--port", type=int, default=4331)
    parser.add_argument("--php-image", required=True)
    parser.add_argument("--enable-native-device-approval", action="store_true")
    try:
        stage(**vars(parser.parse_args()))
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
