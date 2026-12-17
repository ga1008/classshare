import { apiFetch } from './api.js';
import { createMaterialMenu, bindMaterialHeaderMenu } from './materials_menus.js';
import { submitGradeMaterialWithPreflight } from './grade_material_preflight.js';
import { openGradePublicationModal } from './grade_publication_controls.js';
import { closeModal, escapeHtml, formatDate, formatSize, getFileIcon, openModal, showToast } from './ui.js';
import { enhancePromptPoolInputs, recordPromptForInput } from './prompt_pool.js';
import { openProcessMaterialConfirm, openProcessMaterialModal } from './process_material_modal.js';
import { bindProcessMaterialExportDownloadActions } from './process_material_editor_preview.js';
import {
    getLearningDocumentUrl,
    getMaterialPreviewUrl,
    getMaterialPrimaryAction,
    getMaterialTypeLabel,
    getRenderLabel,
    getRenderUrl,
    getRepositoryVisualMeta,
    hasLearningDocument,
    isGitRepository,
    isRenderable,
    buildMaterialUploadForm,
    renderMaterialBreadcrumbs,
} from './materials_common.js';
import { MATERIAL_KINDS, MATERIAL_KIND_GROUPS } from './materials_kinds.js';
import { createMaterialsExplorer } from './materials_explorer.js';
import { paintCardSyncProgress, renderMaterialCards } from './materials_library_cards.js';
import { startRepositoryUpdate } from './materials_sync_report.js';

const headerMenus = {};

const VIEW_MODE_STORAGE_KEY = 'lanshare:materials:library:view';

const SORT_FIELD_LABELS = {
    name: '名称',
    created_at: '创建时间',
    updated_at: '更新时间',
};

const DEFAULT_SORT_ORDERS = {
    name: 'asc',
    created_at: 'desc',
    updated_at: 'desc',
};

const DOCUMENT_TYPE_LABELS = {
    assessment_plan: '课程考核计划表',
    grading_rubric: '课程考核评分细则',
    exam_paper: '课程考核试卷',
    ordinary_grade_record: '学生平时成绩记录表',
    exam_grade_record: '考核登分表',
    final_grade_transcript: '期末成绩单',
};

const CLASSROOM_GENERATION_HINTS = {
    ordinary_grade_record: '选择课堂后在当前页面确认 3 份平时作业和 1 份测评；系统会读取真实提交、评分与考勤数据生成 Excel。',
    exam_grade_record: '选择课堂后在当前页面确认一场已绑定试卷、配置大题分值且已有评分的考试；生成后停留在当前列表。',
    final_grade_transcript: '选择课堂后优先复用 30 分钟内的教务考试名单缓存，再逐人核对平时成绩表和考核登分表；生成后停留在当前列表。',
};

const SEARCH_DEBOUNCE_MS = 280;
const AI_IMPORT_POLL_INTERVAL_MS = 3500;
const AI_IMPORT_ACTIVE_STATUSES = new Set(['queued', 'running']);
const AI_IMPORT_TERMINAL_STATUSES = new Set(['completed', 'failed', 'ai_failed', 'quality_failed', 'unsupported']);
const AI_IMPORT_DISMISSED_TASK_LIMIT = 80;
const AI_GENERATE_MAX_ATTACHMENTS = 10;
const AI_GENERATE_SEARCH_DEBOUNCE_MS = 260;

function normalizeKeyword(value) {
    return String(value || '')
        .replace(/\s+/g, ' ')
        .trim()
        .slice(0, 100);
}

function compactStatusText(value, fallback = '', maxLength = 280) {
    const text = String(value || fallback || '')
        .replace(/\s+/g, ' ')
        .trim();
    return maxLength > 0 ? text.slice(0, maxLength) : text;
}

async function recordMaterialPromptBestEffort(input, prompt) {
    try {
        await recordPromptForInput(input, prompt);
    } catch (_) {
        /* prompt pool recording is best effort */
    }
}

function normalizeSortBy(value) {
    const sortBy = String(value || 'name').trim().toLowerCase();
    return Object.prototype.hasOwnProperty.call(SORT_FIELD_LABELS, sortBy) ? sortBy : 'name';
}

function normalizeSortOrder(value, sortBy = 'name') {
    const fallback = DEFAULT_SORT_ORDERS[sortBy] || 'asc';
    return String(value || fallback).trim().toLowerCase() === 'desc' ? 'desc' : 'asc';
}

function normalizeScopeFilter(value) {
    const scope = String(value || 'all').trim().toLowerCase();
    return ['all', 'owned', 'shared', 'private', 'classroom', 'department', 'college', 'school', 'public'].includes(scope) ? scope : 'all';
}

function normalizeDocumentTypeFilter(value) {
    const normalized = String(value || '').trim().toLowerCase();
    if (!normalized || normalized.length > 80) return '';
    const allowed = 'abcdefghijklmnopqrstuvwxyz0123456789_:-';
    return [...normalized].every((char) => allowed.includes(char)) ? normalized : '';
}

function getDocumentTypeLabel(value) {
    const documentType = normalizeDocumentTypeFilter(value);
    return DOCUMENT_TYPE_LABELS[documentType] || documentType;
}

function normalizeKindFilter(value) {
    const key = String(value || '').trim().toLowerCase();
    return MATERIAL_KIND_GROUPS.some((group) => group.key === key) ? key : '';
}

function normalizeViewMode(value, fallback = 'cards') {
    const mode = String(value || '').trim().toLowerCase();
    return ['cards', 'list'].includes(mode) ? mode : fallback;
}

function readStoredViewMode(libraryView) {
    try {
        return window.localStorage.getItem(`${VIEW_MODE_STORAGE_KEY}:${libraryView || 'default'}`) || '';
    } catch {
        return '';
    }
}

function storeViewMode(libraryView, mode) {
    try {
        window.localStorage.setItem(`${VIEW_MODE_STORAGE_KEY}:${libraryView || 'default'}`, mode);
    } catch {
        /* storage may be unavailable */
    }
}

function parsePositiveInt(value) {
    const parsed = Number(value);
    return Number.isInteger(parsed) && parsed > 0 ? parsed : null;
}

function normalizeIdentityHint(value) {
    return normalizeKeyword(value).toLowerCase();
}

function shouldIgnoreInitialKeyword(keyword) {
    const normalizedKeyword = normalizeIdentityHint(keyword);
    if (!normalizedKeyword) {
        return false;
    }

    const hints = Array.isArray(window.MATERIALS_MANAGE_CONFIG?.userIdentityHints)
        ? window.MATERIALS_MANAGE_CONFIG.userIdentityHints
        : [];
    return hints.some((hint) => normalizeIdentityHint(hint) === normalizedKeyword);
}

function getInitialLibraryState() {
    const params = new URLSearchParams(window.location.search);
    const initial = window.MATERIALS_MANAGE_CONFIG?.initialLibraryFilter || {};
    const libraryView = ['learning', 'postclass'].includes(String(initial.library_view || '')) ? String(initial.library_view) : '';
    // 学习文档页默认按"最新更新的文档库"排列；其他视图沿用名称排序。
    const sortBy = normalizeSortBy(params.get('sort_by') || (libraryView === 'learning' ? 'updated_at' : 'name'));
    const initialKeyword = normalizeKeyword(params.get('keyword'));
    const viewMode = normalizeViewMode(
        params.get('view') || readStoredViewMode(libraryView),
        libraryView === 'learning' ? 'cards' : 'list',
    );
    return {
        viewMode,
        kind: normalizeKindFilter(params.get('kind')),
        parentId: parsePositiveInt(params.get('parent_id')),
        keyword: shouldIgnoreInitialKeyword(initialKeyword) ? '' : initialKeyword,
        documentType: normalizeDocumentTypeFilter(
            params.get('document_type')
            || params.get('type')
            || initial.document_type
            || initial.type
        ),
        libraryView,
        scopeLevel: normalizeScopeFilter(params.get('scope_level')),
        school: normalizeKeyword(params.get('school')),
        department: normalizeKeyword(params.get('department')),
        college: normalizeKeyword(params.get('college')),
        course: normalizeKeyword(params.get('course')),
        className: normalizeKeyword(params.get('class_name')),
        sortBy,
        sortOrder: normalizeSortOrder(params.get('sort_order'), sortBy),
    };
}

function escapeRegex(value) {
    return String(value || '').replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function highlightText(text, keyword) {
    const source = String(text || '');
    const normalizedKeyword = normalizeKeyword(keyword);
    if (!normalizedKeyword) {
        return escapeHtml(source);
    }

    const matcher = new RegExp(`(${escapeRegex(normalizedKeyword)})`, 'ig');
    return source
        .split(matcher)
        .map((segment, index) => (index % 2 === 1 ? `<mark>${escapeHtml(segment)}</mark>` : escapeHtml(segment)))
        .join('');
}

function formatDateLabel(value) {
    return formatDate(value || '') || '暂无';
}

const initialLibraryState = getInitialLibraryState();

const state = {
    currentParentId: initialLibraryState.parentId,
    history: [],
    items: [],
    libraryRequestId: 0,
    libraryQuery: null,
    libraryPage: 1,
    resultIds: [],
    activeMaterialId: null,
    activeDetail: null,
    detailRequestId: 0,
    selectedIds: new Set(),
    currentFolder: null,
    currentBreadcrumbs: [],
    viewMode: initialLibraryState.viewMode,
    // 卡片上的 Git 一键更新状态：id → { running, result }
    cardSync: new Map(),
    cardMenu: null,
    filters: {
        keyword: initialLibraryState.keyword,
        documentType: initialLibraryState.documentType,
        libraryView: initialLibraryState.libraryView,
        kind: initialLibraryState.kind,
        scopeLevel: initialLibraryState.scopeLevel,
        school: initialLibraryState.school,
        department: initialLibraryState.department,
        college: initialLibraryState.college,
        course: initialLibraryState.course,
        className: initialLibraryState.className,
        sortBy: initialLibraryState.sortBy,
        sortOrder: initialLibraryState.sortOrder,
    },
    facets: null,
    overview: null,
    stats: window.MATERIALS_MANAGE_CONFIG?.initialStats || null,
    searchTimer: null,
    materialDeleteBusy: false,
    _aiAssignBusy: false,
    aiImport: {
        busy: false,
        file: null,
        tasks: new Map(),
        dismissedTaskIds: new Set(),
        dismissedTaskStateKeys: new Map(),
        knownTaskStates: new Map(),
        pollTimer: 0,
        loadRequestId: 0,
    },
    aiGenerate: {
        busy: false,
        blockedReason: '',
        sourceBlockReason: '',
        files: [],
        selectedMaterials: new Map(),
        selectedAssignments: new Map(),
        materialCandidates: [],
        assignmentCandidates: [],
        materialSearchTimer: 0,
        assignmentSearchTimer: 0,
        materialRequestId: 0,
        assignmentRequestId: 0,
    },
    aiRewrite: {
        busy: false,
        mode: 'regenerate',
        materialId: null,
        materialName: '',
    },
    createNode: {
        type: 'folder',
        busy: false,
        parentId: null,
        fromWorkspace: false,
    },
    move: {
        mode: 'move',
        materialId: null,
        materialIds: [],
        materialName: '',
        expectedUpdatedAt: 'legacy',
        expectedUpdatedAtMap: {},
        fromSelection: false,
        requestId: 0,
        optionsReady: false,
        busy: false,
        unbindBusy: false,
        folders: [],
        scopeMode: 'root-folders',
        kindFilter: 'learning',
        keyword: '',
        selectedTargetId: '',
        preflight: null,
        loadError: '',
    },
    bind: {
        materialId: null,
        busy: false,
        offerings: [],
        selected: new Set(),
    },
    aiExpand: {
        busy: false,
    },
    ordinaryGradeGenerate: {
        offering: null,
        candidates: [],
        attendanceFreshness: {},
        selections: [null, null, null, null],
        roster: [],
        retakeSelected: new Set(),
        activeStep: 0,
        loading: false,
        busy: false,
        error: '',
    },
    examGradeGenerate: {
        offering: null,
        candidates: [],
        selectedId: null,
        loading: false,
        busy: false,
        error: '',
    },
    finalGradeGenerate: {
        offering: null,
        readiness: null,
        examCourseKey: '',
        candidates: [],
        sourceOverrides: {
            ordinary_grade_record: null,
            exam_grade_record: null,
        },
        loading: false,
        busy: false,
        error: '',
        requestId: 0,
    },
    recentGeneratedMaterialId: null,
    recentGeneratedHighlightArmed: false,
    // 本地 AI 处理中的提示卡（优化 / 润色 / 续写），key → {label, message, tone}
    aiPending: new Map(),
    gradeScores: {
        materialId: null,
        recordId: null,
        busy: false,
        loading: false,
        rows: [],
        fields: {},
        stickyStatus: false,
    },
    repository: {
        requestId: 0,
        materialId: null,
        detail: null,
        busy: false,
        autoBindBusy: false,
        autoBindCandidates: [],
        autoBindResult: null,
        pendingAction: null,
        lastStatus: 'idle',
        lastOutput: '暂无输出',
        lastSyncSummary: '等待执行',
    },
};

const config = window.MATERIALS_MANAGE_CONFIG || {
    offerings: [],
    canAssign: false,
    userId: '',
    aiImportDismissStorageKey: '',
    materialAiImportRegistry: [],
    initialAiGenerate: {},
    initialAiImport: {},
    initialLibraryFilter: {},
};

const refs = {
    listBody: document.getElementById('materials-list-body'),
    breadcrumbs: document.getElementById('materials-breadcrumbs'),
    detail: document.getElementById('materials-detail'),
    detailModal: document.getElementById('materials-detail-modal'),
    detailModalBody: document.getElementById('materials-detail-modal-body'),
    detailModalCloseBtn: document.getElementById('materials-detail-modal-close-btn'),
    detailModalLabel: document.getElementById('materials-detail-modal-label'),
    detailModalTitle: document.getElementById('materials-detail-modal-title'),
    detailModalPath: document.getElementById('materials-detail-modal-path'),
    backBtn: document.getElementById('materials-back-btn'),
    upBtn: document.getElementById('materials-up-btn'),
    refreshBtn: document.getElementById('materials-refresh-btn'),
    repositoryBtn: document.getElementById('materials-repository-btn'),
    repositoryPushToolbarBtn: document.getElementById('materials-repository-push-toolbar-btn'),
    uploadMenu: document.getElementById('materials-upload-menu'),
    uploadMenuBtn: document.getElementById('materials-upload-menu-btn'),
    uploadDropdown: document.getElementById('materials-upload-dropdown'),
    directUploadBtn: document.getElementById('materials-upload-direct-btn'),
    aiImportOpenBtn: document.getElementById('materials-ai-import-open-btn'),
    aiImportShortcutBtn: document.getElementById('materials-ai-import-shortcut-btn'),
    classroomGenerateOpenBtn: document.getElementById('materials-classroom-generate-open-btn'),
    classroomGenerateModal: document.getElementById('materials-classroom-generate-modal'),
    classroomGenerateTitle: document.getElementById('materials-classroom-generate-title'),
    classroomGenerateSubtitle: document.getElementById('materials-classroom-generate-subtitle'),
    classroomGenerateStatus: document.getElementById('materials-classroom-generate-status'),
    classroomGenerateList: document.getElementById('materials-classroom-generate-list'),
    classroomGenerateSemesterFilter: document.getElementById('materials-classroom-semester-filter'),
    classroomGenerateSearch: document.getElementById('materials-classroom-search'),
    classroomGenerateCount: document.getElementById('materials-classroom-picker-count'),
    classroomGeneratePickerStage: document.getElementById('materials-classroom-picker-stage'),
    classroomGenerateBackBtn: document.getElementById('materials-classroom-generate-back-btn'),
    classroomGenerateSubmitBtn: document.getElementById('materials-classroom-generate-submit-btn'),
    ordinaryGradeWizard: document.getElementById('materials-ordinary-grade-wizard'),
    ordinaryGradeClassroomName: document.getElementById('materials-ordinary-grade-classroom-name'),
    ordinaryAttendanceFreshness: document.getElementById('materials-ordinary-attendance-freshness'),
    ordinaryGradeStepCards: Array.from(document.querySelectorAll('[data-materials-ordinary-step-index]')),
    ordinaryGradeSelectionDetails: Array.from(document.querySelectorAll('[data-materials-ordinary-selection-detail]')),
    ordinaryGradeProgressSteps: Array.from(document.querySelectorAll('[data-materials-ordinary-progress-step]')),
    ordinaryGradePicker: document.getElementById('materials-ordinary-grade-picker'),
    ordinaryGradePickerClose: document.getElementById('materials-ordinary-grade-picker-close'),
    ordinaryGradePickerKicker: document.getElementById('materials-ordinary-grade-picker-kicker'),
    ordinaryGradePickerTitle: document.getElementById('materials-ordinary-grade-picker-title'),
    ordinaryGradePickerSearch: document.getElementById('materials-ordinary-grade-picker-search'),
    ordinaryGradePickerList: document.getElementById('materials-ordinary-grade-picker-list'),
    ordinaryScoreFloorEnabled: document.getElementById('materials-ordinary-score-floor-enabled'),
    ordinaryScoreFloorInput: document.getElementById('materials-ordinary-score-floor'),
    ordinaryScoreFloorSummary: document.getElementById('materials-ordinary-score-floor-summary'),
    ordinaryRetakeScore: document.getElementById('materials-ordinary-retake-score'),
    ordinaryRetakeSearch: document.getElementById('materials-ordinary-retake-search'),
    ordinaryRetakeList: document.getElementById('materials-ordinary-retake-list'),
    ordinaryRetakeSummary: document.getElementById('materials-ordinary-retake-summary'),
    ordinaryGradePrompt: document.getElementById('materials-ordinary-grade-prompt'),
    ordinaryGradeStatus: document.getElementById('materials-ordinary-grade-status'),
    examGradeWizard: document.getElementById('materials-exam-grade-wizard'),
    examGradeClassroomName: document.getElementById('materials-exam-grade-classroom-name'),
    examGradeSummary: document.getElementById('materials-exam-grade-summary'),
    examGradeCandidateList: document.getElementById('materials-exam-grade-candidate-list'),
    examGradeStatus: document.getElementById('materials-exam-grade-status'),
    finalGradeWizard: document.getElementById('materials-final-grade-wizard'),
    finalGradeClassroomName: document.getElementById('materials-final-grade-classroom-name'),
    finalGradeSummary: document.getElementById('materials-final-grade-summary'),
    finalGradeRoster: document.getElementById('materials-final-grade-roster'),
    finalGradeCourseChoice: document.getElementById('materials-final-grade-course-choice'),
    finalGradeCourseList: document.getElementById('materials-final-grade-course-list'),
    finalGradeRefreshBtn: document.getElementById('materials-final-grade-refresh-btn'),
    finalGradeSourceGrid: document.getElementById('materials-final-grade-source-grid'),
    finalGradeStudentPreview: document.getElementById('materials-final-grade-student-preview'),
    finalGradeStatus: document.getElementById('materials-final-grade-status'),
    processClassroomGenerateBtn: document.querySelector('[data-process-classroom-generate]'),
    processAiImportBtn: document.querySelector('[data-process-ai-import]'),
    folderBtn: document.getElementById('materials-upload-folder-btn'),
    fileInput: document.getElementById('materials-file-input'),
    folderInput: document.getElementById('materials-folder-input'),
    aiImportModal: document.getElementById('materials-ai-import-modal'),
    aiImportGroup: document.getElementById('materials-ai-import-group'),
    aiImportType: document.getElementById('materials-ai-import-type'),
    aiImportFileInput: document.getElementById('materials-ai-import-file-input'),
    aiImportChooseFileBtn: document.getElementById('materials-ai-import-choose-file-btn'),
    aiImportFileName: document.getElementById('materials-ai-import-file-name'),
    aiImportFormatHint: document.getElementById('materials-ai-import-format-hint'),
    aiImportStatus: document.getElementById('materials-ai-import-status'),
    aiImportSubmitBtn: document.getElementById('materials-ai-import-submit-btn'),
    finalGradeImportContext: document.getElementById('materials-final-grade-import-context'),
    finalGradeImportOffering: document.getElementById('materials-final-grade-import-offering'),
    finalGradeImportYear: document.getElementById('materials-final-grade-import-year'),
    finalGradeImportSemester: document.getElementById('materials-final-grade-import-semester'),
    finalGradeImportSchool: document.getElementById('materials-final-grade-import-school'),
    finalGradeImportCollege: document.getElementById('materials-final-grade-import-college'),
    finalGradeImportDepartment: document.getElementById('materials-final-grade-import-department'),
    finalGradeImportCourseNature: document.getElementById('materials-final-grade-import-course-nature'),
    aiGenerateOpenBtn: document.getElementById('materials-ai-generate-open-btn'),
    aiGenerateModal: document.getElementById('materials-ai-generate-modal'),
    aiGenerateGroup: document.getElementById('materials-ai-generate-group'),
    aiGenerateType: document.getElementById('materials-ai-generate-type'),
    aiGeneratePrompt: document.getElementById('materials-ai-generate-prompt'),
    aiGenerateFileInput: document.getElementById('materials-ai-generate-file-input'),
    aiGenerateUploadBtn: document.getElementById('materials-ai-generate-upload-btn'),
    aiGenerateUploadList: document.getElementById('materials-ai-generate-upload-list'),
    aiGenerateMaterialQuery: document.getElementById('materials-ai-generate-material-query'),
    aiGenerateMaterialList: document.getElementById('materials-ai-generate-material-list'),
    aiGenerateAssignmentQuery: document.getElementById('materials-ai-generate-assignment-query'),
    aiGenerateAssignmentList: document.getElementById('materials-ai-generate-assignment-list'),
    aiGenerateSelected: document.getElementById('materials-ai-generate-selected'),
    aiGenerateCount: document.getElementById('materials-ai-generate-count'),
    aiGenerateStatus: document.getElementById('materials-ai-generate-status'),
    aiGenerateSubmitBtn: document.getElementById('materials-ai-generate-submit-btn'),
    aiRewriteModal: document.getElementById('materials-ai-rewrite-modal'),
    aiRewriteTitle: document.getElementById('materials-ai-rewrite-title'),
    aiRewriteSubtitle: document.getElementById('materials-ai-rewrite-subtitle'),
    aiRewritePrompt: document.getElementById('materials-ai-rewrite-prompt'),
    aiRewriteStatus: document.getElementById('materials-ai-rewrite-status'),
    aiRewriteSubmitBtn: document.getElementById('materials-ai-rewrite-submit-btn'),
    aiRewriteStrictnessField: document.getElementById('materials-ai-rewrite-strictness-field'),
    aiRewriteStrictness: document.getElementById('materials-ai-rewrite-strictness'),
    aiRewriteOfferingField: document.getElementById('materials-ai-rewrite-offering-field'),
    aiRewriteOffering: document.getElementById('materials-ai-rewrite-offering'),
    createMenu: document.getElementById('materials-create-menu'),
    createMenuBtn: document.getElementById('materials-create-menu-btn'),
    createDropdown: document.getElementById('materials-create-dropdown'),
    createFolderBtn: document.getElementById('materials-create-folder-btn'),
    createFileBtn: document.getElementById('materials-create-file-btn'),
    createNodeTitle: document.getElementById('materials-create-node-title'),
    createNodeSubtitle: document.getElementById('materials-create-node-subtitle'),
    createNodeLocation: document.getElementById('materials-create-node-location'),
    createNodeName: document.getElementById('materials-create-node-name'),
    createNodeNameLabel: document.getElementById('materials-create-node-name-label'),
    createNodeHint: document.getElementById('materials-create-node-hint'),
    createNodeStatus: document.getElementById('materials-create-node-status'),
    createNodeSubmitBtn: document.getElementById('materials-create-node-submit-btn'),
    moveTitle: document.getElementById('materials-move-title'),
    moveSubtitle: document.getElementById('materials-move-subtitle'),
    moveSourceLabel: document.getElementById('materials-move-source-label'),
    moveName: document.getElementById('materials-move-name'),
    movePath: document.getElementById('materials-move-path'),
    moveSourceChips: document.getElementById('materials-move-source-chips'),
    moveBindingBox: document.getElementById('materials-move-binding-box'),
    moveBindingTitle: document.getElementById('materials-move-binding-title'),
    moveBindingDesc: document.getElementById('materials-move-binding-desc'),
    moveBindingDetail: document.getElementById('materials-move-binding-detail'),
    moveSwitchCopyBtn: document.getElementById('materials-move-switch-copy-btn'),
    moveUnbindBtn: document.getElementById('materials-move-unbind-btn'),
    moveScopeModes: document.getElementById('materials-move-scope-modes'),
    moveRootPanel: document.getElementById('materials-move-root-panel'),
    moveRootHint: document.getElementById('materials-move-root-hint'),
    moveFolderPanel: document.getElementById('materials-move-folder-panel'),
    moveSearch: document.getElementById('materials-move-search'),
    moveSearchClear: document.getElementById('materials-move-search-clear'),
    moveKindFilters: document.getElementById('materials-move-kind-filters'),
    moveFolderCount: document.getElementById('materials-move-folder-count'),
    moveFolderList: document.getElementById('materials-move-folder-list'),
    moveTarget: document.getElementById('materials-move-target'),
    moveTargetSummary: document.getElementById('materials-move-target-summary'),
    moveGitPushBox: document.getElementById('materials-move-git-push-box'),
    moveGitPushCheck: document.getElementById('materials-move-git-push-check'),
    moveGitPushLabel: document.getElementById('materials-move-git-push-label'),
    moveStatus: document.getElementById('materials-move-status'),
    moveSubmitBtn: document.getElementById('materials-move-submit-btn'),
    gradeScoresBody: document.getElementById('materials-grade-scores-body'),
    gradeScoresMeta: document.getElementById('materials-grade-scores-meta'),
    gradeScoresStatus: document.getElementById('materials-grade-scores-status'),
    gradeScoresSaveBtn: document.getElementById('materials-grade-scores-save-btn'),
    bindName: document.getElementById('materials-bind-name'),
    bindOffering: document.getElementById('materials-bind-offering'),
    bindTargets: document.getElementById('materials-bind-targets'),
    bindCount: document.getElementById('materials-bind-count'),
    bindStatus: document.getElementById('materials-bind-status'),
    bindSaveBtn: document.getElementById('materials-bind-save-btn'),
    aiExpandBtn: document.getElementById('materials-ai-expand-btn'),
    aiExpandFolder: document.getElementById('materials-ai-expand-folder'),
    aiExpandFolderPath: document.getElementById('materials-ai-expand-folder-path'),
    aiExpandPrompt: document.getElementById('materials-ai-expand-prompt'),
    aiExpandStatus: document.getElementById('materials-ai-expand-status'),
    aiExpandSubmitBtn: document.getElementById('materials-ai-expand-submit-btn'),
    searchForm: document.getElementById('materials-library-search-form'),
    searchInput: document.getElementById('materials-search-input'),
    searchClearBtn: document.getElementById('materials-search-clear-btn'),
    scopeFilter: document.getElementById('materials-scope-filter'),
    schoolFilter: document.getElementById('materials-school-filter'),
    departmentFilter: document.getElementById('materials-department-filter'),
    collegeFilter: document.getElementById('materials-college-filter'),
    courseFilter: document.getElementById('materials-course-filter'),
    classFilter: document.getElementById('materials-class-filter'),
    sortBy: document.getElementById('materials-sort-by'),
    sortOrder: document.getElementById('materials-sort-order'),
    filtersToggle: document.getElementById('materials-filters-toggle'),
    filtersPanel: document.getElementById('materials-filters-panel'),
    filterCount: document.getElementById('materials-filter-count'),
    kindChips: document.getElementById('materials-kind-chips'),
    viewToggle: document.getElementById('materials-view-toggle'),
    filtersClearBtn: document.getElementById('materials-filters-clear-btn'),
    board: document.getElementById('materials-board'),
    boardTitle: document.getElementById('materials-board-title'),
    pageNav: document.getElementById('materials-page-nav'),
    pageLabel: document.getElementById('materials-page-label'),
    pagePrev: document.getElementById('materials-page-prev'),
    pageNext: document.getElementById('materials-page-next'),
    boardSummary: document.getElementById('materials-board-summary'),
    selectAll: document.getElementById('materials-select-all'),
    selectionBar: document.getElementById('materials-selection-bar'),
    selectionCount: document.getElementById('materials-selection-count'),
    selectionMoveBtn: document.getElementById('materials-selection-move-btn'),
    selectionCopyBtn: document.getElementById('materials-selection-copy-btn'),
    selectionDownloadBtn: document.getElementById('materials-selection-download-btn'),
    selectionClearBtn: document.getElementById('materials-selection-clear-btn'),
    assignName: document.getElementById('materials-assign-name'),
    assignOptions: document.getElementById('materials-assign-options'),
    assignSaveBtn: document.getElementById('materials-assign-save-btn'),
    assignAiBtn: document.getElementById('materials-assign-ai-btn'),
    aiAssignResult: document.getElementById('materials-ai-assign-result'),
    aiAssignSummary: document.getElementById('materials-ai-assign-summary'),
    aiAssignList: document.getElementById('materials-ai-assign-list'),
    rootCount: document.getElementById('materials-root-count'),
    totalCount: document.getElementById('materials-total-count'),
    folderFileSummary: document.getElementById('materials-folder-file-summary'),
    assignmentCount: document.getElementById('materials-assignment-count'),
    classroomCount: document.getElementById('materials-classroom-count'),
    totalSize: document.getElementById('materials-total-size'),
    latestUpdated: document.getElementById('materials-latest-updated'),
    repositoryName: document.getElementById('materials-repository-name'),
    repositoryPath: document.getElementById('materials-repository-path'),
    repositoryProvider: document.getElementById('materials-repository-provider'),
    repositoryRemoteName: document.getElementById('materials-repository-remote-name'),
    repositoryBranch: document.getElementById('materials-repository-branch'),
    repositoryProtocol: document.getElementById('materials-repository-protocol'),
    repositoryCredentialState: document.getElementById('materials-repository-credential-state'),
    repositoryCredentialUser: document.getElementById('materials-repository-credential-user'),
    repositoryStatus: document.getElementById('materials-repository-status'),
    repositorySyncSummary: document.getElementById('materials-repository-sync-summary'),
    repositoryCommandPreview: document.getElementById('materials-repository-command-preview'),
    repositoryCommandInput: document.getElementById('materials-repository-command-input'),
    repositoryOutput: document.getElementById('materials-repository-output'),
    repositoryAutoBindPanel: document.getElementById('materials-repository-autobind-panel'),
    repositoryAutoBindSummary: document.getElementById('materials-repository-autobind-summary'),
    repositoryAutoBindList: document.getElementById('materials-repository-autobind-list'),
    repositoryAutoBindRunBtn: document.getElementById('materials-repository-autobind-run-btn'),
    repositoryAutoBindDismissBtn: document.getElementById('materials-repository-autobind-dismiss-btn'),
    repositoryUpdateBtn: document.getElementById('materials-repository-update-btn'),
    repositoryPushBtn: document.getElementById('materials-repository-push-btn'),
    repositoryAuthBtn: document.getElementById('materials-repository-auth-btn'),
    repositoryCommandRunBtn: document.getElementById('materials-repository-command-run-btn'),
    repositoryCredentialModal: document.getElementById('materials-repository-credential-modal'),
    repositoryCredentialForm: document.getElementById('materials-repository-credential-form'),
    repositoryCredentialRemote: document.getElementById('materials-repository-credential-remote'),
    repositoryCredentialHost: document.getElementById('materials-repository-credential-host'),
    repositoryCredentialUsername: document.getElementById('materials-repository-credential-username'),
    repositoryCredentialSecret: document.getElementById('materials-repository-credential-secret'),
    repositoryCredentialAuthMode: document.getElementById('materials-repository-credential-auth-mode'),
    repositoryCredentialHint: document.getElementById('materials-repository-credential-hint'),
    repositoryCredentialSaveBtn: document.getElementById('materials-repository-credential-save-btn'),
};

const DEFAULT_AI_IMPORT_ACCEPT = refs.aiImportFileInput?.getAttribute('accept') || '';

if (refs.detail && refs.detailModalBody && refs.detail.parentElement !== refs.detailModalBody) {
    refs.detailModalBody.appendChild(refs.detail);
}

function getInitialAiGeneratePreset() {
    const params = new URLSearchParams(window.location.search);
    const initial = config.initialAiGenerate && typeof config.initialAiGenerate === 'object'
        ? config.initialAiGenerate
        : {};
    const openValue = String(params.get('open') || params.get('action') || '').trim();
    const shouldOpen = Boolean(initial.open)
        || openValue === 'ai-generate'
        || openValue === 'generate'
        || params.get('ai_generate') === '1';
    const documentGroup = normalizeKeyword(
        params.get('document_group')
        || params.get('group')
        || initial.document_group
        || initial.group
    );
    const documentType = normalizeKeyword(
        params.get('document_type')
        || params.get('type')
        || initial.document_type
        || initial.type
    );
    if (!shouldOpen && !documentGroup && !documentType) {
        return null;
    }
    return {
        open: shouldOpen,
        document_group: documentGroup,
        document_type: documentType,
        prompt: normalizeKeyword(params.get('prompt') || initial.prompt || ''),
        status: normalizeKeyword(initial.status || ''),
        blocked: Boolean(initial.blocked),
    };
}

function getInitialAiImportPreset() {
    const params = new URLSearchParams(window.location.search);
    const initial = config.initialAiImport && typeof config.initialAiImport === 'object'
        ? config.initialAiImport
        : {};
    const openValue = String(params.get('open') || params.get('action') || '').trim();
    const shouldOpen = Boolean(initial.open)
        || openValue === 'ai-import'
        || openValue === 'import'
        || params.get('ai_import') === '1';
    const documentGroup = normalizeKeyword(
        params.get('import_document_group')
        || params.get('document_group')
        || params.get('group')
        || initial.document_group
        || initial.group
    );
    const documentType = normalizeKeyword(
        params.get('import_document_type')
        || params.get('document_type')
        || params.get('type')
        || initial.document_type
        || initial.type
    );
    if (!shouldOpen && !documentGroup && !documentType && !initial.status) {
        return null;
    }
    return {
        open: shouldOpen,
        document_group: documentGroup,
        document_type: documentType,
        status: normalizeKeyword(initial.status || ''),
    };
}

function getProcessGeneratePolicy() {
    const initial = config.initialAiGenerate && typeof config.initialAiGenerate === 'object'
        ? config.initialAiGenerate
        : {};
    if (!initial.blocked) return null;
    const documentType = normalizeDocumentTypeFilter(initial.document_type || initial.type);
    return {
        document_group: normalizeKeyword(initial.document_group || initial.group || 'final_material'),
        document_type: documentType,
        label: getDocumentTypeLabel(documentType) || '过程材料',
        status: compactStatusText(initial.status, '该表需要从真实课堂数据生成，不能在材料库中泛化生成。'),
    };
}

function classroomWorkspaceGenerateUrl(offering, documentType) {
    const id = Number(offering?.id || 0);
    if (!id) return '#';
    const params = new URLSearchParams();
    params.set('open_final_material', '1');
    if (documentType) params.set('final_material_type', documentType);
    return `/classroom/${id}?${params.toString()}#materials-panel`;
}

function offeringLabel(offering) {
    return [offering?.course_name, offering?.class_name].filter(Boolean).join(' · ') || `课堂 ${offering?.id || ''}`;
}

function offeringMeta(offering) {
    return [offering?.semester, offering?.school_name, offering?.college].filter(Boolean).join(' / ');
}

function offeringSemesterKey(offering) {
    const semesterId = Number(offering?.semester_id || 0);
    if (semesterId > 0) return `id:${semesterId}`;
    const label = normalizeKeyword(offering?.semester || '');
    return label ? `label:${label}` : 'unset';
}

function compactFuzzyText(value) {
    return String(value || '')
        .normalize('NFKC')
        .toLocaleLowerCase('zh-CN')
        .replace(/[\s·•—–_\-/（）()【】[\]，,。.：:；;]+/g, '');
}

function fuzzyTextMatches(haystack, query) {
    const source = compactFuzzyText(haystack);
    const needle = compactFuzzyText(query);
    if (!needle) return true;
    if (source.includes(needle)) return true;
    let cursor = 0;
    for (const char of source) {
        if (char === needle[cursor]) cursor += 1;
        if (cursor >= needle.length) return true;
    }
    return false;
}

function resetOrdinaryGradeGeneration() {
    state.ordinaryGradeGenerate.offering = null;
    state.ordinaryGradeGenerate.candidates = [];
    state.ordinaryGradeGenerate.attendanceFreshness = {};
    state.ordinaryGradeGenerate.selections = [null, null, null, null];
    state.ordinaryGradeGenerate.roster = [];
    state.ordinaryGradeGenerate.retakeSelected = new Set();
    state.ordinaryGradeGenerate.activeStep = 0;
    state.ordinaryGradeGenerate.loading = false;
    state.ordinaryGradeGenerate.busy = false;
    state.ordinaryGradeGenerate.error = '';
    if (refs.ordinaryGradePicker) refs.ordinaryGradePicker.hidden = true;
    if (refs.ordinaryGradePickerSearch) refs.ordinaryGradePickerSearch.value = '';
    if (refs.ordinaryGradePrompt) refs.ordinaryGradePrompt.value = '';
    if (refs.ordinaryScoreFloorEnabled) refs.ordinaryScoreFloorEnabled.checked = true;
    if (refs.ordinaryScoreFloorInput) refs.ordinaryScoreFloorInput.value = '60';
    if (refs.ordinaryRetakeScore) refs.ordinaryRetakeScore.value = '60';
    if (refs.ordinaryRetakeSearch) refs.ordinaryRetakeSearch.value = '';
    if (refs.ordinaryGradeStatus) {
        refs.ordinaryGradeStatus.hidden = true;
        refs.ordinaryGradeStatus.textContent = '';
        refs.ordinaryGradeStatus.className = 'classroom-final-material-status';
        delete refs.ordinaryGradeStatus.dataset.statusKind;
    }
}

function resetExamGradeGeneration() {
    state.examGradeGenerate.offering = null;
    state.examGradeGenerate.candidates = [];
    state.examGradeGenerate.selectedId = null;
    state.examGradeGenerate.loading = false;
    state.examGradeGenerate.busy = false;
    state.examGradeGenerate.error = '';
    if (refs.examGradeStatus) {
        refs.examGradeStatus.hidden = true;
        refs.examGradeStatus.textContent = '';
        refs.examGradeStatus.className = 'classroom-final-material-status';
        delete refs.examGradeStatus.dataset.statusKind;
    }
}

function resetFinalGradeGeneration() {
    state.finalGradeGenerate.requestId += 1;
    state.finalGradeGenerate.offering = null;
    state.finalGradeGenerate.readiness = null;
    state.finalGradeGenerate.examCourseKey = '';
    state.finalGradeGenerate.candidates = [];
    state.finalGradeGenerate.sourceOverrides = {
        ordinary_grade_record: null,
        exam_grade_record: null,
    };
    state.finalGradeGenerate.loading = false;
    state.finalGradeGenerate.busy = false;
    state.finalGradeGenerate.error = '';
    if (refs.finalGradeStatus) {
        refs.finalGradeStatus.hidden = true;
        refs.finalGradeStatus.textContent = '';
        refs.finalGradeStatus.className = 'classroom-final-material-status';
        delete refs.finalGradeStatus.dataset.statusKind;
    }
}

function ordinaryGradeCandidateBuckets() {
    const candidates = state.ordinaryGradeGenerate.candidates || [];
    return {
        homework: candidates.filter((item) => item?.assessment_kind === 'homework'),
        assessment: candidates.filter((item) => item?.assessment_kind === 'midterm'),
    };
}

function ordinaryGradeStepCandidates(stepIndex) {
    const buckets = ordinaryGradeCandidateBuckets();
    return Number(stepIndex) === 3 ? buckets.assessment : buckets.homework;
}

function ordinaryGradeCandidateById(candidateId) {
    return (state.ordinaryGradeGenerate.candidates || [])
        .find((item) => Number(item?.id || 0) === Number(candidateId || 0)) || null;
}

function ordinaryGradeAttendanceLabel() {
    const freshness = state.ordinaryGradeGenerate.attendanceFreshness || {};
    if (freshness.is_fresh) {
        return `考勤已同步于 ${freshness.last_synced_at_display || '刚刚'}，生成时使用 30 分钟缓存`;
    }
    if (freshness.last_synced_at_display) {
        return `考勤上次同步于 ${freshness.last_synced_at_display}，生成前将自动刷新`;
    }
    return '考勤尚未同步，生成前将自动连接智慧课堂刷新';
}

function ordinaryGradeMinimumScore() {
    const raw = String(refs.ordinaryScoreFloorInput?.value ?? '').trim();
    return raw === '' ? Number.NaN : Number(raw);
}

function ordinaryRetakeScoreValue() {
    const raw = String(refs.ordinaryRetakeScore?.value ?? '').trim();
    return raw === '' ? Number.NaN : Number(raw);
}

function renderOrdinaryRetakePicker() {
    const generation = state.ordinaryGradeGenerate;
    const selected = generation.retakeSelected instanceof Set ? generation.retakeSelected : new Set();
    if (refs.ordinaryRetakeList) {
        const keyword = String(refs.ordinaryRetakeSearch?.value || '').trim().toLowerCase();
        const roster = Array.isArray(generation.roster) ? generation.roster : [];
        const visible = keyword
            ? roster.filter((student) => `${student.student_name || ''} ${student.student_number || ''}`.toLowerCase().includes(keyword))
            : roster;
        if (!roster.length) {
            refs.ordinaryRetakeList.innerHTML = '<div class="ordinary-grade-picker__empty"><span>当前课堂暂无在读学生名单。</span></div>';
        } else if (!visible.length) {
            refs.ordinaryRetakeList.innerHTML = '<div class="ordinary-grade-picker__empty"><span>没有匹配的学生，请调整关键词。</span></div>';
        } else {
            refs.ordinaryRetakeList.innerHTML = visible.map((student) => {
                const number = String(student.student_number || '');
                const isSelected = selected.has(number);
                return `
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass ordinary-retake-chip${isSelected ? ' is-selected' : ''}" data-materials-retake-number="${escapeHtml(number)}" title="${isSelected ? '点击取消重修标记' : '点击标记为重修/免修学生'}">
                        <b>${escapeHtml(student.student_name || '未命名')}</b>
                        <small>${escapeHtml(number)}</small>
                    </button>
                `;
            }).join('');
        }
    }
    if (refs.ordinaryRetakeSummary) {
        const score = ordinaryRetakeScoreValue();
        const scoreValid = Number.isFinite(score) && score >= 0 && score <= 100;
        refs.ordinaryRetakeSummary.textContent = !selected.size
            ? '未选择重修/免修学生：全班都按真实出勤、作业和测评计分。'
            : scoreValid
                ? `已选择 ${selected.size} 名重修/免修学生，平时成绩统一按 ${score} 分写入，其余学生不受影响。`
                : '请为重修/免修学生输入 0 到 100 之间的平时分。';
    }
}

function getManageOrdinaryGradeReadiness() {
    const generation = state.ordinaryGradeGenerate;
    if (!generation.offering) return { ready: false, message: '请先选择课堂。' };
    if (generation.loading) return { ready: false, message: '正在读取当前课堂的作业和测评...' };
    if (generation.error) return { ready: false, message: generation.error };
    const buckets = ordinaryGradeCandidateBuckets();
    if (buckets.homework.length < 3 || buckets.assessment.length < 1) {
        return {
            ready: false,
            message: `当前课堂需要 3 份作业和 1 份测评，目前识别到 ${buckets.homework.length} 份作业、${buckets.assessment.length} 份测评。可先在课堂或试卷管理页调整“平时成绩用途”。`,
        };
    }
    const selectedIds = generation.selections.map((value) => Number(value || 0));
    if (selectedIds.some((value) => value <= 0)) {
        return { ready: false, message: '请依次选择 3 份平时作业和 1 份测评。' };
    }
    if (new Set(selectedIds).size !== 4) {
        return { ready: false, message: '三次作业和一次测评不能重复。' };
    }
    if (refs.ordinaryScoreFloorEnabled?.checked) {
        const score = ordinaryGradeMinimumScore();
        if (!Number.isFinite(score) || score < 0 || score > 100) {
            return { ready: false, message: '最低平时分必须在 0 到 100 之间。' };
        }
    }
    if (generation.retakeSelected instanceof Set && generation.retakeSelected.size) {
        const retakeScore = ordinaryRetakeScoreValue();
        if (!Number.isFinite(retakeScore) || retakeScore < 0 || retakeScore > 100) {
            return { ready: false, message: '重修/免修学生的平时分必须在 0 到 100 之间。' };
        }
    }
    return { ready: true, message: '' };
}

function setManageOrdinaryGradeStatus(message = '', tone = '') {
    if (!refs.ordinaryGradeStatus) return;
    refs.ordinaryGradeStatus.hidden = !message;
    refs.ordinaryGradeStatus.textContent = message;
    refs.ordinaryGradeStatus.className = 'classroom-final-material-status';
    if (tone) {
        refs.ordinaryGradeStatus.dataset.statusKind = tone;
    } else {
        delete refs.ordinaryGradeStatus.dataset.statusKind;
    }
}

function renderManageOrdinaryGradePicker() {
    if (!refs.ordinaryGradePicker || refs.ordinaryGradePicker.hidden) return;
    const generation = state.ordinaryGradeGenerate;
    const stepIndex = Number(generation.activeStep || 0);
    const keyword = refs.ordinaryGradePickerSearch?.value || '';
    const selectedIds = generation.selections.map((value) => Number(value || 0));
    const usedByOtherStep = new Map();
    selectedIds.forEach((candidateId, index) => {
        if (candidateId > 0 && index !== stepIndex) usedByOtherStep.set(candidateId, index);
    });
    const items = ordinaryGradeStepCandidates(stepIndex).filter((item) => fuzzyTextMatches([
        item?.title,
        item?.kind === 'exam' ? '考试 测评 测验' : '作业',
        item?.status,
        item?.graded_count,
        item?.submission_count,
        item?.average_score,
    ].filter((value) => value !== null && value !== undefined).join(' '), keyword));
    if (refs.ordinaryGradePickerKicker) refs.ordinaryGradePickerKicker.textContent = `第 ${stepIndex + 1} 步`;
    if (refs.ordinaryGradePickerTitle) {
        refs.ordinaryGradePickerTitle.textContent = stepIndex === 3 ? '选择期中测验' : `选择平时作业 ${stepIndex + 1}`;
    }
    if (!refs.ordinaryGradePickerList) return;
    if (!items.length) {
        refs.ordinaryGradePickerList.innerHTML = `
            <div class="ordinary-grade-picker__empty">
                <strong>没有匹配的${stepIndex === 3 ? '期中测验' : '平时作业'}</strong>
                <span>请在课堂任务或试卷管理页确认任务分类。历史未分类任务需先确认，期末测验不能同时计入平时成绩。</span>
            </div>
        `;
        return;
    }
    refs.ordinaryGradePickerList.innerHTML = items.map((item) => {
        const candidateId = Number(item?.id || 0);
        const usedStep = usedByOtherStep.get(candidateId);
        const isCurrent = selectedIds[stepIndex] === candidateId;
        const disabled = usedStep !== undefined;
        const average = item?.average_score === null || item?.average_score === undefined
            ? '暂无均分'
            : `均分 ${item.average_score}`;
        const source = '已确认分类';
        return `
            <button data-lq-component="choice"
                type="button"
                class="lq-btn lq-btn--sm lq-domain-choice lq-btn--glass ordinary-grade-candidate${isCurrent ? ' is-selected' : ''}${disabled ? ' is-disabled' : ''}"
                data-materials-ordinary-candidate-id="${escapeHtml(String(candidateId))}"
                ${disabled ? 'disabled' : ''}
            >
                <span class="ordinary-grade-candidate__main">
                    <strong>${escapeHtml(item?.title || `作业 ${candidateId}`)}</strong>
                    <small>${escapeHtml(item?.assessment_kind_label || '历史任务')} · ${escapeHtml(source)} · 已评分 ${escapeHtml(String(item?.graded_count || 0))}/${escapeHtml(String(item?.submission_count || 0))} · ${escapeHtml(average)}</small>
                </span>
                <span class="ordinary-grade-candidate__usage">${escapeHtml(disabled ? `已用于第 ${usedStep + 1} 步` : (isCurrent ? '当前已选择' : '选择此来源'))}</span>
            </button>
        `;
    }).join('');
}

function renderManageOrdinaryGradeWizard() {
    const generation = state.ordinaryGradeGenerate;
    const selectedIds = generation.selections.map((value) => Number(value || 0));
    if (refs.ordinaryGradeClassroomName) {
        refs.ordinaryGradeClassroomName.textContent = offeringLabel(generation.offering);
    }
    if (refs.ordinaryAttendanceFreshness) {
        refs.ordinaryAttendanceFreshness.textContent = ordinaryGradeAttendanceLabel();
        refs.ordinaryAttendanceFreshness.classList.toggle('is-fresh', Boolean(generation.attendanceFreshness?.is_fresh));
    }
    refs.ordinaryGradeStepCards.forEach((card, stepIndex) => {
        const candidate = ordinaryGradeCandidateById(selectedIds[stepIndex]);
        const detail = refs.ordinaryGradeSelectionDetails[stepIndex];
        card.classList.toggle('is-selected', Boolean(candidate));
        card.classList.toggle('is-active', !refs.ordinaryGradePicker?.hidden && generation.activeStep === stepIndex);
        if (detail) {
            detail.textContent = candidate
                ? `${candidate.title} · 已评分 ${candidate.graded_count || 0}/${candidate.submission_count || 0}${candidate.average_score === null || candidate.average_score === undefined ? '' : ` · 均分 ${candidate.average_score}`}`
                : (stepIndex === 3 ? '尚未选择，将只显示测评、测试或考试' : '尚未选择，点击查看当前课堂作业');
        }
        const action = card.querySelector('.ordinary-grade-step-card__action');
        if (action) action.textContent = candidate ? '更换' : '选择';
    });
    refs.ordinaryGradeProgressSteps.forEach((item, stepIndex) => {
        const complete = stepIndex < 4 ? selectedIds[stepIndex] > 0 : selectedIds.every((value) => value > 0);
        item.classList.toggle('is-complete', complete);
        item.classList.toggle(
            'is-active',
            stepIndex < 4
                ? (!refs.ordinaryGradePicker?.hidden && generation.activeStep === stepIndex)
                : selectedIds.every((value) => value > 0),
        );
    });
    const floorEnabled = Boolean(refs.ordinaryScoreFloorEnabled?.checked);
    const floorScore = ordinaryGradeMinimumScore();
    if (refs.ordinaryScoreFloorInput) refs.ordinaryScoreFloorInput.disabled = !floorEnabled;
    if (refs.ordinaryScoreFloorSummary) {
        refs.ordinaryScoreFloorSummary.textContent = !floorEnabled
            ? '已关闭最低分保护：所有学生均按真实出勤、作业和测评成绩计算。'
            : Number.isFinite(floorScore) && floorScore >= 0 && floorScore <= 100
                ? `出勤率达到 70% 的学生，若公式平时分低于 ${floorScore} 分，系统只上调所选作业和测评；出勤率保持真实。`
                : '请输入 0 到 100 之间的最低平时分。';
    }
    const readiness = getManageOrdinaryGradeReadiness();
    if (!generation.busy) setManageOrdinaryGradeStatus(readiness.ready ? '' : readiness.message, readiness.ready ? '' : 'blocking');
    if (refs.classroomGenerateSubmitBtn) {
        refs.classroomGenerateSubmitBtn.disabled = generation.busy || !readiness.ready;
        refs.classroomGenerateSubmitBtn.textContent = generation.busy
            ? '正在生成...'
            : (readiness.ready ? '生成并保存' : '请先补齐来源');
        refs.classroomGenerateSubmitBtn.title = readiness.message || '';
    }
    refs.classroomGenerateModal?.querySelectorAll('[data-dismiss="modal"], .modal-close').forEach((button) => {
        button.disabled = generation.busy;
    });
    if (refs.classroomGenerateBackBtn) refs.classroomGenerateBackBtn.disabled = generation.busy;
    renderManageOrdinaryGradePicker();
    renderOrdinaryRetakePicker();
}

function openManageOrdinaryGradePicker(stepIndex) {
    state.ordinaryGradeGenerate.activeStep = Math.max(0, Math.min(3, Number(stepIndex || 0)));
    if (refs.ordinaryGradePicker) refs.ordinaryGradePicker.hidden = false;
    if (refs.ordinaryGradePickerSearch) refs.ordinaryGradePickerSearch.value = '';
    renderManageOrdinaryGradeWizard();
    window.setTimeout(() => refs.ordinaryGradePickerSearch?.focus(), 60);
}

function selectManageOrdinaryGradeCandidate(candidateId) {
    const generation = state.ordinaryGradeGenerate;
    const stepIndex = Number(generation.activeStep || 0);
    const numericId = Number(candidateId || 0);
    if (numericId <= 0) return;
    if (generation.selections.some((value, index) => index !== stepIndex && Number(value || 0) === numericId)) {
        showToast('这份来源已用于其他步骤，请选择另一份作业或测评。', 'warning');
        return;
    }
    generation.selections[stepIndex] = numericId;
    const nextIncomplete = generation.selections.findIndex((value, index) => index > stepIndex && !value);
    if (nextIncomplete >= 0) {
        openManageOrdinaryGradePicker(nextIncomplete);
        return;
    }
    if (refs.ordinaryGradePicker) refs.ordinaryGradePicker.hidden = true;
    renderManageOrdinaryGradeWizard();
    if (stepIndex === 3) {
        refs.ordinaryGradePrompt?.focus();
        refs.ordinaryGradePrompt?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
}

async function openManageOrdinaryGradeWizard(offering) {
    const offeringId = Number(offering?.id || 0);
    if (!offeringId) return;
    resetOrdinaryGradeGeneration();
    state.ordinaryGradeGenerate.offering = offering;
    state.ordinaryGradeGenerate.loading = true;
    if (refs.classroomGeneratePickerStage) refs.classroomGeneratePickerStage.hidden = true;
    if (refs.ordinaryGradeWizard) refs.ordinaryGradeWizard.hidden = false;
    if (refs.examGradeWizard) refs.examGradeWizard.hidden = true;
    if (refs.finalGradeWizard) refs.finalGradeWizard.hidden = true;
    if (refs.classroomGenerateBackBtn) refs.classroomGenerateBackBtn.hidden = false;
    if (refs.classroomGenerateSubmitBtn) refs.classroomGenerateSubmitBtn.hidden = false;
    if (refs.classroomGenerateStatus) refs.classroomGenerateStatus.hidden = true;
    refs.classroomGenerateModal?.querySelector('.materials-classroom-generate-dialog')?.classList.add('is-wizard');
    refs.classroomGenerateTitle.textContent = '生成学生平时成绩记录表';
    refs.classroomGenerateSubtitle.textContent = `${offeringLabel(offering)} · 生成完成后仍停留在当前页面`;
    renderManageOrdinaryGradeWizard();
    try {
        const data = await apiFetch(`/api/classrooms/${offeringId}/ordinary-grade-record/candidates`, { silent: true });
        state.ordinaryGradeGenerate.candidates = Array.isArray(data.items) ? data.items : [];
        state.ordinaryGradeGenerate.attendanceFreshness = data.attendance_sync || {};
        state.ordinaryGradeGenerate.roster = Array.isArray(data.roster) ? data.roster : [];
        state.ordinaryGradeGenerate.error = '';
        const buckets = ordinaryGradeCandidateBuckets();
        if (buckets.homework.length >= 3 && buckets.assessment.length >= 1) {
            openManageOrdinaryGradePicker(0);
        }
    } catch (error) {
        state.ordinaryGradeGenerate.error = error.message || '读取作业和测评失败，请稍后重试。';
    } finally {
        state.ordinaryGradeGenerate.loading = false;
        renderManageOrdinaryGradeWizard();
    }
}

function returnToClassroomGeneratePicker() {
    if (state.ordinaryGradeGenerate.busy || state.examGradeGenerate.busy || state.finalGradeGenerate.busy) return;
    resetOrdinaryGradeGeneration();
    resetExamGradeGeneration();
    resetFinalGradeGeneration();
    if (refs.classroomGeneratePickerStage) refs.classroomGeneratePickerStage.hidden = false;
    if (refs.ordinaryGradeWizard) refs.ordinaryGradeWizard.hidden = true;
    if (refs.examGradeWizard) refs.examGradeWizard.hidden = true;
    if (refs.classroomGenerateBackBtn) refs.classroomGenerateBackBtn.hidden = true;
    if (refs.classroomGenerateSubmitBtn) refs.classroomGenerateSubmitBtn.hidden = true;
    if (refs.classroomGenerateStatus) refs.classroomGenerateStatus.hidden = false;
    refs.classroomGenerateModal?.querySelector('.materials-classroom-generate-dialog')?.classList.remove('is-wizard');
    renderClassroomGenerateOptions(getProcessGeneratePolicy());
}

async function revealRecentlyGeneratedMaterial(materialId) {
    const normalizedId = Number(materialId || 0);
    if (!normalizedId) return;
    state.recentGeneratedMaterialId = normalizedId;
    state.activeMaterialId = normalizedId;
    await loadLibrary(state.currentParentId, false, { revealId: normalizedId });
    if (!state.items.some((item) => Number(item.id) === normalizedId)) {
        state.filters.keyword = '';
        state.filters.scopeLevel = 'all';
        state.filters.school = '';
        state.filters.department = '';
        state.filters.college = '';
        state.filters.course = '';
        state.filters.className = '';
        await loadLibrary(state.currentParentId, false, { revealId: normalizedId });
    }
    window.requestAnimationFrame(() => {
        const row = refs.listBody?.querySelector(`[data-id="${normalizedId}"]`);
        row?.scrollIntoView({ behavior: 'smooth', block: 'center' });
        window.setTimeout(() => {
            state.recentGeneratedHighlightArmed = true;
        }, 350);
    });
}

function clearRecentGeneratedHighlight() {
    if (!state.recentGeneratedHighlightArmed || !state.recentGeneratedMaterialId) return;
    state.recentGeneratedMaterialId = null;
    state.recentGeneratedHighlightArmed = false;
    renderList();
}

async function submitManageOrdinaryGradeGeneration() {
    const generation = state.ordinaryGradeGenerate;
    const readiness = getManageOrdinaryGradeReadiness();
    if (!readiness.ready || generation.busy) {
        setManageOrdinaryGradeStatus(readiness.message || '请先补齐来源。', 'blocking');
        return;
    }
    const offeringId = Number(generation.offering?.id || 0);
    const selectedIds = generation.selections.map((value) => Number(value || 0));
    const prompt = refs.ordinaryGradePrompt?.value || '';
    generation.busy = true;
    renderManageOrdinaryGradeWizard();
    setManageOrdinaryGradeStatus('正在核对考勤缓存、计算成绩并生成 Excel，请勿重复提交...', 'progress');
    try {
        const data = await submitGradeMaterialWithPreflight(`/api/classrooms/${offeringId}/final-materials/generate`, {
            method: 'POST',
            body: {
                document_type: 'ordinary_grade_record',
                prompt,
                parent_id: state.currentParentId,
                homework_assignment_ids: selectedIds.slice(0, 3),
                assessment_assignment_id: selectedIds[3],
                minimum_ordinary_score_enabled: Boolean(refs.ordinaryScoreFloorEnabled?.checked),
                minimum_ordinary_score: Number.isFinite(ordinaryGradeMinimumScore()) ? ordinaryGradeMinimumScore() : 60,
                retake_students: Array.from(
                    generation.retakeSelected instanceof Set ? generation.retakeSelected : [],
                ).map((studentNumber) => ({
                    student_number: studentNumber,
                    ordinary_score: ordinaryRetakeScoreValue(),
                })),
            },
        });
        if (!data) { setManageOrdinaryGradeStatus('已取消生成，课堂成绩与材料保持不变。', ''); return; }
        await recordMaterialPromptBestEffort(refs.ordinaryGradePrompt, prompt);
        const materialId = Number(data?.task?.package_material_id || 0);
        closeModal('materials-classroom-generate-modal');
        resetOrdinaryGradeGeneration();
        showToast(data.message || '平时成绩记录表已生成', 'success', 5200);
        await revealRecentlyGeneratedMaterial(materialId);
    } catch (error) {
        setManageOrdinaryGradeStatus(error.message || '生成失败，请核对课堂来源后重试。', 'error');
        showToast(error.message || '生成失败，请稍后重试。', 'error');
    } finally {
        generation.busy = false;
        renderManageOrdinaryGradeWizard();
    }
}

function examGradeCandidateEligible(item) {
    if (!item) return false;
    if (typeof item.eligible === 'boolean') return item.eligible;
    return Number(item.section_count || 0) > 0
        && Number(item.total_score || 0) > 0
        && Number(item.graded_count || 0) > 0;
}

function examGradeCandidateById(candidateId) {
    return (state.examGradeGenerate.candidates || [])
        .find((item) => Number(item?.id || 0) === Number(candidateId || 0)) || null;
}

function getManageExamGradeReadiness() {
    const generation = state.examGradeGenerate;
    if (!generation.offering) return { ready: false, message: '请先选择课堂。' };
    if (generation.loading) return { ready: false, message: '正在读取当前课堂的考试、试卷结构和评分进度...' };
    if (generation.error) return { ready: false, message: generation.error };
    const eligible = generation.candidates.filter(examGradeCandidateEligible);
    if (!eligible.length) {
        return {
            ready: false,
            message: '当前课堂没有可生成的考试：需要绑定试卷、配置可识别的大题分值，并至少完成 1 名学生的评分。',
        };
    }
    const selected = examGradeCandidateById(generation.selectedId);
    if (!selected) return { ready: false, message: '请选择一场用于生成考核登分表的考试。' };
    if (!examGradeCandidateEligible(selected)) {
        return { ready: false, message: selected.blocking_reason || '所选考试尚不满足生成条件。' };
    }
    return { ready: true, message: '' };
}

function setManageExamGradeStatus(message = '', tone = '') {
    if (!refs.examGradeStatus) return;
    refs.examGradeStatus.hidden = !message;
    refs.examGradeStatus.textContent = message;
    refs.examGradeStatus.className = 'classroom-final-material-status';
    if (tone) {
        refs.examGradeStatus.dataset.statusKind = tone;
    } else {
        delete refs.examGradeStatus.dataset.statusKind;
    }
}

function renderManageExamGradeWizard() {
    const generation = state.examGradeGenerate;
    const candidates = generation.candidates || [];
    const eligible = candidates.filter(examGradeCandidateEligible);
    const selectedCandidate = examGradeCandidateById(generation.selectedId);
    if (refs.examGradeClassroomName) {
        refs.examGradeClassroomName.textContent = offeringLabel(generation.offering);
    }
    if (refs.examGradeSummary) {
        refs.examGradeSummary.textContent = generation.loading
            ? '正在核对考试与评分数据…'
            : (selectedCandidate
                ? `${Number(selectedCandidate.roster_count || 0)} 人连续总表 · 已评分 ${Number(selectedCandidate.graded_count || 0)} 人`
                : `${eligible.length} 场可生成 / ${candidates.length} 场已绑定试卷`);
        refs.examGradeSummary.classList.toggle('is-fresh', !generation.loading && eligible.length > 0);
    }
    if (refs.examGradeCandidateList) {
        if (generation.loading) {
            refs.examGradeCandidateList.innerHTML = '<div class="ordinary-grade-picker__empty"><strong>正在读取考试</strong><span>同时核对试卷大题、满分、课堂名单和评分覆盖情况。</span></div>';
        } else if (generation.error) {
            refs.examGradeCandidateList.innerHTML = `<div class="ordinary-grade-picker__empty"><strong>读取失败</strong><span>${escapeHtml(generation.error)}</span></div>`;
        } else if (!candidates.length) {
            refs.examGradeCandidateList.innerHTML = '<div class="ordinary-grade-picker__empty"><strong>还没有已确认的期末测验</strong><span>先在课堂确认任务分类。按大题登记的成绩表还需要完整的试卷评分结构。</span></div>';
        } else {
            refs.examGradeCandidateList.innerHTML = candidates.map((item) => {
                const candidateId = Number(item?.id || 0);
                const usable = examGradeCandidateEligible(item);
                const selected = candidateId === Number(generation.selectedId || 0);
                const rosterCount = Number(item?.roster_count || item?.submission_count || 0);
                const gradedCount = Number(item?.graded_count || 0);
                const average = item?.average_score === null || item?.average_score === undefined
                    ? '暂无均分'
                    : `均分 ${item.average_score}`;
                const coverage = rosterCount > 0
                    ? `已评分 ${gradedCount}/${rosterCount} 人`
                    : `已评分 ${gradedCount} 人`;
                const sourceTitle = item?.exam_paper_title || '未绑定结构化试卷';
                const timing = item?.due_at ? `截止 ${formatDateLabel(item.due_at)}` : '未设置截止时间';
                return `
                    <button data-lq-component="choice"
                        type="button"
                        class="lq-btn lq-btn--sm lq-domain-choice lq-btn--glass ordinary-grade-candidate exam-grade-candidate${selected ? ' is-selected' : ''}${usable ? '' : ' is-disabled'}"
                        data-materials-exam-candidate-id="${escapeHtml(String(candidateId))}"
                        ${usable ? '' : 'disabled'}
                    >
                        <span class="ordinary-grade-candidate__main">
                            <strong>${escapeHtml(item?.title || `考试 ${candidateId}`)}</strong>
                            <small>${escapeHtml(sourceTitle)} · 全班 ${escapeHtml(String(rosterCount))} 人按顺序进入同一张总表 · ${escapeHtml(String(item?.section_count || 0))} 个大题 / 满分 ${escapeHtml(String(item?.total_score || 0))}</small>
                            <small>${escapeHtml(coverage)} · ${escapeHtml(average)}</small>
                            <small>${escapeHtml(timing)}${usable ? '' : ` · ${escapeHtml(item?.blocking_reason || '暂不可生成')}`}</small>
                        </span>
                        <span class="ordinary-grade-candidate__usage">${escapeHtml(usable ? (selected ? '已选择' : '选择此考试') : '暂不可用')}</span>
                    </button>
                `;
            }).join('');
        }
    }
    const readiness = getManageExamGradeReadiness();
    if (!generation.busy) {
        setManageExamGradeStatus(readiness.ready ? '' : readiness.message, readiness.ready ? '' : 'blocking');
    }
    if (refs.classroomGenerateSubmitBtn) {
        refs.classroomGenerateSubmitBtn.disabled = generation.busy || !readiness.ready;
        refs.classroomGenerateSubmitBtn.textContent = generation.busy
            ? '正在生成 Excel...'
            : (readiness.ready ? '生成并保存' : '请先选择可用考试');
        refs.classroomGenerateSubmitBtn.title = readiness.message || '';
    }
    refs.classroomGenerateModal?.querySelectorAll('[data-dismiss="modal"], .modal-close').forEach((button) => {
        button.disabled = generation.busy;
    });
    if (refs.classroomGenerateBackBtn) refs.classroomGenerateBackBtn.disabled = generation.busy;
}

async function openManageExamGradeWizard(offering) {
    const offeringId = Number(offering?.id || 0);
    if (!offeringId) return;
    resetExamGradeGeneration();
    state.examGradeGenerate.offering = offering;
    state.examGradeGenerate.loading = true;
    if (refs.classroomGeneratePickerStage) refs.classroomGeneratePickerStage.hidden = true;
    if (refs.ordinaryGradeWizard) refs.ordinaryGradeWizard.hidden = true;
    if (refs.examGradeWizard) refs.examGradeWizard.hidden = false;
    if (refs.finalGradeWizard) refs.finalGradeWizard.hidden = true;
    if (refs.classroomGenerateBackBtn) refs.classroomGenerateBackBtn.hidden = false;
    if (refs.classroomGenerateSubmitBtn) refs.classroomGenerateSubmitBtn.hidden = false;
    if (refs.classroomGenerateStatus) refs.classroomGenerateStatus.hidden = true;
    refs.classroomGenerateModal?.querySelector('.materials-classroom-generate-dialog')?.classList.add('is-wizard');
    refs.classroomGenerateTitle.textContent = '生成考核登分表';
    refs.classroomGenerateSubtitle.textContent = `${offeringLabel(offering)} · 全班学生同一张连续总表 · 生成完成后仍停留在当前列表`;
    renderManageExamGradeWizard();
    try {
        const data = await apiFetch(`/api/classrooms/${offeringId}/exam-grade-record/candidates`, { silent: true });
        state.examGradeGenerate.candidates = Array.isArray(data.items) ? data.items : [];
        const eligible = state.examGradeGenerate.candidates.filter(examGradeCandidateEligible);
        state.examGradeGenerate.selectedId = eligible.length === 1 ? Number(eligible[0].id) : null;
        state.examGradeGenerate.error = '';
    } catch (error) {
        state.examGradeGenerate.error = error.message || '读取考试候选失败，请稍后重试。';
    } finally {
        state.examGradeGenerate.loading = false;
        renderManageExamGradeWizard();
    }
}

async function submitManageExamGradeGeneration() {
    const generation = state.examGradeGenerate;
    const readiness = getManageExamGradeReadiness();
    if (!readiness.ready || generation.busy) {
        setManageExamGradeStatus(readiness.message || '请选择可用考试。', 'blocking');
        return;
    }
    const offeringId = Number(generation.offering?.id || 0);
    generation.busy = true;
    renderManageExamGradeWizard();
    setManageExamGradeStatus('正在按名单顺序把全班学生写入同一张连续总表，并核对大题得分与总分，请勿重复提交...', 'progress');
    try {
        const data = await submitGradeMaterialWithPreflight(`/api/classrooms/${offeringId}/final-materials/generate`, {
            method: 'POST',
            body: {
                document_type: 'exam_grade_record',
                parent_id: state.currentParentId,
                exam_assignment_id: Number(generation.selectedId),
            },
        });
        if (!data) { setManageExamGradeStatus('已取消生成，课堂成绩与材料保持不变。', ''); return; }
        const materialId = Number(data?.task?.package_material_id || 0);
        closeModal('materials-classroom-generate-modal');
        resetExamGradeGeneration();
        showToast(data.message || '考核登分表已生成', 'success', 5200);
        await revealRecentlyGeneratedMaterial(materialId);
    } catch (error) {
        setManageExamGradeStatus(error.message || '生成失败，请核对考试评分后重试。', 'error');
        showToast(error.message || '生成失败，请稍后重试。', 'error');
    } finally {
        generation.busy = false;
        renderManageExamGradeWizard();
    }
}

function setManageFinalGradeStatus(message = '', tone = '') {
    if (!refs.finalGradeStatus) return;
    refs.finalGradeStatus.hidden = !message;
    refs.finalGradeStatus.textContent = message;
    refs.finalGradeStatus.className = 'classroom-final-material-status';
    if (tone) refs.finalGradeStatus.dataset.statusKind = tone;
    else delete refs.finalGradeStatus.dataset.statusKind;
}

function renderFinalGradeSourceCard(source, key) {
    const isReady = Boolean(source?.ready);
    const found = Boolean(source?.record_found);
    const label = source?.label || (key === 'ordinary_grade_record' ? '平时成绩表' : '考核登分表');
    const matched = Number(source?.matched_count || 0);
    const missing = Number(source?.missing_count || 0);
    const conflicts = Number(source?.conflict_count || 0);
    const duplicates = Number(source?.duplicate_count || 0);
    const extras = Number(source?.extra_count || 0);
    const isManual = source?.selection_mode === 'manual';
    const contextMismatches = Array.isArray(source?.context_mismatches)
        ? source.context_mismatches
        : [];
    const aligned = Number(source?.auto_aligned_count || 0);
    const meta = found
        ? `${matched} 人已匹配${aligned ? ` · 已按教务名单更正姓名 ${aligned} 人` : ''}${missing ? ` · 缺 ${missing} 人` : ''}${conflicts ? ` · 冲突 ${conflicts} 人` : ''}${duplicates ? ` · 重复学号 ${duplicates} 个` : ''}${extras ? ` · 来源多 ${extras} 人（不写入）` : ''}`
        : '尚未找到严格对应材料';
    const issueItems = [
        ...(Array.isArray(source?.auto_aligned_students) ? source.auto_aligned_students.map((item) => ({
            tone: 'extra',
            label: '已更正',
            text: `${item?.student_number || '无学号'} · 来源“${item?.source_name || '（空白）'}”已按教务名单更正为“${item?.roster_name || ''}”`,
            targets: [],
        })) : []),
        ...(Array.isArray(source?.missing_students) ? source.missing_students.map((item) => ({
            tone: 'missing',
            label: '缺少成绩',
            text: `${item?.student_name || '未命名'} · ${item?.student_number || '无学号'}`,
            targets: Array.isArray(item?.jump_targets) ? item.jump_targets : [],
        })) : []),
        ...(Array.isArray(source?.conflicts) ? source.conflicts.map((item) => ({
            tone: 'conflict',
            label: '姓名冲突',
            text: `${item?.student_number || '无学号'} · 名单“${item?.roster_name || ''}” / 来源“${item?.source_name || ''}”`,
            targets: Array.isArray(item?.jump_targets) ? item.jump_targets : [],
        })) : []),
        ...(Array.isArray(source?.duplicate_students) ? source.duplicate_students.map((item) => ({
            tone: 'duplicate',
            label: '重复学号',
            text: `${item?.student_name || '未命名'} · ${item?.student_number || '无学号'}`,
            targets: Array.isArray(item?.jump_targets) ? item.jump_targets : [],
        })) : []),
        ...(Array.isArray(source?.extra_students) ? source.extra_students.map((item) => ({
            tone: 'extra',
            label: '来源多出',
            text: `${item?.student_name || '未命名'} · ${item?.student_number || '无学号'}（不会写入）`,
            targets: [],
        })) : []),
    ];
    const renderIssueBody = (item) => {
        const targets = Array.isArray(item.targets) ? item.targets.filter((target) => target && target.url) : [];
        if (!targets.length) return escapeHtml(item.text);
        const [first, ...rest] = targets;
        const nameLink = `<a class="final-grade-issue-jump" href="${escapeHtml(first.url)}" target="_blank" rel="noopener" title="打开“${escapeHtml(first.title || '对应题目')}”并定位到该学生进行查看和补分">${escapeHtml(item.text)}</a>`;
        const sourceLinks = targets.map((target) => `<a class="final-grade-issue-source" href="${escapeHtml(target.url)}" target="_blank" rel="noopener" title="打开并定位到该学生">${escapeHtml(target.title || '查看')}</a>`).join('');
        return `${nameLink}<i class="final-grade-issue-sources">${targets.length > 1 ? '缺分来源：' : '来源：'}${sourceLinks}</i>`;
    };
    const issueDetails = issueItems.length ? `
        <details class="final-grade-source-card__issues">
            <summary data-lq-component="disclosure" class="lq-disclosure-trigger">查看 ${escapeHtml(String(issueItems.length))} 项人员明细</summary>
            <div>${issueItems.map((item) => `
                <span data-tone="${escapeHtml(item.tone)}"><b>${escapeHtml(item.label)}</b><span class="final-grade-issue-body">${renderIssueBody(item)}</span></span>
            `).join('')}</div>
        </details>
    ` : '';
    const actionLabel = found ? `重新生成或检查${label}` : `前往生成${label}`;
    const selectionLabel = isManual ? '手动选择' : '自动匹配';
    const contextWarning = contextMismatches.length ? `
        <details class="final-grade-source-card__issues">
            <summary data-lq-component="disclosure" class="lq-disclosure-trigger">查看 ${escapeHtml(String(contextMismatches.length))} 项归属差异</summary>
            <div>${contextMismatches.map((item) => `
                <span data-tone="extra"><b>已记录</b><span class="final-grade-issue-body">${escapeHtml(item)}</span></span>
            `).join('')}</div>
        </details>
    ` : '';
    return `
        <article class="final-grade-source-card${isReady ? ' is-ready' : ' is-blocking'}">
            <div class="final-grade-source-card__status">${isReady ? (extras ? `已就绪 · 忽略 ${extras} 人` : '已就绪') : (found ? '需处理' : '缺少来源')} · ${selectionLabel}</div>
            <strong>${escapeHtml(label)}</strong>
            ${found && source?.source_name ? `<small>${escapeHtml(source.source_name)}</small>` : ''}
            <small>${escapeHtml(meta)}</small>
            <p>${escapeHtml(source?.message || '')}</p>
            ${issueDetails}
            ${contextWarning}
            ${isReady ? `<span>记录 #${escapeHtml(String(source?.record_id || ''))} · ${escapeHtml(formatDateLabel(source?.updated_at))} · 近似度 ${escapeHtml(String(source?.similarity_score ?? '—'))}</span>` : ''}
            <div>
                ${isReady ? '' : `<a data-lq-component="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm" href="${escapeHtml(source?.generate_url || '#')}" target="_blank" rel="noopener">${escapeHtml(actionLabel)}</a>`}
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm" data-materials-final-grade-manual-source="${escapeHtml(key)}">${isManual ? '更换材料' : '手动选择'}</button>
            </div>
        </article>
    `;
}

function finalGradeSourceLabel(documentType) {
    return documentType === 'ordinary_grade_record' ? '平时成绩表' : '考核登分表';
}

function renderFinalGradeSourceCandidate(candidate, selectedId) {
    const selectable = Boolean(candidate?.selectable);
    const selected = Number(candidate?.record_id || 0) === Number(selectedId || 0);
    const fields = candidate?.fields || {};
    const identity = [
        fields.academic_year,
        fields.semester,
        fields.course_name,
        fields.class_name,
    ].filter(Boolean).join(' · ');
    const mismatchText = Array.isArray(candidate?.context_mismatches) && candidate.context_mismatches.length
        ? `归属提示：${candidate.context_mismatches.join('；')}`
        : '学年、学期、课程和班级归属一致';
    const matchText = [
        `${Number(candidate?.matched_count || 0)} 人匹配`,
        Number(candidate?.missing_count || 0) ? `缺 ${Number(candidate.missing_count)} 人` : '',
        Number(candidate?.conflict_count || 0) ? `冲突 ${Number(candidate.conflict_count)} 人` : '',
        Number(candidate?.duplicate_count || 0) ? `重复学号 ${Number(candidate.duplicate_count)} 个` : '',
        Number(candidate?.extra_count || 0) ? `多出 ${Number(candidate.extra_count)} 人（忽略）` : '',
    ].filter(Boolean).join(' · ');
    return `
        <button data-lq-component="choice"
            type="button"
            class="lq-btn lq-btn--sm lq-domain-choice lq-btn--glass ordinary-grade-candidate${selected ? ' is-selected' : ''}"
            data-materials-final-grade-source-record-id="${escapeHtml(String(candidate?.record_id || ''))}"
            ${selectable ? '' : 'disabled aria-disabled="true"'}
            title="${escapeHtml(candidate?.selection_message || '')}">
            <span class="ordinary-grade-candidate__main">
                <strong>${escapeHtml(candidate?.title || `${finalGradeSourceLabel(candidate?.document_type)} #${candidate?.record_id || ''}`)}</strong>
                <small>${escapeHtml(identity || '材料未填写完整归属信息')}</small>
                <small>${escapeHtml(matchText)} · 近似度 ${escapeHtml(String(candidate?.similarity_score ?? 0))}</small>
                <small>${escapeHtml(mismatchText)}</small>
                ${selectable ? '' : `<small>${escapeHtml(candidate?.selection_message || '内容核对未通过，不能选用。')}</small>`}
            </span>
            <span class="ordinary-grade-candidate__usage">${selected ? '当前选用' : (selectable ? '选择' : '不可选')}</span>
        </button>
    `;
}

function openManageFinalGradeSourcePicker(documentType) {
    if (!['ordinary_grade_record', 'exam_grade_record'].includes(documentType)) return;
    const generation = state.finalGradeGenerate;
    const offeringId = Number(generation.offering?.id || 0);
    if (!offeringId || generation.loading || generation.busy) return;
    const label = finalGradeSourceLabel(documentType);
    const overrideId = Number(generation.sourceOverrides?.[documentType] || 0);
    const currentId = overrideId || Number(generation.readiness?.sources?.[documentType]?.record_id || 0);
    openProcessMaterialModal(
        `手动选择${label}`,
        '<div class="ordinary-grade-picker__empty" role="status"><span class="spinner spinner-sm" aria-hidden="true"></span><strong>正在读取并核对可选材料…</strong></div>',
        {
            wide: true,
            footerHtml: `
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--ghost lq-btn--ghost" data-materials-final-grade-source-auto ${overrideId ? '' : 'disabled'}>恢复自动匹配</button>
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--ghost lq-btn--ghost" data-pm-close>关闭</button>
            `,
            onMount: (overlay, close) => {
                const body = overlay.querySelector('.lp-modal__body');
                const autoButton = overlay.querySelector('[data-materials-final-grade-source-auto]');
                autoButton?.addEventListener('click', async () => {
                    generation.sourceOverrides[documentType] = null;
                    close();
                    await prepareManageFinalGradeGeneration(generation.examCourseKey);
                });
                apiFetch(
                    `/api/classrooms/${offeringId}/final-grade-transcript/source-candidates?document_type=${encodeURIComponent(documentType)}`,
                    { silent: true },
                ).then((data) => {
                    const items = Array.isArray(data?.items) ? data.items : [];
                    if (!body) return;
                    body.innerHTML = items.length ? `
                        <div class="exam-grade-candidate-panel__header">
                            <div>
                                <span>按近似度从高到低</span>
                                <strong>共 ${escapeHtml(String(items.length))} 份${escapeHtml(label)}</strong>
                            </div>
                            <small>只有学号、姓名和成绩逐人核对通过的材料可选；归属差异会再次确认并写入审计。</small>
                        </div>
                        <div class="ordinary-grade-picker__list">${items.map((item) => renderFinalGradeSourceCandidate(item, currentId)).join('')}</div>
                    ` : '<div class="ordinary-grade-picker__empty"><strong>暂无已解析材料</strong><span>请先导入或生成该类成绩材料，再返回此处选择。</span></div>';
                    body.querySelectorAll('[data-materials-final-grade-source-record-id]').forEach((button) => {
                        button.addEventListener('click', async () => {
                            if (button.disabled) return;
                            const recordId = Number(button.dataset.materialsFinalGradeSourceRecordId || 0);
                            const candidate = items.find((item) => Number(item?.record_id || 0) === recordId);
                            if (!candidate?.selectable) {
                                showToast(candidate?.selection_message || '材料内容核对未通过，不能选用。', 'error');
                                return;
                            }
                            const mismatches = Array.isArray(candidate.context_mismatches)
                                ? candidate.context_mismatches
                                : [];
                            if (mismatches.length) {
                                const confirmed = await openProcessMaterialConfirm({
                                    title: `确认选用这份${label}`,
                                    message: '学生学号、姓名和成绩已全部核对通过，但材料归属信息与当前课堂存在差异。',
                                    detail: `${mismatches.slice(0, 4).join('；')}。确认后系统会使用当前课堂信息生成，并把差异写入后台审计。`,
                                    confirmText: '确认选用',
                                });
                                if (!confirmed) return;
                            }
                            generation.sourceOverrides[documentType] = recordId;
                            close();
                            await prepareManageFinalGradeGeneration(generation.examCourseKey);
                        });
                    });
                }).catch((error) => {
                    if (!body) return;
                    body.innerHTML = `<div class="ordinary-grade-picker__empty"><strong>材料列表读取失败</strong><span>${escapeHtml(error.message || '请稍后重试。')}</span></div>`;
                });
            },
        },
    );
}

function getManageFinalGradeReadiness() {
    const generation = state.finalGradeGenerate;
    if (!generation.offering) return { ready: false, message: '请先选择课堂。' };
    if (generation.loading) return { ready: false, message: '正在检查教务名单缓存并核对两份成绩来源…' };
    if (generation.error) return { ready: false, message: generation.error };
    if (generation.candidates.length && !generation.examCourseKey) {
        return { ready: false, message: '请先选择教务系统中的对应考试课程。' };
    }
    const readiness = generation.readiness;
    if (!readiness?.ready) return { ready: false, message: readiness?.message || '名单或成绩来源尚未准备完成。' };
    return { ready: true, message: '' };
}

function renderManageFinalGradeWizard() {
    const generation = state.finalGradeGenerate;
    const readiness = generation.readiness || {};
    const roster = readiness.roster || {};
    const sources = readiness.sources || {};
    const rosterSync = readiness.roster_sync || {};
    const freshness = rosterSync.freshness || {};
    const isWaiting = Boolean(generation.loading || generation.busy);
    const remainingMinutes = Math.max(0, Math.ceil(Number(freshness.remaining_seconds || 0) / 60));
    if (refs.finalGradeClassroomName) refs.finalGradeClassroomName.textContent = offeringLabel(generation.offering);
    if (refs.finalGradeSummary) {
        refs.finalGradeSummary.textContent = generation.loading
            ? '正在检查名单缓存并核对…'
            : (rosterSync.cache_hit
                ? `已用 30 分钟缓存${remainingMinutes ? ` · 约 ${remainingMinutes} 分钟后到期` : ''}`
                : (readiness.ready ? `${Number(roster.student_count || 0)} 人全部核对完成` : '等待补齐来源'));
        refs.finalGradeSummary.classList.toggle('is-fresh', Boolean(readiness.ready));
        refs.finalGradeSummary.classList.toggle('is-loading', Boolean(generation.loading));
    }
    if (refs.finalGradeCourseChoice) {
        refs.finalGradeCourseChoice.hidden = !generation.candidates.length;
    }
    if (refs.finalGradeCourseList) {
        refs.finalGradeCourseList.innerHTML = generation.candidates.map((candidate) => {
            const key = String(candidate?.exam_course_key || '');
            const selected = key === generation.examCourseKey;
            return `
                <button data-lq-component="choice" type="button" class="lq-btn lq-btn--sm lq-domain-choice lq-btn--glass ordinary-grade-candidate${selected ? ' is-selected' : ''}" data-materials-final-grade-course-key="${escapeHtml(key)}"${isWaiting ? ' disabled aria-disabled="true"' : ''}>
                    <span class="ordinary-grade-candidate__main">
                        <strong>${escapeHtml(candidate?.course_name || '未命名课程')}</strong>
                        <small>${escapeHtml([candidate?.course_code, candidate?.teaching_class_name, candidate?.class_composition].filter(Boolean).join(' · '))}</small>
                        <small>${escapeHtml(`${Number(candidate?.declared_student_count || 0)} 人 · 匹配分 ${Number(candidate?.score || 0)}`)}</small>
                    </span>
                    <span class="ordinary-grade-candidate__usage">${selected ? '已选择' : '选择并同步'}</span>
                </button>
            `;
        }).join('');
    }
    if (refs.finalGradeSourceGrid) {
        refs.finalGradeSourceGrid.innerHTML = generation.loading
            ? '<div class="ordinary-grade-picker__empty final-grade-verification-state is-loading" role="status"><span class="spinner spinner-sm" aria-hidden="true"></span><strong>正在核对来源</strong><span>优先读取 30 分钟缓存；仅在缓存过期时访问教务系统，随后逐人比对两份成绩材料。</span></div>'
            : (!readiness.sources && generation.error
                ? `<div class="ordinary-grade-picker__empty final-grade-verification-state is-error" role="alert"><strong>来源状态尚未判定</strong><span>${escapeHtml(generation.error)}。系统不会把“核对失败”误报成“材料不存在”，请稍后重试。</span></div>`
                : [
                renderFinalGradeSourceCard(sources.ordinary_grade_record || {}, 'ordinary_grade_record'),
                renderFinalGradeSourceCard(sources.exam_grade_record || {}, 'exam_grade_record'),
                ].join(''));
    }
    const students = Array.isArray(roster.students) && roster.students.length
        ? roster.students
        : (Array.isArray(roster.preview) ? roster.preview : []);
    const preview = students.slice(0, 8);
    if (refs.finalGradeStudentPreview) {
        refs.finalGradeStudentPreview.hidden = !preview.length;
        refs.finalGradeStudentPreview.innerHTML = preview.length ? `
            <div><strong>教务名单顺序预览</strong><span>共 ${escapeHtml(String(roster.student_count || preview.length))} 人</span></div>
            <div class="final-grade-student-preview__chips">${preview.map((student) => `<span><b>${escapeHtml(String(student.row_order || ''))}</b>${escapeHtml(student.student_name || '')}<small>${escapeHtml(student.student_number || '')}</small></span>`).join('')}</div>
            ${students.length > preview.length ? `
                <details class="final-grade-student-preview__all">
                    <summary data-lq-component="disclosure" class="lq-disclosure-trigger">查看并核对全部 ${escapeHtml(String(students.length))} 人</summary>
                    <div>${students.map((student) => `<span><b>${escapeHtml(String(student.row_order || ''))}</b>${escapeHtml(student.student_name || '')}<small>${escapeHtml(student.student_number || '')}</small></span>`).join('')}</div>
                </details>
            ` : ''}
        ` : '';
    }
    const current = getManageFinalGradeReadiness();
    if (!generation.busy) {
        setManageFinalGradeStatus(
            current.ready ? (rosterSync.cache_hit ? rosterSync.message || '' : '') : current.message,
            current.ready ? (rosterSync.cache_hit ? 'progress' : '') : (generation.loading ? 'progress' : 'blocking'),
        );
    }
    if (refs.finalGradeRefreshBtn) {
        refs.finalGradeRefreshBtn.disabled = isWaiting;
        refs.finalGradeRefreshBtn.classList.toggle('is-loading', Boolean(generation.loading));
        refs.finalGradeRefreshBtn.textContent = generation.loading ? '正在同步并核对…' : '重新同步并核对';
        refs.finalGradeRefreshBtn.setAttribute('aria-busy', generation.loading ? 'true' : 'false');
    }
    if (refs.classroomGenerateSubmitBtn) {
        refs.classroomGenerateSubmitBtn.disabled = isWaiting || !current.ready;
        refs.classroomGenerateSubmitBtn.classList.toggle('is-loading', isWaiting);
        refs.classroomGenerateSubmitBtn.textContent = generation.loading
            ? '正在同步并核对…'
            : (generation.busy ? '正在生成 Excel...' : (current.ready ? '生成并保存' : '请先完成来源核对'));
        refs.classroomGenerateSubmitBtn.title = current.message || '';
        refs.classroomGenerateSubmitBtn.setAttribute('aria-busy', isWaiting ? 'true' : 'false');
    }
    refs.finalGradeWizard?.classList.toggle('is-loading', isWaiting);
    refs.finalGradeWizard?.setAttribute('aria-busy', isWaiting ? 'true' : 'false');
    refs.classroomGenerateModal?.querySelectorAll('[data-dismiss="modal"], .modal-close').forEach((button) => {
        button.disabled = generation.busy;
    });
    if (refs.classroomGenerateBackBtn) refs.classroomGenerateBackBtn.disabled = generation.busy;
}

async function prepareManageFinalGradeGeneration(examCourseKey = '') {
    const generation = state.finalGradeGenerate;
    const offeringId = Number(generation.offering?.id || 0);
    if (!offeringId) return;
    const requestId = generation.requestId + 1;
    generation.requestId = requestId;
    const isCurrentRequest = () => (
        generation.requestId === requestId
        && Number(generation.offering?.id || 0) === offeringId
    );
    generation.loading = true;
    generation.error = '';
    generation.examCourseKey = examCourseKey || generation.examCourseKey || '';
    renderManageFinalGradeWizard();
    try {
        const data = await apiFetch(`/api/classrooms/${offeringId}/final-grade-transcript/prepare`, {
            method: 'POST',
            body: {
                exam_course_key: generation.examCourseKey,
                ordinary_grade_record_id: Number(generation.sourceOverrides?.ordinary_grade_record || 0) || null,
                exam_grade_record_id: Number(generation.sourceOverrides?.exam_grade_record || 0) || null,
            },
            silent: true,
        });
        if (!isCurrentRequest()) return;
        if (data.status === 'needs_confirmation') {
            generation.candidates = Array.isArray(data?.roster_sync?.candidates)
                ? data.roster_sync.candidates
                : [];
            generation.readiness = data;
            generation.examCourseKey = '';
            generation.error = data.message || '请选择对应考试课程。';
        } else if (data.status !== 'success') {
            generation.candidates = [];
            generation.readiness = data;
            generation.error = data.message || '考试名单同步未完成。';
        } else {
            generation.candidates = [];
            generation.readiness = data;
            generation.error = '';
        }
    } catch (error) {
        if (!isCurrentRequest()) return;
        generation.error = error.message || '考试名单同步失败，请稍后重试。';
    } finally {
        if (!isCurrentRequest()) return;
        generation.loading = false;
        renderManageFinalGradeWizard();
    }
}

async function openManageFinalGradeWizard(offering) {
    const offeringId = Number(offering?.id || 0);
    if (!offeringId) return;
    resetFinalGradeGeneration();
    state.finalGradeGenerate.offering = offering;
    if (refs.classroomGeneratePickerStage) refs.classroomGeneratePickerStage.hidden = true;
    if (refs.ordinaryGradeWizard) refs.ordinaryGradeWizard.hidden = true;
    if (refs.examGradeWizard) refs.examGradeWizard.hidden = true;
    if (refs.finalGradeWizard) refs.finalGradeWizard.hidden = true;
    if (refs.finalGradeWizard) refs.finalGradeWizard.hidden = false;
    if (refs.classroomGenerateBackBtn) refs.classroomGenerateBackBtn.hidden = false;
    if (refs.classroomGenerateSubmitBtn) refs.classroomGenerateSubmitBtn.hidden = false;
    if (refs.classroomGenerateStatus) refs.classroomGenerateStatus.hidden = true;
    refs.classroomGenerateModal?.querySelector('.materials-classroom-generate-dialog')?.classList.add('is-wizard');
    refs.classroomGenerateTitle.textContent = '生成期末成绩单';
    refs.classroomGenerateSubtitle.textContent = `${offeringLabel(offering)} · 30 分钟名单缓存 · 严格关联成绩`;
    await prepareManageFinalGradeGeneration('');
}

async function submitManageFinalGradeGeneration() {
    const generation = state.finalGradeGenerate;
    const readiness = getManageFinalGradeReadiness();
    if (!readiness.ready || generation.busy) {
        setManageFinalGradeStatus(readiness.message || '请先完成来源核对。', 'blocking');
        return;
    }
    const offeringId = Number(generation.offering?.id || 0);
    const sources = generation.readiness?.sources || {};
    const manuallySelected = [
        sources?.ordinary_grade_record,
        sources?.exam_grade_record,
    ].filter((source) => source?.selection_mode === 'manual');
    if (manuallySelected.length) {
        const details = manuallySelected.map((source) => {
            const mismatchCount = Array.isArray(source?.context_mismatches)
                ? source.context_mismatches.length
                : 0;
            return `${source?.label || '成绩材料'} #${source?.record_id || '—'}“${source?.source_name || '未命名'}”${mismatchCount ? `（${mismatchCount} 项归属差异）` : ''}`;
        }).join('；');
        const confirmed = await openProcessMaterialConfirm({
            title: '最终确认手动选择的成绩来源',
            message: `系统已再次核对 ${Number(generation.readiness?.roster?.student_count || 0)} 名学生的学号、姓名和成绩完整性。`,
            detail: `本次将使用：${details}。如材料选错，请取消并在来源卡片中点击“更换材料”。`,
            confirmText: '确认生成',
        });
        if (!confirmed) return;
    }
    generation.busy = true;
    renderManageFinalGradeWizard();
    setManageFinalGradeStatus('正在锁定已核对的名单缓存与两份成绩来源，随后按教务顺序生成 Excel…', 'progress');
    try {
        const data = await apiFetch(`/api/classrooms/${offeringId}/final-materials/generate`, {
            method: 'POST',
            body: {
                document_type: 'final_grade_transcript',
                parent_id: state.currentParentId,
                exam_course_key: generation.examCourseKey,
                expected_roster_signature: String(generation.readiness?.roster?.signature || ''),
                ordinary_grade_record_id: Number(sources?.ordinary_grade_record?.record_id || 0) || null,
                exam_grade_record_id: Number(sources?.exam_grade_record?.record_id || 0) || null,
            },
        });
        const materialId = Number(data?.task?.package_material_id || 0);
        closeModal('materials-classroom-generate-modal');
        resetFinalGradeGeneration();
        showToast(data.message || '期末成绩单已生成', 'success', 5600);
        await revealRecentlyGeneratedMaterial(materialId);
    } catch (error) {
        setManageFinalGradeStatus(error.message || '生成失败，请重新核对名单与来源。', 'error');
        showToast(error.message || '生成失败，请稍后重试。', 'error');
    } finally {
        generation.busy = false;
        renderManageFinalGradeWizard();
    }
}

let offeringsRequest;
async function ensureMaterialOfferingOptions() {
    if (Array.isArray(config.offerings)) return true;
    if (!offeringsRequest) {
        offeringsRequest = apiFetch('/manage/library/materials/offerings', { silent: true }).then(({ offerings }) => {
            config.offerings = offerings;
            if (refs.finalGradeImportOffering) {
                refs.finalGradeImportOffering.replaceChildren(new Option('请选择课堂', ''));
                for (const item of offerings) {
                    refs.finalGradeImportOffering.add(new Option([item.course_name, item.class_name, item.semester].filter(Boolean).join(' · '), item.id));
                }
            }
        }).finally(() => { offeringsRequest = null; });
    }
    try {
        await offeringsRequest;
        return true;
    } catch (error) {
        showToast(error.message || '加载课堂列表失败，请重试', 'error');
        return false;
    }
}

function populateClassroomSemesterFilter() {
    if (!refs.classroomGenerateSemesterFilter) return;
    const offerings = Array.isArray(config.offerings) ? config.offerings : [];
    const previous = refs.classroomGenerateSemesterFilter.value;
    const semesters = [];
    const seen = new Set();
    offerings.forEach((offering) => {
        const key = offeringSemesterKey(offering);
        if (seen.has(key)) return;
        seen.add(key);
        semesters.push({
            key,
            label: offering?.semester || '未设置学期',
            start: offering?.semester_start_date || '',
        });
    });
    semesters.sort((left, right) => String(right.start).localeCompare(String(left.start), 'zh-CN'));
    refs.classroomGenerateSemesterFilter.innerHTML = [
        '<option value="">全部学期</option>',
        ...semesters.map((item) => (
            `<option value="${escapeHtml(item.key)}">${escapeHtml(item.label)}</option>`
        )),
    ].join('');
    if (previous && seen.has(previous)) refs.classroomGenerateSemesterFilter.value = previous;
}

function renderClassroomGenerateOptions(policy) {
    if (!refs.classroomGenerateList || !refs.classroomGenerateStatus) return;
    const offerings = Array.isArray(config.offerings) ? config.offerings : [];
    const semesterKey = refs.classroomGenerateSemesterFilter?.value || '';
    const keyword = refs.classroomGenerateSearch?.value || '';
    const filteredOfferings = offerings.filter((offering) => {
        if (semesterKey && offeringSemesterKey(offering) !== semesterKey) return false;
        const searchText = [
            offeringLabel(offering),
            offeringMeta(offering),
            offering?.semester_start_date,
            offering?.semester_end_date,
        ].filter(Boolean).join(' ');
        return fuzzyTextMatches(searchText, keyword);
    });
    refs.classroomGenerateTitle.textContent = `从课堂生成${policy?.label || '过程材料'}`;
    refs.classroomGenerateSubtitle.textContent = CLASSROOM_GENERATION_HINTS[policy?.document_type]
        || '进入课堂后在课程材料区生成，会自动带入真实课堂上下文。';
    refs.classroomGenerateStatus.innerHTML = `
        <div class="text-muted text-sm">生成规则</div>
        <strong>${escapeHtml(policy?.status || '该表需要从真实课堂数据生成。')}</strong>
    `;
    if (!offerings.length) {
        refs.classroomGenerateList.innerHTML = '<div class="materials-empty">暂无可用课堂，请先在“开设课堂”中创建或同步教学班级。</div>';
        if (refs.classroomGenerateCount) refs.classroomGenerateCount.textContent = '0 个课堂';
        return;
    }
    if (refs.classroomGenerateCount) {
        refs.classroomGenerateCount.textContent = `显示 ${filteredOfferings.length} / ${offerings.length} 个课堂`;
    }
    if (!filteredOfferings.length) {
        refs.classroomGenerateList.innerHTML = `
            <div class="materials-empty materials-classroom-picker-empty">
                <strong>没有匹配的课堂</strong>
                <span>可以更换学期，或用课程名、班级名的部分文字重新搜索。</span>
            </div>
        `;
        return;
    }
    refs.classroomGenerateList.innerHTML = filteredOfferings.map((offering) => {
        const label = offeringLabel(offering);
        const meta = offeringMeta(offering) || '选择课堂后继续配置';
        const isOrdinaryGrade = policy?.document_type === 'ordinary_grade_record';
        const isExamGrade = policy?.document_type === 'exam_grade_record';
        const isFinalGrade = policy?.document_type === 'final_grade_transcript';
        const homeworkCount = Number(offering?.ordinary_homework_count || 0);
        const assessmentCount = Number(offering?.ordinary_assessment_count || 0);
        const sourceReady = Boolean(offering?.ordinary_grade_ready);
        const sourceStatus = sourceReady
            ? `来源齐全 · ${homeworkCount} 份作业 / ${assessmentCount} 份测评`
            : `当前 ${homeworkCount} 份作业 / ${assessmentCount} 份测评 · 可进入检查`;
        const content = `
                <div>
                    <strong>${escapeHtml(label)}</strong>
                    <small>${escapeHtml(meta)}</small>
                    ${isOrdinaryGrade ? `<small class="materials-classroom-source-status">${escapeHtml(sourceStatus)}</small>` : ''}
                    ${isExamGrade ? '<small class="materials-classroom-source-status">选择后检查试卷结构与评分覆盖</small>' : ''}
                    ${isFinalGrade ? '<small class="materials-classroom-source-status">选择后优先使用 30 分钟名单缓存并核对两份成绩来源</small>' : ''}
                </div>
                <span>${escapeHtml(isOrdinaryGrade && !sourceReady ? '检查来源' : (isExamGrade ? '检查考试' : (isFinalGrade ? '同步并核对' : '开始生成')))}</span>
        `;
        if (isOrdinaryGrade) {
            return `
                <button data-lq-component="choice" type="button" class="lq-btn lq-btn--sm lq-domain-choice lq-btn--glass materials-modal-option ${sourceReady ? 'is-source-ready' : 'is-source-missing'}" data-materials-ordinary-offering-id="${escapeHtml(String(offering.id))}">
                    ${content}
                </button>
            `;
        }
        if (isExamGrade) {
            return `
                <button data-lq-component="choice" type="button" class="lq-btn lq-btn--sm lq-domain-choice lq-btn--glass materials-modal-option" data-materials-exam-offering-id="${escapeHtml(String(offering.id))}">
                    ${content}
                </button>
            `;
        }
        if (isFinalGrade) {
            return `
                <button data-lq-component="choice" type="button" class="lq-btn lq-btn--sm lq-domain-choice lq-btn--glass materials-modal-option" data-materials-final-grade-offering-id="${escapeHtml(String(offering.id))}">
                    ${content}
                </button>
            `;
        }
        const href = classroomWorkspaceGenerateUrl(offering, policy?.document_type || '');
        return `<a class="materials-modal-option" href="${escapeHtml(href)}">${content}</a>`;
    }).join('');
}

async function openClassroomGenerateModal() {
    if (!await ensureMaterialOfferingOptions()) return;
    const policy = getProcessGeneratePolicy();
    if (!policy) {
        showToast('当前页面无需从课堂数据生成。', 'info');
        return;
    }
    resetOrdinaryGradeGeneration();
    resetExamGradeGeneration();
    resetFinalGradeGeneration();
    if (refs.classroomGeneratePickerStage) refs.classroomGeneratePickerStage.hidden = false;
    if (refs.ordinaryGradeWizard) refs.ordinaryGradeWizard.hidden = true;
    if (refs.examGradeWizard) refs.examGradeWizard.hidden = true;
    if (refs.finalGradeWizard) refs.finalGradeWizard.hidden = true;
    if (refs.classroomGenerateBackBtn) refs.classroomGenerateBackBtn.hidden = true;
    if (refs.classroomGenerateSubmitBtn) refs.classroomGenerateSubmitBtn.hidden = true;
    if (refs.classroomGenerateStatus) refs.classroomGenerateStatus.hidden = false;
    refs.classroomGenerateModal?.querySelector('.materials-classroom-generate-dialog')?.classList.remove('is-wizard');
    populateClassroomSemesterFilter();
    renderClassroomGenerateOptions(policy);
    openModal('materials-classroom-generate-modal');
    window.setTimeout(() => refs.classroomGenerateSearch?.focus(), 80);
}

async function openInitialClassroomGenerateIfRequested() {
    const params = new URLSearchParams(window.location.search);
    if (params.get('open') !== 'classroom-generate') return false;
    await openClassroomGenerateModal();
    const offeringId = Number(params.get('class_offering_id') || 0);
    const offering = (config.offerings || []).find((item) => Number(item?.id || 0) === offeringId);
    if (!offering) return true;
    const type = getProcessGeneratePolicy()?.document_type;
    window.setTimeout(() => {
        if (type === 'ordinary_grade_record') {
            openManageOrdinaryGradeWizard(offering).catch(() => {});
        } else if (type === 'exam_grade_record') {
            openManageExamGradeWizard(offering).catch(() => {});
        } else if (type === 'final_grade_transcript') {
            openManageFinalGradeWizard(offering).catch(() => {});
        }
    }, 0);
    return true;
}

function applyProcessGenerateBlockIfNeeded() {
    const policy = getProcessGeneratePolicy();
    if (!policy) return false;
    state.aiGenerate.blockedReason = policy.status;
    if (refs.aiGenerateGroup) refs.aiGenerateGroup.value = policy.document_group || 'final_material';
    updateAiGenerateTypeOptions();
    setAiGenerateStatus(`${policy.label}必须从真实课堂数据生成，或上传学校模板 Excel 解析。`, 'warning');
    updateAiGenerateSubmitState();
    return true;
}

function applyAiGeneratePreset(preset) {
    if (!preset || !refs.aiGenerateGroup || !refs.aiGenerateType) return;
    state.aiGenerate.blockedReason = '';
    const desiredGroup = String(preset.document_group || preset.group || '').trim();
    const desiredType = String(preset.document_type || preset.type || '').trim();
    const groupOption = desiredGroup
        ? Array.from(refs.aiGenerateGroup.options || []).find((option) => option.value === desiredGroup)
        : null;
    if (groupOption) {
        refs.aiGenerateGroup.value = desiredGroup;
    }
    updateAiGenerateTypeOptions();
    let typeApplied = false;
    if (desiredType) {
        const typeOption = Array.from(refs.aiGenerateType.options || []).find((option) => (
            option.value === desiredType
            && !option.disabled
            && !option.hidden
            && (option.dataset.group || 'teaching_material') === (refs.aiGenerateGroup.value || 'teaching_material')
        ));
        if (typeOption) {
            refs.aiGenerateType.value = desiredType;
            updateAiGeneratePromptPlaceholder();
            typeApplied = true;
        }
    }
    const prompt = String(preset.prompt || '').trim();
    if (prompt && refs.aiGeneratePrompt) {
        refs.aiGeneratePrompt.value = prompt;
    }
    if (applyProcessGenerateBlockIfNeeded()) {
        return;
    }
    if (preset.blocked && desiredType && !typeApplied) {
        state.aiGenerate.blockedReason = preset.status || '当前材料类型不能在材料库中泛化生成。';
        setAiGenerateStatus(state.aiGenerate.blockedReason, 'warning');
        updateAiGenerateSubmitState();
    } else if (preset.status) {
        setAiGenerateStatus(preset.status, 'info');
    }
}

function getMetaText(item) {
    if (!item) return '--';
    if (item.node_type === 'folder') {
        return `${item.child_count || 0} 个子项`;
    }
    return formatSize(item.file_size || 0);
}

/**
 * 材料自身的学年学期短标签，如 `2025-2026学年第二学期`。
 * 后端 fields 里学年与学期是分开存的；只有学年时也照样显示，别整段丢掉。
 * @param {{academic_year?: string, semester?: string}} item
 * @returns {string}
 */
function materialPeriodLabel(item) {
    if (!item) return '';
    const rawYear = String(item.academic_year || '').trim();
    const rawSemester = String(item.semester || '').trim();
    if (!rawYear && !rawSemester) return '';
    // 值可能是 "未设置" 这类占位，不当作有效信息展示。
    const combined = `${rawYear}${rawSemester}`;
    const yearMatch = combined.match(/(20\d{2})\D+(20\d{2})/) || combined.match(/(20\d{2})/);
    if (!yearMatch) return '';
    const startYear = Number(yearMatch[1]);
    const year = yearMatch[2] ? `${yearMatch[1]}-${yearMatch[2]}` : `${startYear}-${startYear + 1}`;
    const termText = rawSemester || rawYear;
    if (/第?\s*[二2]\s*学期/.test(termText)) return `${year}学年第二学期`;
    if (/第?\s*[一1]\s*学期/.test(termText)) return `${year}学年第一学期`;
    return `${year}学年`;
}

function getVisualMeta(item) {
    const repositoryMeta = getRepositoryVisualMeta(item);
    if (repositoryMeta) {
        return {
            color: repositoryMeta.color,
            label: repositoryMeta.icon,
            badge: repositoryMeta.badge,
        };
    }
    if (item.node_type === 'folder') {
        return { color: '#0ea5e9', label: 'DIR', badge: '' };
    }
    const fileMeta = getFileIcon(item.name || 'file');
    return { color: fileMeta.color, label: fileMeta.label, badge: '' };
}

function defaultSortBy() {
    return state.filters.libraryView === 'learning' ? 'updated_at' : 'name';
}

function renderKindChips() {
    if (!refs.kindChips) return;
    const counts = state.facets?.kinds || {};
    const total = MATERIAL_KIND_GROUPS.reduce((sum, group) => sum + (group.tag ? 0 : Number(counts[group.key] || 0)), 0);
    const chip = (key, label, color, count, pressed) => `
        <button data-lq-component="chip" type="button" class="lq-chip lq-chip--filter" data-kind-group="${escapeHtml(key)}" aria-pressed="${pressed ? 'true' : 'false'}" style="--chip-color:${escapeHtml(color)}">
            ${escapeHtml(label)}${count != null ? `<span class="lq-chip__count">${escapeHtml(String(count))}</span>` : ''}
        </button>`;
    const groups = MATERIAL_KIND_GROUPS
        .filter((group) => Number(counts[group.key] || 0) > 0 || state.filters.kind === group.key)
        .map((group) => chip(group.key, group.label, MATERIAL_KINDS[group.kinds[0]]?.color || '#94a3b8', counts[group.key] ?? 0, state.filters.kind === group.key));
    refs.kindChips.innerHTML = `<span class="materials-chip-group__label">类型</span>${chip('all', '全部', '', state.facets ? total : null, !state.filters.kind)}${groups.join('')}`;
}

function renderViewToggle() {
    if (!refs.viewToggle) return;
    refs.viewToggle.querySelectorAll('[data-view]').forEach((button) => {
        button.setAttribute('aria-pressed', button.dataset.view === state.viewMode ? 'true' : 'false');
    });
    if (refs.board) refs.board.dataset.view = state.viewMode;
}

function renderBoardSummary() {
    if (!refs.boardSummary) return;
    const overview = state.overview || {};
    const count = Number(overview.result_count ?? state.items.length ?? 0);
    const scopeName = overview.scope_name || '材料库根目录';
    if (refs.boardTitle) {
        refs.boardTitle.textContent = state.currentFolder ? scopeName : (state.filters.libraryView === 'learning' ? '文档库' : '材料列表');
    }
    const parts = [];
    if (overview.search_active) parts.push(`搜索“${overview.search_keyword}”在${overview.search_scope_label || '全部材料'}中命中 ${count} 个文档库`);
    else parts.push(`${scopeName}共 ${count} 项`);
    if (state.filters.kind) {
        const group = MATERIAL_KIND_GROUPS.find((item) => item.key === state.filters.kind);
        if (group) parts.push(`仅显示${group.label}`);
    }
    parts.push(`按${SORT_FIELD_LABELS[state.filters.sortBy] || '名称'}${state.filters.sortOrder === 'asc' ? '升序' : '降序'}`);
    refs.boardSummary.textContent = parts.join(' · ');
}

function updateFilterControls() {
    refs.searchInput.value = state.filters.keyword;
    refs.searchClearBtn.hidden = !state.filters.keyword;
    if (refs.scopeFilter) refs.scopeFilter.value = state.filters.scopeLevel;
    renderKindChips();
    renderViewToggle();
    renderMaterialFacetOptions(refs.schoolFilter, state.facets?.schools || [], state.filters.school, '全部学校');
    renderMaterialFacetOptions(refs.departmentFilter, state.facets?.departments || [], state.filters.department, '全部系部');
    renderMaterialFacetOptions(refs.collegeFilter, state.facets?.colleges || [], state.filters.college, '全部学院');
    renderMaterialFacetOptions(refs.courseFilter, state.facets?.courses || [], state.filters.course, '全部课程');
    renderMaterialFacetOptions(refs.classFilter, state.facets?.classes || [], state.filters.className, '全部班级');
    refs.sortBy.value = state.filters.sortBy;
    refs.sortOrder.value = state.filters.sortOrder;
    updateFilterToggle();
}

function getActiveFilterCount() {
    const defaultSortOrder = DEFAULT_SORT_ORDERS[state.filters.sortBy] || 'asc';
    return [
        state.filters.scopeLevel !== 'all',
        Boolean(state.filters.school),
        Boolean(state.filters.department),
        Boolean(state.filters.college),
        Boolean(state.filters.course),
        Boolean(state.filters.className),
        state.filters.sortBy !== defaultSortBy(),
        state.filters.sortOrder !== defaultSortOrder,
    ].filter(Boolean).length;
}

function updateFilterToggle() {
    const count = getActiveFilterCount();
    if (refs.filterCount) {
        refs.filterCount.hidden = count === 0;
        refs.filterCount.textContent = String(count);
    }
    if (refs.filtersClearBtn) {
        refs.filtersClearBtn.hidden = count === 0 && !state.filters.kind && !state.filters.keyword;
    }
    refs.filtersToggle?.setAttribute(
        'aria-label',
        count > 0 ? `筛选，当前有 ${count} 项生效` : '筛选',
    );
}

function setFiltersExpanded(expanded) {
    if (!refs.filtersPanel || !refs.filtersToggle) return;
    refs.filtersPanel.hidden = !expanded;
    refs.filtersToggle.setAttribute('aria-expanded', expanded ? 'true' : 'false');
}

function renderMaterialFacetOptions(select, options, selectedValue, emptyLabel) {
    if (!select) return;
    const current = normalizeKeyword(selectedValue);
    const uniqueOptions = [...new Set((options || []).map(item => normalizeKeyword(item)).filter(Boolean))];
    const optionHtml = uniqueOptions
        .map(item => `<option value="${escapeHtml(item)}" ${item === current ? 'selected' : ''}>${escapeHtml(item)}</option>`)
        .join('');
    select.innerHTML = `<option value="">${escapeHtml(emptyLabel)}</option>${optionHtml}`;
    select.value = uniqueOptions.includes(current) ? current : '';
}

function renderStats() {
    if (!state.stats) return;
    const totalCount = Number(state.stats.total_count || 0);
    const folderCount = Number(state.stats.folder_count || 0);
    const fileCount = Number(state.stats.file_count || 0);
    const rootCount = Number(state.stats.root_count || 0);
    const assignedCount = Number(state.stats.assigned_material_count || 0);
    const classroomCount = Number(state.stats.classroom_count || 0);
    const latestUpdated = formatDateLabel(state.stats.latest_updated_at);

    refs.rootCount.textContent = String(rootCount);
    refs.totalCount.textContent = String(totalCount);
    refs.folderFileSummary.textContent = `文件夹 ${folderCount} / 文件 ${fileCount}`;
    refs.assignmentCount.textContent = String(assignedCount);
    refs.classroomCount.textContent = `覆盖 ${classroomCount} 个课堂`;
    refs.totalSize.textContent = formatSize(state.stats.total_size || 0);
    refs.latestUpdated.textContent = latestUpdated;

    updateInsightMeter('materials-total', totalCount, Math.min(totalCount, 100), '项',
        `文件夹 ${folderCount} · 文件 ${fileCount} · 根目录 ${rootCount}`);
    updateInsightRing('materials-file-ratio', fileCount, totalCount,
        '实际文件（非文件夹）在材料库中的占比。');
    updateInsightRing('materials-assignment-ratio', assignedCount, totalCount,
        `已分配到课堂的材料占比，覆盖 ${classroomCount} 个课堂。`);
    updateInsightMeter('materials-root', rootCount, Math.min(rootCount, 100), '个',
        `顶层材料入口 · 最近更新 ${latestUpdated === '--' ? '暂无' : latestUpdated.slice(0, 10)}`);
}

function updateInsightMeter(key, value, percent, unit, caption) {
    const panel = document.querySelector(`[data-insight-key="${key}"]`);
    if (!panel) return;
    const valueNode = panel.querySelector('.insight-meter__value');
    const fillNode = panel.querySelector('.insight-meter__track > i');
    const captionNode = panel.querySelector('.insight-panel__caption');
    if (valueNode) {
        valueNode.textContent = String(value);
        if (unit) {
            const unitNode = document.createElement('small');
            unitNode.textContent = unit;
            valueNode.appendChild(unitNode);
        }
    }
    fillNode?.style.setProperty('--meter-pct', String(Math.max(0, Math.min(Number(percent || 0), 100))));
    if (captionNode) captionNode.textContent = caption;
}

function updateInsightRing(key, value, total, caption) {
    const panel = document.querySelector(`[data-insight-key="${key}"]`);
    if (!panel) return;
    const safeTotal = Math.max(0, Number(total || 0));
    const safeValue = Math.max(0, Number(value || 0));
    const percent = safeTotal > 0 ? Math.round((safeValue / safeTotal) * 100) : 0;
    const ring = panel.querySelector('.insight-ring');
    const fillNode = panel.querySelector('.insight-ring__fill');
    const percentNode = panel.querySelector('.insight-ring__center strong');
    const valueNode = panel.querySelector('.insight-ring-legend b');
    const captionNode = panel.querySelector('.insight-ring-legend span');
    if (ring) ring.setAttribute('aria-label', `${panel.querySelector('.insight-panel__title')?.textContent || ''} ${safeValue} / ${safeTotal}`);
    fillNode?.style.setProperty('--ring-pct', String(Math.max(0, Math.min(percent, 100))));
    if (percentNode) percentNode.textContent = `${percent}%`;
    if (valueNode) valueNode.textContent = `${safeValue} / ${safeTotal} 项`;
    if (captionNode) captionNode.textContent = caption;
}

function updateSelectionBar() {
    const count = state.selectedIds.size;
    refs.selectionBar.hidden = count === 0;
    refs.selectionCount.textContent = String(count);
    refs.selectAll.checked = state.resultIds.length > 0 && state.selectedIds.size === state.resultIds.length;
}

function renderBreadcrumbs(breadcrumbs) {
    const resultCount = Math.max(0, Number(state.overview?.result_count ?? state.items.length ?? 0));
    const countMarkup = `<span class="materials-breadcrumb-count">${resultCount} 项</span>`;
    refs.breadcrumbs.innerHTML = renderMaterialBreadcrumbs(breadcrumbs || [], '材料库根目录') + countMarkup;
}

function renderRepositoryToolbar() {
    const inGitFolder = Boolean(state.currentFolder && isGitRepository(state.currentFolder));
    refs.repositoryBtn.hidden = !inGitFolder;
    if (refs.repositoryPushToolbarBtn) {
        refs.repositoryPushToolbarBtn.hidden = !(
            inGitFolder
            && state.currentFolder.can_manage !== false
            && state.currentFolder.can_commit_push !== false
        );
    }
    if (refs.aiExpandBtn) {
        refs.aiExpandBtn.hidden = !(state.currentFolder && state.currentFolder.can_manage !== false);
    }
}

function renderNavigationState() {
    if (refs.backBtn) refs.backBtn.disabled = state.history.length === 0;
    if (refs.upBtn) refs.upBtn.disabled = state.currentBreadcrumbs.length === 0;
}

function updateDetailModalHeader(detail) {
    refs.detailModalLabel.textContent = detail ? getMaterialTypeLabel(detail) : '材料详情';
    refs.detailModalTitle.textContent = detail?.name || '课程材料详情';
    refs.detailModalPath.textContent = detail?.material_path || '/';
}

function isDetailModalOpen() {
    return Boolean(refs.detailModal && refs.detailModal.style.display !== 'none');
}

function openDetailModal() {
    if (!refs.detailModal) return;
    refs.detailModal.setAttribute('aria-hidden', 'false');
    openModal('materials-detail-modal');
}

function closeDetailModal() {
    if (!refs.detailModal) return;
    refs.detailModal.setAttribute('aria-hidden', 'true');
    closeModal('materials-detail-modal');
}

function renderAiPendingCards() {
    if (!state.aiPending.size) return '';
    return Array.from(state.aiPending.entries()).map(([key, task]) => {
        const tone = task.tone || 'info';
        const active = tone === 'info';
        const dismissAction = active
            ? ''
            : `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-ghost lq-btn--ghost btn-sm" data-ai-pending-dismiss="${escapeHtml(key)}">关闭</button>`;
        return `
            <section data-lq-component="surface" class="lq-surface materials-ai-task-card is-${tone}" data-ai-pending-key="${escapeHtml(key)}">
                <div class="materials-ai-task-indicator" aria-hidden="true">${active ? '<span></span>' : ''}</div>
                <div class="materials-ai-task-main">
                    <div class="materials-ai-task-head">
                        <span class="materials-ai-task-status">${escapeHtml(task.statusLabel || (active ? '处理中' : '已结束'))}</span>
                        <strong>${escapeHtml(task.label || 'AI 正在处理材料')}</strong>
                    </div>
                    <p>${escapeHtml(task.message || 'AI 正在深度思考，完成后会自动刷新列表。')}</p>
                </div>
                <div class="materials-ai-task-actions">${dismissAction}</div>
            </section>
        `;
    }).join('');
}

function addAiPendingTask(key, label, message) {
    state.aiPending.set(key, { label, message, tone: 'info', statusLabel: '处理中' });
    renderList();
}

function finishAiPendingTask(key, { success, label, message }) {
    if (!state.aiPending.has(key)) return;
    if (success) {
        state.aiPending.delete(key);
    } else {
        state.aiPending.set(key, { label, message, tone: 'danger', statusLabel: '失败' });
    }
    renderList();
}

function renderList() {
    closeCardMenu();
    const aiTaskCards = renderAiPendingCards() + renderAiImportTaskCards();
    renderViewToggle();
    renderBoardSummary();
    if (!state.items.length && !aiTaskCards) {
        const documentTypeLabel = getDocumentTypeLabel(state.filters.documentType);
        const emptyText = state.filters.keyword
            ? `未找到与“${escapeHtml(state.filters.keyword)}”匹配的材料，请尝试简化关键词或清空搜索。`
            : (documentTypeLabel ? `当前范围暂无“${escapeHtml(documentTypeLabel)}”资源。` : '当前目录暂无材料。');
        refs.listBody.innerHTML = `<div class="materials-empty">${emptyText}</div>`;
        updateSelectionBar();
        return;
    }

    if (state.viewMode === 'cards') {
        const emptyHtml = !state.items.length
            ? '<div class="materials-empty">材料正在生成中，完成后会自动刷新到列表。</div>'
            : '';
        refs.listBody.innerHTML = `${aiTaskCards}${emptyHtml}${renderMaterialCards(state.items, {
            keyword: state.filters.keyword,
            selectedIds: state.selectedIds,
            activeId: state.activeMaterialId,
            recentGeneratedId: state.recentGeneratedMaterialId,
            canAssign: Boolean(config.canAssign),
            syncStates: state.cardSync,
        })}`;
        for (const [materialId, sync] of state.cardSync.entries()) {
            if (sync.running) paintCardSyncProgress(refs.listBody, materialId, sync.progress);
        }
        updateSelectionBar();
        return;
    }

    const rowsHtml = state.items.map((item) => {
        const isFinalMaterialCatalogue = Boolean(state.filters.documentType);
        const visualMeta = getVisualMeta(item);
        const activeClass = Number(item.id) === Number(state.activeMaterialId) ? 'is-active' : '';
        const selectedClass = state.selectedIds.has(Number(item.id)) ? 'is-selected' : '';
        const generatedClass = Number(item.id) === Number(state.recentGeneratedMaterialId) ? 'is-generated-highlight' : '';
        const generatedBadge = generatedClass ? '<span class="materials-generated-badge">刚刚生成</span>' : '';
        const primaryAction = getMaterialPrimaryAction(item);
        const primaryActionHtml = item.node_type === 'folder'
            ? ''
            : `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-ghost lq-btn--ghost btn-sm" data-action="${primaryAction.action}">${primaryAction.label}</button>`;
        const aiStatus = item.can_ai_parse ? `<span class="materials-meta-item">AI ${escapeHtml(item.ai_parse_status || 'idle')}</span>` : '';
        const optimizingBadge = item.ai_optimize_status === 'running'
            ? '<span class="materials-meta-item" style="color:#0d9488;">AI 优化中…</span>'
            : '';
        const readmeStatus = !isFinalMaterialCatalogue && hasLearningDocument(item)
            ? '<span class="materials-meta-item">README</span>'
            : '';
        const scopeBadge = item.scope_label ? `<span class="materials-meta-item">${escapeHtml(item.scope_label)}</span>` : '';
        const sharedBadge = item.can_manage === false ? '<span class="materials-meta-item">共享材料</span>' : '';
        const documentAction = hasLearningDocument(item)
            ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm" data-action="view-doc">${isFinalMaterialCatalogue ? '查看正文' : '文档'}</button>`
            : '';
        const materialMetaText = isFinalMaterialCatalogue && item.node_type === 'folder'
            ? '最终材料'
            : getMetaText(item);
        const renderAction = isRenderable(item)
            ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm materials-render-btn" data-action="render">${escapeHtml(getRenderLabel(item))}</button>`
            : '';
        // 嵌套在非 Git 目录内的 Git 仓库只有在进入该 Git 目录后才开放 Git 操作入口。
        const repositoryAction = isGitRepository(item) && item.parent_id == null && item.can_manage !== false
            ? '<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm" data-action="repository">仓库</button>'
            : '';
        const refreshableCatalogueTypes = ['ordinary_grade_record', 'exam_grade_record'];
        const refreshAction = isFinalMaterialCatalogue
            && refreshableCatalogueTypes.includes(String(state.filters.documentType || ''))
            && item.node_type === 'folder'
            && item.can_manage !== false
            ? '<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm materials-refresh-btn" data-action="refresh-final-material" title="按原有作业/考试重新取最新成绩，原地更新本材料">一键更新</button>'
            : '';
        const repositoryBadge = visualMeta.badge
            ? `<span class="materials-repo-badge" style="--repo-color:${visualMeta.color};">${escapeHtml(visualMeta.badge)}</span>`
            : '';
        // LessonDoc 学习文档包：包根文件夹显示规格徽标 + 就绪进度，并给出课次管理入口。
        const lessondocPack = item.lessondoc_pack || null;
        const lessondocBadge = lessondocPack
            ? `<span class="materials-repo-badge" style="--repo-color:#7c3aed;">学习文档包 ${escapeHtml(String(lessondocPack.spec_version || '').replace('lessondoc/', '') || '2.0')}</span>`
                + (lessondocPack.assets_outdated
                    ? '<span class="materials-repo-badge" style="--repo-color:#d97706;" title="平台渲染引擎已升级，进「管理课次」点「刷新引擎」即可更新（不影响已生成内容）">引擎可更新</span>'
                    : '')
            : '';
        const lessondocProgress = lessondocPack
            ? `<span class="materials-meta-item">${escapeHtml(String(lessondocPack.ready_count))} / ${escapeHtml(String(lessondocPack.total_count))} 课就绪</span>`
            : '';
        const lessondocAction = lessondocPack && item.can_manage !== false
            ? `<a data-lq-component="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm" data-action="lessondoc-edit" href="/materials/lessondoc-editor/${Number(lessondocPack.pack_id)}?lesson=0&return_to=${encodeURIComponent(location.pathname+location.search)}">编辑学习文档</a><button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm" data-action="lessondoc-manage" data-pack-id="${lessondocPack.pack_id}">管理课次</button>`
            : '';
        const assignedCourses = Array.isArray(item.assigned_course_names) ? item.assigned_course_names.filter(Boolean) : [];
        const assignedClasses = Array.isArray(item.assigned_class_names) ? item.assigned_class_names.filter(Boolean) : [];
        // 材料自身的学年学期/课程/班级（来自解析结果），与"已分配到哪些课堂"是两回事：
        // 同一门课的平行教学班会生成同名材料，没有学期就分不清是哪一份。
        const ownCourseName = String(item.course_name || '').trim();
        const ownClassName = String(item.class_name || '').trim();
        const periodText = materialPeriodLabel(item);
        const assignmentMeta = [
            periodText
                ? `<span class="materials-meta-item">${escapeHtml(periodText)}</span>`
                : '',
            assignedCourses.length
                ? `<span class="materials-meta-item">课程 ${escapeHtml(assignedCourses.slice(0, 2).join(' / '))}${assignedCourses.length > 2 ? ` +${assignedCourses.length - 2}` : ''}</span>`
                : (ownCourseName ? `<span class="materials-meta-item">课程 ${escapeHtml(ownCourseName)}</span>` : ''),
            assignedClasses.length
                ? `<span class="materials-meta-item">班级 ${escapeHtml(assignedClasses.slice(0, 2).join(' / '))}${assignedClasses.length > 2 ? ` +${assignedClasses.length - 2}` : ''}</span>`
                : (ownClassName ? `<span class="materials-meta-item">班级 ${escapeHtml(ownClassName)}</span>` : ''),
        ].join('');

        return `
            <div class="materials-row materials-manage-row ${activeClass} ${selectedClass} ${generatedClass}" data-id="${item.id}">
                <div class="materials-row-check">
                    <input data-lq-component="checkbox" class="lq-checkbox" type="checkbox" data-role="select-item" data-id="${item.id}" ${state.selectedIds.has(Number(item.id)) ? 'checked' : ''}>
                </div>
                <div class="materials-row-main">
                    <div class="materials-name-cell">
                        <div class="materials-type-icon" style="background:${visualMeta.color}16;color:${visualMeta.color};">${escapeHtml(visualMeta.label)}</div>
                        <div class="materials-name-copy">
                            <strong title="${escapeHtml(item.name)}">${highlightText(item.name, state.filters.keyword)}</strong>
                            <div class="materials-name-badges">${generatedBadge}${repositoryBadge}${lessondocBadge}</div>
                            <span title="${escapeHtml(item.material_path || '')}">${highlightText(item.material_path || '', state.filters.keyword)}</span>
                        </div>
                    </div>
                    <div class="materials-row-meta">
                        <span class="materials-type-pill">${escapeHtml(getMaterialTypeLabel(item))}</span>
                        <span class="materials-meta-item">${escapeHtml(materialMetaText)}</span>
                        ${item.assignment_count ? `<span class="materials-meta-item">已分配 ${escapeHtml(String(item.assignment_count))} 次</span>` : ''}
                        ${lessondocProgress}
                        ${assignmentMeta}
                        ${scopeBadge}
                        ${sharedBadge}
                        ${aiStatus}
                        ${optimizingBadge}
                        ${readmeStatus}
                    </div>
                </div>
                <div class="materials-row-time">
                    <span><strong>创建</strong>${escapeHtml(formatDateLabel(item.created_at))}</span>
                    <span><strong>更新</strong>${escapeHtml(formatDateLabel(item.updated_at || item.created_at))}</span>
                </div>
                <div class="materials-row-actions">
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-ghost lq-btn--ghost btn-sm" data-resource-attributes data-resource-type="material" data-resource-id="${item.id}">属性</button>
                    ${primaryActionHtml}
                    ${renderAction}
                    ${lessondocAction}
                    ${refreshAction}
                    ${documentAction}
                    ${repositoryAction}
                    ${item.node_type === 'file' && primaryAction.action !== 'download' ? '<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-ghost lq-btn--ghost btn-sm" data-action="download">下载</button>' : ''}
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-ghost lq-btn--ghost btn-sm" data-action="details">查看</button>
                </div>
            </div>
        `;
    }).join('');
    const emptyHtml = !state.items.length
        ? '<div class="materials-empty">材料正在生成中，完成后会自动刷新到列表。</div>'
        : '';
    refs.listBody.innerHTML = `${aiTaskCards}${emptyHtml}${rowsHtml}`;

    updateSelectionBar();
}

/**
 * Load (or re-load) the active material detail. With the explorer open the
 * explorer owns the fetch so its tree/preview stay in step; otherwise this is a
 * plain detail read used by the card-level actions (assign / bind / move …).
 */
async function loadMaterialDetail(materialId, { isCurrent = () => true } = {}) {
    const id = Number(materialId);
    const requestId = ++state.detailRequestId;
    state.activeMaterialId = id;
    renderList();
    if (isDetailModalOpen() && explorer.detail) {
        if (Number(explorer.activeId) === id) await explorer.refresh({ keepEditor: true });
        else await explorer.select(id);
        return state.activeDetail;
    }
    const detail = await apiFetch(`/api/materials/${id}`, { silent: true }).then((data) => data.material).catch((error) => {
        if (requestId !== state.detailRequestId || !isCurrent()) return null;
        throw error;
    });
    if (requestId !== state.detailRequestId || !isCurrent()) {
        return state.activeDetail;
    }
    state.activeDetail = detail;
    return state.activeDetail;
}

async function openMaterialDetail(materialId) {
    state.activeMaterialId = Number(materialId);
    renderList();
    await explorer.open(Number(materialId));
    // A card-level update finished earlier: show its full report in the explorer's Git panel.
    const sync = state.cardSync.get(Number(materialId));
    if (sync?.result && !sync.running) explorer.presentGitResult(Number(materialId), sync.result);
}

async function selectWorkspaceNode(materialId) {
    const normalizedId = Number(materialId);
    if (!normalizedId) return;
    await explorer.select(normalizedId);
}

/** Save editor text for `detail`; shared by the explorer editor and the legacy save path. */
async function saveMaterialContent(detail, payload) {
    if (!detail || detail.can_manage === false || !detail.editable) return null;
    const materialId = Number(detail.id);
    const result = await apiFetch(`/api/materials/${materialId}/content`, {
        method: 'PUT',
        body: {
            content: String(payload.content || ''),
            encoding: payload.encoding || 'utf-8',
            revision: payload.revision ?? null,
            source_revision: payload.sourceRevision ?? null,
            operation_id: 'source_' + (crypto.randomUUID ? crypto.randomUUID().replaceAll('-', '') : Date.now().toString(36) + Math.random().toString(36).slice(2)),
        },
    });
    showToast(result.message || '材料内容已保存', 'success');
    if (result.warnings?.length) showToast(result.warnings.join('；'), 'warning', 7000);
    loadLibrary(state.currentParentId, false).catch(() => {});
    return result;
}

function renderAiImportDetailSummary(detail) {
    const record = detail?.ai_import_record || null;
    const summary = record?.summary || null;
    if (!record || !summary) return '';
    const fieldItems = Array.isArray(summary.field_items) ? summary.field_items : [];
    const warnings = Array.isArray(summary.warnings) ? summary.warnings : [];
    const exportFormats = Array.isArray(summary.export_formats) ? summary.export_formats.join(' / ') : '';
    const warningCount = Number(summary.warning_count || warnings.length || 0);
    const warningTone = warningCount > 0 ? 'is-warning' : 'is-ok';
    const renderPreviewUrl = record.render_preview_url || '';
    const exportUrl = record.export_url || '';
    const exportPdfUrl = record.export_pdf_url || '';
    const exportLabel = ['ordinary_grade_record', 'exam_grade_record', 'final_grade_transcript'].includes(record.document_type) ? '导出 Excel' : '导出 Word';
    const exportDownloadLabel = ['ordinary_grade_record', 'exam_grade_record', 'final_grade_transcript'].includes(record.document_type) ? 'Excel' : 'Word';
    const sourceLabel = summary.source_file_name
        ? `${summary.parse_mode_label || record.parse_mode || '导入解析'} · ${summary.source_file_name}`
        : (summary.parse_mode_label || record.parse_mode || '导入解析');
    const fieldsHtml = fieldItems.length
        ? fieldItems.map((item) => `
            <div>
                <span>${escapeHtml(item.label || item.key || '字段')}</span>
                <strong title="${escapeHtml(item.value || '')}">${escapeHtml(item.value || '-')}</strong>
            </div>
        `).join('')
        : '<p class="materials-ai-import-summary-empty">暂无可展示的关键字段。</p>';
    const warningsHtml = warningCount > 0
        ? `
            <ul class="materials-ai-import-summary-warnings">
                ${warnings.map((item) => `<li>${escapeHtml(item)}</li>`).join('')}
                ${summary.has_more_warnings ? '<li>还有更多警告，请打开渲染预览或导出文档核对。</li>' : ''}
            </ul>
        `
        : '<p class="materials-ai-import-summary-empty">未记录解析警告。</p>';
    return `
        <section class="materials-ai-import-summary">
            <div class="materials-ai-import-summary-head">
                <div>
                    <span>过程材料解析结果</span>
                    <strong>${escapeHtml(summary.document_type_label || record.document_type_label || '过程材料')}</strong>
                </div>
                <em class="${warningTone}">${warningCount > 0 ? `${escapeHtml(String(warningCount))} 条警告` : '可导出'}</em>
            </div>
            <div class="materials-ai-import-summary-meta">
                <div><span>来源</span><strong>${escapeHtml(sourceLabel)}</strong></div>
                <div><span>格式</span><strong>${escapeHtml(exportFormats || '按材料类型')}</strong></div>
                <div><span>质量</span><strong>${escapeHtml(summary.content_quality_label || '未校验')}</strong></div>
                <div><span>完成</span><strong>${escapeHtml(formatDateLabel(summary.updated_at || record.completed_at || record.updated_at))}</strong></div>
            </div>
            <div class="materials-ai-import-summary-fields">
                ${fieldsHtml}
            </div>
            <details class="materials-ai-import-summary-detail" ${warningCount > 0 ? 'open' : ''}>
                <summary data-lq-component="disclosure" class="lq-disclosure-trigger">解析警告与核对点</summary>
                ${warningsHtml}
            </details>
            <div class="materials-ai-import-summary-actions">
                ${['final_grade_transcript', 'academic_grade_register'].includes(record.document_type) && detail.can_manage !== false ? '<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-primary lq-btn--prominent btn-sm" data-detail-action="publish-grades">公布课程成绩</button>' : ''}
                ${record.document_type === 'ordinary_grade_record' && detail.can_manage !== false ? '<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm" data-detail-action="edit-grade-scores">编辑原始成绩</button>' : ''}
                ${renderPreviewUrl ? `<a data-lq-component="button" href="${escapeHtml(renderPreviewUrl)}" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm" target="_blank" rel="noopener">渲染预览</a>` : ''}
                ${exportUrl ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm" data-process-export-url="${escapeHtml(exportUrl)}" data-process-export-label="${escapeHtml(exportDownloadLabel)}">${escapeHtml(exportLabel)}</button>` : ''}
                ${exportPdfUrl ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm" data-process-export-url="${escapeHtml(exportPdfUrl)}" data-process-export-label="PDF">导出 PDF</button>` : ''}
            </div>
        </section>
    `;
}

function renderProcessMaterialToolbar(detail) {
    const record = detail?.ai_import_record || null;
    if (!record) return '';
    const isExcel = ['ordinary_grade_record', 'exam_grade_record', 'final_grade_transcript'].includes(record.document_type);
    const exportUrl = detail.ai_import_record?.export_url || '';
    const exportPdfUrl = detail.ai_import_record?.export_pdf_url || '';
    const renderPreviewUrl = detail.ai_import_record?.render_preview_url || '';
    const optimizedUrl = detail.has_optimized_version ? `/materials/view/${detail.id}?variant=optimized` : '';
    return [
        renderPreviewUrl ? `<a data-lq-component="button" href="${escapeHtml(renderPreviewUrl)}" class="lq-btn lq-btn--sm lq-btn--glass" target="_blank" rel="noopener">渲染预览</a>` : '',
        exportUrl ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass" data-process-export-url="${escapeHtml(exportUrl)}" data-process-export-label="${isExcel ? 'Excel' : 'Word'}">${isExcel ? '导出Excel' : '导出Word'}</button>` : '',
        exportPdfUrl ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass" data-process-export-url="${escapeHtml(exportPdfUrl)}" data-process-export-label="PDF">导出PDF</button>` : '',
        optimizedUrl ? `<a data-lq-component="button" href="${escapeHtml(optimizedUrl)}" class="lq-btn lq-btn--sm lq-btn--glass" target="_blank" rel="noopener">查看优化稿</a>` : '',
    ].join('');
}

function renderExplorerActions(detail) {
    if (!detail) return '';
    const canManage = detail.can_manage !== false;
    const isFolder = detail.node_type === 'folder';
    const isBindable = Boolean(detail.is_markdown) || isRenderable(detail);
    const button = (action, label, { prominent = false, danger = false, disabled = false } = {}) => `
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm ${prominent ? 'lq-btn--prominent' : (danger ? 'lq-btn--destructive' : 'lq-btn--glass')}" data-detail-action="${action}" ${disabled ? 'disabled' : ''}>${label}</button>`;
    return [
        renderProcessMaterialToolbar(detail),
        isFolder && canManage ? button('create-folder', '新建文件夹') : '',
        isFolder && canManage ? button('create-file', '新建文档') : '',
        detail.lessondoc_pack && canManage ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass" data-detail-action="lessondoc-manage" data-pack-id="${Number(detail.lessondoc_pack.pack_id)}">管理课次</button>` : '',
        detail.can_publish_to_classroom === false ? '' : button('assign', '分配课堂', { prominent: true, disabled: !config.canAssign }),
        isBindable && canManage && config.canAssign ? button('bind', '绑定课次 / 首页') : '',
        canManage ? button('move', '移动') : '',
        button('copy', '复制'),
        canManage && detail.can_ai_parse ? button('ai-parse', 'AI 解析') : '',
        canManage && detail.can_ai_optimize ? button('ai-optimize', 'AI 优化') : '',
        canManage && detail.can_ai_optimize ? button('ai-polish', 'AI 润色') : '',
        canManage && detail.can_ai_regenerate ? button('ai-regenerate', 'AI 重生成') : '',
        detail.ai_import_record?.document_type === 'ordinary_grade_record' && canManage ? button('edit-grade-scores', '编辑原始成绩') : '',
        canManage ? button('delete', '删除', { danger: true }) : '',
    ].join('');
}

const explorer = createMaterialsExplorer({
    mount: refs.detail,
    modalId: 'materials-detail-modal',
    onDetailChange: (detail) => {
        state.activeDetail = detail;
        if (detail) state.activeMaterialId = Number(detail.id);
        renderList();
    },
    onNavigate: (detail) => updateDetailModalHeader(detail),
    saveContent: saveMaterialContent,
    renderActions: renderExplorerActions,
    renderExtraDetails: renderAiImportDetailSummary,
    runAction: (action) => dispatchDetailAction(action),
    onGitResult: (detail, result) => {
        state.cardSync.set(Number(detail.id), { running: false, result });
    },
    onGitAuthRequired: (detail) => {
        openRepositoryModal(detail.id).then(() => openRepositoryCredentialModal()).catch(() => {});
    },
});

function buildLibraryQuery(parentId) {
    const params = new URLSearchParams();
    if (parentId) {
        params.set('parent_id', String(parentId));
    }
    if (state.filters.keyword) {
        params.set('keyword', state.filters.keyword);
    }
    if (state.filters.documentType) {
        params.set('document_type', state.filters.documentType);
    }
    if (state.filters.libraryView) {
        params.set('library_view', state.filters.libraryView);
    }
    if (state.filters.kind) {
        params.set('kind', state.filters.kind);
    }
    if (state.filters.scopeLevel && state.filters.scopeLevel !== 'all') {
        params.set('scope_level', state.filters.scopeLevel);
    }
    if (state.filters.school) {
        params.set('school', state.filters.school);
    }
    if (state.filters.department) {
        params.set('department', state.filters.department);
    }
    if (state.filters.college) {
        params.set('college', state.filters.college);
    }
    if (state.filters.course) {
        params.set('course', state.filters.course);
    }
    if (state.filters.className) {
        params.set('class_name', state.filters.className);
    }
    params.set('sort_by', state.filters.sortBy);
    params.set('sort_order', state.filters.sortOrder);
    return params.toString();
}

function syncLibraryUrl() {
    const query = buildLibraryQuery(state.currentParentId);
    const url = `${window.location.pathname}${query ? `?${query}` : ''}`;
    window.history.replaceState({}, '', url);
}

async function loadLibrary(parentId = null, trackHistory = false, { isCurrent = () => true, page, revealId } = {}) {
    const requestId = ++state.libraryRequestId;
    const targetParentId = parentId ?? null;
    const query = buildLibraryQuery(targetParentId);
    const params = new URLSearchParams(query);
    const firstVisit = state.libraryQuery === null;
    const sameQuery = query === state.libraryQuery;
    const shellStatsMatch = firstVisit && state.stats
        && state.filters.documentType === (config.initialLibraryFilter?.document_type || '');
    if (shellStatsMatch || (page != null && sameQuery && state.stats)) params.set('include_stats', 'false');
    const refreshImportTasks = firstVisit || state.currentParentId !== targetParentId || (page == null && sameQuery);
    params.set('page', page ?? (sameQuery ? state.libraryPage : 1));
    if (revealId) params.set('reveal_id', revealId);
    const data = await apiFetch(`/api/materials/library?${params}`, { silent: true }).catch((error) => {
        if (requestId !== state.libraryRequestId || !isCurrent()) return null;
        throw error;
    });
    if (requestId !== state.libraryRequestId || !isCurrent()) return;

    if (trackHistory && state.currentParentId !== targetParentId) {
        state.history.push(state.currentParentId);
    }

    const previousActiveId = state.activeMaterialId;
    state.currentParentId = targetParentId;
    state.items = data.items || [];
    state.resultIds = data.overview?.result_ids || state.items.map((item) => Number(item.id));
    if (query !== state.libraryQuery || page == null) {
        state.selectedIds.clear();
    } else {
        const available = new Set(state.resultIds);
        for (const id of state.selectedIds) if (!available.has(id)) state.selectedIds.delete(id);
    }
    state.libraryQuery = query;
    state.libraryPage = data.overview?.page || 1;
    const pageCount = data.overview?.page_count || 1;
    refs.pageNav.hidden = pageCount <= 1;
    refs.pageLabel.textContent = `第 ${state.libraryPage} / ${pageCount} 页`;
    refs.pagePrev.disabled = state.libraryPage <= 1;
    refs.pageNext.disabled = state.libraryPage >= pageCount;
    state.currentFolder = data.current_folder || null;
    state.currentBreadcrumbs = data.breadcrumbs || [];
    state.filters.keyword = normalizeKeyword(data.filters?.keyword ?? state.filters.keyword);
    state.filters.documentType = normalizeDocumentTypeFilter(data.filters?.document_type ?? state.filters.documentType);
    state.filters.scopeLevel = normalizeScopeFilter(data.filters?.scope_level ?? state.filters.scopeLevel);
    state.filters.school = normalizeKeyword(data.filters?.school ?? state.filters.school);
    state.filters.department = normalizeKeyword(data.filters?.department ?? state.filters.department);
    state.filters.college = normalizeKeyword(data.filters?.college ?? state.filters.college);
    state.filters.course = normalizeKeyword(data.filters?.course ?? state.filters.course);
    state.filters.className = normalizeKeyword(data.filters?.class_name ?? state.filters.className);
    state.filters.sortBy = normalizeSortBy(data.filters?.sort_by ?? state.filters.sortBy);
    state.filters.sortOrder = normalizeSortOrder(data.filters?.sort_order ?? state.filters.sortOrder, state.filters.sortBy);
    state.filters.kind = normalizeKindFilter(data.filters?.kind ?? state.filters.kind);
    state.overview = data.overview || null;
    state.facets = data.facets || null;
    state.stats = data.stats ?? state.stats;

    const activeStillVisible = state.items.some((item) => Number(item.id) === Number(previousActiveId));
    // 资源管理器打开时，当前材料可能是某个文档库的内部节点，不在顶层列表里。
    const activeStillInWorkspace = Boolean(previousActiveId && isDetailModalOpen() && explorer.detail);
    state.activeMaterialId = activeStillVisible || activeStillInWorkspace ? previousActiveId : null;
    if (!activeStillVisible && !activeStillInWorkspace) {
        state.detailRequestId += 1;
        state.activeDetail = null;
        if (isDetailModalOpen()) {
            closeDetailModal();
        }
    }

    updateFilterControls();
    renderStats();
    renderBreadcrumbs(state.currentBreadcrumbs);
    renderNavigationState();
    renderRepositoryToolbar();
    renderList();
    syncLibraryUrl();
    if (refreshImportTasks) refreshAiImportTasksForCurrentFolder().catch(() => {});
}

function getCurrentItem(materialId) {
    return state.items.find((item) => Number(item.id) === Number(materialId)) || state.activeDetail;
}

function openFolder(materialId, trackHistory = true) {
    loadLibrary(materialId, trackHistory).catch((error) => {
        showToast(error.message || '打开文件夹失败', 'error');
    });
}

function previewMaterial(materialId) {
    window.open(`/materials/view/${materialId}`, '_blank', 'noopener');
}

/** 学习文档包课次管理：按需加载向导模块（课程页与材料页共用同一套面板）。 */
async function openLessonDocManager(packId) {
    if (!packId) throw new Error('缺少学习文档包编号');
    if (typeof window.openLessonDocPackManager !== 'function') {
        await import('/static/js/lessondoc_wizard.js?v=lessondoc-editor-20260903');
    }
    if (typeof window.openLessonDocPackManager !== 'function') {
        throw new Error('学习文档包模块加载失败');
    }
    await window.openLessonDocPackManager(packId);
}

async function refreshGeneratedFinalMaterial(materialId, button) {
    if (button?.disabled) return;
    const originalText = button?.textContent;
    if (button) {
        button.disabled = true;
        button.textContent = '更新中…';
    }
    try {
        const data = await submitGradeMaterialWithPreflight(`/api/materials/${materialId}/final-material/refresh`, {
            method: 'POST',
            body: {},
        });
        if (!data) return;
        showToast(data.message || '材料已按最新成绩原地更新', 'success', 6200);
        await loadLibrary(state.currentParentId, false);
    } catch (error) {
        showToast(error.message || '一键更新失败，原材料未被修改，请稍后重试', 'error', 6200);
    } finally {
        if (button) {
            button.disabled = false;
            button.textContent = originalText || '一键更新';
        }
    }
}

const GRADE_SCORE_COMPONENT_FIELDS = ['attendance', 'hw0', 'hw1', 'hw2', 'assessment'];

function gradeScoreNumber(value) {
    if (value === '' || value === null || value === undefined) return 0;
    const number = Number(value);
    return Number.isFinite(number) ? number : 0;
}

function gradeScoreInputValue(value) {
    if (value === '' || value === null || value === undefined) return '';
    const number = Number(value);
    if (!Number.isFinite(number)) return '';
    return String(Math.round(number * 100) / 100);
}

function gradeScoreFieldInvalid(value) {
    if (value === '' || value === null || value === undefined) return false;
    const number = Number(value);
    return !Number.isFinite(number) || number < 0 || number > 100;
}

function computeGradeScoreOrdinary(draft) {
    const homeworkAvg = (gradeScoreNumber(draft.hw0) + gradeScoreNumber(draft.hw1) + gradeScoreNumber(draft.hw2)) / 3;
    const ordinary = gradeScoreNumber(draft.attendance) * 0.4 + homeworkAvg * 0.3 + gradeScoreNumber(draft.assessment) * 0.3;
    return Math.round(ordinary * 100) / 100;
}

function buildGradeScoreRows(students) {
    return (students || []).map((student, position) => {
        const homework = Array.isArray(student.homework_scores) ? student.homework_scores : [];
        const original = {
            attendance: gradeScoreInputValue(student.attendance_raw_score),
            hw0: gradeScoreInputValue(homework[0]),
            hw1: gradeScoreInputValue(homework[1]),
            hw2: gradeScoreInputValue(homework[2]),
            assessment: gradeScoreInputValue(student.assessment_score),
            ordinary: gradeScoreInputValue(student.computed?.ordinary),
        };
        return {
            index: student.index || position + 1,
            studentNumber: String(student.student_number || ''),
            studentName: String(student.student_name || ''),
            isRetake: Boolean(student.is_retake),
            manualEdit: student.manual_edit || null,
            original,
            draft: { ...original },
            mode: null,
        };
    });
}

function gradeScoreFieldChanged(row, field) {
    const before = row.original[field];
    const after = row.draft[field];
    if (after === '' || after === null || after === undefined) return false;
    if (before === '') return true;
    return Math.abs(gradeScoreNumber(before) - gradeScoreNumber(after)) > 0.004;
}

function gradeScoreRowDirty(row) {
    if (row.mode === 'ordinary' && gradeScoreFieldChanged(row, 'ordinary')) return true;
    return GRADE_SCORE_COMPONENT_FIELDS.some((field) => gradeScoreFieldChanged(row, field));
}

function gradeScoreRowStatus(row) {
    const parts = [];
    if (row.isRetake) parts.push('<span class="materials-meta-item" style="color:#b45309;">重修/免修</span>');
    if (row.manualEdit) parts.push('<span class="materials-meta-item" style="color:#6d28d9;">已手动调整</span>');
    if (row.mode === 'ordinary' && gradeScoreFieldChanged(row, 'ordinary')) {
        parts.push('<span class="materials-meta-item" style="color:#0d9488;">保存时按目标分反推各项</span>');
    } else if (gradeScoreRowDirty(row)) {
        parts.push('<span class="materials-meta-item" style="color:#0d9488;">已按公式重算平时成绩</span>');
    }
    return parts.join(' ') || '<span class="materials-meta-item">—</span>';
}

function renderGradeScoresModal() {
    if (!refs.gradeScoresBody) return;
    const grade = state.gradeScores;
    if (grade.loading) {
        refs.gradeScoresBody.innerHTML = '<div class="materials-empty">正在读取学生原始成绩...</div>';
        return;
    }
    if (!grade.rows.length) {
        refs.gradeScoresBody.innerHTML = '<div class="materials-empty">该平时成绩记录表暂无学生成绩行。</div>';
        return;
    }
    if (refs.gradeScoresMeta) {
        const fields = grade.fields || {};
        refs.gradeScoresMeta.textContent = [
            fields.course_name || '',
            fields.class_name || '',
            `${grade.rows.length} 名学生`,
        ].filter(Boolean).join(' · ');
    }
    const inputStyle = 'width:64px;padding:4px 6px;text-align:center;';
    const rowsHtml = grade.rows.map((row) => {
        const homeworkAvg = Math.round(((gradeScoreNumber(row.draft.hw0) + gradeScoreNumber(row.draft.hw1) + gradeScoreNumber(row.draft.hw2)) / 3) * 100) / 100;
        const inputCell = (field, title) => `
            <td style="padding:4px;">
                <input data-lq-component="input" type="number" min="0" max="100" step="0.5" class="lq-input form-control" style="${inputStyle}"
                    value="${escapeHtml(String(row.draft[field] ?? ''))}"
                    data-grade-row="${escapeHtml(row.studentNumber)}" data-grade-field="${field}" title="${escapeHtml(title)}">
            </td>`;
        return `
            <tr data-grade-tr="${escapeHtml(row.studentNumber)}" style="border-bottom:1px solid rgba(100,116,139,0.16);">
                <td style="padding:6px 4px;text-align:center;">${escapeHtml(String(row.index))}</td>
                <td style="padding:6px 4px;white-space:nowrap;">${escapeHtml(row.studentNumber)}</td>
                <td style="padding:6px 4px;white-space:nowrap;">${escapeHtml(row.studentName)}</td>
                ${inputCell('attendance', '出勤成绩（“翻转校园”记录）')}
                ${inputCell('hw0', '作业1')}
                ${inputCell('hw1', '作业2')}
                ${inputCell('hw2', '作业3')}
                ${inputCell('assessment', '测评1')}
                <td style="padding:6px 4px;text-align:center;" data-grade-computed="hw-avg">${escapeHtml(String(homeworkAvg))}</td>
                ${inputCell('ordinary', '平时成绩 = 出勤×40% + 作业均分×30% + 测评×30%；直接修改会反推各原始分')}
                <td style="padding:6px 4px;" data-grade-status>${gradeScoreRowStatus(row)}</td>
            </tr>
        `;
    }).join('');
    refs.gradeScoresBody.innerHTML = `
        <table style="width:100%;border-collapse:collapse;font-size:13px;">
            <thead>
                <tr style="position:sticky;top:0;background:var(--surface-1,#fff);z-index:1;border-bottom:2px solid rgba(100,116,139,0.3);">
                    <th style="padding:6px 4px;">序号</th>
                    <th style="padding:6px 4px;">学号</th>
                    <th style="padding:6px 4px;">姓名</th>
                    <th style="padding:6px 4px;">出勤</th>
                    <th style="padding:6px 4px;">作业1</th>
                    <th style="padding:6px 4px;">作业2</th>
                    <th style="padding:6px 4px;">作业3</th>
                    <th style="padding:6px 4px;">测评</th>
                    <th style="padding:6px 4px;">作业均分</th>
                    <th style="padding:6px 4px;">平时成绩</th>
                    <th style="padding:6px 4px;">状态</th>
                </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
        </table>
    `;
    updateGradeScoresSaveState();
}

function updateGradeScoresSaveState() {
    const grade = state.gradeScores;
    const dirtyRows = grade.rows.filter(gradeScoreRowDirty);
    const invalid = grade.rows.some((row) => Object.keys(row.draft).some((field) => gradeScoreFieldInvalid(row.draft[field])));
    if (refs.gradeScoresSaveBtn) {
        refs.gradeScoresSaveBtn.disabled = grade.busy || invalid || !dirtyRows.length;
        refs.gradeScoresSaveBtn.textContent = grade.busy ? '保存中…' : (dirtyRows.length ? `保存修改（${dirtyRows.length} 人）` : '保存修改');
    }
    if (refs.gradeScoresStatus && !grade.stickyStatus) {
        if (invalid) {
            setModalStatus(refs.gradeScoresStatus, '存在超出 0-100 范围的分数，请先修正。', 'warning');
        } else if (dirtyRows.length) {
            setModalStatus(refs.gradeScoresStatus, `已修改 ${dirtyRows.length} 名学生，保存后期末成绩单等下游材料将使用新成绩。`, 'info');
        } else {
            setModalStatus(refs.gradeScoresStatus, '', 'info');
        }
    }
}

function handleGradeScoreInput(input) {
    const grade = state.gradeScores;
    const row = grade.rows.find((item) => item.studentNumber === String(input.dataset.gradeRow || ''));
    const field = String(input.dataset.gradeField || '');
    if (!row || !field) return;
    grade.stickyStatus = false;
    row.draft = { ...row.draft, [field]: input.value.trim() };
    if (field === 'ordinary') {
        row.mode = 'ordinary';
    } else {
        row.mode = 'components';
        row.draft = { ...row.draft, ordinary: String(computeGradeScoreOrdinary(row.draft)) };
        const tr = refs.gradeScoresBody?.querySelector(`[data-grade-tr="${CSS.escape(row.studentNumber)}"]`);
        if (tr) {
            const homeworkAvg = Math.round(((gradeScoreNumber(row.draft.hw0) + gradeScoreNumber(row.draft.hw1) + gradeScoreNumber(row.draft.hw2)) / 3) * 100) / 100;
            const avgCell = tr.querySelector('[data-grade-computed="hw-avg"]');
            if (avgCell) avgCell.textContent = String(homeworkAvg);
            const ordinaryInput = tr.querySelector('[data-grade-field="ordinary"]');
            if (ordinaryInput) ordinaryInput.value = row.draft.ordinary;
        }
    }
    const tr = refs.gradeScoresBody?.querySelector(`[data-grade-tr="${CSS.escape(row.studentNumber)}"]`);
    const statusCell = tr?.querySelector('[data-grade-status]');
    if (statusCell) statusCell.innerHTML = gradeScoreRowStatus(row);
    input.style.borderColor = gradeScoreFieldInvalid(input.value.trim()) ? '#dc2626' : '';
    updateGradeScoresSaveState();
}

function collectGradeScoreEdits() {
    return state.gradeScores.rows.filter(gradeScoreRowDirty).map((row) => {
        const edit = { student_number: row.studentNumber };
        if (gradeScoreFieldChanged(row, 'attendance')) edit.attendance_raw_score = gradeScoreNumber(row.draft.attendance);
        const homeworkChanged = ['hw0', 'hw1', 'hw2'].some((field) => gradeScoreFieldChanged(row, field));
        if (homeworkChanged) {
            edit.homework_scores = ['hw0', 'hw1', 'hw2'].map((field) => (
                gradeScoreFieldChanged(row, field) ? gradeScoreNumber(row.draft[field]) : null
            ));
        }
        if (gradeScoreFieldChanged(row, 'assessment')) edit.assessment_score = gradeScoreNumber(row.draft.assessment);
        if (row.mode === 'ordinary' && gradeScoreFieldChanged(row, 'ordinary')) {
            edit.ordinary_score = gradeScoreNumber(row.draft.ordinary);
        }
        return edit;
    });
}

async function openGradeScoresModal(materialId) {
    const grade = state.gradeScores;
    grade.materialId = Number(materialId);
    grade.busy = false;
    grade.loading = true;
    grade.rows = [];
    grade.fields = {};
    grade.stickyStatus = false;
    renderGradeScoresModal();
    openModal('materials-grade-scores-modal');
    try {
        const data = await apiFetch(`/api/materials/${materialId}/grade-record/students`, { silent: true });
        grade.recordId = data.record_id || null;
        grade.fields = data.fields || {};
        grade.rows = buildGradeScoreRows(data.students);
    } finally {
        grade.loading = false;
    }
    renderGradeScoresModal();
}

async function saveGradeScoreEdits() {
    const grade = state.gradeScores;
    if (grade.busy || !grade.materialId) return;
    const edits = collectGradeScoreEdits();
    if (!edits.length) {
        setModalStatus(refs.gradeScoresStatus, '没有需要保存的修改。', 'info');
        return;
    }
    grade.busy = true;
    updateGradeScoresSaveState();
    try {
        const data = await apiFetch(`/api/materials/${grade.materialId}/grade-record/students`, {
            method: 'POST',
            body: { edits },
        });
        grade.rows = buildGradeScoreRows(data.students);
        grade.fields = data.fields || grade.fields;
        grade.stickyStatus = true;
        renderGradeScoresModal();
        setModalStatus(refs.gradeScoresStatus, data.message || '成绩修改已保存。', 'success');
        showToast(data.message || '成绩修改已保存，下游材料将使用编辑后的数据。', 'success', 6200);
        if (state.activeDetail?.id) {
            loadMaterialDetail(state.activeDetail.id).catch(() => {});
        }
    } catch (error) {
        grade.stickyStatus = true;
        setModalStatus(refs.gradeScoresStatus, error.message || '保存失败，材料未被修改。', 'error');
    } finally {
        grade.busy = false;
        updateGradeScoresSaveState();
    }
}

function renderMaterial(materialId) {
    const item = getCurrentItem(materialId);
    const renderUrl = getRenderUrl(item);
    if (!renderUrl) {
        showToast('当前材料不支持直接渲染', 'warning');
        return;
    }
    window.open(renderUrl, '_blank', 'noopener');
}

function viewLearningDocument(materialId) {
    const item = getCurrentItem(materialId);
    const viewerUrl = getLearningDocumentUrl(item);
    if (!viewerUrl) {
        showToast('当前目录没有可查看的 README.md', 'warning');
        return;
    }
    window.open(viewerUrl, '_blank', 'noopener');
}

function triggerSearch() {
    clearTimeout(state.searchTimer);
    state.searchTimer = window.setTimeout(() => {
        loadLibrary(state.currentParentId, false).catch((error) => {
            showToast(error.message || '搜索材料失败', 'error');
        });
    }, SEARCH_DEBOUNCE_MS);
}

async function downloadByIds(materialIds) {
    if (!materialIds.length) return;

    const singleItem = materialIds.length === 1 ? getCurrentItem(materialIds[0]) : null;
    if (singleItem && singleItem.node_type === 'file') {
        window.location.href = `/materials/download/${singleItem.id}`;
        return;
    }

    const response = await fetch('/api/materials/download', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ material_ids: materialIds }),
        credentials: 'same-origin',
    });

    if (!response.ok) {
        let message = '下载失败';
        try {
            const errorData = await response.json();
            if (window.handleAuthFailureResponse) {
                await window.handleAuthFailureResponse(response, errorData);
            }
            message = errorData.detail || errorData.message || message;
        } catch {
            // no-op
        }
        throw new Error(message);
    }

    const blob = await response.blob();
    const disposition = response.headers.get('content-disposition') || '';
    const match = disposition.match(/filename="?([^"]+)"?/i);
    const fileName = match ? decodeURIComponent(match[1]) : 'course-materials.zip';
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = fileName;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
}

async function uploadFiles(fileList) {
    if (!fileList || !fileList.length) return;
    const result = await apiFetch('/api/materials/upload', {
        method: 'POST',
        body: buildMaterialUploadForm(fileList, { parentId: state.currentParentId }),
    });
    showToast(result.message || '材料上传成功', 'success');
    await loadLibrary(state.currentParentId);
}

function getAiImportRegistry() {
    return Array.isArray(config.materialAiImportRegistry) ? config.materialAiImportRegistry : [];
}

function setUploadMenuOpen(open) {
    if (!refs.uploadDropdown || !refs.uploadMenuBtn) return;
    if (open) headerMenus.upload?.open();
    else void headerMenus.upload?.close();
}

function renderAiImportGroups() {
    const registry = getAiImportRegistry();
    if (!refs.aiImportGroup) return;
    refs.aiImportGroup.innerHTML = registry.map((group) => (
        `<option value="${escapeHtml(group.key)}">${escapeHtml(group.label)}</option>`
    )).join('');
    renderAiImportTypes();
}

function getSelectedAiImportGroup() {
    const registry = getAiImportRegistry();
    const selectedKey = refs.aiImportGroup?.value || registry[0]?.key || '';
    return registry.find((group) => group.key === selectedKey) || registry[0] || null;
}

function normalizeAiImportExtension(value) {
    const extension = String(value || '').trim().toLowerCase();
    if (!extension) return '';
    if (extension.startsWith('.')) return extension;
    if (extension.includes('/')) return '';
    return `.${extension}`;
}

function normalizeAiImportExtensions(values) {
    const source = Array.isArray(values) ? values : String(values || '').split(',');
    const normalized = [];
    source.forEach((item) => {
        const extension = normalizeAiImportExtension(item);
        if (extension && !normalized.includes(extension)) normalized.push(extension);
    });
    return normalized;
}

function getSelectedAiImportTypeMeta() {
    const group = getSelectedAiImportGroup();
    const types = Array.isArray(group?.types) ? group.types : [];
    const selectedType = refs.aiImportType?.value || types[0]?.key || '';
    return types.find((docType) => docType.key === selectedType) || types[0] || null;
}

function getAiImportAcceptedExtensions(typeMeta = getSelectedAiImportTypeMeta()) {
    const configured = normalizeAiImportExtensions(typeMeta?.accepted_extensions || []);
    if (configured.length) return configured;
    return normalizeAiImportExtensions(typeMeta?.accept || DEFAULT_AI_IMPORT_ACCEPT);
}

function getAiImportAcceptAttribute(typeMeta = getSelectedAiImportTypeMeta()) {
    const configured = String(typeMeta?.accept || '').trim();
    if (configured) return configured;
    const extensions = getAiImportAcceptedExtensions(typeMeta);
    return extensions.length ? extensions.join(',') : DEFAULT_AI_IMPORT_ACCEPT;
}

function getAiImportFileExtension(file) {
    const name = String(file?.name || '').trim();
    const dotIndex = name.lastIndexOf('.');
    return dotIndex >= 0 ? name.slice(dotIndex).toLowerCase() : '';
}

function isAiImportFileAccepted(file, typeMeta = getSelectedAiImportTypeMeta()) {
    if (!file) return true;
    const extensions = getAiImportAcceptedExtensions(typeMeta);
    if (!extensions.length) return true;
    return extensions.includes(getAiImportFileExtension(file));
}

function formatAiImportExtensionList(typeMeta = getSelectedAiImportTypeMeta()) {
    return String(typeMeta?.accepted_format_label || '').trim()
        || getAiImportAcceptedExtensions(typeMeta).join('、')
        || '当前支持格式';
}

function getAiImportFormatMismatchMessage(file, typeMeta = getSelectedAiImportTypeMeta()) {
    const label = String(typeMeta?.label || '该材料').trim();
    const fileName = String(file?.name || '当前文件').trim();
    return `${label}仅支持${formatAiImportExtensionList(typeMeta)}文件，请重新选择。当前文件：${fileName}`;
}

function clearAiImportSelectedFile() {
    state.aiImport.file = null;
    if (refs.aiImportFileInput) refs.aiImportFileInput.value = '';
    updateAiImportFileLabel();
}

function extractAcademicYearLabel(value) {
    const match = String(value || '').match(/(20\d{2})\s*[-—至/]\s*(20\d{2})/);
    if (match) return `${match[1]}-${match[2]}`;
    const single = String(value || '').match(/(20\d{2})/);
    return single ? `${single[1]}-${Number(single[1]) + 1}` : '';
}

function extractSemesterLabel(value) {
    const text = String(value || '').replace(/\s+/g, '');
    if (/(?:^|[-_/])(?:12|2)$/.test(text)) return '第二学期';
    if (/(?:^|[-_/])(?:3|1)$/.test(text)) return '第一学期';
    if (/第二|第2|二学期/.test(text) || ['12', '2'].includes(text)) return '第二学期';
    if (/第一|第1|一学期/.test(text) || ['3', '1'].includes(text)) return '第一学期';
    return '';
}

function populateFinalGradeImportContextFromOffering() {
    const offeringId = Number(refs.finalGradeImportOffering?.value || 0);
    const offering = (config.offerings || []).find((item) => Number(item?.id || 0) === offeringId);
    if (!offering) return;
    if (refs.finalGradeImportYear) {
        refs.finalGradeImportYear.value = extractAcademicYearLabel(offering.academic_year_name || offering.semester);
    }
    if (refs.finalGradeImportSemester) {
        refs.finalGradeImportSemester.value = extractSemesterLabel(offering.academic_term_name || offering.semester);
    }
    if (refs.finalGradeImportSchool) refs.finalGradeImportSchool.value = offering.school_name || '广西外国语学院';
    if (refs.finalGradeImportCollege) refs.finalGradeImportCollege.value = offering.college || '';
    if (refs.finalGradeImportDepartment) refs.finalGradeImportDepartment.value = offering.department || '';
    if (refs.finalGradeImportCourseNature) refs.finalGradeImportCourseNature.value = offering.course_nature || '';
}

function updateFinalGradeImportContextVisibility() {
    const isFinalGrade = refs.aiImportType?.value === 'final_grade_transcript';
    if (refs.finalGradeImportContext) refs.finalGradeImportContext.hidden = !isFinalGrade;
    if (!isFinalGrade) return;
    const queryOfferingId = Number(new URLSearchParams(window.location.search).get('class_offering_id') || 0);
    if (queryOfferingId && refs.finalGradeImportOffering && !refs.finalGradeImportOffering.value) {
        refs.finalGradeImportOffering.value = String(queryOfferingId);
        populateFinalGradeImportContextFromOffering();
    }
}

function updateAiImportFormatGuide({ preserveStatus = true } = {}) {
    const typeMeta = getSelectedAiImportTypeMeta();
    if (refs.aiImportFileInput) {
        refs.aiImportFileInput.setAttribute('accept', getAiImportAcceptAttribute(typeMeta));
    }
    if (refs.aiImportFormatHint) {
        const hint = String(typeMeta?.format_hint || '').trim();
        const accepted = formatAiImportExtensionList(typeMeta);
        refs.aiImportFormatHint.textContent = hint || `支持${accepted}文件。`;
    }
    updateFinalGradeImportContextVisibility();
    if (state.aiImport.file && !isAiImportFileAccepted(state.aiImport.file, typeMeta)) {
        const message = getAiImportFormatMismatchMessage(state.aiImport.file, typeMeta);
        clearAiImportSelectedFile();
        setAiImportStatus(message, 'warning');
        return;
    }
    if (!preserveStatus) setAiImportStatus('', 'info');
}

function renderAiImportTypes(options = {}) {
    const group = getSelectedAiImportGroup();
    const types = Array.isArray(group?.types) ? group.types : [];
    if (!refs.aiImportType) return;
    refs.aiImportType.innerHTML = types.map((docType) => (
        `<option value="${escapeHtml(docType.key)}">${escapeHtml(docType.label)}</option>`
    )).join('');
    updateAiImportFormatGuide({ preserveStatus: options.preserveStatus !== false });
}

function applyAiImportPreset(preset) {
    if (!preset || !refs.aiImportGroup || !refs.aiImportType) return;
    const desiredGroup = String(preset.document_group || preset.group || '').trim();
    const desiredType = String(preset.document_type || preset.type || '').trim();
    if (desiredGroup) {
        const groupOption = Array.from(refs.aiImportGroup.options || [])
            .find((option) => option.value === desiredGroup);
        if (groupOption) {
            refs.aiImportGroup.value = desiredGroup;
            renderAiImportTypes();
        }
    }
    if (desiredType) {
        const typeOption = Array.from(refs.aiImportType.options || [])
            .find((option) => option.value === desiredType);
        if (typeOption) refs.aiImportType.value = desiredType;
    }
    updateAiImportFormatGuide({ preserveStatus: true });
    if (preset.status) setAiImportStatus(preset.status, 'info');
}

function updateAiImportFileLabel() {
    if (!refs.aiImportFileName) return;
    refs.aiImportFileName.textContent = state.aiImport.file ? state.aiImport.file.name : '未选择文件';
}

function setAiImportStatus(message = '', type = 'info') {
    if (!refs.aiImportStatus) return;
    const normalizedMessage = String(message || '').trim();
    refs.aiImportStatus.hidden = !normalizedMessage;
    refs.aiImportStatus.className = `materials-ai-import-status materials-ai-import-status--${type}`;
    refs.aiImportStatus.textContent = normalizedMessage;
}

function setModalDismissDisabled(modal, disabled) {
    modal?.querySelectorAll('[data-dismiss="modal"]').forEach((button) => {
        if ('disabled' in button) button.disabled = disabled;
        button.setAttribute('aria-disabled', disabled ? 'true' : 'false');
    });
    modal?.classList.toggle('is-busy', Boolean(disabled));
}

function bindBusyModalCloseGuard(modal, isBusy, setStatus, message) {
    modal?.addEventListener('click', (event) => {
        const target = event.target instanceof Element ? event.target : event.target?.parentElement;
        const isCloseAttempt = event.target === modal || Boolean(target?.closest('[data-dismiss="modal"]'));
        if (!isCloseAttempt || !isBusy()) return;
        event.preventDefault();
        event.stopPropagation();
        event.stopImmediatePropagation();
        setStatus(message, 'warning');
    }, true);
}

function bindAiWorkModalCloseGuards() {
    bindBusyModalCloseGuard(
        refs.aiImportModal,
        () => state.aiImport.busy,
        setAiImportStatus,
        '文件正在上传并加入解析队列，请等待完成。',
    );
    bindBusyModalCloseGuard(
        refs.aiGenerateModal,
        () => state.aiGenerate.busy,
        setAiGenerateStatus,
        'AI 正在生成材料，请等待完成。',
    );
    bindBusyModalCloseGuard(
        document.getElementById('materials-ai-expand-modal'),
        () => state.aiExpand.busy,
        (message, type) => setModalStatus(refs.aiExpandStatus, message, type),
        'AI 正在续写材料，请等待任务提交完成。',
    );
}

function setAiImportBusy(busy) {
    state.aiImport.busy = busy;
    if (refs.aiImportSubmitBtn) {
        refs.aiImportSubmitBtn.disabled = busy;
        refs.aiImportSubmitBtn.textContent = busy ? '解析中...' : '开始解析';
    }
    if (refs.aiImportChooseFileBtn) refs.aiImportChooseFileBtn.disabled = busy;
    if (refs.aiImportGroup) refs.aiImportGroup.disabled = busy;
    if (refs.aiImportType) refs.aiImportType.disabled = busy;
    [
        refs.finalGradeImportOffering,
        refs.finalGradeImportYear,
        refs.finalGradeImportSemester,
        refs.finalGradeImportSchool,
        refs.finalGradeImportCollege,
        refs.finalGradeImportDepartment,
        refs.finalGradeImportCourseNature,
    ].forEach((field) => {
        if (field) field.disabled = busy;
    });
    setModalDismissDisabled(refs.aiImportModal, busy);
}

function normalizeAiImportTask(rawTask) {
    if (!rawTask || !rawTask.id) return null;
    const status = String(rawTask.parse_status || rawTask.status || 'queued').trim().toLowerCase();
    return {
        ...rawTask,
        id: Number(rawTask.id),
        parent_material_id: rawTask.parent_material_id ? Number(rawTask.parent_material_id) : null,
        package_material_id: rawTask.package_material_id ? Number(rawTask.package_material_id) : null,
        source_material_id: rawTask.source_material_id ? Number(rawTask.source_material_id) : null,
        parsed_material_id: rawTask.parsed_material_id ? Number(rawTask.parsed_material_id) : null,
        source_file_name: String(rawTask.source_file_name || '材料文件'),
        document_type_label: String(rawTask.document_type_label || rawTask.document_type || '材料'),
        parse_status: status,
        status,
        status_label: String(rawTask.status_label || ''),
        message: String(rawTask.message || rawTask.error_message || ''),
        updated_at: String(rawTask.updated_at || ''),
    };
}

function isAiGenerationTask(task) {
    const parseMode = String(task?.parse_mode || '').trim().toLowerCase();
    const extractionMethod = String(task?.extraction_method || '').trim().toLowerCase();
    return ['ai_generated', 'local_fallback'].includes(parseMode) || extractionMethod === 'exam_reverse';
}

function getAiImportTaskStateKey(task) {
    return `${task.id}:${task.parse_status}:${task.updated_at || ''}`;
}

function getAiImportDismissStorageKey() {
    const configured = String(config.aiImportDismissStorageKey || '').trim();
    if (configured) return configured;
    const userKey = String(config.userId || 'anonymous').replace(/[^a-zA-Z0-9_-]/g, '_') || 'anonymous';
    return `lanshare:materials:ai-import:dismissed:${userKey}`;
}

function readAiImportDismissalEntries() {
    try {
        const raw = window.sessionStorage?.getItem(getAiImportDismissStorageKey());
        if (!raw) return [];
        const parsed = JSON.parse(raw);
        if (!Array.isArray(parsed)) return [];
        return parsed
            .map((entry) => ({
                id: Number(entry?.id || 0),
                stateKey: String(entry?.stateKey || ''),
            }))
            .filter((entry) => entry.id > 0 && entry.stateKey)
            .slice(-AI_IMPORT_DISMISSED_TASK_LIMIT);
    } catch (_) {
        return [];
    }
}

function persistAiImportDismissals() {
    try {
        const entries = Array.from(state.aiImport.dismissedTaskStateKeys.entries())
            .slice(-AI_IMPORT_DISMISSED_TASK_LIMIT)
            .map(([id, stateKey]) => ({ id, stateKey }));
        window.sessionStorage?.setItem(getAiImportDismissStorageKey(), JSON.stringify(entries));
    } catch (_) {
        // Session storage is an enhancement; task cards still work without it.
    }
}

function hydrateAiImportDismissals() {
    state.aiImport.dismissedTaskIds.clear();
    state.aiImport.dismissedTaskStateKeys.clear();
    readAiImportDismissalEntries().forEach((entry) => {
        state.aiImport.dismissedTaskIds.add(entry.id);
        state.aiImport.dismissedTaskStateKeys.set(entry.id, entry.stateKey);
    });
}

function rememberAiImportTaskDismissal(task) {
    if (!task || !isAiImportTaskTerminal(task)) return;
    const taskId = Number(task.id || 0);
    if (!taskId) return;
    const stateKey = getAiImportTaskStateKey(task);
    state.aiImport.dismissedTaskIds.add(taskId);
    state.aiImport.dismissedTaskStateKeys.delete(taskId);
    state.aiImport.dismissedTaskStateKeys.set(taskId, stateKey);
    while (state.aiImport.dismissedTaskStateKeys.size > AI_IMPORT_DISMISSED_TASK_LIMIT) {
        const oldestId = state.aiImport.dismissedTaskStateKeys.keys().next().value;
        state.aiImport.dismissedTaskStateKeys.delete(oldestId);
        state.aiImport.dismissedTaskIds.delete(oldestId);
    }
    persistAiImportDismissals();
}

function clearMismatchedAiImportDismissal(task) {
    const taskId = Number(task?.id || 0);
    if (!taskId || !state.aiImport.dismissedTaskStateKeys.has(taskId)) return;
    if (state.aiImport.dismissedTaskStateKeys.get(taskId) === getAiImportTaskStateKey(task)) return;
    state.aiImport.dismissedTaskIds.delete(taskId);
    state.aiImport.dismissedTaskStateKeys.delete(taskId);
    persistAiImportDismissals();
}

function isAiImportTaskDismissed(task) {
    if (!task || !isAiImportTaskTerminal(task)) return false;
    const taskId = Number(task.id || 0);
    const dismissedStateKey = state.aiImport.dismissedTaskStateKeys.get(taskId);
    return Boolean(dismissedStateKey && dismissedStateKey === getAiImportTaskStateKey(task));
}

function isAiImportTaskActive(task) {
    return AI_IMPORT_ACTIVE_STATUSES.has(task?.parse_status);
}

function isAiImportTaskTerminal(task) {
    return AI_IMPORT_TERMINAL_STATUSES.has(task?.parse_status);
}

function isAiImportTaskInCurrentScope(task) {
    const currentParentId = state.currentParentId ? Number(state.currentParentId) : null;
    const documentType = normalizeDocumentTypeFilter(state.filters.documentType);
    if (documentType && normalizeDocumentTypeFilter(task?.document_type) !== documentType) {
        return false;
    }
    return (task?.parent_material_id || null) === currentParentId;
}

function isAiImportTaskUserVisible(task) {
    return isAiImportTaskInCurrentScope(task) && task?.parse_status !== 'completed';
}

function upsertAiImportTask(rawTask) {
    const task = normalizeAiImportTask(rawTask);
    if (!task) return null;
    clearMismatchedAiImportDismissal(task);
    if (isAiImportTaskDismissed(task)) {
        return task;
    }
    state.aiImport.tasks.set(task.id, task);
    if (!state.aiImport.knownTaskStates.has(task.id)) {
        state.aiImport.knownTaskStates.set(task.id, getAiImportTaskStateKey(task));
    }
    return task;
}

function removeAiImportTask(taskId) {
    const normalizedId = Number(taskId);
    const task = state.aiImport.tasks.get(normalizedId);
    if (task) {
        rememberAiImportTaskDismissal(task);
    } else {
        state.aiImport.dismissedTaskIds.add(normalizedId);
    }
    state.aiImport.tasks.delete(normalizedId);
    state.aiImport.knownTaskStates.delete(normalizedId);
    renderList();
    startAiImportPolling();
}

function getVisibleAiImportTasks() {
    return Array.from(state.aiImport.tasks.values())
        .filter(isAiImportTaskUserVisible)
        .sort((left, right) => {
            const leftActive = isAiImportTaskActive(left) ? 0 : 1;
            const rightActive = isAiImportTaskActive(right) ? 0 : 1;
            if (leftActive !== rightActive) return leftActive - rightActive;
            return Number(right.id || 0) - Number(left.id || 0);
        });
}

function getAiImportTaskTone(task) {
    if (!task) return 'info';
    if (task.parse_status === 'completed') return 'success';
    if (task.parse_status === 'quality_failed' || task.parse_status === 'unsupported') return 'warning';
    if (['failed', 'ai_failed'].includes(task.parse_status)) return 'danger';
    return 'info';
}

function getAiImportTaskTitle(task) {
    const fileName = task?.source_file_name || '材料文件';
    const action = isAiGenerationTask(task) ? '生成' : '解析';
    if (task.parse_status === 'queued') return `AI 正在等待${action}《${fileName}》`;
    if (task.parse_status === 'running') return `AI 正在${action}《${fileName}》`;
    if (task.parse_status === 'completed') return `AI 已完成《${fileName}》${action}`;
    if (task.parse_status === 'quality_failed') return `《${fileName}》疑似乱码`;
    if (task.parse_status === 'unsupported') return `《${fileName}》暂不支持解析`;
    if (task.parse_status === 'ai_failed') return isAiGenerationTask(task) ? `AI 未能生成《${fileName}》` : `AI 未能识别《${fileName}》`;
    return `《${fileName}》${action}失败`;
}

function getAiImportTaskMessage(task) {
    if (task?.message) return task.message;
    const isGeneration = isAiGenerationTask(task);
    if (task?.parse_status === 'queued') return isGeneration
        ? '任务已进入后台生成队列，会按顺序处理并在完成后刷新材料列表。'
        : '任务已进入后台队列，会按顺序调用 AI，避免影响平台其他 AI 功能。';
    if (task?.parse_status === 'running') return isGeneration
        ? '系统正在根据来源内容生成结构化材料，完成后会自动刷新材料列表。'
        : '系统正在抽取正文、校验乱码并调用 AI 识别，完成后会自动刷新材料列表。';
    if (task?.parse_status === 'completed') return '已生成可阅读正文和结构化 JSON，后续可按同类模板导出。';
    if (task?.parse_status === 'quality_failed') return '系统检测到解析结果质量不足，已阻止保存无效内容。';
    if (task?.parse_status === 'unsupported') return '请先转换为 docx、xlsx 或 PDF 后重试。';
    if (task?.parse_status === 'ai_failed') return 'AI 服务未返回可用结果，请稍后重试。';
    return isGeneration ? '生成未完成，请稍后重试。' : '解析未完成，请稍后重试。';
}

function renderAiImportTaskCards() {
    const tasks = getVisibleAiImportTasks();
    if (!tasks.length) return '';
    return tasks.map((task) => {
        const tone = getAiImportTaskTone(task);
        const active = isAiImportTaskActive(task);
        const qualityMeta = task.content_quality_label
            ? `<span>质量 ${escapeHtml(task.content_quality_label)}</span>`
            : '';
        const dismissAction = isAiImportTaskTerminal(task)
            ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-ghost lq-btn--ghost btn-sm" data-ai-import-action="dismiss" data-ai-import-task-id="${task.id}">关闭</button>`
            : '';
        const queueText = task.queue_position && task.parse_status === 'queued'
            ? `<span>队列第 ${escapeHtml(String(task.queue_position))} 位</span>`
            : '';

        return `
            <section data-lq-component="surface" class="lq-surface materials-ai-task-card is-${tone}" data-ai-import-task-id="${task.id}">
                <div class="materials-ai-task-indicator" aria-hidden="true">${active ? '<span></span>' : ''}</div>
                <div class="materials-ai-task-main">
                    <div class="materials-ai-task-head">
                        <span class="materials-ai-task-status">${escapeHtml(task.status_label || '处理中')}</span>
                        <strong>${escapeHtml(getAiImportTaskTitle(task))}</strong>
                    </div>
                    <p>${escapeHtml(getAiImportTaskMessage(task))}</p>
                    <div class="materials-ai-task-meta">
                        <span>${escapeHtml(task.document_type_label || '材料')}</span>
                        ${queueText}
                        ${qualityMeta}
                        ${task.updated_at ? `<span>更新 ${escapeHtml(formatDateLabel(task.updated_at))}</span>` : ''}
                    </div>
                </div>
                <div class="materials-ai-task-actions">
                    ${dismissAction}
                </div>
            </section>
        `;
    }).join('');
}

function retireCompletedAiImportTask(task) {
    if (!task || task.parse_status !== 'completed') return;
    rememberAiImportTaskDismissal(task);
    state.aiImport.tasks.delete(Number(task.id));
    state.aiImport.knownTaskStates.delete(Number(task.id));
}

function hasActiveAiImportTasks() {
    return Array.from(state.aiImport.tasks.values()).some(isAiImportTaskActive);
}

function buildAiImportActiveTasksUrl() {
    const params = new URLSearchParams();
    if (state.currentParentId) {
        params.set('parent_id', String(state.currentParentId));
    }
    return `/api/materials/ai-import-records/active${params.toString() ? `?${params.toString()}` : ''}`;
}

async function refreshAiImportTasksForCurrentFolder() {
    const requestId = ++state.aiImport.loadRequestId;
    try {
        const result = await apiFetch(buildAiImportActiveTasksUrl(), { method: 'GET', silent: true });
        if (requestId !== state.aiImport.loadRequestId) return;
        const tasks = result.tasks || [];
        tasks.forEach((task) => upsertAiImportTask(task));
        if (tasks.length) renderList();
        startAiImportPolling();
    } catch (_error) {
        startAiImportPolling();
    }
}

async function pollAiImportTasks() {
    window.clearTimeout(state.aiImport.pollTimer);
    state.aiImport.pollTimer = 0;

    const activeTasks = Array.from(state.aiImport.tasks.values()).filter(isAiImportTaskActive);
    if (!activeTasks.length) return;

    let shouldRefreshLibrary = false;
    await Promise.all(activeTasks.map(async (task) => {
        try {
            const result = await apiFetch(`/api/materials/ai-import-records/${task.id}/status`, {
                method: 'GET',
                silent: true,
            });
            const nextTask = upsertAiImportTask(result.task);
            if (!nextTask) return;

            const previousStateKey = state.aiImport.knownTaskStates.get(nextTask.id);
            const nextStateKey = getAiImportTaskStateKey(nextTask);
            state.aiImport.knownTaskStates.set(nextTask.id, nextStateKey);

            if (previousStateKey !== nextStateKey && isAiImportTaskTerminal(nextTask)) {
                if (nextTask.parse_status === 'completed') {
                    showToast(`《${nextTask.source_file_name}》AI ${isAiGenerationTask(nextTask) ? '生成' : '解析'}完成`, 'success', 4200);
                } else {
                    const toastType = ['quality_failed', 'unsupported'].includes(nextTask.parse_status) ? 'warning' : 'error';
                    showToast(nextTask.message || `《${nextTask.source_file_name}》${isAiGenerationTask(nextTask) ? '生成' : '解析'}未完成`, toastType, 5200);
                }
                if (isAiImportTaskInCurrentScope(nextTask)) {
                    shouldRefreshLibrary = true;
                }
                retireCompletedAiImportTask(nextTask);
            }
        } catch (_error) {
            // 单个状态轮询失败不打断其他任务；下一轮继续尝试。
        }
    }));

    if (shouldRefreshLibrary) {
        await loadLibrary(state.currentParentId, false);
    } else {
        renderList();
    }
    startAiImportPolling();
}

function startAiImportPolling() {
    window.clearTimeout(state.aiImport.pollTimer);
    if (!hasActiveAiImportTasks()) {
        state.aiImport.pollTimer = 0;
        return;
    }
    state.aiImport.pollTimer = window.setTimeout(() => {
        pollAiImportTasks().catch(() => {
            startAiImportPolling();
        });
    }, AI_IMPORT_POLL_INTERVAL_MS);
}

async function openAiImportModal(preset = getInitialAiImportPreset()) {
    if (!await ensureMaterialOfferingOptions()) return;
    if (!getAiImportRegistry().length) {
        showToast('材料解析类型暂未加载', 'error');
        return;
    }
    state.aiImport.file = null;
    if (refs.aiImportFileInput) refs.aiImportFileInput.value = '';
    if (refs.finalGradeImportOffering) refs.finalGradeImportOffering.value = '';
    if (refs.finalGradeImportYear) refs.finalGradeImportYear.value = '';
    if (refs.finalGradeImportSemester) refs.finalGradeImportSemester.value = '';
    if (refs.finalGradeImportSchool) refs.finalGradeImportSchool.value = '广西外国语学院';
    if (refs.finalGradeImportCollege) refs.finalGradeImportCollege.value = '';
    if (refs.finalGradeImportDepartment) refs.finalGradeImportDepartment.value = '';
    if (refs.finalGradeImportCourseNature) refs.finalGradeImportCourseNature.value = '';
    renderAiImportGroups();
    applyAiImportPreset(preset);
    updateAiImportFileLabel();
    if (!preset?.status) setAiImportStatus('', 'info');
    setAiImportBusy(false);
    openModal('materials-ai-import-modal');
}

async function submitAiImport() {
    if (state.aiImport.busy) return;
    const groupKey = refs.aiImportGroup?.value || '';
    const typeKey = refs.aiImportType?.value || '';
    if (!groupKey || !typeKey) {
        showToast('请选择材料类型', 'warning');
        return;
    }
    if (!state.aiImport.file) {
        showToast('请选择要解析的文件', 'warning');
        refs.aiImportFileInput?.click();
        return;
    }
    if (!isAiImportFileAccepted(state.aiImport.file)) {
        setAiImportStatus(getAiImportFormatMismatchMessage(state.aiImport.file), 'warning');
        return;
    }
    if (typeKey === 'final_grade_transcript') {
        const required = [
            [refs.finalGradeImportOffering?.value, '关联课堂'],
            [refs.finalGradeImportYear?.value, '学年'],
            [refs.finalGradeImportSemester?.value, '学期'],
            [refs.finalGradeImportSchool?.value, '学校'],
            [refs.finalGradeImportCollege?.value, '学院'],
            [refs.finalGradeImportDepartment?.value, '系部'],
            [refs.finalGradeImportCourseNature?.value, '课程属性'],
        ];
        const missing = required.filter(([value]) => !String(value || '').trim()).map(([, label]) => label);
        if (missing.length) {
            setAiImportStatus(`请先补充：${missing.join('、')}。`, 'warning');
            return;
        }
    }

    const formData = new FormData();
    formData.append('file', state.aiImport.file, state.aiImport.file.name);
    formData.append('document_group', groupKey);
    formData.append('document_type', typeKey);
    if (typeKey === 'final_grade_transcript') {
        formData.append('import_context_json', JSON.stringify({
            class_offering_id: Number(refs.finalGradeImportOffering?.value || 0),
            academic_year: String(refs.finalGradeImportYear?.value || '').trim(),
            semester: String(refs.finalGradeImportSemester?.value || '').trim(),
            school: String(refs.finalGradeImportSchool?.value || '').trim(),
            college: String(refs.finalGradeImportCollege?.value || '').trim(),
            department: String(refs.finalGradeImportDepartment?.value || '').trim(),
            course_nature: String(refs.finalGradeImportCourseNature?.value || '').trim(),
        }));
    }
    if (state.currentParentId) {
        formData.append('parent_id', String(state.currentParentId));
    }

    setAiImportBusy(true);
    setAiImportStatus('正在上传并加入后台解析队列...', 'info');
    try {
        const result = await apiFetch('/api/materials/ai-import', {
            method: 'POST',
            body: formData,
        });
        const task = upsertAiImportTask(result.task || { id: result.import_record_id, source_file_name: state.aiImport.file.name, parse_status: 'queued' });
        closeModal('materials-ai-import-modal');
        state.aiImport.file = null;
        if (refs.aiImportFileInput) refs.aiImportFileInput.value = '';
        updateAiImportFileLabel();
        renderList();
        startAiImportPolling();
        showToast(result.message || `《${task?.source_file_name || '材料文件'}》已加入 AI 解析队列`, 'success', 4200);
    } catch (error) {
        setAiImportStatus(error.message || 'AI 解析导入失败', 'error');
    } finally {
        setAiImportBusy(false);
    }
}

function getAiGenerateAttachmentCount() {
    return state.aiGenerate.files.length
        + state.aiGenerate.selectedMaterials.size
        + state.aiGenerate.selectedAssignments.size;
}

function canAddAiGenerateAttachment() {
    return getAiGenerateAttachmentCount() < AI_GENERATE_MAX_ATTACHMENTS;
}

function setAiGenerateStatus(message = '', type = 'info') {
    if (!refs.aiGenerateStatus) return;
    const normalizedMessage = String(message || '').trim();
    refs.aiGenerateStatus.hidden = !normalizedMessage;
    refs.aiGenerateStatus.className = `materials-ai-import-status materials-ai-generate-status materials-ai-import-status--${type}`;
    refs.aiGenerateStatus.textContent = normalizedMessage;
}

function updateAiGenerateSubmitState() {
    if (!refs.aiGenerateSubmitBtn) return;
    const blockedReason = state.aiGenerate.blockedReason || state.aiGenerate.sourceBlockReason || '';
    const blocked = Boolean(blockedReason);
    const disabled = state.aiGenerate.busy || blocked;
    refs.aiGenerateSubmitBtn.disabled = disabled;
    refs.aiGenerateSubmitBtn.setAttribute('aria-disabled', disabled ? 'true' : 'false');
    refs.aiGenerateSubmitBtn.title = blocked ? blockedReason : '';
    refs.aiGenerateSubmitBtn.textContent = state.aiGenerate.busy ? '深度思考中...' : '生成并保存';
}

function setAiGenerateBusy(busy) {
    state.aiGenerate.busy = busy;
    updateAiGenerateSubmitState();
    [
        refs.aiGenerateGroup,
        refs.aiGenerateType,
        refs.aiGeneratePrompt,
        refs.aiGenerateUploadBtn,
        refs.aiGenerateMaterialQuery,
        refs.aiGenerateAssignmentQuery,
    ].forEach((element) => {
        if (element) element.disabled = busy;
    });
    renderAiGenerateModal();
    setModalDismissDisabled(refs.aiGenerateModal, busy);
}

function setAiExpandBusy(busy) {
    state.aiExpand.busy = busy;
    if (refs.aiExpandSubmitBtn) {
        refs.aiExpandSubmitBtn.disabled = busy;
        refs.aiExpandSubmitBtn.textContent = busy ? '提交中...' : '开始续写';
    }
    if (refs.aiExpandPrompt) refs.aiExpandPrompt.disabled = busy;
    setModalDismissDisabled(document.getElementById('materials-ai-expand-modal'), busy);
}

function resetAiGenerateState() {
    state.aiGenerate.blockedReason = '';
    state.aiGenerate.sourceBlockReason = '';
    state.aiGenerate.files = [];
    state.aiGenerate.selectedMaterials = new Map();
    state.aiGenerate.selectedAssignments = new Map();
    state.aiGenerate.materialCandidates = [];
    state.aiGenerate.assignmentCandidates = [];
    if (refs.aiGenerateFileInput) refs.aiGenerateFileInput.value = '';
    if (refs.aiGenerateGroup) refs.aiGenerateGroup.value = 'teaching_material';
    updateAiGenerateTypeOptions();
    if (refs.aiGeneratePrompt) refs.aiGeneratePrompt.value = '';
    if (refs.aiGenerateMaterialQuery) refs.aiGenerateMaterialQuery.value = '';
    if (refs.aiGenerateAssignmentQuery) refs.aiGenerateAssignmentQuery.value = '';
    setAiGenerateStatus('', 'info');
}

function updateAiGenerateTypeOptions() {
    if (!refs.aiGenerateGroup || !refs.aiGenerateType) return;
    const group = refs.aiGenerateGroup.value || 'teaching_material';
    let firstVisible = '';
    Array.from(refs.aiGenerateType.options || []).forEach((option) => {
        const visible = (option.dataset.group || 'teaching_material') === group;
        option.hidden = !visible;
        option.disabled = !visible;
        if (visible && !firstVisible) {
            firstVisible = option.value;
        }
    });
    const selected = refs.aiGenerateType.selectedOptions?.[0];
    if (!selected || selected.hidden || selected.disabled) {
        refs.aiGenerateType.value = firstVisible;
    }
    updateAiGeneratePromptPlaceholder();
}

function updateAiGeneratePromptPlaceholder() {
    if (!refs.aiGeneratePrompt || !refs.aiGenerateType) return;
    const type = refs.aiGenerateType.value || 'teaching_document';
    if (type === 'grading_rubric') {
        refs.aiGeneratePrompt.placeholder = '例如：根据关联试卷逐题生成评分细则，写清每题给分点、扣分项、例外情况和截图要求。';
    } else if (type === 'assessment_plan') {
        refs.aiGeneratePrompt.placeholder = '例如：按机试/项目实操拆分考核技能与分值，补齐课程、班级、命题教师等字段。';
    } else if (type === 'exam_paper') {
        refs.aiGeneratePrompt.placeholder = '例如：优先关联考核计划表，再围绕课程核心能力生成期末机试试卷，包含任务、截图编号、提交要求和考试时长，分值严格继承计划表。';
    } else {
        refs.aiGeneratePrompt.placeholder = '例如：根据这些作业题目生成一份期末复习提纲，包含知识点、易错点和课堂练习安排。';
    }
}

function getAiGenerateTypeKey() {
    return refs.aiGenerateType?.value || 'teaching_document';
}

function getAiGenerateGroupKey() {
    return refs.aiGenerateGroup?.value || 'teaching_material';
}

function getAiGenerateCandidateDocumentType(item) {
    return String(
        item?.ai_generation_document_type
        || item?.document_type
        || item?.ai_import_record?.document_type
        || ''
    ).trim();
}

function textContainsAny(value, patterns) {
    const text = String(value || '').toLowerCase();
    return patterns.some((pattern) => text.includes(pattern));
}

function materialLooksLikeAssessmentPlan(item) {
    if (getAiGenerateCandidateDocumentType(item) === 'assessment_plan') return true;
    return textContainsAny(
        [item?.ai_generation_document_type_label, item?.name, item?.material_path].filter(Boolean).join(' '),
        ['考核计划表', 'assessment plan', 'assessment_plan']
    );
}

function materialLooksLikeExamPaper(item) {
    if (getAiGenerateCandidateDocumentType(item) === 'exam_paper') return true;
    const text = [item?.ai_generation_document_type_label, item?.name, item?.material_path].filter(Boolean).join(' ');
    return textContainsAny(text, ['课程考核试卷', '考核试卷', 'exam paper', 'exam_paper']);
}

function getAiGenerateSourceState() {
    const selectedMaterials = Array.from(state.aiGenerate.selectedMaterials.values());
    const selectedAssignments = Array.from(state.aiGenerate.selectedAssignments.values());
    const uploadCount = state.aiGenerate.files.length;
    const attachmentCount = getAiGenerateAttachmentCount();
    return {
        attachmentCount,
        uploadCount,
        hasAssessmentPlanMaterial: selectedMaterials.some(materialLooksLikeAssessmentPlan),
        hasExamPaperMaterial: selectedMaterials.some(materialLooksLikeExamPaper),
        hasQuestionAssignment: selectedAssignments.some((item) => Number(item?.question_count || 0) > 0),
    };
}

function refreshAiGenerateSourceGuidance() {
    state.aiGenerate.sourceBlockReason = '';
    if (state.aiGenerate.blockedReason) {
        updateAiGenerateSubmitState();
        return;
    }
    if (getAiGenerateGroupKey() !== 'final_material') {
        setAiGenerateStatus('', 'info');
        updateAiGenerateSubmitState();
        return;
    }
    const type = getAiGenerateTypeKey();
    const source = getAiGenerateSourceState();
    if (type === 'exam_paper') {
        if (source.attachmentCount <= 0) {
            state.aiGenerate.sourceBlockReason = '生成课程考核试卷前，请先关联考核计划表、课程材料或上传参考附件。';
            setAiGenerateStatus(state.aiGenerate.sourceBlockReason, 'warning');
        } else if (source.hasAssessmentPlanMaterial) {
            setAiGenerateStatus('已关联考核计划表，生成试卷时会优先继承考核项目、分值分布和考试约束。', 'success');
        } else {
            setAiGenerateStatus('未识别到考核计划表。可以继续生成，但请在生成后重点核对分值分布、考试形式和命题信息。', 'warning');
        }
    } else if (type === 'grading_rubric') {
        const hasConcreteSource = source.hasExamPaperMaterial || source.hasQuestionAssignment || source.uploadCount > 0;
        if (!hasConcreteSource) {
            state.aiGenerate.sourceBlockReason = '生成评分细则前，请先关联课程考核试卷、带题目的作业，或上传试卷文件。';
            setAiGenerateStatus(state.aiGenerate.sourceBlockReason, 'warning');
        } else if (source.hasExamPaperMaterial || source.hasQuestionAssignment) {
            setAiGenerateStatus('已关联具体试卷或题目来源，评分细则会按题目逐项生成给分点。', 'success');
        } else {
            setAiGenerateStatus('将从上传附件中识别试卷题目；若附件不是具体试卷，系统会拒绝生成评分细则。', 'info');
        }
    } else {
        setAiGenerateStatus('', 'info');
    }
    updateAiGenerateSubmitState();
}

function renderAiGenerateSelected() {
    const count = getAiGenerateAttachmentCount();
    if (refs.aiGenerateCount) {
        refs.aiGenerateCount.textContent = `${count} / ${AI_GENERATE_MAX_ATTACHMENTS}`;
    }
    if (!refs.aiGenerateSelected) return;
    const selected = [
        ...state.aiGenerate.files.map((entry) => ({
            kind: 'file',
            id: entry.id,
            title: entry.file.name,
            meta: formatSize(entry.file.size || 0),
        })),
        ...Array.from(state.aiGenerate.selectedMaterials.values()).map((item) => ({
            kind: 'material',
            id: item.id,
            title: item.name,
            meta: [item.ai_generation_document_type_label, item.material_path || '站内材料'].filter(Boolean).join(' · '),
        })),
        ...Array.from(state.aiGenerate.selectedAssignments.values()).map((item) => ({
            kind: 'assignment',
            id: item.id,
            title: item.title,
            meta: [item.course_name, item.class_name].filter(Boolean).join(' / ') || '已生成作业',
        })),
    ];
    if (!selected.length) {
        refs.aiGenerateSelected.innerHTML = '<div class="materials-empty materials-empty--compact">还没有关联附件。</div>';
        return;
    }
    const removeDisabledAttr = state.aiGenerate.busy ? ' disabled aria-disabled="true"' : '';
    refs.aiGenerateSelected.innerHTML = selected.map((item) => `
        <span class="materials-ai-generate-chip" title="${escapeHtml(item.meta)}">
            <strong>${escapeHtml(item.kind === 'file' ? '上传' : (item.kind === 'assignment' ? '作业' : '材料'))}</strong>
            <span>${escapeHtml(item.title)}</span>
            <button data-lq-component="button" class="lq-btn lq-btn--sm lq-btn--glass" type="button" data-ai-generate-remove="${escapeHtml(item.kind)}" data-id="${escapeHtml(String(item.id))}" aria-label="移除 ${escapeHtml(item.title)}"${removeDisabledAttr}>&times;</button>
        </span>
    `).join('');
}

function renderAiGenerateUploadList() {
    if (!refs.aiGenerateUploadList) return;
    if (!state.aiGenerate.files.length) {
        refs.aiGenerateUploadList.innerHTML = '<div class="materials-ai-generate-empty">未选择新文件。</div>';
        return;
    }
    const removeDisabledAttr = state.aiGenerate.busy ? ' disabled aria-disabled="true"' : '';
    refs.aiGenerateUploadList.innerHTML = state.aiGenerate.files.map((entry) => `
        <div class="materials-ai-generate-candidate is-selected">
            <div>
                <strong title="${escapeHtml(entry.file.name)}">${escapeHtml(entry.file.name)}</strong>
                <span>${escapeHtml(formatSize(entry.file.size || 0))}</span>
            </div>
            <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-ghost lq-btn--ghost btn-sm" data-ai-generate-remove="file" data-id="${escapeHtml(entry.id)}"${removeDisabledAttr}>移除</button>
        </div>
    `).join('');
}

function renderAiGenerateCandidateList(kind) {
    const isMaterial = kind === 'material';
    const listEl = isMaterial ? refs.aiGenerateMaterialList : refs.aiGenerateAssignmentList;
    if (!listEl) return;
    const items = isMaterial ? state.aiGenerate.materialCandidates : state.aiGenerate.assignmentCandidates;
    const selectedMap = isMaterial ? state.aiGenerate.selectedMaterials : state.aiGenerate.selectedAssignments;
    if (!items.length) {
        listEl.innerHTML = `<div class="materials-ai-generate-empty">暂无可选${isMaterial ? '材料' : '作业'}。</div>`;
        return;
    }
    const reachedLimit = !canAddAiGenerateAttachment();
    const locked = state.aiGenerate.busy;
    listEl.innerHTML = items.map((item) => {
        const selected = selectedMap.has(Number(item.id));
        const title = isMaterial ? item.name : item.title;
        const subtitle = isMaterial
            ? (item.material_path || getMaterialTypeLabel(item))
            : ([item.course_name, item.class_name].filter(Boolean).join(' / ') || item.question_excerpt || '作业题目');
        const materialTypeLabel = item.ai_generation_document_type_label || getMaterialTypeLabel(item);
        const meta = isMaterial
            ? [materialTypeLabel, item.node_type === 'folder' ? `${item.child_count || 0} 项` : formatSize(item.file_size || 0)].filter(Boolean).join(' · ')
            : [`${item.question_count || 0} 题`, item.status || ''].filter(Boolean).join(' · ');
        return `
            <button data-lq-component="choice" type="button"
                class="lq-btn lq-btn--sm lq-domain-choice lq-btn--glass materials-ai-generate-candidate ${selected ? 'is-selected' : ''}"
                data-ai-generate-add="${escapeHtml(kind)}"
                data-id="${escapeHtml(String(item.id))}"
                ${selected || reachedLimit || locked ? 'disabled' : ''}
            >
                <div>
                    <strong title="${escapeHtml(title)}">${escapeHtml(title)}</strong>
                    <span title="${escapeHtml(subtitle)}">${escapeHtml(subtitle)}</span>
                </div>
                <em>${escapeHtml(selected ? '已选' : meta)}</em>
            </button>
        `;
    }).join('');
}

function renderAiGenerateModal() {
    renderAiGenerateSelected();
    renderAiGenerateUploadList();
    renderAiGenerateCandidateList('material');
    renderAiGenerateCandidateList('assignment');
}

function addAiGenerateFiles(fileList) {
    if (state.aiGenerate.busy) return;
    if (!fileList || !fileList.length) return;
    const files = Array.from(fileList);
    for (const file of files) {
        if (!canAddAiGenerateAttachment()) {
            showToast(`关联附件最多支持 ${AI_GENERATE_MAX_ATTACHMENTS} 份`, 'warning');
            break;
        }
        const duplicate = state.aiGenerate.files.some((entry) => (
            entry.file.name === file.name && entry.file.size === file.size && entry.file.lastModified === file.lastModified
        ));
        if (duplicate) continue;
        state.aiGenerate.files.push({
            id: `${Date.now()}-${Math.random().toString(16).slice(2)}`,
            file,
        });
    }
    renderAiGenerateModal();
    refreshAiGenerateSourceGuidance();
}

function removeAiGenerateAttachment(kind, idValue) {
    if (state.aiGenerate.busy) return;
    if (kind === 'file') {
        state.aiGenerate.files = state.aiGenerate.files.filter((entry) => entry.id !== idValue);
    } else if (kind === 'material') {
        state.aiGenerate.selectedMaterials.delete(Number(idValue));
    } else if (kind === 'assignment') {
        state.aiGenerate.selectedAssignments.delete(Number(idValue));
    }
    renderAiGenerateModal();
    refreshAiGenerateSourceGuidance();
}

async function loadAiGenerateCandidates(kind, query = '') {
    const isMaterial = kind === 'material';
    const requestIdKey = isMaterial ? 'materialRequestId' : 'assignmentRequestId';
    const requestId = ++state.aiGenerate[requestIdKey];
    const params = new URLSearchParams();
    if (query) params.set('query', query);
    params.set('limit', '32');
    const endpoint = isMaterial ? '/api/materials/ai-generation/candidates' : '/api/materials/ai-generation/assignments';
    const result = await apiFetch(`${endpoint}?${params.toString()}`, { method: 'GET', silent: true });
    if (requestId !== state.aiGenerate[requestIdKey]) return;
    if (isMaterial) {
        state.aiGenerate.materialCandidates = result.items || [];
    } else {
        state.aiGenerate.assignmentCandidates = result.items || [];
    }
    renderAiGenerateCandidateList(kind);
}

function triggerAiGenerateCandidateSearch(kind) {
    const isMaterial = kind === 'material';
    const timerKey = isMaterial ? 'materialSearchTimer' : 'assignmentSearchTimer';
    const queryEl = isMaterial ? refs.aiGenerateMaterialQuery : refs.aiGenerateAssignmentQuery;
    window.clearTimeout(state.aiGenerate[timerKey]);
    state.aiGenerate[timerKey] = window.setTimeout(() => {
        loadAiGenerateCandidates(kind, normalizeKeyword(queryEl?.value || '')).catch((error) => {
            showToast(error.message || `加载${isMaterial ? '材料' : '作业'}候选失败`, 'error');
        });
    }, AI_GENERATE_SEARCH_DEBOUNCE_MS);
}

function selectAiGenerateCandidate(kind, idValue) {
    if (state.aiGenerate.busy) return;
    if (!canAddAiGenerateAttachment()) {
        showToast(`关联附件最多支持 ${AI_GENERATE_MAX_ATTACHMENTS} 份`, 'warning');
        return;
    }
    const id = Number(idValue);
    if (kind === 'material') {
        const item = state.aiGenerate.materialCandidates.find((entry) => Number(entry.id) === id);
        if (item) state.aiGenerate.selectedMaterials.set(id, item);
    } else if (kind === 'assignment') {
        const item = state.aiGenerate.assignmentCandidates.find((entry) => Number(entry.id) === id);
        if (item) state.aiGenerate.selectedAssignments.set(id, item);
    }
    renderAiGenerateModal();
    refreshAiGenerateSourceGuidance();
}

function openAiGenerateModal(preset = null) {
    resetAiGenerateState();
    applyAiGeneratePreset(preset);
    setAiGenerateBusy(false);
    renderAiGenerateModal();
    refreshAiGenerateSourceGuidance();
    openModal('materials-ai-generate-modal');
    Promise.all([
        loadAiGenerateCandidates('material', ''),
        loadAiGenerateCandidates('assignment', ''),
    ]).catch((error) => {
        setAiGenerateStatus(error.message || '候选上下文加载失败', 'error');
    });
    window.setTimeout(() => refs.aiGeneratePrompt?.focus(), 50);
}

async function submitAiGenerate() {
    if (state.aiGenerate.busy) return;
    refreshAiGenerateSourceGuidance();
    if (state.aiGenerate.blockedReason) {
        showToast(state.aiGenerate.blockedReason, 'warning');
        return;
    }
    if (state.aiGenerate.sourceBlockReason) {
        showToast(state.aiGenerate.sourceBlockReason, 'warning');
        return;
    }
    const count = getAiGenerateAttachmentCount();
    const prompt = refs.aiGeneratePrompt?.value?.trim() || '';
    if (!prompt && count <= 0) {
        showToast('请填写提示语，或至少关联一份附件', 'warning');
        refs.aiGeneratePrompt?.focus();
        return;
    }
    const formData = new FormData();
    formData.append('prompt', prompt);
    formData.append('document_group', refs.aiGenerateGroup?.value || 'teaching_material');
    formData.append('document_type', refs.aiGenerateType?.value || 'teaching_document');
    formData.append('existing_material_ids', JSON.stringify(Array.from(state.aiGenerate.selectedMaterials.keys())));
    formData.append('assignment_ids', JSON.stringify(Array.from(state.aiGenerate.selectedAssignments.keys())));
    state.aiGenerate.files.forEach((entry) => {
        formData.append('new_files', entry.file, entry.file.name);
    });
    if (state.currentParentId) {
        formData.append('parent_id', String(state.currentParentId));
    }

    setAiGenerateBusy(true);
    setAiGenerateStatus('AI 正在深度整理提示与关联附件，完成后会保存成新材料...', 'info');
    try {
        const result = await apiFetch('/api/materials/ai-generate', {
            method: 'POST',
            body: formData,
        });
        await recordMaterialPromptBestEffort(refs.aiGeneratePrompt, prompt);
        closeModal('materials-ai-generate-modal');
        showToast(result.message || 'AI 材料已生成', 'success', 5200);
        await loadLibrary(state.currentParentId, false);
        if (result.material?.id) {
            await openMaterialDetail(result.material.id);
        }
        if (result.viewer_url) {
            window.open(result.viewer_url, '_blank', 'noopener');
        }
    } catch (error) {
        setAiGenerateStatus(error.message || 'AI 材料生成失败', 'error');
    } finally {
        setAiGenerateBusy(false);
    }
}

function setAiRewriteStatus(message = '', type = 'info') {
    if (!refs.aiRewriteStatus) return;
    const normalizedMessage = String(message || '').trim();
    refs.aiRewriteStatus.hidden = !normalizedMessage;
    refs.aiRewriteStatus.className = `materials-ai-import-status materials-ai-import-status--${type}`;
    refs.aiRewriteStatus.textContent = normalizedMessage;
}

function setAiRewriteBusy(busy) {
    state.aiRewrite.busy = busy;
    if (refs.aiRewriteSubmitBtn) {
        refs.aiRewriteSubmitBtn.disabled = busy;
        refs.aiRewriteSubmitBtn.textContent = busy ? '处理中...' : '开始处理';
    }
    if (refs.aiRewritePrompt) refs.aiRewritePrompt.disabled = busy;
}

const AI_REWRITE_MODE_COPY = {
    regenerate: {
        title: 'AI重新生成材料',
        subtitle: '写下希望调整的方向；留空则基于原材料重新组织并生成新材料。',
        pendingLabel: 'AI 正在重新生成',
    },
    optimize: {
        title: 'AI优化排版',
        subtitle: '整理为排版规整的 Markdown 文档；改动限制默认“一般”。',
        pendingLabel: 'AI 正在优化排版',
    },
    polish: {
        title: 'AI深度润色',
        subtitle: '按材料意思深度重写；可选目标课堂让内容更贴合。',
        pendingLabel: 'AI 正在深度润色',
    },
};

function renderAiRewriteOfferingOptions() {
    if (!refs.aiRewriteOffering) return;
    const offerings = Array.isArray(config.offerings) ? config.offerings : [];
    refs.aiRewriteOffering.innerHTML = [
        '<option value="">不关联课堂，按通用教学标准润色</option>',
        ...offerings.map((offering) => `
            <option value="${escapeHtml(String(offering.id))}">
                ${escapeHtml(`${offering.course_name} / ${offering.class_name}${offering.semester ? ` · ${offering.semester}` : ''}`)}
            </option>
        `),
    ].join('');
}

async function openAiRewriteModal(mode = 'regenerate') {
    if (mode === 'polish' && !await ensureMaterialOfferingOptions()) return;
    if (!state.activeDetail) return;
    const normalizedMode = ['regenerate', 'optimize', 'polish'].includes(mode) ? mode : 'optimize';
    state.aiRewrite.mode = normalizedMode;
    state.aiRewrite.materialId = state.activeDetail.id;
    state.aiRewrite.materialName = state.activeDetail.name || '';
    const copy = AI_REWRITE_MODE_COPY[normalizedMode];
    if (refs.aiRewriteTitle) refs.aiRewriteTitle.textContent = copy.title;
    if (refs.aiRewriteSubtitle) refs.aiRewriteSubtitle.textContent = copy.subtitle;
    if (refs.aiRewriteStrictnessField) refs.aiRewriteStrictnessField.hidden = normalizedMode !== 'optimize';
    if (refs.aiRewriteStrictness) refs.aiRewriteStrictness.value = 'balanced';
    if (refs.aiRewriteOfferingField) refs.aiRewriteOfferingField.hidden = normalizedMode !== 'polish';
    if (normalizedMode === 'polish') {
        renderAiRewriteOfferingOptions();
    }
    if (refs.aiRewritePrompt) refs.aiRewritePrompt.value = '';
    setAiRewriteStatus('', 'info');
    setAiRewriteBusy(false);
    openModal('materials-ai-rewrite-modal');
    window.setTimeout(() => refs.aiRewritePrompt?.focus(), 50);
}

function submitAiRewrite() {
    if (state.aiRewrite.busy || !state.aiRewrite.materialId) return Promise.resolve();
    const materialId = state.aiRewrite.materialId;
    const materialName = state.aiRewrite.materialName || '材料';
    const mode = state.aiRewrite.mode || 'regenerate';
    const prompt = refs.aiRewritePrompt?.value || '';
    const strictness = refs.aiRewriteStrictness?.value || 'balanced';
    const offeringValue = mode === 'polish' ? (refs.aiRewriteOffering?.value || '') : '';
    const copy = AI_REWRITE_MODE_COPY[mode] || AI_REWRITE_MODE_COPY.optimize;

    // 立即回到列表页并展示“处理中”提示卡；请求在后台完成后扭转提示并刷新。
    closeModal('materials-ai-rewrite-modal');
    closeDetailModal();
    const pendingKey = `rewrite:${mode}:${materialId}:${Date.now()}`;
    addAiPendingTask(
        pendingKey,
        `${copy.pendingLabel}《${materialName}》`,
        'AI 正在深度思考处理材料，期间可继续其他操作，完成后会自动刷新列表。',
    );

    return apiFetch(`/api/materials/${materialId}/ai-rewrite`, {
        method: 'POST',
        body: {
            mode,
            prompt,
            strictness,
            class_offering_id: offeringValue ? Number(offeringValue) : null,
        },
        silent: true,
    }).then(async (result) => {
        finishAiPendingTask(pendingKey, { success: true });
        await recordMaterialPromptBestEffort(refs.aiRewritePrompt, prompt);
        showToast(result.message || 'AI 处理完成', 'success', 5200);
        await loadLibrary(state.currentParentId, false);
        if (result.viewer_url) {
            window.open(result.viewer_url, '_blank', 'noopener');
        }
    }).catch((error) => {
        finishAiPendingTask(pendingKey, {
            success: false,
            label: `《${materialName}》AI 处理失败`,
            message: error.message || 'AI 处理失败，请稍后重试。',
        });
        loadLibrary(state.currentParentId, false).catch(() => {});
    });
}

function toggleSelection(materialId, checked) {
    const normalizedId = Number(materialId);
    if (checked) {
        state.selectedIds.add(normalizedId);
    } else {
        state.selectedIds.delete(normalizedId);
    }
    renderList();
}

function getSelectedMaterialIds() {
    return Array.from(state.selectedIds);
}

async function openAssignModal() {
    if (!await ensureMaterialOfferingOptions()) return;
    if (!state.activeDetail || state.activeDetail.can_publish_to_classroom === false || !config.canAssign) return;
    refs.assignName.textContent = state.activeDetail.name;
    refs.assignOptions.innerHTML = config.offerings.map((item) => `<label class="materials-modal-option">
        <input data-lq-component="checkbox" class="lq-checkbox" type="checkbox" value="${Number(item.id)}">
        <div><strong>${escapeHtml(item.course_name)} / ${escapeHtml(item.class_name)}</strong>
        <div class="text-muted text-sm">${escapeHtml(item.semester || '未填写学期')}</div></div>
    </label>`).join('') || '<div class="materials-empty">暂无可分配课堂，请先在“开设课堂”中创建课堂。</div>';

    refs.assignOptions?.querySelectorAll('input[type="checkbox"]').forEach((checkbox) => {
        checkbox.checked = (state.activeDetail.assignments || []).some(
            (item) => [null, undefined, 'explicit', 'explicit_archive'].includes(item.publication_mode)
                && Number(item.class_offering_id) === Number(checkbox.value),
        );
    });

    // 重置 AI 分配状态
    setAiAssignBusy(false);
    if (refs.aiAssignResult) refs.aiAssignResult.hidden = true;
    if (refs.aiAssignList) refs.aiAssignList.innerHTML = '';
    if (refs.aiAssignSummary) refs.aiAssignSummary.textContent = '';
    updateAiButtonState();

    openModal('materials-assign-modal');
}

function updateAiButtonState() {
    if (!refs.assignAiBtn) return;
    const checkedCount = refs.assignOptions?.querySelectorAll('input[type="checkbox"]:checked').length || 0;
    refs.assignAiBtn.disabled = checkedCount === 0 || state._aiAssignBusy === true;
}

function setAiAssignBusy(busy) {
    state._aiAssignBusy = busy;
    const btn = refs.assignAiBtn;
    if (!btn) return;
    const contentEl = btn.querySelector('.materials-ai-btn-content');
    const loadingEl = btn.querySelector('.materials-ai-btn-loading');
    if (contentEl) contentEl.hidden = busy;
    if (loadingEl) loadingEl.hidden = !busy;
    btn.classList.toggle('materials-ai-btn--loading', busy);
    updateAiButtonState();
}

function renderAiAssignResult(assignments) {
    if (!refs.aiAssignResult || !refs.aiAssignList || !refs.aiAssignSummary) return;
    if (!assignments || !assignments.length) {
        refs.aiAssignSummary.textContent = '未找到匹配结果';
        refs.aiAssignList.innerHTML = '<div class="text-muted text-sm" style="padding:8px 0;">AI 未能将文档匹配到课次，请手动分配。</div>';
        refs.aiAssignResult.hidden = false;
        return;
    }

    const homeCount = assignments.filter((item) => item.target_type === 'home').length;
    const lessonCount = assignments.length - homeCount;
    refs.aiAssignSummary.textContent = homeCount
        ? `成功识别 ${homeCount} 个首页文档，并绑定 ${lessonCount} 个课次文档`
        : `成功绑定 ${lessonCount} 个文档到课次`;
    refs.aiAssignList.innerHTML = assignments.map((item) => {
        const confidence = String(item.confidence || 'medium').toLowerCase();
        const confidenceLabel = confidence === 'high' ? '高' : (confidence === 'low' ? '低' : '中');
        const pathFull = item.material_path || '';
        const pathShort = pathFull ? pathFull.split('/').slice(-2).join('/') : '';
        const orderIdx = item.order_index || 0;
        const sessionTitle = item.session_title || '';
        const isHome = item.target_type === 'home';
        return `
            <div class="materials-ai-assign-item">
                <span class="materials-ai-assign-path" title="${escapeHtml(pathFull)}">${escapeHtml(pathShort)}</span>
                <span class="materials-ai-assign-arrow">&rarr;</span>
                <span class="materials-ai-assign-session">
                    <strong>${isHome ? '首页' : `第${escapeHtml(String(orderIdx))}课`}</strong>
                    ${sessionTitle ? `<span class="materials-ai-assign-session-title">${escapeHtml(sessionTitle)}</span>` : ''}
                </span>
                <span class="materials-ai-confidence materials-ai-confidence--${escapeHtml(confidence)}">${escapeHtml(confidenceLabel)}</span>
            </div>
        `;
    }).join('');
    refs.aiAssignResult.hidden = false;
}

async function runAiAssign() {
    if (!state.activeDetail) {
        console.warn('[AI Assign] state.activeDetail is null, cannot proceed');
        showToast('请先选择一个材料', 'warning');
        return;
    }
    const materialId = state.activeDetail.id;
    const selectedOfferingIds = Array.from(
        refs.assignOptions?.querySelectorAll('input[type="checkbox"]:checked') || [],
    ).map((checkbox) => Number(checkbox.value));
    if (!selectedOfferingIds.length) {
        showToast('请先选择至少一个课堂', 'warning');
        return;
    }

    console.log(`[AI Assign] Starting for material ${materialId}, offerings:`, selectedOfferingIds);
    setAiAssignBusy(true);
    try {
        const result = await apiFetch(`/api/materials/${materialId}/ai-assign-sessions`, {
            method: 'POST',
            body: { class_offering_ids: selectedOfferingIds },
        });
        console.log('[AI Assign] API response:', result);
        showToast(result.message || 'AI 分配完成', 'success');
        renderAiAssignResult(result.assignments || []);
        // 刷新详情和列表以反映绑定变化
        await loadLibrary(state.currentParentId);
        if (state.activeDetail) {
            await loadMaterialDetail(state.activeDetail.id);
        }
    } catch (error) {
        // apiFetch 已自动展示错误 toast，此处仅做日志记录
        console.error('[AI Assign] Failed:', error);
    } finally {
        setAiAssignBusy(false);
    }
}

async function saveAssignments() {
    if (!state.activeDetail) return;
    const materialId = state.activeDetail.id;
    const selectedOfferingIds = Array.from(
        refs.assignOptions.querySelectorAll('input[type="checkbox"]:checked'),
    ).map((checkbox) => Number(checkbox.value));

    const result = await apiFetch(`/api/materials/${materialId}/assign`, {
        method: 'POST',
        body: { class_offering_ids: selectedOfferingIds },
    });
    showToast(result.message || '课堂分配已更新', 'success');
    closeModal('materials-assign-modal');
    await loadLibrary(state.currentParentId);
    await loadMaterialDetail(materialId);
}

async function runAiParse() {
    if (!state.activeDetail) return;
    const materialId = state.activeDetail.id;
    const result = await apiFetch(`/api/materials/${materialId}/ai-parse`, { method: 'POST' });
    showToast(result.message || 'AI 解析完成', 'success');
    await loadLibrary(state.currentParentId);
    await loadMaterialDetail(materialId);
}

async function updateActiveMaterialScope(scopeLevel) {
    if (!state.activeDetail || state.activeDetail.can_manage === false) return;
    const normalizedScope = ['private', 'classroom', 'department', 'college', 'school', 'public'].includes(scopeLevel) ? scopeLevel : 'private';
    const result = await apiFetch(`/api/materials/${state.activeDetail.id}/scope`, {
        method: 'PATCH',
        body: { scope_level: normalizedScope, expected_updated_at: state.activeDetail.updated_at || 'legacy' },
    });
    showToast(result.message || '材料开放范围已更新', 'success');
    await loadLibrary(state.currentParentId);
    await loadMaterialDetail(state.activeDetail.id);
}

async function refreshActiveWorkspace(materialId) {
    const targetId = Number(materialId || state.activeDetail?.id || 0);
    if (!targetId) return;
    if (isDetailModalOpen() && explorer.detail) {
        await explorer.refresh({ keepEditor: true });
    } else {
        await loadMaterialDetail(targetId);
    }
    await loadLibrary(state.currentParentId, false);
}

async function saveActiveMaterialProperties() {
    if (!state.activeDetail || state.activeDetail.can_manage === false) return;
    const material = state.activeDetail;
    const saveButton = refs.detail?.querySelector('[data-detail-action="save-properties"]');
    if (saveButton?.disabled) return;
    const nameInput = refs.detail?.querySelector('[data-property-name]');
    const scopeSelect = refs.detail?.querySelector('[data-property-scope]');
    const studentVisible = refs.detail?.querySelector('[data-property-student-visible]');
    const payload = {};
    const nextName = String(nameInput?.value || '').trim();
    if (nextName && nextName !== String(material.name || '')) {
        payload.name = nextName;
    }
    if (scopeSelect && scopeSelect.value !== String(material.scope_level || 'private')) {
        payload.scope_level = scopeSelect.value;
    }
    if (studentVisible && !studentVisible.disabled && studentVisible.checked !== (material.student_visible === true)) {
        payload.student_visible = studentVisible.checked;
    }
    if (!Object.keys(payload).length) {
        showToast('属性没有变化', 'info');
        return;
    }
    payload.expected_updated_at = material.updated_at || 'legacy';
    if (saveButton) saveButton.disabled = true;
    try {
        const result = await apiFetch(`/api/materials/${material.id}/attributes`, {
            method: 'PATCH',
            body: payload,
        });
        showToast(result.message || '材料属性已保存', 'success');
        if (state.activeDetail?.id === material.id) await refreshActiveWorkspace(material.id);
        else await loadLibrary(state.currentParentId, false);
    } finally {
        if (saveButton) saveButton.disabled = false;
    }
}

async function saveActiveMaterialContent() {
    // Editing now lives in the explorer (material_editors.js); legacy save buttons fall through to it.
    if (!state.activeDetail || !isDetailModalOpen()) return;
    const editor = refs.detail?.querySelector('[data-editor-save]');
    editor?.click();
}

function renderMaterialDeleteImpactItem(item = {}) {
    const primary = escapeHtml(item.primary || '未命名关联数据');
    const secondary = item.secondary
        ? `<span class="material-delete-impact-item__secondary">${escapeHtml(item.secondary)}</span>`
        : '';
    const meta = item.meta
        ? `<span class="material-delete-impact-item__meta">${escapeHtml(item.meta)}</span>`
        : '';
    const content = `
        <span class="material-delete-impact-item__copy">
            <strong>${primary}</strong>
            ${secondary}
            ${meta}
        </span>
        ${String(item.url || '').startsWith('/') ? '<span class="material-delete-impact-item__open" aria-hidden="true">↗</span>' : ''}
    `;
    if (String(item.url || '').startsWith('/')) {
        return `<a class="material-delete-impact-item" href="${escapeHtml(item.url)}" target="_blank" rel="noopener">${content}</a>`;
    }
    return `<div class="material-delete-impact-item">${content}</div>`;
}

function renderMaterialDeleteImpactGroup(group = {}) {
    const risk = ['unlink', 'preserve', 'delete'].includes(group.risk) ? group.risk : 'unlink';
    const riskLabel = risk === 'delete' ? '会删除记录' : (risk === 'preserve' ? '保留历史' : '解除关联');
    const items = Array.isArray(group.items) ? group.items : [];
    return `
        <section class="material-delete-impact-group is-${risk}">
            <header class="material-delete-impact-group__head">
                <span class="material-delete-impact-group__icon" aria-hidden="true"></span>
                <span class="material-delete-impact-group__title">
                    <strong>${escapeHtml(group.label || '关联数据')}</strong>
                    <small>${escapeHtml(group.effect || '')}</small>
                </span>
                <span class="material-delete-impact-group__count">${escapeHtml(String(group.count || 0))} 条</span>
                <span class="material-delete-impact-group__risk">${riskLabel}</span>
            </header>
            ${items.length ? `<div class="material-delete-impact-group__items">${items.map(renderMaterialDeleteImpactItem).join('')}</div>` : ''}
            ${group.has_more ? `<p class="material-delete-impact-group__more">仅展示部分关联项，共 ${escapeHtml(String(group.count || 0))} 条。</p>` : ''}
        </section>
    `;
}

function openMaterialDeleteImpactConfirm(material, impact) {
    return new Promise((resolve) => {
        let settled = false;
        const groups = Array.isArray(impact?.groups) ? impact.groups : [];
        const subtree = impact?.subtree || {};
        const destructiveCount = Number(impact?.destructive_reference_count || 0);
        const body = `
            <div class="material-delete-impact">
                <section class="material-delete-impact__summary">
                    <span class="material-delete-impact__eyebrow">删除前反向追踪</span>
                    <h4>${escapeHtml(material?.name || '未命名材料')}</h4>
                    <p>
                        找到 <strong>${escapeHtml(String(impact?.total_reference_count || 0))}</strong> 项业务关联。
                        系统会在同一事务中解除引用，再删除材料及其
                        ${escapeHtml(String(subtree.folder_count || 0))} 个文件夹、${escapeHtml(String(subtree.file_count || 0))} 个文件。
                        ${Number(subtree.registered_pack_count || 0) > 0 ? `其中 ${escapeHtml(String(subtree.registered_pack_count))} 个学习文档包将归档，登记与历史仍会保留。` : ''}
                    </p>
                </section>
                <div class="material-delete-impact__groups">
                    ${groups.map(renderMaterialDeleteImpactGroup).join('')}
                </div>
                <aside class="material-delete-impact__warning ${destructiveCount ? 'is-critical' : ''}">
                    <span aria-hidden="true">${destructiveCount ? '!' : 'i'}</span>
                    <p>${destructiveCount
                        ? `其中 ${escapeHtml(String(destructiveCount))} 条学生学习进度会随材料永久删除；AI 导入和生成任务历史仍会保留。`
                        : 'AI 导入和生成任务历史会保留，只清空指向本材料的关联；此材料本身删除后无法恢复。'
                    }</p>
                </aside>
            </div>
        `;
        const footer = `
            <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--ghost lq-btn--ghost" data-material-delete-cancel>取消</button>
            <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lp-btn lp-btn--danger lq-btn--destructive" data-material-delete-confirm autofocus>解除关联并删除</button>
        `;
        const settle = (value, close) => {
            if (settled) return;
            settled = true;
            resolve(value);
            close();
        };
        openProcessMaterialModal('删除材料与关联', body, {
            footerHtml: footer,
            wide: true,
            onMount: (overlay, close) => {
                overlay.querySelector('.lp-modal')?.classList.add('lp-modal--delete-impact');
                overlay.querySelector('[data-material-delete-cancel]')?.addEventListener('click', () => settle(false, close));
                overlay.querySelector('[data-material-delete-confirm]')?.addEventListener('click', () => settle(true, close));
            },
            onClose: () => {
                if (settled) return;
                settled = true;
                resolve(false);
            },
        });
    });
}

async function deleteActiveMaterial() {
    if (!state.activeDetail || state.materialDeleteBusy) return;
    state.materialDeleteBusy = true;
    const deleteButton = refs.detail?.querySelector('[data-detail-action="delete"]');
    const originalButtonText = deleteButton?.textContent || '删除';
    if (deleteButton) {
        deleteButton.disabled = true;
        deleteButton.textContent = '检查关联…';
    }
    try {
        const material = { ...state.activeDetail };
        const impactResult = await apiFetch(`/api/materials/${material.id}/delete-impact`, { silent: true });
        const impact = impactResult.impact || {};
        if (impact.structural_blocker) {
            showToast(String(impact.structural_blocker), 'error');
            return;
        }
        const hasReferences = Number(impact.total_reference_count || 0) > 0;
        const confirmed = hasReferences
            ? await openMaterialDeleteImpactConfirm(material, impact)
            : await openProcessMaterialConfirm({
                title: '删除材料',
                message: `确定删除材料“${material.name || '未命名材料'}”吗？`,
                detail: '删除后无法恢复，材料文件、过程预览与导出入口也会一并失效。'
                    + (Number(impact.subtree?.registered_pack_count || 0) > 0
                        ? `其中 ${impact.subtree.registered_pack_count} 个学习文档包将归档，登记与历史仍会保留。` : ''),
                confirmText: '删除',
                tone: 'danger',
            });
        if (!confirmed) return;
        if (deleteButton) deleteButton.textContent = '正在删除…';
        const deleteParams = new URLSearchParams();
        deleteParams.set('impact_token', String(impact.impact_token || ''));
        if (hasReferences) {
            deleteParams.set('unlink_references', 'true');
        }
        const deleteUrl = `/api/materials/${material.id}${deleteParams.toString() ? `?${deleteParams.toString()}` : ''}`;
        const result = await apiFetch(deleteUrl, { method: 'DELETE', silent: true });
        const unlinkedCount = Number(result.unlinked_reference_count || 0);
        showToast(
            unlinkedCount > 0 ? `${result.message || '材料已删除'}，已处理 ${unlinkedCount} 项关联` : (result.message || '材料已删除'),
            'success',
        );
        state.detailRequestId += 1;
        state.activeMaterialId = null;
        state.activeDetail = null;
        closeDetailModal();
        await loadLibrary(state.currentParentId);
    } finally {
        state.materialDeleteBusy = false;
        if (deleteButton?.isConnected) {
            deleteButton.disabled = false;
            deleteButton.textContent = originalButtonText;
        }
    }
}

function formatRepositoryCommandPreview(detail) {
    if (!detail) return '-';
    const updateCommand = detail.commands?.update || '-';
    const pushCommand = detail.commands?.commit_push || '-';
    return `更新：${updateCommand}\n提交 + 推送：${pushCommand}`;
}

function formatRepositorySyncSummary(syncSummary) {
    if (!syncSummary) return '等待执行';
    return `新增 ${syncSummary.inserted || 0} / 更新 ${syncSummary.updated || 0} / 删除 ${syncSummary.deleted || 0} / 未变化 ${syncSummary.unchanged || 0}`;
}

function getReadmeCandidateId(candidate) {
    return Number(candidate?.material_id || candidate?.id || 0);
}

function getReadmeCandidatePath(candidate) {
    return String(candidate?.relative_path || candidate?.material_path || candidate?.name || 'README.md');
}

function renderRepositoryAutoBindAssignments(assignments = []) {
    if (!assignments.length) {
        return '<div class="text-muted text-sm materials-repo-autobind-result">暂无新增课次绑定。</div>';
    }

    return `
        <div class="materials-ai-assign-list-scroll materials-repo-autobind-result">
            ${assignments.map((item) => {
                const confidence = String(item.confidence || 'medium').toLowerCase();
                const confidenceLabel = item.source === 'repository_ordinal' ? '按课次' : (confidence === 'high' ? '高' : (confidence === 'low' ? '低' : '中'));
                const isHome = item.target_type === 'home';
                const pathFull = item.material_path || '';
                const pathShort = pathFull ? pathFull.split('/').slice(-2).join('/') : 'README.md';
                const classroom = [item.course_name, item.class_name].filter(Boolean).join(' / ');
                return `
                    <div class="materials-ai-assign-item">
                        <span class="materials-ai-assign-path" title="${escapeHtml(pathFull)}">${escapeHtml(pathShort)}</span>
                        <span class="materials-ai-assign-arrow">&rarr;</span>
                        <span class="materials-ai-assign-session">
                            <strong>${isHome ? '首页' : `第${escapeHtml(String(item.order_index || ''))}次课`}</strong>
                            ${classroom ? `<span class="materials-ai-assign-session-title">${escapeHtml(classroom)}</span>` : ''}
                        </span>
                        <span class="materials-ai-confidence materials-ai-confidence--${escapeHtml(confidence)}">${escapeHtml(confidenceLabel)}</span>
                    </div>
                `;
            }).join('')}
        </div>
    `;
}

function renderRepositoryAutoBindPanel() {
    if (!refs.repositoryAutoBindPanel || !refs.repositoryAutoBindList || !refs.repositoryAutoBindSummary) return;
    const candidates = Array.isArray(state.repository.autoBindCandidates)
        ? state.repository.autoBindCandidates.filter((item) => getReadmeCandidateId(item) > 0)
        : [];
    const result = state.repository.autoBindResult;

    if (!candidates.length && !result) {
        refs.repositoryAutoBindPanel.hidden = true;
        return;
    }

    refs.repositoryAutoBindPanel.hidden = false;
    if (result && !candidates.length) {
        refs.repositoryAutoBindSummary.textContent = result.message || '自动绑定已完成';
        refs.repositoryAutoBindList.innerHTML = renderRepositoryAutoBindAssignments(result.assignments || []);
    } else {
        refs.repositoryAutoBindSummary.textContent = [result?.message, `有 ${candidates.length} 个入口文档需要检查课次`].filter(Boolean).join('；');
        refs.repositoryAutoBindList.innerHTML = candidates.map((candidate) => {
            const status = candidate.change_status === 'inserted' ? '新增' : '待匹配';
            const path = getReadmeCandidatePath(candidate);
            return `
                <div class="materials-repo-autobind-item">
                    <span class="materials-type-pill">${escapeHtml(status)}</span>
                    <strong title="${escapeHtml(path)}">${escapeHtml(path)}</strong>
                    <span class="text-muted text-sm">学习文档</span>
                </div>
            `;
        }).join('');
    }

    if (refs.repositoryAutoBindRunBtn) {
        refs.repositoryAutoBindRunBtn.disabled = state.repository.busy
            || state.repository.autoBindBusy
            || !candidates.length;
        refs.repositoryAutoBindRunBtn.textContent = state.repository.autoBindBusy ? 'AI 识别中...' : 'AI 识别并绑定';
    }
    if (refs.repositoryAutoBindDismissBtn) {
        refs.repositoryAutoBindDismissBtn.disabled = state.repository.autoBindBusy;
        refs.repositoryAutoBindDismissBtn.hidden = !candidates.length;
    }
}

function setRepositoryAutoBindBusy(busy) {
    state.repository.autoBindBusy = busy;
    renderRepositoryAutoBindPanel();
}

function setRepositoryBusy(busy, statusText = '') {
    state.repository.busy = busy;
    if (statusText) {
        refs.repositoryStatus.textContent = statusText;
    }
    const detail = state.repository.detail;
    refs.repositoryUpdateBtn.disabled = busy || !detail || !detail.can_update;
    refs.repositoryPushBtn.disabled = busy || !detail || !detail.can_commit_push;
    refs.repositoryCommandRunBtn.disabled = busy || !detail;
    refs.repositoryAuthBtn.disabled = busy || !detail || !detail.credential_supported;
    refs.repositoryCredentialSaveBtn.disabled = busy || !detail || !detail.credential_supported;
    refs.repositoryCommandInput.disabled = busy || !detail;
    renderRepositoryAutoBindPanel();
}

function renderRepositoryModal() {
    const detail = state.repository.detail;
    if (!detail) return;

    refs.repositoryName.textContent = detail.name || '-';
    refs.repositoryPath.textContent = detail.material_path || '-';
    refs.repositoryProvider.textContent = detail.provider || 'Git';
    refs.repositoryRemoteName.textContent = detail.remote_url || '未识别远程地址';
    refs.repositoryBranch.textContent = detail.default_branch || detail.head_branch || '未识别分支';
    refs.repositoryProtocol.textContent = detail.remote_protocol || '未识别协议';
    refs.repositoryCredentialState.textContent = detail.credential_saved ? '已保存' : '未保存';
    refs.repositoryCredentialUser.textContent = detail.credential_username || '未填写';
    refs.repositoryCommandPreview.textContent = formatRepositoryCommandPreview(detail);
    refs.repositoryOutput.textContent = state.repository.lastOutput || '暂无输出';
    refs.repositoryStatus.textContent = state.repository.lastStatus === 'idle' ? '就绪' : state.repository.lastStatus;
    refs.repositorySyncSummary.textContent = state.repository.lastSyncSummary || '等待执行';
    refs.repositoryCommandInput.placeholder = '例如：git status -sb';
    setRepositoryBusy(state.repository.busy, refs.repositoryStatus.textContent);
}

async function refreshRepositoryState() {
    if (!state.repository.materialId) return;
    const requestId = state.repository.requestId;
    const data = await apiFetch(`/api/materials/${state.repository.materialId}/repository`, { silent: true });
    if (requestId !== state.repository.requestId) return;
    state.repository.detail = data.repository;
    renderRepositoryModal();
}

async function openRepositoryModal(materialId) {
    const requestId = ++state.repository.requestId;
    const data = await apiFetch(`/api/materials/${materialId}/repository`, { silent: true });
    if (requestId !== state.repository.requestId) return;
    state.repository.materialId = materialId;
    state.repository.detail = data.repository;
    state.repository.pendingAction = null;
    state.repository.lastStatus = '就绪';
    state.repository.lastOutput = '暂无输出';
    state.repository.lastSyncSummary = '等待执行';
    state.repository.autoBindBusy = false;
    state.repository.busy = false;
    state.repository.autoBindCandidates = [];
    state.repository.autoBindResult = null;
    renderRepositoryModal();
    openModal('materials-repository-modal');
}

function setRepositoryCredentialInputsActive(active) {
    if (refs.repositoryCredentialUsername) {
        refs.repositoryCredentialUsername.disabled = !active;
        if (!active) refs.repositoryCredentialUsername.value = '';
    }
    if (refs.repositoryCredentialSecret) {
        if (!active) refs.repositoryCredentialSecret.value = '';
        refs.repositoryCredentialSecret.type = active ? 'password' : 'text';
        refs.repositoryCredentialSecret.disabled = !active;
    }
}

function rejectUnfocusedIdentityAutofill() {
    if (!refs.searchInput || document.activeElement === refs.searchInput) return false;
    const candidate = normalizeKeyword(refs.searchInput.value);
    if (!shouldIgnoreInitialKeyword(candidate)) return false;
    refs.searchInput.value = state.filters.keyword;
    if (refs.searchClearBtn) refs.searchClearBtn.hidden = !state.filters.keyword;
    return true;
}

function openRepositoryCredentialModal() {
    const detail = state.repository.detail;
    if (!detail) return;
    setRepositoryCredentialInputsActive(Boolean(detail.credential_supported));
    refs.repositoryCredentialRemote.textContent = detail.remote_url || '未识别远程地址';
    refs.repositoryCredentialHost.textContent = detail.remote_host || detail.remote_protocol || '-';
    refs.repositoryCredentialUsername.value = detail.credential_supported ? (detail.credential_username || '') : '';
    refs.repositoryCredentialSecret.value = '';
    refs.repositoryCredentialAuthMode.value = 'password';
    refs.repositoryCredentialHint.textContent = detail.credential_supported
        ? '仅支持 HTTP / HTTPS 远程仓库的表单凭据。'
        : '当前远程仓库不是 HTTP / HTTPS，请优先配置 SSH Key。';
    openModal('materials-repository-credential-modal');
    const modalOverlay = refs.repositoryCredentialModal;
    const handle = modalOverlay && document[Symbol.for('lanshare.ui.modal-bridge.v1')]?.handles.get(modalOverlay);
    if (handle) {
        const disarmOnExit = () => {
            modalOverlay.classList.remove('show');
            modalOverlay.style.display = 'none';
            setRepositoryCredentialInputsActive(false);
        };
        handle.update({ onClose: disarmOnExit, onDestroy: disarmOnExit });
    }
}

async function refreshRepositoryAffectedViews(materialId = state.repository.materialId, { isCurrent = () => true } = {}) {
    const currentParentId = state.currentParentId;
    // The explorer tree is a separate snapshot from the library list. Refresh
    // it even when Git reports "Already up to date" so missed files recover.
    if (isDetailModalOpen() && explorer.detail) {
        await explorer.refresh({ keepEditor: true }).catch(() => {});
        if (!isCurrent()) return;
    }
    const canRefreshLibrary = () => isCurrent() && state.currentParentId === currentParentId;
    if (!canRefreshLibrary()) return;
    try {
        await loadLibrary(currentParentId, false, { isCurrent: canRefreshLibrary });
    } catch (error) {
        if (!canRefreshLibrary()) return;
        if (error.status !== 404) throw error;
        await loadLibrary(null, false, { isCurrent: canRefreshLibrary });
    }
}

/** Card-level one-click Git update with inline progress and a compact report. */
async function runCardGitUpdate(item) {
    const id = Number(item?.id);
    if (!id || state.cardSync.get(id)?.running) return;
    state.cardSync.set(id, { running: true, result: null, progress: null });
    renderList();
    const run = startRepositoryUpdate(id, {
        onProgress: (progress) => {
            const current = state.cardSync.get(id);
            if (!current?.running) return;
            current.progress = progress;
            paintCardSyncProgress(refs.listBody, id, progress);
        },
    });
    try {
        const result = await run.promise;
        state.cardSync.set(id, { running: false, result });
        const tone = result.status === 'success' ? 'success' : (result.status === 'auth_required' ? 'warning' : 'error');
        showToast([result.message, result.learning_bindings?.message].filter(Boolean).join('；'), tone, 5200);
        if (result.status === 'auth_required') {
            await openRepositoryModal(id).catch(() => {});
            state.repository.pendingAction = { action: 'update', command: '' };
            if (result.credential_supported) openRepositoryCredentialModal();
        }
        await refreshRepositoryAffectedViews(id);
    } catch (error) {
        state.cardSync.set(id, { running: false, result: { status: 'failed', message: error.message || '仓库更新失败', sync_summary: {} } });
        showToast(error.message || '仓库更新失败', 'error');
        renderList();
    }
}

function closeCardMenu() {
    state.cardMenu?.destroy();
    state.cardMenu = null;
}

function openCardMenu(item, anchor, { focus = 'first' } = {}) {
    if (state.cardMenu?.trigger === anchor) return; // Existing binding handled this click.
    closeCardMenu();
    const canManage = item.can_manage !== false;
    const entries = [
        { action: 'explore', label: '在资源管理器中打开' },
        item.preview_url ? { action: 'open-external', label: '新标签打开', href: item.preview_url, target: '_blank' } : null,
        isGitRepository(item) && item.parent_id == null && canManage ? { action: 'repository', label: 'Git 仓库控制台' } : null,
        item.lessondoc_pack && canManage ? { action: 'lessondoc-manage', label: '管理课次' } : null,
        config.canAssign && item.can_publish_to_classroom !== false ? { action: 'assign-card', label: '分配课堂' } : null,
        canManage && config.canAssign && (item.is_markdown || isRenderable(item)) ? { action: 'bind-card', label: '绑定课次 / 首页' } : null,
        canManage ? { action: 'move-card', label: '移动到…' } : null,
        { action: 'copy-card', label: '复制到…' },
        item.node_type === 'file' && item.download_allowed !== false ? { action: 'download', label: '下载', href: `/materials/download/${Number(item.id)}`, target: '_blank' } : null,
        canManage ? { action: 'delete-card', label: '删除', danger: true } : null,
    ].filter(Boolean);
    state.cardMenu = createMaterialMenu(anchor, {
        label: `${item.name || '材料'}的操作`, items: entries,
        onAction: action => runCardAction(action, item),
        onError: error => showToast(error.message || '操作失败', 'error'),
    });
    state.cardMenu.open({ focus });
}

async function runCardAction(action, item) {
    const materialId = Number(item.id);
    if (action === 'explore') return openMaterialDetail(materialId);
    if (action === 'open-external') {
        if (item.preview_url) window.open(item.preview_url, '_blank', 'noopener');
        return undefined;
    }
    if (action === 'git-update') return runCardGitUpdate(item);
    if (action === 'repository') {
        state.activeMaterialId = materialId;
        renderList();
        return openRepositoryModal(materialId);
    }
    if (action === 'lessondoc-manage') return openLessonDocManager(item.lessondoc_pack?.pack_id);
    if (action === 'download') return downloadByIds([materialId]);
    if (action === 'assign-card') {
        await loadMaterialDetail(materialId);
        return openAssignModal();
    }
    if (action === 'bind-card') {
        await loadMaterialDetail(materialId);
        return openBindModal();
    }
    if (action === 'move-card') {
        openTransferModal('move', [materialId], { sourceHint: item });
        return undefined;
    }
    if (action === 'copy-card') {
        openTransferModal('copy', [materialId], { sourceHint: item });
        return undefined;
    }
    if (action === 'delete-card') {
        await loadMaterialDetail(materialId);
        return deleteActiveMaterial();
    }
    return undefined;
}

async function executeRepositoryAction(action, command = '') {
    if (!state.repository.materialId || !state.repository.detail) return;
    if (action === 'custom' && !String(command || '').trim()) {
        showToast('请输入 Git 命令', 'warning');
        refs.repositoryCommandInput.focus();
        return;
    }
    const materialId = state.repository.materialId;
    const requestId = ++state.repository.requestId;
    const isCurrent = () => requestId === state.repository.requestId && materialId === state.repository.materialId;

    const busyText = action === 'update'
        ? '更新中'
        : (action === 'commit_push' ? '提交并推送中' : '执行命令中');
    setRepositoryBusy(true, busyText);

    try {
        const result = await apiFetch(`/api/materials/${materialId}/repository/command`, {
            method: 'POST',
            body: { action, command },
            silent: true,
        });
        if (!isCurrent()) return;

        state.repository.detail = result.repository || state.repository.detail;
        state.repository.autoBindResult = result.learning_bindings || null;
        state.repository.autoBindCandidates = (
            action === 'update' && result.status === 'success' && Array.isArray(result.readme_candidates)
        )
            ? result.readme_candidates
            : [];
        state.repository.lastStatus = result.status === 'success'
            ? '执行成功'
            : (result.status === 'auth_required' ? '需要登录' : '执行失败');
        state.repository.lastOutput = result.combined_output || '暂无输出';
        state.repository.lastSyncSummary = formatRepositorySyncSummary(result.sync_summary);
        renderRepositoryModal();

        await refreshRepositoryAffectedViews(materialId, { isCurrent });
        if (!isCurrent()) return;

        if (result.status === 'auth_required') {
            state.repository.pendingAction = { action, command };
            showToast(result.message || '远程仓库需要认证后才能继续', 'warning');
            if (result.credential_supported) {
                openRepositoryCredentialModal();
            }
            return;
        }

        state.repository.pendingAction = null;
        showToast(
            [result.message || (result.status === 'success' ? '仓库操作完成' : '仓库操作失败'),
                result.learning_bindings?.message].filter(Boolean).join('；'),
            result.status === 'success' ? 'success' : 'error',
        );
        if (state.repository.autoBindCandidates.length) {
            showToast(`另有 ${state.repository.autoBindCandidates.length} 个入口文档无法确定课次，可在绑定面板中检查`, 'info', 5200);
            renderRepositoryAutoBindPanel();
        }
    } catch (error) {
        if (!isCurrent()) return;
        state.repository.lastStatus = '执行失败';
        state.repository.lastOutput = error.message || '暂无输出';
        renderRepositoryModal();
        showToast(error.message || '仓库操作失败', 'error');
    } finally {
        if (isCurrent()) setRepositoryBusy(false, state.repository.lastStatus);
    }
}

async function runRepositoryAutoBind() {
    if (!state.repository.materialId) return;
    const candidateIds = (state.repository.autoBindCandidates || [])
        .map(getReadmeCandidateId)
        .filter((id) => id > 0);
    if (!candidateIds.length) {
        showToast('没有可自动绑定的 README 候选', 'warning');
        return;
    }

    setRepositoryAutoBindBusy(true);
    try {
        const result = await apiFetch(`/api/materials/${state.repository.materialId}/repository/auto-bind-readmes`, {
            method: 'POST',
            body: { candidate_material_ids: candidateIds },
            silent: true,
        });
        state.repository.autoBindResult = result;
        state.repository.autoBindCandidates = [];
        renderRepositoryAutoBindPanel();
        showToast(result.message || 'README 自动绑定完成', 'success', 5200);
        await refreshRepositoryAffectedViews();
        await refreshRepositoryState();
        renderRepositoryAutoBindPanel();
    } catch (error) {
        showToast(error.message || 'README 自动绑定失败，请稍后重试或手动绑定', 'error');
    } finally {
        setRepositoryAutoBindBusy(false);
    }
}

async function saveRepositoryCredential() {
    if (state.repository.busy) return;
    const detail = state.repository.detail;
    if (!detail) return;
    if (!detail.credential_supported) {
        showToast('当前仓库不支持表单凭据，请改用 SSH Key', 'warning');
        return;
    }

    const username = refs.repositoryCredentialUsername.value.trim();
    const secret = refs.repositoryCredentialSecret.value.trim();
    const authMode = refs.repositoryCredentialAuthMode.value;
    if (!secret) {
        showToast('请输入密码或访问令牌', 'warning');
        refs.repositoryCredentialSecret.focus();
        return;
    }

    setRepositoryBusy(true, '保存凭据中');

    try {
        const result = await apiFetch(`/api/materials/${state.repository.materialId}/repository/credentials`, {
            method: 'POST',
            body: {
                username,
                secret,
                auth_mode: authMode,
            },
            silent: true,
        });

        await closeModal('materials-repository-credential-modal');
        setRepositoryCredentialInputsActive(false);
        await refreshRepositoryState();
        showToast(result.message || '仓库凭据已保存', 'success');

        const pendingAction = state.repository.pendingAction;
        if (pendingAction) {
            state.repository.pendingAction = null;
            await executeRepositoryAction(pendingAction.action, pendingAction.command);
            return;
        }

        state.repository.lastStatus = '凭据已保存';
        renderRepositoryModal();
    } catch (error) {
        showToast(error.message || '保存凭据失败', 'error');
    } finally {
        setRepositoryBusy(false, state.repository.lastStatus);
    }
}

function setModalStatus(statusEl, message = '', type = 'info') {
    if (!statusEl) return;
    const normalizedMessage = String(message || '').trim();
    statusEl.hidden = !normalizedMessage;
    statusEl.className = `materials-ai-import-status materials-ai-import-status--${type}`;
    statusEl.textContent = normalizedMessage;
}

async function loadFolderOptions(select, { excludeSubtreeOf = null, excludeSubtreeIds = null, selectedId = null, rootLabel = '材料库根目录' } = {}) {
    if (!select) return false;
    const requestId = (select.materialsFolderRequestId || 0) + 1;
    select.materialsFolderRequestId = requestId;
    select.innerHTML = '<option value="">正在加载目录...</option>';
    const params = new URLSearchParams();
    if (excludeSubtreeOf) params.set('exclude_subtree_of', String(excludeSubtreeOf));
    const normalizedExcludeIds = Array.isArray(excludeSubtreeIds)
        ? excludeSubtreeIds.map((id) => Number(id)).filter((id) => Number.isInteger(id) && id > 0)
        : [];
    if (normalizedExcludeIds.length) params.set('exclude_subtree_ids', normalizedExcludeIds.join(','));
    const result = await apiFetch(`/api/materials/folder-options${params.toString() ? `?${params.toString()}` : ''}`, {
        method: 'GET',
        silent: true,
    });
    if (select.materialsFolderRequestId !== requestId) return false;
    const folders = (result.folders || []).filter((folder) => !folder?.node_type || folder.node_type === 'folder');
    select.materialsFolders = folders;
    const optionHtml = folders.map((folder) => {
        const indent = '&nbsp;&nbsp;'.repeat(Math.min(Number(folder.depth) || 0, 8));
        return `<option value="${escapeHtml(String(folder.id))}" data-revision="${escapeHtml(folder.updated_at || 'legacy')}" title="${escapeHtml(folder.material_path)}">${indent}${escapeHtml(folder.name)}</option>`;
    }).join('');
    select.innerHTML = `<option value="">${escapeHtml(rootLabel)}</option>${optionHtml}`;
    const desired = selectedId ? String(selectedId) : '';
    select.value = folders.some((folder) => String(folder.id) === desired) ? desired : '';
    return true;
}

function setCreateMenuOpen(open) {
    const dropdown = refs.createDropdown || document.getElementById('materials-create-dropdown');
    const button = refs.createMenuBtn || document.getElementById('materials-create-menu-btn');
    if (!dropdown || !button) return;
    if (open) headerMenus.create?.open();
    else void headerMenus.create?.close();
}

function openCreateNodeModal(type, parentId = state.currentParentId, { fromWorkspace = false } = {}) {
    state.createNode.type = type === 'file' ? 'file' : 'folder';
    state.createNode.busy = false;
    state.createNode.parentId = parentId ?? null;
    state.createNode.fromWorkspace = Boolean(fromWorkspace);
    const isFile = state.createNode.type === 'file';
    if (refs.createNodeTitle) refs.createNodeTitle.textContent = isFile ? '新建文档' : '新建文件夹';
    if (refs.createNodeSubtitle) {
        refs.createNodeSubtitle.textContent = isFile
            ? '创建一个 Markdown 材料文档，创建后可直接在线编辑。'
            : '空文件夹可继续在里面新建子文件夹和材料文档。';
    }
    if (refs.createNodeNameLabel) refs.createNodeNameLabel.textContent = isFile ? '文档名称' : '文件夹名称';
    if (refs.createNodeName) {
        refs.createNodeName.value = '';
        refs.createNodeName.placeholder = isFile ? '例如：第4次课讲义（自动加 .md）' : '例如：第4次课';
    }
    if (refs.createNodeHint) {
        refs.createNodeHint.textContent = isFile
            ? '文档会保存为 Markdown（.md）格式；开放范围随所在最外层文件夹。'
            : '开放范围随所在最外层文件夹；顶层文件夹默认私有，可在属性中调整。';
    }
    if (refs.createNodeSubmitBtn) {
        refs.createNodeSubmitBtn.disabled = false;
        refs.createNodeSubmitBtn.textContent = '创建';
    }
    setModalStatus(refs.createNodeStatus, '', 'info');
    openModal('materials-create-node-modal');
    loadFolderOptions(refs.createNodeLocation, { selectedId: state.createNode.parentId }).catch((error) => {
        setModalStatus(refs.createNodeStatus, error.message || '目录加载失败', 'error');
    });
    window.setTimeout(() => refs.createNodeName?.focus(), 50);
}

async function submitCreateNode() {
    if (state.createNode.busy) return;
    const name = String(refs.createNodeName?.value || '').trim();
    if (!name) {
        showToast('请填写名称', 'warning');
        refs.createNodeName?.focus();
        return;
    }
    const isFile = state.createNode.type === 'file';
    const locationValue = refs.createNodeLocation?.value || '';
    const parentId = locationValue ? Number(locationValue) : null;
    state.createNode.busy = true;
    if (refs.createNodeSubmitBtn) {
        refs.createNodeSubmitBtn.disabled = true;
        refs.createNodeSubmitBtn.textContent = '创建中...';
    }
    try {
        const endpoint = isFile ? '/api/materials/files' : '/api/materials/folders';
        const result = await apiFetch(endpoint, {
            method: 'POST',
            body: { name, parent_id: parentId },
        });
        closeModal('materials-create-node-modal');
        showToast(result.message || '创建成功', 'success');
        if (state.createNode.fromWorkspace && result.material?.id) {
            await loadLibrary(state.currentParentId, false);
            if (isDetailModalOpen() && explorer.detail) {
                await explorer.refresh({ keepEditor: false });
                await explorer.select(result.material.id);
            } else {
                await loadMaterialDetail(result.material.id);
            }
        } else if (isFile && result.viewer_url) {
            await loadLibrary(parentId ?? state.currentParentId, false);
            window.open(result.viewer_url, '_blank', 'noopener');
        } else {
            await loadLibrary(parentId ?? state.currentParentId, false);
        }
    } catch (error) {
        setModalStatus(refs.createNodeStatus, error.message || '创建失败', 'error');
    } finally {
        state.createNode.busy = false;
        if (refs.createNodeSubmitBtn) {
            refs.createNodeSubmitBtn.disabled = false;
            refs.createNodeSubmitBtn.textContent = '创建';
        }
    }
}

function getTransferFilteredFolders() {
    const move = state.move || {};
    const allFolders = (Array.isArray(move.folders) ? move.folders : [])
        .filter((folder) => folder && (!folder.node_type || folder.node_type === 'folder'));
    const scopeMode = move.scopeMode || 'root-folders';
    if (scopeMode === 'root') return [];
    const keyword = String(move.keyword || '').replace(/\s+/g, ' ').trim().toLowerCase();
    const kindFilter = move.kindFilter || 'all';
    return allFolders.filter((folder) => {
        const isRoot = Boolean(folder.is_root || folder.parent_id == null || Number(folder.depth || 0) === 0);
        if (scopeMode === 'root-folders' && !isRoot) return false;
        if (kindFilter === 'learning' && folder.is_postclass) return false;
        if (kindFilter === 'plain' && (folder.is_postclass || folder.is_git_repository)) return false;
        if (keyword) {
            const nameMatch = String(folder.name || '').toLowerCase().includes(keyword);
            const pathMatch = scopeMode === 'all-folders'
                && String(folder.material_path || '').toLowerCase().includes(keyword);
            if (!nameMatch && !pathMatch) return false;
        }
        return true;
    });
}

function getTransferMoveBlockInfo() {
    const move = state.move || {};
    const preflight = move.preflight;
    if (!preflight) return { blocked: false, reason: '', isBinding: false, canUnbind: false, canSwitchToCopy: false };
    const items = Array.isArray(preflight.items) ? preflight.items : [];
    const effectiveItems = items.filter((item) => !item.covered_by_ancestor);
    const canCopyAll = preflight.can_copy_all !== false;
    if (move.mode !== 'move') {
        if (!canCopyAll) {
            return {
                blocked: true,
                reason: '所选材料包含无法复制的内部条目，请取消勾选后再试。',
                isBinding: false,
                canUnbind: false,
                canSwitchToCopy: false,
            };
        }
        return { blocked: false, reason: '', isBinding: false, canUnbind: false, canSwitchToCopy: false };
    }
    if (preflight.any_bound_to_classroom) {
        const boundIds = new Set((preflight.bound_items || []).map((entry) => Number(entry.id)));
        const manageableBound = effectiveItems
            .filter((item) => boundIds.has(Number(item.id)))
            .every((item) => item.can_manage !== false);
        return {
            blocked: true,
            reason: '所选文件夹或内部文件已绑定课堂，请先解除课堂绑定后再移动，否则只能复制。',
            isBinding: true,
            canUnbind: manageableBound && boundIds.size > 0,
            canSwitchToCopy: canCopyAll,
        };
    }
    if (preflight.mixed_owners) {
        return {
            blocked: true,
            reason: '所选材料分属不同教师，无法一起移动；可改用“复制到”将其复制到您的目录中。',
            isBinding: false,
            canUnbind: false,
            canSwitchToCopy: canCopyAll,
        };
    }
    const unmanageable = effectiveItems.filter((item) => item.can_manage === false);
    if (unmanageable.length > 0) {
        const message = effectiveItems.length === 1
            ? '材料已无法管理，请关闭后刷新列表。'
            : `包含 ${unmanageable.length} 项只读共享材料，无法移动；可改用“复制到”保存到您的目录。`;
        return {
            blocked: true,
            reason: message,
            isBinding: false,
            canUnbind: false,
            canSwitchToCopy: canCopyAll,
        };
    }
    const structural = effectiveItems.find((item) => item.structural_blocker);
    if (structural) {
        return {
            blocked: true,
            reason: String(structural.structural_blocker),
            isBinding: false,
            canUnbind: false,
            canSwitchToCopy: canCopyAll,
        };
    }
    if (preflight.can_move_all === false) {
        return {
            blocked: true,
            reason: '所选材料暂不支持移动，请检查权限与状态。',
            isBinding: false,
            canUnbind: false,
            canSwitchToCopy: canCopyAll,
        };
    }
    return { blocked: false, reason: '', isBinding: false, canUnbind: false, canSwitchToCopy: false };
}

function renderTransferSourceSummary() {
    const move = state.move || {};
    const preflightItems = Array.isArray(move.preflight?.items)
        ? move.preflight.items.filter((item) => !item.covered_by_ancestor)
        : [];
    const ids = Array.isArray(move.materialIds) ? move.materialIds : [];
    const fallbackItems = ids.map((id) => {
        const fromList = (Array.isArray(state.items) ? state.items : []).find((entry) => Number(entry.id) === Number(id));
        if (fromList) return fromList;
        if (state.activeDetail && Number(state.activeDetail.id) === Number(id)) return state.activeDetail;
        return { id, name: move.materialName || `材料 #${id}`, material_path: '', node_type: 'file' };
    });
    const displayItems = preflightItems.length ? preflightItems : fallbackItems;
    const isBatch = displayItems.length > 1;
    if (refs.moveSourceLabel) {
        refs.moveSourceLabel.textContent = isBatch
            ? `已选择 ${displayItems.length} 项材料`
            : '当前材料';
    }
    if (refs.moveName) {
        if (!displayItems.length) {
            refs.moveName.textContent = move.materialName || '-';
        } else if (isBatch) {
            const folderCount = displayItems.filter((item) => item.node_type === 'folder').length;
            const fileCount = displayItems.length - folderCount;
            const parts = [];
            if (folderCount) parts.push(`${folderCount} 个文件夹`);
            if (fileCount) parts.push(`${fileCount} 个文件`);
            refs.moveName.textContent = `共 ${displayItems.length} 项（${parts.join('、') || '材料'}）`;
        } else {
            refs.moveName.textContent = displayItems[0].name || move.materialName || '-';
        }
    }
    if (refs.movePath) {
        if (isBatch) {
            const coveredCount = Array.isArray(move.preflight?.items)
                ? move.preflight.items.filter((item) => item.covered_by_ancestor).length
                : 0;
            refs.movePath.textContent = coveredCount > 0
                ? `已自动合并 ${coveredCount} 项位于所选文件夹内的子项，将保持完整目录结构。`
                : '将保持所选文件夹与内部文件的原有目录结构完整迁移或复制。';
        } else {
            const first = displayItems[0];
            const scopeTag = first?.scope_label ? ` · 当前权限：${first.scope_label}` : '';
            refs.movePath.textContent = `${first?.material_path || '-'}${scopeTag}`;
        }
    }
    if (refs.moveSourceChips) {
        if (!isBatch) {
            refs.moveSourceChips.hidden = true;
            refs.moveSourceChips.innerHTML = '';
        } else {
            const visible = displayItems.slice(0, 6);
            const overflow = displayItems.length - visible.length;
            refs.moveSourceChips.hidden = false;
            refs.moveSourceChips.innerHTML = visible.map((item) => (
                `<span data-lq-component="chip" class="lq-chip lq-chip--sm" title="${escapeHtml(item.material_path || item.name || '')}">${escapeHtml(item.node_type === 'folder' ? '📁 ' : '📄 ')}${escapeHtml(item.name || '')}</span>`
            )).join('') + (overflow > 0
                ? `<span data-lq-component="chip" class="lq-chip lq-chip--sm">+${escapeHtml(String(overflow))} 项</span>`
                : '');
        }
    }
}

function renderTransferBindingAlert() {
    if (!refs.moveBindingBox) return;
    const move = state.move || {};
    const block = getTransferMoveBlockInfo();
    if (!block.blocked) {
        refs.moveBindingBox.hidden = true;
        return;
    }
    refs.moveBindingBox.hidden = false;
    if (refs.moveBindingTitle) {
        refs.moveBindingTitle.textContent = block.isBinding
            ? '所选文件夹或内部文件已绑定课堂，无法直接移动'
            : (move.mode === 'move' ? '当前选择暂无法移动' : '当前选择暂无法复制');
    }
    if (refs.moveBindingDesc) {
        refs.moveBindingDesc.textContent = block.reason;
    }
    if (refs.moveBindingDetail) {
        if (block.isBinding) {
            const boundItems = Array.isArray(move.preflight?.bound_items) ? move.preflight.bound_items : [];
            refs.moveBindingDetail.hidden = !boundItems.length;
            refs.moveBindingDetail.innerHTML = boundItems.map((entry) => {
                const classrooms = (entry.classrooms || [])
                    .map((cls) => {
                        const types = Array.isArray(cls.binding_types) && cls.binding_types.length
                            ? `（${cls.binding_types.join(' / ')}）`
                            : '';
                        return `${cls.label || `课堂 #${cls.class_offering_id}`}${types}`;
                    })
                    .join('、');
                const innerNodes = (entry.bound_nodes || []).filter((node) => Number(node.id) !== Number(entry.id));
                const innerText = innerNodes.length
                    ? `含内部已绑定文件：${innerNodes.slice(0, 3).map((node) => node.name || node.material_path).join('、')}${innerNodes.length > 3 ? ` 等 ${innerNodes.length} 项` : ''}`
                    : '';
                return `
                    <div class="materials-transfer-binding-item">
                        <strong>${escapeHtml(entry.name || '')}</strong>
                        <span>绑定课堂：${escapeHtml(classrooms || '已关联课堂')}</span>
                        ${innerText ? `<span>${escapeHtml(innerText)}</span>` : ''}
                    </div>
                `;
            }).join('');
        } else {
            refs.moveBindingDetail.hidden = true;
            refs.moveBindingDetail.innerHTML = '';
        }
    }
    if (refs.moveSwitchCopyBtn) {
        refs.moveSwitchCopyBtn.hidden = !block.canSwitchToCopy;
        refs.moveSwitchCopyBtn.disabled = Boolean(move.busy || move.unbindBusy);
    }
    if (refs.moveUnbindBtn) {
        refs.moveUnbindBtn.hidden = !block.canUnbind;
        refs.moveUnbindBtn.disabled = Boolean(move.busy || move.unbindBusy);
        refs.moveUnbindBtn.textContent = move.unbindBusy ? '正在解绑…' : '解除课堂绑定';
    }
}

function renderTransferFolderList() {
    const move = state.move || {};
    const scopeMode = move.scopeMode || 'root-folders';
    const isRootMode = scopeMode === 'root';
    const isCopy = move.mode === 'copy';

    refs.moveScopeModes?.querySelectorAll('[data-move-scope]').forEach((chip) => {
        const pressed = chip.dataset.moveScope === scopeMode;
        chip.setAttribute('aria-pressed', pressed ? 'true' : 'false');
        chip.disabled = Boolean(move.busy || move.unbindBusy);
    });
    refs.moveKindFilters?.querySelectorAll('[data-move-kind]').forEach((chip) => {
        const pressed = chip.dataset.moveKind === (move.kindFilter || 'all');
        chip.setAttribute('aria-pressed', pressed ? 'true' : 'false');
        chip.disabled = Boolean(move.busy || move.unbindBusy || !move.optionsReady);
    });
    if (refs.moveRootPanel) refs.moveRootPanel.hidden = !isRootMode;
    if (refs.moveFolderPanel) refs.moveFolderPanel.hidden = isRootMode;
    if (refs.moveRootHint) {
        refs.moveRootHint.textContent = isCopy
            ? '将复制到文件管理页根列表，开放范围默认设为私有；点击下方确认按钮即可完成。'
            : '将直接移动到文件管理页根列表，开放范围默认设为私有；点击下方确认按钮即可完成。';
    }
    if (refs.moveSearchClear) {
        refs.moveSearchClear.hidden = !String(move.keyword || '').trim();
    }

    if (isRootMode) {
        if (refs.moveTarget) refs.moveTarget.value = '';
        return;
    }

    if (!refs.moveFolderList) return;
    if (move.loadError) {
        refs.moveFolderList.innerHTML = `<div class="materials-transfer-empty">${escapeHtml(move.loadError)}</div>`;
        if (refs.moveFolderCount) refs.moveFolderCount.textContent = '';
        return;
    }
    if (!move.optionsReady) {
        refs.moveFolderList.innerHTML = '<div class="materials-transfer-empty">正在加载可选目标文件夹…</div>';
        if (refs.moveFolderCount) refs.moveFolderCount.textContent = '加载中…';
        return;
    }

    const filtered = getTransferFilteredFolders();
    const sourceHasGit = Boolean(move.preflight?.any_contains_git_repository);
    const isFolderBlockedByGit = (folder) => Boolean(
        sourceHasGit && (folder?.is_git_repository || folder?.inside_git_repository),
    );
    const hasSelectedVisible = Boolean(
        move.selectedTargetId
        && filtered.some((folder) => String(folder.id) === String(move.selectedTargetId) && !isFolderBlockedByGit(folder)),
    );
    if (move.selectedTargetId && !hasSelectedVisible) {
        move.selectedTargetId = '';
        if (refs.moveTarget) refs.moveTarget.value = '';
    }

    const totalScopeFolders = (Array.isArray(move.folders) ? move.folders : []).filter((folder) => {
        if (folder?.node_type && folder.node_type !== 'folder') return false;
        if (scopeMode === 'root-folders') {
            return Boolean(folder.is_root || folder.parent_id == null || Number(folder.depth || 0) === 0);
        }
        return true;
    }).length;
    if (refs.moveFolderCount) {
        refs.moveFolderCount.textContent = scopeMode === 'root-folders'
            ? `根文件夹 ${filtered.length} / ${totalScopeFolders}`
            : `文件夹 ${filtered.length} / ${totalScopeFolders}`;
    }

    if (!filtered.length) {
        const hasSearch = Boolean(String(move.keyword || '').trim());
        const emptyText = hasSearch
            ? `未找到名称包含“${escapeHtml(String(move.keyword).trim())}”的文件夹（非文件夹文件已自动排除）。`
            : (move.kindFilter !== 'all'
                ? '当前筛选条件下暂无可选文件夹，可切换“全部目录”或选择“根目录”。'
                : '暂无可选目标文件夹，可直接选择“根目录”放置到根列表。');
        refs.moveFolderList.innerHTML = `<div class="materials-transfer-empty">${emptyText}</div>`;
        return;
    }

    const keyword = String(move.keyword || '').replace(/\s+/g, ' ').trim();
    const flattenDepth = scopeMode === 'root-folders' || Boolean(keyword);
    const renderHighlighted = typeof highlightText === 'function'
        ? highlightText
        : (text) => escapeHtml(text);

    refs.moveFolderList.innerHTML = filtered.map((folder) => {
        const folderId = String(folder.id);
        const blockedByGit = isFolderBlockedByGit(folder);
        const isSelected = !blockedByGit && folderId === String(move.selectedTargetId || '');
        const depth = flattenDepth ? 0 : Math.min(Math.max(0, Number(folder.depth || 0)), 5);
        const badges = [];
        if (blockedByGit) {
            badges.push(`<span class="materials-transfer-option__badge materials-transfer-option__badge--blocked">${folder.is_git_repository ? 'Git 仓库 · 禁止嵌套' : 'Git 目录内 · 禁止嵌套'}</span>`);
        } else if (folder.is_git_repository) {
            badges.push('<span class="materials-transfer-option__badge">Git 仓库</span>');
        } else if (folder.inside_git_repository) {
            badges.push('<span class="materials-transfer-option__badge">Git 目录内</span>');
        }
        if (folder.is_postclass) badges.push('<span class="materials-transfer-option__badge">归档目录</span>');
        badges.push(`<span class="materials-transfer-option__badge">${escapeHtml(folder.scope_label || '私有')}</span>`);
        const showPath = scopeMode === 'all-folders' && folder.material_path && folder.material_path !== folder.name;
        const tooltip = blockedByGit
            ? 'Git 文件夹不允许移入或复制到另一个 Git 文件夹下，否则会导致同步出错'
            : (folder.material_path || folder.name || '');
        return `
            <button type="button" role="option" data-lq-shape="surface" data-lq-component="choice"
                class="lq-selection__option materials-transfer-option"
                style="--folder-depth:${depth}"
                data-move-folder-id="${escapeHtml(folderId)}"
                ${blockedByGit ? 'disabled aria-disabled="true" data-git-nested-blocked="true"' : ''}
                aria-selected="${isSelected ? 'true' : 'false'}"
                title="${escapeHtml(tooltip)}">
                <span class="materials-transfer-option__main">
                    <span class="materials-transfer-option__name">${renderHighlighted(folder.name || '', keyword)}</span>
                    ${showPath ? `<span class="materials-transfer-option__path">${renderHighlighted(folder.material_path || '', keyword)}</span>` : ''}
                </span>
                <span class="materials-transfer-option__badges">${badges.join('')}</span>
            </button>
        `;
    }).join('');
}

function renderTransferModal() {
    const move = state.move || {};
    const isCopy = move.mode === 'copy';
    const scopeMode = move.scopeMode || 'root-folders';
    const isRootMode = scopeMode === 'root';
    const block = getTransferMoveBlockInfo();
    const sourceHasGit = Boolean(move.preflight?.any_contains_git_repository);

    if (refs.moveTitle) {
        refs.moveTitle.textContent = isCopy ? '复制到' : '移动到';
    }
    if (refs.moveSubtitle) {
        refs.moveSubtitle.textContent = isCopy
            ? '完整复制所选文件夹或文件；复制到目标文件夹后权限随目标最外层文件夹对齐，复制到根目录默认设为私有。'
            : '原封不动移动所选文件夹或文件；移入新文件夹后权限随目标最外层文件夹对齐，移至根目录默认设为私有。';
    }

    renderTransferSourceSummary();
    renderTransferBindingAlert();
    renderTransferFolderList();

    const selectedFolder = !isRootMode && move.selectedTargetId
        ? (Array.isArray(move.folders) ? move.folders : []).find((folder) => String(folder.id) === String(move.selectedTargetId))
        : null;
    const targetBlockedByGit = Boolean(
        selectedFolder && sourceHasGit && (selectedFolder.is_git_repository || selectedFolder.inside_git_repository),
    );
    const validSelectedFolder = targetBlockedByGit ? null : selectedFolder;

    if (refs.moveTargetSummary) {
        const verb = isCopy ? '复制' : '移动';
        const copyBindingNote = isCopy && move.preflight?.any_bound_to_classroom
            ? ' 原材料的课堂绑定保持不变。'
            : '';
        if (isRootMode) {
            refs.moveTargetSummary.innerHTML = `目标位置：<strong>材料库根目录</strong> · ${verb}后直接显示在文件管理页根列表，权限默认设为<strong>私有</strong>。${escapeHtml(copyBindingNote)}`;
        } else if (validSelectedFolder) {
            const studentNote = validSelectedFolder.student_visible ? '（学生可见）' : '';
            const gitRepoName = validSelectedFolder.enclosing_git_repo_name || (validSelectedFolder.is_git_repository ? validSelectedFolder.name : '');
            const gitNote = (!sourceHasGit && gitRepoName)
                ? ` 位于 Git 仓库「${gitRepoName}」内，支持一键 add / commit / push。`
                : (sourceHasGit ? ' 移入非 Git 目录后，需进入该 Git 目录才可进行 Git 操作。' : '');
            refs.moveTargetSummary.innerHTML = `目标位置：<strong>${escapeHtml(validSelectedFolder.material_path || validSelectedFolder.name || '')}</strong> · 权限将对齐为<strong>${escapeHtml(validSelectedFolder.scope_label || '私有')}${studentNote}</strong>。${escapeHtml(gitNote)}${escapeHtml(copyBindingNote)}`;
        } else if (move.optionsReady) {
            const gitRuleHint = sourceHasGit
                ? '（已自动禁用其他 Git 仓库目录以防嵌套同步出错）'
                : '';
            refs.moveTargetSummary.textContent = `请从上方列表选择一个目标文件夹，或切换到“根目录”直接${verb}到根列表。${gitRuleHint}`;
        } else {
            refs.moveTargetSummary.textContent = '';
        }
    }

    const canOfferAutoGitPush = Boolean(
        !isRootMode
        && !sourceHasGit
        && validSelectedFolder
        && validSelectedFolder.enclosing_git_repo_id
        && validSelectedFolder.enclosing_git_can_commit_push
        && !block.blocked,
    );
    if (refs.moveGitPushBox) {
        refs.moveGitPushBox.hidden = !canOfferAutoGitPush;
        if (!canOfferAutoGitPush && refs.moveGitPushCheck) {
            refs.moveGitPushCheck.checked = false;
        }
        if (canOfferAutoGitPush && refs.moveGitPushLabel) {
            const repoName = validSelectedFolder.enclosing_git_repo_name || validSelectedFolder.name || 'Git 仓库';
            refs.moveGitPushLabel.textContent = `完成后自动向 Git 仓库「${repoName}」一键 add、commit、push（自动填写提交说明）`;
        }
    }

    const hasRichPicker = Boolean(refs.moveFolderList);
    const hasValidTarget = hasRichPicker
        ? (isRootMode || Boolean(validSelectedFolder))
        : Boolean(move.optionsReady);
    const canSubmit = Boolean(move.optionsReady) && !move.busy && !move.unbindBusy && !block.blocked && hasValidTarget;

    if (refs.moveTarget) {
        refs.moveTarget.disabled = !move.optionsReady || Boolean(move.busy) || Boolean(move.unbindBusy) || block.blocked;
    }
    if (refs.moveSubmitBtn) {
        refs.moveSubmitBtn.disabled = !canSubmit;
        if (move.busy) {
            refs.moveSubmitBtn.textContent = isCopy ? '复制中…' : '移动中…';
        } else if (isRootMode) {
            refs.moveSubmitBtn.textContent = isCopy ? '复制到根目录' : '移动到根目录';
        } else {
            refs.moveSubmitBtn.textContent = isCopy ? '复制' : '移动';
        }
    }
}

function selectTransferFolder(folderId) {
    const idText = String(folderId || '');
    const move = state.move || {};
    const targetFolder = (Array.isArray(move.folders) ? move.folders : []).find((folder) => String(folder.id) === idText);
    if (
        targetFolder
        && move.preflight?.any_contains_git_repository
        && (targetFolder.is_git_repository || targetFolder.inside_git_repository)
    ) {
        setModalStatus(refs.moveStatus, 'Git 文件夹不允许移入或复制到另一个 Git 文件夹下，否则会导致同步出错。', 'warning');
        return;
    }
    state.move.selectedTargetId = idText;
    if (refs.moveTarget) {
        refs.moveTarget.value = idText;
    }
    setModalStatus(refs.moveStatus, '', 'info');
    renderTransferModal();
}

function setTransferScopeMode(scopeMode) {
    const normalized = ['root-folders', 'all-folders', 'root'].includes(scopeMode) ? scopeMode : 'root-folders';
    state.move.scopeMode = normalized;
    if (normalized === 'root') {
        state.move.selectedTargetId = '';
        if (refs.moveTarget) refs.moveTarget.value = '';
    }
    setModalStatus(refs.moveStatus, '', 'info');
    renderTransferModal();
}

function setTransferKindFilter(kindFilter) {
    const normalized = ['learning', 'plain', 'all'].includes(kindFilter) ? kindFilter : 'all';
    state.move.kindFilter = normalized;
    renderTransferModal();
}

function switchTransferMode(nextMode) {
    state.move.mode = nextMode === 'copy' ? 'copy' : 'move';
    setModalStatus(refs.moveStatus, '', 'info');
    renderTransferModal();
}

async function unbindTransferClassrooms() {
    const move = state.move;
    if (!move || move.unbindBusy || move.busy) return;
    const boundItems = Array.isArray(move.preflight?.bound_items) ? move.preflight.bound_items : [];
    const boundIds = boundItems.map((entry) => Number(entry.id)).filter((id) => Number.isInteger(id) && id > 0);
    if (!boundIds.length) return;
    const classrooms = Array.isArray(move.preflight?.bound_classrooms) ? move.preflight.bound_classrooms : [];
    const classroomNames = classrooms.slice(0, 3).map((cls) => cls.label).filter(Boolean).join('、');
    const confirmed = await openProcessMaterialConfirm({
        title: '解除课堂绑定',
        message: `确定解除所选 ${boundIds.length} 项材料及内部文件的课堂绑定吗？`,
        detail: `${classroomNames ? `涉及课堂：${classroomNames}${classrooms.length > 3 ? ` 等 ${classrooms.length} 个课堂` : ''}。` : ''}解除后将移除相关课堂分配、首页绑定与课次绑定（不影响学生历史记录），随后即可继续移动。`,
        confirmText: '确认解绑',
        tone: 'danger',
    });
    if (!confirmed) return;

    const requestId = move.requestId;
    move.unbindBusy = true;
    setModalStatus(refs.moveStatus, '', 'info');
    renderTransferModal();
    try {
        const result = await apiFetch('/api/materials/unbind-classrooms', {
            method: 'POST',
            body: { material_ids: boundIds },
        });
        if (state.move.requestId !== requestId) return;
        const updatedMap = result.updated_at_map || {};
        Object.entries(updatedMap).forEach(([idKey, rev]) => {
            state.move.expectedUpdatedAtMap[idKey] = rev;
            if (state.move.materialId && Number(idKey) === Number(state.move.materialId)) {
                state.move.expectedUpdatedAt = rev;
            }
        });
        const refreshed = await apiFetch('/api/materials/transfer-preflight', {
            method: 'POST',
            body: { material_ids: state.move.materialIds, action: state.move.mode },
            silent: true,
        });
        if (state.move.requestId !== requestId) return;
        state.move.preflight = refreshed;
        (refreshed.items || []).forEach((entry) => {
            state.move.expectedUpdatedAtMap[String(entry.id)] = entry.updated_at || 'legacy';
            if (state.move.materialId && Number(entry.id) === Number(state.move.materialId)) {
                state.move.expectedUpdatedAt = entry.updated_at || 'legacy';
            }
        });
        showToast(result.message || '已解除课堂绑定，现在可以继续移动', 'success');
        loadLibrary(state.currentParentId, false).catch(() => {});
    } catch (error) {
        if (state.move.requestId !== requestId) return;
        setModalStatus(refs.moveStatus, error.message || '解除课堂绑定失败', 'error');
    } finally {
        if (state.move.requestId !== requestId) return;
        state.move.unbindBusy = false;
        renderTransferModal();
    }
}

function openTransferModal(mode, materialIds, { fromSelection = false, sourceHint = null } = {}) {
    const normalizedMode = mode === 'copy' ? 'copy' : 'move';
    const uniqueIds = Array.from(new Set(
        (Array.isArray(materialIds) ? materialIds : [])
            .map((id) => Number(id))
            .filter((id) => Number.isInteger(id) && id > 0),
    ));
    if (!uniqueIds.length) {
        showToast(`请先选择要${normalizedMode === 'copy' ? '复制' : '移动'}的材料`, 'warning');
        return;
    }

    const requestId = (state.move.requestId || 0) + 1;
    const defaultKind = state.filters?.libraryView === 'learning' ? 'learning' : 'all';
    state.move.mode = normalizedMode;
    state.move.materialIds = uniqueIds;
    state.move.materialId = uniqueIds.length === 1 ? uniqueIds[0] : null;
    state.move.materialName = sourceHint?.name || '';
    state.move.expectedUpdatedAt = sourceHint?.updated_at || 'legacy';
    state.move.expectedUpdatedAtMap = {};
    state.move.fromSelection = Boolean(fromSelection);
    state.move.requestId = requestId;
    state.move.optionsReady = false;
    state.move.busy = false;
    state.move.unbindBusy = false;
    state.move.folders = [];
    state.move.scopeMode = 'root-folders';
    state.move.kindFilter = defaultKind;
    state.move.keyword = '';
    state.move.selectedTargetId = '';
    state.move.preflight = null;
    state.move.loadError = '';

    if (refs.moveSearch) refs.moveSearch.value = '';
    if (refs.moveTarget) {
        refs.moveTarget.disabled = true;
        refs.moveTarget.innerHTML = '<option value="">正在加载目录...</option>';
    }
    setModalStatus(refs.moveStatus, '', 'info');
    renderTransferModal();
    openModal('materials-move-modal');

    const loadPreflight = async () => {
        try {
            return await apiFetch('/api/materials/transfer-preflight', {
                method: 'POST',
                body: { material_ids: uniqueIds, action: normalizedMode },
                silent: true,
            });
        } catch (error) {
            if (uniqueIds.length === 1 && error?.status === 404) {
                const attrRes = await apiFetch(`/api/materials/${uniqueIds[0]}/attributes`, { method: 'GET', silent: true });
                const current = attrRes?.attributes || attrRes?.material;
                if (!current) throw new Error('材料已无法管理，请关闭后刷新列表。');
                return {
                    status: 'success',
                    action: normalizedMode,
                    items: [{
                        ...current,
                        can_manage: current.can_manage !== false,
                        can_move: current.can_manage !== false,
                        can_copy: true,
                        covered_by_ancestor: false,
                        classroom_bindings: { has_bindings: false, classrooms: [], bound_nodes: [] },
                    }],
                    effective_ids: [Number(current.id)],
                    can_move_all: current.can_manage !== false,
                    can_copy_all: true,
                    any_bound_to_classroom: false,
                    bound_items: [],
                    bound_classrooms: [],
                    mixed_owners: false,
                };
            }
            throw error;
        }
    };

    loadPreflight().then((preflight) => {
        if (state.move.requestId !== requestId) return false;
        state.move.preflight = preflight;
        const items = Array.isArray(preflight?.items) ? preflight.items : [];
        const effectiveItems = items.filter((item) => !item.covered_by_ancestor);
        items.forEach((entry) => {
            state.move.expectedUpdatedAtMap[String(entry.id)] = entry.updated_at || 'legacy';
        });
        if (uniqueIds.length === 1 && effectiveItems[0]) {
            const current = effectiveItems[0];
            state.move.expectedUpdatedAt = current.updated_at || 'legacy';
            state.move.materialName = current.name || '';
            if (normalizedMode === 'move' && current.can_manage === false) {
                if (!refs.moveFolderList) {
                    throw new Error('材料已无法管理，请关闭后刷新列表。');
                }
            }
        }
        renderTransferModal();

        const folderSourceIds = effectiveItems
            .filter((item) => item.node_type === 'folder' && item.can_manage !== false)
            .map((item) => Number(item.id));
        const singleFolderExclude = uniqueIds.length === 1 && folderSourceIds.length === 1
            ? folderSourceIds[0]
            : null;
        const multiFolderExclude = singleFolderExclude === null && folderSourceIds.length > 0
            ? folderSourceIds
            : null;
        const singleParentId = !refs.moveFolderList && uniqueIds.length === 1 && effectiveItems[0]?.parent_id
            ? Number(effectiveItems[0].parent_id)
            : null;

        return loadFolderOptions(refs.moveTarget, {
            excludeSubtreeOf: singleFolderExclude,
            excludeSubtreeIds: multiFolderExclude,
            selectedId: singleParentId,
        });
    }).then((ready) => {
        if (!ready || state.move.requestId !== requestId) return;
        const folders = Array.isArray(refs.moveTarget?.materialsFolders) ? refs.moveTarget.materialsFolders : [];
        state.move.folders = folders;
        state.move.optionsReady = true;
        if (state.move.kindFilter === 'learning' && getTransferFilteredFolders().length === 0 && folders.length > 0) {
            state.move.kindFilter = 'all';
        }
        renderTransferModal();
    }).catch((error) => {
        if (state.move.requestId !== requestId) return;
        state.move.loadError = error.message || '目录加载失败';
        if (refs.moveTarget) {
            refs.moveTarget.disabled = true;
            refs.moveTarget.innerHTML = '<option value="">目录暂不可用</option>';
        }
        setModalStatus(refs.moveStatus, error.message || '目录加载失败', 'error');
        renderTransferModal();
    });
}

function openMoveModal() {
    if (!state.activeDetail || state.activeDetail.can_manage === false) return;
    openTransferModal('move', [Number(state.activeDetail.id)], { sourceHint: state.activeDetail });
}

function openCopyModal() {
    if (!state.activeDetail) return;
    openTransferModal('copy', [Number(state.activeDetail.id)], { sourceHint: state.activeDetail });
}

async function submitMove() {
    const move = state.move;
    const ids = Array.isArray(move.materialIds) && move.materialIds.length
        ? move.materialIds
        : (move.materialId ? [Number(move.materialId)] : []);
    if (move.busy || move.unbindBusy || !ids.length || !move.optionsReady) return;
    const block = getTransferMoveBlockInfo();
    if (block.blocked) {
        setModalStatus(refs.moveStatus, block.reason, 'warning');
        renderTransferModal();
        return;
    }

    const isCopy = move.mode === 'copy';
    const isRootMode = move.scopeMode === 'root';
    const hasRichPicker = Boolean(refs.moveFolderList);
    const targetValue = isRootMode ? '' : String(move.selectedTargetId || refs.moveTarget?.value || '');
    if (hasRichPicker && !isRootMode && !targetValue) {
        setModalStatus(refs.moveStatus, '请先从列表选择一个目标文件夹，或切换到“根目录”。', 'warning');
        return;
    }

    const targetParentId = targetValue ? Number(targetValue) : null;
    const targetFolder = targetParentId
        ? (Array.isArray(move.folders) ? move.folders : []).find((folder) => Number(folder.id) === targetParentId)
        : null;
    const expectedTargetUpdatedAt = targetParentId
        ? (targetFolder?.updated_at || refs.moveTarget?.selectedOptions?.[0]?.dataset.revision || 'legacy')
        : 'root';

    const shouldAutoGitPush = Boolean(
        refs.moveGitPushBox && !refs.moveGitPushBox.hidden && refs.moveGitPushCheck?.checked,
    );
    const requestId = move.requestId;
    move.busy = true;
    setModalStatus(refs.moveStatus, '', 'info');
    renderTransferModal();
    try {
        let result;
        if (ids.length === 1 && !isCopy) {
            result = await apiFetch(`/api/materials/${ids[0]}/move`, {
                method: 'POST',
                body: {
                    target_parent_id: targetParentId,
                    expected_updated_at: move.expectedUpdatedAt || move.expectedUpdatedAtMap?.[String(ids[0])] || 'legacy',
                    expected_target_updated_at: expectedTargetUpdatedAt,
                },
            });
        } else if (ids.length === 1 && isCopy) {
            result = await apiFetch(`/api/materials/${ids[0]}/copy`, {
                method: 'POST',
                body: {
                    target_parent_id: targetParentId,
                    expected_target_updated_at: expectedTargetUpdatedAt,
                },
            });
        } else {
            result = await apiFetch('/api/materials/batch-transfer', {
                method: 'POST',
                body: {
                    action: isCopy ? 'copy' : 'move',
                    material_ids: ids,
                    target_parent_id: targetParentId,
                    expected_updated_at_map: move.expectedUpdatedAtMap || {},
                    expected_target_updated_at: expectedTargetUpdatedAt,
                },
            });
        }
        if (state.move.requestId !== requestId) return;
        closeModal('materials-move-modal');
        if (move.fromSelection && state.selectedIds) {
            state.selectedIds.clear();
        }
        const targetRepo = result.target_git_repository || null;
        if (shouldAutoGitPush && targetRepo?.id && typeof runOneClickGitCommitPush === 'function') {
            showToast(`${result.message || (isCopy ? '复制完成' : '移动完成')}，正在自动执行 Git 提交并推送…`, 'info', 4000);
            if (!isCopy && (!state.activeMaterialId || ids.includes(Number(state.activeMaterialId)))) {
                closeDetailModal();
            }
            await loadLibrary(state.currentParentId, false);
            await runOneClickGitCommitPush(Number(targetRepo.id), targetRepo.name || '');
            return;
        }
        const gitHint = targetRepo?.name ? `（进入 Git 仓库「${targetRepo.name}」可一键提交并推送）` : '';
        showToast(`${result.message || (isCopy ? '复制完成' : '移动完成')}${gitHint}`, 'success', gitHint ? 5600 : 3500);
        if (!isCopy && (!state.activeMaterialId || ids.includes(Number(state.activeMaterialId)))) {
            closeDetailModal();
        }
        await loadLibrary(state.currentParentId, false);
    } catch (error) {
        if (state.move.requestId !== requestId) return;
        const msg = String(error?.message || '');
        if (error.status === 409 && msg.includes('绑定课堂')) {
            try {
                const refreshed = await apiFetch('/api/materials/transfer-preflight', {
                    method: 'POST',
                    body: { material_ids: ids, action: move.mode },
                    silent: true,
                });
                if (state.move.requestId === requestId) {
                    state.move.preflight = refreshed;
                }
            } catch (_) {
                /* keep server message */
            }
            setModalStatus(refs.moveStatus, msg, 'warning');
        } else if (error.status === 409 && msg.includes('Git 仓库')) {
            setModalStatus(refs.moveStatus, msg, 'warning');
        } else {
            if (error.status === 409) {
                state.move.optionsReady = false;
                error.message = `${msg || '材料或目录已变化'} 请关闭此窗口后重新选择。`;
            }
            setModalStatus(refs.moveStatus, error.message || (isCopy ? '复制失败' : '移动失败'), 'error');
        }
    } finally {
        if (state.move.requestId !== requestId) return;
        state.move.busy = false;
        renderTransferModal();
    }
}

async function runOneClickGitCommitPush(materialId, repoName = '', triggerBtn = null) {
    const id = Number(materialId || 0);
    if (!id) return null;
    const originalLabel = triggerBtn?.textContent || '一键提交并推送';
    if (triggerBtn) {
        triggerBtn.disabled = true;
        triggerBtn.textContent = '推送中…';
    }
    try {
        const result = await apiFetch(`/api/materials/${id}/repository/command`, {
            method: 'POST',
            body: { action: 'commit_push', command: '' },
            silent: true,
        });
        state.cardSync.set(id, { running: false, result });
        if (result.status === 'auth_required') {
            showToast(result.message || '远程仓库需要认证，请填写凭据后重试。', 'warning', 5600);
            openRepositoryModal(id).then(() => openRepositoryCredentialModal()).catch(() => {});
        } else if (result.status === 'success') {
            showToast(result.message || `Git 仓库${repoName ? `「${repoName}」` : ''}已完成提交并推送`, 'success', 5600);
            await loadLibrary(state.currentParentId, false);
        } else {
            showToast(result.message || 'Git 提交或推送失败', 'error', 6200);
        }
        return result;
    } catch (error) {
        showToast(error.message || 'Git 提交并推送失败', 'error', 6200);
        return null;
    } finally {
        if (triggerBtn?.isConnected) {
            triggerBtn.disabled = false;
            triggerBtn.textContent = originalLabel;
        }
    }
}

function getBindTargetKey(offeringId, sessionId) {
    return `${Number(offeringId)}:${Number(sessionId) || 0}`;
}

function updateBindCount() {
    if (refs.bindCount) refs.bindCount.textContent = `已选 ${state.bind.selected.size} 处`;
}

function renderBindTargets() {
    if (!refs.bindTargets) return;
    const offeringId = Number(refs.bindOffering?.value || 0);
    const offering = state.bind.offerings.find((item) => Number(item.id) === offeringId);
    if (!offering) {
        refs.bindTargets.innerHTML = '<div class="materials-empty">请选择课堂后勾选首页或课次。</div>';
        updateBindCount();
        return;
    }
    const homeKey = getBindTargetKey(offering.id, 0);
    const sessionRows = (offering.sessions || []).map((session) => {
        const key = getBindTargetKey(offering.id, session.id);
        return `
            <label class="materials-modal-option">
                <input data-lq-component="checkbox" class="lq-checkbox" type="checkbox" data-bind-target="${escapeHtml(key)}" ${state.bind.selected.has(key) ? 'checked' : ''}>
                <div>
                    <strong>第 ${escapeHtml(String(session.order_index || ''))} 次课</strong>
                    <div class="text-muted text-sm">${escapeHtml(session.title || '未命名课次')}</div>
                </div>
            </label>
        `;
    }).join('');
    refs.bindTargets.innerHTML = `
        <label class="materials-modal-option">
            <input data-lq-component="checkbox" class="lq-checkbox" type="checkbox" data-bind-target="${escapeHtml(homeKey)}" ${state.bind.selected.has(homeKey) ? 'checked' : ''}>
            <div>
                <strong>课堂材料区首页</strong>
                <div class="text-muted text-sm">学生打开课堂材料区时的首页按钮</div>
            </div>
        </label>
        ${sessionRows || '<div class="materials-empty">该课堂暂无课次安排，只能绑定首页。</div>'}
    `;
    updateBindCount();
}

async function openBindModal() {
    if (!state.activeDetail) return;
    state.bind.materialId = Number(state.activeDetail.id);
    state.bind.busy = false;
    if (refs.bindName) refs.bindName.textContent = state.activeDetail.name || '-';
    setModalStatus(refs.bindStatus, '', 'info');
    if (refs.bindSaveBtn) {
        refs.bindSaveBtn.disabled = false;
        refs.bindSaveBtn.textContent = '保存绑定';
    }
    openModal('materials-bind-modal');
    if (refs.bindTargets) refs.bindTargets.innerHTML = '<div class="materials-empty">正在加载课堂与课次...</div>';
    try {
        const result = await apiFetch(`/api/materials/${state.bind.materialId}/learning-bindings`, {
            method: 'GET',
            silent: true,
        });
        if (!result.bindable) {
            setModalStatus(refs.bindStatus, '当前材料不是 Markdown 或可渲染 HTML，暂不能绑定课次/首页。', 'warning');
        }
        state.bind.offerings = result.offerings || [];
        state.bind.selected = new Set();
        state.bind.offerings.forEach((offering) => {
            if (offering.home_bound) state.bind.selected.add(getBindTargetKey(offering.id, 0));
            (offering.bound_session_ids || []).forEach((sessionId) => {
                state.bind.selected.add(getBindTargetKey(offering.id, sessionId));
            });
        });
        if (refs.bindOffering) {
            refs.bindOffering.innerHTML = state.bind.offerings.length
                ? state.bind.offerings.map((offering) => `
                    <option value="${escapeHtml(String(offering.id))}">
                        ${escapeHtml(`${offering.course_name} / ${offering.class_name}${offering.semester ? ` · ${offering.semester}` : ''}`)}
                    </option>
                `).join('')
                : '<option value="">暂无课堂，请先创建课堂</option>';
        }
        renderBindTargets();
    } catch (error) {
        setModalStatus(refs.bindStatus, error.message || '加载绑定信息失败', 'error');
    }
}

async function submitBindTargets() {
    if (state.bind.busy || !state.bind.materialId) return;
    state.bind.busy = true;
    if (refs.bindSaveBtn) {
        refs.bindSaveBtn.disabled = true;
        refs.bindSaveBtn.textContent = '保存中...';
    }
    try {
        const targets = Array.from(state.bind.selected).map((key) => {
            const [offeringId, sessionId] = key.split(':');
            return { class_offering_id: Number(offeringId), session_id: Number(sessionId) || 0 };
        });
        const result = await apiFetch(`/api/materials/${state.bind.materialId}/learning-bindings`, {
            method: 'PUT',
            body: { targets },
        });
        closeModal('materials-bind-modal');
        showToast(result.message || '绑定已保存', 'success');
    } catch (error) {
        setModalStatus(refs.bindStatus, error.message || '保存绑定失败', 'error');
    } finally {
        state.bind.busy = false;
        if (refs.bindSaveBtn) {
            refs.bindSaveBtn.disabled = false;
            refs.bindSaveBtn.textContent = '保存绑定';
        }
    }
}

function openAiExpandModal() {
    if (state.aiExpand.busy) {
        showToast('AI 正在续写材料，请等待当前任务提交完成。', 'warning');
        return;
    }
    if (!state.currentFolder) {
        showToast('请先进入一个文件夹，AI 会基于该文件夹的材料续写', 'warning');
        return;
    }
    if (refs.aiExpandFolder) refs.aiExpandFolder.textContent = state.currentFolder.name || '-';
    if (refs.aiExpandFolderPath) refs.aiExpandFolderPath.textContent = state.currentFolder.material_path || '-';
    if (refs.aiExpandPrompt) refs.aiExpandPrompt.value = '';
    setAiExpandBusy(false);
    setModalStatus(refs.aiExpandStatus, '', 'info');
    openModal('materials-ai-expand-modal');
    window.setTimeout(() => refs.aiExpandPrompt?.focus(), 50);
}

function submitAiExpand() {
    if (state.aiExpand.busy || !state.currentFolder) return Promise.resolve();
    const folderId = Number(state.currentFolder.id);
    const folderName = state.currentFolder.name || '当前文件夹';
    const prompt = refs.aiExpandPrompt?.value || '';

    setAiExpandBusy(true);
    closeModal('materials-ai-expand-modal');
    const pendingKey = `expand:${folderId}:${Date.now()}`;
    addAiPendingTask(
        pendingKey,
        `AI 正在为《${folderName}》续写下一份材料`,
        'AI 正在阅读文件夹内已有材料并深度思考续写，完成后新材料会自动出现在列表。',
    );

    return apiFetch('/api/materials/ai-expand', {
        method: 'POST',
        body: { parent_id: folderId, prompt },
        silent: true,
    }).then(async (result) => {
        finishAiPendingTask(pendingKey, { success: true });
        await recordMaterialPromptBestEffort(refs.aiExpandPrompt, prompt);
        showToast(result.message || 'AI 续写完成', 'success', 5200);
        await loadLibrary(state.currentParentId, false);
        if (result.viewer_url) {
            window.open(result.viewer_url, '_blank', 'noopener');
        }
    }).catch((error) => {
        finishAiPendingTask(pendingKey, {
            success: false,
            label: `《${folderName}》AI 续写失败`,
            message: error.message || 'AI 续写失败，请稍后重试。',
        });
    }).finally(() => {
        setAiExpandBusy(false);
    });
}

function bindEvents() {
    for (const [button, step] of [[refs.pagePrev, -1], [refs.pageNext, 1]]) {
        button?.addEventListener('click', () => {
            loadLibrary(state.currentParentId, false, { page: state.libraryPage + step })
                .catch((error) => showToast(error.message || '翻页失败', 'error'));
        });
    }
    bindAiWorkModalCloseGuards();
    bindProcessMaterialExportDownloadActions(document, showToast, { saved: false });

    document.addEventListener('click', (event) => {
        const aiExpandSubmit = event.target.closest('#materials-ai-expand-submit-btn');
        if (aiExpandSubmit) {
            event.preventDefault();
            event.stopPropagation();
            if (aiExpandSubmit.disabled) return;
            submitAiExpand().catch((error) => {
                setModalStatus(refs.aiExpandStatus, error.message || 'AI 续写失败', 'error');
            });
            return;
        }

        const aiImportSubmit = event.target.closest('#materials-ai-import-submit-btn');
        if (aiImportSubmit) {
            event.preventDefault();
            event.stopPropagation();
            if (aiImportSubmit.disabled) return;
            submitAiImport().catch((error) => {
                setAiImportStatus(error.message || 'AI 解析导入失败', 'error');
            });
            return;
        }

        const aiGenerateSubmit = event.target.closest('#materials-ai-generate-submit-btn');
        if (aiGenerateSubmit) {
            event.preventDefault();
            event.stopPropagation();
            if (aiGenerateSubmit.disabled) return;
            submitAiGenerate().catch((error) => {
                setAiGenerateStatus(error.message || 'AI 材料生成失败', 'error');
            });
            return;
        }

        const aiRewriteSubmit = event.target.closest('#materials-ai-rewrite-submit-btn');
        if (aiRewriteSubmit) {
            event.preventDefault();
            event.stopPropagation();
            if (aiRewriteSubmit.disabled) return;
            submitAiRewrite().catch((error) => {
                showToast(error.message || 'AI 材料处理失败', 'error');
            });
            return;
        }

    }, true);

    refs.refreshBtn?.addEventListener('click', () => {
        loadLibrary(state.currentParentId, false).catch((error) => {
            showToast(error.message || '刷新材料失败', 'error');
        });
    });

    refs.classroomGenerateSemesterFilter?.addEventListener('change', () => {
        renderClassroomGenerateOptions(getProcessGeneratePolicy());
    });
    refs.classroomGenerateSearch?.addEventListener('input', () => {
        renderClassroomGenerateOptions(getProcessGeneratePolicy());
    });
    refs.classroomGenerateList?.addEventListener('click', (event) => {
        const ordinaryButton = event.target.closest('[data-materials-ordinary-offering-id]');
        const examButton = event.target.closest('[data-materials-exam-offering-id]');
        const finalGradeButton = event.target.closest('[data-materials-final-grade-offering-id]');
        const button = ordinaryButton || examButton || finalGradeButton;
        if (!button) return;
        const offeringId = Number(
            ordinaryButton?.dataset.materialsOrdinaryOfferingId
            || examButton?.dataset.materialsExamOfferingId
            || finalGradeButton?.dataset.materialsFinalGradeOfferingId
            || 0
        );
        const offering = (config.offerings || []).find((item) => Number(item?.id || 0) === offeringId);
        if (offering && ordinaryButton) {
            openManageOrdinaryGradeWizard(offering).catch((error) => {
                state.ordinaryGradeGenerate.error = error.message || '读取课堂来源失败。';
                renderManageOrdinaryGradeWizard();
            });
        } else if (offering && examButton) {
            openManageExamGradeWizard(offering).catch((error) => {
                state.examGradeGenerate.error = error.message || '读取考试来源失败。';
                renderManageExamGradeWizard();
            });
        } else if (offering && finalGradeButton) {
            openManageFinalGradeWizard(offering).catch((error) => {
                state.finalGradeGenerate.error = error.message || '同步考试名单失败。';
                renderManageFinalGradeWizard();
            });
        }
    });
    refs.ordinaryGradeStepCards.forEach((card) => {
        card.addEventListener('click', () => {
            openManageOrdinaryGradePicker(Number(card.dataset.materialsOrdinaryStepIndex || 0));
        });
    });
    refs.ordinaryGradePickerClose?.addEventListener('click', () => {
        if (refs.ordinaryGradePicker) refs.ordinaryGradePicker.hidden = true;
        renderManageOrdinaryGradeWizard();
    });
    refs.ordinaryGradePickerSearch?.addEventListener('input', renderManageOrdinaryGradePicker);
    refs.ordinaryGradePickerList?.addEventListener('click', (event) => {
        const button = event.target.closest('[data-materials-ordinary-candidate-id]');
        if (button && !button.disabled) {
            selectManageOrdinaryGradeCandidate(Number(button.dataset.materialsOrdinaryCandidateId || 0));
        }
    });
    refs.ordinaryScoreFloorEnabled?.addEventListener('change', renderManageOrdinaryGradeWizard);
    refs.ordinaryScoreFloorInput?.addEventListener('input', renderManageOrdinaryGradeWizard);
    refs.ordinaryRetakeList?.addEventListener('click', (event) => {
        const chip = event.target.closest('[data-materials-retake-number]');
        if (!chip) return;
        const number = String(chip.dataset.materialsRetakeNumber || '');
        if (!number) return;
        const selected = state.ordinaryGradeGenerate.retakeSelected;
        if (selected.has(number)) selected.delete(number);
        else selected.add(number);
        renderOrdinaryRetakePicker();
        renderManageOrdinaryGradeWizard();
    });
    refs.ordinaryRetakeScore?.addEventListener('input', renderManageOrdinaryGradeWizard);
    refs.ordinaryRetakeSearch?.addEventListener('input', renderOrdinaryRetakePicker);
    refs.ordinaryGradePrompt?.addEventListener('input', renderManageOrdinaryGradeWizard);
    refs.examGradeCandidateList?.addEventListener('click', (event) => {
        const button = event.target.closest('[data-materials-exam-candidate-id]');
        if (!button || button.disabled) return;
        state.examGradeGenerate.selectedId = Number(button.dataset.materialsExamCandidateId || 0);
        renderManageExamGradeWizard();
    });
    refs.finalGradeCourseList?.addEventListener('click', (event) => {
        const button = event.target.closest('[data-materials-final-grade-course-key]');
        if (!button || state.finalGradeGenerate.loading || state.finalGradeGenerate.busy) return;
        const key = String(button.dataset.materialsFinalGradeCourseKey || '');
        prepareManageFinalGradeGeneration(key).catch((error) => {
            state.finalGradeGenerate.error = error.message || '考试名单同步失败。';
            renderManageFinalGradeWizard();
        });
    });
    refs.finalGradeRefreshBtn?.addEventListener('click', () => {
        if (state.finalGradeGenerate.loading || state.finalGradeGenerate.busy) return;
        prepareManageFinalGradeGeneration(state.finalGradeGenerate.examCourseKey).catch((error) => {
            state.finalGradeGenerate.error = error.message || '重新同步核对失败。';
            renderManageFinalGradeWizard();
        });
    });
    refs.finalGradeSourceGrid?.addEventListener('click', (event) => {
        const button = event.target.closest('[data-materials-final-grade-manual-source]');
        if (!button) return;
        openManageFinalGradeSourcePicker(String(button.dataset.materialsFinalGradeManualSource || ''));
    });
    refs.classroomGenerateBackBtn?.addEventListener('click', returnToClassroomGeneratePicker);
    refs.classroomGenerateSubmitBtn?.addEventListener('click', () => {
        const documentType = getProcessGeneratePolicy()?.document_type;
        if (documentType === 'exam_grade_record') {
            submitManageExamGradeGeneration().catch((error) => {
                setManageExamGradeStatus(error.message || '生成失败，请稍后重试。', 'error');
            });
            return;
        }
        if (documentType === 'final_grade_transcript') {
            submitManageFinalGradeGeneration().catch((error) => {
                setManageFinalGradeStatus(error.message || '生成失败，请稍后重试。', 'error');
            });
            return;
        }
        submitManageOrdinaryGradeGeneration().catch((error) => {
            setManageOrdinaryGradeStatus(error.message || '生成失败，请稍后重试。', 'error');
        });
    });
    document.addEventListener('pointerdown', clearRecentGeneratedHighlight, true);
    document.addEventListener('keydown', clearRecentGeneratedHighlight, true);

    refs.backBtn?.addEventListener('click', () => {
        const previousParentId = state.history.pop();
        loadLibrary(previousParentId ?? null, false).catch((error) => {
            showToast(error.message || '返回失败', 'error');
        });
    });

    refs.upBtn?.addEventListener('click', () => {
        const parentCrumb = state.currentBreadcrumbs.length >= 2
            ? state.currentBreadcrumbs[state.currentBreadcrumbs.length - 2]
            : null;
        loadLibrary(parentCrumb ? Number(parentCrumb.id) : null, true).catch((error) => {
            showToast(error.message || '返回上一级失败', 'error');
        });
    });

    refs.repositoryBtn?.addEventListener('click', () => {
        if (!state.currentFolder) return;
        openRepositoryModal(state.currentFolder.id).catch((error) => {
            showToast(error.message || '加载仓库信息失败', 'error');
        });
    });

    refs.repositoryPushToolbarBtn?.addEventListener('click', () => {
        if (!state.currentFolder || !isGitRepository(state.currentFolder)) return;
        runOneClickGitCommitPush(state.currentFolder.id, state.currentFolder.name || '', refs.repositoryPushToolbarBtn);
    });

    refs.aiImportOpenBtn?.addEventListener('click', () => {
        setUploadMenuOpen(false);
        setCreateMenuOpen(false);
        openAiImportModal(getProcessGeneratePolicy() ? initialAiImportPreset : undefined);
    });
    refs.aiImportShortcutBtn?.addEventListener('click', () => {
        setUploadMenuOpen(false);
        setCreateMenuOpen(false);
        openAiImportModal(initialAiImportPreset);
    });
    refs.processAiImportBtn?.addEventListener('click', () => {
        setUploadMenuOpen(false);
        setCreateMenuOpen(false);
        openAiImportModal(initialAiImportPreset);
    });
    refs.classroomGenerateOpenBtn?.addEventListener('click', () => {
        setUploadMenuOpen(false);
        setCreateMenuOpen(false);
        openClassroomGenerateModal();
    });
    refs.processClassroomGenerateBtn?.addEventListener('click', () => {
        setUploadMenuOpen(false);
        setCreateMenuOpen(false);
        openClassroomGenerateModal();
    });
    refs.aiGenerateOpenBtn?.addEventListener('click', () => {
        openAiGenerateModal(initialAiGeneratePreset);
    });
    refs.folderBtn?.addEventListener('click', () => refs.folderInput?.click());

    refs.createFolderBtn?.addEventListener('click', () => {
        setCreateMenuOpen(false);
        openCreateNodeModal('folder');
    });
    refs.createFileBtn?.addEventListener('click', () => {
        setCreateMenuOpen(false);
        openCreateNodeModal('file');
    });
    refs.createNodeSubmitBtn?.addEventListener('click', () => {
        submitCreateNode().catch((error) => {
            showToast(error.message || '创建失败', 'error');
        });
    });
    refs.createNodeName?.addEventListener('keydown', (event) => {
        if (event.key !== 'Enter') return;
        event.preventDefault();
        submitCreateNode().catch((error) => {
            showToast(error.message || '创建失败', 'error');
        });
    });

    refs.moveSubmitBtn?.addEventListener('click', () => {
        submitMove().catch((error) => {
            showToast(error.message || (state.move.mode === 'copy' ? '复制失败' : '移动失败'), 'error');
        });
    });

    refs.moveScopeModes?.addEventListener('click', (event) => {
        const chip = event.target.closest('[data-move-scope]');
        if (!chip || chip.disabled) return;
        setTransferScopeMode(chip.dataset.moveScope);
    });

    refs.moveKindFilters?.addEventListener('click', (event) => {
        const chip = event.target.closest('[data-move-kind]');
        if (!chip || chip.disabled) return;
        setTransferKindFilter(chip.dataset.moveKind);
    });

    let moveSearchComposing = false;
    refs.moveSearch?.addEventListener('compositionstart', () => {
        moveSearchComposing = true;
    });
    refs.moveSearch?.addEventListener('compositionend', () => {
        moveSearchComposing = false;
        state.move.keyword = refs.moveSearch.value || '';
        renderTransferModal();
    });
    refs.moveSearch?.addEventListener('input', () => {
        if (moveSearchComposing) return;
        state.move.keyword = refs.moveSearch.value || '';
        renderTransferModal();
    });
    refs.moveSearch?.addEventListener('keydown', (event) => {
        if (event.isComposing || event.keyCode === 229) return;
        if (event.key === 'ArrowDown') {
            const firstOption = refs.moveFolderList?.querySelector('[data-move-folder-id]');
            if (firstOption) {
                event.preventDefault();
                firstOption.focus();
            }
            return;
        }
        if (event.key === 'Enter') {
            event.preventDefault();
            const filtered = getTransferFilteredFolders();
            if (filtered.length === 1) {
                selectTransferFolder(filtered[0].id);
            }
        }
    });
    refs.moveSearchClear?.addEventListener('click', () => {
        state.move.keyword = '';
        if (refs.moveSearch) {
            refs.moveSearch.value = '';
            refs.moveSearch.focus();
        }
        renderTransferModal();
    });

    refs.moveFolderList?.addEventListener('click', (event) => {
        const option = event.target.closest('[data-move-folder-id]');
        if (!option || option.disabled || option.getAttribute('aria-disabled') === 'true') return;
        selectTransferFolder(option.dataset.moveFolderId);
    });
    refs.moveFolderList?.addEventListener('keydown', (event) => {
        if (event.isComposing || event.keyCode === 229) return;
        const options = Array.from(refs.moveFolderList.querySelectorAll('[data-move-folder-id]:not(:disabled)'));
        if (!options.length) return;
        const currentIndex = options.findIndex((el) => el === document.activeElement || el.getAttribute('aria-selected') === 'true');
        let nextIndex = -1;
        if (event.key === 'ArrowDown') nextIndex = currentIndex < options.length - 1 ? currentIndex + 1 : 0;
        else if (event.key === 'ArrowUp') nextIndex = currentIndex > 0 ? currentIndex - 1 : options.length - 1;
        else if (event.key === 'Home') nextIndex = 0;
        else if (event.key === 'End') nextIndex = options.length - 1;
        if (nextIndex >= 0) {
            event.preventDefault();
            const targetOption = options[nextIndex];
            selectTransferFolder(targetOption.dataset.moveFolderId);
            const refreshed = refs.moveFolderList.querySelector(`[data-move-folder-id="${CSS.escape(targetOption.dataset.moveFolderId)}"]`);
            refreshed?.focus();
            refreshed?.scrollIntoView({ block: 'nearest' });
        }
    });

    refs.moveTarget?.addEventListener('change', () => {
        state.move.selectedTargetId = refs.moveTarget.value || '';
        renderTransferModal();
    });

    refs.moveSwitchCopyBtn?.addEventListener('click', () => {
        switchTransferMode('copy');
    });

    refs.moveUnbindBtn?.addEventListener('click', () => {
        unbindTransferClassrooms().catch((error) => {
            showToast(error.message || '解除课堂绑定失败', 'error');
        });
    });

    refs.gradeScoresBody?.addEventListener('input', (event) => {
        const input = event.target.closest('[data-grade-field]');
        if (input) handleGradeScoreInput(input);
    });

    refs.gradeScoresSaveBtn?.addEventListener('click', () => {
        saveGradeScoreEdits().catch((error) => {
            showToast(error.message || '保存成绩修改失败', 'error');
        });
    });

    refs.bindOffering?.addEventListener('change', () => {
        renderBindTargets();
    });
    refs.bindTargets?.addEventListener('change', (event) => {
        const checkbox = event.target.closest('[data-bind-target]');
        if (!checkbox) return;
        const key = checkbox.dataset.bindTarget;
        if (checkbox.checked) {
            state.bind.selected.add(key);
        } else {
            state.bind.selected.delete(key);
        }
        updateBindCount();
    });
    refs.bindSaveBtn?.addEventListener('click', () => {
        submitBindTargets().catch((error) => {
            showToast(error.message || '保存绑定失败', 'error');
        });
    });

    refs.aiExpandBtn?.addEventListener('click', () => {
        openAiExpandModal();
    });

    refs.fileInput?.addEventListener('change', async () => {
        try {
            await uploadFiles(refs.fileInput.files);
        } catch (error) {
            showToast(error.message || '文件上传失败', 'error');
        } finally {
            refs.fileInput.value = '';
        }
    });

    refs.folderInput?.addEventListener('change', async () => {
        try {
            await uploadFiles(refs.folderInput.files);
        } catch (error) {
            showToast(error.message || '文件夹上传失败', 'error');
        } finally {
            refs.folderInput.value = '';
        }
    });

    refs.searchForm?.addEventListener('submit', (event) => {
        event.preventDefault();
    });

    refs.searchInput?.addEventListener('input', (event) => {
        if (rejectUnfocusedIdentityAutofill()) return;
        state.filters.keyword = normalizeKeyword(event.target.value);
        if (refs.searchClearBtn) refs.searchClearBtn.hidden = !state.filters.keyword;
        triggerSearch();
    });

    refs.searchInput?.addEventListener('change', () => {
        if (rejectUnfocusedIdentityAutofill()) return;
    });

    window.addEventListener('pageshow', () => {
        rejectUnfocusedIdentityAutofill();
    });

    refs.searchInput?.addEventListener('keydown', (event) => {
        if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229) return;
        event.preventDefault();
        clearTimeout(state.searchTimer);
        state.filters.keyword = normalizeKeyword(refs.searchInput.value);
        loadLibrary(state.currentParentId, false).catch((error) => {
            showToast(error.message || '搜索材料失败', 'error');
        });
    });

    refs.searchClearBtn?.addEventListener('click', () => {
        clearTimeout(state.searchTimer);
        state.filters.keyword = '';
        updateFilterControls();
        loadLibrary(state.currentParentId, false).catch((error) => {
            showToast(error.message || '刷新搜索失败', 'error');
        });
    });

    refs.filtersToggle?.addEventListener('click', () => {
        setFiltersExpanded(refs.filtersToggle.getAttribute('aria-expanded') !== 'true');
    });

    const reloadForLibraryFilter = (message) => {
        updateFilterToggle();
        loadLibrary(state.currentParentId, false).catch((error) => {
            showToast(error.message || message, 'error');
        });
    };

    refs.kindChips?.addEventListener('click', (event) => {
        const chip = event.target.closest('[data-kind-group]');
        if (!chip) return;
        const key = chip.dataset.kindGroup === 'all' ? '' : normalizeKindFilter(chip.dataset.kindGroup);
        if (key === state.filters.kind) return;
        state.filters.kind = key;
        renderKindChips();
        reloadForLibraryFilter('筛选材料失败');
    });

    refs.viewToggle?.addEventListener('click', (event) => {
        const button = event.target.closest('[data-view]');
        if (!button) return;
        const mode = normalizeViewMode(button.dataset.view, state.viewMode);
        if (mode === state.viewMode) return;
        state.viewMode = mode;
        storeViewMode(state.filters.libraryView, mode);
        renderList();
    });

    refs.filtersClearBtn?.addEventListener('click', () => {
        clearTimeout(state.searchTimer);
        state.filters.keyword = '';
        state.filters.kind = '';
        state.filters.scopeLevel = 'all';
        state.filters.school = '';
        state.filters.department = '';
        state.filters.college = '';
        state.filters.course = '';
        state.filters.className = '';
        state.filters.sortBy = defaultSortBy();
        state.filters.sortOrder = normalizeSortOrder(DEFAULT_SORT_ORDERS[state.filters.sortBy], state.filters.sortBy);
        updateFilterControls();
        reloadForLibraryFilter('清除筛选失败');
    });


    refs.scopeFilter?.addEventListener('change', () => {
        state.filters.scopeLevel = normalizeScopeFilter(refs.scopeFilter.value);
        reloadForLibraryFilter('筛选材料失败');
    });

    refs.schoolFilter?.addEventListener('change', () => {
        state.filters.school = normalizeKeyword(refs.schoolFilter.value);
        reloadForLibraryFilter('筛选材料失败');
    });

    refs.departmentFilter?.addEventListener('change', () => {
        state.filters.department = normalizeKeyword(refs.departmentFilter.value);
        reloadForLibraryFilter('筛选材料失败');
    });

    refs.collegeFilter?.addEventListener('change', () => {
        state.filters.college = normalizeKeyword(refs.collegeFilter.value);
        reloadForLibraryFilter('筛选材料失败');
    });

    refs.courseFilter?.addEventListener('change', () => {
        state.filters.course = normalizeKeyword(refs.courseFilter.value);
        reloadForLibraryFilter('筛选材料失败');
    });

    refs.classFilter?.addEventListener('change', () => {
        state.filters.className = normalizeKeyword(refs.classFilter.value);
        reloadForLibraryFilter('筛选材料失败');
    });

    refs.sortBy?.addEventListener('change', () => {
        state.filters.sortBy = normalizeSortBy(refs.sortBy.value);
        state.filters.sortOrder = normalizeSortOrder(DEFAULT_SORT_ORDERS[state.filters.sortBy], state.filters.sortBy);
        updateFilterControls();
        loadLibrary(state.currentParentId, false).catch((error) => {
            showToast(error.message || '排序材料失败', 'error');
        });
    });

    refs.sortOrder?.addEventListener('change', () => {
        state.filters.sortOrder = normalizeSortOrder(refs.sortOrder.value, state.filters.sortBy);
        loadLibrary(state.currentParentId, false).catch((error) => {
            showToast(error.message || '排序材料失败', 'error');
        });
    });

    refs.selectAll?.addEventListener('change', () => {
        if (refs.selectAll.checked) {
            state.resultIds.forEach((id) => state.selectedIds.add(id));
        } else {
            state.selectedIds.clear();
        }
        renderList();
    });

    refs.selectionMoveBtn?.addEventListener('click', () => {
        openTransferModal('move', getSelectedMaterialIds(), { fromSelection: true });
    });

    refs.selectionCopyBtn?.addEventListener('click', () => {
        openTransferModal('copy', getSelectedMaterialIds(), { fromSelection: true });
    });

    refs.selectionDownloadBtn?.addEventListener('click', async () => {
        try {
            await downloadByIds(getSelectedMaterialIds());
        } catch (error) {
            showToast(error.message || '下载失败', 'error');
        }
    });

    refs.selectionClearBtn?.addEventListener('click', () => {
        state.selectedIds.clear();
        renderList();
    });

    refs.assignSaveBtn?.addEventListener('click', () => {
        saveAssignments().catch((error) => {
            showToast(error.message || '保存课堂分配失败', 'error');
        });
    });

    refs.assignAiBtn?.addEventListener('click', () => {
        runAiAssign().catch((error) => {
            showToast(error.message || 'AI 分配失败', 'error');
        });
    });

    refs.assignOptions?.addEventListener('input', () => {
        updateAiButtonState();
    });

    refs.assignOptions?.addEventListener('click', (event) => {
        if (event.target.type === 'checkbox' || event.target.closest('label.materials-modal-option')) {
            requestAnimationFrame(() => updateAiButtonState());
        }
    });

    refs.detailModalCloseBtn?.addEventListener('click', () => {
        closeDetailModal();
    });

    refs.detailModal?.addEventListener('click', (event) => {
        if (event.target === refs.detailModal) {
            closeDetailModal();
        }
    });

    refs.detail?.addEventListener('click', (event) => {
        const actionButton = event.target.closest('[data-detail-action]');
        const action = actionButton?.dataset.detailAction;
        if (!action || !state.activeDetail) return;
        if (action === 'lessondoc-manage') {
            openLessonDocManager(actionButton.dataset.packId).catch((error) => {
                showToast(error.message || '打开学习文档包失败', 'error');
            });
            return;
        }
        dispatchDetailAction(action);
    });
}

/** Execute an action on `state.activeDetail` (explorer toolbar, context menu, legacy buttons). */
function dispatchDetailAction(action) {
    if (!action || !state.activeDetail) return;
    {
        if (action === 'create-folder' || action === 'create-file') {
            const targetFolderId = state.activeDetail.node_type === 'folder'
                ? Number(state.activeDetail.id)
                : (state.activeDetail.parent_id ? Number(state.activeDetail.parent_id) : null);
            openCreateNodeModal(action === 'create-file' ? 'file' : 'folder', targetFolderId, { fromWorkspace: true });
            return;
        }
        if (action === 'save-properties') {
            saveActiveMaterialProperties().catch((error) => {
                showToast(error.message || '保存属性失败', 'error');
            });
            return;
        }
        if (action === 'save-content') {
            saveActiveMaterialContent().catch((error) => {
                showToast(error.message || '保存内容失败', 'error');
            });
            return;
        }
        if (action === 'repository') {
            openRepositoryModal(state.activeDetail.id).catch((error) => {
                showToast(error.message || '加载仓库信息失败', 'error');
            });
            return;
        }
        if (action === 'edit-grade-scores') {
            openGradeScoresModal(state.activeDetail.id).catch((error) => {
                showToast(error.message || '加载原始成绩失败', 'error');
            });
            return;
        }
        if (action === 'publish-grades') {
            openGradePublicationModal(state.activeDetail);
            return;
        }
        if (action === 'assign') {
            openAssignModal().catch((error) => {
                showToast(error.message || '加载课堂分配失败', 'error');
            });
            return;
        }
        if (action === 'ai-parse') {
            runAiParse().catch((error) => {
                showToast(error.message || 'AI 解析失败', 'error');
            });
            return;
        }
        if (action === 'ai-optimize') {
            openAiRewriteModal('optimize');
            return;
        }
        if (action === 'ai-polish') {
            openAiRewriteModal('polish');
            return;
        }
        if (action === 'ai-regenerate') {
            openAiRewriteModal('regenerate');
            return;
        }
        if (action === 'move') {
            openMoveModal();
            return;
        }
        if (action === 'copy') {
            openCopyModal();
            return;
        }
        if (action === 'bind') {
            openBindModal().catch((error) => {
                showToast(error.message || '加载绑定信息失败', 'error');
            });
            return;
        }
        if (action === 'delete') {
            deleteActiveMaterial().catch((error) => {
                showToast(error.message || '删除材料失败', 'error');
            });
        }
    }
}

function bindSecondaryEvents() {
    refs.aiImportGroup?.addEventListener('change', () => {
        renderAiImportTypes({ preserveStatus: false });
    });

    refs.aiImportType?.addEventListener('change', () => {
        updateAiImportFormatGuide({ preserveStatus: false });
    });
    refs.finalGradeImportOffering?.addEventListener('change', () => {
        populateFinalGradeImportContextFromOffering();
        setAiImportStatus('', 'info');
    });

    refs.aiImportChooseFileBtn?.addEventListener('click', () => {
        if (!state.aiImport.busy) {
            refs.aiImportFileInput?.click();
        }
    });

    refs.aiImportFileInput?.addEventListener('change', () => {
        const selectedFile = refs.aiImportFileInput.files?.[0] || null;
        if (selectedFile && !isAiImportFileAccepted(selectedFile)) {
            state.aiImport.file = null;
            refs.aiImportFileInput.value = '';
            updateAiImportFileLabel();
            setAiImportStatus(getAiImportFormatMismatchMessage(selectedFile), 'warning');
            return;
        }
        state.aiImport.file = selectedFile;
        updateAiImportFileLabel();
        setAiImportStatus('', 'info');
    });

    refs.aiGenerateUploadBtn?.addEventListener('click', () => {
        if (!state.aiGenerate.busy) refs.aiGenerateFileInput?.click();
    });

    refs.aiGenerateFileInput?.addEventListener('change', () => {
        if (state.aiGenerate.busy) {
            refs.aiGenerateFileInput.value = '';
            return;
        }
        addAiGenerateFiles(refs.aiGenerateFileInput.files);
        refs.aiGenerateFileInput.value = '';
    });

    refs.aiGenerateSelected?.addEventListener('click', (event) => {
        const button = event.target.closest('[data-ai-generate-remove]');
        if (!button) return;
        removeAiGenerateAttachment(button.dataset.aiGenerateRemove, button.dataset.id);
    });

    refs.aiGenerateUploadList?.addEventListener('click', (event) => {
        const button = event.target.closest('[data-ai-generate-remove]');
        if (!button) return;
        removeAiGenerateAttachment(button.dataset.aiGenerateRemove, button.dataset.id);
    });

    refs.aiGenerateMaterialList?.addEventListener('click', (event) => {
        const button = event.target.closest('[data-ai-generate-add="material"]');
        if (!button) return;
        selectAiGenerateCandidate('material', button.dataset.id);
    });

    refs.aiGenerateAssignmentList?.addEventListener('click', (event) => {
        const button = event.target.closest('[data-ai-generate-add="assignment"]');
        if (!button) return;
        selectAiGenerateCandidate('assignment', button.dataset.id);
    });

    refs.aiGenerateMaterialQuery?.addEventListener('input', () => triggerAiGenerateCandidateSearch('material'));
    refs.aiGenerateAssignmentQuery?.addEventListener('input', () => triggerAiGenerateCandidateSearch('assignment'));

    refs.aiGenerateGroup?.addEventListener('change', () => {
        state.aiGenerate.blockedReason = '';
        state.aiGenerate.sourceBlockReason = '';
        setAiGenerateStatus('', 'info');
        updateAiGenerateTypeOptions();
        if (!applyProcessGenerateBlockIfNeeded()) {
            refreshAiGenerateSourceGuidance();
        }
    });

    refs.aiGenerateType?.addEventListener('change', () => {
        state.aiGenerate.blockedReason = '';
        state.aiGenerate.sourceBlockReason = '';
        setAiGenerateStatus('', 'info');
        updateAiGeneratePromptPlaceholder();
        if (!applyProcessGenerateBlockIfNeeded()) {
            refreshAiGenerateSourceGuidance();
        }
    });

    refs.detail?.addEventListener('change', (event) => {
        const select = event.target.closest('[data-material-scope-select]');
        if (!select) return;
        updateActiveMaterialScope(select.value).catch((error) => {
            showToast(error.message || '开放范围更新失败', 'error');
            loadMaterialDetail(state.activeDetail?.id).catch(() => {});
        });
    });

    refs.breadcrumbs?.addEventListener('click', (event) => {
        const button = event.target.closest('[data-crumb-id]');
        if (!button) return;
        loadLibrary(Number(button.dataset.crumbId) || null, true).catch((error) => {
            showToast(error.message || '打开目录失败', 'error');
        });
    });

    refs.listBody?.addEventListener('keydown', (event) => {
        if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || !['ArrowDown', 'ArrowUp'].includes(event.key)) return;
        const anchor = event.target.closest('[data-action="card-menu"]');
        const item = anchor && state.items.find(value => Number(value.id) === Number(anchor.closest('.mcard')?.dataset.id));
        if (!item) return;
        event.preventDefault();
        openCardMenu(item, anchor, { focus: event.key === 'ArrowUp' ? 'last' : 'first' });
    });
    refs.listBody?.addEventListener('click', (event) => {
        const pendingDismissButton = event.target.closest('[data-ai-pending-dismiss]');
        if (pendingDismissButton) {
            event.preventDefault();
            event.stopPropagation();
            state.aiPending.delete(pendingDismissButton.dataset.aiPendingDismiss);
            renderList();
            return;
        }

        const taskActionButton = event.target.closest('[data-ai-import-action]');
        if (taskActionButton) {
            event.preventDefault();
            event.stopPropagation();
            const taskId = Number(taskActionButton.dataset.aiImportTaskId || 0);
            const action = taskActionButton.dataset.aiImportAction;
            if (action === 'dismiss') {
                removeAiImportTask(taskId);
                return;
            }
            return;
        }

        const card = event.target.closest('.mcard');
        if (card) {
            const cardId = Number(card.dataset.id);
            const cardItem = state.items.find((entry) => Number(entry.id) === cardId);
            if (!cardItem) return;
            const checkbox = event.target.closest('[data-role="select-item"]');
            if (checkbox) {
                toggleSelection(cardId, checkbox.checked);
                return;
            }
            const actionTarget = event.target.closest('[data-action]');
            const cardAction = actionTarget?.dataset.action || '';
            if (!cardAction || cardAction === 'lessondoc-edit') return;
            if (cardAction === 'card-menu') {
                event.preventDefault();
                openCardMenu(cardItem, actionTarget);
                return;
            }
            runCardAction(cardAction, cardItem).catch((error) => {
                showToast(error.message || '操作失败', 'error');
            });
            return;
        }

        const row = event.target.closest('.materials-row');
        if (!row) return;

        const materialId = Number(row.dataset.id);
        const item = state.items.find((entry) => Number(entry.id) === materialId);
        if (!item) return;

        const checkbox = event.target.closest('[data-role="select-item"]');
        if (checkbox) {
            toggleSelection(materialId, checkbox.checked);
            return;
        }

        const action = event.target.closest('[data-action]')?.dataset.action;
        if (action === 'open') {
            openFolder(materialId, true);
            return;
        }
        if (action === 'preview') {
            previewMaterial(materialId);
            return;
        }
        if (action === 'render') {
            renderMaterial(materialId);
            return;
        }
        if (action === 'view-doc') {
            viewLearningDocument(materialId);
            return;
        }
        if (action === 'download') {
            downloadByIds([materialId]).catch((error) => {
                showToast(error.message || '下载失败', 'error');
            });
            return;
        }
        if (action === 'details') {
            openMaterialDetail(materialId).catch((error) => {
                showToast(error.message || '加载详情失败', 'error');
            });
            return;
        }
        if (action === 'repository') {
            state.activeMaterialId = materialId;
            renderList();
            openRepositoryModal(materialId).catch((error) => {
                showToast(error.message || '加载仓库信息失败', 'error');
            });
            return;
        }
        if (action === 'refresh-final-material') {
            refreshGeneratedFinalMaterial(materialId, event.target.closest('[data-action]'));
            return;
        }
        if (action === 'lessondoc-edit') return;
        if (action === 'lessondoc-manage') {
            // 学习文档包课次管理：复用课程页那套向导（管理面板 + 绑定/主题/引擎）。
            const packId = event.target.closest('[data-action]')?.dataset.packId;
            openLessonDocManager(packId).catch((error) => {
                showToast(error.message || '打开学习文档包失败', 'error');
            });
            return;
        }

        openMaterialDetail(materialId).catch((error) => {
            showToast(error.message || '加载详情失败', 'error');
        });
    });

    refs.listBody?.addEventListener('dblclick', (event) => {
        const row = event.target.closest('.materials-row');
        if (!row) return;

        const materialId = Number(row.dataset.id);
        const item = state.items.find((entry) => Number(entry.id) === materialId);
        if (!item) return;

        openMaterialDetail(materialId).catch((error) => {
            showToast(error.message || '加载详情失败', 'error');
        });
    });

    refs.repositoryUpdateBtn?.addEventListener('click', () => {
        executeRepositoryAction('update').catch((error) => {
            showToast(error.message || '仓库更新失败', 'error');
        });
    });

    refs.repositoryPushBtn?.addEventListener('click', () => {
        executeRepositoryAction('commit_push').catch((error) => {
            showToast(error.message || '提交并推送失败', 'error');
        });
    });

    refs.repositoryAuthBtn?.addEventListener('click', () => {
        openRepositoryCredentialModal();
    });

    refs.repositoryCommandRunBtn?.addEventListener('click', () => {
        executeRepositoryAction('custom', refs.repositoryCommandInput?.value || '').catch((error) => {
            showToast(error.message || 'Git 命令执行失败', 'error');
        });
    });

    refs.repositoryAutoBindRunBtn?.addEventListener('click', () => {
        runRepositoryAutoBind().catch((error) => {
            showToast(error.message || 'README 自动绑定失败', 'error');
        });
    });

    refs.repositoryAutoBindDismissBtn?.addEventListener('click', () => {
        state.repository.autoBindCandidates = [];
        state.repository.autoBindResult = null;
        renderRepositoryAutoBindPanel();
    });

    refs.repositoryCommandInput?.addEventListener('keydown', (event) => {
        if (event.key !== 'Enter') return;
        event.preventDefault();
        executeRepositoryAction('custom', refs.repositoryCommandInput.value || '').catch((error) => {
            showToast(error.message || 'Git 命令执行失败', 'error');
        });
    });

    refs.repositoryCredentialForm?.addEventListener('submit', (event) => {
        event.preventDefault();
        saveRepositoryCredential().catch((error) => {
            showToast(error.message || '保存凭据失败', 'error');
        });
    });

    refs.repositoryCredentialForm?.addEventListener('keydown', (event) => {
        if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229 || event.target?.tagName === 'SELECT') return;
        event.preventDefault();
        saveRepositoryCredential().catch((error) => {
            showToast(error.message || '保存凭据失败', 'error');
        });
    });

    refs.repositoryCredentialSaveBtn?.addEventListener('click', () => {
        saveRepositoryCredential().catch((error) => {
            showToast(error.message || '保存凭据失败', 'error');
        });
    });

    headerMenus.create = bindMaterialHeaderMenu(refs.createMenuBtn, refs.createDropdown);
    headerMenus.upload = bindMaterialHeaderMenu(refs.uploadMenuBtn, refs.uploadDropdown, {
        fileButton: refs.directUploadBtn, fileInput: refs.fileInput,
    });
    window.addEventListener('pagehide', () => {
        closeCardMenu();
        headerMenus.create?.destroy(); headerMenus.upload?.destroy();
    }, { once: true });
}

const initialAiGeneratePreset = getInitialAiGeneratePreset();
const initialAiImportPreset = getInitialAiImportPreset();

hydrateAiImportDismissals();
bindEvents();
bindSecondaryEvents();
enhancePromptPoolInputs(document);
updateFilterControls();

loadLibrary(state.currentParentId, false).catch(async (error) => {
    if (state.currentParentId) {
        try {
            state.currentParentId = null;
            await loadLibrary(null, false);
            return;
        } catch {
            // fallback to original error below
        }
    }
    console.error(error);
    refs.listBody.innerHTML = `<div class="materials-empty">加载材料失败：${escapeHtml(error.message || '未知错误')}</div>`;
});

if (initialAiGeneratePreset?.open) {
    window.setTimeout(() => openAiGenerateModal(initialAiGeneratePreset), 0);
}

if (initialAiImportPreset?.open) {
    window.setTimeout(() => openAiImportModal(initialAiImportPreset), 0);
}

openInitialClassroomGenerateIfRequested();
