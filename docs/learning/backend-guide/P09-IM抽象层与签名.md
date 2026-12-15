---
状态: 生效中
复核: 每批读完一批后
---

# P09 · 自建 IM 抽象层与签名（约 2400 行）

> 上一批：[P08 滑卡与配对](P08-滑卡与配对.md) · 下一批：[P10 Celery 异步副作用](P10-Celery异步副作用.md)
> 预计 2 小时 · 本批讲清"**如何与一个不可靠的外部系统打交道**"，这是全项目最值得抄走的一套工程约定
> ⚠️ **2026-11-08 起腾讯云 IM 分支已删除**：唯一后端是自建 imserver（C++，WS :9100 / HTTP :9101）。旧的 `im/signature.py`（腾讯 userSig）不复存在，本册按当前代码重写。

---

## §1 本批目标

1. 说出 `im/client.py` 与 `im/self_client.py` 的分工，以及"对外永不抛异常"为什么必须是这个约定；
2. 说出 IM token（`im/token.py`）的构造与 claim，以及它和 Django JWT 的关系；
3. 说出 `im/self_client.py` 调 imserver 内部 API 的 HMAC 签名怎么算；
4. 解释 `POST /im/user_sig` 里"同步版本 → 取版本 → 带版本踢旧会话 → 签发"的顺序为什么不能反；
5. 说出 IM 账号供给（建号）为什么放在这个接口里，以及失败时为什么返回 503；
6. 说出聊天媒体（图片/语音）的签名 URL 与上传接口大致怎么工作。

---

## §2 读前必建概念

### 1）跨系统边界的三种姿态

| 姿态 | 表现 | 本项目用在哪 |
|---|---|---|
| 失败就抛（fail fast） | 异常向上传，接口 500 | **绝不用在跨系统调用上** |
| 失败返回 False/None + 日志 | 调用方决定怎么办 | `im/client.py` 与 `im/self_client.py` 的对外约定 |
| 失败转异常 + 自动重试 | 交给队列与重试策略 | `im/tasks.py`（P10） |

**这个分层是刻意的**：`self_client` 层只负责"把请求发出去、把结果翻译成 True/False/None"，不决定业务怎么办；`client` 层只剩语义与文案（灰条文案、系统通知身份、幂等 id 等），传输委托给 `self_client`；`tasks` 层知道"Celery 会重试"，所以把 False 变成异常去触发重试。

### 2）为什么响应路径禁止第三方调用（以及唯一例外）

一次 HTTP 请求里如果同步调外部系统：
- 用户要等一个超时（内部 API 超时 5 秒）；
- 外部抖动时，你的接口跟着 500，而业务数据其实已经写成功了；
- 无法重试（请求已经返回了）。

所以纪律是：**响应路径只写库 + 入队**，真正的外部调用在 worker 里做。

**唯一的例外是 `POST /im/user_sig`**：客户端必须拿到 IM token 才能连 WS，这一步省不掉。它同步做三件事（`im/views.py` 第 127–133 行）：`ensure_account`（幂等建号，失败不阻断签发）、`ensure_version` + `set_session_version`（把该端版本同步给 imserver，**失败直接返回 503 fail-closed**）、再视情况 `kick_user`。作者用"幂等 + 失败不写标记 + 顺序固定"把风险压到最低——**读到这里要能体会到这是权衡后的例外，不是违规**。

### 3）IM token 的构造（`im/token.py`，73 行）

```
payload = {
  "sub": "u{user_id}", "uid": user_id, "iat": now, "exp": now + ttl,
  "jti": uuid4().hex, "sv": session_version, "ct": client_type
}
token = HS256-JWT(payload, settings.IM_SELF_SECRET)
```
- 密钥 `IM_SELF_SECRET` 与 C++ imserver **必须同值**（不一致 → WS 握手 40101）；
- `sv` 是该端会话版本、`ct` 是端类型（`app`/`web`），imserver 按 `(uid, ct)` 比对 `sv`，所以"一个 App + 一个网页同时在线，同类端第二次登录顶掉前一个"；
- `verify_im_token` 校验签名/过期/`sub == f"u{uid}"`，失败返回 `None` 不抛异常。

