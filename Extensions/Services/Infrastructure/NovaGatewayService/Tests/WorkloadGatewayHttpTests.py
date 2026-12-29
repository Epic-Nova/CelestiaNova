import concurrent.futures
from contextlib import closing, contextmanager, ExitStack
import http.client
import http.server
import json
import os
import re
import signal
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

secret = 'q' * 43
shard = 'infra.auth-api'
instance_host = 'auth-api.sakuras-playtime.local-host.satorus-laboratory.epicnova.net'
cdn_instance_host = 'novacdnservice.sakuras-playtime.local-host.satorus-laboratory.epicnova.net'
password_provider = 'com.epicnova.authentication_provider.password'
totp_provider = 'com.epicnova.authentication_provider.totp'
legacy_provider_version = '1.2.0'
document_provider_version = '1.3.0'
enrollment_provider_version = '1.4.0'
provider_sha = 'a' * 64
parent_token = 'p' * 43
placement_token = 'e' * 43
provider_token = 'h' * 43
fake_recovery_token = 'k' * 43
fake_recovery_digest = 'd' * 64
password_document = '{"version":1,"password_hash":"fixture"}'
totp_document = '{"version":1,"last_timestep":42}'
pending_totp = '{"version":1,"sealed":"fixture"}'
totp_qr = {'size': 69, 'modules': ('01' * 2381)[:4761]}


class Auth(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == '/routing/eligibility':
            assert self.headers.get('Authorization') is None and self.headers.get('X-Infra-Authority') is None
            hold = getattr(self.server, 'eligibility_hold', None)
            if hold:
                hold[0].set()
                hold[1].wait(timeout=3)
            status, document = self.server.eligibility
            self.send_json(status, document)
            return
        if self.path == '/v1/cdn/status':
            self.server.cdn_status_reads.append(self.path)
            assert self.headers.get('Authorization') is None and self.headers.get('X-Infra-Authority') is None
            self.send_json(200, {'schema_version': 1, 'status': 'ready', 'internal_hint': 'fixture-only'})
            return
        if self.handle_dispatched_auth():
            return
        if self.path.startswith('/api/v1/discovery/endpoints/resolve?'):
            assert self.headers.get('X-Infra-Authority') == secret
            self.resolve_contract(self.server.discovery_endpoints, self.server.authorized_endpoints)
            return
        bearer = self.headers.get('Authorization')
        assert 'X-Infra-Authority' not in self.headers
        if self.path == '/catalog':
            status, document = 200, self.server.catalog
        else:
            request = urllib.parse.urlsplit(self.path)
            assert request.path == '/api/v1/discovery/endpoints'
            query = urllib.parse.parse_qs(request.query, strict_parsing=True)
            assert set(query) == {'page', 'per_page'} and query['per_page'] == ['16']
            page = int(query['page'][0])
            assert page in range(1, 17) if bearer else page in (1, 2)
            self.server.discovery_pages.append(page)
            if bearer:
                self.server.authorized_pages.append(page)
                if bearer not in ('Bearer jwt.writer.sig', 'Bearer jwt.reader.sig') or self.server.revoked.is_set():
                    self.send_json(401, {'message': 'unauthenticated'})
                    return
            operations = self.server.authorized_endpoints if bearer else self.server.discovery_endpoints
            offset = (page - 1) * 16
            total = len(operations) if self.server.discovery_total is None else self.server.discovery_total
            status, document = self.server.discovery_status, {
                'schema_version': 1, 'data': operations[offset:offset + 16],
                'pagination': {'page': page, 'per_page': 16, 'total': total},
            }
        if self.path.startswith('/api/v1/discovery/endpoints?') and self.server.route_binding:
            document['route_binding'] = 1
        self.send_json(status, document)

    def resolve_contract(self, public, authorized):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query, strict_parsing=True)
        assert set(query) == {'method', 'path'}
        method, internal = query['method'][0], query['path'][0]
        bearer = self.headers.get('Authorization')
        if hasattr(self.server, 'resolved_routes'):
            self.server.resolved_routes.append((method, internal))
        path = internal.replace('/api/v1/', '/api/auth/v1/', 1)
        contracts = {entry['operation']: entry for entry in [*authorized, *public]}
        candidates = [
            contract for contract in contracts.values()
            if re.fullmatch(re.sub(r'\\\{[^}]+\\\}', '[^/]+', re.escape(contract['path'])), path)
        ]
        candidates.sort(key=lambda entry: entry['path'].count('{'))
        match = next((entry for entry in candidates if entry['method'] == method), None)
        if match is None:
            self.send_json(405 if candidates else 404, {'error': 'unknown_route'})
            return
        forward = match['authentication'] == 'required' or match not in public
        if forward and (not bearer or getattr(self.server, 'revoked', threading.Event()).is_set()):
            self.send_json(401, {'error': 'unauthenticated'})
            return
        self.send_json(200, {'route_binding': int(getattr(self.server, 'route_binding', True)), 'forward_bearer': forward, 'data': match})

    def send_json(self, status, document, binding=None):
        payload = json.dumps(document).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        if binding:
            self.send_header('X-Epic-Nova-Auth-Operation', binding)
            self.send_header('Set-Cookie', 'upstream-private=1')
        self.end_headers()
        self.wfile.write(payload)

    def handle_dispatched_auth(self):
        url = urllib.parse.urlsplit(self.path)
        if not url.path.startswith(('/api/v1/shards/', '/api/v1/server-login/profile/')):
            return False
        auth = self.headers.get('Authorization')
        operation = self.headers.get('X-Epic-Nova-Auth-Operation')
        assert self.headers.get('X-Infra-Authority') is None
        assert self.headers.get('Cookie') is None
        assert self.headers.get('X-HTTP-Method-Override') is None
        self.server.dispatches.append((self.command, self.path, operation))
        if url.path == '/api/v1/shards/status':
            self.send_json(404, {'private': 'unpublished static Auth route'})
        elif url.path == '/api/v1/shards/list':
            assert self.command == 'GET' and operation == 'shards.list' and auth is None
            self.send_json(200, {'query': url.query}, operation)
        elif url.path == '/api/v1/shards/unbound':
            self.send_json(200, {'operation': 'unexpected-response-without-binding'})
        elif url.path == '/api/v1/shards/redirect':
            self.send_response(302)
            self.send_header('X-Epic-Nova-Auth-Operation', operation)
            self.send_header('Location', '/api/v1/shards/list')
            self.send_header('Content-Length', '0')
            self.end_headers()
        elif url.path.startswith('/api/v1/server-login/profile/'):
            assert self.command == 'GET' and operation == 'server-login.profile'
            self.send_json(200 if auth == 'Bearer jwt.workload.sig' else 403, {'profile': True}, operation)
        elif self.command == 'PATCH':
            assert operation == 'shards.update'
            data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            if auth == 'Bearer jwt.writer.sig':
                self.send_json(200, data, operation)
            else:
                self.send_json(403, {'error': 'role_required'}, operation)
        else:
            assert self.command == 'GET' and operation == 'shards.show'
            self.send_json(200, {'shard': url.path.rsplit('/', 1)[-1]}, operation)
        return True

    def do_PATCH(self):
        assert self.handle_dispatched_auth()

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path == '/api/v1/native-login/device-token':
            operation = 'native-login.device-token'
            assert self.headers['X-Epic-Nova-Auth-Operation'] == operation
            assert self.headers.get('X-Infra-Authority') is None
            assert request['wait_seconds'] in (20, 21)
            time.sleep(3)
            try:
                self.send_json(400, {'error': 'authorization_pending'}, operation)
            except OSError:
                assert request['wait_seconds'] == 21
            return
        if self.path == '/providers/v1/ensure':
            provider = request['provider_id']
            assert provider in (password_provider, totp_provider) and len(request) == 1
            assert self.headers['Authorization'] == f'Bearer {placement_token}'
            self.send_json(200, {'state': 'ready', 'provider_id': provider, 'host_id': 'fixture-provider-host',
                                 'version': self.server.provider_version, 'sha256': provider_sha})
            return
        if self.path == '/providers-host/v1/verify':
            assert self.headers['Authorization'] == f'Bearer {provider_token}'
            assert request['parent_invoker'] == 'auth-api' and request['provider_id'] in (password_provider, totp_provider)
            assert request['version'] == self.server.provider_version and request['sha256'] == provider_sha
            self.server.provider_verifications.append(request)
            fields = request['fields']
            if 'contract_version' not in fields:
                reply = {'verified': True, 'timestep': None}
            else:
                assert fields['contract_version'] == 'credential.v1'
                assert request['version'] == document_provider_version
                matches = bool(fields['credential_document'])
                reply = {'verified': matches, 'replacement_document':
                         totp_document if matches and request['provider_id'] == totp_provider else None}
            self.send_json(200, self.server.provider_reply_override or reply)
            return
        if self.path == '/providers-host/v1/action':
            assert self.headers['Authorization'] == f'Bearer {provider_token}'
            assert request['parent_invoker'] == 'auth-api'
            assert request['version'] == self.server.provider_version and request['sha256'] == provider_sha
            self.server.provider_actions.append(request)
            if request['action'] in ('totp.enrollment.begin', 'totp.enrollment.confirm'):
                assert request['provider_id'] == totp_provider and request['version'] == enrollment_provider_version
                if request['action'] == 'totp.enrollment.begin':
                    reply = {'pending_document': pending_totp, 'expires_in': 900, 'qr': totp_qr}
                else:
                    assert request['fields']['pending_document'] == pending_totp
                    matches = request['fields']['code'] == '012345'
                    reply = {'verified': matches, 'replacement_document': totp_document if matches else None}
                self.send_json(200, self.server.provider_reply_override or reply)
                return
            assert request['provider_id'] == password_provider
            if request['action'] == 'recovery.issue':
                assert request['fields'] == {}
                reply = {'token': fake_recovery_token, 'token_digest': fake_recovery_digest, 'expires_in': 900}
            elif request['action'] == 'recovery.digest':
                assert request['fields'] == {'token': fake_recovery_token}
                reply = {'token_digest': fake_recovery_digest}
            elif request['action'] == 'credential.prepare':
                assert request['fields'] == {'password': 'temporary test fixture'}
                reply = {'valid': True, 'replacement_document': password_document}
            elif request['action'] == 'recovery.prepare_document':
                assert request['fields']['expected_digest'] == fake_recovery_digest
                reply = {'valid': True, 'replacement_document': password_document}
            else:
                assert request['action'] == 'recovery.prepare'
                assert request['fields']['expected_digest'] == fake_recovery_digest
                reply = {'valid': True, 'password_hash': '$2y$12$' + 'A' * 53}
            self.send_json(200, {'unexpected': True} if self.server.provider_bad_reply else reply)
            return
        assert self.headers['X-Infra-Authority'] == secret
        if self.path == '/api/v1/internal/deployment/verify':
            self.server.deployment_checks.append(request)
            assert request['instance_id'] in ('local-auth-1', 'local-cdn-1')
            assert request == {'instance_id': request['instance_id'], 'environment': 'development', 'deployment': 'testing'}
            allowed = self.headers['Authorization'] == 'Bearer jwt.writer.sig' and not self.server.revoked.is_set()
            self.send_json(200 if allowed else 403, {'allowed': allowed})
            return
        assert self.path == '/api/v1/internal/workload/verify'
        assert set(request) == {'shard_id', 'capability'}
        token = self.headers['Authorization']
        capability = request['capability']
        with self.server.requests_lock:
            self.server.requests.append(self.client_address[1])
        allowed = not self.server.revoked.is_set() and request['shard_id'] == shard and (
            token == 'Bearer jwt.writer.sig' or (capability == 'gateway.config.read' and token == 'Bearer jwt.reader.sig')
        )
        if token == 'Bearer jwt.incomplete.sig':
            body = json.dumps({'allowed': True}).encode()
        else:
            body = json.dumps({'allowed': allowed, 'token_allowed': allowed, 'profile_allowed': allowed}).encode()
        if token == 'Bearer jwt.oversized.sig':
            body = json.dumps({'padded': 'x' * 2500}).encode()
        self.send_response(200 if allowed or token in ['Bearer jwt.incomplete.sig', 'Bearer jwt.oversized.sig'] else 403)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def exchange(port, path, body=None, token='writer', method=None, host=None):
    headers = {'Content-Type': 'application/json'}
    if host:
        headers['Host'] = host
    if token:
        headers['Authorization'] = f'Bearer jwt.{token}.sig'
    if body is not None and not isinstance(body, bytes):
        body = json.dumps(body).encode()
    url_path = path if path.startswith('/') else f'/gateway/v1/{path}'
    request = urllib.request.Request(f'http://127.0.0.1:{port}{url_path}', body, headers, method=method)
    try:
        response = urllib.request.urlopen(request, timeout=6)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        data = response.read()
        return response.status, json.loads(data) if data else None


