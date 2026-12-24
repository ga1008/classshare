import { escapeHtml } from './ui.js';

const API = '/api/classecho/v1/';
const id = () =>
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) => n.toString(16).padStart(2, '0')).join('');
const safe = (value) => escapeHtml(String(value ?? ''));
const paths = {
    back: 'M19 12H5m7-7-7 7 7 7',
    close: 'M6 6l12 12M6 18 18 6',
    reload: 'M20 10a8 8 0 1 0-1 7M20 4v6h-6',
    down: 'M5 9l7 7 7-7',
    trash: 'M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7',
};
function button(op, label, variant = 'glass', icon = '', key = '') {
    const mark = icon ? `aria-label="${label}" data-tip="${label}" title="${label}"` : '';
    const face = icon
        ? `<svg aria-hidden="true" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[icon]}"/></svg>`
        : label;
    return `<button data-lq-component="button" class="lq-btn lq-btn--sm lq-btn--${variant}" type="button" data-quiz-op="${op}" data-key="${key}" ${mark}>${face}</button>`;
}
const label = { draft: '待核对', generating: '正在出题', failed: '需手工补题', published: '已发布' };
const blank = () => ({ title: '', prompt: '', options: ['', ''], correct: -1, show_results: 'teacher_only' });
const question = (key) => 'assistant-drafts/' + key;

