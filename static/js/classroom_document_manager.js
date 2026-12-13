import { apiFetch } from './api.js';
import { button } from './lq/components.js';
import { formatSize, showToast } from './ui.js';
import { Sha256 } from './social/sha256.js';

const request = (path, body, method = body ? 'POST' : 'GET') =>
    apiFetch('/api/materials/' + path, { method, body, silent: true });

async function fingerprint(file, prefix, progress) {
    const sha = new Sha256();
    const proof = new Sha256().update(new TextEncoder().encode(prefix));
    const reader = file.stream().getReader();
    try {
        for (;;) {
            const { value, done } = await reader.read();
            if (done) break;
            sha.update(value);
            proof.update(value);
            progress(value.length);
        }
    } finally { reader.releaseLock(); }
    return { sha256: sha.hex(), proof: proof.hex() };
}

function transfer(url, data, report) {
    return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open('POST', url);
        xhr.responseType = 'json';
        xhr.timeout = 15 * 60 * 1000;
        xhr.upload.onprogress = e => { if (e.lengthComputable) report(e.loaded / e.total); };
        xhr.onload = () => {
            const result = xhr.response;
            if (xhr.status === 200 && result?.status === 'success') resolve(result);
            else reject(new Error(result?.detail?.message || result?.message ||
                (typeof result?.detail === 'string' && result.detail) ||
                (xhr.status === 413 ? '上传内容过大，请分批上传' : '导入失败，请检查登录状态和文件格式')));
        };
        xhr.onerror = xhr.ontimeout = () => reject(new Error('连接中断，请先刷新目录确认导入结果，再重试'));
        xhr.send(data);
    });
}

