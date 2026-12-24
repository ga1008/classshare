// Transport fault injection for the real lazy controller, no credentials or browser state.
import assert from 'node:assert/strict';
import {surfaceAction} from '../../../static/js/classecho_companion.js';
const scope = {page:'a'.repeat(64),offering:11,lesson:51};
const requests=[], ports=[];
globalThis.window=globalThis;
globalThis.document={hidden:false,hasFocus:()=>true};
globalThis.fetch=async (url, options)=>{
    const op=url.split('/').at(-1);
    requests.push(op);
    assert.equal(options.credentials,'same-origin');
    assert.equal(options.redirect,'error');
    assert.equal(options.headers['X-ClassEcho-Intent'],'surface-v2');
    if(op==='features')return Response.json({schema:1,run_id:'f'.repeat(32),epoch:1,version:1,expires_at:2000000000,
        features:{openAssistant:true}});
    return Response.json({ticket:'d'.repeat(32)});
};
function bus(){
    const handlers=new Set();
    return {addListener:f=>handlers.add(f),removeListener:f=>handlers.delete(f),emit:v=>handlers.forEach(f=>f(v))};
}
function adapter(mode){
    return {surface:2,connect(_,options){
        const onMessage=bus(),onDisconnect=bus(),disconnect=()=>onDisconnect.emit();
        const port={version:options.name,ops:[]};
        ports.push(port);
        return {onMessage,onDisconnect,disconnect,postMessage({op,v,id}){
            port.ops.push(op);
            if(mode==='missing'||(mode==='v1'&&v===2))return disconnect();
            if(v===1)return onMessage.emit({v,id,state:'ready'});
            if(mode==='lost'&&op!=='hello')return disconnect();
            const state=op!=='hello'?'opened':['success','lost','oversize'].includes(mode)?'ready':mode;
            onMessage.emit({v,id,state,channel:'c'.repeat(32),...mode==='oversize'?{text:'x'.repeat(4096)}:{}});
        }};
    }};
}
for(const [mode,expected] of Object.entries({missing:'extension',v1:'update',host:'host',denied:'denied',
    unavailable:'unavailable',update:'update',oversize:'update',lost:'retry',success:'opened'})){
    ports.length=requests.length=0;
    globalThis.chrome={runtime:adapter(mode)};
    let receipt;
    const result=await surfaceAction(scope,'openAssistant',new AbortController().signal,
        ()=>{},ref=>{receipt=ref;}).catch(e=>e.message);
    assert.equal(result,expected,mode);
    assert.equal(Boolean(receipt),mode==='lost');
    const sent=mode==='lost'||mode==='success';
    assert.deepEqual(requests,sent?['features','reserve']:[]);
    assert.equal(ports.flatMap(p=>p.ops).filter(op=>op==='openAssistant').length,Number(sent));
    for(const port of ports)if(port.version==='ce.web.v1')assert.deepEqual(port.ops,['hello']);
}
ports.length=requests.length=0;
globalThis.chrome={runtime:{connect:()=>assert.fail('must never change transport')}};
for(const host of [{surface:1},adapter('denied'),adapter('lost')]){
    globalThis.classEchoBridge=host;
    const result=await surfaceAction(scope,'openAssistant',new AbortController().signal,()=>{},()=>{}).catch(e=>e.message);
    assert(['update','denied','retry'].includes(result));
}
assert.deepEqual(requests,['features','reserve']);
console.log('PASS 9 extension scenarios, 3 embedded scenarios; lost response keeps receipt, no write replay');

const {surfacePost,surfaceMessage}=await import('../../../static/js/classecho_companion.js');
let count=0;
globalThis.fetch=async ()=>{count++;return new Response(null,{status:429,headers:{'Retry-After':'3'}});};
for(let i=0;i<2;i++){
    const error=await surfacePost('features',{}).catch(e=>e);
    assert.equal(error.message,'throttled');
    assert.match(surfaceMessage(error),/秒后重试/);
}
assert.equal(count,1);
console.log('PASS server Retry-After is respected before the next read');
