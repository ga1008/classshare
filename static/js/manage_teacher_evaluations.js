import { apiFetch } from './api.js';
import { createProcessMaterialOfferingPicker, processMaterialPage } from './process_material_library.js';
import { showToast, escapeHtml, formatDate } from './ui.js';
import { openTreeSelectFormModal } from './tree_select_form_modal.js';
import { enhancePromptPoolInput, recordPromptForInput } from './prompt_pool.js';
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
    buildProcessMaterialOfferingTree,
    formatProcessMaterialOfferingOptionLabel,
    getProcessMaterialClassDisplayName,
} from './process_material_offering_tree.js';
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
    evaluations: [],
    offerings: [],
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
const offeringPicker = createProcessMaterialOfferingPicker('/manage/archive/teacher-evaluations/offerings');

const STATUS_META = {
    draft: { label: '草稿', tone: 'is-draft' },
    ready: { label: '可用', tone: 'is-ready' },
    generating: { label: '生成中', tone: 'is-busy' },
    parsing: { label: '解析中', tone: 'is-busy' },
    failed: { label: '失败', tone: 'is-failed' },
};

const SOURCE_LABEL = { blank: '表单新建', classroom: '按班级生成', import: '导入解析' };
const RATING_TONE = { 优秀: 'is-ready', 良好: 'is-ready', 一般: 'is-draft', 较差: 'is-failed' };

const root = document.querySelector('[data-te-root]');

function statusMeta(status) {
    return STATUS_META[status] || STATUS_META.draft;
}

function isBusy(evaluation) {
    return evaluation.status === 'generating' || evaluation.status === 'parsing';
}

function showListRefreshWarning(err) {
    showToast(err?.message || '操作已完成，但列表刷新失败，请手动刷新页面确认最新状态。', 'warning');
}

// ---------------------------------------------------------------------------
// Rendering
// ---------------------------------------------------------------------------
function renderSummary() {
    const summaryEl = root.querySelector('[data-te-summary]');
    const total = state.evaluations.length;
    const mine = state.evaluations.filter((p) => p.is_owned).length;
    const busy = state.evaluations.filter(isBusy).length;
    const shared = state.evaluations.filter((p) => !p.is_owned).length;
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
        root.querySelector('[data-te-filter-school]'),
        uniqueFacetValues(state.evaluations, (item) => item.school || item.school_name),
        state.filters.school,
        '全部学校'
    );
    renderFacetOptions(
        root.querySelector('[data-te-filter-college]'),
        uniqueFacetValues(state.evaluations, (item) => item.college),
        state.filters.college,
        '全部学院'
    );
    renderFacetOptions(
        root.querySelector('[data-te-filter-course]'),
        uniqueFacetValues(state.evaluations, (item) => item.course_name),
        state.filters.course,
        '全部课程'
    );
    renderFacetOptions(
        root.querySelector('[data-te-filter-class]'),
        uniqueFacetValues(state.evaluations, (item) => item.class_name),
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
    const more = root.querySelector('[data-te-all-tags]');
    more.hidden = state.tags.length <= 12;
    more.setAttribute('aria-expanded', String(state.allTagsOpen));
    more.textContent = state.allTagsOpen ? '收起标签' : `全部标签（${state.tags.length}）`;
    renderTagButtons({
        container: root.querySelector('[data-te-tags]'),
        tags: state.allTagsOpen ? state.tags : state.tags.slice(0, 12),
        selectedTags: state.selectedTags,
        dataAttr: 'data-te-tag-filter',
    });
}

function renderFilterState() {
    renderActiveFilterPills({
        container: root.querySelector('[data-te-active-filters]'),
        entries: [
            { label: '搜索', value: state.search },
            { label: '范围', value: root.querySelector('[data-te-filter-scope]')?.selectedOptions?.[0]?.textContent || '' },
            { label: '学校', value: state.filters.school },
            { label: '学院', value: state.filters.college },
            { label: '课程', value: state.filters.course },
            { label: '班级', value: state.filters.className },
            { label: '标签', value: [...state.selectedTags].join(' / ') },
            { label: '排序', value: state.sort === 'updated_desc' ? '' : root.querySelector('[data-te-sort]')?.selectedOptions?.[0]?.textContent || '' },
        ].filter((entry) => entry.label !== '范围' || state.filters.scope),
    });
    const clearBtn = root.querySelector('[data-te-clear-filters]');
    if (clearBtn) clearBtn.hidden = !hasAnyFilter();
}

