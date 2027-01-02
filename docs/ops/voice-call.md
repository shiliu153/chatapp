---
状态: 生效中
复核: 每次改 TURN/coturn 配置、端口段或容量口径时
---

# 语音通话（TURN/coturn）运维手册

> 设计口径见 [2026-12-31 语音通话设计](../superpowers/specs/2026-12-31-voice-call-design.md) §8；
> 实施计划见 [2026-12-31 语音通话计划](../superpowers/plans/2026-12-31-voice-call.md) Task 12；
> 实测证据见 [2027-01-01 批次 0 可行性报告](../reports/2027-01-01-voice-call-batch0-feasibility.md)；
> 容量数字的唯一口径页是 [capacity-and-reliability.md](capacity-and-reliability.md) §10。

## 1. 适用范围与前置

- 适用：生产 2C2G 轻量服务器上的 coturn（STUN/TURN）与 Django TURN 临时凭证配置的部署、验证、容量监控、故障处置与回滚。
- 前置边界：项目已决定**不做后台/离线来电与推送**；首版只支持双方在前台在线时通话，不保存通话记录/录音，媒体固定强制走 TURN relay（`iceTransportPolicy: "relay"`），不降级 P2P。
- 当前生产（2027-01-01）：实例 `f78cbb720a114159a18cc9665bc6983a`（cn-shanghai，2C2G），公网 `47.116.114.110`，内网 `172.24.26.70`；coturn `4.19.2-1.el8`（EPEL），systemd unit `coturn.service`。
- 443 端口归 nginx，coturn 不使用 443；不要把 coturn 接进 nginx 反向代理。
- 生产配置改动走 ALICLI（profile `moon`，`swas-open RunCommand`）或主人明确授权的 SSH；**不要打印、粘贴或提交 `TURN_SHARED_SECRET`**。
- 改 `TURN_URLS` 前必须先向主人确认，并同步设计 §8.3、本手册 §5 与 [capacity-and-reliability.md](capacity-and-reliability.md) §10；当前生产 `.env` 已于 2027-01-01 配置 TURN 相关键（批次 2 已上线，后端 `2ddf7f40`，验证见 §6.3 与 [release.md §6.48](release.md)）。

## 2. 生产部署现状（2027-01-01 容量修正与批次 1/2 服务端上线后）

