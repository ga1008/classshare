import { reportAuthFailure } from './auth.js';

export class APIError extends Error {
    constructor(message, status, data, options = {}) {
        super(message);
        const structured = extractStructuredError(data);
        this.name = 'APIError';
        this.status = status;
        this.data = data;
        this.code = options.code || structured.code || null;
        this.details = options.details || structured.details || null;
        this.requestId = options.requestId || structured.requestId || null;
        this.redirectTo = options.redirectTo || null;
        this.suppressToast = Boolean(options.suppressToast);
        this.retryAfterSeconds = options.retryAfterSeconds ?? null;
    }
}

function normalizeErrorMessage(rawMessage) {
    if (rawMessage == null) return '未知错误';

    const message = String(rawMessage)
        .replace(/\s+/g, ' ')
        .trim();

    if (!message) return '未知错误';

    if (/traceback|sqlite3\.|syntaxerror|valueerror|typeerror|keyerror|exception:/i.test(message)) {
        return '服务端处理失败，请稍后重试或联系管理员。';
    }

    return message.length > 220 ? `${message.slice(0, 220)}...` : message;
}

function extractStructuredDetailMessage(detail) {
    if (!detail || typeof detail !== 'object') return null;
    const candidates = [
        detail.message,
        detail.error,
        detail.reason,
        detail.detail,
    ];
    for (const candidate of candidates) {
        if (typeof candidate === 'string' && candidate.trim()) {
            return candidate;
        }
    }
    if (Array.isArray(detail.dropped_files) && detail.dropped_files.length > 0) {
        const messages = detail.dropped_files
            .map((item) => item && typeof item.message === 'string' ? item.message.trim() : '')
            .filter(Boolean);
        if (messages.length > 0) {
            const preview = messages.slice(0, 3).join('；');
            const remaining = messages.length - 3;
            return remaining > 0 ? `${preview}；还有 ${remaining} 个文件也不符合要求。` : preview;
        }
    }
    return null;
}

function extractStructuredError(data) {
    if (!data || typeof data !== 'object') {
        return {};
    }
    const error = data.error && typeof data.error === 'object' ? data.error : null;
    return {
        code: typeof error?.code === 'string'
            ? error.code
            : (typeof data.code === 'string' ? data.code : null),
        message: typeof error?.message === 'string' ? error.message : null,
        details: error?.details && typeof error.details === 'object' ? error.details : null,
        requestId: typeof error?.request_id === 'string' ? error.request_id : null,
    };
}

async function parseResponseData(response) {
    const contentType = response.headers.get('content-type') || '';
    if (contentType.includes('application/json')) {
        return await response.json();
    }
    return await response.text();
}

function extractErrorMessage(response, data) {
    const structured = extractStructuredError(data);
    if (structured.message) {
        return normalizeErrorMessage(structured.message);
    }

    if (data && typeof data === 'object' && data.detail) {
        const structuredMessage = extractStructuredDetailMessage(data.detail);
        if (structuredMessage) {
            return normalizeErrorMessage(structuredMessage);
        }
        return normalizeErrorMessage(
            typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)
        );
    }

    if (typeof data === 'string' && data.length > 0) {
        const trimmed = data.trim();
        const looksLikeHtml = /<!doctype html>|<html[\s>]/i.test(trimmed);
        if (looksLikeHtml) {
            const titleMatch = trimmed.match(/<title[^>]*>(.*?)<\/title>/i);
            return titleMatch
                ? normalizeErrorMessage(`服务异常：${titleMatch[1].trim()}`)
                : '服务异常，请稍后重试';
        }
        return normalizeErrorMessage(trimmed);
    }

    if (response.statusText) {
        return normalizeErrorMessage(response.statusText);
    }

    return '未知错误发生';
}

export async function handleAuthFailureResponse(response, preloadedData = undefined) {
    if (response.status === 401) clearConditionalCache();
    const data = preloadedData === undefined ? await parseResponseData(response) : preloadedData;
    if (await reportAuthFailure(response, data)) {
        throw new APIError('登录状态已失效，请重新登录后重试。', response.status, data, {
            redirectTo: data.redirect_to || data.error?.details?.redirect_to,
            suppressToast: true,
        });
    }

    return data;
}

export function createClientId() {
    if (typeof globalThis.crypto?.randomUUID === 'function') {
        return globalThis.crypto.randomUUID();
    }
    if (typeof globalThis.crypto?.getRandomValues === 'function') {
        const bytes = new Uint8Array(16);
        globalThis.crypto.getRandomValues(bytes);
        bytes[6] = (bytes[6] & 0x0f) | 0x40;
        bytes[8] = (bytes[8] & 0x3f) | 0x80;
        const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
        return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
    }
    return `id-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}-${Math.random().toString(36).slice(2, 10)}`;
}

