import { apiFetch, createClientId, throwIfAborted } from './api.js';
const intents = new Map();
export const comparisonBase = offering => `/api/classrooms/${offering}/login-attendance/comparison`;
export function comparisonRequest(url, options = {}, timeout = 25000) {
    return apiFetch(url, { silent: true, ...options, timeoutMs: timeout });
}
function wait(ms, signal) {
    return new Promise((resolve, reject) => {
        try {
            throwIfAborted(signal);
        } catch (error) {
            reject(error);
            return;
        }
        const abort = () => {
            clearTimeout(timer);
            try { throwIfAborted(signal); } catch (error) { reject(error); }
        };
        const timer = setTimeout(() => { signal?.removeEventListener('abort', abort); resolve(); }, ms);
        signal?.addEventListener('abort', abort, { once: true });
    });
}
function normalizeIds(values) {
    if (!Array.isArray(values) || !values.length) return null;
    const unique = [...new Set(values.map(Number).filter(v => Number.isSafeInteger(v) && v > 0))].sort((a, b) => a - b);
    return unique.length ? unique : null;
}
// Keep an ambiguous POST receipt for the same intent. Retrying the poll or re-opening
// the sheet must never dispatch a second write after a transport failure.
export async function runComparisonAction({ classOfferingId, action, sessionId, studentId, sessionIds, studentIds, location, signal, onProgress, existingJob }) {
    const url = comparisonBase(classOfferingId) + '/jobs';
    const scopedSessions = sessionId ? null : normalizeIds(sessionIds);
    const scopedStudents = studentId ? null : normalizeIds(studentIds);
    const key = [
        classOfferingId, action, sessionId || '', studentId || '',
        scopedSessions ? scopedSessions.join(',') : '',
        scopedStudents ? scopedStudents.join(',') : '',
    ].join('/');
    let intent = intents.get(key);
    if (!intent) {
        intent = { payload: { action, idempotency_key: createClientId(),
                ...(sessionId ? { session_id: Number(sessionId) } : {}),
                ...(studentId ? { student_id: Number(studentId) } : {}),
                ...(scopedSessions ? { session_ids: scopedSessions } : {}),
                ...(scopedStudents ? { student_ids: scopedStudents } : {}),
                ...(location ? { location } : {}) } };
        intents.set(key, intent);
    }
    try {
        let job = existingJob || (intent.id ? await comparisonRequest(url + '/' + encodeURIComponent(intent.id), { signal })
            : await comparisonRequest(url, { method: 'POST', signal, body: intent.payload }));
        for (;;) {
            throwIfAborted(signal);
            intent.id = job.job_id ?? job.id;
            onProgress?.(job);
            if (['completed', 'partial', 'failed'].includes(job.state)) {
                intents.delete(key);
                return job;
            }
            if (!intent.id || !['queued', 'running'].includes(job.state))
                throw new Error('无法读取同步任务进度，请重试。');
            await wait(document.hidden ? 5000 : 1200, signal);
            job = await comparisonRequest(url + '/' + encodeURIComponent(intent.id), { signal });
        }
    }
    catch (error) {
        if (error.status >= 400 && error.status < 500 && error.status !== 429)
            intents.delete(key);
        throw error;
    }
}
