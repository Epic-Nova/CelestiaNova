"""Optional PHP/Symfony integration against a loopback-only fake SMTP server."""
from email import policy
from email.parser import BytesParser
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
from threading import Thread
import unittest

from enable_novaverse_mail import PROBE, QUEUE, mailbox


# Exercise the real Laravel notification and outbox against a local test
# database. A second drain must not result in another SMTP submission.
DELIVER=r"""
    config(['database.default'=>'sqlite','database.connections.sqlite.database'=>':memory:',
            'database.connections.sqlite.url'=>null,'mail.mailers.smtp.host'=>'127.0.0.1',
            'mail.mailers.smtp.port'=>PORT_NUMBER,'mail.mailers.smtp.password_file'=>null,
            'epicnova.team.subjects'=>['agent-test'],'app.url'=>'https://example.test']);
    $db = Illuminate\Support\Facades\DB::connection();
    if ($db->getDatabaseName() !== ':memory:') exit(10);
    $db->statement('CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT, email_verified_at TEXT, nova_authenticatable_id TEXT)');
    $db->statement('CREATE TABLE contact_messages (id INTEGER PRIMARY KEY, revision INTEGER, assigned_to INTEGER, message TEXT)');
    $db->statement('CREATE TABLE inbox_deliveries (id INTEGER PRIMARY KEY, event_key TEXT UNIQUE, event TEXT, contact_message_id INTEGER, contact_reply_id INTEGER, recipient_id INTEGER, send_copy INTEGER, available_at TEXT, sent_at TEXT, created_at TEXT, updated_at TEXT, attempts INTEGER DEFAULT 0)');
    $db->table('users')->insert(['id'=>1,'email'=>'recipient@example.test','email_verified_at'=>now(),'nova_authenticatable_id'=>'agent-test']);
    $db->table('contact_messages')->insert(['id'=>24,'revision'=>7,'assigned_to'=>1,'message'=>'private-text']);
    $service = $app->make(App\Services\Inbox\InboxMail::class);
    $service->notify(App\Models\ContactMessage::findOrFail(24),'status');
    if ($service->drain() !== 1 || $service->drain() !== 0) exit(11);
"""


@unittest.skipUnless(os.environ.get('NOVAVERSE_TEST_ROOT'), 'Set NOVAVERSE_TEST_ROOT to a NovaVerse checkout with Composer dependencies')
class Submission(unittest.TestCase):
    def test_smtps_inbox_transport(self):
        with tempfile.TemporaryDirectory() as work:
            key=Path(work)/'key.pem'
            cert=Path(work)/'cert.pem'
            subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
                            '-subj','/CN=localhost','-addext','subjectAltName=IP:127.0.0.1',
                            '-out',str(cert),'-keyout',str(key)],capture_output=True,check=True)
            ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(cert,key)
            for trusted,authenticated,deliver in ((True,True,False),(True,False,False),(False,False,False),(True,True,True)):
                with self.subTest(trusted=trusted,authenticated=authenticated,deliver=deliver),socket.socket() as sock:
                    sock.bind(('127.0.0.1',0))
                    sock.listen()
                    sock.settimeout(8)
                    commands=[]
                    messages=[]
                    def greet():
                        try:
                            with sock.accept()[0] as raw,ctx.wrap_socket(raw,server_side=True) as tls:
                                tls.settimeout(5)
                                tls.sendall(b'220 localhost fixture\r\n')
                                stream=tls.makefile('rb')
                                for line in stream:
                                    name=line.decode().split()[0].upper()
                                    commands.append(name)
                                    if name=='EHLO':
                                        tls.sendall(b'250-localhost\r\n250 AUTH PLAIN\r\n')
                                    elif name=='AUTH':
                                        tls.sendall(b'235 OK\r\n' if authenticated else b'535 Denied\r\n')
                                    elif deliver and name in ('MAIL','RCPT'):
                                        tls.sendall(b'250 OK\r\n')
                                    elif deliver and name=='DATA':
                                        tls.sendall(b'354 Send\r\n')
                                        body=bytearray()
                                        for part in stream:
                                            if part==b'.\r\n':
                                                break
                                            body.extend(part)
                                        messages.append(BytesParser(policy=policy.default).parsebytes(bytes(body)))
                                        tls.sendall(b'250 Queued\r\n')
                                    elif name=='QUIT':
                                        tls.sendall(b'221 Bye\r\n')
                                        return
                                    elif name=='RSET':
                                        tls.sendall(b'250 OK\r\n')
                                    else:
                                        return
                        except (OSError, ssl.SSLError):
                            return
                    t=Thread(target=greet,daemon=True)
                    t.start()
                    # Keep application configuration checks unchanged. Redirect only the
                    # network socket and the private DNS resolution to the local fixture.
                    probe=PROBE.replace("gethostbyname($m['host'])", "'172.30.240.14'").replace(
                        "new class($m['host'],465,true)",f"new class('127.0.0.1',{sock.getsockname()[1]},true)")
                    if deliver:
                        probe=(probe.split('    $smtp = new class')[0]+DELIVER+
                               QUEUE[QUEUE.index('    $queue ='):]).replace('PORT_NUMBER',str(sock.getsockname()[1]))
                    env=dict(os.environ,APP_ENV='testing',APP_KEY='a'*32,CACHE_STORE='array',
                             DB_CONNECTION='sqlite',DB_DATABASE=':memory:',MAIL_MAILER='smtp',MAIL_SCHEME='smtps')
                    proc=subprocess.run([os.environ.get('PHP_BIN','php'),'-d','openssl.cafile='+str(cert if trusted else key),
                                         '-r',probe],cwd=os.environ['NOVAVERSE_TEST_ROOT'],env=env,
                                        input=json.dumps(dict(mail=mailbox('inbox@epicnova.net'),password='fixture')),
                                        capture_output=True,text=True,timeout=15)
                    t.join(9)
                    self.assertEqual(proc.returncode==0,trusted and authenticated,(proc.returncode,commands))
                    self.assertEqual('AUTH' in commands,trusted)
                    if deliver:
                        self.assertEqual(len(messages),1)
                        self.assertEqual(json.loads(proc.stdout),[0,0,0])
                        msg=messages[0]
                        self.assertEqual(msg['To'],'recipient@example.test')
                        self.assertEqual(msg['Message-ID'],'<inbox-update-1@example.test>')
                        self.assertEqual(msg['Auto-Submitted'],'auto-generated')
                        text=msg.get_body(preferencelist=('html',)).get_content()
                        self.assertIn('The ticket status changed.',text)
                        self.assertIn('https://example.test/inbox?ticket=24',text)
                        self.assertNotIn('private-text',text)
                    else:
                        self.assertTrue(set(commands)<={'EHLO','AUTH','RSET','QUIT'})
                    self.assertNotIn('fixture',proc.stdout+proc.stderr)
