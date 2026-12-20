import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog';
import { LqButton, LqCardFrame, LqChipGroup, LqEmpty, LqNativeInput, LqNativeSelect, LqStatus, LqStatusChip } from '@/components/lq-presentation';
import { classroomReadiness } from '@/lib/classroom-bootstrap-ready';
import { parseClassroomDate, taskCategoryLabel, taskConstraintLabel, taskDeadlineLabel, taskMatchesFilter, taskPresentation, taskPreview, taskHistory, type ClassroomSession, type ClassroomTask } from '@/lib/classroom-workspace';
import { createComponent } from '../../../static/js/lq/components.js';
// @ts-expect-error Shared native module is also used by the legacy classroom controller.
import { resolveClassroomSessionLink } from '../../../static/js/classroom_workspace.js';
// @ts-expect-error Shared native parser keeps exact attendance intent identical in both hosts.
import { resolveAttendanceLink } from '../../../static/js/login_attendance_link.js';

type Panel = 'tasks' | 'materials' | 'timeline' | 'session-detail' | 'material-detail';
type SavedState = { panel?: Panel; filter?: string; category?: string; query?: string; scroll?: number; restore?: boolean; sessionOrder?: string | number; previewFilter?: string; taskId?: string; openerKind?: 'history' | 'tasks'; returnPanel?: Panel; returnScroll?: number; timelineQuery?: string };
const labels: Record<Panel, string> = { tasks: '全部课堂任务', materials: '全部课堂材料', timeline: '全部课次', 'session-detail': '课次详情', 'material-detail': '材料详情' };
const sources: Partial<Record<Panel, string>> = {
  tasks: '[data-cw-source="tasks"]', materials: '[data-cw-source="materials"]',
  'session-detail': '#teachingSessionModal .teaching-session-modal-body',
  'material-detail': '#classroom-material-detail-modal .modal-content',
};

function applicantChips({ pendingApplicants, processedApplicants }: Pick<ClassroomTask, 'pendingApplicants' | 'processedApplicants'>) {
  const chips: { tone: 'warning' | 'success'; label: string }[] = [];
  if (pendingApplicants && pendingApplicants > 0) chips.push({ tone: 'warning', label: `申请待处理 ${pendingApplicants} 人` });
  if (processedApplicants && processedApplicants > 0) chips.push({ tone: 'success', label: `申请已处理 ${processedApplicants} 人` });
  return chips;
}

function WorkspaceExplanation({ title, text }: { title: string; text: string }) {
  return <LqButton variant="ghost" icon="circle-question-mark" className="ui-explain-trigger cw-explain-button"
    attrs={{ 'aria-label': `${title}说明`, 'aria-haspopup': 'dialog', 'data-explain': '', 'data-explain-toggle': '', 'data-explain-title': title, 'data-explain-text': text }} />;
}

/** Move the actual business surface into one shared layer, then restore it on close.
 * No cloned controls, duplicate IDs, or remounted legacy controllers. */
function ExistingSurface({ panel, filter, category, query, tasks, teacher, restoreScroll }: { panel: Panel; filter: string; category: string; query: string; tasks: ClassroomTask[]; teacher: boolean; restoreScroll: number }) {
  const host = useRef<HTMLDivElement>(null);
  const filterTasks = (node: HTMLElement) => {
    if (panel !== 'tasks') return;
    const byId = new Map(tasks.map(task => [String(task.id), task]));
    node.querySelectorAll<HTMLElement>('[data-assignment-task-card]').forEach(card => {
      const task = byId.get(card.dataset.assignmentId || '');
      if (!task) return;
      const hidden = !taskMatchesFilter(task, teacher, filter, query, Date.now(), category);
      if (card.hidden !== hidden) card.hidden = hidden;
      const status = card.querySelector<HTMLElement>('.assignment-card-tags .badge');
      const label = taskPresentation(task, teacher).status;
      if (status && status.dataset.gradeVisible !== '1' && task.submissionStatus !== 'graded' && status.textContent !== label) status.textContent = label;
    });
  };
  useLayoutEffect(() => {
    const selector = sources[panel];
    const node = selector ? document.querySelector<HTMLElement>(selector) : null;
    if (!host.current || !node) return;
    const parent = node.parentNode;
    const next = node.nextSibling;
    const hidden = node.hidden;
    // Filter while detached from layout, then reveal once in its final parent.
    // Writing scrollTop=0 here used to force layout of every business card
    // before Radix had finished applying its modal/scroll-lock styles.
    if (panel === 'tasks') {
      const cards = new Map([...node.querySelectorAll<HTMLElement>('[data-assignment-task-card]')].map(card => [String(card.dataset.assignmentId), card]));
      taskHistory(tasks).forEach(task => { const card = cards.get(String(task.id)); if (card?.parentElement) card.parentElement.appendChild(card); });
    }
    filterTasks(node);
    host.current.appendChild(node);
    node.classList.add('cw-secondary-content');
    node.hidden = false;
    const scroll = host.current.closest<HTMLElement>('.cw-dialog-scroll');
    if (scroll && restoreScroll > 0) scroll.scrollTop = restoreScroll;
    document.dispatchEvent(new CustomEvent('classroom:workspace-surface-visible', { detail: { panel } }));
    return () => {
      node.classList.remove('cw-secondary-content');
      node.hidden = hidden;
      if (parent) parent.insertBefore(node, next?.parentNode === parent ? next : null);
    };
  }, [panel, restoreScroll]);
  useLayoutEffect(() => {
    if (host.current) filterTasks(host.current);
  }, [panel, filter, category, query, tasks, teacher]);
  return <div ref={host} className="cw-existing-surface" />;
}

