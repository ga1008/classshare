import { apiFetch } from '/static/js/api.js';
import { escapeHtml, showMessage } from '/static/js/ui.js';
import { LQ } from '/static/js/lq/index.js';
import { createDomainModal } from './lq/domain-modal.js';
import { createComponent } from './lq/components.js';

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
    profiles: parseJsonScript('gw-profiles-data', []),
    credentials: parseJsonScript('gw-credentials-data', []),
    overview: parseJsonScript('gw-overview-data', {}),
    capabilities: [],
};

const refs = {
    form: document.getElementById('gw-credential-form'),
    systemSelect: document.getElementById('gw-system-code'),
    username: document.getElementById('gw-username'),
    password: document.getElementById('gw-password'),
    saveBtn: document.getElementById('gw-save-btn'),
    refreshBtn: document.getElementById('gw-refresh-btn'),
    list: document.getElementById('gw-credential-list'),
    profileSystem: document.getElementById('gw-profile-system'),
    profileLogin: document.getElementById('gw-profile-login'),
    profileMethod: document.getElementById('gw-profile-method'),
    profileNote: document.getElementById('gw-profile-note'),
    // Modal auto-sync panel
    syncPanel: document.getElementById('gw-auto-sync-panel'),
    syncTitle: document.getElementById('gw-auto-sync-title'),
    syncMessage: document.getElementById('gw-auto-sync-message'),
    syncStages: document.getElementById('gw-auto-sync-stages'),
    // Main page connection card + live sync panel
    connStatusBadge: document.getElementById('gw-conn-status-badge'),
    connCard: document.getElementById('gw-connection-card'),
    mainSyncPanel: document.getElementById('gw-main-sync-panel'),
    mainSyncTitle: document.getElementById('gw-main-sync-title'),
    mainSyncMessage: document.getElementById('gw-main-sync-message'),
    mainSyncStages: document.getElementById('gw-main-sync-stages'),
    mainSyncDismiss: document.getElementById('gw-main-sync-dismiss'),
    // Overview metrics
    ovTotal: document.getElementById('gw-ov-total'),
    ovUnread: document.getElementById('gw-ov-unread'),
    ovWithFile: document.getElementById('gw-ov-with-file'),
    ovParsed: document.getElementById('gw-ov-parsed'),
    ovParseSub: document.getElementById('gw-ov-parse-sub'),
    ovLastSync: document.getElementById('gw-ov-last-sync'),
    ovNextSync: document.getElementById('gw-ov-next-sync'),
    ovParsePct: document.getElementById('gw-ov-parse-pct'),
    ovParseProgress: document.getElementById('gw-ov-parse-progress'),
    ovParseFill: document.getElementById('gw-ov-parse-fill'),
    // Controls
    accountManageBtn: document.getElementById('gw-account-manage-btn'),
    accountModal: document.getElementById('gw-account-modal'),
    accountModalClose: document.getElementById('gw-account-modal-close'),
    syncAllBtn: document.getElementById('gw-sync-all-btn'),
    capabilityRefreshBtn: document.getElementById('gw-capability-refresh-btn'),
    capabilityList: document.getElementById('gw-capability-list'),
};

const statusLabels = {
    verified: '已验证',
    failed: '验证失败',
    challenge_required: '需复核',
    unavailable: '暂不可用',
    unchecked: '未验证',
};

const statusTones = {
    verified: 'success',
    failed: 'danger',
    challenge_required: 'warning',
    unavailable: 'warning',
    unchecked: 'neutral',
};

const syncStatusLabels = {
    success: '已完成',
    partial_success: '部分完成',
    empty: '暂无新增',
    failed: '未完成',
    missing_credential: '未绑定账号',
    unknown: '未知',
};

const countLabels = {
    new: '新增',
    fetched: '抓取',
    stored: '入库',
    pages: '页数',
};

function currentProfile() {
    const selected = refs.systemSelect?.value || '';
    return state.profiles.find((item) => item.system_code === selected) || state.profiles[0] || null;
}

