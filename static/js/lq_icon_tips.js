/**
 * Reusable delegated icon-button tooltip controller (default 500ms hover delay).
 * Reuses LQ createTooltip + getLayerSystem without creating a second layer stack
 * or attaching per-button MutationObservers.
 */
import { createTooltip } from './lq/tooltips.js';
import { getLayerSystem } from './lq/layer.js';

export function bindIconTooltips(root, { hoverDelay = 500, selector = '[data-lq-tip]' } = {}) {
    if (!root) {
        return { hide() {}, destroy() {} };
    }
    const doc = root.ownerDocument || document;
    const delay = Number.isFinite(hoverDelay) && hoverDelay >= 0 ? hoverDelay : 500;
    const system = getLayerSystem(doc);

    let tipEl = null;
    let handle = null;
    let activeTrigger = null;
    let showTimer = null;
    let hideTimer = null;
    let pointerDown = false;
    let disposed = false;

    const clearTimers = () => {
        if (showTimer !== null) {
            window.clearTimeout(showTimer);
            showTimer = null;
        }
        if (hideTimer !== null) {
            window.clearTimeout(hideTimer);
            hideTimer = null;
        }
    };

    const getTipText = (node) => {
        if (!node || !node.isConnected) return '';
        const explicit = String(node.getAttribute('data-lq-tip') || '').trim();
        if (explicit) return explicit;
        return String(node.getAttribute('aria-label') || '').trim();
    };

    const resolveTrigger = (target) => {
        if (!(target instanceof Element)) return null;
        const match = target.closest(selector);
        if (!match || !root.contains(match)) return null;
        if (match.hasAttribute('data-explain')) return null;
        // Strip competing native browser title tooltip once observed.
        if (match.hasAttribute('title')) {
            if (!match.getAttribute('data-lq-tip')) {
                match.setAttribute('data-lq-tip', match.getAttribute('title') || '');
            }
            match.removeAttribute('title');
        }
        return getTipText(match) ? match : null;
    };

    const hide = () => {
        clearTimers();
        const currentHandle = handle;
        handle = null;
        activeTrigger = null;
        if (currentHandle) {
            void system.close(currentHandle, 'programmatic');
        }
        if (tipEl) {
            tipEl.hidden = true;
            tipEl.remove();
        }
    };

    const show = (trigger) => {
        clearTimers();
        if (disposed || !trigger || !trigger.isConnected) return;
        const text = getTipText(trigger);
        if (!text) return;

        if (handle && activeTrigger === trigger && tipEl) {
            tipEl.textContent = text;
            return;
        }
        if (handle) {
            const prior = handle;
            handle = null;
            void system.close(prior, 'programmatic');
        }

        if (!tipEl) {
            tipEl = createTooltip({ text }, doc);
        } else {
            tipEl.textContent = text;
        }
        activeTrigger = trigger;
        const host = system.getPortalHost({ trigger });
        if (tipEl.parentNode !== host) {
            host.append(tipEl);
        }
        tipEl.hidden = false;
        const openedTrigger = trigger;
        handle = system.open(tipEl, {
            type: 'popover',
            modality: 'non-modal',
            trigger: openedTrigger,
            owner: openedTrigger,
            anchor: openedTrigger,
            placement: openedTrigger.getAttribute('data-lq-tip-placement') || 'top',
            initialFocus: false,
            returnFocus: false,
            onClose: () => {
                if (activeTrigger === openedTrigger) {
                    activeTrigger = null;
                    handle = null;
                }
                if (tipEl) {
                    tipEl.hidden = true;
                    tipEl.remove();
                }
            },
        });
    };

    const onPointerOver = (event) => {
        if (disposed || event.pointerType === 'touch') return;
        const trigger = resolveTrigger(event.target);
        if (!trigger) return;
        if (trigger === activeTrigger && (showTimer !== null || handle)) return;
        clearTimers();
        activeTrigger = trigger;
        showTimer = window.setTimeout(() => {
            showTimer = null;
            if (!disposed && activeTrigger === trigger && !pointerDown && trigger.isConnected) {
                show(trigger);
            }
        }, delay);
    };

    const onPointerOut = (event) => {
        const trigger = resolveTrigger(event.target);
        if (!trigger) return;
        const related = event.relatedTarget;
        if (related instanceof Node && trigger.contains(related)) return;
        if (activeTrigger === trigger) {
            clearTimers();
            hideTimer = window.setTimeout(() => {
                hideTimer = null;
                if (activeTrigger === trigger) hide();
            }, 60);
        }
    };

    const onPointerDown = () => {
        pointerDown = true;
        hide();
    };

    const onPointerUp = () => {
        pointerDown = false;
    };

    const onClick = () => {
        hide();
    };

    const onFocusIn = (event) => {
        if (disposed || pointerDown) return;
        const trigger = resolveTrigger(event.target);
        if (!trigger) return;
        if (typeof trigger.matches === 'function' && trigger.matches(':focus-visible')) {
            show(trigger);
        }
    };

    const onFocusOut = (event) => {
        const trigger = resolveTrigger(event.target);
        if (trigger && activeTrigger === trigger) {
            hide();
        }
    };

    root.addEventListener('pointerover', onPointerOver);
    root.addEventListener('pointerout', onPointerOut);
    root.addEventListener('pointerdown', onPointerDown, true);
    doc.addEventListener('pointerup', onPointerUp, true);
    doc.addEventListener('pointercancel', onPointerUp, true);
    root.addEventListener('click', onClick, true);
    root.addEventListener('focusin', onFocusIn);
    root.addEventListener('focusout', onFocusOut);

    return {
        hide,
        destroy() {
            if (disposed) return;
            disposed = true;
            hide();
            root.removeEventListener('pointerover', onPointerOver);
            root.removeEventListener('pointerout', onPointerOut);
            root.removeEventListener('pointerdown', onPointerDown, true);
            doc.removeEventListener('pointerup', onPointerUp, true);
            doc.removeEventListener('pointercancel', onPointerUp, true);
            root.removeEventListener('click', onClick, true);
            root.removeEventListener('focusin', onFocusIn);
            root.removeEventListener('focusout', onFocusOut);
            tipEl = null;
        },
    };
}
