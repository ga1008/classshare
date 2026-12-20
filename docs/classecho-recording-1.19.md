# 课声 ClassEcho 1.19 课堂实录与验收

**本地预览，Windows x64**　录制和转录已完成软件验证。90 分钟指输入音频长度，长课使用合成音频加速重放。另做 90 秒按墙钟送音。仍需在实际教室验证整节课和真实供应商。后续进展见 [1.20 实时助教与长课验证](classecho-assistant-1.20.md) 和 [设计、分期和验收计划](classecho-realtime-assistant-plan.md)。

## 1. 选用与安装

交付目录为 `E:\Projects\ClassEcho\release\ClassEcho-1.19.0`。两种版本选一种使用。详见[一页操作指南](../tools/classecho_chromium/recording-quickstart.md)。使用前校验可信来源的 SHA-256。两个预览包均未做正式签名，不要关闭系统安全策略。

| 使用地点 | 文件 | 方法 |
| --- | --- | --- |
| 机房、教室 | `ClassEcho-1.19.0-x64.exe`，575.4 MiB | 退出旧版后双击。自带固定 Chromium 和中文模型，建议系统盘预留 3 GiB。打开「课声课堂」。此版按公共设备登录，只在本人可移动盘存放加密实录 |
| 本人专用电脑 | `ClassEcho-Teacher-1.19.0-x64.zip`，140.6 MiB | 解压到新文件夹，保留所有子目录。运行 ClassEcho.exe，在「课堂记录 → 课堂连接」用密码登录个人设备，复核或归档。可直接开课实录。便携版不包含内置浏览器和浏览器插件注册 |

- 机房版 SHA-256 为 `dc34eda93ecbd33b80f78633c08fc95cdc62287ddff30a935559a9d9d9af9da0`。
- 个人版 SHA-256 为 `c545a68c4f2e10e46cf0e82e156e90d867f3f7a92b3ab44001fe8b807664d04c`。
- 开课和身份核验仍需既有 LanShare 服务与授权。机房登录需已启用课堂浏览器功能，详见 [1.18 部署条件](classecho-chromium-1.18.md)。若平台未开放归档，保留加密实录，待有权限后再操作。本次没有更新服务器。
- 主持教师选「课堂实录 → 新建实录」，设独立口令并试音。不要用独立录音或录屏替代加密实录。公共机使用前准备好可移动盘，建议为 90 分钟至少留出 500 MiB。本次处理选定的麦克风，没有新增屏幕、摄像头或语音唤醒采集。
- 机房浏览器空闲 30 分钟遮住课堂，正在进行的采集仍继续。登记过本机码可联网解锁，未登记时只能停止并退出后重新登录。Windows 会话锁定、休眠、换人或场次失效走安全中断流程。课前确认电源和休眠策略。
- 课末先结束录制，等原声校验，通过「交接检查」再锁定和安全弹出介质。回个人电脑使用同一平台账号与独立口令打开完整 CE- 目录。补转、回听、修订、排除敏感片段并确认，按平台权限上传脱敏定稿。在「线上归档」按当前版本单独决定是否授权 AI。

## 2. 处理流程和容错边界

### 先保存原声

选定输入由 FFmpeg 转为 16 kHz、16 位单声道 PCM。用累计样本数定位时间，暂停另记区间。90 分钟连续语音净量 172,800,000 字节，约 164.8 MiB。开录前按每分钟 3 MiB、另留 32 MiB 估算时间，低于 90 分钟二次确认，低于 64 MiB 禁止开录。时间轴上限 4 小时。单个任务的实际上限还受磁盘、供电、设备和场次权限影响。

采集、写盘、识别分离。实时模式通常在 4–8 秒内按停顿切段，仅录音时约 6–12 秒，停止时保存有效尾段。四个完整块的写盘队列吸收短暂卡顿。持续阻塞时明确中断并提示检查，不静默跳片。低于保留空间停止写新片。输入异常会尝试保存已有尾部，建议保留介质连接并核对最后一段。**已写入片数、字幕进度和已复核状态分开显示**。

每段单独加密、校验，先写入介质再排队识别。录制中每 8 段刷新双份加密索引，标重点会要求在下一次持久化边界刷新，暂停和正常停止会保存。突然断电后可接续验证连续完整的未索引片段。发现中间缺片时拒绝覆盖损坏记录。断电时设备缓存、内存队列、正在写入的尾部和最近字幕仍可能丢失。重新打开后先核对中断点，在原场次仍有效且本人主持时可以继续，也可以直接完成现有片段。无授权、口令错误和异主访问均不能恢复明文。

### 转录和复核

