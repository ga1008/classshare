# LanShare 2C4G / 6 Mbps 传输与存储改进方案

> **文档版本**：v1.0（2026-12-11）
> **适用对象**：Gemini、codex 等编码代理；以及人工评审。
> **生产约束**：2 vCPU / 4 GB RAM / 70 GB 磁盘 / **6 Mbps 出网** / 单机 Docker Compose / 100–200 名学生并发。
> **基线提交**：`dev` 分支，工作树含 LSC 实验代码（见 WP-03）。
> **证据来源**：项目代码实测（本文每条"现状"均可按 `file:line` 复核）+ `E:\LanShare-LSC-Lab` 第二轮深度实验报告（下称 **R2 报告**）。

---

## 实施状态（2026-12-11 第二批）

> 说明：本表记录 2026-12-11 第一批（前序代理改动）与第二批（缺口补齐、运行时缺陷修复与回归收口）的真实落地边界；所有结论以本地隔离构建与单测实测为准，不包含未授权的生产部署。

| WP | 状态 | 已完成内容与关键修复 | 待运维窗口 / 延后说明 |
|---|---|---|---|
| **WP-01** | 已完成 | 按文件图哈希（schema 2）构建与运行时解析；**修复** React islands `legacyModuleUrl()` 在 schema 2 下 404（服务端注入轻量 `window.__LS_LEGACY_MODULE_HASHES` 哈希映射，不暴露裸脚本 URL 且每页减少内联体积）；**修复** `npm run check:lq-size` 兼容 schema 2 并通过 LQ 内部同目录相对导入保持与 SCC 归并，在不放宽 `18 KiB (18,432 B)` 预算前提下压回 `18,423 B`；修复 `native_lq_print.test.mjs`、`test_static_asset_graph.py` 及 8 份组件 E2E 规格对 schema 2 路径的适配；`tools/publish_static_assets.py` 增加 `assets/releases.json` 历史记录与 `--prune-keep`/`--apply` 安全清理（默认 dry-run，`keep >= 2`，永不删未登记目录与 `dist/assets`）；更新 `deployment/docker/STATIC_ASSET_UPGRADE.md`。 | 生产发布前需在维护窗口执行一次正式发布与 dry-run 清理核对。 |
| **WP-02** | 已完成 | 静态构建预产 `.br`/`.gz`（应用回退按客户端权重选择体积更小的副本）；新增 `classroom_app/services/static_encoding.py` 并在 `CacheControlStaticFiles` 完整实现 `Accept-Encoding` q-value 协商与 `Vary: Accept-Encoding`；`nginx.conf` 启用 `http2 on;`。 | 本机无 Docker/Nginx，`nginx -t` 及真实 iOS/Firefox/Android 兼容性需在部署维护窗口复核。 |
| **WP-03** | 已完成 | `classroom_app/routers/lsc_experiment.py` 已默认关闭（仅在 `LANSHARE_LSC_EXPERIMENT_ENABLED=1` 时挂载）；**修复** `templates/lsc_bench.html` 触发 `test_ai_workspace_templates` 失败，迁移至 `classroom_app/routers/lsc_bench.html`。 | — |
| **WP-04** | 延后 | — | 版本化预编码缓存 + singleflight 涉及多路由缓存失效矩阵与高频写一致边界，留待独立 PR 配合生产基线日志实测后再推进。 |
| **WP-05** | 已完成 | 作业提交列表/详情与作业详情条件 ETag/304 已落地；本批扩展至 3 个私信只读 GET 路由（`api_private_message_contacts`、`api_classroom_private_message_contacts`、`api_private_message_conversation`），统一强制 `Cache-Control: private, no-store`（不落浏览器磁盘缓存）、保留会话读取的已读提交副作用并同步更新 `agent_platform_request_registry` 路由摘要；`static/js/api.js` 新增 24 项内存 LRU `conditional` 缓存（401 清空、意外 304 单次无条件重试、返回深拷贝防调用方篡改）并接入 `classroom_private_messages.js` 与 `message_center.js`。 | — |
| **WP-06** | 已完成 | `classroom_app/services/submission_image_variants.py` 与作业/草稿图片路由（`files.py`、`homework_parts/drafts.py`）支持 `Accept: image/webp` 协商与 `Vary: Accept`：PNG/GIF/BMP/TIFF 优先无损 `exact=True`（保透明通道，超上限时按 0.7x 阈值回退有损），JPEG 走有损 WebP，完整保留旧 JPEG `v1` 哈希与 `IMAGE_VARIANT_FORMAT=jpeg` 紧急回退开关。 | 群聊/讨论区图片派生图（`chat_image_derivatives`）因 MIME 落库无法按请求头协商，明确不纳入本批。 |
| **WP-07** | 延后 | — | 考试答题上行 gzip 需前后端协同兼容与代理层解压核验，按计划后置。 |
| **WP-08** | 延后 | — | WebSocket 推送收敛与轮询退避需独立端到端压测验证，按计划后置。 |
| **WP-09** | 延后 | — | 群聊负载瘦身涉及前后端消息体字段兼容，按计划后置。 |
| **WP-10** | 已完成 | `tools/storage_report.py`、`tools/prune_orphan_files.py`（已补充派生变体文件并非 DB 列引用、删除会触发重建的提示）及 `tests/test_storage_tools.py`。 | 引用导出仅用于只读比对。工具没有文件删除入口，完整回收协议见 `docs/global-file-reference-protocol.md`。 |
| **WP-11** | 已完成 | `tools/perf/measure_page.mjs` 与 `tools/perf/nginx_bytes_report.py` 可复现采集脚本已就位。 | 生产 access log 基线采集需在有权限的运维环境执行。 |

> **基线既有无关失败说明**：在第二批修改前的全量后端基线回归（7,510 项）中，已存在 59 项失败与 100 项错误（均位于与本方案无关的模块，如 `test_minigame_*` 503、`test_offering_merge_*`/`test_agent_teaching_confirmation` 409、`test_agent_platform_requests` 既有 `http.polls.manage.*` 摘要差异、Windows SQLite `WinError 32` 清理锁以及 `homework_parts/common.py` 行数超限），本批不修改这些无关模块，并以「相对基线零新增失败，且 `test_static_asset_graph` 与 `test_ai_workspace_templates` 由失败转为通过」作为回归门禁。

---

### 2026-12-11 修复后的本地验收

正式构建包含 603 个原生资源入口。隔离发布后，1,891 个文件的内容摘要与构建产物一致。Chrome 验证了工作区截图、私信、作业草稿与附件恢复、失败重试、提交、教师条件刷新、退回重交及旧窗口冲突。实验协议清单不可用时，浏览器通过 JSON 取回了全部 60 条合成记录。

附件引用导出只生成候选盘点。默认 Nginx 使用 `gzip_static`，应用层支持 gzip 和 Brotli 协商。实验路由需要显式开启 `LANSHARE_LSC_EXPERIMENT_ENABLED`。6 Mbps 下的整课堂并发、Linux 代理链路和移动真机仍待验证。

本次 144 项后端专项、943 项前端单测和 39 项 Chrome 组件测试通过。修复期间运行的全量后端共 7,530 项，50 项失败、98 项错误、418 项跳过。作业浏览器闭环和最终专项已单独复跑。全量失败清单与验收摘要分别保存在本机 `.codex-temp/evidence/compression-fix-20261211/full-backend.json` 和 `verification.json`。

## 0. 如何使用本文档

1. **先读第 1–3 章**，理解物理约束与优先级。不要跳过：它决定了为什么某些"看起来收益大"的改动被排到后面。
2. **每个工作包（WP）是独立可交付单元**，包含：目标 → 现状证据 → 改动点 → 实现要点 → 测试 → 验收命令 → 回滚。一个 WP 一个 PR。
3. **工作包之间只在少数文件上重叠**，第 5 章给出了可并行的分组。禁止两个代理同时改同一文件。
4. **验收以命令输出为准**，不以"代码写完了"为准。第 6 章是总验收清单。
5. 本文档中的数字分为两类，务必区分：
   - **【实测】**：直接从本仓库代码/构建产物/日志得出，可复现；
   - **【R2 引用】**：来自 R2 报告在隔离环境测得的值，**不能直接当生产承诺**，仅作方向与量级参考。