def envelope(operation, input_, shard_id=shard):
    return {'version': 1, 'schema_version': 1, 'operation': operation, 'shard_id': shard_id, 'input': input_}


def test_instance_routing(port, auth):
    path = '/api/auth/v1/shards/list'
    assert exchange(port, path, token='', host=instance_host)[0] == 401
    assert exchange(port, path, host=instance_host.replace('local-host', 'unknown-auth'))[0] == 404
    assert exchange(port, path, host=instance_host.replace('sakuras-playtime', 'akiras-harbor'))[0] == 404
    assert exchange(port, path, host=instance_host.replace('satorus-laboratory', 'hikarukuns-path'))[0] == 404
    assert exchange(port, '/gateway/v1/status', token='', host=instance_host + '.')[0] == 404
    assert exchange(port, path, host=instance_host + ':18081')[0] == 404
    assert exchange(port, path, host=instance_host + '.:18080')[0] == 404
    assert auth.deployment_checks == []
    assert exchange(port, path, token='reader', host=instance_host)[0] == 403
    assert exchange(port, path, host=instance_host.upper() + ':443') == (200, {'query': ''})
    assert exchange(port, path, token='', host=instance_host + ':18080')[0] == 401
    assert exchange(port, path, host=instance_host + ':18080') == (200, {'query': ''})
    assert exchange(port, '/api/auth/v1/discovery/endpoints?page=1&per_page=16', host=instance_host)[0] == 200
    body = {'display_name': 'exact instance'}
    assert exchange(port, '/api/auth/v1/shards/test', body, method='PATCH', host=instance_host) == (200, body)
    assert exchange(port, '/api/auth/v1/internal/deployment/verify', method='POST', host=instance_host)[0] == 404
    assert exchange(port, '/gateway/v1/status', host=instance_host)[0] == 404
    assert exchange(port, '/gateway/v1/status', token='', host=instance_host)[0] == 401
    auth.revoked.set()
    try:
        assert exchange(port, path, host=instance_host)[0] == 403
    finally:
        auth.revoked.clear()

    catalog = exchange(port, '/', token='')[1]
    instance, invalid, cdn = catalog['data']['instances']
    assert instance['public_origin'] == 'https://' + instance_host
    assert cdn['id'] == 'local-cdn-1' and cdn['public_origin'] == 'https://' + cdn_instance_host
    assert 'public_origin' not in invalid and 'upstream' not in json.dumps(catalog)


def test_cdn_instance_status(port, auth):
    assert exchange(port, '/', token='', host=cdn_instance_host)[0] == 401
    assert exchange(port, '/', token='reader', host=cdn_instance_host)[0] == 403
    assert exchange(port, '/', host=cdn_instance_host.replace('local-host', 'unknown-cdn'))[0] == 404
    for path in ('/api/auth/v1/shards/list', '/api/cdn/v1/assets', '/v1/cdn/status', '/?paths=1'):
        assert exchange(port, path, host=cdn_instance_host)[0] == 404
    assert exchange(port, '/', {}, host=cdn_instance_host)[0] == 404
    assert not auth.cdn_status_reads
    assert exchange(port, '/', host=cdn_instance_host) == (200, {'schema_version': 1, 'status': 'ready'})
    assert exchange(port, '/api/cdn/v1/status', method='HEAD', host=cdn_instance_host + ':18080') == (200, None)
    assert len(auth.cdn_status_reads) == 2
    assert auth.deployment_checks[-1] == {'instance_id': 'local-cdn-1', 'environment': 'development', 'deployment': 'testing'}
    auth.revoked.set()
    try:
        assert exchange(port, '/', host=cdn_instance_host)[0] == 403
        assert len(auth.cdn_status_reads) == 2
    finally:
        auth.revoked.clear()


