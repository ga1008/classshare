/**
 * Reusable 1:1 pointer-tracked horizontal splitter between a chat message stream
 * and an embedded bottom composer. Supports mouse & touch dragging, double-click
 * reset, keyboard ArrowUp/ArrowDown/Home adjustment, and localStorage persistence.
 */

const DEFAULT_STORAGE_KEY = 'lanshare:chat-composer-height';

function readStoredHeight(storageKey) {
    if (!storageKey) return null;
    try {
        const raw = window.localStorage.getItem(storageKey);
        if (!raw) return null;
        const parsed = Number.parseFloat(raw);
        return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
    } catch {
        return null;
    }
}

function writeStoredHeight(storageKey, value) {
    if (!storageKey) return;
    try {
        if (value == null) window.localStorage.removeItem(storageKey);
        else window.localStorage.setItem(storageKey, String(Math.round(value)));
    } catch {
        // Ignore storage quota / privacy mode failures.
    }
}

export function bindChatComposerSplitter({
    stageEl,
    splitterEl,
    composerEl,
    storageKey = DEFAULT_STORAGE_KEY,
    minHeight = 112,
    maxRatio = 0.58,
    maxAbsoluteHeight = 440,
    minMessagesHeight = 140,
} = {}) {
    if (!stageEl || !splitterEl || !composerEl) {
        return { reset() {}, destroy() {} };
    }

    let dragging = false;
    let activePointerId = null;
    let startY = 0;
    let startHeight = 0;
    let currentHeight = null;

    const getBounds = () => {
        const stageHeight = stageEl.getBoundingClientRect().height || 560;
        const topbarEl = stageEl.querySelector('.lq-chat-stage__topbar');
        const topbarHeight = topbarEl ? topbarEl.getBoundingClientRect().height : 56;
        const available = Math.max(minHeight, stageHeight - topbarHeight - minMessagesHeight);
        const maxH = Math.max(minHeight, Math.min(Math.round(stageHeight * maxRatio), maxAbsoluteHeight, available));
        return { min: minHeight, max: maxH };
    };

    const syncAria = (heightPx) => {
        const { min, max } = getBounds();
        splitterEl.setAttribute('aria-valuemin', String(Math.round(min)));
        splitterEl.setAttribute('aria-valuemax', String(Math.round(max)));
        const val = heightPx != null ? heightPx : composerEl.getBoundingClientRect().height;
        splitterEl.setAttribute('aria-valuenow', String(Math.round(val)));
    };

    const applyHeight = (targetHeight, { persist = false } = {}) => {
        const { min, max } = getBounds();
        const clamped = Math.max(min, Math.min(max, Math.round(targetHeight)));
        currentHeight = clamped;
        composerEl.style.height = `${clamped}px`;
        syncAria(clamped);
        if (persist) writeStoredHeight(storageKey, clamped);
    };

    const reset = () => {
        currentHeight = null;
        composerEl.style.height = '';
        writeStoredHeight(storageKey, null);
        syncAria(null);
    };

    const finishDrag = () => {
        if (!dragging) return;
        dragging = false;
        if (activePointerId !== null && splitterEl.hasPointerCapture?.(activePointerId)) {
            try { splitterEl.releasePointerCapture(activePointerId); } catch {}
        }
        activePointerId = null;
        splitterEl.classList.remove('is-dragging');
        document.body.style.cursor = '';
        document.body.style.userSelect = '';
        if (currentHeight != null) {
            writeStoredHeight(storageKey, currentHeight);
        }
    };

    const onPointerDown = (event) => {
        if (event.button !== 0 && event.pointerType === 'mouse') return;
        event.preventDefault();
        dragging = true;
        activePointerId = event.pointerId;
        startY = event.clientY;
        startHeight = composerEl.getBoundingClientRect().height;
        splitterEl.classList.add('is-dragging');
        document.body.style.cursor = 'row-resize';
        document.body.style.userSelect = 'none';
        try { splitterEl.setPointerCapture(event.pointerId); } catch {}
    };

    const onPointerMove = (event) => {
        if (!dragging) return;
        if (activePointerId !== null && event.pointerId !== activePointerId) return;
        const deltaY = startY - event.clientY;
        applyHeight(startHeight + deltaY, { persist: false });
    };

    const onPointerUp = (event) => {
        if (activePointerId !== null && event.pointerId !== activePointerId) return;
        finishDrag();
    };

    const onDoubleClick = () => {
        reset();
    };

    const onKeyDown = (event) => {
        const step = event.shiftKey ? 48 : 24;
        const current = currentHeight ?? composerEl.getBoundingClientRect().height;
        if (event.key === 'ArrowUp') {
            event.preventDefault();
            applyHeight(current + step, { persist: true });
        } else if (event.key === 'ArrowDown') {
            event.preventDefault();
            applyHeight(current - step, { persist: true });
        } else if (event.key === 'PageUp') {
            event.preventDefault();
            applyHeight(current + 72, { persist: true });
        } else if (event.key === 'PageDown') {
            event.preventDefault();
            applyHeight(current - 72, { persist: true });
        } else if (event.key === 'Home') {
            event.preventDefault();
            reset();
        }
    };

    const onWindowResize = () => {
        if (currentHeight != null) {
            applyHeight(currentHeight, { persist: false });
        } else {
            syncAria(null);
        }
    };

    splitterEl.addEventListener('pointerdown', onPointerDown);
    splitterEl.addEventListener('pointermove', onPointerMove);
    splitterEl.addEventListener('pointerup', onPointerUp);
    splitterEl.addEventListener('pointercancel', onPointerUp);
    splitterEl.addEventListener('lostpointercapture', finishDrag);
    splitterEl.addEventListener('dblclick', onDoubleClick);
    splitterEl.addEventListener('keydown', onKeyDown);
    window.addEventListener('resize', onWindowResize);

    // Restore saved height cleanly once laid out
    const saved = readStoredHeight(storageKey);
    if (saved != null) {
        window.requestAnimationFrame(() => applyHeight(saved, { persist: false }));
    } else {
        window.requestAnimationFrame(() => syncAria(null));
    }

    return {
        reset,
        destroy() {
            finishDrag();
            splitterEl.removeEventListener('pointerdown', onPointerDown);
            splitterEl.removeEventListener('pointermove', onPointerMove);
            splitterEl.removeEventListener('pointerup', onPointerUp);
            splitterEl.removeEventListener('pointercancel', onPointerUp);
            splitterEl.removeEventListener('lostpointercapture', finishDrag);
            splitterEl.removeEventListener('dblclick', onDoubleClick);
            splitterEl.removeEventListener('keydown', onKeyDown);
            window.removeEventListener('resize', onWindowResize);
        },
    };
}
