/**
 * AIChatComponent (V3)
 * 封装了课堂AI助手的所有功能, 包括：
 * ...
 * 7. 消息/代码块复制
 *
 * 依赖:
 * - marked + MarkdownRuntime (来自 partials/markdown_assets.html)
 * - showMessage() (来自 classroom_main_v4.html 或 tools.js)
 */
const AI_CHAT_DEFAULT_WIDTH = 720;
const AI_CHAT_DEFAULT_HEIGHT = 680;
const AI_CHAT_MIN_WIDTH = 360;
const AI_CHAT_MIN_HEIGHT = 440;
const AI_CHAT_DESKTOP_MARGIN = 24;
const AI_CHAT_MOBILE_MARGIN = 12;
const AI_CHAT_MOBILE_BREAKPOINT = 768;

function notifyAIChat(message, type = 'info') {
    const notifier = window.showMessage || window.UI?.showMessage || window.UI?.showToast;
    if (typeof notifier === 'function') {
        notifier(message, type);
    } else {
        console[type === 'error' ? 'error' : 'log'](message);
    }
}

function renderAIChatMarkdown(content, fallback = '') {
    const normalizedContent = normalizeAIChatMarkdown(content);
    const runtime = window.MarkdownRuntime;
    if (runtime && typeof runtime.parse === 'function') {
        // breaks:true —— 聊天输出的单换行按换行渲染；解析失败时降级为按行文本（而非代码块）。
        return runtime.parse(normalizedContent, {
            emptyHtml: fallback,
            fallbackMode: 'lines',
            breaks: true,
        });
    }
    if (typeof window.safeMarkedParse === 'function') {
        return window.safeMarkedParse(normalizedContent, fallback);
    }
    const holder = document.createElement('div');
    holder.textContent = String(normalizedContent || fallback || '');
    return holder.innerHTML.replace(/\n/g, '<br>');
}

function normalizeAIChatMarkdown(content) {
    // Markdown whitespace and delimiters carry meaning, including inside code
    // and link destinations. Let the parser handle the original syntax; regex
    // "repairs" can silently change both rendered examples and copied code.
    return String(content ?? '').replace(/\r\n?/g, '\n');
}

window.normalizeAIChatMarkdown = normalizeAIChatMarkdown;
// The classroom loads this file via import(), other pages use a classic script.
window.renderAIChatMarkdown = renderAIChatMarkdown;

class AIChatComponent {
    constructor(options) {
        this.workspace = Boolean(options.workspace);
        this.managedWindow = Boolean(options.managedWindow);
        this.onSessionChange = options.onSessionChange;
        this.onDraftChange = options.onDraftChange;
        this.onRequestChange = options.onRequestChange;
        this.pendingRequest = options.pendingRequest || null;
        this.preferredSessionUUID = options.sessionUUID || null;
        this.sessionLoadPromise = null;
        this.historyPollTimer = null;
        this.classOfferingId = options.classOfferingId;
        this.contextOnly = Boolean(options.contextOnly || !options.classOfferingId);
        this.contextPromptExtra = String(options.contextPromptExtra || '').trim();
        // Visible page text collector (any window): see ai_workspace_context.collectPageText.
        this.getPageText = typeof options.getPageText === 'function' ? options.getPageText : null;
        this.getContextPromptExtra = typeof options.getContextPromptExtra === 'function'
            ? options.getContextPromptExtra
            : null;
        if (!this.classOfferingId && !this.contextOnly) {
            console.error("AIChatComponent: classOfferingId is required.");
        }

        // --- 状态管理 ---
        this.currentSessionUUID = null;
        this.pendingFiles = [];
        this.isLoading = false;

        // --- 新增: 深度思考状态 ---
        this.isDeepThinking = false;
        this.webSearchEnabled = false;
        this.sendShortcut = options.sendShortcut === 'shift_enter' ? 'shift_enter' : 'enter';
        this.isComposing = false;
        this.lastCompositionEndAt = null;
        this.lastInteractedInsideChat = false;
        this.webSearchBtn = document.getElementById('ai-web-search-btn');
        this.webSearchQuotaLabel = document.getElementById('ai-web-search-quota');
        this.searchQuotaPromise = null;
        this.searchQuotaRevision = 0;

        // 获取深度思考按钮
        this.deepThinkBtn = document.getElementById('ai-deep-think-btn');
        this.shortcutBtn = document.getElementById('ai-chat-btn-shortcut');

        // --- 新增: 思考过程状态 ---

        // --- 窗口交互状态 ---
        this.isResizing = false;
        this.resizeInfo = {};
        this.lastWindowRect = null;

        // --- DOM 元素 ---
        this.fab = document.getElementById('ai-chat-fab');
        this.modal = document.getElementById('ai-chat-modal');
        this.modalContainer = this.modal.querySelector('.ai-chat-container');
        this.chatPanel = this.modal.querySelector('[data-ai-workspace-panel="chat"]') || this.modalContainer;
        this.closeBtn = document.getElementById('ai-chat-btn-close');
        this.newSessionBtn = document.getElementById('ai-chat-btn-new');
        this.fullscreenBtn = document.getElementById('ai-chat-btn-fullscreen');
        this.messagesBox = document.getElementById('ai-chat-messages-box');
        // 粘性滚动：默认跟随到底部；用户主动往上滚时停止跟随，滚回底部附近恢复。
        this.autoFollowScroll = true;
        this.messagesBox?.addEventListener('scroll', () => {
            this.autoFollowScroll = this.isNearBottom();
        }, { passive: true });
        // Images in any bubble (user uploads or Markdown replies) open in the
        // shared liquid-glass lightbox; prev/next stays within that bubble.
        this.messagesBox?.addEventListener('click', (event) => {
            const img = event.target.closest('.bubble img');
            if (!img || !(img.currentSrc || img.src)) return;
            event.preventDefault();
            const bubble = img.closest('.bubble');
            const images = Array.from(bubble ? bubble.querySelectorAll('img') : [img]).filter((node) => node.currentSrc || node.src);
            const items = images.map((node) => ({ src: node.currentSrc || node.src, title: node.alt || '图片' }));
            const index = Math.max(0, images.indexOf(img));
            import('/static/js/ls_image_lightbox.js')
                .then((mod) => mod.openImageLightbox({ items, index, groupLabel: 'AI 对话图片' }))
                .catch((error) => console.warn('[ai-chat] lightbox unavailable', error));
        });
        this.textarea = document.getElementById('ai-chat-textarea');
        this.sendBtn = document.getElementById('ai-chat-btn-send');
        this.attachBtn = document.getElementById('ai-chat-btn-attach');
        this.fileInput = document.getElementById('ai-chat-file-input');
        this.previewsBox = document.getElementById('ai-chat-previews');
        this.previewsBox?.addEventListener('click', (event) => {
            if (event.target.closest('.remove-preview')) return;
            const img = event.target.closest('.preview-item img');
            if (!img || !(img.currentSrc || img.src)) return;
            event.preventDefault();
            const images = Array.from(this.previewsBox.querySelectorAll('.preview-item img')).filter((node) => node.currentSrc || node.src);
            const items = images.map((node) => ({ src: node.currentSrc || node.src, title: node.alt || '待发送图片' }));
            const index = Math.max(0, images.indexOf(img));
            import('/static/js/ls_image_lightbox.js')
                .then((mod) => mod.openImageLightbox({ items, index, groupLabel: '待发送图片预览' }))
                .catch((error) => console.warn('[ai-chat] lightbox unavailable', error));
        });

        // --- SVG 图标 ---
        this.iconMaximize = '';
        this.iconMinimize = '';

        // *** 新增: 复制图标 ***
        this.iconCopy = `
            <svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect>
                <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path>
            </svg>`;
        this.iconCheck = `
            <svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M20 6L9 17l-5-5"></path>
            </svg>`;

        // 绑定 resize 拖拽事件处理器
        this.doResizeHandler = this.doResize.bind(this);
        this.stopResizeHandler = this.stopResize.bind(this);
        this.handleViewportResize = this.handleViewportResize.bind(this);
    }

    /**
     * 初始化组件，绑定所有事件
     */
    init() {
        // (从构造函数中填充 SVG)
        this.iconMaximize = `
            <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3"/>
            </svg>`;
        this.iconMinimize = `
            <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M8 3v3a2 2 0 0 1-2 2H3m18 0h-3a2 2 0 0 1-2-2V3m0 18v-3a2 2 0 0 1 2-2h3M3 16h3a2 2 0 0 1 2 2v3"/>
            </svg>`;

        if (!this.managedWindow) this.bindWindowEvents();
        this.bindChatEvents();
        if (!this.managedWindow) {
            this.bindResizeEvents();
            this.resetWindowLayout();
        }
    }

    /**
     * 安全的消息渲染方法
     */
    safeRenderMessage(role, content, attachments = [], thinkingContent = '') {
        try {
            this.renderMessage(role, content, attachments, thinkingContent);
        } catch (error) {
            console.error('渲染消息时出错:', error);
            // 降级处理：使用最简单的渲染方式
            const msgDiv = document.createElement('div');
            msgDiv.className = `ai-chat-message ${role}`;

            const bubble = document.createElement('div');
            bubble.className = 'bubble';

            const p = document.createElement('p');
            p.textContent = content;
            bubble.appendChild(p);

            msgDiv.appendChild(bubble);
            this.messagesBox.appendChild(msgDiv);
            this.scrollToBottom(true);
        }
    }

    // ==========================================================
    // 1. 窗口控制 (打开/关闭/全屏)
    // ==========================================================

    getViewportMargin() {
        return window.innerWidth <= AI_CHAT_MOBILE_BREAKPOINT ? AI_CHAT_MOBILE_MARGIN : AI_CHAT_DESKTOP_MARGIN;
    }