class AuthReplica(Auth):
    def do_GET(self):
        if self.path == '/routing/eligibility':
            self.server.reads += 1
            time.sleep(getattr(self.server, 'delay', 0))
            return super().do_GET()
        if self.path == '/api/v1/shards/list':
            assert self.headers['X-Epic-Nova-Auth-Operation'] == 'shards.list'
            assert self.headers.get('Authorization') is None
            self.send_json(200, {'replica': self.server.label}, 'shards.list')
            return
        if self.path.startswith('/api/v1/discovery/endpoints'):
            operations = [
                {**auth_endpoint('shards.list', '/api/auth/v1/shards/list'), 'authentication': 'none'},
                {**auth_endpoint('shards.update', '/api/auth/v1/shards/{id}'), 'method': 'PATCH'},
            ]
            if self.path.startswith('/api/v1/discovery/endpoints/resolve?'):
                assert 'X-Infra-Authority' not in self.headers
                self.resolve_contract(operations[:1], operations)
                return
            self.send_json(200, {'schema_version': 1, 'route_binding': 1, 'data': operations,
                                 'pagination': {'page': 1, 'per_page': 16, 'total': len(operations)},
                                 'authenticated': self.headers.get('Authorization') == 'Bearer jwt.writer.sig'})
            return
        self.send_json(404, {'error': 'unknown_route'})

    def do_PATCH(self):
        assert self.path == '/api/v1/shards/test'
        assert self.headers['X-Epic-Nova-Auth-Operation'] == 'shards.update'
        assert self.headers['Authorization'] == 'Bearer jwt.writer.sig'
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.writes.append(body)
        if self.server.drop_write_response:
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        self.send_json(200, {'replica': self.server.label}, 'shards.update')


@contextmanager
def running_auth_replica(label, tls):
    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), AuthReplica) as replica:
        replica.label = label
        replica.writes = []
        replica.drop_write_response = False
        replica.socket = tls.wrap_socket(replica.socket, server_side=True)
        worker = threading.Thread(target=replica.serve_forever, daemon=True)
        worker.start()
        try:
            yield replica
        finally:
            replica.shutdown()
            worker.join()


def test_shared_routes(port, location, environment, authority, tls):
    shared = 'auth.replicas.test'
    other_scope = 'staging.auth.replicas.test'
    gateway_host = 'gateway.replicas.test'
    shard_list = '/api/auth/v1/shards/list'
    scope = {'environment': 'development', 'deployment': 'testing'}
    eligible = [
        {'service': 'auth-api', 'id': f'replica-{label}', 'host_id': f'node-{label}',
         'public_origin': f'https://auth-api.sakuras-playtime.node-{label}.satorus-laboratory.epicnova.net'}
        for label in ('a', 'b')
    ]

    def advertise(rows, **fields):
        authority.eligibility = (200, {'schema_version': 1, **scope, 'instances': rows, **fields})

    with running_auth_replica('a', tls) as first, running_auth_replica('b', tls) as second:
        document = {
            'schema_version': 1,
            'instances': [
                {'service': entry['service'], 'id': entry['id'], 'host_id': entry['host_id'], 'probe': 'auth',
                 'route': {**scope, 'public_origin': entry['public_origin'],
                           'upstream': f'https://127.0.0.1:{replica.server_port}'}}
                for entry, replica in zip(eligible, (first, second))
            ],
            'shared_routes': [
                {'hostname': shared, 'service': 'auth-api', **scope},
                {'hostname': other_scope, 'service': 'auth-api', **{**scope, 'environment': 'staging'}},
            ],
        }
        registry = location / 'shared-instances.json'
        registry.write_text(json.dumps(document), encoding='utf-8')
        deployment_checks = len(authority.deployment_checks)
        advertise(list(reversed(eligible)))
        with running_gateway({**environment, 'GATEWAY_INSTANCE_ROUTES_FILE': str(registry),
                              'GATEWAY_DEFAULT_HOST': gateway_host}):
            for hostname, label in ((shared, 'a'), (shared.upper() + ':443', 'b')):
                assert exchange(port, shard_list, token='', host=hostname) == (200, {'replica': label})
            assert len(authority.deployment_checks) == deployment_checks

            # An upstream losing its response after accepting a write cannot cause another selection.
            first.drop_write_response = True
            body = {'display_name': 'replica test'}
            assert exchange(port, '/api/auth/v1/shards/test', b'{' * 17000, method='PATCH', host=shared)[0] == 413
            assert not first.writes and not second.writes
            assert exchange(port, '/api/auth/v1/shards/test', body, method='PATCH', host=shared)[0] == 502
            assert first.writes and all(write == body for write in first.writes)
            assert not second.writes
            assert exchange(port, '/api/auth/v1/shards/test', body, method='PATCH', host=shared) == (200, {'replica': 'b'})
            assert second.writes == [body]

            discovery = '/api/auth/v1/discovery/endpoints?page=1&per_page=16'
            assert exchange(port, discovery, token='', host=shared)[1]['authenticated'] is False
            assert exchange(port, discovery, host=shared)[1]['authenticated'] is True
            for bad_host in (other_scope, shared + '.', shared + ':18081'):
                assert exchange(port, shard_list, host=bad_host)[0] == 404
            assert exchange(port, '/api/auth/v1/internal/workload/verify', {}, host=shared)[0] == 404
            assert exchange(port, '/routing/eligibility', token='')[0] == 404
            assert exchange(port, shard_list, token='', host=eligible[0]['public_origin'][8:])[0] == 401

            # A wrong service can neither revive the removed instance nor change its upstream.
            advertise([{**eligible[0], 'service': 'novacdnservice'}, eligible[1]])
            time.sleep(0.6)
            for _ in range(2):
                assert exchange(port, shard_list, token='', host=shared) == (200, {'replica': 'b'})
            for failure in (
                (503, {'error': 'unavailable'}),
                (200, {'schema_version': 1, **scope, 'instances': [eligible[0], eligible[0]]}),
                (200, {'schema_version': 1, **scope, 'deployment': 'release', 'instances': eligible}),
                (200, {'schema_version': 1, **scope, 'instances': []}),
            ):
                authority.eligibility = failure
                time.sleep(0.6)
                assert exchange(port, shard_list, token='', host=shared)[0] == 503
                advertise(eligible)
                time.sleep(0.6)
                assert exchange(port, shard_list, token='', host=shared)[0] == 200

            metrics = exchange(port, 'status', token='', host=gateway_host)[1]['routing']
            assert set(metrics) == {'selected', 'unavailable', 'upstream_failures', 'refreshes', 'refresh_failures'}
            assert metrics['refreshes'] > metrics['refresh_failures'] >= 3
            assert metrics['unavailable'] == 4 and metrics['upstream_failures'] == 1

        # Exercise the rollout contract against live HTTPS backends. The
        # fixture changes in place, there is no restart or client-triggered refresh.
        def update(revision, rows, term=1, until=None):
            advertise(rows, term=term, revision=revision, valid_until=int(time.time()) + 30 if until is None else until)

        def expect(label):
            latest = time.monotonic() + 2
            while True:
                code, payload = exchange(port, shard_list, token='', host=shared)
                if (code == 503 if label is None else code == 200 and payload.get('replica') == label):
                    return
                assert time.monotonic() < latest, (label, code, payload)
                time.sleep(0.03)

        advertise(eligible)
        with running_gateway({**environment, 'GATEWAY_INSTANCE_ROUTES_FILE': str(registry),
                              'GATEWAY_DEFAULT_HOST': gateway_host, 'GATEWAY_ROUTING_REQUIRE_REVISION': '1',
                              'GATEWAY_ROUTING_REFRESH_MS': '75', 'GATEWAY_ROUTING_TIMEOUT_MS': '2000',
                              'GATEWAY_ROUTING_MAX_AGE_MS': '2500'}):
            expect(None)
            a, b = [dict(entry, update_phase='ready', weight=100, instance_revision=5) for entry in eligible]
            update(10, [a, dict(b, update_phase='warming')])
            expect('a')
            # The primary may be slow. Reservations must still use the
            # unexpired snapshot during the refresh, without a network lock.
            started, release = threading.Event(), threading.Event()
            authority.eligibility_hold = (started, release)
            try:
                assert started.wait(timeout=2)
                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
                    reads = [executor.submit(exchange, port, shard_list, token='', host=shared) for _ in range(3)]
                    assert all(job.result(timeout=1) == (200, {'replica': 'a'}) for job in reads)
            finally:
                release.set()
                authority.eligibility_hold = None

            update(11, [dict(a, update_phase='draining'), b])
            expect('b')
            for _ in range(3):
                assert exchange(port, shard_list, token='', host=shared) == (200, {'replica': 'b'})
            update(9, [a])
            expect(None)
            update(12, [b])
            expect('b')
            update(13, [], until=int(time.time()) - 1)
            expect(None)
            update(1, [a], term=2)
            expect('a')
            update(15, [b], term=1)
            expect(None)
            update(2, [a], term=2)
            expect('a')
            update(3, [dict(b, weight=0)], term=2)
            expect(None)
            update(4, [b], term=2)
            expect('b')
            update(5, [a], term=2, until=int(time.time()) - 1)
            expect(None)
            update(6, [b], term=2)
            expect('b')
            advertise(eligible)
            expect(None)
        # Pool reads are authenticated by TLS. Only one origin is needed
        # on a normal refresh, and only the approved context may answer.
        with running_auth_replica('r1', tls) as r1, running_auth_replica('r2', tls) as r2:
            def snapshot(revision, row, primary='p1', term=10):
                return 200, dict(schema_version=1, **scope, primary=primary, term=term, revision=revision,
                                 valid_until=int(time.time())+12, instances=[row])

            r1.reads = r2.reads = 0
            r1.eligibility = r2.eligibility = snapshot(11, a)
            urls = [f'https://127.0.0.1:{reader.server_port}' for reader in (r1, r2)]
            pooled = {**environment, 'GATEWAY_INSTANCE_ROUTES_FILE': str(registry),
                      'GATEWAY_ROUTING_READERS': ','.join(urls), 'GATEWAY_DEFAULT_HOST': gateway_host,
                      'GATEWAY_ROUTING_REFRESH_MS': '75', 'GATEWAY_ROUTING_TIMEOUT_MS': '600'}
            with running_gateway(pooled):
                expect('a')
                time.sleep(0.35)
                assert min(r1.reads, r2.reads) >= 1
                r1.eligibility = snapshot(10, a)  # behind the local high-water mark
                r2.eligibility = snapshot(12, b)
                expect('b')
                for _ in range(6):
                    time.sleep(0.07)
                    assert exchange(port, shard_list, token='', host=shared) == (200, {'replica': 'b'})
                r2.eligibility = snapshot(13, a, primary='other')
                expect(None)  # conflicting owner, second copy too old
                r1.eligibility = snapshot(1, a, primary='p2', term=11)
                expect('a')
                r1.eligibility = (503, {})
                r2.eligibility = snapshot(2, b, primary='p2', term=11)
                expect('b')
                r2.eligibility = (503, {})
                expect(None)
            with running_auth_replica('r3', tls) as r3:
                r3.reads = 0
                r3.eligibility = snapshot(4, b)
                readers = ','.join(urls + [f'https://127.0.0.1:{r3.server_port}'])
                with running_gateway({**pooled, 'GATEWAY_ROUTING_READERS': readers}):
                    expect('b')
                    for _ in range(16):
                        time.sleep(0.055)
                        assert exchange(port, shard_list, token='', host=shared) == (200, {'replica': 'b'})
                r3.delay = 0.32
                with running_gateway({**pooled, 'GATEWAY_ROUTING_READERS': readers.split(',')[-1],
                                      'GATEWAY_ROUTING_MAX_AGE_MS': '690'}):
                    expect('b')
                    for _ in range(15):
                        time.sleep(0.06)
                        assert exchange(port, shard_list, token='', host=shared) == (200, {'replica': 'b'})
            for invalid in (urls[0]+','+urls[0], 'http://127.0.0.1:8080', urls[1]+'/catalog',
                            'https://reader.local,https://READER.local:443'):
                result = subprocess.run([sys.argv[1], sys.argv[3]], input='', capture_output=True, text=True,
                                        timeout=5, env={**pooled, 'GATEWAY_ROUTING_READERS': invalid})
                assert result.returncode == 1 and not result.stdout
        for hostname, upstream in ((eligible[0]['public_origin'][8:], None), (shared, f'https://{shared}')):
            document['shared_routes'][0]['hostname'] = hostname
            if upstream:
                document['instances'][0]['route']['upstream'] = upstream
            registry.write_text(json.dumps(document), encoding='utf-8')
            rejected = subprocess.run([sys.argv[1], sys.argv[3]], input='', capture_output=True, text=True,
                                      timeout=5, env={**environment, 'GATEWAY_INSTANCE_ROUTES_FILE': str(registry)})
            assert rejected.returncode == 1 and rejected.stdout == '', rejected


