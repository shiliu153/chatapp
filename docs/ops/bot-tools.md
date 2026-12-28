---
状态: 生效中
复核: 每次改工具注册表 / 本地处理器 / MCP 服务管理 / 运营台工具页时
---

# 搭子工具与 MCP 服务运维手册

本手册覆盖数据库工具注册表、本地处理器、MCP 服务后台管理、原生工具能力验证、
多步 ReAct、`BotToolRun` 执行记录与保留期。设计口径见
[2026-12-28 工具注册表设计](../superpowers/specs/2026-12-28-bot-tool-registry-design.md)。

> 工具定义与 MCP 服务配置全部在数据库 / 运营台维护，不再写死在 Python 里。
> 代码只保留本地处理器插件（`handler_key`）与通用执行机制。MCP 调用不向用户确认，
> 由拥有 `bot.manage_tools` 的超级管理员审核启用。MCP 工具参数只做**三项基础校验**
> （工具存在、Schema 必填字段齐全、敏感字段拦截），其余原样转发、远端结果原样回填给模型（见 §5、§8）。

## 1. 开关、权限与生效条件

工具只在**以下条件同时成立**时才向模型提供（任一不成立 = 不提供工具，普通对话与 RAG 照常）：

| 条件 | 来源 | 默认 |
|---|---|---|
| 增强总开关 | `BOT_AGENT_ENABLED=1` | 关 |
| 按绑定灰度 | `BotBinding.agent_enabled=True` | 关 |
| 模型已通过原生工具能力验证 | `BotModelConfig.tools_verified=True` | 关 |
| 工具状态 | `BotTool.status=active` | 新建为 `draft` |
| 远程工具额外要求 | `BOT_MCP_ENABLED=1`、所属服务 `status=active`、`definition_hash` 非空、`health` 正常 | 关 |

- `tools_verified` 只由 `python manage.py bot_tools verify` 写入；模型配置换模型会新建一行（仍是 False）。
- 管理入口统一要求权限点 `bot.manage_tools`（content_type=`bottool`，只授予超级管理员；
  普通运营访问 `/ops/bots/tools/` 与 `/ops/bots/mcp/` 返回 403 并记拒绝审计）。
- 工具按本轮场景提供：`chat` 普通聊天；`evidence` 带帮助证据的轮次（远程 MCP 工具仅 `chat`）。
  主动消息、记忆抽取、会话摘要与输出纠偏不提供工具。
- 只有供应商原生 `tool_calls` 才算工具请求；正文里写得再像调用也只当文本并被拦下。

## 2. 运营台工具管理 `/ops/bots/tools/`

- 列表列：`display_name (name)`、版本、类型/所属服务、场景、配置状态、实际可用（含原因）、
  最近修改人/时间、操作（编辑 / 启用 / 停用 / 删除）。页面顶部显示全局开关与已验证模型数。
- 配置状态：`draft` 草稿（未审核，不向模型暴露）/ `active` 已启用 / `disabled` 已停用。
- 派生不可用原因（列表“实际可用”列）：
  - 本地：`处理器缺失`（`handler_key` 不在当前部署处理器清单）。
  - 远程：`MCP 总开关关闭` → `所属服务不存在` / `所属服务未审核` / `所属服务已停用` /
    `服务健康异常：<health>`。
- 本地工具可编辑：`handler_key`、名称（新建时）、显示名、描述、输入/输出 JSON Schema、
  场景、`data_scope`、`guidance`、超时秒、结果 token 上限。
- MCP 工具由服务页导入生成，`server` / `remote_tool` / 输入输出 Schema 锁定只读；
  可编辑显示名、描述、场景、`data_scope`、`guidance`、超时、结果 token 上限、缓存 TTL / 旧缓存期。
- 模型可见字段（description / input_schema / output_schema / guidance / scenarios / data_scope）
  变化时 `version` 自动 +1；保存即生效（下一个轮次读到新快照）。
