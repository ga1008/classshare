import { expect, test, type Page } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
const origin = 'https://comparison.test';
const manifest = process.env.ATTENDANCE_PRODUCTION_ASSETS === '1' ? JSON.parse(fs.readFileSync('static/assets/manifest.json', 'utf8')) : null;
const asset = (file: string) => '/static/' + (manifest ? manifest.entries[file] : file);
function localRow(id: number, overrides = {}) {
    return { name: '同学' + id, student_number: 'S00' + id, student_id: id, session_id: 12, round_id: 10, slot_revision: '1'.repeat(64), title: '网络课程', date: '2026-12-01',
        local_status: 'PRESENT' as string | null, online_status: null as string | null, revision: 1, different: true, uncertainty: null as string | null, ...overrides };
}
async function fixture(page: Page, person = false, resume = false, groupSize = 0, lesson: {unrecorded?: boolean, canEdit?: boolean} = {}) {
    const calls: any[] = [], errors: string[] = [];
    page.on('pageerror', e => errors.push(e.message));
    const rows = [
        localRow(1, { local_status: 'PENDING', online_status: 'ABSENT', uncertainty: 'activity_gap' }),
        localRow(2, { online_status: 'PRESENT', different: false }), localRow(3, { local_status: null, online_status: 'PRESENT' }),
        localRow(4, { local_status: 'PENDING', online_status: 'ABSENT', uncertainty: 'network_unknown' }),
    ];
    if (groupSize) {
        rows.splice(0, rows.length, ...Array.from({length:groupSize}, (_,index) => localRow(index+1, {
            local_status:'PENDING', online_status:'ABSENT', uncertainty:'activity_gap',
        })));
    }
    if (person)
        rows.forEach((row, i) => { row.session_id = i + 20; row.student_id = 1; row.name = '同学1'; row.title = '网络课程' + (i + 1); });
    if (lesson.unrecorded) rows.forEach(row => { row.local_status = null; row.uncertainty = null; });
    const policy = { mode: 'normal', revision: 1 };
    let job: any = resume ? { job_id: 9, action: 'restore', session_id: 12, state: 'running', total: 2, done: 0 } : null, polls = 0, failRefresh = false;
    await page.route(origin + '/**', async (route) => {
        const url = new URL(route.request().url()), p = url.pathname, method = route.request().method();
        if (p.startsWith('/api/')) {
            const body = route.request().postDataJSON() || {};
            calls.push({ p, method, body });
            if (p.endsWith('/jobs/active'))
                return route.fulfill({ json: { job: resume ? job : null } });
            const basisPath = p.match(/\/sessions\/(\d+)\/students\/(\d+)\/basis$/);
            if (basisPath) {
                const sid = Number(basisPath[1]), uid = Number(basisPath[2]);
                const current = rows.find(row => row.session_id === sid && row.student_id === uid);
                if (!current) return route.fulfill({status:404,json:{detail:'不在本课名单中。'}});
                const start = Date.parse('2026-12-01T08:00:00+08:00');
                return route.fulfill({json:{session_id:sid,student_id:uid,mode:'exceptional',applied_mode:'exceptional',
                    source:current.local_status === 'PENDING' ? 'automatic' : 'manual',uncertainty:current.uncertainty,
                    starts_at_ms:start,ends_at_ms:start+5400000,
                    observations:{login_count:1,first_login_ms:start,operation_count:2,matched_operation_count:2,
                        network_state:'matched',max_operation_gap_ms:1707000,operation_sources:['classroom_question'],
                        login_window_start_ms:start-600000,login_window_end_ms:start+600000,
                        logout_window_start_ms:start+4800000,logout_window_end_ms:start+6000000,logout_count:0},
                    leave:null,school:{state:'cached',status:current.online_status,stopped:true,at:'2026-12-01T09:45:00'}}});
            }
            if (method === 'GET' && /\/(students|sessions)\/\d+$/.test(p))
                return route.fulfill({ json: { session: { title: '网络课程', date: '2026-12-01', round_id:lesson.unrecorded ? null : 10 },
                    can_restore:lesson.canEdit,can_edit:lesson.canEdit,student: { name: '同学1', student_number: 'S001' }, policy, rows } });
            if (p.endsWith('/policy')) {
                policy.mode = body.mode;
                policy.revision++;
                return route.fulfill({ json: policy });
            }
            if (p.endsWith('/local')) {
                if (body.changes.some((change:any) => rows.find(row => row.student_id === change.student_id)?.revision !== change.revision))
                    return route.fulfill({status:409,json:{detail:'学生状态已变化，请刷新后重试。'}});
                for (const change of body.changes) {
                    const row = rows.find(row => row.student_id === change.student_id && p.endsWith('/sessions/' + row.session_id + '/local'))!;
                    row.local_status = change.status;
                    row.uncertainty = null;
                    row.different = row.local_status !== row.online_status;
                    row.revision++;
                }
                return route.fulfill({ json: { changed: body.changes.length } });
            }
            if (method === 'POST' && p.endsWith('/jobs')) {
                polls = 0;
                job = { ...body, job_id: 10, state: 'queued', done: 0, total: 2, problems: [] };
                return route.fulfill({ status: 202, json: job });
            }
            if (method === 'GET' && /\/jobs\/\d+$/.test(p)) {
                if (++polls === 1)
                    return route.fulfill({ json: { ...job, state: 'running', done: 1 } });
                if (failRefresh)
                    return route.fulfill({ json: { ...job, state: 'failed', problems: [{ session_id: 12, message: '学校连接超时。', state: 'failed' }] } });
                for (const row of rows.filter(row =>
                    (!job.student_id || row.student_id === job.student_id)
                    && (!job.student_ids?.length || job.student_ids.includes(row.student_id))
                    && (!job.session_id || row.session_id === job.session_id)
                    && (!job.session_ids?.length || job.session_ids.includes(row.session_id))
                )) {
                    if (job.action === 'pull')
                        row.local_status = row.online_status;
                    if (job.action === 'push')
                        row.online_status = row.local_status;
                    if (job.action === 'refresh')
                        row.online_status = 'PRESENT';
                    if (job.action === 'restore')
                        row.local_status = 'PRESENT';
                    row.uncertainty = null;
                    row.different = row.local_status !== row.online_status;
                }
                return route.fulfill({ json: { ...job, state: 'completed', done: 2, problems: [],
                    ...(job.action === 'restore' && job.student_id ? {counts:{restored:1}} : {}) } });
            }
            return route.fulfill({ status: 404, json: { detail: p } });
        }
        if (p.startsWith('/static/')) {
            const local = path.resolve('.' + p);
            if (!local.startsWith(path.resolve('static') + path.sep) || !fs.existsSync(local))
                return route.fulfill({ status: 404 });
            return route.fulfill({ body: fs.readFileSync(local), contentType: p.endsWith('.js') ? 'text/javascript' : p.endsWith('.css') ? 'text/css' : 'application/octet-stream' });
        }
        return route.fulfill({ contentType: 'text/html;charset=utf-8', body: `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="${asset('css/tailwind-app.css')}"><link rel="stylesheet" href="${asset('css/login_attendance.css')}"><link rel="stylesheet" href="${asset('css/attendance_comparison.css')}"></head><body><button id="open">进入课堂</button><script type="module">import '${asset('js/ui_explanation.js')}';import {openLoginAttendance} from '${asset('js/login_attendance.js')}';import {openComparisonSheet} from '${asset('js/attendance_comparison.js')}';let b=document.getElementById('open');b.onclick=()=>{${person ? "openComparisonSheet({classOfferingId:2,studentId:1,trigger:b})" : "openLoginAttendance({classOfferingId:2,session:{id:12},userRole:'teacher',trigger:b})"}};</script></body></html>` });
    });
    await page.goto(origin);
    await page.getByRole('button', { name: '进入课堂' }).click();
    await expect(page.locator('.ac-table tbody tr').first()).toBeVisible();
    return { calls, errors, rows, setFailure() { failRefresh = true; } };
}
test('课次对照按不确定原因分表、筛选栏位于同步栏上方、箭头向内且筛选同步仅作用可见学生', async ({ page }) => {
    const { calls, errors } = await fixture(page);
    await expect(page.getByRole('button', { name: '开始记录' })).toHaveCount(0);
    await expect(page.locator('.ac-section[data-category="activity_gap"]')).toContainText('操作间隔超时');
    await expect(page.locator('.ac-table tr[data-different="true"]')).toHaveCount(3);
    // Verify layout ordering: filters above command strip, command strip flush above tables
    const [filtersBox, stripBox, tablesBox] = await Promise.all([
        page.locator('.ac-filters').boundingBox(),
        page.locator('.ac-command-strip').boundingBox(),
        page.locator('.ac-tables').boundingBox(),
    ]);
    expect(filtersBox!.y + filtersBox!.height).toBeLessThanOrEqual(stripBox!.y + 2);
    expect(stripBox!.y + stripBox!.height).toBeLessThanOrEqual(tablesBox!.y + 2);
    // Verify inward-facing arrows & icon-only restore/refresh buttons
    const pushBtn = page.getByRole('button', { name: '使用本地', exact: true });
    const pullBtn = page.getByRole('button', { name: '使用在线', exact: true });
    const restoreBtn = page.getByRole('button', { name: '使用学生操作记录恢复出勤状态', exact: true });
    const refreshBtn = page.getByRole('button', { name: '刷新智慧课堂最新数据', exact: true });
    expect(await pushBtn.evaluate(el => getComputedStyle(el).flexDirection)).toBe('row-reverse');
    expect(await pullBtn.evaluate(el => getComputedStyle(el).flexDirection)).toBe('row');
    expect((await restoreBtn.textContent())?.trim()).toBe('');
    expect((await refreshBtn.textContent())?.trim()).toBe('');
    await page.screenshot({ path: test.info().outputPath('lesson-comparison-desktop.png') });
    const first = page.locator('[data-category="activity_gap"]');
    await first.getByRole('button', { name: '全部出勤' }).click();
    await expect(first).toHaveCount(0);
    expect(calls.find(c => c.method === 'PATCH')?.body).toEqual({ category: 'activity_gap', expected_round_id: 10, expected_slot_revision: '1'.repeat(64), changes: [{ student_id: 1, revision: 1, status: 'PRESENT' }] });
    await expect(page.locator('[data-lq-row-key="r12-1"] td').last()).toContainText('缺勤');
    await pushBtn.hover();
    await expect(page.locator('#ui-explanation-text')).toHaveText('使用本地记录覆盖智慧课堂记录');
    await pullBtn.hover();
    await expect(page.locator('#ui-explanation-text')).toHaveText('使用智慧课堂记录同步到本地');
    await refreshBtn.hover();
    await expect(page.getByRole('tooltip')).toHaveText('刷新智慧课堂最新数据');
    await restoreBtn.hover();
    await expect(page.getByRole('tooltip')).toHaveText('使用学生操作记录恢复出勤状态');
    await page.keyboard.press('Escape');
    const count = page.getByRole('button', { name: /差异/ });
    await count.click();
    await expect(page.locator('.ac-table tr[data-different="false"]')).toHaveCount(0);
    await expect(page.locator('.ac-scope-hint')).toContainText('仅作用于已筛选 3 人');
    await pushBtn.click();
    await expect(page.getByRole('progressbar')).toHaveCount(0);
    const filteredJob = calls.find(c => c.method === 'POST' && c.p.endsWith('/jobs'));
    expect(filteredJob?.body).toMatchObject({ action: 'push', session_id: 12, student_ids: [1, 3, 4] });
    expect(filteredJob?.body).not.toHaveProperty('student_id');
    expect(errors).toEqual([]);
});
test('个人浮窗采用左右对分结构：精简文案、恢复与刷新仅用图标、箭头向内对立，并显示进度及失败结果', async ({ page }) => {
    const { calls, errors, setFailure } = await fixture(page);
    await page.getByRole('button', { name: '同学1', exact: true }).click();
    const person = page.getByRole('dialog', { name: '同学1', exact: true });
    const localSide = person.locator('.ac-side--local');
    const onlineSide = person.locator('.ac-side--online');
    await expect(localSide).toBeVisible();
    await expect(onlineSide).toBeVisible();
    const [leftBox, rightBox] = await Promise.all([localSide.boundingBox(), onlineSide.boundingBox()]);
    expect(leftBox!.x + leftBox!.width).toBeLessThanOrEqual(rightBox!.x + 1);
    const localPush = localSide.getByRole('button', { name: '使用本地', exact: true });
    const localRestore = localSide.getByRole('button', { name: '使用学生操作记录恢复出勤状态', exact: true });
    const onlinePull = onlineSide.getByRole('button', { name: '使用在线', exact: true });
    const onlineRefresh = onlineSide.getByRole('button', { name: '刷新智慧课堂最新数据', exact: true });
    await expect(localPush).toBeVisible();
    await expect(localRestore).toBeVisible();
    expect((await localRestore.textContent())?.trim()).toBe('');
    expect(await localPush.evaluate(el => getComputedStyle(el).flexDirection)).toBe('row-reverse');
    await expect(localSide.getByText('更改本地状态')).toBeVisible();
    await expect(onlinePull).toBeVisible();
    await expect(onlineRefresh).toBeVisible();
    expect((await onlineRefresh.textContent())?.trim()).toBe('');
    expect(await onlinePull.evaluate(el => getComputedStyle(el).flexDirection)).toBe('row');
    await expect(onlineSide.getByText('智慧课堂核验')).toBeVisible();
    await expect(onlineSide.getByText('智慧课堂同步说明')).toHaveCount(0);
    // Inward order: [restore icon] [push ->] on left; [<- pull] [refresh icon] on right
    const [rBox, pBox, plBox, rfBox] = await Promise.all([
        localRestore.boundingBox(), localPush.boundingBox(), onlinePull.boundingBox(), onlineRefresh.boundingBox(),
    ]);
    expect(rBox!.x + rBox!.width).toBeLessThanOrEqual(pBox!.x + 1);
    expect(plBox!.x + plBox!.width).toBeLessThanOrEqual(rfBox!.x + 1);
    await localSide.getByRole('button', { name: '出勤', exact: true }).click();
    await expect(localSide).toContainText('出勤');
    await localPush.click();
    await expect(person.getByRole('progressbar')).toBeVisible();
    await expect(onlinePull).toBeDisabled();
    await expect(person.locator('.ac-pair')).toHaveAttribute('data-different', 'false');
    await onlinePull.click();
    await expect(person.getByRole('progressbar')).toHaveCount(0);
    await localRestore.click();
    await expect(person.getByRole('progressbar')).toHaveCount(0);
    await expect(page.locator('.lq-toast__message').filter({hasText:'已恢复 1 人'})).toBeVisible();
    setFailure();
    await onlineRefresh.click();
    await expect(page.locator('.lq-toast__message').filter({hasText:'学校连接超时。'})).toBeVisible();
    await expect(person.locator('.ac-notice')).toBeEmpty();
    expect(calls.filter(c => c.p.endsWith('/jobs') && c.method === 'POST').map(c => [c.body.action, c.body.session_id, c.body.student_id])).toEqual([['push', 12, 1], ['pull', 12, 1], ['restore', 12, 1], ['refresh', 12, 1]]);
    await person.getByRole('button', { name: '关闭', exact: true }).click();
    await expect(page.getByRole('button', { name: '同学1', exact: true })).toBeFocused();
    expect(errors).toEqual([]);
});
test('手机学期个人表采用 Git Diff 折叠一致出勤、保留左右顺序及筛选与整学期操作范围', async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' });
    const { calls, errors } = await fixture(page, true);
    await page.evaluate(() => { document.documentElement.dataset.appearance = 'dark'; });
    await page.screenshot({ path: test.info().outputPath('student-comparison-mobile.png') });
    const head = page.locator('.ac-table thead').first().locator('th');
    await expect(head).toHaveText(['课次', '本地 · 线下', '在线 · 智慧课堂']);
    const boxes = await head.evaluateAll(nodes => nodes.map(n => n.getBoundingClientRect().toJSON()));
    expect(boxes[0].right).toBeLessThanOrEqual(boxes[1].left + 1);
    expect(boxes[2].right).toBeLessThanOrEqual(375);
    // Clean PRESENT row (网络课程2) is folded by default in personal semester diff view
    await expect(page.locator('.ac-diff-hunk')).toHaveCount(1);
    await expect(page.getByRole('button', { name: '网络课程2', exact: true })).toHaveCount(0);
    // Searching automatically unfolds matching rows and scopes toolbar actions to filtered sessions
    await page.getByRole('searchbox').fill('网络课程2');
    await expect(page.locator('.ac-table tbody tr')).toHaveCount(1);
    await expect(page.locator('.ac-scope-hint')).toContainText('仅作用于已筛选 1 课');
    await page.getByRole('button', { name: '网络课程2', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: '网络课程2', exact: true });
    await dialog.getByRole('button', { name: '使用在线', exact: true }).click();
    await expect(dialog.getByRole('progressbar')).toHaveCount(0);
    await dialog.getByRole('button', { name: '关闭', exact: true }).click();
    await page.getByRole('button', { name: '刷新智慧课堂最新数据', exact: true }).click();
    await expect(page.getByRole('progressbar')).toHaveCount(0);
    // Clearing search restores whole-semester scope
    await page.getByRole('searchbox').fill('');
    await page.getByRole('button', { name: '刷新智慧课堂最新数据', exact: true }).click();
    await expect(page.getByRole('progressbar')).toHaveCount(0);
    const jobs = calls.filter(c => c.method === 'POST' && c.p.endsWith('/jobs'));
    expect(jobs.map(c => [c.body.action, c.body.session_id, c.body.student_id, c.body.session_ids])).toEqual([
        ['pull', 21, 1, undefined],
        ['refresh', undefined, 1, [21]],
        ['refresh', undefined, 1, undefined],
    ]);
    expect(errors).toEqual([]);
});
test('个人学期签到 Git Diff 极简浅灰折叠出勤与未开课、对齐列操作区并按筛选课次同步', async ({ page }) => {
    const { calls, errors } = await fixture(page, true);
    await page.route('**/comparison/students/1', route => route.fulfill({
        json: {
            student: { name: '陈焱聪', student_number: '26055110634' },
            policy: { mode: 'normal', revision: 1 },
            rows: [
                localRow(1, { session_id: 31, order_index: 1, title: '计算机网络原理 第 1 次课', date: '2026-09-03', local_status: 'PRESENT', online_status: 'PRESENT', different: false }),
                localRow(1, { session_id: 32, order_index: 2, title: '计算机网络原理 第 2 次课', date: '2026-09-04', local_status: 'PRESENT', online_status: 'PRESENT', different: false }),
                localRow(1, { session_id: 33, order_index: 3, title: '计算机网络原理 第 3 次课', date: '2026-09-10', local_status: 'ABSENT', online_status: 'ABSENT', different: false }),
                localRow(1, { session_id: 34, order_index: 4, title: '计算机网络原理 第 4 次课', date: '2026-09-11', local_status: 'PRESENT', online_status: 'ABSENT', different: true }),
                localRow(1, { session_id: 35, order_index: 5, title: '计算机网络原理 第 5 次课', date: '2026-09-17', local_status: 'PRESENT', online_status: 'PRESENT', different: false }),
                localRow(1, { session_id: 36, order_index: 6, title: '计算机网络原理 第 6 次课', date: '2026-12-20', is_future: true, local_status: null, online_status: null, different: false }),
            ],
        },
    }));
    await page.getByRole('dialog', { name: '个人学期签到' }).getByRole('button', { name: '关闭', exact: true }).click();
    await page.getByRole('button', { name: '进入课堂' }).click();
    const sheet = page.getByRole('dialog', { name: '个人学期签到' });
    // Future unstarted lessons excluded from 非出勤 count (only 3 & 4 count)
    await expect(sheet.getByRole('button', { name: '非出勤 2', exact: true })).toBeVisible();
    // Matching non-present (第 3 次课) and diff (第 4 次课) are expanded immediately
    await expect(sheet.getByRole('button', { name: '计算机网络原理 第 3 次课', exact: true })).toBeVisible();
    await expect(sheet.getByRole('button', { name: '计算机网络原理 第 4 次课', exact: true })).toBeVisible();
    await expect(sheet.locator('tr[data-diff-kind="non-present"]')).toContainText('一致 · 非出勤');
    // Consecutive clean-present runs (1-2, 5) and empty future (6) are folded into 3 minimal hunks
    await expect(sheet.locator('.ac-diff-hunk')).toHaveCount(3);
    const firstHunk = sheet.locator('.ac-diff-hunk button').first();
    await expect(firstHunk).toHaveText('展开 2 次出勤');
    await expect(sheet.locator('.ac-diff-hunk button').nth(2)).toHaveText('展开 1 次未开课');
    // Fold bar starts soft light-gray and highlights on hover
    const restingColor = await firstHunk.evaluate(el => getComputedStyle(el).color);
    await firstHunk.hover();
    const hoverColor = await firstHunk.evaluate(el => getComputedStyle(el).color);
    expect(hoverColor).not.toBe(restingColor);
    await page.mouse.move(0, 0);
    // Verify command strip columns align horizontally with table columns below
    const [cmdLocalBox, cmdOnlineBox, thLocalBox, thOnlineBox] = await Promise.all([
        sheet.locator('.ac-cmd-side--local').boundingBox(),
        sheet.locator('.ac-cmd-side--online').boundingBox(),
        sheet.locator('.ac-table thead th').nth(1).boundingBox(),
        sheet.locator('.ac-table thead th').nth(2).boundingBox(),
    ]);
    expect(Math.abs(cmdLocalBox!.x - thLocalBox!.x)).toBeLessThanOrEqual(4);
    expect(Math.abs(cmdOnlineBox!.x - thOnlineBox!.x)).toBeLessThanOrEqual(4);
    await page.screenshot({ path: test.info().outputPath('student-diff-folded-desktop.png') });
    // Expand and collapse first folded hunk
    await firstHunk.click();
    await expect(sheet.locator('.ac-diff-hunk--expanded button').first()).toHaveText('收起 2 次出勤');
    await expect(sheet.getByRole('button', { name: '计算机网络原理 第 1 次课', exact: true })).toBeVisible();
    await expect(sheet.getByRole('button', { name: '计算机网络原理 第 2 次课', exact: true })).toBeVisible();
    await sheet.locator('.ac-diff-hunk--expanded button').first().click();
    await expect(sheet.getByRole('button', { name: '计算机网络原理 第 1 次课', exact: true })).toHaveCount(0);
    // Filter by 差异 and verify sync sends ONLY filtered session_ids: [34]
    await sheet.getByRole('button', { name: '差异 1', exact: true }).click();
    await expect(sheet.locator('.ac-scope-hint')).toContainText('仅作用于已筛选 1 课');
    await page.screenshot({ path: test.info().outputPath('student-diff-filtered-desktop.png') });
    await sheet.getByRole('button', { name: '使用在线', exact: true }).click();
    await expect(sheet.getByRole('progressbar')).toHaveCount(0);
    const filteredPull = calls.filter(c => c.method === 'POST' && c.p.endsWith('/jobs')).at(-1);
    expect(filteredPull?.body).toMatchObject({ action: 'pull', student_id: 1, session_ids: [34] });
    expect(filteredPull?.body).not.toHaveProperty('session_id');
    // Unfilter, open diff row (第 4 次课) with mocked basis, and inspect trimmed split detail screenshot
    await sheet.getByRole('button', { name: '差异 1', exact: true }).click();
    const start = Date.parse('2026-09-11T08:30:00+08:00');
    await page.route('**/sessions/34/students/1/basis', route => route.fulfill({
        json: {
            session_id: 34, student_id: 1, mode: 'normal', applied_mode: 'normal', source: 'automatic',
            starts_at_ms: start, ends_at_ms: start + 5400000,
            observations: {
                login_count: 2, first_login_ms: start + 60000, class_entry_count: 1, first_class_entry_ms: start + 90000,
                operation_count: 14, first_operation_ms: start + 180000, last_operation_ms: start + 4800000,
                operation_sources: ['classroom_response', 'material_reading'], network_state: 'matched', matched_operation_count: 14,
            },
            leave: null, school: { state: 'observed', status: 'ABSENT', stopped: true, at: '2026-09-11T10:05:00' },
        },
    }));
    await sheet.getByRole('button', { name: '计算机网络原理 第 4 次课', exact: true }).click();
    const detailDialog = page.getByRole('dialog', { name: '计算机网络原理 第 4 次课', exact: true });
    await expect(detailDialog.locator('.ac-side--local .la-decision-facts')).toContainText('14 个时间点');
    await expect(detailDialog.locator('.ac-side--online .la-decision-facts')).toContainText('已核验');
    await page.waitForTimeout(260);
    await page.screenshot({ path: test.info().outputPath('detail-split-desktop.png') });
    expect(errors).toEqual([]);
});
for (const person of [false,true]) {
    test(`${person?'手机个人学期':'桌面课次'}左右分栏展示本人本地操作统计与智慧课堂核验信息`,async({page})=>{
        if (person) await page.setViewportSize({width:375,height:812});
        const {calls,errors} = await fixture(page,person);
        expect(calls.filter(c=>c.p.endsWith('/basis'))).toEqual([]);
        const winner = person ? '网络课程1' : '同学1';
        await page.getByRole('button',{name:winner,exact:true}).click();
        const dialog = page.getByRole('dialog',{name:winner,exact:true});
        const localPane = dialog.getByRole('region',{name:'本地操作统计与假条'});
        const onlinePane = dialog.getByRole('region',{name:'智慧课堂核验信息'});
        await expect(localPane).toContainText('操作间隔超过 20 分钟');
        await expect(localPane).toContainText('08:00:00–09:30:00');
        await expect(localPane).toContainText('07:50:00–08:10:00');
        await expect(localPane).toContainText('28 分 27 秒');
        await expect(localPane).toContainText('机房网段已匹配');
        await expect(localPane).toContainText('课堂提问');
        await expect(localPane).toContainText('本课无已核验假条');
        await expect(onlinePane).toContainText('已保存的学校记录');
        await expect(onlinePane).toContainText('缺勤');
        const box = await localPane.boundingBox();
        expect(box!.x).toBeGreaterThanOrEqual(0);
        expect(box!.x+box!.width).toBeLessThanOrEqual(person?375:1440);
        await localPane.scrollIntoViewIfNeeded();
        await page.screenshot({path:test.info().outputPath('decision-basis.png')});
        expect(calls.filter(c=>c.p.endsWith('/basis')).map(c=>c.p)).toEqual([`/api/classrooms/2/login-attendance/comparison/sessions/${person?20:12}/students/1/basis`]);
        if (!person) {
            await dialog.locator('.ac-side--local').getByRole('button',{name:'出勤',exact:true}).click();
            await expect(localPane).toContainText('人工登记');
            await expect(localPane).not.toContainText('操作间隔超过 20 分钟');
        }
        expect(errors).toEqual([]);
    });
}
test('判定依据失败可重试，打开另一学生时隔离原详情',async({page})=>{
    await fixture(page);
    let attempts=0;
    await page.route('**/sessions/12/students/2/basis',async route=>{
        if (++attempts===1) return route.fulfill({status:503,json:{detail:'判定依据读取暂缓'}});
        return route.fallback();
    });
    await page.getByRole('button',{name:'同学2',exact:true}).click();
    const dialog=page.getByRole('dialog',{name:'同学2',exact:true});
    await expect(dialog.getByRole('alert')).toContainText('判定依据读取暂缓');
    await dialog.getByRole('button',{name:'重新读取'}).click();
    await expect(dialog.getByRole('region',{name:'本地操作统计与假条'})).toContainText('人工登记');
    await dialog.getByRole('button',{name:'关闭',exact:true}).click();
    await page.getByRole('button',{name:'同学1',exact:true}).click();
    await expect(page.getByRole('region',{name:'本地操作统计与假条'})).toContainText('操作间隔超过 20 分钟');
    expect(attempts).toBe(2);
});
test('判定依据区分学校已核验缺少本人参与、在线状态待核与模式的本地证据要求',async({page})=>{
    await fixture(page);
    let schoolComparison = '';
    await page.route('**/sessions/12/students/1/basis',route=>route.fulfill({json:{
        session_id:12,student_id:1,mode:'normal',source:'automatic',uncertainty:'collection_gap',
        school:{state:'cached',status:'PRESENT'},school_comparison:schoolComparison
    }}));
    for (const [value,reason] of [
        ['verified_missing_local_entry','双方时段重合期间，缺少本人的登录、进入课堂、打开本课程资料或有效学习记录'],
        ['not_established','仍缺少可用于本地判定的独立佐证'],
        ['mode_requires_local_evidence','当前统计模式要求本人的本地记录满足对应条件']
    ]) {
        schoolComparison = value;
        await page.getByRole('button',{name:'同学1',exact:true}).click();
        const dialog = page.getByRole('dialog',{name:'同学1',exact:true});
        await expect(dialog.getByRole('region',{name:'智慧课堂核验信息'})).toContainText(reason);
        await dialog.getByRole('button',{name:'关闭',exact:true}).click();
    }
});
test('本人判定依据区分打开课程资料、可核实的阅读进度及资料作答',async({page})=>{
    await fixture(page,true);
    let hasProgress=false;
    await page.route('**/sessions/20/students/1/basis',route=>route.fulfill({json:{
        session_id:20,student_id:1,mode:'normal',source:'automatic',uncertainty:hasProgress?null:'collection_gap',
        observations:{login_count:0,class_entry_count:0,material_entry_count:1,first_material_entry_ms:Date.parse('2026-12-01T08:13:07+08:00'),
            operation_count:hasProgress?2:0,operation_sources:hasProgress?['material_reading','material_check']:[]}
    }}));
    const trigger=page.getByRole('button',{name:'网络课程1',exact:true});
    await trigger.click();
    const dialog=page.getByRole('dialog',{name:'网络课程1',exact:true});
    const details=dialog.getByRole('region',{name:'本地操作统计与假条'});
    await expect(details).toContainText('已打开本课程资料，缺少可核实的阅读进度或作答记录');
    await expect(details).toContainText('首次 08:13:07');
    await expect(details).not.toContainText('本时段缺少本人的课堂参与记录');
    await dialog.getByRole('button',{name:'关闭',exact:true}).click();
    hasProgress=true;
    await trigger.click();
    await expect(details).toContainText('阅读课程资料、课程资料微测作答');
    await expect(details).not.toContainText('缺少可核实的阅读进度');
});
test('接续后台作业不重复提交，完成后可更新统计模式', async ({ page }) => {
    const { calls, errors } = await fixture(page, false, true);
    await expect(page.getByRole('button', { name: '使用在线' })).toBeDisabled();
    await expect(page.getByRole('button', { name: '使用在线' })).toBeEnabled();
    expect(calls.filter(c => c.method === 'POST')).toEqual([]);
    const select = page.locator('select').first();
    await select.selectOption('strict', { force: true });
    await expect.poll(() => calls.filter(c => c.method === 'PUT').length).toBe(1);
    expect(calls.find(c => c.method === 'PUT').body).toEqual({ mode: 'strict', revision: 1 });
    expect(errors).toEqual([]);
});

