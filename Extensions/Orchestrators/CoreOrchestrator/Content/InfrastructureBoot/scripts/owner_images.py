"""Plan's local release review. No registry passwords or mutable tags in owner.json."""
import json
import os
from pathlib import Path
import stat

import owner
import owner_build
from owner_language import tr


def missing(images):
    return [k for k in owner.CORE if not isinstance(images.get(k),str) or not owner.DIGEST.fullmatch(images[k])]


def manifest(path):
    def unique(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError
        return result

    if not path.is_absolute():
        raise ValueError
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW),'rb') as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ValueError
        data = f.read(32769)
    if len(data)>32768:
        raise ValueError
    doc = json.loads(data,object_pairs_hook=unique)
    if not isinstance(doc,dict) or set(doc)!={'images'} or not isinstance(doc['images'],dict):
        raise ValueError
    images = doc['images']
    if not images or set(images)-set(owner.CORE) or any(
            not isinstance(ref,str) or not owner.DIGEST.fullmatch(ref) for ref in images.values()):
        raise ValueError
    return images


def review(ui, workspace, save):
    message = None
    while True:
        original = owner.private(workspace,'owner.json')
        config = json.loads(original)
        images = config.get('images',{})
        if not isinstance(images,dict) or set(images)-set(owner.CORE):
            raise ValueError('Invalid role map')
        path = workspace/'approved-images.json'
        pending = missing(images)
        if not pending:
            return True
        pinned = config.get('server_build')
        ui.step(1, tr('Server setup','Server einrichten'))
        controls = []
        if len(pending)==len(owner.CORE):
            if pinned:
                owner_build.check(pinned)
                controls.append(('resume',tr('Continue server build','Server-Build fortsetzen')))
            else:
                controls.append(('build',tr('Build on Ubuntu','Auf Ubuntu bauen')))
        controls.extend([('vpn',tr('WireGuard only','Nur WireGuard')),
                         ('advanced',tr('Release images …','Release-Images …'))])
        summary = (tr('Saved Git revisions · completed images will be checked.',
                      'Gespeicherte Git-Stände · fertige Images werden geprüft.') if pinned else
                   tr('Build from Git, prepare VPN access or use a published release.',
                      'Aus Git bauen, VPN vorbereiten oder ein Release verwenden.'))
        action = ui.choose(message or summary,controls)
        message = None
        if action=='resume':
            return True
        if action=='advanced':
            action=ui.choose(tr('Missing roles','Fehlende Rollen')+'  ·  '+', '.join(pending),[
                ('import',tr('Import approved-images.json','approved-images.json importieren')),
                ('native',tr('Shared Celestia image','Gemeinsames Celestia-Image')),
                ('edit',tr('Assign one role','Einzelne Rolle zuweisen')),
                ('reload',tr('Back','Zurück'))])
        if action=='build':
            pinned=config.get('server_build') or dict(celestia=owner_build.revision(),providers=owner_build.PROVIDER_REV)
            owner_build.check(pinned)
            ui.confirm(tr('Build six images for ten roles on Ubuntu? The server downloads upstream bases and dependencies. Assigned APP_KEY credentials are resolved by KeyForge on the host. Other missing app and Redis secrets are generated locally.',
                          'Sechs Images für zehn Rollen auf Ubuntu bauen? Der Server lädt Basisimages und Abhängigkeiten. Zugewiesene APP_KEY-Werte kommen aus KeyForge auf dem Server. Andere fehlende App- und Redis-Schlüssel werden lokal erzeugt.')
                       +'\n\nCelestiaNova   '+pinned['celestia']+'\nNova-Authentication-Providers   '+pinned['providers'])
            config['server_build']=pinned
            config['images']=dict.fromkeys(owner.CORE,'')
            save(workspace,config,original)
            return True
        if action=='vpn':
            return False
        if action=='reload':
            continue
        if action=='import':
            try:
                refs=manifest(Path(ui.field(tr('Release file','Release-Datei'),str(path))).expanduser())
            except (OSError,ValueError,RecursionError,RuntimeError):
                message=tr('Invalid release. Use a JSON file with only an images map of role names to pinned references.',
                           'Ungültiges Release. Nur das JSON-Feld images mit Rollen und Digest-Referenzen angeben.')
                continue
        else:
            roles=[k for k in owner.NATIVE if k in pending] if action=='native' else [
                ui.choose(tr('Choose a missing role','Fehlende Rolle wählen'),[(k,k) for k in pending])]
            if not roles:
                continue
            ref=ui.field(tr('Approved image','Freigegebenes Image'),images.get('celestia','') if
                         action=='native' and 'celestia' not in pending else '',
                         ', '.join(roles)+'\nregistry.example.org/team/image@sha256:<64 hex>')
            if not owner.DIGEST.fullmatch(ref):
                message=tr('Use repository@sha256: with 64 lowercase hex digits. Tags are not pins.',
                           'Repository@sha256: mit 64 kleinen Hexzeichen angeben. Tags reichen nicht.')
                continue
            if action=='native' and any(images[k]!=ref for k in owner.NATIVE if k not in pending):
                message=tr('Existing native pins differ. Review owner.json before selecting one shared image.',
                           'Abweichende native Images. Vor dem gemeinsamen Image owner.json prüfen.')
                continue
            refs=dict.fromkeys(roles,ref)
        updates={k:v for k,v in refs.items() if k in pending}
        if not updates:
            message=tr('No missing roles in this release.','Keine fehlenden Rollen in diesem Release.')
            continue
        ui.confirm(tr('Approve these pinned images? Verify them against the release publisher.',
                      'Diese Images freigeben? Mit der Veröffentlichung abgleichen.')+
                   '\n\n'+'\n'.join(k+'   '+v for k,v in updates.items()))
        config.pop('server_build',None)
        images.update(updates)
        config['images']=images
        save(workspace,config,original)
        message=tr('Saved. Continue with the remaining services.','Gespeichert. Restliche Dienste ergänzen.')
