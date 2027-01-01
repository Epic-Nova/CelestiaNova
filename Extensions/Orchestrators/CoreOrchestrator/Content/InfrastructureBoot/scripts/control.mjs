import { configurationDepths, ownerCatalog, ownerPlan, validateOwner, OwnerIssue } from './owner-catalog.mjs';
import { closeSync, constants, existsSync, fstatSync, lstatSync, openSync, readFileSync, readSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { createHash, createPrivateKey, X509Certificate } from 'node:crypto';
import { resolve, isAbsolute } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';
import { parseEnv } from 'node:util';
import { prepareRuntime } from './bootstrap.mjs';
import { findCelestia, releaseDirectory, runCelestia } from './celestia-process.mjs';
import { defaultCatalogBase, discoverCatalog, normalizeCatalogBase } from './infrastructure-catalog.mjs';
import { assets, extensions, requireWorkspace, root } from './workspace.mjs';
import { project, selectLocalDocker } from './docker-context.mjs';
import { preparedStorageDashboard, prepareStorageDashboard } from './prepare-dev-storage-dashboard.mjs';
import { isCanonicalDestination } from './remote-placement.mjs';
import { stageRemoteShipping } from './remote-release.mjs';

const portalSandbox = resolve(root, '.runtime/active-portal-sandbox');
const providerOverlays = ['deploy/providers.compose.yaml', 'deploy/dev-auth.compose.yaml'];
const storageCatalogOverlay = 'deploy/storage-catalog.compose.yaml';
const devStatusOverlay = 'deploy/dev-auth-status.compose.yaml';
let localDocker;
const bindings = JSON.parse(readFileSync(new URL('../deploy/infrastructure-bindings.json', import.meta.url), 'utf8'));
const localBindings = new Map(Object.entries(bindings.services));
const defaultBindings = [...localBindings.values()].filter((binding) => binding.default);
// Only trusted, locally shipped bindings can select a Compose file. Plans cannot supply paths.
const overlayBindings = [...localBindings.entries()].filter(([, binding]) => binding.overlay);
for (const [id, binding] of overlayBindings) {
    if (!/^[a-z][a-z0-9-]+$/.test(id) || binding.overlay !== 'deploy/' + id + '.compose.yaml'
        || binding.services.length !== 1 || binding.services[0] !== id || binding.default || binding.legacy
        || !/^CELESTIA_[A-Z]+_RELEASE_DIRECTORY$/.test(binding.release.environment)
        || !/^\.runtime\/celestia-[a-z]+-shipping$/.test(binding.release.directory)) {
        throw new Error('Invalid opt-in infrastructure binding for ' + id);
    }
}

export function deploymentOverlays(services, settings = {}) {
    const active = new Set(services);
    if ((active.has('mesh-registry') && active.has('celestia-primary'))
        || (active.has('registry') && (active.has('fleet-registry') || active.has('package-service')))) {
        throw new Error('Select only one registry deployment mode per plan.');
    }
    const files = overlayBindings.filter(([id]) => active.has(id)).map(([, binding]) => binding.overlay);
    if (active.has('gateway-runtime')) {
        if (active.has('mesh-registry')) {
            files.push('deploy/gateway-mesh.compose.yaml', 'deploy/gateway-private-ca.compose.yaml');
        }
        // A plan may size the worker/connection pools. Only the local operator can
        // opt a node into shared storage and bind its trusted credential directory.
        if (settings.GATEWAY_ROLE === 'shared' || settings.CELESTIA_GATEWAY_WORKLOAD_DIRECTORY
            || settings.GATEWAY_WORKLOAD_CLUSTER) {
            if (settings.GATEWAY_ROLE !== 'shared' || !settings.CELESTIA_GATEWAY_WORKLOAD_DIRECTORY
                || !/^[a-z0-9][a-z0-9.-]{0,62}$/.test(settings.GATEWAY_WORKLOAD_CLUSTER ?? '')
                || !/^[a-z0-9][a-z0-9._-]{1,95}$/.test(settings.GATEWAY_SHARD ?? '')) {
                throw new Error('Provide the shared gateway role, workload cluster, shard and private directory together.');
            }
            files.push('deploy/gateway-workload.compose.yaml');
        }
        if (settings.CELESTIA_CONTROL_ENDPOINT !== undefined || settings.CELESTIA_CONTROL_IDENTITY !== undefined) {
            const url = URL.canParse(settings.CELESTIA_CONTROL_ENDPOINT) && new URL(settings.CELESTIA_CONTROL_ENDPOINT);
            if (!url || url.protocol !== 'https:' || url.port === '0'
                || settings.CELESTIA_CONTROL_ENDPOINT !== url.origin + '/gateway/v1/mesh/control'
                || !settings.CELESTIA_CONTROL_IDENTITY || !settings.CELESTIA_GATEWAY_TLS_HEALTH_HOST) {
                throw new Error('Provide the private HTTPS control endpoint, its gateway identity and the public gateway hostname together.');
            }
            files.push('deploy/gateway-mesh-control.compose.yaml');
        }
        if (settings.CELESTIA_GATEWAY_POLICY_DIRECTORY) files.push('deploy/gateway-policy.compose.yaml');
    }
    if (settings.CELESTIA_VALVE_DIRECTORY !== undefined && (active.has('gateway-pool') || active.has('gateway-runtime'))) {
        if (!settings.CELESTIA_VALVE_DIRECTORY || (!active.has('gateway-pool') && settings.GATEWAY_PRIVATE_POOL_WORKER === '1'))
            throw new Error('Shared ValveCore limits need the public listener and its private directory.');
        files.push(active.has('gateway-pool') ? 'deploy/gateway-pool-valve.compose.yaml' : 'deploy/gateway-direct-valve.compose.yaml');
    }
    if (active.has('gateway-pool') && settings.CELESTIA_INGRESS_POLICY_DIRECTORY) files.push('deploy/ingress-policy.compose.yaml');
    return files;
}

const supportedProfiles = [...new Set([...localBindings.values()].flatMap((binding) => binding.profiles ?? []))];
const parameterTypes = new Set(['string', 'integer', 'number', 'boolean', 'enum', 'url', 'file']);
const digest = /^[a-f0-9]{64}$/;
const maximumPlanBytes = 256 * 1024;
const maximumCdnIndexBytes = 4 * 1024 * 1024;
const keyforgeReference = /^keyforge:\/\/[A-Za-z0-9_-][A-Za-z0-9._-]*(?:\/[A-Za-z0-9_-][A-Za-z0-9._-]*)*$/;
const isRecord = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
const safeText = (value, limit) => typeof value === 'string' && value.length <= limit && !/[\u0000-\u001f\u007f-\u009f]/u.test(value);
const shippingDirectory = '.runtime/celestia-shipping';
const shippingLinux = resolve(root, shippingDirectory, 'bin/CelestiaNova');
const primaryShippingDirectory = '.runtime/celestia-primary-shipping';
const developmentPrimaryDirectories = [
    '.runtime/celestia-primary-canvas-dev-shipping',
    '.runtime/celestia-primary-contentforge-dev-shipping',
    '.runtime/celestia-primary-provider-shipping-v2',
];
const recoveryGatewayShippingDirectory = '.runtime/celestia-gateway-provider-recovery-shipping';
const catalogGatewayShippingDirectory = '.runtime/celestia-gateway-hostable-catalog-shipping';
const instanceGatewayShippingDirectory = '.runtime/celestia-gateway-branch-links-v5-shipping';
const storageCatalogShippingDirectory = '.runtime/celestia-storage-catalog-shipping';
const storageDevCatalogShippingDirectory = '.runtime/celestia-storage-dev-catalog-shipping';

function storageRelease(workspace, settings) {
    const release = localBindings.get('storage-api').release;
    return settings[release.environment] ?? [storageDevCatalogShippingDirectory, storageCatalogShippingDirectory]
        .find((directory) => existsSync(resolve(workspace, directory, 'bin/CelestiaNova'))) ?? release.directory;
}

function parameterExecutable(nodeId) {
    const packaged = findCelestia(resolve(extensions, '..'));
    if (packaged) return packaged;
    const override = process.env.INFRA_CELESTIA_EXECUTABLE;
    if (override) {
        if (process.platform === 'win32' && override.startsWith('/') && !override.startsWith('//')) return override;
        const executable = resolve(root, override);
        if (existsSync(executable)) return executable;
    } else {
        const preconfigured = findCelestia(resolve(root, '.runtime/celestia-planner-preconfigured-shipping'));
        if (preconfigured) return preconfigured;
        const role = nodeId === 'gateway' || nodeId === 'keyforge';
        const release = localBindings.get(nodeId)?.release;
        const scopedDirectory = nodeId === 'gateway' ? resolve(root, gatewayRelease())
            : role ? releaseDirectory(root, nodeId)
            : nodeId === 'storage-api' ? resolve(root, storageRelease(root, process.env))
            : release ? resolve(root, process.env[release.environment] ?? release.directory) : null;
        const scoped = scopedDirectory && findCelestia(scopedDirectory);
        if (scoped) return scoped;
        const planner = findCelestia(resolve(root, '.runtime/celestia-planner-shipping'));
        if (planner && !role) return planner;
        const full = findCelestia(resolve(root, shippingDirectory));
        if (full) return full;
    }
    throw new Error('Celestia Shipping executable is unavailable. Set INFRA_CELESTIA_EXECUTABLE to its path.');
}

export function describeParameters(nodeId) {
    const extension = localBindings.get(nodeId)?.extension_id;
    if (!extension) throw new Error('Unknown service for Celestia parameter discovery.');

    const result = runCelestia(parameterExecutable(nodeId), ['--describe-parameters', extension, '--json']);
    if (result.error?.code === 'ETIMEDOUT') throw new Error('Celestia did not respond to parameter discovery in time.');
    if (result.error || result.status !== 0) throw new Error(`Celestia could not describe parameters for ${extension}. Check the Shipping executable and its extension descriptors.`);

    try {
        return validateDescription(JSON.parse(result.stdout), extension);
    } catch {
        throw new Error(`Celestia returned an invalid parameter schema for ${extension}.`);
    }
}

export function validateDescription(description, extension) {
    if (!isRecord(description) || description.extension_id !== extension || description.schema_version !== 1
        || !Array.isArray(description.required) || !Array.isArray(description.optional)) throw new Error('Invalid description.');
    const keys = new Set();
    const parameter = (field) => {
        if (!isRecord(field) || !safeText(field.key, 128) || !/^[A-Za-z_][A-Za-z0-9_.-]*$/.test(field.key)
            || keys.has(field.key) || !parameterTypes.has(field.type) || typeof field.secret !== 'boolean') throw new Error('Invalid field.');
        keys.add(field.key);
        if (!safeText(field.label, 160) || !safeText(field.description, 1200)) throw new Error('Invalid field text.');
        const injection = field.injection;
        if (injection != null && (!isRecord(injection) || !['env-file', 'file-path'].includes(injection.kind)
            || !safeText(injection.target, 128)
            || (injection.reference !== undefined && !(safeText(injection.reference, 1024) && keyforgeReference.test(injection.reference))))) throw new Error('Invalid field injection.');
        const options = field.options ?? field.choices;
        if (field.type === 'enum' && (!Array.isArray(options) || !options.length || options.some((option) => !safeText(option, 256)))) throw new Error('Invalid enum choices.');
        const { minimum, maximum } = field;
        if ((minimum !== undefined && !Number.isFinite(minimum)) || (maximum !== undefined && !Number.isFinite(maximum))
            || (minimum !== undefined && maximum !== undefined && minimum > maximum)) throw new Error('Invalid numeric range.');
        const normalized = {
            key: field.key, label: field.label, type: field.type, description: field.description,
            secret: field.secret,
            injection: injection == null ? null : { kind: injection.kind, target: injection.target, ...(injection.reference ? { reference: injection.reference } : {}) },
            ...(field.type === 'enum' && !field.secret ? { options } : {}),
            ...(minimum === undefined ? {} : { minimum }),
            ...(maximum === undefined ? {} : { maximum }),
        };
        if (Object.hasOwn(field, 'default')) {
            if (!validParameterValue(field.default, normalized)) throw new Error('Invalid parameter default.');
            normalized.default = field.default;
        }
        return normalized;
    };
    return { extension_id: extension, schema_version: 1, required: description.required.map(parameter), optional: description.optional.map(parameter) };
}

function validParameterValue(value, field) {
    if (field.secret) return safeText(value, 1024) && keyforgeReference.test(value);
    if (field.type === 'boolean') return typeof value === 'boolean';
    if (field.type === 'integer' || field.type === 'number') {
        return (field.type === 'integer' ? Number.isSafeInteger(value) : Number.isFinite(value))
            && (field.minimum === undefined || value >= field.minimum) && (field.maximum === undefined || value <= field.maximum);
    }
    if (field.type === 'enum') return field.options.includes(value);
    if (!safeText(value, 4096)) return false;
    if (field.type !== 'url') return true;
    try {
        const url = new URL(value);
        return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password;
    } catch { return false; }
}

function validateConfiguration(node, describe) {
    const configuration = node.configuration;
    const extension = localBindings.get(node.id)?.extension_id;
    if (!isRecord(configuration) || !extension || configuration.extension_id !== extension
        || configuration.schema_version !== 1 || !isRecord(configuration.values)
        || Object.keys(configuration).some((key) => !['extension_id', 'schema_version', 'values'].includes(key))) {
        throw new Error(`Invalid Celestia configuration metadata for ${node.id}.`);
    }
    const metadata = describe(node.id);
    const fields = new Map([...metadata.required, ...metadata.optional].map((field) => [field.key, field]));
    for (const [key, value] of Object.entries(configuration.values)) {
        const field = fields.get(key);
        if (!field || !validParameterValue(value, field)) throw new Error(`Invalid Celestia parameter value for ${node.id}.`);
    }
}

function catalogPin(plan) {
    const pin = plan.catalog;
    if (!isRecord(pin) || Object.keys(pin).length !== 2 || typeof pin.fingerprint !== 'string' || !digest.test(pin.fingerprint)
        || typeof pin.base_url !== 'string' || normalizeCatalogBase(pin.base_url) !== pin.base_url) {
        throw new Error('Invalid Infrastructure API catalog pin.');
    }
    return pin;
}

function catalogOffers(plan, catalog) {
    const pin = catalogPin(plan);
    if (!catalog || pin.base_url !== catalog.base_url || pin.fingerprint !== catalog.fingerprint) {
        throw new Error('The infrastructure catalog has changed or is unavailable. Reload it and export the plan again.');
    }
    if (catalog.schema_version !== 2 || !Array.isArray(catalog.data?.minimum_groups) || !catalog.data.minimum_groups.length) {
        throw new Error('The catalog does not publish a minimum installation. Load an updated API catalog and export the plan again.');
    }
    return new Map(catalog.data.offerings.map((offering) => [offering.id, offering]));
}

export function validatePlan(plan, describe = describeParameters, catalog) {
    if (!isRecord(plan) || ![1, 2].includes(plan.version) || !Array.isArray(plan.nodes) || !Array.isArray(plan.edges)
        || plan.nodes.length > 128 || plan.edges.length > 1024) throw new Error('Expected a bounded InfrastructureBoot plan.');
    const legacy = plan.version === 1;
    const keys = ['version', legacy ? 'primary_count' : 'catalog', 'nodes', 'edges'];
    if (!legacy && catalog?.base_url === 'https://owner.invalid') keys.push('owner_email');
    if (Object.keys(plan).some((key) => !keys.includes(key))) throw new Error('Unsupported plan field.');
    if (legacy && (!Number.isSafeInteger(plan.primary_count) || plan.primary_count < 1)) {
        throw new Error('Expected a positive Celestia instance count.');
    }
    const offers = legacy ? null : catalogOffers(plan, catalog);
    const ids = new Set();
    for (const node of plan.nodes) {
        if (!isRecord(node) || !(legacy ? localBindings.get(node.id)?.legacy : offers.has(node.id)) || ids.has(node.id)) {
            throw new Error('Invalid or duplicate service in the plan.');
        }
        const validDestination = legacy ? typeof node.target === 'string' && /^[A-Za-z0-9][A-Za-z0-9.-]{0,254}$/.test(node.target)
            : isCanonicalDestination(node.target);
        if (!['container', 'native'].includes(node.install) || !validDestination) throw new Error('Invalid installation target.');
        if (node.credential_ref !== undefined && !(safeText(node.credential_ref, 1024) && keyforgeReference.test(node.credential_ref))) throw new Error('Invalid credential reference.');
        const owner = !legacy && catalog.base_url === 'https://owner.invalid';
        const fields = owner ? ['id','target','install','source','app_key_ref','app_key_policy','runtime']
                             : ['id','target','install','credential_ref','configuration'];
        if (!legacy) fields.push('configuration_depth');
        if (Object.keys(node).some(key => !fields.includes(key))) throw new Error('Unsupported node field.');
        if (node.configuration_depth !== undefined && !configurationDepths.includes(node.configuration_depth))
            throw new OwnerIssue('Choose a valid configuration depth.');
        if (node.configuration !== undefined) validateConfiguration(node, describe);
        ids.add(node.id);
    }
    if (!legacy) {
        deploymentOverlays([...ids].flatMap(id => localBindings.get(id)?.services ?? []));
        for (const group of catalog.data.minimum_groups) {
            if (group.options.filter(option => ids.has(option)).length !== 1) {
                throw new Error(`Select exactly one offering for the required group "${group.label}".`);
            }
        }
    }
    const links = new Set();
    for (const edge of plan.edges) {
        if (!isRecord(edge) || !ids.has(edge.from) || !ids.has(edge.to) || edge.from === edge.to) throw new Error('Invalid connection between services.');
        if (Object.keys(edge).some((key) => !['from', 'to'].includes(key))) throw new Error('Unsupported edge field.');
        if (!legacy && !offers.get(edge.from).requires.includes(edge.to)) throw new Error('Connection is not declared by the infrastructure catalog.');
        const key = edge.from + '>' + edge.to;
        if (links.has(key)) throw new Error('Duplicate connection between services.');
        links.add(key);
    }
    for (const node of ids) {
        const dependencies = legacy ? localBindings.get(node).requires ?? [] : offers.get(node).requires;
        if (dependencies.some((dependency) => !links.has(node + '>' + dependency))) {
            throw new Error('Missing required connection for ' + node + '.');
        }
    }
    if (!legacy && catalog.base_url==='https://owner.invalid') validateOwner(plan);
    return plan;
}

function localEnvironment(plan) {
    const environment = {};
    for (const node of plan.nodes) {
        for (const [key, value] of Object.entries(node.configuration?.values ?? {})) {
            const parameters = localBindings.get(node.id)?.parameters ?? {};
            const binding = Object.hasOwn(parameters, key) ? parameters[key] : null;
            if (binding?.reference !== undefined && binding.reference === value) continue;
            const allowed = binding?.type === 'loopback-origin' ? isLocalAppOrigin(value)
                : binding?.type === 'rabbitmq-shard-list' ? isRabbitMqShardList(value)
                : ['integer', 'enum'].includes(binding?.type) && validParameterValue(value, binding);
            if (!allowed) throw new Error(`No local Compose binding for ${node.id}.${key}. The exported plan is unchanged.`);
            environment[binding.environment] = String(value);
        }
    }
    return environment;
}

function isRabbitMqShardList(value) {
    if (!safeText(value, 3647)) return false;
    if (value === '') return true;
    const shards = value.split(',');
    return shards.length <= 32 && new Set(shards).size === shards.length
        && shards.every((shard) => shard.length <= 112 && /^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*$/.test(shard));
}

function isLocalAppOrigin(value) {
    if (value === 'http://auth-api:8080') return true;
    try {
        const url = new URL(value);
        return ['http:', 'https:'].includes(url.protocol) && ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)
            && !url.username && !url.password && url.pathname === '/' && !url.search && !url.hash && url.origin === value;
    } catch {
        return false;
    }
}