    getDefaultWindowRect() {
        const margin = this.getViewportMargin();
        const maxWidth = Math.max(280, window.innerWidth - margin * 2);
        const maxHeight = Math.max(320, window.innerHeight - margin * 2);
        const widthTarget = window.innerWidth <= AI_CHAT_MOBILE_BREAKPOINT
            ? maxWidth
            : Math.min(Math.max(560, Math.round(window.innerWidth * 0.52)), AI_CHAT_DEFAULT_WIDTH, maxWidth);
        const heightTarget = window.innerWidth <= AI_CHAT_MOBILE_BREAKPOINT
            ? Math.min(Math.max(500, Math.round(window.innerHeight * 0.82)), maxHeight)
            : Math.min(Math.max(560, Math.round(window.innerHeight * 0.76)), AI_CHAT_DEFAULT_HEIGHT, maxHeight);

        return {
            width: Math.max(Math.min(widthTarget, maxWidth), Math.min(AI_CHAT_MIN_WIDTH, maxWidth)),
            height: Math.max(Math.min(heightTarget, maxHeight), Math.min(AI_CHAT_MIN_HEIGHT, maxHeight)),
            right: margin,
            bottom: margin,
        };
    }

    getCurrentWindowRect() {
        const rect = this.modalContainer.getBoundingClientRect();
        return {
            width: rect.width,
            height: rect.height,
            top: rect.top,
            left: rect.left,
        };
    }

    applyWindowRect(rect) {
        this.modalContainer.style.width = `${Math.round(rect.width)}px`;
        this.modalContainer.style.height = `${Math.round(rect.height)}px`;

        if (typeof rect.top === 'number' && typeof rect.left === 'number') {
            this.modalContainer.style.top = `${Math.round(rect.top)}px`;
            this.modalContainer.style.left = `${Math.round(rect.left)}px`;
            this.modalContainer.style.bottom = 'auto';
            this.modalContainer.style.right = 'auto';
            return;
        }

        this.modalContainer.style.top = '';
        this.modalContainer.style.left = '';
        this.modalContainer.style.bottom = `${Math.round(rect.bottom)}px`;
        this.modalContainer.style.right = `${Math.round(rect.right)}px`;
    }

    resetWindowLayout() {
        if (this.modalContainer.classList.contains('fullscreen')) {
            return;
        }
        this.applyWindowRect(this.getDefaultWindowRect());
    }

    restoreWindowLayout() {
        if (this.modalContainer.classList.contains('fullscreen')) {
            return;
        }

        if (!this.lastWindowRect) {
            this.resetWindowLayout();
            return;
        }

        const margin = this.getViewportMargin();
        const maxWidth = Math.max(280, window.innerWidth - margin * 2);
        const maxHeight = Math.max(320, window.innerHeight - margin * 2);
        const width = Math.max(Math.min(this.lastWindowRect.width, maxWidth), Math.min(AI_CHAT_MIN_WIDTH, maxWidth));
        const height = Math.max(Math.min(this.lastWindowRect.height, maxHeight), Math.min(AI_CHAT_MIN_HEIGHT, maxHeight));
        const top = Math.min(Math.max(this.lastWindowRect.top, margin), window.innerHeight - height - margin);
        const left = Math.min(Math.max(this.lastWindowRect.left, margin), window.innerWidth - width - margin);
        this.applyWindowRect({ width, height, top, left });
    }

    ensureWindowInViewport() {
        if (this.windowManager) return this.windowManager.ensureVisible();
        if (this.modalContainer.classList.contains('fullscreen')) {
            return;
        }

        const hasManualPosition = Boolean(this.modalContainer.style.top || this.modalContainer.style.left);
        if (!hasManualPosition) {
            this.resetWindowLayout();
            return;
        }

        const margin = this.getViewportMargin();
        const rect = this.getCurrentWindowRect();
        const maxWidth = Math.max(280, window.innerWidth - margin * 2);
        const maxHeight = Math.max(320, window.innerHeight - margin * 2);
        const width = Math.max(Math.min(rect.width, maxWidth), Math.min(AI_CHAT_MIN_WIDTH, maxWidth));
        const height = Math.max(Math.min(rect.height, maxHeight), Math.min(AI_CHAT_MIN_HEIGHT, maxHeight));
        const top = Math.min(Math.max(rect.top, margin), window.innerHeight - height - margin);
        const left = Math.min(Math.max(rect.left, margin), window.innerWidth - width - margin);
        this.applyWindowRect({ width, height, top, left });
    }

    handleViewportResize() {
        if (this.modalContainer.classList.contains('fullscreen')) {
            return;
        }
        if (this.lastWindowRect) {
            this.restoreWindowLayout();
            return;
        }
        this.resetWindowLayout();
    }

    bindWindowEvents() {
        this.fab.addEventListener('click', this.openChat.bind(this));
        this.closeBtn.addEventListener('click', this.closeChat.bind(this));
        this.fullscreenBtn.addEventListener('click', this.toggleFullscreen.bind(this));
        window.addEventListener('resize', this.handleViewportResize);
    }
    openChat() {
        if (this.windowManager) return this.windowManager.open();
        if (this.lastWindowRect) {
            this.restoreWindowLayout();
        } else {
            this.resetWindowLayout();
        }
        this.modal.style.display = 'block';
        this.modal.setAttribute('aria-hidden', 'false');
        this.fab.style.display = 'none';
        window.dispatchEvent(new CustomEvent('ai-workspace:opened'));
        window.behaviorTracker?.markAiChatOpen(true);
        if (!this.currentSessionUUID) {
            this.loadOrCreateSession();
        }
        this.textarea.focus();
    }
    closeChat() {
        if (this.windowManager) return this.windowManager.close();
        this.modal.style.display = 'none';
        this.modal.setAttribute('aria-hidden', 'true');
        this.fab.style.display = 'block';
        if (this.modalContainer.classList.contains('fullscreen')) {
            this.setFullscreenState(false, { restoreLayout: false });
        }
        window.behaviorTracker?.markAiChatOpen(false);
    }
    setFullscreenState(isFullscreen, { restoreLayout = true } = {}) {
        if (isFullscreen) {
            this.lastWindowRect = this.getCurrentWindowRect();
            this.modalContainer.classList.add('fullscreen');
            this.fullscreenBtn.innerHTML = this.iconMinimize;
            this.fullscreenBtn.title = '退出全屏';
            this.fullscreenBtn.setAttribute('aria-label', '退出全屏');
            this.fullscreenBtn.setAttribute('aria-pressed', 'true');
            document.body.classList.add('ai-chat-fullscreen-active');
            this.modalContainer.style.width = '';
            this.modalContainer.style.height = '';
            this.modalContainer.style.top = '';
            this.modalContainer.style.bottom = '';
            this.modalContainer.style.left = '';
            this.modalContainer.style.right = '';
        } else {
            this.modalContainer.classList.remove('fullscreen');
            this.fullscreenBtn.innerHTML = this.iconMaximize;
            this.fullscreenBtn.title = '全屏';
            this.fullscreenBtn.setAttribute('aria-label', '全屏');
            this.fullscreenBtn.setAttribute('aria-pressed', 'false');
            document.body.classList.remove('ai-chat-fullscreen-active');
            if (restoreLayout) {
                this.restoreWindowLayout();
            }
        }
    }
    toggleFullscreen() {
        if (this.windowManager) return this.windowManager.toggleFullscreen();
        const willEnterFullscreen = !this.modalContainer.classList.contains('fullscreen');
        this.setFullscreenState(willEnterFullscreen);
    }

    // ==========================================================
    // 2. 拖拽调整大小 (Resize Logic)
    // ==========================================================

    // (bindResizeEvents, initResize, doResize, stopResize 保持不变)
    bindResizeEvents() {
        this.modalContainer.querySelectorAll('.resizer').forEach(resizer => {
            resizer.addEventListener('mousedown', this.initResize.bind(this));
        });
    }
    initResize(e) {
        e.preventDefault();
        if (this.modalContainer.classList.contains('fullscreen')) {
            return;
        }
        this.isResizing = true;
        const rect = this.modalContainer.getBoundingClientRect();
        this.resizeInfo = {
            startX: e.clientX,
            startY: e.clientY,
            startWidth: rect.width,
            startHeight: rect.height,
            startTop: rect.top,
            startBottom: rect.bottom,
            startLeft: rect.left,
            startRight: rect.right,
            direction: e.target.classList.contains('resizer-top-left') ? 'top-left' :
                         e.target.classList.contains('resizer-top-right') ? 'top-right' :
                         e.target.classList.contains('resizer-bottom-left') ? 'bottom-left' :
                         e.target.classList.contains('resizer-bottom-right') ? 'bottom-right' :
                         e.target.classList.contains('resizer-top') ? 'top' :
                         e.target.classList.contains('resizer-bottom') ? 'bottom' :
                         e.target.classList.contains('resizer-left') ? 'left' :
                         'right'
        };
        this.modalContainer.style.top = `${this.resizeInfo.startTop}px`;
        this.modalContainer.style.left = `${this.resizeInfo.startLeft}px`;
        this.modalContainer.style.bottom = 'auto';
        this.modalContainer.style.right = 'auto';
        document.addEventListener('mousemove', this.doResizeHandler);
        document.addEventListener('mouseup', this.stopResizeHandler);
    }
    doResize(e) {
        if (!this.isResizing) return;
        const dx = e.clientX - this.resizeInfo.startX;
        const dy = e.clientY - this.resizeInfo.startY;
        let newWidth = this.resizeInfo.startWidth;
        let newHeight = this.resizeInfo.startHeight;
        let newTop = this.resizeInfo.startTop;
        let newLeft = this.resizeInfo.startLeft;
        const dir = this.resizeInfo.direction;
        if (dir.includes('left')) { newWidth -= dx; } else if (dir.includes('right')) { newWidth += dx; }
        if (dir.includes('top')) { newHeight -= dy; } else if (dir.includes('bottom')) { newHeight += dy; }
        const margin = this.getViewportMargin();
        const minWidth = Math.min(AI_CHAT_MIN_WIDTH, Math.max(280, window.innerWidth - margin * 2));
        const minHeight = Math.min(AI_CHAT_MIN_HEIGHT, Math.max(320, window.innerHeight - margin * 2));
        const maxWidth = window.innerWidth - newLeft - margin;
        const maxHeight = window.innerHeight - newTop - margin;
        if (newWidth < minWidth) newWidth = minWidth;
        if (newHeight < minHeight) newHeight = minHeight;
        if (newWidth > maxWidth) newWidth = maxWidth;
        if (newHeight > maxHeight) newHeight = maxHeight;
        if (dir.includes('left')) { if (newWidth > minWidth) { newLeft = this.resizeInfo.startLeft + dx; } }
        if (dir.includes('top')) { if (newHeight > minHeight) { newTop = this.resizeInfo.startTop + dy; } }
        this.modalContainer.style.width = `${newWidth}px`;
        this.modalContainer.style.height = `${newHeight}px`;
        this.modalContainer.style.top = `${newTop}px`;
        this.modalContainer.style.left = `${newLeft}px`;
    }
    stopResize() {
        if (!this.isResizing) return;
        this.isResizing = false;
        this.lastWindowRect = this.getCurrentWindowRect();
        document.removeEventListener('mousemove', this.doResizeHandler);
        document.removeEventListener('mouseup', this.stopResizeHandler);
    }


