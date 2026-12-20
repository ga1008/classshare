// AI window shell: glass window geometry, the page-aware chat, and — for
// teachers — the Agent workbench panel. Agent logic lives in agent_workbench.js.
import { createTooltip } from './lq/tooltips.js';
import { getLayerSystem } from './lq/layer.js';
import { createWorkspaceState } from './ai_workspace_state.js';
import { createAssistantWindow } from './ai_workspace_window.js';
import { capturePageImage } from './ai_workspace_capture.js';
import { createConversationHistory } from './ai_workspace_history.js';
import { collectPageContext, collectPageText, contextLabel, formatContextForPrompt } from './ai_workspace_context.js';
import { bindSendShortcutMenu, sendShortcutMeta } from './ai_workspace_input.js';
import { createAgentWorkbench } from './agent_workbench.js';

const CONFIG = window.AI_WORKSPACE_WIDGET_CONFIG || {};
const workspaceState = createWorkspaceState(CONFIG.userKey, CONFIG.assessmentAi?.scope_key || '');
const $ = (selector, root = document) => root.querySelector(selector);
const $all = (selector, root = document) => Array.from(root.querySelectorAll(selector));

let windowManager = null;
let chatComponent = null;
let chatShortcutMenu = null;
let conversationHistory = null;
let workbench = null;
let draftsReady = false;
let lastSavedFilesSignature = '';
let mode = 'chat';

function notify(message, type = 'info') {
    const notifier = window.showMessage || window.showToast || window.UI?.showToast || window.UI?.showMessage;
    if (typeof notifier === 'function') notifier(message, type);
    else if (type === 'error') console.error(message);
}