function nativeRelease() {
    if (process.env.CELESTIA_RELEASE_DIRECTORY) return { directory: process.env.CELESTIA_RELEASE_DIRECTORY, environment: {} };
    const sandbox = developmentPrimaryDirectories.find((directory) => existsSync(resolve(root, directory, 'bin/CelestiaNova')));
    if (developmentSelected() && sandbox) {
        return { directory: sandbox, environment: { CELESTIA_RELEASE_DIRECTORY: sandbox } };
    }
    if (existsSync(resolve(root, primaryShippingDirectory, 'bin/CelestiaNova'))) {
        return { directory: primaryShippingDirectory, environment: {
            CELESTIA_RELEASE_DIRECTORY: primaryShippingDirectory,
            CELESTIA_PRIMARY_AUTH_DISCOVERY_ENABLED: process.env.CELESTIA_PRIMARY_AUTH_DISCOVERY_ENABLED ?? '1',
        } };
    }
    if (existsSync(shippingLinux)) return { directory: shippingDirectory, environment: { CELESTIA_RELEASE_DIRECTORY: shippingDirectory } };
    return { directory: '.runtime/celestia-native', environment: {} };
}

export function localArguments(plan, describe = describeParameters, catalog) {
    if (!plan) {
        const release = nativeRelease();
        if (!existsSync(resolve(root, release.directory, 'bin/CelestiaNova'))) {
            throw new Error('Stage the native Celestia Primary Shipping bundle before starting the minimum installation.');
        }
        const selected = [...defaultBindings, localBindings.get('celestia')];
        return {
            profiles: [...new Set(selected.flatMap((binding) => binding.profiles ?? []))],
            services: [...new Set(selected.flatMap((binding) => binding.services))],
            ...(Object.keys(release.environment).length ? { environment: release.environment } : {}),
        };
    }
    validatePlan(plan, describe, catalog);
    if ((plan.version === 1 && plan.primary_count !== 1)
        || plan.nodes.some((node) => node.target !== 'local' || node.install !== 'container' || node.credential_ref)) {
        throw new Error('This action applies local container plans. For an approved remote native offering, use --stage-infrastructure-shipping. Remote container apply requires a verified authenticated Celestia Docker receiver.');
    }
    if (!plan.nodes.length) throw new Error('The plan contains no services.');
    const offers = plan.version === 2 ? catalogOffers(plan, catalog) : null;
    const selected = plan.nodes.map((node) => {
        const binding = localBindings.get(node.id);
        if (!binding || (offers && offers.get(node.id).availability !== 'local')) {
            throw new Error(`No trusted local Compose binding for ${node.id}. The exported plan is unchanged.`);
        }
        if (offers && (binding.requires ?? []).some((dependency) => !offers.get(node.id).requires.includes(dependency))) {
            throw new Error(`The infrastructure catalog omits a required local dependency for ${node.id}.`);
        }
        return binding;
    });
    const services = [...new Set(selected.flatMap((binding) => binding.services))];
    const profiles = [...new Set(selected.flatMap((binding) => binding.profiles ?? []))];
    const environment = localEnvironment(plan);
    if (profiles.includes('native')) Object.assign(environment, nativeRelease().environment);
    return { profiles, services, ...(Object.keys(environment).length ? { environment } : {}) };
}