@contextmanager
def running_gateway(environment, descriptor=None, *, crash=False):
    process = subprocess.Popen([sys.argv[1], str(descriptor or sys.argv[3])], env=environment, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == 'ready'
        yield
    finally:
        if crash:
            process.kill()
        process.stdin.close()
        try:
            status = process.wait(timeout=10)
            assert status == (-signal.SIGKILL if crash else 0), status
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise
        finally:
            process.stdout.close()


def test_default_keep_alive(port):
    with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=4)) as connection:
        connection.request('GET', '/gateway/v1/status')
        response = connection.getresponse()
        response.read()
        assert response.status == 200
        assert response.getheader('Keep-Alive') == 'timeout=2, max=100'


def test_public_catalog(port, primary):
    service = {
        'id': 'fixture-primary', 'name': 'Celestia Primary fixture', 'health': 'healthy',
        'environment': 'production', 'deployment': 'release', 'layer': 'control', 'version': '1.2.3',
        'observed_at': '2026-11-28T20:30:00Z', 'dependencies': ['novagatewayservice', 'hidden-service'],
        'portal': {'label': 'Primary tools', 'internal_endpoint': 'http://internal-fixture:9080'},
        'internal_endpoint': 'http://internal-fixture:9080', 'credential': 'private-test-value',
        'endpoints': [{
            'operation': 'celestia.primary.status', 'method': 'GET', 'path': '/status',
            'description': 'Read the Primary readiness result.', 'required': [], 'optional': [],
            'returns': {'type': 'object', 'content_type': 'application/json'}, 'authentication': 'none',
            'provider_binding': 'http://internal-fixture:9080',
        }],
    }
    primary.catalog = {'schema_version': 1, 'data': {'services': [
        service, {**service, 'id': 'staging-fixture', 'environment': 'staging'},
    ]}}
    status, output = exchange(port, '/')
    assert status == 200, output
    assert output['schema_version'] == 1
    services = {value['id']: value for value in output['data']['services']}
    assert set(services) == {'fixture-primary', 'novagatewayservice'}, services
    assert services['fixture-primary']['dependencies'] == ['novagatewayservice']
    assert services['fixture-primary']['portal'] == {'label': 'Primary tools'}
    assert [item['path'] for item in services['novagatewayservice']['endpoints']] == [
        '/', '/infrastructure/v1/catalog', '/gateway/v1/status', '/gateway/v1/schema',
    ]
    assert 'internal-fixture' not in json.dumps(output) and 'private-test-value' not in json.dumps(output)
    assert exchange(port, '/?environment=production&deployment=release')[0] == 200
    assert exchange(port, '/?environment=staging')[0] == 403
    assert exchange(port, '/?deployment=beta')[0] == 403
    assert exchange(port, '/?environment=production&environment=development')[0] == 400
    assert exchange(port, '/?deployment=unknown')[0] == 400
    assert exchange(port, '/', body={'sample': True})[0] == 405
    primary.catalog = {'schema_version': 8, 'data': {'services': []}}
    assert exchange(port, '/')[0] == 503
    primary.catalog = {'schema_version': 1, 'data': {'services': []}, 'metadata': 'x' * 65536}
    assert exchange(port, '/')[0] == 503
    assert exchange(port, 'status')[0] == 200
    assert primary.discovery_pages == []


