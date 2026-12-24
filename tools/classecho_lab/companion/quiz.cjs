// Production assets, synthetic accounts and loopback APIs. Only the native window is simulated here.
const { chromium, firefox, webkit } = require('playwright');
const assert = require('node:assert/strict'),
    fs = require('node:fs'),
    path = require('node:path');
const [out, port] = process.argv.slice(2);
const target = 'https://guardianangel.net.cn',
    loop = 'http://127.0.0.1:' + port;
const results = [];
async function scenario(engine, name, opts = {}, mobile = false) {
    const browser = await engine.launch({ headless: true, ...opts });
    const context = await browser.newContext({
        serviceWorkers: 'block',
        reducedMotion: 'reduce',
        hasTouch: true,
        viewport: mobile ? { width: 320, height: 568 } : { width: 1280, height: 780 },
        ...(mobile
            ? { userAgent: 'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 Version/18.0 Mobile Safari/604.1' }
            : {}),
    });
    const page = await context.newPage();
    const failures = [],
        requests = [];
    // The discussion socket is unrelated to the HTTP interaction fixture.
    await context.routeWebSocket('**/*', () => {});
    let user = 0,
        loseReceipt = name === 'chromium',
        lostActivity;
    page.on('pageerror', (e) => failures.push(e.message.slice(0, 130)));
    page.setDefaultTimeout(8000);
    await context.route('**/*', async (route) => {
        const req = route.request(),
            u = new URL(req.url());
        if (u.origin !== target) return route.abort();
        if (u.pathname.includes('/companion/')) requests.push(u.pathname.split('/').pop());
        const response = await context.request.fetch(loop + u.pathname + u.search, {
            method: req.method(),
            headers: {
                origin: target,
                'x-lab-user': String(user),
                'user-agent': req.headers()['user-agent'],
                'x-classecho-intent': req.headers()['x-classecho-intent'] || '',
                'x-classecho-personal': req.headers()['x-classecho-personal'] || '',
                'content-type': req.headers()['content-type'] || 'application/json',
            },
            data: req.postDataBuffer() || undefined,
            maxRedirects: 0,
            maxRetries: req.method() === 'GET' ? 2 : 0,
        });
        if (response.status() >= 400 && u.pathname.includes('draft')) console.error(u.pathname, response.status());
        if (loseReceipt && u.pathname.endsWith('/publish') && response.ok()) {
            lostActivity = (await response.json()).activity_id;
            loseReceipt = false;
            return route.abort('failed');
        }
        try {
            await route.fulfill({ response });
        } catch (error) {
            // A previous document's asset may already have been cancelled by navigation.
            if (req.method() !== 'GET' || !/Route is already handled|Target .*closed/.test(error.message))
                throw error;
        }
    });
    const box = page.locator('[data-quiz-inbox]');
    const op = (k) => box.locator('[data-quiz-op="' + k + '"]').first();
    const click = (k) => op(k).click();
    const shot = async (k) => {
        await page.waitForTimeout(120);
        const rect = await box.boundingBox();
        if (rect)
            assert(
                rect.x >= -1 && rect.x + rect.width <= page.viewportSize().width + 1,
                'width ' + JSON.stringify(rect),
            );
        if (rect) await box.screenshot({ path: path.join(out, name + '-' + k + '.png') });
    };
    const go = async () => {
        await page.goto(target + '/classroom/410?tab=interaction', {
            waitUntil: 'domcontentloaded',
            timeout: 25000,
        });
    };
    const publish = async () => {
        await click('preview');
        await op('publish').waitFor();
        await shot('preview');
        if (loseReceipt) {
            await click('publish');
            await op('receipt').waitFor();
            assert.equal(await op('publish').count(), 0);
            await shot('lost');
            await click('receipt');
            await op('again').waitFor();
            assert(lostActivity);
            return lostActivity;
        }
        const q = page.waitForResponse((r) => r.url().endsWith('/publish'));
        await click('publish');
        const r = await q;
        assert.equal(r.status(), 200);
        await op('again').waitFor();
        const data = await r.json();
        assert(data.activity_id);
        return data.activity_id;
    };
    try {
        await go();
        await click('list');
        await click('new');
        const edit = box.locator('[name=prompt]');
        const opts = box.locator('[name=option_label]');
        await edit.fill('课堂私有题目' + name);
        await opts.nth(0).fill('第一项');
        await opts.nth(1).fill('第一项');
        await click('preview');
        await box.getByText('请换一个不同的选项').waitFor();
        await opts.nth(1).fill('第二项');
        await box.locator('[name=correct_option]').nth(1).check();
        await shot('edit');
        await click('save');
        await box.getByText('已保存 · 学生不可见').waitFor();
        await click('generate');
        await box.locator('textarea').fill('路由按最长前缀匹配。');
        await click('make');
        await op('cancel').waitFor();
        assert((await context.request.post(loop + '/lab-generate')).ok());
        await box.getByText('查看出题依据').waitFor();
        assert.equal(await edit.inputValue(), '优先匹配哪条路由？');
        const aid = await publish();
        await click('again');
        await edit.fill('前缀长度不同时如何选择？');
        await box.locator('[name=correct_option]').nth(1).check();
        const next = await publish();
        assert.notEqual(aid, next);
        await box.getByText(/原题 ·/).waitFor();
        await shot('comparison');
        const updated = page.waitForResponse((r) => r.url().endsWith('/comparison'));
        await page.evaluate(() => {
            for (let i = 0; i < 20; i++)
                window.dispatchEvent(
                    new CustomEvent('classroom:interaction-ws', { detail: { class_offering_id: 410 } }),
                );
        });
        assert((await updated).ok());
        await click('list');
        await click('review');
        await box.locator('textarea').fill('复习最长前缀的推理过程');
        await click('keep');
        await box.getByText('已保存到本人复习笔记').waitFor();
        await click('close');
        user = 1;
        await go();
        const form = page.locator('[data-interaction-respond="' + next + '"]');
        await form.waitFor({ timeout: 15000 });
        assert.equal(await box.count(), 0);
        assert(!(await page.content()).includes('课堂私有题目'));
        for (const index of [0, 1]) {
            await form.locator('label').nth(index).click();
            const req = page.waitForResponse((r) => r.url().endsWith('/respond'));
            await form.locator('button[type=submit]').click();
            const response = await req;
            assert(response.ok());
            const json = await response.json();
            assert(!JSON.stringify(json.activity).includes('is_correct'));
            await form.getByText('已选择：', { exact: false }).waitFor();
        }
        await form.screenshot({ path: path.join(out, name + '-answer.png') });
        if (name === 'edge') {
            assert((await context.request.post(loop + '/lab-end')).ok());
            user = 0;
            await go();
            await click('list');
            assert.equal(await op('new').count(), 0);
            await click('personal');
            const password = box.locator('[data-review-password]');
            await password.fill('invalid');
            await click('verify');
            await box.getByText('密码未通过', { exact: false }).waitFor();
            assert.equal(await password.inputValue(), '');
            await password.fill('Lab-only-credential-93');
            await password.press('Enter');
            assert.equal(await box.locator('textarea').inputValue(), '复习最长前缀的推理过程');
            await shot('review');
            await click('covered');
            await box.getByText('已处理').waitFor();
        }
        assert.deepEqual(failures, []);
        results.push({ name, aid, next, answered: true, receiptRecovered: !!lostActivity, refresh: true });
        fs.writeFileSync(path.join(out, 'quiz.json'), JSON.stringify(results, null, 2));
    } catch (e) {
        console.error(name, failures, await box.innerText({ timeout: 500 }).catch(() => 'missing'));
        await page.screenshot({ path: path.join(out, name + '-failure.png') });
        throw e;
    } finally {
        await page.close({ runBeforeUnload: false });
        await context.unrouteAll({ behavior: 'ignoreErrors' });
        await browser.close();
    }
}
(async () => {
    await scenario(chromium, 'chromium', { channel: 'chromium' });
    await scenario(chromium, 'mobile', { channel: 'chromium' }, true);
    await scenario(chromium, 'edge', { channel: 'msedge', args: ['--disable-extensions'] });
})().catch((e) => {
    console.error(e);
    process.exitCode = 1;
});
