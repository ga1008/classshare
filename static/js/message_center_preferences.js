import { apiFetch } from './api.js';
import { createComponent } from './lq/components.js';
import { nativeSelect, switchControl } from './lq/forms.js';
import { createIcon } from './lq/icons.js';
import { getLQ } from './lq/index.js';

const methods = [
    { value: 'auto', label: '系统默认' },
    { value: 'silent', label: '仅显示未读数' },
    { value: 'normal', label: '提醒 · 震动 1 次' },
    { value: 'strong', label: '强提醒 · 震动 3 次' },
    { value: 'email', label: '震动 3 次并发邮件' },
];

function part(tag, name, text = '') {
    const node = document.createElement(tag);
    node.className = 'mc-notify-settings__' + name;
    node.textContent = text;
    return node;
}

let open = false;

export async function openNotificationSettings({ initialGroup = '', focusEventKey = '' } = {}) {
    if (open) return;
    open = true;
    const reset = () => { open = false; };
    try {
        const dialogs = await getLQ().load('dialogs');
        const body = part('div', 'body');
        const footer = part('div', 'actions');
        const status = part('span', 'status', '正在读取设置…');
        status.setAttribute('role', 'status');
        const done = createComponent('button', { label: '完成', variant: 'prominent', size: 'sm',
            attrs: { 'data-lq-dialog-close': '' } });
        footer.append(status, done);
        const request = new AbortController();
        let saving = 0;
        let emailHint = '';
        const errors = new Set();
        const close = () => { request.abort(); reset(); };
        dialogs.openDialog({ title: '通知设置', body, footer, size: 'md' }, {
            beforeClose: () => !saving, onClose: close, onDestroy: close,
        });

        function report(mode) {
            done.disabled = saving > 0;
            status.textContent = saving ? '正在保存…' : errors.size ? '部分设置未保存，请重试' : '已保存';
            if (!saving && !errors.size && ['normal', 'strong', 'email'].includes(mode)) {
                const icon = part('span', 'preview');
                icon.classList.add('lq-bell-float__icon');
                icon.dataset.previewMode = mode === 'normal' ? 'normal' : 'strong';
                icon.title = '仅预览铃铛效果，不发送消息或邮件';
                icon.append(createIcon('bell'));
                status.prepend(icon);
            }
        }

        function createRow(event) {
            const row = part('div', 'row');
            row.dataset.eventKey = String(event.key || '');
            const id = 'mc-pref-' + event.key.replace(/[^a-z0-9]+/gi, '-');
            const toggle = switchControl({ id, label: event.label, name: event.key, checked: event.enabled,
                help: event.help || '', size: 'sm' });
            const field = nativeSelect({ id: id + '-mode', label: event.label + '的提醒方式', size: 'sm',
                options: methods, value: event.mode || 'auto' });
            field.querySelector('label').classList.add('sr-only');
            const input = toggle.querySelector('input');
            const select = field.querySelector('select');
            const hint = part('p', 'help', emailHint);
            const retry = createComponent('button', { label: '重试保存', variant: 'soft', size: 'sm' });
            const error = part('div', 'error');
            const reason = part('span', 'reason');
            error.append(reason, retry);
            error.hidden = true;
            function sync(busy) {
                input.disabled = busy;
                select.disabled = busy || !input.checked;
                field.hidden = !input.checked;
                hint.hidden = !input.checked || select.value !== 'email';
                row.dataset.enabled = String(input.checked);
            }
            async function save() {
                if (input.disabled) return;
                saving++;
                error.hidden = true;
                sync(true);
                report();
                try {
                    await apiFetch('/api/message-center/preferences', { method: 'PUT', silent: true, timeoutMs: 15000,
                        body: { event_key: event.key, enabled: input.checked, mode: select.value } });
                    errors.delete(event.key);
                } catch (err) {
                    errors.add(event.key);
                    reason.textContent = err.message || '保存失败';
                    error.hidden = false;
                } finally {
                    saving--;
                    sync(false);
                    report(input.checked && select.value);
                }
            }
            input.addEventListener('change', save);
            select.addEventListener('change', save);
            retry.addEventListener('click', save);
            row.append(toggle, field, hint, error);
            sync(false);
            return row;
        }

        async function load() {
            body.replaceChildren();
            status.textContent = '正在读取设置…';
            try {
                const data = await apiFetch('/api/message-center/preferences', { silent: true, timeoutMs: 15000, signal: request.signal });
                if (request.signal.aborted) return;
                emailHint = data.email_hint || '邮件提醒需要有效的收件邮箱和发信通道。';
                const nav = part('div', 'groups');
                nav.setAttribute('role', 'group');
                nav.setAttribute('aria-label', '通知类别');
                const content = part('div', 'content');
                const groups = data.groups.map((group, i) => {
                    const chip = createComponent('chip', { label: group.label, kind: 'filter', size: 'sm', pressed: i === 0 });
                    const section = part('section', 'group');
                    section.setAttribute('aria-label', group.label);
                    section.hidden = i !== 0;
                    const show = () => {
                        if (!section.childElementCount) section.append(...group.events.map(createRow));
                        for (const entry of groups) {
                            entry.chip.setAttribute('aria-pressed', String(entry.chip === chip));
                            entry.section.hidden = entry.chip !== chip;
                        }
                    };
                    chip.addEventListener('click', show);
                    nav.append(chip);
                    content.append(section);
                    return { group, section, chip, show };
                });
                const normalizedFocusKey = String(focusEventKey || '').trim();
                const normalizedInitialGroup = String(initialGroup || '').trim();
                const targetEntry = groups.find((entry) =>
                    (normalizedFocusKey && Array.isArray(entry.group.events) && entry.group.events.some((ev) => ev.key === normalizedFocusKey))
                    || (normalizedInitialGroup && (entry.group.key === normalizedInitialGroup || entry.group.label === normalizedInitialGroup))
                ) || groups[0];
                targetEntry?.show();
                body.append(nav, part('p', 'help', '开启后站内收信。关闭只影响新通知，私信和聊天记录仍保留。'),
                    content, part('p', 'help', '系统默认沿用原提醒和邮件规则。会话免打扰会关闭聊天弹窗。开启减少动态效果时，铃铛不震动。'));
                if (normalizedFocusKey && targetEntry) {
                    const targetRow = Array.from(targetEntry.section.querySelectorAll('.mc-notify-settings__row'))
                        .find((el) => el.dataset.eventKey === normalizedFocusKey);
                    if (targetRow) {
                        targetRow.classList.add('is-focused');
                        window.requestAnimationFrame(() => {
                            targetRow.scrollIntoView({ block: 'center', behavior: 'smooth' });
                            targetRow.querySelector('input')?.focus?.({ preventScroll: true });
                        });
                    }
                }
                status.textContent = '更改自动保存';
            } catch (err) {
                if (request.signal.aborted) return;
                status.textContent = '未能读取设置';
                const retry = createComponent('button', { label: '重新加载', variant: 'soft' });
                retry.addEventListener('click', load);
                body.replaceChildren(part('p', 'help', err.message || '加载失败'), retry);
            }
        }
        await load();
    } catch (error) {
        reset();
        throw error;
    }
}
