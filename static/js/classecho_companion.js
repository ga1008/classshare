// Imported only after a deliberate click. No storage, background reconnect or attendance events.
const extension = globalThis.document?.getElementById?.('ce-locate')?.dataset.ceExtension || 'ccioefcgkmdfnmjnnldgfkbichmmpacd';
const reasons = {
    studio: '录制台已打开，请在课声中确认录音。',
    paused: '请检查录音电平，并勾选「允许本课网页标记」。',
    locked: '归档和回听仅限教师个人设备。',
    missing: '本机未找到这条标记，请在课声核对。',
    marked: '本机已标记',
    archive: '仅显示本课已封存的文字。',
    review: '请在课声中选择对应的加密实录。',
    extension: '请安装或启用课声扩展，再刷新课堂。',
    host: '扩展已连接，请检查本机课声组件或浏览器策略。',
    unavailable: '请打开课声的「课堂连接」，再试一次。',
    update: '组件版本不兼容，请更新课声和扩展。',
    retry: '连接超时或课次已变化，请刷新后重试。',
    busy: '另一页正在连接，请稍后重试。',
    conflict: '课声正在使用其他课堂或工具，请先确认当前任务。',
    expired: '核对已过期，请重试。',
    denied: '请确认两端已登录同一账号、身份，并有本课权限。',
    signin: '课声尚未登录，请先选择「授权登录」。',
    signed: '课声已有账号，请直接定位，或先在课声退出。',
    tools: '请先在课声保存实录并关闭教室互联，再继续操作。',
    throttled: '平台繁忙，请稍后重试。',
    changed: '课次或场次已变化，请在课声中核对后重试。',
    started: '本课已开课，请选择「加入课堂」。',
    inactive: '本课暂无场次，请等候教师开课。',
    unknown: '结果待核实，请查回执，避免重复操作。',
    syncing: '平台已受理，课声正在核对状态。',
    password: '请核对平台密码、账号和本课权限。',
    web: '网页登录已失效，请重新登录。',
    cancelled: '已取消。',
    waiting: '课声已核对，等待教师开课。',
    current: '课声正在本场课堂中。',
    located: '已在课声选中本课，尚未入场。'
};
const labels = {login:'课声已登录',create:'已开课',join:'已加入课堂',pause:'课堂已暂停',
    resume:'课堂已继续',leave:'已离场',end:'已下课',logout:'本机已退出'};
let retryAt = 0;
async function postAction(op, data, signal, lesson=false) {
    if (signal.aborted) throw new Error('cancelled');
    if (performance.now() < retryAt) throw new Error('throttled');
    const aborter = new AbortController();
    const stop = () => aborter.abort();
    const timer = setTimeout(stop,12000);
    signal.addEventListener('abort', stop, {once:true});
    try {
        const response = await fetch('/api/classecho/v1/companion/' + (lesson ? 'lesson' : 'actions/') + op, {
            method:'POST', credentials:'same-origin', cache:'no-store', redirect:'error', signal:aborter.signal,
            headers:{'Content-Type':'application/json','X-ClassEcho-Intent':lesson ? 'lesson-v1' : 'classroom-v1'},
            body:JSON.stringify(data)
        });
        if (response.status === 429 || response.status === 503) {
            const value = response.headers.get('Retry-After');
            const seconds = Number(value) || (Date.parse(value)-Date.now())/1000 || 60;
            retryAt = performance.now() + Math.max(1,seconds)*1000;
            throw new Error('throttled');
        }
        if (response.status === 409 && op === 'reserve') {
            const detail = (await response.json().catch(()=>null))?.detail;
            if (detail === '本课已经开课，请选择加入') throw new Error('started');
            if (detail === '还没有可用场次') throw new Error('inactive');
        }
        if (!response.ok) throw new Error(({401:'web',403:data.action==='login'?'password':'denied',
            404:'update',409:'changed',410:'expired',422:'update'})[response.status] || 'retry');
        return await response.json();
    } finally { clearTimeout(timer); signal.removeEventListener('abort', stop); }
}

function messageFor(reason) {
    const seconds = Math.ceil((retryAt - performance.now()) / 1000);
    return reason === 'throttled' && seconds > 0 ? '请在 ' + seconds + ' 秒后重试。' : reasons[reason];
}

