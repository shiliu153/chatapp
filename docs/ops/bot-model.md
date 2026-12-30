---
状态: 生效中
复核: 每次改模型配置 / 运营权限 / 出站白名单时
---

# 感情 bot 的模型配置:权限点、出站白名单与审计

> 契约:[S8/S12 运营授权与出站收敛](../superpowers/archive/specs/2026-12-11-s8-s12-ops-auth-and-transcode-design.md) §A;
> 来源:[2026-12-10 代码安全与架构审查](../reports/2026-12-10-code-security-architecture-review.md) §S8。
> 本文是**运营与上线动作**的 owner;接口契约见 [docs/api/bot.md](../api/bot.md),
> 成本看板口径见 [capacity-and-reliability.md](capacity-and-reliability.md)。

一句话:**改模型**和**看记忆**从 S8 起是两项互不蕴含的权限;模型地址必须落在运营自己写下的
白名单里,而且域名要解析到公网地址。这两件事都在代码里判,不靠运营自觉。

## 1. 为什么要拆(问题出在哪)

改造前,`ops/decorators.py::staff_required` 只判 `is_staff`,而它同时护着两组能力:

| 能力 | 后果 |
|---|---|
| 保存 / 启停 / 设默认 / 测试连接模型配置 | 能改 `base_url` = 能决定 worker 把请求(以及 `Authorization` 头)发到哪儿 |
| 查看 / 删除 / 清空 AI 记忆 | 能读用户没打算给运营看的长期记忆原文 |

也就是说:任一能登录运营台的账号,同时拥有「改出站目的地」与「读用户长期记忆」。
前提是该账号已过运营登录的 IP / TOTP 边界,所以这是**权限粒度**问题,不是认证绕过 —— 但粒度粗到
一步就能把内网地址写进库里,仍然必须收。

## 2. 两个权限点(谁该有)

| 权限点 | 覆盖的动作 | 谁该有 |
|---|---|---|
| `bot.manage_model` | 保存配置、启停、设为默认、测试连接(以及服务器上的 `manage.py bot_set_model`) | **只给真正配模型的人**(通常 1 个) |
| `bot.view_memory` | 打开 `/ops/bots/memories/`、删除一条记忆、清空某个绑定的记忆 | 需要看记忆做用户支持的运营 |

两者**互不蕴含**;Django 的 `is_superuser` 仍然恒有全部权限(`has_perm` 直接放行),
所以已有超级运营不受影响。**普通运营账号必须显式授权**,否则那几页会 403。

授权有两种做法(选一种,都是幂等的):

```bash
# A. 在 /admin/ 里手工勾:认证和授权 → 组 → 新建组(如 bot-模型运维)→ 权限选
#    "bot | 模型配置 | 可管理感情 bot 的模型配置…" / "bot | 绑定 | 可查看感情 bot 的 AI 记忆…",
#    再把运营账号加进组。

# B. 服务器上一次性建两个组并授权(cwd=/www/wwwroot/chatapp/chatapp)
python manage.py shell -c "
from django.contrib.auth.models import Group, Permission
for name, codename in (('bot-模型运维', 'manage_model'), ('bot-记忆查看', 'view_memory')):
    group, _ = Group.objects.get_or_create(name=name)
    group.permissions.add(Permission.objects.get(content_type__app_label='bot', codename=codename))
print('ok')
"
# 然后把账号加进组:/admin/ 里改用户,或
python manage.py shell -c "
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
user = get_user_model().objects.get(phone='13900000000')
user.groups.add(Group.objects.get(name='bot-模型运维'))
print('ok')
"
```

> **列表页不受这两个点约束**:`/ops/bots/models/` 只要求运营台准入(它显示的是掩码后的密钥),
> 但没有 `bot.manage_model` 的人看到的是「只能查看」—— 操作按钮与新增表单按权限隐藏,
> 硬提交也只会 403(并留一条审计)。

## 3. 出站白名单(`BOT_LLM_ALLOWED_HOSTS`)

`.env`(cwd=`chatapp/`):

```bash
# 逗号分隔主机名,不带协议/路径
BOT_LLM_ALLOWED_HOSTS=wb.shiliu153.me
# 留空 = 按环境自动:生产(DEBUG=0 且非测试)拒绝、开发/测试放行;1 = 一律严格,0 = 一律放行
BOT_LLM_ALLOWLIST_STRICT=
```

判定只有一份实现:`chatapp/bot/outbound.py::validate_base_url`,三段调用方共用 ——
运营页保存、`manage.py bot_set_model`、worker 真正发请求前。判据依次是:

