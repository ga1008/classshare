import { apiFetch } from '/static/js/api.js';
import { initLearningMaterialSelector } from '/static/js/learning_material_selector.js';
import { initSessionMaterialAiAssistant } from '/static/js/session_material_ai_assistant.js';
import { initAssignmentClocks } from '/static/js/assignment_time.js?v=task-cards-20260909';
import { showToast } from '/static/js/ui.js';
import { openMaterialListPopup } from '/static/js/classroom_material_list.js';
import { bindClassroomLessonRail, materialEntryDecision, sessionMaterialScope, resolveClassroomSessionLink } from '/static/js/classroom_workspace.js';
import { setOverlayOpen } from '/static/js/ui_overlay_motion.js';
import { adoptDomainControl } from './lq/domain-controls.js';
import { enhanceNavMenus } from './lq/nav-menu.js';
import { getLayerSystem } from './lq/layer.js';
import { openKnowledgeTree, lifecycleLabel } from './session_knowledge_tree.js';
import { openKnowledgeTreeManager } from './session_knowledge_tree_manager.js';
import { resolveAttendanceLink } from './login_attendance_link.js';
import { createAmbientPoll } from './ambient_poll.js';
import { initAttendanceDashboardEntry, attendanceEntryState, refreshAttendanceVisibility, openAttendanceDashboardFromEntry } from './attendance_dashboard_entry.js';

const learningMaterialSelector = initLearningMaterialSelector();

function buildLearningViewerUrl(viewerUrl, session = null) {
    const urlText = String(viewerUrl || '').trim();
    if (!urlText) return '';
    try {
        const url = new URL(urlText, window.location.origin);
        const classOfferingId = window.APP_CONFIG?.classOfferingId;
        if (classOfferingId) {
            url.searchParams.set('class_offering_id', String(classOfferingId));
        }
        if (session?.id && !session?.is_home_entry && session?.entry_type !== 'home') {
            url.searchParams.set('session_id', String(session.id));
        }
        return url.pathname + url.search + url.hash;
    } catch {
        return urlText;
    }
}

function initCoursePopover() {
    const popover = document.getElementById('course-info-popover');
    if (!popover) return;

    const closeBtn = document.getElementById('course-popover-close');
    const titleEl = document.getElementById('course-popover-title');
    const kickerEl = document.getElementById('course-popover-kicker');
    const triggerButtons = Array.from(document.querySelectorAll('[data-course-popover-target]'));
    const panels = Array.from(popover.querySelectorAll('[data-course-popover-panel]'));
    const popoverCard = popover.querySelector('.course-popover-card');
    const smartAttendancePanel = document.getElementById('smartAttendancePanel');
    const smartAttendanceMessage = document.getElementById('smartAttendanceMessage');
    const smartAttendanceMetrics = document.getElementById('smartAttendanceMetrics');
    const smartAttendanceWeekChart = document.getElementById('smartAttendanceWeekChart');
    const smartAttendanceCourseChart = document.getElementById('smartAttendanceCourseChart');
    const smartAttendanceInsights = document.getElementById('smartAttendanceInsights');
    const smartAttendanceRows = document.getElementById('smartAttendanceRows');
    const smartAttendanceTableNote = document.getElementById('smartAttendanceTableNote');
    const smartAttendanceSyncBtn = document.getElementById('smartAttendanceSyncBtn');
    const smartAttendanceAbnormalPopover = document.getElementById('smartAttendanceAbnormalPopover');
    const smartAttendanceExportButtons = Array.from(document.querySelectorAll('[data-smart-attendance-export]'));
    const layers = getLayerSystem(popover.ownerDocument);
    let popoverLayer = null;
    let attendanceDetailLayer = null;
    let attendanceLoaded = false;
    let attendanceLoading = false;
    let attendanceExportReady = false;
    let attendanceExporting = false;
    let latestAttendancePayload = null;
    const attendanceAdvicePollCounts = new Map();
    let attendanceAdviceRefreshTimer = 0;

    const selectPanel = (targetName) => {
        const resolvedTarget = panels.some((panel) => panel.dataset.coursePopoverPanel === targetName)
            ? targetName
            : 'stats';

        panels.forEach((panel) => {
            panel.hidden = panel.dataset.coursePopoverPanel !== resolvedTarget;
        });

        return resolvedTarget;
    };

    const formatPercent = (value) => value == null ? '—' : `${Number(value).toFixed(1)}%`;
    const riskLabel = (risk) => ({
        high: '高风险',
        medium: '需关注',
        watch: '轻提醒',
        healthy: '稳定',
        none: '暂无',
    }[String(risk || '')] || '暂无');
    const riskTone = (risk) => ({
        high: 'danger',
        medium: 'warning',
        watch: 'watch',
        healthy: 'success',
        none: 'neutral',
    }[String(risk || '')] || 'neutral');
    const isTeacherAttendanceView = () => window.APP_CONFIG?.userInfo?.role === 'teacher';

    const renderAttendanceEmpty = (message) => {
        latestAttendancePayload = null;
        if (smartAttendancePanel && !isTeacherAttendanceView()) smartAttendancePanel.hidden = true;
        if (smartAttendanceMessage) smartAttendanceMessage.textContent = message || '当前课堂还没有可统计的智慧课堂点名记录。';
        if (smartAttendanceMetrics) smartAttendanceMetrics.innerHTML = '';
        if (smartAttendanceWeekChart) {
            smartAttendanceWeekChart.innerHTML = `<div class="smart-attendance-empty">${isTeacherAttendanceView() ? '暂无趋势数据' : '暂无个人课次数据'}</div>`;
        }
        if (smartAttendanceCourseChart) smartAttendanceCourseChart.innerHTML = '<div class="smart-attendance-empty">暂无对比数据</div>';
        if (smartAttendanceInsights) smartAttendanceInsights.innerHTML = '';
        if (smartAttendanceRows) smartAttendanceRows.innerHTML = '<tr><td colspan="7" class="is-empty">同步智慧课堂点名后，这里会显示出勤明细。</td></tr>';
        if (smartAttendanceTableNote) smartAttendanceTableNote.textContent = '';
        closeAttendanceAbnormalPopover();
        setAttendanceExportReady(false);
    };

    const setAttendanceExportReady = (ready) => {
        attendanceExportReady = Boolean(ready);
        smartAttendanceExportButtons.forEach((button) => {
            button.disabled = !attendanceExportReady || attendanceExporting;
        });
    };

    const setAttendanceExporting = (busy, format = '') => {
        attendanceExporting = Boolean(busy);
        smartAttendanceExportButtons.forEach((button) => {
            button.disabled = !attendanceExportReady || attendanceExporting;
            button.setAttribute('aria-busy', attendanceExporting ? 'true' : 'false');
            const label = button.querySelector('span');
            if (!label) return;
            if (!button.dataset.originalLabel) button.dataset.originalLabel = label.textContent || '';
            label.textContent = attendanceExporting && button.dataset.smartAttendanceExport === format
                ? '导出中'
                : button.dataset.originalLabel;
        });
    };

    const filenameFromDisposition = (disposition) => {
        const value = String(disposition || '');
        const utf8Match = value.match(/filename\*=UTF-8''([^;]+)/i);
        if (utf8Match) {
            try {
                return decodeURIComponent(utf8Match[1]);
            } catch {
                return utf8Match[1];
            }
        }
        const plainMatch = value.match(/filename="?([^";]+)"?/i);
        return plainMatch ? plainMatch[1] : '';
    };

    const downloadAttendanceExport = async (format) => {
        if (!window.APP_CONFIG?.classOfferingId || attendanceExporting) return;
        const normalizedFormat = format === 'pdf' ? 'pdf' : 'xlsx';
        setAttendanceExporting(true, normalizedFormat);
        try {
            const response = await fetch(
                `/api/classrooms/${window.APP_CONFIG.classOfferingId}/smart-attendance/export?format=${encodeURIComponent(normalizedFormat)}`,
                { credentials: 'same-origin' },
            );
            if (!response.ok) {
                const contentType = response.headers.get('Content-Type') || '';
                let message = '导出平时成绩记录表失败。';
                if (contentType.includes('application/json')) {
                    const payload = await response.json().catch(() => ({}));
                    message = payload.detail || payload.message || message;
                } else {
                    const text = await response.text().catch(() => '');
                    message = text || message;
                }
                throw new Error(message);
            }
            const blob = await response.blob();
            const fallbackName = `智慧课堂平时成绩记录表.${normalizedFormat === 'pdf' ? 'pdf' : 'xlsx'}`;
            const filename = filenameFromDisposition(response.headers.get('Content-Disposition')) || fallbackName;
            const url = URL.createObjectURL(blob);
            const anchor = document.createElement('a');
            anchor.href = url;
            anchor.download = filename;
            document.body.appendChild(anchor);
            anchor.click();
            anchor.remove();
            window.setTimeout(() => URL.revokeObjectURL(url), 1200);
            showToast(`${normalizedFormat === 'pdf' ? 'PDF' : 'Excel'} 导出已生成`, 'success');
        } catch (error) {
            showToast(error.message || '导出平时成绩记录表失败。', 'error');
        } finally {
            setAttendanceExporting(false, normalizedFormat);
        }
    };

    const closeAttendanceAbnormalPopover = () => {
        if (!smartAttendanceAbnormalPopover) return;
        if (attendanceDetailLayer) void layers.close(attendanceDetailLayer, 'button');
        else {
            smartAttendanceAbnormalPopover.hidden = true;
            smartAttendanceAbnormalPopover.innerHTML = '';
        }
    };

    const openAttendanceAbnormalPopover = (trigger) => {
        if (!smartAttendanceAbnormalPopover || !popoverLayer) return;
        const cleanup = (_reason, current) => {
            if (attendanceDetailLayer !== current) return;
            attendanceDetailLayer = null;
            smartAttendanceAbnormalPopover.innerHTML = '';
        };
        // This is an inline sticky detail surface, not a second viewport modal.
        // Register it as the parent's child so one Escape closes only the detail.
        attendanceDetailLayer = layers.open(smartAttendanceAbnormalPopover, {
            type: 'popover', modality: 'non-modal', parentLayer: popoverLayer,
            trigger, initialFocus: smartAttendanceAbnormalPopover.querySelector('button'),
            onClose: cleanup, onDestroy: cleanup,
        });
    };

    const renderMetricCard = (label, value, note, tone = 'neutral', options = {}) => {
        const interactiveAttrs = options.action
            ? ' role="button" tabindex="0" data-smart-attendance-abnormal-trigger="true" aria-haspopup="dialog"'
            : '';
        const detail = options.action ? '<small class="smart-attendance-metric-action">详情</small>' : '';
        return `
        <article class="smart-attendance-metric is-${escapeHtml(tone)}${options.action ? ' is-actionable' : ''}"${interactiveAttrs}>
            <span>${escapeHtml(label)}</span>
            <strong>${escapeHtml(value)}</strong>
            <small>${escapeHtml(note || '')}</small>
            ${detail}
        </article>
    `;
    };

    const comparisonTone = (item) => {
        if (item?.is_current || item?.delta_from_current === undefined) return 'current';
        const delta = Number(item.delta_from_current || 0);
        if (delta >= 1) return 'more';
        if (delta <= -1) return 'less';
        return 'even';
    };

    const renderAttendanceBars = (items, { labelKey = 'label', valueKey = 'rate', noteBuilder = null, toneBuilder = null } = {}) => {
        if (!items.length) return '<div class="smart-attendance-empty">暂无可展示的数据</div>';
        return items.map((item) => {
            const rate = Number(item[valueKey] || 0);
            const width = Math.max(2, Math.min(rate, 100));
            const note = typeof noteBuilder === 'function' ? noteBuilder(item) : `${formatPercent(rate)}`;
            const tone = typeof toneBuilder === 'function' ? toneBuilder(item) : 'neutral';
            return `
                <div class="smart-attendance-bar-row is-${escapeHtml(tone)}">
                    <span>${escapeHtml(item[labelKey] || '-')}</span>
                    <div class="smart-attendance-bar"><i style="width:${width}%"></i></div>
                    <strong>${escapeHtml(note)}</strong>
                </div>
            `;
        }).join('');
    };

    const renderAttendanceLineChart = (items) => {
        items = items.filter(item => item.rate != null);
        if (!items.length) return '<div class="smart-attendance-empty">暂无趋势数据</div>';
        const width = 560;
        const height = 220;
        const padding = { left: 40, right: 18, top: 18, bottom: 44 };
        const plotWidth = width - padding.left - padding.right;
        const plotHeight = height - padding.top - padding.bottom;
        const points = items.map((item, index) => {
            const x = padding.left + (items.length === 1 ? plotWidth / 2 : (plotWidth * index) / (items.length - 1));
            const rate = Math.max(0, Math.min(Number(item.rate || 0), 100));
            const y = padding.top + plotHeight - (rate / 100) * plotHeight;
            return { ...item, x, y, rate };
        });
        const path = points.map((point, index) => `${index ? 'L' : 'M'}${point.x.toFixed(1)} ${point.y.toFixed(1)}`).join(' ');
        const areaPath = `${path} L${points[points.length - 1].x.toFixed(1)} ${padding.top + plotHeight} L${points[0].x.toFixed(1)} ${padding.top + plotHeight} Z`;
        const gridLines = [100, 75, 50].map((rate) => {
            const y = padding.top + plotHeight - (rate / 100) * plotHeight;
            return `<g class="smart-attendance-line-grid"><line x1="${padding.left}" y1="${y}" x2="${width - padding.right}" y2="${y}"></line><text x="8" y="${y + 4}">${rate}%</text></g>`;
        }).join('');
        const circles = points.map((point) => `
            <g class="smart-attendance-line-point">
                <circle cx="${point.x.toFixed(1)}" cy="${point.y.toFixed(1)}" r="4.5"></circle>
                <text x="${point.x.toFixed(1)}" y="${Math.max(14, point.y - 10).toFixed(1)}">${formatPercent(point.rate)}</text>
            </g>
        `).join('');
        const labels = points.map((point, index) => {
            const anchor = index === 0 ? 'start' : (index === points.length - 1 ? 'end' : 'middle');
            return `<text class="smart-attendance-line-label" x="${point.x.toFixed(1)}" y="${height - 18}" text-anchor="${anchor}">${escapeHtml(point.label || '-')}</text>`;
        }).join('');
        const captions = items.map((item) => `<span>${escapeHtml(item.label || '-')} · ${formatPercent(item.rate)} · ${Number(item.session_count || 0)}次</span>`).join('');
        return `
            <div class="smart-attendance-line-chart" role="img" aria-label="周次出勤率折线图">
                <svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none">
                    ${gridLines}
                    <path class="smart-attendance-line-area" d="${areaPath}"></path>
                    <path class="smart-attendance-line-path" d="${path}"></path>
                    ${circles}
                    ${labels}
                </svg>
                <div class="smart-attendance-line-caption">${captions}</div>
            </div>
        `;
    };

    const scheduleAttendanceAdviceRefresh = (advice = {}) => {
        if (isTeacherAttendanceView()) return;
        if (!advice || advice.available) return;
        const status = String(advice.status || '').toLowerCase();
        if (!['queued', 'running', 'retrying'].includes(status)) return;
        const fingerprint = String(advice.fingerprint || 'current');
        const pollCount = attendanceAdvicePollCounts.get(fingerprint) || 0;
        if (pollCount >= 3) return;
        attendanceAdvicePollCounts.set(fingerprint, pollCount + 1);
        const delays = [4500, 12000, 24000];
        window.clearTimeout(attendanceAdviceRefreshTimer);
        attendanceAdviceRefreshTimer = window.setTimeout(() => {
            if (document.hidden || popover.hidden || !popover.classList.contains('popover-open')) return;
            loadAttendanceAnalytics({ force: true, adviceRefresh: true });
        }, delays[Math.min(pollCount, delays.length - 1)]);
    };

    const renderPersonalSessionAttendance = (items) => {
        if (!items.length) return '<div class="smart-attendance-empty">暂无个人课次数据</div>';
        const legendItems = [
            ['checked', '✓', '出勤'],
            ['absent', '×', '缺勤'],
            ['leave', '○', '请假'],
            ['late', '⊕', '迟到/早退'],
        ];
        const cards = items.map((item) => {
            const tone = item.status_tone || 'unknown';
            const label = item.label || `第${Number(item.order || 0) || '-'}次课`;
            const time = item.checkin_time || '';
            const statusLabel = item.status_label || '暂无记录';
            return `
                <article class="smart-attendance-session-item is-${escapeHtml(tone)}" role="listitem" title="${escapeHtml(`${label}${time ? ` · ${time}` : ''} · ${statusLabel}`)}">
                    <span class="smart-attendance-session-marker" aria-hidden="true">${escapeHtml(item.status_marker || '—')}</span>
                    <strong>${escapeHtml(label)}</strong>
                    <small>${escapeHtml(time || '时间待确认')}</small>
                    <em>${escapeHtml(statusLabel)}</em>
                </article>
            `;
        }).join('');
        const legend = legendItems.map(([tone, marker, label]) => `
            <span class="smart-attendance-session-legend-item is-${tone}">
                <i>${marker}</i>${label}
            </span>
        `).join('');
        return `
            <div class="smart-attendance-session-view">
                <div class="smart-attendance-session-grid" role="list" aria-label="每次课本人出勤情况">${cards}</div>
                <div class="smart-attendance-session-legend" aria-label="出勤符号说明">${legend}</div>
            </div>
        `;
    };

    const renderAttendanceAbnormalPopover = (payload = {}, trigger) => {
        if (!smartAttendanceAbnormalPopover) return;
        const summary = payload.summary || {};
        const isTeacher = isTeacherAttendanceView();
        const personal = payload.personal || null;
        if (!isTeacher) {
            const personalSessions = Array.isArray(payload.personal_sessions) ? payload.personal_sessions : [];
            const abnormalSessions = personalSessions.filter((item) => item.is_abnormal);
            const leaveCount = Number(summary.sick_leave || 0) + Number(summary.personal_leave || 0);
            const attendanceDetail = `出勤 ${summary.checked || 0} / 应到 ${Math.max(0, Number(summary.total || 0) - leaveCount)}`;
            const attendanceTone = summary.attendance_rate == null ? 'neutral' : summary.attendance_rate >= 90 ? 'success' : summary.attendance_rate < 80 ? 'danger' : 'warning';
            const statusCards = [
                ['缺勤', Number(summary.absent || 0), 'danger'],
                ['迟到/早退', Number(summary.late_or_early || 0), 'warning'],
                ['请假', leaveCount, 'watch'],
                ['记录课次', Number(summary.total || 0), 'neutral'],
            ].map(([label, value, tone]) => `
                <article class="smart-attendance-detail-stat is-${tone}">
                    <span>${label}</span>
                    <strong>${value}</strong>
                </article>
            `).join('');
            const typeList = [
                ['缺勤', Number(summary.absent || 0), 'danger'],
                ['迟到/早退', Number(summary.late_or_early || 0), 'warning'],
                ['病假', Number(summary.sick_leave || 0), 'watch'],
                ['事假', Number(summary.personal_leave || 0), 'watch'],
            ].filter(([, value]) => value > 0);
            const typeItems = typeList.length
                ? typeList.map(([label, value, tone]) => `
                    <li>
                        <span>${escapeHtml(label)}</span>
                        <strong class="is-${escapeHtml(tone)}">${Number(value)} 条</strong>
                    </li>
                `).join('')
                : '<li class="is-empty">暂无个人异常出勤记录</li>';
            const sessionList = abnormalSessions.length
                ? abnormalSessions.map((item) => `
                    <li>
                        <span>${escapeHtml(item.label || '未标课次')}${item.checkin_time ? ` · ${escapeHtml(item.checkin_time)}` : ''}</span>
                        <strong>${escapeHtml(item.status_marker || '')} ${escapeHtml(item.status_label || '异常')}</strong>
                        <small>仅显示你的个人出勤状态</small>
                    </li>
                `).join('')
                : '<li class="is-empty">近期课次暂无个人异常记录</li>';

            smartAttendanceAbnormalPopover.innerHTML = `
                <div class="smart-attendance-detail-head">
                    <div>
                        <span>我的异常记录</span>
                        <strong>${Number(summary.abnormal || 0)} 条</strong>
                    </div>
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass smart-attendance-detail-close" data-smart-attendance-abnormal-close aria-label="关闭">×</button>
                </div>
                <div class="smart-attendance-detail-stats">${statusCards}</div>
                <div class="smart-attendance-detail-grid">
                    <section>
                        <h5>异常类型</h5>
                        <ul>${typeItems}</ul>
                    </section>
                    <section>
                        <h5>异常课次</h5>
                        <ul>${sessionList}</ul>
                    </section>
                </div>
            `;
            openAttendanceAbnormalPopover(trigger);
            return;
        }
        const studentRows = isTeacher
            ? (Array.isArray(payload.students) ? payload.students : [])
            : (personal ? [personal] : []);
        const riskyStudents = studentRows
            .filter((student) => Number(student.abnormal_count || 0) > 0)
            .slice(0, 8);
        const abnormalSessions = (Array.isArray(payload.session_chart) ? payload.session_chart : [])
            .filter((item) => Number(item.abnormal || 0) > 0)
            .slice(-8)
            .reverse();
        const leaveCount = Number(summary.sick_leave || 0) + Number(summary.personal_leave || 0);
        const statusCards = [
            ['缺勤', Number(summary.absent || 0), 'danger'],
            ['迟到/早退', Number(summary.late_or_early || 0), 'warning'],
            ['请假', leaveCount, 'watch'],
            ['覆盖课次', Number(summary.synced_session_count || 0), 'neutral'],
        ].map(([label, value, tone]) => `
            <article class="smart-attendance-detail-stat is-${tone}">
                <span>${label}</span>
                <strong>${value}</strong>
            </article>
        `).join('');
        const studentList = riskyStudents.length
            ? riskyStudents.map((student) => {
                const studentLeave = Number(student.sick_leave || 0) + Number(student.personal_leave || 0);
                const name = `${student.student_name || '-'}${student.student_number ? ` · ${student.student_number}` : ''}`;
                return `
                    <li>
                        <span>${escapeHtml(name)}</span>
                        <strong>${formatPercent(student.attendance_rate)}</strong>
                        <small>缺勤 ${Number(student.absent || 0)} · 迟到/早退 ${Number(student.late_or_early || 0)} · 请假 ${studentLeave}</small>
                    </li>
                `;
            }).join('')
            : '<li class="is-empty">暂无需要展开跟进的学生记录</li>';
        const sessionList = abnormalSessions.length
            ? abnormalSessions.map((item) => `
                <li>
                    <span>${escapeHtml(item.label || '未标周次')}${item.checkin_time ? ` · ${escapeHtml(item.checkin_time)}` : ''}</span>
                    <strong>${Number(item.abnormal || 0)} 条</strong>
                    <small>出勤率 ${formatPercent(item.rate)} · ${Number(item.total || 0)} 人次</small>
                </li>
            `).join('')
            : '<li class="is-empty">近期课次暂无异常记录</li>';

        smartAttendanceAbnormalPopover.innerHTML = `
            <div class="smart-attendance-detail-head">
                <div>
                    <span>异常记录</span>
                    <strong>${Number(summary.abnormal || 0)} 条</strong>
                </div>
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass smart-attendance-detail-close" data-smart-attendance-abnormal-close aria-label="关闭">×</button>
            </div>
            <div class="smart-attendance-detail-stats">${statusCards}</div>
            <div class="smart-attendance-detail-grid">
                <section>
                    <h5>${isTeacher ? '重点学生' : '我的异常'}</h5>
                    <ul>${studentList}</ul>
                </section>
                <section>
                    <h5>异常课次</h5>
                    <ul>${sessionList}</ul>
                </section>
            </div>
        `;
        openAttendanceAbnormalPopover(trigger);
    };

    const renderAttendanceAnalytics = (payload = {}) => {
        latestAttendancePayload = payload;
        closeAttendanceAbnormalPopover();
        const summary = payload.summary || {};
        const personal = payload.personal || null;
        const students = Array.isArray(payload.students) ? payload.students : [];
        const isTeacher = isTeacherAttendanceView();
        const rows = isTeacher ? students : (personal ? [personal] : []);
        if (!summary.has_data) {
            renderAttendanceEmpty(payload.message || '当前课堂还没有可统计的智慧课堂点名记录。');
            return;
        }
        if (smartAttendancePanel) smartAttendancePanel.hidden = false;
        setAttendanceExportReady(isTeacher);
        if (smartAttendanceMessage) {
            const latest = summary.latest_synced_at ? `最近同步 ${summary.latest_synced_at}` : '已读取本地同步记录';
            smartAttendanceMessage.textContent = `${summary.course_name || '本课程'} · ${latest}`;
        }
        if (smartAttendanceMetrics) {
            const leaveCount = Number(summary.sick_leave || 0) + Number(summary.personal_leave || 0);
            smartAttendanceMetrics.innerHTML = isTeacher
                ? [
                    renderMetricCard('全班出勤率', formatPercent(summary.attendance_rate), attendanceDetail, attendanceTone),
                    renderMetricCard('点名覆盖', formatPercent(summary.coverage_rate), `${summary.synced_session_count || 0}/${summary.total_session_count || 0} 次课`, summary.coverage_rate >= 85 ? 'success' : 'warning'),
                    renderMetricCard('异常记录', String(summary.abnormal || 0), `缺勤 ${summary.absent || 0} · 迟到/请假 ${Number(summary.late_or_early || 0) + leaveCount}`, summary.abnormal ? 'warning' : 'success', { action: true }),
                ].join('')
                : [
                    renderMetricCard('我的出勤率', formatPercent(summary.attendance_rate), attendanceDetail, attendanceTone),
                    renderMetricCard('本人记录', `${summary.total || 0} 次`, `已同步课次 ${summary.synced_session_count || 0} 次`, summary.total ? 'success' : 'warning'),
                    renderMetricCard('异常记录', String(summary.abnormal || 0), `缺勤 ${summary.absent || 0} · 迟到/请假 ${Number(summary.late_or_early || 0) + leaveCount}`, summary.abnormal ? 'warning' : 'success', { action: true }),
                    personal ? renderMetricCard('最近状态', personal.latest_status_label || '暂无记录', personal.latest_checkin_time ? `最近 ${personal.latest_checkin_time}` : '等待点名同步', riskTone(personal.risk_level)) : '',
                ].join('');
        }
        const weekly = Array.isArray(payload.weekly_trend) ? payload.weekly_trend : [];
        if (smartAttendanceWeekChart) {
            smartAttendanceWeekChart.innerHTML = isTeacher
                ? renderAttendanceLineChart(weekly)
                : renderPersonalSessionAttendance(Array.isArray(payload.personal_sessions) ? payload.personal_sessions : []);
        }
        let comparisons = Array.isArray(payload.course_comparisons) ? payload.course_comparisons : [];
        if (!isTeacher && personal && Array.isArray(personal.course_comparisons)) {
            comparisons = personal.course_comparisons;
        }
        if (smartAttendanceCourseChart) {
            smartAttendanceCourseChart.innerHTML = renderAttendanceBars(comparisons.slice(0, 6).map((item) => ({
                ...item,
                label: `${item.is_current ? '当前' : ''}${item.course_name || '课程'}${item.class_name ? ` · ${item.class_name}` : ''}`,
            })), {
                toneBuilder: comparisonTone,
                noteBuilder: (item) => {
                    if (item.is_current) return `${formatPercent(item.rate)}`;
                    const delta = Number(item.delta_from_current || 0);
                    return item.delta_from_current === undefined
                        ? `${formatPercent(item.rate)}`
                        : `${formatPercent(item.rate)} (${delta >= 0 ? '+' : ''}${delta.toFixed(1)})`;
                },
            });
        }
        const insights = Array.isArray(payload.insights) ? payload.insights : [];
        if (smartAttendanceInsights) {
            smartAttendanceInsights.innerHTML = insights.length
                ? insights.map((item) => `
                    <article class="smart-attendance-insight is-${escapeHtml(item.tone || 'neutral')}">
                        <strong>${escapeHtml(item.title || '出勤提醒')}</strong>
                        <span>${escapeHtml(item.text || '')}</span>
                    </article>
                `).join('')
                : '';
        }
        scheduleAttendanceAdviceRefresh(payload.ai_advice || {});
        if (smartAttendanceTableNote) {
            smartAttendanceTableNote.textContent = isTeacher
                ? `共 ${rows.length} 名学生，按风险优先排序`
                : '仅显示你的个人出勤和异常记录';
        }
        if (smartAttendanceRows) {
            if (!rows.length) {
                smartAttendanceRows.innerHTML = `<tr><td colspan="7" class="is-empty">${isTeacher ? '暂无学生出勤明细。' : '暂无你的个人出勤明细。'}</td></tr>`;
                return;
            }
            smartAttendanceRows.innerHTML = rows.slice(0, isTeacher ? 80 : 1).map((student) => {
                const leaveCount = Number(student.sick_leave || 0) + Number(student.personal_leave || 0);
                const studentName = `${student.student_name || '-'}${student.student_number ? ` · ${student.student_number}` : ''}`;
                return `
                    <tr>
                        <td>${escapeHtml(studentName)}</td>
                        <td><strong>${formatPercent(student.attendance_rate)}</strong></td>
                        <td>${Number(student.checked || 0)}/${Number(student.total || 0)}</td>
                        <td>${Number(student.absent || 0)}</td>
                        <td>${Number(student.late_or_early || 0)}</td>
                        <td>${leaveCount}</td>
                        <td><span class="smart-attendance-risk is-${escapeHtml(riskTone(student.risk_level))}">${escapeHtml(riskLabel(student.risk_level))}</span></td>
                    </tr>
                `;
            }).join('');
        }
    };

    const loadAttendanceAnalytics = async ({ force = false, sync = false, adviceRefresh = false } = {}) => {
        if (!smartAttendancePanel || attendanceLoading) return;
        if (attendanceLoaded && !force && !sync) return;
        const quiet = Boolean(adviceRefresh);
        attendanceLoading = true;
        if (!quiet && smartAttendanceMessage) smartAttendanceMessage.textContent = sync ? '正在顺序同步智慧课堂点名记录...' : '正在读取智慧课堂出勤统计...';
        if (smartAttendanceSyncBtn && !quiet) {
            smartAttendanceSyncBtn.disabled = true;
            smartAttendanceSyncBtn.dataset.originalText = smartAttendanceSyncBtn.dataset.originalText || smartAttendanceSyncBtn.textContent;
            smartAttendanceSyncBtn.textContent = sync ? '同步中' : '读取中';
        }
        try {
            if (sync) {
                const syncResult = await apiFetch('/api/manage/system/smart-classroom-sync', { method: 'POST', silent: true });
                showToast(syncResult.message || '智慧课堂点名同步完成。', syncResult.status === 'failed' ? 'warning' : 'success');
                document.dispatchEvent(new CustomEvent('classroom:attendance-changed'));
            }
            const result = await apiFetch(`/api/classrooms/${window.APP_CONFIG.classOfferingId}/smart-attendance/analytics`, { silent: true });
            renderAttendanceAnalytics(result);
            attendanceLoaded = true;
        } catch (error) {
            if (!quiet) {
                renderAttendanceEmpty(error.message || '读取智慧课堂出勤统计失败。');
                if (isTeacherAttendanceView()) showToast(error.message || '读取智慧课堂出勤统计失败。', 'error');
            }
        } finally {
            attendanceLoading = false;
            if (smartAttendanceSyncBtn && !quiet) {
                smartAttendanceSyncBtn.disabled = false;
                smartAttendanceSyncBtn.textContent = smartAttendanceSyncBtn.dataset.originalText || '同步点名';
            }
        }
    };

    const resetPopover = (_reason, current) => {
        if (popoverLayer !== current) return;
        popover.classList.remove('popover-open');
        popover.setAttribute('aria-hidden', 'true');
        triggerButtons.forEach((button) => button.setAttribute('aria-expanded', 'false'));
        closeAttendanceAbnormalPopover();
        popoverLayer = null;
    };

    const openPopover = (targetName = 'stats', triggerButton = null) => {
        const activePanel = selectPanel(targetName);
        // The original business nodes remain intact. Portal explicitly so the
        // raised boundary samples the page outside the navbar/content glass.
        layers.getPortalHost().append(popover);
        popover.setAttribute('aria-hidden', 'false');
        triggerButtons.forEach((button) => {
            const isActiveTrigger = button.dataset.coursePopoverTarget === activePanel && button === triggerButton;
            button.setAttribute('aria-expanded', String(isActiveTrigger));
        });
        if (triggerButton) {
            if (titleEl) {
                titleEl.textContent = triggerButton.dataset.popoverTitle || titleEl.textContent;
            }
            if (kickerEl) {
                kickerEl.textContent = triggerButton.dataset.popoverKicker || kickerEl.textContent;
            }
        }
        popover.classList.add('popover-open');
        popoverLayer = layers.open(popover, {
            type: 'modal', surface: popoverCard, trigger: triggerButton,
            parentLayer: null, initialFocus: closeBtn || popoverCard,
            returnFocus: () => triggerButton?.closest('[hidden]')
                ? document.getElementById('classroom-more-menu--lq-trigger')
                : triggerButton,
            onCloseRequested: () => popover.classList.remove('popover-open'),
            onClose: resetPopover, onDestroy: resetPopover,
        });
        if (activePanel === 'stats') {
            loadAttendanceAnalytics();
        }
    };

    const closePopover = () => {
        if (popoverLayer) void layers.close(popoverLayer, 'button');
    };

    triggerButtons.forEach((button) => {
        button.addEventListener('click', (event) => {
            event.stopPropagation();
            openPopover(button.dataset.coursePopoverTarget || 'stats', event.currentTarget);
        });
    });

    closeBtn?.addEventListener('click', closePopover);
    smartAttendanceSyncBtn?.addEventListener('click', () => loadAttendanceAnalytics({ force: true, sync: true }));
    smartAttendanceMetrics?.addEventListener('click', (event) => {
        const trigger = event.target.closest('[data-smart-attendance-abnormal-trigger]');
        if (!trigger || !latestAttendancePayload) return;
        if (smartAttendanceAbnormalPopover && !smartAttendanceAbnormalPopover.hidden) {
            closeAttendanceAbnormalPopover();
            return;
        }
        renderAttendanceAbnormalPopover(latestAttendancePayload, trigger);
    });
    smartAttendanceMetrics?.addEventListener('keydown', (event) => {
        if (!['Enter', ' '].includes(event.key)) return;
        const trigger = event.target.closest('[data-smart-attendance-abnormal-trigger]');
        if (!trigger || !latestAttendancePayload) return;
        event.preventDefault();
        renderAttendanceAbnormalPopover(latestAttendancePayload, trigger);
    });
    smartAttendanceAbnormalPopover?.addEventListener('click', (event) => {
        if (event.target.closest('[data-smart-attendance-abnormal-close]')) {
            closeAttendanceAbnormalPopover();
        }
    });
    smartAttendanceExportButtons.forEach((button) => {
        button.addEventListener('click', () => downloadAttendanceExport(button.dataset.smartAttendanceExport || 'xlsx'));
    });
}

