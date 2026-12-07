# 感情 bot 实施计划

> **Spec**:[2026-12-03-emotion-bot-design.md](../specs/2026-12-03-emotion-bot-design.md)(v2.1,含 §0 决策与 §12 输入清单)
> **Goal**:在现有 IM 里跑通「多个人设 + 真人感 + 字符记忆」的情感 bot,从 P0 聊起来做到 P3。
> **栈**:P0/P1 = `backend`;T12 = `imserver`;P2 = `app` / `web` 各一单;`deploy/**` 只由主人改。
> **验收命令**:见 §3;每个 Task 结束跑该 Task 的命令并提交,再进下一个。

---

## 0. 执行记录（2026-12-06 回填）

| 批次 | 单 | 合并 SHA |
|---|---|---|
| P0（T1–T8） | #581 → PR #582 | `ffeca23` |
| P1 imserver（T12 前半，`/internal/typing` + `/internal/read`） | #584 → PR #585 | `c542c89` |
| P1 backend（T9–T11，Qdrant 记忆 / 抽取 / 记忆接口） | #583 → PR #587 | `dd2f9aa` |
| T12 后端接线（`im` helper + bot 的 typing/已读） | #586 → PR #588 | `eb76278` |
| P2 页面规范 | PR #589 | `b2b297c` |
| P2 App（T13） | #590 → PR #595 | `518989d` |
| P2 Web（T14） | #591 → PR #593 / #598 / #619 | 见该行下方明细 |

- T12 在计划里写的是「imserver + `im/tasks.py` 加 helper」，跨了两条栈；实际拆成 imserver 单（#584）+ backend 接线单（#586）两单做，见 `docs/superpowers/specs/2026-12-03-emotion-bot-design.md` §8.3。
- `contract` 轨在 **Windows 检出**上会因 CRLF 在 `design-tokens` 上假红；判断绿只看 **Linux 检出**或 CI。


---

## 1. 架构一句话

bot 是普通 `User`(`u{id}`),消息走现有 IM;用户发给 bot 的消息由 imserver 的「离线新消息」事件回调 Django;Django 在 `bot` 队列里聚合、拼 prompt、调 OpenAI 兼容模型(`cn:hy4flash-free`)、分条发回;长期记忆存 Qdrant 文档库,用字符 bigram 检索,不调 embedding。

## 2. Global Constraints

1. **响应路径禁止第三方调用**:LLM、Qdrant 只能在 Celery 任务里;内部事件入口只做验签 + 入队 + 202。
2. **IM 副作用唯一入口 `im/tasks.py`**:bot 回复走新增的同步 helper `send_text_to_user_now(...)`,`bot/` 不直接 import `im_client`。
3. **不新增 `POST /bots/{id}/messages`**:消息必须走 IM WS,否则历史/未读/引用分叉。
4. **记忆不进 MySQL**:只存 Qdrant;MySQL 只留 turn/session/usage/审计/配置。
5. **不改 `Match` 语义**:用户与 bot 的关系用 `BotBinding`。
6. **文档门禁**:新增 `.py` 必须有模块/函数 docstring;新增 `/api/v1` 接口必须同改 `docs/api/bot.md` 并重生成 `openapi.yml` 与 `web/src/api/schema.d.ts`;新增接口/文档后先 `python scripts/facts.py --write`。
7. **部署**:`CELERY_TASK_ROUTES` 加 `bot` 队列、worker 加 `-Q bot`;`deploy/**` 由主人改,PR 里写成交接项。
8. **UI**:`app` 改动开 draft PR,等模拟器验收,不得声称 ready。

## 3. 验收命令

| 栈 | 命令 |
|---|---|
| backend | `scripts/verify.sh backend` |
| imserver | `scripts/verify.sh imserver` |
| app | `scripts/verify.sh app` |
| web | `scripts/verify.sh web` |
| 只改文档 | `scripts/verify.sh contract` |

---

## 4. P0 —— 能聊起来(`backend`)

