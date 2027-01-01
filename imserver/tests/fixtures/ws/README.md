# 跨栈 IM 协议 fixture(backlog E-2)

这里放 **IM WebSocket 协议帧的共享样例**,是三端(App / Web / imserver)唯一的
「线上帧长什么样」的事实来源。

| 文件 | 方向 |
|---|---|
| `client_to_server.json` | 客户端 → 服务端(上行:auth / ping / send / read / revoke / conversation_delete / typing / call_invite / call_accept / call_reject / call_cancel / call_end / call_signal) |
| `server_to_client.json` | 服务端 → 客户端(下行:auth_ok / pong / kicked / kicked_revoked / error / ack / message / read / revoked / self_read / conversation_deleted / typing / call_incoming / call_answered / call_signal / call_ended) |

## 谁在读它

| 端 | 测试 | 校验方式 |
|---|---|---|
| imserver | `imserver/tests/frames_fixture_test.cpp`(CI:`imserver.yml` → `test.sh`) | 下行帧用**真实序列化函数**生成,与 fixture 逐字段比对;上行帧做结构校验 |
| App | `app/test/im/protocol_fixture_test.dart`(CI:`app.yml`) | 用 `SelfImClient` 的真实解析路径吃 fixture,断言产出的事件/消息模型;并断言客户端实际发出的帧与上行 fixture 一致 |
| Web | `web/tests/unit/im-protocol-fixture.spec.ts`(CI:`web.yml`) | 同上(`SelfImClient` + `messageFromJson`) |

> 三端 CI 的 `paths` 都包含 `imserver/tests/fixtures/**`:只改 fixture 也会把三条轨都拉起来。

## 改协议的正确姿势(必须同一次改动)

1. 先改 fixture(它代表新契约);
2. 改 imserver 的序列化/解析;
3. 改 App 与 Web 的收发解析;
4. 三端测试全绿才能合并。

**只改一端 = 另外两端红**,这是有意的:以前「服务端改了帧格式」只有人工手测能发现
(审查 D-3)。

## 比对规则

- **动态字段**:`auth` 的 `token` 在 fixture 里是占位符 `<IM_TOKEN>`,测试只校验类型;
  下行帧里的 `server_time` / `ts` 用固定值,服务端测试直接传这些常量,不做模糊匹配。
- **媒体签名**:`image.url` / `image.thumb_url` / `voice.url` 在 fixture 里是**不带 query**
  的规范地址;线上帧会追加 `?e=&s=` 限时签名,服务端测试比对前统一剥掉 query
  (签名算法本身由 `imserver/tests/media_sign_test.cpp` 覆盖)。
- **枚举**:上行 `send` 的 `kind` 只能是 `text` / `image` / `voice` / `custom`;
  `custom` **只放行贴纸**(`{"type":"sticker","id":"sticker_NN"}`,2026-11-07 批次 J),
  `match_notice` / `ban_notice` 等系统灰条仍由服务端内部产生(`/internal/send`),
  客户端发这类载荷会被 imserver 以 `42201` 拒绝(防止冒充系统通知)。
- **kicked 的 reason**(2026-12-14 起,#789):合法值只有四个,服务端只产这四个,
  App / Web 都按它出文案,**未知值必须回落「其他设备登录」那句通用文案**(前向兼容):

  | reason | 何时光发 | App 文案 | Web 处理 |
  |---|---|---|---|
  | `multi_device` | 同一类端被另一台设备顶下线(同类互顶) | 账号已在其他设备登录,请重新登录 | 判为顶号(`inactive`,不清凭证、不自动重连) |
  | `banned` | 封禁 | 账号已被封禁 | 全屏提示 + 清凭证 |
  | `deleted` | 注销 | 账号已注销 | 全屏提示 + 清凭证 |
  | `revoked` | 「退出所有设备」(`POST /auth/logout/all`) | 你已退出所有设备,请重新登录 | 全屏提示 + 清凭证 |
  | 其它(未知) | 不应出现;客户端为前向兼容兜底 | 回落到 `multi_device` 那句 | 回落到通用文案 |

  fixture 里两条 kicked 帧(`kicked` = `multi_device`、`kicked_revoked` = `revoked`)钉住
  形状;合法集合的机械判定在 `imserver/src/net/frames.h::is_legal_kick_reason`
  与 `imserver/tests/frames_fixture_test.cpp` 的 `KickReasonOnlyAcceptsContractValues`。
- **语音通话 `call_*` 帧与 `auth.capabilities`(2026-12-31 起)**:
  - `auth.data.capabilities` 是可选字符串数组;声明 `call_audio` 的连接才具备通话能力(会收到 `call_incoming`,也允许发起 `call_invite`),未声明 / 老版本 / 非数组都按不支持处理,未知能力值忽略。
  - 上行控制帧 `call_invite` / `call_accept` / `call_reject` / `call_cancel` / `call_end` **必须带 `id`** 并等 ack;失败错误帧带同一个 `id`(客户端只判对应请求失败,没有 `id` 的旧错误帧才按原口径失败全部 pending)。
  - 上行 `call_signal` **没有 `id`、不 ack**;`data.signal` 是不透明 JSON 对象(序列化后 ≤ 16384 字节);超限 / 不合法 / 非绑定连接由服务端静默丢弃,绝不回错误帧。
  - `call_id` 固定 32 位小写十六进制;`call_invite` 的 `data` 只有 `call_id` + `to`,其余控制帧 `data` 只有 `call_id`。
  - 下行 `call_incoming` 的 `from_profile` 由服务端查库填充,不信任客户端自报资料。
  - 下行 `call_ended.reason` 合法值只有七个:`hangup` / `rejected` / `cancelled` / `timeout` / `peer_disconnected` / `blocked` / `answered_elsewhere`;客户端遇到未知值按 `hangup` 处理(前向兼容)。合法集合的机械判定在 `imserver/src/net/frames.h::is_legal_call_end_reason`。
  - 改这些帧仍必须「四处同改」:fixture + imserver(`frames.h` 与契约测试)+ App(`im_client.dart` / `self_im_client.dart`)+ Web(`types.ts` / `self/client.ts`),三端契约测试一起绿才能合并。
- **新增帧**:fixture 里加一条 `{"name","frame"}` 后,服务端测试会因为
  「fixture 新增了帧但服务端没有对应构造」而红 —— 先把序列化函数加进
  `imserver/src/net/frames.h`,再补 App/Web 的解析与断言。