### 0.1 硬性红线（违反即回滚）

- 不得连接或写入生产 PostgreSQL；不得读写 `/lanshare/data`。
- 不得在真实业务库上跑测试；单测统一 `python tools/test_backend.py`。
- 不得未经用户授权部署；部署沿用现有流程并分别报告"上线核验"与"Git 推送"结果。
- 临时产物必须自带退出清理；夹具使用 `TemporaryDirectory` + `enterContext`；一次性脚本放本轮 scratch。
- 修改任何前端视觉/共享模块前，先读 `DESIGN.md`、`docs/lq-component-contract-2026-09-27.md`、`docs/lq-module-registry.md`；改完跑 `npm run design:lint` 与 `npm run inventory:lq-modules`。

---

## 1. 物理基线：到底卡在哪里

### 1.1 把带宽换算成"每人每页能分到多少字节"

6 Mbps = 750 KB/s 的**全站共享**出口。N 名学生同秒请求，每人平均能分到的字节：

| 同时请求人数 | 1 秒内每人可分 | 5 秒内每人可分 | 10 秒内每人可分 | 20 秒内每人可分 |
|---:|---:|---:|---:|---:|
| 200 | 3.75 KB | 18.75 KB | 37.5 KB | 75 KB |
| 100 | 7.5 KB | 37.5 KB | 75 KB | 150 KB |

**这张表是整份方案的判据**：任何"首屏关键路径上的单个资源"超过约 30 KB，200 人同秒打开就必然超过 10 秒。

### 1.2 当前实测的冷启动体积

【R2 引用】真实 Chromium HTTP/2 冷启动（`e2_browser_coldstart.json`）：P0 基线首屏 **14,755 B**，而一次完整课堂页静态包在 R1 审计中为 **~302 KB（gzip）/ 256 KB（br）**。

按 1.1 的表反推：

- 302 KB × 200 人 = **60.4 MB** → 6 Mbps 排空需 **80 秒**。
- 256 KB × 200 人 = 51.2 MB → **68 秒**。

这就是"开学第一课全班同时打开页面卡死"的物理成因，与压缩算法无关，与**字节总量**有关。

### 1.3 45 分钟总账其实不紧

【R2 引用】45 分钟 200 人整课总下行：Legacy 154.82 MiB / 强 P0 15.11 MiB。6 Mbps × 2700 s 的**物理上限是 1.98 GB**。

结论：**真正的敌人是"同一秒的突发"，不是"一整节课的总量"**。因此：

- 所有优化里，**减少首屏关键路径字节数** 与 **让重复访问不再重下（缓存）** 的收益最高；
- "把单次响应再压小 30%" 在 1–2 KB 量级上只值几百字节，优先级低；
- 反过来，**轮询产生的重复请求**在 45 分钟里是纯浪费，属于第二梯队但量很大。

### 1.4 服务端算力同样稀缺

【实测】`classroom_app/config.py:154` `MAIN_WORKERS = 1`，`config.py:158` gzip level 6，`docker-compose.yml:86` `POSTGRES_POOL_MAX=12`。

单 worker + Python GIL 意味着：**请求热路径上的每一次压缩、每一次重复序列化，都是全局排队的**。

【R2 引用】E3 在本地 PG16 `pool=12` + `c=200` 下：无缓存时 **94% 的延迟来自连接池排队与重复查询/编码**；引入"版本化预编码缓存 + Singleflight"后 200 次请求收敛为 1 次，Wall 223.39 ms → 4.91 ms。方向明确，量级不可直接外推。

### 1.5 磁盘同样会满

70 GB，其中系统 + 镜像 + 数据库已占相当一部分。按 200 人 × 5 张图 × 200 KB × 每学期 10 次作业 × 10 个班估算，**单学期原始附件可达 20 GB 量级**，且当前是"原件 + JPEG 缩略图 + JPEG 预览"三份留存。这是必须现在设计的，不是以后的事。

---

## 2. 诊断：每条瓶颈的代码证据

按影响排序。每条都标了**能否本地复现验证**。

### D-1 静态资源全局单一哈希（影响最大）

【实测】`tools/build_static_assets.mjs:123`：

```js
const prefix = `/static/assets/${revision}/`;
```

`revision`（`:108–118`）是把 **全部源文件内容 + Vite manifest** 一起哈希出来的**单一**值。结果：

- 603 个静态产物全部挂在 `/static/assets/<同一个64位哈希>/` 下；
- 改动任意一个文件的任意一个字节 → **全部 603 个 URL 变化** → 所有学生的 `immutable` 缓存全部失效。

【R2 引用】实测放大 **43.5×**：改 `js/lq/layer.js` 一个字节，单课堂首屏被迫重下 43.5 倍流量；200 人规模下每次发版多浪费约 **57 MiB**。

这是缺陷而不是优化项：一次发版就是一次全班同时 60 MB 的下载。

**可本地复现**：改任一 `static/js/**` 文件一个空格 → `npm run build:assets` → 观察 `static/assets/` 下目录名变化，并 `diff` manifest 的 entries。

### D-2 边缘层缺 HTTP/2，且 Brotli 未启用

【实测】`nginx.conf:74`：

```nginx
listen 443 ssl;
```

**没有 `http2 on;`**（nginx 1.25.1+ 的写法）。生产 HTTPS 仍跑 HTTP/1.1。

【实测】`nginx.conf:102–103` 只有：

```nginx
gzip_static on;
gzip_vary on;
```

`nginx:1.27-alpine` 未编译 `ngx_brotli`，所以构建产出的 `.br` 在生产 **完全用不到**。

【实测】应用侧 `classroom_app/app.py:213` `StreamingAwareGZipMiddleware(minimum_size=1024, compresslevel=6)` 承担了所有动态响应的压缩——这是在**唯一一个 Python worker** 里做的。

【R2 引用】HTTP/1.1 vs HTTP/2 在单接口压测下几乎无差异（`W1 P0` 761 ms vs 752 ms），但 **HTTP/2 的价值在"单页多资源"**：首屏 30+ 个资源时，H1 的 6 连接上限会串行化。

### D-3 课堂实时状态仍在轮询

【实测】

| 位置 | 间隔 | 说明 |
|---|---:|---|
| `static/js/classroom_private_messages.js:15` `PRIVATE_REFRESH_MS` | 12 000 ms | 私信面板打开时轮询 |
| `static/js/attendance_dashboard_entry.js:63` | 60 000 ms | 考勤提醒轮询 |
| `static/js/chat.js` 讨论室心情 | ~8 000 ms | `scheduleDiscussionMoodRefresh(8000)` |
| `static/js/classroom_page.js:1477` 课次文档 | 6 000 ms | **仅在生成中**，可接受 |

【实测】课堂研讨室**已经是 WebSocket**（`static/js/chat.js:218` → `/ws/{classOfferingId}`），这是很好的基础。问题是**同一批学生同时开着**：私信轮询、考勤轮询、心情轮询三条独立通道。

【R2 引用】状态同步在 45 分钟 200 人规模下：5 s 全量轮询 298.3 MiB → HTTP 304+字段 Patch 23.9 MiB → WebSocket 字段差分 3.29 MiB（−98.9%）。

注意：R2 的 298.3 MiB 基线对应"每 5 秒全量拉取"，**真实产品并没有这么糟**。真实增量收益必须用生产日志重新测，不能照搬 98.9%。

### D-4 群聊走 REST 轮询 + `SELECT *`

【实测】`classroom_app/services/collaboration_service.py:2410 list_group_chat()`：

