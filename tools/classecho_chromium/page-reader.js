// A fixed reader, evaluated in an isolated world. No application JS, arbitrary selectors,
// request bodies, cookies, web storage, query strings, form values or hidden markup.
(() => {
    const mode = "__MODE__";
    const forbidden = document.querySelector('input[type="password"],input[autocomplete="one-time-code"],input[autocomplete*="cc-"]');
    if (forbidden) return {blocked:true};
    const resources = performance.getEntriesByType('resource');
    if (mode === 'ready') return {ready: document.readyState === 'complete', count:resources.length,
        length:document.body?.childElementCount||0, height:document.documentElement.scrollHeight};
    const rows = [];
    let skipped = 0, bytes = 0, size = 0, hidden = 0, cached = 0;
    const clean = str => String(str || '').slice(0,1200).replace(/\s+/g,' ').trim()
        .replace(/(?:https?:\/\/|www\.)[^\s<>]+/gi, '[链接]')
        .replace(/(?:bearer\s+|ce1_|sk-)[\w.~-]+/gi,'[凭据]')
        .replace(/(?:password|token|secret|session|authorization|cookie|密码|验证码)\s*[:=：]\s*\S+/gi,'[已隐藏]')
        .replace(/[\w.+-]+@[\w.-]+\.[a-z]{2,}/gi,'[邮箱]')
        .replace(/\b(?:\d[ -]?){11,19}\b/g,'[号码]')
        .replace(/[0-9A-Za-z_=-]{32,}/g,'[长标识]');
    const put = (type, text, extra) => {
        if (!text) return;
        if (rows.length>=650 || size+text.length>52000) {skipped++;return;}
        size+=text.length;
        rows.push({type,text,...extra});
    };
    if (mode==='network'||mode==='cache'||mode==='refresh'){
        for(const r of resources.slice(-500)){
            const kind = ({img:'image',image:'image',link:'style',css:'style',script:'script',
                xmlhttprequest:'fetch',fetch:'fetch',video:'media',audio:'media'})[r.initiatorType]||'other';
            bytes+=r.transferSize;
            let where='跨域';
            try{
                const url=new URL(r.name);
                if(url.origin===location.origin){
                    const name=url.pathname.split('/').pop();
                    where='本站'+(/^[\w.-]{1,40}\.(css|js|png|svg|webp|jpg|woff2|mp4)$/i.test(name)?' '+clean(name):'');
                }
            }catch{}
            const hit = r.deliveryType==='cache';
            if(hit) cached++;
            else if(!r.transferSize) hidden++;
            put(kind,where+' '+kind+' '+(r.responseStatus||'状态未知')+' '+Math.round(r.duration)+'ms 传输'+r.transferSize+'B 解码'+r.decodedBodySize+'B'+(hit?' 缓存':''),
                {bytes:r.transferSize,decoded:r.decodedBodySize});
        }
    }
    const visible=mode==='visible', source=mode==='source';
    let traversed=0;
    if (document.body && (visible||source||mode==='document'||mode==='refresh')) {
        const walker=document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT|NodeFilter.SHOW_TEXT,{
            acceptNode(node){
                if(node.nodeType===3) return node.nodeValue.trim()?1:3;
                if(node.matches('form,script,noscript,style,template,svg,textarea,select,input,option,iframe,object,embed,[hidden],[aria-hidden=true],[data-private],[data-sensitive],[contenteditable]:not([contenteditable=false]),[role=textbox],[autocomplete]'))return 2;
                return 1;
            }
        });
        let n;
        while((n=walker.nextNode()) && ++traversed<=12000){
            if(size>51000||rows.length>=650){skipped++;break;}
            const el=n.nodeType===3?n.parentElement:n;
            if(!el || el.isContentEditable)continue;
            const tag=el.localName;
            if(n.nodeType===1 && !['img','video','canvas'].includes(tag)
                && !(source&&['main','table','section','article','nav','header','footer','ul','ol'].includes(tag)))continue;
            const rect=el.getBoundingClientRect();
            if(!rect.width || !rect.height || (visible && (rect.bottom<=0||rect.top>=innerHeight||rect.right<=0||rect.left>=innerWidth)))continue;
            if(!el.checkVisibility({opacityProperty:true,visibilityProperty:true}))continue;
            const group=el.closest('h1,h2,h3,h4,h5,h6')?'heading':el.closest('table')?'table':el.closest('a')?'link':
                ['img','canvas','video'].includes(tag)?'image':'text';
            const text=clean(n.nodeType===3?n.nodeValue:el.getAttribute('alt')||el.getAttribute('aria-label'));
            if(source) {
                const path=[];
                for(let item=el;item && path.length<5;item=item.parentElement)path.unshift(item.localName.slice(0,32));
                put(group,'<'+path.join('> <')+'> '+text);
            } else put(group,text||(group==='image'?'['+tag+']':''));
        }
    }
    return {blocked:false, rows, skipped, truncated:skipped>0||traversed>12000, total:resources.length,
        sampled:Math.min(resources.length,500),bytes,cached,unknown:hidden,
        fields:!!document.querySelector('input,textarea,select,[contenteditable],iframe'),title:clean(document.title).slice(0,180)};
})()
