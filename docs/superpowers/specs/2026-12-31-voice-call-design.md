# 语音通话 MVP 设计（1 对 1 语音 · App 与网页互通 · TURN 中继）

状态：设计稿，待主人评审。本文只描述设计，不包含实现；实施计划在评审通过后另行编写。

日期：2026-12-31

## 1. 结论摘要

首版新增一个**独立的语音通话模块**，不复用、也不改动聊天消息模型：

- 媒体：WebRTC 纯语音，默认且**强制走 TURN 中继**（`iceTransportPolicy` 固定为 `relay`），不让音视频走 P2P，避免把公网 IP 暴露给对端，也减少家庭/移动网络 NAT 差异。
- 信令：复用现有登录后的 IM WebSocket（`/im/ws`），新增一组 `call_*` 帧；imserver 负责鉴权、关系校验、呼叫状态机和 SDP/ICE 转发。
- 中继：自建 coturn，同一台 2C2G 服务器起步；TURN 临时凭证由 Django 用 coturn 共享密钥现算，不在客户端保存固定密码。
- 范围：只做 1 对 1 语音，App 与网页互通；双方 App/网页正在使用且连着 IM 时才能通话。首版不保存通话记录、不接离线推送、不录音、不审核通话内容。
- 不在首版做：群聊/视频、后台来电、锁屏保持通话、信令断线重连、ICE restart、跨实例通话、通话记录/未接来电气泡。

关键取舍与边界：

| 决定 | 首版口径 | 为什么 |
|---|---|---|
| 媒体路径 | WebRTC + 强制 TURN 中继 | 不暴露对端 IP；跨网络最稳；2C2G 低并发可承担语音中继 |
| 信令通道 | 复用现有 IM WebSocket | 登录、鉴权、多端在线、配对/拉黑已有；不新建账号与长连接体系 |
| 服务端状态 | imserver 进程内内存态，不落库 | 当前在线会话表本身就是单进程内存；首版不需要持久化，避免迁移与消息契约联动 |
| 通话记录 | 不写消息、不落库 | 新消息类型会同时牵动三端协议、历史、摘要、未读、撤回/删除，风险远大于首版价值 |
| 前台边界 | 只保证双方在前台时可见来电；App 退后台/锁屏、网页标签页隐藏时结束当前通话，不展示后台来电 | 项目已明确不做离线推送；不在本期引入推送与 Android 前台服务/原生来电界面 |
| TURN 凭证有效期 | 2 小时（7200 秒） | coturn 在 TURN refresh 时仍校验凭证时间戳；10 分钟会让较长通话中途失效。用 TURN 配额与限流控制滥用，代价是泄露窗口较长 |

## 2. 背景、目标与已拍板边界

### 2.1 现状（可复用的东西）

- 自建 IM 是唯一后端：`imserver/` 同时提供 WebSocket（:9100）与 HTTP（:9101），消息、在线会话、多端在线、已读、限流都在这里；没有其它 IM 后端可回退。
- 账号鉴权：Django 发 Bearer JWT 和 IM token（带 `sv` / `ct`）；imserver 校验 IM token、端类型和会话版本。一个账号可同时在线 1 个 App + 1 个网页，同一类端互顶。
- 关系规则：发消息前校验双方已配对且不存在双向拉黑，见 `imserver/src/service/message_service.cpp` 的发送路径；未配对直接 40302，拉黑直接 40302。
- 协议契约：WebSocket 帧的唯一线上样例是 `imserver/tests/fixtures/ws/{client_to_server,server_to_client}.json`，改动必须 imserver / App / Web 四处同改并由测试钉住（见同目录 README）。
- 客户端：App 的 IM 事件分发在 `app/lib/im/self_im_client.dart`，全局 IM 登录态由 `im_manager.dart` 管理；Web 的对应实现是 `web/src/im/self/client.ts`。两端根组件分别是 `app/lib/app.dart` 与 `web/src/App.vue`。
- 视觉规范：App 与 Web 都只使用「余烬 Ember」现有组件与 token（`docs/superpowers/specs/2026-11-23-ui-redesign-ember-design.md`）；本功能不新增视觉 token。

已存在但会影响本设计的硬限制：

- WebSocket 单帧上限目前是 **8192 字节**（`imserver/src/config.h` 的 `max_frame`，环境变量 `IM_MAX_FRAME`）。带 ICE 候选的 SDP 很容易超过它。
- imserver 的在线会话表 `SessionRegistry` 是进程内单实例；没有跨实例路由。
- 项目已经决定不做离线消息推送；首版不能承诺 App 被杀掉后响铃。

### 2.2 目标（首版验收以这些为准）

1. 已配对、未拉黑的两人可以互相发起 1 对 1 语音通话；App↔App、App↔Web、Web↔Web 都可用。
2. 支持呼叫、接听、拒绝、主叫取消、双方挂断、30 秒无人接听超时、忙线提示。
3. 接听后交换 SDP/ICE 并建立语音；双方都有声音，可静音、可挂断；App 可切换扬声器/听筒。
4. 一个账号同时有 App 和网页在线时，来电都响；最先接听的那台接通，另一台停止响铃并显示「已在其他设备接听」。
5. 媒体只走 TURN；不出现 host/srflx 类型的已选候选，对端拿不到对方公网 IP。
6. 未配对、双向拉黑、邀请自己、对方不在线/版本不支持、双方忙、非法 call_id、非参与方转发信令、重复接听等路径全部有确定结果且不崩溃。
7. 通话事件不写消息、不改会话摘要、不改未读数、不产生离线补拉；不录音、不存储 SDP/ICE/媒体；日志不包含这些内容。
8. 测试与真机跨网络验收通过；coturn 故障、imserver 重启只影响在途通话；恢复后登录和文字聊天照常。

### 2.3 非目标（首版明确不做）

- 离线/后台来电通知、推送通道、Android 全屏来电界面、原生 CallKit/ConnectionService。
- 完整后台/锁屏保持通话（Android 前台服务）、Web 隐藏标签页继续通话。
- 视频通话、屏幕共享、多人通话、通话中加人、通话转接。
- 录音、通话内容审核、转写、实时字幕。
- 通话记录、未接来电列表、聊天中的通话气泡、未读角标、通话计费。
- 通话中信令断线重连、ICE restart、网络切换无缝续接。
- P2P 模式开关、按用户灰度、白名单通话权限（只沿用现有配对/拉黑规则）。
- 自建 SFU / 媒体服务器。

## 3. 方案对比

| 方案 | 媒体路径 | 优点 | 代价 | 结论 |
|---|---|---|---|---|
| A. WebRTC + 强制 TURN 中继（推荐） | 双方各自连 coturn，由 TURN 转发 | 不暴露对端 IP；NAT/网络差异最小；不依赖第三方；2C2G 低并发可行 | 服务器承担全部语音流量；要自建 coturn、开 UDP/TLS 端口、维护证书与配额 | **首版采用** |
| B. WebRTC P2P + TURN 兜底 | 能打洞则直连，失败才中继 | 省服务器流量；延迟通常更低 | 对端可能拿到你的公网 IP；要处理更多 ICE/NAT 失败场景；测试矩阵更大 | 首版不用；以后在带宽吃紧且接受 IP 暴露时再评估 |
| C. 商业 RTC SDK（腾讯 TRTC、声网等） | 第三方全球/全国网络 | 省中继运维；跨网络通常更省心；后续做多人/视频更容易 | 第三方依赖与费用；媒体经过第三方；与项目自建优先的取向不一致 | 仅作为 coturn 在目标网络不可用时的备选，不在本期实现 |
| D. 自建 SFU（LiveKit / mediasoup / Janus） | 服务器转发并解码/选路 | 支持多人/视频/弱网切流 | 2C2G 资源和运维成本高；单聊用不上 | 只有以后做群聊/视频才考虑 |

