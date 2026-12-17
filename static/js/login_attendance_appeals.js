/** Dedicated teacher attendance appeal review workspace (separate from manual override). */
import { apiFetch } from './api.js';
import { openDialog, confirm as confirmDialog } from './lq/dialogs.js';
import { createDomainButton } from './lq/domain-controls.js';
import { createComponent } from './lq/components.js';
import { createContent } from './lq/content.js';
import { createForm } from './lq/forms.js';
import { createIcon } from './lq/icons.js';
import { bindTooltip } from './lq/tooltips.js';
import { toast } from './lq/toast.js';
import { getLayerSystem } from './lq/layer.js';
import { ATTENDANCE_STATES, RECORDED_ATTENDANCE_STATES, attendanceTone } from './login_attendance_states.js';

const active = new Map();
let sequence = 0;

const HEALTH_LABELS = {
    no_observation: '暂不可观察', observed_zero: '记录为零', measured: '已采集学习',
    partial: '部分记录', error: '采集异常', gap: '记录不完整',
    collection_error: '采集异常', healthy: '采集正常', pending: '处理中',
};
const APPROVAL_TONES = { pending: 'warning', approved: 'success', rejected: 'neutral', cancelled: 'neutral', expired: 'neutral' };
const STATUS_MAP = Object.fromEntries([
    ...RECORDED_ATTENDANCE_STATES,
    ['PENDING', '待确认'], ['EXEMPT', '免考勤'], ['UNKNOWN', '待核对'],
]);

const el = (tag, className = '', text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
};
const statusLabel = code => STATUS_MAP[code] || code || '待核对';
const safeId = value => /^[1-9]\d*$/.test(String(value || '')) && Number.isSafeInteger(Number(value)) ? Number(value) : null;

function formatClock(value) {
    if (!value) return '—';
    const date = typeof value === 'number' ? new Date(value) : new Date(String(value).replace(' ', 'T'));
    if (Number.isNaN(date.getTime())) return '—';
    return date.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
}
function formatFullTime(value) {
    if (!value) return '暂无';
    const date = typeof value === 'number' ? new Date(value) : new Date(String(value).replace(' ', 'T'));
    if (Number.isNaN(date.getTime())) return '暂无';
    return date.toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false });
}
function shortDuration(seconds) {
    if (seconds == null || !Number.isFinite(Number(seconds)) || Number(seconds) < 0) return '—';
    const total = Math.floor(Number(seconds));
    const min = Math.floor(total / 60), sec = total % 60;
    return min > 0 ? `${min}分${sec}秒` : `${sec}秒`;
}
function iconAction(icon, label, handler, tips, variant = 'ghost') {
    const btn = createComponent('button', { label: '', icon, variant, size: 'sm', attrs: { 'aria-label': label } });
    btn.addEventListener('click', handler);
    if (tips) tips.push(bindTooltip(btn, { text: label }, { observeRemoval: false }));
    return btn;
}
function metricCell(label, value) {
    const cell = el('div', 'la-metric-cell');
    cell.append(el('span', 'la-metric-cell__label', label), el('strong', 'la-metric-cell__value', value));
    return cell;
}
function factLine(dl, label, value) {
    if (value === undefined || value === null || value === '') return;
    dl.append(el('dt', '', label), el('dd', '', String(value)));
}
function shortLessonName(title, courseName) {
    const raw = String(title || '').trim();
    if (!raw) return '课堂签到';
    if (courseName && raw.startsWith(courseName)) {
        const trimmed = raw.slice(courseName.length).trim();
        if (trimmed) return trimmed;
    }
    return raw;
}