def test_hostable_catalog(port):
    path = '/infrastructure/v1/catalog'
    with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=4)) as client:
        client.request('GET', path)
        response = client.getresponse()
        payload = response.read()
        assert response.status == 200 and response.getheader('Content-Type').startswith('application/json')
        assert response.getheader('Cache-Control') == 'no-store' and len(payload) <= 65536
        client.request('HEAD', path)
        response = client.getresponse()
        assert response.status == 200 and int(response.getheader('Content-Length')) == len(payload) and response.read() == b''
    document = json.loads(payload)
    assert set(document) == {'schema_version', 'data'} and document['schema_version'] == 2
    assert set(document['data']) == {'rings', 'offerings', 'minimum_groups'}
    rings = document['data']['rings']
    offers = document['data']['offerings']
    minimum = {group['id']: group['options'] for group in document['data']['minimum_groups']}
    by_id = {offer['id']: offer for offer in offers}
    assert all(set(ring) == {'index', 'label'} for ring in rings) and [x['index'] for x in rings] == list(range(len(rings)))
    assert len(by_id) == len(offers) and all(set(offer) == {'id', 'label', 'ring', 'availability', 'description', 'requires'} for offer in offers)
    assert by_id['mariadb']['ring'] == 0 and by_id['auth-api']['ring'] == by_id['wireguard']['ring'] == 1
    assert by_id['cdn']['ring'] == by_id['gateway']['ring'] == len(rings) - 1
    assert minimum == {
        'gateway': ['gateway'], 'broker': ['rabbitmq'], 'packages': ['registry', 'package-service'], 'identity': ['auth-api'],
        'primary': ['celestia', 'mesh-registry'], 'keys': ['keyforge'], 'database': ['mariadb'],
    }
    assert rings[1]['label'] == 'Identity, networking and control' and by_id['registry']['label'] == 'Package Registry'
    assert by_id['coredns']['ring'] == 1 and by_id['stalwart']['requires'] == ['wireguard', 'keyforge']
    assert by_id['storage-api']['requires'] == ['auth-api', 'cdn'] and by_id['celestia-cluster']['availability'] == 'planning'
    assert exchange(port, path + '?environment=development')[0] == 404
    assert exchange(port, path, method='POST')[0] == 405


def test_provider_actions(port, authority):
    path = '/providers/v1/action'

    def call(payload, authorization=parent_token):
        body = json.dumps(payload).encode()
        with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=5)) as client:
            client.request('POST', path, body, {'Content-Type': 'application/json', 'Authorization': f'Bearer {authorization}'})
            reply = client.getresponse()
            return reply.status, json.loads(reply.read())

    issue = {'provider_id': password_provider, 'action': 'recovery.issue', 'fields': {}}
    assert call(issue, 'x' * 43)[0] == 401
    assert call({**issue, 'action': 'unpublished.action'})[0] == 422
    assert call({**issue, 'provider_id': password_provider.replace('.password', '.totp')})[0] == 422
    assert call({**issue, 'fields': {'account_database_password': 'unexpected'}})[0] == 422
    assert authority.provider_actions == []
    assert call(issue) == (200, {'token': fake_recovery_token, 'token_digest': fake_recovery_digest, 'expires_in': 900})
    assert call({**issue, 'action': 'recovery.digest', 'fields': {'token': fake_recovery_token}}) == (
        200, {'token_digest': fake_recovery_digest})
    prepare = {**issue, 'action': 'recovery.prepare', 'fields': {'token': fake_recovery_token,
        'expected_digest': fake_recovery_digest, 'password': 'temporary test fixture'}}
    assert call(prepare) == (200, {'valid': True, 'password_hash': '$2y$12$' + 'A' * 53})
    assert len(authority.provider_actions) == 3
    authority.provider_bad_reply = True
    assert call(prepare)[0] == 503


def test_provider_credentials(port, authority):
    authority.provider_bad_reply = False

    def call(action, payload, authorization=parent_token):
        with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=5)) as client:
            client.request('POST', '/providers/v1/' + action, json.dumps(payload).encode(),
                           {'Content-Type': 'application/json', 'Authorization': f'Bearer {authorization}'})
            reply = client.getresponse()
            return reply.status, json.loads(reply.read())

    fields = {'contract_version': 'credential.v1', 'credential_document': password_document,
              'password': 'temporary test fixture'}
    verify = {'provider_id': password_provider, 'fields': fields}
    prepare = {'provider_id': password_provider, 'action': 'credential.prepare',
               'fields': {'password': fields['password']}}
    recovery = {**prepare, 'action': 'recovery.prepare_document', 'fields': {
        **prepare['fields'], 'token': fake_recovery_token, 'expected_digest': fake_recovery_digest,
    }}
    action_count = len(authority.provider_actions)
    assert call('verify', verify, 'x' * 43)[0] == 401
    assert call('verify', {**verify, 'fields': {**fields, 'contract_version': 'credential.unknown'}})[0] == 422
    assert call('verify', {**verify, 'fields': {**fields, 'credential_document': '{' + ' ' * 1024 + '}'}})[0] == 422
    assert call('verify', {**verify, 'fields': {**fields, 'credential_document': '[]'}})[0] == 422
    assert call('verify', {**verify, 'fields': {'credential_document': password_document, 'password': 'fixture'}})[0] == 422
    assert call('verify', verify)[0] == 503
    assert call('action', prepare)[0] == 503
    assert len(authority.provider_actions) == action_count and authority.provider_verifications == []
    assert call('verify', {**verify, 'fields': {'password': fields['password'], 'password_hash': 'fixture'}}) == (
        200, {'verified': True, 'timestep': None})

    authority.provider_version = document_provider_version
    new_reply = call('verify', verify)
    if new_reply[0] == 503:
        assert len(authority.provider_verifications) == 1  # The cached old placement was cleared.
        new_reply = call('verify', verify)
    assert new_reply == (200, {'verified': True, 'replacement_document': None})
    missing_credential = {**verify, 'fields': {**fields, 'credential_document': ''}}
    assert call('verify', missing_credential) == (200, {'verified': False, 'replacement_document': None})
    totp = {'provider_id': totp_provider, 'fields': {'contract_version': 'credential.v1',
            'credential_document': totp_document, 'code': '012345'}}
    assert call('verify', totp) == (200, {'verified': True, 'replacement_document': totp_document})
    assert call('action', {**prepare, 'provider_id': totp_provider})[0] == 422
    assert call('action', {**prepare, 'fields': {'password': 'ü' * 37}})[0] == 422
    assert call('action', prepare) == (200, {'valid': True, 'replacement_document': password_document})
    assert call('action', recovery) == (200, {'valid': True, 'replacement_document': password_document})

    authority.provider_reply_override = {'verified': True, 'timestep': None}
    assert call('verify', verify)[0] == 503
    authority.provider_reply_override = {'verified': True, 'replacement_document': None}
    assert call('verify', totp)[0] == 503
    authority.provider_reply_override = {'verified': True, 'replacement_document': password_document}
    assert call('verify', verify) == (200, authority.provider_reply_override)
    assert call('verify', missing_credential)[0] == 503
    authority.provider_reply_override = {'verified': False, 'replacement_document': totp_document}
    assert call('verify', totp)[0] == 503
    authority.provider_reply_override = None


