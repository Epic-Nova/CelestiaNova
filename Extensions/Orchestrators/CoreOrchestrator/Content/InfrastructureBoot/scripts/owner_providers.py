"""Private, per-hop authentication provider wiring for a single owner deployment."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import tempfile
import uuid

TOKENS = ('auth-gateway.token', 'gateway-primary.token', 'primary-host.token', 'gateway-host.token',
          'mesh-reader-secret', 'mesh-writer-secret', 'totp-enrollment-key')
IDS = ('mesh-reader-id', 'mesh-writer-id')
TYPES = {'com.epicnova.authentication_provider.password': 'password',
         'com.epicnova.authentication_provider.totp': 'two-factor'}
HOST = 'https://provider-host:8094'
PRIMARY = 'https://celestia:8093'
SECRETS = '/run/secrets/'
AUTH_INPUT = ('auth-gateway.token', 'mesh-reader-id', 'mesh-reader-secret', 'mesh-writer-id', 'mesh-writer-secret')
IDENTIFIER = re.compile('[a-z][a-z0-9_-]{0,63}')


def init(root):
    folder = root/'secrets/providers'
    for path in (root/'providers', folder):
        path.mkdir(mode=0o700, exist_ok=True)
        if path.is_symlink() or path.stat().st_mode & 0o077:
            raise ValueError('Unsafe provider directory')
    # Never silently replace a lost enrolment key or split an existing client pair.
    names = TOKENS + IDS
    if any((folder/name).exists() for name in names):
        return
    for name in names:
        with os.fdopen(os.open(folder/name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as stream:
            stream.write(str(uuid.uuid4()) if name in IDS else secrets.token_urlsafe(32))


def validate_tls(ca, cert, key, hostname):
    """Check hostname, chain, validity, server purpose and key pairing offline."""
    if b'PRIVATE KEY' in ca or b'PRIVATE KEY' in cert:
        raise ValueError('Provider certificates must contain public material only')
    try:
        # Validate exactly the bytes to be shipped, even if a local file changes.
        with tempfile.TemporaryDirectory() as temp:
            bundle = Path(temp)/'identity.pem'
            with os.fdopen(os.open(bundle, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as stream:
                stream.write(key + b'\n' + cert)
            server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server.load_cert_chain(bundle, password=b'')
        client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client.load_verify_locations(cadata=ca.decode('ascii'))
        client.hostname_checks_common_name = False
        incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
        peer = server.wrap_bio(outgoing, incoming, server_side=True)
        verifier = client.wrap_bio(incoming, outgoing, server_hostname=hostname)
        for _ in range(10):
            for side in (verifier, peer):
                try:
                    side.do_handshake()
                    if side is verifier:
                        return
                except ssl.SSLWantReadError:
                    pass
    except (ssl.SSLError, ValueError):
        pass
    raise ValueError('Invalid provider CA, TLS key or certificate for '+hostname)


def validate_contract(contract, identifier):
    actions = {'submit': '/api/v1/authentication/challenges/{challenge_id}/steps/{step_id}'}
    if TYPES[identifier] == 'password':
        actions['start'] = '/api/v1/authentication/challenges'
    if (contract['id'] != identifier or contract['kind'] != TYPES[identifier] or
            contract['status'] != 'available' or set(contract['actions']) != set(actions)):
        raise ValueError
    for operation, path in actions.items():
        if contract['actions'][operation] != {'method': 'POST', 'path': path}:
            raise ValueError
    steps = contract['steps']
    if not isinstance(steps, list) or not 1 <= len(steps) <= 8 or len({s['id'] for s in steps}) != len(steps):
        raise ValueError
    if 'recovery' in contract:
        recovery = contract['recovery']
        if TYPES[identifier] != 'password' or recovery['link']['placement'] != 'password_step_footer':
            raise ValueError
        for action in ('request', 'complete'):
            if recovery[action]['path'] != '/api/v1/authentication/password/reset/'+action:
                raise ValueError
            steps = steps + [recovery[action]['step']]
    for step in steps:
        if not IDENTIFIER.fullmatch(step['id']) or not isinstance(step['fields'], list) or not 1 <= len(step['fields']) <= 12:
            raise ValueError
        for field in step['fields']:
            if not IDENTIFIER.fullmatch(field['id']) or field['type'] not in ('text', 'email', 'password', 'otp', 'checkbox'):
                raise ValueError


def release(root, private):
    """Consume only the selected release and the two files named by the manifest."""
    paths = list((root/'providers').glob('providers-*.json'))
    if len(paths) != 1 or not (match := re.fullmatch(r'providers-(1\.(?:[4-9]|[1-9][0-9]{1,7})\.(?:0|[1-9][0-9]{0,7}))\.json', paths[0].name)):
        raise ValueError('Expected one trusted 1.x provider release from 1.4.0 in providers/')
    version = match[1]
    manifest = private(root, 'providers/'+paths[0].name, 16384)
    contracts = private(root, 'providers/contracts-'+version+'.json', 65536)
    try:
        published, catalog = json.loads(manifest), json.loads(contracts)
        for document in (published, catalog):
            if (set(document) != {'schema_version', 'providers'} or type(document['schema_version']) is not int or
                    document['schema_version'] != 1 or len(document['providers']) != 2 or
                    {row['provider_id'] for row in document['providers']} != TYPES.keys()):
                raise ValueError
        metadata = {row['provider_id']: row for row in published['providers']}
        artifacts = {}
        for row in catalog['providers']:
            identifier, digest = row['provider_id'], row['sha256']
            if (row['version'] != version or not re.fullmatch('[a-f0-9]{64}', digest) or
                    metadata[identifier] != {'provider_id': identifier, 'version': version, 'sha256': digest}):
                raise ValueError
            validate_contract(row['contract'], identifier)
            filename = digest+'.php'
            body = private(root, 'providers/packages/'+filename, 1024*1024)
            if filename in artifacts or hashlib.sha256(body).hexdigest() != digest:
                raise ValueError
            artifacts[filename] = body
        return published['providers'], manifest, contracts, artifacts
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValueError('Invalid provider release, package digest or login contract') from None


def configure(root, private, env, files, domain, client_id, *, auto_tls=False):
    """Prepare role-specific read-only mounts. Never write credential values into env."""
    def read(name):
        return private(root, 'secrets/providers/'+name, 65536)

    def put(service, name, data):
        path = service+'/'+name
        if path in files:
            raise ValueError('Duplicate managed provider mount for '+service)
        files[path] = base64.b64encode(data).decode()

    def configure_role(name, **settings):
        reserved = ('CELESTIA_LOCAL_', 'CELESTIA_PROVIDER_', 'AUTH_PROVIDER_', 'INFRA_PROVIDER_',
                    'GATEWAY_PROVIDER_', 'PROVIDERS_HOST_', 'AUTH_DEV_PROVIDER_', 'INFRA_DEV_SANDBOX')
        if any(line.startswith(reserved) or line.partition('=')[0] in settings for line in env[name].splitlines()):
            raise ValueError('Remove local or managed provider settings from '+name+'.env')
        env[name] += '\n' + ''.join(k+'='+v+'\n' for k, v in settings.items())

    credentials = {name: read(name).removesuffix(b'\n') for name in TOKENS+IDS}
    seen = {base64.b64decode(files[name]).strip() for name in (
        'auth-api/infra_portal_client_secret', 'auth-api/infra_workload_verifier', 'network-portal/session-key')}
    if len(seen) != 3:
        raise ValueError('Portal and workload credentials must be independent')
    for name in TOKENS:
        value = credentials[name]
        if not re.fullmatch(rb'[A-Za-z0-9_-]{43}', value) or value in seen:
            raise ValueError('Invalid or reused provider credential')
        seen.add(value)
    key = credentials['totp-enrollment-key']
    if base64.urlsafe_b64encode(base64.urlsafe_b64decode(key+b'=')) != key+b'=':
        raise ValueError('Invalid TOTP enrollment key')
    for name in IDS:
        if not re.fullmatch(rb'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', credentials[name]):
            raise ValueError('Invalid provider client identifier')
    if len({client_id.lower().encode(), *(credentials[name] for name in IDS)}) != 3:
        raise ValueError('Provider and portal OAuth clients must be independent')

    packages, manifest, contracts, artifacts = release(root, private)
    put('provider-host', 'host.json', manifest)
    put('provider-input', 'provider-contracts.json', contracts)
    for name, body in artifacts.items():
        put('provider-packages', name, body)
    if not auto_tls or any((root/'secrets/providers'/n).exists() for n in ('ca.pem','host.key','host.crt','primary.key','primary.crt')):
        ca = read('ca.pem')
        for role, stem in (('celestia', 'primary'), ('provider-host', 'host')):
            cert, key = read(stem+'.crt'), read(stem+'.key')
            validate_tls(ca, cert, key, role)
            put(role, stem+'.crt', cert)
            put(role, stem+'.key', key)
        if files['celestia/primary.key'] == files['provider-host/host.key']:
            raise ValueError('Use distinct TLS keys for placement and provider host')
        for role in ('provider-host', 'gateway', 'celestia'):
            put(role, 'provider-ca.pem', ca)
    for role, names in (
        ('provider-input', AUTH_INPUT),
        ('gateway', ('auth-gateway.token', 'gateway-primary.token', 'gateway-host.token')),
        ('celestia', ('gateway-primary.token', 'primary-host.token')),
        ('provider-host', ('primary-host.token', 'gateway-host.token', 'mesh-writer-id',
                           'mesh-writer-secret', 'totp-enrollment-key')),
    ):
        for name in names:
            put(role, name, credentials[name])
    for field in ('id', 'secret'):
        put('celestia', 'keyforge_oauth-auth-api-owner-celestianova-owner-registry-client-'+field,
            credentials['mesh-reader-'+field])
    for role, caller in (('gateway', 'gateway'), ('celestia', 'primary')):
        host = dict(host_id='provider-host', origin=HOST, token_file=SECRETS+caller+'-host.token',
                    ca_file=SECRETS+'provider-ca.pem')
        roster = dict(schema_version=1, hosts=[host])
        if role == 'celestia':
            roster['packages'] = [dict(row, hosts=['provider-host']) for row in packages]
        put(role, caller+'.json', json.dumps(roster).encode())

    auth = 'https://'+domain
    configure_role('auth-api', AUTH_PROVIDER_GATEWAY_ORIGIN=auth,
                   AUTH_PROVIDER_GATEWAY_TOKEN_FILE='/run/auth/provider-gateway.token',
                   AUTH_PROVIDER_CONTRACT_MANIFEST_FILE='/run/auth/provider-contracts.json',
                   INFRA_PROVIDER_HOST_INSTANCE_ID='provider-host', INFRA_PROVIDER_HOST_MESH_ENDPOINT=HOST,
                   INFRA_PROVIDER_MESH_READER_ID_FILE='/run/auth/mesh-reader-id',
                   INFRA_PROVIDER_MESH_READER_SECRET_FILE='/run/auth/mesh-reader-secret',
                   INFRA_PROVIDER_MESH_WRITER_ID_FILE='/run/auth/mesh-writer-id',
                   INFRA_PROVIDER_MESH_WRITER_SECRET_FILE='/run/auth/mesh-writer-secret')
    configure_role('gateway', GATEWAY_PROVIDER_PRIMARY_ORIGIN=PRIMARY,
                   GATEWAY_PROVIDER_PARENT_TOKEN_FILE=SECRETS+'auth-gateway.token',
                   GATEWAY_PROVIDER_PRIMARY_TOKEN_FILE=SECRETS+'gateway-primary.token',
                   GATEWAY_PROVIDER_HOSTS_FILE=SECRETS+'gateway.json',
                   GATEWAY_PROVIDER_PRIMARY_CA_FILE=SECRETS+'provider-ca.pem')
    configure_role('celestia', CREDENTIALS_DIRECTORY='/run/secrets', CELESTIA_PRIMARY_AUTH_DISCOVERY_ENABLED='1',
                   CELESTIA_PROVIDER_PRIMARY_NODE_ID='celestia',
                   CELESTIA_PROVIDER_PRIMARY_BIND='0.0.0.0', CELESTIA_PROVIDER_PRIMARY_PORT='8093',
                   CELESTIA_PROVIDER_PRIMARY_ORIGIN=PRIMARY, CELESTIA_PROVIDER_AUTH_REGISTRY_ORIGIN=auth,
                   CELESTIA_PROVIDER_PRIMARY_TLS_CERT=SECRETS+'primary.crt',
                   CELESTIA_PROVIDER_PRIMARY_TLS_KEY=SECRETS+'primary.key',
                   CELESTIA_PROVIDER_PRIMARY_TOKEN_FILE=SECRETS+'gateway-primary.token',
                   CELESTIA_PROVIDER_HOSTS_FILE=SECRETS+'primary.json',
                   CELESTIA_PROVIDER_REGISTRY_OAUTH_AUTHORITY='auth-api-owner',
                   CELESTIA_PROVIDER_REGISTRY_OAUTH_APPLICATION='celestianova-owner-registry')
    configure_role('provider-host', PROVIDERS_HOST_MANIFEST_FILE=SECRETS+'host.json',
                   PROVIDERS_HOST_PACKAGES_ROOT='/run/provider-packages',
                   PROVIDERS_HOST_ENSURE_TOKEN_FILE=SECRETS+'primary-host.token',
                   PROVIDERS_HOST_VERIFY_TOKEN_FILE=SECRETS+'gateway-host.token',
                   PROVIDERS_HOST_BIND_ADDRESS='0.0.0.0', PROVIDERS_HOST_PORT='8094',
                   PROVIDERS_HOST_TLS_CERT_FILE=SECRETS+'host.crt', PROVIDERS_HOST_TLS_KEY_FILE=SECRETS+'host.key',
                   PROVIDERS_HOST_MESH_AUTH_ORIGIN=auth, PROVIDERS_HOST_MESH_INSTANCE_ID='provider-host',
                   PROVIDERS_HOST_MESH_ENDPOINT=HOST, PROVIDERS_HOST_MESH_CLIENT_ID_FILE=SECRETS+'mesh-writer-id',
                   PROVIDERS_HOST_MESH_CLIENT_SECRET_FILE=SECRETS+'mesh-writer-secret',
                   PROVIDERS_HOST_TOTP_ENROLLMENT_KEY_FILE=SECRETS+'totp-enrollment-key')
