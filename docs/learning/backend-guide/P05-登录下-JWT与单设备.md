---
状态: 生效中
复核: 每批读完一批后
---

# P05 · 登录（下）：校验、JWT、多端会话（约 1800 行）

> 上一批：[P04 登录（上）发验证码](P04-登录上-发验证码.md) · 下一批：[P06 资料（上）模型与在线状态](P06-资料上-模型与在线状态.md)
> 预计 2–2.5 小时 · 本批是全项目**最有设计含量**的一段：一套"按端版本号"机制同时实现了**同类端互顶**（1 App + 1 Web 可同时在线）与令牌作废

---

## §1 本批目标

1. 画出 `POST /api/v1/auth/sms/verify` 的完整链路，说清"新用户"与"老用户"两条分支；
2. 说出 JWT 里有哪些 claim，`user_id` 为什么是**字符串**，`ct` 和 `session_version` 各管什么；
3. 用自己的话解释**多端会话**是怎么实现的（`DeviceSession` 按端版本号）；
4. 说明 `transaction.on_commit(..., robust=True)` 到底在保证什么；
5. 解释"幂等重放窗口"解决了什么真实问题；
6. 说清 refresh 轮换、Web HttpOnly Cookie、注销/退出所有设备/踢单端各自改了什么。

---

## §2 读前必建概念

### 1）JWT 是什么（够用版）

三段 base64url 用 `.` 拼接：`header.payload.signature`。
- header：算法（本项目 HS256）
- **payload（claims）**：`token_type`、`exp`、`iat`、`jti`、`user_id`（字符串）、以及本项目自己加的 `session_version` 与 `ct`
- signature：用 `SECRET_KEY` 对前两段签名 → 服务端不查库也能确认"这令牌是我签的、没被改过"

**payload 是明文可读的**（只是被 base64 编码），所以绝不能往里放敏感信息。

### 2）按端版本号（世代号）机制

不要试图"记住哪台设备在线"，而是：
- 每个账号在每类端（`app` / `web`）各有一行 `DeviceSession`（`accounts/models.py` 第 192 行起），带一个整数 `version`；
- **每次在某端登录，就把该端 version +1**（`device_session.login`），并把当前值 + 端类型写进签发的令牌（claim 名 `session_version` / `ct`）；
- 鉴权时按**令牌里的 `ct`** 找该端的当前版本，比对"令牌里的版本"与"该端当前版本"，不一致 → 401 + `40101`（`authentication.py` 第 70–74 行）。

效果：
- **同类端互顶**：第二台 App 登录使第一台 App 的令牌作废；Web 不受影响；
- **一个 App + 一个网页同时在线**（批次 K）；
- 这也是**不需要给每个 access 建黑名单就能让 access 失效**的办法（access 本来无状态、无法撤销）；
- `User.session_version` 列已**弃用**，只作迁移桥接保留（第 141–144 行注释），新代码不写它。

### 3）判端只看令牌，不看请求头

- **签发时**：请求头 `X-Client`（缺省 `app`）决定写哪一端（`device_session.client_type_of`，第 47 行）；
- **鉴权/刷新时**：一律看令牌里的 `ct`（`client_type_of_token`，第 341 行）。否则 Web 某处漏带 `X-Client` 就会被当成 App，把真 App 顶掉。

### 4）`transaction.on_commit(fn, robust=True)`

- `on_commit`：把 `fn` 排到"当前数据库事务**成功提交**之后"执行。为什么要这样？如果先入队再把数据库操作回滚了，worker 就会处理一个**不存在的用户/订单**。
- `robust=True`（Django 4.2+）：回调抛异常时**记录日志但不向上传播**。这里的作用是——登录已经提交成功了，broker 抖动不该把这次成功登录变成 500。

### 5）幂等重放窗口

客户端可能因为网络问题没收到响应而重试同一个验证码。若严格"一次消费即失效"，用户会以为码错了。所以：校验成功时**不删码**，而是把 `c=1` 标记 + 把 TTL 缩短到 `SMS_REPLAY_TTL=60`，于是**同一码在 60 秒内可以再换一次令牌**。这就是 P04 那段 Lua 第 56–57 行的用意。

### 6）Web 的 refresh 走 HttpOnly Cookie