- 三种分支（`before_id` / 首次 / `after_id`）全部 `SELECT * FROM group_chat_messages`；
- 单页上限 `MAX_GROUP_CHAT_FETCH = 80`（`:2127`）；
- 每行都带 `attachments_json`（TEXT），与 `group_chat_attachments` 表内容**重复存储**；
- 之后还要 `_load_chat_sender_avatars` / `_load_chat_reply_map` 各一次查询。

【实测】该接口是 REST，没有 ETag/304，也没有长轮询。客户端靠 `after_id` 增量拉，但没有"没有新消息就不要返回体"的机制。

### D-5 图片管线用 JPEG，且预览偏大

【实测】`classroom_app/services/submission_image_variants.py:28–35`：

```python
VARIANT_MIME_TYPE = "image/jpeg"
IMAGE_VARIANTS = {
    "thumb":   {"max_size": (360, 360),   "quality": 80},
    "preview": {"max_size": (1600, 1600), "quality": 86},
}
```

【实测】`classroom_app/services/chat_image_derivatives.py`：

- `CHAT_IMAGE_THUMBNAIL_SIZE = 64`，`CHAT_IMAGE_PREVIEW_MAX_SIZE = (1024, 720)`；
- `CHAT_IMAGE_DERIVATIVE_MIME_TYPE = "image/jpeg"`，q82 / q84。

【实测】客户端讨论室消息列表**已正确使用缩略图**（`static/js/chat.js:2330 image.src = this.getAttachmentThumbnailUrl(attachment)`），点击才打开预览。这一点做对了。

问题在两处：

1. **格式**：截图类内容（代码、终端、公式）用 JPEG q86 会有振铃伪影。R2 用真实 WinRT OCR 实测：`WebP q80` 最坏 ΔCER **+3.57 pp**、`AVIF q60` **+9.09 pp**、`JPEG q75` **+26.19 pp** 全部未过门禁；而 **像素无损 WebP（`exact=True`）ΔCER = 0.00 pp**，体积只有 PNG 的 **12.9%–31.0%**。
2. **尺寸**：1600 px 的预览在 6 Mbps 下是奢侈品；讨论室 1024×720 对流式阅读也偏大。

### D-6 上行没有压缩

【实测】`classroom_app/config.py:242` `MAX_SUBMISSION_TOTAL_MB = 10`，`:237` `MAX_SUBMISSION_FILE_COUNT = 500`；`nginx.conf` 对 `/api/assignments/.../(submit|draft|...)` 设了 `client_max_body_size 20m`。

上行是"多文件 multipart，原图原样上传"。一名学生 5 张手机照片 × 2 MB = 10 MB，**200 人同时交 = 2 GB 上行**——虽然 6 Mbps 通常只约束出网，但运营商侧上行与 TCP 重传会显著拖慢提交体感。

【R2 引用】

- 考试作答 40 题：`8,331 B` JSON → 浏览器原生 `CompressionStream('gzip')` → **826 B（−90.1%）**，端侧编码 1.4 ms，服务端解码 0.069 ms，零额外库。
- 照片 `NET-WEAK`（5 Mbps 上行）`c=50`：原图 189 KB Wall **15,896 ms** → 优化后 32 KB Wall **2,833 ms（5.6× 快）**。

### D-7 LSC 实验代码挂在生产热路径上

【实测】`classroom_app/routers/homework_parts/submissions.py:229`：

```python
return build_submissions_lsc_response(request, payload)
```

而 `classroom_app/services/lsc_transport_service.py:1120 build_submissions_lsc_response()`：

- **不受** `LANSHARE_LSC_EXPERIMENT_ENABLED` 保护（该开关只控制 `lsc_experiment` 路由，见 `app.py:898`）；
- **每次调用**都 `json.dumps({"stats":..., "sub": submissions})` 全量序列化再算 blake2b ETag（`:1130–1136`）——在单 worker 上纯增开销；
- `preferred_lsc2_codec()`（`:1111`）默认 `deflate-dict`，正是 R2 判定应 `DROP` 的共享字典编码。

目前前端只有 `templates/lsc_bench.html` 加载 `lsc_transport.js`，所以线上不会真的走 LSC2 分支；但这段代码是**休眠在热路径上的、与自身实验结论相反的实现**。

### D-8 缓存与条件请求只覆盖一个接口

【实测】全站仅 `build_submissions_lsc_response` 内有 ETag/304 逻辑。其余热接口（学习材料、待办、通知、课程列表）没有条件请求，靠 `apply_deployment_cache_headers` 兜底。

### D-9 存储无生命周期

【实测】`global_file_write_path()`（`classroom_app/services/file_service.py:50`）是内容寻址存储，**天然去重**（同文件只存一份），这点做得对。但：

- 学校作业附件要求保留原件（证据），缩略图/预览可重建；
- 讨论室、群聊、私信、社媒四套消息表各自增长；
- 没有任何清理/归档脚本。

---

## 3. 总体策略

### 3.1 一句话

**先把"同一秒 60 MB"的首屏压下来，再把"反复拉取"变成"推一次"，最后才谈单响应再压几 KB。**

### 3.2 优先级矩阵

| 顺序 | 工作包 | 主要收益 | 风险 | 工作量 |
|---:|---|---|---|---|
| 1 | WP-01 静态每文件哈希 | 发版后全班重下 43.5× → 1× | 中（构建设计） | 3–5 天 |
| 2 | WP-02 边缘层 HTTP/2 + 预压缩 + CDN | 首屏资源并发化；静态流量可外移 | 低 | 1–2 天（不含 CDN） |
| 3 | WP-03 LSC 收尾 | 去掉热路径纯开销 | 低 | 0.5 天 |
| 4 | WP-06 图片管线 WebP + 尺寸 | 截图 161 KB → 6.6 KB；照片 −60% | 中（视觉验收） | 2–3 天 |
| 5 | WP-04 预编码缓存 + Singleflight | 200 并发收敛为 1 次编码 | 中（正确性） | 4–6 天 |
| 6 | WP-05 条件请求 + 廉价 ETag | 轮询场景 −77%（304） | 低 | 2 天 |
| 7 | WP-08 轮询收敛 | 实时类下行 −50%~90% | 中（实时正确性） | 3–5 天 |
| 8 | WP-07 上行压缩 + 端侧缩放 | 考试体 −90%；照片上传 5.6× | 中（兼容性） | 3–4 天 |
| 9 | WP-09 群聊接口瘦身 | 每页少 30–50% | 低 | 1–2 天 |
| 10 | WP-10 存储治理 | 控制 70 GB 不爆 | 低 | 2–3 天 |
| 11 | WP-11 观测与基准 | 让上面每一条可被证明 | 低 | 2 天 |

> 编号顺序与执行顺序不同：WP-11 应**最先做**（否则没有基线），WP-03 紧随（零风险）。

### 3.3 不要做的事（与 R2 结论一致）

- ❌ 共享压缩字典（`CodecID=2` + `inflateRawWithDict`）：未见集仅多省 **3.7%**，冷启动 1.85 KB 需 64 次回本，维护一套自研 RFC 1951 解码器。
- ❌ HTML 二进制槽位：公平对比只省 20%（991 B → 793 B），冷启动 13.97 KB 需 71 次整页访问回本，且单讲局部更新时 P0 JSON Patch（117 B）**反超**（230 B）。
- ❌ LSC2 状态二进制帧：比 P0 字段级 JSON Patch **慢 16.9%**（95% CI [+14.84, +18.24]）。
- ❌ LSC2 考试上行：比浏览器原生 gzip **慢 8.3%**，只多省 325 B。
- ❌ 动态自适应引擎 ATE：45 分钟整课只省 **0.92%**。
- ❌ 单体资源包 PACK2：发版时整包失效，负收益。
- ❌ 对代码/公式截图使用有损编码（OCR 实证劣化）。
- ❌ 对相机照片使用无损 WebP（体积膨胀 **302.4%**）。

---

## 4. 工作包

---

### WP-01 静态资源改为每文件内容哈希

