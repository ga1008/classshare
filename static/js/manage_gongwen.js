import { apiFetch } from '/static/js/api.js';
import { escapeHtml, showMessage } from '/static/js/ui.js';
import { createDomainModal } from './lq/domain-modal.js';
import { createComponent } from './lq/components.js';
import { bindMenu, createMenu } from './lq/menus.js';

const parseJsonScript = (id, fallback) => {
    const el = document.getElementById(id);
    if (!el) return fallback;
    try {
        return JSON.parse(el.textContent || '');
    } catch {
        return fallback;
    }
};

const state = {
    documents: parseJsonScript('gw-documents-data', []),
    total: parseJsonScript('gw-documents-total', 0),
    keyword: '',
    category: '',
    author: '',
    sender: '',
    parseStatus: '',
    hasAttachment: false,
    unread: false,
    follow: false,
    followKeywords: [],
    followAutoKeywords: [],
    page: 1,
    pageSize: 10,
    scopeOptions: null,
    editingId: null,
    // Reader + viewer state
    readerId: null,
    readerDoc: null,
    allParts: [],
    primaryParts: [],
    attachParts: [],
    viewableParts: [],
    viewerPartIdx: null,
    viewerMode: 'structured',
    viewerSheetIdx: 0,
    viewerSheetSearch: '',
    viewerSheetCompact: false,
    viewerImgZoom: 1,
    viewerRailOpen: true,
    viewerEditorOpen: false,
    previewCache: new Map(),
};

const refs = {
    tbody: document.getElementById('gw-doc-tbody'),
    count: document.getElementById('gw-doc-count'),
    search: document.getElementById('gw-doc-search'),
    category: document.getElementById('gw-doc-category'),
    author: document.getElementById('gw-doc-author'),
    sender: document.getElementById('gw-doc-sender'),
    parse: document.getElementById('gw-doc-parse'),
    attach: document.getElementById('gw-doc-attach'),
    unread: document.getElementById('gw-doc-unread'),
    follow: document.getElementById('gw-doc-follow'),
    filterMoreBtn: document.getElementById('gw-filter-more-btn'),
    filterMorePanel: document.getElementById('gw-filter-more-panel'),
    filterReset: document.getElementById('gw-filter-reset'),
    activeFilters: document.getElementById('gw-active-filters'),
    // Page head + KPI strip
    sync: document.getElementById('gw-doc-sync'),
    lastSync: document.getElementById('gw-doc-last-sync'),
    pageMoreBtn: document.getElementById('gw-page-more-btn'),
    pageMoreMenu: document.getElementById('gw-page-more-menu'),
    kpiAll: document.getElementById('gw-kpi-all'),
    kpiUnread: document.getElementById('gw-kpi-unread'),
    kpiFollow: document.getElementById('gw-kpi-follow'),
    kpiTotalVal: document.getElementById('gw-kpi-total-val'),
    kpiUnreadVal: document.getElementById('gw-kpi-unread-val'),
    kpiReadMeta: document.getElementById('gw-kpi-read-meta'),
    kpiCats: document.getElementById('gw-kpi-cats'),
    // Pagination
    pagesize: document.getElementById('gw-doc-pagesize'),
    prev: document.getElementById('gw-doc-prev'),
    next: document.getElementById('gw-doc-next'),
    pageinfo: document.getElementById('gw-doc-pageinfo'),
    // Follow settings modal
    followModal: document.getElementById('gw-follow-modal'),
    followClose: document.getElementById('gw-follow-close'),
    followCancel: document.getElementById('gw-follow-cancel'),
    followSave: document.getElementById('gw-follow-save'),
    followRescan: document.getElementById('gw-follow-rescan'),
    followItems: document.getElementById('gw-follow-items'),
    followAddItem: document.getElementById('gw-follow-add-item'),
    followTags: document.getElementById('gw-follow-tags'),
    followKeywordInput: document.getElementById('gw-follow-keyword-input'),
    // Scope editor modal
    scopeModal: document.getElementById('gw-scope-modal'),
    scopeClose: document.getElementById('gw-scope-close'),
    scopeCancel: document.getElementById('gw-scope-cancel'),
    scopeSave: document.getElementById('gw-scope-save'),
    scopeSubtitle: document.getElementById('gw-scope-subtitle'),
    scopeLevel: document.getElementById('gw-scope-level'),
    scopeCollegeGroup: document.getElementById('gw-scope-college-group'),
    scopeCollege: document.getElementById('gw-scope-college'),
    scopeDepartmentGroup: document.getElementById('gw-scope-department-group'),
    scopeDepartment: document.getElementById('gw-scope-department'),
    scopeOpenness: document.getElementById('gw-scope-openness'),
    // Reader drawer
    reader: document.getElementById('gw-reader'),
    readerClose: document.getElementById('gw-reader-close'),
    readerPackage: document.getElementById('gw-reader-package'),
    readerMoreBtn: document.getElementById('gw-reader-more-btn'),
    readerMoreMenu: document.getElementById('gw-reader-more-menu'),
    readerBadges: document.getElementById('gw-reader-badges'),
    readerSn: document.getElementById('gw-reader-sn'),
    readerTitle: document.getElementById('gw-reader-title'),
    readerSubtitle: document.getElementById('gw-reader-subtitle'),
    readerMeta: document.getElementById('gw-reader-meta'),
    readerBody: document.getElementById('gw-reader-body'),
    readerScroll: document.getElementById('gw-reader-scroll'),
    // Unified file / attachment viewer modal
    viewerModal: document.getElementById('gw-viewer-modal'),
    viewerClose: document.getElementById('gw-viewer-close'),
    viewerRailToggle: document.getElementById('gw-viewer-rail-toggle'),
    viewerExt: document.getElementById('gw-viewer-ext'),
    viewerFilename: document.getElementById('gw-viewer-filename'),
    viewerBadgeHost: document.getElementById('gw-viewer-badge-host'),
    viewerModes: document.getElementById('gw-viewer-modes'),
    viewerEditorToggle: document.getElementById('gw-viewer-editor-toggle'),
    viewerDownload: document.getElementById('gw-viewer-download'),
    viewerWorkspace: document.getElementById('gw-viewer-workspace'),
    viewerRail: document.getElementById('gw-viewer-rail'),
    viewerStage: document.getElementById('gw-viewer-stage'),
    viewerEditor: document.getElementById('gw-viewer-editor'),
    viewerEditorText: document.getElementById('gw-viewer-editor-text'),
    viewerSave: document.getElementById('gw-viewer-save'),
};

const lqTableHost = document.querySelector('[data-lq-doc-table]');
const lqCountHost = document.querySelector('[data-lq-doc-count]');
const lqPagerHost = document.querySelector('[data-lq-doc-pager]');
const [lqTables, lqContent] = lqTableHost
    ? await Promise.all([
        import('./lq/tables.js'),
        import('./lq/content.js'),
    ])
    : [null, null];

const PARSE_LABELS = { done: '已解析', pending: '未解析', idle: '未解析', parsing: '解析中', failed: '解析失败' };
const ACTIVE_PARSE_STATES = ['pending', 'idle', 'parsing'];
const PARSE_TONES = { done: 'success', pending: 'neutral', idle: 'neutral', parsing: 'info', failed: 'danger' };
const OPENNESS_TONES = { public: 'info', school: 'primary', college: 'success', department: 'neutral' };
const HASH_FILENAME_RE = /^[0-9a-f]{16,}(\.[a-z0-9]+)?$/i;

function formatDateTime(value) {
    if (!value) return '';
    return String(value).trim().replace('T', ' ').replace(/\.\d+$/, '').slice(0, 16);
}

function setBusy(button, busy, label) {
    if (!button) return;
    const target = button.querySelector?.('.lq-btn__label') || button;
    if (busy) {
        button.dataset.originalText = target.textContent;
        target.textContent = label || '处理中';
        button.disabled = true;
    } else {
        target.textContent = button.dataset.originalText || target.textContent;
        button.disabled = false;
    }
}

function setSelectValue(selectEl, value) {
    if (!selectEl) return;
    selectEl.value = value;
    selectEl.dispatchEvent(new Event('input', { bubbles: true }));
}

function extCategory(extRaw) {
    const ext = String(extRaw || '').toLowerCase().replace(/^\./, '');
    if (ext === 'pdf') return { kind: 'pdf', label: 'PDF 文档' };
    if (['doc', 'docx', 'rtf', 'wps'].includes(ext)) return { kind: 'doc', label: 'Word 文档' };
    if (['xls', 'xlsx', 'csv', 'tsv'].includes(ext)) return { kind: 'sheet', label: 'Excel 表格' };
    if (['png', 'jpg', 'jpeg', 'webp', 'bmp', 'gif'].includes(ext)) return { kind: 'image', label: '图片文件' };
    if (['zip', 'rar', '7z'].includes(ext)) return { kind: 'archive', label: '压缩包' };
    return { kind: 'other', label: ext ? `${ext.toUpperCase()} 文件` : '附件文件' };
}

function friendlyPartName(part, doc) {
    const raw = String(part?.name || '').trim();
    const ext = String(part?.ext || '').trim().toLowerCase().replace(/^\.+/, '');
    if (!raw || HASH_FILENAME_RE.test(raw)) {
        const prefix = (doc?.sn || doc?.title || '公文').trim().slice(0, 48);
        const role = part?.which === 'primary' ? '正文' : '附件';
        return `${prefix}（${role}）${ext ? `.${ext}` : ''}`;
    }
    return raw;
}

function lqEl(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [name, value] of Object.entries(attrs)) {
        if (value != null) node.setAttribute(name, String(value));
    }
    node.append(...children.filter((child) => child != null));
    return node;
}

const lqChip = (props) => createComponent('chip', props);

// ---------------- Filter state sync & active chips ----------------

function syncFilterControlsUI() {
    refs.unread?.setAttribute('aria-pressed', state.unread ? 'true' : 'false');
    refs.follow?.setAttribute('aria-pressed', state.follow ? 'true' : 'false');
    refs.attach?.setAttribute('aria-pressed', state.hasAttachment ? 'true' : 'false');

    refs.kpiAll?.setAttribute('aria-pressed', (!state.unread && !state.follow) ? 'true' : 'false');
    refs.kpiUnread?.setAttribute('aria-pressed', state.unread ? 'true' : 'false');
    refs.kpiFollow?.setAttribute('aria-pressed', state.follow ? 'true' : 'false');

    refs.kpiCats?.querySelectorAll('[data-quick-category]').forEach((btn) => {
        btn.setAttribute('aria-pressed', btn.dataset.quickCategory === state.category ? 'true' : 'false');
    });

    const secondaryCount = [state.author, state.sender, state.parseStatus, state.hasAttachment ? '1' : ''].filter(Boolean).length;
    const moreLabel = refs.filterMoreBtn?.querySelector('.lq-btn__label') || refs.filterMoreBtn;
    if (moreLabel) {
        moreLabel.textContent = secondaryCount > 0 ? `更多筛选 (${secondaryCount})` : '更多筛选';
    }
    refs.filterMoreBtn?.setAttribute('aria-pressed', secondaryCount > 0 ? 'true' : 'false');

    renderActiveFilterChips();
}

