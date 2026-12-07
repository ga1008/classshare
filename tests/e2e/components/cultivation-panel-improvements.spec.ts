import { expect, test } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const pyBin = process.env.PYTHON_BIN || 'python';
const entries = JSON.parse(fs.readFileSync('static/assets/manifest.json', 'utf8')).entries;
const asset = (key: string) => '/static/' + entries[key];
const shell = execFileSync(pyBin, ['-c',
    "from jinja2 import Environment,FileSystemLoader; import sys; sys.stdout.buffer.write(Environment(loader=FileSystemLoader('templates')).get_template('partials/cultivation_panel.html').render().encode())",
], { encoding: 'utf8' });

const yeYuningFixedPayload = {
    score: 91.7,
    progress_percent: 97,
    snapshot_status: 'ready',
    class_position_status: 'ready',
    current_level: {
        key: 'complete_mastery',
        level_key: 'complete_mastery',
        name: '完全掌握',
        level_name: '完全掌握',
        short_name: '圆满',
        tier: 8,
        unlock_score: 88,
        theme: 'complete_mastery',
        aura_label: '灵台澄澈，融会贯通',
    },
    next_stage: {
        key: 'autonomous_refinement',
        name: '自主精进',
        short_name: '精进',
        tier: 9,
        unlock_score: 95,
        progress_percent: 97,
        pass_score: 80,
        status: 'available',
    },
    stages: [],
    minigame: { points: 0 },
    growth: {
        model_version: 'growth-v2-2026-10',
        exponent: 1.45,
        raw_score: 82,
        score: 91.7,
        bonus: 9.7,
        marginal_value: 0.67,
        phase: 'late',
        phase_label: '深耕期 · 同样的努力带来的修为增长放缓',
        note: '修为按成长曲线换算：起步阶段每一分基础积累都放大计入，越接近巅峰同样的努力换来的修为越少。',
        next_stage: { key: 'autonomous_refinement', unlock_score: 95, raw_required: 87.3, raw_gap: 5.3, score_gap: 3.3, minigame_deficit: 0 },
    },
    breakdown: [
        {
            key: 'material',
            label: '学习材料',
            description: '课次材料从上课时起计入。新增材料时保留已获修为，继续研读和掌握可积累剩余分数。',
            weight: 45,
            points: 37,
            percent: 82,
            remaining: 8,
            signals: [
                { key: 'reading', label: '研读覆盖', available: true, ratio: 0.7826, percent: 78, points: 18.5, max_points: 22.5, value_label: '18 / 23 份读完' },
                { key: 'mastery', label: '掌握检验', available: true, ratio: 0.7826, percent: 78, points: 13, max_points: 15.8, value_label: '18 / 23 份掌握' },
                { key: 'depth', label: '研读深度', available: true, ratio: 0.79, percent: 79, points: 5.5, max_points: 6.8, value_label: '深度 79%' },
            ],
        },
        {
            key: 'task',
            label: '作业考试',
            description: '按时、高质量地完成每一次作业与考试',
            weight: 35,
            points: 32.8,
            percent: 94,
            remaining: 2.2,
            signals: [
                { key: 'completion', label: '任务完成', available: true, ratio: 1, percent: 100, points: 17.5, max_points: 17.5, value_label: '5 / 5 已提交' },
                { key: 'quality', label: '完成质量', available: true, ratio: 0.9, percent: 90, points: 9.5, max_points: 10.5, value_label: '均分 90' },
                { key: 'punctuality', label: '按时提交', available: true, ratio: 1, percent: 100, points: 4.2, max_points: 4.2, value_label: '5 / 5 按时' },
                { key: 'breadth', label: '任务广度', available: true, ratio: 0.57, percent: 57, points: 1.6, max_points: 2.8, value_label: '覆盖 57% 任务类型' },
            ],
        },
        {
            key: 'interaction',
            label: '互动求助',
            description: '提问、讨论、互助与课堂活动参与',
            weight: 15,
            points: 7.7,
            percent: 51,
            remaining: 7.3,
            signals: [
                { key: 'ai_questions', label: 'AI 提问', available: true, ratio: 0, percent: 0, points: 0, max_points: 4.8, value_label: '0 次' },
                { key: 'discussion', label: '研讨发言', available: true, ratio: 1, percent: 100, points: 3.3, max_points: 3.3, value_label: '18 条' },
                { key: 'mentions', label: '@助教追问', available: true, ratio: 1, percent: 100, points: 2.2, max_points: 2.2, value_label: '5 次' },
                { key: 'private', label: '私信求助', available: true, ratio: 1, percent: 100, points: 2.2, max_points: 2.2, value_label: '3 次' },
                { key: 'peer_help', label: '同伴互助', available: true, ratio: 0, percent: 0, points: 0, max_points: 2.6, value_label: '0 次' },
                { key: 'live', label: '课堂活动', available: false, ratio: 0, percent: 0, points: 0, max_points: 0, value_label: '暂未开展' },
            ],
        },
        {
            key: 'consistency',
            label: '稳定投入',
            description: '每天都来、专注投入的稳定节奏',
            weight: 5,
            points: 4.5,
            percent: 90,
            remaining: 0.5,
            signals: [
                { key: 'active_days', label: '活跃天数', available: true, ratio: 1, percent: 100, points: 1.5, max_points: 1.5, value_label: '5 天' },
                { key: 'streak', label: '连续修炼', available: true, ratio: 1, percent: 100, points: 1, max_points: 1, value_label: '连续 4 天' },
            ],
        },
    ],
    score_opportunities: [
        {
            type: 'interaction',
            component: 'interaction',
            title: '向课堂 AI 助教提问（还可计 8 次）',
            summary: '一键打开 AI 助手并自动勾选「记入本课互动」，围绕课程难点提问。',
            estimated_delta: 2.9,
            action_label: '去提问',
            action_url: '/classroom/13?open_ai=course_question',
        },
        {
            type: 'material',
            component: 'material',
            title: '研读《第19讲：拥塞控制与流量管理》',
            summary: '直达课堂文档正文，读完并掌握即可获得修为。',
            estimated_delta: 1.3,
            action_label: '去研读',
            action_url: '/materials/view/119?class_offering_id=13&session_id=19',
        },
        {
            type: 'assignment',
            component: 'task',
            title: '作答《阶段随堂测验》',
            summary: '直达在线试卷作答，交卷批改后同步提升修为。',
            estimated_delta: 1.1,
            action_label: '去作答',
            action_url: '/exam/take/42',
        },
    ],
    recent_score_events: [
        { id: 1, event_type: 'material_progress', component: 'material', component_label: '材料研读', title: '《第18讲：可靠传输》', delta: 2.0, delta_label: '+2.0', created_at: '2026-12-04T08:30:00' },
    ],
};

