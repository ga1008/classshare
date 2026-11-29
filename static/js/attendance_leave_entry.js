for (const trigger of document.querySelectorAll('[data-attendance-leave]')) {
    trigger.addEventListener('click', async () => {
        if (trigger.disabled) return;
        trigger.disabled = true;
        try {
            const { openAttendanceLeave } = await import('./attendance_leave.js');
            if (trigger.isConnected) openAttendanceLeave(trigger);
        } catch {
            const message = '请假窗口加载失败，请刷新页面后重试。';
            if (window.UI?.showToast) window.UI.showToast(message, 'error');
            else window.alert(message);
        } finally {
            trigger.disabled = false;
        }
    });
}
