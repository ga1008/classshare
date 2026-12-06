import { expect, test } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

// Render the same Jinja partials and immutable assets as the route. Only the
// list data and fragment transport are synthetic so failures and races are deterministic.
const python = process.env.LQ_TEST_PYTHON || (process.platform === 'win32' ? 'venv/Scripts/python.exe' : 'venv/bin/python');
const fixture = JSON.parse(execFileSync(python, ['-c', String.raw`
import json
from pathlib import Path
from jinja2 import Environment, FileSystemLoader

env = Environment(loader=FileSystemLoader('templates'), autoescape=True)
assets = json.loads(Path('static/assets/manifest.json').read_text(encoding='utf-8'))['entries']
env.globals['asset_url'] = lambda key: '/static/' + assets[key]
papers = [dict(id=f'p{i:02}', title=f'试卷 {i:02}', assigned_count=1, can_manage=True, is_owned=True,
               tags_json=['甲' if i < 18 else '乙', f'主题{i:02}'], ai_gen_status='running' if i == 27 else '',
               ai_gen_task_id='fixture-task' if i == 27 else '', status='ready',
               ordinary_grade_usages=[dict(assignment_id=i + 1, assessment_kind='homework', assessment_kind_version=3)])
          for i in range(29)]
context = dict(papers=papers, initial_papers=papers[:12], exam_page_size=12, learning_stage_options=[])
parts = ['control_panel', 'board', 'modals', 'scripts']
page = ''.join(env.get_template(f'partials/exams/{name}.html').render(context) for name in parts)
cards = env.get_template('partials/exams/cards.html')
print(json.dumps(dict(page=page, cards={p['id']: cards.render(papers=[p]) for p in papers})))
`], { encoding: 'utf8', maxBuffer: 4 * 1024 * 1024 })) as {page: string, cards: Record<string, string>};

