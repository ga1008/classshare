# 课声 1.24.0 · 快捷键、助教声音与菜单响应

本轮提供 Windows x64 机房安装包和教师个人版。两份成品均在本机打包验收。线上平台、账号、课堂数据和现用安装目录未改动。

## 教师怎么用

1. 打开「设置 → 快捷键」。课堂连接和实时助教右上角也有键盘入口。默认 F1 开始聆听，再按 F1 提交识别。个人资料库未连接课堂时，默认使用本地示例。原新手指引改用 Shift+F1。
2. 点开始或结束旁的「更改」，按下一个键即可。选相同键为点按切换，选不同键则分别控制。绿字可用，橙字显示系统占用、翻页或媒体操作风险。更改中可以取消，直接关闭会询问是否将正在改的那一个键恢复为 F1。
3. 选音色、播报语言与语速，点「试音」。点「测试 AI 助手」试说「给大家十秒」，看识别结果并听回复。测试使用当前草稿，无需先保存。完成后点「保存」。测试仅读取示例，无抽答、发题、出勤或成绩写入。
4. 在助教演练或获准的课堂中按开始键，确认出现「在听」再说话。普通话指令在本机识别。默认保护投影内容，课堂外放要勾选「本机播报」。涉及真实题目与抽答仍需本人核对。在线转录时保持文字模式。

## 生效范围与失效处理

- 普通键盘和翻页笔走同一个单键入口。运行时无需 USB 识别、配对或上报设备标识。忽略按住重复、短时间回弹、错误结束键与组合键。保留录制用的 Ctrl+Alt 组合键。普通输入框内打字不触发字母快捷键。
- 助教前台支持 Windows 能传给该窗口的按键。已登录的教师可从课堂连接启动。资料库已连课堂、内置浏览器在平台页面时仅转发适用的独立功能键。浏览器保留 F11 全屏和 F12。系统保留键、未送到应用的硬件信号、被其他软件抢占的键不保证可用。
- 助教开启时，仅对已核验的 PowerPoint 幻灯放映窗口尝试注册指定按键。到达消息时再核对前台、时效与权限。离开放映即注销。主动选择翻页键会影响原翻页操作，建议保留这两个键。其他应用中不做全局采集。
- 内置青玉、松风。云舒、江流首次选择优先读取随包缓存，缓存缺失才尝试固定站点下载。只接收白名单音色，检查长度、摘要和解压边界。取消、失败、过期响应都不会替换为下载失败的音色。旧站未发布备用包时，请用完整安装包恢复本地缓存。
- [语音资源说明](../tools/classecho_chromium/voice-assets.md)列出了开源 Kokoro 模型、说话人配对、授权和制备过程。每个音色分别配中文和英文发声人。固定短句本地播放，动态计时只传音色编号、语言和秒数到独立进程。不会把识别原文、姓名和课堂内容交给播报进程。可用内存不足 1.5 GiB、预热未完成或超时均可使用同语种预制计时提示，具体秒数仍在界面显示。空闲 60 秒回收进程。
- 个人版按当前 Windows 用户保存偏好。公共电脑的课堂设置按教师标识分开保存，缺少标识时只在内存中保留。配置中只有两个键码、音色、语言和速度。设置写入先写临时文件再替换。锁屏、结束与换号清理会话内容，隐藏时不会弹出恢复按键提示。
- 原退出故障源于 WPF 关闭过程中再次执行 Close。助教、抽答、学生卡和测试窗改为立即清理内容，延迟确认是否仍需关闭。菜单的两处问题分别是旧组延迟收起，以及窄屏下顶部按钮换行。旧页面的兼容样式仅在平台顶层文档且旧规则存在时启用。

## 验收记录

