# AI 搭子迁移到 LangGraph + LangChain 设计

> **状态（2026-12-22）**：后端已实现，真实检索质量与生产迁移待验。方案 C：全面重写，删除自研编排、提示、模型客户端、检索与工具实现，不留兼容层。4C8G 服务器上的向量平面（embedding 服务 + Qdrant）由本次任务一并部署。

**目标**：让 AI 搭子的 Agent 循环由成熟的 **LangGraph + LangChain** 组件承担，知识库与长期记忆改用 **向量检索（embedding + Qdrant）**；保留全部既有安全边界、开关、审计与门禁，并把项目对外叙事统一到「LangGraph Agent + 向量 RAG」。

## 1. 背景与目标

现有 AI 搭子实现在 `chatapp/bot/`：轮次编排（`orchestrator.py`）、提示拼装（`prompt.py`）、模型客户端（`llm.py`）、知识检索（`knowledge.py` 的 BM25 部分）、长期记忆（`memory.py` 的字符 bigram 打分）与工具调用（`tools.py` 的网关与执行）都是自研的。

本次改造：

1. 用 **LangGraph** `StateGraph` 接管一轮对话的 Agent 循环（节点、条件边、工具回填、输出过滤、版本复查）。
2. 用 **LangChain** 组件替换模型客户端（`ChatOpenAI`）、embedding（`OpenAIEmbeddings`）、向量库（`langchain-qdrant`）、工具定义（`StructuredTool` + Pydantic）、文本切分（`langchain-text-splitters`）与结构化输出链（`with_structured_output`）。
3. 知识与长期记忆全部改为**向量检索**：embedding 服务与 Qdrant 部署在 4C8G 服务器（`47.120.53.113`），对外暴露 OpenAI 兼容的 `/v1/embeddings` 与带 API key 的 Qdrant HTTPS 入口。
4. 删除自研模块，不保留旧路径、不保留双轨开关。
5. README 与运维文档同步改成 LangGraph/LangChain 叙事，完成对外包装。

不改变的内容：`/api/v1/bots/*` 接口、`Bot*` 业务表的主干语义、安全规则与固定文案（`safety.py`）、记忆版本与清空待办（`revisions.py` / `purge.py`）、IM 发送与回调链路、运营台权限、`scripts/verify.sh` 门禁。

## 2. 目标架构

```text
App / Web → imserver → 已验签内部事件 → bot/internal.py(去重/去抖/入队)
    → Celery handle_turn
        1) 取待处理消息 → 开会话 → 建 BotTurn 快照
        2) 调 bot/agent/graph.py 编译的 LangGraph StateGraph(每轮一张)
        3) 经 im/tasks.py 发送 typing + 气泡
        4) 写 BotTurn 终态 / 用量 / 情绪 → 排记忆抽取
    ↕
LangChain 组件
  ChatOpenAI(模型)   OpenAIEmbeddings(4C8G /v1/embeddings)   QdrantVectorStore(4C8G)
  StructuredTool(date_diff)      with_structured_output(抽取/摘要/纠偏/门类判定)
存储
  MySQL: BotTurn / BotSession / BotToolRun / KnowledgeArticle / KnowledgeChunk / BotEmbeddingConfig
  Qdrant: bot_knowledge(版本化片段) + bot_memory(记忆点与画像点，带向量)
```

- 图仅在 Celery worker 内运行，响应路径仍不调用模型、embedding 或 Qdrant。
- 图**按轮执行**，不引入 LangGraph checkpointer：跨轮状态仍以 MySQL `BotTurn` / `BotSession` 为唯一事实来源；Redis 继续负责待处理列表、去重、去抖与锁。
- 所有出站（模型、embedding、Qdrant）继续过 `bot/outbound.py` 的域名白名单与公网地址校验，缺失即 fail-closed。

## 3. 依赖与版本

在 `chatapp/requirements.txt` 增加并在安装后固定版本范围：

- `langgraph`（`StateGraph`、`START`、`END`）
- `langchain-core`（消息类型、`Runnable`、`StructuredTool`、`OutputParser`）
- `langchain-openai`（`ChatOpenAI`、`OpenAIEmbeddings`）
- `langchain-qdrant`（`QdrantVectorStore`）
- `langchain-text-splitters`（帮助文档切分）
- `qdrant-client`、`pydantic`、`httpx`

版本以安装当下可用的稳定版为准，在 `requirements.txt` 写上下限（如 `langgraph>=1.0,<2`），并在 PR 中记录实际安装版本；不在代码里写死版本号。