    // ==========================================================
    // 3. 聊天核心逻辑 (API, Event)
    // ==========================================================

    // (bindChatEvents 保持不变)
    bindChatEvents() {
        this.newSessionBtn.addEventListener('click', () => {
            this.startNewSession();
        });
        this.sendBtn.addEventListener('click', this.handleSendMessage.bind(this));
        this.textarea.addEventListener('compositionstart', () => {
            this.isComposing = true;
        });
        this.textarea.addEventListener('compositionend', (e) => {
            this.isComposing = false;
            this.lastCompositionEndAt = e.timeStamp;
        });
        this.textarea.addEventListener('keydown', (e) => {
            if (e.defaultPrevented || e.key !== 'Enter') return;
            if (e.ctrlKey || e.metaKey || e.altKey) return;
            if (e.isComposing || e.keyCode === 229 || this.isComposing) return;
            if (this.lastCompositionEndAt !== null && Math.abs(e.timeStamp - this.lastCompositionEndAt) < 50) return;
            const shouldSend = this.sendShortcut === 'shift_enter' ? e.shiftKey : !e.shiftKey;
            if (shouldSend) {
                e.preventDefault();
                if (!e.repeat) this.handleSendMessage();
            }
        });
        document.addEventListener('pointerdown', (event) => {
            const target = event.target;
            this.lastInteractedInsideChat = this.isChatPanelActive()
                && target instanceof Node
                && Boolean(this.modalContainer?.contains(target));
        }, true);
        document.addEventListener('focusin', (event) => {
            const target = event.target;
            this.lastInteractedInsideChat = this.isChatPanelActive()
                && target instanceof Node
                && Boolean(this.modalContainer?.contains(target));
        }, true);
        document.addEventListener('paste', (event) => {
            this.handlePasteEvent(event);
        });
        window.addEventListener('ai-workspace:closed', () => {
            this.lastInteractedInsideChat = false;
        });
        this.attachBtn.addEventListener('click', this.handleFileAttachment.bind(this));
        this.fileInput.addEventListener('change', this.onFileSelected.bind(this));
        this.textarea.addEventListener('input', () => {
            this.syncTextareaHeight();
            this.updateSendButtonState();
            this.onDraftChange?.();
        });

        // 新增: 深度思考按钮点击事件
        this.deepThinkBtn?.addEventListener('click', this.toggleDeepThinking.bind(this));
        this.webSearchBtn?.addEventListener('click', () => {
            if (this.isLoading) return;
            this.setWebSearchEnabled(!this.webSearchEnabled);
        });
        window.addEventListener('ai-workspace:opened', () => void this.refreshSearchQuota());
        this.setSendShortcut(this.sendShortcut);
        this.updateSendButtonState();
    }

    isChatPanelActive() {
        return Boolean(this.modal)
            && this.modal.getAttribute('aria-hidden') === 'false'
            && !this.modal.hidden
            && !this.modalContainer?.inert
            && (!this.chatPanel || !this.chatPanel.hidden);
    }

    isBlockingOverlayOpen() {
        return [...document.querySelectorAll('[aria-modal="true"], dialog[open]')].some((node) => (
            node !== this.modalContainer
            && node.getClientRects().length > 0
            && getComputedStyle(node).visibility !== 'hidden'
        ));
    }

    syncTextareaHeight() {
        if (!this.textarea) return;
        this.textarea.style.height = 'auto';
        if (this.textarea.value && this.textarea.scrollHeight > 0) {
            this.textarea.style.height = `${this.textarea.scrollHeight}px`;
        }
    }

    setSendShortcut(mode) {
        const next = mode === 'shift_enter' ? 'shift_enter' : 'enter';
        this.sendShortcut = next;
        if (this.textarea) {
            this.textarea.setAttribute('enterkeyhint', next === 'shift_enter' ? 'enter' : 'send');
        }
        if (this.sendBtn) {
            const tip = next === 'shift_enter'
                ? '发送（Shift+Enter 发送，Enter 换行）'
                : '发送（Enter 发送，Shift+Enter 换行）';
            this.sendBtn.dataset.tip = tip;
            if (this.sendBtn.hasAttribute('title')) this.sendBtn.title = tip;
        }
    }

    getSendShortcut() {
        return this.sendShortcut;
    }

    normalizeClipboardFile(file, sequence = 0) {
        if (!(file instanceof File)) return null;
        const mime = String(file.type || '').toLowerCase();
        const rawName = String(file.name || '').trim();
        const isGenericImage = /^image\.(png|jpe?g|webp|gif|bmp)$/i.test(rawName);
        const hasExt = /\.[a-zA-Z0-9]{1,8}$/.test(rawName);
        if (rawName && hasExt && !isGenericImage) return file;
        const extMap = {
            'image/png': 'png',
            'image/jpeg': 'jpg',
            'image/jpg': 'jpg',
            'image/gif': 'gif',
            'image/webp': 'webp',
            'image/bmp': 'bmp',
            'image/svg+xml': 'svg',
            'text/plain': 'txt',
        };
        const ext = extMap[mime] || (rawName.includes('.') ? rawName.split('.').pop().toLowerCase() : '');
        const now = new Date();
        const stamp = `${String(now.getHours()).padStart(2, '0')}${String(now.getMinutes()).padStart(2, '0')}${String(now.getSeconds()).padStart(2, '0')}`;
        const suffix = sequence > 0 ? `-${sequence + 1}` : '';
        const lastModified = file.lastModified || Date.now();
        if (mime.startsWith('image/') && ext) {
            return new File([file], `剪贴板图片-${stamp}${suffix}.${ext}`, { type: mime, lastModified });
        }
        if (ext) {
            return new File([file], `剪贴板文件-${stamp}${suffix}.${ext}`, {
                type: file.type || 'application/octet-stream',
                lastModified,
            });
        }
        return rawName ? file : new File([file], `剪贴板文件-${stamp}${suffix}.bin`, {
            type: file.type || 'application/octet-stream',
            lastModified,
        });
    }

    extractClipboardFiles(clipboardData) {
        if (!clipboardData) return [];
        const seen = new Set();
        const result = [];
        const add = (file) => {
            if (!file) return;
            const key = `${file.name}:${file.size}:${file.type}:${file.lastModified}`;
            if (seen.has(key)) return;
            seen.add(key);
            const normalized = this.normalizeClipboardFile(file, result.length);
            if (normalized) result.push(normalized);
        };
        if (clipboardData.items) {
            for (const item of Array.from(clipboardData.items)) {
                if (item && item.kind === 'file') add(item.getAsFile());
            }
        }
        if (!result.length && clipboardData.files) {
            for (const file of Array.from(clipboardData.files)) add(file);
        }
        return result;
    }

    insertTextAtCaret(text) {
        if (!this.textarea || !text) return;
        const start = typeof this.textarea.selectionStart === 'number' ? this.textarea.selectionStart : this.textarea.value.length;
        const end = typeof this.textarea.selectionEnd === 'number' ? this.textarea.selectionEnd : this.textarea.value.length;
        this.textarea.focus({ preventScroll: true });
        if (typeof this.textarea.setRangeText === 'function') {
            this.textarea.setRangeText(text, start, end, 'end');
        } else {
            this.textarea.value = `${this.textarea.value.slice(0, start)}${text}${this.textarea.value.slice(end)}`;
            const caret = start + text.length;
            this.textarea.setSelectionRange?.(caret, caret);
        }
        this.syncTextareaHeight();
        this.updateSendButtonState();
        this.onDraftChange?.();
    }

    handlePasteEvent(event) {
        if (!event || event.defaultPrevented || !this.textarea) return;
        if (!this.isChatPanelActive() || this.isBlockingOverlayOpen()) return;
        const target = event.target;
        const inTextarea = target === this.textarea;
        if (!inTextarea) {
            if (target instanceof HTMLElement && target.closest('input, textarea, select, [contenteditable="true"], [contenteditable=""]')) {
                return;
            }
            const inModal = target instanceof Node && Boolean(this.modalContainer?.contains(target));
            const onDocumentRoot = target === document.body || target === document.documentElement || target === document;
            if (!inModal && !(onDocumentRoot && this.lastInteractedInsideChat)) return;
        }
        const clipboard = event.clipboardData;
        if (!clipboard) return;
        const pastedFiles = this.extractClipboardFiles(clipboard);
        const pastedText = clipboard.getData('text/plain') || '';
        if (pastedFiles.length > 0) {
            event.preventDefault();
            this.addPendingFiles(pastedFiles, { source: 'paste' });
            if (pastedText) {
                this.insertTextAtCaret(pastedText);
            } else {
                this.textarea.focus({ preventScroll: true });
            }
            return;
        }
        if (pastedText && !inTextarea) {
            event.preventDefault();
            this.insertTextAtCaret(pastedText);
        }
    }

    updateSearchQuota(quota) {
        if (!this.webSearchQuotaLabel || !quota || !Number.isFinite(Number(quota.remaining)) || !Number.isFinite(Number(quota.limit))) return;
        if (quota.available === false) {
            this.webSearchQuotaLabel.textContent = '搜索额度暂不可用';
            return;
        }
        const pending = Number(quota.unknown) > 0 ? ` · ${Number(quota.unknown)}次待确认` : '';
        this.webSearchQuotaLabel.textContent = `今日搜索剩余 ${Number(quota.remaining)}/${Number(quota.limit)}${pending}`;
        this.webSearchQuotaLabel.title = `普通对话与深度思考共用；${quota.reset_at || '次日零点'}重置`;
    }