| 项目 | 现状 |
|---|---|
| 配置文件 | `/etc/coturn/turnserver.conf`（0640 `root:coturn`） |
| 共享密钥 | `/etc/coturn/turn_shared_secret`（0600 `root:root`，64 位十六进制；只存在服务器） |
| 证书 | `/etc/coturn/certs/fullchain.pem`、`/etc/coturn/certs/privkey.pem`（`root:coturn` 640，目录 750；由宝塔证书手动复制；当前证书 `notAfter=2027-03-28 18:26:31 GMT`） |
| 控制端口 | `3478` TCP+UDP（STUN/TURN）、`5349` TCP（TURN over TLS） |
| relay 端口段 | `min-port=49160`、`max-port=50159`（**1000 个 UDP 端口**；2027-01-01 由 49160–49200 扩大） |
| 轻量防火墙 | 3478 TCP+UDP（RuleId `104cbc828a2944d98c157f8e1e945711`）、5349 TCP（`b7da663fd2384ac5a10e88579742206d`）、relay UDP `49160/50159`（`3b634f30ae6547f5be9dc618a615817b`，Remark `coturn relay UDP 49160-50159`） |
| 校时 | `timedatectl` 已同步、NTP active（2027-01-01 复查偏差约 8.7 微秒） |
| Django TURN 配置 | `/www/wwwroot/chatapp/chatapp/.env`（`www:www` 644）：`TURN_URLS` 3 条（UDP/TCP 3478 + TLS 5349，与 §4.1 一致）、`TURN_SHARED_SECRET`（与 `/etc/coturn/turn_shared_secret` 一致，64 位十六进制，只存在服务器）、`TURN_CREDENTIAL_TTL_SECONDS=7200`（2027-01-01 配置，密钥不落仓库/日志） |
| Django 凭证接口 | 批次 2 已上线：后端 `origin/main` `2ddf7f40`（PR #1071；生产检出 `ab3cb33e`，含文档同步）；匿名 POST 401、带 JWT 200（`urls` 3 条 / `ttl=7200` / `credential` 与独立 HMAC 计算一致） |
| imserver 镜像 | `imserver:ab3cb33e`（2027-01-01 上线；`IM_MAX_FRAME=65536`；迁移 1–10 skipped，healthz/readyz 200，`im_call_*` 指标已出现；回滚 tag `imserver:2221082a`） |
| Web dist | 2027-01-01 由 `ab3cb33e` 重建并覆盖 `/www/wwwroot/chatapp-web`；入口 `assets/index-BkHEY2Ls.js`（与本地 `dist` sha256 一致）；旧静态备份 `/www/backup/chatapp-web-dist-20270101-195255-pre-voicecall.tar.gz`；APK 仍为 1.0.32 |
| 客户端代码 | 批次 3 Web 通话 UI（PR #1074，`88d7055e`）与批次 4 App 通话客户端（PR #1075，`4ed09d95`）已于 2027-01-02 合并进 `origin/main`，**尚未发布到生产**；主人在 Pixel_7 模拟器（debug 包）与真实手机（release 包）之间实测 App↔App 通话通过（按主人要求不补截图） |
| 配置备份 | `/etc/coturn/turnserver.conf.dist.batch0`（原包默认）；`/etc/coturn/turnserver.conf.bak.20270101-183949`（端口扩容前）；`/www/backup/chatapp-env-20270101-193755.bak`（Django `.env` 配置 TURN 前，0600）；`/www/server/imserver/.env.bak.20270101-195228`、`imserver.env.bak.20270101-195228`（imserver 上线前，0600） |

## 3. coturn 部署与变更

### 3.1 安装与证书

```bash
# 安装（EPEL；4.19.2 包不含 turnutils_*，且已移除 no-cli 选项）
dnf install -y coturn
systemctl enable --now coturn

# 证书：源目录权限 700，复制给 coturn 用户可读（不要提交私钥）
install -d -m 750 -o root -g coturn /etc/coturn/certs
install -m 640 -o root -g coturn /www/server/panel/vhost/letsencrypt/chat.shiliu153.cn/fullchain.pem /etc/coturn/certs/fullchain.pem
install -m 640 -o root -g coturn /www/server/panel/vhost/letsencrypt/chat.shiliu153.cn/privkey.pem /etc/coturn/certs/privkey.pem

# 共享密钥：32 字节随机值的 64 位十六进制（生成/读取时不要打印到终端日志）
install -m 600 -o root -g root /dev/null /etc/coturn/turn_shared_secret
```

- 校时：启用 NTP，`timedatectl` 应显示 `System clock synchronized: yes`、`chronyc tracking` 偏差在毫秒级内；Django 与 coturn 必须都校时，否则临时凭证的时间戳校验会失败。

### 3.2 配置示例（`/etc/coturn/turnserver.conf`，密钥已脱敏）