- 启用前校验：本地工具的 Schema 属于网关支持子集；MCP 工具的 Schema 原样透传不校验
  （`output_schema` 可空）；`scenarios` 非空且取值合法、`data_scope` 非空、
  超时与 token 上限 > 0、本地处理器存在、MCP 服务已审核启用。
- 删除是物理删除（页面二次确认），立即 bump 注册表版本；已启动轮次继续用开始时快照，
  下一个轮次起不可见。历史 `BotToolRun` 只保留名称/版本字符串，不受影响。

## 3. 本地处理器清单（代码内插件）

代码位置 `chatapp/bot/agent/tools/handlers/`；处理器只提供可执行函数与可选 `intent` / `normalize`。
工具定义（说明、Schema、场景、限额、状态）在后台录入，**新工具不通过数据迁移注册**。

| handler_key | 场景建议 | 超时 / 结果上限 | 输入与输出要点 |
|---|---|---|---|
| `date_diff` | chat + evidence | 1s / 64 token | `start` / `end`（`YYYY-MM-DD`、`today`、缺年份 `MM-DD`）；输出 `days`、`start`、`end`；服务端按 `BOT_TOOL_TODAY_TIMEZONE` 解析今天 |
| `lunar_calendar` | chat + evidence | 0.5s / 160 token | `mode=solar_to_lunar`（`date`）、`lunar_to_solar`（`lunar_year/lunar_month/lunar_day/is_leap_month`）、`festival_lookup`（`festival` 春节/元宵/端午/七夕/中秋/重阳/腊八/除夕、`year`）；范围 1900-2100 |
| `world_time` | chat + evidence | 0.5s / 80 token | `timezone`（IANA 名）；输出 `local_time`、`utc_offset`、`weekday`；意图识别常见城市别名 |
| `almanac_lookup` | chat | 0.5s / 180 token | `date`（`YYYY-MM-DD` / `today` / `MM-DD`）；输出 `lunar_date`、`yi[]`（≤6）、`ji[]`（≤6）、`chong_sha`；仅供娱乐参考 |
| `bill_split` | chat | 0.5s / 80 token | `total`、`people`（2–20）、可选 `tip_percent`（0–50）；`Decimal` 两位小数 `ROUND_HALF_UP`，输出 `per_person`、`total_with_tip` 并回显输入 |

依赖：`requirements.txt` / `requirements.lock` 已锁定 `lunar-python==1.5.1`（MIT）与 `tzdata`。
上线新处理器后，由超级管理员在 `/ops/bots/tools/` 新建本地工具、选择 `handler_key`、填写
Schema/场景/限额并启用。默认只迁移了 `date_diff`（active）；其余四个处理器部署后需人工录入启用。

## 4. 原生工具能力验证与命令行

```bash
# 查看数据库工具定义（含 draft/disabled 状态）
python manage.py bot_tools list

# 验证默认配置（或指定配置 id）是否支持原生 tool_calls；结果写回 tools_verified
python manage.py bot_tools verify
python manage.py bot_tools verify --config-id 3
```

验证会真的调一次模型网关（发一个 `echo` 探测工具的最小请求），只有返回合法原生
`tool_calls` 才算通过；失败写 `tools_verified=False`。响应路径绝不调验证。

## 5. 网关、多步 ReAct 与结果回填

本地工具由网关（`agent.tools.validate`）独立校验，任何一步失败都**不执行**：
未登记/未启用 → `unknown_tool`；场景不允许 → `scenario_denied`；参数不是对象 →
`invalid_arguments`；禁用字段（账号/绑定/凭据/目的地址/手机号/邮箱等）→ `forbidden_field`；
Schema 校验 → `unknown_field` / `missing_field` / `invalid_type` / `invalid_format` /
`invalid_value`；`intent` / `normalize` 失败按短码拒绝。