## 4. LangGraph 图

### 4.1 状态

`bot/agent/state.py` 定义 `TurnState`（`TypedDict`，不要求可 JSON 序列化）：

| 字段 | 含义 |
|---|---|
| `binding_id` / `turn_id` / `config_id` | 内部 id；节点只传 id，节点内部查库 |
| `enhanced` | 是否走增强路径（`BOT_AGENT_ENABLED` ∧ `BotBinding.agent_enabled`） |
| `deadline_at` / `max_model_calls` / `model_calls` | 单轮预算（默认 60s / 2 次；增强关闭时沿用基础路径口径） |
| `guard` | 安全前置结论（`pass` / `crisis` / `probe`）与固定文案引用 |
| `context` | 近轮对话、跨会话摘要（按当前权限经 `revisions` 读取） |
| `memory_hits` | 长期记忆检索结果（向量检索后重排） |
| `retrieval` | 知识检索结果：`chat` / `no_evidence` / `evidence` 与有效片段 |
| `messages` | 发往模型的 LangChain 消息数组 |
| `tool_step` | 本轮工具请求、网关结论、执行结果与摘要 |
| `bubbles` / `mood` / `meta_hit` | 解析后的候选输出与自曝命中标记 |
| `status` / `reason` | 终态：`final` / `stale` / `deferred` / `failed` |
| `usage` | `prompt_tokens` / `completion_tokens` / `model` / `latency_ms` |
| `knowledge_version` / `sources` / `tool_run` | 快照与审计信息 |

`bot/agent/state.py` 同时定义与现有 `Generation` 等价的 `TurnResult` 数据类（`status`、`bubbles`、`mood`、`meta_hit`、`prompt_tokens`、`completion_tokens`、`model`、`latency_ms`、`raw`、`error`、`skip_reason`、`stats`、`messages`、`revision`、`knowledge_version`、`knowledge`、`sources`、`tool_run`）。

### 4.2 节点与边

```
START → precheck
precheck ── crisis / probe ──► fixed_reply → END
precheck ── pass ──► load_context → retrieve_memory → retrieve_knowledge
retrieve_knowledge ── no_evidence ──► fixed_reply → END
retrieve_knowledge ── chat / evidence ──► compose → call_model
call_model ── tool_calls ──► gate_tool ──（通过）──► run_tool → 回填 ToolMessage（关闭工具）→ call_model
call_model ── tool_calls ──► gate_tool ──（拒绝/协议错误）──► fixed_reply → END
call_model ── 最终文本 ──► finalize → output_filter
output_filter ── 命中自曝且预算允许 ──► regenerate → finalize
output_filter ── 其余（安全句）──► commit_check
commit_check ── 版本变化且预算允许 ──► load_context
commit_check ── 通过 / stale / 预算耗尽 ──► END
```

- 每条边对应现有硬约束：危机与破甲不调模型；`no_evidence` 不调模型；工具只在 `chat` 场景、`enhanced` 且模型 `tools_verified` 时提供；每轮最多一个工具调用；单轮最多两次模型请求；记忆版本在取上下文前、模型出站前、模型返回后各复查一次；知识发布版本在检索、生成后与发送前复查。
- 节点职责拆分到 `bot/agent/nodes/`（如 `gates.py`、`context.py`、`retrieval.py`、`generation.py`、`tools.py`、`finalize.py`），每个文件只承担一类职责。
- `bot/agent/graph.py` 暴露 `build_graph()` 与 `run_turn(binding, turn, *, config, budget=None, model=None) -> TurnResult`；`model` 可注入假模型用于测试。

### 4.3 预算与时限

- 预算法则沿用：增强路径从取锁时刻起整轮硬限 `BOT_TURN_DEADLINE_SECONDS`（60s），保留 `BOT_TURN_SEND_RESERVE_SECONDS`（15s）给过滤/打字/发送；单轮最多 `BOT_TURN_MAX_MODEL_CALLS`（2）次模型请求；每次模型 / embedding / 工具 I/O 的超时按剩余时间收紧；不叠加默认重试（`max_retries=0`）。
- 增强关闭时保持基础路径：不收紧超时、不限制工具与增强预算，行为与现有基础路径等价。
- 超时或模型不可用 → `deferred`（等待探针恢复后合并补发）；记忆版本/绑定变化 → `stale`；其余错误 → `failed`。

## 5. 模型、提示与结构化输出

### 5.1 模型客户端

`bot/agent/models.py`：