带 `X-Client: web` 的登录/刷新，响应体**不含 `refresh`**，而是 `Set-Cookie` 下发 HttpOnly Cookie（`accounts/cookies.py`）；App 仍从响应体拿 refresh。多标签页并发刷新时，后到者用旧 refresh 落在 `REFRESH_REUSE_GRACE`（默认 60 秒）宽限缓存里，拿到同一对新令牌而不是被判失效。

---

## §3 精读清单

### 1. `accounts/models.py`（444 行）——自定义用户模型与会话表

| 行 | 在干什么 |
|---|---|
| 42–108 | 自定义 `UserManager`：`create_user` 用 `set_unusable_password()`（**短信登录的账号没有可用密码**，这是安全上正确的做法）；`create_superuser` 才用真密码（运营台管理员） |
| 111 | `SESSION_VERSION_DEFAULT = 1` |
| 114–186 | `class User(AbstractUser)`：`username = None`（第 139 行）、`phone` 唯一（第 140 行）、`session_version` 已弃用（第 143 行）、`totp_secret`（第 146 行） |
| 148–149 | `USERNAME_FIELD = "phone"`、`REQUIRED_FIELDS = []`——告诉 Django"登录标识是手机号" |
| 153–169 | `im_user_id` 属性：`f"u{self.id}"`。**跨栈约定：全项目只在这里拼 IM 账号**，别处一律用这个属性（P09/P10 会反复出现） |
| 189–243 | `DeviceSession`：`user` / `client_type` / `version` / `created_at` / `last_active_at` / `logged_out_at`（第 227–235 行）；`UniqueConstraint(fields=["user","client_type"])`（第 240–243 行）就是"同类互顶"的全部数据基础。**下线是打标记不是删行**——行留着版本号才能单调递增 |
| 263–345 | `PhoneAllowlist`（准入名单 + `pin_hash`，P04 已见） |
| 378–444 | `PhoneAllowlistEvent`（名单操作流水） |

### 2. `accounts/tokens.py`（115 行）——往令牌里加 claim

| 行 | 在干什么 |
|---|---|
| 28–69 | `SessionAccessToken.for_user(user, client_type)`：先让父类签发标准令牌（第 66 行），再写 `token["session_version"] = current_version(user, client_type)` 与 `token["ct"] = client_type`（第 67–68 行） |
| 72–115 | `SessionRefreshToken`：**第 92 行 `access_token_class = SessionAccessToken`** 是关键——刷新时签出的新 access 也会带上这两个 claim；第 112–114 行同样注入 |

> 读法提示：这里用的是"继承 + 覆写类方法"而不是"签完再改字典"，因为 `for_user` 是 simplejwt 的扩展点。

### 3. `accounts/authentication.py`（76 行）——鉴权侧

| 行 | 在干什么 |
|---|---|
| 35–76 | 继承 `JWTAuthentication`，只覆写 `get_user`（第 52 行） |
| 70 | `user = super().get_user(validated_token)` —— 签名与有效期校验仍走 DRF 原实现 |
| 72–74 | 按令牌的 `ct` 找端（老令牌没有 `ct` 按 `app` 兜底），`legacy_token_version(token) != current_version(user, client_type)` → `raise SingleDeviceSessionConflict()` → 401 + `40101` |
| 75 | `touch(user.id)`——**认证通过即刷新"最后活跃"**（P06 的在线状态钩子）；注释说明它内部静默兜底 |

> 这个类是 settings 第 468 行的 `DEFAULT_AUTHENTICATION_CLASSES`，所以**每个需要鉴权的接口都会走这里**——这是全项目最"高频执行"的自研代码之一。

### 4. `accounts/views.py` 第 226–347 行 —— `sms_verify`