MCP 工具只做三项基础校验：① 工具存在（已登记、启用、当前场景允许、参数是对象）；
② 远端 `inputSchema` 的 `required` 字段齐全（含嵌套对象 / `$ref` / `anyOf` / `allOf`）
→ `missing_field`；③ 敏感字段拦截（`FORBIDDEN_FIELDS` 递归检查，如账号 / 凭据 / 手机号 / 邮箱等）
→ `forbidden_field`。**不做类型 / 枚举 / 格式 / 未知字段校验**，通过后参数原样发往 MCP 服务器，
成功与否由服务器返回（`isError: true` 的错误文本作为 `status="error"` 的 `ToolMessage` 原样交给模型，
由模型自行处理或解释）。

- 每次模型响应只接受一个原生调用；并行、嵌套、非法参数不执行。重复调用 ID 或相同工具的
  相同归一参数被拒绝。失败与拒绝也按步骤记账。
- 远程 MCP 工具每轮最多一次调用，成功后剩余工具定义只保留本地工具。
  使用远程结果后的后续模型调用、回填前会复查服务仍审核启用且定义未变；停用后不复用远程结果。
- 增强对话共用 `BOT_TURN_MAX_MODEL_CALLS`（默认 4，范围 1–8），最后一次只允许回答；
  重读和纠偏也占额度。整轮时限与发送预留不变。
- 工具含排队最多 `BOT_TOOL_TIMEOUT_SECONDS`（默认 5 秒）；结果最多
  `BOT_TOOL_RESULT_MAX_TOKENS`（默认 600 token）与工具自身 `max_result_tokens` 取小，超限判失败。
- 固定兜底（仅本地校验失败与传输层失败）：`ambiguous_date` 回澄清；`mcp_rate` 回限流提示；`mcp_denied` 回
  「这个查询现在用不了，稍后再试试吧。」；其余传输类 `mcp_*` 回「这次没能查到可靠的信息，稍后再试试吧。」；
  其余回 `FALLBACK_NOT_COMPUTED`。不泄露参数或内部异常。

## 6. `BotToolRun` 与保留期

| 字段 | 说明 |
|---|---|
| `turn` / `step` | 联合唯一，`step` 从 1 开始逐步递增 |
| `tool_name` / `tool_version` / `policy_version` | 工具与策略版本（当前 `p4.0`） |
| `executor_type` / `server_key` / `cache_hit` / `fallback_type` | 执行器、服务标识、缓存命中与降级方式 |
| `status` | `running` / `succeeded` / `failed` / `rejected` / `timeout` / `unknown` |
| `error_category` | 网关 / 执行器错误短码（固定枚举） |
| `latency_ms` / `queue_ms` / `definition_tokens` / `result_tokens` | 耗时与 token 用量 |

- **不存原始参数和结果**；日志只留追踪 ID、版本、耗时与原因码。
- **原子认领**：执行前先 `create` 一行 `running`；同一 `(turn, step)` 重复投递撞唯一约束 → 不执行。
- 保留 **14 天**（`BOT_TOOL_RETENTION_DAYS`），过期由 `bot_prune_tool_runs` 删除：

```bash
python manage.py bot_prune_tool_runs --dry-run
python manage.py bot_prune_tool_runs --days 30
```

## 7. MCP 服务管理 `/ops/bots/mcp/`

- 列表：`name (key)`、地址、状态（未审核 `draft` / 已审核启用 `active` / 已停用 `disabled`）、
  `health`、最近探测/审核时间、已导入工具数、候选目录 JSON 与摘要、操作。
- 新建/编辑：`key`（创建后不可改）、显示名、`endpoint`（HTTPS 公网）、`credential_ref`
  （可空，必须是 `BOT_MCP_TOKEN_[A-Z0-9_]+` 环境变量名，明文永不进库/表单）、
  协议版本固定 `2025-11-25`、超时毫秒、最大并发。
- 保存校验（与调用前共用 `authorization.target_allowed`）：必须配置 `BOT_MCP_PROXY`、
  HTTPS 公网域名（拒绝内网/回环/保留地址与 IP 直连域名写法）、路径白名单字符、
  端口 443（或省略）、凭据引用格式合规。连接前还会校验 DNS 解析全部为公网单播。
