// The phone is an ephemeral controller. Only the verified station owns classroom actions.
import { createTalk } from './classecho_talk.js';

document.querySelectorAll('[data-start-hidden]').forEach((el) => {
    el.hidden = true;
    el.removeAttribute('data-start-hidden');
});
const $ = (id) => document.getElementById(id);
const base = '/api/classecho/v1/';
const code = location.hash.slice(1);
history.replaceState(null, '', location.pathname);
let pair,
    ws,
    busy,
    view,
    timer,
    watch,
    pending,
    urgent,
    seq = 0,
    generation = 0,
    personal = false;
const say = (text) => {
    if ($('feedback').textContent !== text) $('feedback').textContent = text;
};
const label = (id, text) => {
    if ($(id).getAttribute('aria-label') === text) return;
    $(id).querySelector('.lq-btn__label').textContent = text;
    $(id).setAttribute('aria-label', text);
};
const visible = (id, show) => ($(id).hidden = !show);
const key = () =>
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (x) => x.toString(16).padStart(2, '0')).join('');
const talk = createTalk(
    $('hold'),
    say,
    (nonce) => send(view?.private ? 'dictate' : 'listen', nonce),
    () => paint(),
);
const progress = {
    sent: '等待讲台接收…',
    received: '讲台已收到',
    recognizing: '讲台正在识别…',
    review: '待你核对',
    ready: '正在连接讲台话筒…',
    shown: '学生端已展示',
    unknown: '结果待核对，请查看讲台',
    failed: '未完成，请检查讲台是否就绪',
};
const done = {
    ask: '讲台已回复',
    suggest: '请核对候选题',
    dictate: '已识别，请核对后发送',
    timer: '讲台已开始计时 10 秒',
    stop: '播报已停止',
    candidate: '请在讲台核对候选题',
    text: '文字已填入讲台',
    hint: '讲台已共享提示',
    draw: '已抽取，请在讲台查看回执',
    listen: '已识别，请在讲台核对文字',
};
const failed = {
    prepare: '请先开启本轮抽答并确认私屏，或核对已有预览',
    dictate: '未识别，可重试或输入文字',
    suggest: '未找到明确的课堂提问，可直接输入',
    hint: '请先在讲台允许查看本条提示',
    preview: '请先在讲台打开抽答预览',
    draw: '预览已变化，请重新核对',
    mic: '直连不可用，可发送文字',
    text: '请先处理讲台输入框中的内容',
    listen: '未识别，请重试或发送文字',
};
function conceal() {
    personal = false;
    composing = false;
    talk.cancel();
    view = null;
    urgent = null;
    $('credential').value = '';
    pending = null;
    $('draft').value =
        $('code').value =
        $('result').textContent =
        $('room').textContent =
        $('digits').textContent =
            '';
    for (const id of ['draw', 'personal', 'result', 'digits', 'room', 'controls', 'talk']) visible(id, false);
    label('private', '仅本人查看');
}
function close(message, forget = false) {
    generation++;
    clearTimeout(timer);
    clearTimeout(watch);
    if (ws) {
        ws.onmessage = ws.onclose = ws.onopen = null;
        ws.close();
        ws = null;
    }
    busy = false;
    conceal();
    if (forget) pair = null;
    visible('pairing', !pair);
    visible('resume', pair);
    visible('leave', pair);
    $('connect').disabled = false;
    say(message);
}
function paint() {
    const active = !!(view?.online && view.state === 'active');
    visible('controls', active);
    if (!active) return;
    const modern = view.private === true;
    visible('protected', view.private === false);
    visible('private', view.private !== false);
    visible('personal', personal);
    $('compose-label').textContent = modern ? '问本课助教' : '发到讲台输入框';
    const sendLabel = modern ? '发送问题' : '发送到讲台';
    $('submit').title = sendLabel;
    $('submit').setAttribute('aria-label', sendLabel);
    const entered = !!$('draft').value.trim();
    visible('secondary', modern && personal && entered);
    visible(
        'adopt',
        modern &&
            personal &&
            !!view.text &&
            ['suggest', 'dictate'].includes(view.action) &&
            view.text.length <= 180 &&
            view.text !== $('draft').value,
    );
    visible(
        'prepare',
        view.draw && !['review', 'ready'].includes(view.progress) && $('draft').value.trim().length <= 120,
    );
    visible('room', personal);
    $('room').textContent = personal ? pair.title : '';
    label('private', personal ? '收起私人内容' : '仅本人查看');
    $('private').setAttribute('aria-expanded', String(personal));
    const canDraw = personal && view.progress === 'review' && view.nonce;
    visible('draw', canDraw);
    visible('preview', view.draw && !canDraw);
    const desc = canDraw
        ? (view.mode === 'oral' ? '口头抽答' : '在线抽答') +
          ' · 从 ' +
          view.count +
          ' 人中抽取 1 人\n' +
          (view.question || '不附题目')
        : personal && ['hint', 'ask', 'suggest', 'dictate'].includes(view.action)
          ? view.text
          : personal && view.receipt
            ? '抽答回执 · ' + view.receipt.slice(-8)
            : '';
    if ($('result').textContent !== (desc || '')) $('result').textContent = desc || '';
    visible('result', desc);
    const enabled = personal && view.near && talk.supported;
    visible('talk', enabled && talk.active);
    visible('mic', enabled && !talk.active);
    for (const id of [
        'timer',
        'stop',
        'candidate',
        'submit',
        'hint',
        'preview',
        'draw',
        'mic',
        'forward',
        'prepare',
        'adopt',
    ]) {
        $(id).disabled =
            id === 'stop' && view.private !== undefined ? !!urgent : !!pending || (talk.active && id !== 'stop');
    }
}
function transmit(m) {
    if (ws?.readyState !== 1) return;
    clearTimeout(timer);
    busy = true;
    ws.send(JSON.stringify(m));
    watch = setTimeout(() => close('连接超时，请核验后查看结果'), 4200);
}
function pump() {
    if (!busy) transmit(urgent?.message || pending?.message || { op: 'sync' });
}
function send(op, value = '') {
    if (!view?.online || ws?.readyState !== 1 || document.hidden) return;
    if (op === 'stop' && view.private !== undefined) {
        if (urgent) return;
        const id = key();
        urgent = { id, message: { op: 'interrupt', id } };
        say('正在停播…');
        paint();
        pump();
        return;
    }
    if (pending || (view.private === false && !['timer', 'stop'].includes(op))) return;
    if (!['listen', 'dictate'].includes(op)) talk.cancel();
    const id = key();
    pending = { id, op, original: $('draft').value, message: { op, id, seq: seq + 1, value }, value };
    if (op === 'draw') visible('draw', false);
    say('正在送达讲台…');
    paint();
    pump();
}
function receive(m) {
    busy = false;
    clearTimeout(watch);
    if (m.state !== 'same') {
        const stopped = urgent && m.stopped === urgent.id;
        if (stopped) urgent = null;
        else if (urgent && m.interrupt === urgent.id) urgent.message = null;
        const modeChanged = view?.private !== m.private;
        if (m.private === false) {
            personal = false;
            composing = false;
            $('draft').value = '';
            if (pending && !['timer', 'stop'].includes(pending.op)) pending = null;
        }
        if (view?.near && !m.near) talk.cancel();
        if (!personal) {
            delete m.text;
            delete m.nonce;
            delete m.question;
        }
        if (personal && !pending && view?.id === m.id && !m.nonce && view?.nonce && m.progress === 'review')
            say('预览已过期，请重新核对');
        if (personal && !pending && view?.id === m.id && !m.text && view?.text && m.action === 'hint')
            say('提示已收起');
        const changed = view?.id !== m.id || view?.progress !== m.progress || view?.online !== m.online;
        view = m;
        seq = m.seq;
        if (m.state === 'claimed') {
            $('digits').textContent = pair.check;
            visible('digits', true);
            $('room').textContent = pair.title;
            visible('room', true);
            say('请在讲台确认相同的核对码');
        } else if (!m.online) {
            close('讲台暂时离线，请重新核验');
            return;
        } else {
            visible('digits', false);
            $('digits').textContent = '';
            if (pending && m.id === pending.id) {
                pending.message = null;
                if (!['sent', 'received', 'recognizing'].includes(m.progress)) {
                    if (m.action === 'text' && m.progress === 'done' && pending.value === $('draft').value.trim())
                        $('draft').value = '';
                    if (
                        personal &&
                        ['dictate', 'suggest'].includes(m.action) &&
                        m.progress === 'done' &&
                        m.text &&
                        m.text.length <= 180 &&
                        !pending.original &&
                        !$('draft').value
                    )
                        $('draft').value = m.text;
                    pending = null;
                    if (m.progress === 'ready' && personal && m.nonce && m.near) talk.open(m.near, m.nonce);
                }
            }
            if (stopped) say(done.stop);
            else if (modeChanged && m.private === false) say('讲台已连接');
            else if (changed && !talk.active) {
                let note =
                    m.progress === 'done' ? done[m.action] : m.progress === 'failed' ? failed[m.action] : null;
                if (!personal && ['review', 'ready'].includes(m.progress)) note = '讲台已连接';
                say(note || progress[m.progress] || '讲台已连接');
            }
            paint();
        }
    }
    timer = setTimeout(pump, urgent?.message || pending?.message ? 0 : urgent ? 200 : pending ? 350 : 950);
}
function open() {
    if (ws || !pair || document.hidden) return;
    visible('resume', false);
    visible('leave', true);
    say('正在核验本场主持…');
    const link = (ws = new WebSocket(
        (location.protocol === 'https:' ? 'wss://' : 'ws://') +
            location.host +
            base +
            'runs/' +
            pair.run +
            '/remote',
    ));
    watch = setTimeout(() => close('连接超时，请重试'), 4600);
    link.onopen = () => {
        clearTimeout(watch);
        transmit({ op: 'sync', pair: pair.pair, proof: pair.proof });
    };
    link.onmessage = (e) => {
        try {
            receive(JSON.parse(e.data));
        } catch {
            close('连接异常，请重新核验');
        }
    };
    link.onclose = (e) =>
        close(e.code === 1008 ? '配对已失效，请重新扫码' : '连接中断，请核对讲台结果', e.code === 1008);
}
async function connect() {
    if ($('connect').disabled || document.hidden) return;
    const id = ++generation;
    $('connect').disabled = true;
    const password = $('credential').value;
    $('credential').value = '';
    say('正在申请连接…');
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 6000);
    try {
        const r = await fetch(base + 'remote/claim', {
            method: 'POST',
            cache: 'no-store',
            credentials: 'same-origin',
            signal: controller.signal,
            headers: {
                'Content-Type': 'application/json',
                'X-ClassEcho-Intent': 'remote-v1',
                ...(location.protocol === 'https:' ? { 'X-ClassEcho-Remote': '2' } : {}),
            },
            body: JSON.stringify({ code: $('code').value, ...(password ? { password } : {}) }),
        });
        if (id !== generation) return;
        if (!r.ok) {
            if ([401, 403].includes(r.status)) {
                for (const el of ['login', 'phone-auth', 'credential']) visible(el, true);
                $('credential').required = true;
                $('credential').focus();
            }
            say(
                r.status === 403
                    ? password
                        ? '请核对教师密码与手机登录身份'
                        : '请输入本场教师密码'
                    : r.status === 429
                      ? '操作频繁，请稍后再试'
                      : '连接码已失效，请重新扫码',
            );
            return;
        }
        const claimed = await r.json();
        if (id !== generation) return;
        pair = claimed;
        for (const el of ['login', 'phone-auth', 'credential']) visible(el, false);
        $('credential').required = false;
        $('code').value = '';
        visible('pairing', false);
        open();
    } catch {
        if (id === generation) say('网络未连接，请重试');
    } finally {
        clearTimeout(timeout);
        if (id === generation) $('connect').disabled = false;
    }
}
$('pairing').onsubmit = (e) => {
    e.preventDefault();
    connect();
};
let composing = false;
$('draft').oncompositionstart = () => {
    composing = true;
};
$('draft').oncompositionend = () => {
    composing = false;
};
$('message').onsubmit = (e) => {
    e.preventDefault();
    if (composing || !personal) return;
    const v = $('draft').value.trim();
    if (v) send(view?.private ? 'ask' : 'text', v);
};
$('adopt').onclick = () => {
    if (!personal || !view?.text || pending) return;
    $('draft').value = view.text;
    $('draft').focus();
    paint();
};
$('draft').oninput = () => paint();
$('forward').onclick = () => {
    if (personal && !composing) send('text', $('draft').value.trim());
};
$('prepare').onclick = () => {
    if (personal && !composing) send('prepare', $('draft').value.trim());
};
$('private').onclick = () => {
    if (view?.private === false) return;
    personal = !personal;
    if (!personal) {
        if (pending?.message) pending = null;
        talk.cancel();
        $('draft').value = '';
        if (view) {
            delete view.text;
            delete view.nonce;
            delete view.question;
        }
    }
    paint();
};
$('leave').onclick = () => {
    if (ws?.readyState === 1) ws.send(JSON.stringify({ op: 'bye' }));
    close('手机已断开，请在讲台重新连接', true);
};
$('resume').onclick = open;
for (const id of ['timer', 'stop', 'candidate', 'hint', 'preview', 'mic'])
    $(id).onclick = () => {
        if (id === 'candidate' && view?.private) send('suggest', $('draft').value.trim());
        else send(id);
    };
$('draw').onclick = () => {
    if (personal && view?.nonce) send('draw', view.nonce);
};
const hide = () => {
    $('credential').value = '';
    if (pair || $('connect').disabled) close('已遮挡，请重新核验');
};
addEventListener('blur', hide);
addEventListener('pagehide', hide);
document.addEventListener('visibilitychange', () => {
    if (document.hidden) hide();
});
if (/^\d{10}$/.test(code)) {
    $('code').value = code;
    connect();
}
