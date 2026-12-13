# S10/S11 会话生命周期与草稿隔离（设计）

> **上游**：`docs/reports/2026-12-10-code-security-architecture-review.md` §S10、§S11（均 P2）
> **栈**：S10 = `backend`；S11 = `app` + `web`（两条栈两张单，**同一次口径，分别验收**）
> **状态**：§A 已实现（`backend`，2026-12-13）；§B 分 `app` / `web` 两张单，另行验收。

## §A S10 普通退出与令牌轮换（`backend`）

> **实现落点**：`accounts/views.py::logout` 解析 refresh 的 `(user_id, ct)` 后调用
> `_revoke_client_session`（与 `device_logout` 同一条路径）；用例
> `accounts/test_logout_revocation.py` 按 A.3 的五条场景各钉一条（含「宽限里派生的
> refresh 带旧 `sv` ⇒ 40101」这条核心断言）。

### A.1 现状（2026-12-11 代码确认，整改前）

| 事实 | 位置 |
|---|---|
| `POST /auth/logout` 只把请求里那条 refresh 拉黑 + 清 Cookie，**不推进会话版本、不撤 IM** | `accounts/views.py::logout` |
| 单端下线（`DELETE /devices/{ct}`）才会推进版本 + 入队踢人 | `accounts/views.py::device_logout` |
| 轮换有 `REFRESH_REUSE_GRACE` 宽限缓存：旧 refresh 进黑名单、新 refresh 缓存供并发标签页复用 | `accounts/views.py::SessionTokenRefreshView` |

后果：普通退出之后，**同一会话里并发派生出来的凭证**（另一个标签页刚好在刷新的宽限窗口里拿到的新 refresh）不在本次退出的黑名单内 —— 它能不能用，取决于该端的会话版本有没有被推进，而普通退出恰好没推进。

### A.2 契约

1. 从请求里那条 refresh（或请求体 / Cookie 任一来处）**尽力解析**出 `(user_id, ct)`；解析得出来就走完整撤销，解析不出来（过期 / 伪造 / 缺失）保持现状 204。
2. 撤销动作与单端下线**共用一条路径**：推进该端会话版本 → 入队 IM 撤销（带新版本，见 S2 契约）→ 拉黑本次 refresh。**不要新写第三套**。
3. `AllowAny` 与幂等语义不变：没令牌、已过期、已拉黑都 204。
4. 宽限缓存不必单独清理 —— 版本推进后，宽限里返回的任何令牌都带旧 `sv`，下一次请求即被拒。这一点要**在用例里钉住**（否则将来有人「优化」掉版本校验，退出就又不彻底了）。

### A.3 验收

| 场景 | 判据 |
|---|---|
| 单标签页退出 | 退出后旧 access 与旧 refresh 都失效（401 / 刷新被拒），IM 该端被撤（mock 断言带 `version`） |
| 并发刷新 + 退出 | 先并发刷新两次拿到宽限令牌，再退出：宽限里派生的 refresh **也不能**再用 |
| 另一端不受影响 | 退出 `app` 端，`web` 端仍可刷新、仍在 IM 在线 |
| 幂等 | 无令牌 / 已拉黑 / 已过期三种情形都 204 |
| 与设备下线一致 | 同一端「普通退出」与 `DELETE /devices/{ct}` 之后的会话版本增量口径一致（都 +1） |

## §B S11 草稿的账号隔离（`app` + `web`）

### B.1 现状（代码确认）

| 事实 | 位置 |
|---|---|
| 键是 `chat_draft:{peerId}`，**不含账号** | `app/lib/features/chat/draft_store.dart::keyPrefix`、`web/src/features/chat/draft.ts::PREFIX` |
| 两端各有一份**内存镜像**（App 的 `state`、Web 的 `mirror`） | 同上 |
| 退出登录 / 切换账号时不清理草稿与镜像 | `app/lib/features/auth/session.dart`、`web/src/stores/session.ts` |

后果：同一台设备换账号后，若新账号也与同一个对端聊天，旧草稿会被读出来、甚至被误发出去。

### B.2 契约

1. 键改为 `chat_draft:{accountId}:{peerId}`（`accountId` 用**账号 id**，不是手机号）。
2. **登录时一次性清理旧键**：删掉所有形如 `chat_draft:` 且**不含第二段冒号**的历史键（旧格式没有账号归属，按「不可归属即丢弃」处理）；这条清理每个账号只跑一次，用本地标记位记录（避免每次启动全表扫描）。
3. **会话重置要清内存镜像**：退出登录、被顶下线（`401 + 40101`）、切换账号三条路径都清空镜像；磁盘上属于**该账号**的草稿保留（重新登录还能接着写），属于**别的账号**的不动。
4. 两端键格式、清理时机、标记位的名字保持一致，方便排查。
5. 空文本仍等于「没有草稿」的既有口径不变。

### B.3 验收

| 场景 | 判据 |
|---|---|
| 共用设备 | 账号 A 与对端 X 留草稿 → 退出 → 登录账号 B（也与 X 聊）：B 打开会话**看不到** A 的草稿 |
| 回到原账号 | B 退出、A 重新登录：A 与 X 的草稿仍在 |
| 旧键迁移 | 预置一个旧格式 `chat_draft:u9`：登录后它被删掉，且不会出现在任何账号下 |
| 被顶下线 | 收到 `40101` 后内存镜像清空（App 与 Web 各一条用例） |
| 多标签页 | Web 两个标签页同账号：一个写草稿，另一个刷新后仍能看到（同账号同对端） |

## 不做

- 不把草稿搬到服务端（既有取舍，见 `docs/superpowers/plans/2026-11-10-batch-t-chat-polish.md` Task 2）。
- 不改 refresh 的轮换算法与宽限秒数；S10 只让「退出」真正覆盖整条会话。
