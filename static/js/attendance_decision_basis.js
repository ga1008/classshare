import { createCollapsible, enhanceCollapsible } from './lq/collapsible.js';
import { createComponent } from './lq/components.js';
import { createClientId } from './api.js';
import { comparisonBase, comparisonRequest } from './attendance_comparison_jobs.js';
import { RECORDED_ATTENDANCE_STATES, attendanceTone } from './login_attendance_states.js';

const modes = {relaxed:'轻松',normal:'正常',strict:'严格',exceptional:'非常'};
const decisions = {manual:'人工登记',school_applied:'采用已核实的学校记录',exempt:'免考勤',automatic:'系统统计',
    historical:'已保存的点名记录',leave_student:'学生提交的假条',leave_teacher:'教师代交的假条',
    approved_appeal:'已核准申诉',school_checked_with_local_entry:'本地课堂参与记录与智慧课堂出勤共同佐证'};
const network = {unknown:'教师机房网段未核实',matched:'机房网段已匹配',unverified:'学生机房网络未核实'};
const sources = {business_operation:'业务操作',task_open:'进入作业或考试',learning_action:'学习交互',submission:'提交作业',
    classroom_response:'课堂应答',classroom_question:'课堂提问',help_signal:'课堂求助',group_discussion:'小组讨论',poll_ballot:'课堂投票',
    material_reading:'阅读课程资料',material_check:'课程资料微测作答'};
const missing = {activity_missing:'只有登录或访问，未观察到符合模式的课堂操作',network_unknown:'机房网络待核实',
    login_window:'未核实规定时段的登录',logout_window:'未核实规定时段的退出',activity_gap:'操作间隔超过 20 分钟',
    in_progress:'课次进行中，等待课堂时段结束',schedule_changed:'课次已调时，等待按新时段统计'};
const schoolStates = {observed:'已核验',cached:'已保存的学校记录',ambiguous:'本人学校记录有多条，须核对',
    no_student_record:'已读取本课，未取得本人唯一对应记录',no_verified_record:'当前无已核实在线记录'};
const schoolBadges = {observed:['已核验','success'],cached:['已保存记录','neutral'],ambiguous:['多条记录待核','warning'],
    no_student_record:['未查到本人','warning'],no_verified_record:['暂未核验','neutral']};
const schoolComparison = {
    verified_missing_local_entry:'学校出勤已核实。双方时段重合期间，缺少本人的登录、进入课堂、打开本课程资料或有效学习记录。',
    not_established:'在线记录为出勤，仍缺少可用于本地判定的独立佐证。',
    mode_requires_local_evidence:'当前统计模式要求本人的本地记录满足对应条件。'
};
const statuses = new Map([...RECORDED_ATTENDANCE_STATES,['PENDING','待确认'],['EXEMPT','免考勤']]);
const day = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'});
const clock = new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
const validTime = value => Number.isSafeInteger(value) && value > 0 && value <= 8640000000000000;
const time = value => validTime(value) ? clock.format(value) : '';
function interval(start,end) {
    if (!validTime(start) || !validTime(end)) return '';
    const first = day.format(start), last = day.format(end);
    return `${first} ${time(start)}–${last === first ? '' : last+' '}${time(end)}`;
}

function appendLine(facts, title, value) {
    if (!value) return;
    const label = document.createElement('dt'), item = document.createElement('dd');
    label.textContent = title;
    if (value instanceof Node) item.append(value);
    else item.textContent = value;
    facts.append(label, item);
}

function localPendingText(data) {
    const obs = data.observations;
    const gaps = data.uncertainty === 'collection_gap' && obs ? [
        obs.collection_gap && '本人操作采集有缺口', obs.retention_expired && '原始操作记录已过保留期',
        obs.login_count === 0 && obs.operation_count === 0 && !obs.class_entry_count && !obs.material_entry_count && !obs.measured_study_seconds && '本时段缺少本人的课堂参与记录'].filter(Boolean) : [];
    if (obs?.material_entry_count && obs.operation_count === 0 && (data.applied_mode || data.mode) === 'normal'
        && ['activity_missing','collection_gap'].includes(data.uncertainty)) {
        gaps.push('已打开本课程资料，缺少可核实的阅读进度或作答记录');
    }
    return gaps.length ? gaps.join('；') : missing[data.uncertainty] || data.uncertainty_label || '';
}