- 修改 `endpoint` / `credential_ref` / `protocol_version` 时：状态退回 `draft`，清空
  `definition_hash` / `last_verified_at` / 候选目录并重置 `health=unknown`，绑定工具自动不可用，
  必须重新探测并审核。
- **探测 / 健康检查**：入队 Celery 任务 `probe_mcp`（仅 `initialize` + `tools/list`，
  不发送用户参数），保存完整候选目录、`candidate_digest`、`health` 与最近探测时间；
  对已审核启用（`status=active`）的服务，目录摘要变化时更新 `definition_hash` 并**自动同步工具**：
  新工具自动导入并启用、已有工具的描述 / Schema 变化时更新并 `version+1`、从目录消失的 active
  工具自动停用并标 `remote_missing`（重新出现时自动恢复；管理员手动停用的不会被自动重新启用）。
  重定向/内网目标/凭据错误自动 `disabled`。
- **审核启用**：提交的摘要必须等于最近一次探测的 `candidate_digest`；远端 Schema 原样透传、
  不做子集校验（允许无 `outputSchema`）；通过后写 `definition_hash`、
  `last_verified_at`、`status=active`、`health=ok`，并**自动导入候选目录里的全部远端工具**为
  `status=active`（默认 `scenarios=["chat"]`、`data_scope=public_mcp:<key>:<remote_tool>`、
  `timeout_seconds=min(5, max(0.1, timeout_ms/1000))`、`max_result_tokens=600`、
  `cache_ttl=0`、`stale_seconds=0`；名称已被占用时用 `<key>_<remote_tool>` 前缀，仍冲突则跳过并记日志；
  迁移遗留的未绑定 `draft` 工具会被接管）。运营台只保留编辑参数 / 停用入口。
- **周期探测与自动同步**：`CELERY_BEAT_SCHEDULE["bot-probe-mcp-servers"]` 调
  `bot.tasks.probe_mcp_servers` 扫所有 `active` 服务，间隔 `BOT_MCP_PROBE_INTERVAL`（默认 600 秒）；
  服务器无常驻 beat 时用 crontab 挂 `python manage.py bot_probe_mcp`（同一个 `operations.probe_all`）。
- **停用**：立即 `status=disabled`，下一个轮次工具不可见；正在执行的远程调用不中断。
- **删除**：二次确认后物理删除服务并级联删除其绑定工具，立即 bump 注册表版本。
- 运行时每次调用前复查：`BOT_MCP_ENABLED=1`、工具仍 active 且版本未变、服务仍
  `status=active`、`definition_hash` 未变且目标合规；调用只做 `initialize` + `tools/call`，
  不再拉取 `tools/list`、不比对目录摘要；凭据错误/目标违规/协议错误仍自动停用服务。

命令行（主入口仍是运营台，命令行用于脚本/排障）：

```bash
python manage.py bot_mcp list
python manage.py bot_mcp add --key weather --name 天气 --endpoint https://mcp.example.org/mcp
python manage.py bot_mcp discover --server calendar   # 输出候选目录与摘要
python manage.py bot_mcp approve --server calendar --digest <摘要>
python manage.py bot_mcp health --server calendar
python manage.py bot_mcp disable --server calendar
python manage.py bot_mcp delete --server calendar
```

## 8. 环境变量与安全边界

保留：

- `BOT_MCP_ENABLED`（总开关，默认 0）
- `BOT_MCP_PROXY`（出口代理，为空时所有外呼被拒）
- `BOT_MCP_TIMEOUT_SECONDS`（默认 3）
- `BOT_MCP_MAX_RESPONSE_BYTES`（常量 65536）
- `BOT_MCP_CACHE_ENABLED`（默认 1）、`BOT_MCP_FAILURE_THRESHOLD`（5）、
  `BOT_MCP_COOLDOWN_SECONDS`（60）、`BOT_MCP_USER_RATE`（10）
