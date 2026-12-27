# AGENTS.md — 给在这里干活的 agent

本文件只写**门禁抓不到**的东西:什么不准做、怎么判、卡住了怎么办。
凡「漏了会红」的规矩(接口改分册 / openapi 重生成 / 版本号三处一致 / `.py` 注释 /
WS 帧四处同改 / 视觉 token)都已被机械门禁覆盖 —— §四 只留索引,不重复细则。

项目全貌与文档导航看 [README.md](README.md) 与 [docs/README.md](docs/README.md);对外接口看 [docs/api/README.md](docs/api/README.md);
排障按主题看 [docs/pitfalls/README.md](docs/pitfalls/README.md)。冲突时以本文件 → 测试 → `docs/` 为准。

> **项目定位(2026-11-04 用户决定):个人项目,不对外发行。** 不上架应用商店、不开放自助注册(手机号白名单收口)、不做合规轨(备案材料 / 软著 / 安全评估 / PIPIA 已否决);backlog 批次 B「上线阻断」整批关闭,**C/D/E 三批已于 2026-11-05 全部交付**。各类历史文档里的「上线阻断项 / 上线前必须做」口径一律作废,以 [backlog §4.2](docs/backlog/2026-11-03-todo.md) 为准;**安全基线不因此降级**。

**当前风险最高的两项**(与代码质量无关,优先于任何性能项):① **准入名单 + 每账号独立 6 位 PIN**(2026-12-12 起,报告 S1 的方案 A)—— 名单(`SMS_PHONE_WHITELIST` + 库表 `accounts.PhoneAllowlist`,运营在 `/ops/allowlist/` 维护)回答「谁能进」,`pin_hash` 回答「怎么证明是你」,所以**知道号码不再等于拿到账号**;固定码 `123456` 只是迁移窗口内的兼容形态,名单里所有启用中的号码都有 PIN 之后**自动失效**;日常运维见 [runbook §6](docs/ops/runbook.md);② **备份** —— 每天三层(03:20 自建双库全量 / 03:30 宝塔原生 / 04:10 树莓派拉走)+ **恢复演练已真跑通过**,剩余风险是「服务器与树莓派同时没了」(无对象存储预算);详见 [runbook §5](docs/ops/runbook.md)。

> **执行方式(2026-12-26 修订,覆盖 §八)**:本项目不再使用 superagent 工单闭环,
> 设计 / 评审 / 实现 / 验收 / PR / 发版全部在当前会话内联完成,不开 issue 派工单、
> 不评论 `@agent` 交给仓库外的长期 worker。§八仅保留为历史流程记录,不再执行;
> §五、§六 的合并与禁止口径继续有效。

## 一、项目全貌、文档导航与开工前必读

交友软件「好巧」(HeyChance,dating app)全栈项目。用户以中文交流,回复请使用中文;用户是
**Flutter/Django 新手**,偏好教学式、分步、带"为什么"的讲解。

| 想知道 | 去哪 |
|---|---|
| **全部文档清单(唯一入口)** | [docs/README.md](docs/README.md) —— 由 `scripts/docs_index.py` 扫描生成,**禁止手改** |
| **现在该做什么** | [docs/backlog/2026-11-03-todo.md](docs/backlog/2026-11-03-todo.md)(A–E 已全部闭环,剩余未闭环项见 §7) |
| 已交付了什么、哪天、哪个 PR | [docs/milestones.md](docs/milestones.md) |
| 进行中 / 未启动的设计与计划 | [docs/superpowers/README.md](docs/superpowers/README.md) + [archive/INDEX.md](docs/superpowers/archive/INDEX.md) |
| 写代码 / 排障前 | [docs/pitfalls/README.md](docs/pitfalls/README.md) |
| **规范与命令手册** | [docs/standards/README.md](docs/standards/README.md):[python.md](docs/standards/python.md)、[writing.md](docs/standards/writing.md)、[dev-commands.md](docs/standards/dev-commands.md) |
| 某条事实谁说了算 | [docs/standards/sources-of-truth.md](docs/standards/sources-of-truth.md) |
| 接口(对外交付级) | [docs/api/README.md](docs/api/README.md) |
| 部署与运维 / 发版 | [docs/ops/runbook.md](docs/ops/runbook.md) / [docs/ops/release.md](docs/ops/release.md)(发版记录 owner [docs/releases.yml](docs/releases.yml)) |
| 容量 / 观测 / 安全审计 | [docs/ops/capacity-and-reliability.md](docs/ops/capacity-and-reliability.md) / [docs/security/README.md](docs/security/README.md)(轮次以目录为准) |