const evidenceDir = path.resolve('.codex-temp/evidence/cultivation-improvement-20261207');

for (const { width, theme } of [
    { width: 1366, theme: 'light' },
    { width: 390, theme: 'dark' },
]) {
    test(`cultivation breakdown alignment, unavailable signal, and one-step action at ${width}px (${theme})`, async ({ page }) => {
        await page.setViewportSize({ width, height: 920 });
        const errors: string[] = [];
        page.on('pageerror', (error) => errors.push(error.message));

        await page.route('**/*', async (route) => {
            const url = new URL(route.request().url());
            if (url.origin !== 'https://cultivation.test') return route.abort();
            if (url.pathname.startsWith('/static/')) return route.fulfill({ path: path.join(process.cwd(), url.pathname.slice(1)) });
            if (url.pathname === '/api/classrooms/13/learning/progress') return route.fulfill({ json: { progress: yeYuningFixedPayload } });
            if (url.pathname !== '/classroom/13') return route.fulfill({ status: 404 });
            return route.fulfill({
                contentType: 'text/html',
                body: `<!doctype html><html lang="zh-CN" data-theme="${theme}" class="${theme === 'dark' ? 'dark' : ''}"><head>
                <meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
                <link rel="stylesheet" href="${asset('css/tailwind-app.css')}"><link rel="stylesheet" href="${asset('css/lq/pages/cultivation.css')}">
                </head><body><button data-cultivation-panel-open data-class-offering-id="13">查看修为</button>${shell}
                <script type="module">
                import {initCultivationPanel} from '${asset('js/cultivation_panel.js')}';
                window.__dispatchedActions = [];
                window.addEventListener('lanshare:classroom-opportunity-action', (e) => window.__dispatchedActions.push(e.detail));
                initCultivationPanel({classOfferingId:13,courseName:'计算机网络原理',progress:${JSON.stringify(yeYuningFixedPayload)}});
                </script></body></html>`,
            });
        });

        await page.goto('https://cultivation.test/classroom/13');
        await page.getByRole('button', { name: '查看修为' }).click();
        const dialog = page.getByRole('dialog');
        await expect(dialog).toBeVisible();

        // 1. Clean composition copy without "再计入小游戏作息 0 点"
        await expect(dialog.locator('.lq-cultivation__composition .lq-cultivation__section-head p'))
            .toHaveText('四项基础积累共 82 分，按成长曲线换算，当前修为 91.7。');

        // 2. Expand Learning Material & Interaction breakdowns
        await dialog.locator('[data-component="material"] summary').click();
        const interactionCard = dialog.locator('[data-component="interaction"]');
        await interactionCard.locator('summary').click();

        const values = await interactionCard.locator('.lq-cultivation__signal-value').allTextContents();
        expect(values).toEqual([
            '0 次 · 0/4.8',
            '18 条 · 3.3/3.3',
            '5 次 · 2.2/2.2',
            '3 次 · 2.2/2.2',
            '0 次 · 0/2.6',
            '暂未开展',
        ]);
        await expect(interactionCard.locator('li.is-unavailable')).toContainText('课堂活动');

        // 3. On desktop (1366px), all signal bar tracks in a card must have identical left & width!
        if (width >= 960) {
            const boxes = await interactionCard.locator('.lq-cultivation__signal-bar').evaluateAll((nodes) =>
                nodes.map((node) => {
                    const rect = node.getBoundingClientRect();
                    return { left: Math.round(rect.left), width: Math.round(rect.width) };
                }),
            );
            expect(boxes.length).toBe(6);
            for (const box of boxes) {
                expect(Math.abs(box.left - boxes[0].left)).toBeLessThanOrEqual(1);
                expect(Math.abs(box.width - boxes[0].width)).toBeLessThanOrEqual(1);
            }
            // And a 100%-ratio bar fill reaches the exact full width of the track
            const fillWidth = await interactionCard.locator('.lq-cultivation__signals > li').nth(1).locator('.lq-cultivation__signal-bar > i')
                .evaluate((el) => Math.round(el.getBoundingClientRect().width));
            expect(Math.abs(fillWidth - boxes[1].width)).toBeLessThanOrEqual(1);
        }

        // 4. Opportunities render subtitles and direct one-step URLs
        const opps = dialog.locator('.lq-cultivation__opportunity');
        await expect(opps).toHaveCount(3);
        await expect(opps.nth(0)).toContainText('一键打开 AI 助手并自动勾选「记入本课互动」');
        await expect(opps.nth(1)).toHaveAttribute('href', '/materials/view/119?class_offering_id=13&session_id=19');
        await expect(opps.nth(2)).toHaveAttribute('href', '/exam/take/42');

        // 5. Score event renders resolved title
        await dialog.getByText(/修为日志 · 最近/).click();
        await expect(dialog.locator('.lq-cultivation__ledger-what')).toHaveText('材料研读 · 《第18讲：可靠传输》');

        // Save screenshot evidence
        fs.mkdirSync(evidenceDir, { recursive: true });
        await dialog.screenshot({
            path: path.join(evidenceDir, `cultivation-panel-${width}px-${theme}.png`),
        });

        // 6. Clicking in-classroom AI opportunity closes modal and dispatches one-step action without reload!
        await opps.nth(0).click();
        await expect(dialog).toBeHidden();
        const actions = await page.evaluate(() => (window as any).__dispatchedActions);
        expect(actions).toEqual([{ search: '?open_ai=course_question', hash: '' }]);
        expect(errors).toEqual([]);
    });
}
