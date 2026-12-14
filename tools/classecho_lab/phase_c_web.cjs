const { chromium } = require('playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const [box,out] = process.argv.slice(2);
const base = 'http://127.0.0.1:18080';
const route = '/manage/archive/classroom-recordings';
(async () => {
  const browser = await chromium.launch({headless:true});
  const result = [];
  try {
    for (const width of [1366,390]) {
      const page = await browser.newPage({viewport:{width,height:820}, serviceWorkers:'block'});
      await page.route('**/*', async request => {
        const url=new URL(request.request().url());
        if (url.origin!==base) return request.abort();
        if (url.pathname===route) return request.fulfill({
          path:path.join(box,url.searchParams.get('rec')?'detail.html':'archive.html'), contentType:'text/html; charset=UTF-8'});
        const file=path.resolve('.'+url.pathname);
        if (file.startsWith(path.resolve('static')+path.sep) && fs.existsSync(file) && fs.statSync(file).isFile())
          return request.fulfill({path:file});
        return request.fulfill({status:404,body:'{}',contentType:'application/json'});
      });
      await page.goto(base+route);
      const root=page.locator('[data-private-classroom-archive]');
      await root.getByText(/计算机网络/).first().waitFor({timeout:5000});
      await page.screenshot({path:path.join(out,'archive-'+width+'.png')});
      await root.getByRole('link',{name:'查看'}).click({timeout:5000});
      await root.getByText('请看屏幕上的例子。').waitFor({timeout:5000});
      await page.evaluate(()=> {
        const range=document.createRange();
        range.selectNodeContents(document.querySelector('[data-private-classroom-archive] dd'));
        getSelection().addRange(range);
      });
      const test = await page.evaluate(async ()=>{
        const m=await import('/static/js/ai_workspace_context.js');
        return {overflow:document.documentElement.scrollWidth-innerWidth,
          privateText:m.collectPageText().length,
          fields:Object.keys(m.collectPageContext().page).sort(),
          executable:!!window.injected,rows:document.querySelectorAll('[data-private-classroom-archive] dd').length};
      });
      await page.evaluate(()=>getSelection().removeAllRanges());
      await page.screenshot({path:path.join(out,'detail-'+width+'.png')});
      console.log(width,test);
      assert.equal(test.overflow,0);
      assert.deepEqual(test.fields,['path','title']);
      assert.equal(test.privateText,0);
      assert.equal(test.executable,false);
      assert.equal(test.rows,4);
      result.push({width,...test});
      await page.close();
    }
    fs.writeFileSync(path.join(out,'web.json'),JSON.stringify(result,null,2));
  } finally {await browser.close();}
})().catch(err=>{ console.error(err); process.exitCode=1; });
