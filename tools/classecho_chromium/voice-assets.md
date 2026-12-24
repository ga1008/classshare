# ClassEcho 双语语音资源

课堂短提示默认使用本地合成语音。每组离线音色分别选用中文和美国英语说话人。前四组试音连读两种语言，其余提示和新增四组试音跟随教师的语言选择。联网语音、使用入口及验证范围见 [1.38.0 说明](../../docs/classecho-voices-1.38.md)。

| 音色 | 内部 ID | 中文说话人 | 英文说话人 | 使用方式 |
| --- | --- | --- | --- | --- |
| 青玉 | jade | 47 zf_xiaoxiao | 3 af_heart | 内置 |
| 松风 | pine | 50 zm_yunxi | 16 am_michael | 内置 |
| 云舒 | cloud | 45 zf_xiaobei | 2 af_bella | 首选机内缓存，缺失时从平台下载 |
| 江流 | river | 49 zm_yunjian | 14 am_fenrir | 首选机内缓存，缺失时从平台下载 |
| 柳音 | willow | 46 zf_xiaoni | 9 af_sarah | 内置向量，本机按需合成 |
| 远山 | peak | 51 zm_yunxia | 12 am_echo | 内置向量，本机按需合成 |
| 晨曦 | dawn | 48 zf_xiaoyi | 7 af_nova | 内置向量，本机按需合成 |
| 海澜 | ocean | 52 zm_yunyang | 17 am_onyx | 内置向量，本机按需合成 |

1.38.0 增加最后四个向量对。使用同一份已校验的模型压缩包，重新执行下文的制备命令即可。江流仍然用原包的 14 号向量，只校正表中英文名称。

## 来源与许可

[Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) 模型卡标注 Apache-2.0。
[原始音色表](https://huggingface.co/hexgrad/Kokoro-82M/blob/main/VOICES.md) 和
[sherpa-onnx 对照表](https://k2-fsa.github.io/sherpa/onnx/tts/pretrained_models/kokoro.html) 用于确定说话人。
制备脚本只接收 [Kokoro 多语种 v1.0 INT8 官方包](https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/kokoro-int8-multi-lang-v1_0.tar.bz2)，
其 SHA-256 为 `72c347230107ef8a31098ec4d468a605244beef5f1ed00db97efa13518800653`。
安装包带有原始许可 `notices/Kokoro-Apache-2.0.txt` 及改动说明 `notices/Kokoro-source.txt`。

保留共享 ONNX 推理图与原权重，只修改说话人数量和索引元数据，将每个音色的中文、英文向量分别映射到 0、1。
加载词典、标记表与数字规则，复用原引擎的 sherpa-onnx 2.0.4 及 ONNX Runtime。
包中没有增加第二份运行时、eSpeak 数据或在线语音 SDK。部署核对以 [voice.py](voice.py) 中的模型、动态库和文件摘要为准。

## 构建与更新

在仓库根目录运行。保留官方压缩包作为可重复的构建输入。模型和验证专用识别包均在客户端仓库外的本地资源目录中管理。

```powershell
$client = 'E:/Projects/ClassEcho'
$voice = Join-Path $client 'vendor/voice'
New-Item -ItemType Directory -Path $voice -Force | Out-Null
$file = Join-Path $voice 'kokoro-int8-multi-lang-v1_0.tar.bz2'
if (-not (Test-Path -LiteralPath $file)) {
    Invoke-WebRequest 'https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/kokoro-int8-multi-lang-v1_0.tar.bz2' -OutFile $file
}
python -B tools/classecho_chromium/voice_prepare.py $file $voice
```

- [voice_prepare.py](voice_prepare.py) 在校验整包后只读取指定成员。若本地文件与当前版本不同，使用新的空目录制备并复核。构建进程不联网。
- [voice_render.py](voice_render.py) 记录了正式话术、模型参数、重采样和 PCM 封装。仅更新话术时才需要用 ClassEcho 构建环境重新合成。日常构建直接使用已核验的 `voice_prompts/*.gz`，避免不同处理器的舍入差异。
- 音频缓存文件以 ASCII `CEVOX001` 开始。后面依次为中英试音、9 条中文和 9 条英文提示。每段为小端 uint32 字节长度和 16 kHz、单声道、16 位小端 PCM。教师自由输入、课件、学生姓名及识别结果不能作为缓存键或播报内容。
- 平台 `static/classecho/voicepacks/` 中每个可选包是一个 gzip 数据流，依次含 1,044,480 字节向量和该音色的完整音频缓存。未使用文件路径或压缩包内文件名。文件名以 SHA-256 前 12 位区分版本，客户端核对整包及两个解压结果的完整摘要。更新时同时维护 `voice.py`、`NeuralVoice.cs` 与 `NeuralVoicePrompts.cs` 的长度和摘要。
- 选用额外音色时，先读取安装目录中的同版缓存。缺失或损坏才向平台 HTTPS 路径请求对应文件，不携带课堂信息、登录凭据或 Cookie，拒绝重定向。按当前 Windows 用户安装到 ClassEcho 数据目录内的 `voices/v1`。校验异常时允许重选恢复。未发布平台静态资源时，完整安装包仍可离线使用四种音色。
- 校验过的固定提示可直接播放。动态计时在单独的本机子进程中合成，限时内未能生成时使用同语种固定计时提示。模型预热和动态生成耗时须单独测量。
- 1.39 起，本机提示、例子与本次授权的课堂回答通过同一子进程按段合成。动态文本和音频不写入提示音缓存。回答合成失败时退出朗读并保留可用文字。

## 隔离验证

```powershell
python -B tools/classecho_lab/voice_assets.py E:/Projects/ClassEcho
$client = 'E:/Projects/ClassEcho'
$asr = Join-Path $client 'vendor/voice/verification/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2'
& "$client/.venv/Scripts/python.exe" -B tools/classecho_lab/voice_intelligibility.py $client --asr $asr
```

第二项使用 [独立 SenseVoice 验证包](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2)，
脚本校验摘要，验证包不纳入发行。两项均不打开真实音频设备。网络异常由回环 HTTP 夹具注入，不访问正式服务。

原四组音色验证了 8 次并发离线安装、断网缓存、4 音色双语 80 种提示组合、损坏恢复、取消、重定向、超长和错误内容拒绝。中英文共用同一试音，共 76 段不同的音频。
使用实际 C# 调速路径输出，再离线识别并忽略大小写、空白与标点，0.75 倍速逐字匹配 75/80，常速 78/80，1.5 倍速 73/80。合计 226/240。中文试音 9/12，英文试音 12/12，中文偏差为“主教”和“声影”等同音字。该结果仅描述机器复听，教室扬声器、实际噪声和听感还需真人验收。
