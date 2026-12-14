# IM 会话撤销契约（S2 整改设计）

> **上游**：`docs/reports/2026-12-10-code-security-architecture-review.md` §S2（P1）
> **涉及栈**：`imserver`（先）+ `backend`（后），两条栈各一单，合计两单
> **状态**：**已实现**（imserver 侧 PR #701、backend 侧 PR #723，2026-12-11）。本文保留契约原文 + 实现期的一处修正（§3.4）+ 漏网入口的补齐（§3.5，issue #783）。

## 1. 现状（代码确认，2026-12-11 复核）

| 事实 | 位置 |
|---|---|
| 下线接口推进 Django 侧会话版本并入队踢人 | `chatapp/accounts/views.py::device_logout` / `::logout_all` |
| 两个踢人任务只调 `/internal/kick`，**不写** IM 库的 `session_version` | `chatapp/im/tasks.py::kick_device` / `::kick_all_devices` |
| `/internal/kick` 只驱逐连接，不碰版本 | `imserver/src/net/http_api.cpp:697` |
| WS 握手与 `/im/api/*` 都用 `im_device_session.session_version` 比对令牌的 `sv` | `imserver/src/auth/token.cpp::session_version_matches` |
| IM 签发时端类型取自**请求头** `X-Client`，而 Django 鉴权以令牌 `ct` 为准 | `chatapp/im/views.py`（`user_sig`） |
| 版本 upsert 是无条件覆盖，晚到的旧写会把版本**推回去** | `imserver/src/store/user_repo.cpp:256` |

**后果**：单端 / 全端下线只断了当前连接。旧 IM 令牌在连接被踢之后仍能通过 HTTP 历史与 WS 重新握手 —— 直到下一次登录触发 `sync_session_version` 才失效。这是一个「下线后旧设备还能读到历史」的窗口，长度取决于用户下次登录时间，理论上可以永不关闭。

## 2. 契约（`imserver` 栈）

### 2.1 版本写入必须单调

`set_session_version` 的 upsert 改成只在**新值更大**时生效：

```sql
INSERT INTO im_device_session (user_id,client_type,session_version) VALUES (?,?,?)
ON DUPLICATE KEY UPDATE session_version = IF(VALUES(session_version) > session_version,
                                             VALUES(session_version), session_version)
```

理由：并发与重试都会产生晚到的旧写（Celery 重试、两台设备同时下线）。版本一旦回退，旧令牌重新可用 —— 这是比「没撤销」更糟的状态，因为它静默。

### 2.2 `/internal/kick` 增加可选 `version`

请求体新增两个可选字段（缺省时行为与现在**完全一致**，保证滚动升级无破坏）：

| 字段 | 类型 | 语义 |
|---|---|---|
| `version` | int | 撤销边界。给了就先按 2.1 单调写入该版本，再驱逐 |
| `client_type` | string | 已有字段。`version` 存在时，驱逐范围 = 该端的全部在线连接 |

驱逐顺序固定为「先写版本、后断连接」：反过来的话，连接断开的那一瞬间旧令牌还能重新握手成功。

`version` 缺省 ⇒ 保持旧语义（`block=true` 走封禁、`client_type=None` 踢全部端）；封禁与注销**不需要**带版本，它们已经有各自的拒绝路径。

### 2.3 零版本过渡（`sv=0`）

`session_version_matches` 对 `sv=0` 直接放行，是为 2026-10-28 之前签发的旧令牌留的过渡。本次不动，但**下线撤销不得依赖它**：撤销后的令牌 `sv` 非 0，走严格比对即被拒。收紧 `sv=0` 单独排期（报告「架构复杂度」表最后一行）。

## 3. 契约（`backend` 栈）

1. **签发端类型取自令牌，不取请求头**：`im/views.py` 的 `user_sig` 改用已验证 JWT 的 `ct` claim。请求头 `X-Client` 只在**登录签发**时判端（`accounts` 的既有口径），IM 令牌这条路径不再二次判断 —— 一处判端，避免两边口径漂移。
2. **下线任务带版本**：`kick_device` / `kick_all_devices` 入队时由任务体自己查 `device_session.version_of(user.id, client_type)`（任务体内查库，符合 `im/tasks.py` 的既有约定），把 `version` 一起传给 `im_client.kick_user(..., version=...)`。
3. `im_client.kick_user` / `self_client.kick_user` 增加可选 `version` 参数，序列化进请求体。
4. **全端下线按端各踢一次、各带该端自己的版本**（2026-12-11 实现期修正常见的一处误判）：`DeviceSession.version` 是**按端独立递增**的，两端通常不相等；若用「`client_type=None` + 单个 `version`」，imserver 会把同一个值写给两端，被写高的那一端下次登录签出对不上的 `sv`，自己被 `40101` 挡住。所以 `kick_all_devices` 循环两端、各自 `version_of(...)` 后各发一条。`client_type=None` 仍然保留给封禁与注销（它们不带 `version`）。

