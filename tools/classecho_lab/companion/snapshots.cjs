// Chromium runs the original controllers and their current replacements against
// delayed, synthetic responses. No external page, classroom or credentials.
const {chromium}=require('playwright');
const fs=require('node:fs'), path=require('node:path'), assert=require('node:assert/strict');
const {execFileSync}=require('node:child_process');
const out=path.resolve(process.argv[2]);
const evidence=path.resolve('.codex-temp/evidence')+path.sep;
assert(out.startsWith(evidence));
const baseline='db0eba732d3360da05ae7fb76dc92bf1bec09192';
const origin='http://127.0.0.1:19287';
const fixture=`<!doctype html><meta charset="utf-8">
<section data-poll-root data-class-offering-id="410" data-role="teacher"><div data-poll-content></div></section>
<section data-interaction-root data-class-offering-id="410"><div data-interaction-content></div></section>
<script type="module">
 import {initClassroomInteractions} from '/classroom_interactions.js';
 import {initClassroomPolls} from '/classroom_polls.js';
 window.views=[initClassroomPolls(),initClassroomInteractions()];
 window.hint=(count=1)=>{for(let n=0;n<count;n++)for(const kind of ['poll','interaction'])
    window.dispatchEvent(new CustomEvent('classroom:'+kind+'-ws',{detail:{class_offering_id:410}}));};
 // Headless Chromium exposes all tabs as visible. Feed the real listener
 // deterministic visibility transitions, leaving timers and HTTP untouched.
 window.hide=value=>{Object.defineProperty(document,'hidden',{value,configurable:true});
    document.dispatchEvent(new Event('visibilitychange'));};
</script>`;
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(ok){for(let i=0;i<150;i++){if(await ok())return;await pause(30);}throw Error("Timed out "+ok);}
async function run(browser,old){
    const ctx=await browser.newContext({serviceWorkers:'block'});
    const tabs=[], errors=[], log=[], pending=new Map(), gate={};
    let version=1, mode='ok', concurrent=0;
    const mods={};
    for(const name of ['classroom_polls','classroom_interactions']){
        const file='static/js/'+name+'.js';
        mods['/'+name+'.js']=old?execFileSync('git',['show',baseline+':'+file],{encoding:'utf8'}):fs.readFileSync(file,'utf8');
    }
    mods['/auth.js']='export function reportAuthFailure(){}';
    mods['/lq/layer.js']='export function getLayerSystem(){}';
    mods['/ui.js']='export function escapeHtml(a){return String(a);}export function showToast(){}export function formatDate(){return "";}';
    for(const name of ['classroom_snapshot','api','classecho_quiz'])mods['/'+name+'.js']=fs.readFileSync('static/js/'+name+'.js','utf8');
    await ctx.route('**/*',async route=>{
        const req=route.request(), url=new URL(req.url());
        if(url.origin!==origin)return route.abort();
        const name=url.pathname;
        if(name==='/')return route.fulfill({contentType:'text/html',body:fixture});
        if(mods[name])return route.fulfill({contentType:'text/javascript',body:mods[name]});
        if(!name.endsWith('/snapshot'))return route.abort();
        const tab=tabs.indexOf(req.frame().page()), type=name.includes('/polls/')?'poll':'interaction';
        const id=tab+'-'+type, v=version, phase=mode;
        log.push({tab,type,v,phase,validator:Boolean(req.headers()['if-none-match'])});
        pending.set(id,(pending.get(id)||0)+1);concurrent=Math.max(concurrent,pending.get(id));
        if(phase==='hold')await gate.block;
        const options={contentType:'application/json',headers:{ETag:'W/"'+v+'"','Cache-Control':'private, no-store'}};
        const missed=log.filter(r=>r.phase==='miss' && r.type===type && r.tab===tab).length;
        if(phase==='deny'){options.status=403;options.body='{"detail":"已撤权"}';}
        else if((phase==='miss' && missed===1) || (phase==='ok' && req.headers()['if-none-match']===options.headers.ETag))options.status=304;
        else if(phase==='slow'){options.status=503; options.headers['retry-after']='1';options.body='{"detail":"稍后"}';}
        else options.body=JSON.stringify({status:'ok',view:phase==='user'?'new':'initial',snapshot:{
            version:v,role:'teacher',can_create:true,summary:{active:v},polls:[],active_activities:[],recent_activities:[],signals:[],
        }});
        pending.set(id,pending.get(id)-1);
        await route.fulfill(options);
    });
    const all=async n=>Promise.all(tabs.map(p=>p.evaluate(k=>window.hint(k),n)));
    const wait=async (p,n)=>p.waitForFunction(v=>window.views?.every(x=>x.getSnapshot()?.version===v),n,{timeout:4000});
    try{
        for(let n=0;n<3;n++){
            const tab=await ctx.newPage();
            tab.on('pageerror',e=>errors.push(e.message));
            tabs.push(tab);await tab.goto(origin);await wait(tab,1);
            if(n)await tab.evaluate(()=>hide(true));
        }
        const first=tabs[0];
        await first.locator('[data-interaction-create-open]').first().click();
        const draft=first.locator('input[name="title"]');
        await draft.fill('教师草稿'.repeat(20));
        const counts=[];
        for(let n=2;n<=7;n++){
            const base=log.length;
            version=n;await all(20);await wait(first,n);await pause(130);
            counts.push(log.length-base);
        }
        if(!old)assert.equal(await draft.inputValue(),'教师草稿'.repeat(20));
        const hiddenReads=log.filter(r=>r.tab && r.v>1).length;
        const total=log.length-6;
        for(const tab of tabs.slice(1)){
            await tab.evaluate(()=>hide(false));await wait(tab,7);await tab.evaluate(()=>hide(true));
        }
        const restored=log.length-6-total;
        if(old)return {counts,total,restored,hiddenReads};
        assert.equal(hiddenReads,0);assert.equal(restored,4);
        const start=log.length;
        mode='hold';version=8;gate.block=new Promise(r=>gate.release=r);
        await all(20);await until(()=>log.length===start+2);
        version=9;await all(20);await pause(330);assert.equal(log.length,start+2);
        mode='ok';gate.release();await wait(first,9);await pause(400);
        assert.equal(log.length,start+4);assert.equal(concurrent,1);
        const before=log.length;
        await first.evaluate(async()=>{(await import('/api.js')).clearConditionalCache();});
        mode='miss';version=10;await all(1);
        await wait(first,10);mode='ok';await pause(350);
        assert.equal(log.length,before+4);assert(log.slice(before).every(r=>!r.validator));
        await draft.dispatchEvent('compositionstart');
        version=11;await all(1);await pause(450);
        assert.equal(await first.evaluate(()=>views[1].getSnapshot().version),10);
        await draft.dispatchEvent('compositionend');
        await wait(first,11);
        mode='slow';version=12;const base=log.length;await all(1);
        await until(()=>log.length>=base+2);mode='ok';await all(20);await pause(550);
        assert.equal(log.length,base+2);await wait(first,12);
        for(const failure of ['user','deny']){
            const tab=failure==='user'?tabs[1]:tabs[2];
            mode=failure;version++;
            await tab.evaluate(()=>hide(false));
            await tab.waitForFunction(()=>window.views.every(x=>x.getSnapshot()===null),null,{timeout:4000});
            assert.equal(await tab.locator('[role="alert"]').count(),2);
        }
        assert.deepEqual(errors,[]);
        return {counts,total,restored,hiddenReads,concurrent,tail:9,empty304:'one retry',draft:'80 Chinese characters',
                sessionChange:true,denied:true,backoff:true,log};
    }finally{gate.release?.();await ctx.close();}
}
(async()=>{
    const browser=await chromium.launch({channel:'chromium',headless:true,args:['--disable-extensions','--host-resolver-rules=MAP * ~NOTFOUND']});
    try{
        const v0=await run(browser,true), current=await run(browser,false);
        const reduction=100*(1-(current.total+current.restored)/(v0.total+v0.restored));
        assert(reduction>=50);
        fs.writeFileSync(out,JSON.stringify({baseline,v0,current,reduction},null,2));console.log('Snapshot comparison OK',reduction);
    }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
