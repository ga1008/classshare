# LanShare 备份、发布与恢复

管理程序独立于业务容器。主机使用 Linux、Python 3.12、systemd、Docker Compose 和 PostgreSQL 16。每次改变主机脚本都要先更新控制器，再进行下一次业务发布。主机安装只接收清单内的运维文件，运行 Linux 隔离自检、校验定时器，切换版本后核对哈希目录和告警状态。没有应用代码变更时无需停止教师和学生服务。

```powershell
powershell -NoProfile -File deployment/deploy_remote.ps1 -OperationsOnly -DryRun
powershell -NoProfile -File deployment/deploy_remote.ps1 -OperationsOnly
```

首次安装后运行 `systemctl start lanshare-backup@daily.service`。先查看恢复结果，再进行应用发布。常规 PostgreSQL 发布仍须使用受保护的干净源、匹配的原生演练报告与转储，先 DryRun，再带 `-QuiesceForMigration -MigrationReport ... -MigrationBackup ...` 发布。禁止跳过备份、健康检查或将生产库用作测试夹具。静态资源、游戏、证书和原生数据库的既有验收仍需执行。

## 运行与值守

| 操作 | 入口 |
| --- | --- |
| 查看恢复点、保留项和候选项 | `lanshare-ops list` |
| 只检查指定恢复点的内容 | `lanshare-ops verify ID` |
| 立即备份和演练 | `systemctl start lanshare-backup@daily.service` |
| 再次验证待处理的数据库、轮换和按需清缓存 | `systemctl start lanshare-backup@maintain.service` |
| 保留特定恢复点，或解除手动保留 | `lanshare-ops pin ID`、`lanshare-ops unpin ID` |
| 告警与回执 | `lanshare-ops monitor`、`journalctl -t lanshare-ops` |
| 排查故障 | `journalctl -u lanshare-backup@daily.service -u lanshare-backup@maintain.service` |
| 检查定时器 | `systemctl list-timers 'lanshare-*'` |

* 每天主机时间 03:15 起增加不超过两分钟随机延时，错过后补跑。每两小时复核待处理任务。每五分钟监测根盘空间、inode、最近一次验证成功的日备及异常状态。后台使用低 I/O 优先级，限制 CPU、内存，和应用发布共用互斥锁。排队最长 30 分钟。命令行冲突返回 75。
* 75%、85%、90% 分别提示、告警、紧急告警，可用空间不足 7、5、3 GiB 也会升级。状态改变立即报告，持续异常六小时重报。管理员可在日志、登录提示、`/var/backups/lanshare-managed/status.json` 查看。可选的 `/etc/lanshare-backup/notify` 必须是 root 拥有且组和其他人不可写的可执行文件，通过标准输入接收 JSON，限时 15 秒。未配置时不会对外发送。
* 维护任务按压力保留最多 512 MB 或尽量清空可重建的 Docker 构建缓存。回滚镜像只按已退休恢复点登记的精确标签和镜像 ID 清理，跳过正在使用的镜像。永远不执行 volume prune。容量不足时拒绝新写入并报警，不靠删除最后的可用恢复点抢救空间。

## 备份与轮换

中央目录 `/var/backups/lanshare-managed` 权限 0700。根目录的 catalog.json 保存状态和校验凭据。points 保存文件清单、回滚日志及日备数据库。发布的代码和停写数据库可分布在 `/var/backups/lanshare-releases/<发布标识>/cutover`，默认路径会自动分配。使用已有目录时其父目录和自身必须为 root 所有且权限 0700。保留历史索引 `/var/backups/lanshare-retained/restore-points.txt` 及所有早期恢复链。未登记旧包仅展示。历史恢复索引不会被定时器改写。

每日和应用发布分开计数。每天的逻辑转储与文件采集有时间差，清单记录采集时间。发布备份在写服务全部停下后取得。数据库始终用完整 pg_dump，每份在限额、无网络、无生产挂载的新 PostgreSQL 实例中用 ON_ERROR_STOP 恢复，并检查三张核心表和无效索引。正常退出清理临时实例及其匿名卷。异常断电时先核对 `docker ps -a --filter label=lanshare.test`、日志和挂载，切勿批删卷。

用户文件、账户配置、证书和小游戏删除登记按完整路径清单存档。排除原始 PostgreSQL 目录、其转储目录和 data/tmp。重用内容地址相同的压缩对象，每周日重新读取源内容，其余时间使用设备、inode、大小、纳秒时间和权限等判断未变文件。历史 12 月 11 日全量包有固定摘要，基准文件和新对象共同构成可直接还原的快照，不依赖中间日备。新的空白主机没有旧包时使用完整对象库。不得单独删除基准包、base-index.json、objects 或历史增量包。

只在通过发布健康检查和恢复演练后跨目录轮换。默认分别保留最近两个已验证发布点、两个日备点。签名清单、文件恢复清单、KEEP、.keep 或手动保留均受保护。删除前核验所有保留点的 SHA-256 和引用，核对真实路径、设备与 inode、硬链接、挂载、文件句柄。中断后根据 retiring 清单继续。未知、失败、回退资料保留待查。出现校验冲突时先调查，不要手工删目录或修改 catalog.json。

## 还原与故障处理

1. 用 `lanshare-ops list` 选定 ID，检查 phase、proof、时间和预期版本。先执行 `lanshare-ops verify ID`。导出使用 `lanshare-ops restore ID --destination /受保护的独立盘/全新目录`。父目录应归 root 所有且不对不可信用户开放，预留还原数据及至少 3 GiB 余量。目标必须不存在。命令不连接生产库，不覆盖正式目录。
2. 确认无 INCOMPLETE 且 recovery.json 完整。files 下的目录按清单重建，重新校验普通文件、还原硬链接与符号链接。保留符号链接时不要跟随其外部运行时目标。备份含个人数据、配置和密钥，外存应加密、限制访问，独立校验并定期演练。未经指定目标和凭据，不会自动外传。
3. SQL 只可恢复到独立空实例。使用与源版本兼容的 PostgreSQL、`psql -X -v ON_ERROR_STOP=1`，同时检查解压退出状态、表、索引、用户与附件引用。发布点的 code 包为变更前代码，rollback.json 含旧配置及文件哈希。对照窗口内新增提交与小游戏删除登记，严禁直接覆盖现有数据库、配置或删除登记。切回前另行保全故障现场、确认恢复时点和丢写风险。
4. 迁移开始前的失败自动按日志撤回本次文件、环境标记、镜像标签，并重启原先运行的写容器。并发修改或校验异常时停止覆盖。断电时先核实没有部署进程，再对遗留 building 或 stopping 执行 `lanshare-ops fail ID`。迁移已开始则保留现场并标记 intervention，停止轮换及后续发布。先判断有无新写入，核实迁移与版本兼容性。
5. 已修复新版本并核准健康、数据和业务验收后执行 `lanshare-ops accept ID`，再运行维护服务。若人工恢复了旧版本并核准数据库和文件一致性，使用 `lanshare-ops confirm-recovery ID --confirm 旧版本号`。这条命令只在健康和原镜像身份匹配时解除阻塞。控制器从不自动往生产库回灌 SQL。
6. 需要撤销主机控制器更新时，暂停三个定时器，等备份和发布完成，检查上一个受信任版本及 catalog 版本兼容性，再从保留的主机版本目录执行 install.sh。恢复后再次执行监测、清单和工具自检。不要回退备份目录。
