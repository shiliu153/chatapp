---
状态: 一次性
复核: 无(一次性)
---

# 2026-12-29 P0/P1 持续流量验收异常报告

> 环境：生产 `chat.shiliu153.cn`（阿里云轻量 2C2G），运行代码 `d1c56aa9`（P0 可靠性 1–3 批与 P1-A–E 已上线）。
> 关联：[release.md §6.41–6.42](../ops/release.md)、P0 方案 `agent-audit/2026-12-28-agent-p0-reliability-plan.md`、
> P1 方案 `agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md`。
> 数据时点：**2026-12-29 14:03:55 +08:00**；持续流量仍在运行（13:44:55 起，计划 2 小时），以下数字是
> 该时点的只读生产库快照，不是最终全量。
>
> **结论先行**：P0 的轮次/投递主链路与 P1-C 的 trace 主体采集在真实流量下稳定（23 个新轮次全部 `sent`、
> 23 条 `BotTurnTrace`、0 缺 trace、0 部分投递、异常页汇总全 0）；但 **P1 不能判定完善**：真实流量已复现
> 日期错答（T02）、产品帮助无明确答案（D01/K01）、`observe` 模式 0 条 route 事件、P1-D 线上专项未跑、
> 异步记忆抽取 7/23 轮超时失败。

## 0. 异常速览

| 编号 | 级别 | 异常 / 缺口 | 一句话证据 |
|---|---|---|---|
| A1 | 高 | 日期题会被模型算错且不被复核（P0 第三批 T02） | Bob turn 379 答“507 天”，正确 142 天；该轮 `model_calls=1, tool_calls=0`，无 `date_diff` 执行记录 |
| A2 | 高 | 产品帮助答不到具体操作（D01/K01） | demo turn 380 问“在哪里关闭消息提醒？”`model_calls=0` 走固定兜底；Bob turn 381 只含糊说“一般设置里能找到” |
| A3 | 中 | P1-E `observe` 不产生 route 事件，路由观测页无近期事件 | 23 条 trace 中带 `route` 阶段 0 条；`route.chat` 仍为 `observe`（#11/#2，gray 0） |
| A4 | 中 | P1-D 工具/MCP 专项在生产评测中心未实测 | 线上 `BotEvalRun` 只有 `chat`（completed 3 / error 2），无 `tool_sim` / `mcp_sim` / `mcp_real` |
| A5 | 中 | 异步记忆抽取批量 30s 超时 | 23 轮中 `extract_outcome=failed` 7 轮（均约 30.2s）、`ok` 3 轮、`empty` 13 轮；异常页汇总仍为 0 |

## 1. 环境、流量与数据来源

### 1.1 流量方式

- 两个真实可登录账号：演示号 `13800000000`（已绑定“何诗涵”）、测试账号 `13300133002`（Bob，已绑定“朱亦菲”）。
- 先跑 7 分钟一次性双账号混合流量（13:28:56–13:36:39），随后从 **13:44:55 起持续低强度流量**（计划 2 小时）：
  - HTTP 读循环每 3.2–6.2 秒一次；搭子聊天平均间隔 90–180 秒；
  - 搭子消息走真实 IM WS，按轮次轮换闲聊、日期工具题、产品帮助、记忆陈述/回忆、质量反馈；
  - 每次登录会话约 24 分钟自动续登。
- 本次数据通过生产服务器 **SSH 只读 Django ORM 查询**取得（未读取用户原文、未导出密钥/密码）；
  同时对照客户端结果日志与事件日志。Ops 页面实际浏览器走查仍未完成。

### 1.2 生产库快照（14:03:55）

| 项 | 结果 |
|---|---|
| 13:20 后新 `BotTurn` | **23 个（turn 368–390），全部 `sent`** |
| `BotTurnTrace` | **23 条，全部 `sent`**；与 turn 一一对应，无缺 trace |
| `BotInboundEvent` | 23 条，全部 `processed` |
| `BotTurnDelivery` | **59 个气泡全部 `sent`、attempts 全部 1**；`partial_sent=false` |
| 异常概览 `bot.anomalies.anomaly_overview()` | pending/expired/legacy/partial/config/mcp 全 0；`stalled=false` |
| 路由配置 `BotModelRoute` | `chat`：`mode=observe`、primary=11、backup=2；gray 绑定 0 |
| 线上评测 `BotEvalRun` | 仅 `chat`：completed 3、error 2；无 `tool_sim` / `mcp_sim` / `mcp_real` |
| 工具执行 `BotToolRun` | 2 条 `date_diff`（turn 378、turn 390，均 `succeeded`） |
| 异步抽取 `extract_outcome` | `failed` 7、`ok` 3、`empty` 13 |
| trace 含 `route` 阶段 | **0 / 23** |
| 反馈 `BotFeedback` | 6 条 `up`（turn 376/377/374/375/384/385 等阶段内） |

