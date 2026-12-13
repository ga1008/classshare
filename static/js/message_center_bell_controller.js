import { isSilentNotification, isSocialChatNotification } from './message_notification_policy.js';

export const MAX_VISIBLE_BELL_ITEMS = 5;
export const DEFAULT_POPUP_DURATION_MS = 5000;
export const DEFAULT_IMPORTANT_PULSE_MS = 1040;
export const DEFAULT_NORMAL_SHAKE_MS = 320;
export const DEFAULT_CLOSE_TRANSITION_MS = 240;

const CHEVRON_SVG_NS = 'http://www.w3.org/2000/svg';

function safeCount(value) {
    const n = Number(value);
    return Number.isFinite(n) ? Math.max(0, Math.floor(n)) : 0;
}

export function formatBellBadgeCount(count) {
    const n = safeCount(count);
    return n > 99 ? '99+' : String(n);
}

export function formatBellRelativeTime(rawValue, nowMs = Date.now()) {
    const text = String(rawValue || '').trim();
    if (!text) return '';
    const parsed = Date.parse(text.includes('T') ? text : text.replace(' ', 'T'));
    if (!Number.isFinite(parsed)) return text.slice(0, 16);
    const diffSec = Math.max(0, Math.floor((nowMs - parsed) / 1000));
    if (diffSec < 60) return '刚刚';
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)}分钟前`;
    const dt = new Date(parsed);
    const now = new Date(nowMs);
    const hh = String(dt.getHours()).padStart(2, '0');
    const mm = String(dt.getMinutes()).padStart(2, '0');
    if (dt.getFullYear() === now.getFullYear() && dt.getMonth() === now.getMonth() && dt.getDate() === now.getDate()) {
        return `${hh}:${mm}`;
    }
    const mo = String(dt.getMonth() + 1).padStart(2, '0');
    const dd = String(dt.getDate()).padStart(2, '0');
    if (dt.getFullYear() === now.getFullYear()) {
        return `${mo}-${dd} ${hh}:${mm}`;
    }
    return `${dt.getFullYear()}-${mo}-${dd}`;
}

export function normalizeBellNotification(raw) {
    if (!raw || typeof raw !== 'object') return null;
    const id = safeCount(raw.id);
    if (!id) return null;
    const category = String(raw.category || '').trim();
    const isPrivate = category === 'private_message';
    const severity = String(raw.severity || 'normal').trim().toLowerCase() || 'normal';
    const mode = raw.metadata?.delivery_mode;
    const openUrl = String(raw.open_url || '').trim() || `/message-center/notifications/${id}/open`;
    const linkUrl = String(raw.link_url || '').trim();
    return {
        id,
        category,
        categoryLabel: String(raw.category_label || (isPrivate ? '私信' : '通知')).trim(),
        isPrivate,
        severity,
        isUnread: raw.is_unread !== false && !raw.read_at,
        isImportant: ['strong', 'email'].includes(mode) || ((!mode || mode === 'auto') && severity === 'important'),
        title: String(raw.title || (isPrivate ? '收到一条新私信' : '收到一条新通知')).trim(),
        bodyPreview: String(raw.body_preview || '').trim(),
        actorDisplayName: String(raw.actor_display_name || '').trim(),
        createdAt: String(raw.created_at || '').trim(),
        openUrl,
        linkUrl,
        metadata: raw.metadata && typeof raw.metadata === 'object' ? raw.metadata : {},
    };
}

export function extractBellCounts(summary) {
    const raw = summary && typeof summary === 'object' ? summary : {};
    const hasSplit = raw.all_unread_total != null
        || raw.notification_unread_total != null
        || raw.private_unread_total != null;
    if (hasSplit) {
        const notificationUnread = safeCount(raw.notification_unread_total);
        const privateUnread = safeCount(raw.private_unread_total);
        const allUnread = raw.all_unread_total != null
            ? safeCount(raw.all_unread_total)
            : notificationUnread + privateUnread;
        return { allUnread, notificationUnread, privateUnread };
    }
    const tabs = Array.isArray(raw.tabs) ? raw.tabs : [];
    const privateTab = tabs.find((tab) => tab?.category === 'private_message');
    const unreadTotal = safeCount(raw.unread_total);
    if (privateTab) {
        const privateUnread = safeCount(privateTab.unread_count);
        return {
            allUnread: unreadTotal,
            notificationUnread: Math.max(0, unreadTotal - privateUnread),
            privateUnread,
        };
    }
    return {
        allUnread: unreadTotal,
        notificationUnread: unreadTotal,
        privateUnread: 0,
    };
}

export function mergeTopNotifications(incoming, existing, maxItems = MAX_VISIBLE_BELL_ITEMS) {
    const seen = new Set();
    const merged = [];
    for (const item of [...incoming, ...existing]) {
        if (!item || !item.id || seen.has(item.id)) continue;
        seen.add(item.id);
        merged.push(item);
        if (merged.length >= maxItems) break;
    }
    return merged;
}

function createChevronRightIcon(doc) {
    const svg = doc.createElementNS(CHEVRON_SVG_NS, 'svg');
    svg.setAttribute('class', 'lq-icon');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    const path = doc.createElementNS(CHEVRON_SVG_NS, 'path');
    path.setAttribute('d', 'm9 18 6-6-6-6');
    svg.appendChild(path);
    return svg;
}

function isReducedMotion(win, doc) {
    if (doc?.documentElement?.dataset?.lqMotion === 'off') return true;
    try {
        return Boolean(win?.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches);
    } catch (_) {
        return false;
    }
}

export function createFloatingBellController(shell, options = {}) {
    if (!shell) return null;
    const doc = options.document || shell.ownerDocument;
    const win = options.window || doc.defaultView;
    const popupDurationMs = Math.max(200, Number(options.popupDurationMs ?? DEFAULT_POPUP_DURATION_MS));
    const importantPulseMs = Math.max(0, Number(options.importantPulseMs ?? DEFAULT_IMPORTANT_PULSE_MS));
    const normalShakeMs = Math.max(0, Number(options.normalShakeMs ?? DEFAULT_NORMAL_SHAKE_MS));
    const closeTransitionMs = Math.max(0, Number(options.closeTransitionMs ?? DEFAULT_CLOSE_TRANSITION_MS));
    const onRequestRefresh = typeof options.onRequestRefresh === 'function' ? options.onRequestRefresh : null;
    const onMarkReadBackground = typeof options.onMarkReadBackground === 'function' ? options.onMarkReadBackground : null;

    const triggerEl = shell.querySelector('[data-message-center-bell]');
    const countEl = shell.querySelector('[data-message-center-bell-count]');
    const captionEl = shell.querySelector('[data-message-center-bell-caption]');
    const panelEl = shell.querySelector('[data-bell-panel]');
    const timerBarEl = shell.querySelector('[data-bell-timer]');
    const panelTitleEl = shell.querySelector('[data-bell-panel-title]');
    const notifLinkEl = shell.querySelector('[data-bell-notif-link]');
    const notifCountEl = shell.querySelector('[data-bell-notif-count]');
    const privateLinkEl = shell.querySelector('[data-bell-private-link]');
    const privateCountEl = shell.querySelector('[data-bell-private-count]');
    const closeEl = shell.querySelector('[data-bell-close]');
    const filtersEl = shell.querySelector('[data-bell-filters]');
    const settingsEl = shell.querySelector('[data-bell-settings]');
    const listEl = shell.querySelector('[data-bell-list]');
    const footHintEl = shell.querySelector('[data-bell-foot-hint]');
    const markCurrentEl = shell.querySelector('[data-bell-mark-current]');
    const errorEl = shell.querySelector('[data-bell-error]');
    const detailLinkEl = shell.querySelector('[data-bell-detail-link]');

    if (!triggerEl || !panelEl || !listEl) return null;

    const notificationsHref = shell.dataset.notificationsHref || '/profile?section=notifications#profile-message-center';
    const privateHref = shell.dataset.privateHref || '/profile?section=private&tab=private_message#profile-message-center';

    const state = {
        mode: 'idle', // idle | pulsing-important | shaking-normal | popup | dropdown
        importance: 'normal', // normal | important
        initialized: false,
        highWaterId: 0,
        allUnread: 0,
        notificationUnread: 0,
        privateUnread: 0,
        recentUnread: [],
        popupItems: [],
        filter: 'all',
        filterCounts: {},
        marking: false,
        preview: null,
        previewRequest: null,
        preExpandTimer: null,
        autoCollapseTimer: null,
        hidePanelTimer: null,
        flashTimer: null,
        stateGeneration: 0,
        destroyed: false,
    };

    const layerLease = options.layer?.registerExternal({
        root: () => panelEl, trigger: () => triggerEl,
        isOpen: () => ['dropdown', 'popup'].includes(state.mode),
        dismissTop: (reason) => collapseToIdle({ returnFocus: reason === 'escape' }),
    });

    function clearTimers() {
        if (state.preExpandTimer !== null) {
            win.clearTimeout(state.preExpandTimer);
            state.preExpandTimer = null;
        }
        if (state.autoCollapseTimer !== null) {
            win.clearTimeout(state.autoCollapseTimer);
            state.autoCollapseTimer = null;
        }
        if (state.hidePanelTimer !== null) {
            win.clearTimeout(state.hidePanelTimer);
            state.hidePanelTimer = null;
        }
        if (state.flashTimer !== null) {
            win.clearTimeout(state.flashTimer);
            state.flashTimer = null;
        }
    }

    function syncRootAttributes() {
        shell.dataset.bellState = state.mode;
        shell.dataset.bellImportance = state.importance;
        const expanded = state.mode === 'dropdown' || state.mode === 'popup';
        triggerEl.setAttribute('aria-expanded', String(expanded));
        layerLease?.refresh();
    }

    function visibleItems() {
        return state.mode === 'popup' ? state.popupItems : state.preview?.items ?? state.recentUnread;
    }

    function unreadIds() {
        return visibleItems().filter(item => item.isUnread).map(item => item.id);
    }

    function unreadFor(key) {
        if (key === 'all') return state.allUnread;
        if (key === 'private_message') return state.privateUnread;
        return state.filterCounts[key] ?? (key === state.filter ? unreadIds().length : 0);
    }

    function showError(message = '') {
        if (!errorEl) return;
        errorEl.hidden = !message;
        errorEl.textContent = message;
    }

    function updateCountersView() {
        const badgeText = formatBellBadgeCount(state.allUnread);
        const hasUnread = state.allUnread > 0;
        triggerEl.classList.toggle('is-unread', hasUnread);
        if (countEl) {
            countEl.hidden = !hasUnread;
            countEl.textContent = hasUnread ? badgeText : '0';
        }
        const parts = [];
        if (state.notificationUnread > 0) parts.push(`通知 ${formatBellBadgeCount(state.notificationUnread)}`);
        if (state.privateUnread > 0) parts.push(`私信 ${formatBellBadgeCount(state.privateUnread)}`);
        const breakdownText = parts.length ? parts.join(' · ') : '暂无未读';
        triggerEl.setAttribute(
            'aria-label',
            hasUnread
                ? `打开消息提醒，共 ${badgeText} 条未读（${breakdownText}）`
                : '打开消息提醒，当前无未读消息',
        );
        triggerEl.title = hasUnread ? `未读 ${badgeText} 条（${breakdownText}）` : '消息提醒（通知与私信）';
        if (captionEl) {
            captionEl.textContent = hasUnread ? `未读 ${badgeText} 条` : '通知与私信';
        }
        if (notifCountEl) notifCountEl.textContent = formatBellBadgeCount(state.notificationUnread);
        if (privateCountEl) privateCountEl.textContent = formatBellBadgeCount(state.privateUnread);
        notifLinkEl?.classList.toggle('is-active', state.notificationUnread > 0);
        privateLinkEl?.classList.toggle('is-active', state.privateUnread > 0);

        if (detailLinkEl) {
            const targetHref = state.filter === 'private_message'
                || (state.filter === 'all' && state.notificationUnread === 0 && state.privateUnread > 0)
                ? privateHref
                : notificationsHref;
            detailLinkEl.setAttribute('href', targetHref);
            detailLinkEl.textContent = state.allUnread > MAX_VISIBLE_BELL_ITEMS ? '查看全部详情' : '进入消息中心';
        }
        filtersEl?.querySelectorAll('[data-bell-filter]').forEach(button => {
            const unread = unreadFor(button.dataset.bellFilter);
            const label = button.textContent.trim();
            if (unread) button.setAttribute('data-has-unread', '');
            else button.removeAttribute('data-has-unread');
            button.title = unread ? label + '，' + unread + ' 条未读' : label;
            button.setAttribute('aria-label', button.title);
        });
        const count = visibleItems().length;
        const unread = unreadFor(state.filter);
        const loading = Boolean(state.previewRequest);
        if (footHintEl) {
            const description = loading && !count ? '正在读取消息' : `当前显示 ${count} 条，本类共 ${unread} 条未读`;
            footHintEl.title = description;
            footHintEl.setAttribute('aria-label', description);
            footHintEl.textContent = loading && !count ? '…' : `${count}/${unread}`;
        }
        if (markCurrentEl) {
            const n = unreadIds().length;
            const busy = state.marking || loading;
            markCurrentEl.disabled = !n || !unread || !options.markCurrent;
            markCurrentEl.setAttribute('aria-disabled', String(busy || markCurrentEl.disabled));
            markCurrentEl.setAttribute('aria-busy', String(state.marking));
            markCurrentEl.title = state.marking ? '正在标记已读' : n
                ? `仅将当前显示的 ${n} 条未读消息标为已读` : '当前没有未读消息';
        }
    }

    function renderItemsList(items, { enteringIds = new Set() } = {}) {
        listEl.replaceChildren();
        listEl.scrollTop = 0;
        if (!items.length) {
            const empty = doc.createElement('div');
            empty.className = 'lq-bell-float__empty';
            const title = doc.createElement('strong');
            title.textContent = state.preview ? '暂无这类消息' : '暂无未读消息';
            const desc = doc.createElement('p');
            desc.textContent = state.preview ? '有新消息时，会显示在这里。' : '通知和私信都已处理完毕，可随时进入消息中心查看历史记录。';
            empty.append(title, desc);
            listEl.appendChild(empty);
            return;
        }

        const fragment = doc.createDocumentFragment();
        for (const item of items.slice(0, MAX_VISIBLE_BELL_ITEMS)) {
            const link = doc.createElement('a');
            link.className = 'lq-bell-float__item';
            if (item.isPrivate) link.classList.add('is-private');
            if (item.isImportant) link.classList.add('is-important');
            if (enteringIds.has(item.id)) link.classList.add('is-entering');
            link.href = item.openUrl;
            link.setAttribute('role', 'listitem');
            link.dataset.bellItemId = String(item.id);
            link.dataset.bellRead = String(!item.isUnread);
            link.dataset.bellItemCategory = item.category;
            link.dataset.bellItemSeverity = item.severity;

            const dot = doc.createElement('span');
            dot.className = 'lq-bell-float__item-dot';
            dot.setAttribute('aria-hidden', 'true');

            const body = doc.createElement('div');
            body.className = 'lq-bell-float__item-body';

            const top = doc.createElement('div');
            top.className = 'lq-bell-float__item-top';

            const tag = doc.createElement('span');
            tag.className = 'lq-bell-float__item-tag';
            if (item.isPrivate) tag.classList.add('is-private');
            else if (item.isImportant) tag.classList.add('is-important');
            tag.textContent = item.isPrivate
                ? '私信'
                : (item.isImportant ? `重要 · ${item.categoryLabel}` : item.categoryLabel);

            const title = doc.createElement('strong');
            title.className = 'lq-bell-float__item-title';
            title.textContent = item.title;
            top.append(tag, title);
            body.appendChild(top);

            if (item.bodyPreview) {
                const summary = doc.createElement('p');
                summary.className = 'lq-bell-float__item-summary';
                summary.textContent = item.bodyPreview;
                body.appendChild(summary);
            }

            const metaParts = [];
            if (item.actorDisplayName) metaParts.push(item.actorDisplayName);
            const relTime = formatBellRelativeTime(item.createdAt);
            if (relTime) metaParts.push(relTime);
            if (metaParts.length) {
                const meta = doc.createElement('div');
                meta.className = 'lq-bell-float__item-meta';
                meta.textContent = metaParts.join(' · ');
                body.appendChild(meta);
            }

            const arrow = doc.createElement('span');
            arrow.className = 'lq-bell-float__item-arrow';
            arrow.setAttribute('aria-hidden', 'true');
            arrow.appendChild(createChevronRightIcon(doc));

            link.append(dot, body, arrow);
            fragment.appendChild(link);
        }
        listEl.appendChild(fragment);
    }

    function restartPopupCountdown() {
        if (state.autoCollapseTimer !== null) {
            win.clearTimeout(state.autoCollapseTimer);
            state.autoCollapseTimer = null;
        }
        if (timerBarEl) {
            timerBarEl.hidden = false;
            timerBarEl.style.setProperty('--lq-bell-countdown-ms', `${popupDurationMs}ms`);
            timerBarEl.classList.remove('is-running');
            // Force animation restart cleanly without touching layout of other widgets.
            void timerBarEl.offsetWidth;
            timerBarEl.classList.add('is-running');
        }
        const gen = state.stateGeneration;
        state.autoCollapseTimer = win.setTimeout(() => {
            if (state.destroyed || state.stateGeneration !== gen || state.mode !== 'popup') return;
            collapseToIdle();
        }, popupDurationMs);
    }

    function stopPopupCountdown() {
        if (state.autoCollapseTimer !== null) {
            win.clearTimeout(state.autoCollapseTimer);
            state.autoCollapseTimer = null;
        }
        if (timerBarEl) {
            timerBarEl.classList.remove('is-running');
            timerBarEl.hidden = true;
        }
    }

    function revealPanelForMode(nextMode) {
        if (state.hidePanelTimer !== null) {
            win.clearTimeout(state.hidePanelTimer);
            state.hidePanelTimer = null;
        }
        const wasHidden = panelEl.hidden;
        panelEl.hidden = false;
        if (wasHidden && !isReducedMotion(win, doc)) {
            // Paint collapsed frame first so clip-path/transform morphs smoothly from circle to card.
            state.mode = 'idle';
            syncRootAttributes();
            void panelEl.offsetWidth;
        }
        state.mode = nextMode;
        syncRootAttributes();
    }

    function cancelPreview() {
        state.previewRequest?.abort();
        state.previewRequest = null;
        listEl.removeAttribute('aria-busy');
    }

    function resetFilter() {
        cancelPreview();
        showError();
        state.filter = 'all';
        state.preview = null;
        filtersEl?.querySelectorAll('[data-bell-filter]').forEach(button => {
            button.setAttribute('aria-pressed', String(button.dataset.bellFilter === 'all'));
        });
    }

    function displayPreview(result, advance = false) {
        const items = result.items.slice(0, MAX_VISIBLE_BELL_ITEMS).map(normalizeBellNotification).filter(Boolean);
        state.preview = { items };
        const enteringIds = advance && !isReducedMotion(win, doc) ? new Set(items.map(item => item.id)) : new Set();
        renderItemsList(items, { enteringIds });
    }

    async function showPreview(key, { refresh = false } = {}) {
        if (state.destroyed || state.mode !== 'dropdown') return;
        cancelPreview();
        state.filter = key;
        showError();
        filtersEl?.querySelectorAll('[data-bell-filter]').forEach(button => {
            button.setAttribute('aria-pressed', String(button.dataset.bellFilter === key));
        });
        if (!options.loadPreview || (key === 'all' && state.recentUnread.length)) {
            state.preview = null;
            renderItemsList(state.recentUnread);
            updateCountersView();
            return;
        }
        const request = new AbortController();
        state.previewRequest = request;
        if (!refresh || !state.preview) {
            state.preview = { items: [] };
            listEl.replaceChildren();
        }
        updateCountersView();
        listEl.setAttribute('aria-busy', 'true');
        const timeout = win.setTimeout(() => request.abort(), 8000);
        try {
            const result = await options.loadPreview(key, request.signal);
            if (request !== state.previewRequest) return;
            displayPreview(result);
            if (Number.isSafeInteger(result.unread_count) && result.unread_count !== unreadFor(key)) {
                // The panel may have overtaken the ambient poll (another tab, new mail).
                state.filterCounts[key] = result.unread_count;
                if (key === 'private_message') state.privateUnread = result.unread_count;
                if (key === 'all') state.allUnread = result.unread_count;
                onRequestRefresh?.({ allowPopup: false });
            }
        } catch {
            if (request !== state.previewRequest) return;
            showError('读取失败，点击当前分类重试');
            if (!state.preview.items.length) {
                const message = doc.createElement('p');
                message.className = 'lq-bell-float__empty';
                message.textContent = '暂时无法加载这类消息';
                listEl.replaceChildren(message);
            }
        } finally {
            win.clearTimeout(timeout);
            if (request === state.previewRequest) {
                state.previewRequest = null;
                listEl.removeAttribute('aria-busy');
                updateCountersView();
            }
        }
    }

    function refreshDropdown() {
        if (state.mode === 'dropdown') void showPreview(state.filter, { refresh: true });
    }

    function openDropdown() {
        if (state.destroyed) return;
        clearTimers();
        state.stateGeneration++;
        state.importance = 'normal';
        stopPopupCountdown();
        if (panelTitleEl) panelTitleEl.textContent = filtersEl ? '消息速览' : '未读消息';
        resetFilter();
        revealPanelForMode('dropdown');
        void showPreview('all');
        filtersEl?.querySelector('[aria-pressed="true"]')?.focus({ preventScroll: true });
        onRequestRefresh?.({ allowPopup: false });
    }

    function openPopup({ enteringIds = new Set(), importantFlash = false } = {}) {
        if (state.destroyed) return;
        if (state.preExpandTimer !== null) {
            win.clearTimeout(state.preExpandTimer);
            state.preExpandTimer = null;
        }
        if (!state.popupItems.length) {
            collapseToIdle();
            return;
        }
        state.stateGeneration++;
        const hasImportant = state.popupItems.some((item) => item.isImportant);
        state.importance = hasImportant ? 'important' : 'normal';
        if (panelTitleEl) {
            panelTitleEl.textContent = hasImportant ? '重要消息提醒' : '新消息提醒';
        }
        const alreadyPopup = state.mode === 'popup';
        renderItemsList(state.popupItems, { enteringIds });
        if (!alreadyPopup) {
            revealPanelForMode('popup');
        } else {
            syncRootAttributes();
            if (importantFlash && !isReducedMotion(win, doc)) {
                panelEl.classList.remove('is-important-flash');
                void panelEl.offsetWidth;
                panelEl.classList.add('is-important-flash');
                if (state.flashTimer !== null) win.clearTimeout(state.flashTimer);
                state.flashTimer = win.setTimeout(() => {
                    panelEl.classList.remove('is-important-flash');
                    state.flashTimer = null;
                }, 860);
            }
        }
        updateCountersView();
        restartPopupCountdown();
    }

    function collapseToIdle({ returnFocus = false } = {}) {
        if (state.destroyed) return;
        const wasOpen = state.mode === 'dropdown' || state.mode === 'popup';
        clearTimers();
        stopPopupCountdown();
        state.stateGeneration++;
        resetFilter();
        state.mode = 'idle';
        state.importance = 'normal';
        state.popupItems = [];
        panelEl.classList.remove('is-important-flash');
        syncRootAttributes();
        updateCountersView();

        if (!wasOpen || isReducedMotion(win, doc) || closeTransitionMs === 0) {
            panelEl.hidden = true;
        } else {
            const gen = state.stateGeneration;
            state.hidePanelTimer = win.setTimeout(() => {
                if (state.destroyed || state.stateGeneration !== gen || state.mode !== 'idle') return;
                panelEl.hidden = true;
                state.hidePanelTimer = null;
            }, closeTransitionMs);
        }
        if (returnFocus && triggerEl.isConnected) {
            triggerEl.focus({ preventScroll: true });
        }
    }

    function triggerIncomingNotifications(rawItems, { adjustCounts = false, fromSnapshot = false } = {}) {
        if (state.destroyed) return;
        const normalized = (Array.isArray(rawItems) ? rawItems : [rawItems])
            .map(normalizeBellNotification)
            .filter((item) => item && !isSocialChatNotification(item));
        if (!normalized.length) return;

        // Keep newest first.
        normalized.sort((a, b) => b.id - a.id);
        const audible = normalized.filter(item => !isSilentNotification(item));
        const enteringIds = new Set(audible.map((item) => item.id));
        const batchHasImportant = audible.some((item) => item.isImportant);

        if (adjustCounts) {
            const knownIds = new Set([
                ...state.recentUnread.map((item) => item.id),
                ...state.popupItems.map((item) => item.id),
            ]);
            for (const item of normalized) {
                if (knownIds.has(item.id)) continue;
                knownIds.add(item.id);
                state.allUnread += 1;
                if (item.isPrivate) state.privateUnread += 1;
                else state.notificationUnread += 1;
            }
            state.initialized = true;
        }

        for (const item of normalized) {
            if (item.id > state.highWaterId) state.highWaterId = item.id;
        }
        if (!fromSnapshot) {
            state.recentUnread = mergeTopNotifications(normalized, state.recentUnread, MAX_VISIBLE_BELL_ITEMS);
        }

        updateCountersView();
        if (state.mode === 'dropdown') {
            refreshDropdown();
            return;
        }
        if (!audible.length) return;

        state.popupItems = mergeTopNotifications(audible, state.popupItems, MAX_VISIBLE_BELL_ITEMS);

        if (state.mode === 'popup') {
            // Continuous stream: keep window open, push old messages down, reset 5s timer.
            openPopup({ enteringIds, importantFlash: batchHasImportant });
            return;
        }

        const reduced = isReducedMotion(win, doc);
        if (state.mode === 'pulsing-important') {
            // Already pulsing for important; newly arrived items join the pending popup batch.
            return;
        }
        if (state.mode === 'shaking-normal' && !batchHasImportant) {
            return;
        }

        if (state.preExpandTimer !== null) {
            win.clearTimeout(state.preExpandTimer);
            state.preExpandTimer = null;
        }
        state.stateGeneration++;
        const gen = state.stateGeneration;
        const nextPreState = batchHasImportant ? 'pulsing-important' : 'shaking-normal';
        state.mode = nextPreState;
        state.importance = batchHasImportant ? 'important' : 'normal';
        syncRootAttributes();
        updateCountersView();

        const waitMs = reduced
            ? 0
            : (batchHasImportant ? importantPulseMs : normalShakeMs);

        if (waitMs <= 0) {
            openPopup({ enteringIds });
            return;
        }

        state.preExpandTimer = win.setTimeout(() => {
            state.preExpandTimer = null;
            if (state.destroyed || state.stateGeneration !== gen) return;
            openPopup({ enteringIds });
        }, waitMs);
    }

    function applyCounts(summary) {
        Object.assign(state, extractBellCounts(summary));
        if (summary?.bell_unread_counts || !state.allUnread) {
            state.filterCounts = { ...summary?.bell_unread_counts };
        }
    }

    function applyServerSnapshot(payload, { allowPopup = true } = {}) {
        if (state.destroyed) return;
        const response = payload && typeof payload === 'object' ? payload : {};
        const oldCount = state.allUnread;
        const oldRecent = state.recentUnread;
        const oldFiltered = unreadFor(state.filter);
        applyCounts(response.summary);

        const rawRecent = Array.isArray(response.recent_unread)
            ? response.recent_unread
            : (response.latest_unread ? [response.latest_unread] : []);
        const normalizedRecent = rawRecent
            .map(normalizeBellNotification)
            .filter(Boolean)
            .slice(0, MAX_VISIBLE_BELL_ITEMS);

        const changed = oldCount !== state.allUnread || oldFiltered !== unreadFor(state.filter)
            || oldRecent.length !== normalizedRecent.length
            || normalizedRecent.some((item, i) => item.id !== oldRecent[i]?.id || item.createdAt !== oldRecent[i]?.createdAt
                || item.title !== oldRecent[i]?.title || item.bodyPreview !== oldRecent[i]?.bodyPreview);
        const maxSeenInBatch = normalizedRecent.reduce((maxId, item) => Math.max(maxId, item.id), 0);

        if (response.preview) {
            // The mutation returns the next page. A later filter choice or close wins.
            state.initialized = true;
            state.highWaterId = Math.max(state.highWaterId, maxSeenInBatch);
            state.recentUnread = normalizedRecent;
            if (state.mode === 'dropdown') {
                if (state.filter === response.preview.filter) {
                    cancelPreview();
                    displayPreview(response.preview, true);
                } else {
                    refreshDropdown();
                }
            }
            updateCountersView();
            return;
        }

        if (!state.initialized) {
            state.initialized = true;
            state.highWaterId = maxSeenInBatch;
            state.recentUnread = normalizedRecent;
            updateCountersView();
            if (changed) refreshDropdown();
            if (state.allUnread <= 0 && (state.mode === 'popup' || state.mode === 'pulsing-important' || state.mode === 'shaking-normal')) {
                collapseToIdle();
            }
            return;
        }

        const prevHighWater = state.highWaterId;
        state.recentUnread = normalizedRecent;
        if (maxSeenInBatch > state.highWaterId) {
            state.highWaterId = maxSeenInBatch;
        }

        updateCountersView();

        if (state.allUnread <= 0) {
            if (state.mode === 'dropdown') {
                if (changed) refreshDropdown();
            } else if (state.mode !== 'idle') {
                collapseToIdle();
            }
            return;
        }

        const freshPopups = allowPopup
            ? rawRecent.slice(0, MAX_VISIBLE_BELL_ITEMS).filter(item => item?.id > prevHighWater
                && !isSocialChatNotification(item) && !isSilentNotification(item))
            : [];

        if (freshPopups.length > 0) {
            triggerIncomingNotifications(freshPopups, { fromSnapshot: true });
        } else if (changed) {
            refreshDropdown();
        }
    }

    function applySummaryEvent(summary) {
        if (state.destroyed) return;
        applyCounts(summary);
        state.initialized = true;
        updateCountersView();
        if (state.mode === 'dropdown' && state.allUnread > 0) {
            if (state.filter !== 'all') refreshDropdown();
            else onRequestRefresh?.({ allowPopup: false });
        }
        if (state.allUnread <= 0) {
            state.recentUnread = [];
            if (state.mode === 'dropdown') {
                refreshDropdown();
            } else if (state.mode !== 'idle') {
                collapseToIdle();
            }
        }
    }

    function markItemReadLocally(itemId) {
        const id = safeCount(itemId);
        if (!id) return;
        const existing = state.recentUnread.find((entry) => entry.id === id)
            || state.popupItems.find((entry) => entry.id === id)
            || state.preview?.items.find((entry) => entry.id === id);
        if (!existing?.isUnread) return;
        if (state.preview) state.preview.items = state.preview.items.filter(item => item.id !== id);
        if (state.filterCounts[state.filter] > 0) state.filterCounts[state.filter]--;
        state.recentUnread = state.recentUnread.filter((entry) => entry.id !== id);
        state.popupItems = state.popupItems.filter((entry) => entry.id !== id);
        if (state.allUnread > 0) state.allUnread = Math.max(0, state.allUnread - 1);
        if (existing.isPrivate && state.privateUnread > 0) {
            state.privateUnread = Math.max(0, state.privateUnread - 1);
        } else if (!existing.isPrivate && state.notificationUnread > 0) {
            state.notificationUnread = Math.max(0, state.notificationUnread - 1);
        }
        updateCountersView();
    }

    const handleTriggerClick = (event) => {
        event.preventDefault();
        if (state.mode === 'dropdown') {
            collapseToIdle({ returnFocus: true });
        } else {
            openDropdown();
        }
    };

    const handleCloseClick = (event) => {
        event.preventDefault();
        collapseToIdle({ returnFocus: true });
    };

    const handleListClick = (event) => {
        const itemLink = event.target?.closest?.('[data-bell-item-id]');
        if (!itemLink) return;
        const itemId = safeCount(itemLink.dataset.bellItemId);
        if (!itemId) return;
        markItemReadLocally(itemId);
        const modifiedClick = event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey;
        if (modifiedClick) {
            // New-tab open: server /open marks it read; refresh counts shortly in this tab too.
            onMarkReadBackground?.(itemId);
            if (state.mode === 'dropdown') {
                renderItemsList(visibleItems());
            } else if (state.mode === 'popup') {
                if (state.popupItems.length) renderItemsList(state.popupItems);
                else collapseToIdle();
            }
            return;
        }
        // Standard left-click follows item.openUrl (/message-center/notifications/{id}/open),
        // which atomically marks the notification read in DB and 303-redirects straight to
        // the target page without routing through the inbox list.
        collapseToIdle();
    };

    async function handleMarkCurrent() {
        if (state.destroyed || state.marking || state.previewRequest || !options.markCurrent
            || !['popup', 'dropdown'].includes(state.mode) || !unreadFor(state.filter)) return;
        const ids = unreadIds();
        if (!ids.length) return;
        const key = state.filter;
        // Pin an automatic preview while reading. Only submit the cards that were
        // visible on click, even if a poll or a new notification arrives meanwhile.
        if (state.mode === 'popup') {
            stopPopupCountdown();
            state.preview = { items: state.popupItems };
            state.popupItems = [];
            state.importance = 'normal';
            if (panelTitleEl) panelTitleEl.textContent = '消息速览';
            revealPanelForMode('dropdown');
        }
        state.marking = true;
        showError();
        updateCountersView();
        try {
            const result = await options.markCurrent(key, ids);
            if (state.destroyed) return;
            applyServerSnapshot(result, { allowPopup: false });
        } catch {
            if (!state.destroyed && state.mode === 'dropdown' && state.filter === key) {
                showError('标记失败，请重试');
            }
        } finally {
            state.marking = false;
            if (!state.destroyed) updateCountersView();
        }
    }

    const handleFilter = event => {
        const button = event.target.closest('[data-bell-filter]');
        if (button) void showPreview(button.dataset.bellFilter);
    };
    const handleSettings = () => {
        collapseToIdle({ returnFocus: true });
        void options.openSettings?.();
    };
    const handleChatAttention = event => {
        if (state.mode !== 'idle' || isReducedMotion(win, doc)) return;
        const strong = ['strong', 'email'].includes(event.detail);
        shell.dataset.bellState = strong ? 'pulsing-important' : 'shaking-normal';
        win.clearTimeout(state.flashTimer);
        state.flashTimer = win.setTimeout(() => {
            if (state.mode === 'idle') syncRootAttributes();
        }, strong ? importantPulseMs : normalShakeMs);
    };

    const handleDocumentPointerDown = (event) => {
        if (state.mode !== 'dropdown' && state.mode !== 'popup') return;
        if (shell.contains(event.target)) return;
        collapseToIdle();
    };

    const handleDocumentKeyDown = (event) => {
        if (event.key !== 'Escape') return;
        if (state.mode === 'dropdown' || state.mode === 'popup') {
            event.preventDefault();
            collapseToIdle({ returnFocus: true });
        }
    };

    triggerEl.addEventListener('click', handleTriggerClick);
    closeEl?.addEventListener('click', handleCloseClick);
    listEl.addEventListener('click', handleListClick);
    doc.addEventListener('pointerdown', handleDocumentPointerDown);
    if (!layerLease) doc.addEventListener('keydown', handleDocumentKeyDown);
    markCurrentEl?.addEventListener('click', handleMarkCurrent);
    filtersEl?.addEventListener('click', handleFilter);
    settingsEl?.addEventListener('click', handleSettings);
    doc.addEventListener('message-center:chat-attention', handleChatAttention);

    syncRootAttributes();
    updateCountersView();

    const controller = {
        getState: () => ({
            mode: state.mode,
            importance: state.importance,
            allUnread: state.allUnread,
            notificationUnread: state.notificationUnread,
            privateUnread: state.privateUnread,
            recentUnread: [...state.recentUnread],
            popupItems: [...state.popupItems],
        }),
        applyServerSnapshot,
        applySummaryEvent,
        pushNotifications: (items, opts = {}) => triggerIncomingNotifications(items, { adjustCounts: true, ...opts }),
        openDropdown,
        collapseToIdle,
        destroy() {
            if (state.destroyed) return;
            cancelPreview();
            layerLease?.destroy();
            markCurrentEl?.removeEventListener('click', handleMarkCurrent);
            filtersEl?.removeEventListener('click', handleFilter);
            settingsEl?.removeEventListener('click', handleSettings);
            doc.removeEventListener('message-center:chat-attention', handleChatAttention);
            state.destroyed = true;
            clearTimers();
            triggerEl.removeEventListener('click', handleTriggerClick);
            closeEl?.removeEventListener('click', handleCloseClick);
            listEl.removeEventListener('click', handleListClick);
            doc.removeEventListener('pointerdown', handleDocumentPointerDown);
            doc.removeEventListener('keydown', handleDocumentKeyDown);
        },
    };

    shell.__lqFloatingBell = controller;
    return controller;
}
