import { test, expect, type Page } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';

const manifest = JSON.parse(fs.readFileSync('static/assets/manifest.json', 'utf8'));
const asset = (name: string) => `/static/${manifest.entries[name]}`;

function renderWidget(role = 'teacher', id = 21) {
  return execFileSync('python', ['-X', 'utf8', '-c', `from jinja2 import Environment, FileSystemLoader
print(Environment(loader=FileSystemLoader('templates'),autoescape=True).get_template('partials/ai_workspace_widget.html').render(user_info={'role':'${role}','id':${id},'name':'合成用户'},ai_workspace_access={'user_key':'${role}:${id}','page_path':'/dashboard'}))`], { encoding: 'utf8' });
}

const TEACHER_WIDGET = renderWidget('teacher', 21);
const STUDENT_WIDGET = renderWidget('student', 21);

async function mount(page: Page, options: { dark?: boolean; glass?: boolean; role?: 'teacher' | 'student' } = {}) {
  const { dark = false, glass = true, role = 'teacher' } = options;
  const freshManifest = JSON.parse(fs.readFileSync('static/assets/manifest.json', 'utf8'));
  const resolved = (name: string) => `/static/${freshManifest.entries[name]}`;
  for (const source of [
    'js/ai_chat_component.js',
    'js/ai_workspace_widget.js',
    'js/ai_workspace_state.js',
    'js/ai_workspace_input.js',
    'js/agent_workbench.js',
    'css/ai_workspace.css',
  ]) {
    expect(createHash('sha256').update(fs.readFileSync(`static/${source}`)).digest('hex')).toBe(freshManifest.sourceHashes[source]);
  }
  const state: any = {
    sent: [] as Array<{ message: string; deep: string; search: string; files: string[]; raw: string }>,
    agentSubmitted: [] as Array<any>,
    errors: [] as string[],
    rejectNextChat: false,
    quota: { limit: 10, used: 0, reserved: 0, remaining: 10, unknown: 0, available: true, reset_at: '2026-12-18T00:00:00+08:00' },
  };
  page.on('pageerror', (error) => state.errors.push(error.message));
  await page.route('**/*', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== 'https://ai-composer.test') return route.abort();
    if (url.pathname.startsWith('/static/')) {
      const file = path.resolve('.' + url.pathname);
      if (!file.startsWith(path.resolve('static') + path.sep) || !fs.existsSync(file)) {
        throw new Error(`Unexpected static resource: ${url.pathname}`);
      }
      return route.fulfill({
        contentType: file.endsWith('.css') ? 'text/css' : 'text/javascript',
        body: fs.readFileSync(file),
      });
    }
    const json = (value: unknown, status = 200) => route.fulfill({ status, json: value });
    if (url.pathname.startsWith('/api/')) {
      if (url.pathname === '/api/ai/search-quota') return json({ channel: 'chat', quota: state.quota });
      if (url.pathname === '/api/ai/workspace/sessions') return json({ sessions: [{ session_uuid: 'composer-session-1', title: '合成对话' }] });
      if (url.pathname === '/api/ai/workspace/history/composer-session-1') return json({ messages: [], pending: false });
      if (url.pathname === '/api/ai/workspace/session/new') return json({ session: { session_uuid: 'composer-session-1' } });
      if (url.pathname === '/api/ai/workspace-chat') {
        const raw = request.postDataBuffer()!.toString('utf8');
        const read = (name: string) => (raw.match(new RegExp(`name="${name}"\\r\\n\\r\\n([\\s\\S]*?)\\r\\n--`))?.[1] ?? '').replace(/\r\n/g, '\n');
        const files = [...raw.matchAll(/name="files"; filename="([^"]+)"/g)].map((m) => m[1]);
        state.sent.push({ message: read('message'), deep: read('deep_thinking'), search: read('web_search_enabled'), files, raw });
        if (state.rejectNextChat) {
          state.rejectNextChat = false;
          return json({ detail: '附件过大，草稿保留' }, 413);
        }
        const events = [{ event: 'answer_delta', delta: '收到你的消息。' }, { event: 'done' }];
        return route.fulfill({ contentType: 'application/x-ndjson', body: events.map((e) => JSON.stringify(e)).join('\n') + '\n' });
      }
      if (url.pathname === '/api/agent-tasks/bootstrap') {
        return json({ runtime_configured: true, is_super_admin: false, workflow_catalog: [], task_types: [], tasks: [], counts: {}, queue_state: { running_count: 0, queued_count: 0, global_concurrency: 1, available_slots: 1 } });
      }
      if (url.pathname === '/api/agent-tasks' && request.method() === 'GET') {
        return json({ tasks: [], counts: {}, queue_state: { running_count: 0, queued_count: 0, global_concurrency: 1, available_slots: 1 } });
      }
      if (url.pathname === '/api/agent-tasks' && request.method() === 'POST') {
        const raw = request.postDataBuffer()?.toString('utf8') || '';
        state.agentSubmitted.push(raw);
        return json({ task: { id: 77, title: '合成任务', status: 'queued', is_terminal: false, events: [] } });
      }
      if (url.pathname === '/api/agent-tasks/77') {
        return json({ task: { id: 77, title: '合成任务', status: 'queued', is_terminal: false, events: [] } });
      }
      if (url.pathname === '/api/agent-tasks/77/stream') {
        return route.fulfill({ status: 200, contentType: 'text/event-stream', body: '' });
      }
      if (url.pathname === '/api/agent-tasks/77/events') {
        return json({ events: [], status: 'queued', is_terminal: false });
      }
      throw new Error(`Unexpected API request: ${request.method()} ${url.pathname}`);
    }
    const widget = role === 'student' ? STUDENT_WIDGET : TEACHER_WIDGET;
    const html = `<!doctype html>
<html lang="zh-CN" data-appearance="${dark ? 'dark' : 'light'}" data-lq-scene-tone="${dark ? 'dark' : 'light'}" data-lq-glass="${glass ? 'tinted' : 'off'}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <link rel="stylesheet" href="${resolved('css/tailwind-app.css')}">
  <link rel="stylesheet" href="${resolved('css/ai_workspace.css')}">
  ${role === 'teacher' ? `<link rel="stylesheet" href="${resolved('css/agent_workbench.css')}">` : ''}
</head>
<body class="ls-page">
  <main style="padding:24px;max-width:480px">
    <h1>宿主页面</h1>
    <textarea id="host-page-input" aria-label="宿主页面输入框"></textarea>
  </main>
  ${widget}
  <script src="${resolved('js/marked.min.js')}"></script>
  <script src="${resolved('js/markdown_runtime.js')}"></script>
  <script src="${resolved('js/ai_chat_component.js')}"></script>
  <script type="module" src="${resolved('js/ai_workspace_widget.js')}"></script>
</body>
</html>`;
    return route.fulfill({ contentType: 'text/html', body: html });
  });
  await page.goto('https://ai-composer.test/dashboard');
  await page.waitForFunction(() => Boolean((window as any).aiChat?.windowManager));
  return state;
}

