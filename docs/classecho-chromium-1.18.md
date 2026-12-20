# 课声课堂浏览器 1.18.0

需要 90 分钟课堂录制和实时字幕时，请使用[课声 1.19 安装与验收说明](classecho-recording-1.19.md)。本文保留 1.18 原始构建记录，当前构建脚本产出 1.19。

## 教室安装

本次提供 Windows 10 x64 本地预览。机房可将 `ClassEcho-1.18.0-x64.exe` 放在只读共享目录分发，也可以复制到学生机再双击。安装器 528.7 MiB，解压内容约 1,183 MiB，重装时要有容纳一份新程序的额外空间。建议系统盘预留 3 GiB，另留录制与下载空间。此版本未签名，请核对来源和独立取得的 SHA-256，不关闭系统安全策略。

```powershell
Get-FileHash -Algorithm SHA256 .\ClassEcho-1.18.0-x64.exe
```

本次交付的 SHA-256 为 `81c55261fa306ec9c22384aedaa15a933b981c875dbadc75f56166d56a7a8821`。

安装完成后全屏打开。桌面和开始菜单提供「课声浏览器」「课声课堂」。两个入口共用当前桌面会话。顶部可以返回、刷新、进入首页、教务、智慧课堂、打开课堂窗口、锁定、换号或退出。全屏时也可点右上角还原。内置窗口仅支持平台与指定学校域，其他网站请用系统浏览器。

- 首次选身份，使用平台账号和密码。平台开启本机验证码后，可以设置六位字母与数字组合，连续输入两遍。输入不分大小写，退格可退回上一格，也可一次粘贴六位。勿使用学号片段、连号等容易猜到的组合。
- 同一 Windows 用户下，每个已登记的平台账号有自己的代码。下一次在这台电脑输入六位即可识别账号。同机换人先点「换号」或在网页、课堂端退出。新同学点「其他账号」使用自己的平台账号。新设备或新 Windows 用户须先验证平台账号。
- 连续输错五次，该 Windows 用户的快捷验证暂停 15 分钟。可立即用账号密码登录后重新设置。忘记代码同样按此操作。验证码登记 90 天有效，修改平台密码会使旧登记失效。登录与解锁需要联网。
- 键鼠空闲 30 分钟后锁定。未设码、旧版服务或会话已失效时，请用账号密码重新登录。离开公共电脑前请主动退出，并带走或清理自己下载的文件。不要在多人轮用电脑上留存敏感材料。

## 管理员须知

