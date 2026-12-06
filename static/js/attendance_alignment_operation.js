import { createComponent } from './lq/components.js';
import { openDialog } from './lq/dialogs.js';
import { getLayerSystem } from './lq/layer.js';

export function openAlignmentOperation({ title, trigger, parentLayer }) {
    const body = document.createElement('div');
    body.className = 'la-alignment-operation-body';
    body.setAttribute('aria-live', 'polite');
    body.setAttribute('aria-busy', 'true');
    body.append(createComponent('progress', { label: title }));
    const footer = document.createElement('div');
    let pending = true, next;
    const handle = openDialog({ title, body, footer, size:'sm', closeButton:false }, {
        trigger, parentLayer, closeOnOutside:false, beforeClose:() => !pending,
        onClose:() => next?.()
    });
    handle.root.classList.add('la-alignment-operation');
    return {
        showResult({ title: heading, message, label = '完成', failed = false, onDismiss }) {
            if (!handle.root.isConnected || !pending) return;
            next = onDismiss; pending = false;
            handle.root.querySelector('.lq-dialog__head h2').textContent = heading;
            const result = document.createElement('p');
            result.setAttribute('role', failed ? 'alert' : 'status');
            result.textContent = message;
            body.setAttribute('aria-busy', 'false');
            body.replaceChildren(result);
            const button = createComponent('button', { label, variant:'prominent', size:'sm' });
            button.addEventListener('click', () => getLayerSystem(document).close(handle, 'acknowledged'));
            footer.append(button);
            button.focus({preventScroll:true});
        },
        async close() {
            pending = false;
            await getLayerSystem(document).close(handle, 'loaded');
        }
    };
}