技术栈与目录:`app/` Flutter 3.47.2、包名 `chatapp_app`;`chatapp/` Django 5.2 LTS + DRF(MySQL 8 + Redis + Celery,敏感配置读 `chatapp/.env`);
`imserver/` 自建 C++20 IM(WS :9100 + HTTP :9101,MySQL `chatapp_im` + Redis DB2,腾讯 IM 分支已删);
`web/` Vue 3 SPA(演示模式见 `.env.production`);`flutter/` 是 SDK 源码(独立 .git,切勿修改);
部署在阿里云轻量 2C2G + 宝塔全托管(`https://chat.shiliu153.cn`)。根目录是 git 仓库,`main` 为主线,
功能开发走短生命周期分支后合回,**部署只认 `origin/main` 的 SHA**。

**UI 开发单轨(2026-11-23 起)**:只有「余烬 Ember」[v1.0](docs/superpowers/specs/2026-11-23-ui-redesign-ember-design.md)
与[实施计划](docs/superpowers/plans/2026-11-23-ui-redesign-ember.md);旧「心跳」规范只作历史证据。
视觉取值的机械约束由 `scripts/verify.sh contract` 的六道 `design_*` 门禁兜住;规范未覆盖的新场景先挑最接近的
token 复用并注明,确需新 token 时**先改规范与 token 源**,再动页面。

开工前按改动面读:

| 改什么 | 先读 |
|---|---|
| 后端 | [docs/standards/python.md](docs/standards/python.md)、[docs/pitfalls/backend.md](docs/pitfalls/backend.md) |
| IM 协议 / imserver | [imserver/tests/fixtures/ws/README.md](imserver/tests/fixtures/ws/README.md)、[docs/pitfalls/im.md](docs/pitfalls/im.md) |
| App | [docs/superpowers/specs/2026-11-23-ui-redesign-ember-design.md](docs/superpowers/specs/2026-11-23-ui-redesign-ember-design.md)(「余烬 Ember」,**v1.0:唯一在用的 UI 规范**;旧「心跳」规范已归档,只作历史证据)、[docs/pitfalls/frontend.md](docs/pitfalls/frontend.md) |
| 网页端 | [docs/pitfalls/web.md](docs/pitfalls/web.md) |

**常用命令**已搬到 [docs/standards/dev-commands.md](docs/standards/dev-commands.md);两条前置:
跑测试与接口前 Redis 必须起着(cwd = `chatapp/`,`docker compose -f docker-compose.dev.yml up -d`);
改了 Celery 任务代码必须重启 worker。

## 一·五、核心契约与纪律(门禁抓不到的判断)