function renderActiveFilterChips() {
    if (!refs.activeFilters) return;
    const active = [];
    if (state.category) active.push({ key: 'category', label: `分类：${state.category}` });
    if (state.author) active.push({ key: 'author', label: `发文单位：${state.author}` });
    if (state.sender) active.push({ key: 'sender', label: `发送人：${state.sender}` });
    if (state.parseStatus) active.push({ key: 'parseStatus', label: `解析：${PARSE_LABELS[state.parseStatus] || state.parseStatus}` });
    if (state.hasAttachment) active.push({ key: 'hasAttachment', label: '仅看含附件' });

    if (!active.length) {
        refs.activeFilters.hidden = true;
        refs.activeFilters.replaceChildren();
        return;
    }

    const nodes = active.map((entry) => {
        const chip = lqChip({
            label: entry.label,
            kind: 'tag',
            tone: 'primary',
            size: 'sm',
            removable: true,
            removeLabel: `移除${entry.label}`,
            attrs: { 'data-clear-filter': entry.key },
        });
        return chip;
    });
    nodes.push(createComponent('button', {
        label: '清空全部',
        variant: 'ghost',
        size: 'sm',
        attrs: { 'data-clear-filter': 'all' },
    }));
    refs.activeFilters.replaceChildren(...nodes);
    refs.activeFilters.hidden = false;
}

function clearFilter(key) {
    if (key === 'all') {
        state.keyword = '';
        state.category = '';
        state.author = '';
        state.sender = '';
        state.parseStatus = '';
        state.hasAttachment = false;
        state.unread = false;
        state.follow = false;
        if (refs.search) refs.search.value = '';
        setSelectValue(refs.category, '');
        setSelectValue(refs.author, '');
        setSelectValue(refs.sender, '');
        setSelectValue(refs.parse, '');
    } else if (key === 'category') {
        state.category = '';
        setSelectValue(refs.category, '');
    } else if (key === 'author') {
        state.author = '';
        setSelectValue(refs.author, '');
    } else if (key === 'sender') {
        state.sender = '';
        setSelectValue(refs.sender, '');
    } else if (key === 'parseStatus') {
        state.parseStatus = '';
        setSelectValue(refs.parse, '');
    } else if (key === 'hasAttachment') {
        state.hasAttachment = false;
    }
    syncFilterControlsUI();
    applyFilters();
}

// ---------------- Per-row 二层菜单 (LQ Menu) ----------------

let activeRowMenuBindings = [];

function destroyRowMenus() {
    for (const entry of activeRowMenuBindings) {
        entry.binding?.destroy();
        entry.menu?.remove();
    }
    activeRowMenuBindings = [];
}

function buildRowMenuControl(doc) {
    const hasPrimary = Boolean(doc.file_url || doc.has_local_file);
    const hasAttach = Boolean(doc.attachment_url || doc.has_local_attachment);
    const items = [
        { id: 'detail', label: '查看详情', icon: 'file-text', group: 'view' },
    ];
    if (hasPrimary) {
        items.push({ id: 'preview-primary', label: '预览正文原文件', icon: 'book-open', group: 'view' });
    }
    if (hasAttach) {
        items.push({ id: 'preview-attach', label: '阅览附件', icon: 'paperclip', group: 'view' });
    }
    if (hasPrimary) {
        items.push({
            id: 'download-primary',
            label: '下载正文',
            icon: 'download',
            href: `/api/manage/gongwen/documents/${doc.id}/file?which=primary`,
            target: '_blank',
            group: 'download',
        });
    }
    if (hasAttach) {
        items.push({
            id: 'download-attach',
            label: '下载附件',
            icon: 'download',
            href: `/api/manage/gongwen/documents/${doc.id}/file?which=attachment`,
            target: '_blank',
            group: 'download',
        });
    }
    if (hasPrimary || hasAttach) {
        items.push({
            id: 'package',
            label: '打包下载 (ZIP)',
            icon: 'archive',
            group: 'download',
        });
    }
    items.push({
        id: 'scope',
        label: '归属与开放范围',
        icon: 'settings',
        group: 'manage',
        attrs: { 'data-scope-edit': String(doc.id) },
    });

    const trigger = createComponent('button', {
        label: '',
        icon: 'ellipsis',
        variant: 'ghost',
        size: 'sm',
        attrs: {
            'aria-label': `操作：${doc.title || '公文'}`,
            'data-row-menu': String(doc.id),
        },
    });
    trigger.classList.add('gwlist-row-menu-btn');

    const menu = createMenu({
        id: `gw-row-menu-${doc.id}`,
        label: `${doc.title || '公文'}操作菜单`,
        items,
    });
    const binding = bindMenu(trigger, menu, {
        onAction: (actionId) => {
            if (actionId === 'detail') {
                openReader(doc.id);
            } else if (actionId === 'preview-primary') {
                openReader(doc.id, false, { autoPreview: 'primary' });
            } else if (actionId === 'preview-attach') {
                openReader(doc.id, false, { autoPreview: 'attachment' });
            } else if (actionId === 'package') {
                downloadPackage(doc.id, trigger);
            } else if (actionId === 'scope') {
                openScopeEditor(doc);
            }
        },
    });
    activeRowMenuBindings.push({ binding, menu });
    return lqEl('div', { class: 'gwlist-row-actions' }, [trigger, menu]);
}

// ---------------- 打包下载 ----------------

async function downloadPackage(docId, button) {
    setBusy(button, true, '打包中…');
    try {
        const response = await fetch(`/api/manage/gongwen/documents/${docId}/package`, { credentials: 'same-origin' });
        if (!response.ok) {
            let detail = '打包下载失败，请稍后重试。';
            try { detail = (await response.json()).detail || detail; } catch { /* ignore */ }
            throw new Error(detail);
        }
        const blob = await response.blob();
        let filename = `公文${docId}.zip`;
        const disposition = response.headers.get('Content-Disposition') || '';
        const starMatch = disposition.match(/filename\*=utf-8''([^;]+)/i);
        const plainMatch = disposition.match(/filename="?([^";]+)"?/i);
        if (starMatch) {
            try { filename = decodeURIComponent(starMatch[1]); } catch { /* fallback */ }
        } else if (plainMatch) {
            filename = plainMatch[1];
        }
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 30000);
        showMessage(`已开始下载：${filename}`, 'success');
    } catch (error) {
        showMessage(error.message || '打包下载失败，请稍后重试。', 'error');
    } finally {
        setBusy(button, false);
    }
}

// ---------------- Table rendering (LQ + legacy fallback) ----------------

const LQ_COLUMNS = Object.freeze([
    { key: 'title', label: '公文标题', rowHeader: true },
    { key: 'author', label: '发文单位' },
    { key: 'category', label: '分类' },
    { key: 'time', label: '发布时间' },
    { key: 'actions', label: '操作', align: 'end' },
]);

function lqTitleNodes(doc) {
    const kickerNodes = [];
    if (!doc.is_read) {
        kickerNodes.push(lqEl('span', { class: 'gwlist-unread-dot', role: 'img', title: '未读', 'aria-label': '未读' }));
    }
    if (doc.sn) {
        kickerNodes.push(lqEl('span', { class: 'gwlist-sn' }, [String(doc.sn)]));
    }
    const st = String(doc.parse_status || 'pending');
    if (st !== 'done' || doc._justParsed) {
        kickerNodes.push(lqChip({
            label: st === 'done' ? '解析完成' : (PARSE_LABELS[st] || '未解析'),
            kind: 'status',
            size: 'sm',
            tone: PARSE_TONES[st] || 'neutral',
        }));
    }
    const hit = doc.follow_hit;
    if (hit) {
        const matched = [...(hit.matched_keywords || []), ...(hit.matched_items || [])];
        const detail = [matched.length ? `命中：${matched.join('、')}` : '', hit.ai_reason || ''].filter(Boolean).join('；');
        kickerNodes.push(lqChip({
            label: '★ 关注命中',
            kind: 'tag',
            size: 'sm',
            tone: 'warning',
            attrs: { title: detail || '命中了你的关注设置' },
        }));
    }

    const titleBtn = lqEl('button', {
        type: 'button',
        class: 'gwlist-title-btn',
        'data-open-reader': String(doc.id),
    }, [String(doc.title || '(无标题)')]);

    const openLabel = String(doc.openness_label || '本校可见');
    const attrLabel = String(doc.attribution_label || '本校');
    const srScope = lqEl('span', { class: 'gwlist-sr-only' }, [`（${attrLabel} · ${openLabel}）`]);

    const children = [];
    if (kickerNodes.length) {
        children.push(lqEl('div', { class: 'gwlist-title-kicker' }, kickerNodes));
    }
    children.push(titleBtn, srScope);
    return [lqEl('div', { class: 'gwlist-title-cell' }, children)];
}

function lqOrgNodes(doc) {
    const children = [lqEl('span', { class: 'gwlist-org-primary' }, [String(doc.author || '-')])];
    if (doc.sender_name) {
        children.push(lqEl('span', { class: 'gwlist-org-sub' }, [String(doc.sender_name)]));
    }
    return [lqEl('div', { class: 'gwlist-org-cell' }, children)];
}

function lqCategoryNodes(doc) {
    if (!doc.category_name) return [];
    return [lqEl('span', { class: 'gwlist-cat-pill' }, [String(doc.category_name)])];
}

function renderLq() {
    destroyRowMenus();
    const slots = {};
    const docByKey = new Map();
    const rows = state.documents.map((doc) => {
        const rowKey = String(doc.id);
        docByKey.set(rowKey, doc);
        slots[`cell:${rowKey}:title`] = lqTitleNodes(doc);
        slots[`cell:${rowKey}:author`] = lqOrgNodes(doc);
        slots[`cell:${rowKey}:category`] = lqCategoryNodes(doc);
        slots[`cell:${rowKey}:actions`] = [buildRowMenuControl(doc)];
        return {
            key: rowKey,
            cells: {
                title: '',
                author: '',
                category: '',
                time: formatDateTime(doc.publish_time),
                actions: '',
            },
        };
    });
    if (!rows.length) {
        slots.empty = [lqContent.createContent('empty', {
            reason: 'no-results',
            variant: 'card',
            title: '没有匹配的公文',
            description: '调整筛选条件，或点击右上角「立即同步」从统一认证账号拉取收件箱公文。',
        })];
    }
    const tableNode = lqTables.createTable('table', {
        id: 'gw-doc-table',
        caption: '公文收件箱',
        columns: LQ_COLUMNS,
        rows,
    }, slots);
    tableNode.querySelectorAll('tbody tr[data-lq-row-key]').forEach((tr) => {
        const doc = docByKey.get(tr.getAttribute('data-lq-row-key') || '');
        if (!doc) return;
        const openness = String(doc.openness || 'school').toLowerCase();
        const openLabel = String(doc.openness_label || '本校可见');
        const attrLabel = String(doc.attribution_label || '本校');
        tr.dataset.gwOpenness = ['department', 'college', 'school', 'public'].includes(openness) ? openness : 'school';
        tr.title = `归属：${attrLabel} · ${openLabel}`;
    });
    lqTableHost.replaceChildren(tableNode);
    if (lqCountHost) lqCountHost.replaceChildren(lqTables.createTable('result_count', { count: state.total, label: '条公文' }));
    if (lqPagerHost) lqPagerHost.replaceChildren(lqTables.createTable('pager', { page: state.page, totalPages: totalPages() }));
}

