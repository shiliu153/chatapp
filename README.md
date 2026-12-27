# 好巧(HeyChance) · 交友应用全栈工程

> 产品名:**好巧**(英文名 **HeyChance**)。代码中的 `chatapp/`、`chatapp_im`、`chatapp_app` 与仓库地址为历史标识,保留原样。

> 项目以 **AI 搭子(AI Agent)** 为展示核心,由三个核心组成:AI 搭子 Agent(`chatapp/bot/`)、
> Django 业务后端(`chatapp/`)、自建 C++20 长连接服务 imserver(`imserver/`);Flutter 客户端(`app/`)
> 与 Vue 3 网页端(`web/`)共用同一套接口。
> **业务事实**(账号、资料、滑卡、配对、广场、举报、通知偏好)留在 Django/MySQL;
> **会话与消息状态**(消息体、序号、已读位点、配对镜像)由 imserver/MySQL 持有;
> **AI 搭子的长期记忆**存于 Qdrant,MySQL 只保存轮次、会话、用量与审计记录。
> 各进程之间只通过签名内部 API 与异步任务交互,响应路径不出现任何第三方调用。

**在线实例**:<https://chat.shiliu153.cn> —— 网页端(演示模式:未登录自动以演示账号进入,不需要登录页;手机浏览器亦可访问)。

