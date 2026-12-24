const {chromium} = require('playwright');
const fs = require('node:fs'), path = require('node:path'), assert = require('node:assert/strict');
const [box,out,origin]=process.argv.slice(2);
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);
const target='https://guardianangel.net.cn/classroom/11';
const ext=path.join(box,'extension');
const id='ccioefcgkmdfnmjnnldgfkbichmmpacd';
const read=file=>fs.readFileSync(file,'utf8');
const tpl=read('templates/classroom_main_v4.html');
const isAction=process.env.CE_TEST_ACTIONS==='1';
const actions=tpl.slice(tpl.indexOf('<div class="cw-session-actions"'),tpl.indexOf('<small id="cw-session-knowledge-status"'))
    .replace(/<div class="ce-actions"[\s\S]*?<\/div>/,block=>isAction?block:'')
    .replaceAll(/{%.*?%}/g,'').replaceAll(/{{.*?}}/g,'').replace('id="ce-locate" hidden','id="ce-locate"');
const js=read('static/js/classroom_page.js');
const controls=js.slice(js.indexOf("const locate = document.getElementById('ce-locate')"),js.indexOf("let sessionDetailLayer = null;"));
assert.ok(actions && controls);
const html='<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width"><style>'+
    read('static/css/tailwind-app.css')+read('static/css/classroom_workspace.css')+
    '</style><main class="classroom-page classroom-workspace-v2"><div class="teaching-session-modal-body">'+actions+'</div></main><script type=module src="/static/js/lab.js"></script>';
const modules=new Map([['/static/js/lab.js',"import {resolveClassroomSessionLink} from './classroom_workspace.js';window.APP_CONFIG={classOfferingId:11};let activeModalSession={id:53},sessions=[activeModalSession];"+controls+
    ";resetLocator();window.chooseStudent=()=>{resetLocator();activeModalSession.id=51;};"],
    ...['classecho_companion','classroom_workspace','ai_workspace_context','ai_workspace_capture',
        'whiteboard/renderer','whiteboard/constants','whiteboard/state','whiteboard/geometry','lq/layer',
        'ui_overlay_motion','ui_popover_geometry'].map(name=>['/static/js/'+name+'.js',read('static/js/'+name+'.js')])]);
