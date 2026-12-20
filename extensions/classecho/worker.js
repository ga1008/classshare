import { classroom, valid, allowedReply } from './validation.js';

const nonce = () => crypto.randomUUID().replaceAll('-', '');
const clients = new Set();
let host, idle, pending;
function release() {
    clearTimeout(idle);
    if (!pending && !clients.size && host) idle = setTimeout(close, 2500);
}
function finish(state, ticket, ms) {
    const job = pending;
    if (!job) return;
    pending = null;
    clearTimeout(job.timer);
    for (const [client, id] of job.watchers) {
        if (!clients.has(client)) continue;
        client.active = false;
        if (ticket) client.scope = [job.offering, job.lesson, job.action, job.intent];
        client.send({v:1, id, state, ...(ms === undefined ? {} : {ms}), ...(ticket ? {ticket, channel: client.channel} : {})});
    }
    release();
}
function close(state = 'unavailable') {
    const old = host;
    host = null;
    old?.disconnect();
    finish(state);
}
function connect() {
    if (host) return;
    const native = chrome.runtime.connectNative('cn.lanshare.classecho.v1');
    host = native;
    native.onDisconnect.addListener(() => {
        void chrome.runtime.lastError;
        if (native === host) { host = null; finish('host'); }
    });
    native.onMessage.addListener(m => {
        if (native !== host) return;
        if (!pending || m?.id !== pending.id || !allowedReply(m, pending.op)) return close('update');
        finish(m.state, m.ticket, m.ms);
    });
}
chrome.runtime.onConnectExternal.addListener(port => {
    const offering = classroom(port.sender);
    if (!offering || port.name !== 'ce.web.v1' || clients.size >= 32) return port.disconnect();
    clearTimeout(idle);
    const client = { channel: nonce(), send(m) { try { port.postMessage(m); } catch { /* navigated */ } } };
    clients.add(client);
    const lifetime = setTimeout(() => { detach(); port.disconnect(); }, 75000);
    function detach() {
        clearTimeout(lifetime);
        clients.delete(client);
        pending?.watchers.delete(client);
        if (pending?.watchers.size === 0) close('cancelled');
        release();
    }
    port.onDisconnect.addListener(detach);
    port.onMessage.addListener(m => {
        if (!clients.has(client) || !valid(m, offering) || client.last === m.id ||
            (['locate','commit'].includes(m.op) && (client.scope?.[0] !== offering || client.scope[1] !== m.lesson ||
                client.scope[2] !== m.action || client.scope[3] !== m.intent))) {
            detach(); port.disconnect(); return;
        }
        client.last = m.id;
        if (client.active || (pending && (pending.op !== 'hello' || m.op !== 'hello'))) {
            client.send({v:1, id:m.id, state:'busy'}); return;
        }
        client.active = true;
        if (pending) { pending.watchers.set(client, m.id); return; }
        client.scope = null;
        const id = nonce();
        pending = { id, op:m.op, offering, lesson:m.lesson, action:m.action, intent:m.intent, watchers:new Map([[client,m.id]]),
            timer:setTimeout(() => close('retry'), m.op === 'hello' ? 3500 : ['locate','commit','lesson'].includes(m.op) ? 65000 : 13500) };
        const dispatch = () => {
            if (pending?.id !== id) return;
            try {
                connect();
                host.postMessage({...m, id, channel:client.channel});
            } catch { close('host'); }
        };
        // One frame for simultaneous tabs. Never cache a completed probe.
        if (m.op === 'hello') setTimeout(dispatch, 16);
        else dispatch();
    });
});
