// Production assets, synthetic accounts and loopback APIs. Only the native window is simulated here.
const {chromium,firefox,webkit}=require('playwright');
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const [out,port]=process.argv.slice(2);
const target='https://guardianangel.net.cn', loop='http://127.0.0.1:'+port;
const results=[];
async function scenario(engine,name,opts={},mobile=false){
    const browser=await engine.launch({headless:true,...opts});
    const context=await browser.newContext({serviceWorkers:'block',reducedMotion:'reduce',hasTouch:true,
        viewport:mobile?{width:320,height:568}:{width:1280,height:780},
        ...(mobile?{userAgent:'Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 Version/18.0 Mobile Safari/604.1'}:{})});
    const page=await context.newPage();
    const failures=[],requests=[];
    // The discussion socket is unrelated to the HTTP interaction fixture.
    await context.routeWebSocket('**/*',()=>{});
    let user=0;
    page.on('pageerror',e=>failures.push(e.message.slice(0,130)));
    page.setDefaultTimeout(8000);
    await context.route('**/*',async route=>{
        const req=route.request(), u=new URL(req.url());
        if(u.origin!==target)return route.abort();
        if(u.pathname.includes('/companion/'))requests.push(u.pathname.split('/').pop());
        const response=await context.request.fetch(loop+u.pathname+u.search,{method:req.method(),
            headers:{origin:target,'x-lab-user':String(user),'user-agent':req.headers()['user-agent'],
                'x-classecho-intent':req.headers()['x-classecho-intent']||'',
                'content-type':req.headers()['content-type']||'application/json'},
            data:req.postDataBuffer()||undefined,maxRedirects:0,maxRetries:req.method()==='GET'?2:0});
        if(response.status()>=400 && u.pathname.includes('surface/'))console.error(u.pathname,response.status());
        try { await route.fulfill({response}); }
        catch (error) {
            // A previous document's asset may already have been cancelled by navigation.
            if (req.method()!=='GET' || !/Route is already handled|Target .*closed/.test(error.message)) throw error;
        }
    });
    const button=page.locator('#ce-surface-open');
    const entry=page.locator('#ce-surface-interaction');
    const connect=page.locator('#ce-surface-connect');
    const back=page.locator('#ce-surface-focus');
    const state=page.locator('#ce-surface-state');
    const screen=file=>page.screenshot({path:path.join(out,name+'-'+file+'.png')});
    const open=async()=>{
        await page.goto(target+'/classroom/410?session_id=510',{waitUntil:'domcontentloaded',timeout:25000});
        await page.waitForTimeout(1150);
        if(!await button.isVisible())await page.locator('[data-session-order="1"]:visible').first().click();
        await button.waitFor();
    };
    try{
        await open();
        assert.deepEqual(requests,[]);
        await button.click();
        await state.waitFor();
        await page.waitForTimeout(1950);
        await screen('ready');
        if(mobile || name==='webkit'){
            assert(!await connect.isVisible());
            assert(!/安装|扩展/.test(await state.textContent()));
        }else{
            await connect.click();
            await state.filter({hasText:/扩展|连接|组件/}).waitFor();
            await back.waitFor();
            assert(!requests.length);
        }
        await page.locator('#ce-lesson-search summary').click();
        const term=page.locator('#ce-lesson-term');
        await term.fill('没有这个术语');
        await page.locator('#ce-lesson-find').click();
        await state.filter({hasText:'未找到'}).waitFor();
        await term.fill('最长前缀');
        await term.press('Enter');
        await page.locator('#ce-lesson-quote').filter({hasText:'路由按最长前缀匹配'}).waitFor();
        await screen('lesson');
        assert.deepEqual(requests.splice(0),['search','search']);
        await page.keyboard.press('Escape');
        await button.waitFor();
        await page.waitForFunction(()=>document.activeElement?.id==='ce-surface-open');
        await button.click();
        await back.click();
        await entry.waitFor();
        await screen('interaction');
        assert.equal(await page.locator('#classroom-activity-tab-interaction').getAttribute('aria-selected'),'true');
        if(name==='chromium'){
            await page.exposeFunction('testNative',async(op,body)=>{
                const response=await context.request.post(loop+'/lab-host/'+op,{data:body});
                assert.equal(response.status(),200);
                return (await response.json()).state;
            });
            await page.evaluate(()=>{
                window.trace=[];
                window.mode='update';
                const event=()=>{
                    const handlers=new Set();
                    return {addListener:f=>handlers.add(f),removeListener:f=>handlers.delete(f),
                        emit:x=>{for(const f of [...handlers])f(x);}};
                };
                window.classEchoBridge={surface:2,connect(id,options){
                    if(options.name!=='ce.web.v2')throw Error('channel');
                    const onMessage=event(),onDisconnect=event(),channel=crypto.randomUUID().replaceAll('-','');
                    return {onMessage,onDisconnect,disconnect:()=>onDisconnect.emit(),async postMessage(q){
                        if (/路由|前缀|citation|ordinal|revision|material/.test(JSON.stringify(q))) throw Error('quote leak');
                        window.trace.push(q.op);
                        const {v,id,op,...scope}=q;
                        if(mode==='slow')return;
                        const reply=state=>onMessage.emit({v,id,state,channel});
                        if(['update','host','denied','conflict'].includes(mode))return reply(mode);
                        const hello=op==='hello';
                        await testNative(hello?'prepare':'redeem',{...scope,channel,...hello?{}:{intent:op}});
                        if(!hello && mode==='lost')return onDisconnect.emit();
                        reply(hello?'ready':op==='openAssistant'?'opened':'located');
                    }};
                }};
            });
            await entry.click();
            const {default:AxeBuilder}=require('@axe-core/playwright');
            const accessibility=await new AxeBuilder({page}).include('#ce-surface').analyze();
            const review=a=>a.map(x=>({id:x.id,impact:x.impact,nodes:x.nodes.length}));
            fs.writeFileSync(path.join(out,'axe.json'),JSON.stringify({
                violations:review(accessibility.violations),incomplete:review(accessibility.incomplete),
                passed:accessibility.passes.length},null,2));
            assert.deepEqual(review(accessibility.violations.filter(x=>['serious','critical'].includes(x.impact))),[]);
            for(const [mode,message] of [['update','新版'],['host','本机连接组件'],['denied','允许'],['conflict','同一节课']]){
                await page.evaluate(m=>window.mode=m,mode);
                await connect.click();
                await state.filter({hasText:message}).waitFor();
            }
            for(const [width,height] of [[960,700],[720,512],[640,360],[375,560],[320,300]]){
                await page.setViewportSize({width,height});
                await page.waitForTimeout(225);
                const dims=await page.evaluate(()=>[document.documentElement.scrollWidth,...['connect','focus','close'].map(
                    k=>document.getElementById('ce-surface-'+k).getBoundingClientRect().toJSON())]);
                assert(dims[0]<=width+1,JSON.stringify(dims));
                for(const b of dims.slice(1))assert(b.width>0 && b.y>=-1 && b.right<=width+1 && b.bottom<=height+1,JSON.stringify(dims));
                await screen(String(width));
            }
            await page.setViewportSize({width:640,height:360});
            await page.evaluate(()=>document.body.style.zoom='2');
            await page.waitForTimeout(160);
            await connect.scrollIntoViewIfNeeded();
            const zoomed=await connect.boundingBox();
            assert(zoomed && zoomed.x>=-1 && zoomed.x+zoomed.width<=641 && zoomed.y>=-1 &&
                zoomed.y+zoomed.height<=361,JSON.stringify(zoomed));
            await screen('zoom200');
            await page.evaluate(()=>{document.body.style.zoom='';window.mode='slow';});
            await connect.click();
            await page.locator('#ce-surface-cancel').click();
            await state.filter({hasText:'停止'}).waitFor();
            await page.setViewportSize({width:1280,height:800});
            await page.evaluate(()=>window.mode='lost');
            await connect.click();
            await connect.filter({hasText:'查询结果'}).waitFor();
            await connect.click();
            await state.filter({hasText:'已核销'}).waitFor();
            assert.deepEqual(requests,['features','reserve','status']);
            await page.evaluate(()=>window.mode='success');
            await connect.click();
            await state.filter({hasText:'已打开'}).waitFor();
            await screen('opened');
            await back.click();
            await page.locator('#ce-surface').waitFor({state:'hidden'});
            assert.deepEqual(requests,['features','reserve','status','features','reserve','features','reserve']);
            assert.deepEqual((await page.evaluate(()=>window.trace)).filter(op=>op!=='hello'),
                ['openAssistant','openAssistant','focusInteraction']);
            await entry.click();
            await page.locator('#ce-lesson-search summary').click();
            await term.fill('请帮我查一下课件里的最长前缀在哪一页？');
            await term.press('Enter');
            await connect.filter({hasText:'引用到本课'}).click();
            await state.filter({hasText:'核对引用'}).waitFor();
            assert.deepEqual(requests.slice(-3),['search','features','quote']);
            await page.keyboard.press('Escape');
            await entry.waitFor();
            const send=()=>context.request.post(loop+'/lab-host/return',{data:{offering:410,lesson:510}});
            assert.equal((await send()).status(),200);
            // A Windows dialog can release focus before the WebView receives it.
            await page.evaluate(()=>{
                Object.defineProperty(document,'hasFocus',{configurable:true,value:()=>false});
                window.dispatchEvent(new CustomEvent('classecho:return',{detail:510}));
            });
            await page.waitForTimeout(200);
            assert(!requests.includes('pending'));
            await page.evaluate(()=>{ delete document.hasFocus; window.dispatchEvent(new Event('focus')); });
            await page.locator('#ce-return-check').waitFor();
            await page.locator('#ce-return-dismiss').click();
            assert.equal((await send()).status(),200);
            await page.goto(target+'/classroom/410?tab=interaction&session_id=510&ce_return=1',{waitUntil:'domcontentloaded'});
            await page.locator('#ce-return-check').waitFor();
            assert(!page.url().includes('ce_return'));
            await screen('returned');
            assert.equal(requests.filter(x=>x==='pending').length,2);
            await page.locator('#ce-return-check').click();
            const prompt=page.locator('[data-interaction-create-form] [name="prompt"]');
            await prompt.fill('未提交的题目（不交给助教）');
            await prompt.evaluate(el=>{
                el.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));
                const submit=new Event('submit',{bubbles:true,cancelable:true});
                el.form.dispatchEvent(submit);
                if (!submit.defaultPrevented)throw Error('IME submission');
                el.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true}));
            });
            assert.equal((await send()).status(),200);
            await page.evaluate(()=>window.dispatchEvent(new CustomEvent('classecho:return',{detail:510})));
            await page.locator('#ce-return-check').click();
            assert.equal(await prompt.inputValue(),'未提交的题目（不交给助教）');
        }
        const before=requests.length;
        user=1;
        await page.goto(target+'/classroom/410?tab=interaction',{waitUntil:'domcontentloaded',timeout:25000});
        const form=page.locator('[data-interaction-respond]').first();
        await form.waitFor({timeout:15000});
        assert.equal(await page.locator('#ce-surface').count(),0);
        const options=form.locator('input[type=radio]');
        const choice=await options.first().isChecked()?1:0;
        await form.locator('label').nth(choice).click();
        const result=page.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/respond'));
        await form.locator('button[type=submit]').click();
        assert.equal((await result).status(),200);
        await form.getByText('已选择：',{exact:false}).waitFor();
        await screen('answered');
        assert.equal(requests.length,before);
        assert.deepEqual(failures,[]);
        results.push({name,requests,studentAnswered:true,pass:true});
        fs.writeFileSync(path.join(out,'surfaces.json'),JSON.stringify(results,null,2));
    }catch(e){
        console.error(name,requests,failures,await state.count(),await state.textContent({timeout:300}).catch(()=>''),await page.evaluate(()=>window.trace));
        await screen('failure');throw e;
    }finally{
        // Terminate the synthetic document first. Waiting on a live classroom's
        // own background refresh while tearing down its routes can deadlock.
        await page.close({runBeforeUnload:false});
        await context.unrouteAll({behavior:'ignoreErrors'});
        await browser.close();
    }
}
(async()=>{
    await scenario(chromium,'chromium',{channel:'chromium'});
    for(const channel of ['chrome','msedge'])await scenario(chromium,channel,{channel,args:['--disable-extensions']});
    for(const [engine,name] of [[firefox,'firefox'],[webkit,'webkit']])if(fs.existsSync(engine.executablePath()))await scenario(engine,name);
    await scenario(chromium,'mobile',{channel:'chromium'},true);
})().catch(e=>{console.error(e);process.exitCode=1;});
