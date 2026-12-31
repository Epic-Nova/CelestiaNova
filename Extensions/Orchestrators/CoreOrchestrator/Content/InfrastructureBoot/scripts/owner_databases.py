"""Private, single-host MariaDB and PostgreSQL for the owner deployment.

On the controller call install_payload() and send the returned source to
'python3 -' on the dedicated host. No passwords travel in the payload. Install
docker, iproute2, nftables, openssl and both native database packages first.
The Docker network must already own 172.30.240.1/24 on br-cn-data.

Optional root-only inputs in /etc/celestia-owner/keyforge are named after the
database logins (or use the KeyForge file names below). Use different 32-128
character URL-safe tokens. An external TLS bundle must include db-ca.crt,
db-server.crt (leaf first) and db-server.key with IP SAN 172.30.240.1. Otherwise
a local database CA is created. Mount db/db-ca.crt at /run/celestia/db-ca.crt.
Keep db/*-migration.env strictly separate from the runtime containers.
"""
from contextlib import contextmanager
import fcntl
import grp
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile


HOST = "172.30.240.1"
BRIDGE = "br-cn-data"
CLIENT_CA = "/run/celestia/db-ca.crt"
OWNER = Path("/etc/celestia-owner")
# service, bridge IP suffix, database, login, environment prefix
MARIA = (
    ("auth-api", 10, "Auth", "cn_auth", "AUTH_"),
    ("auth-api", 10, "Restrictions", "cn_restrictions", "RESTRICTIONS_"),
    ("novaverse", 11, "NovaverseApp", "cn_novaverse", ""),
    ("novaverse", 11, "NovaverseStatus", "cn_status", "STATUS_"),
    ("everything-gorgeous-api", 12, "EverythingGorgeous", "cn_gorgeous", ""),
    ("portfolio-api", 13, "Portfolio", "cn_portfolio", ""),
)
POSTGRES = (
    ("stalwart", 14, "nova_stalwart", "nova_stalwart", ""),
    ("coredns", 15, "nova_dns", "nova_dns_reader", ""),
    ("celestia", 16, "nova_dns", "nova_dns_writer", "DNS_"),
    ("celestia", 16, "nova_mesh", "cn_registry", ""),
    ("gateway", 17, "nova_workload", "cn_gateway", ""),
    ("gateway", 17, "nova_coordination", "cn_coord", "COORD_"),
)
KEYFORGE = {
    "cn_auth": "keyforge_mariadb-owner-auth",
    "cn_restrictions": "keyforge_mariadb-owner-restrictions",
    "nova_dns_reader": "keyforge_postgresql-dns-owner-reader",
    "nova_dns_writer": "keyforge_postgresql-dns-owner-writer",
    "nova_stalwart": "keyforge_postgresql-mail-owner-application",
    **{name: "keyforge_postgresql-control-" + name
       for name in ("cn_registry", "cn_coord", "cn_gateway")},
}
MIGRATIONS = {
    "service": "Core/KeyForge/Content/PostgreSQL/001-service-database.sql",
    "catalog": "Core/KeyForge/Content/PostgreSQL/002-dns-catalog.sql",
    "empty": "Core/KeyForge/Content/PostgreSQL/seed-dns-catalog.sql",
    "nova_mesh": "Core/MeshCore/Content/RegistryLease/install.sql",
    "nova_workload": "Services/Infrastructure/NovaGatewayService/Content/Workload/install.sql",
    "nova_coordination": "Services/Infrastructure/NovaLoadBalancerService/Content/Coordination/install.sql",
}
CONTROL = {
    "nova_mesh": ("cn_registry", "mesh_lease_client", """
INSERT INTO mesh_lease.member VALUES ('cn_registry'::regrole,'cn_registry','celestia',true);
"""),
    "nova_workload": ("cn_gateway", "gateway_workload_node", """
INSERT INTO gateway_workload.member VALUES ('cn_gateway'::regrole,'cn_gateway','owner');
"""),
    "nova_coordination": ("cn_coord", "gateway_coord_node", """
INSERT INTO gateway_coord.pool(cluster,requested) VALUES ('owner',1);
INSERT INTO gateway_coord.policy VALUES ('owner',1,session_user,clock_timestamp(),8,64,120);
INSERT INTO gateway_coord.member VALUES ('cn_coord'::regrole,'cn_coord','owner','gateway','voter',2000,4096);
"""),
}