async function openAssistant(page: Page) {
  await page.locator('#ai-chat-fab').click();
  await expect(page.locator('#ai-chat-modal')).toHaveAttribute('aria-hidden', 'false');
  await expect(page.locator('#ai-chat-textarea')).toBeVisible();
  await page.locator('.ai-workspace-container').evaluate(async (node) => {
    await Promise.all(node.getAnimations().map((animation) => animation.finished.catch(() => {})));
  });
}

test('web search icon button & quota sit below textarea matching deep-think brain icon button', async ({ page }, info) => {
  await page.setViewportSize({ width: 1280, height: 860 });
  const state = await mount(page, { dark: false, glass: true });
  await openAssistant(page);
  await expect(page.locator('#ai-web-search-quota')).toHaveText('今日搜索剩余 10/10');

  const geometry = await page.evaluate(() => {
    const textarea = document.getElementById('ai-chat-textarea')!.getBoundingClientRect();
    const deep = document.getElementById('ai-deep-think-btn')!;
    const search = document.getElementById('ai-web-search-btn')!;
    const quota = document.getElementById('ai-web-search-quota')!.getBoundingClientRect();
    const shortcut = document.getElementById('ai-chat-btn-shortcut')!.getBoundingClientRect();
    const deepBox = deep.getBoundingClientRect();
    const searchBox = search.getBoundingClientRect();
    return {
      textarea,
      deepBox,
      searchBox,
      quota,
      shortcut,
      deepText: deep.textContent?.trim() || '',
      searchText: search.textContent?.trim() || '',
      deepSvgPaths: deep.querySelectorAll('svg path').length,
      searchSvgCount: search.querySelectorAll('svg').length,
    };
  });

  // 1. Both web search button and quota are strictly below the textarea
  expect(geometry.searchBox.top).toBeGreaterThanOrEqual(geometry.textarea.bottom - 1);
  expect(geometry.quota.top).toBeGreaterThanOrEqual(geometry.textarea.bottom - 1);
  expect(geometry.deepBox.top).toBeGreaterThanOrEqual(geometry.textarea.bottom - 1);

  // 2. Web search button is icon-only and matches deep-think button's size and row
  expect(geometry.searchText).toBe('');
  expect(geometry.deepText).toBe('');
  expect(geometry.searchSvgCount).toBe(1);
  expect(geometry.deepSvgPaths).toBeGreaterThanOrEqual(6); // Lucide brain line-art paths
  expect(Math.abs(geometry.searchBox.width - geometry.deepBox.width)).toBeLessThanOrEqual(1);
  expect(Math.abs(geometry.searchBox.height - geometry.deepBox.height)).toBeLessThanOrEqual(1);
  expect(Math.abs(geometry.searchBox.top - geometry.deepBox.top)).toBeLessThanOrEqual(1);
  expect(geometry.searchBox.left).toBeGreaterThan(geometry.deepBox.left);
  expect(geometry.quota.left).toBeGreaterThan(geometry.searchBox.right - 1);
  expect(geometry.shortcut.top).toBeGreaterThanOrEqual(geometry.textarea.bottom - 1);

  // Toggle both switches and verify ARIA & persistence across reload
  await page.locator('#ai-deep-think-btn').click();
  await page.locator('#ai-web-search-btn').click();
  await expect(page.locator('#ai-deep-think-btn')).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('#ai-web-search-btn')).toHaveAttribute('aria-pressed', 'true');
  await page.screenshot({ path: info.outputPath('composer-desktop-light-active.png') });

  await page.reload();
  await page.waitForFunction(() => Boolean((window as any).aiChat?.windowManager));
  await expect(page.locator('#ai-deep-think-btn')).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('#ai-web-search-btn')).toHaveAttribute('aria-pressed', 'true');
  expect(state.errors).toEqual([]);
});