    async refreshSearchQuota() {
        if (!this.webSearchBtn) return;
        if (this.searchQuotaPromise) return this.searchQuotaPromise;
        const revision = this.searchQuotaRevision;
        this.searchQuotaPromise = (async () => {
            try {
                const response = await fetch('/api/ai/search-quota?channel=chat', { credentials: 'same-origin' });
                if (!response.ok) throw new Error('quota unavailable');
                const data = await response.json();
                if (revision === this.searchQuotaRevision) this.updateSearchQuota(data.quota);
            } catch {
                if (revision === this.searchQuotaRevision && this.webSearchQuotaLabel) this.webSearchQuotaLabel.textContent = '搜索额度暂不可用';
            } finally { this.searchQuotaPromise = null; }
        })();
        return this.searchQuotaPromise;
    }

    updateSendButtonState() {
        if (!this.sendBtn) return;
        const hasContent = Boolean(this.textarea?.value.trim()) || this.pendingFiles.length > 0;
        const missingSession = (!this.contextOnly || this.workspace) && !this.currentSessionUUID;
        this.sendBtn.disabled = this.isLoading || missingSession || !hasContent;
        if (this.webSearchBtn) this.webSearchBtn.disabled = this.isLoading;
        if (this.deepThinkBtn) this.deepThinkBtn.disabled = this.isLoading;
    }

    setDeepThinking(enabled, { silent = false } = {}) {
        this.isDeepThinking = Boolean(enabled);
        if (this.deepThinkBtn) {
            this.deepThinkBtn.classList.toggle('active', this.isDeepThinking);
            this.deepThinkBtn.setAttribute('aria-pressed', String(this.isDeepThinking));
            if (this.isDeepThinking) this.deepThinkBtn.dataset.lqSelected = 'true';
            else delete this.deepThinkBtn.dataset.lqSelected;
        }
        if (!silent) {
            this.onDraftChange?.();
            notifyAIChat(this.isDeepThinking ? '已开启深度思考模式' : '已关闭深度思考模式', 'success');
        }
    }

    setWebSearchEnabled(enabled, { silent = false } = {}) {
        this.webSearchEnabled = Boolean(enabled);
        if (this.webSearchBtn) {
            this.webSearchBtn.setAttribute('aria-pressed', String(this.webSearchEnabled));
            if (this.webSearchEnabled) this.webSearchBtn.dataset.lqSelected = 'true';
            else delete this.webSearchBtn.dataset.lqSelected;
        }
        if (!silent) {
            this.onDraftChange?.();
            void this.refreshSearchQuota();
            notifyAIChat(this.webSearchEnabled ? '已开启联网搜索' : '已关闭联网搜索', 'success');
        }
    }

    /**
     * 切换深度思考模式
     */
    toggleDeepThinking() {
        if (this.isLoading) return;
        this.setDeepThinking(!this.isDeepThinking);
    }

    isNearBottom(threshold = 80) {
        const box = this.messagesBox;
        if (!box) {
            return true;
        }
        return box.scrollHeight - box.scrollTop - box.clientHeight <= threshold;
    }

    scrollToBottom(force = false) {
        if (!this.messagesBox) {
            return;
        }
        if (force || this.autoFollowScroll) {
            this.messagesBox.scrollTop = this.messagesBox.scrollHeight;
            this.autoFollowScroll = true;
        }
    }

    /**
     * *** 修改 (V3): 渲染消息
     * 现在会为助手消息添加复制按钮
     */
    renderMessage(role, content, attachments = [], thinkingContent = '') {
        // 确保参数都有默认值
        content = content || '';
        thinkingContent = thinkingContent || '';
        attachments = attachments || [];

        const msgDiv = document.createElement('div');
        msgDiv.className = `ai-chat-message ${role}`;

        const bubble = document.createElement('div');
        bubble.className = 'bubble';

        if (role === 'assistant') {
            this.renderAssistantBubble(bubble, {
                content,
                thinkingContent,
                thinkingState: thinkingContent && thinkingContent.trim() ? 'done' : 'none',
                showStreamingCursor: false
            });
            this.addCodeCopyButtons(bubble);
        } else {
            const p = document.createElement('p');
            p.textContent = content;
            bubble.appendChild(p);
        }

        // 渲染附件 (用户)
        attachments.forEach(att => {
            if (att.type === 'image' && att.previewUrl) {
                const img = document.createElement('img');
                img.src = att.previewUrl;
                img.alt = att.name;
                bubble.appendChild(img);
            } else if (att && att.name) {
                const attachmentPill = document.createElement('div');
                attachmentPill.className = 'ai-chat-attachment-pill';
                attachmentPill.textContent = `附件: ${att.name}`;
                bubble.appendChild(attachmentPill);
            }
        });

        msgDiv.appendChild(bubble);

        // 3. (仅助手) 添加"复制Markdown"按钮
        if (role === 'assistant') {
            this.addMessageActions(msgDiv, content);
        }

        this.messagesBox.appendChild(msgDiv);

        const loading = this.messagesBox.querySelector('.loading');
        if (loading) loading.remove();

        this.scrollToBottom(true);
    }

    getThinkingStatusMeta(status) {
        if (status === 'thinking') {
            return {
                statusClass: 'thinking-status--thinking',
                label: '正在思考中',
                hint: '思考',
                icon: '<span class="thinking-status-spinner" aria-hidden="true"></span>'
            };
        }

        return {
            statusClass: 'thinking-status--done',
            label: '思考完成',
            hint: '展开',
            icon: `
                <svg class="thinking-status-check" xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                    <path d="M20 6 9 17l-5-5"></path>
                </svg>
            `
        };
    }

    renderAssistantBubble(bubble, options = {}) {
        const {
            content = '',
            thinkingContent = '',
            thinkingState = 'none',
            statusText = '',
            showStreamingCursor = false
        } = options;

        const expanded = Boolean(bubble.querySelector('.thinking-container.is-expanded'));
        bubble.innerHTML = '';
        const hasThinking = thinkingState !== 'none' && (thinkingContent.trim() || thinkingState === 'thinking');
        const shouldShowAnswer = thinkingState !== 'thinking' && (Boolean(content) || !hasThinking || showStreamingCursor);
        const shouldShowStatus = Boolean(statusText) && !content && !hasThinking;

        if (hasThinking) {
            const thinkingSection = this.createThinkingSection(thinkingContent, { status: thinkingState, expanded });
            bubble.appendChild(thinkingSection);
        }

        if (shouldShowStatus) {
            const statusSection = document.createElement('div');
            statusSection.className = 'stream-status';
            statusSection.textContent = statusText;
            statusSection.appendChild(document.createElement('span')).className = 'streaming-cursor';
            bubble.appendChild(statusSection);
            return;
        }

        if (shouldShowAnswer) {
            const answerSection = document.createElement('div');
            answerSection.className = 'final-answer md-content ai-chat-markdown';
            answerSection.innerHTML = renderAIChatMarkdown(content, '');
            if (showStreamingCursor) {
                answerSection.innerHTML += '<span class="streaming-cursor"></span>';
            }
            this.enhanceRenderedMarkdown(answerSection);
            bubble.appendChild(answerSection);
        }
    }

    enhanceRenderedMarkdown(root) {
        if (!root) {
            return;
        }
        root.querySelectorAll('table').forEach((table) => {
            table.classList.add('ai-chat-markdown-table');
        });
    }

    /* *** 新增 (V5): 创建思考过程区域
     */
    createThinkingSection(thinkingContent, options = {}) {
        const { status = 'done', expanded = false } = options;
        const statusMeta = this.getThinkingStatusMeta(status);
        const thinkingContainer = document.createElement('div');
        thinkingContainer.className = 'thinking-container';
        thinkingContainer.classList.toggle('is-thinking', status === 'thinking');
        thinkingContainer.classList.toggle('is-done', status === 'done');
        thinkingContainer.classList.toggle('is-expanded', expanded);

        const thinkingHeader = document.createElement('button');
        thinkingHeader.type = 'button';
        thinkingHeader.className = 'lq-btn lq-btn--ghost lq-btn--sm thinking-header';
        thinkingHeader.dataset.lqComponent = 'choice';
        thinkingHeader.dataset.lqShape = 'surface';

        const toggleBtn = document.createElement('span');
        toggleBtn.className = 'thinking-toggle';
        toggleBtn.innerHTML = `
            <svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="m6 9 6 6 6-6"/>
            </svg>
            <span>思考过程</span>
            <span class="thinking-toggle-hint"></span>
        `;

        const thinkingIndicator = document.createElement('span');
        thinkingIndicator.className = `thinking-status ${statusMeta.statusClass}`;
        thinkingIndicator.innerHTML = `${statusMeta.icon}<span>${statusMeta.label}</span>`;

        thinkingHeader.appendChild(toggleBtn);
        thinkingHeader.appendChild(thinkingIndicator);

        const thinkingContentDiv = document.createElement('div');
        thinkingContentDiv.className = 'thinking-content';
        thinkingContentDiv.hidden = !expanded;

        const thinkingText = document.createElement('div');
        thinkingText.className = 'thinking-text';
        thinkingText.textContent = thinkingContent && thinkingContent.trim()
            ? thinkingContent
            : (status === 'thinking' ? '模型正在整理思路...' : '本次没有可展示的思考文本。');
        thinkingContentDiv.appendChild(thinkingText);

        const updateExpandedState = (isExpanded) => {
            thinkingHeader.setAttribute('aria-expanded', String(isExpanded));
            thinkingContainer.classList.toggle('is-expanded', isExpanded);
            thinkingContentDiv.hidden = !isExpanded;

            const arrow = toggleBtn.querySelector('svg');
            if (arrow) {
                arrow.style.transform = isExpanded ? 'rotate(180deg)' : 'rotate(0deg)';
            }

            const hint = toggleBtn.querySelector('.thinking-toggle-hint');
            if (hint) {
                hint.textContent = isExpanded ? '收起' : statusMeta.hint;
            }
        };

        updateExpandedState(expanded);
        thinkingHeader.addEventListener('click', () => {
            updateExpandedState(thinkingContentDiv.hidden);
        });

        thinkingContainer.appendChild(thinkingHeader);
        thinkingContainer.appendChild(thinkingContentDiv);

        return thinkingContainer;
    }