**目标**：任意单个源文件变化，只让**它自己及其直接依赖者**的 URL 变化，而不是全站 603 个。

**现状证据**
- `tools/build_static_assets.mjs:108–118` 计算全局 `revision`；`:123` 拼成单一目录前缀。
- `classroom_app/frontend_assets.py:139 asset_url()` 通过 `graph["entries"][relative_path]` 解析 URL —— **数据结构已经是"每文件查表"**，改造成本比想象低。

**改动文件（唯一所有者）**
- `tools/build_static_assets.mjs`
- `classroom_app/frontend_assets.py`（仅当 manifest schema 变化时需要）
- `tests/`（新增构建测试）

**实现要点**

1. **拓扑排序 + 依赖并入哈希**

   ```
   sourceHash[f] = sha256(f 的源内容)
   finalHash[f]  = sha256(sourceHash[f] + "\0" + 排序后的 {依赖路径, finalHash[依赖]} 列表)
   ```

   依赖 = `moduleImports[f]`（JS 的 `import` / `export ... from` / 动态 `import()`）+ CSS 的 `@import` 与 `url()`。

   对**强连通分量（SCC）**：把一个环内的所有文件合成一个哈希（用全部成员 `sourceHash` 排序拼接）。ESM 环极少，但必须处理，否则死循环。

2. **把"文件位置"和"内容"解耦**

   当前所有文件在同一目录下，CSS 里的 `url(../fonts/xxx.woff2)` 靠相对路径能解析。改成每文件独立目录后会断链。必须：

   - 解析 CSS 内所有 `url(...)` 与 `@import`，按源相对路径解析出目标文件，替换为**绝对路径** `/static/assets/<finalHash[target]>/<targetRelPath>`；
   - JS 的 import 说明符本来就被重写（`:130` 附近已有逻辑），改成用 `finalHash`；
   - 找不到目标的 `url()`（外链、data URI）原样保留。

3. **产出布局**

   ```
   static/assets/<finalHash>/<relativePath>
   static/assets/manifest.json     （稳定路径，内容含 entries 映射）
   ```

   `entries[relativePath] = "assets/<finalHash>/<relativePath>"`，与现有 `asset_url()` 完全兼容。

4. **旧图谱保留与裁剪**

   nginx 注释写明"旧图谱需对考试与编辑器保持可用"。改为每文件目录后，旧目录会自然留存。新增 `tools/prune_static_assets.mjs --keep N`（保留最近 N 次构建引用到的哈希目录），默认 `N=3`，**只删除 manifest 历史清单中记录的旧 revision 下的目录**，绝不按时间/目录名批删。

5. **模板硬编码审计（必做）**

   grep `templates/` 下是否直接写死 `/static/assets/<hex>/`。若有，改为 `asset_url()`。

**测试**

- 新增 `tests/test_static_asset_graph.py`（与现有 16 项同族）：
  - 单文件改动后，只有该文件与直接依赖者的 `entries` 变化（用两份 manifest diff 断言）；
  - 环状 import 不死循环且哈希稳定；
  - CSS `url()` 重写后文件存在；
  - 两次构建产物字节级一致（幂等）。

**验收**

```powershell
npm run build:assets
npm run check:lq-size
python tools/test_backend.py --tests tests.test_static_asset_graph
```

再手动：改一个 `static/js/**` 的空格，重新构建，`diff static/assets/manifest.json` 只应看到 1–3 个 entry 变化。

**回滚**：保留原 `build_static_assets.mjs` 于 `tools/legacy/`，manifest `schema` 升到 2，读取端同时兼容 1/2。

**预期收益**：发版后全班重下量从 43.5× 降到 1×；200 人规模的单次发版浪费从约 57 MiB 降到接近 0。

---

### WP-02 边缘层：HTTP/2、预压缩、静态分流

**目标**：让首屏 30+ 资源真正并发；让静态字节尽可能不占用那 6 Mbps。

**现状证据**：见 D-2。

**改动文件（唯一所有者）**
- `nginx.conf`
- `Dockerfile` / `docker-compose.yml`（仅静态分流与可选 brotli 镜像）
- `docs/`（配置说明）

**实现要点**

1. **HTTP/2（1 行，最高性价比）**

   ```nginx
   listen 443 ssl;
   http2 on;            # nginx ≥1.25.1 的写法
   ```

   注意：开启后 `proxy_http_version 1.1` 到上游保持不变（后端仍是 H1.1，这是对的）。

2. **静态分流到对象存储/CDN（收益最大，需要用户决策）**

   这是唯一能真正把"60 MB 首屏"从 6 Mbps 出网上挪走的办法。R2 报告自己给出的结论也是"必须依靠每文件哈希长效缓存、课前预热或 CDN 静态分流解决"。

   最小改造：

   - 构建时读 `ASSET_PUBLIC_BASE`（默认空 = 同源）。非空时 `entries` 输出 `<BASE>/assets/<hash>/<rel>`。
   - 上传脚本 `tools/publish_assets.mjs` 把每次构建的哈希目录推到 COS/OSS，设置 `Cache-Control: public,max-age=31536000,immutable`。
   - 需要用户提供：存储桶、域名、CORS（字体需要 `Access-Control-Allow-Origin`）。

   **若用户暂不做 CDN**，则退化为"课前预热"：登录后空闲时 `<link rel="prefetch">` 预取本班首屏资源清单（清单由 WP-11 产出）。

3. **Brotli（可选，判据明确）**

   只有在能拿到**预编译 `ngx_brotli` 的 nginx 镜像**时才做。自己编译模块会让每次基础镜像升级都变风险点。

   收益边界：【R2 引用】`.br` 比 `.gz` 再省 **11–13%**（`classroom_workspace.css` 8,638 B → 7,550 B）。在 6 Mbps 下，若首屏静态 256 KB → 226 KB，**只值约 1 秒的排空时间**（200 人）。**优先级低于 WP-01 与 CDN**。

   **实现方式（若做）**：换成自建镜像，`brotli on; brotli_static on; brotli_comp_level 11;` 并只对 `text/` 与 `application/javascript` 生效。

4. **动态 gzip 前移到 nginx（可选）**

   当前 `StreamingAwareGZipMiddleware` 在唯一 Python worker 里压。移到 nginx 可释放 GIL，但会改变 `Vary`/`ETag` 行为，且 `/api/ai/chat` 流式必须排除。

   判定条件：只有在 WP-11 的观测显示"gzip 编码 CPU 占请求时间的 >5%"时才做，否则收益不值风险。

5. **`limit_conn` / `limit_rate` 复核**

   已有 `material_bundle_downloads` 限流。新增：对静态资源**不要**加限速（会拖慢首屏），对**大文件下载**（作业附件、签名包）保持或加强限速，避免单个大文件吃满 6 Mbps。

**测试**

- `curl -I --http2 https://<host>/static/assets/...` 返回 `HTTP/2 200`。
- `nginx -t` 通过。
- 静态资源响应头同时具备 `Cache-Control: public, max-age=31536000, immutable` 与 `Vary: Accept-Encoding`。

**验收**

```powershell
docker compose exec nginx nginx -t
curl.exe -sI --http2 https://guardianangel.net.cn/static/assets/<hash>/css/app.css
```

期望：`HTTP/2 200`、`content-encoding: gzip`、`cache-control: public, max-age=31536000, immutable`。

**回滚**：nginx 配置变更前备份，回滚即恢复文件 + `nginx -s reload`。

---

### WP-03 LSC 实验代码收尾

**目标**：把与自身实验结论相反的、未受开关保护的代码从生产热路径移除。

**现状证据**：见 D-7。

**改动文件（唯一所有者）**
- `classroom_app/routers/homework_parts/submissions.py`
- `classroom_app/services/lsc_transport_service.py`
- `tests/test_lsc_transport.py`

**实现要点（三选一，按顺序推荐）**

