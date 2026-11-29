import { createHash } from 'node:crypto';
import { closeSync, constants, fstatSync, lstatSync, openSync, readSync } from 'node:fs';
import { join } from 'node:path';
import { isDeepStrictEqual } from 'node:util';
import { isRemoteHost } from './remote-ssh.mjs';

const maximumPlanBytes = 256 * 1024;
const maximumPolicyBytes = 256 * 1024;
const maximumPlacements = 128;
const policyFilename = 'infrastructure-remote-policy.json';
const roles = new Map([
    ['gateway', 'gateway'], ['keyforge', 'keyforge'], ['celestia', 'primary'],
    ['cdn', 'cdn'], ['storage-api', 'storage'], ['coredns', 'coredns'],
]);
const platforms = new Set(['linux-amd64', 'linux-arm64']);
const utf8 = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true });

const isRecord = (value) => value !== null && typeof value === 'object' && !Array.isArray(value)
    && [null, Object.prototype].includes(Object.getPrototypeOf(value));
const exactFields = (value, fields) => isRecord(value) && Object.keys(value).length === fields.length
    && fields.every((field) => Object.hasOwn(value, field));
const isDigest = (value) => typeof value === 'string' && value.length === 64 && !/[^a-f0-9]/u.test(value);

export function isCanonicalDestination(value) {
    return value === 'local' || isRemoteHost(value);
}

function isAbsoluteLocalPath(value) {
    if (typeof value !== 'string' || value.length > 4096 || value.trim() !== value || /[\p{Cc}\p{Cf}]/u.test(value)) {
        return false;
    }
    // A path beginning with a slash on Windows still depends on the current drive.
    return process.platform === 'win32' ? /^[A-Za-z]:[\\/]/u.test(value) : value.startsWith('/') && !value.startsWith('//');
}

function validatePolicy(policy) {
    if (!exactFields(policy, ['version', 'plan_sha256', 'destinations']) || policy.version !== 1
        || !isDigest(policy.plan_sha256) || !isRecord(policy.destinations)) {
        throw new Error('Invalid remote deployment policy version or plan digest.');
    }
    const destinations = Object.entries(policy.destinations);
    if (destinations.length === 0 || destinations.length > maximumPlacements) {
        throw new Error('The remote deployment policy needs a bounded list of destinations.');
    }
    for (const [host, destination] of destinations) {
        if (host === 'local' || !isCanonicalDestination(host) || !exactFields(destination, ['ssh', 'native'])) {
            throw new Error('Invalid destination declaration in the remote deployment policy.');
        }
        const { ssh, native } = destination;
        if (!exactFields(ssh, ['user', 'port', 'known_hosts_file']) || typeof ssh.user !== 'string'
            || !/^[a-z_][a-z0-9_-]{0,31}$/u.test(ssh.user) || /[^a-z0-9_-]/u.test(ssh.user)
            || !Number.isInteger(ssh.port) || ssh.port < 1 || ssh.port > 65535
            || !isAbsoluteLocalPath(ssh.known_hosts_file) || /["%$]/u.test(ssh.known_hosts_file)) {
            throw new Error('Invalid SSH account, port, or known-hosts path in the remote deployment policy.');
        }
        if (!exactFields(native, ['role', 'bundle_directory', 'sha256sums_sha256', 'platform'])
            || ![...roles.values()].includes(native.role) || !isAbsoluteLocalPath(native.bundle_directory)
            || !isDigest(native.sha256sums_sha256) || !platforms.has(native.platform)) {
            throw new Error('Invalid Shipping role, bundle path, digest, or platform in the remote deployment policy.');
        }
    }
    return policy;
}

function readPolicyBytes(workspace) {
    if (!isAbsoluteLocalPath(workspace)) throw new Error('Select an absolute local operator workspace.');
    const runtime = join(workspace, '.runtime');
    const filename = join(runtime, policyFilename);
    const operatorUid = process.getuid?.();
    const runtimeStatus = lstatSync(runtime);
    if (!runtimeStatus.isDirectory() || (operatorUid !== undefined
        && (runtimeStatus.uid !== operatorUid || (runtimeStatus.mode & 0o022) !== 0))) {
        throw new Error('The remote deployment policy must be inside an operator-owned runtime directory.');
    }
    const beforeOpen = lstatSync(filename);
    if (!beforeOpen.isFile()) throw new Error('The remote deployment policy must be a regular file.');
    const descriptor = openSync(filename, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0));
    try {
        const status = fstatSync(descriptor);
        if (!status.isFile() || status.dev !== beforeOpen.dev || status.ino !== beforeOpen.ino
            || status.size < 1 || status.size > maximumPolicyBytes) {
            throw new Error('The remote deployment policy must be a bounded regular file.');
        }
        if (operatorUid !== undefined && (status.uid !== operatorUid || (status.mode & 0o077) !== 0)) {
            throw new Error('The remote deployment policy must be owned by the operator with private permissions.');
        }
        const bytes = Buffer.alloc(status.size + 1);
        let offset = 0;
        while (offset < bytes.length) {
            const count = readSync(descriptor, bytes, offset, bytes.length - offset, null);
            if (count === 0) break;
            offset += count;
        }
        const afterRead = fstatSync(descriptor);
        if (offset !== status.size || afterRead.size !== status.size || afterRead.mtimeMs !== status.mtimeMs
            || afterRead.ctimeMs !== status.ctimeMs) {
            throw new Error('The remote deployment policy changed while reading.');
        }
        return bytes.subarray(0, offset);
    } finally {
        closeSync(descriptor);
    }
}