function createAbortTimeoutError() {
    if (typeof DOMException === 'function') {
        return new DOMException('The operation timed out.', 'TimeoutError');
    }
    const error = new Error('The operation timed out.');
    error.name = 'TimeoutError';
    return error;
}

function createAbortError() {
    if (typeof DOMException === 'function') {
        return new DOMException('The operation was aborted.', 'AbortError');
    }
    const error = new Error('The operation was aborted.');
    error.name = 'AbortError';
    return error;
}

export function throwIfAborted(signal) {
    if (!signal?.aborted) return;
    if (typeof signal.throwIfAborted === 'function') {
        signal.throwIfAborted();
        return;
    }
    throw signal.reason !== undefined ? signal.reason : createAbortError();
}

export function createRequestAbort({ signal: parentSignal = null, timeoutMs = null } = {}) {
    const hasTimeout = Number.isFinite(timeoutMs) && timeoutMs >= 0;
    const hasNativeTimeout = typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function';
    const hasNativeAny = typeof AbortSignal !== 'undefined' && typeof AbortSignal.any === 'function';

    if (!parentSignal && !hasTimeout) {
        return { signal: undefined, cleanup() {} };
    }
    if (!hasTimeout) {
        return { signal: parentSignal, cleanup() {} };
    }
    if (!parentSignal && hasNativeTimeout) {
        return { signal: AbortSignal.timeout(timeoutMs), cleanup() {} };
    }
    if (parentSignal && hasNativeTimeout && hasNativeAny) {
        return { signal: AbortSignal.any([parentSignal, AbortSignal.timeout(timeoutMs)]), cleanup() {} };
    }
    if (typeof AbortController !== 'function') {
        return { signal: parentSignal || undefined, cleanup() {} };
    }

    const controller = new AbortController();
    let timer = null;
    let cleaned = false;

    const abortWith = reason => {
        if (controller.signal.aborted) return;
        try {
            controller.abort(reason);
        } catch {
            controller.abort();
        }
        cleanup();
    };

    const onParentAbort = () => {
        abortWith(parentSignal?.reason !== undefined ? parentSignal.reason : createAbortError());
    };

    function cleanup() {
        if (cleaned) return;
        cleaned = true;
        if (timer !== null) {
            clearTimeout(timer);
            timer = null;
        }
        parentSignal?.removeEventListener('abort', onParentAbort);
    }

    if (parentSignal?.aborted) {
        onParentAbort();
        return { signal: controller.signal, cleanup };
    }

    parentSignal?.addEventListener('abort', onParentAbort, { once: true });
    timer = setTimeout(() => {
        timer = null;
        abortWith(createAbortTimeoutError());
    }, timeoutMs);

    return { signal: controller.signal, cleanup };
}

const CONDITIONAL_CACHE_MAX_ENTRIES = 24;
const conditionalCache = new Map();
let conditionalEpoch = 0;

function cloneCachedData(value) {
    if (value === null || typeof value !== 'object') {
        return value;
    }
    if (typeof globalThis.structuredClone === 'function') {
        return globalThis.structuredClone(value);
    }
    return JSON.parse(JSON.stringify(value));
}

function getConditionalCacheEntry(key) {
    if (!conditionalCache.has(key)) {
        return null;
    }
    const entry = conditionalCache.get(key);
    conditionalCache.delete(key);
    conditionalCache.set(key, entry);
    return entry;
}

function setConditionalCacheEntry(key, entry) {
    if (conditionalCache.has(key)) {
        conditionalCache.delete(key);
    } else if (conditionalCache.size >= CONDITIONAL_CACHE_MAX_ENTRIES) {
        const oldestKey = conditionalCache.keys().next().value;
        if (oldestKey !== undefined) {
            conditionalCache.delete(oldestKey);
        }
    }
    conditionalCache.set(key, entry);
}

function stripHeaderCaseInsensitive(headers, name) {
    const target = name.toLowerCase();
    const cleaned = {};
    for (const [key, value] of Object.entries(headers || {})) {
        if (key.toLowerCase() !== target) {
            cleaned[key] = value;
        }
    }
    return cleaned;
}

export function clearConditionalCache() {
    conditionalEpoch++;
    conditionalCache.clear();
}