test('Ctrl+V pastes clipboard images, mixed content, and panel-wide text without hijacking host page inputs', async ({ page }) => {
  const state = await mount(page);
  await openAssistant(page);

  const textarea = page.locator('#ai-chat-textarea');
  await textarea.focus();

  // 1. Paste a screenshot image into focused textarea -> appears in pending previews
  await page.evaluate(() => {
    const target = document.getElementById('ai-chat-textarea')!;
    const dt = new DataTransfer();
    const bytes = Uint8Array.from([137, 80, 78, 71, 13, 10, 26, 10, 0, 0, 0, 13]);
    dt.items.add(new File([bytes], 'image.png', { type: 'image/png' }));
    const event = new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData: dt });
    target.dispatchEvent(event);
  });

  await expect(page.locator('#ai-chat-previews .preview-item img')).toHaveCount(1);
  const pastedName = await page.evaluate(() => (window as any).aiChat.pendingFiles[0].name);
  expect(pastedName).toMatch(/^剪贴板图片-\d{6}\.png$/);
  await expect(page.locator('#ai-chat-btn-send')).toBeEnabled();

  // 2. Paste mixed image + plain text -> adds second file AND inserts text
  await page.evaluate(() => {
    const target = document.getElementById('ai-chat-textarea')!;
    const dt = new DataTransfer();
    dt.items.add('请帮我分析这两张图', 'text/plain');
    dt.items.add(new File(['note-body'], 'notes.txt', { type: 'text/plain' }));
    const event = new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData: dt });
    target.dispatchEvent(event);
  });
  await expect(page.locator('#ai-chat-previews .preview-item')).toHaveCount(2);
  await expect(textarea).toHaveValue('请帮我分析这两张图');

  // 3. Click message area (non-input inside chat panel) and paste text -> redirects into textarea
  await page.locator('#ai-chat-messages-box').click();
  await page.evaluate(() => {
    const dt = new DataTransfer();
    dt.items.add('，重点看第二页', 'text/plain');
    const event = new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData: dt });
    document.body.dispatchEvent(event);
  });
  await expect(textarea).toHaveValue('请帮我分析这两张图，重点看第二页');

  // 4. Reload restores pasted attachments from IndexedDB + text draft
  await page.reload();
  await page.waitForFunction(() => Boolean((window as any).aiChat?.windowManager));
  await expect(page.locator('#ai-chat-previews .preview-item')).toHaveCount(2);
  await expect(textarea).toHaveValue('请帮我分析这两张图，重点看第二页');

  // 5. Modeless safety: pasting in host page input NEVER leaks into AI floating window
  const hostInput = page.locator('#host-page-input');
  await hostInput.click();
  await page.evaluate(() => {
    const host = document.getElementById('host-page-input')!;
    const dt = new DataTransfer();
    dt.items.add(new File(['host-img'], 'host.png', { type: 'image/png' }));
    const event = new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData: dt });
    host.dispatchEvent(event);
  });
  await expect(page.locator('#ai-chat-previews .preview-item')).toHaveCount(2);

  // 6. HTTP 413 retains pasted attachments & text, retry sends both files and clears draft
  state.rejectNextChat = true;
  await page.locator('#ai-chat-btn-send').click();
  await expect.poll(() => state.sent.length).toBe(1);
  await expect(page.locator('#ai-chat-previews .preview-item')).toHaveCount(2);
  await expect(textarea).toHaveValue('请帮我分析这两张图，重点看第二页');
  await page.locator('#ai-chat-btn-send').click();
  await expect.poll(() => state.sent.length).toBe(2);
  expect(state.sent[1].files).toHaveLength(2);
  await expect(page.locator('#ai-chat-previews .preview-item')).toHaveCount(0);
  await expect(textarea).toHaveValue('');
  expect(state.errors).toEqual([]);
});

