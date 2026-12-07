import { test, expect, Page, Route } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

const origin = 'https://attendance-dashboard.test';
const manifest = process.env.ATTENDANCE_PRODUCTION_ASSETS === '1' ? JSON.parse(fs.readFileSync('static/assets/manifest.json', 'utf8')) : null;
const asset = (name: string) => '/static/' + (manifest ? manifest.entries[name] : name);
const summary = { counts: { PRESENT: 1, ABSENT: 1, PENDING: 1 }, expected: 3, confirmed: 2, pending: 1, attendance_rate: 50, session_count: 18, recorded_session_count: 3 };
const school = { session_id: 12, title: '第 3 次课 · 网络分层与实践', date: '2026-11-09', source: 'smart_synced', state: 'synced', status: 'ABSENT', source_key: 'api:71', source_fingerprint: 'fp-source-1', can_appeal: true };
const local = { session_id: 13, title: '第 4 次课 · 本地点名', date: '2026-11-10', source: 'local', state: 'running', local_round_id: 9, status: 'PENDING' };
const dashboard = (personal = false): any => ({ visible: true, offering: { id: 2, course_name: '合成计算机网络原理', semester: '2026–2027 学年第一学期' }, summary, rate_note: '未开展点名的课次不会记为缺课；待核对不计入分母。', sessions: [school, local], ...(personal ? { student: { student_id: 4, name: '合成同学四', student_number: 'S004' } } : { students: [{ student_id: 4, name: '合成同学四', student_number: 'S004', class_name: '合成班', summary }] }) });
const json = (route: Route, value: any, status = 200) => route.fulfill({ status, json: value });
type API = (route: Route, url: string, body: any) => Promise<any>;
async function fixture(page: Page, handler: API, role = 'teacher', query = '') {
    const errors: string[] = []; page.on('pageerror', error => errors.push(error.message));
    await page.route(`${origin}/**`, async route => {
        const url = new URL(route.request().url()), pathname = url.pathname;
        if (pathname.startsWith('/api/')) return handler(route, decodeURIComponent(pathname), route.request().postData() ? route.request().postDataJSON() : null);
        if (pathname.startsWith('/static/')) {
            const target = path.resolve('.' + pathname);
            if (!target.startsWith(path.resolve('static') + path.sep) || !fs.existsSync(target)) return route.fulfill({ status: 404 });
            return route.fulfill({ body: fs.readFileSync(target), contentType: pathname.endsWith('.css') ? 'text/css' : pathname.endsWith('.js') ? 'text/javascript' : 'application/octet-stream' });
        }
        return route.fulfill({ contentType: 'text/html; charset=utf-8', body: `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="${asset('css/tailwind-app.css')}"><link rel="stylesheet" href="${asset('css/login_attendance.css')}"></head><body><button type="button" data-lq-component="button" class="lq-btn lq-btn--glass" id="cw-attendance-dashboard" hidden>${role === 'teacher' ? '签到统计' : '我的签到'}</button><script type="module">window.APP_CONFIG={classOfferingId:2,userInfo:{role:'${role}'}}; const m=await import('${asset('js/attendance_dashboard_entry.js')}'); m.initAttendanceDashboardEntry();window.entryState=m.attendanceEntryState;window.refreshEntry=()=>m.refreshAttendanceVisibility({force:true});window.ready=true;</script></body></html>` });
    });
    await page.goto(origin + query); await page.waitForFunction(() => (window as any).ready);
    return errors;
}

test('LQ dashboard unused attendance stays silent; later school sync reveals only its own session', async ({ page }) => {
    let enabled = false; const paths: string[] = [];
    const errors = await fixture(page, async (route, url) => {
        paths.push(url);
        if (url.endsWith('/visibility')) return json(route, { visible: enabled, session_ids: enabled ? [12] : [], local_session_ids: [] });
        return json(route, { detail: 'unexpected request' }, 500);
    }, 'student');
    await expect.poll(() => paths.length).toBe(1);
    await expect(page.getByRole('button', { name: '我的签到', exact: true })).toBeHidden();
    expect(await page.evaluate(() => (window as any).entryState(12))).toEqual({ visible: false, local: false });
    await expect(page.getByText('尚未开启')).toHaveCount(0); await expect(page.getByRole('alert')).toHaveCount(0);
    enabled = true; await page.evaluate(() => (window as any).refreshEntry());
    await expect(page.getByRole('button', { name: '我的签到', exact: true })).toBeVisible();
    expect(await page.evaluate(() => (window as any).entryState(12))).toEqual({ visible: true, local: false });
    expect(await page.evaluate(() => (window as any).entryState(13))).toEqual({ visible: false, local: false });
    expect(paths.every(url => url.endsWith('/visibility'))).toBeTruthy(); expect(errors).toEqual([]);
});

