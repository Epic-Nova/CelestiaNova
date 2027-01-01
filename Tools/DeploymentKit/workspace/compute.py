"""One private, disposable Compose project per workspace generation."""

import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile

ID = re.compile("[a-z][a-z0-9-]{0,40}")
PIN = re.compile("[a-z0-9][a-z0-9./:_-]+@sha256:[0-9a-f]{64}")


def check(ok):
    if not ok:
        raise ValueError("Invalid development workspace")


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            os.fchmod(f.fileno(), 0o600)
            f.write(json.dumps(data, sort_keys=True).encode())
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def fresh(now):
    return dict(
        project="cn-dev-" + secrets.token_hex(10),
        reset_at=now + 7 * 86400,
        last=now,
        state="paused",
        local=[],
        guests={},
        admin=secrets.token_hex(32),
        writer=secrets.token_hex(32),
        reader=secrets.token_hex(32),
        maria_admin=secrets.token_hex(32),
        auth_secret=secrets.token_hex(32),
        restrictions_secret=secrets.token_hex(32),
        app_key="base64:" + base64.b64encode(secrets.token_bytes(32)).decode(),
        seeded=False,
    )


def seed_bytes(cfg):
    files = []
    for item in cfg["seeds"]:
        p = Path(item["file"])
        mode = p.lstat()
        check(
            p.is_absolute()
            and p.resolve() == p
            and stat.S_ISREG(mode.st_mode)
            and mode.st_uid in (0, os.geteuid())
            and not mode.st_mode & 0o022
            and mode.st_size <= 16 * 1024**2
        )
        data = p.read_bytes()
        check(hashlib.sha256(data).hexdigest() == item["sha256"])
        # Inputs are operator-reviewed synthetic migrations and fixtures only.
        check(not re.search(rb"(?m)^\s*\\", data))
        files.append(data)
    check(files)
    return b"\n".join(files)


def port(value):
    check(type(value) is int and 1024 <= value <= 65535)
    return value


def bridge(cfg):
    network = ipaddress.IPv4Network(cfg["subnet"])
    check(
        network.prefixlen == 24
        and network.is_private
        and not network.is_loopback
        and not network.is_link_local
        and ipaddress.IPv4Address(cfg["bind"]) not in network
    )
    return str(network[1])


def auth_env(s, host="mariadb", db_port=3306):
    env = dict(
        APP_KEY=s["app_key"],
        DB_CONNECTION="AuthConnection",
        INFRA_DEV_SANDBOX="development",
        APP_ENV="testing",
        APP_DEBUG="false",
        MAIL_MAILER="array",
        CACHE_STORE="array",
        QUEUE_CONNECTION="sync",
    )
    for database in ("auth", "restrictions"):
        prefix = database.upper() + "_DB_"
        env.update(
            {
                prefix + "HOST": host,
                prefix + "PORT": str(db_port),
                prefix + "USERNAME": database,
                prefix + "DATABASE": database.capitalize(),
                prefix + "PASSWORD": s[database + "_secret"],
            }
        )
    return env


def maria_schema(s):
    return "".join(
        f"CREATE DATABASE IF NOT EXISTS `{name.capitalize()}`;\n"
        f"CREATE USER IF NOT EXISTS '{name}'@'%' IDENTIFIED BY '{s[name + '_secret']}';\n"
        f"GRANT ALL ON `{name.capitalize()}`.* TO '{name}'@'%';\n"
        for name in ("auth", "restrictions")
    ).encode()