1. **（推荐）整段回退这条接线**：`submissions.py` 恢复为直接 `return payload`。LSC 组件保留在 `lsc_experiment` 路由中仅供实验，由 `LANSHARE_LSC_EXPERIMENT_ENABLED` 控制。
2. **保留但收紧**：
   - `build_submissions_lsc_response` 首行判断 `os.getenv("LANSHARE_LSC_SUBMISSIONS", "").lower() in {"1","true"}`，否则 `return payload`；
   - ETag 计算移到"协商成功"之后，或改用廉价版本 token（见 WP-05）；
   - `preferred_lsc2_codec()` 默认改为 `CODEC_DEFLATE`（无字典）。
3. 若坚持保留 LSC2，必须先按 WP-04 做完预编码缓存，否则 200 并发下纯 Python 编码是负收益（【R2 引用】无缓存时 LSC2 比 P0 gzip 慢 1.86×）。

**测试**

```powershell
python -m unittest tests.test_lsc_transport -v
```

期望：6 项全过（当前基线即 6/6 OK，14.088 s）。

**验收**

- 生产等价配置下（`LANSHARE_LSC_EXPERIMENT_ENABLED` 未设置）访问教师作业列表，响应为 `application/json`，`Content-Type` 不含 `x-lanshare-lsc`。
- 单元测试证明：请求头不带 `Accept: application/x-lanshare-lsc` 时，`build_submissions_lsc_response` **不执行任何序列化**（可用 monkeypatch 断言 `json.dumps` 未被调用）。

**回滚**：`git revert` 单个提交。

---

### WP-04 版本化预编码缓存 + Singleflight

**目标**：把"200 人同时请求同一份数据 = 200 次查询 + 200 次编码"收敛为 **1 次**。

**现状证据**
- 单 worker + `pool=12`（`docker-compose.yml:86`）。
- 全站无响应级缓存，仅一个接口有 ETag。

**改动文件（唯一所有者）**
- 新增 `classroom_app/services/preencoded_response_cache.py`
- 新增 `tests/test_preencoded_response_cache.py`
- 选定接入的路由（**不要碰 `submissions.py`，那属于 WP-03**）

**实现要点**

1. **缓存对象**

   ```python
   @dataclass(frozen=True)
   class CacheKey:
       route: str
       resource_id: str
       role_scope: str      # "public" | "teacher:<id>" | "student" | "class:<id>"
       data_version: str    # 由调用方提供
       encoding: str        # "gzip" | "identity"
   ```

   缓存的是**已序列化且已压缩的 bytes**，命中即 `Response(content=..., media_type="application/json", headers={"Content-Encoding": encoding, "Vary": "Accept-Encoding", ...})`，零 Python 编码开销。

2. **单飞（Singleflight）**

   同步路由跑在 threadpool，所以用 `threading`：

   ```python
   _inflight: dict[str, threading.Event] = {}
   _lock = threading.Lock()

   def get_or_build(key, builder):
       hit = self.get(key)
       if hit is not None: return hit, "hit"
       with _lock:
           ev = _inflight.get(key.token)
           if ev is None:
               ev = _inflight[key.token] = threading.Event()
               leader = True
           else:
               leader = False
       if not leader:
           ev.wait(timeout=5.0)
           return self.get(key), "waited"
       try:
           value = builder()
           self.put(key, value)
           return value, "built"
       finally:
           with _lock: _inflight.pop(key.token, None)
           ev.set()
   ```

   必须处理：leader 抛异常（等待者超时后自行构建）、容量驱逐（LRU，默认 256 条 / 16 MiB）、空值不缓存。

3. **`data_version` 从哪来（正确性核心）**

   不要用 `max(updated_at)` 之类的隐式推导，**显式版本**：

   - 每条读路径在构建 payload 时已经查过数据；把"该资源最后一次写入"的单调计数写进一张极小的表 `resource_versions(scope TEXT PRIMARY KEY, version INTEGER)`，写路径 `UPDATE ... SET version = version + 1`（同事务）。
   - 读路径 `SELECT version` 一次（索引命中，<0.1 ms）作为 `data_version`。
   - **私有数据一律不走共享缓存**：`role_scope` 必须含用户/班级，且 `Cache-Control: private`。

   > 如果实现成本太高，退而求其次：**只给"全局公共且低频变化"的接口**上缓存（公告、课程目录、材料目录），TTL 30–60 s，不做显式版本。这类接口对 5 秒陈旧不敏感。

4. **首批接入的接口（按收益排序）**

   | 接口 | 为什么 |
   |---|---|
   | 公告/通知列表 | 全班同一份，纯公共 |
   | 学习材料目录 | 全班同一份，变更少 |
   | 课程/班级列表 | 全站同一份 |
   | 待办列表 | 每人一份但**同一规则**，可按 `role_scope` 分桶 |

   **不要**缓存：作业提交列表（每人视角不同）、成绩（敏感）、任何含 `answers_json` 的响应。

5. **必须拒绝的三种请求**：带 `Authorization` 且未在 key 中体现身份、`Range` 请求、`X-LSC-Mode: legacy`。

**测试（照 R2 的 CACHE-01..09 清单裁剪）**

1. 公私拆分：teacher A 的 payload 不会返回给 teacher B；
2. 权限撤销后立即失效（版本 bump 生效）；
3. 容量驱逐后仍正确重建；
4. leader 抛异常时等待者能自行重建；
5. 并发 200 线程只调用 builder 1 次；
6. 版本单调，不会返回旧值；
7. `Content-Encoding` 与 body 一致（不会"声明 gzip 但发原文"）。

**验收**

```powershell
python tools/test_backend.py --tests tests.test_preencoded_response_cache
```

外加本地压测脚本（WP-11 提供）：`c=200` 同一接口，断言 `builder_calls == 1`、P95 下降。

**预期**：【R2 引用】本地 PG16 `pool=12` 下 Wall 223.39 ms → 4.91 ms（45×）。生产不可直接外推，但"200 次变 1 次"是结构性收益。

**回滚**：`PRECOMPRESSED_CACHE_ENABLED=0` 环境变量短路为恒 miss。

---

### WP-05 条件请求与廉价 ETag

**目标**：让"没有变化"的轮询只花 **~200 字节头部**，而不是整个响应体。

**现状证据**：见 D-8。【R2 引用】`S1 ETag/304` 在 45 分钟 200 人下把 298.3 MiB 降到 67.0 MiB（−77.5%）。

**改动文件（唯一所有者）**
- 新增 `classroom_app/services/conditional_response.py`
- 接入：`classroom_app/routers/` 下**非 submissions** 的热路径（待办、通知、材料目录、群聊）
- 新增测试

**实现要点**

1. **通用辅助**

   ```python
   def conditional_json(request: Request, payload, *, version_token: str) -> Response:
       etag = f'W/"{hashlib.blake2b(version_token.encode(), digest_size=12).hexdigest()}"'
       if request.headers.get("if-none-match") == etag:
           return Response(status_code=304,
                           headers={"ETag": etag, "Vary": "Accept-Encoding",
                                    "Cache-Control": "private, no-cache"})
       ...
   ```

2. **`version_token` 必须廉价**。禁止对完整 payload 做 `json.dumps` 再哈希（这正是 D-7 里那段代码的问题）。可用：

   - 该资源显式版本号（WP-04 的 `resource_versions`）；
   - 或 `(row_count, max(id), max(updated_at))` 三元组（一次索引查询）。

3. **304 必须带 `Cache-Control: private, no-cache`**，禁用中介缓存。

4. **`Vary` 必须含 `Accept-Encoding`**，否则 CDN/代理会串编码。

**测试**

- 首次 200 + ETag；带 `If-None-Match` 第二次 304 且 body 为空；
- 数据变更后 ETag 变化；
- 不同用户拿到不同 ETag（私有数据）；
- `json.dumps` 未被调用（monkeypatch 计数）。

**验收**

```powershell
python tools/test_backend.py --tests tests.test_conditional_response
```

本地：同一接口连续请求 10 次，第 2 次起响应体为 0 B。

**预期**：轮询类接口下行 −70%~90%（取决于变化率）。