| 行 | 在干什么 | 失败出口 |
|---|---|---|
| 233–235 | `@api_view(["POST"])` + 公开 + `SmsVerifyThrottle`（IP 维度） | 超限 → 429 |
| 267–268 | `SmsVerifySerializer`：手机号 + 6 位码 | 格式错 → 400 |
| 272–278 | `ensure_phone_allowed` + `services.check_code(phone, code)`；拒绝时 `metrics.LOGINS` 记 rejected | 40301 名单 / 40001 过期 / 40002 错误 / 42902 锁定 / 40006 无 PIN |
| 280–285 | `User.objects.get_or_create(phone=phone)`；并发建号撞唯一约束时回查一次 | 首次登录自动建号 → `created=True` |
| 289–291 | 运营账号（staff/superuser）默认禁止走短信登录 | 403 "运营账号请使用运营后台登录" |
| 297–298 | `client_type = device_session.client_type_of(request)`；`device_session.login(user, client_type)` —— **只递增本端版本**并清 `logged_out_at` | — |
| 300–332 | `_after_commit`：**新用户** → `im_tasks.import_account.delay(user.id)`；**老用户** → 写"待踢"标记 + `kick_pending.apply_async(countdown=...)` 兜底；随后 `sync_session_version.delay(user.id)` | 见下方"两条分支" |
| 332 | `transaction.on_commit(_after_commit, robust=True)` | 回调异常不拖垮登录 |
| 334–346 | `SessionRefreshToken.for_user(user, client_type)` → 响应 `{access, is_new_user, user_id}`；`wants_cookie(request)` 时只发 Cookie、不发 refresh | — |

**两条分支为什么要分开**（第 318–330 行注释是原始设计说明）：
- 新用户：自建 imserver 侧还没有这个 IM 账号 → 需要 `import_account` 建号；
- 老用户：旧设备可能还挂着 IM 会话 → 需要踢掉。而"踢"必须**早于新会话建立**，所以流程是：本次登录**只打一个标记** `kick_pending_key(user.id, client_type)`，等新设备去 `POST /im/user_sig` 拉签名时先同步踢；同时排一个延迟任务兜底"App 压根不来拉签名"的情况。标记带端维度——否则 Web 登录会把 App 的在线 IM 会话也踢掉。（细节在 P09/P10 与 `docs/pitfalls/im.md`。）

### 5. `accounts/views.py` 第 350–534 行 —— 刷新令牌

| 行 | 在干什么 |
|---|---|
| 350–365 | `_grace_key(jti)` → `auth:refresh_grace:<jti>`（多标签页并发刷新的宽限缓存键） |
| 368–391 | `_body_refresh(request)`：从请求体取 refresh；空 JSON 体不报 400（Web 走 Cookie） |
| 394–425 | `_reuse_within_grace(raw)`：旧 refresh 已被拉黑但在宽限期内 → 取回轮换时缓存的新 refresh；同时校验该端版本 |
| 433–534 | `SessionTokenRefreshView(TokenRefreshView)`：`post` 在 452–506 行 |
| 471–478 | 令牌来源：请求体或 Cookie；`same_origin` 校验（Cookie 会自动带，必须确认来自本站）；没有令牌 → `AuthenticationFailed` |
| 480–487 | 构造 `SessionRefreshToken(raw)`；若报 blacklist 错误则尝试宽限复用，否则 `AuthenticationFailed("登录状态已失效,请重新登录")` |
| 489–496 | 查用户，按令牌里的 `ct` 比对**该端**版本 → 不一致 `SingleDeviceSessionConflict`（40101） |
| 498–506 | 交给 `TokenRefreshSerializer`（轮换 + 旧 refresh 拉黑，settings 第 650–651 行）；成功后 `device_session.touch` 刷新该端活跃时间，并把新 refresh 写进宽限缓存 |
| 508–534 | `_respond`：Web 只回 `{access}` + `Set-Cookie`；App 回 `{access, refresh}` |

> **为什么不能只靠 settings 的 `BLACKLIST_AFTER_ROTATION`？** 因为那只能作废"被轮换过的那一个" refresh；顶号场景下旧设备的 refresh 根本没被轮换过，必须靠版本号判死。

### 6. `accounts/views.py` 第 537–778 行 —— 注销与登录设备

