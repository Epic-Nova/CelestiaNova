"""Owner-only image builder. The management socket queues one reviewed build at a time."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time

UID = 0
LIB = Path('/usr/local/lib/celestia-owner')
ROOT = Path('/var/lib/celestia-owner-builds')
OWNER = Path('/etc/celestia-owner/installed.json')
UNIT = 'celestia-service-build.service'
SAFE_ENV = {'PATH': '/usr/bin:/bin'}
SLUG = re.compile('[a-z][a-z0-9-]{0,47}')
EXTENSION = re.compile('[a-z][a-z0-9_-]{1,63}')
PACKAGE = re.compile('[a-z0-9][a-z0-9.-]{0,79}')
KEY = re.compile('keyforge://[a-z0-9-]+(?:/[a-zA-Z0-9_-]+){1,5}')
DIGEST = re.compile('[a-f0-9]{64}')
PUBLIC = re.compile('[a-zA-Z0-9 _.,+:=@%-]{1,192}')
RELEASE = 'share/celestianova/shipping-extensions.json'
BUILTIN = 'Built-in'
MAX_DATA = 2 * 1024**3


def check(ok):
    if not ok:
        raise ValueError('Check the approved service builder settings')


def unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs))
    return result


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def trusted(path, directory=False):
    info = path.lstat()
    check(path.resolve(strict=True) == path and info.st_uid == UID and not info.st_mode & 0o022)
    if directory:
        check(stat.S_ISDIR(info.st_mode))
    else:
        check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    return info


def read(path, limit=65536):
    check(trusted(path).st_size <= limit)
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        try:
            out.write(json.dumps(data, sort_keys=True).encode())
            out.flush()
            os.fsync(out.fileno())
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def relative(name):
    check(0 < len(name) <= 512 and all(re.fullmatch('[a-zA-Z0-9_+.@-]{1,128}', part)
          and part not in ('.', '..') for part in name.split('/')))
    return name


def content(ref, packages):
    check(ref.startswith('contentforge://') and len(ref) <= 240)
    package, _, member = ref.removeprefix('contentforge://').partition('/')
    check(package in packages)
    return package, relative(member)


def rings(spec):
    choices = spec['network']
    choices = [choices] if isinstance(choices, str) else choices
    check(isinstance(choices, list) and 1 <= len(choices) <= 4
          and all(item in ('internal', 'first', 'second', 'third') for item in choices)
          and len(set(choices)) == len(choices))
    return choices


def variants(spec):
    return [dict(spec, network=name) for name in rings(spec)]


def options(spec):
    bins, packages = spec['binaries'], spec['packages']
    rings(spec)
    check(DIGEST.fullmatch(spec['release']))
    check(re.fullmatch('[a-z0-9][a-z0-9._:/-]{1,180}@sha256:[a-f0-9]{64}', spec['base']))
    check(isinstance(packages, dict) and len(packages) <= 16)
    for name, archive in packages.items():
        check(PACKAGE.fullmatch(name) and '..' not in name and name != 'none')
        check(re.fullmatch('[a-f0-9]{64}[.](tgz|tar)', archive))
    check(isinstance(bins, list) and 1 <= len(bins) <= 16 and len(set(bins)) == len(bins))
    for value in bins:
        if value != BUILTIN:
            content(value, packages)
    check(isinstance(spec['env'], dict) and len(spec['env']) <= 16)
    for key, refs in spec['env'].items():
        check(re.fullmatch('[A-Z][A-Z_0-9]{0,47}', key) and key not in ('PATH','HOME','CREDENTIALS_DIRECTORY')
              and not key.startswith(('LD_', 'PYTHON', 'CELESTIA_', 'BASH_', 'DYLD_')))
        check(isinstance(refs, list) and 0 < len(refs) <= 16)
        for ref in refs:
            if KEY.fullmatch(ref):
                check(not ref.startswith(('keyforge://pki/', 'keyforge://pki-')) and len(ref) <= 160)
            else:
                content(ref, packages)
    check(len(json.dumps(spec['env'])) <= 1024 and len(','.join(packages)) <= 512)


def plan(spec, fields):
    check(set(fields) == {'name','binary','packages','args','env'})
    check(all(isinstance(value, str) and value.isprintable() and len(value.encode()) <= 1024
              for value in fields.values()))
    check(SLUG.fullmatch(fields['name']) and fields['binary'] in spec['binaries'])
    packages = [] if fields['packages'] == 'none' else [n.strip() for n in fields['packages'].split(',')]
    check(len(set(packages)) == len(packages) and set(packages) <= set(spec['packages']))
    if fields['binary'] != BUILTIN:
        content(fields['binary'], packages)
    args = json.loads(fields['args'])
    check(isinstance(args, list) and len(args) <= 32)
    for arg in args:
        check(isinstance(arg, str))
        if arg.startswith('contentforge://'):
            content(arg, packages)
        else:
            check(PUBLIC.fullmatch(arg))
            if fields['binary'] == BUILTIN:
                check(arg.partition('=')[0] not in ('--load-extension', '--service-mode', '--daemon',
                      '--run-once', '--stop-file', '--status-file', '--status-interval-seconds'))
    env = json.loads(fields['env'], object_pairs_hook=unique)
    check(isinstance(env, dict))
    for key, ref in env.items():
        check(key in spec['env'] and ref in spec['env'][key])
        if not KEY.fullmatch(ref):
            content(ref, packages)
    return dict(name=fields['name'], binary=fields['binary'], packages=packages, args=args, env=env)


def catalog(account):
    if not (ROOT/'catalog.json').exists():
        return {}
    check(account and read(OWNER, 1024**2)['initial_account'] == account)
    trusted(ROOT, True)
    trusted(ROOT/'queue', True)
    return read(ROOT/'catalog.json')


def current():
    path = ROOT/'queue/job.json'
    return read(path) if path.exists() else {}


def busy(job):
    return job.get('state') in ('Queued', 'Building') and time.time() <= job['until']


def resource(extension, spec, job):
    rid = 'build:' + extension + ':' + digest([spec, job.get('id'), job.get('state')])[:16]
    packages = ','.join(spec['packages']) or 'none'
    building = busy(job)
    status = 'Ready'
    last = ROOT/'queue'/(extension+'.'+spec['network']+'.receipt')
    def matches():
        return job.get('extension') == extension and job.get('network') == spec['network']
    if not matches() and last.exists():
        job = read(last)
    if matches():
        status = job['state']
        if status in ('Queued','Building') and not busy(job):
            status = 'Interrupted'
        if status == 'Built':
            status += ' · ' + job['tag'] + ' · ' + job['image']
    attrs = [('Extension', extension), ('Dependencies', ', '.join(spec['dependencies'])),
             ('Packages', packages), ('KeyForge', json.dumps(spec['env'], sort_keys=True)),
             ('Last build', status)]
    fields = [
        dict(id='name', type='text', label='Service name', max=48, required=True, value=''),
        dict(id='binary', type='select', label='Server binary', options=spec['binaries'],
             value=spec['binaries'][0], required=True),
        dict(id='args', type='text', label='Public arguments · JSON array', max=1024, value='[]', required=True),
        dict(id='env', type='text', label='Environment references · JSON object', max=1024, value='{}', required=True),
        dict(id='packages', type='text', label='ContentForge packages · comma-separated IDs or none',
             max=512, value=packages, required=True),
    ]
    actions = [] if building else [dict(id='build.image', label='Build image', fields=fields)]
    return dict(id=rid, section='services', network=spec['network'], name=spec['name'], kind='Service builder',
                status='degraded' if status in ('Failed','Interrupted') else 'healthy',
                detail='A build is in progress.' if building else 'Build a local Docker image. Deployment is separate.',
                attributes=[dict(label=k, value=v) for k,v in attrs], actions=actions)


def view(account):
    specs = catalog(account)
    placements = []
    if (ROOT/'placement.json').exists():
        import owner_placement
        placements = owner_placement.resources(account)
    if not specs:
        return placements
    job = current()
    return [resource(extension, variant, job) for extension, spec in sorted(specs.items())
            for variant in variants(spec)] + placements


def apply(account, rid, command, fields):
    # owner_management holds the deployment lock through this operation.
    if rid.startswith('build:place:'):
        import owner_placement
        check(command == 'placement.apply')
        return owner_placement.enqueue(account, rid, fields)
    _, extension, _ = rid.split(':')
    policy = catalog(account)[extension]
    previous = current()
    choices = [spec for spec in variants(policy) if resource(extension, spec, previous)['id'] == rid]
    check(command == 'build.image' and not busy(previous) and len(choices) == 1)
    spec = choices[0]
    parsed = plan(spec, fields)
    job = dict(id=secrets.token_hex(12), extension=extension, network=spec['network'], policy=digest(policy), fields=fields,
               state='Queued', until=int(time.time())+60)
    job['tag'] = 'celestia-local/' + parsed['name'] + ':' + job['id']
    save(ROOT/'queue/job.json', job)
    try:
        subprocess.run(['/usr/bin/systemctl','start','--no-block', UNIT], timeout=3, env=SAFE_ENV, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        save(ROOT/'queue/job.json', dict(job, state='Failed'))
        raise
    return 'Queued image ' + job['tag'] + '. Refresh Services to check the build.'


def file_digest(path):
    checksum = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024**2), b''):
            checksum.update(chunk)
    return checksum.hexdigest()


def release(extension, spec, destination=None):
    """Check the Shipping manifest, native binaries and transitive descriptor dependencies."""
    check(EXTENSION.fullmatch(extension) and extension not in ('contentforge', 'keyforge'))
    source = ROOT/'releases'/extension
    trusted(source, True)
    manifest = source/'SHA256SUMS'
    check(trusted(manifest).st_size <= 4*1024**2 and file_digest(manifest) == spec['release'])
    descriptors = {}
    files = set()
    size = 0
    for line in manifest.read_text().splitlines():
        checksum, _, name = line.partition('  ')
        name = name.removeprefix('./')
        parts = name.split('/')
        check(DIGEST.fullmatch(checksum) and name.isprintable() and name not in files
              and parts[0] in ('Binaries','Extensions','bin','Content','lib','share','Runtime')
              and all(p not in ('', '.', '..', '.git') and not p.startswith('.env') for p in parts))
        files.add(name)
        path = source/name
        info = trusted(path)
        size += info.st_size
        check(size <= MAX_DATA)
        if destination:
            target = destination/name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            target.chmod(0o755 if info.st_mode & 0o111 else 0o644)
            path = target
        check(file_digest(path) == checksum)
        if (name.startswith('Extensions/') and name.endswith('.json') and info.st_size <= 1024**2
                and not set(parts).intersection({'Content','MenuDefinitions','Tests','Source'})):
            descriptor = json.loads(path.read_bytes())
            if isinstance(descriptor, dict) and 'id' in descriptor and 'file' in descriptor:
                ident = descriptor['id']
                check(ident not in descriptors)
                descriptors[ident] = (name, descriptor)
    check(RELEASE in files and 'bin/CelestiaNova' in files and (source/'bin/CelestiaNova').stat().st_mode & 0o111)
    shipping = read(source/RELEASE)
    roots = [extension, 'contentforge', 'keyforge']
    check(shipping['schema_version'] == 1 and shipping['requested'] == roots)
    loaded = set()
    graph = {}
    for ident in shipping['extensions']:
        check(EXTENSION.fullmatch(ident) and ident not in loaded)
        _, meta = descriptors[ident]
        deps = meta.get('dependencies', []) + meta.get('extensionDependencies', []) + meta.get('parameterSchema', {}).get('parents', [])
        check(set(deps) <= loaded)
        graph[ident] = deps
        filename = meta['file']
        check(re.fullmatch(r'lib[a-zA-Z0-9_-]+[.]so', filename)
              and ('Binaries/' + filename.removesuffix('.so') + '-Production.so') in files)
        loaded.add(ident)
    required = set(roots)
    for ident in reversed(shipping['extensions']):
        if ident in required:
            required.update(graph[ident])
    check(required == loaded == set(descriptors))
    name, main = descriptors[extension]
    check(name.startswith('Extensions/Services/') or
          (name.startswith('Extensions/Core/') and main.get('extensionKind') == 'service'))
    check(re.fullmatch('[a-zA-Z0-9_. -]{1,96}', main['name']))
    return dict(name=main['name'], dependencies=sorted(loaded-{extension}))


def unpack(spec, selected, root):
    """Accept only regular files in digest-named ContentForge cache entries."""
    total = items = 0
    root.mkdir()
    for package in selected:
        archive = ROOT/'packages'/spec['packages'][package]
        check(trusted(archive).st_size <= MAX_DATA and file_digest(archive) == archive.stem)
        with tarfile.open(archive, 'r|*') as tar:
            for entry in tar:
                items += 1
                total += entry.size
                check(items <= 10000 and 0 <= entry.size and total <= MAX_DATA)
                if entry.isdir() and entry.name in ('.','./'):
                    continue
                path = root/package/relative(entry.name.removeprefix('./'))
                if entry.isdir():
                    path.mkdir(parents=True, exist_ok=True)
                    continue
                check(entry.isreg() and not entry.issparse() and not entry.mode & 0o6000)
                path.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(entry) as src, path.open('xb') as dst:
                    shutil.copyfileobj(src, dst)
                check(path.stat().st_size == entry.size)
                path.chmod(0o755 if entry.mode & 0o111 else 0o644)
        check((root/package).is_dir())


def resolve(ref, root, selected, binary=False):
    if not ref.startswith('contentforge://'):
        return ref
    package, member = content(ref, selected)
    file = root/package/member
    check(file.is_file() and (not binary or file.stat().st_mode & 0o111))
    return '/opt/contentforge/' + package + '/' + member


def stage(extension, spec, parsed, context):
    check(release(extension, spec, context/'release') == {k:spec[k] for k in ('name','dependencies')})
    packs = context/'packages'
    unpack(spec, parsed['packages'], packs)
    settings = dict(extension=extension, name=parsed['name'], release=spec['release'],
                    packages={p:spec['packages'][p] for p in parsed['packages']},
                    binary=resolve(parsed['binary'], packs, parsed['packages'], True),
                    args=[resolve(a, packs, parsed['packages']) for a in parsed['args']],
                    env={k:resolve(v, packs, parsed['packages']) for k,v in parsed['env'].items()})
    (context/'service.json').write_text(json.dumps(settings))
    shutil.copyfile(LIB/'service_runtime.py', context/'runtime.py')
    (context/'Dockerfile').write_text(f"""FROM {spec['base']}