### 3.1 为什么首版强制 relay，而不先 P2P

交友场景里，把公网 IP 暴露给刚配对的陌生人是一个实打实的隐私问题；WebRTC 的候选地址（`host` / `srflx`）会让懂技术的一方看到对方 IP。改成 `relay` 后，双方只看到 coturn 的地址，连接也只需要放通 3478/5349，不再依赖家庭路由器的端口映射。

代价是每通电话的上下行都经过服务器。按 Opus 单声道 32 kbps 加 RTP/SRTP/UDP/IP 开销估算，单个方向约 50–55 kbps；经 TURN 中继后服务器上下行各约 100 kbps，合计约 0.2 Mbps/通，约 90 MB/小时/通（原估算）。**2027-01-01 生产实测校正：2C2G `eth0` 稳态合计约 0.37–0.38 Mbps/通（约 166 MB/h/通），约为该估算的 1.9 倍，疑与同机 relay↔relay 经公网 IP 回环有关（未逐包归因）；口径见 §8.3。** 2C2G 低并发足够；真正的限制是端口占用、流量包和公网带宽，而不是 CPU。

### 3.2 为什么 TURN 凭证是 2 小时，而不是 10 分钟

coturn 的 REST 临时凭证把过期时间戳写进用户名并参与 HMAC。通话中的 TURN allocation 需要周期性 refresh；如果用户名在通话中途过期，较长的通话可能失去中继。因此首版有效期取 **2 小时**，覆盖一次正常语音通话。

这是短期凭证而不是固定密码：泄露后最多在有效期内被他人用于中继，且仍受 TURN 配额和每账号邀请/凭证限流约束。2 小时以上的超长通话不在首版承诺内，需要时在二期做凭证续期或重新分配。

## 4. 总体架构

```text
┌────────────────┐                       ┌────────────────┐
│ App (Flutter)  │                       │ Web (Vue 3)    │
│ 通话控制器      │                       │ 通话 store      │
│ WebRTC 引擎     │                       │ RTCPeerConnection│
└───┬────────┬───┘                       └───┬────────┬───┘
    │        │                               │        │
    │ ①TURN凭证 API（HTTPS，Django）          │        │
    │ ②呼叫信令（复用 IM WebSocket）          │        │
    ▼        ▼                               ▼        ▼
┌───────────────┐   HMAC 现算临时凭证   ┌──────────────────┐
│ Django        │◀──────────────────────│ coturn           │
│ /api/v1/im/...│  共享密钥（服务端 .env）│ STUN/TURN 3478/5349│
└───────┬───────┘                       └────────▲─────────┘
        │ /internal 关系/鉴权（既有）              │ ③ DTLS-SRTP
        ▼                                          │    语音经 TURN 中继
┌────────────────┐   ④ call_* 帧路由/状态机         │
│ imserver (C++) │─────────────────────────────────┘
│ CallManager    │  不解码、不录音、不存媒体
└────────────────┘
```

四类组件各司其职：

1. **Django**：只发短期 TURN 凭证和现有账号/关系资料；不参与一次通话的实时链路，也不转发 SDP。
2. **imserver**：校验 IM 登录态、配对/拉黑、在线能力，维护内存呼叫状态机，转发 SDP/ICE 信令；不承载媒体。
3. **coturn**：提供 STUN/TURN；所有媒体都经它转发；用临时凭证接入，限制可中继的目标网段。
4. **App / Web**：请求麦克风、建 `RTCPeerConnection`、交换 SDP/ICE、播放语音、展示来电与通话界面。

## 5. 一次通话的完整流程

### 5.1 主叫发起 → 被叫接听 → 接通

1. 主叫在已配对的聊天页点「语音通话」。
2. 主叫客户端**先**申请麦克风权限，并调用 Django 取 TURN 临时凭证；任一失败就停在本地报错，不发 `call_invite`。
3. 主叫生成 `call_id`（32 位小写十六进制随机值），本地建立呼叫状态，发 `call_invite`，等待同 `id` 的 `ack`。
4. imserver 把配对/双向拉黑/用户存在性校验交给数据库线程池；通过后在 IO 线程进入 `CallManager`：校验主叫连接具备通话能力、双方都不在通话中、被叫至少有一条支持通话的在线连接，然后登记 `ringing`，返回 `ack`，向被叫所有支持通话的在线连接推 `call_incoming`。
5. 被叫看到全局来电界面；30 秒内未操作，服务端结束并回 `call_ended`（`timeout`）。
6. 被叫点接听：客户端申请麦克风并取 TURN 凭证，成功后发 `call_accept`；若权限或凭证失败，改发 `call_reject` 并提示本地原因。
7. 服务端收到第一个合法 `call_accept`：把这次通话绑定到主叫的发起连接和被叫的接听连接，向被叫回 `ack`，向主叫的绑定连接推 `call_answered`，向被叫其它支持通话的连接推 `call_ended`（`answered_elsewhere`）。之后再来的接听从另一台设备会被拒绝。
8. 主叫收到 `call_answered` 后创建 offer 并通过 `call_signal` 发出；被叫收到 offer 后创建 answer 并回发。双方以 trickle ICE 方式交换候选。`call_signal` 只在两个绑定连接之间转发。
9. 两端 `RTCPeerConnection` 进入 connected 后，UI 显示「通话中」并开始计时。两端只使用 `iceTransportPolicy: "relay"`，媒体由 WebRTC 的 DTLS-SRTP 端到端加密；coturn 只转发加密包。
10. 任一方挂断发 `call_end`；服务端标记结束、通知双方绑定连接（`hangup`）并释放两个账号的占用。任一方在响铃阶段取消/拒绝分别走 `call_cancel` / `call_reject`。

### 5.2 状态机

服务端只有三个业务状态：

```text
idle ──call_invite(accepted by server)──▶ ringing
                                           │
                    ┌──────────────────────┼───────────────────┐
                    │ call_accept          │ call_reject        │ call_cancel / timeout / 断线
                    ▼                      ▼                    ▼
                 accepted                 ended                ended
                    │
                    └── call_end / 绑定连接断开 / 被拉黑 ──▶ ended
```

- `ringing`：主叫与被叫都被占用；服务端保存主叫的发起连接和被叫当前可响铃的连接集合。
- `accepted`：保存主叫绑定连接（发起的那条）和被叫绑定连接（实际接听的那条）；此后只有这两个连接能互发 `call_signal` 和挂断。
- `ended`：只存在于本次处理的返回路径中，处理完即从内存删除并释放占用。
- 「connecting / connected / 通话时长」是**客户端媒体状态**，服务端不感知；这样服务端不依赖 ICE 细节，也不引入额外帧。

## 6. 协议设计

所有帧仍使用现有信封 `{"v":1,"type":"...","id":"...","data":{...}}`；`id` 只用于需要 ack 的控制请求。`call_signal` 是可丢的实时信号，不带 `id`、不 ack（超限或非法时静默丢弃，不回错误帧）。

### 6.1 鉴权能力声明

现有 `auth` 帧的 `data` 增加可选数组 `capabilities`：

```json
{"v":1,"type":"auth","data":{"token":"<IM_TOKEN>","capabilities":["call_audio"]}}
```

- 支持通话的 App 与网页在 `auth` 时声明 `call_audio`；不声明或老版本没有该字段的连接，服务端视为不支持通话。
- 服务端只向声明了 `call_audio` 的连接投递 `call_incoming`，也要求 `call_invite` 的发起连接具备该能力。老客户端因此不会被推来电，也不会因为不认识新帧而异常。
- 这个字段可省略，旧客户端兼容；但 `auth` 的共享 fixture 要补上 `capabilities`，三端测试一起更新。

### 6.2 上行帧

