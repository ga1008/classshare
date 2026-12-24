# ClassEcho 1.34.0 · 课堂检验与课后回访

2026-12-23 · [计划第 5 步](classecho-assistant-next-six-releases-2026-12-22.md#s5) · [Q01–Q09 与通用验收表](classecho-assistant-acceptance-2026-12-22.csv)

**交付边界**　平台、网页、Windows x64 教师版及机房版均在本地实现。新开关默认关闭。验证使用合成课程、自建回环服务、临时数据库、隔离桌面和受控 AI 回包。未登录业务库，未把教学内容发送给供应商，未上传安装包或部署服务。

## 一节课怎么用

| 时机 | 教师操作与可核对结果 |
|---|---|
| 提问 | 课声主持正常课堂，从已有题目、手输、已核对字幕、示例或课件挖空开始。选择「核对口答」，在本机录入匿名要点和逐行参考点。关键词对照只作提示，可以逐点改成已涉及、建议追问、无法判断。多人发言或听不清时不建议结论。第 4 步关闭时由教师标记。 |
| 抽答 | 沿用原轮次、资格池和单目标邀请。语音只提供候选，教师确认后才发起。名单验证、题干中转分别授权。延长等待、跳过、未展示、学生准备好与教师确认口答是不同状态。丢回执查原号。课末只列已经展示或已按口头方式邀请且未确认的项目，跳过者不列入。回访仅显示序号，处理回访不会代为确认口答。 |
| 编题 | 「出题」可先在本机预览，明确点「送到课堂草稿」才上送。后续编辑沿用同一条草稿。AI 出题只取本次教师核定的文本，网页也可粘贴课件节选。先移除身份信息及无关内容。排队、停止生成、改为手编、核对原文和发布相互独立。单选题须核对唯一正确项。 |
| 发布 | 任课教师用同账号进入该班「互动」。无扩展可以从课堂草稿继续，原「新建互动」保留。学生预览列出题目、选项，私屏核对区列出目标班、在籍人数和公开时机，正确项默认折叠。只有「确认发布」才创建活动。出现冲突时对照两个版本，保留本页输入或另存新题。断线先核对发布结果。 |
| 作答 | 学生继续用原互动页，提交期间防重入，可改答，以服务器确认的最近一次选择为准。断线恢复补取快照。默认仅教师看结果。关闭助教、拔掉连接组件或终止模型不会停止活动。教师结束仍走原有互动规则，按原规则处理已有奖励。助教不写成绩、考勤、修为或纪律。 |
| 再测 | 「换个条件再测」复用题目内容，清空正确项后再确认。分别列在籍、有效作答、未答和选项人数，正确率分母为有效作答。无答案或零作答不推断正确率。成员变化时以查询时有效名单统计，两次参与者不保证一致。学情关闭时使用原互动区。 |
| 复习 | 可将待办、未讲问题或建议追问整理成匿名笔记，无录制也可保存。教师单独确认后保存 7 天，可选已讲或丢弃，不会自动上传原始口答、全部待办或录制。课后用普通浏览器登录，在原班点「在本人设备查看」。此项是本人声明，普通浏览器无法证明硬件所有权。内置公共浏览器隐藏跨场正文入口。 |

本机可独立做口答核对和手工预览。临时课堂、无人可答、考试、课次失效或身份不匹配时不代为发布。普通浏览器和机房浏览器使用同一份课堂组件。返回本课只定位课堂，按当前登录权限重新取数。浏览器地址和宿主消息不传题目、答案及学生信息。输入中不重建编辑器，离开页面收起私屏，恢复后核对身份，旧预览需重看。次要操作采用有键盘焦点、提示和可访问名称的图标。窄屏将选项输入与正确项操作分行。

## 服务与数据

1. [服务入口](../classroom_app/routers/classecho.py)与[草稿服务](../classroom_app/services/classecho_quiz.py)使用 /api/classecho/v1。设备提交 runs/{rid}/assistant/drafts 或同前缀的 review-items，可按编号修订和查看 comparison。网页从 classrooms/{offering}/assistant-drafts 进入，复习要点单独走 /review。对 assistant-drafts/{id} 读写或调用 preview、publish、receipt、comparison。网页要求同源、当前登录会话和意图头，设备要求主持凭据、场次代次和版本。复用任课、考试、试点、临时课堂及本场停用检查。私有应答禁止缓存。
2. [增量迁移](../classroom_app/db/schema_classecho.py)新建 ce_assistant_drafts 与 ce_activity_links。创建命令按场次与教师去重，改题须匹配修订。标题最多 80 字、题干 500 字、2–8 项，每项最多 120 字，拒绝空白、重复、越界和多余字段。AI 节选最多 1500 字，复习笔记最多 500 字。学生原查询不读草稿表。
3. [受保护存储](../classroom_app/services/classecho_quiz_store.py)沿用学校服务密钥和现有 Fernet 机制，按用途、教师和草稿隔离正文、答案和结果。缺失或默认弱配置不开放保存。未发布草稿最多 24 小时，结束、接管、撤销主持设备或本场停用时清正文并取消相关任务。主动确认保留的笔记独立过期，已讲及放弃立即清空。过期拒读，后台按批处理。已发布保留最小回执与原活动关联，活动删除时外键移除关联，定时收尾清除残留。恢复备份后应先核对撤权、停用状态和密钥再启用。前端脱敏提醒与格式过滤仍需人工核对。
4. [生成任务](../classroom_app/services/classecho_quiz_jobs.py)与草稿同事务入队。ai_jobs 业务载荷只有草稿号和修订。专用 worker 约每 30 秒声明能力，有效 120 秒，未就绪拒绝新生成。公平领取，上限 2，每教师每分钟最多 4 次，每场最多 15 次。使用 P1、deep_text_reasoning、generation。发送前重查权限和租约，记录已派发，结果不明不自动再次付费。回包必须是单选题结构，引文须逐字命中，这不能证明模型推理正确，须教师复核。结果入账后另领租约应用，教师改题、取消、过期、撤权时不覆盖。应用或作废后清结果正文。
5. 发布按场次、教学班、草稿顺序核对。预览有效 120 秒，绑定网页会话、教师、班级、场次、题目修订、内容、完整名单和本次预览随机值。新预览使上一次失效。普通创建和草稿共用活动创建、六项上限和班级锁。活动、选项、映射和回执同事务。提交后沿用一次创建行为与课堂变更通知。重试只返回原结果。老师打开分布才合并刷新，学生端没有新增统计轮询。学生隐藏结果时，个人作答和结束榜单也不提前透露答案。

## 上线顺序与回退

- 另行授权后按现有发布流程备份、隔离恢复并核对密钥，检查课堂互动原表、试点名单和服务、worker 环境。先上增量表及兼容服务，再发布新网页和可选客户端。普通创建仍可独立工作。
- 保留 CLASSECHO_ENABLED、CLASSECHO_ASSISTANT 和原班级授权。先按班试开 CLASSECHO_QUIZ_DRAFTS，验证手编和回执。按需启用 CLASSECHO_LESSON_REVIEW。原抽答及学情仍由 CLASSECHO_DRAW、CLASSECHO_INSIGHTS 和各自试点级别控制。第 4 步模型白名单不作为手工出题前置。
- 先升级持久任务 worker 并启用 CLASSECHO_QUIZ_GENERATION，核实心跳、模型配置及额度，再开放网页及服务生成。外部模型不得自动发布。公共机保留低内存保护、隐私锁和临时课堂本地功能。
- 回退先关闭服务端生成和新建发布，核对已派发任务，再停对应 worker 通道与复习入口。旧活动继续由原互动页作答和结束。保留验权回读、回执、增量表和清理任务，勿降级到可泄露正确项的序列化实现。第 6 步遥控只可复用能力发现和失效边界，不可由遥控直接发布或取得复习内容。



## 验收证据

证据根目录为本机 .codex-temp/evidence/ce134，以下路径相对该目录。样本与截图均为合成内容。每项的外部条件见逐项验收表。

| 范围 | 观测结果与证据 |
|---|---|
| 原有业务 | all-final.json 中 195 项 ClassEcho 测试通过，无跳过。classroom2.json 中 136 项课堂业务、durable.json 中 17 项持久任务、gateway.json 中 2 项网关测试通过。各组分次运行，不将合成用例数折算成实际课堂数。 |
| Q01、Q02 | 测试 [test_classecho_quiz.py](../tests/test_classecho_quiz.py) 包括双端修订、500 字和 8 项边界、全半角重复、名单变化、新预览使旧确认失效、学生越权、旧租约、结果重复、关生成、已修改与调用结果不明。外部工作进程故障使用租约、派发状态与受控返回模拟。没有测试供应商实际可用率、收费和题目准确率。 |
| Q03 | pg4.log 和 .codex-temp/evidence/ce-quiz-pg/ce-quiz-0s00ssti/result.json 记录本机 PostgreSQL 16.14 回环服务。100 次同一发布、不同命令重放只创建一题，通知与行为各调用一次。剩一个名额时普通入口与草稿入口竞争，一次成功、另一次拒绝，最终 6 项活动、12 项选项。5 班共 200 份提交，100 份正确。12 个连接全部归还。建表重复执行、移除活动联动清理、列表、回执、原题关联和到期查询计划已核对。通知采用调用计数，实际网络投递需另验。SQLite 故障注入令第二选项写入失败，活动和映射均未提交。 |
| Q04–Q06 | all-final.log 中固定 40 人独立首抽 10000 次，各人 223–278 次，相对 250 的最大偏差为 11.2%。drawpg.log 中 2、12、40 人回环测试各 1 名收到，40 人场景核对非目标 39 个。draw/draw.txt 记录真实 WebSocket 与隔离桌面邀请、延长、口答纠正、跳过、撤回、锁屏和丢回执恢复。 |
| Q07–Q09 | 32 名在籍、18 份答卷中 7 人选 B、14 人未答，再测换人。校验改答、无标准答案、匿名统计与停止功能后原活动仍可结束。加密存储、下课清正文、取消与清账、丢弃、回访及原活动移除分别验证。SQLite 合成备份恢复后换教师拒读。release-web/edge-review.png 为课后回看并标为已讲前的画面。 |
| 真页面 | release-web/quiz.json 为 Chromium、320×568 触控窄屏、Edge 三组，均经手工题、AI 草稿、引文、预览、发布、再测、分布刷新、复习、学生提交与改答。release-web/chromium-lost.png 模拟提交已成功但网页丢失响应，查原回执继续。release-wv/trial.log 使用实际机房浏览器源码、固定 WebView2、独立 Windows 桌面、回环地址和合成登录，验证原生提交、返回定位、编辑时取消关闭、预览与分布、学生无草稿、提交与改答。测试代理丢弃已提交的发布回执并返回 503 后，界面只突出回查按钮，恢复原号，详见 release-wv/recover.png。讨论区套接字隔离，未测真实账号系统。两种页面均通过正式构建及入口体积检查，静态图 6429f66d7e15903d1588d7259b4801f7b02a2bbc713de791e81336c0ed0a5689。 |
| 设备与安装包 | equipment.log、adaptive2.log、instant.log 覆盖无外接介质快速开始、话筒变化、低资源降级、磁盘满、慢写、临时课堂及历史恢复。首次并行压测触发真实内存保护，未降低门槛。分开复测后 packages-idle.log 记录两版语音识别、两种声音中英文合成及共享模型校验通过，探测两个输入端点只做枚举，未录制用户现场声音。verify-final.log 记录机房包 469 个条目校验。 |
| 设计 | design.log 零错误零警告，types.log、registry.log 通过，lq.log 388 项测试通过。audit.json 和 browser-routes.json 扫描 675 个文件、229 个模板、6349 条记录。全站状态仍为 pending，已有登记与扫描差异为 1 个模板及 1 个条目，源码登记不能替代运行验收。本次未改共享视觉令牌。 |

### 补充回归与已发现问题

- desktop/quiz-oral.png、quiz-review.png、quiz-save.png、quiz-edit.png 为打包后的 Windows 私屏回归。完成保存、修订、无学生口答原文持久化、结束后清空题目检查。r3b.log 记录 9 组各 50 次话筒变化、键盘撤离、合成语音回放、保护片段、旧版 1.19 数据读取与恢复。首次压力测试时系统低内存已触发一次真实采样，影响合成的连续采样计数。单独复测 adaptive2.log 通过，仍需在低配实机上长期观察。
- surface/page.json 记录教师和学生各在 1366、768、375、320 四种宽度操作。surface/surfaces.json 记录未开第 5 步时 Chromium、Chrome、Edge、Firefox、WebKit、移动配置的原有返回、资料和学生作答回归。surface/axe.json 无自动违规，5 个节点的色彩对比度仍需人工确认。最终改动只在第 5 步交接界面改变丢回执时的按钮优先级，旧入口矩阵与最终出题回归分开运行。
- 原全站 1259 项浏览器套件执行部分后改跑相关范围。lq-targets.log 中表单和选择组件全部通过。旧消息铃测试拦截固定 URL，漏掉带 recent_limit 的请求，修正测试匹配范围后 auth-recheck.log 的 4 项恢复验证通过。合计 61 项定向用例已覆盖，未声称全站 1259 项通过。
- 早期 WebView2 试验的隔离服务退出曾因 Windows 套接字复位而等待，已结束该次自有进程并保留无法核实清理状态的暂存目录。随后修正事件循环、测试讨论区连接、关闭时限和浏览器配置文件释放重试。最终双端探针均返回 0。未清理其他任务的暂存目录。
- weak.log 以 120–280 ms 往返、每台上行 512 kbps、共享下行 7 Mbps 模拟原课堂上下文读取。丢 25 份回执后，800 份学生和 20 份教师读取完成，P95 分别为 1534.62 ms 和 1747.22 ms。压力与验收页面分开计数，不能当成课堂出题响应时延。

- insights.log 独立测 5 班并发的原学情服务与投票、作答负载。开启学情时快照 P95 变化 +1.95%，投票 +0.35%，作答提交 +5.33%，均在 15% 界内。20 次学情读取 P95 为 704.94 ms。完整记录位于 .codex-temp/evidence/ce-insights-pg/ce-r4-b7n80yl2/result.json。
- summary.json 汇总本轮核验。release-web 与 release-wv 的清单逐项相同，源码哈希与当前工作区一致。入口 gzip 18423 字节，预算 18432 字节，剩余 9 字节。第 6 步遥控相关模块应按需加载。

- tabs/trial.log 记录固定 WebView2 独立桌面 109 个断言，20 次浮窗往返保留页面与输入，取消关闭保留互动草稿，锁定时隐藏浮窗，失败解锁不泄露内容。10 次浏览器模型请求均由本机模拟服务回答。desktop/assistant-call.txt 记录真 WPF 按住与释放、切换及 Esc 取消。

- native.log 与 native/ok.txt 记录临时注册的可选连接组件、真实浏览器与桌面窗口交接。13 项桌面和网页回执，11 次桌面确认。native/quote.png 为本课原文引用回归。仅在测试环境注册，未将扩展安装到用户浏览器。

### 复现入口

在 Windows 工作区运行。输出名称每次换新，避免覆盖上一轮证据。测试使用独立临时目录，发布包、截图、报告和复现输入另外保留。WebView2 与桌面探针按顺序执行，避免端口冲突。CPU、内存和语音探针单独执行，避免后台压缩和浏览器编译干扰测量。

```powershell
$client = 'E:/Projects/ClassEcho'
$out = '.codex-temp/evidence/ce134-repeat'
New-Item -ItemType Directory -Path $out -ErrorAction Stop
Copy-Item -LiteralPath '.codex-temp/evidence/ce134/fixture.pcm' -Destination "$out/fixture.pcm"
$teacher = "$client/release/ClassEcho-1.34.0/ClassEcho-Teacher-1.34.0-x64.zip"
$station = "$client/release/ClassEcho-1.34.0/ClassEcho-1.34.0-x64.exe"
$env:LANSHARE_ASSISTANT_INSIGHTS_CLIENT = $client
python -B tools/test_backend.py --pattern 'test_classecho*.py' --report "$out/backend.json"
venv/Scripts/python.exe -B tools/test_backend.py --pattern 'test_classroom*.py' --report "$out/classroom.json"
venv/Scripts/python.exe -B tools/test_backend.py --pattern 'test_*durable*.py' --report "$out/durable.json"
venv/Scripts/python.exe -B tools/test_backend.py --pattern 'test_ai_gateway_service.py' --report "$out/gateway.json"
venv/Scripts/python.exe -B tools/classecho_lab/quiz_postgres.py
venv/Scripts/python.exe -B tools/classecho_lab/draw_postgres.py
venv/Scripts/python.exe -B tools/classecho_lab/assistant_postgres.py
venv/Scripts/python.exe -B tools/classecho_lab/insights_postgres.py
python -B tools/classecho_lab/companion/page.py "$out/web" --quiz-only
python -B tools/classecho_lab/companion/page.py "$out/embedded" --quiz-webview
python -B tools/classecho_lab/companion/page.py "$out/surface"
python -B tools/classecho_lab/browser_tabs.py "$out/tabs"
python -B tools/classecho_lab/companion/run.py $client "$out/native" --quotes
python -B tools/classecho_lab/phase_b_desktop.py $client "$out/draw" --draw
python -B tools/classecho_lab/phase_b_desktop.py $client "$out/instant" --instant
python -B tools/classecho_lab/phase_b_desktop.py $client "$out/desk" --phase-c --bundle $teacher
python -B tools/classecho_lab/room_check.py $client $teacher "$out/equipment"
python -B tools/classecho_lab/adaptive_capture.py $client $teacher "$out/adaptive"
python -B tools/classecho_lab/assistant_r3.py $client --legacy "$client/release/ClassEcho-1.19.0/ClassEcho-Teacher-1.19.0-x64.zip" --passive-pcm "$out/fixture.pcm"
python -B tools/classecho_lab/verify_recording_packages.py $station $teacher "$out/fixture.pcm" --require-microphone
python -B tools/classecho_chromium/verify.py $station
npm run design:lint
npm run check:lq-modules
npm run typecheck
npm run test:lq -- --maxWorkers=1
npm run test:e2e:lq -- auth-api-recovery.spec.ts lq-forms.spec.ts lq-selection.spec.ts --output="$out/lq-browser"
python -B tools/ui/audit_lq_components.py --output "$out/audit.json" --browser-routes "$out/browser-routes.json"
```

### 交付和未签收部分

- 本机成品位于 E:/Projects/ClassEcho/release/ClassEcho-1.34.0。release.json 记录机房安装包、教师 ZIP、本机组件和扩展四份 SHA-256。1.4.0 扩展协议沿用上版。机房、教师两版无需改动旧课堂的活动格式。
- 外部 Windows 源码保存在 E:/Projects/ClassEcho/src。[客户端差异补丁](../tools/classecho_chromium/classecho-quiz-1.34.0.patch) 包含本次外部源码和教师说明变更。source-patch.json 已验正、反向应用与原文件字节一致，before.zip 保存本轮基线。
- 实际教室的音响回授、同学多人同时说话、弱网断电、代理与杀毒、不同缩放下的观察、真实模型出题质量和费用、实体 41 端与生产规模恢复均未签收。须取得授权后分班演练，再以教师复核、学生自愿反馈和两节课的交叉观测确认教学效果。未执行生产迁移、远程发布、装机、Git 提交或推送。