---

### WP-06 图片管线：WebP、尺寸、无损策略

**目标**：截图类体积降一个数量级且**不损失一个像素**；照片类体积降 60%+。

**现状证据**：见 D-5。

**改动文件（唯一所有者）**
- `classroom_app/services/submission_image_variants.py`
- `classroom_app/services/chat_image_derivatives.py`
- `classroom_app/services/discussion_attachment_service.py`（列已存在，仅需版本/格式字段）
- 相应测试

**实现要点**

1. **按源格式分流，不按内容猜测**

   | 源 | 处理 | 依据 |
   |---|---|---|
   | PNG（多为截图/代码/公式） | `WebP lossless=True, exact=True, method=6` | 【R2 引用】体积为 PNG 的 12.9%–31.0%，OCR ΔCER = 0.00 pp |
   | JPEG（多为照片） | `WebP q=82`，最大边 1280 | 【R2 引用】同分辨率省 63.6%，叠加缩放省 87.2% |
   | RGBA/透明 | 必须 `exact=True` | 【R2 引用】`exact=False` 时 20/20 样本的透明像素隐藏 RGB 被改写 |
   | GIF（动图） | 不转换，直接存 | 动图转 WebP 会丢帧序 |

2. **尺寸调整**

   - `submission_image_variants`：`thumb` 360/q80（保持），`preview` **1600 → 1280** / q82（原来 q86 偏高）。
   - `chat_image_derivatives`：`preview` 1024×720 → **1024×768 / q82 WebP**；`thumbnail` 64 px 保持。

3. **缓存键必须带版本**

   `variant_cache_hash()` 已含 `VARIANT_CACHE_VERSION`，把 `"v1"` → `"v2"`。否则线上已缓存的 JPEG 变体会永久覆盖新逻辑。

4. **协商式回退**

   服务端按 `Accept` 头判断：含 `image/webp` 发 WebP，否则发 JPEG。**不要**无条件假设客户端支持（虽然 2020 年后基本都支持，但代理/老客户端仍存在）。

5. **编码成本控制**

   【R2 引用】AVIF 单张编码 430–660 ms（i7），**严禁**在 2C4G 同步路径或高并发后台批量执行。WebP 无损约 25–40 ms/张，仍应：

   - 复用现有 `run_chat_image_processing()` 的信号量（`CHAT_IMAGE_DERIVATIVE_PROCESS_LIMIT = max(2, min(4, cpu_count))`）；
   - 变体**懒生成**（现有实现已是 lazily built，保持）。

6. **客户端上传前缩放（可选，与 WP-07 合并实施）**

   仅对 `image/jpeg` 且 `file.size > 200 KB` 的文件，在浏览器里缩到最大边 1600、`canvas.toBlob('image/webp', 0.85)`；失败则原图上传。**PNG 一律不动**（截图需要无损，交给服务端）。

**测试**

- 用合成样本（代码截图/终端/照片/RGBA）断言：
  - PNG 源 → WebP 无损解码后 **RGBA8 像素逐一相等**；
  - JPEG 源 → WebP 有损体积 < 原体积；
  - GIF 不被转换；
  - `Accept` 不含 webp 时返回 JPEG。
- 存储断言：`exact=True` 的透明图，透明像素下的 RGB 未被改写。

**验收**

```powershell
python tools/test_backend.py --tests tests.test_image_variants
```

页面验收：打开课堂讨论室，发一张代码截图，Network 面板中图片体积应 < 原图 1/3，且文字清晰可读（放大 200% 对照）。

**回滚**：`IMAGE_VARIANT_FORMAT=jpeg` 开关回退。

---

### WP-07 上行压缩与端侧优化

**目标**：考试/作业的结构化作答压 90%；照片上传在弱网快 3–5 倍。

**现状证据**：见 D-6。

**改动文件（唯一所有者）**
- 新增 `classroom_app/middleware/bounded_gzip_request.py`
- `classroom_app/routers/homework_parts/submissions.py`（**与 WP-03 冲突，必须串行**）
- 考试/作业提交前端 JS
- 测试

**实现要点**

1. **服务端有界解压中间件**

   ```python
   if request.headers.get("content-encoding", "").lower() == "gzip":
       body = await request.body()            # 已受 client_max_body_size 限制
       if len(body) > MAX_COMPRESSED_BODY:    # 2 MiB
           raise HTTPException(413, "请求体过大")
       raw = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(body, MAX_INFLATED)
       if leftover: raise HTTPException(413, "解压后数据过大")
       request._body = raw
   ```

   **必须有解压上限**：炸弹样本 2 MiB 压出 GB 级会直接打死 worker。R2 的 `EX-04` 就是这个用例。

   只对白名单路径生效（`/api/assignments/*/submit`、`/api/assignments/*/draft`、考试提交），不要全站开启。

2. **前端发送**

   ```js
   if ('CompressionStream' in window && bodyBytes.length > 1024) {
       const gz = await new Response(
           new Blob([bodyBytes]).stream().pipeThrough(new CompressionStream('gzip'))
       ).arrayBuffer();
       headers['Content-Encoding'] = 'gzip';
       body = gz;
   }
   ```

   失败时静默回退原 JSON（`Fail-Open`）。

3. **幂等与冲突不能被压缩影响**

   现有的幂等键/409 冲突逻辑必须保持原样。压缩只改变传输层，不改变业务语义。

4. **兼容性边界**

   `CompressionStream` 在 Chrome 80+ / Edge 80+ / Firefox 113+ / Safari 16.4+ 可用。低版本直接走明文 JSON。

**测试**

- 8.3 KB 作答 → 压缩后 < 1 KB，解压后 byte-equal；
- 2 MiB gzip 炸弹 → 413，进程不崩；
- 未压缩请求仍正常工作；
- 幂等重放、409 冲突、解压失败降级（照 R2 的 `EX-01..05`）。

**验收**

```powershell
python tools/test_backend.py --tests tests.test_bounded_gzip_request
```

浏览器：提交一次考试，Network 中该请求 `content-length` 应 < 原 JSON 的 15%，`content-encoding: gzip`。

---

### WP-08 轮询收敛与实时通道

**目标**：把"学生一直开着页面就一直拉"的三条轮询，合并成一条已有 WebSocket 上的事件推送。

**现状证据**：见 D-3。已有 `/ws/{class_offering_id}`（`classroom_app/routers/files.py:1660`）与 `/ws/social`（`social_ws.py:219`）。

**改动文件（唯一所有者）**
- `classroom_app/routers/files.py`（WS manager 与广播）
- `classroom_app/routers/social_ws.py`（私信事件）
- `static/js/chat.js`、`static/js/classroom_private_messages.js`、`static/js/attendance_dashboard_entry.js`
- 测试

**实现要点**

1. **方案 A（推荐，改动小）：把三条轮询换成"事件驱动 + 长兜底"**

   | 通道 | 现在 | 改后 |
   |---|---|---|
   | 私信 | 12 s 轮询 | WS 推 `pm_delta`；兜底轮询 60 s |
   | 考勤提醒 | 60 s 轮询 | WS 推 `attendance_changed`；兜底 120 s |
   | 讨论室心情 | ~8 s 轮询 | 跟随 `chat` 事件后被动刷新（现有 `scheduleDiscussionMoodRefresh` 已经是事件后触发，必要时放宽到 30 s） |

2. **方案 B（收益更大，风险更高）：状态字段级 Patch**

   对"课堂互动/投票/在线名单"这类**高频小变更**，广播 `{type:"patch", path:["poll",12,"count"], value:37}`，客户端就地应用；变更过大（>快照 75%）时退回整帧。

   这对应 R2 的 `S7`。**前提**：客户端必须有"收到 patch 后校验版本号，不匹配则整量重拉"的安全阀（R2 的 `ST-04/05/06`）。