def test_totp_enrollment(port, authority):
    def call(action, fields, provider=totp_provider):
        body = json.dumps({'provider_id': provider, 'action': action, 'fields': fields}).encode()
        with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=5)) as client:
            client.request('POST', '/providers/v1/action', body,
                           {'Content-Type': 'application/json', 'Authorization': f'Bearer {parent_token}'})
            reply = client.getresponse()
            return reply.status, json.loads(reply.read())

    begin = 'totp.enrollment.begin'
    confirm = 'totp.enrollment.confirm'
    binding = {'enrollment_binding': 'b' * 43}
    begin_fields = {**binding, 'account_label': 'ä' * 32}
    count = len(authority.provider_actions)
    assert call(begin, begin_fields)[0] == 503
    assert len(authority.provider_actions) == count
    authority.provider_version = enrollment_provider_version
    assert call(begin, begin_fields, password_provider)[0] == 422
    assert call(begin, {**begin_fields, 'account_label': 'ä' * 33})[0] == 422
    assert call(confirm, {**binding, 'pending_document': pending_totp, 'code': '123'})[0] == 422
    assert call(begin, begin_fields) == (200, {'expires_in': 900, 'pending_document': pending_totp, 'qr': totp_qr})
    confirm_fields = {**binding, 'pending_document': pending_totp, 'code': '012345'}
    assert call(confirm, confirm_fields) == (200, {'verified': True, 'replacement_document': totp_document})
    assert call(confirm, {**confirm_fields, 'code': '000000'}) == (200, {'verified': False, 'replacement_document': None})
    authority.provider_reply_override = {'expires_in': 900, 'pending_document': pending_totp,
                                         'qr': {'size': 69, 'modules': '0'}}
    assert call(begin, begin_fields)[0] == 503
    authority.provider_reply_override = {'expires_in': 900, 'pending_document': pending_totp,
                                         'otpauth_uri': 'unexpected'}
    assert call(begin, begin_fields)[0] == 503
    authority.provider_reply_override = None


def auth_endpoint(operation, path, content_type='application/json'):
    return {
        'operation': operation, 'method': 'GET', 'path': path,
        'description': 'Read the published fixture operation.',
        'required': [], 'optional': [],
        'returns': {'type': 'object', 'content_type': content_type}, 'authentication': 'required',
    }


def register_auth(primary):
    primary.catalog = {'schema_version': 1, 'data': {'services': [{
        'id': 'novaauthenticationproviderservice', 'name': 'Auth API fixture', 'health': 'healthy',
        'environment': 'production', 'deployment': 'release',
        'endpoints': [auth_endpoint('auth.discovery.list', '/api/v1/discovery/endpoints')],
    }]}}


def auth_catalog(port):
    status, document = exchange(port, '/')
    assert status == 200, document
    return next(service for service in document['data']['services']
                if service['id'] == 'novaauthenticationproviderservice')


def test_auth_metadata_projection(port, primary):
    register_auth(primary)
    primary.discovery_endpoints = [
        auth_endpoint(f'fixture.op-{number}', f'/api/v1/fixtures/{number}',
                      'application/jose' if number == 17 else 'application/json')
        for number in range(1, 18)
    ]
    primary.discovery_endpoints[-1]['internal_address'] = 'https://non-public-fixture'
    projected = auth_catalog(port)
    assert projected['health'] == 'healthy'
    assert len(projected['endpoints']) == 18
    assert projected['endpoints'][-1]['operation'] == 'fixture.op-17'
    assert projected['endpoints'][-1]['returns']['content_type'] == 'application/jose'
    assert 'internal_address' not in projected['endpoints'][-1]
    assert primary.discovery_pages == [1, 2]
    assert auth_catalog(port) == projected and primary.discovery_pages == [1, 2]
    assert exchange(port, '/api/v1/fixtures/17')[0] == 404

    primary.discovery_endpoints = [auth_endpoint('fixture.current', '/api/v1/fixtures/current')]
    time.sleep(5.15)
    refreshed = auth_catalog(port)
    assert [entry['operation'] for entry in refreshed['endpoints']] == ['auth.discovery.list', 'fixture.current']
    assert primary.discovery_pages == [1, 2, 1]

    primary.discovery_status = 503
    time.sleep(5.15)
    unavailable = auth_catalog(port)
    assert unavailable['health'] == 'degraded'
    assert [entry['operation'] for entry in unavailable['endpoints']] == ['auth.discovery.list']
    assert primary.discovery_pages == [1, 2, 1, 1]


def test_invalid_auth_metadata(port, primary):
    register_auth(primary)
    primary.discovery_pages.clear()
    primary.discovery_status = 200
    primary.discovery_total = 31
    unavailable = auth_catalog(port)
    assert unavailable['health'] == 'degraded'
    assert [entry['operation'] for entry in unavailable['endpoints']] == ['auth.discovery.list']
    assert primary.discovery_pages == [1]


def test_authorization_on_reused_connection(port, authority, query):
    with authority.requests_lock:
        offset = len(authority.requests)
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=6)
    headers = {'Content-Type': 'application/json', 'Authorization': 'Bearer jwt.reader.sig'}
    try:
        connection.connect()
        original_socket = connection.sock
        for status in (200, 200, 403):
            if status == 403:
                authority.revoked.set()
            assert connection.sock is original_socket
            connection.request('POST', '/gateway/v1/query', body=json.dumps(query), headers=headers)
            response = connection.getresponse()
            response.read()
            assert response.status == status, response.status
            if status == 200:
                keep_alive = response.getheader('Keep-Alive') or ''
                assert 'timeout=1' in keep_alive and 'max=' in keep_alive, keep_alive
            else:
                assert response.getheader('Connection') == 'close'
        with authority.requests_lock:
            requests = authority.requests[offset:]
        assert len(requests) == 3 and len(set(requests)) == 1, requests
    finally:
        authority.revoked.clear()
        connection.close()


def test_chunked_query(port, query):
    headers = {'Content-Type': 'application/json', 'Authorization': 'Bearer jwt.reader.sig'}
    body = json.dumps(query).encode()
    with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=4)) as connection:
        connection.connect()
        original_socket = connection.sock
        connection.request('POST', '/gateway/v1/query', body=iter((body[:32], body[32:])),
                           headers=headers, encode_chunked=True)
        response = connection.getresponse()
        assert response.status == 200
        assert json.loads(response.read())['data']['revision'] == 0
        assert connection.sock is original_socket
        connection.request('GET', '/gateway/v1/status')
        response = connection.getresponse()
        response.read()
        assert response.status == 200 and connection.sock is original_socket


def test_rejected_framing(port):
    examples = (
        ('status', b'{}', {}, 405),
        ('query', b' ' * 17000, {'Content-Type': 'application/json'}, 413),
        ('query', None, {'Transfer-Encoding': 'gzip'}, 400),
    )
    for path, body, headers, expected in examples:
        with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=4)) as connection:
            connection.connect()
            with connection.sock.dup() as peer:
                peer.settimeout(4)
                connection.request('POST', f'/gateway/v1/{path}', body=body, headers=headers)
                response = connection.getresponse()
                response.read()
                assert response.status == expected, (path, response.status)
                assert response.getheader('Connection') == 'close'
                assert peer.recv(1) == b''


def test_idle_clients_and_close(port):
    with ExitStack() as connections:
        idle_sockets = []
        for _ in range(8):
            connection = connections.enter_context(closing(http.client.HTTPConnection('127.0.0.1', port, timeout=4)))
            connection.request('GET', '/gateway/v1/status')
            response = connection.getresponse()
            response.read()
            assert response.status == 200 and connection.sock is not None
            idle_sockets.append(connection.sock)

        queued = connections.enter_context(closing(http.client.HTTPConnection('127.0.0.1', port, timeout=4)))
        queued.request('GET', '/gateway/v1/status', headers={'Connection': 'close'})
        response = queued.getresponse()
        response.read()
        assert response.status == 200
        assert response.getheader('Connection') == 'close' and queued.sock is None
        for idle in idle_sockets:
            assert idle.recv(1) == b''


def test_keep_alive_request_limit(port):
    with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=4)) as connection:
        connection.connect()
        original_socket = connection.sock
        for number in range(1, 101):
            connection.request('GET', '/gateway/v1/status')
            response = connection.getresponse()
            response.read()
            assert response.status == 200
            if number < 100:
                assert connection.sock is original_socket
            else:
                assert response.getheader('Connection') == 'close' and connection.sock is None