function legacyRowEl(doc) {
    const tr = document.createElement('tr');
    const titleTd = document.createElement('td');
    const titleWrap = lqEl('div', { class: 'gwlist-title-cell' }, [
        lqEl('div', { class: 'gwlist-title-kicker' }, [
            !doc.is_read ? lqEl('span', { class: 'gwlist-unread-dot', title: '未读' }) : null,
            doc.sn ? lqEl('span', { class: 'gwlist-sn' }, [String(doc.sn)]) : null,
            doc.follow_hit ? lqEl('span', { class: 'gwlist-follow' }, ['★ 关注命中']) : null,
        ]),
        lqEl('button', { type: 'button', class: 'gwlist-title-btn', 'data-open-reader': String(doc.id) }, [String(doc.title || '(无标题)')]),
    ]);
    titleTd.append(titleWrap);

    const orgTd = document.createElement('td');
    orgTd.append(...lqOrgNodes(doc));

    const catTd = document.createElement('td');
    if (doc.category_name) catTd.append(lqEl('span', { class: 'gwlist-cat' }, [String(doc.category_name)]));

    const timeTd = lqEl('td', { class: 'gwlist-time' }, [formatDateTime(doc.publish_time)]);

    const scopeTd = document.createElement('td');
    scopeTd.append(lqEl('div', { class: 'gwlist-scope' }, [
        lqEl('span', { class: 'gwlist-open' }, [String(doc.openness_label || '本校可见')]),
        lqEl('span', { class: 'gwlist-attr' }, [String(doc.attribution_label || '本校')]),
    ]));

    const actTd = document.createElement('td');
    actTd.append(buildRowMenuControl(doc));

    tr.append(titleTd, orgTd, catTd, timeTd, scopeTd, actTd);
    return tr;
}

function totalPages() {
    return Math.max(1, Math.ceil(state.total / state.pageSize));
}

function render() {
    if (lqTableHost) {
        renderLq();
        return;
    }
    if (!refs.tbody) return;
    destroyRowMenus();
    if (!state.documents.length) {
        refs.tbody.innerHTML = `
            <tr><td colspan="6">
                <div class="gwlist-empty">
                    <strong>没有匹配的公文</strong>
                    调整筛选条件，或点击「立即同步」从统一认证账号拉取收件箱公文。
                </div>
            </td></tr>`;
    } else {
        refs.tbody.replaceChildren(...state.documents.map(legacyRowEl));
    }
    const pages = totalPages();
    if (refs.count) refs.count.textContent = `共 ${state.total} 条公文`;
    if (refs.pageinfo) refs.pageinfo.textContent = `${state.page} / ${pages}`;
    if (refs.prev) refs.prev.disabled = state.page <= 1;
    if (refs.next) refs.next.disabled = state.page >= pages;
}

function buildParams() {
    const params = new URLSearchParams();
    if (state.keyword) params.set('keyword', state.keyword);
    if (state.category) params.set('category', state.category);
    if (state.author) params.set('author', state.author);
    if (state.sender) params.set('sender', state.sender);
    if (state.parseStatus) params.set('parse_status', state.parseStatus);
    if (state.hasAttachment) params.set('has_attachment', '1');
    if (state.unread) params.set('unread', '1');
    if (state.follow) params.set('follow', '1');
    params.set('limit', String(state.pageSize));
    params.set('offset', String((state.page - 1) * state.pageSize));
    return params;
}

async function reload() {
    try {
        const result = await apiFetch(`/api/manage/gongwen/documents?${buildParams().toString()}`);
        state.documents = result.documents || [];
        state.total = result.total || 0;
        const pages = totalPages();
        if (state.page > pages) {
            state.page = pages;
            const retry = await apiFetch(`/api/manage/gongwen/documents?${buildParams().toString()}`);
            state.documents = retry.documents || [];
            state.total = retry.total || 0;
        }
        updateSummaryLine(result.summary);
        render();
        scheduleParsePoll();
    } catch (error) {
        showMessage(error.message || '读取公文失败。', 'error');
    }
}

function updateSummaryLine(summary) {
    if (!summary) return;
    if (refs.lastSync) {
        const pending = Number(summary.pending_parses || 0);
        const base = summary.last_synced_at
            ? `上次同步：${formatDateTime(summary.last_synced_at)}`
            : '尚未同步';
        refs.lastSync.textContent = pending > 0 ? `${base} · 待解析 ${pending}` : base;
    }
    const total = Number(summary.total || 0);
    const unread = Number(summary.unread || 0);
    const read = Math.max(0, total - unread);
    const pct = total > 0 ? Math.round((read / total) * 100) : 0;
    if (refs.kpiTotalVal) refs.kpiTotalVal.textContent = String(total);
    if (refs.kpiUnreadVal) refs.kpiUnreadVal.textContent = String(unread);
    if (refs.kpiReadMeta) refs.kpiReadMeta.textContent = `已读 ${read} 篇 · 进度 ${pct}%`;
}

// ---------------- Live parse-status polling ----------------

const PARSE_POLL_MS = 10000;
let parsePollTimer = null;

function hasActiveParses() {
    return state.documents.some((doc) => ACTIVE_PARSE_STATES.includes(String(doc.parse_status || '')));
}

function scheduleParsePoll() {
    if (parsePollTimer) {
        window.clearTimeout(parsePollTimer);
        parsePollTimer = null;
    }
    if (!hasActiveParses()) return;
    parsePollTimer = window.setTimeout(pollParseStatuses, PARSE_POLL_MS);
}

async function pollParseStatuses() {
    parsePollTimer = null;
    if (document.hidden) {
        parsePollTimer = window.setTimeout(pollParseStatuses, PARSE_POLL_MS);
        return;
    }
    try {
        const result = await apiFetch(`/api/manage/gongwen/documents?${buildParams().toString()}`);
        const previous = new Map(state.documents.map((doc) => [doc.id, String(doc.parse_status || '')]));
        const fresh = (result.documents || []).map((doc) => {
            const before = previous.get(doc.id);
            const now = String(doc.parse_status || '');
            if (before && before !== 'done' && now === 'done') return { ...doc, _justParsed: true };
            return doc;
        });
        const doneDocs = fresh.filter((doc) => doc._justParsed);
        const failedCount = fresh.filter((doc) => {
            const before = previous.get(doc.id);
            return before && before !== 'failed' && String(doc.parse_status || '') === 'failed';
        }).length;
        state.documents = fresh;
        state.total = result.total || state.total;
        updateSummaryLine(result.summary);
        render();
        if (doneDocs.length === 1) {
            showMessage(`《${doneDocs[0].title || doneDocs[0].sn || '公文'}》解析完成。`, 'success');
        } else if (doneDocs.length > 1) {
            showMessage(`${doneDocs.length} 篇公文解析完成。`, 'success');
        }
        if (failedCount > 0) {
            showMessage(`${failedCount} 篇公文解析失败，打开详情可重新解析。`, 'warning');
        }
    } catch {
        // Retry silently on next tick.
    }
    scheduleParsePoll();
}

function goPage(delta) {
    const pages = totalPages();
    const next = Math.min(Math.max(state.page + delta, 1), pages);
    if (next === state.page) return;
    state.page = next;
    reload();
}

function applyFilters() {
    state.page = 1;
    reload();
}

async function syncNow() {
    setBusy(refs.sync, true, '同步中…');
    try {
        const result = await apiFetch('/api/manage/system/gongwen-sync', { method: 'POST' });
        const status = result.auto_sync?.status || result.status;
        if (status === 'missing_credential') {
            showMessage('尚未对接统一认证账号，请先前往「公文同步」保存账号。', 'warning');
            window.setTimeout(() => { window.location.href = '/manage/academic/gongwen-sync'; }, 1200);
            return;
        }
        showMessage(result.message || '公文同步完成。', status === 'failed' ? 'warning' : 'success');
        state.page = 1;
        await reload();
    } catch (error) {
        showMessage(error.message || '公文同步失败。', 'error');
    } finally {
        setBusy(refs.sync, false);
    }
}

// ---------------- Redesigned 公文详情抽屉（不直嵌原文件，点击按钮进入预览工作台） ----------------

function splitKeywords(raw) {
    return String(raw || '')
        .split(/[,，、;；]+/)
        .map((item) => item.trim())
        .filter(Boolean);
}

function classifyDocumentParts(parts) {
    const indexed = (parts || []).map((part, i) => ({ ...part, _idx: i }));
    const extractedArchives = new Set(
        indexed
            .filter((p) => p.which === 'extracted' && p.archive)
            .map((p) => String(p.archive))
    );
    const primaryParts = indexed.filter((p) => p.which === 'primary' && p.kind !== 'archive');
    // Hide already-unpacked empty archive shells (e.g., hash .rar) when extracted files exist.
    const rawAttach = indexed.filter((p) => p.which !== 'primary' || p.kind === 'archive');
    const attachParts = rawAttach.filter((p) => !(p.kind === 'archive' && extractedArchives.has(String(p.name || ''))));
    const hiddenArchives = rawAttach.filter((p) => p.kind === 'archive' && extractedArchives.has(String(p.name || '')));
    return {
        allParts: indexed,
        primaryParts,
        attachParts,
        hiddenArchives,
        viewableParts: [...primaryParts, ...attachParts],
    };
}

function fileCardHtml(part, doc, { isPrimary = false } = {}) {
    const displayName = friendlyPartName(part, doc);
    const meta = extCategory(part.ext);
    const cleanExt = String(part.ext || '').replace(/^\.+/, '').toUpperCase();
    const extBadge = escapeHtml(cleanExt || 'FILE');
    const metaDesc = isPrimary
        ? `${meta.label} · 点击「预览原文件」进入沉浸式阅览`
        : `${meta.label}${part.archive ? ' · 自动解压自附件包' : ''}`;
    const previewLabel = isPrimary ? '预览原文件' : '预览';
    const previewVariant = isPrimary ? 'lq-btn--prominent' : 'lq-btn--soft';
    const downloadLink = part.download_url
        ? `<a data-lq-component="button" class="lq-btn lq-btn--sm lq-btn--glass" href="${escapeHtml(part.download_url)}" download>下载</a>`
        : '';
    return `
        <li class="gw-file-card">
            <div class="gw-file-card__main">
                <span class="gw-ext-badge" data-ext-kind="${escapeHtml(meta.kind)}">${extBadge}</span>
                <div class="gw-file-card__copy">
                    <span class="gw-file-card__name">${escapeHtml(displayName)}</span>
                    <span class="gw-file-card__meta">${escapeHtml(metaDesc)}</span>
                </div>
            </div>
            <div class="gw-file-card__actions">
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm ${previewVariant}" data-open-viewer="${part._idx}">${previewLabel}</button>
                ${downloadLink}
            </div>
        </li>`;
}

