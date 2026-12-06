import { comparisonProgress, finishComparison, observeComparison } from './attendance_comparison_feedback.js';
import { reviewComparisonAlignment } from './attendance_comparison_alignment.js';
import { toast } from './lq/toast.js';
import { comparisonBase, comparisonRequest } from './attendance_comparison_jobs.js';
import { createAmbientPoll } from './ambient_poll.js';
import { openDialog } from './lq/dialogs.js';
import { getLayerSystem } from './lq/layer.js';
import { createDomainButton } from './lq/domain-controls.js';
import { createForm } from './lq/forms.js';
import { createComponent } from './lq/components.js';
import { bindTooltip } from './lq/tooltips.js';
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

function column(title, counts) {
    const side = el('span', 'lat-column'), entries = Object.entries(counts);
    side.append(el('small', '', title), el('span', '', entries.map(([status, total]) =>
        `${labels.get(status) || status} ${total}`).join(' · ') || '—'));
    return side;
}

export function mountTermAttendance(host, offering, parent = () => null) {
    const header = el('div', 'lad-header'), heading = el('div', 'la-heading');
    const tools = el('div', 'la-actions'), progress = el('div', 'lat-progress');
    const notice = el('div', 'la-notice'), list = el('div', 'lat-students');
    const field = createForm('input', {id: `lat-search-${crypto.randomUUID()}`, type: 'search', label: '搜索姓名、学号或班级'});
    const input = field.querySelector('input');
    const more = createDomainButton({label: '显示更多', variant: 'ghost'});
    let readGeneration = 0;
    let data, busy = false, active = false, destroyed = false, refreshPending = false, limit = 48, request;
    const tooltips = [];
    function action(icon, label, fn) {
        const node = createComponent('button', {icon, variant: 'glass', size: 'sm', attrs: {'aria-label': label}});
        tooltips.push(bindTooltip(node, {text: label}, {observeRemoval: false}));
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
        const people = data.students.filter(p => [p.name, p.student_number, p.class_name].join(' ').toLocaleLowerCase().includes(q));
        heading.replaceChildren(el('strong', '', data.offering.course_name),
            el('small', '', [data.offering.semester, `${data.session_count} 课次`, `${data.students.length} 人`].filter(Boolean).join(' · ')));
        const cards = people.slice(0, limit).map(p => {
            const card = createDomainButton({kind: 'choice', className: 'lat-person', attrs: {
                'data-lq-shape': 'surface', 'aria-haspopup': 'dialog', 'data-term-student': String(p.student_id)}});
            const identity = el('span', 'lat-identity'), pair = el('span', 'lat-pair');
            identity.append(el('strong', '', p.name));
            if (p.differences) identity.append(createComponent('chip', {label: `${p.differences} 处差异`, tone: 'warning', size: 'sm'}));
            pair.append(column('本地', p.local), column('在线', p.online));
            card.append(identity, el('small', '', [p.student_number, p.class_name].filter(Boolean).join(' · ')), pair);
            card.disabled = busy;
            card.addEventListener('click', () => openComparisonSheet({classOfferingId: offering, studentId: p.student_id,
                trigger: card, parentLayer: parent(), onChanged: changed}));
            return card;
        });
        list.replaceChildren(...cards);
        if (!cards.length) list.append(el('p', '', q ? '没有匹配的学生' : '暂无课程成员'));
        more.hidden = people.length <= limit;
        if (selected) list.querySelector(`[data-term-student="${Number(selected)}"]`)?.focus({preventScroll: true});
    }
    async function read(signal) {
        const generation = ++readGeneration;
        const result = await comparisonRequest(comparisonBase(offering), {signal});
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
        progress.replaceChildren(createComponent('progress', {label: sync ? '正在刷新智慧课堂' : '正在读取签到统计'}));
        try {
            let existingJob;
            if (!sync) {
                const [, activeJob] = await Promise.all([read(controller.signal),
                    comparisonRequest(comparisonBase(offering) + '/jobs/active', {signal: controller.signal})]);
                existingJob = activeJob.job;
            }
            if (sync || existingJob) {
                const watch = observeComparison({sessionId:existingJob?.session_id,update:() => read(controller.signal)});
                const result = await runComparisonAction({classOfferingId: offering, action: existingJob?.action || 'refresh',
                    sessionId: existingJob?.session_id, studentId: existingJob?.student_id, existingJob, signal: controller.signal,
                    onProgress: job => {
                        if (controller.signal.aborted || destroyed) return;
                        progress.replaceChildren(comparisonProgress(job,'正在更新签到记录')); watch(job);
                    }});
                if (controller.signal.aborted) return;
                finishComparison(result,{offeringId:offering,sessionId:existingJob?.session_id,
                    parentLayer:parent(),trigger:refreshButton,
                    align:(id, trigger, owner, onReviewed) => reviewComparisonAlignment({offeringId:offering,sessionId:id,trigger,onReviewed,
                        parentLayer:owner,signal:controller.signal,onMatched:() => { void read(controller.signal).catch(() => {
                            if (!controller.signal.aborted) toast('签到统计暂时无法读取。',{tone:'warning'});
                        }); }})});
                await read(controller.signal).catch(() => {
                    if (!controller.signal.aborted) toast('签到统计暂时无法读取。', {tone:'warning',duration:3000,
                        action:{label:'重新读取',onClick:() => perform()}});
                });
            }
        } catch (error) {
            if (!controller.signal.aborted && !destroyed) {
                if (sync) {
                    toast(error.message || '同步未完成，请重试。',{tone:'danger',duration:3000});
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
    const poll = createAmbientPoll(read, {intervalMs: 60000, timeoutMs: 20000, active: () => {
        const top = getLayerSystem(document).top();
        return active && !document.hidden && !busy && data?.pending_local && (!top || top === parent());
    }});
    poll.start(60000);
    const refreshButton = action('refresh-cw', '刷新本学期全部智慧课堂记录', () => perform(true));
    action('calendar', '学期出勤日历', async node => {
        const {openAttendanceCalendar} = await import('./attendance_calendar.js');
        if (node.isConnected && active) openAttendanceCalendar({classOfferingId: offering, trigger: node, parentLayer: parent()});
    });
    const archive = createComponent('button', {icon: 'archive', variant: 'ghost', size: 'sm',
        href: `/manage/archive/attendance-reports?offering=${offering}`, attrs: {'aria-label': '签到原件归档', title: '签到原件归档'}});
    tools.append(archive);
    more.addEventListener('click', () => { limit += 48; paint(); });
    input.addEventListener('input', () => { limit = 48; paint(); });
    // A failed initial read can be retried locally without starting a school job.
    const retry = createDomainButton({label: '重试', variant: 'ghost'});
    retry.hidden = true;
    retry.addEventListener('click', () => perform());
    progress.setAttribute('aria-live', 'polite'); notice.setAttribute('role', 'status');
    header.append(heading, tools);
    host.classList.add('la-workspace', 'lat-workspace'); host.replaceChildren(header, field, progress, notice, retry, list, more);
    more.hidden = true;
    document.addEventListener('classroom:attendance-changed', changed);
    document.addEventListener('focusin', resume);
    return {
        activate() { if (!active) { active = true; void perform(); } },
        deactivate() { active = false; readGeneration++; request?.abort(); },
        refresh: changed,
        destroy() { destroyed = true; active = false; poll.dispose(); request?.abort(); tooltips.forEach(t => t.destroy());
            document.removeEventListener('classroom:attendance-changed', changed); document.removeEventListener('focusin', resume); }
    };
}

export function openTermAttendance({classOfferingId, trigger, sessionId, studentId}) {
    const owner = getLayerSystem(document).top(), parentLayer = owner?.root.contains(trigger) ? owner : null;
    if (sessionId || studentId) return openComparisonSheet({classOfferingId, studentId, sessionId: studentId ? null : sessionId,
        trigger, parentLayer});
    if (dialogs.has(classOfferingId)) return dialogs.get(classOfferingId);
    const host = el('div'), cleanup = () => { control.destroy(); dialogs.delete(classOfferingId); };
    const handle = openDialog({title: '课程签到统计', body: host, size: 'xl'}, {trigger, parentLayer, onClose: cleanup, onDestroy: cleanup});
    handle.root.classList.add('la-dialog');
    const control = mountTermAttendance(host, classOfferingId, () => handle);
    const dialog = {handle, refresh: control.refresh};
    dialogs.set(classOfferingId, dialog); control.activate();
    return dialog;
}
