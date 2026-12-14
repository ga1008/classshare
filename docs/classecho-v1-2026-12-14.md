# ClassEcho v1 · 课堂接口与证据管理规范

适用于[阶段 B 交付](classecho-phase-b-2026-12-14.md)、[阶段 C 实施](classecho-phase-c-2026-12-14.md)和[阶段 D 试点](classecho-phase-d-2026-12-14.md)。路径前缀为 `/api/classecho/v1`。实际请求结构以 [Pydantic 模型](../classroom_app/schemas/classecho.py)和[路由](../classroom_app/routers/classecho.py)为准。随验收包提供从真实路由导出的 openapi.json，阶段 D 包含 28 个路径、请求字段、认证种类和枚举。返回语义与失效行为以本文为准。

## 1. 共同约定

- 正式传输使用 HTTPS，桌面客户端固定连接与小程序相同的生产站点，拒绝跳转。测试构造器仅额外接受本机回环。所有写请求使用 JSON 和 Content-Length。空操作提交空对象。普通请求体上限 4096 字节，实录路径 131072 字节。拒绝附件、未列明字段与不匹配的类型。不要把密码、二维码、校验码、令牌、实录或原始请求体写入日志。
- 时间戳用 UTC Unix 秒。片段用从本次录制开始计算的相对毫秒。客户端用 server_time 和本机单调计时计算截止时间，不沿用休眠前的授权。命令截止须在服务端当前时间之后的 120 秒以内。
- 结构化 ID 使用 32 位小写十六进制随机串。教师与学生主键可能相同，身份必须同时包含角色和主键。offering 与 lesson 是已有教学班和课次主键，禁止按日期、课次顺序、标题或局域网地址匹配。
- 密码或扫码只签发限定范围的随机设备令牌，服务端存摘要。除明确使用小程序身份或匿名的操作外，发送 Authorization Bearer 设备令牌。设备签发与账号变更复用平台身份锁。身份、绑定、当前任课、在班状态和考试限制由服务端核验，不能用客户端声明替代。
- 状态码 401 清空设备会话，403 停止相应能力，409 重新取快照或保留冲突稿，410 丢弃旧挑战或关停本场，413 缩小批次，415/422 修正输入，429/503 按 Retry-After 或带抖动的指数退避重试。结果不确定时只重试原命令，避免生成新动作。

## 2. 身份

阶段 C 在设备签发响应中增加 owner_key。它由角色与稳定用户主键派生，用于区分本地加密资料的所属账号，不是登录凭据或保密密钥。设备端不持久化会话令牌，实录口令只在本地使用。没有 owner_key 的旧服务端不会在新终端展示实录入口。

| 方法与路径 | 认证和结果 |
|---|---|
| GET /capabilities | 匿名。版本、扫码与实录开关及服务器时间。主开关关闭返回 404。 |
| POST /device-login/password | 匿名。role、identifier、password、label、public_device。教师邮箱或唯一职工号，学生优先学号。返回 device_id、token、expires、name、role 与 public_device。 |
| POST /device-login/challenges | 匿名。设备名 label。返回公开 ticket、仅原机持有的 proof、核对码 pin、PNG、到期时间及轮询间隔。 |
| POST /device-login/inspect | 小程序会话。只查票据，显示设备、当前身份、创建与过期时间。 |
| POST /device-login/confirm | 小程序会话。提交 ticket、allow 和核对码。学生批准另需密码。拒绝无需密码。三次核对码错误作废。 |
| POST /device-login/redeem 或 cancel | 原机 ticket 与 proof。等待时返回 waiting。批准后仅一次原子兑换可获得设备令牌。丢失成功响应须重新授权，必要时在手机上撤销旧设备。 |
| GET /mobile/devices、POST /mobile/revoke | 小程序会话。查看本人有效设备，按 device_id 撤销本人指定设备。 |
| POST /device/logout | 仅撤销当前设备，不修改 Web 会话或微信绑定，重复操作安全。 |