function renderReader(doc) {
    state.readerDoc = doc;

    // Topbar semantic badges
    const badges = [];
    if (doc.category_name) {
        badges.push(lqChip({ label: String(doc.category_name), kind: 'tag', size: 'sm' }));
    }
    badges.push(lqChip({
        label: String(doc.openness_label || '本校可见'),
        kind: 'status',
        size: 'sm',
        tone: OPENNESS_TONES[String(doc.openness || 'school')] || 'neutral',
    }));
    const parseStatus = String(doc.parse_status || doc.parsed_status || 'done');
    if (parseStatus !== 'done') {
        badges.push(lqChip({
            label: PARSE_LABELS[parseStatus] || '解析中',
            kind: 'status',
            size: 'sm',
            tone: PARSE_TONES[parseStatus] || 'neutral',
        }));
    }
    refs.readerBadges?.replaceChildren(...badges);

    // Hero title
    refs.readerSn.textContent = doc.sn || '';
    refs.readerTitle.textContent = doc.title || '公文详情';
    const cleanParsedTitle = String(doc.parsed_title || '').trim();
    const cleanTitle = String(doc.title || '').trim();
    if (refs.readerSubtitle) {
        if (cleanParsedTitle && cleanParsedTitle !== cleanTitle) {
            refs.readerSubtitle.textContent = `正文标题：${cleanParsedTitle}`;
            refs.readerSubtitle.hidden = false;
        } else {
            refs.readerSubtitle.textContent = '';
            refs.readerSubtitle.hidden = true;
        }
    }

    // Structured 4-cell metadata grid
    const metaCards = [
        { label: '发文单位', value: doc.author || '-' },
        { label: '发送人', value: doc.sender_name || '-' },
        { label: '发布时间', value: formatDateTime(doc.publish_time) || '-' },
        {
            label: '归属与开放范围',
            value: `${doc.attribution_label || '本校'} · ${doc.openness_label || '本校可见'}`,
            actionHtml: `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--ghost" data-reader-edit-scope>调整</button>`,
        },
    ];
    refs.readerMeta.innerHTML = metaCards.map((item) => `
        <div class="gw-reader-meta-item">
            <span class="gw-reader-meta-label">${escapeHtml(item.label)}</span>
            <div class="gw-reader-meta-value">
                <span>${escapeHtml(item.value)}</span>
                ${item.actionHtml || ''}
            </div>
        </div>`).join('');

    // Partition files cleanly
    const grouped = classifyDocumentParts(doc.parts || []);
    state.allParts = grouped.allParts;
    state.primaryParts = grouped.primaryParts;
    state.attachParts = grouped.attachParts;
    state.viewableParts = grouped.viewableParts;

    if (refs.readerPackage) {
        const hasDownloadable = state.viewableParts.length > 0 || Boolean(doc.file_url || doc.attachment_url);
        refs.readerPackage.disabled = !hasDownloadable;
    }

    const sections = [];

    if (ACTIVE_PARSE_STATES.includes(parseStatus)) {
        sections.push('<div class="gw-reader-pending">该公文正在后台解析，可稍后在右上角「更多 → 重新解析」刷新内容；正文与附件原文件现在即可预览或下载。</div>');
    }

    // Follow hit context banner
    if (doc.follow_hit) {
        const matched = [...(doc.follow_hit.matched_keywords || []), ...(doc.follow_hit.matched_items || [])];
        const reasonParts = [
            matched.length ? `命中关注：${matched.join('、')}` : '命中你的公文关注设置',
            doc.follow_hit.ai_reason || '',
        ].filter(Boolean);
        sections.push(`<div class="gw-reader-follow-banner"><strong>★</strong><span>${escapeHtml(reasonParts.join(' — '))}</span></div>`);
    }

    // Editorial summary + keywords + sign-off card
    const summaryText = String(doc.parsed_summary || doc.summary || '').trim();
    const keywords = splitKeywords(doc.parsed_keywords || doc.keywords);
    const signature = String(doc.parsed_signature || '').trim();
    if (summaryText || keywords.length || signature) {
        const kwHtml = keywords.length
            ? `<div class="gw-reader-keywords" role="group" aria-label="关键词">${keywords.map((kw) =>
                `<button type="button" class="gw-reader-keyword-btn" data-search-keyword="${escapeHtml(kw)}" title="点击检索包含「${escapeHtml(kw)}」的公文"># ${escapeHtml(kw)}</button>`
            ).join('')}</div>`
            : '';
        const sigHtml = signature ? `<p class="gw-reader-signoff">落款：${escapeHtml(signature)}</p>` : '';
        sections.push(`
            <section class="gw-reader-section">
                <div class="gw-reader-section__head">
                    <h4 class="gw-reader-section__title">内容提要</h4>
                    ${keywords.length ? '<span class="gw-reader-section__hint">点击关键词快速检索同类公文</span>' : ''}
                </div>
                ${summaryText ? `<p class="gw-reader-summary">${escapeHtml(summaryText)}</p>` : ''}
                ${kwHtml}
                ${sigHtml}
            </section>`);
    }

    // Primary document files card (entry button only — NO embedded PDF iframe!)
    if (state.primaryParts.length) {
        sections.push(`
            <section class="gw-reader-section">
                <div class="gw-reader-section__head">
                    <h4 class="gw-reader-section__title">正文文件</h4>
                    <span class="gw-reader-section__hint">共 ${state.primaryParts.length} 份 · 不占详情版面，点击即看原文件</span>
                </div>
                <ul class="gw-file-list">
                    ${state.primaryParts.map((part) => fileCardHtml(part, doc, { isPrimary: true })).join('')}
                </ul>
            </section>`);
    } else if (doc.file_url) {
        sections.push(`
            <section class="gw-reader-section">
                <div class="gw-reader-section__head">
                    <h4 class="gw-reader-section__title">正文文件</h4>
                </div>
                <ul class="gw-file-list">
                    <li class="gw-file-card">
                        <div class="gw-file-card__main">
                            <span class="gw-ext-badge" data-ext-kind="pdf">原文</span>
                            <div class="gw-file-card__copy">
                                <span class="gw-file-card__name">${escapeHtml(doc.sn || doc.title || '公文')}（正文）</span>
                                <span class="gw-file-card__meta">原文件尚未完成在线解析，可直接下载或在新标签页查看</span>
                            </div>
                        </div>
                        <div class="gw-file-card__actions">
                            <a data-lq-component="button" class="lq-btn lq-btn--sm lq-btn--prominent" href="/api/manage/gongwen/documents/${doc.id}/file?which=primary&inline=1" target="_blank" rel="noopener">查看原文件</a>
                            <a data-lq-component="button" class="lq-btn lq-btn--sm lq-btn--glass" href="/api/manage/gongwen/documents/${doc.id}/file?which=primary" download>下载</a>
                        </div>
                    </li>
                </ul>
            </section>`);
    }

    // Inline HTML body notice (only when upstream actually provides HTML text)
    const contentHtml = String(doc.content_html || '').trim();
    if (contentHtml) {
        sections.push(`
            <section class="gw-reader-section">
                <div class="gw-reader-section__head">
                    <h4 class="gw-reader-section__title">通知正文说明</h4>
                </div>
                <div class="gw-reader-html lq-prose">${contentHtml}</div>
            </section>`);
    }

    // Attachments card (entry buttons only — opens unified Attachment Viewer!)
    if (state.attachParts.length) {
        const unpackedNote = grouped.hiddenArchives.length
            ? `共 ${state.attachParts.length} 个文件 · 已自动展开压缩包`
            : `共 ${state.attachParts.length} 个附件`;
        sections.push(`
            <section class="gw-reader-section">
                <div class="gw-reader-section__head">
                    <h4 class="gw-reader-section__title">附件材料</h4>
                    <span class="gw-reader-section__hint">${escapeHtml(unpackedNote)}</span>
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--soft" data-open-viewer="${state.attachParts[0]._idx}">打开附件阅览</button>
                </div>
                <ul class="gw-file-list">
                    ${state.attachParts.map((part) => fileCardHtml(part, doc, { isPrimary: false })).join('')}
                </ul>
            </section>`);
    }

    if (!sections.length) {
        sections.push('<div class="gw-reader-loading">该公文暂无可展示的摘要、正文或附件。</div>');
    }

    refs.readerBody.innerHTML = sections.join('');
    if (refs.readerScroll) refs.readerScroll.scrollTop = 0;
}

// ---------------- Unified 原文件与附件阅览工作台 ----------------

function colLetter(index) {
    let n = index + 1;
    let out = '';
    while (n > 0) {
        const rem = (n - 1) % 26;
        out = String.fromCharCode(65 + rem) + out;
        n = Math.floor((n - 1) / 26);
    }
    return out;
}

function tableRowsToTsv(rows) {
    return (rows || [])
        .map((row) => (row || []).map((cell) => {
            const text = String(cell?.text ?? cell ?? '').replace(/\r?\n/g, ' ').replace(/\t/g, ' ');
            const span = Math.max(1, Number(cell?.colspan || 1));
            return span > 1 ? [text, ...Array(span - 1).fill('')].join('\t') : text;
        }).join('\t'))
        .join('\n');
}

async function copyTextToClipboard(text, successMsg) {
    try {
        if (navigator.clipboard?.writeText) {
            await navigator.clipboard.writeText(text);
        } else {
            const ta = document.createElement('textarea');
            ta.value = text;
            ta.setAttribute('readonly', '');
            document.body.appendChild(ta);
            ta.select();
            document.execCommand('copy');
            ta.remove();
        }
        showMessage(successMsg || '已复制到剪贴板，可直接粘贴到 Excel / WPS。', 'success');
    } catch {
        showMessage('复制失败，请手动选中复制。', 'warning');
    }
}

// Client-side Markdown-table fallback parser (guarantees no raw `| --- |` pipes ever appear).
function parseMarkdownBlocksClient(text) {
    const raw = String(text || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
    const lines = raw.split('\n');
    const sepRe = /^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$/;
    const tblMarkerRe = /^\[表格\s*\d+\]$/;
    const splitRow = (line) => {
        let s = line.trim();
        if (s.startsWith('|')) s = s.slice(1);
        if (s.endsWith('|')) s = s.slice(0, -1);
        return s.split('|').map((c) => c.replace(/<br>/gi, '\n').replace(/\\\|/g, '|').trim());
    };
    const blocks = [];
    const headingRe = /^(#{1,6})\s+(.+?)\s*#*$/;
    const hrRe = /^(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,})$/;
    const ulRe = /^(?:[-*+•▪●])\s+(.+)$/;
    const olRe = /^(\d+)\.\s+(.+)$/;
    const quoteRe = /^>\s?(.*)$/;
    const fenceRe = /^```/;
    const boldLeadRe = /^\*\*[^*]+\*\*$|^__[^_]+__$/;
    const stripHeading = (rawText) => {
        let s = String(rawText || '').replace(/<br\s*\/?>/gi, ' ').trim();
        if (s.length >= 4 && ((s.startsWith('**') && s.endsWith('**') && !s.slice(2, -2).includes('**'))
            || (s.startsWith('__') && s.endsWith('__') && !s.slice(2, -2).includes('__')))) {
            s = s.slice(2, -2).trim();
        }
        return s;
    };
    const isBoundary = (idx) => {
        if (idx >= lines.length) return true;
        const s = lines[idx].trim();
        if (!s) return true;
        if (tblMarkerRe.test(s) || headingRe.test(s) || hrRe.test(s) || fenceRe.test(s)
            || quoteRe.test(s) || ulRe.test(s) || olRe.test(s) || boldLeadRe.test(s)) return true;
        return s.includes('|') && idx + 1 < lines.length && sepRe.test(lines[idx + 1]);
    };

    let tableCount = 0;
    let i = 0;
    while (i < lines.length) {
        const stripped = lines[i].trim();
        if (!stripped) { i += 1; continue; }
        if (tblMarkerRe.test(stripped)) {
            let j = i + 1;
            while (j < lines.length && !lines[j].trim()) j += 1;
            if (j + 1 < lines.length && lines[j].includes('|') && sepRe.test(lines[j + 1])) {
                i = j;
                continue;
            }
        }
        if (fenceRe.test(stripped)) {
            i += 1;
            const codeLines = [];
            while (i < lines.length && !fenceRe.test(lines[i].trim())) {
                codeLines.push(lines[i]);
                i += 1;
            }
            if (i < lines.length) i += 1;
            blocks.push({ type: 'code', text: codeLines.join('\n') });
            continue;
        }
        if (hrRe.test(stripped)) {
            blocks.push({ type: 'divider' });
            i += 1;
            continue;
        }
        if (stripped.includes('|') && i + 1 < lines.length && sepRe.test(lines[i + 1])) {
            const rawRows = [splitRow(lines[i])];
            i += 2;
            while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
                rawRows.push(splitRow(lines[i]));
                i += 1;
            }
            const maxCols = Math.max(...rawRows.map((r) => r.length), 0);
            if (maxCols > 0) {
                tableCount += 1;
                const rows = rawRows.map((row, rIdx) => {
                    const padded = [...row, ...Array(Math.max(0, maxCols - row.length)).fill('')].slice(0, maxCols);
                    if (rIdx === 0 && padded.some((c) => c === '') && padded.some((c) => c !== '')) {
                        const merged = [];
                        for (let c = 0; c < maxCols;) {
                            const val = padded[c];
                            let span = 1;
                            if (val) {
                                while (c + span < maxCols && padded[c + span] === '') span += 1;
                            }
                            merged.push({ text: val, header: true, ...(span > 1 ? { colspan: span, align: 'center' } : {}) });
                            c += span;
                        }
                        return merged;
                    }
                    return padded.map((val) => ({ text: val, ...(rIdx === 0 ? { header: true } : {}) }));
                });
                blocks.push({ type: 'table', index: tableCount, row_count: rows.length, col_count: maxCols, rows });
            }
            continue;
        }
        const headingMatch = stripped.match(headingRe);
        if (headingMatch) {
            blocks.push({ type: 'heading', level: headingMatch[1].length, text: stripHeading(headingMatch[2]) });
            i += 1;
            continue;
        }
        const quoteMatch = stripped.match(quoteRe);
        if (quoteMatch) {
            const qLines = [quoteMatch[1].trim()];
            i += 1;
            while (i < lines.length) {
                const m = lines[i].trim().match(quoteRe);
                if (!m) break;
                qLines.push(m[1].trim());
                i += 1;
            }
            blocks.push({ type: 'quote', text: qLines.join('\n') });
            continue;
        }
        const ulMatch = stripped.match(ulRe);
        if (ulMatch) {
            const items = [ulMatch[1].trim()];
            i += 1;
            while (i < lines.length) {
                const m = lines[i].trim().match(ulRe);
                if (!m) break;
                items.push(m[1].trim());
                i += 1;
            }
            blocks.push({ type: 'list', ordered: false, items });
            continue;
        }
        const olMatch = stripped.match(olRe);
        if (olMatch) {
            const startNum = Number(olMatch[1]) || 1;
            const items = [olMatch[2].trim()];
            i += 1;
            while (i < lines.length) {
                const m = lines[i].trim().match(olRe);
                if (!m) break;
                items.push(m[2].trim());
                i += 1;
            }
            blocks.push({ type: 'list', ordered: true, start: startNum, items });
            continue;
        }
        if (boldLeadRe.test(stripped)) {
            blocks.push({ type: 'paragraph', text: stripped, bold_lead: true });
            i += 1;
            continue;
        }
        const para = [stripped];
        i += 1;
        while (i < lines.length && !isBoundary(i)) {
            para.push(lines[i].trim());
            i += 1;
        }
        blocks.push({ type: 'paragraph', text: para.join('\n') });
    }
    return { kind: 'document', source_format: 'markdown', blocks, table_count: tableCount, warnings: [] };
}