function populateLocalFacts(facts, data, { includePending = true } = {}) {
    const line = (title, value) => appendLine(facts, title, value);
    if (includePending) line('待核事项', localPendingText(data));
    line('统计模式', modes[data.mode] && `${modes[data.mode]}模式`);
    if (data.applied_mode && data.applied_mode !== data.mode) line('上次统计模式', modes[data.applied_mode] + '模式');
    line('课堂时段', interval(data.starts_at_ms, data.ends_at_ms) || '未取得完整课堂起止时间');
    const proof = data.source === 'school_leave' ? '智慧课堂已登记' + (statuses.get(data.school_leave_status) || '请假') : decisions[data.source];
    line('判定来源', [proof, data.school_proof === 'archive' && '已核验学校归档'].filter(Boolean).join(' · '));
    const obs = data.observations;
    if (obs) {
        const observation = (count, detail) => Number.isInteger(count) ? [`${count} 个时间点`, detail].filter(Boolean).join(' · ') : '';
        const first = time(obs.first_operation_ms), last = time(obs.last_operation_ms);
        const exceptional = (data.applied_mode || data.mode) === 'exceptional';
        if (exceptional) line('登录观察窗', interval(obs.login_window_start_ms, obs.login_window_end_ms));
        line('登录记录', observation(obs.login_count, time(obs.first_login_ms) && '首次 ' + time(obs.first_login_ms)));
        if (obs.class_entry_count) line('进入本课', observation(obs.class_entry_count, time(obs.first_class_entry_ms) && '首次 ' + time(obs.first_class_entry_ms)));
        if (obs.material_entry_count) line('打开课程资料', observation(obs.material_entry_count, time(obs.first_material_entry_ms) && '首次 ' + time(obs.first_material_entry_ms)));
        if (obs.measured_study_seconds) line('有效学习', `${Math.floor(obs.measured_study_seconds / 60)} 分 ${obs.measured_study_seconds % 60} 秒`);
        line('课堂操作', observation(obs.operation_count, [first, last !== first && last].filter(Boolean).join('–')));
        line('操作来源', (obs.operation_sources || []).map(source => sources[source]).filter(Boolean).join('、'));
        line('机房网络', network[obs.network_state]);
        if (obs.network_state && obs.network_state !== 'not_required') line('网段内操作', observation(obs.matched_operation_count));
        if (Number.isSafeInteger(obs.max_operation_gap_ms)) {
            const seconds = Math.floor(obs.max_operation_gap_ms / 1000);
            line('最长无操作', `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`);
        }
        if (exceptional) {
            line('网段内登录', observation(obs.matched_login_count));
            line('退出观察窗', interval(obs.logout_window_start_ms, obs.logout_window_end_ms));
            line('退出记录', observation(obs.logout_count, time(obs.last_logout_ms) && '末次 ' + time(obs.last_logout_ms)));
            line('网段内退出', observation(obs.matched_logout_count));
        }
    } else {
        line('本地操作', data.source === 'pending' ? '尚无本时段统计明细' : '此记录未留存逐项观测');
    }
    if (data.leave) {
        const leaveWrap = document.createElement('span');
        leaveWrap.className = 'ac-inline-chips';
        leaveWrap.append(
            createComponent('chip', { label: statuses.get(data.leave.status) || data.leave.status, tone: attendanceTone(data.leave.status), size: 'sm' }),
            document.createTextNode(data.leave.actor_role === 'teacher' ? '教师代交' : '学生提交'),
        );
        line('本地假条', leaveWrap);
    } else {
        line('本地假条', '本课无已核验假条');
    }
}

function renderFacts(data) {
    const facts = document.createElement('dl');
    facts.className = 'la-decision-facts';
    populateLocalFacts(facts, data, { includePending: true });
    const school = data.school || {};
    const stamp = typeof school.at === 'string' ? school.at.replace('T', ' ').slice(0, 19) : '';
    appendLine(facts, '智慧课堂', [schoolStates[school.state], statuses.get(school.status),
        school.stopped === true ? '点名已结束' : school.stopped === false ? '点名进行中' : '',
        stamp && (school.state === 'cached' ? '保存于 ' : '核验于 ') + stamp].filter(Boolean).join(' · '));
    appendLine(facts, '学校佐证', schoolComparison[data.school_comparison]);
    return facts;
}

export function describeSchoolBadge(data) {
    const school = data?.school || {};
    if (school.stopped === false) return { label: '点名进行中', tone: 'info' };
    const found = schoolBadges[school.state];
    return found ? { label: found[0], tone: found[1] } : null;
}