    createStreamState() {
        return {
            thinkingSupported: false,
            thinkingContent: '',
            finalAnswer: '',
            thinkingState: 'none',
            statusText: '\u6b63\u5728\u8fde\u63a5 AI \u52a9\u624b...',
            errorMessage: '',
            searchStatusActive: false,
            materialHits: [],
            actionProposals: [],
            meta: null,
            agentHandoff: null
        };
    }

    applyStreamEvent(streamState, event) {
        if (!event || typeof event !== 'object') {
            return;
        }

        switch (event.event) {
            case 'stream_start':
                if (!streamState.finalAnswer && !streamState.thinkingContent) {
                    streamState.statusText = event.thinking_requested
                        ? '\u6b63\u5728\u8fde\u63a5\u6df1\u5ea6\u601d\u8003\u6a21\u578b...'
                        : '\u6b63\u5728\u8fde\u63a5 AI \u52a9\u624b...';
                }
                break;
            case 'search_status':
                if (!streamState.finalAnswer && !streamState.thinkingContent && event.message) {
                    streamState.statusText = event.message;
                    streamState.searchStatusActive = true;
                }
                break;
            case 'web_search_quota':
                if (event.channel === 'chat') {
                    this.searchQuotaRevision += 1;
                    this.updateSearchQuota(event.quota);
                }
                break;
            case 'tool_status':
                if (!streamState.finalAnswer && !streamState.thinkingContent && event.message) {
                    streamState.statusText = event.message;
                    streamState.searchStatusActive = true;
                }
                if (event.tool === 'material_search' && event.stage === 'done' && Array.isArray(event.documents)) {
                    streamState.materialHits = event.documents;
                }
                break;
            case 'action_proposal':
                streamState.actionProposals = Array.isArray(event.proposals) ? event.proposals : [];
                break;
            case 'agent_handoff_suggested':
                streamState.agentHandoff = {
                    instruction: event.suggested_instruction || '',
                    reason: event.reason || '',
                    message: event.message || '转为 Agent 任务'
                };
                break;
            case 'queue_keepalive':
                if (!streamState.finalAnswer && !streamState.thinkingContent && !streamState.searchStatusActive) {
                    streamState.statusText = event.thinking_requested
                        ? '\u6a21\u578b\u6b63\u5728\u6392\u961f\u6216\u601d\u8003\uff0c\u8bf7\u7a0d\u5019...'
                        : '\u6b63\u5728\u7b49\u5f85 AI \u6d41\u5f0f\u8f93\u51fa...';
                }
                break;
            case 'meta':
                streamState.meta = event;
                streamState.thinkingSupported = Boolean(event.thinking_supported);
                streamState.thinkingState = streamState.thinkingSupported ? 'thinking' : 'none';
                streamState.statusText = streamState.thinkingSupported
                    ? ''
                    : '\u6b63\u5728\u751f\u6210\u56de\u590d...';
                break;
            case 'thinking_delta':
                streamState.statusText = '';
                streamState.thinkingContent += event.delta || '';
                streamState.thinkingState = 'thinking';
                break;
            case 'thinking_end':
                streamState.thinkingState = streamState.thinkingContent.trim() ? 'done' : 'none';
                streamState.statusText = streamState.finalAnswer
                    ? ''
                    : '\u6b63\u5728\u7ec4\u7ec7\u6700\u7ec8\u56de\u590d...';
                break;
            case 'answer_delta':
                streamState.statusText = '';
                if (streamState.thinkingState === 'thinking') {
                    streamState.thinkingState = streamState.thinkingContent.trim() ? 'done' : 'none';
                }
                streamState.finalAnswer += event.delta || '';
                break;
            case 'error':
                streamState.statusText = '';
                streamState.errorMessage = event.message || '请求失败';
                if (!streamState.finalAnswer) {
                    streamState.finalAnswer = `请求未能完成：${streamState.errorMessage}`;
                }
                if (streamState.thinkingState === 'thinking' && !streamState.thinkingContent.trim()) {
                    streamState.thinkingState = 'none';
                }
                break;
            case 'done':
                streamState.statusText = '';
                if (streamState.thinkingState === 'thinking') {
                    streamState.thinkingState = streamState.thinkingContent.trim() ? 'done' : 'none';
                }
                break;
            default:
                break;
        }
    }

    renderStreamState(bubble, streamState) {
        bubble.style.color = '';
        this.renderAssistantBubble(bubble, {
            content: streamState.finalAnswer,
            thinkingContent: streamState.thinkingContent,
            thinkingState: streamState.thinkingState,
            statusText: streamState.statusText,
            showStreamingCursor: streamState.thinkingState === 'none' || Boolean(streamState.finalAnswer)
        });
    }

    finalizeStreamMessage(messageDiv, streamState) {
        const bubble = messageDiv.querySelector('.bubble') || document.createElement('div');
        bubble.className = 'bubble';
        if (!bubble.parentNode) {
            messageDiv.appendChild(bubble);
        }

        this.renderAssistantBubble(bubble, {
            content: streamState.finalAnswer,
            thinkingContent: streamState.thinkingContent,
            thinkingState: streamState.thinkingContent.trim() ? 'done' : 'none',
            showStreamingCursor: false
        });
        bubble.style.color = streamState.errorMessage ? 'var(--danger-color, #f44336)' : '';

        this.addCodeCopyButtons(bubble);
        this.renderMaterialSources(messageDiv, streamState.materialHits);
        this.renderActionProposals(messageDiv, streamState.actionProposals);
        this.addMessageActions(messageDiv, streamState.finalAnswer, {
            agentHandoff: streamState.agentHandoff
        });
        this.scrollToBottom();
    }

    /** Teacher-confirmed classroom actions: the AI proposed, the teacher executes with one click. */
    renderActionProposals(messageDiv, proposals) {
        messageDiv.querySelector('.ai-chat-actions')?.remove();
        const items = Array.isArray(proposals) ? proposals.filter((item) => item && item.token) : [];
        if (!items.length) return;
        const wrap = document.createElement('div');
        wrap.className = 'ai-chat-actions';
        items.forEach((proposal) => wrap.appendChild(this.buildActionProposalCard(proposal)));
        messageDiv.appendChild(wrap);
    }

    buildActionProposalCard(proposal) {
        const card = document.createElement('div');
        card.className = 'ai-chat-action-card';
        card.setAttribute('data-lq-component', 'surface');
        card.setAttribute('data-lq-surface', 'embedded');
        const title = document.createElement('div');
        title.className = 'ai-chat-action-card__title';
        title.textContent = `待确认 · ${proposal.title || proposal.label || '课堂动作'}`;
        card.appendChild(title);
        const list = document.createElement('ul');
        list.className = 'ai-chat-action-card__lines';
        (Array.isArray(proposal.lines) ? proposal.lines : []).forEach((line) => {
            const li = document.createElement('li');
            li.textContent = String(line);
            list.appendChild(li);
        });
        card.appendChild(list);
        const status = document.createElement('div');
        status.className = 'ai-chat-action-card__status';
        status.textContent = '确认后将以你的教师身份立即执行。';
        card.appendChild(status);
        const buttons = document.createElement('div');
        buttons.className = 'ai-chat-action-card__buttons';
        const confirm = document.createElement('button');
        confirm.type = 'button';
        confirm.className = 'lq-btn lq-btn--sm lq-btn--prominent';
        confirm.dataset.lqComponent = 'button';
        confirm.textContent = '确认执行';
        const cancel = document.createElement('button');
        cancel.type = 'button';
        cancel.className = 'lq-btn lq-btn--sm lq-btn--glass';
        cancel.dataset.lqComponent = 'button';
        cancel.textContent = '取消';
        buttons.appendChild(confirm);
        buttons.appendChild(cancel);
        card.appendChild(buttons);

        const finish = (text, { isError = false, link = null } = {}) => {
            buttons.remove();
            status.textContent = text;
            status.classList.toggle('is-error', isError);
            card.classList.toggle('is-done', !isError);
            if (link && typeof link === 'string' && link.startsWith('/') && !link.startsWith('//')) {
                const anchor = document.createElement('a');
                anchor.className = 'lq-btn lq-btn--sm lq-btn--glass ai-chat-action-card__link';
                anchor.dataset.lqComponent = 'button';
                anchor.href = link;
                anchor.textContent = '前往查看';
                card.appendChild(anchor);
            }
        };
        const call = async (verb) => {
            confirm.disabled = true;
            cancel.disabled = true;
            status.textContent = verb === 'execute' ? '正在执行...' : '正在取消...';
            try {
                const response = await fetch(`/api/ai/chat-actions/${encodeURIComponent(proposal.token)}/${verb}`, {
                    method: 'POST', credentials: 'same-origin', headers: { Accept: 'application/json' }
                });
                const data = await response.json().catch(() => ({}));
                if (!response.ok) {
                    if (window.handleAuthFailureResponse) await window.handleAuthFailureResponse(response, data);
                    const detail = data.detail && typeof data.detail === 'object' ? data.detail.message : data.detail;
                    throw new Error(detail || data.message || `请求失败：${response.status}`);
                }
                const result = data.result || {};
                if (verb === 'execute') {
                    const extra = Array.isArray(result.groups) && result.groups.length ? `\n${result.groups.join('\n')}` : '';
                    finish(`${result.summary || '已执行。'}${extra}`, { link: result.link_url || null });
                    window.dispatchEvent(new CustomEvent('lanshare:classroom-action-executed', { detail: result }));
                } else {
                    finish('已取消，没有执行任何操作。');
                }
            } catch (error) {
                confirm.disabled = false;
                cancel.disabled = false;
                status.textContent = `${verb === 'execute' ? '执行失败' : '取消失败'}：${error.message || '请稍后重试'}`;
                status.classList.add('is-error');
            }
        };
        confirm.addEventListener('click', () => call('execute'));
        cancel.addEventListener('click', () => call('cancel'));
        return card;
    }

