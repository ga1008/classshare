import { apiFetch } from './api.js';
const intents = new Map();
export const comparisonBase = offering => `/api/classrooms/${offering}/login-attendance/comparison`;
export function comparisonRequest(url, options = {}, timeout = 25000) {
    const deadline = AbortSignal.timeout(timeout);
    const signal = options.signal ? AbortSignal.any([options.signal, deadline]) : deadline;
    return apiFetch(url, { silent: true, ...options, signal });
}
function wait(ms, signal) {
    return new Promise((resolve, reject) => {
        signal?.throwIfAborted();
        const abort = () => { clearTimeout(timer); reject(signal.reason); };
        const timer = setTimeout(() => { signal?.removeEventListener('abort', abort); resolve(); }, ms);
        signal?.addEventListener('abort', abort, { once: true });
    });
}
// Keep an ambiguous POST receipt for the same intent. Retrying the poll or re-opening
// the sheet must never dispatch a second write after a transport failure.
export async function runComparisonAction({ classOfferingId, action, sessionId, studentId, location, signal, onProgress, existingJob }) {
    const url = comparisonBase(classOfferingId) + '/jobs';
    const key = [classOfferingId, action, sessionId || '', studentId || ''].join('/');
    let intent = intents.get(key);
    if (!intent) {
        intent = { payload: { action, idempotency_key: crypto.randomUUID(),
                ...(sessionId ? { session_id: Number(sessionId) } : {}),
                ...(studentId ? { student_id: Number(studentId) } : {}), ...(location ? { location } : {}) } };
        intents.set(key, intent);
    }
    try {
        let job = existingJob || (intent.id ? await comparisonRequest(url + '/' + encodeURIComponent(intent.id), { signal })
            : await comparisonRequest(url, { method: 'POST', signal, body: intent.payload }));
        for (;;) {
            signal?.throwIfAborted();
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
