import { apiFetch } from './api.js';
import { componentMarkup } from './lq/components.js';
import { createDialog, openDialog, confirm } from './lq/dialogs.js';
import { escapeHtml as h } from './lq/html.js';

const button = (label, action, variant = 'glass', options = {}) =>
    componentMarkup('button', { label, variant, attrs: { 'data-order-action': action }, ...options });
const chip = (label, tone = 'neutral') => componentMarkup('chip', { kind: 'status', label, tone, size: 'sm' });
const startOf = iso => iso.slice(0, 10);
const timeOf = iso => iso.slice(11);
const dayLabel = iso => startOf(iso).replaceAll('-', '/');
const spanLabel = ([a, b], day) => {
    const stamp = iso => startOf(iso) === day ? timeOf(iso) : dayLabel(iso) + ' ' + timeOf(iso);
    return a === b ? stamp(a) : stamp(a) + ' – ' + (startOf(a) === startOf(b) ? timeOf(b) : stamp(b));
};
const elapsed = n => n < 60 ? n + ' 分钟' : Math.floor(n / 60) + ' 小时' + (n % 60 ? ' ' + n % 60 + ' 分钟' : '');
const duration = ([a, b]) => a === b ? elapsed(a) : elapsed(a) + ' 至 ' + elapsed(b);
const byNumber = data => new Map(data.groups.filter(g => g.number).map(g => [g.number, g]));
const phaseText = data => data.readonly ? '方案只读' : data.phase === 'idle' ? '未开始'
    : data.phase === 'finished' ? '已结束' : data.assigned === data.count ? '已抽齐' : '抽签中';

function studentNotice(data) {
    if (data.phase === 'idle') return data.readonly ? '此方案没有排序记录。' : '老师开始排序后，组长可在这里抽签。没有组长时，任一成员都可以代表本组。';
    const mine = data.groups.find(g => g.id === data.my_group);
    if (!mine) return data.my_group ? '本组未列入本轮排序，请联系老师。' : '你尚未加入这个方案的小组，可查看排序结果。';
    if (mine.number) {
        const slot = data.slots[mine.number - 1];
        const day = startOf(data.plan.start);
        return `<strong>${h(mine.name)} · 第 ${mine.number} 位</strong>
            <span>预计开始 ${spanLabel(slot.start, day)}</span><span>预计结束 ${spanLabel(slot.end, day)}</span>`;
    }
    if (data.readonly) return '方案已归档或过期，本组未抽签。';
    if (data.needs_leader) return '请由组长代表本组抽签。抽签后，这里会显示本组序号和时间。';
    return `<span>${h(mine.name)} · 每组只能抽一次</span>
        ${data.can_join ? button('点击加入随机排序', 'join', 'prominent', { icon: 'shuffle' }) : ''}`;
}

function teacherActions(data) {
    const download = data.assigned && data.assigned === data.count ? button('导出排期', 'download') : '';
    if (data.readonly) return download;
    if (data.phase === 'idle') return button('开始排序', 'setup', 'prominent', { disabled: !data.count });
    const open = data.phase === 'open';
    return `<div class="go-actions">
        ${open ? button('自动排序', 'auto', 'soft', { disabled: data.assigned === data.count, icon: 'shuffle' })
            + button('结束排序', 'finish', 'prominent') : ''}
        ${button('调整时间', 'setup') + download + button('清空排序', 'clear', 'ghost')}
    </div>`;
}

// Share only the public running order, never the contacts in the teacher roster.
function downloadSchedule(data) {
    const groups = byNumber(data);
    const rows = [['序号', '小组', '最早开始（北京时间）', '最晚开始', '最早结束', '最晚结束']];
    data.slots.forEach((slot, i) => {
        const group = groups.get(i + 1);
        rows.push([i + 1, group.name + (group.absent ? '（已空组）' : ''),
            ...[...slot.start, ...slot.end].map(t => t.replace('T', ' '))]);
    });
    const cell = value => {
        const text = String(value).replace(/[\r\n\t]/g, ' ').replaceAll('"', '""');
        return '"' + (/^\s*[=+@-]/.test(text) ? "'" : '') + text + '"';
    };
    const csv = rows.map(row => row.map(cell).join(',')).join('\r\n');
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob(['\uFEFF', csv], { type: 'text/csv;charset=utf-8' }));
    link.download = '答辩排期-' + startOf(data.plan.start) + '.csv';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
}

