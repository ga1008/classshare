import { expect, test, type Page } from '@playwright/test';
import { loginStudent, loginTeacher, readFixture, expectHealthUsesRuntimeDb, type P03Fixture } from '../fixtures/p03';
import { waitForClassroomControls } from '../fixtures/ui-v3';

type V3Fixture = P03Fixture & { uiV3Synthetic: boolean; visualSessionIds: number[]; visualMaterialIds: number[]; additionalOfferingIds: number[] };
const fixture = () => readFixture() as V3Fixture;
const palette = (page: Page) => page.getByRole('combobox', { name: '界面配色', exact: true });

async function openPreferences(page: Page) {
  const disclosure = page.locator('[data-ui-preferences-details]');
  if (await disclosure.getAttribute('open') === null) await disclosure.locator('summary').click();
}

test.beforeAll(() => { expect(fixture().uiV3Synthetic).toBe(true); });

async function changePalette(page: Page, value: string) {
  await openPreferences(page);
  const saved = page.waitForResponse(response => response.url().endsWith('/api/profile/ui-preferences') && response.request().method() === 'PATCH');
  await palette(page).selectOption(value);
  expect((await saved).status()).toBe(200);
  await expect(page.locator('body')).toHaveAttribute('data-ui-palette', value);
}

test('one palette control persists through SSR, classroom and a new browser context', async ({ page, browser }) => {
  const f = fixture();
  await loginStudent(page, f);
  await expectHealthUsesRuntimeDb(page, f);
  await openPreferences(page);
  await expect(palette(page)).toHaveCount(1);
  await expect(palette(page).locator('option')).toHaveCount(6);
  let businessRequests = 0;
  page.on('request', request => { if (/course-schedule\/overview|dashboard\/workspace|learning-materials\?/.test(request.url())) businessRequests++; });
  const value = await palette(page).inputValue() === 'sky' ? 'mint' : 'sky';
  const before = businessRequests;
  await changePalette(page, value);
  expect(businessRequests).toBe(before);
  const response = await page.goto(`/classroom/${f.classOfferingId}`);
  expect(await response!.text()).toContain(`data-ui-palette="${value}"`);
  await openPreferences(page);
  await expect(palette(page)).toHaveValue(value);
  const context = await browser.newContext();
  try {
    const fresh = await context.newPage();
    await loginStudent(fresh, f);
    await openPreferences(fresh);
    await expect(palette(fresh)).toHaveValue(value);
    await changePalette(fresh, 'indigo');
  } finally { await context.close(); }
});

test('a stale account tab cannot change the newly logged-in student palette', async ({ page, context }) => {
  const f = fixture();
  await loginStudent(page, f);
  const oldContext = await page.locator('body').getAttribute('data-ui-palette-context');
  const second = await context.newPage();
  await loginStudent(second, f, f.otherStudent);
  expect(await second.locator('body').getAttribute('data-ui-palette-context')).not.toBe(oldContext);
  const before = (await (await second.request.get('/api/profile/ui-preferences')).json()).preferences;
  const denied = page.waitForResponse(response => response.url().endsWith('/api/profile/ui-preferences') && response.request().method() === 'PATCH');
  await openPreferences(page);
  await palette(page).selectOption('rose');
  expect((await denied).status()).toBe(409);
  await expect(palette(page)).toBeDisabled();
  await expect(page.locator('[data-ui-palette-status]')).toContainText('登录账号已变化');
  const after = (await (await second.request.get('/api/profile/ui-preferences')).json()).preferences;
  expect(after).toEqual(before);
});

test('palette save failure keeps the preview and supports retry without disturbing the page', async ({ page }) => {
  await loginStudent(page, fixture());
  let fail = true;
  await page.route('**/api/profile/ui-preferences', async route => {
    if (fail && route.request().method() === 'PATCH') await route.fulfill({ status: 503, json: { detail: '暂时无法同步' } });
    else await route.continue();
  });
  await openPreferences(page);
  await palette(page).selectOption('violet');
  await expect(page.locator('body')).toHaveAttribute('data-ui-palette', 'violet');
  await expect(page.locator('[data-ui-palette-status]')).toContainText('未同步');
  fail = false;
  await changePalette(page, 'mint');
  await page.reload();
  await openPreferences(page);
  await expect(palette(page)).toHaveValue('mint');
});

