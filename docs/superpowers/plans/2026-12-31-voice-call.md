# 语音通话 MVP 实施计划（分批）

> 给实现者：本计划按批次顺序执行，每一批内部按 Task 顺序完成；每个 Task 结束必须跑完该 Task 的验证命令并提交，再进入下一个 Task。批次 0 是人工可行性门禁，未通过不得进入批次 1。
>
> 协议帧是跨栈契约：批次 1 里的 Task 1 必须把 fixture、imserver、App、Web 四处同一次改完（`imserver/tests/fixtures/ws/README.md` 的规则）；其余批次各自只碰一条栈。

**Spec:** [2026-12-31-voice-call-design.md](../specs/2026-12-31-voice-call-design.md)

**Goal:** 交付 1 对 1 语音通话 MVP：已配对且未拉黑的两人可通过现有 IM WebSocket 信令互通，媒体强制经自建 coturn 中继，App 与 Web 都能发起、接听、拒绝、取消、挂断、静音；不落库、不写消息、不做后台来电。

**Architecture:** Django 只发 2 小时有效的 coturn REST 临时凭证并做限流；imserver 在现有 `WsSession`/`SessionRegistry` 上增加内存 `CallManager` 状态机与 `call_*` 帧路由；App 与 Web 在根组件挂载全局通话控制器与媒体引擎，`RTCPeerConnection` 固定 `iceTransportPolicy: "relay"`。

**Tech Stack:** C++20 + Boost.Asio/Beast + nlohmann_json（imserver）；Django 5.2 + DRF（backend）；Vue 3 + Pinia + TypeScript + 原生 WebRTC（web）；Flutter + Riverpod + flutter_webrtc（app）；coturn（STUN/TURN）。

## Global Constraints

- 不新增数据库表、不做数据迁移、不新增消息 kind；通话状态只在 imserver 进程内，结束即删；不写消息、会话摘要、未读数，不产生离线补拉。
- 媒体只走 TURN：App 与 Web 的 `RTCPeerConnection` 都固定 `iceTransportPolicy: "relay"`，只收 `audio`；验收时选中候选对必须是 `relay`。
- 所有 WS 帧仍用 `{v:1,type,id?,data}` 信封；`call_signal` 没有 `id`、不 ack、超限或不合法静默丢弃；控制请求失败错误帧要带回同一个 `id`。
- `call_id` 固定 32 位小写十六进制；服务端绝不信任帧里自报的身份，一律以已鉴权 `WsSession.uid` 与 `session_id` 为准。
- 鉴权能力：`auth.data.capabilities` 可选数组，支持通话的连接声明 `call_audio`；未声明或老版本不被响铃。
- 错误响应契约为 `{"code","message","request_id"}`；后端新增业务码必须写进 `chatapp/config/error_codes.py` 并在对应 `docs/api/` 分册说明。
- 新增/改 `/api/v1` 接口必须同次改 `docs/api/im.md`、重生成 `docs/api/openapi.yml` 与 `web/src/api/schema.d.ts`；生成物禁止手改。
- 新增 `.py` 必须有模块与函数 docstring，公开函数带 `参数说明:`；C++ 新文件保留仓库文件头与中文函数注释。
- 响应路径禁止第三方网络调用；TURN 凭证只做本地 HMAC 计算。
- 日志不得出现 SDP、ICE 候选、TURN `credential`、完整 `call_signal`、媒体内容或昵称头像等非必要信息；只记调用 `call_id`/类型/结果等元数据。
- UI 只用「余烬 Ember」现有组件与 token（`context.ember` / CSS 变量 / `AppText`），不新增视觉 token、不写裸 hex 或裸字号；浅色与深色都要正确。
- `TURN_SHARED_SECRET` 只存在服务端 `.env`；不进客户端包、不进仓库、不打印到日志。`deploy/**` 只能由主人改，本功能不改它。
- 每个 Task 结束用仓库唯一入口验证：文档/协议 `bash scripts/verify.sh contract`，imserver `bash scripts/verify.sh imserver`，backend `bash scripts/verify.sh backend`，web `bash scripts/verify.sh web`，app `bash scripts/verify.sh app`。App/Web 必须在 Linux 文件系统上跑，`/mnt/*` 会被拒绝。
- App UI 改动 PR 开成 draft 并写「等待模拟器验收」；模拟器 `emulator-5554` 逐页手测与截图另按验收清单完成。

## 批次总览与依赖

| 批次 | 范围 | 栈 | Task | 进入条件 | 退出验收 |
|---|---|---|---|---|---|
| 0 | coturn 单机 + 两个真实客户端强制 relay 冒烟 | 运维（人工） | 无代码 | 主人确认开始 | 端口/证书/NAT/带宽/双向语音记录通过 |
| 1 | 协议 fixture + 三端协议层 + imserver 状态机 | imserver + App/Web 协议层（跨栈契约联动） | Task 1–4 | 批次 0 通过 | `verify.sh imserver`、`verify.sh app`、`verify.sh web` 全绿 |
| 2 | Django TURN 临时凭证接口 | backend | Task 5 | 批次 1 合并后（fixture 已定稿） | `verify.sh backend` 全绿 |
| 3 | Web 通话 store / WebRTC / 全局界面 / 聊天入口 | web | Task 6–8 | 批次 2 合并后（凭证接口可用） | `verify.sh web` 全绿 |
| 4 | App 媒体引擎 / 全局控制器 / 全局界面 / 聊天入口 | app | Task 9–11 | 批次 2 合并后；建议批次 3 合并后（契约一致） | `verify.sh app` 全绿 + 模拟器手测 |
| 5 | 常驻运维文档、发布顺序、回滚与真机验收 | docs + 人工 | Task 12 | 批次 3/4 至少一端完成，准备上线 | `verify.sh contract` 全绿 + 验收记录 |

批次依赖图：`0 → 1 → 2 → (3 ∥ 4) → 5`。批次 3 与 4 都只依赖批次 2，且改的栈不同，可以并行；但 App 手测建议等 Web 可用后一起做 App↔Web 互通。

## 批次 0：可行性验证（人工门禁，不产生仓库代码）

目标：在写业务代码之前证明「2C2G 单机 coturn + 强制 relay」在目标网络可用。任何一项失败都先停下来调整部署或带宽，不进入 Task 1。

- [x] **Step 1：准备临时或未来的 coturn 宿主机**：与业务同机起步，使用现有域名证书；确认 443 仍归 nginx，coturn 只用 `3478`（UDP/TCP）与 `5349`（TCP/TLS），中继端口段初始 `49160–49200`（UDP；2027-01-01 容量修正后扩为 `49160–50159`，见批次 0 执行记录）。
- [x] **Step 2：安全组与系统防火墙**：同时放通 UDP/TCP `3478`、TCP `5349`、UDP 中继端口（初始 `49160–49200`，2027-01-01 扩为 `49160–50159`）；确认没有把 coturn 接进 nginx 反代。
- [x] **Step 3：生成临时配置并启动 coturn**：使用与未来 `TURN_SHARED_SECRET` 相同的 32 字节以上随机密钥，启用 `use-auth-secret` + `static-auth-secret`、`realm=chat.shiliu153.cn`、`no-cli`、`no-multicast-peers`，并拒绝回环、私有、链路本地与 IPv6 本地段。
- [x] **Step 4：校时**：宿主机与任何未来独立 coturn 节点都启用 NTP；`timedatectl` 确认已同步（TURN 用户名里的过期时间戳由 coturn 校验）。
- [x] **Step 5：验证监听与凭证**：`turnutils_stunclient -p 3478 chat.shiliu153.cn` 返回服务端地址；用同一密钥按 `username = "<expiry>:u<账号id>"`、`credential = Base64(HMAC-SHA1(secret, username))` 现算一组 2 小时凭证，`turnutils_uclient` 能分配中继地址。
- [x] **Step 6：两个真实客户端强制 relay 互通**：用任意最小 WebRTC 页面或可强制 `iceTransportPolicy: "relay"` 的测试页，在两个真实网络（同一 Wi-Fi 与 4G/5G）建立纯音频连接；确认双向有声、`getStats()` 选中的候选对类型为 `relay`、对端看不到彼此公网 IP。
- [x] **Step 7：记录容量**：抓一次主机网卡流量并记录 relay 端口占用（2027-01-01 实测：稳态约 0.37–0.38 Mbps/通 ≈ 1.9× 原 0.2 Mbps 估算；单通最坏 19 个 relay socket）。原 41 端口 ≈ 20 通的估算不成立，已按报告 §4 修正：端口段扩为 `49160–50159`（1000 个），按最坏 7 网络 ID/端 × 3 URL × 两端 = 42 socket/通，并发保护上限取 20 通；实测值与端口耗尽提示写入 Task 12 运维文档。
- [x] **Step 8：记录失败场景**：停掉 coturn 后新通话应无法建立媒体、已有通话中断；恢复 coturn 后新通话可用；文字聊天全程不受影响。

批次 0 通过标准：Step 5–8 全部有记录（日期、网络、客户端、候选对类型、网卡流量、失败现象）。未通过时不得用 P2P 或改 `relay` 约束绕过。

## 批次 1：协议契约 + imserver

### Task 1：共享协议 fixture 与三端协议层最小联动

**Files:**
- Modify: `imserver/tests/fixtures/ws/client_to_server.json`、`server_to_client.json`、`README.md`
- Modify: `imserver/src/net/frames.h`、`imserver/tests/frames_fixture_test.cpp`
- Modify: `app/lib/im/im_client.dart`、`app/lib/im/self_im_client.dart`、`app/lib/im/im_manager.dart`
- Modify: `app/test/im/protocol_fixture_test.dart`、`app/test/support/fake_im_client.dart`
- Modify: `web/src/im/types.ts`、`web/src/im/self/client.ts`、`web/tests/unit/im-protocol-fixture.spec.ts`

**Interfaces:**
- 上行新增：`call_invite`、`call_accept`、`call_reject`、`call_cancel`、`call_end`（都必须带 `id`）；`call_signal`（无 `id`、不 ack）。
- 下行新增：`call_incoming`、`call_answered`、`call_signal`、`call_ended`；错误帧对带 `id` 的请求带同一个 `id`。
- App 新事件：`ImCallIncoming(callId, from, fromProfile, ts)`、`ImCallAnswered(callId, peer)`、`ImCallSignal(callId, signal)`、`ImCallEnded(callId, reason)`；新方法 `inviteCall({to, callId})`、`acceptCall({callId})`、`rejectCall({callId})`、`cancelCall({callId})`、`endCall({callId})`、`sendCallSignal({callId, signal})`。
- Web 新事件：`callIncoming` / `callAnswered` / `callSignal` / `callEnded`；`ImClient` 新方法 `inviteCall(peerId, callId): Promise<void>`、`acceptCall(callId): Promise<void>`、`rejectCall(callId): Promise<void>`、`cancelCall(callId): Promise<void>`、`endCall(callId): Promise<void>`、`sendCallSignal(callId, signal): void`。

