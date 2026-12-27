---
状态: 生效中
复核: 每次改工具登记表 / 工具网关 / date_diff 口径时
---

# 搭子内置工具(date_diff)运维手册

本手册介绍原生工具调用能力验证、工具登记表与网关、
内置纯函数 `date_diff`、单调用与结果回填、`BotToolRun` 执行记录与保留期,
以及方案 C 的复合任务(产品帮助 + 日期差,`BOT_COMPOUND_TASKS`)。
设计口径见 [spec §5 / §7.1 / §7.2 / §8](../superpowers/specs/2026-12-22-bot-agent-design.md);
复合任务见 `chatapp/bot/agent/compound.py` 与 `chatapp/bot/agent/nodes/compound.py`。

> 默认只开放内置 `date_diff`。MCP 只读契约及模拟验证见文末。LangChain `StructuredTool` 提供工具定义，
> LangGraph 的 `gate_tool` 和 `run_tool` 负责审批与执行。实现见 `chatapp/bot/agent/tools/`。

## 1. 开关与生效条件

工具只在**三个条件同时成立**时才向模型提供(任一不成立 = 行为与今天等价,普通对话 + RAG):

| 条件 | 来源 | 默认 |
|---|---|---|
| 增强总开关 | `BOT_AGENT_ENABLED=1` | 关 |
| 按绑定灰度 | `BotBinding.agent_enabled=True` | 关 |
| 模型已通过原生工具能力验证 | `BotModelConfig.tools_verified=True` | 关 |

- `tools_verified` 只由 `bot_tools verify` 写入;模型配置换模型会新建一行(仍是 False)。
- 允许场景只有两个:普通轮次 `chat`,以及方案 C 复合任务的独立日期子任务 `date_subtask`
  (仅 `BOT_COMPOUND_TASKS=1` 时进入)。主动消息、记忆抽取、会话摘要、输出纠偏都不给工具;
  带引用纪律时也不会给;复合任务的帮助子任务也不带工具。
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
`data_scope` / `executor_type` / `timeout_seconds` / `max_result_tokens` / `executor` / `intent` /
`clause_check` / `extract` / `guidance` / `normalize`。
模型只看到**筛选后的** `name`、`description`、`parameters`(执行器、数据范围不发给模型)。

网关(`agent.tools.validate`)独立校验,任何一步失败都**不执行**:

1. 未登记 → `unknown_tool`;
2. 场景不允许 → `scenario_denied`;
3. 参数不是对象 → `invalid_arguments`;
4. 禁用字段(账号 / 绑定 / 凭据 / 目的地址,如 `user_id` / `binding_id` / `token` /
   `target_url` / `phone`)→ `forbidden_field`;
5. Schema 校验:`unknown_field` / `missing_field` / `invalid_type` / `invalid_format` /
   `invalid_value`(未知字段由 `additionalProperties: false` 拦);
6. 用户原始意图(`intent`):不是日期差问题 → `intent_mismatch`;日期对不上原话 →
   `ambiguous_date`(模型自己猜一个原话里没有的年份、「去年 / 明年」等相对年份词都算对不上);
7. 复合日期子句(`clause_check`,只在 `date_subtask` 带日期子句时):参数还必须同时匹配已验证的
   日期子句(防止拿产品子句里的数字 / 日期过 `_date_grounded`),并且两个日期要有明确起止
   关系(缺「到 / 至」等 → `ambiguous_date`);
8. 参数归一(`normalize`,只对登记了该钩子的工具):缺年份的 `MM-DD` 按原话里的 4 位年份
   (没有就用今天之后最近的该月日)解析成 `YYYY-MM-DD`,再交给执行器;年份沿用不唯一或原话
   带相对年份词 → `ambiguous_date`,不执行。

## 4. `date_diff` 口径

| 项 | 口径 |
|---|---|
| 输入 | `{"start": <日期>, "end": <日期>}`;必须是 `YYYY-MM-DD`、字面量 `today` 或缺年份的 `MM-DD`(如 `05-20`) |
| 「今天」 | 服务端按 `BOT_TOOL_TODAY_TIMEZONE`(默认 `Asia/Shanghai`)解析,不读定位 / 设备时区 / 日历 |
| 表达式 | 不接受(`today+1`、`下个月`、`2027/05/01` 一律 `invalid_format`) |
| 日期范围 | 1900-01-01 ~ 2100-12-31;非法日期(如 `2027-02-29`)拒绝;非法月日(如 `02-30`)→ `invalid_value` |
| 缺年份月日 | 服务端确定性解析:原话 / 同次参数里有 4 位年份 → 沿用该年(如「2027年5月1日到5月20日」的 `05-20` → `2027-05-20`);否则 → 今天之后最近的该月日(今天当天算今天;2026-12-26 的 `05-20` → `2027-05-20`)。不反问、模型不自己补年份 |
| 输出 | `{"days": N, "start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}`:`N = end - start`(可为负),`start` / `end` 是实际解析用的两个日期 |
| 歧义 | 原话对不上(模型自己猜原话里没有的年份)、原话带「去年 / 明年 / 前年 / 后年 / 今年」等相对年份词而参数没给具体年份 → 拒绝(`ambiguous_date`)并回固定澄清,不猜 |
| 意图 | 必须是日期差问法(相差 / 差几天 / 还有几天 / 隔几天…)+ 日期线索 |