test('Enter/Shift+Enter shortcuts, IME safety, switcher menu, persistence, account isolation, and Agent sync', async ({ page }, info) => {
  const state = await mount(page);
  await openAssistant(page);

  const textarea = page.locator('#ai-chat-textarea');
  await textarea.focus();
  await expect(textarea).toHaveAttribute('enterkeyhint', 'send');

  // 1. Default mode: Shift+Enter inserts newline, Enter sends
  await textarea.type('第一行');
  await page.keyboard.press('Shift+Enter');
  await textarea.type('第二行');
  await expect(textarea).toHaveValue('第一行\n第二行');
  expect(state.sent).toHaveLength(0);

  // IME composing Enter must NOT send
  await page.evaluate(() => {
    const el = document.getElementById('ai-chat-textarea')!;
    el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, keyCode: 229, bubbles: true, cancelable: true }));
  });
  expect(state.sent).toHaveLength(0);

  // Real Enter sends the multi-line message
  await page.keyboard.press('Enter');
  await expect.poll(() => state.sent.length).toBe(1);
  expect(state.sent[0].message).toBe('第一行\n第二行');
  await expect(textarea).toHaveValue('');

  // 2. Open shortcut menu, verify Escape closes ONLY the menu (not AI window)
  const shortcutBtn = page.locator('#ai-chat-btn-shortcut');
  await shortcutBtn.click();
  const menu = page.locator('#ai-chat-shortcut-menu');
  await expect(menu).toBeVisible();
  await expect(menu.locator('[data-lq-menu-item="enter"]')).toHaveAttribute('aria-current', 'true');
  await page.screenshot({ path: info.outputPath('composer-shortcut-menu.png') });
  await page.keyboard.press('Escape');
  await expect(menu).toBeHidden();
  await expect(page.locator('#ai-chat-modal')).toHaveAttribute('aria-hidden', 'false');
  await expect(shortcutBtn).toBeFocused();

  // 3. Switch to Shift+Enter send, Enter newline
  await shortcutBtn.click();
  await expect(menu).toBeVisible();
  await menu.locator('[data-lq-menu-item="shift_enter"]').click();
  await expect(menu).toBeHidden();
  await expect(textarea).toHaveAttribute('enterkeyhint', 'enter');

  // Enter now inserts newline; Shift+Enter sends
  await textarea.focus();
  await textarea.type('切换后第一行');
  await page.keyboard.press('Enter');
  await textarea.type('切换后第二行');
  await expect(textarea).toHaveValue('切换后第一行\n切换后第二行');
  expect(state.sent).toHaveLength(1);
  await page.keyboard.press('Shift+Enter');
  await expect.poll(() => state.sent.length).toBe(2);
  expect(state.sent[1].message).toBe('切换后第一行\n切换后第二行');

  // 4. Persists across reload for same teacher account
  await page.reload();
  await page.waitForFunction(() => Boolean((window as any).aiChat?.windowManager));
  await expect(page.locator('#ai-chat-textarea')).toHaveAttribute('enterkeyhint', 'enter');

  // 5. Agent tab obeys the SAME synced preference (Enter = newline, Shift+Enter = submit)
  await page.locator('[data-ai-mode-select="agent"]').click();
  const agentInput = page.locator('[data-awb-input]');
  await expect(agentInput).toBeVisible();
  await expect(agentInput).toHaveAttribute('enterkeyhint', 'enter');
  await agentInput.fill('请帮我统计本周作业情况');
  await agentInput.press('Enter');
  await agentInput.type('并汇总未交名单');
  await expect(agentInput).toHaveValue('请帮我统计本周作业情况\n并汇总未交名单');
  expect(state.agentSubmitted).toHaveLength(0);
  await agentInput.press('Shift+Enter');
  await expect.poll(() => state.agentSubmitted.length).toBe(1);

  // Switch back to Enter mode from Agent's shortcut button -> syncs back to Chat mode
  await page.locator('[data-awb-shortcut]').click();
  await page.locator('#ai-agent-shortcut-menu [data-lq-menu-item="enter"]').click();
  await page.locator('[data-ai-mode-select="chat"]').click();
  await expect(page.locator('#ai-chat-textarea')).toHaveAttribute('enterkeyhint', 'send');
  expect(state.errors).toEqual([]);
});