export function openAttendanceAppeals({ classOfferingId, initialAppealId = null, trigger = null, onCountChange = null } = {}) {
    const offering = safeId(classOfferingId);
    if (!offering) return null;
    const focusId = safeId(initialAppealId);
    if (active.has(offering)) {
        const existing = active.get(offering);
        if (focusId) existing.select(focusId);
        else existing.refresh();
        return existing;
    }

    const uid = `laa${offering}x${++sequence}`;
    const base = `/api/classrooms/${offering}/login-attendance/appeals`;
    const drafts = new Map();
    const shellTips = [];
    let stageTips = [];
    let closed = false, submitting = false, listLoading = false;
    let filter = 'pending';
    let items = [], pendingCount = 0, processedCount = 0;
    let selectedId = focusId;
    let selectedDetail = null;
    let loadingDetailId = null;
    let listEpoch = 0, detailEpoch = 0;
    let listAbort = null, detailAbort = null;
    let handle = null;

    const root = el('div', 'la-appeals');
    const toolbar = el('div', 'la-appeals-toolbar');
    const tabs = el('div', 'la-appeals-tabs');
    tabs.setAttribute('role', 'group');
    tabs.setAttribute('aria-label', '申诉筛选');
    const pendingTab = createComponent('chip', { label: '待处理 0', kind: 'filter', tone: 'warning', pressed: true, size: 'sm' });
    const processedTab = createComponent('chip', { label: '已处理 0', kind: 'filter', tone: 'neutral', pressed: false, size: 'sm' });
    tabs.append(pendingTab, processedTab);

    const navTools = el('div', 'la-appeals-nav');
    const prevBtn = iconAction('chevron-left', '上一条申诉', () => stepSelection(-1), shellTips);
    const nextBtn = iconAction('chevron-right', '下一条申诉', () => stepSelection(1), shellTips);
    const refreshListBtn = iconAction('refresh-cw', '刷新申诉列表', () => { void loadList({ keepSelection: true, reloadDetail: true }); }, shellTips);
    navTools.append(prevBtn, nextBtn, refreshListBtn);
    toolbar.append(tabs, navTools);

    const listNotice = el('div', 'la-notice');
    listNotice.setAttribute('role', 'status');

    const layout = el('div', 'la-appeals-layout');
    const listPane = el('nav', 'la-appeals-list');
    listPane.setAttribute('aria-label', '申诉列表');
    const stage = el('section', 'la-appeals-stage');
    stage.setAttribute('aria-label', '申诉详情');
    layout.append(listPane, stage);
    root.append(toolbar, listNotice, layout);

    function clearStageTips() {
        stageTips.forEach(tip => tip.destroy());
        stageTips = [];
    }
    function hasUnsavedDraft() {
        for (const [id, value] of drafts.entries()) {
            const match = items.find(row => row.id === id) || (selectedDetail?.id === id ? selectedDetail : null);
            if (match && match.status !== 'pending') continue;
            if (String(value?.note || '').trim()) return true;
        }
        return false;
    }
    function setChipLabel(chipNode, label, pressed, tone) {
        const textNode = chipNode.querySelector('.lq-chip__label');
        if (textNode) textNode.textContent = label;
        if (chipNode.hasAttribute('aria-label')) chipNode.setAttribute('aria-label', label);
        chipNode.setAttribute('aria-pressed', String(pressed));
        chipNode.classList.toggle('is-selected', pressed);
        if (tone) chipNode.dataset.tone = tone;
    }
    function visibleItems() {
        return filter === 'pending'
            ? items.filter(row => row.status === 'pending')
            : items.filter(row => row.status !== 'pending');
    }
    function syncToolbar() {
        setChipLabel(pendingTab, `待处理 ${pendingCount}`, filter === 'pending', pendingCount > 0 ? 'warning' : 'neutral');
        setChipLabel(processedTab, `已处理 ${processedCount}`, filter === 'processed', 'neutral');
        const list = visibleItems();
        const idx = list.findIndex(row => row.id === selectedId);
        const showStep = list.length > 1;
        prevBtn.hidden = nextBtn.hidden = !showStep;
        prevBtn.disabled = submitting || listLoading || idx <= 0;
        nextBtn.disabled = submitting || listLoading || idx < 0 || idx >= list.length - 1;
        refreshListBtn.disabled = submitting || listLoading;
        pendingTab.disabled = submitting;
        processedTab.disabled = submitting;
    }
    function notifyCount() {
        onCountChange?.(pendingCount);
    }

    async function call(url, options = {}, timeoutMs = 20000) {
        const controller = new AbortController();
        const deadline = window.setTimeout(() => controller.abort(), timeoutMs);
        const abort = () => controller.abort();
        options.signal?.addEventListener('abort', abort, { once: true });
        if (options.signal?.aborted) controller.abort();
        try {
            return await apiFetch(url, { silent: true, ...options, signal: controller.signal });
        } catch (error) {
            if (error.name === 'AbortError') throw new Error('请求超时，请重试。');
            throw error;
        } finally {
            window.clearTimeout(deadline);
            options.signal?.removeEventListener('abort', abort);
        }
    }

    function renderList() {
        const list = visibleItems();
        syncToolbar();
        const emptyNoSelection = !list.length && (!selectedDetail || (selectedDetail.status === 'pending') !== (filter === 'pending'));
        layout.dataset.empty = String(emptyNoSelection);
        listPane.hidden = !list.length;
        if (emptyNoSelection) {
            listPane.replaceChildren();
            clearStageTips();
            stage.replaceChildren(createContent('empty', {
                title: filter === 'pending' ? '暂无待处理申诉' : '暂无已处理记录',
            }));
            return;
        }
        const nodes = list.map(row => {
            const card = el('div', 'la-appeal-card lq-surface');
            card.dataset.lqComponent = 'surface';
            card.dataset.lqPadding = 'none';
            card.dataset.lqSelected = String(row.id === selectedId);
            const btn = createDomainButton({
                kind: 'choice',
                variant: 'ghost',
                className: 'la-appeal-item',
                attrs: {
                    'data-lq-shape': 'surface',
                    'data-appeal-id': String(row.id),
                },
            });
            if (row.id === selectedId) {
                btn.setAttribute('aria-current', 'true');
            }
            const top = el('span', 'la-appeal-item__top');
            top.append(
                el('strong', 'la-appeal-item__name', row.applicant_name || '学生'),
                createComponent('chip', { label: row.status_label || row.status, tone: APPROVAL_TONES[row.status] || 'neutral', size: 'sm' }),
            );
            const lessonMeta = [row.session_date ? row.session_date.slice(5) : '', shortLessonName(row.session_title)].filter(Boolean).join(' · ');
            const sub = el('small', 'la-appeal-item__meta', lessonMeta || formatClock(row.created_at));
            const reason = el('span', 'la-appeal-item__reason', row.reason || '');
            btn.append(top, sub, reason);
            btn.addEventListener('click', () => {
                if (submitting || row.id === selectedId) return;
                selectedId = row.id;
                renderList();
                void loadDetail(row.id);
            });
            card.append(btn);
            return card;
        });
        listPane.replaceChildren(...nodes);
    }

    function stepSelection(delta) {
        const list = visibleItems();
        const idx = list.findIndex(row => row.id === selectedId);
        const target = list[idx + delta];
        if (!target || submitting) return;
        selectedId = target.id;
        renderList();
        void loadDetail(target.id);
    }

    function renderHistoryRows(history) {
        const block = el('div', 'la-history-block');
        if (!history?.length) return block;
        const heading = el('h4', 'la-section-label', '近期同课记录');
        const list = el('div', 'la-history-list');
        for (const row of history) {
            const item = el('details', 'lq-collapsible la-history-item');
            const summary = el('summary', 'lq-collapsible__summary la-history-item__summary');
            const date = String(row.context?.session_date || '').slice(5);
            const title = shortLessonName(row.context?.detail_title || row.context?.session_title || '', row.context?.course_name);
            const labelSpan = el('span', 'la-history-item__title', [date, title].filter(Boolean).join(' · ') || '历史课次');
            const badge = createComponent('chip', { label: row.status_label || statusLabel(row.status), tone: attendanceTone(row.status), size: 'sm' });
            summary.append(labelSpan, badge);
            const body = el('div', 'la-history-item__body');
            const facts = row.evidence || {};
            const accessSec = row.metrics?.access_span_seconds;
            const learnSec = row.metrics ? row.metrics.learning_seconds : facts.learning?.measured_seconds;
            const strip = el('div', 'la-metrics-strip la-metrics-strip--compact');
            strip.append(
                metricCell('登录', `${facts.login?.successful_count ?? '—'} 次`),
                metricCell('跨度', shortDuration(accessSec)),
                metricCell('访问/操作', `${facts.classroom_access?.page_view_count ?? '—'} / ${facts.classroom_access?.operation_record_count ?? '—'}`),
                metricCell('有效学习', shortDuration(learnSec)),
            );
            body.append(strip);
            item.append(summary, body);
            list.append(item);
        }
        block.append(heading, list);
        return block;
    }

    function renderLocalEvidence(attendance) {
        const record = attendance.record || attendance;
        const facts = record.evidence || {};
        const wrap = el('div', 'la-appeal-evidence');

        const accessSec = record.metrics?.access_span_seconds ?? (
            record.first_seen_ms != null && record.last_seen_ms != null
                ? Math.max(0, Math.floor((Number(record.last_seen_ms) - Number(record.first_seen_ms)) / 1000))
                : null
        );
        const learnSec = record.metrics ? record.metrics.learning_seconds : facts.learning?.measured_seconds;

        const metrics = el('div', 'la-metrics-strip');
        metrics.append(
            metricCell('平台登录', `${facts.login?.successful_count ?? '—'} 次 · ${facts.login?.distinct_ip_count ?? '—'} IP`),
            metricCell('登录跨度', shortDuration(accessSec)),
            metricCell('访问 / 操作', `${facts.classroom_access?.page_view_count ?? '—'} / ${facts.classroom_access?.operation_record_count ?? '—'}`),
            metricCell('有效学习', shortDuration(learnSec)),
        );
        wrap.append(metrics);

        const details = el('details', 'lq-collapsible la-details-compact');
        const summary = el('summary', 'lq-collapsible__summary');
        const indicator = el('span', 'lq-collapsible__indicator');
        indicator.setAttribute('aria-hidden', 'true');
        indicator.append(createIcon('chevron-down'));
        summary.append(el('span', '', '详细记录'), indicator);
        const content = el('div', 'lq-collapsible__content');
        const dl = el('dl', 'la-decision-facts');
        factLine(dl, '系统说明', record.reason || '暂无');
        factLine(dl, '首次接入', formatFullTime(record.first_seen_ms));
        factLine(dl, '末次接入', formatFullTime(record.last_seen_ms));
        factLine(dl, '接入佐证', record.metrics?.access_observation_count != null ? `${record.metrics.access_observation_count} 条` : '');
        factLine(dl, '采集状态', HEALTH_LABELS[facts.collection?.status] || '');
        const net = facts.network_access;
        if (net) {
            if (net.first_ip || net.last_ip) factLine(dl, '接入 IP', [net.first_ip, net.last_ip && net.last_ip !== net.first_ip ? net.last_ip : ''].filter(Boolean).join(' → '));
            if (net.distinct_ips?.length > 1) factLine(dl, '全部 IP', net.distinct_ips.slice(0, 12).join('、'));
        }
        content.append(dl);
        details.append(summary, content);
        wrap.append(details);

        if (attendance.history?.length) {
            wrap.append(renderHistoryRows(attendance.history));
        }
        return wrap;
    }

    function renderSmartEvidence(attendance) {
        const record = attendance.record || {};
        const effective = attendance.current_source_available === false
            ? 'PENDING'
            : (attendance.effective_status || record.effective_status || record.status);
        const wrap = el('div', 'la-appeal-evidence');
        const metrics = el('div', 'la-metrics-strip la-metrics-strip--three');
        metrics.append(
            metricCell('平台统计', statusLabel(effective)),
            metricCell('学校记录', record.status_label || statusLabel(record.source_status || record.status)),
            metricCell('来源状态', attendance.current_source_available === false ? '已失效' : attendance.source_changed ? '已变化' : '已同步'),
        );
        wrap.append(metrics);
        return wrap;
    }

    function renderStage(item, errorText = '') {
        clearStageTips();
        if (!item) {
            stage.replaceChildren();
            return;
        }
        const isSmart = item.request_type === 'smart_attendance_appeal';
        const attendance = item.detail?.attendance || {};
        const record = attendance.record || attendance || {};
        const roundInfo = attendance.round || {};
        const ctx = roundInfo.context || {};
        const listRow = items.find(row => row.id === item.id);

        const studentName = record.name || item.applicant_name || listRow?.applicant_name || '学生';
        const studentNumber = record.student_number || listRow?.student_number || '';
        const className = record.class_name || listRow?.class_name || '';
        const lessonDate = attendance.session_date || ctx.session_date || listRow?.session_date || '';
        const lessonTitle = attendance.session_title || ctx.detail_title || ctx.session_title || listRow?.session_title || record.course_name || '';
        const currentStatus = isSmart
            ? (attendance.current_source_available === false ? 'PENDING' : (attendance.effective_status || record.status))
            : (record.status || listRow?.current_status);
        const currentLabel = record.status_label || statusLabel(currentStatus);

        // Zone 1: Header
        const header = el('header', 'la-appeal-header');
        const who = el('div', 'la-appeal-who');
        const nameRow = el('div', 'la-appeal-who__row');
        nameRow.append(el('h3', '', studentName));
        if (studentNumber || className) {
            nameRow.append(el('small', 'la-muted', [studentNumber, className].filter(Boolean).join(' · ')));
        }
        who.append(nameRow);
        const lessonText = [lessonDate, lessonTitle, isSmart ? '智慧课堂' : ''].filter(Boolean).join(' · ');
        if (lessonText) who.append(el('small', 'la-appeal-lesson', lessonText));

        const statusBar = el('div', 'la-appeal-status-bar');
        statusBar.append(
            createComponent('chip', { label: currentLabel, tone: attendanceTone(currentStatus), size: 'sm' }),
            createComponent('chip', { label: item.status_label || item.status, tone: APPROVAL_TONES[item.status] || 'neutral', size: 'sm' }),
        );
        const refreshOne = iconAction('refresh-cw', '刷新此申诉详情', () => { if (!submitting) void loadDetail(item.id); }, stageTips);
        statusBar.append(refreshOne);
        header.append(who, statusBar);

        // Zone 2: Student Appeal Quote
        const quote = el('div', 'la-appeal-quote');
        const quoteMeta = el('div', 'la-appeal-quote__meta');
        const quoteIcon = el('span', 'la-appeal-quote__icon');
        quoteIcon.setAttribute('aria-hidden', 'true');
        quoteIcon.append(createIcon('message-circle'));
        quoteMeta.append(quoteIcon, el('small', 'la-muted', formatClock(item.created_at)));
        const quoteBody = el('p', 'la-appeal-quote__text', item.reason || '');
        quote.append(quoteMeta, quoteBody);

        // Zone 3: Inline Notice (hidden when empty)
        const notice = el('div', 'la-notice');
        if (errorText) {
            notice.textContent = errorText;
            notice.setAttribute('role', 'alert');
        } else {
            notice.setAttribute('role', 'status');
        }

        // Zone 4: Decision Workspace or Result
        const decisionBox = el('div', 'la-appeal-decision');
        const roundValid = !isSmart ? (roundInfo.is_current !== false && roundInfo.state !== 'void') : true;
        const canDecide = item.status === 'pending' && item.can_decide !== false && roundValid;

        if (canDecide) {
            const draft = drafts.get(item.id) || { status: 'PRESENT', note: '' };
            const fingerprint = attendance.source_fingerprint || record.source_fingerprint || null;
            const canApprove = isSmart ? (attendance.current_source_available !== false && Boolean(fingerprint)) : true;

            if (isSmart && !canApprove) {
                decisionBox.append(createComponent('chip', { label: '来源已失效，仅可驳回', tone: 'warning', size: 'sm' }));
            }

            const pillGroup = el('div', 'la-status-pills');
            pillGroup.setAttribute('role', 'group');
            pillGroup.setAttribute('aria-label', '更正状态');
            const pills = new Map();

            const noteField = createForm('textarea', {
                id: `${uid}-note-${item.id}`,
                label: '处理说明',
                value: draft.note,
                rows: 2,
                maxLength: 1000,
                placeholder: '补充说明（驳回必填）',
            });
            noteField.classList.add('la-compact-field');
            const noteInput = noteField.querySelector('textarea');

            const actions = el('div', 'la-appeal-actions');
            const rejectBtn = createComponent('button', { label: '驳回', icon: 'x', variant: 'glass', size: 'sm' });
            const approveBtn = createComponent('button', { label: `更正为${statusLabel(draft.status)}`, icon: 'check', variant: 'prominent', size: 'sm' });
            approveBtn.disabled = !canApprove;
            if (isSmart && canApprove) {
                approveBtn.title = '仅更正平台统计，学校原记录不变';
            }

            const syncChoice = nextStatus => {
                draft.status = nextStatus;
                drafts.set(item.id, { status: draft.status, note: noteInput.value });
                for (const [code, pill] of pills) {
                    const selected = code === draft.status;
                    pill.setAttribute('aria-pressed', String(selected));
                    pill.classList.toggle('is-selected', selected);
                    pill.dataset.tone = selected ? attendanceTone(code) : 'neutral';
                }
                const nextLabel = `更正为${statusLabel(draft.status)}`;
                const labelEl = approveBtn.querySelector('.lq-btn__label');
                if (labelEl) labelEl.textContent = nextLabel;
                if (approveBtn.hasAttribute('aria-label')) approveBtn.setAttribute('aria-label', nextLabel);
            };

            for (const [code, label] of ATTENDANCE_STATES) {
                const selected = code === draft.status;
                const pill = createComponent('chip', {
                    label,
                    kind: 'filter',
                    tone: selected ? attendanceTone(code) : 'neutral',
                    pressed: selected,
                    size: 'sm',
                });
                pill.dataset.statusCode = code;
                pill.disabled = !canApprove;
                pill.addEventListener('click', () => {
                    if (submitting || !canApprove) return;
                    syncChoice(code);
                });
                pills.set(code, pill);
                pillGroup.append(pill);
            }

            noteInput.addEventListener('input', () => {
                noteInput.setCustomValidity('');
                drafts.set(item.id, { status: draft.status, note: noteInput.value });
            });

            async function submitDecision(action) {
                if (submitting || closed) return;
                if (action === 'approve' && !canApprove) return;
                const noteText = noteInput.value.trim();
                if (action === 'reject' && !noteText) {
                    noteInput.setCustomValidity('驳回时请填写说明');
                    noteInput.reportValidity();
                    noteInput.focus();
                    return;
                }
                submitting = true;
                syncToolbar();
                rejectBtn.disabled = approveBtn.disabled = refreshOne.disabled = true;
                noteInput.disabled = true;
                for (const pill of pills.values()) pill.disabled = true;
                notice.setAttribute('role', 'status');
                notice.textContent = '';

                const decisionPayload = isSmart
                    ? (action === 'approve' ? { status: draft.status, source_fingerprint: fingerprint } : {})
                    : (action === 'approve'
                        ? { status: draft.status, record_revision: record.revision }
                        : { record_revision: record.revision });
                try {
                    const response = await call(`/api/approvals/${item.id}/${action}`, {
                        method: 'POST',
                        body: { note: noteText, decision_payload: decisionPayload },
                    });
                    if (closed) return;
                    drafts.delete(item.id);
                    const decided = response.request || response;
                    document.dispatchEvent(new CustomEvent('classroom:attendance-changed'));
                    toast(action === 'approve' ? `已更正为${statusLabel(draft.status)}` : '已驳回申诉', {
                        tone: action === 'approve' ? 'success' : 'neutral',
                        duration: 2400,
                    });
                    submitting = false;
                    await afterDecided(item.id, decided);
                } catch (error) {
                    if (closed) return;
                    submitting = false;
                    notice.setAttribute('role', 'alert');
                    notice.replaceChildren(el('span', '', error.message || '处理未完成，已保留输入。'));
                    if (error.status === 409) {
                        const reloadIcon = iconAction('refresh-cw', '读取最新记录', () => { void loadDetail(item.id); }, stageTips, 'soft');
                        notice.append(reloadIcon);
                    }
                    syncToolbar();
                    rejectBtn.disabled = false;
                    approveBtn.disabled = !canApprove;
                    refreshOne.disabled = false;
                    noteInput.disabled = false;
                    for (const pill of pills.values()) pill.disabled = !canApprove;
                }
            }

            rejectBtn.addEventListener('click', () => { void submitDecision('reject'); });
            approveBtn.addEventListener('click', () => { void submitDecision('approve'); });
            actions.append(rejectBtn, approveBtn);
            decisionBox.append(pillGroup, noteField, actions);
        } else if (item.status !== 'pending') {
            const result = el('div', 'la-appeal-result');
            const decStatus = item.decision_payload?.status;
            const summaryChip = item.status === 'approved' && decStatus
                ? createComponent('chip', { label: `已更正为 ${statusLabel(decStatus)}`, tone: 'success', size: 'sm' })
                : createComponent('chip', { label: item.status_label || item.status, tone: APPROVAL_TONES[item.status] || 'neutral', size: 'sm' });
            const headRow = el('div', 'la-appeal-result__head');
            headRow.append(summaryChip);
            const metaText = [item.decided_by_name, formatClock(item.decided_at)].filter(Boolean).join(' · ');
            if (metaText) headRow.append(el('small', 'la-muted', metaText));
            result.append(headRow);
            if (item.decision_note) result.append(el('p', 'la-appeal-result__note', item.decision_note));
            decisionBox.append(result);
        } else {
            decisionBox.append(createComponent('chip', { label: '当前轮次已失效，无法处理', tone: 'neutral', size: 'sm' }));
        }

        // Zone 5: Compact Evidence & History
        const evidence = isSmart ? renderSmartEvidence(attendance) : renderLocalEvidence(attendance);

        stage.replaceChildren(header, quote, notice, decisionBox, evidence);
    }

    async function afterDecided(decidedId, decidedRequest) {
        const prevPendingIds = items.filter(row => row.status === 'pending').map(row => row.id);
        const prevPos = prevPendingIds.indexOf(decidedId);
        await loadList({ keepSelection: false, afterDecidedId: decidedId, prevPos, decidedFallback: decidedRequest });
    }

    async function loadDetail(id) {
        if (closed || !id) return;
        const epoch = ++detailEpoch;
        loadingDetailId = id;
        detailAbort?.abort();
        const controller = new AbortController();
        detailAbort = controller;
        clearStageTips();
        stage.setAttribute('aria-busy', 'true');
        stage.replaceChildren(createComponent('progress', { label: '读取申诉详情' }));
        try {
            const response = await call(`/api/approvals/${id}`, { signal: controller.signal });
            if (closed || epoch !== detailEpoch) return;
            const item = response.request || response;
            selectedDetail = item;
            if (focusId === item.id && item.status !== 'pending' && filter === 'pending' && !items.some(row => row.id === item.id && row.status === 'pending')) {
                filter = 'processed';
            }
            renderList();
            renderStage(item);
        } catch (error) {
            if (closed || epoch !== detailEpoch) return;
            clearStageTips();
            const wrap = el('div', 'la-appeal-error');
            const alert = el('p', 'la-notice', error.message || '申诉详情读取失败');
            alert.setAttribute('role', 'alert');
            const retry = iconAction('refresh-cw', '重试读取详情', () => { void loadDetail(id); }, stageTips, 'soft');
            wrap.append(alert, retry);
            stage.replaceChildren(wrap);
        } finally {
            if (detailAbort === controller) {
                detailAbort = null;
                loadingDetailId = null;
                stage.setAttribute('aria-busy', 'false');
                syncToolbar();
            }
        }
    }

    async function loadList({ keepSelection = true, reloadDetail = false, afterDecidedId = null, prevPos = -1, decidedFallback = null } = {}) {
        if (closed) return;
        const epoch = ++listEpoch;
        listAbort?.abort();
        const controller = new AbortController();
        listAbort = controller;
        listLoading = true;
        syncToolbar();
        listNotice.textContent = '';
        listNotice.setAttribute('role', 'status');
        try {
            const data = await call(base, { signal: controller.signal });
            if (closed || epoch !== listEpoch) return;
            items = Array.isArray(data.items) ? data.items : [];
            pendingCount = Number(data.pending_count ?? items.filter(r => r.status === 'pending').length);
            processedCount = Number(data.processed_count ?? items.filter(r => r.status !== 'pending').length);
            notifyCount();

            if (afterDecidedId) {
                const remaining = items.filter(r => r.status === 'pending');
                if (remaining.length > 0) {
                    filter = 'pending';
                    const nextRow = remaining[Math.min(Math.max(prevPos, 0), remaining.length - 1)];
                    selectedId = nextRow.id;
                    renderList();
                    await loadDetail(selectedId);
                } else {
                    filter = 'processed';
                    selectedId = afterDecidedId;
                    renderList();
                    if (items.some(r => r.id === afterDecidedId)) await loadDetail(afterDecidedId);
                    else if (decidedFallback) { selectedDetail = decidedFallback; renderStage(decidedFallback); }
                }
                return;
            }

            if (selectedId) {
                const found = items.find(r => r.id === selectedId);
                if (found) {
                    if (!keepSelection || (found.status !== 'pending' && filter === 'pending')) {
                        filter = found.status === 'pending' ? 'pending' : 'processed';
                    }
                    renderList();
                    if (reloadDetail || (selectedDetail?.id !== selectedId && loadingDetailId !== selectedId)) await loadDetail(selectedId);
                    return;
                }
            }

            const pendingRows = items.filter(r => r.status === 'pending');
            const processedRows = items.filter(r => r.status !== 'pending');
            if (!keepSelection || !selectedId) {
                if (filter === 'pending' && !pendingRows.length && processedRows.length && !focusId) {
                    filter = 'processed';
                }
            }
            const currentList = visibleItems();
            if (selectedId && currentList.some(r => r.id === selectedId)) {
                renderList();
                if (reloadDetail || selectedDetail?.id !== selectedId) await loadDetail(selectedId);
            } else if (currentList.length) {
                selectedId = currentList[0].id;
                renderList();
                await loadDetail(selectedId);
            } else if (selectedId && selectedDetail?.id === selectedId) {
                renderList();
                renderStage(selectedDetail);
            } else {
                selectedId = null;
                selectedDetail = null;
                renderList();
            }
        } catch (error) {
            if (closed || epoch !== listEpoch) return;
            listNotice.setAttribute('role', 'alert');
            listNotice.textContent = error.message || '申诉列表读取失败';
        } finally {
            if (listAbort === controller) {
                listAbort = null;
                listLoading = false;
                syncToolbar();
            }
        }
    }

    function switchFilter(nextFilter) {
        if (submitting || filter === nextFilter) return;
        filter = nextFilter;
        const list = visibleItems();
        if (!list.some(row => row.id === selectedId)) {
            selectedId = list[0]?.id || null;
            selectedDetail = null;
        }
        renderList();
        if (selectedId) void loadDetail(selectedId);
    }

    pendingTab.addEventListener('click', () => switchFilter('pending'));
    processedTab.addEventListener('click', () => switchFilter('processed'));

    function cleanup() {
        if (closed) return;
        closed = true;
        listEpoch++;
        detailEpoch++;
        listAbort?.abort();
        detailAbort?.abort();
        shellTips.forEach(tip => tip.destroy());
        clearStageTips();
        active.delete(offering);
    }

    const parent = getLayerSystem(document).top();
    handle = openDialog({ title: '签到申诉', body: root, size: 'xl' }, {
        trigger,
        ...(parent?.root.contains(trigger) ? { parentLayer: parent } : {}),
        beforeClose: async () => !submitting && (!hasUnsavedDraft() || await confirmDialog({
            title: '放弃未提交的申诉说明？',
            message: '已处理的申诉不受影响。',
            confirmLabel: '放弃',
            danger: true,
        }, { parentLayer: handle })),
        onClose: cleanup,
        onDestroy: cleanup,
    });
    handle.root.classList.add('la-dialog', 'la-appeals-dialog');

    const controller = {
        handle,
        refresh: () => void loadList({ keepSelection: true, reloadDetail: true }),
        select(id) {
            const target = safeId(id);
            if (!target || closed) return;
            selectedId = target;
            void loadDetail(target);
            void loadList({ keepSelection: true, reloadDetail: false });
        },
        destroy: () => handle.destroy(),
    };
    active.set(offering, controller);

    // Parallel load when opened directly for one appeal so the detail appears immediately.
    if (focusId) {
        void loadDetail(focusId);
        void loadList({ keepSelection: true, reloadDetail: false });
    } else {
        void loadList({ keepSelection: false });
    }
    return controller;
}
