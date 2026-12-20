import { bindUpload } from './lq/upload.js';

const api = '/api/software-tools';
const byId = id => document.getElementById('sw-' + id);
const status = byId('status');
const form = byId('form');

function disabled(button, flag) {
    button.disabled = flag;
    button.classList.toggle('is-disabled', flag);
    if (flag) {
        button.setAttribute('aria-disabled', 'true');
        button.dataset.lqDisabled = 'true';
    } else {
        button.removeAttribute('aria-disabled');
        delete button.dataset.lqDisabled;
    }
}


const local = byId('local');
if (local) {
    const share = byId('distribute');
    const notice = byId('transfer');
    const labels = {
        unavailable: '请打开课声并启用最新版扩展，也可直接下载。',
        signin: '请先在课声登录同一账号。',
        accepted: '已交给课声，请在客户端确认并查看进度。',
        room: '请先入场，由教师打开教室互联。',
        busy: '课声正在处理其他任务，请稍后重试。',
        denied: '请核对两端账号和工具权限，刷新后再试。',
        retry: '未收到确认，请先查看课声，再决定是否重试。'
    };
    let active;
    function handoff(purpose) {
        if (active) return;
        notice.hidden = false;
        notice.textContent = '正在连接课声…';
        const buttons = [local, share].filter(Boolean);
        buttons.forEach(b => disabled(b, true));
        const abort = active = new AbortController();
        let port, id, ready = false, sent = false;
        const timer = setTimeout(() => finish(sent ? 'retry' : 'unavailable'), 20000);
        function finish(result) {
            if (active !== abort) return;
            active = null;
            clearTimeout(timer);
            abort.abort();
            port?.disconnect();
            buttons.forEach(b => disabled(b, false));
            notice.textContent = Object.hasOwn(labels,result) ? labels[result] : labels.unavailable;
            const store = result === 'unavailable' && document.getElementById('ce-store');
            if (store) notice.append(' ', store.content.cloneNode(true));
        }
        function send(op, extra = {}) {
            id = crypto.randomUUID().replaceAll('-', '');
            port.postMessage({v:1, id, op, ...extra});
        }
        window.addEventListener('pagehide', () => finish('retry'), {signal:abort.signal, once:true});
        try {
            port = (window.classEchoBridge || chrome.runtime).connect(local.dataset.ceExtension || 'ccioefcgkmdfnmjnnldgfkbichmmpacd', {name:'ce.web.v1'});
            port.onDisconnect.addListener(() => { void window.chrome?.runtime?.lastError; finish(sent ? 'retry' : 'unavailable'); });
            port.onMessage.addListener(async m => {
                if (active !== abort || m?.v !== 1 || m.id !== id) return;
                if (sent || m.state !== 'ready') return finish(m.state);
                if (ready) return;
                ready = true;
                try {
                    const response = await fetch('/api/classecho/v1/resource-intents', {
                        method:'POST', credentials:'same-origin', redirect:'error', cache:'no-store', signal:abort.signal,
                        headers:{'Content-Type':'application/json','X-ClassEcho-Intent':'resource-v1'},
                        body:JSON.stringify({kind:'software_tool',resource_id:local.dataset.tool,
                            revision:Number(local.dataset.revision), purpose})
                    });
                    if (!response.ok) return finish(response.status === 429 ? 'busy' : 'denied');
                    const {intent} = await response.json();
                    if (active !== abort || !/^[a-f0-9]{32}$/.test(intent)) return finish('denied');
                    sent = true;
                    send('resource', {intent});
                } catch { finish('retry'); }
            });
            send('hello');
        } catch { finish('unavailable'); }
    }
    local.addEventListener('click', () => handoff('save'));
    share?.addEventListener('click', () => handoff('share'));
}

async function request(path, method = 'GET', value, signal) {
    const options = { method, signal, cache: 'no-store', credentials: 'same-origin', headers: { Accept: 'application/json' } };
    if (value !== undefined) {
        const binary = value instanceof Blob;
        options.headers['Content-Type'] = binary ? 'application/octet-stream' : 'application/json';
        options.body = binary ? value : JSON.stringify(value);
    }
    const response = await fetch(api + path, options);
    const body = await response.json().catch(() => null);
    if (!response.ok || !body) {
        if (response.status === 401 || response.redirected) throw new Error('登录已过期，请重新登录');
        if (response.status === 413) throw new Error('文件或分片超过服务器限制');
        const message = Array.isArray(body?.detail) ? body.detail[0]?.msg?.replace(/^Value error, /, '') : body?.detail;
        throw new Error(typeof message === 'string' ? message : '请求未完成，请检查网络后重试');
    }
    return body;
}