function renderInlineMarkdown(raw) {
    const normalized = String(raw || '').replace(/<br\s*\/?>/gi, '\n');
    const codeTokens = [];
    let html = escapeHtml(normalized);
    // Protect inline code spans first so asterisks inside code are never formatted.
    html = html.replace(/`([^`\n]+)`/g, (_, code) => {
        const idx = codeTokens.push(`<code class="gw-doc-inline-code">${code}</code>`) - 1;
        return `\u0000CODE${idx}\u0000`;
    });
    html = html.replace(/\*\*([^*\n]+?)\*\*/g, '<strong>$1</strong>');
    html = html.replace(/__([^_\n]+?)__/g, '<strong>$1</strong>');
    html = html.replace(/~~([^~\n]+?)~~/g, '<del>$1</del>');
    html = html.replace(/(^|[\s(（【「『])\*([^\s*][^*\n]*?[^\s*]|[^\s*])\*(?=$|[\s.,;:!?，。；：！？)）】」』])/g, '$1<em>$2</em>');
    html = html.replace(/\u0000CODE(\d+)\u0000/g, (_, idx) => codeTokens[Number(idx)] || '');
    return html.replace(/\n/g, '<br>');
}

function buildFallbackPreviewFromPart(part) {
    if (part.kind === 'pdf') {
        const parsed = part.text ? parseMarkdownBlocksClient(part.text) : { blocks: [], table_count: 0 };
        return { kind: 'pdf', source_format: 'markdown', view_url: part.view_url, blocks: parsed.blocks, table_count: parsed.table_count, warnings: part.warnings || [] };
    }
    if (part.kind === 'image') {
        return { kind: 'image', view_url: part.view_url, warnings: part.warnings || [] };
    }
    if (part.kind === 'table' && Array.isArray(part.tables) && part.tables.length) {
        const sheets = part.tables.map((t, idx) => {
            const rawRows = t.rows || [];
            const width = Math.max(...rawRows.map((r) => r.length), 0);
            return {
                sheet: t.sheet || `工作表 ${idx + 1}`,
                row_count: rawRows.length,
                col_count: width,
                col_widths: [],
                rows: rawRows.map((r, rIdx) => r.map((v) => ({ text: String(v ?? ''), ...(rIdx === 0 ? { bold: true } : {}) }))),
            };
        });
        return { kind: 'spreadsheet', sheets, sheet_count: sheets.length, warnings: part.warnings || [] };
    }
    if (part.kind === 'archive') {
        return { kind: 'archive', text: part.text || '', note: part.note || '', warnings: part.warnings || [] };
    }
    if (part.text && part.text.trim()) {
        return { ...parseMarkdownBlocksClient(part.text), warnings: part.warnings || [] };
    }
    return { kind: 'unsupported', warnings: part.warnings || [] };
}

function renderRichTableBlock(block, blockIdx, { isMarkdown = false } = {}) {
    const colWidths = Array.isArray(block.col_widths) ? block.col_widths : [];
    const colgroup = colWidths.length
        ? `<colgroup>${colWidths.map((w) => `<col style="--gw-col-w:${Number(w)}%" width="${Number(w)}%">`).join('')}</colgroup>`
        : '';
    const rowsHtml = (block.rows || []).map((row) => {
        const cellsHtml = (row || []).map((cell) => {
            const tag = cell.header ? 'th' : 'td';
            const classes = [];
            if (cell.shaded) classes.push('is-shaded');
            if (cell.bold) classes.push('is-bold');
            if (cell.numeric) classes.push('is-numeric');
            if (cell.align === 'center') classes.push('gw-align-center');
            else if (cell.align === 'right') classes.push('gw-align-right');
            if (!cell.text) classes.push('is-empty-slot');
            const attrs = [
                cell.colspan > 1 ? `colspan="${Number(cell.colspan)}"` : '',
                cell.rowspan > 1 ? `rowspan="${Number(cell.rowspan)}"` : '',
                classes.length ? `class="${classes.join(' ')}"` : '',
            ].filter(Boolean).join(' ');
            const cellBody = isMarkdown ? renderInlineMarkdown(cell.text || '') : escapeHtml(cell.text || '');
            return `<${tag}${attrs ? ' ' + attrs : ''}>${cellBody}</${tag}>`;
        }).join('');
        return `<tr>${cellsHtml}</tr>`;
    }).join('');
    const metaText = `表格 ${block.index || (blockIdx + 1)} · ${block.row_count || (block.rows || []).length} 行 × ${block.col_count || 0} 列${block.truncated ? '（已截断展示）' : ''}`;
    return `
        <div class="gw-doc-table-card">
            <div class="gw-doc-table-bar">
                <span>${escapeHtml(metaText)}</span>
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--ghost" data-copy-doc-table="${blockIdx}">复制表格</button>
            </div>
            <div class="gw-doc-table-scroll">
                <table class="gw-rich-table">${colgroup}<tbody>${rowsHtml}</tbody></table>
            </div>
        </div>`;
}

function renderDocumentBlocksView(preview) {
    const blocks = preview.blocks || [];
    if (!blocks.length) {
        return '<div class="gw-reader-loading">该文档暂无可展示的结构化内容，请尝试切换「原版版式」或点击右上角「下载」查看。</div>';
    }
    const isMarkdown = preview.source_format === 'markdown' || preview.kind === 'pdf';
    const formatText = (val) => (isMarkdown ? renderInlineMarkdown(val) : escapeHtml(val || ''));
    const inner = blocks.map((block, idx) => {
        if (block.type === 'table') return renderRichTableBlock(block, idx, { isMarkdown });
        if (block.type === 'divider') return '<hr class="gw-doc-divider">';
        if (block.type === 'code') {
            return `<pre class="gw-doc-code"><code>${escapeHtml(block.text || '')}</code></pre>`;
        }
        if (block.type === 'quote') {
            return `<blockquote class="gw-doc-quote">${formatText(block.text || '')}</blockquote>`;
        }
        if (block.type === 'list') {
            const tag = block.ordered ? 'ol' : 'ul';
            const startAttr = block.ordered && Number(block.start) > 1 ? ` start="${Number(block.start)}"` : '';
            const itemsHtml = (block.items || []).map((item) => `<li>${formatText(item)}</li>`).join('');
            return `<${tag} class="gw-doc-list"${startAttr}>${itemsHtml}</${tag}>`;
        }
        const alignCls = block.align ? ` gw-align-${escapeHtml(block.align)}` : '';
        if (block.type === 'heading') {
            const lvl = Math.min(6, Math.max(1, Number(block.level || 2)));
            return `<h4 class="gw-doc-heading gw-doc-heading--${lvl}${alignCls}">${formatText(block.text || '')}</h4>`;
        }
        const cls = [
            'gw-doc-para',
            block.bold ? 'is-bold' : '',
            block.bold_lead ? 'is-lead' : '',
            block.indent ? 'is-indent' : '',
            alignCls.trim(),
        ].filter(Boolean).join(' ');
        return `<p class="${cls}">${formatText(block.text || '')}</p>`;
    }).join('');
    return `<article class="gw-doc-paper">${inner}</article>`;
}

function renderSpreadsheetView(preview) {
    const sheets = preview.sheets || [];
    if (!sheets.length) {
        return '<div class="gw-reader-loading">该电子表格没有检测到非空单元格，请点击右上角「下载」查看原文件。</div>';
    }
    const activeIdx = Math.min(Math.max(state.viewerSheetIdx, 0), sheets.length - 1);
    state.viewerSheetIdx = activeIdx;
    const sheet = sheets[activeIdx];
    const q = state.viewerSheetSearch.trim().toLowerCase();
    let matchCount = 0;

    const tabsHtml = sheets.map((s, idx) => `
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm ${idx === activeIdx ? 'lq-btn--soft' : 'lq-btn--ghost'}" role="tab" aria-selected="${idx === activeIdx ? 'true' : 'false'}" data-sheet-tab="${idx}">
            ${escapeHtml(s.sheet || `工作表 ${idx + 1}`)}
        </button>`).join('');

    const colCount = Math.max(1, Number(sheet.col_count || 0));
    const headCells = [`<th class="gw-sheet-corner" scope="col">#</th>`];
    for (let c = 0; c < colCount; c += 1) {
        headCells.push(`<th scope="col">${colLetter(c)}</th>`);
    }

    const bodyRows = (sheet.rows || []).map((row, rIdx) => {
        const cells = [`<th class="gw-sheet-rownum" scope="row">${rIdx + 1}</th>`];
        for (const cell of (row || [])) {
            const text = String(cell?.text ?? '');
            const matched = Boolean(q && text.toLowerCase().includes(q));
            if (matched) matchCount += 1;
            const classes = [];
            if (cell?.shaded) classes.push('is-shaded');
            if (cell?.bold) classes.push('is-bold');
            if (cell?.numeric) classes.push('is-numeric');
            if (cell?.align === 'center') classes.push('gw-align-center');
            else if (cell?.align === 'right') classes.push('gw-align-right');
            if (matched) classes.push('is-match');
            const attrs = [
                cell?.colspan > 1 ? `colspan="${Number(cell.colspan)}"` : '',
                cell?.rowspan > 1 ? `rowspan="${Number(cell.rowspan)}"` : '',
                classes.length ? `class="${classes.join(' ')}"` : '',
            ].filter(Boolean).join(' ');
            cells.push(`<td${attrs ? ' ' + attrs : ''}>${escapeHtml(text)}</td>`);
        }
        return `<tr>${cells.join('')}</tr>`;
    }).join('');

    const matchText = q
        ? (matchCount > 0 ? `匹配 ${matchCount} 处` : '无匹配内容')
        : `${sheet.row_count || (sheet.rows || []).length} 行 × ${colCount} 列${sheet.truncated ? '（已截断）' : ''}`;

    return `
        <div class="gw-sheet-shell">
            <div class="gw-sheet-toolbar">
                <div class="gw-sheet-tabs" role="tablist" aria-label="工作表切换">${tabsHtml}</div>
                <div class="gw-sheet-tools">
                    <div class="lq-search gw-sheet-search">
                        <input data-lq-component="input" class="lq-input" type="search" id="gw-sheet-search-input" value="${escapeHtml(state.viewerSheetSearch)}" placeholder="在当前工作表检索…" aria-label="检索工作表内容">
                    </div>
                    <span class="gw-sheet-match-count" id="gw-sheet-match-count">${escapeHtml(matchText)}</span>
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass" data-sheet-density aria-pressed="${state.viewerSheetCompact ? 'true' : 'false'}">${state.viewerSheetCompact ? '舒适间距' : '紧凑模式'}</button>
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass" data-copy-sheet>复制当前表</button>
                </div>
            </div>
            <div class="gw-sheet-grid-wrap">
                <table class="gw-sheet-table${state.viewerSheetCompact ? ' is-compact' : ''}">
                    <thead><tr>${headCells.join('')}</tr></thead>
                    <tbody>${bodyRows}</tbody>
                </table>
            </div>
        </div>`;
}