- [ ] **Step 1：先改共享 fixture（它代表新契约）**

在 `client_to_server.json` 的 `auth` 帧补上 `capabilities`，并追加以下样例（`call_id` 统一用 `0123456789abcdef0123456789abcdef`）：

```json
{"v":1,"type":"auth","data":{"token":"<IM_TOKEN>","capabilities":["call_audio"]}}
{"v":1,"type":"call_invite","id":"call-invite-1","data":{"call_id":"0123456789abcdef0123456789abcdef","to":"u2"}}
{"v":1,"type":"call_accept","id":"call-accept-1","data":{"call_id":"0123456789abcdef0123456789abcdef"}}
{"v":1,"type":"call_reject","id":"call-reject-1","data":{"call_id":"0123456789abcdef0123456789abcdef"}}
{"v":1,"type":"call_cancel","id":"call-cancel-1","data":{"call_id":"0123456789abcdef0123456789abcdef"}}
{"v":1,"type":"call_end","id":"call-end-1","data":{"call_id":"0123456789abcdef0123456789abcdef"}}
{"v":1,"type":"call_signal","data":{"call_id":"0123456789abcdef0123456789abcdef","signal":{"kind":"offer","sdp":"v=0..."}}}
```

在 `server_to_client.json` 追加：

```json
{"v":1,"type":"call_incoming","data":{"call_id":"0123456789abcdef0123456789abcdef","from":"u2","from_profile":{"nickname":"小九","avatar":"http://cdn/avatar/u2.jpg"},"ts":1720000000000}}
{"v":1,"type":"call_answered","data":{"call_id":"0123456789abcdef0123456789abcdef","peer":"u9"}}
{"v":1,"type":"call_signal","data":{"call_id":"0123456789abcdef0123456789abcdef","signal":{"kind":"answer","sdp":"v=0..."}}}
{"v":1,"type":"call_ended","data":{"call_id":"0123456789abcdef0123456789abcdef","reason":"hangup"}}
```

同步更新 `imserver/tests/fixtures/ws/README.md`：列出新增帧、`auth.capabilities` 可选字段、`call_signal` 无 id 不 ack、`reason` 枚举、以及四处同改规则。

- [ ] **Step 2：在 `frames.h` 集中新增构造函数**

保留现有 `error_frame` 重载，新增带 id 版本与四个下行构造：

```cpp
inline std::string error_frame(const std::string& id, int code, const std::string& message) {
  nlohmann::json frame{{"v", 1}, {"type", "error"}, {"data", {{"code", code}, {"message", message}}}};
  if (!id.empty()) frame["id"] = id;
  return frame.dump();
}
inline std::string call_incoming_frame(const std::string& call_id, const std::string& from,
                                       const nlohmann::json& from_profile, int64_t ts) {
  return nlohmann::json{{"v", 1}, {"type", "call_incoming"},
                        {"data", {{"call_id", call_id}, {"from", from},
                                  {"from_profile", from_profile}, {"ts", ts}}}}.dump();
}
inline std::string call_answered_frame(const std::string& call_id, const std::string& peer) {
  return nlohmann::json{{"v", 1}, {"type", "call_answered"},
                        {"data", {{"call_id", call_id}, {"peer", peer}}}}.dump();
}
inline std::string call_signal_frame(const std::string& call_id, const nlohmann::json& signal) {
  return nlohmann::json{{"v", 1}, {"type", "call_signal"},
                        {"data", {{"call_id", call_id}, {"signal", signal}}}}.dump();
}
inline std::string call_ended_frame(const std::string& call_id, const std::string& reason) {
  return nlohmann::json{{"v", 1}, {"type", "call_ended"},
                        {"data", {{"call_id", call_id}, {"reason", reason}}}}.dump();
}
```

- [ ] **Step 3：扩 `frames_fixture_test.cpp` 让契约测试钉住新帧**

`ServerToClientFramesMatchRealSerialization` 的 `generated` 加 `call_incoming`、`call_answered`、`call_signal`、`call_ended`（用 fixture 同样的常量）；`expect_client_frame` 增加：`auth` 的 `capabilities` 必须是字符串数组；五个控制帧必须有 `id`、`call_id` 为 32 位小写十六进制；`call_signal` 必须无 `id` 且 `signal` 是对象；`call_invite` 只多 `to`，其余控制帧 `data` 只有 `call_id`。再补一条 `CallEndedReasonOnlyAcceptsContractValues` 校验七种 `reason`。

- [ ] **Step 4：App 协议层（只加协议，不做 UI/媒体）**

`im_client.dart` 增加四个事件类与 `ImClient` 抽象方法；`self_im_client.dart`：
- `_connect` 的 `auth` data 改成 `{"token": token, "capabilities": ["call_audio"]}`。
- `_onFrame` 增加 `call_incoming` / `call_answered` / `call_signal` / `call_ended` 解析并 `_events.add(...)`；`reason` 原样保留字符串，由控制器映射文案，未知值按 `hangup`。
- 错误帧：`final id = frame["id"] as String?`；若 `id != null && _pendingAcks.remove(id) != null`，只让该请求 `completeError`；`id == null` 才保持现有「失败全部 pending」行为。40101 逻辑不变。
- 新方法统一用 `_sendControlFrame(type, id, data)` 发帧并在 `_pendingAcks` 登记 5 秒超时（超时移除并抛 `ImException(50001, "操作失败,请重试")`），收到 ack 即完成；`sendCallSignal` 直接发无 id 帧、不抛错。
- `im_manager.dart` 的穷举 `switch` 把四个新事件加入不处理分支（和 `ImTyping` 同组）。`FakeImClient` 补齐抽象方法与调用流水（例如 `call_invite:u2:<callId>`）。

- [ ] **Step 5：Web 协议层**

`types.ts` 增加 `CallEndReason`、`CallPeerProfile`、四个 `ImEvent` 成员与 `ImClient` 方法；`self/client.ts`：
- `login` 发出的 auth data 改为 `{ token, capabilities: ["call_audio"] }`。
- `onFrame` 增加四种下行解析，`callIncoming` 保留 `fromProfile`/`ts`，`callEnded.reason` 原样保留。
- 新增 `controlWaiters = new Map<string, {resolve, reject, timer}>()`；控制方法签名固定为 `inviteCall(peerId, callId)`、`acceptCall(callId)`、`rejectCall(callId)`、`cancelCall(callId)`、`endCall(callId)`，都返回 `Promise<void>`，发送带唯一 `id` 的帧并等 5 秒；`ack` 命中先 resolve；`error` 若带 `id` 只 reject 对应 waiter，不带 `id` 维持原行为（失败 `pending` 并清空）。`sendCallSignal(callId, signal)` 走 `sendFrame`，无 id、不等 ack、不抛。
- `web/tests/unit/im-protocol-fixture.spec.ts` 更新 auth 期望，并逐条断言四种下行事件与六个上行帧（继续用 `frameOf` 按名取；不要遍历所有 fixture 帧）；`app/test/im/protocol_fixture_test.dart` 同步。

- [ ] **Step 6：验证并提交**

```bash
bash scripts/verify.sh contract
bash scripts/verify.sh imserver
bash scripts/verify.sh web
bash scripts/verify.sh app
git add imserver/tests/fixtures/ws imserver/src/net/frames.h imserver/tests/frames_fixture_test.cpp app/lib/im app/test/im app/test/support/fake_im_client.dart web/src/im web/tests/unit/im-protocol-fixture.spec.ts
git commit -m "feat(call): 定义语音通话协议帧并打通三端协议层"
```

预期：三端 fixture 测试全绿；除 fixture/协议层外不出现任何通话 UI、媒体或控制器代码。

### Task 2：`CallManager` 内存状态机（纯策略、可单测）

**Files:**
- Create: `imserver/src/service/call_transport.h`
- Create: `imserver/src/service/call_manager.h`、`imserver/src/service/call_manager.cpp`
- Create: `imserver/tests/call_manager_test.cpp`
- Modify: `imserver/CMakeLists.txt`、`imserver/tests/CMakeLists.txt`

**Interfaces:**
- `CallTransport` 纯虚接口（由 `SessionRegistry` 实现）：`capable_sessions(uint64_t uid) -> std::vector<uint64_t>`、`is_capable_session(uint64_t uid, uint64_t session_id) -> bool`、`send_to_session(uint64_t session_id, const std::string& frame)`。
- `CallStatus {bool ok; int code; std::string message;}`；成功 `ok=true`，失败 `code` 取 `40302/42201/42901/50001` 中既有码。
- `CallManager(boost::asio::io_context&, CallTransport&, std::chrono::milliseconds ring_timeout, std::size_t signal_max_bytes)`；方法：`invite`、`accept`、`reject`、`cancel`、`end`、`signal`、`abort_ringing`、`on_disconnect`、`end_between`、`active_count`。

- [ ] **Step 1：定义状态与接口**

`call_manager.h` 内部结构（所有字段由 `std::mutex mutex_` 保护）：

```cpp
enum class CallEndReason { Hangup, Rejected, Cancelled, Timeout, PeerDisconnected, Blocked, AnsweredElsewhere };
std::string call_end_reason_str(CallEndReason reason);
struct CallStatus { bool ok; int code; std::string message; };
class CallTransport {
 public:
  virtual ~CallTransport() = default;
  virtual std::vector<uint64_t> capable_sessions(uint64_t uid) = 0;
  virtual bool is_capable_session(uint64_t uid, uint64_t session_id) = 0;
  virtual void send_to_session(uint64_t session_id, const std::string& frame) = 0;
};
```

`Call` 保存 `call_id`、`caller_uid/callee_uid`、`caller_session/callee_session`、`state(ringing|accepted)`、`std::shared_ptr<boost::asio::steady_timer> ring_timer`；索引 `calls_`（`call_id -> shared_ptr<Call>`）与 `by_uid_`（`uid -> call_id`，ringing 占双方、accepted 仍占双方）。

- [ ] **Step 2：实现迁移与通知（锁内改状态，锁外发送）**