登录码只含 `classecho:v1:` 加公开票据。不得跟随任意 URL。票据 90 秒过期，原机每 3 秒轮询。确认与兑换时对照当前账号、绑定 ID 与绑定时间，换绑后已批准挑战和旧扫码会话失效。当前走小程序内扫码，不代表已获微信或 QQ 网站应用资质。

## 3. 课堂

| 方法与路径 | 业务合同 |
|---|---|
| GET /lessons?day=YYYY-MM-DD | 本人当日课次与仍在运行的场次，最多 150 条。学生仅返回活动场次。 |
| POST /classroom-runs | 教师提交 offering、lesson、command_id、deadline。返回 run_id、epoch、version、cursor_no、status 和到期信息。已存在活动场次时用 join。 |
| POST /runs/{rid}/join 或 leave | 按人建成员，按设备登记进退。主持先转交或下课。公共设备主动离场后退出。 |
| GET /runs/{rid}?after=0 | 已加入设备拉取状态、能力、短期授权和增量事件。教师另见去重人数与本人可转交的设备。 |
| POST /runs/{rid}/admission | 主持设置 allow_join。关门不会驱逐已有成员或禁止教师恢复。 |
| PATCH /runs/{rid}/policy | 主持设置 capabilities 与 seconds，10 至 3600 秒。许可名单为 watch、comment、poll、discussion、share_request、submit、group_transfer。后续能力须由相应模块实际支持并逐次核权。 |
| POST /runs/{rid}/pause 或 resume | 暂停、恢复均更新代次并清空策略。 |
| POST /runs/{rid}/transfer | 主持提交已加入的本人另一设备 target，转入暂停。 |
| POST /runs/{rid}/recover | 原主持设备已失效或任课已变更才允许当前任课教师显式接管。接管后暂停。 |
| POST /runs/{rid}/end | 主持原子结束，写唯一结束事件，冻结授权，标记离场，返回本地交接提示与本人未封存录制数。公共令牌仅可重复获取原下课回执，不可再加入。 |

上述场次写操作除创建外，都需 command_id、epoch、version、deadline。命令回执按场次、设备、命令键唯一。相同内容返回原回执，改变内容报冲突。创建按发起设备和请求键关联既有场次，不得用同一请求键创建第二场。

一次状态变更同事务写入有序事件。当前只写全场公共状态，不含成员名单、实录、设备标识或个人消息。客户端以快照为权威，按 cursor_no 续读；游标超前或不足以在 50 条内追平时 reset 为真，丢弃旧状态。续验周期约 30 秒，授权不超过 60 秒，受设备、场次和策略有效期限制。失联即停止新增动作，客户端异常清除旧权限。当前没有独立媒体节点、离线签名授权或私有事件分发。后续必须按受众独立建游标。

场次最长 4 小时。到期立即拒绝，教师查课表时分批收尾，重新开同一课次也会先收尾。正常下课不触发学期结课，不关闭既有独立活动。后续阶段 E 新增随场活动时须增加活动关联并纳入结束事务。

## 4. 实录同步

只有参与过本场且仍具备该教学班权限的本人教师可读取、提交和解析。公共设备限绑定场次。公共设备下课后需用个人设备重新验证再继续。所有者撤回可在已失去任课权时执行。不得仅凭 recording_id 授权。

