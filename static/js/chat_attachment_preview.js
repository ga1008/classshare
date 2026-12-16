/**
 * Shared chat & report attachment classifier, clipboard file extractor,
 * typed attachment card renderer, and floating preview modal (LQ Dialog + Lightbox).
 *
 * Consumers: message_center.js, classroom_private_messages.js,
 * private_message_report.js, feedback_conversation.js.
 */
import { apiFetch } from './api.js';
import { escapeHtml, showToast } from './ui.js';
import { openImageLightbox } from './ls_image_lightbox.js';
import {
    ChatImagePreviewController,
    getChatImageAttachmentDisplayMeta,
    getChatImageAttachmentOriginalUrl,
    getChatImageAttachmentPreviewUrl,
    getChatImageAttachmentThumbnailUrl,
    normalizeChatImageAttachment,
} from './chat_image_preview.js';

const IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp']);
const VIDEO_EXTS = new Set(['mp4', 'webm', 'ogv', 'mov', 'm4v']);
const AUDIO_EXTS = new Set(['mp3', 'wav', 'ogg', 'm4a', 'aac', 'flac', 'opus']);
const ARCHIVE_EXTS = new Set(['zip', 'rar', '7z', 'tar', 'gz', 'tgz', 'bz2', 'xz']);
const OFFICE_WORD_EXTS = new Set(['doc', 'docx', 'odt', 'rtf']);
const OFFICE_SHEET_EXTS = new Set(['xls', 'xlsx', 'ods', 'csv', 'tsv']);
const OFFICE_SLIDE_EXTS = new Set(['ppt', 'pptx', 'odp']);
const MARKDOWN_EXTS = new Set(['md', 'markdown']);
const CODE_EXTS = new Set([
    'py', 'js', 'mjs', 'cjs', 'ts', 'tsx', 'jsx', 'java', 'c', 'cc', 'cpp', 'h', 'hpp',
    'cs', 'go', 'rs', 'php', 'rb', 'kt', 'kts', 'swift', 'sql', 'sh', 'ps1', 'bat',
    'html', 'htm', 'css', 'scss', 'less', 'xml', 'svg', 'json', 'yaml', 'yml', 'toml',
    'ini', 'cfg', 'conf', 'vue', 'svelte', 'gradle',
]);
const TEXT_EXTS = new Set(['txt', 'text', 'log', 'env', 'gitignore']);
const MAX_LOCAL_TEXT_BYTES = 512 * 1024;

let sharedImageController = null;

function getSharedImageController() {
    if (!sharedImageController) {
        sharedImageController = new ChatImagePreviewController({
            formatBytes: formatAttachmentBytes,
            onError: (msg) => showToast(msg, 'error'),
            onMissingPreview: (msg) => showToast(msg, 'warning'),
        });
    }
    return sharedImageController;
}

