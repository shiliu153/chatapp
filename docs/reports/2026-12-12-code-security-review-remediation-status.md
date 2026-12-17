---
状态: 常驻
复核: 每次相关 PR 合并后更新本表
---

# 代码安全与架构审查的整改台账（2026-12-10 报告 → 逐条状态）

**上游报告**：[`docs/reports/2026-12-10-code-security-architecture-review.md`](2026-12-10-code-security-architecture-review.md)（随 PR #696 入仓，基线 `d4a60718`）。

**这份台账不改报告的任何一个字**。报告里的发现、优先级、证据状态与「尚需现场核验」清单都是历史结论，
只增不改；整改到哪一步、由哪张单落地、验没验过，一律记在这里。

状态口径只有五种，别自创：

| 状态 | 含义 |
|---|---|
| 已修 | 对应 PR 已合并进 `main`，机械门禁绿 |
| 已验 | 除了「已修」，还有人在真实环境里按验收口径看过一次（写清谁在什么时候验的） |
| 进行中 | 单已派给 worker，PR 未合或有评审意见待改 |
| 待派 | 单已开、契约已定，还没派工 |
| 明确不做 | 有意不做，**必须写理由**（谁定的、什么时候重估） |

## 1. 安全与正确性发现（S1–S12）

| 编号 | 优先 | 结论/现状 | 落地位置 | 状态 | 怎么核对 |
|---|---|---|---|---|---|
| S1 | P0 | 准入改成**每账号独立 6 位 PIN**（名单行存 `pin_hash`），固定码只在迁移窗口内对未迁移号码有效、窗口到自动失效；重置 PIN = 该账号全端会话失效 | 契约 §0：[`specs/2026-12-11-s1-admission-credential-options.md`](../superpowers/archive/specs/2026-12-11-s1-admission-credential-options.md)（#738）；**backend #765（已合）· app #773（已合）· web #775（已合）** | 已修 | `accounts/test_pin_admission.py`（32 条）覆盖唯一入口 / 锁定 / 重置全端失效 / 窗口自动关闭 / 明文不外泄；生产侧 `allowlist_pins_issue` 分发与 `SMS_DEV_MODE` 收尾见 [`docs/ops/security-review-onsite-checklist.md`](../ops/security-review-onsite-checklist.md) §1.3（留给人验） |
| S2 | P1 | IM 签发改取令牌 `ct`；下线推进该端版本并把版本带进 `/internal/kick`；imserver 版本写入单调 | #701（imserver）· #723（backend）· #724（契约按实现修正） | 已修 | `accounts/test_devices.py` 与 `imserver/tests/integration/test_multi_device.py` 全绿；生产抽一次「下线后旧 token 读历史」 |
| S3 | P1 | 关系同步从「执行动作」改成「按 DB 真相收敛」，新增 `im_reconcile` 双向对账；配对真相 = `Match` ∪ 未 `closed` 的 `BotBinding` | #725（imserver 只读接口）· #735（契约补 bot 绑定）· #733（backend） | 已修 | `manage.py im_reconcile --dry-run` 差异为 0；bot 绑定不被删 |
| S4 | P1 | 注销前持久记录要清的绑定、清空失败可见、孤儿对账；备份恢复后按待办表重放已确认的删除（`bot_memory_purge_pending`） | #727 | 已修 | `bot/test_memory.py` 与注销用例全绿；生产跑一次孤儿对账命令；恢复演练里跑一次 `bot_memory_purge_pending` |
| S5 | P1 | 语音暂存搬到私有存储根（`MEDIA_PRIVATE_ROOT`），补 `voice_staging_migrate` | #734 | 已修 | 生产：`voice_staging_migrate --dry-run` → 真跑 → `curl -I /media/tmp/voice/x` 期望 403（需主人加 nginx deny，见 onsite 清单 §2） |
| S6 | P1 | 资料语音转码用 `pending_token` 做归属校验（开始 + 发布前两次），发布/失败都走条件 UPDATE，输家只删自己产出的文件 | #749 | 已修 | 用例「旧任务晚到不覆盖新上传」「删除中执行不留可见状态」「失败不误标别人」；生产看 `voice_transcode_lost_race` 是否出现 |
| S7 | P1 | 自动合并绑定已审头提交（`sha` 参数，409 记跳过不放弃整轮）+ 新门禁 `contract-auto-merge-binding*`；部署闸门改成「先算必跑集合再逐条核对」，取不到改动面即 fail-closed；§4 实测当前无 check 重名，故未改 job 名 | 设计 #702；#751（自动合并侧）· #761（部署闸门侧） | 已修 | auto-merge 运行日志里应出现「绑定头提交 xxxxxxxx」与「头提交已变」两类记录；`python scripts/deploy_gate.py --sha <合并 SHA>` 会打印「改动面 N 个文件；必跑:…」 |
| S8 | P2 | 模型管理与记忆查看拆两个权限点（`bot.manage_model` / `bot.view_memory`）、模型出站只认 https + 主机白名单 + 按解析结果做 SSRF 兜底（fail-closed，`BOT_LLM_ALLOWLIST_STRICT=0` 是唯一逃生口） | #754 | 已修 | 低权限运营三个入口全 403 且留审计；`BOT_LLM_ALLOWED_HOSTS` 未配即全拒。**部署前必须先在 `.env` 配好当前在用的模型主机**，见 `docs/ops/bot-model.md` |
| S9 | P2 | 记忆开关扩成「三层语义」：A 当前会话上下文（不受控）/ B 跨会话摘要（受控）/ C 长期记忆（受控）；关掉后 B 不生成不注入、C 不检索不抽取；开关只停「用不用」不删数据；`purge=1` 与「清空记忆」连摘要一起清；开关变更留审计（`BotMemorySwitchEvent`） | 设计 #716；**#768（backend，已合）· #776（app 隐私正文，已合）· #777（web 隐私正文，已合）** | 已修 | 替身直接读 `bot.llm.chat_complete` 收到的 messages：关记忆时无摘要段、无记忆段，但历史轮次仍在；`bot/test_memory.py` 新增 10 条 |
| S10 | P2 | 普通退出撤销**该端整条会话**（版本 +1 + 打下线标记 + 入队 IM 撤销），与 `DELETE /devices/{ct}` 共用 `_revoke_client_session`；宽限缓存不单独清理，靠版本推进让派生令牌失效 | #763 | 已修 | `test_logout_revocation.py` 10 条，核心是「先刷出宽限令牌、再用已轮换掉的那条退出 ⇒ 宽限里的 refresh 也 40101」；生产上两个真浏览器标签页的并发刷新+退出留给人验 |
| S11 | P2 | 草稿键按 `chat_draft:{账号 id}:{对端 id}` 隔离（两端同名同义），会话重置清内存镜像，旧格式键（不含第二段冒号）登录时一次性删除并留 `chat_draft.migrated:{账号 id}` 标记；未绑定账号时读空、写丢弃 | #753（app）· #767（web） | 已验 | App：`chat_draft_test.dart` / `session_test.dart`（换号不可见、回到原账号还在、`40101` 清镜像）；Web：`draft.spec.ts` / `session-store.spec.ts`（换号、回原账号、旧键清理、多标签页）；主人 2026-12-17 在 1.0.17 上线后手测通过（App 模拟器 + PC 浏览器） |
| S12 | P2 | 同步转码去掉 `preexec_fn`，资源上限改子进程自设（`bash -c 'ulimit …; exec "$@"'`，`bash` 并入部署依赖） | #750 | 已修 | 用例：假 ffmpeg 读回 rlimit / 吃 900MB 被挡 / 写 20MB 被挡；PR 正文有 gthread 下的 p99 实测 |

