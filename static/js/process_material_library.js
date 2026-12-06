import { apiFetch } from './api.js';
import { showToast } from './ui.js';

export function processMaterialPage(root, prefix, matches, requestedPage) {
    const size = 12;
    const pages = Math.max(1, Math.ceil(matches.length / size));
    const page = Math.max(1, Math.min(requestedPage, pages));
    root.querySelector(`[data-${prefix}-pagination]`).hidden = pages === 1;
    root.querySelector(`[data-${prefix}-prev]`).disabled = page === 1;
    root.querySelector(`[data-${prefix}-next]`).disabled = page === pages;
    root.querySelector(`[data-${prefix}-page]`).textContent = `第 ${page} / ${pages} 页 · ${matches.length} 份`;
    return { page, items: matches.slice((page - 1) * size, page * size) };
}

export function createProcessMaterialOfferingPicker(url) {
    let request = null;
    let generation = 0;
    return {
        cancel() { generation++; },
        async open(onReady) {
            const current = ++generation;
            request ||= apiFetch(url, { signal: AbortSignal.timeout(15000) })
                .then(data => data.offerings)
                .catch(error => { request = null; throw error; });
            let offerings;
            try { offerings = await request; }
            catch (error) {
                if (current === generation) showToast(error.message || '课堂加载失败，请重试。', 'error');
                return;
            }
            if (current === generation) onReady(offerings);
        },
    };
}