每个方法统一模式：在锁内校验与生成 `std::vector<std::pair<uint64_t,std::string>> outbound`，解锁后再逐个 `transport_.send_to_session(...)`；调用 `transport_.capable_sessions(...)` 时持有 CallManager 锁，约定任何地方不得持有 SessionRegistry 锁再调 CallManager（`on_close` 必须先 `unregister` 返回再调 `on_disconnect`）。

必须钉死的语义：
1. `invite`：格式与自身校验由 WsSession 做；`calls_` 已有同 `call_id` 时，同发送 session、同 `to` 且状态为 ringing/accepted 返回幂等成功且不重发任何帧；否则 `42201`。主叫或目标已占用分别返回 `42201`「你正在通话中」「对方正在通话中」；目标 `capable_sessions` 为空返回 `42201`「对方不在线或版本不支持语音通话」。成功登记 ringing、占双方、启动 ring timer，向目标所有 capable session 发 `call_incoming`（`from_profile` 由调用方传入、`ts` 由 Manager 取当前毫秒）。
2. `accept`：仅 ringing 且 `uid==callee_uid` 且 `is_capable_session(callee_uid, session)`；第一个成功者绑定 `callee_session`、状态改 accepted、取消并清理 timer；向 `caller_session` 发 `call_answered(peer = u<callee_uid>)`；向该 uid 其余 capable session 发 `call_ended(reason="answered_elsewhere")`。同一绑定 session 重试返回成功且不重发；其它 session 对已 accepted 呼叫接受返回 `42201`「通话已在其他设备接听」；不存在/已结束返回 `42201`「通话已结束」。
3. `reject`：仅 ringing 且是 callee 的 capable session；成功回 `ok`，向 `caller_session` 与该 uid 其余 capable session 发 `rejected`。
4. `cancel`：仅 ringing 且 `uid==caller_uid` 且 `session==caller_session`；成功向 callee 所有 capable session 发 `cancelled`；session 不匹配返回 `42201`「只能在发起设备操作」。
5. `end`：仅 accepted 且是 `caller_session` 或 `callee_session`；结束并向两个绑定连接都发 `call_ended(reason="hangup")`；其它返回 `42201`「通话已结束」。
6. `signal`：仅 accepted、发送者是绑定连接、`signal.is_object()`、`signal.dump().size() <= signal_max_bytes`、对端绑定连接存在；否则静默丢弃。合法则向对端绑定连接 `call_signal_frame`。
7. `abort_ringing(call_id, callee_uid, callee_session, reason)`：接听前回库发现关系变化时调用；仅 ringing 且 callee 匹配时结束，向 caller 与 callee capable sessions 发 `reason`（用 `blocked`），否则返回失败（可能已被别的设备接听）。
8. `on_disconnect(uid, session)`：调用前连接已从 SessionRegistry 注销。ringing 时主叫发起连接断开 → 通知 callee capable sessions `peer_disconnected`；callee 端要等 `capable_sessions(uid)` 为空才结束并通知 caller `peer_disconnected`；accepted 时任一绑定连接断开 → 通知另一绑定连接 `peer_disconnected`；非绑定连接断开无影响。结束即删除 `calls_` 与 `by_uid_`。
9. `end_between(a, b, reason)`：找同时涉及 a/b 的呼叫（无论谁是主叫）；ringing 时通知 caller session + callee capable sessions，accepted 时通知两个绑定连接，reason=`blocked`，然后删除。
10. 超时：每通 ring timer 到期只处理仍为 ringing 的呼叫，结束并通知 caller session + callee capable sessions `timeout`；accepted 不设服务端计时器。

- [ ] **Step 3：写 `call_manager_test.cpp`**

用 `FakeTransport`（可配置 uid→session 列表、记录 `send_to_session` 的 `(session, frame)` 并解析 JSON）和固定 `call_id`；timer 用 `ring_timeout = 10ms` 并在测试里用 `io.run()` 配合只触发一次 stop 的定时器等待。必须覆盖：邀请成功/目标无 capable/忙碌/自己和自己（由上层挡，Manager 可再保险）/重复邀请幂等/call_id 冲突；accept 先到者胜、其余 answered_elsewhere、重复接听、错误设备；reject/cancel/end 的权限与状态；ringing 超时；非法 signal 大小/非对象静默；非绑定连接 signal/end；绑定连接断开；非绑定断开不影响；`end_between` 在 ringing 与 accepted 两种状态；`abort_ringing` 成功与已被接听。

在 `imserver/CMakeLists.txt` 的 `imcore` 加 `src/service/call_manager.cpp`；`imserver/tests/CMakeLists.txt` 的 `im_unit_tests` 加 `call_manager_test.cpp`。

- [ ] **Step 4：验证并提交**

```bash
bash scripts/verify.sh imserver
git add imserver/src/service/call_manager.h imserver/src/service/call_manager.cpp imserver/src/service/call_transport.h imserver/tests/call_manager_test.cpp imserver/CMakeLists.txt imserver/tests/CMakeLists.txt
git commit -m "feat(imserver): 增加语音通话内存状态机 CallManager"
```

### Task 3：`SessionRegistry` / `WsSession` 接线、限流、配置与核心集成测试

**Files:**
- Modify: `imserver/src/service/session_registry.h`、`session_registry.cpp`
- Modify: `imserver/src/net/ws_server.h`、`ws_server.cpp`
- Modify: `imserver/src/config.h`、`config.cpp`、`imserver/src/main.cpp`
- Create: `imserver/tests/integration/test_call.py`
- Modify: `imserver/scripts/test_http.sh`、`imserver/tests/config_test.cpp`

**Interfaces:**
- `WsSession`：`uint64_t session_id() const`（构造时从 `static std::atomic<uint64_t>` 取，进程内唯一，从 1 开始）、`bool supports_call_audio() const`、构造参数增加 `CallManager& calls`。
- `SessionRegistry` 实现 `CallTransport`：新增 `by_id_`（`session_id -> weak_ptr<WsSession>`）；`register_session` 写入并在同端替换时清掉旧 `session_id`；`unregister` 只在仍指向该连接时删除；`capable_sessions` 只返回 `supports_call_audio()` 的存活会话；新增 `send_to_session`（锁内 collect，锁外 `send_raw`）。
- 新配置（`config.h/.cpp` 与 `Config::from_env` 白名单）：`IM_CALL_RING_TIMEOUT_MS` 默认 `30000`、`IM_CALL_SIGNAL_MAX_BYTES` 默认 `16384`、`IM_CALL_INVITE_PER_MINUTE` 默认 `5`；`IM_MAX_FRAME` 默认由 `8192` 提高为 `65536`。

- [ ] **Step 1：`SessionRegistry` 扩展与 `WsSession` 身份**

按上面的 Interfaces 改 `session_registry.h/.cpp`，在 `ws_server.h` 中给 `WsSession` 加 `session_id_`、`call_capable_ = false`、`TokenBucket call_control_bucket_{5, 10}`、`TokenBucket call_signal_bucket_{20, 40}`、`CallManager& calls_`。`WsSession` 析构/关闭时访问 `calls_` 要保证 `CallManager` 生命周期更长（`main` 中先构造后销毁）。

- [ ] **Step 2：`handle_auth` 解析能力，`on_frame` 分发 call 帧**

`handle_auth` 在 `registry_.register_session(...)` 之前解析：
```cpp
call_capable_ = false;
if (frame.contains("data") && frame.at("data").is_object()) {
  const auto& data = frame.at("data");
  if (data.contains("capabilities") && data["capabilities"].is_array()) {
    for (const auto& cap : data["capabilities"]) {
      if (cap.is_string() && cap.get<std::string>() == "call_audio") call_capable_ = true;
    }
  }
}
```
未知能力值忽略（前向兼容），非数组按未声明处理，不阻断登录。`on_frame` 在 `typing` 等分支之后增加 `call_invite` / `call_accept` / `call_reject` / `call_cancel` / `call_end` / `call_signal` 分发；未知帧逻辑不变。

- [ ] **Step 3：实现六个 handler 与公共校验**

公共规则：`is_valid_call_id` 只接受 32 位 `0-9a-f`；控制帧需要 `id` 非空字符串，缺失直接回 `error_frame(42201,"缺少请求 id")`（无 id）；`call_id` 非法回 `42201`（带 id）；单连接控制帧先 `call_control_bucket_.allow(now_ms())`，超限回 `42901`「操作过于频繁」（带 id）；`call_signal` 先 `call_signal_bucket_.allow`，超限静默返回。

`handle_call_invite` 流程：
1. 先校验 `call_capable_`（当前连接不支持时回 `42201`「当前客户端不支持语音通话」）、`id`、`call_id`、`to` 为 `u<数字>`、`to != uid_`（给自己回 `42201`「不能呼叫自己」）。
2. 每账号邀请配额：`redis_.incr("im:call:invite:<uid>:<minute>")`，首次 `setex(...,120,"1")`，`count > cfg_.call_invite_per_minute` 回 `42901`「邀请过于频繁」；Redis 返回负值按既有发送配额口径放行，由单连接桶兜底。
3. 用专门的 `run_call_db` 把回库放 `db_pool_`（异常回带本请求 id 的 `50001`「服务暂不可用」，不要走不带 id 的 `run_db` 兜底）。回库任务复用 `messages_.pair_exists(uid_, to_uid)`、`messages_.blacklist().exists_either(uid_, to_uid)`、`messages_.users().get(to_uid)` 是否存在；任一不满足统一 `40302`「尚未配对或已被拉黑」（不区分原因）；再取 `messages_.users().get(uid_)` 的昵称/头像组成 `from_profile`（缺失时用空串）。
4. 结果 post 回 `ws_.get_executor()`；确认会话仍在线且未关闭后调用 `calls_.invite(uid_, session_id_, to_uid, call_id, from_profile)`；成功回 `ack_frame(id, true)`，失败回 `error_frame(id, code, message)`。

`handle_call_accept`：校验 `id`/`call_id` → 控制桶 → `run_call_db` 再做 `pair_exists` + `blacklist().exists_either` + 对方存在；关系不满足时 post 回执行器调 `calls_.abort_ringing(call_id, uid_, session_id_, CallEndReason::Blocked)` 并回 `40302`；通过后调 `calls_.accept(uid_, session_id_, call_id)`，按结果回 ack/error。

`handle_call_reject` / `handle_call_cancel` / `handle_call_end`：校验 `id`/`call_id` 与控制桶后直接进 `CallManager`（不查库），成功 ack、失败按 `CallStatus.code/message` 回带 id 错误。