3. **必须做的束流与背压**

   - `user_list`（在线名单）当前可能频繁全量广播。加**节流 1 次/秒**，且只发差分（进/出）。
   - 广播时**只序列化一次**，把同一个字符串发给所有 socket（需确认 `manager` 当前实现）。
   - 单连接发送队列有界，积压超阈值直接断开（避免慢客户端拖垮事件循环）。

4. **客户端可见性门控**（部分已做）

   `document.hidden` 时停轮询；`visibilitychange` 回来时立即补一次。

**测试**

- 服务端：200 个 mock socket，广播一次只序列化 1 次（计数器断言）；
- 客户端：mock WS 丢帧 → 仍需能通过版本校验重同步；
- 回归：私信/考勤/心情在 WS 断开时自动回到兜底轮询，不出现"永久不更新"。

**验收**

- `npm run test:lq`、`python tools/test_backend.py --tests tests.test_ws_*`
- 手工：本地起服务，两个标签页，A 发消息 B 即时收到；断网 5 s 后恢复，B 能补齐。

**预期**：实时类下行 −50%~90%（取决于当前轮询真实频率，须先用 WP-11 测出基线）。

**回滚**：每个通道独立开关 `WS_PM_PUSH=0` / `WS_ATTENDANCE_PUSH=0`。

---

### WP-09 群聊接口瘦身

**目标**：一页群聊少传 30%–50%。

**现状证据**：见 D-4。

**改动文件（唯一所有者）**
- `classroom_app/services/collaboration_service.py`（`list_group_chat`）
- `classroom_app/routers/collaboration.py`

**实现要点**

1. **去掉 `SELECT *`**：显式列出 10 个字段，**不要**在列表里返回 `attachments_json` 的完整原文。
2. **附件元数据只返回客户端渲染需要的**：`id, kind, mime_type, width, height, thumb_url` —— **不要**在这里带原始下载 URL 和 preview URL（点击时再取）。
3. **回复引用只带片段**：`reply_to_id + 前 80 字 + 发送者名`，不要嵌套整条消息。
4. **加 ETag**：以 `(max(id), count)` 构造，无新消息直接 304。
5. **长轮询（可选）**：`?wait=25` 时挂起最多 25 s，有新消息立即返回。比纯 304 更省 RTT。
6. **`MAX_GROUP_CHAT_FETCH = 80` 是否合理**：首次进入 80 条 × 每条 ~200 B ≈ 16 KB。可接受。但**历史消息里的附件应只出缩略图**。

**测试**

- 同样 80 条消息，改造前后 JSON 体积对比（断言 < 70%）；
- 附件点击时仍能拿到下载 URL（回归）；
- 304 行为正确。

**验收**

```powershell
python tools/test_backend.py --tests tests.test_group_chat_payload
```

---

### WP-10 存储治理

**目标**：让 70 GB 在 3 个学期内不爆，且出事时能查到是谁占的。

**现状证据**：见 D-9。

**改动文件（唯一所有者）**
- 新增 `tools/storage_report.py`
- 新增 `tools/prune_orphan_files.py`（**默认 dry-run**）
- 新增 `docs/storage-lifecycle.md`

**实现要点**

1. **盘点脚本**（只读）

   ```powershell
   python tools/storage_report.py --data-dir /lanshare/data --json
   ```

   输出：按目录（submissions / chat / materials / agent_tasks）的体积、文件数、Top 20 大文件、按学期分布、孤立文件（内容寻址库里无任何 DB 引用的哈希）。

2. **可安全删除的只有两类**

   | 类别 | 可否删 | 条件 |
   |---|---|---|
   | 缩略图/预览变体 | ✅ | 可由原件重建；`variant_cache_hash` 可逆推 |
   | 无引用的内容寻址文件 | ✅ | 全库扫描确认无 DB 引用，且**不在最近 7 天**（防写入竞态） |
   | 作业原件 | ❌ | 教学证据，必须保留 |
   | 聊天原图 | ⚠️ | 需用户决定；默认保留 |

   **禁止**按目录名/年龄/`synthetic` 标记批删（见 `AGENTS.md`）。

3. **增长控制**

   - 上传前客户端缩放（WP-06 第 6 条）直接把原始附件体积砍 3–5 倍；
   - 每班每学期附件配额（软告警 + 硬上限），在作业提交页显示剩余额度；
   - 学期结束时生成"归档包"（导出为 zip + 清单），用户确认后可清理原图——**这是用户决策，不是自动行为**。

4. **磁盘水位**

   `tools/storage_report.py` 输出 `disk_used_pct`。接入现有健康检查 `/api/internal/health`，>80% 时在管理端显示告警（复用现有通知机制，不要新建一套）。

**验收**

```powershell
python tools/storage_report.py --data-dir <temp> --json
python tools/prune_orphan_files.py --data-dir <blobs> --referenced-json <hashes.json> --dry-run
```

在 `TemporaryDirectory` 里造 3 个文件 + 1 个孤文件，断言 dry-run 只报告不删除。

---

### WP-11 观测与回归基准

**目标**：让上面每一条都能被"证明有效"，而不是"感觉快了"。

**改动文件（唯一所有者）**
- 新增 `tools/perf/measure_page.mjs`（Playwright + CDP）
- 新增 `tools/perf/nginx_bytes_report.py`（解析 access log）
- 新增 `docs/perf-baseline.md`（基线快照）

**实现要点**

1. **页面级字节测量**

   ```powershell
   node tools/perf/measure_page.mjs --url http://127.0.0.1:8000/classrooms/1 --out runs/<date>.json
   ```

   用 CDP `Network.loadingFinished.encodedDataLength` 统计：总字节、按资源类型拆分、首屏关键路径字节、冷/热两次。

   **这对应 R2 的仪器校准思路**：必须用 `encodedDataLength`（含头）而不是 `res.on('data')`（漏头，R2 的 `AUD-01/10` 就是踩了这个坑）。

2. **生产日志统计**

   nginx 已有 `lq_timing` 格式，含 `$body_bytes_sent` 与 `$request_time`。写一个解析器：

   ```powershell
   python tools/perf/nginx_bytes_report.py --access-log access.log --since 2026-12-11
   ```

   输出：Top 20 接口按总字节、按 p95 时间、按"相同 URI 重复次数"（暴露轮询）。

   **这是唯一能确定"真实基线到底是多少"的手段**——R2 的 90.2% 是相对一个假设的 5 秒全量轮询，真实产品未必如此。

3. **并发压测**

   本地合成环境（sqlite 或隔离 PG）+ `wrk` / `k6` / 自定义 Node 脚本，`c=1/50/100/200`，记录 Wall / P95 / CPU。

   **禁止**对着生产压测。

4. **基线快照与门禁**

   把首次测量结果写入 `docs/perf-baseline.md`，之后每个 WP 合并前对比同一指标，**下降超过阈值才算通过**。

**验收**

```powershell
node tools/perf/measure_page.mjs --help
python tools/perf/nginx_bytes_report.py --help
```

两者在空输入下应给出清晰用法而不是栈回溯。

---

## 5. 分工与并行

### 5.1 文件所有权表（避免冲突）

| 工作包 | 独占文件 |
|---|---|
| WP-01 | `tools/build_static_assets.mjs`、`classroom_app/frontend_assets.py`、`tests/test_static_asset_graph.py` |
| WP-02 | `nginx.conf`、`Dockerfile*`、`docker-compose.yml`、`tools/publish_assets.mjs` |
| WP-03 | `classroom_app/routers/homework_parts/submissions.py`、`classroom_app/services/lsc_transport_service.py` |
| WP-04 | `classroom_app/services/preencoded_response_cache.py`（新）、`tests/test_preencoded_response_cache.py`（新） |
| WP-05 | `classroom_app/services/conditional_response.py`（新）、非 submissions 的少数路由 |
| WP-06 | `submission_image_variants.py`、`chat_image_derivatives.py`、`discussion_attachment_service.py` |
| WP-07 | `classroom_app/middleware/bounded_gzip_request.py`（新）、考试前端 JS、`submissions.py`（**须在 WP-03 之后**） |
| WP-08 | `classroom_app/routers/files.py`、`social_ws.py`、`chat.js`、`classroom_private_messages.js`、`attendance_dashboard_entry.js` |
| WP-09 | `classroom_app/services/collaboration_service.py`、`routers/collaboration.py` |
| WP-10 | `tools/storage_report.py`、`tools/prune_orphan_files.py`（新） |
| WP-11 | `tools/perf/*`（新） |