```ini
listening-port=3478
tls-listening-port=5349
listening-ip=172.24.26.70
relay-ip=172.24.26.70
external-ip=47.116.114.110/172.24.26.70
min-port=49160
max-port=50159
realm=chat.shiliu153.cn
use-auth-secret
static-auth-secret=<从 /etc/coturn/turn_shared_secret 读取；禁止写入仓库/日志>
cert=/etc/coturn/certs/fullchain.pem
pkey=/etc/coturn/certs/privkey.pem
fingerprint
# coturn 4.19.2 已无 no-cli 选项；不要设置 cli-password，CLI 默认关闭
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

- 文件权限保持 `0640 root:coturn`；共享密钥文件 `0600 root:root`。
- 防火墙与 coturn 的端口段必须一致：改动 `min-port/max-port` 时，同时通过 ALICLI 修改轻量防火墙 UDP 规则（当前 `49160/50159`）与文档。
- 防火墙规则放通步骤（ALICLI，`swas-open`）：`CreateFirewallRule` / `ModifyFirewallRule` / `DeleteFirewallRule`；改完用 `ListFirewallRules` 核对 Port、RuleProtocol、Remark。

### 3.3 修改 relay 端口段（2027-01-01 已执行）

```bash
# 1) 备份并修改配置（生产通过 ALICLI RunCommand 执行；不输出密钥行）
cp -p /etc/coturn/turnserver.conf /etc/coturn/turnserver.conf.bak.$(date +%Y%m%d-%H%M%S)
sed -i 's/^max-port=49200$/max-port=50159/' /etc/coturn/turnserver.conf
grep -E '^(min-port|max-port)=' /etc/coturn/turnserver.conf
systemctl restart coturn && systemctl is-active coturn

# 2) 轻量防火墙同步（ALICLI）
aliyun swas-open ModifyFirewallRule --profile moon --region cn-shanghai \
  --InstanceId f78cbb720a114159a18cc9665bc6983a \
  --RuleId 3b634f30ae6547f5be9dc618a615817b \
  --Port 49160/50159 --RuleProtocol UDP --SourceCidrIp 0.0.0.0/0 \
  --Remark 'coturn relay UDP 49160-50159'
aliyun swas-open ListFirewallRules --profile moon --region cn-shanghai \
  --InstanceId f78cbb720a114159a18cc9665bc6983a