function readBoundedFile(filename, maximum) {
    if (!lstatSync(filename).isFile()) throw new Error('Invalid local deployment file.');
    const descriptor = openSync(filename, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0));
    try {
        const status = fstatSync(descriptor);
        if (!status.isFile() || status.size < 1 || status.size > maximum) throw new Error('Invalid local deployment file.');
        const contents = Buffer.alloc(status.size + 1);
        let offset = 0;
        while (offset < contents.length) {
            const bytes = readSync(descriptor, contents, offset, contents.length - offset, null);
            if (bytes === 0) break;
            offset += bytes;
        }
        if (offset !== status.size) throw new Error('Local deployment file changed while reading.');
        return contents.subarray(0, offset);
    } finally {
        closeSync(descriptor);
    }
}

function stagedLinuxRelease(workspace, directory, role) {
    try {
        const path = realpathSync(resolve(workspace, directory));
        if (!lstatSync(resolve(path, 'bin/CelestiaNova')).isFile()) throw new Error('Missing Linux executable.');
        return path;
    } catch {
        throw new Error('Build and stage the native Celestia Shipping release for ' + role + ' before applying this plan.');
    }
}

function cdnPublication(workspace, settings, environment) {
    const directory = settings.CELESTIA_CDN_PUBLICATION_DIRECTORY ?? '.runtime/cdn-publication';
    const pinnedDigest = settings.CELESTIA_CDN_INDEX_SHA256;
    let publication;
    try {
        if (typeof pinnedDigest !== 'string' || !digest.test(pinnedDigest)) throw new Error('Missing expected digest.');
        const path = realpathSync(resolve(workspace, directory));
        const raw = readBoundedFile(resolve(path, 'index.json'), maximumCdnIndexBytes);
        if (createHash('sha256').update(raw).digest('hex') !== pinnedDigest) throw new Error('Index digest mismatch.');
        publication = JSON.parse(raw);
        if (!isRecord(publication) || publication.schema_version !== 1 || !Array.isArray(publication.assets)) throw new Error('Invalid CDN index.');
        environment.CELESTIA_CDN_PUBLICATION_DIRECTORY = path;
        environment.CELESTIA_CDN_INDEX_SHA256 = pinnedDigest;
    } catch {
        throw new Error('Stage a CDN publication with an independently pinned CELESTIA_CDN_INDEX_SHA256 before applying this plan.');
    }
    return publication;
}

