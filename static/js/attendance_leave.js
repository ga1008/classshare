import { apiFetch } from './api.js';
import { openDialog, confirm } from './lq/dialogs.js';
import { createDomainButton } from './lq/domain-controls.js';
import { createForm } from './lq/forms.js';
import { bindUpload, createUpload } from './lq/upload.js';

const imageTypes = ['image/png', 'image/jpeg', 'image/webp'];
const mib = 1024 * 1024;
const leaveNames = { SICK_LEAVE: '病假', PERSONAL_LEAVE: '事假' };
let active;

function dateTime(iso) {
    const time = new Date(iso);
    return Number.isNaN(time.getTime()) ? String(iso || '') : time.toLocaleString('zh-CN', {
        timeZone: 'Asia/Shanghai', year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
    });
}

function receiptSummary(result) {
    const identity = [result.class_name, result.student_name, result.student_number].filter(Boolean).join(' · ');
    const minutes = Number(result.duration_minutes);
    const duration = Number.isFinite(minutes) && minutes > 0 ? `（${minutes} 分钟）` : '';
    const lines = [
        [identity, leaveNames[result.leave_type]].filter(Boolean).join(' · '),
        `${dateTime(result.start_at)} 至 ${dateTime(result.end_at)}${duration}`,
        result.reason && `事由：${result.reason}`,
        result.matched_sessions ? `覆盖 ${result.matched_sessions} 节课。其中未点名 ${result.scheduled_sessions} 节，点名中 ${result.active_sessions} 节，已结束 ${result.published_sessions} 节。`
            : '当前课表中没有匹配课次。后续点名时会按登记的请假时段重新匹配。',
        result.published_sessions > 0 && '已结束课次的智慧课堂推送进度可在点名记录中核对。',
        result.unresolved_sessions > 0 && `另有 ${result.unresolved_sessions} 节课的时间信息需要核对。`,
    ];
    const summary = document.createElement('section');
    summary.setAttribute('aria-label', '已登记的请假信息');
    for (const line of lines.filter(Boolean)) {
        const p = document.createElement('p');
        p.textContent = line;
        summary.append(p);
    }
    return summary;
}

