# 课声 Windows 安装包的发布和保留

自 2026 年 12 月 22 日起，使用 `tools/classecho_chromium/publish_release.py` 发布。每次完成一版发布后，服务器保留版本号最大的两个完整版本。每版包括机房安装包 `ClassEcho-X.Y.Z-x64.exe` 和教师便携包 `ClassEcho-Teacher-X.Y.Z-x64.zip`。按三段整数比较，如 1.26.10 晚于 1.26.9。已有 1.27.0 和 1.29.0 时，下一次完整发布 1.29.1 后保留 1.29.0 和 1.29.1。

## 发布步骤

只对已经核准发布并通过 `verify.py` 和 `verify_recording_packages.py` 的成品执行。下面的 PowerShell 命令从仓库根目录运行，`$version` 填入实际要发布的版本号。

```powershell
$server = $env:LANSHARE_DEPLOY_HOST
if (-not $server) { $server = (Get-Content -LiteralPath .deploy_tmp/remote-host.txt -Raw).Trim() }
$connection = @('--host', "root@$server", '--identity', "$env:USERPROFILE\.ssh\lanshare_deploy_rsa")
$release = "E:\Projects\ClassEcho\release\ClassEcho-$version"
python -B tools/classecho_chromium/publish_release.py @connection "$release\ClassEcho-$version-x64.exe" "$release\ClassEcho-Teacher-$version-x64.zip"
```

也可沿用原来的单文件命令，机房版和教师版顺序不限。第一个包上传后仅核对自身下载，报告中的 `pending` 表示仍缺另一包。两包齐全后自动轮换。不要把单条下载路径视为整版成功，需检查退出码为 0、`keep` 包含目标版本且该版不在 `pending` 中，再发布下载通知。重复运行相同命令会复用已上传的同一成品，拒绝用不同字节覆盖同一版本。手工复制到静态卷不会触发发布工具。

## 本地备份与线上检查

- Windows 独立备份位于 `E:\ClassEcho-Backups\releases\ClassEcho-X.Y.Z\`，可用 `--backup-root` 指定其他独立目录。保留成品、SHA-256 校验文件以及可取得的构建文件清单。原构建目录保持不变，备份不随线上版本轮换。此前的 1.26.x 归档仍在 `E:\ClassEcho-Backups\20261222-1.26.x\`。
- 每次上传前先核对构建摘要并建立独立副本。轮换前重新读取服务器文件和本地备份，缺少旧成品时从原下载地址补齐并校验。检查保留版本的公网 HTTPS 首尾各 64 KiB，要求分段下载返回 206 且内容与备份一致。
- 下架前检查下载占用，在静态发布锁内复核文件身份和保留清单。只处理独占 SHA-256 目录下严格匹配的旧版文件及其空目录。共享站点资源、业务数据、数据库和其他下载不参与。下架后再次检查保留版本。已下架链接不能用于新的下载或重新发起断点续传。

## 失败恢复

缺包时补传对应文件。若备份或校验失败、并发发布导致清单变化、旧包仍被读取，先保留旧版，待问题解决后用原命令重试，或用以下命令继续轮换。该命令不会上传新版本，仍会执行符合规则的下架操作。

```powershell
python -B tools/classecho_chromium/publish_release.py @connection --sync --release-root E:\Projects\ClassEcho\release
```

若中断发生在清理中途，重试将根据现存文件重新计算。清理后的下载复检失败时，先排查网络和保留版本，已归档的旧包仍可从本地获取。工具不创建后台清理任务，不自动清除本地归档。