### 4）内部 API 的 HMAC 签名（`im/self_client.py` 第 47–89 行）

Django → imserver 的 `/internal/*` 调用不是 JWT，而是 HMAC：
```
body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
timestamp = str(int(time.time()))
signing = f"{timestamp}\nPOST\n{path}\n{body}".encode()
signature = hmac_sha256(settings.IM_SELF_INTERNAL_SECRET, signing).hexdigest()
headers: X-IM-Timestamp / X-IM-Signature
```
请求体必须与参与签名的那份**逐字一致**（`separators` 固定、不重新序列化）；超时 5 秒；任何异常只记日志、返回 `None`/`False`，并按结果给 `metrics.im_call(path, ok)` 计数。`_post_json` 返回响应体（`mark_read` 要读 `read_seq`），`_post` 只是 `is not None` 的包装。

### 5）为什么要有"待踢标记"（kick_pending）

多端在线要求：同类端新登录时踢掉旧 IM 会话。但"踢"必须发生在**新会话建立之前**，而新会话是客户端拿到 IM token 后才建立的。所以流程被拆成：
1. 登录时只写一个 Redis 标记 `im:kick_pending:<uid>:<ct>`（P05 第 325 行；带端维度）；
2. 客户端来 `POST /im/user_sig` 时，**先同步版本、再带版本踢、最后签发**（`views.py` 第 128–150 行）；
3. 同时排一个延迟兜底任务（`im_tasks.kick_pending`），处理"App 压根没来拉签名"的情况。

**顺序反了**会把本机刚建的会话一起踢掉，客户端收到 KickOffline 会误报"账号已在其他设备登录"（`views.py` 第 135–147 行注释记录了 2026-09-12 的手测回归与 #783 的撤销边界修复）。

### 6）聊天媒体签名（`im/media_sign.py`，239 行）

聊天图片/语音文件不直接公开：nginx 对 `/media/chat/` 与 `/media/voices/` 做 `auth_request` 子请求，由 Django 验签（`GET /api/v1/im/images/auth` 等，`views.py` 第 509 行起）。`media_sign` 的职责：
- 只对 `SIGN_PATH_PREFIXES` 里的路径签名（第 30 行）；
- 签名带过期时间，`BUCKET_SECONDS=3600` 把过期时间对齐到桶（同一小时内 URL 稳定，便于缓存）；
- `sign_url` 给相对/绝对 URL 追加 `expires` / `signature`；`verify` 用常量时间比较；
- 密钥 `IM_MEDIA_SIGN_SECRET` 必须与 imserver / nginx 侧一致（P02 第 709 行；生产缺失会拒绝启动）。

### 7）IM 域现在有模型了

`im/models.py`（230 行）存两类**媒体元数据**：`ChatImage`（48 行起）与 `ChatVoice`（136 行起），带状态枚举（`TranscodeStatus` 21、`ChatImageStatus` 40、`ChatVoiceStatus` 128）。**消息本体仍在 imserver 的库里**（`chatapp_im`），Django 只存上传的媒体记录与转码状态。旧说法"IM 域没有模型"已过时。

---

## §3 精读清单

### 1. `im/models.py`（230 行）

| 行 | 内容 |
|---|---|
| 21–46 | 三个状态枚举：`TranscodeStatus`、`ChatImageStatus`、`ChatVoiceStatus` |
| 48–126 | `ChatImage`：上传者、文件、尺寸/字节、状态、幂等键等（配合 `config/idempotency.py` 的 `Idempotency-Key`） |
| 136–230 | `ChatVoice`：上传者、文件、时长、转码状态、`pending_token` 等（异步转码队列用） |

### 2. `im/token.py`（73 行）——逐行

| 行 | 在干什么 |
|---|---|
| 15–48 | `mint_im_token(user_id, ttl, session_version=0, client_type="app")`：组装 claim（第 38–45 行），HS256 签名（第 46–48 行） |
| 51–73 | `verify_im_token(token)`：`jwt.decode` 失败/过期返回 None；第 71–72 行校验 `sub == f"u{uid}"` |