    /** "材料定位" card: where the asked knowledge point lives, as openable links. */
    renderMaterialSources(messageDiv, documents) {
        messageDiv.querySelector('.ai-chat-sources')?.remove();
        const hits = Array.isArray(documents) ? documents.filter((item) => item && item.title) : [];
        if (!hits.length) return;
        const card = document.createElement('div');
        card.className = 'ai-chat-sources';
        card.setAttribute('data-lq-component', 'surface');
        card.setAttribute('data-lq-surface', 'embedded');
        const title = document.createElement('div');
        title.className = 'ai-chat-sources__title';
        title.textContent = `材料定位 · ${hits.length} 份`;
        card.appendChild(title);
        const list = document.createElement('div');
        list.className = 'ai-chat-sources__list';
        hits.forEach((hit) => {
            const locators = Array.isArray(hit.locators) && hit.locators.length ? hit.locators : [{ label: '打开材料', url: '' }];
            locators.forEach((locator) => {
                // Server-built site paths only; never follow a foreign scheme or host.
                if (!locator || typeof locator.url !== 'string' || !locator.url.startsWith('/') || locator.url.startsWith('//')) return;
                const link = document.createElement('a');
                link.className = 'lq-btn lq-btn--sm lq-btn--glass lq-domain-choice ai-chat-source-link';
                link.setAttribute('data-lq-component', 'choice');
                link.setAttribute('data-lq-shape', 'surface');
                link.href = locator.url;
                link.target = '_blank';
                link.rel = 'noopener';
                const strong = document.createElement('strong');
                strong.textContent = `《${hit.title}》${locator.label ? ` · ${locator.label}` : ''}`;
                link.appendChild(strong);
                if (locator.snippet) {
                    const small = document.createElement('small');
                    small.textContent = locator.snippet;
                    link.appendChild(small);
                }
                list.appendChild(link);
            });
        });
        if (!list.childElementCount) return;
        card.appendChild(list);
        messageDiv.appendChild(card);
    }

    // (loadOrCreateSession, loadSession, startNewSession 保持不变)
    async loadOrCreateSession() {
        if (this.sessionLoadPromise) return this.sessionLoadPromise;
        this.sessionLoadPromise = this.loadInitialSession().finally(() => { this.sessionLoadPromise = null; });
        return this.sessionLoadPromise;
    }
    async loadInitialSession() {
        if (this.contextOnly && !this.workspace) {
            this.currentSessionUUID = 'context-only';
            this.updateSendButtonState();
            return;
        }
        try {
            const url = this.workspace ? '/api/ai/workspace/sessions' : `/api/ai/chat/sessions/${this.classOfferingId}`;
            const response = await fetch(url, { credentials: 'same-origin' });
            const data = await response.json();
            if (!response.ok) throw new Error(data.detail || '获取会话失败');
            if (!data) throw new Error('获取会话失败');
            if (data.sessions && data.sessions.length > 0) {
                const selected = data.sessions.find(session => session.session_uuid === this.preferredSessionUUID) || data.sessions[0];
                await this.loadSession(selected.session_uuid);
            } else {
                await this.startNewSession();
            }
        } catch (err) {
            notifyAIChat(`AI 助手加载失败: ${err.message}`, 'error');
        }
    }
    async loadSession(uuid) {
        if (this.contextOnly && !this.workspace) return;
        if (!uuid) return;
        this.currentSessionUUID = uuid;
        this.onSessionChange?.(uuid);
        this.updateSendButtonState();
        try {
            const response = await fetch(this.workspace ? `/api/ai/workspace/history/${uuid}` : `/api/ai/chat/history/${uuid}`);
            const data = await response.json();
            if (!response.ok && window.handleAuthFailureResponse) {
                await window.handleAuthFailureResponse(response, data);
            }
            if (!response.ok) throw new Error(data.detail || '加载历史失败');
            if (this.currentSessionUUID !== uuid) return;
            this.messagesBox.innerHTML = '';

            data.messages.forEach(msg => {
                // 对于历史消息，我们需要检查是否有思考过程
                // 假设历史消息存储时已经分离了思考过程和最终回答
                let thinkingContent = '';
                let finalContent = msg.message;
                let thinkingState = 'none';

                if (msg.thinking_content || msg.final_answer) {
                    thinkingContent = msg.thinking_content || '';
                    finalContent = msg.final_answer || msg.message;
                    thinkingState = thinkingContent ? 'done' : 'none';
                } else if (typeof msg.message === 'object') {
                    // 检查是否是新的消息格式（包含思考过程）
                    // 新格式：消息是对象，包含 thinking 和 answer
                    thinkingContent = msg.message.thinking || '';
                    finalContent = msg.message.answer || msg.message;
                    thinkingState = thinkingContent ? 'done' : 'none';
                } else if (typeof msg.message === 'string') {
                    // 旧格式：纯文本，尝试解析是否有思考过程标记
                    const parsed = this.parseThinkingContent(msg.message);
                    if (parsed.hasThinking) {
                        thinkingContent = parsed.thinkingContent;
                        finalContent = parsed.finalAnswer;
                        thinkingState = parsed.thinkingState;
                    }
                }

                this.renderMessage(
                    msg.role,
                    finalContent,
                    msg.attachments || [],
                    thinkingState === 'none' ? '' : thinkingContent
                );
            });
            if (this.workspace) {
                if (this.pendingRequest && data.messages.some(msg => msg.request_id === this.pendingRequest.id)) {
                    if (this.draftFingerprint() === this.pendingRequest.fingerprint) {
                        this.clearSubmittedDraft();
                    }
                    this.pendingRequest = null;
                    this.onRequestChange?.(null);
                }
                this.isLoading = Boolean(data.pending);
                this.updateSendButtonState();
                clearTimeout(this.historyPollTimer);
                this.historyPollTimer = null;
                this.historyPaused = Boolean(data.pending);
                if (data.pending && !document.hidden && (!this.windowManager || this.windowManager.isOpen)) {
                    this.historyPaused = false;
                    this.historyPollTimer = setTimeout(() => this.loadSession(uuid), 1800);
                }
            }
            return data;
        } catch (err) {
            notifyAIChat(`加载历史失败：${err.message}`, 'error');
        }
    }
    async startNewSession() {
        if (this.isLoading) { notifyAIChat('当前回复完成后可开始新对话。', 'info'); return; }
        clearTimeout(this.historyPollTimer);
        if (this.contextOnly && !this.workspace) {
            this.currentSessionUUID = 'context-only';
            this.messagesBox.innerHTML = '';
            this.renderMessage('system', '已开启新对话，会结合当前页面内容回答。');
            this.updateSendButtonState();
            return;
        }
        try {
            const response = await fetch(this.workspace ? '/api/ai/workspace/session/new' : `/api/ai/chat/session/new/${this.classOfferingId}`, { method: 'POST' });
            const data = await response.json();
            if (!response.ok && window.handleAuthFailureResponse) {
                await window.handleAuthFailureResponse(response, data);
            }
            if (!response.ok) throw new Error(data.detail || '创建新会话失败');
            this.currentSessionUUID = data.session.session_uuid;
            this.onSessionChange?.(this.currentSessionUUID);
            this.messagesBox.innerHTML = '';
            this.renderMessage('system', '已开始新对话。');
            this.updateSendButtonState();
        } catch (err) {
            notifyAIChat(`创建新会话失败：${err.message}`, 'error');
        }
    }