| 选择 | 行为 | 失败处理 |
| --- | --- | --- |
| 本地 · 轻量中文 | 同一段录制复用一个本机识别进程，优先随包的 [Zipformer 中文量化模型](https://huggingface.co/csukuangfj/sherpa-onnx-zipformer-ctc-small-zh-int8-2025-07-16)。模型及许可随包分发 | 无模型时提示修复或换方式。识别中断后原声继续，保留缺失状态供补转 |
| 在线 · 百炼 | 选用北京区 [Qwen3-ASR-Flash 协议](https://help.aliyun.com/zh/model-studio/qwen-asr-api-reference)。每次开始、续录、补转分别授权。仅将待识别片段的 WAV 通过 HTTPS 送给供应商。Key 只用于当次操作，业务空间可选 | 单段请求设 20 秒预算。在线实时识别失败后，当本地模型可用时从该段切换至本地，后续本次录制保持本地。无本地引擎时只录音。在线补转出错停下供核对，不自动重发可能已计费的请求 |
| 仅录音 | 加密保存，无识别请求 | 课后可在任一允许访问的客户端补转 |

字幕为分段草稿。分段、模型冷启动、排队与网络时间都影响可见延迟。落后时优先处理最新片，再补空缺，早先返回的字幕不会让当前显示倒退。待转音频以加密文件为准，界面只保留近期文本。结束后给识别约 6.5 秒收尾，逾期取消，未完成的片段可再补。补转跳过已有文本、已复核与已排除的片段。归档前由教师复核。平台归档不上传原声，在线转录会将原声分段发到外部服务，两种授权不能互相替代。

新接点 `IClassroomLiveSink.TryOffer` 默认无接收方，仅预留片段、转录、缺口和时间线元数据。接收缓慢或失败不得影响写盘。没有实时助教常驻进程、全班画像采集、摄像头读取、语音命令、抽答、播报或自动联网查询。

## 3. 已完成的验证

证据保存在本机 `.codex-temp/evidence/ce-long-20261219/`。计时为本机测试结果。主机性能、输入内容和并行负载均影响数据。

| 测试 | 结果 | 核验依据 |
| --- | --- | --- |
| 真实本地引擎与加密录制 | 合成中文循环送入 5,400.123 秒，707 段均有非空草稿。重新打开后 172,803,936 字节逐一相等，时间线连续，含尾段。加速运行用时 122.434 秒 | `real-final.log`，真实识别引擎和模型，采集源为模拟流。回放限速防止压垮识别队列 |
| 在线端到端模拟 | 同等长度。707 次本机 HTTP 请求，逐次解析 WAV，将摘要作为模拟文字。重新解密后每段摘要匹配，音频总字节相符 | `mock-check.log` 验证分段、请求、响应归属和持久化。没有测试真实识别质量、额度、计费及公网延迟 |
| 墙钟短跑与快速积压 | 按时钟送入 90 秒音频，12/12 有文字，耗时 91.364 秒。快速写入 90 分钟数据后能补齐 707 段 | `paced-final.log`、`plain-check.log`。后者为模拟解码，覆盖积压和收尾 |
| 模型独立压力 | 相同引擎和模型限定 2 个逻辑处理器，12 句合成中文交替重放。5,400 秒、540 段，513 段有声均命中对应关键词，27 段静音无文字。启动 5.424 秒，耗时 244.848 秒，识别进程峰值 435.6 MiB，语音段提交后处理 P95 为 583 毫秒 | `model/packaged.json`。该数据来自 1.18 包的相同 worker 和同哈希模型。关键词命中不代表课堂字准确率。处理耗时不含等待切段、显示或联网 |
| 协议异常 | 本机管道模拟、本机 HTTP 各 900 个 6 秒段。覆盖权限、限流、服务异常、重定向、响应截断、取消等 | `protocol-check.log`、`tests/ClassroomRecognizerChecks.cs`。使用虚构密钥 |
| 故障与完整性 | 识别卡死、在线失败只请求一次、切换本地、慢订阅者、手工修订保护、重点标记、连续未索引片、中间缺片、到达 4 小时时裁尾 | `plain-check.log` 与 [长课探针](../tools/classecho_lab/LongRecordingProbe.cs)。时长上限用边界样本验证 |
| 界面和归档 | Windows 私有桌面，模拟麦克风、两账号、无权限、宽窄窗字幕、暂停与续录、补转、拔麦、强制结束进程后损坏主索引、错口令、公共机限制、篡改、归档丢回执、修订、授权与撤回。450 × 12 秒原声回放校验通过 | `ui-final/`、`desktop-teacher/` 及各自 `evidence.txt`。同源界面探针使用隔离服务和合成数据 |
| 包和平台 | 机房 454 项，教师 189 项，清单与包体校验通过。分别加载成品程序集，连续两次识别合成语音成功。测试编译后的空闲分界、回绕、录音锁定。后端隔离套件 86 项通过，浏览器桥接产生 13 项回执，两套设计规范零错误零警告 | `shipment.log`、`release-station.log`、`release-teacher.log`、`ce-tests.log`、`bridge19.log`、`lint-final.log`。新版重打包仅替换指南并重新编译入口，模型与引擎一致 |

## 4. 试点门槛

软件回归通过，可做本地试用。批量推广前必须分开记录每项环境、样本、机型、结论和失败位置。

1. 在实际教室低配 Windows 10 机上，用常用 USB 麦克风、U 盘、投影与课件同开，本地和获授权的真实在线服务各做完整 90 分钟课堂，再做 120 分钟余量。每分钟记录设备电平、写入进度、CPU、工作集、剩余空间、待转数量、字幕滞后和网络字节。检查第 30、60、89 分钟及最后一句。
2. 用已知时长参考输入，排除明确暂停，核验原声可逐段解密、无未标明缺口、无重叠、无持续漂移，重开后片段起止和标记一致。首次字幕延迟和稳定字幕延迟分开记录，建议稳态从发声结束到可见 P95 不超过 12 秒，正常网络下待转数量不应持续增长。任何遗留段都须能识别并补齐。
3. 用不同口音、回声、远距离、学生插话、英文术语和连续讲述作人工对照。记录字错误率、专名错误和关键问题完整度。遇到误识别保留人工修改路径。真实云端需核对区域、授权、费用、服务限额与重试记录，不能外发未获许可的课堂内容。
4. 注入断网、服务限流、写盘变慢、存储不足、USB 断开、系统锁定、强制关机及换账号。恢复后不得用假静音掩盖缺口、覆盖复核结果、把旧账号内容交给新账号或在取消后继续请求。线上同一版本只封存一次，撤销 AI 后新请求不得再读。
5. 真实课堂中出现原声损坏、越权访问、错误归档或未授权外发时立即暂停试点，保留加密原目录和必要的非敏感诊断信息。识别性能不够时选择「仅录音」后补转。旧版不承诺兼容新版的未完成录制，回退程序前先用当前版本校验、完成交接并备份整份实录。

## 5. 开发与复跑

外部客户端位于 `E:\Projects\ClassEcho`。已直接修改源码。[1.19 增量补丁](../tools/classecho_chromium/classecho-recording-1.19.patch) 仅用于有 1.18 基线的独立副本，已经过临时仓库应用并按换行归一化逐文件比对。当前源码无需重复应用。桌面外壳、构建和探针保留在 LanShare 仓库。构建要求沿用 1.18，另需课声的轻量模型目录及 sherpa-onnx 2.0.4 发行许可。

以仓库根目录为起点，PowerShell 下 `$base` 指原始 M6 ZIP，`$runtime` 指已验证的 1.18 安装包，`$out` 为新输出目录。脚本拒绝覆盖旧产物。以下只用本机合成语音和回环接口。

```powershell
$ce = 'E:/Projects/ClassEcho'
$station = Join-Path $out 'ClassEcho-1.19.0-x64.exe'
$teacher = Join-Path $out 'ClassEcho-Teacher-1.19.0-x64.zip'
python -B tools/classecho_chromium/build.py --base $base --runtime $runtime --out $station
python -B tools/classecho_chromium/build.py --teacher --base $base --out $teacher
python -B tools/classecho_chromium/verify.py $station
$case = ".codex-temp/evidence/ce-recording-$(Get-Date -Format yyyyMMdd-HHmmss)"
New-Item -ItemType Directory -Path $case
pwsh -NoProfile -File tools/classecho_lab/phase_c_speech.ps1 -Evidence $case
$pcm = Join-Path $case 'fixture.pcm'
python -B tools/classecho_lab/verify_recording_packages.py $station $teacher $pcm
python -B tools/classecho_lab/long_capture.py $ce $pcm
python -B tools/classecho_lab/long_capture.py $ce $pcm --bundle $station
python -B tools/classecho_lab/long_capture.py $ce $pcm --mock-cloud
python -B tools/classecho_lab/long_capture.py $ce $pcm --bundle $station --paced-seconds 90
python -B tools/classecho_lab/long_model/run.py $station "$case/local.json" --check-missing
python -B tools/classecho_lab/phase_b_desktop.py $ce "$case/desktop" --phase-c --bundle $teacher
venv/Scripts/python.exe tools/test_backend.py --pattern 'test_classecho*.py'
```

将 `--paced-seconds` 设为 5400 可按墙钟做 90 分钟合成送音。仍需另做实体麦克风测试。协议独立用例在 ClassEcho 根目录设置 `CE_LAB_BLOCKS=900` 和 `CE_LAB_CHUNK_MS=6000` 后运行 `.venv/Scripts/python.exe -B tests/test_classroom_recognizer.py`。测试不加载生产数据。