test('跨页分类裁决遇到版本冲突，重试只提交尚未处理的学生', async ({page}) => {
    const {rows, calls, errors} = await fixture(page, false, false, 501);
    const group = page.locator('.ac-section[data-category="activity_gap"]');
    await expect(group.locator('tbody tr')).toHaveCount(40);
    rows[500].revision++;
    await group.getByRole('button',{name:'全部出勤'}).click();
    await expect(page.locator('.ac-notice')).toContainText('学生状态已变化');
    await expect(group.locator('tbody tr')).toHaveCount(1);
    await expect(group).toContainText('同学501');
    await group.getByRole('button',{name:'全部出勤'}).click();
    await expect(group).toHaveCount(0);
    const writes = calls.filter(call => call.method === 'PATCH');
    expect(writes.map(call => call.body.changes.length)).toEqual([500,1,1]);
    expect(writes[2].body.changes).toEqual([{student_id:501,status:'PRESENT',revision:2}]);
    expect(errors).toEqual([]);
});

test('个人使用本地遇到未点名可通过键盘直接进入对应课次，不会申请定位或开启智慧课堂', async ({page}) => {
    await page.addInitScript(() => {
        (window as any).locationQueries = 0;
        Object.defineProperty(navigator,'geolocation',{configurable:true,value:{
            getCurrentPosition(){(window as any).locationQueries++;}
        }});
    });
    const {calls,errors} = await fixture(page,true);
    const posts:any[] = [];
    await page.route('**/comparison/jobs',route=>{
        const body = route.request().postDataJSON();
        posts.push(body);
        return route.fulfill({status:202,json:{...body,job_id:19,total:1,done:1,state:'failed',counts:{school_missing:1},
            problems:[{session_id:21,state:'school_missing',requires_full_roster:true,can_create:false}]}});
    });
    await page.route(origin+'/classroom/2?**',route=>{
        const lessons = [20,21].map((sid,i)=>({id:sid,order_index:i+1,title:'目标课程'+sid,session_date:'2026-12-01',is_anchor:i===0}));
        return route.fulfill({contentType:'text/html;charset=utf-8',body:`<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="${asset('css/tailwind-app.css')}"></head><body>
          <div id="teaching-plan-widget"><div id="teachingTimelineScroll"><button data-session-order="1">20课</button><button data-session-order="2">21课</button></div></div>
          <div id="teachingSessionModal" hidden><section class="teaching-session-modal"><h2 id="teachingSessionModalTitle">课次详情</h2><button id="teachingSessionModalClose">关闭课次</button><div class="teaching-session-modal-body"><button id="teachingSessionAutoAttendanceBtn" hidden>自动点名</button></div></section></div>
          <script>window.APP_CONFIG={classOfferingId:2,userInfo:{id:1,role:'teacher'},teachingPlan:{sessions:${JSON.stringify(lessons)}}};</script>
          <script type="module">import {initClassroomPage} from '${asset('js/classroom_page.js')}';initClassroomPage();</script></body></html>`});
    });
    // Expand folded clean-present row (网络课程2) before opening it
    await page.locator('.ac-diff-hunk button').first().click();
    await page.getByRole('button',{name:'网络课程2',exact:true}).click();
    await page.getByRole('dialog',{name:'网络课程2',exact:true}).getByRole('button',{name:'使用本地'}).click();
    const warning = page.getByRole('dialog',{name:'智慧课堂尚未开启点名',exact:true});
    const jump = warning.getByRole('link',{name:/网络课程2.*打开自动点名/});
    await expect(warning).toContainText('智慧课堂当前未开放本课点名。');
    await expect(jump).toHaveAttribute('href','/classroom/2?session_id=21&attendance_comparison=1');
    await expect(page.locator('.lq-toast__message')).toContainText('点名未开启 1 人');
    expect(await page.evaluate(()=>(window as any).locationQueries)).toBe(0);
    await jump.focus(); await jump.press('Enter');
    await expect(page).toHaveURL(origin+'/classroom/2?session_id=21&attendance_comparison=1');
    await expect(page.getByRole('dialog',{name:'自动点名',exact:true})).toBeVisible();
    await expect.poll(()=>calls.some(r=>r.p.endsWith('/comparison/sessions/21'))).toBe(true);
    expect(posts).toHaveLength(1);expect(posts[0]).toMatchObject({action:'push',student_id:1,session_id:21});
    expect(posts[0]).not.toHaveProperty('location');expect(errors).toEqual([]);
});