    /**
     * *** 修改 (V4): 处理流式响应 - 分离思考过程和最终回答
     * 在流结束后添加复制按钮
     */
    async handleSendMessage() {
        const message = this.textarea.value.trim();
        if (!message && this.pendingFiles.length === 0) return;
        if (this.isLoading) return;
        if ((!this.contextOnly || this.workspace) && !this.currentSessionUUID) {
            notifyAIChat('请先开始一个新会话。', 'error');
            return;
        }

        this.isLoading = true;
        this.updateSendButtonState();
        window.behaviorTracker?.log('ai_send_attempt', '尝试发送 AI 消息', {
            message_length: message.length,
            image_count: this.pendingFiles.length,
            deep_thinking: this.isDeepThinking
        }, 'ai_chat');

        // 1. 渲染用户消息
        const userAttachments = this.pendingFiles.map(file => ({
            type: file.type.startsWith('image/') ? 'image' : 'file',
            name: file.name,
            previewUrl: file.type.startsWith('image/') ? URL.createObjectURL(file) : null
        }));
        this.renderMessage('user', message, userAttachments);

        // 2. 准备 FormData (无变化)
        const formData = new FormData();
        formData.append('message', message);
        if (this.workspace) {
            const fingerprint = this.draftFingerprint();
            if (this.pendingRequest?.fingerprint !== fingerprint) {
                this.pendingRequest = { id: crypto.randomUUID(), fingerprint };
                this.onRequestChange?.(this.pendingRequest);
            }
            formData.append('session_uuid', this.currentSessionUUID);
            formData.append('request_id', this.pendingRequest.id);
            formData.append('page_path', window.location.pathname);
            const offering = this.courseQuestionOffering();
            if (offering) formData.append('question_offering_id', offering);
        }
        if (!this.contextOnly && !this.workspace) {
            formData.append('session_uuid', this.currentSessionUUID);
            formData.append('class_offering_id', this.classOfferingId);
        }
        formData.append('deep_thinking', this.isDeepThinking); // 新增参数
        formData.append('web_search_enabled', this.webSearchEnabled);
        const liveContextPromptExtra = this.getContextPromptExtra
            ? String(this.getContextPromptExtra() || '').trim()
            : this.contextPromptExtra;
        if (liveContextPromptExtra) {
            formData.append('context_prompt_extra', liveContextPromptExtra.slice(0, 12000));
        }
        if (this.getPageText) {
            let pageText = '';
            try { pageText = String(this.getPageText() || ''); } catch { pageText = ''; }
            if (pageText.trim()) formData.append('page_text', pageText.slice(0, 20000));
        }
        this.pendingFiles.forEach(file => {
            formData.append('files', file);
        });

        // 3. 清空输入 (无变化)
        const submittedFingerprint = this.draftFingerprint();
        const acceptDraft = () => {
            if (this.draftFingerprint() === submittedFingerprint) {
                this.clearSubmittedDraft();
            }
            this.pendingRequest = null;
            this.onRequestChange?.(null);
        };
        if (!this.workspace) acceptDraft();

        // 4. 创建流式占位符 (无变化)
        const aiMsgDiv = document.createElement('div');
        aiMsgDiv.className = 'ai-chat-message assistant';
        const aiBubble = document.createElement('div');
        aiBubble.className = 'bubble';
        aiBubble.innerHTML = '<span class="streaming-cursor"></span>';
        aiMsgDiv.appendChild(aiBubble);
        this.messagesBox.appendChild(aiMsgDiv);
        this.scrollToBottom(true);

        // 重置思考过程状态
        const streamState = this.createStreamState();
        this.renderStreamState(aiBubble, streamState);
        let streamBuffer = '';
        const decoder = new TextDecoder("utf-8");
        let recoverHistory = false;
        let rejectedMessage = '';

        try {
            // 5. 发送 API (无变化)
            const response = await fetch(this.workspace || this.contextOnly ? '/api/ai/workspace-chat' : '/api/ai/chat', {
                method: 'POST',
                body: formData,
                credentials: 'same-origin'
            });

            if (this.workspace && response.status === 202) {
                acceptDraft();
                recoverHistory = true;
                await this.loadSession(this.currentSessionUUID);
                return;
            }

            if (!response.ok) {
                const errorText = await response.text();
                let errorJson = null;
                try {
                    errorJson = JSON.parse(errorText);
                } catch { /* Proxies may return HTML; do not show it as a message. */ }
                if (window.handleAuthFailureResponse) await window.handleAuthFailureResponse(response, errorJson);
                rejectedMessage = typeof errorJson?.detail === 'string' ? errorJson.detail : `请求未被接受（${response.status}）`;
                throw new Error(rejectedMessage);
            }
            if (!response.body) {
                throw new Error("浏览器不支持流式响应。");
            }
            if (this.workspace) acceptDraft();

            const reader = response.body.getReader();

            // 6. 循环读取流 (修改: 分离思考过程)
            while (true) {
                const { done, value } = await reader.read();
                if (done) break;

                const chunk = decoder.decode(value, { stream: true });
                streamBuffer += chunk;

                // *** 新增: 检测思考过程标记并分离内容 ***
                const lines = streamBuffer.split('\n');
                streamBuffer = lines.pop() || '';

                for (const line of lines) {
                    if (!line.trim()) {
                        continue;
                    }

                    let event = null;
                    try {
                        event = JSON.parse(line);
                    } catch (parseError) {
                        event = { event: 'answer_delta', delta: line };
                    }

                    this.applyStreamEvent(streamState, event);
                    this.renderStreamState(aiBubble, streamState);
                }

                this.scrollToBottom();
            }

            // *** 核心修改 (V4): 流结束后，根据是否有思考过程来渲染最终消息 ***
            if (streamBuffer.trim()) {
                let trailingEvent = null;
                try {
                    trailingEvent = JSON.parse(streamBuffer);
                } catch (parseError) {
                    trailingEvent = { event: 'answer_delta', delta: streamBuffer };
                }
                this.applyStreamEvent(streamState, trailingEvent);
            }

            this.finalizeStreamMessage(aiMsgDiv, streamState);

        } catch (err) {
            console.error("AI 流式处理失败:", err);

            // 错误情况下也尝试显示已收集的内容
            /* legacy streaming error handling removed
                // legacy placeholder
            } else {
                aiBubble.innerHTML = `抱歉，请求出错了: ${err.message}`;
                message: err.message
            }
            */
            this.applyStreamEvent(streamState, {
                event: 'error',
                message: err.message
            });
            this.finalizeStreamMessage(aiMsgDiv, streamState);
            if (this.workspace) {
                const history = await this.loadSession(this.currentSessionUUID);
                recoverHistory = Boolean(history?.pending);
                if (rejectedMessage) notifyAIChat(`${rejectedMessage} 草稿已保留。`, 'error');
                if (!history) notifyAIChat('连接中断，草稿已保留；重新打开助手可恢复回复。', 'info');
            }
        } finally {
            if (!recoverHistory) this.isLoading = false;
            this.updateSendButtonState();
            if (this.modal.contains(document.activeElement)) this.textarea.focus();
        }
    }

    pauseHistory() {
        if (!this.historyPollTimer) return;
        clearTimeout(this.historyPollTimer);
        this.historyPollTimer = null;
        this.historyPaused = true;
    }

    courseQuestionOffering() {
        const toggle = this.workspace && document.getElementById('ai-course-question');
        return toggle?.checked ? toggle.value : null;
    }

    clearSubmittedDraft() {
        this.textarea.value = '';
        this.textarea.style.height = 'auto';
        const toggle = document.getElementById('ai-course-question');
        if (toggle) toggle.checked = false;
        this.clearPendingFiles();
    }

    draftFingerprint() {
        const draft = [this.currentSessionUUID, this.textarea.value.trim(), this.pendingFiles.map(f => [f.name, f.size, f.type, f.lastModified]), this.isDeepThinking, this.webSearchEnabled];
        const offering = this.courseQuestionOffering();
        if (offering) draft.push(offering);
        return JSON.stringify(draft);
    }

    /**
     * *** 新增 (V4): 解析思考内容
     * 根据后端返回的标记分离思考过程和最终回答
     */
    parseThinkingContent(text) {
        if (!text) {
            return {
                thinkingContent: '',
                finalAnswer: '',
                hasThinking: false,
                thinkingState: 'none'
            };
        }
        // 假设后端使用特定标记来分隔思考过程和最终回答
        // 例如: 【思考过程开始】...思考内容...【思考过程结束】最终回答
        const thinkOpenTag = '<think>';
        const thinkCloseTag = '</think>';
        const openTagIndex = text.indexOf(thinkOpenTag);
        const closeTagIndex = text.indexOf(thinkCloseTag);

        if (openTagIndex !== -1 && closeTagIndex !== -1 && closeTagIndex > openTagIndex) {
            const thinkingContent = text.substring(openTagIndex + thinkOpenTag.length, closeTagIndex).trim();
            const finalAnswer = (
                text.substring(0, openTagIndex) +
                text.substring(closeTagIndex + thinkCloseTag.length)
            ).trim();
            return {
                thinkingContent,
                finalAnswer,
                hasThinking: Boolean(thinkingContent),
                thinkingState: thinkingContent ? 'done' : 'none'
            };
        } else if (openTagIndex !== -1) {
            const thinkingContent = text.substring(openTagIndex + thinkOpenTag.length).trim();
            return {
                thinkingContent,
                finalAnswer: text.substring(0, openTagIndex).trim(),
                hasThinking: true,
                thinkingState: 'thinking'
            };
        }

        const thinkingStart = '【思考过程开始】';
        const thinkingEnd = '【思考过程结束】';

        const startIndex = text.indexOf(thinkingStart);
        const endIndex = text.indexOf(thinkingEnd);

        if (startIndex !== -1 && endIndex !== -1) {
            // 找到完整的思考过程
            const thinkingContent = text.substring(startIndex + thinkingStart.length, endIndex).trim();
            const finalAnswer = text.substring(endIndex + thinkingEnd.length).trim();
            return {
                thinkingContent,
                finalAnswer,
                hasThinking: true,
                thinkingState: 'done'
            };
        } else if (startIndex !== -1) {
            // 正在接收思考过程，但尚未结束
            const thinkingContent = text.substring(startIndex + thinkingStart.length).trim();
            return {
                thinkingContent,
                finalAnswer: '',
                hasThinking: true,
                thinkingState: 'thinking'
            };
        }

        // 格式2: JSON 格式存储的历史记录
        try {
            const parsed = JSON.parse(text);
            if (parsed.thinking && parsed.answer) {
                return {
                    thinkingContent: parsed.thinking,
                    finalAnswer: parsed.answer,
                    hasThinking: true,
                    thinkingState: 'done'
                };
            } else if (parsed.answer) {
                // 只有最终回答，没有思考过程
                return {
                    thinkingContent: '',
                    finalAnswer: parsed.answer,
                    hasThinking: false,
                    thinkingState: 'none'
                };
            }
        } catch (e) {
            // 不是 JSON 格式，继续处理
        }

        // 格式3: 旧的历史记录格式（纯文本）
        // 检查是否有明显的思考过程模式（例如包含"思考"、"推理"等关键词）
        const thinkingPatterns = [
            /首先[,，].*然后[,，].*最后[,，]/,
            /让我想想[,，].*/,
            /思考过程[:：]/,
            /推理[:：]/
        ];

        for (const pattern of thinkingPatterns) {
            if (pattern.test(text)) {
                // 尝试智能分割思考过程和最终回答
                const lines = text.split('\n');
                let thinkingLines = [];
                let answerLines = [];
                let foundAnswer = false;

                for (const line of lines) {
                    if (line.includes('答案：') || line.includes('回答：') || line.includes('所以')) {
                        foundAnswer = true;
                    }

                    if (foundAnswer) {
                        answerLines.push(line);
                    } else {
                        thinkingLines.push(line);
                    }
                }

                if (answerLines.length > 0) {
                    return {
                        thinkingContent: thinkingLines.join('\n').trim(),
                        finalAnswer: answerLines.join('\n').trim(),
                        hasThinking: true,
                        thinkingState: 'done'
                    };
                }
            }
        }

        // 没有思考过程标记
        return {
            thinkingContent: '',
            finalAnswer: text,
            hasThinking: false,
            thinkingState: 'none'
        };
    }

    /**
     * *** 新增 (V4): 渲染流式消息（带思考过程）
     */
    renderStreamingMessage(bubble, thinkingContent, finalAnswer, thinkingState) {
        this.renderAssistantBubble(bubble, {
            content: finalAnswer,
            thinkingContent,
            thinkingState,
            showStreamingCursor: thinkingState === 'none' || Boolean(finalAnswer)
        });
    }

