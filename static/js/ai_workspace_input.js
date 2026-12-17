// Shared composer input helpers for the AI floating window (Chat + Agent):
// IME-safe Enter/Shift+Enter policy, clipboard file/text extraction, and the
// shared LQ shortcut-switcher menu.
import { createMenu, bindMenu } from './lq/menus.js';

export const SEND_SHORTCUT_MODES = Object.freeze({
    enter: Object.freeze({
        id: 'enter',
        label: 'Enter 发送，Shift+Enter 换行',
        enterKeyHint: 'send',
        triggerTip: '发送快捷键设置：Enter 发送，Shift+Enter 换行',
        sendTip: '发送（Enter 发送，Shift+Enter 换行）',
        agentSendTip: '加入队列 · Enter 发送，Shift+Enter 换行',
        toast: '已切换：Enter 发送，Shift+Enter 换行',
    }),
    shift_enter: Object.freeze({
        id: 'shift_enter',
        label: 'Shift+Enter 发送，Enter 换行',
        enterKeyHint: 'enter',
        triggerTip: '发送快捷键设置：Shift+Enter 发送，Enter 换行',
        sendTip: '发送（Shift+Enter 发送，Enter 换行）',
        agentSendTip: '加入队列 · Shift+Enter 发送，Enter 换行',
        toast: '已切换：Shift+Enter 发送，Enter 换行',
    }),
});

export function normalizeSendShortcut(value) {
    return value === 'shift_enter' ? 'shift_enter' : 'enter';
}

export function sendShortcutMeta(value) {
    return SEND_SHORTCUT_MODES[normalizeSendShortcut(value)];
}

/**
 * Resolve Enter/Shift+Enter action with full IME safety (including Safari's
 * inverted compositionend -> keydown timing window).
 * Returns 'send' | 'newline' | null.
 */
export function resolveComposerEnterAction(event, sendShortcut = 'enter', imeState = {}) {
    if (!event || event.defaultPrevented || event.key !== 'Enter') return null;
    if (event.ctrlKey || event.metaKey || event.altKey) return null;
    if (event.isComposing || event.keyCode === 229 || imeState.composing) return null;
    const endAt = imeState.lastCompositionEndAt;
    if (typeof endAt === 'number' && typeof event.timeStamp === 'number' && Math.abs(event.timeStamp - endAt) < 50) {
        return null;
    }
    const mode = normalizeSendShortcut(sendShortcut);
    if (mode === 'shift_enter') return event.shiftKey ? 'send' : 'newline';
    return event.shiftKey ? 'newline' : 'send';
}

const MIME_EXT_MAP = Object.freeze({
    'image/png': 'png',
    'image/jpeg': 'jpg',
    'image/jpg': 'jpg',
    'image/gif': 'gif',
    'image/webp': 'webp',
    'image/bmp': 'bmp',
    'image/svg+xml': 'svg',
    'text/plain': 'txt',
});

export function normalizeClipboardFile(file, sequence = 0) {
    if (!(file instanceof File)) return null;
    const mime = String(file.type || '').toLowerCase();
    const rawName = String(file.name || '').trim();
    const isGenericImage = /^image\.(png|jpe?g|webp|gif|bmp)$/i.test(rawName);
    const hasExtension = /\.[a-zA-Z0-9]{1,8}$/.test(rawName);
    if (rawName && hasExtension && !isGenericImage) return file;

    const ext = MIME_EXT_MAP[mime] || (rawName.includes('.') ? rawName.split('.').pop().toLowerCase() : '');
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

export function extractClipboardFiles(clipboardData) {
    if (!clipboardData) return [];
    const seen = new Set();
    const result = [];
    const add = (file) => {
        if (!file) return;
        const key = `${file.name}:${file.size}:${file.type}:${file.lastModified}`;
        if (seen.has(key)) return;
        seen.add(key);
        const normalized = normalizeClipboardFile(file, result.length);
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

export function insertTextAtCaret(textarea, text) {
    if (!textarea || !text) return false;
    const start = typeof textarea.selectionStart === 'number' ? textarea.selectionStart : textarea.value.length;
    const end = typeof textarea.selectionEnd === 'number' ? textarea.selectionEnd : textarea.value.length;
    textarea.focus({ preventScroll: true });
    if (typeof textarea.setRangeText === 'function') {
        textarea.setRangeText(text, start, end, 'end');
    } else {
        textarea.value = `${textarea.value.slice(0, start)}${text}${textarea.value.slice(end)}`;
        const caret = start + text.length;
        textarea.setSelectionRange?.(caret, caret);
    }
    textarea.dispatchEvent(new Event('input', { bubbles: true }));
    return true;
}

export function isEditableElement(node) {
    if (!(node instanceof HTMLElement)) return false;
    return Boolean(node.closest('input, textarea, select, [contenteditable="true"], [contenteditable=""]'));
}

export function isBlockingOverlayOpen(ownContainer, doc = document) {
    return [...doc.querySelectorAll('[aria-modal="true"], dialog[open]')].some((node) => (
        node !== ownContainer
        && node.getClientRects().length > 0
        && getComputedStyle(node).visibility !== 'hidden'
    ));
}

export function setButtonHint(button, text) {
    if (!button || !text) return;
    button.dataset.tip = text;
    if (button.hasAttribute('title')) button.title = text;
}

export function bindSendShortcutMenu({ trigger, getMode, onSelect, menuId }) {
    if (!trigger) return { sync() {}, close() {}, destroy() {} };
    const doc = trigger.ownerDocument;
    const menu = createMenu({
        id: menuId,
        label: '发送快捷键设置',
        items: [
            { id: 'enter', label: SEND_SHORTCUT_MODES.enter.label, icon: 'check' },
            { id: 'shift_enter', label: SEND_SHORTCUT_MODES.shift_enter.label, icon: 'check' },
        ],
    }, doc);
    menu.dataset.aiShortcutMenu = '';
    const binding = bindMenu(trigger, menu, {
        placement: 'top-end',
        onAction(id) {
            onSelect?.(normalizeSendShortcut(id));
        },
    });
    function sync(mode = getMode?.()) {
        const current = normalizeSendShortcut(mode);
        const meta = sendShortcutMeta(current);
        setButtonHint(trigger, meta.triggerTip);
        trigger.setAttribute('aria-label', meta.triggerTip);
        menu.querySelectorAll('[data-lq-menu-item]').forEach((item) => {
            const selected = item.dataset.lqMenuItem === current;
            if (selected) item.setAttribute('aria-current', 'true');
            else item.removeAttribute('aria-current');
        });
    }
    sync();
    return {
        sync,
        close(reason = 'programmatic') {
            if (binding.handle?.state === 'closing' && binding.handle.closeReason === 'action') {
                return Promise.resolve(true);
            }
            return binding.close(reason);
        },
        destroy() { binding.destroy(); menu.remove(); },
    };
}