function storageCdnLayer(settings) {
    const parameters = localBindings.get('storage-api').parameters;
    const read = (binding) => {
        const value = settings[binding.environment] ?? binding.default;
        if (!validParameterValue(value, binding)) throw new Error('Select a valid Storage CDN environment and deployment.');
        return value;
    };
    return { environment: read(parameters.STORAGE_CDN_ENVIRONMENT), deployment: read(parameters.STORAGE_CDN_DEPLOYMENT) };
}

function publicStorageReference(reference, application) {
    if (typeof reference !== 'string') return false;
    const prefix = ['cdn:Public/', `cdn:Public:Application/${application}/`].find((entry) => reference.startsWith(entry));
    if (!prefix) return false;
    const path = reference.slice(prefix.length);
    return path.length <= 240 && path.split('/').every((segment) => /^[A-Za-z0-9_-]/u.test(segment) && !/[^A-Za-z0-9._-]/u.test(segment));
}

function verifiedStorageDefinitions(workspace, settings, publication, layer) {
    try {
        const filename = resolve(workspace, settings.CELESTIA_STORAGE_ITEM_DEFINITIONS_FILE ?? '.runtime/storage-item-definitions.json');
        const manifest = JSON.parse(readBoundedFile(filename, maximumPlanBytes));
        if (!isRecord(manifest) || Object.keys(manifest).length !== 2 || manifest.schema_version !== 1
            || !Array.isArray(manifest.definitions) || !manifest.definitions.length || manifest.definitions.length > 1024) {
            throw new Error('Invalid definitions.');
        }
        const publicAssets = new Set(publication.assets.filter((asset) => isRecord(asset) && asset.environment === layer.environment
            && asset.deployment === layer.deployment && asset.content_type === 'application/json')
            .map((asset) => JSON.stringify([asset.reference, asset.version, asset.sha256])));
        const entries = new Set();
        for (const record of manifest.definitions) {
            const valid = isRecord(record) && Object.keys(record).length === 5
                && typeof record.application_id === 'string' && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(record.application_id)
                && typeof record.item_id === 'string' && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(record.item_id)
                && publicStorageReference(record.reference, record.application_id)
                && typeof record.version === 'string' && typeof record.sha256 === 'string' && digest.test(record.sha256)
                && publicAssets.has(JSON.stringify([record.reference, record.version, record.sha256]));
            if (!valid) throw new Error('Missing immutable CDN item definition.');
            const key = record.application_id + '/' + record.item_id;
            if (entries.has(key)) throw new Error('Duplicate item definition.');
            entries.add(key);
        }
        return realpathSync(filename);
    } catch {
        throw new Error('Stage Storage item definitions matching exact public assets in the pinned CDN publication before applying this plan.');
    }
}

export function stagedEnvironment(services, settings = process.env, workspace = root) {
    const environment = {};
    const files = deploymentOverlays(services, settings);
    for (const [active, variable, names] of [
        [files.some(f => f.endsWith('-valve.compose.yaml')), 'CELESTIA_VALVE_DIRECTORY', ['cluster.json']],
        [files.includes('deploy/gateway-mesh-control.compose.yaml'), 'CELESTIA_CONTROL_IDENTITY', ['ca.pem', 'client.pem', 'client-key.pem']],
    ]) {
        if (!active) continue;
        const path = resolve(workspace, settings[variable]);
        const mode = process.platform === 'win32' ? 0 : 0o077;
        const dir = lstatSync(path);
        if (!dir.isDirectory() || (dir.mode & mode)) throw new Error('Expected private directory for ' + variable);
        for (const name of names) {
            const f = lstatSync(resolve(path,name));
            if (!f.isFile() || !f.size || f.size > 65536 || (f.mode & mode))
                throw new Error('Expected private regular file ' + name + ' for ' + variable);
        }
        environment[variable] = realpathSync(path);
    }
    if (files.includes('deploy/gateway-workload.compose.yaml')) {
        const path = resolve(workspace, settings.CELESTIA_GATEWAY_WORKLOAD_DIRECTORY);
        const dir = lstatSync(path);
        const config = lstatSync(resolve(path, 'config.json'));
        if (!dir.isDirectory() || !config.isFile() || !config.size || config.size > 8192
            || (process.platform !== 'win32' && ((dir.mode | config.mode) & 0o077))) {
            throw new Error('Expected a private gateway workload directory and config.json.');
        }
        environment.CELESTIA_GATEWAY_WORKLOAD_DIRECTORY = realpathSync(path);
        environment.GATEWAY_WORKLOAD_CLUSTER = settings.GATEWAY_WORKLOAD_CLUSTER;
        environment.GATEWAY_SHARD = settings.GATEWAY_SHARD;
        environment.GATEWAY_ROLE = 'shared';
    }
    if (files.includes('deploy/gateway-mesh.compose.yaml')) {
        const value = settings.GATEWAY_PRIMARY_CATALOG_URL;
        const url = URL.canParse(value) && new URL(value);
        if (!url || url.protocol !== 'https:' || url.port === '0' || value !== url.origin + '/catalog'
            || !settings.CELESTIA_GATEWAY_CA_BUNDLE) {
            throw new Error('Provide the private HTTPS MeshCore catalog and its trusted Gateway CA bundle.');
        }
        environment.GATEWAY_PRIMARY_CATALOG_URL = value;
        environment.CELESTIA_GATEWAY_CA_BUNDLE = settings.CELESTIA_GATEWAY_CA_BUNDLE;
    }
    for (const [id, { release }] of overlayBindings) {
        if (services.includes(id)) {
            environment[release.environment] = stagedLinuxRelease(workspace, settings[release.environment] ?? release.directory, id);
        }
    }
    if (services.includes('cdn')) {
        const cdn = localBindings.get('cdn').release;
        environment[cdn.environment] = stagedLinuxRelease(workspace, settings[cdn.environment] ?? cdn.directory, 'CDN');
        const publication = cdnPublication(workspace, settings, environment);
        if (services.includes('storage-api')) {
            const storage = localBindings.get('storage-api').release;
            environment[storage.environment] = stagedLinuxRelease(workspace, storageRelease(workspace, settings), 'Storage');
            const layer = storageCdnLayer(settings);
            environment.CELESTIA_STORAGE_ITEM_DEFINITIONS_FILE = verifiedStorageDefinitions(workspace, settings, publication, layer);
            environment.CELESTIA_STORAGE_CDN_ENVIRONMENT = layer.environment;
            environment.CELESTIA_STORAGE_CDN_DEPLOYMENT = layer.deployment;
        }
    } else if (services.includes('storage-api')) {
        throw new Error('Storage requires the pinned local CDN publication.');
    }
    if (services.includes('wireguard')) {
        try {
            const directory = realpathSync(resolve(workspace, settings.WIREGUARD_CONFIGURATION_DIRECTORY ?? '.runtime/wireguard'));
            const configuration = lstatSync(resolve(directory, 'wg0.conf'));
            if (!configuration.isFile() || configuration.size < 1 || configuration.size > 64 * 1024
                || (process.platform !== 'win32' && (configuration.mode & 0o777) !== 0o600)) {
                throw new Error('Invalid private WireGuard file.');
            }
            environment.WIREGUARD_CONFIGURATION_DIRECTORY = directory;
        } catch {
            throw new Error('Stage an approved KeyForge-prepared WireGuard profile with a private wg0.conf of mode 0600 before applying this plan.');
        }
    }
    return environment;
}

