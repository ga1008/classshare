import { apiFetch } from './api.js';
import { createProcessMaterialOfferingPicker, processMaterialPage } from './process_material_library.js';
import { showToast, escapeHtml, formatDate } from './ui.js';
import { enhancePromptPoolInput, enhancePromptPoolInputs, recordPromptForInput, recordPromptPoolInputs } from './prompt_pool.js';
import { refreshProcessMaterialActionList, setActionButtonBusy, setProcessMaterialModalFormBusy } from './process_material_action_state.js';
import { openProcessMaterialModal as openModal, openProcessMaterialConfirm } from './process_material_modal.js';
import {
    PROCESS_DOCUMENT_IMPORT_ACCEPT,
    PROCESS_DOCUMENT_IMPORT_FORMAT_HINT,
} from './process_material_import_policy.js';
import { setupProcessMaterialImportPicker, setProcessMaterialImportBusyState } from './process_material_file_picker.js';
import { renderProcessImportSummary } from './process_material_import_summary.js';
import { bindProcessMaterialExportDownloadActions } from './process_material_editor_preview.js';
import {
    collectTagCounts,
    compareDate,
    compareNumber,
    compareText,
    hasMatchingSelectedTag,
    normalizeFacetValue,
    normalizeSearchText,
    renderActiveFilterPills,
    renderFacetOptions,
    renderTagButtons,
    uniqueFacetValues,
} from './process_material_filters.js';

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------
const state = {
    plans: [],
    offerings: null,
    scopeOptions: [],
    search: '',
    filters: {
        scope: '',
        school: '',
        college: '',
        course: '',
        className: '',
    },
    selectedTags: new Set(),
    sort: 'updated_desc',
    polling: null,
    page: 1,
    tags: [],
    allTagsOpen: false,
};
let listRequest;
const offeringPicker = createProcessMaterialOfferingPicker('/manage/library/lesson-plans/offerings');

const STATUS_META = {
    draft: { label: '草稿', tone: 'is-draft' },
    ready: { label: '可用', tone: 'is-ready' },
    generating: { label: '生成中', tone: 'is-busy' },
    parsing: { label: '解析中', tone: 'is-busy' },
    failed: { label: '失败', tone: 'is-failed' },
};

const SOURCE_LABEL = { blank: '空白新建', classroom: '按课堂生成', import: '导入解析' };

const root = document.querySelector('[data-lp-root]');

function statusMeta(status) {
    return STATUS_META[status] || STATUS_META.draft;
}

function isBusy(plan) {
    return plan.status === 'generating' || plan.status === 'parsing';
}

function showListRefreshWarning(err) {
    showToast(err?.message || '操作已完成，但列表刷新失败，请手动刷新页面确认最新状态。', 'warning');
}

// ---------------------------------------------------------------------------
// Rendering
// ---------------------------------------------------------------------------
function renderSummary() {
    const summaryEl = root.querySelector('[data-lp-summary]');
    const total = state.plans.length;
    const mine = state.plans.filter((p) => p.is_owned).length;
    const busy = state.plans.filter(isBusy).length;
    const shared = state.plans.filter((p) => !p.is_owned).length;
    const items = [['全部', total], ['我的', mine], ['进行中', busy], ['他人公开', shared]];
    summaryEl.innerHTML = items
        .map(([label, value]) => `<span class="manage-lp__summary-item"><strong>${value}</strong><small>${label}</small></span>`)
        .join('');
}

function facetText(value) {
    return normalizeSearchText(value);
}

function renderFilterControls() {
    renderFacetOptions(
        root.querySelector('[data-lp-filter-school]'),
        uniqueFacetValues(state.plans, (item) => item.school || item.school_name),
        state.filters.school,
        '全部学校'
    );
    renderFacetOptions(
        root.querySelector('[data-lp-filter-college]'),
        uniqueFacetValues(state.plans, (item) => item.college),
        state.filters.college,
        '全部学院'
    );
    renderFacetOptions(
        root.querySelector('[data-lp-filter-course]'),
        uniqueFacetValues(state.plans, (item) => item.course_name),
        state.filters.course,
        '全部课程'
    );
    renderFacetOptions(
        root.querySelector('[data-lp-filter-class]'),
        uniqueFacetValues(state.plans, (item) => item.class_name),
        state.filters.className,
        '全部班级'
    );
}

function hasAnyFilter() {
    return Boolean(
        state.search.trim()
        || state.filters.scope
        || state.filters.school
        || state.filters.college
        || state.filters.course
        || state.filters.className
        || state.selectedTags.size
        || state.sort !== 'updated_desc'
    );
}

function renderTagFilters() {
    const more = root.querySelector('[data-lp-all-tags]');
    more.hidden = state.tags.length <= 12;
    more.setAttribute('aria-expanded', String(state.allTagsOpen));
    more.textContent = state.allTagsOpen ? '收起标签' : `全部标签（${state.tags.length}）`;
    renderTagButtons({
        container: root.querySelector('[data-lp-tags]'),
        tags: state.allTagsOpen ? state.tags : state.tags.slice(0, 12),
        selectedTags: state.selectedTags,
        dataAttr: 'data-lp-tag-filter',
    });
}

function renderFilterState() {
    renderActiveFilterPills({
        container: root.querySelector('[data-lp-active-filters]'),
        entries: [
            { label: '搜索', value: state.search },
            { label: '范围', value: root.querySelector('[data-lp-filter-scope]')?.selectedOptions?.[0]?.textContent || '' },
            { label: '学校', value: state.filters.school },
            { label: '学院', value: state.filters.college },
            { label: '课程', value: state.filters.course },
            { label: '班级', value: state.filters.className },
            { label: '标签', value: [...state.selectedTags].join(' / ') },
            { label: '排序', value: state.sort === 'updated_desc' ? '' : root.querySelector('[data-lp-sort]')?.selectedOptions?.[0]?.textContent || '' },
        ].filter((entry) => entry.label !== '范围' || state.filters.scope),
    });
    const clearBtn = root.querySelector('[data-lp-clear-filters]');
    if (clearBtn) clearBtn.hidden = !hasAnyFilter();
}