| type | id | data | 语义 |
|---|---|---|---|
| `call_invite` | 必填 | `{call_id, to}` | 发起呼叫；`to` 是 IM id（如 `u2`），`call_id` 由主叫生成 |
| `call_accept` | 必填 | `{call_id}` | 被叫接听；只有当前 `ringing` 的被叫任意支持通话的连接可以接听，先到者胜 |
| `call_reject` | 必填 | `{call_id}` | 被叫拒绝（响铃阶段） |
| `call_cancel` | 必填 | `{call_id}` | 主叫取消（响铃阶段）；只接受主叫发起连接 |
| `call_end` | 必填 | `{call_id}` | 挂断（已接听阶段）；只接受两个绑定连接 |
| `call_signal` | 无 | `{call_id, signal}` | 仅 `accepted` 阶段，在两个绑定连接间透传 `signal` 对象 |

`call_id` 规则：32 个小写十六进制字符（128 位随机数），客户端用密码学安全随机源生成。服务端校验格式；全局唯一，同 `call_id` 冲突返回错误。同一发起连接在 `ringing`/`accepted` 状态重复发送相同 `(call_id, to)` 的 `call_invite` 视为幂等成功，不重复响铃。

`call_signal.signal` 是不透明 JSON 对象，例如：

```json
{"kind":"offer","sdp":"v=0..."}
{"kind":"answer","sdp":"v=0..."}
{"kind":"candidate","candidate":{"candidate":"candidate:...","sdpMid":"0","sdpMLineIndex":0}}
```

服务端不解析 SDP/候选的语义，只校验：`signal` 是对象、序列化后不超过 16384 字节、调用处于 `accepted`、发送者是两个绑定连接之一；不合法直接丢弃（`call_signal` 不返回错误）。

### 6.3 下行帧

| type | data | 发给谁 |
|---|---|---|
| `call_incoming` | `{call_id, from, from_profile:{nickname, avatar}, ts}` | 被叫所有支持通话的在线连接；`from_profile` 由服务端查库填充，不用客户端提供的值 |
| `call_answered` | `{call_id, peer}` | 主叫的绑定连接；`peer` 是被叫 IM id |
| `call_signal` | `{call_id, signal}` | 通话对端的绑定连接，原样转发 |
| `call_ended` | `{call_id, reason}` | 按状态发给相关连接，见 §7.4 |

`reason` 是固定枚举（客户端遇到未知值按 `hangup` 处理，仅显示「通话已结束」）：

| reason | 何时出现 | 典型文案 |
|---|---|---|
| `hangup` | `accepted` 后任一方 `call_end` | 通话已结束 |
| `rejected` | `ringing` 时被叫 `call_reject` | 对方已拒绝 |
| `cancelled` | `ringing` 时主叫 `call_cancel` | 对方已取消 |
| `timeout` | 30 秒无人接听 | 对方未接听 / 未接听 |
| `peer_disconnected` | 绑定连接断开，或响铃时一方已无可用连接 | 连接已断开 |
| `blocked` | 通话期间任一方被拉黑 | 通话已中断（不暴露「被拉黑」细节） |
| `answered_elsewhere` | 某台被叫设备接听后，通知被叫其它响铃设备 | 已在其他设备接听 |

### 6.4 ack 与错误

- 成功的控制请求回现有通用 ack：`{"v":1,"type":"ack","id":"<id>","data":{"ok":true}}`。
- 失败沿用 `{"v":1,"type":"error","data":{"code":...,"message":"..."}}`，**对带 `id` 的通话控制请求额外带上同一个 `id`**，例如：

```json
{"v":1,"type":"error","id":"call-invite-1","data":{"code":40302,"message":"尚未配对或已被拉黑"}}
```

- 客户端处理错误时：如果帧里有 `id` 且本地有对应的待决请求，只让该请求失败；没有 `id` 的旧错误帧维持现有行为。这避免多个并发请求被一个错误一起判失败。
- 首版不新增业务码；沿用既有码值：

| code | 文案（示例） | 触发 |
|---|---|---|
| `40302` | 尚未配对或已被拉黑 | 未配对、双向拉黑、对方账号不存在（不暴露存在性） |
| `42201` | 对方不在线或版本不支持语音通话 | 被叫没有支持通话的在线连接 |
| `42201` | 你正在通话中 / 对方正在通话中 | 一方已被占用 |
| `42201` | 通话已结束 / 通话已在其他设备接听 / 只能在发起设备操作 | 状态或绑定连接不允许该操作 |
| `42901` | 邀请过于频繁 / 操作过于频繁 | 触发限流 |
| `50001` | 服务暂不可用 | 数据库等内部异常，沿用现有 `run_db` 兜底 |

### 6.5 限流与帧长

| 项目 | 值 | 说明 |
|---|---|---|
| WebSocket 读取上限 `IM_MAX_FRAME` | 默认从 8192 提升到 **65536** 字节 | 给带候选的 SDP 留空间；其它业务上限不变（文本 2000 字等） |
| `call_signal` 业务上限 | 序列化 `signal` ≤ **16384** 字节 | 只对通话信令；超限静默丢弃 |
| 每连接通话控制帧 | 5 帧/秒，突发 10 | `call_invite/accept/reject/cancel/end` 共用；超限回 `42901`（带 id） |
| 每连接 `call_signal` | 20 帧/秒，突发 40 | 超限静默丢弃，避免候选洪泛 |
| 每账号呼叫邀请 | 5 次/分钟 | Redis 固定窗口（与现有发送配额同模式），超限回 `42901` |
| 单次响铃超时 | 30 秒 | `IM_CALL_RING_TIMEOUT_MS`，测试环境可调短 |
| 已接听通话最长时长 | 服务端不限制 | 客户端媒体连接失败/超时由客户端结束；TURN 凭证过期限制见 §3.2 |

### 6.6 兼容性

- 新帧全部是新增 type；不声明 `call_audio` 的旧连接不会收到 `call_incoming`，旧服务端收到 `call_*` 会按现有逻辑回「未知帧类型」，不会崩溃。
- 发布顺序必须是 **coturn + Django + imserver 先上，再上 App/Web**；App 与 Web 可以分别上线，因为能力声明决定谁会被响铃。
- 协议样例必须补 `call_invite`、`call_accept`、`call_reject`、`call_cancel`、`call_end`、`call_signal`（上行）与 `call_incoming`、`call_answered`、`call_signal`、`call_ended`（下行），并同步更新三端契约测试。

## 7. imserver 设计

### 7.1 组件与职责

- 新增 `CallManager`（`imserver/src/service/`）：维护 `call_id → Call`、`uid → call_id` 占用索引、每个通话的绑定连接和响铃定时器；只做状态迁移和决定「该向哪些连接发什么帧」。
- `WsSession`：解析 `call_*` 帧、做每连接限流、把需要查库的校验丢给 `db_pool`；在数据库结果返回后进入 `CallManager`。发送通过 `SessionRegistry` 完成。
- `SessionRegistry`：新增按具体连接（`session_id`）发送、按 `call_audio` 能力筛选/发送、判断某账号是否还有支持通话的在线连接。
- `frames.h`：新增 `call_incoming_frame`、`call_answered_frame`、`call_signal_frame`、`call_ended_frame` 以及带 `id` 的错误帧构造函数；所有帧构造集中在这里，供 fixture 测试复用。
- `HttpApi`：`/internal/blacklist` 的新增分支成功后调用 `CallManager::end_between(a, b, "blocked")`，让在途通话立即结束。

### 7.2 连接身份与多端

不能只用 `(uid, client_type)` 识别连接：同端顶号时，旧连接的关闭回调可能晚到，如果只按端类型判断，会误挂断新连接刚接起的通话。每个 `WsSession` 分配一个进程内唯一的 `session_id`（单调递增整数即可，不对外暴露），`CallManager` 绑定 `session_id`。