- `build_chat_model(config: BotModelConfig, budget: TurnBudget | None)` → `ChatOpenAI`：
  - `model=config.chat_model`、`base_url=config.chat_base_url`、`api_key=解密后的密钥`、`temperature=config.temperature`、`max_tokens=config.max_output_tokens`、`max_retries=0`、`timeout=按预算收紧`、`http_client=guarded_httpx_client(...)`。
  - `guarded_httpx_client` 复用 `bot/outbound.py`：解析后必须是公网地址、主机在白名单、不跟随重定向、只允许 HTTPS；白名单空时 fail-closed。
  - `probe` 与 `verify_native`（原生 `tool_calls` 能力验证）改用 `ChatOpenAI` 对象实现，原有 `BotModelConfig.tools_verified` 语义不变。
- `build_embeddings()` → `OpenAIEmbeddings(base_url=BotEmbeddingConfig.base_url, api_key=..., model=..., check_embedding_ctx_length=False)`；请求工厂同样包装出站守卫（`BOT_EMBEDDING_ALLOWED_HOSTS`）。
- Qdrant 客户端走 `httpx` / `qdrant-client`，主机受 `BOT_QDRANT_ALLOWED_HOSTS` 约束。

### 5.2 提示拼装

`bot/agent/prompts.py` 使用 LangChain 消息类型：

- `SystemMessage`：受控策略 + 审核人设（人设永不裁剪）。
- 数据消息（`HumanMessage`，来源标签 + 代码块 + 转义）：画像、记忆、跨会话摘要、检索片段、工具结果，各来源分条，互不合并；用户原话用分隔符包住。
- 近轮对话用 `HumanMessage` / `AIMessage`；`prompt.parse_reply`、`parse_source_ids` 允许的解析工具保留为纯函数。
- token 估算用 `langchain_core` 的近似估算（或现有估算函数），预算超限时按固定顺序裁剪（先裁近轮原文，再裁检索记忆、摘要；人设与护栏不裁）。
- 输出仍为「气泡 + mood + 可选 source_ids」；模型请求带工具定义时改用 `bind_tools`。

### 5.3 结构化输出链

`bot/agent/chains.py`（用 LangChain `Runnable` / `with_structured_output(PydanticModel)`）：

- 记忆抽取（`extract_memory`）：输出记忆列表 + 画像补丁 + 危机标记；解析失败返回 `failed`，不阻断回复。
- 会话摘要（`summarize_session`）：120–200 字摘要。
- 主动问候（`proactive_checkin`）：复用同一段 system 与数据消息，不提供工具。
- 输出纠偏（自曝重生成）：单次追加纠偏约束，仍失败回固定安全句。
- 知识问题门类判定（产品知识 / 普通陪聊 / 不完整追问）：保留既有规则与固定文案，改由 LangChain 链或本地规则判定均可，但必须有等价测试。

## 6. 工具

- `bot/agent/tools/`（或 `tools.py`）以 LangChain `StructuredTool` 定义工具；`date_diff` 的输入用 Pydantic 模型（`start` / `end`，接受 `YYYY-MM-DD` 或 `today`），输出 `{"days": N}`。
- 工具登记表（名称、版本、说明、输入/输出 Schema、允许场景、数据范围、授权方式、超时、大小限制）保留为纯数据；模型只看到 `name` / `description` / 参数 Schema。
- 网关（独立校验类型、枚举、范围、未知字段、禁用字段、用户原话意图）在任何执行前运行；校验不通过执行次数为 0。
- 执行前仍以 `(turn, step)` 联合唯一原子认领 `BotToolRun`；记录只存状态、耗时、错误类别、策略版本与用量，**不存参数与结果**；日志只保留追踪 ID、版本、耗时、原因码。
- 工具结果按原调用 id 以 `ToolMessage(tool_call_id=...)` 回填，下一轮模型请求不携带工具定义；失败 / 协议错误 / 超时只回固定兜底文案（歧义日期先追问）。

## 7. 向量 RAG（帮助知识库）