- **错误契约**:失败一律 `{"code": <HTTP状态码>, "message": "<中文>", "request_id": ...}`;业务码 = 前 3 位 HTTP + 2 位序号(`config/error_codes.py`)。**格式有门禁,语义靠这条**。
- **鉴权**:Bearer JWT(access 30min / refresh 30d,刷新即轮换、旧进黑名单);JWT `user_id` claim 是**字符串**;`GET /users/me` 响应 `id` 是 **profile 表主键**,账号 ID 看 `user_id`。
- **响应路径禁止任何第三方网络调用**(短信商 / 任何外部 REST);跨系统副作用一律走 Celery 任务。**这条没有门禁,只能靠审查**。
- **IM 副作用唯一入口 `im/tasks.py`**:任务参数是任务相关的 id,任务体内自己查库(不查 request)。`post_commented` / `post_replied` 传 `comment_id`;唯一不查库的例外是 `delete_account`(传 `im_user_id`)。
- **自建 IM 是唯一后端**:没有 `IM_BACKEND` 开关、没有灰度名单,**回退 = 回退 imserver 镜像 / 后端 SHA**。`imserver/` 的 WS/HTTP 端口与 JWT/HMAC 密钥必须与 Django `.env` 一致;`IM_MEDIA_PREFIX` = `MEDIA_BASE_URL + /media/chat/`(不一致则发图 / 发语音 42201)。
- **IM 会话版本**:token 带 `sv` + `ct`,按 `(uid, client_type)` 比对。**上线新版本后必须跑一次 `python manage.py im_sync_pairs`**,否则老用户发不出消息。
- **已读回执**:事实来源 `im_conversation_state.read_seq`(「**我**读到哪」),对端视角 `peer_read_seq`;判定永远是「**我方**消息 `seq <= peer_read_seq` = 已读」,`unread` 是另一条链路,不可互推。见 [imserver.md §15](docs/ops/imserver.md)。
- **多端在线**:一个账号同时在线 1 App + 1 网页,同类端互顶(401 + `40101`)。**判端只在签发时看 `X-Client`(缺省 `app`),鉴权一律看令牌里的 `ct`**;`kick_user(..., client_type=None)` 才是踢全部。
- **封禁两级**:`banned_light` 只禁滑卡;`banned_heavy` 全域 403(白名单仅 `GET /users/me`、`GET /users/tags`)。
- **在线状态是公开信息**(不依赖配对);「在线」= 120 秒内有认证请求(45s 心跳)。
- **AI 搭子(bot)** 经 IM WS 聊天,Celery 在 `bot/agent/graph.py` 执行 LangGraph。近轮上下文常开,跨会话摘要与 Qdrant 向量记忆受记忆开关控制。见[模型](docs/ops/bot-model.md)、[知识库](docs/ops/bot-knowledge.md)、[工具](docs/ops/bot-tools.md)、[向量服务](docs/ops/bot-vector-deploy.md)、[迁移设计](docs/superpowers/archive/specs/2026-12-22-bot-langgraph-migration-design.md)。
- **跨栈约定**:IM 账号 = `u{user_id}`(`accounts/models.py::im_user_id`);`system_notice` 相关常量两边别单改。
- **前端**:401 只走 `AuthInterceptor` 刷新通道;错误统一 `ApiException`;写操作后检查相关 provider 失效。
- **网页端**:401 只走 `api/http.ts` 的刷新通道(并发去重);错误统一 `ApiError`;页面只碰 store、不直接调 `http`。
- **测试纪律**:后端全量绿(前置 Redis)+ `flutter analyze` 零告警;IM 一律 mock(`im.tasks.*.delay`);每步全绿再进下一步。
- **发布流程**:分支提交 → `git push` → **开 PR** → **CI 全绿** → squash 合并 → **只部署 `origin/main` 的 SHA**。禁止把未合并的本地提交直接上线;部署前先记下回滚点。
- **App 改动必须在安卓模拟器上验收**:本机常驻 `emulator-5554`(AVD `Pixel_7`,Android 17);涉及 App UI 的批次必须装上去逐页手测并截图留证,**不得以「本机无模拟器」为由跳过**。
- **Release 用本机 GitHub 凭据发布**:用 `python scripts/create_release.py ...` 创建/更新(幂等),**禁止再写「本机无 `gh`/token,Release 待建」**;建完把链接回填 `docs/releases.yml`。清单见 [release.md §3–§4](docs/ops/release.md)。
- **后端接口**的 owner 是 [docs/api/](docs/api/README.md):分册 + `openapi.yml`,新增/改接口必须同一次改对应分册。本文件不再维护第二份接口清单;发版 / 部署动作见 [docs/ops/release.md](docs/ops/release.md)。
- **所有待办统一在 [docs/backlog/2026-11-03-todo.md](docs/backlog/2026-11-03-todo.md)**:A–E 五批全部闭环,剩余未闭环项见 §7(备份异地、树莓派容量、TOTP 重绑确认、Loki 常驻)。消息推送已明确不做(2026-11-05),不要再把它当待办重新提出;不要在本文件另起待办清单。

## 二、一单一条栈

`backend` / `web` / `imserver` / `app` / `docs` / `flow` 只能挑一条来改;跨栈需求回报主人拆单。

`flow`(2026-11-14 拍板)= 工程脚本 / CI / 部署脚本:`scripts/**`、`.github/**`、`deploy/**`,
验证入口 `scripts/verify.sh contract`。**栈归属 ≠ 改的权限**:`deploy/**` 仍受 §六 禁止,只能由主人改。
口径地图见 [docs/standards/sources-of-truth.md](docs/standards/sources-of-truth.md)。

**契约联动属于同一条栈的附带改动,必须同一次做完** —— 漏了 CI 会红(判据在各 `docs/pitfalls/` 分册):

- 改视图 / 序列化器 → 重生成 `docs/api/openapi.yml` + 同改 `docs/api/*.md` + `python scripts/gen_web_schema.py`。
  **改了会进 openapi 的 docstring 也算**(description 会落到 `web/src/api/schema.d.ts` 的 JSDoc)。