function matchesFilters(evaluation) {
    const q = state.search.trim().toLowerCase();
    if (q) {
        const hay = [
            evaluation.title,
            evaluation.course_name,
            evaluation.class_name,
            evaluation.college,
            evaluation.school,
            evaluation.school_name,
            evaluation.semester_label,
            (evaluation.tags || []).join(' '),
        ]
            .join(' ').toLowerCase();
        if (!hay.includes(q)) return false;
    }
    const f = state.filters.scope;
    if (f === 'mine' && !evaluation.is_owned) return false;
    else if (f === 'shared' && evaluation.is_owned) return false;
    else if (f && !['mine', 'shared'].includes(f) && evaluation.scope_level !== f) return false;
    if (state.filters.school && facetText(evaluation.school || evaluation.school_name) !== facetText(state.filters.school)) return false;
    if (state.filters.college && facetText(evaluation.college) !== facetText(state.filters.college)) return false;
    if (state.filters.course && facetText(evaluation.course_name) !== facetText(state.filters.course)) return false;
    if (state.filters.className && facetText(evaluation.class_name) !== facetText(state.filters.className)) return false;
    return hasMatchingSelectedTag(evaluation.tags, state.selectedTags);
}

function sortEvaluations(evaluations) {
    const copy = [...evaluations];
    switch (state.sort) {
        case 'updated_asc': return copy.sort((a, b) => compareDate(a.updated_at, b.updated_at, 'asc'));
        case 'score_desc': return copy.sort((a, b) => compareNumber(a.score_total, b.score_total, 'desc') || compareDate(a.updated_at, b.updated_at, 'desc'));
        case 'score_asc': return copy.sort((a, b) => compareNumber(a.score_total, b.score_total, 'asc') || compareDate(a.updated_at, b.updated_at, 'desc'));
        case 'title_asc': return copy.sort((a, b) => compareText(a.title, b.title, 'asc'));
        case 'title_desc': return copy.sort((a, b) => compareText(a.title, b.title, 'desc'));
        default: return evaluations;
    }
}

function progressText(evaluation) {
    const p = evaluation.ai_gen_progress || {};
    const label = p.current_label ? escapeHtml(p.current_label) : '';
    if (label) return label;
    if (evaluation.status === 'parsing') return 'AI 正在解析导入文件…';
    if (evaluation.source_type === 'classroom') return 'AI 正在根据课堂资料生成教师评学表…';
    return 'AI 正在生成教师评学表…';
}

function ratingBadge(evaluation) {
    const rating = evaluation.rating;
    if (rating) {
        const tone = RATING_TONE[rating] || 'is-draft';
        return `<span class="lp-status ${tone}" title="综合评价（总分 ${evaluation.score_total || 0}）">${escapeHtml(rating)} · ${evaluation.score_total || 0}</span>`;
    }
    if (evaluation.is_complete === false) {
        return `<span class="lp-status is-draft" title="尚未填写完整">待完善</span>`;
    }
    return '';
}

function renderFailedActions(evaluation) {
    if (!evaluation.can_manage) {
        return `<small>来源教师需处理该失败记录</small>`;
    }
    return `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--danger lq-btn--destructive" data-action="delete" data-id="${evaluation.id}">删除</button>`;
}

