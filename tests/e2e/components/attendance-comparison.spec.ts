import { expect, test, type Page } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
const origin = 'https://comparison.test';
const manifest = process.env.ATTENDANCE_PRODUCTION_ASSETS === '1' ? JSON.parse(fs.readFileSync('static/assets/manifest.json', 'utf8')) : null;
const asset = (file: string) => '/static/' + (manifest ? manifest.entries[file] : file);
function localRow(id: number, overrides = {}) {
    return { name: '同学' + id, student_number: 'S00' + id, student_id: id, session_id: 12, round_id: 10, slot_revision: '1'.repeat(64), title: '网络课程', date: '2026-12-01',
        local_status: 'PRESENT', online_status: null as string | null, revision: 1, different: true, uncertainty: null as string | null, ...overrides };
}
async function fixture(page: Page, person = false, resume = false, groupSize = 0) {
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
    const policy = { mode: 'normal', revision: 1 };
    let job: any = resume ? { job_id: 9, action: 'restore', session_id: 12, state: 'running', total: 2, done: 0 } : null, polls = 0, failRefresh = false;
    await page.route(origin + '/**', async (route) => {
        const url = new URL(route.request().url()), p = url.pathname, method = route.request().method();
        if (p.startsWith('/api/')) {
            const body = route.request().postDataJSON() || {};
            calls.push({ p, method, body });
            if (p.endsWith('/jobs/active'))
                return route.fulfill({ json: { job: resume ? job : null } });
            if (method === 'GET' && /\/(students|sessions)\/\d+$/.test(p))
                return route.fulfill({ json: { session: { title: '网络课程', date: '2026-12-01' }, student: { name: '同学1', student_number: 'S001' }, policy, rows } });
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
                for (const row of rows.filter(row => (!job.student_id || row.student_id === job.student_id) && (!job.session_id || row.session_id === job.session_id))) {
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
                return route.fulfill({ json: { ...job, state: 'completed', done: 2, problems: [] } });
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
test('课次对照按不确定原因分表、显示单侧记录，分类裁决只改同组并保留在线列', async ({ page }) => {
    const { calls, errors } = await fixture(page);
    await expect(page.getByRole('button', { name: '开始记录' })).toHaveCount(0);
    await expect(page.locator('.ac-section[data-category="activity_gap"]')).toContainText('操作间隔超时');
    await expect(page.locator('.ac-table tr[data-different="true"]')).toHaveCount(3);
    await page.screenshot({ path: test.info().outputPath('lesson-comparison-desktop.png') });
    const first = page.locator('[data-category="activity_gap"]');
    await first.getByRole('button', { name: '全部出勤' }).click();
    await expect(first).toHaveCount(0);
    expect(calls.find(c => c.method === 'PATCH')?.body).toEqual({ category: 'activity_gap', expected_round_id: 10, expected_slot_revision: '1'.repeat(64), changes: [{ student_id: 1, revision: 1, status: 'PRESENT' }] });
    await expect(page.locator('[data-lq-row-key="r12-1"] td').last()).toContainText('缺勤');
    await page.getByRole('button', { name: '使用本地', exact: true }).hover();
    await expect(page.locator('#ui-explanation-text')).toHaveText('使用本地记录覆盖智慧课堂记录');
    await page.getByRole('button', { name: '使用在线', exact: true }).hover();
    await expect(page.locator('#ui-explanation-text')).toHaveText('使用智慧课堂记录同步到本地');
    await page.getByRole('button', { name: '刷新智慧课堂最新数据' }).hover();
    await expect(page.getByRole('tooltip')).toContainText('刷新智慧课堂最新数据');
    const count = page.getByRole('button', { name: /差异/ });
    await count.click();
    await expect(page.locator('.ac-table tr[data-different="false"]')).toHaveCount(0);
    expect(errors).toEqual([]);
});
test('个人浮窗手动改签、推送、拉取及恢复都限定本课本人，并显示进度及失败结果', async ({ page }) => {
    const { calls, errors, setFailure } = await fixture(page);
    await page.getByRole('button', { name: '同学1', exact: true }).click();
    const person = page.getByRole('dialog', { name: '同学1', exact: true });
    await person.getByRole('button', { name: '出勤', exact: true }).click();
    await expect(person.locator('.ac-pair')).toContainText('出勤');
    await person.getByRole('button', { name: '使用本地', exact: true }).click();
    await expect(person.getByRole('progressbar')).toBeVisible();
    await expect(person.getByRole('button', { name: '使用在线' })).toBeDisabled();
    await expect(person.locator('.ac-pair')).toHaveAttribute('data-different', 'false');
    await person.getByRole('button', { name: '使用在线' }).click();
    await expect(person.getByRole('progressbar')).toHaveCount(0);
    await person.getByRole('button', { name: '使用学生操作记录恢复出勤状态' }).click();
    await expect(person.getByRole('progressbar')).toHaveCount(0);
    setFailure();
    await person.getByRole('button', { name: '刷新智慧课堂最新数据' }).click();
    await expect(person).toContainText('学校连接超时。');
    expect(calls.filter(c => c.p.endsWith('/jobs') && c.method === 'POST').map(c => [c.body.action, c.body.session_id, c.body.student_id])).toEqual([['push', 12, 1], ['pull', 12, 1], ['restore', 12, 1], ['refresh', 12, 1]]);
    await person.getByRole('button', { name: '关闭', exact: true }).click();
    await expect(page.getByRole('button', { name: '同学1', exact: true })).toBeFocused();
    expect(errors).toEqual([]);
});
test('手机学期个人表保留左右顺序、查询单课次及整学期操作范围', async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' });
    const { calls, errors } = await fixture(page, true);
    await page.evaluate(() => { document.documentElement.dataset.appearance = 'dark'; });
    await page.screenshot({ path: test.info().outputPath('student-comparison-mobile.png') });
    const head = page.locator('.ac-table thead').first().locator('th');
    await expect(head).toHaveText(['课次', '本地记录', '在线记录']);
    const boxes = await head.evaluateAll(nodes => nodes.map(n => n.getBoundingClientRect().toJSON()));
    expect(boxes[0].right).toBeLessThanOrEqual(boxes[1].left + 1);
    expect(boxes[2].right).toBeLessThanOrEqual(375);
    await page.getByRole('searchbox').fill('网络课程2');
    await expect(page.locator('.ac-table tbody tr')).toHaveCount(1);
    await page.getByRole('button', { name: '网络课程2', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: '网络课程2', exact: true });
    await dialog.getByRole('button', { name: '使用在线' }).click();
    await expect(dialog.getByRole('progressbar')).toHaveCount(0);
    await dialog.getByRole('button', { name: '关闭' }).click();
    await page.getByRole('button', { name: '刷新智慧课堂最新数据' }).click();
    await expect(page.getByRole('progressbar')).toHaveCount(0);
    const jobs = calls.filter(c => c.method === 'POST' && c.p.endsWith('/jobs'));
    expect(jobs.map(c => [c.body.action, c.body.session_id, c.body.student_id])).toEqual([['pull', 21, 1], ['refresh', undefined, 1]]);
    expect(errors).toEqual([]);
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
