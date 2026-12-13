import { getLayerSystem } from './lq/layer.js';
import { apiFetch } from './api.js';
import { createAmbientPoll } from './ambient_poll.js';
import { createMessageBellTargets } from './message_center_bell_dom.js';
import { isSilentNotification, isSocialChatNotification } from './message_notification_policy.js';
import {
    createFloatingBellController,
    extractBellCounts,
    formatBellBadgeCount,
} from './message_center_bell_controller.js';

const RUNTIME_KEY = Symbol.for('lanshare.floating-bell.runtime');

function initMessageCenterBellRuntime() {
    if (document[RUNTIME_KEY]) {
        return document[RUNTIME_KEY];
    }

    const floatingShell = document.querySelector('[data-lq-floating-bell]');
    const allBellShells = Array.from(document.querySelectorAll('[data-message-center-bell-shell]'));
    const legacyShells = allBellShells.filter((shell) => !shell.hasAttribute('data-lq-floating-bell'));
    const passiveCountNodes = Array.from(document.querySelectorAll('[data-message-center-bell-passive-count]'));
    const passiveCaptionNodes = Array.from(document.querySelectorAll('[data-message-center-bell-passive-caption]'));
    const getBellNodes = createMessageBellTargets();

    const blogEntries = Array.from(document.querySelectorAll('[data-blog-topbar-entry]'));
    const blogCountNodes = Array.from(document.querySelectorAll('[data-blog-today-count]'));
    const blogCaptionNodes = Array.from(document.querySelectorAll('[data-blog-topbar-caption]'));

    const legacyBellState = {
        initialized: false,
        lastUnreadTotal: 0,
        latestUnreadId: 0,
        hideTimer: null,
    };

    function activeLegacyBellShells() {
        return legacyShells.filter((shell) => shell.dataset.messageCenterBellManaged !== 'react');
    }

    function legacyBlogEntries() {
        return blogEntries.filter((entry) => entry.dataset.blogTopbarManaged !== 'react');
    }

    function legacyBlogCountNodes() {
        return blogCountNodes.filter((node) => node.dataset.blogTopbarManaged !== 'react');
    }

    function legacyBlogCaptionNodes() {
        return blogCaptionNodes.filter((node) => node.dataset.blogTopbarManaged !== 'react');
    }

    function updatePassiveNodes(summary) {
        const { allUnread } = extractBellCounts(summary);
        const countText = formatBellBadgeCount(allUnread);
        const captionText = allUnread > 0 ? `未读 ${countText} 条` : '通知与私信';
        for (const node of passiveCountNodes) {
            node.hidden = allUnread <= 0;
            node.textContent = allUnread > 0 ? countText : '0';
        }
        for (const node of passiveCaptionNodes) {
            node.textContent = captionText;
        }
    }

    function updateLegacyShells(summary) {
        const activeShells = activeLegacyBellShells();
        if (!activeShells.length) return;
        const { allUnread } = extractBellCounts(summary);
        const countText = formatBellBadgeCount(allUnread);
        const captionText = allUnread > 0 ? `未读 ${countText} 条` : '通知与私信';
        activeShells.forEach((shell) => {
            const { bell: bellNode, count: countNode, caption: captionNode } = getBellNodes(shell);
            bellNode?.classList.toggle('is-unread', allUnread > 0);
            if (bellNode) {
                bellNode.setAttribute(
                    'aria-label',
                    allUnread > 0 ? `打开通知中心，${countText} 条未读消息` : '打开通知中心',
                );
            }
            if (captionNode) captionNode.textContent = captionText;
            if (countNode) {
                countNode.hidden = allUnread <= 0;
                countNode.textContent = allUnread > 0 ? countText : '0';
            }
        });
    }

    function hideLegacyBellToast(immediate = false) {
        const toastNode = activeLegacyBellShells()[0]?.querySelector('[data-message-center-bell-toast]');
        if (!toastNode) return;
        window.clearTimeout(legacyBellState.hideTimer);
        legacyBellState.hideTimer = null;
        if (immediate) {
            toastNode.classList.remove('is-visible');
            toastNode.hidden = true;
            return;
        }
        toastNode.classList.remove('is-visible');
        window.setTimeout(() => {
            if (!toastNode.classList.contains('is-visible')) {
                toastNode.hidden = true;
            }
        }, 180);
    }

    function showLegacyBellToast(notification) {
        const shell = activeLegacyBellShells()[0];
        if (!shell || !notification) return;
        const toastNode = shell.querySelector('[data-message-center-bell-toast]');
        const bodyNode = shell.querySelector('[data-message-center-bell-toast-body]');
        const metaNode = shell.querySelector('[data-message-center-bell-toast-meta]');
        if (!toastNode || !bodyNode || !metaNode) return;
        const actorName = String(notification.actor_display_name || '').trim();
        const categoryLabel = String(notification.category_label || '消息').trim();
        const title = String(notification.title || '').trim();
        bodyNode.textContent = actorName ? `收到来自 ${actorName} 的新信息` : '收到一条新的系统信息';
        metaNode.textContent = title || `${categoryLabel} 已更新`;
        toastNode.hidden = false;
        window.requestAnimationFrame(() => toastNode.classList.add('is-visible'));
        window.clearTimeout(legacyBellState.hideTimer);
        legacyBellState.hideTimer = window.setTimeout(() => hideLegacyBellToast(), 5000);
    }

    function syncLegacyBellState(summary, latestUnread, { allowPopup }) {
        if (!activeLegacyBellShells().length) return;
        const { allUnread } = extractBellCounts(summary);
        const latestUnreadId = Number(latestUnread?.id || 0);
        const shouldPopup = Boolean(
            allowPopup
            && latestUnread
            && !isSilentNotification(latestUnread) && !isSocialChatNotification(latestUnread)
            && allUnread > 0
            && (
                !legacyBellState.initialized
                || latestUnreadId > legacyBellState.latestUnreadId
                || allUnread > legacyBellState.lastUnreadTotal
            ),
        );
        legacyBellState.initialized = true;
        legacyBellState.lastUnreadTotal = allUnread;
        legacyBellState.latestUnreadId = Math.max(legacyBellState.latestUnreadId, latestUnreadId);
        if (allUnread <= 0) {
            hideLegacyBellToast(true);
            return;
        }
        if (shouldPopup) {
            showLegacyBellToast(latestUnread);
        }
    }

    let bellRevision = 0;
    let allowBellPopup = false;
    let floatingController = null;

    const hasBellTarget = () => Boolean(floatingController || activeLegacyBellShells().length > 0 || passiveCountNodes.length > 0);

    const bellPoll = createAmbientPoll(async (signal) => {
        const revision = bellRevision;
        try {
            const response = await apiFetch('/api/message-center/summary?recent_limit=5', { silent: true, signal });
            if (signal.aborted || revision !== bellRevision || !hasBellTarget()) return;
            const summary = response?.summary || {};
            updatePassiveNodes(summary);
            if (floatingController) {
                floatingController.applyServerSnapshot(response, { allowPopup: allowBellPopup });
            }
            updateLegacyShells(summary);
            syncLegacyBellState(summary, response?.latest_unread || null, { allowPopup: allowBellPopup });
        } finally {
            allowBellPopup = true;
        }
    }, { intervalMs: 15000, active: () => !document.hidden && hasBellTarget() });

    function refreshBell(options = {}) {
        allowBellPopup = bellPoll.inFlight ? allowBellPopup && options.allowPopup !== false : options.allowPopup !== false;
        return bellPoll.refresh();
    }

    if (floatingShell) {
        const tools = floatingShell.closest('[data-bell-tools]');
        const ai = document.getElementById('ai-chat-fab');
        if (tools && ai) {
            ai.classList.replace('lq-btn--glass', 'lq-btn--ghost');
            tools.append(ai);
        }
        floatingController = createFloatingBellController(floatingShell, {
            layer: getLayerSystem(document),
            loadPreview: (key, signal) => apiFetch('/api/message-center/preview?filter=' + encodeURIComponent(key),
                { silent: true, signal }),
            markCurrent: async (filter, notification_ids) => {
                bellRevision++;
                try {
                    const result = await apiFetch('/api/message-center/preview/read', {
                        method: 'POST', body: { filter, notification_ids }, silent: true, timeoutMs: 15000,
                    });
                    updatePassiveNodes(result.summary);
                    updateLegacyShells(result.summary);
                    window.dispatchEvent(new CustomEvent('message-center:preview-read', {
                        detail: { summary: result.summary, ids: notification_ids },
                    }));
                    return result;
                } finally {
                    // Discard any older poll started before the write was acknowledged.
                    bellRevision++;
                }
            },
            openSettings: async () => {
                const { openNotificationSettings } = await import('./message_center_preferences.js');
                await openNotificationSettings();
            },
            onRequestRefresh: (opts) => {
                void refreshBell(opts);
            },
            onMarkReadBackground: () => {
                window.setTimeout(() => {
                    void refreshBell({ allowPopup: false });
                }, 400);
            },
        });
    }

    function updateBlogTopbar(summary) {
        const activeBlogEntries = legacyBlogEntries();
        const activeBlogCountNodes = legacyBlogCountNodes();
        const activeBlogCaptionNodes = legacyBlogCaptionNodes();
        const todayNewCount = Math.max(0, Number(summary?.today_new_count || 0));
        const followingCount = Math.max(0, Number(summary?.following_unread_count || 0));
        const capped = (count) => (count > 99 ? '99+' : String(count));
        const hasBadge = followingCount > 0 || todayNewCount > 0;
        const countText = followingCount > 0 ? capped(followingCount) : (todayNewCount > 99 ? '+99' : `+${todayNewCount}`);
        const phrase = followingCount > 0
            ? `关注更新 ${followingCount} 篇`
            : `今日新增 ${todayNewCount} 篇`;
        let captionText = '观点与交流';
        if (followingCount > 0) captionText = `关注更新 ${capped(followingCount)}`;
        else if (todayNewCount > 0) captionText = `今日新增 ${capped(todayNewCount)} 篇`;

        activeBlogEntries.forEach((entry) => {
            entry.classList.toggle('has-new-count', hasBadge);
            entry.setAttribute('aria-label', hasBadge ? `打开博客，${phrase}` : '打开博客');
            entry.title = hasBadge ? `博客：${phrase}` : '博客';
        });
        activeBlogCaptionNodes.forEach((captionNode) => {
            captionNode.textContent = captionText;
        });
        activeBlogCountNodes.forEach((countNode) => {
            countNode.hidden = !hasBadge;
            countNode.textContent = hasBadge ? countText : '+0';
        });
    }

    function hasLegacyBlogNodes() {
        return legacyBlogEntries().length > 0 || legacyBlogCountNodes().length > 0 || legacyBlogCaptionNodes().length > 0;
    }

    const blogPoll = createAmbientPoll(async (signal) => {
        const requestedAt = Date.now();
        const response = await apiFetch('/api/blog/summary', { silent: true, signal });
        if (signal.aborted || !hasLegacyBlogNodes()) return;
        const summary = response?.summary || {};
        updateBlogTopbar(summary);
        const detail = {
            todayNewCount: Math.max(0, Number(summary.today_new_count || 0)),
            followingUnreadCount: Math.max(0, Number(summary.following_unread_count || 0)),
            requestedAt,
        };
        window.__lanshareBlogSummary = detail;
        window.dispatchEvent(new CustomEvent('blog:summary', { detail }));
    }, { intervalMs: 60000, active: () => !document.hidden && hasLegacyBlogNodes() });

    const refreshBlogTopbar = () => blogPoll.refresh();

    if (floatingController || legacyShells.length > 0 || passiveCountNodes.length > 0) {
        legacyShells.forEach((shell) => {
            getBellNodes(shell).bell?.addEventListener('click', () => hideLegacyBellToast(true));
        });

        // Floating bell starts right away; legacy fallback waits briefly for React island handoff.
        bellPoll.start(floatingController ? 120 : 500 + Math.random() * 500);

        document.addEventListener('visibilitychange', () => {
            if (!document.hidden) {
                void refreshBell({ allowPopup: true });
            }
        });

        window.addEventListener('message-center:summary-updated', (event) => {
            bellRevision++;
            const summary = event.detail || {};
            updatePassiveNodes(summary);
            if (floatingController) {
                floatingController.applySummaryEvent(summary);
            }
            updateLegacyShells(summary);
            const { allUnread } = extractBellCounts(summary);
            legacyBellState.initialized = true;
            legacyBellState.lastUnreadTotal = allUnread;
            if (allUnread <= 0) {
                legacyBellState.latestUnreadId = 0;
                hideLegacyBellToast(true);
            }
        });

        window.addEventListener('message-center:refresh-requested', (event) => {
            const detail = event instanceof CustomEvent ? event.detail || {} : {};
            void refreshBell({ allowPopup: detail.allowPopup !== false });
        });

        window.addEventListener('message-center:bell-push', (event) => {
            const detail = event instanceof CustomEvent ? event.detail || {} : {};
            if (!floatingController) return;
            bellRevision++;
            if (detail.summary) {
                updatePassiveNodes(detail.summary);
                floatingController.applySummaryEvent(detail.summary);
            }
            const items = Array.isArray(detail.notifications)
                ? detail.notifications
                : (detail.notification ? [detail.notification] : []);
            if (items.length > 0) {
                floatingController.pushNotifications(items, { adjustCounts: !detail.summary });
            }
        });
    }

    if (blogEntries.length > 0 || blogCountNodes.length > 0) {
        blogPoll.start(1500);
        document.addEventListener('visibilitychange', () => {
            if (!document.hidden) {
                void refreshBlogTopbar();
            }
        });
    }

    // Floating bell owns window.refreshMessageCenterBell when present.
    if (floatingController || typeof window.refreshMessageCenterBell !== 'function') {
        window.refreshMessageCenterBell = refreshBell;
    }
    if (typeof window.refreshBlogTopbar !== 'function') {
        window.refreshBlogTopbar = refreshBlogTopbar;
    }

    const runtime = {
        floatingController,
        refreshBell,
        dispose() {
            bellPoll.dispose();
            blogPoll.dispose();
            floatingController?.destroy();
            if (document[RUNTIME_KEY] === runtime) {
                delete document[RUNTIME_KEY];
            }
        },
    };
    document[RUNTIME_KEY] = runtime;

    window.addEventListener('pagehide', (event) => {
        if (!event.persisted) {
            runtime.dispose();
        }
    });

    return runtime;
}

initMessageCenterBellRuntime();