function setBusy(button, busy, label = '处理中') {
    if (!button) return;
    const target = button.querySelector?.('.lq-btn__label') || button;
    if (busy) {
        button.dataset.originalText = target.textContent;
        target.textContent = label;
        button.disabled = true;
    } else {
        target.textContent = button.dataset.originalText || target.textContent;
        button.disabled = false;
    }
}

function formatDateTime(value) {
    if (!value) return '';
    const text = String(value).trim();
    if (!text) return '';
    const normalized = text.replace('T', ' ').replace(/\.\d+$/, '').replace(/([+-]\d{2}:\d{2}|Z)$/i, '');
    return normalized.length >= 16 ? normalized.slice(0, 16) : normalized;
}

function syncStatusLabel(status) {
    return syncStatusLabels[status] || status || '未知';
}

function countLabel(key, value) {
    return `${countLabels[key] || key} ${Number(value || 0)}`;
}

function renderProfile() {
    const profile = currentProfile();
    if (!profile) {
        if (refs.profileSystem) refs.profileSystem.textContent = '-';
        if (refs.profileLogin) refs.profileLogin.textContent = '-';
        if (refs.profileMethod) refs.profileMethod.textContent = '-';
        if (refs.profileNote) refs.profileNote.textContent = '暂无可用公文通适配器。';
        return;
    }
    if (refs.profileSystem) refs.profileSystem.textContent = profile.system_name || '-';
    if (refs.profileLogin) refs.profileLogin.textContent = profile.login_url || '-';
    if (refs.profileMethod) {
        refs.profileMethod.textContent = profile.auth_method === 'sso_captcha'
            ? '统一认证 + 自动验证码识别'
            : (profile.auth_method || '-');
    }
    if (refs.profileNote) {
        refs.profileNote.textContent = profile.note || '该适配器用于统一认证登录校验与公文增量同步。';
    }
}

function renderOverview() {
    const ov = state.overview || {};
    const total = Number(ov.total || 0);
    const unread = Number(ov.unread || 0);
    const withFile = Number(ov.with_file || 0);
    const parsedDone = Number(ov.parsed_done || 0);
    const parsedPending = Number(ov.parsed_pending || 0);
    const parsedFailed = Number(ov.parsed_failed || 0);
    const pct = total > 0 ? Math.min(100, Math.round((parsedDone / total) * 100)) : 0;

    if (refs.ovTotal) refs.ovTotal.textContent = String(total);
    if (refs.ovUnread) refs.ovUnread.textContent = String(unread);
    if (refs.ovWithFile) refs.ovWithFile.textContent = `含附件 ${withFile} 篇`;
    if (refs.ovParsed) refs.ovParsed.textContent = String(parsedDone);
    if (refs.ovParseSub) {
        if (parsedPending > 0) refs.ovParseSub.textContent = `待解析 ${parsedPending} 篇`;
        else if (parsedFailed > 0) refs.ovParseSub.textContent = `解析失败 ${parsedFailed} 篇`;
        else refs.ovParseSub.textContent = '支持全文与表格检索';
    }
    if (refs.ovLastSync) {
        refs.ovLastSync.textContent = formatDateTime(ov.last_synced_at) || '尚未同步';
    }
    if (refs.ovNextSync) {
        const nextAt = formatDateTime(ov.next_auto_sync_at);
        refs.ovNextSync.textContent = nextAt
            ? `下次自动：${nextAt}`
            : `每 ${Number(ov.auto_sync_interval_hours || 6)} 小时错峰自动`;
    }
    if (refs.ovParsePct) refs.ovParsePct.textContent = `${pct}%`;
    if (refs.ovParseProgress) refs.ovParseProgress.setAttribute('aria-valuenow', String(pct));
    if (refs.ovParseFill) refs.ovParseFill.style.setProperty('--gw-parse-pct', `${pct}%`);
}