export async function lookupAction(ref, cancel, signal, show, remember) {
    try {
        const data = await postAction(cancel ? 'cancel' : 'status',{intent:ref.intent},signal);
        if (data.action !== ref.action || !['done','cancelled','expired','pending'].includes(data.state)) throw new Error('unknown');
        if (data.state === 'pending') { show(reasons.unknown); return; }
        remember(null);
        if (data.state !== 'done') { show(reasons[data.state]); return; }
        const state = data.terminal && ['join','create','pause','resume'].includes(data.action)
            ? '场次已结束' : ({live:'进行中', paused:'已暂停'})[data.current?.status];
        const device = ref.syncing ? ' · 请在课声刷新核对' : '';
        show(labels[data.action] + (state ? ' · 当前' + state : '') + device + ' · ' + new Date().toLocaleTimeString());
    } catch (err) {
        if (['denied','web','expired'].includes(err.message)) remember(null);
        show(messageFor(err.message) || reasons.unknown);
    }
}

async function perform(scope, signal, show, action, secret, remember, request) {
    const input = {...scope,action};
    if (action === 'login') {
        input.password = secret.value;
        secret.value = '';
    }
    show('正在核对课次和身份…');
    const reserve = postAction('reserve',input,signal);
    delete input.password;
    const {intent} = await reserve;
    if (!/^[a-f0-9]{32}$/.test(intent)) throw new Error('update');
    const ref = {intent,action};
    let sent = false;
    try {
        const stage = await request('stage',{...scope,...ref},14000);
        if (stage.state !== 'prepared') throw new Error(stage.state);
        const result = await postAction('approve',{...scope,...ref,ticket:stage.ticket,channel:stage.channel},signal);
        if (signal.aborted) return;
        if (!/^[A-F0-9]{6}$/.test(result.pin) || !/^[a-f0-9]{64}$/.test(result.grant)) throw new Error('update');
        show('核对码 ' + result.pin + ' · ' + (result.role === 'teacher'?'教师':'学生') + ' · ' +
            result.label + (result.public_device?'（公共）':'（个人）') + ' · 60 秒内在课声确认');
        sent = true;
        remember(ref);
        const ack = await request('commit',{...scope,...ref,grant:result.grant},67000);
        if (['host','retry','unavailable','update'].includes(ack.state)) throw new Error('unknown');
        if (!['confirmed','unknown','syncing'].includes(ack.state)) {
            remember(null);
            sent = false;
            throw new Error(ack.state);
        }
        ref.syncing = ack.state !== 'confirmed';
        if (!signal.aborted) await lookupAction(ref,false,signal,show,remember);
    } catch (err) {
        if (!sent) throw err;
        ref.syncing = true;
        if (!signal.aborted) await lookupAction(ref,false,signal,show,remember);
    } finally {
        if (!sent || signal.aborted) {
            // A committed action wins the lock. Never resubmit a write on a lost reply.
            await postAction('cancel',{intent},new AbortController().signal).catch(()=>{});
        }
    }
}

const clock = ms => new Date(ms).toISOString().slice(11,19);
export const readArchive = (params,signal) => postAction('/archive',params,signal,true);
export const lessonError = err => Object.hasOwn(reasons,err.message) ? messageFor(err.message) : reasons.retry;
async function recording(scope, signal, show, action, request, context) {
    const lookup = action === 'check';
    if (lookup) action = 'bookmark';
    const fields = {...scope,action,...(action === 'review' ? context.segment : {})};
    const intent = lookup ? context.previous : (await postAction('',fields,signal,true)).intent;
    if (!/^[a-f0-9]{32}$/.test(intent) || signal.aborted) throw new Error('expired');
    if (action === 'bookmark') context.track(intent);
    if (action === 'archive') show('核对码 ' + intent.slice(0,6).toUpperCase() + ' · 请在个人设备上确认。');
    const result = await request(lookup ? 'lessonCheck' : 'lesson',{...scope,action,intent},lookup ? 15000 : 67000);
    if (signal.aborted) return;
    if (action === 'bookmark') {
        if (result.state !== 'marked' || !Number.isSafeInteger(result.ms)) {
            if (['denied','paused','missing','expired','signin','conflict','busy'].includes(result.state)) context.track(null);
            throw new Error(result.state);
        }
        context.track(null);
        show(clock(result.ms)+' · 本机已标记');
    } else {
        if (result.state !== action) throw new Error(result.state);
        if (action === 'archive') await context.open(intent);
        else show(reasons[action]);
    }
}