```

### 3.4 证书续期

- 当前证书为手动复制：宝塔/ACME 续期后把新的 `fullchain.pem` 与 `privkey.pem` 复制到 `/etc/coturn/certs/`，`systemctl reload coturn`（或 `restart`），再按 §6 验证 TLS 5349。
- **尚未自动化**：证书到期前（当前 2027-03-28）需人工核对；不要把私钥放进仓库，也不要打印。
- 共享密钥轮换：需同时更新 `/etc/coturn/turn_shared_secret`、`turnserver.conf` 的 `static-auth-secret` 与 Django `.env` 的 `TURN_SHARED_SECRET`，并重启 coturn / Django；改前备份，操作中不打印密钥。

## 4. Django 与 imserver 配置

### 4.1 Django（批次 2，2027-01-01 已上线）

```dotenv
# chatapp/.env；TURN_SHARED_SECRET 与服务器 /etc/coturn/turn_shared_secret 相同，禁止打印/提交
TURN_URLS=turn:chat.shiliu153.cn:3478?transport=udp,turn:chat.shiliu153.cn:3478?transport=tcp,turns:chat.shiliu153.cn:5349?transport=tcp
TURN_SHARED_SECRET=<64 位十六进制共享密钥>
TURN_CREDENTIAL_TTL_SECONDS=7200
```

- `TURN_URLS` 的三个 URL 与批次 0 实测一致；**改 `TURN_URLS` 前先向主人确认**并同步重算容量口径。每个 URL × 客户端每个网络 ID 都会产生一个 relay allocation（见 §5）。
- `POST /api/v1/im/call/turn_credentials` 用 `TURN_SHARED_SECRET` 现算 2 小时临时凭证，限流 60 次/小时/账号；缺少 `TURN_URLS` 或密钥返回 503 + 业务码 50303。
- 响应路径只做本地 HMAC 计算，不访问第三方网络。

### 4.2 imserver

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `IM_MAX_FRAME` | `65536` | WS 单帧读取上限（旧值 8192 容不下带候选的 SDP） |
| `IM_CALL_RING_TIMEOUT_MS` | `30000` | 响铃超时 |
| `IM_CALL_SIGNAL_MAX_BYTES` | `16384` | `call_signal.signal` 序列化上限，超限静默丢弃 |
| `IM_CALL_INVITE_PER_MINUTE` | `5` | 每账号每分钟呼叫邀请上限 |

生产已上线 `imserver:ab3cb33e`（2027-01-01）；`/www/server/imserver/imserver.env` 的 `IM_MAX_FRAME` 已由旧值 `8192` 改为 `65536`，三个 `IM_CALL_*` 未显式配置、使用默认值。回滚镜像：把 `/www/server/imserver/.env` 的 `IMSERVER_IMAGE` 改回 `imserver:2221082a` 后 `docker compose up -d`（配置备份见 §2）。

## 5. 容量口径与并发保护上限

> 数字唯一 owner：[capacity-and-reliability.md §10](capacity-and-reliability.md)；本节给出运维判读口径，原始证据见批次 0 报告。

- **带宽**：生产 2C2G 两端 Opus 各约 32.5 kbps 时，`eth0` 稳态合计约 **0.37–0.38 Mbps/通**（约 166 MB/h/通），约为原 0.2 Mbps 估算的 1.9 倍。推测与同机 relay↔relay 经公网 IP 回环（hairpin）有关，未做逐包拆分归因。5 通 ≈ 1.85 Mbps（约 0.83 GB/h），20 通 ≈ 7.4 Mbps（约 3.3 GB/h）。
- **端口与单通占用**：relay 端口段 `49160–50159` 共 **1000 个 UDP 端口**。按最坏口径，每端最多 7 个网络 ID × 3 个 TURN URL = 21 个 allocation，两端合计 **42 个 relay socket/通**。批次 0 实测单通最坏观测 19 个（多网卡端 15 + 单网卡端 4）；客户端网络 ID 更多时按比例增加。
- **并发保护上限：20 通**（首版口径，按 3 个 TURN URL 计算）。计算：20 × 42 = 840 ≤ 1000；它是**端口保护上限，不是容量承诺**。按实测 19 socket/通时端口可撑约 50 通，但不对外承诺。
- **端口耗尽提示**：端口用尽或 relay 分配失败时，新通话收集不到 relay 候选，`connecting` 在 20 秒内失败，客户端提示「**无法建立语音连接，请检查网络**」并结束本次呼叫；不重试其它 URL、不降级 P2P。这是可预期失败路径，不是异常崩溃。
- 观测：`ss -unpa | grep turnserver | wc -l` 查看当前 turnserver 的 UDP socket 数（含监听 socket 与每个 relay allocation；扩容前基线 2 个）。接近端口段上限时：按 §3.3 扩大 `min-port/max-port` 并同步防火墙/文档，或评估把 coturn 迁独立机器；若经主人确认精简 `TURN_URLS`（如仅 UDP + TLS），必须重算保护上限（2 URL 时最坏 28 socket/通，1000 端口可对应更高口径）。
- 内存/CPU：coturn 进程常驻内存很小（实测约 3.8 MB），但 2C2G 与 Django/MySQL/Redis/观测同机；OOM 风险与 bot cron 串行化见 [runbook §11](runbook.md) 与 [capacity-and-reliability.md §8.5](capacity-and-reliability.md)。

## 6. 验证与巡检

### 6.1 基础巡检

```bash
systemctl is-active coturn
ss -lntup | grep -E ':(3478|5349)\b'
grep -E '^(min-port|max-port)=' /etc/coturn/turnserver.conf
ss -unpa | grep turnserver | wc -l
timedatectl; chronyc tracking
openssl x509 -in /etc/coturn/certs/fullchain.pem -noout -enddate -subject
```

### 6.2 STUN/TURN 协议验证

EPEL 的 coturn 4.19.2 不含 `turnutils_stunclient` / `turnutils_uclient`，用等价 Python 客户端验证（详见批次 0 报告 §2.1）。最小 STUN Binding 探测：

```bash
python3 - <<'PY'
import os, socket, struct
tid = os.urandom(12)
req = struct.pack('!HHI12s', 0x0001, 0, 0x2112A442, tid)
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(3)
s.sendto(req, ('chat.shiliu153.cn', 3478))
data, _ = s.recvfrom(512)
print('STUN ok' if data[:2] == b'\x01\x01' else 'STUN failed')
PY
```

- 完整验证应覆盖 UDP 3478、TCP 3478、TLS 5349：STUN Binding 成功；TURN 无凭证 Allocate 收到 401（realm=`chat.shiliu153.cn` 与 nonce）后，用服务器侧读取的 `/etc/coturn/turn_shared_secret` 现算临时凭证，Allocate 成功且返回的 relay 端口落在 49160–50159；Refresh(LIFETIME=0) 释放成功。验证过程不要打印密钥或完整 credential。
- **2027-01-01 容量修正后的实测记录**（`max-port=50159` 重启后）：
  - 服务器侧（目标 `172.24.26.70`）：UDP/TCP/TLS 全部通过，relay 端口分别为 `49166` / `49789` / `49348`，Refresh(0) 均返回成功；
  - 本机经公网（`chat.shiliu153.cn`）：STUN mapped `123.147.244.83`，TURN relay 端口分别为 `50122` / `49388` / `49439`，均落在 49160–50159，Refresh(0) 均释放成功；
  - 轻量防火墙规则已核对为 UDP `49160/50159`，coturn `active`，3478 UDP/TCP 与 5349 TCP 正常监听。

### 6.3 凭证接口与强制 relay 检查

```bash
# 批次 2 已上线（2027-01-01）：匿名调用回 401；需登录 JWT，不要把返回的 credential 写入日志或提交
curl -s -X POST https://chat.shiliu153.cn/api/v1/im/call/turn_credentials \
  -H "Authorization: Bearer <JWT>"
