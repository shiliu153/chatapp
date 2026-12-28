# 搭子工具注册表与 MCP 架构重构设计

> **评审稿 · 2026-12-28**。本稿把工具与 MCP 服务的登记从代码搬到数据库和运营台，并登记 P0/P1 生活类工具。
> 关联：[搭子扩展设计](2026-12-22-bot-agent-design.md)、[工具运维手册](../../ops/bot-tools.md)、[统一待办 §7.2](../../backlog/2026-11-03-todo.md)。
>
> **2026-12-28 修订（MCP 基础校验 + 透传）**：用户决定按主流 MCP 客户端方式实现——
> MCP 工具保留三项基础校验：① 工具存在（登记 / 启用 / 场景允许 / 参数是对象）；
> ② 远端 `inputSchema` 的 `required` 字段齐全（含嵌套对象、`$ref`、`anyOf` / `allOf`，缺失判 `missing_field`）；
> ③ 敏感字段拦截（`FORBIDDEN_FIELDS` 递归检查，命中判 `forbidden_field`）。
> 不做类型 / 枚举 / 格式 / 未知字段校验与输出 Schema 二次校验；远端 `inputSchema` 原样透传给模型，
> 参数原样转发 `tools/call`，`content` / `structuredContent` 与 `isError` 原样回填给模型
> （`isError: true` 记为错误状态的 ToolMessage）；目录摘要变化只记录提示不自动停用；
> 每次调用只做 `initialize` + `tools/call`，不再拉取 `tools/list` 比对摘要。
> **2026-12-28 追加（自动加载）**：审核启用时自动把候选目录里的全部远端工具导入为 `active`
> （默认 `scenarios=["chat"]`、`data_scope=public_mcp:<key>:<remote>`、超时 1~5 秒、`max_result_tokens=600`、
> 不缓存）；`probe` 对 `active` 服务自动同步工具（新工具自动加入、描述 / Schema 变化更新并 `version+1`、
> 消失的 active 工具自动停用并标 `remote_missing`，重新出现时自动恢复；手动停用的不自动恢复）。
> 新增周期任务 `bot.tasks.probe_mcp_servers`（beat 键 `bot-probe-mcp-servers`，间隔
> `BOT_MCP_PROBE_INTERVAL` 默认 600 秒；无常驻 beat 时用 `manage.py bot_probe_mcp` 挂 cron）。
> 传输层防护（HTTPS 公网、代理、禁重定向、超时、64 KiB 响应上限、限流/并发/熔断、凭据引用、管理员审批）保留。
> 本地工具仍走原有网关校验与输出校验。以下 §6.2–§6.4 与本节冲突处以本节为准。

## 0. 决策记录（2026-12-28 用户确认）

1. **本地工具的执行逻辑仍写代码**：数据库只保存工具定义（Schema、说明、场景、超时、限额、状态等），不执行数据库里的任意代码。本地工具通过代码内“处理器插件”提供执行函数，后台按 `handler_key` 选用。
2. **MCP 调用不再需要用户确认**：MCP 只是搭子的工具扩展，是否接通由管理员审核决定；不向用户弹授权卡、不要按用户授权表。MCP 工具只做基础校验（工具存在、必填字段齐全、敏感字段拦截）后原样转发（见文首修订），本地工具仍由工具 Schema 约束。
3. **权限**：新增权限点 `bot.manage_tools`。现有后台账号即 Django 超级管理员，天然拥有；普通运营账号不授予，工具/MCP 管理页对其 403。
4. **物理删除**：工具与 MCP 服务都可以物理删除（带二次确认）；删除立即从工具注册表移除，下一个轮次生效。历史 `BotToolRun` 只存名称/版本字符串，不受影响。

## 1. 目标与非目标

### 1.1 目标

- 工具定义与启停不再在 Python 里 `register(ToolSpec(...))` 硬编码；新增、修改、删除、启用、停用全部在运营台完成，由超级管理员控制。
- MCP 服务不再写死在 `settings.BOT_MCP_ENDPOINTS` 与 `calendar` 常量里；后台可新增/修改/删除 MCP 服务，探测目录、导入远端工具、审核启用全部在后台完成。
- 后台明确显示每个工具、每个 MCP 服务的配置状态、实际可用状态和不可用原因。
- 提供一个 `ToolRegistry` 注册类，封装工具的增删改与运行时读取。
- 在注册表上登记 P0/P1 生活类工具（清单见 §8、§9）。

### 1.2 非目标

- 不实现具体天气/汇率的第三方供应商接入或自托管 MCP 适配服务（属于部署与供应商选型，另案处理）；本稿只定义后台可接入任意符合协议的 MCP 服务，以及要登记的工具契约。
- 不做写操作类工具（记日程、发消息、改账号），不做提醒推送。
- 不改变现有本地工具的网关校验、模型原生 `tool_calls`、单轮最多一次远程调用、结果回填、输出过滤等口径。
- 不改变 `bot/mcp/client.py` 的协议约束（2025-11-25、Streamable HTTP、禁重定向、响应限长、`structuredContent` 严格比对）。

## 2. 角色与术语（MCP 请求由谁发出）

- **App / Web**：我们自己的客户端。只调用后端 `/api/v1/bots/*` 的普通 REST 接口；**不访问任何 MCP 服务**。
- **后端 Celery worker**：在 MCP 协议里是 **MCP Client**。`chatapp/bot/mcp/client.py` 运行在 worker 中，经 `BOT_MCP_PROXY` 出口代理向 MCP Server 的 HTTPS 地址发 `initialize / tools/list / tools/call`。工具执行在状态图的 `run_tool` 节点。
- **MCP Server**：远端只读服务（可以是自托管适配服务），持有上游天气/汇率/节假日数据源与供应商密钥。

