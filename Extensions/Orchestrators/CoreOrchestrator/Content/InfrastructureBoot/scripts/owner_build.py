"""Prepare immutable Git contexts locally. Only the Ubuntu host runs Docker."""
import base64
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import subprocess
import tarfile
import tempfile

import owner_sources

PROVIDER='https://github.com/Epic-Nova/Nova-Authentication-Providers.git'
PROVIDER_REV='a20ad4c0026327517cfa55c31de417831ac0c4a5'
INFRA='Extensions/Orchestrators/CoreOrchestrator/Content/InfrastructureBoot'
DNS='Extensions/Orchestrators/Networking/CoreDNSOrchestrator/Content/Plugins'
ROOTS=('CMakeLists.txt','Source','Extensions','Tools','Utilities','Content','Docs')
ROLES=('owner','provider-host','redis','rabbitmq','coredns','stalwart')


def checkout():
    root=Path(os.environ.get('CELESTIA_SOURCE_DIRECTORY',Path(__file__).resolve().parents[6])).resolve()
    for path in (root,*root.parents):
        if (path/'.git').exists() and (path/INFRA/'scripts/build-native-role.sh').is_file():
            return path
    raise ValueError('Run Celestia.command from a CelestiaNova Git checkout')


def revision():
    return owner_sources.git('rev-parse','--verify','HEAD^{commit}',directory=checkout()).decode().strip()


def check(spec):
    if (not isinstance(spec,dict) or set(spec)!={'celestia','providers'} or
            not isinstance(spec['celestia'],str) or not owner_sources.SHA.fullmatch(spec['celestia']) or
            spec['providers']!=PROVIDER_REV):
        raise ValueError('Review server build revisions in Plan')
    actual=owner_sources.git('rev-parse','--verify',spec['celestia']+'^{commit}',directory=checkout())
    if actual.decode().strip()!=spec['celestia']:
        raise ValueError('Missing Celestia commit')


def provider(snapshot, destination):
    snapshot.fetch(dict(repository=PROVIDER,ref=PROVIDER_REV,context='.',dockerfile='Host/Dockerfile'),destination)


def prepare(root, plan, private):
    # Package the two small PHP modules locally so the original manifest checks run before SSH.
    with tempfile.TemporaryDirectory() as tmp:
        folder=Path(tmp)
        provider(owner_sources.Snapshots(folder),folder/'provider.tar')
        with tarfile.open(folder/'provider.tar') as src:
            for member in src:
                name=PurePosixPath(member.name)
                if not member.isfile() or name.is_absolute() or '..' in name.parts:
                    raise ValueError('Unexpected provider source')
                path=folder/name
                path.parent.mkdir(parents=True,exist_ok=True)
                with path.open('xb') as f:
                    f.write(src.extractfile(member).read())
        subprocess.run(['node',folder/'package-providers.mjs',folder/'release','1.4.0'],
                       cwd=folder,check=True,timeout=60,capture_output=True)
        for file in sorted((folder/'release').rglob('*')):
            if not file.is_file():
                continue
            relative=Path('providers')/file.relative_to(folder/'release')
            target=root/relative
            if target.resolve()!=target:
                raise ValueError('Unexpected provider path')
            target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            if target.exists():
                if private(root,str(relative))!=file.read_bytes():
                    raise ValueError('Different provider package already exists')
            else:
                with os.fdopen(os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'wb') as out:
                    out.write(file.read_bytes())
    for name in ['auth-api','novaverse','portfolio-api','everything-gorgeous-api']:
        node=next((x for x in plan['nodes'] if x['id']==name),{})
        src=node.get('source')
        if not src or not src['enabled']:
            continue
        path=root/src['env_file']
        previous=private(root,src['env_file'])
        if name=='portfolio-api' and src.get('dockerfile')=='@celestia/laravel' and not previous.strip():
            previous_template=b'APP_KEY=\n'
        else:
            previous_template=previous
        value=previous_template
        if 'app_key_ref' not in node:
            value=re.sub(rb'(?m)^APP_KEY=$',lambda _:b'APP_KEY=base64:'+base64.b64encode(secrets.token_bytes(32)),value)
        if name=='auth-api':
            value=re.sub(rb'(?m)^REDIS_PASSWORD=$',lambda _:b'REDIS_PASSWORD='+secrets.token_urlsafe(32).encode(),value)
        if value!=previous:
            with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as out:
                out.write(value)
            if private(root,src['env_file'])!=previous:
                Path(out.name).unlink()
                raise ValueError('Environment changed during setup')
            os.replace(out.name,path)


