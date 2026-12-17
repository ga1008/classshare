/**
 * Material library explorer: a Windows-11-style file browser inside a modal.
 *
 *   const explorer = createMaterialsExplorer({
 *       mount,            // element that receives the explorer DOM
 *       modalId,          // legacy modal id to open/close (ui.js openModal)
 *       onDetailChange(detail),          // host mirrors the active detail
 *       onNavigate(detail),              // host updates modal header
 *       saveContent(detail, payload),    // host persists editor text (returns API result)
 *       renderActions(detail) -> html,   // host-provided action buttons (data-detail-action)
 *       runAction(action, detail),       // host executes a context-menu action
 *       onGitResult(detail, result),
 *   });
 *   explorer.open(materialId); explorer.refresh(); explorer.close();
 *
 * Layout: toolbar (back / forward / up / address bar / search / view toggle /
 * actions), navigation tree, content pane (folder list or rendered file via
 * material_renderers / material_editors), details pane (properties, Git).
 * Keyboard: ↑↓ move, Enter open, Backspace up, F2 rename, Delete, Alt+←/→.
 */
import { apiFetch } from './api.js';
import { createMaterialMenu } from './materials_menus.js';
import { confirm as confirmDialog } from './lq/dialogs.js';
import { toast } from './lq/toast.js';
import { closeModal, escapeHtml, formatDate, formatSize, openModal } from './ui.js';
import { getMaterialKind, kindIcon } from './materials_kinds.js';
import { renderMaterialPreview } from './material_renderers.js';
import { canEditMaterial, mountMaterialEditor } from './material_editors.js';
import { describeLastSync, renderBindingPlan, renderSyncProgress, renderSyncReport, startRepositoryCommitPush, startRepositoryUpdate } from './materials_sync_report.js';

const VIEW_STORAGE_KEY = 'lanshare:materials:explorer:view';
const PANE_STORAGE_KEY = 'lanshare:materials:explorer:details';

function readStorage(key, fallback) {
    try {
        return window.localStorage.getItem(key) || fallback;
    } catch {
        return fallback;
    }
}

function writeStorage(key, value) {
    try {
        window.localStorage.setItem(key, value);
    } catch {
        /* storage may be unavailable */
    }
}

function nodeMeta(node) {
    if (!node) return '';
    if (node.node_type === 'folder') return `${node.child_count ?? node.children?.length ?? 0} 项`;
    return formatSize(node.file_size || 0);
}

