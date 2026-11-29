"""Exercise the Shipping ContentForge CLI against a temporary HTTPS registry."""

import hashlib
import http.server
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading


PACKAGE = '/packages/epic-nova-core-0.2.2.tgz'
REDIRECT = '/packages/epic-nova-core-0.2.3.tgz'
CONTENTS = b'contentforge pinned fixture\n' * 65000
DIGEST = hashlib.sha256(CONTENTS).hexdigest()


class Registry(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.lookups.append(self.path)
        assert self.headers.get('Accept-Encoding') == 'identity'
        if self.path == REDIRECT:
            self.send_response(302)
            self.send_header('Location', self.server.origin + '/should-never-be-read')
            self.end_headers()
            return
        if self.path != PACKAGE:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Type', 'application/octet-stream')
        self.send_header('Content-Length', str(len(CONTENTS)))
        self.end_headers()
        self.wfile.write(CONTENTS)


def main():
    source = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='contentforge-package-test-') as scratch:
        scratch = Path(scratch)
        certificate, key = scratch / 'certificate.pem', scratch / 'private.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1',
                        '-keyout', key, '-out', certificate], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        runtime = scratch / 'state'
        install = scratch / 'celestia'
        shutil.copytree(source, install)
        executable = install / 'bin' / 'CelestiaNova'
        with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Registry) as server:
            server.lookups = []
            server.origin = f'https://127.0.0.1:{server.server_port}'
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certificate, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                environment = {key: value for key, value in os.environ.items()
                               if not key.startswith(('CELESTIA_', 'KEYFORGE_'))}
                environment.update(CELESTIA_RUNTIME_ROOT=str(runtime), SSL_CERT_FILE=str(certificate),
                                   CELESTIA_PACKAGE_REGISTRY_URL=server.origin)

                def fetch(digest=DIGEST, version='0.2.2', additional=(), **env):
                    command = [executable, '--load-extension', 'contentforge', '--run-once',
                               '--package-fetch', '--package-name', 'epic-nova-core', '--package-version', version,
                               '--package-sha256', digest, *additional]
                    proc = subprocess.run(command, cwd=install, env={**environment, **env}, stdin=subprocess.DEVNULL,
                                          capture_output=True, text=True, timeout=20)
                    replies = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith('{"')]
                    result = next((message for message in replies if 'verified' in message), None)
                    assert result is not None, proc.stdout + proc.stderr
                    assert (proc.returncode == 0) == result['verified'], proc.stdout + proc.stderr
                    return result

                first = fetch()
                assert first['verified'] and first['size' if 'size' in first else 'bytes'] == len(CONTENTS)
                published = runtime / 'packages' / (DIGEST + '.tgz')
                assert Path(first['path']) == published and published.read_bytes() == CONTENTS
                assert fetch(additional=('--package-registry-url', server.origin + '/packages'))['verified']
                assert not fetch('a' * 64)['verified']
                assert not (runtime / 'packages' / ('a' * 64 + '.tgz')).exists()
                assert not fetch(version='0.2.3')['verified']
                assert server.lookups == [PACKAGE, PACKAGE, PACKAGE, REDIRECT]
                assert not fetch(SSL_CERT_FILE=str(scratch / 'untrusted.pem'))['verified']
                assert not fetch(additional=('--package-registry-url', 'http://127.0.0.1:8080'))['verified']
                assert server.lookups == [PACKAGE, PACKAGE, PACKAGE, REDIRECT]
                assert list((runtime / 'packages').iterdir()) == [published]
            finally:
                server.shutdown()
                worker.join()


if __name__ == '__main__':
    main()
