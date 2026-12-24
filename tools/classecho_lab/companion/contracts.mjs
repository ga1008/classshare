import {readFileSync} from 'node:fs';
import {createHash} from 'node:crypto';
import assert from 'node:assert/strict';
import {classroom,valid,allowedReply,validSurface,surfaceReply} from '../../../extensions/classecho/validation.js';
const read = path=>JSON.parse(readFileSync(new URL(path,import.meta.url),'utf8'));
const manifest=read('../../../extensions/classecho/manifest.json');
assert.deepEqual(manifest.permissions,['nativeMessaging']);
assert.deepEqual(manifest.externally_connectable,{matches:['https://guardianangel.net.cn/*']});
assert(!manifest.content_scripts && !manifest.host_permissions && !manifest.web_accessible_resources);
const id=createHash('sha256').update(Buffer.from(manifest.key,'base64')).digest('hex').slice(0,32).replace(/./g,c=>String.fromCharCode(97+parseInt(c,16)));
assert.equal(id,'ccioefcgkmdfnmjnnldgfkbichmmpacd');
const origin='https://guardianangel.net.cn';
const sender={origin,url:origin+'/classroom/11',tab:{id:1,incognito:false},documentId:'lab',documentLifecycle:'active',frameId:0};
assert.equal(classroom(sender),11);
const blocked=[{origin:'null'},{frameId:2},{tab:{id:2,incognito:true}},{tab:null},{documentId:null},{documentLifecycle:'cached'},{id},...[
    origin+'/classroom/11?session_id=51&session_id=52',origin+'/classroom/11?session_id=x',origin+'/classroom/0',origin+'/classroom/1/2',
    'http://guardianangel.net.cn/classroom/11',origin+'.example.com/classroom/11',origin+':9443/classroom/11',origin+'/exam/1',
    'https://user@guardianangel.net.cn/classroom/11',origin+'/','file:///classroom/11'].map(url=>({url}))];
for(const variant of blocked)assert.equal(classroom({...sender,...variant}),null);
const toolID='a'.repeat(32);
const handoff={v:1,id:toolID,op:'resource',intent:'b'.repeat(32)};
for(const path of ['/tools','/manage/library/tools']){
    const url=origin+path+'?tool='+toolID;
    const where=classroom({...sender,url});
    assert.equal(where,'tool');
    assert(valid(handoff,where));
    assert(!valid(handoff,11));
    assert(!valid({...handoff,url},where));
    assert(!valid({...handoff,intent:'1'},where));
    assert(!valid({v:1,id:toolID,op:'prepare',lesson:1,offering:11},where));
    for(const suffix of ['&mode=edit','&tool='+toolID,'/extra'])assert.equal(classroom({...sender,url:url+suffix}),null);
}
assert(allowedReply({v:1,id:toolID,state:'accepted'},'resource'));
assert(!allowedReply({v:1,id:toolID,state:'accepted'},'commit'));
const vectors=read('../../../docs/classecho-companion-v1.json');
for(const q of vectors.accept)assert(valid(q,11));
for(const q of vectors.reject)assert(!valid(q,11));
const extra=['token','path','url','user','role','device_id','request_id','password','proof','cookie'];
for(const q of vectors.accept)for(const field of extra)assert(!valid({...q,[field]:1},11));
const r={v:1,id:vectors.accept[0].id,state:'ready'};
assert(allowedReply(r,'hello'));
assert(!allowedReply(r,'locate'));
assert(!allowedReply({...r,token:'never'},'hello'));
assert(!allowedReply({...r,v:2},'hello'));
for(const state of ['confirmed','unknown','syncing']){
    assert(allowedReply({...r,state},'commit'));
    assert(!allowedReply({...r,state},'stage'));
    assert(!allowedReply({...r,state,token:'never'},'commit'));
}
for(const field of ['body','rec','segment','path','note','file','token','password','hash','ms']) {
    assert(!valid({...vectors.accept.find(x=>x.op==='lesson'),[field]:'never'},11));
    if(field!=='ms')assert(!allowedReply({...r,state:'marked',ms:3100,[field]:'never'},'lesson'));
}
for(const op of ['lesson','lessonCheck']) {
    assert(allowedReply({...r,state:'marked',ms:3100},op));
    for(const ms of [-1,1.3,'3',86400001,null])assert(!allowedReply({...r,state:'marked',ms},op));
}
console.log(JSON.stringify({id,blocked:blocked.length,accepted:vectors.accept.length,rejected:vectors.reject.length+extra.length*vectors.accept.length}));

const scope = {v:2,id:'a'.repeat(32),page:'b'.repeat(64),lesson:51,offering:11};
for(const [op,state] of Object.entries({hello:'ready',focusInteraction:'located',openAssistant:'opened',cancel:'cancelled'})){
    const q={...scope,op,...op==='hello'?{}:{ticket:'a'.repeat(32)}};
    const reply={v:2,id:q.id,state};
    assert(validSurface(q,11) && !valid(q,11));
    assert(surfaceReply(reply,op) && !allowedReply(reply,op));
    assert(!validSurface(q,12));
    for (const extra of [{v:1},{op:'publish'},{intent:'openAssistant'},{offering:'11'},{lesson:0},
        {channel:q.id},{page:'b'.repeat(63)},{ticket:'invalid'},{body:'x'.repeat(4097)},{token:q.id}]){
        assert(!validSurface({...q,...extra},11));
    }
    for(const extra of [{token:q.id},{state:'marked'},{v:1},{id:'bad'},{state:null}]){
        assert(!surfaceReply({...reply,...extra},op));
    }
}
console.log('PASS v2 explicit op, scope, request and reply types, extra field rejection');
