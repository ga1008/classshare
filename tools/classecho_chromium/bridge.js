// Injected only into the platform's top-level page by ClassEcho. No token or storage access.
(() => {
    if (top !== window || location.origin !== 'https://guardianangel.net.cn' || !window.chrome?.webview) return;
    /* validation.js */
    const route = () => classroom({url:location.href, origin:location.origin, documentId:'embedded',
        documentLifecycle:'active', frameId:0, tab:{id:1, incognito:false}});
    if (!route()) return;
    const nonce = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
        b=>b.toString(16).padStart(2,'0')).join('');
    function event() {
        const listeners = new Set();
        return {addListener:f=>listeners.add(f),removeListener:f=>listeners.delete(f),
            send:m=>{for (const fn of [...listeners]) fn(m)}};
    }
    function connect(_id, options) {
        const offering=route(), channel=nonce(), onMessage=event(), onDisconnect=event();
        const v2 = options?.name === 'ce.web.v2' && typeof offering === 'number';
        if (!offering || (!v2 && options?.name !== 'ce.web.v1')) throw Error('Invalid classroom');
        let closed=false, job, timer, hello;
        function disconnect() {
            if (closed) return;
            closed=true;
            clearTimeout(timer);
            chrome.webview.removeEventListener('message', receive);
            window.removeEventListener('pagehide', disconnect);
            if (v2) document.removeEventListener('visibilitychange', visibility);
            if (job) chrome.webview.postMessage({cancel:channel});
            onDisconnect.send();
        }
        function visibility() { if (document.hidden) disconnect(); }
        function receive(e) {
            if (closed || !job || job.id!==e.data?.id) return;
            if (route()!==offering || !(v2 ? surfaceReply : allowedReply)(e.data,job.op)) return disconnect();
            clearTimeout(timer);
            if (v2 && job.op==='hello' && e.data.state==='ready') hello=job;
            job=null;
            onMessage.send({...e.data,channel});
        }
        chrome.webview.addEventListener('message', receive);
        window.addEventListener('pagehide',disconnect,{once:true});
        if (v2) document.addEventListener('visibilitychange',visibility);
        return {onDisconnect,onMessage,disconnect,postMessage(m) {
            if(closed || job || offering!==route() || !(v2 ? validSurface : valid)(m,offering)) return disconnect();
            if (v2 && (document.hidden || !document.hasFocus() || (hello ?
                (m.op==='hello' || m.id===hello.id || hello.lesson!==m.lesson || hello.page!==m.page) :
                m.op!=='hello'))) return disconnect();
            job=m;
            timer=setTimeout(disconnect,v2?15000:m.op==='hello'?4000:70000);
            chrome.webview.postMessage({...m,channel});
        }};
    }
    const classroomPage=typeof route()==='number';
    // Detect edits only on the official classroom. Do not copy form data into messages.
    const edits=new Set();
    if (classroomPage) {
        const mark=e=>{
            if (!e.isTrusted || !e.target.matches?.('input:not([type=hidden]),textarea,select,[contenteditable=true]')) return;
            for (const field of edits) if (!field.isConnected) edits.delete(field);
            edits.add(e.target);
        };
        document.addEventListener('input',mark,true);
        document.addEventListener('change',mark,true);
        document.addEventListener('reset',e=>{
            for (const field of edits) if (field.form===e.target) edits.delete(field);
        },true);
        chrome.webview.addEventListener('message', e=>{
            if (!Number.isSafeInteger(e.data?.ceReturn) || e.data.ceReturn!==lesson()) return;
            window.dispatchEvent(new CustomEvent('classecho:return',{detail:e.data.ceReturn}));
        });
    }
    function lesson() {return classroomPage ? Number(document.getElementById('ce-surface')?.dataset.lesson || 0) : 0;}
    function editing() {
        // Classroom snapshots can replace a live form while restoring its draft.
        for (const field of document.querySelectorAll('[data-interaction-content] textarea,[data-interaction-content] input:not([type=hidden])'))
            edits.add(field);
        for (const node of edits) {
            if (!node.isConnected) {edits.delete(node);continue;}
            if (node.type==='checkbox' || node.type==='radio') {if (node.checked!==node.defaultChecked) return true;}
            else if (node.tagName==='SELECT') {if ([...node.options].some(o=>o.selected!==o.defaultSelected)) return true;}
            else if (node.isContentEditable || node.value!==node.defaultValue) return true;
        }
        return false;
    }
    Object.defineProperty(window,'classEchoBridge',{value:Object.freeze({connect, surface:classroomPage ? 2 : 0,
        get lesson(){return lesson();},get editing(){return editing();}})});
    // Compatibility with M1-M6 pages during the rollout.
    if (!chrome.runtime?.connect) Object.defineProperty(chrome,'runtime',{value:window.classEchoBridge});
})();