export function formatAttachmentBytes(size) {
    const value = Number(size || 0);
    if (!Number.isFinite(value) || value <= 0) return '';
    if (value < 1024) return `${value} B`;
    if (value < 1024 * 1024) return `${(value / 1024).toFixed(1).replace(/\.0$/, '')} KB`;
    if (value < 1024 * 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(1).replace(/\.0$/, '')} MB`;
    return `${(value / (1024 * 1024 * 1024)).toFixed(1).replace(/\.0$/, '')} GB`;
}

export function getExtension(filename) {
    const clean = String(filename || '').trim();
    const dot = clean.lastIndexOf('.');
    if (dot <= 0 || dot === clean.length - 1) return '';
    return clean.slice(dot + 1).toLowerCase();
}

export function classifyAttachment(input) {
    const name = String(input?.name || input?.original_filename || input?.filename || input?.file?.name || '附件');
    const mime = String(input?.mime_type || input?.type || input?.file?.type || '').split(';')[0].trim().toLowerCase();
    const ext = getExtension(name);
    const explicitImage = Boolean(input?.is_image || input?.isImage || input?.attachment_kind === 'image');

    if (explicitImage || (IMAGE_EXTS.has(ext) && ext !== 'svg') || (mime.startsWith('image/') && mime !== 'image/svg+xml')) {
        return { kind: 'image', ext: ext || 'img', typeLabel: '图片', badgeText: (ext || 'IMG').toUpperCase(), tone: 'primary', isImage: true, previewable: true };
    }
    if (ext === 'pdf' || mime === 'application/pdf') {
        return { kind: 'pdf', ext: 'pdf', typeLabel: 'PDF 文档', badgeText: 'PDF', tone: 'danger', isImage: false, previewable: true };
    }
    if (VIDEO_EXTS.has(ext) || mime.startsWith('video/')) {
        return { kind: 'video', ext: ext || 'mp4', typeLabel: '视频', badgeText: (ext || 'VID').toUpperCase(), tone: 'primary', isImage: false, previewable: true };
    }
    if (AUDIO_EXTS.has(ext) || mime.startsWith('audio/')) {
        return { kind: 'audio', ext: ext || 'mp3', typeLabel: '音频', badgeText: (ext || 'AUD').toUpperCase(), tone: 'success', isImage: false, previewable: true };
    }
    if (ARCHIVE_EXTS.has(ext) || /zip|rar|7z|tar|gzip/.test(mime)) {
        return { kind: 'archive', ext: ext || 'zip', typeLabel: '压缩包', badgeText: (ext || 'ZIP').toUpperCase(), tone: 'warning', isImage: false, previewable: ext === 'zip' };
    }
    if (MARKDOWN_EXTS.has(ext) || mime === 'text/markdown') {
        return { kind: 'markdown', ext: ext || 'md', typeLabel: 'Markdown', badgeText: 'MD', tone: 'primary', isImage: false, previewable: true };
    }
    if (OFFICE_WORD_EXTS.has(ext)) {
        return { kind: 'office', ext, typeLabel: 'Word 文档', badgeText: ext.toUpperCase(), tone: 'info', isImage: false, previewable: false };
    }
    if (OFFICE_SHEET_EXTS.has(ext)) {
        return { kind: 'office', ext, typeLabel: ext === 'csv' || ext === 'tsv' ? '表格数据' : 'Excel 表格', badgeText: ext.toUpperCase(), tone: 'success', isImage: false, previewable: ext === 'csv' || ext === 'tsv' };
    }
    if (OFFICE_SLIDE_EXTS.has(ext)) {
        return { kind: 'office', ext, typeLabel: 'PPT 演示', badgeText: ext.toUpperCase(), tone: 'warning', isImage: false, previewable: false };
    }
    if (CODE_EXTS.has(ext) || mime === 'application/json' || mime === 'application/javascript') {
        return { kind: 'code', ext: ext || 'code', typeLabel: `${(ext || 'CODE').toUpperCase()} 代码`, badgeText: (ext || 'CODE').toUpperCase().slice(0, 4), tone: 'info', isImage: false, previewable: true };
    }
    if (TEXT_EXTS.has(ext) || mime.startsWith('text/')) {
        return { kind: 'text', ext: ext || 'txt', typeLabel: '文本文件', badgeText: (ext || 'TXT').toUpperCase().slice(0, 4), tone: 'neutral', isImage: false, previewable: true };
    }
    return { kind: 'file', ext, typeLabel: ext ? `${ext.toUpperCase()} 文件` : '附件', badgeText: (ext || 'FILE').toUpperCase().slice(0, 4), tone: 'neutral', isImage: false, previewable: false };
}

export function getAttachmentTypeSvg(kind) {
    const common = 'class="lq-icon lq-att-icon-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"';
    switch (kind) {
        case 'image':
            return `<svg ${common}><rect width="18" height="18" x="3" y="3" rx="2" ry="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"/></svg>`;
        case 'archive':
            return `<svg ${common}><path d="M10 12v-1"/><path d="M10 18v-2"/><path d="M10 7V6"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M15.5 22H18a2 2 0 0 0 2-2V7l-5-5H6a2 2 0 0 0-2 2v16a2 2 0 0 0 .274 1.01"/><circle cx="10" cy="20" r="2"/></svg>`;
        case 'video':
            return `<svg ${common}><rect width="18" height="18" x="3" y="3" rx="2"/><path d="m10 8 6 4-6 4V8z"/></svg>`;
        case 'audio':
            return `<svg ${common}><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>`;
        case 'code':
            return `<svg ${common}><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>`;
        case 'pdf':
        case 'markdown':
        case 'text':
        case 'office':
            return `<svg ${common}><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/></svg>`;
        default:
            return `<svg ${common}><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/></svg>`;
    }
}

