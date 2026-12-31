#!/bin/bash
# Run on the installed Ubuntu host. Only the portal container is modified.
set -euo pipefail
container=cn-owner-network-portal
docker=(sudo docker)
if [[ $EUID == 0 ]]; then docker=(docker); fi

probe() {
  "${docker[@]}" exec -i "$container" node - <<'JS'
const http = require('node:http');
const {origin,host} = new URL(process.env.EPIC_NOVA_NOVA_ID_REDIRECT_URI);
function check(route) {
  return new Promise((resolve,reject) => {
    http.get({host:'127.0.0.1',port:4321,path:'/network/api/nova-id/'+route,
      headers:{host,origin,'x-forwarded-proto':'https','x-requested-with':'XMLHttpRequest'}},
      res=>{res.resume();resolve(res.statusCode)})
      .on('error',reject).setTimeout(15000,function(){this.destroy(new Error('timeout'))});
  });
}
(async()=>{
  const status=await check('session');
  console.log('HTTPS origin check:',status);
  if(status===403) process.exit(20);
  if(status!==200) process.exit(21);
  const config=await check('configuration');
  console.log('Nova ID configuration:',config);
  if(config!==200) process.exit(22);
})().catch(()=>process.exit(23));
JS
}
if probe; then echo 'Portal already configured.'; exit 0; else status=$?; fi
if [[ $status != 20 ]]; then echo "Unexpected portal response ($status). No changes made."; exit 1; fi

"${docker[@]}" exec -i -u 0 "$container" node - <<'JS'
const fs=require('node:fs'), assert=require('node:assert/strict');
const url=new URL(process.env.EPIC_NOVA_NOVA_ID_REDIRECT_URI);
assert.equal(url.protocol,'https:');
assert.equal(url.href,'https://'+url.hostname+'/network/login/');
assert.match(url.hostname,/^[a-z0-9.-]+$/);
const dir='dist/server/chunks/';
const marker='"allowedDomains":[]';
const files=fs.readdirSync(dir).filter(n=>n.endsWith('.mjs')).map(n=>dir+n)
  .filter(p=>fs.readFileSync(p,'utf8').includes(marker));
assert.equal(files.length,1,'Expected one unconfigured Astro manifest');
const file=files[0], text=fs.readFileSync(file,'utf8');
assert.equal(text.split(marker).length,2);
assert.ok(text.includes('validateForwardedHeaders'));
const replacement='"allowedDomains":'+JSON.stringify([{hostname:url.hostname,protocol:'https'}]);
const next=file+'.new';
fs.writeFileSync(next,text.replace(marker,replacement),{flag:'wx',mode:0o644});
fs.copyFileSync(file,file+'.pre-https',fs.constants.COPYFILE_EXCL);
fs.renameSync(next,file);
console.log('Configured HTTPS for',url.hostname);
JS
"${docker[@]}" restart "$container" >/dev/null
for attempt in {1..15}; do
  sleep 1
  if probe; then echo 'Portal ready. Reload the login page.'; exit 0; else status=$?; fi
  if [[ $status == 22 ]]; then echo 'HTTPS origin accepted. Check Auth API and portal secrets.'; exit 1; fi
  if [[ $status != 23 ]]; then break; fi
done
echo 'Portal failed its HTTPS check. Restoring previous manifest.'
"${docker[@]}" exec -u 0 "$container" sh -ec 'cd dist/server/chunks; for f in *.mjs.pre-https; do mv "$f" "${f%.pre-https}"; done'
"${docker[@]}" restart "$container" >/dev/null
exit 1