- **数据来源**：`KnowledgeArticle` / `KnowledgeChunk` 继续作为版本与发布事实来源；只接受显式 `manifest.json` 列出的本地 Markdown / 纯文本，拒绝 URL、目录遍历与整仓扫描。
- **切分**：`langchain_text_splitters.MarkdownHeaderTextSplitter` + `RecursiveCharacterTextSplitter`（约 300–500 汉字、重叠口径固定），切分结果仍以 `(article, version, seq)` 坐实到 MySQL；问答对与条件例外不被拆开。
- **Embedding**：`BotEmbeddingConfig` 单例（`base_url`、`model`、`dimensions`、加密 `api_key`、`timeout_seconds`、`enabled`）；运营台可保存并「测试连接」；地址指向 4C8G 的 `https://embed.shiliu153.cn/v1`，默认模型 `BAAI/bge-m3`（1024 维）；保存与请求前各过一次出站守卫，白名单空即 fail-closed。
- **索引**：集合名含维度与模型指纹（如 `bot_knowledge_1024`）；发布时把已发布版本的片段批量 embedding 后 upsert 到 Qdrant，payload 至少含 `version_key`、`article_id`、`article_version`、`seq`、`title`、`section`、`chunk_hash`；检索按 `version_key == 当前已发布版本` 过滤。撤回只改状态即使旧片段失去资格；版本变化时旧缓存键不可达并由清理任务删除。
- **检索**：`bot/agent/retrievers.py` 用 `QdrantVectorStore.similarity_search_with_score(query, k=TOP_K, filter=...)`；查询先经产品问题门与 PII 去除/最小化；无证据或条款冲突返回固定提示；普通陪聊不注入资料；不调用模型。
- **引用校验**：片段以本轮短编号 `[1]`、`[2]` 进入提示；模型返回 `source_ids` 后由 `knowledge` 领域层校验是否属于本轮有效片段，再拼「依据《标题》· 小节」；模型出现的任何网址不采信；缺引用 / 伪造编号 / 发布版本已变一律固定提示。
- **评测与放行**：`knowledge_eval.py` 改为对向量检索计算 Recall@3 与拒答率；在 4C8G 真实 embedding 上对固定评测集重新标定阈值（目标不低于原门槛：Recall@3 ≥ 90%、无依据拒答 ≥ 95%），记录在 `docs/ops/bot-knowledge.md` 与 spec 的交付记录中。

## 8. 长期记忆（向量化）

- 集合 `bot_memory`（维度随 `BotEmbeddingConfig.dimensions`）；payload 保留：`binding_id`、`kind`（`memory` / `card`）、`pinned`、`expires_at`、`content_hash`、`tags`、`salience`、`days_used`、`created_at`、`updated_at`、`content`。
- **检索**：查询 embedding 与 `binding_id` + 未过期过滤（`Filter`）；候选 top-k 后按现有显著度/时间衰减公式重排（向量相似度替换原词面分，`pinned` 置顶与无相关回退「置顶 + 最近」口径保留）。
- **写入**：打码（手机号 / 身份证号 / 住址）→ 截断 → embedding → 按 `content_hash` 精确合并 → 余弦相似度 > 0.85 模糊合并 → 写入；显式记住 / 忘记、画像补丁、删除、清空、过期清理与 `BotMemoryPurge` 待办全部保留。
- **降级**：embedding 或 Qdrant 不可用时 `retrieve` 返回空上下文、写入返回 `unavailable`，聊天按近轮 + 摘要继续；清空失败保持 `pending` 由任务重试。
- **存量迁移**：新增 `bot_memory_reembed` 管理命令：分批 scroll 现有 payload-only 点 → 生成向量 → 写回；可 `--dry-run`、可重入、记录成功/失败计数；在 4C8G 上执行并核对点数量。
- **测试**：用确定性假 embedding + Qdrant 内存模式（`QdrantClient(":memory:")` 或 `langchain_core.vectorstores.InMemoryVectorStore`）覆盖检索、检索降级、写入去重、开关、版本与清理；不依赖 4C8G。

## 9. 4C8G 部署（本次一并完成）