### 5.2 三个并行批次

**批次 1（3 个代理并行，互不重叠）**
- Agent A：WP-11（观测）——**必须先有它，后面所有改动才有基线**
- Agent B：WP-03（LSC 收尾）+ WP-10（存储治理，只读脚本）
- Agent C：WP-01（静态哈希）

**批次 2（批次 1 完成后）**
- Agent A：WP-02（边缘层）
- Agent B：WP-06（图片管线）
- Agent C：WP-09（群聊瘦身）

**批次 3（WP-03 完成后）**
- Agent A：WP-04（预编码缓存）
- Agent B：WP-05（条件请求）
- Agent C：WP-07（上行压缩）
- Agent D：WP-08（轮询收敛）——依赖 WP-11 的轮询统计

### 5.3 每个 PR 的必备内容

1. 改了哪些文件、为什么；
2. 验收命令的**完整输出**（不是"通过"两个字）；
3. 基线 vs 改后 的对比数字（用 WP-11 的工具）；
4. 回滚方式；
5. 若涉及前端视觉，附 `npm run design:lint` 与 `npm run inventory:lq-modules` 输出。

---

## 6. 总验收清单

### 6.1 自动化

```powershell
python tools/test_backend.py
```

```powershell
npm run build:assets
```

```powershell
npm run typecheck
```

```powershell
npm run test:lq
```

涉及前端视觉时追加：

```powershell
npm run design:lint
```

```powershell
npm run inventory:lq-modules
```

### 6.2 手工验收（本地合成环境，禁止生产数据）

| # | 场景 | 通过标准 |
|---|---|---|
| 1 | 冷启动课堂页 | 关键路径字节 < 基线 60% |
| 2 | 改一个 JS 文件重新构建 | 叶子模块 → 仅 1 个 entry 变化；核心模块变化数 ≈ 其传递导入方数量（实测 `js/lq/layer.js` 为 233/603）。**任何情况下都不应再是 603** |
| 3 | 全班同时打开（本地 200 并发） | P95 < 基线 50%，无 5xx |
| 4 | 发代码截图到讨论室 | 图片字节 < 原图 1/3，文字无模糊 |
| 5 | 发手机照片 | 上传耗时 < 基线 50% |
| 6 | 提交 40 题考试 | 请求体 < 原 JSON 15%，落库正确 |
| 7 | 群聊翻页 | 单页 JSON < 基线 70% |
| 8 | 断网 10 s 后恢复 | 消息自动补齐，无重复无丢失 |
| 9 | 权限撤销后立即刷新 | 看不到旧数据 |
| 10 | 存储盘点脚本 | 能列出 Top 20 与孤立文件，dry-run 不删任何东西 |

### 6.3 上线前必须补的三项（来自 R2 与本文）

1. **真实 Linux 2C4G 预发布机**：内核 `tc` 限速 + 真实 Nginx HTTPS/HTTP2 + 生产同构 PG，200 并发全栈压测。当前所有本机数据源自 Win11 双核亲和 + 用户态令牌桶，**不可当作容量结论**。
2. **真机兼容**：iOS Safari、Firefox、低端 Android 验 `CompressionStream`、WebP 解码、WS 重连。
3. **生产日志复核**：用 `tools/perf/nginx_bytes_report.py` 拿真实基线，再决定 WP-04 / WP-08 的投入。

---

## 7. 明确不做（并说明理由）

| 方案 | 不做的理由 |
|---|---|
| 共享压缩字典 / `inflateRawWithDict` | 未见集仅省 3.7%；冷启动 1.85 KB 需 64 次回本；维护自研 RFC 1951 解码器 |
| HTML 二进制槽位 | 公平对比只省 20%；冷启动需 71 次整页回本；局部更新反而更大 |
| LSC2 状态二进制帧 | 比 P0 字段 Patch 慢 16.9%（CI 显著） |
| LSC2 考试上行 | 比原生 gzip 慢 8.3%，只多省 325 B |
| ATE 动态自适应 | 整课只省 0.92% |
| 单体资源包 PACK2 | 发版整包失效，负收益 |
| 服务端 AVIF 转码 | 单张 430–660 ms，2C4G 不可承受 |
| 有损编码代码截图 | OCR 实证劣化 +3.6~+9.1 pp |
| 无损 WebP 压照片 | 实测膨胀 302.4% |

---

## 8. 风险登记

| 风险 | 影响 | 缓解 |
|---|---|---|
| WP-01 构建改造破坏 CSS/字体引用 | 全站样式错乱 | 先实现 `url()` 重写 + 构建测试；灰度一版 |
| WP-04 缓存权限串扰 | 数据泄露（最高危） | key 必须含 `role_scope`；私有数据不进共享缓存；按 R2 CACHE-01..09 写测试 |
| WP-04 陈旧数据 | 教师看不到新提交 | 显式版本 + 写路径同事务 bump；或只用于低频公共接口 |
| WP-06 WebP 兼容性 | 老设备图片不显示 | `Accept` 协商 + JPEG 回退 |
| WP-07 解压炸弹 | worker 被打死 | 硬上限：压缩体 2 MiB、解压后 1 MiB；413 拦截 |
| WP-08 WS 丢帧 | 状态错乱 | `(epoch, version)` 校验 + 不匹配整量重拉 |
| WP-02 HTTP/2 与旧客户端 | 极少见 | nginx 自动 ALPN 协商，H1 仍在 |
| CDN 备案/证书 | 无法上线 | 作为可选项，不阻塞其他 WP |

---

## 附录 A 关键文件索引

| 文件 | 作用 |
|---|---|
| `tools/build_static_assets.mjs` | 静态图谱构建、全局 revision、import 重写 |
| `classroom_app/frontend_assets.py` | `asset_url()`，按 manifest entries 解析 |
| `classroom_app/app.py:160-213` | `CacheControlStaticFiles`（`.br`/`.gz` 协商）、`StreamingAwareGZipMiddleware` |
| `nginx.conf` | 443 无 http2；静态 location 与 `gzip_static` |
| `classroom_app/config.py:154/158/235/237/242` | workers、gzip level、上传上限 |
| `docker-compose.yml:86` | `POSTGRES_POOL_MAX=12` |
| `classroom_app/routers/files.py:1660` | 课堂 WebSocket |
| `classroom_app/routers/social_ws.py:219` | `/ws/social` |
| `classroom_app/services/collaboration_service.py:2410` | `list_group_chat` |
| `classroom_app/services/submission_image_variants.py` | 作业图片变体（JPEG） |
| `classroom_app/services/chat_image_derivatives.py` | 聊天图片变体（JPEG） |
| `classroom_app/services/lsc_transport_service.py:1120` | LSC 响应构造（热路径） |
| `classroom_app/routers/homework_parts/submissions.py:229` | LSC 接线点 |
| `static/js/chat.js:218/2484` | 讨论室 WS 与发送 |
| `static/js/classroom_private_messages.js:15` | 私信轮询间隔 |

## 附录 B 命令速查

```powershell
python tools/test_backend.py
```

```powershell
python -m unittest tests.test_lsc_transport -v
```

```powershell
npm run build:assets
```

```powershell
npm run check:lq-size
```

```powershell
npm run design:lint
```

```powershell
npm run inventory:lq-modules
```

```powershell
node tools/perf/measure_page.mjs --url http://127.0.0.1:8000/classrooms/1
```

```powershell
python tools/perf/nginx_bytes_report.py --access-log access.log
```

```powershell
python tools/storage_report.py --data-dir <path> --json
```
