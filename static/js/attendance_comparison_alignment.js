import { comparisonRequest } from './attendance_comparison_jobs.js';
import { openAlignmentOperation } from './attendance_alignment_operation.js';
import { openAttendanceAlignment } from './login_attendance_alignment.js';

export async function reviewComparisonAlignment({ offeringId, sessionId, trigger, parentLayer, signal, onMatched, onReviewed, onClose }) {
    const base = `/api/classrooms/${offeringId}/login-attendance/sessions/${sessionId}/external`;
    const post = (path, body) => comparisonRequest(base + path, { method:'POST', body, signal }, 100000);
    const task = openAlignmentOperation({title:'正在核对课次', trigger, parentLayer});
    try {
        const value = await post('/match', {});
        if (signal.aborted) { await task.close(); return; }
        if (value.binding?.state === 'matched' && !value.alignment?.needs_review) {
            onMatched?.(value);
            task.showResult({title:'课次已对齐',message:'本地课次与智慧课堂已对齐。',onDismiss:onReviewed});
            return;
        }
        await task.close();
        if (signal.aborted || !trigger.isConnected) return;
        return openAttendanceAlignment({value, trigger, parentLayer, onMatched, onClose:matched => { onClose?.(); if (matched) onReviewed?.(); },
            confirm:payload => post('/confirm', payload), realign:() => post('/match', {})});
    } catch (error) {
        if (signal.aborted) await task.close();
        else task.showResult({title:'核对暂未完成',message:error.message || '未能读取智慧课堂课次，请重试。',label:'返回',failed:true});
    }
}