function renderConnectionHero() {
    if (!refs.connCard) return;
    const primary = state.credentials[0] || null;
    if (!primary) {
        refs.connStatusBadge?.replaceChildren(
            createComponent('chip', { label: '尚未绑定', kind: 'status', tone: 'warning', size: 'sm' })
        );
        refs.connCard.innerHTML = `
            <div class="gw-conn-hero">
                <div class="gw-conn-identity">
                    <h4 class="gw-conn-identity__name">尚未绑定统一认证账号</h4>
                    <p class="gw-help">绑定校园统一认证账号后，平台会自动识别验证码完成登录，并按每 6 小时错峰增量同步公文收件箱与附件。</p>
                </div>
                <div class="gw-conn-actions">
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--prominent" data-open-account-modal>绑定统一认证账号</button>
                </div>
            </div>`;
        return;
    }

    const status = primary.last_status || 'unchecked';
    const label = statusLabels[status] || status;
    const tone = statusTones[status] || 'neutral';
    refs.connStatusBadge?.replaceChildren(
        createComponent('chip', { label: status === 'verified' ? '已连接 · 校验通过' : label, kind: 'status', tone, size: 'sm' })
    );

    const verifiedAt = formatDateTime(primary.last_verified_at || primary.last_status_at || primary.updated_at) || '暂无';
    const title = primary.display_name
        ? `${primary.display_name}（${primary.username || '-'}）`
        : (primary.username || '-');
    const errorHtml = primary.last_error
        ? `<div class="gw-conn-error">最近异常：${escapeHtml(primary.last_error)}</div>`
        : '';

    refs.connCard.innerHTML = `
        <div class="gw-conn-hero">
            <div class="gw-conn-hero__top">
                <div class="gw-conn-identity">
                    <h4 class="gw-conn-identity__name">${escapeHtml(title)}</h4>
                    <div class="gw-conn-identity__meta">
                        <span>系统：${escapeHtml(primary.system_name || '校园公文通')}</span>
                        <span>密码：<span class="gw-password-mask">${primary.has_password ? '••••••••' : '未保存'}</span></span>
                        <span>上次校验：${escapeHtml(verifiedAt)}</span>
                    </div>
                </div>
            </div>
            ${errorHtml}
            <div class="gw-conn-actions">
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--soft" data-conn-action="verify" data-id="${primary.id}">重新验证连接</button>
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--glass" data-conn-action="edit" data-id="${primary.id}">更新账号密码</button>
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--sm lq-btn--ghost" data-conn-action="delete" data-id="${primary.id}">解绑账号</button>
            </div>
        </div>`;
}

function renderCapabilities() {
    if (!refs.capabilityList) return;
    if (!state.capabilities.length) {
        refs.capabilityList.innerHTML = '<div class="gw-empty">绑定并验证统一认证账号后即可查看同步范围与进度。</div>';
        return;
    }

    const fragment = document.createDocumentFragment();
    for (const item of state.capabilities) {
        const card = document.createElement('article');
        card.className = 'gw-sync-cap-item';

        const head = document.createElement('div');
        head.className = 'gw-sync-cap-head';
        const title = document.createElement('h4');
        title.textContent = item.label || '同步功能';

        const syncedAt = formatDateTime(item.last_synced_at);
        const statusChip = createComponent('chip', {
            label: item.has_synced ? (syncedAt ? `已同步 · ${syncedAt}` : '已同步') : '尚未同步',
            kind: 'status',
            tone: item.has_synced ? 'success' : 'neutral',
            size: 'sm',
        });
        head.append(title, statusChip);

        const desc = document.createElement('p');
        desc.className = 'gw-sync-cap-desc';
        desc.textContent = item.description || '';

        const statsRow = document.createElement('div');
        statsRow.className = 'gw-sync-cap-stats';
        const stats = Array.isArray(item.stats) ? item.stats : [];
        if (stats.length) {
            for (const stat of stats) {
                statsRow.append(createComponent('chip', {
                    label: `${stat.label || '统计'} ${Number(stat.value || 0)}`,
                    kind: 'tag',
                    tone: 'primary',
                    size: 'sm',
                }));
            }
        } else {
            statsRow.append(createComponent('chip', {
                label: item.status_text || '等待首次同步',
                kind: 'status',
                tone: 'neutral',
                size: 'sm',
            }));
        }

        const note = document.createElement('p');
        note.className = 'gw-sync-cap-note';
        note.textContent = item.safe_note || '';

        card.append(head, desc, statsRow, note);
        fragment.append(card);
    }
    refs.capabilityList.replaceChildren(fragment);
}

