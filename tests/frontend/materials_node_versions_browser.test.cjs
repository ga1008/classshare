/* Actual Chromium executes the production picker/move/delete functions.
 * DOM/API are synthetic; this checks interaction timing, not live deployment. */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const source = fs.readFileSync(path.resolve(__dirname, '../../static/js/materials_manage.js'), 'utf8');
const code = [
    'loadFolderOptions',
    'getTransferFilteredFolders',
    'getTransferMoveBlockInfo',
    'renderTransferSourceSummary',
    'renderTransferBindingAlert',
    'renderTransferFolderList',
    'renderTransferModal',
    'selectTransferFolder',
    'setTransferScopeMode',
    'setTransferKindFilter',
    'switchTransferMode',
    'unbindTransferClassrooms',
    'openTransferModal',
    'openMoveModal',
    'openCopyModal',
    'submitMove',
    'deleteActiveMaterial',
].map(name => {
    const found = source.match(new RegExp(`^(?:async )?function ${name}\\([\\s\\S]*?^}`, 'm'));
    assert.ok(found, name);
    return found[0];
}).join('\n');

test('material move versions, delayed picker, 409 recovery and delete confirmation run in Chromium', async () => {
    const browser = await chromium.launch({ headless: true });
    try {
        const page = await browser.newPage();
        await page.setContent('<select id="target"></select><button id="submit">Move</button><p id="name"></p><p id="path"></p><p id="status"></p>');
        await page.addScriptTag({ content: `
            window.state = {activeDetail:{id:10,name:'Old display',node_type:'file',updated_at:'old'},move:{},currentParentId:null,detailRequestId:0,items:[],filters:{libraryView:'learning'}};
            window.refs = {moveTarget:document.querySelector('#target'),moveSubmitBtn:document.querySelector('#submit'),
                moveName:document.querySelector('#name'),movePath:document.querySelector('#path'),moveStatus:document.querySelector('#status')};
            window.calls=[];window.pending=[];window.confirmResult=true;window.conflict=false;window.structuralBlocker=null;window.confirmOptions=null;window.canManage=true;
            window.escapeHtml = value => String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
            window.apiFetch = async (url,options={}) => {
                calls.push({url,options});
                if(url === '/api/materials/transfer-preflight') {
                    const id = Number(options.body.material_ids[0]);
                    const isFolder = state.activeDetail?.node_type === 'folder';
                    return {
                        status:'success',
                        action:options.body.action || 'move',
                        items:[{
                            id,
                            name:isFolder ? 'Current folder' : 'Current source',
                            node_type:isFolder ? 'folder' : 'file',
                            material_path:isFolder ? 'Current folder' : 'Root/current.md',
                            parent_id:null,
                            updated_at:'source-v2',
                            can_manage:canManage,
                            can_move:canManage,
                            can_copy:true,
                            covered_by_ancestor:false,
                            classroom_bindings:{has_bindings:false,classrooms:[],bound_nodes:[]},
                        }],
                        effective_ids:[id],
                        can_move_all:canManage,
                        can_copy_all:true,
                        any_bound_to_classroom:false,
                        bound_items:[],
                        bound_classrooms:[],
                        mixed_owners:false,
                    };
                }
                if(url.includes('folder-options')) return await new Promise(resolve=>pending.push(resolve));
                if(url.endsWith('/move')) {if(conflict)throw Object.assign(new Error('Changed'),{status:409});return {status:'success'};}
                if(url.endsWith('/delete-impact'))return {impact:{total_reference_count:0,impact_token:'f'.repeat(64),subtree:{registered_pack_count:2},structural_blocker:structuralBlocker}};
                return {status:'success'};
            };
            window.setModalStatus=(element,message)=>element.textContent=message;
            window.openModal=()=>{};window.closeModal=()=>{};window.closeDetailModal=()=>{};window.renderDetail=()=>{};
            window.showToast=()=>{};window.loadLibrary=async()=>{};window.openProcessMaterialConfirm=async options=>{confirmOptions=options;return confirmResult;};
            window.openMaterialDeleteImpactConfirm=async()=>confirmResult;
            ${code}
        ` });
        await page.evaluate(() => openMoveModal());
        await page.waitForFunction(() => pending.length === 1);
        assert.equal(await page.locator('#submit').isDisabled(), true);
        await page.evaluate(() => submitMove());
        assert.equal(await page.evaluate(() => calls.some(call => call.url.endsWith('/move'))), false);
        await page.evaluate(() => pending.shift()({folders:[{id:20,name:'Target',material_path:'Target',is_root:true,updated_at:'target-v4'}]}));
        await page.waitForFunction(() => state.move.optionsReady);
        await page.selectOption('#target', '20');
        await page.evaluate(() => {conflict=true;return submitMove();});
        assert.deepEqual(await page.evaluate(() => calls.find(call=>call.url.endsWith('/move')).options.body), {
            target_parent_id:20,expected_updated_at:'source-v2',expected_target_updated_at:'target-v4'
        });
        assert.equal(await page.locator('#submit').isDisabled(),true);
        assert.match(await page.locator('#status').innerText(),/重新选择/);
        await page.evaluate(() => {openMoveModal();});
        await page.waitForFunction(() => pending.length === 1);
        await page.evaluate(() => {state.activeDetail={id:11,name:'Next',node_type:'file'};openMoveModal();});
        await page.waitForFunction(() => pending.length === 2);
        await page.evaluate(() => pending[1]({folders:[{id:30,name:'Current target',material_path:'Current',is_root:true,updated_at:'target-v8'}]}));
        await page.waitForFunction(() => state.move.optionsReady);
        await page.evaluate(() => pending[0]({folders:[{id:99,name:'Late old target',material_path:'Old',is_root:true,updated_at:'old'}]}));
        assert.equal(await page.locator('#target').locator('option[value="30"]').count(),1);
        assert.equal(await page.locator('#target').locator('option[value="99"]').count(),0);
        assert.equal(await page.locator('#target').isDisabled(),false);
        await page.evaluate(() => {state.activeDetail={id:12,name:'Folder A',node_type:'folder',can_manage:true};openMoveModal();});
        await page.waitForFunction(() => pending.length === 3);
        assert.equal(await page.locator('#target').isDisabled(),true);
        assert.equal(await page.evaluate(() => calls.at(-1).url), '/api/materials/folder-options?exclude_subtree_of=12');
        await page.evaluate(() => pending[2]({folders:[{id:40,name:'Folder B',material_path:'Folder B',is_root:true,updated_at:'target-v9'}]}));
        await page.waitForFunction(() => state.move.optionsReady);
        assert.equal(await page.locator('#target').isDisabled(),false);
        await page.selectOption('#target', '40');
        await page.evaluate(() => {conflict=false;return submitMove();});
        assert.deepEqual(await page.evaluate(() => calls.filter(call=>call.url.endsWith('/move')).at(-1).options.body), {
            target_parent_id:40,expected_updated_at:'source-v2',expected_target_updated_at:'target-v9'
        });
        await page.evaluate(() => {canManage=false;state.activeDetail={id:13,name:'Revoked',node_type:'folder',can_manage:true};openMoveModal();});
        await page.waitForFunction(() => document.querySelector('#status').textContent.includes('材料已无法管理'));
        assert.equal(await page.locator('#submit').isDisabled(),true);
        assert.equal(await page.locator('#target').isDisabled(),true);
        await page.evaluate(() => {canManage=true;});
        await page.evaluate(() => {confirmResult=false;return deleteActiveMaterial();});
        assert.equal(await page.evaluate(() => calls.filter(call=>call.options.method==='DELETE').length),0);
        assert.match(await page.evaluate(() => confirmOptions.detail), /2 个学习文档包将归档/);
        await page.evaluate(() => {confirmResult=true;structuralBlocker='不能单独删除学习文档包内部材料';return deleteActiveMaterial();});
        assert.equal(await page.evaluate(() => calls.filter(call=>call.options.method==='DELETE').length),0);
        await page.evaluate(() => {structuralBlocker=null;});
        await page.evaluate(() => {confirmResult=true;return deleteActiveMaterial();});
        const deletion = await page.evaluate(() => calls.find(call=>call.options.method==='DELETE'));
        assert.equal(new URL(deletion.url,'https://synthetic.test').searchParams.get('impact_token'),'f'.repeat(64));
        await page.close();
    } finally { await browser.close(); }
});