export async function locateLesson(scope, signal, show, action='locate', secret=null, remember=()=>{}, context=null) {
    if (signal.aborted) return;
    if (!(window.classEchoBridge || window.chrome?.runtime)?.connect || location.origin !== 'https://guardianangel.net.cn' ||
        location.pathname !== '/classroom/' + scope.offering || window.top !== window) return show(reasons.extension, true);
    let port, checked = false;
    const abort = () => port?.disconnect();
    signal.addEventListener('abort', abort, {once:true});
    const request = (op, fields, timeout) => new Promise((resolve, reject) => {
        if (signal.aborted) return reject(new Error('cancelled'));
        const id = crypto.randomUUID().replaceAll('-', '');
        const done = (reason, result) => {
            clearTimeout(timer);
            port.onMessage.removeListener(message);
            port.onDisconnect.removeListener(disconnected);
            signal.removeEventListener('abort', disconnected);
            if (reason) reject(new Error(reason)); else resolve(result);
        };
        const disconnected = () => { void window.chrome?.runtime?.lastError; done(checked ? 'retry' : 'extension'); };
        const message = m => {
            if (m?.id !== id || m.v !== 1 || !Object.hasOwn(reasons,m.state) && !['ready','prepared','confirmed'].includes(m.state)) return done('update');
            done(null,m);
        };
        const timer = setTimeout(() => done('retry'), timeout);
        signal.addEventListener('abort',disconnected,{once:true});
        port.onMessage.addListener(message);
        port.onDisconnect.addListener(disconnected);
        try { port.postMessage({v:1,id,op,...fields}); } catch { disconnected(); }
    });
    try {
        port = (window.classEchoBridge || chrome.runtime).connect(extension, {name:'ce.web.v1'});
        const hello = await request('hello',{},4500);
        // A structured reply proves the extension is present even if the host is missing.
        checked = true;
        if (hello.state !== 'ready') throw new Error(hello.state);
        if (context) {
            await recording(scope,signal,show,action,request,context);
            return;
        }
        if (action !== 'locate') {
            await perform(scope,signal,show,action,secret,remember,request);
            return;
        }
        show('扩展与课声 v1 已连接，正在核对账号…');
        const prep = await request('prepare',scope,12500);
        if (prep.state !== 'prepared') throw new Error(prep.state);
        const controller = new AbortController();
        const stop = () => controller.abort();
        const timer = setTimeout(stop,10000);
        signal.addEventListener('abort',stop,{once:true});
        let data;
        try {
            const response = await fetch('/api/classecho/v1/companion/approve',{
                method:'POST', credentials:'same-origin', cache:'no-store', redirect:'error',
                signal:controller.signal, headers:{'Content-Type':'application/json','X-ClassEcho-Intent':'locate-v1'},
                body:JSON.stringify({...scope,ticket:prep.ticket,channel:prep.channel})
            });
            if (!response.ok) throw new Error(({401:'web',403:'denied',404:'update',410:'expired',429:'busy'})[response.status] || 'retry');
            data = await response.json();
        } finally { clearTimeout(timer); signal.removeEventListener('abort',stop); }
        if (signal.aborted) return;
        if (!/^[A-F0-9]{6}$/.test(data.pin) || !/^[a-f0-9]{64}$/.test(data.grant)) throw new Error('update');
        const role = data.role === 'teacher' ? '教师' : '学生';
        show('核对码 ' + data.pin + ' · ' + role + ' · ' + data.label + (data.public_device ? '（公共）' : '（个人）') + ' · 请在课声中确认，60 秒内有效。');
        const result = await request('locate',{...scope,grant:data.grant},67000);
        if (!signal.aborted) show(reasons[result.state].replace(/。$/, '') + ' · ' + new Date().toLocaleTimeString());
    } catch (e) {
        if (signal.aborted) return;
        if (context?.uncertain?.() && !['throttled','expired'].includes(e.message)) {
            show('标记结果待核对，请先查回执。');
        } else if (checked || ['retry','update'].includes(e.message)) {
            show(lessonError(e));
        } else {
            show(reasons.extension, true);
        }
    } finally {
        signal.removeEventListener('abort',abort);
        abort();
    }
}