```

- 预期返回 `{urls:[3 个], username, credential, ttl:7200}`；响应 `urls` 与 `TURN_URLS` 完全一致；缺配置返回 503 + `50303`。
- **2027-01-01 上线实测**：匿名 `POST` 返回 `401`；服务器侧用现有账号现签临时 JWT 调用返回 `200`，`urls` 为配置的 3 条、`ttl=7200`、`username` 为 `<now+7200>:u<id>`、`credential` 长度 28 且与用 `/etc/coturn/turn_shared_secret` 独立计算的 `Base64(HMAC-SHA1(...))` 一致（验证过程未打印密钥/credential）。
- 强制 relay 检查：用批次 0 同类测试页（仅音频，`iceTransportPolicy: "relay"`、`bundlePolicy: "max-bundle"`、`rtcpMuxPolicy: "require"`）在两端建立连接，确认全部候选 `typ relay`、选中候选对为 `relay ↔ relay`、SDP 不含两端公网 IP、relay 端口落在 49160–50159，且 `getStats()` 双向 RTP 收发正常。
- 详细协议数字与验证方法见 [批次 0 报告 §2](../reports/2027-01-01-voice-call-batch0-feasibility.md)。

## 7. 故障处置与回滚

### 7.1 coturn 故障

- 现象：已有通话在约 2.9 秒内 `disconnected`；新通话无 relay 候选、无法建立媒体；文字聊天、登录、API 不受影响。
- 处置：`systemctl status coturn` → `systemctl restart coturn` → 按 §6 验证；检查 `journalctl -u coturn -n 100 --no-pager`、证书有效期、NTP、防火墙与端口段。
- 若是端口耗尽：先按 §5 观察 `ss -unpa | grep turnserver | wc -l`，临时降低并发/等待旧通话释放；计划扩容端口段或迁 TURN（改配置前先备份并同步防火墙与文档）。

### 7.2 回滚端口段扩容（恢复到 41 个端口）

```bash
cp -p /etc/coturn/turnserver.conf.bak.20270101-183949 /etc/coturn/turnserver.conf
systemctl restart coturn
# 同步把轻量防火墙规则改回：--Port 49160/49200 --Remark 'coturn relay UDP 49160-49200'
# 并同步回改设计 §8.3、capacity-and-reliability.md §10 与本手册；注意此时按最坏 42 socket/通只能撑约 0–1 通，不建议回滚。
```

### 7.3 停止/回滚其他组件

- 紧急停 coturn：`systemctl stop coturn` 只影响语音通话，文字链路与 API 保持正常；恢复后新通话可用。
- 回滚 imserver 镜像 / App / Web 静态资源按 [release.md](release.md) 与计划发布顺序反向执行，只影响通话入口/信令，不影响聊天。
- 回滚 Django TURN 配置（`TURN_URLS`/密钥）前先向主人确认；缺失配置时凭证接口按设计返回 503/50303。
- 发布顺序固定：coturn → Django `TURN_URLS`/`TURN_SHARED_SECRET` 与凭证接口 → imserver 新镜像 → Web → App；任一步失败只影响语音通话，文字聊天与语音消息照常，回滚按相反顺序（App/Web → imserver 镜像 → Django 配置）。部署只认合并后的 `origin/main` SHA，部署前先跑 `python scripts/deploy_gate.py` 并记录回滚点；发版动作与 `deploy/**` 由主人执行。
- 待发布：Web 通话 UI 与 App 新版本（批次 3/4）目前只在 `origin/main`，生产 Web 仍是无通话 UI 的旧构建、APK 仍为 1.0.32；发布前按计划「发布顺序、回滚与最终验收清单」完成 Web 真实浏览器/`relay`、App↔Web/Web↔Web 与手机 4G/5G 复验。

## 8. 常见问题

| 现象 | 排查 / 处理 |
|---|---|
| 443 端口冲突 | 443 归 nginx；coturn 只用 3478 与 5349，不要共用 443 |
| STUN/TURN 连不上 | 查轻量防火墙与系统防火墙是否放通 3478 TCP+UDP、5349 TCP、relay UDP 49160–50159；`ss -lntup` 查监听；外网用 §6.2 探测 |
| 凭证申请失败 503/50303 | Django `.env` 的 `TURN_URLS` 或 `TURN_SHARED_SECRET` 缺失/为空；若 404 先核对生产后端 SHA 是否已到含批次 2 的 `origin/main`（当前 `2ddf7f40`） |
| TURN Allocate 401/403 | 检查 Django 与 coturn 的 `TURN_SHARED_SECRET` 是否一致、时钟是否同步（NTP）；临时凭证默认 2 小时 |
| 通话建立失败、提示「无法建立语音连接，请检查网络」 | 常见为 TURN 未启动、端口未放通、relay 端口耗尽（§5）、证书过期或客户端媒体/权限问题；按 §6 验证并查 20 秒客户端超时 |
| UDP 不通 | 确认 `TURN_URLS` 含 TLS 5349 兜底；企业网络可能限制 UDP |
| 证书续期后 TLS 5349 失败 | 新证书未复制到 `/etc/coturn/certs/` 或未 reload/restart coturn；检查 `notAfter` 与权限（coturn 用户可读） |
| 找不到 `turnutils_stunclient` | EPEL coturn 4.19.2 不提供；用 §6.2 Python 客户端或测试页 |
| 日志隐私 | 日志不得包含 SDP、ICE 候选、TURN `credential`、完整 `call_signal`、媒体内容或密钥；排障时不要打印 `.env`/密钥文件 |

## 9. 遗留与后续

- **TURN_URLS 精简未实施**：按「改 TURN_URLS 前先向主人确认」约束，2027-01-01 选择「扩大端口段」路线，维持 3 个 URL；若主人决定精简为 UDP + TLS 或单 URL，需同步更新设计 §8.3、容量页 §10、本手册与生产 `.env`，并重算并发保护上限。
- **证书续期钩子未自动化**：当前为手动复制证书 + reload；当前证书 2027-03-28 到期，续期后需人工操作并复查 TLS 5349。
- **4G/5G 真机复验与真人听音**仍待主人完成。
- **Web/App 待发布与真机验收**：批次 3/4 代码已合并但生产 Web 仍为 2027-01-01 无通话 UI 的构建、APK 仍为 1.0.32；Web 真实浏览器/`relay`、App↔Web、Web↔Web 与手机 4G/5G 复验完成后再按 §7.3 顺序发布。