byId('share')?.addEventListener('click', async ({ currentTarget: button }) => {
    // A teacher management URL is not a student landing page. No authorization in the link.
    const link = new URL('/tools?tool=' + button.dataset.tool, location.origin).href;
    const message = byId('shared');
    message.hidden = false;
    try {
        await navigator.clipboard.writeText(link);
        message.textContent = '已复制链接，开放范围不变';
    } catch {
        message.textContent = link;
        window.getSelection()?.selectAllChildren(message);
    }
});
byId('copy')?.addEventListener('click', async () => {
    const code = byId('digest');
    try {
        await navigator.clipboard.writeText(code.textContent);
        status.textContent = '已复制 SHA-256';
    } catch {
        window.getSelection()?.selectAllChildren(code);
        status.textContent = '已选中，请手动复制';
    }
});
byId('remove')?.addEventListener('click', async ({ currentTarget: button }) => {
    disabled(button, true);
    try {
        await request('/' + button.dataset.tool + '?revision=' + button.dataset.revision, 'DELETE');
        location.replace(button.dataset.back);
    } catch (error) {
        byId('delete-error').textContent = error.message;
        disabled(button, false);
    }
});

function checksum(file, challenge, signal) {
    return new Promise((resolve, reject) => {
        signal.throwIfAborted();
        const worker = new Worker(form.dataset.worker, { type: 'module' });
        const stop = () => { worker.terminate(); signal.removeEventListener('abort', abort); };
        const abort = () => { stop(); reject(signal.reason); };
        signal.addEventListener('abort', abort, { once: true });
        worker.onmessage = ({ data }) => {
            if (data.progress !== undefined) {
                byId('progress').textContent = '本地校验 ' + data.progress + '%';
                return;
            }
            stop();
            if (data.error) reject(new Error(data.error));
            else resolve(data);
        };
        worker.onerror = () => { stop(); reject(new Error('无法启动本地校验，请刷新后重试')); };
        worker.postMessage({ file, challenge });
    });
}

function configureUpload() {
    const root = byId('package');
    const progress = byId('progress');
    let file, ticket, current, generation = 0, ready = false;
    const suggested = new Map();
    function paint(state, extra = {}) {
        const items = file ? [{ id: 'package', generation: 1, name: file.name, state,
            sizeLabel: (file.size / 1048576).toFixed(2) + ' MB', ...extra }] : [];
        controller.update({ generation: ++generation, items });
        ready = state === 'uploaded';
        disabled(byId('save'), !ready);
    }
    function suggest(key, value) {
        const control = form.elements.namedItem(key);
        if (!control.value || control.value === suggested.get(key)) {
            control.value = value || '';
            suggested.set(key, control.value);
            control.dispatchEvent(new Event('change', { bubbles: true }));
        }
    }
    async function transfer() {
        current = new AbortController();
        const signal = current.signal;
        byId('stop-wrap').hidden = false;
        byId('existing-wrap').hidden = true;
        status.textContent = '';
        progress.textContent = '准备校验…';
        paint('validating', { removable: false });
        try {
            const { challenge } = await request('/challenge', 'GET', undefined, signal);
            const hashes = await checksum(file, challenge, signal);
            progress.textContent = '正在核对文件…';
            let result = await request('/prepare', 'POST', { filename: file.name, size: file.size, ...hashes }, signal);
            if (result.existing_id) {
                byId('existing').href = form.dataset.back + '&tool=' + result.existing_id;
                byId('existing-wrap').hidden = false;
                paint('rejected', { reason: '你已保存相同文件，可以直接编辑已有工具。' });
                progress.textContent = '';
                return;
            }
            ticket = result.upload_id;
            removePending(ticket);
            if (!result.ready) {
                const target = '/uploads/' + ticket;
                let offset = result.received;
                while (offset < file.size) {
                    progress.textContent = '上传中 ' + Math.floor(100 * offset / file.size) + '%';
                    paint('uploading', { progress: 100 * offset / file.size, removable: false });
                    const block = file.slice(offset, offset + result.chunk_size);
                    const chunk = await request(target + '?offset=' + offset, 'PUT', block, signal);
                    if (chunk.received !== offset + block.size) throw new Error('分片回执异常，请重试');
                    offset = chunk.received;
                }
                paint('uploading', { progress: 100, removable: false });
                progress.textContent = '服务器正在校验…';
                result = await request(target + '/complete', 'POST', undefined, signal);
            }
            if (!result.ready || result.upload_id !== ticket) throw new Error('未收到校验回执，请重试');
            const copy = result.template;
            suggest('name', copy?.name || file.name.replace(/\.[^.]+$/, '').slice(0, 100));
            for (const key of ['version', 'platform', 'introduction', 'instructions']) suggest(key, copy?.[key]);
            progress.textContent = result.reused ? '相同文件，已免上传' : '校验通过';
            if (copy) progress.textContent += ' · 已带入可见介绍，可独立修改';
            paint('uploaded', { confirmation: { id: ticket } });
        } catch (error) {
            progress.textContent = '';
            paint('failed', { reason: signal.aborted ? '已暂停，点击重试可续传' : error.message || '上传失败，请重试' });
        } finally {
            current = null;
            byId('stop-wrap').hidden = true;
        }
    }
    function removePending(id) {
        form.querySelector('[data-pending="' + id + '"]')?.remove();
        if (!form.querySelector('[data-pending]')) byId('pending')?.remove();
    }
    for (const button of form.querySelectorAll('[data-discard]')) {
        button.addEventListener('click', async () => {
            const id = button.dataset.discard;
            disabled(button, true);
            try {
                await request('/uploads/' + id, 'DELETE');
                removePending(id);
            } catch (error) { progress.textContent = error.message; disabled(button, false); }
        });
    }
    byId('stop').addEventListener('click', () => current?.abort());
    const controller = bindUpload(root, {
        snapshot: { generation, items: [] },
        onFiles(files, context) {
            const selected = files[0], multiple = files.length !== 1;
            context.input.value = '';
            if (file) { progress.textContent = '请先移除当前文件'; return; }
            if (multiple || !selected.size || selected.size > Number(form.dataset.limit) ||
                !context.input.accept.split(',').some(s => selected.name.toLowerCase().endsWith(s))) {
                progress.textContent = '请选择一个符合格式和大小限制的非空安装包或压缩包';
                return;
            }
            file = selected;
            return transfer();
        },
        async onAction({ action }) {
            if (current) return;
            if (action === 'retry') return transfer();
            progress.textContent = '';
            if (ticket) {
                paint('removing');
                try { await request('/uploads/' + ticket, 'DELETE'); }
                catch (error) { progress.textContent = '已从表单移除，未清理的临时文件将在过期后回收'; }
            }
            file = ticket = null;
            byId('existing-wrap').hidden = true;
            paint('selected');
        },
    });
    // A native selection can precede hydration on a slow classroom network.
    if (controller.input.files?.length) controller.input.dispatchEvent(new Event('change'));
    return () => ready ? ticket : null;
}

