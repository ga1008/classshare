import { test, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import fs from 'node:fs';
import path from 'node:path';
import { loginStudent, loginTeacher, readFixture } from '../fixtures/p03';

const EVIDENCE_DIR = process.env.BELL_EVIDENCE_DIR
  ? path.resolve(process.env.BELL_EVIDENCE_DIR)
  : path.resolve('.codex-temp/evidence/bell-messages-2026-12-08');

async function shot(page: Page, name: string, fullPage = false) {
  fs.mkdirSync(EVIDENCE_DIR, { recursive: true });
  await page.screenshot({ path: path.join(EVIDENCE_DIR, name), fullPage });
}

test.describe('Refactored Messages Page & Global Floating Morphing Bell (Real Synthetic Runtime)', () => {
  test.beforeEach(async ({ page, baseURL }) => {
    const fixture = readFixture();
    const health = await (await page.request.get('/api/internal/health')).json();
    expect(health.database_path).toBe(fixture.databasePath);
    await page.route('**/*', (route) => {
      const url = new URL(route.request().url());
      if (url.origin !== baseURL && !['data:', 'blob:'].includes(url.protocol)) {
        return route.abort();
      }
      return route.continue();
    });
  });

  test('floating bell interactive dropdown, direct click-to-jump + auto-read, important pulse vs normal shake, and continuous stream window', async ({ page }) => {
    const errors: string[] = [];
    page.on('pageerror', (err) => errors.push(err.message));
    const fixture = readFixture();

    await loginTeacher(page, fixture);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto('/dashboard');

    const shell = page.locator('#lq-floating-bell-shell');
    const trigger = shell.locator('[data-message-center-bell]');
    const badge = shell.locator('[data-message-center-bell-count]');
    const panel = shell.locator('[data-bell-panel]');

    // Wait for initial bell summary poll to hydrate unread badge.
    await expect(badge).toBeVisible();
    const initialBadge = await badge.textContent();
    expect(Number(initialBadge?.replace('+', '') || '0')).toBeGreaterThan(0);

    // Screenshot idle circular floating bell on dashboard.
    await shot(page, 'bell-idle-dashboard.png');

    // Click bell -> morphs into dropdown displaying at most 5 unread items + split pills.
    await trigger.click();
    await expect(shell).toHaveAttribute('data-bell-state', 'dropdown');
    await expect(panel).toBeVisible();
    await expect(shell.locator('[data-bell-item-id]')).toHaveCount(5);
    await expect(shell.locator('[data-bell-notif-count]')).not.toHaveText('0');
    await expect(shell.locator('[data-bell-private-count]')).not.toHaveText('0');
    await expect(shell.locator('[data-bell-detail-link]')).toContainText('查看全部详情');
    await shot(page, 'bell-dropdown-desktop-light.png');

    // Dark theme dropdown screenshot.
    await page.evaluate(() => { document.documentElement.dataset.appearance = 'dark'; });
    await page.waitForTimeout(150);
    await shot(page, 'bell-dropdown-desktop-dark.png');
    await page.evaluate(() => { document.documentElement.dataset.appearance = 'light'; });

    // Close via Escape -> collapses back to idle circle.
    await page.keyboard.press('Escape');
    await expect(shell).toHaveAttribute('data-bell-state', 'idle');

    // Important notification arrival -> 3-beat pulse-shake with border color -> morphs into 5s popup.
    await page.evaluate(() => {
      window.dispatchEvent(new CustomEvent('message-center:bell-push', {
        detail: {
          notifications: [{
            id: 90001,
            category: 'assignment',
            category_label: '紧急通知',
            severity: 'important',
            title: '期末考试安排更新',
            body_preview: '请核对本周五上午 09:00 监考考场与试卷袋领取时间。',
            actor_display_name: '教务系统',
            open_url: '/dashboard',
            link_url: '/dashboard',
            created_at: new Date().toISOString(),
          }],
        },
      }));
    });
    await expect(shell).toHaveAttribute('data-bell-state', 'pulsing-important');
    await expect(shell).toHaveAttribute('data-bell-importance', 'important');
    await shot(page, 'bell-important-pulse.png');

    // Transitions into popup window showing the important notification.
    await expect(shell).toHaveAttribute('data-bell-state', 'popup', { timeout: 3000 });
    await expect(panel).toBeVisible();
    await expect(shell.locator('[data-bell-panel-title]')).toHaveText('重要消息提醒');
    await expect(shell.locator('[data-bell-item-id="90001"]')).toBeVisible();

    // While popup is open, send 5 simultaneous messages + another continuous one -> max 5, newest at top, stays open!
    await page.evaluate(() => {
      window.dispatchEvent(new CustomEvent('message-center:bell-push', {
        detail: {
          notifications: [90002, 90003, 90004, 90005, 90006].map((id) => ({
            id,
            category: id === 90006 ? 'private_message' : 'submission',
            category_label: id === 90006 ? '私信' : '提交动态',
            severity: 'normal',
            title: id === 90006 ? '张三发来私信' : `学生提交作业 #${id}`,
            body_preview: id === 90006 ? '老师，第 3 题的思路能麻烦看一下吗？' : `提交动态摘要 #${id}`,
            actor_display_name: '张三',
            open_url: '/dashboard',
            link_url: '/dashboard',
            created_at: new Date().toISOString(),
          })),
        },
      }));
    });
    await expect(shell).toHaveAttribute('data-bell-state', 'popup');
    const burstIds = await shell.locator('[data-bell-item-id]').evaluateAll((els) =>
      els.map((el) => Number((el as HTMLElement).dataset.bellItemId)),
    );
    expect(burstIds).toEqual([90006, 90005, 90004, 90003, 90002]);
    await shot(page, 'bell-popup-multi-5.png');

    // Wait 2.5s and push one more -> MUST stay open, prepend #90007 on top, push #90002 down.
    await page.waitForTimeout(2500);
    await expect(shell).toHaveAttribute('data-bell-state', 'popup');
    await page.evaluate(() => {
      window.dispatchEvent(new CustomEvent('message-center:bell-push', {
        detail: {
          notifications: [{
            id: 90007,
            category: 'ai_feedback',
            category_label: 'AI 反馈',
            severity: 'normal',
            title: 'AI 批改已完成',
            body_preview: '计算机网络原理 · 本次作业全部 38 份已批改完成。',
            actor_display_name: 'AI 助教',
            open_url: '/dashboard',
            link_url: '/dashboard',
            created_at: new Date().toISOString(),
          }],
        },
      }));
    });
    const streamIds = await shell.locator('[data-bell-item-id]').evaluateAll((els) =>
      els.map((el) => Number((el as HTMLElement).dataset.bellItemId)),
    );
    expect(streamIds).toEqual([90007, 90006, 90005, 90004, 90003]);

    // Mobile 390px popup screenshot & viewport fit check.
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(150);
    const panelBox = await panel.boundingBox();
    expect(panelBox).not.toBeNull();
    expect(panelBox!.x).toBeGreaterThanOrEqual(0);
    expect(panelBox!.x + panelBox!.width).toBeLessThanOrEqual(391);
    await shot(page, 'bell-popup-mobile-390.png');

    // After 5 seconds of no new messages, popup auto-collapses cleanly back to circular idle.
    await expect(shell).toHaveAttribute('data-bell-state', 'idle', { timeout: 6500 });

    // Click a real DB unread notification item in the dropdown -> direct jump to target classroom & auto-mark read!
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto('/dashboard');
    await expect(badge).toBeVisible();
    const beforeSummary = await (await page.request.get('/api/message-center/summary?recent_limit=5')).json();
    const targetNotif = beforeSummary.recent_unread.find((x: { category: string }) => x.category !== 'private_message')
      || beforeSummary.recent_unread[0];
    expect(targetNotif).toBeTruthy();
    const beforeUnread = beforeSummary.summary.all_unread_total;

    await trigger.click();
    await expect(shell).toHaveAttribute('data-bell-state', 'dropdown');
    const realItemLink = shell.locator(`[data-bell-item-id="${targetNotif.id}"]`);
    await expect(realItemLink).toBeVisible();
    await Promise.all([
      page.waitForURL(new RegExp(`/classroom/${fixture.classOfferingId}`), { timeout: 15_000 }),
      realItemLink.click(),
    ]);

    // Verify notification is now marked read in DB without visiting the inbox list.
    const afterSummary = await (await page.request.get('/api/message-center/summary?recent_limit=5')).json();
    expect(afterSummary.summary.all_unread_total).toBe(beforeUnread - 1);
    expect(afterSummary.recent_unread.some((x: { id: number }) => x.id === targetNotif.id)).toBe(false);

    expect(errors).toEqual([]);
  });

  test('floating bell visibility policy: visible everywhere except student exam/assignment/submission pages, zero FAB overlap', async ({ page }) => {
    const errors: string[] = [];
    page.on('pageerror', (err) => errors.push(err.message));
    const fixture = readFixture();

    // Teacher sees bell on dashboard, classroom, assignment, and manage pages; sits cleanly above AI FAB.
    await loginTeacher(page, fixture);
    await page.setViewportSize({ width: 1440, height: 900 });
    for (const url of ['/dashboard', `/classroom/${fixture.classOfferingId}`, `/assignment/${fixture.studentSubmissionAssignmentId}`]) {
      await page.goto(url);
      const bellTrigger = page.locator('#lq-floating-bell-shell [data-message-center-bell]');
      await expect(bellTrigger, `teacher bell visible on ${url}`).toBeVisible();
      const aiFab = page.locator('#ai-chat-fab');
      if (await aiFab.isVisible().catch(() => false)) {
        const bellBox = await bellTrigger.boundingBox();
        const aiBox = await aiFab.boundingBox();
        expect(bellBox).not.toBeNull();
        expect(aiBox).not.toBeNull();
        expect(bellBox!.y + bellBox!.height).toBeLessThanOrEqual(aiBox!.y + 1);
      }
    }

    // Student sees bell on dashboard, classroom, profile, blog — and NEVER on assignment/submission/exam pages.
    await page.context().clearCookies();
    await loginStudent(page, fixture);
    for (const url of ['/dashboard', `/classroom/${fixture.classOfferingId}`, '/profile?section=notifications', '/blog']) {
      await page.goto(url);
      await expect(page.locator('#lq-floating-bell-shell [data-message-center-bell]'), `student bell visible on ${url}`).toBeVisible();
    }
    for (const url of [`/assignment/${fixture.studentSubmissionAssignmentId}`, `/submission/${fixture.teacherReviewSubmissionId}`]) {
      await page.goto(url);
      await expect(page.locator('#lq-floating-bell-shell'), `student bell hidden on ${url}`).toHaveCount(0);
    }
    const examId = (fixture as any).examTakeAssignmentId || fixture.teacherReviewAssignmentId;
    if (examId) {
      await page.goto(`/exam/take/${examId}`);
      await expect(page.locator('#lq-floating-bell-shell'), 'student bell hidden on /exam/take').toHaveCount(0);
    }

    expect(errors).toEqual([]);
  });

  test('teacher messages page: clean layout, split unread & cross-alert, configurable pagination (default 20), private view, dark & mobile 390', async ({ page }) => {
    const errors: string[] = [];
    page.on('pageerror', (err) => errors.push(err.message));

    const fixture = readFixture();
    await loginTeacher(page, fixture);
    await page.setViewportSize({ width: 1440, height: 920 });
    await page.goto('/manage/me/notifications');

    const app = page.locator('[data-lq-messages]');
    await expect(app).toBeVisible();

    // Redundant profile completion hero card is removed on messages pages.
    await expect(page.locator('.lq-profile-head')).toHaveCount(0);
    await expect(page.locator('.profile-hero')).toHaveCount(0);

    // Unified header + split unread metrics + cross-section private unread alert.
    await expect(app.locator('h2')).toHaveText('通知与私信');
    await expect(app.locator('[data-workspace-switch="notifications"]')).toBeVisible();
    await expect(app.locator('[data-workspace-switch="private"]')).toBeVisible();
    await expect(app.locator('[data-metric-notification-unread]')).toBeVisible();
    await expect(app.locator('[data-metric-private-unread]')).toBeVisible();
    const privateUnreadCount = Number(await app.locator('[data-metric-private-unread]').textContent());
    expect(privateUnreadCount).toBeGreaterThanOrEqual(2);
    await expect(app.locator('[data-cross-unread-alert="private"]')).toBeVisible();

    // Pagination: default 20 per page over 26+ seeded notifications.
    const rows = app.locator('#message-center-feed .lq-row');
    await expect(rows).toHaveCount(20);
    const pageSizeInput = app.locator('#message-center-page-size');
    await expect(pageSizeInput).toHaveValue('20');
    await expect(app.locator('#message-center-pagination')).toBeVisible();
    await expect(app.locator('.lq-messages__pagination-summary')).toContainText('第 1–20 条');

    // Desktop light screenshot.
    await shot(page, 'teacher-notifications-desktop-light.png', true);

    // Accessibility check on messages workspace.
    const axe = await new AxeBuilder({ page })
      .include('#profile-message-center')
      .disableRules(['color-contrast'])
      .analyze();
    expect(axe.violations.filter((v) => ['critical', 'serious'].includes(v.impact || ''))).toEqual([]);

    // Navigate to page 2.
    const page2Resp = page.waitForResponse((r) =>
      r.url().includes('/api/message-center/items?') && new URL(r.url()).searchParams.get('page') === '2',
    );
    await app.locator('#message-center-pagination').getByRole('button', { name: '第 2 页' }).click();
    expect((await page2Resp).ok()).toBe(true);
    const page2Count = await rows.count();
    expect(page2Count).toBeGreaterThan(0);
    expect(page2Count).toBeLessThan(20);
    expect(page.url()).toContain('page=2');

    // Manually set custom page size = 8 -> resets to page 1, displays 8 rows, persists across reload.
    const customSizeResp = page.waitForResponse((r) =>
      r.url().includes('/api/message-center/items?') && new URL(r.url()).searchParams.get('page_size') === '8',
    );
    await pageSizeInput.fill('8');
    await pageSizeInput.press('Enter');
    expect((await customSizeResp).ok()).toBe(true);
    await expect(rows).toHaveCount(8);
    await expect(app.locator('.lq-messages__pagination-summary')).toContainText('第 1–8 条');

    await page.reload({ waitUntil: 'load' });
    await expect(app.locator('#message-center-page-size')).toHaveValue('8');
    await expect(app.locator('#message-center-feed .lq-row')).toHaveCount(8);

    // Restore preset 20 per page.
    const preset20Resp = page.waitForResponse((r) =>
      r.url().includes('/api/message-center/items?') && new URL(r.url()).searchParams.get('page_size') === '20',
    );
    await app.locator('[data-page-size-preset="20"]').click();
    expect((await preset20Resp).ok()).toBe(true);
    await expect(app.locator('#message-center-feed .lq-row')).toHaveCount(20);

    // Dark appearance screenshot.
    await page.evaluate(() => { document.documentElement.dataset.appearance = 'dark'; });
    await page.waitForTimeout(150);
    await shot(page, 'teacher-notifications-desktop-dark.png', true);
    await page.evaluate(() => { document.documentElement.dataset.appearance = 'light'; });

    // Mobile 390px: zero horizontal overflow.
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(150);
    const overflow = await app.evaluate((node) => ({
      scrollW: node.scrollWidth,
      clientW: node.clientWidth,
      docOverflow: document.documentElement.scrollWidth - window.innerWidth,
    }));
    expect(overflow.scrollW).toBeLessThanOrEqual(overflow.clientW + 2);
    expect(overflow.docOverflow).toBeLessThanOrEqual(2);
    await shot(page, 'teacher-notifications-mobile-390.png', true);

    // Switch to Private messages view at desktop width.
    await page.setViewportSize({ width: 1440, height: 920 });
    await app.locator('[data-workspace-switch="private"]').click();
    await expect(page.locator('[data-message-center-mode="private"]')).toBeVisible();
    await expect(page.locator('#message-center-private-panel')).toBeVisible();
    await expect(page.locator('[data-cross-unread-alert="notifications"]')).toBeVisible();
    await shot(page, 'teacher-private-desktop-light.png', true);

    expect(errors).toEqual([]);
  });
});