export function createMaterialsExplorer(options = {}) {
    const mount = options.mount;
    if (!mount) throw new TypeError('materials explorer needs a mount element');
    const modalId = options.modalId || 'materials-detail-modal';
    const embedded = options.mode === 'embedded';
    const readOnly = Boolean(options.readOnly);
    const viewStorageKey = options.storageKeyPrefix ? `${options.storageKeyPrefix}:view` : VIEW_STORAGE_KEY;
    const paneStorageKey = options.storageKeyPrefix ? `${options.storageKeyPrefix}:details` : PANE_STORAGE_KEY;
    const defaultDetails = options.defaultDetailsOpen === false ? 'closed' : 'open';
    const downloadHrefFor = (item) => {
        if (typeof options.downloadUrl === 'function') return options.downloadUrl(item);
        return item?.download_url || `/materials/download/${Number(item?.id)}`;
    };

    const state = {
        rootKey: null,
        rootId: null,
        root: null,
        nodes: new Map(),
        expanded: new Set(),
        selectedId: null,
        detail: null,
        history: [],
        future: [],
        filter: '',
        view: readStorage(viewStorageKey, 'list'),
        detailsOpen: readStorage(paneStorageKey, defaultDetails) !== 'closed',
        treeRequest: 0,
        detailRequest: 0,
        editing: false,
        editor: null,
        editorContent: null,
        contextMenu: null,
        git: { progress: null, result: null, plan: null, planLoading: false, running: false },
        stats: null,
    };

    const dom = {};
    let discardDecision = null;
    let navigationRequest = 0;
    let historyNavigation = null;

    function mayDiscardDraft() {
        if (!state.editor?.isDirty()) return Promise.resolve(true);
        if (!discardDecision) discardDecision = confirmDialog({ title: '放弃未保存的修改？',
            message: '当前文档有未保存修改，离开将丢失。', confirmLabel: '放弃修改', danger: true,
        }).finally(() => { discardDecision = null; });
        return discardDecision;
    }

    /* ---------- data ---------- */

    function indexTree(node, parent = null) {
        if (!node) return;
        node.parent_id = parent ? Number(parent.id) : (node.parent_id ?? null);
        state.nodes.set(Number(node.id), node);
        for (const child of node.children || []) indexTree(child, node);
    }

    function pathTo(id) {
        const path = [];
        let node = state.nodes.get(Number(id));
        while (node) {
            path.unshift(node);
            node = node.parent_id ? state.nodes.get(Number(node.parent_id)) : null;
        }
        return path;
    }

    async function loadTree(targetKey, { keepSelection = false } = {}) {
        const request = ++state.treeRequest;
        const data = typeof options.loadTree === 'function'
            ? await options.loadTree(targetKey, { keepSelection })
            : await apiFetch(`/api/materials/${Number(targetKey)}/tree`, { silent: true });
        if (request !== state.treeRequest) return null;
        state.nodes = new Map();
        state.root = data.tree || null;
        state.stats = data.stats || null;
        indexTree(state.root);
        state.rootId = state.root ? Number(state.root.id) : null;
        state.expanded = new Set([...state.expanded].filter((id) => state.nodes.has(id)));
        if (state.rootId) state.expanded.add(state.rootId);
        if (!keepSelection || !state.nodes.has(Number(state.selectedId))) {
            state.selectedId = Number(data.selected_id || state.rootId || targetKey);
        }
        for (const node of pathTo(state.selectedId)) {
            if (node.node_type === 'folder') state.expanded.add(Number(node.id));
        }
        return state.root;
    }

    async function loadDetail(materialId) {
        const request = ++state.detailRequest;
        const node = state.nodes.get(Number(materialId)) || null;
        const data = typeof options.loadDetail === 'function'
            ? await options.loadDetail(Number(materialId), node)
            : await apiFetch(`/api/materials/${Number(materialId)}`, { silent: true });
        if (request !== state.detailRequest) return null;
        state.detail = data?.material || data || null;
        options.onDetailChange?.(state.detail);
        options.onNavigate?.(state.detail);
        return state.detail;
    }

    /* ---------- rendering ---------- */

    function ensureShell() {
        if (dom.root && mount.contains(dom.root)) return;
        mount.innerHTML = `
            <div class="mx lq-surface" data-lq-component="surface" data-lq-surface="embedded" data-materials-explorer>
                <div class="mx__toolbar lq-domain-toolbar" data-lq-component="toolbar" role="toolbar" aria-label="资源管理器工具栏">
                    <div class="mx__nav">
                        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lq-btn--icon" data-mx="back" title="后退 (Alt+←)" aria-label="后退">${kindIcon('back')}</button>
                        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lq-btn--icon" data-mx="forward" title="前进 (Alt+→)" aria-label="前进">${kindIcon('forward')}</button>
                        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lq-btn--icon" data-mx="up" title="上一级 (Backspace)" aria-label="上一级">${kindIcon('up')}</button>
                        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lq-btn--icon" data-mx="reload" title="刷新" aria-label="刷新">${kindIcon('refresh')}</button>
                    </div>
                    <nav class="mx__address lq-surface" data-lq-component="surface" data-lq-surface="embedded" aria-label="当前位置" data-mx-address></nav>
                    <label class="mx__search lq-search">
                        <input data-lq-component="input" type="search" class="lq-input" placeholder="${escapeHtml(options.searchPlaceholder || '在当前文档库中筛选')}" data-mx-search autocomplete="off">
                    </label>
                    <div class="mx__view" role="group" aria-label="内容视图">
                        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lq-btn--icon" data-mx="view-list" title="详细信息" aria-label="详细信息" aria-pressed="false">${kindIcon('list')}</button>
                        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lq-btn--icon" data-mx="view-grid" title="大图标" aria-label="大图标" aria-pressed="false">${kindIcon('grid')}</button>
                        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lq-btn--icon" data-mx="toggle-details" title="详细信息窗格" aria-label="详细信息窗格" aria-pressed="true">${kindIcon('info')}</button>
                    </div>
                    <div class="mx__actions" data-mx-actions></div>
                </div>
                <div class="mx__body" data-details="${state.detailsOpen ? 'open' : 'closed'}">
                    <aside class="mx__tree" aria-label="目录树">
                        <div class="mx__pane-head"><span>${kindIcon('tree')} 目录</span><small data-mx-tree-stats></small></div>
                        <div class="mx__tree-body" data-mx-tree role="tree"></div>
                    </aside>
                    <main class="mx__content" data-mx-content tabindex="0" aria-label="内容"></main>
                    <aside class="mx__details" aria-label="详细信息" data-mx-details></aside>
                </div>
                <div class="mx__statusbar lq-status" role="status" data-mx-status></div>
            </div>
        `;
        dom.root = mount.querySelector('[data-materials-explorer]');
        dom.address = mount.querySelector('[data-mx-address]');
        dom.search = mount.querySelector('[data-mx-search]');
        dom.actions = mount.querySelector('[data-mx-actions]');
        dom.body = mount.querySelector('.mx__body');
        dom.tree = mount.querySelector('[data-mx-tree]');
        dom.treeStats = mount.querySelector('[data-mx-tree-stats]');
        dom.content = mount.querySelector('[data-mx-content]');
        dom.details = mount.querySelector('[data-mx-details]');
        dom.status = mount.querySelector('[data-mx-status]');
        bindShell();
    }

    function renderAddress() {
        const path = pathTo(state.selectedId);
        dom.address.innerHTML = path.length
            ? path.map((node, index) => {
                const kind = getMaterialKind(node);
                const last = index === path.length - 1;
                return `${index ? `<span class="mx__crumb-sep" aria-hidden="true">${kindIcon('chevron', 14)}</span>` : ''}<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--ghost mx__crumb${last ? ' is-current' : ''}" data-mx-go="${node.id}" ${last ? 'aria-current="location"' : ''} title="${escapeHtml(node.material_path || '')}">${index === 0 ? `<span class="mx__crumb-icon" style="--kind-color:${escapeHtml(kind.color)}">${kindIcon(kind.icon, 14)}</span>` : ''}${escapeHtml(node.name || '')}</button>`;
            }).join('')
            : `<span class="mx__crumb is-current">${escapeHtml(options.rootLabel || '材料库')}</span>`;
        mount.querySelector('[data-mx="back"]').disabled = !state.history.length;
        mount.querySelector('[data-mx="forward"]').disabled = !state.future.length;
        const current = state.nodes.get(Number(state.selectedId));
        mount.querySelector('[data-mx="up"]').disabled = !current?.parent_id;
        mount.querySelector('[data-mx="view-list"]').setAttribute('aria-pressed', String(state.view === 'list'));
        mount.querySelector('[data-mx="view-grid"]').setAttribute('aria-pressed', String(state.view === 'grid'));
        mount.querySelector('[data-mx="toggle-details"]').setAttribute('aria-pressed', String(state.detailsOpen));
        dom.body.dataset.details = state.detailsOpen ? 'open' : 'closed';
    }

    function matchesFilter(node) {
        if (!state.filter) return true;
        return String(node.name || '').toLowerCase().includes(state.filter.toLowerCase());
    }

    function subtreeMatches(node) {
        if (matchesFilter(node)) return true;
        return (node.children || []).some(subtreeMatches);
    }

    function renderTreeNode(node, depth) {
        if (state.filter && !subtreeMatches(node)) return '';
        const id = Number(node.id);
        const kind = getMaterialKind(node);
        const hasChildren = (node.children || []).length > 0;
        const expanded = state.expanded.has(id) || Boolean(state.filter);
        const selected = id === Number(state.selectedId);
        const inPath = pathTo(state.selectedId).some((item) => Number(item.id) === id);
        const findingCount = Number(node.ai_finding_count || 0);
        const flagBadge = findingCount > 0
            ? `<span class="lq-badge" data-tone="warning" title="AI 提示人工核查（${findingCount}）">${findingCount}</span>`
            : '';
        return `
            <div class="mx__tree-node" role="treeitem" aria-expanded="${hasChildren ? String(expanded) : 'false'}" aria-selected="${String(selected)}" data-mx-node="${id}" style="--depth:${depth}">
                <div class="mx__tree-row${inPath && !selected ? ' is-ancestor' : ''}">
                    <button type="button" class="mx__tree-toggle lq-btn lq-btn--ghost lq-btn--sm lq-btn--icon" data-lq-component="button" data-mx-toggle="${id}" aria-label="${expanded ? '收起' : '展开'} ${escapeHtml(node.name || '')}" ${hasChildren ? '' : 'disabled'}>${hasChildren ? kindIcon('chevron', 12) : ''}</button>
                    <button type="button" class="mx__tree-select lq-btn lq-btn--ghost lq-domain-choice" data-lq-component="choice" data-lq-shape="surface" data-mx-row="${id}" aria-pressed="${selected}" tabindex="${selected ? 0 : -1}">
                        <span class="mx__kind" data-lq-visual="category" style="--kind-color:${escapeHtml(kind.color)}">${kindIcon(kind.icon, 15)}</span>
                        <span class="mx__tree-label" title="${escapeHtml(node.material_path || node.name || '')}">${escapeHtml(node.name || '未命名')}</span>${flagBadge}
                    </button>
                    ${readOnly ? '' : menuButton(node)}
                </div>
                ${hasChildren && expanded ? `<div class="mx__tree-children" role="group">${node.children.map((child) => renderTreeNode(child, depth + 1)).join('')}</div>` : ''}
            </div>
        `;
    }

    function renderTree() {
        closeContextMenu();
        dom.tree.innerHTML = state.root ? renderTreeNode(state.root, 0) : '<div class="mx__empty">正在加载目录…</div>';
        const stats = state.stats || {};
        dom.treeStats.textContent = stats.file_count != null ? `${stats.folder_count || 0} 文件夹 · ${stats.file_count || 0} 文件` : '';
    }

    function sortedChildren(node) {
        return [...(node?.children || [])]
            .filter(matchesFilter)
            .sort((a, b) => (a.node_type === b.node_type ? String(a.name).localeCompare(String(b.name), 'zh-Hans-CN') : (a.node_type === 'folder' ? -1 : 1)));
    }

    function renderFolderContents(container, node) {
        const children = sortedChildren(node);
        if (!children.length) {
            container.innerHTML = `<div class="mx__empty">${state.filter ? '没有匹配的项目。' : '此文件夹为空。'}</div>`;
            return;
        }
        if (state.view === 'grid') {
            container.innerHTML = `
                <div class="mx__grid" role="list" aria-label="文件夹内容">
                    ${children.map((child) => {
                        const kind = getMaterialKind(child);
                        const flag = Number(child.ai_finding_count || 0) > 0
                            ? `<span class="lq-badge" data-tone="warning">${Number(child.ai_finding_count)}</span>`
                            : '';
                        return `
                            <div class="mx__tile" role="listitem" data-mx-item="${child.id}" data-node-type="${escapeHtml(child.node_type)}" tabindex="-1">
                            <button type="button" class="mx__tile-open lq-btn lq-btn--ghost lq-domain-choice" data-lq-component="choice" data-lq-shape="surface" data-mx-open="${child.id}" aria-pressed="false" title="${escapeHtml(child.name || '')}">
                                <span class="mx__tile-icon" style="--kind-color:${escapeHtml(kind.color)}">${kindIcon(kind.icon, 30)}</span>
                                <span class="mx__tile-name">${escapeHtml(child.name || '')} ${flag}</span>
                                <span class="mx__tile-meta">${escapeHtml(kind.label)} · ${escapeHtml(nodeMeta(child))}</span>
                            </button>${readOnly ? '' : menuButton(child)}</div>`;
                    }).join('')}
                </div>`;
            return;
        }
        container.innerHTML = `
            <table class="mx__list" role="grid" aria-label="文件夹内容">
                <thead><tr><th scope="col">名称</th><th scope="col">类型</th><th scope="col">大小 / 项目</th>${readOnly ? '' : '<th scope="col">修改时间</th>'}<th scope="col"><span class="sr-only">操作</span></th></tr></thead>
                <tbody>
                    ${children.map((child) => {
                        const kind = getMaterialKind(child);
                        const flag = Number(child.ai_finding_count || 0) > 0
                            ? `<span class="lq-badge" data-tone="warning" title="AI 提示复核">${Number(child.ai_finding_count)}</span>`
                            : '';
                        const trail = readOnly
                            ? (child.node_type === 'file' && child.download_allowed !== false
                                ? `<a data-lq-component="button" class="lq-btn lq-btn--ghost lq-btn--sm lq-btn--icon" href="${escapeHtml(downloadHrefFor(child))}" title="下载 ${escapeHtml(child.name || '')}" aria-label="下载 ${escapeHtml(child.name || '')}">${kindIcon('download', 14)}</a>`
                                : '')
                            : menuButton(child);
                        return `
                            <tr class="mx__list-row" data-mx-item="${child.id}" data-node-type="${escapeHtml(child.node_type)}" tabindex="-1" aria-selected="false">
                                <td><button type="button" class="mx__list-name lq-btn lq-btn--ghost lq-domain-choice" data-lq-component="choice" data-lq-shape="surface" data-mx-open="${child.id}" aria-pressed="false"><span class="mx__kind" style="--kind-color:${escapeHtml(kind.color)}">${kindIcon(kind.icon, 16)}</span><span title="${escapeHtml(child.material_path || '')}">${escapeHtml(child.name || '')}</span>${flag}</button></td>
                                <td><span class="mx__kind-pill" style="--kind-color:${escapeHtml(kind.color)}">${escapeHtml(kind.label)}</span></td>
                                <td>${escapeHtml(nodeMeta(child))}</td>
                                ${readOnly ? '' : `<td>${escapeHtml(formatDate(child.updated_at || child.created_at || '') || '')}</td>`}<td>${trail}</td>
                            </tr>`;
                    }).join('')}
                </tbody>
            </table>`;
    }

    function renderContent() {
        closeContextMenu();
        const detail = state.detail;
        const node = state.nodes.get(Number(state.selectedId));
        if (!detail || Number(detail.id) !== Number(state.selectedId)) {
            dom.content.innerHTML = '<div class="mx__empty">正在加载…</div>';
            return;
        }
        destroyEditor();
        const kind = getMaterialKind(detail);
        const head = `
            <header class="mx__content-head">
                <span class="mx__kind mx__kind--lg" style="--kind-color:${escapeHtml(kind.color)}">${kindIcon(kind.icon, 20)}</span>
                <div class="mx__content-title">
                    <h3 title="${escapeHtml(detail.name || '')}">${escapeHtml(detail.name || '未命名')}</h3>
                    <p>${escapeHtml(kind.label)} · ${escapeHtml(nodeMeta(detail.node_type === 'folder' ? { ...detail, child_count: node?.children?.length ?? detail.child_count } : detail))}${detail.updated_at ? ` · 更新于 ${escapeHtml(formatDate(detail.updated_at) || '')}` : ''}</p>
                </div>
                <div class="mx__content-tools">
                    ${detail.preview_url ? `<a data-lq-component="button" class="lq-btn lq-btn--sm lq-btn--glass" href="${escapeHtml(detail.preview_url)}" target="_blank" rel="noopener">${kindIcon('external', 14)} 新标签打开</a>` : ''}
                    ${detail.node_type === 'file' && detail.download_allowed !== false ? `<a data-lq-component="button" class="lq-btn lq-btn--sm lq-btn--glass" href="${escapeHtml(downloadHrefFor(detail))}">${kindIcon('download', 14)} 下载</a>` : ''}
                    ${!readOnly && canEditMaterial(detail) && detail.can_manage !== false ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm ${state.editing ? 'lq-btn--prominent' : 'lq-btn--glass'}" data-mx="edit" aria-pressed="${String(state.editing)}">${kindIcon('pencil', 14)} ${state.editing ? '正在编辑' : '编辑'}</button>` : ''}
                </div>
            </header>`;
        dom.content.innerHTML = `${head}<div class="mx__content-body" data-mx-body></div>`;
        const body = dom.content.querySelector('[data-mx-body]');
        if (!readOnly && state.editing && canEditMaterial(detail)) {
            mountEditor(body, detail);
            return;
        }
        const request = state.detailRequest;
        renderMaterialPreview(body, detail, {
            isCurrent: () => request === state.detailRequest,
            fetchContent: options.fetchContent,
            renderFolder: (container, folder) => renderFolderContents(container, state.nodes.get(Number(folder.id)) || folder),
            onContentLoaded: (data) => { state.editorContent = data; },
        });
    }

    function destroyEditor() {
        state.editor?.destroy?.();
        state.editor = null;
    }

    async function mountEditor(container, detail) {
        container.innerHTML = '<div class="material-renderer__status">正在读取源码…</div>';
        const request = state.detailRequest;
        let data = state.editorContent && Number(state.editorContent.material?.id) === Number(detail.id) ? state.editorContent : null;
        if (!data || data.content == null) {
            try {
                data = await apiFetch(detail.preview_content_url || `/api/materials/${Number(detail.id)}/content`, { silent: true });
            } catch (error) {
                container.innerHTML = `<div class="material-renderer__empty">${escapeHtml(error.message || '无法读取源码')}</div>`;
                return;
            }
        }
        if (request !== state.detailRequest) return;
        state.editorContent = data;
        const editor = await mountMaterialEditor(container, detail, {
            content: String(data.content || ''),
            onDirty: () => renderStatus(),
            onCancel: async (dirty) => {
                if (dirty && !await mayDiscardDraft()) return;
                state.editing = false;
                renderContent();
            },
            onSave: async () => {
                if (!state.editor) return;
                state.editor.setBusy(true);
                try {
                    const result = await options.saveContent?.(detail, {
                        content: state.editor.getValue(),
                        encoding: data.encoding || 'utf-8',
                        revision: data.material?.revision || null,
                        sourceRevision: data.material?.source_revision || null,
                    });
                    if (result) {
                        state.editorContent = {
                            ...data,
                            content: result.content ?? state.editor.getValue(),
                            material: { ...(data.material || {}), revision: result.material?.revision || data.material?.revision, source_revision: result.material?.source_revision || data.material?.source_revision },
                        };
                        data = state.editorContent;
                        state.editor.markSaved(state.editorContent.content);
                    }
                } catch (error) {
                    toast(error.message || '保存失败，请保留草稿后重试', { tone: 'danger' });
                } finally {
                    state.editor?.setBusy(false);
                }
            },
        });
        state.editor = editor;
        editor?.focus();
        renderStatus();
    }

    function renderDetails() {
        const detail = state.detail;
        if (!detail) {
            dom.details.innerHTML = '';
            return;
        }
        const kind = getMaterialKind(detail);
        if (readOnly) {
            dom.details.innerHTML = `
                <div class="mx__pane-head"><span>${kindIcon('info')} 文件信息</span></div>
                <div class="mx__details-body">
                    <div class="mx__details-hero" style="--kind-color:${escapeHtml(kind.color)}">
                        <span class="mx__kind mx__kind--xl">${kindIcon(kind.icon, 34)}</span>
                        <span class="mx__kind-pill">${escapeHtml(kind.label)}</span>
                    </div>
                    <dl class="mx__props">
                        <div><dt>名称</dt><dd>${escapeHtml(detail.name || '未命名')}</dd></div>
                        <div><dt>路径</dt><dd title="${escapeHtml(detail.material_path || '')}">${escapeHtml(detail.material_path || '/')}</dd></div>
                        <div><dt>大小 / 子项</dt><dd>${escapeHtml(nodeMeta(detail))}</dd></div>
                        ${detail.mime_type ? `<div><dt>MIME</dt><dd><code>${escapeHtml(detail.mime_type)}</code></dd></div>` : ''}
                        ${detail.sha256 ? `<div><dt>SHA-256</dt><dd><code title="${escapeHtml(detail.sha256)}">${escapeHtml(String(detail.sha256).slice(0, 16))}…</code></dd></div>` : ''}
                    </dl>
                    ${typeof options.renderExtraDetails === 'function' ? (options.renderExtraDetails(detail) || '') : ''}
                </div>
            `;
            return;
        }
        const canManage = detail.can_manage !== false;
        const assignments = Array.isArray(detail.assignments) ? detail.assignments : [];
        const isRepo = Boolean(detail.is_git_repository);
        const summary = detail.ai_parse_result?.summary || detail.summary || '';
        const scopeOptions = [['private', '私有'], ['classroom', '课堂可见'], ['department', '本系部公开'], ['college', '本院级公开'], ['school', '全校公开'], ['public', '完全公开']];
        const isScopeRoot = detail.parent_id === null || detail.parent_id === undefined;
        dom.details.innerHTML = `
            <div class="mx__pane-head"><span>${kindIcon('info')} 详细信息</span>${canManage ? '<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--prominent" data-detail-action="save-properties">保存</button>' : ''}</div>
            <div class="mx__details-body">
                <div class="mx__details-hero" style="--kind-color:${escapeHtml(kind.color)}">
                    <span class="mx__kind mx__kind--xl">${kindIcon(kind.icon, 34)}</span>
                    <span class="mx__kind-pill">${escapeHtml(kind.label)}</span>
                </div>
                <label class="mx__field">
                    <span>名称</span>
                    <input data-lq-component="input" type="text" class="lq-input" data-property-name value="${escapeHtml(detail.name || '')}" maxlength="120" ${canManage ? '' : 'disabled'}>
                </label>
                ${canManage && isScopeRoot ? `
                <label class="mx__field">
                    <span>开放范围</span>
                    <select data-lq-dropdown data-lq-component="select" class="lq-select" data-property-scope>
                        ${scopeOptions.filter(([value]) => value !== 'classroom' || detail.can_publish_to_classroom !== false || detail.scope_level === value)
                            .map(([value, label]) => `<option value="${value}" ${detail.scope_level === value ? 'selected' : ''}>${label}</option>`).join('')}
                    </select>
                </label>
                <label class="mx__student-scope" data-property-student-scope hidden>
                    <input data-lq-component="checkbox" class="lq-checkbox" type="checkbox" data-property-student-visible ${detail.student_visible === true ? 'checked' : ''}>
                    <span>所选范围内的学生也可查看</span>
                </label>
                <p class="mx__scope-hint" data-property-scope-hint></p>` : `<div class="mx__field mx__field--readonly"><span>开放范围</span><strong>${escapeHtml(detail.scope_label || '私有')}${isScopeRoot ? '' : ' · 随最外层'}</strong></div>`}
                <dl class="mx__props">
                    <div><dt>路径</dt><dd title="${escapeHtml(detail.material_path || '')}">${escapeHtml(detail.material_path || '/')}</dd></div>
                    <div><dt>大小 / 子项</dt><dd>${escapeHtml(nodeMeta(detail))}</dd></div>
                    <div><dt>创建</dt><dd>${escapeHtml(formatDate(detail.created_at) || '—')}</dd></div>
                    <div><dt>更新</dt><dd>${escapeHtml(formatDate(detail.updated_at || detail.created_at) || '—')}</dd></div>
                    <div><dt>分配课堂</dt><dd>${assignments.length ? assignments.map((item) => `<span class="lq-chip lq-chip--sm">${escapeHtml(item.course_name || '')} / ${escapeHtml(item.class_name || '')}</span>`).join(' ') : '尚未分配'}</dd></div>
                    ${detail.lessondoc_pack ? `<div><dt>学习文档包</dt><dd>${escapeHtml(String(detail.lessondoc_pack.ready_count))} / ${escapeHtml(String(detail.lessondoc_pack.total_count))} 课就绪</dd></div>` : ''}
                    ${detail.ai_parse_status && detail.can_ai_parse ? `<div><dt>AI 解析</dt><dd>${escapeHtml(detail.ai_parse_status)}</dd></div>` : ''}
                </dl>
                ${summary ? `<div class="mx__summary"><span>AI 摘要</span><p>${escapeHtml(summary)}</p></div>` : ''}
                ${typeof options.renderExtraDetails === 'function' ? (options.renderExtraDetails(detail) || '') : ''}
                ${isRepo ? renderGitPanel(detail) : ''}
            </div>
        `;
        updateStudentScopeControl();
        if (isRepo) {
            renderSyncProgress(dom.details.querySelector('[data-mx-git-progress]'), state.git.progress);
            renderSyncReport(dom.details.querySelector('[data-mx-git-report]'), state.git.result, { compact: false });
            if (state.git.plan) renderBindingPlan(dom.details.querySelector('[data-mx-git-plan]'), state.git.plan);
        }
    }

    function updateStudentScopeControl() {
        const scope = dom.details.querySelector('[data-property-scope]')?.value;
        if (!scope) return;
        const broadScope = scope !== 'private' && scope !== 'classroom' && state.detail.can_publish_to_classroom !== false;
        const checkbox = dom.details.querySelector('[data-property-student-visible]');
        checkbox.disabled = !broadScope;
        checkbox.closest('[data-property-student-scope]').hidden = !broadScope;
        const hint = dom.details.querySelector('[data-property-scope-hint]');
        hint.textContent = scope === 'classroom'
            ? '请使用“分配课堂”选择课堂。已发布课堂的学生自动获得查看权限。'
            : state.detail.classroom_student_visible ? '已发布课堂的学生始终可查看。' : '';
        hint.hidden = !hint.textContent;
    }

    function renderGitPanel(detail) {
        const last = describeLastSync(detail);
        const canCommitPush = Boolean(detail.can_commit_push ?? (detail.git_remote_url && (detail.git_default_branch || detail.git_head_branch)));
        const updating = Boolean(state.git.running && state.git.action === 'update');
        const pushing = Boolean(state.git.running && state.git.action === 'commit_push');
        return `
            <section class="mx__git" data-mx-git>
                <div class="mx__pane-head"><span>${kindIcon('git')} Git 仓库</span><span class="lq-chip lq-chip--sm lq-chip--status" data-lq-status data-lq-tone-level="${escapeHtml(last.tone)}" title="${escapeHtml(last.title)}">${escapeHtml(last.text)}</span></div>
                <dl class="mx__props">
                    <div><dt>远程</dt><dd title="${escapeHtml(detail.git_remote_url || '')}">${escapeHtml(detail.git_remote_url || '未识别')}</dd></div>
                    <div><dt>分支</dt><dd>${escapeHtml(detail.git_default_branch || detail.git_head_branch || '未识别')}${detail.git_head_commit ? ` <code>${escapeHtml(String(detail.git_head_commit).slice(0, 8))}</code>` : ''}</dd></div>
                </dl>
                <div class="mx__git-actions">
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--prominent" data-mx="git-update" ${state.git.running || detail.can_manage === false ? 'disabled' : ''}>${kindIcon('refresh', 14)} ${updating ? '更新中…' : '一键更新'}</button>
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--soft" data-mx="git-commit-push" ${state.git.running || detail.can_manage === false || !canCommitPush ? 'disabled' : ''} title="自动暂存全部变更、智能填写提交说明并推送到远程">${kindIcon('up', 14)} ${pushing ? '推送中…' : '一键提交并推送'}</button>
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass" data-mx="git-plan" ${state.git.planLoading ? 'disabled' : ''}>${state.git.planLoading ? '读取中…' : '课次对应预览'}</button>
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--ghost" data-detail-action="repository">仓库控制台</button>
                </div>
                <div data-mx-git-progress hidden></div>
                <div data-mx-git-report></div>
                <div data-mx-git-plan></div>
            </section>
        `;
    }

    function renderActions() {
        dom.actions.innerHTML = typeof options.renderActions === 'function' && state.detail ? options.renderActions(state.detail) : '';
    }

    function renderStatus() {
        const node = state.nodes.get(Number(state.selectedId));
        const parts = [];
        if (node?.node_type === 'folder') parts.push(`${sortedChildren(node).length} 个项目`);
        if (state.detail?.material_path) parts.push(state.detail.material_path);
        if (state.editor?.isDirty()) parts.push('有未保存修改');
        dom.status.textContent = parts.join(' · ');
    }

    function renderAll() {
        renderAddress();
        renderTree();
        renderContent();
        renderDetails();
        renderActions();
        renderStatus();
    }

    /* ---------- navigation ---------- */

    async function select(materialId, { record = true } = {}) {
        const id = Number(materialId);
        const request = ++navigationRequest;
        if (!id || !state.nodes.has(id) || !await mayDiscardDraft() || request !== navigationRequest) return false;
        if (record && state.selectedId && state.selectedId !== id) {
            state.history.push(state.selectedId);
            state.future = [];
        }
        state.editing = false;
        state.editorContent = null;
        state.git = { ...state.git, result: null, plan: null, progress: state.git.running ? state.git.progress : null };
        state.selectedId = id;
        for (const node of pathTo(id)) if (node.node_type === 'folder') state.expanded.add(Number(node.id));
        renderAddress();
        renderTree();
        dom.content.innerHTML = '<div class="mx__empty">正在加载…</div>';
        try {
            const detail = await loadDetail(id);
            if (!detail || request !== navigationRequest) return false;
        } catch (error) {
            if (request !== navigationRequest) return false;
            dom.content.innerHTML = `<div class="mx__empty">${escapeHtml(error.message || '加载失败')}</div>`;
            return false;
        }
        if (request !== navigationRequest || Number(state.selectedId) !== id) return false;
        renderContent();
        renderDetails();
        renderActions();
        renderStatus();
        dom.tree.querySelector(`[data-mx-row="${id}"]`)?.scrollIntoView({ block: 'nearest' });
        return true;
    }

    function navigateHistory(direction) {
        // A repeated traversal shares its pending decision/request and commits once.
        if (historyNavigation) return historyNavigation;
        const source = direction === 'back' ? state.history : state.future;
        const destination = direction === 'back' ? state.future : state.history;
        const target = source.at(-1), current = state.selectedId;
        if (!target) return Promise.resolve(false);
        historyNavigation = (async () => {
            if (!await select(target, { record: false })) return false;
            source.pop(); destination.push(current); renderAddress();
            return true;
        })().finally(() => { historyNavigation = null; });
        return historyNavigation;
    }

    function goBack() { return navigateHistory('back'); }

    function goForward() { return navigateHistory('forward'); }

    function goUp() {
        const node = state.nodes.get(Number(state.selectedId));
        if (node?.parent_id) select(node.parent_id);
    }

    /* ---------- git ---------- */

    async function runGitUpdate() {
        const detail = state.detail;
        if (!detail?.is_git_repository || state.git.running) return;
        const id = Number(detail.id);
        state.git.running = true;
        state.git.action = 'update';
        state.git.result = null;
        renderDetails();
        const run = startRepositoryUpdate(id, {
            onProgress: (progress) => {
                if (Number(state.selectedId) !== id) return;
                state.git.progress = progress;
                renderSyncProgress(dom.details.querySelector('[data-mx-git-progress]'), progress);
            },
        });
        try {
            const result = await run.promise;
            state.git.result = result;
            state.git.progress = { status: result.status, phase: 'done', label: result.status === 'success' ? '完成' : (result.status === 'auth_required' ? '需要登录' : '失败'), percent: 100, message: result.message || '' };
            toast([result.message, result.learning_bindings?.message].filter(Boolean).join('；'), { tone: result.status === 'success' ? 'success' : (result.status === 'auth_required' ? 'warning' : 'danger'), duration: 5200 });
            options.onGitResult?.(detail, result);
            if (result.status === 'auth_required') options.onGitAuthRequired?.(detail);
            await refresh();
        } catch (error) {
            state.git.progress = { status: 'failed', phase: 'failed', label: '失败', percent: 100, message: error.message || '' };
            toast(error.message || '仓库更新失败', { tone: 'danger' });
        } finally {
            state.git.running = false;
            state.git.action = '';
            if (Number(state.selectedId) === id) renderDetails();
        }
    }

    async function runGitCommitPush() {
        const detail = state.detail;
        if (!detail?.is_git_repository || state.git.running) return;
        const id = Number(detail.id);
        state.git.running = true;
        state.git.action = 'commit_push';
        state.git.result = null;
        renderDetails();
        const run = startRepositoryCommitPush(id, {
            onProgress: (progress) => {
                if (Number(state.selectedId) !== id) return;
                state.git.progress = progress;
                renderSyncProgress(dom.details.querySelector('[data-mx-git-progress]'), progress);
            },
        });
        try {
            const result = await run.promise;
            state.git.result = result;
            state.git.progress = { status: result.status, phase: 'done', label: result.status === 'success' ? '完成' : (result.status === 'auth_required' ? '需要登录' : '失败'), percent: 100, message: result.message || '' };
            toast(result.message || (result.status === 'success' ? '已完成提交并推送' : '提交或推送失败'), { tone: result.status === 'success' ? 'success' : (result.status === 'auth_required' ? 'warning' : 'danger'), duration: 5600 });
            options.onGitResult?.(detail, result);
            if (result.status === 'auth_required') options.onGitAuthRequired?.(detail);
            await refresh();
        } catch (error) {
            state.git.progress = { status: 'failed', phase: 'failed', label: '失败', percent: 100, message: error.message || '' };
            toast(error.message || '提交并推送失败', { tone: 'danger' });
        } finally {
            state.git.running = false;
            state.git.action = '';
            if (Number(state.selectedId) === id) renderDetails();
        }
    }

    async function loadBindingPlan() {
        const detail = state.detail;
        if (!detail?.is_git_repository || state.git.planLoading) return;
        state.git.planLoading = true;
        renderDetails();
        try {
            state.git.plan = await apiFetch(`/api/materials/${Number(detail.id)}/repository/binding-plan`, { silent: true });
        } catch (error) {
            toast(error.message || '读取课次对应预览失败', { tone: 'danger' });
        } finally {
            state.git.planLoading = false;
            renderDetails();
        }
    }

    /* ---------- context menu ---------- */

    function menuButton(node) {
        return `<button type="button" class="lq-btn lq-btn--ghost lq-btn--sm lq-btn--icon mx__more" data-lq-component="button" data-mx-menu-trigger="${Number(node.id)}" aria-haspopup="menu" aria-label="${escapeHtml(node.name || '材料')}的更多操作">${kindIcon('more', 15)}</button>`;
    }

    function closeContextMenu() {
        state.contextMenu?.destroy();
        state.contextMenu = null;
    }

    function openContextMenu(anchor, node, { forceOpen = false, focus = 'first' } = {}) {
        if (!anchor || !node) return;
        if (state.contextMenu?.trigger === anchor) {
            if (forceOpen) state.contextMenu.open({ focus });
            return;
        }
        closeContextMenu();
        const items = [{ action: 'open', label: node.node_type === 'folder' ? '打开' : '查看' }];
        if (node.preview_url) items.push({ action: 'external', label: '新标签打开', href: node.preview_url, target: '_blank' });
        if (node.node_type === 'file' && node.download_allowed !== false) items.push({ action: 'download', label: '下载', href: downloadHrefFor(node), target: '_blank' });
        const canManage = !readOnly && node.can_manage !== false && state.detail?.can_manage !== false;
        if (node.editable && canManage) items.push({ action: 'edit', label: '编辑源码' });
        if (canManage) {
            items.push({ action: 'rename', label: '重命名' });
            if (node.node_type === 'folder') items.push({ action: 'new-folder', label: '新建文件夹' }, { action: 'new-file', label: '新建文档' });
            items.push({ action: 'move', label: '移动到…' });
        }
        if (!readOnly) items.push({ action: 'copy', label: '复制到…' });
        if (canManage) items.push({ action: 'delete', label: '删除', danger: true });
        state.contextMenu = createMaterialMenu(anchor, {
            label: `${node.name || '材料'}的操作`, items,
            onAction: action => runContextAction(action, Number(node.id)),
            onError: error => toast(error.message || '操作失败', { tone: 'danger' }),
        });
        state.contextMenu.open({ focus });
    }

    function markContentSelection(selected) {
        dom.content.querySelectorAll('[data-mx-item]').forEach(row => {
            row.dataset.mxSelected = String(row === selected);
            if (row.matches('tr')) row.setAttribute('aria-selected', String(row === selected));
            row.querySelector('[data-mx-open]')?.setAttribute('aria-pressed', String(row === selected));
        });
    }

    async function runContextAction(action, targetId) {
        const node = state.nodes.get(targetId);
        if (!node) return;
        if (action === 'open') return select(targetId);
        if (action === 'external' && node.preview_url) return window.open(node.preview_url, '_blank', 'noopener');
        if (action === 'download') return window.open(downloadHrefFor(node), '_blank', 'noopener');
        if (action === 'edit') {
            if (!await select(targetId)) return;
            state.editing = true;
            renderContent();
            return;
        }
        if (action === 'rename') {
            if (!await select(targetId)) return;
            const input = dom.details.querySelector('[data-property-name]');
            input?.focus();
            input?.select();
            return;
        }
        if (Number(state.selectedId) !== targetId && !await select(targetId)) return;
        const map = { 'new-folder': 'create-folder', 'new-file': 'create-file', move: 'move', copy: 'copy', delete: 'delete' };
        const hostAction = map[action];
        if (hostAction) options.runAction?.(hostAction, state.detail);
        return undefined;
    }

    /* ---------- events ---------- */

    function bindShell() {
        dom.details.addEventListener('change', (event) => {
            if (event.target.matches('[data-property-scope]')) updateStudentScopeControl();
        });
        dom.root.addEventListener('click', async (event) => {
            const more = event.target.closest('[data-mx-menu-trigger]');
            if (more) { openContextMenu(more, state.nodes.get(Number(more.dataset.mxMenuTrigger))); return; }
            const open = event.target.closest('[data-mx-open]');
            if (open) { await select(Number(open.dataset.mxOpen)); return; }
            const control = event.target.closest('[data-mx]');
            if (control && dom.root.contains(control)) {
                const command = control.dataset.mx;
                if (command === 'back') goBack();
                else if (command === 'forward') goForward();
                else if (command === 'up') goUp();
                else if (command === 'reload') refresh();
                else if (command === 'view-list' || command === 'view-grid') {
                    state.view = command === 'view-grid' ? 'grid' : 'list';
                    writeStorage(viewStorageKey, state.view);
                    renderAddress();
                    renderContent();
                } else if (command === 'toggle-details') {
                    state.detailsOpen = !state.detailsOpen;
                    writeStorage(paneStorageKey, state.detailsOpen ? 'open' : 'closed');
                    renderAddress();
                } else if (command === 'edit') {
                    if (state.editing && !await mayDiscardDraft()) return;
                    state.editing = !state.editing;
                    renderContent();
                } else if (command === 'git-update') runGitUpdate();
                else if (command === 'git-commit-push') runGitCommitPush();
                else if (command === 'git-plan') loadBindingPlan();
                return;
            }
            const crumb = event.target.closest('[data-mx-go]');
            if (crumb) {
                select(Number(crumb.dataset.mxGo));
                return;
            }
            const toggle = event.target.closest('[data-mx-toggle]');
            if (toggle) {
                event.preventDefault();
                const id = Number(toggle.dataset.mxToggle);
                if (state.expanded.has(id)) state.expanded.delete(id);
                else state.expanded.add(id);
                renderTree();
                return;
            }
            const row = event.target.closest('[data-mx-row]');
            if (row) {
                select(Number(row.dataset.mxRow));
                return;
            }
            const item = event.target.closest('[data-mx-item]');
            if (item) {
                const id = Number(item.dataset.mxItem);
                if (event.detail >= 2 || item.dataset.nodeType === 'file' || item.classList.contains('mx__tile')) {
                    select(id);
                } else {
                    markContentSelection(item);
                    item.focus?.();
                }
            }
        });
        dom.root.addEventListener('dblclick', (event) => {
            const item = event.target.closest('[data-mx-item]');
            if (item) select(Number(item.dataset.mxItem));
        });
        dom.root.addEventListener('contextmenu', (event) => {
            const target = event.target.closest('[data-mx-item], [data-mx-row]');
            if (!target) return;
            const node = state.nodes.get(Number(target.dataset.mxItem || target.dataset.mxRow));
            if (!node) return;
            event.preventDefault();
            openContextMenu(target.closest('.mx__tree-row, [data-mx-item]')?.querySelector('[data-mx-menu-trigger]'), node, { forceOpen: true });
        });
        dom.search.addEventListener('input', (event) => {
            if (event.isComposing) return;
            state.filter = String(dom.search.value || '').trim();
            renderTree();
            if (state.detail?.node_type === 'folder' && !state.editing) renderContent();
            renderStatus();
        });
        dom.root.addEventListener('keydown', onKeydown);

    }

    function onKeydown(event) {
        if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || event.target.matches('input, textarea, select') || state.editing) return;
        const menuTrigger = event.target.closest('[data-mx-menu-trigger]');
        if (menuTrigger && ['ArrowDown', 'ArrowUp'].includes(event.key)) {
            event.preventDefault();
            openContextMenu(menuTrigger, state.nodes.get(Number(menuTrigger.dataset.mxMenuTrigger)), { focus: event.key === 'ArrowUp' ? 'last' : 'first' });
            return;
        }
        if (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')) {
            const row = event.target.closest('[data-mx-item], .mx__tree-row');
            const anchor = row?.querySelector('[data-mx-menu-trigger]');
            const node = anchor && state.nodes.get(Number(anchor.dataset.mxMenuTrigger));
            if (node) { event.preventDefault(); openContextMenu(anchor, node, { forceOpen: true }); }
            return;
        }
        // Native operation buttons own Enter/Space; arrows still navigate rows.
        if (['Enter', ' '].includes(event.key) && event.target.closest('button,a[href]')) return;
        if (event.altKey && event.key === 'ArrowLeft') { event.preventDefault(); goBack(); return; }
        if (event.altKey && event.key === 'ArrowRight') { event.preventDefault(); goForward(); return; }
        if (event.key === 'Backspace') { event.preventDefault(); goUp(); return; }
        if (event.key === 'F2') { event.preventDefault(); dom.details.querySelector('[data-property-name]')?.focus(); return; }
        if (event.key === 'Delete' && state.detail?.can_manage !== false) { event.preventDefault(); options.runAction?.('delete', state.detail); return; }
        const rows = [...dom.content.querySelectorAll('[data-mx-item]')];
        if (!rows.length) return;
        const focusedIndex = rows.indexOf(event.target.closest('[data-mx-item]'));
        const currentIndex = focusedIndex >= 0 ? focusedIndex : rows.findIndex((row) => row.dataset.mxSelected === 'true' || row.getAttribute('aria-selected') === 'true');
        const move = (index) => {
            const next = rows[Math.max(0, Math.min(rows.length - 1, index))];
            markContentSelection(next);
            (next.querySelector('[data-mx-open]') || next).focus({ preventScroll: true });
            next.scrollIntoView({ block: 'nearest' });
        };
        if (event.key === 'ArrowDown') { event.preventDefault(); move(currentIndex + 1); }
        else if (event.key === 'ArrowUp') { event.preventDefault(); move(currentIndex - 1); }
        else if (event.key === 'Home') { event.preventDefault(); move(0); }
        else if (event.key === 'End') { event.preventDefault(); move(rows.length - 1); }
        else if (event.key === 'Enter' && currentIndex >= 0) { event.preventDefault(); select(Number(rows[currentIndex].dataset.mxItem)); }
    }

    /* ---------- public ---------- */

    async function selectByPath(relPath) {
        const clean = String(relPath || '').replace(/^\/+/, '');
        for (const node of state.nodes.values()) {
            const candidate = String(node.rel_path || node.material_path || '').replace(/^\/+/, '');
            if (candidate === clean) return select(node.id);
        }
        return false;
    }

    async function open(targetKey, { selectPath = '' } = {}) {
        ensureShell();
        state.rootKey = targetKey;
        state.history = [];
        state.future = [];
        state.editing = false;
        state.git = { progress: null, result: null, plan: null, planLoading: false, running: false };
        state.selectedId = Number.isFinite(Number(targetKey)) ? Number(targetKey) : null;
        dom.search.value = '';
        state.filter = '';
        dom.content.innerHTML = '<div class="mx__empty">正在加载内容…</div>';
        dom.tree.innerHTML = '<div class="mx__empty">正在加载目录…</div>';
        dom.details.innerHTML = '';
        if (!embedded) {
            document.getElementById(modalId)?.setAttribute('aria-hidden', 'false');
            openModal(modalId);
        }
        if (typeof options.loadTree === 'function') {
            const root = await loadTree(targetKey);
            if (!root) return;
            if (selectPath) {
                const clean = String(selectPath).replace(/^\/+/, '');
                for (const node of state.nodes.values()) {
                    const candidate = String(node.rel_path || node.material_path || '').replace(/^\/+/, '');
                    if (candidate === clean) {
                        state.selectedId = Number(node.id);
                        for (const anc of pathTo(state.selectedId)) {
                            if (anc.node_type === 'folder') state.expanded.add(Number(anc.id));
                        }
                        break;
                    }
                }
            }
            await loadDetail(state.selectedId);
        } else {
            await Promise.all([loadTree(targetKey), loadDetail(targetKey)]);
        }
        renderAll();
        if (!embedded) dom.content.focus({ preventScroll: true });
    }

    async function refresh({ keepEditor = false } = {}) {
        if (!state.rootId) return;
        const anchor = Number(state.selectedId);
        try {
            const refreshKey = typeof options.loadTree === 'function'
                ? state.rootKey
                : (state.nodes.has(anchor) ? anchor : state.rootId);
            const root = await loadTree(refreshKey, { keepSelection: true });
            if (!root) return;
        } catch (error) {
            if (error?.status === 404) {
                close();
                return;
            }
            throw error;
        }
        if (!state.nodes.has(anchor)) {
            state.selectedId = Number(state.rootId);
        }
        if (!keepEditor) state.editing = false;
        await loadDetail(state.selectedId);
        renderAll();
    }

    function close() {
        destroyEditor();
        closeContextMenu();
        if (!embedded) closeModal(modalId);
    }

    function presentGitResult(materialId, result) {
        if (Number(state.selectedId) !== Number(materialId) || !state.detail?.is_git_repository) return;
        state.git.result = result || null;
        state.git.progress = null;
        renderDetails();
    }

    return {
        open,
        refresh,
        close,
        select,
        selectByPath,
        presentGitResult,
        get activeId() { return state.selectedId; },
        get detail() { return state.detail; },
        isEditing: () => state.editing,
        hasUnsavedChanges: () => Boolean(state.editor?.isDirty()),
    };
}