### 1.3 客户端侧观测（持续流量截至 14:03 的进程状态）

- 客户端累计用户侧 HTTP 约 443 次；其中 2 次为本地到公网的 `SSLEOFError`（status=0，约 5 秒，
  路径 `/api/v1/notifications/unread_count` 与 `/api/v1/bots/binding`），**不是服务端 429/5xx**；
- 健康探针 `/api/v1/health`、`/api/v1/readyz` 在该时点前全部 200；
- 搭子聊天所有轮次均收到 ack 与回复，客户端未观察到缺轮、重复气泡或 WS 断线。

## 2. 异常详情

### 2.1 A1 日期题错误未被复核（P0 T02）

**现象**

- Bob turn 379 问“帮我算一下从今天到 2027 年 5 月 20 日有多少天？”；
  实际回复“算了一下，从今天到那天是 **507 天** / 中间隔着两个冬天…”，正确值应为 **142 天**
  （2026-12-29 到 2027-05-20）。
- 同轮对比：demo turn 378 问同类日期题，调用 `date_diff` 一次并答对“**142 天**”；turn 390 调用
  `date_diff` 后正确给出“2026-12-29 到 2027-01-01 相差 3 天”。

**数据库证据**

- turn 379 trace：`model_calls=1`、`tool_calls=0`、`tool_runs` 无记录；阶段事件只有 `knowledge → model → output`
  （无 `tool` 阶段）；输出未经日期复核直接 `sent`。
- turn 378 trace：`model_calls=3`、`tool_calls=1`；事件含 `tool ok gate/exec`（`date_diff` v2，status=`succeeded`）。

**根因判断**

[finalize.py](../../chatapp/bot/agent/nodes/finalize.py) 的日期复核入口仅在 `state["date_results"]` 或
`state["date_failures"]` 非空时执行（当前实现约 178–187 行）。如果模型没有主动调用 `date_diff`，就不会产生
工具结果，错误答复原样通过，且不会被标记为降级。

**影响**

任何依赖日期差的用户问法都可能因模型漏调工具或算错而得到事实错误答复；P0 第三批的“可信结果重建”只覆盖了
“已调用工具但模型说错”的分支，没有覆盖“模型不调用工具”的分支。优先级：高。

**建议**

1. 对明确的日期差意图做确定性识别（或强制提供 `date_diff` 工具并检查调用），不能只依赖模型自觉；
2. 若识别出日期差意图但本轮无 `date_results`，在输出前用服务端时钟/日期处理器计算并重建，或返回明确的
   “无法计算”固定回复，禁止编造天数；
3. 增加“模型漏调工具”的回归用例（至少覆盖“从今天到 YYYY-MM-DD 有多少天 / 还有几天”）。

### 2.2 A2 产品帮助无明确答案（D01/K01）

**现象**

- demo turn 380 问“在哪里关闭消息提醒？”，实际回复：
  “这个我在帮助里没查到确切的说明。你可以把问题说得再具体一点，或者到「我的 → 设置」里看看。”
- Bob turn 381 问同一句，实际回复只说“一般设置里能找到通知或消息提醒那一栏 / 找不到的话，把咱们这个对话设成免打扰也行”。
  两个账号都没有得到明确的关闭路径。

**数据库证据**

- turn 380：`model=""`、`model_calls=0`、`tool_calls=0`；事件只有 `knowledge ok → output ok`，
  属于知识/兜底路径，直接固定话术返回；trace 未标记 degraded。
- turn 381：`model_calls=1`、`tool_calls=0`；回复无引用，未命中明确的产品帮助内容。
- 这与部署记录里真实评测 run #5 的失败项 `D01 keyword_early_request`、`K01 citation_expected` 方向一致。

**影响**

用户问“设置类具体问题”时拿不到可执行步骤，产品帮助没有闭环；同时暴露“无可用证据时走固定兜底”的行为
没有被 trace 标成降级，难以在 Ops 一眼发现。优先级：高。

**建议**

1. 在帮助知识库补齐“关闭消息提醒 / 通知设置 / 免打扰”等高频设置项的可引用条目，并核对帮助文档入口路径；
2. 对产品帮助类问题检查检索召回与引用结果；无证据时返回明确的操作指引或明确说明未收录，不要给模糊猜测；
3. 将零模型兜底/无证据回复在 trace 中显式标注（或在现有 `degraded/reason` 口径中体现），便于统计；
4. 重跑真实 core 评测（含 D01/K01/D04），通过后再谈备用路由灰度。

