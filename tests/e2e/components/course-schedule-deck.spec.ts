import { test, expect, type Page } from '@playwright/test';
import { serveScheduleModule, settleScheduleMotion } from './schedule-fixture-modules';

test('read-only lesson callback uses native controls and disables the extra expanded layer', async ({ page }) => {
  await page.route('http://schedule.test/**', async route => {
    if (await serveScheduleModule(route)) return;
    await route.fulfill({ contentType: 'text/html', body: `<!doctype html><html lang="zh-CN"><meta charset="utf-8">
      <link rel="stylesheet" href="/schedule-tokens.css"><div id="deck"></div><script type="module">
      import { createScheduleDeck } from '/deck.js';
      window.details = []; window.navigations = [];
      window.deck = createScheduleDeck(document.getElementById('deck'), {
        allowExpand: false,
        onNavigate: value => window.navigations.push(value),
        onLessonClick: (lesson, context) => window.details.push({id:lesson.id, week:context.week.week_index, native:context.trigger.tagName})
      });
      window.deck.setOverview({selected_term:{label:'合成学期'},section_range:{min:1,max:11},weeks:[1,2].map(week=>({
        week_index:week,label:'第'+week+'周',lessons:[{id:'detail-'+week,course_name:'查询课程'+week,
          weekday:1,sections:[2,3],class_label:'合成班',classroom_url:'/must-not-navigate'}]
      }))});
      </script></html>` });
  });
  await page.goto('http://schedule.test/');
  const lesson = page.locator('[data-csd-lesson-detail]');
  await expect(lesson).toHaveCount(1);
  await lesson.click();
  await expect.poll(() => page.evaluate(() => (window as any).details)).toEqual([{ id: 'detail-1', week: 1, native: 'BUTTON' }]);
  await lesson.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).details.length)).toBe(2);
  await page.locator('[data-csd-next]').click();
  await page.locator('[data-csd-lesson-detail]').press('Space');
  await expect.poll(() => page.evaluate(() => (window as any).details.at(-1))).toEqual({ id: 'detail-2', week: 2, native: 'BUTTON' });
  await page.locator('[data-csd-stage]').focus();
  await page.keyboard.press('Enter');
  await page.evaluate(() => (window as any).deck.openExpanded());
  await expect(page.locator('.cs-expand')).toBeHidden();
  expect(await page.evaluate(() => (window as any).navigations)).toEqual([]);
  await page.evaluate(() => (window as any).deck.destroy());
  await expect(page.locator('.cs-expand')).toHaveCount(0);
  await expect(page.locator('[data-csd-lesson-detail]')).toHaveCount(0);
});

const classes = Array.from({ length: 8 }, (_, index) => `人工智能260${index + 1}班（专升本）`).join(' · ');

test.describe('school time zone', () => {
  test.use({ timezoneId: 'Pacific/Honolulu' });
  test('today column follows Shanghai even when the browser is on the previous day', async ({ page }) => {
    await page.clock.setFixedTime(new Date('2026-10-20T01:00:00Z'));
    await mountDeck(page);
    expect(await page.evaluate(() => new Date().getDay())).toBe(1);
    await expect(page.locator('.cs-card.is-active .cs-grid__day--today')).toHaveText('周二');
    await expect(page.locator('.cs-expand .cs-grid__day--today')).toHaveText('周二今天');
  });
});

async function mountDeck(page: Page) {
  await page.route('http://schedule.test/**', async route => {
    if (await serveScheduleModule(route)) return;
    await route.fulfill({ contentType: 'text/html', body: `<!doctype html><html lang="zh-CN">
      <meta charset="utf-8"><link rel="stylesheet" href="/schedule-tokens.css"><style>body{margin:24px;font-family:Arial,sans-serif}*{box-sizing:border-box}</style>
      <button id="before">页面入口</button><div id="deck"></div><script type="module">
      import { createScheduleDeck } from '/deck.js';
      window.navigations = [];
      window.deck = createScheduleDeck(document.getElementById('deck'), {
        onNavigate: url => window.navigations.push(url)
      });
      const lesson = (name, weekday, sections, classLabel, url) => ({course_name:name,
        weekday,sections,class_label:classLabel,classroom:'知新楼B416-1',
        classroom_short:'知新楼B416-1',session_no:2,session_total:32,classroom_url:url});
      window.deck.setOverview({ selected_term:{label:'2026-2027第一学期'}, section_range:{min:1,max:11},
        filters:{course_options:['短课程','长课程','超长课程','待匹配课程']},weeks:[
        {week_index:1,label:'第1周',is_current:true,lesson_count:4,total_hours:8,lessons:[
          lesson('短课程',1,[2,3],'计算机2601班','/classroom/1'),
          lesson('长课程',7,[8,9],${JSON.stringify(classes)},'/classroom/2'),
          lesson('超长课程',7,[10,11],${JSON.stringify(classes.repeat(10))},'/classroom/3'),
          lesson('待匹配课程',4,[4,5],'计算机2601班','')
        ]}, ...Array.from({length:7}, (_,index) => ({week_index:index+2,label:'第'+(index+2)+'周',lesson_count:0,total_hours:0,lessons:[]}))]});
      </script></html>` });
  });
  await page.goto('http://schedule.test/');
  await page.locator('.cs-card.is-active').click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await settleScheduleMotion(page);
}