## 2. 架构复杂度与可删减

| 报告里的判断 | 现在的处置 | 落地位置 | 状态 |
|---|---|---|---|
| 先做：IM 签发重复建号 | **已合并成一次 `ensure_account` 决策**（带昵称、失败不阻断），并**删掉 30 天 `im:imported:*` 标记** —— 换来「imserver 重建过库也能靠下一次签发自愈」，且「建号成功要不要重试」只剩一个答案 | #770 | 已修 | `im.tests.UserSigApiTests.test_one_ensure_per_sig_with_nickname`（一次签发只调 1 次）与 `test_ensure_failure_does_not_block_and_retries_next_time` |
| 先做：未接通的 embedding 配置 | **已删**（`BOT_RETRIEVAL` / `BOT_EMBEDDING_*` 三个开关 + `BotModelConfig` 四个 `embedding_*` 字段 + 迁移 `bot.0006`），逐处 `git grep` 证过「无读者也无写者」；`bot/memory.py` 的检索实现一行未动 | #766 | 已修 | `git grep -ni "embedding_"` 在 `chatapp/**` 里只剩 `0001` 历史迁移与 `0006` 的 `RemoveField` |
| 优先收敛：宝塔 / Compose / 调度入口 | 先按 onsite 清单 §3 / §5 核一遍**生产实际消费的队列与调度入口**，再决定文档怎么写；不先改模板 | 未拆单（等现场核验） | 待办 |
| 按现网使用量：Qdrant 与 AI 存储 | **2026-12-12 拍板：保留独立存储**（删除链路 S4 已落地，兼容迁移成本高于收益）。仓库侧已经齐了：`deploy/ops/chatapp-backup.sh` 每天建 Qdrant 全库快照（03:20、14 天保留），`runbook` §5.3 的恢复清单里有 `bot_memory_purge_pending` 重放（治「MySQL 比快照新」那一类）。**唯一剩的缺口是「含 Qdrant 腿的恢复演练」** —— §5.4 的 2026-11-03 那次只做了 MySQL + 登录链路 | 未拆单（只差一次演练，留给人在便签上跟） | 已验（仓库侧）/ 演练待做 |
| 按客户端退役：离线推送旧适配器、广场旧分页 | **按客户端退役，等版本分布清零**（2026-12-16 定）。依据：生产 `min_app_version=1.0.1`（2026-12-16 实测），而游标分页 1.0.4 才上线，1.0.1–1.0.3 仍走旧 offset 分支；**无 30 天版本分布数据源**（telemetry 只收未捕获异常、ops 指标无版本维度、`PushDevice.app_version` 无真实写入），拿不到「清零」证据；推送适配器盘点（`git grep`）三个推送客户端都经 `get_push_client()` 被调用，**无「完全没调用」的适配器**，唯一零调用点 `services.py::enqueue_push` 仅记录不删，`internal` 回调同时承载 bot 收件。本轮不删 offset 分支、不删适配器 | #885 | 待办 |
| 随安全改动退役：IM 零版本过渡逻辑 | 先由 backend 保证签发 `sv >= 1` 并迁移 0 值，再收紧 imserver 的 `sv=0` 放行 | #744（backend 前置）→ #745（imserver） | 待派 |
| 保留职责、减少漂移 | 说明项，不需要动作；跨栈仍只认 OpenAPI / WS fixture / design token 三个源契约 | — | 明确不做（不需要） |

