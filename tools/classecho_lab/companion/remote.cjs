const { chromium } = require('playwright');
const assert = require('node:assert/strict'),
    fs = require('node:fs'),
    path = require('node:path');
const [out, port] = process.argv.slice(2);
const { token, run_id } = JSON.parse(fs.readFileSync(0, 'utf8'));
const origin = 'http://127.0.0.1:' + port,
    base = origin + '/api/classecho/v1/',
    url = base + 'runs/' + run_id + '/remote';
const results = [];
async function post(route, body = {}) {
    const r = await fetch(url + route, {
        method: 'POST',
        headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
        body: JSON.stringify({ epoch: 1, version: 1, ...body }),
    });
    assert.equal(r.status, 200, route + ' ' + r.status);
    return r.json();
}
async function trial(name, width, height) {
    const engine = ['firefox', 'webkit'].includes(name) ? require('playwright')[name] : chromium;
    const browser = await engine.launch({
        headless: true,
        ...(engine === chromium
            ? {
                  channel: name === 'edge' ? 'msedge' : undefined,
                  args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'],
              }
            : {}),
    });
    let line,
        page,
        bytes = 0,
        error,
        actions = [];
    try {
        const ctx = await browser.newContext({
            hasTouch: true,
            reducedMotion: 'reduce',
            viewport: { width, height },
            serviceWorkers: 'block',
        });
        await ctx.route('**/*', (r) =>
            r
                .request()
                .url()
                .startsWith(origin + '/')
                ? r.continue(
                      ['mobile', 'edge'].includes(name) && r.request().url().endsWith('/remote/claim')
                          ? {
                                headers: {
                                    ...r.request().headers(),
                                    ...(name === 'mobile'
                                        ? { 'X-Lab-Detached': '1' }
                                        : { 'X-ClassEcho-Remote': '2' }),
                                },
                            }
                          : {},
                  )
                : r.abort(),
        );
        await ctx.routeWebSocket('wss://lab.invalid:44321/**', (sock) => {
            sock.onMessage((data) => {
                if (Buffer.isBuffer(data)) {
                    bytes += data.length;
                    sock.send('received');
                } else if (/^[0-9a-f]{32}$/.test(data)) sock.send('ready');
                else if (data === 'down') sock.send('armed');
            });
        });
        page = await ctx.newPage();
        page.setDefaultTimeout(9000);
        page.on('pageerror', (e) => {
            error = e;
            console.error(e.message);
        });
        const pair = await post('/pairs');
        line = new WebSocket(url.replace('http', 'ws'));
        const modern = name !== 'chromium';
        let privateMode = true,
            held = null;
        const send = (m) =>
            line.readyState === 1 &&
            line.send(JSON.stringify({ near: 'lab.invalid', ...(modern ? { private: privateMode } : {}), ...m }));
        line.onopen = () => send({ op: 'sync', token, pair: pair.pair });
        let confirmed = false;
        line.onmessage = async (e) => {
            const m = JSON.parse(e.data);
            if (m.check && !confirmed) {
                confirmed = true;
                await post('/pairs/' + pair.pair + '/confirm', { check: m.check });
            }
            if (m.interrupt) {
                actions.push('interrupt');
                send({ op: 'sync', stopped: m.interrupt });
                if (held) {
                    const later = held;
                    held = null;
                    setTimeout(() => send(later), 750);
                }
                return;
            }
            if (m.dispatch) {
                actions.push(m.action);
                const ack = { op: 'ack', id: m.id, state: 'done' };
                if (m.action === 'dictate') ack.value = '怎样选择路由？';
                if (m.action === 'suggest') ack.value = '何时选择最长前缀？';
                if (m.action === 'ask') {
                    ack.value = '先看掩码 · 课件第 6 页';
                    held = ack;
                    setTimeout(() => send({ op: 'sync' }), 180);
                    return;
                }
                if (m.action === 'hint') ack.value = '先比较前缀长度。'.repeat(26);
                if (m.action === 'mic') {
                    ack.state = 'ready';
                    ack.value = crypto.randomUUID().replaceAll('-', '');
                }
                if (m.action === 'preview') ack.state = 'failed';
                send(ack);
            } else setTimeout(() => send({ op: 'sync' }), 300);
        };
        const find = (s) => page.locator('#' + s),
            wait = (s) => page.getByText(s, { exact: false }).first().waitFor(),
            click = (id) => find(id).click();
        const snap = (s) => page.screenshot({ path: path.join(out, name + '-' + s + '.png'), fullPage: true });
        function check() {
            return page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1);
        }
        await page.goto(base + 'remote' + (name === 'edge' ? '' : '#' + pair.code));
        if (name === 'edge') {
            await find('code').fill(pair.code);
            await click('connect');
        }
        if (name === 'mobile') {
            await find('credential').waitFor();
            assert(!page.url().includes('#'));
            await find('credential').fill('incorrect');
            await click('connect');
            await wait('请核对教师密码');
            assert.equal(await find('credential').inputValue(), '');
            await find('credential').fill('Lab-only-credential-93');
            await click('connect');
        }
        await wait('讲台已连接');
        assert(!page.url().includes('#'));
        assert(await check());
        await snap('active');
        await click('timer');
        await wait('讲台已开始计时');
        await click('stop');
        await wait('播报已停止');
        await click('private');
        await click('hint');
        await wait('先比较前缀长度');
        assert(await check());
        await snap('hint');
        await click('preview');
        await wait('请先在讲台打开抽答预览');
        await find('draft').fill('最长前缀匹配');
        if (modern) {
            await click('submit');
            await wait('讲台已收到');
            assert(await find('stop').isEnabled());
            await click('stop');
            await wait('播报已停止');
            await wait('先看掩码');
            await snap('answer');
            await click('forward');
        } else await click('submit');
        await wait('文字已填入');
        await click('candidate');
        await wait(modern ? '请核对候选题' : '请在讲台核对候选题');
        if (modern) {
            assert.equal(await find('draft').inputValue(), '何时选择最长前缀？');
            privateMode = false;
            await wait('投影保护');
            assert(!(await find('personal').isVisible()));
            assert.equal(await find('draft').inputValue(), '');
            await click('timer');
            await wait('讲台已开始计时');
            await click('stop');
            await wait('播报已停止');
            await snap('projection');
            privateMode = true;
            await find('private').waitFor();
            assert(!(await find('personal').isVisible()));
            await click('private');
        }
        if (name === 'edge') {
            await page.emulateMedia({ forcedColors: 'active', reducedMotion: 'reduce' });
            await page.evaluate(() => (document.body.style.zoom = 1.25));
            await snap('contrast');
            assert(await check());
        }
        if (name === 'mobile') {
            const press = async () => {
                await click('mic');
                await wait('直连已就绪');
                await find('hold').scrollIntoViewIfNeeded();
                const b = await find('hold').boundingBox();
                await page.mouse.move(b.x + 20, b.y + 15);
                await page.mouse.down();
                await wait('手机在听');
                await page.waitForTimeout(620);
                assert.equal(bytes, 0);
            };
            await press();
            await page.mouse.move(0, 0);
            await page.mouse.up();
            await wait('语音已丢弃');
            assert.equal(bytes, 0);
            await press();
            await page.mouse.up();
            await wait('已识别');
            assert(bytes >= 8000 && bytes <= 480000);
            const sent = bytes;
            await page.evaluate(() => {
                navigator.mediaDevices.getUserMedia = async () => {
                    throw new DOMException('Denied', 'NotAllowedError');
                };
            });
            await click('mic');
            await wait('直连已就绪');
            await find('hold').focus();
            await page.keyboard.down('Space');
            await wait('话筒未获准');
            await page.keyboard.up('Space');
            assert.equal(bytes, sent);
            await click('stop');
            await wait('播报已停止');
        }
        await find('draft').fill('PRIVATE');
        await page.evaluate(() => window.dispatchEvent(new Event('blur')));
        assert(!(await find('controls').isVisible()));
        assert.equal(await find('draft').inputValue(), '');
        await click('resume');
        await find('timer').waitFor();
        assert(!(await find('personal').isVisible()));
        await click('leave');
        await find('pairing').waitFor();
        assert.equal(actions.filter((x) => x === 'timer').length, modern ? 2 : 1);
        assert(!error);
        results.push({ name, width, height, actions, bytes, privacy: true });
        console.log(name, 'passed');
    } catch (e) {
        if (page) {
            console.error((await page.locator('body').innerText()).slice(0, 220));
            await page.screenshot({ path: path.join(out, name + '-error.png') });
        }
        throw e;
    } finally {
        if (line) line.close();
        await browser.close();
    }
}
(async () => {
    await trial('mobile', 320, 568);
    await trial('chromium', 950, 630);
    await trial('edge', 392, 720);
    await trial('webkit', 375, 667);
    await trial('firefox', 412, 820);
    fs.writeFileSync(path.join(out, 'phone.json'), JSON.stringify(results, null, 2));
})().catch((e) => {
    console.error(e);
    process.exitCode = 1;
});
