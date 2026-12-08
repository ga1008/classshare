import { comparisonProgress, finishComparison, observeComparison } from './attendance_comparison_feedback.js';
import { reviewComparisonAlignment } from './attendance_comparison_alignment.js';
import { toast } from './lq/toast.js';
import { createClientId } from './api.js';
import { comparisonBase, comparisonRequest } from './attendance_comparison_jobs.js';
import { createAmbientPoll } from './ambient_poll.js';
import { openDialog } from './lq/dialogs.js';
import { getLayerSystem } from './lq/layer.js';
import { createDomainButton } from './lq/domain-controls.js';
import { createForm } from './lq/forms.js';
import { createComponent } from './lq/components.js';
import { RECORDED_ATTENDANCE_STATES } from './login_attendance_states.js';
import { openComparisonSheet, runComparisonAction } from './attendance_comparison.js';

const labels = new Map([...RECORDED_ATTENDANCE_STATES, ['PENDING', '不确定'], ['EXEMPT', '免考勤']]);
const dialogs = new Map();
const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
};

function hasNonPresent(person) {
    if (person.differences) return true;
    for (const side of [person.local, person.online]) {
        for (const [status, total] of Object.entries(side || {})) {
            if (status !== 'PRESENT' && Number(total) > 0) return true;
        }
    }
    return false;
}

function column(title, counts, sideKind) {
    const side = el('span', `lat-column lat-column--${sideKind}`), entries = Object.entries(counts || {});
    const heading = el('small', `lat-column__tag lat-column__tag--${sideKind}`, title);
    const values = el('span', 'lat-column__values', entries.map(([status, total]) =>
        `${labels.get(status) || status} ${total}`).join(' · ') || '暂无记录');
    side.append(heading, values);
    return side;
}