1. 协议必须是 **https**(出站带模型密钥,不接受明文降级);
2. 主机必须在 `BOT_LLM_ALLOWED_HOSTS` 里(大小写、尾部点不敏感);
3. 主机解析出的**每一个**地址都必须是公网:回环、私网、链路本地、
   `169.254.169.254` / `100.100.100.200`(云元数据)一律拒绝;`localhost` 一类别名与
   `metadata.google.internal` 这类主机名直接拒;
4. 解析失败也拒(fail-closed,「解析不了」不等于「公网」)。

配套的两条硬约束:

- **不跟随重定向**:请求一律 `follow_redirects=False`,3xx 直接判失败 —— 白名单只约束了第一跳,
  跟着 `Location` 走等于把目的地交给响应头。
- 对话请求以 `BOT_LLM_TIMEOUT`（默认 30 秒）为上限，增强路径按剩余预算收紧。健康探针发最小对话请求，超时 10 秒。
  异步记忆抽取使用独立的 `BOT_EXTRACT_TIMEOUT`（默认 60 秒），不继承对话 30 秒上限；失败原因写入
  `BotTurnTrace.extract_reason`（如 `timeout` / `invalid_json`），近窗口失败次数与明细在异常页展示
  （告警阈值 `BOT_EXTRACT_ALERT_FAILURES` 默认 3）。

