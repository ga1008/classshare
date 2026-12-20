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
        if (!offering || options?.name !== 'ce.web.v1') throw Error('Invalid classroom');
        let closed=false, job, timer;
        function disconnect() {
            if (closed) return;
            closed=true;
            clearTimeout(timer);
            chrome.webview.removeEventListener('message', receive);
            window.removeEventListener('pagehide', disconnect);
            if (job) chrome.webview.postMessage({cancel:channel});
            onDisconnect.send();
        }
        function receive(e) {
            if (closed || !job || job.id!==e.data?.id) return;
            if (route()!==offering || !allowedReply(e.data,job.op)) return disconnect();
            clearTimeout(timer);
            job=null;
            onMessage.send({...e.data,channel});
        }
        chrome.webview.addEventListener('message', receive);
        window.addEventListener('pagehide',disconnect,{once:true});
        return {onDisconnect,onMessage,disconnect,postMessage(m) {
            if(closed || job || offering!==route() || !valid(m,offering)) return disconnect();
            job=m;
            timer=setTimeout(disconnect,m.op==='hello'?4000:70000);
            chrome.webview.postMessage({...m,channel});
        }};
    }
    Object.defineProperty(window,'classEchoBridge',{value:Object.freeze({connect})});
    // Compatibility with M1-M6 pages during the rollout.
    if (!chrome.runtime?.connect) Object.defineProperty(chrome,'runtime',{value:window.classEchoBridge});
})();