[![Backend CI](https://github.com/shiliu153/chatapp/actions/workflows/backend.yml/badge.svg?branch=main)](https://github.com/shiliu153/chatapp/actions/workflows/backend.yml)
[![App CI](https://github.com/shiliu153/chatapp/actions/workflows/app.yml/badge.svg?branch=main)](https://github.com/shiliu153/chatapp/actions/workflows/app.yml)
[![Web CI](https://github.com/shiliu153/chatapp/actions/workflows/web.yml/badge.svg?branch=main)](https://github.com/shiliu153/chatapp/actions/workflows/web.yml)
[![IM Server CI](https://github.com/shiliu153/chatapp/actions/workflows/imserver.yml/badge.svg?branch=main)](https://github.com/shiliu153/chatapp/actions/workflows/imserver.yml)
[![Contract CI](https://github.com/shiliu153/chatapp/actions/workflows/contract.yml/badge.svg?branch=main)](https://github.com/shiliu153/chatapp/actions/workflows/contract.yml)
[![Web E2E](https://github.com/shiliu153/chatapp/actions/workflows/web-e2e.yml/badge.svg?branch=main)](https://github.com/shiliu153/chatapp/actions/workflows/web-e2e.yml)
[![API Docs](https://img.shields.io/badge/API%20docs-reference-blue)](docs/api/README.md)
[![License](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

**中文** · [English Abstract](#english-abstract)

---

## 目录

- [1. 系统架构](#1-系统架构)
- [2. 核心:AI 搭子(AI Agent)](#2-核心ai-搭子ai-agent)
- [3. 核心支撑一:Django 业务后端](#3-核心支撑一django-业务后端)
- [4. 核心支撑二:C++ 20 长连接服务(imserver)](#4-核心支撑二c-20-长连接服务imserver)
- [5. 客户端](#5-客户端)
- [6. 技术选型与理由](#6-技术选型与理由)
- [7. 快速开始](#7-快速开始)
- [8. 测试与门禁](#8-测试与门禁)
- [9. 部署、容量与运维](#9-部署容量与运维)
- [10. 文档索引](#10-文档索引)
- [11. 许可](#11-许可)
- [English Abstract](#english-abstract)

---

## 1. 系统架构

### 1.1 进程与数据边界

```
      Flutter App (app/)            Vue 3 SPA (web/)
            │  HTTPS /api/v1            │  同源
            └────────────┬──────────────┘
                         ▼
              ┌──────────────────────────────┐
              │ nginx :443 / :80             │
              │  TLS 终止 · 静态直出 · 反代  │
              └───┬──────────────────┬───────┘
   /api/v1/*      │                  │  /im/ws(101 Switching Protocols)
                  ▼                  ▼
      ┌────────────────────┐   ┌─────────────────────────────┐
      │ gunicorn -w 2      │   │ imserver(C++20)             │
      │ Django 5.2 + DRF   │   │ WS :9100 · HTTP :9101       │
      └──┬──────────┬──────┘   └──┬───────────────┬──────────┘
         │          │             │               │
    ┌────▼─────┐ ┌──▼─────────┐ ┌─▼────────────┐  │
    │ MySQL 8  │ │ Redis 7    │ │ MySQL 8      │  │
    │ chatapp  │ │ DB0 缓存   │ │ chatapp_im   │  │
    │ 业务事实 │ │ DB1 broker │ │ 会话 / 消息  │  │
    │ 含 bot   │ │ DB2 IM 状态│ │              │  │
    └──────────┘ └──┬─────────┘ └──────────────┘  │
                    │                             │
              ┌─────▼──────┐                      │
              │ Celery     │◀─────────────────────┘
              │ 副作用任务 │  POST /internal/push/new-message
              │ bot 队列   │  (仅「消息落库 + 目标不在线」时回调;推送通道固定 off)
              └────────────┘
```

AI 搭子在 Django 进程内实现(`chatapp/bot/`):Celery `bot` 队列负责任务执行与模型调用,长期记忆读写 Qdrant;消息收发仍经 imserver 聊天链路。各关注点的归属如下:

| 关注点 | 归属 | 关键约束 |
|---|---|---|
| 账号 / 资料 / 照片 / 滑卡 / 配对 / 广场 / 举报 / 通知偏好 | Django + `chatapp` 库 | 唯一写者;所有对外契约由 `/api/v1` 定义 |
| 会话 / 消息体 / 序号 / 已读位点 / 配对镜像 | imserver + `chatapp_im` 库 | 消息只经 imserver 落库,Django 不写消息表 |
| AI 搭子轮次 / 会话 / 用量 / 审计 / 模型配置 | Django `bot` 应用 + `chatapp` 库 | 记忆内容不入 MySQL(由 Qdrant 持有);模型与第三方调用只发生在 Celery `bot` 队列任务中 |
| 跨进程调用方向 | Django → imserver | `im/self_client.py` 调 HMAC 内部 API,签名串 `ts\nMETHOD\npath\nbody`,带时间戳窗口 |
| 反向回调 | imserver → Django | 仅 `POST /internal/push/new-message` 一个入口:同密钥 + 300s 窗口 + 按 `msg_id` 幂等(推送通道固定 `off`) |
| 身份映射 | 两侧一致 | IM 账号 = `u{user_id}`;JWT 里的 `user_id` claim 是字符串 |

**切分理由**:消息的写入热点在长连接侧,业务事实的写入热点在 REST 侧。两者放在同一进程会让「一条消息落库」与「一次资料更新」争夺同一套事务与连接池;拆分后两侧可独立回滚(回退 imserver 镜像 / 回退后端 SHA),也不必为聊天吞吐扩容业务后端。

### 1.2 三条贯穿全栈的约束

1. **响应路径零第三方调用** —— 请求处理过程中不发起任何外部网络调用。所有跨系统副作用
   (IM 建号、发消息、刷头像、系统通知、模型调用)在 `transaction.on_commit(fn, robust=True)` 中投递 Celery 任务。
   接口耗时因此与 IM 通道和模型服务的抖动解耦,失败可重试且有独立指标。
2. **IM 副作用唯一出入口 `im/tasks.py`** —— 任务参数是任务相关的 id(多数是账号 id,命名随语义变:`reporter_id` / `owner_id` / `other_id` / `user_a_id` / `user_b_id`;`post_commented` / `post_replied` 传评论主键 `comment_id`;唯一**不查库**的例外是 `delete_account`,参数是 `im_user_id`),任务内部自行查库,任务体内不接触 request 对象;
   `im/client.py`(语义层)与 `im/self_client.py`(传输层)对外永不抛异常,失败以状态位与指标表达。
3. **错误信封唯一形状** —— 失败一律 `{"code": <HTTP 状态码>, "message": "<中文>", "request_id": "..."}`,
   业务码 = 前 3 位 HTTP 状态 + 2 位序号(`config/error_codes.py`);`request_id` 同时写入结构化日志、指标标签与客户端上报。

### 1.3 三个核心一览

| 核心 | 代码位置 | 职责 | 入口文档 |
|---|---|---|---|
| AI 搭子(AI Agent) | `chatapp/bot/` | 依托 Django 与 IM 链路的对话 Agent:轮次编排、三层记忆、安全护栏、可引用帮助(RAG)、内置工具调用 | [docs/api/bot.md](docs/api/bot.md) · [设计稿](docs/superpowers/archive/specs/2026-12-22-bot-langgraph-migration-design.md) |
| Django 业务后端 | `chatapp/` | `/api/v1` 业务接口、鉴权、运营台与异步副作用 | [docs/api/README.md](docs/api/README.md) |
| C++20 长连接服务 | `imserver/` | WebSocket 长连接与消息状态的唯一写者 | [docs/ops/imserver.md](docs/ops/imserver.md) |

---

## 2. 核心:AI 搭子(AI Agent)

AI 搭子(下称「搭子」)是本项目的主要功能,实现在 Django 应用 `chatapp/bot/` 中。它以一个固定 IM 账号出现在用户的会话列表中,消息收发复用 imserver 的聊天链路。能力分为两层:基础陪伴(人设、对话、三层记忆、安全护栏、主动消息、质量反馈)与搭子扩展(默认关闭、按绑定灰度:可引用产品帮助、内置工具调用)。

可查看 [AI 搭子架构图](docs/diagrams/aibot-architecture.html) 或 [PNG 版本](docs/diagrams/aibot-architecture.png)。

接口契约见 [`docs/api/bot.md`](docs/api/bot.md);模型出站与权限见 [`docs/ops/bot-model.md`](docs/ops/bot-model.md);知识库运维见 [`docs/ops/bot-knowledge.md`](docs/ops/bot-knowledge.md);工具运维见 [`docs/ops/bot-tools.md`](docs/ops/bot-tools.md);设计与验收口径见 [`docs/superpowers/archive/specs/2026-12-22-bot-langgraph-migration-design.md`](docs/superpowers/archive/specs/2026-12-22-bot-langgraph-migration-design.md)。

### 2.1 定位与交互模型

- **账号形态** —— bot 是普通 `User` 增加一对一的 `BotInstance`;「这是 bot」的唯一标记是 `User.bot_profile` 反向关系,不新增 `is_bot` 列。会话列表、未读、已读回执、撤回、拉黑与举报均以普通 IM 账号处理。
- **推荐与实例化** —— 发现页提供「今天的搭子」推荐。原型(`BotPersona`)是版本化模板,同一 slug 同时只有一个在用版本;名字、城市、职业、年龄与头像在绑定时刻按「用户 + 日期 + 原型」稳定抽样,同一用户在同一天看到的是同一个人。
- **绑定关系** —— `BotBinding` 独立于真人配对(`Match`),不污染配对语义;一个用户同时只有一个 `active` 绑定;状态为 `active` / `paused` / `closed`。
- **统一消息通道** —— 搭子不提供 `POST /bots/{id}/messages` 一类第二套消息接口。用户消息经 imserver 落库并投递后,由 `bot/tasks.py` 的 Celery 任务处理,回复经 `im/tasks.py` 发送。
- **数据归属** —— MySQL 保存轮次、会话、用量、危机 / 破甲事件、模型配置与审计;长期记忆点与画像点保存在 Qdrant。

### 2.2 对话轮次的处理链路

Celery 的 `bot` 队列按绑定合并连发消息，认领 `BotTurn` 后执行 [LangGraph 状态图](chatapp/bot/agent/graph.py)。
每轮调用一次 `run_turn`，跨轮状态由 MySQL 保存。基础聊天和灰度扩展共用这张图。

```mermaid
flowchart TD
    P[precheck] -->|危机或硬拦截| F[fixed_reply]
    P -->|模型不可用| D[deferred]
    P --> C[load_context] --> M[retrieve_memory] --> K[retrieve_knowledge]
    K -->|证据不足| F
    K --> A[compose] --> L[call_model]
    L -->|原生工具请求| G[gate_tool]
    G -->|通过| T[run_tool] -->|回填本步结果| L
    G -->|拒绝| F
    L -->|文本| R[finalize] --> O[output_filter]
    O -->|允许纠偏| N[regenerate] --> R
    O --> V[commit_check]
    V -->|版本变化且有预算| C
    V -->|通过| S[任务层发送]
    F --> S
```

| 节点 | 处理内容 |
|---|---|
| `precheck`、`fixed_reply` | 记录安全事件，命中拦截直接返回固定文案 |
| `load_context` | 复查绑定、记忆版本，读取会话摘要 |
| `retrieve_memory` | 按绑定取画像、置顶和相关记忆 |
| `retrieve_knowledge` | 灰度开启后识别产品问题，按当前发布版本取证据 |
| `compose` | 用 LangChain 消息区分人设、策略、数据和用户输入 |
| `call_model` | 申请预算，经出站守卫调用 `ChatOpenAI` |
| `gate_tool`、`run_tool` | 校验原生调用，认领并执行工具，按调用 ID 回填结果 |
| `finalize` | 解析气泡、情绪和引用编号 |
| `output_filter`、`regenerate` | 去除联系方式和链接，自曝时最多纠偏一次 |
| `commit_check` | 复查绑定、记忆与知识版本，丢弃过期内容 |

任务层发送输入状态，经 `im/tasks.py` 分条回复并记录用量。模型不可用时，普通轮次进入
`deferred`，探针确认恢复后按绑定合并补发。记忆抽取优先使用 `with_structured_output`，
不支持时回退到 JSON 解析。摘要、主动消息和纠偏均不提供工具。

**向量服务拓扑**（[配置与验收](docs/ops/bot-vector-deploy.md)）

```text
2C2G  Django + Celery bot
       ├── OpenAIEmbeddings ── HTTPS ──► 4C8G  TEI / bge-m3
       └── Qdrant 客户端 ───── HTTPS ──► 4C8G  Qdrant（帮助索引、长期记忆分集合）
```

聊天模型、嵌入服务和 Qdrant 各自使用主机白名单。请求发出前校验 HTTPS 与公网解析，拒绝重定向。

### 2.3 人设与对话体验

- **人设版本化** —— 原型包含语体、情绪阶梯、反 AI 味规则、边界与示例对话;修改人设即新增版本,会话开始时锁定版本,会话期间人设不漂移。
- **语气与连续性** —— 回复为 1–3 条气泡并带打字延迟;`mood` 取 0–10,跨轮保持,不逐轮重置。
- **在线状态** —— 由模型健康探针(`probe_llm`)写入 Redis 的 `bot:online` 决定;探针使用最小对话请求,连续失败才判不可用;模型从不可用恢复时,把积压的 `deferred` 轮次按绑定合并补发。
- **会话切分与摘要** —— 相邻消息间隔超过 `BOT_SESSION_GAP_MIN` 或轮次过多时开启新会话;会话关闭时生成 120–200 字摘要(主题、情绪走向、已给建议、未解决的事)供后续轮次使用。
- **主动问候** —— 用户长时间未回复时发送一次主动消息,受每日上限、静默时段与绑定级开关 `proactive_opt_out` 约束;主动消息以空 `user_msg_id` 记为一轮。
- **质量反馈** —— 用户可对任意一轮点赞或点踩,同一用户对同一轮重复提交为幂等更新(`BotFeedback`,`(turn, user)` 唯一)。
- **危机分级** —— 危机事件把绑定的 `risk_level` 抬升为 `watch` 或 `high`,仅运营可见,不进入提示词。

### 2.4 三层记忆与用户控制

| 层 | 内容 | 存储 | 受记忆开关控制 |
|---|---|---|---|
| A 近轮上下文 | 当前会话最近的对话原文 | MySQL `BotTurn`(过期打码) | 否,属于接话所需上下文 |
| B 跨会话摘要 | 已关闭会话的摘要 | MySQL `BotSession.summary` | 是 |
| C 长期记忆 | 记忆点(`memory`)与画像点(`card`) | Qdrant `bot_memory` 集合 | 是 |

- **存储与检索** 记忆写入前打码并去重。查询向量按绑定和有效期过滤，结合相似度、显著度和时间衰减排序，无相关结果时保留置顶与最近记忆。
- **降级** 嵌入服务或 Qdrant 故障时，聊天仍可使用近轮与可用摘要，产品帮助返回固定提示。
- **用户控制** —— 关闭记忆开关后,该绑定的 B、C 两层不读不写,已有数据保留;用户可查看记忆列表、单删一条、清空全部;记忆开关与主动消息开关相互独立;每次开关变更写入 `BotMemorySwitchEvent` 审计;注销与解绑按清空待办(`BotMemoryPurge`)级联清理 Qdrant,待办表只存绑定主键,不含记忆内容。
- **记忆版本** —— 开关变更、单删、清空与解绑都会使 `BotBinding.memory_revision` 加一;轮次入队时快照该值,读取上下文前、模型出站前与模型返回后各比对一次,版本变化即丢弃旧上下文与候选输出,预算允许时按新权限重读重生成。

### 2.5 安全边界:判定先于模型

- **输入侧危机拦截** —— 命中自伤 / 伤人词表时不调用模型,按分级返回固定文案,抬升 `risk_level` 并写 `BotCrisisEvent`。危机文案不含热线、不给方法细节、不承诺保密。
- **输入侧防破甲** —— 用户试探「你是不是 AI」、索要设定、要求扮演或夹带注入指令时,不交给模型自由发挥,按次数返回固定模板并写 `BotProbeEvent`,回复中不复述命中词。
- **输出侧过滤** —— 模型输出出现自曝特征(「作为 AI」等)时判出并重生成一次,仍命中则按固定安全句兜底;同时清除链接、手机号与邮箱。
- **能力最小化** —— 工具只在正常聊天场景(`chat`)提供;会话摘要、记忆抽取、主动消息、输出纠偏与知识检索均不提供工具,对应模型请求也不携带工具定义。

### 2.6 编排器与提示数据隔离

- **编排器** `bot/agent/graph.py` 用 LangGraph `StateGraph` 管理生成、工具与重试，向任务层返回 `final`、`stale`、`deferred` 或 `failed`。
- **提示数据隔离** `SystemMessage` 只携带受控策略与审核过的人设。画像、记忆、摘要、用户原话和帮助片段分条转义，工具结果以 `ToolMessage` 回填。
- **预算与时限** —— 增强路径开启时,从取锁时刻起整轮硬限 60 秒,最后 15 秒留给过滤、打字与发送;每次 I/O 按剩余时间收紧超时,不叠加默认重试;单轮生成默认最多四次模型请求，最后一次只用于回答。增强开关关闭时保持基础路径的超时与重试口径。
- **版本复查** —— 记忆版本在上下文读取前、模型出站前与模型返回后各复查一次(见 §2.4);增强关闭时行为与基础路径一致。

### 2.7 可引用的产品帮助(RAG)

- **知识来源** —— 只接受显式 `manifest.json` 列出的本地 Markdown / 纯文本帮助文档,拒绝 URL 与整仓扫描;运维手册、聊天记录不作为语料。
- **版本先于内容** —— 文章以已发布版本为准,片段以 `(article, version, seq)` 定位;检索只认已发布版本的片段,撤回只改状态即令旧片段失去引用资格;向量点按发布版本指纹过滤。
- **检索** 产品问题先去掉可识别个人信息，再用 `OpenAIEmbeddings` 向量化。LangChain `QdrantVectorStore` 按版本、受众和语言检索。普通陪聊跳过帮助检索。
- **引用校验** —— 送入模型的片段只带本轮短编号 `[1]`、`[2]`;模型返回的 `source_ids` 由后端校验是否属于本轮有效片段,再由后端拼「依据《标题》· 小节」;模型输出的任何网址均不采信;无依据、条款冲突、缺引用、版本已变一律返回固定提示。正文、代码块与宽松 JSON 中的引用不成立。
- **发布前评测** —— 新版本发布前运行固定评测集,达到放行线才可发布;发布与评测命令见 [`docs/ops/bot-knowledge.md`](docs/ops/bot-knowledge.md)。

### 2.8 内置工具调用

- **只认原生工具调用** —— 仅接受模型供应商返回的原生 `tool_calls`;正文、代码块或宽松 JSON 中的「调用」不执行。
- **先登记后暴露** —— 每个工具以 LangChain `StructuredTool` 暴露，在 `bot/agent/tools/` 登记名称、版本、说明、输入 / 输出 JSON Schema、允许场景、数据范围、授权方式、超时与大小限制;模型只看到筛选后的名称、说明与参数定义,看不到执行器与数据范围等内部字段。
- **网关独立校验** —— 网关校验参数类型、枚举、范围、未知字段、禁用字段(账号、绑定、凭据、目的地址、手机号、邮箱等)与用户原始意图;校验不通过则执行次数为零。
- **首个工具 `date_diff`** —— 接受两个合法 `YYYY-MM-DD` 日期、字面量 `today`(由服务端按 `BOT_TOOL_TODAY_TIMEZONE` 解析)或缺年份的 `MM-DD`(按原话里的 4 位年份,否则按今天之后最近的该月日解析),返回 `{"days": N, "start", "end"}`;不接受表达式;对不上原话(猜年份 / 相对年份词)时拒绝并追问,不猜测。
- **执行边界** —— 模型每次可提出一个工具请求，收到结果后自行决定继续调用或回答。默认最多三步，远程日历限一次。每步独立校验和去重，最终输出仍走原有过滤。
- **执行记录与去重** —— 执行前按 `(turn, step)` 联合唯一原子认领,重复投递不重复执行;`BotToolRun` 只存状态、耗时、错误类别、策略版本与用量,不存参数与结果;日志只保留追踪 ID、版本、耗时与原因码。

### 2.9 开关、模型出站与运维

- **开关** —— 搭子扩展总开关 `BOT_AGENT_ENABLED` 与绑定级 `BotBinding.agent_enabled` 取与;两者默认关闭,关闭时行为与未引入扩展一致。
- **模型出站** —— 模型与任何外部调用只发生在 Celery `bot` 队列任务中;出站域名受 `BOT_LLM_ALLOWED_HOSTS` 白名单约束,缺失或不匹配即 fail-closed;模型配置经运营台维护,更换模型或地址无需发版;原生工具能力须先验证并写入 `BotModelConfig.tools_verified` 后才暴露工具定义。
- **观测与审计** —— 模型探针、用量、危机 / 破甲事件、记忆开关事件与工具执行记录分别落表与计数;轮次保留期到期后对话原文打码;工具执行记录按保留期清理。
- **运维入口** —— 原型导入、知识库发布与评测、工具查看、模型探针、用量报告、清空待办处理等管理命令与运营台操作见 [`docs/ops/bot-model.md`](docs/ops/bot-model.md)、[`docs/ops/bot-knowledge.md`](docs/ops/bot-knowledge.md)、[`docs/ops/bot-tools.md`](docs/ops/bot-tools.md);可查看 [AI 搭子架构图](docs/diagrams/aibot-architecture.html) 或 [PNG 版本](docs/diagrams/aibot-architecture.png)。

接口契约见 [`docs/api/bot.md`](docs/api/bot.md)。

### 2.10 能力边界

- MCP 外部服务接入与隔离执行沙箱不在当前范围内,未注册任何写工具或确认流。
- 不开放代发消息、替人匹配、自动举报、修改账号或通用代码执行。
- 真人私聊、广场内容、定位与他人资料不作为语料。

---

## 3. 核心支撑一:Django 业务后端

### 3.1 模块与职责

| 目录 | 职责 |
|---|---|
| `config/` | 项目配置、路由、错误码、契约与门禁支撑、游标分页、指标 |
| `accounts/` | 以手机号为登录标识的自定义用户、端会话、准入名单 |
| `users/` | 用户资料、照片、择偶偏好与标签 |
| `discovery/` | 滑卡与配对 |
| `feed/` | 广场动态、点赞、收藏、评论与关注关系 |
| `moderation/` | 举报、拉黑与两级封禁 |
| `notifications/` | 站内通知、设备与通知偏好、imserver 反向回调入口 |
| `feedback/` | 用户意见反馈 |
| `im/` | IM 语义层(`client.py`)与传输层(`self_client.py`)、副作用入口 `tasks.py`、聊天媒体元数据 |
| `bot/` | AI 搭子(见 §2) |
| `ops/` | 运营审核台 `/ops/` 与操作审计 |
| `stats/` | 个人使用报告与每日运营指标快照 |
| `telemetry/` | 客户端错误上报 |
| `appconfig/` | 应用版本配置 |
| `media/` | 媒体校验、重编码与签名地址 |

### 3.2 对外契约

- **接口文档** —— owner 是 [`docs/api/README.md`](docs/api/README.md):人读分册加机器可读的 `openapi.yml`(由 `@extend_schema` 生成,禁止手改);新增或修改 `/api/v1` 接口必须同次更新分册,由 `ApiDocsCoverageTests` 双向比对。
- **错误信封** —— 失败一律 `{"code": <HTTP 状态码>, "message": "<中文>", "request_id": "..."}`;业务码 = 前 3 位 HTTP 状态 + 2 位序号(`config/error_codes.py`);`request_id` 同时写入结构化日志、指标标签与客户端上报。
- **分页与查询** —— 列表接口使用不透明 keyset 游标(`?before=`),响应返回 `next_cursor` 与 `has_more`;候选池排除使用 `NOT EXISTS` 反连接;查询条数预算与索引存在性由 `config/test_query_budget.py` 断言。
- **媒体** —— 资料图、广场图与聊天图统一经 `config/images.py`:校验 MIME 与像素上限,校正方向后重编码以剥离 EXIF / GPS;聊天媒体不出公开 URL,由 nginx `auth_request` 验签。
- **契约工程** —— 接口文档、OpenAPI、Web `schema.d.ts` 与 App 模型字段一致性的生成物与门禁见 [`docs/architecture.md`](docs/architecture.md) §6。

### 3.3 账号、鉴权与安全

- **登录与准入** —— 手机号加验证码登录,未注册自动建号;准入由 `SMS_PHONE_WHITELIST` 与 `accounts.PhoneAllowlist` 收口,名单外返回 `403 + 40301`;每账号独立 6 位 PIN 与名单共同承担身份核验;固定验证码 `123456` 只是迁移窗口内的兼容形态。
- **双令牌** —— Bearer JWT:access 30 分钟、refresh 30 天,刷新即轮换,旧 refresh 进黑名单;网页端 refresh 落 HttpOnly Cookie,App 落系统安全存储。
- **多端会话** —— 一个账号同时在线 1 台 App 与 1 个网页,同类端互顶;判端只在签发时看 `X-Client`,鉴权一律看令牌里的 `ct`;会话版本 `sv` 在 WS 握手与 `/im/api/*` 同口径校验。
- **封禁两级** —— `banned_light` 只禁滑卡;`banned_heavy` 全域 403,由全局权限类覆盖新接口,白名单仅 `GET /users/me` 与 `GET /users/tags`。
- **注销** —— 注销即硬删除并释放号码,相关副作用经 `im/tasks.py` 的 `delete_account` 级联;搭子记忆按 `BotMemoryPurge` 待办清理。
- **运营台** —— `/ops/` 提供举报队列、照片审核、意见反馈、准入名单、封禁操作与搭子配置,由 TOTP、IP 白名单与登录锁定保护。

### 3.4 数据与异步

- **存储** —— MySQL 8(`chatapp` 库)、Redis 7(DB0 缓存、DB1 broker、DB2 IM 状态)与 Celery。
- **响应路径零第三方调用** —— 请求处理期间不发起任何外部网络调用;跨系统副作用(IM 建号、发消息、刷头像、系统通知)在 `transaction.on_commit(fn, robust=True)` 中投递 Celery 任务。
- **IM 副作用唯一出入口 `im/tasks.py`** —— 任务参数只传任务相关的 id,任务体内自行查库,不接触 request;`im/client.py`(语义层)与 `im/self_client.py`(传输层)对外不抛异常,失败以状态位与指标表达。
- **身份映射** —— IM 账号 = `u{user_id}`;JWT `user_id` claim 是字符串;`GET /users/me` 响应中的 `id` 是 profile 表主键,账号 ID 看 `user_id`。
- **在线状态** —— 在线是公开信息,不依赖配对;120 秒内有认证请求即视为在线(45 秒心跳)。

### 3.5 功能域

| 域 | 能力 |
|---|---|
| 资料与偏好 | 昵称 / 性别 / 生日 / 城市 / 简介与兴趣标签;照片上传与审核状态;资料完善度由后端判定并返回缺项;择偶偏好(性别 / 年龄区间 / 城市) |
| 发现与配对 | 候选卡(偏好过滤并排除已划过 / 已配对 / 双向拉黑,只推有已过审照片者);滑卡幂等;互喜配对并在事务提交后向双方投递系统消息;喜欢我的人;谁看过我(含隐身开关) |
| 广场 | 动态发布 / 点赞 / 评论(两级楼中楼与回复提醒) |
| 治理 | 举报、拉黑、两级封禁、举报处理通知;运营审核台 |
| 通知 | 站内系统消息(配对成功、举报处理结果、封禁提示)与通知偏好开关。不做离线推送:`PUSH_PROVIDER` 固定为 `off`,客户端不集成推送 SDK,未读由站内会话列表承担 |
| 统计与反馈 | 个人使用报告;意见反馈;客户端错误上报 |

### 3.6 验证与阅读入口

- 推之前运行 `scripts/verify.sh backend`;门禁索引见 [`AGENTS.md`](AGENTS.md) §四;后端踩坑手册见 [`docs/pitfalls/backend.md`](docs/pitfalls/backend.md);注释规范见 [`docs/standards/python.md`](docs/standards/python.md)。
- 新手通读路线见 [`docs/learning/backend-reading-path.md`](docs/learning/backend-reading-path.md);全栈链路讲解见 [`docs/learning/full-stack-guide.md`](docs/learning/full-stack-guide.md)。

---

## 4. 核心支撑二:C++ 20 长连接服务(imserver)

### 4.1 定位与边界

- 自建 imserver 是唯一 IM 后端:WebSocket :9100 与 HTTP :9101;MySQL `chatapp_im` 库与 Redis DB2 保存会话、消息、序号、已读位点与配对镜像。
- imserver 是消息的唯一写者,Django 不写消息表。两侧可独立回退(回退 imserver 镜像 / 回退后端 SHA),没有 `IM_BACKEND` 开关与灰度名单。
- 技术栈为 C++20、boost::asio、MySQL 与 Redis;启动参数 `--migrate` 执行库表迁移;非回环监听需显式设置 `IM_ALLOW_PUBLIC_BIND=1`。

### 4.2 会话与消息模型

- **写入模型** —— 客户端发送经 WS 帧或 `POST /internal/send`;服务端在单个事务内分配会话内自增 `seq`、写入消息体、更新会话摘要,再向收发双方推送下行帧。客户端只依赖 `seq` 排序与补拉,离线重连按本地最大 `seq` 请求增量。
- **消息类型** —— 文本、图片、语音、表情与自定义消息(`kind=2 custom`,灰条 / 贴纸)。
- **消息能力** —— 会话列表四态;消息搜索(ngram FULLTEXT);撤回;多选删除;会话置顶与免打扰;输入中;文字敏感词;会话删除同步帧(`conversation_deleted`)。
- **已读回执** —— 事实来源为 `im_conversation_state.read_seq`(「我读到哪」),对端视角为 `peer_read_seq`;判定为「我方消息 `seq <= peer_read_seq` 即已读」;落库采用 `GREATEST` 语义,乱序旧帧不回退位点,落库后回读实库再广播;`read` 帧单独限流,超限静默丢弃;多端同步帧为 `self_read`。
- **连接池** —— 对 MySQL `wait_timeout` 做存活探测,`readyz` 探针同源。

### 4.3 鉴权与多端会话

- WS 握手与 `/im/api/*` 使用 JWT 与签名校验;令牌携带会话版本 `sv` 与端类型 `ct`,按 `(uid, client_type)` 与 `im_user.session_version` 比对,不一致返回 `40101`。
- 一个账号同时在线 1 台 App 与 1 个网页,同类端互顶;`kick_user(..., client_type=None)` 才踢全部;内部接口 `/internal/kick` 支持会话撤销与下线原因(`kicked` 帧的 `reason`)。
- 跨进程内部 API 使用 HMAC 共享密钥,签名串为 `ts\nMETHOD\npath\nbody`,带时间戳窗口;密钥与 Django `.env` 保持一致。

### 4.4 跨进程接口与回调

- **Django → imserver** —— `/internal/*` 系列:账号建号(`accounts/ensure`)、发送(`send`)、黑名单、配对、踢下线(`kick`)、会话版本(`session_version`)、注销清理(`delete_account`)、输入中(`typing`)与已读(`read`)等;`/internal/send` 以 `client_msg_id` 幂等去重。
- **imserver → Django** —— 仅 `POST /internal/push/new-message` 一个入口:同密钥 + 300s 窗口 + 按 `msg_id` 幂等;仅在「消息落库且目标不在线」时回调,推送通道固定 `off`。
- **只读关系接口** —— `/internal/pair_list` 与 `/internal/blacklist_list`。
- **探针与指标** —— `/internal/healthz`、`/internal/readyz`、`/internal/stats` 与 `/metrics`。

### 4.5 聊天媒体

- 聊天媒体不出公开 URL,使用限时签名地址(TTL 默认 3600),由 nginx `auth_request` 子请求 `/im/images/auth` 验签后放行;直链可撤销、不可枚举。
- 存储配额按库内 `bytes` 求和(单账号默认 200MB),检查在落盘之前,超限返回 `413 + 41301`;删除与 30 天过期回收不依赖计数列。`IM_MEDIA_PREFIX` 必须等于 `MEDIA_BASE_URL + /media/chat/`,否则发图 / 发语音返回 `42201`。

### 4.6 代码结构与工程形态

| 目录 | 职责 |
|---|---|
| `auth/` | JWT 解析与令牌校验 |
| `net/` | WS 服务端、HTTP 路由与守卫、协议帧定义(`frames.h`) |
| `service/` | 消息服务、会话注册表、推送通知器 |
| `store/` | MySQL 连接池、预编译语句、仓储与 Redis 客户端 |
| `util/` | HMAC、媒体签名、限流、敏感词、指标、日志、UUID、全文检索辅助 |

- `imserver/tests/fixtures/ws/*.json` 是 WS 帧协议的事实来源:imserver(`frames.h` 序列化)、App 与 Web 各自用真实解析路径消费同一份 fixture,任一端改变帧格式三轨同时变红。
- 测试分 unit / integration / WS / HTTP 四套,运行于 Docker(`imserver/docker-compose.test.yml`);C++ 注释块由 `scripts/check_cpp_comments.py` 门禁。

### 4.7 验证与运维

- 推之前运行 `scripts/verify.sh imserver`。
- 部署、升级、回退、健康检查、压测与排障见 [`docs/ops/imserver.md`](docs/ops/imserver.md);通读路线见 [`docs/learning/imserver-reading-path.md`](docs/learning/imserver-reading-path.md);IM 协议踩坑见 [`docs/pitfalls/im.md`](docs/pitfalls/im.md)。

---

## 5. 客户端

- **Flutter App**(`app/`):Riverpod、go_router 与 dio;`lib/core/` 为网络 / 错误 / 凭证,`lib/im/` 为 IM 抽象层,`lib/router.dart` 为路由表,`lib/features/` 为业务页面;测试以真实 provider 树与真实路由配合假网络与假 IM。
- **Vue 3 网页端**(`web/`):Vue 3、TypeScript、Pinia 与 Vite;`src/{api,stores,im,components,layouts,features}`;演示模式在未登录时以演示账号进入,跳过登录页与协议弹窗,手机浏览器亦可访问。
- 两端共用 `/api/v1` 与同一份 WS 帧契约;目录结构与测试形态见 [`AGENTS.md`](AGENTS.md) 与 [`docs/architecture.md`](docs/architecture.md) §9。

---

## 6. 技术选型与理由

| 层 | 选型 | 理由 |
|---|---|---|
| AI 搭子(Agent) | LangGraph + LangChain、TEI bge-m3、Qdrant | 状态图控制模型预算与工具授权，向量检索分离公共帮助和私人记忆，服务端复核引用与权限 |
| 业务后端 | Django 5.2 LTS + DRF | LTS 维护周期;ORM / 迁移 / admin 可直接承载运营审核台的鉴权体系 |
| 数据访问 | MySQL 8 | 唯一约束与 `CheckConstraint` 保证配对幂等与并发正确性;`EXPLAIN` 与索引可控 |
| 缓存 / 队列 | Redis 7 + Celery | 验证码、限流、候选池缓存、broker 分库隔离;跨系统副作用全部异步化 |
| 长连接 | 自建 C++20 imserver | 消息写入与广播需要可控的线程模型与背压策略;单后端、无灰度开关,回退方式是回退镜像 |
| 客户端 | Flutter | 自定义绘制密度高,绘制控制力优于 WebView;单代码库覆盖双端 |
| 客户端状态 | Riverpod + go_router | provider 可组合且不依赖 `BuildContext`,测试中可直接覆写依赖;路由集中声明 |
| 网络层 | dio + 自定义 Interceptor | 401 统一走刷新通道并做并发去重,是单设备登录落地的前提 |
| 网页端 | Vue 3 + TypeScript + Pinia + Vite | Flutter Web 实测不可行(IM 插件依赖 `dart:ffi`);桌面场景的构建链路与类型生态更完整 |
| 网页端测试 | Vitest + MSW + Playwright | 组件与 store 保持真实,只在网络层用 MSW 拦截;端到端运行构建产物 |
| 可观测 | Prometheus + Grafana + Alertmanager | 指标与告警链路自建,不引入 SaaS 依赖;告警落地为邮件,与日报共用通道 |
| 部署 | 阿里云轻量 2C2G + 面板托管 | 容量实测在该配置完成,升级触发条件写在决策记录中 |

---

## 7. 快速开始

**环境准备、后端 / 网页端 / App 的启动与常用命令、出签名包**:[`docs/standards/dev-commands.md`](docs/standards/dev-commands.md)。
**提交流程、CI 与 PR 规则**:[`CONTRIBUTING.md`](CONTRIBUTING.md)。
**推之前的验证入口**:[`AGENTS.md`](AGENTS.md) §三(唯一入口 `scripts/verify.sh`)。
**发版(版本号 / tag / Release)**:[`docs/ops/release.md`](docs/ops/release.md)。

> 开发期 `SMS_DEV_MODE=1` 时验证码固定 `123456`,不接短信服务商;`AUTO_APPROVE=1` 时上传照片自动过审。生产环境二者必须关闭,准入由 `accounts.PhoneAllowlist`(运营入口 `/ops/allowlist/`)收口。
> AI 搭子的模型配置、出站白名单与开关见 [`docs/ops/bot-model.md`](docs/ops/bot-model.md);搭子扩展默认关闭。

---

## 8. 测试与门禁

**验证入口只有 `scripts/verify.sh`**:改后端跑 `scripts/verify.sh backend`,网页端 `web`,imserver `imserver`,
App `app`,只改文档 / 脚本跑 `contract` —— 完整对照表在 [`AGENTS.md`](AGENTS.md) §三,门禁清单在
[`scripts/gates.toml`](scripts/gates.toml)(本地与 CI 调用同一个执行器)。

**测试形态与各层工具**见 [`docs/architecture.md`](docs/architecture.md) §9「测试形态:真实装配 + 假外部世界」;
违反即红的硬性约束见 [`AGENTS.md`](AGENTS.md) §四。

---

## 9. 部署、容量与运维

线上形态、nginx 三条硬要求与易错点、更新流程见 [`docs/ops/runbook.md`](docs/ops/runbook.md) §10
(备份与恢复见同文件 §5,准入名单见 §6,告警处置见 §1–§4)。

容量与告警口径的数字只在 [`docs/ops/capacity-and-reliability.md`](docs/ops/capacity-and-reliability.md);
观测栈配置见 [`docs/ops/observability.md`](docs/ops/observability.md)。**部署前必须运行
`python scripts/deploy_gate.py`**(只认合并后的 SHA 且该 SHA 的检查全部通过)。

---

## 10. 文档索引

**唯一入口是 [`docs/README.md`](docs/README.md)** —— 由 `scripts/docs_index.py` 扫描 `docs/`
生成(**禁止手改**;`python scripts/docs_index.py --check` 比对生成物,CI `contract` 轨拦截)。
按目录分组的文档清单、每目录份数与归档入口均在其中;本节不维护第二份手写列表,也不写任何手写计数。

按任务去向:待办 → [`docs/backlog/2026-11-03-todo.md`](docs/backlog/2026-11-03-todo.md);交付时间线 →
[`docs/milestones.md`](docs/milestones.md);接口 → [`docs/api/README.md`](docs/api/README.md);
某条事实谁说了算 → [`docs/standards/sources-of-truth.md`](docs/standards/sources-of-truth.md);
写文档的规范 → [`docs/standards/writing.md`](docs/standards/writing.md)。

---

## 11. 许可

以 [MIT](LICENSE) 许可开源。仓库在开源前做过全历史脱敏:服务器地址、口令、个人路径与商业化规划文档
在工作区与全部提交中被统一替换或移除,脚本见 [`tools/sanitize.py`](tools/sanitize.py),规则可复核。
基于本项目部署时,务必自行更换 `SECRET_KEY`、数据库口令与 IM 密钥,并关闭
`DEBUG` / `SMS_DEV_MODE` / `AUTO_APPROVE` 三个开发期开关。

**已知取舍**:照片存储使用本地磁盘(生产建议对象存储加 CDN);无深色模式(列为非目标);
iOS 仅工程层面就绪;**不做离线推送**(服务端保留设备 / 偏好接口与通道抽象,`PUSH_PROVIDER` 固定 `off`,
客户端不集成推送 SDK,未读状态由站内会话列表承担);AI 搭子支持只读 MCP 授权，默认关闭，隔离沙箱未启动;
备份的异地副本依赖内网设备,尚无对象存储预算。

---

## English Abstract

**HeyChance** (Chinese **好巧**) is a full-stack dating application whose centerpiece is an **AI companion agent** (「搭子」, `chatapp/bot/`), supported by two further cores: a **Django 5.2 + DRF** business backend and a **self-hosted C++20 IM server** for long-lived connections. A Flutter client and a Vue 3 web client share the same API.

**AI companion agent.** The companion uses the existing IM pipeline. A Celery worker runs a LangGraph state graph for each turn, from safety checks to output filtering and a final permission check. LangChain connects ChatOpenAI, OpenAIEmbeddings and Qdrant. Recent turns and session summaries complement private, binding-scoped vector memory. Optional product help retrieves reviewed articles from a separate versioned index and validates citations before delivery. A verified model can propose one `date_diff` StructuredTool call per turn. The gateway validates arguments and user intent before execution. If vector retrieval fails, ordinary conversation continues with available context and help questions receive a fixed response.

**Django backend.** Business state — accounts, profiles, photos, swipes, matches, feed, reports, notification preferences — is written only by Django into MySQL; cross-system side effects go through Celery tasks, with `im/tasks.py` as the single IM gateway. Every non-2xx response uses one envelope (`code` / `message` / `request_id`), and business codes derive from HTTP status codes. JWT access and refresh rotation, session versions checked on both REST and WebSocket entry points, two-level bans and an operator console protected by TOTP, IP allowlist and login lockout complete the backend.

**C++ IM server.** The IM server is the sole writer of conversations and messages: a single transaction allocates the per-conversation sequence, stores the message and updates the summary, then pushes downlink frames. Read receipts are single-writer with `GREATEST` semantics so late frames cannot move a pointer backwards; session versions are checked on both the WebSocket handshake and the HTTP API; Django calls a signature-verified internal API, and the only reverse callback is idempotent message notification. Chat media uses time-limited signed URLs verified by nginx `auth_request`. WebSocket frame fixtures are shared by the IM server, the App and the Web client so a frame change breaks all three CI tracks at once.

Engineering discipline is enforced by gates rather than convention: human-readable API docs are cross-checked against the URLconf, the OpenAPI document is generated and diffed in CI, client type definitions are verified against the schema, and every documented statistical number is computed by a script. Testing follows the rule of **real wiring against a fake outside world**: UI tests run the real provider tree and router with scripted network and fake IM adapters. The repository was sanitized across its entire commit history before being open-sourced ([`tools/sanitize.py`](tools/sanitize.py)).

Licensed under [MIT](LICENSE).
