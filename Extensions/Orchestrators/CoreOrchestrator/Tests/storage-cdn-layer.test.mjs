import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve, sep } from 'node:path';
import { test } from 'node:test';
import { stagedEnvironment } from '../Content/InfrastructureBoot/scripts/control.mjs';

test('Storage stages only exact public item pins from its selected CDN layer', (context) => {
    const temporary = resolve(tmpdir());
    const workspace = mkdtempSync(join(temporary, 'celestia-storage-layer-'));
    assert.ok(resolve(workspace).startsWith(temporary + sep));
    context.after(() => rmSync(workspace, { recursive: true, force: true }));
    mkdirSync(join(workspace, 'shipping', 'bin'), { recursive: true });
    mkdirSync(join(workspace, 'publication'));
    writeFileSync(join(workspace, 'shipping', 'bin', 'CelestiaNova'), 'fixture');
    const definition = {
        application_id: 'aaaaaaaa-1111-4111-8111-000000000001', item_id: 'gear:demo',
        reference: 'cdn:Public/definitions/local-demo.json', version: '1.0.0', sha256: 'a'.repeat(64),
    };
    const settings = {
        CELESTIA_CDN_RELEASE_DIRECTORY: 'shipping', CELESTIA_STORAGE_RELEASE_DIRECTORY: 'shipping',
        CELESTIA_CDN_PUBLICATION_DIRECTORY: 'publication', CELESTIA_STORAGE_ITEM_DEFINITIONS_FILE: 'definitions.json',
    };
    writeFileSync(join(workspace, 'definitions.json'), JSON.stringify({ schema_version: 1, definitions: [definition] }));
    const publish = (environment, deployment) => {
        const index = JSON.stringify({ schema_version: 1, assets: [{ reference: definition.reference, version: definition.version,
            sha256: definition.sha256, content_type: 'application/json', environment, deployment }] });
        writeFileSync(join(workspace, 'publication', 'index.json'), index);
        settings.CELESTIA_CDN_INDEX_SHA256 = createHash('sha256').update(index).digest('hex');
    };
    const stage = (selection = {}) => stagedEnvironment(['cdn', 'storage-api'], { ...settings, ...selection }, workspace);
    const dev = { CELESTIA_STORAGE_CDN_ENVIRONMENT: 'development', CELESTIA_STORAGE_CDN_DEPLOYMENT: 'testing' };

    publish('development', 'testing');
    const staged = stage(dev);
    assert.equal(staged.CELESTIA_STORAGE_CDN_ENVIRONMENT, 'development');
    assert.equal(staged.CELESTIA_STORAGE_CDN_DEPLOYMENT, 'testing');
    assert.throws(() => stage(), /matching exact public assets/);
    assert.throws(() => stage({ ...dev, CELESTIA_STORAGE_CDN_ENVIRONMENT: 'production' }), /matching exact public assets/);
    assert.throws(() => stage({ ...dev, CELESTIA_STORAGE_CDN_DEPLOYMENT: 'release' }), /matching exact public assets/);
    assert.throws(() => stage({ ...dev, CELESTIA_STORAGE_CDN_DEPLOYMENT: 'current' }), /valid Storage CDN/);

    publish('production', 'release');
    assert.equal(stage().CELESTIA_STORAGE_CDN_ENVIRONMENT, 'production');
    assert.equal(stage().CELESTIA_STORAGE_CDN_DEPLOYMENT, 'release');
    assert.throws(() => stage(dev), /matching exact public assets/);
});
