# ClassEcho 1.33.0 · 本课依据与受控问答

2026-12-23 · [第 4 步](classecho-assistant-next-six-releases-2026-12-22.md#s4) · [逐项验收表](classecho-assistant-acceptance-2026-12-22.csv)

**交付范围**　Windows x64 机房版、教师版、可选本机组件及 1.4.0 扩展，本地平台代码和前端构建。已用合成班级、隔离库、受控回包及本机识别器验证。没有访问业务库、向真实供应商发问、上线或推送。签收范围限于下文有实测证据的路径。真实语音、物理首声与停声、完整机房混合负载、实课效果和费用对账均未签收。

## 教师怎么用

1. 在课声进入本课，打开实时助教。公共机先隐藏内容。确认屏幕仅本人可见后，再点「仅本人查看」。未开实录也可输入问题和计时。演练只用示例。临时课不读取普通课的材料或开放本课模型。
2. 将题干「标作问题」，或在获准的实录中打开「引用本课字幕」。按住发令时就划定时间范围。说「刚才那题」「别给答案」「换个例子」「再来一个」。字幕未齐时可点上一题、补一句或取消。数字、否定和条件以核对过的原话为准。
3. 普通浏览器和内置浏览器从本节「实时助教」展开「查本课原文」。输入至少两个字。结果先列课件名、页码或段号、原句。点「引用到本课」在本机复核，未安装连接组件仍可在网页读原文。有支持的课件网页时，内置浏览器的网页助手还可单独引用当前可见节选。
4. 在桌面点「核对课件」对照查看题干与课件。核对问题和发送范围，去掉姓名、学号、答案和无关内容。要原话可选「只摘课件原句」。点击「发送给 AI」才发起本次咨询。看图另行确认。任何时候可点「改看原文」或「停止」。网络未回执时先查状态，重新发送会产生新请求。
5. 答案卡先给一句话。点下方依据查看原句，区分课件、待复核字幕、教师标记和 AI 建议。引用已失效时重新定位。AI 不能自行抽人、替学生作答、发布、改分、朗读或触发工具。下一步仍由教师选。

**界面状态**　沿用原课堂侧栏、讲台条和 LQ 控件。默认折叠资料搜索及次要说明，图标按钮保留键盘焦点、可访问名称与提示。等待时锁定重复查询，空结果可换关键词。课堂页面没有连接时保留原互动。公共机收到网页引用只提示待核对。勾选私密查看时先呈现原文，权限返回后在同一卡片补齐咨询按钮。切换任务、屏幕保护失效或退出会清除待展示内容。未打开模型仍可查阅原文。详见[教师指引](../tools/classecho_chromium/recording-quickstart.md)。

## 依据如何传递

| 环节 | 实现和边界 |
| --- | --- |
| 课堂时间线 | `AssistantAudioTap` 复用实录采样和识别队列，优先封存发令前尾段，按录制与段号、修订处理迟到字幕。发令后学生回答、暂停、受保护段、缺口和旧页面不得拼成当前题。题目歧义交给教师选择，证据不够提示仍在转写。 |
| 短期承接 | `AssistantContextLesson` 保留当前题、展示、待确认和有效结果，最近 120 秒、最多 6 轮摘要，同题追问 30 秒。只有有效示例能承接「再来一个」。不继承写操作，改题、换人和撤权会使旧预览失效。 |
| 课件原文 | [检索服务](../classroom_app/services/classecho_lesson_sources.py)先限定本场可见的课次资料，再复用材料索引、分词和排序。核对所有者、文件哈希、提取版本、更新时间和定位，最多扫描 60 条候选、返回 3 段，每段最多 560 字，长文在句末截取。无可靠页码时只标段号。未建索引或被撤回的材料不从全库补齐。 |
| 普通浏览器 | 同源网页用任课账号查询，网页和设备身份分开核验。v2 沿用 `openAssistant` 与一次性凭据，扩展和连接宿主不获取课件正文、录音或设备令牌。核销时服务重新取原文。无扩展、旧客户端或不同账号时只保留可用入口。v1 不承担引用交接。 |
| 内置浏览器 | 复用同一课堂页面与交接语义。额外的课件摘录只取允许页面的当前可见节选，最多 600 字，绑定活动标签、文档和代次，发送前与回包后复查。旧网页分析保留补查和刷新确认。其他浮窗与聊天记录不会自动加入。 |
| 本机资料和投影 | 本机查文件、页码和位置。指定 PDF 页、图片、受支持的 PowerPoint 或正规安装目录下可核实的 WPS 放映窗口。不能确认窗口或 OCR 不可用时可手录。无全桌面截图回退。先本机裁剪和遮挡，再预览。仅显式获准的单张 JPEG，最长边 1280，最多 256 KiB，服务端重编码。弱网先用文字。 |
| 学情与建议 | 服务端重读本场已授权聚合，核对快照版本，仅给已答、答对、答错、未答的总数。未答不计答错。建议由教师本场启用，待办满五分钟且空闲后只提醒一次，至少间隔五分钟。演示、忙碌、计时、录制压力及已知互动中保持静默。未做说话人身份识别，不能承诺识别每次临时插话。 |

## 网关、数据与兼容

以 `/api/classecho/v1` 为前缀。设备端使用 `/runs/{rid}/assistant` 下的 `GET features`、`POST search`、`POST ask`、`GET requests/{key}` 和 `POST requests/{key}/cancel`。网页使用 `POST /companion/surface/search`、`POST /companion/surface/quote`，复用第 3 步的准备、核销和回执。按设备、主持、教学班、课次、epoch、version、停用及考试状态鉴权。只读能力过期会重验，不会轮询模型。

- [咨询服务](../classroom_app/services/classecho_reasoning.py)最多接收三份证据，合计 3000 字。平台材料由后端重取，本地材料需教师逐次核对。模型仅接收本次问题、意图和 E1 至 E3，不带本地路径、全课音频或学生名单。过滤已知敏感格式和指令，无法替代人工脱敏。
- 文本用 `fast_text_response`，单图用 `vision_interactive`。平台设置 P0、课次对应教学班、教师、逻辑调用号与来源，不接收客户端指定供应商。每教师每分钟 6 次，每场 30 次，每场最多 1 个请求在途。预留计入限额。网关拥堵退回原文。预留后释放数据库连接，网关实际发送前、结果交付前再核对。中途停用可阻止尚未外发的请求，已到供应商的请求不能保证撤销收费。
- 使用单次调用，不自动切换付费模型或修复重发。约 1.1 秒给等待提示，模型请求预算 8 秒，服务端等待预算约 9 秒。回包仅接收限定 JSON 字段。提示只允许简短追问，文字来源逐一核对引用代号和共有词，禁止新增数字与执行指令。逐字摘录限当前平台材料内的完整句子。格式不符、版本变化、权限丢失或不可靠就退回原文。共有词校验不能证明语义完全正确，图像和教学建议尤其需要教师判断。
- [增量建表](../classroom_app/db/schema_classecho.py)兼容 SQLite 和 PostgreSQL。`ce_assistant_requests` 以场次、设备、请求号为键，另有场次内请求号唯一、在途局部唯一、预算与到期索引。记录指纹、逻辑调用号、状态和期限，不存问题、图像、回答正文。重复成功请求只回状态，结果不落库。`ce_assistant_quotes` 按凭据摘要记录材料、段序、修订及过期时间，沿用最长 60 秒的交接窗口。定时任务逐表每批最多清 100 条。请求过期至少 24 小时且无有效场次才清，保护同号去重。无须回写成绩、考勤、积分、录音或作答表。
- 第 5 步可在通过校验的来源上进入教师草稿审核。第 6 步可按逻辑调用号、状态和延迟做运维统计。此次不开放自动发布、长期会话或跨课学生画像。

## 本地验收结果

证据根目录为 `.codex-temp/evidence/ce133/`。以下均为本机隔离结果，使用合成账号、课件、样本及模拟上游。一次性数据库和临时进程在测试退出时清理。验收保留日志、输入、截图、构建摘要。`native-quote` 是私有桌面无法确认显示保护时的未通过记录。后续保留原系统保护路径，单独用测试显示环境检查已获准的分支，未修改发版的显示保护判定。

| 用例 | 结果和证据 | 尚需核对 |
| --- | --- | --- |
| AI01 | `intent-final.log`，路由前缀、TCP 重传、Python 循环，各 300 条正常、100 条缺项、100 条歧义，1500 条转写输入符合预期。 | 真人未见语音、走动、口音、中英混说和回声不能由文本成绩代替。 |
| AI02 | 三组正常输入 900/900。另测跨页、异步更正、缺口、无实录和手工选题。`r3-grant.log` 包括保护段、队列和延迟。 | 真实手势和字幕对齐率。 |
| AI03 | `desk-grant/assistant.txt`、`desk-grant/lesson-suggest.png` 与 `backend-final.log` 验证示例承接、过期、切题、原句数字和否定、无效代号、错版和回包格式。 | 教师对陌生课程、真实模型追问的语义和泄题审查。 |
| AI04 | 虚拟十小时的 36000 条非命令转写。另将重复 PCM 输入实际被动采样通路，180 万个 20 ms 块未主动启动。 | 无常听唤醒测试，未完成十小时真实混合干扰。 |
| AI05 | 热意图解析 P95 0.161 ms、P99 0.266 ms。`desk-grant/assistant-call.txt` 的 60 次合成键盘操作，从按下至输入就绪 P95 80.791 ms，最大 95.487 ms。 | **两秒目标未判通过**。缺实体松键、有效文字、可听回复、提交与目标屏显示的端到端数据。 |
| AI06 | 模拟无响应 9.213 秒返回，网关模拟传输 100 次取消 P95 0.02 ms。429、503、排队停用、未知状态、断连与迟到测试见 `backend-final.log`。 | 取消传输不等于停声，实机继续测 100 次交错取消、更正、停止和重播。 |
| AI07 | `vision3.log` 记录裁剪遮挡后 34448 字节的 JPEG 和本机 OCR，覆盖非法遮挡、损坏、超长边、超时、窗口消失和恢复。`native-revoke` 校验用户确认前隐藏、撤销后不恢复。 | WPS、Office、PDF 版本与实际投影、采集卡、共享软件须逐类验证。 |
| AI08 | `pg-mixed.log`，隔离 PostgreSQL 16.14，3 进程 12 次并发，准入 1、同号回查 5、其他冲突 6，无空闲事务滞留，连接归还 12/12。服务端覆盖单次尝试、6/分钟、30/场、重放与拒答。 | 供应商调用、真实费用与取消后账单未核对。 |
| AI09 | 模型关闭仍可手选、计时、看原文和停止。核对演练、考试、隐私重置和本机待办，不启用后台模型咨询。 | 实际讨论、学生抢答和教师提醒时机需随堂观察。 |

### 前三步回归与公共验收

- `backend-final.log` 185 项 ClassEcho 后端、`classroom.log` 136 项课堂业务、`gateway.log` 2 项网关测试通过。`equipment-grant.log`、`adaptive-grant.log` 和 `r3-grant.log` 覆盖话筒选择、重排、掉线、共享采样、低资源降级、慢盘、磁盘满、保护段、意外中断与旧版读取。`desk-grant/evidence.txt` 加速写入并核验 450 × 12 秒 PCM，覆盖禁止明文导出、撤回和失效链接。
- 正式构建 `web-final/surfaces.json` 覆盖 Chromium、Chrome、Edge、Firefox、WebKit 和手机尺寸模拟。检索空态、有结果、交接与原学生作答均使用合成课堂。包含 320 像素窄屏和 200% 缩放。`web-final/axe.json` 自动扫描无已判定违规，色彩对比仍有待人工核对项。`wv2-grant/trial.log` 为真实固定版 WebView2 回归，包括换标签、刷新前确认、回原页、锁屏和换号，上游为模拟响应。
- `native-default.log` 复测普通扩展、本机连接和 WPF 既有交接，13 项回执。`native-revoke/` 另以真实扩展、IPC、回环 API 和私有桌面运行「搜索 → 选择第 4 页 → 核销 → 仅本人查看 → 原文 → 可咨询」。屏幕交互和防捕获能力由隔离夹具提供。刻意延迟设备授权 350 ms，确认权限返回前无咨询入口，关闭私密查看后迟到结果不恢复内容。整个交接没有调用 ask。WebView2 的课堂引用与普通浏览器共用页面，内置连接另有协议和页面模拟覆盖，未做所有宿主与系统组合的真实往返。
- `types.log`、设计检查、模块清单校验通过。`lq.log` 388 项组件测试，`layer.log` 71 项弹层与对话框测试。`audit.json` 全平台扫描 674 个文件、229 个模板、6334 条记录。总状态 pending，登记模板与当前模板相差 1 项（`macros/lq/chat_workspace.html`）。本轮未改共享视觉令牌。全站人工复核、强制色和五人首屏观察未签收。
- `pg-mixed.log` 另测 5 班共 200 名学生，两组各 800 次投影读取。20 次教师并发咨询采用约 600 ms 模拟回包。学生读取 P95 从 365.48 ms 变为 363.63 ms，变化 −0.51%，账目对照不变。详见 `.codex-temp/evidence/ce-lesson-pg/ce-lesson-79g31l8k/result.json`。
- `pg-weak.log` 独立测试原有上下文读取，模拟 120–280 ms 往返、每端上行 512 kbps、总下行 7 Mbps。25 次丢回执，845 次发送，学生 800 次成功读取 P95 688.13 ms，教师 20 次 P95 787.16 ms。与上项为不同试验，不能据此宣布实体 2 核 4 GiB 同时录制、分享、投票、提交的 G06 全部达标。
- `packages-grant.log`、`verify-grant.log`、`release.json` 与 `source-patch.json` 记录双包离线识别、既有语音运行时、向导、快捷方式及逐包 SHA-256 校验。机房包 469 项，教师包 204 项。外部客户端补丁在隔离副本校验正反向共 21 个文件。

### 复测入口

从仓库根目录执行。先将 `$out` 设为本轮独立的空证据目录，先放入已获准的既有 `fixture.pcm`。桌面测试使用隔离桌面和模拟麦克风。普通浏览器扩展回归会临时注册独立的测试宿主，应在专用测试环境串行执行。数据库测试仅使用脚本自建的回环实例。

```powershell
$ce = 'E:/Projects/ClassEcho'
$release = "$ce/release/ClassEcho-1.33.0"
$teacher = "$release/ClassEcho-Teacher-1.33.0-x64.zip"
$station = "$release/ClassEcho-1.33.0-x64.exe"
$env:LANSHARE_ASSISTANT_INSIGHTS_CLIENT = $ce
python -B tools/test_backend.py --pattern 'test_classecho*.py' --report "$out/backend.json"
venv/Scripts/python.exe -B tools/test_backend.py --pattern 'test_classroom*.py' --report "$out/classroom.json"
python -B tools/classecho_lab/assistant_intent.py $ce
python -B tools/classecho_lab/assistant_vision.py $ce
python -B tools/classecho_lab/phase_b_desktop.py $ce "$out/desk" --phase-c --bundle $teacher
python -B tools/classecho_lab/companion/page.py "$out/web"
python -B tools/classecho_lab/browser_tabs.py "$out/wv2" --ce $ce
python -B tools/classecho_lab/companion/run.py $ce "$out/native" --actions
python -B tools/classecho_lab/companion/run.py $ce "$out/quote" --quotes
venv/Scripts/python.exe -B tools/classecho_lab/lesson_postgres.py
venv/Scripts/python.exe -B tools/classecho_lab/assistant_postgres.py
python -B tools/classecho_lab/room_check.py $ce $teacher "$out/room"
python -B tools/classecho_lab/adaptive_capture.py $ce $teacher "$out/adaptive"
python -B tools/classecho_lab/assistant_r3.py $ce --legacy "$ce/release/ClassEcho-1.19.0/ClassEcho-Teacher-1.19.0-x64.zip" --passive-pcm "$out/fixture.pcm"
python -B tools/classecho_lab/verify_recording_packages.py $station $teacher "$out/fixture.pcm" --require-microphone
python -B tools/classecho_chromium/verify.py $station
```

## 分批开放与退回

1. 经授权后按原流程备份、验证恢复、增量建表，再更新平台与配套前端资产。客户端基于 1.32.0 的 [1.33.0 补丁](../tools/classecho_chromium/classecho-reasoning-1.33.0.patch) 已在本机应用，其他构建机先核对基线。沿用 `tools/classecho_chromium/build.py` 和 `build_companion.py`。包目录 `E:/Projects/ClassEcho/release/ClassEcho-1.33.0`，核对同名 `.sha256`。先验证所有新增开关关闭时的普通课堂、临时课堂、录制、原互动和 v1。
2. 保留原 `CLASSECHO_ENABLED`、`CLASSECHO_ASSISTANT`、角色、设备及原有试点授权。明确填写 `CLASSECHO_ASSISTANT_LESSON_OFFERINGS`，仅接受逗号分隔的不重复正整数教学班 ID，不含空格，留空或错误即关闭。若已配置试点分层，还必须满足原 `CLASSECHO_ASSISTANT_PILOT`、`CLASSECHO_ASSISTANT_PROFILES`。仅先开本课材料查阅。网页联动沿用 `CLASSECHO_COMPANION_READ` 和 `CLASSECHO_CLASSROOM_SURFACE`，不要求新开写操作。设备独立查本课原文无需浏览器扩展。
3. `CLASSECHO_ASSISTANT_SUGGEST`、`CLASSECHO_ASSISTANT_REASONING`、`CLASSECHO_ASSISTANT_IMAGE` 均默认关且分别控制。先核对纯本地和手动路径。仅在获得供应商、课堂数据和用量授权并通过相应试点后，按场次逐项开启。若仅开图片，文字咨询仍不开放。每个进程使用相同配置，更新后重启生效并重验能力。
4. 单场问题先由主持停用。全局退回先关提醒与图片，再关文字咨询，最后撤本步班级名单。保留状态查询和回执到未决请求终止，确认原录制与已发布互动未受影响。必要时恢复 1.32.0 客户端和匹配的前端、后端。保留新增表与去重记录，不删原业务数据。已外发请求逐笔核实费用。

### 现场签收条件

- 每种设备组合准备 300 条未见正常指令、100 条缺项、100 条歧义或取消。含远讲、走动、回声、中英混说。逐场景 ≥95%，错误写入 0。对齐手势与字幕，唯一题定位率 ≥95%，数字和否定无误。十小时不同干扰实录要求自激和越权 0。
- 冷启动分列。预热后用同一时基记录松开、首字、有效文字、实际发声、提交和目标屏显示。有效文字与启用的可听回复各 P95 ≤1.8 秒、P99 ≤2 秒，全量两秒命中 ≥95%，提交至展示 P95 ≤2 秒。停止 P95 ≤200 ms，超时有恢复入口。计入失败和降级样本，不能以等待文案计成功。
- 在实物麦克风、无线接收器、投影扩展和复制、采集卡、旧版 Office 与 WPS、低配无独显机、无 OCR 语言包、禁装扩展、代理及离线机上做断连和撤权。逐次核实未批准内容零外发，拒绝、停用、换号、换题和锁屏后无迟到展示或补播。真实模型按逻辑调用号核对费用，分别统计拒绝、成功、取消、未知，确认重放无额外收费。
- 按验收表 G01–G07 复测发布与回退、恢复、5 人首屏、局域网 41 端、断电和混合负载。2 核 4 GiB、7 Mbps 五班交替三轮，各核心业务 P95 增幅 ≤15%，无丢单、越权写入或连接泄漏。G08–G09 留作后续联合验收。