因此“客户端发 HTTPS”指 **我们的后端 worker 发 HTTPS**，不是手机 App 直连。

## 3. 总体架构

```text
运营台（超级管理员，权限 bot.manage_tools）
   ├─ 工具管理：BotTool 增删改 / 启停 / 状态
   └─ MCP 服务管理：BotMcpServer 增删改 / 探测 / 导入工具 / 审核启用 / 停用
                    │
                    ▼
            MySQL：BotTool / BotMcpServer / BotToolRegistryState
                    │  （版本号变化才重建进程内快照）
                    ▼
   Celery worker：ToolRegistry.snapshot()
       ├─ 本地工具：DB 定义 + 代码处理器插件(handler_key)
       └─ MCP 工具：DB 定义 + 已审核 BotMcpServer
                    │
         状态图 compose → call_model → gate_tool → run_tool → call_model
                    │
                    ▼
         MCP Client（backend worker）→ HTTPS（BOT_MCP_PROXY）→ MCP Server
```

## 4. 数据模型

### 4.1 `BotTool`（新表）

| 字段 | 说明 |
|---|---|
| `name` | 模型可见工具名，唯一；仅 `draft` 状态可改，启用后不可改（改名请新建工具） |
| `display_name` | 运营台显示名（人类可读） |
| `version` | 整数，初始 1；模型可见定义变化时自动 +1 |
| `description` | 给模型看的说明 |
| `input_schema` / `output_schema` | JSONField；保存时按现有网关支持子集严格校验（type/enum/pattern/format/required/additionalProperties/min/max/items），输出必须包含全部输入字段 |
| `scenarios` | JSON 数组，取值 `chat` / `evidence`，至少一项 |
| `data_scope` | 数据范围短码（MCP 须以 `public_` 开头才允许缓存） |
| `guidance` | 工具可见时注入 system 的使用纪律，可空 |
| `executor_type` | `local` / `mcp` |
| `handler_key` | `local` 必填，须存在于当前部署的处理器清单 |
| `server` / `remote_tool` | `mcp` 必填；外键 `BotMcpServer`（删除服务时级联删除其工具）与远端工具名 |
| `timeout_seconds` | 单次执行超时（本地≤5s；远程≤5s 且受全局剩余预算约束） |
| `max_result_tokens` | 结果 token 上限（与全局 `BOT_TOOL_RESULT_MAX_TOKENS` 取小） |
| `cache_ttl` / `stale_seconds` | 仅 `mcp`；缓存新鲜期与旧缓存可用期（旧缓存降级需提供固定模板，见 §6.3） |
| `status` | `draft` 草稿 / `active` 已启用 / `disabled` 已停用 |
| `approved_by` / `approved_at` | 首次启用或最近一次启用时写入 |
| `created_by` / `updated_by` / `created_at` / `updated_at` | 操作人（账号 FK）与时间 |

约束与规则：

- `name` 全局唯一；`(server, remote_tool)` 加条件唯一约束（仅 `executor_type=mcp` 的行生效，一个远端工具只导入一次）。
- MCP 工具的 `input_schema` / `output_schema` / `remote_tool` / `server` 从审核过的远端目录复制，**后台只读**；运营台可改 `description` / `display_name` / `guidance` / `scenarios` / `data_scope` / `timeout_seconds` / `max_result_tokens` / `cache_ttl` / `stale_seconds` / `status`。
- 任何模型可见字段（description、input_schema、output_schema、guidance、scenarios、data_scope）变化时 `version` 自动 +1；保存即生效（下一个轮次读到新快照），不需要二次审核（超级管理员即审核人）。MCP 远端目录漂移由 §6.2 处理。
- 启用前保存校验：Schema 可被本仓库网关子集解析；`local` 的 `handler_key` 必须存在；`mcp` 的 `server` 必须存在且为 `active` 且 `remote_tool` 在已审核目录内；`data_scope` 非空；`timeout_seconds>0`；`max_result_tokens>0`。
- 新建工具默认 `draft`（不向模型暴露）。

### 4.2 `BotMcpServer`（改造现有表）

保留 `key`、`name`、`endpoint`、`credential_ref`、`protocol_version`、`definition_hash`、`last_verified_at`、`timeout_ms`、`max_concurrency`、`candidate`、`health`；调整：

| 字段 | 说明 |
|---|---|
| `key` | Slug 唯一，创建后不可改（日志/`BotToolRun.server_key` 依赖它） |
| `name` | 可读服务名，运营台填写；取代原先由 hostname 自动填充 |
| `endpoint` | HTTPS 公网地址（保存与调用前都校验，见 §6.4） |
| `credential_ref` | 可空；非空时必须是服务器环境变量名 `BOT_MCP_TOKEN_[A-Z0-9_]+`；明文密钥永不进库/表单 |
| `protocol_version` | 默认 `2025-11-25`，可选枚举固定为该版本 |
| `status` | `draft` 未审核 / `active` 已审核启用 / `disabled` 已停用（取代原来的 `enabled` 布尔） |
| `definition_hash` | 审核通过时写入的完整目录摘要；为空的 `draft` 服务不会在运行时被调用 |
| `last_verified_at` | 最近一次审核通过或健康检查通过时间 |
| `candidate` | 最近一次 discover 的原始工具目录（JSON）；`candidate_digest` 由目录计算，后台展示 |
| `candidate_digest` | 最近一次 discover 目录的 SHA-256；审核启用时提交的摘要必须与它一致 |
| `health` | `unknown` / `ok` / `mcp_unavailable` / `mcp_timeout` / `mcp_definition_changed` / `mcp_target_denied` / `mcp_credential` |
| `created_by` / `updated_by` / `created_at` / `updated_at` | 操作人与时间 |

