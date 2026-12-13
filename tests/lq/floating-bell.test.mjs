import { afterEach, describe, expect, it, vi } from 'vitest';

import {
    MAX_VISIBLE_BELL_ITEMS,
    DEFAULT_POPUP_DURATION_MS,
    DEFAULT_IMPORTANT_PULSE_MS,
    DEFAULT_NORMAL_SHAKE_MS,
    createFloatingBellController,
    extractBellCounts,
    formatBellBadgeCount,
    mergeTopNotifications,
    normalizeBellNotification,
} from '../../static/js/message_center_bell_controller.js';

class MiniClassList {
    constructor(el) {
        this._el = el;
        this._set = new Set();
    }
    _syncFromAttr(raw) {
        this._set = new Set(String(raw || '').split(/\s+/).filter(Boolean));
    }
    add(...names) {
        names.filter(Boolean).forEach((name) => this._set.add(name));
    }
    remove(...names) {
        names.filter(Boolean).forEach((name) => this._set.delete(name));
    }
    toggle(name, force) {
        if (force === undefined) {
            if (this._set.has(name)) { this._set.delete(name); return false; }
            this._set.add(name); return true;
        }
        if (force) { this._set.add(name); return true; }
        this._set.delete(name);
        return false;
    }
    contains(name) {
        return this._set.has(name);
    }
    toString() {
        return Array.from(this._set).join(' ');
    }
}

function camelToDataAttr(key) {
    return `data-${String(key).replace(/[A-Z]/g, (m) => `-${m.toLowerCase()}`)}`;
}

function dataAttrToCamel(attr) {
    return String(attr).slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
}

class MiniNode extends EventTarget {
    constructor(tag, doc) {
        super();
        this.tagName = String(tag || 'DIV').toUpperCase();
        this.ownerDocument = doc;
        this.parentNode = null;
        this.children = [];
        this.attrs = new Map();
        this.hidden = false;
        this.isConnected = true;
        this._text = '';
        this.classList = new MiniClassList(this);
        this.style = {
            _vars: new Map(),
            setProperty: (k, v) => this.style._vars.set(k, String(v)),
            getPropertyValue: (k) => this.style._vars.get(k) || '',
        };
        this.dataset = new Proxy({}, {
            get: (_, key) => {
                if (typeof key !== 'string') return undefined;
                const val = this.attrs.get(camelToDataAttr(key));
                return val === undefined ? undefined : val;
            },
            set: (_, key, value) => {
                if (typeof key === 'string') {
                    this.attrs.set(camelToDataAttr(key), String(value));
                }
                return true;
            },
            deleteProperty: (_, key) => {
                if (typeof key === 'string') {
                    this.attrs.delete(camelToDataAttr(key));
                }
                return true;
            },
        });
    }

    get className() { return this.classList.toString(); }
    set className(val) { this.classList._syncFromAttr(val); }

    get textContent() {
        if (this.children.length === 0) return this._text;
        return this.children.map((c) => c.textContent).join('');
    }
    set textContent(val) {
        this.children = [];
        this._text = String(val ?? '');
    }

    get offsetWidth() { return 48; }

    setAttribute(name, value) {
        if (name === 'class') { this.className = value; return; }
        this.attrs.set(name, String(value));
    }
    getAttribute(name) {
        if (name === 'class') return this.className;
        return this.attrs.has(name) ? this.attrs.get(name) : null;
    }
    removeAttribute(name) {
        this.attrs.delete(name);
    }
    hasAttribute(name) {
        return this.attrs.has(name);
    }

    appendChild(child) {
        if (child instanceof MiniFragment) {
            for (const c of child.children) this.appendChild(c);
            child.children = [];
            return child;
        }
        child.parentNode = this;
        this.children.push(child);
        return child;
    }
    append(...nodes) {
        for (const n of nodes) this.appendChild(n);
    }
    replaceChildren(...nodes) {
        this.children = [];
        this._text = '';
        for (const n of nodes) this.appendChild(n);
    }