function renderViewerBanners(preview, part) {
    const out = [];
    if (part?.note) {
        out.push(`<div class="gw-viewer-banner gw-viewer-banner--info">${escapeHtml(part.note)}</div>`);
    }
    const warnings = [...new Set([...(preview?.warnings || []), ...(part?.warnings || [])])].filter(Boolean);
    if (warnings.length) {
        out.push(`<div class="gw-viewer-banner gw-viewer-banner--warn">${escapeHtml(warnings.join('；'))}</div>`);
    }
    return out.join('');
}

function renderViewerModeControls(preview) {
    if (!refs.viewerModes) return;
    const buttons = [];
    if (preview.kind === 'document' || preview.kind === 'spreadsheet') {
        if (preview.can_render_pdf && preview.pdf_url) {
            buttons.push({ id: 'structured', label: '结构化预览' });
            buttons.push({ id: 'native-pdf', label: '原版版式' });
        }
    } else if (preview.kind === 'pdf' && (preview.blocks || []).length) {
        buttons.push({ id: 'structured', label: 'PDF 原文件' });
        buttons.push({ id: 'extracted-text', label: '提取文本' });
    }
    if (!buttons.length) {
        refs.viewerModes.hidden = true;
        refs.viewerModes.replaceChildren();
        return;
    }
    refs.viewerModes.innerHTML = buttons.map((btn) => `
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm ${state.viewerMode === btn.id ? 'lq-btn--soft' : 'lq-btn--ghost'}" data-viewer-mode="${btn.id}" aria-pressed="${state.viewerMode === btn.id ? 'true' : 'false'}">${btn.label}</button>
    `).join('');
    refs.viewerModes.hidden = false;
}

function renderViewerStage(part, preview) {
    if (!refs.viewerStage) return;
    const isPdfCanvas = (preview.kind === 'pdf' && state.viewerMode !== 'extracted-text')
        || (state.viewerMode === 'native-pdf' && preview.pdf_url);
    refs.viewerStage.classList.toggle('is-pdf-mode', Boolean(isPdfCanvas));
    renderViewerModeControls(preview);

    // Header context badge
    const badgeNodes = [];
    if (preview.kind === 'document' && preview.table_count > 0) {
        badgeNodes.push(lqChip({ label: `含 ${preview.table_count} 个表格`, kind: 'status', tone: 'info', size: 'sm' }));
    } else if (preview.kind === 'spreadsheet' && preview.sheet_count > 0) {
        badgeNodes.push(lqChip({ label: `${preview.sheet_count} 个工作表`, kind: 'status', tone: 'success', size: 'sm' }));
    }
    refs.viewerBadgeHost?.replaceChildren(...badgeNodes);

    const banners = renderViewerBanners(preview, part);

    if (state.viewerMode === 'native-pdf' && preview.pdf_url) {
        refs.viewerStage.innerHTML = `${banners}<iframe class="gw-viewer-iframe" src="${escapeHtml(preview.pdf_url)}" title="${escapeHtml(friendlyPartName(part, state.readerDoc))}"></iframe>`;
        return;
    }
    if (preview.kind === 'pdf') {
        if (state.viewerMode === 'extracted-text') {
            refs.viewerStage.innerHTML = `${banners}${renderDocumentBlocksView(preview)}`;
        } else {
            refs.viewerStage.innerHTML = `${banners}<iframe class="gw-viewer-iframe" src="${escapeHtml(preview.view_url || part.view_url || '')}" title="${escapeHtml(friendlyPartName(part, state.readerDoc))}"></iframe>`;
        }
        return;
    }
    if (preview.kind === 'document') {
        refs.viewerStage.innerHTML = `${banners}${renderDocumentBlocksView(preview)}`;
        return;
    }
    if (preview.kind === 'spreadsheet') {
        refs.viewerStage.innerHTML = `${banners}${renderSpreadsheetView(preview)}`;
        return;
    }
    if (preview.kind === 'image') {
        const pct = Math.round(state.viewerImgZoom * 100);
        refs.viewerStage.innerHTML = `
            ${banners}
            <div class="gw-viewer-image-stage">
                <div class="gw-viewer-image-tools">
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--ghost" data-img-zoom="-0.25">缩小</button>
                    <span class="gw-sheet-match-count">${pct}%</span>
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--ghost" data-img-zoom="0.25">放大</button>
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--ghost" data-img-zoom="reset">重置</button>
                </div>
                <div class="gw-viewer-image-frame">
                    <img class="gw-viewer-img" id="gw-viewer-img" src="${escapeHtml(preview.view_url || part.view_url || '')}" alt="${escapeHtml(friendlyPartName(part, state.readerDoc))}">
                </div>
            </div>`;
        const img = document.getElementById('gw-viewer-img');
        if (img && state.viewerImgZoom !== 1) {
            img.style.transform = `scale(${state.viewerImgZoom})`;
        }
        return;
    }
    if (preview.kind === 'archive') {
        const content = preview.text
            ? `<article class="gw-doc-paper"><p class="gw-doc-para">${escapeHtml(preview.text)}</p></article>`
            : '<div class="gw-reader-loading">压缩包暂未展开，请点击右上角「下载」查看或返回详情页重新解析。</div>';
        refs.viewerStage.innerHTML = `${banners}${content}`;
        return;
    }
    refs.viewerStage.innerHTML = `${banners}<div class="gw-reader-loading">该格式暂不支持在线预览，请点击右上角「下载」在本地打开。</div>`;
}

function renderViewerRail() {
    if (!refs.viewerRail) return;
    const doc = state.readerDoc;
    const renderItem = (part) => {
        const name = friendlyPartName(part, doc);
        const meta = extCategory(part.ext);
        const active = part._idx === state.viewerPartIdx;
        return `
            <button data-lq-component="button" data-lq-shape="surface" type="button"
                class="lq-btn lq-btn--glass lq-domain-choice gw-viewer-rail__item"
                data-viewer-part="${part._idx}"
                aria-current="${active ? 'true' : 'false'}"
                title="${escapeHtml(name)}">
                <span class="gw-ext-badge" data-ext-kind="${escapeHtml(meta.kind)}">${escapeHtml((part.ext || 'FILE').toUpperCase())}</span>
                <span class="gw-viewer-rail__item-copy">
                    <span class="gw-viewer-rail__item-name">${escapeHtml(name)}</span>
                    <span class="gw-viewer-rail__item-meta">${escapeHtml(meta.label)}</span>
                </span>
            </button>`;
    };

    const groups = [];
    if (state.primaryParts.length) {
        groups.push(`
            <div class="gw-viewer-rail__group">
                <p class="gw-viewer-rail__heading">正文文件</p>
                ${state.primaryParts.map(renderItem).join('')}
            </div>`);
    }
    if (state.attachParts.length) {
        groups.push(`
            <div class="gw-viewer-rail__group">
                <p class="gw-viewer-rail__heading">附件列表（${state.attachParts.length}）</p>
                ${state.attachParts.map(renderItem).join('')}
            </div>`);
    }
    refs.viewerRail.innerHTML = groups.join('');
}

function syncViewerLayoutClasses() {
    const multiFile = state.viewableParts.length > 1;
    const showRail = multiFile && state.viewerRailOpen;
    refs.viewerRailToggle.hidden = !multiFile;
    refs.viewerRailToggle.setAttribute('aria-expanded', showRail ? 'true' : 'false');
    refs.viewerWorkspace?.classList.toggle('is-rail-collapsed', !showRail);
    refs.viewerWorkspace?.classList.toggle('is-editor-open', state.viewerEditorOpen);
    if (refs.viewerEditor) refs.viewerEditor.hidden = !state.viewerEditorOpen;
    refs.viewerEditorToggle?.setAttribute('aria-pressed', state.viewerEditorOpen ? 'true' : 'false');
}

let viewerGeneration = 0;

async function selectViewerPart(partIdx) {
    const part = state.allParts.find((p) => p._idx === partIdx);
    if (!part) return;
    const gen = ++viewerGeneration;
    state.viewerPartIdx = partIdx;
    state.viewerMode = 'structured';
    state.viewerSheetIdx = 0;
    state.viewerSheetSearch = '';
    state.viewerImgZoom = 1;

    const doc = state.readerDoc;
    const name = friendlyPartName(part, doc);
    const meta = extCategory(part.ext);
    if (refs.viewerFilename) refs.viewerFilename.textContent = name;
    if (refs.viewerExt) {
        const cleanExt = String(part.ext || '').replace(/^\.+/, '').toUpperCase();
        refs.viewerExt.textContent = cleanExt || 'FILE';
        refs.viewerExt.dataset.extKind = meta.kind;
        refs.viewerExt.hidden = false;
    }
    if (refs.viewerDownload) {
        if (part.download_url) {
            refs.viewerDownload.href = part.download_url;
            refs.viewerDownload.hidden = false;
        } else {
            refs.viewerDownload.hidden = true;
        }
    }
    const editable = part.kind !== 'image';
    if (refs.viewerEditorToggle) refs.viewerEditorToggle.hidden = !editable;
    if (!editable) state.viewerEditorOpen = false;
    if (refs.viewerEditorText) refs.viewerEditorText.value = part.text || '';

    renderViewerRail();
    syncViewerLayoutClasses();

    const cacheKey = `${state.readerId}:${partIdx}`;
    if (state.previewCache.has(cacheKey)) {
        renderViewerStage(part, state.previewCache.get(cacheKey));
        return;
    }

    if (refs.viewerStage) {
        refs.viewerStage.classList.remove('is-pdf-mode');
        refs.viewerStage.innerHTML = '<div class="gw-reader-loading">正在解析文档与表格结构…</div>';
    }
    try {
        const res = await apiFetch(`/api/manage/gongwen/documents/${state.readerId}/parts/${partIdx}/preview`);
        if (gen !== viewerGeneration) return;
        const preview = res.preview || buildFallbackPreviewFromPart(part);
        state.previewCache.set(cacheKey, preview);
        renderViewerStage(part, preview);
    } catch {
        if (gen !== viewerGeneration) return;
        const fallback = buildFallbackPreviewFromPart(part);
        state.previewCache.set(cacheKey, fallback);
        renderViewerStage(part, fallback);
    }
}