### 3. `im/client.py`（598 行）——语义层

| 行 | 内容 | 要抓的点 |
|---|---|---|
| 1–14 | 模块 docstring | ①业务函数永不抛异常 ②这一层只剩语义与文案，传输在 `self_client` ③腾讯分支已删 |
| 22–31 | 文案常量 | 配对灰条、系统通知身份 `system_notice`、封禁/解封/举报/评论通知模板 |
| 34–56 | `_ban_notice_text(level, reason)` | 轻/重封禁两套文案；`reason` 为空用兜底 `"违反社区规范"` |
| 59–108 | `import_account` / `ensure_account` | 都委托 `self_client.ensure_account`；**幂等语义是"已存在就不动它"**（不会覆盖已同步的昵称/头像，第 98–106 行注释） |
| 111–136 | `send_custom_elem(...)` | 灰条/系统通知都走它；`client_msg_id` 是**稳定幂等 id**（imserver 按 `(from_id, client_msg_id)` 去重） |
| 139–166 | `_match_notice_client_msg_id` | 同配对同方向恒定的幂等 id（两个方向天然不同） |
| 169–199 | `send_match_notice_one` | **只发一个方向**；发送前幂等补一次聊天权限（顺序不靠队列） |
| 201–240 | `black_list_add` / `black_list_delete` | 拉黑/解除拉黑（单方向） |
| 242–278 | `kick_user` | 踢在线会话；`block`、`client_type`、`version` 参数决定"只断连接"还是"先单调写版本再断连接" |
| 280–301 | `set_session_version` | 把某端会话版本同步给 imserver（`user_sig` 用；失败返回 False） |
| 303–386 | `pair_add` / `pair_remove` / `pair_list` / `blacklist_list` | 配对增删与关系列举（对账用）；`pair_list`/`blacklist_list` 失败返回 `None` |
| 388–405 | `delete_account` | 注销时删除 IM 侧账号 |
| 407–515 | `send_ban_notice` / `send_ban_lifted` / `send_report_handled` / `send_post_commented` / `send_post_replied` | 全部以 `system_notice` 身份发 |
| 517–560 | `send_text` / `send_text_with_id` | 普通文本（手测/联调用；业务消息走 App/Web 端 IM 客户端） |
| 562–598 | `set_profile_nick` / `set_profile_avatar` | 改资料同步到 imserver（头像字段/接口名以 `self_client` 为准） |

> 读完后你应该能自己回答：**如果 imserver 的内部 API 改了路径，你要改几个文件？**（答：传输在 `im/self_client.py`，语义层与 tasks/services 不用动——这就是抽象层的价值。）

### 4. `im/self_client.py`（579 行）——传输层

| 行 | 在干什么 |
|---|---|
| 1–7 | docstring：对外永不抛异常；标识符仍是 `u<id>`，`system_notice` 映射 `uid=0` |
| 27–44 | `_uid(identifier)`：`u9` → 9；`system_notice` → 0 |
| 47–89 | `_post_json(path, payload)`：序列化 → HMAC 签名 → `requests.post(..., timeout=5)` → `raise_for_status()` → 记 `metrics.im_call`；**任何异常只记日志返回 None** |
| 92–110 | `_post`：`_post_json(...) is not None` |
| 113–141 | `_parse_peer_page(body, field)`：解析关系列举分页（`peers` / `owners`） |
| 143–188 | `ensure_account` / `set_profile_nick` / `set_profile_avatar` |
| 190–343 | `send_custom_elem` / `send_text_with_id` / `send_text` / `send_typing` / `mark_read`（读回 `read_seq`） |
| 345–400 | `black_list_add` / `black_list_delete` / `blacklist_list` |
| 402–477 | `kick_user` / `set_session_version`（内部 API 的路径与 payload 以这里为准） |
| 479–543 | `pair_add` / `pair_remove` / `pair_list` |
| 544–579 | `unblock_user` / `delete_account` / `send_ban_lifted` |

### 5. `im/media_sign.py`（239 行）