规则：

- 修改 `endpoint`、`credential_ref`、`protocol_version` 时：状态退回 `draft`，清空 `definition_hash` 与 `last_verified_at`，其绑定工具自动变为不可用（派生原因“所属服务未审核”），必须重新探测并审核。
- 删除服务（物理删除）：二次确认后，同一事务内删除其绑定的全部 `BotTool`，递增注册表版本；`BotToolRun` 的历史行保留（只含名称/版本/耗时/错误码）。有运行中的轮次使用旧快照的，允许当前轮次跑完，下一轮生效。
- `health` 为 `mcp_definition_changed`（漂移）或 `mcp_target_denied`/`mcp_credential` 时服务自动转 `disabled`；漂移后目录与已审核 hash 不一致，需重新审核。

### 4.3 移除的授权模型与字段

用户确认取消 MCP 用户授权后，以下内容删除（迁移执行）：

- 表 `BotMcpGrant`、`BotMcpRequest`（含 `consent.py` 相关逻辑）。
- `BotTurn.mcp_capable`、`BotTurn.mcp_claimed`。
- `BotToolRun.grant`、`BotToolRun.grant_revision`（其余 `executor_type` / `server_key` / `cache_hit` / `fallback_type` / 错误码保留）。
- `BotMcpServer.enabled` 布尔列由 `status` 取代（迁移映射：`enabled=True` 且已有 `definition_hash`/`last_verified_at` → `active`，否则 `disabled`）。
- `settings.BOT_MCP_ENDPOINTS` 与其四个环境变量（`BOT_MCP_CALENDAR_ENDPOINT`、`BOT_MCP_CALENDAR_CREDENTIAL_REF` 等）。
- `bot/mcp/authorization.py` 里的 grant/offered/verify/consume/send_guard 逻辑，`bot/mcp/api.py` 与 `bot/urls.py` 的 MCP 授权路由（兼容层见 §10）。

### 4.4 状态定义（后台显示口径）

工具列表同时显示“配置状态”和“实际可用”：

| 配置状态 | 含义 |
|---|---|
| 草稿 `draft` | 未审核，不向模型暴露 |
| 已启用 `active` | 已审核启用，满足运行时条件即可被模型调用 |
| 已停用 `disabled` | 人工停用 |

派生不可用原因（按优先级给出第一条即可）：

- 本地：`处理器缺失`（`handler_key` 不在当前部署处理器清单）。
- 远程：`MCP 总开关关闭`（`BOT_MCP_ENABLED=0`）→ `所属服务不存在` / `未审核` / `已停用` / `健康异常` / `定义漂移`。
- 系统级提示（页面顶部横幅，不算单工具状态）：`BOT_AGENT_ENABLED=0`、绑定未开增强、模型配置 `tools_verified=False`（模型不满足原生工具调用时所有工具都不提供给模型）。

MCP 服务列表状态：`未审核`（`draft`，可展示候选目录）/ `已审核启用`（`active`）/ `已停用`（`disabled`），并叠加 `health` 与最近探测时间。

### 4.5 `BotToolRegistryState`（新表，单行）

- `revision`：BigInteger，初始 0；任何 `BotTool` / `BotMcpServer` / 关联删除的写入在同一事务内 `F("revision") + 1`。
- worker 每个轮次读取该版本号；与进程内快照版本一致则复用，否则查库重建快照。无需重启 worker。

## 5. `ToolRegistry` 工具注册类

### 5.1 职责与接口

把现有模块级 `_TOOLS`、`register()`、`all_tools()`、`get_tool()`、`visible_specs()` 收敛为 `bot/agent/tools/registry.py` 中的 `ToolRegistry`：

```python
class ToolRegistry:
    # —— 运行时读取（由 DB 定义 + 处理器编译成现有 ToolSpec 形态）——
    @classmethod
    def snapshot(cls) -> "ToolRegistry"              # 按 revision 缓存的只读快照
    def all_tools(self) -> list[ToolSpec]
    def get_tool(self, name: str) -> ToolSpec | None
    def visible_specs(self, scenario: str, executor_type: str = "") -> list[ToolSpec]
    def visible_tools(self, scenario: str) -> list[StructuredTool]
    def model_definitions(self, tools_list) -> list[dict]

    # —— 超级管理员写入（事务 + 校验 + 审计 + bump revision）——
    def create(self, actor, **fields) -> BotTool
    def update(self, tool_id: int, actor, **fields) -> BotTool
    def delete(self, tool_id: int, actor) -> None        # 物理删除
    def set_status(self, tool_id: int, status: str, actor) -> BotTool
```

- 实例由 `snapshot()` 返回，内部持有数据库行编译后的不可变 `ToolSpec` 列表；`ToolSpec` 保留现有字段名以减少 `gateway`/`runner`/`resilience`/`generation` 的改动；`executor`/`intent`/`normalize` 由 `handler_key` 解析得到，`tool`（LangChain `StructuredTool`）按 DB 的 `input_schema`/`description` 动态生成，执行函数统一为“仅网关可达”的占位函数。
- `visible_specs(scenario, executor_type)` 过滤规则：`status == active`；`scenario in scenarios`；本地要求处理器存在；MCP 还要求 `settings.BOT_MCP_ENABLED` 且所属服务 `status == active`、`definition_hash` 非空、`health != drift`。运行时的 `budget.enhanced` 与 `config.tools_verified` 仍由 `generation._tools_allowed` 判定（不放进注册表）。
- 写入路径同时校验并写 `updated_by` / `approved_by`；`BotTool` 删除/状态修改不改变 `BotToolRun`。