function docker(extra, profiles = [], environment = {}, overlays = [], input) {
    localDocker ??= selectLocalDocker(root);
    if (extra[0] === 'up') {
        for (const [service, file] of localDocker.protectedOverlays) {
            if (extra.includes(service) && !overlays.includes('deploy/' + file))
                throw new Error('Reapply the protected overlay ' + file + ' before updating ' + service + '.');
        }
    }
    const args = [...localDocker.prefix, 'compose', '-p', project, '--project-directory', root, '--env-file', resolve(root, '.runtime/compose.env')];
    for (const file of ['compose.yaml', 'deploy/datastores.compose.yaml', 'deploy/network.compose.yaml', 'deploy/auth.compose.yaml',
        'deploy/gateway-runtime.compose.yaml', 'deploy/storage.compose.yaml', 'deploy/document-center.compose.yaml', ...overlays]) args.push('-f', resolve(assets, file));
    for (const profile of profiles) args.push('--profile', profile);
    const result = spawnSync('docker', [...args, ...extra], {
        cwd: root,
        stdio: [input === undefined ? 'inherit' : 'pipe', 'inherit', 'inherit'],
        input,
        timeout: input === undefined ? 600_000 : 40_000,
        shell: false,
        env: { ...localDocker.env, CELESTIA_EXTENSIONS_DIRECTORY: extensions, ...environment, CELESTIA_INFRASTRUCTURE_ASSETS: assets },
    });
    if (result.error) throw result.error;
    return result.status ?? 1;
}

function developmentSelected() {
    return existsSync(portalSandbox) && readFileSync(portalSandbox, 'utf8').trim() === 'development';
}

function developmentStorageSettings(settings) {
    const filename = resolve(root, '.runtime/cdn-dev-publication.env');
    const saved = existsSync(filename) ? parseEnv(readBoundedFile(filename, 4096).toString('utf8')) : {};
    return {
        ...settings,
        CELESTIA_CDN_PUBLICATION_DIRECTORY: settings.CELESTIA_CDN_PUBLICATION_DIRECTORY
            ?? saved.CELESTIA_CDN_PUBLICATION_DIRECTORY ?? '.runtime/cdn-dev-publication',
        CELESTIA_CDN_INDEX_SHA256: settings.CELESTIA_CDN_INDEX_SHA256 ?? saved.CELESTIA_CDN_INDEX_SHA256,
        CELESTIA_CDN_RELEASE_DIRECTORY: settings.CELESTIA_CDN_RELEASE_DIRECTORY ?? saved.CELESTIA_CDN_RELEASE_DIRECTORY,
        CELESTIA_STORAGE_CDN_ENVIRONMENT: 'development',
        CELESTIA_STORAGE_CDN_DEPLOYMENT: 'testing',
    };
}

function gatewayRelease() {
    return process.env.CELESTIA_GATEWAY_RELEASE_DIRECTORY
        ?? ['.runtime/celestia-gateway-websites-shipping', '.runtime/celestia-gateway-provider-documents-shipping', '.runtime/celestia-gateway-minimum-catalog-shipping', recoveryGatewayShippingDirectory,
            catalogGatewayShippingDirectory, instanceGatewayShippingDirectory, '.runtime/celestia-gateway-shipping']
            .find((directory) => existsSync(resolve(root, directory, 'bin/CelestiaNova')))
        ?? '.runtime/celestia-gateway-shipping';
}

function developmentCatalogSettings() {
    if (process.env.CELESTIA_CDN_CATALOG_DIRECTORY) return {};
    const cdnReleases = process.env.CELESTIA_CDN_RELEASE_DIRECTORY
        ? [process.env.CELESTIA_CDN_RELEASE_DIRECTORY]
        : ['.runtime/celestia-cdn-browser-shipping', '.runtime/celestia-cdn-assets-shipping', '.runtime/celestia-cdn-shipping'];
    const descriptorDirectory = cdnReleases.map((directory) => resolve(root, directory, 'Extensions', 'Services', 'NovaServices', 'NovaCDNService'))
        .find((directory) => existsSync(resolve(directory, 'NovaCDNService.json')));
    return descriptorDirectory ? { CELESTIA_CDN_CATALOG_DIRECTORY: descriptorDirectory } : {};
}

function developmentStatusSettings() {
    const directory = resolve(root, '.runtime', 'novaverse-nova-id-dev');
    const token = resolve(directory, 'status-reporter-token');
    const redis = resolve(directory, 'status-redis-password');
    if (!existsSync(token) || !existsSync(redis)) return {};
    for (const file of [token, redis]) {
        if (!/^[a-f0-9]{64}\n?$/u.test(readBoundedFile(file, 65).toString('ascii'))) {
            throw new Error('The isolated Novaverse status credential is invalid.');
        }
    }
    return { CELESTIA_DEV_AUTH_STATUS_TOKEN_FILE: token, CELESTIA_DEV_STATUS_REDIS_PASSWORD_FILE: redis };
}

export function developmentAccountSettings(workspace = root) {
    const clients = new Set();
    for (const [directory, label] of [
        ['novaverse-nova-id-dev', 'Novaverse Dev'],
        ['portal-nova-id', 'Developer Portal'],
    ]) {
        const file = resolve(workspace, '.runtime', directory, 'client-id');
        if (!existsSync(file)) continue;
        const clientId = readBoundedFile(file, 64).toString('utf8').trim();
        if (!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/u.test(clientId)) {
            throw new Error('The ' + label + ' OAuth client identifier is invalid.');
        }
        clients.add(clientId);
    }
    if (!clients.size) return {};
    return {
        AUTH_ACCOUNT_SETTINGS_CLIENT_IDS: [...clients].join(','),
        AUTH_ACCOUNT_SETTINGS_TOTP_ENROLLMENT_ENABLED: 'true',
    };
}

