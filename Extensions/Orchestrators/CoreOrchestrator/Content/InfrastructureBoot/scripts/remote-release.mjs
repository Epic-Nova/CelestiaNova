import { spawnSync } from 'node:child_process';
import { mkdtempSync, rmdirSync, unlinkSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { isDeepStrictEqual } from 'node:util';
import { prepareRemotePlacement, readRemotePolicy } from './remote-placement.mjs';
import { SshAgentSession } from './remote-ssh.mjs';

const packer = fileURLToPath(new URL('./remote-shipping.py', import.meta.url));

function packShipping(request, bundleDirectory, requestPath) {
    const result = spawnSync('/usr/bin/python3', [packer, 'pack', JSON.stringify(request), bundleDirectory, requestPath], {
        encoding: 'utf8', shell: false, stdio: ['ignore', 'ignore', 'pipe'],
        timeout: 5 * 60 * 1000, maxBuffer: 8192, killSignal: 'SIGKILL',
        env: { LANG: 'C', LC_ALL: 'C' },
    });
    if (result.error || result.status !== 0) {
        throw new Error('Could not pack the approved Shipping bundle. Verify its role, platform and SHA256SUMS.');
    }
}

export function stageRemoteShipping(plan, planBytes, workspace, offeringId, {
    loadPolicy = readRemotePolicy,
    pack = packShipping,
    openSession = (target) => new SshAgentSession(target),
    requestDirectory = () => {
        if (process.platform !== 'linux') throw new Error('Stage remote releases from Linux with a local SSH agent.');
        return mkdtempSync('/tmp/celestia-stage-');
    },
} = {}) {
    const loadNativePolicy = plan.nodes.some((node) => node.id === offeringId && node.target !== 'local' && node.install === 'native');
    const placement = prepareRemotePlacement(plan, planBytes, loadNativePolicy ? loadPolicy(workspace) : undefined, { offeringId });
    const { host, planSha256, ssh, native } = placement;
    const request = {
        version: 1, host, role: native.role, platform: native.platform,
        plan_sha256: planSha256, sha256sums_sha256: native.sha256sumsSha256,
    };
    const directory = requestDirectory();
    const requestPath = join(directory, 'shipping.request');
    try {
        const session = openSession({ host, ...ssh });
        pack(request, native.bundleDirectory, requestPath);
        const output = session.run('stage-shipping', requestPath);
        let receipt;
        try { receipt = JSON.parse(output); }
        catch { throw new Error('Celestia did not receive a valid Shipping staging receipt.'); }
        if (!isDeepStrictEqual(receipt, { status: 'staged', ...request })) {
            throw new Error('Celestia did not receive a matching Shipping staging receipt.');
        }
        return receipt;
    } finally {
        try { unlinkSync(requestPath); }
        catch (error) { if (error.code !== 'ENOENT') throw error; }
        rmdirSync(directory);
    }
}