async function previewMetrics(page: Page) {
  const active = page.locator('.cs-lesson--cell.is-preview:not(.is-preview-closing)');
  await expect(active).toHaveAttribute('data-preview-state', 'open');
  return active.evaluate(cell => {
    const rect = cell.getBoundingClientRect();
    const body = cell.closest('.cs-expand__body')!.getBoundingClientRect();
    const footer = cell.querySelector('.cs-lesson__footer')!.getBoundingClientRect();
    const lines = [...cell.children].map(line => ({
      height: line.getBoundingClientRect().height,
      scrollHeight: line.scrollHeight,
    }));
    return { width: rect.width, height: rect.height, left: rect.left, right: rect.right,
      top: rect.top, bottom: rect.bottom, bodyLeft: body.left, bodyRight: body.right,
      bodyTop: body.top, bodyBottom: body.bottom, clientHeight: cell.clientHeight,
      scrollHeight: cell.scrollHeight, scrollTop: cell.scrollTop, bottomGap: rect.bottom - footer.bottom, lines };
  });
}

function expectContained(metrics: Awaited<ReturnType<typeof previewMetrics>>) {
  expect(metrics.left).toBeGreaterThanOrEqual(metrics.bodyLeft + 10);
  expect(metrics.right).toBeLessThanOrEqual(metrics.bodyRight - 10);
  expect(metrics.top).toBeGreaterThanOrEqual(metrics.bodyTop + 10);
  expect(metrics.bottom).toBeLessThanOrEqual(metrics.bodyBottom - 10);
  for (const line of metrics.lines) expect(line.height).toBeGreaterThanOrEqual(line.scrollHeight - 1);
}

