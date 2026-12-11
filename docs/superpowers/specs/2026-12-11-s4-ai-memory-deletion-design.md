# S4 AI 记忆的删除与注销（设计）

> **上游**：`docs/reports/2026-12-10-code-security-architecture-review.md` §S4（P1）
> **栈**：`backend`（`chatapp/bot/`、`chatapp/users/services.py`），一单即可
> **状态**：#704 已实现(2026-12-11)。契约未变,验收口径同 §4。

## 1. 现状（代码确认，2026-12-11 复核）

| 事实 | 位置 | 后果 |
|---|---|---|
| 注销只收集**文件路径**与 `im_user_id`，删 `User`（CASCADE 清库），然后删文件 / 清 Redis / 入队删 IM 账号 | `users/services.py::delete_account` | **完全没碰 Qdrant**：绑定行随 CASCADE 消失，记忆点成了永久孤儿 |
| `memory.clear()` 把 `MemoryUnavailable` 吃掉、返回 0 | `bot/memory.py::clear` | 调用方分不清「删了 0 条」和「存储坏了」 |
| 视图里的 `except memory.MemoryUnavailable → 503` 因此是**死代码** | `bot/views.py::memories` | 清空失败**返回 204**，用户以为删干净了 |
| 裁剪只扫 `status=ACTIVE` 的绑定 | `bot/management/commands/bot_prune_memory.py` | 解绑/注销后留下的点永远不会被扫到 |
| 设计稿要求 Qdrant 快照进备份；`deploy/ops/chatapp-backup.sh` 已随 #691 落地 | `docs/superpowers/specs/2026-12-03-emotion-bot-design.md` §0.2/§8.3 | 备份有了，但「恢复后已确认的删除要能重放」还没有机制 |

## 2. 契约

### 2.1 删除意图必须先落库（而不是先调存储）

新增一张**删除待办表**（`bot/models.py`）：

| 字段 | 语义 |
|---|---|
| `binding_id` | 要清空的 Qdrant 过滤键（`int`，不设外键 —— 绑定行可能已被级联删掉） |
| `user_id` | 发起方账号 id，仅用于排查；不设外键 |
| `reason` | `account_delete` / `unbind_purge` / `user_clear` / `orphan_audit` |
| `state` | `pending` / `done` |
| `attempts` / `last_error` / `created_at` / `done_at` | 重试与对账 |

规则：

1. `unique(binding_id, reason)`：同一绑定同一原因只留一条，重复入队幂等。
2. **注销**：在删 `User` 的同一事务里，把该用户**所有状态**（active / 已解绑）的 `BotBinding` 主键写进待办表 —— 绑定行一删就再也查不到，这是唯一能记住它们的时刻。
3. **用户主动清空 / 解绑带 `purge=1`**：同样先写待办表再执行删除；成功后把该行置 `done`。
4. 待办表的行**只有清空成功才置 `done`**；失败保留 `pending` + `last_error`，交给重试。

### 2.2 清空失败必须能被调用方看见

- `memory.clear()` 不再返回 0 表示失败：`MemoryUnavailable` 照常抛出（保留现有 `MemoryUnavailable` 类型），**返回 0 只表示「确实一条都没有」**。
- `bot/views.py::memories` 的 DELETE 分支因此真的会走到 503 + 现有记忆不可用业务码（`_memory_store_error`），不再是死代码。
- 这条**改的是可观察行为**：`docs/api/bot.md` 里「清空记忆」的失败口径要同一次改动内写准（现有文档已声明 503，实现终于对上了）。

### 2.3 孤儿点的对账

- 新增只读命令 `bot_memory_orphans`：扫 Qdrant 全集合取出 `binding_id` 的**差集**（Qdrant 里有、`BotBinding` 表里没有），打印清单与条数；`--apply` 才按 §2.4 的路径删除（写待办表 + 入队任务，不直接删）。
- 裁剪命令保持「只扫 active」不变（它的语义是控制增长，不是回收孤儿），文档里把两者分工写清。

### 2.4 执行与重试

- Celery 任务 `bot_memory_purge(purge_id)`：任务体内查待办行（任务参数是 id、任务体查库，符合 `im/tasks.py` 的既有约定），调 `store.delete(binding_id)`，成功置 `done`，失败抛出让 `RETRY_POLICY` 重试。
- 幂等：`store.delete(binding_id)` 对已删/不存在返回 0，**不视为失败**。
- 独立命令 `bot_memory_purge_pending`（带 `--limit`）用于「重试穷尽后的人工兜底」与恢复演练后的重放。

## 3. 明确不做

- 不删 `BotTurn` / `BotSummary`：对话记录是另一条保留策略（设计稿 §6.6），注销时随 `User` CASCADE 一起走，不需要 Qdrant 那套。
- 不引入「软删除标记 + 定期硬删」两段式：待办表本身就是唯一事实来源，多一层状态只会多一种不一致。
- 不在响应路径里同步删 Qdrant：仍然只入队。

## 4. 验收（机械自证）

| 项 | 判据 |
|---|---|
| 注销清干净 | 用替身 store：注销后待办表有该用户**所有**绑定的行（含已解绑的），任务执行后每行 `done`，store 的 `delete` 被每个 binding 调一次 |
| 重复注销 / 重复入队 | 同 `(binding_id, reason)` 只有一行；任务重跑不报错、`delete` 返回 0 也算成功 |
| 清空失败不再静默 | store 抛 `MemoryUnavailable` ⇒ 接口 **503**（业务码取现有记忆不可用码），不再是 204；store 正常但 0 条 ⇒ 204 |
| 孤儿可见 | 造一个「Qdrant 有点、库里无绑定」的状态，`bot_memory_orphans` 能列出它；`--apply` 后进待办表而不是直接消失 |
| 重试兜底 | 让任务连续失败到超过重试上限，`bot_memory_purge_pending` 能再捡起来并最终置 `done` |
| 文档一致 | `docs/api/bot.md` 的「清空记忆」失败口径与实现一致；`bot/management/commands/` 两个新命令进 `docs/` 的命令手册 |

## 5. 与其它发现的关系

- **S9**（记忆开关语义）与本单同域但不同事：本单只管「删得掉、删得干净」，开关语义在第三批。
- **备份恢复**：`#691` 已把 Qdrant 快照纳入 03:20 的备份；恢复演练时应多一步「跑 `bot_memory_purge_pending` 把已确认的删除重放」——这句要写进 `docs/ops/runbook.md` 的恢复演练小节（同单附带）。