### 2.3 A3 P1-E `observe` 无 route 事件，路由观测页为空

**现象**

- 23 条 `BotTurnTrace` 全部为成功轮次，**没有一条含 `route` 阶段**；
- `BotModelRoute` 当前 `chat` 配置仍是 `mode=observe`（主用 #11、备用 #2），gray 绑定 0；
- 因而 `/ops/bots/routes/` 的“近期路由事件”（按 `stages__contains=",route,"` 查询）在健康流量下没有数据。

**代码证据**

[generation.py](../../chatapp/bot/agent/nodes/generation.py) 的 `_record_trace(state, "route", "observe", ...)`
位于主模型调用失败后的 `if route is not None and not switched:` 分支（约 774–780 行）；主模型成功的
`break` 路径（约 702–717 行）没有写 `route` 事件。对应单测 `test_observe_mode_records_eligibility_without_backup_call`
只覆盖主模型超时场景，没有覆盖成功路径。

**影响**

- 如果 P1-E 的设计口径是“只记录本轮是否符合切换条件”，正常成功轮次是否应记录需要明确；若应记录，
  当前实现有缺口，导致健康流量下路由页看不到任何观察数据；
- 当前生产从未实际开启 `gray`/`all`，主备切换本身也未被验证。优先级：中（观测/验证缺口，非用户可见故障）。

**建议**

1. 明确 `observe` 成功轮次是否应写 `route` 事件；若要记录，在成功 `call_model` 后写入 `eligible/reason/mode`
   并补成功路径测试（同时保留“只记录、不发备用请求”的约束）；
2. 若决定只在故障时记录，在 `/ops/bots/routes/` 页面文案和运维文档中写清“近期事件仅含主模型失败轮次”，
   避免把空列表误判为无流量；
3. 在备用 #2 真实 core 评测全过并满足候选资格前，不扩大到 `gray`/`all`；之后按 `observe → 灰名单 → 小范围`
   实测主备切换、失败只切换一次、工具/权限变化禁止切换。

### 2.4 A4 P1-D 工具/MCP 专项线上未实测

**现象与证据**

- 线上 `BotEvalRun` 的 `kind` 只有 `chat`（3 条 completed、2 条 error），**没有 `tool_sim` / `mcp_sim` / `mcp_real` 任何记录**；
- 生产 `BotToolRun` 中只有本地 `date_diff` 的 2 次成功执行（turn 378、390），没有 MCP 调用记录；
- 部署记录也把“真实只读 MCP 小样本”列为未测（当前没有已审核的真实只读服务）。

**影响**

P1-D 的模拟测试通过不等于生产工具/MCP 链路已验证；没有生产专项运行和真实只读小样本，工具注册表、
授权、缓存、熔断、凭据和真实服务适配都缺少线上证据。优先级：中。

**建议**

1. 在评测中心显式创建并运行 `tool_sim`、`mcp_sim` 专项（确认 `BotEvalRun.kind` 落库与报告）；
2. 若已有审核通过的真实只读 MCP 服务，运行 `mcp_real` 小样本并核对停止条件、调用限额与前后注册表；
   未启用时保持“未测”结论，不要以模拟结果替代；
3. 在用户流量中保留日期工具题作为本地工具回归，同时增加一次 MCP 授权/撤权路径的演练（在合成绑定上）。

### 2.5 A5 异步记忆抽取 7/23 轮 30s 超时

**现象与证据**

- `extract_outcome` 分布：`failed` **7**、`ok` **3**、`empty` 13；
- 失败轮次：turn 370、373、374、378、379、383、388；`extract_ms` 均约 **30.2 秒**
  （如 370=30694ms、379=30316ms、388=30184ms）；
- 这些失败不影响用户收到回复（轮次仍 `sent`），但长期记忆不会写入/更新；
- 异常概览中 `pending_recovery=0`、`partial_delivery=0`，`anomalies` 不会把这 7 次提取失败计入异常；
  只有查看 trace 的 `extract_outcome=failed` 才能发现。

**影响**

长期记忆抽取约 30% 的轮次失败并超时，用户会感觉“搭子记不住之前说过的事”；同时异常页无法直接暴露该问题，
运维容易漏看。优先级：中（质量/可靠性）。

**建议**

1. 排查异步抽取任务的 30s 超时原因（模型超时/队列等待/上下文过大/并发等），查看对应 trace 的
   `queue_ms`、`extract_ms` 与 worker 日志；