function matchesFilters(plan) {
    const q = normalizeSearchText(state.search);
    if (q) {
        const hay = normalizeSearchText([
            plan.title,
            plan.course_name,
            plan.class_name,
            plan.college,
            plan.school,
            plan.school_name,
            plan.semester_label,
            (plan.tags || []).join(' '),
        ].join(' '));
        if (!hay.includes(q)) return false;
    }
    const f = state.filters.scope;
    if (f === 'mine' && !plan.is_owned) return false;
    else if (f === 'shared' && plan.is_owned) return false;
    else if (f && !['mine', 'shared'].includes(f) && plan.scope_level !== f) return false;
    if (state.filters.school && facetText(plan.school || plan.school_name) !== facetText(state.filters.school)) return false;
    if (state.filters.college && facetText(plan.college) !== facetText(state.filters.college)) return false;
    if (state.filters.course && facetText(plan.course_name) !== facetText(state.filters.course)) return false;
    if (state.filters.className && facetText(plan.class_name) !== facetText(state.filters.className)) return false;
    return hasMatchingSelectedTag(plan.tags, state.selectedTags);
}

function sortPlans(plans) {
    const copy = [...plans];
    switch (state.sort) {
        case 'updated_asc': return copy.sort((a, b) => compareDate(a.updated_at, b.updated_at, 'asc'));
        case 'title_asc': return copy.sort((a, b) => compareText(a.title, b.title, 'asc'));
        case 'title_desc': return copy.sort((a, b) => compareText(a.title, b.title, 'desc'));
        case 'sessions_desc': return copy.sort((a, b) => compareNumber(a.session_count, b.session_count, 'desc') || compareDate(a.updated_at, b.updated_at, 'desc'));
        case 'sessions_asc': return copy.sort((a, b) => compareNumber(a.session_count, b.session_count, 'asc') || compareDate(a.updated_at, b.updated_at, 'desc'));
        default: return plans;
    }
}

function progressText(plan) {
    const p = plan.ai_gen_progress || {};
    const total = Number(p.total || 0);
    const done = Number(p.done || 0);
    const label = p.current_label ? `：${escapeHtml(p.current_label)}` : '';
    if (total > 0) return `第 ${done}/${total} 次课${label}`;
    if (plan.status === 'parsing') return 'AI 正在解析导入文件…';
    if (plan.source_type === 'classroom') return 'AI 正在按课次生成教案…';
    return 'AI 正在生成教案…';
}

function renderFailedActions(plan) {
    if (!plan.can_manage) {
        return `<small>来源教师需处理该失败记录</small>`;
    }
    return `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--danger lq-btn--destructive" data-action="delete" data-id="${plan.id}">删除</button>`;
}

function renderCard(plan) {
    const meta = statusMeta(plan.status);
    const tags = (plan.tags || []).map((t) => `<span class="lp-tag">${escapeHtml(t)}</span>`).join('');
    const sourceBadge = `<span class="lp-source">${SOURCE_LABEL[plan.source_type] || '教案'}</span>`;
    const scopeBadge = `<span class="lp-scope">${escapeHtml(plan.scope_label || '私有')}</span>`;
    const importSummary = renderProcessImportSummary(plan);

    if (isBusy(plan)) {
        const p = plan.ai_gen_progress || {};
        const pct = p.total ? Math.round((Number(p.done || 0) / Number(p.total)) * 100) : 25;
        return `
        <article data-lq-component="surface" class="lq-surface lp-card lp-card--busy ${meta.tone}" data-lp-card="${plan.id}">
            <div class="lp-card__top"><span class="lp-status ${meta.tone}">${meta.label}</span>${sourceBadge}</div>
            <strong class="lp-card__title">${escapeHtml(plan.title)}</strong>
            <div class="lp-progress"><div class="lp-progress__bar" style="width:${pct}%"></div></div>
            <p class="lp-card__busy">${progressText(plan)}</p>
            ${importSummary}
            <div class="lp-card__foot">
                <small>请稍候，可能需要几分钟…</small>
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--ghost lq-btn--ghost" data-action="delete" data-id="${plan.id}">取消并删除</button>
            </div>
        </article>`;
    }

    if (plan.status === 'failed') {
        return `
        <article data-lq-component="surface" class="lq-surface lp-card lp-card--failed" data-lp-card="${plan.id}">
            <div class="lp-card__top"><span class="lp-status is-failed">失败</span>${sourceBadge}</div>
            <strong class="lp-card__title">${escapeHtml(plan.title)}</strong>
            <p class="lp-card__error">${escapeHtml(plan.ai_gen_error || '生成/解析失败')}</p>
            ${importSummary}
            <div class="lp-card__foot">
                ${renderFailedActions(plan)}
            </div>
        </article>`;
    }

    const owner = plan.is_owned ? '' : `<span class="lp-owner">来自 ${escapeHtml(plan.owner_teacher_name || '其他老师')}</span>`;
    const manageActions = plan.can_manage ? `
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-btn" data-action="edit" data-id="${plan.id}">内容编辑</button>
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-btn" data-action="preview" data-id="${plan.id}">预览/导出</button>
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--ghost lq-btn--ghost" data-action="attributes" data-id="${plan.id}">属性</button>
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--ghost lq-btn--ghost" data-action="tags" data-id="${plan.id}">标签</button>
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--danger lq-btn--destructive" data-action="delete" data-id="${plan.id}">删除</button>
    ` : `
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-btn" data-action="preview" data-id="${plan.id}">预览/导出</button>
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--primary lq-btn--prominent" data-action="inherit" data-id="${plan.id}">一键继承</button>
    `;

    return `
        <article data-lq-component="surface" class="lq-surface lp-card" data-lp-card="${plan.id}">
            <div class="lp-card__top"><span class="lp-status ${meta.tone}">${meta.label}</span>${sourceBadge}${scopeBadge}</div>
            <strong class="lp-card__title">${escapeHtml(plan.title)}</strong>
            <div class="lp-card__meta">
                ${plan.course_name ? `<span>${escapeHtml(plan.course_name)}</span>` : ''}
                ${plan.class_name ? `<span>${escapeHtml(plan.class_name)}</span>` : ''}
                <span>${plan.session_count || 0} 次课</span>
            </div>
            ${importSummary}
            ${tags ? `<div class="lp-card__tags">${tags}</div>` : ''}
            <div class="lp-card__foot">
                <small>${owner || ('更新于 ' + escapeHtml(formatDate(plan.updated_at)))}</small>
            </div>
            <div class="lp-card__actions">${manageActions}</div>
        </article>`;
}