### 5.2 本地处理器插件

代码内新增处理器清单（例如 `bot/agent/tools/handlers/__init__.py`），每个处理器是一个不可变对象：

```python
@dataclass(frozen=True)
class LocalHandler:
    key: str
    executor: Callable[[dict], dict]          # 纯函数，输入已过网关校验
    intent: Callable[[str, dict], str] | None = None       # 返回空串=通过，否则错误短码
    normalize: Callable[[dict, str], dict] | None = None   # 参数归一，可抛 ToolError
```

- 现有 `date_diff.py` 保留纯函数与 `intent`/`normalize`，删除其中的 `StructuredTool` 定义与 `register(ToolSpec(...))`；改为导出 `HANDLER = LocalHandler(key="date_diff", ...)`。
- `holiday.py` 的本地契约删除（`holiday_lookup` 变成普通 MCP 工具，由后台从 MCP 服务目录导入）。
- 新注册的本地工具按 §8 增加处理器；处理器只提供可执行代码与可选校验钩子，工具的说明、Schema、场景、限额、启停都在后台填写/修改。
- 处理器清单只读展示在后台“本地处理器”下拉里；清单中不存在的 `handler_key` 不得启用。
- 删除 `old registry.register()` 及 `TOOLS` 全局字典。

### 5.3 运行时读取与刷新

- 每个轮次进入 `compose` 时取 `ToolRegistry.snapshot()`；同一个轮次内使用同一快照（状态图内多次 `call_model` 不切换）。
- 后台保存/删除与 `revision+1` 在同一事务；worker 下一次取快照看到新版本即重建。进程内最多保留一份快照（测试可显式 `ToolRegistry.reset_cache()`）。
- 已启动轮次继续用开始时的快照；工具被删除/停用后，后续轮次不再可见。正在执行的远程调用不中断。

### 5.4 删除与版本规则

- 物理删除工具：直接从表删除并 bump revision；仅 `draft` 可直接删，`active`/`disabled` 删除需二次确认（页面提示“立即从模型可用工具中移除”）。
- 删除 MCP 服务：二次确认后级联删除其绑定工具并 bump revision（见 §4.2）。
- 版本号只用于 `BotToolRun.tool_version` 与排查；不再有 `BotMcpGrant` 需要吊销。

## 6. MCP 架构重构

### 6.1 后台管理 MCP 服务

`bot/mcp/operations.py` 重写为无硬编码的服务管理函数/类：

- `create_server(actor, key, name, endpoint, credential_ref, protocol_version, timeout_ms, max_concurrency)`：保存前跑 §6.4 的目标校验；初始 `status=draft`。
- `update_server(server_id, actor, **fields)`：`key` 不可改；改 `endpoint`/`credential_ref`/`protocol_version` 触发退回 `draft`（见 §4.2）。
- `delete_server(server_id, actor)`：物理删除 + 级联工具 + bump revision。
- `probe(server_id)`（Celery 任务 `probe_mcp`）：仅握手 + `tools/list`，不发送用户参数；保存 `candidate`、`candidate_digest`、`health`、最近探测时间；失败按现状记录原因，拒绝/凭据错误自动 `disabled`。对 `status=active` 的服务：目录摘要变化时更新 `definition_hash` 并调用 `_sync_tools` 自动同步绑定工具（新工具自动导入启用、已有工具定义变化更新并 `version+1`、消失的 active 工具自动停用并标 `remote_missing`、重新出现自动恢复；管理员手动停用的不自动恢复）。
- `approve(server_id, digest, actor)`：仅当 `status=draft`/`disabled`、`candidate_digest` 等于提交的摘要时，写 `definition_hash`、`last_verified_at`、`status=active`；远端 Schema 原样透传，不做子集校验；随后 `_sync_tools` 自动导入全部候选工具为 `status=active`（默认场景 `chat`、`data_scope=public_mcp:<key>:<remote>`、超时 1~5 秒、`max_result_tokens=600`、不缓存；名称冲突用 `<key>_<remote>` 前缀，仍冲突跳过并记日志；迁移遗留的无主 draft 工具被接管）。
- `probe_all()`（Celery 任务 `probe_mcp_servers` / 管理命令 `bot_probe_mcp`）：遍历全部 `active` 服务调用 `probe`，单服务异常只记日志不中断。
- `disable(server_id, actor)`：立即 `status=disabled`；运行时下一次调用前复查即拒绝。
- `import_tool(server_id, remote_tool_name, actor) -> BotTool`：保留给命令行 / 排障的单工具导入（生成 `draft`）；正常流程由 `approve` / `probe` 自动导入并启用，运营台不再需要逐个导入。
- `bot_mcp` 管理命令改为通用：`list` / `add` / `discover --server KEY` / `approve --server KEY --digest ...` / `health --server KEY` / `disable --server KEY` / `delete --server KEY`；主要操作入口在运营台。

### 6.2 探测、导入、审核与漂移

