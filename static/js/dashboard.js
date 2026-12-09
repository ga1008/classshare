import { formatDate, showMessage } from '/static/js/ui.js';
import { createScheduleDeck, countScheduleLessons } from '/static/js/course_schedule_deck.js?v=deck3d-20261209';
import { connectScheduleLayer } from './lq/schedule-bridge.js';
import { createAcademicScheduleSync } from '/static/js/academic_schedule_sync.js?v=academic-sync-20261209';
import { initStudentDashboardSchedule } from '/static/js/student_dashboard_schedule.js?v=academic-schedule-20260919';
import { bindSelection } from './lq/selection.js';
import { adoptDomainControl } from './lq/domain-controls.js';
import { enhanceNavMenus } from './lq/nav-menu.js';
import { getLayerSystem } from './lq/layer.js';

const root = document.querySelector('[data-dashboard-root]');
initStudentDashboardSchedule(root);
if (root) {
    enhanceNavMenus(root);
    const scheduleToolsTrigger = root.querySelector('#dashboard-schedule-tools--lq-trigger');
    if (scheduleToolsTrigger && !scheduleToolsTrigger.title) {
        scheduleToolsTrigger.title = '日程工具';
    }
}

function normalizeText(value) {
    return String(value || '')
        .toLowerCase()
        .replace(/\s+/g, ' ')
        .trim();
}

function compactText(value) {
    return normalizeText(value).replace(/\s+/g, '');
}

function toNumber(value) {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : 0;
}

// Selector for interactive descendants that should keep their own click
// behaviour instead of triggering whole-card navigation.
const INTERACTIVE_CARD_CHILD = 'a, button, input, select, textarea, label, [role="button"], [data-timeline-axis], [contenteditable="true"]';

/**
 * Make each offering card fully clickable: a click (or Enter/Space when the
 * card is focused) anywhere outside an interactive child navigates to the
 * classroom, reusing the existing "进入课堂" link as the source of truth.
 * @param {HTMLElement[]} cards
 */
function setupOfferingCardNavigation(cards) {
    cards.forEach((card) => {
        const enterLink = card.querySelector('[data-offering-enter], a[href^="/classroom/"]');
        const href = enterLink && enterLink.getAttribute('href');
        if (!href) {
            return;
        }
        card.addEventListener('click', (event) => {
            if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
                return;
            }
            if (event.target.closest(INTERACTIVE_CARD_CHILD)) {
                return;
            }
            const selection = window.getSelection();
            if (selection && selection.toString().trim()) {
                return;
            }
            window.location.assign(href);
        });
    });
}