export function openAttendanceLeave(trigger) {
    if (active) return active;
    const teacher = trigger.dataset.attendanceLeave === 'teacher';
    if (!teacher && trigger.dataset.attendanceLeave !== 'student') return null;
    const form = document.createElement('form');
    form.className = 'lq-form-section__content';
    const intro = document.createElement('p');
    intro.textContent = teacher
        ? `请填写一名学生的一次请假。写明班级、姓名、请假类型、事由，以及起止时间或具体课次。同名学生请加学号。${trigger.dataset.leaveOffering ? '本次登记仅处理当前课堂。' : '系统会匹配你任教的课次。'}`
        : '一次只提交同一次请假的材料。请上传钉钉审批通过页及个人中心截图，使姓名、学号、班级、请假类型、起止时间和事由清晰可见。其他请假请分次提交。';
    const notice = document.createElement('p');
    const resultHost = document.createElement('div');
    notice.setAttribute('role', 'status');
    resultHost.hidden = notice.hidden = true;
    const submit = createDomainButton({ label: '识别并登记请假', variant: 'prominent' });
    submit.type = 'submit';
    const newForm = createDomainButton({ label: '登记另一次请假', variant: 'soft' });
    newForm.hidden = true;
    let generation = 0, requestKey = crypto.randomUUID(), busy = false, finished = false, upload, controller, destroyed = false;
    const files = new Map();
    const uid = `attendance-leave-${crypto.randomUUID()}`;
    form.id = uid + '-form';
    submit.setAttribute('form', form.id);
    const editor = teacher ? createForm('textarea', {
        id: uid, label: '请假说明', required: true, rows: 4, maxLength: 3000,
        placeholder: '例如：计科一班张同学，11 月 30 日 8:00 至 12:00 因就医请病假。',
    }) : createUpload('upload', {
        id: uid, label: '添加请假截图或照片', accept: imageTypes.join(','), multiple: true,
        policy: '支持 JPG、PNG 和 WebP，最多 6 张，每张不超过 8 MB，共不超过 24 MB。',
    });
    const text = teacher ? editor.querySelector('textarea') : null;
    const setNotice = (message, error = false) => {
        notice.setAttribute('role', error ? 'alert' : 'status');
        notice.textContent = message;
        notice.hidden = !message;
    };
    function gate() {
        submit.disabled = busy || finished || !(teacher ? text.value.trim() : files.size);
        if (teacher) text.disabled = busy;
        form.setAttribute('aria-busy', String(busy));
    }
    function paintFiles() {
        upload?.update({ generation: ++generation, disabled: busy, items: Array.from(files, ([id, file]) => ({
            id, generation: 0, name: file.name, sizeLabel: `${Math.max(1, Math.ceil(file.size / 1024))} KB`, state: busy ? 'uploading' : 'selected',
        })) });
        gate();
    }
    function changed() {
        requestKey = crypto.randomUUID();
        setNotice('');
        gate();
    }
    function cleanup() {
        if (destroyed) return;
        destroyed = true;
        controller?.abort();
        upload?.destroy();
        files.clear();
        active = null;
    }
    form.append(intro, editor, notice, resultHost);
    const footer = document.createElement('div');
    footer.className = 'lq-form-actions__content';
    footer.append(submit, newForm);
    const handle = openDialog({ title: teacher ? '学生请假' : '上传请假条', body: form, footer, size: 'md' }, {
        trigger,
        beforeClose: () => !busy && (finished || !(files.size || text?.value.trim()) || confirm({
            title: '放弃这次请假材料？', message: '关闭后需要重新填写或选择图片。', confirmLabel: '放弃材料', danger: true,
        }, { parentLayer: handle })),
        onDestroy: cleanup, onClose: cleanup,
    });
    active = handle;
    if (teacher) text.addEventListener('input', changed);
    else upload = bindUpload(editor, {
        snapshot: { generation: 0, items: [] },
        onFiles(_fileList, context) {
            const batch = context.files;
            context.input.value = '';
            const total = [...files.values(), ...batch].reduce((size, file) => size + file.size, 0);
            if (batch.some(file => !imageTypes.includes(file.type))) return setNotice('请使用 JPG、PNG 或 WebP 图片。', true);
            if (batch.some(file => !file.size || file.size > 8 * mib)) return setNotice('每张图片必须有内容，且不超过 8 MB。', true);
            if (batch.length + files.size > 6 || total > 24 * mib) return setNotice('一次最多提交 6 张图片，合计不超过 24 MB。请移除多余材料后重试。', true);
            for (const file of batch) files.set(crypto.randomUUID(), file);
            changed();
            paintFiles();
        },
        onAction({ action, id }) {
            if (action === 'remove' && files.delete(id)) { changed(); paintFiles(); }
        },
    });
    newForm.addEventListener('click', () => {
        finished = false;
        resultHost.replaceChildren();
        resultHost.hidden = true;
        newForm.hidden = true;
        intro.hidden = editor.hidden = submit.hidden = false;
        changed();
        (text || upload.input).focus();
    });
    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (submit.disabled || !form.reportValidity()) return;
        const body = new FormData();
        body.set('request_key', requestKey);
        if (teacher) {
            body.set('description', text.value.trim());
            if (trigger.dataset.leaveOffering) body.set('offering_id', trigger.dataset.leaveOffering);
        } else for (const file of files.values()) body.append('files', file, file.name);
        busy = true;
        paintFiles();
        setNotice('正在识别请假信息并匹配课次…');
        controller = new AbortController();
        const deadline = window.setTimeout(() => controller.abort(), 180000);
        try {
            const result = await apiFetch('/api/attendance/leave', { method: 'POST', body, silent: true, signal: controller.signal });
            if (destroyed) return;
            if (!result?.ok || !leaveNames[result.leave_type]) throw new Error('尚未取得请假登记回执，请使用相同材料重试。');
            finished = true;
            files.clear();
            if (text) text.value = '';
            intro.hidden = editor.hidden = submit.hidden = true;
            resultHost.replaceChildren(receiptSummary(result));
            resultHost.hidden = false;
            newForm.hidden = false;
            setNotice(result.already_registered ? '这次请假已登记，教师后续所作的更正已保留。' : '请假已登记');
            newForm.focus();
            document.dispatchEvent(new CustomEvent('classroom:attendance-changed'));
        } catch (error) {
            if (destroyed) return;
            const detail = error.data?.detail || error.details || {};
            const missing = Array.isArray(detail.missing_fields) ? detail.missing_fields.join('、') : '';
            const message = controller.signal.aborted ? '回执等待超时。请保留当前材料重试。' : detail.message || error.message || '登记失败，请重试。';
            setNotice([message, missing && `请补充：${missing}。`].filter(Boolean).join(' '), true);
        } finally {
            window.clearTimeout(deadline);
            busy = false;
            if (!destroyed) paintFiles();
        }
    });
    gate();
    return handle;
}