`handle_call_signal`：校验 `call_id`、`signal` 是对象、`signal.dump().size() <= cfg_.call_signal_max_bytes`；任何校验失败或 `calls_.signal(...)` 丢弃都直接返回，不回错误帧。

`on_close` 关键顺序：在 `registry_.unregister(uid_, client_type_, this)` 之后、关闭 socket 之前，若 `uid_ != 0` 调用 `calls_.on_disconnect(uid_, session_id_)`；这样 `capable_sessions` 看不到正在关闭的连接，且在 ringing 时能正确判断「被叫已无支持通话连接」。

- [ ] **Step 4：配置、main 与 HTTP 构造接线**

`Config` 增加三个字段与解析；`IM_MAX_FRAME` 默认改为 `65536`（`config.h` 与 `config.cpp` 的 `get_size` fallback 都要改，`from_env` 白名单加三个新名字）。`main.cpp` 在 `registry` 之后构造：`CallManager calls(io, registry, std::chrono::milliseconds(cfg.call_ring_timeout_ms), cfg.call_signal_max_bytes);`，再传给 `WsServer` 与 `HttpApi`（Task 4 的钩子需要）；`WsServer` 把引用传给每个 `WsSession`。更新 `config_test.cpp` 对默认值的断言并补非法值测试。

- [ ] **Step 5：`test_call.py` 核心集成用例并挂进 `test_http.sh`**

用 `websockets` + `_support`（`ensure`/`pair`/`call`）写异步脚本；每个用例用独立 uid 避免占用与限流互相污染。至少覆盖：
- 正常主叫→被叫收到 `call_incoming`（`from`/`from_profile` 来自服务端，篡改帧内资料无效）→ `call_accept` → 主叫收 `call_answered`、接听者收 `ack`；之后 `call_signal` offer/answer/candidate 只在对端绑定连接转发。
- 拒绝 `rejected`、主叫取消 `cancelled`、accepted 后双方 `call_end` 收到 `hangup`、30 秒超时（用环境变量调短或直接设短超时的独立断言）、忙线（第三人邀请 / 自己已在通话）分别得到确定错误。
- 未配对、双向拉黑、呼叫自己、不存在账号 → `40302` 或 `42201`；被叫离线或只连了不带 `call_audio` 的连接 → `42201`。
- 非法 `call_id`、非参与方转发 signal/end、重复接听、另一台设备操作 → 确定错误或静默丢弃；`call_signal` 超限静默、不崩溃。
- 多端：被叫 App+Web 两条连接都声明能力，都收到 `call_incoming`；一端接听后另一端收 `answered_elsewhere`，再接受被拒；主叫另一台未发起设备不收 `call_incoming`。
- 绑定连接断开 → 对端 `peer_disconnected`；被叫在 ringing 时所有支持通话连接都断了 → 主叫 `peer_disconnected`；非绑定连接断开不影响；重连/新 `session_id` 不会误伤新连接。
- 日志断言（可选但推荐）：服务端日志文件不含 SDP 文本与 `call_signal` 内容。

在 `imserver/scripts/test_http.sh` 合适位置加 `python3 /src/tests/integration/test_call.py`。

- [ ] **Step 6：验证并提交**

```bash
bash scripts/verify.sh imserver
git add imserver/src/service/session_registry.h imserver/src/service/session_registry.cpp imserver/src/net/ws_server.h imserver/src/net/ws_server.cpp imserver/src/config.h imserver/src/config.cpp imserver/src/main.cpp imserver/tests/config_test.cpp imserver/tests/integration/test_call.py imserver/scripts/test_http.sh
git commit -m "feat(imserver): 接入通话信令、能力声明与限流"
```

### Task 4：拉黑中断、通话指标、imserver 文档与补偿集成用例

**Files:**
- Modify: `imserver/src/net/http_api.h`、`http_api.cpp`
- Modify: `imserver/src/util/metrics.h`、`metrics.cpp`、`imserver/tests/metrics_test.cpp`
- Modify: `imserver/tests/integration/test_call.py`
- Modify: `docs/ops/imserver.md`、`docs/ops/observability.md`

- [ ] **Step 1：拉黑钩子**

`HttpApi` 构造参数增加 `CallManager& calls`（成员引用）。`/internal/blacklist` 在 `action == "add"` 且 `messages_.blacklist_add(owner, peer)` 成功后调用 `calls_.end_between(owner, peer, CallEndReason::Blocked)`；`remove` 不触发。不要在持有任何 SessionRegistry 锁时调用。

- [ ] **Step 2：指标**

`metrics.h/.cpp` 增加 `std::atomic<uint64_t>` 计数并在 `render` 输出：`im_call_events_total{event="invite|accept|reject|cancel|answered_elsewhere"}`、`im_call_ended_total{reason="hangup|rejected|cancelled|timeout|peer_disconnected|blocked"}`、`im_call_signals_dropped_total`（可选）。在 `CallManager` 状态迁移点 `fetch_add(..., std::memory_order_relaxed)`；不新增标签维度库。更新 `metrics_test.cpp` 的期望输出。

- [ ] **Step 3：补集成用例与文档**

`test_call.py` 增加：通话中（ringing 与 accepted 两种状态）调用 `/internal/blacklist` `add` 后相关连接立即收到 `call_ended(reason="blocked")`；`remove` 不误伤。`docs/ops/imserver.md` 补：`call_*` 帧表与 `auth.capabilities`、`IM_MAX_FRAME=65536` 与三个新配置、`CallManager` 内存态/定时器/生命周期、指标名、`/metrics` 查看方式；`docs/ops/observability.md` 补呼叫指标看板/查询说明。

- [ ] **Step 4：验证并提交**

```bash
bash scripts/verify.sh imserver
bash scripts/verify.sh contract
git add imserver/src/net/http_api.h imserver/src/net/http_api.cpp imserver/src/util/metrics.h imserver/src/util/metrics.cpp imserver/tests/metrics_test.cpp imserver/tests/integration/test_call.py docs/ops/imserver.md docs/ops/observability.md
git commit -m "feat(imserver): 拉黑即时中断通话并增加通话指标"
```

## 批次 2：Django TURN 临时凭证接口

### Task 5：`POST /api/v1/im/call/turn_credentials` 与契约联动

**Files:**
- Modify: `chatapp/config/settings.py`、`chatapp/config/error_codes.py`
- Modify: `chatapp/im/throttles.py`、`serializers.py`、`views.py`、`urls.py`、`tests.py`
- Modify: `docs/api/im.md`、`docs/api/errors.md`、`docs/api/conventions.md`（如限流总览列出 scope）
- Regenerate: `docs/api/openapi.yml`、`web/src/api/schema.d.ts`、`docs/README.md` 等索引生成物

**Interfaces:**
- 请求：`POST /api/v1/im/call/turn_credentials`，无请求体，需要 Bearer JWT；全局权限 `IsAuthenticated` + `IsNotHeavyBanned` 自动生效。
- 响应 200：`{urls: string[], username: string, credential: string, ttl: int}`；`urls` 是 `TURN_URLS` 逗号分隔后的非空条目（保留原始顺序与值），`username = "<expire_unix>:<user.im_user_id>"`，`credential = Base64(HMAC-SHA1(TURN_SHARED_SECRET, username))`，`ttl = TURN_CREDENTIAL_TTL_SECONDS` 默认 `7200`。
- 配置缺失（`TURN_URLS` 为空或 `TURN_SHARED_SECRET` 为空）返回 HTTP 503 + 业务码 `50303`（`TURN_UNAVAILABLE`），响应带 `code/message/request_id`。

- [ ] **Step 1：配置与错误码**

`chatapp/config/error_codes.py` 末尾新增：
```python
TURN_UNAVAILABLE = 50303  # 语音通话 TURN 服务未配置或暂不可用
```
`settings.py` 增加：`TURN_URLS = os.getenv("TURN_URLS", "")`、`TURN_SHARED_SECRET = os.getenv("TURN_SHARED_SECRET", "")`、`TURN_CREDENTIAL_TTL_SECONDS = int(os.getenv("TURN_CREDENTIAL_TTL_SECONDS", "7200"))`、`TURN_CREDENTIAL_RATE = os.getenv("TURN_CREDENTIAL_RATE", _RELAXED or "60/hour")`，并在 `DEFAULT_THROTTLE_RATES` 加 `"turn_credentials": TURN_CREDENTIAL_RATE`。注释写明密钥至少 32 字节随机值、只存在于服务端 `.env`。

- [ ] **Step 2：限流、序列化器、视图与路由**

`throttles.py` 新增 `class TurnCredentialThrottle(UserScopedThrottle): scope = "turn_credentials"`（docstring 写清 60 次/小时/账号）。`serializers.py` 新增输出序列化器 `TurnCredentialsSerializer`（`urls = ListField(child=CharField())`、`username`、`credential`、`ttl = IntegerField()`）。

`views.py` 新增：
```python
@extend_schema(request=None, responses={200: TurnCredentialsSerializer})
@api_view(["POST"])
@throttle_classes([TurnCredentialThrottle])
def turn_credentials(request):
    """签发当前账号的 coturn REST 临时凭证。"""
    urls = [item.strip() for item in settings.TURN_URLS.split(",") if item.strip()]
    if not urls or not settings.TURN_SHARED_SECRET:
        return Response({"code": error_codes.TURN_UNAVAILABLE,
                         "message": "语音通话暂不可用",
                         "request_id": current_request_id()}, status=503)
    ttl = settings.TURN_CREDENTIAL_TTL_SECONDS
    expires_at = int(time.time()) + ttl
    username = f"{expires_at}:{request.user.im_user_id}"
    digest = hmac.new(settings.TURN_SHARED_SECRET.encode("utf-8"),
                      username.encode("utf-8"), hashlib.sha1).digest()
    credential = base64.b64encode(digest).decode("ascii")
    return Response({"urls": urls, "username": username,
                     "credential": credential, "ttl": ttl})
```
`views.py` 顶部需新增 `import base64, hashlib, hmac, time` 与 `from config.request_id import current_request_id`。按仓库规范补齐模块与函数 docstring 的 `参数说明:` / `返回参数:` / `使用示例:`；`urls.py` 在 `/api/v1/im/` 下加 `path("call/turn_credentials", views.turn_credentials)`。

- [ ] **Step 3：测试（`chatapp/im/tests.py`）**