/**
 * Extract files from a paste event's ClipboardData (supports both copied files
 * and screenshots/images placed in clipboardData.items).
 */
export function extractClipboardFiles(clipboardData) {
    if (!clipboardData) return [];
    const results = [];
    const seen = new Set();
    const pad2 = (n) => String(n).padStart(2, '0');
    const timestampTag = () => {
        const d = new Date();
        return `${d.getFullYear()}${pad2(d.getMonth() + 1)}${pad2(d.getDate())}-${pad2(d.getHours())}${pad2(d.getMinutes())}${pad2(d.getSeconds())}`;
    };

    const register = (file, index) => {
        if (!file || !(file instanceof Blob)) return;
        const key = `${file.name || ''}:${file.size}:${file.type}:${file.lastModified || 0}`;
        if (seen.has(key)) return;
        seen.add(key);

        let normalized = file;
        const rawName = String(file.name || '').trim();
        const isGenericPasteImage = (!rawName || /^image\.(png|jpe?g|webp|gif)$/i.test(rawName)) && String(file.type || '').startsWith('image/');
        if (isGenericPasteImage) {
            const ext = (file.type.split('/')[1] || 'png').replace('jpeg', 'jpg').replace(/[^a-z0-9]/gi, '') || 'png';
            const suffix = index > 0 ? `-${index + 1}` : '';
            const generatedName = `剪贴板截图-${timestampTag()}${suffix}.${ext}`;
            try {
                normalized = new File([file], generatedName, { type: file.type || 'image/png', lastModified: Date.now() });
            } catch {
                normalized = file;
            }
        }
        results.push(normalized);
    };

    const directFiles = Array.from(clipboardData.files || []);
    directFiles.forEach((file, idx) => register(file, idx));

    if (!results.length && clipboardData.items) {
        let idx = 0;
        for (const item of Array.from(clipboardData.items)) {
            if (item.kind === 'file') {
                const file = item.getAsFile();
                if (file) register(file, idx++);
            }
        }
    }
    return results;
}

export function resolvePrivateAttachmentMetaUrl(attachment) {
    if (attachment?.preview_meta_url) return attachment.preview_meta_url;
    const id = attachment?.id ?? attachment?.attachment_id;
    if (id != null && String(id).trim() && /^\d+$/.test(String(id).trim())) {
        return `/api/message-center/private/attachments/${Number(id)}/preview-meta`;
    }
    return '';
}

export function resolveAttachmentDownloadUrl(attachment) {
    if (attachment?.download_url) return attachment.download_url;
    if (attachment?.original_url) return attachment.original_url;
    if (attachment?.url) return attachment.url;
    const id = attachment?.id ?? attachment?.attachment_id;
    if (id != null && /^\d+$/.test(String(id))) {
        return `/api/message-center/private/attachments/${Number(id)}?download=1`;
    }
    return '';
}

export function resolveAttachmentInlineUrl(attachment) {
    if (attachment?.inline_url) return attachment.inline_url;
    if (attachment?.previewUrl) return attachment.previewUrl;
    const id = attachment?.id ?? attachment?.attachment_id;
    if (id != null && /^\d+$/.test(String(id))) {
        return `/api/message-center/private/attachments/${Number(id)}?inline=1`;
    }
    return resolveAttachmentDownloadUrl(attachment);
}

/**
 * Render an interactive typed attachment strip for sent messages (returns DOM element).
 * Images show thumbnails; files show type-specific badges, names, sizes, and open
 * the floating preview modal on click.
 */