test('整课使用本地一次点击可在学校确实要求时定位后续办，并显示等待和已核实人数',async({page})=>{
    await page.addInitScript(()=>{
        (window as any).locationQueries=0;
        Object.defineProperty(navigator,'geolocation',{configurable:true,value:{getCurrentPosition(ok:any){
            (window as any).locationQueries++;
            ok({timestamp:Date.now(),coords:{latitude:23.2,longitude:113.3}});
        }}});
    });
    const {errors}=await fixture(page);
    const posts:any[]=[];
    await page.route('**/comparison/jobs',route=>{
        const body=route.request().postDataJSON();posts.push(body);
        const first=posts.length===1;
        return route.fulfill({status:202,json:first ? {...body,job_id:8,state:'failed',total:1,done:1,problems:[{session_id:12,state:'location_required'}]}
            : {...body,job_id:9,state:'running',total:1,done:0,counts:{confirmed:1,pending:1,outcome_unknown:1,waiting_readback:1}}});
    });
    await page.route('**/comparison/jobs/9',route=>route.fulfill({json:{job_id:9,action:'push',state:'completed',total:1,done:1,counts:{confirmed:4},problems:[]}}));
    await page.getByRole('button',{name:'使用本地',exact:true}).click();
    const notice=page.locator('.lq-toast__message');
    await expect(notice).toContainText('等待回读 1 人');
    await expect(notice).toContainText('回读未确认 1 人');
    await expect(notice).toContainText('待同步 1 人');
    await expect(notice).toContainText('已核实 4 人');
    await expect(notice).toHaveCount(0,{timeout:6500});
    expect(posts).toHaveLength(2);expect(posts[0]).toMatchObject({session_id:12,action:'push'});expect(posts[1]).not.toHaveProperty('student_id');
    expect(posts[1].location).toMatchObject({latitude:23.2,longitude:113.3});
    expect(await page.evaluate(()=>(window as any).locationQueries)).toBe(1);
    await expect(page.locator('.ac-notice')).toBeEmpty();expect(errors).toEqual([]);
});

