/**
 * Shared Private-Message Blacklist (黑名单管理) paginated floating dialog.
 * Built on LQ Dialog (createDialog / openDialog) & LQ components.
 * Consumers: message_center.js (and reusable anywhere blacklist management is needed).
 */
import { formatDate } from './ui.js';

const DEFAULT_PAGE_SIZE = 8;

const ROLE_LABELS = {
    teacher: '教师',
    student: '学生',
    assistant: '助教',
};

function setButtonDisabled(button, disabled) {
    const flag = Boolean(disabled);
    button.disabled = flag;
    button.classList.toggle('is-disabled', flag);
    if (flag) {
        button.setAttribute('aria-disabled', 'true');
        button.setAttribute('data-lq-disabled', 'true');
    } else {
        button.removeAttribute('aria-disabled');
        button.removeAttribute('data-lq-disabled');
    }
}

function buildPageNumbers(currentPage, totalPages) {
    if (totalPages <= 7) {
        return Array.from({ length: totalPages }, (_, idx) => idx + 1);
    }
    const pages = new Set([1, totalPages, currentPage - 1, currentPage, currentPage + 1]);
    const sorted = [...pages].filter((p) => p >= 1 && p <= totalPages).sort((a, b) => a - b);
    const tokens = [];
    for (let i = 0; i < sorted.length; i++) {
        if (i > 0 && sorted[i] - sorted[i - 1] > 1) tokens.push('ellipsis');
        tokens.push(sorted[i]);
    }
    return tokens;
}

/**
 * Open a standalone paginated Blacklist management dialog.
 * Returns a live handle `{ refresh(), close(), closed }` so the host can sync
 * state changes without closing/reopening the dialog.
 */