| 行 | 函数 | 在干什么 |
|---|---|---|
| 537–565 | `_refresh_claims` | 尽力解析 refresh（验签 + 过期 + 类型），供普通退出撤销整条会话；用 `token_backend.decode` 而不是 `SessionRefreshToken`，以便认出宽限期里已拉黑的旧 refresh |
| 568–590 | `_revoke_client_session` | **单端撤销的唯一路径**：`device_session.logout`（版本 +1、打 `logged_out_at`）+ `im_tasks.kick_device.delay` |
| 596–644 | `logout` | 从请求体/Cookie 取 refresh → 解析出 `(user_id, ct)` 则走上面那条路径并拉黑 refresh → 204 + 清 Cookie；解析不出只清 Cookie；幂等；`same_origin` 校验 |
| 647–681 | `logout_all` | 已认证；`device_session.logout_all`（两端各 +1 并打标记）+ `im_tasks.kick_all_devices.delay` → 204 + 清 Cookie |
| 696–737 | `devices` | 只列**当前在用**的端（`logged_out_at IS NULL`，最多两行）；`current` 只看请求头 `X-Client`；`last_active_at` 来自该端最近登录/刷新 |
| 740–778 | `device_logout` | `DELETE /devices/<client_type>`：端类型非法 → 40004；否则与 `logout` 共用 `_revoke_client_session`；幂等 204 |

### 7. `accounts/device_session.py`（357 行）与 `accounts/cookies.py`（153 行）

| 位置 | 在干什么 |
|---|---|
| `device_session.py` 35–44 | 常量：`CLIENT_APP="app"`、`CLIENT_WEB="web"`、`CLIENT_TYPES`、`MIN_SESSION_VERSION` |
| `device_session.py` 47–67 | `client_type_of(request)`：只读请求头 `X-Client`，缺省/未知一律 `app`（签发时用） |
| `device_session.py` 69–120 | `bump` / `login`：原子递增该端版本；`login` 顺带清 `logged_out_at`、刷新活跃时间 |
| `device_session.py` 122–170 | `logout` / `logout_all`：打 `logged_out_at` 并递增版本（不是删行） |
| `device_session.py` 172–192 | `touch`：刷新 `last_active_at`（只用于设备列表展示） |
| `device_session.py` 194–215 | `sessions_of(user)`：只取 `logged_out_at IS NULL` 的端 |
| `device_session.py` 236–320 | `version_of` / `current_version` / `ensure_version`：读/建该端版本（没有行时回落历史列） |
| `device_session.py` 322–357 | `legacy_token_version(claims)` / `client_type_of_token(claims)`：老令牌兼容（缺 `ct` 按 `app`、缺版本按默认值） |
| `cookies.py` 34–51 | `wants_cookie(request)`：是否 `X-Client: web` |
| `cookies.py` 53–81 | `same_origin(request)`：Cookie 场景防跨站 |
| `cookies.py` 108–153 | `set_refresh_cookie` / `clear_refresh_cookie`：HttpOnly、Path `/api/v1/auth/`、Secure 跟随 HTTPS 配置 |

### 8. 回看 settings 第 647–660 行

`SIMPLE_JWT`：access 30 分钟、refresh 30 天、`ROTATE_REFRESH_TOKENS=True`、`BLACKLIST_AFTER_ROTATION=True`；`REFRESH_COOKIE_NAME` / `REFRESH_COOKIE_PATH` / `REFRESH_REUSE_GRACE=60`。

---

## §4 动手实验

### 实验 1 · 完整登录一次，并解析 JWT

```powershell
cd D:\pycharmproject\chat_app\chatapp
python manage.py runserver 127.0.0.1:8000        # 终端 A

# 终端 B：先拿码（若 60 秒内已发过，会 42901，等一会儿或换个号码）
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/auth/sms/send `
  -ContentType 'application/json' -Body (@{ phone = "13900000001" } | ConvertTo-Json)

$login = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/auth/sms/verify `
  -ContentType 'application/json' -Body (@{ phone = "13900000001"; code = "123456" } | ConvertTo-Json)
$login | Format-List
$login.access | Set-Clipboard      # 方便粘贴
```
预期：`is_new_user: True`、`user_id: <数字>`、`access`/`refresh` 两段长字符串。若该号码已有 PIN，`code` 要填 PIN（见 P04）。