export function renderLocalBasis(data) {
    const box = document.createElement('div');
    box.className = 'ac-basis-pane';
    const pending = localPendingText(data);
    if (pending) {
        const alert = document.createElement('div');
        alert.className = 'ac-basis-callout';
        alert.dataset.tone = 'warning';
        const title = document.createElement('strong');
        title.textContent = '待核事项';
        const body = document.createElement('p');
        body.textContent = pending;
        alert.append(title, body);
        box.append(alert);
    }
    const facts = document.createElement('dl');
    facts.className = 'la-decision-facts';
    populateLocalFacts(facts, data, { includePending: false });
    box.append(facts);
    return box;
}

export function renderOnlineBasis(data) {
    const box = document.createElement('div');
    box.className = 'ac-basis-pane';
    const school = data.school || {};
    const stamp = typeof school.at === 'string' ? school.at.replace('T', ' ').slice(0, 19) : '';
    const comparisonText = schoolComparison[data.school_comparison];
    if (comparisonText) {
        const alert = document.createElement('div');
        alert.className = 'ac-basis-callout';
        alert.dataset.tone = 'info';
        const title = document.createElement('strong');
        title.textContent = '学校佐证说明';
        const body = document.createElement('p');
        body.textContent = comparisonText;
        alert.append(title, body);
        box.append(alert);
    }
    const facts = document.createElement('dl');
    facts.className = 'la-decision-facts';
    appendLine(facts, '核验状态', schoolStates[school.state] || '当前无已核实在线记录');
    appendLine(facts, '在线状态', school.status ? (statuses.get(school.status) || school.status) : '暂无在线状态');
    if (school.stopped === true) appendLine(facts, '点名进度', '点名已结束');
    else if (school.stopped === false) appendLine(facts, '点名进度', '点名进行中');
    if (stamp) appendLine(facts, school.state === 'cached' ? '保存时间' : '核验时间', stamp);
    if (data.school_proof === 'archive') appendLine(facts, '学校凭证', '已核验学校归档');
    if (data.source === 'school_leave') appendLine(facts, '线上请假', '智慧课堂已登记' + (statuses.get(data.school_leave_status) || '请假'));
    box.append(facts);
    return box;
}

export async function fetchDecisionBasis({ offeringId, sessionId, studentId, signal }) {
    const data = await comparisonRequest(`${comparisonBase(offeringId)}/sessions/${sessionId}/students/${studentId}/basis`, { signal });
    if (data.student_id !== Number(studentId) || data.session_id !== Number(sessionId)) {
        throw new Error('课次或学生已变化，请重新读取。');
    }
    return data;
}

export function createDecisionBasis({offeringId,sessionId,studentId,open = false}) {
    const pane = document.createElement('div');
    pane.setAttribute('aria-live','polite');
    const root = createCollapsible({id:'attendance-basis-'+createClientId(),title:'判定依据',mode:'always',open},[pane]);
    root.dataset.lqSurface = 'embedded';
    const disclosure = enhanceCollapsible(root);
    let controller, loaded = false, disposed = false;
    async function load() {
        if (disposed || loaded || controller || !root.open) return;
        const request = new AbortController();
        controller = request;
        pane.setAttribute('aria-busy','true');
        pane.replaceChildren(createComponent('progress',{label:'正在读取判定依据'}));
        try {
            const data = await fetchDecisionBasis({ offeringId, sessionId, studentId, signal: request.signal });
            if (request.signal.aborted || disposed) return;
            loaded = true;
            pane.replaceChildren(renderFacts(data));
        } catch (error) {
            if (request.signal.aborted || disposed) return;
            const message = document.createElement('p');
            message.setAttribute('role','alert'); message.textContent = error.message || '判定依据暂时无法读取。';
            const retry = createComponent('button',{label:'重新读取',variant:'ghost',size:'sm'});
            retry.addEventListener('click',load);
            pane.replaceChildren(message,retry);
        } finally {
            if (controller === request) { controller = null; pane.setAttribute('aria-busy','false'); }
        }
    }
    root.addEventListener('toggle',load);
    void load();
    return {root, refresh() { controller?.abort(); controller=null; loaded=false; void load(); },
        destroy() { disposed=true; controller?.abort(); root.removeEventListener('toggle',load); disclosure.destroy(); }};
}