function renderCard(evaluation) {
    const meta = statusMeta(evaluation.status);
    const tags = (evaluation.tags || []).map((t) => `<span class="lp-tag">${escapeHtml(t)}</span>`).join('');
    const sourceBadge = `<span class="lp-source">${SOURCE_LABEL[evaluation.source_type] || '评学表'}</span>`;
    const scopeBadge = `<span class="lp-scope">${escapeHtml(evaluation.scope_label || '私有')}</span>`;
    const importSummary = renderProcessImportSummary(evaluation);

    if (isBusy(evaluation)) {
        const p = evaluation.ai_gen_progress || {};
        const pct = p.total ? Math.round((Number(p.done || 0) / Number(p.total)) * 100) : 35;
        return `
        <article data-lq-component="surface" class="lq-surface lp-card lp-card--busy ${meta.tone}" data-te-card="${evaluation.id}">
            <div class="lp-card__top"><span class="lp-status ${meta.tone}">${meta.label}</span>${sourceBadge}</div>
            <strong class="lp-card__title">${escapeHtml(evaluation.title)}</strong>
            <div class="lp-progress"><div class="lp-progress__bar" style="width:${pct}%"></div></div>
            <p class="lp-card__busy">${progressText(evaluation)}</p>
            ${importSummary}
            <div class="lp-card__foot">
                <small>请稍候，可能需要一会儿…</small>
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--ghost lq-btn--ghost" data-action="delete" data-id="${evaluation.id}">取消并删除</button>
            </div>
        </article>`;
    }

    if (evaluation.status === 'failed') {
        return `
        <article data-lq-component="surface" class="lq-surface lp-card lp-card--failed" data-te-card="${evaluation.id}">
            <div class="lp-card__top"><span class="lp-status is-failed">失败</span>${sourceBadge}</div>
            <strong class="lp-card__title">${escapeHtml(evaluation.title)}</strong>
            <p class="lp-card__error">${escapeHtml(evaluation.ai_gen_error || '生成/解析失败')}</p>
            ${importSummary}
            <div class="lp-card__foot">
                ${renderFailedActions(evaluation)}
            </div>
        </article>`;
    }

    const owner = evaluation.is_owned ? '' : `<span class="lp-owner">来自 ${escapeHtml(evaluation.owner_teacher_name || '其他老师')}</span>`;
    const manageActions = evaluation.can_manage ? `
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-btn" data-action="edit" data-id="${evaluation.id}">编辑</button>
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-btn" data-action="preview" data-id="${evaluation.id}">预览/导出</button>
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--ghost lq-btn--ghost" data-action="attributes" data-id="${evaluation.id}">属性</button>
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--ghost lq-btn--ghost" data-action="tags" data-id="${evaluation.id}">标签</button>
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--danger lq-btn--destructive" data-action="delete" data-id="${evaluation.id}">删除</button>
    ` : `
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-btn" data-action="preview" data-id="${evaluation.id}">预览/导出</button>
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--primary lq-btn--prominent" data-action="inherit" data-id="${evaluation.id}">一键继承</button>
    `;

    return `
        <article data-lq-component="surface" class="lq-surface lp-card" data-te-card="${evaluation.id}">
            <div class="lp-card__top"><span class="lp-status ${meta.tone}">${meta.label}</span>${sourceBadge}${scopeBadge}${ratingBadge(evaluation)}</div>
            <strong class="lp-card__title">${escapeHtml(evaluation.title)}</strong>
            <div class="lp-card__meta">
                ${evaluation.course_name ? `<span>${escapeHtml(evaluation.course_name)}</span>` : ''}
                ${evaluation.class_name ? `<span>${escapeHtml(evaluation.class_name)}</span>` : ''}
                ${evaluation.college ? `<span>${escapeHtml(evaluation.college)}</span>` : ''}
                ${evaluation.semester_label ? `<span>${escapeHtml(evaluation.semester_label)}</span>` : ''}
            </div>
            ${importSummary}
            ${tags ? `<div class="lp-card__tags">${tags}</div>` : ''}
            <div class="lp-card__foot">
                <small>${owner || ('更新于 ' + escapeHtml(formatDate(evaluation.updated_at)))}</small>
            </div>
            <div class="lp-card__actions">${manageActions}</div>
        </article>`;
}

function render(resetPage = true) {
    renderFilterState();
    const grid = root.querySelector('[data-te-grid]');
    const loading = root.querySelector('[data-te-loading]');
    const empty = root.querySelector('[data-te-empty]');
    loading.hidden = true;
    const visible = sortEvaluations(state.evaluations.filter(matchesFilters));
    const view = processMaterialPage(root, 'te', visible, resetPage ? 1 : state.page);
    state.page = view.page;
    if (!state.evaluations.length) {
        grid.innerHTML = '';
        grid.hidden = true;
        empty.hidden = false;
        return;
    }
    empty.hidden = true;
    grid.hidden = false;
    grid.innerHTML = visible.length
        ? view.items.map(renderCard).join('')
        : `<div class="manage-lp__empty" style="grid-column:1/-1">没有符合筛选条件的教师评学表。</div>`;
}

function clearFilters() {
    state.search = '';
    state.filters = { scope: '', school: '', college: '', course: '', className: '' };
    state.selectedTags.clear();
    state.sort = 'updated_desc';
    const search = root.querySelector('[data-te-search]');
    if (search) search.value = '';
    const scope = root.querySelector('[data-te-filter-scope]');
    if (scope) scope.value = '';
    const sort = root.querySelector('[data-te-sort]');
    if (sort) sort.value = state.sort;
    renderFilterControls();
    renderTagFilters();
    render();
}

