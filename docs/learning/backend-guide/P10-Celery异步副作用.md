---
状态: 生效中
复核: 每批读完一批后
---

# P10 · Celery 异步副作用（约 2300 行）

> 上一批：[P09 自建 IM 抽象层与签名](P09-IM抽象层与签名.md) · 下一批：[P11 合规与封禁两级](P11-合规与封禁两级.md)
> 预计 2.5 小时 · 本批是所有"跨系统副作用"的汇聚点。读完你能回答：**为什么这个项目的响应能一直很快**

---

## §1 本批目标

1. 说出 Celery 的 broker / worker / task 三者关系，以及本项目为什么用 Redis 当 broker；
2. 解释"任务参数传任务相关的 id、任务内自己查库"这条纪律的原因；
3. 解释 `client` 返回 False → `tasks` 抛异常 → Celery 重试 这条链；
4. 说出 `request_id` 是怎么从 HTTP 请求传进 worker 的；
5. 知道**改了任务代码必须重启 worker**，以及 worker 启动必须带 `-Q`（否则只消费 default 队列）；
6. 说出"关系同步"为什么从"执行动作"改成"按 DB 真相收敛"，以及 `im_reconcile` 每日对账在做什么。

---

## §2 读前必建概念

### 1）三个角色 + 五个队列

| 角色 | 是什么 | 本项目的形态 |
|---|---|---|
| broker（消息队列） | 存"待执行任务"的中间件 | Redis 的 **DB1**（`CELERY_BROKER_URL`），测试环境 DB14 |
| producer（生产者） | 把任务推进队列的人 | Django 进程（视图 / service 里的 `task.delay(...)`） |
| worker（消费者） | 从队列取任务并执行 | 单独的进程：`python -m celery -A config worker -Q ...` |

`config/settings.py` 第 244–279 行把任务分到五个队列：

| 队列 | 放什么 | 路由示例 |
|---|---|---|
| `critical` | 必须最快的：封禁/踢下线/删除账号/关系收敛 | `im_sync_pair`、`im_sync_blacklist`、`ban_notice`、`kick_pending`、`delete_account` |
| `default` | 未路由的任务 | `notifications.tasks.send_sms_code` 等 |
| `notify` | 可以等的通知（限速 50 条/秒，`IM_NOTICE_RATE_PER_SEC`） | `send_match_notice_one`、`post_commented`、`post_replied`、`report_handled` |
| `bulk` | 最不急的：资料同步/导入/语音转码/对账 | `sync_profile`、`import_account`、`transcode_*`、`reconcile_relations` |
| `bot` | 感情 bot 的全部任务（通配 `bot.tasks.*`） | 只有跑 bot 时才需要订阅 |

**启动 worker 必须带 `-Q critical,default,notify,bulk`**（要跑 bot 再加 `,bot`）：不带 `-Q` 时 worker 只订阅 `default`，配对/评论/关系收敛这些任务会静静躺在 Redis 里没人消费——"worker 看着活着却什么都不做"。

**没有 worker 时**：任务只是躺在对应队列里，业务照常成功。**这正是"响应快"的代价与收益**：用户不等外部调用，代价是"最终一致"（通知可能晚几秒到）。

### 2）为什么参数必须是"任务相关的 id"

任务在**另一个进程**里执行，那里没有 `request`、没有当前用户对象，甚至可能在你入队后几秒才跑。传对象（不可序列化）、传 `request`（进程间不存在）都不行。所以纪律是：**只传 id，任务内自己查库**。好处是任务与"入队时刻"解耦，且天然幂等（重试时重新查最新状态）。

口径是**任务相关的 id**：多数任务是账号 id（`user_id`，以及随语义命名的 `reporter_id` / `owner_id` / `other_id` / `user_a_id` / `user_b_id`）；`post_commented` / `post_replied` 传评论主键 `comment_id`；唯一**不查库**的例外是 `delete_account`（用户行已删除，参数只能是 `im_user_id` 字符串，`im/tasks.py` 第 764 行起）。