function checkHostedProviders(environment) {
    return docker(['exec', '-T', '--user', '82:82', 'auth-api', 'php'], [], environment, providerOverlays,
        readFileSync(resolve(extensions, 'Services/NovaServices/NovaAuthenticationProviderService/Content/InfrastructureBoot/provider-readiness.php')));
}

function developmentRegistrySettings() {
    const environment = {};
    const overlays = [];
    const directory = resolve(root, '.runtime', 'registry-cdn');
    const objectDirectory = resolve(directory, 'objects');
    const readerToken = resolve(directory, 'cdn-reader.token');
    const release = resolve(root, '.runtime', 'celestia-cdn-registry-shipping');
    if (existsSync(readerToken) && existsSync(objectDirectory) && existsSync(resolve(release, 'bin/CelestiaNova'))) {
        if (!/^[A-Za-z0-9_-]{43}\n?$/u.test(readBoundedFile(readerToken, 45).toString('ascii'))) {
            throw new Error('The isolated registry CDN credential is invalid.');
        }
        environment.REGISTRY_CDN_OBJECT_DIRECTORY = objectDirectory;
        environment.REGISTRY_CDN_TOKEN_FILE = readerToken;
        environment.CELESTIA_CDN_RELEASE_DIRECTORY = process.env.CELESTIA_CDN_RELEASE_DIRECTORY ?? release;
        overlays.push('deploy/registry-cdn.compose.yaml');
    }
    const services = [];
    const enrolled = resolve(root, '.runtime', 'registry-keyforge-dev');
    const instanceFile = resolve(enrolled, 'instance-id');
    if (!process.env.REGISTRY_WORKLOAD_IDENTITY_DIRECTORY && existsSync(instanceFile) && existsSync(resolve(enrolled, 'enrollment'))) {
        const instance = readBoundedFile(instanceFile, 128).toString('utf8').trim();
        if (!/^dev-registry-[a-f0-9]{32}$/u.test(instance)) throw new Error('The isolated registry workload identifier is invalid.');
        Object.assign(environment, {
            REGISTRY_KEYFORGE_ORIGIN: 'http://keyforge:8070',
            REGISTRY_KEYFORGE_SHARD: 'infra.package-registry',
            REGISTRY_KEYFORGE_INSTANCE: instance,
            REGISTRY_WORKLOAD_IDENTITY_DIRECTORY: resolve(enrolled, 'identity'),
            REGISTRY_WORKLOAD_LEASE_DIRECTORY: resolve(enrolled, 'lease'),
            REGISTRY_WORKLOAD_ENROLLMENT_FILE: resolve(enrolled, 'enrollment'),
        });
    }
    if (process.env.REGISTRY_WORKLOAD_IDENTITY_DIRECTORY || environment.REGISTRY_WORKLOAD_IDENTITY_DIRECTORY) {
        overlays.push('deploy/registry-keyforge.compose.yaml');
        if (process.env.REGISTRY_WORKLOAD_ENROLLMENT_FILE || environment.REGISTRY_WORKLOAD_ENROLLMENT_FILE) {
            overlays.push('deploy/registry-workload.compose.yaml');
            services.push('registry-workload');
        }
    }
    return { environment, overlays, services };
}

// Reject broken identity material before claiming a Docker workspace or
// preparing application secrets. The native client independently checks trust.
export function checkDevelopmentIdentity(workspace) {
    const directory = resolve(workspace, '.runtime/dev-client-tls');
    const keyFile = resolve(directory, 'localhost-key.pem');
    const certFile = resolve(directory, 'localhost-chain.pem');
    try {
        if (!lstatSync(directory).isDirectory()) throw new Error();
        const keyInfo = lstatSync(keyFile);
        if (!keyInfo.isFile() || keyInfo.nlink !== 1 || (process.platform !== 'win32' && (keyInfo.mode & 0o077)))
            throw new Error();
        const leaf = new X509Certificate(readBoundedFile(certFile, 64 * 1024));
        const secret = readBoundedFile(keyFile, 16 * 1024);
        try {
            const now = Date.now();
            if (leaf.ca || !leaf.checkHost('localhost', { subject: 'never', wildcards: false }) ||
                now < Date.parse(leaf.validFrom) || now >= Date.parse(leaf.validTo) ||
                !leaf.checkPrivateKey(createPrivateKey(secret))) throw new Error();
        } finally {
            secret.fill(0);
        }
    } catch {
        throw new Error('Stage the current localhost TLS leaf and chain, plus its private key (0600), in .runtime/dev-client-tls.');
    }
}

export function developmentClientOverlays(workspace, settings) {
    // The portal is the default approver. A separate Novaverse development
    // client may approve only after explicit opt-in by the local operator.
    const files = [];
    if (settings.CELESTIA_DEV_NOVAVERSE_APPROVAL === '1') {
        const path = resolve(workspace, '.runtime/novaverse-nova-id-dev/client-id');
        if (!existsSync(path) || !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/iu.test(
            readBoundedFile(path, 64).toString('utf8').trim()))
            throw new Error('Stage a valid Novaverse development client ID before enabling device approval.');
        files.push('deploy/dev-native-login.compose.yaml');
    }
    // Apply the fixed loopback verification origin last.
    files.push('deploy/dev-client.compose.yaml');
    return files;
}

function applyDevelopment(planned = null) {
    if (planned) checkDevelopmentIdentity(root);
    const clientOverlays = planned ? developmentClientOverlays(root, process.env) : [];
    const environment = {
        CELESTIA_RELEASE_DIRECTORY: process.env.CELESTIA_RELEASE_DIRECTORY
            ?? developmentPrimaryDirectories.find((directory) => existsSync(resolve(root, directory, 'bin/CelestiaNova')))
            ?? developmentPrimaryDirectories[0],
        CELESTIA_GATEWAY_RELEASE_DIRECTORY: gatewayRelease(),
    };
    for (const directory of Object.values(environment)) {
        if (!existsSync(resolve(root, directory, 'bin/CelestiaNova'))) {
            throw new Error('Stage the native dev Primary and Gateway Shipping bundles before starting the Dev Sandbox.');
        }
    }
    localDocker = selectLocalDocker(root, { claim: true });
    prepareRuntime();
    for (const script of ['prepare-authentication-providers.mjs', 'prepare-dev-nova-id.mjs']) {
        const result = spawnSync(process.execPath, [resolve(assets, 'scripts', script), root], { cwd: root, stdio: 'inherit', shell: false, timeout: 60_000 });
        if (result.error) throw result.error;
        if (result.status !== 0) return result.status ?? 1;
    }
    const includeStorage = planned ? planned.services.includes('storage-api') : localDocker.services.has('storage-api');
    const includeCdn = includeStorage || !!planned?.services.includes('cdn');
    const staged = includeCdn ? stagedEnvironment(includeStorage ? ['cdn', 'storage-api'] : ['cdn'], developmentStorageSettings(process.env)) : {};
    const storage = includeStorage ? prepareStorageDashboard(root, staged.CELESTIA_STORAGE_RELEASE_DIRECTORY) : {};
    const statusSettings = developmentStatusSettings();
    const registry = developmentRegistrySettings();
    const localWebsiteInventory = resolve(root, '.runtime', 'website-inventory.json');
    if (!process.env.CELESTIA_INSTANCE_INVENTORY_FILE && existsSync(localWebsiteInventory)) {
        environment.CELESTIA_INSTANCE_INVENTORY_FILE = localWebsiteInventory;
    }
    const composeEnvironment = { ...environment, ...planned?.environment, ...developmentCatalogSettings(), ...developmentAccountSettings(),
        ...staged, ...storage, ...statusSettings, ...registry.environment,
        ...(environment.CELESTIA_INSTANCE_INVENTORY_FILE ? { CELESTIA_INSTANCE_INVENTORY_FILE: environment.CELESTIA_INSTANCE_INVENTORY_FILE } : {}),
        REGISTRY_ISOLATED_DEV: 'true',
        REGISTRY_INSTALL_ORIGIN: process.env.REGISTRY_INSTALL_ORIGIN ?? ('http://127.0.0.1:' + (process.env.INFRA_REGISTRY_CONTROL_PORT ?? '18076')) };
    const status = docker(['up', '-d', '--build', '--wait', '--wait-timeout', '180',
        ...defaultBindings.flatMap((binding) => binding.services), 'celestia-primary', 'provider-host', 'mailpit', 'registry-controller',
        ...registry.services, ...(includeStorage ? ['storage-api'] : []), ...(includeCdn ? ['cdn'] : []),
        ...(planned ? ['dev-client'] : [])],
        includeCdn ? ['native', 'packages', 'providers', 'storage'] : ['native', 'packages', 'providers'],
        composeEnvironment, [...providerOverlays, ...clientOverlays, ...(includeStorage ? [storageCatalogOverlay] : []), ...registry.overlays,
            ...(statusSettings.CELESTIA_DEV_AUTH_STATUS_TOKEN_FILE ? [devStatusOverlay] : [])]);
    if (status !== 0) return status;

    const readiness = checkHostedProviders(composeEnvironment);
    if (readiness === 0) {
        const marker = resolve(root, '.runtime/dev-client-approval');
        if (planned) writeFileSync(marker, 'local\n', { mode: 0o600, flush: true });
        else rmSync(marker, { force: true });
        writeFileSync(portalSandbox, 'development\n', { mode: 0o600 });
    }
    return readiness;
}