test.describe('触屏学期提示',()=>{
    test.use({hasTouch:true,viewport:{width:375,height:812}});
    test('未开启的多课次各有独立跳转，个人学期操作保持单人范围',async({page})=>{
        const {errors}=await fixture(page,true);
        const posts:any[]=[];
        await page.route('**/comparison/jobs',route=>{
            const body=route.request().postDataJSON();posts.push(body);
            return route.fulfill({json:{...body,job_id:67,state:'partial',done:4,total:4,counts:{confirmed:1,school_missing:3},
                problems:[20,21,23].map(session_id=>({session_id,state:'school_missing',can_create:session_id!==23}))}});
        });
        await page.getByRole('button',{name:'使用本地',exact:true}).tap();
        const prompt=page.getByRole('dialog',{name:'智慧课堂尚未开启点名'});
        const links=prompt.getByRole('link');await expect(links).toHaveCount(3);
        await expect(prompt.getByText('可到本课使用全班本地记录开启点名。',{exact:true})).toHaveCount(1);
        await expect(prompt).toContainText('智慧课堂当前未开放本课点名。');
        await expect(links.nth(0)).toHaveAttribute('href','/classroom/2?session_id=20&attendance_comparison=1');
        await expect(links.nth(1)).toHaveAttribute('href','/classroom/2?session_id=21&attendance_comparison=1');
        await expect(links.nth(2)).toHaveAttribute('href','/classroom/2?session_id=23&attendance_comparison=1');
        expect(await prompt.evaluate(e=>e.scrollWidth<=e.clientWidth+1)).toBe(true);
        await expect(page.locator('.lq-toast__message')).toContainText('全部 4 人次');
        await page.screenshot({path:test.info().outputPath('term-missing-lessons-mobile.png')});
        expect(posts[0]).toMatchObject({student_id:1});expect(posts[0]).not.toHaveProperty('session_id');
        await prompt.getByRole('button',{name:'关闭',exact:true}).tap();
        await expect(prompt).not.toBeVisible();expect(errors).toEqual([]);
    });
});

