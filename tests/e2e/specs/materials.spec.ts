import { expect, test } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import {
  collectBrowserErrors,
  expectNoBrowserErrors,
  loginStudent,
  loginTeacher,
  readFixture,
} from '../fixtures/p03';

test.describe('P03 materials management', () => {
  test('teacher renders materials page and uploads a temporary QA material', async ({ page }, testInfo) => {
    const fixture = readFixture();
    const errors = collectBrowserErrors(page);
    const uploadDir = path.join(fixture.runtimeRoot, 'uploads');
    fs.mkdirSync(uploadDir, { recursive: true });
    const uploadPath = path.join(uploadDir, `p03-material-${Date.now()}.md`);
    fs.writeFileSync(uploadPath, '# P03 material\n\nThis file is created only for the copied runtime database.\n', 'utf8');

    await loginTeacher(page, fixture);
    await page.goto('/manage/library/materials');
    await expect(page.locator('[data-lanshare-island="materials-manage-page"]')).toBeAttached();
    await expect(page.getByTestId('p03-materials-list')).toBeVisible();
    await expect(page.getByTestId('p03-materials-refresh')).toBeVisible();
    await page.getByTestId('p03-materials-refresh').click();

    const uploadResponsePromise = page.waitForResponse((response) =>
      response.url().includes('/api/materials/upload') && response.request().method() === 'POST',
    );
    await page.getByTestId('p03-materials-file-input').setInputFiles(uploadPath);
    const uploadResponse = await uploadResponsePromise;
    expect(uploadResponse.ok()).toBeTruthy();

    await expect(page.getByTestId('p03-materials-list')).toContainText(path.basename(uploadPath), { timeout: 15_000 });
    await page.getByTestId('p03-materials-search').fill('p03-material');
    await expect(page.getByTestId('p03-materials-list')).toContainText(path.basename(uploadPath));

    await expectNoBrowserErrors(errors, testInfo);
  });

  test('teacher can move and copy folders with root/search filters, classroom binding guard, and permission alignment', async ({ page }, testInfo) => {
    const fixture = readFixture();
    const errors = collectBrowserErrors(page);
    const suffix = String(Date.now());
    const targetName = `我的考试-${suffix}`;
    const nestedChildName = `考试子目录-${suffix}`;
    const rootFileName = `考试说明-${suffix}`;
    const sourceAName = `408考点-${suffix}`;
    const sourceBName = `政治考点-${suffix}`;

    await loginTeacher(page, fixture);
    await page.goto('/manage/library/materials');
    await expect(page.getByTestId('p03-materials-list')).toBeVisible();

    const setup = await page.evaluate(async ({ targetName, nestedChildName, rootFileName, sourceAName, sourceBName }) => {
      const req = async (url: string, method: string, body?: Record<string, unknown>) => {
        const res = await fetch(url, {
          method,
          headers: { 'Content-Type': 'application/json' },
          body: body ? JSON.stringify(body) : undefined,
        });
        const data = await res.json();
        if (!res.ok) {
          const detail = typeof data?.detail === 'string' ? data.detail : JSON.stringify(data?.detail || data);
          throw new Error(`${method} ${url} -> HTTP ${res.status}: ${detail}`);
        }
        return data;
      };
      const target = await req('/api/materials/folders', 'POST', { name: targetName, parent_id: null });
      const targetId = Number(target.material.id);
      const targetAttr = await req(`/api/materials/${targetId}/attributes`, 'GET');
      await req(`/api/materials/${targetId}/attributes`, 'PATCH', {
        scope_level: 'school',
        student_visible: true,
        expected_updated_at: targetAttr.attributes?.updated_at || 'legacy',
      });
      const nestedChild = await req('/api/materials/folders', 'POST', { name: nestedChildName, parent_id: targetId });
      const rootFile = await req('/api/materials/files', 'POST', { name: rootFileName, parent_id: null, content: '# 说明\n' });
      const sourceA = await req('/api/materials/folders', 'POST', { name: sourceAName, parent_id: null });
      const sourceAId = Number(sourceA.material.id);
      const sourceAFile = await req('/api/materials/files', 'POST', { name: '必背清单', parent_id: sourceAId, content: '# 必背清单\n' });
      const sourceB = await req('/api/materials/folders', 'POST', { name: sourceBName, parent_id: null });
      const sourceBId = Number(sourceB.material.id);
      await req('/api/materials/files', 'POST', { name: '马原考点', parent_id: sourceBId, content: '# 马原\n' });

      // Bind sourceA to the synthetic teacher's classroom offering so we can verify the binding guard end-to-end
      const offeringsRes = await req('/manage/library/materials/offerings', 'GET');
      const offeringId = Number(offeringsRes.offerings?.[0]?.id || 0);
      if (offeringId > 0) {
        await req(`/api/materials/${sourceAId}/assign`, 'POST', { class_offering_ids: [offeringId] });
      }
      return {
        targetId,
        nestedChildId: Number(nestedChild.material.id),
        rootFileId: Number(rootFile.material.id),
        sourceAId,
        sourceAFileId: Number(sourceAFile.material.id),
        sourceBId,
        offeringId,
      };
    }, { targetName, nestedChildName, rootFileName, sourceAName, sourceBName });

    expect(setup.offeringId).toBeGreaterThan(0);
    await page.getByTestId('p03-materials-refresh').click();
    const cardA = page.locator(`.mcard[data-id="${setup.sourceAId}"]`);
    const cardB = page.locator(`.mcard[data-id="${setup.sourceBId}"]`);
    const targetCard = page.locator(`.mcard[data-id="${setup.targetId}"]`);
    await expect(cardA).toBeVisible();
    await expect(cardB).toBeVisible();
    await expect(targetCard).toBeVisible();

    // 1. Multi-select two folders -> selection bar displays "移动到" and "复制到"
    await cardA.locator('[data-role="select-item"]').check();
    await cardB.locator('[data-role="select-item"]').check();
    const selectionBar = page.locator('#materials-selection-bar');
    await expect(selectionBar).toBeVisible();
    await expect(page.locator('#materials-selection-count')).toHaveText('2');
    await expect(page.locator('#materials-selection-move-btn')).toBeVisible();
    await expect(page.locator('#materials-selection-copy-btn')).toBeVisible();

    // 2. Click "移动到": classroom binding blocks move, offers "改用复制到" & "解除课堂绑定"
    await page.locator('#materials-selection-move-btn').click();
    const moveModal = page.locator('#materials-move-modal');
    await expect(moveModal).toBeVisible();
    await expect(page.locator('#materials-move-binding-box')).toBeVisible({ timeout: 10_000 });
    await expect(page.locator('#materials-move-binding-box')).toContainText('已绑定课堂');
    await expect(page.locator('#materials-move-submit-btn')).toBeDisabled();

    // 3. Verify "根文件夹" mode shows ONLY root folders, hides nested folders & non-folder files, and search + filter stay active
    const rootFoldersChip = moveModal.locator('[data-move-scope="root-folders"]');
    await expect(rootFoldersChip).toHaveAttribute('aria-pressed', 'true');
    const folderList = page.locator('#materials-move-folder-list');
    await expect(folderList.locator(`[data-move-folder-id="${setup.targetId}"]`)).toBeVisible();
    await expect(folderList.locator(`[data-move-folder-id="${setup.nestedChildId}"]`)).toHaveCount(0);
    await expect(folderList.locator(`[data-move-folder-id="${setup.rootFileId}"]`)).toHaveCount(0);
    await expect(folderList.locator(`[data-move-folder-id="${setup.sourceAId}"]`)).toHaveCount(0);
    await expect(folderList.locator(`[data-move-folder-id="${setup.sourceBId}"]`)).toHaveCount(0);

    // Search while "根文件夹" is active: matches target folder, excludes root file and nested child folder
    await page.locator('#materials-move-search').fill(`考试-${suffix}`);
    await expect(folderList.locator(`[data-move-folder-id="${setup.targetId}"]`)).toBeVisible();
    await expect(folderList.locator('[data-move-folder-id]')).toHaveCount(1);
    // Secondary filter "仅普通文件夹" continues working while "根文件夹" is active
    await moveModal.locator('[data-move-kind="plain"]').click();
    await expect(folderList.locator(`[data-move-folder-id="${setup.targetId}"]`)).toBeVisible();
    // Switch to "全部文件夹" and search suffix: shows both target folder and nested child, still never rootFile
    await moveModal.locator('[data-move-scope="all-folders"]').click();
    await page.locator('#materials-move-search').fill(suffix);
    await expect(folderList.locator(`[data-move-folder-id="${setup.targetId}"]`)).toBeVisible();
    await expect(folderList.locator(`[data-move-folder-id="${setup.nestedChildId}"]`)).toBeVisible();
    await expect(folderList.locator(`[data-move-folder-id="${setup.rootFileId}"]`)).toHaveCount(0);
    await moveModal.locator('[data-move-scope="root-folders"]').click();

    // Responsive 390x844 check
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(moveModal.locator('.modal-content')).toBeVisible();
    const hasHorizontalOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth + 1,
    );
    expect(hasHorizontalOverflow).toBeFalsy();
    await page.setViewportSize({ width: 1440, height: 980 });

    // 4. Select target folder (school-visible) and switch to "改用复制到" -> batch copy succeeds & aligns permission
    await folderList.locator(`[data-move-folder-id="${setup.targetId}"]`).click();
    await expect(page.locator('#materials-move-target-summary')).toContainText('全校公开');
    await expect(page.locator('#materials-move-submit-btn')).toBeDisabled();
    await page.locator('#materials-move-switch-copy-btn').click();
    await expect(page.locator('#materials-move-title')).toHaveText('复制到');
    await expect(page.locator('#materials-move-binding-box')).toBeHidden();
    await expect(page.locator('#materials-move-submit-btn')).toBeEnabled();

    const copyResponsePromise = page.waitForResponse((response) =>
      response.url().includes('/api/materials/batch-transfer') && response.request().method() === 'POST',
    );
    await page.locator('#materials-move-submit-btn').click();
    const copyResponse = await copyResponsePromise;
    expect(copyResponse.status()).toBe(200);
    await expect(moveModal).toBeHidden();
    // Originals remain in root; target now contains nestedChild + 2 copied folders
    await expect(cardA).toBeVisible();
    await expect(cardB).toBeVisible();
    await expect(targetCard).toContainText('3 文件夹 · 2 文件');

    // 5. Re-select both folders -> "移动到" -> "解除课堂绑定" -> Move succeeds intact & aligns permission
    await cardA.locator('[data-role="select-item"]').check();
    await cardB.locator('[data-role="select-item"]').check();
    await page.locator('#materials-selection-move-btn').click();
    await expect(moveModal).toBeVisible();
    await expect(page.locator('#materials-move-binding-box')).toBeVisible({ timeout: 10_000 });
    await page.locator('#materials-move-unbind-btn').click();
    const confirmUnbindBtn = page.locator('.lp-modal button', { hasText: '确认解绑' });
    await expect(confirmUnbindBtn).toBeVisible();
    const unbindPromise = page.waitForResponse((response) =>
      response.url().includes('/api/materials/unbind-classrooms') && response.request().method() === 'POST',
    );
    await confirmUnbindBtn.click();
    expect((await unbindPromise).status()).toBe(200);
    await expect(page.locator('#materials-move-binding-box')).toBeHidden({ timeout: 10_000 });

    await page.locator('#materials-move-search').fill(targetName);
    await folderList.locator(`[data-move-folder-id="${setup.targetId}"]`).click();
    await expect(page.locator('#materials-move-submit-btn')).toBeEnabled();
    const batchMovePromise = page.waitForResponse((response) =>
      response.url().includes('/api/materials/batch-transfer') && response.request().method() === 'POST',
    );
    await page.locator('#materials-move-submit-btn').click();
    expect((await batchMovePromise).status()).toBe(200);
    await expect(moveModal).toBeHidden();
    await expect(cardA).toHaveCount(0);
    await expect(cardB).toHaveCount(0);

    // Verify moved folder & its internal file aligned to destination folder's "school" permission
    const movedCheck = await page.evaluate(async ({ sourceAId, sourceAFileId }) => {
      const [aRes, fRes] = await Promise.all([
        fetch(`/api/materials/${sourceAId}/attributes`).then((r) => r.json()),
        fetch(`/api/materials/${sourceAFileId}/attributes`).then((r) => r.json()),
      ]);
      return {
        folderScope: aRes.attributes?.scope_level,
        folderStudentVisible: aRes.attributes?.student_visible,
        fileScope: fRes.attributes?.scope_level,
        fileStudentVisible: fRes.attributes?.student_visible,
      };
    }, { sourceAId: setup.sourceAId, sourceAFileId: setup.sourceAFileId });
    expect(movedCheck.folderScope).toBe('school');
    expect(movedCheck.folderStudentVisible).toBe(true);
    expect(movedCheck.fileScope).toBe('school');
    expect(movedCheck.fileStudentVisible).toBe(true);

    // 6. Open target folder in explorer -> move sourceA directly to "根目录" -> confirms immediately & resets to private
    await targetCard.locator('.mcard__actions [data-action="explore"]').click();
    const detailModal = page.locator('#materials-detail-modal');
    await expect(detailModal).toBeVisible();
    const childMenuBtn = detailModal.locator(`[data-mx-menu-trigger="${setup.sourceAId}"]`).first();
    await expect(childMenuBtn).toBeVisible();
    await childMenuBtn.click();
    await page.getByRole('menuitem', { name: '移动到…' }).click();

    await expect(moveModal).toBeVisible();
    const rootModeChip = moveModal.locator('[data-move-scope="root"]');
    await rootModeChip.click();
    await expect(page.locator('#materials-move-root-panel')).toBeVisible();
    await expect(page.locator('#materials-move-submit-btn')).toBeEnabled();
    await expect(page.locator('#materials-move-target-summary')).toContainText('私有');

    const moveRootPromise = page.waitForResponse((response) =>
      response.url().includes(`/api/materials/${setup.sourceAId}/move`) && response.request().method() === 'POST',
    );
    await page.locator('#materials-move-submit-btn').click();
    expect((await moveRootPromise).status()).toBe(200);
    await expect(moveModal).toBeHidden();
    await expect(cardA).toBeVisible();

    // Verify moved-to-root folder & child file reset to private
    const rootCheck = await page.evaluate(async ({ sourceAId, sourceAFileId }) => {
      const [aRes, fRes] = await Promise.all([
        fetch(`/api/materials/${sourceAId}/attributes`).then((r) => r.json()),
        fetch(`/api/materials/${sourceAFileId}/attributes`).then((r) => r.json()),
      ]);
      return {
        parentId: aRes.attributes?.parent_id,
        folderScope: aRes.attributes?.scope_level,
        folderStudentVisible: aRes.attributes?.student_visible,
        fileScope: fRes.attributes?.scope_level,
        fileStudentVisible: fRes.attributes?.student_visible,
      };
    }, { sourceAId: setup.sourceAId, sourceAFileId: setup.sourceAFileId });
    expect(rootCheck.parentId).toBeNull();
    expect(rootCheck.folderScope).toBe('private');
    expect(rootCheck.folderStudentVisible).toBe(false);
    expect(rootCheck.fileScope).toBe('private');
    expect(rootCheck.fileStudentVisible).toBe(false);

    await expectNoBrowserErrors(errors, testInfo);
  });

  test('teacher enforces git no-nesting, auto commit-push for non-git moves, and nested git folder visibility', async ({ page }, testInfo) => {
    const fixture = readFixture();
    const errors = collectBrowserErrors(page);
    const suffix = String(Date.now());
    const gitRoot = path.join(fixture.runtimeRoot, `git-e2e-${suffix}`);
    fs.mkdirSync(gitRoot, { recursive: true });
    try {

    const runGit = (cwd: string, args: string[]) => execFileSync('git', args, {
      cwd,
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
    }).trim();

    const initGitRepo = (repoName: string) => {
      const bareDir = path.join(gitRoot, `${repoName}.git`);
      const workDir = path.join(gitRoot, repoName);
      fs.mkdirSync(bareDir, { recursive: true });
      fs.mkdirSync(workDir, { recursive: true });
      runGit(bareDir, ['init', '--bare']);
      runGit(bareDir, ['symbolic-ref', 'HEAD', 'refs/heads/master']);
      runGit(workDir, ['init']);
      runGit(workDir, ['checkout', '-B', 'master']);
      runGit(workDir, ['config', 'user.name', 'Teacher QA']);
      runGit(workDir, ['config', 'user.email', 'qa@example.test']);
      fs.writeFileSync(path.join(workDir, 'README.md'), `# ${repoName}\n`, 'utf8');
      runGit(workDir, ['add', '-A']);
      runGit(workDir, ['commit', '-m', 'init']);
      runGit(workDir, ['remote', 'add', 'origin', pathToFileURL(bareDir).href]);
      runGit(workDir, ['push', '-u', 'origin', 'master']);
      return { bareDir, workDir };
    };

    const collectFiles = (dir: string, prefix: string): Array<{ relativePath: string; base64: string }> => {
      const out: Array<{ relativePath: string; base64: string }> = [];
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const full = path.join(dir, entry.name);
        const rel = `${prefix}/${entry.name}`;
        if (entry.isDirectory()) {
          out.push(...collectFiles(full, rel));
        } else if (entry.isFile()) {
          out.push({ relativePath: rel, base64: fs.readFileSync(full).toString('base64') });
        }
      }
      return out;
    };

    const gitAName = `GitA-${suffix}`;
    const gitBName = `GitB-${suffix}`;
    const notesName = `复习笔记-${suffix}`;
    const outerName = `外层汇总-${suffix}`;
    const repoA = initGitRepo(gitAName);
    const repoB = initGitRepo(gitBName);

    await loginTeacher(page, fixture);
    await page.goto('/manage/library/materials');
    await expect(page.getByTestId('p03-materials-list')).toBeVisible();

    const uploadFolder = async (folderName: string, workDir: string) => {
      const entries = collectFiles(workDir, folderName);
      const configPath = path.join(workDir, '.git', 'config');
      const configRel = `${folderName}/.git/config`;
      if (!entries.some((entry) => entry.relativePath === configRel) && fs.existsSync(configPath)) {
        entries.push({ relativePath: configRel, base64: fs.readFileSync(configPath).toString('base64') });
      }
      expect(entries.some((entry) => entry.relativePath === configRel)).toBeTruthy();
      return page.evaluate(async ({ entries }) => {
        const form = new FormData();
        const manifest = entries.map((entry) => ({ relative_path: entry.relativePath }));
        form.append('manifest', JSON.stringify(manifest));
        for (const entry of entries) {
          const binary = atob(entry.base64);
          const bytes = new Uint8Array(binary.length);
          for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
          const fileName = entry.relativePath.split('/').pop() || 'file';
          form.append('files', new Blob([bytes]), fileName);
        }
        const res = await fetch('/api/materials/upload', { method: 'POST', body: form });
        const data = await res.json();
        if (!res.ok) throw new Error(`upload failed ${res.status}: ${JSON.stringify(data)}`);
        const items = Array.isArray(data.created_items) ? data.created_items : (Array.isArray(data.items) ? data.items : []);
        return Number(items[0]?.id || data.root_ids?.[0] || 0);
      }, { entries });
    };

    const gitAId = await uploadFolder(gitAName, repoA.workDir);
    const gitBId = await uploadFolder(gitBName, repoB.workDir);
    expect(gitAId).toBeGreaterThan(0);
    expect(gitBId).toBeGreaterThan(0);

    const setup = await page.evaluate(async ({ notesName, outerName }) => {
      const req = async (url: string, method: string, body?: Record<string, unknown>) => {
        const res = await fetch(url, {
          method,
          headers: { 'Content-Type': 'application/json' },
          body: body ? JSON.stringify(body) : undefined,
        });
        const data = await res.json();
        if (!res.ok) throw new Error(`${method} ${url} -> ${res.status}: ${JSON.stringify(data)}`);
        return data;
      };
      const notes = await req('/api/materials/folders', 'POST', { name: notesName, parent_id: null });
      const notesId = Number(notes.material.id);
      await req('/api/materials/files', 'POST', { name: '必背要点', parent_id: notesId, content: '# 必背要点\n' });
      const outer = await req('/api/materials/folders', 'POST', { name: outerName, parent_id: null });
      return { notesId, outerId: Number(outer.material.id) };
    }, { notesName, outerName });

    await page.getByTestId('p03-materials-refresh').click();
    const cardGitA = page.locator(`.mcard[data-id="${gitAId}"]`);
    const cardGitB = page.locator(`.mcard[data-id="${gitBId}"]`);
    const cardNotes = page.locator(`.mcard[data-id="${setup.notesId}"]`);
    const cardOuter = page.locator(`.mcard[data-id="${setup.outerId}"]`);
    await expect(cardGitA).toBeVisible();
    await expect(cardGitB).toBeVisible();
    await expect(cardGitA.locator('.mcard__git')).toBeVisible();
    await expect(cardOuter.locator('.mcard__git')).toHaveCount(0);

    // 1. Git folder CANNOT move or copy into another Git folder (both UI disabled + backend 409)
    await cardGitA.locator('[data-role="select-item"]').check();
    await page.locator('#materials-selection-move-btn').click();
    const moveModal = page.locator('#materials-move-modal');
    await expect(moveModal).toBeVisible();
    const gitBOption = page.locator(`#materials-move-folder-list [data-move-folder-id="${gitBId}"]`);
    await expect(gitBOption).toBeVisible();
    await expect(gitBOption).toBeDisabled();
    await expect(gitBOption).toHaveAttribute('data-git-nested-blocked', 'true');
    await expect(gitBOption).toContainText('禁止嵌套');
    await moveModal.locator('[data-dismiss="modal"]').first().click();
    await expect(moveModal).toBeHidden();

    await page.locator('#materials-selection-copy-btn').click();
    await expect(moveModal).toBeVisible();
    await expect(gitBOption).toBeDisabled();
    await expect(gitBOption).toHaveAttribute('data-git-nested-blocked', 'true');
    await moveModal.locator('[data-dismiss="modal"]').first().click();
    await expect(moveModal).toBeHidden();
    await page.locator('#materials-selection-clear-btn').click();

    const [attrARes, attrBRes] = await Promise.all([
      page.request.get(`/api/materials/${gitAId}/attributes`),
      page.request.get(`/api/materials/${gitBId}/attributes`),
    ]);
    const attrA = await attrARes.json();
    const attrB = await attrBRes.json();
    const blockedMoveRes = await page.request.post(`/api/materials/${gitAId}/move`, {
      data: {
        target_parent_id: gitBId,
        expected_updated_at: attrA.attributes?.updated_at || 'legacy',
        expected_target_updated_at: attrB.attributes?.updated_at || 'legacy',
      },
    });
    const blockedCopyRes = await page.request.post(`/api/materials/${gitAId}/copy`, {
      data: { target_parent_id: gitBId },
    });
    expect(blockedMoveRes.status()).toBe(409);
    expect(blockedCopyRes.status()).toBe(409);

    // 2. Non-Git folder CAN move into Git folder + one-click add/commit/push with auto commit message
    await cardNotes.locator('[data-role="select-item"]').check();
    await page.locator('#materials-selection-move-btn').click();
    await expect(moveModal).toBeVisible();
    const gitAOption = page.locator(`#materials-move-folder-list [data-move-folder-id="${gitAId}"]`);
    await expect(gitAOption).toBeEnabled();
    await gitAOption.click();
    await expect(page.locator('#materials-move-git-push-box')).toBeVisible();
    await page.locator('#materials-move-git-push-check').check();

    const moveNotesPromise = page.waitForResponse((res) =>
      res.url().includes(`/api/materials/${setup.notesId}/move`) && res.request().method() === 'POST',
    );
    const pushRepoAPromise = page.waitForResponse((res) =>
      res.url().includes(`/api/materials/${gitAId}/repository/command`) && res.request().method() === 'POST',
    );
    await page.locator('#materials-move-submit-btn').click();
    expect((await moveNotesPromise).status()).toBe(200);
    const pushRepoARes = await pushRepoAPromise;
    expect(pushRepoARes.status()).toBe(200);
    const pushRepoABody = await pushRepoARes.json();
    expect(pushRepoABody.status).toBe('success');
    await expect(moveModal).toBeHidden();
    await expect(cardNotes).toHaveCount(0);
    await expect(cardGitA.locator('.mcard__git-last')).toContainText('刚刚推送', { timeout: 10_000 });

    const remoteAFiles = runGit(repoA.bareDir, ['-c', 'core.quotepath=false', 'ls-tree', '-r', '--name-only', 'master']);
    expect(remoteAFiles).toContain(`${notesName}/必背要点.md`);
    const remoteALastCommit = runGit(repoA.bareDir, ['log', '-1', '--pretty=%s']);
    expect(remoteALastCommit).toContain(notesName);

    // 3. Move Git folder into non-Git folder -> outside has NO Git actions; only entering nested Git folder unlocks Git operations
    await cardGitA.locator('[data-role="select-item"]').check();
    await expect(page.locator('#materials-selection-bar')).toBeVisible();
    await page.locator('#materials-selection-move-btn').click();
    await expect(moveModal).toBeVisible();
    const outerOption = page.locator(`#materials-move-folder-list [data-move-folder-id="${setup.outerId}"]`);
    await expect(outerOption).toBeEnabled();
    await outerOption.click();
    await expect(page.locator('#materials-move-git-push-box')).toBeHidden();
    const moveGitIntoOuterPromise = page.waitForResponse((res) =>
      res.url().includes(`/api/materials/${gitAId}/move`) && res.request().method() === 'POST',
    );
    await page.locator('#materials-move-submit-btn').click();
    expect((await moveGitIntoOuterPromise).status()).toBe(200);
    await expect(moveModal).toBeHidden();
    await expect(cardGitA).toHaveCount(0);
    await expect(cardOuter.locator('.mcard__git')).toHaveCount(0);

    // Outer non-Git folder containing nested Git repo is ALSO blocked from moving into GitB
    await cardOuter.locator('[data-role="select-item"]').check();
    await page.locator('#materials-selection-move-btn').click();
    await expect(moveModal).toBeVisible();
    await expect(gitBOption).toBeDisabled();
    await expect(gitBOption).toHaveAttribute('data-git-nested-blocked', 'true');
    await moveModal.locator('[data-dismiss="modal"]').first().click();
    await expect(moveModal).toBeHidden();
    await page.locator('#materials-selection-clear-btn').click();

    // Enter outer non-Git folder in Explorer: NO Git panel at outer level; entering nested GitA unlocks Git operations + one-click commit-push
    await cardOuter.locator('.mcard__actions [data-action="explore"]').click();
    const detailModal = page.locator('#materials-detail-modal');
    await expect(detailModal).toBeVisible();
    await expect(detailModal.locator('[data-mx-git]')).toHaveCount(0);

    await detailModal.locator(`[data-mx-open="${gitAId}"]`).first().click();
    await expect(detailModal.locator('[data-mx-git]')).toBeVisible({ timeout: 10_000 });
    await expect(detailModal.locator('[data-mx="git-update"]')).toBeVisible();
    await expect(detailModal.locator('[data-mx="git-commit-push"]')).toBeVisible();

    // Add a file inside nested GitA and trigger one-click commit-push right from inside nested GitA
    await page.evaluate(async ({ gitAId }) => {
      const res = await fetch('/api/materials/files', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: '嵌套补充', parent_id: gitAId, content: '# 嵌套补充\n' }),
      });
      if (!res.ok) throw new Error(`create nested file failed: ${res.status}`);
    }, { gitAId });

    const nestedPushPromise = page.waitForResponse((res) =>
      res.url().includes(`/api/materials/${gitAId}/repository/command`) && res.request().method() === 'POST',
    );
    await detailModal.locator('[data-mx="git-commit-push"]').click();
    const nestedPushRes = await nestedPushPromise;
    expect(nestedPushRes.status()).toBe(200);
    const nestedPushBody = await nestedPushRes.json();
    expect(nestedPushBody.status).toBe('success');

    const remoteAFilesAfterNested = runGit(repoA.bareDir, ['-c', 'core.quotepath=false', 'ls-tree', '-r', '--name-only', 'master']);
    expect(remoteAFilesAfterNested).toContain('嵌套补充.md');
    const remoteALastCommitNested = runGit(repoA.bareDir, ['log', '-1', '--pretty=%s']);
    expect(remoteALastCommitNested).toContain('嵌套补充');

    await expectNoBrowserErrors(errors, testInfo);
    } finally {
      fs.rmSync(gitRoot, { recursive: true, force: true });
    }
  });

  test('teacher can open the final grade transcript import and generation workflows', async ({ page }, testInfo) => {
    const fixture = readFixture();
    const errors = collectBrowserErrors(page);

    await loginTeacher(page, fixture);
    await page.goto('/manage/archive/final-grade-transcripts');
    await expect(page.getByRole('heading', { name: '期末成绩单', exact: true })).toBeVisible();
    await expect(page.locator('[data-process-classroom-generate]')).toBeVisible();
    await expect(page.locator('[data-process-ai-import]')).toBeVisible();

    let releasePrepare!: () => void;
    const prepareGate = new Promise<void>((resolve) => {
      releasePrepare = resolve;
    });
    await page.route(/\/api\/classrooms\/\d+\/final-grade-transcript\/prepare$/, async (route) => {
      await prepareGate;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          status: 'academic_query_failed',
          ready: false,
          message: '测试中的教务名单暂不可用',
        }),
      });
    });

    await page.locator('[data-process-classroom-generate]').click();
    await expect(page.locator('#materials-classroom-generate-modal')).toBeVisible();
    const offering = page.locator('[data-materials-final-grade-offering-id]').first();
    await expect(offering).toBeVisible();
    await offering.click();
    await expect(page.locator('#materials-final-grade-wizard')).toBeVisible();
    await expect(page.locator('#materials-final-grade-wizard')).toContainText('仅展示 1 份教师需要的期末成绩单');
    await expect(page.locator('#materials-final-grade-wizard')).toContainText('教务考试名单');
    await expect(page.locator('#materials-final-grade-refresh-btn')).toBeDisabled();
    await expect(page.locator('#materials-final-grade-refresh-btn')).toHaveClass(/is-loading/);
    await expect(page.locator('#materials-classroom-generate-submit-btn')).toBeDisabled();
    await expect(page.locator('#materials-classroom-generate-submit-btn')).toHaveClass(/is-loading/);
    releasePrepare();
    await expect(page.locator('#materials-final-grade-source-grid')).toContainText('来源状态尚未判定');
    await expect(page.locator('#materials-final-grade-source-grid')).not.toContainText('缺少来源');
    await expect(page.locator('#materials-final-grade-refresh-btn')).toBeEnabled();

    await page.unroute(/\/api\/classrooms\/\d+\/final-grade-transcript\/prepare$/);
    await page.route(/\/api\/classrooms\/\d+\/final-grade-transcript\/prepare$/, async (route) => {
      const requestBody = route.request().postDataJSON() as { exam_grade_record_id?: number | null };
      const manualExam = Number(requestBody?.exam_grade_record_id || 0) === 72;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          status: 'success',
          verification_status: manualExam ? 'ready' : 'exam_source_incomplete',
          ready: manualExam,
          message: manualExam ? '两份来源已核对完成。' : '请选择可用的考核登分表。',
          roster: {
            ready: true,
            student_count: 2,
            signature: 'a'.repeat(64),
            students: [
              { row_order: 1, student_number: '20240101', student_name: '学生一' },
              { row_order: 2, student_number: '20240102', student_name: '学生二' },
            ],
          },
          sources: {
            ordinary_grade_record: {
              ready: true,
              record_found: true,
              record_id: 70,
              label: '平时成绩表',
              source_name: '2025-2026-2 平时成绩表.xlsx',
              matched_count: 2,
              selection_mode: 'automatic',
              similarity_score: 100,
            },
            exam_grade_record: manualExam ? {
              ready: true,
              record_found: true,
              record_id: 72,
              label: '考核登分表',
              source_name: '导入-考核登分表-软工2302班.xlsx',
              matched_count: 2,
              selection_mode: 'manual',
              similarity_score: 95,
              context_mismatches: [],
            } : {
              ready: false,
              record_found: false,
              label: '考核登分表',
              message: '未找到严格对应材料。',
              generate_url: '/manage/archive/exam-grade-records',
            },
          },
          roster_sync: { status: 'success', cache_hit: true, freshness: { remaining_seconds: 1200 } },
        }),
      });
    });
    await page.route(/\/api\/classrooms\/\d+\/final-grade-transcript\/source-candidates\?document_type=exam_grade_record$/, async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          status: 'success',
          items: [
            {
              record_id: 72,
              document_type: 'exam_grade_record',
              title: '导入-考核登分表-软工2302班.xlsx',
              similarity_score: 95,
              selectable: true,
              matched_count: 2,
              fields: {
                academic_year: '2025-2026',
                semester: '第二学期',
                course_name: '计算机网络',
                class_name: '软工2302班',
              },
              context_mismatches: [],
            },
            {
              record_id: 73,
              document_type: 'exam_grade_record',
              title: '错误名单.xlsx',
              similarity_score: 61,
              selectable: false,
              matched_count: 1,
              conflict_count: 1,
              selection_message: '考核登分表有 1 名学生学号相同但姓名不一致。',
              fields: { course_name: '计算机网络', class_name: '软工2303班' },
              context_mismatches: ['班级：材料“软工2303班” / 当前“软工2302班”'],
            },
          ],
        }),
      });
    });
    await page.locator('#materials-final-grade-refresh-btn').click();
    await expect(page.locator('#materials-final-grade-source-grid')).toContainText('手动选择');
    await page.locator('[data-materials-final-grade-manual-source="exam_grade_record"]').click();
    await expect(page.locator('.lp-modal')).toContainText('按近似度从高到低');
    const manualCandidates = page.locator('[data-materials-final-grade-source-record-id]');
    await expect(manualCandidates).toHaveCount(2);
    await expect(manualCandidates.nth(1)).toBeDisabled();
    await manualCandidates.nth(0).click();
    await expect(page.locator('#materials-final-grade-source-grid')).toContainText('导入-考核登分表-软工2302班.xlsx');
    await expect(page.locator('#materials-final-grade-source-grid')).toContainText('已就绪 · 手动选择');

    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.locator('#materials-final-grade-wizard')).toBeVisible();
    await expect(page.locator('#materials-final-grade-refresh-btn')).toBeVisible();
    const hasHorizontalOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth + 1,
    );
    expect(hasHorizontalOverflow).toBeFalsy();
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.locator('#materials-classroom-generate-modal [data-dismiss="modal"]').first().click();

    await page.locator('[data-process-ai-import]').click();
    await expect(page.locator('#materials-ai-import-modal')).toBeVisible();
    await expect(page.locator('#materials-final-grade-import-context')).toBeVisible();
    await expect(page.locator('#materials-final-grade-import-year')).toHaveAttribute('required', '');
    await expect(page.locator('#materials-final-grade-import-semester')).toHaveAttribute('required', '');
    await expect(page.locator('#materials-final-grade-import-offering')).toBeVisible();
    await expect(page.locator('#materials-ai-import-format-hint')).toContainText('学校模板 Excel');

    await expectNoBrowserErrors(errors, testInfo);
  });

  test('student cannot open teacher materials management page', async ({ page }, testInfo) => {
    const fixture = readFixture();
    const errors = collectBrowserErrors(page);

    await loginStudent(page, fixture);
    await page.goto('/manage/library/materials', { waitUntil: 'domcontentloaded' });
    await page.waitForLoadState('networkidle').catch(() => undefined);
    await expect(page.locator('[data-lanshare-island="materials-manage-page"]')).toHaveCount(0);
    await expect(page.getByTestId('p03-materials-list')).toHaveCount(0);

    await page.goto('/manage/archive/final-grade-transcripts', { waitUntil: 'domcontentloaded' });
    await page.waitForLoadState('networkidle').catch(() => undefined);
    await expect(page.locator('[data-lanshare-island="materials-manage-page"]')).toHaveCount(0);
    await expect(page.getByRole('heading', { name: '期末成绩单', exact: true })).toHaveCount(0);

    await expectNoBrowserErrors(errors, testInfo);
  });
});