function render(resetPage = true) {
    renderFilterState();
    const grid = root.querySelector('[data-lp-grid]');
    const loading = root.querySelector('[data-lp-loading]');
    const empty = root.querySelector('[data-lp-empty]');
    loading.hidden = true;
    const visible = sortPlans(state.plans.filter(matchesFilters));
    const view = processMaterialPage(root, 'lp', visible, resetPage ? 1 : state.page);
    state.page = view.page;
    if (!state.plans.length) {
        grid.innerHTML = '';
        grid.hidden = true;
        empty.hidden = false;
        return;
    }
    empty.hidden = true;
    grid.hidden = false;
    grid.innerHTML = visible.length
        ? view.items.map(renderCard).join('')
        : `<div class="manage-lp__empty" style="grid-column:1/-1">没有符合筛选条件的教案。</div>`;
}

function clearFilters() {
    state.search = '';
    state.filters = { scope: '', school: '', college: '', course: '', className: '' };
    state.selectedTags.clear();
    state.sort = 'updated_desc';
    const search = root.querySelector('[data-lp-search]');
    if (search) search.value = '';
    const scope = root.querySelector('[data-lp-filter-scope]');
    if (scope) scope.value = '';
    const sort = root.querySelector('[data-lp-sort]');
    if (sort) sort.value = state.sort;
    renderFilterControls();
    renderTagFilters();
    render();
}

// ---------------------------------------------------------------------------
// Data
// ---------------------------------------------------------------------------
async function loadPlans() {
    listRequest?.abort();
    const controller = new AbortController();
    listRequest = controller;
    try {
        const data = await apiFetch('/api/lesson-plans', { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]) });
        if (controller.signal.aborted) return;
        state.plans = data.lesson_plans || [];
        state.tags = collectTagCounts(state.plans);
        renderSummary();
        renderFilterControls();
        renderTagFilters();
        render(false);
        root.querySelector('[data-lp-reload]').hidden = true;
        managePolling();
    } catch (err) {
        if (controller.signal.aborted) return;
        root.querySelector('[data-lp-loading]').hidden = true;
        root.querySelector('[data-lp-reload]').hidden = false;
        showToast(err.message || '加载教案失败', 'error');
    } finally {
        if (listRequest === controller) listRequest = null;
    }
}

function managePolling() {
    const hasBusy = state.plans.some(isBusy);
    if (hasBusy && !state.polling) {
        state.polling = setInterval(() => { if (!listRequest) void loadPlans(); }, 4000);
    } else if (!hasBusy && state.polling) {
        clearInterval(state.polling);
        state.polling = null;
    }
}

// ---------------------------------------------------------------------------
// Modals: create blank / generate / import / attributes / tags / preview
// ---------------------------------------------------------------------------
function openCreateBlankModal() {
    const offerings = state.offerings;
    const offeringOptions = ['<option value="">不绑定课堂（手动填写封面）</option>']
        .concat(offerings.map((o) => `<option value="${o.id}">${escapeHtml(o.course_name)} · ${escapeHtml(o.class_name)}</option>`))
        .join('');
    const body = `
        <form data-lp-form-blank class="lp-form">
            <label>教案标题<input data-lq-component="input" class="lq-input" name="title" placeholder="如：服务器配置与管理 教案" required></label>
            <label>绑定课堂（自动带出封面信息，可选）
                <select data-lq-dropdown data-lq-component="select" class="lq-select" name="class_offering_id">${offeringOptions}</select>
            </label>
            <label>课次数量<input data-lq-component="input" class="lq-input" name="session_count" type="number" min="0" max="60" value="16"></label>
            <p class="lp-form__hint">创建后进入编辑器逐项填写；也可改用「按课堂生成」让 AI 自动生成整学期内容。</p>
        </form>`;
    const footer = `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--primary lq-btn--prominent" data-lp-submit>创建并编辑</button>`;
    let createBusy = false;
    const setCreateBusy = (overlay, busy) => {
        createBusy = Boolean(busy);
        setProcessMaterialModalFormBusy(overlay, createBusy);
    };
    openModal('空白新建教案', body, {
        footerHtml: footer,
        onMount: (overlay, close) => {
            const submit = overlay.querySelector('[data-lp-submit]');
            submit.addEventListener('click', async () => {
                if (createBusy || submit.disabled) return;
                const form = overlay.querySelector('[data-lp-form-blank]');
                const fd = new FormData(form);
                const payload = {
                    title: (fd.get('title') || '').trim(),
                    class_offering_id: fd.get('class_offering_id') || null,
                    session_count: Number(fd.get('session_count') || 0),
                };
                if (!payload.title) { showToast('请填写教案标题', 'error'); return; }
                setActionButtonBusy(submit, true, '正在创建…');
                setCreateBusy(overlay, true);
                try {
                    const res = await apiFetch('/api/lesson-plans', { method: 'POST', body: payload });
                    close({ force: true });
                    window.location.href = `/lesson-plan/${res.id}/edit`;
                } catch (err) {
                    showToast(err.message || '创建失败', 'error');
                    setCreateBusy(overlay, false);
                    setActionButtonBusy(submit, false);
                }
            });
        },
        canClose: () => !createBusy,
    });
}

function normalizePlannerSessions(sessions) {
    return (sessions || []).map((session, index) => {
        const schedule = session.schedule && typeof session.schedule === 'object' ? session.schedule : {};
        return {
            ...session,
            client_id: session.client_id || `session-${Date.now()}-${index}`,
            source_type: session.source_type || 'classroom',
            source_session_id: Number(session.source_session_id || session.session_id || 0),
            chapter: session.chapter || session.title || `第 ${index + 1} 次课`,
            title: session.title || session.chapter || `第 ${index + 1} 次课`,
            schedule,
            schedule_text: session.schedule_text || schedule.text || '',
            section_minutes: Number(session.section_minutes || 80),
            source_material_ids: Array.isArray(session.source_material_ids) ? session.source_material_ids : [],
            materials: Array.isArray(session.materials) ? session.materials : [],
            material_summary: session.material_summary || '',
            prompt_hint: session.prompt_hint || '',
            manual_outline: session.manual_outline || '',
        };
    });
}

function plannerSessionContext(session) {
    return [
        session.chapter || session.title || '',
        session.schedule_text || '',
        session.material_summary || session.manual_outline || '',
        session.prompt_hint || '',
    ].filter(Boolean).join('\n').slice(0, 1600);
}

function renderPlannerCourseCard(offering, selectedId) {
    const active = Number(offering.id) === Number(selectedId) ? ' is-active' : '';
    const count = Number(offering.session_count || 0);
    const className = offering.display_class_name || offering.class_name || '';
    const meta = [
        offering.semester_label || '',
        offering.textbook_title ? `教材：${offering.textbook_title}` : '',
        `${count} 次课`,
    ].filter(Boolean).join(' · ');
    return `
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-gen-course${active}" data-offering-id="${offering.id}">
            <strong>${escapeHtml(offering.course_name || '未命名课程')}</strong>
            <span>${escapeHtml(className || '未绑定班级')}</span>
            <small>${escapeHtml(meta)}</small>
        </button>`;
}