const log={sizes:{},rounds:[]};
let degraded=false, throttle=0, limited=0, loseReceipt=false;
async function open(context) {
    const page=await context.newPage();
    page.on('pageerror',e=>console.error(e.message));
    await page.route('**/*',async route=>{
        const req=route.request(),u=new URL(req.url());
        if(u.origin!==new URL(target).origin)return route.abort();
        if(u.pathname==='/classroom/11')return route.fulfill({contentType:'text/html;charset=utf-8',body:html});
        if(modules.has(u.pathname))return route.fulfill({contentType:'application/javascript',body:modules.get(u.pathname)});
        if(u.pathname.startsWith('/api/classecho/v1/companion/surface/')||u.pathname.startsWith('/api/classecho/v1/companion/lesson')||u.pathname==='/api/classecho/v1/companion/approve'||u.pathname.startsWith('/api/classecho/v1/companion/actions/')) {
            if(degraded) return route.abort('internetdisconnected');
            if(throttle && u.pathname.endsWith('/reserve')){
                limited++;
                return route.fulfill({status:throttle,headers:{'Retry-After':'2'},body:'{}'});
            }
            if(loseReceipt && u.pathname.endsWith('/status')){
                loseReceipt=false;
                return route.abort('internetdisconnected');
            }
            const headers=req.headers();
            const r=await fetch(origin+u.pathname,{method:'POST',headers:{'content-type':'application/json',origin:headers.origin,
                'x-classecho-intent':headers['x-classecho-intent']},body:req.postData()});
            return route.fulfill({status:r.status,body:await r.text(),contentType:'application/json'});
        }
        return route.abort();
    });
    await page.goto(target);
    return page;
}
async function verify(page,kind) {
    const start=Date.now();
    await page.locator('#ce-locate').click();
    await page.waitForFunction(()=>document.querySelector('#ce-locate .lq-btn__label')?.textContent==='课声定位',null,{timeout:17000});
    const result=await page.locator('#ce-state').textContent();
    if (!result.includes(kind))throw Error('Expected '+kind+', got '+result.replace(/[0-9A-F]{6}/g,'*'));
    return Date.now()-start;
}
const percent=(values,q)=>values.slice().sort((a,b)=>a-b)[Math.ceil(q*values.length)-1];
async function exercises(page) {
    const submit=page.locator('#ce-submit'), choice=page.locator('#ce-action'), input=page.locator('#ce-password');
    const pick=kind=>choice.selectOption(kind);
    const marker=name=>fs.writeFileSync(path.join(box,name),'');
    const status=async expected=>{
        await page.waitForFunction(()=>!document.querySelector('#ce-submit').textContent.includes('取消'),null,{timeout:20000});
        const message=await page.locator('#ce-state').textContent();
        if(!message.includes(expected))throw Error(expected+' / '+message.replace(/[0-9A-F]{6}/g,'*'));
        assert.equal(await input.inputValue(),'');
    };
    const command=async(kind,expected,lost)=>{
        await pick(kind);
        if(kind==='login')await input.fill('Lab-only-credential-93');
        if(lost)marker(lost+'.drop');
        const start=Date.now();
        if(kind==='login')await input.press('Enter');
        else await submit.click();
        if(kind==='resume'){
            await page.locator('#ce-inquire').waitFor({state:'visible',timeout:10000});
            assert(await choice.isDisabled());
            await page.locator('#ce-locate').click();
            assert(await page.locator('#ce-actions').isHidden());
            await page.locator('#ce-locate').click();
            assert(await page.locator('#ce-inquire').evaluate(el=>document.activeElement===el));
            await page.locator('#ce-inquire').click();
        }
        await status(expected);
        log.rounds.push({kind,expected,lost,ms:Date.now()-start});
    };
    await page.locator('#ce-locate').click();
    await pick('login');
    await submit.click();
    await status('请先输入');
    for(const width of [320,375,768,1366]) {
        await page.setViewportSize({width,height:650});
        for(const control of [choice,input,submit]){
            const size=await control.boundingBox();
            assert(size && size.x>=0 && size.x+size.width<=width+1);
        }
        log.sizes[width]=await page.locator('#ce-actions').boundingBox();
        await page.screenshot({path:path.join(out,width+'.png')});
    }
    await pick('create');
    for(const code of [429,503]){
        throttle=code;
        const prior=limited;
        for(let i=0;i<2;i++){
            await submit.click();
            await status('秒后重试');
        }
        assert.equal(limited,prior+1);
        throttle=0;
        await page.waitForTimeout(2100);
    }
    log.throttled=limited;
    await command('login','课声已登录','ack');
    await pick('join');
    await submit.click();
    await status('暂无场次');
    await command('create','已开课','apply');
    await submit.click();
    await status('已开课，请选择');
    for(const intent of ['focusInteraction','openAssistant']){
        const result=await page.evaluate(async ({intent,page,quote})=>{
            const bridge=await import('/static/js/classecho_companion.js');
            const scope={offering:11,lesson:53,page}, signal=new AbortController().signal;
            try{
                let citation=null;
                if(intent==='openAssistant' && quote){
                    const {quotes}=await bridge.surfacePost('search',{...scope,query:'前缀'},signal);
                    if(quotes.length!==1 || quotes[0].page!==4 || quotes[0].text!=='路由按最长前缀匹配')
                        throw Error('unexpected page or excerpt');
                    citation=quotes[0].citation;
                }
                return await bridge.surfaceAction(scope,intent,signal,()=>{},()=>{},citation);
            }
            catch(e){return e.message;}
        },{intent,quote:process.env.CE_TEST_QUOTES==='1',page:read(path.join(box,'binding.lab'))});
        assert.equal(result,intent==='focusInteraction'?'located':'opened');
        log.surface={...log.surface,[intent]:result};
    }
    marker('assistant-close.lab');
    for(let i=0;i<100 && fs.existsSync(path.join(box,'assistant-close.lab'));i++)await page.waitForTimeout(50);
    assert(!fs.existsSync(path.join(box,'assistant-close.lab')));
    for(const [key,expected] of [['bookmark','录音电平'],['archive','个人设备'],['studio','录制台已打开']]) {
        await page.locator('[data-ce-lesson="'+key+'"]').click();
        await status(expected);
        log.rounds.push({key,expected});
    }
    marker('studio-close.lab');
    for(let i=0;i<100 && fs.existsSync(path.join(box,'studio-close.lab'));i++)await page.waitForTimeout(50);
    assert(!fs.existsSync(path.join(box,'studio-close.lab')));
    marker('pause.lab');
    await pick('pause');
    await submit.evaluate(btn => {
        btn.addEventListener('click',()=>{
            const start=performance.now();
            btn.addEventListener('click',()=>window.ceFeedback=btn.textContent.includes('取消')?performance.now()-start:-1,{once:true});
        },{capture:true,once:true});
    });
    await submit.click();
    await page.waitForFunction(()=>document.querySelector('#ce-state').textContent.includes('核对码'),null,{timeout:10000});
    log.feedback=await page.evaluate(()=>window.ceFeedback);
    assert(log.feedback>=0 && log.feedback<=100);
    for(const wait of [100,1900,13000]) {
        await page.waitForTimeout(wait);
        assert(await choice.isDisabled());
        assert((await submit.textContent()).includes('取消'));
    }
    await submit.click();
    await page.locator('#ce-inquire').click();
    await status('已取消');
    fs.unlinkSync(path.join(box,'pause.lab'));
    await command('pause','课堂已暂停');
    loseReceipt=true;
    await command('resume','课堂已继续');
    await command('end','已下课');
    marker('student.lab');
    await page.evaluate(()=>window.chooseStudent());
    await page.locator('#ce-locate').click();
    await command('login','课声已登录');
    await command('join','已加入课堂','apply');
    const step=async name=>{
        marker(name+'.lab');
        for(let i=0;i<260 && fs.existsSync(path.join(box,name+'.lab'));i++)await page.waitForTimeout(50);
        assert(!fs.existsSync(path.join(box,name+'.lab')),name);
    };
    await step('invited');
    await command('leave','已离场');
    await command('login','课声已登录');
    await command('logout','本机已退出');
    fs.unlinkSync(path.join(box,'student.lab'));
    await step('private');
    await page.reload();
    await page.locator('#ce-locate').click();
    const teach=async key=>page.locator('[data-ce-lesson="'+key+'"]').click();
    await teach('studio'); await status('录制台已打开');
    marker('meter.lab');
    await step('pcm');
    await teach('bookmark');await status('00:00:11');
    fs.unlinkSync(path.join(box,'meter.lab'));
    await step('seal');
    await teach('archive');await status('本课定稿');
    const list=page.locator('#ce-archive');
    await list.getByText(/版本 1/).click();
    await list.locator('article').first().waitFor();
    assert.equal(await list.locator('article').count(),10);
    assert.equal(await list.locator('script').count(),0);
    assert((await list.locator('article p').first().textContent()).includes('<script>'));
    assert(await page.evaluate(async()=>{
        const ctx=await import('/static/js/ai_workspace_context.js');
        const {capturePageImage}=await import('/static/js/ai_workspace_capture.js');
        let warning='';
        const result=await capturePageImage({notify:msg=>{warning=msg;}});
        return ctx.collectPageText()==='' && ctx.collectPageContext().page.path==='/manage/archive/classroom-recordings'
            && result===null && warning.includes('课堂实录');
    }));
    await list.getByText('下一页').click();
    await list.getByText(/测试片段 11/).waitFor();
    assert.equal(await list.locator('article').count(),2);
    for(const width of [320,375,1366]){
        await page.setViewportSize({width,height:730});
        await list.scrollIntoViewIfNeeded();
        assert(await list.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
        await page.screenshot({path:path.join(out,'sealed-'+width+'.png')});
    }
    await list.locator('article button').first().click();await status('选择对应的加密实录');
    await step('check');
    await page.locator('#ce-locate').click();
    assert.equal(await list.textContent(),'');
    assert.equal(await page.locator('[data-private-classroom-archive]').count(),0);
    log.private={aiContextBlocked:true,captureBlocked:true,stamp:11200,total:12,reviewSeq:11,cleaned:true};
    console.log('WPF and Web receipts',log.rounds.length);
}
async function main(){
    const context=await chromium.launchPersistentContext(path.join(box,'profile'),{channel:'chromium',headless:true,serviceWorkers:'allow',
        args:['--disable-extensions-except='+ext,'--load-extension='+ext,'--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND']});
    try {
        let [worker]=context.serviceWorkers();
        worker ??= await context.waitForEvent('serviceworker',{timeout:10000});
        assert.equal(worker.url(),'chrome-extension://'+id+'/worker.js');
        const stats=()=>worker.evaluate(()=>globalThis.stats);
        const page=await open(context);
        log.version=await page.evaluate(()=>navigator.userAgent);
        if(isAction)return await exercises(page);
        const began=Date.now();
        log.first=await verify(page,'已在课声选中');
        if(process.env.CE_TEST_RESOURCE==='1'){
            const tool=await context.newPage();
            await tool.route('**/*', route=>route.fulfill({contentType:'text/html',body:'<main>工具</main>'}));
            await tool.goto('https://guardianangel.net.cn/tools?tool='+'a'.repeat(32));
            log.tool=await tool.evaluate(id=>new Promise((resolve,reject)=>{
                const p=chrome.runtime.connect(id,{name:'ce.web.v1'});
                p.onMessage.addListener(m=>{resolve(m.state);p.disconnect();});
                p.onDisconnect.addListener(()=>reject(new Error('tool port closed')));
                p.postMessage({v:1,id:'b'.repeat(32),op:'resource',intent:'c'.repeat(32)});
            }),id);
            assert.equal(log.tool,'room');
            await tool.close();
        }
        if(process.env.CE_TEST_IDLE==='1'){
            const t=Date.now();
            const hits=[];
            page.on('request',req=>hits.push(new URL(req.url()).pathname));
            await page.waitForTimeout(900000);
            log.idle={seconds:(Date.now()-t)/1000,hits};
            assert.deepEqual(hits,[]);
            return;
        }
        for(const width of [320,375,768,1366]) {
            await page.setViewportSize({width,height:650});
            const size=await page.locator('#ce-locate').boundingBox();
            assert(size && size.x>=0 && size.x+size.width<=width+1);
            log.sizes[width]=size;
            await page.screenshot({path:path.join(out,width+'.png')});
        }
        for(let i=0;i<3;i++){
            const warm=await verify(page,'已在课声选中');
            degraded=true;
            const failed=await verify(page,'重试');
            degraded=false;
            const reconnect=await verify(page,'已在课声选中');
            log.rounds.push({warm,failed,reconnect});
        }
        fs.writeFileSync(path.join(box,'pause.lab'),'');
        await page.locator('#ce-locate').click();
        await page.waitForFunction(()=>document.querySelector('#ce-state').textContent.includes('核对码'));
        await page.locator('#ce-locate').click();
        await page.waitForTimeout(600);
        fs.unlinkSync(path.join(box,'pause.lab'));
        assert.equal(await page.locator('#ce-state').textContent(),'已取消。');
        await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true})));
        assert.equal(await page.locator('#ce-state').textContent(),'');
        await verify(page,'已在课声选中');
        const others=await Promise.all(Array.from({length:11},()=>open(context)));
        const pages=[page,...others];
        const ping=async(p,count)=>p.evaluate(async({id,count})=>{
            const port=chrome.runtime.connect(id,{name:'ce.web.v1'});
            const times=[];
            try {
                for(let i=0;i<count;i++){
                    const start=performance.now();
                    const result=await new Promise((resolve,reject)=>{
                        const req=crypto.randomUUID().replaceAll('-','');
                        function read(m){port.onMessage.removeListener(read);m.id===req?resolve(m.state):reject(Error('Cross channel'));}
                        port.onMessage.addListener(read);
                        port.postMessage({id:req,v:1,op:'hello'});
                    });
                    if(result!=='ready') throw Error(result);
                    times.push(performance.now()-start);
                }
            } finally {port.disconnect();}
            return times;
        },{id,count});
        const before=await stats();
        if(process.env.CE_TEST_CRASHES==='1'){
            const flag=path.join(box,'restart.lab');
            log.recovery=[];
            for(let i=0;i<20;i++){
                await ping(page,1);
                fs.writeFileSync(flag,'');
                const deadline=Date.now()+3500;
                while(fs.existsSync(flag) && Date.now()<deadline)await page.waitForTimeout(40);
                assert(!fs.existsSync(flag));
                await page.waitForTimeout(120);
                log.recovery.push(...await ping(page,1));
            }
            // Twelve deliberate preparations have exhausted this account's minute.
            // Keep the normal admission policy and verify recovery after a full window.
            await page.waitForTimeout(Math.max(0,61000-(Date.now()-began)));
            await verify(page,'已在课声选中');
            log.ipc=await stats();
            assert(log.ipc.connections>=21);
            console.log('Host restarts passed',log.recovery.length);
            return;
        }
        await Promise.all(pages.map(p=>ping(p,1)));
        const after=await stats();
        log.fanout={links:after.connections-before.connections,reads:after.sent-before.sent,clients:12};
        assert.equal(log.fanout.reads,1);
        assert(log.fanout.links<=1);
        for (let i=0;i<100;i++)await ping(pages[i%pages.length],1);
        log.reopenedPorts=100;
        log.warm=await ping(page,500);
        log.p95=percent(log.warm,.95);
        log.cold=[];
        for(let i=0;i<20;i++){
            await page.waitForTimeout(2650);
            log.cold.push(...await ping(page,1));
        }
        log.coldP95=percent(log.cold,.95);
        log.ipc=await stats();
        assert(log.ipc.connections>=21);
        assert(log.coldP95<2000 && log.p95<100);
        console.log({coldP95:log.coldP95,p95:log.p95,ipc:log.ipc,fanout:log.fanout});
    } finally {
        fs.writeFileSync(path.join(out,'browser.json'),JSON.stringify(log,null,2));
        await context.close();
    }
}
async function fallback() {
    const browser=await chromium.launch({channel:'chromium',headless:true,args:['--disable-extensions','--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND']});
    try {
        const context=await browser.newContext({hasTouch:true,viewport:{width:768,height:540}});
        const page=await open(context);
        for(let i=0;i<3;i++)await verify(page,'安装');
        assert((await page.locator('#ce-locate').boundingBox()).height>=44);
        assert(await page.getByText('学习材料').isVisible());
        await page.screenshot({path:path.join(out,'fallback.png')});
        await context.close();
    } finally {await browser.close();}
    const context=await chromium.launchPersistentContext(path.join(box,'profile'),{channel:'chromium',headless:true,
        args:['--disable-extensions-except='+ext,'--load-extension='+ext,'--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND']});
    try {
        // A brand-new profile can finish navigation before the unpacked extension installs.
        const worker=context.serviceWorkers()[0] ?? await context.waitForEvent('serviceworker',{timeout:10000});
        assert.equal(worker.url(),'chrome-extension://'+id+'/worker.js');
        const page=await open(context);
        await verify(page,'本机课声组件');
        await page.screenshot({path:path.join(out,'missing-host.png')});
        assert(await page.getByText('学习材料').isVisible());
    } finally {await context.close();}
    console.log('Disabled extension x3, touch target and missing host passed');
}
(process.argv[5]==='--fallback'?fallback():main()).catch(e=>{console.error(e);process.exitCode=1;});
