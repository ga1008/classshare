# ClassEcho A 阶段试验室

本目录只放可复现的验证器。业务应用无需导入或部署它们。Windows x64 下从 LanShare 仓库根运行。计划见 [一体化改进计划](../../docs/vibe-educating-classecho-plan-2026-12-14.md)，结论见 [A 阶段评审](../../docs/classecho-phase-a-2026-12-14.md)。

## 隔离边界

设备调查与指定两端的短时验证见 [现场验证单](现场验证.md)。只有 link.ps1 的现场模式会使用操作者指定的两台私网设备，需先得到场地许可。其余涉及网络的媒体、文件和数据库运行试验只使用回环。安装验证依赖可能需要联网，生产环境不安装这些试验包。禁止把业务数据、用户配置或真实录音放入合成环境。

本机需已有项目 venv、PowerShell 7、Windows .NET Framework 编译器、uv、CPython 3.12、PostgreSQL 工具链，以及原始 ClassEcho 1.16.0 源码、独立 .venv 和可校验的便携包。媒体并行试验至少需要 6 个逻辑处理器来分开模拟观众和转发进程，不能在目标低配机上用它代替单端测试。试验工具不改变机器的默认亲和性或系统策略。

## 复跑顺序

每轮使用新证据目录。从项目根执行，不要将数据库试验指向已有集群。真实本地 PostgreSQL 仅由 --fresh-local-cluster 临时创建，使用随机端口、独立 schema、关闭验证与退出清理。不要传管理员口令，运行期间避免其他不受信任的本机用户接触临时实例。

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$ev = ".codex-temp/evidence/ce-a-$([Guid]::NewGuid().ToString('N'))"
$ce = 'E:/Projects/ClassEcho'
$py = 'venv/Scripts/python.exe'
$lab = 'tools/classecho_lab'
New-Item -ItemType Directory -Path $ev | Out-Null
& "$lab/room.ps1" -Room DEV-ONLY -Report "$ev/room.json"
$sender = Start-Job -WorkingDirectory (Get-Location).Path -ArgumentList $ev -ScriptBlock {
    param($ev)
    & tools/classecho_lab/link.ps1 -Mode Send -Local 127.0.0.1 -Peer 127.0.0.1 -Report "$ev/link-send.json"
}
try {
    $limit = [DateTime]::UtcNow.AddSeconds(15)
    while (-not ((Receive-Job $sender -Keep) -match 'Ready')) {
        if ($sender.State -ne 'Running' -or [DateTime]::UtcNow -gt $limit) { throw 'Sender unavailable' }
        Start-Sleep -Milliseconds 100
    }
    & "$lab/link.ps1" -Mode Receive -Local 127.0.0.1 -Peer 127.0.0.1 -Report "$ev/link-receive.json"
    Receive-Job $sender -Wait
} finally {
    Stop-Job $sender
    Remove-Job $sender
}
& $py "$lab/baseline.py" $ce "$ev/baseline-final"
& $py "$lab/window.py" $ce "$ev/window-live"
& $py "$lab/low_cpu.py" $ce "$ev/low-cpu.json"
& $py "$lab/transfer.py" "$ev/transfer-final.json"
& $py tools/test_backend.py --pattern test_wechat_mp_auth.py --report "$ev/wx.json"
& $py tools/test_backend.py --pattern test_capacity_classroom_write_probe.py --report "$ev/asgi.json"
& $py tools/test_backend.py --pattern test_native_postgres_temp.py --report "$ev/native.json"
& $py tools/test_backend.py --pattern test_classecho_phase_a.py --report "$ev/contracts-final.json"
& $py tools/capacity_poll_postgres_probe.py --fresh-local-cluster --output "$ev/pool-final.json"
uv run --isolated --python 3.12 "$lab/media.py" "$ev/paced.json" --seconds 20
uv run --isolated --python 3.12 "$lab/media.py" "$ev/stall.json" --seconds 20 --stall
& $py "$lab/review.py" $ev
```

依赖已缓存时可给 uv run 加 --offline。第一次下载的依赖版本仅供隔离试验，发布前独立评审。若中途失败，保留本轮输出和失败项，确认进程退出后重新取新目录。summary.json 仅核验实验数据，不能签发课堂许可。

## 结果含义

- baseline.py 生成构建输入快照与散列，重新构建 UI 和推理引擎，运行原有 HistoryProbe 与隔离桌面实时字幕夹具，服务商与输入音频均为模拟。源快照仅供内部恢复，未包含第三方模型和完整虚拟环境。
- window.py 用 PrivateDesktop 和 WindowProbe.cs 验证指定合成窗口被遮挡时的采集和模拟清屏。逐帧送入 H.264 编码器，经本地 TCP 实时接收、解码并保存观众端视频。使用同机高精度时钟核对撤销至首帧全黑的时间。真实桌面、麦克风与系统锁屏不参与。
- media.py 采用单次编码、受限队列、每端独立 WebRTC 连接。shared 与 split 仅切换编码和转发进程的 CPU 亲和性，未部署真实 SFU。首帧含实验进程启动和协商，后续延迟从合成帧生成到解码，按像素计数器关联。CPU 百分数以一个逻辑处理器为 100%。series 包含各秒资源与丢弃记录。low_cpu.py 测无节流的合成音视频吞吐，不测温度或硬件加速。
- transfer.py 只读写随机合成数据。双端共用临时自签名测试证书，只能用于本机重现；回执表是独立模拟库。链路中断为真实套接字截断，路由代次和磁盘满为故障注入。
- contracts.py 与 fixture.json 是对照模型和样本，不能用于真实身份签发、产品加密或教师风格判定。测试使用进程内锁和临时密钥，生产需要数据库原子条件更新与独立密钥保管。
- 评审时同时查看最慢端、有效帧率、最大帧间隔、传输字节及失败轮。单次 P95 不代表教室准入。

## 终端操作与出勤

ClassEcho 是独立源码目录。随附的 [客户端补丁](classecho-activity.patch) 以 2026-12-15 Phase D 预览版的 `baseline-sources.zip` 为基线，SHA-256 为 `a848361070964484568a55a37a3fff0b8c334606fa252ee53a22fb45f0a5f4f0`。它包含该基线之后的课堂连接修复、操作采集及使用说明。仅在原始基线的新副本中用 `git -c core.autocrlf=false apply --ignore-space-change <补丁绝对路径>` 还原。已更新的工作目录无需再次应用。

在 LanShare 根目录执行以下命令。桌面验证使用本机回环服务、临时数据库和隔离桌面，检查首批抖动、丢回执重试、手动刷新、退出补传与换号隔离。PostgreSQL 验证使用自建的本机临时实例，同时模拟 200 个成员各自提交和重放一批。

```powershell
$ce = 'E:/Projects/ClassEcho'
$exe = "$ce/release/ClassEcho-20261215-activity/ClassEcho-Compact/ClassEcho.exe"
$ev = ".codex-temp/evidence/ce-activity-$([guid]::NewGuid().ToString('N'))"
venv/Scripts/python.exe tools/test_backend.py --pattern 'test_classecho_activity.py' --report "$ev/backend.json"
venv/Scripts/python.exe tools/classecho_lab/phase_b_desktop.py $ce "$ev/desktop" --activity-exe $exe
venv/Scripts/python.exe tools/classecho_lab/phase_b_postgres.py "$ev/pg.json"
```

## M6 本地复核

详见 [性能、发行和验收](../../plans/classecho-web-2026-12-17/11-m6-results.md)。本轮原始证据用 `python tools/classecho_lab/verify_m6.py .codex-temp/evidence/ce-m6-20261218-1857` 交叉复核。校验器只输出脱敏统计，不签发生产许可。重跑请使用自己的新目录。测试依赖 64 位 Windows、.NET Framework、实验桌面、Chromium、项目 Node 依赖、Python 虚拟环境和可用的本机临时 PostgreSQL。

```powershell
$ce = 'E:/Projects/ClassEcho'
$case = '.codex-temp/evidence/ce-' + [guid]::NewGuid().ToString('N')
New-Item -ItemType Directory -Path $case
venv/Scripts/python.exe tools/test_backend.py --pattern 'test_classecho*.py' --report "$case/classroom.json"
venv/Scripts/python.exe tools/classecho_lab/rehearse.py "$case/nativeFinal"
python tools/classecho_lab/companion/baseline.py "$case/baselineFinal"
python tools/classecho_lab/companion/page.py "$case/ux2"
python tools/classecho_lab/companion/run.py $ce "$case/verified" --actions --two-cpus
python tools/classecho_lab/companion/run.py $ce "$case/wire" --two-cpus
python tools/classecho_lab/companion/run.py $ce "$case/crashFinal" --crashes --two-cpus
python tools/classecho_lab/companion/run.py $ce "$case/missing" --fallback --two-cpus
python tools/classecho_lab/companion/run.py $ce "$case/idle" --idle --two-cpus
python tools/classecho_lab/phase_b_postgres.py "$case/steady.json" --two-cpus --reconnect $ce
python tools/classecho_lab/phase_b_postgres.py "$case/room.json" --two-cpus --grants --class-size 40
foreach ($trial in 1..3) {
    python tools/classecho_lab/phase_b_postgres.py "$case/grant$trial.json" --two-cpus --grants
    python tools/classecho_lab/phase_b_postgres.py "$case/small$trial.json" --two-cpus --grants --pool-size 4
}
python tools/classecho_lab/resources.py $ce "$case/resources.json"
python tools/classecho_lab/resources.py $ce "$case/weak.json" --students 5 --size 1342000 --interrupt --weak
python tools/classecho_lab/soak.py $ce "$case/soak"
python tools/classecho_lab/phase_b_desktop.py $ce "$case/lan" --phase-d
```

- 同一 Windows 用户的实验宿主串行运行。不得把实验注册方式应用于生产二进制文件。测试只使用私有桌面和合成夹具。安装和程序集加载检查使用本机个人临时目录，防止同步盘重解析点干扰，结束时按本次 TemporaryDirectory 所有权清理。
- 其他回归使用同一隔离测试入口。各报告的 pattern 字段记录了用例范围。行为、Agent、申诉和提交的 PostgreSQL 专项只连接 rehearse.py 创建并验证的本机集群。
- 发行演练用独立目录中的完整旧包保留运行时，再执行 ClassEcho 的 build.ps1 -UIOnly -OutDir，更新使用说明后按根目录相对路径打 ZIP。紧凑包使用 pack_lossless.py 核对输入摘要、压缩与解压。见 [安装手册](../../docs/classecho-release-v1.md)。用 `release_candidate.py <CE> <本轮发行目录>` 核对桌面 ZIP、7z、扩展 ZIP 与签名，生成预览安装套件。用 `distribution.py <管理脚本> <M5 ZIP> <M6 ZIP> <报告路径>` 演练安装与退版。实录与安装版活动探针沿用 M5 命令。
- `class_model.py <本轮目录>` 读取 baselineFinal 和 verified/http.json，输出八组带宽推演。模型只有 HTTP 字节与延迟估计，不能替代端到端丢包、长时进程和录音实测。

## 1.19 课堂实录回归

[使用与验收](../../docs/classecho-recording-1.19.md)列出构建、实录、故障、协议和长时验证命令。只用授权的本地构建产物和合成中文语音。测试不需要生产账号、教室录音或在线服务密钥。

- `long_capture.py` 经真实采集泵、加密介质和转录队列重放音频。默认模拟解码，加 `--bundle` 使用本地引擎，或加 `--mock-cloud` 逐段比对本机 HTTP 返回的音频摘要。可加 `--paced-seconds 5400` 按时钟送音。默认快速回放 5,400,123 毫秒。
- `long_model/run.py` 对内置引擎做独立的合成语句与静音压测。`verify_recording_packages.py` 校验两种产物并实际加载程序集中对应的识别器。
- 真实时间测试与加速回放、桌面夹具与实体麦克风、回环服务与真实供应商分开报告。不要把接口可用性、识别质量和模型耗时混成一个指标。

## 1.20 教师实时助教

[使用、权限、软硬件边界和复跑](../../docs/classecho-assistant-1.20.md)。`phase_b_desktop.py --phase-c` 覆盖课前演练、只读材料、指令、实录与归档。全程使用合成账号、本机语音和临时数据库。旧版拒读测试需要保留一份 1.19 个人包。

- `assistant_postgres.py` 只启动自有临时 PostgreSQL，检查角色、主持交接、限流、1 班与 5 班并发、弱网和清理。
- `assistant_speech.py` 先记录合成表达和预期，再用本地 worker 识别。已用于调整的语句全部归入回归集。不要用它们宣称达到教室准确率。
- `long_capture.py` 可用 `--cores 2` 限制本探针进程树的逻辑处理器。`--calls` 要求本机模型及至少 5400 秒墙钟输入。可用 `assistant_soak.py` 记录指定试跑进程树，脚本不会启动或终止其他进程。

## 1.21 课堂抽答

[操作步骤、开关、复跑命令、指标与回退](../../docs/classecho-assistant-1.21.md)。测试账号和所有课堂数据均为合成数据。

- `phase_b_desktop.py --draw` 在本机 Windows 桌面启动两个身份的 ClassEcho 和临时服务，记录实际卡片、回复、口答更正及撤销。时间样本只反映本次演练。
- `draw_postgres.py` 自建 PostgreSQL，覆盖 2、12、40 端、100 次并发重试、五班并行、断线、快照负载与随机性。ASGI 信令时间不含桌面渲染。
- `draw_rollback.py` 由 Git 提取固定基线，用临时库演练旧版开课、升级、重启重试、旧版收尾。需要包含基线提交的本地历史，不切换当前工作树。
