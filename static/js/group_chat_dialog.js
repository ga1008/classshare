/**
 * Redesigned random-group workspace & chat dialog, rich cross-class member
 * detail card (QQ / email / cultivation / 6-axis ability radar), and teacher
 * Excel export action.
 *
 * Uses shared LQ components (Button, Avatar, Bubble, Chip, Composer, Layer,
 * Toast, Tooltip, Lightbox, AbilityRadar) with SVG icon-first controls and
 * zero duplicate panel/button materials.
 */
import { apiFetch } from './api.js';
import { renderAbilityRadar } from './ability_radar.js';
import {
    DEFAULT_FREQUENT_EMOJIS,
    EMOJI_CATEGORIES,
    buildTwemojiUrl,
    getEmojiMeta,
} from './chat_emoji_catalog.js';
import { componentMarkup, createComponent } from './lq/components.js';
import { iconMarkup } from './lq/icons.js';
import { getLayerSystem } from './lq/layer.js';
import { toast } from './lq/toast.js';
import { bindTooltip } from './lq/tooltips.js';
import { openImageLightbox } from './ls_image_lightbox.js';
import { escapeHtml, formatSize } from './ui.js';

const CHAT_ATTACHMENT_LIMIT = 10;
const CHAT_RECALL_WINDOW_MS = 60 * 1000;
const CHAT_POLL_INTERVAL_MS = 4000;
const CHAT_CONNECT_GAP_MS = 3 * 60 * 1000;
const CHAT_TIME_DIVIDER_GAP_MS = 5 * 60 * 1000;

/** In-memory per-group unsent drafts (text, attachments, replyTo) during the session. */
const groupDrafts = new Map();

/** Local Lucide-style 24x24 SVG paths for chat-only icons (keeps core LQ icon bundle lean). */
const LOCAL_ICONS = Object.freeze({
    reply: '<polyline points="9 17 4 12 9 7"></polyline><path d="M20 18v-2a4 4 0 0 0-4-4H4"></path>',
    copy: '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"></rect><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"></path>',
    undo: '<path d="M3 7v6h6"></path><path d="M21 17a9 9 0 0 0-9-9 9 9 0 0 0-6 2.3L3 13"></path>',
    'at-sign': '<circle cx="12" cy="12" r="4"></circle><path d="M16 8v5a3 3 0 0 0 6 0v-1a10 10 0 1 0-4 8"></path>',
    mail: '<rect width="20" height="16" x="2" y="4" rx="2"></rect><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"></path>',
    qq: '<path d="M12 2c-3.3 0-5.4 2.4-5.4 5.7 0 .8.1 1.6.3 2.3-1.4 1.1-2.5 3-2.5 4.4 0 .9.5 1.3 1.2 1.1.4-.1.8-.5 1.1-1 .2 1.2.9 2.3 1.9 3.1-.8.4-1.3 1-1.3 1.6 0 .8 1.2 1.3 2.8 1.3 1 0 1.6-.2 1.9-.5.3.3.9.5 1.9.5 1.6 0 2.8-.5 2.8-1.3 0-.6-.5-1.2-1.3-1.6 1-.8 1.7-1.9 1.9-3.1.3.5.7.9 1.1 1 .7.2 1.2-.2 1.2-1.1 0-1.4-1.1-3.3-2.5-4.4.2-.7.3-1.5.3-2.3C17.4 4.4 15.3 2 12 2Z"></path><path d="M9.5 10.5c1.5.7 3.5.7 5 0"></path>',
    spreadsheet: '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"></path><path d="M14 2v4a2 2 0 0 0 2 2h4"></path><path d="M8 13h2"></path><path d="M14 13h2"></path><path d="M8 17h2"></path><path d="M14 17h2"></path>',
    'panel-right': '<rect width="18" height="18" x="3" y="3" rx="2"></rect><path d="M15 3v18"></path>',
    target: '<circle cx="12" cy="12" r="10"></circle><circle cx="12" cy="12" r="6"></circle><circle cx="12" cy="12" r="2"></circle>',
    sticker: '<path d="M15.5 3H5a2 2 0 0 0-2 2v14c0 1.1.9 2 2 2h14a2 2 0 0 0 2-2V8.5L15.5 3Z"></path><path d="M14 3v4a2 2 0 0 0 2 2h4"></path><path d="M8 13h.01"></path><path d="M16 13h.01"></path><path d="M10 16s.8 1 2 1c1.3 0 2-1 2-1"></path>',
    'upload-cloud': '<path d="M4 14.899A7 7 0 1 1 15.71 8h1.79a4.5 4.5 0 0 1 2.5 8.242"></path><path d="M12 12v9"></path><path d="m16 16-4-4-4 4"></path>',
    'arrow-down': '<path d="M12 5v14"></path><path d="m19 12-7 7-7-7"></path>',
});

export function gcIcon(name) {
    if (Object.hasOwn(LOCAL_ICONS, name)) {
        return `<svg class="lq-icon" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${LOCAL_ICONS[name]}</svg>`;
    }
    return iconMarkup(name);
}

export function gcIconBtn({
    icon,
    label,
    variant = 'ghost',
    size = 'sm',
    type = 'button',
    attrs = {},
    disabled = false,
    extraClass = '',
    tip = true,
} = {}) {
    const attrPairs = Object.entries(attrs)
        .filter(([, value]) => value !== undefined && value !== null && value !== false)
        .map(([key, value]) => (value === true ? ` ${key}` : ` ${key}="${escapeHtml(String(value))}"`))
        .join('');
    const classes = `lq-btn lq-btn--${variant} lq-btn--${size} lq-btn--icon${extraClass ? ` ${extraClass}` : ''}${disabled ? ' is-disabled' : ''}`;
    const tipAttr = tip ? ` data-gc-tip="${escapeHtml(label)}"` : '';
    return `<button data-lq-component="button" type="${escapeHtml(type)}" class="${classes}" aria-label="${escapeHtml(label)}"${tipAttr}${disabled ? ' disabled aria-disabled="true" data-lq-disabled="true"' : ''}${attrPairs}><span class="lq-btn__icon" aria-hidden="true">${gcIcon(icon)}</span></button>`;
}

function attachTooltips(container) {
    const bindings = [];
    for (const btn of container.querySelectorAll('[data-gc-tip]')) {
        const text = btn.dataset.gcTip?.trim();
        if (!text) continue;
        try {
            bindings.push(bindTooltip(btn, { text }, { hoverDelay: 450, observeRemoval: false }));
        } catch { /* non-icon or already bound */ }
    }
    return {
        hideAll() { bindings.forEach((b) => { void b.hide(); }); },
        destroy() { bindings.forEach((b) => b.destroy()); bindings.length = 0; },
    };
}

function notify(message, tone = 'info') {
    try { toast(String(message || '操作完成'), { tone }); } catch { /* decorative */ }
}

async function copyText(text) {
    const value = String(text || '');
    if (!value) return false;
    try {
        if (navigator.clipboard?.writeText) {
            await navigator.clipboard.writeText(value);
            return true;
        }
    } catch { /* fallback below */ }
    const helper = document.createElement('textarea');
    helper.value = value;
    helper.setAttribute('readonly', '');
    helper.className = 'sr-only';
    document.body.appendChild(helper);
    helper.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch { ok = false; }
    helper.remove();
    return ok;
}

function parseTimestamp(value) {
    const raw = String(value || '').trim();
    if (!raw) return null;
    const normalized = raw.includes('T') ? raw : raw.replace(' ', 'T');
    const date = new Date(normalized);
    return Number.isNaN(date.getTime()) ? null : date;
}

function dayKeyOf(date) {
    if (!date) return '';
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}

function formatDayLabel(date) {
    if (!date) return '';
    const now = new Date();
    if (dayKeyOf(date) === dayKeyOf(now)) return '今天';
    const yesterday = new Date(now.getTime() - 86400000);
    if (dayKeyOf(date) === dayKeyOf(yesterday)) return '昨天';
    const opts = { month: 'long', day: 'numeric' };
    if (date.getFullYear() !== now.getFullYear()) opts.year = 'numeric';
    return date.toLocaleDateString('zh-CN', opts);
}

function formatClock(date) {
    if (!date) return '';
    return date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
}

function safeRelativeUrl(url) {
    const text = String(url || '').trim();
    return text.startsWith('/') && !text.startsWith('//') ? text : '';
}

function avatarHtml(name, src, size, hasCustomAvatar) {
    return componentMarkup('avatar', {
        name: name || '同学',
        size,
        src: hasCustomAvatar === false ? null : (src || null),
        attrs: { 'data-cultivation-emblem': 'off' },
    });
}

function fileIconName(filename, mimeType) {
    const lower = String(filename || '').toLowerCase();
    const mime = String(mimeType || '').toLowerCase();
    if (/\.(zip|rar|7z|tar|gz|bz2|xz)$/.test(lower)) return 'file-archive';
    if (/\.(py|js|ts|tsx|jsx|java|c|cpp|h|go|rs|html|css|json|sql|sh|md)$/.test(lower)) return 'code';
    if (mime.startsWith('image/')) return 'image';
    return 'file-text';
}

function isPureJumboEmoji(text) {
    const trimmed = String(text || '').trim();
    if (!trimmed || trimmed.length > 24) return false;
    // Strip variation selectors / ZWJ / whitespace, check if only emoji pictographs (1-3 graphemes)
    try {
        const cleaned = trimmed.replace(/\s+/g, '');
        if (/[A-Za-z0-9\u4e00-\u9fff\p{P}]/u.test(cleaned)) return false;
        const segments = typeof Intl !== 'undefined' && Intl.Segmenter
            ? Array.from(new Intl.Segmenter('zh', { granularity: 'grapheme' }).segment(cleaned), (s) => s.segment)
            : Array.from(cleaned);
        if (segments.length < 1 || segments.length > 3) return false;
        return segments.every((seg) => /\p{Extended_Pictographic}/u.test(seg));
    } catch {
        return false;
    }
}

/**
 * Safely format plain text message into structured inline DOM markup:
 * fenced code blocks, inline `code`, clickable http(s) URLs, and @mentions.
 */
function formatMessageRichText(text, { myName = '' } = {}) {
    const raw = String(text || '');
    if (!raw) return '';
    // Split out fenced code blocks ```lang\n...\n```
    const blocks = raw.split(/(```[\s\S]*?```)/g);
    const out = blocks.map((part) => {
        if (part.startsWith('```') && part.endsWith('```') && part.length >= 6) {
            const inner = part.slice(3, -3).replace(/^[a-zA-Z0-9_+-]*\n/, '').replace(/\n$/, '');
            return `<pre class="gc-code-block"><code>${escapeHtml(inner)}</code></pre>`;
        }
        return formatInlineText(part, myName);
    });
    return out.join('');
}

function formatInlineText(segment, myName) {
    if (!segment) return '';
    const tokens = [];
    // Tokenize inline `code`, http(s) URLs, and @mentions safely
    const pattern = /(`[^`\n]+`)|(https?:\/\/[^\s<>"'`]+)|((?:^|[\s\u3000，。！？、：；,.!?;:(\[（【])@[\w\u4e00-\u9fa5·_-]{1,24})/g;
    let lastIndex = 0;
    let match;
    while ((match = pattern.exec(segment)) !== null) {
        if (match.index > lastIndex) {
            tokens.push(escapeHtml(segment.slice(lastIndex, match.index)));
        }
        if (match[1]) {
            tokens.push(`<code class="gc-inline-code">${escapeHtml(match[1].slice(1, -1))}</code>`);
        } else if (match[2]) {
            let url = match[2];
            let trailing = '';
            while (/[.,;:!?)\]}，。！？；：）】》]$/.test(url)) {
                trailing = url.slice(-1) + trailing;
                url = url.slice(0, -1);
            }
            if (url) {
                tokens.push(`<a class="gc-msg-link" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(url)}</a>${escapeHtml(trailing)}`);
            } else {
                tokens.push(escapeHtml(match[2]));
            }
        } else if (match[3]) {
            const full = match[3];
            const atPos = full.indexOf('@');
            const lead = full.slice(0, atPos);
            const mention = full.slice(atPos);
            const target = mention.slice(1);
            const isMe = target === '全体成员' || (myName && target === myName);
            tokens.push(`${escapeHtml(lead)}<span class="gc-mention${isMe ? ' is-self' : ''}">${escapeHtml(mention)}</span>`);
        }
        lastIndex = pattern.lastIndex;
    }
    if (lastIndex < segment.length) {
        tokens.push(escapeHtml(segment.slice(lastIndex)));
    }
    return tokens.join('');
}