test('populated 3D stacks stay inside their canvas on narrow screens without clipping navigation', async ({ page }) => {
  await mountDeck(page);
  await page.keyboard.press('Escape');
  for (const width of [1440, 1024, 390]) {
    await page.setViewportSize({ width, height: 980 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    for (const control of ['[data-csd-next]', '[data-csd-slider]']) {
      await expect(page.locator(control)).toBeVisible();
      const box = await page.locator(control).boundingBox();
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(width);
    }
  }
  await page.locator('.cs-card.is-active').click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.getByRole('link', { name: /^长课程/ }).focus();
  expectContained(await previewMetrics(page));
});

test('short courses stay compact while long Sunday cards wrap completely inside the timetable', async ({ page }, testInfo) => {
  await mountDeck(page);
  await page.getByRole('link', { name: /^短课程/ }).hover();
  const short = await previewMetrics(page);
  expectContained(short);
  expect(short.scrollHeight).toBeLessThanOrEqual(short.clientHeight + 1);
  expect(short.bottomGap, 'short preview ends after its content and padding').toBeLessThanOrEqual(18);
  expect(short.height).toBeLessThan(250);
  await page.screenshot({ path: testInfo.outputPath('short-course.png') });
  await page.getByRole('link', { name: /^长课程/ }).hover();
  const long = await previewMetrics(page);
  expectContained(long);
  expect(long.width).toBeCloseTo(short.width, 0);
  expect(long.height, 'additional classes grow the content, not the slot ratio').toBeGreaterThan(short.height + 20);
  expect(long.bottomGap).toBeLessThanOrEqual(18);
  expect(long.scrollHeight).toBeLessThanOrEqual(long.clientHeight + 1);
  await page.screenshot({ path: testInfo.outputPath('long-course.png') });
  await testInfo.attach('content-dimensions', { body: JSON.stringify({ short, long }, null, 2), contentType: 'application/json' });
  const card = page.locator('.cs-lesson--cell.is-preview');
  await page.mouse.move(long.left + 12, long.top + 12);
  await expect(card).toHaveCount(1);
  await card.click();
  await expect.poll(() => page.evaluate(() => (window as any).navigations)).toEqual(['/classroom/2']);
});

test('exceptionally long cards scroll internally, retain the week, and reflow on viewport changes', async ({ page }) => {
  await mountDeck(page);
  await page.getByRole('link', { name: /^超长课程/ }).hover();
  const metrics = await previewMetrics(page);
  expectContained(metrics);
  expect(metrics.scrollHeight).toBeGreaterThan(metrics.clientHeight);
  await page.mouse.move(metrics.left + metrics.width / 2, metrics.top + metrics.height / 2);
  await page.mouse.wheel(0, 350);
  await expect.poll(async () => (await previewMetrics(page)).scrollTop).toBeGreaterThan(0);
  await expect(page.locator('[data-csd-expand-title]')).toHaveText('第1周（本周）');
  // Keep keyboard focus when resizing; a pointer left outside the new viewport
  // correctly dismisses an unfocused hover preview.
  await page.locator('.cs-lesson--cell.is-preview').focus();
  await page.setViewportSize({ width: 768, height: 700 });
  await expect.poll(async () => {
    const next = await previewMetrics(page);
    return next.right <= next.bodyRight - 10 && next.bottom <= next.bodyBottom - 10;
  }).toBe(true);
  expectContained(await previewMetrics(page));
});

test('keyboard access opens details, Escape dismisses in order, and closed dialogs leave the focus order', async ({ page }) => {
  await mountDeck(page);
  await expect(page.locator('[data-csd-expand-close]')).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(page.locator('.cs-lesson--cell.is-preview')).toContainText('短课程');
  await page.keyboard.press('Escape');
  await expect(page.locator('.cs-lesson--cell.is-preview')).toHaveCount(0);
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.keyboard.press('Tab');
  await expect(page.locator('.cs-lesson--cell.is-preview')).toContainText('长课程');
  await page.keyboard.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).navigations)).toEqual(['/classroom/2']);
  await page.keyboard.press('Escape');
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.locator('[data-csd-stage]')).toBeFocused();
  await expect(page.locator('.cs-expand')).toHaveAttribute('hidden', '');
});

test('unmatched courses support focus preview and scrolling without switching weeks', async ({ page }) => {
  await mountDeck(page);
  const card = page.locator('.cs-lesson--cell').filter({ has: page.getByText('待匹配课程', { exact: true }) });
  await card.focus();
  expectContained(await previewMetrics(page));
  await card.hover();
  await page.mouse.wheel(0, 150);
  await expect(page.locator('[data-csd-expand-title]')).toHaveText('第1周（本周）');
});