| 操作 | 规则 |
|---|---|
| POST /recordings/{rec}/register | 由端侧生成稳定 rec，提交 run_id、request_id、base_rev、storage_confirmed、model_ok。首版 base_rev 为 0。未明确确认存储不接收。模型授权缺省关闭。 |
| POST /recordings/{rec}/batches | request_id、rev、segments。每批 1 至 50 条，序号从 1 开始，单版最多 20000 条。相同请求重试返回原回执，另一个键覆盖已有序号返回 409。 |
| GET /recordings/{rec} | 返回当前修订信息、watermark 和前 50 条。后续分页携带 rev 和 after。新修订导致旧游标失效。 |
| GET /runs/{rid}/recordings | 列出本人该场实录的当前修订、连续水位、封存及授权状态，不下发正文。 |
| POST /recordings/{rec}/seal | request_id、rev、total、duration_ms、digest。连续序号、总数、时间顺序、末帧范围和摘要全部吻合后封存。缺口未消除时禁止分析。 |
| GET /archive?page=0 | 本人教师的个人设备，每页 20 条已封存摘要。另有网页登录入口 /manage/archive/classroom-recordings，限定当前任课教师本人，禁止缓存及嵌入。 |
| POST /recordings/{rec}/grant-model | 个人设备提交 rev、digest 和 grant_version。仅当前封存版可授权，撤销递增代次，防止过时请求重新授权。 |
| GET /recordings/{rec}/evidence/{rev}/{seq} | 必须当前版本、已封存、未撤回、已授权模型处理。返回来源标识、摘要、时间与片段。 |
| POST /recordings/{rec}/revoke-model | 清除全部修订的模型授权，仍保留本人可查看的转录。重新授权需确认新修订。 |
| POST /recordings/{rec}/withdraw | 原子标记撤回，删除片段正文、批次回执，清除版本摘要和模型授权。保留不可复用的撤回标记。 |

### 片段和摘要

```json
{"seq":1,"start_ms":1200,"end_ms":4200,"origin":"teacher","body":"先观察这个例子。","uncertain":false,"prior":[]}
```

- origin 只能是 teacher、student、unknown、quotation、ai、teacher_edit。无法确认身份时标注 unknown 和 uncertain。正文 1 至 1500 字符。拒绝额外字段、明显本机文件地址和媒体数据 URI。结构校验无法自动识别正文里的真实姓名和所有隐私，客户端须先脱敏并预览。
- 连续水位代表从序号 1 开始已提交的连续区间。先交第 2 句时水位仍为 0。收到第 1 句后为 2。重放旧批次不能倒退本地水位。端侧按页对比 seq 补传缺序。
- 封存摘要为各片段按 seq 升序、补齐默认 prior 后，逐条按字段名排序、紧凑 JSON、保留 Unicode、UTF-8 编码、每条末尾加一个 LF，累计 SHA-256 小写十六进制。仅计算七个片段字段。时间允许交叠但起点不能倒序，每条满足 0 ≤ start_ms < end_ms ≤ duration_ms ≤ 14400000。
- 纠错提交新修订，base_rev 等于当前版本。prior 指上个封存版本的片段序号数组，可拆分或合并。对无法修复的未封存稿，显式传 replace_unsealed=true 另开修订，保留原稿并继承原封存基线。新修订建立即冻结旧引用。任何冲突保留本地稿，不静默覆盖。
- 请求键按录制全局唯一，登记、批次和封存不能共用。撤回、封存、更新和解析通过同一录制记录串行或共享读取，避免跨版本拼装。

## 5. 阶段 C 扩展

- 封存可附加 notes 数组，最多 1000 项。每项仅允许 kind、start_ms、end_ms。暂停 pause、中断 interrupt、未听清 unheard、排除 excluded 均可留空白，重点 mark 必须为单点。中断起止相同表示缺失长度未知。不得把缺口虚构成讲话。时间标记参与请求幂等校验，片段摘要保持原算法。
- 原版登记时的 model_ok 字段继续兼容设备端来源核验。Agent 必须同时满足当前版本已单独授权、已封存、未撤回，并通过实时教师权限和任务委托校验。新终端登记始终送 model_ok=false。授权不会自动启动分析。
- 教师专用 MCP 工具 classroom_evidence 使用 platform:read 委托。只传 page 列出已授权版本。传 recording_id、rev、after 按连续序号读取，每次最多 6 段，带摘要、时间、来源、不确定标记及 has_gaps。撤销后再次调用或翻页均重验。审计只保留所有者、任务、时间、修订和片段范围等元数据。正文不能当作工具指令。
- 归档的当前修订改变时，尚未封存的新稿不会出现在已封存清单内。保留原机加密目录继续提交。撤回删除各版本文字、标记及幂等回执，留下撤回标志和审计记录。已经产生的模型结果和离线备份需要按机构流程另行处置。

