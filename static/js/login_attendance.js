/** Local attendance workspace. LQ owns layers/controls; this module owns intent and drafts. */
import { openComparisonSheet } from './attendance_comparison.js';
import { createDecisionBasis } from './attendance_decision_basis.js';
import { apiFetch } from './api.js';
import { openDialog, confirm as confirmDialog } from './lq/dialogs.js';
import { getLayerSystem } from './lq/layer.js';
import { createDomainButton } from './lq/domain-controls.js';
import { createComponent } from './lq/components.js';
import { createContent } from './lq/content.js';
import { createForm } from './lq/forms.js';
import { enhanceDropdowns } from './lq/dropdown.js';
import { createTable } from './lq/tables.js';
import { createIcon } from './lq/icons.js';
import { bindTooltip } from './lq/tooltips.js';
import { createAmbientPoll } from './ambient_poll.js';
import { ATTENDANCE_STATES, RECORDED_ATTENDANCE_STATES, attendanceTone } from './login_attendance_states.js';
import { mountStudentCorrection } from './login_attendance_student_correction.js';
import { createAttendanceClock } from './login_attendance_clock.js';
export { resolveAttendanceLink } from './login_attendance_link.js';
export { ATTENDANCE_STATES } from './login_attendance_states.js';
const ROUND_LABELS = { scheduled: '待开始', running: '进行中', settling: '等待补报结算', published: '已结束', void: '已作废' };
const HEALTH_LABELS = { no_observation: '暂不可观察', observed_zero: '可靠记录为零', measured:'已采集有效学习', partial: '部分记录', error: '采集异常', gap: '记录不完整', collection_error: '采集异常', healthy: '采集正常', pending: '记录处理中' };
const DISPUTE_LABELS = new Map([
    ['network_unconfirmed', '课堂网络待核对'], ['brief_activity', '仅登录或短时活动'],
    ['sparse_activity', '课堂操作过少'], ['collection_incomplete', '采集异常'],
    ['sealed_evidence_incomplete', '历史证据不完整'], ['other', '其他争议'],
]);
function disputeCategory(record) {
    if (!record.disputed) return null;
    const code = record.dispute_category ?? record.evidence?.reason_code;
    return DISPUTE_LABELS.has(code) ? code : 'other';
}
const active = new Map();
let sequence = 0;
const node = (tag, className = '', text) => { const n = document.createElement(tag); n.className = className; if (text !== undefined) n.textContent = String(text); return n; };
const time = value => value ? new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }) : '暂无';
const duration = value => value == null ? '无法完整观察' : `${Math.floor(Number(value) / 60)} 分 ${Math.floor(Number(value) % 60)} 秒`;
const shortDuration = value => {
    if (value == null || !Number.isFinite(Number(value)) || Number(value) < 0) return '—';
    const total = Math.floor(Number(value));
    const min = Math.floor(total / 60), sec = total % 60;
    return min > 0 ? `${min}分${sec}秒` : `${sec}秒`;
};
const statusLabel = value => RECORDED_ATTENDANCE_STATES.find(([key]) => key === value)?.[1] || (value === 'PENDING' ? '待确认' : '暂无');
const chip = (text, tone = 'neutral') => createComponent('chip', { label: String(text), tone, kind: 'status' });
const button = (label, action, variant = 'glass') => { const n = createDomainButton({ label, variant, size: 'sm' }); n.addEventListener('click', action); return n; };
const request = (url, options = {}) => apiFetch(url, { silent: true, ...options });
const safeId = value => /^[1-9]\d*$/.test(String(value || '')) && Number.isSafeInteger(Number(value)) ? Number(value) : null;

