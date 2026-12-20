// Loopback-only Chromium smoke against the real compiled graph and application routes.
const { chromium } = require('playwright');
const { createHash } = require('node:crypto');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const [origin, out] = process.argv.slice(2);
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
const staff = '/manage/library/tools';
const data = Buffer.alloc(6 * 1024 * 1024 + 103, 0x74);
const sha = createHash('sha256').update(data).digest('hex');
const errors = [], views = [], puts = [];
let active;
(async () => {
    const browser = await chromium.launch({ headless: true });
    try {
        async function pageAs(person, width) {
            const page = await browser.newPage({ viewport:{width,height:850}, serviceWorkers:'block',
                extraHTTPHeaders:{'x-test-person':String(person)} });
            active = page;
            page.setDefaultTimeout(9000);
            await page.context().route('**/*', route => {
                const url = new URL(route.request().url());
                if (url.origin !== origin) return route.abort();
                const allow = ['/static/', '/api/software-tools', '/tools', staff];
                if (!allow.some(prefix => url.pathname.startsWith(prefix))) return route.fulfill({json:{}});
                return route.continue();
            });
            await page.routeWebSocket('**/ws/social', () => {});
            page.on('console', msg=>{if(msg.type()==='error') console.log('console',msg.text().slice(0,150));});
            page.on('pageerror', err => { errors.push(String(err)); console.log('JS', String(err)); });
            page.on('response', res => { if (res.status() >= 400) console.log(res.status(), res.url()); });
            page.on('request', req => {
                if (req.method() === 'PUT') puts.push({person,bytes:req.postDataBuffer()?.length || 0});
            });
            return page;
        }
        const shot = async (page,name) => {
            await page.waitForTimeout(350);
            await page.screenshot({ path:path.join(out, name+'.png') });
            const dims = await page.locator('.sw-library').evaluate(root => ({
                page:document.documentElement.scrollWidth, viewport:innerWidth, width:root.clientWidth,
                overflow:root.scrollWidth-root.clientWidth, right:root.getBoundingClientRect().right
            }));
            views.push({name, ...dims});
            assert(dims.overflow<=2 && dims.page<=dims.viewport+2 && dims.right<=dims.viewport+2, JSON.stringify(dims));
        };
        async function select(page,id,value) {
            const control = page.locator('#sw-'+id);
            const trigger = page.locator('[data-lq-field="sw-'+id+'"] .lq-dropdown__trigger');
            if (await trigger.isVisible()) {
                const text = await control.locator('option[value="'+value+'"]').innerText();
                await trigger.click();
                await page.getByRole('option',{name:text,exact:true}).click();
            } else await control.selectOption(value);
            assert.equal(await control.inputValue(), value);
        }
        async function file(page) {

            await page.locator('#sw-package-input').setInputFiles({ name:'ClassEcho-demo.zip',mimeType:'application/zip',buffer:data });
            await page.waitForFunction(()=>!document.querySelector('#sw-save').matches(':disabled,[aria-disabled=true]'),null,{timeout:18000});
        }
        const teacher = await pageAs(101, 1440);
        await teacher.goto(origin+staff);
        await teacher.getByRole('link',{name:'上传工具'}).click();
        await teacher.locator('#sw-form').waitFor();
        await file(teacher);
        await teacher.locator('#sw-name').fill('课声 ClassEcho · 教学演示版');
        await teacher.locator('#sw-version').fill('1.0.0');
        await select(teacher,'platform','Windows');
        await teacher.locator('#sw-intro').fill('课堂录制、分段转录和课后复核。仅用于合成测试。');
        await teacher.locator('#sw-guide').fill('先核对文件摘要，再按教师的说明操作。');
        await select(teacher,'scope','public');
        await shot(teacher,'teacher-editor');
        await teacher.locator('#sw-save').click();
        await teacher.locator('#sw-digest').waitFor();
        assert.equal(await teacher.locator('#sw-digest').textContent(),sha);
        if(process.env.CLASSECHO_RESOURCES==='1'){
            await shot(teacher,'teacher-resource');
            await teacher.locator('#sw-distribute').click();
            await teacher.locator('#sw-transfer').filter({hasText:'直接下载'}).waitFor();
            assert(await teacher.locator('#sw-local').isEnabled());
        }
        const id = new URL(teacher.url()).searchParams.get('tool');
        await teacher.goto(origin+staff);
        await shot(teacher,'teacher-list');
        const second = await pageAs(102, 390);
        await second.addInitScript(() => Object.defineProperty(navigator,'clipboard', {
            value: { writeText: async text => { window.testLink = text; } }
        }));
        await second.goto(origin+staff+'?mode=new');
        await file(second);
        assert.match(await second.locator('#sw-progress').textContent(), /免上传/);
        assert.equal(await second.locator('#sw-name').inputValue(),'课声 ClassEcho · 教学演示版');
        assert.equal(await second.locator('#sw-scope').inputValue(),'private');
        await second.locator('#sw-name').fill('课声 · 一班专用');
        await select(second,'scope','class');
        await second.getByText('示范班1',{exact:true}).click();
        await shot(second,'phone-editor');
        await second.locator('#sw-save').click();
        await second.locator('#sw-digest').waitFor();
        assert.match(await second.locator('.sw-properties').innerText(), /示范班1/);
        if(process.env.CLASSECHO_RESOURCES==='1')await shot(second,'teacher-resource-mobile');
        await second.locator('#sw-share').click();
        await second.getByText('已复制链接，开放范围不变').waitFor();
        const shared = await second.evaluate(()=>window.testLink);
        assert.equal(shared,origin+'/tools?tool='+new URL(second.url()).searchParams.get('tool'));
        assert(!puts.some(p=>p.person===102));
        assert.equal(puts.reduce((n,p)=>n+p.bytes,0),data.length);
        assert.equal(puts.filter(p=>p.person===101).length,2);
        const student = await pageAs(1, 390);
        await student.goto(shared);
        await student.locator('#sw-digest').waitFor();
        await student.goto(origin+'/tools');
        const root = student.locator('.sw-library');
        assert.equal(await root.getByText('详情',{exact:true}).count(),2);
        await shot(student,'student-list');
        await student.getByRole('button',{name:'学习',exact:true}).click();
        await student.locator('a[href="/tools"]').first().waitFor({state:'visible'});
        await student.keyboard.press('Escape');
        await student.locator('#sw-search').fill('一班专用');
        await student.getByRole('button',{name:'查询',exact:true}).click();
        await student.waitForURL('**/tools?q=*');
        await root.getByRole('link',{name:'详情'}).click();
        await student.locator('#sw-digest').waitFor();
        await shot(student,'student-details');
        if(process.env.CLASSECHO_RESOURCES==='1'){
            assert.equal(await student.locator('#sw-distribute').count(),0);
            await student.locator('#sw-local').focus();
            await student.keyboard.press('Enter');
            await student.locator('#sw-transfer').filter({hasText:'直接下载'}).waitFor();
            await student.setViewportSize({width:320,height:700});
            await shot(student,'student-resource-fallback');
            await student.setViewportSize({width:390,height:850});
        }
        const download = student.waitForEvent('download');
        active=student;
        await root.getByRole('link',{name:'下载',exact:true}).click();
        const pkg = await download;
        assert.equal(pkg.suggestedFilename(),'ClassEcho-demo.zip');
        assert.equal(createHash('sha256').update(fs.readFileSync(await pkg.path())).digest('hex'),sha);
        const stud2 = await pageAs(2, 1280);
        await stud2.goto(origin+'/tools');
        await shot(stud2,'student-desktop');
        assert.equal(await stud2.locator('.sw-library').getByText('详情',{exact:true}).count(),1);
        await teacher.goto(origin+staff+'?tool='+id);
        await teacher.locator('.sw-library').getByRole('link',{name:'编辑'}).click();
        await select(teacher,'scope','department');
        const dept = teacher.locator('#sw-org-department');
        await select(teacher, 'org-department', await dept.locator('option').last().getAttribute('value'));
        await teacher.locator('#sw-save').click();
        await teacher.locator('#sw-digest').waitFor();
        await teacher.locator('.sw-library').getByRole('link',{name:'编辑'}).click();
        assert.equal(await teacher.locator('#sw-scope').inputValue(),'department');
        assert(await teacher.locator('#sw-org-department').inputValue());
        await select(teacher,'scope','private');
        await teacher.locator('#sw-save').click();
        await teacher.locator('#sw-digest').waitFor();
        const url=origin+'/api/software-tools/'+id+'/download';
        assert.equal((await stud2.request.get(url)).status(),404);
        await teacher.locator('.sw-delete summary').click();
        await teacher.locator('#sw-remove').click();
        await teacher.waitForURL('**/tools?mine=1');
        await student.reload();
        assert.equal(await student.locator('#sw-digest').textContent(),sha);
        assert.deepEqual(errors,[]);
        const result = { views,puts,sha,verifiedDownload:true,revoked:true,independent:true,errors };
        fs.writeFileSync(path.join(out,'browser.json'),JSON.stringify(result,null,2));
        console.log(JSON.stringify(result));
    } catch (err) {
        if(active) {
            await active.screenshot({path:path.join(out,'failure.png')}).catch(()=>{});
            console.log(active.url(),(await active.locator('body').innerText()).slice(-650));
        }
        throw err;
    } finally { await browser.close(); }
})().catch(err=>{ console.error(err); process.exitCode=1; });
