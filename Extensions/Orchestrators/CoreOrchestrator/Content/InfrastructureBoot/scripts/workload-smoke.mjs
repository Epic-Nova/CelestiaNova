import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { request as httpRequest } from 'node:http';
import { json } from 'node:stream/consumers';

const common = {
    keyforge: 'http://keyforge:8070',
    authApi: 'http://auth-api:8080',
    shard: 'infra.auth-api',
    instance: 'smoke-' + randomUUID(),
};
const adminToken = readFileSync('/run/secrets/admin-token', 'utf8').trim();
async function request(url, token, body, asText = false) {
    const response = await fetch(url, {
        method: body === undefined ? 'GET' : 'POST',
        redirect: 'error',
        signal: AbortSignal.timeout(5_000),
        headers: {
            ...(token ? { Authorization: 'Bearer ' + token } : {}),
            ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
            Accept: asText ? 'application/jose' : 'application/json',
        },
        body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!response.ok) throw Object.assign(new Error('Smoke request failed at ' + new URL(url).pathname), { status: response.status });
    return asText ? response.text() : response.json();
}
const identity = { shard_id: common.shard, instance_id: common.instance };
const enroll = await request(common.keyforge + '/v1/admin/enrollments', adminToken, identity);
const registration = await request(common.keyforge + '/v1/register', enroll.enrollment_token, identity);
const usingLease = (route, data = {}) => request(common.keyforge + route, registration.lease_token, { ...identity, ...data });
const lease = {
    keyId: registration.key_id,
    profile: (token) => request(common.authApi + '/api/v1/server-login/profile/' + common.shard, token),
    heartbeat: () => usingLease('/v1/heartbeat'),
    terminate: () => usingLease('/v1/terminate'),
    getValue: async (token, key) => (await request(common.keyforge + '/v1/kvs/read', token, { shard_id: common.shard, key })).value,
    setValue: (token, key, value) => request(common.keyforge + '/v1/kvs/write', token, { shard_id: common.shard, key, value }),
    async token() {
        const ciphertext = await request(common.authApi + '/api/v1/server-login', null,
            { application_id: common.shard, instance_id: common.instance }, true);
        return (await usingLease('/v1/decrypt', { ciphertext })).token;
    },
};
const gateway = 'http://gateway:8080/gateway/v1/';
function gatewayRequest(path, body, token) {
    const data = body === undefined ? undefined : JSON.stringify(body);
    return new Promise((resolve, reject) => {
        const request = httpRequest(gateway + path, {
            method: data === undefined ? 'GET' : 'POST',
            headers: {
                Host: 'api.epicnova.net',
                ...(token ? { Authorization: 'Bearer ' + token } : {}),
                ...(data === undefined ? {} : { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(data) }),
            },
            signal: AbortSignal.timeout(5000),
        }, (response) => {
            resolve({ status: response.statusCode, json: () => json(response) });
        });
        request.once('error', reject);
        request.end(data);
    });
}
const gatewayCall = (path, operation, input, token) =>
    gatewayRequest(path, { version: 1, schema_version: 1, operation, shard_id: common.shard, input }, token);
const readConfiguration = (token) => gatewayCall('query', 'workload.config.get', {}, token);
const demo = process.env.INFRA_SMOKE_ACCESS === 'demo';
let jwt;
try {
    jwt = await lease.token();
    const parts = jwt.split('.');
    assert.equal(parts.length, 3);
    const payload = JSON.parse(Buffer.from(parts[1], 'base64url').toString('utf8'));
    assert.equal(payload.token_use, 'workload');
    assert.equal(payload.application_id, common.shard);
    assert.equal(payload.instance_id, common.instance);
    assert.equal(payload.recipient_kid, lease.keyId);
    const profile = await lease.profile(jwt);
    assert.equal(profile.shard_id, common.shard);
    assert.equal(profile.bootstrap.service, 'auth-api');
    const secret = { probe: randomUUID() };
    if (demo) {
        await lease.setValue(jwt, 'app.infra-smoke', secret);
        assert.deepEqual(await lease.getValue(jwt, 'app.infra-smoke'), secret);
    } else {
        await assert.rejects(lease.getValue(jwt, 'app.infra-smoke'), { status: 403 });
    }
    await assert.rejects(lease.getValue(jwt, 'platform.signing-jwk'), { status: 403 });
    await assert.rejects(lease.getValue(jwt.replace(/\.[^.]+$/, '.invalid'), 'app.infra-smoke'), { status: 401 });

    const schema = await gatewayRequest('schema');
    assert.equal(schema.status, 200);
    assert.equal((await schema.json()).schema_version, 1);
    const queried = await readConfiguration(jwt);
    if (demo) {
        assert.equal(queried.status, 200);
        const { data } = await queried.json();
        const configuration = data.configuration ?? { cpu_millicores: 500, memory_bytes: 536870912 };
        const command = { expected_revision: data.revision, configuration };
        const written = await gatewayCall('command', 'workload.config.set', command, jwt);
        assert.equal(written.status, 200);
        const expectedRevision = data.revision === 0 ? 1 : data.revision;
        assert.deepEqual((await written.json()).data, { revision: expectedRevision, configuration });
        assert.deepEqual((await (await readConfiguration(jwt)).json()).data, { revision: expectedRevision, configuration });
        assert.equal((await gatewayCall('query', 'workload.config.set', command, jwt)).status, 400);
    } else {
        assert.equal(queried.status, 403);
    }
    await lease.heartbeat();
} finally {
    await lease.terminate();
}
await assert.rejects(lease.token(), { status: 403 });
await assert.rejects(lease.profile(jwt), { status: 401 });
await assert.rejects(lease.getValue(jwt, 'app.infra-smoke'), { status: 403 });
assert.ok([401, 403].includes((await readConfiguration(jwt)).status));
console.log('Workload identity, Gateway and KeyForge access policy, namespace isolation and revocation passed.');