### 3）重试策略的四要素

```python
RETRY_POLICY = dict(autoretry_for=(Exception,), retry_backoff=True,
                    retry_jitter=True, max_retries=5)   # im/tasks.py 第 62–63 行
```
- `autoretry_for=(Exception,)`：**任务体抛异常就自动重试**（所以任务体必须"失败就抛"，不能吞掉——这正是 P09 里 client 与 tasks 的分工）
- `retry_backoff=True`：指数退避（1s → 2s → 4s …）
- `retry_jitter=True`：加随机抖动，避免惊群
- `max_retries=5`：上限，超过就彻底失败（日志里能看到）

**例外**：两个语音转码任务（`transcode_chat_voice` 第 981 行、`transcode_profile_voice` 第 1030 行）用 `@shared_task(bind=True, max_retries=None)` 自己控制重试——坏文件重试多少次都是坏的，失败原因落到 `ChatVoice` 行上由客户端轮询。

### 4）`ACKS_LATE` 与"至少一次"语义

settings 第 236 行 `CELERY_TASK_ACKS_LATE = True`：任务**执行完才 ack**，worker 中途崩溃不会丢任务。代价是**任务可能被执行两次**（执行完了但 ack 没送到）。所以任务体必须**幂等**——本项目处处可见这个意识：
- `kick_pending`：先检查标记还在不在
- `ensure_account`：已存在就视为成功（P09）
- `sync_profile`：查不到资料就静默返回
- 关系收敛任务：读库算**最终状态**，投递几次结果都一样（见 §2 第 6 点）

### 5）`request_id` 怎么跨进程

`config/celery.py`（93 行）用三个 signal 把它串起来：
- `before_task_publish` → `_inject_request_id`（第 46–50 行）：把当前请求的 request_id 写进消息 header；
- `task_prerun` → `_bind_request_id`（第 53–70 行）：worker 侧从 header 取出并写进 contextvar；
- `task_postrun` → `_clear_request_id`（第 73–88 行）：清掉，避免串到下一个任务；
- 第 91–93 行用 `signal.connect(函数)` 显式注册（**不能用 `@装饰器`**，第 10–12 行注释解释了原因）。

### 6）关系同步：按 DB 真相收敛 + 每日对账

S3（2026-12）之后，`im_sync_pair` / `im_sync_blacklist` 不再"执行一个预设动作"，而是**在任务体里读库算出最终状态**再决定加/删（`_pair_expected` 第 188 行、`_blacklist_expected` 第 216 行）：
- 配对真相 = 有效配对（未解除、未互相拉黑）**或**存在未 closed 的 bot 绑定（`_bot_pair_expected` 第 157 行——bot 绑定有意不建 `Match`）；
- 黑名单真相 = 存在 `Block` 行 **或**软删除的 `Match` 行（解除配对后互相不可发）；
- 幂等 + 乱序安全：丢投递、消费中断、旧任务重试都不会把过时动作再执行一遍。

`im_reconcile`（`im/reconcile.py`，435 行；任务 `reconcile_relations` 第 1266 行）每天做一次**双向对账**：DB→IM 补缺 + 拉 `pair_list` / `blacklist_list` 删掉 IM 侧多余项。`CELERY_BEAT_SCHEDULE` 第 304–310 行配了它，但服务器没有常驻 beat 时挂 cron 跑 `manage.py im_reconcile`，两者调同一个函数。

---

## §3 精读清单

### 1. `config/celery.py`（93 行）——应用与"追踪 ID 渗透"