const accountModal = createDomainModal(refs.accountModal, {
    surface: refs.accountModal?.querySelector('.gw-modal'),
    initialFocus: refs.username,
});

function openAccountModal(trigger) {
    if (!refs.accountModal) return;
    accountModal.open({ trigger });
}

function closeAccountModal() {
    return accountModal.close();
}

function buildStageNodes(stages) {
    const fragment = document.createDocumentFragment();
    for (const stage of stages) {
        const article = document.createElement('article');
        article.className = 'gw-stage';
        const strong = document.createElement('strong');
        strong.textContent = `${stage.label || stage.key || '同步任务'} · ${syncStatusLabel(stage.status)}`;
        article.append(strong);
        if (stage.message) {
            const msg = document.createElement('small');
            msg.textContent = stage.message;
            article.append(msg);
        }
        const counts = stage.counts && typeof stage.counts === 'object' ? stage.counts : {};
        const entries = Object.entries(counts).filter(([, v]) => Number(v || 0) > 0);
        if (entries.length) {
            const countsRow = document.createElement('div');
            countsRow.className = 'gw-counts';
            for (const [k, v] of entries) {
                countsRow.append(createComponent('chip', { label: countLabel(k, v), kind: 'tag', tone: 'primary', size: 'sm' }));
            }
            article.append(countsRow);
        }
        if (Array.isArray(stage.warnings) && stage.warnings.length) {
            const warn = document.createElement('small');
            warn.textContent = `提示：${stage.warnings.slice(0, 2).join('；')}`;
            article.append(warn);
        }
        fragment.append(article);
    }
    return fragment;
}

function renderAutoSync(autoSync) {
    const targets = [
        { panel: refs.syncPanel, title: refs.syncTitle, msg: refs.syncMessage, stages: refs.syncStages },
        { panel: refs.mainSyncPanel, title: refs.mainSyncTitle, msg: refs.mainSyncMessage, stages: refs.mainSyncStages },
    ];
    for (const t of targets) {
        if (!t.panel || !t.msg || !t.stages) continue;
        if (!autoSync) {
            t.panel.hidden = true;
            continue;
        }
        t.panel.hidden = false;
        if (t.title) t.title.textContent = `公文同步：${syncStatusLabel(autoSync.status)}`;
        t.msg.textContent = autoSync.message || '系统已完成公文同步流程。';
        const stages = Array.isArray(autoSync.stages) ? autoSync.stages : [];
        t.stages.replaceChildren(buildStageNodes(stages));
    }
}

function fillCredentialForm(item) {
    if (!item) return;
    if (refs.systemSelect) {
        refs.systemSelect.value = item.system_code || refs.systemSelect.value;
        refs.systemSelect.dispatchEvent(new Event('input', { bubbles: true }));
    }
    if (refs.username) refs.username.value = item.username || '';
    if (refs.password) refs.password.value = '';
    renderProfile();
    refs.password?.focus({ preventScroll: true });
}

