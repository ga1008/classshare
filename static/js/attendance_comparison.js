import { comparisonProgress, finishComparison, observeComparison } from './attendance_comparison_feedback.js';
import { reviewComparisonAlignment } from './attendance_comparison_alignment.js';
import { createDecisionBasis } from './attendance_decision_basis.js';
import { toast } from './lq/toast.js';
import { createComponent } from './lq/components.js';
import { createContent } from './lq/content.js';
import { openDialog } from './lq/dialogs.js';
import { enhanceDropdowns } from './lq/dropdown.js';
import { createForm } from './lq/forms.js';
import { createIcon } from './lq/icons.js';
import { getLayerSystem } from './lq/layer.js';
import { createTable } from './lq/tables.js';
import { bindTooltip } from './lq/tooltips.js';
import { createAmbientPoll } from './ambient_poll.js';
import { ATTENDANCE_STATES, RECORDED_ATTENDANCE_STATES, attendanceTone } from './login_attendance_states.js';
import { comparisonBase, comparisonRequest, runComparisonAction } from './attendance_comparison_jobs.js';
export { runComparisonAction } from './attendance_comparison_jobs.js';
const ACTIONS = {
    push: ['使用本地', 'arrow-right', '使用本地记录覆盖智慧课堂记录'],
    restore: ['', 'clock', '使用学生操作记录恢复出勤状态'],
    refresh: ['', 'refresh-cw', '刷新智慧课堂最新数据'],
    pull: ['使用在线', 'arrow-left', '使用智慧课堂记录同步到本地'],
};
const MODES = [
    ['relaxed', '轻松模式'], ['normal', '正常模式'], ['strict', '严格模式'], ['exceptional', '非常模式'],
];
const MODE_HINTS = {
    relaxed: '课内登录即计出勤', normal: '核对课内实际操作',
    strict: '核对课内操作与教师终端所在的机房网段', exceptional: '核对机房网段、上下课登录退出时间和课中操作间隔',
};
const LABELS = Object.fromEntries([...RECORDED_ATTENDANCE_STATES, ['PENDING', '不确定'], ['UNKNOWN', '不确定'], ['EXEMPT', '免考勤']]);
const UNCERTAINTY = {
    in_progress: '课中待确认', network_unknown: '机房网段待核', activity_gap: '操作间隔超时',
    login_window: '登录时间待核', logout_window: '退出时间待核', collection_gap: '操作记录不完整',
    activity_missing: '仅有登录或访问', unclassified: '待核对', network_unconfirmed: '课堂网络待核',
    brief_activity: '仅登录或短时活动', sparse_activity: '课堂操作过少', collection_incomplete: '采集异常',
};
const active = new Map();
const id = () => 'ac-' + crypto.randomUUID();
function el(tag, cls, content) {
    const node = document.createElement(tag);
    if (cls)
        node.className = cls;
    if (content != null)
        node.textContent = String(content);
    return node;
}
const actionButton = (label, icon, handler, tip = '') => {
    const button = createComponent('button', { label, icon, variant: 'soft', size: 'sm', attrs: { 'aria-label': label || tip, title: tip || label } });
    button.addEventListener('click', handler);
    return button;
};
function statusChip(value) {
    if (!value) {
        const missing = el('span', 'ac-missing', '—');
        missing.setAttribute('aria-label', '暂无记录');
        missing.title = '暂无记录';
        return missing;
    }
    return createComponent('chip', { label: LABELS[value] || value, tone: attendanceTone(value), size: 'sm' });
}
const rowKey = row => `r${row.session_id}-${row.student_id}`;
const writable = row => row.can_edit !== false && row.local_editable !== false && row.is_future !== true && !row.cancelled;
const subgroup = row => row.uncertainty || (row.local_status === 'PENDING' ? 'unclassified' : '');
const subgroupName = row => row.uncertainty_label || UNCERTAINTY[subgroup(row)] || '待核对';
const lessonClock = new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
function lessonHeading(row) {
    const title = row.title || '';
    if (row.cancelled) {
        const suffix = title.match(/\s*第\s*(\d+)\s*次课\s*$/);
        const kept = suffix && Number(suffix[1]) === Number(row.order_index) ? title.slice(0,suffix.index).trim() : title;
        return kept || '停课';
    }
    return title || (row.order_index ? `第 ${row.order_index} 次课` : '本次课');
}
function lessonFacts(row) {
    const ordinal = Number(row.order_index);
    const labelled = row.title?.match(/第\s*(\d+)\s*次课/);
    const sequence = row.cancelled ? '已停课' : ordinal > 0 && Number(labelled?.[1]) !== ordinal ? `第 ${ordinal} 次课` : '';
    const time = Number.isFinite(row.starts_at_ms) && Number.isFinite(row.ends_at_ms) ?
        lessonClock.format(row.starts_at_ms) + '–' + lessonClock.format(row.ends_at_ms) : '';
    return [sequence, row.date || row.session_date, row.section_text || row.academic_section_text, time].filter(Boolean).join(' · ');
}
function toolbar(perform, tips, personal = false) {
    const bar = el('div', 'ac-toolbar');
    bar.setAttribute('role', 'group');
    bar.setAttribute('aria-label', '同步与恢复');
    for (const [key, [label, icon, tip]] of Object.entries(ACTIONS)) {
        const help = key === 'push' && personal ? '仅更新本人的学校点名状态，开启全班点名请进入对应课次' : tip;
        const button = actionButton(label, icon, () => perform(key), help);
        button.dataset.action = key;
        if (label) {
            button.removeAttribute('title');
            button.dataset.explain = '';
            button.dataset.explainText = help;
            button.dataset.explainDelay = '400';
        }
        else {
            tips.push(bindTooltip(button, { text: tip }, { observeRemoval: false }));
        }
        bar.append(button);
    }
    return bar;
}
function progressNode(value, label) {
    const total = Number(value?.total) || 0, done = Math.min(total, Number(value?.done) || 0);
    const node = el('div', 'ac-progress');
    node.append(createComponent('progress', { label, value: total ? done : null, max: total || 1 }), el('small', '', total ? `${label} · ${done}/${total}` : label));
    return node;
}
export function openComparisonSheet({ classOfferingId, sessionId, studentId, trigger, parentLayer, session, focusStudentId, onChanged }) {
    const key = [classOfferingId, sessionId || 'student', studentId || 'lesson'].join('/');
    if (active.has(key))
        return active.get(key);
    const host = el('div', 'ac-body');
    const owner = parentLayer || getLayerSystem(document).top();
    let workspace;
    const cleanup = () => { workspace?.destroy(); active.delete(key); };
    const handle = openDialog({ title: sessionId ? '自动点名' : '个人学期签到', body: host, size: 'lg' }, {
        trigger, ...(owner?.root.contains(trigger) ? { parentLayer: owner } : {}),
        onClose: cleanup, onDestroy: cleanup,
    });
    handle.root.classList.add('la-dialog', 'ac-dialog');
    workspace = mountAttendanceComparison({ host, classOfferingId, sessionId, studentId, session, focusStudentId, parentLayer: handle, onChanged });
    const controller = { handle, refresh: workspace.refresh, isBusy: workspace.isBusy, destroy: () => handle.destroy() };
    active.set(key, controller);
    return controller;
}
export function mountAttendanceComparison({ host, classOfferingId, sessionId, studentId, parentLayer, onChanged, session, focusStudentId }) {
    const lessonView = Boolean(sessionId);
    const base = comparisonBase(classOfferingId);
    const readPath = lessonView ? '/sessions/' + sessionId : '/students/' + studentId;
    const uid = id();
    const lifetime = new AbortController(), tips = [];
    let disposed = false, busy = false, data = null, page = 1, onlyDifferences = false, detail = null, alignment = null, generation = 0;
    const head = el('header', 'ac-heading'), title = el('h3'), meta = el('small');
    const copy = el('div');
    copy.append(title, meta);
    head.append(copy);
    const controls = el('fieldset', 'ac-controls'), notice = el('div', 'ac-notice'), tables = el('fieldset', 'ac-tables ac-controls');
    notice.setAttribute('aria-live', 'polite');
    const topActions = toolbar(action => sync(action), tips, !lessonView);
    const search = createForm('input', { id: uid + '-search', label: lessonView ? '姓名或学号' : '课次或日期', type: 'search', placeholder: lessonView ? '姓名或学号' : '课次或日期' });
    const query = search.querySelector('input');
    const filters = el('div', 'ac-filters');
    const diffFilter = createComponent('chip', { label: '差异', kind: 'filter', tone: 'warning', pressed: false, size: 'sm' });
    diffFilter.addEventListener('click', () => { onlyDifferences = !onlyDifferences; page = 1; paintRows(); });
    query.addEventListener('input', () => { page = 1; paintRows(); });
    filters.append(search, diffFilter);
    const modeField = lessonView && createForm('select', { id: uid + '-mode', label: '统计方式', value: 'normal', options: MODES.map(([value, label]) => ({ value, label })) });
    const mode = modeField && modeField.querySelector('select');
    if (modeField) {
        head.append(modeField);
        mode.addEventListener('change', saveMode);
    }
    controls.append(head, topActions, filters);
    host.replaceChildren(controls, notice, tables);
    const dropdowns = enhanceDropdowns(head);
    function feedback(...nodes) {
        if (disposed)
            return;
        (detail?.notice || notice).replaceChildren(...nodes);
    }
    function gate() {
        controls.disabled = busy || !data;
        if (mode)
            mode.disabled = controls.disabled;
        dropdowns.forEach(binding => binding.refresh());
        host.setAttribute('aria-busy', String(busy));
        tables.disabled = busy;
        if (detail) {
            detail.controls.disabled = busy;
            detail.body.setAttribute('aria-busy', String(busy));
        }
    }
    function updateHeaders() {
        const person = data.student || {}, lesson = {...session, ...data.session};
        title.textContent = lessonView ? lessonHeading(lesson) : person.name || '个人记录';
        meta.textContent = lessonView ? lessonFacts(lesson) : person.student_number || '';
        if (mode) {
            mode.value = data.policy?.mode || 'normal';
            modeField.title = MODE_HINTS[mode.value] || '';
        }
        topActions.querySelector('[data-action="restore"]').disabled = data.can_restore === false;
        const canPush = data.can_edit !== false && data.rows.some(row =>
            writable(row) && (row.local_status || (lessonView && data.can_restore !== false && !lesson.round_id)));
        topActions.querySelector('[data-action="push"]').disabled = !canPush;
        topActions.querySelector('[data-action="pull"]').disabled = data.can_edit === false;
    }
    function buildTable(rows, caption) {
        const columns = [{ key: 'who', label: lessonView ? '学生' : '课次', rowHeader: true }, { key: 'local', label: '本地记录' }, { key: 'online', label: '在线记录' }];
        const table = createTable('table', { id: id(), caption, mode: 'matrix', density: 'dense', columns, rows: rows.map(row => ({ key: rowKey(row), cells: { who: '', local: '', online: '' } })) });
        table.classList.add('ac-table');
        table.dataset.lqSurface = 'embedded';
        const lines = table.querySelectorAll('tbody tr');
        rows.forEach((row, index) => {
            const line = lines[index], cells = line.querySelectorAll('.lq-table__cell');
            line.dataset.different = String(row.different);
            const identity = lessonView ? row.name || row.student_number : lessonHeading(row);
            const open = actionButton(identity || '查看记录', null, () => openDetail(row, open));
            open.classList.add('ac-identity');
            open.dataset.row = rowKey(row);
            open.setAttribute('aria-haspopup', 'dialog');
            const sub = lessonView ? row.student_number : lessonFacts(row);
            cells[0].append(open);
            if (sub)
                cells[0].append(el('small', 'ac-secondary', sub));
            cells[1].append(statusChip(row.local_status));
            cells[2].append(statusChip(row.online_status));
            if (row.different) {
                const mark = el('span', 'ac-difference');
                mark.title = '本地与在线记录有差异';
                mark.setAttribute('aria-label', '有差异');
                mark.setAttribute('role', 'img');
                mark.append(createIcon('shuffle'));
                cells[2].append(mark);
            }
        });
        return table;
    }
    function paintRows() {
        // Keep the row trigger mounted while its child dialog is open.
        if (!data || detail)
            return;
        const focusKey = document.activeElement?.dataset.row;
        const keyword = query.value.trim().toLocaleLowerCase();
        const rows = data.rows.filter(row => (!onlyDifferences || row.different) && (!keyword || [row.name, row.student_number, row.date, row.title].some(v => String(v || '').toLocaleLowerCase().includes(keyword))));
        const groups = new Map();
        for (const row of rows) {
            const key = subgroup(row);
            if (!groups.has(key))
                groups.set(key, []);
            groups.get(key).push(row);
        }
        const ordered = [...groups].sort(([a], [b]) => Number(!a) - Number(!b));
        const totalPages = Math.ceil(rows.length / 40);
        page = Math.max(1, Math.min(totalPages, page));
        const parts = [], offset = (page - 1) * 40;
        let seen = 0;
        for (const [category, members] of ordered) {
            const visible = members.slice(Math.max(0, offset - seen), Math.max(0, offset + 40 - seen));
            seen += members.length;
            if (!visible.length)
                continue;
            const name = category ? subgroupName(members[0]) : '出勤记录';
            const section = el('section', 'ac-section'), heading = el('div', 'ac-group');
            section.dataset.category = category;
            if (category) {
                heading.append(el('h4', '', name + ' · ' + members.length));
                const candidates = members.filter(writable);
                for (const [value, icon] of [['PRESENT', 'check'], ['ABSENT', 'x']]) {
                    const label = '全部' + LABELS[value];
                    const btn = actionButton(label, icon, () => changeLocal(candidates, value, category), `将此组 ${candidates.length} 条记录改为${LABELS[value]}`);
                    btn.disabled = !candidates.length;
                    heading.append(btn);
                }
                section.append(heading);
            }
            section.append(buildTable(visible, name));
            parts.push(section);
        }
        if (!rows.length)
            parts.push(createContent('empty', { title: onlyDifferences ? '没有匹配的差异记录' : keyword ? '没有匹配记录' : '暂无记录' }));
        if (totalPages > 1) {
            const pager = createTable('pager', { page, totalPages, label: '对照表分页' });
            pager.addEventListener('click', event => {
                const target = event.target.closest('button[data-lq-page]');
                if (!target || target.disabled || busy)
                    return;
                page = Number(target.dataset.lqPage);
                paintRows();
                tables.querySelector('[data-row]')?.focus();
            });
            parts.push(pager);
        }
        tables.replaceChildren(...parts);
        diffFilter.setAttribute('aria-pressed', String(onlyDifferences));
        diffFilter.classList.toggle('is-selected', onlyDifferences);
        diffFilter.querySelector('.lq-chip__label').textContent = '差异 ' + data.rows.filter(row => row.different).length;
        if (focusKey && !detail)
            tables.querySelector(`[data-row="${focusKey}"]`)?.focus({ preventScroll: true });
    }
    function openDetail(row, trigger) {
        if (busy || disposed || detail)
            return;
        const body = el('div', 'ac-body'), fields = el('fieldset', 'ac-controls'), panel = el('div', 'ac-notice'), pair = el('div', 'ac-pair'), edit = el('div', 'ac-options'), ownTips = [];
        panel.setAttribute('aria-live', 'polite');
        const scope = { sessionId: row.session_id, studentId: row.student_id };
        const strip = toolbar(action => sync(action, scope), ownTips, true);
        const key = rowKey(row);
        const basis = createDecisionBasis({offeringId:classOfferingId, ...scope, open:row.local_status === 'PENDING' || Boolean(row.uncertainty)});
        let basisVersion;
        function render(current) {
            row = current;
            const version = JSON.stringify([row.round_id,row.revision,row.slot_revision,row.local_status,row.uncertainty,row.online_status,row.online_at,data.policy?.revision]);
            if (basisVersion !== undefined && version !== basisVersion) basis.refresh();
            basisVersion = version;
            pair.replaceChildren(...[['本地记录', row.local_status], ['在线记录', row.online_status]].map(([label, status]) => { const cell = el('div'); cell.append(el('small', '', label), statusChip(status)); return cell; }));
            pair.dataset.different = String(row.different);
            const buttons = ATTENDANCE_STATES.map(([value, label]) => {
                const control = createComponent('chip', { label, kind: 'filter', pressed: row.local_status === value });
                control.disabled = !writable(row) || row.local_status === value;
                control.addEventListener('click', () => changeLocal([row], value));
                return control;
            });
            edit.replaceChildren(...buttons);
            strip.querySelector('[data-action="push"]').disabled = !writable(row) || !row.local_status;
            strip.querySelector('[data-action="restore"]').disabled = !writable(row);
            strip.querySelector('[data-action="pull"]').disabled = !writable(row);
        }
        render(row);
        const line = el('small', 'ac-secondary', [lessonView ? row.student_number : data.student?.name, lessonFacts(row)].filter(Boolean).join(' · '));
        const editGroup = el('section', 'ac-manual');
        editGroup.append(el('h4', '', '更改本地状态'), edit);
        fields.append(line, pair, strip, editGroup, basis.root);
        body.append(fields, panel);
        function release() { basis.destroy(); ownTips.forEach(tip => tip.destroy()); detail = null; if (!disposed) {
            paintRows();
            queueMicrotask(() => { if (getLayerSystem(document).top() === parentLayer)
                tables.querySelector(`[data-row="${key}"]`)?.focus({ preventScroll: true }); });
        } }
        const handle = openDialog({ title: lessonView ? row.name || '学生签到' : lessonHeading(row), size: 'sm', body }, { trigger, parentLayer, onClose: release, onDestroy: release });
        detail = { key, handle, notice: panel, controls: fields, body, render };
    }
    async function read(signal) {
        const version = ++generation;
        const result = await comparisonRequest(base + readPath, { signal });
        if (disposed || signal?.aborted || generation !== version)
            return;
        if (!Array.isArray(result.rows))
            throw new Error('对照表数据不完整，请重试。');
        data = result;
        updateHeaders();
        paintRows();
        if (detail) {
            const current = data.rows.find(row => rowKey(row) === detail.key);
            if (current)
                detail.render(current);
            else
                detail.handle.destroy();
        }
    }
    async function operate(label, work) {
        if (disposed || busy)
            return;
        busy = true;
        generation++;
        gate();
        feedback(progressNode(null, label));
        try {
            await work();
        }
        catch (error) {
            if (!disposed) {
                const retry = actionButton('重新读取', 'refresh-cw', refresh);
                feedback(el('span', '', error.message || '暂时无法读取记录。'), retry);
            }
        }
        finally {
            busy = false;
            if (!disposed)
                gate();
        }
    }
    async function refresh() { return operate('读取记录', async () => { await read(lifetime.signal); feedback(); }); }
    async function changed() {
        await read(lifetime.signal);
        if (disposed)
            return;
        document.dispatchEvent(new CustomEvent('classroom:attendance-changed'));
        onChanged?.();
    }
    async function saveMode() {
        const selection = mode.value;
        await operate('保存统计方式', async () => {
            try {
                await comparisonRequest(base + '/policy', { method: 'PUT', signal: lifetime.signal, body: { mode: selection, revision: data.policy.revision } });
            }
            catch (error) {
                await read(lifetime.signal);
                throw error;
            }
            await changed();
            feedback();
        });
    }
    async function changeLocal(rows, status, category) {
        if (!rows.length)
            return;
        const lessons = new Map();
        for (const row of rows) {
            if (!lessons.has(row.session_id)) {
                lessons.set(row.session_id, { round: row.round_id ?? null, slot: row.slot_revision, records: [] });
            }
            lessons.get(row.session_id).records.push({ student_id: row.student_id, status, revision: row.revision });
        }
        await operate('更改本地状态', async () => {
            let done = 0;
            try {
                for (const [lesson, {round, slot, records}] of lessons) {
                    for (let pos = 0; pos < records.length; pos += 500) {
                        const changes = records.slice(pos, pos + 500);
                        const response = await comparisonRequest(`${base}/sessions/${lesson}/local`, { method: 'PATCH', signal: lifetime.signal, body: { changes, expected_round_id: round, expected_slot_revision: slot, ...(category ? { category } : {}) } });
                        if (response.results?.some(r => r.result && r.result !== 'updated'))
                            throw new Error('部分记录已变化，请核对后重试。');
                        done += changes.length;
                        feedback(progressNode({ done, total: rows.length }, '更改本地状态'));
                    }
                }
            }
            finally {
                if (!disposed)
                    await changed();
            }
            feedback();
        });
    }
    async function reviewAlignment(target, trigger, owner, onReviewed) {
        alignment = await reviewComparisonAlignment({offeringId:classOfferingId,sessionId:target,trigger,parentLayer:owner,onReviewed,
            signal:lifetime.signal,onMatched:() => { void changed().catch(() => { if (!disposed) toast('对照表暂时无法读取。',{tone:'warning'}); }); },
            onClose:() => { alignment = null; }});
    }
    async function sync(action, scope = { sessionId, studentId }, existingJob = null) {
        const label = ACTIONS[action][0] || ACTIONS[action][2], signal = lifetime.signal;
        const classPush = action === 'push' && lessonView && Number(scope.sessionId) === Number(sessionId) &&
            !scope.studentId && !detail && !existingJob;
        const watch = observeComparison({ sessionId:scope.sessionId, update:() => read(signal) });
        function progress(value) {
            if (disposed) return;
            feedback(comparisonProgress(value, label)); watch(value);
        }
        const request = {classOfferingId, action, ...scope, signal, onProgress:progress};
        await operate(label, async () => {
            try {
                let job = await runComparisonAction({...request, existingJob});
                if (classPush && job.problems?.some(p => Number(p.session_id) === Number(scope.sessionId) && p.state === 'location_required')) {
                    // Only the original whole-lesson action can supply location to create a register.
                    feedback(comparisonProgress({}, '正在获取教室位置'));
                    const {readClassroomLocation} = await import('./login_attendance_sync.js');
                    const location = await readClassroomLocation();
                    signal.throwIfAborted();
                    job = await runComparisonAction({...request, location});
                }
                if (disposed) return;
                const layer = detail?.handle || parentLayer;
                const trigger = layer.root.querySelector(`[data-action="${action}"]`) || layer.root.querySelector('button');
                finishComparison(job, {offeringId:classOfferingId,sessionId:scope.sessionId,parentLayer:layer,trigger,
                    currentFullLesson:lessonView && !detail ? sessionId : null,
                    labelFor:sid => {const row = data?.rows.find(r => r.session_id === sid);return row && [row.date,row.title].filter(Boolean).join(' · ');},
                    align:reviewAlignment});
                await changed().catch(() => {
                    if (!disposed) toast('对照表暂时无法读取。', {tone:'warning', duration:3000, action:{label:'重新读取',onClick:refresh}});
                });
            } catch(error) {
                if (!disposed) toast(error.message || '同步暂时无法完成，请重试。', {tone:'danger',duration:3000});
            } finally { feedback(); }
        });
    }
    const poll = createAmbientPoll(async (signal) => { await read(signal); if (!disposed)
        gate(); }, { intervalMs: 30000, timeoutMs: 20000,
        active: () => lessonView && !disposed && !document.hidden && !busy && !detail && !alignment && getLayerSystem(document).top() === parentLayer });
    let initialJob;
    void operate('读取记录', async () => {
        const [, activeJob] = await Promise.all([read(lifetime.signal), comparisonRequest(base + '/jobs/active', { signal: lifetime.signal })]);
        initialJob = activeJob.job;
        feedback();
    }).then(async () => {
        if (disposed)
            return;
        if (initialJob && ACTIONS[initialJob.action]) {
            await sync(initialJob.action, { sessionId: initialJob.session_id, studentId: initialJob.student_id }, initialJob);
            if (disposed)
                return;
        }
        if (focusStudentId) {
            const row = data?.rows.find(r => r.student_id === Number(focusStudentId));
            if (row)
                openDetail(row, tables.querySelector(`[data-row="${rowKey(row)}"]`) || query);
        }
        if (lessonView)
            poll.start(30000);
    });
    return { refresh, isBusy: () => busy, destroy() { if (disposed)
            return; disposed = true; generation++; poll.dispose(); lifetime.abort(); alignment?.destroy(); detail?.handle.destroy(); tips.forEach(t => t.destroy()); dropdowns.forEach(binding => binding.destroy()); } };
}