- 客户端按 Windows 用户安装在 `%LOCALAPPDATA%\Programs\ClassEchoStudy\current`。旧程序、下载、实录和配置应分开保存。用户状态位于 `%LOCALAPPDATA%\ClassEchoStation`，课声原有数据由原客户端管理。不要将登录后产生的设备密钥、浏览器目录或用户资料复制进机房镜像。还原卡清除用户目录会使本机验证码需要重新登记。多人共用同一 Windows 账号时，验证码不能代替操作系统级文件隔离。
- 退出课声，双击同一包即可修复。安装器在独立目录解压，校验每个文件，再切换程序目录。失败时保留已有版本或恢复之前的目录。程序运行中先退出再点「重试」。升级用经过验证的新整包，回退用保留的可信安装包。固定版浏览器随整包更新。
- Windows 任务栏由用户或机构策略管理。个人电脑可右键快捷方式固定。机房可将随附 `TaskbarLayout.xml` 合并到已有的任务栏布局，部署到有两个开始菜单快捷方式的用户组，再登录验证。模板按追加方式配置，无需替换原有布局。未在学校域策略环境实测。[微软任务栏布局](https://learn.microsoft.com/en-us/windows/configuration/taskbar/pinned-apps)和[固定 API 要求](https://learn.microsoft.com/en-us/windows/apps/develop/windows-integration/pin-to-taskbar)说明了适用条件。
- 平台须先启用 ClassEcho 及配套服务，新版六位码还需 `CLASSECHO_STATION=1`。旧版平台只走账号密码兼容路径。教务和智慧课堂为校园书签，账号登录状态由对应站点管理。

## 平台接入与回退

本轮只生成本地候选包。WebView2 Fixed Version 159.0.4402.70 x64 与 WPF 共用进程入口，浏览器保留 Microsoft 的沙盒。没有自动化开关、远程调试口、根证书、扩展安装、系统默认浏览器修改或第三方浏览器策略。[微软分发说明](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution)包含固定版 ACL 和更新责任。

1. 在隔离环境先发布带此次改动的服务端及静态资源。原数据库启动检查 `ensure_classecho_schema` 会建立 `ce_stations`、`ce_station_keys`、`ce_station_links` 和索引。确认 SQLite 或 PostgreSQL 迁移成功、各实例使用相同且保密的强 `SECRET_KEY`、HTTPS 和客户端地址识别正确。轮换该密钥会使原登记需要重设。
2. 保持 `CLASSECHO_ENABLED=1`，按原试点范围启用 `CLASSECHO_COMPANION_READ=1`。执行操作另需 `CLASSECHO_COMPANION_ACTIONS=1`。学习证据、资源分发和实录权限沿用原有开关、班级范围及教师公共设备限制。新功能上线时单独设置 `CLASSECHO_STATION=1`，重启后核对 `GET /api/classecho/v1/capabilities` 出现 `station: 1`。
3. 在试点 Windows 账号下用两名不同学生、教师各验证首次登录、退出、换人、错码、锁定、退出撤销与换机。检查出勤记录、同账号旧登录失效、公共教师不能查看个人端保护资料。验证书签涉及的校内单点登录重定向是否都在准入域内。关闭新开关会停止新验证码登录、设置和解锁，退出再登录会回到密码模式。已有会话仍须退出或按原流程撤销。回滚不删表，不清教学材料。
4. 内置页采用每次随机命名的 InPrivate 配置，不保存自动填充或密码。顶层受信页面才注入桥接。原生端独立核对来源、课堂路径、操作、并发通道和页面版本。UA 仅选择展示入口。内部调用复用课堂原有身份、授权、回执和资源校验，无需启动外部扩展宿主。退出时清理 Cookie、关闭网页及课声设备。断网时远程撤销无法保证立即到达，需核对在线设备，已下载的文件不受浏览器会话清理保护。

### 身份协议

原生端 POST 到 `/api/classecho/v1/station/` 下的接口。禁止记录请求正文、令牌及验证码。设备随机密钥由 Windows DPAPI 当前用户范围保护。服务只存设备摘要、基于服务器密钥的 HMAC 校验值、账号版本和会话关联。不会按六个字符在整个学校搜索账号。

| 路径 | 条件与结果 |
| --- | --- |
| password | 验证身份和密码，事务中签发平台会话及公共设备，附五分钟一次性设置凭据。 |
| setup | 校验设备、账号、一次性设置凭据、两遍字符格式和唯一性。冲突返回 409，成功使旧码和本次设置凭据失效。 |
| pin | 按设备限速并检查错误次数、凭据有效期、账号状态和密码版本。登录成功签发新会话，不返回设置权限。 |
| unlock | 必须携带有效设备令牌，核对原使用者，其他人的码无法解锁该页面。 |
| device/logout（上级目录） | 先取得账号授权锁，再撤销设备。只结束摘要匹配的网页会话，迟到的退出无法结束下一次登录。网页会话被替换或注销也撤销关联的设备。 |

## 构建与核验

使用含 M6 和 1.17 分发改动的 ClassEcho 源码。外部源码目录本轮已直接更新，另附 [可核对的增量补丁](../tools/classecho_chromium/classecho-chromium.patch)，仅用于恢复到相同基线的副本，无需重复应用。固定版浏览器可以从已核验包的 Chromium 目录提取用于同版复建。本次 [微软运行时 CAB](https://msedge.sf.dl.delivery.mp.microsoft.com/filestreamingservice/files/3fb7ef11-40f5-4dbd-b8c9-59180e05f5e4/Microsoft.WebView2.FixedVersionRuntime.159.0.4402.70.x64.cab) 的 SHA-256 为 `59237e92e5e739212ee8c319d4fe6ef589be83ebf6b488dbaad7f0c9d58140eb`，签名检查通过。构建依赖 .NET Framework 4.8 x64、PowerShell 7、NuGet 缓存中的 Microsoft.Web.WebView2 1.0.3537.50、原始 M6 ZIP 和 Python 3.11+。检查运行时来源后再构建。

```powershell
$base = 'C:/Users/AngelWei/Nutstore/1/Projects/lanshare/.codex-temp/evidence/ce-m6-20261218-1857/ClassEcho-M6/ClassEcho-M6-win-x64.zip'
python tools/classecho_chromium/build.py --client E:/Projects/ClassEcho --base $base --runtime $runtime --out $installer
python tools/classecho_chromium/verify.py $installer
python tools/test_backend.py --pattern 'test_classecho*.py'
python tools/test_backend.py --pattern 'test_software_library.py'
```

`$runtime` 指向包含 msedgewebview2.exe 的已展开目录，`$installer` 使用新的输出路径。验包校验相邻 SHA-256、清单、实际内容、快捷入口、正式地址及打包程序集内空闲阈值。只对来源可信的自建包执行程序集检查。诊断模式限 `--compile-only --offline-fixture`。本地验收服务 `qa_server.py` 需要隔离的本机环境和同目录临时 bcrypt 测试散列，仅监听回环地址。身份和会话模块使用真实服务代码，网页是最小的会话核验页。

## 2026-12-19 本地验收记录

- Windows 10 22H2 x64，VMware 2 核、3 GiB、1024×768，独立磁盘副本，断开网卡。预构建完成首次解压和启动。最终包覆盖安装前移走主程序，确认恢复程序、移除过期文件、设备密钥二进制一致。另验证运行时阻止覆盖，退出重试成功，两个快捷方式可见，课声课堂入口可启动，登录界面全屏，无自动化提示。
- 隔离服务用指定学生凭据创建合成账号。虚拟机测试登录、非法字符、确认不一致、验证码单点登录、原生课堂身份、课堂页 hello 回执、两端分别退出、五次失败转密码和大小写解锁。测试环境跳过未用的 PDF 依赖。自动锁定在 25 秒测试变体中验证，交付程序集单独检查 1,799,999 / 1,800,000 / 1,800,001 毫秒及计时回绕。
- ClassEcho 后端 86 项和软件库 9 项通过。含教师身份、同账号旧令牌、校园公共设备、跨身份错码、并发争用及服务开关。WPF 与 Web 回执场景共 13 项，构建网页验收 8 项。模块核查通过，设计系统 0 错误 0 警告。证据目录为 `.codex-temp/evidence/ce-chromium-20261219`。
- 未在生产账号、真实校园网络、跨站教务认证、学校域任务栏策略、还原卡及多台实体机上验收。未做正式签名、线上发布或 Git 推送。无签名渠道暂采用受控整包更新。
