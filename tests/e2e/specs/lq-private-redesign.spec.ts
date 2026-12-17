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
      // Wait for bootstrap to settle: fresh teacher has 0 contacted contacts ('idle');
      // student after receiving teacher's message auto-opens the conversation ('ready').
      await expect.poll(() => page.evaluate(() => (window as any).__LANSHARE_MESSAGE_CENTER_WORKSPACE__?.loadStatus)).toBe(role === 'teacher' ? 'idle' : 'ready');

      // 1. Single viewport-bounded panel, crisp topbar-to-panel gap (>= 8px), and aligned topbar.
      const layoutMetrics = await page.evaluate((currentRole) => {
        const panelNode = document.getElementById('message-center-private-panel')!;
        const rect = panelNode.getBoundingClientRect();
        const topbar = (currentRole === 'teacher'
          ? document.getElementById('manage-pilot-topbar')
          : document.querySelector('header.app-topbar')) as HTMLElement | null;
        const topbarRect = topbar?.getBoundingClientRect() || null;
        const sidebar = (currentRole === 'teacher'
          ? document.getElementById('sidebar')
          : document.querySelector('.profile-sidebar')) as HTMLElement | null;
        const sidebarRect = sidebar?.getBoundingClientRect() || null;
        const railScroll = panelNode.querySelector('.lq-chat-rail__scroll') as HTMLElement;
        const msgScroll = document.getElementById('message-center-conversation-body') as HTMLElement;
        const rightScrollables = Array.from(panelNode.querySelectorAll('.lq-chat-workspace__stage *'))
          .filter(el => {
            if (el === msgScroll || el.tagName === 'TEXTAREA') return false;
            const cs = getComputedStyle(el);
            return /(auto|scroll)/.test(cs.overflowY) && el.scrollHeight > el.clientHeight + 2;
          }).length;
        const shortcutNodes = Array.from(panelNode.querySelectorAll('.lq-chat-rail__actions :is(a, button).lq-btn'));
        const centers = shortcutNodes.map((n) => {
          const r = n.getBoundingClientRect();
          return r.left + r.width / 2;
        });
        const gaps = centers.slice(1).map((c, idx) => c - centers[idx]);
        const maxGapSpread = gaps.length > 1 ? Math.max(...gaps) - Math.min(...gaps) : 0;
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
          topbarGap: topbarRect ? rect.top - topbarRect.bottom : 0,
          topbarTopDelta: (currentRole === 'teacher' && topbarRect && sidebarRect) ? Math.abs(topbarRect.top - sidebarRect.top) : 0,
          shortcutCount: shortcutNodes.length,
          shortcutMaxGapSpread: maxGapSpread,
          contactsPagerVisible: !!(document.getElementById('message-center-contacts-pagination') && !document.getElementById('message-center-contacts-pagination')!.hidden),
          railOverflowY: getComputedStyle(railScroll).overflowY,
          msgOverflowY: getComputedStyle(msgScroll).overflowY,
          rightExtraScrollables: rightScrollables,
          bubbleBlockButtons: document.querySelectorAll('#message-center-conversation-body [data-block-sender]').length,
          overviewCards: document.querySelectorAll('.lq-messages__overview').length,
          separateToolbars: document.querySelectorAll('.message-center-toolbar').length,
          heroCards: document.querySelectorAll('.profile-hero, .lq-profile-head').length,
        };
      }, role);

      expect(layoutMetrics.overviewCards).toBe(0);
      expect(layoutMetrics.separateToolbars).toBe(0);
      expect(layoutMetrics.heroCards).toBe(0);
      expect(layoutMetrics.panelHeight).toBeGreaterThanOrEqual(520);
      expect(layoutMetrics.panelWidth).toBeGreaterThanOrEqual(760);
      expect(layoutMetrics.topbarGap).toBeGreaterThanOrEqual(8);
      expect(layoutMetrics.topbarTopDelta).toBeLessThanOrEqual(3);
      expect(layoutMetrics.shortcutCount).toBe(6);
      expect(layoutMetrics.shortcutMaxGapSpread).toBeLessThanOrEqual(3);
      expect(layoutMetrics.contactsPagerVisible).toBe(false);
      expect(layoutMetrics.docScrollH).toBeLessThanOrEqual(layoutMetrics.docClientH + 2);
      expect(layoutMetrics.panelBottom).toBeLessThanOrEqual(layoutMetrics.innerH + 2);
      expect(layoutMetrics.panelRight).toBeLessThanOrEqual(layoutMetrics.innerW + 2);
      expect(layoutMetrics.railOverflowY).toBe('auto');
      expect(layoutMetrics.msgOverflowY).toBe('auto');
      expect(layoutMetrics.rightExtraScrollables).toBe(0);
      expect(layoutMetrics.bubbleBlockButtons).toBe(0);

      // 2. 500ms hover tooltip check on an icon-only button
      const markReadBtn = page.locator('#message-center-mark-read');
      await markReadBtn.hover();
      await page.waitForTimeout(200);
      await expect(page.getByRole('tooltip')).toHaveCount(0);
      await page.waitForTimeout(450);
      await expect(page.getByRole('tooltip')).toBeVisible();
      await expect(page.getByRole('tooltip')).toContainText('标记当前已读');
      await page.mouse.move(10, 10);
      await expect(page.getByRole('tooltip')).toHaveCount(0);

      // 3. Notification settings button opens directly focused on Private Messages (私信)
      await page.locator('#message-center-settings').click();
      const privatePrefRow = page.locator('.mc-notify-settings__row[data-event-key="private_message"]');
      await expect(privatePrefRow).toBeVisible();
      await expect(privatePrefRow).toHaveClass(/is-focused/);
      if (role === 'teacher') {
        await page.screenshot({ path: info.outputPath(`${role}-private-settings-modal.png`) });
      }
      await page.keyboard.press('Escape');
      await expect(privatePrefRow).toHaveCount(0);

      // 4. Contacted-only rail & search-to-contact flow
      const contactRows = panel.locator('.lq-chat-contact');
      if (role === 'teacher') {
        // Fresh synthetic teacher has 0 prior private messages -> rail must NOT list uncontacted contacts
        await expect(contactRows).toHaveCount(0);
        await expect(panel.locator('.lq-chat-rail__empty')).toContainText('搜索联系人');
        // Search for 张三 to initiate a new conversation
        const searchBox = page.locator('#message-center-contact-search');
        await searchBox.fill('张三');
        await expect(panel.locator('.lq-chat-rail__group-label')).toContainText('发起新私信');
        await expect(contactRows.first()).toBeVisible();
        await expect(contactRows.first().locator('.lq-chat-contact__sub')).toBeVisible();
        await contactRows.first().click();
        await expect(searchBox).toHaveValue('');
        await expect.poll(() => page.evaluate(() => (window as any).__LANSHARE_MESSAGE_CENTER_WORKSPACE__?.loadStatus)).toBe('ready');
      } else {
        // Student already received teacher's message -> contacted rail shows ONLY contacted 林老师 (not 5 uncontacted rows!)
        await expect(contactRows).toHaveCount(1);
        const firstRowBox = await contactRows.first().boundingBox();
        expect(firstRowBox!.height).toBeLessThanOrEqual(74);
        await contactRows.first().click();
        await expect.poll(() => page.evaluate(() => (window as any).__LANSHARE_MESSAGE_CENTER_WORKSPACE__?.loadStatus)).toBe('ready');
      }

      // 5. Draggable splitter between messages and bottom composer (drag up to expand, dblclick to reset)
      const splitter = panel.locator('[data-chat-splitter]');
      const composer = panel.locator('.lq-chat-composer');
      await expect(splitter).toBeVisible();
      const beforeBox = await composer.boundingBox();
      const sBox = await splitter.boundingBox();
      await page.mouse.move(sBox!.x + sBox!.width / 2, sBox!.y + sBox!.height / 2);
      await page.mouse.down();
      await page.mouse.move(sBox!.x + sBox!.width / 2, sBox!.y + sBox!.height / 2 - 90, { steps: 6 });
      await page.mouse.up();
      const expandedBox = await composer.boundingBox();
      expect(expandedBox!.height).toBeGreaterThan(beforeBox!.height + 50);
      // Reset via double-click
      const sBox2 = await splitter.boundingBox();
      await page.mouse.dblclick(sBox2!.x + sBox2!.width / 2, sBox2!.y + sBox2!.height / 2);
      const resetBox = await composer.boundingBox();
      expect(Math.abs(resetBox!.height - beforeBox!.height)).toBeLessThanOrEqual(8);

      // 6. Test Ctrl+V clipboard paste of a markdown file & floating preview modal before sending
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
        await page.locator('#message-center-compose-input').fill('同学你好，这是课后 TCP 三次握手与四次挥手的学习笔记附件，请查收并点击预览。');
        const sendResp = page.waitForResponse(r => r.url().endsWith('/api/message-center/private/messages') && r.request().method() === 'POST');
        await page.locator('#message-center-compose-form [data-send-button]').click();
        expect((await sendResp).ok()).toBe(true);
        await expect(previewStrip).toBeHidden();
        await expect(page.locator('#message-center-conversation-body .lq-att-card')).toHaveCount(1);
        await expect(page.locator('#message-center-conversation-body .lq-chat-date-divider')).toContainText('今天');
      } else {
        await previewStrip.locator('.lq-chat-pending-chip__remove').first().click();
        await expect(previewStrip).toBeHidden();
        const sentCard = page.locator('#message-center-conversation-body .lq-att-card[data-att-preview-key]').first();
        await expect(sentCard).toBeVisible();
        await sentCard.click();
        await expect(page.locator('.lq-att-preview-dialog')).toBeVisible();
        await expect(page.locator('.lq-att-preview-dialog')).toContainText('剪贴板预览测试');
        await page.keyboard.press('Escape');
        await expect(page.locator('.lq-att-preview-dialog')).toHaveCount(0);
      }

      // Verify 1-on-1 direct chat bubbles hide redundant sender names on both incoming and outgoing bubbles
      const visibleAuthorCount = await page.locator('#message-center-conversation-body .lq-bubble__author:visible').count();
      expect(visibleAuthorCount).toBe(0);

      // Blur focus and dismiss any lingering hover tooltip before clean desktop screenshot
      await page.evaluate(() => { (document.activeElement as HTMLElement | null)?.blur?.(); });
      await page.mouse.move(10, 10);
      await expect(panel.locator('.lq-chat-contact[data-lq-selected="true"] .lq-chat-contact__preview')).toContainText('同学你好');
      await page.screenshot({ path: info.outputPath(`${role}-private-desktop-light.png`) });

      // 7. Report icon button -> floating modal -> submit closed loop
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

      // 8. Independent Blacklist floating modal (teacher blocks 张三 -> vanishes from contact rail -> opens modal -> unblocks -> returns)
      if (role === 'teacher') {
        const blockResp = page.waitForResponse(r => r.url().includes('/api/message-center/private/blocks') && r.request().method() === 'POST');
        await page.locator('[data-toggle-block]').click();
        expect((await blockResp).ok()).toBe(true);
        await expect(contactRows).toHaveCount(0);
        await expect(page.locator('#message-center-block-count')).toHaveText('1');

        await page.locator('[data-private-blocks-toggle]').click();
        const blocksDialog = page.locator('.lq-blocks-dialog');
        await expect(blocksDialog).toBeVisible();
        await expect(blocksDialog).toContainText('张三');
        await page.screenshot({ path: info.outputPath(`${role}-private-blocks-modal.png`) });

        const unblockResp = page.waitForResponse(r => r.url().includes('/api/message-center/private/blocks') && r.request().method() === 'DELETE');
        await blocksDialog.locator('[data-modal-unblock]').first().click();
        expect((await unblockResp).ok()).toBe(true);
        await expect(blocksDialog).toContainText('当前黑名单为空');
        await page.keyboard.press('Escape');
        await expect(blocksDialog).toHaveCount(0);
        await expect(contactRows).toHaveCount(1);
      }

      // 9. Dark mode desktop screenshot
      await page.evaluate(() => { document.documentElement.dataset.appearance = 'dark'; });
      await page.screenshot({ path: info.outputPath(`${role}-private-desktop-dark.png`) });

      // 10. Mobile 390x844 responsive check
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
      const mobileInputBox = await page.locator('#message-center-compose-input').boundingBox();
      expect(mobileInputBox!.height).toBeGreaterThanOrEqual(44);
      await page.screenshot({ path: info.outputPath(`${role}-private-mobile.png`) });

      expect(errors).toEqual([]);
    } finally {
      await savePreferences(page, Object.fromEntries(['appearance', 'glass', 'palette_key', 'backdrop', 'backdrop_color'].map(key => [key, previous[key]])));
    }
  });
}