- `ringing`：`caller_session_id` = 发起 `call_invite` 的连接；被叫不预先绑定，`call_incoming` 扇出给被叫所有支持通话的连接。
- `accepted`：`callee_session_id` = 第一个成功 `call_accept` 的连接；此后 `call_signal`/`call_end` 只认这两个 `session_id`。
- 主叫的另一台设备没有参与发起，不显示呼叫界面，也不能操作这次通话。
- 被叫其它设备收到 `answered_elsewhere` 后停止响铃；它们再发 `call_accept`/`call_signal`/`call_end` 会被拒绝。
- 关闭连接时，服务端先完成注销，再调用 `CallManager::on_disconnect(uid, session_id)`；`CallManager` 用 `session_id` 判断是否为绑定连接，避免旧连接误伤新连接。

### 7.3 关系校验与占用规则

- 邀请前必须回库校验：`caller != callee`、双方已配对、不存在任一方向拉黑、被叫用户存在；校验复用现有发送路径的配对/黑名单仓库，不另写第二套判定。未通过统一回 `40302`，不区分「未配对」「已拉黑」「用户不存在」。
- 接听时再做一次配对和双向拉黑校验；若期间关系变化，拒绝接听并结束来电。
- 任意时刻每个 `uid` 最多占用一个通话（`ringing` 也算占用）：同一用户被邀请时若已在通话中，新的邀请失败并提示「对方正在通话中」；自己发起时若已在通话中，提示「你正在通话中」。
- 被叫必须在至少一条支持通话的在线连接；只有旧版本在线时，`call_invite` 返回 `42201`，不进入 `ringing`。
- 处于 `ringing` 的被叫在其它设备上接听后，其它设备只收 `answered_elsewhere`；`ringing` 期间被叫只有一台设备时，该设备断开即释放占用并通知主叫 `peer_disconnected`。

### 7.4 各状态下的通知对象

| 事件 | 发给 |
|---|---|
| `call_incoming` | 被叫所有支持通话的在线连接 |
| `call_answered` | 主叫绑定连接 |
| `call_signal` | 通话对端的绑定连接（只发一条，不扇出） |
| `call_reject` 成功 | 主叫绑定连接 + 被叫其它支持通话的连接（`rejected`）；回拒绝者 `ack` |
| `call_cancel` 成功 | 被叫所有支持通话的连接（`cancelled`）；回主叫 `ack` |
| 响铃超时 | 主叫绑定连接 + 被叫所有支持通话的连接（`timeout`） |
| `call_end` 成功 | 主叫与被叫的绑定连接（`hangup`）；回发起者 `ack` |
| 被叫某台接听 | 主叫绑定连接收 `call_answered`；被叫其它支持通话连接收 `call_ended`（`answered_elsewhere`）；回接听者 `ack` |
| 主叫绑定连接在 ringing 关闭 | 被叫所有支持通话的连接收 `peer_disconnected` |
| 被叫在 ringing 已无支持通话连接 | 主叫绑定连接收 `peer_disconnected` |
| accepted 任一绑定连接关闭 | 另一绑定连接收 `peer_disconnected` |
| 拉黑导致结束 | 按当时状态发给主叫绑定连接/被叫所有支持通话连接或两个绑定连接（`blocked`） |

同一条 `call_ended` 可能同时伴随 `ack` 到达，客户端按 `call_id` 幂等处理；重复结束不报错。

### 7.5 并发、超时与生命周期

- `CallManager` 被多个 IO 线程访问，自身用互斥锁保护状态；锁内只改状态和生成待发送帧，锁外调用 `SessionRegistry` 发送（避免持锁做 IO）。
- 回库校验在 `db_pool` 完成，结果 post 回会话执行器再进入 `CallManager`；`CallManager` 本身不碰数据库。
- 响铃定时器由 `CallManager` 的 `steady_clock` 定时器驱动；超时与人工操作竞争时，先取得锁者生效，另一个看到状态已变即无操作。
- 只做 `ringing` 超时；`accepted` 没有服务端最长时长计时器。
- `accepted` 阶段没有断线宽限期：绑定连接一断，服务端就结束通话并通知对端。首版不做重连/ICE restart。
- imserver 进程重启会丢掉全部通话状态，现有 WS 也会断开，客户端随连接关闭结束通话；文字聊天恢复后不受影响。

### 7.6 配置项

| 配置 | 默认 | 说明 |
|---|---|---|
| `IM_CALL_RING_TIMEOUT_MS` | `30000` | 响铃超时；测试可调短 |
| `IM_MAX_FRAME` | `65536`（由 8192 提升） | WS 单帧读取上限 |
| `IM_CALL_SIGNAL_MAX_BYTES` | `16384` | `call_signal.signal` 业务上限 |
| `IM_CALL_INVITE_PER_MINUTE` | `5` | 每账号每分钟呼叫次数 |

## 8. TURN 与 Django 临时凭证接口

### 8.1 接口

`POST /api/v1/im/call/turn_credentials`（需要 Bearer JWT；无请求体）。

- 权限：沿用全局登录权限和重封禁拦截；被重封禁账号由全局类直接 403。
- 限流：新增 `TurnCredentialThrottle`（`UserScopedThrottle`，scope 为 `turn_credentials`，额度 **60 次/小时/账号**），避免凭证接口被刷。
- 生成：用 `TURN_SHARED_SECRET` 对 `username = "<expiry_unix_seconds>:u<账号id>"` 做 HMAC-SHA1，再做标准 Base64 得到 `credential`；`expiry = now + ttl`。
- 返回字段（`application/json`）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `urls` | string[] | 来自 `TURN_URLS`，按逗号分隔原样返回；首版口径为 3 个 TURN URL（`turn:…:3478?transport=udp`、`turn:…:3478?transport=tcp`、`turns:…:5349?transport=tcp`，见 §8.2/§8.3；改 `TURN_URLS` 前需主人确认并同步 §8.3） |
| `username` | string | `<过期unix秒>:u<账号id>` |
| `credential` | string | Base64(HMAC-SHA1(secret, username)) |
| `ttl` | int | 有效秒数，默认 7200 |

- 配置（Django 环境变量/`settings`）：`TURN_URLS`（必须非空；首版 3 个 TURN URL 见 §8.2/§8.3，改前需主人确认）、`TURN_SHARED_SECRET`（必须非空，至少 32 字节随机值）、`TURN_CREDENTIAL_TTL_SECONDS`（默认 7200）。缺少 `TURN_URLS` 或密钥时返回 `503` + 新业务码 `50303`（`TURN_UNAVAILABLE`），不要返回空配置或 500。
- 新增 `TURN_UNAVAILABLE = 50303` 到 `config/error_codes.py`，并同步 `docs/api/errors.md`（遵守一码一义，前 3 位为 HTTP 状态码）。
- 响应路径只做本地 HMAC 计算，不访问任何第三方网络，符合项目纪律。
- 接口实现落在 `chatapp/im/views.py`、`chatapp/im/urls.py`、`chatapp/im/throttles.py`、`chatapp/im/serializers.py`；按接口契约同步 `docs/api/im.md`，由命令重生成 `docs/api/openapi.yml` 与 `web/src/api/schema.d.ts`。

### 8.2 coturn 部署要点（由主人按运维文档执行）

- 与业务同机起步，独立进程/容器（建议 systemd 或独立 compose 服务名），不经过 nginx；使用现有域名的证书给 TURN over TLS。
- 监听与端口：
  - `listening-port=3478`：放通 UDP/TCP；
  - `tls-listening-port=5349`：放通 TCP/TLS；
  - relay 端口段 `min-port=49160`、`max-port=50159`（1000 个 UDP 端口；按每端最多 7 个网络 ID × 3 个 TURN URL × 两端 = 42 个 relay socket/通计算，并发保护上限 20 通，见 §8.3）；阿里云轻量防火墙和系统防火墙同时放通 UDP 49160–50159。2027-01-01 生产已按此修改并验证。
  - 443 当前由 nginx 占用，不分配给 coturn；除非以后给 coturn 独立公网 IP，否则不要尝试共用 443。