const person = {student_id: 4, name: '合成同学四', student_number: 'S004', class_name: '合成班'};
const term = {offering: dashboard().offering, session_count: 2,
    students: [{...person, local: {PRESENT: 2}, online: {PRESENT: 1, ABSENT: 1}, differences: 1}]};
const personalComparison = {student: person, policy: {mode: 'normal',revision: 0}, rows: [
    {...person, session_id: 12, title: '网络分层与实践', date: '2026-11-09', local_status: 'PRESENT', online_status: 'ABSENT', different: true, revision: 1},
    {...person, session_id: 13, title: '路由与交换', date: '2026-11-10', local_status: 'PRESENT', online_status: 'PRESENT', different: false, revision: 1}]};

test('LQ teacher semester cards open a student across all lessons and restore focus', async ({page}) => {
    const errors = await fixture(page, async (route,url) => {
        if (url.endsWith('/jobs/active')) return json(route,{job:null});
        if (url.endsWith('/comparison/students/4')) return json(route,personalComparison);
        if (url.endsWith('/comparison')) return json(route,term);
        return json(route,{detail:'unexpected'},500);
    });
    const entry = page.getByRole('button', {name:'签到统计',exact:true});
    await entry.click();
    const dialog = page.getByRole('dialog',{name:'课程签到统计',exact:true});
    const card = dialog.locator('[data-term-student="4"]');
    await expect(card).toContainText('本地 · 线下');
    await expect(card).toContainText('在线 · 智慧课堂');
    await expect(card).toContainText('出勤 2');
    await expect(card).toContainText('缺勤 1');
    await expect(card).toContainText('1 处差异');
    await expect(dialog.getByRole('button', { name: '有差异 1' })).toBeVisible();
    await page.screenshot({ path: test.info().outputPath('term-overview-desktop.png') });
    await card.click();
    const sheet = page.getByRole('dialog',{name:'个人学期签到',exact:true});
    await expect(sheet.getByText('网络分层与实践',{exact:true})).toBeVisible();
    await expect(sheet.locator('.ac-diff-hunk')).toHaveCount(1);
    await sheet.locator('.ac-diff-hunk button').click();
    await expect(sheet.getByText('路由与交换',{exact:true})).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(card).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(entry).toBeFocused();
    expect(errors).toEqual([]);
});

test('LQ teacher semester refresh polls the original job and reports a partial result on mobile', async ({page})=>{
    await page.setViewportSize({width:390,height:844});
    const posts:any[] = [];
    const errors = await fixture(page, async (route,url,body) => {
        if (url.endsWith('/jobs/active')) return json(route,{job:null});
        if (url.endsWith('/jobs')) { posts.push(body); return json(route,{job_id:17,action:'refresh',state:'queued',done:0,total:2},202); }
        if (url.endsWith('/jobs/17')) return json(route,{job_id:17,action:'refresh',state:'partial',done:2,total:2,counts:{confirmed:67,conflict:1},problems:[{session_id:13,state:'conflict',message:'名单待核对'}]});
        if (url.endsWith('/comparison')) return json(route,term);
        return json(route,{detail:'unexpected'},500);
    });
    await page.getByRole('button',{name:'签到统计',exact:true}).click();
    const dialog = page.getByRole('dialog',{name:'课程签到统计',exact:true});
    const refresh = dialog.getByRole('button',{name:'刷新智慧课堂',exact:true});
    await refresh.click();
    await expect(refresh).toBeDisabled();
    await expect(dialog.getByRole('progressbar')).toBeVisible();
    const summary = page.locator('.lq-toast__message').filter({hasText:'全部 68 人次'});
    await expect(summary).toContainText('已核实 67 人次');
    await expect(summary).toContainText('待核对 1 人次');
    await expect(dialog.locator('.la-notice')).toBeEmpty();
    await expect(summary).toHaveCount(0,{timeout:6000});
    await expect(refresh).toBeEnabled();
    expect(posts.length).toBe(1);
    expect(posts[0]).toEqual({action:'refresh',idempotency_key:expect.any(String)});
    expect(await dialog.evaluate(n=>n.scrollWidth<=n.clientWidth+1)).toBeTruthy();
    expect(errors).toEqual([]);
});