- discover 保存完整原始目录（最多 4 页、最多 64 个工具，沿用 `client._discover` 限制），审核页面展示目录 JSON 与摘要；`definition_hash` 是完整目录的 SHA-256（沿用 `authorization.digest`）。
- 审核时不校验远端 `inputSchema`/`outputSchema`（可缺 `outputSchema`）；`_sync_tools` 原样复制，`output_schema` 缺失时为空对象。
- 审核通过即自动加载全部远端工具；之后每次探测（运营台手动或周期任务 `probe_mcp_servers`）自动同步工具目录：新增补进 `BotTool`、定义变化更新并 `version+1`、消失的自动停用（`remote_missing=True`）、重新出现自动恢复。
- 运行时每次调用只做 `initialize` + `tools/call`，不再拉取 `tools/list`、不比对目录摘要或本地锁存 Schema。
- 一个服务可绑定多个工具（例如 `calendar` 下 `holiday_lookup` + `holiday_calendar`）；取消原先 `_spec_for_server` 一服务一工具的假设。

### 6.3 运行时调用（无用户授权）

- `generation.compose`：首轮 `compose` 把 `ToolRegistry.visible_tools(scenario)` 全部给模型（本地 + 处于可用的 MCP 工具）；**不再检查 grant、不再创建授权卡、不再暂停轮次**。`bot/mcp/consent.py` 删除。
- `gate_tool`：本地工具继续走 `gateway.validate`（登记且可见、场景、禁用字段、Schema、intent/normalize）；MCP 工具只检查“已登记、启用、当前场景允许、参数是对象”+ 远端 `inputSchema` 的 `required` 字段齐全 + `FORBIDDEN_FIELDS` 递归拦截，参数原样转发；类型 / 枚举 / 格式 / 未知字段对错由 MCP 服务器判定。
- `run_tool` → `resilience.execute(run, spec, arguments, deadline)`：去掉 `snapshot`/`consume`/授权校验；执行前复查所属服务仍为 `active`、`definition_hash` 未变、工具仍 `active`、`BOT_MCP_ENABLED=1`；不满足按 `mcp_denied`/`mcp_unavailable` 固定兜底。原子认领 `(turn, step)`、缓存、限流、熔断、旧缓存降级、每轮远程一次的限制全部保留。
- 每轮一次远程调用：仍由 `run_tool` 在成功后把剩余工具定义裁到只剩本地工具（`generation.py` 现有 `mcp_step` 逻辑），并在 `compose` 不再把远程工具扩大提供；不需要再写 `BotTurn.mcp_claimed`。
- `authorization.ensure_current(run)` 简化为“按 `run.tool_name`/`run.server_key` 复查服务仍审核启用”，用于回填、发送重试前复查；停用后不复用已有远程结果。
- 固定兜底文案：保留 `ambiguous_date`、`mcp_rate`、传输失败类 `mcp_*`（不可用/超时/凭据/目标拒绝等）与 `FALLBACK_NOT_COMPUTED`。MCP 服务器返回的 `isError: true` 不再走固定兜底，而是把错误文本作为 `status="error"` 的 `ToolMessage` 交给模型处理。`mcp_denied` 保留为错误短码，但语义收窄为“服务未审核/已停用/工具被停用”，用户侧提示改为“这个查询现在用不了，稍后再试试吧。”，不再表示用户拒绝授权。日志与 `BotToolRun` 仍不存参数与结果。

### 6.4 安全边界（用户授权取消后仍保留）

- **管理员即审批人**：只有拥有 `bot.manage_tools` 的账号能新增/修改/启用 MCP 服务与工具；所有写操作留审计日志。
- **出站目标校验**：保存与每次连接前校验 endpoint 为 `https://`、主机为公网域名（DNS 解析全部为公网单播、拒绝回环/私网/链路本地/多播/保留地址、拒绝 IP 直连写成域名）、端口 443、路径白名单字符；必须配置 `BOT_MCP_PROXY`（为空则所有外呼被拒）；禁用跳转、环境代理与隐式重试（沿用 `client.py` 与 `authorization.target_allowed` 的校验，只是不再比对 `BOT_MCP_ENDPOINTS`）。
- **凭据**：`credential_ref` 只能是 `BOT_MCP_TOKEN_*` 环境变量名；后台不显示明文、不存明文；请求头由 worker 读取环境变量拼装。
- **参数基础校验 + 透传**：MCP 工具只查工具存在、远端 `inputSchema` 的 `required` 字段齐全、`FORBIDDEN_FIELDS` 递归拦截；不校验类型 / 枚举 / 格式 / 未知字段，通过后参数原样发往 MCP 服务器；本地工具仍保留原校验。管理员应只注册可信 MCP 服务商并审核其 Schema。
- **结果透传**：MCP 服务器返回的 `content` / `structuredContent` / `isError` 原样交给模型：`structuredContent` 优先序列化为 JSON，否则拼接 `content` 中的 text 块，其余按 JSON 给出；`isError: true` 作为错误状态的 `ToolMessage`。不做 `output_schema` 校验与输入回显校验。禁止服务端主动请求（sampling 等）与提示词进入 system；原始响应 64 KiB 上限、超时、协议错误仍按现有错误类别落库并固定兜底。
- 旧缓存降级：仅 `public_` 数据范围可缓存；`stale_seconds>0` 的 MCP 工具必须有固定 `stale` 渲染方式（后台提供固定模板字段，或使用通用模板“暂时查不到最新信息。按 {cached_at} 的缓存结果为准，请以最新公告为准。”，模板不得回显未批准字段）。

### 6.5 环境变量收敛

