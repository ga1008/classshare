import { apiFetch } from './api.js';
import { getLayerSystem } from './lq/layer.js';
import { enhanceDropdowns } from './lq/dropdown.js';
import { componentMarkup } from './lq/components.js';
import { iconMarkup } from './lq/icons.js';
import { openProjectTopics } from './project_topics.js';
import { showToast, escapeHtml, formatSize, formatDate } from './ui.js';

const SCORE_OPTIONS = [5, 4, 3, 2, 1];
const DETAIL_TABS = [
    { key: 'members', label: '成员' },
    { key: 'files', label: '文件' },
    { key: 'submission', label: '成果' },
    { key: 'reviews', label: '互评' },
];

function normalizeId(value) {
    const text = String(value ?? '').trim();
    return text || '';
}

function selectGroup(snapshot, selectedId) {
    const groups = snapshot?.groups || [];
    if (!groups.length) return null;
    const exact = groups.find((group) => String(group.id) === String(selectedId));
    if (exact) return exact;
    return groups.find((group) => group.my_membership) || groups[0];
}

function assignmentOptions(snapshot, selected = '') {
    const options = [`<option value="">不绑定具体任务</option>`];
    (snapshot.assignments || []).forEach((item) => {
        options.push(`<option value="${escapeHtml(item.id)}"${String(item.id) === String(selected) ? ' selected' : ''}>${escapeHtml(item.title)}</option>`);
    });
    return options.join('');
}

function studentOptions(snapshot, selected = '') {
    return (snapshot.students || [])
        .map((student) => `<option value="${student.id}"${String(student.id) === String(selected) ? ' selected' : ''}>${escapeHtml(student.name)}${student.student_id_number ? ` · ${escapeHtml(student.student_id_number)}` : ''}</option>`)
        .join('');
}

function scoreSelect(name, label) {
    return `
        <label class="collaboration-form-field">
            <span>${label}</span>
            <select data-lq-dropdown data-lq-component="select" class="lq-select" name="${name}" required>
                ${SCORE_OPTIONS.map((score) => `<option value="${score}">${score} 分</option>`).join('')}
            </select>
        </label>
    `;
}

function statusLabel(group) {
    if (group.status === 'archived') return '已归档';
    if (group.join_policy === 'open') return '开放加入';
    if (group.join_policy === 'teacher_assigned') return '教师分配';
    return '锁定';
}

function normalizeDetailTab(value) {
    const key = normalizeId(value);
    return DETAIL_TABS.some((item) => item.key === key) ? key : 'members';
}

function detailTabCount(group, key) {
    if (key === 'members') return group.member_count || 0;
    if (key === 'files') return group.file_count || 0;
    if (key === 'submission') return group.submission_count || 0;
    if (key === 'reviews') return (group.peer_reviews || []).length;
    return 0;
}

function dispatchActivitySidebarCounts(snapshot) {
    const schemes = snapshot?.schemes || [];
    const myGroups = (snapshot?.my_groups || []).filter((group) => !group.is_history);
    const invitations = snapshot?.my_invitations || [];
    const role = snapshot?.role;
    const schemeCount = role === 'teacher'
        ? schemes.filter((scheme) => !scheme.is_history).length
        : schemes.filter((scheme) => scheme.my_group_id).length;
    const count = Math.max(0, myGroups.length + invitations.length + schemeCount);
    const notes = [];
    if (invitations.length) notes.push(`${invitations.length} 个邀请`);
    if (myGroups.length) notes.push(`${myGroups.length} 个分组`);
    if (schemeCount) notes.push(role === 'teacher' ? `${schemeCount} 个方案` : `${schemeCount} 个随机组`);
    window.dispatchEvent(new CustomEvent('classroom:activity-counts', {
        detail: {
            counts: { collaboration: count },
            notes: { collaboration: notes.length ? notes.join(' / ') : '暂无协作待办' },
        },
    }));
}

function renderGroupCard(group, selectedGroup) {
    const isSelected = selectedGroup && String(selectedGroup.id) === String(group.id);
    const title = group.assignment_title || '自主学习小组';
    return `
        <article class="collaboration-group-card${isSelected ? ' is-selected' : ''}" data-collab-group-card="${group.id}">
            <button data-lq-component="button" type="button" data-lq-shape="surface" class="lq-btn lq-btn--sm lq-btn--glass collaboration-group-card__body" data-collab-select-group="${group.id}">
                <span class="collaboration-group-card__status">${escapeHtml(statusLabel(group))}</span>
                <strong>${escapeHtml(group.name)}</strong>
                <small>${escapeHtml(title)}</small>
                <p>${escapeHtml(group.description || '这个小组还没有补充说明。')}</p>
                <span class="collaboration-group-card__meta">${group.member_count}/${group.max_members} 人 · 文件 ${group.file_count} · 成果 ${group.submission_count}</span>
            </button>
            <div class="collaboration-group-card__actions">
                ${group.can_join ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-primary lq-btn--prominent btn-sm" data-collab-join="${group.id}">加入</button>` : ''}
                ${group.can_leave ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm" data-collab-leave="${group.id}">退出</button>` : ''}
            </div>
        </article>
    `;
}

function renderGroupList(snapshot, selectedGroup) {
    const groups = snapshot.groups || [];
    if (!groups.length) {
        return `
            <div class="collaboration-empty">
                <strong>还没有小组</strong>
                <p>${snapshot.role === 'teacher' ? '先创建一个小组，或让学生发起开放小组。' : '可以先发起一个学习小组，也可以等待教师分配。'}</p>
            </div>
        `;
    }
    const mine = groups.filter((group) => group.my_membership || snapshot.role === 'teacher');
    const joinable = groups.filter((group) => group.can_join);
    return `
        <div class="collaboration-group-list">
            <div class="collaboration-group-list__head">
                <div>
                    <strong>${snapshot.role === 'teacher' ? '课堂小组' : '我的协作'}</strong>
                    <span>${mine.length} 个可查看小组</span>
                </div>
            </div>
            <div class="collaboration-group-grid">
                ${(mine.length ? mine : groups).map((group) => renderGroupCard(group, selectedGroup)).join('')}
            </div>
            ${joinable.length ? `
                <div class="collaboration-joinable">
                    <strong>可加入小组</strong>
                    <div class="collaboration-group-grid">
                        ${joinable.map((group) => renderGroupCard(group, selectedGroup)).join('')}
                    </div>
                </div>
            ` : ''}
        </div>
    `;
}

function renderMembers(snapshot, group) {
    const currentRole = snapshot.role;
    const canRemove = Boolean(group.can_remove_members);
    const removeButton = (member) => {
        if (!canRemove) return '';
        // A student owner cannot remove themselves (they are the group leader).
        if (currentRole !== 'teacher' && member.is_leader) return '';
        return `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass collaboration-member-remove" data-collab-remove-member="${group.id}" data-student-id="${member.student_id}" aria-label="移出${escapeHtml(member.name)}">移出</button>`;
    };
    const members = (group.members || []).map((member) => `
        <span class="collaboration-member-pill${member.member_role === 'leader' ? ' is-leader' : ''}">
            <strong>${escapeHtml(member.name)}</strong>
            <small>${member.member_role === 'leader' ? '组长' : '成员'}</small>
            ${removeButton(member)}
        </span>
    `).join('');

    return `
        <section data-lq-component="surface" class="lq-surface collaboration-detail-card">
            <div class="collaboration-detail-card__head">
                <div>
                    <strong>成员与分工</strong>
                    <span>${group.member_count}/${group.max_members} 人</span>
                </div>
            </div>
            <div class="collaboration-member-list">
                ${members || '<span class="collaboration-muted">暂时没有成员。</span>'}
            </div>
            ${snapshot.role === 'teacher' && group.can_manage ? `
                <form class="collaboration-inline-form" data-collab-add-member="${group.id}">
                    <select aria-label="添加组员" data-lq-dropdown data-lq-component="select" class="lq-select" name="student_id" required>
                        <option value="">选择学生加入小组</option>
                        ${studentOptions(snapshot)}
                    </select>
                    <button data-lq-component="button" type="submit" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm">加入</button>
                </form>
            ` : ''}
        </section>
    `;
}

function renderFiles(group) {
    const files = group.files || [];
    return `
        <section data-lq-component="surface" class="lq-surface collaboration-detail-card">
            <div class="collaboration-detail-card__head">
                <div>
                    <strong>组内文件</strong>
                    <span>${group.file_count} 个证据材料</span>
                </div>
            </div>
            <div class="collaboration-file-list">
                ${files.length ? files.map((file) => `
                    <a class="collaboration-file-row" href="${escapeHtml(file.download_url)}">
                        <span class="collaboration-file-icon" aria-hidden="true"></span>
                        <span>
                            <strong>${escapeHtml(file.name)}</strong>
                            <small>${escapeHtml(file.uploaded_by_name || '成员')} · ${formatSize(file.file_size)} · ${formatDate(file.created_at)}</small>
                        </span>
                    </a>
                `).join('') : '<p class="collaboration-muted">还没有上传组内文件。</p>'}
            </div>
            ${group.can_upload ? `
                <form class="collaboration-upload-form" data-collab-upload="${group.id}">
                    <label class="collaboration-file-drop">
                        <input data-lq-component="file" class="lq-native-file" type="file" name="file" required>
                        <span>选择文件</span>
                        <small>实验截图、报告草稿、项目代码压缩包等，单个不超过 100MB。</small>
                    </label>
                    <input data-lq-component="input" class="lq-input" type="text" name="description" placeholder="文件说明，可选">
                    <button data-lq-component="button" type="submit" class="lq-btn lq-btn--sm btn btn-primary lq-btn--prominent btn-sm">上传</button>
                </form>
            ` : ''}
        </section>
    `;
}