export async function apiFetch(endpoint, options = {}) {
    const {
        timeoutMs = null,
        signal: inputSignal = null,
        conditional = false,
        ...fetchOptions
    } = options;
    const defaultHeaders = {
        Accept: 'application/json'
    };

    let body = fetchOptions.body;
    if (body && !(body instanceof FormData) && typeof body === 'object') {
        body = JSON.stringify(body);
        defaultHeaders['Content-Type'] = 'application/json';
    }

    const method = String(fetchOptions.method || 'GET').toUpperCase();
    const useConditional = Boolean(conditional) && method === 'GET';
    const cacheKey = String(endpoint);
    const requestEpoch = conditionalEpoch;
    const mergedHeaders = {
        ...defaultHeaders,
        ...(fetchOptions.headers instanceof Headers || Array.isArray(fetchOptions.headers)
            ? Object.fromEntries(new Headers(fetchOptions.headers)) : fetchOptions.headers)
    };

    let cachedEntry = null;
    if (useConditional) {
        cachedEntry = getConditionalCacheEntry(cacheKey);
        const callerValidatorKey = Object.keys(mergedHeaders).find(
            (key) => key.toLowerCase() === 'if-none-match'
        );
        if (callerValidatorKey && mergedHeaders[callerValidatorKey] !== cachedEntry?.etag) {
            cachedEntry = null;
        }
        if (cachedEntry && !callerValidatorKey) {
            mergedHeaders['If-None-Match'] = cachedEntry.etag;
        }
    }

    const requestAbort = createRequestAbort({ signal: inputSignal, timeoutMs });
    const requestConfig = {
        ...fetchOptions,
        ...(useConditional ? { cache: fetchOptions.cache ?? 'no-store' } : {}),
        ...(body !== undefined ? { body } : {}),
        ...(requestAbort.signal ? { signal: requestAbort.signal } : {}),
        headers: mergedHeaders
    };

    try {
        let response = await fetch(endpoint, requestConfig);
        if (useConditional && response.status === 304) {
            const validatedTag = response.headers?.get?.('etag');
            if (requestEpoch === conditionalEpoch && cachedEntry && (!validatedTag || validatedTag === cachedEntry.etag)) {
                // A simultaneous 200 may already have installed a newer representation.
                return cloneCachedData(cachedEntry.data);
            }
            const retryConfig = {
                ...requestConfig,
                headers: stripHeaderCaseInsensitive(mergedHeaders, 'if-none-match'),
            };
            response = await fetch(endpoint, retryConfig);
        }

        if (!response.ok) {
            if (useConditional) {
                conditionalCache.delete(cacheKey);
            }
            const data = await handleAuthFailureResponse(response);
            const errorMessage = extractErrorMessage(response, data);
            const retryAfter = response.headers.get('retry-after');
            throw new APIError(errorMessage, response.status, data, {
                retryAfterSeconds: retryAfter !== null && /^\d+$/.test(retryAfter) ? Number(retryAfter) : null,
            });
        }

        const data = await parseResponseData(response);
        if (useConditional && requestEpoch === conditionalEpoch) {
            const etag = response.headers?.get?.('etag');
            if (etag) {
                setConditionalCacheEntry(cacheKey, {
                    etag,
                    data: cloneCachedData(data),
                });
            } else {
                conditionalCache.delete(cacheKey);
            }
        }

        return data;
    } catch (error) {
        if (error instanceof APIError) {
            console.error(`[API Error ${error.status}] ${endpoint}:`, error.message);
            if (window.UI && window.UI.showToast && !options.silent && !error.suppressToast) {
                window.UI.showToast(`操作失败：${normalizeErrorMessage(error.message)}`, 'error');
            }
            throw error;
        }

        console.error(`[Network Error] ${endpoint}:`, error);
        if (window.UI && window.UI.showToast && !options.silent) {
            window.UI.showToast('网络连接异常，请检查您的网络设置。', 'error');
        }
        throw new Error('网络请求失败');
    } finally {
        requestAbort.cleanup();
    }
}

export const API = {
    get: (url, options = {}) => apiFetch(url, { ...options, method: 'GET' }),
    post: (url, data, options = {}) => apiFetch(url, { ...options, method: 'POST', body: data }),
    put: (url, data, options = {}) => apiFetch(url, { ...options, method: 'PUT', body: data }),
    delete: (url, options = {}) => apiFetch(url, { ...options, method: 'DELETE' })
};

window.API = API;
window.apiFetch = apiFetch;
window.apiRequest = apiFetch;
window.APIError = APIError;
window.handleAuthFailureResponse = handleAuthFailureResponse;
window.createRequestAbort = createRequestAbort;
window.throwIfAborted = throwIfAborted;
window.createClientId = createClientId;
