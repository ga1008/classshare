import { apiFetch, clearConditionalCache } from './api.js';

// One reader per mounted view. Hints only invalidate. A write fences earlier
// reads, and overlapping writes are reconciled by an authoritative tail read.
export function classroomSnapshot(root, endpoint, hooks) {
    let generation = 0, view = '', dirty = false, foreground = false, suspended = false;
    let inFlight, timer, controller, channel, blocked = false, retryAt = 0, failures = 0;
    let composing = false;
    root.addEventListener('compositionstart', () => { composing = true; });
    root.addEventListener('compositionend', () => {
        composing = false;
        if (dirty) scheduleRefresh();
    });
    const writes = new Set();
    const current = () => !blocked && root.isConnected && !suspended;
    const visible = () => current() && !document.hidden;
    const notify = () => {
        if (!view || channel || !window.BroadcastChannel) return;
        try {
            channel = new BroadcastChannel('classroom-refresh-' + view);
            channel.onmessage = event => { if (event.data === 1) scheduleRefresh(); };
        } catch { /* A restricted browser can still use the classroom WebSocket. */ }
    };

    function failure(error, silent) {
        const denied = [401, 403, 404, 410].includes(error.status);
        if (denied) {
            ++generation;
            blocked = true;
            channel?.close();
            clearConditionalCache();
        } else if ([429, 503].includes(error.status) || !error.status) {
            const delay = error.retryAfterSeconds ?? Math.min(30, 2 ** failures);
            retryAt = Date.now() + Math.max(1, delay) * 1000 + Math.random() * 400;
            if (++failures <= 2) dirty = true;
        }
        if (denied || !silent || failures > 2) hooks.error(error, denied);
    }

    async function read() {
        const ticket = generation;
        const silent = !foreground;
        dirty = foreground = false;
        controller = new AbortController();
        if (!silent) hooks.loading(true);
        try {
            const data = await apiFetch(endpoint, {
                conditional: true, silent: true, timeoutMs: 12000, signal: controller.signal,
            });
            if (!current()) return;
            if (view && data?.view && data.view !== view) {
                failure({ status: 403, message: '登录已变更，请刷新页面' }, false);
                return;
            }
            if (ticket !== generation) return;
            if (!visible() || composing) { dirty = true; return; }
            if (!data?.snapshot) throw new Error('请重试');
            view = data.view || '';
            notify();
            failures = retryAt = 0;
            hooks.apply(data.snapshot);
        } catch (error) {
            if (current() && (ticket === generation || [401, 403].includes(error.status))) failure(error, silent);
        } finally {
            controller = null;
            if (!silent) hooks.loading(false);
        }
    }

    function drain() {
        clearTimeout(timer);
        if (!dirty || !visible() || composing || writes.size || inFlight) return inFlight;
        if (Date.now() < retryAt) {
            timer = setTimeout(drain, Math.min(2147483647, retryAt - Date.now()));
            return;
        }
        inFlight = read().finally(() => {
            inFlight = null;
            if (dirty) return drain();
        });
        return inFlight;
    }

    function scheduleRefresh() {
        dirty = true;
        if (!visible() || inFlight || writes.size) return;
        clearTimeout(timer);
        timer = setTimeout(drain, 260);
    }

    async function refresh({ silent = false } = {}) {
        dirty = true;
        foreground ||= !silent;
        return drain();
    }

    async function mutate(url, options) {
        if (!current() || writes.has(url)) return null;
        const ticket = ++generation;
        if (writes.size) dirty = true;
        writes.add(url);
        try {
            const data = await (options.run ? options.run() : apiFetch(url, options));
            if (current()) channel?.postMessage(1);
            if (!current() || ticket !== generation) { dirty = true; return null; }
            return data;
        } catch (error) {
            if (current() && [401, 403].includes(error.status)) failure(error, false);
            else dirty = true;
            if (options.silent) throw error;
            return null; // apiFetch already presents mutation failures
        } finally {
            writes.delete(url);
            if (dirty) scheduleRefresh();
        }
    }

    document.addEventListener('visibilitychange', () => {
        if (document.hidden) dirty = true;
        else drain();
    });
    window.addEventListener('pagehide', () => {
        suspended = dirty = true;
        composing = false;
        ++generation;
        clearTimeout(timer);
        controller?.abort();
        channel?.close();
        channel = null;
    });
    window.addEventListener('pageshow', event => {
        if (event.persisted) { suspended = false; drain(); }
    });
    return { refresh, scheduleRefresh, mutate, current };
}