| 范围 | 结果 |
| --- | --- |
| 窗口与键盘 | 隔离桌面通过 24 个子窗生命周期用例及试用时锁屏释放。覆盖单键 F1、分键 F8/F9、字母、数字、媒体键、辅助键、翻页冲突、按键抖动、输入保护、改绑中断、恢复确认、关闭后再次呼叫、教师偏好隔离。 |
| 端到端指令 | 合成音频经真实打包识别器转为「给大家十秒」。测试窗返回 10 秒，助教演练实际启动倒计时。松风、英文播报、1.25 倍速下的试音输出与双语预览 PCM 一致。 |
| 双语与低配 | 0.75、1、1.5 倍速经独立 SenseVoice 离线复听，逐字匹配分别为 75、78、73 条，每组 80 条。中文有同音字差异。热合成短计时约 0.98–1.30 秒，模拟阻塞约 1.58 秒回退。单核与低内存模拟、20 次并发争用、异常退出、超时和空闲回收通过。 |
| 下载 | 离线缓存可用时不访问网络。隔离回环服务验证成功下载、取消、重定向、过大响应和损坏数据。未访问正式下载端点。 |
| 教学回归 | 隔离的合成教师和学生、课堂授权、投影保护、课件 OCR、学情、复核、抽答和提醒回执通过。四类输入各 300 次释放。使用 1.19 客户端验证旧版无法读取含受保护区间的实录。 |
| 菜单 | 同版 WebView2 159.0.4402.70、真实管理页模板、本地数据和正式 CSS。六次切换旧版均有二次跳位，收合中位数 200.5 毫秒。兼容路径与新样式均为 8 毫秒、零跳位。1024 和 1280 宽时页头由 101 和 105 降至 57 像素。18 项导航回归、两种布局与两种动效模式共 84 次尺寸检查通过。这一数据度量布局收合延迟。 |
| 成品 | EXE 469 项、ZIP 204 项清单和摘要核对通过。每版连续 60 轮变长音频转录，识别进程均无异常重启。实际运行两个入口的语音子进程，两种内置音色分别输出中英文计时音频。 |

测试麦克风由合成 PCM 驱动，播放端收集音频字节。未在教室使用实体翻页笔逐键试按、实录现场语音、人工评定扬声器音质或执行 Windows 10 整机覆盖安装。未对真实课堂下发操作。长时间实录沿用既有回归，本轮未重跑整节 90 分钟课。

## 构建与复验

客户端原生源码独立于 LanShare。以 [1.23 基线](classecho-assistant-1.23.md)为起点，在客户端副本中应用 [1.24 增量](../tools/classecho_chromium/classecho-shortcuts-1.24.0.patch)。从 1.21 起依次应用五份增量后，122 个文件经换行规范化与本机源码一致。按语音资源说明准备 vendor/voice，使用现有 build.py 分别制作机房包与教师包。无需数据库迁移，回退时保留数据目录和实录加密材料。

```powershell
$ce = 'E:/Projects/ClassEcho'
$dir = "$ce/release/ClassEcho-1.24.0"
$zip = "$dir/ClassEcho-Teacher-1.24.0-x64.zip"
$exe = "$dir/ClassEcho-1.24.0-x64.exe"
$evidence = ".codex-temp/evidence/ce-124-$([guid]::NewGuid().ToString('N'))"
New-Item -ItemType Directory -Path $evidence | Out-Null
powershell -NoProfile -File tools/classecho_lab/phase_c_speech.ps1 -Evidence $evidence
python -B tools/classecho_lab/assistant_keys.py $ce $zip "$evidence/keys"
python -B tools/classecho_lab/window_lifecycle.py $ce --lock
python -B tools/classecho_lab/voice_assets.py $ce
python -B tools/classecho_lab/assistant_synthesis.py $ce --idle
python -B tools/classecho_lab/assistant_r3.py $ce --legacy "$ce/release/ClassEcho-1.19.0/ClassEcho-Teacher-1.19.0-x64.zip"
python -B tools/classecho_lab/phase_b_desktop.py $ce "$evidence/record" --phase-c --bundle $zip
python -B tools/classecho_lab/phase_b_desktop.py $ce "$evidence/draw" --draw
python -B tools/classecho_lab/menu_webview.py --engine "$env:LOCALAPPDATA/Programs/ClassEchoStudy/current/Chromium"
python -B tools/classecho_chromium/verify.py $exe
python -B tools/classecho_lab/verify_recording_packages.py $exe $zip "$evidence/fixture.pcm" --stress
```

| 文件 | 字节 | SHA-256 |
| --- | ---: | --- |
| ClassEcho-1.24.0-x64.exe | 700766107 | `ece01c7a476a1257dfa6e7d86c69b538e4e1d67fb4da67c8ea9c06d9cbc1e0da` |
| ClassEcho-Teacher-1.24.0-x64.zip | 244849097 | `c619b78b50f217a0f6bd560e7a38d3d5f86e69c9bb60327ad7ff54d4636dae71` |