export function mountTermAttendance(host, offering, parent = () => null) {
    const header = el('div', 'lad-header'), heading = el('div', 'la-heading');
    const tools = el('div', 'la-actions'), progress = el('div', 'lat-progress');
    const notice = el('div', 'la-notice'), list = el('div', 'lat-students');
    const filterBar = el('div', 'lat-filters');
    const field = createForm('input', { id: `lat-search-${createClientId()}`, type: 'search', label: '搜索姓名、学号或班级', placeholder: '搜索姓名、学号或班级' });
    const input = field.querySelector('input');
    const filterChips = el('div', 'lat-filter-pills');
    const diffChip = createComponent('chip', { label: '有差异 0', kind: 'filter', tone: 'warning', pressed: false, size: 'sm' });
    const nonPresentChip = createComponent('chip', { label: '含非出勤 0', kind: 'filter', tone: 'neutral', pressed: false, size: 'sm' });
    filterChips.append(diffChip, nonPresentChip);
    filterBar.append(field, filterChips);
    const legend = el('p', 'lat-legend', '左列本地线下，右列线上智慧课堂；点击学生查看对比明细。');
    const more = createDomainButton({ label: '显示更多', variant: 'ghost' });
    let readGeneration = 0;
    let data, busy = false, active = false, destroyed = false, refreshPending = false, limit = 48, request;
    let onlyDifferences = false, onlyNonPresent = false;
    function action(icon, label, tip, fn) {
        const node = createComponent('button', { icon, label, variant: 'glass', size: 'sm' });
        if (tip) {
            node.dataset.explain = '';
            node.dataset.explainText = tip;
            node.dataset.explainDelay = '400';
        }
        node.addEventListener('click', () => { if (!busy) void fn(node); });
        tools.append(node);
        return node;
    }
    function gate(value) {
        busy = value;
        host.setAttribute('aria-busy', String(value));
        host.querySelectorAll('button').forEach(node => { node.disabled = value; });
    }
    function paint() {
        if (!data) return;
        const selected = document.activeElement?.dataset?.termStudent;
        const q = input.value.trim().toLocaleLowerCase();
        const diffStudents = data.students.filter(p => p.differences > 0).length;
        const nonPresentStudents = data.students.filter(hasNonPresent).length;
        const people = data.students.filter(p =>
            (!onlyDifferences || p.differences > 0)
            && (!onlyNonPresent || hasNonPresent(p))
            && [p.name, p.student_number, p.class_name].join(' ').toLocaleLowerCase().includes(q),
        );
        heading.replaceChildren(
            el('strong', '', data.offering.course_name),
            el('small', '', [
                data.offering.semester,
                `${data.session_count} 课次`,
                `${data.students.length} 人`,
                diffStudents ? `${diffStudents} 人有差异` : '全班两端一致',
            ].filter(Boolean).join(' · ')),
        );
        diffChip.setAttribute('aria-pressed', String(onlyDifferences));
        diffChip.classList.toggle('is-selected', onlyDifferences);
        diffChip.querySelector('.lq-chip__label').textContent = `有差异 ${diffStudents}`;
        diffChip.removeAttribute('aria-label');
        nonPresentChip.setAttribute('aria-pressed', String(onlyNonPresent));
        nonPresentChip.classList.toggle('is-selected', onlyNonPresent);
        nonPresentChip.querySelector('.lq-chip__label').textContent = `含非出勤 ${nonPresentStudents}`;
        nonPresentChip.removeAttribute('aria-label');

        const cards = people.slice(0, limit).map(p => {
            const card = createDomainButton({ kind: 'choice', className: 'lat-person', attrs: {
                'data-lq-shape': 'surface', 'aria-haspopup': 'dialog', 'data-term-student': String(p.student_id),
                ...(p.differences ? { 'data-different': 'true' } : {}),
            } });
            const identity = el('span', 'lat-identity'), pair = el('span', 'lat-pair');
            identity.append(el('strong', '', p.name));
            if (p.differences) {
                identity.append(createComponent('chip', { label: `${p.differences} 处差异`, tone: 'warning', size: 'sm' }));
            } else if (hasNonPresent(p)) {
                identity.append(createComponent('chip', { label: '一致 · 非出勤', tone: 'info', size: 'sm' }));
            }
            pair.append(column('本地 · 线下', p.local, 'local'), column('在线 · 智慧课堂', p.online, 'online'));
            card.append(identity, el('small', 'lat-meta', [p.student_number, p.class_name].filter(Boolean).join(' · ')), pair);
            card.disabled = busy;
            card.addEventListener('click', () => openComparisonSheet({ classOfferingId: offering, studentId: p.student_id,
                trigger: card, parentLayer: parent(), onChanged: changed }));
            return card;
        });
        list.replaceChildren(...cards);
        if (!cards.length) list.append(el('p', 'lat-empty', onlyDifferences ? '当前没有存在差异的学生' : onlyNonPresent ? '当前没有含非出勤记录的学生' : q ? '没有匹配的学生' : '暂无课程成员'));
        more.hidden = people.length <= limit;
        if (selected) list.querySelector(`[data-term-student="${Number(selected)}"]`)?.focus({ preventScroll: true });
    }
    async function read(signal) {
        const generation = ++readGeneration;
        const result = await comparisonRequest(comparisonBase(offering), { signal });
        if (!signal.aborted && active && !destroyed && generation === readGeneration) { data = result; paint(); }
    }
    async function perform(sync = false) {
        if (!active || busy || destroyed) return;
        refreshPending = false;
        const controller = new AbortController();
        request = controller;
        retry.hidden = true;
        notice.textContent = '';
        notice.setAttribute('role', 'status');
        gate(true);
        progress.replaceChildren(createComponent('progress', { label: sync ? '正在刷新智慧课堂' : '正在读取签到统计' }));
        try {
            let existingJob;
            if (!sync) {
                const [, activeJob] = await Promise.all([read(controller.signal),
                    comparisonRequest(comparisonBase(offering) + '/jobs/active', { signal: controller.signal })]);
                existingJob = activeJob.job;
            }
            if (sync || existingJob) {
                const watch = observeComparison({ sessionId: existingJob?.session_id, update: () => read(controller.signal) });
                const result = await runComparisonAction({ classOfferingId: offering, action: existingJob?.action || 'refresh',
                    sessionId: existingJob?.session_id, studentId: existingJob?.student_id,
                    sessionIds: existingJob?.session_ids, studentIds: existingJob?.student_ids, existingJob, signal: controller.signal,
                    onProgress: job => {
                        if (controller.signal.aborted || destroyed) return;
                        progress.replaceChildren(comparisonProgress(job, '正在更新签到记录')); watch(job);
                    } });
                if (controller.signal.aborted) return;
                finishComparison(result, { offeringId: offering, sessionId: existingJob?.session_id,
                    parentLayer: parent(), trigger: refreshButton,
                    align: (id, trigger, owner, onReviewed) => reviewComparisonAlignment({ offeringId: offering, sessionId: id, trigger, onReviewed,
                        parentLayer: owner, signal: controller.signal, onMatched: () => { void read(controller.signal).catch(() => {
                            if (!controller.signal.aborted) toast('签到统计暂时无法读取。', { tone: 'warning' });
                        }); } }) });
                await read(controller.signal).catch(() => {
                    if (!controller.signal.aborted) toast('签到统计暂时无法读取。', { tone: 'warning', duration: 3000,
                        action: { label: '重新读取', onClick: () => perform() } });
                });
            }
        } catch (error) {
            if (!controller.signal.aborted && !destroyed) {
                if (sync) {
                    toast(error.message || '同步未完成，请重试。', { tone: 'danger', duration: 3000 });
                    await read(controller.signal).catch(() => {});
                } else {
                    retry.hidden = false;
                    notice.setAttribute('role', 'alert');
                    notice.textContent = error.message || '签到读取失败';
                }
            }
        } finally {
            if (!destroyed && request === controller) { progress.replaceChildren(); gate(false); resume(); }
        }
    }
    function resume() {
        const layer = getLayerSystem(document).top();
        if (active && refreshPending && (!layer || layer === parent()) && !busy) void perform();
    }
    function changed() { refreshPending = true; resume(); }
    const poll = createAmbientPoll(read, { intervalMs: 60000, timeoutMs: 20000, active: () => {
        const top = getLayerSystem(document).top();
        return active && !document.hidden && !busy && data?.pending_local && (!top || top === parent());
    } });
    poll.start(60000);
    const refreshButton = action('refresh-cw', '刷新智慧课堂', '从智慧课堂重新拉取本学期全部课次的最新点名记录', () => perform(true));
    action('calendar', '学期日历', '按月日历查看或补录课次出勤记录', async node => {
        const { openAttendanceCalendar } = await import('./attendance_calendar.js');
        if (node.isConnected && active) openAttendanceCalendar({ classOfferingId: offering, trigger: node, parentLayer: parent() });
    });
    const archive = createComponent('button', { icon: 'archive', label: '原件归档', variant: 'ghost', size: 'sm',
        href: `/manage/archive/attendance-reports?offering=${offering}`, attrs: { title: '查看或管理签到原件归档' } });
    tools.append(archive);
    diffChip.addEventListener('click', () => { onlyDifferences = !onlyDifferences; if (onlyDifferences) onlyNonPresent = false; limit = 48; paint(); });
    nonPresentChip.addEventListener('click', () => { onlyNonPresent = !onlyNonPresent; if (onlyNonPresent) onlyDifferences = false; limit = 48; paint(); });
    more.addEventListener('click', () => { limit += 48; paint(); });
    input.addEventListener('input', () => { limit = 48; paint(); });
    // A failed initial read can be retried locally without starting a school job.
    const retry = createDomainButton({ label: '重试', variant: 'ghost' });
    retry.hidden = true;
    retry.addEventListener('click', () => perform());
    progress.setAttribute('aria-live', 'polite'); notice.setAttribute('role', 'status');
    header.append(heading, tools);
    host.classList.add('la-workspace', 'lat-workspace'); host.replaceChildren(header, filterBar, legend, progress, notice, retry, list, more);
    more.hidden = true;
    document.addEventListener('classroom:attendance-changed', changed);
    document.addEventListener('focusin', resume);
    return {
        activate() { if (!active) { active = true; void perform(); } },
        deactivate() { active = false; readGeneration++; request?.abort(); },
        refresh: changed,
        destroy() { destroyed = true; active = false; poll.dispose(); request?.abort();
            document.removeEventListener('classroom:attendance-changed', changed); document.removeEventListener('focusin', resume); }
    };
}

export function openTermAttendance({ classOfferingId, trigger, sessionId, studentId }) {
    const owner = getLayerSystem(document).top(), parentLayer = owner?.root.contains(trigger) ? owner : null;
    if (sessionId || studentId) return openComparisonSheet({ classOfferingId, studentId, sessionId: studentId ? null : sessionId,
        trigger, parentLayer });
    if (dialogs.has(classOfferingId)) return dialogs.get(classOfferingId);
    const host = el('div'), cleanup = () => { control.destroy(); dialogs.delete(classOfferingId); };
    const handle = openDialog({ title: '课程签到统计', body: host, size: 'xl' }, { trigger, parentLayer, onClose: cleanup, onDestroy: cleanup });
    handle.root.classList.add('la-dialog');
    const control = mountTermAttendance(host, classOfferingId, () => handle);
    const dialog = { handle, refresh: control.refresh };
    dialogs.set(classOfferingId, dialog); control.activate();
    return dialog;
}