class Compute:
    def __init__(self, cfg):
        self.cfg = cfg
        self.gateway = bridge(cfg)
        self.apps = cfg["services"]
        check(
            0 < len(self.apps) <= 24
            and all(
                ID.fullmatch(k) and k not in ("db", "redis", "mariadb", "auth-seed")
                for k in self.apps
            )
        )
        check(PIN.fullmatch(cfg["postgres"]) and PIN.fullmatch(cfg["redis"]))
        # An Auth sandbox must bootstrap its own two MariaDB schemas, even for a local API.
        if "auth-api" in self.apps:
            check("mariadb" in cfg)
        if "mariadb" in cfg:
            check("auth-api" in self.apps and PIN.fullmatch(cfg["mariadb"]["image"]))
            check(
                port(cfg["mariadb"]["backend"])
                not in [x["backend"] for x in [*self.apps.values(), cfg["db"]]]
            )
        # No connection URLs or external sockets may override the generated sandbox endpoints.
        for spec in self.apps.values():
            check(
                not set(spec.get("environment", {}))
                & {
                    "DB_URL",
                    "AUTH_DB_URL",
                    "RESTRICTIONS_DB_URL",
                    "DB_SOCKET",
                    "AUTH_DB_SOCKET",
                    "RESTRICTIONS_DB_SOCKET",
                    "REDIS_URL",
                    "DATABASE_URL",
                }
            )
            check(
                PIN.fullmatch(spec["image"])
                and type(spec["port"]) is int
                and 0 < spec["port"] <= 65535
            )
        check(
            len({port(i["backend"]) for i in [*self.apps.values(), cfg["db"]]})
            == len(self.apps) + 1
        )

    def compose(self, s):
        check(re.fullmatch("cn-dev-[0-9a-f]{20}", s["project"]))
        common = dict(
            pids_limit=192,
            mem_limit="512m",
            cpus=1.0,
            security_opt=["no-new-privileges:true"],
            pull_policy="never",
        )
        services = dict(
            db=dict(
                common,
                image=self.cfg["postgres"],
                environment=dict(POSTGRES_PASSWORD=s["admin"], POSTGRES_DB="sandbox"),
                ports=[f"127.0.0.1:{port(self.cfg['db']['backend'])}:5432"],
                volumes=["db:/var/lib/postgresql/data"],
                healthcheck=dict(
                    test=["CMD", "pg_isready", "-U", "postgres", "-d", "sandbox"],
                    interval="2s",
                    timeout="2s",
                    retries=25,
                ),
            ),
            redis=dict(
                common,
                image=self.cfg["redis"],
                command=["redis-server", "--save", "", "--appendonly", "no"],
            ),
        )
        volumes = {"db": {"labels": {"net.epicnova.generation": s["project"]}}}
        if "mariadb" in self.cfg:
            spec = self.cfg["mariadb"]
            services["mariadb"] = dict(
                common,
                image=spec["image"],
                environment=dict(
                    MARIADB_ROOT_PASSWORD=s["maria_admin"],
                    MARIADB_ROOT_HOST="localhost",
                ),
                ports=[f"127.0.0.1:{port(spec['backend'])}:3306"],
                volumes=["mariadb:/var/lib/mysql"],
                healthcheck=dict(
                    test=["CMD", "healthcheck.sh", "--connect", "--innodb_initialized"],
                    interval="2s",
                    timeout="3s",
                    retries=40,
                ),
            )
            volumes["mariadb"] = {"labels": {"net.epicnova.generation": s["project"]}}
            services["auth-seed"] = dict(
                common,
                image=self.apps["auth-api"]["image"],
                profiles=["bootstrap"],
                entrypoint=[
                    "php",
                    "artisan",
                    "infra:install-auth",
                    "--force",
                    "--no-interaction",
                ],
                cap_drop=["ALL"],
                environment=auth_env(s),
            )
        for service, spec in self.apps.items():
            # A local project is omitted. Sibling apps see its workspace route under the normal host name.
            if service in s["local"]:
                continue
            env = dict(spec.get("environment", {}))
            env.update(
                APP_ENV="testing",
                NOVA_ENVIRONMENT="development",
                NOVA_DEPLOYMENT="testing",
                DB_CONNECTION="pgsql",
                DB_HOST="db",
                DB_PORT="5432",
                DB_USERNAME="developer",
                DB_PASSWORD=s["writer"],
                DB_DATABASE="sandbox",
                REDIS_HOST="redis",
            )
            if service == "auth-api" and "mariadb" in self.cfg:
                env.update(auth_env(s))
            for name, other in self.apps.items():
                key = "NOVA_" + name.upper().replace("-", "_")
                env[key + "_HOST"] = self.gateway if name in s["local"] else name
                env[key + "_PORT"] = str(
                    other["public"] if name in s["local"] else other["port"]
                )
            if service in ("gateway", "gateway-runtime"):
                env.update(
                    GATEWAY_CATALOG_ENVIRONMENT="development",
                    GATEWAY_CATALOG_DEPLOYMENT="testing",
                )
            services[service] = dict(
                common,
                image=spec["image"],
                environment=env,
                ports=[f"127.0.0.1:{port(spec['backend'])}:{spec['port']}"],
                cap_drop=["ALL"],
            )
        return dict(
            services=services,
            volumes=volumes,
            networks={
                "default": {
                    "internal": True,
                    "ipam": {
                        "config": [
                            dict(subnet=self.cfg["subnet"], gateway=self.gateway)
                        ]
                    },
                }
            },
        )

    def run(self, s, *args, sql=None):
        config = self.compose(s)
        # Isolate all Compose interpolation from the system environment.
        with tempfile.TemporaryDirectory() as work:
            source = Path(work) / "compose.json"
            source.write_text(json.dumps(config).replace("$", "$$"))
            command = [
                "docker",
                "compose",
                "--project-name",
                s["project"],
                "--file",
                str(source),
                *args,
            ]
            result = subprocess.run(
                command,
                cwd=work,
                input=sql or b"",
                timeout=150,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                env={
                    k: os.environ[k]
                    for k in (
                        "PATH",
                        "HOME",
                        "DOCKER_HOST",
                        "DOCKER_CONFIG",
                        "XDG_RUNTIME_DIR",
                    )
                    if k in os.environ
                },
            )
            if result.returncode:
                raise RuntimeError("Sandbox Compose " + args[0] + " failed")

    def up(self, s):
        if not s["seeded"]:
            schema = seed_bytes(self.cfg)
            databases = ["db", "redis"]
            if "mariadb" in self.cfg:
                databases.append("mariadb")
            self.run(s, "up", "-d", "--wait", *databases)
            if "mariadb" in self.cfg:
                self.run(
                    s,
                    "exec",
                    "-T",
                    "mariadb",
                    "sh",
                    "-ec",
                    'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb -uroot',
                    sql=maria_schema(s),
                )
                self.run(s, "run", "--rm", "--no-deps", "-T", "auth-seed")
            # Role secrets go via stdin. A failed initialization rolls the schema back.
            setup = (
                f"""BEGIN;
CREATE ROLE developer LOGIN PASSWORD '{s["writer"]}';
CREATE ROLE observer LOGIN PASSWORD '{s["reader"]}';
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE TEMP ON DATABASE sandbox FROM PUBLIC;
GRANT USAGE,CREATE ON SCHEMA public TO developer;
GRANT USAGE ON SCHEMA public TO observer;
ALTER DEFAULT PRIVILEGES FOR ROLE developer IN SCHEMA public GRANT SELECT ON TABLES TO observer;
ALTER DEFAULT PRIVILEGES FOR ROLE developer IN SCHEMA public REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
ALTER ROLE observer SET default_transaction_read_only TO on;
SET LOCAL ROLE developer;
""".encode()
                + schema
                + b"\nCOMMIT;\n"
            )
            self.run(
                s,
                "exec",
                "-T",
                "db",
                "psql",
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                "postgres",
                "-d",
                "sandbox",
                sql=setup,
            )
            s["seeded"] = True
        self.run(s, "up", "-d", "--wait", "--remove-orphans")

    def pause(self, s):
        self.run(s, "stop", "--timeout", "15")

    def discard(self, s):
        # Only the random private project can be retired. There is no global prune or DB URL.
        self.run(s, "down", "--volumes", "--remove-orphans", "--timeout", "15")