- 认证：`use-auth-secret` + `static-auth-secret`（与 `TURN_SHARED_SECRET` 相同），不配置固定静态用户；`realm` 使用站点域名。
- 安全：CLI 关闭（不设置 `cli-password`；coturn 4.19.2 已移除 `no-cli` 选项）、`no-multicast-peers`，并用 `denied-peer-ip` 拒绝回环、私有网段、链路本地和 IPv6 本地段（`127.0.0.0/8`、`10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`169.254.0.0/16`、`::1`、`fc00::/7`、`fe80::/10`），防止把中继当跳板访问内网。
- 时间同步：TURN 凭证的时间戳由 coturn 校验，Django 与 coturn 必须都启用 NTP；若以后把 coturn 迁到另一台机器，两边都要校时。
- 观测：首版不新增采集组件；用 imserver 的通话指标和主机/阿里云带宽监控观察 TURN 使用量。若以后 TURN 独立部署，再补 coturn 自带统计/日志采集。
- 部署不修改 `deploy/**`（该目录只能由主人改）；步骤、示例配置片段、回滚与排障写进新的常驻运维文档 `docs/ops/voice-call.md`，并从 `docs/ops/runbook.md` 链接过去。

### 8.3 容量口径（2027-01-01 批次 0 实测修正）

- **带宽**：生产 2C2G 上两端 Opus 各约 32.5 kbps 时，`eth0` 稳态合计约 **0.37–0.38 Mbps/通**（约 166 MB/h/通），约为原 0.2 Mbps 估算的 **1.9 倍**；推测与同机 relay↔relay 经公网 IP 回环（hairpin）有关，未逐包拆分归因。按 0.37 Mbps 计：5 通 ≈ 1.85 Mbps（约 0.83 GB/h），20 通 ≈ 7.4 Mbps（约 3.3 GB/h）；200 Mbps 带宽不是首要限制，端口占用与流量包才是。
- **TURN_URLS**：首版维持 3 个 TURN URL（UDP 3478、TCP 3478、TLS 5349；每个 URL × 客户端每个网络 ID 都会产生一路 relay allocation）。**改 `TURN_URLS` 前需主人确认，并同步重算本节与 [capacity-and-reliability.md §10](../../ops/capacity-and-reliability.md)**。
- **端口段与并发保护上限**：relay 端口段 `min-port=49160`、`max-port=50159`（1000 个 UDP 端口；阿里云轻量防火墙与系统防火墙同步放通 UDP 49160–50159）。按最坏口径每端最多 7 个网络 ID × 3 个 URL = 21 个 allocation，两端合计 **42 个 relay socket/通**；20 × 42 = 840 ≤ 1000，因此首版**并发保护上限取 20 通**。批次 0 实测单通最坏 19 个 relay socket（多网卡端 15 + 单网卡端 4），按实测比例约可撑 50 通，但只作实测证据；这只是保护上限，不是容量承诺。
- **端口耗尽提示**：端口耗尽或 relay 分配失败时，客户端拿不到 relay 候选，连接在 20 秒内失败并提示「无法建立语音连接，请检查网络」；客户端结束本次呼叫，不重试其它 URL、不降级到 P2P。这是可预期失败路径。运维用 `ss -unpa | grep turnserver | wc -l` 观察 allocation 数；接近上限时经主人确认扩端口段（同步防火墙）或迁 TURN 到独立机器。

## 9. 客户端设计

### 9.1 共同原则

- 通话控制器放在两端**根组件**，不挂在聊天页生命周期里：用户离开聊天页、切换一级页面不会挂断或丢掉来电。
- 媒体引擎和信令通道都通过接口注入，测试用假传输/假 PeerConnection/假媒体引擎；真实 WebRTC 只在真机/真浏览器联调中验证。
- 入口只在已配对的聊天页顶栏出现（电话图标，有可访问名称「语音通话」）；未配对或已解除配对不显示。
- 不新增视觉 token，复用 Ember 现有组件、间距、颜色和动效；来电/通话界面要同时适配浅色和深色模式。
- 通话请求的 `id` 在客户端唯一，等待 ack 有 5 秒超时；超时显示「操作失败，请重试」并清理本地状态。服务端是指挥官，客户端状态以 `call_*` 事件为准，但挂断/取消息可以本地先结束媒体再等服务端确认。
- 所有状态转换幂等：收到未知 `call_id` 的 `call_ended`/`call_answered` 直接忽略；`call_ended` 重复到达不重复提示。

### 9.2 通话状态（客户端）

```text
idle
  ├─ 主叫: 点击并取得权限/凭证 ─▶ inviting ─(ack)─▶ ringing_out
  │                                            ├─(answered)─▶ connecting ─(RTC connected)─▶ in_call
  │                                            └─(ended: rejected/cancelled/timeout/...)─▶ ended
  └─ 被叫: 收到 call_incoming ─▶ incoming ─(accept ack)─▶ connecting ─(offer/answer, RTC connected)─▶ in_call
                                  ├─(reject/cancel/answered_elsewhere/timeout)─▶ ended
                                  └─ 后台/隐藏标签页收到 → 自动发 call_reject，本地回到 idle
connecting: 建本地/远端描述与 ICE；20 秒内未 connected 或 ICE/PeerConnection failed → 发 call_end 并进入 ended
in_call: 显示计时（从 RTC connected 起算）；静音/扬声器/挂断
```

- 响铃期间客户端另设 35 秒本地保险计时（服务端 30 秒超时）；若服务端 `call_ended` 没到，本地清理并提示超时。
- 接听后 20 秒媒体连接超时是客户端行为；两端各自计时，任一端超时都会发 `call_end`，服务端广播 `hangup`，对端显示通话结束。
- 客户端在 `connecting` 阶段收到对端 `call_signal` 前，先缓存 candidate；设置远端描述后再按序添加，避免候选先到报错。
- 被叫点接听并发出 `call_accept` 后即进入准备状态；如果 offer 比 `call_accept` 的 ack 更早到达，客户端按 `call_id` 暂存 `call_signal`，等 ack 后进入 `connecting` 再处理，不能丢帧或直接报错。

### 9.3 App（Flutter / Android）

建议模块划分（路径可在实施计划中微调，但边界不变）：

- `app/lib/im/im_client.dart` / `self_im_client.dart`：新增 `ImCallIncoming`、`ImCallAnswered`、`ImCallEnded`、`ImCallSignal` 事件；新增 `inviteCall`、`acceptCall`、`rejectCall`、`cancelCall`、`endCall`、`sendCallSignal`；`auth` 发送 `capabilities: ["call_audio"]`；错误帧带 `id` 时只失败对应请求。
- `app/lib/im/im_manager.dart`：把新事件纳入穷举 switch（登录态逻辑不消费，但必须显式声明，否则 Dart 穷举检查会红）。
- `app/lib/call/call_models.dart`：通话状态、结束原因、控制符和事件模型。
- `app/lib/call/call_media_engine.dart`：媒体引擎接口（创建音频轨、创建 offer/answer、收发候选、静音、扬声器切换、释放资源）；真实实现使用维护中的 Flutter WebRTC 插件（首选 `flutter_webrtc`，锁定兼容版本）；测试使用假实现。
- `app/lib/call/turn_credentials.dart`：调用 `POST /api/v1/im/call/turn_credentials`，由现有 `ApiClient` 注入鉴权；返回 `urls/username/credential/ttl`。
- `app/lib/call/call_controller.dart`：全局 Riverpod 控制器，监听 IM 事件、管理状态机、定时器、权限、凭证、媒体生命周期与应用生命周期观察。
- `app/lib/features/call/call_overlay.dart`：挂在根组件 `app/lib/app.dart` 上方的全局来电条/全屏通话页；聊天页 `app/lib/features/chat/chat_page.dart` 顶栏只添加电话图标按钮。

App 细节：

- 权限：主叫在发 `call_invite` 前、被叫在发 `call_accept` 前申请麦克风；Android 清单补 `RECORD_AUDIO`；按需声明蓝牙连接权限（具体 Android 12+ 权限名以插件文档为准）。拒绝时主叫不发起；被叫改发 `call_reject` 并显示「需要麦克风权限才能接听」。
- 音频：使用系统音频焦点/语音通信模式；静音只关本地音轨；扬声器/听筒切换调用插件路由接口；系统路由变化（插拔耳机）跟随系统；音频焦点丢失或来电打断时结束通话并释放媒体。
- 生命周期：应用进入 `paused`/`hidden`/`detached` 时，若正在通话立即结束并释放媒体；若只是收到 `call_incoming`，自动发 `call_reject` 并清理来电 UI。应用 `inactive`（例如权限弹窗）不触发结束。
- 首版不申请 `FOREGROUND_SERVICE` / 通知权限，不做后台保持；这符合已拍板 MVP 边界。
- 返回键/系统手势在通话页不退出通话，必须点挂断；挂断后回到原先页面。
- UI 文案示例：`正在呼叫…`、`正在连接…`、`通话中 00:12`、`对方已拒绝`、`对方已取消`、`对方未接听`、`连接已断开`、`已在其他设备接听`、`无法建立语音连接，请检查网络`。

### 9.4 Web（Vue 3）

- `web/src/im/types.ts`、`web/src/im/self/client.ts`：与 App 同构的新事件/方法/能力声明/错误 id 语义。
- `web/src/call/types.ts`：状态与事件类型。
- `web/src/call/media.ts`：基于浏览器原生 `RTCPeerConnection` 与 `navigator.mediaDevices.getUserMedia` 的媒体引擎；严格 `iceTransportPolicy: "relay"`，只用 `audio`。
- `web/src/call/callStore.ts`（Pinia）：全局控制器，订阅 IM 事件、状态机、权限、TURN 凭证、音频元素播放与清理。
- `web/src/api/call.ts`：获取 TURN 凭证的请求模块；路径契约与生成的 `schema.d.ts` 对齐，页面只通过 store 调用。
- `web/src/components/call/CallOverlay.vue`（或同目录等价名）：在 `web/src/App.vue` 根级挂载，负责来电条与通话界面；在 `web/src/features/chat/ChatPage.vue` 顶栏加入口按钮。

Web 细节：

- 仅 HTTPS 或 localhost 可用麦克风；非安全上下文时按钮禁用并提示「当前环境不支持语音通话」。
- 浏览器自动播放策略：来电提示音可能被拦截，必须有明显的视觉来电界面；不申请浏览器 `Notification` 权限，不依赖系统通知。
- `document.visibilityState === "hidden"` 时：在途通话主动 `call_end` 并释放麦克风；收到 `call_incoming` 自动 `call_reject`。
- 页面刷新或路由跳转不保证保持通话（刷新等同断开，服务端按 `peer_disconnected` 结束）；单页路由切换不卸载根级 `CallOverlay`。
- 浏览器不支持 `RTCPeerConnection` 或 `getUserMedia` 时隐藏入口/禁用并给出静态提示，不抛未捕获异常。

### 9.5 前台限制的准确口径

「只在前台可来电」是**产品保证**，不是服务端能精确识别的状态：服务端只知道有没有支持通话的 WebSocket 连接。系统挂起 App 或浏览器标签页后，客户端代码可能无法及时回帧，此时来电会在服务端响铃至 30 秒超时，主叫看到「未接听」；被叫不会收到通知。App/Web 仍有执行机会时，会按 §9.3/§9.4 自动拒绝。首版不承诺后台可见、后台响铃或锁屏接听。

## 10. 安全与隐私

- 媒体加密：WebRTC 使用 DTLS-SRTP；coturn 只转发加密包，不看内容、不录音。
- 防 IP 泄露：客户端固定 `iceTransportPolicy: "relay"`；验收要求选中候选对类型为 `relay`。服务端只在配对用户间转发 SDP/ICE，且只在绑定连接之间转发。
- 鉴权：每个帧都以已鉴权 `WsSession` 的 `uid` 为准，绝不信任帧里自报的身份；`call_signal`/`call_end` 只接受绑定连接；被叫接听与主叫发起都校验 `session_id` 与状态。
- 关系与防骚扰：只允许已配对且无双向拉黑的用户；每账号同一时间一通电话；邀请 5 次/分钟；凭证接口 60 次/小时；帧大小与速率受限；拉黑立即挂断。
- 日志：不记录 SDP、ICE 候选、TURN `credential`、媒体内容或完整 `call_signal`；只允许记录调用 `call_id` 摘要/类型/结果等元数据，且不记录昵称头像等非必要信息。
- 服务端无状态泄漏：通话状态进程内、结束即删除；不写数据库，不写消息，不落日志文件中的持久明文。
- TURN：只使用临时凭证；`TURN_SHARED_SECRET` 只存在服务端 `.env`，不进客户端包、不进仓库；coturn 拒绝私有/回环/链路本地目标，避免成为内网跳板。
- 内容治理：首版不录音、不做语音内容审核；可依赖的手段只有配对/拉黑/举报（举报仍走现有资料与聊天举报入口，不新增通话录音证据）。这是产品上已接受的限制，若以后要求通话内容审核或存证，必须重新评估隐私、合规与存储方案。

## 11. 数据、兼容与回滚

- **无数据库迁移**：不加表、不改消息表/会话表/未读表，不新增消息 kind；`docs/api/openapi.yml` 只因新 TURN 凭证接口变化。
- **无 Redis 通话状态**：只用 Redis 做邀请频率窗口（`im:call:invite:<uid>:<分钟>`，TTL 120 秒）；通话本体在 `CallManager` 内存。
- **兼容**：新帧可加性扩展；旧客户端不声明 `call_audio` 不会被响铃，也不显示通话入口；旧 imserver 会忽略/拒绝新帧但不崩溃。
- **部署顺序**：coturn 与 Django 配置 → Django 凭证接口 → imserver 新镜像 → Web → App。任一步失败，文字聊天和语音消息不受影响。
- **回滚**：由于无迁移、无消息格式变化，可直接回滚对应组件镜像/静态资源/APK；回滚 imserver 后新客户端呼叫会收到「未知帧类型」/失败，但聊天保持可用。回滚 App/Web 后旧版本不声明通话能力，不会被响铃。
- **故障影响**：coturn 故障 → 无法建立媒体/新通话失败，已有通话可能中断；Django 凭证接口故障 → 无法发起或接听；imserver 故障 → 在途通话结束、信令不可用，WS 重连恢复聊天。

## 12. 验收与测试

### 12.1 自动化验证（按栈分别执行，实施时用仓库唯一入口）

| 范围 | 验证 | 重点用例 |
|---|---|---|
| 协议契约 | `bash scripts/verify.sh contract` + imserver/App/Web 各自契约测试 | 共享 fixture 新增帧；`auth` 能力字段；带 id 的错误帧；未知帧不影响旧客户端 |
| imserver | `bash scripts/verify.sh imserver` | `CallManager` 单测：邀请/接听/拒绝/取消/挂断/超时/忙线/自己/未配对/拉黑/离线/不支持能力/重复邀请幂等/先接听者胜/其余设备 `answered_elsewhere`/非法 signal/非绑定连接操作/绑定连接断开/拉黑中断；集成测试覆盖真实 WS 帧与多端 |
| 后端 | `bash scripts/verify.sh backend` | TURN 凭证接口需登录、重封禁 403、HMAC-SHA1 与 TTL 正确、配置缺失 503+50303、每分钟/每小时限流、无第三方调用；API 文档与 schema 覆盖门禁 |
| Web | `bash scripts/verify.sh web` | 假传输 + 假媒体引擎的 store 状态机/权限失败/事件乱序/隐藏标签页结束通话；组件测试来电、接听、拒绝、计时、静音、挂断；`vue-tsc`/eslint |
| App | `bash scripts/verify.sh app` | 同构控制器单测；假媒体引擎；Widget 测试；`flutter analyze` 零告警；`auth` 能力字段与事件穷举 switch |

### 12.2 必须人工/真机完成的验收

自动化测试不能证明真实 WebRTC 与网络可用，以下验收不能省：

1. 真机/真实浏览器两两互通：App↔App、App↔Web、Web↔Web，每种至少一通完整通话；双向语音清楚。
2. 网络：同一 Wi‑Fi、Wi‑Fi↔4G/5G；检查 WebRTC 统计里选中的候选对为 `relay`，对端未暴露公网 IP。
3. 控制路径：接听、拒绝、主叫响铃中取消、30 秒超时、双方挂断、忙线（第三人邀请）、自己在通话中再点呼叫、对方离线、对方旧版本/不支持能力。
4. 多端：同一账号 App+Web 同时在线，来电都响；一端接听后另一端显示「已在其他设备接听」并停止响铃；另一端再点接听失败。
5. 权限与设备：麦克风拒绝、系统设置里撤销权限、耳机/扬声器切换、静音；App 切后台/锁屏结束通话，Web 隐藏标签页结束通话并释放麦克风；确认无后台来电界面。
6. 异常与安全：未配对/拉黑不能呼叫；通话中拉黑立即挂断；绑定连接断网/杀进程后对端在数秒内结束；imserver 重启后通话结束但聊天恢复；Django 凭证接口故障时只有通话不可用。
7. App UI 按仓库规则在安卓模拟器 emulator-5554 逐页手测并留截图；真实 WebRTC 通话还需要至少两台真实设备/两个浏览器加移动网络，模拟器本身不能替代 NAT 验收。
8. 观测：主机网卡流量符合 §8.3 口径（约 0.37–0.38 Mbps/通）、并发 relay 分配不超过端口段上限（保护上限 20 通）；imserver 可看到呼叫开始/结束原因计数；日志无 SDP/ICE/凭证泄露。

### 12.3 文档与契约联动

- `imserver/tests/fixtures/ws/` 及 README：新增全部 `call_*` 帧与 `auth.capabilities`，作为三端唯一线上样例。
- `docs/ops/imserver.md`：补 WS 通话帧、能力声明、帧长/限流配置与 `CallManager` 生命周期说明；`docs/ops/observability.md` 如需新增呼叫指标一并更新。
- `docs/api/im.md`：新增 TURN 凭证接口（含分册首句的接口数）；`docs/api/errors.md`：新增 `50303`；`docs/api/openapi.yml` 与 `web/src/api/schema.d.ts` 只由命令重生成，不手改。
- `docs/ops/voice-call.md`：新建 coturn 部署、证书、端口、NTP、配额、排障与回滚常驻手册；`docs/ops/runbook.md` 加入口。
- `docs/pitfalls/im.md` / `frontend.md` / `web.md`：把本设计已预见的高风险点（SDP 帧长、旧连接误伤、能力声明、自动播放/权限、隐藏标签页）登记为排障条目。

## 13. 实施顺序（评审通过后再做，不在本次范围）

按仓库“一单一条栈”拆，不做大混合提交：

1. **imserver / 协议**：fixture + `CallManager` + `WsSession`/`SessionRegistry` + `frames.h` + `HttpApi` 拉黑钩子 + 测试。
2. **backend**：TURN 凭证接口、新错误码、限流、`docs/api/im.md`、`docs/api/errors.md`、重生成 OpenAPI 与 Web schema。
3. **web**：通话协议接入、通话 store、WebRTC 媒体引擎、全局界面与聊天入口、测试。
4. **app**：Flutter WebRTC 插件与媒体引擎、全局控制器/界面、Android 麦克风权限、测试。
5. **ops/flow**：`docs/ops/voice-call.md` 与 runbook 链接、coturn 部署和端口/证书/回滚说明由主人执行；`deploy/**` 不在此功能 PR 里改。

上线前先完成第 0 步可行性验证：单机 coturn + 两个真实客户端强制 relay 互联，验证端口、证书、NAT、带宽和语音质量；通过后再按上述顺序实现。

## 14. 已知限制与后续演进

- **没有后台/离线来电**：项目已决定不做离线推送；本设计的来电只依赖活跃 WebSocket 和客户端执行机会。若以后要微信式随时可接，需要单独立项：推送通道 + Android 前台服务/全屏 Intent 或原生通话界面 + 权限/商店政策评估，复杂度高于通话本身。
- **没有通话记录/未接来电**：二期若要加入，推荐新增消息类型（例如 `kind=call`）或独立通话日志表，但必须显式设计历史、会话摘要、未读、撤回/删除、搜索、离线补拉与三端协议，不能偷偷塞进现有 `custom`。
- **没有断线重连**：首版信令断开即结束；二期可加短宽限期 + `session_id` 重绑 + ICE restart，但要避免旧连接误伤新连接。
- **TURN 2 小时凭证**：超长通话可能失去中继；二期可加凭证刷新/重新分配或缩短凭证有效期并配合续期。
- **单实例限制**：`CallManager` 在线程内内存，imserver 扩容到多实例前必须把在线路由与通话状态一起迁到共享存储/消息总线，不能只把 WS 挂负载均衡。
- **带宽成本**：relay-only 把全部语音放到服务器；监控流量超预期时，可迁 coturn 到独立机器、扩容端口与带宽，或在产品层面重新评估是否允许 P2P（会改变 IP 隐私口径，需重新拍板）。
- **没有音频审核/存证**：通话内容端到端加密且不录音；若要审核或取证，需要新的隐私与合规设计。
- **WebRTC 兼容性**：不同浏览器/系统版本的音频路由、自动播放、蓝牙权限可能不同；以真机验收清单为准，必要时在二期做兼容降级提示。

## 15. 后续功能开发列表（MVP 交付之后）

> 本节是后续需求清单，不是本期实施计划。优先级只表示建议排期，不代表全部都要做；每一项在开工前都应单独出设计/计划并明确验收。三个需要先拍板的方向：**后台来电**（改变“不做离线推送”的决定）、**通话记录进入聊天流**（改变消息契约）、**视频/群聊/录音**（改变媒体架构或隐私口径）。

### 15.1 P1：MVP 上线后第一批建议补齐

| 编号 | 功能 | 范围与设计要点 | 完成口径 |
|---|---|---|---|
| F1 | 通话记录与未接来电 | 服务端记录 call_id、主叫/被叫、发起/接听/挂断时间、结束原因、时长；提供分页查询、未读/已读、删除与保留期策略。首版建议先用**独立通话日志表和接口**，不改消息表；若产品坚持在聊天气泡流中展示，再单独立项新增 `kind=call`，并一起改历史、会话摘要、未读、撤回/删除、搜索、离线补拉和三端协议 | 每通已接听/未接听/被拒/取消的通话双方各有可查询记录；未接来电有未读计数，多端已读同步；删除与保留期生效；不改变现有聊天消息的未读口径；若进聊天流则通过四端契约测试 |
| F2 | 通话中切后台/锁屏保持 | Android 使用前台服务（`microphone` 类型）+ 常驻通知显示“正在通话”并提供挂断；处理通知权限被拒时的降级提示、音频焦点、锁屏返回后的状态恢复。Web 隐藏标签页是否保持需另行拍板，刷新页面始终视为断开 | Android 锁屏/切到其它 App 后通话持续至少 5 分钟，返回 App 状态一致，可从通知栏挂断；通知权限被拒有明确提示，不假装能保持；不出现“结束通话后麦克风仍被占用” |
| F3 | 信令断线重连与网络切换 | 服务端增加短宽限期（时长需压测确定）、连接 `session_id` 重绑、客户端重连后拉取 `call_state` 快照；媒体侧做 ICE restart/候选重发；超宽限或重连失败时双方一致结束。仍须保证旧连接关闭不会误伤新连接 | 短暂断网或 Wi‑Fi↔4G/5G 切换后自动恢复语音，无需用户重拨；对端有明显但有限的音频中断；宽限期满双方都收到结束提示并释放资源 |
| F4 | 终端兼容与音频体验 | Android 蓝牙/有线耳机/听筒/扬声器切换、音频焦点被电话或其它 App 抢占、回声消除/降噪参数；Web 覆盖 Chrome/Safari/Firefox（及可用时的移动浏览器）的麦克风权限、自动播放、音频路由差异 | 固定设备矩阵上的真机手测通过；拔插耳机/切换输出不崩溃；浏览器不支持或用不了麦克风时有明确禁用文案；清理资源后无残留音频会话 |
| F5 | 观测、容量与 TURN 运维 | imserver 指标：活跃通话数、邀请/接听/拒绝/超时/结束原因、媒体建连耗时（客户端上报）、信令错误；coturn 中继分配数与流量（独立部署后采集或纳入主机监控）；设置带宽/并发告警；演练扩容 relay 端口、把 coturn 迁到独立机器 | 看板能看到通话成功率、结束原因分布、建连耗时和 TURN 流量；有一条并发/带宽告警并实际验证；独立 TURN 机器切换不改业务代码；压测确认端口段、带宽和资源上限 |
| F6 | TURN 凭证续期与超长通话 | 处理 2 小时凭证失效：客户端在通话中提前刷新凭证并重建 TURN allocation，或由服务端明确最长通话时长并在到期前提示结束；评估超长通话对配额与流量的影响 | 模拟凭证到期继续通话，语音不中断；若产品选择限制时长，则到期前有可感知提示且双方一致结束；测试覆盖凭证接口失败时的恢复路径 |

### 15.2 P2：体验、治理与规模化

| 编号 | 功能 | 范围与设计要点 | 完成口径 |
|---|---|---|---|
| F7 | 后台/离线来电（推送 + 原生来电界面） | **需先改变“不做离线推送”的项目决定并单独立项**。需要推送通道（Android 厂商通道/FCM、iOS APNs 等）、服务端推送事件与幂等、通知权限/渠道、Android 全屏 Intent 或 ConnectionService、锁屏接听；推送载荷不包含 SDP/ICE/TURN 凭证，只做“有来电”的唤醒/提示，通话仍由已鉴权客户端连 WS 建立 | App 被系统挂起或杀掉后，锁屏/通知栏能收到来电；解锁后可接听并进入通话界面，拒接/超时后通知消失；重复推送不产生重复来电；推送凭证失效能清理；权限被拒有降级路径 |
| F8 | 通话设置与提示完善 | 铃声/振动开关、免打扰时段（如何与现有消息免打扰区分需设计）、来电提示音在浏览器受自动播放限制时的替代反馈、权限被拒后的系统设置引导、常见失败原因文案和重试；通话诊断信息（连接状态/候选类型/媒体统计，不含 SDP/凭据） | 设置项在双端持久化并生效；免打扰不改变服务端通话规则，只影响本机提示；错误提示覆盖所有已知原因；诊断信息可导出但不泄露敏感数据 |
| F9 | 安全治理与呼叫洞察 | 举报入口关联通话元数据（不含内容）；按账号的 TURN 配额/滥用检测、邀请频次与失败率分析、异常并发告警；拉黑/举报后的会话与通话状态联动；保留期与运营查看权限评估。**不录音、不把通话内容当证据** | 举报能记录对应 call_id 与时间而不复制音频；TURN 配额生效且可观测；滥用账号可被限流/封禁；运营查看受权限控制与审计；有隐私说明 |
| F10 | imserver 多实例与共享通话状态 | 仅当 WS 需要多实例时进行：把在线会话路由、`CallManager` 状态迁移到 Redis/消息总线（或粘性路由），处理跨实例信令、定时器、断线清理和幂等；同步改造现有 SessionRegistry 的在线语义 | 两台实例之间可互通呼叫；任一实例重启只影响该实例上的通话；同一账号多端仍按原规则互顶；并发与宕机演练通过 |

### 15.3 P3：需要单独立项 / 架构或产品拍板

| 编号 | 功能 | 前置条件与设计要点 | 完成口径 |
|---|---|---|---|
| F11 | 1 对 1 视频通话 | 与语音共用信令状态机，但需新增摄像头权限、视频编解码与带宽估算、画面 UI、前后摄切换、弱网降级（可只保音频）、TURN 端口/带宽扩容；仍强制 relay，防止 IP 暴露；隐私上增加画面内容治理问题 | 两端摄像头画面互通，音频保持同步；Wi‑Fi/4G 可用；带宽与中继并发达到容量目标；拒绝摄像头权限可降级为语音或明确失败；不暴露 IP |
| F12 | 多人语音/视频通话 | 单机 P2P/TURN 中继不适合多人，需另行选择自建 SFU（LiveKit/mediasoup 等）或商业 RTC；重做呼叫模型、房间管理、鉴权、录制/布局与容量规划，不能复用当前单进程 `CallManager` 直接硬扩；需重新评估 2C2G 资源或升配/独立媒体机 | 独立设计/压测通过；房间、邀请、离会、断线、并发与成本有明确上限；与现有账号、配对、拉黑、多端规则一致；文档与运维手册齐备 |
| F13 | 通话录音、内容审核、转写 | 改变隐私与加密口径，必须单独拍板：录音同意与提示、存储加密与区域、保留期、访问审计、内容审核供应商与误判处置；DTLS-SRTP 端到端加密下服务器无法直接旁听，录音需要客户端本地录制或媒体在 SFU 终止，属于重大架构变更 | 有合法/合规评估与用户告知；明确谁能听、保存多久、如何删除与导出；审核／转写失败有降级；安全审计无越权访问；默认关闭且用户可拒绝 |
| F14 | iOS 支持 | 当前项目以 Android/Web 为主；若发布 iOS，需要 CallKit、PushKit（后台来电依赖）、AVAudioSession 路由与中断、蓝牙/麦克风权限、TestFlight/商店政策，以及 iOS 端 IM/通话实现和测试矩阵 | iOS 真机完成呼叫、接听、锁屏来电（若做 F7）、耳机/蓝牙切换与断网恢复验收；不破坏 Android/Web 互通；发布门禁与合规说明齐备 |

### 15.4 建议推进顺序与门禁

1. **上线后稳定期**：先做 F5（观测/容量）和 F4（终端兼容），确保电话真的可用、出问题看得见。
2. **补用户完整度**：按 F1（通话记录/未接来电）→ F3（断线重连）→ F2（后台保持）推进；每项独立设计，尤其是 F1 要先决定“独立通话日志”还是“进聊天消息流”。
3. **需要改产品口径的整包立项**：F7（后台/离线来电）必须重新拍板“离线推送”；F11/F12（视频/群聊）必须重算带宽与媒体架构；F13（录音/审核）必须过隐私合规前置评估。F6/F8/F9/F10/F14 按实际使用反馈穿插排期。
4. **每项开工前**：按仓库“一单一条栈”拆分为对应栈任务；涉及 API 同步改 `docs/api/` 与生成物，涉及 WS 帧同步 fixture 与三端，涉及消息类型按四端契约和未读/历史口径处理；测试、文档、回滚说明与验收记录必须随实现一起交付。