function orderList(data) {
    const assigned = byNumber(data);
    const day = startOf(data.plan.start);
    const rows = data.slots.map((slot, i) => {
        const g = assigned.get(i + 1);
        const mine = g && g.id === data.my_group;
        return `<tr${mine ? ' class="go-mine" aria-current="true"' : ''}>
            <th scope="row">${i + 1}</th>
            <td>${g ? h(g.name) : '<span class="go-sub">待抽取</span>'} ${mine ? chip('本组', 'info') : ''}${g?.absent ? chip('已空组', 'warning') : ''}</td>
            <td data-title="预计开始">${spanLabel(slot.start, day)}</td>
            <td data-title="预计结束">${spanLabel(slot.end, day)}</td></tr>`;
    }).join('');
    const waiting = data.groups.filter(g => !g.number).map(g => h(g.name)).join('、');
    const p = data.plan;
    return `<div class="go-stack">
        <div class="go-top"><strong>答辩安排 · ${dayLabel(p.start)}</strong>
            <span>预计共 ${duration(data.minutes)}</span></div>
        <div class="go-sub">北京时间 ${timeOf(p.start)} 起 · 每组 ${p.min}–${p.max} 分钟 · 组间休息 ${p.gap} 分钟
            ${p.breaks.map(b => `<span> · 休息 ${spanLabel([b.start, b.end], day)}</span>`).join('')}</div>
        ${p.breaks.length ? '<p class="go-sub">下表列出最早和最晚时刻，休息期间不安排答辩。</p>' : ''}
        <table aria-label="分组答辩顺序与预估时间"><thead><tr><th scope="col">序号</th><th scope="col">小组</th>
            <th scope="col">预计开始</th><th scope="col">预计结束</th></tr></thead><tbody>${rows}</tbody></table>
        ${waiting ? `<p class="go-sub">待抽签 · ${waiting}</p>` : ''}
        ${data.excluded.length ? `<p>开签后新增的小组未纳入本轮 · ${data.excluded.map(name => h(name)).join('、')}</p>` : ''}
        ${data.groups.some(g => g.absent) ? '<p>已空组仍保留本轮时段。请核对成员，如需更换参与小组，请清空后重新开始。</p>' : ''}
        <p class="go-sub">时间范围按最短和最长用时估算。请按最早开始时间提前到场。</p>
    </div>`;
}

function overview(data) {
    const started = data.phase !== 'idle';
    const progress = started ? `已排 ${data.assigned} / ${data.count} 组` : `${data.count} 个小组可参与`;
    return `<div class="go-top">
            <div class="go-actions"><strong>${h(data.name)}</strong>${chip(phaseText(data), started ? 'info' : 'neutral')}</div>
            <div class="go-actions"><span>${progress}</span>${button('刷新', 'refresh', 'ghost', { icon: 'refresh-cw', size: 'sm' })}</div>
        </div>
        <section class="lq-surface go-highlight" data-lq-component="surface" data-lq-surface="embedded">
            ${data.readonly ? '分组方案已归档或过期，只能查看已有结果。' : ''}
            ${data.teacher ? teacherActions(data) : studentNotice(data)}
            ${data.teacher && !data.readonly && !started ? `<p>${data.count
                ? '先设置答辩时间，再开放抽签。只有开始时已有成员的小组参与。'
                : '暂时没有可参与的小组。请先分配成员，再返回排序。'}</p>` : ''}
            ${data.teacher && !data.readonly && data.phase === 'open' ? '<p class="go-sub">自动排序只补齐未抽签的小组，已抽到的序号保持不变。</p>' : ''}
        </section>
        ${started ? orderList(data) : ''}`;
}

function input(label, name, type, value, attrs = '') {
    return `<label class="go-field"><span>${label}</span><input class="lq-input" data-lq-component="input"
        type="${type}" name="${name}" required autocomplete="off" value="${h(String(value ?? ''))}" ${attrs}></label>`;
}

function breakRow(b) {
    return `<div class="go-break">
        ${input('休息开始', 'break_start', 'datetime-local', b.start, 'step="60"')}
        ${input('休息结束', 'break_end', 'datetime-local', b.end, 'step="60"')}
        ${button('移除', 'remove', 'ghost')}</div>`;
}