test('历史整课没有本地轮次仍可推送，学校拒绝开启时说明原因；表格读取失败保留回执', async ({page}) => {
    const lesson = {unrecorded:true,canEdit:true};
    const {errors} = await fixture(page,false,false,0,lesson);
    const push = page.getByRole('button',{name:'使用本地',exact:true});
    await expect(push).toBeEnabled();
    await page.route('**/comparison/sessions/12',route=>route.fulfill({status:503,json:{detail:'暂时无法读取对照表'}}));
    await page.route('**/comparison/jobs',route=>route.fulfill({json:{
        job_id:82,action:'push',session_id:12,state:'partial',total:1,done:1,counts:{school_missing:4},
        problems:[{session_id:12,state:'school_missing',can_create:false}]
    }}));
    await push.click();
    const prompt = page.getByRole('dialog',{name:'智慧课堂尚未开启点名'});
    await expect(prompt).toContainText('智慧课堂当前未开放本课点名。');
    await expect(prompt.getByRole('link')).toHaveCount(0);
    await expect(page.locator('.lq-toast__message').filter({hasText:'点名未开启 4 人'})).toBeVisible();
    await expect(page.locator('.lq-toast__message').filter({hasText:'对照表暂时无法读取'})).toBeVisible();
    await prompt.getByRole('button',{name:'关闭',exact:true}).click();
    await page.getByRole('dialog',{name:'自动点名'}).getByRole('button',{name:'关闭',exact:true}).click();
    await page.unroute('**/comparison/sessions/12');
    lesson.canEdit = false;
    await page.getByRole('button',{name:'进入课堂'}).click();
    await expect(push).toBeDisabled();
    expect(errors).toEqual([]);
});

