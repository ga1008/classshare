import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

let apiFetch;
let clearConditionalCache;

function makeResponse({ status = 200, headers = {}, body = null } = {}) {
    const headerMap = new Map(
        Object.entries(headers).map(([k, v]) => [k.toLowerCase(), String(v)])
    );
    const ok = status >= 200 && status < 300;
    return {
        status,
        ok,
        statusText: ok ? 'OK' : `HTTP ${status}`,
        headers: {
            get: (name) => headerMap.get(String(name).toLowerCase()) ?? null,
        },
        json: async () => body,
        text: async () => (typeof body === 'string' ? body : JSON.stringify(body ?? '')),
    };
}

beforeAll(async () => {
    globalThis.window = globalThis;
    globalThis.window.location = { origin: 'http://localhost' };
    globalThis.window.__lanshareAuthFetchPatched = true;
    globalThis.window.__lanshareAuthXhrPatched = true;
    const mod = await import('../../static/js/api.js');
    apiFetch = mod.apiFetch;
    clearConditionalCache = mod.clearConditionalCache;
});

beforeEach(() => {
    clearConditionalCache();
});

afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

describe('apiFetch memory-only conditional ETag cache', () => {
    it('clears private validators before parsing a malformed unauthorized response', async () => {
        const ok = () => makeResponse({ headers: { 'content-type': 'application/json', etag: '"a"' }, body: { id: 1 } });
        const unauthorized = makeResponse({ status: 401, headers: { 'content-type': 'application/json' } });
        unauthorized.json = async () => { throw new SyntaxError('incomplete JSON'); };
        const mock = vi.fn().mockResolvedValueOnce(ok()).mockResolvedValueOnce(unauthorized).mockResolvedValueOnce(ok());
        vi.stubGlobal('fetch', mock);
        await apiFetch('/api/private', { conditional: true });
        await expect(apiFetch('/api/session', { silent: true })).rejects.toThrow();
        await apiFetch('/api/private', { conditional: true });
        expect(mock.mock.calls[2][1].headers['If-None-Match']).toBeUndefined();
    });
    it('binds a delayed 304 to its own request without retagging a concurrent 200', async () => {
        const ok = (version) => makeResponse({ headers: { 'content-type': 'application/json', etag: version }, body: { version } });
        const unchanged = (etag) => makeResponse({ status: 304, headers: { etag } });
        let resolveOlder;
        const mock = vi.fn().mockResolvedValueOnce(ok('"a"'))
            .mockImplementationOnce(() => new Promise(resolve => { resolveOlder = resolve; }))
            .mockResolvedValueOnce(ok('"b"')).mockResolvedValueOnce(unchanged('"b"'));
        vi.stubGlobal('fetch', mock);
        const read = () => apiFetch('/api/conversation', { conditional: true });
        await read();
        const older = read();
        await read();
        resolveOlder(unchanged('"a"'));
        expect(await older).toEqual({ version: '"a"' });
        expect(await read()).toEqual({ version: '"b"' });
        expect(mock.mock.calls[3][1].headers['If-None-Match']).toBe('"b"');
    });
    it('stores ETag on first 200, sends If-None-Match on repeat, and returns cloned data on 304', async () => {
        const fetchMock = vi.fn()
            .mockResolvedValueOnce(makeResponse({
                status: 200,
                headers: { 'content-type': 'application/json', etag: 'W/"abc123"' },
                body: { status: 'success', messages: [{ id: 1, text: 'hello' }] },
            }))
            .mockResolvedValueOnce(makeResponse({
                status: 304,
                headers: { etag: 'W/"abc123"' },
                body: '',
            }));
        vi.stubGlobal('fetch', fetchMock);

        const first = await apiFetch('/api/message-center/private/conversation?contact=teacher:1', {
            silent: true,
            conditional: true,
        });
        expect(first).toEqual({ status: 'success', messages: [{ id: 1, text: 'hello' }] });
        const [, firstConfig] = fetchMock.mock.calls[0];
        expect(firstConfig.cache).toBe('no-store');
        expect('conditional' in firstConfig).toBe(false);
        expect(firstConfig.headers['If-None-Match']).toBeUndefined();

        // Mutate the returned object to ensure cache stores an isolated clone.
        first.messages[0].text = 'mutated';

        const second = await apiFetch('/api/message-center/private/conversation?contact=teacher:1', {
            silent: true,
            conditional: true,
        });
        const [, secondConfig] = fetchMock.mock.calls[1];
        expect(secondConfig.cache).toBe('no-store');
        expect(secondConfig.headers['If-None-Match']).toBe('W/"abc123"');
        expect(second).toEqual({ status: 'success', messages: [{ id: 1, text: 'hello' }] });
        expect(second).not.toBe(first);
    });

    it('never sends If-None-Match when conditional option is omitted or false', async () => {
        const fetchMock = vi.fn()
            .mockResolvedValueOnce(makeResponse({
                status: 200,
                headers: { 'content-type': 'application/json', etag: 'W/"tag1"' },
                body: { ok: true },
            }))
            .mockResolvedValueOnce(makeResponse({
                status: 200,
                headers: { 'content-type': 'application/json', etag: 'W/"tag1"' },
                body: { ok: true },
            }));
        vi.stubGlobal('fetch', fetchMock);

        await apiFetch('/api/classrooms/1/private/contacts', { silent: true, conditional: true });
        await apiFetch('/api/classrooms/1/private/contacts', { silent: true });

        expect(fetchMock.mock.calls[1][1].headers['If-None-Match']).toBeUndefined();
    });

    it('clears cached entries on 401 so a subsequent request omits If-None-Match', async () => {
        const fetchMock = vi.fn()
            .mockResolvedValueOnce(makeResponse({
                status: 200,
                headers: { 'content-type': 'application/json', etag: 'W/"old"' },
                body: { contacts: ['a'] },
            }))
            .mockResolvedValueOnce(makeResponse({
                status: 401,
                headers: { 'content-type': 'application/json' },
                body: { detail: 'Unauthorized' },
            }))
            .mockResolvedValueOnce(makeResponse({
                status: 200,
                headers: { 'content-type': 'application/json', etag: 'W/"new"' },
                body: { contacts: ['b'] },
            }));
        vi.stubGlobal('fetch', fetchMock);

        await apiFetch('/api/classrooms/2/private/contacts', { silent: true, conditional: true });
        await expect(
            apiFetch('/api/classrooms/2/private/contacts', { silent: true, conditional: true })
        ).rejects.toThrow();

        const third = await apiFetch('/api/classrooms/2/private/contacts', { silent: true, conditional: true });
        expect(third).toEqual({ contacts: ['b'] });
        expect(fetchMock.mock.calls[2][1].headers['If-None-Match']).toBeUndefined();
    });

    it('retries once without If-None-Match if server returns 304 with no cached entry', async () => {
        const fetchMock = vi.fn()
            .mockResolvedValueOnce(makeResponse({ status: 304, headers: {}, body: '' }))
            .mockResolvedValueOnce(makeResponse({
                status: 200,
                headers: { 'content-type': 'application/json', etag: 'W/"fresh"' },
                body: { status: 'success', fresh: true },
            }));
        vi.stubGlobal('fetch', fetchMock);

        const data = await apiFetch('/api/classrooms/3/private/contacts', {
            silent: true,
            conditional: true,
            headers: { 'If-None-Match': 'W/"stale"' },
        });
        expect(data).toEqual({ status: 'success', fresh: true });
        expect(fetchMock).toHaveBeenCalledTimes(2);
        expect(fetchMock.mock.calls[1][1].headers['If-None-Match']).toBeUndefined();
    });

    it('evicts the least-recently-used entry when exceeding 24 cached endpoints', async () => {
        const fetchMock = vi.fn().mockImplementation(async (url) => makeResponse({
            status: 200,
            headers: { 'content-type': 'application/json', etag: `W/"${url}"` },
            body: { url },
        }));
        vi.stubGlobal('fetch', fetchMock);

        for (let i = 0; i < 24; i += 1) {
            await apiFetch(`/api/ep/${i}`, { silent: true, conditional: true });
        }
        // Touch /api/ep/0 so /api/ep/1 becomes the oldest entry.
        fetchMock.mockResolvedValueOnce(makeResponse({ status: 304, headers: { etag: 'W/"/api/ep/0"' } }));
        await apiFetch('/api/ep/0', { silent: true, conditional: true });

        // Insert 25th unique endpoint -> evicts /api/ep/1, keeps /api/ep/0.
        await apiFetch('/api/ep/24', { silent: true, conditional: true });

        const callsBefore = fetchMock.mock.calls.length;
        await apiFetch('/api/ep/1', { silent: true, conditional: true });
        expect(fetchMock.mock.calls[callsBefore][1].headers['If-None-Match']).toBeUndefined();

        fetchMock.mockResolvedValueOnce(makeResponse({ status: 304, headers: { etag: 'W/"/api/ep/0"' } }));
        const touched = await apiFetch('/api/ep/0', { silent: true, conditional: true });
        expect(touched).toEqual({ url: '/api/ep/0' });
        expect(fetchMock.mock.calls[callsBefore + 1][1].headers['If-None-Match']).toBe('W/"/api/ep/0"');
    });
});
