import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';

export const defaultCatalogBase = 'http://127.0.0.1:18080';
const catalogPath = '/infrastructure/v1/catalog';
const maximumResponseBytes = 64 * 1024;
const catalogTimeoutMs = 6500;
const loopback = new Set(['127.0.0.1', 'localhost', '[::1]']);
const identifier = /^[a-z](?:[a-z0-9-]{0,46}[a-z0-9])?$/;
const controls = /[\p{Cc}\p{Cf}]/u;

export function normalizeCatalogBase(input) {
    const invalid = () => new Error('Enter the HTTPS origin of the base API, or use loopback HTTP for Dev.');
    if (typeof input !== 'string' || input.length > 2048 || controls.test(input)) throw invalid();
    const value = input.trim();
    if (!/^https?:\/\/[^/\s\\?#]+\/?$/i.test(value)) throw invalid();
    let url;
    try { url = new URL(value); }
    catch { throw invalid(); }
    if (url.username || url.password || url.pathname !== '/' || url.search || url.hash ||
        (url.protocol !== 'https:' && !(url.protocol === 'http:' && loopback.has(url.hostname)))) throw invalid();
    return url.origin;
}

const record = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const exactKeys = (value, keys) => record(value) && Object.keys(value).length === keys.length &&
    keys.every(key => Object.hasOwn(value, key));
const text = (value, maximum, empty = false) => typeof value === 'string' && Buffer.byteLength(value, 'utf8') <= maximum &&
    (empty ? value === value.trim() : value.trim().length > 0 && value === value.trim()) && !controls.test(value);

function normalizeDocument(document) {
    const invalid = () => new Error('The base API returned an invalid infrastructure catalog.');
    if (!exactKeys(document, ['schema_version', 'data']) || ![1, 2].includes(document.schema_version)) throw invalid();
    const hasMinimum = document.schema_version === 2;
    const keys = hasMinimum ? ['rings', 'offerings', 'minimum_groups'] : ['rings', 'offerings'];
    if (!exactKeys(document.data, keys)) throw invalid();
    const { rings, offerings } = document.data;
    if (!Array.isArray(rings) || rings.length < 1 || rings.length > 8 ||
        !Array.isArray(offerings) || offerings.length > 32) throw invalid();

    const ringIndices = new Set();
    const orderedRings = rings.map(ring => {
        if (!exactKeys(ring, ['index', 'label']) || !Number.isInteger(ring.index) ||
            ring.index < 0 || ring.index >= rings.length || ringIndices.has(ring.index) ||
            !text(ring.label, 96)) throw invalid();
        ringIndices.add(ring.index);
        return { index: ring.index, label: ring.label };
    }).sort((left, right) => left.index - right.index);

    const offers = new Map();
    for (const offering of offerings) {
        if (!exactKeys(offering, ['id', 'label', 'description', 'ring', 'availability', 'requires']) ||
            typeof offering.id !== 'string' || !identifier.test(offering.id) || offers.has(offering.id) ||
            !text(offering.label, 96) || !text(offering.description, 384) || !ringIndices.has(offering.ring) ||
            !['local', 'planning'].includes(offering.availability) || !Array.isArray(offering.requires) ||
            offering.requires.length > 31 || new Set(offering.requires).size !== offering.requires.length ||
            offering.requires.some(dependency => typeof dependency !== 'string' || !identifier.test(dependency))) {
            throw invalid();
        }
        offers.set(offering.id, {
            id: offering.id, label: offering.label, description: offering.description, ring: offering.ring,
            availability: offering.availability, requires: [...offering.requires].sort(),
        });
    }

    const done = new Set();
    const visiting = new Set();
    function visit(id) {
        if (done.has(id)) return;
        const current = offers.get(id);
        if (!current || visiting.has(id)) throw invalid();
        visiting.add(id);
        for (const dependency of current.requires) {
            if (hasMinimum && current.availability === 'local' && offers.get(dependency)?.availability !== 'local') throw invalid();
            visit(dependency);
        }
        visiting.delete(id);
        done.add(id);
    }
    for (const id of offers.keys()) visit(id);

    const data = {
        rings: orderedRings,
        offerings: [...offers.values()].sort((left, right) =>
            left.ring - right.ring || (left.id < right.id ? -1 : Number(left.id > right.id))),
    };
    if (hasMinimum) data.minimum_groups = normalizeMinimumGroups(document.data.minimum_groups, offers, invalid);
    return data;
}

function normalizeMinimumGroups(groups, offers, invalid) {
    if (!Array.isArray(groups) || groups.length < 1 || groups.length > 16) throw invalid();
    const groupedOffers = new Set();
    const identifiers = new Set();
    const normalized = groups.map(group => {
        if (!exactKeys(group, ['id', 'label', 'options']) || typeof group.id !== 'string' ||
            !identifier.test(group.id) || identifiers.has(group.id) || !text(group.label, 80) ||
            !Array.isArray(group.options) || group.options.length < 1 || group.options.length > 8) throw invalid();
        identifiers.add(group.id);
        for (const option of group.options) {
            if (offers.get(option)?.availability !== 'local' || groupedOffers.has(option)) throw invalid();
            groupedOffers.add(option);
        }
        return { id: group.id, label: group.label, options: [...group.options] };
    });

    const selected = new Set(normalized.map(group => group.options[0]));
    for (const id of selected) {
        for (const dependency of offers.get(id).requires) selected.add(dependency);
    }
    if (normalized.some(group => group.options.filter(option => selected.has(option)).length !== 1)) throw invalid();
    return normalized.sort((left, right) => left.id < right.id ? -1 : Number(left.id > right.id));
}

async function readCatalog(response) {
    const length = response.headers.get('content-length');
    if (length !== null && (!/^[0-9]{1,8}$/.test(length) || Number(length) > maximumResponseBytes)) {
        await response.body?.cancel();
        throw new Error('The infrastructure catalog exceeds the size limit.');
    }
    if (!response.body) throw new Error('The base API returned an empty infrastructure catalog.');
    const reader = response.body.getReader();
    const decoder = new TextDecoder('utf-8', { fatal: true });
    let bytes = 0;
    let textBody = '';
    try {
        for (;;) {
            const { done, value } = await reader.read();
            if (done) break;
            bytes += value.byteLength;
            if (bytes > maximumResponseBytes) throw new Error('The infrastructure catalog exceeds the size limit.');
            textBody += decoder.decode(value, { stream: true });
        }
        textBody += decoder.decode();
    } finally {
        await reader.cancel().catch(() => undefined);
        reader.releaseLock();
    }
    try { return JSON.parse(textBody); }
    catch { throw new Error('The base API did not return a JSON infrastructure catalog.'); }
}

export async function discoverCatalog(input) {
    const baseUrl = normalizeCatalogBase(input);
    const signal = AbortSignal.timeout(catalogTimeoutMs);
    let response;
    try {
        response = await fetch(baseUrl + catalogPath, {
            headers: { Accept: 'application/json' }, cache: 'no-store',
            credentials: 'omit', redirect: 'error', signal,
        });
    } catch {
        throw new Error(signal.aborted ? 'The base API did not respond in time.' : 'Could not reach the infrastructure catalog at the base API.');
    }
    if (!response.ok || response.headers.get('content-type')?.split(';', 1)[0].trim().toLowerCase() !== 'application/json') {
        await response.body?.cancel();
        throw new Error(response.status === 404 ? 'This API does not publish an infrastructure catalog.' :
            'The base API could not provide an infrastructure catalog.');
    }

    let document;
    try { document = await readCatalog(response); }
    catch (error) {
        if (signal.aborted) throw new Error('The base API did not respond in time.');
        if (error instanceof TypeError) throw new Error('The base API returned an unreadable infrastructure catalog.');
        throw error;
    }
    const data = normalizeDocument(document);
    const schema_version = document.schema_version;
    const fingerprint = createHash('sha256').update(JSON.stringify({ schema_version, data })).digest('hex');
    return { base_url: baseUrl, fingerprint, schema_version, data };
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
    try {
        if (process.argv.length !== 3) throw new Error('Provide the base API origin.');
        console.log(JSON.stringify(await discoverCatalog(process.argv[2])));
    } catch (error) {
        console.error(error.message);
        process.exitCode = 1;
    }
}
