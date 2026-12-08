import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const shared = vi.hoisted(() => ({ toast: vi.fn() }));
vi.mock('../../static/js/lq/toast.js', () => ({ toast: shared.toast }));

const json = (status, data) => new Response(JSON.stringify(data), {
    status, headers: { 'content-type': 'application/json' },
});

let win, transport, api, comparisonJobs;
let originalAny, originalTimeout, originalThrowIfAborted, originalRandomUUID;

beforeEach(async () => {
    vi.resetModules();
    originalAny = AbortSignal.any;
    originalTimeout = AbortSignal.timeout;
    originalThrowIfAborted = AbortSignal.prototype.throwIfAborted;
    originalRandomUUID = globalThis.crypto?.randomUUID;

    transport = vi.fn();
    win = Object.assign(new EventTarget(), {
        location: { origin: 'https://compat.test', href: 'https://compat.test/classroom/2', assign: vi.fn() },
        open: vi.fn(),
        fetch: transport,
        UI: { showToast: vi.fn() },
    });
    class FakeXhr extends EventTarget {
        static DONE = 4;
        open() {}
        send() {}
        getResponseHeader() { return 'application/json'; }
    }
    vi.stubGlobal('window', win);
    vi.stubGlobal('XMLHttpRequest', FakeXhr);
    vi.stubGlobal('fetch', transport);
    vi.spyOn(console, 'error').mockImplementation(() => {});
    api = await import('../../static/js/api.js');
    comparisonJobs = await import('../../static/js/attendance_comparison_jobs.js');
});

afterEach(() => {
    vi.useRealTimers();
    AbortSignal.any = originalAny;
    AbortSignal.timeout = originalTimeout;
    AbortSignal.prototype.throwIfAborted = originalThrowIfAborted;
    if (globalThis.crypto && originalRandomUUID) {
        Object.defineProperty(globalThis.crypto, 'randomUUID', {
            value: originalRandomUUID, configurable: true, writable: true,
        });
    }
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

it('comparisonRequest and apiFetch succeed without AbortSignal.any and clean up parent listeners', async () => {
    AbortSignal.any = undefined;
    const parent = new AbortController();
    const addSpy = vi.spyOn(parent.signal, 'addEventListener');
    const removeSpy = vi.spyOn(parent.signal, 'removeEventListener');
    transport.mockImplementation(async (_url, init) => {
        expect(init.signal).toBeInstanceOf(AbortSignal);
        expect(init.signal.aborted).toBe(false);
        expect('timeoutMs' in init).toBe(false);
        return json(200, { ok: true, rows: [] });
    });

    const data = await comparisonJobs.comparisonRequest('/api/classrooms/2/login-attendance/comparison/sessions/12', {
        signal: parent.signal,
    }, 25000);

    expect(data).toEqual({ ok: true, rows: [] });
    expect(addSpy).toHaveBeenCalledTimes(1);
    expect(removeSpy).toHaveBeenCalledTimes(1);
});

it('createRequestAbort falls back cleanly when both AbortSignal.any and AbortSignal.timeout are absent', async () => {
    vi.useFakeTimers();
    AbortSignal.any = undefined;
    AbortSignal.timeout = undefined;

    const parent = new AbortController();
    const scope = api.createRequestAbort({ signal: parent.signal, timeoutMs: 500 });
    expect(scope.signal.aborted).toBe(false);

    vi.advanceTimersByTime(500);
    expect(scope.signal.aborted).toBe(true);
    expect(scope.signal.reason?.name).toBe('TimeoutError');
    scope.cleanup();

    const parent2 = new AbortController();
    const scope2 = api.createRequestAbort({ signal: parent2.signal, timeoutMs: 5000 });
    parent2.abort(new Error('dialog closed'));
    expect(scope2.signal.aborted).toBe(true);
    expect(scope2.signal.reason?.message).toBe('dialog closed');
    expect(vi.getTimerCount()).toBe(0);
    scope2.cleanup();
});

it('createRequestAbort handles already-aborted parent signal without scheduling timers', () => {
    vi.useFakeTimers();
    AbortSignal.any = undefined;
    AbortSignal.timeout = undefined;

    const parent = new AbortController();
    parent.abort(new Error('already closed'));
    const scope = api.createRequestAbort({ signal: parent.signal, timeoutMs: 10000 });
    expect(scope.signal.aborted).toBe(true);
    expect(scope.signal.reason?.message).toBe('already closed');
    expect(vi.getTimerCount()).toBe(0);
    scope.cleanup();
});

it('throwIfAborted and createClientId work when prototype methods and randomUUID are missing', () => {
    AbortSignal.prototype.throwIfAborted = undefined;
    const fakeSignal = { aborted: true, reason: undefined };
    expect(() => api.throwIfAborted(fakeSignal)).toThrow(/aborted/i);
    expect(() => api.throwIfAborted({ aborted: false })).not.toThrow();

    Object.defineProperty(globalThis.crypto, 'randomUUID', {
        value: undefined, configurable: true, writable: true,
    });
    const a = api.createClientId();
    const b = api.createClientId();
    expect(a).not.toBe(b);
    expect(a).toMatch(/^[A-Za-z0-9._:-]{8,100}$/);
});