def test_published_auth_routing(port, authority):
    prefix = '/api/auth/v1/'
    public_query = exchange(port, prefix + 'shards/list?per_page=8&needle=hello%20nova', token='')
    assert public_query == (200, {'query': 'per_page=8&needle=hello%20nova'}), (public_query, authority.dispatches)
    assert exchange(port, prefix + 'shards/acme:api', token='') == (200, {'shard': 'acme:api'})
    assert exchange(port, prefix + 'shards/list', {}, token='', method='POST')[0] == 405
    assert len(authority.authorized_endpoints) == 271
    assert exchange(port, prefix + 'server-login/profile/infra.auth-api', token='')[0] == 401
    assert exchange(port, prefix + 'server-login/profile/infra.auth-api', token='workload') == (200, {'profile': True})
    assert authority.authorized_pages == []

    for path in ('unpublished/list', 'internal/workload/verify', 'discovery/endpoints', 'shards/external%2Fpath'):
        before = len(authority.dispatches)
        assert exchange(port, prefix + path, token='')[0] == 404
        assert len(authority.dispatches) == before

    assert exchange(port, '/api/v1/shards/list', token='')[0] == 404
    status, record = exchange(port, prefix + 'shards/status', token='')
    assert status == 404 and 'private' not in record
    assert exchange(port, prefix + 'shards/unbound', token='')[0] == 502
    assert exchange(port, prefix + 'shards/redirect', token='')[0] == 502
    assert authority.dispatches[-1][1] == '/api/v1/shards/redirect'

    edit = {'name': 'fixture'}
    assert exchange(port, prefix + 'shards/acme:api', edit, token='reader', method='PATCH') == (
        403, {'error': 'role_required'}
    )
    assert exchange(port, prefix + 'shards/acme:api', edit, token='writer', method='PATCH') == (200, edit)
    assert authority.authorized_pages == []
    assert authority.resolved_routes.count(('PATCH', '/api/v1/shards/acme:api')) == 2
    count = len(authority.dispatches)
    authority.revoked.set()
    try:
        assert exchange(port, prefix + 'shards/acme:api', edit, token='writer', method='PATCH')[0] == 401
    finally:
        authority.revoked.clear()
    assert len(authority.dispatches) == count

    with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=4)) as client:
        client.request('GET', prefix + 'shards/list', headers={
            'X-Epic-Nova-Auth-Operation': 'overridden-by-gateway',
            'X-Infra-Authority': 'dropped-by-gateway',
            'Cookie': 'dropped-by-gateway',
        })
        reply = client.getresponse()
        reply.read()
        assert reply.status == 200 and reply.getheader('Set-Cookie') is None
        assert reply.getheader('X-Epic-Nova-Auth-Operation') == 'shards.list'
        client.request('GET', prefix + 'shards/unbound')
        reply = client.getresponse()
        reply.read()
        assert reply.status == 502 and reply.getheader('X-Epic-Nova-Auth-Operation') is None

    status, catalog = exchange(port, '/')
    assert status == 200
    entries = {entry['id']: entry for entry in catalog['data']['services']}
    assert all((item['environment'], item['deployment']) == ('development', 'testing') for item in entries.values())
    assert [item['operation'] for item in entries['auth-api']['endpoints']][-1] == 'server-login.profile'
    assert entries['novaauthenticationproviderservice']['endpoints'][0]['operation'] == 'auth.discovery.list'
    assert exchange(port, '/?environment=development&deployment=testing')[0] == 200
    assert exchange(port, '/?environment=production&deployment=release')[0] == 403


def test_native_device_poll_deadline(port, authority, environment):
    path = '/api/auth/v1/native-login/device-token'
    operations = authority.discovery_endpoints
    authority.discovery_endpoints = operations + [
        {**auth_endpoint('native-login.device-token', path), 'method': 'POST', 'authentication': 'none'},
    ]
    try:
        with running_gateway(environment):
            pending = exchange(port, path, {'wait_seconds': 20}, token='')
            assert pending == (400, {'error': 'authorization_pending'}), pending
            invalid_wait = exchange(port, path, {'wait_seconds': 21}, token='')
            assert invalid_wait[0] == 502, invalid_wait
    finally:
        authority.discovery_endpoints = operations