export function createDocumentManager({ state, config, openModal, closeModal, refresh, openMaterialDetail, control, field }) {
    const modal = field('dialog');
    const content = field('content');
    const status = field('status');
    const offering = config.classOfferingId;
    const library = '/api/classrooms/' + offering + '/materials';
    const selected = () => state.items.filter(item => state.selectedIds.has(Number(item.id)) && item.can_manage);
    const parent = () => Number(state.breadcrumbs.at(-2)?.id) || null;
    const close = () => closeModal(modal);
    control('close').onclick = close;

    function panel(title) {
        field('title').textContent = title;
        content.ondragover = content.ondrop = content.onpaste = null;
        content.replaceChildren();
        status.textContent = '';
        if (!modal.classList.contains('show')) openModal(modal);
    }

    function line(text, target = content) {
        const node = document.createElement('p');
        node.textContent = text;
        target.append(node);
        return node;
    }

    function input(label, value = '', multiline = false) {
        const wrapper = document.createElement('label');
        wrapper.textContent = label;
        const node = document.createElement(multiline ? 'textarea' : 'input');
        node.className = multiline ? 'lq-textarea' : 'lq-input';
        node.dataset.lqComponent = multiline ? 'textarea' : 'input';
        node.maxLength = multiline ? 500 : 120;
        node.value = value;
        wrapper.append(node);
        content.append(wrapper);
        return node;
    }

    async function perform(task) {
        if (modal.hasAttribute('aria-busy')) return;
        modal.setAttribute('aria-busy', 'true');
        control('close').disabled = true;
        content.inert = true;
        status.textContent = '正在处理…';
        try {
            await task();
            if (status.textContent === '正在处理…') status.textContent = '';
        } catch (error) {
            status.textContent = error.message || '操作失败，请重试';
        } finally {
            content.inert = false;
            control('close').disabled = false;
            modal.removeAttribute('aria-busy');
        }
    }

    function action(label, task, variant = 'soft', target = content) {
        const node = button({ label, variant, size: 'sm' });
        node.onclick = () => perform(task);
        target.append(node);
    }

    async function finish(message) {
        showToast(message, 'success');
        await close();
        try { await refresh(); } catch { showToast('操作已完成，请刷新目录', 'warning'); }
    }

    function edit(item, summary = false) {
        panel(!item ? '新建文件夹' : summary ? '修改简介' : '重命名');
        const key = summary ? 'summary' : 'name';
        const editor = input(summary ? '简介（最多 500 字）' : '名称', item?.[key] || '', summary);
        if (!item) line('新文件夹及内容随当前目录共享。');
        action('保存', async () => {
            const value = editor.value.trim();
            if (!summary && (!value || /[\\/]/.test(value) || ['.', '..', '.git'].includes(value.toLowerCase()))) {
                throw new Error('请填写有效名称，不能包含路径分隔符');
            }
            const result = item ? await request(item.id + '/attributes', {
                [key]: value, expected_updated_at: item.updated_at || 'legacy',
            }, 'PATCH') : await request('folders', { name: value, parent_id: state.currentParentId, class_offering_id: offering });
            await finish(result.message);
        }, 'prominent');
    }

    async function batch(items, execute) {
        const failures = [];
        for (const [index, item] of items.entries()) {
            status.textContent = `正在处理 ${index + 1} / ${items.length} · ${item.name}`;
            try {
                await execute(item);
                state.selectedIds.delete(Number(item.id));
            } catch (error) { failures.push(item.name + ' · ' + error.message); }
        }
        if (!failures.length) return finish(`已完成 ${items.length} 项操作`);
        panel('部分操作未完成');
        line(`成功 ${items.length - failures.length} 项，失败 ${failures.length} 项`);
        failures.forEach(message => line(message));
        await refresh();
    }

    async function remove(items) {
        panel('确认删除');
        line('将从教师文档库中永久删除，所有课堂的关联也会解除。此操作无法撤销。');
        const impacts = new Map();
        for (const item of items) {
            const { impact } = await request(item.id + '/delete-impact');
            if (impact.structural_blocker) throw new Error(item.name + ' · ' + impact.structural_blocker);
            impacts.set(item.id, impact);
            line(`${item.name} · ${impact.total_reference_count} 项关联`);
            for (const group of impact.groups || []) {
                if (group.count) line(`${group.label} × ${group.count} · ${group.items.map(i => i.primary).join('、')}`);
            }
        }
        action('永久删除并解除关联', () => batch(items, item => {
            const impact = impacts.get(item.id);
            return request(item.id + '?' + new URLSearchParams({
                impact_token: impact.impact_token, unlink_references: String(!!impact.total_reference_count),
            }), undefined, 'DELETE');
        }), 'destructive');
    }

    async function move(items, id, upOnly = false) {
        const data = await apiFetch(library + (id ? '?parent_id=' + id : ''), { silent: true });
        panel('移动 ' + items.length + ' 项');
        line(['课堂文档库', ...data.breadcrumbs.map(c => c.name)].join(' / '));
        if (!upOnly) {
            if (id) action('上一级', () => move(items, data.breadcrumbs.at(-2)?.id || null));
            for (const folder of data.items.filter(i => i.node_type === 'folder' && i.can_manage && !items.some(s => s.id === i.id))) {
                action('进入 ' + folder.name, () => move(items, folder.id));
            }
        }
        if (id !== state.currentParentId && (!id || data.current_folder?.can_manage)) {
            line('移入后将继承目标目录的共享范围，可能影响其他课堂。同名项目会自动改名。');
            action('移动到这里', () => batch(items, async item => {
                const target = id && (await apiFetch(library + '?parent_id=' + id, { silent: true })).current_folder;
                await request(item.id + '/move', {
                    class_offering_id: offering, target_parent_id: id, expected_updated_at: item.updated_at || 'legacy',
                    expected_target_updated_at: id ? target.updated_at || 'legacy' : 'root',
                });
            }), 'prominent');
        } else line('请选择一个可编辑的目标文件夹');
    }

    async function git(item) {
        const path = item.id + '/repository';
        const { repository: repo } = await request(path);
        panel('Git · ' + item.name);
        line([repo.provider, repo.default_branch, repo.credential_saved ? '已保存凭据' : '未保存凭据'].join(' · '));
        const message = input('提交说明');
        message.maxLength = 200;
        const actions = document.createElement('div');
        actions.className = 'cd-row';
        content.append(actions);
        for (const [key, label] of [['update', '拉取 Pull'], ['commit', '提交 Commit'], ['push', '推送 Push']]) {
            action(label, async () => {
                if (key === 'commit' && !message.value.trim()) throw new Error('请填写提交说明');
                status.textContent = label + '…';
                const result = await request(path + '/command', { action: key, command: key === 'commit' ? message.value.trim() : '' });
                status.textContent = result.message;
                if (result.status === 'success' && key === 'commit') message.value = '';
                await refresh();
            }, 'soft', actions);
        }
        if (repo.credential_supported) {
            const username = input('仓库用户名', repo.credential_username);
            const secret = input('访问令牌');
            secret.type = 'password';
            secret.autocomplete = 'new-password';
            action('保存凭据', async () => {
                if (!secret.value || !username.value.trim()) throw new Error('请填写用户名和访问令牌');
                await request(path + '/credentials', { username: username.value.trim(), secret: secret.value, auth_mode: 'token' });
                secret.value = '';
                status.textContent = '凭据已保存';
            });
        }
    }

    function manage(item) {
        if (!item?.can_manage) return;
        panel(item.name);
        if (item.is_git_repository) action('Git 仓库', () => git(item), 'prominent');
        action('重命名', () => edit(item));
        action('修改简介', () => edit(item, true));
        action('属性', async () => {
            const { attributes: a } = await request(item.id + '/attributes');
            panel('属性');
            for (const text of [a.name, a.material_path, a.summary || '暂无简介',
                a.node_type === 'folder' ? a.child_count + ' 个子项' : formatSize(a.file_size),
                '直接分配至 ' + a.assignment_count + ' 个课堂', '更新于 ' + a.updated_at]) line(text);
        });
        action('详情', async () => { await close(); await openMaterialDetail(item.id); });
        action('删除', () => remove([item]), 'destructive');
    }

    control('mkdir').onclick = () => edit(null);
    control('move').onclick = () => { panel('选择目标目录'); perform(() => move(selected(), state.currentParentId)); };
    control('lift').onclick = () => { panel('移到上一级'); perform(() => move(selected(), parent(), true)); };
    control('remove').onclick = () => perform(() => remove(selected()));

    function upload(initial = []) {
        const queue = new Map();
        const parentId = state.currentParentId;
        panel('上传到 ' + (state.breadcrumbs.at(-1)?.name || '课堂文档库'));
        content.append(field('upload-template').content.cloneNode(true));
        const progress = field('progress');
        const url = field('url');
        const list = field('queue');
        field('clone').hidden = !!parentId;
        function add(files) {
            let renamed = 0;
            for (const file of files) {
                const original = file.webkitRelativePath || file.name;
                let path = original;
                const dot = original.lastIndexOf('.');
                const split = dot > original.lastIndexOf('/') + 1 ? dot : original.length;
                for (let n = 2; queue.has(path); n++) {
                    path = original.slice(0, split) + ' (' + n + ')' + original.slice(split);
                }
                if (path !== original) renamed++;
                queue.set(path, file);
            }
            list.replaceChildren();
            for (const path of Array.from(queue.keys()).slice(0, 30)) line(path, list);
            field('clone').hidden = !!parentId || !!queue.size;
            status.textContent = `已选 ${queue.size} 个文件` + (renamed ? `，已为 ${renamed} 个重名文件改名` : '');
            progress.value = 0;
        }
        if (initial.length) add(initial);
        if (parentId) line('文件随当前目录共享，其他已获授权的课堂也可查看。');
        for (const [key, picker] of [['choose', control('files')], ['directory', field('directory')]]) {
            control(key).onclick = () => picker.click();
            picker.onchange = () => { add(picker.files); picker.value = ''; };
        }
        control('clear').onclick = () => { queue.clear(); url.value = ''; add([]); };
        content.ondragover = event => event.preventDefault();
        content.ondrop = event => {
            event.preventDefault();
            if (!content.inert) add(event.dataTransfer.files);
        };
        content.onpaste = event => {
            if (!content.inert && event.clipboardData.files.length) {
                event.preventDefault();
                add(event.clipboardData.files);
            }
        };
        control('upload-submit').onclick = () => perform(async () => {
            const endpoint = '/api/classrooms/' + offering + '/documents/';
            const data = new FormData();
            let reused = 0;
            if (!queue.size) {
                if (parentId || !url.value.trim()) throw new Error('请先选择文件或填写仓库地址');
                data.append('repository', url.value.trim());
                progress.removeAttribute('value');
                status.textContent = '正在克隆并检查仓库…';
            } else {
                const entries = [];
                const unique = new Map();
                const total = [...queue.values()].reduce((sum, f) => sum + f.size, 0);
                let bytes = 0;
                const prefix = `lanshare:classroom:${config.userInfo.id}:${offering}:`;
                for (const [path, file] of queue) {
                    status.textContent = `计算哈希 ${entries.length + 1} / ${queue.size} · ${path}`;
                    const hashes = await fingerprint(file, prefix, n => {
                        bytes += n;
                        progress.value = 40 * bytes / Math.max(1, total);
                    });
                    entries.push({ relative_path: path, ...hashes });
                    unique.set(hashes.sha256, file);
                }
                const plan = { entries, parent_id: parentId };
                status.textContent = '核对全局文件…';
                const { reuse } = await apiFetch(endpoint + 'check', { method: 'POST', body: plan, silent: true });
                reuse.forEach(hash => unique.delete(hash));
                reused = entries.length - unique.size;
                if (unique.size > 1000) throw new Error('单次最多传输 1000 个新文件，请分批选择');
                data.append('manifest', JSON.stringify(plan));
                for (const [hash, file] of unique) data.append('files', file, hash);
                status.textContent = `传输 ${unique.size} 个文件，引用 ${reused} 个`;
            }
            const result = await transfer(endpoint + 'import', data, fraction => {
                if (!queue.size) return;
                progress.value = 40 + 55 * fraction;
                if (fraction === 1) status.textContent = '正在保存并共享文档…';
            });
            progress.value = 100;
            await finish(result.message + (reused ? `，其中 ${reused} 个直接引用` : ''));
        });
    }

    control('upload').onclick = () => upload();
    document.addEventListener('paste', event => {
        if (!event.clipboardData?.files.length || !state.capabilities.can_upload || modal.classList.contains('show') ||
            !control('upload').getClientRects().length || event.target.closest?.('input,textarea,[contenteditable=true]')) return;
        event.preventDefault();
        upload(event.clipboardData.files);
    });
    return { manage };
}