test('preview dimensions animate both ways without moving the slot or replacing the course link', async ({ page }) => {
  await mountDeck(page);
  await page.mouse.move(2, 2);
  const metrics = await page.getByRole('link', { name: /^长课程/ }).evaluate(async cell => {
    const slot = cell.parentElement!;
    const body = cell.closest('.cs-expand__body')!;
    const initialSlot = slot.getBoundingClientRect().toJSON();
    const box = () => {
      const rect = cell.getBoundingClientRect();
      const bounds = body.getBoundingClientRect();
      const transform = new DOMMatrixReadOnly(getComputedStyle(cell).transform);
      return { width: rect.width, height: rect.height, x: rect.x, y: rect.y,
        scaleX: transform.a, scaleY: transform.d,
        textVisible: Number(getComputedStyle(cell.querySelector('.cs-lesson__main')!).opacity) > 0,
        animatesHeight: cell.getAnimations().some(a => (a.effect as KeyframeEffect).getKeyframes().some(k => 'height' in k)),
        contained: rect.left >= bounds.left + 10 && rect.right <= bounds.right - 10
          && rect.top >= bounds.top + 10 && rect.bottom <= bounds.bottom - 10 };
    };
    const sample = async () => {
      const frames = [box()];
      while (cell.matches('.is-preview-moving,[data-preview-state="opening"],[data-preview-state="closing"]') || cell.getAnimations({ subtree: true }).some(animation => animation.playState === 'running')) {
        await new Promise(requestAnimationFrame);
        frames.push(box());
      }
      return frames;
    };
    const before = box();
    (cell as HTMLElement).focus();
    const opening = await sample();
    const expanded = box();
    (document.querySelector('[data-csd-expand-close]') as HTMLElement).focus();
    const closing = await sample();
    return { before, expanded, opening, closing, initialSlot,
      finalSlot: slot.getBoundingClientRect().toJSON(), sameLink: cell.isConnected && slot.firstElementChild === cell };
  });
  expect(metrics.sameLink).toBe(true);
  expect(metrics.finalSlot).toEqual(metrics.initialSlot);
  expect(metrics.opening.length).toBeGreaterThan(3);
  expect(metrics.closing.length).toBeGreaterThan(3);
  expect(Math.abs(metrics.opening[0].width - metrics.before.width)).toBeLessThan(1);
  expect(Math.abs(metrics.closing[0].width - metrics.expanded.width)).toBeLessThan(1);
  expect(metrics.opening.some(frame => frame.width > metrics.before.width + 5 && frame.width < metrics.expanded.width - 5)).toBe(true);
  expect(metrics.closing.some(frame => frame.width > metrics.before.width + 5 && frame.width < metrics.expanded.width - 5)).toBe(true);
  expect(metrics.opening.every(frame => frame.contained)).toBe(true);
  expect(metrics.closing.every(frame => frame.contained)).toBe(true);
  for (const frame of [...metrics.opening, ...metrics.closing]) {
    expect(frame.animatesHeight).toBe(false);
    if (frame.textVisible) expect(frame.scaleX, 'visible text is never stretched').toBeCloseTo(frame.scaleY, 5);
  }
  expect(metrics.closing.at(-1)!.width).toBeCloseTo(metrics.before.width, 0);
  expect(metrics.closing.at(-1)!.height).toBeCloseTo(metrics.before.height, 0);
});

test('a tall original lesson slot does not force whitespace into its short preview', async ({ page }) => {
  await mountDeck(page);
  const card = page.getByRole('link', { name: /^短课程/ });
  await card.locator('..').evaluate(slot => { (slot as HTMLElement).style.height = '310px'; });
  await card.focus();
  const metrics = await previewMetrics(page);
  expectContained(metrics);
  expect(metrics.height).toBeLessThan(250);
  expect(metrics.bottomGap).toBeLessThanOrEqual(18);
  await page.getByRole('button', { name: '返回 3D 视图' }).focus();
  await settleScheduleMotion(page);
  expect((await card.boundingBox())!.height).toBeCloseTo(310, 0);
});

test('interrupting a preview reverses from its current frame and switching courses leaves no stale motion', async ({ page }) => {
  await mountDeck(page);
  await page.mouse.move(2, 2);
  const result = await page.evaluate(async () => {
    const cells = [...document.querySelectorAll<HTMLElement>('.cs-lesson--cell')];
    const first = cells.find(cell => cell.querySelector('strong')?.textContent === '长课程')!;
    const second = cells.find(cell => cell.querySelector('strong')?.textContent === '短课程')!;
    const close = document.querySelector<HTMLElement>('[data-csd-expand-close]')!;
    const width = () => first.getBoundingClientRect().width;
    const frames = async (count: number) => { for (let i = 0; i < count; i += 1) await new Promise(requestAnimationFrame); };
    first.focus();
    await frames(4);
    const beforeReverse = width();
    close.focus();
    const afterReverse = width();
    await frames(2);
    const beforeReopen = width();
    first.focus();
    const afterReopen = width();
    await frames(2);
    second.focus();
    for (let i = 0; i < 100 && cells.some(cell => cell.matches('.is-preview-moving,[data-preview-state="opening"],[data-preview-state="closing"]')); i++) await frames(1);
    return { beforeReverse, afterReverse, beforeReopen, afterReopen,
      firstWidth: width(), slotWidth: first.parentElement!.getBoundingClientRect().width,
      states: cells.map(cell => cell.dataset.previewState || ''),
      sameLinks: cells.every(cell => cell.isConnected && cell.parentElement!.firstElementChild === cell),
      staleAnimations: cells.flatMap(cell => cell.getAnimations()).length,
      closingCount: document.querySelectorAll('.is-preview-closing').length };
  });
  expect(Math.abs(result.afterReverse - result.beforeReverse)).toBeLessThan(1);
  expect(Math.abs(result.afterReopen - result.beforeReopen)).toBeLessThan(1);
  expect(result.beforeReopen).toBeLessThan(result.beforeReverse);
  expect(result.firstWidth).toBeCloseTo(result.slotWidth, 0);
  expect(result.states.filter(state => state === 'open')).toHaveLength(1);
  expect(result.sameLinks).toBe(true);
  expect(result.staleAnimations).toBe(0);
  expect(result.closingCount).toBe(0);
  await page.getByRole('link', { name: /^短课程/ }).press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).navigations)).toEqual(['/classroom/1']);
});