| 行 | 在干什么 |
|---|---|
| 30–31 | `SIGN_PATH_PREFIXES = ("/media/chat/", "/media/voices/")`、`BUCKET_SECONDS = 3600` |
| 34–55 | `is_signable_path(path)`：只签这两类路径 |
| 57–94 | `_secret()` / `_ttl()`：从 settings 取密钥与 TTL |
| 96–120 | `expires_at(now)`：过期时间对齐到桶 |
| 122–162 | `path_of(url)` / `signature(path, expires, secret)`：HMAC 计算 |
| 164–205 | `sign_query(path)` / `sign_url(url)`：生成带 `expires` + `signature` 的 URL |
| 207–239 | `verify(path, expires, signature_value, now)`：常量时间比较、过期判断 |

### 6. `im/views.py`（552 行）

**`user_sig`（第 68–159 行）**

| 行 | 在干什么 | 要抓的点 |
|---|---|---|
| 76–77 | POST + `UserSigThrottle`（按用户限流 30/小时） | 重封禁由全局权限类拦，这里不重复检查 |
| 110–118 | 端类型只认**已验证 JWT 的 `ct`**（第 115 行）；`kick_pending_key(user.id, client_type)` | 不看请求头 `X-Client`，避免与鉴权口径漂移 |
| 126–127 | `ensure_account(user.im_user_id, nickname)` | 每次签发都幂等建号一次，失败不阻断签发（下次再试，不记状态） |
| 131–133 | `version = ensure_version(...)`；`set_session_version(...)` 失败 → **503** | fail-closed：不签一个 imserver 没见过的版本 |
| 148–150 | 有 kick 标记且 `kick_user(..., client_type, version)` 成功 → 清标记 | **顺序：版本同步 → 取版本 → 带版本踢 → 签发** |
| 151–159 | 返回 `{backend:"self", token, im_user_id, ws_url, http_url, expire}` | `mint_im_token(user.id, IM_SELF_TOKEN_TTL, version, client_type)` |

**媒体接口（第 162–552 行）**

| 行 | 函数 | 在干什么 |
|---|---|---|
| 174–250 | `upload_image` | 聊天图片上传：`Idempotency-Key`、校验、归一化、配额、状态；返回图片 payload |
| 252–279 | `_image_payload` | 输出带签名 URL 的图片对象 |
| 281–355 | `_queue_chat_voice` / `_voice_payload` | 语音：抢不到转码槽时落临时区、入队 `transcode_chat_voice`，返回 202 + `retry_after` |
| 356–385 | `_replay_voice` | 幂等重放（`Idempotency-Key`） |
| 398–468 | `upload_voice` | 聊天语音上传：校验时长/大小、抢槽或排队 |
| 473–503 | `voice_status` | 轮询语音转码状态（`GET /im/voices/<id>`） |
| 509–552 | `image_auth` | nginx `auth_request` 验签入口：`GET /im/images/auth`（按 `media_sign.verify` 判定） |

### 7. `im/urls.py`（16 行）

`user_sig`、`images`、`voices`、`voices/<int:voice_id>`、`images/auth` + `config/api_urls.py` 第 24 行 `im/` 前缀 → `/api/v1/im/...`。

### 8. 配套文件

| 文件 | 在干什么 |
|---|---|
| `im/serializers.py`（95 行） | 上传入参（`ChatImageUploadSerializer`、`ChatVoiceUploadSerializer`）、`VoiceStatusSerializer`、排队响应 schema |
| `im/throttles.py`（91 行） | `UserSigThrottle`（按用户）、`ChatImageThrottle` / `ChatVoiceThrottle`（按用户）、`VoiceStatusThrottle` |
| `im/reconcile.py`（435 行） | 关系对账（P10 讲） |
| `im/transcode_queue.py`（348 行）、`im/voice.py`（384 行） | 语音暂存/转码队列/ffmpeg 调用（P10 导读） |

---

## §4 动手实验

### 实验 1 · 亲手签发并校验一个 IM token