- 改 WS 帧 → fixture + imserver + App(`self_im_client.dart`)+ Web(`web/src/im/self/*`)四处同改。
- 改视觉 token → 只改 `design/tokens/*.json`,再跑 `python scripts/design_tokens.py --write`
  (三份生成物禁手改)。**字体是两份实物**(`app/assets/fonts/*` ↔ `web/public/fonts/*`,同名同内容)。
- 升版本号 → `python scripts/sync_version.py --write` + 在 `docs/releases.yml` 记一条 + `releases.py --render`。
- 新增 / 改 `/api/v1` 接口 → 同改 `docs/api/` 对应分册。

## 三、验证:唯一入口是 `scripts/verify.sh`

| 你改了什么 | 推之前跑 |
|---|---|
| 后端 | `scripts/verify.sh backend` |
| 网页端 | `scripts/verify.sh web` |
| imserver | `scripts/verify.sh imserver` |
| App | `scripts/verify.sh app` |
| 只改文档 / 脚本 | `scripts/verify.sh contract` |

- **推之前必须绿。**把该命令的末尾输出贴进 PR 描述。
- **改了会动 A 类统计数字的东西**(加 workflow / 门禁 / 接口 / 文档,改告警规则,加业务码)→
  先跑 `python scripts/facts.py --write`。漏了 `contract` 轨会红(设计如此:宁可在 CI 红一次,
  也不要静默漂移)。口径见 [writing.md §5.1](docs/standards/writing.md)。
- 它和 CI 跑同一套命令、同一套环境变量,所以本地绿 ≈ CI 绿。首次在新工单目录里跑若报
  「没有可用的 venv」,先跑 `scripts/verify.sh bootstrap`(一次性)。
- **`web` / `app` 必须在 Linux 文件系统上跑**:脚本会拒绝 `/mnt/*` 路径 —— 9p 太慢,
  vitest / flutter 会超时,那是环境不是代码。`web` 需要 **Node 22**(Node 24 会让
  `profile-store` 的上传照片用例报 `webidl.is.File` 断言失败)。
- 跑 `backend` 会起容器;`--keep-deps` 保留它们便于连续调试。
- **部署前跑 `python scripts/deploy_gate.py`**:校验目标 SHA 属于 `origin/main` 且该 SHA 的
  check 全绿。这是「部署只认合并后 SHA」唯一的机械判定入口;闸门不过不许上线。

## 四、门禁:这些不做必红

> 这张表是**索引**,不是待记清单 —— 每条都会在 CI 红,细则见对应 `docs/pitfalls/` 分册。

| 门禁 | 违反后果 |
|---|---|
| 错误响应契约 `{"code","message","request_id"}`;业务码 = HTTP 前 3 位 + 2 位序号 | `config/tests.py` 红 |
| 新增 / 改 `/api/v1` 接口必须同改 `docs/api/` 分册 | `ApiDocsCoverageTests` 红 |
| 对外字段变更必须重生成 `docs/api/openapi.yml`(禁止手改) | `verify.sh backend` 生成物校验红 |
| 新增 / 改 `.py` 必须有模块与函数 docstring,公开函数带参数写 `参数说明:`(`test_*`、`setUp`、`Meta`、闭包豁免) | `CommentCoverageTests` 红 |
| 版本号三处一致(`app/pubspec.yaml` 是唯一事实来源) | `sync_version.py --check` 红 |
| App 模型读取的字段必须存在于 OpenAPI 契约 | `check_app_models.py` 红 |
| 正文里的 A 类统计数字必须由 `scripts/facts.py` 写进哨兵,不能裸写 | `facts.py --check` 红 |
| PR 正文必须写 `Closes #<编号>`(不关单写「无」;`Refs` 不算) | `pr-body` 轨红 |
| 响应路径禁止第三方网络调用;跨系统副作用走 Celery;IM 副作用唯一入口 `im/tasks.py` | **代码审查拒**(无门禁) |

## 五、PR 规矩

- 标题 `<type>(<scope>): <中文摘要>`;正文按 `.github/pull_request_template.md` 写四问:
  **改了什么 / 怎么验的(贴 verify 输出)/ 留了什么给人验 / 遗留**。