function setup(data, p) {
    const edit = Boolean(data.plan);
    return `<form class="go-stack" autocomplete="off">
        <div class="go-top"><strong>${h(data.name)} · ${data.count} 组</strong>${chip('北京时间')}</div>
        <div class="go-grid">
            ${input('答辩日期', 'date', 'date', startOf(p.start), 'min="2000-01-01" max="2099-12-31"')}
            ${input('开始时间', 'time', 'time', timeOf(p.start), 'step="60"')}
        </div>
        <div class="go-grid go-lengths">
            ${input('每组最短（分钟）', 'min', 'number', p.min, 'min="1" max="1439" inputmode="numeric"')}
            ${input('每组最长（分钟）', 'max', 'number', p.max, 'min="2" max="1440" inputmode="numeric"')}
            ${input('组间休息（分钟）', 'gap', 'number', p.gap, 'min="0" max="1440" inputmode="numeric"')}
        </div>
        <div class="go-stack"><div class="go-top"><strong>中途休息</strong>${button('添加休息时段', 'add', 'soft')}</div>
            <div class="go-stack" data-breaks>${p.breaks.map(breakRow).join('')}</div>
            <p class="go-sub">可添加午休或跨天间隔。答辩会整组顺延，组间休息与中途休息重合时只算一次。</p>
        </div>
        <div class="lq-surface go-highlight" data-lq-component="surface" data-lq-surface="embedded">
            <output data-preview aria-live="polite"></output>
            <p class="go-sub">${edit ? '只更新时间，已抽取的序号保持不变。' : '确认后立即开放抽签，答辩日期和时间仅用于排期。'}</p>
        </div>
        <div class="go-actions go-end">${button('取消', 'cancel', 'ghost')}
            ${button(edit ? '保存时间' : '确认开始', 'save', 'prominent', { type: 'submit' })}</div>
    </form>`;
}

function formValues(form) {
    const field = name => form.elements.namedItem(name).value;
    return { start: field('date') + 'T' + field('time'), min: field('min'), max: field('max'), gap: field('gap'),
        breaks: Array.from(form.querySelectorAll('.go-break'), row => ({
            start: row.querySelector('[name=break_start]').value, end: row.querySelector('[name=break_end]').value,
        })) };
}

function validPlan(form, report = false) {
    const values = formValues(form);
    const plan = { ...values, min: Number(values.min), max: Number(values.max), gap: Number(values.gap) };
    const max = form.elements.namedItem('max');
    max.setCustomValidity(values.max && plan.max <= plan.min ? '最长用时须大于最短用时' : '');
    const ends = form.querySelectorAll('[name=break_end]');
    plan.breaks.forEach((b, index) => {
        const overlap = plan.breaks.slice(0, index).some(other => b.start < other.end && b.end > other.start);
        ends[index].setCustomValidity(!b.end ? '' : b.end <= b.start ? '结束时间须晚于开始时间'
            : b.end <= plan.start ? '此时段早于答辩开始时间' : overlap ? '休息时段重叠，请调整或合并' : '');
    });
    return (report ? form.reportValidity() : form.checkValidity()) ? plan : null;
}