@contextmanager
def http_fixture(root):
    certificate, key = root / 'gateway-test.crt', root / 'gateway-test.key'
    subprocess.run([sys.argv[2], 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1', '-addext', 'basicConstraints=critical,CA:FALSE',
                    '-keyout', key, '-out', certificate], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    credential = root / 'auth.token'
    credential.write_text(secret)
    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Auth) as authority:
        authority.revoked = threading.Event()
        authority.requests = []
        authority.requests_lock = threading.Lock()
        authority.catalog = {}
        authority.discovery_endpoints = []
        authority.discovery_pages = []
        authority.discovery_total = None
        authority.discovery_status = 200
        authority.route_binding = False
        authority.authorized_endpoints = []
        authority.authorized_pages = []
        authority.resolved_routes = []
        authority.dispatches = []
        authority.deployment_checks = []
        authority.cdn_status_reads = []
        authority.provider_actions = []
        authority.provider_verifications = []
        authority.provider_bad_reply = False
        authority.provider_reply_override = None
        authority.provider_version = legacy_provider_version
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, key)
        authority.socket = context.wrap_socket(authority.socket, server_side=True)
        thread = threading.Thread(target=authority.serve_forever, daemon=True)
        thread.start()
        with socket.socket() as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
        environment = {
            **os.environ,
            'SSL_CERT_FILE': str(certificate),
            'GATEWAY_STATE_DIRECTORY': str(root / 'state'),
            'INFRA_AUTHORITY_TOKEN_FILE': str(credential),
            'GATEWAY_AUTHORITY_URL': f'https://127.0.0.1:{authority.server_port}',
            'GATEWAY_PRIMARY_CATALOG_URL': f'https://127.0.0.1:{authority.server_port}/catalog',
            'GATEWAY_BIND_ADDRESS': '127.0.0.1',
            'GATEWAY_PORT': str(port),
            'GATEWAY_HTTP_MAX_WORKERS': '8',
            'GATEWAY_HTTP_PENDING_CONNECTIONS': '16',
        }
        environment.pop('GATEWAY_HTTP_KEEP_ALIVE_SECONDS', None)
        try:
            yield authority, context, environment
        finally:
            authority.shutdown()
            thread.join(timeout=3)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='gateway-http-') as location, \
            http_fixture(Path(location)) as (authority, context, environment):
        root = Path(location)
        port = int(environment['GATEWAY_PORT'])
        replica_state = root / 'replica-state'
        with running_gateway({**environment, 'GATEWAY_ROLE': 'replica', 'GATEWAY_STATE_DIRECTORY': str(replica_state)}):
            assert exchange(port, 'status', token='')[0] == 200
            assert exchange(port, 'query', envelope('workload.config.get', {}), token='')[0] == 401
            for operation, action in [('query', 'get'), ('command', 'set')]:
                code, response = exchange(port, operation, envelope('workload.config.' + action, {}))
                assert code == 503 and 'primary_required' in json.dumps(response)
            assert not replica_state.exists() and not authority.requests
        invalid = subprocess.run([sys.argv[1], sys.argv[3]], input='', capture_output=True, text=True,
                                 timeout=5, env={**environment, 'GATEWAY_ROLE': 'typo'})
        assert invalid.returncode == 1 and not invalid.stdout
        with running_gateway(environment):
            test_default_keep_alive(port)
            test_hostable_catalog(port)
            test_public_catalog(port, authority)
            test_auth_metadata_projection(port, authority)
        descriptor = json.loads(Path(sys.argv[3]).read_text(encoding='utf-8'))
        roles = descriptor['optional']['hostableInfrastructure']['offerings']
        next(role for role in roles if role['id'] == 'mariadb')['requires'] = ['auth-api']
        invalid_descriptor = root / 'invalid-catalog.json'
        invalid_descriptor.write_text(json.dumps(descriptor), encoding='utf-8')
        with running_gateway(environment, invalid_descriptor):
            assert exchange(port, '/infrastructure/v1/catalog')[0] == 503
            assert exchange(port, 'status')[0] == 200
        descriptor = json.loads(Path(sys.argv[3]).read_text(encoding='utf-8'))
        groups = descriptor['optional']['hostableInfrastructure']['minimum_groups']
        groups[0]['options'] = ['celestia-cluster']
        invalid_descriptor.write_text(json.dumps(descriptor), encoding='utf-8')
        with running_gateway(environment, invalid_descriptor):
            assert exchange(port, '/infrastructure/v1/catalog')[0] == 503
            assert exchange(port, 'status')[0] == 200
        parent_file, primary_file, host_file = (root / file for file in ('provider-parent', 'provider-primary', 'provider-host'))
        for file, token in [(parent_file, parent_token), (primary_file, placement_token), (host_file, provider_token)]:
            file.write_text(token)
        fixture_origin = environment['GATEWAY_AUTHORITY_URL']
        roster = root / 'provider-hosts.json'
        roster.write_text(json.dumps({'schema_version': 1, 'hosts': [
            {'host_id': 'fixture-provider-host', 'origin': fixture_origin, 'token_file': str(host_file)}]}))
        with running_gateway({**environment, 'GATEWAY_PROVIDER_PRIMARY_ORIGIN': fixture_origin,
                'GATEWAY_PROVIDER_PARENT_TOKEN_FILE': str(parent_file), 'GATEWAY_PROVIDER_PRIMARY_TOKEN_FILE': str(primary_file),
                'GATEWAY_PROVIDER_HOSTS_FILE': str(roster)}):
            test_provider_actions(port, authority)
            test_provider_credentials(port, authority)
            test_totp_enrollment(port, authority)
        environment['GATEWAY_HTTP_KEEP_ALIVE_SECONDS'] = '1'
        with running_gateway(environment):
            test_invalid_auth_metadata(port, authority)
            assert exchange(port, 'status') == (200, {'version': 1, 'schema_version': 1, 'status': 'ready'})
            assert exchange(port, 'schema', method='HEAD') == (200, None)
            assert len(exchange(port, 'schema')[1]['operations']) == 2
            assert exchange(port, 'schema?anything=1')[0] == 404
            assert exchange(port, 'query')[0] == 405
            query = envelope('workload.config.get', {})
            config = {'cpu_millicores': 500, 'memory_bytes': 536870912}
            command = envelope('workload.config.set', {'expected_revision': 0, 'configuration': config})
            assert exchange(port, 'query', query, token='')[0] == 401
            assert exchange(port, 'query', command)[0] == 400
            assert exchange(port, 'query', b'{' * 17000)[0] == 413
            assert exchange(port, 'query', b'{')[0] == 400
            assert exchange(port, 'command', command, 'reader')[0] == 403
            assert exchange(port, 'query', envelope('workload.config.get', {}, 'infra.other'))[0] == 403
            assert exchange(port, 'command', command, 'incomplete')[0] == 503
            assert exchange(port, 'command', command, 'oversized')[0] == 503
            first = exchange(port, 'query', query, 'reader')
            assert first[0] == 200, first
            assert first[1]['data'] == {'revision': 0, 'configuration': None}
            test_authorization_on_reused_connection(port, authority, query)
            test_chunked_query(port, query)
            test_rejected_framing(port)
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as workers:
                responses = list(workers.map(lambda _: exchange(port, 'command', command), range(2)))
                assert sorted(status for status, _ in responses) == [200, 409]
            assert exchange(port, 'query', query, 'reader')[1]['data'] == {'revision': 1, 'configuration': config}
            test_idle_clients_and_close(port)
            test_keep_alive_request_limit(port)
        authority.discovery_total = None
        authority.discovery_status = 200
        authority.route_binding = True
        register_auth(authority)
        compat = authority.catalog['data']['services'][0]
        compat.update(environment='development', deployment='testing')
        authority.catalog['data']['services'].append({**compat, 'id': 'auth-api'})
        authority.catalog['data']['services'].append({**compat, 'id': 'novacdnservice', 'name': 'NovaCDNService', 'endpoints': []})
        authority.catalog['data']['instances'] = [
            {'service': 'auth-api', 'id': 'local-auth-1', 'name': 'Auth API 1', 'host_id': 'local-host',
             'health': 'healthy', 'public_origin': 'https://' + instance_host, 'upstream': 'https://private.test'},
            {'service': 'auth-api', 'id': 'wrong-id', 'name': 'Wrong host', 'host_id': 'unexpected-host',
             'health': 'healthy', 'public_origin': 'https://' + instance_host},
            {'service': 'novacdnservice', 'id': 'local-cdn-1', 'name': 'CDN 1', 'host_id': 'local-host',
             'health': 'healthy', 'public_origin': 'https://' + cdn_instance_host, 'upstream': 'https://private.test'},
        ]
        prefix = '/api/auth/v1/'
        authority.discovery_endpoints = [
            {**auth_endpoint('shards.list', prefix + 'shards/list'), 'authentication': 'none'},
            {**auth_endpoint('shards.show', prefix + 'shards/{id}'), 'authentication': 'none'},
            auth_endpoint('server-login.profile', prefix + 'server-login/profile/{shard}'),
        ]
        authority.authorized_endpoints = authority.discovery_endpoints + [
            auth_endpoint(f'extra.read-{i}', f'{prefix}extra/{i}') for i in range(267)
        ] + [{**auth_endpoint('shards.update', prefix + 'shards/{id}'), 'method': 'PATCH'}]
        environment.update(GATEWAY_AUTH_PUBLISHED_ROUTING_ENABLED='1', GATEWAY_CATALOG_ENVIRONMENT='development',
                           GATEWAY_CATALOG_DEPLOYMENT='testing')
        registry = root / 'instances.json'
        registry.write_text(json.dumps({'schema_version': 1,
            'local_commands': [{'id': 'local-auth-1', 'service': 'auth-api', 'host_id': 'workstation',
                                'command_host_id': 'cmd-workstation'}], 'instances': [
            {'service': service, 'id': identifier, 'host_id': 'local-host', 'probe': probe,
             'route': {'environment': 'development', 'deployment': 'testing', 'public_origin': 'https://' + host,
                       'upstream': environment['GATEWAY_AUTHORITY_URL']}}
            for service, identifier, probe, host in (
                ('auth-api', 'local-auth-1', 'auth', instance_host),
                ('novacdnservice', 'local-cdn-1', 'cdn', cdn_instance_host),
            )]}))
        environment['GATEWAY_INSTANCE_ROUTES_FILE'] = str(registry)
        environment.update(GATEWAY_ALLOW_INTERNAL_HTTP='true', GATEWAY_INSTANCE_DEV_HTTP_PORT='18080')
        with running_gateway(environment):
            test_published_auth_routing(port, authority)
            test_instance_routing(port, authority)
            command = instance_host.replace("local-host", "workstation")
            assert exchange(port, "/", token="", host=command)[0] == 401
            assert exchange(port, "/", token="reader", host=command)[0] == 403
            assert exchange(port, "/?token=hidden", host=command)[0] == 400
            assert exchange(port, "/", method="POST", host=command)[0] == 400
            assert exchange(port, "/", host=command.replace("workstation", "cmd-workstation"))[0] == 404
            client = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
            client.request('GET', '/', headers={'Host': command, 'Authorization': 'Bearer jwt.writer.sig'})
            response = client.getresponse()
            assert response.status == 302, response.status
            assert response.getheader("Location") == "https://" + command.replace("workstation", "cmd-workstation") + "/"
            assert "no-store" in response.getheader("Cache-Control") and response.getheader("Referrer-Policy") == "no-referrer"
            client.close()
            test_cdn_instance_status(port, authority)
        test_native_device_poll_deadline(port, authority, environment)
        test_shared_routes(port, root, environment, authority, context)
        # A live gateway must authorize the target development instance in its own scope.
        with running_gateway({**environment, 'GATEWAY_CATALOG_ENVIRONMENT': 'production',
                              'GATEWAY_CATALOG_DEPLOYMENT': 'release', 'GATEWAY_ALLOW_INTERNAL_HTTP': 'false'}):
            assert exchange(port, "/", host=command, token='reader')[0] == 403
            client = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
            client.request('HEAD', '/', headers={'Host': command, 'Authorization': 'Bearer jwt.writer.sig'})
            response = client.getresponse()
            assert response.status == 302, response.status
            assert response.getheader("Location") == "https://" + command.replace("workstation", "cmd-workstation") + "/"
            client.close()
            assert authority.deployment_checks[-1] == {
                'instance_id': 'local-auth-1', 'environment': 'development', 'deployment': 'testing'}
        with running_gateway({**environment, 'GATEWAY_ALLOW_INTERNAL_HTTP': 'false'}):
            assert exchange(port, prefix + 'shards/list', token='', host=instance_host + ':18080')[0] == 404
            assert exchange(port, prefix + 'shards/list', token='', host=instance_host + ':443')[0] == 401
        authority.route_binding = False
        with running_gateway(environment):
            assert exchange(port, prefix + 'shards/list', token='')[0] == 503
