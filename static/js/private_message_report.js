/**
 * Shared Private-Message Report (举报) modal controller.
 * Built on LQ Dialog (createDialog / openDialog) and chat_attachment_preview.js.
 * Consumers: message_center.js, classroom_private_messages.js.
 */
import { apiFetch } from './api.js';
import { escapeHtml, formatDate, showToast } from './ui.js';
import {
    classifyAttachment,
    extractClipboardFiles,
    formatAttachmentBytes,
    getAttachmentTypeSvg,
    openAttachmentPreviewModal,
} from './chat_attachment_preview.js';

const DEFAULT_MAX_EXTRA_FILES = 8;
const DEFAULT_MAX_EXTRA_BYTES = 50 * 1024 * 1024;
const DEFAULT_MAX_DESC = 4000;

export async function openPrivateMessageReportModal({
    contactIdentity,
    classOfferingId = null,
    trigger = null,
    onSubmitted = null,
} = {}) {
    if (!contactIdentity) {
        showToast('请先选择要举报的联系人', 'warning');
        return false;
    }

    const [{ createDialog, openDialog }, { createComponent }] = await Promise.all([
        import('./lq/dialogs.js'),
        import('./lq/components.js'),
    ]);

    const body = document.createElement('div');
    body.className = 'lq-report-modal__body';
    body.innerHTML = '<div class="lq-report-modal__loading">正在加载被举报人信息与会话记录…</div>';

    const footer = document.createElement('div');
    footer.className = 'lq-report-modal__footer';

    const statusLine = document.createElement('span');
    statusLine.className = 'lq-report-modal__recipient-hint';
    statusLine.textContent = '将发送给超管与相关教师（若为同一人仅发送一次）';

    const footerActions = document.createElement('div');
    footerActions.className = 'lq-report-modal__footer-actions';

    const cancelBtn = createComponent('button', { label: '取消', variant: 'ghost', size: 'sm' });
    const submitBtn = createComponent('button', {
        label: '确认举报',
        variant: 'destructive',
        size: 'sm',
        disabled: true,
        attrs: { 'data-report-submit': '' },
    });
    footerActions.append(cancelBtn, submitBtn);
    footer.append(statusLine, footerActions);

    const dialog = createDialog({
        title: '举报私信联系人',
        size: 'lg',
        closeLabel: '关闭举报窗口',
        body,
        footer,
    });
    dialog.classList.add('lq-report-dialog');

    const abortController = new AbortController();
    let submitting = false;
    let submitted = false;
    let contextData = null;
    let selectedReason = 'harassment';
    const selectedMessageIds = new Set();
    const selectedAttachmentIds = new Set();
    const extraFiles = [];
    let nextExtraId = 1;
    let descTextarea = null;
    let counterEl = null;
    let extraListEl = null;
    let errorBannerEl = null;
    let dialogHandle = null;

    const cleanupUrls = () => {
        for (const item of extraFiles) {
            if (item.previewUrl) URL.revokeObjectURL(item.previewUrl);
        }
        extraFiles.length = 0;
    };

    const requestClose = () => {
        if (submitting) return;
        dialog.querySelector('[data-lq-dialog-close]')?.click();
    };
    cancelBtn.addEventListener('click', requestClose);

    let resolveClosed;
    const closedPromise = new Promise((resolve) => {
        resolveClosed = resolve;
    });
    const finishDialog = () => {
        abortController.abort();
        cleanupUrls();
        resolveClosed();
    };
    dialogHandle = openDialog(dialog, {
        trigger,
        beforeClose: () => !submitting,
        onClose: finishDialog,
        onDestroy: finishDialog,
    });

    const setError = (message) => {
        if (!errorBannerEl) return;
        errorBannerEl.textContent = message || '';
        errorBannerEl.hidden = !message;
    };

    const setButtonDisabled = (button, isDisabled) => {
        const flag = Boolean(isDisabled);
        button.disabled = flag;
        button.classList.toggle('is-disabled', flag);
        if (flag) {
            button.setAttribute('aria-disabled', 'true');
            button.setAttribute('data-lq-disabled', 'true');
        } else {
            button.removeAttribute('aria-disabled');
            button.removeAttribute('data-lq-disabled');
        }
    };

    const syncSubmitAvailability = () => {
        if (!contextData || submitting) {
            setButtonDisabled(submitBtn, true);
            return;
        }
        const hasDesc = Boolean(descTextarea?.value.trim());
        const hasEvidence = selectedMessageIds.size > 0 || selectedAttachmentIds.size > 0 || extraFiles.length > 0;
        setButtonDisabled(submitBtn, !(hasDesc || hasEvidence));
    };

    const renderExtraFiles = () => {
        if (!extraListEl) return;
        extraListEl.replaceChildren();
        extraListEl.hidden = extraFiles.length === 0;
        for (const entry of extraFiles) {
            const info = classifyAttachment(entry.file);
            const chip = document.createElement('div');
            chip.className = 'lq-report-extra-chip';

            const previewBtn = document.createElement('button');
            previewBtn.type = 'button';
            previewBtn.className = 'lq-report-extra-chip__preview';
            previewBtn.setAttribute('aria-label', `预览补充材料 ${entry.file.name}`);
            if (info.isImage && entry.previewUrl) {
                const img = document.createElement('img');
                img.src = entry.previewUrl;
                img.alt = entry.file.name;
                previewBtn.appendChild(img);
            } else {
                const badge = document.createElement('span');
                badge.className = 'lq-att-card__badge';
                badge.dataset.tone = info.tone;
                badge.innerHTML = `${getAttachmentTypeSvg(info.kind)}<em>${escapeHtml(info.badgeText)}</em>`;
                previewBtn.appendChild(badge);
            }
            const meta = document.createElement('span');
            meta.className = 'lq-report-extra-chip__meta';
            meta.innerHTML = `<strong>${escapeHtml(entry.file.name)}</strong><small>${escapeHtml([info.typeLabel, formatAttachmentBytes(entry.file.size)].filter(Boolean).join(' · '))}</small>`;
            previewBtn.appendChild(meta);
            previewBtn.addEventListener('click', () => {
                void openAttachmentPreviewModal(
                    { file: entry.file, previewUrl: entry.previewUrl, name: entry.file.name, file_size: entry.file.size },
                    {
                        siblings: extraFiles.map((it) => ({ file: it.file, previewUrl: it.previewUrl, name: it.file.name, file_size: it.file.size })),
                        trigger: previewBtn,
                        parentLayer: dialogHandle,
                    },
                );
            });

            const removeBtn = createComponent('button', {
                icon: 'x',
                variant: 'ghost',
                size: 'sm',
                attrs: { 'aria-label': `移除 ${entry.file.name}`, title: '移除' },
            });
            removeBtn.addEventListener('click', () => {
                const idx = extraFiles.findIndex((item) => item.id === entry.id);
                if (idx >= 0) {
                    const [removed] = extraFiles.splice(idx, 1);
                    if (removed.previewUrl) URL.revokeObjectURL(removed.previewUrl);
                    renderExtraFiles();
                    syncSubmitAvailability();
                }
            });

            chip.append(previewBtn, removeBtn);
            extraListEl.appendChild(chip);
        }
        syncSubmitAvailability();
    };

    const addExtraFiles = (fileList) => {
        const incoming = Array.from(fileList || []);
        if (!incoming.length) return;
        const maxFiles = Number(contextData?.limits?.max_extra_files || DEFAULT_MAX_EXTRA_FILES);
        const maxBytes = Number(contextData?.limits?.max_extra_file_bytes || DEFAULT_MAX_EXTRA_BYTES);
        const remaining = maxFiles - extraFiles.length;
        if (remaining <= 0) {
            showToast(`补充材料最多上传 ${maxFiles} 个文件`, 'warning');
            return;
        }
        for (const file of incoming.slice(0, remaining)) {
            if (!file.size) {
                showToast(`空文件「${file.name || '未命名'}」已忽略`, 'warning');
                continue;
            }
            if (file.size > maxBytes) {
                showToast(`「${file.name}」超过 ${formatAttachmentBytes(maxBytes)}，已忽略`, 'warning');
                continue;
            }
            const info = classifyAttachment(file);
            extraFiles.push({
                id: nextExtraId++,
                file,
                previewUrl: info.isImage ? URL.createObjectURL(file) : '',
            });
        }
        renderExtraFiles();
    };

    const renderForm = () => {
        const reported = contextData.reported_user || {};
        const messages = Array.isArray(contextData.messages) ? contextData.messages : [];
        const attachments = Array.isArray(contextData.attachments) ? contextData.attachments : [];
        const recipients = Array.isArray(contextData.recipients) ? contextData.recipients : [];
        const reasons = Array.isArray(contextData.reason_options) ? contextData.reason_options : [];
        const maxDesc = Number(contextData.limits?.max_description_length || DEFAULT_MAX_DESC);

        // Pre-select up to 8 recent incoming messages from the reported user as default evidence.
        const incomingMessages = messages.filter((msg) => !msg.is_outgoing);
        incomingMessages.slice(-8).forEach((msg) => selectedMessageIds.add(Number(msg.id)));
        // Also pre-select attachments from those pre-selected messages.
        attachments.forEach((att) => {
            if (selectedMessageIds.has(Number(att.message_id))) {
                selectedAttachmentIds.add(Number(att.id));
            }
        });

        body.replaceChildren();

        errorBannerEl = document.createElement('div');
        errorBannerEl.className = 'lq-alert lq-report-modal__error';
        errorBannerEl.dataset.lqStatus = '';
        errorBannerEl.dataset.lqToneLevel = 'danger';
        errorBannerEl.setAttribute('role', 'alert');
        errorBannerEl.hidden = true;
        body.appendChild(errorBannerEl);

        // 1. Reported User Status Card
        const targetSection = document.createElement('section');
        targetSection.className = 'lq-report-section lq-report-target';
        const initials = String(reported.display_name || '?').trim().slice(0, 1);
        const metaItems = [
            reported.class_name ? `班级：${reported.class_name}` : '',
            reported.course_name ? `课程：${reported.course_name}` : '',
            reported.student_id_number ? `学号：${reported.student_id_number}` : '',
            `共 ${Number(reported.total_message_count || 0)} 条私信记录`,
        ].filter(Boolean);
        targetSection.innerHTML = `
            <div class="lq-report-target__avatar lq-avatar" data-size="40" aria-hidden="true">
                ${reported.avatar_url
                    ? `<img src="${escapeHtml(reported.avatar_url)}" alt="" onerror="this.remove()">`
                    : ''}
                <span>${escapeHtml(initials)}</span>
            </div>
            <div class="lq-report-target__info">
                <div class="lq-report-target__head">
                    <strong>${escapeHtml(reported.display_name || '联系人')}</strong>
                    <span class="lq-chip" data-tone="neutral" data-size="sm"><span class="lq-chip__label">${escapeHtml(reported.role_label || '')}</span></span>
                    <span class="lq-chip" data-tone="info" data-size="sm"><span class="lq-chip__label">${escapeHtml(reported.account_status_label || '正常')}</span></span>
                    ${reported.is_blocked ? '<span class="lq-chip" data-tone="danger" data-size="sm"><span class="lq-chip__label">已拉黑</span></span>' : ''}
                </div>
                <p class="lq-report-target__meta">${escapeHtml(metaItems.join(' · ') || reported.subtitle || '')}</p>
            </div>
        `;
        body.appendChild(targetSection);

        // 2. Reason category chips
        if (reasons.length) {
            selectedReason = reasons[0].value;
            const reasonSection = document.createElement('section');
            reasonSection.className = 'lq-report-section';
            const label = document.createElement('div');
            label.className = 'lq-report-section__title';
            label.textContent = '举报类型';
            const chipRow = document.createElement('div');
            chipRow.className = 'lq-report-reasons';
            chipRow.setAttribute('role', 'radiogroup');
            chipRow.setAttribute('aria-label', '举报类型');

            const reasonButtons = [];
            reasons.forEach((opt) => {
                const chip = createComponent('chip', {
                    label: opt.label,
                    kind: 'filter',
                    tone: 'primary',
                    size: 'sm',
                    pressed: opt.value === selectedReason,
                    attrs: { 'data-report-reason': opt.value },
                });
                chip.addEventListener('click', () => {
                    selectedReason = opt.value;
                    reasonButtons.forEach((btn) => {
                        btn.setAttribute('aria-pressed', String(btn.dataset.reportReason === selectedReason));
                    });
                });
                reasonButtons.push(chip);
                chipRow.appendChild(chip);
            });
            reasonSection.append(label, chipRow);
            body.appendChild(reasonSection);
        }

        // 3. Conversation Messages Selection
        const msgSection = document.createElement('section');
        msgSection.className = 'lq-report-section';
        const msgHead = document.createElement('div');
        msgHead.className = 'lq-report-section__head';
        const msgTitle = document.createElement('span');
        msgTitle.className = 'lq-report-section__title';
        const updateMsgTitle = () => {
            msgTitle.textContent = `附带对话记录（已选 ${selectedMessageIds.size} / ${messages.length}）`;
        };
        updateMsgTitle();

        const msgTools = document.createElement('div');
        msgTools.className = 'lq-report-section__tools';
        const msgCheckboxes = new Map();
        const applyMsgSelection = (predicate) => {
            selectedMessageIds.clear();
            messages.forEach((msg) => {
                const checked = Boolean(predicate(msg));
                if (checked) selectedMessageIds.add(Number(msg.id));
                const box = msgCheckboxes.get(Number(msg.id));
                if (box) box.checked = checked;
            });
            updateMsgTitle();
            syncSubmitAvailability();
        };
        if (messages.length) {
            const btnIncoming = createComponent('button', { label: '仅对方', variant: 'ghost', size: 'sm' });
            const btnAll = createComponent('button', { label: '全选', variant: 'ghost', size: 'sm' });
            const btnClear = createComponent('button', { label: '清空', variant: 'ghost', size: 'sm' });
            btnIncoming.addEventListener('click', () => applyMsgSelection((m) => !m.is_outgoing));
            btnAll.addEventListener('click', () => applyMsgSelection(() => true));
            btnClear.addEventListener('click', () => applyMsgSelection(() => false));
            msgTools.append(btnIncoming, btnAll, btnClear);
        }
        msgHead.append(msgTitle, msgTools);
        msgSection.appendChild(msgHead);

        if (!messages.length) {
            const empty = document.createElement('p');
            empty.className = 'lq-report-empty';
            empty.textContent = '当前会话暂无文字记录，可直接填写补充说明或上传截图/压缩包材料。';
            msgSection.appendChild(empty);
        } else {
            const list = document.createElement('div');
            list.className = 'lq-report-messages';
            messages.forEach((msg) => {
                const msgId = Number(msg.id);
                const row = document.createElement('label');
                row.className = `lq-report-msg-row${msg.is_outgoing ? ' is-outgoing' : ''}`;
                const cb = document.createElement('input');
                cb.type = 'checkbox';
                cb.className = 'lq-checkbox';
                cb.checked = selectedMessageIds.has(msgId);
                cb.addEventListener('change', () => {
                    if (cb.checked) selectedMessageIds.add(msgId);
                    else selectedMessageIds.delete(msgId);
                    updateMsgTitle();
                    syncSubmitAvailability();
                });
                msgCheckboxes.set(msgId, cb);

                const main = document.createElement('span');
                main.className = 'lq-report-msg-row__main';
                const attCount = Array.isArray(msg.attachments) ? msg.attachments.length : 0;
                const snippet = String(msg.content || '').trim() || (attCount ? `[${attCount} 个附件]` : '(空消息)');
                main.innerHTML = `
                    <span class="lq-report-msg-row__meta">
                        <strong>${escapeHtml(msg.sender_display_name || (msg.is_outgoing ? '我' : reported.display_name || '对方'))}</strong>
                        <small>${escapeHtml(formatDate(msg.created_at || ''))}</small>
                        ${attCount ? `<small>· ${attCount} 个附件</small>` : ''}
                    </span>
                    <span class="lq-report-msg-row__text">${escapeHtml(snippet)}</span>
                `;
                row.append(cb, main);
                list.appendChild(row);
            });
            msgSection.appendChild(list);
        }
        body.appendChild(msgSection);

        // 4. Existing Conversation Attachments Selection
        if (attachments.length) {
            const attSection = document.createElement('section');
            attSection.className = 'lq-report-section';
            const attHead = document.createElement('div');
            attHead.className = 'lq-report-section__head';
            const attTitle = document.createElement('span');
            attTitle.className = 'lq-report-section__title';
            const updateAttTitle = () => {
                attTitle.textContent = `附带会话附件（已选 ${selectedAttachmentIds.size} / ${attachments.length}）`;
            };
            updateAttTitle();
            attHead.appendChild(attTitle);
            attSection.appendChild(attHead);

            const attGrid = document.createElement('div');
            attGrid.className = 'lq-report-attachments';
            attachments.forEach((att) => {
                const attId = Number(att.id);
                const info = classifyAttachment(att);
                const item = document.createElement('div');
                item.className = 'lq-report-att-item';

                const cb = document.createElement('input');
                cb.type = 'checkbox';
                cb.className = 'lq-checkbox';
                cb.checked = selectedAttachmentIds.has(attId);
                cb.setAttribute('aria-label', `附带附件 ${att.name || '附件'}`);
                cb.addEventListener('change', () => {
                    if (cb.checked) selectedAttachmentIds.add(attId);
                    else selectedAttachmentIds.delete(attId);
                    updateAttTitle();
                    syncSubmitAvailability();
                });

                const previewBtn = document.createElement('button');
                previewBtn.type = 'button';
                previewBtn.className = 'lq-report-att-item__btn';
                previewBtn.innerHTML = info.isImage
                    ? `<img src="${escapeHtml(att.thumbnail_url || att.url || '')}" alt="${escapeHtml(att.name || '图片')}" loading="lazy">
                       <span><strong>${escapeHtml(att.name || '图片')}</strong><small>${escapeHtml(formatAttachmentBytes(att.file_size))}</small></span>`
                    : `<span class="lq-att-card__badge" data-tone="${escapeHtml(info.tone)}">${getAttachmentTypeSvg(info.kind)}<em>${escapeHtml(info.badgeText)}</em></span>
                       <span><strong>${escapeHtml(att.name || '附件')}</strong><small>${escapeHtml([info.typeLabel, formatAttachmentBytes(att.file_size)].filter(Boolean).join(' · '))}</small></span>`;
                previewBtn.addEventListener('click', () => {
                    void openAttachmentPreviewModal(att, {
                        siblings: attachments,
                        trigger: previewBtn,
                        parentLayer: dialogHandle,
                    });
                });

                item.append(cb, previewBtn);
                attGrid.appendChild(item);
            });
            attSection.appendChild(attGrid);
            body.appendChild(attSection);
        }

        // 5. Supplemental Description + Extra Materials Upload (screenshots, archives, docs, Ctrl+V paste)
        const extraSection = document.createElement('section');
        extraSection.className = 'lq-report-section';
        const descHead = document.createElement('div');
        descHead.className = 'lq-report-section__head';
        const descLabel = document.createElement('label');
        descLabel.className = 'lq-report-section__title';
        descLabel.htmlFor = 'lq-report-description-input';
        descLabel.textContent = '补充说明与额外材料';
        counterEl = document.createElement('span');
        counterEl.className = 'lq-report-counter';
        counterEl.textContent = `0 / ${maxDesc}`;
        descHead.append(descLabel, counterEl);

        descTextarea = document.createElement('textarea');
        descTextarea.id = 'lq-report-description-input';
        descTextarea.className = 'lq-textarea lq-report-textarea';
        descTextarea.rows = 3;
        descTextarea.maxLength = maxDesc;
        descTextarea.placeholder = '说明具体情况（支持 Ctrl+V 直接粘贴截图或文件作为补充材料）…';
        descTextarea.addEventListener('input', () => {
            counterEl.textContent = `${descTextarea.value.length} / ${maxDesc}`;
            syncSubmitAvailability();
        });
        descTextarea.addEventListener('paste', (event) => {
            const pasted = extractClipboardFiles(event.clipboardData);
            if (pasted.length) {
                event.preventDefault();
                addExtraFiles(pasted);
            }
        });

        const fileInput = document.createElement('input');
        fileInput.type = 'file';
        fileInput.multiple = true;
        fileInput.hidden = true;
        fileInput.setAttribute('aria-label', '上传补充证据材料');
        fileInput.addEventListener('change', () => {
            addExtraFiles(fileInput.files);
            fileInput.value = '';
        });

        const dropZone = document.createElement('div');
        dropZone.className = 'lq-report-dropzone';
        const uploadBtn = createComponent('button', {
            label: '添加截图 / 压缩包 / 材料',
            icon: 'upload',
            variant: 'soft',
            size: 'sm',
        });
        uploadBtn.addEventListener('click', () => fileInput.click());
        const dropHint = document.createElement('span');
        dropHint.className = 'lq-report-dropzone__hint';
        dropHint.textContent = '支持图片、ZIP/RAR/7Z 压缩包、PDF、文档等（最多 8 个，单个 ≤ 50MB，可拖拽或 Ctrl+V 粘贴）';
        dropZone.append(uploadBtn, dropHint);
        dropZone.addEventListener('dragover', (event) => {
            if (Array.from(event.dataTransfer?.types || []).includes('Files')) {
                event.preventDefault();
                dropZone.classList.add('is-dragover');
            }
        });
        dropZone.addEventListener('dragleave', (event) => {
            if (!dropZone.contains(event.relatedTarget)) dropZone.classList.remove('is-dragover');
        });
        dropZone.addEventListener('drop', (event) => {
            const files = Array.from(event.dataTransfer?.files || []);
            if (!files.length) return;
            event.preventDefault();
            dropZone.classList.remove('is-dragover');
            addExtraFiles(files);
        });

        extraListEl = document.createElement('div');
        extraListEl.className = 'lq-report-extra-list';
        extraListEl.hidden = true;

        extraSection.append(descHead, descTextarea, fileInput, dropZone, extraListEl);
        body.appendChild(extraSection);

        // 6. Recipients preview
        if (recipients.length) {
            const names = recipients.map((r) => `${r.display_name}（${r.role_label}）`).join('、');
            statusLine.textContent = `发送给：${names}（共 ${recipients.length} 人，超管与教师为同一人仅发一次）`;
        } else {
            statusLine.textContent = '当前暂无可接收举报的教师或管理员';
        }

        syncSubmitAvailability();
    };

    submitBtn.addEventListener('click', async () => {
        if (submitting || !contextData) return;
        const description = String(descTextarea?.value || '').trim();
        if (!description && !selectedMessageIds.size && !selectedAttachmentIds.size && !extraFiles.length) {
            setError('请至少填写补充说明、勾选相关对话或上传证据材料。');
            return;
        }
        setError('');
        submitting = true;
        setButtonDisabled(submitBtn, true);
        setButtonDisabled(cancelBtn, true);
        const labelNode = submitBtn.querySelector('.lq-btn__label');
        if (labelNode) labelNode.textContent = '正在提交…';

        try {
            const formData = new FormData();
            formData.append('contact_identity', contactIdentity);
            if (classOfferingId != null && classOfferingId !== '') {
                formData.append('class_offering_id', String(classOfferingId));
            }
            formData.append('reason_category', selectedReason);
            formData.append('description', description);
            formData.append('selected_message_ids', JSON.stringify([...selectedMessageIds]));
            formData.append('selected_attachment_ids', JSON.stringify([...selectedAttachmentIds]));
            extraFiles.forEach((entry) => {
                formData.append('extra_files', entry.file, entry.file.name || 'evidence');
            });

            const result = await apiFetch('/api/message-center/private/reports', {
                method: 'POST',
                body: formData,
                silent: true,
            });
            submitted = true;
            showToast(result?.message || '举报已提交，相关教师和管理员将尽快核查。', 'success');
            if (typeof onSubmitted === 'function') onSubmitted(result);
            submitting = false;
            requestClose();
        } catch (error) {
            submitting = false;
            setButtonDisabled(cancelBtn, false);
            if (labelNode) labelNode.textContent = '确认举报';
            setError(error?.message || '举报提交失败，请检查网络后重试。');
            syncSubmitAvailability();
        }
    });

    try {
        const params = new URLSearchParams({ contact: contactIdentity });
        if (classOfferingId != null && classOfferingId !== '') {
            params.set('scope', String(classOfferingId));
        }
        contextData = await apiFetch(`/api/message-center/private/report-context?${params.toString()}`, {
            silent: true,
            signal: abortController.signal,
        });
        if (!abortController.signal.aborted) {
            renderForm();
        }
    } catch (error) {
        if (!abortController.signal.aborted) {
            body.innerHTML = `<div class="lq-report-modal__error-box">${escapeHtml(error?.message || '加载举报信息失败，请关闭后重试。')}</div>`;
            setButtonDisabled(submitBtn, true);
        }
    }

    await closedPromise;
    return submitted;
}