function renderPlannerSessionCard(session, index) {
    const materials = (session.materials || []).slice(0, 4)
        .map((item) => `<span>${escapeHtml(item.name || item.material_path || '教学文档')}</span>`)
        .join('');
    const scheduleText = session.schedule_text || session.schedule?.text || '';
    return `
        <article class="lp-gen-session" data-session-key="${escapeHtml(session.client_id)}" draggable="true">
            <div class="lp-gen-session__head">
                <span class="lp-gen-session__grab" title="拖动排序">↕</span>
                <strong>第 ${index + 1} 次课</strong>
                <div class="lp-gen-session__actions">
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--ghost lq-btn--ghost" data-action="move-session" data-dir="-1" title="上移">↑</button>
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--ghost lq-btn--ghost" data-action="move-session" data-dir="1" title="下移">↓</button>
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-link lp-link--danger" data-action="remove-session">删除</button>
                </div>
            </div>
            <div class="lp-gen-session__grid">
                <label>课次主题
                    <input data-lq-component="input" class="lq-input" data-field="chapter" value="${escapeHtml(session.chapter || '')}">
                </label>
                <label>时间/节次
                    <input data-lq-component="input" class="lq-input" data-field="schedule_text" value="${escapeHtml(scheduleText)}" placeholder="第几周、星期、节次">
                </label>
                <label>课时分钟
                    <input data-lq-component="input" class="lq-input" data-field="section_minutes" type="number" min="40" max="240" step="10" value="${Number(session.section_minutes || 80)}">
                </label>
                <label class="lp-form__full">课堂绑定材料摘要
                    <textarea data-lq-component="textarea" class="lq-textarea" data-field="material_summary" rows="3" placeholder="课堂页绑定材料会自动带出摘要，可在此微调">${escapeHtml(session.material_summary || '')}</textarea>
                </label>
                <label class="lp-form__full">给 AI 的课次提示
                    <textarea data-lq-component="textarea" class="lq-textarea" data-field="prompt_hint" data-prompt-pool-key="lesson_plan.session_prompt_hint" rows="2" placeholder="例如：强调组件通信、课堂演示、分层练习">${escapeHtml(session.prompt_hint || '')}</textarea>
                </label>
            </div>
            ${materials ? `<div class="lp-gen-session__materials">${materials}</div>` : ''}
        </article>`;
}

function renderPlannerDetail(plan, offering, loading = false) {
    if (loading) {
        return `<div class="lp-gen-placeholder"><span></span><p>正在读取课堂课次与教学文档...</p></div>`;
    }
    if (!plan) {
        return `<div class="lp-gen-placeholder"><span></span><p>请选择左侧课程</p></div>`;
    }
    const cover = plan.cover || {};
    const classroom = plan.classroom || {};
    const sessions = plan.sessions || [];
    const titleValue = `${cover.course_name || offering?.course_name || '课程'} · ${cover.class_name || offering?.display_class_name || offering?.class_name || '班级'} 教案`;
    const infoItems = [
        ['课程', cover.course_name || offering?.course_name || ''],
        ['班级', cover.class_name || offering?.display_class_name || offering?.class_name || ''],
        ['教师', cover.teacher_name || classroom.teacher_name || ''],
        ['学期', cover.semester_label || offering?.semester_label || classroom.semester_name || ''],
        ['教材', cover.textbook || offering?.textbook_title || classroom.textbook_title || ''],
        ['出版社', cover.publisher || offering?.textbook_publisher || ''],
    ].filter(([, value]) => value);
    const insertOptions = [
        `<option value="${sessions.length}">追加到最后</option>`,
        ...sessions.map((session, index) => `<option value="${index}">插入到第 ${index + 1} 次课前：${escapeHtml(session.chapter || session.title || '')}</option>`),
    ].join('');
    return `
        <div class="lp-gen-detail">
            <div class="lp-gen-detail__top">
                <label>教案标题
                    <input data-lq-component="input" class="lq-input" data-gen-title value="${escapeHtml(titleValue)}">
                </label>
                <div class="lp-gen-detail__meta">
                    ${infoItems.map(([label, value]) => `<span><b>${escapeHtml(label)}</b>${escapeHtml(value)}</span>`).join('')}
                </div>
            </div>
            <div class="lp-gen-sessions-head">
                <div>
                    <strong>${sessions.length} 次课</strong>
                    <small>拖动卡片即可调整生成顺序</small>
                </div>
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--ghost lq-btn--ghost" data-action="reload-plan">重新读取课堂</button>
            </div>
            <div class="lp-gen-session-list" data-gen-session-list>
                ${sessions.map((session, index) => renderPlannerSessionCard(session, index)).join('') || '<div class="lp-gen-empty">该课堂暂无课次，可在下方新增。</div>'}
            </div>
            <div class="lp-gen-add">
                <label>插入位置
                    <select data-lq-dropdown data-lq-component="select" class="lq-select" data-gen-insert-index>${insertOptions}</select>
                </label>
                <label class="lp-form__full">新增课次提示
                    <textarea data-lq-component="textarea" class="lq-textarea" data-gen-new-prompt data-prompt-pool-key="lesson_plan.session_draft" rows="2" placeholder="输入本次课主要内容，AI 会结合前后课次润色成可生成的课次卡片"></textarea>
                </label>
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-btn" data-action="draft-session">新增课次</button>
            </div>
        </div>`;
}