- **正文必须声明关单**:在「关闭的 issue」小节写 `Closes #<编号>`(多个用逗号分隔);确实不关
  任何 issue 的写「无」。**`Refs #N` 不算** —— GitHub 只认 Closes / Fixes / Resolves。
  这条踩过两次(`#102` 悬了一整轮、`#466` 写成 `Refs`),2026-11-23 起由 `pr-body` 轨机械判定。
- **能不能自己合 —— 按这个顺序判**:
  1. **先看黑名单**,命中任一条就一律人工(不合并):
     `app/` 的 UI 可见行为、`deploy/**`、`.github/**`、生成物(`docs/api/openapi.yml` /
     `web/src/api/schema.d.ts` / `docs/README.md` 等)、版本号、依赖锁、数据迁移、
     任何安全策略口径(例如 fail-closed)、跨栈。
  2. **再看栈**:必须单栈(§二)。
  3. **最后看门禁**:本地 `scripts/verify.sh <栈>` 绿;CI 已触发的 check 必须全部 success
     (按 paths 跳过的 `skipped` 不算红)。纯文档 PR 不触发 workflow 属正常。
  三条都过 → 本机会话自己 squash 合并,不必再占一轮确认。
  **别再开「合并 PR #N」这类便签** —— 该由人合的 PR 在正文写清「等主人拍板」,便签板只记真没做完的活。
- **没有自动合并**:仓库 `allow_auto_merge=false`(GitHub 的 auto-merge 按钮不可用),
  且 2026-12-15 起 L2 的 `auto-merge` workflow 已删除(`AUTOMERGE` 长期 off)。
  合并只由人 / 本机会话按上一条执行,「绿了才合」靠合并前自己查 check runs。
- **碰 `app/` 的 UI 可见改动**:你跑不了模拟器(它只在主人的 Windows 上)。PR 开成 **draft**,
  正文写「等待模拟器验收」,**不得声称 ready**;Before/After 截图由人补。
- 一个 PR 只解决一个 issue。顺手发现的坑写进 PR 正文的「遗留」段,不要顺手改。
- 发现主人已经在同一问题上动手(他们的分支/PR 含本单的代码),按提示词要求关掉自己的 PR 并指明对方那条。

## 六、绝对不要做

- 改 `flutter/`(Windows Flutter SDK 源码,自带独立 .git)
- 改 `.remember/`、`.env`、任何密钥文件
- 升版本号、打 tag、建 Release、执行 `docs/ops/release.md` 里的发版动作
- `ssh` / `scp` / `rsync` 到生产;改 `deploy/` 下任何脚本
- 手改生成物:`docs/api/openapi.yml` 与 `web/src/api/schema.d.ts` 只能由命令生成

## 七、卡住怎么办

提**一个**具体问题,带上已排除的选项与证据;能用默认值就先按默认值干完,并在 PR 正文标注「假定 X」。
不确定方向时宁可标记 `blocked`,不要猜着改一大片。

## 八、superagent 工单闭环(历史记录,不再执行)

> **2026-12-26 起停用**:按顶部「执行方式」改为全内联执行,本节不再作为工作流依据,
> 仅保留给历史文档引用。下列文字描述的是旧派单侧流程,不要再照它开单、同步母体或 prune。

> **本节只约束派单侧(主人 + 本机会话),不授予 worker 任何权限。** 与本文件 §五、§六 冲突时
> 以 §五/§六 为准:worker 永不合并 PR。**§五 的「能不能自己合」只授予
> 主人在场的本机会话,worker 不适用 —— worker 读到的永远是「不合并」。**

- **先分析,后开单**:需求分析在本机会话做完再提 issue —— 改什么、属哪条栈、验收口径能否被
  worker 在**不违反本文件**的前提下自证。凡是「合并后才发生」的事(例如「某条 CI 轨被触发」)
  一律写进「留给人验」,不要写成 worker 的验收项。
- **合并后立刻同步本机**:WSL 母体(`/root/src/chatapp`)与 Windows 仓库都要 `pull --ff-only`
  到合并后的默认分支(`main`),**先 pull 再 prune**。母体不会自动跟随 `origin/main`,而
  `scripts/superagent-prune.sh` 就住在母体里,不同步就会用旧脚本、清不掉 worktree。
- **纯文档 PR 直接合并**:判定口径与 §五 是**同一份**,不要在这里另立一套。

派单、升级、排障的操作细节见 [docs/ops/superagent.md](docs/ops/superagent.md)。