- 保留：`BOT_MCP_ENABLED`、`BOT_MCP_PROXY`、`BOT_MCP_TIMEOUT_SECONDS`、`BOT_MCP_MAX_RESPONSE_BYTES`（常量）、`BOT_MCP_CACHE_ENABLED`、`BOT_MCP_FAILURE_THRESHOLD`、`BOT_MCP_COOLDOWN_SECONDS`、`BOT_MCP_USER_RATE`。
- 保留具体密钥变量：`BOT_MCP_TOKEN_*`（名称由后台 `credential_ref` 引用）。
- 删除：`BOT_MCP_ENDPOINTS`、`BOT_MCP_CALENDAR_ENDPOINT`、`BOT_MCP_CALENDAR_CREDENTIAL_REF`（以及任何按供应商命名的端点/凭据环境变量）。

## 7. 后台界面与权限

### 7.1 权限

- 新增权限点 `bot.manage_tools`（新迁移在 `bot` app 下创建，`content_type=BotTool`），迁移说明写清“仅超级管理员持有，授予普通运营会使其能改外呼工具”。
- 工具管理页与 MCP 服务管理页统一用 `@staff_permission("bot.manage_tools")`；Django 超级用户（当前后台账号）自动通过；普通运营（只有 `bot.manage_model` 等）403 并记拒绝审计。不把该权限加入任何运营组。
- 所有写操作 POST + CSRF；视图内校验失败不落库并显示原因；失败/成功都写 `_audit`（操作人、动作、对象、变更摘要）。

### 7.2 `/ops/bots/tools/`（新增）

- 列表：列 `display_name (name)`、`version`、类型（本地/MCP）、所属服务、场景、配置状态、实际可用（含原因）、最近修改人/时间、操作（编辑/启用/停用/删除）。
- 新建/编辑页：
  - 本地工具：`handler_key` 下拉（只读展示当前部署处理器）、名称、显示名、版本（只读）、描述、输入/输出 Schema（JSON 文本框，即时校验并展示错误）、场景多选、data_scope、guidance、超时、结果 token 上限、状态。
  - MCP 工具：`server`/`remote_tool` 与输入/输出 Schema 只读展示；可编辑显示名、描述、场景、data_scope、guidance、超时、结果 token 上限、缓存 TTL/旧缓存期、状态。
  - 删除：二次确认页，说明影响（立即从模型可见集合移除；若为 MCP 服务删除则同时删除其工具）。
- 状态列明确显示 §4.4 的配置状态与实际可用原因；页面顶部显示全局开关与模型验证状态。

### 7.3 `/ops/bots/mcp/`（重构原单日历页）

- 列表：所有 `BotMcpServer`，列 `name (key)`、服务地址、状态、health、最近探测、已导入工具数、待审核目录摘要（截断）、操作。
- 新建/编辑：key、显示名、endpoint、credential_ref、协议版本（固定 2025-11-25）、超时（毫秒）、最大并发；key 创建后只读；保存前展示 §6.4 校验错误。
- 详情/操作：探测/健康检查（入队 Celery，页面提示稍后刷新）、查看候选目录（JSON 转义展示 + 摘要）、导入远端工具（选择目录中的工具生成 `BotTool` 草稿后跳到工具编辑）、审核启用（需提交摘要匹配）、停用、删除（二次确认，级联删除绑定工具）。
- 非审核状态不显示“已启用”；`health` 异常/漂移用醒目状态并给出原因短码。

### 7.4 Django admin

在 `bot/admin.py` 增加 `BotTool`、`BotMcpServer` 的只读登记（list_display/readonly_fields，与仓库现有“后台以运营台为主”口径一致），不提供写权限表单，避免绕过校验与审计。

## 8. 本地工具处理器（P0/P1，代码内实现）

以下工具不写任何 `register()`；处理器部署后由超级管理员在 `/ops/bots/tools/` 录入并启用（测试用 factory 直接建行）。所有工具结果必须回显全部输入字段（现有 `resilience._validated` 约束）。场景默认本地纯函数为 `chat` + `evidence`，仅生活娱乐/计算类为 `chat`。

| 工具（handler_key） | 场景 | 超时 / 结果上限 | 输入 | 输出（回显 +） | 要点 |
|---|---|---|---|---|---|
| `lunar_calendar` | chat + evidence | 0.5s / 160 token | `mode=solar_to_lunar`：`date`（`YYYY-MM-DD` 或 `today`）；`mode=lunar_to_solar`：`lunar_year/lunar_month/lunar_day/is_leap_month`；`mode=festival_lookup`：`festival`（春节/元宵/端午/七夕/中秋/重阳/除夕/腊八）、`year` | `solar_date` / `lunar_date` / `lunar_text` / `solar_term` / `festivals` | 日期范围 1900-2100；按 mode 校验必填组合（`normalize`/`intent` 里拒缺参/多参）；农历库依赖（候选 `lunar-python`，入 `requirements.lock` 前核对许可证） |
| `world_time` | chat + evidence | 0.5s / 80 token | `timezone`（IANA 名） | `local_time`（ISO8601 带偏移）、`utc_offset`、`weekday` | 标准库 `zoneinfo`；窗口/测试环境补 `tzdata`；intent 用内置常见城市别名表反查 |
| `almanac_lookup` | chat | 0.5s / 180 token | `date`（`YYYY-MM-DD`/`today`/`MM-DD`，归一同 `date_diff`） | `lunar_date`、`yi[]`（≤6）、`ji[]`（≤6）、`chong_sha` | 仅供娱乐参考，不做婚恋/健康/投资决策；固定 guidance |
| `bill_split` | chat | 0.5s / 80 token | `total`（0<≤1e6）、`people`（2–20）、可选 `tip_percent`（0–50） | `per_person`、`total_with_tip` | `Decimal` 两位小数，余数归属规则写进 description；intent 必须识别分摊问法且原话有金额与人数 |