function initWorkspaceNav() {
    const navLinks = Array.from(document.querySelectorAll('[data-workspace-nav]'));
    if (!navLinks.length) return;

    const prefersReducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const resolveBehavior = (behavior) => (prefersReducedMotion ? 'auto' : behavior);
    const navItems = navLinks
        .map((link) => {
            const href = link.getAttribute('href') || '';
            const targetId = href.startsWith('#') ? href.slice(1) : '';
            const section = targetId ? document.getElementById(targetId) : null;
            return section ? { link, targetId, section } : null;
        })
        .filter(Boolean);

    if (!navItems.length) return;

    const spotlightDurationMs = prefersReducedMotion ? 720 : 1900;
    const manualNavigationGuardMs = prefersReducedMotion ? 180 : 960;
    const spotlightTimers = new WeakMap();
    let activeTargetId = '';
    let viewportSyncFrame = 0;
    let manualSyncTimer = 0;
    let manualNavigationUntil = 0;

    const setActiveLink = (targetId) => {
        activeTargetId = targetId || activeTargetId;
        navItems.forEach((item) => {
            const isActive = item.targetId === targetId;
            item.link.classList.toggle('is-active', isActive);
            if (isActive) {
                item.link.setAttribute('aria-current', 'location');
            } else {
                item.link.removeAttribute('aria-current');
            }
        });
    };

    const spotlightSection = (section) => {
        if (!section) return;

        const existingTimer = spotlightTimers.get(section);
        if (existingTimer) {
            window.clearTimeout(existingTimer);
        }

        section.classList.remove('is-nav-spotlight');
        void section.offsetWidth;
        section.classList.add('is-nav-spotlight');

        const timer = window.setTimeout(() => {
            section.classList.remove('is-nav-spotlight');
            spotlightTimers.delete(section);
        }, spotlightDurationMs);
        spotlightTimers.set(section, timer);
    };

    const getScrollTopForSection = (section) => {
        const rect = section.getBoundingClientRect();
        const scrollMarginTop = Number.parseFloat(window.getComputedStyle(section).scrollMarginTop) || 0;
        return Math.max(window.scrollY + rect.top - scrollMarginTop, 0);
    };

    const focusSection = (targetId, options = {}) => {
        const item = navItems.find((candidate) => candidate.targetId === targetId);
        if (!item) return;

        manualNavigationUntil = Date.now() + manualNavigationGuardMs;
        setActiveLink(item.targetId);

        const nextTop = getScrollTopForSection(item.section);
        const currentTop = window.scrollY || window.pageYOffset || 0;
        if (Math.abs(nextTop - currentTop) > 4) {
            window.scrollTo({
                top: nextTop,
                behavior: resolveBehavior(options.behavior || 'smooth'),
            });
        }

        spotlightSection(item.section);

        if (options.updateHash !== false && window.history && typeof window.history.replaceState === 'function') {
            const nextHash = `#${item.targetId}`;
            if (window.location.hash !== nextHash) {
                window.history.replaceState(null, '', nextHash);
            }
        }

        window.clearTimeout(manualSyncTimer);
        manualSyncTimer = window.setTimeout(() => {
            manualSyncTimer = 0;
            if (Date.now() >= manualNavigationUntil) {
                syncActiveLinkFromViewport();
            }
        }, manualNavigationGuardMs + 40);
    };

    const syncActiveLinkFromViewport = () => {
        if (Date.now() < manualNavigationUntil) return;

        const viewportAnchor = Math.min(window.innerHeight * 0.28, 220);
        let bestItem = navItems[0];
        let bestScore = Number.POSITIVE_INFINITY;

        navItems.forEach((item) => {
            const rect = item.section.getBoundingClientRect();
            const anchorInsideSection = rect.top <= viewportAnchor && rect.bottom >= viewportAnchor;
            const score = anchorInsideSection
                ? Math.abs(rect.top - viewportAnchor) - 10000
                : Math.abs(rect.top - viewportAnchor);

            if (score < bestScore) {
                bestScore = score;
                bestItem = item;
            }
        });

        if (bestItem && bestItem.targetId !== activeTargetId) {
            setActiveLink(bestItem.targetId);
        }
    };

    const scheduleViewportSync = () => {
        if (viewportSyncFrame) return;
        viewportSyncFrame = window.requestAnimationFrame(() => {
            viewportSyncFrame = 0;
            syncActiveLinkFromViewport();
        });
    };

    navItems.forEach((item) => {
        item.link.addEventListener('click', (event) => {
            event.preventDefault();
            focusSection(item.targetId, {
                behavior: 'smooth',
                updateHash: true,
            });
        });
    });

    window.addEventListener('scroll', scheduleViewportSync, { passive: true });
    window.addEventListener('resize', scheduleViewportSync);

    const initialHash = String(window.location.hash || '').replace(/^#/, '').trim();
    if (initialHash && navItems.some((item) => item.targetId === initialHash)) {
        window.requestAnimationFrame(() => {
            focusSection(initialHash, {
                behavior: 'auto',
                updateHash: false,
            });
        });
        return;
    }

    syncActiveLinkFromViewport();
}

/** A material list may take focus only after its own workspace exit completes. */
export function createClassroomMaterialHandoff(eventTarget, view) {
    const supersedingEvents = ['classroom:workspace-panel', 'classroom:select-session', 'classroom:session-selected', 'classroom:workspace-surface-visible'];
    let generation = 0;
    let frame = 0;
    let closedListener = null;
    let ownCloseRequest = null;
    let listening = false;
    const cancel = () => {
        generation += 1;
        if (closedListener) eventTarget.removeEventListener('classroom:workspace-closed', closedListener);
        closedListener = null;
        if (frame) view.cancelAnimationFrame(frame);
        frame = 0;
        if (listening) {
            supersedingEvents.forEach(name => eventTarget.removeEventListener(name, supersede));
            eventTarget.removeEventListener('click', onClick, true);
            view.removeEventListener('pagehide', cancel);
            listening = false;
        }
    };
    const supersede = event => { if (event !== ownCloseRequest) cancel(); };
    const onClick = event => {
        if (event.target?.closest?.('[data-cw-open], [data-cw-history], [data-cw-task-collection], [data-cw-session-order], [data-session-order], [data-cw-external-modal]')) cancel();
    };
    const open = (showList, waitForWorkspace = true) => {
        cancel();
        if (!waitForWorkspace) { showList(); return; }
        const epoch = generation;
        listening = true;
        supersedingEvents.forEach(name => eventTarget.addEventListener(name, supersede));
        eventTarget.addEventListener('click', onClick, true);
        view.addEventListener('pagehide', cancel);
        closedListener = () => {
            eventTarget.removeEventListener('classroom:workspace-closed', closedListener);
            closedListener = null;
            frame = view.requestAnimationFrame(() => {
                frame = 0;
                if (epoch !== generation) return;
                cancel();
                showList();
            });
        };
        eventTarget.addEventListener('classroom:workspace-closed', closedListener);
        ownCloseRequest = new CustomEvent('classroom:workspace-panel', { detail: { panel: null, handoff: true } });
        eventTarget.dispatchEvent(ownCloseRequest);
        ownCloseRequest = null;
    };
    return { open, cancel };
}

function initTeachingTimeline() {
    const compactWorkspace = document.body.classList.contains('classroom-workspace-v2');
    const widget = document.getElementById('teaching-plan-widget');
    const stageEl = document.getElementById('teachingTimelineStage');
    const scrollEl = document.getElementById('teachingTimelineScroll');
    const prevTimelineBtn = document.getElementById('teachingTimelinePrevBtn');
    const nextTimelineBtn = document.getElementById('teachingTimelineNextBtn');
    const teachingPlan = window.APP_CONFIG?.teachingPlan || {};
    const lessonSessions = Array.isArray(teachingPlan.sessions) ? teachingPlan.sessions : [];
    const sessions = Array.isArray(teachingPlan.timeline_entries)
        ? teachingPlan.timeline_entries
        : lessonSessions;
    if (!widget || !scrollEl || !sessions.length) return;
    const materialHandoff = createClassroomMaterialHandoff(document, window);

    if (!Array.isArray(teachingPlan.timeline_entries)) {
        teachingPlan.timeline_entries = sessions;
    }
    if (!Array.isArray(teachingPlan.sessions)) {
        teachingPlan.sessions = sessions.filter((session) => !session?.is_home_entry);
    }

    const userInfo = window.APP_CONFIG?.userInfo || {};
    const isTeacher = String(userInfo.role || '').trim() === 'teacher';
    const detailCard = document.getElementById('teachingTimelineDetail');
    const detailKicker = document.getElementById('teachingTimelineDetailKicker');
    const detailTitle = document.getElementById('teachingTimelineDetailTitle');
    const detailStatus = document.getElementById('teachingTimelineDetailStatus');
    const detailSummary = document.getElementById('teachingTimelineDetailSummary');
    const detailMeta = document.getElementById('teachingTimelineDetailMeta');
    const selectHomeMaterialBtn = document.getElementById('teachingTimelineSelectHomeMaterialBtn');
    const selectMaterialBtn = document.getElementById('teachingTimelineSelectMaterialBtn');
    const aiMaterialBtn = document.getElementById('teachingTimelineAiMaterialBtn');
    const lessonDocRewriteBtn = document.getElementById('teachingTimelineLessonDocRewriteBtn');
    const lessonDocNextBtn = document.getElementById('teachingTimelineLessonDocNextBtn');
    const sessionModal = document.getElementById('teachingSessionModal');
    const sessionModalCloseBtn = document.getElementById('teachingSessionModalClose');
    const sessionModalKicker = document.getElementById('teachingSessionModalKicker');
    const sessionModalTitle = document.getElementById('teachingSessionModalTitle');
    const sessionModalMeta = document.getElementById('teachingSessionModalMeta');
    const sessionModalSummary = document.getElementById('teachingSessionModalSummary');
    const sessionModalActions = document.getElementById('teachingSessionModalActions');
    const detailActions = document.getElementById('teachingTimelineDetailActions');
    const sessionModalOpenHomeBtn = document.getElementById('teachingSessionOpenHomeBtn');
    const sessionModalOpenMaterialBtn = document.getElementById('teachingSessionOpenMaterialBtn');
    const sessionMaterialLabel = sessionModalOpenMaterialBtn?.querySelector(':scope > span:last-child');
    const sessionModalKnowledgeTreeBtn = document.getElementById('teachingSessionKnowledgeTreeBtn');
    const sessionKnowledgeStatus = document.getElementById('cw-session-knowledge-status');
    const sessionModalAutoAttendanceBtn = document.getElementById('teachingSessionAutoAttendanceBtn');
    const sessionButtons = Array.from(scrollEl.querySelectorAll('[data-session-order]'));
    const sessionMap = new Map(
        sessions.map((session) => [String(session.order_index), session]),
    );
    const buttonMap = new Map(
        sessionButtons.map((button) => [String(button.getAttribute('data-session-order') || ''), button]),
    );
    const detailSummaryCache = new Map();

    const prefersReducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const resolveBehavior = (behavior) => (prefersReducedMotion ? 'auto' : behavior);
    const explicitSession = resolveClassroomSessionLink(window.location.search, sessions);
    const attendanceLink = resolveAttendanceLink(window.location.search);
    const initialSearch = new URLSearchParams(window.location.search);
    const isTeacherAppealLink = isTeacher && (
        (attendanceLink.kind === 'valid' && Boolean(attendanceLink.appeal_id))
        || (initialSearch.get('attendance_dashboard') === '1' && Boolean(initialSearch.get('smart_appeal_id') || initialSearch.get('appeal_id')))
        || initialSearch.get('attendance_appeals') === '1'
    );
    let attendanceIntentDelivered = false, attendanceOpening = false;
    let selectedOrder = explicitSession.kind === 'invalid' ? '' : String(
        explicitSession.session?.order_index ??
        (sessions.some(session => String(session.order_index) === String(window.APP_CONFIG?.workspaceSelectedOrder)) ? window.APP_CONFIG.workspaceSelectedOrder : null)
        ?? sessions.find((session) => session.is_anchor)?.order_index
        ?? sessions[0]?.order_index
        ?? '',
    );

    let pointerId = null;
    let startX = 0;
    let startScrollLeft = 0;
    let lastPointerTime = 0;
    let scrollVelocity = 0;
    let dragDistance = 0;
    let dragTargetScrollLeft = 0;
    let lastDragTargetScrollLeft = 0;
    let snapTimer = 0;
    let motionFrame = 0;
    let motionMode = 'idle';
    let suppressSnapUntil = 0;
    let ignoreClickUntil = 0;
    let tapCandidateButton = null;
    let projectionFrame = 0;
    let cardMotionFrame = 0;
    let detailTransitionTimer = 0;
    let sessionMaterialAssistant = null;
    let activeModalSession = null;
    const locate = document.getElementById('ce-locate');
    const locatorStatus = document.getElementById('ce-state');
    const actions = document.getElementById('ce-actions');
    const operation = document.getElementById('ce-action');
    const secret = document.getElementById('ce-password');
    const inquire = document.getElementById('ce-inquire');
    const submit = document.getElementById('ce-submit') || locate;
    const recording = actions?.querySelector('.ce-recording');
    const archive = document.getElementById('ce-archive');
    const archiveToggle = recording?.querySelector('[data-ce-lesson="archive"]');
    let locatorJob, receipt, clearState, lastMark, markExpiry, archiveExpiry, archiveJob, archiveRef;
    function trackMark(value) {
        clearTimeout(markExpiry);
        lastMark = value;
        if (value) markExpiry = setTimeout(() => { lastMark = null; readyLocator(); }, 60000);
    }
    function closeArchive() {
        clearTimeout(archiveExpiry);
        archiveJob?.abort();
        archiveJob = archiveRef = null;
        if (archive) {
            archive.hidden = true;
            archive.replaceChildren();
            archive.removeAttribute('data-private-classroom-archive');
            archiveToggle.setAttribute('aria-expanded','false');
        }
    }
    if (archive) document.addEventListener('visibilitychange', () => {
        if (document.hidden) closeArchive();
    });
    async function loadArchive(bridge, intent, detail={}, after=0) {
        if (!archive || document.hidden || archiveJob || actions.hidden) return;
        const job = archiveJob = new AbortController();
        const started = performance.now();
        archiveRef = intent;
        archive.setAttribute('data-private-classroom-archive','');
        archive.hidden = false;
        archiveToggle.setAttribute('aria-expanded','true');
        archive.setAttribute('aria-busy','true');
        archive.replaceChildren();
        locatorMessage('正在核对封存版本…');
        const button = (label, callback, parent=archive) => {
            const el = archiveToggle.cloneNode(false);
            el.removeAttribute('aria-controls');
            el.removeAttribute('aria-expanded');
            el.removeAttribute('data-ce-lesson');
            el.disabled = false;
            el.textContent = label;
            el.addEventListener('click', e => {
                if (e.isTrusted && !locatorJob && archiveRef === intent) callback(e);
            });
            parent.append(el);
        };
        const clock = ms => new Date(ms).toISOString().slice(11,19);
        try {
            const data = await bridge.readArchive({intent,...detail,after},job.signal);
            if (job.signal.aborted || document.hidden || actions.hidden) return;
            const ttl = data.remaining * 1000 - (performance.now()-started);
            if (!(ttl>0)) throw new Error('expired');
            clearTimeout(archiveExpiry);
            archiveExpiry = setTimeout(() => {
                closeArchive();
                locatorMessage('查看已到期，重新打开需确认。');
            },ttl);
            button(detail.rec ? '返回目录' : '收起', () => {
                if (detail.rec) void loadArchive(bridge,intent);
                else { closeArchive(); archiveToggle.focus(); locatorMessage(''); }
            });
            if (!detail.rec) {
                for (const row of data.items) {
                    const label = new Date(row.sealed*1000).toLocaleString('zh-CN',{hour12:false})+
                        ' · 版本 '+row.rev+' · '+row.total+' 段'+(row.agent_ok?' · AI 已授权':'');
                    button(label,()=>loadArchive(bridge,intent,{rec:row.recording_id,rev:row.rev}));
                }
                locatorMessage(data.items.length ? '本课定稿 · 选择记录查看原文' : '本课暂无已封存实录。');
            } else {
                if (data.agent_ok && window.AI_WORKSPACE_WIDGET_CONFIG?.taskCenterEnabled) {
                    button('用 Agent 复盘', async () => {
                        if (!window.buildAIWorkspacePageContext || document.getElementById('ai-chat-fab')?.disabled) {
                            locatorMessage('AI 助手还未就绪，请稍后重试。');
                            return;
                        }
                        // Remove the transcript before the assistant samples any page context.
                        closeArchive();
                        await closeSessionModal();
                        if (!document.hidden) window.dispatchEvent(new CustomEvent('lanshare:agent-handoff', {
                            detail: { recording: { id: detail.rec, rev: detail.rev } }
                        }));
                    });
                }
                for (const item of data.segments) {
                    const row = document.createElement('article');
                    const body = document.createElement('p');
                    body.textContent = item.body;
                    button('回听 '+clock(item.start_ms)+' – '+clock(item.end_ms)+(item.uncertain?' · 来源待核':''),
                        event => sendLocator(event,'review',{...detail,seq:item.seq}),row);
                    row.append(body);
                    archive.append(row);
                }
                locatorMessage('版本 '+detail.rev+' · 共 '+data.total+' 段 · 回听需本机原声');
            }
            const step = detail.rec ? 10 : 1;
            if (after) button('上一页',()=>loadArchive(bridge,intent,detail,after-step));
            if (detail.rec ? after+step<data.total : data.more)
                button('下一页',()=>loadArchive(bridge,intent,detail,after+step));
            archive.scrollTop = 0;
            archive.querySelector('button')?.focus({preventScroll:true});
        } catch (error) {
            if (!job.signal.aborted) { closeArchive(); locatorMessage(bridge.lessonError(error)); }
        } finally {
            if (archiveJob === job) archiveJob = null;
            if (!archiveJob) archive.removeAttribute('aria-busy');
        }
    }
    const locatorMessage = (message, offerInstall = false) => {
        clearTimeout(clearState);
        locatorStatus.hidden = !message;
        locatorStatus.textContent = message;
        const store = offerInstall && document.getElementById('ce-store');
        if (store) locatorStatus.append(' ', store.content.cloneNode(true));
        if (message) clearState = setTimeout(() => {
            locatorStatus.hidden = true;
            locatorStatus.textContent = '';
        }, 60000);
    };
    function readyLocator() {
        const login = operation?.value === 'login';
        if (actions) {
            operation.disabled = Boolean(locatorJob || receipt);
            if (recording) {
                recording.hidden = login || Boolean(receipt);
                for (const button of recording.querySelectorAll('button')) {
                    button.disabled = Boolean(locatorJob || (lastMark && button.dataset.ceLesson === 'bookmark'));
                    if (button.dataset.ceLesson === 'check') button.hidden = !lastMark;
                }
            }
            secret.closest('label').hidden = !login || Boolean(receipt);
            secret.disabled = Boolean(locatorJob);
            inquire.hidden = !receipt || Boolean(locatorJob);
        }
        operation?.setAttribute('aria-busy', String(Boolean(locatorJob)));
        submit.querySelector('.lq-btn__label').textContent = locatorJob ? '取消' : receipt ? '撤销待办'
            : !actions ? '课声定位' : login ? '授权本机' : operation.value === 'locate' ? '在课声打开' : operation.selectedOptions[0].textContent;
    }
    function resetLocator() {
        if (!locate) return;
        locatorJob?.abort();
        locatorJob = receipt = null;
        trackMark(null);
        closeArchive();
        if (actions) {
            actions.hidden = true;
            operation.value = 'locate';
            secret.value = '';
            locate.setAttribute('aria-expanded','false');
            locate.querySelector('.lq-btn__label').textContent = '课声';
        }
        readyLocator();
        locatorMessage('');
    }
    async function sendLocator(event, recordingAction=null, segment=null) {
        if (!event.isTrusted || !activeModalSession || locate.hidden || actions?.hidden) return;
        if (locatorJob) {
            locatorJob.abort();
            closeArchive();
            locatorMessage('正在断开，请核对已提交的操作。');
            return;
        }
        const lesson = Number(activeModalSession.id);
        const offering = Number(window.APP_CONFIG.classOfferingId);
        if (resolveClassroomSessionLink('?session_id=' + lesson, sessions).session !== activeModalSession ||
            resolveClassroomSessionLink(location.search, sessions).kind === 'invalid') {
            locatorMessage('课次不明确，请从课堂重新选择。');
            return;
        }
        const action = recordingAction || operation?.value || 'locate';
        if (!recordingAction) closeArchive();
        if (action === 'login' && !receipt && !secret.value) {
            locatorMessage('请先输入平台密码。');
            secret.focus();
            return;
        }
        const job = locatorJob = new AbortController();
        const prior = receipt;
        const lookup = event.currentTarget === inquire;
        readyLocator();
        locatorMessage(prior ? '正在核对回执…' : '正在检查课声扩展…');
        const report = (msg, install) => { if (job === locatorJob && !job.signal.aborted) locatorMessage(msg, install); };
        const remember = ref => { if (job === locatorJob) receipt = ref; };
        try {
            const bridge = await import('./classecho_companion.js');
            if (job.signal.aborted) return;
            if (prior) await bridge.lookupAction(prior, !lookup, job.signal, report, remember);
            else await bridge.locateLesson({offering, lesson}, job.signal, report, action, secret, remember,
                recordingAction ? {
                    previous:lastMark, segment,
                    track:value=>{ if (job === locatorJob) trackMark(value); },
                    uncertain:()=>action === 'bookmark' && Boolean(lastMark),
                    open:intent=>job === locatorJob && loadArchive(bridge,intent)
                } : null);
        } catch {
            report('连接中断，请重试。');
        } finally {
            if (locatorJob === job) {
                if (secret) secret.value = '';
                locatorJob = null;
                readyLocator();
                if (job.signal.aborted) locatorMessage(receipt || lastMark ? '已断开，请查询处理结果。' : '已取消。');
            }
        }
    }
    if (locate) {
        window.addEventListener('pagehide', resetLocator);
        document.addEventListener('classroom:detail-dismiss', resetLocator);
        document.addEventListener('classroom:session-selected', resetLocator);
        if (actions) {
            locate.addEventListener('click', () => {
                if (!actions.hidden) {
                    if (locatorJob) { submit.focus(); return; }
                    if (!receipt && !lastMark) { resetLocator(); return; }
                    // Soft close keeps unresolved receipts in this lesson only.
                    closeArchive();
                    actions.hidden = true;
                    secret.value = '';
                    locate.setAttribute('aria-expanded', 'false');
                    return;
                }
                actions.hidden = false;
                locate.setAttribute('aria-expanded','true');
                (receipt ? inquire : operation).focus();
            });
            operation.addEventListener('change', () => {
                closeArchive();
                secret.value = '';
                readyLocator();
                locatorMessage(({login:'公共机仅限本课，最长 4 小时，下课自动退出。密码只提交到平台。',logout:'退出课声设备，网页仍保持登录。',
                    end:'全班将离场。请先保存课堂实录并结束正在进行的传输。'})[operation.value] || '');
            });
            secret.addEventListener('keydown', event => {
                if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) {
                    event.preventDefault();
                    if (!locatorJob && event.isTrusted) void sendLocator(event);
                }
            });
        }
        recording?.addEventListener('click', event => {
            const button = event.target.closest('button[data-ce-lesson]');
            if (!event.isTrusted || !button || button.disabled || locatorJob || receipt) return;
            if (button === archiveToggle && !archive.hidden) { closeArchive(); locatorMessage(''); return; }
            closeArchive();
            void sendLocator(event, button.dataset.ceLesson);
        });
        submit.addEventListener('click',sendLocator);
        inquire?.addEventListener('click',sendLocator);
    }
    let sessionDetailLayer = null;
    let sessionOpenOrigin = null;
    let materialRequest = null;
    let materialChoices = null;
    let materialEpoch = 0;
    let railNavigation = null;

    const getSessionByOrder = (sessionOrder) => sessionMap.get(String(sessionOrder || '').trim());
    const getHomeMaterial = () => teachingPlan.home_material || null;
    const hasHomeMaterial = () => Boolean(getHomeMaterial()?.id && getHomeMaterial()?.viewer_url);
    const isHomeEntry = (session) => Boolean(session?.is_home_entry || session?.entry_type === 'home');
    const isAcademicExamEntry = (session) => Boolean(session?.is_academic_exam || session?.entry_type === 'academic_exam');
    const getRelatedInvigilations = (session) => {
        const direct = Array.isArray(session?.related_invigilations) ? session.related_invigilations : [];
        const nested = Array.isArray(session?.exam_item?.related_invigilations) ? session.exam_item.related_invigilations : [];
        return direct.length ? direct : nested;
    };
    const formatInvigilationBrief = (item = {}) => [
        item.invigilation_role || '监考',
        item.exam_time_text || '',
        item.location_full || item.location || item.location_short_name || '',
    ].filter(Boolean).join(' · ');
    const getSessionViewerUrl = (session) => String(
        isHomeEntry(session)
            ? session?.home_learning_material_viewer_url || session?.learning_material_viewer_url || ''
            : session?.learning_material_viewer_url || '',
    ).trim();
    const getSessionMaterialReady = (session) => {
        if (isAcademicExamEntry(session)) return false;
        return isHomeEntry(session)
            ? Boolean(session?.home_learning_material_id && session?.home_learning_material_viewer_url)
            : Boolean(session?.learning_material_id && session?.learning_material_viewer_url);
    };
    const publishSelectedSessionContext = (session) => {
        document.dispatchEvent(new CustomEvent("classroom:session-selected", { detail: session }));
        if (!session || isHomeEntry(session) || isAcademicExamEntry(session)) {
            window.LANSHARE_SELECTED_CLASSROOM_SESSION = null;
            return;
        }
        window.LANSHARE_SELECTED_CLASSROOM_SESSION = {
            id: session.id || null,
            orderIndex: session.order_index || null,
            title: session.detail_title || session.title || '',
            content: session.detail_content || session.detail_summary || session.content || '',
            sessionDate: session.session_date || '',
            sectionCount: session.section_count || session.slot_section_count || 1,
            learningMaterialId: session.learning_material_id || null,
            learningMaterialName: session.learning_material_name || '',
            learningMaterialPath: session.learning_material_path || '',
        };
    };
    // 课次生命周期：知识树进度显示在课次卡片与详情入口上（数字+符号+颜色）。
    const sessionHasBoundMaterial = (session) => Boolean(session?.learning_material_id || Number(session?.learning_material_count || 0) > 0);
    const paintKnowledgeIndicator = (indicator, progress, { entry = false } = {}) => {
        if (!indicator) return;
        const state = progress ? String(progress.lifecycle || 'not_started') : 'none';
        const percent = progress ? Math.max(0, Math.min(100, Number(progress.progress) || 0)) : 0;
        indicator.dataset.state = state;
        indicator.style.setProperty('--kp', `${percent}%`);
        const value = indicator.querySelector(entry ? '[data-role="knowledge-tree-entry-label"]' : '[data-role="session-knowledge-progress-value"]');
        if (value) value.textContent = progress ? (state === 'completed' ? '100%' : `${percent}%`) : (entry ? '未生成' : '');
        indicator.title = progress ? `本课知识点完成 ${percent}% · ${lifecycleLabel(state)}` : '';
        if (!entry) indicator.hidden = !progress;
    };
    const syncKnowledgeEntry = (session) => {
        const button = sessionModalKnowledgeTreeBtn;
        if (!button) return;
        const eligible = Boolean(session?.id) && !isHomeEntry(session) && !isAcademicExamEntry(session);
        const progress = session?.knowledge_progress || null;
        button.hidden = !eligible || (!isTeacher && !progress);
        const hasMaterial = sessionHasBoundMaterial(session);
        button.disabled = isTeacher ? !hasMaterial && !progress : !progress;
        button.title = isTeacher && !hasMaterial && !progress ? '请先为本课次绑定学习材料，再生成知识树' : '';
        if (sessionKnowledgeStatus) {
            sessionKnowledgeStatus.hidden = button.hidden;
            paintKnowledgeIndicator(sessionKnowledgeStatus, progress, { entry: true });
        }
    };
    const applyKnowledgeProgress = (sessionId, state) => {
        const session = sessions.find(item => Number(item.id) === Number(sessionId) && !isHomeEntry(item) && !isAcademicExamEntry(item));
        if (!session) return;
        session.knowledge_progress = state?.has_tree ? {
            progress: Number(state.progress) || 0,
            lifecycle: state.lifecycle || 'not_started',
            leaf_count: Number(state.leaf_count) || 0,
            completed_count: Number(state.completed_count) || 0,
        } : null;
        const card = buttonMap.get(String(session.order_index));
        paintKnowledgeIndicator(card?.querySelector('[data-role="session-knowledge-progress"]'), session.knowledge_progress);
        if (activeModalSession && Number(activeModalSession.id) === Number(session.id)) syncKnowledgeEntry(session);
    };
    const renderSessionModal = (session, options = {}) => {
        if (!sessionModal || !session) return;
        const isHome = isHomeEntry(session);
        const isExam = isAcademicExamEntry(session);
        resetLocator();
        const assistantButton = document.getElementById('ce-surface-open');
        if (assistantButton) {
            assistantButton.hidden = isHome || isExam || !(Number(session.id)>0) ||
                ['canceled','cancelled','suspended'].includes(session.schedule_status);
            assistantButton.dataset.lesson = String(session.id);
        }
        if (locate) locate.hidden = isHome || isExam || !(Number(session.id) > 0) ||
            ['canceled','cancelled','suspended'].includes(session.schedule_status) ||
            !/Windows/.test(navigator.userAgent) || !window.chrome || window.top !== window;
        activeModalSession = session;
        if (sessionModalKicker) sessionModalKicker.textContent = isExam ? '教务考试' : (session.session_number_label || (isHome ? '首页' : '课次'));
        if (sessionModalTitle) sessionModalTitle.textContent = session.detail_title || session.title || '';
        if (sessionModalMeta) sessionModalMeta.textContent = session.detail_meta || session.date_label || '';
        materialEpoch++; materialRequest?.abort(); materialRequest = null;
        const status = document.getElementById('cw-session-material-status');
        if (status) { status.hidden = true; status.textContent = ''; }
        const metadata = document.getElementById('cw-session-detail-meta');
        if (metadata) metadata.textContent = [session.detail_meta || session.date_label, session.detail_hint].filter(Boolean).join(' · ');
        if (sessionModalSummary) {
            const text = String(session.detail_content || session.detail_summary || '').trim();
            const empty = isExam ? '考试时间、地点和监考信息以教务系统同步结果为准。' : '本次课暂未填写详细说明。';
            if (window.MarkdownRuntime?.renderIntoElement) {
                window.MarkdownRuntime.renderIntoElement(sessionModalSummary, text, { emptyHtml: `<p>${empty}</p>`, fallbackMode: 'lines', silent: true });
            } else {
                sessionModalSummary.replaceChildren(...(text || empty).split(/\r?\n/).map(line => { const p = document.createElement('p'); p.textContent = line; return p; }));
            }
        }
        if (sessionModalActions) sessionModalActions.hidden = false;
        if (sessionModalOpenHomeBtn) {
            sessionModalOpenHomeBtn.hidden = isExam;
            sessionModalOpenHomeBtn.disabled = !hasHomeMaterial();
        }
        if (sessionModalOpenMaterialBtn) {
            sessionModalOpenMaterialBtn.hidden = isExam;
            sessionModalOpenMaterialBtn.disabled = isExam;
            sessionModalOpenMaterialBtn.removeAttribute('aria-busy');
            if (sessionMaterialLabel) sessionMaterialLabel.textContent = isHome ? '首页材料' : '学习材料';
        }
        syncKnowledgeEntry(session);
        if (sessionModalAutoAttendanceBtn) {
            const visible = !isHome && !isExam && Boolean(session?.id) && attendanceEntryState(session.id).visible;
            sessionModalAutoAttendanceBtn.hidden = !visible;
            sessionModalAutoAttendanceBtn.disabled = !visible;
            if (!isTeacher) void refreshAttendanceVisibility().catch(() => {});
        }
        if (compactWorkspace && !isExam) void prepareSessionMaterials(session, Boolean(options.resume));
    };
    const openSessionModal = (session, options = {}) => {
        sessionOpenOrigin = options.origin || sessionOpenOrigin || buttonMap.get(String(session?.order_index));
        if (!sessionModal || !session) return;
        renderSessionModal(session, options);
        if (compactWorkspace) {
            document.dispatchEvent(new CustomEvent('classroom:workspace-panel', { detail: { panel: 'session-detail', origin: options.origin || sessionOpenOrigin, resume: Boolean(options.resume) } }));
            return;
        }
        const layers = getLayerSystem(document);
        sessionModal.dataset.lqPresence = 'domain';
        sessionModal.classList.add('is-open');
        document.body.classList.add('has-teaching-session-modal');
        layers.getPortalHost({ trigger: sessionOpenOrigin }).appendChild(sessionModal);
        const finish = () => {
            sessionDetailLayer = null;
            sessionModal.classList.remove('is-open');
            resetLocator();
            document.body.classList.remove('has-teaching-session-modal');
            activeModalSession = null;
        };
        sessionDetailLayer = layers.open(sessionModal, {
            type: 'modal', surface: sessionModal.querySelector('.teaching-session-modal'),
            trigger: sessionOpenOrigin, initialFocus: sessionModalCloseBtn,
            onClose: finish, onDestroy: finish,
        });
    };
    document.addEventListener('classecho:leave-detail', event => {
        if (activeModalSession || sessionDetailLayer) event.detail.done = closeSessionModal();
    });
    const closeSessionModal = () => {
        if (!sessionModal) return;
        if (compactWorkspace) {
            document.dispatchEvent(new CustomEvent('classroom:workspace-panel', { detail: { back: true } }));
            activeModalSession = null;
            return;
        }
        return sessionDetailLayer ? getLayerSystem(document).close(sessionDetailLayer, 'programmatic') : Promise.resolve(false);
    };
    const getMaxScrollLeft = () => Math.max(0, scrollEl.scrollWidth - scrollEl.clientWidth);
    const clampScrollLeft = (value) => Math.max(0, Math.min(getMaxScrollLeft(), Number(value) || 0));
    const setTimelineScrollLeft = (value) => {
        scrollEl.scrollLeft = clampScrollLeft(value);
        scheduleProjectionSync();
        scheduleCardMotionSync();
    };
    const getSessionCenterScrollLeft = (sessionOrder) => {
        const button = buttonMap.get(String(sessionOrder || '').trim());
        if (!button) return scrollEl.scrollLeft;
        return clampScrollLeft(button.offsetLeft + (button.offsetWidth / 2) - (scrollEl.clientWidth / 2));
    };
    const getSelectedIndex = () => sessions.findIndex((session) => String(session.order_index) === selectedOrder);
    const stopTimelineMotion = () => {
        window.clearTimeout(snapTimer);
        snapTimer = 0;
        if (motionFrame) {
            window.cancelAnimationFrame(motionFrame);
            motionFrame = 0;
        }
        motionMode = 'idle';
        scrollEl.classList.remove('is-settling');
    };

    const updateSessionButtonMaterialState = (session) => {
        if (!session) return;
        const button = buttonMap.get(String(session.order_index));
        if (!button) return;
        const orderLabel = button.querySelector('.teaching-timeline-segment-order');
        const titleLabel = button.querySelector('.teaching-timeline-segment-title');
        const metaLabel = button.querySelector('.teaching-timeline-segment-meta');
        const indicator = button.querySelector('[data-role="session-material-indicator"]');
        const hasMaterial = getSessionMaterialReady(session);
        if (orderLabel) orderLabel.textContent = session.session_number_label || '';
        if (titleLabel) titleLabel.textContent = session.segment_title || session.detail_title || session.title || '';
        if (metaLabel) {
            metaLabel.dataset.weekdayLabel = session.timeline_weekday_label || '';
            metaLabel.dataset.relativeDateLabel = session.timeline_relative_date_label || '';
            const date = metaLabel.querySelector('[data-role="session-card-date"]');
            const slot = metaLabel.querySelector('[data-role="session-card-slot"]');
            if (date) date.textContent = isHomeEntry(session) ? '目录与简介' : session.month_day_label || session.date_label || '日期待定';
            if (slot) slot.textContent = isHomeEntry(session) ? '' : session.academic_section_text ? `第 ${session.academic_section_text} 节` : session.weekday_label || '';
        }
        if (indicator) {
            indicator.textContent = isHomeEntry(session) ? '首页文档' : '学习文档';
            indicator.hidden = !hasMaterial;
        }
        button.dataset.hasMaterial = hasMaterial ? 'true' : 'false';
    };

    const syncProjection = () => {
        if (compactWorkspace) return;
        if (!stageEl || !detailCard) return;
        const activeButton = buttonMap.get(selectedOrder);
        if (!activeButton) return;

        const stageRect = stageEl.getBoundingClientRect();
        const buttonRect = activeButton.getBoundingClientRect();
        const detailRect = detailCard.getBoundingClientRect();
        const beamLeft = Math.max(
            28,
            Math.min(stageRect.width - 28, buttonRect.left - stageRect.left + (buttonRect.width / 2)),
        );
        const beamTop = Math.max(0, buttonRect.bottom - stageRect.top + 10);
        const beamHeight = Math.max(0, detailRect.top - buttonRect.bottom - 18);
        const detailLocalLeft = Math.max(
            42,
            Math.min(detailRect.width - 42, beamLeft - (detailRect.left - stageRect.left)),
        );

        stageEl.style.setProperty('--timeline-projector-left', `${beamLeft.toFixed(2)}px`);
        stageEl.style.setProperty('--timeline-projector-top', `${beamTop.toFixed(2)}px`);
        stageEl.style.setProperty('--timeline-projector-height', `${beamHeight.toFixed(2)}px`);
        detailCard.style.setProperty('--timeline-projector-local-left', `${detailLocalLeft.toFixed(2)}px`);
    };

    const scheduleProjectionSync = () => {
        if (projectionFrame) return;
        projectionFrame = window.requestAnimationFrame(() => {
            projectionFrame = 0;
            syncProjection();
        });
    };

    const syncCardMotion = () => {
        if (compactWorkspace) return;
        if (!sessionButtons.length) return;
        const viewportCenter = scrollEl.scrollLeft + (scrollEl.clientWidth / 2);
        const baseWidth = sessionButtons[0]?.offsetWidth || 180;
        const influenceWidth = Math.max(150, baseWidth * 0.86);

        sessionButtons.forEach((button) => {
            const buttonCenter = button.offsetLeft + (button.offsetWidth / 2);
            const distance = Math.abs(buttonCenter - viewportCenter);
            const rawFocus = Math.max(0, 1 - (distance / influenceWidth));
            const focus = rawFocus * rawFocus * (3 - (2 * rawFocus));
            button.style.setProperty('--timeline-card-focus', focus.toFixed(3));
            button.style.setProperty('--timeline-card-lift', `${(-2.4 * focus).toFixed(2)}px`);
            button.style.setProperty('--timeline-card-scale', (1 + (0.022 * focus)).toFixed(4));
        });
    };

    const scheduleCardMotionSync = () => {
        if (cardMotionFrame) return;
        cardMotionFrame = window.requestAnimationFrame(() => {
            cardMotionFrame = 0;
            syncCardMotion();
        });
    };

    const playDetailTransition = () => {
        if (compactWorkspace) return;
        if (!detailCard || prefersReducedMotion) return;
        window.clearTimeout(detailTransitionTimer);
        detailCard.classList.remove('is-switching');
        detailCard.offsetWidth;
        detailCard.classList.add('is-switching');
        detailTransitionTimer = window.setTimeout(() => {
            detailCard.classList.remove('is-switching');
        }, 280);
    };

    const renderDetailMeta = (session) => {
        if (!detailMeta) return;
        detailMeta.textContent = '';

        const metaItems = [];
        if (session.workspace_meta || session.detail_meta) {
            metaItems.push({ text: session.workspace_meta || session.detail_meta, warning: false });
        }
        if (session.detail_hint) {
            metaItems.push({ text: session.detail_hint, warning: true });
        }

        metaItems.forEach((item) => {
            const chip = document.createElement('span');
            chip.textContent = item.text;
            if (item.warning) {
                chip.classList.add('is-warning');
            }
            detailMeta.appendChild(chip);
        });
    };

    const renderDetailSummary = (session) => {
        if (!detailSummary) return;

        if (compactWorkspace) {
            const summary = Object.prototype.hasOwnProperty.call(session, 'workspace_summary')
                ? session.workspace_summary : (session.detail_summary || '');
            detailSummary.textContent = String(summary).replace(/\s+/g, ' ').trim().slice(0, 140);
            detailSummary.hidden = !detailSummary.textContent;
            return;
        }
        const cacheKey = String(session.order_index ?? '');
        if (detailSummaryCache.has(cacheKey)) {
            detailSummary.classList.add('md-content');
            detailSummary.innerHTML = detailSummaryCache.get(cacheKey) || '';
            return;
        }

        const markdownSource = String(
            session.detail_content
            || session.detail_summary
            || session.content_preview
            || '',
        ).trim();
        const emptyHtml = '<p class="text-muted">暂无课堂内容。</p>';
        const runtime = window.MarkdownRuntime;

        detailSummary.classList.add('md-content');
        if (runtime && typeof runtime.renderIntoElement === 'function') {
            runtime.renderIntoElement(detailSummary, markdownSource, {
                emptyHtml,
                fallbackMode: 'lines',
                silent: true,
            });
            detailSummaryCache.set(cacheKey, detailSummary.innerHTML);
            return;
        }

        if (!markdownSource) {
            detailSummary.innerHTML = emptyHtml;
            detailSummaryCache.set(cacheKey, detailSummary.innerHTML);
            return;
        }

        detailSummary.innerHTML = String(markdownSource)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/\n/g, '<br>');
        detailSummaryCache.set(cacheKey, detailSummary.innerHTML);
    };

    const syncTeacherActionState = (session) => {
        const homeEntry = isHomeEntry(session);
        const examEntry = isAcademicExamEntry(session);
        if (selectMaterialBtn) {
            selectMaterialBtn.hidden = homeEntry || examEntry;
            selectMaterialBtn.disabled = homeEntry || examEntry;
        }
        if (aiMaterialBtn) {
            aiMaterialBtn.hidden = homeEntry || examEntry;
            aiMaterialBtn.disabled = homeEntry || examEntry || Boolean(session?.material_generation_task?.is_active);
        }
        if (selectHomeMaterialBtn) {
            selectHomeMaterialBtn.hidden = examEntry;
            selectHomeMaterialBtn.disabled = examEntry;
        }
        if (detailActions) {
            detailActions.hidden = examEntry;
        }
        syncLessonDocButtons(session, { homeEntry, examEntry });
    };

    // ---- LessonDoc 学习文档包：课堂绑定了包时，AI 入口分流为「重写本课 / 生成下次课」----
    const lessonDocOfferingId = Number(window.APP_CONFIG?.classOfferingId || 0);
    let lessonDocPack = null;          // null = 未查询或未绑定
    let lessonDocBusy = false;

    const lessonDocLessonState = (lessonNo) => {
        if (!lessonDocPack || !lessonNo) return null;
        return (lessonDocPack.lessons || []).find((item) => Number(item.lesson_no) === Number(lessonNo)) || null;
    };

    function syncLessonDocButtons(session, { homeEntry, examEntry } = {}) {
        if (!lessonDocRewriteBtn && !lessonDocNextBtn) return;
        const available = Boolean(lessonDocPack) && !homeEntry && !examEntry;
        const orderIndex = Number(session?.order_index || 0);
        const currentState = lessonDocLessonState(orderIndex);
        const anyBusy = lessonDocBusy
            || (lessonDocPack?.lessons || []).some((item) => ['queued', 'running'].includes(item.gen_status));

        if (lessonDocRewriteBtn) {
            const canRewrite = available && currentState && currentState.gen_status !== 'excluded';
            lessonDocRewriteBtn.hidden = !canRewrite;
            lessonDocRewriteBtn.disabled = !canRewrite || anyBusy;
            lessonDocRewriteBtn.textContent = currentState?.gen_status === 'ready'
                ? 'AI 重写本课'
                : 'AI 生成本课';
        }
        if (lessonDocNextBtn) {
            const nextLesson = lessonDocPack?.next_pending_lesson || null;
            const canNext = available && Boolean(nextLesson);
            lessonDocNextBtn.hidden = !canNext;
            lessonDocNextBtn.disabled = !canNext || anyBusy;
            lessonDocNextBtn.textContent = nextLesson ? `AI 生成第 ${nextLesson} 课` : 'AI 生成下次课';
        }
        if (aiMaterialBtn && available) {
            // 包模式下旧的通用生成入口容易与包内生成冲突（会往包外落散文件），隐藏之。
            aiMaterialBtn.hidden = true;
        }
    }

    async function loadLessonDocPack() {
        if (!isTeacher || !lessonDocOfferingId) return;
        try {
            const response = await fetch(`/api/lessondoc/classrooms/${lessonDocOfferingId}/pack`, {
                credentials: 'same-origin',
                headers: { Accept: 'application/json' },
            });
            if (!response.ok) return;
            const data = await response.json();
            lessonDocPack = data?.pack || null;
            syncTeacherActionState(getSessionByOrder(selectedOrder));
        } catch (error) {
            lessonDocPack = null;   // 静默降级：拿不到包信息就维持原有 AI 入口
        }
    }

    async function runLessonDocGeneration(lessonNo, mode) {
        if (!lessonDocPack || !lessonNo || lessonDocBusy) return;
        const promptLabel = mode === 'rewrite'
            ? `第${lessonNo}课 AI 重写：请输入改进要求（可留空）`
            : `第${lessonNo}课 AI 生成：补充提示（可留空）`;
        const hint = window.prompt(promptLabel, '');
        if (hint === null) return;
        lessonDocBusy = true;
        syncTeacherActionState(getSessionByOrder(selectedOrder));
        try {
            const response = await fetch(
                `/api/lessondoc/packs/${lessonDocPack.id}/lessons/${lessonNo}/generate`,
                {
                    method: 'POST',
                    credentials: 'same-origin',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        mode,
                        user_hint: hint,
                        class_offering_id: lessonDocOfferingId,
                    }),
                },
            );
            const data = await response.json().catch(() => null);
            if (!response.ok) {
                throw new Error(data?.detail?.message || data?.detail || '生成任务提交失败');
            }
            showToast(data?.message || '生成任务已提交，助教正在编写…', 'success');
            pollLessonDocPack();
        } catch (error) {
            showToast(error.message || '生成任务提交失败', 'error');
        } finally {
            lessonDocBusy = false;
            syncTeacherActionState(getSessionByOrder(selectedOrder));
        }
    }

    let lessonDocPollTimer = null;
    function pollLessonDocPack() {
        if (lessonDocPollTimer) return;
        lessonDocPollTimer = window.setInterval(async () => {
            await loadLessonDocPack();
            const busy = (lessonDocPack?.lessons || []).some(
                (item) => ['queued', 'running'].includes(item.gen_status),
            );
            if (!busy) {
                window.clearInterval(lessonDocPollTimer);
                lessonDocPollTimer = null;
            }
        }, 6000);
    }

    const animateToScrollLeft = (targetScrollLeft, options = {}) => {
        const target = clampScrollLeft(targetScrollLeft);
        if (prefersReducedMotion || options.behavior === 'auto') {
            stopTimelineMotion();
            suppressSnapUntil = performance.now() + 220;
            setTimelineScrollLeft(target);
            options.onComplete?.();
            return;
        }

        stopTimelineMotion();
        motionMode = 'snap';
        scrollEl.classList.add('is-settling');
        let velocity = 0;
        let lastTimestamp = 0;
        const stiffness = Number(options.stiffness || 0.28);
        const damping = Number(options.damping || 0.64);

        const step = (timestamp) => {
            if (!lastTimestamp) lastTimestamp = timestamp;
            const dtScale = Math.min(2.1, Math.max(0.55, (timestamp - lastTimestamp) / 16.67));
            lastTimestamp = timestamp;

            const current = scrollEl.scrollLeft;
            const distance = target - current;
            velocity = (velocity + distance * stiffness * dtScale) * Math.pow(damping, dtScale);
            setTimelineScrollLeft(current + velocity * dtScale);

            if (Math.abs(distance) < 0.45 && Math.abs(velocity) < 0.16) {
                setTimelineScrollLeft(target);
                motionFrame = 0;
                motionMode = 'idle';
                scrollEl.classList.remove('is-settling');
                options.onComplete?.();
                return;
            }
            motionFrame = window.requestAnimationFrame(step);
        };

        motionFrame = window.requestAnimationFrame(step);
    };

    const focusSession = (sessionOrder, behavior = 'smooth') => {
        if (compactWorkspace) { railNavigation?.reveal(buttonMap.get(String(sessionOrder))); return; }
        animateToScrollLeft(getSessionCenterScrollLeft(sessionOrder), {
            behavior: resolveBehavior(behavior),
            stiffness: behavior === 'gear' ? 0.34 : 0.24,
            damping: behavior === 'gear' ? 0.58 : 0.66,
            onComplete: scheduleProjectionSync,
        });
    };

    const updateTimelineControls = () => {
        if (compactWorkspace) { railNavigation?.updateEdges(); return; }
        const currentIndex = getSelectedIndex();
        if (prevTimelineBtn) prevTimelineBtn.disabled = currentIndex <= 0;
        if (nextTimelineBtn) nextTimelineBtn.disabled = currentIndex < 0 || currentIndex >= sessions.length - 1;
    };

    const syncSelectedState = (activeOrder) => {
        const activeOrderText = String(activeOrder);
        sessionButtons.forEach((button) => {
            const isSelected = button.getAttribute('data-session-order') === activeOrderText;
            button.classList.toggle('is-selected', isSelected);
            button.setAttribute('aria-pressed', isSelected ? 'true' : 'false');
            if (compactWorkspace) button.tabIndex = isSelected ? 0 : -1;
        });
        updateTimelineControls();
    };

    const setActiveSession = (sessionOrder, options = {}) => {
        const key = String(sessionOrder || '').trim();
        const session = getSessionByOrder(key);
        if (!session) return;

        const previousOrder = selectedOrder;
        selectedOrder = key;
        publishSelectedSessionContext(session);
        syncSelectedState(key);
        if (detailKicker) detailKicker.textContent = session.session_number_label || '';
        if (detailTitle) detailTitle.textContent = session.detail_title || session.title || '';
        if (detailStatus) {
            detailStatus.textContent = session.session_status_label || '';
            detailStatus.className = `teaching-timeline-detail-status is-${session.progress_state || 'upcoming'}`;
        }
        if (previousOrder && previousOrder !== key) {
            playDetailTransition();
        }
        renderDetailSummary(session);
        renderDetailMeta(session);
        syncTeacherActionState(session);
        if (detailActions?.closest('details')) detailActions.closest('details').hidden = isAcademicExamEntry(session);
        if (isHomeEntry(session) || isAcademicExamEntry(session)) {
            sessionMaterialAssistant?.syncSelectedSession(null);
        } else {
            sessionMaterialAssistant?.syncSelectedSession(session);
        }

        if (options.center !== false && (options.forceCenter || previousOrder !== key)) {
            focusSession(key, options.behavior || 'smooth');
        }
        scheduleProjectionSync();
    };

    const applySessionPatch = (patch) => {
        if (!patch) return;
        const session = getSessionByOrder(patch.order_index);
        if (!session) return;
        Object.assign(session, patch, {
            has_learning_material: Boolean(patch.learning_material_id),
        });
        updateSessionButtonMaterialState(session);
        document.dispatchEvent(new CustomEvent('classroom:materials-changed'));
        if (String(session.order_index) === selectedOrder) {
            publishSelectedSessionContext(session);
            sessionMaterialAssistant?.syncSelectedSession(session);
        }
        scheduleProjectionSync();
    };

    if (isTeacher) {
        sessionMaterialAssistant = initSessionMaterialAiAssistant({
            classOfferingId: window.APP_CONFIG.classOfferingId,
            getSessions: () => teachingPlan.sessions || [],
            getCurrentSession: () => {
                const session = getSessionByOrder(selectedOrder);
                return isHomeEntry(session) ? null : session;
            },
            onSessionPatch: applySessionPatch,
        });
    }

    const persistSessionMaterial = async (learningMaterialId) => {
        const session = getSessionByOrder(selectedOrder);
        if (!session?.id) return;
        const result = await apiFetch(
            `/api/classrooms/${window.APP_CONFIG.classOfferingId}/sessions/${session.id}/learning-material`,
            {
                method: 'PUT',
                body: { learning_material_id: learningMaterialId },
                silent: true,
            },
        );
        applySessionPatch(result.session);
        if (window.materialsApp && typeof window.materialsApp.refresh === 'function') {
            window.materialsApp.refresh().catch(() => {});
        }
        showToast(result.message || '课堂材料已更新', 'success');
    };

    const applyHomeMaterialPatch = (result = {}) => {
        teachingPlan.home_material = result.home_material || null;
        teachingPlan.has_home_material = Boolean(result.home_material);
        if (result.home_entry) {
            const homeEntry = getSessionByOrder('home');
            if (homeEntry) {
                Object.assign(homeEntry, result.home_entry);
                updateSessionButtonMaterialState(homeEntry);
                if (String(homeEntry.order_index) === selectedOrder) {
                    if (detailKicker) detailKicker.textContent = homeEntry.session_number_label || '';
                    if (detailTitle) detailTitle.textContent = homeEntry.detail_title || homeEntry.title || '';
                    if (detailStatus) {
                        detailStatus.textContent = homeEntry.session_status_label || '';
                        detailStatus.className = `teaching-timeline-detail-status is-${homeEntry.progress_state || 'home'}`;
                    }
                    renderDetailSummary(homeEntry);
                    renderDetailMeta(homeEntry);
                }
            }
        }
        const currentSession = getSessionByOrder(selectedOrder);
        syncTeacherActionState(currentSession);
        sessionMaterialAssistant?.syncSelectedSession(
            currentSession && !isHomeEntry(currentSession) && !isAcademicExamEntry(currentSession) ? currentSession : null,
        );
        scheduleProjectionSync();
        scheduleCardMotionSync();
    };

    const persistHomeMaterial = async (learningMaterialId) => {
        const result = await apiFetch(
            `/api/classrooms/${window.APP_CONFIG.classOfferingId}/learning-home-material`,
            {
                method: 'PUT',
                body: { learning_material_id: learningMaterialId },
                silent: true,
            },
        );
        applyHomeMaterialPatch(result);
        if (window.materialsApp && typeof window.materialsApp.refresh === 'function') {
            window.materialsApp.refresh().catch(() => {});
        }
        showToast(result.message || '课程首页已更新', 'success');
    };

    const getNearestSessionOrder = () => {
        const viewportCenter = scrollEl.scrollLeft + (scrollEl.clientWidth / 2);
        let nearestOrder = selectedOrder;
        let nearestDistance = Number.POSITIVE_INFINITY;

        sessionButtons.forEach((button) => {
            const order = button.getAttribute('data-session-order');
            const buttonCenter = button.offsetLeft + (button.offsetWidth / 2);
            const distance = Math.abs(buttonCenter - viewportCenter);
            if (distance < nearestDistance) {
                nearestDistance = distance;
                nearestOrder = order || nearestOrder;
            }
        });

        return nearestOrder;
    };

    const snapToNearest = (behavior = 'gear') => {
        if (!sessionButtons.length) return;
        setActiveSession(getNearestSessionOrder(), {
            center: true,
            behavior,
            forceCenter: true,
        });
    };

    const scheduleSnapToNearest = (delay = 140) => {
        window.clearTimeout(snapTimer);
        snapTimer = window.setTimeout(() => {
            snapToNearest();
        }, delay);
    };

    const activateSessionButton = (button, options = {}) => {
        if (!button) return;
        const order = button.getAttribute('data-session-order');
        setActiveSession(order, {
            center: true,
            behavior: options.behavior || 'gear',
            forceCenter: true,
        });
        if (compactWorkspace) {
            document.dispatchEvent(new CustomEvent('classroom:workspace-panel', { detail: { panel: null } }));
        } else if (options.openModal !== false) {
            openSessionModal(getSessionByOrder(order));
        }
    };

    const startInertia = (initialVelocity) => {
        stopTimelineMotion();
        const maxScrollLeft = getMaxScrollLeft();
        const hasRoomToMove = maxScrollLeft > 0;
        if (prefersReducedMotion || !hasRoomToMove || Math.abs(initialVelocity) < 0.08) {
            snapToNearest();
            return;
        }

        motionMode = 'inertia';
        scrollEl.classList.add('is-settling');
        let velocity = Math.max(-4.2, Math.min(4.2, initialVelocity));
        let lastTimestamp = 0;

        const step = (timestamp) => {
            if (!lastTimestamp) lastTimestamp = timestamp;
            const dtScale = Math.min(2.2, Math.max(0.45, (timestamp - lastTimestamp) / 16.67));
            lastTimestamp = timestamp;

            const current = scrollEl.scrollLeft;
            const next = clampScrollLeft(current + velocity * dtScale);
            const hitEdge = next <= 0 || next >= maxScrollLeft;
            setTimelineScrollLeft(next);

            velocity *= Math.pow(hitEdge ? 0.68 : 0.885, dtScale);
            if (Math.abs(velocity) < 0.16 || Math.abs(next - current) < 0.08) {
                motionFrame = 0;
                motionMode = 'idle';
                scrollEl.classList.remove('is-settling');
                snapToNearest();
                return;
            }

            motionFrame = window.requestAnimationFrame(step);
        };

        motionFrame = window.requestAnimationFrame(step);
    };

    const startDragFollow = () => {
        if (motionMode !== 'drag' || motionFrame) return;

        const step = () => {
            if (motionMode !== 'drag') {
                motionFrame = 0;
                return;
            }

            const current = scrollEl.scrollLeft;
            const distance = dragTargetScrollLeft - current;
            if (Math.abs(distance) < 0.35) {
                setTimelineScrollLeft(dragTargetScrollLeft);
                motionFrame = 0;
                return;
            } else {
                setTimelineScrollLeft(current + (distance * 0.72));
            }

            motionFrame = window.requestAnimationFrame(step);
        };

        motionFrame = window.requestAnimationFrame(step);
    };

    scrollEl.addEventListener('pointerdown', (event) => {
        if (compactWorkspace) return;
        if (!event.isPrimary || event.button !== 0) return;
        stopTimelineMotion();
        pointerId = event.pointerId;
        startX = event.clientX;
        startScrollLeft = scrollEl.scrollLeft;
        dragTargetScrollLeft = startScrollLeft;
        lastDragTargetScrollLeft = startScrollLeft;
        lastPointerTime = event.timeStamp || performance.now();
        scrollVelocity = 0;
        dragDistance = 0;
        tapCandidateButton = event.target instanceof Element
            ? event.target.closest('[data-session-select]')
            : null;
        motionMode = 'drag';
        scrollEl.classList.add('is-dragging');
        scrollEl.setPointerCapture(event.pointerId);
    });

    scrollEl.addEventListener('pointermove', (event) => {
        if (pointerId !== event.pointerId) return;
        event.preventDefault();
        const deltaX = event.clientX - startX;
        const timestamp = event.timeStamp || performance.now();
        const elapsed = Math.max(8, timestamp - lastPointerTime);
        const nextScrollLeft = clampScrollLeft(startScrollLeft - deltaX);
        dragDistance = Math.max(dragDistance, Math.abs(deltaX));
        scrollVelocity = (scrollVelocity * 0.62) + (((nextScrollLeft - lastDragTargetScrollLeft) / elapsed) * 16.67 * 0.38);
        lastDragTargetScrollLeft = nextScrollLeft;
        dragTargetScrollLeft = nextScrollLeft;
        lastPointerTime = timestamp;
        startDragFollow();
    });

    const releaseDrag = (event) => {
        if (pointerId !== event.pointerId) return;
        const didDrag = dragDistance > 6;
        pointerId = null;
        dragDistance = 0;
        scrollEl.classList.remove('is-dragging');
        if (scrollEl.hasPointerCapture(event.pointerId)) {
            scrollEl.releasePointerCapture(event.pointerId);
        }
        if (didDrag) {
            ignoreClickUntil = Date.now() + 180;
            tapCandidateButton = null;
            startInertia(scrollVelocity + ((dragTargetScrollLeft - scrollEl.scrollLeft) * 0.18));
        } else {
            stopTimelineMotion();
            const tapButton = tapCandidateButton;
            tapCandidateButton = null;
            if (tapButton && scrollEl.contains(tapButton)) {
                ignoreClickUntil = Date.now() + 180;
                activateSessionButton(tapButton);
            }
        }
        scrollVelocity = 0;
    };

    scrollEl.addEventListener('pointerup', releaseDrag);
    scrollEl.addEventListener('pointercancel', releaseDrag);
    scrollEl.addEventListener('pointerleave', (event) => {
        if (pointerId === event.pointerId && event.buttons === 0) {
            releaseDrag(event);
        }
    });

    sessionButtons.forEach((button) => {
        button.addEventListener('click', () => {
            if (compactWorkspace || Date.now() < ignoreClickUntil) return;
            activateSessionButton(button);
        });
        button.addEventListener('keydown', (event) => {
            if (compactWorkspace) return;
            if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) {
                return;
            }
            event.preventDefault();
            const currentIndex = sessions.findIndex((session) => String(session.order_index) === selectedOrder);
            if (currentIndex === -1) return;
            const nextIndex = event.key === 'Home' ? 0 : event.key === 'End' ? sessions.length - 1
                : ['ArrowRight', 'ArrowDown'].includes(event.key) ? Math.min(currentIndex + 1, sessions.length - 1)
                : Math.max(currentIndex - 1, 0);
            const nextOrder = sessions[nextIndex]?.order_index;
            if (nextOrder != null) {
                setActiveSession(nextOrder, { center: true, behavior: 'gear' });
                sessionButtons[nextIndex]?.focus();
            }
        });
    });

    const shiftActiveSession = (direction) => {
        const currentIndex = getSelectedIndex();
        if (currentIndex === -1) return;
        const nextIndex = Math.max(0, Math.min(sessions.length - 1, currentIndex + direction));
        if (nextIndex === currentIndex) return;
        const nextOrder = sessions[nextIndex]?.order_index;
        if (nextOrder == null) return;
        setActiveSession(nextOrder, {
            center: true,
            behavior: 'gear',
            forceCenter: true,
        });
        if (!compactWorkspace) sessionButtons[nextIndex]?.focus({ preventScroll: true });
    };

    if (!compactWorkspace) {
        prevTimelineBtn?.addEventListener('click', () => shiftActiveSession(-1));
        nextTimelineBtn?.addEventListener('click', () => shiftActiveSession(1));
    }
    if (compactWorkspace) {
        railNavigation = bindClassroomLessonRail({ rail: scrollEl, buttons: sessionButtons, previous: prevTimelineBtn, next: nextTimelineBtn, current: document.getElementById('cw-current-session'), sessions,
            select: order => setActiveSession(order, { center: false }),
            activate: (order, origin) => { setActiveSession(order, { center: true }); openSessionModal(getSessionByOrder(order), { origin }); },
        });
        document.addEventListener('classroom:select-session', event => {
            const order = event.detail?.order;
            setActiveSession(order, { center: true });
            openSessionModal(getSessionByOrder(order), { resume: event.detail?.resume });
        });
    }

    scrollEl.addEventListener('scroll', () => {
        if (compactWorkspace) return;
        scheduleProjectionSync();
        scheduleCardMotionSync();
        if (pointerId !== null || motionMode !== 'idle' || performance.now() < suppressSnapUntil) return;
        scheduleSnapToNearest(180);
    }, { passive: true });

    window.addEventListener('resize', () => {
        scheduleProjectionSync();
        scheduleCardMotionSync();
        if (motionMode === 'idle') {
            window.clearTimeout(snapTimer);
            snapTimer = window.setTimeout(() => {
                focusSession(selectedOrder, 'auto');
            }, 120);
        }
    });

    sessionButtons.forEach((button) => {
        const session = getSessionByOrder(button.getAttribute('data-session-order'));
        updateSessionButtonMaterialState(session);
    });

    const classOfferingIdValue = () => window.APP_CONFIG?.classOfferingId;

    const addSessionMaterial = async (materialId) => {
        const session = getSessionByOrder(selectedOrder);
        if (!session?.id) return;
        const result = await apiFetch(
            `/api/classrooms/${classOfferingIdValue()}/learning-materials`,
            { method: 'POST', body: { session_id: session.id, material_id: materialId }, silent: true },
        );
        applySessionPatch(result.session);
        if (window.materialsApp && typeof window.materialsApp.refresh === 'function') {
            window.materialsApp.refresh().catch(() => {});
        }
        showToast(result.message || '材料已添加到列表', 'success');
    };

    const addHomeMaterial = async (materialId) => {
        const result = await apiFetch(
            `/api/classrooms/${classOfferingIdValue()}/learning-materials`,
            { method: 'POST', body: { session_id: 0, material_id: materialId }, silent: true },
        );
        applyHomeMaterialPatch(result);
        if (window.materialsApp && typeof window.materialsApp.refresh === 'function') {
            window.materialsApp.refresh().catch(() => {});
        }
        showToast(result.message || '材料已添加到首页', 'success');
    };

    const openSessionMaterialList = (session, returnFocus = null, initialData = null, resumeDetail = false) => {
        const home = isHomeEntry(session);
        const restoreTarget = returnFocus || sessionOpenOrigin || buttonMap.get(String(session?.order_index));
        const showList = () => openMaterialListPopup({
            classOfferingId: classOfferingIdValue(), sessionId: home ? 0 : (session?.id || 0), isHome: home, isTeacher,
            returnFocus: restoreTarget, initialData,
            title: home ? '课程首页材料' : (session?.detail_title || session?.title || '本次课材料'),
            subtitle: home ? '课程目录、简介与导航材料' : '点击材料在新标签阅读；关闭列表返回课次详情',
            onClose: resumeDetail ? () => openSessionModal(session, { origin: restoreTarget, resume: true }) : null,
            onChanged: result => {
                materialChoices = null;
                if (home) applyHomeMaterialPatch(result || {});
                else if (result?.session) applySessionPatch(result.session);
                window.materialsApp?.refresh?.().catch(() => {});
            },
        }).catch(error => showToast(error.message || '加载材料列表失败', 'error'));
        materialHandoff.open(showList, Boolean(compactWorkspace && document.querySelector('.cw-dialog')));
    };

    function presentMaterialChoices(session, decision) {
        const status = document.getElementById('cw-session-material-status');
        if (sessionMaterialLabel) sessionMaterialLabel.textContent = isHomeEntry(session) ? '首页材料' : '学习材料';
        if (!status) return;
        status.replaceChildren(); status.hidden = decision.kind !== 'empty';
        if (decision.kind === 'empty') {
            status.textContent = isTeacher ? '本课次没有可访问材料，可通过管理课次添加。' : '本课次暂无可访问的学习材料。';
            const all = document.createElement('button'); all.type = 'button'; all.className = 'cw-text-button'; adoptDomainControl(all, { variant: 'ghost' }); all.dataset.cwOpen = 'materials'; all.textContent = '全部课堂材料'; status.appendChild(all);
        }
    }
    async function prepareSessionMaterials(session, reuse = false) {
        const scope = sessionMaterialScope(session);
        if (scope === null || materialRequest) return;
        if (reuse && materialChoices?.scope === scope) { presentMaterialChoices(session, materialChoices.decision); return; }
        materialChoices = null;
        const epoch = ++materialEpoch;
        const controller = new AbortController(); materialRequest = controller;
        const button = sessionModalOpenMaterialBtn;
        const status = document.getElementById('cw-session-material-status');
        button.disabled = true; button.setAttribute('aria-busy', 'true');
        if (sessionMaterialLabel) sessionMaterialLabel.textContent = '读取中…';
        if (status) { status.hidden = false; status.textContent = '正在读取本课可访问的学习材料…'; }
        try {
            const response = await fetch(`/api/classrooms/${classOfferingIdValue()}/learning-materials?session_id=${scope}&generate_blurbs=false`, { credentials: 'same-origin', signal: controller.signal });
            if (!response.ok) throw new Error(response.status === 403 ? '当前无权读取这些材料。' : '材料读取失败，请重试。');
            const data = await response.json();
            if (controller.signal.aborted || epoch !== materialEpoch) return;
            const decision = materialEntryDecision(data.materials, classOfferingIdValue(), scope, window.location.origin);
            if (decision.kind === 'unavailable') throw new Error('该材料暂时无法打开，请稍后重试。');
            materialChoices = { scope, decision, data };
            presentMaterialChoices(session, decision);
        } catch (error) {
            if (controller.signal.aborted || epoch !== materialEpoch) return;
            if (status) { status.hidden = false; status.textContent = error.message || '材料读取失败，请重试。'; }
            if (sessionMaterialLabel) sessionMaterialLabel.textContent = '重试读取';
        } finally {
            if (epoch === materialEpoch) { materialRequest = null; button.disabled = false; button.removeAttribute('aria-busy'); }
        }
    }
    const enterSessionMaterials = session => {
        const scope = sessionMaterialScope(session);
        if (scope === null || materialRequest) return;
        if (!materialChoices || materialChoices.scope !== scope) { void prepareSessionMaterials(session); return; }
        const { decision, data } = materialChoices;
        if (decision.kind === 'reader') {
            // The full collection is ready before activation, so the reader
            // opens synchronously in this user gesture and retains live drafts.
            window.open(decision.url, '_blank', 'noopener');
        } else if (decision.kind === 'list') openSessionMaterialList(session, sessionOpenOrigin, data, true);
        else presentMaterialChoices(session, decision);
    };
    // A FocusScope exit can finish after another session detail has opened.
    // Material reads belong to the selected session, so only its replacement
    // in renderSessionModal cancels them. A closing overlay may finish its
    // current read; its delayed exit must never abort the new session's read.

    selectHomeMaterialBtn?.addEventListener('click', async () => {
        try {
            const selectedMaterial = await learningMaterialSelector.open({
                title: '添加课程首页材料',
                manageClassroomFocus: true,
                subtitle: '课程目录与简介，显示在第一课之前；可添加多份材料。',
                confirmLabel: '添加为首页材料',
                footerNote: '可绑定 Markdown 文档或可渲染的 HTML（单体文件或前端项目目录）。单击文件选中，双击文件夹进入；可点“选择此文件夹”绑定整个网页目录。',
                allowFolders: true,
            });
            if (!selectedMaterial) {
                return;
            }
            await addHomeMaterial(Number(selectedMaterial.id));
        } catch (error) {
            showToast(error.message || '添加课程首页材料失败', 'error');
        }
    });

    selectMaterialBtn?.addEventListener('click', async () => {
        const session = getSessionByOrder(selectedOrder);
        if (!session || isHomeEntry(session)) return;
        try {
            const selectedMaterial = await learningMaterialSelector.open({
                title: '添加课堂材料',
                manageClassroomFocus: true,
                subtitle: '为本次课绑定学习材料，可同时绑定多份。',
                confirmLabel: '添加到本次课',
                footerNote: '可绑定 Markdown 文档或可渲染的 HTML（单体文件或前端项目目录）。单击文件选中，双击文件夹进入；可点“选择此文件夹”绑定整个网页目录。',
                allowFolders: true,
            });
            if (!selectedMaterial) {
                return;
            }
            await addSessionMaterial(Number(selectedMaterial.id));
        } catch (error) {
            showToast(error.message || '添加课堂材料失败', 'error');
        }
    });

    sessionModalCloseBtn?.addEventListener('click', closeSessionModal);
    sessionModal?.addEventListener('click', (event) => {
        if (event.target === sessionModal) {
            closeSessionModal();
        }
    });
    sessionModalOpenHomeBtn?.addEventListener('click', () => {
        if (!hasHomeMaterial()) {
            showToast(isTeacher ? '课程首页尚未配置材料' : '教师尚未配置课程首页', 'warning');
            return;
        }
        openSessionMaterialList({ is_home_entry: true });
    });
    sessionModalOpenMaterialBtn?.addEventListener('click', event => enterSessionMaterials(activeModalSession || getSessionByOrder(selectedOrder), event));
    document.getElementById('cw-session-back')?.addEventListener('click', closeSessionModal);
    // 文档与知识树：全部课次的文档与知识树批量管理（教师）。
    document.getElementById('cw-knowledge-manager')?.addEventListener('click', event => {
        openKnowledgeTreeManager({
            classOfferingId: window.APP_CONFIG.classOfferingId,
            trigger: event.currentTarget,
            resolveSession: id => sessions.find(item => Number(item.id) === Number(id) && !isHomeEntry(item) && !isAcademicExamEntry(item)) || null,
            onProgress: applyKnowledgeProgress,
            onOpenSession: id => {
                const session = sessions.find(item => Number(item.id) === Number(id) && !isHomeEntry(item) && !isAcademicExamEntry(item));
                if (!session) return;
                setActiveSession(session.order_index, { center: true });
                openSessionModal(session, { origin: buttonMap.get(String(session.order_index)) });
            },
        });
    });
    sessionModalKnowledgeTreeBtn?.addEventListener('click', () => {
        const session = activeModalSession || getSessionByOrder(selectedOrder);
        if (!session?.id || isHomeEntry(session) || isAcademicExamEntry(session)) return;
        openKnowledgeTree({
            classOfferingId: window.APP_CONFIG.classOfferingId,
            session,
            canEdit: isTeacher,
            trigger: sessionModalKnowledgeTreeBtn,
            onChange: applyKnowledgeProgress,
        });
    });
    async function openAttendance(intent = null) {
        const session = activeModalSession;
        const trigger = sessionModalAutoAttendanceBtn;
        if (attendanceOpening || !session?.id || !trigger?.isConnected || trigger.hidden || trigger.disabled || isHomeEntry(session) || isAcademicExamEntry(session)) return;
        const parent = getLayerSystem(document).top();
        if (!parent?.root.contains(trigger)) return;
        if (!isTeacher && !attendanceEntryState(session.id).local) {
            try { await openAttendanceDashboardFromEntry({ trigger, sessionId: session.id }); }
            catch (error) { showToast(error.message || '签到统计加载失败，请重试。', 'error'); }
            return;
        }
        attendanceOpening = true;
        try {
            const mod = await import('./login_attendance.js');
            if (activeModalSession !== session || !trigger.isConnected || getLayerSystem(document).top() !== parent) return;
            mod.openLoginAttendance({ classOfferingId: window.APP_CONFIG.classOfferingId, session, userRole: window.APP_CONFIG?.userInfo?.role,
                trigger, attendanceId: intent?.attendance_id, studentId: intent?.student_id, appealId: intent?.appeal_id });
        } catch (error) { showToast(error.message || '签到界面加载失败，请重试。', 'error'); }
        finally { attendanceOpening = false; }
    }
    sessionModalAutoAttendanceBtn?.addEventListener('click', () => openAttendance());
    document.addEventListener('classroom:attendance-visibility', () => {
        const session = activeModalSession;
        if (!sessionModalAutoAttendanceBtn || !session) return;
        const visible = !isHomeEntry(session) && !isAcademicExamEntry(session) && Boolean(session.id) && attendanceEntryState(session.id).visible;
        sessionModalAutoAttendanceBtn.hidden = !visible;
        sessionModalAutoAttendanceBtn.disabled = !visible;
        if (visible) deliverAttendanceIntent();
    });
    function deliverAttendanceIntent() {
        if (isTeacherAppealLink || attendanceIntentDelivered || attendanceLink.kind !== 'valid' || explicitSession.kind !== 'valid' || (attendanceLink.comparison && !isTeacher)) return;
        let attempts = 0;
        const waitForParent = () => {
            if (attendanceIntentDelivered || Number(activeModalSession?.id) !== attendanceLink.session_id) return;
            if (getLayerSystem(document).top()?.root.contains(sessionModalAutoAttendanceBtn) && !sessionModalAutoAttendanceBtn.hidden) {
                attendanceIntentDelivered = true; void openAttendance(attendanceLink); return;
            }
            if (++attempts < 30) window.requestAnimationFrame(waitForParent);
        };
        window.requestAnimationFrame(waitForParent);
    }
    document.addEventListener('classroom:workspace-surface-visible', event => { if (event.detail?.panel === 'session-detail') deliverAttendanceIntent(); });

    aiMaterialBtn?.addEventListener('click', () => {
        sessionMaterialAssistant?.openForCurrentSession();
    });

    lessonDocRewriteBtn?.addEventListener('click', () => {
        const session = getSessionByOrder(selectedOrder);
        const lessonNo = Number(session?.order_index || 0);
        if (!lessonNo) return;
        const state = lessonDocLessonState(lessonNo);
        runLessonDocGeneration(lessonNo, state?.gen_status === 'ready' ? 'rewrite' : 'generate');
    });

    lessonDocNextBtn?.addEventListener('click', () => {
        const nextLesson = Number(lessonDocPack?.next_pending_lesson || 0);
        if (!nextLesson) return;
        runLessonDocGeneration(nextLesson, 'generate');
    });

    document.addEventListener('classroom:manage-session-materials', event => openSessionMaterialList(getSessionByOrder(selectedOrder), event.detail?.returnFocus));
    if (isTeacher) loadLessonDocPack();

    window.requestAnimationFrame(() => {
        if (attendanceLink.kind === 'invalid') showToast('签到链接参数无效，未自动打开其他点名。', 'error');
        if (explicitSession.kind === 'invalid') {
            showToast('指定课次无效或不属于当前课堂，请从课次列表重新选择。', 'error');
            const notice = document.createElement('p'); notice.className = 'ls-error'; notice.setAttribute('role', 'alert');
            notice.textContent = '指定课次无法访问，未自动改选其他课次。请从当前课堂的课次列表重新选择。';
            scrollEl.insertAdjacentElement('beforebegin', notice);
            sessionButtons.forEach(button => { button.classList.remove('is-selected'); button.setAttribute('aria-pressed', 'false'); });
            return;
        }
        setActiveSession(selectedOrder, {
            center: true,
            behavior: 'auto',
            forceCenter: true,
        });
        const selectedSession = getSessionByOrder(selectedOrder);
        sessionMaterialAssistant?.syncSelectedSession((isHomeEntry(selectedSession) || isAcademicExamEntry(selectedSession)) ? null : selectedSession);
        sessionMaterialAssistant?.startPolling();
        if (explicitSession.kind === 'valid' && !compactWorkspace && !isTeacherAppealLink &&
            !(document.getElementById('ce-surface') && new URLSearchParams(location.search).get('ce_return') === '1')) { openSessionModal(selectedSession); deliverAttendanceIntent(); }
        window.requestAnimationFrame(scheduleProjectionSync);
    });
}