export function buildSentAttachmentsMarkup(attachments, registryMap, { keyPrefix = 'att' } = {}) {
    const items = Array.isArray(attachments) ? attachments : [];
    if (!items.length) return '';

    const rendered = items.map((raw, idx) => {
        const normalized = normalizeChatImageAttachment(raw) || raw || {};
        const info = classifyAttachment(normalized);
        const name = escapeHtml(normalized.name || normalized.original_filename || '附件');
        const size = escapeHtml(formatAttachmentBytes(normalized.file_size));
        const previewKey = `${keyPrefix}-${normalized.id || normalized.attachment_id || normalized.file_hash || idx}-${Math.random().toString(36).slice(2, 8)}`;
        if (registryMap instanceof Map) {
            registryMap.set(previewKey, { ...normalized, _classified: info });
        }

        if (info.isImage) {
            const thumbUrl = escapeHtml(getChatImageAttachmentThumbnailUrl(normalized) || normalized.inline_url || normalized.url || '');
            const meta = escapeHtml(getChatImageAttachmentDisplayMeta(normalized, formatAttachmentBytes) || size);
            return `
                <button data-lq-component="button" data-lq-shape="surface" type="button"
                    class="lq-btn lq-btn--sm lq-btn--glass lq-att-card lq-att-card--image message-center-message__attachment is-image"
                    data-private-image-preview-key="${escapeHtml(previewKey)}"
                    data-att-preview-key="${escapeHtml(previewKey)}"
                    data-lq-tip="点击预览图片"
                    aria-label="预览图片 ${name}">
                    <img src="${thumbUrl}" alt="${name}" loading="lazy" decoding="async">
                    <span class="lq-att-card__caption">${name}${meta ? ` · ${meta}` : ''}</span>
                </button>
            `;
        }

        return `
            <button data-lq-component="button" data-lq-shape="surface" type="button"
                class="lq-btn lq-btn--sm lq-btn--glass lq-att-card lq-att-card--file message-center-message__attachment is-file"
                data-att-kind="${escapeHtml(info.kind)}"
                data-att-tone="${escapeHtml(info.tone)}"
                data-att-preview-key="${escapeHtml(previewKey)}"
                data-lq-tip="点击预览或下载"
                aria-label="预览附件 ${name}">
                <span class="lq-att-card__badge" data-tone="${escapeHtml(info.tone)}" aria-hidden="true">
                    ${getAttachmentTypeSvg(info.kind)}
                    <em>${escapeHtml(info.badgeText)}</em>
                </span>
                <span class="lq-att-card__info">
                    <strong class="lq-att-card__name">${name}</strong>
                    <small class="lq-att-card__meta">${escapeHtml([info.typeLabel, size].filter(Boolean).join(' · '))}</small>
                </span>
            </button>
        `;
    }).join('');

    return `<div class="message-center-message__attachments lq-att-list">${rendered}</div>`;
}

/**
 * Open the unified floating preview modal for any attachment (local File or remote URL).
 */