test('学期刷新汇总尚未开启的课次；整批读取失败只提示一次共同原因', async ({page})=>{
    let attempt = 0;
    const errors = await fixture(page, async (route,url) => {
        if (url.endsWith('/jobs/active')) return json(route,{job:null});
        if (url.endsWith('/comparison')) return json(route,term);
        if (!url.endsWith('/jobs')) return json(route,{detail:'unexpected'},500);
        const sessions = [12,13,14];
        const first = ++attempt === 1;
        return json(route,{job_id:30+attempt,action:'refresh',state:first?'completed':'failed',done:3,total:3,
            counts:first?{school_missing:45}:{blocked:45},problems:sessions.map(session_id=> first?
                {session_id,state:'school_missing',notice:true,can_create:false}:
                {session_id,state:'blocked',message:'学校登录已过期，请重新登录。'})});
    });
    await page.getByRole('button',{name:'签到统计',exact:true}).click();
    const dialog = page.getByRole('dialog',{name:'课程签到统计',exact:true});
    const refresh = dialog.getByRole('button',{name:'刷新智慧课堂',exact:true});
    await refresh.click();
    await expect(page.locator('.lq-toast__message').filter({hasText:'点名未开启 45 人次'})).toBeVisible();
    await expect(page.getByRole('dialog',{name:'智慧课堂尚未开启点名'})).toHaveCount(0);
    await refresh.click();
    const failure = page.locator('.lq-toast__message').filter({hasText:'待核对 45 人次'});
    await expect(failure).toContainText('学校登录已过期，请重新登录。');
    expect((await failure.innerText()).match(/学校登录已过期/g)).toHaveLength(1);
    await expect(dialog.locator('.la-notice')).toBeEmpty();
    expect(errors).toEqual([]);
});

test('整班学期统计可直接核对归属变化的指定课次，收起结果后保留学生列表', async ({page})=>{
    let matches=0, reads=0, submits=0;
    const errors=await fixture(page,async(route,url)=>{
        if (url.endsWith('/jobs/active')) return json(route,{job:null});
        if (url.endsWith('/comparison')) { reads++; return json(route,term); }
        if (url.endsWith('/jobs')) { submits++; return json(route,{action:'refresh',job_id:81,state:'partial',total:2,done:2,
            counts:{confirmed:35,alignment_changed:35},problems:[{session_id:19,session_title:'第17次课',state:'alignment_changed'}]}); }
        if (url.endsWith('/sessions/19/external/match')) {
            matches++;return json(route,{binding:{state:'matched'},alignment:{needs_review:false}});
        }
        return json(route,{detail:'unexpected'},500);
    });
    await page.getByRole('button',{name:'签到统计',exact:true}).click();
    const sheet=page.getByRole('dialog',{name:'课程签到统计',exact:true});
    await sheet.getByRole('button',{name:'刷新智慧课堂',exact:true}).click();
    await page.getByRole('button',{name:'第17次课 · 核对课次',exact:true}).click();
    const result=page.getByRole('dialog',{name:'课次已对齐'});
    await expect(result.getByRole('status')).toContainText('本地课次与智慧课堂已对齐');
    await result.getByRole('button',{name:'完成',exact:true}).click();
    await expect(page.getByRole('dialog',{name:'课次待核对'})).not.toBeVisible();
    await expect(sheet.locator('.lat-person').first()).toBeVisible();
    expect(matches).toBe(1);expect(submits).toBe(1);expect(reads).toBeGreaterThanOrEqual(3);expect(errors).toEqual([]);
});