2. 为记忆抽取失败增加指标/异常口径（至少能在 `/ops/bots/anomalies/` 或用量看板中看到连续失败）；
3. 增加长记忆召回回归（写入→等待抽取→下一轮召回），并对抽取超时做重试/降级记录。

### 2.6 非服务端异常

客户端日志有 2 次到公网的 `SSLEOFError`（status=0，约 5s，路径 `notifications/unread_count`、`bots/binding`），
均为本地出口 TLS 断连，服务端无对应 4xx/5xx；不列为生产服务异常，但持续观测时应区分本地网络抖动与真实故障。

## 3. 已验证通过的 P0 与 P1-C 能力

- **P0 轮次/投递**：23 个新轮次全部 `sent`；`BotInboundEvent` 全部 `processed`；59 个气泡全部
  `BotTurnDelivery.status=sent`、`attempts=1`；无部分投递、无重复 attempts、无过期租约。
- **P0 自然延迟/重试**：6 轮出现 `degraded=true`（`invalid_json`）经模型重试后正常发出；在 14:01 的 21 条 trace
  快照中，`queue_ms` 最大 67.6s、`generate_ms` 最大 36.9s、`total_ms` 最大 87.6s，最终全部 `sent`；
  `anomalies.anomaly_overview()` 的待恢复/过期/部分投递等均为 0。
- **P1-C trace 采集**：23 条 trace 均含发送/确认/阶段事件，`invalid_json` 降级与 `extract_outcome` 均被记录，
  能定位上述 A1/A5；唯一未记录的是正常成功轮次的 `route` 阶段（见 A3）。
- **工具本地链路**：turn 378/390 的 `date_diff` 执行成功，说明工具网关/执行链路可用；问题在于模型是否调用（A1）。
- **质量反馈**：反馈接口落库正常（`BotFeedback` 有 6 条 `up`）。

## 4. 建议的验收清单

- [ ] A1：两个账号的日期差问法（含“从今天到 YYYY-MM-DD 有多少天”）全部正确，且 trace 显示
      `tool=tool_calls≥1`；模型不调工具时服务端仍能拦截/重建，不输出编造天数。
- [ ] A2：问“在哪里关闭消息提醒？”返回明确操作路径；真实 core 评测 D01/K01/D04 通过。
- [ ] A3：明确 observe 口径；若记录成功轮次，`/ops/bots/routes/` 能看到近期 `observe` 事件，并新增成功路径测试。
- [ ] A4：生产执行 `tool_sim` / `mcp_sim`，有审核服务时执行 `mcp_real`；报告真实样本/超时/外呼/降级数据。
- [ ] A5：记忆抽取 `extract_outcome=ok` 比例提升，30s 超时有原因与告警；异常页/看板可见抽取失败。
- [ ] 备用模型 #2 真实 core 评测全过后，再按 `observe → gray → all` 做生产切换验收；未过前保持 `observe`。
- [ ] 真实浏览器走查 `/ops/bots/traces/`、`/routes/`、`/anomalies/`、`/evaluations/`，确认页面数据与库一致。

## 5. 复现与记录边界

- 生产只读查询以 `BotTurn` 的 `created_at >= 2026-12-29 13:20 +08:00` 为窗口，读取 `BotTurnTrace`、
  `BotTurnDelivery`、`BotToolRun`、`BotModelRoute`、`BotEvalRun`、`BotInboundEvent`、`BotFeedback` 与
  `bot.anomalies.anomaly_overview()`；只输出计数、枚举、耗时与匿名 turn/trace id，不输出用户原文或凭据。
- 流量客户端为当前工作区 `.tmp/traffic_sustain_20261229/sustain_run.py`（临时脚本，未入库）；
  两个账号为真实已准入账号，消息池见脚本；持续流量在本报告时点仍在运行，结束后如需长期回归建议把脚本收进仓库工具目录。
- 本报告为一次性记录，后续新数据或修复结果应另起报告或在文末追加「勘误/后续」，不改写本次数字。

## 6. 关联记录

- 生产部署 2026-12-29（P0/P1）：[release.md §6.41–6.42](../ops/release.md)
- P0 可靠性方案（F01–F10、T02/K01–K03）：`agent-audit/2026-12-28-agent-p0-reliability-plan.md`
- P1 评测/追踪/路由方案（A–E 与验收清单）：`agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md`

## 7. 勘误 / 后续（2026-12-29 修复部署后实测）

> 追加于 2026-12-29 17:xx，不改写 §0–§6 的原始数字。

