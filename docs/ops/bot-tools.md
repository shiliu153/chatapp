---
状态: 生效中
复核: 每次改工具登记表 / 工具网关 / date_diff 口径时
---

# 搭子内置工具(date_diff)运维手册

本手册介绍原生工具调用能力验证、工具登记表与网关、
内置纯函数 `date_diff`、单调用与结果回填、`BotToolRun` 执行记录与保留期。
设计口径见 [spec §5 / §7.1 / §7.2 / §8](../superpowers/specs/2026-12-22-bot-agent-design.md)。

> 当前只开放内置 `date_diff`。LangChain `StructuredTool` 提供工具定义，
> LangGraph 的 `gate_tool` 和 `run_tool` 负责审批与执行。实现见 `chatapp/bot/agent/tools/`。

## 1. 开关与生效条件

工具只在**三个条件同时成立**时才向模型提供(任一不成立 = 行为与今天等价,普通对话 + RAG):

| 条件 | 来源 | 默认 |
|---|---|---|
| 增强总开关 | `BOT_AGENT_ENABLED=1` | 关 |
| 按绑定灰度 | `BotBinding.agent_enabled=True` | 关 |
| 模型已通过原生工具能力验证 | `BotModelConfig.tools_verified=True` | 关 |

- `tools_verified` 只由 `bot_tools verify` 写入;模型配置换模型会新建一行(仍是 False)。
- 允许场景只有 `chat`(正常轮次):带知识证据的产品问答、主动消息、记忆抽取、会话摘要、
  输出纠偏都不给工具;带引用纪律时也不会给。
- **没有**「从自然语言 / Markdown 代码块 / 宽松 JSON 里抠命令」这回事:只有供应商原生的
  `tool_calls` 字段才算工具请求;正文里写得再像调用也只当文本(并拦下不让它变气泡)。

## 2. 原生工具能力验证

```bash
# 看内置工具登记表(名称 / 版本 / 场景 / 超时 / token 上限 / 数据范围)
python manage.py bot_tools list

# 验证默认配置(或指定配置 id)是否支持原生 tool_calls;结果写回 tools_verified
python manage.py bot_tools verify
python manage.py bot_tools verify --config-id 3
```

验证会真的调一次模型网关:发一个 `echo` 探测工具的最小请求,只有返回一个合法的原生
`tool_calls` 才算通过。**失败就把 `tools_verified` 写 False**(保留普通对话与 RAG)。
响应路径绝不调验证 —— 它只在运维命令 / 后台任务里跑。

## 3. 工具登记与网关

每个工具在 `registry.py` 登记，字段包括 `name` / `version` / `description` / 输入输出 JSON Schema / `scenarios` /
`data_scope` / `auth` / `timeout_seconds` / `max_result_tokens` / `executor` / `intent`。
模型只看到**筛选后的** `name`、`description`、`parameters`(执行器、数据范围不发给模型)。

网关(`agent.tools.validate`)独立校验,任何一步失败都**不执行**:

1. 未登记 → `unknown_tool`;
2. 场景不允许 → `scenario_denied`;
3. 参数不是对象 → `invalid_arguments`;
4. 禁用字段(账号 / 绑定 / 凭据 / 目的地址,如 `user_id` / `binding_id` / `token` /
   `target_url` / `phone`)→ `forbidden_field`;
5. Schema 校验:`unknown_field` / `missing_field` / `invalid_type` / `invalid_format` /
   `invalid_value`(未知字段由 `additionalProperties: false` 拦);
6. 用户原始意图(`intent`):不是日期差问题 → `intent_mismatch`;日期缺年份 / 对不上原话 →
   `ambiguous_date`。

## 4. `date_diff` 口径

| 项 | 口径 |
|---|---|
| 输入 | `{"start": <日期>, "end": <日期>}`;必须是 `YYYY-MM-DD` 或字面量 `today` |
| 「今天」 | 服务端按 `BOT_TOOL_TODAY_TIMEZONE`(默认 `Asia/Shanghai`)解析,不读定位 / 设备时区 / 日历 |
| 表达式 | 不接受(`today+1`、`下个月`、`2027/05/01` 一律 `invalid_format`) |
| 日期范围 | 1900-01-01 ~ 2100-12-31;非法日期(如 `2027-02-29`)拒绝 |
| 输出 | `{"days": N}`,其中 `N = end - start`(可为负) |
| 歧义 | 原话缺年份(如「今天到 5 月 20 日还差几天」)→ 拒绝并回「先问哪一年」,不猜 |
| 意图 | 必须是日期差问法(相差 / 差几天 / 还有几天 / 隔几天…)+ 日期线索 |