依赖变更：`chatapp/requirements.txt` 与 `requirements.lock` 增加农历库与 `tzdata`；本地工具的 `intent`/`normalize`/guidance 默认值由处理器提供，后台可覆盖 guidance 与说明。

## 9. 远程 MCP 工具定义（P0/P1，后台导入/录入）

这些工具的**执行器不在本仓库**；需要先部署/提供一个符合现有 Streamable HTTP 协议的只读 MCP 服务（自托管适配服务或供应商服务，另行实施与选型），由超级管理员在 `/ops/bots/mcp/` 新增服务、探测、导入工具、审核启用。后台导入后按下表填写 `scenarios=chat`、`data_scope`、超时/限额/缓存。所有远程工具仅 `chat` 场景、每轮最多一次调用。

| 工具 | 所属服务 | 超时 / 结果上限 / 缓存 | 输入（Schema 字段） | 输出（回显 +） |
|---|---|---|---|---|
| `weather_query`（含空气质量） | weather | 3s / 260 token / 新鲜 30min、旧缓存 30min | `city`（中文地级市名，Schema 为 string、长度≤32）、`range`（`today`/`tomorrow`/`three_days`） | `current{temp_c,condition,wind}`、`daily[{date,high_c,low_c,condition,precipitation_probability}]`、可选 `air_quality{aqi,category,pm2_5,primary}` |
| `holiday_lookup` | calendar | 3s / 128 token / 新鲜 24h、旧缓存 24h | `region`（`CN`）、`date`（`YYYY-MM-DD`） | `is_holiday`（保留现有契约） |
| `holiday_calendar` | calendar | 3s / 320 token / 新鲜 24h、旧缓存 30 天 | `region`（`CN`）、`year`（1900–2100） | `holidays[{name,start_date,end_date,days}]`、`make_up_workdays[]` |
| `currency_convert` | currency | 3s / 100 token / 新鲜 6h、旧缓存 18h | `amount`（0<≤1e9）、`base`、`quote`（枚举 CNY/USD/JPY/EUR/GBP/HKD/KRW/AUD/CAD/SGD/THB/MYR） | `rate`、`converted`、`as_of` |

- 空气质量不单独注册工具，并入 `weather_query`（运行时返回可选 `air_quality` 对象）。
- 真实供应商（天气/节假日/汇率）与适配服务部署不在本 spec 范围；工具契约（字段、Schema、`data_scope`）以本表为准，适配服务须按此实现并在后台审核。
- 远程工具不再需要 `extract`/`intent`/`normalize` 代码；模型直接给出参数，网关只按 Schema 校验后调用（§6.3）。城市名不在地级市表、币种非法等由适配服务返回工具错误，按固定兜底处理。

## 10. 用户侧接口与客户端变化

- 删除用户侧 MCP 授权面板逻辑：`bot/mcp/api.py` 的 `request_access` / `state` / `decision` / `revoke` 与 `bot/urls.py` 的 `/api/v1/bots/mcp*` 路由。
- 兼容层（保留一个发版周期，避免旧 App 打开授权页报错）：
  - `GET /api/v1/bots/mcp` 返回 `{"bot_user_id": ..., "enabled": false, "requests": [], "grants": [], "last_call": ""}`；
  - `POST /api/v1/bots/mcp/requests` 返回 204（丢弃登记）；
  - `decision` / `revoke` 返回 404；标记 deprecated，下一版本删除。
- `docs/api/bot.md` 同步改写为兼容说明并从 openapi 重新生成；`gen_web_schema.py` 重生成 `web/src/api/schema.d.ts`。
- App（`app/lib/features/bot/mcp_controller.dart` 等）与 Web 授权面板/卡片移除，作为后续分栈 PR；在客户端删除前保留上述兼容层。

## 11. 迁移与兼容

迁移顺序（backend 单栈 PR 内）：

1. Schema 迁移：建 `BotTool`、`BotToolRegistryState`；改 `BotMcpServer`（加 `status`/`created_by`/`updated_by`/`candidate_digest`/时间戳，去掉 `enabled` 后由 status 取代）；删 `BotMcpGrant`/`BotMcpRequest` 与 `BotTurn`/`BotToolRun` 的授权字段。
2. 数据迁移：把现有 `date_diff` 写入 `BotTool`（`handler_key=date_diff`、`executor_type=local`、`status=active`，字段值取当前代码定义 v2）；把现有 `holiday_lookup` 写入 `BotTool`（`executor_type=mcp`、`remote_tool=holiday_lookup`；若库中已有 `BotMcpServer(key="calendar")` 则绑定它并保持原 `definition_hash`，否则 `status=draft`、`server` 为空，等待后台配置）。现有 `BotMcpServer` 行 `enabled=True` 且有 hash 的映射为 `active`，否则 `disabled`。
3. 权限迁移：创建 `bot.manage_tools`（content_type=`bottool`），不加入任何组；超级用户自动拥有。
4. 代码切换：删除 `register()` 调用、`HOLIDAY` 硬编码、`BOT_MCP_ENDPOINTS`；`POLICY_VERSION` 升到 `p4.0`。

- 新 P0/P1 工具**不通过数据迁移注册**（避免再次把工具定义写死在代码里）：本地工具只部署处理器，由管理员在运营台录入启用；远程工具通过运营台导入启用。开发/测试用 factory 创建。
- 回滚：本改动改变工具配置来源，回滚代码需同时回滚迁移；回滚后旧代码从静态注册表恢复工具，MCP 授权表已删除，旧授权流程不可恢复（按决策接受）。

