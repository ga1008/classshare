import { apiFetch } from './api.js';
import { adoptDomainControl } from './lq/domain-controls.js';
import { escapeHtml, formatDate, showToast } from './ui.js';
import { createEmojiPicker } from './emoji_picker.js';
import { bindIconTooltips } from './lq_icon_tips.js';
import {
    buildSentAttachmentsMarkup,
    classifyAttachment,
    extractClipboardFiles,
    formatAttachmentBytes,
    getAttachmentTypeSvg,
    openAttachmentPreviewModal,
} from './chat_attachment_preview.js';
import { openPrivateMessageReportModal } from './private_message_report.js';
import { openPrivateBlocksModal } from './private_message_blocks_modal.js';
import { bindChatComposerSplitter } from './lq_chat_splitter.js';
import {
    ChatImagePreviewController,
    getChatImageAttachmentDisplayMeta,
    getChatImageAttachmentOriginalUrl,
    getChatImageAttachmentPreviewUrl,
    getChatImageAttachmentThumbnailUrl,
    normalizeChatImageAttachment,
} from './chat_image_preview.js';

const app = document.querySelector('[data-message-center-app]');

if (app) {
    const lqEnabled = app.hasAttribute('data-lq-messages');
    const [lqPresentation, lqContent, lqForms, lqSelection, lqTables] = lqEnabled
        ? await Promise.all([
            import('./lq/components.js'),
            import('./lq/content.js'),
            import('./lq/forms.js'),
            import('./lq/selection.js'),
            import('./lq/tables.js'),
        ])
        : [null, null, null, null, null];
    // Blog cards (inline reply, stacks) only exist in the LQ notification view.
    const blogUi = lqEnabled ? await import('./message_center_blog.js') : null;
    const PRIVATE_TAB = 'private_message';
    const DEFAULT_PAGE_SIZE = 20;
    const DEFAULT_CONTACT_PAGE_SIZE = 50;
    const MIN_PAGE_SIZE = 1;
    const MAX_PAGE_SIZE = 200;
    const PAGE_SIZE_PRESETS = [10, 20, 50, 100];
    const PAGE_SIZE_STORAGE_KEY = 'lanshare:mc-page-size';
    const CONTACT_PAGE_SIZE_STORAGE_KEY = 'lanshare:mc-contact-page-size';
    const WORKSPACE_EVENT = 'lanshare:message-center-workspace-change';
    const WORKSPACE_COMMAND_EVENT = 'lanshare:message-center-workspace-command';
    const AI_JOB_POLL_INTERVAL_MS = 2200;
    const PRIVATE_ATTACHMENT_MAX_BYTES = 100 * 1024 * 1024;
    const PRIVATE_ATTACHMENT_LIMIT = 8;
    const ACTIVE_AI_JOB_STATUSES = new Set(['pending', 'running']);
    const PRIVATE_IMAGE_TYPES = new Set(['image/png', 'image/jpeg', 'image/gif', 'image/webp']);
    const appMode = app.dataset.messageCenterMode || 'full';
    const isNotificationsMode = appMode === 'notifications';
    const isPrivateMode = appMode === 'private';

    function clampPageSize(raw, fallback = DEFAULT_PAGE_SIZE) {
        const parsed = Number.parseInt(String(raw ?? ''), 10);
        if (!Number.isFinite(parsed) || parsed < MIN_PAGE_SIZE) return fallback;
        return Math.min(parsed, MAX_PAGE_SIZE);
    }

    function readStoredPageSize(key, fallback = DEFAULT_PAGE_SIZE) {
        try {
            const raw = window.localStorage.getItem(key);
            if (raw != null && raw !== '') return clampPageSize(raw, fallback);
        } catch (_) { /* storage unavailable */ }
        return fallback;
    }

    function saveStoredPageSize(key, value) {
        try {
            window.localStorage.setItem(key, String(clampPageSize(value)));
        } catch (_) { /* storage unavailable */ }
    }

    const initialUrlParams = new URLSearchParams(window.location.search);
    const initialPage = Math.max(1, Number.parseInt(initialUrlParams.get('page') || '1', 10) || 1);
    const initialPageSize = initialUrlParams.has('page_size')
        ? clampPageSize(initialUrlParams.get('page_size'), DEFAULT_PAGE_SIZE)
        : readStoredPageSize(PAGE_SIZE_STORAGE_KEY, DEFAULT_PAGE_SIZE);

    const tabsEl = document.getElementById('message-center-tabs');
    const searchEl = document.getElementById('message-center-search');
    const filterEl = document.getElementById('message-center-filter');
    const markReadEl = document.getElementById('message-center-mark-read');
    const feedShellEl = document.getElementById('message-center-feed-shell');
    const feedEl = document.getElementById('message-center-feed');
    const paginationEl = document.getElementById('message-center-pagination');
    const privatePanelEl = document.getElementById('message-center-private-panel');
    const privateUnreadBadgeEl = document.getElementById('message-center-private-unread-badge');
    const contactsPaginationEl = document.getElementById('message-center-contacts-pagination');
    for (const panel of [feedShellEl || feedEl, privatePanelEl]) if (panel) panel.dataset.lqPanelPresence = '';
    const contactSearchEl = document.getElementById('message-center-contact-search');
    const contactSelectEl = document.getElementById('message-center-contact-select');
    const contactCurrentEl = document.getElementById('message-center-contact-current');
    const blockListEl = document.getElementById('message-center-block-list');
    const conversationHeaderEl = document.getElementById('message-center-conversation-header');
    const conversationBodyEl = document.getElementById('message-center-conversation-body');
    const composeFormEl = document.getElementById('message-center-compose-form');
    const composeInputEl = document.getElementById('message-center-compose-input');
    const emojiTriggerEl = document.getElementById('message-center-emoji-trigger');
    const imageTriggerEl = document.getElementById('message-center-image-trigger');
    const fileTriggerEl = document.getElementById('message-center-file-trigger');
    const imageInputEl = document.getElementById('message-center-image-input');
    const fileInputEl = document.getElementById('message-center-file-input');
    const attachmentPreviewEl = document.getElementById('message-center-attachment-preview');
    const composeSubmitButtonEl = composeFormEl?.querySelector('[data-send-button]');
    const composeSubmitLabelEl = composeSubmitButtonEl?.querySelector('.message-center-compose-submit__label, .lq-btn__label');
    const composeCooldownEl = composeFormEl?.querySelector('[data-send-cooldown]');
    const composeHintEl = lqEnabled ? document.getElementById('message-center-compose-hint') : null;
    const recentContactsEl = lqEnabled ? document.getElementById('message-center-recent-contacts') : null;
    const unreadToggleEl = document.getElementById('message-center-unread-toggle');
    const blocksToggleEl = app.querySelector('[data-private-blocks-toggle]');
    const blocksDetailsEl = document.getElementById('message-center-blocks-details');
    const mobileBackEl = app.querySelector('[data-mobile-back-list]');
    const conversationStageEl = privatePanelEl?.querySelector('.lq-chat-workspace__stage') || null;
    const composerContainerEl = composeFormEl?.closest('.lq-chat-composer') || null;
    const splitterEl = privatePanelEl?.querySelector('[data-chat-splitter]') || null;
    const jumpBottomEl = privatePanelEl?.querySelector('[data-chat-jump-bottom]') || null;
    const dropOverlayEl = privatePanelEl?.querySelector('[data-chat-drop-overlay]') || null;
    const searchCountEl = privatePanelEl?.querySelector('[data-chat-search-count]') || null;
    // Forms only measures this input; the original controller owns submission.
    const formPresentation = lqEnabled ? lqForms.enhanceForms(composeFormEl) : null;
    // Keep the native select as the controller's value owner. In private mode the
    // compact icon toggle drives filterEl directly so no combobox chrome is injected.
    const filterPresentation = (lqEnabled && !isPrivateMode) ? lqSelection.bindSelection(filterEl, { label: '阅读状态' }) : null;
    const iconTooltips = lqEnabled ? bindIconTooltips(app, { hoverDelay: 500 }) : null;
    const composerSplitter = (isPrivateMode && splitterEl && conversationStageEl && composerContainerEl)
        ? bindChatComposerSplitter({
            stageEl: conversationStageEl,
            splitterEl,
            composerEl: composerContainerEl,
        })
        : null;
    let activeBlocksModal = null;
    const unreadTotalEl = document.getElementById('message-center-unread-total');
    const currentTabLabelEl = document.getElementById('message-center-current-tab-label');
    const contactTotalEl = document.getElementById('message-center-contact-total');
    const blockCountEl = document.getElementById('message-center-block-count');

    const SVG_USER_X = '<svg class="lq-icon" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><line x1="17" x2="22" y1="8" y2="13"/><line x1="22" x2="17" y1="8" y2="13"/></svg>';
    const SVG_USER_CHECK = '<svg class="lq-icon" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><polyline points="16 11 18 13 22 9"/></svg>';
    const SVG_FLAG = '<svg class="lq-icon" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1z"/><line x1="4" x2="4" y1="22" y2="15"/></svg>';
    const SVG_BOT = '<svg class="lq-icon" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M12 8V4H8"/><rect width="16" height="12" x="4" y="8" rx="2"/><path d="M2 14h2"/><path d="M20 14h2"/><path d="M15 13v2"/><path d="M9 13v2"/></svg>';
    const SVG_CLOSE = '<svg class="lq-icon" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>';

    function formatCompactTime(rawValue) {
        if (!rawValue) return '';
        const text = String(rawValue).trim();
        const normalized = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(text) ? text.replace(' ', 'T') : text;
        const date = new Date(normalized);
        if (Number.isNaN(date.getTime())) return '';
        const now = new Date();
        const pad = (n) => String(n).padStart(2, '0');
        if (date.getFullYear() === now.getFullYear() && date.getMonth() === now.getMonth() && date.getDate() === now.getDate()) {
            return `${pad(date.getHours())}:${pad(date.getMinutes())}`;
        }
        if (date.getFullYear() === now.getFullYear()) {
            return `${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
        }
        return `${String(date.getFullYear()).slice(-2)}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
    }

    function parseLocalDate(rawValue) {
        if (!rawValue) return null;
        const text = String(rawValue).trim();
        const normalized = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(text) ? text.replace(' ', 'T') : text;
        const date = new Date(normalized);
        return Number.isNaN(date.getTime()) ? null : date;
    }

    function extractLocalDateKey(rawValue) {
        const date = parseLocalDate(rawValue);
        if (!date) return '';
        const pad = (n) => String(n).padStart(2, '0');
        return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
    }

    function formatDateDividerLabel(rawValue) {
        const date = parseLocalDate(rawValue);
        if (!date) return '';
        const now = new Date();
        const startOfDay = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
        const diffDays = Math.round((startOfDay(now) - startOfDay(date)) / 86400000);
        if (diffDays === 0) return '今天';
        if (diffDays === 1) return '昨天';
        if (date.getFullYear() === now.getFullYear()) {
            return `${date.getMonth() + 1}月${date.getDate()}日`;
        }
        return `${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日`;
    }

    function isContacted(contact) {
        return Boolean(String(contact?.last_message_at || '').trim()) || Number(contact?.unread_count || 0) > 0;
    }

    function getDraftSummaryForContact(contact) {
        if (!contact?.identity) return '';
        const key = conversationViewKey(contact.identity, contact.class_offering_id);
        const draft = state.drafts.get(key);
        if (!draft) return '';
        const text = String(draft.text || '').replace(/\s+/g, ' ').trim();
        if (text) return text;
        if (Array.isArray(draft.attachments) && draft.attachments.length > 0) {
            return `[附件 × ${draft.attachments.length}]`;
        }
        return '';
    }

    function syncJumpBottomButton() {
        if (!jumpBottomEl || !conversationBodyEl) return;
        const distanceFromBottom = conversationBodyEl.scrollHeight - conversationBodyEl.scrollTop - conversationBodyEl.clientHeight;
        jumpBottomEl.hidden = !(conversationReady() && distanceFromBottom > 180);
    }

    function syncUnreadToggleVisual() {
        if (!unreadToggleEl) return;
        const isUnread = state.filterKey === 'unread';
        unreadToggleEl.setAttribute('aria-pressed', String(isUnread));
        unreadToggleEl.classList.toggle('is-active', isUnread);
        const tip = isUnread ? '显示全部会话' : '仅看未读';
        unreadToggleEl.setAttribute('aria-label', tip);
        unreadToggleEl.setAttribute('data-lq-tip', tip);
    }

    const state = {
        summary: { unread_total: 0, tabs: [], filters: [] },
        contacts: [],
        blocks: [],
        items: [],
        page: initialPage,
        pageSize: initialPageSize,
        totalItemsCount: 0,
        totalPages: 0,
        contactPage: 1,
        contactPageSize: readStoredPageSize(CONTACT_PAGE_SIZE_STORAGE_KEY, DEFAULT_CONTACT_PAGE_SIZE),
        conversation: null,
        aiReplyJob: null,
        currentTab: isPrivateMode ? PRIVATE_TAB : (app.dataset.initialTab || 'all'),
        currentContact: app.dataset.initialContact || '',
        currentScope: normalizeScope(app.dataset.initialScope),
        keyword: '',
        contactKeyword: '',
        filterKey: 'all',
        tabsExpanded: false,
        searchTimer: null,
        lastSendAt: 0,
        sendCooldownMs: 12000,
        sendRateLimitTimer: null,
        aiReplyPollTimer: null,
        aiReplyPollInFlight: null,
        aiReplyPollGeneration: 0,
        aiReplyPollError: '',
        isSendingMessage: false,
        pendingAttachments: [],
        nextAttachmentId: 1,
        attachmentPreviewItems: new Map(),
        alive: true,
        viewEpoch: 0,
        conversationRequest: 0,
        itemsRequest: 0,
        bootstrapRequest: 0,
        loadedConversationKey: '',
        conversationStatus: 'idle',
        conversationError: '',
        itemsStatus: 'idle',
        itemsError: '',
        bootstrapStatus: 'loading',
        bootstrapError: '',
        metadataReady: false,
        drafts: new Map(),
        activeDraftKey: '',
        actionLease: null,
        navigationIntent: 0,
    };

    let emojiPicker = null;
    const imagePreviewController = new ChatImagePreviewController({
        formatBytes,
        onError: (message) => showToast(message, 'error'),
        onMissingPreview: (message) => showToast(message, 'warning'),
    });

    if (isNotificationsMode && state.currentTab === PRIVATE_TAB) {
        state.currentTab = 'all';
    }

    function appendModeParams(params, { includePrivateData = true } = {}) {
        if (isNotificationsMode) {
            params.set('include_private', '0');
            if (!includePrivateData) {
                params.set('private_data', '0');
            }
        }
        return params;
    }

    function normalizeScope(value) {
        if (value === '' || value == null) {
            return null;
        }
        const numericValue = Number(value);
        return Number.isFinite(numericValue) ? numericValue : null;
    }

    function buildContactKey(identity, scope) {
        return `${identity}|scope:${Number(scope || 0)}`;
    }

    function conversationViewKey(identity = state.currentContact, scope = state.currentScope) {
        return JSON.stringify([String(identity || ''), normalizeScope(scope)]);
    }

    function conversationReady() {
        return state.bootstrapStatus === 'ready' && state.currentTab === PRIVATE_TAB && state.conversationStatus === 'ready'
            && state.loadedConversationKey === conversationViewKey() && Boolean(state.conversation?.contact);
    }

    function saveActiveDraft() {
        const key = state.activeDraftKey;
        if (!key) return null;
        let draft = state.drafts.get(key);
        if (!draft) {
            draft = { text: '', textRevision: 0, attachments: [] };
            state.drafts.set(key, draft);
        }
        if (draft.text !== composeInputEl.value) {
            draft.text = composeInputEl.value;
            draft.textRevision++;
        }
        draft.attachments = [...state.pendingAttachments];
        formPresentation?.refresh();
        return draft;
    }

    function activateDraft(key) {
        saveActiveDraft();
        if (state.activeDraftKey === key) return;
        state.activeDraftKey = key;
        const draft = state.drafts.get(key);
        composeInputEl.value = draft?.text || '';
        state.pendingAttachments = [...(draft?.attachments || [])];
        renderPendingAttachments();
    }

    function settleSentDraft(sent) {
        saveActiveDraft();
        const draft = state.drafts.get(sent.key);
        if (!draft) return;
        if (draft.textRevision === sent.textRevision && draft.text === sent.rawText) {
            draft.text = ''; draft.textRevision++;
        }
        draft.attachments = draft.attachments.filter((attachment) => {
            if (!sent.attachmentIds.has(attachment.id)) return true;
            revokeAttachmentPreview(attachment);
            return false;
        });
        if (state.activeDraftKey === sent.key) {
            composeInputEl.value = draft.text;
            state.pendingAttachments = [...draft.attachments];
            renderPendingAttachments();
        }
    }

    function currentLoadState() {
        if (state.bootstrapStatus === 'loading' || state.bootstrapStatus === 'error') {
            return { status: state.bootstrapStatus, error: state.bootstrapError };
        }
        return state.currentTab === PRIVATE_TAB
            ? { status: state.conversationStatus, error: state.conversationError }
            : { status: state.itemsStatus, error: state.itemsError };
    }

    function emitSummaryUpdate() {
        window.dispatchEvent(new CustomEvent('message-center:summary-updated', {
            detail: state.summary,
        }));
    }

    function localTodayKey() {
        const now = new Date();
        const month = String(now.getMonth() + 1).padStart(2, '0');
        const day = String(now.getDate()).padStart(2, '0');
        return `${now.getFullYear()}-${month}-${day}`;
    }

    function getActiveContact() {
        if (!state.currentContact) {
            return null;
        }
        return state.contacts.find((contact) => (
            contact.identity === state.currentContact
            && normalizeScope(contact.class_offering_id) === normalizeScope(state.currentScope)
        )) || (state.loadedConversationKey === conversationViewKey() ? state.conversation?.contact : null) || null;
    }

    function getFirstVisibleContact() {
        const visible = state.contacts.find(contactMatchesFilter);
        if (visible) return visible;
        // Minimal mock fixtures omit `last_message_at` altogether; allow them to pick the first non-blocked contact.
        if (isPrivateMode && state.contacts.length > 0 && state.contacts.every((c) => !('last_message_at' in c))) {
            return state.contacts.find((c) => !c.is_blocked) || null;
        }
        return null;
    }

    function currentTabConfig() {
        return state.summary.tabs.find((tab) => tab.category === state.currentTab) || state.summary.tabs[0] || {
            category: 'all',
            label: '全部',
            unread_count: 0,
        };
    }

    function sortContactsInPlace() {
        state.contacts.sort((left, right) => String(left.display_name || '').localeCompare(String(right.display_name || ''), 'zh-Hans-CN'));
        state.contacts.sort((left, right) => String(right.last_message_at || '').localeCompare(String(left.last_message_at || '')));
        state.contacts.sort((left, right) => (left.last_message_at ? 0 : 1) - (right.last_message_at ? 0 : 1));
        state.contacts.sort((left, right) => (Number(left.unread_count || 0) > 0 ? 0 : 1) - (Number(right.unread_count || 0) > 0 ? 0 : 1));
    }

    function extractSummaryUnreadCounts(summary = state.summary) {
        const raw = summary && typeof summary === 'object' ? summary : {};
        const hasSplit = raw.notification_unread_total != null
            || raw.private_unread_total != null
            || raw.all_unread_total != null;
        if (hasSplit) {
            const notificationUnread = Math.max(0, Number(raw.notification_unread_total || 0));
            const privateUnread = Math.max(0, Number(raw.private_unread_total || 0));
            const allUnread = raw.all_unread_total != null
                ? Math.max(0, Number(raw.all_unread_total || 0))
                : notificationUnread + privateUnread;
            return { allUnread, notificationUnread, privateUnread };
        }
        const tabs = Array.isArray(raw.tabs) ? raw.tabs : [];
        const privateTab = tabs.find((tab) => tab?.category === PRIVATE_TAB);
        const unreadTotal = Math.max(0, Number(raw.unread_total || 0));
        if (privateTab) {
            const privateUnread = Math.max(0, Number(privateTab.unread_count || 0));
            return {
                allUnread: unreadTotal,
                notificationUnread: Math.max(0, unreadTotal - privateUnread),
                privateUnread,
            };
        }
        return {
            allUnread: unreadTotal,
            notificationUnread: isPrivateMode ? 0 : unreadTotal,
            privateUnread: isPrivateMode ? unreadTotal : 0,
        };
    }

    function updateHeroStats() {
        const counts = extractSummaryUnreadCounts(state.summary);
        unreadTotalEl.textContent = String(counts.allUnread);
        currentTabLabelEl.textContent = currentTabConfig().label || '全部';
        contactTotalEl.textContent = String(state.contacts.length);
        if (blockCountEl) {
            blockCountEl.textContent = String(state.blocks.length);
            if (isPrivateMode) {
                blockCountEl.hidden = state.blocks.length <= 0;
            }
        }
        if (privateUnreadBadgeEl) {
            privateUnreadBadgeEl.hidden = counts.privateUnread <= 0;
            privateUnreadBadgeEl.textContent = counts.privateUnread > 99 ? '99+' : String(counts.privateUnread);
        }
        if (lqEnabled) {
            blockListEl.replaceChildren(lqContent.createContent('list', { label: '黑名单', items: state.blocks.map(block => ({
                title: block.display_name || '联系人', meta: block.role || '',
                actions: [{ label: '解除', variant: 'ghost', size: 'sm', attrs: { 'data-unblock': block.identity } }],
            })) }));
            publishWorkspaceSnapshot();
            return;
        }
        publishWorkspaceSnapshot();
    }

    function updateUrl() {
        const url = new URL(window.location.href);
        url.searchParams.set('tab', state.currentTab);
        if (state.currentTab === PRIVATE_TAB && state.currentContact) {
            url.searchParams.set('contact', state.currentContact);
            if (state.currentScope != null) {
                url.searchParams.set('scope', String(state.currentScope));
            } else {
                url.searchParams.delete('scope');
            }
            url.searchParams.delete('page');
            url.searchParams.delete('page_size');
        } else {
            url.searchParams.delete('contact');
            url.searchParams.delete('scope');
            if (state.currentTab !== PRIVATE_TAB) {
                if (state.page > 1) url.searchParams.set('page', String(state.page));
                else url.searchParams.delete('page');
                if (state.pageSize !== DEFAULT_PAGE_SIZE) url.searchParams.set('page_size', String(state.pageSize));
                else url.searchParams.delete('page_size');
            }
        }
        window.history.replaceState({}, '', url.toString());
    }

    function applySummary(summary) {
        state.summary = summary || { unread_total: 0, tabs: [], filters: [] };
        if (!state.summary.tabs.some((tab) => tab.category === state.currentTab)) {
            state.currentTab = state.summary.tabs[0]?.category || 'all';
        }
        renderTabs();
        renderFilterOptions();
        updateHeroStats();
        emitSummaryUpdate();
        updateUrl();
    }

    function getSendCooldownRemainingMs() {
        return Math.max(0, state.lastSendAt + state.sendCooldownMs - Date.now());
    }

    function isSendCooldownActive() {
        return getSendCooldownRemainingMs() > 0;
    }

    function isActiveAiReplyJob(job = state.aiReplyJob) {
        return Boolean(job && ACTIVE_AI_JOB_STATUSES.has(String(job.status || '')));
    }

    function isCurrentConversationAiPending() {
        return Boolean(
            state.conversation?.contact?.role === 'assistant'
            && state.aiReplyJob
            && state.aiReplyJob.conversation_key === state.conversation?.conversation_key
            && isActiveAiReplyJob(state.aiReplyJob)
        );
    }

    function currentFilterConfig() {
        return (state.summary.filters || []).find((filter) => filter.value === state.filterKey) || {
            value: 'all',
            label: '全部',
        };
    }

    function visibleContacts() {
        return state.contacts.filter(contactMatchesFilter);
    }

    function publishWorkspaceSnapshot() {
        updateActionButtons();
        const activeContact = getActiveContact();
        const messages = state.conversation?.messages ? filteredMessages() : [];
        const filter = currentFilterConfig();
        const tab = currentTabConfig();
        const counts = extractSummaryUnreadCounts(state.summary);
        const snapshot = {
            lqEnabled,
            actionBusy: Boolean(state.actionLease),
            privateHref: app.dataset.privateHref || '/profile?section=private&tab=private_message#profile-message-center',
            notificationsHref: app.dataset.notificationsHref || '/profile?section=notifications#profile-message-center',
            loadStatus: currentLoadState().status,
            loadError: currentLoadState().error,
            mode: appMode,
            currentTab: state.currentTab,
            currentTabLabel: tab.label || '全部',
            filterKey: state.filterKey,
            filterLabel: filter.label || '全部',
            keyword: state.keyword,
            unreadTotal: Number(state.summary?.unread_total || 0),
            allUnreadTotal: counts.allUnread,
            notificationUnreadTotal: counts.notificationUnread,
            privateUnreadTotal: counts.privateUnread,
            currentTabUnread: Number(tab.unread_count || 0),
            itemTotal: Array.isArray(state.items) ? state.items.length : 0,
            totalItemsCount: state.totalItemsCount,
            page: state.page,
            pageSize: state.pageSize,
            totalPages: state.totalPages,
            unreadItemTotal: Array.isArray(state.items) ? state.items.filter((item) => item.is_unread).length : 0,
            contactTotal: state.contacts.length,
            visibleContactTotal: visibleContacts().length,
            blockCount: state.blocks.length,
            privateOpen: state.currentTab === PRIVATE_TAB,
            hasConversation: Boolean(state.conversation?.contact),
            currentContactName: activeContact?.display_name || '',
            currentContactSubtitle: activeContact?.subtitle || activeContact?.role || '',
            currentContactUnread: Number(activeContact?.unread_count || 0),
            canSend: conversationReady() && Boolean(state.conversation?.contact?.can_send),
            isBlocked: Boolean(state.conversation?.contact?.is_blocked),
            aiPending: isCurrentConversationAiPending(),
            pendingAttachmentCount: state.pendingAttachments.length,
            filteredMessageTotal: messages.length,
            isSendingMessage: Boolean(state.isSendingMessage),
            sendCooldownSeconds: Math.ceil(getSendCooldownRemainingMs() / 1000),
        };
        window.__LANSHARE_MESSAGE_CENTER_WORKSPACE__ = snapshot;
        window.dispatchEvent(new CustomEvent(WORKSPACE_EVENT, { detail: snapshot }));
    }

    function setSubmitButtonVisualState({ label = '发送', disabled = false, busy = false, title = '' } = {}) {
        if (!composeSubmitButtonEl) {
            return;
        }
        if (lqEnabled) {
            // The lq send button stays natively enabled/focusable and uses
            // aria-disabled instead of the disabled attribute, so screen
            // reader and keyboard users can still reach it and understand
            // why it is inert via the adjacent visible compose hint.
            // data-lq-disabled="true" hooks into the frozen, already-tested
            // capture-phase click/keydown guard in static/js/lq/components.js
            // (enhanceComponents -> blockDisabled), which stops activation
            // regardless of styling. sendMessage() also re-checks
            // aria-disabled itself as an independent, second guard that
            // does not depend on that shared listener staying registered.
            composeSubmitButtonEl.disabled = false;
            composeSubmitButtonEl.setAttribute('aria-disabled', String(Boolean(disabled)));
            // blockDisabled() in static/js/lq/components.js compares this
            // attribute's *value* to the string "true" (not just presence),
            // so it must be set/removed explicitly rather than via
            // toggleAttribute (which would write "" for the true case).
            if (disabled) {
                composeSubmitButtonEl.setAttribute('data-lq-disabled', 'true');
            } else {
                composeSubmitButtonEl.removeAttribute('data-lq-disabled');
            }
            if (disabled && composeHintEl?.id) {
                composeSubmitButtonEl.setAttribute('aria-describedby', composeHintEl.id);
            } else {
                composeSubmitButtonEl.removeAttribute('aria-describedby');
            }
            // .lq-btn's shared CSS (static/css/lq/components/button.css,
            // not owned by this package) already renders the disabled look
            // for `:is(:disabled, .is-disabled)`; reusing that existing
            // class keeps the dimmed/not-allowed visual without a native
            // disabled attribute and without touching that shared file.
            composeSubmitButtonEl.classList.toggle('is-disabled', Boolean(disabled));
        } else {
            composeSubmitButtonEl.disabled = Boolean(disabled);
        }
        composeSubmitButtonEl.classList.toggle('is-busy', Boolean(busy));
        if (lqEnabled) {
            composeSubmitButtonEl.classList.toggle('is-loading', Boolean(busy));
            let spinner = composeSubmitButtonEl.querySelector('.lq-btn__spinner');
            if (busy && !spinner) {
                spinner = document.createElement('span'); spinner.className = 'lq-btn__spinner'; spinner.setAttribute('aria-hidden', 'true');
                spinner.append(lqPresentation.createComponent('spinner', { size: 'sm' })); composeSubmitButtonEl.append(spinner);
            } else if (!busy) spinner?.remove();
        }
        composeSubmitButtonEl.setAttribute('aria-busy', String(Boolean(busy)));
        const tipLabel = title || label || '发送消息';
        if (lqEnabled) {
            composeSubmitButtonEl.setAttribute('aria-label', label || '发送');
            composeSubmitButtonEl.setAttribute('data-lq-tip', tipLabel);
            composeSubmitButtonEl.removeAttribute('title');
        } else if (title) {
            composeSubmitButtonEl.title = title;
        } else {
            composeSubmitButtonEl.removeAttribute('title');
        }
        if (composeSubmitLabelEl) {
            composeSubmitLabelEl.textContent = label;
        }
        if (composeCooldownEl) {
            const showCooldown = !busy && label && /^\d+s/.test(label);
            composeCooldownEl.hidden = !showCooldown;
            composeCooldownEl.textContent = showCooldown ? label.replace(/\s*后可发送$/, '') : '';
        }
    }

    function setAttachmentButtonsDisabled(disabled) {
        [imageTriggerEl, fileTriggerEl].forEach((button) => {
            if (button) {
                button.disabled = Boolean(disabled) || (button === fileTriggerEl && state.conversation?.contact?.role === 'assistant');
                if (button === fileTriggerEl) {
                    const tip = state.conversation?.contact?.role === 'assistant'
                        ? 'AI 助教仅支持文字与图片' : '发送文件';
                    if (lqEnabled) {
                        button.setAttribute('data-lq-tip', tip);
                        button.setAttribute('aria-label', tip);
                        button.removeAttribute('title');
                    } else {
                        button.title = tip;
                    }
                }
            }
        });
    }

    function updateSendButtonState() {
        const contact = conversationReady() ? state.conversation?.contact : null;
        const canSend = Boolean(contact?.can_send);

        if (!contact || !canSend) {
            setSubmitButtonVisualState({ label: '发送', disabled: true });
            setAttachmentButtonsDisabled(true);
            publishWorkspaceSnapshot();
            return;
        }

        // The send lock belongs to the sender, while attachment selection and
        // text editing belong to the selected conversation's next draft.
        setAttachmentButtonsDisabled(false);

        if (state.isSendingMessage) {
            setSubmitButtonVisualState({ label: '发送中', disabled: true, busy: true, title: '正在发送私信' });
            publishWorkspaceSnapshot();
            return;
        }

        if (isCurrentConversationAiPending()) {
            setSubmitButtonVisualState({ label: 'AI 回复中', disabled: true, busy: true, title: 'AI 助教正在回复上一条消息' });
            publishWorkspaceSnapshot();
            return;
        }

        if (isSendCooldownActive()) {
            const remaining = Math.ceil(getSendCooldownRemainingMs() / 1000);
            setSubmitButtonVisualState({ label: `${remaining}s 后可发送`, disabled: true });
            publishWorkspaceSnapshot();
            return;
        }

        setSubmitButtonVisualState({ label: '发送' });
        publishWorkspaceSnapshot();
    }

    function formatBytes(size) {
        const value = Number(size || 0);
        if (!Number.isFinite(value) || value <= 0) {
            return '';
        }
        if (value < 1024) {
            return `${value} B`;
        }
        if (value < 1024 * 1024) {
            return `${(value / 1024).toFixed(1).replace(/\.0$/, '')} KB`;
        }
        return `${(value / (1024 * 1024)).toFixed(1).replace(/\.0$/, '')} MB`;
    }

    function isImageFile(file) {
        const type = String(file?.type || '').toLowerCase();
        const name = String(file?.name || '').toLowerCase();
        return PRIVATE_IMAGE_TYPES.has(type) || /\.(png|jpe?g|gif|webp)$/.test(name);
    }

    function normalizeAttachmentPayload(item) {
        return normalizeChatImageAttachment(item);
    }

    function getAttachmentThumbnailUrl(item) {
        return getChatImageAttachmentThumbnailUrl(item);
    }

    function getAttachmentPreviewUrl(item) {
        return getChatImageAttachmentPreviewUrl(item);
    }

    function getAttachmentOriginalUrl(item) {
        return getChatImageAttachmentOriginalUrl(item);
    }

    function getAttachmentDisplayMeta(item) {
        return getChatImageAttachmentDisplayMeta(item, formatBytes);
    }

    function openAttachmentPreview(item, siblings = [], trigger = null) {
        void openAttachmentPreviewModal(item, { siblings, trigger });
    }

    function revokeAttachmentPreview(attachment) {
        if (attachment?.previewUrl) {
            URL.revokeObjectURL(attachment.previewUrl);
        }
    }

    function renderPendingAttachments() {
        saveActiveDraft();
        if (!attachmentPreviewEl) {
            publishWorkspaceSnapshot();
            return;
        }
        attachmentPreviewEl.replaceChildren();
        attachmentPreviewEl.hidden = state.pendingAttachments.length === 0;
        if (!state.pendingAttachments.length) {
            publishWorkspaceSnapshot();
            return;
        }

        const fragment = document.createDocumentFragment();
        const previewSiblings = state.pendingAttachments.map((item) => ({
            file: item.file,
            previewUrl: item.previewUrl,
            name: item.file.name || '附件',
            file_size: item.file.size,
            isImage: item.isImage,
        }));

        state.pendingAttachments.forEach((attachment, index) => {
            const info = classifyAttachment(attachment.file);
            const card = document.createElement('div');
            card.className = `message-center-attachment-chip lq-chat-pending-chip${attachment.isImage ? ' is-image' : ''}`;
            card.dataset.attKind = info.kind;

            const previewTrigger = document.createElement('button');
            previewTrigger.type = 'button';
            previewTrigger.className = 'lq-chat-pending-chip__main';
            previewTrigger.setAttribute('aria-label', `预览待发送附件 ${attachment.file.name || '附件'}`);
            previewTrigger.setAttribute('data-lq-tip', '点击预览附件');

            if (attachment.isImage && attachment.previewUrl) {
                const image = document.createElement('img');
                image.src = attachment.previewUrl;
                image.alt = attachment.file.name || '待发送图片';
                image.loading = 'lazy';
                previewTrigger.appendChild(image);
            } else {
                const icon = document.createElement('span');
                icon.className = 'message-center-attachment-chip__icon lq-att-card__badge';
                icon.dataset.tone = info.tone;
                icon.setAttribute('aria-hidden', 'true');
                icon.innerHTML = `${getAttachmentTypeSvg(info.kind)}<em>${escapeHtml(info.badgeText)}</em>`;
                previewTrigger.appendChild(icon);
            }

            const meta = document.createElement('span');
            meta.className = 'message-center-attachment-chip__meta';
            meta.innerHTML = `
                <strong>${escapeHtml(attachment.file.name || '附件')}</strong>
                <small>${escapeHtml([info.typeLabel, formatAttachmentBytes(attachment.file.size) || '待发送'].filter(Boolean).join(' · '))}</small>
            `;
            previewTrigger.appendChild(meta);
            previewTrigger.addEventListener('click', () => {
                openAttachmentPreview(previewSiblings[index], previewSiblings, previewTrigger);
            });
            card.appendChild(previewTrigger);

            const removeButton = document.createElement('button');
            removeButton.type = 'button';
            removeButton.className = 'lq-btn lq-btn--ghost lq-btn--sm lq-btn--icon lq-chat-pending-chip__remove';
            removeButton.dataset.lqComponent = 'button';
            removeButton.innerHTML = `<span class="lq-btn__icon" aria-hidden="true">${SVG_CLOSE}</span>`;
            removeButton.setAttribute('aria-label', `移除 ${attachment.file.name || '附件'}`);
            removeButton.setAttribute('data-lq-tip', '移除附件');
            removeButton.addEventListener('click', () => {
                state.pendingAttachments = state.pendingAttachments.filter((item) => item.id !== attachment.id);
                revokeAttachmentPreview(attachment);
                renderPendingAttachments();
            });
            card.appendChild(removeButton);
            fragment.appendChild(card);
        });
        attachmentPreviewEl.appendChild(fragment);
        publishWorkspaceSnapshot();
    }

    function queuePrivateAttachments(files, { imagesOnly = false } = {}) {
        imagesOnly = imagesOnly || state.conversation?.contact?.role === 'assistant';
        const selectedFiles = Array.from(files || []);
        if (!selectedFiles.length) {
            return;
        }
        if (!conversationReady() || !state.conversation?.contact?.can_send) {
            showToast('请先选择可发送的联系人', 'warning');
            return;
        }

        const remainingSlots = PRIVATE_ATTACHMENT_LIMIT - state.pendingAttachments.length;
        if (remainingSlots <= 0) {
            showToast(`单条私信最多添加 ${PRIVATE_ATTACHMENT_LIMIT} 个附件`, 'warning');
            return;
        }
        const acceptedFiles = selectedFiles.slice(0, remainingSlots);
        if (acceptedFiles.length < selectedFiles.length) {
            showToast(`超出部分已忽略，单条私信最多 ${PRIVATE_ATTACHMENT_LIMIT} 个附件`, 'warning');
        }

        for (const file of acceptedFiles) {
            if (imagesOnly && !isImageFile(file)) {
                showToast('图片入口仅支持 PNG、JPG、GIF 或 WebP', 'warning');
                continue;
            }
            if (Number(file.size || 0) > PRIVATE_ATTACHMENT_MAX_BYTES) {
                showToast(`${file.name || '附件'} 超过 100MB，已忽略`, 'warning');
                continue;
            }
            const isImage = isImageFile(file);
            state.pendingAttachments.push({
                id: state.nextAttachmentId++,
                file,
                isImage,
                previewUrl: isImage ? URL.createObjectURL(file) : '',
            });
        }
        renderPendingAttachments();
    }

    function renderMessageAttachments(attachments) {
        return buildSentAttachmentsMarkup(attachments, state.attachmentPreviewItems, { keyPrefix: 'message-center-attachment' });
    }

    function activateSendCooldown(retryAfterSeconds) {
        const safeSeconds = Math.max(Number(retryAfterSeconds || 12), 1);
        state.sendCooldownMs = safeSeconds * 1000;
        state.lastSendAt = Date.now();

        if (state.sendRateLimitTimer) {
            window.clearTimeout(state.sendRateLimitTimer);
        }

        const tick = () => {
            state.sendRateLimitTimer = null;
            if (!state.alive) return;
            const remaining = getSendCooldownRemainingMs();
            if (!remaining) { state.lastSendAt = 0; state.sendCooldownMs = 12000; }
            updateSendButtonState();
            if (remaining) state.sendRateLimitTimer = window.setTimeout(tick, Math.min(1000, remaining));
        };
        tick();
    }

    function clearAiReplyPolling() {
        if (state.aiReplyPollTimer) {
            window.clearTimeout(state.aiReplyPollTimer);
            state.aiReplyPollTimer = null;
        }
        state.aiReplyPollGeneration++;
        state.aiReplyPollInFlight = null;
    }

    function syncAiReplyJob(job) {
        state.aiReplyJob = job || null;
        state.aiReplyPollError = '';
        clearAiReplyPolling();
        scheduleAiReplyPoll(state.aiReplyPollGeneration);
        updateSendButtonState();
    }

    function scheduleAiReplyPoll(generation) {
        if (state.alive && generation === state.aiReplyPollGeneration && state.currentTab === PRIVATE_TAB
            && isActiveAiReplyJob(state.aiReplyJob) && state.aiReplyPollTimer === null) {
            const timer = window.setTimeout(() => {
                if (generation !== state.aiReplyPollGeneration || state.aiReplyPollTimer !== timer) return;
                state.aiReplyPollTimer = null;
                void pollAiReplyJobStatus();
            }, AI_JOB_POLL_INTERVAL_MS);
            state.aiReplyPollTimer = timer;
        }
    }

    async function pollAiReplyJobStatus() {
        if (state.aiReplyPollInFlight || state.currentTab !== PRIVATE_TAB || !state.aiReplyJob?.id || !isActiveAiReplyJob(state.aiReplyJob)) {
            return;
        }

        const lease = {};
        state.aiReplyPollInFlight = lease;
        const generation = state.aiReplyPollGeneration;
        const jobId = Number(state.aiReplyJob.id);
        const contactIdentity = state.currentContact;
        const scope = state.currentScope;
        const key = conversationViewKey();
        const jobKey = state.aiReplyJob.conversation_key;
        const owns = () => state.alive && generation === state.aiReplyPollGeneration
            && state.aiReplyPollInFlight === lease && state.currentTab === PRIVATE_TAB
            && key === conversationViewKey() && Number(state.aiReplyJob?.id) === jobId;

        try {
            const response = await apiFetch(`/api/message-center/private/ai-jobs/${jobId}`, { silent: true });
            if (!owns()) return;
            const job = response?.job || null;
            if (!job || Number(job.id) !== jobId || job.conversation_key !== jobKey
                || !['pending', 'running', 'completed', 'failed'].includes(job.status)) {
                const error = new Error('回复状态同步异常，请刷新会话查看。');
                error.protocolError = true;
                throw error;
            }

            state.aiReplyJob = job;
            state.aiReplyPollError = '';
            if (job.status === 'completed') {
                if (await loadConversation(contactIdentity, scope, { showLoading: false, scrollToBottom: true })) {
                    showToast('AI 助教已回复', 'success');
                }
                return;
            }

            renderConversation();
            if (job.status === 'failed') {
                showToast('AI 助教这次没有成功回复，你可以稍后再试。', 'warning');
                return;
            }

            scheduleAiReplyPoll(generation);
        } catch (error) {
            if (!owns()) return;
            state.aiReplyPollError = error.status === 404 || error.status === 403 || error.protocolError
                ? '暂时无法同步回复进度，请刷新会话查看最新状态。'
                : '暂未同步到回复进度，正在重试；也可以手动刷新会话。';
            renderConversation();
            if (!error.protocolError && ![401, 403, 404].includes(error.status)) scheduleAiReplyPoll(generation);
        } finally {
            if (state.aiReplyPollInFlight === lease) state.aiReplyPollInFlight = null;
        }
    }

    function initEmojiPicker() {
        const emojiAnchor = document.getElementById('message-center-emoji-anchor');
        if (!emojiTriggerEl || !composeInputEl) {
            return;
        }

        emojiPicker = createEmojiPicker({ targetInput: composeInputEl, trigger: emojiTriggerEl });
        // This picker writes .value directly, so input alone cannot observe it.
        emojiPicker.element.addEventListener('click', saveActiveDraft);
        if (emojiAnchor) {
            emojiAnchor.appendChild(emojiPicker.element);
        } else {
            composeFormEl.appendChild(emojiPicker.element);
        }

        emojiTriggerEl.addEventListener('click', () => {
            if (!emojiTriggerEl.disabled) {
                emojiPicker.toggle();
            }
        });

        document.addEventListener('pointerdown', (event) => {
            if (emojiPicker.isOpen() && !emojiPicker.element.contains(event.target) && !emojiTriggerEl.contains(event.target)) {
                emojiPicker.close();
            }
        });

        document.addEventListener('keydown', (event) => {
            if (event.key === 'Escape' && emojiPicker.isOpen()) {
                emojiPicker.close();
            }
        });
    }

    function initEditorToolbar() {
        const toolbar = document.getElementById('message-center-editor-toolbar');
        if (!toolbar || !composeInputEl) {
            return;
        }

        toolbar.addEventListener('click', (event) => {
            const button = event.target.closest('[data-md-insert]');
            if (!button) {
                return;
            }
            event.preventDefault();
            insertMarkdownSyntax(button.dataset.mdInsert);
        });
    }

    function insertMarkdownSyntax(type) {
        const start = composeInputEl.selectionStart ?? composeInputEl.value.length;
        const end = composeInputEl.selectionEnd ?? composeInputEl.value.length;
        const value = composeInputEl.value;
        const selected = value.slice(start, end);

        const syntaxMap = {
            bold: { before: '**', after: '**', placeholder: '加粗文字' },
            italic: { before: '*', after: '*', placeholder: '斜体文字' },
            heading: { before: '## ', after: '', placeholder: '标题' },
            code: { before: '`', after: '`', placeholder: '代码' },
            codeblock: { before: '```\n', after: '\n```', placeholder: '代码块' },
            ul: { before: '- ', after: '', placeholder: '列表项' },
            ol: { before: '1. ', after: '', placeholder: '列表项' },
            quote: { before: '> ', after: '', placeholder: '引用文字' },
            link: { before: '[', after: '](url)', placeholder: '链接文字' },
        };

        const syntax = syntaxMap[type];
        if (!syntax) {
            return;
        }

        const text = selected || syntax.placeholder;
        const inserted = `${syntax.before}${text}${syntax.after}`;
        composeInputEl.value = `${value.slice(0, start)}${inserted}${value.slice(end)}`;
        saveActiveDraft();

        const nextPos = start + syntax.before.length + text.length + syntax.after.length;
        composeInputEl.focus();
        composeInputEl.setSelectionRange(nextPos, nextPos);
    }

    function renderTabs() {
        if (isPrivateMode) {
            tabsEl.hidden = true;
            tabsEl.innerHTML = '';
            return;
        }
        tabsEl.hidden = false;
        const tabs = state.summary.tabs || [];
        if (lqEnabled) {
            const visibleLimit = 8;
            const prioritized = [];
            const seen = new Set();
            const addTab = (tab) => {
                if (!tab || seen.has(tab.category)) return;
                seen.add(tab.category);
                prioritized.push(tab);
            };
            addTab(tabs.find((tab) => tab.category === 'all'));
            // Never hide categories with unread messages inside the collapsed overflow.
            tabs.filter((tab) => Number(tab.unread_count || 0) > 0).forEach(addTab);
            addTab(tabs.find((tab) => tab.category === state.currentTab));
            for (const tab of tabs) {
                if (prioritized.length >= visibleLimit) break;
                addTab(tab);
            }
            const shown = state.tabsExpanded ? tabs : prioritized;
            const hiddenCount = Math.max(0, tabs.length - prioritized.length);
            const buttons = shown.map((tab) => lqPresentation.createComponent('chip', {
                label: `${tab.label}${Number(tab.unread_count) > 0 ? ` · ${Number(tab.unread_count)}` : ''}`,
                kind: 'filter',
                tone: 'primary',
                pressed: tab.category === state.currentTab,
                attrs: { 'data-tab': tab.category, 'aria-controls': 'message-center-feed' },
            }));
            if (hiddenCount > 0 || state.tabsExpanded) {
                buttons.push(lqPresentation.createComponent('button', {
                    label: state.tabsExpanded ? '收起分类' : `更多分类 (${hiddenCount})`,
                    variant: 'ghost',
                    size: 'sm',
                    attrs: { 'data-tabs-toggle': '', 'aria-expanded': String(state.tabsExpanded) },
                }));
            }
            tabsEl.replaceChildren(...buttons);
            return;
        }
        const isPrimaryTab = (tab) => tab.category === 'all'
            || tab.category === state.currentTab
            || Number(tab.unread_count || 0) > 0;
        const hiddenCount = tabs.filter((tab) => !isPrimaryTab(tab)).length;
        const visibleTabs = state.tabsExpanded ? tabs : tabs.filter(isPrimaryTab);
        const renderTabButton = (tab) => `
            <button data-lq-component="button"
                type="button"
                class="lq-btn lq-btn--sm lq-btn--glass message-center-tab ${tab.category === state.currentTab ? 'is-active' : ''}"
                data-tab="${escapeHtml(tab.category)}"
            >
                <span>${escapeHtml(tab.label)}</span>
                ${Number(tab.unread_count || 0) > 0 ? `<span class="message-center-tab__count">${Number(tab.unread_count || 0)}</span>` : ''}
            </button>
        `;
        const toggleButton = hiddenCount > 0 || state.tabsExpanded
            ? `
            <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass message-center-tab message-center-tab--toggle" data-tabs-toggle>
                <span>${state.tabsExpanded ? '收起分类' : `更多分类 (${hiddenCount})`}</span>
            </button>
        `
            : '';
        tabsEl.innerHTML = visibleTabs.map(renderTabButton).join('') + toggleButton;
    }

    function renderFilterOptions() {
        const filters = state.summary.filters || [];
        if (!filters.some((filter) => filter.value === state.filterKey)) {
            state.filterKey = filters[0]?.value || 'all';
        }
        filterEl.innerHTML = filters.map((filter) => `
            <option value="${escapeHtml(filter.value)}">${escapeHtml(filter.label)}</option>
        `).join('');
        filterEl.value = state.filterKey;
        filterPresentation?.refresh();
        syncUnreadToggleVisual();
    }

    function renderEmpty(container, title, text) {
        if (lqEnabled) {
            container.replaceChildren(lqContent.createContent('empty', { title, description: text, variant: 'card' }));
            return;
        }
        container.innerHTML = `
            <div class="message-center-empty">
                <div data-lq-component="surface" class="lq-surface message-center-empty__card">
                    <h3>${escapeHtml(title)}</h3>
                    <p>${escapeHtml(text)}</p>
                </div>
            </div>
        `;
    }

    function setLoading(container, text = '正在加载...') {
        if (lqEnabled) {
            const loading = lqContent.createContent('empty', { title: text, variant: 'card' });
            loading.prepend(lqPresentation.createComponent('spinner', { size: 'sm' }));
            container.replaceChildren(loading);
            return;
        }
        container.innerHTML = `
            <div class="message-center-empty">
                <div data-lq-component="surface" class="lq-surface message-center-empty__card">
                    <div class="spinner mx-auto"></div>
                    <p>${escapeHtml(text)}</p>
                </div>
            </div>
        `;
    }

    function renderLoadFailure(container, title, message, retry) {
        if (lqEnabled) {
            const error = lqContent.createContent('empty', { reason: 'error', title, description: message, variant: 'card',
                attrs: { 'data-message-load-error': '' }, actions: [{ label: '重试', variant: 'soft', attrs: { 'data-message-load-retry': '' } }] });
            error.querySelector('[data-message-load-retry]').addEventListener('click', retry);
            container.replaceChildren(error);
            return;
        }
        container.innerHTML = `<div class="message-center-empty"><div data-lq-component="surface" class="lq-surface message-center-empty__card" data-message-load-error>
            <h3>${escapeHtml(title)}</h3><p>${escapeHtml(message)}</p>
            <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass" data-message-load-retry>重试</button>
        </div></div>`;
        container.querySelector('[data-message-load-retry]').addEventListener('click', retry);
    }

    function notificationHasJumpTarget(item) {
        // open_url 始终是 /message-center/notifications/{id}/open（仅负责标记已读并跳转），
        // 真正的落点是 link_url。link_url 为空、或指回消息中心自身时都属于无意义跳转。
        const link = String(item.link_url || '').trim();
        if (!link) {
            return false;
        }
        if (link.startsWith('/message-center')) {
            return false;
        }
        if (link.includes('section=notifications') || link.includes('profile-message-center')) {
            return false;
        }
        return true;
    }

    function formatNotificationAction(item) {
        const actionMap = {
            assignment: '查看作业',
            submission: '查看提交',
            discussion_mention: '进入课堂',
            grading_result: '查看批改结果',
            ai_feedback: '查看 AI 反馈',
            learning_progress: '查看学习进度',
            app_feedback: '查看反馈',
            password_reset_request: '审核申请',
            private_message: '查看私信',
        };
        return actionMap[item.category] || '查看详情';
    }

    function renderPaginationBar(container, {
        totalCount,
        page,
        pageSize,
        totalPages,
        unitLabel = '条',
        inputId,
        pagerLabel,
        compact = false,
        onPageChange,
        onPageSizeChange,
    }) {
        if (!container) return;
        const safeTotal = Math.max(0, Number(totalCount || 0));
        if (safeTotal <= 0) {
            container.hidden = true;
            container.replaceChildren();
            return;
        }
        const safePageSize = clampPageSize(pageSize, DEFAULT_PAGE_SIZE);
        const safeTotalPages = Math.max(1, Number(totalPages || Math.ceil(safeTotal / safePageSize)));
        const safePage = Math.min(Math.max(1, Number(page || 1)), safeTotalPages);
        const rangeStart = (safePage - 1) * safePageSize + 1;
        const rangeEnd = Math.min(safeTotal, safePage * safePageSize);

        container.hidden = false;
        container.replaceChildren();

        const meta = document.createElement('div');
        meta.className = 'lq-messages__pagination-meta';

        const summaryText = document.createElement('span');
        summaryText.className = 'lq-messages__pagination-summary';
        summaryText.textContent = `共 ${safeTotal} ${unitLabel} · 第 ${rangeStart}–${rangeEnd} ${unitLabel}`;
        meta.appendChild(summaryText);

        const sizeGroup = document.createElement('div');
        sizeGroup.className = 'lq-messages__page-size';

        const sizeLabel = document.createElement('label');
        sizeLabel.className = 'lq-messages__page-size-label';
        sizeLabel.setAttribute('for', inputId);
        sizeLabel.textContent = '每页';

        const sizeInput = document.createElement('input');
        sizeInput.type = 'number';
        sizeInput.id = inputId;
        sizeInput.className = 'lq-input lq-messages__page-size-input';
        sizeInput.dataset.lqComponent = 'input';
        sizeInput.min = String(MIN_PAGE_SIZE);
        sizeInput.max = String(MAX_PAGE_SIZE);
        sizeInput.step = '1';
        sizeInput.value = String(safePageSize);
        sizeInput.setAttribute('aria-label', `${pagerLabel}每页显示数量`);

        const sizeUnit = document.createElement('span');
        sizeUnit.className = 'lq-messages__page-size-unit';
        sizeUnit.textContent = unitLabel;

        const commitSize = () => {
            const next = clampPageSize(sizeInput.value, safePageSize);
            sizeInput.value = String(next);
            if (next !== safePageSize) {
                onPageSizeChange(next);
            }
        };
        sizeInput.addEventListener('change', commitSize);
        sizeInput.addEventListener('keydown', (event) => {
            if (event.key === 'Enter') {
                event.preventDefault();
                commitSize();
            }
        });

        sizeGroup.append(sizeLabel, sizeInput, sizeUnit);

        if (!compact && lqPresentation) {
            const presets = document.createElement('div');
            presets.className = 'lq-messages__page-size-presets';
            presets.setAttribute('role', 'group');
            presets.setAttribute('aria-label', '常用每页数量');
            for (const preset of PAGE_SIZE_PRESETS) {
                const btn = lqPresentation.createComponent('button', {
                    label: String(preset),
                    variant: preset === safePageSize ? 'soft' : 'ghost',
                    size: 'sm',
                    attrs: {
                        'data-page-size-preset': String(preset),
                        'aria-pressed': String(preset === safePageSize),
                    },
                });
                btn.addEventListener('click', () => {
                    if (preset !== safePageSize) onPageSizeChange(preset);
                });
                presets.appendChild(btn);
            }
            sizeGroup.appendChild(presets);
        }

        meta.appendChild(sizeGroup);
        container.appendChild(meta);

        if (lqTables) {
            const pager = lqTables.createTable('pager', {
                page: safePage,
                totalPages: safeTotalPages,
                label: pagerLabel,
            });
            pager.addEventListener('click', (event) => {
                const button = event.target.closest('[data-lq-page]');
                if (!button || button.disabled) return;
                const targetPage = Number.parseInt(button.dataset.lqPage || '', 10);
                if (Number.isFinite(targetPage) && targetPage >= 1 && targetPage <= safeTotalPages && targetPage !== safePage) {
                    onPageChange(targetPage);
                }
            });
            container.appendChild(pager);
        }
    }

    function renderNotificationsPagination() {
        renderPaginationBar(paginationEl, {
            totalCount: state.totalItemsCount,
            page: state.page,
            pageSize: state.pageSize,
            totalPages: state.totalPages,
            unitLabel: '条',
            inputId: 'message-center-page-size',
            pagerLabel: '通知列表分页',
            onPageChange: (targetPage) => {
                state.page = targetPage;
                updateUrl();
                void loadItems().then((ok) => {
                    if (ok && feedShellEl) {
                        feedShellEl.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
                    }
                });
            },
            onPageSizeChange: (nextSize) => {
                state.pageSize = nextSize;
                state.page = 1;
                saveStoredPageSize(PAGE_SIZE_STORAGE_KEY, nextSize);
                updateUrl();
                void loadItems();
            },
        });
    }

    function renderItems() {
        if (!Array.isArray(state.items) || state.items.length === 0) {
            renderEmpty(feedEl, '当前没有匹配的通知', '可以切换分类、调整搜索关键词或查看私信会话。');
            if (paginationEl) {
                paginationEl.hidden = true;
                paginationEl.replaceChildren();
            }
            publishWorkspaceSnapshot();
            return;
        }

        if (lqEnabled) {
            const rows = state.items.map((item) => {
                const isUnread = Boolean(item.is_unread);
                const actions = isUnread
                    ? [{ label: '标记已读', variant: 'ghost', size: 'sm', attrs: { 'data-mark-notification': String(Number(item.id)) } }]
                    : [];
                const metaParts = [
                    item.category_label || item.category,
                    item.actor_display_name || '系统',
                    item.classroom_label || '',
                    formatDate(item.created_at || ''),
                ].filter(Boolean);
                const row = lqContent.createContent('row', {
                    title: String(item.title || '通知'),
                    unread: isUnread,
                    meta: metaParts.join(' · '),
                    ...(notificationHasJumpTarget(item) ? { primary: { href: item.open_url || item.link_url, attrs: { 'data-open-notification': String(Number(item.id)) } } } : {}),
                    actions,
                });
                const body = document.createElement('p');
                body.className = 'lq-messages__notification-copy';
                body.textContent = item.body_preview || '暂无更多内容';
                row.querySelector('.lq-row__main').append(body);
                const trail = row.querySelector('.lq-row__trail');
                if (item.severity === 'important') {
                    trail.prepend(lqPresentation.createComponent('chip', { label: '重要', tone: 'warning', size: 'sm' }));
                } else if (item.severity === 'system') {
                    trail.prepend(lqPresentation.createComponent('chip', { label: '系统', tone: 'info', size: 'sm' }));
                }
                if (isUnread) {
                    trail.prepend(lqPresentation.createComponent('chip', { label: '未读', tone: 'primary', size: 'sm', attrs: { 'data-mc-unread-chip': '' } }));
                } else {
                    trail.append(lqPresentation.createComponent('chip', { label: '已读', tone: 'neutral', size: 'sm' }));
                }
                if (item.blog) blogUi.decorateBlogRow(row, item, { onRead: (summary, id) => syncInlineRead(row, summary, id) });
                return row;
            });
            feedEl.replaceChildren(lqContent.createContent('list', { label: '通知列表' }, { items: rows }));
            renderNotificationsPagination();
            publishWorkspaceSnapshot();
            return;
        }
        feedEl.innerHTML = state.items.map((item) => `
            <article data-lq-component="surface" class="lq-surface message-center-card ${item.is_unread ? 'is-unread' : ''}">
                <div class="message-center-card__top">
                    <div class="message-center-card__category">
                        <span class="message-center-pill">${escapeHtml(item.category_label || item.category)}</span>
                        <span class="message-center-pill message-center-pill--severity is-${escapeHtml(item.severity || 'normal')}">${escapeHtml(item.severity_label || '普通通知')}</span>
                        ${item.is_unread ? '<span class="message-center-pill is-danger">未读</span>' : '<span class="message-center-pill">已读</span>'}
                    </div>
                    <span class="message-center-card__meta">${escapeHtml(formatDate(item.created_at || ''))}</span>
                </div>
                <div>
                    <h3 class="message-center-card__title">${escapeHtml(item.title || '')}</h3>
                    <div class="message-center-card__meta">
                        <span>${escapeHtml(item.actor_display_name || '系统')}</span>
                        ${item.classroom_label ? `<span>${escapeHtml(item.classroom_label)}</span>` : ''}
                    </div>
                </div>
                <div class="message-center-card__body">${escapeHtml(item.body_preview || '暂无更多内容')}</div>
                <div class="message-center-card__actions">
                    ${item.is_unread ? `
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-ghost lq-btn--ghost btn-sm" data-mark-notification="${Number(item.id)}">
                        标记已读
                    </button>
                    ` : ''}
                    ${notificationHasJumpTarget(item) ? `
                    <a data-lq-component="button"
                        href="${escapeHtml(item.open_url || item.link_url)}"
                        class="lq-btn lq-btn--sm btn btn-primary lq-btn--prominent btn-sm"
                        data-open-notification="${Number(item.id)}"
                    >
                        ${escapeHtml(formatNotificationAction(item))}
                    </a>
                    ` : ''}
                </div>
            </article>
        `).join('');
        renderNotificationsPagination();
        publishWorkspaceSnapshot();
    }

    // An inline blog reply marked one card read: update it in place, since a
    // re-render would close the reply panel that now says "已回复".
    function showReadRow(row, id) {
        state.items = state.items.map((entry) => (Number(entry.id) === id ? { ...entry, is_unread: false } : entry));
        row.classList.remove('is-unread');
        row.querySelector('[data-mc-unread-chip]')?.remove();
        row.querySelector('[data-mark-notification]')?.remove();
        const trail = row.querySelector('.lq-row__trail');
        if (trail && lqPresentation && !trail.querySelector('[data-mc-read-chip]')) {
            trail.append(lqPresentation.createComponent('chip', { label: '已读', tone: 'neutral', size: 'sm', attrs: { 'data-mc-read-chip': '' } }));
        }
    }

    function syncInlineRead(row, summary, id) {
        showReadRow(row, id);
        if (Array.isArray(summary?.tabs)) applySummary(summary);
        if (typeof window.refreshMessageCenterBell === 'function') {
            void Promise.resolve(window.refreshMessageCenterBell({ allowPopup: false })).catch(() => {});
        }
    }

    function syncPreviewRead({ detail: { summary, ids } }) {
        if (!state.alive || !state.metadataReady) return;
        // Keep the page's notification-only scope and any expanded inline reply.
        const tabs = summary.tabs.filter(tab => !isNotificationsMode || tab.category !== PRIVATE_TAB)
            .map(tab => isNotificationsMode && tab.category === 'all'
                ? { ...tab, total_count: summary.notification_total_count, unread_count: summary.notification_unread_total }
                : tab);
        const privateChanged = state.summary.private_unread_total !== summary.private_unread_total;
        state.summary = { ...summary, tabs, unread_total: tabs[0].unread_count };
        renderTabs();
        updateHeroStats();
        if (state.currentTab === PRIVATE_TAB) {
            if (privateChanged) {
                // Only refresh the contact counts. Opening a conversation would
                // also mark messages outside this batch read.
                const snapshot = state.summary;
                void apiFetch('/api/message-center/private/contacts', { silent: true }).then(result => {
                    if (!state.alive || state.summary !== snapshot || state.currentTab !== PRIVATE_TAB) return;
                    state.contacts = result.contacts;
                    sortContactsInPlace();
                    renderContacts();
                }).catch(() => {});
            }
            return;
        }
        if (state.filterKey === 'unread' || !lqEnabled) {
            void loadItems();
            return;
        }
        for (const id of ids) {
            const row = feedEl.querySelector('[data-mark-notification="' + id + '"]')?.closest('.lq-row');
            if (row) showReadRow(row, id);
        }
    }

    function contactMatchesFilter(contact) {
        if (isPrivateMode && contact.is_blocked) {
            return false;
        }
        const keyword = state.contactKeyword.trim().toLowerCase();
        if (keyword) {
            const haystack = [
                contact.display_name,
                contact.subtitle,
                contact.last_message_preview,
            ].join(' ').toLowerCase();
            if (!haystack.includes(keyword)) {
                return false;
            }
            return true;
        }
        if (isPrivateMode) {
            const activeKey = state.currentContact ? buildContactKey(state.currentContact, state.currentScope) : '';
            const key = buildContactKey(contact.identity, contact.class_offering_id);
            const contacted = isContacted(contact);
            const hasDraft = Boolean(getDraftSummaryForContact(contact));
            if (!contacted && key !== activeKey && !hasDraft) {
                return false;
            }
        }
        if (state.filterKey === 'unread' && Number(contact.unread_count || 0) <= 0) {
            return false;
        }
        if (state.filterKey === 'today' && !String(contact.last_message_at || '').startsWith(localTodayKey())) {
            return false;
        }
        return true;
    }

    function createContactListButton(contact, { activeContactKey, showSubtitleInSearch = false } = {}) {
        const key = buildContactKey(contact.identity, contact.class_offering_id);
        const unread = Number(contact.unread_count || 0);
        const isSelected = key === activeContactKey;
        const displayName = String(contact.display_name || '联系人');
        const isAssistant = contact.role === 'assistant';
        const draftSummary = !isSelected ? getDraftSummaryForContact(contact) : '';
        const previewLine = String(contact.last_message_preview || '').trim() || (showSubtitleInSearch ? '' : '暂无消息');
        const shortTime = formatCompactTime(contact.last_message_at);

        const item = document.createElement('button');
        item.type = 'button';
        item.className = 'lq-chat-contact';
        item.dataset.selectContact = key;
        item.dataset.lqShape = 'surface';
        item.setAttribute('role', 'option');
        item.setAttribute('aria-selected', String(isSelected));
        if (isSelected) item.dataset.lqSelected = 'true';
        if (unread > 0) item.classList.add('is-unread');
        if (contact.subtitle) {
            item.setAttribute('data-lq-tip', String(contact.subtitle));
            item.setAttribute('data-lq-tip-placement', 'right');
        }

        const avatarWrap = document.createElement('span');
        avatarWrap.className = 'lq-chat-contact__avatar-wrap';
        const avatar = document.createElement('span');
        avatar.className = `lq-avatar lq-chat-contact__avatar${isAssistant ? ' is-assistant' : ''}`;
        avatar.dataset.size = '32';
        avatar.setAttribute('aria-hidden', 'true');
        if (isAssistant) {
            avatar.innerHTML = SVG_BOT;
        } else {
            avatar.textContent = displayName.trim().slice(0, 1) || '?';
        }
        avatarWrap.appendChild(avatar);
        if (unread > 0) {
            const badge = document.createElement('span');
            badge.className = 'lq-chat-contact__badge';
            badge.textContent = unread > 99 ? '99+' : String(unread);
            badge.setAttribute('aria-label', `${unread} 条未读`);
            avatarWrap.appendChild(badge);
        }

        const body = document.createElement('span');
        body.className = 'lq-chat-contact__body';

        const top = document.createElement('span');
        top.className = 'lq-chat-contact__top';
        const nameEl = document.createElement('strong');
        nameEl.className = 'lq-chat-contact__name';
        nameEl.textContent = displayName;
        top.appendChild(nameEl);
        if (shortTime) {
            const timeEl = document.createElement('time');
            timeEl.className = 'lq-chat-contact__time';
            timeEl.textContent = shortTime;
            top.appendChild(timeEl);
        }

        const previewEl = document.createElement('span');
        previewEl.className = 'lq-chat-contact__preview lq-messages__contact-preview';
        if (draftSummary) {
            const tag = document.createElement('span');
            tag.className = 'lq-chat-contact__draft';
            tag.textContent = '[草稿]';
            previewEl.append(tag, document.createTextNode(draftSummary));
        } else if (showSubtitleInSearch && !isContacted(contact) && contact.subtitle) {
            previewEl.className = 'lq-chat-contact__sub';
            previewEl.textContent = String(contact.subtitle);
        } else {
            previewEl.textContent = previewLine || '点击开始私信';
        }

        body.append(top, previewEl);
        item.append(avatarWrap, body);
        return item;
    }

    function renderContacts() {
        const visibleContacts = state.contacts.filter(contactMatchesFilter);
        const activeContact = getActiveContact();
        const activeContactKey = activeContact ? buildContactKey(activeContact.identity, activeContact.class_offering_id) : '';
        const searching = Boolean(state.contactKeyword.trim());
        if (recentContactsEl) {
            recentContactsEl.hidden = false;
            if (isPrivateMode) {
                // 私信页取消联系人分页：默认全量展示已联系会话（排除黑名单），搜索时展示可发起私信的新联系人。
                if (contactsPaginationEl) {
                    contactsPaginationEl.hidden = true;
                    contactsPaginationEl.replaceChildren();
                }
                if (visibleContacts.length) {
                    const fragment = document.createDocumentFragment();
                    if (searching) {
                        const existingList = visibleContacts.filter(isContacted);
                        const discoveryList = visibleContacts.filter((c) => !isContacted(c));
                        if (existingList.length) {
                            const label = document.createElement('div');
                            label.className = 'lq-chat-rail__group-label';
                            label.textContent = `已有会话 (${existingList.length})`;
                            fragment.appendChild(label);
                            existingList.forEach((contact) => {
                                fragment.appendChild(createContactListButton(contact, { activeContactKey, showSubtitleInSearch: true }));
                            });
                        }
                        if (discoveryList.length) {
                            const label = document.createElement('div');
                            label.className = 'lq-chat-rail__group-label';
                            label.textContent = `发起新私信 (${discoveryList.length})`;
                            fragment.appendChild(label);
                            discoveryList.forEach((contact) => {
                                fragment.appendChild(createContactListButton(contact, { activeContactKey, showSubtitleInSearch: true }));
                            });
                        }
                    } else {
                        visibleContacts.forEach((contact) => {
                            fragment.appendChild(createContactListButton(contact, { activeContactKey }));
                        });
                    }
                    recentContactsEl.replaceChildren(fragment);
                } else {
                    const empty = document.createElement('div');
                    empty.className = 'lq-chat-rail__empty';
                    empty.textContent = searching
                        ? '没有找到匹配的联系人'
                        : (state.filterKey === 'unread' ? '暂无未读会话' : '暂无私信会话，在上方搜索联系人即可发起私信');
                    recentContactsEl.replaceChildren(empty);
                }
            } else {
                const contactPageSize = clampPageSize(state.contactPageSize, DEFAULT_CONTACT_PAGE_SIZE);
                const contactTotalPages = visibleContacts.length > 0 ? Math.ceil(visibleContacts.length / contactPageSize) : 0;
                if (contactTotalPages > 0 && state.contactPage > contactTotalPages) {
                    state.contactPage = contactTotalPages;
                } else if (contactTotalPages === 0) {
                    state.contactPage = 1;
                }
                const startIdx = (state.contactPage - 1) * contactPageSize;
                const pageContacts = visibleContacts.slice(startIdx, startIdx + contactPageSize);
                if (pageContacts.length) {
                    const fragment = document.createDocumentFragment();
                    pageContacts.forEach((contact) => {
                        fragment.appendChild(createContactListButton(contact, { activeContactKey }));
                    });
                    recentContactsEl.replaceChildren(fragment);
                } else {
                    const empty = document.createElement('div');
                    empty.className = 'lq-chat-rail__empty';
                    empty.textContent = searching || state.filterKey === 'unread' ? '没有匹配的会话' : '暂无私信联系人';
                    recentContactsEl.replaceChildren(empty);
                }
                if (contactTotalPages > 1) {
                    renderPaginationBar(contactsPaginationEl, {
                        totalCount: visibleContacts.length,
                        page: state.contactPage,
                        pageSize: contactPageSize,
                        totalPages: contactTotalPages,
                        unitLabel: '位',
                        inputId: 'message-center-contact-page-size',
                        pagerLabel: '联系人列表分页',
                        compact: true,
                        onPageChange: (targetPage) => {
                            state.contactPage = targetPage;
                            renderContacts();
                        },
                        onPageSizeChange: (nextSize) => {
                            state.contactPageSize = nextSize;
                            state.contactPage = 1;
                            saveStoredPageSize(CONTACT_PAGE_SIZE_STORAGE_KEY, nextSize);
                            renderContacts();
                        },
                    });
                } else if (contactsPaginationEl) {
                    contactsPaginationEl.hidden = true;
                    contactsPaginationEl.replaceChildren();
                }
            }
        }
        const options = isPrivateMode
            ? state.contacts.filter((contact) => !contact.is_blocked)
            : [...visibleContacts];

        if (activeContact) {
            const activeKey = buildContactKey(activeContact.identity, activeContact.class_offering_id);
            if (!options.some((contact) => buildContactKey(contact.identity, contact.class_offering_id) === activeKey)) {
                options.unshift(activeContact);
            }
        }

        contactSelectEl.disabled = options.length === 0;
        contactSelectEl.innerHTML = `
            <option value="">请选择联系人</option>
            ${options.map((contact) => {
                const contactKey = buildContactKey(contact.identity, contact.class_offering_id);
                const unreadSuffix = Number(contact.unread_count || 0) > 0 ? ` (${Number(contact.unread_count || 0)})` : '';
                const optionLabel = [
                    contact.display_name || '联系人',
                    contact.subtitle || contact.role || '',
                ].filter(Boolean).join(' - ');
                return `
                    <option
                        value="${escapeHtml(contactKey)}"
                        data-contact="${escapeHtml(contact.identity)}"
                        data-scope="${contact.class_offering_id == null ? '' : Number(contact.class_offering_id)}"
                    >
                        ${escapeHtml(`${optionLabel}${unreadSuffix}`)}
                    </option>
                `;
            }).join('')}
        `;

        if (activeContact) {
            contactSelectEl.value = buildContactKey(activeContact.identity, activeContact.class_offering_id);
        } else {
            contactSelectEl.value = '';
        }

        if (!activeContact) {
            renderEmpty(contactCurrentEl, '暂未选择联系人',
                options.length > 0 ? '请先通过搜索和下拉列表选择要打开的会话。' : '当前筛选条件下没有匹配的联系人。');
            publishWorkspaceSnapshot();
            return;
        }

        if (lqEnabled) {
            // Shared Card carries the selected pairing (fill + ink) via data-lq-selected;
            // the business selection itself still lives in the native select above.
            const unread = Number(activeContact.unread_count || 0);
            const preview = document.createElement('p');
            preview.textContent = activeContact.last_message_preview || '暂无私信记录';
            const card = lqContent.createContent('card', {
                title: activeContact.display_name || '联系人', variant: 'flat',
                meta: activeContact.subtitle || activeContact.role || '',
                attrs: { 'data-contact-current': '' },
            }, { body: [preview] });
            card.dataset.lqComponent = 'surface';
            card.dataset.lqSelected = 'true';
            card.querySelector('.lq-card__actions').append(lqPresentation.createComponent('chip', {
                label: unread > 0 ? `${unread} 条未读` : '已选择', tone: unread > 0 ? 'primary' : 'neutral', size: 'sm',
            }));
            contactCurrentEl.replaceChildren(card);
            publishWorkspaceSnapshot();
            return;
        }
        contactCurrentEl.innerHTML = `
            <div class="message-center-contact__meta">
                <strong class="message-center-contact__name">${escapeHtml(activeContact.display_name || '联系人')}</strong>
                ${Number(activeContact.unread_count || 0) > 0 ? `<span class="message-center-tab__count">${Number(activeContact.unread_count || 0)}</span>` : '<span class="message-center-pill">已选择</span>'}
            </div>
            <div class="message-center-contact__subtitle">${escapeHtml(activeContact.subtitle || activeContact.role || '')}</div>
            <div class="message-center-contact__preview">${escapeHtml(activeContact.last_message_preview || '暂无私信记录')}</div>
        `;
        publishWorkspaceSnapshot();
    }

    function renderBlocks() {
        const blocksDetails = blocksDetailsEl || blockListEl?.closest('details.message-center-blocks');
        const hasBlocks = Array.isArray(state.blocks) && state.blocks.length > 0;
        if (blockCountEl) {
            blockCountEl.textContent = String(hasBlocks ? state.blocks.length : 0);
            if (isPrivateMode) {
                blockCountEl.hidden = !hasBlocks;
            }
        }
        if (activeBlocksModal) {
            activeBlocksModal.refresh();
        }
        if (isPrivateMode) {
            if (blocksDetails) {
                blocksDetails.open = false;
                blocksDetails.hidden = true;
            }
            publishWorkspaceSnapshot();
            return;
        }
        if (!hasBlocks) {
            blockListEl.innerHTML = '<p class="message-center-block-empty">黑名单为空</p>';
            if (blocksDetails) {
                blocksDetails.open = false;
            }
            publishWorkspaceSnapshot();
            return;
        }

        if (blocksDetails) {
            blocksDetails.hidden = false;
            blocksDetails.open = true;
        }
        if (lqEnabled) {
            blockListEl.replaceChildren(lqContent.createContent('list', { label: '黑名单', items: state.blocks.map(block => ({
                title: block.display_name || '联系人', meta: block.role || '',
                actions: [{ label: '解除', variant: 'ghost', size: 'sm', attrs: { 'data-unblock': String(block.identity) } }],
            })) }));
            publishWorkspaceSnapshot();
            return;
        }
        blockListEl.innerHTML = state.blocks.map((block) => `
            <div class="message-center-block-item">
                <div>
                    <strong>${escapeHtml(block.display_name || '联系人')}</strong>
                    <div class="message-center-conversation__hint">${escapeHtml(block.role || '')}</div>
                </div>
                <button data-lq-component="button"
                    type="button"
                    class="lq-btn lq-btn--sm btn btn-ghost lq-btn--ghost btn-sm"
                    data-unblock="${escapeHtml(block.identity)}"
                >
                    解除
                </button>
            </div>
        `).join('');
        publishWorkspaceSnapshot();
    }

    function syncContact(contact, messages = null) {
        const contactKey = buildContactKey(contact.identity, contact.class_offering_id);
        const existingIndex = state.contacts.findIndex((item) => buildContactKey(item.identity, item.class_offering_id) === contactKey);
        const prev = existingIndex >= 0 ? state.contacts[existingIndex] : null;
        const latestMsg = Array.isArray(messages) && messages.length ? messages[messages.length - 1] : null;
        const derivedPreview = latestMsg
            ? (String(latestMsg.content || '').replace(/\s+/g, ' ').trim()
                || (Array.isArray(latestMsg.attachments) && latestMsg.attachments.length ? `[附件 × ${latestMsg.attachments.length}]` : ''))
            : '';
        const derivedAt = latestMsg ? String(latestMsg.created_at || '') : '';
        const merged = {
            ...(prev || {}),
            ...contact,
            last_message_preview: String(contact.last_message_preview || '').trim()
                || derivedPreview
                || String(prev?.last_message_preview || '').trim(),
            last_message_at: String(contact.last_message_at || '').trim()
                || derivedAt
                || String(prev?.last_message_at || '').trim(),
            unread_count: 0,
        };
        if (existingIndex >= 0) {
            state.contacts[existingIndex] = merged;
        } else {
            state.contacts.unshift(merged);
        }
        sortContactsInPlace();
    }

    function scrollConversationToBottom() {
        window.requestAnimationFrame(() => {
            conversationBodyEl.scrollTop = conversationBodyEl.scrollHeight;
        });
    }

    function updateContactPreviewFromMessage(message) {
        const contactKey = buildContactKey(state.currentContact, state.currentScope);
        const existingIndex = state.contacts.findIndex((contact) => buildContactKey(contact.identity, contact.class_offering_id) === contactKey);
        if (existingIndex < 0) {
            return;
        }
        const attachmentCount = Array.isArray(message.attachments) ? message.attachments.length : 0;
        state.contacts[existingIndex] = {
            ...state.contacts[existingIndex],
            unread_count: 0,
            last_message_preview: String(message.content || '') || (attachmentCount ? `${attachmentCount} 个附件` : ''),
            last_message_at: String(message.created_at || ''),
            last_message_is_outgoing: Boolean(message.is_outgoing),
        };
        sortContactsInPlace();
    }

    function appendMessageToConversation(message, { shouldRender = true } = {}) {
        if (!state.conversation) {
            return;
        }
        const messages = Array.isArray(state.conversation.messages) ? [...state.conversation.messages] : [];
        messages.push(message);
        state.conversation = {
            ...state.conversation,
            messages,
        };
        updateContactPreviewFromMessage(message);
        if (shouldRender) {
            renderContacts();
            renderConversation();
            scrollConversationToBottom();
        }
    }

    function filteredMessages() {
        if (!state.conversation?.messages) {
            return [];
        }
        const keyword = state.keyword.trim().toLowerCase();
        if (!keyword) {
            return state.conversation.messages;
        }
        return state.conversation.messages.filter((message) => (
            String(message.content || '').toLowerCase().includes(keyword)
            || String(message.sender_display_name || '').toLowerCase().includes(keyword)
            || (Array.isArray(message.attachments) && message.attachments.some((attachment) => (
                String(attachment.name || '').toLowerCase().includes(keyword)
            )))
        ));
    }

    function buildRenderableMessages() {
        const messages = [...filteredMessages()];
        if (!state.aiReplyJob || state.aiReplyJob.conversation_key !== state.conversation?.conversation_key || state.conversation?.contact?.role !== 'assistant') {
            return messages;
        }

        if (state.aiReplyJob.status === 'failed') {
            messages.push({
                id: `ai-reply-job-${state.aiReplyJob.id}`,
                sender_role: 'assistant',
                sender_display_name: state.conversation.contact.display_name || 'AI 助教',
                created_at: state.aiReplyJob.finished_at || state.aiReplyJob.updated_at || state.aiReplyJob.created_at,
                content: 'AI 助教这次没有成功生成回复。',
                status_copy: '稍后可以再发一条消息继续对话。',
                is_outgoing: false,
                is_virtual: true,
                virtual_status: 'failed',
            });
            return messages;
        }

        if (isActiveAiReplyJob(state.aiReplyJob)) {
            messages.push({
                id: `ai-reply-job-${state.aiReplyJob.id}`,
                sender_role: 'assistant',
                sender_display_name: state.conversation.contact.display_name || 'AI 助教',
                created_at: state.aiReplyJob.started_at || state.aiReplyJob.created_at,
                content: 'AI 助教正在整理回复...',
                status_copy: '你现在可以继续浏览其他区域，回复完成后会自动出现在这里。',
                is_outgoing: false,
                is_virtual: true,
                virtual_status: 'pending',
            });
        }

        return messages;
    }

    function renderConversation() {
        const conversation = state.conversation;
        const contact = conversation?.contact;
        state.attachmentPreviewItems.clear();
        if (state.conversationStatus === 'loading' || state.conversationStatus === 'error'
            || state.bootstrapStatus === 'error' || state.bootstrapStatus === 'loading') {
            const activeContact = getActiveContact();
            conversationHeaderEl.innerHTML = `<div class="message-center-conversation__identity"><h2 class="message-center-pane-title">${escapeHtml(activeContact?.display_name || '私信会话')}</h2></div>`;
            if (state.bootstrapStatus === 'error') {
                renderLoadFailure(conversationBodyEl, '消息中心加载失败', state.bootstrapError, () => { void bootstrap(); });
            } else if (state.conversationStatus === 'error') {
                renderLoadFailure(conversationBodyEl, '私信会话加载失败', state.conversationError,
                    () => { void loadConversation(state.currentContact, state.currentScope); });
            } else {
                setLoading(conversationBodyEl, '正在加载私信会话...');
            }
            // A draft remains editable while the selected recipient is being
            // checked; sending and attachment selection require a ready reply.
            composeInputEl.disabled = !state.currentContact;
            composeInputEl.placeholder = '可先整理草稿，会话加载成功后再发送';
            if (emojiTriggerEl) emojiTriggerEl.disabled = !state.currentContact;
            updateSendButtonState();
            return;
        }
        if (!contact) {
            conversationHeaderEl.innerHTML = `
                <div class="message-center-conversation__identity">
                    <h2 class="message-center-pane-title">选择会话</h2>
                </div>
            `;
            renderEmpty(
                conversationBodyEl,
                '还没有打开私信会话',
                isPrivateMode
                    ? '在左侧选择已联系会话，或通过上方搜索栏查找新联系人开始对话。'
                    : '从左侧选择一个联系人开始对话。',
            );
            composeInputEl.disabled = true;
            composeInputEl.placeholder = '选择联系人后输入消息…';
            if (composeHintEl) {
                composeHintEl.textContent = '请先选择联系人。';
                composeHintEl.hidden = false;
            }
            if (emojiTriggerEl) {
                emojiTriggerEl.disabled = true;
            }
            setAttachmentButtonsDisabled(true);
            updateSendButtonState();
            publishWorkspaceSnapshot();
            return;
        }

        const blockLabel = contact.is_blocked ? '解除黑名单' : '加入黑名单';
        const blockAction = contact.can_block ? `
            <button data-lq-component="button"
                type="button"
                class="lq-btn lq-btn--sm lq-btn--icon ${contact.is_blocked ? 'lq-btn--soft is-blocked-active' : 'lq-btn--ghost'}"
                data-toggle-block="${escapeHtml(contact.identity)}"
                data-toggle-scope="${contact.class_offering_id == null ? '' : Number(contact.class_offering_id)}"
                data-is-blocked="${contact.is_blocked ? '1' : '0'}"
                aria-label="${escapeHtml(blockLabel)}"
                data-lq-tip="${escapeHtml(blockLabel)}"
            >
                <span class="lq-btn__icon" aria-hidden="true">${contact.is_blocked ? SVG_USER_CHECK : SVG_USER_X}</span>
            </button>
        ` : '';

        const canReport = contact.role !== 'assistant' && Boolean(contact.identity);
        const reportAction = canReport ? `
            <button data-lq-component="button"
                type="button"
                class="lq-btn lq-btn--sm lq-btn--ghost lq-btn--icon lq-chat-report-btn"
                data-report-contact="${escapeHtml(contact.identity)}"
                data-report-scope="${contact.class_offering_id == null ? '' : Number(contact.class_offering_id)}"
                aria-label="举报联系人"
                data-lq-tip="举报联系人"
            >
                <span class="lq-btn__icon" aria-hidden="true">${SVG_FLAG}</span>
            </button>
        ` : '';

        // Real-name student/teacher contacts open the 个人信息面板 (social/user_card_trigger.js).
        const cardIdentity = ['student', 'teacher'].includes(contact.role) && Number(contact.user_pk) > 0
            ? `${contact.role}:${Number(contact.user_pk)}` : '';
        const contactName = escapeHtml(contact.display_name || '联系人');
        const contactInitial = escapeHtml(String(contact.display_name || '?').trim().slice(0, 1) || '?');
        const subtitleParts = [
            contact.subtitle || '',
            contact.is_blocked_by_contact ? '对方不接收你的私信' : '',
        ].filter(Boolean);
        conversationHeaderEl.innerHTML = `
            <div class="message-center-conversation__identity lq-chat-stage__identity">
                <span class="lq-avatar lq-chat-stage__avatar${contact.role === 'assistant' ? ' is-assistant' : ''}" data-size="32" aria-hidden="true">${contact.role === 'assistant' ? SVG_BOT : contactInitial}</span>
                <div class="lq-chat-stage__name-wrap">
                    <h2 class="message-center-pane-title">${cardIdentity
                        ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--link lq-btn--sm lq-chat-stage__name-btn" data-user-card="${escapeHtml(cardIdentity)}" aria-haspopup="dialog" data-lq-tip="查看资料">${contactName}</button>`
                        : contactName}</h2>
                    ${subtitleParts.length ? `<p class="message-center-conversation__hint lq-chat-stage__meta">${escapeHtml(subtitleParts.join(' · '))}</p>` : ''}
                </div>
            </div>
            <div class="message-center-conversation__tools">
                ${contact.is_blocked ? '<span class="message-center-pill is-danger" data-blocked-badge>已拉黑</span>' : ''}
                ${blockAction}
                ${reportAction}
            </div>
        `;

        if (lqEnabled && contact.is_blocked) {
            conversationHeaderEl.querySelector('[data-blocked-badge]')?.replaceWith(lqPresentation.createComponent('chip', { label: '已拉黑', tone: 'danger', size: 'sm' }));
        }
        const messages = buildRenderableMessages();
        if (searchCountEl) {
            const kw = state.keyword.trim();
            if (kw) {
                searchCountEl.textContent = `匹配 ${messages.length} 条`;
                searchCountEl.hidden = false;
            } else {
                searchCountEl.textContent = '';
                searchCountEl.hidden = true;
            }
        }
        if (messages.length === 0) {
            renderEmpty(conversationBodyEl, state.keyword ? '没有匹配的消息' : '暂无私信记录', state.keyword ? '尝试更换搜索关键词。' : '在下方输入内容、拖拽文件或按 Ctrl+V 粘贴截图开始对话。');
            syncJumpBottomButton();
        } else if (lqEnabled) {
            const stream = document.createElement('div'); stream.className = 'lq-messages__stream';
            let lastDateKey = '';
            messages.forEach((message, index) => {
                const virtual = Boolean(message.is_virtual), isAssistant = !virtual && message.sender_role === 'assistant';
                const dateKey = virtual ? lastDateKey : extractLocalDateKey(message.created_at);
                const dateChanged = Boolean(dateKey && dateKey !== lastDateKey);
                if (dateChanged) {
                    const dividerLabel = formatDateDividerLabel(message.created_at);
                    if (dividerLabel) {
                        const divider = document.createElement('div');
                        divider.className = 'lq-chat-date-divider';
                        divider.setAttribute('role', 'separator');
                        const span = document.createElement('span');
                        span.textContent = dividerLabel;
                        divider.appendChild(span);
                        stream.append(divider);
                    }
                    lastDateKey = dateKey;
                }
                const content = document.createElement('div');
                if (isAssistant && typeof globalThis.MarkdownRuntime?.parse === 'function') {
                    content.className = 'lq-prose'; content.innerHTML = globalThis.MarkdownRuntime.parse(message.content || '');
                } else content.textContent = message.content || '';
                const attachments = document.createElement('template'); attachments.innerHTML = renderMessageAttachments(message.attachments);
                const previous = messages[index - 1];
                const bubble = lqContent.createContent('bubble', {
                    author: message.sender_display_name || (message.is_outgoing ? '我' : '联系人'),
                    time: formatDate(message.created_at || '') || '时间未知',
                    side: message.is_outgoing ? 'outgoing' : 'incoming',
                    connected: Boolean(!dateChanged && previous && message.sender_identity && previous.sender_identity === message.sender_identity && Boolean(previous.is_outgoing) === Boolean(message.is_outgoing) && !virtual),
                    attrs: { 'data-message-id': String(message.id ?? '') },
                }, { content: [content, attachments.content] });
                if (message.status_copy) {
                    const note = document.createElement('p'); note.className = 'lq-messages__status-copy'; note.textContent = message.status_copy;
                    bubble.querySelector('.lq-bubble__content').append(note);
                }
                if (virtual) bubble.dataset.tone = message.virtual_status === 'failed' ? 'danger' : 'info';
                stream.append(bubble);
            });
            conversationBodyEl.replaceChildren(stream);
            window.requestAnimationFrame(syncJumpBottomButton);
        } else {
            conversationBodyEl.innerHTML = `
                <div class="message-center-messages">
                    ${messages.map((message) => {
                        const isVirtual = Boolean(message.is_virtual);
                        const isAiReply = !isVirtual && message.sender_role === 'assistant';
                        const rawContent = message.content || '';
                        const contentHtml = isAiReply && typeof globalThis.MarkdownRuntime?.parse === 'function'
                            ? globalThis.MarkdownRuntime.parse(rawContent)
                            : escapeHtml(rawContent);
                        const contentClass = isAiReply
                            ? 'message-center-message__content md-content'
                            : 'message-center-message__content';
                        const articleClass = [
                            'message-center-message lq-bubble',
                            message.is_outgoing ? 'is-outgoing lq-bubble--outgoing' : 'lq-bubble--incoming',
                            isAiReply ? 'lq-bubble--assistant' : '',
                            isVirtual ? 'is-status-note' : '',
                            message.virtual_status === 'failed' ? 'is-failed' : '',
                        ].filter(Boolean).join(' ');
                        return `
                            <article class="${articleClass}" data-lq-component="bubble">
                                <div class="message-center-message__meta">
                                    <strong class="lq-bubble__author">${escapeHtml(message.sender_display_name || '')}</strong>
                                    <span class="lq-bubble__time">${escapeHtml(formatDate(message.created_at || ''))}</span>
                                </div>
                                ${rawContent ? `<div class="${contentClass} lq-bubble__content">${contentHtml}</div>` : ''}
                                ${renderMessageAttachments(message.attachments)}
                                ${message.status_copy ? `<div class="message-center-message__status">${escapeHtml(message.status_copy)}</div>` : ''}
                            </article>
                        `;
                    }).join('')}
                </div>
            `;
        }

        if (state.aiReplyPollError) {
            let notice;
            if (lqEnabled) {
                notice = lqContent.createContent('empty', { reason: 'error', title: 'AI 回复状态同步失败', description: state.aiReplyPollError, variant: 'card',
                    attrs: { 'data-ai-poll-error': '' }, actions: [{ label: '刷新会话', variant: 'soft', attrs: { 'data-ai-poll-retry': '' } }] });
                notice.setAttribute('role', 'status');
            } else {
                notice = document.createElement('div');
                notice.className = 'lq-surface message-center-empty__card';
                notice.dataset.lqComponent = 'surface';
                notice.dataset.aiPollError = '';
                notice.innerHTML = `<p role="status">${escapeHtml(state.aiReplyPollError)}</p><button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass" data-ai-poll-retry>刷新会话</button>`;
            }
            notice.querySelector('[data-ai-poll-retry]').addEventListener('click', () => { void loadConversation(state.currentContact, state.currentScope, { showLoading: false }); });
            conversationBodyEl.prepend(notice);
        }
        const canSend = Boolean(contact.can_send);
        composeInputEl.disabled = !canSend;
        if (emojiTriggerEl) {
            emojiTriggerEl.disabled = !canSend;
        }
        setAttachmentButtonsDisabled(!canSend);
        composeInputEl.placeholder = canSend
            ? (isCurrentConversationAiPending() ? 'AI 助教正在回复，可先编辑下一条消息…' : `发送给 ${contact.display_name || '联系人'}…（Ctrl+V 粘贴截图/文件）`)
            : (contact.is_blocked ? '对方已在黑名单中，解除后才能发送' : '当前无法向该联系人发送消息');
        if (composeHintEl) {
            if (!canSend) {
                composeHintEl.textContent = contact.is_blocked ? '对方已在黑名单中，解除后才能发送。' : '当前会话只可查看，暂不能发送新消息。';
                composeHintEl.hidden = false;
            } else {
                composeHintEl.textContent = '';
                composeHintEl.hidden = true;
            }
        }
        formPresentation?.refresh();

        updateSendButtonState();
        publishWorkspaceSnapshot();
    }

    function updateActionButtons() {
        const busy = Boolean(state.actionLease);
        app.querySelectorAll('#message-center-mark-read, [data-mark-notification], [data-unblock], [data-toggle-block], [data-block-sender]').forEach((button) => {
            button.disabled = busy;
            button.setAttribute('aria-busy', String(busy));
        });
        app.querySelectorAll('[data-open-notification]').forEach((link) => {
            if (busy) link.setAttribute('aria-disabled', 'true');
            else link.removeAttribute('aria-disabled');
        });
    }

    function actionViewKey() {
        return JSON.stringify([state.currentTab, state.currentContact, state.currentScope,
            state.keyword, state.filterKey, state.contactKeyword, state.page, state.pageSize]);
    }

    function validMutationSummary(response) {
        return response?.status === 'success' && Array.isArray(response.summary?.tabs);
    }

    async function runMessageMutation({ url, config, validate, successMessage, href = '' }) {
        if (!state.alive || state.actionLease) return false;
        const lease = { href, epoch: state.viewEpoch, view: actionViewKey(), navigation: ++state.navigationIntent };
        state.actionLease = lease;
        updateActionButtons();
        try {
            const response = await apiFetch(url, { ...config, silent: true });
            if (!state.alive || state.actionLease !== lease) return false;
            if (!validMutationSummary(response) || !validate(response)) {
                throw new Error('操作结果尚未确认，请刷新页面核对。');
            }
            if (href) {
                if (lease.navigation !== state.navigationIntent || lease.epoch !== state.viewEpoch
                    || lease.view !== actionViewKey()) return false;
                // The native open URL retains the server's ownership check. A
                // slow optional bell refresh must not hold the actual action.
                try {
                    if (typeof window.refreshMessageCenterBell === 'function') {
                        void Promise.resolve(window.refreshMessageCenterBell({ allowPopup: false })).catch(() => {});
                    }
                } catch { /* The auxiliary bell never owns navigation. */ }
                window.location.href = href;
                return true;
            }
            // Mutation replies contain full metadata snapshots. Revalidate via
            // the existing current-view owner instead of applying a stale list
            // or restoring the mutation target's old classroom scope.
            const refreshRequest = state.bootstrapRequest + 1;
            const refreshed = await bootstrap({ focusComposer: false });
            if (!state.alive || state.actionLease !== lease) return false;
            if (refreshed) showToast(successMessage, 'success');
            else if (state.bootstrapRequest === refreshRequest && currentLoadState().status === 'error') {
                showToast(`${successMessage}，但刷新失败，请重试。`, 'warning');
            }
            return true;
        } catch (error) {
            if (state.alive && state.actionLease === lease && !error.suppressToast) {
                showToast(error.message || '操作失败，请稍后重试。', 'error');
            }
            return false;
        } finally {
            if (state.actionLease === lease) {
                state.actionLease = null;
                if (state.alive) updateActionButtons();
            }
        }
    }

    function markRead(payload, { successMessage = '该通知已标记为已读', href = '' } = {}) {
        return runMessageMutation({
            url: '/api/message-center/read',
            config: { method: 'POST', body: { ...payload, include_private: !isNotificationsMode } },
            validate: (response) => Number.isSafeInteger(response.updated_count) && response.updated_count >= 0,
            successMessage,
            href,
        });
    }

    async function loadItems() {
        const request = ++state.itemsRequest;
        state.viewEpoch++;
        const queryKey = JSON.stringify([state.currentTab, state.keyword, state.filterKey, state.page, state.pageSize]);
        const owns = () => state.alive && request === state.itemsRequest && state.currentTab !== PRIVATE_TAB
            && queryKey === JSON.stringify([state.currentTab, state.keyword, state.filterKey, state.page, state.pageSize]);
        clearAiReplyPolling();
        privatePanelEl.hidden = true;
        if (feedShellEl) feedShellEl.hidden = false;
        feedEl.hidden = false;
        if (!state.metadataReady) {
            if (state.bootstrapStatus === 'error') renderLoadFailure(feedEl, '消息中心加载失败', state.bootstrapError, () => { void bootstrap(); });
            else setLoading(feedEl, '正在加载消息分类...');
            publishWorkspaceSnapshot();
            return false;
        }
        state.bootstrapStatus = 'ready'; state.bootstrapError = '';
        state.itemsStatus = 'loading'; state.itemsError = '';
        setLoading(feedEl, '正在加载消息列表...');
        if (paginationEl) paginationEl.hidden = true;
        publishWorkspaceSnapshot();
        const params = new URLSearchParams({
            category: state.currentTab,
            keyword: state.keyword,
            filter: state.filterKey,
            page: String(state.page),
            page_size: String(state.pageSize),
        });
        appendModeParams(params);
        try {
            const response = await apiFetch(`/api/message-center/items?${params.toString()}`, { silent: true });
            if (!owns()) return false;
            if (!Array.isArray(response?.items)) throw new Error('未取得完整的消息列表，请重试。');
            state.items = response.items;
            const totalCount = response.total_count != null ? Math.max(0, Number(response.total_count || 0)) : state.items.length;
            const respPageSize = response.page_size != null ? clampPageSize(response.page_size, state.pageSize) : state.pageSize;
            const respTotalPages = response.total_pages != null
                ? Math.max(0, Number(response.total_pages || 0))
                : (totalCount > 0 ? Math.ceil(totalCount / respPageSize) : 0);
            const respPage = response.page != null ? Math.max(1, Number(response.page || 1)) : state.page;
            state.totalItemsCount = totalCount;
            state.pageSize = respPageSize;
            state.totalPages = respTotalPages;
            state.page = respTotalPages > 0 ? Math.min(respPage, respTotalPages) : 1;
            state.itemsStatus = 'ready';
            updateUrl();
            renderItems();
            publishWorkspaceSnapshot();
            return true;
        } catch (error) {
            if (!owns()) return false;
            state.itemsStatus = 'error'; state.itemsError = error.message || '请稍后重试。';
            renderLoadFailure(feedEl, '消息列表加载失败', state.itemsError, () => { void loadItems(); });
            if (paginationEl) paginationEl.hidden = true;
            publishWorkspaceSnapshot();
            return false;
        }
    }

    async function loadConversation(contactIdentity, scope, options = {}) {
        const { showLoading = true, scrollToBottom = true, focusComposer = false } = options;
        const request = ++state.conversationRequest;
        state.viewEpoch++;
        if (state.metadataReady) { state.bootstrapStatus = 'ready'; state.bootstrapError = ''; }
        const key = conversationViewKey(contactIdentity, scope);
        activateDraft(key);
        const owns = () => state.alive && request === state.conversationRequest
            && state.currentTab === PRIVATE_TAB && key === conversationViewKey();
        clearAiReplyPolling();
        state.currentContact = contactIdentity;
        state.currentScope = normalizeScope(scope);
        state.conversationStatus = 'loading'; state.conversationError = '';
        if (state.loadedConversationKey !== key) { state.conversation = null; state.aiReplyJob = null; }
        if (showLoading) {
            renderConversation();
        } else {
            updateSendButtonState();
        }
        updateUrl();
        if (!state.metadataReady) return false;
        const params = new URLSearchParams({
            contact: contactIdentity,
            limit: '150',
        });
        if (state.currentScope != null) {
            params.set('scope', String(state.currentScope));
        }
        try {
            const response = await apiFetch(`/api/message-center/private/conversation?${params.toString()}`, { silent: true, conditional: true });
            if (!owns()) return false;
            if (!response?.conversation?.contact || !Array.isArray(response.conversation.messages)
                || response.conversation.contact.identity !== contactIdentity) throw new Error('未取得完整的会话信息，请重试。');
            state.conversation = response.conversation;
            state.loadedConversationKey = key;
            state.conversationStatus = 'ready';
            syncAiReplyJob(state.conversation?.ai_reply_job || null);
            applySummary(response.summary || state.summary);
            if (state.conversation?.contact) syncContact(state.conversation.contact, state.conversation.messages);
            renderContacts();
            renderConversation();
            if (scrollToBottom && !state.keyword.trim()) scrollConversationToBottom();
            if (focusComposer && !composeInputEl.disabled) composeInputEl.focus();
            updateHeroStats();
            updateUrl();
            return true;
        } catch (error) {
            if (!owns()) return false;
            state.conversationStatus = 'error';
            state.conversationError = error.status === 404 ? '会话当前不可用，请重新选择联系人或重试。'
                : error.message || '暂时无法加载会话，请重试。';
            renderConversation();
            return false;
        }
    }

    async function setTab(tab) {
        state.viewEpoch++; state.conversationRequest++; state.itemsRequest++;
        if (state.metadataReady) { state.bootstrapStatus = 'ready'; state.bootstrapError = ''; }
        state.currentTab = tab;
        state.page = 1;
        renderTabs();
        updateHeroStats();
        updateUrl();

        if (state.currentTab === PRIVATE_TAB) {
            privatePanelEl.hidden = false;
            if (feedShellEl) feedShellEl.hidden = true;
            feedEl.hidden = true;
            renderContacts();
            renderBlocks();

            if (state.currentContact) {
                await loadConversation(state.currentContact, state.currentScope);
                return;
            }

            const nextContact = getFirstVisibleContact();
            if (nextContact) {
                await loadConversation(nextContact.identity, nextContact.class_offering_id);
                return;
            }

            state.conversation = null;
            state.conversationStatus = 'idle';
            state.aiReplyJob = null;
            renderConversation();
            publishWorkspaceSnapshot();
            return;
        }

        clearAiReplyPolling();
        state.currentContact = '';
        activateDraft('');
        state.currentScope = null;
        state.conversation = null;
        state.conversationStatus = 'idle';
        state.aiReplyJob = null;
        await loadItems();
    }

    async function markCurrentRead() {
        if (!state.alive || state.actionLease) return;
        if (state.currentTab === PRIVATE_TAB) {
            if (!state.currentContact) {
                showToast('当前没有打开私信会话', 'warning');
                return;
            }
            const lease = {};
            state.actionLease = lease;
            updateActionButtons();
            try {
                if (await loadConversation(state.currentContact, state.currentScope, { showLoading: false, scrollToBottom: false })) {
                    showToast('当前私信会话已更新为已读', 'success');
                }
            } catch (error) {
                if (state.alive && state.actionLease === lease && !error.suppressToast) {
                    showToast(error.message || '更新已读状态失败，请重试。', 'error');
                }
            } finally {
                if (state.actionLease === lease) {
                    state.actionLease = null;
                    if (state.alive) updateActionButtons();
                }
            }
            return;
        }

        const category = state.currentTab;
        const label = currentTabConfig().label || '所选分类';
        await markRead({ category }, { successMessage: `已将“${label}”标记为已读` });
    }

    async function handleWorkspaceCommand(event) {
        const detail = event instanceof CustomEvent ? event.detail : {};
        const type = String(detail?.type || '');
        if (type === 'set-tab') {
            const tab = String(detail.tab || 'all');
            if (tab === PRIVATE_TAB && isNotificationsMode) {
                window.location.href = '/profile?section=private&tab=private_message#profile-message-center';
                return;
            }
            await setTab(tab);
            return;
        }
        if (type === 'refresh') {
            if (await bootstrap()) showToast('消息中心已刷新', 'success');
            return;
        }
        if (type === 'mark-read') {
            await markCurrentRead();
            return;
        }
        if (type === 'focus-search') {
            searchEl?.focus();
            return;
        }
        if (type === 'focus-composer' && !composeInputEl.disabled) {
            composeInputEl.focus();
        }
    }

    async function toggleBlock(identity, scope, isBlocked) {
        if (!identity) {
            return;
        }

        const requestConfig = isBlocked
            ? { method: 'DELETE', silent: true }
            : {
                method: 'POST',
                body: {
                    contact_identity: identity,
                    class_offering_id: normalizeScope(scope),
                },
                silent: true,
            };

        const url = isBlocked
            ? `/api/message-center/private/blocks?contact_identity=${encodeURIComponent(identity)}`
            : '/api/message-center/private/blocks';

        const name = state.contacts.find((contact) => contact.identity === identity)?.display_name
            || state.blocks.find((block) => block.identity === identity)?.display_name || '该联系人';
        return runMessageMutation({
            url,
            config: requestConfig,
            validate: (response) => Array.isArray(response.blocks) && Array.isArray(response.contacts)
                && (isBlocked ? Number.isSafeInteger(response.removed_count) && response.removed_count >= 0
                    : response.block?.identity === identity),
            successMessage: isBlocked ? `已将“${name}”移出黑名单` : `已将“${name}”加入黑名单`,
        });
    }

    async function sendMessage(event) {
        event.preventDefault();

        // The lq send button is never natively `disabled` (see
        // setSubmitButtonVisualState) so it stays keyboard/AT reachable;
        // this reads the same aria-disabled attribute back as an explicit,
        // self-contained guard that does not depend on the CSS pointer-events
        // trick or on the disabled-derivation logic below staying in sync.
        if (lqEnabled && composeSubmitButtonEl?.getAttribute('aria-disabled') === 'true') {
            return;
        }

        if (!conversationReady() || !state.conversation.contact.can_send) {
            showToast('请先打开可发送的会话，加载失败时可重试。', 'warning');
            return;
        }

        if (state.isSendingMessage || isCurrentConversationAiPending()) {
            showToast('AI 助教正在回复上一条消息，请稍候', 'warning');
            return;
        }

        if (isSendCooldownActive()) {
            const remaining = Math.ceil(getSendCooldownRemainingMs() / 1000);
            showToast(`发送太频繁，请 ${remaining} 秒后再发`, 'warning');
            return;
        }

        if (!state.currentContact) {
            showToast('请先选择联系人', 'warning');
            return;
        }

        const content = composeInputEl.value.trim();
        if (!content && !state.pendingAttachments.length) {
            showToast('请输入私信内容或添加附件', 'warning');
            return;
        }

        const draft = saveActiveDraft();
        const sent = {
            key: conversationViewKey(), epoch: state.viewEpoch,
            identity: state.currentContact, scope: state.currentScope,
            name: state.conversation.contact.display_name || '联系人',
            rawText: composeInputEl.value, textRevision: draft.textRevision,
            attachments: [...state.pendingAttachments],
            attachmentIds: new Set(state.pendingAttachments.map((attachment) => attachment.id)),
        };

        state.isSendingMessage = true;
        updateSendButtonState();

        try {
            let requestBody;
            if (sent.attachments.length) {
                requestBody = new FormData();
                requestBody.append('contact_identity', sent.identity);
                if (sent.scope != null) {
                    requestBody.append('class_offering_id', String(sent.scope));
                }
                requestBody.append('content', content);
                sent.attachments.forEach((attachment) => {
                    requestBody.append('attachments', attachment.file, attachment.file.name || 'attachment');
                });
            } else {
                requestBody = {
                    contact_identity: sent.identity,
                    class_offering_id: sent.scope,
                    content,
                };
            }

            const response = await apiFetch('/api/message-center/private/messages', {
                method: 'POST',
                body: requestBody,
                silent: true,
            });

            if (!state.alive) return;
            if (!response?.sent_message?.id || response.contact?.identity !== sent.identity || !response.conversation_key) {
                throw new Error('消息是否发送成功尚未确认，请刷新会话查看');
            }
            settleSentDraft(sent);
            const sameView = conversationReady() && sent.key === conversationViewKey();
            if (sameView && emojiPicker?.isOpen()) {
                emojiPicker.close();
            }

            activateSendCooldown(12);
            if (sent.epoch === state.viewEpoch) {
                state.contacts = response.contacts || state.contacts;
                sortContactsInPlace();
                applySummary(response.summary || state.summary);
            }
            if (!sameView) {
                // A concurrent refresh may have queried before this POST was
                // committed. Replace its request only if this view is still A.
                if (state.currentTab === PRIVATE_TAB && sent.key === conversationViewKey()) {
                    void loadConversation(sent.identity, sent.scope, { showLoading: false });
                }
                showToast(`发给${sent.name}的私信已发送`, 'success');
                return;
            }

            if (response.contact) {
                if (state.conversation) {
                    state.conversation = {
                        ...state.conversation,
                        contact: {
                            ...state.conversation.contact,
                            ...response.contact,
                        },
                    };
                }
                syncContact(response.contact);
            }

            if (!state.conversation) {
                state.conversation = {
                    contact: response.contact || getActiveContact(),
                    conversation_key: response.conversation_key || state.aiReplyJob?.conversation_key || '',
                    class_offering_id: state.currentScope,
                    messages: [],
                };
            }

            if (response.sent_message) {
                appendMessageToConversation(response.sent_message, { shouldRender: false });
            }

            syncAiReplyJob(response.ai_reply_job || null);
            renderContacts();
            renderConversation();
            scrollConversationToBottom();
            showToast(response.ai_reply_job ? '私信已发送，AI 助教正在回复' : '私信已发送', 'success');
        } catch (error) {
            if (!state.alive) return;
            const retryAfterSeconds = Number(
                error.details?.retry_after_seconds
                || error.data?.retry_after_seconds
                || error.data?.detail?.retry_after_seconds
                || 0
            );
            if (error.code === 'rate_limited' && retryAfterSeconds > 0) {
                activateSendCooldown(retryAfterSeconds);
                showToast(`发送太频繁，请 ${retryAfterSeconds} 秒后再发`, 'warning');
            } else {
                showToast(error.status ? (error.message || '发送失败，草稿已保留')
                    : '发送状态尚未确认，草稿已保留，请查看会话后再决定是否重发。', 'error');
            }
        } finally {
            state.isSendingMessage = false;
            if (state.alive) updateSendButtonState();
        }
    }

    function handleSearchInput() {
        state.keyword = searchEl.value.trim();
        state.page = 1;
        publishWorkspaceSnapshot();
        window.clearTimeout(state.searchTimer);
        state.searchTimer = window.setTimeout(async () => {
            if (state.currentTab === PRIVATE_TAB) {
                renderConversation();
                return;
            }
            await loadItems();
        }, 220);
    }

    function handleContactSearchInput() {
        state.contactKeyword = contactSearchEl.value.trim();
        state.contactPage = 1;
        renderContacts();
    }

    async function bootstrap({ focusComposer = true } = {}) {
        const request = ++state.bootstrapRequest;
        state.conversationRequest++; state.itemsRequest++;
        const epoch = state.viewEpoch;
        const initializing = !state.metadataReady;
        // The first metadata reply must initialize categories/contacts even if
        // a search was typed meanwhile. It then loads the latest UI selection.
        // Later refreshes may not take over a view chosen after they started.
        const owns = () => state.alive && request === state.bootstrapRequest && (initializing || epoch === state.viewEpoch);
        state.bootstrapStatus = 'loading'; state.bootstrapError = '';
        if (state.currentTab === PRIVATE_TAB) {
            privatePanelEl.hidden = false;
            if (feedShellEl) feedShellEl.hidden = true;
            feedEl.hidden = true;
            setLoading(conversationBodyEl, '正在加载联系人与私信...');
        } else {
            if (feedShellEl) feedShellEl.hidden = false;
            setLoading(feedEl, '正在加载消息列表...');
        }
        publishWorkspaceSnapshot();
        updateSendButtonState();
        try {
            const params = appendModeParams(new URLSearchParams(), { includePrivateData: !isNotificationsMode });
            const query = params.toString();
            const response = await apiFetch(`/api/message-center/bootstrap${query ? `?${query}` : ''}`, { silent: true });
            if (!owns()) return false;
            if (!response?.summary || !Array.isArray(response.summary.tabs)) throw new Error('未能加载完整的消息数据，请稍后重试。');
            state.metadataReady = true;
            state.bootstrapStatus = 'ready';
            state.contacts = response.private_contacts || [];
            sortContactsInPlace();
            state.blocks = response.private_blocks || [];
            applySummary(response.summary || state.summary);
            renderBlocks();

            if (state.currentTab === PRIVATE_TAB) {
                privatePanelEl.hidden = false;
                feedEl.hidden = true;
                if (isPrivateMode && state.currentContact) {
                    const currentEntry = state.contacts.find((c) => (
                        c.identity === state.currentContact
                        && normalizeScope(c.class_offering_id) === state.currentScope
                    ));
                    if (currentEntry?.is_blocked) {
                        state.currentContact = '';
                        state.currentScope = null;
                        state.loadedConversationKey = '';
                    }
                }
                renderContacts();

                if (state.currentContact) {
                    if (app.dataset.initialContact && privatePanelEl) {
                        privatePanelEl.dataset.mobilePane = 'chat';
                    }
                    return await loadConversation(state.currentContact, state.currentScope, { focusComposer });
                }

                const nextContact = getFirstVisibleContact();
                if (nextContact) {
                    return await loadConversation(nextContact.identity, nextContact.class_offering_id);
                } else {
                    state.conversation = null;
                    state.conversationStatus = 'idle';
                    state.aiReplyJob = null;
                    renderConversation();
                }
                return true;
            }

            return await loadItems();
        } catch (error) {
            if (!owns()) return false;
            state.bootstrapStatus = 'error'; state.bootstrapError = error.message || '请稍后重试。';
            if (state.currentTab === PRIVATE_TAB) renderConversation();
            else renderLoadFailure(feedEl, '消息中心加载失败', state.bootstrapError, () => { void bootstrap(); });
            publishWorkspaceSnapshot();
            return false;
        }
    }

    tabsEl.addEventListener('click', async (event) => {
        const toggle = event.target.closest('[data-tabs-toggle]');
        if (toggle) {
            state.tabsExpanded = !state.tabsExpanded;
            renderTabs();
            return;
        }
        const button = event.target.closest('[data-tab]');
        if (!button) {
            return;
        }
        await setTab(button.dataset.tab || 'all');
    });

    filterEl.addEventListener('change', async () => {
        state.filterKey = filterEl.value || 'all';
        state.page = 1;
        state.contactPage = 1;
        syncUnreadToggleVisual();
        if (state.currentTab === PRIVATE_TAB) {
            renderContacts();
            renderConversation();
            return;
        }
        await loadItems();
    });

    unreadToggleEl?.addEventListener('click', () => {
        const nextFilter = state.filterKey === 'unread' ? 'all' : 'unread';
        if (Array.from(filterEl.options).some((opt) => opt.value === nextFilter)) {
            filterEl.value = nextFilter;
        }
        state.filterKey = nextFilter;
        state.contactPage = 1;
        syncUnreadToggleVisual();
        renderContacts();
        renderConversation();
    });

    blocksToggleEl?.addEventListener('click', async () => {
        iconTooltips?.hide();
        if (isPrivateMode) {
            if (activeBlocksModal) {
                activeBlocksModal.refresh();
                return;
            }
            const modal = await openPrivateBlocksModal({
                getBlocks: () => state.blocks,
                onUnblock: (identity) => toggleBlock(identity, null, true),
                trigger: blocksToggleEl,
            });
            activeBlocksModal = modal;
            void modal.closed.then(() => {
                if (activeBlocksModal === modal) activeBlocksModal = null;
            });
            return;
        }
        if (!blocksDetailsEl) return;
        const willOpen = blocksDetailsEl.hidden || !blocksDetailsEl.open;
        blocksDetailsEl.dataset.userOpened = willOpen ? '1' : '';
        blocksDetailsEl.hidden = !willOpen && state.blocks.length === 0;
        blocksDetailsEl.open = willOpen;
        blocksToggleEl.setAttribute('aria-expanded', String(willOpen));
    });

    jumpBottomEl?.addEventListener('click', () => {
        conversationBodyEl?.scrollTo({ top: conversationBodyEl.scrollHeight, behavior: 'smooth' });
        jumpBottomEl.hidden = true;
    });
    conversationBodyEl?.addEventListener('scroll', syncJumpBottomButton, { passive: true });

    mobileBackEl?.addEventListener('click', () => {
        if (privatePanelEl) privatePanelEl.dataset.mobilePane = 'list';
    });

    searchEl.addEventListener('input', handleSearchInput);
    contactSearchEl.addEventListener('input', handleContactSearchInput);

    markReadEl.addEventListener('click', markCurrentRead);
    document.getElementById('message-center-settings')?.addEventListener('click', () => {
        iconTooltips?.hide();
        const opts = isPrivateMode ? { focusEventKey: 'private_message' } : {};
        void import('./message_center_preferences.js').then(module => module.openNotificationSettings(opts));
    });
    window.addEventListener(WORKSPACE_COMMAND_EVENT, handleWorkspaceCommand);
    window.addEventListener('message-center:preview-read', syncPreviewRead);

    feedEl.addEventListener('click', async (event) => {
        const markButton = event.target.closest('[data-mark-notification]');
        if (markButton) {
            await markRead({ notification_ids: [Number(markButton.dataset.markNotification)] });
            return;
        }

        const link = event.target.closest('[data-open-notification]');
        if (!link) {
            return;
        }

        if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        const href = link.getAttribute('href') || '/message-center';
        if (state.actionLease) {
            if (state.actionLease.href !== href) state.navigationIntent++;
            return;
        }
        await markRead({ notification_ids: [Number(link.dataset.openNotification)] }, { href });
    });

    contactSelectEl.addEventListener('change', async () => {
        const selectedOption = contactSelectEl.selectedOptions[0];
        if (!selectedOption?.dataset.contact) {
            return;
        }
        await loadConversation(selectedOption.dataset.contact, selectedOption.dataset.scope);
    });
    recentContactsEl?.addEventListener('click', event => {
        const button = event.target.closest('[data-select-contact]');
        if (!button) return;
        const selectedKey = button.dataset.selectContact;
        if (privatePanelEl) privatePanelEl.dataset.mobilePane = 'chat';
        const hadSearch = Boolean(state.contactKeyword.trim());
        contactSelectEl.value = selectedKey;
        contactSelectEl.dispatchEvent(new Event('change', { bubbles: true }));
        if (isPrivateMode && hadSearch) {
            state.contactKeyword = '';
            if (contactSearchEl) contactSearchEl.value = '';
            renderContacts();
        }
    });

    blockListEl.addEventListener('click', async (event) => {
        const unblockButton = event.target.closest('[data-unblock]');
        if (!unblockButton) {
            return;
        }
        await toggleBlock(unblockButton.dataset.unblock, null, true);
    });

    conversationHeaderEl.addEventListener('click', async (event) => {
        const reportButton = event.target.closest('[data-report-contact]');
        if (reportButton) {
            iconTooltips?.hide();
            await openPrivateMessageReportModal({
                contactIdentity: reportButton.dataset.reportContact,
                classOfferingId: normalizeScope(reportButton.dataset.reportScope),
                trigger: reportButton,
            });
            return;
        }
        const toggleButton = event.target.closest('[data-toggle-block]');
        if (!toggleButton) {
            return;
        }
        iconTooltips?.hide();
        await toggleBlock(
            toggleButton.dataset.toggleBlock,
            toggleButton.dataset.toggleScope,
            toggleButton.dataset.isBlocked === '1',
        );
    });

    conversationBodyEl.addEventListener('click', async (event) => {
        const attTrigger = event.target.closest('[data-att-preview-key], [data-private-image-preview-key]');
        if (attTrigger) {
            event.preventDefault();
            const key = attTrigger.dataset.attPreviewKey || attTrigger.dataset.privateImagePreviewKey;
            const targetItem = state.attachmentPreviewItems.get(key);
            const siblings = Array.from(attTrigger.parentElement?.querySelectorAll('[data-att-preview-key], [data-private-image-preview-key]') || [])
                .map((node) => state.attachmentPreviewItems.get(node.dataset.attPreviewKey || node.dataset.privateImagePreviewKey))
                .filter(Boolean);
            openAttachmentPreview(targetItem, siblings, attTrigger);
            return;
        }
    });

    imageTriggerEl?.addEventListener('click', () => imageInputEl?.click());
    fileTriggerEl?.addEventListener('click', () => fileInputEl?.click());
    imageInputEl?.addEventListener('change', (event) => {
        queuePrivateAttachments(event.currentTarget?.files || [], { imagesOnly: true });
        if (event.currentTarget) {
            event.currentTarget.value = '';
        }
    });
    fileInputEl?.addEventListener('change', (event) => {
        queuePrivateAttachments(event.currentTarget?.files || []);
        if (event.currentTarget) {
            event.currentTarget.value = '';
        }
    });
    const handlePrivatePaste = (event) => {
        if (state.currentTab !== PRIVATE_TAB || !event.clipboardData) return;
        const target = event.target;
        if (target instanceof HTMLInputElement && target !== composeInputEl) return;
        const files = extractClipboardFiles(event.clipboardData);
        if (!files.length) return;
        const plainText = event.clipboardData.getData('text/plain') || '';
        if (!plainText) {
            event.preventDefault();
        }
        queuePrivateAttachments(files);
    };
    composeInputEl.addEventListener('paste', handlePrivatePaste);
    privatePanelEl?.addEventListener('paste', (event) => {
        if (event.target === composeInputEl) return;
        handlePrivatePaste(event);
    });
    composeInputEl.addEventListener('keydown', (event) => {
        if ((event.ctrlKey || event.metaKey) && event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) {
            event.preventDefault();
            composeFormEl.requestSubmit();
        }
    });
    let stageDragDepth = 0;
    const setStageDropVisible = (visible) => {
        if (!dropOverlayEl) return;
        dropOverlayEl.hidden = !visible;
    };
    if (conversationStageEl && dropOverlayEl) {
        conversationStageEl.addEventListener('dragenter', (event) => {
            if (!Array.from(event.dataTransfer?.types || []).includes('Files')) return;
            if (composeInputEl.disabled) return;
            event.preventDefault();
            stageDragDepth += 1;
            setStageDropVisible(true);
        });
        conversationStageEl.addEventListener('dragover', (event) => {
            if (!Array.from(event.dataTransfer?.types || []).includes('Files')) return;
            if (composeInputEl.disabled) return;
            event.preventDefault();
            setStageDropVisible(true);
        });
        conversationStageEl.addEventListener('dragleave', () => {
            stageDragDepth = Math.max(0, stageDragDepth - 1);
            if (stageDragDepth === 0) setStageDropVisible(false);
        });
        conversationStageEl.addEventListener('drop', (event) => {
            stageDragDepth = 0;
            setStageDropVisible(false);
            if (composeInputEl.disabled) return;
            const files = Array.from(event.dataTransfer?.files || []);
            if (!files.length) return;
            event.preventDefault();
            queuePrivateAttachments(files);
        });
    }
    composeFormEl.addEventListener('dragover', (event) => {
        if (Array.from(event.dataTransfer?.types || []).includes('Files')) {
            event.preventDefault();
            composeFormEl.classList.add('is-dragover');
        }
    });
    composeFormEl.addEventListener('dragleave', (event) => {
        if (!composeFormEl.contains(event.relatedTarget)) {
            composeFormEl.classList.remove('is-dragover');
        }
    });
    composeFormEl.addEventListener('drop', (event) => {
        stageDragDepth = 0;
        setStageDropVisible(false);
        const files = Array.from(event.dataTransfer?.files || []);
        if (!files.length) {
            return;
        }
        event.preventDefault();
        event.stopPropagation();
        composeFormEl.classList.remove('is-dragover');
        queuePrivateAttachments(files);
    });
    composeFormEl.addEventListener('submit', sendMessage);
    composeInputEl.addEventListener('input', saveActiveDraft);
    window.addEventListener('pagehide', (event) => {
        if (event.persisted) return;
        state.alive = false;
        formPresentation?.dispose();
        filterPresentation?.destroy();
        iconTooltips?.destroy();
        composerSplitter?.destroy();
        activeBlocksModal?.close();
        activeBlocksModal = null;
        state.actionLease = null;
        state.navigationIntent++;
        window.clearTimeout(state.searchTimer);
        window.clearTimeout(state.sendRateLimitTimer);
        clearAiReplyPolling();
        saveActiveDraft();
        for (const draft of state.drafts.values()) draft.attachments.forEach(revokeAttachmentPreview);
        state.drafts.clear(); state.pendingAttachments = [];
        window.removeEventListener(WORKSPACE_COMMAND_EVENT, handleWorkspaceCommand);
        window.removeEventListener('message-center:preview-read', syncPreviewRead);
    });

    initEmojiPicker();
    initEditorToolbar();
    updateSendButtonState();
    publishWorkspaceSnapshot();
    bootstrap();
}
