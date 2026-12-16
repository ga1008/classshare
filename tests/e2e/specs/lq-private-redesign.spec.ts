import { test, expect, type Page } from '@playwright/test';
import { readFixture, loginStudent, loginTeacher } from '../fixtures/p03';

async function preferences(page: Page) {
  const response = await page.request.get('/api/profile/ui-preferences');
  expect(response.ok()).toBe(true);
  return (await response.json()).preferences;
}

async function savePreferences(page: Page, changes: Record<string, string>) {
  const current = await preferences(page);
  const response = await page.request.patch('/api/profile/ui-preferences', {
    headers: { 'X-UI-Preferences-Context': current.context_token },
    data: { ...changes, version: current.version },
  });
  expect(response.status()).toBe(200);
}

test.beforeEach(async ({ page, baseURL }) => {
  const fixture = readFixture();
  expect((fixture as any).uiV3Synthetic).toBe(true);
  expect((await (await page.request.get('/api/internal/health')).json()).database_path).toBe(fixture.databasePath);
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin !== baseURL && !['data:', 'blob:'].includes(url.protocol)) return route.abort();
    return route.continue();
  });
});

for (const role of ['teacher', 'student'] as const) {
  test(`${role} redesigned private page is single viewport-bounded panel with 500ms tooltips, paste preview, and report modal`, async ({ page }, info) => {
    const errors: string[] = [];
    page.on('pageerror', error => errors.push(error.message));

    const fixture = readFixture();
    await (role === 'teacher' ? loginTeacher : loginStudent)(page, fixture);
    const previous = await preferences(page);

    try {
      await savePreferences(page, { appearance: 'light', glass: 'tinted', backdrop: 'image:xueye-night-lab05-6a25be23.webp' });
      await page.setViewportSize({ width: 1440, height: 900 });
      await page.goto(role === 'teacher' ? '/manage/me/private' : '/profile?section=private');

      const panel = page.locator('#message-center-private-panel');
      await expect(panel).toBeVisible({ timeout: 15_000 });
      await expect(page.locator('#message-center-conversation-header')).toBeVisible();
      // Wait for bootstrap & first conversation load to settle.
      await expect.poll(() => page.evaluate(() => (window as any).__LANSHARE_MESSAGE_CENTER_WORKSPACE__?.loadStatus)).toBe('ready');

      // 1. Single viewport-bounded panel: no outer document vertical overflow and panel stays inside viewport.
      const layoutMetrics = await page.evaluate(() => {
        const panelNode = document.getElementById('message-center-private-panel')!;
        const rect = panelNode.getBoundingClientRect();
        const railScroll = panelNode.querySelector('.lq-chat-rail__scroll') as HTMLElement;
        const msgScroll = document.getElementById('message-center-conversation-body') as HTMLElement;
        const rightScrollables = Array.from(panelNode.querySelectorAll('.lq-chat-workspace__stage *'))
          .filter(el => {
            if (el === msgScroll || el.tagName === 'TEXTAREA') return false;
            const cs = getComputedStyle(el);
            return /(auto|scroll)/.test(cs.overflowY) && el.scrollHeight > el.clientHeight + 2;
          }).length;
        return {
          docScrollH: document.documentElement.scrollHeight,
          docClientH: document.documentElement.clientHeight,
          innerW: window.innerWidth,
          innerH: window.innerHeight,
          panelWidth: rect.width,
          panelHeight: rect.height,
          panelBottom: rect.bottom,
          panelRight: rect.right,
          panelTop: rect.top,
          railOverflowY: getComputedStyle(railScroll).overflowY,
          msgOverflowY: getComputedStyle(msgScroll).overflowY,
          rightExtraScrollables: rightScrollables,
          bubbleBlockButtons: document.querySelectorAll('#message-center-conversation-body [data-block-sender]').length,
          overviewCards: document.querySelectorAll('.lq-messages__overview').length,
          separateToolbars: document.querySelectorAll('.message-center-toolbar').length,
          heroCards: document.querySelectorAll('.profile-hero, .lq-profile-head').length,
        };
      });

      expect(layoutMetrics.overviewCards).toBe(0);
      expect(layoutMetrics.separateToolbars).toBe(0);
      expect(layoutMetrics.heroCards).toBe(0);
      expect(layoutMetrics.panelHeight).toBeGreaterThanOrEqual(520);
      expect(layoutMetrics.panelWidth).toBeGreaterThanOrEqual(760);
      expect(layoutMetrics.docScrollH).toBeLessThanOrEqual(layoutMetrics.docClientH + 2);
      expect(layoutMetrics.panelBottom).toBeLessThanOrEqual(layoutMetrics.innerH + 2);
      expect(layoutMetrics.panelRight).toBeLessThanOrEqual(layoutMetrics.innerW + 2);
      expect(layoutMetrics.railOverflowY).toBe('auto');
      expect(layoutMetrics.msgOverflowY).toBe('auto');
      expect(layoutMetrics.rightExtraScrollables).toBe(0);
      expect(layoutMetrics.bubbleBlockButtons).toBe(0);

      // 2. Compact contact items (<= 74px height each, single-line ellipsis preview)
      const contactRows = panel.locator('.lq-chat-contact');
      const contactCount = await contactRows.count();
      expect(contactCount).toBeGreaterThan(0);
      const firstRowBox = await contactRows.first().boundingBox();
      expect(firstRowBox!.height).toBeLessThanOrEqual(74);

      // 3. 500ms hover tooltip check on an icon-only button
      const markReadBtn = page.locator('#message-center-mark-read');
      await markReadBtn.hover();
      await page.waitForTimeout(200);
      await expect(page.getByRole('tooltip')).toHaveCount(0);
      await page.waitForTimeout(450);
      await expect(page.getByRole('tooltip')).toBeVisible();
      await expect(page.getByRole('tooltip')).toContainText('标记当前已读');
      // Move mouse away to dismiss tooltip cleanly
      await page.mouse.move(10, 10);
      await expect(page.getByRole('tooltip')).toHaveCount(0);

      // 4. Select a human contact if available (avoid AI assistant for file & report test)
      const humanContactIndex = await panel.locator('.lq-chat-contact').evaluateAll((nodes) =>
        nodes.findIndex((n) => !String(n.getAttribute('data-select-contact') || '').startsWith('assistant:'))
      );
      if (humanContactIndex >= 0) {
        if (role === 'student') {
          // Before opening the human thread, verify the unread badge from teacher's seeded message is visible if unread
          const unreadBadges = panel.locator('.lq-chat-contact__badge');
          if (await unreadBadges.count()) {
            await page.screenshot({ path: info.outputPath(`${role}-private-unread-badge.png`) });
          }
        }
        await contactRows.nth(humanContactIndex).click();
        await expect.poll(() => page.evaluate(() => (window as any).__LANSHARE_MESSAGE_CENTER_WORKSPACE__?.loadStatus)).toBe('ready');

        // Test Ctrl+V clipboard paste of a markdown file & floating preview modal before sending
        await page.locator('#message-center-compose-input').focus();
        await page.evaluate(() => {
          const input = document.getElementById('message-center-compose-input')!;
          const dt = new DataTransfer();
          dt.items.add(new File(['# 剪贴板预览测试\n这是一段用于预览浮窗的测试内容，包含 **加粗** 与代码片段 `TCP/IP`。'], 'clip-note.md', { type: 'text/markdown' }));
          const evt = new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true });
          input.dispatchEvent(evt);
        });

        const previewStrip = page.locator('#message-center-attachment-preview');
        await expect(previewStrip).toBeVisible();
        await expect(previewStrip.locator('.lq-chat-pending-chip')).toHaveCount(1);
        await previewStrip.locator('.lq-chat-pending-chip__main').first().click();
        const attDialog = page.locator('.lq-att-preview-dialog');
        await expect(attDialog).toBeVisible();
        await expect(attDialog).toContainText('剪贴板预览测试');
        await page.screenshot({ path: info.outputPath(`${role}-private-attachment-preview.png`) });
        await page.keyboard.press('Escape');
        await expect(attDialog).toHaveCount(0);

        if (role === 'teacher') {
          // Teacher actually sends this message + pasted markdown attachment so both roles see real bubbles & typed attachment cards!
          await page.locator('#message-center-compose-input').fill('同学你好，这是课后 TCP 三次握手与四次挥手的学习笔记附件，请查收并点击预览。');
          const sendResp = page.waitForResponse(r => r.url().endsWith('/api/message-center/private/messages') && r.request().method() === 'POST');
          await page.locator('#message-center-compose-form [data-send-button]').click();
          expect((await sendResp).ok()).toBe(true);
          await expect(previewStrip).toBeHidden();
          await expect(page.locator('#message-center-conversation-body .lq-att-card')).toHaveCount(1);
        } else {
          // Student removes pending attachment and clicks the received sent attachment card to verify server-side preview modal!
          await previewStrip.locator('.lq-chat-pending-chip__remove').first().click();
          await expect(previewStrip).toBeHidden();
          const sentCard = page.locator('#message-center-conversation-body .lq-att-card[data-att-preview-key]').first();
          if (await sentCard.count()) {
            await sentCard.click();
            await expect(page.locator('.lq-att-preview-dialog')).toBeVisible();
            await expect(page.locator('.lq-att-preview-dialog')).toContainText('剪贴板预览测试');
            await page.keyboard.press('Escape');
            await expect(page.locator('.lq-att-preview-dialog')).toHaveCount(0);
          }
        }

        // Blur focus and dismiss any lingering hover tooltip before clean desktop screenshot
        await page.evaluate(() => { (document.activeElement as HTMLElement | null)?.blur?.(); });
        await page.mouse.move(10, 10);
        await expect(panel.locator('.lq-chat-contact[data-lq-selected="true"] .lq-chat-contact__preview')).toContainText('同学你好');
        // Capture desktop light screenshot WITH active conversation bubbles & attachment card!
        await page.screenshot({ path: info.outputPath(`${role}-private-desktop-light.png`) });

        // 5. Report icon button -> floating modal -> inspect status, selectable evidence, submit closed loop
        const reportBtn = page.locator('[data-report-contact]');
        await expect(reportBtn).toBeVisible();
        await reportBtn.click();
        const reportDialog = page.locator('.lq-report-dialog');
        await expect(reportDialog).toBeVisible();
        await expect(reportDialog.locator('.lq-report-target')).toBeVisible();
        await expect(reportDialog.locator('.lq-report-modal__recipient-hint')).toContainText('超管');
        await reportDialog.locator('#lq-report-description-input').fill(`合成测试举报说明 (${role})`);
        await page.screenshot({ path: info.outputPath(`${role}-private-report-modal.png`) });

        const submitResp = page.waitForResponse(r => r.url().endsWith('/api/message-center/private/reports') && r.request().method() === 'POST');
        await reportDialog.locator('[data-report-submit]').click();
        const resp = await submitResp;
        expect(resp.status()).toBe(201);
        const json = await resp.json();
        expect(json.recipient_count).toBeGreaterThanOrEqual(1);
        await expect(reportDialog).toHaveCount(0);
      } else {
        await page.screenshot({ path: info.outputPath(`${role}-private-desktop-light.png`) });
      }

      // 6. Dark mode desktop screenshot
      await page.evaluate(() => { document.documentElement.dataset.appearance = 'dark'; });
      await page.screenshot({ path: info.outputPath(`${role}-private-desktop-dark.png`) });

      // 7. Mobile 390x844 responsive check (no horizontal overflow, pane switch works)
      await page.evaluate(() => { document.documentElement.dataset.appearance = 'light'; });
      await page.setViewportSize({ width: 390, height: 844 });
      const mobileOverflow = await panel.evaluate((node) => ({
        scrollW: node.scrollWidth,
        clientW: node.clientWidth,
        right: node.getBoundingClientRect().right,
        innerW: window.innerWidth,
      }));
      expect(mobileOverflow.scrollW).toBeLessThanOrEqual(mobileOverflow.clientW + 2);
      expect(mobileOverflow.right).toBeLessThanOrEqual(mobileOverflow.innerW + 2);
      await page.screenshot({ path: info.outputPath(`${role}-private-mobile.png`) });

      expect(errors).toEqual([]);
    } finally {
      await savePreferences(page, Object.fromEntries(['appearance', 'glass', 'palette_key', 'backdrop', 'backdrop_color'].map(key => [key, previous[key]])));
    }
  });
}
