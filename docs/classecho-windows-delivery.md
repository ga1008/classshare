# 课声 Windows 安装、签名与更新

当前机房优先试用 [1.18.0 课声课堂浏览器](classecho-chromium-1.18.md)，单文件内置 Chromium 运行时，不依赖商店扩展。下列 1.17 MSI 供已有分发渠道及后续正式签名部署参考。

## MSI 与外部浏览器方案

| 环境 | 桌面端 | 浏览器 | 教师、学生需要做什么 |
| --- | --- | --- | --- |
| 机房、公共讲台 | 信息中心统一下发 Campus x64 MSI，设备范围安装 | 优先 Edge Add-ons，按机房设备组下发扩展策略 | 双击桌面的 ClassEcho Campus，登录本节课 |
| 个人电脑 | 当前用户 Personal x64 MSI，使用受信任的公开发行者 | 从课堂提示进入对应商店，首次确认安装 | 桌面快捷方式进入课堂，开始菜单打开完整工作台 |
| 学校暂时未取得证书 | 未签名独立预览 MSI 或原有 M6 便携版，仅供受控试用 | 网页独立使用 | 不要求安装根证书、修改浏览器安全选项或开启开发者模式 |
| 受限终端或无商店网络 | 信息中心预装已验证的 MSI | 保留独立网页和客户端入口 | 可以分别登录。未批准扩展时不承诺两端联动 |

本次提供 1.17.0 预览安装包和 1.3.0 扩展提交 ZIP。预览安装包不注册 Native Messaging，也不执行自动更新。商店 ZIP 供管理员提交审核，师生不用解压和手动安装它。**正式版需要真实签名证书、可信时间戳、实际商店 ID 和学校指定的 HTTPS 更新目录。**

## 证书和成本