export async function openPrivateBlocksModal({
    getBlocks,
    onUnblock,
    trigger = null,
    pageSize = DEFAULT_PAGE_SIZE,
} = {}) {
    const [{ createDialog, openDialog }, { createComponent }] = await Promise.all([
        import('./lq/dialogs.js'),
        import('./lq/components.js'),
    ]);

    const normalizedPageSize = Math.max(1, Math.min(50, Number(pageSize) || DEFAULT_PAGE_SIZE));
    let currentPage = 1;
    let keyword = '';
    const busyIdentities = new Set();
    let closed = false;

    const body = document.createElement('div');
    body.className = 'lq-blocks-modal__body';

    const toolbar = document.createElement('div');
    toolbar.className = 'lq-blocks-modal__toolbar';

    const searchInput = document.createElement('input');
    searchInput.type = 'search';
    searchInput.className = 'lq-input lq-blocks-modal__search';
    searchInput.placeholder = '搜索黑名单中的姓名或身份…';
    searchInput.setAttribute('aria-label', '搜索黑名单');

    const countEl = document.createElement('span');
    countEl.className = 'lq-blocks-modal__count';
    countEl.setAttribute('aria-live', 'polite');

    toolbar.append(searchInput, countEl);

    const listEl = document.createElement('div');
    listEl.className = 'lq-blocks-modal__list';
    listEl.setAttribute('role', 'list');
    listEl.setAttribute('aria-label', '黑名单用户列表');

    const pagerEl = document.createElement('div');
    pagerEl.className = 'lq-blocks-modal__pager';
    pagerEl.setAttribute('role', 'navigation');
    pagerEl.setAttribute('aria-label', '黑名单分页');

    body.append(toolbar, listEl, pagerEl);

    const footer = document.createElement('div');
    footer.className = 'lq-blocks-modal__footer';
    const hintEl = document.createElement('span');
    hintEl.className = 'lq-blocks-modal__hint';
    hintEl.textContent = '加入黑名单的用户将不会出现在联系人列表中，移出后立即恢复。';
    const closeBtn = createComponent('button', {
        label: '关闭',
        variant: 'prominent',
        size: 'sm',
        attrs: { 'data-lq-dialog-close': '' },
    });
    footer.append(hintEl, closeBtn);

    const dialog = createDialog({
        title: '黑名单管理',
        size: 'md',
        closeLabel: '关闭黑名单管理',
        body,
        footer,
    });
    dialog.classList.add('lq-blocks-dialog');

    let resolveClosed;
    const closedPromise = new Promise((resolve) => {
        resolveClosed = resolve;
    });

    const handleClose = () => {
        if (closed) return;
        closed = true;
        resolveClosed();
    };

    const render = () => {
        if (closed) return;
        const allBlocks = Array.isArray(getBlocks?.()) ? getBlocks() : [];
        const needle = keyword.trim().toLowerCase();
        const filtered = needle
            ? allBlocks.filter((item) => {
                const hay = [
                    item.display_name,
                    ROLE_LABELS[item.role] || item.role,
                    item.identity,
                ].join(' ').toLowerCase();
                return hay.includes(needle);
            })
            : allBlocks;

        const total = filtered.length;
        const totalPages = total > 0 ? Math.ceil(total / normalizedPageSize) : 1;
        if (currentPage > totalPages) currentPage = totalPages;
        if (currentPage < 1) currentPage = 1;

        countEl.textContent = needle
            ? `匹配 ${total} / 共 ${allBlocks.length} 人`
            : `共 ${allBlocks.length} 人`;

        const startIdx = (currentPage - 1) * normalizedPageSize;
        const pageItems = filtered.slice(startIdx, startIdx + normalizedPageSize);

        listEl.replaceChildren();
        if (!pageItems.length) {
            const empty = document.createElement('div');
            empty.className = 'lq-blocks-modal__empty';
            empty.textContent = needle ? '没有找到匹配的黑名单用户' : '当前黑名单为空';
            listEl.appendChild(empty);
        } else {
            const frag = document.createDocumentFragment();
            pageItems.forEach((block) => {
                const identity = String(block.identity || '');
                const name = String(block.display_name || '联系人');
                const roleLabel = ROLE_LABELS[block.role] || block.role || '用户';
                const blockedTime = block.created_at ? formatDate(block.created_at) : '';
                const isBusy = busyIdentities.has(identity);

                const row = document.createElement('div');
                row.className = 'lq-blocks-modal__item';
                row.setAttribute('role', 'listitem');
                row.dataset.blockIdentity = identity;

                const idBox = document.createElement('div');
                idBox.className = 'lq-blocks-modal__identity';

                const avatar = document.createElement('span');
                avatar.className = 'lq-blocks-modal__avatar';
                avatar.setAttribute('aria-hidden', 'true');
                avatar.textContent = name.trim().slice(0, 1) || '?';

                const meta = document.createElement('div');
                meta.className = 'lq-blocks-modal__meta';

                const nameRow = document.createElement('div');
                nameRow.className = 'lq-blocks-modal__name-row';
                const nameEl = document.createElement('strong');
                nameEl.className = 'lq-blocks-modal__name';
                nameEl.textContent = name;
                const roleChip = createComponent('chip', {
                    label: roleLabel,
                    tone: 'neutral',
                    size: 'sm',
                });
                nameRow.append(nameEl, roleChip);

                const subEl = document.createElement('span');
                subEl.className = 'lq-blocks-modal__sub';
                subEl.textContent = blockedTime ? `拉黑于 ${blockedTime}` : '已屏蔽私信往来';

                meta.append(nameRow, subEl);
                idBox.append(avatar, meta);

                const unblockBtn = createComponent('button', {
                    label: isBusy ? '处理中…' : '移出黑名单',
                    variant: 'soft',
                    size: 'sm',
                    disabled: isBusy,
                    attrs: {
                        'data-modal-unblock': identity,
                        'aria-label': `将 ${name} 移出黑名单`,
                    },
                });
                unblockBtn.addEventListener('click', async () => {
                    if (busyIdentities.has(identity) || typeof onUnblock !== 'function') return;
                    busyIdentities.add(identity);
                    setButtonDisabled(unblockBtn, true);
                    const lbl = unblockBtn.querySelector('.lq-btn__label');
                    if (lbl) lbl.textContent = '处理中…';
                    try {
                        await onUnblock(identity);
                    } finally {
                        busyIdentities.delete(identity);
                        render();
                    }
                });

                row.append(idBox, unblockBtn);
                frag.appendChild(row);
            });
            listEl.appendChild(frag);
        }

        // Pagination footer
        pagerEl.replaceChildren();
        if (totalPages <= 1) {
            pagerEl.hidden = true;
        } else {
            pagerEl.hidden = false;
            const info = document.createElement('span');
            info.className = 'lq-blocks-modal__pager-info';
            const rangeStart = startIdx + 1;
            const rangeEnd = Math.min(startIdx + pageItems.length, total);
            info.textContent = `第 ${rangeStart}–${rangeEnd} 位 · 第 ${currentPage} / ${totalPages} 页`;

            const controls = document.createElement('div');
            controls.className = 'lq-blocks-modal__pager-controls';

            const prevBtn = createComponent('button', {
                label: '上一页',
                variant: 'ghost',
                size: 'sm',
                disabled: currentPage <= 1,
                attrs: { 'data-blocks-page': String(currentPage - 1) },
            });
            prevBtn.addEventListener('click', () => {
                if (currentPage > 1) {
                    currentPage -= 1;
                    render();
                    listEl.scrollTop = 0;
                }
            });
            controls.appendChild(prevBtn);

            for (const token of buildPageNumbers(currentPage, totalPages)) {
                if (token === 'ellipsis') {
                    const dots = document.createElement('span');
                    dots.className = 'lq-blocks-modal__pager-info';
                    dots.textContent = '…';
                    controls.appendChild(dots);
                } else {
                    const isCurrent = token === currentPage;
                    const pageBtn = createComponent('button', {
                        label: String(token),
                        variant: isCurrent ? 'prominent' : 'ghost',
                        size: 'sm',
                        attrs: {
                            'data-blocks-page': String(token),
                            ...(isCurrent ? { 'aria-current': 'page' } : {}),
                        },
                    });
                    pageBtn.addEventListener('click', () => {
                        if (currentPage !== token) {
                            currentPage = token;
                            render();
                            listEl.scrollTop = 0;
                        }
                    });
                    controls.appendChild(pageBtn);
                }
            }

            const nextBtn = createComponent('button', {
                label: '下一页',
                variant: 'ghost',
                size: 'sm',
                disabled: currentPage >= totalPages,
                attrs: { 'data-blocks-page': String(currentPage + 1) },
            });
            nextBtn.addEventListener('click', () => {
                if (currentPage < totalPages) {
                    currentPage += 1;
                    render();
                    listEl.scrollTop = 0;
                }
            });
            controls.appendChild(nextBtn);

            pagerEl.append(info, controls);
        }
    };

    searchInput.addEventListener('input', () => {
        keyword = searchInput.value;
        currentPage = 1;
        render();
    });

    openDialog(dialog, {
        trigger,
        onClose: handleClose,
        onDestroy: handleClose,
    });

    render();

    return {
        refresh: render,
        close: () => dialog.querySelector('[data-lq-dialog-close]')?.click(),
        closed: closedPromise,
    };
}
