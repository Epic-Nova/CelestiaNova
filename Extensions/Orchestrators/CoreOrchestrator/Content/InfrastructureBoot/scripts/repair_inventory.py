"""Generate a pinned, single-container repair for pre-local-image dashboards."""
import base64
import hashlib
from pathlib import Path

OLD = '37f8f9175edb2fef814bf64e7b0c06f9c03ea3f57c6da1de6486e37442a971e5'
NEW = 'fc6d558980751d10c1e51e5a45045f89e5e40743e6068186d2029c03ab628a55'

SCRIPT = r"""set -eu
name=cn-owner-celestia
test "$(docker inspect --format '{{.State.Health.Status}}' "$name")" = healthy || {
  echo 'Primary is not healthy. No change made.'; exit 1;
}
check_inventory() {
  docker exec -i "$name" python3 -IB - <<'CHECK'
import sys,json,pathlib
sys.path.insert(0,'/opt/infrastructureboot')
import dashboard
cfg=json.loads(pathlib.Path('/state/dashboard/dashboard.json').read_bytes())
rows=list(dashboard.deployment_rows(cfg,{'packages':True},{'internal'},set()))
rows=[r for r in rows if r['id'].startswith('package:')]
if not rows or len(rows)!=len(cfg['packages']):
    sys.exit('Incomplete package inventory')
print('Inventory readable. Packages:',len(rows))
CHECK
}
state=$(docker exec -i -u 0 "$name" python3 -IB - <<'PATCH'
import base64,hashlib,os,pathlib,sys,tempfile
path=pathlib.Path('/opt/infrastructureboot/dashboard.py')
backup=path.with_suffix('.py.pre-inventory')
if path.resolve(strict=True)!=path or path.stat().st_uid!=0:
    sys.exit('Unexpected Primary module location or owner')
digest=hashlib.sha256(path.read_bytes()).hexdigest()
if digest=='__NEW__':
    print('current')
    sys.exit(0)
if digest!='__OLD__' or backup.exists():
    sys.exit('Unrecognized build or existing backup. No changes made.')
data=base64.b64decode('__CONTENT__',validate=True)
if hashlib.sha256(data).hexdigest()!='__NEW__':
    sys.exit('Invalid repair payload')
compile(data,str(path),'exec')
with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as out:
    out.write(data)
    os.fchmod(out.fileno(),0o644)
os.link(path,backup)
os.replace(out.name,path)
print('updated')
PATCH
)
if [ "$state" = current ]; then
  echo 'Inventory fix already present.'
  check_inventory
  exit 0
fi
test "$state" = updated
ready() {
  docker restart "$name" >/dev/null || return 1
  for i in {1..45}; do
    sleep 2
    if [ "$(docker inspect --format '{{.State.Health.Status}}' "$name")" = healthy ]; then return 0; fi
  done
  return 1
}
if check_inventory && ready && check_inventory; then
  echo 'Primary healthy. Reconnect in Network control.'
else
  echo 'Inventory or health check failed. Restoring previous module.'
  docker exec -u 0 "$name" python3 -IB -c 'import os; p="/opt/infrastructureboot/dashboard.py"; os.replace(p+".pre-inventory",p)'
  ready || echo 'Check Primary container health.'
  exit 1
fi
"""


def script():
    data = (Path(__file__).resolve().parents[1]/'deploy/celestia/dashboard.py').read_bytes()
    if hashlib.sha256(data).hexdigest() != NEW:
        raise ValueError('Unexpected dashboard source revision')
    return SCRIPT.replace('__NEW__', NEW).replace('__OLD__', OLD).replace(
        '__CONTENT__', base64.b64encode(data).decode('ascii')).encode()