// The bundled development catalog removes the need to have a live Gateway
// before planning the first local installation. Its digest covers bindings too.
export function developmentCatalog() {
    const ids = [...localBindings].filter(([id,b]) => b.default || ['celestia','cdn','storage-api'].includes(id));
    const data = {
        offerings: ids.map(([id,b]) => ({id, availability:'local', requires:b.requires ?? []})),
        minimum_groups: ids.filter(([id,b]) => b.default || id==='celestia').map(([id]) => ({label:id,options:[id]})),
    };
    return {base_url:'https://localhost:8443', schema_version:2, data,
        fingerprint:createHash('sha256').update(JSON.stringify({version:2,ids,data})).digest('hex')};
}

export function createPlan(catalog, selection='') {
    if (catalog.schema_version !== 2 || !catalog.data?.minimum_groups?.length || selection.length>4096)
        throw new Error('Choose a version 2 catalog and a bounded offering list.');
    const offers = new Map(catalog.data.offerings.map(o => [o.id,o]));
    const placements = new Map();
    const selected = new Set();
    function include(id) {
        if (selected.has(id)) return;
        const offer = offers.get(id);
        if (!offer) throw new Error('Unknown offering in plan.');
        selected.add(id);
        for (const dep of offer.requires) include(dep);
    }
    for (const entry of selection ? selection.split(',') : []) {
        const parts = entry.trim().split('@');
        const [id,target='local',install='container'] = parts;
        if (![1,3].includes(parts.length) || placements.has(id) || !isCanonicalDestination(target)
            || !['native','container'].includes(install)) throw new Error('Use distinct IDs or id@target@native.');
        placements.set(id,{target,install});
        include(id);
    }
    for (const group of catalog.data.minimum_groups) {
        if (!group.options.some(id=>selected.has(id))) include(group.options[0]);
    }
    const nodes = [...offers.keys()].filter(id=>selected.has(id)).map(id=>({
        id, ...(placements.get(id) ?? {target:'local',install:'container'}),
    }));
    const edges = nodes.flatMap(({id})=>offers.get(id).requires.map(to=>({from:id,to})));
    const {base_url,fingerprint} = catalog;
    return validatePlan({version:2,catalog:{base_url,fingerprint},nodes,edges},describeParameters,catalog);
}

export function savePlan(filename,plan) {
    if (!isAbsolute(filename) || !filename.endsWith('.infraboot')) throw new Error('Use an absolute .infraboot path.');
    const content = JSON.stringify(plan,null,2)+'\n';
    if (Buffer.byteLength(content)>maximumPlanBytes) throw new Error('Plan is too large.');
    // Exclusive create prevents clobbering a previously reviewed plan or a symlink.
    writeFileSync(filename,content,{flag:'wx',mode:0o600});
}

export async function currentPlanCatalog(plan, operatorBase, load = discoverCatalog) {
    if (plan.version !== 2) return undefined;
    const pin = catalogPin(plan);
    if (operatorBase === 'owner') return ownerCatalog();
    if (operatorBase === 'local') return developmentCatalog();
    const selected = normalizeCatalogBase(operatorBase ?? process.env.INFRA_CATALOG_BASE_URL ?? defaultCatalogBase);
    if (pin.base_url !== selected) {
        throw new Error('The plan uses a different catalog origin. Select that origin explicitly before validating or applying it.');
    }
    return load(selected);
}

// This private, local-only action is used by both the GUI and the setup
// launcher. Keep diagnostics short and never relay raw exceptions to the UI.
function checkOwnerFile(filename, summary) {
    let plan;
    try {
        plan = JSON.parse(readBoundedFile(filename, maximumPlanBytes).toString('utf8'));
    } catch {
        throw new OwnerIssue('Check file permissions, JSON and the 256 KiB size limit.');
    }
    const catalog = ownerCatalog();
    if (plan?.version !== 2 || plan.catalog?.base_url !== catalog.base_url ||
            plan.catalog?.fingerprint !== catalog.fingerprint) {
        throw new OwnerIssue('Catalog mismatch. Import the current Ubuntu example in a new private workspace.');
    }
    // Reject unexpected node fields before generic validation can invoke
    // a parameter provider. A source may never select an executable.
    if (!Array.isArray(plan.nodes) || plan.nodes.some(n => !isRecord(n) || Object.hasOwn(n, 'configuration'))) {
        throw new OwnerIssue('Restore the Ubuntu service list. No custom configuration fields are supported.');
    }
    const before = summary && structuredClone(plan);
    validatePlan(plan, undefined, catalog);
    const pending = validateOwner(plan);
    if (summary) {
        // Only catalog defaults applied to empty fields and fixed missing-field names.
        const defaults = {};
        for (const [i,node] of plan.nodes.entries()) {
            for (const [key,value] of Object.entries(node.source ?? {})) {
                if (before.nodes[i].source[key] === '' && value !== '') (defaults[node.id] ??= {})[key] = value;
            }
        }
        console.log(JSON.stringify({defaults,pending}));
        return;
    }
    const next = pending.length
        ? 'Missing ' + pending.slice(0, 4).join(', ') + (pending.length > 4 ? ' and ' + (pending.length-4) + ' more' : '') +
            '. Edit services or disable unused apps. F3 pins Git commits.'
        : 'No missing source fields. Check deployment files next.';
    console.log('Plan validated. ' + plan.nodes.length + ' services, ' + plan.edges.length + ' dependencies. ' + next);
}