function normalizeClipboardFile(file) {
    if (!(file instanceof File)) return null;
    if (file.name && /\.[a-zA-Z0-9]{1,8}$/.test(file.name)) return file;
    const mime = String(file.type || '').toLowerCase();
    const extMap = {
        'image/png': 'png',
        'image/jpeg': 'jpg',
        'image/gif': 'gif',
        'image/webp': 'webp',
        'image/bmp': 'bmp',
        'image/avif': 'avif',
    };
    const ext = extMap[mime];
    if (!ext) return file.name ? file : new File([file], `剪贴板文件-${Date.now()}.bin`, { type: file.type || 'application/octet-stream' });
    const now = new Date();
    const stamp = `${String(now.getHours()).padStart(2, '0')}${String(now.getMinutes()).padStart(2, '0')}${String(now.getSeconds()).padStart(2, '0')}`;
    return new File([file], `截图-${stamp}.${ext}`, { type: mime });
}

function extractClipboardFiles(clipboardData) {
    if (!clipboardData) return [];
    const seen = new Set();
    const result = [];
    const add = (file) => {
        if (!file) return;
        const key = `${file.name}:${file.size}:${file.type}:${file.lastModified}`;
        if (seen.has(key)) return;
        seen.add(key);
        const normalized = normalizeClipboardFile(file);
        if (normalized) result.push(normalized);
    };
    if (clipboardData.items) {
        for (const item of Array.from(clipboardData.items)) {
            if (item.kind === 'file') add(item.getAsFile());
        }
    }
    if (!result.length && clipboardData.files) {
        for (const file of Array.from(clipboardData.files)) {
            add(file);
        }
    }
    return result;
}

/* ============================================================================
 * 1. Rich Member Detail Card (QQ / Email cross-class / Cultivation / Radar)
 * ========================================================================== */

export function openMemberDetailCard({
    showOverlay,
    classOfferingId,
    studentId,
    role = 'student',
    name = '同学',
    number = '',
    avatar = '',
    className = '',
    isLeader = false,
    trigger = document.activeElement,
    onMention = null,
}) {
    const normalizedRole = String(role || 'student').toLowerCase();
    const currentUserId = String(window.APP_CONFIG?.userInfo?.id || '');
    const currentUserRole = String(window.APP_CONFIG?.userInfo?.role || '').toLowerCase();
    const isSelf = String(studentId) === currentUserId && normalizedRole === currentUserRole;
    const initialAvatar = avatar || `/api/profile/avatar?role=${encodeURIComponent(normalizedRole)}&user_id=${encodeURIComponent(String(studentId))}`;
    const controller = new AbortController();
    let tipOwner = null;

    const { overlay, close } = showOverlay(`
        <div class="collab-member-info gc-member-card" data-member-card-root>
            <header class="gc-member-card__head">
                <div class="gc-member-card__identity">
                    <span class="collab-member-info__avatar gc-member-card__avatar${isLeader ? ' is-leader' : ''}" data-cultivation-emblem="off">
                        <img src="${escapeHtml(initialAvatar)}" alt="${escapeHtml(name)}">
                        ${isLeader ? `<span class="collab-member-info__crown" aria-hidden="true">${gcIcon('crown')}</span>` : ''}
                    </span>
                    <div class="gc-member-card__who">
                        <div class="gc-member-card__name-row">
                            <strong data-mc-name>${escapeHtml(name)}</strong>
                            ${isLeader ? componentMarkup('chip', { label: '组长', tone: 'warning', size: 'sm' }) : ''}
                            ${normalizedRole === 'teacher' ? componentMarkup('chip', { label: '教师', tone: 'primary', size: 'sm' }) : ''}
                        </div>
                        <div class="gc-member-card__meta" data-mc-meta>
                            ${className ? `<span class="gc-member-card__class">${escapeHtml(className)}</span>` : ''}
                            ${number ? `<span class="gc-member-card__no">${escapeHtml(number)}</span>` : ''}
                        </div>
                        <p class="gc-member-card__mood" data-mc-mood hidden></p>
                    </div>
                </div>
                ${gcIconBtn({ icon: 'x', label: '关闭', attrs: { 'data-collab-overlay-close': '' } })}
            </header>

            <div class="gc-member-card__body">
                <div class="gc-member-card__contacts" data-mc-contacts hidden></div>

                ${normalizedRole === 'student' ? `
                    <section class="gc-member-card__growth" data-mc-growth aria-busy="true">
                        <div class="gc-member-card__skeleton">
                            ${componentMarkup('skeleton', { shape: 'block', lines: 1 })}
                            ${componentMarkup('skeleton', { shape: 'text', lines: 3 })}
                        </div>
                    </section>
                ` : ''}
            </div>

            <footer class="collab-member-info__actions gc-member-card__actions">
                ${!isSelf && onMention ? gcIconBtn({
                    icon: 'at-sign',
                    label: `提及 ${name}`,
                    variant: 'soft',
                    attrs: { 'data-mc-mention': '' },
                }) : ''}
                ${!isSelf ? `
                    <button data-lq-component="button" type="button" class="lq-btn lq-btn--prominent lq-btn--sm"
                        data-collab-pm data-identity="${escapeHtml(`${normalizedRole}:${studentId}`)}" data-name="${escapeHtml(name)}">
                        <span class="lq-btn__icon" aria-hidden="true">${gcIcon('message-circle')}</span>
                        <span class="lq-btn__label">私信</span>
                    </button>
                ` : ''}
            </footer>
        </div>
    `, {
        trigger,
        cardClass: 'gc-member-card-shell',
        onMount(node) {
            const cardEl = node.querySelector('.collab-overlay__card');
            cardEl?.setAttribute('aria-label', `${name}的详情`);
            tipOwner = attachTooltips(node);
            const avatarImg = node.querySelector('.collab-member-info__avatar img');
            if (avatarImg) {
                avatarImg.addEventListener('error', () => {
                    avatarImg.hidden = true;
                    const fallback = createComponent('avatar', { name, size: 56, attrs: { 'data-cultivation-emblem': 'off' } });
                    avatarImg.parentElement?.prepend(fallback);
                }, { once: true });
            }
            node.addEventListener('click', async (event) => {
                const copyBtn = event.target.closest('[data-mc-copy]');
                if (copyBtn) {
                    const value = copyBtn.dataset.mcCopy || '';
                    const kind = copyBtn.dataset.mcCopyLabel || '内容';
                    const ok = await copyText(value);
                    if (ok) {
                        const iconSlot = copyBtn.querySelector('.lq-btn__icon');
                        if (iconSlot) {
                            iconSlot.innerHTML = gcIcon('check');
                            window.setTimeout(() => {
                                if (iconSlot.isConnected) iconSlot.innerHTML = gcIcon('copy');
                            }, 1600);
                        }
                        notify(`已复制${kind}`, 'success');
                    } else {
                        notify('复制失败，请手动选中复制', 'warning');
                    }
                    return;
                }
                const mentionBtn = event.target.closest('[data-mc-mention]');
                if (mentionBtn && onMention) {
                    const resolvedName = node.querySelector('[data-mc-name]')?.textContent?.trim() || name;
                    close();
                    onMention(resolvedName);
                }
            });
        },
        onClose() {
            controller.abort();
            tipOwner?.destroy();
            tipOwner = null;
        },
    });

    const queryRole = normalizedRole === 'teacher' ? '?role=teacher' : '';
    apiFetch(`/api/collaboration/classrooms/${classOfferingId}/member-card/${studentId}${queryRole}`, {
        silent: true,
        signal: controller.signal,
    }).then((data) => {
        if (controller.signal.aborted || !overlay.isConnected) return;
        const card = data?.card;
        if (!card) return;
        const nameEl = overlay.querySelector('[data-mc-name]');
        if (nameEl && card.name) nameEl.textContent = card.name;
        const metaEl = overlay.querySelector('[data-mc-meta]');
        if (metaEl) {
            const parts = [];
            if (card.class_name) parts.push(`<span class="gc-member-card__class">${escapeHtml(card.class_name)}</span>`);
            if (card.student_id_number) parts.push(`<span class="gc-member-card__no">${escapeHtml(card.student_id_number)}</span>`);
            metaEl.innerHTML = parts.join('');
        }
        const moodEl = overlay.querySelector('[data-mc-mood]');
        if (moodEl && card.today_mood) {
            moodEl.textContent = card.today_mood;
            moodEl.hidden = false;
        }
        const contactsEl = overlay.querySelector('[data-mc-contacts]');
        if (contactsEl) {
            const items = [];
            if (card.qq) {
                items.push(`
                    <div class="gc-contact-row" data-mc-qq>
                        <span class="gc-contact-row__icon" aria-hidden="true">${gcIcon('qq')}</span>
                        <span class="gc-contact-row__value" title="QQ">${escapeHtml(card.qq)}</span>
                        ${gcIconBtn({
                            icon: 'copy',
                            label: '复制 QQ',
                            attrs: { 'data-mc-copy': card.qq, 'data-mc-copy-label': ' QQ 号' },
                        })}
                    </div>
                `);
            }
            if (card.email) {
                items.push(`
                    <div class="gc-contact-row" data-mc-email>
                        <span class="gc-contact-row__icon" aria-hidden="true">${gcIcon('mail')}</span>
                        <a class="gc-contact-row__value gc-contact-row__link" href="mailto:${escapeHtml(card.email)}" title="${escapeHtml(card.email)}">${escapeHtml(card.email)}</a>
                        ${gcIconBtn({
                            icon: 'copy',
                            label: '复制邮箱',
                            attrs: { 'data-mc-copy': card.email, 'data-mc-copy-label': '邮箱' },
                        })}
                    </div>
                `);
            }
            if (items.length) {
                contactsEl.innerHTML = items.join('');
                contactsEl.hidden = false;
                tipOwner?.destroy();
                tipOwner = attachTooltips(overlay);
            }
        }

        const growthEl = overlay.querySelector('[data-mc-growth]');
        if (growthEl) {
            growthEl.removeAttribute('aria-busy');
            growthEl.replaceChildren();
            if (card.cultivation_hidden) {
                const notice = document.createElement('div');
                notice.className = 'gc-member-card__hidden-note';
                notice.append(createComponent('chip', { label: '修为与雷达已隐藏', tone: 'neutral', size: 'sm' }));
                growthEl.append(notice);
                return;
            }
            const scoreVal = card.cultivation_score;
            const badge = card.tier_badge;
            const emblemUrl = safeRelativeUrl(badge?.emblem_url);
            const scoreRow = document.createElement('div');
            scoreRow.className = 'gc-member-card__cultivation';
            scoreRow.innerHTML = `
                <div class="gc-member-card__tier">
                    ${emblemUrl ? `<img class="lq-cultivation-emblem-img" src="${escapeHtml(emblemUrl)}" alt="" width="34" height="34" decoding="async">` : ''}
                    <div class="gc-member-card__tier-copy">
                        <span class="gc-member-card__tier-label">修为</span>
                        <strong>${escapeHtml(badge?.name || badge?.short_name || '初入课堂')}</strong>
                    </div>
                </div>
                <div class="gc-member-card__score-val" data-member-score>${scoreVal === null || scoreVal === undefined ? '—' : escapeHtml(String(scoreVal))}</div>
            `;
            growthEl.append(scoreRow);

            const radarWrap = document.createElement('div');
            radarWrap.className = 'gc-member-card__radar';
            if (card.radar && card.radar.available) {
                const radarNode = renderAbilityRadar(card.radar, { selfLabel: card.name || name });
                radarWrap.append(radarNode);
            } else {
                const emptyRadar = document.createElement('p');
                emptyRadar.className = 'lq-radar__empty';
                emptyRadar.textContent = '暂无能力雷达数据';
                radarWrap.append(emptyRadar);
            }
            growthEl.append(radarWrap);
        }
    }).catch(() => {
        if (controller.signal.aborted || !overlay.isConnected) return;
        const growthEl = overlay.querySelector('[data-mc-growth]');
        if (growthEl) {
            growthEl.removeAttribute('aria-busy');
            growthEl.innerHTML = '<div class="gc-member-card__cultivation"><div class="gc-member-card__tier-copy"><span class="gc-member-card__tier-label">修为</span><strong>—</strong></div><div class="gc-member-card__score-val" data-member-score>—</div></div>';
        }
    });
}

/* ============================================================================
 * 2. Teacher Excel Export of Group Scheme Details
 * ========================================================================== */

function parseDownloadFilename(headerValue, fallback) {
    const raw = String(headerValue || '');
    const utf8Match = /filename\*=UTF-8''([^;]+)/i.exec(raw);
    if (utf8Match?.[1]) {
        try { return decodeURIComponent(utf8Match[1].trim()); } catch { /* fallback */ }
    }
    const plainMatch = /filename="([^"]+)"/i.exec(raw) || /filename=([^;]+)/i.exec(raw);
    if (plainMatch?.[1]) return plainMatch[1].trim();
    return fallback;
}

