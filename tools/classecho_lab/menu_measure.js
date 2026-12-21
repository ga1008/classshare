const next = () => new Promise(resolve => requestAnimationFrame(resolve));
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const send = data => window.chrome.webview.postMessage(data);
const require = (ok, message) => { if (!ok) throw Error(message); };
window.menuBounds = () => {
    const bar = document.getElementById('manage-pilot-topbar');
    const buttons = bar.querySelectorAll('.lq-manage-context-actions .app-topbar-action, .lq-manage-utility .lq-btn, [data-ui-preferences-toggle]');
    const targets = [...buttons].filter(b=>b.offsetWidth>=44 && b.offsetHeight>=44);
    return {width:innerWidth, client:document.documentElement.clientWidth, overflow:document.documentElement.scrollWidth,
        top:bar.offsetHeight, controls:buttons.length, targets:targets.length,
        drawer:document.getElementById('manage-pilot-nav').dataset.lqPaneMode==='drawer'};
};
async function scenario() {
    await import('./manage_lq_pilot.js');
    const groups = [...document.querySelectorAll('#manageNav > details')];
    const report = {ua:navigator.userAgent, size:[innerWidth,innerHeight],
        injected:document.querySelectorAll('#ce-sidebar-release').length};
    await delay(300);
    require(groups.length >= 3 && groups[1].open, 'Missing teacher menu');
    report.closing = getComputedStyle(groups[0], '::details-content').transition;
    report.opening = getComputedStyle(groups[1], '::details-content').transition;
    report.glass = getComputedStyle(document.querySelector('.lq-sidebar__surface')).backdropFilter;
    if (location.hostname === 'outside.invalid') return send(report);
    const measure = async (i, j) => {
        const oldGroup=groups[i], target=groups[j], button=target.querySelector('summary');
        const at=await next();
        button.click();
        let frames=[], last=at, oldHidden=0, jumps=0, prev=0;
        while(last-at<320){
            const now=await next();
            frames.push(now-last);
            last=now;
            if(!oldHidden && oldGroup.offsetHeight<65)oldHidden=now-at;
            const pos=groups[2].offsetTop;
            if(prev && now-at>65 && Math.abs(pos-prev)>20)jumps++;
            prev=pos;
        }
        require(groups.every(g=>g.open===(g===target)), 'Group exclusivity');
        require(button.getAttribute('aria-expanded')==='true','Expanded state');
        return {oldHidden:Math.round(oldHidden),jumps,max:Math.round(Math.max(...frames))};
    };
    report.samples=[];
    for(let i=0;i<6;i++)report.samples.push(await measure(1-i%2,i%2));
    const toggle=document.getElementById('sidebarCollapseBtn');
    toggle.click();
    require(toggle.getAttribute('aria-expanded')==='false', 'Collapsed rail');
    toggle.click();
    require(toggle.getAttribute('aria-expanded')==='true', 'Expanded rail');
    require(groups[1].open && !groups[0].open, 'Lost selected group');
    send(report);
}
scenario().catch(error=>send({error:String(error),stack:error.stack}));