- **部署**：异常修复 PR #1051 合并为 `6cabf627` 并按 `origin/main` 部署（`bot.0026` 迁移成功），
  详见 [release.md §6.43](../ops/release.md#643-2026-12-29-生产部署-originmain6cabf627后端异常报告-a1a2a3a5-修复与帮助语料发布不升版本)；
  浏览器走查发现的页面缺陷由 PR #1052 合并为 `9a3a6ff9` 修复并部署，见 §6.44。
- **A1 日期守卫**：双账号回归日期题均正确：demo turn #490 与 Bob turn #489 都答
  “2026-12-29 到 2027-05-20 相差 142 天”；Bob 在 `agent_enabled=False`、模型未调工具
  （`tool_calls=0`）时由服务端重建（`degraded=date_rebuilt`，trace 含 `tool` 阶段）。
- **A2 帮助检索与语料**：生产帮助语料发布通过（tune 14/14、holdout 14/14、拒答 10/10 与
  12/12、必要事实覆盖 100%），8 篇全部 `published`；回归中 demo #492 与 Bob #491 对
  “在哪里关闭消息提醒？”均给出“设置页提醒开关未上线 + 会话长按 / 更多菜单点免打扰”，
  并带《通知与消息》两条引用；Bob `agent_enabled=False` 同样命中。
- **A3 observe 路由**：部署后正常聊天轮次 trace 含 `route` 阶段，`/ops/bots/routes/` 显示
  新判定（#487、#488 起）；`observe` 仍不发备用请求。
- **A4 工具/MCP 专项**：`tool_sim` 9/9、`mcp_sim` 14/14、`mcp_real` #8 首轮 3268ms 超时未测、
  #9 重试 1/1 通过（2587ms）、加固后 #14 1/1 通过（1207ms，经 `mcp_egress_proxy`）。`fetch`
  MCP 服务完成 nginx 白名单 + 限流、HTTPS-only 受控代理出站、supervisor 守护（见
  `agent-audit/2026-12-29-fetch-mcp-audit.md` §5）。
- **A5 抽取**：回归 13 轮中 `ok=1 / empty=10 / failed=2`；两次失败均为 60.28s `timeout`，
  `extract_reason` 已落库并显示在 `/ops/bots/anomalies/`，回归增量失败率 2/13（15.4%）；
  异常页近 7 天累计 11/43（26%，含部署前 9 次旧失败，旧记录原因为 `—`），告警已显示。
  60s 超时仍偶发，是否单次重试 / 换抽取模型待继续观察。
- **真实 core 重跑**：#12（#11 `glm-5.3-flash`）9 行 8 通过 / 1 失败（仅 R01
  `send_attempts_two`，与 run #4 相同）；#13（#2 `glm-4-flash`）9 行 6 通过 / 3 失败
  （D01 `keyword_early_request`、M01 `bubble_mentions_sugar_free`、T02 `tool_executions_one`）。
  备用模型仍未通过真实 core，chat 路由保持 `observe`。
- **#10/#11 中止**：首轮因跨过 16:40 的 `bot_probe_mcp` 触发
  `input_changed/tool_registry_revision`；根因是 `mcp/operations.py::probe()` 每次探测都会
  `_bump_registry()`（即使目录无变化），已列为遗留。
- **页面缺陷**：浏览器走查发现 `/ops/bots/traces/` 因生产 MySQL 缺时区表、
  `created_at__date` 生成的 `CONVERT_TZ` 返回 NULL 而为空（同数据 datetime 范围查询 33 条）；
  `/ops/bots/anomalies/` 配置故障空态显示未渲染的 `{{ overview.summary.window_days }}`。
  由 PR #1052（合并 `9a3a6ff9`）修复并部署；真实浏览器复验：`/ops/bots/traces/` 显示 43 行近期追踪，
  `/ops/bots/anomalies/` 空态文案恢复且无残留模板变量（release.md §6.44）。
- **回归流量**：demo 6/6、Bob 7/7 全部 `sent`，614 次 HTTP 全 200
  （p50 149.9ms / p95 503.9ms / max 2456.8ms），缺轮 0、重复气泡 0、健康探针 4/4 200。
- **仍未完成**：`bot_probe_mcp` 每次 bump revision；MCP 客户端 3s 硬编码超时；`ops/views.py::logs`
  同类日期过滤；traces 页「保留 7 天」文案与 `BOT_TRACE_RETENTION_DAYS=14` 不一致；
  Bob `agent_enabled` 待主人确认；`bot_memory_eval --real` 未跑；真实 core 既有失败项。