export function openGroupOrder(trigger, schemeId) {
    const url = '/api/collaboration/schemes/' + encodeURIComponent(schemeId) + '/order';
    const body = document.createElement('div');
    body.className = 'group-order go-stack';
    body.innerHTML = `<div role="status" tabindex="-1">正在载入排序…</div><div class="go-stack" data-view></div>
        <div role="alert" tabindex="-1" hidden></div>`;
    const view = body.querySelector('[data-view]');
    const status = body.querySelector('[role=status]');
    const error = body.querySelector('[role=alert]');
    const root = createDialog({ title: '分组排序', size: 'lg', body });
    const controller = new AbortController();
    const signal = controller.signal;
    const request = options => apiFetch(url, { signal, timeoutMs: 15000, silent: true, ...options });
    let data, form, draftKey, timer, previewTimer, previewId = 0, fetchId = 0;
    let busy = false, dirty = false, reading = false, stopped = false;
    const cleanup = () => {
        controller.abort();
        clearTimeout(timer);
        clearTimeout(previewTimer);
    };
    const handle = openDialog(root, { trigger, beforeClose: () => !busy && (!dirty || confirm({
        title: '关闭时间设置？', message: '修改尚未提交。关闭后可以在本标签页重新打开设置继续填写。',
        confirmLabel: '关闭', cancelLabel: '继续填写',
    }, { parentLayer: handle })), onClose: cleanup, onDestroy: cleanup });

    function clearDraft() {
        try { sessionStorage.removeItem(draftKey); } catch { /* Browser storage may be unavailable. */ }
    }
    function showError(message, retry = true) {
        error.innerHTML = `<span>${h(message)}</span> ${retry ? button('刷新核对', 'refresh', 'soft') : ''}`;
        error.hidden = false;
    }
    function networkError(err) {
        if ([401, 403, 404].includes(err.status)) {
            stopped = true;
            view.replaceChildren();
            data = form = null;
            status.textContent = '';
            showError('当前无权查看此排序或分组已失效，请关闭后重新进入课堂。', false);
        } else {
            showError(err.message || '暂时无法加载，请稍后重试。');
        }
    }
    function scheduleRead(delay) {
        clearTimeout(timer);
        if (stopped || signal.aborted || document.hidden || form || busy || data?.readonly) return;
        timer = setTimeout(() => load(), delay ?? (data?.phase === 'open' ? 5500 : 10000) + Math.random() * 1600);
    }
    function render(next, announce = '') {
        const active = document.activeElement;
        const action = active?.dataset.orderAction;
        const hadFocus = body.contains(active);
        const fromForm = Boolean(form);
        const changed = !data || fromForm || JSON.stringify(data) !== JSON.stringify(next);
        data = next;
        form = null;
        dirty = false;
        error.hidden = true;
        if (changed) {
            view.innerHTML = overview(data);
            if (hadFocus || fromForm) {
                const restore = action && view.querySelector(`[data-order-action="${action}"]:not(:disabled)`);
                (restore || view.querySelector('[data-order-action=refresh]')).focus({ preventScroll: true });
            }
            if (fromForm) body.closest('.lq-dialog__body').scrollTop = 0;
        }
        if (announce || changed || status.textContent.startsWith('正在')) {
            const mine = data.groups.find(g => g.id === data.my_group);
            status.textContent = announce || (mine?.number ? `本组第 ${mine.number} 位` : phaseText(data));
            status.classList.toggle('go-sr', !announce);
        }
    }
    async function load(manual = false) {
        if (signal.aborted || stopped || busy || reading || form) return;
        reading = true;
        const id = ++fetchId;
        if (manual) {
            status.textContent = '正在刷新…';
            status.classList.remove('go-sr');
        }
        let delay;
        try {
            const next = await request({ conditional: true });
            if (!signal.aborted && id === fetchId) render(next);
        } catch (err) {
            if (signal.aborted || id !== fetchId) return;
            status.textContent = '';
            networkError(err);
            delay = Math.max(12000, (err.retryAfterSeconds || 0) * 1000);
        } finally {
            if (id === fetchId) {
                reading = false;
                scheduleRead(delay);
            }
        }
    }
    function stopRead() {
        clearTimeout(timer);
        fetchId++;
        reading = false;
    }
    document.addEventListener('visibilitychange', () => {
        if (document.hidden) clearTimeout(timer);
        else load();
    }, { signal });

    function preview(change) {
        const output = form.querySelector('output');
        if (change) {
            dirty = true;
            try { sessionStorage.setItem(draftKey, JSON.stringify(formValues(form))); } catch { /* Keep the form in memory. */ }
        }
        clearTimeout(previewTimer);
        const id = ++previewId;
        const plan = validPlan(form);
        const invalid = form.querySelector(':invalid');
        output.textContent = plan ? '正在计算…' : invalid?.validationMessage || '请补全时间设置';
        if (!plan) return;
        previewTimer = setTimeout(async () => {
            try {
                const result = await request({ method: 'POST', body: { action: 'preview', round: data.round, plan } });
                if (signal.aborted || id !== previewId) return;
                output.textContent = result.count ? `${result.count} 组预计共 ${duration(result.minutes)} · 预计 ${spanLabel(result.end, startOf(plan.start))} 结束`
                    : '暂无有成员的小组';
            } catch (err) {
                if (!signal.aborted && id === previewId) output.textContent = err.message || '暂时无法预估，请稍后重试。';
            }
        }, 280);
    }
    function configure() {
        stopRead();
        draftKey = `group-order:${schemeId}:${data.round}:${data.plan_revision}`;
        let draft;
        try { draft = JSON.parse(sessionStorage.getItem(draftKey)); } catch { clearDraft(); }
        if (!draft || typeof draft.start !== 'string' || !Array.isArray(draft.breaks)
            || draft.breaks.length > 64 || draft.breaks.some(b => typeof b?.start !== 'string' || typeof b?.end !== 'string')) draft = null;
        const today = new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
        const plan = draft || data.plan || { start: today + 'T08:30', min: 8, max: 12, gap: 2, breaks: [] };
        view.innerHTML = setup(data, plan);
        form = view.querySelector('form');
        error.hidden = true;
        dirty = Boolean(draft);
        status.textContent = draft ? '已恢复本标签页的时间草稿，请核对后提交。' : '';
        status.classList.remove('go-sr');
        form.querySelector('input').focus({ preventScroll: true });
        body.closest('.lq-dialog__body').scrollTop = 0;
        preview(false);
    }
    async function submit(action, plan) {
        if (busy || !data || signal.aborted) return;
        stopRead();
        busy = true;
        const remaining = data.count - data.assigned;
        const prompts = {
            clear: ['清空本轮排序？', '本轮序号和时间安排将全部清除，无法撤销。小组和成员不变。', '清空排序'],
            finish: ['结束排序？', (remaining ? `将随机补齐剩余 ${remaining} 组。` : '') + '结束后序号锁定，仍可调整答辩时间。', '确认结束'],
            auto: ['自动排序？', `随机分配剩余 ${remaining} 组，保留已经抽到的序号。`, '确认补齐'],
        };
        const editing = Boolean(form);
        let writing = false;
        try {
            if (prompts[action]) {
                const [title, message, confirmLabel] = prompts[action];
                if (!await confirm({ title, message, confirmLabel, danger: action === 'clear' }, { parentLayer: handle }) || signal.aborted) return;
            }
            writing = true;
            clearTimeout(previewTimer);
            previewId++;
            view.inert = true;
            view.setAttribute('aria-busy', 'true');
            status.classList.remove('go-sr');
            status.textContent = action === 'join' ? '正在抽签…' : '正在提交…';
            error.hidden = true;
            const payload = { action, round: data.round, revision: data.revision, plan_revision: data.plan_revision, plan };
            if (action === 'start') payload.group_ids = data.groups.map(g => g.id);
            if (action === 'join') payload.group_id = data.my_group;
            const next = await request({ method: 'POST', body: payload });
            if (signal.aborted) return;
            if (editing) clearDraft();
            view.inert = false;
            render(next, { start: '已开放抽签', auto: '已补齐全部小组', finish: '排序已结束，序号已锁定',
                reschedule: '答辩时间已更新', clear: '已清空排序' }[action]);
            view.querySelector('[data-order-action=refresh]').focus({ preventScroll: true });
            body.closest('.lq-dialog__body').scrollTop = 0;
        } catch (err) {
            if (signal.aborted) return;
            status.textContent = '';
            if (!writing || [401, 404].includes(err.status)) networkError(err);
            else {
                showError(err.status ? err.message : '提交结果尚未确认，请刷新核对。');
                error.focus();
            }
        } finally {
            view.inert = false;
            view.removeAttribute('aria-busy');
            busy = false;
            scheduleRead();
        }
    }
    body.addEventListener('input', () => { if (form && !busy) preview(true); });
    body.addEventListener('submit', event => {
        event.preventDefault();
        if (!form || busy) return;
        const plan = validPlan(form, true);
        if (plan) submit(data.plan ? 'reschedule' : 'start', plan);
    });
    body.addEventListener('click', async event => {
        const target = event.target.closest('[data-order-action]');
        if (!target || busy) return;
        const action = target.dataset.orderAction;
        if (action === 'refresh' || action === 'cancel') {
            if (form) {
                if (action === 'cancel' && dirty && !await confirm({ title: '放弃时间设置？', message: '本次修改将被清除。',
                    confirmLabel: '放弃修改', cancelLabel: '继续填写' }, { parentLayer: handle })) return;
                if (action === 'cancel') clearDraft();
                clearTimeout(previewTimer);
                previewId++;
                render(data);
            }
            load(true);
        } else if (action === 'download') downloadSchedule(data);
        else if (action === 'setup') configure();
        else if (action === 'add') {
            const rows = form.querySelector('[data-breaks]');
            if (rows.children.length >= 64) return showError('最多添加 64 段中途休息。', false);
            const date = form.elements.namedItem('date').value;
            rows.insertAdjacentHTML('beforeend', breakRow({ start: date + 'T12:00', end: date + 'T14:00' }));
            rows.lastElementChild.querySelector('input').focus();
            preview(true);
        } else if (action === 'remove') {
            target.closest('.go-break').remove();
            form.querySelector('[data-order-action=add]').focus();
            preview(true);
        } else if (action !== 'save') submit(action);
    });
    load();
}
