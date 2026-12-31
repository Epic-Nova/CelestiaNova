"""Offline day-one bootstrap inside the reviewed Celestia Linux image."""
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile

NATIVE = '/opt/celestianova/bin/CelestiaNova'
ROOT = Path('/bootstrap')
MOUNT = '/run/owner/'
FLEET = 'fleet-registry'
PACKAGES = 'package-service'


def store(path, data):
    if not isinstance(data, bytes):
        data = json.dumps(data).encode()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def secret(name):
    path = ROOT/'vault'/name
    if not path.exists():
        store(path, secrets.token_urlsafe(32).encode())
    data = path.read_bytes()
    if not re.fullmatch(rb'[A-Za-z0-9_-]{43}', data):
        raise ValueError('Invalid bootstrap secret')
    return data


def forge(*args):
    subprocess.run([NATIVE, '--run-once','--load-extension','keyforge',*args],
                   env=dict(os.environ, KEYFORGE_PKI_ROOT=str(ROOT/'pki'),
                            CREDENTIALS_DIRECTORY=str(ROOT/'vault')),
                   stdout=subprocess.DEVNULL, check=True, timeout=60)


def issue(name, client=False):
    scope = 'client' if client else 'internal'
    forge('--keyforge-'+scope, name)
    index = json.loads((ROOT/'pki/index.json').read_bytes())
    version = index['active'][scope+'/'+name]
    if not re.fullmatch('[a-f0-9]{32}',version):
        raise ValueError('Unexpected certificate ID')
    path = ROOT/'pki'/version
    cmd = ['openssl','verify','-CAfile', ROOT/'pki/authority/ca.pem',
           '-purpose','sslclient' if client else 'sslserver']
    if not client:
        cmd.extend(['-verify_hostname',name])
    subprocess.run([*cmd,path/'fullchain.pem'],check=True,stdout=subprocess.DEVNULL)
    return path


def initialize(addresses, roles, providers=False):
    os.umask(0o077)
    for name in ['pki','vault','auth','keyforge',FLEET,PACKAGES,'host']:
        (ROOT/name).mkdir(exist_ok=True,mode=0o700)
    ca = ROOT/'pki/authority/ca.pem'
    if (ROOT/'initialized').exists():
        for path in [ca,ROOT/'auth/auth-jwk.json',ROOT/'vault/keyforge_pki-ca-password',
                     ROOT/'vault/root-key',ROOT/'vault/admin-token']:
            if not path.is_file():
                raise RuntimeError('Restore the original KeyForge backup')
    secret('keyforge_pki-ca-password')
    if not ca.exists():
        forge('--keyforge-ca','init')
    forge('--keyforge-provision-signing',str(ROOT/'auth'))
    auth = ROOT/'auth'
    if not (auth/'auth-jwk.json').is_file():
        raise RuntimeError('Signing key unavailable')
    store(ROOT/'keyforge/auth-jwks',(auth/'auth-jwks.json').read_bytes())
    for name in ['root-key','admin-token']:
        store(ROOT/'keyforge'/name,secret(name))
    store(auth/'ca.pem',ca.read_bytes())
    profile = issue('auth-profile.internal',True)
    store(auth/'profile.pem',subprocess.check_output(['openssl','x509','-in',profile/'fullchain.pem','-pubkey','-noout']))
    for service in ['keyforge',FLEET,PACKAGES,'host','gateway']:
        (ROOT/service).mkdir(exist_ok=True,mode=0o700)
        folder = ROOT/service
        store(folder/'ca.pem',ca.read_bytes())
        for client in ([True] if service in ('host','gateway') else [False] if service=='keyforge' else [False,True]):
            cert = issue(service+'.internal',client)
            prefix = 'client' if client else 'tls'
            store(folder/(prefix+'.pem'),(cert/'fullchain.pem').read_bytes())
            store(folder/(prefix+'.key'),(cert/'privkey.pem').read_bytes())
    if providers:
        folder=ROOT/'providers'
        folder.mkdir(exist_ok=True,mode=0o700)
        for hostname, stem in [('celestia','primary'),('provider-host','host')]:
            cert=issue(hostname)
            store(folder/(stem+'.crt'),(cert/'fullchain.pem').read_bytes())
            store(folder/(stem+'.key'),(cert/'privkey.pem').read_bytes())
    if not roles or any(not re.fullmatch('[a-z][a-z0-9-]{0,47}',r) for r in roles):
        raise ValueError('Invalid initial assignment')
    catalog = {r:dict(package='net.epicnova.role.'+r,channel='stable',update_window='1h') for r in roles}
    for service,port in [(FLEET,8444),(PACKAGES,8443)]:
        folder = ROOT/service
        cfg = dict(bind=addresses[service],port=port,workers=32,ca_file=MOUNT+'ca.pem',
                   cert=MOUNT+'tls.pem',key=MOUNT+'tls.key',client_cert=MOUNT+'client.pem',
                   client_key=MOUNT+'client.key',database='/state/'+service+'.sqlite',policy=MOUNT+'policy.json')
        for token in ['catalog','artifact']+(['view'] if service==FLEET else ['upload','base']):
            cfg[token+'_token_file']=MOUNT+token
            store(folder/token,secret(token))
        if service==FLEET:
            cfg['registry']='https://package-service.internal:8443'
            for token in ['controller','host-token','package-token']:
                store(folder/token,secret(token))
            for token in ['view','host-token','package-token']:
                store(ROOT/'host'/token,secret(token))
            policy=dict(roles={r:dict(data,feature_seconds=3600,DownloadType='PackageServer') for r,data in catalog.items()},
                        controller_token_file=MOUNT+'controller',
                        hosts={'owner-host':dict(allowed=roles,initial=roles,token_file=MOUNT+'host-token',
                                                 package_token_file=MOUNT+'package-token')})
        else:
            cfg.update(fleet_registry='https://fleet-registry.internal:8444',storage='/state/archives')
            if (folder/'release.gpg').exists():
                cfg.update(keyring=MOUNT+'release.gpg',fingerprint=(folder/'fingerprint').read_text().strip())
            else:
                cfg['catalog_only']=True
            policy=dict(roles=catalog,subscribers=['owner-host'])
        store(folder/'policy.json',policy)
        store(folder/'service.json',cfg)
    store(ROOT/'initialized',dict(roles=roles))


if __name__=='__main__':
    initialize(json.loads(sys.argv[1]),sys.argv[2:],os.getenv('OWNER_PROVIDER_TLS')=='1')
