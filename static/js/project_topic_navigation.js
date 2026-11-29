// An opaque document cannot authenticate its own page navigations. The
// stable reader reopens local links through the ordinary class permission check.
(() => {
    const config = document.currentScript.dataset;
    const messageType = 'project-topic-open-file';
    const renderRoot = new URL(config.renderRoot, location.href);
    if (config.filesRoot) {
        const frame = document.querySelector('iframe');
        const filesRoot = new URL(config.filesRoot, location.href);
        window.addEventListener('message', (event) => {
            if (event.source !== frame.contentWindow || event.origin !== 'null'
                || event.data?.type !== messageType || typeof event.data.href !== 'string') return;
            let destination;
            try {
                const target = new URL(event.data.href);
                if (target.origin !== renderRoot.origin || !target.pathname.startsWith(renderRoot.pathname)) return;
                const relative = decodeURIComponent(target.pathname.slice(renderRoot.pathname.length));
                const parts = relative.split('/');
                if (parts.some(p => !p || p.startsWith('.') || p.includes('\\'))) return;
                destination = new URL(parts.map(encodeURIComponent).join('/'), filesRoot);
                if (destination.origin !== filesRoot.origin || !destination.pathname.startsWith(filesRoot.pathname)) return;
                if (target.searchParams.get('download') === '1') destination.searchParams.set('download', '1');
                destination.hash = target.hash;
            } catch { return; }
            location.assign(destination.href);
        });
    } else {
        document.addEventListener('click', (event) => {
            const anchor = event.target.closest?.('a[href]');
            if (!anchor || event.defaultPrevented || event.button !== 0 || !event.isTrusted) return;
            const target = new URL(anchor.href, location.href);
            if (target.origin !== renderRoot.origin || !target.pathname.startsWith(renderRoot.pathname)
                || (target.pathname === location.pathname && target.hash && !target.search)) return;
            event.preventDefault();
            window.parent.postMessage({type: messageType, href: target.href}, renderRoot.origin);
        });
    }
})();