function renderCredentials() {
    renderConnectionHero();
    if (!refs.list) return;
    if (!state.credentials.length) {
        refs.list.innerHTML = '<div class="gw-empty">保存并验证统一认证账号后，可同步公文与附件。</div>';
        return;
    }
    const fragment = document.createDocumentFragment();
    for (const item of state.credentials) {
        const status = item.last_status || 'unchecked';
        const verifiedAt = formatDateTime(item.last_verified_at || item.last_status_at || item.updated_at) || '暂无';
        const card = document.createElement('article');
        card.className = 'gw-credential';
        card.dataset.credentialId = String(item.id);

        const head = document.createElement('div');
        head.append(createComponent('chip', {
            label: statusLabels[status] || status,
            kind: 'status',
            tone: statusTones[status] || 'neutral',
            size: 'sm',
        }));
        const h4 = document.createElement('h4');
        h4.textContent = `${item.system_name || '-'}${item.display_name ? `（${item.display_name}）` : ''}`;
        head.append(h4);

        const meta = document.createElement('div');
        meta.className = 'gw-meta';
        meta.innerHTML = `
            <span>账号：${escapeHtml(item.username || '-')}</span>
            <span>密码：<span class="gw-password-mask">${item.has_password ? '••••••••' : '未保存'}</span></span>
            <span>校验时间：${escapeHtml(verifiedAt)}</span>
            ${item.last_error ? `<span>最近错误：${escapeHtml(item.last_error)}</span>` : ''}`;
        head.append(meta);

        const actions = document.createElement('div');
        actions.className = 'gw-actions';
        actions.append(
            createComponent('button', { label: '同步公文', variant: 'prominent', size: 'sm', attrs: { 'data-action': 'sync', 'data-id': String(item.id) } }),
            createComponent('button', { label: '修改', variant: 'glass', size: 'sm', attrs: { 'data-action': 'edit', 'data-id': String(item.id) } }),
            createComponent('button', { label: '重新验证', variant: 'glass', size: 'sm', attrs: { 'data-action': 'verify', 'data-id': String(item.id) } }),
            createComponent('button', { label: '删除', variant: 'destructive', size: 'sm', attrs: { 'data-action': 'delete', 'data-id': String(item.id) } }),
        );

        card.append(head, actions);
        fragment.append(card);
    }
    refs.list.replaceChildren(fragment);
}

async function refreshCapabilities() {
    setBusy(refs.capabilityRefreshBtn, true, '刷新中');
    try {
        const result = await apiFetch('/api/manage/system/gongwen-sync-capabilities');
        state.capabilities = result.capabilities || [];
        if (result.overview) {
            state.overview = result.overview;
            renderOverview();
        }
        renderCapabilities();
    } catch (error) {
        if (refs.capabilityList) refs.capabilityList.innerHTML = '<div class="gw-empty">读取同步功能失败。</div>';
        showMessage(error.message || '读取公文同步功能失败。', 'error');
    } finally {
        setBusy(refs.capabilityRefreshBtn, false);
    }
}

async function refreshCredentials() {
    setBusy(refs.refreshBtn, true, '刷新中');
    try {
        const result = await apiFetch('/api/manage/system/gongwen-credentials');
        state.credentials = result.credentials || [];
        renderCredentials();
        await refreshCapabilities();
    } catch (error) {
        showMessage(error.message || '刷新公文对接状态失败。', 'error');
    } finally {
        setBusy(refs.refreshBtn, false);
    }
}

async function saveCredential(event) {
    event.preventDefault();
    const formData = new FormData(refs.form);
    const payload = Object.fromEntries(formData.entries());
    payload.enabled = true;
    if (!payload.username || !payload.password) {
        showMessage('请填写统一认证账号和密码。', 'warning');
        return;
    }
    setBusy(refs.saveBtn, true, '正在登录校验');
    renderAutoSync(null);
    try {
        const result = await apiFetch('/api/manage/system/gongwen-credentials', { method: 'POST', body: payload });
        state.credentials = result.credentials || [];
        refs.password.value = '';
        renderCredentials();
        renderAutoSync(result.auto_sync);
        await refreshCapabilities();
        showMessage(result.message || '账号已验证并保存，正在同步公文。', 'success');
    } catch (error) {
        showMessage(error.message || '统一认证账号校验失败。', 'error');
    } finally {
        setBusy(refs.saveBtn, false);
    }
}