## 12. 实施拆分（单栈 PR）

| 顺序 | 栈 | 内容 |
|---|---|---|
| 1 | backend | `BotTool`/`BotToolRegistryState` 模型与迁移、`ToolRegistry` 重写、本地处理器框架（date_diff 迁移 + 4 个新处理器）、`gateway`/`runner`/`generation` 改用注册表、`bot_tools` 命令、`docs/ops/bot-tools.md` |
| 2 | backend | MCP 服务后台 CRUD/探测/导入/审核、`operations.py`/`client.py`/`resilience.py`/`authorization.py` 去授权重构、删除 consent、环境变量收敛、API 兼容层与文档/openapi/schema 生成物、`bot_mcp` 命令、运营台 `/ops/bots/tools/` 与 `/ops/bots/mcp/` 页面、权限迁移 |
| 3 | app | 移除 MCP 授权面板/控制器与相关模型（等模拟器手测；PR 按仓库规矩开 draft） |
| 4 | web | 移除 MCP 授权面板/页面与 API 调用 |
| 5 | 部署/外部 | 自托管 MCP 适配服务与供应商接入（不在本仓库 spec 内），后台录入服务并导入 §9 工具 |

> 说明：PR 1 与 PR 2 都属 backend 栈，可在同一后端 PR 内完成后端门禁；若拆分，PR 1 合并后需保持旧 MCP 流程可用或先关 `BOT_MCP_ENABLED`。

## 13. 验收与测试

后端（`scripts/verify.sh backend` 全绿）：

- `ToolRegistry`：CRUD、校验失败不落库、`revision` 变化后新快照生效、删除立即不可见、场景/启用/服务状态过滤；MCP 工具要求服务 `active` 且 `BOT_MCP_ENABLED=1`。
- 权限：超级用户可访问 `/ops/bots/tools/`、`/ops/bots/mcp/` 并完成增删改；普通运营（`is_staff` 但非超管/无 `bot.manage_tools`）403 且写拒绝审计；匿名跳登录。
- 本地处理器：`date_diff` 回归全绿；4 个新处理器按 §8 覆盖正常/边界/非法输入（农历闰月与 1900/2100 边界、时区 DST、黄历输出上限、AA 舍入与余数）；`intent` 负样本（普通聊天不误触发、缺金额/缺城市/歧义拒绝）；工具结果回显与 token 上限。
- MCP（HTTP 模拟服务 + 实际 Redis/MySQL，沿用 `test_mcp.py` 方式）：后台新增服务→探测→导入→审核→调用全链路无需用户授权卡；一个服务多个工具；两个服务互不影响；端点/凭据校验拒绝内网/HTTP/非 `BOT_MCP_TOKEN_*`；漂移自动停用并显示原因；停用服务后调用失败走固定兜底且不读缓存；删服务级联删工具；每轮仍限一次远程调用；旧缓存降级模板；兼容接口返回空状态。
- 迁移：从含现有 `date_diff`/`holiday_lookup`/`BotMcpServer(calendar)` 的库迁移后行为不变（MCP 默认仍关闭）；权限点存在且只在超级用户生效。
- 文档门禁：`docs/api/bot.md`、openapi、`schema.d.ts` 重生成；`docs/ops/bot-tools.md` 更新；`facts.py --write` 后 `contract` 轨通过。

客户端：

- App/Web 去除授权面板后各自 `scripts/verify.sh app` / `web` 全绿；App UI 改动按仓库规矩开 draft 并在安卓模拟器逐页验收（由人完成）。
- 旧版本 App 打开授权页不会报错（兼容层）；新版本不再调用 `/api/v1/bots/mcp*`。

真实服务（另有部署前置时）：

- 运营台完成一个真实 MCP 服务的探测/审核/导入后，工具列表实际可用状态为“生效中”；真实调用延迟、出站字段与 Schema 一致；停用服务或关 `BOT_MCP_ENABLED` 后下一轮立即不可用。

## 14. 风险与边界

- **取消用户授权后的隐私边界**：工具参数仍只允许公共字段，但用户无法逐次看到并拒绝出站内容；依靠超级管理员审核 Schema、`FORBIDDEN_FIELDS` 网关拦截、固定兜底不泄露参数、日志不记参数、`BotToolRun` 不存参数与结果、`data_scope`/缓存只用于 `public_` 数据。管理员新增 MCP 服务时须按 §6.4 自查。
- **后台即执行面**：拥有 `bot.manage_tools` 的人能改变模型可调用的工具与出站目标，因此默认只给超级管理员，普通运营不授予；所有变更保留操作人审计。
- **本地处理器依赖**：农历库需在实现时核对许可证、体积与年度数据准确性；若不接受新增依赖，可先只交付其余处理器、`lunar_calendar` 延后。
- **物理删除不可恢复**：删除工具/服务后配置即丢失（历史 `BotToolRun` 只留短名与状态）；页面二次确认并在审计日志记录变更摘要。
- **旧客户端兼容**：授权面板移除前必须保留 §10 的兼容接口至少一个发版周期。

## 15. 不在本 spec 范围

- 具体天气/空气质量/节假日/汇率供应商的选型、账号额度、自托管 MCP 适配服务的实现与部署（`deploy/**`）。
- 写操作工具、站内日程/备忘、POI 约会地点、推送提醒。
- MCP 沙箱（P4）与知识/记忆链路改造。
