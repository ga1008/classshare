// Uses a disposable Chromium profile, no access to the user's browser or school network.
const {chromium} = require('playwright');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const assert = require('node:assert/strict');

(async () => {
    const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'ce-store-'));
    const unpacked = path.join(folder, 'extension');
    let session;
    try {
        execFileSync('python', ['-m', 'zipfile', '-e', process.argv[2], unpacked]);
        session = await chromium.launchPersistentContext(path.join(folder,'profile'),{
            channel:'chromium',headless:true,proxy:{server:'http://127.0.0.1:1'},
            args:['--disable-extensions-except='+unpacked, '--load-extension='+unpacked,
                  '--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND']
        });
        const worker = session.serviceWorkers()[0] || await session.waitForEvent('serviceworker',{timeout:10000});
        const meta = await worker.evaluate(()=>({
            id:chrome.runtime.id, manifest:chrome.runtime.getManifest(),
            listens:chrome.runtime.onConnectExternal.hasListeners()
        }));
        assert.match(meta.id,/^[a-p]{32}$/);
        assert.notEqual(meta.id,'ccioefcgkmdfnmjnnldgfkbichmmpacd');
        assert.equal(worker.url(),'chrome-extension://'+meta.id+'/worker.js');
        assert.equal(meta.listens,true);
        assert.deepEqual(meta.manifest.permissions,['nativeMessaging']);
        assert.deepEqual(meta.manifest.externally_connectable.matches,['https://guardianangel.net.cn/*']);
        assert.equal(meta.manifest.incognito,'not_allowed');
        console.log('Store ZIP loaded, worker listening, explicit official origin, no lab key. Version',meta.manifest.version);
    } finally {
        if (session) await session.close();
        fs.rmSync(folder,{recursive:true,force:true,maxRetries:5});
    }
})().catch(error=>{console.error(error);process.exitCode=1;});