function openGeneratePlannerModal() {
    const offerings = state.offerings;
    if (!offerings.length) {
        showToast('你还没有可用课堂，请先在开设课堂中创建并安排课次。', 'error');
        return;
    }
    const planner = {
        selectedId: Number(offerings[0].id),
        loadingId: null,
        plans: new Map(),
        draggingKey: '',
        submitting: false,
    };
    const body = `
        <div class="lp-gen-planner">
            <aside class="lp-gen-sidebar" data-gen-course-list></aside>
            <section class="lp-gen-main" data-gen-main></section>
        </div>`;
    const footer = `
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--ghost lq-btn--ghost" data-lp-close>取消</button>
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--primary lq-btn--prominent" data-gen-submit>开始生成</button>`;

    function currentOffering() {
        return offerings.find((item) => Number(item.id) === Number(planner.selectedId)) || offerings[0];
    }

    function currentPlan() {
        return planner.plans.get(String(planner.selectedId));
    }

    function applyPlannerInteractiveState(overlay, canSubmit) {
        const loadingCurrent = Number(planner.loadingId) === Number(planner.selectedId);
        const plannerRoot = overlay.querySelector('.lp-gen-planner');
        plannerRoot?.classList.toggle('is-submitting', planner.submitting);
        plannerRoot?.setAttribute('aria-busy', planner.submitting ? 'true' : 'false');

        overlay.querySelectorAll('[data-lp-close], [data-pm-close]').forEach((button) => {
            button.disabled = planner.submitting;
        });
        overlay.querySelectorAll('[data-gen-course-list] button').forEach((button) => {
            button.disabled = planner.submitting;
        });
        overlay.querySelectorAll('[data-gen-main] input, [data-gen-main] select, [data-gen-main] textarea, [data-gen-main] button').forEach((control) => {
            if (planner.submitting) control.disabled = true;
        });
        overlay.querySelectorAll('[data-session-key]').forEach((card) => {
            card.draggable = !planner.submitting;
        });

        const submit = overlay.querySelector('[data-gen-submit]');
        if (submit) submit.disabled = planner.submitting || !canSubmit || loadingCurrent;
    }

    function render(overlay) {
        const courseList = overlay.querySelector('[data-gen-course-list]');
        const main = overlay.querySelector('[data-gen-main]');
        courseList.innerHTML = offerings.map((offering) => renderPlannerCourseCard(offering, planner.selectedId)).join('');
        main.innerHTML = renderPlannerDetail(
            currentPlan(),
            currentOffering(),
            Number(planner.loadingId) === Number(planner.selectedId),
        );
        enhancePromptPoolInputs(main);
        const canSubmit = Boolean(currentPlan()?.sessions?.length);
        applyPlannerInteractiveState(overlay, canSubmit);
    }

    async function loadPlan(overlay, offeringId, { force = false } = {}) {
        if (planner.submitting) return;
        planner.selectedId = Number(offeringId);
        if (!force && planner.plans.has(String(offeringId))) {
            render(overlay);
            return;
        }
        planner.loadingId = Number(offeringId);
        render(overlay);
        try {
            const data = await apiFetch(`/api/lesson-plans/classroom/${offeringId}/generation-plan`);
            data.sessions = normalizePlannerSessions(data.sessions || []);
            planner.plans.set(String(offeringId), data);
        } catch (err) {
            showToast(err.message || '读取课堂生成计划失败', 'error');
        } finally {
            planner.loadingId = null;
            render(overlay);
        }
    }

    function updateSessionField(target) {
        const card = target.closest('[data-session-key]');
        const plan = currentPlan();
        if (!card || !plan) return;
        const session = plan.sessions.find((item) => item.client_id === card.dataset.sessionKey);
        if (!session) return;
        const field = target.dataset.field;
        if (field === 'chapter') {
            session.chapter = target.value;
            session.title = target.value;
        } else if (field === 'schedule_text') {
            session.schedule_text = target.value;
            session.schedule = { ...(session.schedule || {}), text: target.value };
        } else if (field === 'section_minutes') {
            session.section_minutes = Math.max(40, Number(target.value || 80));
        } else if (field === 'material_summary' || field === 'prompt_hint') {
            session[field] = target.value;
        }
    }

    function moveSession(key, delta) {
        const plan = currentPlan();
        if (!plan) return;
        const from = plan.sessions.findIndex((item) => item.client_id === key);
        const to = from + delta;
        if (from < 0 || to < 0 || to >= plan.sessions.length) return;
        const [item] = plan.sessions.splice(from, 1);
        plan.sessions.splice(to, 0, item);
    }

    function payloadSessions(plan) {
        return (plan.sessions || []).map((session, index) => ({
            client_id: session.client_id,
            index: index + 1,
            source_type: session.source_type || 'classroom',
            source_session_id: Number(session.source_session_id || 0),
            chapter: session.chapter || session.title || `第 ${index + 1} 次课`,
            title: session.title || session.chapter || `第 ${index + 1} 次课`,
            schedule: session.schedule || {},
            schedule_text: session.schedule_text || session.schedule?.text || '',
            section_minutes: Number(session.section_minutes || 80),
            source_material_ids: Array.isArray(session.source_material_ids) ? session.source_material_ids : [],
            material_summary: session.material_summary || '',
            prompt_hint: session.prompt_hint || '',
            manual_outline: session.manual_outline || '',
            content: session.content || '',
        }));
    }

    openModal('按课堂生成整学期教案', body, {
        footerHtml: footer,
        wide: true,
        onMount: (overlay, close) => {
            render(overlay);
            loadPlan(overlay, planner.selectedId);

            overlay.addEventListener('click', async (e) => {
                if (planner.submitting) return;
                const offeringBtn = e.target.closest('[data-offering-id]');
                if (offeringBtn) {
                    await loadPlan(overlay, Number(offeringBtn.dataset.offeringId));
                    return;
                }
                const actionBtn = e.target.closest('[data-action]');
                if (!actionBtn) return;
                const action = actionBtn.dataset.action;
                if (action === 'reload-plan') {
                    await loadPlan(overlay, planner.selectedId, { force: true });
                    return;
                }
                const card = actionBtn.closest('[data-session-key]');
                if (action === 'remove-session' && card) {
                    const plan = currentPlan();
                    plan.sessions = plan.sessions.filter((item) => item.client_id !== card.dataset.sessionKey);
                    render(overlay);
                    return;
                }
                if (action === 'move-session' && card) {
                    moveSession(card.dataset.sessionKey, Number(actionBtn.dataset.dir || 0));
                    render(overlay);
                    return;
                }
                if (action === 'draft-session') {
                    if (actionBtn.disabled) return;
                    const plan = currentPlan();
                    const promptEl = overlay.querySelector('[data-gen-new-prompt]');
                    const prompt = (promptEl?.value || '').trim();
                    if (!plan || !prompt) {
                        showToast('请先输入新增课次的主要内容。', 'error');
                        return;
                    }
                    const insertIndex = Math.min(
                        plan.sessions.length,
                        Math.max(0, Number(overlay.querySelector('[data-gen-insert-index]')?.value || plan.sessions.length)),
                    );
                    setActionButtonBusy(actionBtn, true, '正在新增…');
                    try {
                        const data = await apiFetch(`/api/lesson-plans/classroom/${planner.selectedId}/session-draft`, {
                            method: 'POST',
                            body: {
                                prompt,
                                previous_context: insertIndex > 0 ? plannerSessionContext(plan.sessions[insertIndex - 1]) : '',
                                next_context: insertIndex < plan.sessions.length ? plannerSessionContext(plan.sessions[insertIndex]) : '',
                            },
                        });
                        const [draft] = normalizePlannerSessions([data.session || {}]);
                        draft.source_type = 'manual';
                        draft.source_session_id = 0;
                        plan.sessions.splice(insertIndex, 0, draft);
                        try { await recordPromptForInput(promptEl, prompt); } catch (_) { /* prompt pool recording is best effort */ }
                        if (promptEl) promptEl.value = '';
                        render(overlay);
                    } catch (err) {
                        showToast(err.message || '新增课次失败', 'error');
                    } finally {
                        setActionButtonBusy(actionBtn, false);
                    }
                    return;
                }
            });

            overlay.addEventListener('input', (e) => {
                if (planner.submitting) return;
                if (e.target.matches('[data-field]')) updateSessionField(e.target);
            });
            overlay.addEventListener('change', (e) => {
                if (planner.submitting) return;
                if (e.target.matches('[data-field]')) updateSessionField(e.target);
            });
            overlay.addEventListener('dragstart', (e) => {
                if (planner.submitting) {
                    e.preventDefault();
                    return;
                }
                const card = e.target.closest('[data-session-key]');
                if (!card) return;
                planner.draggingKey = card.dataset.sessionKey;
                card.classList.add('is-dragging');
                e.dataTransfer.effectAllowed = 'move';
            });
            overlay.addEventListener('dragover', (e) => {
                if (planner.submitting) return;
                if (planner.draggingKey && e.target.closest('[data-session-key]')) e.preventDefault();
            });
            overlay.addEventListener('drop', (e) => {
                if (planner.submitting) return;
                const target = e.target.closest('[data-session-key]');
                const plan = currentPlan();
                if (!target || !plan || !planner.draggingKey || target.dataset.sessionKey === planner.draggingKey) return;
                e.preventDefault();
                const from = plan.sessions.findIndex((item) => item.client_id === planner.draggingKey);
                const to = plan.sessions.findIndex((item) => item.client_id === target.dataset.sessionKey);
                if (from >= 0 && to >= 0) {
                    const [item] = plan.sessions.splice(from, 1);
                    plan.sessions.splice(to, 0, item);
                    render(overlay);
                }
            });
            overlay.addEventListener('dragend', () => {
                planner.draggingKey = '';
                overlay.querySelectorAll('.is-dragging').forEach((item) => item.classList.remove('is-dragging'));
            });
            overlay.querySelector('[data-gen-submit]').addEventListener('click', async () => {
                if (planner.submitting) return;
                const plan = currentPlan();
                if (!plan || !plan.sessions.length) {
                    showToast('请至少保留 1 次课。', 'error');
                    return;
                }
                const title = (overlay.querySelector('[data-gen-title]')?.value || '').trim();
                const submit = overlay.querySelector('[data-gen-submit]');
                if (submit.disabled) return;
                planner.submitting = true;
                render(overlay);
                setActionButtonBusy(submit, true, '正在生成…');
                try {
                    await apiFetch('/api/lesson-plans/generate', {
                        method: 'POST',
                        body: {
                            class_offering_id: Number(planner.selectedId),
                            title,
                            sessions: payloadSessions(plan),
                        },
                    });
                    try { await recordPromptPoolInputs(overlay); } catch (_) { /* prompt pool recording is best effort */ }
                    close({ force: true });
                    showToast('已开始分课次生成，列表中会显示进度。', 'success');
                    loadPlans();
                } catch (err) {
                    showToast(err.message || '启动生成失败', 'error');
                    setActionButtonBusy(submit, false);
                    planner.submitting = false;
                    render(overlay);
                }
            });
        },
        canClose: () => !planner.submitting,
    });
}