| 项 | 设计 |
|---|---|
| 主机 | `47.120.53.113`（4 vCPU / 7.4GB / 40GB，Alibaba Cloud Linux 3，Docker 26 + compose v2）；本机 SSH 配置已存在（Host `47.120.53.113`，root，`~/.ssh/_moonali.pem`） |
| 角色 | 仅承载 **Qdrant** 与 **embedding 推理服务**；不再运行 chat_app 应用栈（先 `docker compose -f /opt/chatapp/docker-compose.yml down` 停旧压测栈，保留卷与数据，不停宝塔 nginx） |
| Qdrant | 官方镜像固定 digest；端口只绑 `127.0.0.1:6333`；`QDRANT__SERVICE__API_KEY` 由 `/opt/vector/.env` 提供；数据卷 `/opt/vector/qdrant_storage` |
| Embedding | TEI CPU 镜像固定 digest；默认模型 `BAAI/bge-m3`（1024 维）；`HF_ENDPOINT=https://hf-mirror.com` 拉模型，模型缓存 `/opt/vector/models`；端口 `127.0.0.1:8100`；内存上限 2.5GB |
| TLS 入口 | 4C8G 上宝塔 nginx 占用 80/443：为 `embed.shiliu153.cn` 与 `vector.shiliu153.cn` 建站点反代到 `127.0.0.1:8100` / `127.0.0.1:6333`，签发 Let's Encrypt 证书；只开放 443（及签发用 80），6333/8100 不对外。DNS A 记录指向 `47.120.53.113`（若缺失先请主人添加） |
| 生产侧配置 | 2C2G `.env` 增加 `BOT_QDRANT_URL=https://vector.shiliu153.cn`、`BOT_QDRANT_API_KEY`、`BOT_QDRANT_ALLOWED_HOSTS=vector.shiliu153.cn`、`BOT_EMBEDDING_ALLOWED_HOSTS=embed.shiliu153.cn`；运营台填 `BotEmbeddingConfig`（base_url `https://embed.shiliu153.cn/v1`、model `bge-m3`、dimensions 1024） |
| 验收 | 从 2C2G 执行 `curl https://embed.shiliu153.cn/v1/embeddings -d '{"input":"测试","model":"bge-m3"}'` 返回 1024 维；Qdrant `GET https://vector.shiliu153.cn/collections` 带 `api-key` 返回 200；`BotEmbeddingConfig` 测试连接通过 |
| 回滚 | 停 4C8G 两个容器即回到「无向量检索」：模型侧降级为无长期记忆 / 知识固定提示，不阻塞聊天；恢复时重跑 `bot_memory_reembed` 与知识发布 |

运维文件放入 `deploy/vector/`（compose、nginx 反代片段、部署 README）。**本次任务由主人明确要求助手负责 4C8G 的部署**，属例外授权；2C2G 生产服务器仍不得直接 ssh 改动。

## 10. 数据模型与配置变更

- 新表 `BotEmbeddingConfig`（单例语义，参考 `BotModelConfig` 的默认配置校验）：`base_url`、`model`、`dimensions`、`api_key_cipher`（Fernet 加密，密钥 `BOT_SECRET_KEY`）、`timeout_seconds`、`enabled`、`updated_by`、`created_at`、`updated_at`。
- 新配置（`config/settings.py` 与 `.env.example`）：`BOT_EMBEDDING_ALLOWED_HOSTS`、`BOT_QDRANT_ALLOWED_HOSTS`、`BOT_QDRANT_TIMEOUT`；`BOT_QDRANT_URL` / `BOT_QDRANT_API_KEY` 复用。
- 新迁移：`chatapp/bot/migrations/0011_botembeddingconfig.py`。
- 运营台：`ops_views.py` 增加 Embedding 配置页（保存 / 启停 / 测试连接 / 审计），权限沿用现有 bot 模型管理权限；不新增公开接口（`/ops/` 不在 `/api/v1`）。
- `BotModelConfig`、`BotTurn`、`BotSession`、`BotToolRun`、`KnowledgeArticle`、`KnowledgeChunk` 字段不变；如实现需要可加非破坏性字段（迁移内记录）。

## 11. 删除清单

最终代码中不得存在：`chatapp/bot/orchestrator.py`、`prompt.py`、`llm.py`、`tools.py`（旧实现）及 `knowledge.py` / `memory.py` 中的自研检索与打分实现（改为领域层 + `bot/agent/` 新实现）。`outbound.py` 保留并扩展；`safety.py`、`revisions.py`、`selection.py`、`services.py`、`views.py`、`models.py`、`purge.py` 保留（按需适配导入）。`rg` 验证无旧模块残留引用。

## 12. 失败处理与降级

| 故障 | 行为 |
|---|---|
| 模型不可用 / 超时 | `deferred`；探针恢复后按绑定合并补发；不逐条发送 |
| 记忆版本 / 绑定变化 | 丢弃旧上下文与候选输出；预算允许重读重生成，否则 `stale`（不发） |
| 知识发布版本变化 / 撤回 | 生成后、发送前复查；版本不同则回固定提示或重生成 |
| embedding / Qdrant 不可用 | 长期记忆返回空、写入 unavailable；知识回 `no_evidence` 固定提示；聊天按近轮 + 摘要继续 |
| 工具校验失败 / 超时 / 协议错误 | 执行次数 0 或按失败记录；只回固定兜底文案；参数与内部错误不进气泡 |
| 输出自曝 | 带纠偏指令重生成一次（占用模型预算）；仍命中回固定安全句 |