## 3. 尚需现场核验的事项

报告 §「尚需现场核验的事项」已整理成可执行清单：[`docs/ops/security-review-onsite-checklist.md`](../ops/security-review-onsite-checklist.md)（#726）。
清单只读优先、每条留了「实测」行由人填；**台账不复制清单内容**，避免两处漂移。

| 清单小节 | 覆盖报告里的哪几条 | 现在能不能验 |
|---|---|---|
| §1 准入与身份 | S1（开关、受影响账号规模、迁移渠道） | 后端已合（#765）：现在就能核「开关 + 名单规模 + 已生成 `pin_hash` 的号码数」 |
| §2 反向代理与媒体 | S5（nginx 私有媒体规则）+ 部署侧 | S5 已修，nginx deny 需主人加 |
| §3 异步工作链 | S3 / S4（Celery 实际消费的队列、对账口径） | S3 的 `im_reconcile` 合并后可跑 dry-run |
| §4 合并与部署纪律 | S7（自动合并开关、规则集、必跑检查名） | 两侧都已合（#751 / #761），可直接看 auto-merge 日志与 `deploy_gate.py --sha` 输出 |
| §5 容量与观测 | 架构精简里的调度入口唯一性 | 随时可看 |
| §6 AI 记忆与出站 | S4 / S8 / S9（Qdrant 备份恢复、模型出站目的地、记忆三层） | S8 与 S9 后端都已合，可核；隐私正文两单（#720/#721）落地后再一起看 |

**现场核验结果（2026-12-15，生产部署 `8e038ae6` 后）**：清单 §1–§6 的「实测」行已填（`docs/ops/security-review-onsite-checklist.md`）。摘要：
`SMS_DEV_MODE=1`、启用名单 30 个、`pin_hash` 0 个（S1 分发还没开始，等凭证渠道）；`/media/tmp/` deny 已加（403）、
`/media/chat/` 与 `/media/voices/` 仍验签（403）；语音暂存残留 0；worker `-Q critical,default,notify,bulk,bot`，
cron 是唯一定时入口（beat 未起；`im_reconcile` 已挂每日 04:05）；`im_reconcile` 差异 0、`bot_memory_orphans` 0；
`allow_auto_merge=false`、required contexts = `contract` / `backend` / `web`；在跑 6 个观测容器 mem_limit 与仓库同值
（loki / promtail 未部署）；Qdrant 快照在备份（树莓派侧未核）；`BOT_LLM_ALLOWED_HOSTS=wb.shiliu153.me`、
`manage_model` / `view_memory` 权限点在。**唯一未验**：§6.3 记忆开关的真实语义（要抓一轮 BotTurn 请求体，留主人）。

## 4. 明确不做的

| 事项 | 理由 | 谁定的 / 何时重估 |
|---|---|---|
| Qdrant 回归 MySQL | 删除链路已落地，兼容迁移的成本高于收益 | 主人，2026-12-12 拍板；若记忆规模涨到需要独立域再说 |
| 短信商接入（S1 方案 C） | 个人项目不对外发行，不引入短信费与厂商资质 | 主人，2026-12-12 拍板（S1 选了方案 A） |
| 消息级补偿（重发丢的消息） | 报告未要求，属另一件事 | S3 契约 §6 |

## 5. 怎么维护这张表

- 每个相关 PR 合并后，**同一次改动内**更新对应行的「状态 / 落地位置」，不新开一份台账。
- 状态只能从五种里选；「已验」必须写出谁在哪个环境验的（例如「主人 2026-12-20 在模拟器手测」）。
- 报告文件本身（`2026-12-10-code-security-architecture-review.md`）**不再改动**；要补口径就写进本表或对应的 spec。