test('send shortcut preference is strictly isolated per account', async ({ browser }) => {
  const context = await browser.newContext();
  try {
    const page = await context.newPage();
    await mount(page, { role: 'teacher' });
    await openAssistant(page);
    await page.locator('#ai-chat-btn-shortcut').click();
    await page.locator('#ai-chat-shortcut-menu [data-lq-menu-item="shift_enter"]').click();
    await expect(page.locator('#ai-chat-textarea')).toHaveAttribute('enterkeyhint', 'enter');

    // Different account (student:21) in the same browser must NOT inherit teacher:21's shortcut
    await page.unroute('**/*');
    await mount(page, { role: 'student' });
    await openAssistant(page);
    await expect(page.locator('#ai-chat-textarea')).toHaveAttribute('enterkeyhint', 'send');
  } finally {
    await context.close();
  }
});

for (const scene of [
  { name: 'desktop-dark', width: 1280, height: 860, dark: true, glass: true, touch: false },
  { name: 'mobile-360-light', width: 360, height: 740, dark: false, glass: true, touch: true },
  { name: 'mobile-360-dark-opaque', width: 360, height: 568, dark: true, glass: false, touch: true },
]) {
  test(`AI composer fits cleanly across responsive scene: ${scene.name}`, async ({ browser }, info) => {
    const context = await browser.newContext({
      viewport: { width: scene.width, height: scene.height },
      hasTouch: scene.touch,
      isMobile: scene.touch,
    });
    try {
      const page = await context.newPage();
      const state = await mount(page, { dark: scene.dark, glass: scene.glass });
      await openAssistant(page);
      await expect(page.locator('#ai-web-search-quota')).toHaveText('今日搜索剩余 10/10');
      const metrics = await page.evaluate(() => {
        const area = document.querySelector('.ai-chat-input-area')!;
        const areaBox = area.getBoundingClientRect();
        const deep = document.getElementById('ai-deep-think-btn')!.getBoundingClientRect();
        const search = document.getElementById('ai-web-search-btn')!.getBoundingClientRect();
        const send = document.getElementById('ai-chat-btn-send')!.getBoundingClientRect();
        const quota = document.getElementById('ai-web-search-quota')!.getBoundingClientRect();
        return {
          areaBox,
          overflow: area.scrollWidth - area.clientWidth,
          deep,
          search,
          send,
          quota,
        };
      });
      expect(metrics.overflow).toBeLessThanOrEqual(1);
      expect(metrics.areaBox.left).toBeGreaterThanOrEqual(0);
      expect(metrics.areaBox.right).toBeLessThanOrEqual(scene.width + 1);
      expect(metrics.areaBox.bottom).toBeLessThanOrEqual(scene.height + 1);
      expect(metrics.send.right).toBeLessThanOrEqual(scene.width + 1);
      expect(metrics.quota.right).toBeLessThanOrEqual(scene.width + 1);
      expect(Math.abs(metrics.deep.width - metrics.search.width)).toBeLessThanOrEqual(1);
      expect(Math.abs(metrics.deep.height - metrics.search.height)).toBeLessThanOrEqual(1);
      await page.screenshot({ path: info.outputPath(`composer-${scene.name}.png`) });
      expect(state.errors).toEqual([]);
    } finally {
      await context.close();
    }
  });
}