- `BOT_MCP_PROBE_INTERVAL`（周期探测秒数，默认 600）
- `BOT_MCP_TOKEN_*`（具体服务凭据，由后台 `credential_ref` 引用；明文不落库/不回显）

已删除：`BOT_MCP_ENDPOINTS`、`BOT_MCP_CALENDAR_ENDPOINT`、`BOT_MCP_CALENDAR_CREDENTIAL_REF`
及任何按供应商命名的端点/凭据变量；服务地址与凭据引用一律在后台维护。

安全口径：
- 管理员即审批人：只有 `bot.manage_tools` 可写工具/服务，写操作 POST + CSRF + `_audit`。
- 参数基础校验 + 透传：MCP 工具只查工具存在、远端 `inputSchema` 的 `required` 字段齐全、
  `FORBIDDEN_FIELDS` 递归拦截；不校验类型 / 枚举 / 格式 / 未知字段，通过后参数原样发往 MCP 服务器；
  本地工具仍保留原校验。管理员应只注册可信 MCP 服务商并审核其 Schema。
- 结果透传：`structuredContent` 优先序列化为 JSON，否则拼接 `content` 中的 text 块，其余按 JSON
  给出；`isError: true` 作为 `status="error"` 的 `ToolMessage` 原样交给模型；不做 `output_schema`
  校验与输入回显校验。禁止服务端主动请求（sampling 等）与提示词进入 system；
  日志与 `BotToolRun` 不存参数/结果。
- 旧缓存降级：仅 `public_` 数据范围可缓存；新鲜期 `cache_ttl` + 旧缓存期 `stale_seconds`，
  降级使用通用固定模板「暂时查不到最新信息。按 {UTC 时间} 的缓存结果为准，请以最新公告为准。」，
  不拼接远端自由文本。
- 用户侧 MCP 授权接口与空状态兼容层已在 v1.0.32 发版后删除（`/api/v1/bots/mcp*` 不再存在）；
  `BotMcpGrant` / `BotMcpRequest` 表与授权字段已由迁移 0016 删除。

## 9. 故障隔离、缓存与指标

- 网络和工具总耗时受本轮剩余预算、工具限额、服务限额与 `BOT_MCP_TIMEOUT_SECONDS` 共同约束；
  连接超时 1 秒，单个协议响应最多 64 KiB，工具结果再受 token 限额约束。
- Redis 按用户每分钟限 10 次、按服务默认并发 2 次；连续 5 次服务故障熔断 60 秒，
  半开仅允许一个探测调用；Redis 故障时禁止外呼（`mcp_redis`）。限流、`mcp_denied`
  不计服务故障；服务器返回 `isError: true` 不再算调用失败（`BotToolRun` 记成功，错误文本交给模型）。
- 缓存键为 `[definition_hash, tool_name, version, arguments]`，只对 `public_` 数据范围开启；
  停用服务后不读缓存。
- 指标：`bot_tool_total{tool,result}`、`bot_tool_seconds{tool,result}`、
  `bot_tool_queue_seconds{tool}`、`bot_mcp_seconds{server,status}`、`bot_mcp_events_total{server,event}`
  （`cache_hit` / `stale_cache` / `mcp_open` / `mcp_rate` / `mcp_busy` / `fixed`）。
- `bot.test_mcp` 使用 HTTP 模拟服务与实际 Redis/MySQL；本地按项目入口跑 `scripts/verify.sh backend`，
  无需供应商凭据。

## 10. 排障对照