async function verifyCredential(id, button) {
    setBusy(button, true, '验证中');
    renderAutoSync(null);
    try {
        const result = await apiFetch(`/api/manage/system/gongwen-credentials/${id}/verify`, { method: 'POST' });
        state.credentials = result.credentials || [];
        renderCredentials();
        renderAutoSync(result.auto_sync);
        await refreshCapabilities();
        showMessage(result.message || '公文通连接校验完成。', result.status === 'success' ? 'success' : 'warning');
    } catch (error) {
        showMessage(error.message || '重新验证失败。', 'error');
    } finally {
        setBusy(button, false);
    }
}

async function syncGongwen(button) {
    setBusy(button, true, '同步中');
    renderAutoSync(null);
    try {
        const result = await apiFetch('/api/manage/system/gongwen-sync', { method: 'POST' });
        renderAutoSync(result.auto_sync);
        await refreshCapabilities();
        showMessage(result.message || '公文同步已完成。', result.status === 'failed' ? 'warning' : 'success');
    } catch (error) {
        showMessage(error.message || '公文同步失败。', 'error');
    } finally {
        setBusy(button, false);
    }
}

async function deleteCredential(id, button) {
    if (button?.disabled) return;
    const confirmed = await LQ.confirm({
        title: '删除公文通对接',
        message: '确定删除这个公文通对接吗？已同步的公文不会被删除。',
        confirmLabel: '删除',
        danger: true,
    });
    if (!confirmed) return;
    setBusy(button, true, '删除中');
    try {
        const result = await apiFetch(`/api/manage/system/gongwen-credentials/${id}`, { method: 'DELETE' });
        state.credentials = result.credentials || [];
        renderCredentials();
        renderAutoSync(null);
        await refreshCapabilities();
        showMessage(result.message || '公文通对接已删除。', 'success');
    } catch (error) {
        showMessage(error.message || '删除失败。', 'error');
    } finally {
        setBusy(button, false);
    }
}

// Wiring
refs.form?.addEventListener('submit', saveCredential);
refs.systemSelect?.addEventListener('change', renderProfile);
refs.refreshBtn?.addEventListener('click', refreshCredentials);
refs.accountManageBtn?.addEventListener('click', (event) => openAccountModal(event.currentTarget));
refs.accountModalClose?.addEventListener('click', closeAccountModal);
refs.accountModal?.addEventListener('click', (event) => {
    if (event.target === refs.accountModal) closeAccountModal();
});
refs.syncAllBtn?.addEventListener('click', (event) => syncGongwen(event.currentTarget));
refs.capabilityRefreshBtn?.addEventListener('click', refreshCapabilities);
refs.mainSyncDismiss?.addEventListener('click', () => {
    if (refs.mainSyncPanel) refs.mainSyncPanel.hidden = true;
});

refs.connCard?.addEventListener('click', (event) => {
    const openBtn = event.target.closest('[data-open-account-modal]');
    if (openBtn) {
        openAccountModal(openBtn);
        return;
    }
    const actionBtn = event.target.closest('button[data-conn-action]');
    if (!actionBtn) return;
    const id = actionBtn.dataset.id;
    const action = actionBtn.dataset.connAction;
    if (!id) return;
    if (action === 'verify') verifyCredential(id, actionBtn);
    else if (action === 'edit') {
        openAccountModal(actionBtn);
        fillCredentialForm(state.credentials.find((c) => String(c.id) === String(id)));
    } else if (action === 'delete') deleteCredential(id, actionBtn);
});

refs.list?.addEventListener('click', (event) => {
    const button = event.target.closest('button[data-action]');
    if (!button) return;
    const id = button.dataset.id;
    if (!id) return;
    if (button.dataset.action === 'edit') {
        fillCredentialForm(state.credentials.find((c) => String(c.id) === String(id)));
    } else if (button.dataset.action === 'verify') {
        verifyCredential(id, button);
    } else if (button.dataset.action === 'sync') {
        syncGongwen(button);
    } else if (button.dataset.action === 'delete') {
        deleteCredential(id, button);
    }
});

renderProfile();
renderOverview();
renderCredentials();
renderAutoSync(null);
refreshCapabilities();
