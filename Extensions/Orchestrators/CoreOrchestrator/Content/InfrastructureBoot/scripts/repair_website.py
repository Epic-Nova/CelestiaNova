"""Run via repair_portal.py --website with the receiver's ERRORS template."""
import fcntl
import ipaddress
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

root=Path('/etc/celestia-owner')
path=root/'nginx.conf'
host='epicnova.net'
route='location / { proxy_pass http://172.30.240.11:8080; }'


def updated(text, errors):
    match=re.search(r'\nserver \{\nlisten ([0-9.]+):443 ssl;\nserver_name epicnova\.net;\n',text)
    if not match or text.count(route)!=1 or route not in text[match.end():].split('\nserver {')[0]:
        raise ValueError('Expected the original epicnova.net NovaVerse proxy. Check the installed Plan domain and port.')
    ip=str(ipaddress.IPv4Address(match[1]))
    if errors+'\n'+route in text:
        return text,ip
    if '@nova_unavailable' in text:
        raise ValueError('Custom error handler requires review')
    return text.replace(route,errors+'\n'+route),ip


def install(text):
    with tempfile.NamedTemporaryFile(dir=root,delete=False) as out:
        out.write(text.encode())
    try:
        subprocess.run(['nginx','-t','-q','-c',out.name],check=True)
        os.replace(out.name,path)
        subprocess.run(['systemctl','kill','--kill-who=main','--signal=HUP','celestia-portal.service'],check=True)
    finally:
        Path(out.name).unlink(missing_ok=True)


def probe(label,url,*args):
    result=subprocess.run(['curl','-q','--noproxy','*','-sS','--max-time','15','-o','/dev/null',
                           '-w','HTTP %{http_code} · %{size_download} bytes',*args,url],capture_output=True,text=True)
    print(label,result.stdout,'curl exit',result.returncode,flush=True)


if __name__=='__main__':
    with (root/'.deployment.lock').open('a') as lock,(root/'gateway-repair.lock').open('a') as proxy:
        for f in (lock,proxy):
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        old=path.read_text()
        new,ip=updated(old,ERRORS)
        if old!=new:
            try:
                install(new)
            except Exception:
                if path.read_text()==new:
                    install(old)
                raise
            time.sleep(1)
        subprocess.run(['docker','inspect','--format','NovaVerse {{.State.Status}}','cn-owner-novaverse'])
        probe('NovaVerse','http://172.30.240.11:8080/','-H','Host: '+host,'-H','X-Forwarded-Proto: https')
        for label,extra in [('Public trust',[]),('KeyForge trust',['--cacert',str(root/'trust/keyforge.crt')])]:
            probe(label,'https://'+host+'/','--resolve',host+':443:'+ip,*extra)