export function ClassroomWorkspace() {
  const config = window.APP_CONFIG || {};
  const teacher = config.userRole === 'teacher';
  const classroomId = String(config.classOfferingId || '');
  const plan = config.teachingPlan as { timeline_entries?: ClassroomSession[]; sessions?: ClassroomSession[]; anchor_session?: ClassroomSession } | undefined;
  const sessions = plan?.timeline_entries || plan?.sessions || [];
  const explicitSession = useRef(resolveClassroomSessionLink(window.location.search, sessions));
  const attendanceIntent = useRef(resolveAttendanceLink(window.location.search));
  const initialSearch = new URLSearchParams(window.location.search);
  const isTeacherAppealLink = teacher && (
    (attendanceIntent.current.kind === 'valid' && Boolean(attendanceIntent.current.appeal_id))
    || (initialSearch.get('attendance_dashboard') === '1' && Boolean(initialSearch.get('smart_appeal_id') || initialSearch.get('appeal_id')))
    || initialSearch.get('attendance_appeals') === '1'
  );
  const hasAttendanceIntent = attendanceIntent.current.kind !== 'none' || isTeacherAppealLink;
  const storageKey = `classroom-workspace:${teacher ? 'teacher' : 'student'}:${classroomId}:${(config.userInfo as { id?: number })?.id || ''}`;
  const saved = useRef<SavedState>({});
  const [tasks, setTasks] = useState<ClassroomTask[]>((config.assignmentWorkspaceItems || []) as ClassroomTask[]);
  const applicantFocus = useRef<{ card: HTMLElement; fallback: HTMLElement | null } | null>(null);
  const [session, setSession] = useState<ClassroomSession | null>(explicitSession.current.kind === 'invalid' ? null : explicitSession.current.session || plan?.anchor_session || sessions.find(item => item.is_anchor) || sessions[0] || null);
  const [panel, setPanel] = useState<Panel | null>(null);
  const activePanel = useRef(panel);
  useLayoutEffect(() => { activePanel.current = panel; }, [panel]);
  useLayoutEffect(() => {
    if (panel === 'session-detail') return () => { document.dispatchEvent(new Event('classroom:detail-dismiss')); };
  }, [panel]);
  // The layer retains closing content until its exit animation ends. Keep the
  // original surface mounted too, including its draft and scroll position.
  const [displayPanel, setDisplayPanel] = useState<Panel | null>(null);
  if (panel !== null && panel !== displayPanel) setDisplayPanel(panel);
  const [filter, setFilter] = useState('all');
  const [category, setCategory] = useState('all');
  const [query, setQuery] = useState('');
  const [previewFilter, setPreviewFilter] = useState('actionable');
  const [timelineQuery, setTimelineQuery] = useState('');
  const [pendingEditor, setPendingEditor] = useState<string | null>(null);
  const opener = useRef<HTMLElement | null>(null);
  const returnPanel = useRef<Panel | null>(null);
  const [displayReturnPanel, setDisplayReturnPanel] = useState<Panel | null>(null);
  if (panel !== null && displayReturnPanel !== returnPanel.current) setDisplayReturnPanel(returnPanel.current);
  const scrollPositions = useRef<Partial<Record<Panel, number>>>({});
  const suppressRestoreFocus = useRef(false);
  const externalReturn = useRef<Panel | null>(null);
  const externalHandoff = useRef<(() => void) | null>(null);
  const replayingExternal = useRef(false);
  const editorGeneration = useRef(0);
  const pendingEditorIntent = useRef<string | null>(null);
  const mounted = useRef(false);
  const initialRestore = useRef<{ key: string; state: SavedState } | null>(null);
  const [restoreScroll, setRestoreScroll] = useState(0);
  const preview = taskPreview(tasks, teacher);
  const history = taskHistory(tasks);
  const previewTasks = previewFilter === 'actionable' ? preview.rows : history.filter(task => taskMatchesFilter(task, teacher, previewFilter, '')).slice(0, 4);
  const previewCount = tasks.filter(task => taskMatchesFilter(task, teacher, previewFilter, '')).length;
  const indexSessions = sessions.filter(item => [item.session_number_label, item.detail_title, item.session_date, item.detail_meta].join(' ').toLowerCase().includes(timelineQuery.trim().toLowerCase()));
  const openHistory = () => { setFilter('all'); setQuery(''); open('tasks'); };

  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; editorGeneration.current++; pendingEditorIntent.current = null; externalHandoff.current = null; };
  }, []);
  const cancelEditorIntent = () => {
    editorGeneration.current++;
    pendingEditorIntent.current = null;
    setPendingEditor(null);
  };

  const openEditor = async (selector: string) => {
    if (pendingEditorIntent.current) return;
    pendingEditorIntent.current = selector;
    const generation = ++editorGeneration.current;
    setPendingEditor(selector);
    try {
      await classroomReadiness.wait();
      if (!mounted.current || generation !== editorGeneration.current) return;
      document.querySelector<HTMLButtonElement>(selector)?.click();
    } catch {
      if (mounted.current && generation === editorGeneration.current) window.UI?.showToast?.('课堂编辑工具尚未就绪，请刷新重试。', 'error');
    } finally {
      if (mounted.current && generation === editorGeneration.current) { pendingEditorIntent.current = null; setPendingEditor(null); }
    }
  };

  useLayoutEffect(() => {
    document.querySelectorAll('[data-cw-loading]').forEach(node => node.remove());
  }, []);

  useLayoutEffect(() => {
    const focus = applicantFocus.current;
    applicantFocus.current = null;
    if (focus && (!focus.card.isConnected || focus.card.hidden) &&
        (document.activeElement === document.body || focus.card.contains(document.activeElement))) {
      focus.fallback?.focus({ preventScroll: true });
    }
  }, [tasks]);

  const open = (next: Panel, trigger?: HTMLElement | null) => {
    cancelEditorIntent();
    externalHandoff.current = null;
    suppressRestoreFocus.current = false;
    if (!panel) opener.current = trigger || (document.activeElement instanceof HTMLElement ? document.activeElement : null);
    if (panel) scrollPositions.current[panel] = document.querySelector('.cw-dialog-scroll')?.scrollTop || 0;
    setRestoreScroll(scrollPositions.current[next] || 0);
    setPanel(next);
  };
  const consumeReturnState = () => {
    try {
      const state = JSON.parse(sessionStorage.getItem(storageKey) || '{}') as SavedState;
      state.restore = false; sessionStorage.setItem(storageKey, JSON.stringify(state));
    } catch { /* storage is optional */ }
  };
  const close = () => { cancelEditorIntent(); setPanel(null); returnPanel.current = null; consumeReturnState(); };

  useEffect(() => {
    let cancelled = false;
    if (initialRestore.current?.key !== storageKey) {
      let state: SavedState = {};
      try { state = JSON.parse(sessionStorage.getItem(storageKey) || '{}') as SavedState; } catch { /* storage is optional */ }
      initialRestore.current = { key: storageKey, state };
    }
    // Both StrictMode setups need the same original intent; only the surviving
    // setup may deliver it once readiness resolves.
    saved.current = { ...initialRestore.current.state };
    config.workspaceSelectedOrder = explicitSession.current.kind === 'none' && !hasAttendanceIntent ? saved.current.sessionOrder : explicitSession.current.session?.order_index;
    if (hasAttendanceIntent && explicitSession.current.kind === 'none') { saved.current.restore = false; consumeReturnState(); }
    if (explicitSession.current.kind === 'valid' && !isTeacherAppealLink) {
      saved.current.restore = false; consumeReturnState();
      void classroomReadiness.wait().then(() => { if (!cancelled) document.dispatchEvent(new CustomEvent('classroom:select-session', { detail: { order: explicitSession.current.session.order_index } })); }).catch(() => { if (!cancelled) window.UI?.showToast?.('指定课次尚未就绪，请刷新重试。', 'error'); });
    } else if (isTeacherAppealLink) {
      saved.current.restore = false; consumeReturnState();
    }
    if (saved.current.restore && explicitSession.current.kind === 'none' && !hasAttendanceIntent) {
      opener.current = document.querySelector<HTMLElement>(saved.current.openerKind === 'history' ? '[data-cw-history]' : '[data-cw-task-collection]');
      setFilter(saved.current.filter || 'all'); setCategory(saved.current.category || 'all'); setQuery(saved.current.query || ''); setPreviewFilter(saved.current.previewFilter || 'actionable');
      setRestoreScroll(saved.current.scroll || 0); returnPanel.current = saved.current.returnPanel || null;
      setTimelineQuery(saved.current.timelineQuery || '');
      if (saved.current.panel) scrollPositions.current[saved.current.panel] = saved.current.scroll || 0;
      if (saved.current.returnPanel) scrollPositions.current[saved.current.returnPanel] = saved.current.returnScroll || 0;
      if (saved.current.panel === 'session-detail') {
        const order = saved.current.sessionOrder;
        void classroomReadiness.wait().then(() => { if (!cancelled) document.dispatchEvent(new CustomEvent('classroom:select-session', { detail: { order, resume: true } })); }).catch(() => { if (!cancelled) window.UI?.showToast?.('课堂详情尚未就绪，请刷新重试。', 'error'); });
      } else setPanel(saved.current.panel || 'tasks');
      saved.current.restore = false;
      try { sessionStorage.setItem(storageKey, JSON.stringify(saved.current)); } catch { /* optional */ }
    }
    const selected = (event: Event) => {
      const value = (event as CustomEvent<ClassroomSession>).detail; setSession(value);
      try { const previous = JSON.parse(sessionStorage.getItem(storageKey) || '{}'); sessionStorage.setItem(storageKey, JSON.stringify({ ...previous, sessionOrder: value?.order_index })); } catch { /* optional */ }
    };
    const times = (event: Event) => {
      const states = (event as CustomEvent<Map<string, Record<string, unknown>>>).detail;
      setTasks(previous => {
        let changed = false;
        const next = previous.map(task => {
          const state = states.get(String(task.id));
          if (!state) return task;
          const patch = { accepting: Boolean(state.is_accepting_submissions), lateOpen: Boolean(state.is_late_submission_open),
            latePolicyLabel: String(state.late_policy_label || ''), deadlinePhase: String(state.deadline_phase || ''), countdownAt: String(state.countdown_at || '') };
          if (task.accepting === patch.accepting && task.lateOpen === patch.lateOpen && task.deadlinePhase === patch.deadlinePhase && task.countdownAt === patch.countdownAt && task.latePolicyLabel === patch.latePolicyLabel) return task;
          changed = true; return { ...task, ...patch };
        });
        return changed ? next : previous;
      });
    };
    document.addEventListener('classroom:session-selected', selected);
    document.addEventListener('classroom:assignment-time-states', times);
    const classificationChanged = (event: Event) => {
      const data = (event as CustomEvent<ClassroomTask & { assignment_id: number }>).detail;
      setTasks(previous => previous.map(task => String(task.id) === String(data.assignment_id)
        && (data.assessment_kind_version || 0) >= (task.assessment_kind_version || 0)
        ? { ...task, assessment_kind: data.assessment_kind, assessment_kind_label: data.assessment_kind_label,
          assessment_kind_version: data.assessment_kind_version, classification_status: data.classification_status }
        : task));
    };
    window.addEventListener('lanshare:assessment-kind-updated', classificationChanged);
    let applicantRequest: AbortController | undefined;
    const cancelApplicantRequest = () => applicantRequest?.abort();
    const refreshApplicants = async (taskId: string) => {
      cancelApplicantRequest();
      const request = new AbortController();
      applicantRequest = request;
      try {
        const response = await fetch(`/api/approvals/assignments/${encodeURIComponent(taskId)}/applicant-counts`, { signal: request.signal });
        if (!response.ok) throw new Error();
        const data = await response.json();
        if (request.signal.aborted) return;
        const counts = { pendingApplicants: data.pending_applicant_count, processedApplicants: data.processed_applicant_count };
        if (String(data.assignment_id) !== taskId || !Object.values(counts).every(value => Number.isSafeInteger(value) && value >= 0)) throw new Error();

        const cardSelector = `[data-assignment-id="${CSS.escape(taskId)}"]`;
        const slot = document.querySelector(`[data-assignment-task-card]${cardSelector} [data-applicant-chips]`);
        slot?.replaceChildren(...applicantChips(counts).map(chip => createComponent('chip', { kind: 'status', size: 'sm', ...chip })));
        const card = document.activeElement?.closest<HTMLElement>(`:is(.cw-task-card, [data-assignment-task-card])${cardSelector}`);
        if (card) {
          const dialog = card.closest('.cw-dialog');
          const fallback = dialog
            ? dialog.querySelector<HTMLElement>('.cw-filterbar .lq-dropdown__trigger') || dialog.querySelector<HTMLElement>('.cw-filterbar select')
            : document.querySelector<HTMLElement>('#cw-tasks-preview .cw-task-tabs [aria-pressed="true"]');
          applicantFocus.current = { card, fallback };
        }
        setTasks(previous => previous.map(task => String(task.id) === taskId ? { ...task, ...counts } : task));
      } catch {
        if (!request.signal.aborted) window.UI?.showToast?.('申请人数刷新失败，请刷新页面重试。', 'error');
      }
    };
    const pageShown = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      try { const previous = JSON.parse(sessionStorage.getItem(storageKey) || '{}') as SavedState;
        if (teacher && previous.restore && previous.panel === 'tasks' && previous.taskId) {
          void refreshApplicants(previous.taskId);
        }
        if (explicitSession.current.kind !== 'none' || hasAttendanceIntent) return;
        if (previous.restore && previous.panel === 'session-detail') document.dispatchEvent(new CustomEvent('classroom:select-session', { detail: { order: previous.sessionOrder, resume: true } }));
      } catch { /* optional */ }
      consumeReturnState();
    };
    window.addEventListener('pagehide', cancelApplicantRequest);
    window.addEventListener('pageshow', pageShown);
    return () => {
      cancelled = true;
      cancelApplicantRequest();
      document.removeEventListener('classroom:session-selected', selected);
      document.removeEventListener('classroom:assignment-time-states', times);
      window.removeEventListener('lanshare:assessment-kind-updated', classificationChanged);
      window.removeEventListener('pagehide', cancelApplicantRequest);
      window.removeEventListener('pageshow', pageShown);
    };
  }, [storageKey]);

  useLayoutEffect(() => {
    if (panel === 'timeline') {
      const scroll = document.querySelector<HTMLElement>('.cw-dialog-scroll');
      if (scroll) scroll.scrollTop = restoreScroll;
      document.querySelector<HTMLElement>('.cw-dialog [data-cw-session-order][aria-pressed="true"]')?.focus({ preventScroll: true });
    }
  }, [panel, restoreScroll]);

  useEffect(() => {
    // One lightweight clock for time-derived presentation, including individual
    // resubmission windows that do not share the assignment's ordinary deadline.
    const refreshTime = () => { if (!document.hidden) setTasks(previous => [...previous]); };
    const now = Date.now();
    const boundaries = tasks.flatMap(task => [
      parseClassroomDate(task.resubmissionDueAt),
      parseClassroomDate(task.countdownAt) - 86400000,
    ]).filter(value => Number.isFinite(value) && value > now);
    const nextBoundary = Math.min(now + 60000, ...boundaries);
    const timer = window.setTimeout(refreshTime, Math.max(25, nextBoundary - now + 25));
    document.addEventListener('visibilitychange', refreshTime);
    return () => { window.clearTimeout(timer); document.removeEventListener('visibilitychange', refreshTime); };
  }, [tasks]);

  useEffect(() => {
    const click = (event: MouseEvent) => {
      const target = event.target instanceof Element ? event.target : null;
      const trigger = target?.closest<HTMLElement>('[data-cw-open]');
      if (trigger && trigger.dataset.cwOpen && trigger.dataset.cwOpen in labels) open(trigger.dataset.cwOpen as Panel, trigger);
      if (!event.ctrlKey && !event.metaKey && !event.shiftKey && target?.closest('[data-assignment-link], a[href^="/assignment/"]')) {
        const state: SavedState = { panel: 'tasks', filter, category, query, scroll: document.querySelector('.cw-dialog-scroll')?.scrollTop || 0, restore: true, sessionOrder: session?.order_index, previewFilter, taskId: target?.closest<HTMLElement>('[data-assignment-id]')?.dataset.assignmentId, openerKind: opener.current?.hasAttribute('data-cw-history') ? 'history' : 'tasks' };
        try { sessionStorage.setItem(storageKey, JSON.stringify(state)); } catch { /* optional */ }
      }
      // Deliver this editor action only after locks release and its original
      // business surface has been restored. The legacy handler still owns it.
      const external = target?.closest<HTMLButtonElement>('[data-cw-external-modal]');
      if (panel && external && !replayingExternal.current) {
        event.preventDefault(); event.stopImmediatePropagation();
        scrollPositions.current[panel] = document.querySelector('.cw-dialog-scroll')?.scrollTop || 0;
        if (external.closest('[data-group-config-btn]')) externalReturn.current = panel;
        externalHandoff.current = () => {
          if (!external.isConnected || external.disabled) return;
          replayingExternal.current = true;
          try { external.click(); } finally { replayingExternal.current = false; }
        };
        suppressRestoreFocus.current = true; close();
      }
    };
    const request = (event: Event) => {
      const next = (event as CustomEvent<{ panel: Panel | null; back?: boolean; origin?: HTMLElement; handoff?: boolean; resume?: boolean }>).detail;
      if (next.handoff) { cancelEditorIntent(); externalHandoff.current = null; suppressRestoreFocus.current = true; setPanel(null); return; }
      if (next.back) { setRestoreScroll(returnPanel.current ? scrollPositions.current[returnPanel.current] || 0 : 0); setPanel(returnPanel.current); returnPanel.current = null; return; }
      if (!next.resume && next.panel !== panel && (next.panel === 'material-detail' || next.panel === 'session-detail')) returnPanel.current = panel;
      if (!next.panel) { close(); return; }
      open(next.panel, next.origin);
    };
    const navigate = (event: Event) => {
      const detail = (event as CustomEvent<{ panel: Panel; sessionOrder?: string | number }>).detail;
      const state: SavedState = { panel: detail.panel, sessionOrder: detail.sessionOrder, filter, category, query, previewFilter, timelineQuery, scroll: document.querySelector('.cw-dialog-scroll')?.scrollTop || 0, restore: true, returnPanel: returnPanel.current || undefined, returnScroll: returnPanel.current ? scrollPositions.current[returnPanel.current] || 0 : 0 };
      try { sessionStorage.setItem(storageKey, JSON.stringify(state)); } catch { /* optional */ }
    };
    document.addEventListener('classroom:workspace-navigate', navigate);
    document.addEventListener('click', click, true);
    document.addEventListener('classroom:workspace-panel', request);
    const externalClosed = () => {
      if (!externalReturn.current) return;
      const previous = externalReturn.current; externalReturn.current = null;
      setRestoreScroll(scrollPositions.current[previous] || 0); setPanel(previous);
    };
    document.addEventListener('classroom:group-config-closed', externalClosed);
    return () => { document.removeEventListener('classroom:workspace-navigate', navigate); document.removeEventListener('click', click, true); document.removeEventListener('classroom:workspace-panel', request); document.removeEventListener('classroom:group-config-closed', externalClosed); };
  }, [panel, filter, category, query, session, storageKey, previewFilter, timelineQuery]);

  const taskTarget = document.getElementById('cw-tasks-preview');
  return <>
    {taskTarget && createPortal(<>
      <div className="cw-section-head"><div className="cw-section-title"><h2>{teacher ? '待处理任务' : '作业与考试'}</h2><WorkspaceExplanation title="课堂任务" text="整个课堂的作业与考试，不随所选课次筛选。已提交、已关闭与历史记录均可回看。" /></div><div className="cw-secondary-actions">{teacher && <LqButton variant="soft" type="button" className="cw-button" attrs={{ "data-classroom-grade-publication": "", "data-offering-id": classroomId }}>成绩公布</LqButton>}<LqButton variant="soft" type="button" className="cw-button" onClick={openHistory} attrs={{ "data-cw-history": "" }}>历史作业与考试</LqButton></div></div>
      <p className="cw-task-scope">整个课堂 · 共 {tasks.length} 项</p>
      <LqChipGroup className="cw-task-tabs" label="任务筛选" value={previewFilter} onChange={setPreviewFilter} items={[["actionable", "待处理"], [teacher ? 'draft' : 'submitted', teacher ? '草稿' : '已提交与结果'], ['all', '全部']].map(([value, label]) => ({ value, label, count: tasks.filter(task => taskMatchesFilter(task, teacher, value, '')).length }))} />
      {!previewTasks.length ? <LqEmpty className="cw-empty"  title={!tasks.length ? teacher ? '尚未布置课堂任务。' : '老师尚未发布课堂任务。' : previewFilter === 'actionable' ? '目前没有待处理任务，已提交与历史记录仍可查看。' : '当前筛选没有任务，可切换全部或查看历史。'} />
        : <ul className="cw-task-cards" key={previewFilter}>{previewTasks.map(task => {
          const state = taskPresentation(task, teacher);
          const deadline = taskDeadlineLabel(task);
          const href = `/assignment/${task.id}`;
          return <LqCardFrame as="li" title={task.title} className="cw-task-card" key={task.id} attrs={{ "data-assignment-id": task.id }}>
            <div className="cw-task-card-head">
              <div className="cw-task-card-tags">
                <span className="cw-task-kind">{taskCategoryLabel(task)}</span>
                {teacher && applicantChips(task).map(chip => <LqStatusChip key={chip.tone} {...chip} />)}
              </div>
              <LqStatus family={teacher ? 'assignment' : 'submission'} state={teacher ? task.status === 'new' ? 'draft' : task.status === 'closed' || task.deadlinePhase === 'closed' ? 'closed' : 'published' : task.submissionStatus} label={state.status} />
            </div>
            <a className="cw-task-title" data-assignment-link={href} href={href}>{task.title}</a>
            <div className="cw-task-card-foot">
              <div><span className="cw-meta">{deadline ? `${deadline} ${task.canResubmit ? '重交截止' : '截止'}` : '未设置截止时间'}</span>{taskConstraintLabel(task) && <p className="cw-constraint">{taskConstraintLabel(task)}</p>}</div>
              <LqButton variant={state.actionable ? "prominent" : "soft"} className={`cw-button${state.actionable ? ' is-primary' : ''}`} href={href} attrs={{ "data-assignment-link": href }}>{state.action} →</LqButton>
            </div>
          </LqCardFrame>;
        })}</ul>}
      {previewFilter === 'actionable' && preview.urgentOverflow > 0 && <LqButton variant="soft" type="button" className="cw-overflow" onClick={() => { setFilter('urgent'); setQuery(''); open('tasks'); }} attrs={{ "data-lq-shape": "surface" }}>还有 {preview.urgentOverflow} 项将在 24 小时内截止，查看紧急任务</LqButton>}
      <div className="cw-secondary-actions"><LqButton variant="soft" type="button" className="cw-button" onClick={() => { setFilter('all'); setQuery(''); open('tasks'); }} attrs={{ "data-cw-task-collection": "" }}>全部任务（{tasks.length}） →</LqButton>
      {teacher && <><LqButton variant="prominent" type="button" className="cw-button is-primary" disabled={pendingEditor !== null} loading={pendingEditor === '[data-cw-create-assignment]'} onClick={() => void openEditor('[data-cw-create-assignment]')}>新建作业</LqButton><LqButton variant="soft" type="button" className="cw-button" disabled={pendingEditor !== null} loading={pendingEditor === '[data-cw-assign-exam]'} onClick={() => void openEditor('[data-cw-assign-exam]')}>从试卷库添加</LqButton>{pendingEditor && <span className="cw-meta" role="status">正在准备编辑工具…</span>}</>}
      </div>
    </>, taskTarget)}
    <Dialog open={panel !== null} onOpenChange={value => { if (!value) close(); }}>
      <DialogContent data-lq-material="raised" className="cw-dialog classroom-page classroom-workspace-v2" onOpenAutoFocus={event => {
        if (panel === 'tasks') {
          if (saved.current.taskId) { const card = document.querySelector<HTMLElement>(`.cw-dialog [data-assignment-task-card][data-assignment-id="${saved.current.taskId}"]`); if (card && !card.hidden) { event.preventDefault(); card.focus({ preventScroll: true }); saved.current.taskId = undefined; return; } }
          const filterControl = document.querySelector<HTMLElement>('.cw-dialog .cw-filterbar select');
          if (filterControl) { event.preventDefault(); filterControl.focus({ preventScroll: true }); }
        }
        if (panel === 'timeline') {
          const selected = document.querySelector<HTMLElement>('.cw-dialog [data-cw-session-order][aria-pressed="true"]');
          if (selected) { event.preventDefault(); selected.focus({ preventScroll: true }); selected.scrollIntoView({ block: 'nearest' }); }
        }
      }} returnFocus={() => opener.current}
        onCloseAutoFocus={event => { if (activePanel.current !== null || suppressRestoreFocus.current) event.preventDefault(); }}
        onAfterClose={() => {
          if (activePanel.current !== null) return;
          const callback = externalHandoff.current; externalHandoff.current = null;
          suppressRestoreFocus.current = false;
          document.dispatchEvent(new CustomEvent('classroom:workspace-closed'));
          callback?.();
        }}>
        <div className="cw-dialog-heading"><DialogTitle>{displayPanel ? labels[displayPanel] : '课堂工作区'}</DialogTitle><DialogDescription>{displayPanel === 'tasks' ? '本课堂全部已授权任务，包含已提交、已截止和历史记录。' : displayPanel === 'materials' ? '课堂材料目录，保留目录导航、预览和下载权限。' : displayPanel === 'timeline' ? '选择课次查看完整详情与材料；横向课次导航始终保留。' : session?.detail_title || session?.title || '查看详细信息'}</DialogDescription></div>
        {displayPanel === 'material-detail' && displayReturnPanel && <LqButton variant="link" type="button" className="cw-text-button cw-back" onClick={() => { setRestoreScroll(scrollPositions.current[displayReturnPanel] || 0); setPanel(displayReturnPanel); returnPanel.current = null; }}>← 返回列表</LqButton>}
        {displayPanel === 'tasks' && <div className="cw-filterbar"><LqNativeSelect label="任务状态" value={filter} onChange={event => setFilter(event.target.value)}><option value="all">全部（{tasks.length}）</option><option value="actionable">待处理（{preview.actionableCount}）</option><option value="urgent">24 小时内截止（{preview.urgentCount}）</option>{teacher ? <option value="draft">草稿</option> : <option value="submitted">已提交 / 已批改</option>}<option value="closed">已关闭</option></LqNativeSelect><LqNativeSelect label="任务分类" value={category} onChange={event => setCategory(event.target.value)}><option value="all">全部分类</option><option value="homework">平时作业</option><option value="midterm">期中测验</option><option value="final">期末测验</option><option value="legacy_unknown">{teacher ? '分类待确认' : '历史任务'}</option>{tasks.some(task => task.source_feature === 'personal_stage') && <option value="personal_stage">个人阶段试炼</option>}</LqNativeSelect><LqNativeInput fieldClassName="cw-search-label" label="查找任务" value={query} onChange={event => setQuery(event.target.value)} type="search" placeholder="输入任务名称" /></div>}
        {displayPanel === 'timeline' && <div className="cw-filterbar"><LqNativeInput label="查找课次" type="search" value={timelineQuery} onChange={event => setTimelineQuery(event.target.value)} placeholder="课次、标题或日期" /></div>}
        <div className="cw-dialog-scroll">
          {displayPanel === 'tasks' && !tasks.some(task => taskMatchesFilter(task, teacher, filter, query, Date.now(), category)) && <LqEmpty className="cw-empty" role="status" title={"没有符合当前筛选条件的任务。"} />}
          {displayPanel === 'timeline' && !indexSessions.length && <LqEmpty className="cw-empty" role="status" title={"没有匹配的课次，请更换搜索内容。"} />}
          {displayPanel === 'timeline' ? <div className="cw-timeline-index">{indexSessions.map(item => <LqButton variant="soft" type="button" key={String(item.order_index)} className="cw-timeline-index-item" onClick={() => document.dispatchEvent(new CustomEvent('classroom:select-session', { detail: { order: item.order_index } }))} attrs={{ "data-lq-shape": "surface", "data-cw-session-order": item.order_index, "aria-pressed": String(item.order_index) === String(session?.order_index), "aria-haspopup": "dialog" }}><span>{item.session_number_label}</span><strong>{item.segment_title || item.detail_title || item.title}</strong><small>{item.session_date || item.session_status_label}{item.knowledge_progress ? <span className="cw-kp" data-state={item.knowledge_progress.lifecycle} style={{ ['--kp' as string]: `${item.knowledge_progress.progress}%` }} title={`本课知识点完成 ${item.knowledge_progress.progress}%`}><span className="cw-kp__ring" aria-hidden="true" />{item.knowledge_progress.progress}%</span> : null}</small></LqButton>)}</div> : displayPanel && <ExistingSurface panel={displayPanel} filter={filter} category={category} query={query} tasks={tasks} teacher={teacher} restoreScroll={restoreScroll} />}
        </div>
      </DialogContent>
    </Dialog>
  </>;
}