### T1 骨架、模型、配置、指标

- [x] 新建 `chatapp/bot/`(`apps.py`、`models.py`、`__init__.py`),`INSTALLED_APPS` 追加 `bot`。
- [x] 十张表(§7.1):`BotPersona`、`BotInstance`、`BotBinding`、`BotSession`、`BotTurn`、`BotFeedback`、`BotUsageDaily`、`BotCrisisEvent`、`BotProbeEvent`、`BotModelConfig`。
- [x] `config/error_codes.py` 加 `40303` / `40304` / `40404`;`config/settings.py` 加 `BOT_*`(§8.5);`CELERY_TASK_ROUTES` 加 `bot`;`config/metrics.py` 的 `QUEUES` 加 `bot`,新增 §10.1 的计数器。
- [x] 迁移 + `admin.py`。

**验收**:`python manage.py makemigrations --check --dry-run` 无待生成;`scripts/verify.sh backend` 绿。

### T2 原型、名字池、城市表、头像

- [x] `bot/data/personas/*.json` 16 份(§4.4 名单),字段按 §4.4 的 schema。
- [x] `bot/data/names_female.txt` / `names_male.txt` 各 300 个;`cities.json`(约 60 城 + 邻居);`avatars.json`(原型 → 2 张)。
- [x] `bot/assets/avatars/` 32 张 1024×1024,AI 生成、非真人;主选 [SFHQ](https://github.com/SelfishGene/SFHQ-dataset)(合成、1024×1024、无肖像权),备选 [UI Faces AI](https://www.uifaces.co/)(DALL-E,可商用);`avatars.json` 记 `source` / `license`;`bot_seed` 复制到 `MEDIA_ROOT` 并生成 `avatar_url`。
- [x] `bot_seed` 只种**原型与数据文件**,不建用户;人设 linter(必填、长度、禁用词、示例对话 ≥2 组)。

**验收**:`bot_seed` 跑两遍结果一致;linter 对坏数据报错;`scripts/verify.sh backend` 绿。

> **T2 遗留(2026-12-07 模拟器手测发现)**:`chatapp/bot/assets/avatars/` 下的 **32 张图不是 AI 人像,
> 是程序生成的占位图**(图里写着「占位图·待替换」,`bot/personas.py` 的模块注释也写明「当前是程序生成的
> 占位图」)。App 与 Web 两侧渲染都正确(按 `avatar_url` 加载),但**用户看到的是一个大的字母占位圆**,
> 与本 Task 勾的「AI 生成、非真人;主选 SFHQ」不符。换图只需改 `bot/data/avatars.json` 的清单与
> `assets/avatars/` 下的文件(重跑 `bot_seed` 即同步到 `MEDIA_ROOT`),**但上线前必须换掉**。

### T3 模型配置与在线健康

- [x] `BotModelConfig` 加解密(`BOT_SECRET_KEY` → Fernet),接口/页面不回显明文。
- [x] `bot_set_model` 命令:写入 `base_url=https://wb.shiliu153.me/v1`、`model=cn:hy4flash-free` 与加密 key。
- [x] `/ops/bots/models/`:列表、编辑、测试连接、启停、设默认、审计。
- [x] `bot.tasks.probe_llm`(beat 60s)写 `bot:llm:ok`;熔断 `bot:cb`。
- [x] `users.presence.get_presence` 对 bot 覆盖 `online`(§0.1);`presence_status` 不写死。

**验收**:单测覆盖「探针成功/失败/连续失败 3 次」「bot online 随探针变化」;`scripts/verify.sh backend` 绿。

### T4 绑定、推荐与自动匹配

- [x] `GET /bots/recommended`(§8.1 的 7 条规则)、`POST /bind`、`DELETE /bind`、`PATCH /binding`、`GET /status`。
- [x] 预览与绑定用**同一个 seed**(`hash(user_id + date + slug)`)抽样名字/城市/职业/年龄/头像;名字避开已有 `display_name`。
- [x] `/bind` 内创建 `User`/`Profile`/`BotInstance`/`BotBinding`,同步 `ensure_account + pair_add`(走 `im/tasks.py` helper),`on_commit` 排 `open_binding`;失败回滚 + 503。
- [x] `bot_sync_pairs` 命令;`bot:uids` 在 bind/retire 时增删。

**验收**:API 单测(幂等、40303/40304、预览与绑定一致、性别/年龄/兜底、名字去重);`docs/api/bot.md` 初版;`scripts/verify.sh backend` 绿。

### T5 内部事件分支

- [x] `notifications/internal.py` 的 `new_message` 加 bot 分支:命中 `bot:uids` → `msg_id` 去重 → `RPUSH bot:pending` → 去抖排 `handle_turn` → 202;非 bot 走原推送路径不变。
- [x] bot 收件人时 `preview` 放宽到 `BOT_MAX_INPUT_CHARS`;`kind != 1` 记 `skipped` + 频率受限的兜底提示。
- [x] 单测:重复事件只入队一次、非 bot 不受影响、验签失败仍 401。

**验收**:`scripts/verify.sh backend` 绿;`docs/ops/push.md` 补 bot 分支说明。

### T6 `handle_turn` 全链路

- [x] `bot/llm.py`:OpenAI 兼容 chat,超时/重试/熔断/usage 记账。
- [x] `bot/prompt.py`:确定性拼装(人设 → 画像 → 记忆 → 摘要 → 近轮 → 输入),按 §6.4 预算裁剪。
- [x] `bot/services.py`:锁、pending 聚合、session、`mood`、开关。
- [x] `handle_turn`:聚合 → 危机/健康检查 → 生成 → 输出过滤 → 分条发送(打字延迟)→ 记 turn → 排 `extract_memory`;失败 `deferred`。
- [x] `resume_deferred`(§5.8):恢复后合并最近一条、`superseded` 旧的、延迟措辞、24h 过期。

**验收**:假模型 + 假 IM 的单测覆盖:连发聚合、锁、危机、deferred/resume、发送 40302、重试;`scripts/verify.sh backend` 绿。

### T7 防破甲

- [x] `bot/safety.py`:输入规则表、五条模板、输出元信息过滤、`BotProbeEvent`。
- [x] 危机分支优先于人设;输出过滤命中先重生成一次。
- [x] 表驱动单测:七类攻击各至少一条,断言「先否定 + 转移」且不泄漏内部词。

**验收**:`scripts/verify.sh backend` 绿。

### T8 接口文档与契约

- [x] `docs/api/bot.md`(9 个接口的参数表 + 示例 + 错误码)、`docs/api/README.md` 接口一览表补行。
- [x] `python manage.py spectacular --file ../docs/api/openapi.yml --validate`;`python scripts/gen_web_schema.py`;`python scripts/facts.py --write`。
- [x] `docs/ops/push.md` 更新 bot 分支;`docs/pitfalls/backend.md` 加一条「bot 轮次锁与 deferred」。

**验收**:`scripts/verify.sh backend` + `scripts/verify.sh contract` 绿。

---

## 5. P1 —— 记得住(`backend`)

### T9 Qdrant 文档库与字符检索

- [x] `bot/qdrant.py`(或 `memory.py`):payload-only collection `bot_memory_v1`、payload 索引、scroll、upsert、delete-by-filter、快照说明。
- [x] 字符打分(§0.2):bigram Dice + tag + 显著度 + 新近度;`lexical < 0.05` 回退。
- [x] 降级:Qdrant 不可用只带近轮 + 摘要。
- [x] `bot_prune_memory` 命令。

**验收**:单测用内存假实现覆盖打分排序、去重、过期裁剪、删除后读不到;`scripts/verify.sh backend` 绿。

### T10 记忆抽取、画像、摘要

- [x] `extract_memory`:低温度 JSON、confidence/salience 门槛、PII 打码、`content_hash` + 模糊去重、显式「记住/忘掉」。
- [x] 画像点 `kind=card`:白名单键、列表追加去重、标量高置信覆盖。
- [x] `summarize_session` + `bot_close_idle_sessions`;摘要失败不影响回复。

**验收**:单测覆盖合并规则、`memory_enabled=false` 零写入、摘要失败;`scripts/verify.sh backend` 绿。

### T11 记忆接口与运营台

- [x] `GET/DELETE /bots/{id}/memories`、单条删除、清空;`?purge=1`。
- [x] `/ops/bots/` 记忆查看/删除、危机事件、破甲事件。

**验收**:`scripts/verify.sh backend` 绿;`docs/api/bot.md` 同步。

### T12 imserver:typing 与 read(单独一单,`imserver` 栈)

- [x] `POST /internal/typing`(复用 `typing_frame`)与 `POST /internal/read`(复用 `mark_read`),HMAC 同口径。
- [x] `im/tasks.py` 加对应 helper;`docs/ops/imserver.md` 补内部 API。
- [x] C++ 注释块按 `docs/standards/cpp.md`。

**验收**:`scripts/verify.sh imserver` 绿;`python scripts/check_cpp_comments.py --check` 绿。

---

## 6. P2 —— 有入口(`app` / `web`)

### T13 App 发现页卡片与记忆页(`app`)

- [x] 发现页 bot 卡片(名字/一句话/在线点),点卡片 = bind + 进聊天。
- [x] 聊天页复用现有;「正在输入」/已读由 T12 驱动。
- [x] 记忆管理页(列表/删除/清空/开关)。
- [x] 按 Ember;开 draft PR,等模拟器验收。

**验收**:`scripts/verify.sh app` 绿 + 模拟器逐页手测(留给人验)。

> **T13 状态(2026-12-07 更新:已合并 `518989d`)**:代码与 CI(#595,`app` 栈)早在 2026-12-06 就绿,
> 卡的是「**App 可见改动必须模拟器手测**」这道门。2026-12-07 主人授权本机会话代为验收:本机拉起
> Pixel_7(`emulator-5554`)+ 真后端栈(Django / MySQL / Redis / **imserver** / Qdrant / `bot_seed`),
> debug 包按 `--dart-define=API_BASE=http://10.0.2.2:8000/api/v1` 构建,六条手测项逐页跑过并截图
> (证据在分支 [`screenshots/595`](https://github.com/shiliu153/chatapp/tree/screenshots/595),
> 结论贴在该 PR 的验收评论里),随后 squash 合并。
>
> 手测新发现的三件事(都不在本单范围内,已记入下面的 T2 遗留与「P2 收口」):
> ① **32 张 bot 头像仍是占位图**;② bot 会话在**收到第一条消息之前**标题是原始 id(`u9` / `u10`);
> ③ 360×640dp 下发现页**空态的「刷新」被底栏压住一半**(卡片与两入口行本身不溢出,本单限高改造生效)。

### T14 Web 同款(`web`)

- [x] 发现页卡片、记忆页、在线点(PR #593)。
- [x] `vue-tsc` / eslint / vitest 全绿。
- [x] 记忆开关改走只读 `GET /bots/binding`,不再用空 body 的 PATCH 当读(PR #598)。
- [x] 点赞点踩入口(PR #619;数据源是新增的 `GET /bots/turns`,见下)。

**验收**:`scripts/verify.sh web` 绿。

> **P2 期间补的两个后端接口**(计划里没列,因为写计划时还没发现缺):
> - `POST /api/v1/bots/feedback`(#613 → PR #614):设计稿 §8.1 九个接口里唯一没实现的那个,
>   也是 P3「情绪阶梯调优」的唯一数据源;
> - `GET /api/v1/bots/turns`(#618 → PR #620):客户端拿不到 `turn_id`(`BotTurn.bot_msg_id`
>   回填后才有的映射能力),没有它点赞点踩入口永远不渲染。

> **P2 收口(2026-12-07)**:App 侧 T13 随 PR #595 合并(`518989d`),P2 两条栈全部落地。
> 手测带出三个**不在 P2 范围内**的问题,已分别记在上面 T2 遗留与这个收口段:
> ① bot 头像仍是占位图(上线前必换,见 T2 遗留);
> ② **bot 会话在收到第一条消息前,聊天页标题是原始 id**(`u9` / `u10`):标题降级链的第三级是
> IM 会话名,而会话行要等第一条消息才建,bot 又不在 `GET /matches` 里,所以第一级也拿不到;
> ③ 360×640dp 矮屏下发现页**空态的「刷新」按钮被底栏压住一半**(卡片与两入口行不溢出,
> 本单的限高改造生效);根因与 T13 的「遗留 3/4」同源,属今日精选 + 卡组的版面预算,要改得一起重排。
>
> **P2 收口完毕(2026-12-07)**:App 侧的**点赞点踩入口**随 [#626](https://github.com/shiliu153/chatapp/issues/626)
> → PR [#627](https://github.com/shiliu153/chatapp/pull/627) 合并(`19f3e1d`),P2 两条栈的功能项到此全齐
> —— 发现页卡片 / 记忆页(App #595、Web #593)与点赞点踩(App #627、Web #619)两端都有。
> 至此 `BotFeedback` 两个端都能写,P3「情绪阶梯调优」的数据源才真正可用。
> 唯一没在模拟器上实测的是反馈的三条失败态(`42201` / `40404` / `5xx`),单测 15 条覆盖、真机没造对应后端状态。

---

## 7. P3 —— 更懂你

- [x] 主动消息(§5.9):6 小时、没回就停、静默、opt-out、每天上限(`#599` → PR #601)。
- [ ] 情绪阶梯调优(按 `BotFeedback` 与抽审)—— **等真实流量**;没有 `BotFeedback` 数据前调不出东西。
- [ ] 人设 A/B(按 binding 分流,看留存/反馈)—— **等真实流量**,同上。
- [x] 成本看板(`BotUsageDaily`):`/ops/bots/usage/` + `bot_usage_report`(只读)。
- [x] 人设导入器(CCv2 → schema + linter):`bot_import_persona`(`#603` → PR #605)。
- [x] 记忆效果抽检脚本:`bot_memory_audit` + 召回条数指标(`#606` → PR #609)。

**验收**:`scripts/verify.sh backend` 绿;主动消息有 opt-out 单测。

> **P3 收口(2026-12-06)**:主动消息 / 成本看板 / 人设导入器 / 记忆抽检已交付;
> 剩下「情绪阶梯调优」与「人设 A/B」两项**刻意挂着** —— 它们要靠真实 `BotFeedback` 与留存数据,
> 现在生产还没跑起来(等 deploy 侧 `-Q bot` + Qdrant + `.env`),没数据可调。
> 另有一项设计稿要求但计划里没列的已补单:`BOT_TURN_RETENTION_DAYS` 对话原文过期打码(`#610`)。

---

## 8. 开工前主人要做的两件事(与 spec §12.1 同)

| 事项 | 怎么做 |
|---|---|
| 写 `.env` | `BOT_ENABLED=1`、`BOT_SECRET_KEY=<32+ 随机>`、`BOT_QDRANT_URL=http://127.0.0.1:6333` |
| 改 worker 队列 | Celery 启动参数加 `-Q critical,default,notify,bulk,bot` |

其余(头像、危机文案、名字池、城市表、职业、静默时段、Qdrant 容器、换一个)都已定,不需要再提供。API key 用 `bot_set_model` 加密入库,不进 `.env`。

## 9. 明确不要做

- 不加 `POST /bots/{id}/messages`;
- 不在请求路径调 LLM / Qdrant;
- 不把记忆写进 MySQL;
- 不用 `Match` 表达 bot 关系;
- 不批量导入 chub.ai 角色卡;
- 不在 `bot/` 里直接 import `im_client`(走 `im/tasks.py` helper);
- 不改 `deploy/**`。
