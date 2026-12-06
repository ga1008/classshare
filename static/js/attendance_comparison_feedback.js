import { createComponent } from './lq/components.js';
import { openDialog } from './lq/dialogs.js';
import { getLayerSystem } from './lq/layer.js';
import { toast } from './lq/toast.js';
import { comparisonLessonHref } from './login_attendance_link.js';

const alignmentStates = new Set(['alignment_required', 'alignment_changed', 'attendance_ownership_conflict']);
const guidedStates = new Set(['school_missing', 'location_required', ...alignmentStates]);

function totals(job) {
    const counts = job.counts || {};
    const total = Object.values(counts).reduce((sum, value) => sum + (Number.isSafeInteger(value) && value > 0 ? value : 0), 0);
    const confirmed = counts.confirmed || 0;
    const restored = counts.restored || 0;
    const queued = counts.pending || 0;
    const waiting = counts.waiting_readback || 0;
    const unconfirmed = counts.outcome_unknown || 0;
    const missing = counts.school_missing || 0;
    return { total, confirmed, restored, queued, waiting, unconfirmed, missing,
        other: total - confirmed - restored - queued - waiting - unconfirmed - missing };
}

function batchFailure(job) {
    if (!['partial', 'failed'].includes(job.state)) return '';
    const problems = (job.problems || []).filter(p => !p.notice);
    if (!job.total || new Set(problems.map(p => p.session_id)).size !== job.total || problems.some(p => guidedStates.has(p.state))) return '';
    const reasons = new Map();
    for (const issue of problems) {
        const reason = (issue.message || '同步未完成，请稍后重试。').trim();
        reasons.set(reason, (reasons.get(reason) || 0) + 1);
    }
    const [reason, count] = [...reasons].sort((a, b) => b[1] - a[1])[0];
    const short = reason.length > 80 ? reason.slice(0, 79) + '…' : reason;
    return reasons.size > 1 ? `${count} 个课次：${short}` : short;
}

function summary(job, sessionId) {
    const { total, confirmed, restored, queued, waiting, unconfirmed, missing, other } = totals(job);
    const failure = batchFailure(job);
    if (!total) {
        if (job.state === 'failed' || job.state === 'partial') {
            if (failure && job.total > 1) return `${job.total} 个课次未完成 · ${failure}`;
            return job.problems?.[0]?.message || job.message || '同步未完成';
        }
        return job.total ? `已处理 ${job.done || 0}/${job.total} 课次` : '没有需要处理的课次';
    }
    const unit = sessionId ? '人' : '人次';
    const all = !sessionId && job.done < job.total ? '已统计' : '全部';
    const items = [`${all} ${total} ${unit}`];
    if (job.action === 'restore') items.push(`已恢复 ${restored} ${unit}`);
    else items.push(`已核实 ${confirmed} ${unit}`, `等待回读 ${waiting} ${unit}`);
    if (unconfirmed) items.push(`回读未确认 ${unconfirmed} ${unit}`);
    if (queued) items.push(`待同步 ${queued} ${unit}`);
    if (missing) items.push(`点名未开启 ${missing} ${unit}`);
    if (other) items.push(`待核对 ${other} ${unit}`);
    if (failure && !confirmed && !restored) items.push(failure);
    return items.join(' · ');
}

export function comparisonProgress(job, label) {
    const { total, confirmed, queued, waiting } = totals(job);
    if (total && (queued || waiting)) {
        return createComponent('progress', { label: `${label} · 已核实 ${confirmed}/${total}`, value: confirmed, max: total });
    }
    return createComponent('progress', { label, value: job.total ? job.done : null, max: job.total || 1 });
}

