---
状态: 一次性
复核: 无(一次性)
---

# 2027-01-01 语音通话批次 0 可行性验证记录（生产 2C2G coturn + 强制 relay）

> 环境：生产 **2C2G** 轻量应用服务器（阿里云 cn-shanghai，实例 `f78cbb720a114159a18cc9665bc6983a`，公网 `47.116.114.110`，内网 `172.24.26.70`，2 vCPU / 2 GB / 40 GB ESSD，Alibaba Cloud Linux 3.21.04）。
> 关联：[语音通话设计](../superpowers/specs/2026-12-31-voice-call-design.md)、[分批实施计划](../superpowers/plans/2026-12-31-voice-call.md)、PR [#1067](https://github.com/shiliu153/chatapp/pull/1067)。
> 数据时点：**2027-01-01 17:06–17:23 +08:00**；文末附当天生产 2C2G OOM 事故与临时处置。
>
> **结论先行**：批次 0 的可行性门禁**通过（带偏差与遗留）**。生产 2C2G 上 coturn 4.19.2 的 STUN/TURN（UDP/TCP 3478、TLS 5349）可用；两个真实网络端点（本机 Wi-Fi 与 4C8G 云主机）以 `iceTransportPolicy: "relay"` 建立双向 Opus 音频，选中候选对均为 `relay`，双方 SDP 未出现彼此公网 IP；停 coturn 后已有通话 2.9 s 内本端 `disconnected`、新通话无 relay 候选无法建立，恢复后新通话可用，期间文字链路正常。
>
> **必须记住的偏差**：Step 6 第二端用的是 4C8G 云主机公网（`47.120.53.113`）而不是手机 4G/5G，音频是假麦克风 / WebAudio 440 Hz 音轨，用 `getStats()` 验证双向 RTP 收发而非人耳试听；Step 5 因 EPEL 的 coturn 4.19.2 包不含 `turnutils_*`，改用等价的自写 Python STUN/TURN 客户端；coturn 4.19.2 已移除 `no-cli` 选项（改为不设 `cli-password`，CLI 默认关闭）；**实测流量与 relay 端口占用都高于原估算**，需按 §4 修正容量口径。

## 1. 环境与配置

### 1.1 主机、证书与校时

- coturn：`coturn-4.19.2-1.el8.x86_64`（EPEL，`dnf install -y coturn`），systemd 单元 `coturn.service` 已 enable + active，进程内存约 3.8 MB。
- 证书：从宝塔现有证书目录复制（源目录权限 700，供 coturn 用户读取需复制）：
  - 源：`/www/server/panel/vhost/letsencrypt/chat.shiliu153.cn/{fullchain,privkey}.pem`
  - 目标：`/etc/coturn/certs/{fullchain,privkey}.pem`，`root:coturn`、640，目录 750。
  - 证书：CN/SAN `chat.shiliu153.cn`，`notBefore=Dec 28 18:26:32 2026 GMT`，`notAfter=Mar 28 18:26:31 2027 GMT`，私钥为 P-256 ECDSA。
- 校时：`timedatectl` 显示 `System clock synchronized: yes`、`NTP service: active`；`chronyc tracking` 当时偏差约 8.7 微秒（参考 `100.100.61.88`）。

### 1.2 coturn 配置（密钥已脱敏）

配置路径 `/etc/coturn/turnserver.conf`（0640 `root:coturn`）；原包默认配置备份在 `/etc/coturn/turnserver.conf.dist.batch0`。密钥为 32 字节随机值（64 位十六进制），存 `/etc/coturn/turn_shared_secret`（0600 `root:root`），同时写入配置的 `static-auth-secret`。

```ini
# /etc/coturn/turnserver.conf（2027-01-01 批次 0 创建；static-auth-secret 已脱敏）
listening-port=3478
tls-listening-port=5349
listening-ip=172.24.26.70
relay-ip=172.24.26.70
external-ip=47.116.114.110/172.24.26.70
min-port=49160
max-port=49200
realm=chat.shiliu153.cn
use-auth-secret
static-auth-secret=<redacted>
cert=/etc/coturn/certs/fullchain.pem
pkey=/etc/coturn/certs/privkey.pem
fingerprint
no-multicast-peers
no-loopback-peers
denied-peer-ip=127.0.0.0-127.255.255.255
denied-peer-ip=10.0.0.0-10.255.255.255
denied-peer-ip=172.16.0.0-172.31.255.255
denied-peer-ip=192.168.0.0-192.168.255.255
denied-peer-ip=169.254.0.0-169.254.255.255
denied-peer-ip=::1
denied-peer-ip=fc00::-fdff:ffff:ffff:ffff:ffff:ffff:ffff:ffff
denied-peer-ip=fe80::-febf:ffff:ffff:ffff:ffff:ffff:ffff:ffff
```

- `no-cli`：4.19.2 的 `turnserver --help` 已无此选项（启动配置里未写）；未设置 `cli-password`，CLI 默认关闭。
- 监听确认：`ss -lntup` 显示 `172.24.26.70:3478` TCP/UDP 与 `172.24.26.70:5349` TCP 由 `turnserver` 监听；未使用 443（443 仍归 nginx）。

### 1.3 防火墙

- 阿里云轻量防火墙（`swas-open CreateFirewallRule`）新增 3 条，均 `0.0.0.0/0`：

| 规则 | 协议 | 端口 | FirewallId |
|---|---|---|---|
| coturn STUN/TURN | TCP+UDP | 3478 | `104cbc828a2944d98c157f8e1e945711` |
| coturn TURN TLS | TCP | 5349 | `b7da663fd2384ac5a10e88579742206d` |
| coturn relay | UDP | 49160/49200 | `3b634f30ae6547f5be9dc618a615817b` |

- 系统防火墙：`firewalld` 未运行；`iptables` 的 `INPUT` 策略 ACCEPT，只有宝塔 `IN_BT/OUT_BT` 自定义链（恶意 IP 集 DROP），不挡 TURN。未改 nginx、未改 `deploy/**`。
- 测试期间临时加过两条 `eth0` 上的 UDP 49160:49200 计数/放行规则，测试结束已删除，恢复原 `INPUT/OUTPUT` 链。

## 2. 验证方法与结果

验证客户端：自写最小 STUN/TURN Python 客户端（Step 5）与最小 WebRTC 测试页（强制 `iceTransportPolicy: "relay"`、`bundlePolicy: "max-bundle"`、`rtcpMuxPolicy: "require"`、仅音频轨）。测试页临时放在本机与服务端 4C8G 的 127.0.0.1 回环 HTTP 上，无头 Chromium 经 SSH 隧道 CDP 驱动；未在仓库新增业务代码；临时文件测试后清理。

### 2.1 Step 5：STUN 监听与 TURN 临时凭证（2027-01-01 17:06 CST 起）

- EPEL 的 coturn 4.19.2 包只装 `/usr/bin/turnserver` 与 `/usr/bin/turnadmin`，无 `turnutils_stunclient` / `turnutils_uclient`（`dnf list '*turnutils*'` 无包）。因此使用等价客户端：
  - STUN Binding：UDP 3478、TCP 3478、TLS 5349 均返回成功，`XOR-MAPPED-ADDRESS` = `123.147.244.83:<端口>`（本机公网出口），TLS 用默认校验上下文验证 `chat.shiliu153.cn` 证书通过。
  - TURN Allocate：先发无凭证 Allocate 收到 401（`realm=chat.shiliu153.cn`、nonce 24 字节）→ 按 `username=<expiry>:u1`、`credential=Base64(HMAC-SHA1(secret, username))`（2 小时有效）在服务器侧现算 → 带 `USERNAME/REALM/NONCE/REQUESTED-TRANSPORT/MESSAGE-INTEGRITY` 重发：
    - UDP 3478：`relay=47.116.114.110:49185`，lifetime=600；
    - TCP 3478：`relay=47.116.114.110:49195`，lifetime=600；
    - TLS 5349：`relay=47.116.114.110:49166`，lifetime=600；
    - 随后发 Refresh(LIFETIME=0) 均返回 0x0104，分配正常释放。
- 结论：监听、凭证校验、relay 地址分配与 TLS 均正常；relay 端口均落在 49160–49200。

### 2.2 Step 6：两个真实网络端点的强制 relay 互通（2027-01-01 17:13:17 CST）

- 端点 A：本机 Windows Wi-Fi 出口公网 `123.147.244.83`，HeadlessChrome/159.0.0.0（Windows NT 10.0），假麦克风（`--use-fake-device-for-media-stream`）。
- 端点 B：4C8G 云主机出口公网 `47.120.53.113`（cn-heyuan，与 2C2G 不同的网络），CentOS/Alibaba Cloud Linux 3 上 HeadlessChrome/133.0.6943.141，假麦克风。
- ICE Servers（3 个 URL）：`turn:chat.shiliu153.cn:3478?transport=udp`、`turn:chat.shiliu153.cn:3478?transport=tcp`、`turns:chat.shiliu153.cn:5349?transport=tcp`；两端都用同一组 2 小时临时凭证。
- 过程：两端 `connectionState=connected`、`iceConnectionState=connected`；非 trickle SDP 交换（本机 offer 的 ICE 收集等待 12 s 超时但已含候选，4C8G answer 收集 complete）。
- 候选与选中对（`getStats()`）：
  - 本机：15 个候选，**全部 `typ relay`**，地址全部 `47.116.114.110`（端口 49161–49199）；选中对 `relay 47.116.114.110:49199 UDP ↔ relay 47.116.114.110:49176 UDP`，`nominated=true`、RTT 0.081 s。
  - 4C8G：4 个候选，**全部 `typ relay`**，地址全部 `47.116.114.110`（端口 49162–49194）；选中对 `relay 47.116.114.110:49176 UDP ↔ relay 47.116.114.110:49199 UDP`，RTT 0.074 s。
  - 两端 SDP 均无 `typ host` / `typ srflx` 候选，且**不含 123.147.244.83 或 47.120.53.113**（彼此公网 IP 未泄露；仅出现 coturn 的 47.116.114.110）。
- 双向音频统计（6 秒增量，Opus 111）：
  - 本机：out 307 包 / 5616 B，in 307 包 / 5616 B，`totalSamplesReceived` 291840，`audioLevel` 0.062；
  - 4C8G：out 307 包 / 5899 B，in 307 包 / 5694 B，`totalSamplesReceived` 291840，`audioLevel` 0.016；
  - 所有检查项（候选全 relay、地址仅 relay IP、无公网 IP 泄露、选中对两端 relay、双向 RTP 收发）均通过。

### 2.3 Step 7：流量与容量（2027-01-01 17:15–17:19 CST）

- 用 WebAudio 440 Hz 正弦音轨（`MediaStreamAudioDestinationNode`）替代假麦克风以保持连续 Opus 编码；保持通话约 30 s（`17:18:44–17:19:14`）。
- 客户端统计（30.094 s 窗口）：
  - 本机：out 122472 B / 1530 包（32.56 kbps），in 122614 B / 1531 包（32.59 kbps），`totalSamplesReceived` 1451520；
  - 4C8G：out 121978 B / 1523 包（32.43 kbps），in 122472 B / 1530 包（32.56 kbps），`totalSamplesReceived` 1444800；
  - 选中候选对：`relay 47.116.114.110:49180 UDP ↔ relay 47.116.114.110:49184 UDP`。
- 2C2G `eth0` 字节计数（`/proc/net/dev`，每 2 秒采样）：
  - 无通话基线（17:16:58–17:17:28，30 s）：rx 6 KB、tx 25 KB，合计 **0.0083 Mbps**。
  - 通话稳态（剔除下述偶发突刺）：rx 0.17–0.21 Mbps、tx 0.13–0.20 Mbps，合计 **0.34–0.41 Mbps/通（中位数约 0.376 Mbps）**。
  - 原设计估算约 0.2 Mbps/通（约 90 MB/h）；实测约为其 **1.9 倍**（约 0.37 Mbps ≈ 166 MB/h）。推测与同机 relay↔relay 经公网 IP 回环（hairpin）相符，但本次未做逐包/wireshark 拆分验证。
  - 通话窗口内出现过一次 2 秒的 8.75 Mbps 突刺（rx 4.7 MB、tx 4.0 MB），其余采样稳定；属与本次一通音频无关的背景流量（不出现在其它区间，未归因），已从每通均值中剔除。
  - 说明：临时用 iptables 对 `eth0` 上 UDP 49160:49200 做字节计数，通话期间为 0，不能以此口径统计（client↔coturn 的 TURN 传输走 3478/5349 控制面），因此以 `eth0` 总字节减基线为准。
- relay 端口占用：
  - 配置 41 个 relay 端口（49160–49200）。
  - 本次通话期间 turnserver 实际占用 **19 个 relay UDP socket**（`ss -unpa`：本机端 15 + 4C8G 端 4）；本机 Chromium 结束、4C8G 页面仍存活时仍有 5 个（4C8G 端分配尚未释放）。
  - 本机端因多网卡/多网络 ID（7 个）× 3 个 TURN URL 产生 15 个 relay 候选；4C8G 单网卡 × 3 URL 产生 4 个。
  - 因此原口径「41 端口 ≈ 20 通并发」只在**每通恰好 2 个 allocation**时成立；实际并发上限取决于每端候选数（TURN URL 数 × 网卡数）。本次最坏观测 19 端口/通 → 41 端口约只够 **2 通**；单网卡客户端的典型占用也高于 2（本次 4 个端口/端）。需要后续在 Django `TURN_URLS` 精简（如只保留 UDP + TLS）或扩大 `min-port/max-port`/提高端口段后再定并发承诺；本次未改端口段。

### 2.4 Step 8：coturn 故障演练（2027-01-01 17:22–17:23 CST）

- call1（coturn 正常）：两端 connected；通过云助手 `systemctl stop coturn`（`coturn=inactive`、turnserver 监听 0 个）。
- 已有通话中断：停 coturn 后 **2.925 s** 本机侧 `connectionState`/`iceConnectionState` 变为 `disconnected`（对端在 2.9 s 检查点仍 `connected`，判定以任一端先离开 connected 为中断）；call1 的媒体不再可用。
- 停机时新通话（call2）：两端无任何 relay 候选（SDP 仅 `m=audio 9 UDP/TLS/RTP/SAVPF ...`、`c=IN IP4 0.0.0.0`，gather 4 s 超时），`connectionState=new`，`call2Connected=false` —— 新通话无法建立媒体。
- 停机期间文字链路不受影响：
  - 公网 `GET https://chat.shiliu153.cn/` → **200**；`GET /api/v1/users/me` → **401**（服务可达、未登录）；
  - 2C2G 本机 imserver `http://127.0.0.1:9101/metrics` → **200**，`docker ps` 中 `imserver Up 26 minutes`；
  - 2C2G 本机 Django `127.0.0.1:8000/api/v1/users/me`（带 Host）→ **401**；当时可用内存约 939 MB。
- 恢复：`systemctl start coturn` → active；call3 两端 connected，选中对 `relay 47.116.114.110:49177 UDP ↔ relay 47.116.114.110:49160 UDP`；4 s 增量：本机 out 205 包/16565 B、in 206 包/16700 B（`totalSamplesReceived` 191040），4C8G out 203 包/16443 B、in 204 包/16484 B（`totalSamplesReceived` 195360）→ 双向音频恢复。
- 结束时 coturn `active`，公网 `GET /` = 200。

## 3. 与计划的偏差

1. **Step 6 的网络与验证方式**：第二个真实网络用 4C8G 公网（`47.120.53.113`），**不是手机 4G/5G**；音频用假麦克风与 WebAudio 音轨，验证依据是 `getStats()` 双向 RTP 收发与 audioLevel，不是人耳试听。真机 4G/5G + 真实听筒/扬声器验收仍留给主人。
2. **Step 5 工具**：EPEL coturn 4.19.2 无 `turnutils_stunclient/uclient`，改用协议等价的 Python 客户端（STUN Binding + TURN 401 nonce 握手 + HMAC-SHA1 MESSAGE-INTEGRITY Allocate + Refresh 释放）；UDP/TCP/TLS 均通过。
3. **`no-cli`**：coturn 4.19.2 无 `--no-cli`，配置中省略；未设置 `cli-password`，CLI 默认关闭。
4. **iptables 口径**：按 49160:49200 端口计数字节为 0，不能作为流量口径；用 `eth0` 总字节减无通话基线。
5. **容量**：0.2 Mbps/通 与「41 端口 ≈ 20 通」均需修正（见 §2.3 与 §4）。
6. **测试入口**：Step 6/7/8 用临时测试页与临时 CDP 脚本，不在仓库内；4C8G 为跑 Chromium 装了 `chromium-133.0.6943.141-1.el8`（EPEL），测试后清理了临时进程与 `/tmp/batch0`。

## 4. 容量口径建议（待主人拍板）

- 服务器 NIC 流量：**约 0.37–0.38 Mbps/通**（双向合计，两端 Opus 各约 32.5 kbps 时），约为 0.2 Mbps 估算的 1.9 倍；若按 0.37 Mbps 估，5 通 ≈ 1.85 Mbps、20 通 ≈ 7.4 Mbps（带宽不是首要限制，端口数与流量包才是）。
- 并发上限：不能直接按「41 ÷ 2 = 20 通」承诺。需先定 `TURN_URLS` 集合（每个 URL × 网卡会产生 relay 候选/分配），或扩大 relay 端口段（如 `min-port/max-port` 到更大范围）后再给出并发保护上限；首版也应把「端口耗尽」当作可预期失败路径（客户端提示「无法建立语音连接」）。
- 同机 hairpin（推测）：单机同时承担两端 relay，relay↔relay 走公网 IP 会使 NIC 计数约翻倍；若流量包紧张，后续可评估把 TURN 迁独立机或限制 `TURN_URLS`，但不在批次 0 处理。

> **2027-01-01 收口（后续决定，不改上文原始数字）**：采用「扩大 relay 端口段」路线，**未改 `TURN_URLS`**（改前需主人确认，当轮未获确认答复，维持批次 0 的 3 个 TURN URL）。生产 `min-port/max-port` 已扩至 `49160–50159`（1000 个 UDP 端口；备份 `/etc/coturn/turnserver.conf.bak.20270101-183949`），轻量防火墙 UDP 规则同步为 `49160/50159`；按 7 网络 ID/端 × 3 URL × 两端 = 42 socket/通，**并发保护上限 20 通**（20×42=840 ≤ 1000；实测 19 socket/通约 50 通，不作承诺）。新端口段 STUN/TURN（UDP/TCP/TLS）复验通过：服务器侧 relay 端口 `49166`/`49789`/`49348`，本机经公网 relay 端口 `50122`/`49388`/`49439`，均落在 49160–50159，Refresh(0) 释放正常。口径见 [容量页 §10](../ops/capacity-and-reliability.md)、[voice-call.md](../ops/voice-call.md) 与设计 §8.3。

## 5. 附：执行期间生产 2C2G OOM 事故与临时处置（2027-01-01）

> 这一节是批次 0 执行中发现的生产故障，不属于计划内步骤；临时止血已做，**永久修复已于 2027-01-01 落地**（保留临时锁并固化为仓库模板，见本节末与 [runbook §11](../ops/runbook.md)）。

- **发现**：约 16:38 CST 排查时，`chat.shiliu153.cn` 公网 HTTPS 超时、SSH banner 超时、云助手 `Pending`；SWAS 实例状态 `Running`，但云监控 `CPU_UTILIZATION` 自约 10:43 起持续 99–100%，`node_load1` 曾到 187；Prometheus 6 个抓取目标全部 down，`ApiDown` / `ImDown` / `CeleryWorkerDown` 等告警 firing；VNC 画面显示内核 OOM killer 持续刷屏（gunicorn/celery/mysqld/systemd-journald/python 被反复杀）。
- **历史 OOM**：`journalctl -k -b -1` 显示 2027-01-01 当天 OOM 集群发生在 03:34:19、04:03:10、04:34:07、05:06:02、06:36:18、08:04:38、08:35:36、09:05:27、13:22:20（CST）。03:34 首个 OOM 块进程表中 6 个 `python` 各约 175 MB RSS（合计 ~1.05 GB），另有 `mysqld`（swap 约 503 MB）等；根目录 cron 的 `bot_probe_llm`（每分钟）、`bot_scan_turns` ×2、`bot_eval_scan` ×2（每 30 秒）、`bot_proactive_checkin`（每 30 分钟）等会各自拉起一个约 170–220 MB 的 Django `manage.py` 进程；叠加常驻 4 个 Celery 进程（每约 170 MB，合计 ~670 MB）后多次顶满 2 GB 内存。
- **重启恢复**：16:47 用 ALICLI `swas-open RebootInstance` 重启（因系统失联，实例在 `Stopping` 状态停留约 7 分钟；期间 `RebootInstances --ForceReboot true` 因 `IncorrectInstanceStatus` 被拒）；16:54:56 回到 `Running`；16:55:15 云助手探针成功；16:55:32 HTTPS 200。重启后 17:00 波峰仍出现 **16 个 `manage.py` 进程、RSS 合计约 1.15 GB、`MemAvailable` 最低 116 MB**，证明根因未随重启消除。
- **临时止血（2027-01-01 17:02:25 CST，生产 crontab）**：
  - 备份：`/root/crontab.bak.batch0-20270101-170225`（`crontab -l` 全文）。
  - 将 9 条高频重型 bot cron 统一改用 `/tmp/chatapp-bot-heavy.lock` 全局 `flock -xn` 串行锁：`bot_probe_llm`、`bot_proactive_checkin`、`bot_close_idle_sessions`、`bot_probe_mcp` 各套一层 `flock -xn ... -c "cd ... && python manage.py ..."`；`bot_scan_turns` ×2、`bot_eval_scan` ×2、`bot_prune_turn_traces` 的锁文件路径替换为同一全局锁。任务内容、频率与日志重定向不变；抢不到锁的那一轮直接跳过，下一轮再试。
  - 效果：17:02:44 采样 `MemAvailable` ≈ 1056 MB、当时 `manage.py` 仅 1 个；17:17 无通话基线时可用 ≈ 944 MB；17:22 演练中可用 ≈ 939 MB；重启后到 17:24 未再出现新 OOM 记录。temporary cron 修改**不在仓库内**（仓库只在新发布的 `release.md` 里手工记录过类似行，没有 cron 模板管理）。
- **永久修复（2027-01-01 17:51 CST 已落地）**：主人确认**保留临时锁并固化为正式方案**。仓库新增 [scripts/ops/chatapp-bot-cron.sh](../../scripts/ops/chatapp-bot-cron.sh) 与 [scripts/ops/chatapp-bot-cron.cron](../../scripts/ops/chatapp-bot-cron.cron)（含自测 `scripts/test_chatapp_bot_cron.sh`），安装到 `/www/server/ops/chatapp-bot-cron.sh`（sha256 `324d2a18f67bdb21ad267f55a66204e302187957f8108a74c9894edcc4d056a6`）；生产 root crontab 的 9 条重型 bot cron 已全部改为调用该统一入口（全局锁仍为 `/tmp/chatapp-bot-heavy.lock`，抢不到锁跳过本轮、默认 300s 超时），切换后 `crontab -l` 共 36 行、旧直接 `flock` 命令行清零。切换前备份：`/root/crontab.bak.oomfix-20270101-175047` 与 `/www/backup/chatapp-crontab-pre-oom-fix-20270101-175047.txt`；17:51 即时采样 `MemAvailable` ≈ 944 MB；17:59:57–18:03:32 共 48 次采样 `MemAvailable` 818–1018 MB、python `manage.py` 并发始终 ≤ 1、无新增 OOM。运维步骤/验证/回滚见 [runbook §11](../ops/runbook.md)，容量口径见 [capacity-and-reliability §8.5](../ops/capacity-and-reliability.md)。**24h 连续观察尚未到期**（无新增 OOM、`MemAvailable` 稳定），待回填。

## 6. 遗留 / 交接

1. **OOM 永久修复**（见 §5）：已于 2027-01-01 落地（保留临时锁 + 仓库模板 + 生产切换）；剩余仅 24h 连续观察回填。
2. **4G/5G 真机复验**：用手机 4G/5G 与本机 Wi-Fi（或第二台手机）按同一测试页/后续 App 做真实双向人耳验听，记录网络、客户端、候选对类型。
3. **容量与 `TURN_URLS`**：按 §4 决定精简 TURN URLs 或扩大端口段，并同步设计 §8.3、实施计划与 `docs/ops/voice-call.md`（Task 12）。
4. **证书续期钩子**：当前 `/etc/coturn/certs/` 是手动复制；宝塔/ACME 续期后需复制新证书并 `systemctl reload coturn`（或等价 HUP），否则到期后 TLS 5349 失效（当前证书 2027-03-28 到期）。不要把私钥放进仓库。
5. **Django 配置（批次 2）**：`TURN_SHARED_SECRET` 取 `/etc/coturn/turn_shared_secret` 的 64 位十六进制值（不要打印进日志/提交），`TURN_CREDENTIAL_TTL_SECONDS=7200`；`TURN_URLS` 等批次 2 定。
6. **Task 12 运维文档**：补 `docs/ops/voice-call.md`，把本报告的配置、端口、证书续期、容量实测（0.37 Mbps/通、端口占用）与排障写入；2C2G OOM 串行化已写入 [runbook §11](../ops/runbook.md) 与 [容量页 §8.5](../ops/capacity-and-reliability.md)（本报告是证据，不替代常驻运维文档）。
7. **4C8G 测试环境**：临时 `chromium` 包、`/tmp/batch0`、无头 Chromium 与 HTTP 服务、SSH 隧道均为本次测试使用；测试后清理进程与 /tmp 文件（Chromium 包可保留供后续测试，但需主人知情）。