test('exam library keeps page size bounded and reconciles search, revoked cards and classification drafts', async ({ page }) => {
  const requests: string[][] = [];
  const errors: string[] = [];
  let failNext = false;
  let pauseNext: Promise<void> | undefined;
  const unavailable = new Set<string>();
  let patchGate: Promise<void> | undefined;
  let patchOutcome = 200;
  let savedKind = 'homework';
  let version = 3;
  let polledRemovedPaper = 0;
  page.on('pageerror', error => errors.push(error.message));
  await page.route('https://exam-library.test/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: '<!doctype html><meta charset="utf-8">' + fixture.page });
    if (url.pathname.startsWith('/static/assets/')) {
      const file = path.resolve('.' + url.pathname);
      expect(file.startsWith(path.resolve('static/assets') + path.sep)).toBeTruthy();
      return route.fulfill({ contentType: 'text/javascript', body: fs.readFileSync(file) });
    }
    if (url.pathname === '/api/assignments/1/assessment-kind') {
      if (route.request().method() === 'PATCH') {
        const request = route.request().postDataJSON();
        expect(request.expected_version).toBe(version);
        await patchGate;
        if (patchOutcome === 503) return route.fulfill({ status: 503, json: { detail: '稍后重试分类' } });
        if (patchOutcome === 409) {
          savedKind = 'final';
          version++;
          return route.fulfill({ status: 409, json: { detail: '分类冲突' } });
        }
        savedKind = request.assessment_kind;
        version++;
      }
      return route.fulfill({ json: { assignment_id: 1, assessment_kind: savedKind, assessment_kind_version: version } });
    }
    if (url.pathname === '/api/ai/exam/papers/generating') {
      return route.fulfill({ json: { status: 'success', papers: unavailable.has('p27') ? [] : [{ id: 'p27', ai_gen_status: 'running' }] } });
    }
    if (url.pathname === '/api/ai/exam/paper/p27/status') {
      polledRemovedPaper++;
      return route.fulfill({ status: 404, json: { detail: '试卷不存在' } });
    }
    if (url.pathname !== '/manage/library/exams/cards') throw new Error(`Unexpected request ${url.pathname}`);
    const ids = url.searchParams.getAll('id');
    requests.push(ids);
    const gate = pauseNext;
    pauseNext = undefined;
    if (gate) await gate;
    if (failNext) {
      failNext = false;
      return route.fulfill({ status: 503 });
    }
    return route.fulfill({ contentType: 'text/html', body: ids.filter(id => !unavailable.has(id)).map(id => fixture.cards[id]).join('') });
  });
  await page.goto('https://exam-library.test/');
  const cards = page.locator('#examsGrid .exam-card');
  await expect(cards).toHaveCount(12);
  await expect(page.locator('#examResultSummary')).toContainText('29 / 29');
  expect(requests).toEqual([]);
  await expect(page.locator('#tagFilterStrip button')).toHaveCount(12);
  await page.locator('#examAllTags').click();
  await expect(page.locator('#tagDropdownMenu input')).toHaveCount(31);
  await page.keyboard.press('Escape');

  const first = page.locator('#exam-card-p00');
  const select = first.locator('[data-assessment-kind-select]');
  await expect(select).toHaveCount(0);
  await first.locator('summary').click();
  await expect(select).toHaveAttribute('data-bound', '1');
  await select.selectOption('midterm', { force: true });
  await expect(first.locator('[data-assessment-kind-save]')).toBeEnabled();

  failNext = true;
  await page.locator('#examPageNext').click();
  await expect(page.locator('#examPageRetry')).toBeVisible();
  await expect(cards.first()).toBeHidden();
  await page.locator('#examPageRetry').click();
  await expect(cards.first()).toHaveAttribute('id', 'exam-card-p12');
  let resume!: () => void;
  pauseNext = new Promise<void>(resolve => { resume = resolve; });
  await page.locator('#examPageNext').click();
  await expect.poll(() => requests.at(-1)?.[0]).toBe('p24');
  await page.locator('#searchInput').fill('试卷 00');
  await expect(cards).toHaveCount(1);
  resume();
  await first.locator('summary').click();
  await expect(select).toHaveValue('midterm');
  await expect(first.locator('[data-assessment-kind-save]')).toBeEnabled();

  const save = first.locator('[data-assessment-kind-save]');
  for (const outcome of [503, 409, 200]) {
    patchOutcome = outcome;
    let release!: () => void;
    patchGate = new Promise<void>(resolve => { release = resolve; });
    await select.selectOption('midterm', { force: true });
    await save.click();
    await expect(select).toBeDisabled();
    await page.locator('#searchInput').fill('试卷 02');
    await expect(first).toHaveCount(0);
    await page.locator('#searchInput').fill('试卷 00');
    await first.locator('summary').click();
    await expect(select).toBeDisabled();
    await expect(save).toBeDisabled();
    release();
    await expect(select).toBeEnabled();
    if (outcome === 503) {
      await expect(save).toBeEnabled();
      await expect(first.locator('[data-assessment-kind-note]')).toContainText('稍后重试分类');
    } else {
      await expect(select).toHaveValue(savedKind);
      await expect(select).toHaveAttribute('data-version', String(version));
      await expect(save).toBeDisabled();
    }
  }

  unavailable.add('p28');
  await page.locator('#searchInput').fill('试卷 28');
  await expect(page.locator('#noResults')).toHaveClass(/visible/);
  await expect(page.locator('#examResultSummary')).toContainText('0 / 28');
  const stalled = await page.evaluate(async () => {
    const timeout = AbortSignal.timeout;
    const fetch = window.fetch;
    let calls = 0;
    let deadline = 0;
    try {
      AbortSignal.timeout = milliseconds => {
        deadline = milliseconds;
        return timeout.call(AbortSignal, 5);
      };
      window.fetch = (_input, options) => new Promise<Response>((_resolve, reject) => {
        calls++;
        options?.signal?.addEventListener('abort', () => reject(options.signal?.reason), { once: true });
      });
      await Promise.all([(window as any).pollGeneratingStatus(), (window as any).pollGeneratingStatus()]);
      return { calls, deadline };
    } finally {
      AbortSignal.timeout = timeout;
      window.fetch = fetch;
    }
  });
  expect(stalled).toEqual({ calls: 1, deadline: 15000 });
  unavailable.add('p27');
  await page.evaluate(() => (window as any).pollGeneratingStatus());
  await expect(page.locator('#examResultSummary')).toContainText('0 / 27');
  await page.evaluate(() => (window as any).pollGeneratingStatus());
  expect(polledRemovedPaper).toBe(1);
  expect(await page.evaluate('pollingInterval')).toBeNull();
  await page.locator('#searchInput').fill('');
  await page.locator('#groupModeSelect').selectOption('tag', { force: true });
  await expect(page.locator('.exam-group-meta').first()).toHaveText(/份试卷/);
  await page.locator('#examPageNext').click();
  await expect(cards).toHaveCount(12);
  expect(requests.every(ids => ids.length > 0 && ids.length <= 12)).toBeTruthy();
  expect(errors).toEqual([]);
});