export async function openAttachmentPreviewModal(attachment, {
    siblings = [],
    trigger = null,
    parentLayer = null,
    previewMetaUrl = '',
} = {}) {
    if (!attachment) return;
    const info = attachment._classified || classifyAttachment(attachment);
    const filename = String(attachment.name || attachment.original_filename || attachment.filename || attachment.file?.name || '附件');
    const fileSize = Number(attachment.file_size ?? attachment.file?.size ?? 0);

    // 1. Images -> shared Liquid Glass Image Lightbox (supports both local blob & remote URLs)
    if (info.isImage) {
        if (attachment.file instanceof Blob) {
            const tempUrls = [];
            const buildItem = (entry) => {
                let src = entry.previewUrl || '';
                if (!src && entry.file instanceof Blob) {
                    src = URL.createObjectURL(entry.file);
                    tempUrls.push(src);
                }
                const entryName = entry.name || entry.file?.name || '图片';
                return {
                    src,
                    previewSrc: src,
                    originalSrc: src,
                    alt: entryName,
                    caption: `${entryName}${entry.file?.size ? ` · ${formatAttachmentBytes(entry.file.size)}` : ''}`,
                    filename: entryName,
                };
            };
            const list = (siblings.length ? siblings : [attachment]).filter((item) => (item._classified || classifyAttachment(item)).isImage);
            const items = list.map(buildItem);
            const currentIndex = Math.max(0, list.indexOf(attachment));
            openImageLightbox(items[currentIndex] || items[0], {
                items,
                index: currentIndex,
                onClose: () => tempUrls.forEach((url) => URL.revokeObjectURL(url)),
            });
            return;
        }
        const imageSiblings = siblings.filter((item) => (item._classified || classifyAttachment(item)).isImage);
        getSharedImageController().open(normalizeChatImageAttachment(attachment), imageSiblings);
        return;
    }

    // 2. Non-images -> Shared LQ Dialog floating preview window
    const [{ createDialog, openDialog }, { createComponent }] = await Promise.all([
        import('./lq/dialogs.js'),
        import('./lq/components.js'),
    ]);

    const body = document.createElement('div');
    body.className = 'lq-att-preview__body';
    body.innerHTML = `<div class="lq-att-preview__loading">正在加载预览…</div>`;

    const downloadUrl = attachment.file instanceof Blob ? '' : resolveAttachmentDownloadUrl(attachment);
    const footer = document.createElement('div');
    footer.className = 'lq-att-preview__footer';

    const metaSpan = document.createElement('span');
    metaSpan.className = 'lq-att-preview__summary';
    metaSpan.textContent = [info.typeLabel, formatAttachmentBytes(fileSize)].filter(Boolean).join(' · ');
    footer.appendChild(metaSpan);

    const actions = document.createElement('div');
    actions.className = 'lq-att-preview__actions';

    let localDownloadUrl = '';
    if (downloadUrl) {
        const openLink = createComponent('button', {
            label: '下载文件',
            icon: 'download',
            variant: 'prominent',
            size: 'sm',
            href: downloadUrl,
            attrs: { target: '_blank', rel: 'noopener noreferrer' },
        });
        openLink.setAttribute('download', filename);
        actions.appendChild(openLink);
    } else if (attachment.file instanceof Blob) {
        localDownloadUrl = URL.createObjectURL(attachment.file);
        const dl = createComponent('button', {
            label: '保存到本地',
            icon: 'download',
            variant: 'soft',
            size: 'sm',
        });
        dl.addEventListener('click', () => {
            const anchor = document.createElement('a');
            anchor.href = localDownloadUrl;
            anchor.download = filename;
            document.body.appendChild(anchor);
            anchor.click();
            anchor.remove();
        });
        actions.appendChild(dl);
    }

    const closeBtn = createComponent('button', {
        label: '关闭',
        variant: 'ghost',
        size: 'sm',
        attrs: { 'data-att-preview-close': '' },
    });
    actions.appendChild(closeBtn);
    footer.appendChild(actions);

    const dialog = createDialog({
        title: filename,
        size: 'lg',
        closeLabel: '关闭附件预览',
        body,
        footer,
    });
    dialog.classList.add('lq-att-preview-dialog');

    const abortController = new AbortController();
    const tempObjectUrls = [];
    if (localDownloadUrl) tempObjectUrls.push(localDownloadUrl);

    let resolveClosed;
    const closedPromise = new Promise((resolve) => {
        resolveClosed = resolve;
    });

    const cleanup = () => {
        abortController.abort();
        while (tempObjectUrls.length) {
            URL.revokeObjectURL(tempObjectUrls.pop());
        }
        resolveClosed();
    };

    openDialog(dialog, {
        trigger,
        parentLayer,
        onClose: cleanup,
        onDestroy: cleanup,
    });
    closeBtn.addEventListener('click', () => {
        dialog.querySelector('[data-lq-dialog-close]')?.click();
    });

    const renderTextOrMarkdown = (text, { isMarkdown = false, truncated = false, encoding = '' } = {}) => {
        body.replaceChildren();
        const bar = document.createElement('div');
        bar.className = 'lq-att-preview__subbar';
        const infoText = document.createElement('span');
        infoText.textContent = [
            encoding ? `编码 ${encoding}` : '',
            truncated ? '仅展示前 512 KB 内容' : '',
        ].filter(Boolean).join(' · ') || '纯文本预览';
        bar.appendChild(infoText);

        const rightControls = document.createElement('div');
        rightControls.className = 'lq-att-preview__subactions';

        let rawMode = !isMarkdown;
        const contentWrap = document.createElement('div');
        contentWrap.className = 'lq-att-preview__text-wrap';

        const draw = () => {
            contentWrap.replaceChildren();
            if (!rawMode && isMarkdown && typeof globalThis.MarkdownRuntime?.parse === 'function') {
                const prose = document.createElement('div');
                prose.className = 'lq-prose lq-att-preview__prose';
                prose.innerHTML = globalThis.MarkdownRuntime.parse(text || '');
                contentWrap.appendChild(prose);
            } else {
                const pre = document.createElement('pre');
                pre.className = 'lq-att-preview__code';
                const code = document.createElement('code');
                code.textContent = text || '';
                pre.appendChild(code);
                contentWrap.appendChild(pre);
            }
        };

        if (isMarkdown && typeof globalThis.MarkdownRuntime?.parse === 'function') {
            const toggleBtn = createComponent('button', {
                label: '查看源码',
                variant: 'ghost',
                size: 'sm',
            });
            toggleBtn.addEventListener('click', () => {
                rawMode = !rawMode;
                toggleBtn.querySelector('.lq-btn__label').textContent = rawMode ? '渲染预览' : '查看源码';
                draw();
            });
            rightControls.appendChild(toggleBtn);
        }

        const copyBtn = createComponent('button', {
            label: '复制内容',
            variant: 'soft',
            size: 'sm',
        });
        copyBtn.addEventListener('click', async () => {
            try {
                await navigator.clipboard.writeText(text || '');
                showToast('已复制文本内容', 'success');
            } catch {
                showToast('复制失败，请手动选择复制', 'warning');
            }
        });
        rightControls.appendChild(copyBtn);
        bar.appendChild(rightControls);

        draw();
        body.append(bar, contentWrap);
    };

    const renderFallbackCard = (notice) => {
        body.replaceChildren();
        const card = document.createElement('div');
        card.className = 'lq-att-preview__fallback';
        card.innerHTML = `
            <div class="lq-att-preview__fallback-icon" data-tone="${escapeHtml(info.tone)}">
                ${getAttachmentTypeSvg(info.kind)}
                <span>${escapeHtml(info.badgeText)}</span>
            </div>
            <strong class="lq-att-preview__fallback-name">${escapeHtml(filename)}</strong>
            <p class="lq-att-preview__fallback-meta">${escapeHtml([info.typeLabel, formatAttachmentBytes(fileSize)].filter(Boolean).join(' · '))}</p>
            <p class="lq-att-preview__fallback-notice">${escapeHtml(notice || '当前文件格式请下载后使用本地应用打开。')}</p>
        `;
        body.appendChild(card);
    };

    const renderArchiveEntries = (entries, total, truncated) => {
        body.replaceChildren();
        const headerNote = document.createElement('div');
        headerNote.className = 'lq-att-preview__subbar';
        headerNote.textContent = `压缩包共包含 ${total} 项${truncated ? `（展示前 ${entries.length} 项）` : ''}`;

        const list = document.createElement('ul');
        list.className = 'lq-att-preview__archive-list';
        for (const entry of entries) {
            const li = document.createElement('li');
            li.className = `lq-att-preview__archive-item${entry.is_dir ? ' is-dir' : ''}`;
            const nameEl = document.createElement('span');
            nameEl.className = 'lq-att-preview__archive-name';
            nameEl.textContent = entry.name;
            const sizeEl = document.createElement('small');
            sizeEl.className = 'lq-att-preview__archive-size';
            sizeEl.textContent = entry.is_dir ? '目录' : formatAttachmentBytes(entry.size);
            li.append(nameEl, sizeEl);
            list.appendChild(li);
        }
        body.append(headerNote, list);
    };

    const renderMedia = (kind, url) => {
        body.replaceChildren();
        if (kind === 'pdf') {
            const frame = document.createElement('iframe');
            frame.className = 'lq-att-preview__pdf';
            frame.src = url;
            frame.title = filename;
            body.appendChild(frame);
            return;
        }
        if (kind === 'video') {
            const video = document.createElement('video');
            video.className = 'lq-att-preview__video';
            video.src = url;
            video.controls = true;
            video.playsInline = true;
            body.appendChild(video);
            return;
        }
        if (kind === 'audio') {
            const wrap = document.createElement('div');
            wrap.className = 'lq-att-preview__audio-wrap';
            wrap.innerHTML = `<div class="lq-att-preview__fallback-icon" data-tone="success">${getAttachmentTypeSvg('audio')}<span>${escapeHtml(info.badgeText)}</span></div><strong>${escapeHtml(filename)}</strong>`;
            const audio = document.createElement('audio');
            audio.className = 'lq-att-preview__audio';
            audio.src = url;
            audio.controls = true;
            wrap.appendChild(audio);
            body.appendChild(wrap);
        }
    };

    try {
        if (attachment.file instanceof Blob) {
            if (info.kind === 'pdf' || info.kind === 'video' || info.kind === 'audio') {
                const url = URL.createObjectURL(attachment.file);
                tempObjectUrls.push(url);
                renderMedia(info.kind, url);
            } else if (info.kind === 'markdown' || info.kind === 'code' || info.kind === 'text' || info.ext === 'csv' || info.ext === 'tsv') {
                const truncated = attachment.file.size > MAX_LOCAL_TEXT_BYTES;
                const slice = truncated ? attachment.file.slice(0, MAX_LOCAL_TEXT_BYTES) : attachment.file;
                const text = await slice.text();
                if (!abortController.signal.aborted) {
                    renderTextOrMarkdown(text, { isMarkdown: info.kind === 'markdown', truncated, encoding: 'UTF-8' });
                }
            } else {
                renderFallbackCard('文件尚未发送，发送前可核对文件名与大小，发送后将保留完整原文件。');
            }
        } else {
            const metaEndpoint = previewMetaUrl || resolvePrivateAttachmentMetaUrl(attachment);
            if (metaEndpoint) {
                const data = await apiFetch(metaEndpoint, { silent: true, signal: abortController.signal });
                if (abortController.signal.aborted) return;
                if (data.kind === 'pdf' || data.kind === 'video' || data.kind === 'audio') {
                    renderMedia(data.kind, data.inline_url || resolveAttachmentInlineUrl(attachment));
                } else if ((data.kind === 'markdown' || data.kind === 'text') && typeof data.text_content === 'string') {
                    renderTextOrMarkdown(data.text_content, {
                        isMarkdown: data.kind === 'markdown',
                        truncated: Boolean(data.truncated),
                        encoding: data.encoding || '',
                    });
                } else if (data.kind === 'archive' && Array.isArray(data.archive_entries) && data.archive_entries.length) {
                    renderArchiveEntries(data.archive_entries, Number(data.archive_total_entries || data.archive_entries.length), Boolean(data.archive_truncated));
                } else {
                    renderFallbackCard(data.notice);
                }
            } else if (info.kind === 'pdf' || info.kind === 'video' || info.kind === 'audio') {
                renderMedia(info.kind, resolveAttachmentInlineUrl(attachment));
            } else {
                renderFallbackCard();
            }
        }
    } catch (error) {
        if (!abortController.signal.aborted) {
            renderFallbackCard(error?.message ? `在线预览暂不可用（${error.message}），你可以直接下载查看。` : '在线预览暂不可用，请下载后查看。');
        }
    }

    await closedPromise;
}