// ---------------------------------------------------------------------------
// Data
// ---------------------------------------------------------------------------
async function loadEvaluations() {
    listRequest?.abort();
    const controller = new AbortController();
    listRequest = controller;
    try {
        const data = await apiFetch('/api/teacher-evaluations', { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]) });
        if (controller.signal.aborted) return;
        state.evaluations = data.teacher_evaluations || [];
        state.tags = collectTagCounts(state.evaluations);
        renderSummary();
        renderFilterControls();
        renderTagFilters();
        render(false);
        root.querySelector('[data-te-reload]').hidden = true;
        managePolling();
    } catch (err) {
        if (controller.signal.aborted) return;
        root.querySelector('[data-te-loading]').hidden = true;
        root.querySelector('[data-te-reload]').hidden = false;
        showToast(err.message || '加载教师评学表失败', 'error');
    } finally {
        if (listRequest === controller) listRequest = null;
    }
}

function managePolling() {
    const hasBusy = state.evaluations.some(isBusy);
    if (hasBusy && !state.polling) {
        state.polling = setInterval(() => { if (!listRequest) void loadEvaluations(); }, 4000);
    } else if (!hasBusy && state.polling) {
        clearInterval(state.polling);
        state.polling = null;
    }
}

// ---------------------------------------------------------------------------
// Modals
// ---------------------------------------------------------------------------
function offeringOptionsHtml(includeBlank) {
    const blank = includeBlank ? ['<option value="">不绑定课堂（手动填写）</option>'] : [];
    return blank
        .concat(state.offerings.map((o) => {
            const label = formatProcessMaterialOfferingOptionLabel(o, { includeSemester: true });
            return `<option value="${o.id}">${escapeHtml(label)}</option>`;
        }))
        .join('');
}