| 行 | 在干什么 | 要抓的点 |
|---|---|---|
| 24–26 | `app = Celery("chatapp")` + `config_from_object("django.conf:settings", namespace="CELERY")` + `autodiscover_tasks()` | 所有 Celery 配置来自 Django settings 且必须带 `CELERY_` 前缀；自动发现各 app 的 `tasks.py` |
| 29–43 | `@app.task def ping()` | 冒烟任务（返回 `"pong"`） |
| 46–50 | `_inject_request_id(headers=...)` | 入队时把当前请求的 request_id 塞进消息 header |
| 53–70 | `_bind_request_id(task=...)` | `task_prerun` 时取出并写进 contextvar |
| 73–88 | `_clear_request_id()` | `task_postrun` 时清掉（P03 讲过为什么必须清） |
| 91–93 | 三行 `connect` | 一一对应上面三个函数 |

> 这个文件只有 93 行，却实现了"**HTTP 请求 → 队列 → worker** 的日志串联"。P03 实验 4 留下的疑问（"任务日志怎么带上同一个 id"）在这里闭环。

### 2. `im/tasks.py`（1291 行）——**本册主体**

| 行 | 内容 | 要抓的点 |
|---|---|---|
| 1–32 | docstring | 六条设计要点：client 不抛/tasks 抛、参数是任务相关 id、统一 RETRY_POLICY（语音例外）、按端踢要带版本、灰条一个方向一个任务、关系任务同步最终状态 |
| 62–63 | `RETRY_POLICY` | 见 §2 第 3 点 |
| 65–66 | `KICK_PENDING_TTL=300`、`KICK_BACKSTOP_DELAY=20` | 标记有效期 / 兜底任务延迟（P09 讲过用途） |
| 69–89 | `kick_pending_key(user_id, client_type)` | 标记 key 的唯一构造点（**按端**，视图与任务共用） |
| 91–110 | `_require(ok, what)` | **把 bool 转异常的唯一入口**——"client 不抛 / tasks 抛"的分界实现 |
| 112–129 | `_user(user_id)` | 任务内查库；查不到返回 None（任务体据此静默返回） |
| 131–243 | `_match_pair_expected` / `_bot_pair_expected` / `_pair_expected` / `_blacklist_expected` | 关系真相的四个判定函数（见 §2 第 6 点） |
| 245–264 | `_notice_rate_limit()` | notify 类任务的限速（`IM_NOTICE_RATE_PER_SEC`，0 = 不限） |
| 266–306 | `send_match_notice_one` | 配对灰条，**一个方向一个任务**；先幂等补一次聊天权限再发；用户被删了静默返回 |
| 308–361 | `sync_blacklist_now` / `im_sync_blacklist` | 黑名单收敛（读库算最终状态） |
| 363–440 | `ban_notice` / `ban_lifted` / `report_handled` | 封禁通知（heavy 先发消息再踢，同一任务串行）、解封通知、举报处理通知（收件人是举报者） |
| 442–505 | `post_commented` / `post_replied` | 动态被评论/回复通知；参数是 `comment_id`；延迟导入避免 app 加载顺序问题 |
| 507–544 | `sync_profile(user_id, kind)` | kind=`nick`/`avatar`；拼绝对 URL 用 `MEDIA_BASE_URL` |
| 546–568 | `import_account(user_id)` | 新用户建号（P05 入队） |
| 570–676 | `kick_pending` / `kick_all_devices` / `kick_device` | 兜底踢、退出所有设备、按端踢；按端踢带 `client_type` 与版本，封禁/注销的 `client_type=None` 只断连接 |
| 678–728 | `sync_pair_now` / `im_sync_pair` | 配对收敛（读库算最终状态） |
| 730–762 | `sync_session_version` | 把某端会话版本同步给 imserver |
| 764–799 | `delete_account(im_user_id)` | 唯一不查库的例外（用户行已删除） |
| 801–979 | 语音转码辅助函数 | 暂存/归属/失败标记/发布等（配合 `im/transcode_queue.py`、`im/voice.py`） |
| 981–1084 | `transcode_chat_voice` / `transcode_profile_voice` | 语音异步转码（不套 RETRY_POLICY，自己控制重试） |
| 1086–1263 | `*_now` 同步辅助 | `ensure_account_now`、`pair_add_now`、`pair_remove_now`、`send_text_to_user_now*`、`typing_now`、`mark_read_now`（供 bot/视图在"必须立即拿到结果"时用） |
| 1266–1291 | `reconcile_relations(limit=0, only="")` | 每日对账任务，调 `im/reconcile.py::reconcile`，与 `manage.py im_reconcile` 同一实现 |

