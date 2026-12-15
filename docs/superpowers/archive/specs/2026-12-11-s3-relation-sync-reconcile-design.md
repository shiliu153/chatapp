# S3 关系同步的可靠收敛（设计）

> **上游**：`docs/reports/2026-12-10-code-security-architecture-review.md` §S3（P1）
> **栈**：两单 —— `imserver`（新增只读列举接口，先）→ `backend`（收敛式任务 + 对账命令，后）
> **状态**：实现中（`imserver` 只读接口已合并；`backend` 单在审，见下 §3.1 的 bot 绑定补充）。

## 1. 现状（代码确认，2026-12-11 复核）

| 事实 | 位置 | 后果 |
|---|---|---|
| 拉黑写入成功后，IM 黑名单与配对权限**分别**入队 | `moderation/services.py::sync_im_blacklist`（经 `_enqueue`） | 两条腿各自失败，可以只有一条生效 |
| `_enqueue` 用 `transaction.on_commit(..., robust=True)` | `moderation/services.py::_enqueue` | 回调异常被吞掉：投递失败**不会**让请求失败，也不会自动补 |
| 任务执行的是**预设动作**（`blacklist_add` / `blacklist_remove` / `pair_add` / `pair_remove`），主体只重查用户是否存在 | `im/tasks.py` 同名任务 | 队列丢投递、消费中断、或旧任务重试时，会把**过时**的动作再执行一遍 |
| 重复拉黑只在「新建关系」时才再投递 | `moderation/services.py` 的 add 分支 | 已经错掉的 IM 状态不会因为再拉一次黑而自愈 |
| `im_sync_pairs` 只**补**配对，不删多余，也不管黑名单 | `chatapp/im/management/commands/im_sync_pairs.py` | 单向，修不了「IM 侧多了权限」这一类残留 |
| IM 没有「列出某账号的配对 / 黑名单」的内部接口 | `imserver/src/net/http_api.cpp` 的 `/internal/*` | 想做双向对账，先得能枚举 |

**一句话**：现在同步的是「动作」，而不是「最终状态」；而任何一种丢投递 / 乱序 / 重复重试，都需要有人按**数据库真相**把 IM 侧重新收敛一遍 —— 这条路径今天不存在。

## 2. 契约（`imserver` 栈，先做）

新增两个**只读**内部接口，口径与现有 `/internal/*` 一致（HMAC、只监听回环、失败回 JSON 错误码）：

| 接口 | 请求 | 响应 | 备注 |
|---|---|---|---|
| `POST /internal/pair_list` | `{"uid": 42, "limit": 500, "cursor": 0}` | `{"ok": true, "peers": [7, 9], "next_cursor": 9}` | 按对手 id 升序；`next_cursor` 为 0 表示没有下一页 |
| `POST /internal/blacklist_list` | 同上 | `{"ok": true, "owners": [7], "next_cursor": 0}` | 语义是「**谁把 uid 拉黑了**」（发送判定用的是这个方向，别搞反） |

约束：

- 只读、不加写路径；旧调用方不受影响，可独立上线。
- `limit` 上限收敛（默认 500、最大 2000），越界按上限处理。
- 不返回账号昵称等资料，只返回 id 列表 —— 对账只需要 id。

## 3. 契约（`backend` 栈，后做）

### 3.1 任务从「动作」改成「收敛」

- `im_sync_pair(user_a_id, user_b_id)`：任务体读 DB 真相 —— 「**配对真相**」成立就 `pair_add`，否则 `pair_remove`。配对真相是下面两条**之一**：
  1. `Match` 存在**且**双方无 `Block`；
  2. 两人之间存在**未 `closed` 的 `BotBinding`**（`binding.user` ↔ `binding.instance.user`，两个方向都算）。
