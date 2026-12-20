const {chromium}=require('playwright');
const fs=require('node:fs'), path=require('node:path'), assert=require('node:assert/strict');
const [out,port]=process.argv.slice(2);
assert(/^\d+$/.test(port));
const target='https://guardianangel.net.cn';
async function verifyAgent(page) {
    // Isolate the built UI from any real Agent. Native consent and server-side
    // revocation are exercised separately by the WPF and ASGI suites.
    const id='a'.repeat(32);
    let approved=false, writes=0;
    await page.setViewportSize({width:1366,height:890});
    await page.route('**/api/agent-tasks**',async route=>{
        if(route.request().method()!=='GET')writes++;
        await route.fulfill({json:{runtime_configured:true,tasks:[],queue_state:{}}});
    });
    await page.route('**/api/classecho/v1/companion/lesson**',async route=>{
        const req=route.request();
        if(req.url().endsWith('/lesson'))return route.fulfill({json:{intent:'b'.repeat(32)}});
        const detail=req.postDataJSON().rec;
        await route.fulfill({json:{remaining:160,...(detail
            ? {agent_ok:approved,total:1,segments:[{seq:1,start_ms:0,end_ms:4000,body:'不得传入助手的测试文字'}]}
            : {items:[{recording_id:id,rev:2,agent_ok:approved,total:1,sealed:1700000000}]})}});
    });
    await page.evaluate(()=>{
        const listen=()=>({addListener(f){this.callback=f;},removeListener(){this.callback=null;}});
        window.chrome.runtime={connect:()=>({
            onMessage:listen(),onDisconnect:listen(),disconnect(){},
            postMessage(m){queueMicrotask(()=>this.onMessage.callback({id:m.id,v:1,state:m.op==='hello'?'ready':'archive'}));}
        })};
    });
    const locate=page.locator('#ce-locate');
    if(!await locate.isVisible())await page.locator('[data-session-order="1"]:visible').first().click();
    if(await locate.getAttribute('aria-expanded')!=='true')await locate.click();
    const list=page.locator('#ce-archive');
    await page.locator('[data-ce-lesson="archive"]').click();
    await list.getByText(/版本 2/).click();
    await list.locator('article').waitFor();
    const launch=list.getByRole('button',{name:'用 Agent 复盘'});
    assert.equal(await launch.count(),0);
    approved=true;
    await list.getByText('返回目录').click();
    await list.getByText(/AI 已授权/).click();
    await launch.click();
    const input=page.locator('[data-awb-input]');
    await input.waitFor();
    await page.waitForFunction(()=>document.querySelector('[data-awb-input]')?.value.includes('实录编号'));
    const text=await input.inputValue();
    assert(text.includes(id) && text.includes('版本 2') && !text.includes('不得传入'));
    assert.equal(await list.textContent(),'');
    assert.equal(await page.locator('[data-private-classroom-archive]').count(),0);
    assert(await page.evaluate(()=>!window.collectAIWorkspacePageText().includes('不得传入')));
    await page.waitForTimeout(300);
    await page.screenshot({path:path.join(out,'agent.png')});
    await page.setViewportSize({width:320,height:760});
    await page.waitForTimeout(300);
    assert(await input.evaluate(el=>el.getBoundingClientRect().right<=window.innerWidth+1));
    await page.screenshot({path:path.join(out,'agent-320.png')});
    await input.fill('保留未发草稿');
    await page.evaluate(()=>window.dispatchEvent(new CustomEvent('lanshare:agent-handoff',{
        detail:{recording:{id:'c'.repeat(32),rev:3}}
    })));
    await page.waitForTimeout(250);
    assert.equal(await input.inputValue(),'保留未发草稿');
    assert.equal(writes,0);
    fs.writeFileSync(path.join(out,'agent.json'),JSON.stringify({mock:true,referenceOnly:true,retained:true,writes}));
}
async function run(){
    const browser=await chromium.launch({channel:'chromium',headless:true,args:['--disable-extensions','--host-resolver-rules=MAP * ~NOTFOUND']});
    const results=[];
    try {
        for(const [index,role] of ['teacher','student'].entries()){
            const context=await browser.newContext({serviceWorkers:'block',hasTouch:true,reducedMotion:'reduce',viewport:{width:1366,height:890}});
            // This test only exercises the classroom controls. Keep the unrelated discussion socket local and idle.
            await context.routeWebSocket('**/*',socket=>socket.onMessage(()=>{}));
            const page=await context.newPage();
            let calls=0;
            const snapshots=[];
            page.on('pageerror',error=>console.log(error.message.slice(0,120)));
            await context.route('**/*',async route=>{
                const req=route.request(), u=new URL(req.url());
                if(u.origin!==target)return route.abort();
                if(u.pathname.includes('/companion/'))calls++;
                const response=await context.request.fetch('http://127.0.0.1:'+port+u.pathname+u.search,{
                    headers:{'user-agent':index?'Chrome/130 Edg/130':'Chrome/130','x-lab-user':String(index),'content-type':req.headers()['content-type']||'application/json',
                             ...req.headers()['if-none-match']?{'if-none-match':req.headers()['if-none-match']}:{}},
                    method:req.method(),data:req.postDataBuffer()||undefined,maxRedirects:0});
                if(/^\/api\/(polls|classroom-interactions)\/classrooms\/410\/snapshot$/.test(u.pathname)){
                    snapshots.push([u.pathname,response.status(),Boolean(response.headers().etag)]);
                }
                return route.fulfill({response});
            });
            page.setDefaultTimeout(6500);
            try {
                const result=await page.goto(target+'/classroom/410?session_id=510',{waitUntil:'domcontentloaded',timeout:18000});
                assert.equal(result.status(),200);
                const locate=page.locator('#ce-locate');
                const store=index?'https://microsoftedge.microsoft.com/addons/detail/':'https://chromewebstore.google.com/detail/';
                const ext=(index?'d':'e').repeat(32);
                assert.equal(await locate.getAttribute('data-ce-extension'),ext);
                assert.equal(await page.locator('#ce-store').evaluate(el=>el.content.querySelector('a').href),store+ext);
                await page.waitForTimeout(1200);
                if(!await locate.isVisible()){
                    await page.locator('[data-session-order="1"]:visible').first().click();
                }
                await locate.click();
                assert.equal(await locate.getAttribute('aria-expanded'),'true');
                const choice=page.locator('#ce-action');
                assert.equal(await choice.locator('[value="create"]').count(),1-index);
                const recording=page.locator('[data-ce-lesson]');
                assert.equal(await recording.count(),index?0:4);
                if(!index) {
                    for(const width of [1366,768,375,320]){
                        await page.setViewportSize({width,height:890});
                        await page.waitForTimeout(180);
                        for(const button of await page.locator('[data-ce-lesson]:visible').all()) {
                            const rect=await button.boundingBox();
                            assert(rect && rect.x>=-1 && rect.x+rect.width<=width+1);
                        }
                        await page.locator('[data-ce-lesson="bookmark"]').click();
                        await page.locator('#ce-state').filter({hasText:'安装'}).waitFor();
                        const link=page.locator('#ce-state a');
                        assert.equal(await link.getAttribute('href'), store+ext);
                        assert.equal(await link.getAttribute('rel'),'noopener noreferrer');
                        const box=await link.boundingBox();
                        assert(box && box.height>=44 && box.x+box.width<=width+1);
                        await page.screenshot({path:path.join(out,'lesson-'+width+'.png')});
                    }
                    await page.setViewportSize({width:1366,height:890});
                }
                await choice.selectOption('login');
                if(!index)assert(await page.locator('.ce-recording').isHidden());
                const password=page.locator('#ce-password');
                await password.fill('synthetic-input');
                await page.keyboard.press('Tab');
                assert(await page.locator('#ce-submit').evaluate(el=>el===document.activeElement));
                await page.keyboard.press('Enter');
                await page.locator('#ce-state').filter({hasText:'安装'}).waitFor();
                assert.equal(await password.inputValue(),'');
                for(const width of [1366,768,375,320]){
                    await page.setViewportSize({width,height:890});
                    await page.waitForTimeout(300);
                    await page.locator('#ce-submit').scrollIntoViewIfNeeded();
                    for (const selector of ['#ce-password','#ce-submit','#ce-action','#ce-locate']){
                        const rect=await page.locator(selector).boundingBox();
                        assert(rect && rect.height>=44 && rect.width>=44 && rect.x>=-1 && rect.x+rect.width<=width+1,selector+' '+JSON.stringify(rect));
                    }
                    await page.screenshot({path:path.join(out,role+width+'.png')});
                    results.push({role,width});
                }
                await page.emulateMedia({forcedColors:'active',reducedMotion:'reduce'});
                await page.setViewportSize({width:768,height:1024});
                await page.locator('#ce-state').evaluate(el=>{ el.textContent='同名跨班课程'.repeat(18)+'X'.repeat(150); });
                for(const zoom of [1.25,1.5,2]){
                    await page.evaluate(value=>document.body.style.zoom=String(value),zoom);
                    await page.waitForTimeout(150);
                    await password.scrollIntoViewIfNeeded();
                    await page.screenshot({path:path.join(out,role+'-contrast-'+zoom+'.png')});
                    for(const selector of ['#ce-action','#ce-password','#ce-submit','#ce-state']) {
                        const rect=await page.locator(selector).boundingBox();
                        assert(rect && rect.x>=-1 && rect.x+rect.width<=769,role+' '+selector+' '+zoom+JSON.stringify(rect));
                    }
                }
                await page.evaluate(()=>document.body.style.zoom='');
                await page.emulateMedia({forcedColors:'none',reducedMotion:'reduce'});
                await password.fill('synthetic-input');
                await password.dispatchEvent('keydown',{key:'Enter',isComposing:true,bubbles:true});
                assert.equal(await password.inputValue(),'synthetic-input');
                await page.keyboard.press('Escape');
                await page.waitForFunction(()=>!document.getElementById('ce-password').value);
                assert.equal(calls,0);
                await page.evaluate(()=>{
                    for(const event of ['poll','interaction']){
                        for(let i=0;i<20;i++)window.dispatchEvent(new CustomEvent('classroom:'+event+'-ws',
                            {detail:{class_offering_id:410}}));
                    }
                });
                await page.waitForTimeout(1300);
                fs.writeFileSync(path.join(out,role+'-http.json'),JSON.stringify(snapshots));
                for(const api of ['polls','classroom-interactions']){
                    const hits=snapshots.filter(row=>row[0].startsWith('/api/'+api+'/'));
                    assert(hits.some(row=>row[1]===200 && row[2]),api+' 200 '+JSON.stringify(hits));
                    assert(hits.some(row=>row[1]===304 && row[2]),api+' 304 '+JSON.stringify(hits));
                }
                if(index===0)await verifyAgent(page);
                if(index===1){
                    const draft=page.locator('#chat-input');
                    await draft.fill('课堂问题，保留未发草稿');
                    assert.equal(await draft.inputValue(),'课堂问题，保留未发草稿');
                    console.log('Held unsent composer on first tab');
                    const before=page.url();
                    const ticket=await context.request.post('http://127.0.0.1:'+port+'/lab-invitation');
                    assert.equal(ticket.status(),200);
                    const entry=target+'/api/classecho/v1/visit/'+(await ticket.json()).link;
                    const next=await context.newPage();
                    // Playwright routing only intercepts the initial URL in a redirect chain.
                    // Follow the actual server Location explicitly in the isolated browser.
                    const response303=await context.request.get('http://127.0.0.1:'+port+new URL(entry).pathname,{
                        headers:{'x-lab-user':String(index)},maxRedirects:0});
                    assert.equal(response303.status(),303);
                    const route=response303.headers().location;
                    assert.equal(route,'/classroom/410?tab=discussion');
                    const response=await next.goto(target+route,{waitUntil:'domcontentloaded',timeout:15000});
                    assert.equal(response.status(),200);
                    assert.equal(new URL(next.url()).pathname,'/classroom/410');
                    await next.locator('#classroom-activity-tab-discussion[aria-selected=true]').waitFor({state:'attached'});
                    assert.equal(page.url(),before);
                    assert.equal(await draft.inputValue(),'课堂问题，保留未发草稿');
                    const repeat=await next.goto(entry,{waitUntil:'domcontentloaded'});
                    assert.equal(repeat.status(),409);
                    assert((await next.locator('body').innerText()).includes('失效'));
                    await next.close();
                    fs.writeFileSync(path.join(out,'visit.json'),JSON.stringify({tab:'discussion',draft:true,replay:409}));
                }
            } catch(e) {
                console.log('Failure',String(e).replace(/[a-f0-9]{32}/ig,'*'));
                await page.screenshot({path:path.join(out,'failed.png')});
                console.log('Controls',await page.locator('#ce-locate').count(),await page.locator('[data-session-order]').count());
                throw e;
            } finally {await context.unrouteAll({behavior:'wait'});await context.close();}
        }
        fs.writeFileSync(path.join(out,'page.json'),JSON.stringify(results));
        console.log('Built classroom, teacher/student, keyboard, no extension, cleanup',results.length);
    } finally {await browser.close();}
}
run().catch(e=>{console.error(e);process.exitCode=1;});