test('single material opens the real reader directly while compact lesson details and unsent draft remain', async ({ page }) => {
  const f = fixture();
  await loginStudent(page, f);
  await page.goto(`/classroom/${f.classOfferingId}`);
  await page.locator('#classroom-activity-tab-discussion').click();
  await page.locator('#chat-input').fill('阅读期间保留的草稿');
  const card = page.locator(`#teachingTimelineScroll [data-session-select][data-session-id="${f.visualSessionIds[1]}"]`);
  await card.click();
  const button = page.locator('#teachingSessionOpenMaterialBtn');
  await expect(button).toBeVisible();
  const geometry = await button.boundingBox();
  const dialog = await page.locator('.cw-dialog').boundingBox();
  expect(geometry!.height).toBeLessThanOrEqual(40);
  expect(geometry!.width).toBeLessThan(dialog!.width * .65);
  await expect(page.locator('#cw-materials-preview')).toHaveCount(0);
  const opened = page.waitForEvent('popup');
  await button.click();
  const reader = await opened;
  await reader.waitForURL(/\/materials\/(?:view|render-view)\//);
  const url = new URL(reader.url());
  expect(url.searchParams.get('class_offering_id')).toBe(String(f.classOfferingId));
  expect(url.searchParams.get('session_id')).toBe(String(f.visualSessionIds[1]));
  await expect(reader.getByText('这是第三版真实阅读验证使用的合成材料。', { exact: false }).first()).toBeVisible();
  const closed = reader.waitForEvent('close');
  await reader.locator('[data-classroom-reader-return]').click();
  await closed;
  await expect(button).toBeVisible();
  await expect(page.locator('.ls-mat-popup')).toBeHidden();
  await page.keyboard.press('Escape');
  await expect(card).toBeFocused();
  await expect(page.locator('#chat-input')).toHaveValue('阅读期间保留的草稿');
});

test('multiple materials use a list, zero materials stay in lesson details, and task scope stays unchanged', async ({ page }) => {
  const f = fixture();
  await loginStudent(page, f);
  await page.goto(`/classroom/${f.classOfferingId}`);
  await waitForClassroomControls(page);
  const tasks = await page.locator('#cw-tasks-preview .cw-task-title').allTextContents();
  await page.locator(`#teachingTimelineScroll [data-session-id="${f.visualSessionIds[2]}"]`).click();
  await page.locator('#teachingSessionOpenMaterialBtn').click();
  const list = page.locator('.ls-mat-popup');
  await expect(list).toBeVisible();
  await expect(list.locator('[data-open-material]')).toHaveCount(2);
  const popup = page.waitForEvent('popup');
  await list.locator('[data-open-material]').first().click();
  const reader = await popup;
  await reader.waitForURL(/\/materials\/(?:view|render-view)\//);
  expect(reader.url()).toMatch(/\/materials\/(?:view|render-view)\//);
  const closed = reader.waitForEvent('close');
  await reader.locator('[data-classroom-reader-return]').click();
  await closed;
  await expect(list).toBeVisible();
  await list.locator('[data-close-mat-popup]').click();
  await expect(page.locator('#teachingSessionOpenMaterialBtn')).toBeVisible();
  await page.keyboard.press('Escape');
  await page.locator(`#teachingTimelineScroll [data-session-id="${f.visualSessionIds[3]}"]`).click();
  await page.locator('#teachingSessionOpenMaterialBtn').click();
  await expect(page.locator('#cw-session-material-status')).toContainText(/暂无|尚未|没有/);
  await expect(list).toBeHidden();
  await expect(page.locator('#cw-tasks-preview .cw-task-title')).toHaveText(tasks);
});

test('course cultivation is a topbar value and teachers keep their original role boundary', async ({ page }) => {
  const f = fixture();
  await loginStudent(page, f);
  await page.goto(`/classroom/${f.classOfferingId}`);
  await waitForClassroomControls(page);
  const entry = page.locator('.cw-cultivation-entry[data-learning-modal-open]');
  await expect(entry).toContainText(/本课修为\s*[\d.]+/);
  await entry.click();
  await expect(page.locator('#learning-progress-modal')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(entry).toBeFocused();
  await loginTeacher(page, f);
  await page.goto(`/classroom/${f.classOfferingId}`);
  await expect(palette(page)).toHaveCount(0);
  expect((await page.request.get('/api/profile/ui-preferences')).status()).toBe(200);
  await expect(page.locator('#classroom-final-material-generate-btn')).toHaveCount(1);
});

test('home keeps one 3D deck and complete course access across views and filters', async ({ page }) => {
  const f = fixture();
  await loginStudent(page, f);
  const schedule = page.locator('[data-student-schedule]');
  const stage = schedule.locator('[data-csd-stage]');
  await expect(stage).toBeVisible();
  await expect(stage.locator('.cs-card.is-active')).toHaveCount(1);
  await expect(page.getByRole('heading', { name: '我的课堂', exact: true })).toHaveCount(0);
  const selectedWeek = await schedule.locator('[data-student-week-label]').textContent();
  await schedule.locator('[data-student-schedule-mode="agenda"]').click();
  await expect(schedule.locator('[data-student-schedule-agenda]')).toBeVisible();
  await expect(schedule.locator('[data-student-week-label]')).toHaveText(selectedWeek!);
  await schedule.locator('[data-student-schedule-mode="courses"]').click();
  const cards = schedule.locator('.ls-schedule-course');
  await expect(cards).toHaveCount(3);
  await expect(cards.filter({ hasText: '学术写作' })).toBeVisible();
  await expect(cards.filter({ hasText: '高等数学（往期）' })).toBeVisible();
  const attention = await page.locator('.ls-focus').textContent();
  await schedule.locator('[data-student-course-state]').selectOption('history');
  await expect(cards).toHaveCount(1);
  expect(await page.locator('.ls-focus').textContent()).toBe(attention);
  await schedule.locator('[data-student-course-search]').fill('不存在的课程');
  await expect(schedule.getByText('没有匹配的课程', { exact: true })).toBeVisible();
  await schedule.getByRole('button', { name: '清除集合筛选', exact: true }).click();
  await expect(cards).toHaveCount(3);
  await schedule.locator('[data-student-schedule-mode="3d"]').click();
  await expect(stage).toBeVisible();
  await expect(page.locator('[data-csd-stage]')).toHaveCount(1);
});

test('wheel and keyboard change weeks with 3D motion while zoom and deck boundaries escape', async ({ page }) => {
  await loginStudent(page, fixture());
  const stage = page.locator('[data-student-schedule] [data-csd-stage]');
  const label = page.locator('[data-student-week-label]');
  await expect(stage.locator('.cs-card.is-active')).toHaveCount(1);
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  const before = await label.textContent();
  await stage.hover();
  await page.mouse.wheel(0, 160);
  await expect(label).not.toHaveText(before!);
  expect(await stage.evaluate(node => getComputedStyle(node).perspective)).not.toBe('none');
  const changed = await label.textContent();
  await stage.dispatchEvent('wheel', { deltaY: 160, ctrlKey: true });
  await expect(label).toHaveText(changed!);
  await stage.focus();
  await page.keyboard.press('ArrowLeft');
  await expect(label).toHaveText(before!);
  const active = stage.locator('.cs-card.is-active');
  expect(await active.evaluate(node => getComputedStyle(node).transitionDuration)).not.toBe('0s');
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.keyboard.press('ArrowRight');
  await expect(label).toHaveText(changed!);
  // Boundary behavior is observable through cancellation, without depending on page scroll height.
  for (let index = 0; index < 25; index++) await page.keyboard.press('ArrowLeft');
  await expect(page.locator('[data-student-week-prev]')).toBeDisabled();
  expect(await stage.evaluate(node => node.dispatchEvent(new WheelEvent('wheel', { deltaY: -120, bubbles: true, cancelable: true })))).toBe(true);
});

test('custom todo create edit complete and restore refresh locally and locate the exact record', async ({ page }) => {
  const f = fixture();
  await loginStudent(page, f);
  const initialURL = page.url();
  let navigations = 0;
  page.on('framenavigated', frame => { if (frame === page.mainFrame()) navigations++; });
  const title = `第三版自定义待办 ${Date.now()}`;
  await page.locator('.ls-focus [data-agenda-add-todo]').click();
  const editor = page.locator('.agenda-todo-modal').filter({ has: page.locator('#agendaTodoForm') });
  await expect(editor).toBeVisible();
  await editor.locator('[name="title"]').fill(title);
  await editor.locator('[data-todo-course]').selectOption(String(f.classOfferingId));
  const saved = page.waitForResponse(response => response.url().endsWith(`/classrooms/${f.classOfferingId}/todos`) && response.request().method() === 'POST');
  await editor.locator('[data-todo-submit]').click();
  expect((await saved).status()).toBe(200);
  await expect(editor).toBeHidden();
  await page.getByRole('button', { name: '查看此待办', exact: true }).click();
  const row = page.locator('.ls-agenda-row').filter({ hasText: title });
  await expect(row).toBeVisible();
  await expect(page.locator('.ls-agenda-row')).toHaveCount(1);
  await row.getByRole('button', { name: '编辑', exact: true }).click();
  await expect(editor).toBeVisible();
  await editor.locator('[name="title"]').fill(`${title} 已编辑`);
  await editor.locator('[data-todo-submit]').click();
  await expect(editor).toBeHidden();
  await expect(row).toContainText('已编辑');
  await row.getByRole('button', { name: '完成', exact: true }).click();
  await expect(row.getByRole('button', { name: '恢复待办', exact: true })).toBeVisible();
  await row.getByRole('button', { name: '恢复待办', exact: true }).click();
  await expect(row.getByRole('button', { name: '完成', exact: true })).toBeVisible();
  expect(navigations).toBe(0);
  expect(page.url()).toBe(initialURL);
});

test('moving activities retains discussion history quote attachment and both unsent drafts', async ({ page }) => {
  await loginStudent(page, fixture());
  await page.goto(`/classroom/${fixture().classOfferingId}`);
  await expect(page.locator('#cw-primary-content #classroom-activity-sidebar')).toHaveCount(1);
  await page.locator('#classroom-activity-tab-discussion').click();
  const messages = page.locator('#chat-messages');
  await messages.locator('.chat-message:not(.system) .chat-message-main').first().click({ button: 'right' });
  await page.locator('#chat-message-menu [data-message-action="quote"]').click();
  await expect(page.locator('#chat-quote-preview')).toBeVisible();
  const quote = await page.locator('#chat-quote-preview').innerText();
  await page.locator('#chat-input').fill('未发送的公共讨论草稿');
  await page.locator('#chat-attachment-file-input').setInputFiles({
    name: 'synthetic-unsent.png', mimeType: 'image/png',
    buffer: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jGRkAAAAASUVORK5CYII=', 'base64'),
  });
  await expect(page.locator('#chat-attachment-preview-row .chat-attachment-preview-card')).toHaveCount(1);
  await messages.evaluate(node => { node.scrollTop = 20; });
  const scroll = await messages.evaluate(node => node.scrollTop);
  await page.locator('#discussion-tab-private').click();
  await page.locator('#classroom-private-contact-input').click();
  const contact = page.locator('#classroom-private-contact-list [role="option"]').first();
  await expect(contact).toBeVisible();
  await contact.click();
  await page.locator('#classroom-private-input').fill('未发送的一对一草稿');
  await page.locator('#cw-tasks-preview').getByRole('button', { name: '历史作业与考试', exact: true }).click();
  await expect(page.locator('.cw-dialog')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('#classroom-private-input')).toHaveValue('未发送的一对一草稿');
  await page.locator('[data-classroom-message-tab="broadcast"]').click();
  await expect(page.locator('#chat-input')).toHaveValue('未发送的公共讨论草稿');
  await expect(page.locator('#chat-quote-preview')).toHaveText(quote, { useInnerText: true });
  await expect(page.locator('#chat-attachment-preview-row .chat-attachment-preview-card')).toHaveCount(1);
  expect(await messages.evaluate(node => node.scrollTop)).toBe(scroll);
  for (const width of [1366, 390, 320]) {
    await page.setViewportSize({ width, height: 844 });
    const send = page.locator('#chat-form button[type="submit"]');
    await send.scrollIntoViewIfNeeded();
    const hit = await send.evaluate(node => {
      const box = node.getBoundingClientRect();
      const target = document.elementFromPoint(box.x+box.width/2, box.y+box.height/2);
      return target === node || node.contains(target);
    });
    expect(hit).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width+1);
  }
});

test('lesson drag only browses while keyboard activation opens complete detail with responsive compact actions', async ({ page }) => {
  await loginStudent(page, fixture());
  await page.goto(`/classroom/${fixture().classOfferingId}`);
  await waitForClassroomControls(page);
  const rail = page.locator('#teachingTimelineScroll');
  const selected = rail.locator('[aria-pressed="true"]');
  const initial = await selected.getAttribute('data-session-id');
  const box = await rail.boundingBox();
  await page.mouse.move(box!.x+box!.width*.7, box!.y+50);
  await page.mouse.down();
  await page.mouse.move(box!.x+box!.width*.3, box!.y+50, { steps: 12 });
  await page.mouse.up();
  await expect(page.locator('.cw-dialog')).toBeHidden();
  expect(await selected.getAttribute('data-session-id')).toBe(initial);
  expect(await rail.evaluate(node => node.scrollLeft)).toBeGreaterThan(0);
  const card = rail.locator(`[data-session-id="${fixture().visualSessionIds[1]}"]`);
  await card.focus();
  await page.keyboard.press('Enter');
  await expect(page.locator('.cw-dialog')).toContainText('核对长说明末行可读。');
  await expect(page.locator('.cw-dialog')).toContainText('五合校区');
  for (const width of [1440, 1024, 390, 320]) {
    await page.setViewportSize({ width, height: 844 });
    const dialog = page.locator('.cw-dialog');
    await expect(dialog).toBeInViewport();
    expect(await dialog.evaluate(node => node.scrollWidth-node.clientWidth)).toBeLessThanOrEqual(1);
    const action = page.locator('#teachingSessionOpenMaterialBtn');
    await action.scrollIntoViewIfNeeded();
    await expect(action).toBeInViewport();
  }
  await page.keyboard.press('Escape');
  await expect(card).toBeFocused();
});

test('student API scope and concurrent read latency are measured on the isolated application', async ({ page }, testInfo) => {
  const f = fixture();
  await loginStudent(page, f);
  const overview = await (await page.request.get('/api/dashboard/course-schedule/overview')).json();
  expect(overview.overview.authorized_courses.some((course: { id: number }) => course.id === f.otherClassOfferingId)).toBe(false);
  const denied = await page.request.get(`/api/classrooms/${f.otherClassOfferingId}/learning-materials?session_id=0&generate_blurbs=false`);
  expect([403, 404]).toContain(denied.status());
  const results = [];
  for (const endpoint of [
    '/api/dashboard/course-schedule/overview',
    '/api/dashboard/workspace?limit=20',
    `/api/classrooms/${f.classOfferingId}/learning-materials?session_id=${f.visualSessionIds[2]}&generate_blurbs=false`,
    `/api/classrooms/${f.classOfferingId}/materials`,
    '/api/profile/ui-preferences',
  ]) {
    const samples: number[] = [];
    for (let batch = 0; batch < 5; batch++) {
      await Promise.all(Array.from({ length: 4 }, async () => {
        const started = performance.now();
        const response = await page.request.get(endpoint);
        await response.body();
        samples.push(performance.now()-started);
        expect(response.status()).toBe(200);
      }));
    }
    samples.sort((a, b) => a-b);
    results.push({ endpoint, samples: samples.length, concurrent: 4, p50_ms: Math.round(samples[9]), p95_ms: Math.round(samples[18]), max_ms: Math.round(samples[19]), errors: 0 });
  }
  await testInfo.attach('isolated-http-read-latency', { body: JSON.stringify({ scope: 'local synthetic fixture; not production capacity or INP', results }, null, 2), contentType: 'application/json' });
});

test('classroom document library preserves task selection and previews a handout on a narrow screen', async ({ page }, testInfo) => {
  const f = fixture();
  await page.setViewportSize({ width: 390, height: 844 });
  await loginStudent(page, f);
  await page.goto(`/classroom/${f.classOfferingId}`);
  const tasks = page.getByRole('tab', { name: '作业与考试', exact: true });
  const documents = page.getByRole('tab', { name: '材料与文档', exact: true });
  await expect(tasks).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByRole('button', { name: '历史作业与考试' })).toBeVisible();
  const taskList = await page.locator('#cw-tasks-preview .cw-task-title').allTextContents();
  await tasks.focus();
  await page.keyboard.press('ArrowRight');
  await expect(documents).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(documents).toHaveAttribute('aria-selected', 'true');
  const library = page.locator('#classroom-material-collection');
  const card = library.locator(`.mcard[data-id="${f.visualMaterialIds[0]}"]`);
  await expect(card).toContainText('协议分层学习讲义');
  await expect(library.locator('#classroom-materials-upload')).toHaveCount(0);
  expect(await library.evaluate(node => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(1);
  await testInfo.attach('classroom-documents-mobile', { body: await library.screenshot(), contentType: 'image/png' });
  const opened = page.waitForEvent('popup');
  await card.getByRole('link', { name: '预览' }).click();
  const reader = await opened;
  await expect(reader.getByText('这是第三版真实阅读验证使用的合成材料。', { exact: false }).first()).toBeVisible();
  const closed = reader.waitForEvent('close');
  await reader.getByRole('button', { name: '返回课堂文档' }).click();
  await closed;
  await expect(documents).toHaveAttribute('aria-selected', 'true');
  await tasks.click();
  await expect(page.getByRole('button', { name: '历史作业与考试' })).toBeVisible();
  expect(await page.locator('#cw-tasks-preview .cw-task-title').allTextContents()).toEqual(taskList);
});

test('classroom document library publishes a teacher upload only to this class and withdraws direct reading', async ({ page, browser }) => {
  const f = fixture();
  await loginTeacher(page, f);
  await page.goto(`/classroom/${f.classOfferingId}`);
  const documents = page.getByRole('tab', { name: '材料与文档', exact: true });
  await documents.click();
  await expect(documents).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('#classroom-materials-upload')).toBeVisible();
  await page.locator('#classroom-materials-upload').click();
  const filename = `课堂上传验证-${Date.now()}.md`;
  await page.locator('#classroom-materials-files').setInputFiles({
    name: filename, mimeType: 'text/markdown', buffer: Buffer.from('# 课堂授权验证\n\n合成文档。'),
  });
  const uploaded = page.waitForResponse(response => response.url().endsWith('/documents/import') && response.request().method() === 'POST');
  await page.locator('#classroom-materials-upload-submit').click();
  expect((await uploaded).ok()).toBe(true);
  const teacherCard = page.locator('#classroom-materials-list .mcard').filter({ hasText: filename });
  await expect(teacherCard).toHaveCount(1);
  const materialId = await teacherCard.getAttribute('data-id');
  const context = await browser.newContext({ baseURL: new URL(page.url()).origin });
  try {
    const student = await context.newPage();
    await loginStudent(student, f);
    await student.goto(`/classroom/${f.classOfferingId}`);
    await student.getByRole('tab', { name: '材料与文档', exact: true }).click();
    const card = student.locator(`#classroom-materials-list .mcard[data-id="${materialId}"]`);
    await expect(card).toContainText(filename);
    expect((await context.request.get(`/materials/download/${materialId}`)).status()).toBe(200);
    expect((await context.request.get(`/api/classrooms/${f.otherClassOfferingId}/materials`)).status()).toBe(403);
    const withdrawn = await page.request.post(`/api/materials/${materialId}/assign`, { data: { class_offering_ids: [] } });
    expect(withdrawn.status()).toBe(200);
    await student.locator('#classroom-materials-refresh-btn').click();
    await expect(card).toHaveCount(0);
    expect((await context.request.get(`/materials/download/${materialId}`, { maxRedirects: 0 })).status()).toBe(303);
  } finally { await context.close(); }
});

test('classroom document library navigates folders with Back and Up for teachers and students', async ({ page, browser }) => {
  const f = fixture();
  await loginTeacher(page, f);
  const folderName = `课堂导航验证-${Date.now()}`;
  const root = await page.request.post('/api/materials/folders', { data: { name: folderName } });
  expect(root.ok()).toBe(true);
  const rootId = (await root.json()).material.id;
  const nested = await page.request.post('/api/materials/folders', { data: { name: '子目录', parent_id: rootId } });
  expect(nested.ok()).toBe(true);
  const nestedId = (await nested.json()).material.id;
  const assigned = await page.request.post(`/api/materials/${rootId}/assign`, { data: { class_offering_ids: [f.classOfferingId] } });
  expect(assigned.ok()).toBe(true);

  const studentContext = await browser.newContext({ baseURL: new URL(page.url()).origin });
  try {
    const student = await studentContext.newPage();
    await loginStudent(student, f);
    for (const classroom of [page, student]) {
      await classroom.goto(`/classroom/${f.classOfferingId}`);
      await classroom.getByRole('tab', { name: '材料与文档', exact: true }).click();
      const library = classroom.locator('#classroom-material-collection');
      const back = library.getByRole('button', { name: '返回', exact: true });
      const up = library.getByRole('button', { name: '上一级', exact: true });
      const breadcrumbs = library.getByRole('navigation', { name: '当前材料目录' });
      const openFolder = (id: number) =>
        library.locator(`.mcard[data-id="${id}"]`).getByRole('button', { name: '打开文件夹' });

      await expect(breadcrumbs).toHaveText('课堂文档库');
      await expect(back).toBeDisabled();
      await expect(up).toBeDisabled();
      await openFolder(rootId).click();
      await expect(breadcrumbs).toContainText(folderName);
      await openFolder(nestedId).click();
      await expect(breadcrumbs).toContainText('子目录');

      await up.click();
      await expect(breadcrumbs).not.toContainText('子目录');
      await expect(openFolder(nestedId)).toBeVisible();
      await back.press('Enter');
      await expect(breadcrumbs).toContainText('子目录');
      await back.click();
      await expect(openFolder(nestedId)).toBeVisible();
      await back.click();
      await expect(breadcrumbs).toHaveText('课堂文档库');
      await expect(back).toBeDisabled();
      await expect(up).toBeDisabled();
    }
  } finally { await studentContext.close(); }
});

test('classroom document library reuses content, pages, edits and moves documents', async ({ page }, testInfo) => {
  test.setTimeout(120000);
  const f = fixture();
  const tag = '资料' + Date.now();
  const payload = Buffer.from(tag.repeat(90));
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await loginTeacher(page, f);
  await page.goto(`/classroom/${f.classOfferingId}`);
  await page.getByRole('tab', { name: '材料与文档', exact: true }).click();
  const click = (key: string) => page.locator('#classroom-materials-' + key).click();
  const dialog = page.locator('#cd-dialog');
  const act = (name: string) => dialog.getByRole('button', { name, exact: true }).click();
  const rows = page.locator('#classroom-materials-list .mcard');
  const search = page.locator('#cd-query');
  const upload = async (count: number, start: number) => {
    await click('upload');
    await page.locator('#classroom-materials-files').setInputFiles(Array.from({ length: count }, (_, i) => ({
      name: tag + '-' + (start + i) + '.txt', mimeType: 'text/plain', buffer: payload,
    })));
    await page.evaluate(() => {
      const send = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.send = function (body) {
        if (body instanceof FormData && body.has('manifest')) {
          document.body.dataset.transmittedFiles = String(body.getAll('files').length);
          XMLHttpRequest.prototype.send = send;
        }
        return send.call(this, body);
      };
    });
    const sent = page.waitForResponse(r => r.url().endsWith('/documents/import'));
    await click('upload-submit');
    expect((await sent).ok()).toBe(true);
    await expect(page.locator('body')).toHaveAttribute('data-transmitted-files', start === 1 ? '1' : '0');
    await expect(dialog).toBeHidden();
  };
  await upload(21, 1);
  await upload(1, 22);
  await search.fill(tag);
  await expect(rows).toHaveCount(20);
  await click('next');
  await expect(rows).toHaveCount(2);
  await click('prev');
  await click('view');
  await expect(rows).toHaveCount(10);
  await expect(rows.first().locator('.mcard__paper .mcard__actions')).toBeVisible();
  await testInfo.attach('cards', { body: await page.locator('#classroom-material-collection').screenshot(), contentType: 'image/png' });
  await click('edit');
  await rows.first().locator('input').check();
  await click('next');
  await rows.first().locator('input').check();
  await expect(page.locator('#classroom-materials-selection-count')).toHaveText('2');
  await click('mkdir');
  const folder = tag + '目录';
  await dialog.locator('input').fill(folder);
  await act('保存');
  await expect(dialog).toBeHidden();
  await click('move');
  await act('进入 ' + folder);
  await act('移动到这里');
  await expect(dialog).toBeHidden();
  await click('edit');
  await search.fill(folder);
  await rows.first().locator('[data-action="explore"]').first().click();
  await expect(rows).toHaveCount(2);
  await rows.first().locator('[data-action="manage"]').click();
  await act('修改简介');
  await dialog.locator('textarea').fill('网络实验报告');
  await act('保存');
  await expect(rows.first()).toContainText('网络实验报告');
  await search.fill('网报告');
  await expect(rows).toHaveCount(1);
  await click('edit');
  await rows.first().locator('input').check();
  await click('lift');
  await act('移动到这里');
  await expect(rows).toHaveCount(0);
  await search.clear();
  await click('edit');
  await rows.first().locator('[data-action="manage"]').click();
  await act('重命名');
  await dialog.locator('input').fill('重命名.txt');
  await act('保存');
  await expect(rows.first()).toContainText('重命名.txt');
  await rows.first().locator('[data-action="manage"]').click();
  await act('删除');
  await act('永久删除并解除关联');
  await expect(rows).toHaveCount(0);
  expect(errors).toEqual([]);
});


test('classroom document library retains pasted files on failure and supports nested upload', async ({ page }, testInfo) => {
  const f = fixture();
  const tag = '粘贴验证' + Date.now();
  await loginTeacher(page, f);
  const result = await page.request.post('/api/materials/folders', { data: { name: tag, class_offering_id: f.classOfferingId } });
  expect(result.ok()).toBeTruthy();
  const folder = (await result.json()).material;
  await page.goto(`/classroom/${f.classOfferingId}`);
  await page.getByRole('tab', { name: '材料与文档', exact: true }).click();
  const library = page.locator('#classroom-material-collection');
  await library.locator('#cd-query').fill(tag);
  await library.locator(`.mcard[data-id="${folder.id}"] [data-action="explore"]`).first().click();
  await expect(library.locator('nav')).toContainText(tag);
  await expect(library.locator('#classroom-materials-upload')).toBeVisible();
  await page.evaluate(name => {
    const data = new DataTransfer();
    data.items.add(new File([name], name + '.txt', { type: 'text/plain' }));
    document.body.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true }));
  }, tag);
  await expect(page.locator('#cd-queue')).toContainText(tag);
  await expect(page.locator('#cd-clone')).toBeHidden();
  await page.route('**/documents/import', route => route.fulfill({ status: 503, json: { detail: '合成错误，重试' } }), { times: 1 });
  const send = page.locator('#classroom-materials-upload-submit');
  await send.click();
  await expect(page.locator('#cd-status')).toContainText('合成错误');
  await expect(page.locator('#cd-queue')).toContainText(tag);
  await send.click();
  await expect(library.locator('.mcard')).toContainText(tag);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(library.locator('[data-action=manage]')).toBeVisible();
  expect(await library.evaluate(node => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(1);
  await testInfo.attach('teacher-narrow', { body: await library.screenshot(), contentType: 'image/png' });
  await library.locator('#classroom-materials-up-btn').click();
  await expect(library.locator('nav')).toHaveText('课堂文档库');
  await library.locator('#cd-query').fill(tag);
  await expect(library.locator('.mcard')).toHaveCount(1);
});