export async function exportSchemeExcel({ schemeId, trigger = null }) {
    if (!schemeId) return;
    if (trigger?.dataset.exporting === '1') return;
    if (trigger) {
        trigger.dataset.exporting = '1';
        trigger.disabled = true;
        trigger.setAttribute('aria-busy', 'true');
    }
    try {
        const response = await fetch(`/api/collaboration/schemes/${encodeURIComponent(String(schemeId))}/export.xlsx`, {
            method: 'GET',
            credentials: 'same-origin',
        });
        if (!response.ok) {
            let detail = '导出分组 Excel 失败';
            try {
                const err = await response.json();
                if (err?.detail) detail = String(err.detail);
            } catch { /* ignore */ }
            throw new Error(detail);
        }
        const blob = await response.blob();
        const filename = parseDownloadFilename(
            response.headers.get('Content-Disposition'),
            `groups-scheme-${schemeId}.xlsx`,
        );
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = filename;
        link.hidden = true;
        document.body.appendChild(link);
        link.click();
        link.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 10000);
        notify('分组详情 Excel 已导出', 'success');
    } catch (error) {
        notify(error?.message || '导出分组 Excel 失败', 'danger');
    } finally {
        if (trigger && trigger.isConnected) {
            delete trigger.dataset.exporting;
            trigger.disabled = false;
            trigger.removeAttribute('aria-busy');
        }
    }
}

/* ============================================================================
 * 3. Redesigned Group Chat & Workspace Dialog
 * ========================================================================== */

function renderSidebarMember(member, group) {
    const leaderClass = member.is_leader ? ' is-leader' : '';
    const subParts = [member.class_name, member.student_id_number].filter(Boolean);
    return `
        <li class="gc-side-member${leaderClass}">
            <button data-lq-component="button" type="button" data-lq-shape="surface"
                class="lq-btn lq-btn--ghost lq-btn--sm gc-side-member__btn"
                data-collab-member-info="${member.student_id}"
                data-role="student"
                data-name="${escapeHtml(member.name)}"
                data-number="${escapeHtml(member.student_id_number || '')}"
                data-class-name="${escapeHtml(member.class_name || '')}"
                data-avatar="${escapeHtml(member.avatar_url || '')}"
                data-leader="${member.is_leader ? '1' : '0'}">
                <span class="gc-side-member__avatar" data-cultivation-student-id="${Number(member.student_id)}">
                    ${avatarHtml(member.name, member.avatar_url, 32, member.has_custom_avatar)}
                    ${member.is_leader ? `<span class="gc-avatar-crown" aria-hidden="true">${gcIcon('crown')}</span>` : ''}
                </span>
                <span class="gc-side-member__copy">
                    <span class="gc-side-member__name">${escapeHtml(member.name)}</span>
                    ${subParts.length ? `<small class="gc-side-member__meta">${escapeHtml(subParts.join(' · '))}</small>` : ''}
                </span>
            </button>
            ${group.can_nominate && !member.is_leader ? gcIconBtn({
                icon: 'crown',
                label: `举荐 ${member.name} 为组长`,
                attrs: { 'data-collab-nominate': group.id, 'data-candidate': member.student_id },
                extraClass: 'gc-side-member__nominate',
            }) : ''}
        </li>
    `;
}

function renderGoalSection(group, scheme) {
    const progress = Math.max(0, Math.min(100, Number(group.progress_percent) || 0));
    const editable = Boolean(group.can_set_goal && scheme.is_active);
    if (editable) {
        return `
            <form class="gc-goal-form" data-collab-goal-form="${group.id}">
                <textarea data-lq-component="textarea" class="lq-textarea gc-goal-form__input"
                    name="goal_text" rows="2" maxlength="600" placeholder="小组目标…">${escapeHtml(group.goal_text || '')}</textarea>
                <div class="gc-goal-form__bar">
                    <input data-lq-component="range" class="lq-range" name="progress_percent"
                        type="range" min="0" max="100" value="${progress}" aria-label="任务进度" data-collab-progress-range>
                    <output class="gc-goal-form__pct" data-collab-progress-output>${progress}%</output>
                    ${gcIconBtn({ icon: 'check', label: '保存目标与进度', variant: 'prominent', type: 'submit' })}
                </div>
            </form>
        `;
    }
    if (!group.goal_text && !progress) {
        return '<div class="gc-side-empty">—</div>';
    }
    return `
        <div class="gc-goal-readonly">
            ${group.goal_text ? `<p class="gc-goal-readonly__text">${escapeHtml(group.goal_text)}</p>` : ''}
            <div class="gc-progress-bar" role="progressbar" aria-label="任务进度" aria-valuenow="${progress}" aria-valuemin="0" aria-valuemax="100">
                <span class="gc-progress-bar__fill" style="--gc-progress:${progress}%"></span>
            </div>
            <span class="gc-goal-readonly__pct">${progress}%</span>
        </div>
    `;
}

function buildEmojiPopoverHtml() {
    const frequentHtml = DEFAULT_FREQUENT_EMOJIS.map((ch) => {
        const meta = getEmojiMeta(ch) || {};
        const inner = meta.code
            ? `<img src="${escapeHtml(buildTwemojiUrl(meta.code))}" alt="${escapeHtml(ch)}" loading="lazy" decoding="async">`
            : escapeHtml(ch);
        return `<button type="button" class="gc-emoji-btn" data-lq-shape="surface" data-gc-emoji-char="${escapeHtml(ch)}" aria-label="${escapeHtml(meta.name || ch)}" title="${escapeHtml(meta.name || ch)}">${inner}</button>`;
    }).join('');
    const categoriesHtml = EMOJI_CATEGORIES.map((cat) => `
        <div class="gc-emoji-group">
            <div class="gc-emoji-group__label">${escapeHtml(cat.label)}</div>
            <div class="gc-emoji-grid">
                ${cat.emojis.map((item) => `
                    <button type="button" class="gc-emoji-btn" data-lq-shape="surface" data-gc-emoji-char="${escapeHtml(item.char)}" aria-label="${escapeHtml(item.name || item.char)}" title="${escapeHtml(item.name || item.char)}">
                        <img src="${escapeHtml(buildTwemojiUrl(item.code))}" alt="${escapeHtml(item.char)}" loading="lazy" decoding="async">
                    </button>
                `).join('')}
            </div>
        </div>
    `).join('');
    return `
        <div class="gc-emoji-popover lq-glass lq-domain-raised" data-lq-component="popover" data-lq-material="raised" data-gc-emoji-popover role="dialog" aria-label="表情与表情包" hidden>
            <div class="gc-emoji-popover__tabs" role="tablist">
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--ghost lq-btn--sm gc-emoji-tab is-active" data-gc-emoji-tab="unicode" role="tab" aria-selected="true" aria-label="表情">
                    <span class="lq-btn__icon" aria-hidden="true">${gcIcon('smile')}</span>
                </button>
                <button data-lq-component="button" type="button" class="lq-btn lq-btn--ghost lq-btn--sm gc-emoji-tab" data-gc-emoji-tab="stickers" role="tab" aria-selected="false" aria-label="自定义表情包">
                    <span class="lq-btn__icon" aria-hidden="true">${gcIcon('sticker')}</span>
                </button>
                <div class="gc-emoji-popover__spacer"></div>
                ${gcIconBtn({
                    icon: 'plus',
                    label: '添加自定义表情包',
                    attrs: { 'data-gc-sticker-upload-btn': '', hidden: true },
                    extraClass: 'gc-sticker-upload',
                    tip: false,
                })}
                <input type="file" accept="image/png,image/jpeg,image/gif,image/webp" hidden data-gc-sticker-input>
            </div>
            <div class="gc-emoji-popover__body" data-gc-emoji-pane="unicode">
                <div class="gc-emoji-group">
                    <div class="gc-emoji-group__label">常用</div>
                    <div class="gc-emoji-grid">${frequentHtml}</div>
                </div>
                ${categoriesHtml}
            </div>
            <div class="gc-emoji-popover__body" data-gc-emoji-pane="stickers" hidden>
                <div class="gc-sticker-grid" data-gc-sticker-grid>
                    <div class="gc-side-empty">…</div>
                </div>
            </div>
        </div>
    `;
}

function buildGroupDialogHtml(group, scheme) {
    const progress = Math.max(0, Math.min(100, Number(group.progress_percent) || 0));
    const canChat = Boolean(group.my_membership || group.can_chat);
    const writable = Boolean(canChat && scheme.is_active);
    const countText = group.uncapped ? `${group.member_count}` : `${group.member_count}/${group.max_members}`;
    const hasGoalBanner = Boolean(group.goal_text);

    return `
        <div class="gc-workspace" data-gc-workspace data-side-open="true" data-group-id="${group.id}">
            <header class="gc-head">
                <div class="gc-head__title">
                    <strong class="gc-head__name">${escapeHtml(group.name)}</strong>
                    <span class="gc-head__badge" aria-label="${escapeHtml(countText)} 人">
                        <span class="gc-head__badge-icon" aria-hidden="true">${gcIcon('users')}</span>
                        <span>${escapeHtml(countText)}</span>
                    </span>
                    ${progress > 0 ? `
                        <button type="button" class="gc-head__progress" data-gc-focus-goal aria-label="任务进度 ${progress}%" title="任务进度 ${progress}%">
                            <span class="gc-head__progress-bar"><span style="--gc-progress:${progress}%"></span></span>
                            <span>${progress}%</span>
                        </button>
                    ` : ''}
                </div>
                <div class="gc-head__actions">
                    ${group.my_membership && scheme.id ? gcIconBtn({
                        icon: 'book-open',
                        label: '本组题目',
                        variant: 'soft',
                        attrs: { 'data-project-topics-open': '', 'data-pt-scheme': scheme.id, 'aria-haspopup': 'dialog' },
                    }) : ''}
                    ${canChat ? gcIconBtn({
                        icon: 'search',
                        label: '搜索消息',
                        attrs: { 'data-gc-search-toggle': '', 'aria-pressed': 'false' },
                    }) : ''}
                    ${gcIconBtn({
                        icon: 'panel-right',
                        label: '小组成员与详情',
                        attrs: { 'data-gc-side-toggle': '', 'aria-pressed': 'true' },
                    })}
                    ${gcIconBtn({
                        icon: 'x',
                        label: '关闭',
                        attrs: { 'data-collab-overlay-close': '' },
                    })}
                </div>
            </header>

            <div class="gc-body">
                ${canChat ? `
                <section class="gc-chat-pane"${writable ? ' data-group-chat-drop' : ''}>
                    <div class="gc-searchbar" data-gc-searchbar hidden>
                        <div class="lq-search gc-searchbar__field">
                            <input data-lq-component="input" type="search" class="lq-input" data-gc-search-input placeholder="搜索对话…" aria-label="搜索组内对话" autocomplete="off">
                        </div>
                        <span class="gc-searchbar__count" data-gc-search-count></span>
                        ${gcIconBtn({ icon: 'chevron-up', label: '上一条匹配', attrs: { 'data-gc-search-prev': '' }, tip: false })}
                        ${gcIconBtn({ icon: 'chevron-down', label: '下一条匹配', attrs: { 'data-gc-search-next': '' }, tip: false })}
                        ${gcIconBtn({ icon: 'x', label: '关闭搜索', attrs: { 'data-gc-search-close': '' }, tip: false })}
                    </div>

                    ${hasGoalBanner ? `
                    <button type="button" class="gc-pinned-goal" data-lq-shape="surface" data-gc-focus-goal aria-label="小组目标：${escapeHtml(group.goal_text)}">
                        <span class="gc-pinned-goal__icon" aria-hidden="true">${gcIcon('target')}</span>
                        <span class="gc-pinned-goal__text">${escapeHtml(group.goal_text)}</span>
                        <span class="gc-pinned-goal__pct">${progress}%</span>
                    </button>
                    ` : ''}

                    <div class="gc-stream-wrap">
                        <div class="group-chat-messages gc-stream" data-group-chat-messages data-ls-lightbox-scope data-ls-lightbox-label="${escapeHtml(group.name)}"></div>
                        <button data-lq-component="button" type="button" class="lq-btn lq-btn--glass lq-btn--sm gc-scroll-bottom" data-gc-scroll-bottom hidden aria-label="回到底部">
                            <span class="lq-btn__icon" aria-hidden="true">${gcIcon('arrow-down')}</span>
                            <span class="gc-scroll-bottom__count" data-gc-unread-count hidden></span>
                        </button>
                    </div>

                    ${writable ? `
                    <div class="group-chat-dropmask gc-dropmask" data-group-chat-dropmask aria-hidden="true">
                        <span class="gc-dropmask__icon">${gcIcon('upload-cloud')}</span>
                    </div>

                    <div class="gc-composer-area">
                        <div class="gc-emoji-anchor" data-gc-emoji-anchor>
                            ${buildEmojiPopoverHtml()}
                        </div>
                        <form class="group-chat-form gc-composer-form" data-group-chat-form="${group.id}" novalidate>
                            <div class="lq-composer lq-glass gc-composer" data-lq-composer data-lq-enter="send" data-lq-disabled="false" data-lq-busy="false" data-lq-has-content="false">
                                <div class="lq-composer__content gc-composer__staging" data-lq-composer-content>
                                    <div class="gc-reply-bar" data-gc-reply-bar hidden>
                                        <span class="gc-reply-bar__icon" aria-hidden="true">${gcIcon('reply')}</span>
                                        <span class="gc-reply-bar__text" data-gc-reply-text></span>
                                        ${gcIconBtn({ icon: 'x', label: '取消回复', attrs: { 'data-gc-reply-cancel': '' }, tip: false })}
                                    </div>
                                    <div class="gc-mention-popup" data-gc-mention-popup role="listbox" aria-label="选择要提及的成员" hidden></div>
                                    <div class="group-chat-pending gc-pending" data-group-chat-pending hidden></div>
                                </div>
                                <textarea class="lq-composer__input group-chat-text gc-composer__input"
                                    data-lq-composer-input data-autofocus name="content" rows="1" maxlength="800"
                                    placeholder="发条消息…" aria-label="消息内容"></textarea>
                                <div class="lq-composer__actions">
                                    <div class="lq-composer__tools">
                                        ${gcIconBtn({ icon: 'smile', label: '表情与表情包', attrs: { 'data-group-chat-emoji': '', 'aria-expanded': 'false' } })}
                                        ${gcIconBtn({ icon: 'image', label: '发送图片', attrs: { 'data-group-chat-image': '' } })}
                                        ${gcIconBtn({ icon: 'paperclip', label: '发送文件', attrs: { 'data-group-chat-file': '' } })}
                                        ${gcIconBtn({ icon: 'at-sign', label: '提及组员', attrs: { 'data-group-chat-mention': '' } })}
                                    </div>
                                    ${gcIconBtn({
                                        icon: 'send',
                                        label: '发送',
                                        variant: 'prominent',
                                        type: 'submit',
                                        attrs: { 'data-lq-composer-send': '' },
                                        disabled: true,
                                    })}
                                </div>
                            </div>
                            <input type="file" accept="image/*" multiple hidden data-group-chat-image-input>
                            <input type="file" multiple hidden data-group-chat-file-input>
                        </form>
                    </div>
                    ` : ''}
                </section>
                ` : ''}

                <aside class="gc-side" data-gc-side aria-label="小组详情">
                    <section class="gc-side__section">
                        <div class="gc-side__head">
                            <span class="gc-side__title">成员 (${group.member_count})</span>
                            ${group.can_invite ? gcIconBtn({
                                icon: 'plus',
                                label: '邀请同学加入',
                                attrs: { 'data-collab-invite-more': group.id },
                            }) : ''}
                        </div>
                        <ul class="gc-side-members" role="list">
                            ${(group.members || []).map((m) => renderSidebarMember(m, group)).join('')}
                        </ul>
                    </section>

                    <section class="gc-side__section" data-gc-goal-section>
                        <div class="gc-side__head">
                            <span class="gc-side__title">目标与进度</span>
                        </div>
                        ${renderGoalSection(group, scheme)}
                    </section>

                    ${canChat ? `
                    <section class="gc-side__section" data-gc-shared-section hidden>
                        <div class="gc-side__head">
                            <span class="gc-side__title">共享媒体</span>
                            <span class="gc-side__count" data-gc-shared-count></span>
                        </div>
                        <div class="gc-shared-gallery" data-gc-shared-gallery data-ls-lightbox-scope data-ls-lightbox-label="${escapeHtml(group.name)} · 共享图片"></div>
                        <div class="gc-shared-files" data-gc-shared-files></div>
                    </section>
                    ` : ''}
                </aside>
            </div>
        </div>
    `;
}