if (form) {
    const scope = byId('scope');
    const upload = byId('package') ? configureUpload() : null;
    const selection = () => [...form.querySelectorAll('[name=class_ids]:checked')].map(el => Number(el.value));
    function targets() {
        for (const box of form.querySelectorAll('[data-target]')) box.hidden = box.dataset.target !== scope.value;
        if (byId('selected')) byId('selected').textContent = '已选 ' + selection().length + ' 个班级';
    }
    form.addEventListener('change', targets);
    targets();
    byId('find-class')?.addEventListener('input', ({ target }) => {
        const query = target.value.trim().toLowerCase();
        for (const row of form.querySelectorAll('[data-class]')) row.hidden = !row.dataset.class.toLowerCase().includes(query);
    });
    let saving = false;
    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (saving) return;
        const fields = new FormData(form);
        const body = {};
        for (const key of ['name', 'version', 'platform', 'introduction', 'instructions', 'scope_level']) {
            body[key] = fields.get(key).trim();
            if (!body[key] && key !== 'instructions') { status.textContent = '请填写完整的工具信息'; return; }
        }
        if (scope.value === 'class') {
            body.class_ids = selection();
            if (!body.class_ids.length || body.class_ids.length > 100) { status.textContent = '请选择 1 到 100 个班级'; return; }
        } else if (['school', 'college', 'department'].includes(scope.value)) {
            body.organization = fields.get(scope.value);
            if (!body.organization) { status.textContent = '请选择所属组织'; return; }
        }
        const id = form.dataset.tool;
        if (id) body.revision = Number(form.dataset.revision);
        else if (!(body.upload_id = upload())) { status.textContent = '请先完成安装包校验'; return; }
        saving = true;
        form.inert = true;
        disabled(byId('save'), true);
        status.textContent = '保存中…';
        try {
            const result = await request(id ? '/' + id : '', id ? 'PATCH' : 'POST', body);
            location.replace(form.dataset.back + '&tool=' + result.id);
        } catch (error) {
            status.textContent = error.message;
            saving = false;
            form.inert = false;
            disabled(byId('save'), !!upload && !upload());
        }
    });
}