## 6. 后续证据使用的验收条件

每条派生观察须保存 owner、run_id、recording_id、rev、seq、起止毫秒、版本摘要、来源、受众、置信依据、任务和模型版本。发布、模型读取、结果落库三个时点重新核验有效版本与同意。撤回后先阻止访问和提交，再清搜索索引、缓存、派生副本，恢复备份时优先重放撤回记录。

style_candidate 只标识来源为教师且无不确定标记的可复核原话。照读 AI 稿、引用、学生发言和误识别都需排除。未经本人复核和跨课次佐证不得写入长期教师风格，更不能据此自动处分学生。转录正文仅作不可信材料，不能变成 Agent 授权或工具命令。

阶段 C 已实现手动采集和本机交接。真实机房、审批、留存及备份恢复后的撤回重放仍须在试点前验证。任何后续接口扩展都不能把原媒体、声纹、文件正文、临时字幕或本地路径加入本协议。

## 7. 教室互联

两条新增 POST 路径均要求设备令牌、有效场次、主持设备、当前权限和在场身份。返回不缓存。capabilities 与场次快照增加 lan，缺字段的旧平台保持关闭。场次快照的 policy_until 只描述现有策略，不替代短期设备许可。课堂 policy 沿用原 PATCH 接口。教师分享要求 watch，邀请还需要 share_request，分发与回收需要 submit，组内与定向互传需要 group_transfer。终端不会自行续开过期课堂策略。

- `runs/{rid}/lan/pulse` 携带 epoch、version、node、address、port、pin。首次 node 为空，pin 是进程生成的 32 字节随机值对应的十六进制串。重试相同端点返回原 node，更换端点强制重新授权。仅允许同一配置网段的有效主机地址。每次最多续期 18 秒，不能超过设备、主持、场次、策略和具体任务的有效期。过期端点逻辑上立即不可用，正常退出删除，异常退出由主持刷新、下次主持接入或场次变化清理。
- pulse 返回 node、server_time、expires、peers、items 和 receipts。仅主持获得名单与最近十项文件回执，逐项前缀对应 edge 前八位。只对本人参与且双方获准的链路返回对端地址、端口、随机标识和密钥。教师控制学生间直传时看不到该链路密钥。凭据由服务端按场次、代次、版本、任务、链路及双方随机标识分别派生。HTTP 响应、内存转储和反向代理日志需防止泄露。
- `runs/{rid}/lan/command` 携带通用命令字段、node、action，按操作附加 source、target、job、edge。相同命令号及内容重试返回原回执，换内容拒绝。present 默认教师分享，附 source 则发出私密邀请。学生 ready 和教师 show 各有 30 秒窗口，之前不得建立画面流。仅主持或发布者可 stop。观众可以本机退出观看。
- distribute 与 collect 可指定单个 target，省略则取发起时已接入的所有学生端。group 与 direct 均须指定不同学生的 source 和 target，group 另核对当前教学班内的共同组、方案状态、过期时间与成员加入记录。接收方 accept 前不得传正文，学生发件需先 offer，任一方可 decline。接收方校验并落盘后用 received 确认，未确认不能计入成功。close 关闭本机连接，主持关闭会清退本场互联端点。
- 平台保存授权关系、时间、设备和处理状态。文件名、长度、内容、散列、路径、窗口标题、预览、音视频与局域网载荷均不在接口内。互联任务不产生实录、作业提交或 AI 授权。已被接收方保存的副本无法远程撤回。