export function readRemotePolicy(workspace) {
    let bytes;
    try {
        bytes = readPolicyBytes(workspace);
    } catch (error) {
        if (error.code) throw new Error(`Could not read ${policyFilename} from the operator workspace.`);
        throw error;
    }
    let policy;
    try {
        policy = JSON.parse(utf8.decode(bytes));
    } catch {
        throw new Error('The remote deployment policy must contain valid UTF-8 JSON.');
    }
    return validatePolicy(policy);
}

function boundPlanBytes(plan, bytes) {
    if (!Buffer.isBuffer(bytes) && typeof bytes !== 'string') {
        throw new Error('Provide the original bytes of the validated infrastructure plan.');
    }
    const byteLength = typeof bytes === 'string' ? Buffer.byteLength(bytes, 'utf8') : bytes.length;
    if (byteLength < 1 || byteLength > maximumPlanBytes) {
        throw new Error('Provide the original bytes of the bounded infrastructure plan.');
    }
    try {
        const decoded = Buffer.isBuffer(bytes) ? utf8.decode(bytes) : bytes;
        if (isDeepStrictEqual(JSON.parse(decoded), plan)) return bytes;
    } catch {
        // The digest must cover the plan that the caller actually validated.
    }
    throw new Error('The validated infrastructure plan does not match its original bytes.');
}

export function prepareRemotePlacement(plan, planBytes, policy, { offeringId } = {}) {
    if (!isRecord(plan) || plan.version !== 2 || !Array.isArray(plan.nodes) || plan.nodes.length > maximumPlacements
        || !plan.nodes.every((node) => isRecord(node) && isCanonicalDestination(node.target)
            && ['container', 'native'].includes(node.install))) {
        throw new Error('A validated version 2 infrastructure plan with typed placements is required.');
    }
    if (typeof offeringId !== 'string' || offeringId.length > 48 || /[^a-z0-9-]/u.test(offeringId)
        || !/^[a-z](?:[a-z0-9-]{0,46}[a-z0-9])?$/u.test(offeringId)) {
        throw new Error('Select exactly one offering by ID for remote deployment.');
    }
    const selection = plan.nodes.filter((node) => node.id === offeringId);
    if (selection.length !== 1) throw new Error('The selected offering must occur exactly once in the infrastructure plan.');
    const [selected] = selection;
    if (selected.target === 'local') throw new Error('Select an offering with a remote destination.');
    if (plan.nodes.some((node) => Object.hasOwn(node, 'credential_ref'))) {
        throw new Error('Remove legacy credential references before using remote deployment with the operating system SSH agent.');
    }
    if (selected.install === 'container') {
        throw new Error('Remote container apply requires a verified authenticated Celestia Docker apply receiver with operator authorization and an explicit checked host policy. This receiver is unavailable.');
    }
    const role = roles.get(offeringId);
    if (!role) throw new Error('The selected offering has no supported native Celestia Shipping role.');
    if (Object.hasOwn(selected, 'configuration') && (!isRecord(selected.configuration)
        || !isRecord(selected.configuration.values) || Object.keys(selected.configuration.values).length !== 0)) {
        throw new Error('Apply configuration overrides through the destination’s Celestia configuration before deploying this offering.');
    }
    if (plan.nodes.some((node) => node !== selected && node.target === selected.target && node.install === 'native')) {
        throw new Error('Only one native Celestia installation can occupy the destination’s standard install root.');
    }

    const planSha256 = createHash('sha256').update(boundPlanBytes(plan, planBytes)).digest('hex');
    validatePolicy(policy);
    if (policy.plan_sha256 !== planSha256) throw new Error('The remote deployment policy does not approve these exact plan bytes.');
    if (!Object.hasOwn(policy.destinations, selected.target)) {
        throw new Error('The remote deployment policy does not approve the selected destination.');
    }
    const { ssh, native } = policy.destinations[selected.target];
    if (native.role !== role) throw new Error('The approved Shipping bundle does not match the selected offering’s native role.');
    return {
        offeringId, host: selected.target, install: 'native', planSha256,
        ssh: { user: ssh.user, port: ssh.port, knownHostsFile: ssh.known_hosts_file },
        native: { role, bundleDirectory: native.bundle_directory, sha256sumsSha256: native.sha256sums_sha256, platform: native.platform },
    };
}