// Keep the editor outside the replaceable live snapshot. No drafts in storage, URLs or WebView messages.
export function initLessonQuizzes(root, offering, host) {
    const box = root.querySelector('[data-quiz-inbox]');
    if (!box) return null;
    const listURL = 'classrooms/' + offering + '/assistant-drafts';
    const target = safe(box.dataset.className);
    let catalog,
        current,
        mode = '',
        timer,
        epoch = 0,
        busy = false,
        dirty = false,
        pending,
        suspended = false,
        composing = false;
    let command = id(),
        recover = null,
        resultTimer,
        watchResult = false,
        nextRead = 0;
    const frame = () => {
        const f = catalog.frame;
        if (!f) throw Error('请先在课声主持本节课');
        return { run_id: f.run_id, epoch: f.epoch, version: f.version, command_id: command, reviewed: true };
    };
    const field = (s) => box.querySelector(s);
    let personalKey = '',
        reviewProof = '';
    function clear() {
        epoch++;
        clearTimeout(timer);
        clearTimeout(resultTimer);
        resultTimer = null;
        pending?.abort();
        watchResult = false;
        composing = false;
        box.removeAttribute('aria-busy');
        personalKey = reviewProof = '';
        current = catalog = pending = recover = null;
        mode = '';
        dirty = suspended = busy = false;
        box.hidden = true;
        box.replaceChildren();
    }
    async function call(path, body, method = body ? 'POST' : 'GET') {
        const stamp = epoch;
        const controller = new AbortController();
        pending = controller;
        const timeout = setTimeout(() => controller.abort(), 12000);
        try {
            const res = await fetch(API + path, {
                method,
                cache: 'no-store',
                credentials: 'same-origin',
                redirect: 'error',
                headers: {
                    'Content-Type': 'application/json',
                    'X-ClassEcho-Intent': 'quiz-v1',
                    ...(personalKey && path === question(personalKey)
                        ? { 'X-ClassEcho-Personal': reviewProof || 'confirmed' }
                        : {}),
                },
                body: body ? JSON.stringify(body) : undefined,
                signal: controller.signal,
            });
            const data = await res.json();
            if (stamp !== epoch) throw Error('已关闭');
            if ([401, 403].includes(res.status)) {
                clear();
                throw Error('权限已变化');
            }
            if (!res.ok)
                throw Object.assign(
                    Error(
                        res.status === 422 && !data.detail
                            ? '请检查题干与选项'
                            : data.detail || '暂时无法处理，请稍后刷新',
                    ),
                    { code: res.status },
                );
            return data;
        } finally {
            clearTimeout(timeout);
            if (pending === controller) pending = null;
        }
    }
    function status(message) {
        const node = field('[data-quiz-status]');
        if (node) node.textContent = message;
    }
    function receiptPrompt() {
        // Until the server answers, neither "edit" nor "keep draft" is reliable.
        field('[data-quiz-actions]').replaceChildren();
        field('[data-quiz-recover]').innerHTML =
            button('receipt', '核对发布结果', 'prominent') + button('close', '返回互动', 'ghost');
        field('[data-quiz-op="receipt"]').focus({ preventScroll: true });
    }
    async function act(action, message = '正在读取…') {
        if (busy) return;
        const stamp = epoch;
        busy = true;
        clearTimeout(timer);
        status(message);
        box.setAttribute('aria-busy', 'true');
        const hold = field('[data-quiz-body]');
        if (hold) hold.inert = true;
        try {
            await action();
            if (stamp === epoch && field('[data-quiz-status]')?.textContent === message) status('');
        } catch (err) {
            if (stamp !== epoch) return;
            if (!mode) {
                box.hidden = false;
                box.innerHTML = button('sync', '重新读取课堂草稿');
                return;
            }
            status(err.code ? err.message : '连接中断，输入已保留。请核对结果。');
            if (recover) {
                status(err.code ? err.message : '未收到发布回执，请先核对结果。');
                receiptPrompt();
                return;
            }
            const actions = field('[data-quiz-recover]');
            if (actions) {
                actions.innerHTML =
                    err.code === 409 && current?.draft_id
                        ? button('conflict', '对照最新版本')
                        : button('list', '查看草稿列表');
            }
        } finally {
            if (stamp === epoch) {
                busy = false;
                box.removeAttribute('aria-busy');
                if (hold) hold.inert = false;
            }
        }
    }
    async function load() {
        catalog = await call(listURL);
        if (String(catalog.teacher) !== box.dataset.teacherId) {
            clear();
            throw Error('账号已变更');
        }
    }
    function strip() {
        mode = '';
        current = recover = null;
        dirty = false;
        watchResult = false;
        const todo = catalog.items.filter((q) => q.kind === 'quiz' && q.state !== 'published');
        const review = catalog.items.filter((q) => q.kind === 'review').length + catalog.oral.length;
        box.hidden =
            !todo.length &&
            !review &&
            !catalog.items.length &&
            !catalog.features.drafts &&
            !catalog.features.review;
        const waiting = todo.filter((q) => q.state === 'generating').length;
        const text =
            todo.length > waiting
                ? `有 ${todo.length - waiting} 道待核对`
                : waiting
                  ? '正在出题'
                  : review
                    ? `${review} 项待复习`
                    : '本课草稿';
        box.innerHTML = `<div class="ceq-bar">${button('list', text, todo.length ? 'soft' : 'glass')}
          ${catalog.features.generation ? button('generate', 'AI 出题', 'ghost') : ''}
          ${button('sync', '刷新课堂草稿', 'ghost', 'reload')}</div>`;
    }
    function sync() {
        if (mode || document.hidden) return;
        return act(async () => {
            await load();
            strip();
        });
    }
    function panel(next, title, body, primary = '', note = '') {
        mode = next;
        watchResult = false;
        box.hidden = false;
        dirty = false;
        command = id();
        recover = null;
        box.innerHTML = `<section data-lq-component="surface" class="lq-surface interaction-create-panel ceq-panel">
          <div class="ceq-bar"><strong tabindex="-1">${safe(title)}</strong>
            ${next !== 'list' ? button('list', '返回草稿', 'ghost', 'back') : button('sync', '刷新列表', 'ghost', 'reload')}
            ${button('close', '收起并隐藏', 'ghost', 'close')}</div>
          <div data-quiz-body>${body}</div>
          <div data-quiz-status role="status" aria-live="polite">${safe(note)}</div>
          <div class="ceq-bar" data-quiz-recover></div><div class="ceq-bar" data-quiz-actions>${primary}</div>
        </section>`;
        field('strong').focus({ preventScroll: true });
        box.scrollIntoView({ block: 'nearest' });
    }
    function list() {
        current = null;
        personalKey = reviewProof = '';
        const f = catalog.features;
        const rows = catalog.items
            .map((q, index) => {
                const caption = q.kind === 'review' ? '复习笔记' : label[q.state] || '待核对';
                const later = q.kind === 'review' && q.run_id !== catalog.frame?.run_id;
                const title =
                    q.state === 'published'
                        ? q.run_id === catalog.frame?.run_id
                            ? '查看分布'
                            : '查看回执'
                        : '查看';
                const entry = later
                    ? window.classEchoBridge?.surface === 2
                        ? '<small>请用本人设备回看</small>'
                        : button('personal', '在本人设备查看', 'glass', '', q.draft_id)
                    : button('open', title, 'glass', '', q.draft_id);
                return `<div class="ceq-bar"><span>${index + 1}. ${caption} · ${safe(q.lesson_name)} · ${new Date(q.updated * 1000).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' })}</span>
             ${entry}</div>`;
            })
            .join('');
        const oral = catalog.oral
            .map(
                (r) =>
                    `<div class="ceq-bar"><span>第 ${r.ordinal} 次抽答 · 未确认口答</span>${button('oral', '回访', 'glass', '', r.result_id)}</div>`,
            )
            .join('');
        panel(
            'list',
            '课堂草稿与复习',
            `<div class="ceq-bar">
            ${f.drafts ? button('new', '手工出题', 'prominent') : ''}
            ${f.generation ? button('generate', 'AI 出题') : ''}
            ${f.drafts && host.selected()?.kind === 'quiz' ? button('reuse', '用当前测验改题') : ''}
            ${f.review ? button('review', '记复习要点') : ''}</div>
            ${oral}${rows || (!oral ? '<p>还没有草稿</p>' : '')}`,
            '',
            '仅本人可见 · ' +
                (catalog.frame ? '本节课已连接' : catalog.manage_review ? '课后可整理复习笔记' : '当前仅可查阅'),
        );
    }
    function lengths(s) {
        return [...s].length;
    }
    function check(input, message) {
        const body = field('[data-quiz-body]');
        if (body) body.inert = false;
        status(message);
        input.setAttribute('aria-invalid', 'true');
        input.focus();
        return null;
    }
    function readQuiz(form) {
        const input = (name) => form.elements.namedItem(name);
        const title = input('title').value.trim(),
            prompt = input('prompt').value.trim();
        if (lengths(title) > 80) return check(input('title'), '标题最多 80 字');
        if (!prompt || lengths(prompt) > 500) return check(input('prompt'), '请填写 1 至 500 字的题干');
        const opts = Array.from(form.querySelectorAll('[name=option_label]'));
        const unique = new Set(),
            options = [];
        for (const el of opts) {
            const text = el.value.trim(),
                key = text.normalize('NFKC').toLowerCase();
            if (!text || lengths(text) > 120) return check(el, '每个选项请填写 1 至 120 字');
            if (unique.has(key)) return check(el, '请换一个不同的选项');
            unique.add(key);
            options.push(text);
        }
        const correct = Array.from(form.querySelectorAll('[name=correct_option]')).findIndex((r) => r.checked);
        if (correct < 0) return check(form.querySelector('[name=correct_option]'), '请核对一个正确选项');
        return { title, prompt, options, correct, show_results: input('show_results').value };
    }
    function edit(value = blank()) {
        const citation = current?.quote
            ? `<details><summary>查看出题依据</summary><p>${safe(current.quote)}</p></details>`
            : '';
        panel(
            'edit',
            current?.parent_activity ? '换个条件再测' : '核对随堂测',
            citation +
                `<form data-quiz-form class="interaction-create-form" novalidate autocomplete="off">${host.renderQuizFields('quiz', value.options)}</form>`,
            button('preview', '保存并预览', 'prominent') +
                button('save', '只存草稿') +
                (current?.draft_id ? button('discard', '丢弃草稿', 'ghost', 'trash') : ''),
            current?.draft_id ? '仅本人可见 · 尚未发布' : '仅在本页 · 尚未保存',
        );
        const form = field('form');
        form.elements.title.value = value.title;
        form.elements.prompt.value = value.prompt;
        const visibility = form.elements.show_results;
        visibility.querySelector('[value=always]')?.remove();
        visibility.value = value.show_results;
        form.querySelectorAll('[name=correct_option]').forEach((el, i) => {
            el.checked = i === value.correct;
        });
        form.querySelectorAll('[maxlength]').forEach((el) => el.removeAttribute('maxlength'));
        form.querySelectorAll('[name=option_label]').forEach((el, i) =>
            el.setAttribute('aria-label', '选项 ' + (i + 1)),
        );
    }
    function preview(data) {
        const q = data.quiz;
        const disclosure = host.visibility.find((r) => r.key === q.show_results)?.label;
        panel(
            'preview',
            '学生将看到',
            `<strong>${safe(q.title)}</strong><p>${safe(q.prompt)}</p>
         <ol type="A">${q.options.map((o) => `<li>${safe(o)}</li>`).join('')}</ol>
         <p>${target} · 在籍 ${data.eligible} 人 · ${disclosure}</p>
         <details><summary>仅本人核对正确项</summary>${String.fromCharCode(65 + q.correct)} · ${safe(q.options[q.correct])}</details>`,
            button('publish', '确认发布', 'prominent') +
                button('edit', '修改题目') +
                button('close', '保留草稿', 'ghost'),
            '发布后学生即可作答，已送达的内容无法收回',
        );
        current = data;
    }

    function textEditor(type, oral = '') {
        const ai = type === 'generate';
        panel(
            type,
            ai ? '根据一段课件出题' : oral ? '回访未确认口答' : '课后复习',
            `<label class="interaction-field"><span>${ai ? '核对用于出题的节选' : '匿名要点'}</span>
             <textarea data-lq-component="textarea" class="lq-textarea" rows="4" autocomplete="off" placeholder="${ai ? '粘贴本节课的定义、例题或原文' : '下节课要回看的问题'}"></textarea></label>`,
            (ai ? button('make', '核对并生成草稿', 'prominent') : button('keep', '带到复核', 'prominent')) +
                (oral || current?.draft_id
                    ? button('covered', '已讲') + button('discard', '丢弃', 'ghost', 'trash')
                    : ''),
            ai
                ? '只将这段文字发给模型。先移除身份信息，生成后仍要确认发布。'
                : '限本人设备复习 · 保存 7 天，不记成绩',
        );
        field('textarea').value = current?.note || '';
        if (oral) current = { oral_id: oral };
    }
    async function open(key, attempt = 0) {
        const item = await call(question(key));
        current = item;
        const live =
            catalog.frame?.run_id === item.run_id &&
            catalog.frame?.epoch === item.epoch &&
            catalog.frame?.version === item.version;
        if (item.state === 'published') {
            if (item.status === 'deleted') {
                panel('read', '活动已删除', '<p>已保留原发布回执，无法再次发布。</p>');
                return;
            }
            await showResult(item, live);
            return;
        }
        if (item.kind === 'review' && catalog.manage_review && item.state === 'draft') {
            textEditor('review');
            return;
        }
        if (item.kind === 'quiz' && live && catalog.features.drafts && item.state === 'draft') {
            edit(item.quiz);
            return;
        }
        if (item.state === 'generating' && live && catalog.features.drafts) {
            panel(
                'waiting',
                '正在出题',
                '<p>可以收起后继续授课</p>',
                button('manual', '改为手工出题') +
                    button('cancel', '停止出题') +
                    button('open', '查询进度', 'ghost', 'reload', key),
            );
            if (attempt < 10)
                timer = setTimeout(
                    () => {
                        if (!document.hidden && !suspended && mode === 'waiting')
                            act(() => open(key, attempt + 1));
                    },
                    Math.min(12000, 1800 + 1200 * attempt),
                );
            return;
        }
        if (item.state === 'failed' && live && catalog.features.drafts) {
            edit();
            status('出题未完成，可手工补题。没有自动重发。');
            return;
        }
        const q = item.quiz;
        panel(
            'read',
            '私人记录',
            q
                ? `<p>${safe(q.prompt)}</p><ol type="A">${q.options.map((s) => `<li>${safe(s)}</li>`).join('')}</ol>
            <details><summary>正确项</summary>${safe(q.options[q.correct])}</details>`
                : `<p>${safe(item.note || '暂无可显示的内容')}</p>`,
            button('discard', '丢弃', 'ghost', 'trash'),
            '原场次已结束或未开放编辑',
        );
    }
    function sample(s, title) {
        const rate =
            s.correct === null || !s.answered
                ? ''
                : ` · 正确 ${s.correct}/${s.answered}（${Math.round((1000 * s.correct) / s.answered) / 10}%）`;
        return `<div><strong>${title} · ${safe(s.title)}</strong>
            <p>在籍 ${s.eligible} · 有效作答 ${s.answered} · 未答 ${s.unanswered}${rate}</p>
            <div class="ceq-bar">${s.options.map((o) => `<span>${o.key}　${o.count} 人</span>`).join('')}</div></div>`;
    }
    async function distribution(item) {
        const data = await call(question(item.draft_id) + '/comparison');
        return (
            sample(data.current, '本题') +
            (data.previous
                ? sample(data.previous, '原题') + '<small>两次作答人员可能不同，请分别看人数。</small>'
                : '')
        );
    }
    // Coalesce a burst of classroom notifications. Leave focus and controls alone.
    function changed() {
        if (!watchResult || suspended || document.hidden || resultTimer) return;
        const item = current;
        resultTimer = setTimeout(
            async () => {
                resultTimer = null;
                if (!watchResult || item !== current || suspended || document.hidden) return;
                if (busy) {
                    changed();
                    return;
                }
                const stamp = epoch;
                nextRead = Date.now() + 2000;
                try {
                    const html = await distribution(item);
                    if (stamp === epoch && watchResult && item === current && !busy) {
                        field('[data-quiz-body]').innerHTML = html;
                        status('');
                    }
                } catch (err) {
                    if (stamp !== epoch || !watchResult || item !== current || busy) return;
                    if (err.code === 429) nextRead = Date.now() + 30000;
                    status('分布未更新，可稍后刷新');
                }
            },
            Math.max(550, nextRead - Date.now()),
        );
    }
    async function showResult(item, live) {
        current = item;
        let content = '';
        if (live && catalog.features.insights) {
            try {
                content = await distribution(item);
            } catch (e) {
                if (!catalog) return;
            }
        }
        if (!catalog) return;
        panel(
            'result',
            '已发布 · ' + target,
            content ||
                `<p>${safe(item.quiz?.title || '随堂测 #' + item.activity_id)} · ${item.status === 'closed' ? '已结束' : '在互动区查看学生回应'}</p>`,
            (live && item.quiz && catalog.features.drafts ? button('again', '换个条件再测', 'prominent') : '') +
                button('open', '刷新分布', 'glass', 'reload', item.draft_id) +
                button('close', '返回互动', 'ghost'),
        );
        watchResult = Boolean(live && catalog.features.insights);
    }
    function saveBody() {
        const q = readQuiz(field('form'));
        if (!q) return;
        const data = { quiz: q };
        if (current?.draft_id)
            return [question(current.draft_id), { ...data, revision: current.revision, action: 'save' }, 'PATCH'];
        return [
            listURL,
            { ...frame(), ...data, parent: current?.parent_activity || null, origin: current?.origin || 'manual' },
        ];
    }
    async function published(item) {
        recover = null;
        host.published(item);
        current = { ...current, ...item };
        await showResult(current, true);
    }
    async function action(op, key) {
        if (op === 'close') {
            // Conceal private content immediately, even while offline.
            strip();
            await load();
            strip();
        } else if (op === 'sync' || op === 'list') {
            await load();
            if (op === 'sync' && !mode) strip();
            else list();
        } else if (op === 'personal' && catalog.verify_review) {
            panel(
                'verify',
                '在本人设备回看',
                '<label>教师密码<input type="password" class="lq-input" data-lq-component="input" data-review-password maxlength="128" autocomplete="current-password" required></label>',
                button('verify', '核验并查看', 'prominent', '', key),
                '仅本条笔记有效，离开页面后重新核验',
            );
            field('[data-review-password]').focus();
        } else if (op === 'personal' || op === 'verify') {
            if (op === 'verify') {
                const input = field('[data-review-password]');
                if (!input.reportValidity()) return;
                const password = input.value;
                input.value = '';
                reviewProof = (await call(question(key) + '/verify', { password })).proof;
            }
            personalKey = key;
            await open(key);
        } else if (op === 'open') await open(key);
        else if (op === 'new') {
            current = null;
            edit();
        } else if (op === 'reuse') {
            const selected = host.selected();
            if (selected?.kind !== 'quiz') throw Error('请选择随堂测');
            const linked = catalog.items.some(
                (x) => x.activity_id === selected.id && x.run_id === catalog.frame.run_id,
            );
            current = { origin: 'activity', parent_activity: linked ? selected.id : null };
            edit({
                ...blank(),
                title: selected.title,
                prompt: selected.prompt,
                options: selected.options.map((o) => o.label),
            });
        } else if (op === 'again') {
            const q = current.quiz;
            current = { parent_activity: current.activity_id, origin: 'activity' };
            edit({ ...q, correct: -1 });
        } else if (op === 'edit') edit(current.quiz);
        else if (op === 'manual') {
            edit();
        } else if (['generate', 'review', 'oral'].includes(op)) {
            current = null;
            textEditor(op === 'generate' ? 'generate' : 'review', key);
        } else if (op === 'make' || op === 'keep' || op === 'covered' || op === 'discard' || op === 'cancel') {
            const text = field('textarea')?.value.trim();
            if (['make', 'keep'].includes(op) && (!text || lengths(text) > (op === 'make' ? 1500 : 500))) {
                check(
                    field('textarea'),
                    op === 'make' ? '请填写 1 至 1500 字的节选' : '请填写 1 至 500 字的匿名要点',
                );
                return;
            }
            if (op === 'make') {
                const result = await call(listURL, { ...frame(), excerpt: text });
                await open(result.draft_id);
                return;
            }
            if (current?.draft_id) {
                await call(
                    question(current.draft_id),
                    {
                        action: op === 'keep' ? 'save' : op,
                        note: op === 'keep' ? text : '',
                        revision: current.revision,
                    },
                    'PATCH',
                );
            } else {
                await call(listURL + '/review', {
                    ...frame(),
                    oral_id: current?.oral_id || null,
                    decision: op,
                    note: op === 'keep' ? text : '',
                });
            }
            await load();
            list();
            status(op === 'keep' ? '已保存到本人复习笔记' : op === 'cancel' ? '已停止出题' : '已处理');
        } else if (op === 'save' || op === 'preview') {
            const req = saveBody();
            if (!req) return;
            current = await call(...req);
            dirty = false;
            if (op === 'save') {
                await load();
                list();
                status('已保存 · 学生不可见');
                return;
            }
            preview(await call(question(current.draft_id) + '/preview', { revision: current.revision }));
        } else if (op === 'publish') {
            recover = current.draft_id;
            const result = await call(question(recover) + '/publish', {
                command_id: command,
                confirmation: current.confirmation,
                revision: current.revision,
                confirmed: true,
            });
            await published(result);
        } else if (op === 'receipt') {
            const result = await call(question(recover) + '/receipt');
            if (result.activity_id) await published(result);
            else {
                recover = null;
                await open(result.draft_id);
                status('尚未发布，请重新核对');
            }
        } else if (op === 'conflict') {
            const other = await call(question(current.draft_id));
            const q = other.quiz;
            field('[data-quiz-recover]').innerHTML = `<div><strong>最新版本 · ${other.revision}</strong>
            <p>${safe(q ? [q.title, q.prompt, ...q.options.map((v, i) => String.fromCharCode(65 + i) + ' ' + v + (i === q.correct ? '（正确）' : '')), q.show_results].join('\n') : other.note || label[other.state])}</p>
            ${button('open', '载入最新', 'glass', '', other.draft_id)}
            ${mode === 'edit' ? button('copy', '将我的内容另存为新题') : ''}</div>`;
        } else if (op === 'copy') {
            current = null;
            command = id();
            await action('save');
        }
    }
    function conceal() {
        if (!mode || suspended) return;
        reviewProof = '';
        const credential = field('[data-review-password]');
        if (credential) credential.value = '';
        if (personalKey && catalog?.verify_review) {
            current = null;
            list();
        }
        composing = false;
        epoch++;
        busy = false;
        pending?.abort();
        clearTimeout(timer);
        suspended = true;
        box.removeAttribute('aria-busy');
        if (field('[data-quiz-body]')) field('[data-quiz-body]').inert = false;
        const section = field('section');
        if (section) section.hidden = true;
        box.insertAdjacentHTML('afterbegin', button('resume', '继续核对私人内容'));
    }
    box.addEventListener('compositionstart', () => {
        composing = true;
    });
    box.addEventListener('compositionend', () => {
        composing = false;
    });
    box.addEventListener('submit', (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
    });
    box.addEventListener('keydown', (ev) => {
        if (!busy && !composing && ev.key === 'Enter' && ev.target.matches('[data-review-password]')) {
            ev.preventDefault();
            field('[data-quiz-op="verify"]')?.click();
        }
    });
    box.addEventListener('input', (ev) => {
        if (ev.target.matches('[data-review-password]')) return;
        ev.target.removeAttribute('aria-invalid');
        dirty = true;
        command = id();
        box.querySelectorAll('[data-confirm]').forEach((b) => {
            b.removeAttribute('data-confirm');
            b.textContent = b.dataset.quizOp === 'discard' ? '丢弃' : '返回';
        });
        if (!composing) status('尚未保存');
        if (ev.target.name === 'option_label')
            box.querySelectorAll('[name=correct_option]').forEach((r) => {
                r.checked = false;
            });
    });
    box.addEventListener('click', (ev) => {
        const el = ev.target.closest('button');
        if (!el) return;
        ev.stopPropagation();
        if (busy || composing) return;
        const op = el.dataset.quizOp,
            key = el.dataset.key;
        if (el.matches('[data-interaction-add-option],[data-interaction-remove-option]')) {
            const options = field('.interaction-option-list'),
                n = options.children.length;
            if (el.matches('[data-interaction-add-option]')) {
                if (n >= 8) {
                    status('最多 8 个选项');
                    return;
                }
                options.insertAdjacentHTML('beforeend', host.renderOptionEditorRow('', n, 'quiz'));
                const input = options.lastElementChild.querySelector('[name=option_label]');
                input.removeAttribute('maxlength');
                input.setAttribute('aria-label', '选项 ' + (n + 1));
                input.focus();
            } else {
                if (n <= 2) {
                    status('至少保留两个选项');
                    return;
                }
                el.closest('.interaction-option-editor-row').remove();
            }
            options.querySelectorAll('[name=correct_option]').forEach((r, i) => {
                r.checked = false;
                r.value = i;
                const text = r.closest('.interaction-option-editor-row').querySelector('[name=option_label]');
                text.placeholder = '选项 ' + (i + 1);
                text.setAttribute('aria-label', text.placeholder);
            });
            command = id();
            dirty = true;
            status('请重新核对正确项');
            return;
        }
        if (!op) return;
        if (op === 'resume') {
            act(async () => {
                await load();
                const restored = current?.draft_id && catalog.items.find((q) => q.draft_id === current.draft_id);
                if (
                    current?.draft_id &&
                    !recover &&
                    (!restored || (restored.kind === 'review' && restored.run_id !== catalog.frame?.run_id))
                ) {
                    suspended = false;
                    list();
                    return;
                }
                suspended = false;
                el.remove();
                const visible = field('section');
                if (visible) visible.hidden = false;
                if (watchResult) changed();
                if (mode === 'waiting' && current?.draft_id) {
                    await open(current.draft_id);
                    return;
                }
                if (mode === 'preview' && !recover) {
                    current.confirmation = null;
                    const publish = field('[data-quiz-op="publish"]');
                    publish.dataset.quizOp = 'edit';
                    publish.textContent = '重新核对';
                    status('页面曾离开，请重新预览');
                }
                if (recover) {
                    status('发布结果待核对');
                    receiptPrompt();
                }
            });
            return;
        }
        if (op === 'discard' || (dirty && ['close', 'list', 'open', 'covered'].includes(op))) {
            if (!el.hasAttribute('data-confirm')) {
                el.dataset.confirm = 'true';
                el.textContent = op === 'discard' ? '确认丢弃' : '放弃本页修改';
                el.removeAttribute('aria-label');
                el.removeAttribute('data-tip');
                el.removeAttribute('title');
                status('再点一次确认，当前修改将丢失');
                return;
            }
        }
        if (op === 'publish' && (!host.canReplace() || recover)) {
            status(recover ? '请先核对上次发布结果' : '请先处理「新建互动」中的内容');
            return;
        }
        act(
            () => action(op, key),
            op === 'publish' ? '正在发布…' : op === 'make' ? '正在提交出题任务…' : '正在核对…',
        );
    });
    document.addEventListener('visibilitychange', () => {
        if (document.hidden) conceal();
        else sync();
    });
    document.addEventListener('classroom:session-selected', (ev) => {
        if (mode && catalog?.frame && Number(ev.detail?.id) !== catalog.frame.lesson) conceal();
    });
    window.addEventListener('pagehide', clear);
    window.addEventListener('pageshow', (e) => {
        if (e.persisted) sync();
    });
    window.addEventListener('beforeunload', (e) => {
        if (dirty) {
            e.preventDefault();
            e.returnValue = '';
        }
    });
    if ('IntersectionObserver' in window)
        new IntersectionObserver((entries) => {
            if (entries.some((e) => e.isIntersecting) && !catalog) sync();
        }).observe(root);
    else sync();
    return {
        clear,
        sync,
        changed,
        returned(start) {
            if (mode || busy || !host.canReplace()) {
                (field('[data-quiz-op="resume"]') || field('strong'))?.focus();
                return;
            }
            act(async () => {
                await load();
                if (catalog.oral.length || catalog.items.some((x) => x.state !== 'published')) list();
                else start();
            });
        },
    };
}