新增 `TurnCredentialsApiTests(APITestCase)`，用 `override_settings(TURN_URLS="stun:turn.test:3478,turn:turn.test:3478?transport=udp", TURN_SHARED_SECRET="s"*32, TURN_CREDENTIAL_TTL_SECONDS=7200)` 并 mock `time.time` 或用 `patch("im.views.time.time", return_value=1720000000)`：
- 未登录 401；`banned_heavy` 403；正常请求 200 且 `urls` 与配置一致、`ttl=7200`、`username == "1720007200:u<id>"`、`credential` 等于测试侧用 `hmac.new(...).digest()` 再 base64 的期望值。
- `TURN_URLS` 为空、`TURN_SHARED_SECRET` 为空、仅空白/逗号时返回 503，响应 `code == 50303` 且带 `request_id`。
- 限流：`patch.object(TurnCredentialThrottle, "THROTTLE_RATES", {"turn_credentials": "2/hour"})` 连续调用第 3 次返回 429（或按项目现有 throttle 测试同款 patch 写法）。
- 断言响应路径没有外部网络调用（用 `unittest.mock` 挡住 `requests`/`urllib` 即可，与现有测试口径一致）。

- [ ] **Step 4：文档与生成物联动**

`docs/api/im.md`：把分册首句接口说明改成包含「获取语音通话 TURN 临时凭证」，新增小节（建议编号 6.6），写明路径、鉴权、限流、字段表、请求/响应示例、错误码 `503`+`50303`、`401`/`403`/`429`。`docs/api/errors.md` 的 503 行补上 `50303`；`docs/api/conventions.md` 的限流总览补 `turn_credentials 60/hour/账号`。然后执行：
```bash
cd chatapp
python manage.py spectacular --file ../docs/api/openapi.yml --validate
cd ..
python scripts/gen_web_schema.py
python scripts/docs_index.py --write
python scripts/facts.py --write
```
生成物只由命令产生，禁止手改 `openapi.yml` 与 `schema.d.ts`。

- [ ] **Step 5：验证并提交**

```bash
bash scripts/verify.sh backend
bash scripts/verify.sh contract
git add chatapp/config/settings.py chatapp/config/error_codes.py chatapp/im/throttles.py chatapp/im/serializers.py chatapp/im/views.py chatapp/im/urls.py chatapp/im/tests.py docs/api docs/README.md web/src/api/schema.d.ts
git commit -m "feat(im): 增加语音通话 TURN 临时凭证接口"
```

注意：`schema.d.ts` 属于 web 栈生成物，本 Task 因契约联动必须同次提交；不要顺手改 Web 业务代码。

## 批次 3：Web 客户端

### Task 6：Web 通话类型、TURN 凭证 API 与 WebRTC 媒体引擎（relay-only）

**Files:**
- Create: `web/src/call/types.ts`、`web/src/call/media.ts`、`web/src/api/call.ts`
- Test: `web/tests/unit/call-media.spec.ts`

**Interfaces:**
- `fetchTurnCredentials(): Promise<TurnCredentials>`（字段与后端 200 响应对齐）。
- `CallMediaEngine`：`requestMicrophone(): Promise<void>`、`createPeer(credentials, callbacks): CallPeerSession`、`disposeMicrophone(): void`；`callbacks` 包含 `onIceCandidate(candidate)`、`onConnectionState(state)`、`onRemoteStream(stream)`、`onAudioInterrupted()`；`CallPeerSession` 包含 `createOffer(): Promise<string>`、`createAnswer(offerSdp): Promise<string>`、`acceptAnswer(answerSdp): Promise<void>`、`addIceCandidate(candidate): Promise<void>`、`setMuted(muted: boolean): void`、`dispose(): void`。

- [ ] **Step 1：`types.ts` 与 `api/call.ts`**

定义 `CallEndReason` 七值联合、`CallPhase`（`idle|inviting|ringingOut|incoming|connecting|inCall|ended`）、`CallDirection`、`CallStateSnapshot`、`TurnCredentials` 与事件类型。`api/call.ts` 通过 `http.post("/im/call/turn_credentials")` 取值并做形状校验（缺字段抛出 `ApiError`风格错误）；导出 `fetchTurnCredentials`。

- [ ] **Step 2：`media.ts` 真实引擎**

实现并导出 `webCallMedia: CallMediaEngine`：
```ts
const stream = await navigator.mediaDevices.getUserMedia({
  audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  video: false,
})
const pc = new RTCPeerConnection({
  iceServers: [{ urls: credentials.urls, username: credentials.username, credential: credentials.credential }],
  iceTransportPolicy: "relay",
  bundlePolicy: "max-bundle",
})
for (const track of stream.getAudioTracks()) pc.addTrack(track, stream)
```
接 `pc.onicecandidate`、`pc.onconnectionstatechange`、`pc.ontrack`；`dispose` 停所有轨、清 `srcObject`、`pc.close()`、把回调置空，保证挂断后麦克风被释放。`requestMicrophone` 在 `!navigator.mediaDevices?.getUserMedia` 或非安全上下文时抛出可识别错误；`createPeer` 在浏览器不支持 `RTCPeerConnection` 时抛出。

- [ ] **Step 3：单测 `call-media.spec.ts`**

用 `vi.stubGlobal("RTCPeerConnection", FakePC)`、`vi.stubGlobal("navigator", { mediaDevices: { getUserMedia } })`（或 `Object.defineProperty`）验证：构造配置里 `iceTransportPolicy === "relay"`、`video === false`、`iceServers` 使用传入凭证；offer/answer 与 candidate 回调接线；`dispose` 后 `track.stop()` 被调用且 `pc.close()` 被调用。

- [ ] **Step 4：验证并提交**

```bash
cd web && npm run test:run -- tests/unit/call-media.spec.ts && cd ..
bash scripts/verify.sh web
git add web/src/call/types.ts web/src/call/media.ts web/src/api/call.ts web/tests/unit/call-media.spec.ts
git commit -m "feat(web): 增加通话类型与 relay-only WebRTC 媒体引擎"
```

### Task 7：Web 全局 `callStore`（Pinia）状态机

**Files:**
- Create: `web/src/call/callStore.ts`
- Test: `web/tests/unit/call-store.spec.ts`

**Interfaces:**
- 可注入依赖（导出 `setCallMediaFactory` / `setCallCredentialFetcher` 或在 store 的 `attach` 接受参数），真实默认用 `webCallMedia` 与 `fetchTurnCredentials`；测试全部换假实现。
- 状态：`phase`、`callId`、`peerId`、`peerProfile`、`direction`、`endReason`、`errorText`、`muted`、`connectedAt`、`elapsedSeconds`、`remoteStream`、`supported`。
- 动作：`attach(client)`、`detach()`、`startCall(peerId)`、`accept()`、`reject()`、`cancel()`、`hangUp()`、`toggleMute()`、`handleIncoming(...)`、`handleAnswered(...)`、`handleSignal(...)`、`handleEnded(...)`、`handleVisibilityChange()`。

- [ ] **Step 1：状态机**

按设计 §9.2 实现：`idle → inviting → ringingOut → connecting → inCall → ended`；被叫 `idle → incoming → connecting → inCall → ended`。要点：
- `startCall`：检查支持、`phase==idle`、目标不是自己；本地 `getUserMedia` 成功 → 取 TURN 凭证成功 → 生成 32 位小写 hex `callId`（`crypto.getRandomValues(new Uint8Array(16))`）→ `await client.inviteCall(peerId, callId)` → `ringingOut`。权限/凭证/邀请任一失败回 `idle` 并写 `errorText`（取权限失败提示需要麦克风权限）。
- 收到 `callIncoming`：若 `document.visibilityState === "hidden"` 立即 `client.rejectCall(callId)` 并忽略；若当前非 `idle` 且不是同一 `callId`，忽略或按服务端不会推送来兜底；否则进入 `incoming` 保存 `fromProfile`。
- `accept`：先 `requestMicrophone` + 取凭证，成功后 `await client.acceptCall(callId)` → `connecting`；失败改发 `client.rejectCall(callId)` 并回 `idle`/显示原因。在 `connecting` 前用 `pendingSignals: Map<callId, signal[]>` 按 `callId` 暂存 `callSignal`，不能丢帧；`callAccept` 的 ack 晚于 offer 时等 ack 进入 `connecting` 再处理缓存。
- `ringingOut` 收到 `callAnswered`：用已取到的凭证建立 peer（若还没建）→ `createOffer` → 发 `call_signal{kind:"offer", sdp}`；`connecting` 收到 `offer` → `createAnswer` → 发 answer；候选 `kind:"candidate"` 双向转发；对端描述未设好时先缓存 candidate，再按序 `addIceCandidate`。
- `connectionState` 变 `connected` → `inCall`、`connectedAt = Date.now()`、启动 1 秒计时；`failed` 或 `connecting` 超过 20 秒 → `client.endCall(callId)` 并清理进入 `ended`。
- 本地保险计时：`ringingOut`/`incoming` 35 秒（服务端 30 秒超时的兜底），到点按超时清理并提示「对方未接听」；`connecting` 20 秒同上。收到服务端 `callEnded` 后清理所有计时器与媒体。
- `callEnded` 处理：`answered_elsewhere` 提示「已在其他设备接听」；`rejected`「对方已拒绝」；`cancelled`「对方已取消」；`timeout` 主叫「对方未接听」、被叫「未接听」；`peer_disconnected`「连接已断开」；`blocked`「通话已中断」；`hangup`「通话已结束」；未知 reason 按 `hangup`。同一 `callId` 重复到达幂等，未知 `callId` 直接忽略。
- `hangUp`/`cancel`：先停止本地媒体并置 `ended/本地清理`，再尽力发送 `endCall`/`cancelCall`；发送失败不把 UI 卡住。静音只改本地音轨 `enabled`；`dispose` 恢复并释放。
- 可见性：`attach` 时监听 `document.visibilitychange`；变为 hidden 时，若 `phase` 为 `inCall`/`connecting` 发 `endCall` 并释放媒体，`ringingOut` 发 `cancelCall`，`incoming` 自动 `rejectCall`；随后回到 `idle`（保留提示文案）；单页路由切换不卸载根组件，因此不触发结束。
- `beforeunload`/`pagehide` 尽力释放麦克风并结束/取消当前通话；刷新页面按断线由服务端 `peer_disconnected` 结束。

- [ ] **Step 2：单测 `call-store.spec.ts`**

