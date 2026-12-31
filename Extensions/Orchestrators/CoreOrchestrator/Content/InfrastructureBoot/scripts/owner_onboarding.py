"""Private first-install flow. Registration codes never enter plan or installer output."""
import json
from pathlib import Path
import re
import shlex
import subprocess

from owner_language import tr


def dns_steps(sources, address):
    auth = sources['auth-api']['domain']
    portal = sources['network-portal']['domain']
    public = [src['domain'] for name, src in sources.items() if name not in ('auth-api', 'network-portal')]
    return [
        tr('Keep your current DNS provider. In Cloudflare use DNS only (gray cloud). Add or update this record for Nova Login.',
           'Bei Cloudflare „Nur DNS“ wählen. Beim bisherigen DNS-Anbieter diesen Eintrag für Nova Login anlegen oder ändern.'),
        f'{auth}   A   {address}   TTL 300',
        tr('Private dashboard · use VPN DNS or /etc/hosts on your Mac only.',
           'Privates Dashboard · nur VPN-DNS oder /etc/hosts auf dem Mac verwenden.'),
        f'10.77.240.1   {portal}',
        tr('Wait until the new sites pass HTTPS checks before pointing traffic at this IP.',
           'Erst nach erfolgreichem HTTPS-Test die Websites auf diese IP umstellen.'),
        *[f'{name}   A   {address}' for name in public],
        tr('Leave existing NS, DS and MX unchanged. Continue DNS onboarding in the dashboard after login.',
           'NS, DS und MX unverändert lassen. DNS nach der Anmeldung im Dashboard weiter einrichten.'),
    ]


PREVIOUS = {'auth-api': 'fd61a081b018145959e2846ea034351b97ea23fe',
            'network-portal': 'b9afa34a659d7a5d8cd1080a0fc5ad2674799733'}


def update_pins(apps):
    template = Path(__file__).resolve().parents[1]/'examples/ubuntu22-owner.infraboot'
    updates = []
    for node in json.loads(template.read_bytes())['nodes']:
        name = node['id']
        if name not in PREVIOUS:
            continue
        src, new = apps[name], node['source']
        if src['ref'] == PREVIOUS[name] and all(src[k] == new[k] for k in ('repository', 'context', 'dockerfile')):
            updates.append(f"{name}   {src['ref'][:10]} → {new['ref'][:10]}")
            src['ref'] = new['ref']
    return updates


def email_draft(ui, workspace, path, original, plan):
    """Only update a private owner draft with explicit consent."""
    import owner_menu
    if path != workspace/'owner.infraboot':
        return original, plan
    draft = owner_menu.Plan(workspace, path)
    if draft.original != original:
        raise owner_menu.Invalid('Plan changed. Reopen the private draft.')
    current = plan.get('owner_email', '')
    prompt = tr('Reserve the first network administrator. Only the email is saved in this private plan. '
                'After installation the account needs the 10-digit code. Leave blank to reserve later on the current release.',
                'Ersten Netzwerkadministrator reservieren. Nur die E-Mail wird im privaten Plan gespeichert. '
                'Nach der Installation ist der zehnstellige Code nötig. Bei aktueller Version zum späteren Reservieren leer lassen.')
    while True:
        email = ui.field(tr('Administrator email', 'Administrator-E-Mail'), current, prompt).strip().lower()
        if email == current and not email:
            return original, plan
        if email:
            draft.data['owner_email'] = email
        else:
            draft.data.pop('owner_email', None)
        try:
            draft.check()
        except owner_menu.Invalid as exc:
            if 'administrator email' not in str(exc):
                raise
            prompt = tr('Check the email address. Use name@example.org.', 'E-Mail prüfen. Beispiel name@example.org.')
            continue
        updates = update_pins(draft.apps) if email else []
        if not updates and email == current:
            return original, plan
        changes = ('\n' + tr('Upgrade the following pins for activation?', 'Diese Versionen für die Aktivierung aktualisieren?')
                   + '\n' + '\n'.join(updates)) if updates else ''
        ui.confirm(tr('Save the first administrator in this plan?', 'Ersten Administrator im Plan speichern?') +
                   '\n' + (email or tr('Reserve later', 'Später reservieren')) + changes)
        draft.check(save=True)
        return draft.original, draft.data


# Fixed command over pinned owner SSH only. Validate against the completed installation,
# even when a local draft has been edited since the first deployment.
ISSUE = """import hashlib,json,pathlib,subprocess,sys,uuid
root=pathlib.Path('/etc/celestia-owner')
marker=json.loads((root/'installed.json').read_bytes())
account=str(uuid.UUID(marker['initial_account']))
email=sys.stdin.buffer.readline(256).rstrip(b'\\n')
# A deferred first reservation is bound by the Auth singleton on its first successful issue.
if not email or marker['owner_email_hash'] not in (None,hashlib.sha256(email).hexdigest()):
    sys.exit(2)
result=subprocess.run(['docker','exec','-i','--user','www-data','--workdir','/srv/auth','cn-owner-auth-api',
                       'php','artisan','infra:reserve-owner','--network=infra.auth-api','--account='+account,
                       '--no-interaction','--no-ansi'],input=email+b'\\n',capture_output=True,timeout=60)
if result.returncode:
    sys.exit(3)
sys.stdout.buffer.write(result.stdout)
"""
RESERVE = 'sudo -n /usr/bin/python3 -I -c ' + shlex.quote(ISSUE)


def registration(ui, bootstrap, handle, host_key, plan, *, installed=False):
    email = plan.get('owner_email')
    if not email:
        return
    if installed:
        action = ui.choose(tr('If already registered, continue to the dashboard. Reissuing invalidates the previous code.',
                              'Bereits registriert? Weiter zum Dashboard. Ein neuer Code ersetzt den bisherigen.'), [
            ('skip', tr('Continue without a code', 'Ohne Code fortfahren')),
            ('issue', tr('Issue a replacement code', 'Ersatzcode ausstellen'))])
        if action != 'issue':
            return
    portal = next(n['source']['domain'] for n in plan['nodes'] if n['id'] == 'network-portal')
    failure = tr('Server installed. Code unavailable. Check the original email, Auth release and reservation status. Do not reinstall.',
                 'Server installiert. Code nicht verfügbar. Ursprüngliche E-Mail, Auth-Version und Reservierung prüfen. Nicht neu installieren.')
    try:
        with bootstrap.owner_connection(handle, host_key) as ssh:
            reply = bootstrap.capture([*ssh, RESERVE], data=(email.lower()+'\n').encode(), timeout=100, failure=failure)
    except (OSError, subprocess.SubprocessError, bootstrap.Invalid):
        raise bootstrap.Invalid(failure) from None
    if not re.fullmatch(rb'[0-9]{10}\n?', reply):
        raise bootstrap.Invalid(failure)
    instruction = tr('Connect WireGuard. Enter this email in Nova Login and choose a password. Keep the code private. Valid for 30 minutes.',
                     'WireGuard verbinden. E-Mail in Nova Login eingeben und Passwort festlegen. Code geheim halten. 30 Minuten gültig.')
    ui.show(reply.decode().strip()+'\n'+email+'\nhttps://'+portal+'/network/control/?setup=dns\n\n'+instruction,
            [dict(id='done', label=tr('Close and hide code', 'Schließen und Code ausblenden'))],
            title=tr('Network administrator · One-time code','Netzwerkadministrator · Einmalcode'), percent=100)