export function openLoginAttendance({ classOfferingId, session, userRole, trigger, attendanceId, studentId, appealId, historyOnly = false, mountHistory }) {
    const offering = safeId(classOfferingId), lesson = safeId(session?.id);
    if (offering && userRole === 'teacher' && safeId(appealId) && !mountHistory) {
        void import('./login_attendance_appeals.js').then(mod => {
            mod.openAttendanceAppeals({ classOfferingId: offering, initialAppealId: safeId(appealId), trigger });
        });
        return null;
    }
    if (offering && lesson && userRole === 'teacher' && !historyOnly && !attendanceId) {
        return openComparisonSheet({ classOfferingId:offering, sessionId:lesson, session, trigger, focusStudentId:studentId });
    }
    // A link to a specific round retains its original roster and evidence.
    if (userRole === 'teacher' && attendanceId) historyOnly = true;
    if (historyOnly && userRole !== 'teacher') return null;
    if (!offering || (!lesson && !(historyOnly && (mountHistory || safeId(attendanceId))))) return null;
    const key = `${userRole}:${offering}:${mountHistory ? 'history' : historyOnly ? `history-${attendanceId}` : lesson}`;
    if (active.has(key)) return active.get(key);
    const teacher = userRole === 'teacher';
    if (!teacher && userRole !== 'student') return null;
    const base = `/api/classrooms/${offering}/login-attendance`;
    const uid = `la${lesson}x${++sequence}`;
    let data = null, round = null, closed = false, busy = false, dirty = false, epoch = 0, handle, focusedStudent = studentId || null;
    let page = 0, selected = new Map();
    let detailEpoch = 0, externalCleanup = null, externalOpen = false;
    let studentBasis, studentBasisVersion;
    let detailDropdowns = [], detailTips = [];
    let detailHandle = null, detailDirty = false, detailBusy = false, correction, clock;
    const recordDrafts = new Map();
    const correctionIntents = new Map();
    const isCurrent = () => round && (round.is_current === undefined || Boolean(round.is_current));
    const canEdit = () => round && (round.can_edit === undefined ? isCurrent() && round.state !== 'void' : Boolean(round.can_edit));
    const shell = node('div', 'la-workspace');
    const historyHost = mountHistory && node('div', 'la-workspace');
    const body = historyHost ? node('div', 'la-workspace') : shell;
    let historyNavigation, historyLayer;
    if (historyHost) { body.append(historyHost, shell); shell.hidden = true; }
    const notice = node('div', 'la-notice'); notice.setAttribute('role', 'status');
    const heading = node('div', 'la-heading');
    const headingState = node('span');
    const elapsed = node('p', 'la-clock'); elapsed.setAttribute('aria-label', '本次上课时间');
    const summary = node('div', 'la-summary');
    const stateCounts = node('div','la-actions'); stateCounts.setAttribute('aria-label','缺勤、请假与迟到早退人数');
    const actions = node('div', 'la-actions');
    const secondary = node('details', 'lq-collapsible la-secondary');
    secondary.append(node('summary', 'lq-collapsible__summary', '记录与更多操作'));
    const secondaryActions = node('div', 'lq-collapsible__content la-actions'); secondary.append(secondaryActions);
    const content = node('div', 'la-content');
    const listPane = node('section', 'la-list-pane');
    const detail = node('section', 'la-detail'); detail.setAttribute('aria-label', teacher ? '出勤扭转' : '我的签到详情');
    const grid = node('div', 'la-students');
    const disputedArea = node('section', 'la-disputes');
    disputedArea.hidden = true;
    const disputedHeading = node('h4');
    disputedHeading.id = `${uid}-disputes`;
    disputedArea.setAttribute('aria-labelledby', disputedHeading.id);
    const disputeGroups = node('div', 'la-dispute-groups');
    disputedArea.append(disputedHeading, disputeGroups);
    const pager = node('div', 'la-actions');
    const fields = {};
    function field(kind, label, value = '', extra = {}) {
        const wrapper = createForm(kind, { id: `${uid}-f${++sequence}`, label, value, ...extra });
        return { wrapper, control: wrapper.querySelector('input,textarea,select') };
    }
    function appendField(parent, key, kind, label, value = '', extra = {}) {
        const f = field(kind, label, value, extra); parent.append(f.wrapper); fields[key] = f.control; return f.control;
    }
    const searchbar = node('div', 'la-filters');
    appendField(searchbar, 'search', 'input', '搜索姓名或学号', '', { type: 'search' });
    appendField(searchbar, 'filter', 'select', '筛选', '', { options: [
        { value: '', label: '全部学生' }, { value: 'PENDING', label: '待确认' }, { value: 'error', label: '采集待核对' },
        ...RECORDED_ATTENDANCE_STATES.map(([value, label]) => ({ value, label })),
    ] });
    appendField(searchbar, 'sort', 'select', '排序', '', { options: [
        { value: '', label: '名单顺序' }, { value: 'access_desc', label: '登录跨度：长到短' }, { value: 'access_asc', label: '登录跨度：短到长' },
        { value: 'learning_desc', label: '学习时长：长到短' }, { value: 'learning_asc', label: '学习时长：短到长' },
    ] });
    const metricHelp = node('details', 'lq-collapsible la-metric-help');
    metricHelp.append(node('summary', 'lq-collapsible__summary', '时长如何计算'), node('p', 'lq-collapsible__content', '登录跨度取首次至末次接入的间隔，不代表连续在线。学习时长累计有效学习记录，数据不完整的学生排在末尾。'));
    const selections = node('div', 'la-actions');
    const count = node('span', 'la-selection-count', '未选择学生');
    selections.append(button('全选当前筛选', () => { filtered().forEach(r => selected.set(r.student_id, r.revision)); dirty = true; paintGrid(); }),
        button('全班', () => { (round?.records || []).forEach(r => selected.set(r.student_id, r.revision)); dirty = true; paintGrid(); }),
        button('清除选择', () => { selected.clear(); paintGrid(); }, 'ghost'), count);
    const bulk = createTable('bulk_bar', { selectedCount: 0, actions: [] });
    const bulkFields = node('div', 'la-bulk-fields');
    appendField(bulkFields, 'status', 'select', '批量改为', 'PRESENT', { options: ATTENDANCE_STATES.map(([value, label]) => ({ value, label })) });
    appendField(bulkFields, 'reason', 'textarea', '修改理由', '', { rows: 2, required: true, maxLength: 1000 });
    const apply = button('应用到已选学生', applySelected, 'prominent'); bulkFields.append(apply); bulk.append(bulkFields);
    const batch = node('details', 'lq-collapsible la-batch'); batch.append(node('summary', 'lq-collapsible__summary', '批量修改出勤状态'), selections);
    listPane.append(searchbar, disputedArea, batch, bulk, grid, pager, metricHelp);
    content.append(listPane); if (!teacher) content.append(detail);
    shell.append(heading, notice, actions, summary, stateCounts, content, secondary);
    const cancelRequests = new Set();
    const disabledBeforeBusy = new WeakMap();
    const setNotice = (text = '', error = false) => { notice.textContent = text; notice.setAttribute('role', error ? 'alert' : 'status'); };
    const setBusy = value => { busy = value; historyNavigation?.setSaving(value); shell.setAttribute('aria-busy', String(value)); shell.querySelectorAll('button').forEach(n => { if (value) { if (!disabledBeforeBusy.has(n)) disabledBeforeBusy.set(n, n.disabled); n.disabled = true; } else if (disabledBeforeBusy.has(n)) { n.disabled = disabledBeforeBusy.get(n) || n.dataset.laDisabled === 'true'; disabledBeforeBusy.delete(n); } }); correction?.update(); };
    function fail(error) { if (!closed) setNotice(error.status === 409 ? `内容已变化，选择与理由已保留。${error.message || '请核对最新结果后重试。'}` : error.message || '读取失败，请重试。', true); }
    async function call(path, options = {}, timeoutMs = 20000) {
        const controller = new AbortController(); cancelRequests.add(controller);
        const deadline = window.setTimeout(() => controller.abort(), timeoutMs);
        const abort = () => controller.abort(); options.signal?.addEventListener('abort', abort, { once: true });
        if (options.signal?.aborted) controller.abort();
        try { const result = await request(path.startsWith('/api/') ? path : base + path, { ...options, signal: controller.signal }); clock?.sync(result?.server_now_ms ?? result?.round?.server_now_ms); return result; }
        catch (error) { if (error.name === 'AbortError') throw new Error('请求未完成，未提交内容已保留。请刷新核对结果后重试。'); throw error; }
        finally { window.clearTimeout(deadline); options.signal?.removeEventListener('abort', abort); cancelRequests.delete(controller); }
    }
    async function mutate(action) {
        if (busy || closed) return;
        setBusy(true); setNotice('正在处理…');
        try { await action(); document.dispatchEvent(new CustomEvent('classroom:attendance-changed')); }
        catch (error) { fail(error); }
        finally { if (!closed) { setBusy(false); if (teacher) paintSelection(); } }
    }
    function filtered() {
        const q = fields.search.value.trim().toLowerCase(), filter = fields.filter.value;
        const rows = (round?.records || []).filter(r => (!q || `${r.name} ${r.student_number}`.toLowerCase().includes(q))
            && (!filter || (filter === 'error' ? !['healthy', 'observed_zero','measured'].includes(r.evidence?.collection?.status) : r.status === filter)));
        const [metric, direction] = fields.sort.value.split('_');
        if (metric) rows.sort((a, b) => { const av = metricValue(a, metric), bv = metricValue(b, metric); return av == null ? (bv == null ? 0 : 1) : bv == null ? -1 : (av - bv) * (direction === 'desc' ? -1 : 1); });
        return rows;
    }
    function metricValue(record, metric) {
        const value = metric === 'access' ? record.metrics?.access_span_seconds : record.metrics ? record.metrics.learning_seconds : record.evidence?.learning?.measured_seconds;
        return value != null && Number.isFinite(Number(value)) && Number(value) >= 0 ? Number(value) : null;
    }
    async function resolveDisputes(targets, status, category) {
        if (busy || !canEdit() || !targets.length) return;
        const records = targets.map(({student_id, revision}) => ({student_id, revision, status}));
        const id = round.id;
        const restoreFocus = disputedArea.contains(document.activeElement);
        await mutate(async () => {
            epoch++; // A roster read started before this decision must not replace its result.
            let updated = 0, received = 0;
            try {
                for (let start = 0; start < records.length; start += 500) {
                    const batchRecords = records.slice(start, start + 500);
                    const result = await call(`/rounds/${id}/records`, { method: 'PATCH', body: {
                        records: batchRecords, dispute_category: category, reason: `教师核对「${DISPUTE_LABELS.get(category)}」后确认为${statusLabel(status)}`,
                    } });
                    for (const item of result.results || []) {
                        if (item.result === 'updated') { selected.delete(item.student_id); updated++; }
                    }
                    round = result.round;
                    if (data) data.round = round;
                    received += batchRecords.length;
                }
            } catch (error) {
                try { await load({ preserveNotice: true }); } catch { /* Keep the last acknowledged roster. */ }
                const progress = received ? `已有 ${updated} 人确认，${received - updated} 人的记录已变化。` : '';
                throw new Error(`${progress}${error.message || '提交未完成。'}请核对名单后重试。`);
            } finally {
                if (!closed) paint();
            }
            const remaining = records.length - updated;
            setNotice(remaining ? `已确认 ${updated} 人，另有 ${remaining} 人的记录已变化，请重新核对。` : `已确认 ${updated} 人为${statusLabel(status)}。`, remaining > 0);
        });
        if (restoreFocus && !closed && getLayerSystem(document).top() === handle && !listPane.contains(document.activeElement)) {
            const next = disputeGroups.querySelector(`[data-dispute-category="${category}"] .la-student-open`)
                || disputeGroups.querySelector('.la-student-open') || grid.querySelector('.la-student-open') || fields.search;
            next.focus({ preventScroll: true });
        }
    }
    function studentCard(row, category) {
        const card = node('article', 'la-student-card lq-surface'); card.dataset.lqComponent = 'surface'; card.dataset.lqPadding = 'none'; card.dataset.studentId = String(row.student_id);
        const show = createDomainButton({ className: 'la-student-open', kind: 'choice', variant: 'ghost', attrs: { 'aria-label': `${row.name}，${statusLabel(row.status)}，出勤扭转`, 'aria-haspopup': 'dialog' } });
        show.dataset.lqShape = 'surface';
        const identity = node('span', 'la-student-identity'); identity.append(node('strong', '', row.name), node('small', '', row.student_number || ''));
        const choose = field('checkbox', `选择 ${row.name}`, String(row.student_id), { checked: selected.has(row.student_id) });
        choose.control.addEventListener('change', () => { if (choose.control.checked) selected.set(row.student_id, row.revision); else selected.delete(row.student_id); paintSelection(); card.dataset.lqSelected = String(choose.control.checked); });
        const state = chip(row.status_label || statusLabel(row.status), attendanceTone(row.status));
        show.append(identity, state);
        if ((row.expected === false || row.expected === 0) && !['SICK_LEAVE', 'PERSONAL_LEAVE'].includes(row.status)) show.append(chip('免考勤'));
        if (row.confirmed_retake) show.append(chip('重修'));
        show.append(node('small', 'la-student-reason', row.dispute_reason || row.reason || '等待核对接入记录'));
        const metrics = node('span', 'la-student-metrics');
        for (const [label, metric] of [['登录跨度', 'access'], ['学习时长', 'learning']]) { const value = metricValue(row, metric); metrics.append(node('small', '', `${label} ${value == null ? '未完整记录' : duration(value)}`)); }
        show.append(metrics);
        show.addEventListener('click', () => showDetail(row.student_id, show));
        choose.wrapper.classList.add('la-student-select'); choose.wrapper.hidden = !batch.open;
        card.append(show, choose.wrapper);
        if (category && canEdit()) {
            const decide = node('div', 'la-actions la-dispute-actions');
            decide.setAttribute('role', 'group'); decide.setAttribute('aria-label', `裁决${row.name}的出勤`);
            decide.append(button('出勤', () => resolveDisputes([row], 'PRESENT', category)), button('缺勤', () => resolveDisputes([row], 'ABSENT', category)));
            card.append(decide);
        }
        card.dataset.lqSelected = String(selected.has(row.student_id));
        return card;
    }
    function renderDisputeGroup(category, members, visible, narrowed) {
        const label = DISPUTE_LABELS.get(category);
        const group = node('section', 'la-dispute-group'), head = node('div', 'la-dispute-group-head');
        const title = node('h5', '', label);
        group.dataset.disputeCategory = category;
        title.id = `${uid}-dispute-${category}`;
        group.setAttribute('aria-labelledby', title.id);
        const countLabel = visible.length < members.length ? `本页 ${visible.length} / 共 ${members.length} 人` : `${members.length} 人`;
        head.append(title, chip(countLabel));
        if (canEdit()) {
            const actions = node('div', 'la-actions');
            actions.setAttribute('role', 'group'); actions.setAttribute('aria-label', `${label}批量裁决`);
            const scope = narrowed ? '筛选内' : '本组';
            actions.append(
                button(`${scope} ${members.length} 人设为出勤`, () => resolveDisputes(members, 'PRESENT', category), 'soft'),
                button(`${scope} ${members.length} 人设为缺勤`, () => resolveDisputes(members, 'ABSENT', category), 'destructive'),
            );
            head.append(actions);
        }
        const cards = node('div', 'la-students');
        cards.append(...visible.map(row => studentCard(row, category)));
        group.append(head, cards);
        return group;
    }
    function paintGrid() {
        if (!teacher || closed) return;
        const rows = filtered();
        page = Math.min(page, Math.max(0, Math.ceil(rows.length / 40) - 1));
        const narrowed = Boolean(fields.search.value.trim() || fields.filter.value);
        const membersByCategory = new Map(Array.from(DISPUTE_LABELS.keys(), key => [key, []]));
        const ordinary = [];
        for (const row of rows) {
            const category = disputeCategory(row);
            (category ? membersByCategory.get(category) : ordinary).push(row);
        }
        const pageStart = page * 40;
        const onPage = (members, offset) => members.slice(Math.max(0, pageStart - offset), Math.max(0, pageStart + 40 - offset));
        const groups = [];
        let disputedCount = 0;
        for (const [category, members] of membersByCategory) {
            const visible = onPage(members, disputedCount);
            if (visible.length) groups.push(renderDisputeGroup(category, members, visible, narrowed));
            disputedCount += members.length;
        }
        disputedArea.hidden = !groups.length;
        disputedHeading.textContent = `出勤争议 · ${narrowed ? '当前筛选' : '全班'} ${disputedCount} 人`;
        disputeGroups.replaceChildren(...groups);
        grid.replaceChildren(...onPage(ordinary, disputedCount).map(row => studentCard(row, null)));
        if (!rows.length) grid.append(createContent('empty', { title: '没有匹配的学生', body: '可切换筛选或搜索条件。' }));
        pager.replaceChildren(button('上一页', () => { page--; paintGrid(); }, 'ghost'), node('span', '', `${rows.length} 人 · 第 ${page + 1} / ${Math.max(1, Math.ceil(rows.length / 40))} 页`), button('下一页', () => { page++; paintGrid(); }, 'ghost'));
        pager.firstChild.disabled = page <= 0; pager.lastChild.disabled = (page + 1) * 40 >= rows.length;
        pager.hidden = rows.length <= 40;
        paintSelection();
    }
    batch.addEventListener('toggle', () => listPane.querySelectorAll('.la-student-select').forEach(n => n.hidden = !batch.open));
    function paintSelection() {
        count.textContent = `已选择 ${selected.size} 人`;
        bulk.hidden = selected.size === 0;
        bulk.querySelector('.lq-bulk-bar__count').textContent = `已选择 ${selected.size} 人`;
        apply.disabled = busy || !selected.size || !canEdit();
    }
    async function applySelected() {
        if (!fields.reason.value.trim()) { fields.reason.reportValidity(); return; }
        const records = [...selected].map(([student_id, revision]) => ({ student_id, revision, status: fields.status.value }));
        await mutate(async () => {
            const result = await call(`/rounds/${round.id}/records`, { method: 'PATCH', body: { records, reason: fields.reason.value.trim() } });
            const conflicts = [];
            for (const item of result.results || []) { if (item.result === 'updated') selected.delete(item.student_id); else conflicts.push(item.student_id); }
            round = result.round; paint();
            if (conflicts.length) setNotice(`${conflicts.length} 人的版本发生冲突。选择与理由已保留；请核对详情后重新选择该生，再提交。`, true);
            else { fields.reason.value = ''; dirty = false; setNotice('所选学生的签到状态已更新。'); }
            if (focusedStudent) await showDetail(focusedStudent);
        });
    }
    async function load({ preserveNotice = false, signal, targetRoundId = attendanceId } = {}) {
        if (mountHistory && !targetRoundId) return;
        const generation = ++epoch;
        const result = await call(teacher ? (targetRoundId ? `/rounds/${targetRoundId}` : `/sessions/${lesson}`) : `/sessions/${lesson}/me`, { signal });
        if (closed || generation !== epoch) return;
        if (teacher) {
            if (mountHistory) {
                if (Number(result.id) !== targetRoundId) throw new Error('点名轮次已变化，请重新读取。');
                if (round && round.id !== targetRoundId) {
                    selected.clear(); recordDrafts.clear(); dirty = false;
                    page = 0; batch.open = false; fields.reason.value = ''; fields.search.value = '';
                    fields.status.value = 'PRESENT'; fields.filter.value = ''; fields.sort.value = '';
                    dropdowns.forEach(binding => binding.refresh());
                }
                attendanceId = targetRoundId;
            }
            data = { round:result, policy:result.policy, session };
            round = result;
            if (lesson && round && Number(round.session_id) !== lesson) throw new Error('指定点名不属于本课次，未改选其他课次。');
        } else { data = result; round = result.round; if (studentId && result.student_id !== Number(studentId)) throw new Error('此签到链接不属于当前账号。'); if (attendanceId && round?.id !== Number(attendanceId)) throw new Error('指定点名已变更，请从本人课次记录核对。'); }
        paint();
        if (!preserveNotice) setNotice('');
        if (focusedStudent && teacher && !detailDirty) await showDetail(focusedStudent);
    }
    async function openHistoryRound(id) {
        if (closed || busy || detailHandle || externalOpen) return false;
        if (round?.id === id) return true;
        if ((dirty || selected.size) && !await confirmDialog({ title: '切换并放弃未提交内容？',
            message: '已保存的点名记录会保留。', confirmLabel: '切换记录', danger: true }, { parentLayer: handle })) return false;
        if (closed) return false;
        shell.inert = true;
        try {
            await load({ targetRoundId: id });
            if (!closed) shell.hidden = false;
            return !closed;
        } finally { shell.inert = false; }
    }
    function paintHeadingState() {
        if (round?.context?.backfill_window) { headingState.replaceChildren(chip('已点名 · 课后补录')); return; }
        const schoolRegister = round?.state === 'published' && round?.context?.time_source === 'school_register';
        const label = schoolRegister ? '已点名 · 智慧课堂登记' : '';
        headingState.replaceChildren(chip(label || ROUND_LABELS[round?.state] || '尚未开启'));
    }
    function paintClock() {
        const now = clock?.now();
        const historical = round?.context?.backfill_window;
        if (historical) {
            elapsed.hidden = false;
            elapsed.textContent = `补录依据时段 · ${time(historical.starts_at_ms)}–${time(historical.ends_at_ms)}（北京时间）`;
            return;
        }
        const start = Number(round?.actual_started_at_ms || round?.starts_at_ms);
        elapsed.hidden = !Number.isFinite(start) || !start || round?.context?.time_source === 'school_register';
        if (elapsed.hidden) return;
        const stopped = !['running', 'scheduled'].includes(round.state), end = Number(round.ended_at_ms || round.actual_ends_at_ms || round.ends_at_ms);
        const through = stopped && end ? end : now;
        const label = through == null ? '正在校准服务器时间' : round.state === 'scheduled' && through < start ? '尚未开始' : `${stopped ? '本次记录' : '已上课'} ${Math.floor(Math.max(0, through - start) / 60000)} 分钟`;
        const startLabel = round.context?.time_source === 'server_actual' ? '实际开始' : '原记录窗口开始';
        const networkLabel = teacher ? ` · ${round.policy?.enforce_network === false ? '不限 IP' : '限定课堂网段'}` : '';
        const text = `${label} · ${startLabel} ${time(start)}${stopped && end ? ` · 结束 ${time(end)}` : ''}（北京时间）${networkLabel}`;
        if (elapsed.textContent !== text) elapsed.textContent = text;
    }
    function paint() {
        // Preserve the nested layer's trigger, focus and configuration draft
        // if a parent request that started earlier completes behind it.
        if (externalOpen || detailHandle || (historyLayer && historyLayer.root.isConnected)) return;
        const context = historyOnly ? round?.context || {} : session || {};
        const originalClasses = [...new Set((round?.records||[]).map(r=>r.class_name).filter(Boolean))];
        const classLabel = context.class_name || context.teaching_class_name || (historyOnly ? originalClasses.slice(0,8).join('、') + (originalClasses.length>8?` 等 ${originalClasses.length} 个班`:'') : '');
        const lessonMeta = [context.session_date, context.academic_section_text || context.section_text, classLabel].filter(Boolean).join(' ');
        const originalLesson = historyOnly && (round?.history_only || context.merged_from);
        heading.replaceChildren(node('h3', '', context.detail_title || context.session_title || context.title || context.course_name || '历史点名'), node('p', '', originalLesson ? `${lessonMeta} · 原课次` : lessonMeta), headingState, elapsed);
        paintHeadingState(); paintClock();
        if (!teacher) { paintStudent(); return; }
        const counts = round?.summary?.counts || {};
        const reviewStat = round?.state === 'published' && !counts.PENDING ? ['争议', round.summary?.disputed || 0] : ['待确认', counts.PENDING || 0];
        summary.replaceChildren(...[['出勤', counts.PRESENT || 0], reviewStat, ['应到', round?.summary?.expected ?? '—'], ['免考勤', round?.summary?.exempt ?? 0]].map(([label, value]) => createContent('card', { title: label, variant: 'stat', value })));
        stateCounts.replaceChildren(...RECORDED_ATTENDANCE_STATES.filter(([key]) => key !== 'PRESENT' && counts[key] > 0).map(([key, label]) => chip(`${label} ${counts[key]} 人`, attendanceTone(key))));
        actions.replaceChildren(); secondaryActions.replaceChildren(button('刷新记录', () => load().catch(fail)), button('学期签到统计', openDashboard));
        if (!mountHistory) secondaryActions.append(button('历史点名', openHistory));
        if (round) secondaryActions.append(button('查看学校同步记录', event => showExternal(event).catch(fail)));
        content.hidden = !round; summary.hidden = !round; stateCounts.hidden = !round;
        if (round) paintGrid(); else grid.replaceChildren();
        paintSelection();
        if (busy) setBusy(true);
    }
    function clearDetailTips() { detailTips.forEach(t => t.destroy()); detailTips = []; }
    function metricCell(label, value) {
        const cell = node('div', 'la-metric-cell');
        cell.append(node('span', 'la-metric-cell__label', label), node('strong', 'la-metric-cell__value', value));
        return cell;
    }
    function buildMetricsStrip(record) {
        const facts = record.evidence || {};
        const strip = node('div', 'la-metrics-strip');
        strip.append(
            metricCell('平台登录', `${facts.login?.successful_count ?? '—'} 次 · ${facts.login?.distinct_ip_count ?? '—'} IP`),
            metricCell('登录跨度', shortDuration(metricValue(record, 'access'))),
            metricCell('访问 / 操作', `${facts.classroom_access?.page_view_count ?? '—'} / ${facts.classroom_access?.operation_record_count ?? '—'}`),
            metricCell('有效学习', shortDuration(metricValue(record, 'learning'))),
        );
        return strip;
    }
    function buildDecisionFacts(record) {
        const facts = record.evidence || {};
        const dl = node('dl', 'la-decision-facts');
        const add = (label, value) => { if (value !== undefined && value !== null && value !== '') dl.append(node('dt', '', label), node('dd', '', String(value))); };
        add('系统说明', record.reason || '暂无');
        add('首次接入', time(record.first_seen_ms));
        add('末次接入', time(record.last_seen_ms));
        if (record.metrics?.access_observation_count != null) add('接入佐证', `${record.metrics.access_observation_count} 条`);
        add('采集状态', HEALTH_LABELS[facts.collection?.status] || '');
        const network = facts.network_access;
        if (network) {
            if (network.first_ip || network.last_ip) add('接入 IP', [network.first_ip, network.last_ip && network.last_ip !== network.first_ip ? network.last_ip : ''].filter(Boolean).join(' → '));
            if (network.distinct_ips?.length > 1) add('全部 IP', network.distinct_ips.slice(0, 12).join('、'));
        }
        return dl;
    }
    function buildCompactHistory(history) {
        const list = node('div', 'la-history-list');
        for (const row of history || []) {
            const item = node('div', 'la-history-row');
            const date = String(row.context?.session_date || '').slice(5);
            const title = row.context?.detail_title || row.context?.session_title || '历史课次';
            item.append(
                node('span', 'la-history-row__title', [date, title].filter(Boolean).join(' · ')),
                createComponent('chip', { label: row.status_label || statusLabel(row.status), tone: attendanceTone(row.status), size: 'sm' }),
            );
            list.append(item);
        }
        return list;
    }
    async function showDetail(id, detailTrigger) {
        focusedStudent = Number(id); const generation = ++detailEpoch;
        correction?.destroy(); correction = null; detailBusy = false; clearDetailTips();
        if (!detailHandle) {
            detail.replaceChildren(createComponent('progress', { label: '读取学生记录' }));
            const release = () => { detailEpoch++; correction?.destroy(); correction = null; clearDetailTips(); focusedStudent = null; detailHandle = null; detailDirty = detailBusy = false; detailDropdowns.forEach(d => d.destroy()); detailDropdowns = []; recordDrafts.delete(Number(id)); if (!closed) { paint(); queueMicrotask(() => { if (!closed && getLayerSystem(document).top() === handle) listPane.querySelector(`[data-student-id="${Number(id)}"] .la-student-open`)?.focus({ preventScroll: true }); }); } };
            detailHandle = openDialog({ title: '出勤扭转', body: detail, size: 'md' }, { trigger: detailTrigger || handle.root.querySelector('button'), parentLayer: handle,
                beforeClose: async () => !busy && !detailBusy && (!detailDirty || await confirmDialog({ title: '放弃本次改签草稿？', message: '已保存的签到状态不受影响。', confirmLabel: '放弃修改', danger: true }, { parentLayer: detailHandle })), onClose: release, onDestroy: release });
            detailHandle.root.classList.add('la-dialog', 'la-turn-dialog');
        }
        try {
            const value = await call(`/rounds/${round.id}/students/${id}`);
            if (closed || generation !== detailEpoch) return;
            detailDropdowns.forEach(d => d.destroy()); detailDropdowns = [];
            clearDetailTips();

            // Header: Student identity + current status chip + icon reload
            const head = node('header', 'la-turn-head');
            const who = node('div', 'la-turn-who');
            who.append(node('h3', '', value.record.name));
            const sub = [value.record.student_number, value.record.class_name].filter(Boolean).join(' · ');
            if (sub) who.append(node('small', 'la-muted', sub));
            const headRight = node('div', 'la-turn-head__actions');
            let statusBadge = createComponent('chip', { label: value.record.status_label || statusLabel(value.record.status), tone: attendanceTone(value.record.status), size: 'sm' });
            const reloadBtn = createComponent('button', { label: '', icon: 'refresh-cw', variant: 'ghost', size: 'sm', attrs: { 'aria-label': '重新读取最新记录' } });
            reloadBtn.addEventListener('click', () => { if (!detailBusy && !busy) void showDetail(id); });
            detailTips.push(bindTooltip(reloadBtn, { text: '重新读取最新记录' }, { observeRemoval: false }));
            headRight.append(statusBadge, reloadBtn);
            head.append(who, headRight);

            // Compact evidence strip + collapsed detail facts & recent history
            let metricsStrip = buildMetricsStrip(value.record);
            const more = node('details', 'lq-collapsible la-details-compact');
            const moreSummary = node('summary', 'lq-collapsible__summary');
            const moreChevron = node('span', 'lq-collapsible__indicator');
            moreChevron.setAttribute('aria-hidden', 'true');
            moreChevron.append(createIcon('chevron-down'));
            moreSummary.append(node('span', '', '佐证与历史记录'), moreChevron);
            more.append(moreSummary);
            const moreContent = node('div', 'lq-collapsible__content la-turn-more');
            let factsDl = buildDecisionFacts(value.record);
            moreContent.append(factsDl);
            if (value.history?.length) {
                moreContent.append(node('h4', 'la-section-label', '近期同课记录'), buildCompactHistory(value.history));
            }
            more.append(moreContent);

            detail.replaceChildren(head);
            if (canEdit()) {
                const edit = node('section', 'la-record-edit');
                const intentKey = `${round.id}:${id}`; if (!correctionIntents.has(intentKey)) correctionIntents.set(intentKey, {});
                const current = () => !closed && generation === detailEpoch;
                correction = mountStudentCorrection({ host: edit, endpoint: `${base}/rounds/${round.id}/external/students/${id}`,
                    record: value.record, field, request: call, initialDraft: recordDrafts.get(Number(id)), intentState: correctionIntents.get(intentKey),
                    editable: () => current() && canEdit(), parentBusy: () => busy, getLayer: () => detailHandle,
                    onBusy: state => { if (current()) { detailBusy = state; reloadBtn.disabled = state || busy; } },
                    onDirty: state => { if (current()) detailDirty = state; },
                    onDraft: draft => { if (current()) { if (draft) recordDrafts.set(Number(id), draft); else recordDrafts.delete(Number(id)); } },
                    onSaved: response => {
                        if (!current()) return;
                        round = response.round || round;
                        Object.assign(value.record, response.record);
                        const nextBadge = createComponent('chip', { label: value.record.status_label || statusLabel(value.record.status), tone: attendanceTone(value.record.status), size: 'sm' });
                        statusBadge.replaceWith(nextBadge); statusBadge = nextBadge;
                        const nextMetrics = buildMetricsStrip(value.record);
                        metricsStrip.replaceWith(nextMetrics); metricsStrip = nextMetrics;
                        const nextFacts = buildDecisionFacts(value.record);
                        factsDl.replaceWith(nextFacts); factsDl = nextFacts;
                        document.dispatchEvent(new CustomEvent('classroom:attendance-changed'));
                    },
                    onReload: () => showDetail(id) });
                detail.append(edit);
            }
            detail.append(metricsStrip, more);
        } catch (error) {
            if (generation === detailEpoch) {
                clearDetailTips();
                const wrap = node('div', 'la-appeal-error');
                const message = node('p', 'la-notice', error.message || '读取失败，请重试。');
                message.setAttribute('role', 'alert');
                const retry = createComponent('button', { label: '', icon: 'refresh-cw', variant: 'soft', size: 'sm', attrs: { 'aria-label': '重试读取详情' } });
                retry.addEventListener('click', () => { void showDetail(id); });
                detailTips.push(bindTooltip(retry, { text: '重试读取详情' }, { observeRemoval: false }));
                wrap.append(message, retry);
                detail.replaceChildren(wrap);
            }
        }
    }
    function paintStudent() {
        if (!round && data?.planned_leave) {
            heading.hidden = false;
            headingState.replaceChildren(chip('请假已登记', 'info'));
            listPane.hidden = summary.hidden = stateCounts.hidden = true;
            actions.replaceChildren(button('刷新本人记录', () => load().catch(fail)));
            detail.replaceChildren(chip(data.status_label || statusLabel(data.status), 'info'), node('p', '', data.message || '请假记录将在本课考勤中自动登记。'));
            return;
        }
        if (!round || data?.status === 'NOT_STARTED' || round.state === 'void') { detail.replaceChildren(); heading.hidden = true; document.dispatchEvent(new CustomEvent('classroom:attendance-changed')); void getLayerSystem(document).close(handle, 'unavailable'); return; }
        listPane.hidden = true; summary.replaceChildren(); actions.replaceChildren(button('刷新本人记录', () => load().catch(fail)), button('本学期签到', openDashboard));
        detail.replaceChildren(node('h3', '', '我的签到'), chip(data?.status_label || (data?.status === 'NOT_STARTED' ? '尚未开启' : statusLabel(data?.status)), attendanceTone(data?.status)), node('p', '', data?.message || '暂无本课签到结果。'));
        if (!round) return;
        if (data.basis_available && data.student_id) {
            const version = JSON.stringify([data.student_id,round.id,round.revision,round.ends_at_ms,data.revision,data.status]);
            if (!studentBasis) studentBasis = createDecisionBasis({offeringId:offering,sessionId:lesson,studentId:data.student_id,open:data.status === 'PENDING'});
            else if (studentBasisVersion !== version) studentBasis.refresh();
            studentBasisVersion = version;
            detail.append(studentBasis.root);
        } else {
            detail.append(node('p', '', `点名结束：${time(round.ended_at_ms || round.ends_at_ms)}`), node('p', '', `平台有效学习：${duration(data.participation?.measured_seconds)}。听讲与外部实践不以此判定。`));
        }
        if (data.appeal) detail.append(node('p', '', data.appeal.status === 'pending' ? '签到申诉正在处理中。' : '本次申诉已处理，可在通知中查看结果。'));
        const existingReason = fields.appealReason?.value || '';
        const f = field('textarea', '申诉说明', existingReason, { rows: 3, required: true, maxLength: 1000 }); fields.appealReason = f.control;
        const submit = button('提交签到申诉', () => mutate(async () => { if (!f.control.value.trim()) { f.control.reportValidity(); return; } await call(`/rounds/${round.id}/appeals`, { method: 'POST', body: { reason: f.control.value.trim() } }); dirty = false; f.control.value = ''; await load({ preserveNotice: true }); setNotice('申诉已提交，老师处理后会通知你。'); }), 'prominent');
        submit.disabled = !data.can_appeal; submit.dataset.laDisabled = String(!data.can_appeal);
        detail.append(f.wrapper, submit, node('p', '', data.can_appeal ? '仅提交本人的签到说明。已受理申诉会继续处理。' : '点名结束并开放申诉后可提交；作废轮次和已过期记录不开放新申诉。'));
    }
    async function openHistory(event) {
        const trigger = event.currentTarget;
        trigger.disabled = true;
        try {
            const mod = await import('./login_attendance_history.js');
            if (!closed && trigger.isConnected) historyLayer = mod.openAttendanceHistory({ classOfferingId: offering, trigger, preferredRoundId: round?.id });
        } catch (error) { fail(error); }
        finally { if (trigger.isConnected) trigger.disabled = busy; }
    }
    async function openDashboard(event) { const trigger=event.currentTarget; trigger.disabled=true; try { const mod=await import('./attendance_dashboard.js'); if(!closed&&trigger.isConnected)mod.openAttendanceDashboard({classOfferingId:offering,userRole,trigger}); } catch(error){fail(error);} finally{if(trigger.isConnected)trigger.disabled=busy;} }
    async function showExternal(event) { const trigger=event.currentTarget; trigger.disabled=true; try { externalCleanup?.(); const mod = await import('./login_attendance_sync.js'); if (!closed && trigger.isConnected) { externalOpen = true; externalCleanup = mod.openAttendanceSync({ base: `${base}/rounds/${round.id}/external`, round, trigger, parentLayer: handle, readOnly: historyOnly || !isCurrent() || round.state === 'void', onClose: () => { externalOpen = false; externalCleanup = null; } }); } } catch(error) { externalOpen = false; throw error; } finally {if(trigger.isConnected)trigger.disabled=busy;} }
    fields.search.addEventListener('input', () => { page = 0; paintGrid(); }); fields.filter.addEventListener('change', () => { page = 0; paintGrid(); }); fields.sort.addEventListener('change', () => { page = 0; paintGrid(); });
    shell.addEventListener('input', event => {
        if (![fields.search, fields.filter, fields.sort].includes(event.target)) dirty = true;
    });
    listPane.hidden = !teacher; secondary.hidden = !teacher;
    let dropdowns = [];
    let poll;
    function cleanup() { if (closed) return; closed = true; epoch++; detailEpoch++; studentBasis?.destroy(); historyNavigation?.destroy(); poll?.dispose(); clock?.destroy(); correction?.destroy(); clearDetailTips(); detailHandle?.destroy(); dropdowns.forEach(d => d.destroy()); detailDropdowns.forEach(d => d.destroy()); externalCleanup?.(); cancelRequests.forEach(c => c.abort()); active.delete(key); }
    const parent = getLayerSystem(document).top();
    handle = openDialog({ title: mountHistory ? '历史点名' : teacher ? (historyOnly ? '历史点名详情' : '自动点名') : '我的签到', body, size: 'xl' }, { trigger, ...(parent?.root.contains(trigger) ? { parentLayer: parent } : {}),
        beforeClose: async () => !busy && (!dirty || await confirmDialog({ title: '关闭并放弃未提交内容？', message: '已保存的签到记录不会受影响。', confirmLabel: '关闭', danger: true }, { parentLayer: handle })), onClose: cleanup, onDestroy: cleanup });
    handle.root.classList.add('la-dialog');
    clock = createAttendanceClock({ active: () => !closed && !document.hidden && getLayerSystem(document).top() === handle, onTick: paintClock });
    dropdowns = enhanceDropdowns(shell);
    const controller = { handle, refresh: load, destroy: () => handle.destroy() }; active.set(key, controller);
    poll = createAmbientPoll(async signal => { if (!busy && !dirty) { try { await load({ preserveNotice: true, signal }); } catch (error) { fail(error); throw error; } } }, { intervalMs: 15000, active: () => !closed && !historyOnly && !document.hidden && getLayerSystem(document).top() === handle && !busy && !dirty });
    if (mountHistory) historyNavigation = mountHistory({ host: historyHost, request: call, openRound: openHistoryRound, preferredRoundId: safeId(attendanceId) });
    else load().catch(fail);
    if (!historyOnly) poll.start(15000);
    return controller;
}
