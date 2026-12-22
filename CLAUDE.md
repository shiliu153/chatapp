# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目概况

交友软件「好巧」(英文名 HeyChance,dating app)全栈项目,技术栈:

- **前端**: Flutter(`app/`,包名 `chatapp_app`,Flutter 3.47.2)
- **后端**: Django 5.2 LTS + DRF(`chatapp/`,MySQL 8 + Redis + Celery)
- **聊天**: 自建 C++ IM(`imserver/`,唯一后端;腾讯云 IM 分支已于 2026-11-08 删除)
- **部署**: 阿里云轻量 2C2G + 宝塔全托管(`https://chat.shiliu153.cn`,HTTPS 2026-10-28 上线)

用户以中文交流,回复请使用中文。用户是 **Flutter/Django 新手**,偏好教学式、分步、带"为什么"的讲解。

## 文档导航(按需读取,别在本文堆细节)

| 想知道 | 去哪 |
|---|---|
| **全部文档清单(唯一入口)** | [docs/README.md](docs/README.md) —— 由 `scripts/docs_index.py` 扫描生成,**禁止手改**;本表只留「按任务去哪」,不再维护第二份清单 |
| **现在该做什么** | [docs/backlog/2026-11-03-todo.md](docs/backlog/2026-11-03-todo.md)(待办总表;A–E 已全部闭环,剩余未闭环项见 §7) |
| 已交付了什么、哪天、哪个 PR | [docs/milestones.md](docs/milestones.md)(完整时间线) |
| 进行中 / 未启动的设计与计划 | [docs/superpowers/README.md](docs/superpowers/README.md)(工作面)+ [archive/INDEX.md](docs/superpowers/archive/INDEX.md)(归档清单,生成物) |
| 写代码 / 排障前 | [docs/pitfalls/README.md](docs/pitfalls/README.md) 按主题选:IM → im.md;前端 → frontend.md;后端 → backend.md;模拟器/打包 → android-emulator.md;测试 → testing.md;网页端 → web.md |
| **规范与命令手册**(怎么写代码 / 怎么写文档 / 怎么跑起来) | [docs/standards/README.md](docs/standards/README.md):[python.md](docs/standards/python.md) 注释规范、[writing.md](docs/standards/writing.md) 写作规范、[dev-commands.md](docs/standards/dev-commands.md) 命令手册 |
| 某条事实谁说了算 | [docs/standards/sources-of-truth.md](docs/standards/sources-of-truth.md)(口径地图) |
| 接口(对外交付级) | [docs/api/README.md](docs/api/README.md) |
| 部署与运维 | [docs/ops/runbook.md](docs/ops/runbook.md)(部署形态与更新流程见 §10;服务器细节 → [imserver.md](docs/ops/imserver.md)) |
| **发版(版本号 / tag / Release)** | [docs/ops/release.md](docs/ops/release.md)(强制清单 + 职责边界表;发版记录 owner 是 [docs/releases.yml](docs/releases.yml),CI 门禁读它) |
| 容量 / 观测 / 削峰的数字与口径 | [docs/ops/capacity-and-reliability.md](docs/ops/capacity-and-reliability.md) |
| 安全审计与整改 | [docs/security/README.md](docs/security/README.md)(轮次以目录为准,本表不写数字) |

## 里程碑

M0–M3 与后续七次追加均已交付;当前处于 **M4(运营)**。完整时间线(按阶段一句话)见
[docs/milestones.md](docs/milestones.md),本文不重复。

> **项目定位(2026-11-04 用户决定):个人项目,不对外发行。** 不上架应用商店、不开放自助注册(手机号白名单收口)、不做合规轨(备案材料 / 软著 / 安全评估 / PIPIA 已否决);backlog 批次 B「上线阻断」整批关闭,**C/D/E 三批已于 2026-11-05 全部交付**。各类历史文档里的「上线阻断项 / 上线前必须做」口径一律作废,以 [backlog §4.2](docs/backlog/2026-11-03-todo.md) 为准;**安全基线不因此降级**。