- **配对真相当真包含 bot 绑定**（2026-12-12 补，起因是 backend 单的评审）：`BotBinding` **有意不建 `Match`**（`bot/models.py::BotBinding` 的注释写的是「不用 `Match`：配对语义不该被 bot 污染」），绑定与解绑分别走 `im_tasks.pair_add_now` / `pair_remove_now` 在 IM 侧建 / 删 `im_pair`。所以只认 `Match` 的对账「删余」腿会把每条 active 绑定的 `im_pair` 判成「IM 侧多余项」删掉 —— AI 搭子的发送权限会在夜间对账之后消失（imserver 回 40302），bot 账号自己那一侧（其 `pair_list` 里全是绑定用户）同样会被清空。`_pair_expected` / `sync_pair_now` 必须共用这同一条真相，否则 `im_sync_pair(user, bot)` 这类路径也会把绑定删掉。
- `BotBinding` 的状态口径与 `bot/tasks.py::close_binding`（解绑时 `pair_remove_now`）一致：`active` / `paused` 算「该有」，`closed` 才算「不该有」。
- `im_sync_blacklist(owner_id, other_id)`：`Block` 行存在，**或**两人的 `Match` 行已软删（`unmatched_at` 非空，解除配对 = 双向断开）⇒ add，否则 remove。
- 两个任务都是**幂等 + 乱序安全**：同一对关系投递几次、以什么顺序执行，最终状态都等于「按 DB 当时算出来的那一个」。
- 投递点简化为「关系变了就发一条信号」，不再区分 add / remove：重复拉黑、重复解除配对也必须照发（**这一条是本单的核心修复**——现状只有新建关系才投）。

### 3.2 对账命令 `im_reconcile`

- 双向差集：把 DB 的配对 / 黑名单**推给** IM（补缺），再拉 `pair_list` / `blacklist_list` 找出 **IM 侧多出来的**项并删掉（删余）。
- 配对腿的真相按 §3.1 取（`Match` ∪ 未 `closed` 的 `BotBinding`），黑名单腿的真相是 `Block` ∪ 已软删的 `Match`；遍历范围是 DB 账号全集（含 bot 账号，否则发现不了它们那一侧的残留）。
- 参数：`--dry-run`（只打印差异，不写）、`--limit`（每批处理量）、`--only pairs|blacklist`。
- 每一轮输出差异计数并打 `logger.warning`（有差异 = 说明信号链漏过，需要人看）。
- 可被定时任务每天跑一次（`config/settings.py` 的 beat 表，只有一处调度入口的口径见报告「架构复杂度」表）。

### 3.3 范围

首版只覆盖**配对**与**黑名单**（发送权限的两条腿）。重封禁（`banned_heavy`）与注销的 IM 侧清理由既有路径负责，不在本单扩大。

## 4. 验收（可机械自证）

| 场景 | 判据 |
|---|---|
| 丢投递后自愈 | 人为跳过入队（不调用任务），直接跑 `im_reconcile`：IM 侧被补到与 DB 一致 |
| IM 侧多余项 | 先在 IM 造一个「DB 里没有的配对 / 黑名单」，`im_reconcile` 能发现并删掉；`--dry-run` 下只打印不改 |
| bot 绑定不被误删 | 造一条 `active` 的 `BotBinding` 并让 IM 侧有对应 `im_pair`，跑 `im_reconcile` 后双方的配对**仍在**；把绑定置 `closed` 再跑，配对被删；bot 账号自己那一侧同理 |
| 乱序 | 同一对关系先后投递「加」与「删」两条信号，**按相反顺序执行**，最终状态仍等于 DB 真相 |
| 重复投递 | 同一信号连投三次，不报错、不多写 |
| 重复拉黑 | 已拉黑状态下再拉一次，IM 侧仍收到信号（用 mock 断言 `im_sync_blacklist` 被调用两次） |
| 幂等任务 | 任务重跑不产生额外副作用 |

## 5. 部署顺序

1. `imserver` 单（只读接口）先合并上线 —— 没有它们，backend 的对账删不掉多余项。
2. `backend` 单随后：任务改收敛 + `im_reconcile` + beat。任务改造对 IM 完全兼容（`pair_add` / `pair_remove` / `blacklist` 都是既有接口）。
3. 回退：只回退 backend 一家即可（imserver 的只读接口留着无害）。

## 6. 不做

- 不做「消息级补偿」（重发丢的消息）：那是另一件事，报告未要求。
- 不把 `im_sync_pairs` 删掉：它是一次性回填的运维入口，保留；新命令与它的分工写进 `docs/standards/dev-commands.md`。