test('expanded view finishes its full exit and reopening during exit preserves the current transform and links', async ({ page }) => {
  await mountDeck(page);
  const reopening = await page.evaluate(async () => {
    const overlay = document.querySelector<HTMLElement>('.cs-expand')!;
    const panel = document.querySelector<HTMLElement>('.cs-expand__card')!;
    const link = panel.querySelector('.cs-lesson--cell');
    (document.querySelector('[data-csd-expand-close]') as HTMLButtonElement).click();
    for (let i = 0; i < 4; i += 1) await new Promise(requestAnimationFrame);
    const before = panel.getBoundingClientRect().width;
    (window as any).deck.openExpanded();
    const after = panel.getBoundingClientRect().width;
    await Promise.allSettled(overlay.getAnimations({ subtree: true }).map(animation => animation.finished));
    return { before, after, hidden: overlay.hidden, inert: overlay.inert,
      sameLink: link === panel.querySelector('.cs-lesson--cell'), focused: document.activeElement?.hasAttribute('data-csd-expand-close') };
  });
  expect(Math.abs(reopening.after - reopening.before)).toBeLessThan(1);
  expect(reopening.hidden).toBe(false);
  expect(reopening.inert).toBe(false);
  expect(reopening.sameLink).toBe(true);
  expect(reopening.focused).toBe(true);
  const exit = await page.evaluate(async () => {
    const overlay = document.querySelector<HTMLElement>('.cs-expand')!;
    const panel = document.querySelector<HTMLElement>('.cs-expand__card')!;
    (document.querySelector('[data-csd-expand-close]') as HTMLButtonElement).click();
    const transform = panel.getAnimations().find(animation => (animation as CSSTransition).transitionProperty === 'transform')!;
    const duration = Number(transform.effect!.getComputedTiming().duration);
    // Hold a real CSS transition after the historical 260ms cutoff.
    transform.pause();
    transform.currentTime = duration - 20;
    await new Promise(resolve => setTimeout(resolve, 285));
    const stillVisible = !overlay.hidden;
    transform.finish();
    await Promise.allSettled(overlay.getAnimations({ subtree: true }).map(animation => animation.finished));
    await new Promise(requestAnimationFrame);
    return { duration, stillVisible, hidden: overlay.hidden, inert: overlay.inert,
      focused: document.activeElement?.hasAttribute('data-csd-stage') };
  });
  expect(exit.duration).toBeGreaterThan(260);
  expect(exit.stillVisible).toBe(true);
  expect(exit.hidden).toBe(true);
  expect(exit.inert).toBe(true);
  expect(exit.focused).toBe(true);
});

test('reduced motion keeps preview, navigation and focus restoration without pending animations', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await mountDeck(page);
  const card = page.getByRole('link', { name: /^长课程/ });
  await card.focus();
  expectContained(await previewMetrics(page));
  expect(await card.evaluate(cell => cell.getAnimations({ subtree: true }).length)).toBe(0);
  await card.press('Enter');
  await expect.poll(() => page.evaluate(() => (window as any).navigations)).toEqual(['/classroom/2']);
  await page.keyboard.press('Escape');
  await expect(card).not.toHaveClass(/is-preview/);
  await page.keyboard.press('Escape');
  await expect(page.locator('.cs-expand')).toHaveAttribute('hidden', '');
  await expect(page.locator('[data-csd-stage]')).toBeFocused();
});

test.describe('touch', () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });
  test('first tap reads the full course, second tap navigates', async ({ page }, testInfo) => {
    await mountDeck(page);
    const card = page.getByRole('link', { name: /^长课程/ });
    await card.tap();
    await expect(card).toHaveClass(/is-preview/);
    expectContained(await previewMetrics(page));
    await page.screenshot({ path: testInfo.outputPath('touch-course.png') });
    expect(await page.evaluate(() => (window as any).navigations)).toEqual([]);
    await card.tap();
    expect(await page.evaluate(() => (window as any).navigations)).toEqual(['/classroom/2']);
  });
});