**当前风险最高的两项**(与代码质量无关,优先于任何性能项):① **准入名单 + 每账号独立 6 位 PIN**(2026-12-12 起,报告 S1 的方案 A)—— 名单(`SMS_PHONE_WHITELIST` + 库表 `accounts.PhoneAllowlist`,运营在 `/ops/allowlist/` 维护)回答「谁能进」,`pin_hash` 回答「怎么证明是你」,所以**知道号码不再等于拿到账号**;固定码 `123456` 只是迁移窗口内的兼容形态,名单里所有启用中的号码都有 PIN 之后**自动失效**;日常运维见 [runbook §6](docs/ops/runbook.md);② **备份** —— 每天三层(03:20 自建双库全量 / 03:30 宝塔原生 / 04:10 树莓派拉走)+ **恢复演练已真跑通过**,剩余风险是「服务器与树莓派同时没了」(无对象存储预算);详见 [runbook §5](docs/ops/runbook.md)。

## UI 设计规则(2026-11-23 起**单轨**:只有「余烬 Ember」)

**UI 开发自 2026-11-23 起只有一套规则** —— 读 [「余烬 Ember」](docs/superpowers/specs/2026-11-23-ui-redesign-ember-design.md)
(**v1.0 生效**)与它的[实施计划](docs/superpowers/plans/2026-11-23-ui-redesign-ember.md)。
新增页面、改版、新组件、新动效,以及**存量页面被逐页迁移时**,全部按它做。旧「心跳」规范(v1.5)
已于同日归档到 `docs/superpowers/archive/specs/2026-09-15-ui-design-language-design.md`,
**只作历史证据,不再是任何页面的维护依据**(引用它说明「当时怎么做的」可以,拿它当规则不行)。

视觉取值的机械约束(裸 hex / 裸字号 / 裸间距 / 裸圆角、token 生成物、对比度、规范 ↔ token 双向比对)
由 `scripts/verify.sh contract` 的六道 `design_*` 门禁兜住 —— **不用记,漏了会红**。
规范未覆盖的新场景:先挑最接近的 token 复用 → 实现时注明 → 确需新 token 时**先改规范与 token 源**,
再动页面(不许页面内联临时值)。

## 目录结构

| 路径 | 内容 | 说明 |
|---|---|---|
| `app/` | Flutter 应用 | `lib/core/`(网络/错误/凭证)、`lib/im/`(IM 抽象层)、`lib/router.dart`(go_router 路由表)、`lib/features/{auth,onboarding,discovery,chat,profile,settings,shell,square,presence,legal}`;测试是"真实 provider + 假网络 + 假 IM":`test/support/scripted_adapter.dart` + `test/support/harness.dart` 的 `pumpApp` + `test/support/fake_im_client.dart` |
| `chatapp/` | Django 项目(`manage.py` 所在层) | `config/` 项目包 + 业务 app:`accounts users discovery im moderation ops feed notifications feedback bot stats telemetry`;敏感配置读 `chatapp/.env`(gitignored,模板见 `.env.example`) |
| `flutter/` | **Flutter SDK 源码**(自带独立 .git) | 这是 SDK,不是应用代码,**切勿修改、勿提交**;命令用 `flutter/bin/flutter.bat` |
| `web/` | 网页端(Vue 3 SPA) | `src/{api,stores,im,components,layouts,features}`;开发 `npm run dev`(代理到 :8000),构建 `npm run build`;**演示模式**(`.env.production` 配 `VITE_DEMO_PHONE`/`VITE_DEMO_PIN`)未登录自动以演示账号进入,跳过登录页与协议弹窗,手机浏览器也可打开(版面仍是 PC 壳层) |
| `imserver/` | 自建 IM(C++20) | WS :9100 + HTTP :9101;MySQL `chatapp_im` + Redis DB2;测试 `docker compose -f imserver/docker-compose.test.yml run --rm test bash /src/scripts/test_http.sh` |
| `docs/superpowers/` | 设计 spec 与实施计划 | 只放进行中/未启动的(`specs/`、`plans/`),已交付的进 `archive/`;索引见该目录 README |
| `docs/backlog/` | 待办总表 | 当前工作面 = 最新那份 |
| `docs/pitfalls/` | 踩坑手册(按主题分册) | 写代码/排障前按需读取 |
| `.remember/` | Claude 会话记忆日志(内部机制) | 勿改动、勿提交 |