// Fullscreen Canvas renders its own summary after the child exits. Keep
// stdout and stderr intact for all ordinary command-line invocations.
const canvasAction = ['create', 'validate'].find(name => process.argv[3] === 'canvas-' + name);
async function main() {
    requireWorkspace();
    const [requested, argument, operatorBase, offeringId, ...extra] = process.argv.slice(3);
    const action = canvasAction ?? requested;
    if (action === 'owner-check') {
        try {
            if (!argument || !isAbsolute(argument) || operatorBase !== 'owner' || ![undefined,'profile-summary'].includes(offeringId) || extra.length) {
                throw new OwnerIssue('Choose an absolute plan path and trusted catalog owner.');
            }
            checkOwnerFile(argument, offeringId === 'profile-summary');
            return 0;
        } catch (error) {
            console.log('Plan rejected. ' + (error instanceof OwnerIssue ? error.message :
                'Check the Ubuntu service list, required connections and target against the bundled example.'));
            return 1;
        }
    }
    if (action === 'describe-parameters') {
        console.log('\nCELESTIA_INFRASTRUCTURE_PARAMETERS ' + JSON.stringify(describeParameters(argument)));
        return 0;
    }
    if (action === 'create') {
        if (!argument || !operatorBase || extra.length) throw new Error('Specify an output plan and an independent catalog.');
        const owner = operatorBase === 'owner';
        if (owner && offeringId) throw new Error('The owner preset includes its own placements.');
        const catalog = owner ? ownerCatalog() : operatorBase === 'local' ? developmentCatalog() : await discoverCatalog(operatorBase);
        const plan = owner ? validatePlan(ownerPlan(),undefined,catalog) : createPlan(catalog,offeringId);
        savePlan(argument,plan);
        if (!canvasAction) console.log('InfrastructureBoot plan saved. Selected services',plan.nodes.map(n=>n.id).join(', '));
        return 0;
    }
    if (action === 'bootstrap') {
        prepareRuntime();
        return 0;
    }
    if (action === 'apply-dev') return applyDevelopment();
    if (action === 'migrate-binds') {
        if (!developmentSelected()) throw new Error('Select the existing Development sandbox before migrating its container bindings.');
        localDocker = selectLocalDocker(root, { claim: true });
        const roles = ['gateway', 'gateway-runtime', 'celestia-primary', 'provider-host', 'storage-api']
            .filter(role => localDocker.services.has(role));
        if (!roles.length) throw new Error('The selected operator workspace has no existing Dev containers to migrate.');
        const storage = roles.includes('storage-api') ? preparedStorageDashboard(root, storageRelease(root, process.env)) : {};
        const environment = { ...developmentCatalogSettings(), ...storage };
        const overlays = storage.CELESTIA_STORAGE_APPLICATION_UUID ? [...providerOverlays, storageCatalogOverlay] : providerOverlays;
        const status = docker(['up', '-d', '--no-deps', '--no-build', '--force-recreate', '--wait', '--wait-timeout', '120', ...roles],
            ['native', 'providers', 'storage'], environment, overlays);
        if (status !== 0 || !roles.includes('provider-host')) return status;
        return checkHostedProviders(environment);
    }
    if (action === 'validate' || action === 'apply' || action === 'stage-remote') {
        if (!argument || !operatorBase) throw new Error('Provide the plan and an independently selected API origin.');
        if (extra.length || (action === 'stage-remote' ? !offeringId : offeringId !== undefined)) {
            throw new Error('Select exactly one offering for remote Shipping staging.');
        }
        let plan;
        let planBytes;
        try {
            planBytes = readBoundedFile(argument, maximumPlanBytes);
            plan = JSON.parse(planBytes.toString('utf8'));
        }
        catch { throw new Error('Could not read a valid .infraboot plan.'); }
        if (!isRecord(plan) || plan.version !== 2) throw new Error('Use a version 2 catalog-pinned infrastructure plan.');
        const catalog = await currentPlanCatalog(plan, operatorBase);
        if (operatorBase === 'owner') {
            validatePlan(plan, describeParameters, catalog);
            const pending = validateOwner(plan,action !== 'validate');
            if (action === 'validate') {
                if (!canvasAction) console.log('Owner plan structure valid.',pending.length ? 'Missing '+pending.join(', ') : 'Check the deployment workspace next.');
                return 0;
            }
            if (action !== 'apply') throw new Error('Use owner apply for the single Ubuntu server.');
            const child = spawnSync('python3',['-B',resolve(assets,'scripts/owner.py'),'deploy',root],{
                input:planBytes,stdio:['pipe','inherit','inherit'],env:process.env,
            });
            return child.status ?? 1;
        }
        if (action === 'validate') {
            validatePlan(plan, describeParameters, catalog);
            if (!canvasAction) console.log('InfrastructureBoot plan validated.');
            return 0;
        }
        if (action === 'stage-remote') {
            validatePlan(plan, describeParameters, catalog);
            const result = stageRemoteShipping(plan, planBytes, root, offeringId);
            console.log(`Verified Celestia Shipping bundle staged for ${result.role} on ${result.host}.`);
            return 0;
        }
        const development = developmentSelected();
        const { services, profiles, environment } = localArguments(plan, describeParameters, catalog);
        if (operatorBase === 'local') {
            if (plan.nodes.some(n => n.configuration)) throw new Error('Local Dev uses the installed application defaults.');
            return applyDevelopment({ services, profiles });
        }
        const includeStorageDashboard = development && services.includes('storage-api');
        const settings = { ...process.env, ...environment };
        const staged = stagedEnvironment(services, includeStorageDashboard ? developmentStorageSettings(settings) : settings);
        if (services.includes('keyforge')) {
            staged.CELESTIA_KEYFORGE_RELEASE_DIRECTORY = stagedLinuxRelease(root, releaseDirectory(root, 'keyforge'), 'KeyForge');
        }
        if (services.includes('gateway-runtime')) {
            staged.CELESTIA_GATEWAY_RELEASE_DIRECTORY = stagedLinuxRelease(root, gatewayRelease(), 'Gateway');
        }
        if (services.includes('celestia-primary')) {
            staged.CELESTIA_RELEASE_DIRECTORY = stagedLinuxRelease(root, nativeRelease().directory, 'Primary');
        }
        localDocker = selectLocalDocker(root, { claim: true });
        prepareRuntime();
        const storage = includeStorageDashboard ? prepareStorageDashboard(root, staged.CELESTIA_STORAGE_RELEASE_DIRECTORY) : {};
        const statusSettings = development ? developmentStatusSettings() : {};
        const overlays = development ? [...providerOverlays, ...(includeStorageDashboard ? [storageCatalogOverlay] : []),
            ...(statusSettings.CELESTIA_DEV_AUTH_STATUS_TOKEN_FILE ? [devStatusOverlay] : [])] : [];
        overlays.push(...deploymentOverlays(services, settings));
        return docker(['up', '-d', '--build', '--wait', '--wait-timeout', '180', ...services], profiles,
            { ...environment, ...staged, ...(development ? { ...developmentCatalogSettings(), ...developmentAccountSettings() } : {}), ...storage, ...statusSettings }, overlays);
    }
    if (!['status', 'stop', 'check', 'smoke'].includes(action ?? '')) {
        throw new Error('Use describe-parameters, create, validate, apply, stage-remote, apply-dev, migrate-binds, status, stop, check or smoke.');
    }
    localDocker = selectLocalDocker(root);
    const overlays = developmentSelected() ? [...providerOverlays] : [];
    if (localDocker.services.has('dev-client')) overlays.push('deploy/dev-client.compose.yaml');
    const profiles = developmentSelected() ? ['storage', 'providers', 'native'] : ['storage'];
    if (action === 'status') return docker(['ps', '--all'], [...profiles, 'document-center'], {}, overlays);
    if (action === 'stop') return docker(['stop'], [...new Set([...supportedProfiles, ...profiles, 'document-center'])], {}, overlays);
    if (action === 'check') return docker(['config', '--quiet'], profiles, developmentCatalogSettings(), overlays);
    const expectation = developmentSelected() ? 'demo' : 'private';
    return docker(['run', '--rm', '--no-deps', '-e', 'INFRA_SMOKE_ACCESS=' + expectation, 'workload-smoke'], ['test']);
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
    try {
        process.exitCode = await main();
    } catch (error) {
        if (!canvasAction) console.error(error.message);
        process.exitCode = 1;
    }
}