    /**
     * *** 新增 (V4): 渲染完整的消息（带思考过程）
     */
    renderCompleteMessageWithThinking(messageDiv, thinkingContent, finalAnswer) {
        // 移除原有的bubble
        const oldBubble = messageDiv.querySelector('.bubble');
        if (oldBubble) {
            oldBubble.remove();
        }

        // 创建新的bubble
        const bubble = document.createElement('div');
        bubble.className = 'bubble';

        this.renderAssistantBubble(bubble, {
            content: finalAnswer,
            thinkingContent,
            thinkingState: 'done',
            showStreamingCursor: false
        });

        // 添加到消息
        messageDiv.appendChild(bubble);

        // 添加复制按钮
        this.addCodeCopyButtons(bubble);
        this.addMessageActions(messageDiv, finalAnswer);

        this.scrollToBottom(true);
    }

    // ==========================================================
    // 4. 附件处理
    // ==========================================================

    // (handleFileAttachment, onFileSelected, renderPreviews, clearPendingFiles 保持不变)
    handleFileAttachment() {
        this.fileInput.click();
    }
    onFileSelected(e) {
        this.addPendingFiles(e?.target?.files || [], { source: 'picker' });
        if (this.fileInput) this.fileInput.value = '';
    }
    addPendingFiles(fileList, { source = 'picker' } = {}) {
        let acceptedCount = 0;
        const textExtensions = ['.txt', '.md', '.py', '.js', '.ts', '.tsx', '.jsx', '.html', '.htm', '.css',
            '.json', '.xml', '.yaml', '.yml', '.toml', '.c', '.cpp', '.h', '.hpp', '.java', '.kt', '.rs',
            '.go', '.rb', '.php', '.sh', '.bat', '.sql', '.csv', '.vue', '.log', '.ini', '.cfg', '.conf',
            '.r', '.lua', '.scss', '.less', '.dart', '.swift', '.tex', '.env'];
        const docExtensions = ['.docx', '.pptx', '.xlsx', '.xls', '.doc', '.ppt', '.pdf'];

        for (const file of Array.from(fileList || [])) {
            if (!file) continue;
            if (file.size > 10 * 1024 * 1024 || this.pendingFiles.reduce((size, item) => size + item.size, file.size) > 20 * 1024 * 1024) {
                notifyAIChat('单个附件不超过 10MB，全部附件不超过 20MB。', 'warning');
                continue;
            }
            if (this.pendingFiles.length >= 5) {
                notifyAIChat('一次最多上传 5 个文件。', 'error');
                break;
            }

            const ext = '.' + (file.name.split('.').pop() || '').toLowerCase();
            const isImage = file.type.startsWith('image/');
            const isText = textExtensions.includes(ext) || file.type.startsWith('text/') ||
                file.type === 'application/javascript' || file.type === 'application/json' ||
                file.type === 'application/xml' || file.type === 'image/svg+xml';
            const isDoc = docExtensions.includes(ext);

            if (isImage || isText || isDoc) {
                this.pendingFiles.push(file);
                acceptedCount += 1;
            } else {
                notifyAIChat(`不支持的文件类型：${file.name}`, 'warning');
            }
        }
        if (acceptedCount > 0) {
            this.renderPreviews();
            window.behaviorTracker?.log('ai_attachment_select', `${source === 'paste' ? '粘贴' : '选择'} ${acceptedCount} 个附件`, {
                accepted_count: acceptedCount,
                pending_count: this.pendingFiles.length,
                source,
            }, 'ai_chat');
            if (source === 'paste') {
                notifyAIChat(`已粘贴 ${acceptedCount} 个附件到待发送区`, 'success');
            }
        }
        this.updateSendButtonState();
        return acceptedCount;
    }
    renderPreviews() {
        this.onDraftChange?.();
        this.previewsBox.querySelectorAll('img[src^="blob:"]').forEach(img => URL.revokeObjectURL(img.src));
        this.previewsBox.innerHTML = '';
        this.pendingFiles.forEach((file, index) => {
            const item = document.createElement('div');
            item.className = 'preview-item';

            if (file.type.startsWith('image/')) {
                const img = document.createElement('img');
                img.src = URL.createObjectURL(file);
                img.alt = file.name || '待发送图片';
                img.title = '点击查看大图';
                item.appendChild(img);
            } else {
                // 非图片文件: 显示文件图标+文件名
                const fileDiv = document.createElement('div');
                fileDiv.className = 'preview-file-icon';
                fileDiv.innerHTML = `
                    <svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
                        <polyline points="14 2 14 8 20 8"/>
                        <line x1="16" y1="13" x2="8" y2="13"/>
                        <line x1="16" y1="17" x2="8" y2="17"/>
                    </svg>
                    <span class="preview-file-name"></span>
                `;
                fileDiv.querySelector('.preview-file-name').textContent = file.name;
                item.appendChild(fileDiv);
            }

            const removeBtn = document.createElement('button');
            removeBtn.className = 'lq-btn lq-btn--ghost lq-btn--sm remove-preview';
        removeBtn.dataset.lqComponent = 'button';
            removeBtn.type = 'button';
            removeBtn.setAttribute('aria-label', `移除 ${file.name}`);
            removeBtn.innerHTML = '&times;';
            removeBtn.onclick = () => {
                this.pendingFiles.splice(index, 1);
                this.renderPreviews();
                this.updateSendButtonState();
            };
            item.appendChild(removeBtn);
            this.previewsBox.appendChild(item);
        });
    }
    clearPendingFiles() {
        this.pendingFiles = [];
        this.renderPreviews();
        this.updateSendButtonState();
    }


    // ==========================================================
    // 5. *** 新增 (V3): 复制功能 ***
    // ==========================================================

    /**
     * 通用剪贴板写入函数
     * @param {string | Event} textOrEvent - 要复制的文本，或按钮的点击事件
     */
    copyToClipboard(textOrEvent) {
        let textToCopy;
        let btn;

        if (typeof textOrEvent === 'string') {
            textToCopy = textOrEvent;
        } else {
            btn = textOrEvent.currentTarget;
            textToCopy = btn.dataset.rawMarkdown;
        }

        navigator.clipboard.writeText(textToCopy).then(() => {
            // 如果是按钮点击，显示"已复制"
            if (btn) {
                const originalContent = btn.innerHTML;
                btn.innerHTML = this.iconCheck + ' 已复制';
                btn.classList.add('copied');
                setTimeout(() => {
                    btn.innerHTML = originalContent;
                    btn.classList.remove('copied');
                }, 2000);
            } else {
                // 如果是代码块复制 (没有传入事件)，使用 showMessage
                notifyAIChat('代码已复制', 'success');
            }
        }).catch(err => {
            console.error('复制失败: ', err);
            notifyAIChat('复制失败，请检查浏览器权限。', 'error');
        });
    }

    /**
     * (V3) 查找 bubble 内的所有 <pre> 块并添加复制按钮
     * @param {HTMLElement} bubble - 消息气泡元素
     */
    addCodeCopyButtons(bubble) {
        const pres = bubble.querySelectorAll('pre');
        pres.forEach(pre => {
            const btn = document.createElement('button');
            btn.className = 'lq-btn lq-btn--glass lq-btn--sm copy-code-btn';
        btn.dataset.lqComponent = 'button';
            btn.textContent = '复制';

            btn.addEventListener('click', (e) => {
                e.stopPropagation(); // 防止触发其他事件
                const codeToCopy = pre.querySelector('code')?.textContent || pre.textContent;
                this.copyToClipboard(codeToCopy);

                // (代码块按钮的“已复制”状态)
                btn.textContent = '已复制';
                btn.classList.add('copied');
                setTimeout(() => {
                    btn.textContent = '复制';
                    btn.classList.remove('copied');
                }, 2000);
            });
            pre.appendChild(btn);
        });
    }

    /**
     * (V3) 向消息 DOM 添加操作栏 (例如 "复制 Markdown")
     * @param {HTMLElement} messageDiv - 消息的顶层 .ai-chat-message 元素
     * @param {string} rawMarkdown - 要复制的原始 Markdown 文本
     */
    addMessageActions(messageDiv, rawMarkdown, options = {}) {
        const existingActions = messageDiv.querySelector('.message-actions');
        if (existingActions) {
            existingActions.remove();
        }

        const agentHandoff = options.agentHandoff || null;
        if (!rawMarkdown && !agentHandoff) {
            return;
        }

        const actionsDiv = document.createElement('div');
        actionsDiv.className = 'message-actions';

        if (rawMarkdown) {
            const copyBtn = document.createElement('button');
            copyBtn.className = 'lq-btn lq-btn--glass lq-btn--sm copy-btn';
        copyBtn.dataset.lqComponent = 'button';
            copyBtn.innerHTML = this.iconCopy + '<span>复制 Markdown</span>';
            copyBtn.dataset.rawMarkdown = rawMarkdown; // 存储原始文本

            copyBtn.addEventListener('click', this.copyToClipboard.bind(this));

            actionsDiv.appendChild(copyBtn);
        }
        // Agent is teacher-only; the chat never offers a handoff it cannot honour.
        if (agentHandoff && window.AI_WORKSPACE_WIDGET_CONFIG?.taskCenterEnabled) {
            const handoffBtn = document.createElement('button');
            handoffBtn.className = 'lq-btn lq-btn--soft lq-btn--sm copy-btn ai-agent-handoff-btn';
        handoffBtn.dataset.lqComponent = 'button';
            handoffBtn.type = 'button';
            handoffBtn.textContent = '转为 Agent 任务';
            handoffBtn.addEventListener('click', () => {
                window.dispatchEvent(new CustomEvent('lanshare:agent-handoff', {
                    detail: {
                        instruction: agentHandoff.instruction || rawMarkdown || '',
                        reason: agentHandoff.reason || '',
                    }
                }));
            });
            actionsDiv.appendChild(handoffBtn);
        }
        messageDiv.appendChild(actionsDiv);
    }
}

window.AIChatComponent = AIChatComponent;
