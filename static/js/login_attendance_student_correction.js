/** One student's local attendance override and durable school push; no appeal UI or class-wide dispatch. */
import { createComponent } from './lq/components.js';
import { bindTooltip } from './lq/tooltips.js';
import { createAmbientPoll } from './ambient_poll.js';
import { getLayerSystem } from './lq/layer.js';
import { ATTENDANCE_STATES, RECORDED_ATTENDANCE_STATES, attendanceTone } from './login_attendance_states.js';

const el = (tag, className = '', text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = String(text);
    return node;
};
const ACTIVE = new Set(['queued', 'checking', 'sending', 'outcome_unknown']);
const stateLabel = state => RECORDED_ATTENDANCE_STATES.find(([key]) => key === state)?.[1] || state;
const GATE_CHIPS = {
    checking: ['核对学校…', 'neutral'],
    alignment_required: ['需先对齐', 'warning'],
    alignment_changed: ['需重新对齐', 'warning'],
    school_not_started: ['学校未点名', 'neutral'],
    school_check_required: ['待核对学校', 'neutral'],
    historical_round: ['仅本地可改', 'neutral'],
    student_push_busy: ['推送中', 'info'],
    student_identity_invalid: ['学号待核', 'warning'],
    roster_changed: ['名单变化', 'warning'],
    student_not_enrolled: ['校端无此人', 'neutral'],
    protected_remote_status: ['校端特殊态', 'warning'],
    unavailable: ['学校暂不可用', 'neutral'],
};

function setButtonLabel(button, text) {
    const label = button.querySelector('.lq-btn__label');
    if (label) label.textContent = text;
    else button.textContent = text;
    if (button.hasAttribute('aria-label')) button.setAttribute('aria-label', text);
}
function setChip(chipNode, label, tone) {
    const textNode = chipNode.querySelector('.lq-chip__label');
    if (textNode) textNode.textContent = label;
    chipNode.dataset.tone = tone;
}