export function openGroupChatDialog({
    showOverlay,
    group,
    scheme,
    classOfferingId,
}) {
    const groupId = group.id;
    const canChat = Boolean(group.my_membership || group.can_chat);
    let stopChat = null;
    let tipOwner = null;
    let closeOverlayFn = null;

    const result = showOverlay(buildGroupDialogHtml(group, scheme), {
        cardClass: 'gc-dialog-card',
        onMount(overlay, close) {
            closeOverlayFn = close;
            const card = overlay.querySelector('.collab-overlay__card');
            card?.setAttribute('aria-label', `${group.name} 小组对话`);
            tipOwner = attachTooltips(overlay);

            const workspace = overlay.querySelector('[data-gc-workspace]');
            const sideToggle = overlay.querySelector('[data-gc-side-toggle]');
            const isNarrow = () => window.matchMedia('(max-width: 820px)').matches;

            const setSideOpen = (open) => {
                if (!workspace) return;
                workspace.dataset.sideOpen = String(Boolean(open));
                sideToggle?.setAttribute('aria-pressed', String(Boolean(open)));
            };
            // On narrow mobile screens start with sidebar closed so chat gets 100% width immediately.
            if (isNarrow()) setSideOpen(false);

            sideToggle?.addEventListener('click', () => {
                tipOwner?.hideAll();
                setSideOpen(workspace?.dataset.sideOpen !== 'true');
            });

            overlay.querySelectorAll('[data-gc-focus-goal]').forEach((btn) => {
                btn.addEventListener('click', () => {
                    setSideOpen(true);
                    const goalSection = overlay.querySelector('[data-gc-goal-section]');
                    goalSection?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
                    goalSection?.querySelector('textarea')?.focus();
                });
            });

            // Mobile tap on chat pane closes overlay sidebar if open
            overlay.querySelector('.gc-chat-pane')?.addEventListener('pointerdown', () => {
                if (isNarrow() && workspace?.dataset.sideOpen === 'true') {
                    setSideOpen(false);
                }
            });

            if (canChat) {
                stopChat = mountGroupChatController({
                    overlay,
                    group,
                    scheme,
                    classOfferingId,
                    showOverlay,
                    closeDialog: () => closeOverlayFn?.(),
                });
            }
        },
        onClose() {
            stopChat?.();
            stopChat = null;
            tipOwner?.destroy();
            tipOwner = null;
        },
    });
    return result;
}