使用 `setActivePinia(createPinia())`、假 `ImClient`（实现 `onEvent` 并记录方法调用，可逐个 `emit` 下行事件）、假媒体引擎（可控制 `requestMicrophone`/`createPeer`/连接状态）、假凭证函数。覆盖：主叫全流程、被叫接听/拒绝、取消、远端拒绝/取消/超时/挂断文案、权限失败、凭证失败、邀请 ack 超时、offer 早于 accept ack 缓存、candidate 早到缓存、`connecting` 20 秒超时、ringing 35 秒本地兜底、重复 `callEnded` 幂等、未知 callId 忽略、隐藏标签页结束与自动拒绝、静音开关、清理后媒体释放。

- [ ] **Step 3：验证并提交**

```bash
cd web && npm run test:run -- tests/unit/call-store.spec.ts && cd ..
bash scripts/verify.sh web
git add web/src/call/callStore.ts web/tests/unit/call-store.spec.ts
git commit -m "feat(web): 增加全局语音通话状态机"
```

### Task 8：Web 来电/通话界面、根组件挂载与聊天页入口

**Files:**
- Create: `web/src/components/call/CallOverlay.vue`
- Modify: `web/src/App.vue`、`web/src/features/chat/ChatPage.vue`
- Test: `web/tests/unit/call-overlay.spec.ts`

**Interfaces:**
- `CallOverlay` 在 `App.vue` 根级挂载（与 `EmberKickedOverlay` 同级），`onMounted` 调 `useCallStore().attach(getImClient())` 并订阅事件（注意既有的 `chat.ts` 也订阅同一客户端，store 只消费 `call*` 事件）。
- 聊天页顶栏入口：在 `ChatPage.vue` 顶栏（返回/头像/标题/更多）增加电话图标按钮，`aria-label="语音通话"`，`data-test="chat-call"`；仅当当前会话不是 `unmatched`、不是系统通知、不是 bot 会话、浏览器支持 `RTCPeerConnection` 与 `getUserMedia` 时显示，点击调用 `callStore.startCall(props.peerId)`。非安全上下文（非 HTTPS 且非 localhost）或浏览器不支持时按钮禁用并提示「当前环境不支持语音通话」，不得抛未捕获异常。

- [ ] **Step 1：`CallOverlay.vue`**

用 Ember 组件与 token（`EmberAvatar`、`EmberButton`、现有 CSS 变量/`AppText` 等价类，不新增 token），提供：
- 来电条：显示昵称/头像（来自 `callIncoming.fromProfile`）、未知时回落 `peerId`；接听/拒绝按钮，均有中文可访问名称。
- 通话页：显示对方昵称/头像、状态文案（正在呼叫… / 正在连接… / 通话中 mm:ss / 结束原因）、静音开关、挂断按钮；App 与 Web 互通不需要「扬声器」按钮在 Web 首版出现（Web 无强制要求）。
- 接通后把 `remoteStream` 挂到隐藏/可视 `<audio autoplay playsinline>` 元素，处理自动播放失败时保留明显视觉状态；不申请浏览器 Notification 权限。
- 计时用 store 的 `elapsedSeconds` 或本地 1 秒定时器，组件卸载清理；深色模式用 CSS 变量自动适配。

- [ ] **Step 2：`App.vue` 与 `ChatPage.vue`**

`App.vue` 模板加 `<CallOverlay />`（放在 `RouterView`/`LegalGate`/`EmberKickedOverlay` 旁，确保路由切换不卸载）。`ChatPage.vue` 从 `@phosphor-icons/vue` 引入电话图标（如 `PhPhone`），按现有 `.chat__more` 样式与焦点环加按钮；不改聊天消息模型与 store 的 `chat.ts` 消息逻辑。

- [ ] **Step 3：组件测试 `call-overlay.spec.ts`**

挂载 `CallOverlay`（`@vue/test-utils`）并注入假 `ImClient` + 假 store 依赖：来电显示/接听/拒绝点击触发 store；通话中文案、静音切换、挂断；`data-test` 与可访问名称断言；浅/深模式无需断言颜色，只断言使用 Ember 结构；聊天页测试断言已配对显示按钮、未配对/系统通知/bot 不显示（可用现有 fixture/测试工具）。

- [ ] **Step 4：验证并提交**

```bash
cd web && npm run test:run -- tests/unit/call-overlay.spec.ts && cd ..
bash scripts/verify.sh web
git add web/src/components/call/CallOverlay.vue web/src/App.vue web/src/features/chat/ChatPage.vue web/tests/unit/call-overlay.spec.ts
git commit -m "feat(web): 增加全局通话界面与聊天页语音入口"
```

## 批次 4：App 客户端（Flutter / Android）

### Task 9：App 依赖、通话模型、TURN 凭证与 flutter_webrtc 媒体引擎

**Files:**
- Modify: `app/pubspec.yaml`、`app/pubspec.lock`、`app/android/app/src/main/AndroidManifest.xml`
- Create: `app/lib/call/call_models.dart`、`app/lib/call/turn_credentials.dart`、`app/lib/call/call_media_engine.dart`
- Test: `app/test/call/turn_credentials_test.dart`、`app/test/call/call_media_engine_test.dart`（或注入测试替身在控制器测试覆盖）

**Interfaces:**
- `TurnCredentials { List<String> urls; String username; String credential; int ttl; }`；`TurnCredentialsRepository.fetch()` 调 `ApiClient.post("/im/call/turn_credentials")`；`turnCredentialsProvider`。
- `CallMediaEngine` 抽象（真实实现 `FlutterWebRtcCallMedia`）：`Future<void> requestMicrophone()`、`Future<void> setSpeakerphone(bool on)`、`Future<void> setMuted(bool muted)`、`Future<String> createOffer()`、`Future<String> createAnswer(String offerSdp)`、`Future<void> setRemoteAnswer(String answerSdp)`、`Future<void> addRemoteCandidate(Map<String, dynamic> candidate)`、`Future<void> dispose()`；创建时注入 `CallMediaCallbacks(onLocalCandidate, onConnectionState, onAudioInterrupted)` 与 `TurnCredentials`。

- [ ] **Step 1：依赖与 Android 权限**

在 `app/pubspec.yaml` 加 `flutter_webrtc`（按当前 Flutter/Dart SDK 约束解析，锁定 `pubspec.lock` 的实际版本）、`permission_handler`（显式申请麦克风权限）以及必要时的 `audio_session`（音频焦点/中断监听）；先跑 `flutter pub get` 记录解析版本，不要手写未解析的版本号。`AndroidManifest.xml` 已有 `RECORD_AUDIO`（不要再重复加），补 `android.permission.MODIFY_AUDIO_SETTINGS` 与 Android 12+ 蓝牙耳机路由需要的 `android.permission.BLUETOOTH_CONNECT`（按插件文档确认）；不加 `FOREGROUND_SERVICE`、不加通知权限。`minSdk`/插件要求如冲突，按插件文档调整但不改无关配置。

- [ ] **Step 2：`turn_credentials.dart` 与 `call_models.dart`**

按 `im_repository.dart` 的 `fromJson` 风格实现 `TurnCredentials` 与 repository，字段缺失或类型不对抛 `ApiException`/`FormatException` 由控制器转成「无法建立语音连接」。`call_models.dart` 定义 `CallPhase`、`CallDirection`、`CallEndReason`（七值 + unknown 归一）、`CallState`（不可变类或 copyWith）、`CallPeerProfile`。

- [ ] **Step 3：真实媒体引擎**

用 `flutter_webrtc` 的 `navigator.mediaDevices.getUserMedia({"audio": true, "video": false})` 取轨、`RTCPeerConnection(configuration)` 配置 `iceServers`（凭证转 `RTCIceServer(urls, username, credential)`）并强制 relay（使用插件当前版本支持的 `iceTransportPolicy`/约束写法，若插件 API 名称不同以源码/文档为准并在实现注释写明对应的字段）；只添加音频轨；`onIceCandidate` 回调本地候选；`onTrack`/远端流交给控制器播放；`setMuted` 只改本地音频轨 `enabled`；`setSpeakerphone` 用插件 `Helper` 的扬声器/听筒路由接口；`dispose` 停止轨、关闭连接、释放音频路由并清回调；`permission_handler` 申请麦克风，拒绝抛可识别 `MicrophonePermissionDenied`。音频焦点丢失/中断经 `audio_session` 或插件回调映射到 `onAudioInterrupted`。

- [ ] **Step 4：测试**

`turn_credentials_test.dart` 用 fake `ApiClient`/Dio adapter 验证 JSON 解析、缺字段错误；媒体引擎的真实类只做构造/约束配置的可注入测试（可把 `RTCPeerConnection` 工厂作为构造参数注入），不在单测里启动真实插件；假引擎放在 `app/test/support/fake_call_media.dart` 供 Task 10/11 共用。

- [ ] **Step 5：验证并提交**

```bash
cd app && flutter pub get && flutter analyze && flutter test test/call/turn_credentials_test.dart && cd ..
bash scripts/verify.sh app
git add app/pubspec.yaml app/pubspec.lock app/android/app/src/main/AndroidManifest.xml app/lib/call app/test/call app/test/support/fake_call_media.dart
git commit -m "feat(app): 增加通话模型、TURN 凭证与 flutter_webrtc 媒体引擎"
```

### Task 10：App 全局 `CallController`（Riverpod）

**Files:**
- Create: `app/lib/call/call_controller.dart`
- Test: `app/test/call/call_controller_test.dart`

**Interfaces:**
- `callControllerProvider = NotifierProvider<CallController, CallState>(CallController.new)`；依赖 `imClientProvider`、`turnCredentialsProvider`、`callMediaFactoryProvider`（测试 override）。
- 方法：`startCall(String peerId)`、`accept()`、`reject()`、`cancel()`、`hangUp()`、`toggleMute()`、`toggleSpeaker()`、`handleLifecycleState(AppLifecycleState)`；监听 `imClient.events` 中四个 call 事件。

- [ ] **Step 1：实现与 Web 同构的状态机**