- **校内受管机房**。请信息中心先查学校有无企业 CA 或 AD CS。专用的代码签名证书应具有 Code Signing 用途（1.3.6.1.5.5.7.3.3）、不可导出的私钥，签名权限交给独立发布身份。若已有基础设施，一般可免另购公开证书。用[组策略分发证书](https://learn.microsoft.com/en-us/windows-server/identity/ad-cs/distribute-certificates-group-policy)，根 CA 放在受信任根，签名者公钥按学校要求放在受信任发布者。仅向指定 OU 分发公钥证书，绝不下发私钥。先在测试 OU 验证链、撤销访问和脚本策略。
- **无企业 CA 的封闭试验室**。可以使用受管自签名证书，限经批准的签名机与隔离测试组，不建议扩大信任。由管理员另行核对证书指纹并在受管测试环境建立信任，不要向师生个人设备分发根信任。私钥泄露或离职交接时先停发，并通过策略撤销信任。参考 [New-SelfSignedCertificate](https://learn.microsoft.com/en-us/powershell/module/pki/new-selfsignedcertificate) 和 [PowerShell 签名要求](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_signing)。
- **校外个人电脑**。学校以法人主体向 DigiCert、Sectigo 等公信 CA 或其授权服务商申请 OV 代码签名。准备法人登记资料、组织电话、经办授权并配合核验，按 CA 要求用硬件令牌、HSM 或云签名。先确认能通过 Windows 证书库及 KSP 调用 SignTool 和 .NET SignedCms，云端仅支持网页上传签名时需要另接适配。核验后领取证书链、时间戳服务和续签流程。微软估算 OV 约 150–300 美元/年，另计硬件、服务与税费，实际以报价为准。新证书仍可能看到信誉提示。参见 [微软比较](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/code-signing-options) 和 [DigiCert 申请流程](https://www.digicert.com/faq/code-signing-trust/how-to-purchase-a-code-signing-certificate)。
- **免费公共方案的边界**。Microsoft Store 对通过审核的 MSIX 免费重签，现有 EXE、MSI 以及独立脚本不因此获签。MSIX 另需验证应用身份、宿主注册、录音、外部转录进程和升级迁移。[商店 MSI/EXE 要求](https://learn.microsoft.com/en-us/windows/apps/publish/publish-your-app/msi/app-package-requirements)另行适用。[SignPath Foundation](https://signpath.org/terms) 要求符合其开源许可、构建及审核条件。当前没有证据表明本项目已获批准。微软 [Artifact Signing](https://learn.microsoft.com/en-us/azure/artifact-signing/quickstart) 公共信任的组织地区列表目前未列中国大陆。
- 个人项目代码签名、HTTPS 网站证书和浏览器扩展商店身份分别管理。不要将网站证书用于桌面签名。所有签名操作均在受控发布机进行。

如确实需要创建**内部试验用**证书，管理员可在专用 Windows 签名账户下运行以下命令。它只创建不可导出私钥、导出公钥并显示指纹，不安装信任。每次执行会生成新密钥，请勿用作登录脚本。

```powershell
$cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject 'CN=ClassEcho Campus Pilot' -KeyAlgorithm RSA -KeyLength 3072 -HashAlgorithm SHA256 -KeyExportPolicy NonExportable -CertStoreLocation Cert:\CurrentUser\My -NotAfter (Get-Date).AddMonths(6)
Export-Certificate -Cert $cert -FilePath .\ClassEcho-Pilot.cer -NoClobber
$cert.Thumbprint
```

## 先准备扩展渠道

1. 使用学校可交接的账号提交 `ClassEcho-store.zip`。该 ZIP 含原有 MV3 工作线程、校验器和取自客户端的四种尺寸图标。生成时去除开发用 key，不含私钥、安装器和实验代码。先准备商店简介、隐私说明、截图、审核操作路径和测试账号。使用 nativeMessaging 的目的为用户主动发起的课次定位、授权、课堂操作、实录标记与工具交接。只对 https://guardianangel.net.cn 允许的顶层课堂或工具详情页工作，禁用隐私浏览。具体披露须与实际版本、学校隐私政策一致。
2. [Edge 注册](https://learn.microsoft.com/en-us/microsoft-edge/extensions-chromium/publish/create-dev-account)免扩展开发者注册费。[Chrome 注册](https://developer.chrome.com/docs/webstore/register)收一次性费用。先选一种即可。新版本修改 manifest 的版本号，更新同一商店条目，分别遵循 [Edge 更新](https://learn.microsoft.com/en-us/microsoft-edge/extensions-chromium/publish/update-extension) 和 [Chrome 更新](https://developer.chrome.com/docs/webstore/update) 规则。
3. 从各自开发者后台核对分配的 32 位 ID，取值 a 到 p，审核通过后在测试设备验证商店详情链接。不要使用测试中动态分配的 ID。每个浏览器可以使用不同 ID。用确认过的 ID 重新生成签名 MSI。宿主在 [Native Messaging 清单](https://learn.microsoft.com/en-us/microsoft-edge/extensions/developer-guide/native-messaging) 和 C# 两处限制来源，同时核对同一会话、进程路径和签名后的两份程序哈希。
4. 在 LanShare 配置生成的 `server.env.example` 中的对应项 `CLASSECHO_EDGE_EXTENSION_ID` 和 `CLASSECHO_CHROME_EXTENSION_ID`，按原流程重启应用进程。**不配置任一项会沿用 M6 实验 ID**。已配置其中一项时，另一种浏览器没有有效 ID 就隐藏联动，网页原功能照常。需要彻底关停时关闭原有联动开关或显式设置两个空值并核对运行环境没有过滤空变量。辅助工具与课堂共用渠道选择。网页在扩展缺失时按浏览器提供安装链接，不接收任意外部安装 URL。
5. 使用构建输出 `browser-policy.json` 中对应浏览器的值，追加到设备组的 ExtensionInstallForcelist。它是供 IT 录入的值对照表，不能作为整套策略覆盖导入。Edge 用 `<id>;https://edge.microsoft.com/extensionwebstorebase/v1/crx`，Chrome 用 `<id>;https://clients2.google.com/service/update2/crx`。保留原有扩展列表，按需在学校 Native Messaging 策略中仅允许 `cn.lanshare.classecho.v1`，检查 `edge://policy` 或 `chrome://policy`。参见 [Edge 限制](https://learn.microsoft.com/en-us/deployedge/microsoft-edge-browser-policies/extensioninstallforcelist)、[Edge 商店更新地址](https://learn.microsoft.com/en-us/deployedge/microsoft-edge-manage-extensions-faq) 和 [Chrome 策略](https://support.google.com/chrome/a/answer/7532015?hl=en)。非受管个人电脑由用户在官方商店确认安装。

## 构建和签名

在 LanShare 仓库根目录使用 Windows x64、PowerShell 7、CPython 3.12 x64 自带的 msilib 和 ClassEcho 现有 .NET Framework 编译环境。msilib 在 Python 3.13 起不可用，固定在构建机，终端无需 Python。ClassEcho 独立源码已改动。迁移到其他构建机时，在对应 M6 源码上应用 [增量补丁](../tools/classecho_distribution/classecho-distribution.patch)，已修改的工作区不要重复应用。使用已验收的 M6 完整 ZIP 提供引擎、模型、依赖和许可。默认校验该归档的固定哈希；更新引擎时经独立审计后向 `--base-sha256` 传入批准值。

```powershell
$py = 'E:\Projects\ClassEcho\.venv\Scripts\python.exe'
$ce = 'E:\Projects\ClassEcho'
$base = '.codex-temp\evidence\ce-m6-20261218-1857\ClassEcho-M6\ClassEcho-M6-win-x64.zip'
$builder = 'tools\classecho_distribution\package.py'
& $py -B $builder --client $ce --base $base --scope campus --version 1.17.0 --out C:\ClassEchoBuild\campus-preview
& $py -B $builder --client $ce --base $base --scope personal --version 1.17.0 --out C:\ClassEchoBuild\personal-preview
```

正式版在发布机安装 Windows SDK，将可信的 signtool.exe 加入 PATH。签名证书在发布账户 CurrentUser\My，密钥不得进入仓库、共享目录、终端或证据包。以下示例从学校设置的环境变量读取非机密配置。传实际启用商店的参数即可。两个版本分别指定独立的 HTTPS 基目录，仅允许普通路径、无查询参数，时间戳使用受信任的 HTTPS RFC3161 服务。不能访问时间戳服务或私钥时停止发布。

```powershell
Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert
Get-Command signtool.exe
& $py -B $builder --client $ce --base $base --scope campus --version 1.17.1 --out C:\ClassEchoBuild\campus-1.17.1 --publisher $env:CE_CERT --timestamp $env:CE_TSA --edge $env:CE_EDGE --feed $env:CE_CAMPUS_FEED
& $py -B $builder --client $ce --base $base --scope personal --version 1.17.1 --out C:\ClassEchoBuild\personal-1.17.1 --publisher $env:CE_CERT --timestamp $env:CE_TSA --edge $env:CE_EDGE --chrome $env:CE_CHROME --feed $env:CE_PERSONAL_FEED
```

- `CE_CERT` 使用 40 位证书指纹选定叶证书。实际文件签名、时间戳摘要、更新清单签名和文件哈希全部使用 SHA-256。签名顺序为更新脚本、主程序及原生宿主、封装 MSI、最后签更新清单。逐件检查有效签名、预期发行者和时间戳。原有第三方依赖保持原样，并随整个安装包受校验保护。参照 [SignTool](https://learn.microsoft.com/en-us/windows/win32/seccrypto/sign-scripts-and-non-pe-files)。
- 不提供 `--feed` 可以生成只用 IT 软件中心管理的签名包。无签名构建不能指定扩展 ID 或更新源。编译成功后先审核 SHA256SUMS、release.json 和 contents.json。每个版本用全新目录，发布归档只构建一次，避免同一个版本生成多套 ProductCode。
- 两种 MSI 有各自稳定 UpgradeCode，通过 Windows Installer 主要升级更换旧产品。同版、降版、用预览覆盖正式版、检测到另一版本或已有其他宿主时会拦截。升级删除旧产品安排在安装事务开始之后，保留安装失败时的回滚能力。不得在组策略中禁用 Installer 回滚。
- 运行 M6 手工注册的机器，先在**原用户**上下文按 [M6 手册](classecho-release-v1.md) 解除旧注册，再部署。检查所有公共账号，SYSTEM 无法代替其他用户清理 HKCU。机房只保留 Campus，禁止用户级宿主覆盖设备级配置。发现陌生注册或私有版本，暂停迁移并核实归属，保留录音、资料及离线队列。

## 机房部署与更新

1. 在干净测试机进行首次安装。将经独立渠道核对签名和哈希的 Campus MSI 交给现有组策略软件分配、Intune 或机房管理工具。以 64 位机器上下文运行，维护窗口执行。下例文件名按正式版本替换。个人版只允许当前普通用户安装，不能用 SYSTEM 部署个人版。

```powershell
$msi = 'C:\ClassEchoBuild\campus-1.17.1\ClassEcho-campus-1.17.1.msi'
$sig = Get-AuthenticodeSignature -LiteralPath $msi
if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Thumbprint -ne $env:CE_CERT -or !$sig.TimeStamperCertificate -or (Get-FileHash -LiteralPath $msi).Hash -ne $env:CE_MSI_SHA256) { throw '校验不通过' }
$job = Start-Process -FilePath "$env:WINDIR\System32\msiexec.exe" -ArgumentList ('/i "' + $msi + '" /qn /norestart') -WindowStyle Hidden -Wait -PassThru
$job.ExitCode
Get-ItemProperty 'HKLM:\Software\LanShare\ClassEcho\ManagedV1' | Select-Object Scope,Version,Publisher
```

2. 校内更新站点使用独立 HTTPS 静态目录，设备只读，限发布身份写入。先上传带版本号的 MSI，验证完整下载、证书链及哈希后，最后原子替换 `release.p7m`。该文件封装了签名及清单。无需上传密钥、用户资料、脚本或目录索引。更新请求不得重定向，也不携带学生凭据。版本化文件可在校内镜像长缓存，清单应重验证。每个渠道每个版本只从外网取一份，终端从校内镜像获取完整 MSI。
3. 若采用自带更新，IT 将签名后的 `Deploy-campus.ps1` 放在受保护的管理目录或 SYSVOL。通过现有设备管理平台配置 64 位 Windows PowerShell 定时任务，SYSTEM、无交互、禁止并发，建议凌晨维护或机房还原软件维护窗口执行。首次可用 `-CheckOnly` 验证下载链路和新包，不执行安装。正式任务去掉检查参数。未装 Campus 也可以由同一脚本首次安装。策略禁止脚本时继续使用 MSI 软件分配。选一种负责版本更新，避免不同平台来回安装。

```text
%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe
-NoProfile -NonInteractive -File "C:\Program Files\SchoolIT\Deploy-campus.ps1" -CheckOnly
```

4. 个人版正常退出后发起后台检查，不请求提升权限。已提升权限启动、脚本被修改、学校策略限制、未配置更新源的情况保留手工升级。用户可设置 `HKCU\Software\LanShare\ClassEcho\Preferences\DisableUpdates` 为 DWORD 1。学校统一停更在 `HKLM\Software\Policies\LanShare\ClassEcho\DisableUpdates` 设 DWORD 1。停更不会注销现有课堂或删除文件。
5. 校园版错峰 3–300 秒，个人版 3–15 秒，成功检查后 8 小时内跳过。传输前和安装前检查进程。机房另检查桌面进程及交互式用户，忙则延期。清单最多 64 KiB，包最多 512 MiB，需预留包大小加 1 GiB。校验清单签名、用途、证书、版本、范围、包长度、SHA-256、Authenticode、时间戳、MSI 产品属性，安装后回读。不会强退程序或强制重启。网络故障等下次检查，不保证断点续传。
6. 任务退出码 0 表示成功或无须更新，1618 表示占用，112 表示磁盘不足，3010 留待维护重启。其他错误查看任务结果、MsiInstaller 事件、安装版本和 `ClassEchoMaintenance\last.txt` 最近成功状态。校园版状态目录在 Program Files，个人版在 LocalAppData。中途断电后，下一次有效检查会清理本通道的临时清单和安装文件。更新器不写入课堂记录、身份凭据或录音。
7. 公共电脑开启还原卡时，要在批准的解冻时段更新母盘和机器策略，验证重启后版本仍保留。优先为每人分配隔离或临时的 Windows 和浏览器配置。共享同一个 Windows 账号时，机房管理系统仍需在换座、下课时关闭浏览器并清理会话；先处置未同步资料。客户端锁定公共模式不能替代浏览器登出，也不等于清空所有本地文件。

## 回退及真实试点门槛

- 务必保留上一个可信版本的二进制、审核哈希、来源及更新配置。出现故障先停更，恢复上一份清单防止继续扩散。已成功安装的新版会拒绝自动降级，可从已知正常源码重建更高补丁版本。紧急手工回退须在无人使用时由 IT 卸载问题产品再装旧版，先验证资料兼容和可恢复。不要依靠替换 EXE 或清空数据目录解决。卸载时同步撤销强装策略和校园部署任务，否则会重新装回。
- 证书到期前至少一个发布周期准备接替。当前按叶证书指纹固定，先验证新链及时间戳，再人工或用 IT 分发一版更高版本的过渡 MSI 和新签名部署脚本。旧渠道不会自动接受新指纹。紧急泄露时立即暂停更新、撤信并排查受影响版本。
- 试点从签名机以外的干净终端开始，按 1、2、12、40 台扩大。依次验证普通账号无提权安装、设备级安装换人、旧宿主冲突、受管浏览器强装、网页登录与课堂定位、开课和加入、锁屏登出、学生与教师互换、公共机拒绝个人会话、离线录制恢复、工具分发、弱网重试。补测关机中断、旧包回放、证书吊销、真实升级失败回滚、成功后卸载、浏览器扩展迭代及还原卡重启。未通过时保留原网页和已批准的 M6 通路。详细本机证据见[验收记录](../plans/classecho-web-2026-12-17/12-windows-delivery.md)。