if (root) {
    const cards = Array.from(root.querySelectorAll('[data-offering-card]'));
    setupOfferingCardNavigation(cards);
    const filterButtons = Array.from(root.querySelectorAll('[data-filter-value]'));
    const groupModeButtons = Array.from(root.querySelectorAll('[data-group-mode]'));
    const searchForm = root.querySelector('[data-dashboard-search-form]');
    const semesterSelect = root.querySelector('[data-semester-filter]');
    const filterField = root.querySelector('[data-dashboard-filter-field]');
    const searchInput = root.querySelector('[data-dashboard-search]');
    const visibleCount = root.querySelector('[data-visible-count]');
    const resultsSummary = root.querySelector('[data-results-summary]');
    const offeringList = root.querySelector('[data-offering-list]');
    const emptySearch = root.querySelector('[data-empty-search]');
    const resetButton = root.querySelector('[data-reset-search]');
    const semesterCalendarRoot = document.querySelector('[data-semester-calendar-root]');
    const emptySearchChips = root.querySelector('[data-empty-search-chips]');
    const emptySearchSuggestions = root.querySelector('[data-empty-search-suggestions]');
    const dashboardRole = root.dataset.dashboardRole || 'teacher';
    const storagePrefix = `dashboard-workspace:${dashboardRole}`;

    const cardState = new Map();
    const collator = new Intl.Collator('zh-Hans-CN', { numeric: true, sensitivity: 'base' });
    const recentActivityDays = toNumber(root.dataset.recentActivityDays) || 14;
    const groupModeLabels = {
        department: '系别班级',
        course: '课程',
        schedule3d: '3D课表',
        flat: '列表',
    };
    const allowedGroupModes = new Set(groupModeButtons.map((button) => button.dataset.groupMode || 'department'));
    const filterLabels = new Map(
        filterButtons.map((button) => [
            button.dataset.filterValue || 'all',
            button.dataset.filterLabel || button.textContent.trim(),
        ]),
    );
    const allowedFilters = new Set(filterButtons.map((button) => button.dataset.filterValue || 'all'));
    const initialFilter = root.dataset.initialFilter || 'all';
    const savedGroupMode = readStorageValue(`${storagePrefix}:group-mode`);
    const initialGroupMode = root.dataset.initialGroupMode || 'flat';
    let activeFilter = allowedFilters.has(initialFilter)
        ? initialFilter
        : filterButtons.find((button) => button.classList.contains('is-active'))?.dataset.filterValue || 'all';
    let activeGroupMode = groupModeButtons.length
        ? (allowedGroupModes.has(savedGroupMode) ? savedGroupMode : initialGroupMode)
        : 'flat';
    if (groupModeButtons.length && !allowedGroupModes.has(activeGroupMode)) {
        activeGroupMode = 'department';
    }
    let groupSectionSerial = 0;
    let isComposing = false;
    let searchTimerId = 0;

    const collapsedGroups = new Set(readJsonStorage(`${storagePrefix}:collapsed-groups`, []));

    cards.forEach((card) => {
        const searchText = String(card.dataset.searchText || '');
        cardState.set(card, {
            searchNormalized: normalizeText(searchText),
            searchCompact: compactText(searchText),
            department: normalizeGroupLabel(card.dataset.department, '未分类'),
            className: normalizeGroupLabel(card.dataset.className, '未命名班级'),
            classId: String(card.dataset.classId || ''),
            courseName: normalizeGroupLabel(card.dataset.courseName, '未命名课程'),
            courseId: String(card.dataset.courseId || ''),
            activityScore: toNumber(card.dataset.activityScore),
            recentUserCount: toNumber(card.dataset.recentUserCount),
            recentLoginCount: toNumber(card.dataset.recentLoginCount),
            lastActivitySort: toNumber(card.dataset.lastActivitySort),
            semesterKey: String(card.dataset.semesterKey || ''),
            semesterLabel: String(card.dataset.semesterLabel || '未设学期'),
            visible: !card.hidden,
        });
    });

    // 学年学期筛选：默认定位今天所在学期；用户显式选择后记忆。
    const currentSemesterKey = String(root.dataset.currentSemesterKey || '');
    const semesterOptionValues = new Set(
        Array.from(semesterSelect?.options || []).map((option) => option.value),
    );
    let activeSemesterKey = '';
    if (semesterSelect) {
        const savedSemesterKey = readStorageValue(`${storagePrefix}:semester-key`);
        if (savedSemesterKey !== null && savedSemesterKey !== undefined && semesterOptionValues.has(savedSemesterKey)) {
            activeSemesterKey = savedSemesterKey;
        } else if (currentSemesterKey && semesterOptionValues.has(currentSemesterKey)) {
            activeSemesterKey = currentSemesterKey;
        }
        semesterSelect.value = activeSemesterKey;
    }
    function enhanceSemesterSelect(select, label) {
        if (!root.hasAttribute('data-lq-dashboard') || !select?.isConnected) return null;
        if (!select.hasAttribute('aria-label')) select.setAttribute('aria-label', label);
        const binding = bindSelection(select);
        const wrapper = binding.input.parentElement;
        if (!wrapper.classList.contains('dashboard-semester-selection')) {
            wrapper.classList.add('dashboard-semester-selection');
            binding.input.addEventListener('click', () => binding.open());
        }
        binding.refresh();
        return binding;
    }
    const semesterSelection = enhanceSemesterSelect(semesterSelect, '课堂筛选学期');

    function semesterKeyToTerm(key) {
        // 规范学期 key = identity.code，如 "2025-2026-2"（学年区间 + 学期号）。
        const matched = /^(\d{4}-\d{4})-([123])$/.exec(String(key || ''));
        return matched ? { year: matched[1], term: matched[2] } : null;
    }

    function activeSemesterLabel() {
        const option = semesterSelect?.selectedOptions?.[0];
        return option ? option.textContent.replace(/（\d+）\s*$/, '').trim() : '';
    }

    const formatDateNodes = () => {
        root.querySelectorAll('[data-datetime]').forEach((node) => {
            const value = node.getAttribute('data-datetime');
            if (!value) {
                return;
            }
            node.textContent = formatDate(value);
        });
    };

    const updateFilterUi = () => {
        filterButtons.forEach((button) => {
            const isActive = (button.dataset.filterValue || 'all') === activeFilter;
            button.classList.toggle('is-active', isActive);
            button.setAttribute('aria-current', String(isActive));
        });
    };

    const updateGroupModeUi = () => {
        groupModeButtons.forEach((button) => {
            const isActive = (button.dataset.groupMode || '') === activeGroupMode;
            button.classList.toggle('is-active', isActive);
            // One state machine for both aria vocabularies: the `dashboard` family
            // renders real tabs (role="tab") server-side, the legacy DOM keeps
            // role="group" buttons. Branch on the element's actual role instead
            // of duplicating a second query/update pass.
            if (button.getAttribute('role') === 'tab') {
                button.setAttribute('aria-selected', String(isActive));
                button.tabIndex = isActive ? 0 : -1;
            } else {
                button.setAttribute('aria-pressed', String(isActive));
            }
        });
    };

    const syncSearchForm = () => {
        if (filterField) {
            filterField.value = activeFilter || 'all';
        }
    };

    const buildResultsSummary = (keyword) => {
        const fragments = [];
        if (activeSemesterKey) {
            fragments.push(`学期：${activeSemesterLabel() || activeSemesterKey}`);
        }
        if (activeFilter !== 'all') {
            fragments.push(`筛选：${filterLabels.get(activeFilter) || activeFilter}`);
        }
        if (keyword) {
            fragments.push(`关键词：${keyword}`);
        }
        if (groupModeButtons.length && activeGroupMode !== 'flat') {
            fragments.push(`归纳：${groupModeLabels[activeGroupMode] || activeGroupMode}`);
        }
        return fragments.length ? fragments.join(' · ') : '显示全部课堂';
    };

    const syncUrlState = (keyword) => {
        const url = new URL(window.location.href);
        if (activeFilter) {
            url.searchParams.set('filter', activeFilter);
        } else {
            url.searchParams.delete('filter');
        }
        if (keyword) {
            url.searchParams.set('q', keyword);
        } else {
            url.searchParams.delete('q');
        }
        const nextUrl = `${url.pathname}${url.search}${url.hash}`;
        const currentUrl = `${window.location.pathname}${window.location.search}${window.location.hash}`;
        if (nextUrl !== currentUrl) {
            window.history.replaceState({}, '', nextUrl);
        }
    };

    const clearSearchCriterion = (kind) => {
        if (kind === 'filter') {
            activeFilter = 'all';
        }
        if (kind === 'keyword' && searchInput) {
            searchInput.value = '';
        }
        applyFilters();
    };

    const getSuggestionScore = (state, keyword) => {
        const compactKeyword = compactText(keyword);
        if (!compactKeyword) {
            return 0;
        }
        const pairs = [];
        for (let index = 0; index < compactKeyword.length - 1; index += 1) {
            pairs.push(compactKeyword.slice(index, index + 2));
        }
        const tokens = pairs.length ? pairs : Array.from(new Set(compactKeyword.split('')));
        return tokens.reduce((score, token) => score + (state.searchCompact.includes(token) ? token.length : 0), 0);
    };

    const renderEmptySearchHelp = (keyword) => {
        if (!emptySearch) {
            return;
        }
        if (emptySearchChips) {
            emptySearchChips.replaceChildren();
            const chips = [];
            if (activeFilter !== 'all') {
                chips.push({
                    kind: 'filter',
                    label: `筛选：${filterLabels.get(activeFilter) || activeFilter}`,
                });
            }
            if (keyword) {
                chips.push({
                    kind: 'keyword',
                    label: `关键词：${keyword}`,
                });
            }
            chips.forEach((chip) => {
                const button = document.createElement('button');
                button.type = 'button';
                button.className = 'dashboard-empty-search__chip';
                adoptDomainControl(button);
                button.dataset.emptySearchChip = chip.kind;
                button.textContent = `${chip.label} ×`;
                emptySearchChips.appendChild(button);
            });
        }

        if (!emptySearchSuggestions) {
            return;
        }
        emptySearchSuggestions.replaceChildren();
        const suggestions = cards
            .map((card) => ({ card, state: cardState.get(card) }))
            .filter((item) => item.state)
            .map((item) => ({
                ...item,
                score: getSuggestionScore(item.state, keyword),
            }))
            .filter((item) => item.score > 0)
            .sort((a, b) => b.score - a.score || compareCardsByActivity(a.card, b.card))
            .slice(0, 3);
        if (!suggestions.length) {
            return;
        }
        const title = document.createElement('strong');
        title.textContent = '你可能想找';
        const list = document.createElement('div');
        list.className = 'dashboard-empty-search__suggestion-list';
        suggestions.forEach(({ card, state }) => {
            const href = card.querySelector('[data-offering-enter]')?.getAttribute('href') || '#';
            const link = document.createElement('a');
            link.href = href;
            link.className = 'dashboard-empty-search__suggestion';
            adoptDomainControl(link, { kind: 'choice' }); link.dataset.lqShape = 'surface';
            const name = document.createElement('span');
            name.textContent = state.courseName || card.dataset.courseName || '课堂';
            const meta = document.createElement('small');
            meta.textContent = [state.className, card.dataset.teacherName].filter(Boolean).join(' · ') || '进入课堂查看';
            link.append(name, meta);
            list.appendChild(link);
        });
        emptySearchSuggestions.append(title, list);
    };

    const matchesFilter = (card) => {
        if (activeFilter === 'attention') {
            return card.dataset.attention === 'true';
        }
        if (activeFilter === 'recent') {
            return card.dataset.recent === 'true';
        }
        if (activeFilter === 'progress') {
            return card.dataset.progress === 'true';
        }
        return true;
    };

    const applyFilters = ({ syncUrl = true } = {}) => {
        semesterSelection?.refresh();
        // Student collection filtering lives inside the course schedule only.
        // The teacher's legacy classroom filters still scope their workspace.
        if (dashboardRole === 'student') return;
        const keyword = String(searchInput?.value || '')
            .replace(/\s+/g, ' ')
            .trim();
        const normalizedKeyword = normalizeText(keyword);
        const compactKeyword = normalizedKeyword.replace(/\s+/g, '');
        let count = 0;
        const visibleCards = [];

        cards.forEach((card) => {
            const state = cardState.get(card);
            const normalizedSearch = state?.searchNormalized || '';
            const compactSearch = state?.searchCompact || normalizedSearch.replace(/\s+/g, '');
            const matchesKeyword = !normalizedKeyword
                || normalizedSearch.includes(normalizedKeyword)
                || (compactKeyword && compactSearch.includes(compactKeyword));
            const matchesSemester = !activeSemesterKey
                || (state?.semesterKey || '') === activeSemesterKey;
            const visible = Boolean(matchesKeyword && matchesSemester && matchesFilter(card));
            if (state) {
                state.visible = visible;
            }
            card.hidden = !visible;
            card.setAttribute('aria-hidden', visible ? 'false' : 'true');
            if (visible) {
                count += 1;
                visibleCards.push(card);
            }
        });

        if (visibleCount) {
            visibleCount.textContent = String(count);
        }
        if (resultsSummary) {
            resultsSummary.textContent = buildResultsSummary(keyword);
        }
        // 3D课表模式不依赖课堂卡片的可见性：始终显示课表面板，不显示空态。
        const isSchedule3d = groupModeButtons.length && activeGroupMode === 'schedule3d';
        if (offeringList) {
            offeringList.hidden = isSchedule3d ? false : count === 0;
            renderOfferingList(visibleCards);
        }
        if (emptySearch) {
            emptySearch.hidden = isSchedule3d || count !== 0;
            if (!emptySearch.hidden) {
                renderEmptySearchHelp(keyword);
            }
        }
        if (resetButton) {
            resetButton.hidden = !(keyword || activeFilter !== 'all');
        }

        const scope = {
            active: Boolean(keyword || activeFilter !== 'all' || activeSemesterKey),
            offeringIds: visibleCards.map((card) => Number(card.dataset.offeringId)).filter(Boolean),
        };
        root.dataset.dashboardScope = JSON.stringify(scope);
        window.dispatchEvent(new CustomEvent('lanshare:dashboard-scope', { detail: scope }));
        updateFilterUi();
        updateGroupModeUi();
        syncSearchForm();
        if (syncUrl) {
            syncUrlState(keyword);
        }
    };

    const scheduleApplyFilters = () => {
        window.clearTimeout(searchTimerId);
        searchTimerId = window.setTimeout(() => {
            applyFilters();
        }, 100);
    };

    filterButtons.forEach((button) => {
        button.addEventListener('click', (event) => {
            event.preventDefault();
            activeFilter = button.dataset.filterValue || 'all';
            applyFilters();
        });
    });

    groupModeButtons.forEach((button) => {
        button.addEventListener('click', () => {
            const nextMode = button.dataset.groupMode || 'department';
            if (!allowedGroupModes.has(nextMode) || nextMode === activeGroupMode) {
                return;
            }
            activeGroupMode = nextMode;
            writeStorageValue(`${storagePrefix}:group-mode`, activeGroupMode);
            applyFilters();
        });
    });

    // Roving tabindex + Left/Right arrow navigation, only meaningful when the
    // `dashboard` family rendered real role="tab" buttons server-side.
    if (groupModeButtons.length && groupModeButtons[0].getAttribute('role') === 'tab') {
        const tablist = groupModeButtons[0].parentElement;
        tablist?.addEventListener('keydown', (event) => {
            if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') {
                return;
            }
            event.preventDefault();
            const currentIndex = groupModeButtons.findIndex((button) => button === document.activeElement);
            const baseIndex = currentIndex >= 0 ? currentIndex : groupModeButtons.findIndex((button) => button.getAttribute('aria-selected') === 'true');
            const delta = event.key === 'ArrowRight' ? 1 : -1;
            const nextIndex = (baseIndex + delta + groupModeButtons.length) % groupModeButtons.length;
            const nextButton = groupModeButtons[nextIndex];
            nextButton.focus();
            nextButton.click();
        });
    }

    searchForm?.addEventListener('submit', (event) => {
        event.preventDefault();
        applyFilters();
    });

    semesterSelect?.addEventListener('change', () => {
        activeSemesterKey = semesterSelect.value || '';
        writeStorageValue(`${storagePrefix}:semester-key`, activeSemesterKey);
        scheduleDeckSelectedTerm = null;
        // 3D课表模式：顶部学期切换直接驱动课表数据重载。
        applyFilters();
    });

    searchInput?.addEventListener('compositionstart', () => {
        isComposing = true;
    });

    searchInput?.addEventListener('compositionend', () => {
        isComposing = false;
        applyFilters();
    });

    searchInput?.addEventListener('input', () => {
        if (isComposing) {
            return;
        }
        scheduleApplyFilters();
    });

    searchInput?.addEventListener('search', () => {
        applyFilters();
    });

    searchInput?.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') {
            searchInput.value = '';
            applyFilters();
            searchInput.blur();
        }
    });

    document.addEventListener('keydown', (event) => {
        if (!searchInput || event.defaultPrevented || event.key !== '/') {
            return;
        }
        if (window.matchMedia('(max-width: 720px), (pointer: coarse)').matches) {
            return;
        }
        if (isNativeInteractiveElement(event.target)) {
            return;
        }
        event.preventDefault();
        searchInput.focus({ preventScroll: true });
        searchInput.select();
    });

    emptySearch?.addEventListener('click', (event) => {
        const button = event.target.closest('[data-empty-search-chip]');
        if (!button) {
            return;
        }
        clearSearchCriterion(button.dataset.emptySearchChip || '');
    });


    resetButton?.addEventListener('click', () => {
        activeFilter = 'all';
        if (searchInput) {
            searchInput.value = '';
        }
        applyFilters();
    });

    /* ---------------- 3D课表归纳方式 ----------------
     * 复用可移植的 course_schedule_deck 模块，仅提供学年学期切换，
     * 不显示课时统计页的课程/班级筛选与归集信息。面板与 deck 实例
     * 跨 applyFilters 重渲染持久存在，DOM 节点被移动而非重建。
     *
     * 这些 let 声明必须排在下面的 applyFilters({syncUrl:false}) 首次调用之前：
     * 若上次访问时归纳方式记忆为 schedule3d，首次调用就会同步触发
     * renderOfferingList → getScheduleDeckPanel，在声明语句执行前引用
     * 会命中暂时性死区（TDZ）抛 ReferenceError，导致整个模块脚本中断
     * 执行——3D课表面板、归纳方式按钮、搜索等全部失效（一度表现为
     * "从新建课堂页面返回后 3D 课表一片空白"）。 */
    let scheduleDeckPanel = null;
    let scheduleDeck = null;
    let scheduleDeckStatus = null;
    let scheduleDeckAlert = null;
    let scheduleDeckAlertCount = null;
    let scheduleDeckAlertList = null;
    let scheduleDeckLoaded = false;
    let scheduleDeckLoading = false;
    let scheduleDeckOverview = null;
    let scheduleDeckTermKey = null;
    let scheduleDeckRequest = null;
    let scheduleDeckSelectedTerm = null;
    let scheduleDeckUnsupportedTerm = false;

    const useCompactScheduleDock = dashboardRole === 'teacher' && root.hasAttribute('data-lq-dashboard');
    const scheduleSyncButton = root.querySelector('[data-academic-schedule-sync]');
    const scheduleSyncHome = root.querySelector('[data-schedule-sync-home]');
    const scheduleSyncFeedbackHost = useCompactScheduleDock ? document.createElement('div') : null;
    if (scheduleSyncFeedbackHost) {
        scheduleSyncFeedbackHost.className = 'ls-schedule-sync-feedback';
        searchForm?.parentElement?.appendChild(scheduleSyncFeedbackHost);
    }

    function syncScheduleDockPlacement(isSchedule3d) {
        if (!useCompactScheduleDock) return;
        if (scheduleSyncButton) {
            if (isSchedule3d && scheduleDeck) {
                const slot = scheduleDeck.getDockSlot?.();
                if (slot && scheduleSyncButton.parentElement !== slot) {
                    slot.prepend(scheduleSyncButton);
                }
                scheduleSyncButton.classList.add('cs-dock-btn');
            } else {
                if (scheduleSyncHome && scheduleSyncButton.parentElement !== scheduleSyncHome) {
                    scheduleSyncHome.appendChild(scheduleSyncButton);
                }
                scheduleSyncButton.classList.remove('cs-dock-btn');
            }
        }
        if (scheduleSyncFeedbackHost) {
            const targetHost = isSchedule3d && scheduleDeck
                ? scheduleDeck.getSyncFeedbackHost?.()
                : searchForm?.parentElement;
            if (targetHost && scheduleSyncFeedbackHost.parentElement !== targetHost) {
                targetHost.appendChild(scheduleSyncFeedbackHost);
            }
        }
    }

    function updateScheduleDeckAlert(notes = []) {
        if (!scheduleDeckAlert || !scheduleDeckAlertList) return;
        const cleanNotes = Array.isArray(notes) ? notes.filter(Boolean) : [];
        if (!cleanNotes.length) {
            scheduleDeckAlert.hidden = true;
            scheduleDeckAlert.removeAttribute('open');
            scheduleDeckAlertList.replaceChildren();
            return;
        }
        scheduleDeckAlertList.replaceChildren(...cleanNotes.map((note) => {
            const item = document.createElement('li');
            item.textContent = note;
            return item;
        }));
        if (scheduleDeckAlertCount) {
            scheduleDeckAlertCount.textContent = String(cleanNotes.length);
        }
        const summary = scheduleDeckAlert.querySelector('summary');
        if (summary) {
            const label = `${cleanNotes.length} 条课表同步核对提示`;
            summary.setAttribute('aria-label', label);
            summary.title = label;
        }
        scheduleDeckAlert.hidden = false;
    }

    const scheduleEditorUrl = (term) => (term?.year ? `/manage/academic/course-schedule/editor?year=${encodeURIComponent(term.year)}&term=${encodeURIComponent(term.term)}` : '/manage/academic/course-schedule/editor');
    const currentScheduleTerm = () => scheduleDeckSelectedTerm || semesterKeyToTerm(activeSemesterKey) || scheduleDeckOverview?.selected_term || {};
    const scheduleContext = () => { const value = currentScheduleTerm(); return `${value.year || ''}|${value.term || ''}`; };
    if (dashboardRole === 'teacher') createAcademicScheduleSync({
        button: scheduleSyncButton, feedbackHost: scheduleSyncFeedbackHost, getTerm: currentScheduleTerm, getContext: scheduleContext,
        getOverview: () => scheduleDeckOverview, getEditorUrl: scheduleEditorUrl,
        onStart: () => { scheduleDeckRequest?.abort(); scheduleDeckRequest = null; scheduleDeckLoading = false; },
        onSuccess: (data, { context }) => {
            if (scheduleContext() !== context) { showMessage('教务同步完成，已保留你当前切换后的学期。', 'info'); return; }
            scheduleDeckRequest?.abort(); scheduleDeckRequest = null;
            const previous = scheduleContext(), selected = data.overview.selected_term;
            if (selected) {
                scheduleDeckSelectedTerm = { year: selected.year, term: selected.term };
                const semesterKey = `${selected.year}-${selected.term}`;
                activeSemesterKey = semesterOptionValues.has(semesterKey) ? semesterKey : '';
                if (semesterSelect) semesterSelect.value = activeSemesterKey;
            }
            scheduleDeckOverview = data.overview; scheduleDeckLoaded = true; scheduleDeckLoading = false;
            scheduleDeckTermKey = scheduleContext(); scheduleDeckUnsupportedTerm = false;
            getScheduleDeckPanel();
            setScheduleDeckStatus('');
            updateScheduleDeckScope({ keepWeek: previous === scheduleContext() });
            applyFilters({ syncUrl: false });
            window.dispatchEvent(new CustomEvent('lanshare:dashboard-calendar-invalidate'));
        },
        onMessage: (message, tone) => showMessage(message, tone),
    });

    syncSearchForm();
    updateFilterUi();
    updateGroupModeUi();
    applyFilters({ syncUrl: false });
    formatDateNodes();

    let semesterCalendarController = null;
    let semesterCalendarLoading = null;
    let calendarScope = null;
    try {
        const initialScope = JSON.parse(root.dataset.dashboardScope || '{}');
        if (initialScope.active) calendarScope = initialScope.offeringIds || [];
    } catch { /* Keep the authorized complete calendar when there is no stored scope. */ }
    let appliedCalendarScope = null;
    let baseCalendarConfig = structuredClone(window.DASHBOARD_SEMESTER_CALENDAR || {});
    let calendarRefreshPromise = null;
    let calendarStatus = null;
    function setCalendarStatus(message = '') {
        if (!semesterCalendarRoot) return;
        if (!calendarStatus) {
            calendarStatus = document.createElement('p');
            calendarStatus.className = 'ls-error';
            calendarStatus.setAttribute('role', 'status');
            semesterCalendarRoot.prepend(calendarStatus);
        }
        calendarStatus.textContent = message;
        calendarStatus.hidden = !message;
    }
    const belongsToScope = (todo, scope) => !scope || scope.includes(Number(todo.class_offering_id || todo.offering_id || 0));
    const recountOverview = (overview) => {
        const items = overview.items || [];
        return {
            ...overview,
            summary: {
                ...overview.summary,
                total_count: items.length,
                open_count: items.filter((item) => overview.canonical_workspace ? item.is_actionable : !item.is_completed).length,
                manual_count: items.filter((item) => item.source_type === 'manual').length,
                due_soon_count: items.filter((item) => String(item.relative_due_label || '').includes('后截止')).length,
                no_deadline_count: items.filter((item) => item.no_deadline).length,
            },
            weeks: (overview.weeks || []).map((week) => ({ ...week, todo_count: (week.todos || []).length, open_count: (week.todos || []).filter((item) => overview.canonical_workspace ? item.is_actionable : !item.is_completed).length })),
        };
    };
    function rememberCalendarChanges() {
        if (!semesterCalendarController) return;
        const current = semesterCalendarController.getSemesters();
        (baseCalendarConfig.semesters || []).forEach((semester) => {
            const view = current.find((entry) => Number(entry.id) === Number(semester.id));
            if (!view?.todo_overview) return;
            const overview = semester.todo_overview || { items: [], weeks: [], summary: {} };
            if (overview.canonical_workspace) return;
            const edited = view.todo_overview;
            overview.items = [...(overview.items || []).filter((item) => !belongsToScope(item, appliedCalendarScope)), ...(edited.items || [])];
            overview.weeks = (overview.weeks || []).map((week) => ({
                ...week,
                todos: [...(week.todos || []).filter((item) => !belongsToScope(item, appliedCalendarScope)), ...(edited.weeks?.find((entry) => entry.key === week.key)?.todos || [])],
            }));
            semester.todo_overview = recountOverview(overview);
        });
    }
    function calendarSemestersForScope() {
        return (baseCalendarConfig.semesters || []).map((semester) => {
            const copy = structuredClone(semester);
            if (!calendarScope) return copy;
            const overview = copy.todo_overview || { items: [], weeks: [], summary: {} };
            overview.items = (overview.items || []).filter((item) => belongsToScope(item, calendarScope));
            overview.weeks = (overview.weeks || []).map((week) => ({ ...week, todos: (week.todos || []).filter((item) => belongsToScope(item, calendarScope)) }));
            copy.todo_overview = recountOverview(overview);
            copy.todo_create_options = (copy.todo_create_options || []).filter((option) => belongsToScope(option, calendarScope));
            return copy;
        });
    }
    window.addEventListener('lanshare:dashboard-calendar-scope', (event) => {
        const next = event.detail?.offeringIds ?? null;
        if (JSON.stringify(next) === JSON.stringify(calendarScope)) return;
        rememberCalendarChanges();
        calendarScope = next;
        if (semesterCalendarController) {
            semesterCalendarController.setSemesters(calendarSemestersForScope(), { preserveSelection: true, preserveViewport: true });
            appliedCalendarScope = calendarScope;
        }
    });
    async function refreshDashboardCalendar() {
        if (calendarRefreshPromise) return calendarRefreshPromise;
        calendarRefreshPromise = (async () => {
            try {
                const response = await fetch('/api/dashboard/calendar', { credentials: 'same-origin', headers: { Accept: 'application/json' } });
                const payload = await response.json().catch(() => ({}));
                if (!response.ok || payload.status !== 'success' || !payload.calendar) throw new Error(payload.detail || payload.message || '日历状态暂时无法更新，请关闭后重试。');
                baseCalendarConfig = payload.calendar;
                semesterCalendarController?.setSemesters(calendarSemestersForScope(), { preserveSelection: true, preserveViewport: true, calendarConfig: baseCalendarConfig });
                appliedCalendarScope = calendarScope;
                setCalendarStatus();
            } catch (error) {
                setCalendarStatus(error.message || '日历状态暂时无法更新，请关闭后重试。');
                throw error;
            } finally { calendarRefreshPromise = null; }
        })();
        return calendarRefreshPromise;
    }
    async function openDashboardCalendar() {
        if (!semesterCalendarRoot) return;
        if (!semesterCalendarLoading) semesterCalendarLoading = import('/static/js/semester_calendar.js?v=semester-band-20260913');
        // Re-shown calendar: hold the selected week before the refresh lands.
        semesterCalendarController?.holdViewport?.();
        try {
            // Keep the authorized SSR calendar usable when a refresh fails;
            // refreshDashboardCalendar leaves a visible stale-state message.
            const [{ initSemesterCalendar }] = await Promise.all([semesterCalendarLoading, refreshDashboardCalendar().catch(() => null)]);
            if (!semesterCalendarController) {
                semesterCalendarController = initSemesterCalendar(semesterCalendarRoot, { ...baseCalendarConfig, semesters: calendarSemestersForScope() }, {
                    showTodos: true,
                    actorRole: dashboardRole,
                    refreshCalendar: async () => {
                        await refreshDashboardCalendar();
                        window.dispatchEvent(new CustomEvent('lanshare:dashboard-workspace-refresh', { detail: { calendarFresh: true } }));
                    },
                    onMessage: (message, tone) => showMessage(message, tone || 'info'),
                });
                appliedCalendarScope = calendarScope;
            }
        } catch (error) {
            semesterCalendarLoading = null;
            showMessage('学期日历暂时无法加载，请关闭后重试。', 'error');
        }
    }
    window.addEventListener('lanshare:dashboard-calendar-open', openDashboardCalendar);
    window.addEventListener('lanshare:dashboard-calendar-invalidate', () => {
        if (semesterCalendarController && !semesterCalendarRoot.closest('[data-ls-calendar-storage]')) void refreshDashboardCalendar().catch(() => {});
    });
    if (semesterCalendarRoot && !semesterCalendarRoot.closest('[data-ls-calendar-storage]')) void openDashboardCalendar();

    function getScheduleDeckPanel() {
        if (!scheduleDeckPanel) {
            scheduleDeckPanel = document.createElement('div');
            scheduleDeckPanel.className = 'dashboard-schedule3d';
            scheduleDeckStatus = document.createElement('div');
            scheduleDeckStatus.className = 'dashboard-schedule3d__status';
            scheduleDeckStatus.hidden = true;
            scheduleDeckStatus.setAttribute('aria-live', 'polite');
            scheduleDeckStatus.addEventListener('click', (event) => {
                if (event.target.closest('[data-schedule3d-retry]')) {
                    const [year = '', term = ''] = (scheduleDeckTermKey || '|').split('|');
                    loadScheduleOverview({ year, term });
                }
            });
            const mount = document.createElement('div');
            if (dashboardRole === 'student') {
                const notice = document.createElement('p');
                notice.className = 'dashboard-schedule3d__notice';
                notice.textContent = '仅显示本平台课程，所有课程请查看教务系统';
                scheduleDeckPanel.append(notice);
            }
            scheduleDeckPanel.append(scheduleDeckStatus, mount);
            scheduleDeck = createScheduleDeck(mount, {
                title: '3D 课表',
                description: '滚轮或方向键切换周次，点击卡片放大；点击课程进入课堂。',
                showTermSelect: true,
                compactDock: useCompactScheduleDock,
                onNotesChange: useCompactScheduleDock ? ({ notes }) => updateScheduleDeckAlert(notes) : null,
                onTermChange: (year, term) => {
                    scheduleDeckSelectedTerm = { year, term };
                    const key = `${year}-${term}`;
                    if (semesterOptionValues.has(key)) {
                        activeSemesterKey = key;
                        semesterSelect.value = key;
                        writeStorageValue(`${storagePrefix}:semester-key`, key);
                    } else if (semesterSelect) {
                        // Imported/custom terms may have no platform classroom option.
                        // Keep the deck's explicit term while releasing the old card term.
                        activeSemesterKey = '';
                        semesterSelect.value = '';
                        writeStorageValue(`${storagePrefix}:semester-key`, '');
                    }
                    applyFilters();
                },
                editorUrl: dashboardRole === 'teacher' ? scheduleEditorUrl : null,
                emptyHtml: () => scheduleDeckUnsupportedTerm
                    ? '<strong>该学期暂无可用的3D课表</strong><p>请使用列表查看课堂，或选择已配置的学年学期。</p>'
                    : dashboardRole === 'student'
                    ? '<strong>暂无课程安排</strong><p>已加入的课堂尚未发布课次安排，可切换学期或查看课堂列表。</p>'
                    : '<strong>暂无课表数据</strong><p>请先点击课表旁同步图标同步课表，或前往 <a href="/manage/academic/course-schedule">课时统计</a>。</p>',
            });
            if (useCompactScheduleDock) {
                const dockSlot = scheduleDeck.getDockSlot?.();
                if (dockSlot) {
                    scheduleDeckAlert = document.createElement('details');
                    scheduleDeckAlert.className = 'lq-disclosure-popover ls-schedule-alert';
                    scheduleDeckAlert.dataset.schedule3dAlert = '';
                    scheduleDeckAlert.hidden = true;
                    scheduleDeckAlert.innerHTML = `
                        <summary data-lq-component="disclosure" class="lq-btn lq-btn--sm lq-btn--glass lq-btn--icon cs-dock-btn ls-schedule-alert__trigger" aria-label="课表同步核对提示" title="查看课表同步核对提示">
                            <svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>
                            <span class="ls-schedule-alert__badge" data-schedule3d-alert-count aria-hidden="true"></span>
                        </summary>
                        <div data-lq-component="surface" data-lq-material="raised" class="lq-surface ls-schedule-alert__popover">
                            <strong>课表核对提示</strong>
                            <ul data-schedule3d-alert-list></ul>
                        </div>`;
                    scheduleDeckAlertCount = scheduleDeckAlert.querySelector('[data-schedule3d-alert-count]');
                    scheduleDeckAlertList = scheduleDeckAlert.querySelector('[data-schedule3d-alert-list]');
                    dockSlot.appendChild(scheduleDeckAlert);
                    document.addEventListener('click', (event) => {
                        if (scheduleDeckAlert?.open && !scheduleDeckAlert.contains(event.target)) {
                            scheduleDeckAlert.removeAttribute('open');
                        }
                    });
                    document.addEventListener('keydown', (event) => {
                        if (event.key === 'Escape' && scheduleDeckAlert?.open) {
                            scheduleDeckAlert.removeAttribute('open');
                        }
                    });
                }
            }
            connectScheduleLayer(scheduleDeck);
        }
        // Free-text teacher semesters have no matching academic schedule key.
        // Do not silently request another semester and label it as this one.
        scheduleDeckUnsupportedTerm = Boolean(activeSemesterKey && !semesterKeyToTerm(activeSemesterKey) && !scheduleDeckSelectedTerm);
        if (scheduleDeckUnsupportedTerm) {
            scheduleDeckRequest?.abort();
            scheduleDeckRequest = null;
            scheduleDeckTermKey = null;
            scheduleDeckOverview = null;
            scheduleDeckLoaded = false;
            scheduleDeckLoading = false;
            scheduleDeck.setOverview(null);
            setScheduleDeckStatus('');
            return scheduleDeckPanel;
        }
        const term = scheduleDeckSelectedTerm || semesterKeyToTerm(activeSemesterKey) || { year: '', term: '' };
        const termKey = `${term.year}|${term.term}`;
        if (scheduleDeckTermKey !== termKey || (!scheduleDeckLoaded && !scheduleDeckLoading)) {
            loadScheduleOverview(term);
        }
        return scheduleDeckPanel;
    }

    function updateScheduleDeckScope({ keepWeek = true } = {}) {
        if (!scheduleDeck || !scheduleDeckOverview) return;
        const keyword = normalizeText(searchInput?.value);
        const visibleIds = new Set(cards.filter(card => cardState.get(card)?.visible).map(card => Number(card.dataset.offeringId)));
        const knownIds = new Set(cards.map(card => Number(card.dataset.offeringId)));
        const weeks = (scheduleDeckOverview.weeks || []).map(week => {
            const lessons = (week.lessons || []).filter(lesson => {
                if (lesson.class_offering_id && knownIds.has(Number(lesson.class_offering_id))) return visibleIds.has(Number(lesson.class_offering_id));
                // Teachers can still find and create classrooms for unlinked schedules under “全部”.
                return dashboardRole === 'teacher' && (activeFilter === 'all' || !cards.length)
                    && (!keyword || normalizeText(`${lesson.course_name} ${lesson.class_label} ${lesson.classroom}`).includes(keyword));
            });
            return { ...week, lessons, ...countScheduleLessons(lessons) };
        });
        scheduleDeck.setOverview({ ...scheduleDeckOverview, weeks }, { keepWeek });
    }

    function setScheduleDeckStatus(html) {
        if (!scheduleDeckStatus) {
            return;
        }
        scheduleDeckStatus.hidden = !html;
        scheduleDeckStatus.innerHTML = html || '';
    }

    async function loadScheduleOverview({ year = '', term = '' } = {}, { keepWeek = false } = {}) {
        if (!scheduleDeck) return;
        scheduleDeckRequest?.abort();
        const request = new AbortController();
        scheduleDeckRequest = request;
        scheduleDeckTermKey = `${year}|${term}`;
        scheduleDeckLoaded = false;
        scheduleDeckLoading = true;
        const previousOverview = scheduleDeckOverview;
        const sameTerm = previousOverview?.selected_term?.year === year && String(previousOverview?.selected_term?.term) === String(term);
        if (!sameTerm) { scheduleDeckOverview = null; scheduleDeck.setOverview(null); }
        setScheduleDeckStatus('正在加载课表…');
        try {
            const params = new URLSearchParams({ year, term });
            const endpoint = dashboardRole === 'student' ? '/api/dashboard/course-schedule/overview' : '/api/manage/academic/course-schedule/overview';
            const response = await fetch(`${endpoint}?${params.toString()}`, {
                credentials: 'same-origin',
                signal: request.signal,
                cache: 'no-store', headers: { Accept: 'application/json' },
            });
            if (!response.ok) {
                throw new Error(`课表加载失败（${response.status}）`);
            }
            const data = await response.json();
            if (request !== scheduleDeckRequest) return;
            if (data.status !== 'success' || !data.overview) throw new Error(data.message || '课表数据暂时不可用。');
            scheduleDeckLoaded = true;
            setScheduleDeckStatus('');
            scheduleDeckOverview = data.overview;
            if (data.overview?.message && !useCompactScheduleDock) {
                scheduleDeckStatus.hidden = false;
                scheduleDeckStatus.textContent = data.overview.message;
            }
            updateScheduleDeckScope({ keepWeek: sameTerm && keepWeek });
        } catch (error) {
            if (request.signal.aborted || request !== scheduleDeckRequest) return;
            const message = error instanceof Error ? error.message : '课表加载失败。';
            setScheduleDeckStatus(
                `${normalizeText(message) ? message.replace(/[<>&"]/g, '') : '课表加载失败。'} `
                + '<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass dashboard-schedule3d__retry" data-schedule3d-retry>重试</button>',
            );
            showMessage(message, 'error');
        } finally {
            if (request === scheduleDeckRequest) scheduleDeckLoading = false;
        }
    }

    function renderOfferingList(visibleCards) {
        if (!offeringList) {
            return;
        }

        offeringList.replaceChildren();
        offeringList.className = 'ls-course-list';
        offeringList.removeAttribute('aria-label');

        if (groupModeButtons.length && activeGroupMode === 'schedule3d') {
            offeringList.classList.add('is-schedule3d');
            offeringList.appendChild(getScheduleDeckPanel());
            syncScheduleDockPlacement(true);
            // The portable deck can be detached while another view is active.
            // Enhance only after reconnecting, reusing its native option/change
            // owner and re-binding if the shared selection cleaned up on detach.
            enhanceSemesterSelect(scheduleDeckPanel.querySelector('[data-csd-term]'), '学年学期');
            updateScheduleDeckScope();
            return;
        }
        syncScheduleDockPlacement(false);

        if (!visibleCards.length) {
            return;
        }

        if (!groupModeButtons.length || activeGroupMode === 'flat') {
            appendCards(offeringList, sortCards(visibleCards, ['department', 'className', 'courseName']));
            return;
        }

        offeringList.classList.add('is-grouped');
        if (activeGroupMode === 'course') {
            offeringList.classList.add('is-course-grouped');
            renderCourseGroups(visibleCards);
            return;
        }
        renderDepartmentGroups(visibleCards);
    }

    function renderDepartmentGroups(visibleCards) {
        const board = document.createElement('div');
        board.className = 'dashboard-group-board';
        const departmentGroups = groupCards(visibleCards, (card) => cardState.get(card)?.department || '未分类');

        departmentGroups.forEach((departmentGroup) => {
            const classGroups = groupCards(departmentGroup.items, (card) => {
                const state = cardState.get(card);
                return `${state?.classId || ''}|${state?.className || '未命名班级'}`;
            });
            const departmentShell = createGroupSection({
                key: `department:${departmentGroup.key}`,
                title: departmentGroup.label,
                subtitle: `${classGroups.length} 个班级 · ${departmentGroup.items.length} 个课堂`,
                activityLabel: buildGroupActivityLabel(departmentGroup),
                count: departmentGroup.items.length,
                level: 1,
                tone: 'department',
            });
            const classBoard = document.createElement('div');
            classBoard.className = 'dashboard-subgroup-board';

            classGroups.forEach((classGroup) => {
                const className = cardState.get(classGroup.items[0])?.className || classGroup.label;
                const classShell = createGroupSection({
                    key: `department:${departmentGroup.key}:class:${classGroup.key}`,
                    title: className,
                    subtitle: summarizeUnique(classGroup.items, 'courseName', '门课程'),
                    activityLabel: buildGroupActivityLabel(classGroup),
                    count: classGroup.items.length,
                    level: 2,
                    tone: 'class',
                });
                const grid = createCardGrid();
                appendCards(grid, sortCards(classGroup.items, ['courseName']));
                classShell.body.appendChild(grid);
                classBoard.appendChild(classShell.section);
            });

            departmentShell.body.appendChild(classBoard);
            board.appendChild(departmentShell.section);
        });

        offeringList.appendChild(board);
    }

    function renderCourseGroups(visibleCards) {
        const board = document.createElement('div');
        board.className = 'dashboard-group-board dashboard-course-board';
        const courseGroups = groupCards(visibleCards, (card) => {
            const state = cardState.get(card);
            return `${state?.courseId || ''}|${state?.courseName || '未命名课程'}`;
        });

        courseGroups.forEach((courseGroup) => {
            const courseName = cardState.get(courseGroup.items[0])?.courseName || courseGroup.label;
            const courseShell = createGroupSection({
                key: `course:${courseGroup.key}`,
                title: courseName,
                subtitle: `${summarizeUnique(courseGroup.items, 'department', '个系别')} · ${summarizeUnique(courseGroup.items, 'className', '个班级')}`,
                activityLabel: buildGroupActivityLabel(courseGroup),
                count: courseGroup.items.length,
                level: 1,
                tone: 'course',
            });
            const grid = createCardGrid();
            appendCards(grid, sortCards(courseGroup.items, ['department', 'className']));
            courseShell.body.appendChild(grid);
            board.appendChild(courseShell.section);
        });

        offeringList.appendChild(board);
    }

    function createGroupSection({ key, title, subtitle, activityLabel, count, level, tone }) {
        const isCollapsed = collapsedGroups.has(key);
        const bodyId = `dashboard-group-body-${++groupSectionSerial}`;
        const section = document.createElement('section');
        section.className = `dashboard-group-section dashboard-group-section--level-${level} dashboard-group-section--${tone}`;
        section.dataset.groupSection = '';

        const header = document.createElement('div');
        header.className = 'dashboard-group-header';
        header.tabIndex = 0;
        header.setAttribute('role', 'button');
        header.setAttribute('aria-controls', bodyId);
        const copy = document.createElement('div');
        copy.className = 'dashboard-group-header__copy';
        const heading = document.createElement('h3');
        heading.textContent = title || '未分类';
        const note = document.createElement('p');
        note.textContent = subtitle || `${count} 个课堂`;
        copy.append(heading, note);

        const actions = document.createElement('div');
        actions.className = 'dashboard-group-header__actions';
        if (activityLabel) {
            const activityPill = document.createElement('span');
            activityPill.className = 'dashboard-group-activity';
            activityPill.textContent = activityLabel;
            actions.appendChild(activityPill);
        }
        const pill = document.createElement('span');
        pill.className = 'dashboard-group-count';
        pill.textContent = `${count} 个`;
        const toggle = document.createElement('button');
        toggle.type = 'button';
        toggle.className = 'dashboard-group-toggle';
        adoptDomainControl(toggle, { variant: 'ghost' });
        toggle.setAttribute('aria-label', `${isCollapsed ? '展开' : '折叠'}${title || '当前分组'}`);
        toggle.setAttribute('aria-expanded', String(!isCollapsed));
        const icon = document.createElement('span');
        icon.className = 'dashboard-group-toggle__icon';
        icon.setAttribute('aria-hidden', 'true');
        toggle.appendChild(icon);
        actions.append(pill, toggle);
        header.append(copy, actions);

        const body = document.createElement('div');
        body.className = 'dashboard-group-body';
        body.id = bodyId;
        const bodyInner = document.createElement('div');
        bodyInner.className = 'dashboard-group-body__inner';
        body.appendChild(bodyInner);

        const setCollapsed = (nextCollapsed, { persist = true } = {}) => {
            const isCurrentlyCollapsed = section.classList.contains('is-collapsed');
            const shouldAnimate = persist && isCurrentlyCollapsed !== nextCollapsed && body.isConnected;
            if (shouldAnimate) {
                animateGroupBody(section, body, nextCollapsed);
            } else {
                section.classList.toggle('is-collapsed', nextCollapsed);
                body.classList.remove('is-animating');
                body.style.height = nextCollapsed ? '0px' : 'auto';
            }
            body.setAttribute('aria-hidden', String(nextCollapsed));
            header.setAttribute('aria-expanded', String(!nextCollapsed));
            header.setAttribute('aria-label', `${title || '当前分组'}，${nextCollapsed ? '已收缩，点击展开' : '已展开，点击收缩'}`);
            toggle.setAttribute('aria-expanded', String(!nextCollapsed));
            toggle.setAttribute('aria-label', `${nextCollapsed ? '展开' : '折叠'}${title || '当前分组'}`);
            if ('inert' in bodyInner) {
                bodyInner.inert = nextCollapsed;
            }
            if (!persist) {
                return;
            }
            if (nextCollapsed) {
                collapsedGroups.add(key);
            } else {
                collapsedGroups.delete(key);
            }
            writeJsonStorage(`${storagePrefix}:collapsed-groups`, Array.from(collapsedGroups));
        };

        const toggleCollapsed = () => {
            setCollapsed(!section.classList.contains('is-collapsed'));
        };

        toggle.addEventListener('click', (event) => {
            event.stopPropagation();
            toggleCollapsed();
        });

        header.addEventListener('click', (event) => {
            if (isNativeInteractiveElement(event.target)) {
                return;
            }
            event.stopPropagation();
            toggleCollapsed();
        });

        header.addEventListener('keydown', (event) => {
            if (event.key !== 'Enter' && event.key !== ' ') {
                return;
            }
            event.preventDefault();
            toggleCollapsed();
        });

        section.addEventListener('click', (event) => {
            if (!section.classList.contains('is-collapsed') || isNativeInteractiveElement(event.target)) {
                return;
            }
            setCollapsed(false);
        });

        setCollapsed(isCollapsed, { persist: false });
        section.append(header, body);
        return { section, body: bodyInner };
    }

    function buildGroupActivityLabel(group) {
        const activeUsers = Math.round(group.maxRecentUserCount || 0);
        if (activeUsers > 0) {
            return `近${recentActivityDays}天活跃 ${activeUsers} 人`;
        }
        const logins = Math.round(group.maxRecentLoginCount || 0);
        if (logins > 0) {
            return `近${recentActivityDays}天登录 ${logins} 次`;
        }
        return '';
    }

    function isNativeInteractiveElement(target) {
        return Boolean(target?.closest?.('a, button, input, select, textarea, label, summary, [contenteditable="true"]'));
    }

    function animateGroupBody(section, body, nextCollapsed) {
        if (body._dashboardGroupAnimationCleanup) {
            body._dashboardGroupAnimationCleanup();
        }

        const startHeight = body.getBoundingClientRect().height;
        body.classList.add('is-animating');
        body.style.height = `${startHeight}px`;
        body.offsetHeight;
        section.classList.toggle('is-collapsed', nextCollapsed);

        const targetHeight = nextCollapsed ? 0 : body.scrollHeight;
        let done = false;
        let targetApplied = false;
        const cleanup = (event) => {
            if (!targetApplied) {
                return;
            }
            if (event?.type === 'transitionend' && (event.target !== body || event.propertyName !== 'height')) {
                return;
            }
            if (done) {
                return;
            }
            done = true;
            body.removeEventListener('transitionend', cleanup);
            body.classList.remove('is-animating');
            body.style.height = nextCollapsed ? '0px' : 'auto';
            body._dashboardGroupAnimationCleanup = null;
        };
        body._dashboardGroupAnimationCleanup = cleanup;
        body.addEventListener('transitionend', cleanup);

        window.requestAnimationFrame(() => {
            targetApplied = true;
            body.style.height = `${targetHeight}px`;
            window.setTimeout(() => cleanup(), 280);
        });
    }

    function createCardGrid() {
        const grid = document.createElement('div');
        grid.className = 'dashboard-group-card-grid';
        return grid;
    }

    function appendCards(target, cardList) {
        cardList.forEach((card) => {
            card.hidden = false;
            card.setAttribute('aria-hidden', 'false');
            target.appendChild(card);
        });
    }

    function sortCards(cardList, fields) {
        return [...cardList].sort((a, b) => {
            const activityCompared = compareCardsByActivity(a, b);
            if (activityCompared !== 0) {
                return activityCompared;
            }
            const stateA = cardState.get(a) || {};
            const stateB = cardState.get(b) || {};
            for (const field of fields) {
                const compared = compareText(stateA[field], stateB[field]);
                if (compared !== 0) {
                    return compared;
                }
            }
            return compareText(a.dataset.courseId, b.dataset.courseId) || compareText(a.dataset.classId, b.dataset.classId);
        });
    }

    function groupCards(cardList, getKey) {
        const buckets = new Map();
        cardList.forEach((card) => {
            const rawKey = String(getKey(card) || '未分类');
            const label = rawKey.includes('|') ? rawKey.split('|').pop() : rawKey;
            if (!buckets.has(rawKey)) {
                buckets.set(rawKey, {
                    key: rawKey,
                    label: label || '未分类',
                    items: [],
                    maxActivityScore: 0,
                    totalActivityScore: 0,
                    maxRecentUserCount: 0,
                    totalRecentUserCount: 0,
                    maxRecentLoginCount: 0,
                    totalRecentLoginCount: 0,
                    maxLastActivitySort: 0,
                });
            }
            const bucket = buckets.get(rawKey);
            bucket.items.push(card);
            addCardActivityToGroup(bucket, card);
        });
        return Array.from(buckets.values()).sort(compareGroupsByActivity);
    }

    function addCardActivityToGroup(group, card) {
        const state = cardState.get(card) || {};
        group.maxActivityScore = Math.max(group.maxActivityScore, state.activityScore || 0);
        group.totalActivityScore += state.activityScore || 0;
        group.maxRecentUserCount = Math.max(group.maxRecentUserCount, state.recentUserCount || 0);
        group.totalRecentUserCount += state.recentUserCount || 0;
        group.maxRecentLoginCount = Math.max(group.maxRecentLoginCount, state.recentLoginCount || 0);
        group.totalRecentLoginCount += state.recentLoginCount || 0;
        group.maxLastActivitySort = Math.max(group.maxLastActivitySort, state.lastActivitySort || 0);
    }

    function compareGroupsByActivity(a, b) {
        const fields = [
            'maxRecentUserCount',
            'totalRecentUserCount',
            'maxRecentLoginCount',
            'totalRecentLoginCount',
            'maxActivityScore',
            'totalActivityScore',
            'maxLastActivitySort',
        ];
        for (const field of fields) {
            const difference = (b[field] || 0) - (a[field] || 0);
            if (difference !== 0) {
                return difference;
            }
        }
        return compareText(a.label, b.label);
    }

    function compareCardsByActivity(a, b) {
        const stateA = cardState.get(a) || {};
        const stateB = cardState.get(b) || {};
        const fields = ['recentUserCount', 'recentLoginCount', 'activityScore', 'lastActivitySort'];
        for (const field of fields) {
            const difference = (stateB[field] || 0) - (stateA[field] || 0);
            if (difference !== 0) {
                return difference;
            }
        }
        return 0;
    }

    function summarizeUnique(cardList, field, suffix) {
        const values = new Set(
            cardList
                .map((card) => cardState.get(card)?.[field])
                .filter(Boolean),
        );
        return `${values.size} ${suffix}`;
    }

    function normalizeGroupLabel(value, fallback) {
        return String(value || '').replace(/\s+/g, ' ').trim() || fallback;
    }

    function compareText(a, b) {
        return collator.compare(String(a || ''), String(b || ''));
    }

    function readStorageValue(key) {
        try {
            // null means no preference; '' is an explicit “全部学期” choice.
            return window.localStorage.getItem(key);
        } catch (error) {
            return null;
        }
    }

    function writeStorageValue(key, value) {
        try {
            window.localStorage.setItem(key, value);
        } catch (error) {
            // Storage can be disabled in hardened browsers; the UI still works without persistence.
        }
    }

    function readJsonStorage(key, fallback) {
        try {
            const raw = window.localStorage.getItem(key);
            if (!raw) {
                return fallback;
            }
            const parsed = JSON.parse(raw);
            return Array.isArray(parsed) ? parsed : fallback;
        } catch (error) {
            return fallback;
        }
    }

    function writeJsonStorage(key, value) {
        try {
            window.localStorage.setItem(key, JSON.stringify(value));
        } catch (error) {
            // Best-effort preference storage.
        }
    }
}

