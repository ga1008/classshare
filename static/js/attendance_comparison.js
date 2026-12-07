import { comparisonProgress, finishComparison, observeComparison } from './attendance_comparison_feedback.js';
import { reviewComparisonAlignment } from './attendance_comparison_alignment.js';
import { describeSchoolBadge, fetchDecisionBasis, renderLocalBasis, renderOnlineBasis } from './attendance_decision_basis.js';
import { toast } from './lq/toast.js';
import { createComponent } from './lq/components.js';
import { createContent } from './lq/content.js';
import { openDialog } from './lq/dialogs.js';
import { enhanceDropdowns } from './lq/dropdown.js';
import { createForm } from './lq/forms.js';
import { createIcon } from './lq/icons.js';
import { getLayerSystem } from './lq/layer.js';
import { createTable } from './lq/tables.js';
import { createAmbientPoll } from './ambient_poll.js';
import { ATTENDANCE_STATES, RECORDED_ATTENDANCE_STATES, attendanceTone } from './login_attendance_states.js';
import { comparisonBase, comparisonRequest, runComparisonAction } from './attendance_comparison_jobs.js';
export { runComparisonAction } from './attendance_comparison_jobs.js';

const ACTIONS = {
    push: ['使用本地', 'arrow-right', '使用本地记录覆盖智慧课堂记录'],
    restore: ['恢复本地', 'clock', '使用学生操作记录恢复本地出勤状态'],
    refresh: ['刷新在线', 'refresh-cw', '从智慧课堂刷新最新点名数据'],
    pull: ['使用在线', 'arrow-left', '使用智慧课堂记录同步覆盖到本地'],
};
const MODES = [
    ['relaxed', '轻松模式'], ['normal', '正常模式'], ['strict', '严格模式'], ['exceptional', '非常模式'],
];
const MODE_HINTS = {
    relaxed: '课内登录即计出勤',
    normal: '核对课内实际操作',
    strict: '核对课内操作与教师终端所在的机房网段',
    exceptional: '核对机房网段、上下课登录退出时间和课中操作间隔',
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
    if (cls) node.className = cls;
    if (content != null) node.textContent = String(content);
    return node;
}
function actionButton(label, icon, handler, tip = '', variant = 'soft') {
    const button = createComponent('button', { label, icon, variant, size: 'sm', attrs: tip && !label ? { 'aria-label': tip, title: tip } : {} });
    if (label && tip) {
        button.dataset.explain = '';
        button.dataset.explainText = tip;
        button.dataset.explainDelay = '400';
    }
    button.addEventListener('click', handler);
    return button;
}
function statusChip(value, isFuture = false) {
    if (!value) {
        const label = isFuture ? '未开课' : '—';
        const missing = el('span', 'ac-missing', label);
        missing.setAttribute('aria-label', isFuture ? '未开课' : '暂无记录');
        missing.title = isFuture ? '课次尚未开始' : '暂无记录';
        return missing;
    }
    return createComponent('chip', { label: LABELS[value] || value, tone: attendanceTone(value), size: 'sm' });
}
const rowKey = row => `r${row.session_id}-${row.student_id}`;
const writable = row => row.can_edit !== false && row.local_editable !== false && row.is_future !== true && !row.cancelled;
const subgroup = row => row.uncertainty || (row.local_status === 'PENDING' ? 'unclassified' : '');
const subgroupName = row => row.uncertainty_label || UNCERTAINTY[subgroup(row)] || '待核对';
const isCleanPresent = row => !row.different && row.local_status === 'PRESENT' && row.online_status === 'PRESENT' && !subgroup(row);
const lessonClock = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });

function lessonHeading(row) {
    const title = row.title || '';
    if (row.cancelled) {
        const suffix = title.match(/\s*第\s*(\d+)\s*次课\s*$/);
        const kept = suffix && Number(suffix[1]) === Number(row.order_index) ? title.slice(0, suffix.index).trim() : title;
        return kept || '停课';
    }
    return title || (row.order_index ? `第 ${row.order_index} 次课` : '本次课');
}
function lessonFacts(row) {
    const ordinal = Number(row.order_index);
    const labelled = row.title?.match(/第\s*(\d+)\s*次课/);
    const sequence = row.cancelled ? '已停课' : ordinal > 0 && Number(labelled?.[1]) !== ordinal ? `第 ${ordinal} 次课` : '';
    const time = Number.isFinite(row.starts_at_ms) && Number.isFinite(row.ends_at_ms)
        ? lessonClock.format(row.starts_at_ms) + '–' + lessonClock.format(row.ends_at_ms) : '';
    return [sequence, row.date || row.session_date, row.section_text || row.academic_section_text, time].filter(Boolean).join(' · ');
}
function summarizeStatuses(rows, field) {
    const counts = new Map();
    for (const row of rows) {
        const value = row[field];
        if (value) counts.set(value, (counts.get(value) || 0) + 1);
    }
    const order = ['PRESENT', 'ABSENT', 'SICK_LEAVE', 'PERSONAL_LEAVE', 'LATE', 'EARLY', 'LATE_OR_EARLY', 'PENDING', 'EXEMPT'];
    const parts = [];
    for (const code of order) {
        if (counts.has(code)) {
            parts.push(`${LABELS[code] || code} ${counts.get(code)}`);
            counts.delete(code);
        }
    }
    for (const [code, total] of counts) parts.push(`${LABELS[code] || code} ${total}`);
    return parts.join(' · ') || '暂无记录';
}
function hunkRangeLabel(rows, lessonView) {
    if (!rows.length) return '';
    const first = rows[0], last = rows[rows.length - 1];
    if (lessonView) {
        const a = first.name || first.student_number || '';
        const b = last.name || last.student_number || '';
        return rows.length === 1 ? a : `${a} 等 ${rows.length} 人`;
    }
    const a = first.order_index ? `第 ${first.order_index} 次课` : (first.date || lessonHeading(first));
    const b = last.order_index ? `第 ${last.order_index} 次课` : (last.date || lessonHeading(last));
    if (rows.length === 1) return a;
    return first.order_index && last.order_index ? `第 ${first.order_index}–${last.order_index} 次课` : `${a} 至 ${b}`;
}
function buildActionControl(key, perform, personal = false, variant = 'soft') {
    const [label, icon, tip] = ACTIONS[key];
    const help = key === 'push' && personal ? '仅更新本人的学校点名状态，开启全班点名请进入对应课次' : tip;
    const button = actionButton(label, icon, () => perform(key), help, variant);
    button.dataset.action = key;
    return button;
}
function makeCommandSplit(perform, { personal = false, modeField = null, modeHint = null } = {}) {
    const split = el('div', 'ac-command-split');
    split.setAttribute('role', 'group');
    split.setAttribute('aria-label', '本地与在线同步操作');

    const localZone = el('section', 'ac-zone ac-zone--local');
    const localHead = el('div', 'ac-zone__head');
    const localTitle = el('div', 'ac-zone__title');
    localTitle.append(el('span', 'ac-zone__tag ac-zone__tag--local', '本地 · 线下'));
    const localCounts = el('small', 'ac-zone__counts');
    localHead.append(localTitle, localCounts);
    const localButtons = el('div', 'ac-zone__actions');
    localButtons.append(buildActionControl('push', perform, personal), buildActionControl('restore', perform, personal));
    localZone.append(localHead, localButtons);
    if (modeField) {
        const modeBar = el('div', 'ac-mode-bar');
        modeBar.append(modeField);
        if (modeHint) modeBar.append(modeHint);
        localZone.append(modeBar);
    }

    const onlineZone = el('section', 'ac-zone ac-zone--online');
    const onlineHead = el('div', 'ac-zone__head');
    const onlineTitle = el('div', 'ac-zone__title');
    onlineTitle.append(el('span', 'ac-zone__tag ac-zone__tag--online', '在线 · 智慧课堂'));
    const onlineCounts = el('small', 'ac-zone__counts');
    onlineHead.append(onlineTitle, onlineCounts);
    const onlineButtons = el('div', 'ac-zone__actions');
    onlineButtons.append(buildActionControl('pull', perform, personal), buildActionControl('refresh', perform, personal));
    const onlineHint = el('small', 'ac-zone__hint', '→ 使用本地覆盖智慧课堂 · ← 使用在线同步到本地');
    onlineZone.append(onlineHead, onlineButtons, onlineHint);

    split.append(localZone, onlineZone);
    return { root: split, localCounts, onlineCounts };
}
function progressNode(value, label) {
    const total = Number(value?.total) || 0, done = Math.min(total, Number(value?.done) || 0);
    const node = el('div', 'ac-progress');
    node.append(createComponent('progress', { label, value: total ? done : null, max: total || 1 }), el('small', '', total ? `${label} · ${done}/${total}` : label));
    return node;
}
function detailComparisonBadge(row) {
    if (row.different) return createComponent('chip', { label: '本地与在线有差异', tone: 'warning', size: 'sm' });
    if (isCleanPresent(row)) return createComponent('chip', { label: '两端一致 · 出勤', tone: 'success', size: 'sm' });
    if (!row.local_status && !row.online_status) return createComponent('chip', { label: row.is_future ? '尚未开课' : '两端暂无记录', tone: 'neutral', size: 'sm' });
    return createComponent('chip', { label: '两端一致 · 非出勤', tone: 'info', size: 'sm' });
}
function describeOnlineGuidance(row, basisData) {
    const school = basisData?.school || {};
    const localText = row.local_status ? (LABELS[row.local_status] || row.local_status) : '暂无记录';
    const onlineText = row.online_status ? (LABELS[row.online_status] || row.online_status) : '暂无记录';
    if (row.cancelled) return '本课次已停课，仅保留历史对照记录，不再执行双向同步。';
    if (row.is_future) return '本课次尚未开始，待开课后再核对与同步智慧课堂数据。';
    if (school.state === 'ambiguous') return '智慧课堂中检测到多条本人记录，请点击「刷新在线」核对，必要时在课次对齐中确认所属教学班。';
    if (!row.online_status) {
        return '智慧课堂暂未获取到该生本课记录。可先点击上方「刷新在线」拉取最新状态；若智慧课堂尚未开启本课点名，请进入对应课次使用全班本地记录开启。';
    }
    if (row.different) {
        return `当前本地为「${localText}」，智慧课堂为「${onlineText}」。点击左侧「使用本地」将把「${localText}」覆盖到智慧课堂；点击上方「使用在线」将把「${onlineText}」同步到本地。`;
    }
    return `本地与智慧课堂均为「${onlineText}」，两边已保持一致；若怀疑学校端刚刚更新，可点击「刷新在线」重新核验。`;
}