function renderImportRetryNote(id) {
    if (!id) return '';
    const plan = state.plans.find((item) => String(item.id) === String(id));
    const sourceTitle = plan?.import_summary?.source_file_title || plan?.title || '这条失败记录';
    return `
        <div class="lp-import-retry-note" role="note">
            <strong>重新上传模式</strong>
            <span>本次会新建一条解析任务，不会覆盖「${escapeHtml(sourceTitle)}」；新任务成功后，可返回列表删除旧失败记录。</span>
        </div>`;
}

function openImportModal({ retryingFailedId = null } = {}) {
    const retryNote = renderImportRetryNote(retryingFailedId);
    const body = `
        <div class="lp-import">
            ${retryNote}
            <div class="lp-dropzone" data-lp-dropzone>
                <p>拖拽文件到此处，或<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-link" data-lp-pick>点击选择文件</button></p>
                <small>${escapeHtml(PROCESS_DOCUMENT_IMPORT_FORMAT_HINT)} 单文件 ≤ 30MB，最多 8 个。</small>
                <input data-lq-component="file" class="lq-native-file" type="file" data-lp-file multiple hidden
                       accept="${PROCESS_DOCUMENT_IMPORT_ACCEPT}">
            </div>
            <div class="lp-import-policy" data-lp-import-policy>
                <strong>解析后保留</strong>
                <span>课次安排、讲授/PBL 表格、小结与作业会进入结构化教案，便于继续预览和导出。</span>
            </div>
            <ul class="lp-filelist" data-lp-filelist></ul>
            <div class="lp-import-selection" id="lp-import-selection-status" data-lp-import-selection>
                <span id="lp-import-selection-message" class="lp-import-selection__message" data-selection-message role="status" aria-live="polite">尚未选择文件，请先选择要导入解析的文件。</span>
            </div>
            <label class="lp-form__full">给 AI 的额外提示（可选）
                <textarea data-lq-component="textarea" class="lq-textarea" data-lp-extra data-prompt-pool-key="lesson_plan.import" rows="3" placeholder="如：这是 Linux 课程教案，请重点保留每节课的 PBL 表格与作业分层。"></textarea>
            </label>
            <p class="lp-form__hint">点击导入后将调用<strong>思考 + 多模态 AI</strong>解析，可能需要几分钟。窗口会关闭并在列表中以占位卡显示「解析中」，完成后自动出现。</p>
        </div>`;
    const footer = `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--primary lq-btn--prominent" data-lp-submit aria-describedby="lp-import-selection-message">开始导入解析</button>`;
    let importBusy = false;
    const setImportBusy = (overlay, busy) => {
        importBusy = Boolean(busy);
        setProcessMaterialImportBusyState(overlay, importBusy);
    };
    openModal(retryingFailedId ? '重新上传教案文件' : '导入教案文件', body, {
        footerHtml: footer,
        onMount: (overlay, close) => {
            const promptInput = overlay.querySelector('[data-lp-extra]');
            enhancePromptPoolInput(promptInput);
            const submit = overlay.querySelector('[data-lp-submit]');
            const filePicker = setupProcessMaterialImportPicker({
                overlay,
                inputSelector: '[data-lp-file]',
                pickSelector: '[data-lp-pick]',
                listSelector: '[data-lp-filelist]',
                dropzoneSelector: '[data-lp-dropzone]',
                selectionSelector: '[data-lp-import-selection]',
                submitSelector: '[data-lp-submit]',
                showToast,
            });
            submit.addEventListener('click', async () => {
                if (submit.disabled) return;
                if (!filePicker.hasFiles()) {
                    showToast('请先选择文件', 'error');
                    filePicker.updateSubmitState();
                    return;
                }
                const fd = new FormData();
                filePicker.getFiles().forEach((f) => fd.append('files', f));
                fd.append('extra_prompt', overlay.querySelector('[data-lp-extra]').value || '');
                setImportBusy(overlay, true);
                setActionButtonBusy(submit, true, '正在解析…');
                filePicker.updateSubmitState();
                try {
                    await apiFetch('/api/lesson-plans/import', { method: 'POST', body: fd });
                    try { await recordPromptForInput(promptInput); } catch (_) { /* prompt pool recording is best effort */ }
                    close({ force: true });
                    showToast(
                        retryingFailedId
                            ? '已重新上传并开始解析，原失败记录仍保留，可稍后删除。'
                            : '已开始解析，列表中将显示进度。',
                        'success',
                    );
                    loadPlans();
                } catch (err) {
                    showToast(err.message || '导入失败', 'error');
                    setActionButtonBusy(submit, false);
                    setImportBusy(overlay, false);
                    filePicker.updateSubmitState();
                }
            });
        },
        canClose: () => !importBusy,
    });
}