COPY release/ /opt/celestianova/
COPY packages/ /opt/contentforge/
COPY --chmod=0444 runtime.py service.json /opt/service/
ENV HOME=/tmp LD_LIBRARY_PATH=/opt/celestianova/Binaries:/opt/celestianova/lib
WORKDIR /opt/celestianova
USER 10001:10001
RUN ["python3", "-IB", "/opt/service/runtime.py", "--check"]
ENTRYPOINT ["python3", "-IB", "/opt/service/runtime.py"]
""")


def build(job):
    extension = job['extension']
    spec = read(ROOT/'catalog.json')[extension]
    check(job['policy'] == digest(spec))
    options(spec)
    check(job['network'] in rings(spec))
    spec = dict(spec, network=job['network'])
    parsed = plan(spec, job['fields'])
    check(re.fullmatch('[a-f0-9]{24}', job['id']) and job['tag'] == 'celestia-local/' + parsed['name'] + ':' + job['id'])
    with tempfile.TemporaryDirectory(dir=ROOT/'work') as temporary:
        root = Path(temporary)
        context = root/'context'
        context.mkdir()
        stage(extension, spec, parsed, context)
        # Docker receives only reviewed public runtime files. No API accepts a Dockerfile,
        # build argument, host path, arbitrary image name, registry URL or Docker flag.
        iid = root/'iid'
        subprocess.run(['/usr/bin/docker', 'build', '--network=none', '--pull=false', '--iidfile', str(iid),
                        '--tag', job['tag'], str(context)], timeout=900, check=True,
                       env=dict(SAFE_ENV, HOME=str(root), DOCKER_CONFIG=str(root/'docker')),
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        image = iid.read_text().strip()
        check(re.fullmatch('sha256:[a-f0-9]{64}', image))
        return image


def worker():
    path = ROOT/'queue/job.json'
    with (ROOT/'queue/build.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        job = current()
        check(job['state'] == 'Queued' and busy(job))
        job.update(state='Building', until=int(time.time())+1250)
        save(path, job)
        try:
            image = build(job)
        except Exception:
            save(path, dict(job, state='Failed'))
            raise
        receipt = dict(state='Built', id=job['id'], extension=job['extension'], network=job['network'], tag=job['tag'], image=image)
        save(ROOT/'queue'/(job['extension']+'.'+job['network']+'.receipt'), receipt)
        save(path, receipt)


if __name__ == '__main__':
    os.umask(0o022)
    try:
        worker()
    except Exception:
        raise SystemExit(1) from None
