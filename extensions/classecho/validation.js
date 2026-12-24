const origin = 'https://guardianangel.net.cn';
const id = v => typeof v === 'string' && /^[a-f0-9]{32}$/.test(v);
const positive = v => Number.isSafeInteger(v) && v > 0;
const exact = (m, keys) => Object.keys(m).length === keys.length && keys.every(k => Object.hasOwn(m, k));

export function classroom(sender) {
    try {
        const u = new URL(sender.url);
        const path = /^\/classroom\/([1-9]\d*)$/.exec(u.pathname);
        if (u.username || u.password || u.origin !== origin || sender.origin !== origin ||
            sender.id != null || sender.frameId !== 0 || !sender.documentId ||
            sender.documentLifecycle !== 'active' || sender.tab?.incognito !== false ||
            !Number.isInteger(sender.tab.id) || sender.tab.id < 0) return null;
        if (!path) {
            const q = u.searchParams;
            return ['/tools', '/manage/library/tools'].includes(u.pathname) &&
                q.getAll('tool').length === 1 && id(q.get('tool')) &&
                q.getAll('mode').every(mode => mode === 'view') ? 'tool' : null;
        }
        const query = u.searchParams.getAll('session_id');
        if (query.length > 1 || (query.length && !/^[1-9]\d*$/.test(query[0]))) return null;
        return positive(+path[1]) ? +path[1] : null;
    } catch { return null; }
}

export function valid(m, offering) {
    if (!m || m.v !== 1 || !id(m.id)) return false;
    if (m.op === 'hello') return exact(m, ['v', 'id', 'op']);
    if (offering === 'tool') return m.op === 'resource' && id(m.intent) && exact(m, ['v','id','op','intent']);
    if (m.offering !== offering || !positive(m.lesson)) return false;
    const base = ['v', 'id', 'op', 'offering', 'lesson'];
    if (m.op === 'lesson' || m.op === 'lessonCheck') {
        return id(m.intent) && (m.action === 'bookmark' || m.op === 'lesson' && ['studio','archive','review'].includes(m.action))
            && exact(m,[...base,'intent','action']);
    }
    if (m.op === 'stage' || m.op === 'commit') {
        if (!id(m.intent) || !['login','create','join','pause','resume','leave','end','logout'].includes(m.action)) return false;
        base.push('intent','action');
        if (m.op === 'stage') return exact(m,base);
        return exact(m,[...base,'grant']) && typeof m.grant === 'string' && /^[a-f0-9]{64}$/.test(m.grant);
    }
    if (m.op === 'prepare') return exact(m, base);
    return m.op === 'locate' && exact(m, [...base, 'grant']) &&
        typeof m.grant === 'string' && /^[a-f0-9]{64}$/.test(m.grant);
}

export function allowedReply(m, op) {
    if (m?.v !== 1 || !id(m.id)) return false;
    if (['prepare','stage'].includes(op) && m.state === 'prepared') return id(m.ticket) && exact(m, ['v','id','state','ticket']);
    if (['lesson','lessonCheck'].includes(op) && m.state === 'marked')
        return exact(m,['v','id','state','ms']) && Number.isSafeInteger(m.ms) && m.ms >= 0 && m.ms <= 86400000;
    return exact(m, ['v','id','state']) && (
        (['lesson','lessonCheck'].includes(op) && ['throttled','studio','archive','review','paused','locked','missing','signin'].includes(m.state)) ||
        (op === 'hello' && m.state === 'ready') ||
        (op === 'resource' && ['accepted','signin','room'].includes(m.state)) ||
        (op === 'commit' && ['confirmed','unknown','syncing'].includes(m.state)) ||
        (['commit','stage'].includes(op) && ['signin','signed','throttled','tools'].includes(m.state)) ||
        (op === 'locate' && ['located','waiting','current'].includes(m.state)) ||
        ['busy','unavailable','update','denied','retry','expired','cancelled','conflict'].includes(m.state));
}

// Separate grammar. v1 never accepts a v2 message, including hello.
export function validSurface(m, offering) {
    if (!m || m.v !== 2 || !positive(offering) || m.offering !== offering || !positive(m.lesson) ||
        !id(m.id) || typeof m.page !== 'string' || !/^[a-f0-9]{64}$/.test(m.page)) return false;
    const fields = ['v','id','op','page','offering','lesson'];
    if (m.op === 'hello') return exact(m, fields);
    return ['openAssistant','focusInteraction','cancel'].includes(m.op) &&
        id(m.ticket) && exact(m, [...fields,'ticket']);
}

export function surfaceReply(m, op) {
    if (m?.v !== 2 || !id(m.id) || !exact(m,['v','id','state'])) return false;
    return ({hello:'ready', openAssistant:'opened', focusInteraction:'located', cancel:'cancelled'})[op] === m.state ||
        ['busy','unavailable','update','denied','retry','expired','cancelled','conflict','signin','throttled'].includes(m.state);
}