### 3.5 登录链路的两处踢旧会话也带版本（2026-12-14 补齐，issue #783）

PR #723 只把版本接进了 `kick_device` / `kick_all_devices`，**登录链路上那两处漏了**，结果是「同类端旧连接被踢断后，旧 IM 令牌还能重新握手」，撤销窗口一直开着。补齐后**带 `version` 的入口共四条**，口径统一：

| 入口 | 位置 | 版本来源 | 时点 |
|---|---|---|---|
| 单端下线 | `im/tasks.py::kick_device` | 任务体查 `device_session.version_of(...)` | 调用方已 +1 之后 |
| 全端下线 | `im/tasks.py::kick_all_devices` | 同上，两端各查一次（§3.4） | 同上 |
| 登录踢旧会话 | `im/views.py::user_sig` | 复用**本次刚同步给 imserver** 的那一版（`ensure_version` 的返回值） | `set_session_version` 之后、签发签名之前 |
| 登录兜底 | `im/tasks.py::kick_pending` | 任务体查 `device_session.version_of(...)`（**不塞进任务参数**） | 登录已 +1 之后（延迟 20 秒） |

- `user_sig` 的**固定顺序**：`set_session_version` → 取该端当前版本 → `kick_user(..., version=...)` → 签发签名。反过来（先踢后同步版本）或踢时不带版本，imserver 收到的仍是旧版本，等于没撤销。
- `kick_pending` 的版本必须**在任务体里查库**取（任务参数是 id，任务体查库是 `im/tasks.py` 的既有纪律）；该端没有会话行时版本是 `None`，退化成只断连接、不发明新值。
- **封禁 / 注销仍然不带版本**：`ban_notice`（`block=True`）与 `delete_account` 走 `client_type=None` + 无版本的旧语义，它们只断连接、各有自己的拒绝路径；用例 `test_ban_notice_heavy_kick_carries_no_version` / `test_kick_carries_no_version` 钉住这一点。

## 4. 验收口径

全部用合成账号在本地隔离栈验，不碰生产：

| 场景 | 断言 |
|---|---|
| 单端下线 | 下线后该端旧 IM 令牌：① WS 握手 40101；② `GET /im/api/conversations` 40101。另一端 WS 与历史**照常** |
| 全端下线 | 两端旧令牌都 40101；两端连接都被关闭 |
| 乱序同步 | 版本 5 之后再投递一个 version=3 的 kick：DB 里仍是 5，且不误伤当前连接 |
| 下线与新登录并发 | 新登录版本 N+2 落地后，A 单端下线的 version=N+1 不把版本推回，新设备仍在线 |
| 连接驱逐的版本边界 | 撤销导致断开后，用旧令牌立刻重连必须 40101（验证「先写版本、后断连接」的顺序） |
| 登录踢旧会话（§3.5） | `user_sig` 交给 `kick_user` 的 `version` 等于该端当前版本，且这次调用**早于**签发签名（用例用同一个列表记调用顺序） |
| 登录兜底踢（§3.5） | `kick_pending` 收到的 `version` 等于库里该端版本（把版本写到 N 就收到 N），且不是从任务参数传来的 |

现有设备接口用例只断言「任务被调用」（`chatapp/accounts/test_devices.py`）；本次必须补一条跨服务用例（`imserver/tests/integration/test_multi_device.py` 已有骨架），把 IM 侧真实鉴权纳入断言。

## 5. 拆单与部署顺序

1. **`imserver` 单**（先合先发）：2.1 单调 upsert + 2.2 `/internal/kick` 可选 `version` + 集成用例。旧调用方不带 `version` ⇒ 行为不变，可独立上线。
2. **`backend` 单**（后合）：3.1 取令牌 `ct`、3.2 任务带版本、3.3 客户端参数。
3. **部署**：imserver 镜像先上线，backend 随后；回退只回退 backend 一家即可（新字段对旧 imserver 是未知键，按现有 `body.value` 取法会被忽略，不会 422 —— 这一条要在 imserver 单里用用例钉住）。

## 6. 不做什么

- 不改 JWT 与 IM 令牌的格式、不加新 claim（`ct` / `sv` 已有）。
- 不做「撤销列表」这类新存储：`im_device_session.session_version` 就是唯一事实来源。
- 不顺手改 `POST /auth/logout`（普通退出，属报告 §S10，另一单）。