test('LQ dashboard school-only student appeal keeps failed draft and closes nested layer safely on mobile', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    const paths: string[] = [], posted: any[] = []; let submitted = false;
    const errors = await fixture(page, async (route, url, body) => {
        paths.push(url);
        if (url.endsWith('/visibility')) return json(route, { visible: true, session_ids: [12], local_session_ids: [] });
        if (url.endsWith('/dashboard')) return json(route, { ...dashboard(true), sessions: [{ ...school, can_appeal: !submitted, appeal: submitted ? { id: 72, status: 'pending' } : null }] });
        if (url.endsWith('/appeals')) { posted.push(body); if (posted.length === 1) return json(route, { detail: '合成网络暂时故障' }, 503); submitted = true; return json(route, { request: { id: 72, status: 'pending' } }); }
        if (url.endsWith('/records/api:71')) return json(route, { record: { ...school, source_fingerprint: 'fp-source-1' }, can_appeal: !submitted, current_source_available: true, appeal: submitted ? { id: 72, status: 'pending', reason: posted[1].reason } : null });
        return json(route, { detail: 'unexpected request' }, 500);
    }, 'student');
    await page.getByRole('button', { name: '我的签到', exact: true }).click();
    const dashboardDialog = page.getByRole('dialog', { name: '我的课程签到', exact: true });
    await expect(dashboardDialog.getByRole('button', { name: '学生汇总', exact: true })).toBeHidden();
    await dashboardDialog.getByRole('button', { name: '查看并申诉', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: '签到记录与申诉', exact: true });
    await dialog.getByRole('textbox', { name: '申诉说明', exact: true }).fill('当时在教室参与课堂练习，请老师核对。');
    await dialog.getByRole('button', { name: '提交本人申诉', exact: true }).click();
    await expect(dialog.getByRole('alert')).toContainText('合成网络暂时故障');
    await expect(dialog.getByRole('textbox', { name: '申诉说明', exact: true })).toHaveValue('当时在教室参与课堂练习，请老师核对。');
    await page.keyboard.press('Escape');
    await page.getByRole('dialog', { name: '放弃尚未提交的说明？' }).getByRole('button', { name: '取消', exact: true }).click();
    await expect(dialog.getByRole('textbox', { name: '申诉说明', exact: true })).toHaveValue('当时在教室参与课堂练习，请老师核对。');
    await dialog.getByRole('button', { name: '提交本人申诉', exact: true }).click();
    await expect(dialog.getByText('申诉：处理中', { exact: true })).toBeVisible();
    expect(posted[1]).toEqual({ reason: '当时在教室参与课堂练习，请老师核对。', source_fingerprint: 'fp-source-1' });
    expect(paths.some(url => url.includes('/students/'))).toBeFalsy();
    expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
    await page.screenshot({ path: '.codex-temp/attendance-dashboard-mobile.png', fullPage: true });
    await page.keyboard.press('Escape'); await expect(dashboardDialog).toBeVisible(); expect(errors).toEqual([]);
});

test('LQ dashboard teacher lost-source appeal deep link remains reviewable without allowing stale approval', async ({ page }) => {
    const paths: string[] = [];
    const errors = await fixture(page, async (route, url) => {
        paths.push(url);
        if (url.endsWith('/students/4')) return json(route, { ...dashboard(true), sessions: [] });
        if (url.endsWith('/approvals/72')) return json(route, { request: { id: 72, status: 'pending', can_decide: true, request_type: 'smart_attendance_appeal', reason: '请核对旧记录', detail: { attendance: { record: school, source_fingerprint: null, current_source_available: false, source_changed: true } } } });
        return json(route, { detail: 'unexpected request' }, 500);
    }, 'teacher', '?attendance_dashboard=1&student_id=4&session_id=12&smart_appeal_id=72');
    await expect(page.getByRole('dialog', { name: '签到记录与申诉', exact: true })).toBeVisible();
    await expect(page.getByText('批准仅更正平台统计，不会修改学校端记录。', { exact: true })).toBeVisible();
    expect(paths.some(url => url.endsWith('/students/4'))).toBeTruthy();
    await expect(page.getByRole('button', { name: '确认本地更正', exact: true })).toBeDisabled();
    await expect(page.getByRole('button', { name: '维持结果并说明', exact: true })).toBeEnabled();
    expect(paths.some(url => url.endsWith('/approvals/72'))).toBeTruthy();
    expect(errors).toEqual([]);
});
