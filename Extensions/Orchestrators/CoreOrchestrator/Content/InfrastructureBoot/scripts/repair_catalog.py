"""Repair the stock owner gateway catalog binding without rebuilding images."""
import fcntl
import json
import secrets
import signal
import subprocess
import time
from pathlib import Path


def remote(r, settings):
    name='cn-owner-gateway'
    def inspect(container):
        return json.loads(r.run('docker','inspect','--type','container',container))[0]
    def probe():
        return r.run('docker','exec','cn-owner-network-portal','node','-e',"""
        const origin=process.env.EPIC_NOVA_CONTROL_ORIGIN;
        (async()=>{
          for(const path of ['/','/gateway/v1/status']){
            const res=await fetch(origin+path,{redirect:'error',signal:AbortSignal.timeout(6000)});
            const body=await res.json();
            if(!res.ok || (path==='/'&&!Array.isArray(body.data?.services)))process.exit(1);
          }
        })().catch(()=>process.exit(1))
        """,timeout=18)
    with (r.ROOT/'.deployment.lock').open('a') as lock,(r.ROOT/'gateway-repair.lock').open('a') as proxy:
        for f in (lock,proxy):
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        old=inspect(name)
        image=json.loads((r.ROOT/'installed.json').read_bytes())['images']['gateway']
        expected=settings(old)
        env=dict(v.split('=',1) for v in expected['env'])
        url='http://celestia-primary:19080/catalog'
        ip=r.networks('celestia')[0][1]
        alias='celestia-primary:'+ip
        r.require(old['Image']==image and old['State']['Running'] and old['Config']['Labels'].get('celestia.bootstrap')
                  and expected['networks']=={'cn-'+k:v for k,v in r.networks('gateway')}
                  and inspect('cn-owner-celestia')['NetworkSettings']['Networks']['cn-data']['IPAddress']==ip
                  and env.get('GATEWAY_ALLOW_INTERNAL_HTTP')=='true'
                  and env.get('GATEWAY_PRIMARY_CATALOG_URL','') in ('',url),'Unexpected gateway configuration')
        print('Checking Primary catalog before gateway changes.',flush=True)
        body=json.loads(r.run('curl','-q','--noproxy','*','-fsS','--max-time','8','http://'+ip+':19080/catalog'))
        r.require(isinstance(body['data']['services'],list),'Primary catalog unavailable')
        print('Primary services:',len(body['data']['services']),flush=True)
        if env.get('GATEWAY_PRIMARY_CATALOG_URL')==url and alias in (expected['ExtraHosts'] or []):
            probe()
            print('Gateway catalog already connected.')
            return
        expected['env']=sorted([v for v in expected['env'] if not v.startswith('GATEWAY_PRIMARY_CATALOG_URL=')]+['GATEWAY_PRIMARY_CATALOG_URL='+url])
        expected['ExtraHosts']=sorted(set(expected['ExtraHosts'] or [])|{alias})
        attempt=secrets.token_hex(16)
        req=dict(attempt=attempt,sources={'auth-api':{'domain':'auth.api.epicnova.net'}},native_roles=True,owner_email_hash=True)
        signal.signal(signal.SIGHUP,signal.SIG_IGN)
        print('Switching gateway. A brief interruption is expected.',flush=True)
        r.run('docker','rename',old['Id'],name+'-previous-'+attempt)
        try:
            r.run('docker','stop',old['Id'])
            r.launch('gateway',image,'',req)
            actual=settings(inspect(name))
            actual['ExtraHosts']=sorted(actual['ExtraHosts'] or [])
            r.require(actual==expected,'Unexpected gateway differences: '+','.join(k for k in expected if actual[k]!=expected[k]))
            probe()
        except BaseException:
            print('Restoring previous gateway.',flush=True)
            for cid in r.run('docker','ps','-aq','--filter','label=celestia.bootstrap='+attempt).split():
                r.run('docker','rm','-f',cid)
            r.run('docker','rename',old['Id'],name)
            r.run('docker','start',old['Id'])
            raise
        print('Portal → gateway → Primary catalog verified.')


def script():
    import inspect
    import upgrade_portal
    receiver=Path(__file__).with_name('owner_receiver.py').read_text()
    code=Path(__file__).read_text()+'\n'+inspect.getsource(upgrade_portal.settings)
    code+="\nimport types\nr=types.ModuleType('receiver')\nexec("+repr(receiver)+",r.__dict__)\nremote(r,settings)\n"
    return b"set -eu\npython3 -IB - <<'PYTHON'\n"+code.encode()+b"\nPYTHON\n"
