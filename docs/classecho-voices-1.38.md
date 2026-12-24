# ClassEcho 1.38.0 助教声音

## Windows x64 下载

| 版本 | 适用场景 | SHA-256 |
| --- | --- | --- |
| [教师便携版 ZIP](https://guardianangel.net.cn/static/assets/26cf55518c156fb47c62925f5d5324ce53cd6fe9f54d1d2f5ea715d46ebd01bd/ClassEcho-Teacher-1.38.0-x64.zip) | 个人电脑，解压后使用 | `26cf55518c156fb47c62925f5d5324ce53cd6fe9f54d1d2f5ea715d46ebd01bd` |
| [机房安装版 EXE](https://guardianangel.net.cn/static/assets/a521f273b64ec5b5eed036bef0336d9270019d8d1dc1e74fed8d2600eb8e22f4/ClassEcho-1.38.0-x64.exe) | 公共设备，交由管理员部署 | `a521f273b64ec5b5eed036bef0336d9270019d8d1dc1e74fed8d2600eb8e22f4` |

安装程序未签名。请先用 PowerShell 的 `Get-FileHash -Algorithm SHA256` 核对完整文件。遇到系统安全策略拦截，请联系管理员。设备更新前先保存录制内容并退出课声。

## 教师快速试用

在「课堂连接」或「实时助教」点键盘图标。教师个人版也可以从「设置 → 快捷键」进入。在「语音来源」里选服务，按声线筛选，选好音色、语言和语速后点「试音」。试音使用当前草稿，点「保存」才应用。进入教室后先在设备检查里确认扬声器，再打开「本机播报」。请告诉听众这是 AI 合成语音。

| 来源 | 音色 | 使用条件 |
| --- | --- | --- |
| 本机离线 | 青玉、松风、云舒、江流、柳音、远山、晨曦、海澜 | 不需要密钥。前四组试音中英连读，后四组按所选语言在本机合成 |
| 豆包 2.0 | Vivi、云舟、小何、小天、温柔淑女、活力小哥、亲切女声、刘飞 | [火山引擎语音 API Key](https://console.volcengine.com/speech/new/setting/apikeys?projectName=default)，需要相应的语音合成权限 |
| GPT 实时 | Marin、Cedar、Alloy、Ash、Ballad、Coral、Echo、Sage、Shimmer、Verse | [OpenAI API Key](https://platform.openai.com/api-keys)，需要相应的 Realtime 模型权限 |

中文课堂可先对比「柳音」与「远山」，联网后用同一句话试「小何」和「云舟」。GPT 可先比较 Marin 与 Cedar。声线筛选是听感分组，尤其 GPT 的分组由本客户端标注。语速范围 0.75 至 1.50 倍。云端可选自然交流、温和鼓励、清晰讲解、轻快活泼。实际表现取决于模型、文本与语言。

联网请求可能计费。请在私屏填写所选服务的专用 API Key。切换来源会清掉草稿中的密钥。密钥仅在本次个人应用进程或公共设备的当前教师会话内使用，偏好文件只存音色 ID、说话方式、语速、语言和原快捷键。关闭后重新进入需要重新填写。点密钥旁清除按钮后保存即可停用该密钥。试音始终重新请求，服务失败会说明原因。要快速恢复离线使用，选择「本机离线 → 青玉或松风」并保存。

## 调研与工程取舍

- [豆包 2.0 接口](https://docs.volcengine.com/docs/doubao-voice/unidirectional-streaming-text-to-speech-http?lang=zh)与[音色表](https://docs.volcengine.com/docs/doubao-voice/tone-list-3?lang=zh)支持对短句设置语言、语速和语气。使用新版语音控制台的 `X-Api-Key` 和 `seed-tts-2.0`，按 [HTTP Chunked 事件定义](https://docs.volcengine.com/docs/doubao-voice/http-chunked-sse-unidirectional-streaming-v3?lang=zh)处理跨块和粘连的 JSON，收到完成状态才接受音频。
- [OpenAI 语音合成指南](https://developers.openai.com/api/docs/guides/text-to-speech)已给出旧 Speech 模型的停用日期 2027 年 1 月 6 日。采用 [GPT-Realtime-2.1 mini](https://developers.openai.com/api/docs/models/gpt-realtime-2.1-mini) 与 [Realtime 会话接口](https://developers.openai.com/api/docs/guides/realtime-conversations)。每次生成独立短句，禁止工具和历史上下文进入请求，不接入麦克风。只在收到完整音频、完成状态，以及与目标短句一致的最终转写后播放。比对忽略大小写、空白与标点。读词变体也可能触发回退，转写一致不能证明发音绝对准确。
- [Claude 应用内语音](https://support.claude.com/en/articles/11101966-use-voice-mode)有多种选项。在 [Claude 公开 API](https://platform.claude.com/docs/en/api/overview) 中未核实能直接调用同款音色的接口，本版没有 Claude 音色入口。
- 各服务只接收固定短句、1 至 600 的计时秒数及合成参数。私屏回答、学生信息、录音、课堂指令、课件和试题均不会进入这条合成链路。原来的文字咨询、在线转录和课堂许可保持独立。保留原有教师选择扬声器、录制保护、重新核对设备、按键打断、锁屏停播和重播不执行指令的逻辑。不改服务端、数据库、发布配置或共享样式。
- 云端按流接收，短句完整校验后才交给原有播放器，不边收边放。原始音频上限 9 秒，消息总量限制 1 MiB。统一转换到单声道 16 kHz，GPT 沿用本地保调变速。实时课堂的未缓存云端请求最多等约 1.85 秒，超时后直接播本地固定提示。试音允许约 7.6 秒。错误后 15 秒内课堂优先用本地提示，手动试音可立即重试。每个密钥会话最多缓存 12 条固定短句，不缓存云端计时或试音。限制为同时最多两个云端请求，播放设备保持单路。计时以屏幕为准。
- [本地音色清单与制备步骤](../tools/classecho_chromium/voice-assets.md)记录了模型、索引与校验。新增的四组语音共享原生引擎，按需加载，使用独立子进程，只传语言、固定话术编号或秒数。只在当前引擎会话缓存固定短句，保持 60 秒空闲释放、低内存和录制过载保护。忙时使用同类内置音色。原有四组优先使用已核验的固定片段。

## 本地验证

| 验证 | 结果及边界 |
| --- | --- |
| 语音协议 | 26 个唯一 ID，18 种联网音色 × 2 种语言 × 3 档语速 × 4 种语气 × 10 条提示，共 4,320 种请求构造。覆盖截断、异常状态、超限、错误转写、旧版偏好、密钥隔离、缓存、失败回退及冷却。HTTP 与 WebSocket 均由回环服务应答 |
| 本地资源 | 前四组离线安装与 80 种组合通过。新四组真实引擎加载通过，240 次流程使用已有片段代替声码器输出。未试听四组新音色 |
| 桌面交互 | 隔离桌面使用正式 WPF 控件，验证来源切换、筛选、密钥清除、重启后无密钥、试听、演练、实时助教默认关闭、重播、停播、窄窗口与两倍缩放。40 次中断测试均无迟到输出，模拟服务观测取消的 P95 为 110 毫秒，非声卡延迟 |
| 安装包 | 教师版 209 个条目、机房版 473 个条目均逐项核验，配套主机和扩展复算 SHA-256。两版在既有识别样本上测试 6 种变化，转写与基准一致。静音无文字。这部分只检验输入识别 |
| 平台回归 | 发布工作树中 224 项课声测试和 1 项平台路由快照均通过，无跳过。包括 Windows 互操作和新增的 34 个课声 HTTP 接口。未访问业务库。两套 DESIGN 规范均 0 错误 0 警告，LQ 模块记录一致。平台源码审计 679 个文件、230 个模板、6,379 条记录，已有 chat_workspace 模板登记差异保留，全站验收仍为 pending |

尚未验证真实服务账号、可用区、扣费、互联网延迟、真人听感、实体教室外放和连续课程。未调用付费云端服务。本地目录 `E:/Projects/ClassEcho/release/ClassEcho-1.38.0/` 提供教师版 ZIP 和机房版 EXE。从上个公开版本 1.29.0 升级时，先部署配套服务端，再更新客户端。若需回退，请先切回旧版支持的本地音色并保存，保留本机录制和课程资料。

## 复现

外部 Windows 源码已改在 `E:/Projects/ClassEcho`，随仓库保存[相对 1.37.0 工作区的补丁](../tools/classecho_chromium/classecho-voices-1.38.0.patch)。13 个文件在隔离副本上正反应用后逐个比对，均与对应原件一致。已更新的目录无需重复应用。旧工作区按本地音色制备说明重建四份向量后再构建。验证环境需要 Python 的 aiohttp、Windows .NET Framework 4.8 和原 ClassEcho 构建依赖。

```powershell
$client = 'E:/Projects/ClassEcho'
$dist = "$client/release/ClassEcho-1.38.0"
$evidence = ".codex-temp/evidence/ce138-recheck-$([guid]::NewGuid().ToString('N'))"
python -B tools/classecho_lab/assistant_voices.py $client "$evidence/ui"
python -B tools/classecho_lab/voice_assets.py $client
python -B tools/classecho_chromium/verify.py "$dist/ClassEcho-1.38.0-x64.exe"
python -B tools/classecho_lab/verify_recording_packages.py "$dist/ClassEcho-1.38.0-x64.exe" "$dist/ClassEcho-Teacher-1.38.0-x64.zip" ".codex-temp/evidence/ce137/fixture.pcm" --recognition-only --input-variants
$env:LANSHARE_ASSISTANT_INSIGHTS_CLIENT = $client
venv/Scripts/python.exe -B tools/test_backend.py --pattern 'test_classecho*.py' --report "$evidence/backend.json"
```

功能验收记录在 `.codex-temp/evidence/ce138-voices`，发布复核记录在 `.codex-temp/evidence/ce138-live`。核对 acceptance、source-patch.json、release.json、station.log、packages.log、backend.json、insights.json、summary-ui.json 及两份设计检查日志。