### 3. `notifications/`（tasks 251 行 + backends 79 行）

| 文件 | 行 | 内容 |
|---|---|---|
| `tasks.py` | 24–34 | `PUSH_SKIP_*` 常量、`PREVIEW_MAX=40`、`RETRY_POLICY` |
| `tasks.py` | 36–52 | `send_sms_code(phone, code)`：**同样的重试策略**，任务体只调后端 |
| `tasks.py` | 54–140 | 推送辅助：`like_cooldown_key`、`message_dedup_key`、`message_payload`、`_active_devices` |
| `tasks.py` | 143–249 | `send_push` / `send_message_push`：按设备与偏好发推送，记 `push_sent` / `push_skipped` 指标 |
| `backends.py` | 18–37 | `_mask_phone`：日志里号码打码 |
| `backends.py` | 38–61 | `ConsoleSmsBackend.send_code` 只打日志 |
| `backends.py` | 63–79 | `get_sms_backend()` 返回控制台后端（注释：M4 按配置选生产实现） |

> 读完后回答：**要接入真实短信商，改动范围是什么？**（答：在 `backends.py` 加一个类 + 在 `get_sms_backend()` 里按配置返回 + 在 settings 加一个开关。**调用方 `accounts/views.py` 一行都不用改**——这就是 P04 里"入队"这层间接的价值。）

### 4. 管理命令（`im/management/commands/`）

| 文件 | 行数 | 用途 |
|---|---|---|
| `im_send.py` | 71 | 以某人身份发消息（手测）：`--text` 与 `--notice` 互斥；失败 `CommandError` |
| `im_setup_system_account.py` | 40 | 创建"系统通知"账号（幂等） |
| `im_sync_nicknames.py` | 46 | 全量同步昵称到 IM |
| `im_sync_pairs.py` | 81 | **一次性回填**有效配对到 imserver（不管黑名单、不删多余项） |
| `im_reconcile.py` | 90 | **双向对账**（`--dry-run` / `--limit` / `--only pairs\|blacklist`） |
| `im_media_cleanup.py` | 308 | 清媒体孤儿文件（默认 dry-run） |
| `im_media_stats.py` | 59 | 媒体统计 |
| `voice_staging_migrate.py` | 171 | 语音暂存区迁移（升级必跑一次） |
| `voice_transcode_cleanup.py` | 195 | 清语音转码残骸（默认 dry-run） |

> `im_sync_pairs` 与 `im_reconcile` 的分工见 `docs/standards/dev-commands.md` §2，别混用。

### 5. 回看 settings（第 235–311 行）

| 行 | 配置 | 含义 |
|---|---|---|
| 235 | `CELERY_TASK_IGNORE_RESULT = True` | 副作用任务不需要结果 |
| 236 | `CELERY_TASK_ACKS_LATE = True` | 执行完才 ack（见 §2 第 4 点） |
| 237 | `CELERY_WORKER_PREFETCH_MULTIPLIER = 1` | 一次只预取一个任务 |
| 238 | `CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True` | 启动时 broker 没起来也会重试连接 |
| 242 | `CELERY_WORKER_SEND_TASK_EVENTS = True` | celery-exporter 靠事件流统计（改完必须重启 worker） |
| 250–275 | `CELERY_TASK_DEFAULT_QUEUE` / `CELERY_TASK_ROUTES` | 五队列路由（见 §2 第 1 点） |
| 279 | `IM_NOTICE_RATE_PER_SEC` | notify 队列限速 |
| 285–311 | `CELERY_BEAT_SCHEDULE` | bot 探针/关会话/主动消息 + 关系对账；没有常驻 beat 时走 cron |