async function apiJson(url, options = {}) {
    const { headers = {}, ...rest } = options;
    const isFormData = typeof FormData !== 'undefined' && rest.body instanceof FormData;
    const response = await fetch(url, {
        credentials: 'same-origin',
        ...rest,
        headers: { Accept: 'application/json', ...(rest.body && !isFormData ? { 'Content-Type': 'application/json' } : {}), ...headers },
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
        if (window.handleAuthFailureResponse) await window.handleAuthFailureResponse(response, data);
        const detail = data.detail && typeof data.detail === 'object' ? data.detail.message : data.detail;
        throw new Error(detail || data.message || `请求失败：${response.status}`);
    }
    return data;
}

function refreshSubtitle() {
    const subtitle = $('#ai-workspace-subtitle');
    if (subtitle) subtitle.textContent = contextLabel();
}

function closeTransientPopovers() {
    void chatShortcutMenu?.close('programmatic');
    workbench?.closePopovers?.();
}

function applySendShortcut(nextMode, { persist = true, silent = false } = {}) {
    const previous = workspaceState.getSendShortcut();
    const resolved = persist ? workspaceState.setSendShortcut(nextMode) : (nextMode === 'shift_enter' ? 'shift_enter' : 'enter');
    chatComponent?.setSendShortcut?.(resolved);
    chatShortcutMenu?.sync(resolved);
    workbench?.setSendShortcut?.(resolved);
    if (!silent && resolved !== previous) {
        notify(sendShortcutMeta(resolved).toast, 'success');
    }
    return resolved;
}

function captureForAgent() {
    return capturePageImage({
        hideAssistant: () => {
            closeTransientPopovers();
            windowManager.suspend();
            return new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        },
        restoreAssistant: () => windowManager.resume(),
        notify,
    });
}

function setMode(next, { persist = true } = {}) {
    const previousMode = mode;
    mode = next === 'agent' && workbench ? 'agent' : 'chat';
    closeTransientPopovers();
    $('.ai-workspace-container')?.classList.toggle('is-agent-mode', mode === 'agent');
    document.body.dataset.aiAgentMode = mode;
    $all('[data-ai-workspace-panel]').forEach((panel) => {
        panel.setAttribute('data-lq-panel-presence', '');
        const active = panel.dataset.aiWorkspacePanel === mode;
        panel.hidden = !active;
        panel.classList.toggle('is-active', active);
    });
    $all('[data-ai-mode-select]').forEach((button) => {
        const active = button.dataset.aiModeSelect === mode;
        button.classList.toggle('is-active', active);
        button.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
    conversationHistory?.close();
    refreshSubtitle();
    if (persist) {
        try { workspaceState.patch({ agentMode: mode === 'agent' }); } catch { /* storage may be blocked */ }
    }
    if (mode === 'agent') void workbench.activate().catch((error) => notify(error.message || 'Agent 加载失败', 'error'));
    else {
        workbench?.deactivate();
        if (previousMode === 'agent' && windowManager?.isOpen) void chatComponent?.refreshSearchQuota?.();
    }
}

function filesSignature(files) {
    return JSON.stringify((files || []).map((file) => [file.name, file.size, file.type, file.lastModified]));
}

function persistDraft() {
    if (!draftsReady) return;
    const draft = $('#ai-chat-textarea')?.value || '';
    const files = chatComponent?.pendingFiles || [];
    const hasContent = draft.trim() || files.length;
    workspaceState.patch({
        draft,
        deepThinking: Boolean(chatComponent?.isDeepThinking),
        webSearch: Boolean(chatComponent?.webSearchEnabled),
        questionOffering: hasContent ? chatComponent?.courseQuestionOffering() || null : null,
    });
    const nextSignature = filesSignature(files);
    if (nextSignature !== lastSavedFilesSignature) {
        lastSavedFilesSignature = nextSignature;
        void workspaceState.saveFiles(files);
    }
}

function initChatComponent() {
    if (typeof window.AIChatComponent !== 'function') return false;
    try {
        chatComponent = new window.AIChatComponent({
            classOfferingId: CONFIG.classOfferingId,
            contextOnly: true, workspace: true, managedWindow: true,
            sessionUUID: workspaceState.value.sessionUUID,
            pendingRequest: workspaceState.value.pendingRequest,
            sendShortcut: workspaceState.getSendShortcut(),
            onSessionChange: (sessionUUID) => workspaceState.patch({ sessionUUID }),
            onRequestChange: (pendingRequest) => workspaceState.patch({ pendingRequest }),
            onDraftChange: persistDraft,
            getContextPromptExtra: () => formatContextForPrompt(collectPageContext()),
            getPageText: () => collectPageText(),
        });
        chatComponent.init();
        window.aiChat = chatComponent;
        return true;
    } catch (error) {
        console.error('Failed to init AI workspace chat', error);
        return false;
    }
}

function bindChatCapture(textarea) {
    const captureButton = $('#ai-chat-btn-capture');
    captureButton?.addEventListener('click', () => {
        if (!chatComponent || captureButton.disabled) return;
        captureButton.disabled = true;
        // Keep this direct call in the click activation: browser consent cannot be deferred.
        capturePageImage({
            hideAssistant: () => {
                closeTransientPopovers();
                windowManager.suspend();
                return new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            },
            restoreAssistant: () => { windowManager.resume(); textarea.focus({ preventScroll: true }); }, notify,
        }).then((file) => {
            if (!file) return;
            chatComponent.onFileSelected({ target: { files: [file] } });
            textarea.focus({ preventScroll: true });
        }).catch((error) => notify(error.message || '截图失败，请重试或上传截图。', 'error'))
            .finally(() => { captureButton.disabled = false; });
    });
}

async function initWindow() {
    const modal = $('#ai-chat-modal');
    const fab = $('#ai-chat-fab');
    const container = $('.ai-chat-container', modal);
    const textarea = $('#ai-chat-textarea');
    textarea.value = workspaceState.value.draft || '';
    const questionToggle = $('#ai-course-question');
    if (questionToggle) questionToggle.checked = workspaceState.value.questionOffering === questionToggle.value;
    if (chatComponent) {
        chatComponent.pendingFiles = await workspaceState.loadFiles();
        lastSavedFilesSignature = filesSignature(chatComponent.pendingFiles);
        chatComponent.setDeepThinking(Boolean(workspaceState.value.deepThinking), { silent: true });
        chatComponent.setWebSearchEnabled(Boolean(workspaceState.value.webSearch), { silent: true });
        chatComponent.setSendShortcut(workspaceState.getSendShortcut());
        chatComponent.renderPreviews();
        chatComponent.syncTextareaHeight();
        chatComponent.updateSendButtonState();
    }
    chatShortcutMenu = bindSendShortcutMenu({
        trigger: $('#ai-chat-btn-shortcut'),
        getMode: () => workspaceState.getSendShortcut(),
        onSelect: (nextMode) => applySendShortcut(nextMode),
        menuId: 'ai-chat-shortcut-menu',
    });
    workspaceState.onSendShortcutChange((nextMode) => applySendShortcut(nextMode, { persist: false, silent: true }));
    draftsReady = true;
    windowManager = createAssistantWindow({
        modal, container, fab, state: workspaceState,
        onOpen: ({ focus }) => {
            refreshSubtitle();
            if (chatComponent) {
                chatComponent.syncTextareaHeight();
                if (!chatComponent.currentSessionUUID) void chatComponent.loadOrCreateSession();
                else if (!chatComponent.isLoading || chatComponent.historyPollTimer || chatComponent.historyPaused) void chatComponent.loadSession(chatComponent.currentSessionUUID);
            }
            workbench?.windowOpened();
            if (focus && mode === 'chat') textarea.focus({ preventScroll: true });
        },
        onClose: () => {
            closeTransientPopovers();
            persistDraft();
            chatComponent?.pauseHistory();
            workbench?.windowClosed();
        },
    });
    if (chatComponent) chatComponent.windowManager = windowManager;
    conversationHistory = createConversationHistory(container, chatComponent, notify);
    $('#ai-chat-history-toggle')?.addEventListener('click', () => {
        closeTransientPopovers();
        void conversationHistory?.toggle();
    });
    questionToggle?.addEventListener('change', persistDraft);
    window.addEventListener('pagehide', persistDraft);
    bindChatCapture(textarea);
    windowManager.restore();
    document.addEventListener('visibilitychange', () => {
        if (document.hidden) chatComponent?.pauseHistory();
        else if (windowManager.isOpen && chatComponent?.historyPaused) void chatComponent.loadSession(chatComponent.currentSessionUUID);
    });
}

function readDeepLink() {
    try {
        const params = new URLSearchParams(window.location.search);
        const taskId = Number(params.get('agent_task') || params.get('agentTask') || 0);
        const subscriptions = ['1', 'true', 'open'].includes(params.get('agent_subscriptions') || params.get('agentSubscriptions') || '');
        const openAiRaw = String(params.get('open_ai') || '').trim().toLowerCase();
        const openAi = ['1', 'true', 'open', 'chat', 'course_question'].includes(openAiRaw);
        const courseQuestion = openAiRaw === 'course_question';
        return { taskId: Number.isInteger(taskId) && taskId > 0 ? taskId : 0, subscriptions, openAi, courseQuestion };
    } catch {
        return { taskId: 0, subscriptions: false, openAi: false, courseQuestion: false };
    }
}

function clearDeepLink() {
    try {
        const url = new URL(window.location.href);
        ['agent_task', 'agentTask', 'agent_subscriptions', 'agentSubscriptions', 'open_ai'].forEach((key) => url.searchParams.delete(key));
        window.history.replaceState(window.history.state, '', `${url.pathname}${url.search}${url.hash}`);
    } catch {
        // Cosmetic only.
    }
}

function openChatForCourseQuestion({ checkCourseQuestion = false } = {}) {
    if (!windowManager) return false;
    setMode('chat', { persist: false });
    const questionToggle = $('#ai-course-question');
    if (checkCourseQuestion && questionToggle && !questionToggle.disabled) {
        questionToggle.checked = true;
        persistDraft();
    }
    windowManager.open();
    const textarea = $('#ai-chat-textarea');
    window.requestAnimationFrame(() => textarea?.focus({ preventScroll: true }));
    return true;
}

async function handleDeepLinks() {
    const { taskId, subscriptions, openAi, courseQuestion } = readDeepLink();
    if (openAi) {
        openChatForCourseQuestion({ checkCourseQuestion: courseQuestion });
        clearDeepLink();
        return;
    }
    if ((!taskId && !subscriptions) || !workbench) return;
    try {
        windowManager.open();
        setMode('agent', { persist: false });
        if (taskId) await workbench.openTask(taskId);
        if (subscriptions) await workbench.openSubscriptions();
    } catch (error) {
        notify(error.message || '无法打开对应的 Agent 任务', 'error');
    } finally {
        clearDeepLink();
    }
}

function bindModes() {
    $all('[data-ai-mode-select]').forEach((button) => {
        button.addEventListener('click', () => setMode(button.dataset.aiModeSelect));
    });
    window.addEventListener('lanshare:open-ai-course-question', (event) => {
        openChatForCourseQuestion({ checkCourseQuestion: event.detail?.courseQuestion !== false });
    });
    window.addEventListener('lanshare:agent-handoff', (event) => {
        if (!workbench) return;
        const recording = event.detail?.recording;
        if (recording && (CONFIG.userRole !== 'teacher' || !/^[a-f0-9]{32}$/.test(recording.id) ||
            !Number.isSafeInteger(recording.rev) || recording.rev < 1)) return;
        windowManager.open();
        setMode('agent', { persist: !recording });
        const text = recording
            ? `请复盘这份已授权的课堂实录，引用片段和时间，给出教学建议。若授权失效，请停止读取。\n实录编号 ${recording.id} · 版本 ${recording.rev}`
            : event.detail?.instruction || '';
        void workbench.prefill(text, { preserveDraft: Boolean(recording) }).then(filled => {
            if (filled) notify('可补充说明后加入队列。', 'success');
            else notify('已保留当前草稿。处理后请从实录重新发起复盘。', 'warning');
        }).catch(error => notify(error.message || 'Agent 加载失败，请稍后重试。', 'error'));
    });
}

function syncAssessmentAvailability() {
    if (!CONFIG.assessmentAi?.allowed) return;
    const editable = window.LANSHARE_EXAM_AI_EDITABLE !== false;
    const launcher = $('#ai-chat-fab');
    if (launcher) { launcher.hidden = !editable; launcher.disabled = !editable; }
    if (!editable) windowManager?.close({ persist: false });
}

let initialized = false;

// A single delegated tooltip also covers buttons inserted by streaming and drawers.
function bindWorkspaceHints(root) {
    const layers = getLayerSystem();
    let trigger, timer, handle;
    function hide() {
        clearTimeout(timer);
        const previous = handle;
        trigger = handle = null;
        if (previous) void layers.close(previous);
    }
    function enter(event) {
        const button = event.target.closest('button,summary,.awb-toggle');
        if (!button || button === trigger || event.pointerType === 'touch' || button.hasAttribute('data-explain') || button.getAttribute('aria-expanded') === 'true') return;
        if (event.type === 'focusin' && !event.target.matches(':focus-visible')) return;
        hide();
        const text = button.title || button.dataset.tip || button.getAttribute('aria-label')
            || (button.matches('summary') ? '展开或收起' : button.textContent.trim().slice(0, 48));
        if (!text) return;
        if (button.title) {
            button.dataset.tip = text;
            button.removeAttribute('title');
        }
        trigger = button;
        timer = setTimeout(() => {
            if (trigger !== button || !button.isConnected || !button.getClientRects().length) return hide();
            const tip = createTooltip({ text }, document);
            // LQ owns portal placement and removal, including streamed button replacement.
            const cleanup = () => {
                if (handle?.root === tip) trigger = handle = null;
            };
            handle = layers.open(tip, { type: 'popover', modality: 'non-modal', trigger: button, owner: button,
                anchor: button, placement: 'top', initialFocus: false, returnFocus: false,
                onClose: cleanup, onDestroy: cleanup });
        }, event.type === 'focusin' ? 0 : 500);
    }
    window.addEventListener('ai-workspace:closed', hide);
    for (const type of ['pointerover', 'focusin']) root.addEventListener(type, enter);
    for (const type of ['pointerout', 'focusout']) root.addEventListener(type, (event) => {
        if (trigger && !trigger.contains(event.relatedTarget)) hide();
    });
    for (const type of ['pointerdown', 'click', 'scroll', 'pointercancel']) root.addEventListener(type, hide, true);
    root.addEventListener('keydown', event => {
        if (event.isComposing || event.keyCode === 229) return;
        // The first Escape dismisses only the foreground hint, never its window.
        if (event.key === 'Escape' && handle && layers.top() === handle) {
            event.preventDefault();
            event.stopPropagation();
        }
        hide();
    }, true);
    window.addEventListener('blur', hide);
    window.addEventListener('resize', hide);
}

async function initAIWorkspaceWidget() {
    if (initialized || !$('#ai-chat-modal') || window.top !== window.self) return;
    initialized = true;
    window.buildAIWorkspacePageContext = collectPageContext;
    window.formatAIWorkspaceContextForPrompt = formatContextForPrompt;
    window.collectAIWorkspacePageText = collectPageText;
    if (!initChatComponent()) {
        notify('AI 助手加载失败，请刷新页面重试。', 'error');
        return;
    }
    const agentRoot = $('[data-ai-workspace-panel="agent"]');
    if (CONFIG.taskCenterEnabled && agentRoot) {
        workbench = createAgentWorkbench({
            root: agentRoot, config: CONFIG, notify, apiJson, capture: captureForAgent, fab: $('#ai-chat-fab'),
            getSendShortcut: () => workspaceState.getSendShortcut(),
            onSelectSendShortcut: (nextMode) => applySendShortcut(nextMode),
        });
    }
    await initWindow();
    bindWorkspaceHints($('#ai-chat-modal'));
    bindWorkspaceHints($('#ai-chat-fab'));
    if (CONFIG.assessmentAi?.allowed) {
        // Whole-page capture could include questions outside this permission.
        const capture = $('#ai-chat-btn-capture');
        if (capture) { capture.hidden = true; capture.disabled = true; }
        window.addEventListener('lanshare:assessment-ai-state', syncAssessmentAvailability);
    }
    const deferredLauncher = $('#ai-chat-fab[data-ai-deferred]');
    if (deferredLauncher) {
        deferredLauncher.disabled = false;
        deferredLauncher.removeAttribute('aria-busy');
        deferredLauncher.removeAttribute('data-ai-deferred');
    }
    syncAssessmentAvailability();
    bindModes();
    let preferAgent = false;
    try { preferAgent = workspaceState.value.agentMode === true; } catch { /* storage may be blocked */ }
    setMode(preferAgent ? 'agent' : 'chat', { persist: false });
    await handleDeepLinks();
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initAIWorkspaceWidget, { once: true });
else initAIWorkspaceWidget();
