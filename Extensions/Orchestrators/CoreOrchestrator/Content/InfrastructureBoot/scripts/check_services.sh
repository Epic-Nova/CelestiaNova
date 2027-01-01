set -eu
for service in network-portal gateway auth-api novaverse celestia redis; do
    docker inspect --format '{{.Name}} {{.State.Status}} restarts={{.RestartCount}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "cn-owner-$service" || true
done
# Keep the live probe separate from the last persisted report. Never forward
# arbitrary container output, even when the website fails during PHP startup.
gateway_report=$(timeout 15s docker exec --user www-data cn-owner-novaverse php artisan status:report-gateway --check --no-interaction --no-ansi 2>/dev/null || true)
if ! printf '%s\n' "$gateway_report" | grep -Ex 'Live Gateway HTTPS: (ready \([0-9]{1,6} ms\)|connection, TLS or timeout|HTTP [0-9]{3}|unexpected (environment|deployment)|invalid Gateway readiness response|HTTPS request failed)|Last saved Gateway report: (none|[0-9T:+-]{25}) \((unknown|fresh|stale)\)|Recent history samples: [0-9]{1,2}'; then
    echo 'Gateway reports unavailable. Check the NovaVerse release, status registration and history database.'
fi
curl -q --noproxy '*' -sS --max-time 10 -H 'Host: auth.api.epicnova.net' -H 'X-Forwarded-Proto: https' -H 'Accept: application/json' -o /dev/null -w 'Direct Auth discovery HTTP %{http_code} %{content_type}\n' 'http://172.30.240.10:8080/api/v1/discovery/endpoints?page=1&per_page=10' || true
docker exec -i cn-owner-network-portal node --input-type=module <<'JS'
const env=process.env;
const shared=env.EPIC_NOVA_CONTROL_ORIGIN===env.EPIC_NOVA_NOVA_ID_AUTH_ORIGIN;
const origin=env.EPIC_NOVA_GATEWAY_ORIGIN||(shared&&env.EPIC_NOVA_CONTROL_ORIGIN);
if(origin!=='https://auth.api.epicnova.net'){
  console.log('Unexpected gateway origin. Check portal environment settings.');
  process.exit(1);
}
for (const path of ['/gateway/v1/status','/','/api/v1/discovery/endpoints?page=1&per_page=10','/api/v1/discovery/endpoints?page=1&per_page=50','/api/auth/v1/discovery/endpoints?page=1&per_page=20']){
  try {
    const response=await fetch(origin+path,{redirect:'manual',signal:AbortSignal.timeout(10000),headers:{Accept:'application/json'}});
    const body=await response.json().catch(()=>null);
    const code=body?.error?.code??body?.code??body?.error;
    console.log(path,'HTTP',response.status,body?'JSON':'non-JSON',
      typeof code==='string'&&/^[a-z_]{2,50}$/i.test(code)?code:'',
      Array.isArray(body?.services)?body.services.length+' services':'');
  }catch(error){console.log(path,error.cause?.code||error.name)}
}
JS