const TODO_TONE_LABELS = {
    lesson: '课程',
    assignment: '作业',
    exam: '考试',
    academic_exam: '教务考试',
    academic_invigilation: '教务监考',
    stage: '试炼',
    manual: '自定义',
    neutral: '待办',
};

function escapeHtml(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function parseDateKey(value) {
    const text = String(value || '').slice(0, 10);
    const match = text.match(/^(\d{4})-(\d{2})-(\d{2})$/);
    if (!match) return null;
    return new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
}

function formatDateKey(date) {
    const year = date.getFullYear();
    const month = String(date.getMonth() + 1).padStart(2, '0');
    const day = String(date.getDate()).padStart(2, '0');
    return `${year}-${month}-${day}`;
}

function addDays(date, days) {
    const next = new Date(date.getFullYear(), date.getMonth(), date.getDate());
    next.setDate(next.getDate() + days);
    return next;
}

function eachDateKey(startKey, endKey) {
    const start = parseDateKey(startKey);
    const end = parseDateKey(endKey || startKey);
    if (!start || !end) return [];
    const from = start <= end ? start : end;
    const to = start <= end ? end : start;
    const keys = [];
    for (let cursor = from; cursor <= to; cursor = addDays(cursor, 1)) {
        keys.push(formatDateKey(cursor));
    }
    return keys;
}

function monthTitle(date) {
    return `${date.getFullYear()}年${date.getMonth() + 1}月`;
}

function monthDayLabel(dateKey) {
    const date = parseDateKey(dateKey);
    return date ? `${date.getMonth() + 1}月${date.getDate()}日` : '';
}

function composeDateTime(dateKey, timeValue, fallbackTime) {
    if (!dateKey) return null;
    const timeText = String(timeValue || fallbackTime || '').trim();
    const resolvedTime = /^\d{2}:\d{2}$/.test(timeText) ? timeText : '00:00';
    return `${dateKey}T${resolvedTime}`;
}

function initSemesterTodoBoard(config = window.APP_CONFIG || {}) {
    const panel = document.getElementById('semesterTodoPanel');
    const weeksEl = document.getElementById('semesterTodoWeeks');
    const scrollEl = document.getElementById('semesterTodoScroll');
    const summaryEl = document.getElementById('semesterTodoSummary');
    if (!panel || !weeksEl || !scrollEl) return;

    const addBtn = document.getElementById('semesterTodoAddBtn');
    const modal = document.getElementById('semesterTodoModal');
    let semesterTodoLayer = null;
    const modalClose = document.getElementById('semesterTodoModalClose');
    const modalCancel = document.getElementById('semesterTodoModalCancel');
    const form = document.getElementById('semesterTodoForm');
    const pickerTitle = document.getElementById('semesterTodoPickerTitle');
    const pickerGrid = document.getElementById('semesterTodoPickerGrid');
    const pickerResult = document.getElementById('semesterTodoDateResult');
    const roleTabs = Array.from(document.querySelectorAll('[data-date-role]'));
    const classOfferingId = config.classOfferingId;
    let overview = config.todoOverview || { weeks: [], summary: {}, role_policy: {} };
    let activeTodoId = '';
    let pickerMonth = new Date();
    let selectedStartDate = '';
    let selectedDueDate = '';
    let selectedRole = 'due';

    const sourceLabel = (todo) => TODO_TONE_LABELS[todo?.tone] || TODO_TONE_LABELS[todo?.source_type] || '待办';
    const isAcademicExamTodo = (todo) => String(todo?.source_type || todo?.tone || '') === 'academic_exam';
    const shortTodoLocation = (value) => {
        const text = String(value || '').trim();
        const room = text.match(/([A-Za-z]\d{3,4}[A-Za-z]?|\d{3,4})$/) || text.match(/([A-Za-z]\d{3,4}[A-Za-z]?)/);
        return room ? room[1] : text;
    };
    const compactAcademicExamTitle = (todo) => {
        const metadata = todo?.metadata || {};
        const course = String(todo?.course_name || metadata.course_name || todo?.title || '考试')
            .replace(/^教务考试[：:]\s*/, '')
            .trim();
        const place = shortTodoLocation(todo?.location || metadata.location || '');
        return ['考试', course, place].filter(Boolean).join(' · ');
    };
    const manualTodoId = (todo) => Number(todo?.source_id || String(todo?.id || '').split(':').pop() || 0);
    const cssEscapeValue = (value) => (
        window.CSS && typeof window.CSS.escape === 'function'
            ? window.CSS.escape(String(value))
            : String(value).replace(/["\\]/g, '\\$&')
    );

    const scrollToWeek = (weekKey, behavior = 'smooth') => {
        if (!weekKey) return;
        const target = weeksEl.querySelector(`[data-week-key="${cssEscapeValue(weekKey)}"]`);
        if (!target) return;
        const prefersReducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        scrollEl.scrollTo({
            top: Math.max(0, target.offsetTop - 12),
            behavior: prefersReducedMotion ? 'auto' : behavior,
        });
        target.classList.remove('is-week-focus');
        void target.offsetWidth;
        target.classList.add('is-week-focus');
        window.setTimeout(() => target.classList.remove('is-week-focus'), 1500);
    };

    const renderSummary = () => {
        if (!summaryEl) return;
        const summary = overview.summary || {};
        summaryEl.innerHTML = `
            <span><strong>${Number(summary.open_count || 0)}</strong> 未完成</span>
            <span><strong>${Number(summary.due_soon_count || 0)}</strong> 7天内截止</span>
            <span><strong>${Number(summary.no_deadline_count || 0)}</strong> 无截止</span>
        `;
    };

    const renderTodoListItem = (todo) => {
        const tone = escapeHtml(todo.tone || 'neutral');
        const completedClass = todo.is_completed ? ' is-completed' : '';
        const checkbox = todo.can_complete
            ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass semester-todo-check${todo.is_completed ? ' is-checked' : ''}" data-todo-complete="${manualTodoId(todo)}" aria-label="${todo.is_completed ? '标记为未完成' : '标记为已完成'}"></button>`
            : `<span class="semester-todo-source-dot" aria-hidden="true"></span>`;
        const link = todo.link_url
            ? `<a class="semester-todo-open" href="${escapeHtml(todo.link_url)}" aria-label="打开${escapeHtml(todo.title)}">打开</a>`
            : '';
        const remove = todo.can_complete
            ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass semester-todo-delete" data-todo-delete="${manualTodoId(todo)}" aria-label="删除待办">删除</button>`
            : '';
        return `
            <li class="semester-todo-item is-${tone}${completedClass}" data-todo-id="${escapeHtml(todo.id)}">
                ${checkbox}
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass semester-todo-name" data-todo-focus="${escapeHtml(todo.id)}">
                    <span>${escapeHtml(todo.title)}</span>
                    <small>${escapeHtml(todo.duration_label || todo.deadline_label || '')}</small>
                </button>
                <span class="semester-todo-status">${escapeHtml(todo.status_label || sourceLabel(todo))}</span>
                ${link}
                ${remove}
            </li>
        `;
    };

    const renderGanttRow = (todo) => {
        const left = Number(todo.bar_left || 0).toFixed(3);
        const width = Math.max(7, Number(todo.bar_width || 0)).toFixed(3);
        const tone = escapeHtml(todo.tone || 'neutral');
        const completedClass = todo.is_completed ? ' is-completed' : '';
        const academicExam = isAcademicExamTodo(todo);
        const timeChip = !academicExam && todo.due_time_label && !todo.no_deadline
            ? `<span class="semester-gantt-time">${escapeHtml(todo.due_time_label)}</span>`
            : '';
        return `
            <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass semester-gantt-row is-${tone}${completedClass}" data-todo-focus="${escapeHtml(todo.id)}" title="${escapeHtml([todo.title, todo.duration_label, todo.location || todo?.metadata?.location].filter(Boolean).join(' · '))}">
                <span class="semester-gantt-lane" aria-hidden="true">
                    <span class="semester-gantt-bar" style="left:${left}%;width:${width}%"></span>
                </span>
                <span class="semester-gantt-title">${escapeHtml(academicExam ? compactAcademicExamTitle(todo) : todo.title)}</span>
                ${timeChip}
            </button>
        `;
    };

    const renderWeek = (week) => {
        const currentClass = week.is_current ? ' is-current' : '';
        const days = (week.days || []).map((day) => `
            <button data-lq-component="button" type="button"
                class="lq-btn lq-btn--sm lq-btn--glass semester-day-cell${day.is_today ? ' is-today' : ''}${day.is_weekend ? ' is-weekend' : ''}"
                data-calendar-date="${escapeHtml(day.date)}"
                aria-label="${escapeHtml(day.month_day_label)} ${escapeHtml(day.weekday_label)}">
                <span>${escapeHtml(day.weekday_label)}</span>
                <strong>${escapeHtml(day.day_number)}</strong>
            </button>
        `).join('');
        const todos = Array.isArray(week.todos) ? week.todos : [];
        const gantt = todos.length
            ? todos.map(renderGanttRow).join('')
            : '<div class="semester-week-empty">本周暂无待办。</div>';
        const list = todos.length
            ? `<ul class="semester-todo-list">${todos.map(renderTodoListItem).join('')}</ul>`
            : '';
        return `
            <article class="semester-week-card${currentClass}" data-week-key="${escapeHtml(week.key)}">
                <div class="semester-week-head">
                    <div>
                        <strong>${escapeHtml(week.label)}</strong>
                        <span>${escapeHtml(week.range_label)}</span>
                    </div>
                    <small>${Number(week.open_count || 0)} 项待处理</small>
                </div>
                <div class="semester-week-calendar">${days}</div>
                <div class="semester-week-todos">
                    <div class="semester-gantt">${gantt}</div>
                    ${list}
                </div>
            </article>
        `;
    };

    const renderOverview = (nextOverview = overview) => {
        overview = nextOverview || { weeks: [], summary: {}, role_policy: {} };
        config.todoOverview = overview;
        renderSummary();
        const weeks = Array.isArray(overview.weeks) ? overview.weeks : [];
        if (!weeks.length) {
            weeksEl.innerHTML = '<div class="semester-week-empty is-large">还没有可展示的教学日历待办。</div>';
            return;
        }
        weeksEl.innerHTML = weeks.map(renderWeek).join('');
        window.requestAnimationFrame(() => {
            scrollToWeek(overview.active_week_key, 'auto');
            if (activeTodoId) {
                highlightTodo(activeTodoId, { scroll: false });
            }
        });
    };

    const findTodo = (todoId) => {
        const items = Array.isArray(overview.items) ? overview.items : [];
        return items.find((item) => String(item.id) === String(todoId));
    };

    const highlightTodo = (todoId, options = {}) => {
        const todo = findTodo(todoId);
        if (!todo) return;
        activeTodoId = String(todoId);
        const startDate = todo.effective_start_date;
        const endDate = todo.no_deadline ? startDate : (todo.effective_end_date || startDate);
        const dateKeys = eachDateKey(startDate, endDate);
        const dateSet = new Set(dateKeys);

        panel.querySelectorAll('[data-todo-id], [data-todo-focus]').forEach((node) => {
            const nodeTodoId = node.getAttribute('data-todo-id') || node.getAttribute('data-todo-focus');
            node.classList.toggle('is-active', String(nodeTodoId) === String(todoId));
        });
        panel.querySelectorAll('[data-calendar-date]').forEach((node) => {
            const key = node.getAttribute('data-calendar-date');
            const active = dateSet.has(key);
            node.classList.toggle('is-highlighted', active);
            node.classList.toggle('is-range-start', active && key === startDate);
            node.classList.toggle('is-range-end', active && key === endDate);
        });
        document.querySelectorAll('.teaching-timeline-segment[data-session-date]').forEach((node) => {
            const key = node.getAttribute('data-session-date');
            node.classList.toggle('is-todo-highlighted', dateSet.has(key));
        });

        if (options.scroll !== false) {
            const week = (overview.weeks || []).find((candidate) => {
                const weekStart = candidate.key;
                const weekDate = parseDateKey(weekStart);
                if (!weekDate) return false;
                const weekEnd = formatDateKey(addDays(weekDate, 6));
                return dateKeys.some((key) => key >= weekStart && key <= weekEnd);
            });
            if (week) scrollToWeek(week.key);
            const timelineMatch = document.querySelector(`.teaching-timeline-segment[data-session-date="${cssEscapeValue(startDate)}"]`);
            timelineMatch?.scrollIntoView({ behavior: 'smooth', inline: 'center', block: 'nearest' });
        }
    };

    const refreshFromApi = async () => {
        const result = await apiFetch(`/api/classrooms/${classOfferingId}/todos`, { silent: true });
        renderOverview(result.todo_overview);
    };

    const patchManualTodo = async (todoId, body) => {
        const result = await apiFetch(`/api/classrooms/${classOfferingId}/todos/${todoId}`, {
            method: 'PATCH',
            body,
            silent: true,
        });
        renderOverview(result.todo_overview);
        showToast(result.message || '待办已更新', 'success');
    };

    const deleteManualTodo = async (todoId) => {
        const confirmed = window.confirm('确定删除这条待办吗？');
        if (!confirmed) return;
        const result = await apiFetch(`/api/classrooms/${classOfferingId}/todos/${todoId}`, {
            method: 'DELETE',
            silent: true,
        });
        activeTodoId = '';
        renderOverview(result.todo_overview);
        showToast(result.message || '待办已删除', 'success');
    };

    const updatePickerResult = () => {
        if (!pickerResult) return;
        const dueTime = form?.elements?.due_time?.value || '23:59';
        const startTime = form?.elements?.start_time?.value || '00:00';
        const startText = selectedStartDate ? `${monthDayLabel(selectedStartDate)} ${startTime}` : '未选择';
        const dueText = selectedDueDate ? `${monthDayLabel(selectedDueDate)} ${dueTime}` : '无截止日期';
        pickerResult.textContent = `开始：${startText}；截止：${dueText}。无开始日期时，将使用创建日期。`;
    };

    const setDateRole = (role) => {
        selectedRole = role === 'start' ? 'start' : 'due';
        roleTabs.forEach((tab) => tab.classList.toggle('is-active', tab.dataset.dateRole === selectedRole));
    };

    const renderPicker = () => {
        if (!pickerGrid || !pickerTitle) return;
        pickerTitle.textContent = monthTitle(pickerMonth);
        const firstOfMonth = new Date(pickerMonth.getFullYear(), pickerMonth.getMonth(), 1);
        const startOffset = (firstOfMonth.getDay() + 6) % 7;
        const gridStart = addDays(firstOfMonth, -startOffset);
        const todayKey = formatDateKey(new Date());
        const cells = [];
        for (let index = 0; index < 42; index += 1) {
            const day = addDays(gridStart, index);
            const key = formatDateKey(day);
            const inMonth = day.getMonth() === pickerMonth.getMonth();
            const inRange = selectedStartDate && selectedDueDate
                ? key >= selectedStartDate && key <= selectedDueDate
                : false;
            cells.push(`
                <button data-lq-component="button" type="button"
                    class="lq-btn lq-btn--sm lq-btn--glass semester-picker-day${inMonth ? '' : ' is-outside'}${key === todayKey ? ' is-today' : ''}${key === selectedStartDate ? ' is-start' : ''}${key === selectedDueDate ? ' is-due' : ''}${inRange ? ' is-in-range' : ''}"
                    data-picker-date="${key}">
                    <span>${day.getDate()}</span>
                </button>
            `);
        }
        pickerGrid.innerHTML = cells.join('');
        updatePickerResult();
    };

    const openModal = () => {
        if (!modal || !form) return;
        form.reset();
        selectedStartDate = '';
        selectedDueDate = '';
        setDateRole('due');
        pickerMonth = new Date();
        renderPicker();
        const layers = getLayerSystem(document);
        modal.dataset.lqPresence = 'domain';
        modal.setAttribute('aria-hidden', 'false');
        document.body.classList.add('has-semester-todo-modal');
        modal.classList.add('is-open');
        layers.getPortalHost({ trigger: addBtn }).appendChild(modal);
        const finish = () => {
            semesterTodoLayer = null;
            modal.classList.remove('is-open');
            modal.setAttribute('aria-hidden', 'true');
            document.body.classList.remove('has-semester-todo-modal');
        };
        semesterTodoLayer = layers.open(modal, {
            type: 'modal', surface: modal.querySelector('.semester-todo-modal-card, .semester-todo-modal, [role="dialog"]') || form,
            trigger: addBtn, initialFocus: form.elements.title, onClose: finish, onDestroy: finish,
        });
    };

    const closeModal = () => {
        return semesterTodoLayer ? getLayerSystem(document).close(semesterTodoLayer, 'programmatic') : Promise.resolve(false);
    };

    weeksEl.addEventListener('click', async (event) => {
        const completeBtn = event.target.closest('[data-todo-complete]');
        if (completeBtn) {
            event.preventDefault();
            event.stopPropagation();
            const todoId = completeBtn.dataset.todoComplete;
            await patchManualTodo(todoId, { completed: !completeBtn.classList.contains('is-checked') });
            return;
        }

        const deleteBtn = event.target.closest('[data-todo-delete]');
        if (deleteBtn) {
            event.preventDefault();
            event.stopPropagation();
            await deleteManualTodo(deleteBtn.dataset.todoDelete);
            return;
        }

        if (event.target.closest('.semester-todo-open')) return;

        const focusNode = event.target.closest('[data-todo-focus], [data-todo-id]');
        if (focusNode) {
            const todoId = focusNode.getAttribute('data-todo-focus') || focusNode.getAttribute('data-todo-id');
            highlightTodo(todoId);
        }
    });

    roleTabs.forEach((tab) => {
        tab.addEventListener('click', () => setDateRole(tab.dataset.dateRole));
    });

    document.querySelectorAll('[data-date-nav]').forEach((button) => {
        button.addEventListener('click', () => {
            pickerMonth = new Date(
                pickerMonth.getFullYear(),
                pickerMonth.getMonth() + (button.dataset.dateNav === 'next' ? 1 : -1),
                1,
            );
            renderPicker();
        });
    });

    pickerGrid?.addEventListener('click', (event) => {
        const dayButton = event.target.closest('[data-picker-date]');
        if (!dayButton) return;
        const key = dayButton.dataset.pickerDate;
        if (selectedRole === 'start') {
            selectedStartDate = key;
            if (selectedDueDate && selectedDueDate < selectedStartDate) {
                selectedDueDate = selectedStartDate;
            }
            setDateRole('due');
        } else {
            selectedDueDate = key;
            if (selectedStartDate && selectedDueDate < selectedStartDate) {
                const previousStart = selectedStartDate;
                selectedStartDate = selectedDueDate;
                selectedDueDate = previousStart;
            }
        }
        renderPicker();
    });

    form?.addEventListener('input', (event) => {
        if (event.target?.name === 'due_time' || event.target?.name === 'start_time') {
            updatePickerResult();
        }
    });

    form?.addEventListener('submit', async (event) => {
        event.preventDefault();
        const formData = new FormData(form);
        const body = {
            title: String(formData.get('title') || '').trim(),
            notes: String(formData.get('notes') || '').trim(),
            start_at: selectedStartDate ? composeDateTime(selectedStartDate, formData.get('start_time'), '00:00') : null,
            due_at: selectedDueDate ? composeDateTime(selectedDueDate, formData.get('due_time'), '23:59') : null,
        };
        const submitBtn = form.querySelector('button[type="submit"]');
        if (submitBtn) submitBtn.disabled = true;
        try {
            const result = await apiFetch(`/api/classrooms/${classOfferingId}/todos`, {
                method: 'POST',
                body,
                silent: true,
            });
            closeModal();
            activeTodoId = result.id ? `manual:${result.id}` : '';
            renderOverview(result.todo_overview);
            if (activeTodoId) {
                window.requestAnimationFrame(() => highlightTodo(activeTodoId));
            }
            showToast(result.message || '待办已添加', 'success');
        } catch (error) {
            showToast(error.message || '新增待办失败', 'error');
        } finally {
            if (submitBtn) submitBtn.disabled = false;
        }
    });

    addBtn?.addEventListener('click', openModal);
    modalClose?.addEventListener('click', closeModal);
    modalCancel?.addEventListener('click', closeModal);
    modal?.addEventListener('click', (event) => {
        if (event.target === modal) closeModal();
    });

    renderOverview(overview);
    if (!overview?.weeks?.length) {
        refreshFromApi().catch(() => {});
    }
}

function resolveCopyTokens(overrides = {}) {
    const userInfo = window.APP_CONFIG?.userInfo || {};
    const classroom = window.APP_CONFIG?.classroom || {};
    const displayName = String(
        overrides.displayName
        || overrides.display_name
        || document.getElementById('chat-display-name')?.textContent
        || '',
    ).trim();
    const userName = String(userInfo.name || '').trim();
    const aliasOrName = displayName && displayName !== '分配中...' ? displayName : userName;

    return {
        name: userName,
        class_name: String(classroom.class_name || '').trim(),
        course_name: String(classroom.course_name || '').trim(),
        alias_or_name: aliasOrName,
    };
}

function applyCopyTokens(template, tokens) {
    return Object.entries(tokens).reduce((current, [key, value]) => {
        return current.split(`{{${key}}}`).join(String(value || ''));
    }, String(template || ''));
}

function personalizeClassroomCopy(overrides = {}) {
    const tokens = resolveCopyTokens(overrides);
    document.querySelectorAll('[data-copy-template]').forEach((node) => {
        const template = node.getAttribute('data-copy-template');
        if (!template) {
            return;
        }
        node.textContent = applyCopyTokens(template, tokens);
    });
}

function initClassroomTopbarMenus() {
    const topbar = document.querySelector('.cw-topbar');
    if (topbar) enhanceNavMenus(topbar);
}

// 课堂活动区滚动隔离：鼠标在活动区内滚动时，优先滚动活动区内部的可滚动容器，
// 仅当其滚到顶/底之后才把滚动交还给外层页面，避免“悬停在活动区却滚动整页”的体验问题。
function initActivityScrollIsolation(shell) {
    if (!shell || shell.dataset.scrollIsolationBound === '1') return;
    shell.dataset.scrollIsolationBound = '1';

    const isScrollableY = (node) => {
        if (!(node instanceof HTMLElement)) return false;
        if (node.scrollHeight - node.clientHeight <= 1) return false;
        const overflowY = window.getComputedStyle(node).overflowY;
        return overflowY === 'auto' || overflowY === 'scroll' || overflowY === 'overlay';
    };

    // 将不同 deltaMode 统一为像素，兼容鼠标滚轮（行）与触控板（像素）。
    const normalizeWheelDelta = (event) => {
        if (event.deltaMode === 1) return event.deltaY * 16; // 行
        if (event.deltaMode === 2) return event.deltaY * (window.innerHeight || 800); // 页
        return event.deltaY; // 像素
    };

    // 从事件目标向上查找活动区内第一个、且在当前滚动方向上仍能滚动的容器。
    const resolveActivityScroller = (start, delta) => {
        let node = start instanceof Node ? start : null;
        while (node && node !== shell) {
            if (isScrollableY(node)) {
                const atTop = node.scrollTop <= 0;
                const atBottom = node.scrollTop + node.clientHeight >= node.scrollHeight - 1;
                if (delta < 0 && !atTop) return node;
                if (delta > 0 && !atBottom) return node;
            }
            node = node.parentElement;
        }
        return null;
    };

    shell.addEventListener('wheel', (event) => {
        if (event.ctrlKey) return; // 浏览器缩放手势，放行
        const delta = normalizeWheelDelta(event);
        if (!delta) return;
        const scroller = resolveActivityScroller(event.target, delta);
        if (!scroller) return; // 活动区已到顶/底 → 交还给外层页面滚动
        scroller.scrollTop += delta;
        event.preventDefault();
    }, { passive: false });
}

/** Preserve live activity DOM while changing visual presence and keyboard ownership. */
export function createClassroomActivityPresence(panels, container) {
    let activeKey = '';
    let generation = 0;
    container?.classList.add('cw-activity-presence');
    return (key, focusTarget) => {
        const epoch = ++generation;
        const initial = !activeKey;
        const changed = activeKey !== key;
        activeKey = key;
        const view = container?.ownerDocument.defaultView || window;
        const reduced = view.matchMedia('(prefers-reduced-motion: reduce)').matches;
        const moving = !initial && changed && !reduced && container;
        if (moving) {
            // Begin a reversal from the currently painted height, not the old target.
            container.style.height = `${container.getBoundingClientRect().height}px`;
            container.classList.add('is-switching');
            view.getComputedStyle(container).height;
        }
        const transitions = [];
        panels.forEach((panel, panelKey) => {
            const selected = panelKey === key;
            if (!selected && panel.contains(panel.ownerDocument.activeElement)) focusTarget?.focus({ preventScroll: true });
            panel.inert = !selected;
            panel.setAttribute('aria-hidden', selected ? 'false' : 'true');
            panel.classList.toggle('is-active', selected);
            if (initial) {
                panel.hidden = !selected;
                panel.dataset.uiOverlayState = selected ? 'open' : 'closed';
            } else transitions.push(setOverlayOpen(panel, selected));
        });
        if (moving) {
            container.style.height = `${panels.get(key).getBoundingClientRect().height}px`;
            view.getComputedStyle(container).height;
        }
        if (container?.classList.contains('is-switching')) {
            const heightAnimations = (container.getAnimations?.() || []).filter(animation =>
                Number.isFinite(animation.effect?.getComputedTiming().endTime));
            transitions.push(Promise.allSettled(heightAnimations.map(animation => animation.finished)).then(() => true));
        }
        return Promise.all(transitions).then(results => {
            if (epoch !== generation || results.some(completed => !completed)) return false;
            if (container) {
                container.classList.remove('is-switching');
                container.style.removeProperty('height');
            }
            return true;
        });
    };
}

function initClassroomActivitySidebar() {
    const shell = document.querySelector('[data-classroom-activity-shell]');
    if (!shell) return;

    const activityWorkspaceCommandEventName = 'lanshare:classroom-activity-workspace-command';
    const tabs = Array.from(shell.querySelectorAll('[data-classroom-activity-tab]'));
    const panels = new Map(
        Array.from(shell.querySelectorAll('[data-classroom-activity-panel]'))
            .map((panel) => [panel.dataset.classroomActivityPanel, panel]),
    );
    const showActivity = createClassroomActivityPresence(panels, shell.querySelector('.classroom-activity-panels'));
    initActivityScrollIsolation(shell);

    const tabByKey = new Map(tabs.map((tab) => [tab.dataset.classroomActivityTab, tab]));
    const sectionToKey = new Map(
        tabs.map((tab) => [tab.dataset.classroomActivityTarget, tab.dataset.classroomActivityTab]),
    );
    const liveCountKeys = new Set(['interaction', 'discussion', 'collaboration', 'polls']);
    const counts = new Map();
    let activeActivityKey = '';

    const toCount = (value) => {
        const numeric = Number(value);
        if (!Number.isFinite(numeric) || numeric < 0) return 0;
        return Math.round(numeric);
    };

    const countEls = Array.from(shell.querySelectorAll('[data-classroom-activity-count]'));
    countEls.forEach((element) => {
        const initialCount = toCount(element.textContent);
        counts.set(element.dataset.classroomActivityCount, initialCount);
        element.toggleAttribute('data-empty', initialCount === 0);
        element.hidden = initialCount === 0;
    });

    const setTotal = () => {
        const liveTotal = Array.from(liveCountKeys).reduce((total, key) => total + toCount(counts.get(key)), 0);
        document.querySelectorAll('[data-classroom-activity-total]').forEach((element) => {
            element.textContent = String(liveTotal);
            element.toggleAttribute('data-empty', liveTotal === 0);
            element.hidden = liveTotal === 0;
        });
    };

    const setCount = (key, value, note = '') => {
        if (!key) return;
        const nextCount = toCount(value);
        counts.set(key, nextCount);
        document.querySelectorAll(`[data-classroom-activity-count="${key}"]`).forEach((element) => {
            element.textContent = String(nextCount);
            element.toggleAttribute('data-empty', nextCount === 0);
            element.hidden = nextCount === 0;
        });
        if (note) {
            document.querySelectorAll(`[data-classroom-activity-note="${key}"]`).forEach((element) => {
                element.textContent = note;
            });
        }
        setTotal();
    };

    const hashAliases = new Map([
        ['chat-messages', 'discussion'],
        ['discussion-panel', 'discussion'],
        ['discussion-broadcast-body', 'discussion'],
    ]);

    const resolveKeyFromHash = (hashText) => {
        const targetId = String(hashText || '').replace(/^#/, '').trim();
        if (!targetId) return '';
        if (panels.has(targetId)) return targetId;
        if (hashAliases.has(targetId) && panels.has(hashAliases.get(targetId))) {
            return hashAliases.get(targetId);
        }
        return sectionToKey.get(targetId) || '';
    };

    const focusDiscussionComposer = ({ mentionAi = false } = {}) => {
        const input = document.getElementById('chat-input');
        if (!input) return;
        if (mentionAi && !String(input.value || '').includes('@AI') && !String(input.value || '').includes('@助教')) {
            const prefix = '@AI ';
            input.value = input.value ? `${prefix}${input.value}` : prefix;
            input.dispatchEvent(new Event('input', { bubbles: true }));
        }
        input.focus({ preventScroll: true });
    };

    const openActivity = (key, options = {}) => {
        const normalizedKey = panels.has(key) ? key : (panels.has('discussion') ? 'discussion' : 'interaction');
        activeActivityKey = normalizedKey;
        tabs.forEach((tab) => {
            const isActive = tab.dataset.classroomActivityTab === normalizedKey;
            tab.classList.toggle('is-active', isActive);
            tab.setAttribute('aria-selected', isActive ? 'true' : 'false');
            tab.tabIndex = isActive ? 0 : -1;
        });
        const activeTab = tabByKey.get(normalizedKey);
        const presence = showActivity(normalizedKey, activeTab);
        const targetId = activeTab?.dataset.classroomActivityTarget || '';
        if (options.updateHash !== false && targetId && window.history?.replaceState) {
            window.history.replaceState(null, '', `#${targetId}`);
        }

        if (options.scroll) {
            shell.scrollIntoView({
                block: 'start',
                behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
            });
        }

        presence.then(completed => {
            if (!completed) return;
            window.requestAnimationFrame(() => {
                if (activeActivityKey === normalizedKey) window.dispatchEvent(new Event('resize'));
            });
            // PM visibility uses offsetParent: announce only after outgoing DOM is hidden.
            document.dispatchEvent(new CustomEvent('classroom:activity-visible', { detail: { activity: normalizedKey } }));
        });
    };

    const refreshActiveActivity = () => {
        const key = activeActivityKey || 'interaction';
        if (key === 'interaction') {
            shell.querySelector('[data-interaction-refresh]')?.click();
        } else if (key === 'collaboration') {
            shell.querySelector('[data-collab-refresh]')?.click();
        } else if (key === 'resources') {
            window.fileApp?.refreshFiles?.();
        } else if (key === 'discussion') {
            document.getElementById('chat-input')?.focus({ preventScroll: true });
            window.dispatchEvent(new Event('resize'));
        }
    };

    const handleActivityWorkspaceCommand = (event) => {
        const detail = event instanceof CustomEvent ? event.detail : null;
        const commandType = detail?.type;
        if (commandType === 'open-activity' && detail?.key) {
            openActivity(String(detail.key), {
                updateHash: detail.updateHash !== false,
                scroll: detail.scroll !== false,
            });
        }
        if (commandType === 'focus-active') {
            shell.scrollIntoView({
                block: 'start',
                behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
            });
        }
        if (commandType === 'refresh-active') {
            refreshActiveActivity();
        }
    };

    tabs.forEach((tab) => {
        tab.addEventListener('click', () => {
            openActivity(tab.dataset.classroomActivityTab, {
                updateHash: true,
                scroll: window.innerWidth <= 1180,
            });
        });
        tab.addEventListener('keydown', event => {
            if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
            event.preventDefault();
            const index = tabs.indexOf(tab);
            const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
                : (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
            openActivity(tabs[next].dataset.classroomActivityTab, { updateHash: true, scroll: false });
            tabs[next].focus();
        });
    });

    document.addEventListener('click', (event) => {
        const trigger = event.target.closest('[data-classroom-activity-open]');
        if (!trigger) return;
        openActivity(trigger.dataset.classroomActivityOpen, {
            updateHash: true,
            scroll: true,
        });
    });

    window.addEventListener('hashchange', () => {
        const key = resolveKeyFromHash(window.location.hash);
        if (key) {
            openActivity(key, { updateHash: false, scroll: true });
        }
    });

    window.addEventListener('classroom:activity-counts', (event) => {
        const detail = event.detail || {};
        const nextCounts = detail.counts && typeof detail.counts === 'object' ? detail.counts : detail;
        ['interaction', 'discussion', 'collaboration', 'resources', 'polls'].forEach((key) => {
            if (Object.prototype.hasOwnProperty.call(nextCounts, key)) {
                setCount(key, nextCounts[key], detail.notes?.[key] || detail[`${key}Note`] || '');
            }
        });
    });
    window.addEventListener(activityWorkspaceCommandEventName, handleActivityWorkspaceCommand);

    const applyOpportunityTarget = ({ search = '', hash = '', scroll = true } = {}) => {
        const params = new URLSearchParams(search || '');
        const openAiRaw = String(params.get('open_ai') || '').trim().toLowerCase();
        if (['1', 'true', 'open', 'chat', 'course_question'].includes(openAiRaw)) {
            window.dispatchEvent(new CustomEvent('lanshare:open-ai-course-question', {
                detail: { courseQuestion: openAiRaw === 'course_question' },
            }));
            return true;
        }
        const materialId = Number(params.get('material_id') || 0);
        const offeringId = Number(window.APP_CONFIG?.classOfferingId || 0);
        if (Number.isInteger(materialId) && materialId > 0 && offeringId > 0) {
            window.location.assign(`/materials/view/${materialId}?class_offering_id=${offeringId}${hash || ''}`);
            return true;
        }
        const tabParam = String(params.get('tab') || '').trim();
        const mentionAi = ['1', 'true'].includes(String(params.get('mention_ai') || '').trim().toLowerCase());
        const targetKey = (tabParam && panels.has(tabParam) ? tabParam : '') || resolveKeyFromHash(hash);
        if (!targetKey) return false;
        openActivity(targetKey, { updateHash: true, scroll });
        if (targetKey === 'discussion') {
            window.setTimeout(() => focusDiscussionComposer({ mentionAi }), 60);
        }
        return true;
    };

    window.addEventListener('lanshare:classroom-opportunity-action', (event) => {
        applyOpportunityTarget({
            search: event.detail?.search || '',
            hash: event.detail?.hash || '',
            scroll: true,
        });
    });

    const urlParams = new URLSearchParams(window.location.search);
    const paramMaterialId = Number(urlParams.get('material_id') || 0);
    const paramOfferingId = Number(window.APP_CONFIG?.classOfferingId || 0);
    if (Number.isInteger(paramMaterialId) && paramMaterialId > 0 && paramOfferingId > 0) {
        window.location.replace(`/materials/view/${paramMaterialId}?class_offering_id=${paramOfferingId}${window.location.hash || ''}`);
        return;
    }
    const paramTab = String(urlParams.get('tab') || '').trim();
    const initialMentionAi = ['1', 'true'].includes(String(urlParams.get('mention_ai') || '').trim().toLowerCase());
    const initialKey = (paramTab && panels.has(paramTab) ? paramTab : '') || resolveKeyFromHash(window.location.hash);
    const defaultKey = panels.has('discussion') ? 'discussion' : 'interaction';
    if (initialKey) {
        openActivity(initialKey, { updateHash: false, scroll: Boolean(paramTab || window.location.hash) });
        if (initialKey === 'discussion' && (paramTab === 'discussion' || initialMentionAi || window.location.hash)) {
            window.setTimeout(() => focusDiscussionComposer({ mentionAi: initialMentionAi }), 80);
        }
        if (paramTab || initialMentionAi) {
            try {
                const cleaned = new URL(window.location.href);
                ['tab', 'mention_ai'].forEach((k) => cleaned.searchParams.delete(k));
                window.history.replaceState(window.history.state, '', `${cleaned.pathname}${cleaned.search}${cleaned.hash}`);
            } catch { /* ignore */ }
        }
    } else {
        openActivity(defaultKey, { updateHash: false, scroll: false });
    }
    setTotal();
}

function initAcademicCourseExamPanel(config = window.APP_CONFIG || {}) {
    const panel = document.getElementById('academicCourseExamPanel');
    const messageEl = document.getElementById('academicCourseExamMessage');
    const listEl = document.getElementById('academicCourseExamList');
    const syncBtn = document.getElementById('academicCourseExamSyncBtn');
    if (!panel || !messageEl || !listEl) return;

    let state = config.academicCourseExams || { items: [] };
    const isTeacher = String(config.userInfo?.role || '').trim() === 'teacher';
    const classOfferingId = Number(config.classOfferingId || 0);

    const formatSyncedAt = (value) => {
        const text = String(value || '').replace('T', ' ').slice(0, 16);
        return text || '';
    };

    const render = () => {
        const items = Array.isArray(state.items) ? state.items : [];
        const lastSyncedAt = state.last_synced_at || items.map((item) => item.synced_at || '').sort().pop() || '';
        if (!items.length) {
            messageEl.textContent = isTeacher
                ? '本课堂尚未同步到教务考试。点击同步后，会按课程、教学班和班级组成自动匹配。'
                : '本课堂尚未同步到教务考试。同步后会在这里和时间轴中显示。';
            listEl.innerHTML = '<div data-lq-component="surface" class="lq-surface academic-course-exam-card"><span>暂无本课程考试安排。</span></div>';
            return;
        }
        messageEl.textContent = `已识别 ${items.length} 条考试安排${lastSyncedAt ? `，最近同步 ${formatSyncedAt(lastSyncedAt)}` : ''}。`;
        listEl.innerHTML = items.map((item) => {
            const title = item.course_name || item.course_display_name || item.exam_name || '课程考试';
            const meta = [item.exam_time_text || item.starts_at, item.location, item.teaching_class_name || item.class_composition]
                .filter(Boolean)
                .join(' · ');
            const note = [item.exam_name, item.seat_count ? `座位 ${item.seat_count}` : '', item.exam_student_count ? `考生 ${item.exam_student_count}` : '']
                .filter(Boolean)
                .join(' · ');
            return `
                <article data-lq-component="surface" class="lq-surface academic-course-exam-card">
                    <strong>${escapeHtml(title)}</strong>
                    <span>${escapeHtml(meta || '考试时间地点待教务系统确认')}</span>
                    <small>${escapeHtml(note || '来自教务系统任课教师考试查询')}</small>
                </article>
            `;
        }).join('');
    };

    syncBtn?.addEventListener('click', async () => {
        if (!isTeacher || !classOfferingId) return;
        syncBtn.disabled = true;
        syncBtn.dataset.originalText = syncBtn.dataset.originalText || syncBtn.textContent;
        syncBtn.textContent = '同步中...';
        messageEl.textContent = '正在连接教务系统并同步任课考试安排...';
        try {
            const result = await apiFetch(`/api/manage/classrooms/${classOfferingId}/academic-exams/sync`, {
                method: 'POST',
                silent: true,
            });
            state = result.classroom_exam_status || result.classroomExamStatus || state;
            config.academicCourseExams = state;
            render();
            showToast(result.message || '教务考试信息已同步。', 'success');
            if (Array.isArray(state.items) && state.items.length) {
                window.setTimeout(() => window.location.reload(), 700);
            }
        } catch (error) {
            messageEl.textContent = error.message || '同步教务考试失败，请稍后重试。';
            showToast(error.message || '同步教务考试失败', 'error');
        } finally {
            syncBtn.disabled = false;
            syncBtn.textContent = syncBtn.dataset.originalText || '同步教务考试';
        }
    });

    render();
}

export function initClassroomPage() {
    initCoursePopover();
    initClassroomTopbarMenus();
    initWorkspaceNav();
    initClassroomActivitySidebar();
    initTeachingTimeline();
    initAttendanceAppealsEntry();
    initAttendanceDashboardEntry();
    initLoginAttendanceHistory();
    initAcademicCourseExamPanel();
    initAssignmentClocks({
        onStateChange: timeStates => document.dispatchEvent(new CustomEvent('classroom:assignment-time-states', { detail: timeStates })),
    });
    personalizeClassroomCopy();
    document.addEventListener('classroom:alias-change', (event) => {
        personalizeClassroomCopy(event.detail || {});
    });
}

function initAttendanceAppealsEntry() {
    const teacher = window.APP_CONFIG?.userInfo?.role === 'teacher';
    const offeringId = Number(window.APP_CONFIG?.classOfferingId || 0);
    if (!teacher || !offeringId) return;
    const trigger = document.getElementById('cw-attendance-appeals');
    const countNode = trigger?.querySelector('[data-attendance-appeal-count]') || null;
    let opening = false, countEpoch = 0, poll = null;

    function updateBadge(rawCount) {
        const count = Math.max(0, Number.isFinite(Number(rawCount)) ? Math.floor(Number(rawCount)) : 0);
        if (!trigger) return;
        trigger.dataset.pendingCount = String(count);
        if (countNode) countNode.textContent = count > 99 ? '99+' : String(count);
        if (count > 0) trigger.setAttribute('data-lq-action-tone', 'warning');
        else trigger.removeAttribute('data-lq-action-tone');
        trigger.setAttribute('aria-label', `签到申诉，${count} 条待处理`);
    }

    async function refreshCount(signal) {
        const epoch = ++countEpoch;
        try {
            const data = await apiFetch(`/api/classrooms/${offeringId}/login-attendance/appeals?count_only=1`, { silent: true, signal });
            if (epoch !== countEpoch) return;
            updateBadge(data?.pending_count ?? 0);
        } catch { /* Keep the last known badge count on transient errors. */ }
    }

    async function openAppeals(initialAppealId = null) {
        if (opening) return;
        opening = true;
        if (trigger) trigger.disabled = true;
        try {
            const mod = await import('./login_attendance_appeals.js');
            mod.openAttendanceAppeals({
                classOfferingId: offeringId,
                initialAppealId,
                trigger: trigger || document.activeElement,
                onCountChange: updateBadge,
            });
        } catch (error) {
            showToast(error.message || '签到申诉界面加载失败，请重试。', 'error');
        } finally {
            opening = false;
            if (trigger) trigger.disabled = false;
        }
    }

    if (trigger) {
        trigger.addEventListener('click', () => { void openAppeals(null); });
        document.addEventListener('classroom:attendance-changed', () => { void refreshCount(); });

        const startPoll = () => {
            poll?.dispose();
            poll = createAmbientPoll(signal => refreshCount(signal), {
                intervalMs: 60000,
                timeoutMs: 15000,
                active: () => !document.hidden,
            });
            poll.start(60000);
        };
        startPoll();
        window.addEventListener('pagehide', () => poll?.dispose());
        window.addEventListener('pageshow', event => { if (event.persisted) { void refreshCount(); startPoll(); } });
    }

    const params = new URLSearchParams(window.location.search);
    const parseId = name => {
        const raw = params.get(name) || '';
        return /^[1-9]\d*$/.test(raw) && Number.isSafeInteger(Number(raw)) ? Number(raw) : null;
    };
    const intent = resolveAttendanceLink(window.location.search);
    const deepAppealId = (intent.kind === 'valid' && intent.appeal_id)
        ? intent.appeal_id
        : (params.get('attendance_dashboard') === '1' ? (parseId('smart_appeal_id') || parseId('appeal_id')) : null)
        || (params.get('attendance_appeals') === '1' ? (parseId('appeal_id') || parseId('smart_appeal_id')) : null);
    if (deepAppealId || params.get('attendance_appeals') === '1') {
        void openAppeals(deepAppealId);
    }
}

function initLoginAttendanceHistory() {
    const trigger=document.getElementById('cw-attendance-history');
    const intent=resolveAttendanceLink(window.location.search);
    const teacher=window.APP_CONFIG?.userInfo?.role==='teacher';
    let opening=false;
    async function openHistory(deep=false){
        if(!teacher||opening)return;opening=true;if(trigger)trigger.disabled=true;
        try{
            if(deep){const mod=await import('./login_attendance.js');mod.openLoginAttendance({classOfferingId:window.APP_CONFIG.classOfferingId,session:null,userRole:'teacher',trigger:trigger||document.activeElement,historyOnly:true,attendanceId:intent.attendance_id,studentId:intent.student_id,appealId:intent.appeal_id});}
            else{const mod=await import('./login_attendance_history.js');mod.openAttendanceHistory({classOfferingId:window.APP_CONFIG.classOfferingId,trigger});}
        }catch(error){showToast(error.message||'历史点名加载失败，请重试。','error');}
        finally{opening=false;if(trigger)trigger.disabled=false;}
    }
    trigger?.addEventListener('click',()=>openHistory());
    if(intent.kind==='valid'&&intent.history_only){if(teacher){if(!intent.appeal_id)void openHistory(true);}else showToast('此历史记录入口仅供任课教师使用。','error');}
}


// React owns the subscriptions. Do not instantiate either bridge on page load.
export function mountClassroomSurface(signal) {
    const byId = id => document.getElementById('ce-' + id);
    const root = byId('surface');
    if (!root || window.top !== window || signal.aborted) return;
    const panel = root.querySelector('section');
    const layers = getLayerSystem(document);
    const open = byId('surface-open'), interaction = byId('surface-interaction');
    const status = byId('surface-state'), connect = byId('surface-connect');
    const back = byId('surface-focus'), cancel = byId('surface-cancel');
    const reminder = byId('return');
    for (const action of [open,interaction,cancel]) {
        if (!action) continue;
        if (action !== open || !action.dataset.lesson) action.hidden = true;
        delete action.dataset.ceInitial;
    }
    const offering = Number(root.dataset.offering);
    const desktop = /Windows/.test(navigator.userAgent) && !/Android|Mobile/.test(navigator.userAgent);
    const api = () => import('./classecho_companion.js');
    const on = (node,event,handler) => node?.addEventListener(event,handler,{signal});
    let selected, layer, operation, pending, generation = 0, connected = false;
    const receipts = new Map();
    const url = new URL(location.href);
    let requested = url.searchParams.get('ce_return') === '1' ? Number(url.searchParams.get('session_id')) : 0;
    if (requested) {
        url.searchParams.delete('ce_return');
        history.replaceState(history.state,'',url);
    }
    const scope = () => ({offering,lesson:selected.id,page:root.dataset.page});
    const report = text => {status.textContent = text;};
    const search = byId('lesson-search'), term = byId('lesson-term'), find = byId('lesson-find');
    const results = byId('lesson-results'), quote = byId('lesson-quote'), next = byId('lesson-next');
    let matches = [], position = 0, expiry = 0;
    function clearQuote(reset = false) {
        clearTimeout(expiry);
        matches = [];
        position = 0;
        results.hidden = true;
        quote.textContent = byId('lesson-position').textContent = '';
        if (reset) { term.value = ''; search.open = false; }
    }
    function renderQuote() {
        const item = matches[position];
        byId('lesson-position').textContent = (position + 1) + '/' + matches.length + ' · ' +
            item.title + (item.page ? ' · 第 ' + item.page + ' 页' : ' · 第 ' + (item.citation.ordinal + 1) + ' 段');
        quote.textContent = item.text;
        results.hidden = false;
        next.hidden = matches.length < 2;
        report(desktop ? '核对后只将这一段带到课声。' : '课件原文，可在本页核对。');
        controls();
    }
    async function lookup() {
        if (!layer || !selected || operation || !document.hasFocus() || document.hidden) return;
        const query = term.value.trim();
        clearQuote();
        if (query.length < 2) { report('请输入至少两个字。'); term.focus(); controls(); return; }
        const active = ++generation, ctl = operation = new AbortController();
        const body = {...scope(),query};
        report('正在查本课材料…');
        controls();
        let bridge;
        try {
            bridge = await api();
            if (active !== generation) return;
            const response = await bridge.surfacePost('search',body,ctl.signal);
            if (active !== generation || document.hidden || !search.open) return;
            matches = response.quotes.slice(0,3);
            if (!matches.length) { report('本课未找到可引用的原文，请换个关键词。'); return; }
            renderQuote();
            expiry = setTimeout(() => {
                clearQuote();
                if (!operation) { controls(); report('来源已失效，请重新检索。'); }
            }, 60000);
        } catch (error) {
            if (active === generation) report(error.message === 'expired' ? '请先在课声主持本课，再查原文。' :
                bridge?.surfaceMessage(error) || '暂时无法检索，请重试。');
        } finally {
            if (active === generation) {
                operation = null;
                controls();
                (matches.length ? quote : term).focus({preventScroll:false});
            }
        }
    }
    on(find,'click',event=>{if (event.isTrusted) void lookup();});
    on(term,'keydown',event=>{
        if (event.isTrusted && !event.isComposing && event.key === 'Enter') {
            event.preventDefault();
            if (!event.repeat) void lookup();
        }
    });
    on(term,'input',()=>{ clearQuote(); controls(); });
    on(next,'click',()=>{if (!operation && matches.length) {position = (position+1)%matches.length; renderQuote();}});
    on(search,'toggle',()=>{if (!search.open) { clearQuote(); controls(); }});
    function layout() {
        const view = window.visualViewport;
        const zoom = document.body.currentCSSZoom || Number(getComputedStyle(document.body).zoom) || 1;
        const height = (view?.height || innerHeight) / zoom;
        const small = (view?.width || innerWidth) / zoom < 640;
        root.style.setProperty('--ce-height',height + 'px');
        root.style.setProperty('--ce-top',(view?.offsetTop || 0) / zoom + 'px');
        root.dataset.lqDialog = small ? 'sheet' : 'drawer';
        panel.classList.toggle('lq-sheet--bottom',small);
        panel.classList.toggle('lq-drawer',!small);
        root.toggleAttribute('data-low',height < 390);
    }
    function controls() {
        const busy = Boolean(operation);
        const unresolved = receipts.has(selected?.id);
        search.hidden = unresolved || search.hasAttribute('data-unavailable');
        term.disabled = find.disabled = next.disabled = busy;
        status.setAttribute('aria-busy',String(busy));
        back.hidden = busy;
        cancel.hidden = !busy;
        connect.hidden = busy || (!desktop && !unresolved) || (connected && !matches.length);
        for (const [btn,label] of [[connect, unresolved ? '查询结果' : matches.length ? '引用到本课' : '打开助教'],
            [back,desktop ? '回到互动' : '进入网页互动']]) {
            btn.querySelector('.lq-btn__label').textContent = label;
            btn.setAttribute('aria-label',label);
        }
        if (busy) cancel.focus({preventScroll:true});
        else if (layer && (document.activeElement === cancel || document.activeElement?.hidden ||
                 document.activeElement === document.body)) status.focus({preventScroll:true});
    }
    function interrupt() {
        ++generation;
        pending?.abort();
        pending = null;
        operation?.abort();
        operation = null;
    }
    const close = () => layer ? layers.close(layer,'programmatic') : Promise.resolve();
    async function showInteraction() {
        const id = selected?.id;
        await close();
        if (signal.aborted || document.hidden || !selected || selected.id !== id) return;
        const detail = {done:null};
        document.dispatchEvent(new CustomEvent('classecho:leave-detail',{detail}));
        await detail.done;
        if (signal.aborted || document.hidden || selected?.id !== id) return;
        window.dispatchEvent(new CustomEvent('lanshare:classroom-activity-workspace-command',{
            detail:{type:'open-activity',key:'interaction',updateHash:false,scroll:true}
        }));
        if (!reminder.hidden) reminder.scrollIntoView({block:'nearest'});
        (reminder.hidden ? interaction : byId('return-check'))?.focus({preventScroll:true});
    }
    function reveal(event) {
        if (!event.isTrusted || layer || !selected || !document.hasFocus()) return;
        if (event.currentTarget === open && Number(open.dataset.lesson) !== selected.id) return;
        const trigger = event.currentTarget;
        if (pending) interrupt();
        connected = false;
        byId('surface-lesson').textContent = selected.label;
        report(receipts.has(selected.id) ? '上次连接结果待核对，请先查询。' :
            desktop ? '在课声中打开本课助教。网页里的输入会保留。' : '当前设备可直接使用网页互动。');
        layout();
        controls();
        layers.getPortalHost({trigger}).appendChild(root);
        const observer = new ResizeObserver(layout);
        observer.observe(document.body);
        const finish = () => {clearQuote(true);observer.disconnect();layer = null;};
        layer = layers.open(root,{type:'modal',surface:panel,trigger,initialFocus:connect.hidden ? back : connect,
            onCloseRequested:interrupt,onClose:finish,onDestroy:()=>{interrupt();finish();}});
    }
    async function run(intent) {
        if (!layer || operation || !selected || !document.hasFocus() || document.hidden) return;
        const body = scope(), id = body.lesson;
        const links = new URLSearchParams(location.search).getAll('session_id');
        if (links.length && (links.length !== 1 || links[0] !== String(id))) {
            connected = false;
            report('课次已切换，请从当前课次的链接重新进入。');
            return;
        }
        const active = ++generation;
        const controller = operation = new AbortController();
        const current = () => active === generation && !controller.signal.aborted;
        const receipt = receipts.get(id);
        controls();
        report(receipt ? '正在查询结果…' : '正在连接课声…');
        let bridge;
        try {
            bridge = await api();
            if (!current()) return;
            if (receipt) {
                const reply = await bridge.surfacePost('status',receipt,controller.signal);
                if (!current()) return;
                if (reply.state !== 'reserved') receipts.delete(id);
                report(reply.state === 'redeemed' ? '本机已核销，请在课声确认窗口状态。' :
                    reply.state === 'cancelled' ? '本次连接已取消。' : '仍在等待本机核对，请稍后查询。');
                return;
            }
            const citation = intent === 'openAssistant' && search.open ? matches[position]?.citation : null;
            const result = await bridge.surfaceAction(body,intent,controller.signal,
                text=>{if (current()) report(text);},
                ticket=>{if (current()) { if (ticket) receipts.set(id,ticket); else receipts.delete(id); }},citation);
            if (!current()) return;
            if (result === 'located') return showInteraction();
            connected = true;
            clearQuote(true);
            report(citation ? '已打开助教，请在课声核对引用。' : '已打开本课助教。录制和发布仍由你确认。');
        } catch (error) {
            if (!current()) return;
            if (['expired','changed','denied'].includes(error.message)) clearQuote();
            if (error.message === 'expired') receipts.delete(id);
            connected = false;
            report(receipts.has(id) ? '连接结果待核对，请先查询。' :
                bridge?.surfaceMessage(error) || '组件加载失败，请检查网络后重试。');
        } finally {
            if (current()) {
                operation = null;
                controls();
                if (document.hasFocus()) status.focus({preventScroll:true});
            }
        }
    }

    async function checkReturn() {
        if (!requested || requested !== selected?.id || pending || operation || layer ||
            document.hidden || !document.hasFocus()) return;
        const body = scope(), active = generation;
        const controller = pending = new AbortController();
        const current = () => !controller.signal.aborted && active === generation && !document.hidden;
        try {
            const bridge = await api();
            if (!current()) return;
            const result = await bridge.surfacePost('pending',body,controller.signal);
            if (!current()) return;
            requested = 0;
            if (result.state !== 'located') return;
            reminder.hidden = false;
            reminder.querySelector('span').textContent = '已回到本课 · 请核对草稿，返回不会自动发布';
            if (document.hasFocus()) await showInteraction();
        } catch {
            if (!current()) return;
            reminder.hidden = false;
            reminder.querySelector('span').textContent = '未能核对返回请求，请检查网络与登录身份。';
        } finally { if (pending === controller) pending = null; }
    }
    function select(session) {
        const id = Number(session?.id);
        const allowed = Number.isSafeInteger(id) && id > 0 && !session.is_home_entry && !session.is_academic_exam &&
            !['home','academic_exam'].includes(session.entry_type) &&
            !['canceled','cancelled','suspended'].includes(session.schedule_status);
        if (allowed && selected?.id === id) return;
        interrupt();
        if (selected) requested = 0;
        void close();
        reminder.hidden = true;
        const order = session?.order_index || session?.orderIndex;
        selected = allowed ? {id,label:session.session_number_label || (order ? '第 ' + order + ' 次课堂' : '当前课次')} : null;
        root.dataset.lesson = selected ? String(id) : '';
        interaction.hidden = !selected;
        if (selected) void checkReturn();
    }
    on(open,'click',reveal);
    on(interaction,'click',reveal);
    on(byId('surface-close'),'click',close);
    on(connect,'click',event=>{if (event.isTrusted) void run('openAssistant');});
    on(back,'click',event=>{
        if (!event.isTrusted || operation) return;
        if (connected) void run('focusInteraction');
        else void showInteraction();
    });
    on(cancel,'click',async ()=>{
        if (!operation) return;
        const id = selected.id, receipt = receipts.get(id);
        interrupt();
        const stamp = generation;
        controls();
        report(receipt ? '已停止等待，正在核对本机结果…' : '已停止连接。');
        status.focus({preventScroll:true});
        if (!receipt) return;
        try {
            const result = await (await api()).surfacePost('cancel',receipt);
            if (stamp !== generation) return;
            receipts.delete(id);
            controls();
            report(result.state === 'redeemed' ? '本机已核销，请在课声确认。' : '本次连接已取消。');
        } catch { if (stamp === generation) report('结果待核对，请先查询。'); }
    });
    on(byId('return-dismiss'),'click',()=>{
        requested = 0;
        reminder.hidden = true;
        interaction.focus({preventScroll:true});
    });
    on(byId('return-check'),'click',()=>{
        if (requested) return void checkReturn();
        const accepted = document.getElementById('interaction-panel')?.dispatchEvent(new CustomEvent('classecho:review', {cancelable:true}));
        if (accepted === false || document.querySelector('#interaction-panel [data-interaction-create-form]')) reminder.hidden = true;
        else reminder.querySelector('span').textContent = '请刷新互动区，核对本课的发起权限。';
    });
    on(document,'classroom:session-selected',event=>select(event.detail));
    on(window,'classecho:return',event=>{
        if (event.detail !== selected?.id) return;
        requested = event.detail;
        void checkReturn();
    });
    const pause = () => {interrupt();void close();};
    on(window,'pagehide',pause);
    on(window,'pageshow',checkReturn);
    on(window,'focus',checkReturn);
    on(document,'visibilitychange',()=>document.hidden ? pause() : checkReturn());
    for (const viewport of [window,window.visualViewport]) on(viewport,'resize',()=>{if (layer) layout();});
    on(window.visualViewport,'scroll',()=>{if (layer) layout();});
    signal.addEventListener('abort',pause,{once:true});
    select(window.LANSHARE_SELECTED_CLASSROOM_SESSION);
}