```powershell
cd D:\pycharmproject\chat_app\chatapp
python manage.py shell
```
```python
from im.token import mint_im_token, verify_im_token
t = mint_im_token(1, 3600, session_version=3, client_type="web")
t[:24]
verify_im_token(t)          # {'sub': 'u1', 'uid': 1, ..., 'sv': 3, 'ct': 'web'}
verify_im_token(t + "x")    # None（签名不对不抛异常）
```
**观察点**：`sv` 是该端版本、`ct` 是端类型；`sub` 固定为 `u{uid}`。

### 实验 2 · 读 IM token 的测试

```powershell
python manage.py test im.tests.ImTokenTests --noinput
```
对照读 `im/tests.py` 第 1107 行起 `ImTokenTests`：签发/校验往返、`sv` 与 `ct`、`sub` 与 `uid` 不一致被拒、过期被拒。

### 实验 3 · 调一次 `/im/user_sig`

```powershell
python manage.py runserver 127.0.0.1:8000
# 另开终端：用 P05 拿到的 access
curl.exe -i -X POST http://127.0.0.1:8000/api/v1/im/user_sig -H "Authorization: Bearer $($login.access)"
```
- **本机没起 imserver 时**：`set_session_version` 失败 → 返回 **503** `{"code":503,"message":"IM 暂不可用,请稍后重试"}`。这是 fail-closed，**不是 bug**——没有 imserver 就不该签出一个无法使用的 token。
- 起好 imserver（按 `docs/standards/dev-commands.md` §5 的本地全栈步骤）后：200 + `{backend:"self", token, im_user_id:"u<你的id>", ws_url, http_url, expire}`。
- 同时检查 Redis 标记（若刚在别处登录过）：`docker exec chatapp-redis redis-cli KEYS "im:kick_pending:*"`。

### 实验 4 · 先同步版本、再踢、后签发

读 `im/tests.py` 里 `UserSigApiTests`（第 330 行起）中关于 `kick_pending` 与 `set_session_version` 的用例：它断言了调用顺序与"版本同步失败返回 503"。也可以手工：
```powershell
docker exec chatapp-redis redis-cli SET "im:kick_pending:<你的id>:app" 1 EX 300
# 再拉一次签名（需要 imserver 在跑）
curl.exe -s -X POST http://127.0.0.1:8000/api/v1/im/user_sig -H "Authorization: Bearer $($login.access)" | Out-Null
docker exec chatapp-redis redis-cli GET "im:kick_pending:<你的id>:app"    # 已被清掉 → 说明"踢"执行成功
```

### 实验 5 · 观察"永不抛异常"的降级

```powershell
python manage.py test im.tests.ClientFacadeTests im.tests.MediaSignTests --noinput
```
读 `im/tests.py` 第 100 行起 `ClientFacadeTests`：每个业务函数都有"网络炸了/内部 API 报错"时返回 `False`/`None` 的断言。**这是本项目测试覆盖率的来源**。

### 实验 6 · 手测工具：以某人身份发消息

```powershell
python manage.py im_send --from u1 --to u8 --text "你好呀"
python manage.py im_send --from u1 --to u8 --notice          # 发配对灰条
python manage.py im_send --from u1 --to u8                    # 报错：--text 和 --notice 必须二选一
```
`im_send` 的实现（`im/management/commands/im_send.py`，71 行）很短，值得读：`add_arguments` + 互斥校验 + `CommandError` + `self.style.SUCCESS`。**注意它需要 imserver 在跑**（`im_send` 内部走 client 层）。

---

## §5 自查题

**Q1. `im/client.py` 的函数为什么统一"返回 False 而不是抛异常"？那谁负责重试？**

**参考答案**：响应路径不能因为第三方抖动而失败，且 client 层不该替业务决定"要不要重试"。所以 client 只把结果翻译成 True/False 并记日志；重试交给 `im/tasks.py`——它用 `_require(ok, what)` 把 False 转成异常，从而触发 Celery 的重试策略（P10）。**分层：self_client 管"发出去"，client 管"语义"，tasks 管"重试"，services 管"什么时候发"。**

**Q2. IM token 里有哪些 claim？为什么鉴权要看 `ct` 而不是请求头？**