export function openComparisonSheet({ classOfferingId, sessionId, studentId, trigger, parentLayer, session, focusStudentId, onChanged }) {
    const key = [classOfferingId, sessionId || 'student', studentId || 'lesson'].join('/');
    if (active.has(key)) return active.get(key);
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
    const lifetime = new AbortController();
    let disposed = false, busy = false, data = null, page = 1;
    let onlyDifferences = false, onlyNonPresent = false, foldCleanPresent = !lessonView;
    const expandedHunks = new Set();
    let detail = null, alignment = null, generation = 0;

    const head = el('header', 'ac-heading'), title = el('h3'), meta = el('small'), headStatus = el('div', 'ac-heading__status');
    const copy = el('div', 'ac-heading__copy');
    copy.append(title, meta);
    head.append(copy, headStatus);

    const modeField = lessonView && createForm('select', { id: uid + '-mode', label: '统计方式', value: 'normal', options: MODES.map(([value, label]) => ({ value, label })) });
    const mode = modeField && modeField.querySelector('select');
    const modeHint = lessonView ? el('small', 'ac-mode-hint') : null;
    if (mode) mode.addEventListener('change', saveMode);

    const commandSplit = makeCommandSplit(action => sync(action), { personal: !lessonView, modeField, modeHint });
    const controls = el('fieldset', 'ac-controls'), notice = el('div', 'ac-notice'), tables = el('fieldset', 'ac-tables ac-controls');
    notice.setAttribute('aria-live', 'polite');

    const search = createForm('input', { id: uid + '-search', label: lessonView ? '姓名或学号' : '课次或日期', type: 'search', placeholder: lessonView ? '姓名或学号' : '课次或日期' });
    const query = search.querySelector('input');
    const filters = el('div', 'ac-filters');
    const filterChips = el('div', 'ac-filter-pills');
    const diffFilter = createComponent('chip', { label: '差异 0', kind: 'filter', tone: 'warning', pressed: false, size: 'sm' });
    const nonPresentFilter = createComponent('chip', { label: '非出勤 0', kind: 'filter', tone: 'neutral', pressed: false, size: 'sm' });
    const foldChip = createComponent('chip', { label: '折叠一致出勤', kind: 'filter', tone: 'success', pressed: foldCleanPresent, size: 'sm' });
    diffFilter.addEventListener('click', () => { onlyDifferences = !onlyDifferences; if (onlyDifferences) onlyNonPresent = false; page = 1; paintRows(); });
    nonPresentFilter.addEventListener('click', () => { onlyNonPresent = !onlyNonPresent; if (onlyNonPresent) onlyDifferences = false; page = 1; paintRows(); });
    foldChip.addEventListener('click', () => { foldCleanPresent = !foldCleanPresent; expandedHunks.clear(); page = 1; paintRows(); });
    query.addEventListener('input', () => { page = 1; paintRows(); });
    filterChips.append(diffFilter, nonPresentFilter, foldChip);
    filters.append(search, filterChips);

    const legend = el('p', 'ac-diff-legend');
    controls.append(head, commandSplit.root, filters, legend);
    host.replaceChildren(controls, notice, tables);
    const dropdowns = enhanceDropdowns(commandSplit.root);

    function feedback(...nodes) {
        if (disposed) return;
        (detail?.notice || notice).replaceChildren(...nodes);
    }
    function gate() {
        controls.disabled = busy || !data;
        if (mode) mode.disabled = controls.disabled;
        dropdowns.forEach(binding => binding.refresh());
        host.setAttribute('aria-busy', String(busy));
        tables.disabled = busy;
        if (detail) {
            detail.controls.disabled = busy;
            detail.body.setAttribute('aria-busy', String(busy));
        }
    }
    function updateHeaders() {
        const person = data.student || {}, lesson = { ...session, ...data.session };
        title.textContent = lessonView ? lessonHeading(lesson) : person.name || '个人记录';
        meta.textContent = lessonView ? lessonFacts(lesson) : person.student_number || '';
        const diffCount = data.rows.filter(row => row.different).length;
        headStatus.replaceChildren(
            diffCount > 0
                ? createComponent('chip', { label: `${diffCount} 处差异`, tone: 'warning', size: 'sm' })
                : createComponent('chip', { label: data.rows.length ? '两端一致' : '暂无记录', tone: data.rows.length ? 'success' : 'neutral', size: 'sm' }),
        );
        commandSplit.localCounts.textContent = summarizeStatuses(data.rows, 'local_status');
        commandSplit.onlineCounts.textContent = summarizeStatuses(data.rows, 'online_status');
        if (mode) {
            mode.value = data.policy?.mode || 'normal';
            const hintText = MODE_HINTS[mode.value] || '';
            modeField.title = hintText;
            if (modeHint) modeHint.textContent = hintText;
        }
        commandSplit.root.querySelector('[data-action="restore"]').disabled = data.can_restore === false;
        const canPush = data.can_edit !== false && data.rows.some(row =>
            writable(row) && (row.local_status || (lessonView && data.can_restore !== false && !lesson.round_id)));
        commandSplit.root.querySelector('[data-action="push"]').disabled = !canPush;
        commandSplit.root.querySelector('[data-action="pull"]').disabled = data.can_edit === false;
    }

    function buildTable(items, caption) {
        const columns = [
            { key: 'who', label: lessonView ? '学生' : '课次', rowHeader: true },
            { key: 'local', label: '本地 · 线下' },
            { key: 'online', label: '在线 · 智慧课堂' },
        ];
        const tableRows = items.map(item => ({
            key: item.type === 'hunk' ? `hunk-${item.id}` : rowKey(item.row),
            cells: { who: '', local: '', online: '' },
        }));
        const table = createTable('table', { id: id(), caption, mode: 'matrix', density: 'dense', columns, rows: tableRows });
        table.classList.add('ac-table');
        table.dataset.lqSurface = 'embedded';
        const lines = table.querySelectorAll('tbody tr');
        items.forEach((item, index) => {
            const line = lines[index];
            if (item.type === 'hunk') {
                line.classList.add('ac-diff-hunk');
                if (item.expanded) line.classList.add('ac-diff-hunk--expanded');
                line.dataset.hunk = item.id;
                const td = document.createElement('td');
                td.colSpan = 3;
                td.className = 'ac-diff-hunk__cell';
                const range = hunkRangeLabel(item.rows, lessonView);
                const countText = lessonView ? `${item.rows.length} 名` : `${item.rows.length} 次`;
                const btnLabel = item.expanded
                    ? `收起这 ${countText}一致出勤（${range}）`
                    : `已折叠 ${countText}一致出勤（${range}）· 本地与在线均为出勤 · 点击展开`;
                const toggleBtn = createComponent('button', {
                    label: btnLabel,
                    icon: item.expanded ? 'chevron-up' : 'chevron-down',
                    variant: 'ghost',
                    size: 'sm',
                    attrs: { 'aria-expanded': String(item.expanded), 'data-hunk-toggle': item.id },
                });
                toggleBtn.classList.add('ac-hunk-btn');
                toggleBtn.addEventListener('click', () => {
                    if (item.expanded) expandedHunks.delete(item.id);
                    else expandedHunks.add(item.id);
                    paintRows(item.expanded ? `hunk:${item.id}` : rowKey(item.rows[0]));
                });
                td.append(toggleBtn);
                line.replaceChildren(td);
                return;
            }
            const row = item.row;
            const cells = line.querySelectorAll('.lq-table__cell');
            const clean = isCleanPresent(row);
            line.dataset.different = String(row.different);
            line.dataset.diffKind = row.different ? 'diff' : clean ? 'clean-present' : 'non-present';
            line.children[1]?.classList.add('ac-col-local');
            line.children[2]?.classList.add('ac-col-online');

            const identity = lessonView ? row.name || row.student_number : lessonHeading(row);
            const open = actionButton(identity || '查看记录', null, () => openDetail(row, open));
            open.classList.add('ac-identity');
            open.dataset.row = rowKey(row);
            open.setAttribute('aria-haspopup', 'dialog');
            const sub = lessonView ? row.student_number : lessonFacts(row);
            cells[0].append(open);
            const metaLine = el('div', 'ac-row-meta');
            if (sub) metaLine.append(el('small', 'ac-secondary', sub));
            if (!row.different && !clean && !row.is_future && (row.local_status || row.online_status)) {
                metaLine.append(el('span', 'ac-row-tag ac-row-tag--match-nonpresent', '一致 · 非出勤'));
            } else if (row.manual) {
                metaLine.append(el('span', 'ac-row-tag', '人工'));
            }
            if (metaLine.childNodes.length) cells[0].append(metaLine);

            cells[1].append(statusChip(row.local_status, row.is_future));
            cells[2].append(statusChip(row.online_status, row.is_future));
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

    function toDisplayItems(members, allowFold) {
        if (!allowFold) return members.map(row => ({ type: 'row', row }));
        const items = [];
        let run = [];
        const flushRun = () => {
            if (!run.length) return;
            const hunkId = rowKey(run[0]);
            const expanded = expandedHunks.has(hunkId);
            items.push({ type: 'hunk', id: hunkId, rows: run, expanded });
            if (expanded) {
                for (const r of run) items.push({ type: 'row', row: r });
            }
            run = [];
        };
        for (const row of members) {
            if (isCleanPresent(row)) run.push(row);
            else {
                flushRun();
                items.push({ type: 'row', row });
            }
        }
        flushRun();
        return items;
    }

    function paintRows(requestedFocus = null) {
        if (!data || detail) return;
        const focusKey = requestedFocus || (document.activeElement?.dataset.hunkToggle ? `hunk:${document.activeElement.dataset.hunkToggle}` : document.activeElement?.dataset.row);
        const keyword = query.value.trim().toLocaleLowerCase();
        const rows = data.rows.filter(row =>
            (!onlyDifferences || row.different)
            && (!onlyNonPresent || !isCleanPresent(row))
            && (!keyword || [row.name, row.student_number, row.date, row.title].some(v => String(v || '').toLocaleLowerCase().includes(keyword))),
        );
        const groups = new Map();
        for (const row of rows) {
            const key = subgroup(row);
            if (!groups.has(key)) groups.set(key, []);
            groups.get(key).push(row);
        }
        const ordered = [...groups].sort(([a], [b]) => Number(!a) - Number(!b));
        const canFoldNow = foldCleanPresent && !keyword && !onlyDifferences && !onlyNonPresent;
        const groupedItems = ordered.map(([category, members]) => {
            const items = toDisplayItems(members, canFoldNow && !category);
            return [category, members, items];
        });
        const totalDisplayItems = groupedItems.reduce((sum, [, , items]) => sum + items.length, 0);
        const totalPages = Math.ceil(totalDisplayItems / 40);
        page = Math.max(1, Math.min(totalPages || 1, page));
        const parts = [], offset = (page - 1) * 40;
        let seen = 0;
        for (const [category, members, items] of groupedItems) {
            const visible = items.slice(Math.max(0, offset - seen), Math.max(0, offset + 40 - seen));
            seen += items.length;
            if (!visible.length) continue;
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
        if (!rows.length) {
            parts.push(createContent('empty', { title: onlyDifferences ? '没有匹配的差异记录' : onlyNonPresent ? '没有非出勤记录' : keyword ? '没有匹配记录' : '暂无记录' }));
        }
        if (totalPages > 1) {
            const pager = createTable('pager', { page, totalPages, label: '对照表分页' });
            pager.addEventListener('click', event => {
                const target = event.target.closest('button[data-lq-page]');
                if (!target || target.disabled || busy) return;
                page = Number(target.dataset.lqPage);
                paintRows();
                tables.querySelector('[data-row],[data-hunk-toggle]')?.focus();
            });
            parts.push(pager);
        }
        tables.replaceChildren(...parts);

        const setChipLabel = (node, label) => {
            node.querySelector('.lq-chip__label').textContent = label;
            node.removeAttribute('aria-label');
        };
        const diffTotal = data.rows.filter(row => row.different).length;
        const cleanTotal = data.rows.filter(isCleanPresent).length;
        const nonPresentTotal = data.rows.length - cleanTotal;
        diffFilter.setAttribute('aria-pressed', String(onlyDifferences));
        diffFilter.classList.toggle('is-selected', onlyDifferences);
        setChipLabel(diffFilter, '差异 ' + diffTotal);
        nonPresentFilter.setAttribute('aria-pressed', String(onlyNonPresent));
        nonPresentFilter.classList.toggle('is-selected', onlyNonPresent);
        setChipLabel(nonPresentFilter, '非出勤 ' + nonPresentTotal);

        foldChip.hidden = cleanTotal === 0 || Boolean(keyword) || onlyDifferences || onlyNonPresent;
        foldChip.setAttribute('aria-pressed', String(foldCleanPresent));
        foldChip.classList.toggle('is-selected', foldCleanPresent);
        setChipLabel(foldChip, foldCleanPresent ? `已折叠一致出勤 ${cleanTotal}` : `折叠一致出勤 ${cleanTotal}`);

        if (canFoldNow && cleanTotal > 0) {
            legend.textContent = `对比视图：有差异与非出勤项直接展开，${cleanTotal} 条本地与在线一致的出勤记录已折叠；点击任意行打开左右核对浮窗。`;
        } else {
            legend.textContent = lessonView
                ? '左侧为本地线下自动点名，右侧为线上智慧课堂；点击任意学生打开左右核对与操作统计浮窗。'
                : '左侧为本地线下自动点名，右侧为线上智慧课堂；点击任意课次打开左右核对与操作统计浮窗。';
        }

        if (focusKey && !detail) {
            const selector = focusKey.startsWith('hunk:')
                ? `[data-hunk-toggle="${focusKey.slice(5)}"]`
                : `[data-row="${focusKey}"]`;
            tables.querySelector(selector)?.focus({ preventScroll: true });
        }
    }

    function openDetail(row, trigger) {
        if (busy || disposed || detail) return;
        const body = el('div', 'ac-body ac-detail-body');
        const fields = el('fieldset', 'ac-controls ac-detail-controls');
        const panel = el('div', 'ac-notice');
        panel.setAttribute('aria-live', 'polite');

        const metaBar = el('div', 'ac-detail-meta');
        const line = el('small', 'ac-secondary', [lessonView ? row.student_number : data.student?.name, lessonFacts(row)].filter(Boolean).join(' · '));
        const metaBadge = el('div', 'ac-detail-meta__badge');
        metaBar.append(line, metaBadge);

        const scope = { sessionId: row.session_id, studentId: row.student_id };
        const key = rowKey(row);

        const pair = el('div', 'ac-pair');

        // Left Pane: Local (Offline / Automatic Rollcall)
        const localSide = el('section', 'ac-side ac-side--local');
        const localHead = el('header', 'ac-side__head');
        localHead.append(el('span', 'ac-zone__tag ac-zone__tag--local', '线下 · 本地自动点名'), el('h4', '', '本地记录'));
        const localStatus = el('div', 'ac-side__status');
        localHead.append(localStatus);
        const localActions = el('div', 'ac-side__actions');
        const pushBtn = buildActionControl('push', action => sync(action, scope), true);
        const restoreBtn = buildActionControl('restore', action => sync(action, scope), true);
        localActions.append(pushBtn, restoreBtn);
        const localActionHint = el('small', 'ac-side__hint', '「使用本地」覆盖右侧智慧课堂 · 「恢复本地」按操作重算');
        const editGroup = el('div', 'ac-manual');
        const editHead = el('div', 'ac-manual__head');
        editHead.append(el('h5', '', '更改本地状态'), el('small', 'ac-secondary', '点击即保存，仅改本地'));
        const edit = el('div', 'ac-options');
        editGroup.append(editHead, edit);
        const localDetails = el('div', 'ac-side__details');
        localDetails.setAttribute('role', 'region');
        localDetails.setAttribute('aria-label', '本地操作统计与假条');
        const localDetailsTitle = el('h5', 'ac-side__section-title', '本地操作统计与假条');
        const localBasisHost = el('div', 'ac-side__basis');
        localBasisHost.setAttribute('aria-live', 'polite');
        localDetails.append(localDetailsTitle, localBasisHost);
        localSide.append(localHead, localActions, localActionHint, editGroup, localDetails);

        // Right Pane: Online (Smart Classroom)
        const onlineSide = el('section', 'ac-side ac-side--online');
        const onlineHead = el('header', 'ac-side__head');
        onlineHead.append(el('span', 'ac-zone__tag ac-zone__tag--online', '线上 · 智慧课堂'), el('h4', '', '在线记录'));
        const onlineStatus = el('div', 'ac-side__status');
        onlineHead.append(onlineStatus);
        const onlineActions = el('div', 'ac-side__actions');
        const pullBtn = buildActionControl('pull', action => sync(action, scope), true);
        const refreshBtn = buildActionControl('refresh', action => sync(action, scope), true);
        onlineActions.append(pullBtn, refreshBtn);
        const onlineActionHint = el('small', 'ac-side__hint', '「使用在线」同步覆盖左侧本地 · 「刷新在线」读取最新');
        const onlineGuide = el('div', 'ac-online-guide');
        const onlineGuideTitle = el('h5', 'ac-side__section-title', '智慧课堂同步说明');
        const onlineGuideCopy = el('p', 'ac-online-guide__text');
        const onlineGuideRule = el('small', 'ac-online-guide__rule', '智慧课堂记录由学校端维护，不可在此直接手工修改；如需改动线上结果，请先在左侧调整本地状态，再点「使用本地」推送。');
        onlineGuide.append(onlineGuideTitle, onlineGuideCopy, onlineGuideRule);
        const onlineDetails = el('div', 'ac-side__details');
        onlineDetails.setAttribute('role', 'region');
        onlineDetails.setAttribute('aria-label', '智慧课堂核验信息');
        const onlineDetailsTitle = el('h5', 'ac-side__section-title', '智慧课堂核验与佐证');
        const onlineBasisHost = el('div', 'ac-side__basis');
        onlineBasisHost.setAttribute('aria-live', 'polite');
        onlineDetails.append(onlineDetailsTitle, onlineBasisHost);
        onlineSide.append(onlineHead, onlineActions, onlineActionHint, onlineGuide, onlineDetails);

        pair.append(localSide, onlineSide);
        fields.append(metaBar, panel, pair);
        body.append(fields);

        let basisVersion, basisController = null, basisData = null, detailDisposed = false;

        function paintStatusBadges() {
            metaBadge.replaceChildren(detailComparisonBadge(row));
            localStatus.replaceChildren(statusChip(row.local_status, row.is_future));
            if (row.manual) localStatus.append(createComponent('chip', { label: '人工登记', tone: 'neutral', size: 'sm' }));
            else if (subgroup(row)) localStatus.append(createComponent('chip', { label: subgroupName(row), tone: 'warning', size: 'sm' }));
            else if (row.cancelled) localStatus.append(createComponent('chip', { label: '已停课', tone: 'neutral', size: 'sm' }));

            onlineStatus.replaceChildren(statusChip(row.online_status, row.is_future));
            const schoolTag = describeSchoolBadge(basisData);
            if (schoolTag) onlineStatus.append(createComponent('chip', { label: schoolTag.label, tone: schoolTag.tone, size: 'sm' }));
            onlineGuideCopy.textContent = describeOnlineGuidance(row, basisData);
        }

        async function loadBasis() {
            if (detailDisposed) return;
            basisController?.abort();
            const controller = new AbortController();
            basisController = controller;
            localBasisHost.setAttribute('aria-busy', 'true');
            onlineBasisHost.setAttribute('aria-busy', 'true');
            localBasisHost.replaceChildren(createComponent('progress', { label: '正在读取本地操作统计与假条' }));
            onlineBasisHost.replaceChildren(createComponent('progress', { label: '正在读取智慧课堂核验信息' }));
            try {
                const fetched = await fetchDecisionBasis({ offeringId: classOfferingId, ...scope, signal: controller.signal });
                if (controller.signal.aborted || detailDisposed) return;
                basisData = fetched;
                localBasisHost.replaceChildren(renderLocalBasis(fetched));
                onlineBasisHost.replaceChildren(renderOnlineBasis(fetched));
                paintStatusBadges();
            } catch (error) {
                if (controller.signal.aborted || detailDisposed) return;
                basisData = null;
                const makeError = () => {
                    const wrap = el('div', 'ac-basis-error');
                    const message = el('p', '', error.message || '判定依据暂时无法读取。');
                    message.setAttribute('role', 'alert');
                    const retry = createComponent('button', { label: '重新读取', variant: 'ghost', size: 'sm' });
                    retry.addEventListener('click', () => { void loadBasis(); });
                    wrap.append(message, retry);
                    return wrap;
                };
                localBasisHost.replaceChildren(makeError());
                onlineBasisHost.replaceChildren(el('p', 'ac-secondary', '读取失败，请点击左侧「重新读取」重试。'));
            } finally {
                if (basisController === controller) {
                    basisController = null;
                    localBasisHost.setAttribute('aria-busy', 'false');
                    onlineBasisHost.setAttribute('aria-busy', 'false');
                }
            }
        }

        function render(current) {
            row = current;
            const version = JSON.stringify([row.round_id, row.revision, row.slot_revision, row.local_status, row.uncertainty, row.online_status, row.online_at, data.policy?.revision]);
            const shouldLoadBasis = basisVersion === undefined || version !== basisVersion;
            basisVersion = version;
            pair.dataset.different = String(row.different);
            paintStatusBadges();

            const buttons = ATTENDANCE_STATES.map(([value, label]) => {
                const control = createComponent('chip', { label, kind: 'filter', tone: row.local_status === value ? attendanceTone(value) : 'neutral', pressed: row.local_status === value });
                control.disabled = !writable(row) || row.local_status === value;
                control.addEventListener('click', () => changeLocal([row], value));
                return control;
            });
            edit.replaceChildren(...buttons);
            pushBtn.disabled = !writable(row) || !row.local_status;
            restoreBtn.disabled = !writable(row);
            pullBtn.disabled = !writable(row);
            if (shouldLoadBasis) void loadBasis();
        }
        render(row);

        function release() {
            detailDisposed = true;
            basisController?.abort();
            detail = null;
            if (!disposed) {
                paintRows();
                queueMicrotask(() => {
                    if (getLayerSystem(document).top() === parentLayer) {
                        tables.querySelector(`[data-row="${key}"]`)?.focus({ preventScroll: true });
                    }
                });
            }
        }
        const handle = openDialog({ title: lessonView ? row.name || '学生签到' : lessonHeading(row), size: 'lg', body }, { trigger, parentLayer, onClose: release, onDestroy: release });
        handle.root.classList.add('la-dialog', 'ac-dialog', 'ac-detail-dialog');
        detail = { key, handle, notice: panel, controls: fields, body, render };
    }

    async function read(signal) {
        const version = ++generation;
        const result = await comparisonRequest(base + readPath, { signal });
        if (disposed || signal?.aborted || generation !== version) return;
        if (!Array.isArray(result.rows)) throw new Error('对照表数据不完整，请重试。');
        data = result;
        updateHeaders();
        paintRows();
        if (detail) {
            const current = data.rows.find(row => rowKey(row) === detail.key);
            if (current) detail.render(current);
            else detail.handle.destroy();
        }
    }
    async function operate(label, work) {
        if (disposed || busy) return;
        busy = true;
        generation++;
        gate();
        feedback(progressNode(null, label));
        try {
            await work();
        } catch (error) {
            if (!disposed) {
                const retry = actionButton('重新读取', 'refresh-cw', refresh);
                feedback(el('span', '', error.message || '暂时无法读取记录。'), retry);
            }
        } finally {
            busy = false;
            if (!disposed) gate();
        }
    }
    async function refresh() { return operate('读取记录', async () => { await read(lifetime.signal); feedback(); }); }
    async function changed() {
        await read(lifetime.signal);
        if (disposed) return;
        document.dispatchEvent(new CustomEvent('classroom:attendance-changed'));
        onChanged?.();
    }
    async function saveMode() {
        const selection = mode.value;
        await operate('保存统计方式', async () => {
            try {
                await comparisonRequest(base + '/policy', { method: 'PUT', signal: lifetime.signal, body: { mode: selection, revision: data.policy.revision } });
            } catch (error) {
                await read(lifetime.signal);
                throw error;
            }
            await changed();
            feedback();
        });
    }
    async function changeLocal(rows, status, category) {
        if (!rows.length) return;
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
                for (const [lesson, { round, slot, records }] of lessons) {
                    for (let pos = 0; pos < records.length; pos += 500) {
                        const changes = records.slice(pos, pos + 500);
                        const response = await comparisonRequest(`${base}/sessions/${lesson}/local`, { method: 'PATCH', signal: lifetime.signal, body: { changes, expected_round_id: round, expected_slot_revision: slot, ...(category ? { category } : {}) } });
                        if (response.results?.some(r => r.result && r.result !== 'updated')) {
                            throw new Error('部分记录已变化，请核对后重试。');
                        }
                        done += changes.length;
                        feedback(progressNode({ done, total: rows.length }, '更改本地状态'));
                    }
                }
            } finally {
                if (!disposed) await changed();
            }
            feedback();
        });
    }
    async function reviewAlignment(target, trigger, owner, onReviewed) {
        alignment = await reviewComparisonAlignment({
            offeringId: classOfferingId, sessionId: target, trigger, parentLayer: owner, onReviewed,
            signal: lifetime.signal,
            onMatched: () => { void changed().catch(() => { if (!disposed) toast('对照表暂时无法读取。', { tone: 'warning' }); }); },
            onClose: () => { alignment = null; },
        });
    }
    async function sync(action, scope = { sessionId, studentId }, existingJob = null) {
        const label = ACTIONS[action][0] || ACTIONS[action][2], signal = lifetime.signal;
        const classPush = action === 'push' && lessonView && Number(scope.sessionId) === Number(sessionId)
            && !scope.studentId && !detail && !existingJob;
        const watch = observeComparison({ sessionId: scope.sessionId, update: () => read(signal) });
        function progress(value) {
            if (disposed) return;
            feedback(comparisonProgress(value, label)); watch(value);
        }
        const request = { classOfferingId, action, ...scope, signal, onProgress: progress };
        await operate(label, async () => {
            try {
                let job = await runComparisonAction({ ...request, existingJob });
                if (classPush && job.problems?.some(p => Number(p.session_id) === Number(scope.sessionId) && p.state === 'location_required')) {
                    feedback(comparisonProgress({}, '正在获取教室位置'));
                    const { readClassroomLocation } = await import('./login_attendance_sync.js');
                    const location = await readClassroomLocation();
                    signal.throwIfAborted();
                    job = await runComparisonAction({ ...request, location });
                }
                if (disposed) return;
                const layer = detail?.handle || parentLayer;
                const trigger = layer.root.querySelector(`[data-action="${action}"]`) || layer.root.querySelector('button');
                finishComparison(job, {
                    offeringId: classOfferingId, sessionId: scope.sessionId, parentLayer: layer, trigger,
                    currentFullLesson: lessonView && !detail ? sessionId : null,
                    labelFor: sid => { const row = data?.rows.find(r => r.session_id === sid); return row && [row.date, row.title].filter(Boolean).join(' · '); },
                    align: reviewAlignment,
                });
                await changed().catch(() => {
                    if (!disposed) toast('对照表暂时无法读取。', { tone: 'warning', duration: 3000, action: { label: '重新读取', onClick: refresh } });
                });
            } catch (error) {
                if (!disposed) toast(error.message || '同步暂时无法完成，请重试。', { tone: 'danger', duration: 3000 });
            } finally { feedback(); }
        });
    }
    const poll = createAmbientPoll(async (signal) => {
        await read(signal);
        if (!disposed) gate();
    }, {
        intervalMs: 30000, timeoutMs: 20000,
        active: () => lessonView && !disposed && !document.hidden && !busy && !detail && !alignment && getLayerSystem(document).top() === parentLayer,
    });
    let initialJob;
    void operate('读取记录', async () => {
        const [, activeJob] = await Promise.all([read(lifetime.signal), comparisonRequest(base + '/jobs/active', { signal: lifetime.signal })]);
        initialJob = activeJob.job;
        feedback();
    }).then(async () => {
        if (disposed) return;
        if (initialJob && ACTIONS[initialJob.action]) {
            await sync(initialJob.action, { sessionId: initialJob.session_id, studentId: initialJob.student_id }, initialJob);
            if (disposed) return;
        }
        if (focusStudentId) {
            const row = data?.rows.find(r => r.student_id === Number(focusStudentId));
            if (row) openDetail(row, tables.querySelector(`[data-row="${rowKey(row)}"]`) || query);
        }
        if (lessonView) poll.start(30000);
    });
    return {
        refresh,
        isBusy: () => busy,
        destroy() {
            if (disposed) return;
            disposed = true;
            generation++;
            poll.dispose();
            lifetime.abort();
            alignment?.destroy();
            detail?.handle.destroy();
            dropdowns.forEach(binding => binding.destroy());
        },
    };
}