function renderSubmissions(snapshot, group) {
    const submissions = group.submissions || [];
    const latest = submissions[0] || {};
    return `
        <section data-lq-component="surface" class="lq-surface collaboration-detail-card">
            <div class="collaboration-detail-card__head">
                <div>
                    <strong>组长提交</strong>
                    <span>${submissions.length ? `最近更新 ${formatDate(latest.updated_at)}` : '尚未提交'}</span>
                </div>
            </div>
            ${submissions.length ? `
                <div class="collaboration-submission-list">
                    ${submissions.map((item) => `
                        <article class="collaboration-submission-row">
                            <strong>${escapeHtml(item.title || '小组成果')}</strong>
                            <small>${escapeHtml(item.assignment_title || '自主成果')} · ${formatDate(item.updated_at)}</small>
                            <p>${escapeHtml(item.summary_md || '暂无说明')}</p>
                            ${item.final_file_name ? `<span>最终文件：${escapeHtml(item.final_file_name)}</span>` : ''}
                            ${item.blog_url ? `<a class="path-source-link" href="${escapeHtml(item.blog_url)}">打开博客草稿</a>` : ''}
                        </article>
                    `).join('')}
                </div>
            ` : '<p class="collaboration-muted">组长可以在这里整理最终说明和归档文件。</p>'}
            ${group.can_submit ? `
                <form class="collaboration-submission-form" data-collab-submit-work="${group.id}">
                    <input data-lq-component="input" class="lq-input" type="text" name="title" value="${escapeHtml(latest.title || group.name)}" placeholder="成果标题" required>
                    <select aria-label="关联作业" data-lq-dropdown data-lq-component="select" class="lq-select" name="assignment_id">
                        ${assignmentOptions(snapshot, latest.assignment_id || group.assignment_id)}
                    </select>
                    <select aria-label="成果文件" data-lq-dropdown data-lq-component="select" class="lq-select" name="final_file_id">
                        <option value="">不指定最终文件</option>
                        ${(group.files || []).map((file) => `<option value="${file.id}"${String(file.id) === String(latest.final_file_id || '') ? ' selected' : ''}>${escapeHtml(file.name)}</option>`).join('')}
                    </select>
                    <textarea data-lq-component="textarea" class="lq-textarea" name="summary_md" rows="4" placeholder="写清楚本组完成了什么、谁负责了什么、还有什么待改进">${escapeHtml(latest.summary_md || '')}</textarea>
                    <div class="collaboration-submission-actions">
                        <button data-lq-component="button" type="submit" class="lq-btn lq-btn--sm btn btn-primary lq-btn--prominent btn-sm">保存成果</button>
                        ${latest.id ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm" data-collab-blog-draft="${group.id}" data-submission-id="${latest.id}">${latest.blog_url ? '更新博客草稿入口' : '生成博客草稿'}</button>` : ''}
                    </div>
                </form>
            ` : ''}
        </section>
    `;
}

function renderPeerReviews(snapshot, group) {
    if (snapshot.role === 'teacher') {
        return `
            <section data-lq-component="surface" class="lq-surface collaboration-detail-card">
                <div class="collaboration-detail-card__head">
                    <div>
                        <strong>互评概览</strong>
                        <span>${(group.peer_reviews || []).length} 条评价</span>
                    </div>
                </div>
                <div class="collaboration-peer-summary">
                    ${(group.peer_summary || []).map((item) => `
                        <div>
                            <span>${escapeHtml(item.name)}</span>
                            <strong>${item.average_score || '--'}</strong>
                            <small>${item.review_count} 条</small>
                        </div>
                    `).join('') || '<p class="collaboration-muted">学生还没有提交互评。</p>'}
                </div>
                <div class="collaboration-review-list">
                    ${(group.peer_reviews || []).slice(0, 8).map((review) => `
                        <article>
                            <strong>${escapeHtml(review.reviewer_name)} → ${escapeHtml(review.reviewee_name)}</strong>
                            <small>平均 ${review.average_score} 分 · ${formatDate(review.updated_at)}</small>
                            <p>${escapeHtml(review.comment || '未填写文字反馈')}</p>
                        </article>
                    `).join('')}
                </div>
            </section>
        `;
    }

    const currentUserId = Number(window.APP_CONFIG?.userInfo?.id || 0);
    const reviewTargets = (group.members || []).filter((member) => Number(member.student_id) !== currentUserId);
    return `
        <section data-lq-component="surface" class="lq-surface collaboration-detail-card">
            <div class="collaboration-detail-card__head">
                <div>
                    <strong>同伴互评</strong>
                    <span>${group.can_review ? '给组员留下可执行反馈' : '需要至少两名成员'}</span>
                </div>
            </div>
            <div class="collaboration-review-list">
                ${(group.peer_reviews || []).map((review) => `
                    <article>
                        <strong>${escapeHtml(review.reviewer_name)} → ${escapeHtml(review.reviewee_name)}</strong>
                        <small>平均 ${review.average_score} 分 · ${formatDate(review.updated_at)}</small>
                        <p>${escapeHtml(review.comment || '已完成评分')}</p>
                    </article>
                `).join('') || '<p class="collaboration-muted">还没有互评记录。</p>'}
            </div>
            ${group.can_review ? `
                <form class="collaboration-review-form" data-collab-peer-review="${group.id}">
                    <label class="collaboration-form-field">
                        <span>评价对象</span>
                        <select data-lq-dropdown data-lq-component="select" class="lq-select" name="reviewee_student_id" required>
                            <option value="">选择组员</option>
                            ${reviewTargets.map((member) => `<option value="${member.student_id}">${escapeHtml(member.name)}</option>`).join('')}
                        </select>
                    </label>
                    <div class="collaboration-score-grid">
                        ${scoreSelect('responsibility_score', '责任投入')}
                        ${scoreSelect('collaboration_score', '协作沟通')}
                        ${scoreSelect('quality_score', '贡献质量')}
                    </div>
                    <textarea data-lq-component="textarea" class="lq-textarea" name="comment" rows="3" placeholder="写一句具体反馈：对方做得好的地方、可以继续改进的地方"></textarea>
                    <label class="collaboration-checkbox">
                        <input data-lq-component="checkbox" class="lq-checkbox" type="checkbox" name="share_with_reviewee" value="1">
                        <span>允许对方看到这条文字反馈</span>
                    </label>
                    <button data-lq-component="button" type="submit" class="lq-btn lq-btn--sm btn btn-primary lq-btn--prominent btn-sm">提交互评</button>
                </form>
            ` : ''}
        </section>
    `;
}

function renderCreateForm(snapshot, open) {
    if (!open) return '';
    const isTeacher = snapshot.role === 'teacher';
    return `
        <section data-lq-component="surface" class="lq-surface collaboration-create-panel">
            <div class="collaboration-detail-card__head">
                <div>
                    <strong>${isTeacher ? '创建课堂小组' : '发起学习小组'}</strong>
                    <span>${isTeacher ? '可直接分配成员与组长' : '先创建开放小组，再邀请同学加入'}</span>
                </div>
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass collaboration-close-btn" data-collab-create-close aria-label="关闭">×</button>
            </div>
            <form class="collaboration-create-form" data-collab-create-form>
                <input data-lq-component="input" class="lq-input" name="name" type="text" placeholder="小组名称，例如：网络实验 A 组" required maxlength="60">
                <select aria-label="关联作业" data-lq-dropdown data-lq-component="select" class="lq-select" name="assignment_id">${assignmentOptions(snapshot)}</select>
                <textarea data-lq-component="textarea" class="lq-textarea" name="description" rows="3" placeholder="小组目标、分工建议或约定"></textarea>
                <div class="collaboration-form-row">
                    <label class="collaboration-form-field">
                        <span>人数上限</span>
                        <input data-lq-component="input" class="lq-input" name="max_members" type="number" min="2" max="${snapshot.limits?.max_group_members || 12}" value="6">
                    </label>
                    ${isTeacher ? `
                        <label class="collaboration-form-field">
                            <span>加入方式</span>
                            <select data-lq-dropdown data-lq-component="select" class="lq-select" name="join_policy">
                                <option value="teacher_assigned">教师分配</option>
                                <option value="open">开放加入</option>
                                <option value="locked">锁定</option>
                            </select>
                        </label>
                    ` : ''}
                </div>
                ${isTeacher ? `
                    <label class="collaboration-form-field">
                        <span>初始成员</span>
                        <select data-lq-dropdown data-lq-component="select" class="lq-select" name="member_student_ids" multiple size="6">${studentOptions(snapshot)}</select>
                    </label>
                    <label class="collaboration-form-field">
                        <span>组长</span>
                        <select data-lq-dropdown data-lq-component="select" class="lq-select" name="leader_student_id">
                            <option value="">稍后指定</option>
                            ${studentOptions(snapshot)}
                        </select>
                    </label>
                ` : ''}
                <button data-lq-component="button" type="submit" class="lq-btn lq-btn--sm btn btn-primary lq-btn--prominent btn-sm">${isTeacher ? '创建小组' : '发起小组'}</button>
            </form>
        </section>
    `;
}

function renderDetailTabs(group, activeTab) {
    return `
        <div data-lq-component="tab" class="lq-tabs__list collaboration-detail-tabs" role="tablist" aria-label="小组工作区">
            ${DETAIL_TABS.map((tab) => `
                <button data-lq-component="button"
                    type="button"
                    class="lq-btn lq-btn--sm lq-btn--glass collaboration-detail-tab${activeTab === tab.key ? ' is-active' : ''}"
                    data-collab-detail-tab="${tab.key}"
                    role="tab"
                    aria-selected="${activeTab === tab.key ? 'true' : 'false'}"
                >
                    <span>${tab.label}</span>
                    <strong>${detailTabCount(group, tab.key)}</strong>
                </button>
            `).join('')}
        </div>
    `;
}

function renderDetailPanel(snapshot, group, activeTab) {
    if (activeTab === 'files') return renderFiles(group);
    if (activeTab === 'submission') return renderSubmissions(snapshot, group);
    if (activeTab === 'reviews') return renderPeerReviews(snapshot, group);
    return renderMembers(snapshot, group);
}

function renderDetail(snapshot, group, activeTab = 'members') {
    if (!group) {
        return `
            <aside class="collaboration-detail">
                <div class="collaboration-empty" data-explain data-explain-title="小组详情" data-explain-text="小组的成员、文件、成果和互评会在这里展开。">
                    <strong>选择一个小组</strong>
                </div>
            </aside>
        `;
    }
    const normalizedTab = normalizeDetailTab(activeTab);
    return `
        <aside class="collaboration-detail">
            <div class="collaboration-detail-hero">
                <span>${escapeHtml(statusLabel(group))}</span>
                <strong>${escapeHtml(group.name)}</strong>
                <p>${escapeHtml(group.assignment_title || '未绑定具体任务')}</p>
            </div>
            <div class="collaboration-detail-summary" aria-label="小组概览">
                <div><span>成员</span><strong>${group.member_count || 0}/${group.max_members || 0}</strong></div>
                <div><span>文件</span><strong>${group.file_count || 0}</strong></div>
                <div><span>成果</span><strong>${group.submission_count || 0}</strong></div>
                <div><span>互评</span><strong>${(group.peer_reviews || []).length}</strong></div>
            </div>
            ${renderDetailTabs(group, normalizedTab)}
            <div data-lq-component="surface" class="lq-surface collaboration-detail-panel" role="tabpanel">
                ${renderDetailPanel(snapshot, group, normalizedTab)}
            </div>
        </aside>
    `;
}

function snapshotFromResponse(response) {
    return response?.snapshot || response?.data?.snapshot || response;
}

function applySnapshot(state, response) {
    const snapshot = snapshotFromResponse(response);
    if (snapshot && snapshot.groups) {
        state.snapshotVersion++;
        state.snapshot = snapshot;
        const selected = selectGroup(snapshot, state.selectedGroupId);
        state.selectedGroupId = selected ? String(selected.id) : '';
    }
}

// ============================================================================
// Random grouping scheme UI (随机分组方案)
// ============================================================================

function schemeButton(label, icon, attrs, variant = 'glass') {
    return componentMarkup('button', { label, icon, variant, size: 'sm', attrs });
}

function groupProgress(group) {
    const progress = Math.max(0, Math.min(100, Number(group.progress_percent) || 0));
    if (!progress && !group.goal_text) return '';
    return `<div class="collab-scheme-group__progress" role="progressbar" aria-label="任务进度" aria-valuenow="${progress}" aria-valuemin="0" aria-valuemax="100">
        <span style="width:${progress}%"></span></div><small class="collab-scheme-group__progress-label">进度 ${progress}%</small>`;
}

function rosterAvatar(person, size) {
    return componentMarkup('avatar', {
        name: person.name || '同学', size,
        src: person.has_custom_avatar === false ? null : person.avatar_url || null,
        // The outer host owns the emblem for uploaded images and initials alike.
        attrs: { 'data-cultivation-emblem': 'off' },
    });
}

function renderSchemeMemberAvatar(member) {
    const leaderClass = member.is_leader ? ' is-leader' : '';
    const scoreAttr = member.cultivation_score === null || member.cultivation_score === undefined ? '' : String(member.cultivation_score);
    return `
        <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass collab-scheme-member${leaderClass}"
            data-collab-member-info="${member.student_id}"
            data-name="${escapeHtml(member.name)}"
            data-number="${escapeHtml(member.student_id_number || '')}"
            data-score="${escapeHtml(scoreAttr)}"
            data-avatar="${escapeHtml(member.avatar_url || '/api/profile/avatar')}"
            data-leader="${member.is_leader ? '1' : '0'}"
            title="${escapeHtml(member.name)}${member.is_leader ? '（组长）' : ''}" aria-label="${escapeHtml(member.name)}${member.is_leader ? '，组长' : ''}">
            <span class="collab-scheme-member__avatar" data-cultivation-student-id="${Number(member.student_id)}">
                ${rosterAvatar(member, 32)}
                ${member.is_leader ? `<span class="collab-scheme-member__crown" aria-hidden="true">${iconMarkup('crown')}</span>` : ''}
            </span>
            <span class="collab-scheme-member__name">${escapeHtml(member.name)}</span>
        </button>
    `;
}

function renderSchemeGroupCard(group, scheme) {
    const mine = Boolean(group.my_membership);
    const fullClass = group.is_full ? ' is-full' : ' is-open';
    return `
        <article data-lq-component="surface" class="lq-surface collab-scheme-group${mine ? ' is-mine' : ''}${fullClass}"${mine ? ` data-collab-group-card="${group.id}"` : ''}>
            <div class="collab-scheme-group__top">
                <strong>${escapeHtml(group.name)}</strong>
                <span class="collab-scheme-group__count">${group.member_count}/${group.max_members}</span>
            </div>
            ${groupProgress(group)}
            <div class="collab-scheme-group__members">
                ${group.members.map(renderSchemeMemberAvatar).join('')}
            </div>
            ${mine ? `<div class="collab-scheme-card__actions">
                ${schemeButton('本组题目', 'book-open', {'data-project-topics-open':'', 'data-pt-scheme':scheme.id, 'aria-haspopup':'dialog'})}
                ${schemeButton('查看我的小组', 'users', {'data-collab-scheme-group-open':group.id, 'aria-haspopup':'dialog'}, 'ghost')}
            </div>` : ''}
        </article>
    `;
}

function renderSchemeCard(scheme, snapshot) {
    const isTeacher = snapshot.role === 'teacher';
    // own group first, then by index
    const groups = [...scheme.groups].sort((a, b) => {
        if (a.my_membership && !b.my_membership) return -1;
        if (!a.my_membership && b.my_membership) return 1;
        return (a.group_index || 0) - (b.group_index || 0);
    });
    const status = scheme.is_expired ? '已过期' : !scheme.is_active ? '已归档' :
        scheme.admission_open === false ? '入组已暂停' : '进行中';
    const statusChip = componentMarkup('chip', {label: status, kind: 'status', size: 'sm',
        tone: !scheme.is_active ? 'neutral' : scheme.admission_open === false ? 'warning' : 'success'});
    const studentAction = (!isTeacher && scheme.can_random_join)
        ? schemeButton('随机入组', 'shuffle', {'data-collab-scheme-random-join': scheme.id}, 'prominent') : '';
    const paused = scheme.admission_open === false;
    const teacherActions = isTeacher ? [
        schemeButton('分组大屏', 'layout-dashboard', {'data-collab-scheme-board':scheme.id, 'aria-haspopup':'dialog'}),
        schemeButton('小组题目', 'book-open', {'data-project-topics-open':'', 'data-pt-scheme':scheme.id, 'aria-haspopup':'dialog'}),
        scheme.is_active ? schemeButton(paused ? '恢复入组' : '暂停入组', paused ? 'play' : 'pause',
            {'data-collab-admission':scheme.id, 'data-open':String(paused)}, 'ghost') : '',
        scheme.can_close ? schemeButton('', 'archive', {'data-collab-scheme-close':scheme.id,
            'aria-label':'结束方案', 'title':'结束方案并归档'}, 'ghost') : '',
    ].join('') : '';
    return `
        <section data-lq-component="surface" class="lq-surface collab-scheme-card" data-collab-scheme="${scheme.id}">
            <header class="collab-scheme-card__head">
                <div class="collab-scheme-card__title">
                    <strong>${escapeHtml(scheme.name)}</strong>
                    ${statusChip}
                </div>
                ${studentAction || teacherActions ? `<div class="collab-scheme-card__actions">${studentAction}${teacherActions}</div>` : ''}
            </header>
            <div class="collab-scheme-card__meta">
                <span>每组 ${scheme.min_members}-${scheme.max_members} 人</span>
                <span>${scheme.group_count} 组</span>
                <span>${scheme.is_history ? `已归档 ${scheme.grouped_count} 人` : `已分组 ${scheme.grouped_count}/${scheme.total_students}`}</span>
                ${scheme.expires_at ? `<span>截止 ${formatDate(scheme.expires_at)}</span>` : ''}
            </div>
            ${scheme.description ? `<p class="collab-scheme-card__desc">${escapeHtml(scheme.description)}</p>` : ''}
            <div class="collab-scheme-grid">
                ${groups.map((group) => renderSchemeGroupCard(group, scheme)).join('')}
            </div>
        </section>
    `;
}

function renderSchemeBuilder() {
    return `
        <section class="collab-scheme-builder">
            <div class="collab-scheme-builder__head">
                <strong>创建随机分组方案</strong>
                ${schemeButton('', 'x', {'data-collab-scheme-create-close':'','aria-label':'关闭','title':'关闭'}, 'ghost')}
            </div>
            <form class="collab-scheme-form" data-collab-scheme-form>
                <label class="collab-scheme-form__full"><span>方案名称</span><input data-lq-component="input" class="lq-input" name="name" type="text" maxlength="60" placeholder="例如：Python 期末大作业" value="随机分组"></label>
                <label class="collab-scheme-form__full"><span>分配方式</span><select data-lq-dropdown data-lq-component="select" class="lq-select" name="allocation_mode">
                    <option value="all">立即随机分配全班</option><option value="self">学生自行随机加入</option>
                </select></label>
                <p class="collaboration-muted" data-collab-scheme-roster></p>
                <div class="collab-scheme-form__row">
                    <label><span>每组最小人数</span><input data-lq-component="input" class="lq-input" name="min_members" type="number" min="1" max="12" value="3" required></label>
                    <label><span>每组最大人数</span><input data-lq-component="input" class="lq-input" name="max_members" type="number" min="1" max="12" value="5" required></label>
                    <label><span>组数（可选）</span><input data-lq-component="input" class="lq-input" name="group_count" type="number" min="1" max="60" placeholder="自动"></label>
                </div>
                <label class="collab-scheme-form__full"><span>时效日期（可选，过期后只读）</span><input data-lq-component="input" class="lq-input" name="expires_at" type="datetime-local"></label>
                <label class="collab-scheme-form__full"><span>方案说明（可选）</span><textarea data-lq-component="textarea" class="lq-textarea" name="description" rows="2" maxlength="600" placeholder="分组目标或注意事项"></textarea></label>
                <button data-lq-component="button" type="submit" class="lq-btn lq-btn--sm btn btn-primary lq-btn--prominent btn-sm">开始分组</button>
            </form>
        </section>
    `;
}

function renderInvitePicker(candidates) {
    if (!candidates.length) return '<span class="collaboration-muted">暂无可邀请的同学。</span>';
    return `<div class="collab-invite-grid" data-collab-invite-list>${candidates.map((c) => `
        <label class="collab-invite-card${c.blocked ? ' is-blocked' : ''}"${c.blocked ? ' title="对方已多次拒绝，暂不可邀请"' : ''}>
            <input data-lq-component="checkbox" class="lq-checkbox" type="checkbox" value="${c.student_id}"${c.blocked ? ' disabled' : ''}>
            <span class="collab-invite-card__avatar" data-cultivation-student-id="${Number(c.student_id)}">
                ${rosterAvatar(c, 56)}
                <span class="collab-invite-card__check" aria-hidden="true">
                    <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg>
                </span>
            </span>
            <span class="collab-invite-card__name">${escapeHtml(c.name)}</span>
        </label>
    `).join('')}</div>`;
}

function renderStudentForm(snapshot, state) {
    if (!state.studentCreateOpen) return '';
    const candidates = state.inviteCandidates || [];
    return `
        <section class="collab-scheme-builder">
            <div class="collab-scheme-builder__head">
                <strong>发起分组 · 邀请同学</strong>
                ${schemeButton('', 'x', {'data-collab-student-create-close':'','aria-label':'关闭','title':'关闭'}, 'ghost')}
            </div>
            <form class="collab-scheme-form" data-collab-student-form>
                <input data-lq-component="input" class="lq-input" name="name" type="text" maxlength="60" placeholder="分组名称，例如：算法学习小队" required>
                <div class="collab-invite-pick">
                    <span class="collab-invite-pick__label">邀请同学（可多选）</span>
                    ${renderInvitePicker(candidates)}
                </div>
                <button data-lq-component="button" type="submit" class="lq-btn lq-btn--sm btn btn-primary lq-btn--prominent btn-sm">发起并邀请</button>
            </form>
        </section>
    `;
}

function renderInvitationCard(invitation) {
    return `
        <article class="collab-invitation" data-collab-invitation="${invitation.id}">
            <span class="collab-invitation__avatar"><img src="${escapeHtml(invitation.inviter_avatar_url || '/api/profile/avatar')}" alt=""></span>
            <div class="collab-invitation__body">
                <strong>${escapeHtml(invitation.inviter_name)} 邀请你加入</strong>
                <span>${escapeHtml(invitation.group_name)} · ${invitation.member_count} 人</span>
            </div>
            <div class="collab-invitation__actions">
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-primary lq-btn--prominent btn-sm" data-collab-invite-accept="${invitation.id}">接受</button>
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-ghost lq-btn--ghost btn-sm" data-collab-invite-decline="${invitation.id}">拒绝</button>
            </div>
        </article>
    `;
}

function renderStudentGroupCard(group) {
    return `
        <article data-lq-component="surface" class="lq-surface collab-scheme-group is-mine is-open" data-collab-group-card="${group.id}">
            <div class="collab-scheme-group__top">
                <strong>${escapeHtml(group.name)}</strong>
                <span class="collab-scheme-group__count">${group.member_count} 人</span>
            </div>
            ${groupProgress(group)}
            <div class="collab-scheme-group__members">
                ${group.members.map(renderSchemeMemberAvatar).join('')}
            </div>
            ${schemeButton('查看我的小组', 'users', {'data-collab-scheme-group-open':group.id,'aria-haspopup':'dialog'})}
        </article>
    `;
}

function renderSchemes(snapshot, state) {
    const schemes = snapshot.schemes || [];
    const myGroups = snapshot.my_groups || [];
    const invitations = snapshot.my_invitations || [];
    const isTeacher = snapshot.role === 'teacher';
    const tab = state.schemeTab === 'history' ? 'history' : 'current';
    const currentSchemes = schemes.filter((scheme) => !scheme.is_history);
    const historySchemes = schemes.filter((scheme) => scheme.is_history);

    if (isTeacher) {
        const list = tab === 'history' ? historySchemes : currentSchemes;
        return `
            <div class="collab-scheme-section">
                <div data-lq-component="tab" class="lq-tabs__list collab-scheme-tabs" role="tablist" aria-label="分组方案切换">
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass collab-scheme-tab${tab === 'current' ? ' is-active' : ''}" data-collab-scheme-tab="current" role="tab" aria-selected="${tab === 'current'}">现分组 (${currentSchemes.length})</button>
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass collab-scheme-tab${tab === 'history' ? ' is-active' : ''}" data-collab-scheme-tab="history" role="tab" aria-selected="${tab === 'history'}">历史组 (${historySchemes.length})</button>
                </div>
                ${list.length ? list.map((scheme) => renderSchemeCard(scheme, snapshot)).join('') : `<div class="collaboration-empty"><strong>${tab === 'history' ? '暂无归档方案' : '暂无进行中的方案'}</strong></div>`}
            </div>
        `;
    }

    // student view
    const currentMine = myGroups.filter((group) => !group.is_history);
    const historyMine = myGroups.filter((group) => group.is_history);
    const currentEmpty = !invitations.length && !currentMine.length && !currentSchemes.length;
    const historyEmpty = !historyMine.length && !historySchemes.length;
    return `
        <div class="collab-scheme-section">
            ${renderStudentForm(snapshot, state)}
            <div data-lq-component="tab" class="lq-tabs__list collab-scheme-tabs" role="tablist" aria-label="分组切换">
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass collab-scheme-tab${tab === 'current' ? ' is-active' : ''}" data-collab-scheme-tab="current" role="tab" aria-selected="${tab === 'current'}">现分组 (${currentMine.length + currentSchemes.length})</button>
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass collab-scheme-tab${tab === 'history' ? ' is-active' : ''}" data-collab-scheme-tab="history" role="tab" aria-selected="${tab === 'history'}">历史组 (${historyMine.length + historySchemes.length})</button>
            </div>
            ${tab === 'current' ? `
                ${invitations.length ? `<div class="collab-invitation-list">${invitations.map(renderInvitationCard).join('')}</div>` : ''}
                ${currentMine.length ? `<section class="collab-mine-section"><h4>我的分组</h4><div class="collab-scheme-grid">${currentMine.map(renderStudentGroupCard).join('')}</div></section>` : ''}
                ${currentSchemes.map((scheme) => renderSchemeCard(scheme, snapshot)).join('')}
                ${currentEmpty ? '<div class="collaboration-empty"><strong>暂无进行中的分组</strong></div>' : ''}
            ` : `
                ${historyMine.length ? `<section class="collab-mine-section"><h4>历史分组</h4><div class="collab-scheme-grid">${historyMine.map(renderStudentGroupCard).join('')}</div></section>` : ''}
                ${historySchemes.map((scheme) => renderSchemeCard(scheme, snapshot)).join('')}
                ${historyEmpty ? '<div class="collaboration-empty"><strong>暂无归档分组</strong></div>' : ''}
            `}
        </div>
    `;
}

function findSchemeGroup(snapshot, groupId) {
    for (const scheme of (snapshot.schemes || [])) {
        const group = (scheme.groups || []).find((g) => String(g.id) === String(groupId));
        if (group) return { scheme, group };
    }
    for (const group of (snapshot.my_groups || [])) {
        if (String(group.id) === String(groupId)) return { scheme: { is_active: !group.is_history }, group };
    }
    return null;
}

// --- Lightweight overlay primitives -----------------------------------------

const collaborationOverlays = new Set();

function showOverlay(html, { onMount, onClose, trigger = document.activeElement, returnFocus } = {}) {
    const layers = getLayerSystem(document);
    const parentLayer = layers.top();
    let handle = null;
    let disposed = false;
    const overlay = document.createElement('div');
    overlay.className = 'lq-domain-region collab-overlay';
    overlay.dataset.lqComponent = 'layer';
    overlay.dataset.lqPresence = 'domain';
    overlay.hidden = true;
    overlay.innerHTML = `<div class="collab-overlay__backdrop" data-collab-overlay-close></div><div data-lq-component="surface" data-lq-material="raised" class="lq-surface lq-domain-raised collab-overlay__card" role="dialog" aria-modal="true">${html}</div>`;
    layers.getPortalHost({ trigger, parentLayer }).appendChild(overlay);
    const finish = () => {
        if (disposed) return;
        disposed = true;
        collaborationOverlays.delete(close);
        overlay.remove();
        onClose?.();
    };
    const close = () => {
        if (handle) return layers.close(handle, 'programmatic');
        finish();
        return Promise.resolve(true);
    };
    overlay.addEventListener('click', (event) => {
        if (event.target.closest('[data-collab-overlay-close]')) close();
    });
    if (onMount) onMount(overlay, close);
    if (!disposed && overlay.isConnected) {
        collaborationOverlays.add(close);
        handle = layers.open(overlay, {
            type: 'modal', surface: overlay.querySelector('.collab-overlay__card'), trigger, parentLayer,
            onClose: finish, onDestroy: finish, returnFocus,
        });
    }
    return { overlay, close };
}

function confirmRandomJoin(scheme) {
    return new Promise((resolve) => {
        let accepted = false;
        showOverlay(`
            <div class="collab-confirm">
                <strong>加入「${escapeHtml(scheme.name)}」？</strong>
                <div class="collab-confirm__actions">
                    ${schemeButton('取消', 'x', {'data-collab-overlay-close':''}, 'ghost')}
                    ${schemeButton('随机加入', 'shuffle', {'data-collab-confirm-yes':''}, 'prominent')}
                </div>
            </div>
        `, {
            onMount(overlay, close) {
                overlay.querySelector('[data-collab-confirm-yes]')?.addEventListener('click', () => { accepted = true; close(); });
            },
            onClose: () => resolve(accepted),
        });
    });
}

function showMemberInfo(button) {
    const dataset = button.dataset || {};
    const studentId = dataset.collabMemberInfo;
    const name = dataset.name || '同学';
    const isLeader = dataset.leader === '1';
    const root = document.querySelector('[data-collaboration-root]');
    const classOfferingId = root?.dataset.classOfferingId || window.APP_CONFIG?.classOfferingId;
    const currentUserId = String(window.APP_CONFIG?.userInfo?.id || '');
    const isSelf = String(studentId) === currentUserId;
    const { overlay } = showOverlay(`
        <div class="collab-member-info">
            <span class="collab-member-info__avatar${isLeader ? ' is-leader' : ''}">
                <img src="${escapeHtml(dataset.avatar || '/api/profile/avatar')}" alt="">
                ${isLeader ? `<span class="collab-member-info__crown" aria-hidden="true">${iconMarkup('crown')}</span>` : ''}
            </span>
            <strong>${escapeHtml(name)}${isLeader ? ' · 组长' : ''}</strong>
            ${dataset.number ? `<small>学号 ${escapeHtml(dataset.number)}</small>` : ''}
            <div class="collab-member-info__score">
                <span>本课堂修为值</span>
                <strong data-member-score>…</strong>
            </div>
            <div class="collab-member-info__actions">
                ${!isSelf ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-primary lq-btn--prominent btn-sm" data-collab-pm data-identity="student:${escapeHtml(String(studentId))}" data-name="${escapeHtml(name)}">私信</button>` : ''}
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-ghost lq-btn--ghost btn-sm" data-collab-overlay-close>关闭</button>
            </div>
        </div>
    `);
    apiFetch(`/api/collaboration/classrooms/${classOfferingId}/member-card/${studentId}`, { silent: true })
        .then((data) => {
            const scoreEl = overlay.querySelector('[data-member-score]');
            const score = data?.card?.cultivation_score;
            if (scoreEl) scoreEl.textContent = (score === null || score === undefined) ? '—' : String(score);
        })
        .catch(() => {
            const scoreEl = overlay.querySelector('[data-member-score]');
            if (scoreEl) scoreEl.textContent = '—';
        });
}

function groupDetailHtml(group, scheme) {
    const progress = Math.max(0, Math.min(100, Number(group.progress_percent) || 0));
    const editable = group.can_set_goal && scheme.is_active;
    const goalBlock = editable
        ? `
            <form class="collab-goal-form" data-collab-goal-form="${group.id}">
                <textarea data-lq-component="textarea" class="lq-textarea" name="goal_text" rows="2" maxlength="600" placeholder="设置小组任务目标">${escapeHtml(group.goal_text || '')}</textarea>
                <label class="collab-goal-progress">
                    <span>任务进度</span>
                    <input data-lq-component="range" class="lq-range" name="progress_percent" type="range" min="0" max="100" value="${progress}" data-collab-progress-range>
                    <output data-collab-progress-output>${progress}%</output>
                </label>
                <button data-lq-component="button" type="submit" class="lq-btn lq-btn--sm btn btn-primary lq-btn--prominent btn-sm">保存目标与进度</button>
            </form>
        `
        : `
            <div class="collab-goal-readonly">
                <p>${group.goal_text ? escapeHtml(group.goal_text) : '组长还没有设置小组目标。'}</p>
                <div class="collab-scheme-group__progress"><span style="width:${progress}%"></span></div>
                <small>任务进度 ${progress}%</small>
            </div>
        `;
    const members = group.members.map((member) => `
        <div class="collab-group-member-row${member.is_leader ? ' is-leader' : ''}">
            ${renderSchemeMemberAvatar(member)}
            ${group.can_nominate && !member.is_leader ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm collab-nominate-btn" data-collab-nominate="${group.id}" data-candidate="${member.student_id}">举荐为组长</button>` : ''}
        </div>
    `).join('');
    return `
        <div class="collab-group-detail">
            <header class="collab-group-detail__head">
                <strong>${escapeHtml(group.name)}</strong>
                <span>${group.uncapped ? `${group.member_count} 人` : `${group.member_count}/${group.max_members} 人`}</span>
                ${schemeButton('', 'x', {'data-collab-overlay-close':'','aria-label':'关闭','title':'关闭'}, 'ghost')}
            </header>
            <section class="collab-group-detail__goal">
                ${group.my_membership && scheme.id ? schemeButton('本组题目', 'book-open', {'data-project-topics-open':'', 'data-pt-scheme':scheme.id, 'aria-haspopup':'dialog'}) : ''}
                <h4>小组目标与进度</h4>
                ${goalBlock}
            </section>
            <section class="collab-group-detail__members">
                <h4>组员</h4>
                <div class="collab-group-member-list">${members}</div>
                ${group.can_invite ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-outline lq-btn--glass btn-sm collab-invite-more-btn" data-collab-invite-more="${group.id}">邀请同学加入</button>` : ''}
            </section>
            ${group.my_membership ? `
            <section class="collab-group-detail__chat"${scheme.is_active ? ' data-group-chat-drop' : ''}>
                <h4>组内对话 <small>只有本组成员可见</small></h4>
                <div class="group-chat-messages" data-group-chat-messages></div>
                ${scheme.is_active ? `
                <div class="group-chat-dropmask" data-group-chat-dropmask aria-hidden="true">松开以添加附件</div>
                <div class="group-chat-pending" data-group-chat-pending hidden></div>
                <form class="group-chat-form" data-group-chat-form="${group.id}">
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass group-chat-tool" data-group-chat-emoji title="表情" aria-label="表情">😊</button>
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass group-chat-tool" data-group-chat-file title="点击或拖入文件 / 图片 / GIF（最多 10 个）" aria-label="点击或拖入文件、图片、GIF，最多 10 个">
                        <svg xmlns="http://www.w3.org/2000/svg" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg>
                    </button>
                    <input data-lq-component="file" class="lq-native-file" type="file" multiple hidden data-group-chat-file-input>
                    <input data-lq-component="input" type="text" class="lq-input group-chat-text" maxlength="800" placeholder="给组员发条消息…" autocomplete="off">
                    <button data-lq-component="button" type="submit" class="lq-btn lq-btn--sm btn btn-primary lq-btn--prominent btn-sm">发送</button>
                </form>
                ` : ''}
            </section>
            ` : ''}
        </div>
    `;
}

const UNICODE_EMOJIS = ['😀', '😄', '😁', '😊', '🙂', '😉', '😍', '😘', '🤔', '😅', '😂', '🤣', '😎', '😴', '🥳', '😢', '😭', '😡', '👍', '👎', '👏', '🙏', '💪', '🤝', '👌', '✌️', '🔥', '⭐', '🎉', '💡', '✅', '❌', '❤️', '💯', '🚀', '📌', '📝', '⏰', '🤯', '🥹'];

function renderChatAttachments(attachments) {
    if (!attachments || !attachments.length) return '';
    const items = attachments.map((att) => {
        const url = escapeHtml(att.url || '');
        if (att.kind === 'sticker') {
            return `<span class="group-chat-sticker"><img src="${url}" alt="${escapeHtml(att.name || '表情')}" loading="lazy"></span>`;
        }
        if (att.kind === 'image') {
            return `<a class="group-chat-img" href="${url}" target="_blank" rel="noopener"><img src="${url}" alt="${escapeHtml(att.name || '')}" loading="lazy"></a>`;
        }
        return `<a class="group-chat-file-chip" href="${url}?download=1" target="_blank" rel="noopener">
            <span class="group-chat-file-chip__icon" aria-hidden="true">📄</span>
            <span class="group-chat-file-chip__meta"><strong>${escapeHtml(att.name || '文件')}</strong><small>${formatSize(att.file_size || 0)}</small></span>
        </a>`;
    }).join('');
    return `<div class="group-chat-atts">${items}</div>`;
}

const CHAT_ATTACHMENT_LIMIT = 10;
const CHAT_RECALL_WINDOW_MS = 60 * 1000;

function openEmojiOverlay({ classOfferingId, onChar, onSticker }) {
    const { overlay, close } = showOverlay(`
        <div data-lq-component="layer" class="lq-domain-region group-chat-emoji-overlay">
            <div class="group-chat-emoji-overlay__head"><strong>选择表情</strong><button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass collaboration-close-btn" data-collab-overlay-close aria-label="关闭">×</button></div>
            <div class="group-chat-emoji-body" data-emoji-body>
                <div class="group-chat-emoji-grid">${UNICODE_EMOJIS.map((emoji) => `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass group-chat-emoji-item" data-emoji-char="${emoji}">${emoji}</button>`).join('')}</div>
                <div data-emoji-custom></div>
            </div>
        </div>
    `, {
        onMount(node) {
            node.querySelector('[data-emoji-body]')?.addEventListener('click', (event) => {
                const charBtn = event.target.closest('[data-emoji-char]');
                if (charBtn) { onChar(charBtn.dataset.emojiChar); return; }
                const customBtn = event.target.closest('[data-emoji-id]');
                if (customBtn) { close(); onSticker(customBtn.dataset.emojiId); }
            });
        },
    });
    apiFetch(`/api/classrooms/${classOfferingId}/emoji-panel`, { silent: true })
        .then((data) => {
            const custom = data?.custom_emojis || [];
            const box = overlay.querySelector('[data-emoji-custom]');
            if (box && custom.length) {
                box.innerHTML = `<div class="group-chat-emoji-divider">我的表情包</div><div class="group-chat-emoji-grid">${custom.map((item) => `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass group-chat-emoji-item is-custom" data-emoji-id="${item.id}" title="${escapeHtml(item.name || '')}"><img src="${escapeHtml(item.image_url)}" alt="${escapeHtml(item.name || '')}"></button>`).join('')}</div>`;
            }
        })
        .catch(() => { /* custom emojis optional */ });
}

function initGroupChat(overlay, groupId) {
    const list = overlay.querySelector('[data-group-chat-messages]');
    const form = overlay.querySelector('[data-group-chat-form]');
    if (!list) return;
    const root = document.querySelector('[data-collaboration-root]');
    const classOfferingId = root?.dataset.classOfferingId || window.APP_CONFIG?.classOfferingId;
    const textInput = form?.querySelector('.group-chat-text');
    const fileInput = form?.querySelector('[data-group-chat-file-input]');
    const pendingBox = overlay.querySelector('[data-group-chat-pending]');
    const dropZone = overlay.querySelector('[data-group-chat-drop]');
    let pending = [];
    let lastId = 0;
    const chatLifetime = new AbortController();
    let pollTimer;
    const nodes = new Map();

    const buildNode = (message) => {
        const row = document.createElement('div');
        row.className = `group-chat-msg${message.is_mine ? ' is-mine' : ''}`;
        row.dataset.msgId = String(message.id);
        if (message.is_mine) row.dataset.createdMs = String(Date.parse((message.created_at || '').replace(' ', 'T')) || Date.now());
        renderNode(row, message);
        return row;
    };
    const renderNode = (row, message) => {
        if (message.recalled) {
            row.classList.add('is-recalled');
            row.innerHTML = `<span class="group-chat-recalled">${message.is_mine ? '你撤回了一条消息' : '对方撤回了一条消息'}</span>`;
            return;
        }
        const body = message.content ? `<span class="group-chat-msg__body">${escapeHtml(message.content)}</span>` : '';
        const recall = form && message.is_mine ? '<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass group-chat-recall" data-group-chat-recall title="撤回">撤回</button>' : '';
        row.innerHTML = `<span class="group-chat-msg__name">${escapeHtml(message.sender_name || '成员')}${message.sender_role === 'teacher' ? ' · 老师' : ''}</span>${body}${renderChatAttachments(message.attachments)}${recall}`;
    };
    const append = (messages) => {
        if (chatLifetime.signal.aborted || !messages?.length) return;
        const atBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 60;
        messages.forEach((message) => {
            const id = String(message.id);
            if (nodes.has(id)) return;
            const node = buildNode(message);
            nodes.set(id, node);
            // A send reply can arrive before the poll that carries earlier messages.
            let next = null;
            let previous = list.lastElementChild;
            while (previous && Number(previous.dataset.msgId) > Number(message.id)) {
                next = previous;
                previous = previous.previousElementSibling;
            }
            list.insertBefore(node, next);
        });
        if (atBottom) list.scrollTop = list.scrollHeight;
    };
    const markRecalled = (ids) => {
        (ids || []).forEach((id) => {
            const node = nodes.get(String(id));
            if (node && !node.classList.contains('is-recalled')) {
                renderNode(node, { recalled: true, is_mine: node.classList.contains('is-mine') });
            }
        });
    };
    const sweepRecallButtons = () => {
        const now = Date.now();
        nodes.forEach((node) => {
            const btn = node.querySelector('[data-group-chat-recall]');
            if (btn && now - Number(node.dataset.createdMs || 0) > CHAT_RECALL_WINDOW_MS) btn.remove();
        });
    };

    const renderPending = () => {
        if (!pendingBox) return;
        if (!pending.length) { pendingBox.hidden = true; pendingBox.innerHTML = ''; return; }
        pendingBox.hidden = false;
        pendingBox.innerHTML = pending.map((att, index) => `
            <span class="group-chat-pending-chip">
                ${att.kind === 'image' ? `<img src="${escapeHtml(att.url)}" alt="">` : '<span class="group-chat-pending-chip__icon">📄</span>'}
                <span>${escapeHtml(att.name || '附件')}</span>
                <button data-lq-component="button" class="lq-btn lq-btn--sm lq-btn--glass" type="button" data-group-chat-pending-remove="${index}" aria-label="移除">×</button>
            </span>
        `).join('');
    };

    const poll = async () => {
        try {
            if (document.hidden || chatLifetime.signal.aborted) return;
            const data = await apiFetch(`/api/collaboration/groups/${groupId}/chat?after_id=${lastId}`, {
                silent: true, signal: chatLifetime.signal,
            });
            if (chatLifetime.signal.aborted) return;
            append(data.messages || []);
            if (data.messages?.length) lastId = Number(data.messages[data.messages.length - 1].id);
            markRecalled(data.recalls);
            sweepRecallButtons();
        } catch (error) { /* polling: ignore transient errors */ }
        finally {
            if (!chatLifetime.signal.aborted) pollTimer = window.setTimeout(poll, 4000);
        }
    };
    poll();

    const sendSticker = async (emojiId) => {
        try {
            const data = await apiFetch(`/api/collaboration/groups/${groupId}/chat`, { method: 'POST', body: { sticker_emoji_id: Number(emojiId) } });
            append([data.message]);
        } catch (error) { showToast(error.message || '发送失败', 'error'); }
    };

    const uploadFiles = async (files) => {
        const list2 = Array.from(files || []);
        if (!list2.length) return;
        if (pending.length + list2.length > CHAT_ATTACHMENT_LIMIT) { showToast(`一次最多 ${CHAT_ATTACHMENT_LIMIT} 个附件`, 'warning'); return; }
        const fd = new FormData();
        list2.forEach((file) => fd.append('files', file));
        try {
            const data = await apiFetch(`/api/collaboration/groups/${groupId}/chat/attachments`, { method: 'POST', body: fd });
            pending = pending.concat(data.attachments || []);
            renderPending();
        } catch (error) { showToast(error.message || '上传失败', 'error'); }
    };

    overlay.querySelector('[data-group-chat-emoji]')?.addEventListener('click', () => {
        openEmojiOverlay({
            classOfferingId,
            onChar: (ch) => { if (textInput) { textInput.value += ch; textInput.focus(); } },
            onSticker: (id) => sendSticker(id),
        });
    });
    overlay.querySelector('[data-group-chat-file]')?.addEventListener('click', () => fileInput?.click());
    if (fileInput) {
        fileInput.addEventListener('change', async () => {
            const files = Array.from(fileInput.files || []);
            fileInput.value = '';
            await uploadFiles(files);
        });
    }
    // Drag-drop is a quiet add-on: the dashed hint only appears while a file is
    // actually being dragged over the conversation, never in the resting state.
    if (dropZone) {
        const isFileDrag = (event) => Array.from(event.dataTransfer?.types || []).includes('Files');
        dropZone.addEventListener('dragover', (event) => {
            if (!isFileDrag(event)) return;
            event.preventDefault();
            dropZone.classList.add('is-dragover');
        });
        dropZone.addEventListener('dragleave', (event) => {
            if (!dropZone.contains(event.relatedTarget)) dropZone.classList.remove('is-dragover');
        });
        dropZone.addEventListener('drop', async (event) => {
            if (!isFileDrag(event)) return;
            event.preventDefault();
            dropZone.classList.remove('is-dragover');
            await uploadFiles(Array.from(event.dataTransfer?.files || []));
        });
    }
    if (pendingBox) {
        pendingBox.addEventListener('click', (event) => {
            const removeBtn = event.target.closest('[data-group-chat-pending-remove]');
            if (!removeBtn) return;
            pending.splice(Number(removeBtn.dataset.groupChatPendingRemove), 1);
            renderPending();
        });
    }
    // recall (delegated)
    list.addEventListener('click', async (event) => {
        const recallBtn = event.target.closest('[data-group-chat-recall]');
        if (!recallBtn) return;
        const row = recallBtn.closest('[data-msg-id]');
        const messageId = row?.dataset.msgId;
        if (!messageId) return;
        try {
            await apiFetch(`/api/collaboration/groups/${groupId}/chat/${messageId}/recall`, { method: 'POST' });
            renderNode(row, { recalled: true, is_mine: true });
        } catch (error) { showToast(error.message || '撤回失败', 'error'); }
    });
    if (form) {
        form.addEventListener('submit', async (event) => {
            event.preventDefault();
            const text = String(textInput?.value || '').trim();
            if (!text && !pending.length) return;
            const attachmentIds = pending.map((att) => att.id).filter(Boolean);
            if (textInput) textInput.value = '';
            const sending = pending.slice();
            pending = [];
            renderPending();
            try {
                const data = await apiFetch(`/api/collaboration/groups/${groupId}/chat`, {
                    method: 'POST',
                    body: { content: text, attachment_ids: attachmentIds },
                });
                append([data.message]);
            } catch (error) {
                pending = sending;
                if (textInput && !textInput.value) textInput.value = text;
                renderPending();
                showToast(error.message || '发送失败', 'error');
            }
        });
    }
    return () => {
        chatLifetime.abort();
        window.clearTimeout(pollTimer);
    };
}

function updateMyGroupBadge(snapshot) {
    const badge = document.querySelector('[data-my-group-badge]');
    if (!badge) return;
    let myGroup = null;
    for (const scheme of (snapshot.schemes || []).filter(item => item.is_active)) {
        if (scheme.my_group_id) {
            const found = (scheme.groups || []).find((group) => String(group.id) === String(scheme.my_group_id));
            if (found) { myGroup = found; break; }
        }
    }
    if (myGroup) {
        badge.textContent = `我的小组 · ${myGroup.name}`;
        badge.hidden = false;
    } else {
        badge.hidden = true;
    }
}

function showGroupDetail(snapshot, groupId) {
    const found = findSchemeGroup(snapshot, groupId);
    if (!found) return null;
    let stopChat;
    return showOverlay(groupDetailHtml(found.group, found.scheme), {
        onMount(overlay) {
            if (found.group.my_membership) stopChat = initGroupChat(overlay, groupId);
        },
        onClose: () => stopChat?.(),
    });
}

function renderBoardGroupCard(group) {
    const canAssign = Boolean(group.can_assign_leader);
    return `
        <article class="collab-board-group${group.is_full ? ' is-full' : ' is-open'}"
            data-collab-board-group="${group.id}"${!group.roster_locked && !group.is_full ? ' data-collab-board-available' : ''}>
            <div class="collab-board-group__top">
                <strong>${escapeHtml(group.name)}</strong>
                <span>${group.member_count}/${group.max_members}</span>
            </div>
            ${groupProgress(group)}
            <ul class="collab-board-group__members">
                ${group.members.map((m) => `<li>
                    <div class="collab-board-group__identity">
                        <strong>${escapeHtml(m.name)}${m.is_leader ? ' <em>组长</em>' : ''}</strong>
                        <small class="collab-board-group__member-no">${escapeHtml(m.student_id_number || '')}</small>
                    </div>
                    ${canAssign && !m.is_leader ? schemeButton('', 'crown', {'data-collab-assign-leader':group.id,
                        'data-candidate':m.student_id, 'aria-label':`指定${m.name}为组长`, title:'设为组长'}, 'ghost') : ''}
                    ${group.can_remove_members ? schemeButton('', 'user-x', {'data-collab-board-remove':group.id,
                        'data-student-id':m.student_id, 'aria-label':`移出${m.name}`, title:'移出小组'}, 'ghost') : ''}
                </li>`).join('') || '<li class="collaboration-muted">空</li>'}
            </ul>
        </article>
    `;
}

function renderSchemeBoard(scheme) {
    const ungrouped = scheme.ungrouped_students || [];
    const exempt = scheme.exempt_students || [];
    const openGroups = scheme.groups.filter(group => !group.is_full && !group.roster_locked);
    const editable = scheme.is_active;
    const canAssignStudent = editable && openGroups.length > 0 && (ungrouped.length > 0 || exempt.length > 0);
    const studentOption = student => `<option value="${student.student_id}">${escapeHtml(student.name)} · ${escapeHtml(student.student_id_number || '')}</option>`;
    return `
        <div class="collab-board" data-scheme-id="${scheme.id}">
            <header class="collab-board__head">
                <div>
                    <strong>${escapeHtml(scheme.name)} · 分组大屏</strong>
                    <span>每组 ${scheme.min_members}-${scheme.max_members} 人 · ${scheme.group_count} 组</span>
                </div>
                <div class="collab-board__head-actions">
                    ${editable && scheme.can_fill ? schemeButton(`随机补齐 ${scheme.ungrouped_count} 人`, 'shuffle', {'data-collab-fill':scheme.id}, 'prominent') : ''}
                    ${editable && scheme.needs_redistribute ? schemeButton(`调整少人组 (${scheme.deficient_group_count})`, 'users', {'data-collab-redistribute':scheme.id}) : ''}
                    ${scheme.is_active && scheme.leaderless_group_count > 0 ? schemeButton('自动选组长', 'crown', {'data-collab-auto-leaders':scheme.id}) : ''}
                    ${schemeButton('', 'x', {'data-collab-overlay-close':'','aria-label':'关闭','title':'关闭'}, 'ghost')}
                </div>
            </header>
            <div class="collab-board__stats">
                ${scheme.is_history ? `<div><strong>${scheme.grouped_count}</strong><span>已归档成员</span></div>` : `
                <div><strong>${scheme.grouped_count}</strong><span>已分组</span></div>
                <div><strong>${scheme.ungrouped_count}</strong><span>未分组</span></div>
                <div><strong>${scheme.total_students}</strong><span>总人数</span></div>`}
                <div><strong>${scheme.groups.filter((g) => g.is_full).length}/${scheme.group_count}</strong><span>满员组</span></div>
            </div>
            ${editable && scheme.groups.some(group => group.roster_locked) ? '<p class="collaboration-muted">已有作业记录的小组已锁定成员名单。</p>' : ''}
            <div class="collab-board__grid">
                ${scheme.groups.map(renderBoardGroupCard).join('')}
            </div>
            ${editable && (ungrouped.length || canAssignStudent) ? `<div class="collab-board__pool">
                <h4>${ungrouped.length ? `未分组学生（${ungrouped.length}）` : `可手动加入的重修／免修学生（${exempt.length}）`}</h4>
                ${canAssignStudent ? `<form class="collab-board__assign" data-collab-board-assign>
                    <label>学生<select name="student_id" data-lq-dropdown data-lq-searchable data-lq-component="select" class="lq-select" required>
                        <option value="">选择学生</option>
                        ${ungrouped.length ? `<optgroup label="待分配">${ungrouped.map(studentOption).join('')}</optgroup>` : ''}
                        ${exempt.length ? `<optgroup label="已确认重修／免修 · 仅手动加入">${exempt.map(studentOption).join('')}</optgroup>` : ''}
                    </select></label>
                    <label>目标小组<select name="group_id" data-lq-dropdown data-lq-component="select" class="lq-select" required>
                        <option value="">选择小组</option>${openGroups.map(group => `<option value="${group.id}">${escapeHtml(group.name)}（${group.member_count}/${group.max_members}）</option>`).join('')}
                    </select></label>
                    <button data-lq-component="button" type="submit" class="lq-btn lq-btn--sm lq-btn--glass">分配到该组</button>
                </form>` : ''}
                ${ungrouped.length ? `<div class="collab-board__pool-list">
                    ${ungrouped.map((s) => `<span class="collab-board-chip" draggable="true" data-collab-pool-student="${s.student_id}">${escapeHtml(s.name)} <small>${escapeHtml(s.student_id_number || '')}</small></span>`).join('')}
                </div>` : ''}
            </div>` : ''}
        </div>
    `;
}

function showSchemeBoard(root, state, schemeId) {
    const currentScheme = () => state.snapshot.schemes.find(item => String(item.id) === String(schemeId));
    const scheme = currentScheme();
    if (!scheme) return;
    let dropdowns = [];
    showOverlay(renderSchemeBoard(scheme), {
        // Saving refreshes the card that opened this board. Keep the layer on
        // the stable classroom panel and resolve its current button on close.
        trigger: root,
        returnFocus: () => root.querySelector(`[data-collab-scheme-board="${schemeId}"]`) || root.querySelector('[data-collab-refresh]'),
        onClose: () => dropdowns.forEach(binding => binding.destroy()),
        onMount(overlay) {
            const surface = overlay.querySelector('.collab-overlay__card');
            surface.setAttribute('aria-label', '分组大屏');
            dropdowns = enhanceDropdowns(overlay);
            let pending = false;
            const mutate = async (url, options = {}) => {
                if (pending) return;
                pending = true;
                surface.setAttribute('aria-busy', 'true');
                const trigger = document.activeElement;
                try {
                    const response = await apiFetch('/api/collaboration/' + url, { method: 'POST', silent: true, ...options });
                    applyAndRender(root, state, response);
                    showToast(response.message || '分组已更新', 'success');
                    if (!overlay.isConnected || !currentScheme()) return;
                    dropdowns.forEach(binding => binding.destroy());
                    surface.innerHTML = renderSchemeBoard(currentScheme());
                    dropdowns = enhanceDropdowns(surface);
                    if (!trigger?.isConnected) surface.querySelector('[data-collab-overlay-close]')?.focus();
                } catch (error) {
                    showToast(error.message || '调整分组失败', 'error');
                } finally {
                    pending = false;
                    surface.removeAttribute('aria-busy');
                }
            };
            const assign = (groupId, studentId) => mutate(`groups/${groupId}/scheme-assign`, { body: { student_id: Number(studentId) } });
            overlay.addEventListener('submit', event => {
                const form = event.target.closest('[data-collab-board-assign]');
                if (!form) return;
                event.preventDefault();
                const values = formValues(form);
                if (values.group_id && values.student_id) void assign(values.group_id, values.student_id);
            });
            overlay.addEventListener('click', event => {
                const button = event.target.closest('button');
                if (!button || pending) return;
                const action = button.dataset;
                if (action.collabFill) void mutate(`schemes/${schemeId}/fill`);
                if (action.collabAutoLeaders) void mutate(`schemes/${schemeId}/auto-leaders`);
                if (action.collabRedistribute && window.confirm('将调整部分成员以补足少人组，保留原组数和组长。确定继续？')) {
                    void mutate(`schemes/${schemeId}/redistribute`);
                }
                if (action.collabBoardRemove) void mutate(`groups/${action.collabBoardRemove}/members/${action.studentId}`, { method: 'DELETE' });
                if (action.collabAssignLeader) void mutate(`groups/${action.collabAssignLeader}/assign-leader`, { body: { candidate_student_id: Number(action.candidate) } });
            });
            let dragged = null;
            overlay.addEventListener('dragstart', event => {
                dragged = event.target.closest('[data-collab-pool-student]');
                if (!dragged) return;
                event.dataTransfer?.setData('text/plain', dragged.dataset.collabPoolStudent);
                dragged.classList.add('is-dragging');
            });
            overlay.addEventListener('dragend', () => { dragged?.classList.remove('is-dragging'); dragged = null; });
            const targetGroup = event => dragged && event.target.closest('[data-collab-board-available]');
            overlay.addEventListener('dragover', event => {
                const card = targetGroup(event);
                if (card) { event.preventDefault(); card.classList.add('is-drop'); }
            });
            overlay.addEventListener('dragleave', event => targetGroup(event)?.classList.remove('is-drop'));
            overlay.addEventListener('drop', event => {
                const card = targetGroup(event);
                if (!card) return;
                event.preventDefault();
                card.classList.remove('is-drop');
                void assign(card.dataset.collabBoardGroup, dragged.dataset.collabPoolStudent);
            });
        },
    });
}

function render(root, state) {
    const loading = root.querySelector('[data-collab-loading]');
    const content = root.querySelector('[data-collab-content]');
    if (!state.snapshot) {
        if (loading) loading.hidden = false;
        if (content) content.hidden = true;
        return;
    }
    if (loading) loading.hidden = true;
    if (!content) return;

    content.hidden = false;
    for (const entry of root.querySelectorAll('.collab-entry-actions button:disabled')) {
        entry.disabled = false;
        entry.classList.remove('is-disabled');
        entry.removeAttribute('aria-disabled');
        entry.removeAttribute('data-lq-disabled');
    }
    const createEntry = root.querySelector('[data-collab-create-primary]');
    createEntry?.setAttribute('aria-expanded', String(Boolean(state.schemeCreateOpen || state.studentCreateOpen)));
    dispatchActivitySidebarCounts(state.snapshot);
    updateMyGroupBadge(state.snapshot);
    // The legacy assignment-based 小组 workbench has been retired — the unified
    // 分组 system (teacher random schemes + student invite groups) is the only
    // collaboration surface now.
    if (state.snapshot.role === 'teacher') {
        let list = content.querySelector('[data-collab-scheme-list]');
        if (!list) {
            list = document.createElement('div');
            list.dataset.collabSchemeList = '';
            content.replaceChildren(list);
        }
        let builder = content.querySelector('.collab-scheme-builder');
        if (state.schemeCreateOpen) {
            if (!builder) {
                list.insertAdjacentHTML('beforebegin', renderSchemeBuilder());
                builder = content.querySelector('.collab-scheme-builder');
                state.builderDropdowns = enhanceDropdowns(builder);
            }
            const count = state.snapshot.scheme_student_count ?? state.snapshot.students?.length ?? 0;
            const exempt = state.snapshot.scheme_exempt_count || 0;
            builder.querySelector('[data-collab-scheme-roster]').textContent = `参与 ${count} 人${exempt ? ` · ${exempt} 名重修／免修学生可手动加入` : ''}`;
        } else if (builder) {
            state.builderDropdowns.forEach(binding => binding.destroy());
            state.builderDropdowns = [];
            builder.remove();
        }
        list.innerHTML = renderSchemes(state.snapshot, state);
    } else {
        content.innerHTML = renderSchemes(state.snapshot, state);
    }
}

async function refresh(root, state, silent = false) {
    const version = state.snapshotVersion;
    const classOfferingId = root.dataset.classOfferingId || window.APP_CONFIG?.classOfferingId;
    const response = await apiFetch(`/api/collaboration/classrooms/${classOfferingId}/snapshot`, { silent });
    if (version !== state.snapshotVersion) return;
    applySnapshot(state, response);
    render(root, state);
}

function formValues(form) {
    const data = new FormData(form);
    return Object.fromEntries(data.entries());
}

function selectedValues(select) {
    return Array.from(select?.selectedOptions || []).map((option) => Number(option.value)).filter(Boolean);
}

async function handleCreate(root, state, form) {
    const classOfferingId = root.dataset.classOfferingId || window.APP_CONFIG?.classOfferingId;
    const values = formValues(form);
    const memberSelect = form.querySelector('[name="member_student_ids"]');
    const payload = {
        name: values.name,
        description: values.description,
        assignment_id: values.assignment_id,
        max_members: Number(values.max_members || 6),
        join_policy: values.join_policy || 'open',
        leader_student_id: values.leader_student_id || null,
        member_student_ids: selectedValues(memberSelect),
    };
    const response = await apiFetch(`/api/collaboration/classrooms/${classOfferingId}/groups`, {
        method: 'POST',
        body: payload,
    });
    state.createOpen = false;
    applySnapshot(state, response);
    state.detailTab = 'members';
    showToast(response.message || '小组已创建', 'success');
    render(root, state);
}

async function postAction(root, state, endpoint, message) {
    const response = await apiFetch(endpoint, { method: 'POST' });
    applySnapshot(state, response);
    showToast(response.message || message, 'success');
    render(root, state);
}

async function deleteAction(root, state, endpoint, message) {
    const response = await apiFetch(endpoint, { method: 'DELETE' });
    applySnapshot(state, response);
    showToast(response.message || message, 'success');
    render(root, state);
}

async function handleAddMember(root, state, form, groupId) {
    const values = formValues(form);
    if (!values.student_id) {
        showToast('请先选择学生', 'warning');
        return;
    }
    const response = await apiFetch(`/api/collaboration/groups/${groupId}/members`, {
        method: 'POST',
        body: { student_id: Number(values.student_id) },
    });
    applySnapshot(state, response);
    state.detailTab = 'members';
    showToast(response.message || '成员已加入', 'success');
    render(root, state);
}

async function handleUpload(root, state, form, groupId) {
    const input = form.querySelector('input[type="file"]');
    const file = input?.files?.[0];
    if (!file) {
        showToast('请选择文件', 'warning');
        return;
    }
    const data = new FormData(form);
    const response = await apiFetch(`/api/collaboration/groups/${groupId}/files`, {
        method: 'POST',
        body: data,
    });
    applySnapshot(state, response);
    state.detailTab = 'files';
    showToast(response.message || '文件已上传', 'success');
    render(root, state);
}

async function handleSubmission(root, state, form, groupId) {
    const payload = formValues(form);
    const response = await apiFetch(`/api/collaboration/groups/${groupId}/submission`, {
        method: 'PUT',
        body: payload,
    });
    applySnapshot(state, response);
    state.detailTab = 'submission';
    showToast(response.message || '成果已保存', 'success');
    render(root, state);
}

async function handlePeerReview(root, state, form, groupId) {
    const payload = formValues(form);
    payload.share_with_reviewee = form.querySelector('[name="share_with_reviewee"]')?.checked || false;
    ['responsibility_score', 'collaboration_score', 'quality_score', 'reviewee_student_id'].forEach((key) => {
        payload[key] = Number(payload[key] || 0);
    });
    const response = await apiFetch(`/api/collaboration/groups/${groupId}/peer-reviews`, {
        method: 'POST',
        body: payload,
    });
    applySnapshot(state, response);
    state.detailTab = 'reviews';
    showToast(response.message || '互评已保存', 'success');
    render(root, state);
}

async function handleBlogDraft(root, state, groupId, submissionId) {
    const response = await apiFetch(`/api/collaboration/groups/${groupId}/blog-draft`, {
        method: 'POST',
        body: { submission_id: Number(submissionId || 0) },
    });
    applySnapshot(state, response);
    state.detailTab = 'submission';
    showToast(response.message || '博客草稿已生成', 'success');
    render(root, state);
}

function closeOverlays() {
    return Promise.all(Array.from(collaborationOverlays, close => close()));
}

function applyAndRender(root, state, response) {
    applySnapshot(state, response);
    render(root, state);
}

async function handleSchemeCreate(root, state, form) {
    if (state.schemeCreating) return;
    const classOfferingId = root.dataset.classOfferingId || window.APP_CONFIG?.classOfferingId;
    const values = formValues(form);
    const payload = {
        name: values.name,
        description: values.description,
        min_members: Number(values.min_members || 0),
        max_members: Number(values.max_members || 0),
        group_count: values.group_count ? Number(values.group_count) : null,
        expires_at: values.expires_at || '',
        allocation_mode: values.allocation_mode,
    };
    const fingerprint = JSON.stringify(payload);
    if (state.schemeIntent?.fingerprint !== fingerprint) {
        const id = globalThis.crypto?.randomUUID?.() || `group-${Date.now()}-${Math.random().toString(36).slice(2)}`;
        state.schemeIntent = { id, fingerprint };
    }
    state.schemeCreating = true;
    const submit = form.querySelector('[type="submit"]');
    submit.disabled = true;
    form.inert = true;
    form.setAttribute('aria-busy', 'true');
    try {
        const response = await apiFetch(`/api/collaboration/classrooms/${classOfferingId}/schemes`, {
            method: 'POST',
            silent: true,
            body: { ...payload, request_id: state.schemeIntent.id },
        });
        state.schemeCreateOpen = false;
        state.schemeTab = 'current';
        state.schemeIntent = null;
        applyAndRender(root, state, response);
        const scheme = response.scheme;
        showToast(scheme ? `已创建「${scheme.name}」，共 ${scheme.group_count} 组，已分配 ${scheme.grouped_count} 人` : (response.message || '分组方案已创建'), 'success');
    } finally {
        state.schemeCreating = false;
        submit.disabled = false;
        form.inert = false;
        form.removeAttribute('aria-busy');
    }
}

async function openStudentCreate(root, state) {
    if (state.loadingCandidates || state.studentCreating) return;
    state.loadingCandidates = true;
    const cid = root.dataset.classOfferingId || window.APP_CONFIG?.classOfferingId;
    try {
        const data = await apiFetch(`/api/collaboration/classrooms/${cid}/invite-candidates`, { silent: true });
        state.inviteCandidates = data.candidates || [];
    } catch (error) {
        state.inviteCandidates = [];
        showToast(error.message || '同学名单加载失败，可先发起分组', 'error');
    } finally {
        state.loadingCandidates = false;
    }
    state.studentCreateOpen = true;
    render(root, state);
    root.querySelector('[data-collab-student-form] [name=name]')?.focus();
}

async function handleStudentCreate(root, state, form) {
    if (state.studentCreating) return;
    const classOfferingId = root.dataset.classOfferingId || window.APP_CONFIG?.classOfferingId;
    const name = String(form.querySelector('input[name="name"]')?.value || '').trim();
    const invitees = Array.from(form.querySelectorAll('[data-collab-invite-list] input:checked')).map((input) => Number(input.value));
    state.studentCreating = true;
    form.inert = true;
    form.setAttribute('aria-busy', 'true');
    try {
        const response = await apiFetch(`/api/collaboration/classrooms/${classOfferingId}/student-groups`, {
            method: 'POST',
            body: { name, invitee_student_ids: invitees },
        });
        state.studentCreateOpen = false;
        state.inviteCandidates = [];
        applyAndRender(root, state, response);
        showToast(response.message || '已发起分组', 'success');
    } finally {
        form.inert = false;
        form.removeAttribute('aria-busy');
        state.studentCreating = false;
    }
}

function showInviteOverlay(root, state, groupId, candidates) {
    showOverlay(`
        <div data-lq-component="layer" class="lq-domain-region collab-invite-overlay">
            <div class="collab-invite-overlay__head"><strong>邀请同学加入</strong><button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass collaboration-close-btn" data-collab-overlay-close aria-label="关闭">×</button></div>
            ${candidates.length ? renderInvitePicker(candidates) : '<p class="collaboration-muted">暂无可邀请的同学。</p>'}
            ${candidates.length ? `<button data-lq-component="button" type="button" class="lq-btn lq-btn--sm btn btn-primary lq-btn--prominent btn-sm" data-collab-invite-submit="${groupId}">发送邀请</button>` : ''}
        </div>
    `, {
        onMount(node, close) {
            node.querySelector('[data-collab-invite-submit]')?.addEventListener('click', async () => {
                const ids = Array.from(node.querySelectorAll('input:checked')).map((input) => Number(input.value));
                if (!ids.length) { showToast('请选择要邀请的同学', 'warning'); return; }
                try {
                    const response = await apiFetch(`/api/collaboration/groups/${groupId}/invite`, { method: 'POST', body: { invitee_student_ids: ids } });
                    applyAndRender(root, state, response);
                    showToast(response.message || '邀请已发送', 'success');
                    close();
                } catch (error) { showToast(error.message || '邀请失败', 'error'); }
            });
        },
    });
}

async function handleRandomJoin(root, state, schemeId) {
    const scheme = (state.snapshot?.schemes || []).find((item) => String(item.id) === String(schemeId));
    if (!scheme || state.randomJoining) return;
    state.randomJoining = true;
    try {
        const confirmed = await confirmRandomJoin(scheme);
        if (!confirmed) return;
        const response = await apiFetch(`/api/collaboration/schemes/${schemeId}/random-join`, { method: 'POST' });
        applyAndRender(root, state, response);
        showToast(response.message || '已加入小组', 'success');
        const newGroupId = response.result?.group_id;
        if (newGroupId) {
            closeOverlays();
            showGroupDetail(state.snapshot, newGroupId);
        }
    } finally {
        state.randomJoining = false;
    }
}

async function handleNominate(root, state, groupId, candidateId) {
    const response = await apiFetch(`/api/collaboration/groups/${groupId}/nominate-leader`, {
        method: 'POST',
        body: { candidate_student_id: Number(candidateId) },
    });
    applyAndRender(root, state, response);
    showToast(response.message || '已举荐组长', 'success');
    closeOverlays();
    showGroupDetail(state.snapshot, groupId);
}

async function handleGoalSave(root, state, form, groupId) {
    const range = form.querySelector('[data-collab-progress-range]');
    const response = await apiFetch(`/api/collaboration/groups/${groupId}/goal`, {
        method: 'PUT',
        body: {
            goal_text: String(form.querySelector('[name="goal_text"]')?.value || ''),
            progress_percent: Number(range?.value || 0),
        },
    });
    applyAndRender(root, state, response);
    showToast(response.message || '已更新目标与进度', 'success');
    closeOverlays();
    showGroupDetail(state.snapshot, groupId);
}

function bindOverlayEvents(root, state) {
    document.addEventListener('click', async (event) => {
        const topicTrigger = event.target.closest('[data-project-topics-open]');
        if (topicTrigger && state.snapshot) {
            openProjectTopics({ classId: root.dataset.classOfferingId, getSnapshot: () => state.snapshot, trigger: topicTrigger,
                findJoinButton: id => root.querySelector(`[data-collab-scheme-random-join="${CSS.escape(String(id))}"]`),
                schemeId: topicTrigger.dataset.ptScheme, refreshGroups: () => refresh(root, state, true) });
            return;
        }
        const memberBtn = event.target.closest('[data-collab-member-info]');
        if (memberBtn) {
            showMemberInfo(memberBtn);
            return;
        }
        const inviteMoreBtn = event.target.closest('[data-collab-invite-more]');
        if (inviteMoreBtn) {
            const groupId = inviteMoreBtn.dataset.collabInviteMore;
            const cid = root.dataset.classOfferingId || window.APP_CONFIG?.classOfferingId;
            let candidates = [];
            try {
                const data = await apiFetch(`/api/collaboration/classrooms/${cid}/invite-candidates?group_id=${groupId}`, { silent: true });
                candidates = data.candidates || [];
            } catch (error) { candidates = []; }
            showInviteOverlay(root, state, groupId, candidates);
            return;
        }
        const pmBtn = event.target.closest('[data-collab-pm]');
        if (pmBtn) {
            const identity = pmBtn.dataset.identity;
            const displayName = pmBtn.dataset.name || '';
            closeOverlays();
            // jump to the existing one-to-one private message feature
            window.dispatchEvent(new CustomEvent('lanshare:classroom-activity-workspace-command', { detail: { type: 'open-activity', key: 'discussion', scroll: true } }));
            window.dispatchEvent(new CustomEvent('classroom:open-private-message', { detail: { identity, displayName } }));
            return;
        }
        const nominateBtn = event.target.closest('[data-collab-nominate]');
        if (nominateBtn) {
            try {
                await handleNominate(root, state, nominateBtn.dataset.collabNominate, nominateBtn.dataset.candidate);
            } catch (error) {
                showToast(error.message || '举荐失败', 'error');
            }
            return;
        }
    });
    document.addEventListener('input', (event) => {
        const range = event.target.closest('[data-collab-progress-range]');
        if (!range) return;
        const output = range.parentElement?.querySelector('[data-collab-progress-output]');
        if (output) output.textContent = `${range.value}%`;
    });
    document.addEventListener('submit', async (event) => {
        const form = event.target;
        if (!(form instanceof HTMLFormElement)) return;
        if (form.dataset.collabGoalForm) {
            event.preventDefault();
            try {
                await handleGoalSave(root, state, form, form.dataset.collabGoalForm);
            } catch (error) {
                showToast(error.message || '保存失败', 'error');
            }
        }
    });

}

function bindEvents(root, state) {
    // Scheme group cards are <article> elements (not buttons) — handle their
    // click separately so own-group cards open the detail overlay.
    root.addEventListener('click', (event) => {
        if (event.target.closest('[data-collab-member-info], [data-project-topics-open]')) return;
        const openCard = event.target.closest('[data-collab-group-card]');
        if (openCard) {
            showGroupDetail(state.snapshot, openCard.dataset.collabGroupCard);
        }
    });

    root.addEventListener('click', async (event) => {
        const target = event.target.closest('button, a');
        if (!target) return;
        try {
            if (target.matches('[data-collab-create-primary]')) {
                if (!state.snapshot || state.schemeCreating || state.studentCreating) return;
                if (state.snapshot.role === 'teacher') {
                    state.schemeIntent = null;
                    state.schemeCreateOpen = !state.schemeCreateOpen;
                    render(root, state);
                    if (state.schemeCreateOpen) root.querySelector('[data-collab-scheme-form] [name=name]')?.focus();
                } else {
                    const limits = state.snapshot?.invite_limits || {};
                    if (Number(limits.active_group_count || 0) >= Number(limits.max_active_groups || 5)) {
                        showToast(`最多只能同时发起 ${limits.max_active_groups || 5} 个分组`, 'warning');
                        return;
                    }
                    if (state.studentCreateOpen) {
                        state.studentCreateOpen = false;
                        render(root, state);
                        return;
                    }
                    await openStudentCreate(root, state);
                }
            } else if (target.matches('[data-collab-scheme-create-open]')) {
                if (state.schemeCreating) return;
                state.schemeIntent = null;
                state.schemeCreateOpen = true;
                render(root, state);
            } else if (target.matches('[data-collab-scheme-create-close]')) {
                if (state.schemeCreating) return;
                state.schemeIntent = null;
                state.schemeCreateOpen = false;
                render(root, state);
                root.querySelector('[data-collab-create-primary]')?.focus();
            } else if (target.dataset.collabSchemeRandomJoin) {
                await handleRandomJoin(root, state, target.dataset.collabSchemeRandomJoin);
            } else if (target.dataset.collabSchemeBoard) {
                showSchemeBoard(root, state, target.dataset.collabSchemeBoard);
            } else if (target.dataset.collabSchemeTab) {
                state.schemeTab = target.dataset.collabSchemeTab;
                render(root, state);
                root.querySelector('[data-collab-scheme-tab][aria-selected=true]')?.focus({preventScroll:true});
            } else if (target.dataset.collabAdmission) {
                const restoreFocus = document.activeElement === target;
                target.disabled = true;
                try {
                    const response = await apiFetch(`/api/collaboration/schemes/${target.dataset.collabAdmission}/admission`, {
                        method: 'PUT', silent: true, body: { open: target.dataset.open === 'true' },
                    });
                    applyAndRender(root, state, response);
                    if (restoreFocus && document.activeElement === document.body) {
                        root.querySelector(`[data-collab-admission="${target.dataset.collabAdmission}"]`)?.focus({preventScroll:true});
                    }
                } finally {
                    target.disabled = false;
                }
            } else if (target.dataset.collabSchemeClose) {
                if (!window.confirm('确定结束该分组方案吗？结束后学生将无法再加入或修改，方案会归档到“历史组”。')) return;
                const response = await apiFetch(`/api/collaboration/schemes/${target.dataset.collabSchemeClose}/close`, { method: 'POST' });
                applyAndRender(root, state, response);
                showToast(response.message || '已结束方案', 'success');
            } else if (target.matches('[data-collab-student-create-open]')) {
                await openStudentCreate(root, state);
            } else if (target.matches('[data-collab-student-create-close]')) {
                if (state.studentCreating) return;
                state.studentCreateOpen = false;
                render(root, state);
                root.querySelector('[data-collab-create-primary]')?.focus();
            } else if (target.dataset.collabInviteAccept) {
                const response = await apiFetch(`/api/collaboration/invitations/${target.dataset.collabInviteAccept}/accept`, { method: 'POST' });
                applyAndRender(root, state, response);
                showToast(response.message || '已加入小组', 'success');
            } else if (target.dataset.collabInviteDecline) {
                const card = target.closest('[data-collab-invitation]');
                if (card) card.classList.add('is-leaving');
                const response = await apiFetch(`/api/collaboration/invitations/${target.dataset.collabInviteDecline}/decline`, { method: 'POST' });
                applyAndRender(root, state, response);
                showToast(response.message || '已拒绝邀请', 'success');
            } else if (target.matches('[data-collab-refresh]')) {
                await refresh(root, state);
                showToast('协作区已刷新', 'success');
            } else if (target.matches('[data-collab-create-open]')) {
                state.createOpen = true;
                render(root, state);
            } else if (target.matches('[data-collab-create-close]')) {
                state.createOpen = false;
                render(root, state);
            } else if (target.dataset.collabDetailTab) {
                state.detailTab = normalizeDetailTab(target.dataset.collabDetailTab);
                render(root, state);
            } else if (target.dataset.collabSelectGroup) {
                const nextGroupId = target.dataset.collabSelectGroup;
                if (nextGroupId !== state.selectedGroupId) {
                    state.detailTab = 'members';
                }
                state.selectedGroupId = nextGroupId;
                render(root, state);
            } else if (target.dataset.collabJoin) {
                await postAction(root, state, `/api/collaboration/groups/${target.dataset.collabJoin}/join`, '已加入小组');
            } else if (target.dataset.collabLeave) {
                await postAction(root, state, `/api/collaboration/groups/${target.dataset.collabLeave}/leave`, '已退出小组');
            } else if (target.dataset.collabRemoveMember) {
                await deleteAction(
                    root,
                    state,
                    `/api/collaboration/groups/${target.dataset.collabRemoveMember}/members/${target.dataset.studentId}`,
                    '成员已移出',
                );
            } else if (target.dataset.collabBlogDraft) {
                await handleBlogDraft(root, state, target.dataset.collabBlogDraft, target.dataset.submissionId);
            }
        } catch (error) {
            showToast(error.message || '协作操作失败', 'error');
        }
    });

    root.addEventListener('submit', async (event) => {
        const form = event.target;
        try {
            if (form.matches('[data-collab-scheme-form]')) {
                event.preventDefault();
                await handleSchemeCreate(root, state, form);
            } else if (form.matches('[data-collab-student-form]')) {
                event.preventDefault();
                await handleStudentCreate(root, state, form);
            } else if (form.matches('[data-collab-create-form]')) {
                event.preventDefault();
                await handleCreate(root, state, form);
            } else if (form.dataset.collabAddMember) {
                event.preventDefault();
                await handleAddMember(root, state, form, form.dataset.collabAddMember);
            } else if (form.dataset.collabUpload) {
                event.preventDefault();
                await handleUpload(root, state, form, form.dataset.collabUpload);
            } else if (form.dataset.collabSubmitWork) {
                event.preventDefault();
                await handleSubmission(root, state, form, form.dataset.collabSubmitWork);
            } else if (form.dataset.collabPeerReview) {
                event.preventDefault();
                await handlePeerReview(root, state, form, form.dataset.collabPeerReview);
            }
        } catch (error) {
            showToast(error.message || '协作操作失败', 'error');
        }
    });
}

export function initCollaborationPanel() {
    const root = document.querySelector('[data-collaboration-root]');
    if (!root) return;
    const state = {
        snapshot: null,
        snapshotVersion: 0,
        selectedGroupId: '',
        detailTab: 'members',
        createOpen: false,
        schemeCreateOpen: false,
        schemeCreating: false,
        schemeIntent: null,
        builderDropdowns: [],
        schemeTab: 'current',
        studentCreateOpen: false,
        studentCreating: false,
        loadingCandidates: false,
        randomJoining: false,
        inviteCandidates: [],
    };
    bindEvents(root, state);
    bindOverlayEvents(root, state);
    refresh(root, state, true).catch((error) => {
        const loading = root.querySelector('[data-collab-loading]');
        if (loading) {
            loading.textContent = '协作区加载失败，请稍后刷新。';
        }
        showToast(error.message || '协作区加载失败', 'error');
    });
}
