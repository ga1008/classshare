// Installed by the native host in every document, including the sandboxed courseware frame.
// Keep the browser's user-gesture requirement. This never uses the privileged classroom bridge.
(() => {
    const openLink = window.open.bind(window);
    const site = '__CLASSROOM__';
    const material = location.origin === site && /^\/materials\/(?:render-content|render|inline|raw)\//.test(location.pathname);
    const viewer = location.origin === site && /^\/materials\/(?:view|render-view)\//.test(location.pathname);
    const display = (e) => {
        if (!e.isTrusted || e.defaultPrevented || e.button !== 0 || e.shiftKey || e.metaKey) return;
        const link = e.composedPath().find(n => n?.matches?.('a[href],area[href]'));
        if (!link || link.hasAttribute('download')) return;
        const href = link.getAttribute('href')?.trim();
        if (!href || href.startsWith('#')) return;
        let url;
        try { url = new URL(href,document.baseURI); } catch { return; }
        if (!['http:','https:'].includes(url.protocol) || url.username || url.password) return;
        const content = material || (viewer && !!link.closest('#viewer-content,.materials-viewer-content,[data-material-content]'));
        if (!content && !e.altKey && !e.ctrlKey) return;
        // Read the host's mode at click time, so detaching never requires reloading the page.
        if (document.documentElement?.getAttribute('data-ce-window') === 'floating') return;
        if (content && !e.altKey && !e.ctrlKey && url.hash && url.href.split('#')[0] === location.href.split('#')[0]) return;
        const mode = e.ctrlKey ? 'ce-tab' : e.altKey ? 'ce-float' : 'ce-material';
        e.preventDefault();
        e.stopImmediatePropagation();
        openLink(url.href,mode);
    };
    window.addEventListener('click',display,true);
})();