export function mountStudentCorrection({ host, endpoint, record, field, request, initialDraft, intentState,
    editable, parentBusy, getLayer, onBusy, onDirty, onDraft, onSaved, onReload }) {
    let disposed = false, busy = false, checking = false, readEpoch = 0, readController = null;
    let dirty = Boolean(initialDraft);
    let gate = { allowed: false, code: 'checking', message: '正在核对智慧课堂点名状态；可先保存本地。' };
    let push = intentState.push || null;
    const tips = [];

    const validCodes = new Set(ATTENDANCE_STATES.map(([value]) => value));
    const draft = initialDraft
        ? { status: initialDraft.status || '', reason: initialDraft.reason || '' }
        : { status: record.status === 'PENDING' ? 'PRESENT' : (validCodes.has(record.status) ? record.status : ''), reason: '' };
    let selectedStatus = validCodes.has(draft.status) ? draft.status : '';

    // 1. Direct 6-state pill selector (one click, no dropdown friction)
    const pillGroup = el('div', 'la-status-pills');
    pillGroup.setAttribute('role', 'group');
    pillGroup.setAttribute('aria-label', '出勤状态');
    const pills = new Map();
    for (const [code, label] of ATTENDANCE_STATES) {
        const selected = code === selectedStatus;
        const pill = createComponent('chip', {
            label,
            kind: 'filter',
            tone: selected ? attendanceTone(code) : 'neutral',
            pressed: selected,
            size: 'sm',
        });
        pill.dataset.statusCode = code;
        pill.addEventListener('click', () => {
            if (disposed || busy || parentBusy() || !editable()) return;
            selectedStatus = code;
            paintPills();
            retain();
        });
        pills.set(code, pill);
        pillGroup.append(pill);
    }

    // 2. Compact reason field
    const reason = field('textarea', '改签理由', draft.reason, { rows: 2, required: true, maxLength: 1000, placeholder: '填写改签理由' });
    reason.wrapper.classList.add('la-compact-field');

    // 3. Unified action bar: compact school status + icon check on left, save actions on right
    const bar = el('div', 'la-turn-bar');
    const schoolGroup = el('div', 'la-turn-school');
    const schoolChip = createComponent('chip', { label: '核对学校…', kind: 'status', tone: 'neutral', size: 'sm' });
    schoolChip.dataset.schoolGate = '';
    const check = createComponent('button', { label: '', icon: 'refresh-cw', variant: 'ghost', size: 'sm', attrs: { 'aria-label': '刷新学校点名状态' } });
    tips.push(bindTooltip(check, { text: '刷新学校点名状态' }, { observeRemoval: false }));
    schoolGroup.append(schoolChip, check);

    const submitGroup = el('div', 'la-turn-submit');
    const save = createComponent('button', { label: '保存', icon: 'check', variant: 'glass', size: 'sm' });
    const savePush = createComponent('button', { label: '保存并推送', icon: 'send', variant: 'prominent', size: 'sm' });
    submitGroup.append(save, savePush);
    bar.append(schoolGroup, submitGroup);

    const feedback = el('p', 'la-notice');
    feedback.setAttribute('role', 'status');

    host.append(pillGroup, reason.wrapper, bar, feedback);

    function updateSchoolTip(message) {
        if (message) schoolChip.title = message;
        else schoolChip.removeAttribute('title');
    }

    const currentPush = () => push && (push.readback_only || push.is_current_decision === true || (push.is_current_decision === undefined && Number(push.local_revision) === Number(record.revision))) ? push : null;
    const retryable = () => (!dirty || currentPush()?.readback_only) && currentPush()?.can_retry === true;
    const inputSignature = mode => JSON.stringify({ status: selectedStatus, reason: reason.control.value.trim(), mode });
    const recovering = mode => intentState.pending?.signature === inputSignature(mode);
    const needsGateCheck = () => gate.code === 'checking' && !ACTIVE.has(currentPush()?.state) && !currentPush()?.readback_only;

    function disable(node, value) {
        node.disabled = value;
        node.setAttribute('aria-disabled', String(value));
        node.dataset.lqDisabled = String(value);
    }
    function paintPills(locked = false) {
        for (const [code, pill] of pills) {
            const selected = code === selectedStatus;
            pill.setAttribute('aria-pressed', String(selected));
            pill.classList.toggle('is-selected', selected);
            pill.dataset.tone = selected ? attendanceTone(code) : 'neutral';
            pill.disabled = locked;
        }
    }
    function renderGate() {
        if (disposed) return;
        const locked = busy || parentBusy() || !editable();
        const activePush = currentPush();
        const active = ACTIVE.has(activePush?.state);
        const readback = retryable() && activePush?.readback_only;
        disable(save, locked);
        disable(savePush, locked || (!recovering('push') && !readback && (checking || !gate.allowed)) || (active && !retryable() && !recovering('push')));
        disable(check, busy || checking || parentBusy());
        reason.control.disabled = locked;
        paintPills(locked);

        const pushLabel = recovering('push') ? '确认保存并推送结果'
            : readback ? '核对推送结果'
            : retryable() ? '重试推送'
            : active ? '正在推送'
            : '保存并推送';
        setButtonLabel(savePush, pushLabel);
        save.setAttribute('aria-busy', String(busy));
        savePush.setAttribute('aria-busy', String(busy));

        let chipText, chipTone, tipText;
        if (checking) {
            chipText = '核对学校…'; chipTone = 'neutral';
            tipText = '正在核对学校点名状态；本地保存不受影响。';
        } else if (activePush?.readback_only) {
            chipText = '待核实推送'; chipTone = 'warning';
            tipText = activePush.message || '上次推送结果待确认，可点击核对。';
        } else if (active) {
            chipText = '推送中'; chipTone = 'info';
            tipText = activePush?.message || '正在后台推送当前学生。';
        } else if (activePush?.state === 'confirmed') {
            chipText = '学校已确认'; chipTone = 'success';
            tipText = `智慧课堂已确认该学生为${stateLabel(activePush.target_status)}。`;
        } else if (gate.allowed) {
            chipText = '学校可推送'; chipTone = 'success';
            tipText = gate.message || '仅推送当前学生；学校已开始过点名，结束后仍可更新。';
        } else {
            const mapped = GATE_CHIPS[gate.code] || ['暂不可推送', 'neutral'];
            chipText = mapped[0]; chipTone = mapped[1];
            tipText = gate.message || '暂不能推送；本地保存不受影响。';
        }
        setChip(schoolChip, chipText, chipTone);
        updateSchoolTip(tipText);
        host.setAttribute('aria-busy', String(busy));
    }
    function renderPush() {
        if (disposed || !push) return;
        const current = currentPush();
        feedback.setAttribute('role', ['failed', 'blocked', 'conflict'].includes(current?.state) ? 'alert' : 'status');
        if (!current) feedback.textContent = '本地记录已更新，此前推送不代表当前状态。';
        else if (current.readback_only) feedback.textContent = `${dirty ? '当前修改尚未保存。' : '本地记录已保留。'}上次推送目标为${stateLabel(current.target_status)}，结果待确认；仅回读学校结果，不会提交当前修改。${current.message || ''}`;
        else if (current.state === 'confirmed') feedback.textContent = `本地已保存，智慧课堂已确认该学生为${stateLabel(current.target_status)}。`;
        else if (ACTIVE.has(current.state)) feedback.textContent = `本地已保存，${current.state === 'outcome_unknown' ? '正在核对学校是否已收到；请勿重复新建请求。' : '正在后台推送当前学生。'}${current.message || ''}`;
        else if (current.state === 'superseded') feedback.textContent = '本地记录已有更新，旧推送已停止。';
        else feedback.textContent = `本地已保存，智慧课堂推送未完成。${current.message || '可核对学校状态后重试推送。'}`;
    }
    function applyStatus(value) {
        if (value.gate) gate = value.gate;
        if (Object.hasOwn(value, 'push')) { push = value.push; intentState.push = push; }
        renderPush();
        renderGate();
    }
    async function readStatus(verify = false, signal) {
        if (disposed || busy || checking) return;
        const generation = ++readEpoch, controller = new AbortController();
        readController?.abort();
        readController = controller;
        const abort = () => controller.abort();
        signal?.addEventListener('abort', abort, { once: true });
        checking = verify;
        renderGate();
        try {
            const value = await request(`${endpoint}/push${verify ? '/check' : ''}`, { ...(verify ? { method: 'POST', body: {} } : {}), signal: controller.signal }, verify ? 95000 : 20000);
            if (disposed || generation !== readEpoch) return;
            applyStatus(value);
        } catch (error) {
            if (disposed || generation !== readEpoch) return;
            gate = { allowed: false, code: 'unavailable', message: `学校状态暂未确认：${error.message || '请重试'}。可继续保存本地。` };
            if (signal) throw error;
        } finally {
            signal?.removeEventListener('abort', abort);
            if (!disposed && generation === readEpoch) {
                checking = false;
                readController = null;
                renderGate();
                if (!verify && needsGateCheck()) void readStatus(true);
            }
        }
    }
    function retain() {
        reason.control.setCustomValidity('');
        dirty = true;
        onDirty(true);
        onDraft({ status: selectedStatus, reason: reason.control.value });
        if (push?.readback_only) renderPush();
        renderGate();
    }
    reason.control.addEventListener('input', retain);

    async function run(action, mode) {
        if (disposed || busy || parentBusy() || !editable()) return;
        busy = true; readEpoch++; readController?.abort(); checking = false; onBusy(true); renderGate();
        feedback.setAttribute('role', 'status');
        feedback.textContent = mode === 'retry' ? '正在恢复原推送请求…' : mode === 'push' ? '正在保存并推送…' : '正在保存…';
        try {
            const response = await action();
            if (disposed) return;
            if (mode !== 'retry') {
                if (!response.local_saved || !response.record) throw new Error('保存结果尚未确认，请使用原请求重试。');
                record = response.record;
                intentState.pending = null;
                intentState.localSaved = true;
                dirty = false;
                onDirty(false);
                onDraft(null);
                reason.control.value = '';
                selectedStatus = validCodes.has(record.status) ? record.status : '';
                onSaved(response);
                feedback.setAttribute('role', 'status');
                feedback.textContent = '本地已保存。';
            }
            applyStatus(response);
        } catch (error) {
            if (disposed) return;
            const rejected = [400, 403, 404, 409, 422].includes(error.status);
            if (rejected) intentState.pending = null;
            feedback.setAttribute('role', 'alert');
            feedback.textContent = mode === 'retry'
                ? `本地记录已保留，推送尚未完成。${error.message || '可使用原请求重试。'}`
                : rejected
                    ? `本次修改未保存，选择与理由已保留。${error.message || '请检查后重试。'}${error.status === 409 ? '可点击右上角刷新后重试。' : ''}`
                    : `保存结果未确认，选择与理由已保留。${error.message || '请使用原请求重试，或刷新核对。'}`;
        } finally {
            busy = false;
            onBusy(false);
            if (!disposed) {
                renderGate();
                if (needsGateCheck()) void readStatus(true);
            }
        }
    }
    function submit(mode) {
        if (disposed || busy || (mode === 'push' && !recovering(mode) && !(retryable() && currentPush()?.readback_only) && (!gate.allowed || checking))) return;
        if (mode === 'push' && retryable()) {
            void run(() => request(`${endpoint}/push/${encodeURIComponent(push.id)}/retry`, { method: 'POST', body: {} }, 95000), 'retry');
            return;
        }
        if (!selectedStatus) {
            feedback.setAttribute('role', 'alert');
            feedback.textContent = '请选择更正后的状态。';
            pills.values().next().value?.focus();
            return;
        }
        reason.control.setCustomValidity(reason.control.value.trim() ? '' : '请填写改签理由。');
        if (!reason.control.reportValidity()) return;
        const data = {
            status: selectedStatus,
            revision: record.revision,
            reason: reason.control.value.trim(),
            mode,
            ...(mode === 'push' ? { expected_binding_revision: gate.binding_revision, expected_remote_checkin_id: gate.remote_checkin_id } : {}),
        };
        const signature = inputSignature(mode);
        if (intentState.pending?.signature !== signature) {
            intentState.pending = { signature, payload: { ...data, idempotency_key: crypto.randomUUID() } };
        }
        void run(() => request(`${endpoint}/corrections`, { method: 'POST', body: intentState.pending.payload }, 95000), mode);
    }

    save.addEventListener('click', () => submit('local'));
    savePush.addEventListener('click', () => submit('push'));
    check.addEventListener('click', () => { void readStatus(true); });

    const poll = createAmbientPoll(signal => readStatus(false, signal), {
        intervalMs: 3000,
        timeoutMs: 22000,
        active: () => !disposed && !busy && !checking && !document.hidden && ACTIVE.has(currentPush()?.state) && getLayerSystem(document).top() === getLayer(),
    });
    renderPush();
    renderGate();
    poll.start(3000);
    void readStatus().then(() => {
        if (!disposed && !gate.allowed && !currentPush()?.readback_only && !['alignment_required', 'historical_round', 'student_push_busy', 'not_current', 'void', 'permission_denied', 'busy'].includes(gate.code)) {
            return readStatus(true);
        }
    });

    return {
        update: renderGate,
        reload() { if (!busy) onReload?.(); },
        destroy() {
            if (disposed) return;
            disposed = true;
            readEpoch++;
            readController?.abort();
            poll.dispose();
            tips.forEach(tip => tip.destroy());
        },
    };
}
