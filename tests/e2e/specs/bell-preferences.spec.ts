import { test, expect } from '@playwright/test';
import path from 'node:path';
import fs from 'node:fs';
import { loginStudent, loginTeacher, readFixture } from '../fixtures/p03';

// Run only on a synthetic fixture seeded with the role-specific preview cases.
test.skip(!process.env.BELL_EVIDENCE_DIR, 'Requires the bell preference synthetic fixture');
for (const role of ['teacher', 'student'] as const) {
    test.describe(role, () => {
        test.use({ hasTouch: role === 'student' });
        test('filters, settings, and tool rail', async ({ page, baseURL }) => {
            const fixture = readFixture();
            expect(fixture).toMatchObject({ p03Synthetic: true });
            const health = await (await page.request.get('/api/internal/health')).json();
            expect(health.database_path).toBe(fixture.databasePath);
            const errors: string[] = [];
            const previews: string[] = [];
            const batches: {filter: string, notification_ids: number[]}[] = [];
            page.on('request', r => {
                if (r.url().endsWith('/message-center/preview/read')) batches.push(r.postDataJSON());
            });
            page.on('pageerror', e => { console.error(e.message); errors.push(e.message); });
            page.on('request', r => { if (r.url().includes('/message-center/preview')) previews.push(r.url()); });
            await page.route('**/*', route => new URL(route.request().url()).origin === baseURL ? route.continue() : route.abort());
            const shot = (name: string) => page.screenshot({ path: path.join(process.env.BELL_EVIDENCE_DIR!, role + '-' + name + '.png') });
            await (role === 'teacher' ? loginTeacher : loginStudent)(page, fixture);
            const trigger = page.locator('#lq-floating-bell-trigger');
            const panel = page.locator('[data-bell-panel]');
            await expect(trigger.locator('[data-message-center-bell-count]')).toBeVisible();
            if (role === 'teacher') {
                // Exercise the actual whiteboard launcher in the reader layout, without a lesson upload.
                const manifest = JSON.parse(fs.readFileSync('static/assets/manifest.json', 'utf-8'));
                await page.evaluate(async url => {
                    document.body.classList.add('ls-render-shell-page');
                    const module = await import(url);
                    module.initTeacherWhiteboard({ userRole: 'teacher', materialId: '12', userId: '1' });
                }, '/static/' + manifest.entries['js/teacher_whiteboard.js']);
                await expect(page.locator('#teacher-whiteboard-fab')).toBeVisible();
            } else {
                await page.setViewportSize({ width: 390, height: 780 });
            }
            await expect(page.locator('#ai-chat-fab')).toBeVisible();
            await shot('tools');
            const rects = await page.locator('[data-bell-tools] button:visible').evaluateAll(nodes => nodes.map(n => n.getBoundingClientRect().toJSON()));
            console.log(role, 'tools', rects);
            expect(rects).toHaveLength(role === 'teacher' ? 3 : 2);
            rects.sort((a,b) => a.y-b.y);
            for (let i = 1; i < rects.length; i++) {
                expect(Math.abs(rects[i].x - rects[0].x)).toBeLessThan(1);
                expect(rects[i].width).toBe(rects[0].width);
                expect(rects[i].y).toBeGreaterThanOrEqual(rects[i-1].bottom);
            }
            expect(previews).toHaveLength(0);
            const before = page.url();
            if (role === 'teacher') {
                const board = page.locator('#teacher-whiteboard-fab');
                await board.click();
                await expect(board).toHaveAttribute('aria-pressed', 'true');
                await board.click();
                await expect(board).toHaveAttribute('aria-pressed', 'false');
                const centre = rects[1];
                const drag = async (x: number, y: number) => {
                    await board.hover();
                    await page.mouse.down();
                    await page.mouse.move(x, y, { steps: 5 });
                    await page.mouse.up();
                };
                await drag(900, 400);
                await expect(board).toHaveClass(/is-detached/);
                await drag(centre.x + 20, centre.y + 20);
                await expect(board).not.toHaveClass(/is-detached/);
            }
            await trigger.click();
            const rows = panel.locator('[data-bell-item-id]');
            await expect(rows).toHaveCount(5);
            const filter = (name: string) => panel.locator('[data-bell-filter="' + name + '"]');
            const count = panel.locator('[data-bell-foot-hint]');
            const mark = panel.locator('[data-bell-mark-current]');
            const dot = (key: string) => filter(key).evaluate(button => getComputedStyle(button, '::after').content);
            for (const key of ['all', 'return', 'private_message', 'work', 'grading']) {
                expect(await dot(key), key).not.toBe('none');
            }
            expect(await dot('appeal')).toBe('none');
            await filter('return').click();
            await expect(rows).toHaveCount(1);
            await expect(rows.first()).toContainText('作业退回');
            await filter('private_message').click();
            await expect(rows.first()).toContainText('私信');
            await filter('appeal').click();
            await expect(rows).toHaveCount(2);
            await expect(rows.first()).toHaveAttribute('data-bell-read', 'true');
            await expect(count).toHaveText('2/0');
            await expect(mark).toBeDisabled();
            await mark.dispatchEvent('click');
            expect(batches).toHaveLength(0);
            await filter('grading').click();
            await expect(rows.first()).toHaveAttribute('data-bell-item-category', role === 'teacher' ? 'ai_feedback' : 'grading_result');
            await filter('work').click();
            await expect(rows).toHaveCount(5);
            await expect(rows.first()).toContainText('第 9 次');
            console.log('blur hosts in toolbar', await page.locator('[data-bell-tools] *').evaluateAll(nodes =>
                nodes.filter(n => getComputedStyle(n).backdropFilter !== 'none' && n.getBoundingClientRect().width).map(n=>n.className)));
            expect(page.url()).toBe(before);
            await expect(count).toHaveText('5/9');
            await expect(mark).toBeEnabled();
            await shot('work');
            await page.setViewportSize({ width: 360, height: 640 });
            await page.evaluate(() => document.documentElement.setAttribute('data-appearance', 'dark'));
            await shot('narrow');
            const box = (await panel.boundingBox())!;
            expect(box.y).toBeGreaterThanOrEqual(0);
            expect(box.x).toBeGreaterThanOrEqual(0);
            expect(box.x + box.width).toBeLessThanOrEqual(360);
            const ids = () => rows.evaluateAll(nodes => nodes.map(el => Number(el.getAttribute('data-bell-item-id'))));
            const first = await ids();
            await mark.click();
            await expect(count).toHaveText('4/4');
            await expect(rows.first()).toContainText('第 4 次');
            expect(await dot('work')).not.toBe('none');
            const second = await ids();
            expect(second).toHaveLength(4);
            expect(second.every(id => !first.includes(id))).toBeTruthy();
            await shot('next');
            await mark.click();
            await expect(count).toHaveText('5/0');
            await expect(mark).toBeDisabled();
            await expect(rows.first()).toHaveAttribute('data-bell-read', 'true');
            expect(await ids()).toEqual(first);
            expect(await dot('work')).toBe('none');
            expect(await dot('return')).not.toBe('none');
            await mark.dispatchEvent('click');
            expect(batches).toEqual([{filter: 'work', notification_ids: first}, {filter: 'work', notification_ids: second}]);
            expect(page.url()).toBe(before);
            await page.setViewportSize({ width: 320, height: 568 });
            const footer = panel.locator('footer');
            await expect(footer).toBeInViewport();
            expect(await footer.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true);
            await shot('cleared');
            await page.keyboard.press('Escape');
            await expect(trigger).toBeFocused();
            await page.setViewportSize({ width: role === 'teacher' ? 1280 : 390, height: 860 });
            await trigger.click();
            await panel.locator('[data-bell-settings]').click();
            const dialog = page.locator('.lq-dialog__surface:visible').filter({ hasText: '通知设置' });
            const input = dialog.locator('#mc-pref-private-message');
            await expect(input).toBeChecked();
            await expect(dialog.locator('.mc-notify-settings__status')).toBeVisible();
            console.log('dialog', await dialog.evaluate(el => ({bottom:el.getBoundingClientRect().bottom,
              z:getComputedStyle(el.parentElement!).zIndex, dock:document.elementsFromPoint(198,840).slice(0,5).map(n=>[n.className,getComputedStyle(n).zIndex])})));
            await expect(dialog.getByRole('button', { name: '完成' })).toBeInViewport();
            await shot('settings');
            const save = page.waitForResponse(r => r.url().endsWith('/message-center/preferences') && r.request().method() === 'PUT');
            await input.click();
            expect((await save).ok()).toBeTruthy();
            await expect(input).not.toBeChecked();
            await dialog.getByRole('button', { name: '完成' }).click();
            await page.goto(role === 'teacher' ? '/manage/me/notifications' : '/profile?section=notifications');
            await expect(page.locator('#message-center-tabs button').first()).toBeVisible();
            // Mark the remaining notifications and private messages in the same bell.
            await trigger.click();
            await expect(rows.first()).toHaveAttribute('data-bell-read', 'false');
            for (let batch = 0; batch < 5 && await mark.isEnabled(); batch++) {
                const beforeBatch = await count.textContent();
                await mark.click();
                await expect(count).not.toHaveText(beforeBatch!);
            }
            await expect(count).toHaveText('5/0');
            await expect(panel.locator('[data-has-unread]')).toHaveCount(0);
            await expect(trigger.locator('[data-message-center-bell-count]')).toBeHidden();
            await expect(mark).toBeDisabled();
            await expect(page.locator('[data-mark-notification]')).toHaveCount(0);
            await page.keyboard.press('Escape');
            await page.locator('#message-center-settings').evaluate(el => el.scrollIntoView({block:'center'}));
            await page.locator('#message-center-settings').click();
            console.log('message center', errors);
            await expect(input).not.toBeChecked();
            await input.click();
            const select = dialog.locator('#mc-pref-private-message-mode');
            await expect(select).toBeEnabled();
            for (const mode of ['silent', 'normal', 'email', 'strong']) {
                const saved = page.waitForResponse(r => r.url().endsWith('/message-center/preferences') && r.request().method() === 'PUT');
                await select.selectOption(mode, { force: true });
                expect((await saved).ok()).toBeTruthy();
                await expect(select).toBeEnabled();
                const preview = dialog.locator('[data-preview-mode]');
                if (mode === 'silent') {
                    await expect(preview).toHaveCount(0);
                } else {
                    await expect(preview).toHaveCSS('animation-iteration-count', mode === 'normal' ? '1' : '3');
                    await expect(preview).toHaveCSS('animation-name', mode === 'normal' ? 'lq-bell-normal-icon' : 'lq-bell-important-icon');
                    if (mode === 'email') await shot('email');
                }
                const hint = dialog.locator('.mc-notify-settings__row:has(#mc-pref-private-message)').locator('.mc-notify-settings__help');
                if (mode === 'email') {
                    await expect(hint).toBeVisible();
                    await expect(hint).toHaveText(/邮件/);
                }
                else await expect(hint).toBeHidden();
            }
            for (const name of ['课堂与学习', '事务与协作', '博客与就业', '常用消息']) {
                await dialog.getByText(name, { exact: true }).click();
                await expect(dialog.locator('section[aria-label="' + name + '"] input').first()).toBeAttached();
            }
            await expect(dialog.locator('.mc-notify-settings__status')).toHaveText('已保存');
            const result = await (await page.request.get('/api/message-center/preferences')).json();
            expect(result.groups[0].events.find((event: any) => event.key === 'private_message')).toMatchObject({enabled:true,mode:'strong'});
            await page.emulateMedia({ reducedMotion: 'reduce' });
            await expect(dialog.locator('[data-preview-mode]')).toHaveCSS('animation-name', 'none');
            await dialog.getByRole('button', { name: '完成' }).click();
            await expect(dialog).not.toBeVisible();
            await page.emulateMedia({ reducedMotion: 'no-preference' });
            // Exercise the production event bridge and motion rules without creating a real message.
            const deliveries = await page.evaluate(() => {
                const shell = document.querySelector<HTMLElement>('[data-lq-floating-bell]')!;
                const icon = shell.querySelector('.lq-bell-float__icon')!;
                return ['silent', 'normal', 'strong'].map((mode, index) => {
                    const notification = { id: 5000 + index, category: 'private_message', metadata: { delivery_mode: mode } };
                    window.dispatchEvent(new CustomEvent('message-center:bell-push', { detail: { notification } }));
                    return [shell.dataset.bellState, getComputedStyle(icon).animationIterationCount];
                });
            });
            expect(deliveries).toEqual([['idle', '1'], ['shaking-normal', '1'], ['pulsing-important', '3']]);
            console.log(role, 'preview requests', previews.length, 'errors', errors);
            expect(errors).toEqual([]);
        });
    });
}