---

## §4 动手实验

### 实验 1 · 起 worker，看它把自己介绍清楚

```powershell
cd D:\pycharmproject\chat_app\chatapp
python -m celery -A config worker -Q critical,default,notify,bulk -l info --pool=solo
```
**观察点**（banner）：
- `transport` 就是 broker 地址（DB1）；
- `results: disabled` 对应 `IGNORE_RESULT`；
- `[queues]` 段应有 **四行**：`critical` / `default` / `notify` / `bulk`；
- 任务清单证明 `autodiscover_tasks()` 生效（`im.tasks.*`、`notifications.tasks.*`、`bot.tasks.*` 等）。
> `--pool=solo`：Windows 上 Celery 的多进程池不好用，官方推荐 solo（`docs/standards/dev-commands.md` 也这么写）。

### 实验 2 · 让一个任务穿过队列（端到端）

保持 worker 运行，**另开终端**：
```powershell
# 触发"发验证码":请求路径只入队,真正执行在 worker
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/auth/sms/send `
  -ContentType 'application/json' -Body (@{ phone = "13900000009" } | ConvertTo-Json)
```
**worker 终端的预期输出**：
```
Task notifications.tasks.send_sms_code[...] received
[短信-控制台] phone=139****0009 code=123456
Task notifications.tasks.send_sms_code[...] succeeded in 0.0s: None
```
> ⚠️ 注意这一行**没有** `[request_id]` 前缀：它由 `notifications.backends` 这个 logger 打出，走的是 Celery 接管的 root logger（Celery 格式）。**本项目有两套日志格式**：Django 配置的（`accounts`/`im`/`chatapp.request` 三个 logger，带 `[request_id]`）与 Celery 接管的（不带）。要观察带 id 的任务日志，看 `im` 域的任务失败路径。

### 实验 3 · 亲手验证 `request_id` 进了消息 header

**先停掉 worker**（否则消息会被立刻消费走）：
```powershell
# 在 worker 终端按 Ctrl+C
```
```powershell
cd D:\pycharmproject\chat_app\chatapp
$code = @'
import os, json, django
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()
from config.request_id import set_request_id
from notifications.tasks import send_sms_code
import redis as redis_lib
from django.conf import settings

broker = redis_lib.from_url(settings.CELERY_BROKER_URL)
set_request_id("manualreq003")                 # 伪造"当前请求的 ID"
send_sms_code.delay("13800138000", "999999")   # 未路由 → default 队列
msg = json.loads(broker.lindex("default", 0))  # 队列里最老的一条
print("RESULT|request_id|", msg["headers"].get("request_id"))
broker.delete("default")                       # 清掉实验消息
'@
$code | python - | Select-String 'RESULT'
```
**预期输出**：`RESULT|request_id| manualreq003`
> 结论：`before_task_publish` 把 request_id 写进了消息 header。worker 侧 `task_prerun` 再把它绑回 contextvar——**这就是"一条请求的日志能跨越进程串起来"的机制**。注意队列名是 `default`（老文档里写 `celery` 是 Celery 默认队列名，本项目已改）。

### 实验 4 · 观察重试（破坏一个外部凭据）

```powershell
# 1) 把 .env 里 IM_SELF_INTERNAL_SECRET 临时改错(如末尾加一个 x)
# 2) 重启 worker(Ctrl+C 后重新起)
# 3) 触发一个 IM 任务:改自己的昵称(会入队 sync_profile)
Invoke-RestMethod -Method Patch -Uri http://127.0.0.1:8000/api/v1/users/me -Headers $H `
  -ContentType 'application/json' -Body (@{ nickname = "重试测试" } | ConvertTo-Json)