| 现象 | 先看 |
|---|---|
| 模型一直不调工具 | `BOT_AGENT_ENABLED` / `BotBinding.agent_enabled` / `tools_verified` / 工具 `status` |
| 工具列表显示不可用 | “实际可用”列原因；MCP 服务状态、`health`、`BOT_MCP_ENABLED`、代理与凭据引用 |
| 工具被拒（`rejected`） | `BotToolRun.error_category`：`intent_mismatch` / `ambiguous_date` / `mcp_denied` / `tools_unavailable` |
| 远程工具突然消失 | 服务是否 `disabled`、`health` 异常、是否刚改了 endpoint/凭据；远端目录变化不再自动停用 |
| 工具超时 | `bot_tool_seconds` / `queue_ms`；`BOT_TOOL_TIMEOUT_SECONDS`、`BOT_MCP_TIMEOUT_SECONDS` 与服务 `timeout_ms` |
| 用户只收到固定兜底 | 工具失败 / 协议错误 / 额度用尽都会回固定文案；看日志 `reason=` |

## 11. 工具与 MCP 专项评测（P1-D，模拟与真实分表）

评测入口统一在 `/ops/bots/evaluations/`（需要 `bot.view_eval` 查看、`bot.run_eval` 发起）：
新建任务时选择「工具专项 · 本地工具矩阵与多步组合（模拟）」「MCP 专项 · 缓存 / 故障隔离 /
拒绝与降级（模拟）」或「MCP 真实只读小样本（需已审核服务；未配置记未测）」。专项运行走
评测专用队列与隔离子进程（与对话测评同一套快照、预算、取消与匿名结果底座），结果按
`suite` 分表，不混入对话测评，也不生成盲评载荷。

**模拟场景（不需要真实供应商凭据）**
- 本地工具矩阵：`date_diff` / `bill_split` / `world_time` / `lunar_calendar` /
  `almanac_lookup` 每个处理器覆盖正例、缺参、越界 / 非法值、无需调用（意图拒绝）、停用
  五项；断言「实际可见工具」与网关 / 执行结果，未启用的工具不会判成模型选错。
- 多步组合：两次独立计算、先查再算各自使用自己的参数与结果；第二步失败时保留第一步结果
  并用固定兜底、不编造；达到模型调用预算后停止且不超工具外呼。
- MCP 可控假服务（进程内 `httpx.MockTransport`，走真实 MCP 客户端 / 网关 / 执行器 /
  Redis 隔离与缓存代码）：同一公开参数第二次命中缓存不重复外呼；停用服务后拒绝且不消费
  旧缓存；返回期间服务状态变化时结果不被接受；超时、并发满、限流、熔断与半开恢复、Redis
  不可用分别归类到服务；凭据缺失 / 重定向 / 定义漂移自动停用服务；超大响应、服务端回调
  按协议 / 大小限制拒绝；远端 `isError: true` 原样交给模型判定。

**真实只读小样本**
- 只选择 `status=active` 且通过审核校验的 MCP 服务与一个已启用只读工具；`BOT_MCP_ENABLED`
  未开启或没有已审核服务时，唯一用例记「未测」，不发起外呼、不伪造通过。
- 只使用合成公开参数（按工具 `inputSchema` 的必填字段取枚举首值 / 公开日期 / 合成公开
  字符串；无法安全合成时记「未测」），默认单次最多一次外呼（`BOT_TOOL_EVAL_REAL_MAX_CALLS`
  默认 1），绝不传真实用户对话、记忆或密钥。
- 调用前后比对注册表版本与服务状态；凭据 / 目标 / 定义漂移等策略拒绝会按既有策略自动
  停用服务，该停用不在回滚事务内保留。报告只记服务键、工具名 / 版本、外呼次数、耗时、
  错误类别与注册表是否变化，不含参数、响应体或密钥；任何意外外发立即停用服务并保留匿名
  失败记录。

**运行与排障**
- 模拟与真实场景的回归：`python manage.py test bot.test_tool_eval`；完整门禁仍是
  `scripts/verify.sh backend`。
- 专项任务失败时先看详情页每行的失败断言 id 与路径标记（`kind` / `registry_revision_changed`
  / `error_category` 等受控短码）；真实服务失败优先核对服务审核状态、凭据环境变量、
  `BOT_MCP_PROXY` 与远端定义是否变化，不要通过加参数日志或回显响应体来排障。