function openViewerModal(partIdx) {
    if (!refs.viewerModal || !state.viewableParts.length) return;
    const target = state.allParts.find((p) => p._idx === partIdx) || state.viewableParts[0];
    if (!target) return;
    state.viewerRailOpen = state.viewableParts.length > 1;
    state.viewerEditorOpen = false;
    rememberOverlayTrigger(refs.viewerModal);
    viewerModal.open({ trigger: takeOverlayTrigger(refs.viewerModal) });
    selectViewerPart(target._idx);
}

function closeViewerModal() {
    return viewerModal.close();
}

async function saveViewerText() {
    const index = state.viewerPartIdx;
    const part = state.allParts.find((p) => p._idx === index);
    if (part == null || !state.readerId) return;
    setBusy(refs.viewerSave, true, '保存中');
    try {
        const textVal = refs.viewerEditorText.value;
        const result = await apiFetch(`/api/manage/gongwen/documents/${state.readerId}/parts/${index}/text`, {
            method: 'POST',
            body: { text: textVal },
        });
        part.text = textVal;
        part.edited = true;
        state.previewCache.delete(`${state.readerId}:${index}`);
        showMessage(result.message || '解析文本已保存。', 'success');
    } catch (error) {
        showMessage(error.message || '保存失败。', 'error');
    } finally {
        setBusy(refs.viewerSave, false);
    }
}

// ---------------- Overlay lifecycle (LQ.layer via createDomainModal) ----------------

const overlayTriggers = new Map();
let readerGeneration = 0;

const readerModal = createDomainModal(refs.reader, {
    type: 'drawer',
    surface: refs.reader?.querySelector('.gw-reader-panel'),
    onCloseRequested: () => { readerGeneration += 1; },
    onClose: () => {
        state.readerId = null;
        state.readerDoc = null;
        state.allParts = [];
        state.primaryParts = [];
        state.attachParts = [];
        state.viewableParts = [];
        state.previewCache.clear();
    },
});
const viewerModal = createDomainModal(refs.viewerModal, {
    type: 'viewer',
    surface: refs.viewerModal?.querySelector('.gw-viewer-panel'),
    onClose: () => {
        viewerGeneration += 1;
        state.viewerPartIdx = null;
        state.viewerEditorOpen = false;
    },
});
const followModal = createDomainModal(refs.followModal, {
    surface: refs.followModal?.querySelector('.gw-follow-modal'),
});
const scopeModal = createDomainModal(refs.scopeModal, {
    surface: refs.scopeModal?.querySelector('.gw-scope-modal'),
    onClose: () => { state.editingId = null; },
});

function rememberOverlayTrigger(overlay) {
    if (!overlay || !overlay.hidden) return;
    const active = document.activeElement;
    overlayTriggers.set(overlay, active instanceof HTMLElement && active !== document.body ? active : null);
}

function takeOverlayTrigger(overlay) {
    const trigger = overlayTriggers.get(overlay);
    overlayTriggers.delete(overlay);
    return trigger;
}

async function openReader(id, refresh = false, { autoPreview = null } = {}) {
    const generation = ++readerGeneration;
    state.readerId = id;
    state.readerDoc = null;
    state.allParts = [];
    state.primaryParts = [];
    state.attachParts = [];
    state.viewableParts = [];
    state.previewCache.clear();
    closeViewerModal();
    rememberOverlayTrigger(refs.reader);
    readerModal.open({ trigger: takeOverlayTrigger(refs.reader) });
    refs.readerBadges?.replaceChildren();
    refs.readerSn.textContent = '';
    refs.readerTitle.textContent = '公文详情';
    if (refs.readerSubtitle) refs.readerSubtitle.hidden = true;
    refs.readerMeta.innerHTML = '';
    refs.readerBody.innerHTML = '<div class="gw-reader-loading">正在读取公文详情…</div>';
    try {
        const result = await apiFetch(`/api/manage/gongwen/documents/${id}/reader${refresh ? '?refresh=1' : ''}`);
        if (generation !== readerGeneration) return;
        renderReader(result.document);
        if (autoPreview === 'primary' && state.primaryParts.length) {
            openViewerModal(state.primaryParts[0]._idx);
        } else if (autoPreview === 'attachment' && state.attachParts.length) {
            openViewerModal(state.attachParts[0]._idx);
        }
    } catch (error) {
        if (generation === readerGeneration) {
            refs.readerBody.innerHTML = `<div class="gw-reader-loading">${escapeHtml(error.message || '读取公文失败。')}</div>`;
        }
    }
}

function closeReader() {
    return readerModal.close();
}

// ---------------- 关注设置 ----------------

function followItemRowHtml(value = '') {
    return `
        <div class="gw-follow-item-row">
            <input data-lq-component="input" class="lq-input" type="text" value="${escapeHtml(value)}" maxlength="60" placeholder="如：师范专业认证 / 教学比赛 / 实验室安全">
            <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass" data-follow-remove-item aria-label="删除该关注项">&times;</button>
        </div>`;
}

function addFollowItemRow(value = '') {
    if (!refs.followItems) return;
    refs.followItems.insertAdjacentHTML('beforeend', followItemRowHtml(value));
    if (!value) {
        const inputs = refs.followItems.querySelectorAll('input');
        inputs[inputs.length - 1]?.focus();
    }
}

function renderFollowKeywordTags() {
    if (!refs.followTags) return;
    refs.followTags.querySelectorAll('.gw-follow-tag').forEach((el) => el.remove());
    (state.followAutoKeywords || []).forEach((keyword) => {
        refs.followKeywordInput.insertAdjacentHTML('beforebegin', `
            <span class="gw-follow-tag gw-follow-tag--auto" title="系统自动关注你的姓名，无需配置、不可删除">${escapeHtml(keyword)} <small>自动</small></span>`);
    });
    state.followKeywords.forEach((keyword, index) => {
        refs.followKeywordInput.insertAdjacentHTML('beforebegin', `
            <span class="gw-follow-tag">${escapeHtml(keyword)}
                <button type="button" data-follow-remove-keyword="${index}" aria-label="删除关键字 ${escapeHtml(keyword)}">&times;</button>
            </span>`);
    });
}

function addFollowKeyword(raw) {
    const keyword = String(raw || '').trim();
    if (!keyword) return;
    if (state.followKeywords.some((k) => k.toLowerCase() === keyword.toLowerCase())) return;
    if (state.followKeywords.length >= 30) {
        showMessage('关注关键字最多 30 个。', 'warning');
        return;
    }
    state.followKeywords = [...state.followKeywords, keyword];
    renderFollowKeywordTags();
}

async function openFollowModal() {
    if (!refs.followModal) return;
    rememberOverlayTrigger(refs.followModal);
    try {
        const result = await apiFetch('/api/manage/gongwen/follow-settings');
        const settings = result.settings || {};
        refs.followItems.innerHTML = '';
        (settings.items || []).forEach((item) => addFollowItemRow(item));
        if (!(settings.items || []).length) addFollowItemRow('');
        state.followKeywords = [...(settings.keywords || [])];
        state.followAutoKeywords = [...(settings.auto_keywords || [])];
        renderFollowKeywordTags();
        refs.followKeywordInput.value = '';
        followModal.open({ trigger: takeOverlayTrigger(refs.followModal) });
    } catch (error) {
        showMessage(error.message || '读取关注设置失败。', 'error');
    }
}

function closeFollowModal() {
    return followModal.close();
}

async function saveFollowSettings() {
    addFollowKeyword(refs.followKeywordInput?.value);
    if (refs.followKeywordInput) refs.followKeywordInput.value = '';
    const items = Array.from(refs.followItems?.querySelectorAll('input') || [])
        .map((input) => input.value.trim())
        .filter(Boolean);
    setBusy(refs.followSave, true, '保存中');
    try {
        const result = await apiFetch('/api/manage/gongwen/follow-settings', {
            method: 'POST',
            body: { items, keywords: state.followKeywords },
        });
        closeFollowModal();
        showMessage(result.message || '关注设置已保存。', 'success');
    } catch (error) {
        showMessage(error.message || '保存关注设置失败。', 'error');
    } finally {
        setBusy(refs.followSave, false);
    }
}

async function rescanFollowMatches() {
    setBusy(refs.followRescan, true, '提交中');
    try {
        const result = await apiFetch('/api/manage/gongwen/follow-rescan', { method: 'POST' });
        showMessage(result.message || '已开始重新发现，完成后将通过站内信提醒。', 'success');
    } catch (error) {
        showMessage(error.message || '重新发现启动失败。', 'error');
    } finally {
        setBusy(refs.followRescan, false);
    }
}

// ---------------- 归属 / 开放范围 editor ----------------

async function ensureScopeOptions() {
    if (state.scopeOptions) return state.scopeOptions;
    state.scopeOptions = await apiFetch('/api/manage/gongwen/scope-options');
    return state.scopeOptions;
}

function fillOpennessOptions(level, selected) {
    const options = (state.scopeOptions?.openness_by_level?.[level]) || [];
    refs.scopeOpenness.innerHTML = options
        .map((opt) => `<option value="${escapeHtml(opt.value)}"${opt.value === selected ? ' selected' : ''}>${escapeHtml(opt.label)}</option>`)
        .join('');
    if (!options.some((opt) => opt.value === selected) && options.length) {
        refs.scopeOpenness.value = options[0].value;
    }
    refs.scopeOpenness.dispatchEvent(new Event('input', { bubbles: true }));
}

function applyLevelVisibility(level) {
    refs.scopeCollegeGroup.hidden = level === 'school';
    refs.scopeDepartmentGroup.hidden = level !== 'department';
}

async function openScopeEditor(doc) {
    try {
        await ensureScopeOptions();
    } catch (error) {
        showMessage(error.message || '读取归属选项失败。', 'error');
        return;
    }
    state.editingId = doc.id;
    const teacherOrg = state.scopeOptions?.teacher_org || {};
    refs.scopeSubtitle.textContent = doc.title || '';
    const level = doc.attr_level || 'school';
    setSelectValue(refs.scopeLevel, level);
    refs.scopeCollege.value = doc.attr_college || teacherOrg.college || '';
    refs.scopeDepartment.value = doc.attr_department || teacherOrg.department || '';
    applyLevelVisibility(level);
    fillOpennessOptions(level, doc.openness || 'school');
    rememberOverlayTrigger(refs.scopeModal);
    scopeModal.open({ trigger: takeOverlayTrigger(refs.scopeModal) });
}

function closeScopeEditor() {
    return scopeModal.close();
}

async function saveScope() {
    if (!state.editingId) return;
    const level = refs.scopeLevel.value;
    const college = refs.scopeCollege.value.trim();
    const department = refs.scopeDepartment.value.trim();
    if ((level === 'college' || level === 'department') && !college) {
        showMessage('请填写归属学院。', 'warning');
        return;
    }
    if (level === 'department' && !department) {
        showMessage('请填写归属系部。', 'warning');
        return;
    }
    const payload = {
        college: level === 'school' ? '' : college,
        department: level === 'department' ? department : '',
        openness: refs.scopeOpenness.value,
    };
    setBusy(refs.scopeSave, true, '保存中');
    try {
        const result = await apiFetch(`/api/manage/gongwen/documents/${state.editingId}/scope`, { method: 'POST', body: payload });
        const updated = result.document;
        const idx = state.documents.findIndex((d) => String(d.id) === String(state.editingId));
        if (idx >= 0 && updated) {
            state.documents[idx] = { ...state.documents[idx], ...updated };
        }
        if (state.readerDoc && String(state.readerDoc.id) === String(state.editingId) && updated) {
            state.readerDoc = { ...state.readerDoc, ...updated };
            renderReader(state.readerDoc);
        }
        render();
        closeScopeEditor();
        showMessage(result.message || '已更新归属与开放范围。', 'success');
    } catch (error) {
        showMessage(error.message || '更新失败。', 'error');
    } finally {
        setBusy(refs.scopeSave, false);
    }
}