    contains(node) {
        let cur = node;
        while (cur) {
            if (cur === this) return true;
            cur = cur.parentNode;
        }
        return false;
    }

    matches(selector) {
        const s = selector.trim();
        if (s.startsWith('[') && s.endsWith(']')) {
            const inner = s.slice(1, -1);
            const eq = inner.indexOf('=');
            if (eq === -1) return this.hasAttribute(inner);
            const attr = inner.slice(0, eq);
            const expected = inner.slice(eq + 1).replace(/^["']|["']$/g, '');
            return this.getAttribute(attr) === expected;
        }
        if (s.startsWith('.')) return this.classList.contains(s.slice(1));
        return this.tagName.toLowerCase() === s.toLowerCase();
    }

    closest(selector) {
        let cur = this;
        while (cur) {
            if (typeof cur.matches === 'function' && cur.matches(selector)) return cur;
            cur = cur.parentNode;
        }
        return null;
    }

    querySelector(selector) {
        for (const child of this.children) {
            if (child.matches(selector)) return child;
            const nested = child.querySelector(selector);
            if (nested) return nested;
        }
        return null;
    }

    querySelectorAll(selector) {
        const out = [];
        const walk = (node) => {
            for (const child of node.children) {
                if (child.matches(selector)) out.push(child);
                walk(child);
            }
        };
        walk(this);
        return out;
    }

    focus() {
        this.ownerDocument.activeElement = this;
    }
}

class MiniFragment {
    constructor() { this.children = []; }
    appendChild(child) { this.children.push(child); return child; }
}

function createBellHarness({ reducedMotion = false, ...controllerOpts } = {}) {
    const doc = new EventTarget();
    doc.activeElement = null;
    doc.documentElement = new MiniNode('HTML', doc);
    doc.createElement = (tag) => new MiniNode(tag, doc);
    doc.createElementNS = (_, tag) => new MiniNode(tag, doc);
    doc.createDocumentFragment = () => new MiniFragment();

    const win = {
        setTimeout: (fn, ms) => globalThis.setTimeout(fn, ms),
        clearTimeout: (id) => globalThis.clearTimeout(id),
        matchMedia: () => ({ matches: reducedMotion }),
    };
    doc.defaultView = win;

    const shell = doc.createElement('div');
    shell.setAttribute('data-lq-floating-bell', '');
    shell.setAttribute('data-notifications-href', '/manage/me/notifications#profile-message-center');
    shell.setAttribute('data-private-href', '/manage/me/private#profile-message-center');

    const trigger = doc.createElement('button');
    trigger.setAttribute('data-message-center-bell', '');
    const badge = doc.createElement('span');
    badge.setAttribute('data-message-center-bell-count', '');
    badge.hidden = true;
    trigger.appendChild(badge);

    const panel = doc.createElement('section');
    panel.setAttribute('data-bell-panel', '');
    panel.hidden = true;

    const title = doc.createElement('h2');
    title.setAttribute('data-bell-panel-title', '');
    const notifPill = doc.createElement('a');
    notifPill.setAttribute('data-bell-notif-link', '');
    const notifCount = doc.createElement('strong');
    notifCount.setAttribute('data-bell-notif-count', '');
    notifPill.appendChild(notifCount);
    const privatePill = doc.createElement('a');
    privatePill.setAttribute('data-bell-private-link', '');
    const privateCount = doc.createElement('strong');
    privateCount.setAttribute('data-bell-private-count', '');
    privatePill.appendChild(privateCount);
    const closeBtn = doc.createElement('button');
    closeBtn.setAttribute('data-bell-close', '');
    const timerBar = doc.createElement('div');
    timerBar.setAttribute('data-bell-timer', '');
    timerBar.hidden = true;
    const list = doc.createElement('div');
    list.setAttribute('data-bell-list', '');
    const footerHint = doc.createElement('span');
    footerHint.setAttribute('data-bell-foot-hint', '');
    const mark = doc.createElement('button');
    mark.setAttribute('data-bell-mark-current', '');
    const error = doc.createElement('p');
    error.setAttribute('data-bell-error', '');
    const detailLink = doc.createElement('a');
    detailLink.setAttribute('data-bell-detail-link', '');

    const filters = doc.createElement('div');
    filters.setAttribute('data-bell-filters', '');
    for (const name of ['all', 'return', 'appeal', 'private_message']) {
        const chip = doc.createElement('button');
        chip.dataset.bellFilter = name;
        filters.append(chip);
    }
    if (controllerOpts.loadPreview) panel.append(filters);
    panel.append(title, notifPill, privatePill, closeBtn, timerBar, list, footerHint, mark, error, detailLink);
    shell.append(trigger, panel);

    const onRequestRefresh = vi.fn();
    const onMarkReadBackground = vi.fn();
    const controller = createFloatingBellController(shell, {
        onRequestRefresh,
        onMarkReadBackground,
        ...controllerOpts,
    });

    return {
        doc,
        win,
        shell,
        trigger,
        badge,
        panel,
        title,
        notifPill,
        notifCount,
        privatePill,
        privateCount,
        closeBtn,
        timerBar,
        list,
        footerHint,
        mark,
        error,
        filters,
        choose(key) {
            const event = new Event('click');
            Object.defineProperty(event, 'target', { value: filters.querySelector('[data-bell-filter="' + key + '"]') });
            filters.dispatchEvent(event);
        },
        detailLink,
        controller,
        onRequestRefresh,
        onMarkReadBackground,
    };
}

function makeItem(id, overrides = {}) {
    return {
        id,
        category: 'assignment',
        category_label: '作业通知',
        severity: 'normal',
        title: `消息标题 #${id}`,
        body_preview: `这是第 ${id} 条未读摘要`,
        actor_display_name: '张老师',
        open_url: `/message-center/notifications/${id}/open`,
        link_url: `/assignment/${id}`,
        created_at: new Date().toISOString(),
        metadata: {},
        ...overrides,
    };
}

afterEach(() => {
    vi.useRealTimers();
});

describe('floating bell helpers', () => {
    it('extracts split notification and private unread counts accurately', () => {
        expect(extractBellCounts({
            all_unread_total: 7,
            notification_unread_total: 4,
            private_unread_total: 3,
        })).toEqual({ allUnread: 7, notificationUnread: 4, privateUnread: 3 });

        expect(extractBellCounts({ unread_total: 5 })).toEqual({
            allUnread: 5,
            notificationUnread: 5,
            privateUnread: 0,
        });

        expect(formatBellBadgeCount(0)).toBe('0');
        expect(formatBellBadgeCount(12)).toBe('12');
        expect(formatBellBadgeCount(150)).toBe('99+');
    });

    it('merges newest notifications at top and caps at 5 without duplicates', () => {
        const initial = [5, 4, 3, 2, 1].map((id) => normalizeBellNotification(makeItem(id)));
        const incoming = [7, 6, 4].map((id) => normalizeBellNotification(makeItem(id)));
        const merged = mergeTopNotifications(incoming, initial, MAX_VISIBLE_BELL_ITEMS);
        expect(merged.map((x) => x.id)).toEqual([7, 6, 4, 5, 3]);
    });
});

describe('floating morphing bell state machine', () => {
    it('displays split unread counts and opens a dropdown of at most 5 unread items on click', () => {
        vi.useFakeTimers();
        const h = createBellHarness();
        const items = [10, 9, 8, 7, 6, 5].map((id) =>
            makeItem(id, id === 10 ? { category: 'private_message', category_label: '私信', title: '新私信' } : {}),
        );

        h.controller.applyServerSnapshot({
            summary: { all_unread_total: 8, notification_unread_total: 6, private_unread_total: 2 },
            recent_unread: items,
        }, { allowPopup: false });

        expect(h.badge.hidden).toBe(false);
        expect(h.badge.textContent).toBe('8');
        expect(h.shell.dataset.bellState).toBe('idle');
        expect(h.notifCount.textContent).toBe('6');
        expect(h.privateCount.textContent).toBe('2');
        expect(h.detailLink.getAttribute('href')).toBe('/manage/me/notifications#profile-message-center');

        // Click circular trigger -> morphs to dropdown showing only top 5 unread items.
        h.trigger.dispatchEvent(new Event('click', { cancelable: true }));
        expect(h.shell.dataset.bellState).toBe('dropdown');
        expect(h.panel.hidden).toBe(false);
        expect(h.trigger.getAttribute('aria-expanded')).toBe('true');
        const rendered = h.list.querySelectorAll('[data-bell-item-id]');
        expect(rendered).toHaveLength(5);
        expect(rendered.map((el) => Number(el.dataset.bellItemId))).toEqual([10, 9, 8, 7, 6]);
        expect(h.footerHint.textContent).toBe('5/8');
        expect(h.detailLink.textContent).toContain('查看全部详情');
        expect(h.onRequestRefresh).toHaveBeenCalledWith({ allowPopup: false });

        // Escape collapses back to idle and restores focus to trigger.
        const esc = new Event('keydown', { cancelable: true });
        esc.key = 'Escape';
        h.doc.dispatchEvent(esc);
        expect(h.shell.dataset.bellState).toBe('idle');
        expect(h.doc.activeElement).toBe(h.trigger);

        h.controller.destroy();
    });

    it('routes straight to /private when only private messages are unread', () => {
        const h = createBellHarness();
        h.controller.applyServerSnapshot({
            summary: { all_unread_total: 2, notification_unread_total: 0, private_unread_total: 2 },
            recent_unread: [
                makeItem(21, { category: 'private_message', category_label: '私信' }),
                makeItem(20, { category: 'private_message', category_label: '私信' }),
            ],
        }, { allowPopup: false });

        expect(h.badge.textContent).toBe('2');
        expect(h.notifCount.textContent).toBe('0');
        expect(h.privateCount.textContent).toBe('2');
        expect(h.detailLink.getAttribute('href')).toBe('/manage/me/private#profile-message-center');
        h.controller.destroy();
    });

    it('marks clicked summary item read optimistically and points straight to its /open URL', () => {
        const h = createBellHarness();
        h.controller.applyServerSnapshot({
            summary: { all_unread_total: 2, notification_unread_total: 1, private_unread_total: 1 },
            recent_unread: [
                makeItem(32, { category: 'private_message', category_label: '私信' }),
                makeItem(31, { category: 'assignment', category_label: '作业通知' }),
            ],
        }, { allowPopup: false });

        h.trigger.dispatchEvent(new Event('click', { cancelable: true }));
        const firstLink = h.list.querySelector('[data-bell-item-id="32"]');
        expect(firstLink).not.toBeNull();
        expect(firstLink.href).toBe('/message-center/notifications/32/open');

        // Simulate modified click (Ctrl+Click new tab) to verify optimistic decrement + background refresh.
        const clickEv = new Event('click', { cancelable: true });
        Object.defineProperty(clickEv, 'target', { value: firstLink });
        clickEv.button = 0;
        clickEv.ctrlKey = true;
        h.list.dispatchEvent(clickEv);

        expect(h.controller.getState().allUnread).toBe(1);
        expect(h.controller.getState().privateUnread).toBe(0);
        expect(h.controller.getState().notificationUnread).toBe(1);
        expect(h.badge.textContent).toBe('1');
        expect(h.onMarkReadBackground).toHaveBeenCalledWith(32);
        h.controller.destroy();
    });

    it('important notification pulses 3 times with color state, morphs into 5s popup, then collapses', () => {
        vi.useFakeTimers();
        const h = createBellHarness();
        h.controller.applyServerSnapshot({
            summary: { all_unread_total: 0, notification_unread_total: 0, private_unread_total: 0 },
            recent_unread: [],
        }, { allowPopup: false });

        h.controller.applyServerSnapshot({
            summary: { all_unread_total: 1, notification_unread_total: 1, private_unread_total: 0 },
            recent_unread: [makeItem(50, { severity: 'important', title: '紧急考试通知' })],
        }, { allowPopup: true });

        expect(h.shell.dataset.bellState).toBe('pulsing-important');
        expect(h.shell.dataset.bellImportance).toBe('important');
        expect(h.panel.hidden).toBe(true);

        // Still pulsing shortly before pulse completes.
        vi.advanceTimersByTime(DEFAULT_IMPORTANT_PULSE_MS - 10);
        expect(h.shell.dataset.bellState).toBe('pulsing-important');

        // Morphs into short-message popup window after 3-beat pulse.
        vi.advanceTimersByTime(15);
        expect(h.shell.dataset.bellState).toBe('popup');
        expect(h.shell.dataset.bellImportance).toBe('important');
        expect(h.panel.hidden).toBe(false);
        expect(h.title.textContent).toBe('重要消息提醒');
        expect(h.list.querySelectorAll('[data-bell-item-id]')).toHaveLength(1);

        // Stays visible for 5 seconds.
        vi.advanceTimersByTime(DEFAULT_POPUP_DURATION_MS - 50);
        expect(h.shell.dataset.bellState).toBe('popup');

        // Auto-collapses to circular button after 5 seconds.
        vi.advanceTimersByTime(60);
        expect(h.shell.dataset.bellState).toBe('idle');
        h.controller.destroy();
    });

    it('normal notification shakes once without important visual effect, opens 5s popup, then collapses', () => {
        vi.useFakeTimers();
        const h = createBellHarness();
        h.controller.applyServerSnapshot({
            summary: { all_unread_total: 0, notification_unread_total: 0, private_unread_total: 0 },
            recent_unread: [],
        }, { allowPopup: false });

        h.controller.applyServerSnapshot({
            summary: { all_unread_total: 1, notification_unread_total: 1, private_unread_total: 0 },
            recent_unread: [makeItem(60, { severity: 'normal', title: '普通动态' })],
        }, { allowPopup: true });

        expect(h.shell.dataset.bellState).toBe('shaking-normal');
        expect(h.shell.dataset.bellImportance).toBe('normal');

        vi.advanceTimersByTime(DEFAULT_NORMAL_SHAKE_MS);
        expect(h.shell.dataset.bellState).toBe('popup');
        expect(h.shell.dataset.bellImportance).toBe('normal');
        expect(h.title.textContent).toBe('新消息提醒');

        vi.advanceTimersByTime(DEFAULT_POPUP_DURATION_MS);
        expect(h.shell.dataset.bellState).toBe('idle');
        h.controller.destroy();
    });

    it('keeps popup open during continuous arrivals, prepends newest on top (max 5), and collapses 5s after last arrival', () => {
        vi.useFakeTimers();
        const h = createBellHarness();
        h.controller.applyServerSnapshot({
            summary: { all_unread_total: 0, notification_unread_total: 0, private_unread_total: 0 },
            recent_unread: [],
        }, { allowPopup: false });

        // Burst of 6 simultaneous notifications -> shows newest 5 in one popup window.
        h.controller.pushNotifications([
            makeItem(101), makeItem(102), makeItem(103), makeItem(104), makeItem(105), makeItem(106),
        ]);
        vi.advanceTimersByTime(DEFAULT_NORMAL_SHAKE_MS);
        expect(h.shell.dataset.bellState).toBe('popup');
        expect(h.list.querySelectorAll('[data-bell-item-id]').map((el) => Number(el.dataset.bellItemId)))
            .toEqual([106, 105, 104, 103, 102]);
        expect(h.controller.getState().allUnread).toBe(6);

        // At t=3000ms, another message arrives -> window MUST stay open, prepend #107 at top, push #102 out, reset 5s timer.
        vi.advanceTimersByTime(3000);
        expect(h.shell.dataset.bellState).toBe('popup');
        h.controller.pushNotifications([makeItem(107, { severity: 'important', title: '最新置顶消息' })]);
        expect(h.shell.dataset.bellState).toBe('popup');
        expect(h.shell.dataset.bellImportance).toBe('important');
        expect(h.list.querySelectorAll('[data-bell-item-id]').map((el) => Number(el.dataset.bellItemId)))
            .toEqual([107, 106, 105, 104, 103]);

        // At t=3000+3000=6000ms (past original 5s!), window MUST STILL be open because timer reset!
        vi.advanceTimersByTime(3000);
        expect(h.shell.dataset.bellState).toBe('popup');

        // Another arrival at t=6000ms -> prepend #108, reset 5s again.
        h.controller.pushNotifications([makeItem(108, { category: 'private_message', category_label: '私信' })]);
        expect(h.list.querySelectorAll('[data-bell-item-id]').map((el) => Number(el.dataset.bellItemId)))
            .toEqual([108, 107, 106, 105, 104]);

        // 4900ms of silence -> still open.
        vi.advanceTimersByTime(4900);
        expect(h.shell.dataset.bellState).toBe('popup');

        // Full 5000ms of silence -> finally collapses cleanly back to idle circle.
        vi.advanceTimersByTime(150);
        expect(h.shell.dataset.bellState).toBe('idle');
        h.controller.destroy();
    });

    it('submits a fixed batch once, skips read cards, and preserves a newer filter choice', async () => {
        let resolve;
        const markCurrent = vi.fn(() => new Promise(done => { resolve = done; }));
        const h = createBellHarness({ markCurrent, loadPreview: async () => ({ items: [makeItem(2)] }) });
        const summary = { unread_total:45, bell_unread_counts: { return:1, appeal:0 } };
        h.controller.applyServerSnapshot({ summary, recent_unread: [
            makeItem(9), makeItem(8, {read_at:'already'}), makeItem(7), makeItem(6), makeItem(5),
        ] });
        h.controller.openDropdown();
        expect(h.footerHint.textContent).toBe('5/45');
        const button = key => h.filters.querySelector('[data-bell-filter="' + key + '"]');
        expect(button('return').hasAttribute('data-has-unread')).toBe(true);
        expect(button('appeal').hasAttribute('data-has-unread')).toBe(false);
        h.mark.dispatchEvent(new Event('click'));
        h.mark.dispatchEvent(new Event('click'));
        expect(markCurrent).toHaveBeenCalledTimes(1);
        expect(markCurrent).toHaveBeenCalledWith('all', [9, 7, 6, 5]);
        h.choose('return');
        await Promise.resolve();
        resolve({ summary: { ...summary, unread_total:41 }, recent_unread:[makeItem(4)],
            preview:{filter:'all',items:[makeItem(4)]} });
        await Promise.resolve();
        await Promise.resolve();
        expect(h.list.querySelector('[data-bell-item-id]').dataset.bellItemId).toBe('2');
        expect(h.footerHint.textContent).toBe('1/1');
        expect(h.badge.textContent).toBe('41');
        h.controller.destroy();
    });

    it('keeps a failed batch available for retry and never posts a read-only preview', async () => {
        const markCurrent = vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({
            summary: { unread_total:0 }, recent_unread:[],
            preview:{filter:'all',items:[makeItem(5, {is_unread:false})]},
        });
        const h = createBellHarness({markCurrent});
        h.controller.applyServerSnapshot({ summary: {unread_total:1}, recent_unread:[makeItem(5)] });
        h.controller.openDropdown();
        h.mark.dispatchEvent(new Event('click'));
        await Promise.resolve();
        expect(h.error.hidden).toBe(false);
        expect(h.footerHint.textContent).toBe('1/1');
        h.mark.dispatchEvent(new Event('click'));
        await Promise.resolve();
        expect(h.footerHint.textContent).toBe('1/0');
        expect(h.mark.disabled).toBe(true);
        expect(h.error.hidden).toBe(true);
        expect(h.badge.hidden).toBe(true);
        h.mark.dispatchEvent(new Event('click'));
        expect(markCurrent).toHaveBeenCalledTimes(2);
        h.controller.destroy();
    });

    it('keeps a selected filter during pushes, drops stale responses and cancels on close', async () => {
        const requests = [];
        const h = createBellHarness({ loadPreview: (key, signal) =>
            new Promise(resolve => requests.push({ key, signal, resolve })) });
        h.controller.applyServerSnapshot({ summary: {unread_total:1}, recent_unread:[makeItem(5)] });
        h.controller.openDropdown();
        h.choose('return');
        h.choose('appeal');
        expect(requests[0].signal.aborted).toBe(true);
        requests[1].resolve({items:[makeItem(2, { is_unread:false })], unread:false});
        await Promise.resolve();
        requests[0].resolve({items:[makeItem(8)], unread:true});
        await Promise.resolve();
        expect(h.list.querySelector('[data-bell-item-id]').dataset.bellItemId).toBe('2');
        expect(h.footerHint.textContent).toBe('1/0');
        h.controller.pushNotifications([makeItem(15)]);
        expect(requests[2].key).toBe('appeal');
        expect(h.shell.dataset.bellState).toBe('dropdown');
        h.controller.collapseToIdle();
        expect(requests[2].signal.aborted).toBe(true);
        requests[2].resolve({items:[makeItem(9)], unread:true});
        await Promise.resolve();
        expect(h.shell.dataset.bellState).toBe('idle');
        h.controller.destroy();
    });

    it('keeps silent cards in the badge and manual list without popping them in a mixed batch', () => {
        vi.useFakeTimers();
        const h = createBellHarness();
        h.controller.applyServerSnapshot({ summary: { unread_total: 0 } });
        const silent = makeItem(50, {severity:'important', metadata:{delivery_mode:'silent'}});
        h.controller.applyServerSnapshot({ summary: {unread_total:1}, recent_unread:[silent] });
        expect(h.shell.dataset.bellState).toBe('idle');
        expect(h.badge.textContent).toBe('1');
        h.controller.applyServerSnapshot({ summary:{unread_total:3}, recent_unread:[
            makeItem(52, {metadata:{delivery_mode:'silent'}}),
            makeItem(51, {metadata:{delivery_mode:'email'}}), silent,
        ] });
        expect(h.shell.dataset.bellState).toBe('pulsing-important');
        expect(h.controller.getState().recentUnread.map(item => item.id)).toEqual([52,51,50]);
        expect(h.controller.getState().popupItems.map(item => item.id)).toEqual([51]);
        expect(h.controller.getState().popupItems[0].bodyPreview).toContain('51');
        expect(normalizeBellNotification(makeItem(3, {severity:'important',metadata:{delivery_mode:'normal'}})).isImportant).toBe(false);
        expect(normalizeBellNotification(makeItem(4, {metadata:{delivery_mode:'strong'}})).isImportant).toBe(true);
        h.controller.destroy();
    });

    it('never triggers automatic bell popup for social chat messages owned by SocialClient', () => {
        vi.useFakeTimers();
        const h = createBellHarness();
        h.controller.applyServerSnapshot({
            summary: { all_unread_total: 0, notification_unread_total: 0, private_unread_total: 0 },
            recent_unread: [],
        }, { allowPopup: false });

        h.controller.applyServerSnapshot({
            summary: { all_unread_total: 1, notification_unread_total: 1, private_unread_total: 0 },
            recent_unread: [
                makeItem(200, {
                    category: 'social',
                    category_label: '社交',
                    metadata: { event_type: 'social_message' },
                }),
            ],
        }, { allowPopup: true });

        expect(h.badge.textContent).toBe('1');
        expect(h.shell.dataset.bellState).toBe('idle');
        expect(h.panel.hidden).toBe(true);
        h.controller.destroy();
    });
});