`大模型只能看到工具说明与参数 Schema`;今天的日期写在工具纪律里,由服务端给出。

## 5. 单调用、结果回填与固定兜底

- 每轮**只接受一个**调用;并行 / 多个 / 嵌套 / `arguments` 不是合法 JSON 均判协议错误
  (`protocol_error`),不执行任何工具。
- 结果通过 `ToolMessage` 按原调用 ID 回填给模型后**关闭工具**(第二次请求不带 `tools`),模型只组织最终答复;
  最终输出仍走原有输出过滤(自曝命中照旧重生成 / 安全句)。
- 工具失败 / 被拒 / 协议错误 / 重复投递:只发**固定兜底文案**,不编造成功,不把工具名、
  参数或内部错误当气泡。文案见 `chatapp/bot/agent/tools/registry.py::FALLBACK_*`。
- 单轮生成阶段最多两次模型请求(第一次提议工具、第二次总结),沿用 `BOT_TURN_MAX_MODEL_CALLS`;
  额度用尽回安全提示,不再调模型。
- 工具**含排队**最多 `BOT_TOOL_TIMEOUT_SECONDS`(默认 5 秒);结果最多
  `BOT_TOOL_RESULT_MAX_TOKENS`(默认 600 token),超限判失败不发。
- 发送失败重试优先复用已过滤正文(先查权限快照与知识版本);**禁止自动重跑外部工具**。

## 6. `BotToolRun` 与去重

| 字段 | 说明 |
|---|---|
| `turn` / `step` | 联合唯一;首期每轮一个步骤(`step=1`) |
| `tool_name` / `tool_version` / `policy_version` | 工具与策略版本(`tools.POLICY_VERSION`) |
| `status` | `running` / `succeeded` / `failed` / `rejected` / `timeout` / `unknown` |
| `error_category` | 网关 / 执行器错误短码(固定枚举) |
| `latency_ms` / `queue_ms` | 执行耗时与排队时长 |
| `definition_tokens` / `result_tokens` | 工具定义与结果的估算 token 用量 |

- **不存原始参数和结果**;日志也只留追踪 ID、版本、耗时与原因码。
- **原子认领**:执行前先 `create` 一行 `running`;同一 `(turn, step)` 再投递时 `create`
  撞唯一约束 → 不执行(运行中 / 结果未知 / 已成功都算重复投递),给明确失败提示。
  进程丢失留下的 `running` 行不自动重试。
- 保留 **14 天**(`BOT_TOOL_RETENTION_DAYS`),过期由 `bot_prune_tool_runs` 删除;
  账号注销经 `BotToolRun → BotTurn → BotSession → BotBinding → User` 级联清理。

```bash
python manage.py bot_prune_tool_runs --dry-run
python manage.py bot_prune_tool_runs
python manage.py bot_prune_tool_runs --days 30
```

## 7. 指标与日志

| 指标 | 回答什么 |
|---|---|
| `bot_tool_total{tool,result}` | 工具成功 / 拒绝 / 失败 / 超时 / 重复投递 / 协议错误 |
| `bot_tool_seconds{tool,result}` | 工具执行耗时(秒) |
| `bot_tool_queue_seconds{tool}` | 从网关收到到开始执行的排队时长(秒) |

标签只取登记表里的工具名与固定结果枚举,不把模型自由生成的名字或错误文本当标签。
**日志禁止**提示全文、私人记忆、调用参数、密钥与异常响应体。

## 8. 排障对照

| 现象 | 先看 |
|---|---|
| 模型一直不调工具 | `BOT_AGENT_ENABLED` / `BotBinding.agent_enabled` / `tools_verified` 是否都开 |
| 工具被拒(`rejected`) | `BotToolRun.error_category`:多半是 `intent_mismatch` 或 `ambiguous_date` |
| 工具超时(`timeout`) | `bot_tool_seconds` / `queue_ms`;`BOT_TOOL_TIMEOUT_SECONDS` 与执行器 |
| 重复投递没再执行 | 预期行为:看 `(turn, step)` 有没有旧行(状态可能是 `running`/`failed`) |
| 用户只收到「没算出来」 | 工具失败 / 协议错误 / 额度用尽都会回固定兜底;看日志 `reason=` |

真实模型的原生工具调用能力验证结果需要人白名单跑 `bot_tools verify`,不作文档内的常驻结论。