function mountGroupChatController({
    overlay,
    group,
    scheme,
    classOfferingId,
    showOverlay,
}) {
    const groupId = group.id;
    const list = overlay.querySelector('[data-group-chat-messages]');
    const form = overlay.querySelector('[data-group-chat-form]');
    const composerRoot = form?.querySelector('[data-lq-composer]');
    const textInput = form?.querySelector('.group-chat-text');
    const sendBtn = form?.querySelector('[data-lq-composer-send]');
    const imageInput = form?.querySelector('[data-group-chat-image-input]');
    const fileInput = form?.querySelector('[data-group-chat-file-input]');
    const pendingBox = overlay.querySelector('[data-group-chat-pending]');
    const dropZone = overlay.querySelector('[data-group-chat-drop]');
    const replyBar = overlay.querySelector('[data-gc-reply-bar]');
    const replyTextEl = overlay.querySelector('[data-gc-reply-text]');
    const mentionPopup = overlay.querySelector('[data-gc-mention-popup]');
    const emojiBtn = overlay.querySelector('[data-group-chat-emoji]');
    const emojiPopover = overlay.querySelector('[data-gc-emoji-popover]');
    const stickerGrid = overlay.querySelector('[data-gc-sticker-grid]');
    const stickerUploadBtn = overlay.querySelector('[data-gc-sticker-upload-btn]');
    const stickerInput = overlay.querySelector('[data-gc-sticker-input]');
    const scrollBottomBtn = overlay.querySelector('[data-gc-scroll-bottom]');
    const unreadCountEl = overlay.querySelector('[data-gc-unread-count]');
    const searchToggleBtn = overlay.querySelector('[data-gc-search-toggle]');
    const searchBar = overlay.querySelector('[data-gc-searchbar]');
    const searchInput = overlay.querySelector('[data-gc-search-input]');
    const searchCountEl = overlay.querySelector('[data-gc-search-count]');
    const sharedSection = overlay.querySelector('[data-gc-shared-section]');
    const sharedGallery = overlay.querySelector('[data-gc-shared-gallery]');
    const sharedFiles = overlay.querySelector('[data-gc-shared-files]');
    const sharedCountEl = overlay.querySelector('[data-gc-shared-count]');

    if (!list) return () => {};

    const myName = String(window.APP_CONFIG?.userInfo?.name || '');
    const myId = String(window.APP_CONFIG?.userInfo?.id || '');
    const myRole = String(window.APP_CONFIG?.userInfo?.role || '').toLowerCase();
    const membersById = new Map((group.members || []).map((m) => [String(m.student_id), m]));

    const chatLifetime = new AbortController();
    const listeners = [];
    const listen = (target, type, fn, opts) => {
        if (!target) return;
        target.addEventListener(type, fn, opts);
        listeners.push(() => target.removeEventListener(type, fn, opts));
    };

    // Restore in-memory draft for this group
    const savedDraft = groupDrafts.get(String(groupId));
    let pending = savedDraft?.pending ? savedDraft.pending.map((item) => ({ ...item })) : [];
    let replyTo = savedDraft?.replyTo || null;
    if (textInput && savedDraft?.text) textInput.value = savedDraft.text;

    const messagesById = new Map();
    const nodesById = new Map();
    let orderedIds = [];
    let lastId = 0;
    let oldestId = 0;
    let hasMore = false;
    let loadingEarlier = false;
    let pollTimer = 0;
    let pollInFlight = false;
    let sending = false;
    let unreadWhileScrolled = 0;
    let composing = false;
    let committed = false;
    let stickersLoaded = false;
    let mentionIndex = 0;
    let mentionItems = [];
    let searchMatches = [];
    let searchCursor = -1;
    let emptyNode = null;
    let loadMoreNode = null;

    const isAtBottom = () => list.scrollHeight - list.scrollTop - list.clientHeight < 72;

    const persistDraft = () => {
        if (!form) return;
        const text = textInput?.value || '';
        const cleanPending = pending
            .filter((item) => item.status === 'ready' && item.id)
            .map(({ id, name, kind, url, file_size, mime_type }) => ({
                id, name, kind, url, file_size, mime_type, status: 'ready',
            }));
        if (text.trim() || cleanPending.length || replyTo) {
            groupDrafts.set(String(groupId), { text, pending: cleanPending, replyTo });
        } else {
            groupDrafts.delete(String(groupId));
        }
    };

    const syncComposerState = () => {
        if (!form || !textInput || !sendBtn) return;
        const hasText = Boolean(textInput.value.trim());
        const hasReadyAttachments = pending.some((item) => item.status === 'ready');
        const hasUploading = pending.some((item) => item.status === 'uploading');
        const blocked = sending || hasUploading || (!hasText && !hasReadyAttachments);
        sendBtn.disabled = blocked;
        sendBtn.classList.toggle('is-disabled', blocked);
        if (blocked) {
            sendBtn.setAttribute('aria-disabled', 'true');
            sendBtn.setAttribute('data-lq-disabled', 'true');
        } else {
            sendBtn.removeAttribute('aria-disabled');
            sendBtn.removeAttribute('data-lq-disabled');
        }
        if (composerRoot) {
            composerRoot.dataset.lqBusy = String(sending);
            composerRoot.dataset.lqHasContent = String(hasReadyAttachments);
        }
        // Auto-grow textarea cleanly up to 6 lines
        textInput.style.height = 'auto';
        const maxH = 148;
        textInput.style.height = `${Math.min(maxH, Math.max(40, textInput.scrollHeight))}px`;
        textInput.style.overflowY = textInput.scrollHeight > maxH ? 'auto' : 'hidden';
        persistDraft();
    };

    /* ---------------------------------------------------- Reply bar */
    const setReply = (message) => {
        replyTo = message ? {
            id: message.id,
            sender_name: message.sender_name || '成员',
            preview: message.content
                ? message.content.replace(/\s+/g, ' ').slice(0, 72)
                : (message.attachments?.length ? (message.attachments[0].kind === 'sticker' ? '[表情]' : (message.attachments[0].kind === 'image' ? '[图片]' : `[文件] ${message.attachments[0].name || ''}`)) : '[消息]'),
        } : null;
        if (replyBar && replyTextEl) {
            if (replyTo) {
                replyTextEl.textContent = `${replyTo.sender_name}：${replyTo.preview}`;
                replyBar.hidden = false;
                textInput?.focus();
            } else {
                replyTextEl.textContent = '';
                replyBar.hidden = true;
            }
        }
        persistDraft();
    };

    /* ---------------------------------------------------- Mixed-media staging */
    const revokeLocalUrl = (item) => {
        if (item?.localUrl) {
            try { URL.revokeObjectURL(item.localUrl); } catch { /* ignore */ }
            item.localUrl = '';
        }
    };

    const renderPending = () => {
        if (!pendingBox) return;
        if (!pending.length) {
            pendingBox.hidden = true;
            pendingBox.innerHTML = '';
            syncComposerState();
            return;
        }
        pendingBox.hidden = false;
        const images = [];
        const files = [];
        pending.forEach((item, index) => {
            if (item.kind === 'image') images.push({ item, index });
            else files.push({ item, index });
        });

        const imgHtml = images.length ? `
            <div class="gc-pending__images">
                ${images.map(({ item, index }) => {
                    const thumbSrc = escapeHtml(item.localUrl || item.url || '');
                    const stateClass = item.status === 'uploading' ? ' is-uploading' : (item.status === 'error' ? ' is-error' : '');
                    return `
                        <div class="gc-pending-img${stateClass}" data-pending-index="${index}">
                            <button type="button" class="gc-pending-img__preview" data-lq-shape="surface" data-gc-pending-preview="${index}" aria-label="预览 ${escapeHtml(item.name || '图片')}">
                                <img src="${thumbSrc}" alt="${escapeHtml(item.name || '图片')}">
                                ${item.status === 'uploading' ? '<span class="gc-pending-img__mask" aria-hidden="true"><span class="lq-spinner lq-spinner--sm"></span></span>' : ''}
                                ${item.status === 'error' ? `<span class="gc-pending-img__mask is-error" title="${escapeHtml(item.error || '上传失败')}">${gcIcon('refresh-cw')}</span>` : ''}
                            </button>
                            <button type="button" class="gc-pending-remove" data-group-chat-pending-remove="${index}" aria-label="移除 ${escapeHtml(item.name || '图片')}">${gcIcon('x')}</button>
                        </div>
                    `;
                }).join('')}
            </div>
        ` : '';

        const fileHtml = files.length ? `
            <div class="gc-pending__files">
                ${files.map(({ item, index }) => {
                    const stateClass = item.status === 'uploading' ? ' is-uploading' : (item.status === 'error' ? ' is-error' : '');
                    return `
                        <div class="group-chat-pending-chip gc-pending-file${stateClass}" data-pending-index="${index}">
                            <span class="gc-pending-file__icon" aria-hidden="true">${gcIcon(fileIconName(item.name, item.mime_type))}</span>
                            <span class="gc-pending-file__meta">
                                <strong title="${escapeHtml(item.name || '附件')}">${escapeHtml(item.name || '附件')}</strong>
                                <small>${item.status === 'uploading' ? '上传中…' : (item.status === 'error' ? (item.error || '失败') : formatSize(item.file_size || 0))}</small>
                            </span>
                            ${item.status === 'error' ? `<button type="button" class="gc-pending-retry" data-gc-pending-retry="${index}" aria-label="重试上传">${gcIcon('refresh-cw')}</button>` : ''}
                            <button type="button" class="gc-pending-file__remove" data-group-chat-pending-remove="${index}" aria-label="移除 ${escapeHtml(item.name || '附件')}">${gcIcon('x')}</button>
                        </div>
                    `;
                }).join('')}
            </div>
        ` : '';

        const footerHtml = pending.length >= 2 ? `
            <div class="gc-pending__bar">
                <span class="gc-pending__counter">${pending.length}/${CHAT_ATTACHMENT_LIMIT}</span>
                <button type="button" class="gc-pending__clear" data-gc-pending-clear aria-label="清空全部待发媒体" title="清空全部">
                    ${gcIcon('trash-2')}
                </button>
            </div>
        ` : '';

        pendingBox.innerHTML = `${imgHtml}${fileHtml}${footerHtml}`;
        syncComposerState();
    };

    const uploadSingleEntry = async (entry) => {
        if (!entry?.rawFile || chatLifetime.signal.aborted) return;
        entry.status = 'uploading';
        entry.error = '';
        renderPending();
        const fd = new FormData();
        fd.append('files', entry.rawFile);
        try {
            const data = await apiFetch(`/api/collaboration/groups/${groupId}/chat/attachments`, {
                method: 'POST',
                body: fd,
                silent: true,
                signal: chatLifetime.signal,
            });
            if (chatLifetime.signal.aborted || !pending.includes(entry)) return;
            const uploaded = data?.attachments?.[0];
            if (!uploaded) throw new Error('上传失败');
            Object.assign(entry, {
                id: uploaded.id,
                name: uploaded.name || entry.name,
                kind: uploaded.kind || entry.kind,
                url: uploaded.url,
                mime_type: uploaded.mime_type || entry.mime_type,
                file_size: uploaded.file_size || entry.file_size,
                status: 'ready',
                error: '',
            });
            renderPending();
        } catch (error) {
            if (chatLifetime.signal.aborted || !pending.includes(entry)) return;
            entry.status = 'error';
            entry.error = error?.message || '上传失败';
            renderPending();
            notify(entry.error, 'danger');
        }
    };

    const enqueueFiles = (rawFiles) => {
        if (!form) return;
        const incoming = Array.from(rawFiles || []).map(normalizeClipboardFile).filter(Boolean);
        if (!incoming.length) return;
        const room = CHAT_ATTACHMENT_LIMIT - pending.length;
        if (room <= 0) {
            notify(`单条消息最多 ${CHAT_ATTACHMENT_LIMIT} 个附件`, 'warning');
            return;
        }
        if (incoming.length > room) {
            notify(`最多添加 ${CHAT_ATTACHMENT_LIMIT} 个附件，已保留前 ${room} 个`, 'warning');
        }
        const batch = incoming.slice(0, room);
        const entries = batch.map((file) => {
            const isImg = String(file.type || '').toLowerCase().startsWith('image/')
                || /\.(png|jpe?g|gif|webp|bmp|avif)$/i.test(file.name || '');
            return {
                id: null,
                rawFile: file,
                name: file.name || '附件',
                mime_type: file.type || 'application/octet-stream',
                file_size: file.size || 0,
                kind: isImg ? 'image' : 'file',
                url: '',
                localUrl: isImg ? URL.createObjectURL(file) : '',
                status: 'uploading',
                error: '',
            };
        });
        pending.push(...entries);
        renderPending();
        entries.forEach((entry) => { void uploadSingleEntry(entry); });
    };

    /* ---------------------------------------------------- Message rendering */
    const renderAttachmentsHtml = (attachments, msgId) => {
        if (!attachments || !attachments.length) return '';
        const stickers = [];
        const images = [];
        const files = [];
        for (const att of attachments) {
            if (att.kind === 'sticker') stickers.push(att);
            else if (att.kind === 'image') images.push(att);
            else files.push(att);
        }
        const parts = [];
        if (stickers.length) {
            parts.push(stickers.map((att) => {
                const url = escapeHtml(att.url || '');
                const label = escapeHtml(att.name || '表情');
                return `<button type="button" class="group-chat-sticker gc-sticker-btn" data-lq-shape="surface" data-ls-lightbox data-ls-lightbox-src="${url}" data-ls-lightbox-original="${url}" data-ls-lightbox-title="${label}" aria-label="查看表情 ${label}"><img src="${url}" alt="${label}" loading="lazy" decoding="async"></button>`;
            }).join(''));
        }
        if (images.length) {
            const countAttr = Math.min(images.length, 4);
            parts.push(`
                <div class="gc-img-grid" data-count="${countAttr}">
                    ${images.map((att) => {
                        const url = escapeHtml(att.url || '');
                        const label = escapeHtml(att.name || '图片');
                        return `
                            <button type="button" class="gc-img-tile" data-lq-shape="surface"
                                data-ls-lightbox data-ls-lightbox-group="gc-chat-${groupId}"
                                data-ls-lightbox-src="${url}" data-ls-lightbox-original="${url}"
                                data-ls-lightbox-title="${label}" data-ls-lightbox-download="${url}?download=1"
                                aria-label="查看大图 ${label}">
                                <img src="${url}" alt="${label}" loading="lazy" decoding="async">
                            </button>
                        `;
                    }).join('')}
                </div>
            `);
        }
        if (files.length) {
            parts.push(`
                <div class="gc-file-list">
                    ${files.map((att) => {
                        const url = escapeHtml(att.url || '');
                        const name = escapeHtml(att.name || '文件');
                        return `
                            <a class="group-chat-file-chip gc-file-card" href="${url}?download=1" target="_blank" rel="noopener" download="${name}">
                                <span class="gc-file-card__icon" aria-hidden="true">${gcIcon(fileIconName(att.name, att.mime_type))}</span>
                                <span class="gc-file-card__meta">
                                    <strong>${name}</strong>
                                    <small>${escapeHtml(formatSize(att.file_size || 0))}</small>
                                </span>
                                <span class="gc-file-card__dl" aria-hidden="true">${gcIcon('download')}</span>
                            </a>
                        `;
                    }).join('')}
                </div>
            `);
        }
        return `<div class="group-chat-atts gc-atts" data-att-msg="${msgId}">${parts.join('')}</div>`;
    };

    const resolveSenderInfo = (message) => {
        const role = String(message.sender_role || 'student').toLowerCase();
        const pk = message.sender_user_pk ?? null;
        const known = role === 'student' && pk !== null ? membersById.get(String(pk)) : null;
        const name = message.sender_name || known?.name || (role === 'teacher' ? '老师' : '成员');
        const avatarUrl = message.sender_avatar_url || known?.avatar_url || '';
        const hasCustom = message.sender_has_custom_avatar ?? known?.has_custom_avatar ?? false;
        const isLeader = Boolean(message.sender_is_leader ?? known?.is_leader);
        const studentNumber = message.sender_student_number || known?.student_id_number || '';
        const className = message.sender_class_name || known?.class_name || '';
        return { role, pk, name, avatarUrl, hasCustom, isLeader, studentNumber, className };
    };

    const renderMessageContent = (row, message, connected = false) => {
        row.classList.toggle('is-mine', Boolean(message.is_mine));
        row.classList.toggle('is-connected', Boolean(connected));
        row.classList.toggle('is-recalled', Boolean(message.recalled));
        if (message.recalled) {
            const actor = message.is_mine ? '你' : escapeHtml(message.sender_name || '对方');
            row.innerHTML = `<span class="group-chat-recalled gc-recalled">${actor}撤回了一条消息</span>`;
            return;
        }

        const sender = resolveSenderInfo(message);
        const dt = parseTimestamp(message.created_at);
        const clock = formatClock(dt);
        const hasText = Boolean(message.content);
        const attachments = Array.isArray(message.attachments) ? message.attachments : [];
        const hasAttachments = attachments.length > 0;
        const isPureSticker = !hasText && hasAttachments && attachments.every((a) => a.kind === 'sticker');
        const isPureImages = !hasText && hasAttachments && attachments.every((a) => a.kind === 'image');
        const frameless = isPureSticker || isPureImages;
        const jumbo = hasText && !hasAttachments && !message.reply_to && isPureJumboEmoji(message.content);

        const memberAttrs = sender.pk !== null
            ? `data-collab-member-info="${escapeHtml(String(sender.pk))}" data-role="${escapeHtml(sender.role)}" data-name="${escapeHtml(sender.name)}" data-number="${escapeHtml(sender.studentNumber)}" data-class-name="${escapeHtml(sender.className)}" data-avatar="${escapeHtml(sender.avatarUrl)}" data-leader="${sender.isLeader ? '1' : '0'}"`
            : '';

        const avatarEl = !connected
            ? (sender.pk !== null
                ? `<button type="button" class="gc-msg__avatar-btn" ${memberAttrs} aria-label="查看 ${escapeHtml(sender.name)} 的资料" title="${escapeHtml(sender.name)}">
                    <span class="gc-msg__avatar-host"${sender.role === 'student' ? ` data-cultivation-student-id="${Number(sender.pk)}"` : ''}>
                        ${avatarHtml(sender.name, sender.avatarUrl, 32, sender.hasCustom)}
                        ${sender.isLeader ? `<span class="gc-avatar-crown" aria-hidden="true">${gcIcon('crown')}</span>` : ''}
                    </span>
                </button>`
                : `<span class="gc-msg__avatar-host">${avatarHtml(sender.name, sender.avatarUrl, 32, sender.hasCustom)}</span>`)
            : '<span class="gc-msg__avatar-spacer" aria-hidden="true"></span>';

        const headerHtml = !connected && !message.is_mine ? `
            <div class="gc-msg__head">
                ${sender.pk !== null
                    ? `<button type="button" class="group-chat-msg__name gc-msg__author" data-lq-shape="surface" ${memberAttrs}>${escapeHtml(sender.name)}</button>`
                    : `<span class="group-chat-msg__name gc-msg__author">${escapeHtml(sender.name)}</span>`}
                ${sender.isLeader ? `<span class="gc-role-tag is-leader" title="组长" aria-label="组长">${gcIcon('crown')}</span>` : ''}
                ${sender.role === 'teacher' ? '<span class="gc-role-tag is-teacher">老师</span>' : ''}
                ${clock ? `<time class="gc-msg__time" datetime="${escapeHtml(message.created_at || '')}">${escapeHtml(clock)}</time>` : ''}
            </div>
        ` : (!connected && message.is_mine && clock ? `
            <div class="gc-msg__head is-mine">
                <time class="gc-msg__time" datetime="${escapeHtml(message.created_at || '')}">${escapeHtml(clock)}</time>
            </div>
        ` : '');

        const quoteHtml = message.reply_to ? `
            <button type="button" class="gc-quote" data-lq-shape="surface" data-gc-jump="${escapeHtml(String(message.reply_to.id))}">
                <strong>${escapeHtml(message.reply_to.sender_name || '成员')}</strong>
                <span>${escapeHtml(message.reply_to.preview || '')}</span>
            </button>
        ` : '';

        const bodyHtml = hasText
            ? `<div class="group-chat-msg__body gc-msg__text${jumbo ? ' is-jumbo' : ''}">${formatMessageRichText(message.content, { myName })}</div>`
            : '';

        const attsHtml = renderAttachmentsHtml(attachments, message.id);

        const contentBlock = frameless
            ? `<div class="gc-msg__frameless">${quoteHtml}${attsHtml}</div>`
            : `<div class="lq-bubble ${message.is_mine ? 'lq-bubble--outgoing' : 'lq-bubble--incoming'}${connected ? ' is-connected' : ''} gc-bubble">${quoteHtml}${bodyHtml}${attsHtml}</div>`;

        const ageMs = dt ? (Date.now() - dt.getTime()) : 0;
        const canRecall = Boolean(form && message.is_mine && ageMs <= CHAT_RECALL_WINDOW_MS);
        const actionsHtml = `
            <div class="gc-msg__actions">
                ${form ? gcIconBtn({ icon: 'reply', label: '回复', attrs: { 'data-gc-reply': String(message.id) }, tip: false }) : ''}
                ${hasText ? gcIconBtn({ icon: 'copy', label: '复制', attrs: { 'data-gc-copy': String(message.id) }, tip: false }) : ''}
                ${canRecall ? gcIconBtn({ icon: 'undo', label: '撤回', attrs: { 'data-group-chat-recall': '' }, tip: false }) : ''}
            </div>
        `;

        row.innerHTML = `
            <div class="gc-msg__avatar">${avatarEl}</div>
            <div class="gc-msg__col">
                ${headerHtml}
                <div class="gc-msg__row">
                    ${contentBlock}
                    ${actionsHtml}
                </div>
            </div>
        `;
    };

    const shouldConnect = (prevMsg, curMsg) => {
        if (!prevMsg || !curMsg || prevMsg.recalled || curMsg.recalled) return false;
        const sameSender = prevMsg.sender_user_pk !== undefined && prevMsg.sender_user_pk !== null
            ? (prevMsg.sender_user_pk === curMsg.sender_user_pk && prevMsg.sender_role === curMsg.sender_role)
            : (Boolean(prevMsg.is_mine) === Boolean(curMsg.is_mine) && prevMsg.sender_name === curMsg.sender_name);
        if (!sameSender) return false;
        const prevDate = parseTimestamp(prevMsg.created_at);
        const curDate = parseTimestamp(curMsg.created_at);
        if (!prevDate || !curDate) return false;
        const diff = curDate.getTime() - prevDate.getTime();
        return dayKeyOf(prevDate) === dayKeyOf(curDate) && diff >= 0 && diff < CHAT_CONNECT_GAP_MS;
    };

    const syncSeparatorsAndEmpty = () => {
        // Remove old separators
        list.querySelectorAll('.gc-divider').forEach((node) => node.remove());
        if (!orderedIds.length) {
            if (!emptyNode) {
                emptyNode = document.createElement('div');
                emptyNode.className = 'gc-empty';
                emptyNode.innerHTML = `<span class="gc-empty__icon" aria-hidden="true">${gcIcon('message-circle')}</span>`;
            }
            if (!emptyNode.isConnected) list.append(emptyNode);
            return;
        }
        emptyNode?.remove();

        // Update load-more button at top
        if (hasMore) {
            if (!loadMoreNode) {
                loadMoreNode = document.createElement('div');
                loadMoreNode.className = 'gc-load-more';
                loadMoreNode.innerHTML = `<button data-lq-component="button" type="button" class="lq-btn lq-btn--ghost lq-btn--sm" data-gc-load-more><span class="lq-btn__icon" aria-hidden="true">${gcIcon('clock')}</span><span class="lq-btn__label">更早消息</span></button>`;
            }
            if (list.firstElementChild !== loadMoreNode) list.prepend(loadMoreNode);
        } else {
            loadMoreNode?.remove();
        }

        let prevMsg = null;
        let prevDate = null;
        for (const id of orderedIds) {
            const msg = messagesById.get(id);
            const node = nodesById.get(id);
            if (!msg || !node) continue;
            const curDate = parseTimestamp(msg.created_at);
            let insertedDivider = false;
            if (curDate) {
                const curDay = dayKeyOf(curDate);
                const prevDay = prevDate ? dayKeyOf(prevDate) : '';
                if (!prevDate || curDay !== prevDay) {
                    const div = document.createElement('div');
                    div.className = 'gc-divider';
                    div.setAttribute('role', 'separator');
                    div.innerHTML = `<span>${escapeHtml(formatDayLabel(curDate))}</span>`;
                    list.insertBefore(div, node);
                    insertedDivider = true;
                } else if (curDate.getTime() - prevDate.getTime() >= CHAT_TIME_DIVIDER_GAP_MS) {
                    const div = document.createElement('div');
                    div.className = 'gc-divider is-time';
                    div.setAttribute('role', 'separator');
                    div.innerHTML = `<span>${escapeHtml(formatClock(curDate))}</span>`;
                    list.insertBefore(div, node);
                    insertedDivider = true;
                }
            }
            const nextConnected = !insertedDivider && shouldConnect(prevMsg, msg);
            if (node.classList.contains('is-connected') !== nextConnected) {
                renderMessageContent(node, msg, nextConnected);
            }
            prevMsg = msg;
            prevDate = curDate || prevDate;
        }
    };

    const syncSharedMediaPanel = () => {
        if (!sharedSection || !sharedGallery || !sharedFiles) return;
        const images = [];
        const files = [];
        for (let i = orderedIds.length - 1; i >= 0; i -= 1) {
            const msg = messagesById.get(orderedIds[i]);
            if (!msg || msg.recalled || !msg.attachments?.length) continue;
            for (const att of msg.attachments) {
                if (att.kind === 'image' && images.length < 9) images.push(att);
                else if (att.kind === 'file' && files.length < 6) files.push(att);
            }
        }
        const total = images.length + files.length;
        sharedSection.hidden = total === 0;
        if (sharedCountEl) sharedCountEl.textContent = total ? String(total) : '';
        sharedGallery.hidden = !images.length;
        sharedGallery.innerHTML = images.map((att) => {
            const url = escapeHtml(att.url || '');
            const label = escapeHtml(att.name || '图片');
            return `<button type="button" class="gc-shared-thumb" data-lq-shape="surface" data-ls-lightbox data-ls-lightbox-group="gc-shared-${groupId}" data-ls-lightbox-src="${url}" data-ls-lightbox-original="${url}" data-ls-lightbox-title="${label}" aria-label="${label}"><img src="${url}" alt="${label}" loading="lazy" decoding="async"></button>`;
        }).join('');
        sharedFiles.hidden = !files.length;
        sharedFiles.innerHTML = files.map((att) => {
            const url = escapeHtml(att.url || '');
            const name = escapeHtml(att.name || '文件');
            return `<a class="gc-shared-file" href="${url}?download=1" target="_blank" rel="noopener" download="${name}"><span aria-hidden="true">${gcIcon(fileIconName(att.name, att.mime_type))}</span><span>${name}</span></a>`;
        }).join('');
    };

    const updateScrollPill = () => {
        if (!scrollBottomBtn || !unreadCountEl) return;
        const atBottom = isAtBottom();
        if (atBottom) {
            unreadWhileScrolled = 0;
            scrollBottomBtn.hidden = true;
            unreadCountEl.hidden = true;
            return;
        }
        scrollBottomBtn.hidden = false;
        if (unreadWhileScrolled > 0) {
            unreadCountEl.textContent = unreadWhileScrolled > 99 ? '99+' : String(unreadWhileScrolled);
            unreadCountEl.hidden = false;
        } else {
            unreadCountEl.hidden = true;
        }
    };

    const mergeMessages = (messages, { prepend = false, forceScroll = false } = {}) => {
        if (chatLifetime.signal.aborted || !messages?.length) return;
        const wasAtBottom = isAtBottom();
        const prevHeight = list.scrollHeight;
        const prevTop = list.scrollTop;
        let addedIncoming = 0;

        for (const msg of messages) {
            const id = String(msg.id);
            const numericId = Number(msg.id);
            if (nodesById.has(id)) {
                // Reconcile recalled status or enriched metadata if updated
                const existing = messagesById.get(id);
                if (msg.recalled && !existing?.recalled) {
                    messagesById.set(id, msg);
                    renderMessageContent(nodesById.get(id), msg, false);
                }
                continue;
            }
            messagesById.set(id, msg);
            const row = document.createElement('div');
            row.className = `group-chat-msg gc-msg${msg.is_mine ? ' is-mine' : ''}`;
            row.dataset.msgId = id;
            const dt = parseTimestamp(msg.created_at);
            if (msg.is_mine) row.dataset.createdMs = String(dt ? dt.getTime() : Date.now());
            renderMessageContent(row, msg, false);
            nodesById.set(id, row);

            // Insert strictly in ascending numeric msgId order (handles out-of-order send/poll replies)
            let insertBeforeNode = null;
            for (const existingId of orderedIds) {
                if (Number(existingId) > numericId) {
                    insertBeforeNode = nodesById.get(existingId);
                    break;
                }
            }
            list.insertBefore(row, insertBeforeNode);
            orderedIds.push(id);
            orderedIds.sort((a, b) => Number(a) - Number(b));
            if (!prepend && !msg.is_mine) addedIncoming += 1;
        }

        if (orderedIds.length) {
            oldestId = Number(orderedIds[0]);
        }
        syncSeparatorsAndEmpty();
        syncSharedMediaPanel();

        if (prepend) {
            list.scrollTop = prevTop + (list.scrollHeight - prevHeight);
        } else if (forceScroll || wasAtBottom) {
            list.scrollTop = list.scrollHeight;
            unreadWhileScrolled = 0;
            updateScrollPill();
        } else if (addedIncoming > 0) {
            unreadWhileScrolled += addedIncoming;
            updateScrollPill();
        }
    };

    const markRecalled = (ids) => {
        let changed = false;
        for (const id of ids || []) {
            const key = String(id);
            const node = nodesById.get(key);
            const msg = messagesById.get(key);
            if (node && !node.classList.contains('is-recalled')) {
                const updated = { ...(msg || { id }), recalled: true, is_mine: node.classList.contains('is-mine') };
                messagesById.set(key, updated);
                renderMessageContent(node, updated, false);
                changed = true;
            }
        }
        if (changed) {
            syncSeparatorsAndEmpty();
            syncSharedMediaPanel();
        }
    };

    const sweepRecallButtons = () => {
        const now = Date.now();
        nodesById.forEach((node) => {
            const btn = node.querySelector('[data-group-chat-recall]');
            if (btn && now - Number(node.dataset.createdMs || 0) > CHAT_RECALL_WINDOW_MS) {
                btn.remove();
            }
        });
    };

    /* ---------------------------------------------------- Polling (single-flight) */
    const scheduleNextPoll = () => {
        if (chatLifetime.signal.aborted) return;
        window.clearTimeout(pollTimer);
        pollTimer = window.setTimeout(() => { void poll(); }, CHAT_POLL_INTERVAL_MS);
    };

    const poll = async () => {
        if (chatLifetime.signal.aborted || pollInFlight) return;
        if (document.hidden) {
            scheduleNextPoll();
            return;
        }
        pollInFlight = true;
        const initialLoad = lastId === 0;
        try {
            const data = await apiFetch(`/api/collaboration/groups/${groupId}/chat?after_id=${lastId}`, {
                silent: true,
                signal: chatLifetime.signal,
            });
            if (chatLifetime.signal.aborted) return;
            if (initialLoad && typeof data.has_more === 'boolean') {
                hasMore = data.has_more;
            }
            const incoming = data.messages || [];
            if (incoming.length) {
                mergeMessages(incoming, { forceScroll: initialLoad });
                lastId = Number(incoming[incoming.length - 1].id);
            } else if (initialLoad) {
                syncSeparatorsAndEmpty();
            }
            markRecalled(data.recalls);
            sweepRecallButtons();
        } catch { /* transient poll failure */ }
        finally {
            pollInFlight = false;
            scheduleNextPoll();
        }
    };

    const loadEarlier = async () => {
        if (loadingEarlier || !hasMore || !oldestId || chatLifetime.signal.aborted) return;
        loadingEarlier = true;
        const btn = loadMoreNode?.querySelector('button');
        if (btn) btn.disabled = true;
        try {
            const data = await apiFetch(`/api/collaboration/groups/${groupId}/chat?before_id=${oldestId}`, {
                silent: true,
                signal: chatLifetime.signal,
            });
            if (chatLifetime.signal.aborted) return;
            hasMore = Boolean(data.has_more);
            mergeMessages(data.messages || [], { prepend: true });
            syncSeparatorsAndEmpty();
        } catch {
            notify('加载更早消息失败', 'danger');
        } finally {
            loadingEarlier = false;
            const latestBtn = loadMoreNode?.querySelector('button');
            if (latestBtn) latestBtn.disabled = false;
        }
    };

    /* ---------------------------------------------------- Emoji & Stickers Popover */
    const setEmojiOpen = (open) => {
        if (!emojiPopover || !emojiBtn) return;
        emojiPopover.hidden = !open;
        emojiBtn.setAttribute('aria-expanded', String(Boolean(open)));
        if (open && !stickersLoaded) {
            stickersLoaded = true;
            void loadCustomStickers();
        }
    };

    const renderStickers = (custom) => {
        if (!stickerGrid) return;
        if (!custom?.length) {
            stickerGrid.innerHTML = '<div class="gc-side-empty">点右上角 + 添加常用表情包</div>';
            return;
        }
        stickerGrid.innerHTML = custom.map((item) => `
            <button type="button" class="gc-sticker-pick" data-lq-shape="surface" data-gc-sticker-id="${escapeHtml(String(item.id))}" title="${escapeHtml(item.name || '表情')}" aria-label="发送表情 ${escapeHtml(item.name || '')}">
                <img src="${escapeHtml(item.image_url)}" alt="${escapeHtml(item.name || '')}" loading="lazy" decoding="async">
            </button>
        `).join('');
    };

    const loadCustomStickers = async () => {
        try {
            const data = await apiFetch(`/api/classrooms/${classOfferingId}/emoji-panel`, {
                silent: true,
                signal: chatLifetime.signal,
            });
            if (chatLifetime.signal.aborted) return;
            renderStickers(data?.custom_emojis || []);
        } catch {
            if (!chatLifetime.signal.aborted) renderStickers([]);
        }
    };

    const insertAtCaret = (str) => {
        if (!textInput) return;
        const start = textInput.selectionStart ?? textInput.value.length;
        const end = textInput.selectionEnd ?? textInput.value.length;
        textInput.setRangeText(str, start, end, 'end');
        textInput.focus();
        syncComposerState();
    };

    const sendSticker = async (emojiId) => {
        if (!form || sending) return;
        sending = true;
        syncComposerState();
        try {
            const body = { sticker_emoji_id: Number(emojiId) };
            if (replyTo?.id) body.reply_to_id = Number(replyTo.id);
            const data = await apiFetch(`/api/collaboration/groups/${groupId}/chat`, {
                method: 'POST',
                body,
                silent: true,
            });
            setReply(null);
            mergeMessages([data.message], { forceScroll: true });
        } catch (error) {
            notify(error?.message || '发送表情失败', 'danger');
        } finally {
            sending = false;
            syncComposerState();
        }
    };

    /* ---------------------------------------------------- @ Mentions */
    const closeMentions = () => {
        if (mentionPopup) mentionPopup.hidden = true;
        mentionItems = [];
        mentionIndex = 0;
    };

    const mentionQueryAtCaret = () => {
        if (!textInput || composing) return null;
        const before = textInput.value.slice(0, textInput.selectionStart ?? textInput.value.length);
        const match = /(^|[\s\u3000])@([^\s@]{0,20})$/.exec(before);
        return match ? match[2] : null;
    };

    const renderMentions = () => {
        if (!mentionPopup || !form) return;
        const query = mentionQueryAtCaret();
        if (query === null) { closeMentions(); return; }
        const q = query.toLowerCase();
        const list2 = [];
        if (!q || '全体成员'.includes(q) || 'all'.includes(q)) {
            list2.push({ label: '全体成员', meta: `${group.member_count} 人`, avatar: null, isAll: true });
        }
        for (const m of group.members || []) {
            if (String(m.student_id) === myId && myRole === 'student') continue;
            if (!q || String(m.name || '').toLowerCase().includes(q) || String(m.student_id_number || '').includes(q)) {
                list2.push({ label: m.name, meta: m.class_name || '', avatar: m.avatar_url, hasCustom: m.has_custom_avatar });
            }
        }
        mentionItems = list2.slice(0, 8);
        if (!mentionItems.length) { closeMentions(); return; }
        mentionIndex = Math.min(mentionIndex, mentionItems.length - 1);
        mentionPopup.innerHTML = mentionItems.map((item, idx) => `
            <button type="button" role="option" data-lq-shape="surface" aria-selected="${idx === mentionIndex}" class="gc-mention-opt${idx === mentionIndex ? ' is-active' : ''}" data-gc-mention-pick="${escapeHtml(item.label)}">
                ${item.isAll
                    ? `<span class="gc-mention-opt__all" aria-hidden="true">${gcIcon('users')}</span>`
                    : avatarHtml(item.label, item.avatar, 24, item.hasCustom)}
                <span class="gc-mention-opt__name">@${escapeHtml(item.label)}</span>
                ${item.meta ? `<small class="gc-mention-opt__meta">${escapeHtml(item.meta)}</small>` : ''}
            </button>
        `).join('');
        mentionPopup.hidden = false;
    };

    const applyMention = (label) => {
        if (!textInput) return;
        const caret = textInput.selectionStart ?? textInput.value.length;
        const before = textInput.value.slice(0, caret);
        const replaced = before.replace(/@([^\s@]{0,20})$/, `@${label} `);
        textInput.value = replaced + textInput.value.slice(caret);
        textInput.setSelectionRange(replaced.length, replaced.length);
        closeMentions();
        textInput.focus();
        syncComposerState();
    };

    /* ---------------------------------------------------- Search messages */
    const clearSearchHighlights = () => {
        list.querySelectorAll('.gc-msg.is-search-hit, .gc-msg.is-search-current').forEach((node) => {
            node.classList.remove('is-search-hit', 'is-search-current');
        });
    };

    const focusSearchMatch = (idx) => {
        if (!searchMatches.length) {
            if (searchCountEl) searchCountEl.textContent = searchInput?.value.trim() ? '0/0' : '';
            return;
        }
        searchCursor = ((idx % searchMatches.length) + searchMatches.length) % searchMatches.length;
        list.querySelectorAll('.gc-msg.is-search-current').forEach((n) => n.classList.remove('is-search-current'));
        const hitId = searchMatches[searchCursor];
        const node = nodesById.get(hitId);
        if (node) {
            node.classList.add('is-search-current');
            node.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }
        if (searchCountEl) searchCountEl.textContent = `${searchCursor + 1}/${searchMatches.length}`;
    };

    const runSearch = () => {
        clearSearchHighlights();
        const q = String(searchInput?.value || '').trim().toLowerCase();
        searchMatches = [];
        searchCursor = -1;
        if (!q) {
            if (searchCountEl) searchCountEl.textContent = '';
            return;
        }
        for (const id of orderedIds) {
            const msg = messagesById.get(id);
            if (!msg || msg.recalled) continue;
            const hay = `${msg.content || ''} ${msg.sender_name || ''} ${(msg.attachments || []).map((a) => a.name || '').join(' ')}`.toLowerCase();
            if (hay.includes(q)) {
                searchMatches.push(id);
                nodesById.get(id)?.classList.add('is-search-hit');
            }
        }
        focusSearchMatch(searchMatches.length - 1);
    };

    const setSearchOpen = (open) => {
        if (!searchBar || !searchToggleBtn) return;
        searchBar.hidden = !open;
        searchToggleBtn.setAttribute('aria-pressed', String(Boolean(open)));
        if (open) {
            searchInput?.focus();
        } else {
            if (searchInput) searchInput.value = '';
            clearSearchHighlights();
            searchMatches = [];
            if (searchCountEl) searchCountEl.textContent = '';
        }
    };

    /* ---------------------------------------------------- Event Wiring */
    listen(list, 'scroll', updateScrollPill, { passive: true });
    listen(scrollBottomBtn, 'click', () => {
        list.scrollTo({ top: list.scrollHeight, behavior: 'smooth' });
        unreadWhileScrolled = 0;
        updateScrollPill();
    });

    listen(searchToggleBtn, 'click', () => setSearchOpen(Boolean(searchBar?.hidden)));
    listen(overlay.querySelector('[data-gc-search-close]'), 'click', () => setSearchOpen(false));
    listen(searchInput, 'input', runSearch);
    listen(searchInput, 'keydown', (event) => {
        if (event.key === 'Enter') {
            event.preventDefault();
            focusSearchMatch(event.shiftKey ? searchCursor - 1 : searchCursor + 1);
        } else if (event.key === 'Escape') {
            event.preventDefault();
            event.stopPropagation();
            setSearchOpen(false);
        }
    });
    listen(overlay.querySelector('[data-gc-search-prev]'), 'click', () => focusSearchMatch(searchCursor - 1));
    listen(overlay.querySelector('[data-gc-search-next]'), 'click', () => focusSearchMatch(searchCursor + 1));

    // Message stream delegated actions (reply, copy, recall, jump to quote, load more, member card)
    listen(list, 'click', async (event) => {
        const loadBtn = event.target.closest('[data-gc-load-more]');
        if (loadBtn) { void loadEarlier(); return; }

        const jumpBtn = event.target.closest('[data-gc-jump]');
        if (jumpBtn) {
            const targetNode = nodesById.get(String(jumpBtn.dataset.gcJump));
            if (targetNode) {
                targetNode.scrollIntoView({ behavior: 'smooth', block: 'center' });
                targetNode.classList.remove('is-flash');
                void targetNode.offsetWidth;
                targetNode.classList.add('is-flash');
                window.setTimeout(() => targetNode.classList.remove('is-flash'), 1200);
            } else {
                notify('原消息在更早记录中', 'info');
            }
            return;
        }

        const replyBtn = event.target.closest('[data-gc-reply]');
        if (replyBtn) {
            const msg = messagesById.get(String(replyBtn.dataset.gcReply));
            if (msg) setReply(msg);
            return;
        }

        const copyBtn = event.target.closest('[data-gc-copy]');
        if (copyBtn) {
            const msg = messagesById.get(String(copyBtn.dataset.gcCopy));
            if (msg?.content && await copyText(msg.content)) {
                const slot = copyBtn.querySelector('.lq-btn__icon');
                if (slot) {
                    slot.innerHTML = gcIcon('check');
                    window.setTimeout(() => { if (slot.isConnected) slot.innerHTML = gcIcon('copy'); }, 1400);
                }
            }
            return;
        }

        const recallBtn = event.target.closest('[data-group-chat-recall]');
        if (recallBtn) {
            const row = recallBtn.closest('[data-msg-id]');
            const messageId = row?.dataset.msgId;
            if (!messageId) return;
            recallBtn.disabled = true;
            try {
                await apiFetch(`/api/collaboration/groups/${groupId}/chat/${messageId}/recall`, {
                    method: 'POST',
                    silent: true,
                });
                markRecalled([messageId]);
            } catch (error) {
                recallBtn.disabled = false;
                notify(error?.message || '撤回失败', 'danger');
            }
            return;
        }

        // Open rich member card with @mention callback when clicking avatar/name in chat
        const memberTrigger = event.target.closest('[data-collab-member-info]');
        if (memberTrigger) {
            event.stopPropagation();
            const ds = memberTrigger.dataset;
            openMemberDetailCard({
                showOverlay,
                classOfferingId,
                studentId: ds.collabMemberInfo,
                role: ds.role || 'student',
                name: ds.name || '同学',
                number: ds.number || '',
                className: ds.className || '',
                avatar: ds.avatar || '',
                isLeader: ds.leader === '1',
                trigger: memberTrigger,
                onMention: form ? (targetName) => insertAtCaret(`@${targetName} `) : null,
            });
        }
    });

    // Sidebar member click also injects onMention callback
    listen(overlay.querySelector('[data-gc-side]'), 'click', (event) => {
        const memberTrigger = event.target.closest('[data-collab-member-info]');
        if (!memberTrigger) return;
        event.stopPropagation();
        const ds = memberTrigger.dataset;
        openMemberDetailCard({
            showOverlay,
            classOfferingId,
            studentId: ds.collabMemberInfo,
            role: ds.role || 'student',
            name: ds.name || '同学',
            number: ds.number || '',
            className: ds.className || '',
            avatar: ds.avatar || '',
            isLeader: ds.leader === '1',
            trigger: memberTrigger,
            onMention: form ? (targetName) => insertAtCaret(`@${targetName} `) : null,
        });
    });

    if (form && textInput) {
        listen(overlay.querySelector('[data-gc-reply-cancel]'), 'click', () => setReply(null));
        listen(emojiBtn, 'click', () => setEmojiOpen(Boolean(emojiPopover?.hidden)));
        listen(overlay.querySelector('[data-group-chat-image]'), 'click', () => imageInput?.click());
        listen(overlay.querySelector('[data-group-chat-file]'), 'click', () => fileInput?.click());
        listen(overlay.querySelector('[data-group-chat-mention]'), 'click', () => {
            const before = textInput.value.slice(0, textInput.selectionStart ?? textInput.value.length);
            insertAtCaret(before && !/[\s\u3000]$/.test(before) ? ' @' : '@');
            renderMentions();
        });

        listen(imageInput, 'change', () => {
            const files = Array.from(imageInput.files || []);
            imageInput.value = '';
            enqueueFiles(files);
        });
        listen(fileInput, 'change', () => {
            const files = Array.from(fileInput.files || []);
            fileInput.value = '';
            enqueueFiles(files);
        });

        // Emoji popover clicks & tab switches
        listen(emojiPopover, 'click', (event) => {
            const tabBtn = event.target.closest('[data-gc-emoji-tab]');
            if (tabBtn) {
                const targetTab = tabBtn.dataset.gcEmojiTab;
                emojiPopover.querySelectorAll('[data-gc-emoji-tab]').forEach((b) => {
                    const active = b.dataset.gcEmojiTab === targetTab;
                    b.classList.toggle('is-active', active);
                    b.setAttribute('aria-selected', String(active));
                });
                emojiPopover.querySelectorAll('[data-gc-emoji-pane]').forEach((pane) => {
                    pane.hidden = pane.dataset.gcEmojiPane !== targetTab;
                });
                if (stickerUploadBtn) stickerUploadBtn.hidden = targetTab !== 'stickers';
                return;
            }
            if (event.target.closest('[data-gc-sticker-upload-btn]')) {
                stickerInput?.click();
                return;
            }
            const charBtn = event.target.closest('[data-gc-emoji-char]');
            if (charBtn) {
                insertAtCaret(charBtn.dataset.gcEmojiChar || '');
                return;
            }
            const stickerBtn = event.target.closest('[data-gc-sticker-id]');
            if (stickerBtn) {
                setEmojiOpen(false);
                void sendSticker(stickerBtn.dataset.gcStickerId);
            }
        });

        listen(stickerInput, 'change', async () => {
            const file = stickerInput.files?.[0];
            stickerInput.value = '';
            if (!file) return;
            const fd = new FormData();
            fd.append('file', file);
            try {
                const res = await apiFetch(`/api/classrooms/${classOfferingId}/custom-emojis`, {
                    method: 'POST',
                    body: fd,
                    silent: true,
                });
                notify(res?.message || '表情包已添加', 'success');
                await loadCustomStickers();
            } catch (error) {
                notify(error?.message || '添加表情包失败', 'danger');
            }
        });

        // Close emoji popover on outside click
        listen(overlay, 'pointerdown', (event) => {
            if (emojiPopover && !emojiPopover.hidden
                && !emojiPopover.contains(event.target)
                && !emojiBtn?.contains(event.target)) {
                setEmojiOpen(false);
            }
        });

        // Intercept Escape for popovers (mentions / emoji / search) before LQ.layer closes the modal
        listen(overlay, 'keydown', (event) => {
            if (event.key !== 'Escape') return;
            if (mentionPopup && !mentionPopup.hidden) {
                event.preventDefault();
                event.stopPropagation();
                closeMentions();
                return;
            }
            if (emojiPopover && !emojiPopover.hidden) {
                event.preventDefault();
                event.stopPropagation();
                setEmojiOpen(false);
                emojiBtn?.focus();
            }
        }, true);

        // Textarea input, IME & keyboard handling
        listen(textInput, 'compositionstart', () => { composing = true; closeMentions(); });
        listen(textInput, 'compositionend', () => {
            composing = false;
            committed = true;
            window.queueMicrotask(() => { committed = false; });
            renderMentions();
            syncComposerState();
        });
        listen(textInput, 'input', () => {
            if (!composing) renderMentions();
            syncComposerState();
        });
        listen(textInput, 'keydown', (event) => {
            if (mentionPopup && !mentionPopup.hidden && mentionItems.length) {
                if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                    event.preventDefault();
                    mentionIndex = (mentionIndex + (event.key === 'ArrowDown' ? 1 : -1) + mentionItems.length) % mentionItems.length;
                    renderMentions();
                    return;
                }
                if (event.key === 'Enter' || event.key === 'Tab') {
                    event.preventDefault();
                    applyMention(mentionItems[mentionIndex].label);
                    return;
                }
            }
            if (event.defaultPrevented || event.key !== 'Enter' || event.shiftKey || event.ctrlKey || event.metaKey || event.altKey || event.repeat || event.isComposing || event.keyCode === 229 || composing || committed) {
                return;
            }
            event.preventDefault();
            if (!sendBtn?.disabled) form.requestSubmit(sendBtn);
        });

        listen(mentionPopup, 'click', (event) => {
            const pick = event.target.closest('[data-gc-mention-pick]');
            if (pick) applyMention(pick.dataset.gcMentionPick);
        });

        // Pending mixed-media staging interactions (preview in lightbox, retry, remove, clear all)
        listen(pendingBox, 'click', (event) => {
            const removeBtn = event.target.closest('[data-group-chat-pending-remove]');
            if (removeBtn) {
                const idx = Number(removeBtn.dataset.groupChatPendingRemove);
                const [removed] = pending.splice(idx, 1);
                revokeLocalUrl(removed);
                renderPending();
                return;
            }
            const clearBtn = event.target.closest('[data-gc-pending-clear]');
            if (clearBtn) {
                pending.forEach(revokeLocalUrl);
                pending = [];
                renderPending();
                return;
            }
            const retryBtn = event.target.closest('[data-gc-pending-retry]');
            if (retryBtn) {
                const entry = pending[Number(retryBtn.dataset.gcPendingRetry)];
                if (entry) void uploadSingleEntry(entry);
                return;
            }
            const previewBtn = event.target.closest('[data-gc-pending-preview]');
            if (previewBtn) {
                const idx = Number(previewBtn.dataset.gcPendingPreview);
                const entry = pending[idx];
                if (!entry) return;
                if (entry.status === 'error') {
                    void uploadSingleEntry(entry);
                    return;
                }
                const imageEntries = pending.filter((p) => p.kind === 'image' && (p.localUrl || p.url));
                const targetIdx = Math.max(0, imageEntries.indexOf(entry));
                openImageLightbox({
                    items: imageEntries.map((p) => ({
                        src: p.localUrl || p.url,
                        originalSrc: p.url || p.localUrl,
                        title: p.name || '待发送图片',
                    })),
                    index: targetIdx,
                    groupLabel: '待发送图片预览',
                });
            }
        });

        // Dialog-wide Ctrl+V paste (supports text, images, files, and mixed text+image clipboard!)
        // Scoped to when this chat overlay is the topmost active layer so pressing Ctrl+V anywhere
        // inside the dialog (even after clicking messages or empty space) pastes cleanly into the composer.
        listen(document, 'paste', (event) => {
            const topLayer = getLayerSystem(document).top();
            if (!overlay.isConnected || (topLayer && topLayer.root !== overlay)) return;
            const target = event.target;
            // Don't hijack paste inside unrelated inputs (e.g. goal textarea or search bar)
            if (target instanceof HTMLElement
                && target !== textInput
                && target.closest('input, textarea, [contenteditable="true"]')) {
                return;
            }
            // If focus is somehow outside this overlay on a specific interactive element elsewhere, skip
            if (target instanceof HTMLElement
                && target !== document.body
                && target !== document.documentElement
                && !overlay.contains(target)) {
                return;
            }
            const clipboard = event.clipboardData;
            if (!clipboard) return;
            const pastedFiles = extractClipboardFiles(clipboard);
            const pastedText = clipboard.getData('text/plain') || '';

            if (pastedFiles.length) {
                event.preventDefault();
                enqueueFiles(pastedFiles);
                if (pastedText) {
                    insertAtCaret(pastedText);
                } else {
                    textInput.focus();
                }
                return;
            }
            // Text-only paste when focus is elsewhere inside the dialog -> redirect into composer
            if (pastedText && target !== textInput) {
                event.preventDefault();
                insertAtCaret(pastedText);
            }
        });

        // Drag and drop files anywhere onto the chat pane
        if (dropZone) {
            const isFileDrag = (event) => Array.from(event.dataTransfer?.types || []).includes('Files');
            listen(dropZone, 'dragover', (event) => {
                if (!isFileDrag(event)) return;
                event.preventDefault();
                dropZone.classList.add('is-dragover');
            });
            listen(dropZone, 'dragleave', (event) => {
                if (!dropZone.contains(event.relatedTarget)) dropZone.classList.remove('is-dragover');
            });
            listen(dropZone, 'drop', (event) => {
                if (!isFileDrag(event)) return;
                event.preventDefault();
                dropZone.classList.remove('is-dragover');
                enqueueFiles(Array.from(event.dataTransfer?.files || []));
            });
        }

        // Submit message
        listen(form, 'submit', async (event) => {
            event.preventDefault();
            if (sending) return;
            if (pending.some((item) => item.status === 'uploading')) {
                notify('附件正在上传，请稍候', 'info');
                return;
            }
            const text = String(textInput.value || '').trim();
            const ready = pending.filter((item) => item.status === 'ready' && item.id);
            if (!text && !ready.length) return;

            const attachmentIds = ready.map((item) => item.id);
            const snapshotPending = pending.slice();
            const snapshotReply = replyTo;
            sending = true;
            textInput.value = '';
            pending = pending.filter((item) => item.status === 'error');
            setReply(null);
            closeMentions();
            setEmojiOpen(false);
            renderPending();
            syncComposerState();
            try {
                const body = { content: text, attachment_ids: attachmentIds };
                if (snapshotReply?.id) body.reply_to_id = Number(snapshotReply.id);
                const data = await apiFetch(`/api/collaboration/groups/${groupId}/chat`, {
                    method: 'POST',
                    body,
                    silent: true,
                });
                snapshotPending.forEach((item) => { if (item.status === 'ready') revokeLocalUrl(item); });
                mergeMessages([data.message], { forceScroll: true });
                groupDrafts.delete(String(groupId));
            } catch (error) {
                pending = snapshotPending;
                if (!textInput.value) textInput.value = text;
                if (snapshotReply) setReply(snapshotReply);
                renderPending();
                notify(error?.message || '发送失败', 'danger');
            } finally {
                sending = false;
                syncComposerState();
                textInput.focus();
            }
        });
    }

    // Immediate refresh when user switches back to tab
    listen(document, 'visibilitychange', () => {
        if (!document.hidden && !pollInFlight && !chatLifetime.signal.aborted) {
            window.clearTimeout(pollTimer);
            void poll();
        }
    });

    // Initial UI sync & start polling
    if (replyTo) setReply(replyTo);
    renderPending();
    syncComposerState();
    void poll();

    return () => {
        persistDraft();
        chatLifetime.abort();
        window.clearTimeout(pollTimer);
        listeners.reverse().forEach((fn) => fn());
        pending.forEach(revokeLocalUrl);
    };
}