test('blacklist modal paginates large block lists with search and page navigation', async ({ page }, info) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));

  const fixture = readFixture();
  await loginTeacher(page, fixture);
  const previous = await preferences(page);

  const syntheticBlocks = Array.from({ length: 12 }, (_, idx) => ({
    identity: `student:${9000 + idx + 1}`,
    role: 'student',
    display_name: `黑名单测试 ${String(idx + 1).padStart(2, '0')}`,
    created_at: '2026-12-16 18:30:00',
  }));

  await page.route('**/api/message-center/bootstrap*', async (route) => {
    const resp = await route.fetch();
    const data = await resp.json();
    data.private_blocks = syntheticBlocks;
    await route.fulfill({ response: resp, json: data });
  });

  try {
    await savePreferences(page, { appearance: 'light', glass: 'tinted', backdrop: 'image:xueye-night-lab05-6a25be23.webp' });
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto('/manage/me/private');

    await expect(page.locator('#message-center-block-count')).toHaveText('12', { timeout: 15_000 });
    await page.locator('[data-private-blocks-toggle]').click();

    const blocksDialog = page.locator('.lq-blocks-dialog');
    await expect(blocksDialog).toBeVisible();
    await expect(blocksDialog.locator('.lq-blocks-modal__count')).toHaveText('共 12 人');
    await expect(blocksDialog.locator('.lq-blocks-modal__item')).toHaveCount(8);
    await expect(blocksDialog.locator('.lq-blocks-modal__pager-info').first()).toContainText('第 1–8 位 · 第 1 / 2 页');
    await page.screenshot({ path: info.outputPath('teacher-private-blocks-paginated.png') });

    // Go to page 2 -> 4 remaining items
    await blocksDialog.locator('.lq-blocks-modal__pager button', { hasText: '下一页' }).click();
    await expect(blocksDialog.locator('.lq-blocks-modal__item')).toHaveCount(4);
    await expect(blocksDialog.locator('.lq-blocks-modal__pager-info').first()).toContainText('第 9–12 位 · 第 2 / 2 页');
    await expect(blocksDialog).toContainText('黑名单测试 12');

    // Search filters across all pages and hides pager when <= 1 page
    await blocksDialog.locator('.lq-blocks-modal__search').fill('黑名单测试 11');
    await expect(blocksDialog.locator('.lq-blocks-modal__item')).toHaveCount(1);
    await expect(blocksDialog.locator('.lq-blocks-modal__count')).toHaveText('匹配 1 / 共 12 人');
    await expect(blocksDialog.locator('.lq-blocks-modal__pager')).toBeHidden();

    await page.keyboard.press('Escape');
    await expect(blocksDialog).toHaveCount(0);
    expect(errors).toEqual([]);
  } finally {
    await savePreferences(page, Object.fromEntries(['appearance', 'glass', 'palette_key', 'backdrop', 'backdrop_color'].map(key => [key, previous[key]])));
  }
});