根目录是 git 仓库;`main` 为主线(2026-11-11 由 `master` 改名),功能开发走短生命周期分支后合回。**部署只认 `origin/main` 的 SHA**。

## 常用命令

**已搬到 [docs/standards/dev-commands.md](docs/standards/dev-commands.md)**:后端(`manage.py` 全量/单 app、造数、手测、回填命令)、Redis + Celery、前端(`flutter analyze` / `test` / `run`)、网页端(`npm run dev` / `test:run` / `e2e`)、出签名包、服务器入口。本节只留两条前置:**跑测试与接口前 Redis 必须起着**(cwd = `chatapp/`,`docker compose -f docker-compose.dev.yml up -d`);**改了 Celery 任务代码必须重启 worker**。

## 核心契约与纪律

> **只列门禁抓不到的判断与口径。** 凡「漏了会红」的规矩(接口改分册 / openapi 重生成 /
> 版本号三处一致 / `.py` 注释 / WS 帧四处同改 / 视觉 token)已被机械门禁覆盖,
> 索引见 [AGENTS.md §四](AGENTS.md) —— 不在这里重复。

- **错误契约**:失败一律 `{"code": <HTTP状态码>, "message": "<中文>", "request_id": ...}`;业务码 = 前 3 位 HTTP + 2 位序号(`config/error_codes.py`)。**格式有门禁,语义靠这条**:业务码要让人一眼看出是哪类错。
- **鉴权**:Bearer JWT(access 30min / refresh 30d,刷新即轮换、旧进黑名单);JWT `user_id` claim 是**字符串**;`GET /users/me` 响应 `id` 是 **profile 表主键**,账号 ID 看 `user_id` —— 这两处最容易搞反。
- **响应路径禁止任何第三方网络调用**(短信商 / 任何外部 REST);跨系统副作用一律走 Celery 任务。**这条没有门禁,只能靠审查**。
- **IM 副作用唯一入口 `im/tasks.py`**:任务参数是任务相关的 id,任务体内自己查库(不查 request)。`post_commented` / `post_replied` 传 `comment_id`;唯一不查库的例外是 `delete_account`(传 `im_user_id`,因为用户行已删)。细节见 [pitfalls/backend.md](docs/pitfalls/backend.md)「账号注销」。
- **自建 IM 是唯一后端**:没有 `IM_BACKEND` 开关、没有灰度名单,**回退 = 回退 imserver 镜像 / 后端 SHA**。`imserver/` 的 WS/HTTP 端口与 JWT/HMAC 密钥必须与 Django `.env` 一致;`IM_MEDIA_PREFIX` 必填且 = `MEDIA_BASE_URL + /media/chat/`(不一致则发图 / 发语音 42201)。
- **IM 会话版本**:token 带 `sv` + `ct`,按 `(uid, client_type)` 比对,WS 握手与 `/im/api/*` 同口径。**上线新版本后必须跑一次 `python manage.py im_sync_pairs`**,否则老用户发不出消息。
- **已读回执**:事实来源 `im_conversation_state.read_seq`(「**我**读到哪」),对端视角叫 `peer_read_seq`;判定永远是「**我方**消息 `seq <= peer_read_seq` = 已读」,`unread` 是另一条链路,不可互推。协议与排查见 [imserver.md §15](docs/ops/imserver.md)。
- **多端在线**:一个账号同时在线 1 App + 1 网页,同类端互顶(401 + `40101`)。**判端只在签发时看 `X-Client`(缺省 `app`),鉴权一律看令牌里的 `ct`**;`kick_user(..., client_type=None)` 才是踢全部。踩坑见 [pitfalls/backend.md](docs/pitfalls/backend.md)「多端会话」。
- **封禁两级**:`banned_light` 只禁滑卡;`banned_heavy` 全域 403(全局权限类自动覆盖新接口,白名单仅 `GET /users/me`、`GET /users/tags`)。
- **在线状态是公开信息**(不依赖配对);「在线」= 120 秒内有认证请求(45s 心跳)。
- **AI 搭子(bot)**:聊天走 IM WS(没有 `POST /bots/{id}/messages`);记忆三层 —— A 近轮上下文(不受 `memory_enabled` 控制)/ B 跨会话摘要 / C Qdrant 长期记忆(后两层受开关控制);模型出站必须过 `BOT_LLM_ALLOWED_HOSTS` 白名单(fail-closed)。搭子扩展(可引用的帮助、`date_diff` 工具)默认关,要 `BOT_AGENT_ENABLED` ∧ `BotBinding.agent_enabled` 才开。运维见 [bot-model.md](docs/ops/bot-model.md) / [bot-knowledge.md](docs/ops/bot-knowledge.md) / [bot-tools.md](docs/ops/bot-tools.md),设计见 [bot-agent-design](docs/superpowers/specs/2026-12-22-bot-agent-design.md)。
- **跨栈约定**:IM 账号 = `u{user_id}`(`accounts/models.py::im_user_id`);`system_notice` 相关常量两边别单改。
- **前端**:401 只走 `AuthInterceptor` 刷新通道;错误统一 `ApiException`;写操作后检查相关 provider 失效。
- **网页端**:401 只走 `api/http.ts` 的刷新通道(并发去重);错误统一 `ApiError`;页面只碰 store、不直接调 `http`。
- **测试纪律**:后端全量绿(前置 Redis)+ `flutter analyze` 零告警;IM 一律 mock(`im.tasks.*.delay`);每步全绿再进下一步。
- **发布流程**:分支提交 → `git push` → **开 PR** → **CI 全绿** → squash 合并 → **只部署 `origin/main` 的 SHA**。禁止把未合并的本地提交直接上线;部署前先记下回滚点(旧 SHA / 旧镜像 tag / `.env` 备份)。**顺序错了会变成「CI 红时生产已在跑未验证代码」**。
- **App 改动必须在安卓模拟器上验收**:本机常驻 `emulator-5554`(AVD `Pixel_7`,Android 17);涉及 App UI 的批次**必须**装上去逐页手测并截图留证(登录 → 目标页 → 关键交互),**不得以「本机无模拟器」为由跳过**。
- **Release 用本机 GitHub 凭据发布**:用 `python scripts/create_release.py ...` 创建 / 更新(幂等),**禁止再写「本机无 `gh`/token,Release 待建」**;建完把链接回填 `docs/releases.yml`。清单与 notes 规范见 [release.md §3–§4](docs/ops/release.md)。

## 后端接口

**接口的 owner 是 [docs/api/](docs/api/README.md)**:分册 + `openapi.yml`(机器可读契约),份数与操作数以生成物为准;新增/改接口必须同一次改动内改对应分册(`ApiDocsCoverageTests` 双向比对),「接口一览」表与契约的操作集合**逐一相等**由 `python scripts/docs_index.py --check` 判定。本文件**不再维护第二份接口清单**;跨接口的强制约束见上面的「核心契约与纪律」,发版 / 部署动作见 [docs/ops/release.md](docs/ops/release.md)。

## 下一步

**所有待办统一在 [docs/backlog/2026-11-03-todo.md](docs/backlog/2026-11-03-todo.md)**:按批次(A 止血 → B 准入收敛「已关闭」→ C 产品闭环 → D 规模架构 → E 工程纪律)排好序,每条都带证据、验收口径和「开新对话提示词」。**当前进度(2026-11-05):A–E 五批全部闭环,本表已无待办;剩余未闭环项是备份异地(无对象存储预算)、树莓派容量、TOTP 重绑确认与 Loki 常驻,列在 backlog §7。消息推送已明确不做(2026-11-05),不要再把它当待办重新提出。不要在本文件里另起一份待办清单。**
