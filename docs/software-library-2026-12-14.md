# 辅助工具库

## 使用

教师在「资源中心 → 教学资源 → 辅助工具」打开 `/manage/library/tools`，选择安装包，填写名称、版本、适用系统、介绍和可选的安装说明。默认私有，保存后可编辑资料、调整范围或撤下条目。不同版本的二进制文件分别保存，发布新版后可将旧版改为私有，避免旧链接意外指向另一份安装包。

学生从「学习 → 辅助工具」或首页快捷卡片打开 `/tools`。师生都可按系统筛选，搜索名称、版本、文件名、介绍或教师。详情页可核对发布教师、安装说明、文件大小与 SHA-256。教师复制的分享链接使用 `/tools?tool=<id>`，链接本身不授予下载权限。

| 范围 | 可见条件 |
| --- | --- |
| 私有 | 拥有者，沿用平台超级管理员读取规则 |
| 班级 | 一个或多个有效班级的学生和授课教师，含合班关联 |
| 系部 | 学校代码和规范化系部匹配 |
| 学院 | 学校代码和学院匹配 |
| 学校 | 学校代码匹配 |
| 公开 | 平台已登录师生 |

组织选项从教师有效身份生成，提交时重查。拥有者始终可管理自己的条目。其他教师即使能看也不能代改。学生不接收班级名单或管理凭据。撤回共享后，新请求和断点续传都会重查权限，无法撤回已经交给接收者的字节。

## 文件与权限

- SQLite 和 PostgreSQL 在应用启动时增量创建 `software_tools`、`software_tool_classes` 和 `software_uploads`。同步部署应用、模板和构建资源。服务端分片请求体上限须容纳平台的 5 MiB 分片。多实例须共用全局文件库和上传暂存目录。
- 一个教师对一份 SHA-256 只有一个条目。不同教师引用同一物理文件，分别保存名称、说明、版本、文件名、所属身份和授权。只有对当前可读的非私有介绍才会自动预填，授权不随副本复制。并发首次上传可能各自产生临时分片，最终通过全局内容寻址存储合并。
- 浏览器用 Worker 每次读取 2 MiB，计算 SHA-256 和绑定账号挑战的文件证明。服务器用原文件逐块复算。正确证明可跳过上传，单独知道摘要不能取得副本。首次上传或证明失败时按服务器回执顺序续传，每个工作进程最多同时接收 4 个分片、执行 2 项文件校验。重复保存同一请求返回已有条目，不同表单冲突或旧修订覆盖返回 409。
- 上传票据按教师隔离，每人最多 10 个未发布文件，沿用平台 24 小时分片期限。未完成文件可重选原件续传或主动放弃。启动及新上传前分批回收过期票据和对应临时文件。校验完成的票据和正式条目都计入全局引用。删除、过期和放弃不会直接删除共享库中的文件，孤立内容沿用平台全局回收策略。
- 下载按条目 ID 鉴权并执行平台下载大小限制，强制以附件返回。哈希用于核对文件一致性，不能证明软件安全。没有自动安装、自动运行、杀毒或代码签名背书。发布 ClassEcho 前应核对发行来源及安装包签名。当前没有预装任何真实软件。

## 后续教室分发

已实现的在线接口如下。请求使用现有平台登录会话。

| 请求 | 用途 |
| --- | --- |
| GET /api/software-tools | 可见列表，支持 q、platform、mine、page，先鉴权再分页 |
| GET /api/software-tools/{id} | 详情、文件名、长度、摘要、修订号、下载地址及限制 |
| HEAD 或 GET /api/software-tools/{id}/download | 重新授权，提供 ETag、单段 Range 和 If-Range |
| GET /api/software-tools/challenge，POST /api/software-tools/prepare | 教师获取挑战、核对证明和查询续传位置 |
| PUT /api/software-tools/uploads/{id}?offset=… | 按已确认偏移追加一个二进制分片 |
| POST /api/software-tools/uploads/{id}/complete，DELETE /api/software-tools/uploads/{id} | 完成校验或放弃暂存 |
| POST /api/software-tools，PATCH 或 DELETE /api/software-tools/{id} | 创建副本、修改或撤下，修改和删除须带 revision |

后续可由 ClassEcho 教师端为按需下载的安装包提供一份临时局域网缓存。学生端先向平台申请绑定设备、用户、课堂场次、条目修订、哈希、长度及短有效期的授权，教师机验证后才传文件。客户端逐段续传并核对最终 SHA-256。缓存失效、设备不可达时回到鉴权下载，撤销授权后拒绝新传输。平台记录授权和完成回执，不接收第二份安装包。当前尚未启用局域网发现、票据签发或终端互传。

## 隔离复验

在项目根目录使用项目 Python 环境，测试只生成合成账号及不可执行的示例字节。测试脚本将可重建数据放在专属临时目录，结束后关闭服务、连接与临时实例，证据单独保留。

```powershell
npm run build
venv/Scripts/python.exe tools/test_backend.py --pattern test_software_library.py
venv/Scripts/python.exe -m tools.software_library_probe .codex-temp/evidence/software-library-recheck
venv/Scripts/python.exe -m tools.software_library_probe .codex-temp/evidence/software-library-recheck --postgres
```

浏览器演练使用正式静态构建、隔离 SQLite 和本机回环服务，替换登录身份、外部网络及剪贴板。原生 PostgreSQL 验证使用独立临时集群与最小依赖表，覆盖并发保存、分页权限读取和引用回收边界。上述测试不代表实际机房吞吐量。回滚应用时可保留新增表和文件，避免丢失已经发布的资料或破坏其他模块的共享引用。