def _require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def _migrations(extensions=None):
    base = Path(extensions) if extensions else Path(__file__).resolve().parents[5]
    sql = {name: (base / path).read_text(encoding="utf-8").strip() for name, path in MIGRATIONS.items()}
    for name in CONTROL:
        _require("\nBEGIN;\nCREATE ROLE " in sql[name] and sql[name].endswith("\nCOMMIT;"),
                 "Unexpected v1 control migration layout")
    _require(sql["service"].endswith(r"\endif") and all(sql.values()), "Missing service migration")
    return sql


def install_payload(extensions=None):
    """Bundle only versioned installer source and SQL, never operator files."""
    source = Path(__file__).read_text(encoding="utf-8")
    return source + "\nprovision(" + repr(_migrations(extensions)) + ")\n"


def _run(*args, data="", optional=False):
    # Never echo command input, server diagnostics or the inherited environment.
    try:
        result = subprocess.run(args, input=data, text=True, cwd="/", timeout=150,
                                env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"},
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise RuntimeError(f"Unable to run {args[0]} for private databases") from None
    if optional and result.returncode:
        return None
    _require(result.returncode == 0, f"Private database command failed: {args[0]}")
    return result.stdout.strip()


def _directory(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    _require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
             and not info.st_mode & 0o077, f"Expected a private owner directory: {path}")


@contextmanager
def _locked(base):
    _directory(base)
    fd = os.open(base, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for directory in ("db", "keyforge"):
            _directory(base / directory)
        yield
    finally:
        os.close(fd)


def _private(path):
    try:
        fd = os.open(path, os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(fd)
        _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                 and stat.S_IMODE(info.st_mode) in (0o600, 0o400)
                 and info.st_nlink == 1 and 0 < info.st_size <= 65536,
                 f"Expected a private, intact credential: {path.name}")
        raw = file.read()
    _require(raw.isascii(), f"Expected ASCII input: {path.name}")
    return raw.decode("ascii")


def _put(path, text, mode=0o600, group=None):
    gid = grp.getgrnam(group).gr_gid if group else os.getegid()
    if path.exists() or path.is_symlink():
        info = path.lstat()
        _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1,
                 f"Unsafe existing configuration: {path}")
        if (info.st_gid == gid and stat.S_IMODE(info.st_mode) == mode
                and path.read_bytes() == text.encode()):
            return False
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(text)
            file.flush()
            if group:
                os.fchown(file.fileno(), -1, gid)
            os.fchmod(file.fileno(), mode)
            os.fsync(file.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    return True


def _secret(base, login, complete):
    aliases = [login]
    if login in KEYFORGE:
        aliases.append(KEYFORGE[login])
    files = [base / "keyforge" / name for name in aliases]
    target = base / "db" / (".secret-" + login)
    files.append(target)
    values = {s.removesuffix("\n") for path in files if (s := _private(path)) is not None}
    _require(len(values) <= 1, "Conflicting credentials, use an explicit rotation")
    _require(values or not complete, "Missing credentials, restore the original deployment backup")
    token = values.pop() if values else secrets.token_hex(32)
    _require(re.fullmatch(r"[a-zA-Z0-9_-]{32,128}", token), "Invalid database credential")
    return token


def _credentials(base):
    db = base / "db"
    marker = _private(db / ".bootstrap")
    identities = [row[3] for row in MARIA + POSTGRES] + [row[3] + "_ddl" for row in MARIA]
    passwords = {name: _secret(base, name, marker is not None) for name in identities}
    _require(len(set(passwords.values())) == len(identities), "Each login needs its own password")
    # Keep an immutable, local binding to detect accidental credential replacement.
    digest = hashlib.sha256("\n".join(passwords.values()).encode()).hexdigest()
    if marker:
        _require(marker == digest + "\n", "Database credential drift")
    for login, value in passwords.items():
        _put(db / (".secret-" + login), value + "\n")
    return passwords, digest


def _environments(passwords):
    services = {}
    for service, _, database, login, prefix in MARIA:
        for suffix, role in (("", login), ("-migration", login + "_ddl")):
            env = services.setdefault(service + suffix, {})
            # Novaverse's mariadb driver appends deployment-specific suffixes.
            env["DB_CONNECTION"] = "AuthConnection" if service == "auth-api" else "mysql"
            env.update({prefix + key: value for key, value in {
                "DB_HOST": HOST, "DB_PORT": "3306", "DB_DATABASE": database,
                "DB_USERNAME": role, "DB_PASSWORD": passwords[role],
                "DB_SSL_CA" if prefix == "STATUS_" else "MYSQL_ATTR_SSL_CA": CLIENT_CA,
            }.items()})
    for service, _, database, login, prefix in POSTGRES:
        services.setdefault(service, {}).update({prefix + key: value for key, value in {
            "PGHOST": HOST, "PGPORT": "5432", "PGDATABASE": database, "PGUSER": login,
            "PGPASSWORD": passwords[login], "PGSSLMODE": "verify-full", "PGSSLROOTCERT": CLIENT_CA,
        }.items()})
    return {name: "".join(f"{key}={value}\n" for key, value in env.items())
            for name, env in services.items()}


def _tls(base):
    db = base / "db"
    source = base / "keyforge"
    names = ("db-ca.crt", "db-server.crt", "db-server.key")
    supplied = [_private(source / name) for name in names]
    if any(supplied):
        _require(all(supplied), "Incomplete KeyForge database TLS credentials")
    else:
        source = db / ".tls"
        _directory(source)
        ca_key, ca = source / "db-ca.key", source / names[0]
        cert, key = source / names[1], source / names[2]
        if _private(ca) is None:
            _require(not (db / ".bootstrap").exists() and _private(ca_key) is None,
                     "Missing database CA. Restore the original bundle")
            _run("openssl", "req", "-x509", "-nodes", "-newkey", "rsa:3072", "-days", "3650",
                 "-subj", "/CN=Celestia Owner Database CA",
                 "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                 "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                 "-keyout", ca_key, "-out", ca)
            ca.chmod(0o600)
        _require(_private(ca_key), "Missing database CA private key")
        if (_private(cert) is None or _private(key) is None or
                _run("openssl", "x509", "-in", cert, "-noout", "-checkend", "2592000",
                     optional=True) is None):
            with tempfile.TemporaryDirectory(dir=source) as temp:
                csr, extensions = Path(temp) / "server.csr", Path(temp) / "server.ext"
                extensions.write_text("basicConstraints=critical,CA:FALSE\n"
                                      "keyUsage=critical,digitalSignature,keyEncipherment\n"
                                      f"extendedKeyUsage=serverAuth\nsubjectAltName=IP:{HOST},IP:127.0.0.1\n")
                tmp_key, tmp_cert = Path(temp) / "key", Path(temp) / "leaf"
                _run("openssl", "req", "-nodes", "-newkey", "rsa:3072", "-subj", f"/CN={HOST}",
                     "-keyout", tmp_key, "-out", csr)
                _run("openssl", "x509", "-req", "-in", csr, "-CA", ca, "-CAkey", ca_key,
                     "-set_serial", "0x" + secrets.token_hex(16), "-days", "365", "-extfile",
                     extensions, "-out", tmp_cert)
                _put(key, tmp_key.read_text())
                _put(cert, tmp_cert.read_text())
    ca, cert, key = [source / name for name in names]
    _run("openssl", "verify", "-purpose", "sslserver", "-verify_ip", HOST, "-CAfile", ca,
         "-untrusted", cert, cert)
    _run("openssl", "x509", "-in", cert, "-noout", "-checkend", "86400")
    _require(_run("openssl", "x509", "-in", cert, "-pubkey", "-noout") ==
             _run("openssl", "pkey", "-in", key, "-pubout", "-passin", "pass:"),
             "Database TLS key mismatch")
    chain, leaf = _private(ca), _private(cert)
    pem = r"(?:\s*-----BEGIN CERTIFICATE-----\r?\n[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----\s*)+"
    _require(all(re.fullmatch(pem, s) for s in (chain, leaf)), "Only public certificates may be mounted")
    _put(db / "db-ca.crt", chain, 0o644)
    return leaf, _private(key)


def _hosts(entries):
    return ", ".join(sorted({f"172.30.240.{row[1]}" for row in entries}))


def _firewall():
    return f"""add table inet celestia_owner_db
delete table inet celestia_owner_db
table inet celestia_owner_db {{
    chain input {{
        type filter hook input priority -10; policy accept;
        iifname "lo" tcp dport {{ 3306, 5432 }} accept
        iifname "{BRIDGE}" ip saddr {{ {_hosts(MARIA)} }} ip daddr {HOST} tcp dport 3306 accept
        iifname "{BRIDGE}" ip saddr {{ {_hosts(POSTGRES)} }} ip daddr {HOST} tcp dport 5432 accept
        tcp dport {{ 3306, 5432 }} drop
    }}
}}
"""


def _guard(etc, pg_unit):
    _require(f" {HOST}/24 " in _run("ip", "-o", "-4", "addr", "show", "dev", BRIDGE),
             "Missing private owner bridge address")
    rules = etc / "celestia-owner/db-guard.nft"
    _put(rules, _firewall())
    _run("nft", "--check", "-f", rules)
    _run("nft", "-f", rules)
    units = etc / "systemd/system"
    guard = "celestia-owner-db-guard.service"
    _put(units / guard, f"""[Unit]
Description=Celestia private database bridge and input restrictions
Requires=docker.service
After=docker.service nftables.service
Before=mariadb.service {pg_unit}

[Service]
Type=oneshot
RemainAfterExit=yes
TimeoutStartSec=90
ExecStartPre=/bin/sh -ec 'until ip -o -4 addr show dev {BRIDGE} | grep -Fq " {HOST}/24 "; do sleep 1; done'
ExecStart=/usr/sbin/nft -f /etc/celestia-owner/db-guard.nft

[Install]
WantedBy=multi-user.target
""", 0o644)
    for service in ("mariadb.service", pg_unit):
        directory = units / (service + ".d")
        directory.mkdir(mode=0o755, exist_ok=True)
        _put(directory / "90-celestia-owner.conf",
             f"[Unit]\nRequires={guard}\nAfter={guard}\n", 0o644)
    _run("systemctl", "daemon-reload")
    _run("systemctl", "enable", "--now", guard)


def _hba():
    lines = ["local all postgres peer", "local all all peer"]
    lines += [f"hostssl {db} {login} 172.30.240.{ip}/32 scram-sha-256"
              for _, ip, db, login, _ in POSTGRES]
    lines += ["host all all 0.0.0.0/0 reject", "host all all ::/0 reject"]
    return "\n".join(lines) + "\n"


def _services(etc, tls):
    clusters = list((etc / "postgresql").glob("*/*/postgresql.conf"))
    _require(len(clusters) == 1, "Expected exactly one private PostgreSQL cluster")
    pg = clusters[0].parent
    version = pg.parent.name
    _require(pg.name == "main" and version in ("14", "15"), "Unsupported database cluster")
    pg_unit = f"postgresql@{version}-main.service"
    _guard(etc, pg_unit)
    pg_root = f"/etc/postgresql/{version}/main"
    maria = etc / "mysql"
    settings = {
        "mariadb.service": (maria, "mysql", {
            "mariadb.conf.d/99-celestia-owner.cnf": f"""[mariadbd]
bind-address={HOST}
port=3306
skip-name-resolve
local-infile=0
# Keep strict mode and prevent implicit zero dates on subsequent TIMESTAMPs.
explicit-defaults-for-timestamp=ON
ssl-cert=/etc/mysql/owner-db.crt
ssl-key=/etc/mysql/owner-db.key
require-secure-transport=ON
"""}),
        pg_unit: (pg, "postgres", {
            "conf.d/99-celestia-owner.conf": f"""listen_addresses='127.0.0.1,{HOST}'
port=5432
ssl=on
ssl_min_protocol_version='TLSv1.2'
ssl_cert_file='{pg_root}/owner-db.crt'
ssl_key_file='{pg_root}/owner-db.key'
password_encryption='scram-sha-256'
hba_file='{pg_root}/celestia-owner.hba'
""", "celestia-owner.hba": _hba()}),
    }
    for unit, (directory, group, files) in settings.items():
        changes = [_put(directory / name, value, 0o644) for name, value in files.items()]
        changes.append(_put(directory / "owner-db.crt", tls[0], 0o644))
        changes.append(_put(directory / "owner-db.key", tls[1], 0o640, group))
        _run("systemctl", "restart" if any(changes) else "start", unit)
        _run("systemctl", "is-active", "--quiet", unit)
    return pg_root


def _maria(sql):
    return _run("mariadb", "--no-defaults", "--protocol=socket", "--user=root", "--batch",
                "--skip-column-names", data="SET SESSION sql_log_off=1; SET SESSION sql_log_bin=0;\n" + sql)


def _mariadb(base, passwords, digest):
    _require(_maria(f"""SELECT @@bind_address='{HOST}' AND @@port=3306 AND @@have_ssl='YES'
        AND @@require_secure_transport=1 AND @@skip_name_resolve=1;""") == "1",
        "MariaDB private binding or TLS is inactive")
    _require(_maria("SELECT @@explicit_defaults_for_timestamp=1;") == "1",
             "MariaDB explicit timestamp defaults are inactive")
    # Reserve the service names only on an empty dedicated deployment. A
    # partial DDL install can resume under the same root-only reservation.
    reservation = base / "db/.mariadb-scope"
    if _private(reservation) is None:
        databases = ",".join(f"'{row[2]}'" for row in MARIA)
        accounts = ",".join(f"'{row[3]}{suffix}'" for row in MARIA for suffix in ("", "_ddl"))
        _require(_maria(f"""SELECT NOT EXISTS(SELECT 1 FROM information_schema.schemata
            WHERE schema_name IN ({databases})) AND NOT EXISTS(SELECT 1 FROM mysql.user
            WHERE User IN ({accounts}));""") == "1", "Refusing to adopt existing MariaDB data")
        _put(reservation, digest + "\n")
    _require(_private(reservation) == digest + "\n", "MariaDB credential drift")
    for _, ip, database, login, _ in MARIA:
        collation = "utf8mb4_bin" if database == "NovaverseStatus" else "utf8mb4_unicode_ci"
        _maria(f"CREATE DATABASE IF NOT EXISTS {database} CHARACTER SET utf8mb4 COLLATE {collation};")
        for role in (login, login + "_ddl"):
            privileges = "SELECT, INSERT, UPDATE, DELETE"
            if role.endswith("_ddl"):
                privileges += ", CREATE, ALTER, DROP, INDEX, REFERENCES, CREATE TEMPORARY TABLES"
            peer = f"172.30.240.{ip}"
            account = f"'{role}'@'{peer}'"
            secret = passwords[role]
            _require(_maria(f"""
CREATE USER IF NOT EXISTS {account} IDENTIFIED BY '{secret}' REQUIRE SSL;
SELECT COUNT(*)=1 AND SUM(Host='{peer}' AND plugin='mysql_native_password'
    AND Password=PASSWORD('{secret}') AND ssl_type='ANY')=1
FROM mysql.user WHERE User='{role}';""") == "1", "Unexpected MariaDB identity or password")
            _maria(f"GRANT {privileges} ON {database}.* TO {account};")


def _pg(sql, database="postgres"):
    # psql reads the protected script via stdin. Never put passwords in -v.
    return _run("runuser", "-u", "postgres", "--", "psql", "-X", "-w", "-Atq",
                "-v", "ON_ERROR_STOP=1", "-h", "/var/run/postgresql", "-p", "5432",
                "-d", database, data="""SET log_statement='none';
SET log_min_error_statement='panic';
SET log_min_duration_statement=-1;
SET password_encryption='scram-sha-256';
SET lock_timeout='10s';
""" + sql + "\n")


def _control(name, migration, passwords, bundle):
    login, group, seed = CONTROL[name]
    fingerprint = hashlib.sha256((migration + seed + bundle).encode()).hexdigest()
    marker = "celestia-owner/v1/" + fingerprint
    state = _pg(f"""SELECT CASE WHEN datdba='postgres'::regrole THEN
       COALESCE(shobj_description(oid, 'pg_database'), 'unmanaged') ELSE 'unmanaged' END
       FROM pg_database WHERE datname='{name}';""")
    if state == marker:
        schema = group.rsplit("_", 1)[0]
        _require(_pg(f"""SELECT EXISTS (SELECT FROM {schema}.member m JOIN pg_roles r ON
            r.oid=m.role_id AND r.rolname=m.login WHERE m.login='{login}'
            AND r.rolcanlogin AND NOT (r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication
            OR r.rolbypassrls) AND pg_has_role(r.oid,'{group}'::regrole,'USAGE'));""", name) == "t",
                 "Invalid PostgreSQL member binding")
        return
    _require(state in ("", marker + "/pending"), "Foreign or changed control database")
    if not state:
        _pg(f"""CREATE DATABASE {name} TEMPLATE template0 CONNECTION LIMIT 0;
COMMENT ON DATABASE {name} IS '{marker}/pending';""")
    # Keep the canonical migration and its seed in a single transaction.
    _pg(migration.removesuffix("COMMIT;") + f"""
RESET ROLE;
REVOKE ALL ON DATABASE {name} FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE ROLE {login} LOGIN PASSWORD '{passwords[login]}' IN ROLE {group};
GRANT CONNECT ON DATABASE {name} TO {login};
{seed}
COMMENT ON DATABASE {name} IS '{marker}';
ALTER DATABASE {name} CONNECTION LIMIT -1;
COMMIT;""", name)


def _postgresql(pg_root, sql, passwords, bundle):
    _require(_pg(f"""SELECT NOT pg_is_in_recovery() AND current_setting('ssl')='on'
        AND current_setting('listen_addresses')='127.0.0.1,{HOST}'
        AND current_setting('hba_file')='{pg_root}/celestia-owner.hba'
        AND current_setting('ssl_cert_file')='{pg_root}/owner-db.crt'
        AND NOT EXISTS (SELECT FROM pg_hba_file_rules WHERE error IS NOT NULL);""") == "t",
        "PostgreSQL private binding, TLS or client rules are inactive")
    _pg(f"""\\set database nova_stalwart
\\set bundle {bundle}
\\set dns false
\\set application_password {passwords['nova_stalwart']}
{sql['service']}
COMMIT;""")
    _pg(f"""\\set database nova_dns
\\set bundle {bundle}
\\set dns true
\\set reader nova_dns_reader
\\set reader_password {passwords['nova_dns_reader']}
\\set writer nova_dns_writer
\\set writer_password {passwords['nova_dns_writer']}
{sql['service']}
{sql['catalog']}
{sql['empty']}
COMMIT;""")
    for database in CONTROL:
        _control(database, sql[database], passwords, bundle)


def provision(sql=None):
    """Apply the role only on its dedicated machine. Failure never prints credentials."""
    _require(os.geteuid() == 0, "Owner database bootstrap requires root")
    if sql is None:
        sql = _migrations()
    _apply(OWNER, sql)


def _apply(base, sql):
    with _locked(base):
        passwords, digest = _credentials(base)
        root = _services(base.parent, _tls(base))
        _mariadb(base, passwords, digest)
        _postgresql(root, sql, passwords, digest)
        for service, contents in _environments(passwords).items():
            _put(base / "db" / (service + ".env"), contents)
        _put(base / "db/.bootstrap", digest + "\n")