async function openAttributesModal(id) {
    let data;
    try { data = await apiFetch(`/api/lesson-plans/${id}/attributes`); }
    catch (err) { showToast(err.message || '读取属性失败', 'error'); return; }
    const scopeOptions = (data.scope_options || state.scopeOptions)
        .map((o) => `<option value="${o.value}"${o.value === data.scope_level ? ' selected' : ''}>${escapeHtml(o.label)}</option>`)
        .join('');
    const body = `
        <form data-lp-form-attr class="lp-form">
            <label>教案标题<input data-lq-component="input" class="lq-input" name="title" value="${escapeHtml(data.title || '')}"></label>
            <label>公开范围
                <select data-lq-dropdown data-lq-component="select" class="lq-select" name="scope_level">${scopeOptions}</select>
            </label>
            <p class="lp-form__hint">默认私有；公开后其他老师可在自己的教案库一键继承。</p>
        </form>`;
    const footer = `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--primary lq-btn--prominent" data-lp-submit>保存</button>`;
    let modalBusy = false;
    const setModalBusy = (overlay, busy) => {
        modalBusy = Boolean(busy);
        setProcessMaterialModalFormBusy(overlay, modalBusy);
    };
    openModal('教案属性', body, {
        footerHtml: footer,
        onMount: (overlay, close) => {
            const submit = overlay.querySelector('[data-lp-submit]');
            submit.addEventListener('click', async () => {
                if (modalBusy || submit.disabled) return;
                const fd = new FormData(overlay.querySelector('[data-lp-form-attr]'));
                setActionButtonBusy(submit, true, '正在保存…');
                setModalBusy(overlay, true);
                try {
                    await apiFetch(`/api/lesson-plans/${id}/attributes`, {
                        method: 'PATCH',
                        body: { title: (fd.get('title') || '').trim(), scope_level: fd.get('scope_level') },
                    });
                    close({ force: true });
                    showToast('已保存', 'success');
                    loadPlans();
                } catch (err) {
                    showToast(err.message || '保存失败', 'error');
                    setModalBusy(overlay, false);
                    setActionButtonBusy(submit, false);
                }
            });
        },
        canClose: () => !modalBusy,
    });
}

async function openTagsModal(id) {
    const plan = state.plans.find((p) => p.id === id);
    const current = (plan?.tags || []).join('、');
    const body = `
        <form data-lp-form-tags class="lp-form">
            <label>标签（用、或逗号分隔）
                <input data-lq-component="input" class="lq-input" name="tags" value="${escapeHtml(current)}" placeholder="如：Linux、专业核心、2025秋">
            </label>
        </form>`;
    const footer = `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--primary lq-btn--prominent" data-lp-submit>保存标签</button>`;
    let modalBusy = false;
    const setModalBusy = (overlay, busy) => {
        modalBusy = Boolean(busy);
        setProcessMaterialModalFormBusy(overlay, modalBusy);
    };
    openModal('设置标签', body, {
        footerHtml: footer,
        onMount: (overlay, close) => {
            const submit = overlay.querySelector('[data-lp-submit]');
            submit.addEventListener('click', async () => {
                if (modalBusy || submit.disabled) return;
                const raw = new FormData(overlay.querySelector('[data-lp-form-tags]')).get('tags') || '';
                const tags = raw.split(/[、,，\s]+/).map((t) => t.trim()).filter(Boolean);
                setActionButtonBusy(submit, true, '正在保存…');
                setModalBusy(overlay, true);
                try {
                    await apiFetch(`/api/lesson-plans/${id}/tags`, { method: 'PUT', body: { tags } });
                    close({ force: true });
                    showToast('标签已更新', 'success');
                    loadPlans();
                } catch (err) {
                    showToast(err.message || '保存失败', 'error');
                    setModalBusy(overlay, false);
                    setActionButtonBusy(submit, false);
                }
            });
        },
        canClose: () => !modalBusy,
    });
}

function openPreviewModal(id) {
    const plan = state.plans.find((p) => p.id === id);
    const title = plan ? plan.title : '教案预览';
    const body = `
        <div class="lp-preview">
            <div class="lp-preview__bar">
                <span>导出：</span>
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-btn" data-process-export-url="/api/lesson-plans/${id}/export?fmt=docx" data-process-export-label="Word">Word (.docx)</button>
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-btn" data-process-export-url="/api/lesson-plans/${id}/export?fmt=pdf" data-process-export-label="PDF">PDF</button>
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-btn" data-process-export-url="/api/lesson-plans/${id}/export?fmt=png" data-process-export-label="PNG">PNG</button>
                <a data-lq-component="button" class="lq-btn lq-btn--sm lp-btn lp-btn--ghost lq-btn--ghost" href="/lesson-plan/${id}/preview" target="_blank" rel="noopener">在新标签页打开</a>
            </div>
            <iframe class="lp-preview__frame" src="/lesson-plan/${id}/preview" title="教案预览"></iframe>
        </div>`;
    openModal(`${title} · 渲染预览`, body, {
        wide: true,
        onMount: (overlay) => bindProcessMaterialExportDownloadActions(overlay, showToast, { saved: false }),
    });
}