本地模型服务(`http://127.0.0.1:...)` 也在拒绝范围内 —— 这是 fail-closed 的代价。
真要用本机模型,请给它一个公网域名并写进白名单,别把 SSRF 兜底关掉。

## 4. 上线动作(按这个顺序)

1. **先配白名单**:在 `chatapp/.env` 里写 `BOT_LLM_ALLOWED_HOSTS=<当前在用的模型主机>`
   (现网是 `wb.shiliu153.me`)。**漏配 = 全拒**,见 §5。
2. `python manage.py migrate`(迁移 `bot.0005_bot_ops_permissions` 建两个权限点;
   只建权限行,不动任何 `BotModelConfig` 行)。
3. 按 §2 建组 / 给**普通**运营账号授权(超级用户跳过)。
4. `collectstatic` 后重启 web 与 worker:白名单与严格开关都从 `settings` 读,不重启不生效。
5. 冒烟:运营页打开 `/ops/bots/models/`,「出站白名单」一行显示的就是刚配的主机;
   点一次「测试连接」,几秒后「健康」列应是「可用」。

回滚:代码回退即可(迁移反向会删掉两个权限点);`.env` 里多出的两个键旧代码不读,不用删。

## 5. 漏配白名单会怎样(fail-closed 的具体表现)

| 现象 | 原因 |
|---|---|
| 运营页保存模型配置 → **400**,提示里带「允许的主机:(未配置)」 | 名单为空 + 严格模式 |
| 「测试连接」也 400,且没有排队探针 | 入队前先过守卫(与保存同一份判定) |
| Celery 日志出现 `出站被拒绝 host=… reason=allowlist-empty` | worker 发请求前的守卫 |
| bot 一直不回复(轮次进 `deferred`),但接口全绿、进程健康 | 模型不可用 = 静默 deferred,这是既有降级设计 |

这不是故障,是设计如此:**宁可模型调不动,也不要让生产在没人注意时把请求发到任意地址**。
把主机写进 `BOT_LLM_ALLOWED_HOSTS` 并重启即恢复(不需要发版)。

`BOT_LLM_ALLOWLIST_STRICT=0` 是唯一的逃生口(与 `SMS_ALLOWLIST_STRICT=0` 同口径),
只用于封闭调试;生产**不要**设。

## 6. 审计:谁做了什么、谁被挡了

两处结构化日志,字段对齐,按 `operator=` 就能串起来:

| logger | 什么时候写 | 关键字段 |
|---|---|---|
| `ops.audit` | 每次过 `staff_permission`(**通过也写**) | `result=granted/denied`、`operator=`、`perm=`、`reason=(not-staff/missing-permission/anonymous)`、`view=`、`path=`、`ip=` |
| `bot.ops_views` | 每次保存 / 启停 / 设默认 / 测试 / 看记忆 / 删记忆 / 清空,以及被出站守卫拒绝 | `action=`、`operator=`、`config=`、`perm=`、`changed=`、`reason=(scheme-not-https/host-not-allowed/allowlist-empty/address-not-public/host-unresolvable/redirect-refused)` |

查法:

```bash
grep '运营授权' /www/wwwlogs/chatapp.log | grep 'result=denied' | tail -50
grep 'bot 运营动作' /www/wwwlogs/chatapp.log | grep 'reason=' | tail -50   # 出站被拒的记录
```

> 记忆相关的日志**不含记忆正文**:只记绑定 id、记忆点 id 与原因。要看内容就得进
> `/ops/bots/memories/`,而那一步本身也会留痕。

## 7. 排障对照

| 症状 | 先看这里 |
|---|---|
| 运营页某几个按钮点下去 403 | 该账号缺权限点(`ops.audit` 里 `reason=missing-permission` 会写明缺哪个) |
| 保存提示「主机不在白名单」 | `BOT_LLM_ALLOWED_HOSTS` 没写这个主机,或写成了 `https://host/`(只写主机名) |
| 保存提示「解析到非公网地址」 | 域名指向内网 / `127.0.0.1` / 云元数据;换公网域名,不要放宽守卫 |
| 「健康」列一直不可用 | `bot.agent.models` 日志的 `reason=`:白名单、DNS、证书、`BOT_LLM_TIMEOUT` 依次排查 |
| 探针日志 `拒绝跟随重定向` | 该地址回了 3xx;把 `base_url` 直接写成最终地址(带 `/v1`) |
| bot 总回「刚走神了,你刚说到哪儿了?」且 `finish_reason=length` / 正文为空 | 推理模型的 reasoning token 也计入 `max_output_tokens`;把配置上限调到 ≥2048(见 §11) |

## 8. 嵌入模型与向量库

在完成 `bot.0011` 迁移的环境中，持有 `bot.manage_model` 的运营人员可在
`/ops/bots/embedding/` 配置并启用默认的 `BotEmbeddingConfig`。使用
`https://embed.shiliu153.cn/v1`、`bge-m3`、1024 维，点击「测试连接」将探针送入 Celery。
对话探针与嵌入探针分别检查，后者需要确认返回维度。

- 对话、嵌入、向量库分别使用 `BOT_LLM_ALLOWED_HOSTS`、`BOT_EMBEDDING_ALLOWED_HOSTS` 和
  `BOT_QDRANT_ALLOWED_HOSTS`。向量库另需 `BOT_QDRANT_URL`、`BOT_QDRANT_API_KEY` 和可选的 `BOT_QDRANT_TIMEOUT`。
- 向量客户端由 worker 缓存。切换模型时先核对集合维度，重启 worker 并重建帮助索引。
  同维度的不同模型也可能使用不同向量空间，不能直接混用。
- 嵌入失败时检查探针、主机白名单、模型名和 TEI 批量限制。知识问答会返回固定提示，聊天仍可使用近轮和摘要。

部署参数、迁移与回滚见[向量服务手册](bot-vector-deploy.md)，知识库评测见[帮助知识库手册](bot-knowledge.md)。

## 9. 整轮对话回放评测(`bot_agent_replay`)

所有测评题统一放在 `chatapp/bot/data/eval/`，按职责分文件并由 `manifest.json` 分类
（`persona_*.json` / `knowledge.json` / `memory_*.json` / `replay_*.json`），唯一公开入口为
`bot/evaluation.py::evaluate()`。`bot/agent/replay.py` 与管理命令 `bot_agent_replay`
首期覆盖 8 个核心用例（D01 / M01 / M02 / K01 / K02 / T01 / T02 / R01），
逐轮走生产路径（图 `run_turn` → 任务层 `tasks._respond` → 模拟 IM 发送器），产出匿名逐轮记录。

```bash
# 全部 8 个核心用例（默认脚本模式：假模型 / 假嵌入 / 内存 Qdrant，不出网，事务内回滚）
python manage.py bot_agent_replay
# 单用例 + 结构化匿名 JSON（字段稳定，供下一轮版本对比）
python manage.py bot_agent_replay --case K01 --json
# 多步工具回放，核对两次独立计算、结果回填和最终回答
python manage.py bot_agent_replay --case T05 --json
# 重复 3 次只观察稳定性（不挑最好一次）
python manage.py bot_agent_replay --repeat 3
# 真实模型模式：用默认模型配置（单测不跑）
python manage.py bot_agent_replay --model real --case D01
```

- 每轮记录一行：运行 / 用例 / 轮次 / 终态 / 模型请求 / 工具请求与执行 / 发送尝试与成功 / 逐项断言（`pass` / `fail` / `未测`）/ 人评留空 / 失败位置与原因；未观测的值写 `null`，不填 0。
- 匿名红线：导出不含提示全文、原始模型返回、记忆原文、检索原文、工具参数与凭据。
- 断言复用同目录 `persona_dialogue.json` 与 `knowledge.json` 的口径；M01 / M02 关闭增强灰度（原话含「推荐」会被产品知识门短路），开关取值写进用例记录。
- 三种注入错误（错数字 T01 / 错引用 K01 / 重复执行 R01）与判定实现见 `bot/agent/replay.py`；不接入 CI 门禁。

## 10. 模型测评中心、运行追踪、异常管理与主备路由（Ops）

搭子 P1-A–E 把「可比较的测评报告、可定位的慢回复、可处置的异常与有条件的主备切换」搬进运营台；页面都是
Django 模板，只读写本库 / 缓存，不在请求路径调用模型或发起外部请求。

| 页面 | 用途 | 权限点 |
|---|---|---|
| `/ops/bots/evaluations/` | 新建 / 查看评测任务、进度与取消、版本对比、人工盲评、匿名 JSON/CSV 导出 | `bot.view_eval` / `bot.run_eval` / `bot.handle_eval` / `bot.review_eval` |
| `/ops/bots/traces/` | 按时间、追踪号、阶段、模型、原因、终态筛选；详情按时间展开事件与逐气泡确认 | `bot.view_eval`（只读） |
| `/ops/bots/anomalies/` | 待恢复、过期租约、部分投递、配置故障、MCP 熔断、连续扫描无进展、异步记忆抽取失败统计与人工处置 | `bot.view_eval` 查看；`bot.handle_eval` 处置 |
| `/ops/bots/routes/` | 按聊天 / 记忆抽取 / 会话摘要配置主备、仅记录 / 灰度 / 全量、灰度绑定与费用上限；查看候选资格、每配置熔断状态与最近切换 / 路由判定记录；一键停用 | `bot.view_eval` 查看；`bot.route_eval` 保存 / 停用 |

**评测执行器与测评中心（P1-A/B）**
- 评测任务走专用 Celery 队列 `bot_eval`（路由 `bot.eval_tasks.*`），由独立子进程
  `manage.py bot_eval_worker <run_id>` 执行；`bot-eval-scan-runs` 周期补投递与回收失联心跳。
  部署侧需要为 `bot_eval` 队列起独立 worker（部署脚本属主人改动）；跑对话链的 `bot` worker
  继续按原方式启动。只使用模拟模型时不会产生真实模型费用；真实模式需勾选确认。
- 快照固定代码提交、题库摘要、判分版本、提示 / 人设 / 模型配置版本、工具注册表版本、
  知识检索配置、时钟与开关；运行中快照变化会停止余下任务并保留已落库结果。
- 匿名结果只含题号、版本、枚举、数值与断言；盲评载荷（合成题面 + 脱敏气泡）单独表存储、
  最长 7 天，不进自动报告、指标或导出；CSV 单元格做公式注入转义。
- 常用命令：`python manage.py bot_eval_worker <id>`、`bot_eval_scan`、`bot_eval_compare`。

**运行追踪（P1-C）**
- 每轮一条 `BotTurnTrace`（匿名追踪号随机生成、一对一关联 `BotTurn`），记录事件接收、
  排队、锁等待、安全判断、上下文、记忆、知识、每次模型 / 工具调用、输出、发送与逐气泡
  确认、异步抽取的阶段、耗时、模型版本、调用数、降级与原因。只存元数据，不存用户原文、
  模型正文、提示全文、工具参数 / 结果或异常正文；模拟 IM 的发送耗时仅代表服务端调用。
- 清理：`BotTurnTrace` 保留 `BOT_TRACE_RETENTION_DAYS`（默认 14 天，任务
  `bot.tasks.prune_turn_traces` / 命令 `bot_prune_turn_traces`，Beat 每小时一次）；
  `turn` 外键 CASCADE，轮次清理 / 账号注销一并删除。
- 用量看板（`/ops/bots/usage/`）补列失败模型调用、上游未返回用量的调用、主备切换调用
  （P1-E 已接入 `switch_calls`）与异步抽取 / 摘要的 token 与辅助成本；调用计数按尝试增量写入，因此失败 /
  deferred 轮次也会计数。`BOT_EVAL_CHILD=1` 的评测隔离子进程不写用户用量表，测评与用户
  业务分账。

**异常管理与人工处置**
- 异常页分类展示待恢复轮次、最老等待、过期租约、部分投递 / 待续发、配置故障（鉴权 / 策略 /
  密钥失败、默认模型不可用、MCP 配置停用）与 MCP 熔断（`bot:mcp:<key>:open` 未到期）；
  每条给出下一次动作与不可重试原因。另列「记忆抽取（异步）」统计：近窗口 `extract_outcome=failed`
  次数 / 尝试次数 / 失败率与最近失败明细（含 `extract_reason`），不并入待恢复或部分投递口径，
  只用于提示检查抽取用途模型、超时与 worker 队列。
- 周期扫描把命中的绑定集合写入缓存；连续两次集合不变且队列仍有到期项时提示运营（扫描进度
  变化或清空自动清零）。
- 人工处置只有两个 POST 动作：`requeue`（重新排队生成）与 `resume`（只续发剩余气泡，
  不重新调用模型 / 检索 / 工具）。动作通过 P0 的 `handle_turn` / `recovery.dispatch_wakeups`
  与投递记录执行，不开放任意重放工具；失效绑定、记忆版本变化（含已清空）、原文 / 气泡已
  打码清空、已有工具外呼记录、已有更新回复、超过有效恢复期、尚未到重试窗口等一律拒绝并
  给出原因。

**主备模型路由（P1-E）**
- 配置页 `/ops/bots/routes/` 按用途各一行 `BotModelRoute`（`chat` / `extract` / `summary`）：
  - `off`：完全回退现有默认配置与 P0 路径；**一键停用**（`POST /ops/bots/routes/disable-all`）
    会关闭全部用途并清除路由熔断状态，下一轮立即恢复原路径。
  - `observe`：按路由主用选择模型，只记录本轮判定（trace `route` 事件 `outcome=observe`；
    主模型健康成功也记一条 `reason=primary_ok`、`eligible=false`；失败时记 `eligible` 与原因码），
    **不发送备用请求**。列表为空只表示没有进入路由的轮次，不代表没有流量。
  - `gray`：仅 `gray_bindings` 白名单内的绑定实际切换；`all`：全部绑定。**首期仅聊天开放
    `gray` / `all` 实际切换**；抽取与摘要可保存主用 / 备用配置，只允许 `off` / `observe`。
- 候选资格每次运行时重新校验，缺一不可：备用已启用、探针健康（`llm_available` 且未打开
  5 分钟探针熔断）、出站地址通过白名单 / 公网校验、数据处理范围（`BotModelConfig.data_scope`，
  迁移 `0025` 默认 `chat,extract,summary`）同时包含该用途、通过对应**真实对话评测**
  （`mode=real`、`kind=chat`、已完成、全部通过且无未测项）且评测快照仍匹配当前配置版本
  （`config:{id}:{updated_at}`、模型名、温度、输出上限、`tools_verified`）；本轮向模型提供工具时
  备用还必须 `tools_verified=True`。修改模型配置会改变版本，原评测自动失效，需重跑评测后再启用。
  聊天 `gray` / `all` 保存前会预检启用、出站、数据范围与评测结构资格；健康、工具能力、
  阶段、预算与熔断仍在运行时检查。
- 主模型遇到允许恢复的故障（连接失败、超时、5xx、429）或探针熔断 / 路由熔断打开时，先检查
  执行阶段、剩余时间、调用次数与单轮费用上限（`max_turn_cost_micros`，按已用 token 与备用
  输出上限估算），通过后用**一次备用请求替代 P0 的一次重试**；同轮最多切换一次，顺序调用，
  不并发抢答。**禁止切换**：危机 / 破甲固定路径、鉴权 / 策略拒绝、上下文版本变化、已发气泡、
  已有工具执行或结果不明、预算 / 时间 / 费用耗尽。主备都失败时按备用失败进入 P0 的
  `deferred` / `failed` 流程。
- 按模型配置分别记录符合条件的失败（`bot:route:fail:<config_id>`）：连续
  `BOT_ROUTE_FAILURE_THRESHOLD`（默认 3）次后暂停该配置 `BOT_ROUTE_COOLDOWN_SECONDS`（默认 60 秒，
  `bot:route:pause:<config_id>`）；冷却结束进入半开，只允许一个探测请求
  （`bot:route:probe:<config_id>`，锁 TTL `BOT_ROUTE_PROBE_LOCK_SECONDS` 默认 60 秒）。探测成功清零；
  探测失败重新暂停。主备故障互不影响；主用恢复后灰度内下一轮重新用主用。两边都不可用则进入
  P0 恢复 / 到期重试。周期 `probe_llm` 会同时探测默认配置与路由主用 / 备用（`routing.probe_targets`）。
- 评测任务锁定被测版本：`BOT_EVAL_CHILD=1` 的隔离子进程与 `bot_agent_replay` 回放上下文都通过
  `routing.evaluation_locked()` 关闭路由，不参与自动切换，也不会被路由主用替换。切换次数记入
  `BotTurnTrace.switch_calls` 与 `BotUsageDaily.switch_calls`；trace 新增 `route` 阶段事件
  （`switch` / `observe` / `blocked` / `primary_ok`），只存受控枚举与配置 id，不存提示、正文、密钥或地址。
- 常用配置：`BOT_ROUTE_FAILURE_THRESHOLD`、`BOT_ROUTE_COOLDOWN_SECONDS`、
  `BOT_ROUTE_PROBE_LOCK_SECONDS`、`BOT_ROUTE_FAILURE_TTL_SECONDS`。迁移 `0025` 上线前需执行
  `migrate`；改动 worker 调用链后重启跑对话链的 worker / beat。`bot.route_eval` 权限点由
  `0022` 创建，普通运营账号需显式授予。
- 排障：页面候选未通过按原因码（`eval_missing` / `eval_stale` / `data_scope_mismatch` /
  `outbound_blocked` / `tools_unverified` / `backup_unhealthy` 等）逐项处理；运行追踪详情
  按 `route` 阶段查看本轮 `switch` / `observe` / `blocked` 判定与原因。
- 新增迁移 `0020`–`0025` 上线前需在评测库 / 生产库执行 `migrate`；Celery Beat 条目
  `bot-eval-scan-runs` 与 `bot-prune-turn-traces` 生效需要重启 beat。涉及迁移与权限的改动
  按仓库规则由人审合并。
- 部署注意（2026-12-29 生产实况）：独立 `bot_eval` worker 若由 supervisor 启动、环境没有
  `HOME`，需在系统级 `/etc/gitconfig` 配 `safe.directory=/www/wwwroot/chatapp`（或给 worker
  配 HOME），否则快照里的 `code_sha` 为空，真实测评会报 `input_changed`。评测任务由
  `BotConfig.ready()` 导入 `bot.eval_tasks` 后注册，worker 启动日志的 `[tasks]` 应出现
  `bot.eval_tasks.run_eval` / `bot.eval_tasks.scan_eval_runs`。
- 真实评测与周期探测（2026-12-29 实测）：crontab 的 `bot_probe_mcp` 每 10 分钟运行一次，
  `mcp/operations.py::probe()` 无论工具目录是否变化都会 `BotToolRegistryState.bump()`；正在运行
  的真实 `core` 等评测会因快照 `input_changed/tool_registry_revision` 中止（#1051 验收时 #10/#11
  即跨过 16:40 探测点失败）。修复前安排真实评测应避开整十分钟窗口；不要用改 snapshot 或跳过
  LiveGuard 的方式绕过。

## 11. 推理模型的输出上限与「走神」兜底

- **reasoning token 也计入 `max_output_tokens`**：该字段限制模型单次响应的总输出预算，
  推理模型（默认 `cn:hy4flash-free`）的 reasoning token 与最终正文共用这份预算，不是只限制正文。
- **上限太小会空正文 → 走神兜底**：`max_output_tokens` 过小（历史默认 800）时，推理可能耗尽全部
  输出预算，上游返回的正文为空（通常伴随 `finish_reason=length`）；bot 没有可发送的正文，便会回复
  固定兜底「刚走神了,你刚说到哪儿了?」。**建议 `max_output_tokens ≥ 2048`**。
- **2026-12-23 生产排障**：默认模型 `cn:hy4flash-free` 的配置 #1 原为 800，出现正文为空与走神兜底；
  临时把生产配置调到 2048 后，`bot_persona_eval` 10/10 通过。排障时先核对默认配置的
  `max_output_tokens ≥ 2048`，确认模型返回是否 `finish_reason=length` / 正文为空，不要先改兜底话术。
- **代码默认值与迁移**：`BotModelConfig.max_output_tokens` 的默认值已从 800 提高到 2048，配套迁移
  `0027_alter_botmodelconfig_max_output_tokens` 只改模型默认值，不会重写已有配置行；库里已有配置请在
  `/ops/bots/models/` 或 `manage.py bot_set_model` 中确认输出上限。运营页新增配置的占位提示同步为 2048。