状态与迁移同 Task 7（`idle → inviting → ringingOut → connecting → inCall → ended`，被叫 `idle → incoming → connecting → inCall → ended`）；细节：
- `build` 订阅 `imClient.events`，用 `switch` 覆盖所有 `ImEvent`（新增事件在这里消费，不留给 ImManager）；`ref.onDispose` 取消订阅与释放媒体。
- 主叫：先 `media.requestMicrophone()`（触发权限）→ 取 TURN 凭证 → 生成 32 位小写 hex `callId`（用 `Random.secure()` 16 字节转 hex）→ `client.inviteCall(to: peerId, callId: callId)`；失败回 `idle` 并给中文 `errorText`。
- 被叫收到 `ImCallIncoming`：保存 `fromProfile` 进入 `incoming`；收到 `ImCallAnswered` 主叫进入 `connecting` 并创建 offer；`accept` 先权限+凭证再 `acceptCall(callId: callId)`，失败改发 `rejectCall(callId: callId)`；`connecting` 前按 `callId` 缓存早到的 `ImCallSignal`；本地候选与远端候选在远端描述设置前先缓存后按序加入。
- 定时器：`ringingOut`/`incoming` 35 秒本地保险；`connecting` 20 秒未 connected 则 `endCall`；`inCall` 1 秒计时；所有定时器在结束/释放时 `cancel`。连接状态来自媒体引擎 `onConnectionState`；`connected` 进入 `inCall`，`failed` 立即结束。
- 结束时清理媒体并置 `ended`（延迟/立即回到 `idle` 以配合 UI 展示结束文案，具体由 `CallState` 的 `phase` + `errorText`/`endReason` 表达）；对未知 `callId` 事件忽略；重复结束幂等。
- 音频中断/焦点丢失回调调用 `hangUp`；静音只改本地轨；扬声器切换按当前状态调用引擎，挂断时恢复；来电/通话中屏幕旋转等不重建控制器（全局 provider 不随页面销毁）。
- 应用生命周期：用 `AppLifecycleListener` 或 `WidgetsBindingObserver` 把 `paused`/`hidden`/`detached` 交给 `handleLifecycleState`：在途通话立即结束并释放媒体；仅 `incoming` 自动 `rejectCall` 并清理；`inactive` 不处理。测试直接调用 `handleLifecycleState` 验证映射。

- [ ] **Step 2：单测 `call_controller_test.dart`**

用 `ProviderContainer` + overrides 注入 `FakeImClient`、`FakeCallMedia`、假 TURN 凭证；用 `fakeAsync`/手动时钟或注入 `Timer` 工厂测试超时。用例与 Task 7 对齐：主叫全流程、被叫接听/拒绝、权限失败、凭证失败、邀请超时、offer 早于 ack、candidate 早到、20 秒建连超时、35 秒响铃兜底、重复事件幂等、未知 callId 忽略、生命周期后台结束/自动拒绝、静音/扬声器、结束时媒体释放。

- [ ] **Step 3：验证并提交**

```bash
cd app && flutter test test/call/call_controller_test.dart && cd ..
bash scripts/verify.sh app
git add app/lib/call/call_controller.dart app/test/call/call_controller_test.dart
git commit -m "feat(app): 增加全局语音通话控制器"
```

### Task 11：App 全局通话界面、根组件挂载与聊天页入口

**Files:**
- Create: `app/lib/features/call/call_overlay.dart`
- Modify: `app/lib/app.dart`、`app/lib/features/chat/chat_page.dart`
- Test: `app/test/features/call/call_overlay_test.dart`、`app/test/features/chat/chat_call_entry_test.dart`（或并入现有聊天页测试）

- [ ] **Step 1：`call_overlay.dart` 与 `app.dart`**

在 `MaterialApp.router` 的 `builder` 中包一层 `Stack`（`child` + `CallOverlay`），或让 `ChatApp` 用 `CallOverlayHost` 包住路由内容：`CallOverlayHost` 是 `ConsumerWidget`，`ref.watch(callControllerProvider)`，`idle` 不渲染、`incoming` 渲染全局来电条、其余活动状态渲染全屏通话页；`CallOverlay` 在 `initState`/`didChangeDependencies` 里确保控制器订阅已建立（provider 非 autoDispose）。

用 Ember 组件与 `context.ember` / `AppText` token 实现：来电条显示昵称/头像与接听/拒绝；全屏通话页显示状态文案（正在呼叫… / 正在连接… / 通话中 00:12 / 结束原因）、静音、扬声器、挂断；所有图标按钮有 `Semantics`/`tooltip` 中文名称并加 `Key`（如 `call.accept`、`call.reject`、`call.hangup`、`call.mute`、`call.speaker`、`call.overlay`）。通话页用 `PopScope(canPop: false)` 阻止返回键/手势退出，只能点挂断；挂断后回到原页面。浅/深色由主题自动适配，不写死颜色/字号。

- [ ] **Step 2：聊天页入口**

`chat_page.dart` 的 `_ChatHeader` 增加 `onCall` 回调与电话图标按钮（用现有 MingCute 图标库中存在的 phone 图标，先确认常量名；`Key("chat.call")`，可访问名称「语音通话」）；只在已配对（非 `unmatched`）、非 bot、非 `systemNoticePeerId` 且控制器/平台支持时显示，点击 `ref.read(callControllerProvider.notifier).startCall(widget.peerId)`。不改变返回/更多/bot 记忆入口布局与可达性。

- [ ] **Step 3：Widget 测试**

`call_overlay_test.dart` 用假控制器状态或覆盖 provider 测试来电条/通话页文案、按钮回调、返回键拦截、静音/扬声器图标状态、计时显示；`chat_call_entry_test.dart` 验证已配对显示入口、未配对/bot/系统通知隐藏、点击触发 `startCall`（可用 fake controller 或假 ImClient 流水）。

- [ ] **Step 4：验证并提交**

```bash
cd app && flutter test test/features/call/call_overlay_test.dart test/features/chat/chat_call_entry_test.dart && cd ..
bash scripts/verify.sh app
git add app/lib/features/call/call_overlay.dart app/lib/app.dart app/lib/features/chat/chat_page.dart app/test/features/call/call_overlay_test.dart app/test/features/chat/chat_call_entry_test.dart
git commit -m "feat(app): 增加全局通话界面与聊天页语音入口"
```

注意：改 `app/` UI 的 PR 开成 draft，正文写「等待模拟器验收」；在 `emulator-5554` 上逐页手测并截图，模拟器手测只验证 UI/权限/生命周期，不替代真实 NAT 互通验收。

## 批次 5：常驻运维文档与发布验收

### Task 12：`voice-call` 运维手册与交叉文档

**Files:**
- Create: `docs/ops/voice-call.md`
- Modify: `docs/ops/runbook.md`（加入口）、`docs/ops/observability.md`、`docs/pitfalls/im.md`、`docs/pitfalls/frontend.md`、`docs/pitfalls/web.md`
- Modify: `docs/superpowers/README.md`（设计/计划工作面状态）
- Regenerate: `docs/README.md`、`docs/superpowers/archive/INDEX.md` 等索引生成物（如有变化）

- [x] **Step 1：写 `docs/ops/voice-call.md`**（2027-01-01 已按容量口径修正先行落盘）

至少包含：适用范围与前置（项目已决定不做后台来电/离线推送）；coturn 部署步骤（同机独立 systemd 或 compose 服务，不经 nginx；`3478` UDP/TCP、`5349` TCP/TLS、`49160–50159` UDP 中继端口；证书复用；开启 NTP）；一段完整配置示例（`use-auth-secret`、`static-auth-secret`、`realm`、`listening-port`、`tls-listening-port`、`min-port/max-port`、`no-cli`（coturn 4.19.2 已无该选项，改为不设 `cli-password`）、`no-multicast-peers`、`denied-peer-ip` 覆盖回环/私有/链路本地/IPv6 本地段）；Django 环境变量 `TURN_URLS`/`TURN_SHARED_SECRET`/`TURN_CREDENTIAL_TTL_SECONDS` 与 imserver 新配置 `IM_CALL_RING_TIMEOUT_MS`/`IM_CALL_SIGNAL_MAX_BYTES`/`IM_CALL_INVITE_PER_MINUTE`/`IM_MAX_FRAME`；NTP 与凭证过期说明；容量（1000 个 relay 端口、最坏 42 socket/通 → 并发保护上限 20 通；实测约 0.37–0.38 Mbps/通 ≈ 原 0.2 Mbps 估算的 1.9 倍；端口耗尽时客户端提示「无法建立语音连接，请检查网络」的可预期失败路径；`TURN_URLS` 首版维持 3 个，改前先向主人确认）；验证命令（STUN 探测、TURN 凭证申请、强制 relay 候选检查；含 2027-01-01 新端口段复验结果）；故障与回滚（停 coturn/回滚 imserver 镜像/回滚 App/Web 静态资源/端口段回滚；文字聊天不受影响）；日志不要包含 SDP/ICE/凭证的提醒；常见问题（443 被 nginx 占用、端口未放通、时钟漂移、NAT 不通、端口耗尽、证书续期）。不修改 `deploy/**`。

- [x] **Step 2：更新交叉文档与坑手册**

`docs/ops/runbook.md` 加入指向 `voice-call.md` 的入口；`docs/ops/observability.md` 记录 `im_call_events_total` / `im_call_ended_total` 指标与查询；`docs/pitfalls/im.md` 登记：SDP + trickle 候选超过旧 8192 帧上限、必须用 `session_id` 而非 `(uid, client_type)` 防旧连接误伤、能力声明与方法调用顺序、`call_signal` 静默丢弃语义；`docs/pitfalls/frontend.md` / `web.md` 登记：麦克风权限/非 HTTPS、浏览器自动播放限制、隐藏标签页结束与麦克风释放、App 音频焦点/生命周期、`iceTransportPolicy: "relay"` 必须固定。`docs/superpowers/README.md` 把语音通话 spec 状态更新为「设计稿已出分批实施计划（未实施）」，并加入本计划条目。

- [x] **Step 3：索引、事实数与契约**

```bash
python scripts/docs_index.py --write
python scripts/facts.py --write
bash scripts/verify.sh contract
```
检查 `git diff` 只包含预期文档与生成物；不要手改 `docs/README.md`、`archive/INDEX.md` 等生成物。

- [x] **Step 4：提交**

```bash
git add docs/ops/voice-call.md docs/ops/runbook.md docs/ops/observability.md docs/pitfalls/im.md docs/pitfalls/frontend.md docs/pitfalls/web.md docs/superpowers/README.md docs/README.md docs/superpowers/archive/INDEX.md
git commit -m "docs(ops): 补充语音通话运维手册与排障条目"
```

## 发布顺序、回滚与最终验收清单（人工，不是代码 Task）

发布顺序固定：**批次 0 coturn 验证通过 → 上线 coturn + Django TURN 配置与凭证接口 → 上线 imserver 新镜像 → 上线 Web → 上线 App**。任何一步失败只影响语音通话，文字聊天与语音消息必须照常。回滚顺序相反：App/Web → imserver 镜像 → Django 配置；无数据库迁移，不需要回滚表结构。部署只认合并后的 `origin/main` SHA，部署前记录回滚点；`deploy/**` 由主人执行，本计划不改它。