async function inheritPlan(id, trigger) {
    if (trigger?.disabled) return;
    const confirmed = await openProcessMaterialConfirm({
        title: '继承公开教案',
        message: '将这份公开教案继承为你的私有教案？',
        detail: '继承后封面会替换为你的信息，内容可继续自行调整。',
        confirmText: '确认继承',
    });
    if (!confirmed) return;
    setActionButtonBusy(trigger, true, '正在继承…');
    try {
        const res = await apiFetch(`/api/lesson-plans/${id}/inherit`, { method: 'POST' });
        showToast('已继承到你的教案库', 'success');
        window.location.href = `/lesson-plan/${res.id}/edit`;
    } catch (err) {
        showToast(err.message || '继承失败', 'error');
        setActionButtonBusy(trigger, false);
    }
}

async function retryPlan(id, trigger) {
    if (trigger?.disabled) return;
    setActionButtonBusy(trigger, true, '正在重试…');
    try {
        await apiFetch(`/api/lesson-plans/${id}/retry`, { method: 'POST' });
        showToast('已重新开始', 'success');
        await refreshProcessMaterialActionList(trigger, loadPlans, showListRefreshWarning);
    } catch (err) {
        showToast(err.message || '重试失败', 'error');
        setActionButtonBusy(trigger, false);
    }
}

async function deletePlan(id, trigger) {
    if (trigger?.disabled) return;
    const confirmed = await openProcessMaterialConfirm({
        title: '删除教案',
        message: '确定删除该教案？',
        detail: '删除后无法恢复，已生成的预览和导出入口也会一并失效。',
        confirmText: '删除',
        tone: 'danger',
    });
    if (!confirmed) return;
    setActionButtonBusy(trigger, true, '正在删除…');
    try {
        await apiFetch(`/api/lesson-plans/${id}`, { method: 'DELETE' });
        showToast('已删除', 'success');
        await refreshProcessMaterialActionList(trigger, loadPlans, showListRefreshWarning);
    } catch (err) {
        showToast(err.message || '删除失败', 'error');
        setActionButtonBusy(trigger, false);
    }
}

// ---------------------------------------------------------------------------
// Events
// ---------------------------------------------------------------------------
function bindEvents() {
    document.addEventListener('click', async (e) => {
        if (e.target.closest('[data-lp-create-blank]')) {
            e.preventDefault();
            void offeringPicker.open(offerings => { state.offerings = offerings; openCreateBlankModal(); });
            return;
        }
        if (e.target.closest('[data-lp-generate-open]')) {
            e.preventDefault();
            void offeringPicker.open(offerings => { state.offerings = offerings; openGeneratePlannerModal(); });
            return;
        }
        if (e.target.closest('[data-lp-import-open]')) {
            offeringPicker.cancel();
            e.preventDefault();
            openImportModal();
        }
    });

    const search = root.querySelector('[data-lp-search]');
    const searchPlans = () => { state.search = search.value; render(); };
    search.addEventListener('input', event => { if (!event.isComposing) searchPlans(); });
    search.addEventListener('compositionend', searchPlans);
    root.querySelector('[data-lp-prev]').addEventListener('click', () => { state.page--; render(false); });
    root.querySelector('[data-lp-next]').addEventListener('click', () => { state.page++; render(false); });
    root.querySelector('[data-lp-reload]').addEventListener('click', loadPlans);
    root.querySelector('[data-lp-all-tags]').addEventListener('click', () => {
        state.allTagsOpen = !state.allTagsOpen;
        renderTagFilters();
    });
    root.querySelector('[data-lp-filter-scope]').addEventListener('change', (e) => { state.filters.scope = e.target.value; render(); });
    root.querySelector('[data-lp-filter-school]').addEventListener('change', (e) => { state.filters.school = normalizeFacetValue(e.target.value); render(); });
    root.querySelector('[data-lp-filter-college]').addEventListener('change', (e) => { state.filters.college = normalizeFacetValue(e.target.value); render(); });
    root.querySelector('[data-lp-filter-course]').addEventListener('change', (e) => { state.filters.course = normalizeFacetValue(e.target.value); render(); });
    root.querySelector('[data-lp-filter-class]').addEventListener('change', (e) => { state.filters.className = normalizeFacetValue(e.target.value); render(); });
    root.querySelector('[data-lp-sort]').addEventListener('change', (e) => { state.sort = e.target.value; render(); });
    root.querySelector('[data-lp-clear-filters]').addEventListener('click', clearFilters);
    root.querySelector('[data-lp-tags]').addEventListener('click', (e) => {
        const btn = e.target.closest('[data-lp-tag-filter]');
        if (!btn) return;
        const tag = normalizeFacetValue(btn.dataset.lpTagFilter);
        if (!tag) return;
        if (state.selectedTags.has(tag)) state.selectedTags.delete(tag);
        else state.selectedTags.add(tag);
        renderTagFilters();
        render();
    });

    root.querySelector('[data-lp-grid]').addEventListener('click', (e) => {
        const btn = e.target.closest('[data-action]');
        if (!btn) return;
        offeringPicker.cancel();
        const id = btn.dataset.id;
        switch (btn.dataset.action) {
            case 'edit': window.location.href = `/lesson-plan/${id}/edit`; break;
            case 'preview': openPreviewModal(id); break;
            case 'attributes': openAttributesModal(id); break;
            case 'tags': openTagsModal(id); break;
            case 'delete': deletePlan(id, btn); break;
            case 'retry': retryPlan(id, btn); break;
            case 'import-again': openImportModal({ retryingFailedId: id }); break;
            case 'inherit': inheritPlan(id, btn); break;
        }
    });
}

function boot() {
    if (!root) return;
    try {
        const bootEl = document.getElementById('lesson-plan-boot');
        const data = bootEl ? JSON.parse(bootEl.textContent) : {};
        state.scopeOptions = data.scope_options || [];
    } catch (_) { /* ignore boot parse errors */ }
    bindEvents();
    loadPlans();
}

boot();