test('个人学期签到核对第17次课的学校归属，确认后可见结果并刷新该生的时段明细', async ({page}) => {
    const {rows,errors,calls} = await fixture(page,true);
    Object.assign(rows[1], {title:'计算机网络',order_index:17,date:'2026-11-09',section_text:'第1、2节',
        starts_at_ms:Date.parse('2026-11-09T08:30:00+08:00'),ends_at_ms:Date.parse('2026-11-09T10:00:00+08:00')});
    const slot = {order_index:17,session_date:'2026-11-09',section_text:'第1、2节',week:11,day_of_week:1};
    const candidate = {id:'slot-a',label:'第17次课 · 第1、2节',target:slot,eligible:true};
    const view = {binding:{state:'unmatched',revision:4},alignment:{needs_review:true,course:{state:'matched',revision:2},
        session:{state:'review',local:slot,candidates:[candidate,{...candidate,id:'slot-b',label:'教学班二 · 第1、2节'}],
            message:'请核对本次课的所属教学班。'}}};
    let matches=0, confirms=0, release!:()=>void;
    const waiting=new Promise<void>(resolve=>release=resolve);
    await page.route('**/comparison/jobs',route=>route.fulfill({json:{job_id:89,action:'refresh',state:'partial',total:4,done:4,
        counts:{confirmed:3,attendance_ownership_conflict:1},problems:[{session_id:21,state:'attendance_ownership_conflict',message:'学校点名归属不唯一。'}]}}));
    await page.route('**/sessions/21/external/match',async route=>{
        matches++;
        if (matches===2) await waiting;
        return route.fulfill({json:view});
    });
    await page.route('**/sessions/21/external/confirm',route=>{
        confirms++;
        expect(route.request().postDataJSON()).toMatchObject({scope:'session',candidate_id:confirms===1?'slot-a':'slot-b',expected_binding_revision:4});
        if (confirms===1) return route.fulfill({json:{...view,alignment:{...view.alignment,session:{...view.alignment.session,
            error_code:'attendance_ownership_conflict',message:'学校点名的有效归属尚未唯一，请核对教学班。'}}}});
        rows[1].online_status='LATE';
        return route.fulfill({json:{...view,binding:{state:'matched',revision:5},alignment:{...view.alignment,needs_review:false}}});
    });
    try {
        await page.getByRole('button',{name:'刷新智慧课堂最新数据',exact:true}).click();
        const follow=page.getByRole('dialog',{name:'课次待核对'});
        await expect(follow).toContainText('请核对学校点名所属的教学班和课次。');
        await follow.getByRole('button',{name:/核对课次/}).click();
        const review=page.getByRole('dialog',{name:'存疑课次核对'});
        await expect(review.getByText('第 17 次课',{exact:true}).first()).toBeVisible();
        await review.getByRole('button',{name:'重新对齐'}).click();
        const progress=page.getByRole('dialog',{name:'正在重新对齐'});
        await expect(progress.getByRole('progressbar')).toBeVisible();
        await page.keyboard.press('Escape');
        await expect(progress).toBeVisible();
        release();
        await page.getByRole('button',{name:'继续核对',exact:true}).click();
        await review.getByRole('button',{name:/选择课次：第17次课/}).click();
        await review.getByRole('button',{name:'确认课次'}).click();
        const refused=page.getByRole('dialog',{name:'确认课次未完成'});
        await expect(refused.getByRole('alert')).toContainText('有效归属尚未唯一');
        await refused.getByRole('button',{name:'返回核对'}).click();
        await review.getByRole('button',{name:/选择课次：教学班二/}).click();
        await review.getByRole('button',{name:'确认课次'}).click();
        const receipt=page.getByRole('dialog',{name:'课次已对齐'});
        await expect(receipt.getByRole('status')).toContainText('本地课次与智慧课堂已对齐');
        await receipt.getByRole('button',{name:'完成'}).click();
        await expect(follow).not.toBeVisible();
        const selected=page.locator('tr').filter({has:page.getByRole('button',{name:'计算机网络',exact:true})});
        await expect(selected).toContainText('第 17 次课 · 2026-11-09 · 第1、2节 · 08:30–10:00');
        await expect(selected).toContainText('迟到');
        expect(calls.filter(call=>call.p.endsWith('/comparison/students/1')).length).toBeGreaterThan(1);
        expect(matches).toBe(2);expect(confirms).toBe(2);expect(errors).toEqual([]);
    } finally { release(); }
});