`大模型只能看到工具说明与参数 Schema`;今天的日期写在工具纪律里,由服务端给出。prompt 里给
模型看的缺年份写法就是 `MM-DD`(如 `05-20`),由服务端负责解析;工具结果里的 `start` / `end`
带着实际用的日期,答复凭它说清年份。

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

## 9. 复合任务(方案 C:产品帮助 + 日期差)

默认关;开关 `BOT_COMPOUND_TASKS=1`(`os.getenv("BOT_COMPOUND_TASKS", "0") == "1"`),
关着时所有路径与今天完全等价,回退 = 关开关或回退后端 SHA。

- **只认本地白名单**:不调模型、不做模型改写授权。原文要能切成恰好两个独立子句 / 明确问句
  (标点或「顺便 / 另外 / 还有 / 再帮我」等连接词),两段各自像独立问句、不含依赖句;
  一段是产品帮助意图(沿用 `knowledge.is_product_question` 词面),另一段是日期差意图
  (沿用 `date_diff` 词面 + 至少两个日期表达)。路由结果保存两个子句在原文的区间与原文。
- **不拆的反例**:「关掉记忆多少天后会自动清空?」(产品规则)、「从我注册到今天几天?」
  (缺起始日期 / 要读账号资料)、只有日期 / 只有帮助 / 普通闲聊 / 只有连接词 /
  前后依赖句 → 留在原图。
- **帮助子任务**:只用产品子句做最小查询(沿用已发布版本、冲突判断、短编号与引用);
  无证据只给该项固定提示(`knowledge.fallback_reply`),不短路整轮;只在有证据且预算允许时调模型。
  消息数组独立,不带工具定义、工具调用消息或结果。
- **日期子任务**:独立专用场景 `date_subtask`(不标 `chat`),消息里只有受控策略、当日日期与
  时区、工具 Schema 与日期子句,**不带**帮助片段、私人记忆、会话摘要与用户画像。
  网关仍校验完整原始输入,并要求参数同时匹配已验证的日期子句(`clause_check`)。
- **确定性汇合**:帮助项必须过引用校验;日期项只由服务端从**成功**的工具结果渲染
  (正负方向照实写,`today` 沿用 `BOT_TOOL_TODAY_TIMEZONE`),例如:
  `2026-12-24` → `2027-01-01`,`days=8` → 「从 2026 年 12 月 24 日到 2027 年 1 月 1 日，相差 8 天。」。
  按原问题顺序拼接,帮助引用紧随帮助结论,日期项不附帮助出处。
- **预算与账本**:整轮共享同一预算与截止时间,`BOT_TURN_MAX_MODEL_CALLS` 默认 2 次模型请求
  (先日期子任务、后帮助子任务),不为复合路径增加第三次;日期工具成功即转入汇合准备,
  跳过原图「回填 ToolMessage 再调一次模型」的第二次日期生成。`BotToolRun` 的 `(turn, step)`
  原子认领与唯一约束保留,重复投递不重复执行;帮助自曝命中不发起第三次请求。
- **分项失败口径**:

| 注入的故障 | 预期结果 |
|---|---|
| 帮助无证据,日期正确 | 帮助项固定提示 + 日期答案,日期不附帮助出处 |
| 日期缺年份(原话没说年份,如「今天到 5 月 20 日」) | 不追问:按今天之后最近的该月日解析后执行 1 次,帮助照答 |
| 原话带相对年份词 / 模型猜年份 | 回答帮助,再问哪一年,工具执行 0 次 |
| 工具未验证 / 超时 / 拒绝 | 不输出猜测天数;有合格证据时保留帮助回答 |
| 第二次请求后需要纠偏 | 不增加第三次请求;保留日期项,帮助项换固定安全句 |
| 知识版本变化 | 丢弃失效帮助与引用,预算允许时重查;不再执行工具 |
| 解绑 / 记忆版本变化 | 整轮走原 `commit_check`,stale,不发送部分结果 |
| 前后依赖 / 缺必要信息 | 不进复合路径(原图或澄清),禁止猜值 |

- **日志**:只留路由 / 分项状态枚举与原因码,不记录提示全文、私人记忆、检索原文、工具参数与结果。

## 10. MCP 只读客户端（P3.1–P3.4）

