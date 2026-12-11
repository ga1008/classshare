# 传输基线快照（WP-11）

> 本文件是**测量方法 + 基线记录位**，不是结论。任何"优化有效"的说法都必须能在这里找到改前/改后的同一指标。
> 生产约束：2 vCPU / 4 GB / 70 GB / **6 Mbps 出网** / 单 worker / 100–200 并发。

---

## 1. 为什么必须先测

`E:\LanShare-LSC-Lab` 的第二轮报告给出的 90.2% 降幅，是相对"每 5 秒全量轮询 + 全站单一哈希"这个**建模基线**。本仓库真实情况不同（课堂研讨室已用 WebSocket、私信 12 s、考勤 60 s、静态包已 gzip），所以：

- **不要**把报告里的百分比当成生产承诺；
- **要**用下面的两个工具在真实部署上取数，再决定投入。

---

## 2. 两个测量工具

### 2.1 生产日志（唯一的真实流量来源）

nginx 已使用 `lq_timing` 日志格式（见 `nginx.conf`），包含 `$body_bytes_sent` 与 `$request_time`。

```powershell
python tools/perf/nginx_bytes_report.py --access-log <access.log> --since 2026-12-11 --header-bytes 120
```

- `--header-bytes`：`$body_bytes_sent` 不含响应头。HTTP/1.1 约 120 B/响应，开 HTTP/2 后约 40 B。不给这个参数就只统计响应体。
- 输出：按路径的请求数、字节、avg/p95 时延，按类别（`static-immutable` / `static-legacy` / `api` / `websocket` / `media` / `page`）汇总。
- **重点看两列**：`requests` 特别高的路径 = 轮询；`body_bytes` 特别高的路径 = 首屏瓶颈。

### 2.2 页面字节（真实浏览器的线体开销）

```powershell
node tools/perf/measure_page.mjs --url http://127.0.0.1:8000/classrooms/1 --out runs/page-<日期>.json --warm
```

- 用 CDP `Network.loadingFinished.encodedDataLength`，**含响应头与传输编码**。
- 需要登录态时加 `--header "Cookie: access_token=..."`（只用于本地合成环境）。
- `--warm` 在同一浏览器上下文中用两个页面访问同一地址，按请求统计传输字节。重复访问同一 URL 会分别计数。
- 页面在测量期限内仍有活动时，报告保留已完成请求的字节，标记 `settled: false`，同时列出待完成和失败的请求。比较完整页面的冷热结果时应先检查这些字段。

> 为什么不用 `PerformanceResourceTiming` 的 `transferSize` 单独算：它与 CDP 的 `encodedDataLength` 在 HTTP/2 下口径不同，且 304 会被记成 0。两者交叉验证才能避免 R2 报告里 `AUD-01`/`AUD-10` 那类"漏计响应头"的错误。

---

## 3. 判据：6 Mbps 下的可行性

6 Mbps = 750 KB/s 全站共享。200 人同秒打开页面时，每人平均可分：

| 目标完成时间 | 每人可分配字节 |
|---:|---:|
| 1 s | 3.75 KB |
| 5 s | 18.75 KB |
| 10 s | 37.5 KB |
| 20 s | 75 KB |

**首屏关键路径的单个资源超过 ~30 KB，200 人同秒打开就必然 >10 s。** 这不是压缩算法能解决的问题，只能靠减少字节或把静态流量移出这 6 Mbps。

---

## 4. 基线记录位

首次测量后，把数字填进下表，并附上产出的 JSON 路径。之后每个工作包合并前，用同一指标对比。

| 指标 | 改前 | 改后 | 变化 | 证据文件 |
|---|---:|---:|---:|---|
| 课堂页冷启动总字节（CDP，含头） | | | | `runs/page-*.json` |
| 课堂页热启动总字节 | | | | |
| 单文件发版后 manifest 变化 entry 数 | 603 | | | `static/assets/manifest.json` diff |
| 45 分钟单班下行总量（日志） | | | | `nginx_bytes_report` |
| 私信面板每小时请求数 | | | | 同上 |
| 考勤提醒每小时请求数 | | | | 同上 |
| 作业提交列表 P95 时延 | | | | 同上 |
| 单张代码截图变体字节 | | | | 手测：上传后看 Network |
| 考试提交请求体字节 | | | | 手测：40 题 |
| 数据卷占用（`data/media`） | | | | `python tools/storage_report.py --json` |

---

## 5. 采集步骤（本地合成环境）

1. 用合成数据起本地服务（**禁止**连生产库、**禁止**读写 `/lanshare/data`）。
2. 以教师账号打开一个课堂页，跑 `measure_page.mjs --warm` 两次，取稳定值。
3. 以学生账号同时开两个标签页，观察私信/考勤请求频率（DevTools Network，按 URL 过滤）。
4. 把结果写入第 4 节表格，JSON 存到本轮 scratch（不进仓库）。

## 6. 生产采集（需要用户授权）

1. 在维护窗口 `docker compose cp <nginx容器>:/var/log/nginx/access.log ./access-<日期>.log`。
2. 跑 `nginx_bytes_report.py --since <当天>`。
3. **不要**在生产上做并发压测；容量验收必须在独立预发布机进行。

---

## 7. 已知的测量陷阱

| 陷阱 | 后果 | 规避 |
|---|---|---|
| 只统计响应体 | 漏计 ~120–220 B/响应的头，304 被记成 0 B | 用 CDP `encodedDataLength`，或给 `--header-bytes` |
| 短时突发被当成持续吞吐 | 云主机令牌桶突发会让单次测量虚高数倍 | 至少 10 次重复取中位数 |
| 冷/热缓存混在一起 | 两套结论互相稀释 | 显式区分首次与重复访问 |
| 在 Win11 双核亲和上测服务端容量 | i7 单核 IPC 高于云端 vCPU，结论偏乐观 | 容量结论只在 Linux 2C4G 预发布机上下 |
| 把 45 分钟总量当瓶颈 | 6 Mbps × 2700 s 有 1.98 GB 预算，总量通常不紧 | 看"同一秒的突发"，看首屏关键路径 |