export function observeComparison({ sessionId, update }) {
    let announcedQueue = false, announcedReadback = false, done = 0, confirmed = 0, nextRead = 0, reading = false;
    return job => {
        if (!['queued', 'running'].includes(job.state)) return;
        const counts = totals(job);
        if ((counts.waiting && !announcedReadback) || (counts.queued && !announcedQueue)) {
            announcedReadback ||= Boolean(counts.waiting);
            announcedQueue ||= Boolean(counts.queued);
            toast(summary(job, sessionId), { tone: 'info', duration: 3000, key: 'comparison-' + job.job_id });
        }
        if ((counts.confirmed > confirmed || job.done > done) && !reading && Date.now() >= nextRead) {
            confirmed = counts.confirmed; done = job.done; nextRead = Date.now() + 2500; reading = true;
            Promise.resolve().then(update).catch(() => {}).finally(() => { reading = false; });
        }
    };
}

function nextStep(issue, inLesson) {
    if (issue.state === 'attendance_ownership_conflict') return '请核对学校点名所属的教学班和课次。';
    if (issue.state === 'alignment_changed') return '学校课次已变化，请核对最新课表。';
    if (issue.state === 'location_required') return '在课次中使用本地记录时，请允许获取教室位置。';
    if (issue.state !== 'school_missing') return '';
    if (issue.can_create === false) return '智慧课堂当前未开放本课点名。';
    if (issue.can_create === true) return inLesson ? '点击本课的“使用本地”可开启点名并同步全班。' : '可到本课使用全班本地记录开启点名。';
    return inLesson ? '请核对本课的智慧课堂点名状态。' : '请到对应课次核对智慧课堂点名状态。';
}

export function finishComparison(job, { offeringId, sessionId, currentFullLesson, parentLayer, trigger, labelFor, align }) {
    const key = 'comparison-' + job.job_id;
    toast(summary(job, sessionId), { key, tone: job.state === 'completed' ? 'success' : 'warning', duration: 3000 });
    const issues = new Map();
    for (const issue of job.problems || []) {
        if (job.action === 'refresh' && !sessionId && issue.state === 'school_missing' && (issue.notice || job.state === 'completed')) continue;
        if (Number.isSafeInteger(issue.session_id) && issue.session_id > 0 && guidedStates.has(issue.state)) {
            issues.set(issue.session_id, issue);
        }
    }
    if (!issues.size) return;
    // The navigation remains reachable after the statistics toast has disappeared.
    const body = document.createElement('div');
    body.className = 'la-workspace';
    const missingOnly = [...issues.values()].every(issue => issue.state === 'school_missing');
    const title = missingOnly ? '智慧课堂尚未开启点名' : '课次待核对';
    const groups = new Map();
    let handle;
    for (const issue of issues.values()) {
        const id = issue.session_id;
        const name = labelFor?.(id) || [issue.session_date, issue.session_title].filter(Boolean).join(' · ') || `课次 ${id}`;
        const inLesson = Number(currentFullLesson) === id;
        const help = nextStep(issue, inLesson);
        let group = groups.get(help);
        if (!group) {
            group = document.createElement('section');
            group.className = 'la-school-workflow';
            if (help) {
                const hint = document.createElement('p');
                hint.textContent = help;
                group.append(hint);
            }
            groups.set(help, group);
            body.append(group);
        }
        if (alignmentStates.has(issue.state) && align) {
            const button = createComponent('button', { label: `${name} · 核对课次`, icon: 'link', variant: 'soft' });
            button.addEventListener('click', async () => {
                button.disabled = true;
                const reviewed = () => {
                    if (!button.isConnected) return;
                    issues.delete(id);
                    if (!issues.size) { void getLayerSystem(document).close(handle, 'reviewed'); return; }
                    button.remove();
                    if (!group.querySelector('a,button')) group.remove();
                    body.querySelector('a,button')?.focus({preventScroll:true});
                };
                try { await align(id, button, handle, reviewed); }
                finally { if (button.isConnected) button.disabled = false; }
            });
            group.append(button);
        } else if (!inLesson) {
            group.append(createComponent('button', { label: `${name} · 打开自动点名`, icon: 'arrow-right', variant: 'soft',
                href: comparisonLessonHref(offeringId, id) }));
        }
    }
    handle = openDialog({ title, body, size: 'sm' }, { trigger, parentLayer });
    return handle;
}