// ── 教师课堂教学评价：低频同步 + 本地详情浮窗 ─────────────────────
(function initAcademicEvaluationExperience() {
    const syncConfig = window.DASHBOARD_ACADEMIC_EVALUATION_SYNC || {};
    const panel = document.querySelector('[data-academic-evaluation-sync-panel]');
    const syncButton = document.querySelector('[data-academic-evaluation-sync-action]');
    const syncTitle = document.querySelector('[data-academic-evaluation-sync-title]');
    const syncStatus = document.querySelector('[data-academic-evaluation-sync-status]');
    const syncTriggerLabel = document.querySelector('[data-academic-evaluation-sync-trigger-label]');
    const modal = document.querySelector('[data-academic-evaluation-modal]');
    const dialog = modal?.querySelector('.academic-evaluation-modal__dialog');
    const modalBody = modal?.querySelector('[data-academic-evaluation-modal-body]');
    const modalTitle = modal?.querySelector('[data-academic-evaluation-modal-title]');
    const modalSubtitle = modal?.querySelector('[data-academic-evaluation-modal-subtitle]');
    if (!panel && !modal) return;

    let syncing = false;
    let activeOfferingId = '';
    let returnFocus = null;
    let abortController = null;
    const evaluationLayers = getLayerSystem(document);
    let evaluationLayer = null;

    const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    })[char]);
    const finite = (value, fallback = 0) => {
        const number = Number(value);
        return Number.isFinite(number) ? number : fallback;
    };
    const scoreText = (value) => Number.isFinite(Number(value)) ? Number(value).toFixed(1) : '--';
    const sentiment = (value) => ['positive', 'improvement', 'neutral'].includes(value) ? value : 'neutral';

    function keywordHtml(keyword, withCount = false) {
        const count = Math.max(0, finite(keyword?.count));
        return `<span class="evaluation-keyword evaluation-keyword--${sentiment(keyword?.sentiment)}">${escapeHtml(keyword?.label || '')}${withCount && count ? `<small>×${count}</small>` : ''}</span>`;
    }

    function heatmapHtml(items, tone) {
        if (!Array.isArray(items) || !items.length) {
            const empty = tone === 'improvement' ? '暂未形成高频缺点' : '暂无可归纳的高频词';
            return `<span class="academic-evaluation-heatmap__empty">${empty}</span>`;
        }
        const maxCount = Math.max(...items.map((item) => Math.max(1, finite(item?.count, 1))));
        return items.map((item) => {
            const count = Math.max(1, finite(item?.count, 1));
            const level = Math.max(1, Math.min(5, Math.ceil((count / maxCount) * 5)));
            const confidence = Math.round(Math.max(0, Math.min(1, finite(item?.confidence, .7))) * 100);
            return `<span class="academic-evaluation-heatword is-${tone} heat-${level}" title="出现 ${count} 次 · 置信度 ${confidence}%">
                ${escapeHtml(item?.label || '')}<small>${count}</small>
            </span>`;
        }).join('');
    }

    function cardSummaryHtml(overview) {
        return `<span data-academic-evaluation-summary><button data-lq-component="button" type="button" class="lq-btn lq-btn--sm ls-link lq-btn--link" data-academic-evaluation-open="${escapeHtml(overview?.offering_id || '')}">评价 ${escapeHtml(overview?.score_display || scoreText(overview?.score))}</button></span>`;
    }

    function updateOfferingCards(overviews) {
        Object.entries(overviews || {}).forEach(([offeringId, overview]) => {
            const card = document.querySelector(`[data-offering-card][data-offering-id="${CSS.escape(offeringId)}"]`);
            if (!card || !overview?.available) return;
            const enriched = { ...overview, offering_id: offeringId };
            const current = card.querySelector('[data-academic-evaluation-summary]');
            const state = card.querySelector('.ls-course-state');
            if (current) {
                current.outerHTML = cardSummaryHtml(enriched);
            } else if (state) {
                state.insertAdjacentHTML('beforeend', cardSummaryHtml(enriched));
            }
        });
    }

    function setSyncUi(state, message = '') {
        if (!panel) return;
        panel.classList.toggle('is-syncing', state === 'running');
        if (state === 'failed') panel.open = true;
        if (syncButton) {
            syncButton.disabled = state === 'running';
            const label = syncButton.querySelector('span');
            if (label) label.textContent = state === 'running' ? '同步中…' : '手动同步';
        }
        if (syncTriggerLabel) syncTriggerLabel.textContent = state === 'running' ? '同步中' : '评价';
        panel.querySelector('.dashboard-evaluation-menu__state')?.classList.toggle('is-ready', state === 'ready');
        if (syncTitle) {
            syncTitle.textContent = state === 'running'
                ? '正在同步教学评价'
                : state === 'failed' ? '本次同步未完成，已保留原数据' : '评价数据已对齐课堂';
        }
        if (syncStatus && message) syncStatus.textContent = message;
    }

    async function synchronize(force = false, automatic = false) {
        if (syncing || !syncConfig.endpoint) return;
        syncing = true;
        setSyncUi('running', automatic ? '页面继续可用；请求将严格串行，完成后自动更新卡片' : '正在安全读取已发布评价，请稍候…');
        try {
            const response = await fetch(syncConfig.endpoint, {
                method: 'POST',
                credentials: 'same-origin',
                headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
                body: JSON.stringify({ force }),
            });
            const payload = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(payload.detail || payload.message || `同步失败（${response.status}）`);
            updateOfferingCards(payload.offerings);
            const failed = payload.status === 'failed';
            setSyncUi(failed ? 'failed' : 'ready', payload.message || (failed ? '同步未完成' : '教学评价已更新'));
            if (!automatic || failed) showMessage(payload.message || (failed ? '教学评价同步未完成' : '教学评价已更新'), failed ? 'error' : 'success');
        } catch (error) {
            setSyncUi('failed', `${error.message || '网络异常'}；课堂仍显示上次同步结果`);
            if (!automatic) showMessage(error.message || '教学评价同步失败', 'error');
        } finally {
            syncing = false;
            if (syncButton) syncButton.disabled = false;
        }
    }

    function loadingHtml() {
        return `<div class="academic-evaluation-modal__loading"><span class="academic-evaluation-modal__loader" aria-hidden="true"></span><strong>正在整理课堂评价…</strong><small>评价洞察、量化指标与有效评语即将呈现</small></div>`;
    }

    function metricScore(metric) {
        return Math.max(0, Math.min(100, finite(metric?.satisfaction_score ?? metric?.mean_score)));
    }

    function metricShortName(metric, index) {
        const fullName = String(metric?.metric_name || '').trim();
        const firstClause = fullName.split(/[，,。；;：:]/)[0]
            .replace(/^(课程|课堂|教师|学生)/, '')
            .replace(/^(能否|是否|能够)/, '')
            .trim();
        if (!firstClause) return `指标 ${index + 1}`;
        return firstClause.length > 9 ? `${firstClause.slice(0, 9)}…` : firstClause;
    }

    function sortedMetrics(metrics, mode = 'desc') {
        return metrics.map((metric, index) => ({ metric, index })).sort((left, right) => {
            if (mode === 'source') return left.index - right.index;
            const difference = metricScore(right.metric) - metricScore(left.metric);
            return mode === 'asc' ? -difference || left.index - right.index : difference || left.index - right.index;
        });
    }

    function metricHtml(metric, index, rank) {
        const satisfaction = Math.max(0, Math.min(100, finite(metric?.satisfaction_score ?? metric?.mean_score)));
        const fullName = metric?.metric_name || '评价指标';
        return `<article class="academic-evaluation-metric" tabindex="0" title="${escapeHtml(fullName)}" aria-label="${escapeHtml(fullName)}，得分 ${scoreText(satisfaction)}">
            <span class="academic-evaluation-metric__rank">${rank + 1}</span>
            <strong>${escapeHtml(metricShortName(metric, index))}</strong>
            <em>${scoreText(satisfaction)}</em>
            <div class="academic-evaluation-metric__track"><span style="--metric-progress:${satisfaction}%"></span></div>
            <span class="academic-evaluation-metric__tooltip" role="tooltip">${escapeHtml(fullName)}</span>
        </article>`;
    }

    function metricGridHtml(metrics, mode = 'desc') {
        return sortedMetrics(metrics, mode)
            .map(({ metric, index }, rank) => metricHtml(metric, index, rank))
            .join('');
    }

    function commentsHtml(comments) {
        if (!Array.isArray(comments) || !comments.length) return '<div class="academic-evaluation-muted">这一评价维度暂无有效文字评语</div>';
        return `<div class="academic-evaluation-comments">${comments.map((comment, index) => `
            <article class="academic-evaluation-comment"${index >= 8 ? ' data-comment-extra hidden' : ''}>
                <span class="academic-evaluation-comment__index">${index + 1}</span>
                <p>${escapeHtml(comment?.text || '')}</p>
            </article>`).join('')}</div>
            ${comments.length > 8 ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass academic-evaluation-comments__toggle" data-comment-toggle aria-expanded="false">展开其余 ${comments.length - 8} 条</button>` : ''}`;
    }

    function sourcePanelHtml(source, index) {
        const metrics = Array.isArray(source?.metrics) ? source.metrics : [];
        const comments = Array.isArray(source?.comments) ? source.comments : [];
        return `<div class="academic-evaluation-source-panel${index === 0 ? ' is-active' : ''}" data-evaluation-source-panel="${index}">
            <div class="academic-evaluation-source-meta">
                <span>课程得分 ${scoreText(source?.course_score)}</span>
                <span>有效评价 ${Math.max(0, finite(source?.valid_response_count))} / ${Math.max(0, finite(source?.response_count))}</span>
                ${source?.campus_name ? `<span>${escapeHtml(source.campus_name)}</span>` : ''}
                ${source?.institution_rank ? `<span>学校排名 ${escapeHtml(source.institution_rank)}</span>` : ''}
            </div>
            <div class="academic-evaluation-section__header academic-evaluation-section__header--metrics">
                <div><h3>分项指标</h3><span>${metrics.length} 项 · 悬停查看完整说明</span></div>
                <div class="academic-evaluation-sort" role="group" aria-label="分项指标排序">
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass is-active" data-metric-sort="desc" aria-pressed="true">高到低</button>
                    <button data-lq-component="button" class="lq-btn lq-btn--sm lq-btn--glass" type="button" data-metric-sort="asc" aria-pressed="false">低到高</button>
                    <button data-lq-component="button" class="lq-btn lq-btn--sm lq-btn--glass" type="button" data-metric-sort="source" aria-pressed="false">原顺序</button>
                </div>
            </div>
            ${metrics.length ? `<div class="academic-evaluation-metrics" data-metric-grid>${metricGridHtml(metrics)}</div>` : '<div class="academic-evaluation-muted">暂无分项评分数据</div>'}
            <div class="academic-evaluation-section__header"><h3>匿名学生评语</h3><span>保留 ${comments.length} 条${source?.filtered_comment_count ? ` · 已过滤 ${Math.max(0, finite(source.filtered_comment_count))} 条低信息文本` : ''}</span></div>
            ${commentsHtml(comments)}
        </div>`;
    }

    function renderDetail(payload) {
        if (!payload?.available) {
            modalBody.innerHTML = `<div class="academic-evaluation-modal__empty"><strong>暂未匹配到这门课堂的已发布评价</strong><small>${escapeHtml(payload?.message || '完成低频同步后再来看看')}</small></div>`;
            return;
        }
        const overall = payload.overall || {};
        const sources = Array.isArray(payload.sources) ? payload.sources : [];
        const keywords = Array.isArray(payload.keywords) ? payload.keywords : [];
        const strengths = Array.isArray(payload.strength_keywords)
            ? payload.strength_keywords
            : keywords.filter((item) => item?.sentiment !== 'improvement');
        const improvements = Array.isArray(payload.improvement_keywords)
            ? payload.improvement_keywords
            : keywords.filter((item) => item?.sentiment === 'improvement');
        const summaries = Array.isArray(payload.ai_summaries) ? payload.ai_summaries.filter(Boolean) : [];
        const score = Math.max(0, Math.min(100, finite(overall.score)));
        modalTitle.textContent = payload.offering?.course_name || '教学评价详情';
        modalSubtitle.textContent = `${payload.offering?.class_name || '课堂'} · ${payload.offering?.semester_name || '当前学期'} · ${overall.freshness_label || '本地同步数据'}`;
        modalBody.innerHTML = `
            <div class="academic-evaluation-overview">
                <section data-lq-component="surface" class="lq-surface academic-evaluation-score-panel">
                    <div class="academic-evaluation-score-panel__number" style="--evaluation-score:${score}">${escapeHtml(overall.score_display || scoreText(score))}</div>
                    <div class="academic-evaluation-score-panel__copy"><span>Overall score</span><strong>总体评价 / 100</strong><small>${Math.max(0, finite(overall.valid_response_count))} 份有效评价 · ${Math.max(0, finite(overall.comment_count))} 条有效评语</small></div>
                </section>
                <section data-lq-component="surface" class="lq-surface academic-evaluation-insight-panel">
                    <h3>评价洞察</h3>
                    <p>${escapeHtml(summaries[0] || '匿名评语仅用于聚合教学反馈，不推断或识别学生身份。')}</p>
                    <div class="academic-evaluation-heatmaps">
                        <section class="academic-evaluation-heatmap is-strength"><h4>优势热力图</h4><div>${heatmapHtml(strengths, 'strength')}</div></section>
                        <section class="academic-evaluation-heatmap is-improvement"><h4>缺点热力图</h4><div>${heatmapHtml(improvements, 'improvement')}</div></section>
                    </div>
                </section>
            </div>
            <section class="academic-evaluation-section">
                <div class="academic-evaluation-section__header"><h3>评价明细</h3><span>${sources.length} 组课时类型</span></div>
                <div data-lq-component="tab" class="lq-tabs__list academic-evaluation-source-tabs" role="tablist" aria-label="评价课时类型">
                    ${sources.map((source, index) => `<button data-lq-component="button" type="button" role="tab" aria-selected="${index === 0}" class="lq-btn lq-btn--sm lq-btn--glass academic-evaluation-source-tab${index === 0 ? ' is-active' : ''}" data-evaluation-source-tab="${index}">${escapeHtml(source?.hour_type_name || `评价 ${index + 1}`)}</button>`).join('')}
                </div>
                ${sources.map(sourcePanelHtml).join('')}
            </section>
            <p class="academic-evaluation-frequency">${escapeHtml(payload.frequency_note || '')} 本页详情始终读取本地镜像。</p>`;
        modalBody.querySelectorAll('[data-evaluation-source-tab]').forEach((tab) => {
            tab.addEventListener('click', () => {
                const index = tab.dataset.evaluationSourceTab;
                modalBody.querySelectorAll('[data-evaluation-source-tab]').forEach((item) => {
                    const active = item === tab;
                    item.classList.toggle('is-active', active);
                    item.setAttribute('aria-selected', String(active));
                });
                modalBody.querySelectorAll('[data-evaluation-source-panel]').forEach((item) => item.classList.toggle('is-active', item.dataset.evaluationSourcePanel === index));
            });
        });
        modalBody.querySelectorAll('[data-metric-sort]').forEach((button) => {
            button.addEventListener('click', () => {
                const sourcePanel = button.closest('[data-evaluation-source-panel]');
                const sourceIndex = Number(sourcePanel?.dataset.evaluationSourcePanel);
                const metrics = Array.isArray(sources[sourceIndex]?.metrics) ? sources[sourceIndex].metrics : [];
                const grid = sourcePanel?.querySelector('[data-metric-grid]');
                if (!grid) return;
                grid.innerHTML = metricGridHtml(metrics, button.dataset.metricSort || 'desc');
                sourcePanel.querySelectorAll('[data-metric-sort]').forEach((item) => {
                    const active = item === button;
                    item.classList.toggle('is-active', active);
                    item.setAttribute('aria-pressed', String(active));
                });
            });
        });
        modalBody.querySelectorAll('[data-comment-toggle]').forEach((button) => {
            button.addEventListener('click', () => {
                const expanded = button.getAttribute('aria-expanded') === 'true';
                button.closest('[data-evaluation-source-panel]')?.querySelectorAll('[data-comment-extra]')
                    .forEach((item) => { item.hidden = expanded; });
                button.setAttribute('aria-expanded', String(!expanded));
                const hiddenCount = button.closest('[data-evaluation-source-panel]')?.querySelectorAll('[data-comment-extra]').length || 0;
                button.textContent = expanded ? `展开其余 ${hiddenCount} 条` : '收起评语';
            });
        });
    }

    async function openDetail(offeringId, trigger) {
        if (!modal || !modalBody || !offeringId) return;
        activeOfferingId = String(offeringId);
        returnFocus = trigger || document.activeElement;
        abortController?.abort();
        abortController = new AbortController();
        const request = abortController;
        modal.dataset.lqPresence = 'domain';
        document.body.classList.add('academic-evaluation-modal-open');
        modalBody.innerHTML = loadingHtml();
        const card = document.querySelector(`[data-offering-card][data-offering-id="${CSS.escape(activeOfferingId)}"]`);
        if (modalTitle) modalTitle.textContent = card?.dataset.courseName || '教学评价详情';
        if (modalSubtitle) modalSubtitle.textContent = '读取本地同步结果，不会再次访问教务系统';
        evaluationLayers.getPortalHost({ trigger: returnFocus }).append(modal);
        const finish = () => {
            evaluationLayer = null;
            document.body.classList.remove('academic-evaluation-modal-open');
            activeOfferingId = '';
        };
        evaluationLayer = evaluationLayers.open(modal, {
            type: 'modal', surface: dialog, trigger: returnFocus, initialFocus: dialog,
            onCloseRequested: () => abortController?.abort(), onClose: finish,
            onDestroy: () => { abortController?.abort(); finish(); },
        });
        try {
            const response = await fetch(`/api/academic-evaluations/classrooms/${encodeURIComponent(activeOfferingId)}`, {
                credentials: 'same-origin',
                headers: { Accept: 'application/json' },
                signal: request.signal,
            });
            const payload = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(payload.detail || '评价详情读取失败');
            if (!request.signal.aborted && request === abortController && activeOfferingId === String(offeringId)) renderDetail(payload);
        } catch (error) {
            if (error.name === 'AbortError' || request.signal.aborted || request !== abortController) return;
            modalBody.innerHTML = `<div class="academic-evaluation-modal__error"><strong>评价详情暂时无法读取</strong><small>${escapeHtml(error.message || '请稍后再试')}</small></div>`;
        }
    }

    function closeDetail() {
        if (evaluationLayer) return evaluationLayers.close(evaluationLayer, 'button');
    }

    document.addEventListener('click', (event) => {
        if (panel?.open && !panel.contains(event.target)) panel.removeAttribute('open');
        const trigger = event.target.closest('[data-academic-evaluation-open]');
        if (trigger) {
            event.preventDefault();
            event.stopPropagation();
            openDetail(trigger.dataset.academicEvaluationOpen, trigger);
            return;
        }
        if (event.target.closest('[data-academic-evaluation-close]')) closeDetail();
    });
    document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape' && panel?.open) panel.removeAttribute('open');
    });

    syncButton?.addEventListener('click', () => synchronize(true, false));
    if (syncConfig.should_auto_sync && syncConfig.has_credential) {
        const idle = window.requestIdleCallback || ((callback) => window.setTimeout(callback, 1400));
        idle(() => synchronize(false, true));
    }
})();

// ===== UX overhaul 2026-08 · 阶段 9 移动端分区手风琴 =====
// 阶段 9 的手风琴在 LQ 页族开启时由冻结的 lq_collapsible 组件承担：
// 模板渲染 <details data-lq-collapsible data-lq-mode="responsive">，这里只负责
// 增强。responsive 模式下 enhanceCollapsible 自己在 >=768px 锁定常开
// （summary aria-disabled=true、点击/Enter/Space 被阻止），所以桌面端的折叠
// 行为与关闭分支一致；只有 <=767px 才真正可折叠，并按 data-lq-persist 记忆。
// data-lq-keep-open / -has-error / -current / -dirty 四个守卫态（模板里由
// "没有任何课堂" 与 "当前有筛选/搜索" 驱动）会在任何宽度下强制展开。
(function initDashboardCollapsibleSections() {
    const sections = document.querySelectorAll('[data-lq-dashboard] details[data-lq-collapsible]');
    if (!sections.length) return;
    import('./lq/collapsible.js').then(({ enhanceCollapsible }) => {
        sections.forEach((section) => {
            try {
                enhanceCollapsible(section);
                section.setAttribute('data-dashboard-collapsible', 'ready');
            } catch (error) {
                // 增强失败时保留原生 <details>：内容始终可达，只是没有记忆与守卫态。
                console.warn('LQ collapsible enhancement skipped', section.id, error);
            }
        });
    }).catch((error) => {
        console.warn('LQ collapsible module unavailable', error);
    });
})();