// ---------------- Wiring ----------------

// Page-head 二层菜单
if (refs.pageMoreBtn && refs.pageMoreMenu) {
    bindMenu(refs.pageMoreBtn, refs.pageMoreMenu, {
        onAction: (actionId) => {
            if (actionId === 'follow') openFollowModal();
            else if (actionId === 'refresh') reload();
        },
    });
}

// Reader-drawer 二层菜单
if (refs.readerMoreBtn && refs.readerMoreMenu) {
    bindMenu(refs.readerMoreBtn, refs.readerMoreMenu, {
        onAction: (actionId) => {
            if (actionId === 'reparse' && state.readerId) {
                openReader(state.readerId, true);
            } else if (actionId === 'scope' && state.readerDoc) {
                openScopeEditor(state.readerDoc);
            }
        },
    });
}

// KPI quick cards
refs.kpiAll?.addEventListener('click', () => {
    state.unread = false;
    state.follow = false;
    syncFilterControlsUI();
    applyFilters();
});
refs.kpiUnread?.addEventListener('click', () => {
    state.unread = !state.unread;
    syncFilterControlsUI();
    applyFilters();
});
refs.kpiFollow?.addEventListener('click', () => {
    state.follow = !state.follow;
    syncFilterControlsUI();
    applyFilters();
});
refs.kpiCats?.addEventListener('click', (event) => {
    const btn = event.target.closest('[data-quick-category]');
    if (!btn) return;
    const next = btn.dataset.quickCategory === state.category ? '' : (btn.dataset.quickCategory || '');
    state.category = next;
    setSelectValue(refs.category, next);
    syncFilterControlsUI();
    applyFilters();
});

// Search & filter controls
let searchTimer = null;
refs.search?.addEventListener('input', () => {
    state.keyword = refs.search.value.trim();
    window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(applyFilters, 300);
});
refs.category?.addEventListener('change', () => {
    state.category = refs.category.value;
    syncFilterControlsUI();
    applyFilters();
});
refs.author?.addEventListener('change', () => {
    state.author = refs.author.value;
    syncFilterControlsUI();
    applyFilters();
});
refs.sender?.addEventListener('change', () => {
    state.sender = refs.sender.value;
    syncFilterControlsUI();
    applyFilters();
});
refs.parse?.addEventListener('change', () => {
    state.parseStatus = refs.parse.value;
    syncFilterControlsUI();
    applyFilters();
});
refs.attach?.addEventListener('click', () => {
    state.hasAttachment = !state.hasAttachment;
    syncFilterControlsUI();
    applyFilters();
});
refs.unread?.addEventListener('click', () => {
    state.unread = !state.unread;
    syncFilterControlsUI();
    applyFilters();
});
refs.follow?.addEventListener('click', () => {
    state.follow = !state.follow;
    syncFilterControlsUI();
    applyFilters();
});
refs.filterMoreBtn?.addEventListener('click', () => {
    if (!refs.filterMorePanel) return;
    const willOpen = refs.filterMorePanel.hidden;
    refs.filterMorePanel.hidden = !willOpen;
    refs.filterMoreBtn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
});
refs.filterReset?.addEventListener('click', () => clearFilter('all'));
refs.activeFilters?.addEventListener('click', (event) => {
    const clearTarget = event.target.closest('[data-clear-filter]');
    if (!clearTarget) return;
    clearFilter(clearTarget.dataset.clearFilter);
});

// Follow modal wiring
refs.followClose?.addEventListener('click', closeFollowModal);
refs.followCancel?.addEventListener('click', closeFollowModal);
refs.followSave?.addEventListener('click', saveFollowSettings);
refs.followRescan?.addEventListener('click', rescanFollowMatches);
refs.followModal?.addEventListener('click', (event) => { if (event.target === refs.followModal) closeFollowModal(); });
refs.followAddItem?.addEventListener('click', () => addFollowItemRow(''));
refs.followItems?.addEventListener('click', (event) => {
    const removeBtn = event.target.closest('[data-follow-remove-item]');
    if (removeBtn) removeBtn.closest('.gw-follow-item-row')?.remove();
});
refs.followKeywordInput?.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' && event.key !== ',') return;
    event.preventDefault();
    addFollowKeyword(refs.followKeywordInput.value);
    refs.followKeywordInput.value = '';
});
refs.followTags?.addEventListener('click', (event) => {
    const removeBtn = event.target.closest('[data-follow-remove-keyword]');
    if (!removeBtn) return;
    const index = parseInt(removeBtn.dataset.followRemoveKeyword, 10);
    state.followKeywords = state.followKeywords.filter((_, i) => i !== index);
    renderFollowKeywordTags();
});

// Sync & pagination wiring
refs.sync?.addEventListener('click', syncNow);
refs.pagesize?.addEventListener('change', () => {
    state.pageSize = parseInt(refs.pagesize.value, 10) || 20;
    state.page = 1;
    reload();
});
refs.prev?.addEventListener('click', () => goPage(-1));
refs.next?.addEventListener('click', () => goPage(1));

function handleListClick(event) {
    const titleEl = event.target.closest('[data-open-reader]');
    if (titleEl) openReader(titleEl.dataset.openReader);
}
refs.tbody?.addEventListener('click', handleListClick);
lqTableHost?.addEventListener('click', handleListClick);
lqPagerHost?.addEventListener('click', (event) => {
    const control = event.target.closest('[data-lq-page]');
    if (!control || control.hasAttribute('disabled') || control.getAttribute('aria-disabled') === 'true') return;
    const target = parseInt(control.dataset.lqPage, 10);
    if (!Number.isFinite(target) || target === state.page) return;
    state.page = Math.min(Math.max(target, 1), totalPages());
    reload();
});

// Reader drawer wiring
refs.readerClose?.addEventListener('click', closeReader);
refs.readerPackage?.addEventListener('click', () => {
    if (state.readerId) downloadPackage(state.readerId, refs.readerPackage);
});
refs.reader?.addEventListener('click', (event) => { if (event.target === refs.reader) closeReader(); });
refs.readerMeta?.addEventListener('click', (event) => {
    if (event.target.closest('[data-reader-edit-scope]') && state.readerDoc) {
        openScopeEditor(state.readerDoc);
    }
});
refs.readerBody?.addEventListener('click', (event) => {
    const viewerBtn = event.target.closest('[data-open-viewer]');
    if (viewerBtn) {
        openViewerModal(parseInt(viewerBtn.dataset.openViewer, 10));
        return;
    }
    const kwBtn = event.target.closest('[data-search-keyword]');
    if (kwBtn) {
        const kw = kwBtn.dataset.searchKeyword || '';
        closeReader();
        if (refs.search) refs.search.value = kw;
        state.keyword = kw;
        applyFilters();
    }
});

// Unified viewer wiring
refs.viewerClose?.addEventListener('click', closeViewerModal);
refs.viewerModal?.addEventListener('click', (event) => { if (event.target === refs.viewerModal) closeViewerModal(); });
refs.viewerRailToggle?.addEventListener('click', () => {
    state.viewerRailOpen = !state.viewerRailOpen;
    syncViewerLayoutClasses();
});
refs.viewerEditorToggle?.addEventListener('click', () => {
    state.viewerEditorOpen = !state.viewerEditorOpen;
    syncViewerLayoutClasses();
    if (state.viewerEditorOpen) refs.viewerEditorText?.focus();
});
refs.viewerSave?.addEventListener('click', saveViewerText);
refs.viewerRail?.addEventListener('click', (event) => {
    const item = event.target.closest('[data-viewer-part]');
    if (!item) return;
    const idx = parseInt(item.dataset.viewerPart, 10);
    if (Number.isFinite(idx)) selectViewerPart(idx);
});
refs.viewerModes?.addEventListener('click', (event) => {
    const btn = event.target.closest('[data-viewer-mode]');
    if (!btn) return;
    const nextMode = btn.dataset.viewerMode;
    if (!nextMode || nextMode === state.viewerMode) return;
    state.viewerMode = nextMode;
    const part = state.allParts.find((p) => p._idx === state.viewerPartIdx);
    const preview = state.previewCache.get(`${state.readerId}:${state.viewerPartIdx}`);
    if (part && preview) renderViewerStage(part, preview);
});
refs.viewerStage?.addEventListener('click', (event) => {
    const part = state.allParts.find((p) => p._idx === state.viewerPartIdx);
    const preview = state.previewCache.get(`${state.readerId}:${state.viewerPartIdx}`);
    if (!part || !preview) return;

    const sheetTab = event.target.closest('[data-sheet-tab]');
    if (sheetTab) {
        state.viewerSheetIdx = parseInt(sheetTab.dataset.sheetTab, 10) || 0;
        renderViewerStage(part, preview);
        return;
    }
    if (event.target.closest('[data-sheet-density]')) {
        state.viewerSheetCompact = !state.viewerSheetCompact;
        renderViewerStage(part, preview);
        return;
    }
    if (event.target.closest('[data-copy-sheet]')) {
        const sheet = (preview.sheets || [])[state.viewerSheetIdx];
        if (sheet) copyTextToClipboard(tableRowsToTsv(sheet.rows), `已复制工作表「${sheet.sheet}」`);
        return;
    }
    const copyDocTbl = event.target.closest('[data-copy-doc-table]');
    if (copyDocTbl) {
        const block = (preview.blocks || [])[parseInt(copyDocTbl.dataset.copyDocTable, 10)];
        if (block?.rows) copyTextToClipboard(tableRowsToTsv(block.rows), '已复制表格内容');
        return;
    }
    const zoomBtn = event.target.closest('[data-img-zoom]');
    if (zoomBtn) {
        const action = zoomBtn.dataset.imgZoom;
        if (action === 'reset') state.viewerImgZoom = 1;
        else state.viewerImgZoom = Math.min(3, Math.max(0.5, state.viewerImgZoom + Number(action)));
        renderViewerStage(part, preview);
    }
});
refs.viewerStage?.addEventListener('input', (event) => {
    if (event.target?.id !== 'gw-sheet-search-input') return;
    state.viewerSheetSearch = event.target.value;
    const part = state.allParts.find((p) => p._idx === state.viewerPartIdx);
    const preview = state.previewCache.get(`${state.readerId}:${state.viewerPartIdx}`);
    if (!part || !preview) return;
    const cursorPos = event.target.selectionStart;
    renderViewerStage(part, preview);
    const nextInput = document.getElementById('gw-sheet-search-input');
    if (nextInput) {
        nextInput.focus();
        if (typeof cursorPos === 'number') nextInput.setSelectionRange(cursorPos, cursorPos);
    }
});

// Scope modal wiring
refs.scopeLevel?.addEventListener('change', () => {
    const level = refs.scopeLevel.value;
    applyLevelVisibility(level);
    fillOpennessOptions(level, refs.scopeOpenness.value);
});
refs.scopeClose?.addEventListener('click', closeScopeEditor);
refs.scopeCancel?.addEventListener('click', closeScopeEditor);
refs.scopeSave?.addEventListener('click', saveScope);
refs.scopeModal?.addEventListener('click', (event) => { if (event.target === refs.scopeModal) closeScopeEditor(); });

// Initial render + URL query hooks
syncFilterControlsUI();
render();

const initialParams = new URLSearchParams(window.location.search);
if (initialParams.get('follow') === '1') {
    state.follow = true;
    syncFilterControlsUI();
    reload();
}
const initialDocId = initialParams.get('doc');
if (initialDocId) openReader(initialDocId);