```
预期：worker 日志出现 `Received task ... sync_profile` → `Retrying ...` 若干次（退避 1s/2s/4s…）→ 最后 `Task ... raised unexpected: RuntimeError: IM ... 失败`，并在 `im` logger 里看到内部 API 调用失败（带 `[request_id]`）。
**改回 `.env` 后务必重启 worker**（配置在启动时读取），再触发一次确认恢复成功。
> 没有 imserver 时也会失败重试——这是观察重试的好办法，但别让队列积压太久。

### 实验 5 · 观察"无 worker 时任务积压"

```powershell
# 停掉 worker
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/auth/sms/send -ContentType 'application/json' -Body (@{ phone = "13900000010" } | ConvertTo-Json)
docker exec chatapp-redis redis-cli -n 1 LLEN default     # = 1(或更多):任务在排队,业务已 200
# 关系收敛任务在 critical 队列；配对灰条在 notify 队列
docker exec chatapp-redis redis-cli -n 1 LLEN critical
docker exec chatapp-redis redis-cli -n 1 LLEN notify
# 起 worker → 积压消息立刻被消费
```
> 这一步让你亲眼看到"**响应路径与外部调用解耦**"的物理形态：用户已经拿到 200，短信还在队列里等。
> 观察完记得 `docker exec chatapp-redis redis-cli -n 1 DEL default` 清掉测试消息。

### 实验 6 · 读任务的测试

```powershell
python manage.py test im.tests.ImTaskTests im.tests.ImSideEffectTaskTests im.tests.ImTokenTests --noinput
```
重点读 `im/tests.py`：
- `test_import_failure_raises_so_celery_retries` —— 测试名直接说明了设计意图；
- `test_ban_notice_heavy_sends_then_kicks` —— 断言"先发后踢"的顺序；
- `test_sync_profile_avatar_uses_absolute_url` —— 断言绝对 URL 拼接；
- 关系收敛与对账的用例（搜 `im_sync_pair` / `im_sync_blacklist` / `reconcile`）。

> 任务体测试的标准姿势：**直接调 `task.run(...)`**（不经过 broker），并 mock 掉 `im.client.*` / `self_client.*`（外部服务一次都不能真打）。

### 实验 7 · 关系对账

```powershell
python manage.py im_reconcile --dry-run
python manage.py im_reconcile --only pairs --limit 100
```
需要 imserver 在跑；`--dry-run` 只打印差异。有差异会打 `logger.warning`——有差异 = 某次关系变更的信号漏过，需要人看。

---

## §5 自查题

**Q1. 没有 worker 时，业务会失败吗？**

**参考答案**：不会。视图只做"写库 + 入队"，入队成功即返回成功（P04 的短信接口就是这样）。任务会积压在对应队列（Redis DB1）里，等 worker 起来后集中消费。代价是**最终一致**：用户看到"发送成功"时短信还没真发出去。唯一的例外是入队本身失败（broker 挂了）——那时 `sms_send` 会回滚并返回 50301（fail-closed，P04）。

**Q2. 为什么任务参数传的是 id，而不是对象或 `request`？**

**参考答案**：任务在另一个进程执行，没有 `request`、没有 ORM 对象可传（也不可序列化）。传 id 让任务与"入队时刻"解耦：重试时会重新查最新状态，天然更幂等。至于「传哪个 id」，口径是**任务相关的 id**：多数任务是账号 id（`user_id`，以及随语义命名的 `reporter_id` / `owner_id` / `other_id` / `user_a_id` / `user_b_id`），`post_commented` / `post_replied` 传的是评论主键 `comment_id`；唯一**不查库**的例外是 `delete_account` —— 它由注销流程在用户行已删除之后入队，参数只能是 `im_user_id` 字符串。

**Q3. `im/client.py` 返回 False，`im/tasks.py` 为什么要把 False 变成异常？**

**参考答案**：因为 Celery 的重试由**异常**触发（`autoretry_for=(Exception,)`）。如果 tasks 也吞掉失败，重试永远不会发生，任务会"静默丢失"。分层语义：client 负责不发疯，tasks 负责让队列知道"这次没成功"。

**Q4. `ACKS_LATE=True` 带来什么风险？项目怎么应对？**

**参考答案**：任务可能被执行两次（执行完但 ack 丢失时）。应对方式是**把任务体写成幂等的**：`kick_pending` 先查标记还在不在、`ensure_account` 把"已存在"当成功、`sync_profile` 是覆盖式写入、查不到对象就静默返回、关系任务读库算最终状态（不执行过时动作）。

**Q5. `request_id` 是怎么从 HTTP 请求传到 worker 日志里的？**

**参考答案**：三段。①`config/celery.py` 的 `before_task_publish` 把当前 contextvar 里的 id 写进消息 header；②worker 侧 `task_prerun` 从 header 取出并写回 contextvar；③`task_postrun` 清理。实测证据见 §4 实验 3。注意只有配置了 `RequestIdFilter` 的 logger（`accounts`/`im`/`chatapp.request`）才会把它打进日志格式。

**Q6. 改了 `im/tasks.py` 的代码，为什么必须重启 worker？worker 启动为什么必须带 `-Q`？**

**参考答案**：worker 是独立进程，任务代码在它启动时导入并常驻内存；Django 的 `runserver` 自动重载对 worker 无效。`-Q` 决定订阅哪些队列：不带 `-Q` 只订阅 `default`，而 IM 副作用被路由到 `critical` / `notify` / `bulk`，于是任务积压、worker 看起来活着却什么都不做（`docs/standards/dev-commands.md` §1 记录过这个现场）。

**Q7. 要把短信从"控制台后端"换成真短信商，需要改哪些文件？**

**参考答案**：在 `notifications/backends.py` 新增一个后端类、在 `get_sms_backend()` 里按 settings 开关返回它、在 settings 加配置项（可能还有凭据）。**调用方（`accounts/views.py`、`notifications/tasks.py`）一行都不用改**——任务只依赖 `send_code(phone, code)` 这个接口。

**Q8. 关系同步任务为什么读库算最终状态，而不是执行"加/删"动作？**

**参考答案**：队列是"至少一次"且不保证顺序：同一次关系变化可能投递多次、旧任务可能晚到。若任务执行的是预设动作（如 `pair_remove`），晚到的旧任务会把新建立的关系删掉；读库算"现在应该是什么状态"则投递几次、以什么顺序执行，结果都等于按 DB 当时算出来的那一个。每日 `im_reconcile` 再兜底修正漏投递的差异。

---

## §6 卡住时查哪里

| 需要 | 去处 |
|---|---|
| worker 启不来 / 任务不执行 / 重试行为 | [../../pitfalls/backend.md](../../pitfalls/backend.md)、[../../pitfalls/im.md](../../pitfalls/im.md) |
| 测试里怎么 mock 任务 | [../../pitfalls/testing.md](../../pitfalls/testing.md) |
| Celery 配置项语义 | Celery 官方 `configuration` 文档（一次只查一项） |
| 任务与接口的对应关系 | [../../api/im.md](../../api/im.md) |
| 命令权威口径 | [../../standards/dev-commands.md](../../standards/dev-commands.md) |
| 关系同步与对账 | [../../pitfalls/backend.md](../../pitfalls/backend.md)（关系同步） |

---

## §7 验收

1. 能画出"视图 → broker → worker → imserver"的完整链路，并指出每一步失败会怎样；
2. 能说出五个队列各放什么、worker 为什么要带 `-Q`；
3. 实验 2、3、5 亲手跑过：看到过任务被消费、验证过 header 里的 request_id、看到过任务积压；
4. 能解释"两套日志格式"的区别与原因；
5. 能说出关系同步"按 DB 真相收敛"与 `im_reconcile` 的作用；
6. 读过 `ImTaskTests` / `ImSideEffectTaskTests`，能说出关键断言在保护什么；
7. 笔记 `docs/learning/backend-notes/P10-Celery.md`，勾掉总纲 P10。