test('transfer modal supports root/root-folders/search filters, classroom binding unbind/copy fallback, and batch transfer', async () => {
    const browser = await chromium.launch({ headless: true });
    try {
        const page = await browser.newPage();
        await page.setContent(`
            <h3 id="title"></h3><p id="subtitle"></p>
            <div id="source-label"></div><strong id="name"></strong><div id="path"></div><div id="chips" hidden></div>
            <div id="binding-box" hidden>
                <strong id="binding-title"></strong><p id="binding-desc"></p><div id="binding-detail"></div>
                <button id="switch-copy" type="button">改用复制到</button>
                <button id="unbind-btn" type="button">解除课堂绑定</button>
            </div>
            <div id="scope-modes">
                <button type="button" data-move-scope="root-folders" aria-pressed="true">根文件夹</button>
                <button type="button" data-move-scope="all-folders" aria-pressed="false">全部文件夹</button>
                <button type="button" data-move-scope="root" aria-pressed="false">根目录</button>
            </div>
            <div id="root-panel" hidden><p id="root-hint"></p></div>
            <div id="folder-panel">
                <input id="search" type="search"><button id="search-clear" type="button" hidden>清空</button>
                <div id="kind-filters">
                    <button type="button" data-move-kind="learning" aria-pressed="true">学习文档目录</button>
                    <button type="button" data-move-kind="plain" aria-pressed="false">仅普通文件夹</button>
                    <button type="button" data-move-kind="all" aria-pressed="false">全部目录</button>
                </div>
                <span id="folder-count"></span>
                <div id="folder-list" role="listbox"></div>
            </div>
            <select id="target" hidden></select>
            <div id="summary"></div>
            <div id="status" hidden></div>
            <button id="submit" type="button">移动</button>
        `);
        await page.addScriptTag({ content: `
            window.state = {
                activeDetail:null, activeMaterialId:null, currentParentId:null, detailRequestId:0,
                selectedIds:new Set([101, 102]),
                items:[
                    {id:101, name:'408临考必背考点', node_type:'folder', material_path:'408临考必背考点'},
                    {id:102, name:'政治临考必背考点', node_type:'folder', material_path:'政治临考必背考点'},
                ],
                filters:{libraryView:'learning'},
                move:{},
            };
            window.refs = {
                moveTitle:document.querySelector('#title'), moveSubtitle:document.querySelector('#subtitle'),
                moveSourceLabel:document.querySelector('#source-label'), moveName:document.querySelector('#name'),
                movePath:document.querySelector('#path'), moveSourceChips:document.querySelector('#chips'),
                moveBindingBox:document.querySelector('#binding-box'), moveBindingTitle:document.querySelector('#binding-title'),
                moveBindingDesc:document.querySelector('#binding-desc'), moveBindingDetail:document.querySelector('#binding-detail'),
                moveSwitchCopyBtn:document.querySelector('#switch-copy'), moveUnbindBtn:document.querySelector('#unbind-btn'),
                moveScopeModes:document.querySelector('#scope-modes'), moveRootPanel:document.querySelector('#root-panel'),
                moveRootHint:document.querySelector('#root-hint'), moveFolderPanel:document.querySelector('#folder-panel'),
                moveSearch:document.querySelector('#search'), moveSearchClear:document.querySelector('#search-clear'),
                moveKindFilters:document.querySelector('#kind-filters'), moveFolderCount:document.querySelector('#folder-count'),
                moveFolderList:document.querySelector('#folder-list'), moveTarget:document.querySelector('#target'),
                moveTargetSummary:document.querySelector('#summary'), moveStatus:document.querySelector('#status'),
                moveSubmitBtn:document.querySelector('#submit'),
            };
            window.calls=[]; window.bound=true; window.closedModal=false;
            window.escapeHtml = value => String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
            window.setModalStatus=(element,message)=>{element.textContent=message;element.hidden=!message;};
            window.openModal=()=>{}; window.closeModal=()=>{closedModal=true;}; window.closeDetailModal=()=>{};
            window.showToast=()=>{}; window.loadLibrary=async()=>{};
            window.openProcessMaterialConfirm=async()=>true;
            window.apiFetch = async (url, options={}) => {
                calls.push({url, options});
                if (url === '/api/materials/transfer-preflight') {
                    return {
                        status:'success',
                        action:options.body.action,
                        items:[
                            {id:101,name:'408临考必背考点',node_type:'folder',material_path:'408临考必背考点',parent_id:null,updated_at:bound?'v1':'v1-unbound',can_manage:true,can_move:!bound,can_copy:true,covered_by_ancestor:false,classroom_bindings:{has_bindings:bound,classrooms:bound?[{class_offering_id:7,label:'计算机网络 · 软工2401',binding_types:['课堂分配']}]:[],bound_nodes:bound?[{id:101,name:'408临考必背考点'}]:[]}},
                            {id:102,name:'政治临考必背考点',node_type:'folder',material_path:'政治临考必背考点',parent_id:null,updated_at:'v2',can_manage:true,can_move:true,can_copy:true,covered_by_ancestor:false,classroom_bindings:{has_bindings:false,classrooms:[],bound_nodes:[]}},
                        ],
                        effective_ids:[101,102],
                        can_move_all:!bound,
                        can_copy_all:true,
                        any_bound_to_classroom:bound,
                        bound_items:bound?[{id:101,name:'408临考必背考点',node_type:'folder',classrooms:[{class_offering_id:7,label:'计算机网络 · 软工2401',binding_types:['课堂分配']}],bound_nodes:[{id:101,name:'408临考必背考点'}]}]:[],
                        bound_classrooms:bound?[{class_offering_id:7,label:'计算机网络 · 软工2401',binding_types:['课堂分配']}]:[],
                        mixed_owners:false,
                    };
                }
                if (url.startsWith('/api/materials/folder-options')) {
                    return {
                        status:'success',
                        folders:[
                            {id:201,parent_id:null,root_id:201,name:'我的考试',material_path:'我的考试',depth:0,is_root:true,is_git_repository:false,is_postclass:false,scope_level:'school',scope_label:'全校公开',student_visible:true,updated_at:'f-v1'},
                            {id:202,parent_id:201,root_id:201,name:'考试子目录',material_path:'我的考试/考试子目录',depth:1,is_root:false,is_git_repository:false,is_postclass:false,scope_level:'school',scope_label:'全校公开',student_visible:true,updated_at:'f-v2'},
                            {id:203,parent_id:null,root_id:203,name:'英语二仓库',material_path:'英语二仓库',depth:0,is_root:true,is_git_repository:true,is_postclass:false,scope_level:'private',scope_label:'私有',student_visible:false,updated_at:'f-v3'},
                            {id:204,parent_id:null,root_id:204,name:'AI生成-试卷分析表-软工2401',material_path:'AI生成-试卷分析表-软工2401',depth:0,is_root:true,is_git_repository:false,is_postclass:true,scope_level:'private',scope_label:'私有',student_visible:false,updated_at:'f-v4'},
                            {id:205,parent_id:null,root_id:205,name:'考试说明.md',node_type:'file',material_path:'考试说明.md',depth:0,is_root:true},
                        ],
                    };
                }
                if (url === '/api/materials/unbind-classrooms') {
                    bound = false;
                    return {status:'success', message:'已解除绑定', updated_at_map:{'101':'v1-unbound'}};
                }
                if (url === '/api/materials/batch-transfer') {
                    return {status:'success', message:'批量完成', transferred_count:2};
                }
                return {status:'success'};
            };
            ${code}
        ` });

        // 打开批量移动：默认“根文件夹”+“学习文档目录”，过滤掉子目录、归档目录与非文件夹文件
        await page.evaluate(() => openTransferModal('move', [101, 102], { fromSelection: true }));
        await page.waitForFunction(() => state.move.optionsReady);
        assert.deepEqual(
            await page.locator('[data-move-folder-id]').evaluateAll(els => els.map(el => el.dataset.moveFolderId)),
            ['201', '203'],
        );
        // 选“根文件夹”后，二次筛选“仅普通文件夹”与搜索功能仍然有效
        await page.evaluate(() => setTransferKindFilter('plain'));
        assert.deepEqual(
            await page.locator('[data-move-folder-id]').evaluateAll(els => els.map(el => el.dataset.moveFolderId)),
            ['201'],
        );
        await page.evaluate(() => { setTransferKindFilter('all'); state.move.keyword = '试卷'; renderTransferModal(); });
        assert.deepEqual(
            await page.locator('[data-move-folder-id]').evaluateAll(els => els.map(el => el.dataset.moveFolderId)),
            ['204'],
        );
        await page.evaluate(() => { state.move.keyword = '考试'; renderTransferModal(); });
        // 即使文件“考试说明.md”和子目录“考试子目录”包含“考试”，根文件夹模式下也只显示根文件夹“我的考试”
        assert.deepEqual(
            await page.locator('[data-move-folder-id]').evaluateAll(els => els.map(el => el.dataset.moveFolderId)),
            ['201'],
        );
        // 切换到“全部文件夹”时搜索可匹配子目录，但仍排除非文件夹文件
        await page.evaluate(() => setTransferScopeMode('all-folders'));
        assert.deepEqual(
            await page.locator('[data-move-folder-id]').evaluateAll(els => els.map(el => el.dataset.moveFolderId)),
            ['201', '202'],
        );

        // 选择目标文件夹后，因存在课堂绑定，移动按钮保持禁用，绑定告警可见
        await page.evaluate(() => selectTransferFolder('201'));
        assert.equal(await page.locator('#binding-box').isHidden(), false);
        assert.equal(await page.locator('#submit').isDisabled(), true);
        assert.match(await page.locator('#summary').innerText(), /全校公开/);

        // 点击“改用复制到”立即解锁并允许提交复制到根目录
        await page.evaluate(() => switchTransferMode('copy'));
        assert.equal(await page.locator('#binding-box').isHidden(), true);
        assert.equal(await page.locator('#submit').isDisabled(), false);
        await page.evaluate(() => setTransferScopeMode('root'));
        assert.equal(await page.locator('#root-panel').isHidden(), false);
        assert.equal(await page.locator('#submit').isDisabled(), false);
        assert.match(await page.locator('#summary').innerText(), /私有/);
        await page.evaluate(() => submitMove());
        assert.deepEqual(
            await page.evaluate(() => calls.filter(c => c.url === '/api/materials/batch-transfer').at(-1).options.body),
            {
                action:'copy',
                material_ids:[101, 102],
                target_parent_id:null,
                expected_updated_at_map:{'101':'v1','102':'v2'},
                expected_target_updated_at:'root',
            },
        );

        // 重新打开移动 -> 点击“解除课堂绑定” -> 绑定解除后解锁移动并提交到文件夹 201
        await page.evaluate(() => { bound = true; openTransferModal('move', [101, 102], { fromSelection: true }); });
        await page.waitForFunction(() => state.move.optionsReady);
        await page.evaluate(() => selectTransferFolder('201'));
        assert.equal(await page.locator('#submit').isDisabled(), true);
        await page.evaluate(() => unbindTransferClassrooms());
        assert.equal(await page.locator('#binding-box').isHidden(), true);
        assert.equal(await page.locator('#submit').isDisabled(), false);
        await page.evaluate(() => submitMove());
        assert.deepEqual(
            await page.evaluate(() => calls.filter(c => c.url === '/api/materials/batch-transfer').at(-1).options.body),
            {
                action:'move',
                material_ids:[101, 102],
                target_parent_id:201,
                expected_updated_at_map:{'101':'v1-unbound','102':'v2'},
                expected_target_updated_at:'f-v1',
            },
        );
        assert.equal(await page.evaluate(() => state.selectedIds.size), 0);

        // Git 嵌套防呆与非 Git 移入 Git 的一键推送选项测试
        await page.evaluate(() => {
            const box = document.createElement('label');
            box.id = 'git-push-box';
            box.hidden = true;
            box.innerHTML = '<input type="checkbox" id="git-push-check"><span id="git-push-label"></span>';
            document.body.appendChild(box);
            refs.moveGitPushBox = box;
            refs.moveGitPushCheck = box.querySelector('#git-push-check');
            refs.moveGitPushLabel = box.querySelector('#git-push-label');
            state.move = {
                mode: 'move',
                materialIds: [101],
                materialId: 101,
                optionsReady: true,
                busy: false,
                unbindBusy: false,
                scopeMode: 'root-folders',
                kindFilter: 'all',
                keyword: '',
                selectedTargetId: '',
                preflight: { any_contains_git_repository: true, any_bound_to_classroom: false, can_move_all: true, can_copy_all: true, items: [] },
                folders: [
                    { id: 301, parent_id: null, root_id: 301, name: '非Git目录', material_path: '非Git目录', depth: 0, is_root: true, is_git_repository: false, inside_git_repository: false, scope_label: '私有' },
                    { id: 302, parent_id: null, root_id: 302, name: '另一个Git仓库', material_path: '另一个Git仓库', depth: 0, is_root: true, is_git_repository: true, inside_git_repository: true, enclosing_git_repo_id: 302, enclosing_git_repo_name: '另一个Git仓库', enclosing_git_can_commit_push: true, scope_label: '私有' },
                ],
            };
            renderTransferModal();
        });
        assert.equal(await page.locator('[data-move-folder-id="302"]').isDisabled(), true);
        assert.equal(await page.locator('[data-move-folder-id="301"]').isDisabled(), false);
        await page.evaluate(() => selectTransferFolder('302'));
        assert.equal(await page.evaluate(() => state.move.selectedTargetId), '');

        // 非 Git 目录移入 Git 目录时允许选择，并展示“完成后自动一键 add、commit、push”复选框
        await page.evaluate(() => {
            state.move.preflight = { any_contains_git_repository: false, any_bound_to_classroom: false, can_move_all: true, can_copy_all: true, items: [] };
            renderTransferModal();
            selectTransferFolder('302');
        });
        assert.equal(await page.locator('[data-move-folder-id="302"]').isDisabled(), false);
        assert.equal(await page.locator('#git-push-box').isHidden(), false);
        assert.match(await page.locator('#git-push-label').innerText(), /另一个Git仓库/);
        await page.close();
    } finally { await browser.close(); }
});