test('单课历史停课明细保留只读数据并隐藏排课占位序号',async({page})=>{
    const {rows,errors}=await fixture(page);
    const lesson={title:'计算机网络 第 42 次课',order_index:42,cancelled:true,date:'2026-11-09',section_text:'第3、4节',can_edit:false};
    await page.route('**/comparison/sessions/12',route=>route.fulfill({json:{session:lesson,can_edit:false,can_restore:false,
        rows:rows.map(row=>({...row,...lesson}))}}));
    await page.getByRole('dialog',{name:'自动点名'}).getByRole('button',{name:'关闭',exact:true}).click();
    await page.getByRole('button',{name:'进入课堂'}).click();
    const sheet=page.getByRole('dialog',{name:'自动点名'});
    await expect(sheet.locator('.ac-heading')).toContainText('已停课 · 2026-11-09 · 第3、4节');
    await expect(sheet.locator('.ac-heading')).not.toContainText('42');
    await expect(sheet.getByRole('button',{name:'使用本地',exact:true})).toBeDisabled();
    await expect(sheet.locator('tbody tr')).toHaveCount(4);
    expect(errors).toEqual([]);
});

test('缺少 AbortSignal.any、AbortSignal.timeout 与 crypto.randomUUID 的旧版浏览器可正常打开自动点名并完成同步', async ({ page }) => {
    await page.addInitScript(() => {
        Object.defineProperty(AbortSignal, 'any', { value: undefined, configurable: true, writable: true });
        Object.defineProperty(AbortSignal, 'timeout', { value: undefined, configurable: true, writable: true });
        Object.defineProperty(AbortSignal.prototype, 'throwIfAborted', { value: undefined, configurable: true, writable: true });
        if (window.crypto) {
            Object.defineProperty(window.crypto, 'randomUUID', { value: undefined, configurable: true, writable: true });
        }
    });
    const { calls, errors } = await fixture(page);
    const sheet = page.getByRole('dialog', { name: '自动点名' });
    await expect(sheet).toBeVisible();
    await expect(sheet).not.toContainText('AbortSignal.any');
    await expect(sheet.locator('.ac-table tbody tr')).toHaveCount(4);
    await sheet.getByRole('button', { name: '刷新智慧课堂最新数据', exact: true }).click();
    await expect(sheet.locator('.ac-table tr[data-different="true"]')).toHaveCount(3);
    expect(calls.some(call => call.p.endsWith('/comparison/jobs') && call.method === 'POST' && typeof call.body.idempotency_key === 'string' && call.body.idempotency_key.length >= 8)).toBe(true);
    await sheet.getByRole('button', { name: '关闭', exact: true }).click();
    await expect(sheet).not.toBeVisible();
    expect(errors).toEqual([]);
});