def entry(out,name,data):
    info=tarfile.TarInfo(name)
    info.size=len(data)
    info.mode=0o644
    out.addfile(info,io.BytesIO(data))


def owner_builder(recipe):
    # Compose this on the client so existing Git pins also get a warm Cargo cache.
    build=b'RUN mkdir /work && bash '
    if recipe.count(build)!=1 or b'COPY . .' not in recipe.partition(build)[0]:
        raise ValueError('Unsupported owner build recipe')
    fetch=(b"""RUN cargo fetch --locked --target "$(rustc -vV | sed -n 's/^host: //p')" """
           b'--manifest-path Extensions/Services/Infrastructure/NovaGatewayService/Source/Rust/Cargo.toml\n')
    return recipe.replace(build,fetch+build,1)


def contexts(spec,folder,snapshots):
    check(spec)
    provider(snapshots,folder/'build-provider-host')
    with tempfile.TemporaryFile() as raw:
        subprocess.run(['git','archive','--format=tar',spec['celestia'],'--',*ROOTS],
                       cwd=checkout(),stdout=raw,check=True,timeout=180)
        raw.seek(0)
        with tarfile.open(fileobj=raw) as src:
            def data(name):
                return src.extractfile(INFRA+'/deploy/'+name).read()
            with owner_sources.docker_context(folder/'build-owner') as out:
                for m in src:
                    path=PurePosixPath(m.name)
                    if m.isdir():
                        continue
                    if not m.isfile() or path.is_absolute() or '..' in path.parts:
                        raise ValueError('Unsafe source path')
                    if path.name.startswith('.env') or path.name in ('.netrc','.npmrc','auth.json') or path.suffix in ('.key','.pfx','.p12','.pem'):
                        continue
                    out.addfile(m,src.extractfile(m))
                    if str(path.parent)==INFRA+'/deploy/celestia' and path.suffix in ('.py','.json'):
                        entry(out,path.name,src.extractfile(m).read())
                runtime=data('celestia/Dockerfile').replace(b'ARG CELESTIA_RUNTIME_IMAGE=ubuntu:24.04\n',b'').replace(
                    b'FROM ${CELESTIA_RUNTIME_IMAGE}',b'FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09').replace(b'--from=celestia_release / ',b'--from=celestia_release /release/ ')
                entry(out,'Dockerfile',owner_builder(data('owner/owner.Dockerfile'))+b'\n'+runtime)
            for role in ('redis','rabbitmq','stalwart','coredns'):
                with owner_sources.docker_context(folder/('build-'+role)) as out:
                    recipe=data('owner/'+role+'.Dockerfile')
                    if role=='stalwart':
                        entry(out,'bootstrap-registry',src.extractfile('Extensions/Orchestrators/Networking/StalwartOrchestrator/Content/bootstrap-registry').read())
                    if role=='coredns':
                        for m in src:
                            p=PurePosixPath(m.name)
                            if str(p.parent)==DNS and p.suffix in ('.go','.sum','.mod') and not p.name.endswith('_test.go'):
                                entry(out,p.name,src.extractfile(m).read())
                        build=src.extractfile(DNS+'/Dockerfile').read().split(b'RUN --mount=',1)[0]
                        recipe=build+recipe
                    entry(out,'Dockerfile',recipe)
    result={}
    for role in ROLES:
        path=folder/('build-'+role)
        result[role]=dict(digest=hashlib.sha256(path.read_bytes()).hexdigest(),length=path.stat().st_size)
    return result
