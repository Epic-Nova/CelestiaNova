"""Interactive Terminal launcher for macOS. Password prompts belong to OpenSSH."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import owner

HERE=Path(__file__).resolve().parent
BOOT=HERE/'mac-bootstrap/bootstrap.py'


def run(script,*args):
    subprocess.run([sys.executable,'-B',script,*args],check=True)


def save_identity(workspace, path):
    config=json.loads(owner.private(workspace,'owner.json'))
    config['identity']=str(path)
    with tempfile.NamedTemporaryFile(mode='w',dir=workspace,delete=False) as out:
        json.dump(config,out,indent=2)
    os.replace(out.name,workspace/'owner.json')


def main(workspace):
    os.umask(0o077)
    owner.init(workspace)
    plan=workspace/'owner.infraboot'
    profile=workspace/'owner.conf'
    while True:
        print(f"""
  ✦  Celestia Nova    /    Ubuntu 22.04 LTS
  {workspace}

  1   Sites und Git bearbeiten       5   WireGuard einrichten
  2   Git-Abruf prüfen               6   SSH über VPN absichern
  3   Konfiguration prüfen           7   Server installieren
  4   YubiKey einlesen               8   SSH als Eigentümer
  0   Beenden
""")
        try:
            op=input("  Auswahl › ").strip()
            if op in ('0','q'):
                return
            if op=='1':
                run(HERE/'owner_menu.py',workspace,plan)
            elif op=='2':
                run(HERE/'owner.py','fetch',workspace)
            elif op=='3':
                run(HERE/'owner.py','check',workspace)
            elif op=='4':
                handles=workspace/'keys'
                if not handles.exists() and input('SSH-Identitäten vom YubiKey einlesen? [j/N] ').strip().lower()=='j':
                    run(BOOT,'identity','--directory',handles)
                if handles.is_dir():
                    print('Verfügbare Dateien:', *sorted(str(p) for p in handles.iterdir() if not p.name.endswith('.pub')),sep='\n')
                path=Path(input('Pfad zum gewählten FIDO-Schlüsselhandle › ').strip()).expanduser()
                owner.bootstrap.check_identity(path)
                save_identity(workspace,path.absolute())
            elif op in ('5','6','8'):
                config=json.loads(owner.private(workspace,'owner.json'))
                pin=Path(config['host_key']).expanduser()
                print('Öffentlicher Server-Schlüssel aus der Provider-Konsole:',workspace/pin)
                opts=['--identity',config['identity'],'--host-key',workspace/pin]
                if op=='5':
                    host=input('Direkt am Server gebundene öffentliche IPv4 › ').strip()
                    user=input('Erster SSH-Benutzer [root] › ').strip() or 'root'
                    print('Nur auf einem frischen Host starten. Provider-Konsole offen halten.')
                    if input('Firewall und VPN vorbereiten? [j/N] ').lower()=='j':
                        run(BOOT,'prepare',*opts,'--host',host,'--bootstrap-user',user,'--output',profile)
                        print('In WireGuard importieren und Verbindung einschalten:',profile)
                elif op=='6':
                    print('WireGuard aktivieren, YubiKey bereithalten und Provider-Konsole offen halten.')
                    if input('Öffentliches SSH, Passwort und Root-Login nach VPN-Test deaktivieren? [j/N] ').lower()=='j':
                        run(BOOT,'commit',*opts)
                else:
                    run(BOOT,'ssh',*opts)
            elif op=='7':
                run(HERE/'owner.py','check',workspace)
                if input('Erstinstallation starten? Eingabe INSTALL › ').strip()=='INSTALL':
                    subprocess.run(['node',HERE/'control.mjs',workspace,'apply',plan,'owner'],check=True)
        except (ValueError,OSError,KeyError,owner.bootstrap.Invalid,subprocess.CalledProcessError):
            print('Schritt abgebrochen. Prüfe die letzte Meldung und MAC-SETUP.md.')
        except (KeyboardInterrupt,EOFError):
            break


if __name__=='__main__':
    main(Path(sys.argv[1]).expanduser().resolve())