**参考答案**：`sub`、`uid`、`iat`、`exp`、`jti`、`sv`、`ct`。`sv`/`ct` 用于按端比对会话版本（同类端互顶、App 与 Web 共存）。鉴权只看令牌里的 `ct`：请求头可缺省、可伪造，漏带 `X-Client` 会把 Web 当成 App，把真 App 顶掉（`im/views.py` 第 113–115 行注释）。

**Q3. `POST /im/user_sig` 为什么必须"同步版本 → 取版本 → 带版本踢 → 签发"？**

**参考答案**：客户端流程是"拿到 token → 建立新 IM 会话"。若先签发再踢，踢可能落在新会话建立之后，把本机刚建的会话一起踢掉；若踢时不带版本，imserver 只断连接不写版本，旧 token 还能重新握手——撤销窗口一直开着（#783）。所以版本必须先落到 imserver、踢时必须带这个版本、最后才签发（`views.py` 第 128–150 行）。版本同步失败直接 503。

**Q4. 建号（`ensure_account`）为什么放在这个接口里，而不是用户注册时？**

**参考答案**：①注册流程（`accounts/views.py` 第 319–320 行）只入队 `import_account` 任务，响应路径不碰外部系统；②把"账号供给"归 IM 域自己保证——不依赖注册任务是否成功，任何时刻第一次拉签名都能幂等补齐；失败不留状态、下次再试。`ensure_account` 的幂等语义是"已存在不动它"，不会覆盖已同步的昵称/头像。

**Q5. 内部 API 的 HMAC 怎么算？为什么 body 必须逐字一致？**

**参考答案**：`timestamp\nPOST\npath\nbody` 做 HMAC-SHA256，密钥 `IM_SELF_INTERNAL_SECRET`，放进 `X-IM-Timestamp` / `X-IM-Signature`。imserver 用收到的原始 body 重新算签名；如果序列化方式不同（空格、键序、ensure_ascii），签名就对不上（`self_client.py` 第 66–71 行）。

**Q6. 聊天媒体 URL 为什么要签名？**

**参考答案**：`/media/chat/` 与 `/media/voices/` 是私聊内容，不能谁拿到路径都能读。nginx 对这两个前缀做 `auth_request` 子请求，由 Django 用 `IM_MEDIA_SIGN_SECRET` 验 `expires`/`signature`；过期时间对齐到小时桶，同一小时内 URL 稳定。密钥与 imserver/nginx 侧必须一致，生产缺失会拒绝启动（P02 第 713–741 行）。

**Q7. 为什么 IM 域现在有 `ChatImage` / `ChatVoice` 模型？**

**参考答案**：消息本体在 imserver 的 `chatapp_im` 库里，但 Django 侧要管理上传的媒体文件（去重、幂等键、状态、转码队列、清理、存储配额），所以存媒体元数据。旧说法"IM 域不存业务数据"已过时。

---

## §6 卡住时查哪里

| 需要 | 去处 |
|---|---|
| IM 相关全部坑（token / 握手 / 踢人 / 消息类型 / 聊天 UI） | [../../pitfalls/im.md](../../pitfalls/im.md)（**本册必读**） |
| 接口契约 | [../../api/im.md](../../api/im.md) |
| imserver 部署与内部 API | [../../ops/imserver.md](../../ops/imserver.md) |
| 本地全栈起法（含 imserver 容器） | [../../standards/dev-commands.md](../../standards/dev-commands.md) §5 |
| 多端会话 | P05、[../../pitfalls/backend.md](../../pitfalls/backend.md)「多端会话」 |

---

## §7 验收

1. 能默画 IM token 的 claim 与 HS256 签发流程，说出 `sv`/`ct` 的作用；
2. 能默画内部 API HMAC 的签名串，说出 body 逐字一致的原因；
3. 实验 1 亲手签发并校验过 token，实验 3 见过"没有 imserver 时 503"或"起好后 200"；
4. 能用自己的话解释"为什么 client 永不抛异常，而 tasks 必须抛异常"；
5. 能说出 `user_sig` 的四步顺序与 fail-closed 点；
6. 笔记 `docs/learning/backend-notes/P09-IM抽象层.md`，勾掉总纲 P09。