function openCreateBlankModal() {
    const body = `
        <form data-te-form-blank class="lp-form">
            <label>标题<input data-lq-component="input" class="lq-input" name="title" placeholder="如：服务器配置与管理 教师评学表"></label>
            <label>绑定课堂（自动带入课程/班级/学院/学年学期，可选）
                <select data-lq-dropdown data-lq-component="select" class="lq-select" name="class_offering_id">${offeringOptionsHtml(true)}</select>
            </label>
            <p class="lp-form__hint">创建后进入编辑器，用完整表单填写基础信息、为 10 项指标打分并撰写学习情况分析。</p>
        </form>`;
    const footer = `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--primary lq-btn--prominent" data-te-submit>创建并编辑</button>`;
    let createBusy = false;
    const setCreateBusy = (overlay, busy) => {
        createBusy = Boolean(busy);
        setProcessMaterialModalFormBusy(overlay, createBusy);
    };
    openModal('空白新建教师评学表', body, {
        footerHtml: footer,
        onMount: (overlay, close) => {
            const submit = overlay.querySelector('[data-te-submit]');
            submit.addEventListener('click', async () => {
                if (createBusy || submit.disabled) return;
                const fd = new FormData(overlay.querySelector('[data-te-form-blank]'));
                const payload = {
                    title: (fd.get('title') || '').trim(),
                    class_offering_id: fd.get('class_offering_id') || null,
                };
                setActionButtonBusy(submit, true, '正在创建…');
                setCreateBusy(overlay, true);
                try {
                    const res = await apiFetch('/api/teacher-evaluations', { method: 'POST', body: payload });
                    close({ force: true });
                    window.location.href = `/teacher-evaluation/${res.id}/edit`;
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

async function offeringPanelDescriptor(offering) {
    let fields = {};
    try {
        const res = await apiFetch(`/api/teacher-evaluations/classroom/${offering.id}/prefill`);
        fields = res.fields || {};
    } catch (_) { fields = {}; }
    const semesterText = [fields.academic_year, fields.semester].filter(Boolean).join(' ')
        || offering.semester_label || '—';
    const courseName = fields.course_name || offering.course_name || '';
    const className = fields.class_name || getProcessMaterialClassDisplayName(offering);
    return {
        title: '生成配置',
        baseInfo: [
            { label: '学年学期', value: semesterText },
            { label: '课程名称', value: courseName },
            { label: '授课班级', value: className },
            { label: '课堂编号', value: offering.id },
        ],
        note: '基础信息由所选教学班级自动带入；下方字段会写入评学表，可按实际纸质表要求微调。',
        fields: [
            { key: 'school', label: '学校', value: fields.school || '广西外国语学院' },
            { key: 'academic_year', label: '学年', value: fields.academic_year || '', placeholder: '如：2025-2026' },
            {
                key: 'semester',
                label: '学期',
                type: 'select',
                value: fields.semester || '',
                options: ['第一学期', '第二学期', '第三学期'],
            },
            { key: 'course_name', label: '课程名称', value: courseName, placeholder: '如：动态Web程序设计' },
            { key: 'class_name', label: '授课班级', value: className, placeholder: '如：网工2502班' },
            { key: 'college', label: '所在二级学院', value: fields.college || '', placeholder: '如：信息工程学院' },
            { key: 'teacher_name', label: '任课教师', value: fields.teacher_name || '' },
            { key: 'teacher_title', label: '教师职称', value: fields.teacher_title || '', placeholder: '如：讲师 / 副教授' },
            { key: 'evaluate_date', label: '评价时间', value: fields.evaluate_date || '', placeholder: '如：2026年06月20日' },
        ],
    };
}

function openGenerateModal() {
    if (!state.offerings.length) {
        showToast('你还没有可用的教学班级，请先在「开设课堂」创建。', 'error');
        return;
    }
    openTreeSelectFormModal({
        title: '按班级生成教师评学表',
        subtitle: '先定位学年学期，再定位课程和班级',
        tree: buildProcessMaterialOfferingTree(state.offerings),
        treeTitle: '学年学期 / 课程 / 班级',
        treeHint: '按最新学期排序',
        levelLabels: ['学期', '课程', '班级'],
        placeholderTitle: '请选择班级',
        placeholderText: '请在左侧选择「学年学期 → 课程 → 班级」，选中班级后在此配置并生成。',
        emptyText: '你还没有可用的教学班级。',
        promptLabel: '给 AI 的补充要求（可选）',
        promptPlaceholder: '如：该班整体学习积极性较高，作业完成度好，请客观评分。',
        promptPoolKey: 'teacher_evaluation.generate_from_classroom',
        confirmLabel: '确定并生成',
        hintHtml: '系统将<strong>汇总该班级本学期在这门课的真实学习表现</strong>（作业、考试与课堂互动情况），由 <strong>AI</strong> 为 10 项指标客观评分（总分 60–95）并撰写学习情况分析。窗口可关闭，列表中会实时显示进度。',
        onSelect: (offering) => offeringPanelDescriptor(offering),
        onConfirm: async ({ data, fieldValues, prompt }) => {
            try {
                await apiFetch('/api/teacher-evaluations/generate', {
                    method: 'POST',
                    body: {
                        class_offering_id: Number(data.id),
                        prompt: (prompt || '').trim(),
                        fields: fieldValues || {},
                    },
                });
                showToast('已开始生成，列表中将显示进度。', 'success');
                loadEvaluations();
                return true;
            } catch (err) {
                showToast(err.message || '启动生成失败', 'error');
                return false;
            }
        },
    });
}

function renderImportRetryNote(id) {
    if (!id) return '';
    const evaluation = state.evaluations.find((item) => String(item.id) === String(id));
    const sourceTitle = evaluation?.import_summary?.source_file_title || evaluation?.title || '这条失败记录';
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
            <div class="lp-dropzone" data-te-dropzone>
                <p>拖拽文件到此处，或<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-link" data-te-pick>点击选择文件</button></p>
                <small>${escapeHtml(PROCESS_DOCUMENT_IMPORT_FORMAT_HINT)} 单文件 ≤ 30MB，最多 8 个。</small>
                <input data-lq-component="file" class="lq-native-file" type="file" data-te-file multiple hidden
                       accept="${PROCESS_DOCUMENT_IMPORT_ACCEPT}">
            </div>
            <div class="lp-import-policy" data-te-import-policy>
                <strong>解析后校验</strong>
                <span>系统会检查 10 项评分与评语，缺项需补全后才能下载 Word/PDF。</span>
            </div>
            <ul class="lp-filelist" data-te-filelist></ul>
            <div class="lp-import-selection" id="te-import-selection-status" data-te-import-selection>
                <span id="te-import-selection-message" class="lp-import-selection__message" data-selection-message role="status" aria-live="polite">尚未选择文件，请先选择要导入解析的文件。</span>
            </div>
            <label class="lp-form__full">给 AI 的额外提示（可选）
                <textarea data-lq-component="textarea" class="lq-textarea" data-te-extra data-prompt-pool-key="teacher_evaluation.import" rows="3" placeholder="如：这是《服务器配置与管理》软工231班的教师评学表，请忠实还原各项得分与评语。"></textarea>
            </label>
            <p class="lp-form__hint">点击导入后将调用<strong>思考 + 多模态 AI</strong>解析字段、10 项得分与评语。窗口会关闭并在列表中以占位卡显示「解析中」。</p>
        </div>`;
    const footer = `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--primary lq-btn--prominent" data-te-submit aria-describedby="te-import-selection-message">开始导入解析</button>`;
    let importBusy = false;
    const setImportBusy = (overlay, busy) => {
        importBusy = Boolean(busy);
        setProcessMaterialImportBusyState(overlay, importBusy);
    };
    openModal(retryingFailedId ? '重新上传教师评学表文件' : '导入教师评学表文件', body, {
        footerHtml: footer,
        onMount: (overlay, close) => {
            const promptInput = overlay.querySelector('[data-te-extra]');
            enhancePromptPoolInput(promptInput);
            const submit = overlay.querySelector('[data-te-submit]');
            const filePicker = setupProcessMaterialImportPicker({
                overlay,
                inputSelector: '[data-te-file]',
                pickSelector: '[data-te-pick]',
                listSelector: '[data-te-filelist]',
                dropzoneSelector: '[data-te-dropzone]',
                selectionSelector: '[data-te-import-selection]',
                submitSelector: '[data-te-submit]',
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
                fd.append('extra_prompt', overlay.querySelector('[data-te-extra]').value || '');
                setImportBusy(overlay, true);
                setActionButtonBusy(submit, true, '正在解析…');
                filePicker.updateSubmitState();
                try {
                    await apiFetch('/api/teacher-evaluations/import', { method: 'POST', body: fd });
                    try { await recordPromptForInput(promptInput); } catch (_) { /* prompt pool recording is best effort */ }
                    close({ force: true });
                    showToast(
                        retryingFailedId
                            ? '已重新上传并开始解析，原失败记录仍保留，可稍后删除。'
                            : '已开始解析，列表中将显示进度。',
                        'success',
                    );
                    loadEvaluations();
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
    try { data = await apiFetch(`/api/teacher-evaluations/${id}/attributes`); }
    catch (err) { showToast(err.message || '读取属性失败', 'error'); return; }
    const scopeOptions = (data.scope_options || state.scopeOptions)
        .map((o) => `<option value="${o.value}"${o.value === data.scope_level ? ' selected' : ''}>${escapeHtml(o.label)}</option>`)
        .join('');
    const body = `
        <form data-te-form-attr class="lp-form">
            <label>标题<input data-lq-component="input" class="lq-input" name="title" value="${escapeHtml(data.title || '')}"></label>
            <label>公开范围
                <select data-lq-dropdown data-lq-component="select" class="lq-select" name="scope_level">${scopeOptions}</select>
            </label>
            <p class="lp-form__hint">默认私有；可设为本系部 / 本院级 / 全校公开，公开后其他老师可一键继承。</p>
        </form>`;
    const footer = `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--primary lq-btn--prominent" data-te-submit>保存</button>`;
    let modalBusy = false;
    const setModalBusy = (overlay, busy) => {
        modalBusy = Boolean(busy);
        setProcessMaterialModalFormBusy(overlay, modalBusy);
    };
    openModal('教师评学表属性', body, {
        footerHtml: footer,
        onMount: (overlay, close) => {
            const submit = overlay.querySelector('[data-te-submit]');
            submit.addEventListener('click', async () => {
                if (modalBusy || submit.disabled) return;
                const fd = new FormData(overlay.querySelector('[data-te-form-attr]'));
                setActionButtonBusy(submit, true, '正在保存…');
                setModalBusy(overlay, true);
                try {
                    await apiFetch(`/api/teacher-evaluations/${id}/attributes`, {
                        method: 'PATCH',
                        body: { title: (fd.get('title') || '').trim(), scope_level: fd.get('scope_level') },
                    });
                    close({ force: true });
                    showToast('已保存', 'success');
                    loadEvaluations();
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
    const evaluation = state.evaluations.find((p) => p.id === id);
    const current = (evaluation?.tags || []).join('、');
    const body = `
        <form data-te-form-tags class="lp-form">
            <label>标签（用、或逗号分隔）
                <input data-lq-component="input" class="lq-input" name="tags" value="${escapeHtml(current)}" placeholder="如：软工231、2025秋、优秀">
            </label>
        </form>`;
    const footer = `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--primary lq-btn--prominent" data-te-submit>保存标签</button>`;
    let modalBusy = false;
    const setModalBusy = (overlay, busy) => {
        modalBusy = Boolean(busy);
        setProcessMaterialModalFormBusy(overlay, modalBusy);
    };
    openModal('设置标签', body, {
        footerHtml: footer,
        onMount: (overlay, close) => {
            const submit = overlay.querySelector('[data-te-submit]');
            submit.addEventListener('click', async () => {
                if (modalBusy || submit.disabled) return;
                const raw = new FormData(overlay.querySelector('[data-te-form-tags]')).get('tags') || '';
                const tags = raw.split(/[、,，\s]+/).map((t) => t.trim()).filter(Boolean);
                setActionButtonBusy(submit, true, '正在保存…');
                setModalBusy(overlay, true);
                try {
                    await apiFetch(`/api/teacher-evaluations/${id}/tags`, { method: 'PUT', body: { tags } });
                    close({ force: true });
                    showToast('标签已更新', 'success');
                    loadEvaluations();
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
    const evaluation = state.evaluations.find((p) => p.id === id);
    const title = evaluation ? evaluation.title : '教师评学表预览';
    const exportActions = renderEvaluationPreviewExportActions(evaluation, id);
    const body = `
        <div class="lp-preview">
            <div class="lp-preview__bar">
                ${exportActions}
            </div>
            <iframe class="lp-preview__frame" src="/teacher-evaluation/${id}/preview" title="教师评学表预览"></iframe>
        </div>`;
    openModal(`${title} · 渲染预览`, body, {
        wide: true,
        onMount: (overlay) => bindProcessMaterialExportDownloadActions(overlay, showToast, { saved: false }),
    });
}

function renderEvaluationPreviewExportActions(evaluation, id) {
    if (evaluation?.is_complete === false) {
        const reason = '评学表尚未填写完整，请补齐必填信息、评价得分和分析建议后再导出。';
        return `
            <span>导出：</span>
            <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-btn lp-btn--disabled" disabled title="${escapeHtml(reason)}">Word (.docx)</button>
            <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-btn lp-btn--disabled" disabled title="${escapeHtml(reason)}">PDF (.pdf)</button>
            <span class="lp-preview__notice">${escapeHtml(reason)}</span>
            <a data-lq-component="button" class="lq-btn lq-btn--sm lp-btn lp-btn--ghost lq-btn--ghost" href="/teacher-evaluation/${id}/preview" target="_blank" rel="noopener">在新标签页打开</a>`;
    }
    return `
        <span>导出：</span>
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-btn" data-process-export-url="/api/teacher-evaluations/${id}/export?fmt=docx" data-process-export-label="Word">Word (.docx)</button>
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass lp-btn" data-process-export-url="/api/teacher-evaluations/${id}/export?fmt=pdf" data-process-export-label="PDF">PDF (.pdf)</button>
        <a data-lq-component="button" class="lq-btn lq-btn--sm lp-btn lp-btn--ghost lq-btn--ghost" href="/teacher-evaluation/${id}/preview" target="_blank" rel="noopener">在新标签页打开</a>`;
}

async function inheritEvaluation(id, trigger) {
    if (trigger?.disabled) return;
    const confirmed = await openProcessMaterialConfirm({
        title: '继承公开评学表',
        message: '将这份公开评学表继承为你的私有副本？',
        detail: '继承后任课教师会替换为你的信息，内容可继续调整。',
        confirmText: '确认继承',
    });
    if (!confirmed) return;
    setActionButtonBusy(trigger, true, '正在继承…');
    try {
        const res = await apiFetch(`/api/teacher-evaluations/${id}/inherit`, { method: 'POST' });
        showToast('已继承到你的库', 'success');
        window.location.href = `/teacher-evaluation/${res.id}/edit`;
    } catch (err) {
        showToast(err.message || '继承失败', 'error');
        setActionButtonBusy(trigger, false);
    }
}

async function retryEvaluation(id, trigger) {
    if (trigger?.disabled) return;
    setActionButtonBusy(trigger, true, '正在重试…');
    try {
        await apiFetch(`/api/teacher-evaluations/${id}/retry`, { method: 'POST' });
        showToast('已重新开始', 'success');
        await refreshProcessMaterialActionList(trigger, loadEvaluations, showListRefreshWarning);
    } catch (err) {
        showToast(err.message || '重试失败', 'error');
        setActionButtonBusy(trigger, false);
    }
}

async function deleteEvaluation(id, trigger) {
    if (trigger?.disabled) return;
    const confirmed = await openProcessMaterialConfirm({
        title: '删除教师评学表',
        message: '确定删除该教师评学表？',
        detail: '删除后无法恢复，已生成的预览和导出入口也会一并失效。',
        confirmText: '删除',
        tone: 'danger',
    });
    if (!confirmed) return;
    setActionButtonBusy(trigger, true, '正在删除…');
    try {
        await apiFetch(`/api/teacher-evaluations/${id}`, { method: 'DELETE' });
        showToast('已删除', 'success');
        await refreshProcessMaterialActionList(trigger, loadEvaluations, showListRefreshWarning);
    } catch (err) {
        showToast(err.message || '删除失败', 'error');
        setActionButtonBusy(trigger, false);
    }
}

// ---------------------------------------------------------------------------
// Events
// ---------------------------------------------------------------------------
function bindEvents() {
    const toolbarActions = [
        ['[data-te-create-blank]', openCreateBlankModal],
        ['[data-te-generate-open]', openGenerateModal],
        ['[data-te-import-open]', openImportModal],
    ];
    const runToolbarAction = handler => {
        if (handler === openImportModal) {
            offeringPicker.cancel();
            handler();
        } else {
            void offeringPicker.open(offerings => { state.offerings = offerings; handler(); });
        }
    };
    for (const [selector, handler] of toolbarActions) {
        document.querySelectorAll(selector).forEach(button => {
            button.addEventListener('click', e => {
                e.preventDefault();
                e.stopPropagation();
                runToolbarAction(handler);
            }, true);
        });
    }
    document.addEventListener('click', e => {
        const action = toolbarActions.find(([selector]) => e.target.closest(selector));
        if (action) {
            e.preventDefault();
            runToolbarAction(action[1]);
        }
    });

    const search = root.querySelector('[data-te-search]');
    const searchEvaluations = () => { state.search = search.value; render(); };
    search.addEventListener('input', event => { if (!event.isComposing) searchEvaluations(); });
    search.addEventListener('compositionend', searchEvaluations);
    root.querySelector('[data-te-prev]').addEventListener('click', () => { state.page--; render(false); });
    root.querySelector('[data-te-next]').addEventListener('click', () => { state.page++; render(false); });
    root.querySelector('[data-te-reload]').addEventListener('click', loadEvaluations);
    root.querySelector('[data-te-all-tags]').addEventListener('click', () => {
        state.allTagsOpen = !state.allTagsOpen;
        renderTagFilters();
    });
    root.querySelector('[data-te-filter-scope]').addEventListener('change', (e) => { state.filters.scope = e.target.value; render(); });
    root.querySelector('[data-te-filter-school]').addEventListener('change', (e) => { state.filters.school = normalizeFacetValue(e.target.value); render(); });
    root.querySelector('[data-te-filter-college]').addEventListener('change', (e) => { state.filters.college = normalizeFacetValue(e.target.value); render(); });
    root.querySelector('[data-te-filter-course]').addEventListener('change', (e) => { state.filters.course = normalizeFacetValue(e.target.value); render(); });
    root.querySelector('[data-te-filter-class]').addEventListener('change', (e) => { state.filters.className = normalizeFacetValue(e.target.value); render(); });
    root.querySelector('[data-te-sort]').addEventListener('change', (e) => { state.sort = e.target.value; render(); });
    root.querySelector('[data-te-clear-filters]').addEventListener('click', clearFilters);
    root.querySelector('[data-te-tags]').addEventListener('click', (e) => {
        const btn = e.target.closest('[data-te-tag-filter]');
        if (!btn) return;
        const tag = normalizeFacetValue(btn.dataset.teTagFilter);
        if (!tag) return;
        if (state.selectedTags.has(tag)) state.selectedTags.delete(tag);
        else state.selectedTags.add(tag);
        renderTagFilters();
        render();
    });

    root.querySelector('[data-te-grid]').addEventListener('click', (e) => {
        const btn = e.target.closest('[data-action]');
        if (!btn) return;
        offeringPicker.cancel();
        const id = btn.dataset.id;
        switch (btn.dataset.action) {
            case 'edit': window.location.href = `/teacher-evaluation/${id}/edit`; break;
            case 'preview': openPreviewModal(id); break;
            case 'attributes': openAttributesModal(id); break;
            case 'tags': openTagsModal(id); break;
            case 'delete': deleteEvaluation(id, btn); break;
            case 'retry': retryEvaluation(id, btn); break;
            case 'import-again': openImportModal({ retryingFailedId: id }); break;
            case 'inherit': inheritEvaluation(id, btn); break;
        }
    });
}

function boot() {
    if (!root) return;
    try {
        const bootEl = document.getElementById('teacher-evaluation-boot');
        const data = bootEl ? JSON.parse(bootEl.textContent) : {};
        state.scopeOptions = data.scope_options || [];
    } catch (_) { /* ignore boot parse errors */ }
    bindEvents();
    loadEvaluations();
}

boot();