当前只有 `holiday_lookup` 本地契约和模拟服务，没有配置真实供应商。默认
`BOT_MCP_ENABLED=0`，无白名单、无出口代理或无授权时都不向模型提供该工具。
用户侧见[授权接口](../api/bot.md)，供应商及复合任务见[统一待办 §7.2](../backlog/2026-11-03-todo.md)。

持有 `bot.manage_model` 权限的运营人员可从模型配置进入 `/ops/bots/mcp/`。
后台检查由 bot 队列执行。命令行可用 `python manage.py bot_mcp discover` 查看候选目录，
核对服务身份、字段和用途后用 `python manage.py bot_mcp approve --digest <目录摘要>` 启用。
`python manage.py bot_mcp health` 只握手并复查定义，`python manage.py bot_mcp disable` 立即停用。
服务地址或审核定义变化会使旧授权失效。

轮次进入 `consent` 后释放 worker，五分钟内可决定。Celery beat 每分钟补投漏排的恢复任务并关闭过期申请。
更新任务后重启 bot worker 与 beat。按服务查看 `bot_mcp_seconds` 和 `bot_mcp_events_total`，
其中 `cache_hit` 表示缓存命中，`mcp_open` 表示熔断拦截，`mcp_rate` 和 `mcp_busy` 表示限流，
`fixed` 和 `stale_cache` 分别表示固定回复和旧缓存降级。

### 10.1 服务与授权

1. 模型仍须通过原生工具验证，绑定须开启增强。仅普通用户聊天可用，每轮最多一次。
   目前白名单条目 `calendar` 由 `BOT_MCP_CALENDAR_ENDPOINT` 和
   `BOT_MCP_CALENDAR_CREDENTIAL_REF` 定义，须与 `BotMcpServer` 完全一致。
   凭据引用为空或专用的 `BOT_MCP_TOKEN_*` 环境变量名，不接受用户令牌。
2. 真实出站前须配置 `BOT_MCP_PROXY`，代理须限制最终连接地址、主机和端口。
   worker 在连接前检查 HTTPS 路径和 DNS 结果，禁用跳转、环境代理及隐式重试。
   每次新建 Streamable HTTP 会话，按 2025-11-25 协商，只接受工具能力。
   客户端用 Python MCP SDK 校验协议对象，受限传输层仅处理单个 JSON 响应或 SSE 中的目标事件。
3. 服务需启用且有审核时间。按远端工具名索引完整原始定义，以
   `authorization.digest(catalog)` 计算已审核目录摘要。每次未命中缓存时，
   先 `initialize`、`notifications/initialized`、`tools/list`，再核对摘要及输入输出
   Schema。定义漂移、重定向、凭据拒绝时暂停该服务，复核后才能再开。
4. `BotMcpGrant` 按绑定、服务、工具、数据范围版本授权。持续授权不指定轮次。
   单次授权还须保存轮次与 `authorization.digest(已确认参数)`，认领执行时原子消费。
   拒绝、过期、撤销或版本变化时不读取缓存或外呼。撤销后在途请求无法追回，回填、
   首发及每次 IM 重试都复查权限。不要复活已撤销记录。
5. 当前仅允许用户明确给出的中国大陆地区代码与完整日期。只采纳与请求匹配的
   `region`、`date`、布尔值 `is_holiday`。不采纳远端自由文本、资源链接或反向请求。
   后端无写工具，不在 HTTP 响应路径发起外部请求。

### 10.2 故障隔离与复验

- 默认网络和工具总耗时受本轮剩余预算、工具限额、服务限额和 `BOT_MCP_TIMEOUT_SECONDS`
  （默认 3 秒）共同约束。连接超时 1 秒，单个协议响应最多 64 KiB，工具结果再受 token 限额约束。
- Redis 按用户每分钟限 10 次，按服务默认并发 2 次。连续 5 次服务故障熔断 60 秒，
  半开仅允许一个探测调用。Redis 故障时禁止外呼。限流、拒绝和撤销不计作服务故障。
- `BOT_MCP_CACHE_ENABLED` 默认开启。已审核的公开日历结果可缓存 24 小时；之后最多再保留
  24 小时，仅在临时故障、超时、忙碌或熔断时使用，并固定显示缓存时间。
  无可靠数据时回固定提示，不切换到其他供应商，不把 MCP 故障记成模型离线。
- `BotToolRun` 记录执行器、服务标识、授权版本、缓存命中、降级方式和错误类别。
  `BotTurn.mcp_claimed` 保留到轮次删除，防止审计到期后重复外呼。停用时关闭对应服务，
  或关闭总开关并重启 worker。已发送给第三方的数据无法撤回。
- `bot.test_mcp` 使用 HTTP 模拟服务与实际 Redis/MySQL。按项目入口运行
  `scripts/verify.sh backend`，无需填写供应商凭据。