## 13. 测试策略

- 假模型：LangChain `BaseChatModel` 假实现（可按脚本返回文本或 `tool_calls`），或对 `Runnable` 注入；不访问真实模型。
- 假 embedding + 内存 Qdrant/InMemoryVectorStore：单测不依赖 4C8G；真实链路另走部署验收。
- 测试文件按现有命名重写：`test_agent_p0.py`（安全 / 提示隔离 / 预算 / 记忆版本）、`test_agent_p1.py`（知识版本 / 检索 / 引用 / 评测 / 命令）、`test_agent_p2.py`（工具网关 / 原生 tool_calls / 认领 / 兜底）、`test_memory.py`（向量记忆 / 开关 / 清理）、`tests.py`（模型配置 / 探针 / 出站守卫 / 运营台）。
- 新增图结构测试：节点可达、边条件、`no_evidence` 不调模型、工具关闭、预算耗尽、版本变化、引用拒绝、注入转义。
- 保留并重写评测：`knowledge_eval` 在假 embedding 下可跑通；4C8G 真实 embedding 上复标阈值并记录结果。

## 14. 验收标准

1. 全仓 `rg` 无旧自研编排/提示/模型/检索/工具模块的残留引用（保留名字的领域函数除外）。
2. `python manage.py test bot` 全绿；`scripts/verify.sh backend` 全绿；`scripts/verify.sh contract` 全绿。
3. 4C8G 上 Qdrant 与 embedding 服务健康，2C2G 侧 `BotEmbeddingConfig` 测试连接通过；知识发布与长期记忆真实链路各跑一次成功。
4. 存量记忆点全部完成重嵌入（数量对账：迁移前后点数一致，失败点有记录并可重试）。
5. 知识评测在真实向量检索下达到放行线（Recall@3 ≥ 90%、拒答率 ≥ 95%）；评测结果写入文档。
6. README、`docs/architecture.md`、`docs/ops/bot-model.md` / `bot-knowledge.md` / `bot-tools.md`、`CLAUDE.md` 相关段落同步完成；`python scripts/docs_index.py --check` 与 `python scripts/facts.py --check` 绿。
7. 响应路径仍无第三方调用；出站守卫对模型、embedding、Qdrant 均 fail-closed。

## 15. 不在本次范围

- MCP 外部服务接入与隔离执行沙箱。
- LangGraph checkpointer / 跨轮图状态持久化（跨轮状态仍以 MySQL 为准）。
- 调用 LangSmith 等外部 tracing/观测服务（隐私边界不允许外发内容；观测继续用本地 Prometheus 指标与日志）。
- 业务接口契约变更（`/api/v1/bots/*` 不变）。

## 16. 交付记录（2026-12-22）

分支 `docs/bot-langgraph-migration-plan` 已切换到 LangGraph，保留 Celery 任务和 IM 发送入口。
实现涵盖模型工厂、提示、工具网关、帮助向量索引和长期记忆。真实 TEI 的合成输入返回 1024 维向量。
旧集合使用一维占位向量，须在停写窗口通过 `bot_memory_reembed --from-legacy` 导入，
操作与对账见[向量服务手册](../../../ops/bot-vector-deploy.md)。

**2026-12-22 晚 · 分支推远端并开 PR（#958），补做真实链路评测**：

- 真实向量评测（4C8G TEI bge-m3 + Qdrant，夹具语料 46 题）：holdout Recall@3 12/12 = 1.000、
  拒答率 12/12 = 1.000，过放行线；tune 11/12 = 0.917 / 10/10 = 1.000。阈值由调参集校准为
  `BOT_KNOWLEDGE_MIN_SIMILARITY=0.66`（应拒答最高 0.628 < 0.66 < 可回答最低 0.679）；
  `BOT_KNOWLEDGE_RETRIEVAL_MS` 由 800 调到 3000（真实单次检索 0.7–2.0 秒随网络抖动、冷启动约 3 秒，800 毫秒会大量误判超时）。
- 修 bug：`qdrant-client` 在 URL 无端口时默认连 6333，4C8G 只经 443 → `get_qdrant_client`
  按协议显式补端口（含单测）。
- 仍待验：生产 2C2G `.env` / `BotEmbeddingConfig` / 重启、生产 Qdrant 点数与
  `bot_memory_reembed --from-legacy` 迁移计数、人工忠实度核对、真实帮助文章与阈值重校准。