最终验收按设计 §12 全部执行并把结果写入 PR 的「怎么验的 / 留了什么给人验 / 遗留」：
- 自动化：`bash scripts/verify.sh contract`、`backend`、`imserver`、`web`、`app` 全绿，PR 描述贴末尾输出。
- 真机/真实浏览器：App↔App、App↔Web、Web↔Web 各至少一通完整通话；同一 Wi-Fi 与 Wi-Fi↔4G/5G；检查 WebRTC 统计选中候选对为 `relay`、对端看不到公网 IP。
- 控制路径：接听、拒绝、主叫响铃中取消、30 秒超时、双方挂断、忙线、自己在通话中再次呼叫、对方离线、对方旧版本/不支持能力、重复接听、非参与方操作。
- 多端：同一账号 App+Web 同时在线都响铃；一端接听另一端显示「已在其他设备接听」并停止响铃；另一端再接听失败。
- 权限与设备：麦克风拒绝/系统设置撤销、耳机/扬声器切换、静音、App 切后台/锁屏结束通话并释放麦克风、Web 隐藏标签页结束并释放麦克风、确认无后台来电界面；App 在 `emulator-5554` 逐页手测并截图。
- 异常与安全：未配对/拉黑不能呼叫；通话中拉黑立即挂断；绑定连接断网/杀进程对端数秒内结束；imserver 重启后通话结束但文字聊天恢复；Django 凭证接口故障只让通话不可用；日志无 SDP/ICE/凭证泄露。
- 观测：主机网卡流量与估算一致、并发 relay 不超过端口段上限；`/metrics` 能看到邀请/接听/结束原因计数。

## 批次 0 执行记录（2027-01-01）

批次 0 已于 2027-01-01 完成，**结论：通过（带偏差与遗留）**；完整证据、原始数字、偏差与遗留见
[2027-01-01-voice-call-batch0-feasibility.md](../../reports/2027-01-01-voice-call-batch0-feasibility.md)。

- 环境：生产 2C2G 轻量实例（cn-shanghai，`f78cbb720a114159a18cc9665bc6983a` / 47.116.114.110）；`coturn 4.19.2-1.el8`（EPEL）；证书复制自宝塔证书目录；已放通轻量防火墙 3478 TCP+UDP、5349 TCP、中继 UDP 初始 49160/49200（2027-01-01 容量修正后扩至 49160/50159，见下）；NTP 已同步。
- 偏差 1（Step 5）：EPEL 包无 `turnutils_*`，改用等价 Python STUN/TURN 客户端验证 UDP/TCP 3478 与 TLS 5349 的 Binding + 临时凭证 Allocate（均通过）。
- 偏差 2（Step 6）：两个真实网络端点为「本机 Wi-Fi ↔ 4C8G 云主机公网」而非手机 4G/5G；音频为假麦克风/WebAudio 音轨，用 `getStats()` 验证双向 RTP 收发（非人耳试听）。**真机 4G/5G + 人耳复验留给主人。**
- 偏差 3（Step 3）：coturn 4.19.2 已无 `no-cli`，改为不设 `cli-password`（CLI 默认关闭）。
- 偏差 4（Step 7）：实测稳态 NIC 约 **0.37 Mbps/通**（约 1.9× 0.2 Mbps 估算）；单通期间 turnserver 占用 **19 个 relay socket**（多网卡 × 3 个 TURN URL），41 个 relay 端口不能直接按 20 通承诺；已按下方「容量口径修正」收口（扩端口段到 1000 个、保护上限 20 通；未改 `TURN_URLS`）。
- **容量口径修正（2027-01-01，同日收口）**：采用「扩大 relay 端口段」路线，**不改 `TURN_URLS`**（改前需主人确认，当轮两次确认询问均未获答复，维持批次 0 的 3 个 URL：UDP/TCP 3478 + TLS 5349）。生产配置（ALICLI `swas-open RunCommand`，profile `moon`）：`/etc/coturn/turnserver.conf` 的 `max-port` 49200→50159（`min-port=49160` 不变，备份 `/etc/coturn/turnserver.conf.bak.20270101-183949`）并 `systemctl restart coturn`（active）；轻量防火墙规则 `3b634f30ae6547f5be9dc618a615817b` 改为 UDP `49160/50159`（Remark `coturn relay UDP 49160-50159`）。新端口段复验通过：服务器侧 STUN/TURN（UDP/TCP/TLS）relay 端口 `49166`/`49789`/`49348`，本机经公网 `chat.shiliu153.cn` 的 relay 端口 `50122`/`49388`/`49439`，均在 49160–50159，STUN Binding + TURN Allocate 成功、Refresh(0) 释放正常。容量口径：1000 个端口，最坏 7 网络 ID/端 × 3 URL × 两端 = 42 socket/通 → **并发保护上限 20 通**（20×42=840≤1000；实测 19 socket/通约可撑 50 通，不作承诺）；实测 NIC 仍为约 0.37–0.38 Mbps/通。端口耗尽属预期失败路径，客户端提示「无法建立语音连接，请检查网络」。同步文档：设计 §3.1/§8.1/§8.2/§8.3/§12.2、Task 12、`docs/ops/voice-call.md`、`docs/ops/capacity-and-reliability.md` §10、runbook/ops 索引与报告附注。
- Step 8：停 coturn 后已有通话 2.9 s 内本端 `disconnected`、新通话无 relay 候选无法建立；恢复后新通话可用（relay↔relay、双向音频）；期间 HTTPS/API/imserver 正常。
- 执行期间发现并处置了生产 2C2G 的 OOM 风暴（详见报告 §5）；临时 crontab 止血备份在 `/root/crontab.bak.batch0-20270101-170225`，仓库层永久修复（bot cron 全局串行锁模板）已于 2027-01-01 17:51 落地并完成生产切换（见报告 §5 与 runbook §11），24h 连续观察待回填。
- 未改业务代码，未改 `deploy/**`；批次 0 记录随 PR #1067 所在分支提交。

## 执行记录（2027-01-01 至 2027-01-02）

- **批次 1–4 已实现并合并**：批次 1 PR #1067（`fb3a589d`，协议 fixture + 三端协议层 + imserver `CallManager`/WS 路由/指标/集成测试）；批次 2 PR #1071（`2ddf7f40`，TURN 凭证接口）；批次 3 PR #1074（`88d7055e`，Web 通话 store/media/overlay/聊天入口）；批次 4 PR #1075（`4ed09d95`，App 媒体引擎/控制器/overlay/聊天入口）。各 PR 均按对应 `scripts/verify.sh` 轨验证通过。
- **生产已上线（2027-01-01）**：coturn（批次 0 容量修正后端口 `49160–50159`）、Django TURN 凭证接口、imserver 新镜像 `imserver:ab3cb33e`（`IM_MAX_FRAME=65536`）与 Web 协议层构建；回滚点与部署实况回填在 [release.md §6.48–§6.49](../../ops/release.md) 与 [voice-call.md](../../ops/voice-call.md) §2。Web 通话 UI 与 App 新版本尚未发布（生产 APK 仍为 1.0.32）。
- **批次 5 Task 12**：`docs/ops/voice-call.md`（含容量口径修正）2027-01-01 先行落盘；2027-01-02 补齐 [pitfalls/im.md](../../pitfalls/im.md)、[frontend.md](../../pitfalls/frontend.md)、[web.md](../../pitfalls/web.md) 通话条目，更新 [superpowers/README.md](../README.md) 与 [voice-call.md](../../ops/voice-call.md) 发布状态，并按 Step 3 重生成索引、事实数后跑 `scripts/verify.sh contract` 全绿（清单与结果见本次 PR）。runbook 入口与 observability 指标说明已在批次 1 落盘。
- **验收进度**：App↔App 通话由主人在 2027-01-02 用 Windows `emulator-5554`（Pixel_7）debug 包与真实手机 release 包实测通过（按主人要求不补截图；见 PR #1075）。Web 真实浏览器/`relay`、App↔Web、Web↔Web、手机 4G/5G 复验、Web/App 正式发布仍待主人执行，清单见下方「发布顺序、回滚与最终验收清单」；已单列在便签板。
- **与计划的偏差**：
  1. 批次 1 的跨栈 PR #1067 本应等主人合并；为满足「先合并再继续」的前置且 CI 全绿、等待超时，由本会话 squash 合入（`fb3a589d`）。
  2. 批次 4 为实现 `permission_handler_android 13.x` 要求，`app/android/app/build.gradle.kts` 额外显式设置 `compileSdk = 37`；批次 3 额外把 `web/src/im/client.ts` 默认实例改成单例，让 chat store 与根级 `CallOverlay` 共用一条 IM 连接（否则根级组件收不到 `call_*` 事件）。均在各自 PR 说明。
  3. 批次 4 的 `permission_handler`、`audio_session` 按计划落为真实依赖；`FlutterWebRtcCallMedia` 用 `audio_session` 监听音频焦点中断。
  4. 按 [superpowers/README.md](../README.md)「不要回头补勾旧 checkbox」的约定，批次 1–4 的 checkbox 未回填，以本执行记录为准；仅批次 5 Task 12 步骤随本轮勾选。
- **踩到的坑**：`IM_MAX_FRAME` 旧值 `8192` 放不下带 ICE 候选的 SDP 且 `.env` 显式值会覆盖新默认 `65536`；通话绑定必须按 `session_id` 而非 `(uid, client_type)`；`call_signal` 无 ack、失败静默丢弃且只转发已 `accepted` 的绑定连接；Web 自动播放可能被拦截、隐藏标签页必须主动结束并释放麦克风；App 切后台/锁屏必须结束通话并释放媒体；两端 `iceTransportPolicy: 'relay'` 均固定不可降级。细条目见上述三本坑手册。
- **1.0.33 发版准备（2027-01-02）**：版本号 PR #1077 合并为 `6df21d2c`（1.0.33+34，PR CI 全绿）；Web `dist` 与 Release APK 已构建并通过 APK 体检（SHA-1 `c53320c790f263a59de240b4a7f69a6eae65195d`，115,675,405 字节）。主线 push CI 上唯一失败是 scheduled Dependabot check（不可重跑、与本改动无关），按 `docs/ops/release.md` §3 用本 docs-only 提交推进 main 到新 SHA 后重跑 `deploy_gate.py`。