解析 payload 看 claim：
```powershell
$t = (Get-Clipboard).Trim()
$p = $t.Split('.')[1]; while ($p.Length % 4) { $p += '=' }
[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($p.Replace('-','+').Replace('_','/')))
```
**观察点**：`"user_id":"1"` —— **是带引号的字符串**；`"session_version":2`（登录时已 +1）；`"ct":"app"`。这是全项目契约（`CLAUDE.md` 核心契约、`docs/api/conventions.md`）：JWT 的 `user_id` claim 是字符串，而 `GET /users/me` 响应里的 `id` 是 profile 表主键、`user_id` 才是账号 ID（P07 会看到两者不同）。

### 实验 2 · 同类端互顶（用"重放窗口"制造第二次登录，不用等 60 秒）

```powershell
$old = $login.access
# 60 秒内用同一个码再登录一次（同端 app）—— 走 Lua 的重放分支，同样会登录成功并让 app 端 version += 1
$login2 = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/auth/sms/verify `
  -ContentType 'application/json' -Body (@{ phone = "13900000001"; code = "123456" } | ConvertTo-Json)

# 用旧 access 打受保护接口
try { Invoke-RestMethod -Uri http://127.0.0.1:8000/api/v1/users/me -Headers @{ Authorization = "Bearer $old" } }
catch { $_.Exception.Response.StatusCode.value__; $_.ErrorDetails.Message }
```
预期：**401** + `{"code":40101,"message":"账号已在其他设备登录,请重新登录",...}`。

**刷新接口也一样**（用 `$login.refresh` 去打 `POST /api/v1/auth/token/refresh`）→ 同样 40101。

**再做多端实验**：带 `X-Client: web` 登录一次，得到 `$web`（Web 响应体没有 `refresh`，只有 `access` + Cookie）：
```powershell
$web = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/auth/sms/verify `
  -ContentType 'application/json' -Headers @{'X-Client'='web'} `
  -Body (@{ phone = "13900000001"; code = "123456" } | ConvertTo-Json)
Invoke-RestMethod -Uri http://127.0.0.1:8000/api/v1/users/me -Headers @{ Authorization = "Bearer $($login2.access)" }
Invoke-RestMethod -Uri http://127.0.0.1:8000/api/v1/users/me -Headers @{ Authorization = "Bearer $($web.access)" }
```
预期：两个请求都 200 —— **一个 App + 一个 Web 同时在线**；再登录一次 Web 才会把上一个 Web 顶掉。

### 实验 3 · 幂等重放（实验 2 已顺带验证了它）

用同一个 code 连续两次 `verify` 都能成功 → 这就是 `SMS_REPLAY_TTL=60` 的效果。**顺带观察 Redis**：
```powershell
docker exec chatapp-redis redis-cli TTL sms:code:13900000001   # 成功校验后被缩到 ≤60
docker exec chatapp-redis redis-cli HGET sms:code:13900000001 c # =1 表示已消费
```

### 实验 4 · 直接读"顶号 / 刷新 / Cookie / 注销"的测试

```powershell
python manage.py test accounts.tests.SingleDeviceSessionTests accounts.tests.TokenRefreshTests accounts.tests.WebCookieAuthTests --noinput
```
再读 `accounts/test_logout_revocation.py`、`accounts/test_devices.py`、`accounts/test_device_session.py`。注意它怎么构造"第二台设备"（直接调接口而不是伪造令牌）——这是本项目测试的典型风格：**从 HTTP 边界进，不 mock 自己人**。

### 实验 5 · 观察"认证通过即刷新在线状态"

```powershell
# 用有效 access 连续打两次 /users/me，然后看 Redis 里的 presence key
docker exec chatapp-redis redis-cli KEYS "presence*"
```
（具体 key 形态在 P06 讲；这里只要确认"**一次受保护请求会留下在线痕迹**"这件事由 `authentication.py` 第 75 行触发。）

---

## §5 自查题

**Q1. JWT 的 `user_id` 为什么是字符串？**

**参考答案**：JWT 规范（RFC 7519）要求 claim 值是可序列化类型，simplejwt 把 `user_id` 按字符串写入（因为它由 `get_user_id` 返回 `str(user.pk)`）。项目把这个事实固化为契约：客户端解析时不要假设它是数字。实测 payload 里是 `"user_id":"1"`。

**Q2. 多端会话为什么不用"把旧令牌加黑名单"？**

**参考答案**：access 令牌是无状态设计的，若为每个 access 都维护黑名单，等于每次鉴权都要查一次黑名单表（还要清理），代价高且易漏。按端版本号方案只需比对一个整数，天然覆盖**所有**由旧版本签发的 access 与 refresh，包括还没到期的；同时按端独立，能表达"同类端互顶、App 与 Web 共存"。

**Q3. 登录流程里，该端 `version += 1` 为什么必须在签发令牌之前？**

**参考答案**：令牌里的 `session_version` 是签发时通过 `current_version(user, client_type)` 读出来的（`tokens.py` 第 67、113 行）。先自增再签发，新令牌才带最新版本、才是"有效的那一个"；顺序反了就会一登录就被自己判死。

**Q4. `transaction.on_commit(..., robust=True)` 的两个关键词各解决什么问题？**

**参考答案**：`on_commit` 保证"数据库提交成功之后"才执行副作用，避免 worker 处理不存在的数据；`robust=True` 保证回调里的异常（如 broker 抖动）只记日志、不向上传播，不会把一次已经成功的登录变成 500。

**Q5. 老用户登录时为什么不直接调 IM 接口踢掉旧会话？**

**参考答案**：两个原因写在 `views.py` 第 322–330 行：①响应路径禁止任何第三方网络调用（延迟 + 失败会拖慢/污染登录）；②"踢"必须**早于新会话建立**，而新会话是在客户端随后拉 `user_sig` 时才建立的，所以要先打 `kick_pending` 标记，让 `/im/user_sig` 在签发前同步踢；延迟任务只作为"App 不来拉签名"的兜底。标记带端维度，避免踢错端。

**Q6. 为什么刷新接口也要自己校验版本（settings 里不是已经配了轮换 + 拉黑）？**

**参考答案**：`BLACKLIST_AFTER_ROTATION` 只能作废"被这次刷新替换掉的那个 refresh"；顶号场景下旧设备的 refresh 从未被轮换，黑名单里不会有它。只有版本号能判死它（`views.py` 第 489–496 行）。另外还要处理多标签页并发刷新的宽限缓存（第 480–487 行）。

**Q7. 鉴权时为什么不能看请求头 `X-Client`？**

**参考答案**：请求头可缺省、可伪造，会让端判定漂移——例如 Web 某处漏带 `X-Client` 就会被当成 App，把真 App 顶掉。所以签发时看头决定写哪一端，之后鉴权/刷新一律按令牌里的 `ct` 回查（`authentication.py` 第 72 行、`tokens.py` 第 68 行）。

**Q8. 为什么退出登录/踢单端要"版本 +1 并打 `logged_out_at`"，而不是删掉会话行？**

**参考答案**：删行会让该端版本回落到默认值，上线前的旧令牌可能重新"对上版本"变有效；版本单调递增 + 打标记既能让旧令牌继续失效，又能让该端从设备列表消失（列表只列 `logged_out_at IS NULL`）。重新登录时清标记，该端重新出现（`device_session.py` 与 `models.py` 第 207–210 行）。

---

## §6 卡住时查哪里

| 需要 | 去处 |
|---|---|
| 鉴权与令牌的对外契约 | [../../api/conventions.md](../../api/conventions.md) §鉴权、[../../api/auth.md](../../api/auth.md) |
| 错误码 40101 的语义 | [../../api/errors.md](../../api/errors.md) |
| 多端会话与 IM 踢人 | [../../pitfalls/im.md](../../pitfalls/im.md)、[../../pitfalls/backend.md](../../pitfalls/backend.md)「多端会话」 |
| simplejwt 扩展点 | simplejwt 官方文档（`Token.for_user`、`access_token_class`） |

---

## §7 验收

1. 能默画 `sms_verify` 链路，并说出新用户/老用户两条分支的差别；
2. 实验 1–3 亲手跑过：解出过 payload（含 `session_version` 与 `ct`）、亲眼见过 40101、观察到 App/Web 可同时在线；
3. 能用一句话解释"按端版本号 = 不需要黑名单的令牌作废机制"；
4. 能说清 refresh 轮换 + 宽限缓存 + HttpOnly Cookie 各自解决什么问题；
5. 笔记 `docs/learning/backend-notes/P05-JWT与多端会话.md`，勾掉总纲 P05。
