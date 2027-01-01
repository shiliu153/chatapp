---
状态: 生效中
复核: `python scripts/docs_index.py --check`
owner: scripts/docs_index.py
---

# docs/ — 文档总索引

> **本文件由 `scripts/docs_index.py` 生成,勿手改。**
> 重新生成:`python scripts/docs_index.py --write`;校验:`python scripts/docs_index.py --check`(CI `contract` 轨 + `verify.sh contract`)。
> 本页的每个数字都是扫描结果 —— 手写的计数不算数(口径见 [standards/sources-of-truth.md](standards/sources-of-truth.md) §2.4)。

## 怎么用这个入口

| 想知道 | 去哪 |
|---|---|
| 现在该做什么(待办总表) | [backlog/2026-11-03-todo.md](backlog/2026-11-03-todo.md) |
| 哪天交付了什么(里程碑时间线) | [milestones.md](milestones.md) |
| 进行中 / 已归档的设计与计划 | [superpowers/README.md](superpowers/README.md) |
| 对外接口(交付级) | [api/README.md](api/README.md) |
| 写代码 / 排障前(踩坑手册) | [pitfalls/README.md](pitfalls/README.md) |
| 编码规范 | [standards/README.md](standards/README.md) |
| 某条事实谁说了算(口径地图) | [standards/sources-of-truth.md](standards/sources-of-truth.md) |
| 运维手册 / 测量报告 / 安全审计 / 教学 | [ops/README.md](ops/README.md) |

下面才是扫描结果:**非归档文档逐份列出**(按目录分组),**归档只报数**(逐份清单在归档自己的 INDEX.md 里,同一份清单不写两遍)。

## 1. 非归档文档

共 **139** 份 / **16** 个目录(不含本文件)。

### `docs/` 根(2 份)

| 文档 | 标题 |
|---|---|
| [architecture.md](architecture.md) | 架构与技术要点 |
| [milestones.md](milestones.md) | 里程碑时间线 |

### `docs/api/`(17 份)

| 文档 | 标题 |
|---|---|
| [README.md](api/README.md) | 接口文档(API Reference) |
| [app.md](api/app.md) | 应用配置 |
| [auth.md](api/auth.md) | 账号与鉴权 |
| [bot.md](api/bot.md) | 感情 bot |
| [conventions.md](api/conventions.md) | 公共说明 |
| [discovery.md](api/discovery.md) | 发现与配对 |
| [errors.md](api/errors.md) | 错误码 |
| [feed.md](api/feed.md) | 广场动态 |
| [feedback.md](api/feedback.md) | 意见反馈 |
| [health.md](api/health.md) | 运维探针 |
| [im.md](api/im.md) | IM 会话凭证 |
| [moderation.md](api/moderation.md) | 举报与拉黑 |
| [notifications.md](api/notifications.md) | 站内通知 |
| [push.md](api/push.md) | 推送 |
| [stats.md](api/stats.md) | 个人使用报告 |
| [telemetry.md](api/telemetry.md) | 客户端错误上报 |
| [users.md](api/users.md) | 用户资料 |

### `docs/backlog/`(1 份)

| 文档 | 标题 |
|---|---|
| [2026-11-03-todo.md](backlog/2026-11-03-todo.md) | 待办事项总表(2026-11-03) |

### `docs/learning/`(4 份)

| 文档 | 标题 |
|---|---|
| [README.md](learning/README.md) | docs/learning/ — 后端 / imserver 通读教学材料 |
| [backend-reading-path.md](learning/backend-reading-path.md) | 后端通读学习路线（新手向） |
| [full-stack-guide.md](learning/full-stack-guide.md) | 从点「喜欢」到消息已读，读懂 chat_app 全栈 |
| [imserver-reading-path.md](learning/imserver-reading-path.md) | imserver 通读学习路线（新手向） |

### `docs/learning/backend-guide/`(16 份)

| 文档 | 标题 |
|---|---|
| [P00-环境与反馈回路.md](learning/backend-guide/P00-环境与反馈回路.md) | P00 · 环境与反馈回路 |
| [P01-请求怎么进门.md](learning/backend-guide/P01-请求怎么进门.md) | P01 · 请求怎么进门（148 行） |
| [P02-settings逐行.md](learning/backend-guide/P02-settings逐行.md) | P02 · settings.py 逐行（915 行，分 4 次读） |
| [P03-请求怎么出门.md](learning/backend-guide/P03-请求怎么出门.md) | P03 · 请求怎么出门（433 行） |
| [P04-登录上-发验证码.md](learning/backend-guide/P04-登录上-发验证码.md) | P04 · 登录（上）：发验证码（约 2000 行） |
| [P05-登录下-JWT与单设备.md](learning/backend-guide/P05-登录下-JWT与单设备.md) | P05 · 登录（下）：校验、JWT、多端会话（约 1800 行） |
| [P06-资料上-模型与在线状态.md](learning/backend-guide/P06-资料上-模型与在线状态.md) | P06 · 资料（上）：模型与在线状态（约 960 行） |
| [P07-资料下-序列化与照片.md](learning/backend-guide/P07-资料下-序列化与照片.md) | P07 · 资料（下）：序列化、视图、照片（约 1700 行） |
| [P08-滑卡与配对.md](learning/backend-guide/P08-滑卡与配对.md) | P08 · 滑卡与配对（约 2900 行） |
| [P09-IM抽象层与签名.md](learning/backend-guide/P09-IM抽象层与签名.md) | P09 · 自建 IM 抽象层与签名（约 2400 行） |
| [P10-Celery异步副作用.md](learning/backend-guide/P10-Celery异步副作用.md) | P10 · Celery 异步副作用（约 2300 行） |
| [P11-合规与封禁两级.md](learning/backend-guide/P11-合规与封禁两级.md) | P11 · 合规：举报、拉黑、封禁两级（约 1000 行） |
| [P12-广场feed.md](learning/backend-guide/P12-广场feed.md) | P12 · 广场 feed（约 2000 行） |
| [P13-运维台ops.md](learning/backend-guide/P13-运维台ops.md) | P13 · 运维台 ops（约 2300 行） |
| [P14-收尾横扫.md](learning/backend-guide/P14-收尾横扫.md) | P14 · 收尾横扫与文档门禁（约 1400 行 + 全局对账） |
| [README.md](learning/backend-guide/README.md) | 后端通读 · 自学指导书（索引） |

### `docs/learning/imserver-guide/`(15 份)

| 文档 | 标题 |
|---|---|
| [I00-环境与反馈回路.md](learning/imserver-guide/I00-环境与反馈回路.md) | I00 · 环境与反馈回路（不读代码，纯实操） |
| [I01-启动与配置.md](learning/imserver-guide/I01-启动与配置.md) | I01 · 启动与配置 |
| [I02-存储底座.md](learning/imserver-guide/I02-存储底座.md) | I02 · 存储底座：连接池、预编译语句、Redis |
| [I03-HTTP入口与守卫.md](learning/imserver-guide/I03-HTTP入口与守卫.md) | I03 · HTTP 入口与守卫：路由、鉴权、HMAC |
| [I04-令牌与多端会话.md](learning/imserver-guide/I04-令牌与多端会话.md) | I04 · 令牌与多端会话 |
| [I05-协议帧与三端契约.md](learning/imserver-guide/I05-协议帧与三端契约.md) | I05 · 协议帧与三端契约 |
| [I06-WebSocket连接的一生.md](learning/imserver-guide/I06-WebSocket连接的一生.md) | I06 · WebSocket 连接的一生 |
| [I07-发消息主链路.md](learning/imserver-guide/I07-发消息主链路.md) | I07 · 发消息主链路 |
| [I08-历史会话列表与搜索.md](learning/imserver-guide/I08-历史会话列表与搜索.md) | I08 · 历史、会话列表与搜索 |
| [I09-已读未读与多端同步.md](learning/imserver-guide/I09-已读未读与多端同步.md) | I09 · 已读、未读与多端同步 |
| [I10-撤回删除置顶与输入中.md](learning/imserver-guide/I10-撤回删除置顶与输入中.md) | I10 · 撤回、删除、置顶与输入中 |
| [I11-关系合规与内部接口.md](learning/imserver-guide/I11-关系合规与内部接口.md) | I11 · 关系、合规与内部接口 |
| [I12-推送与横切工具.md](learning/imserver-guide/I12-推送与横切工具.md) | I12 · 离线推送与横切工具 |
| [I13-测试门禁与收尾横扫.md](learning/imserver-guide/I13-测试门禁与收尾横扫.md) | I13 · 测试、门禁与收尾横扫 |
| [README.md](learning/imserver-guide/README.md) | imserver 通读 · 自学指导书（索引） |

### `docs/learning/interview/`(12 份)

| 文档 | 标题 |
|---|---|
| [01-python-django.md](learning/interview/01-python-django.md) | Python、Django 与 DRF · 面试题 |
| [02-mysql.md](learning/interview/02-mysql.md) | MySQL、事务与 ORM · 面试题 |
| [03-redis-celery.md](learning/interview/03-redis-celery.md) | Redis、Celery 与一致性 · 面试题 |
| [04-http-session.md](learning/interview/04-http-session.md) | HTTP、登录与多端会话 · 面试题 |
| [05-product.md](learning/interview/05-product.md) | 推荐、社交关系与媒体处理 · 面试题 |
| [06-cpp-network.md](learning/interview/06-cpp-network.md) | C++、操作系统与网络 · 面试题 |
| [07-im.md](learning/interview/07-im.md) | 即时通信协议与消息一致性 · 面试题 |
| [08-flutter.md](learning/interview/08-flutter.md) | Dart、Flutter 与 Riverpod · 面试题 |
| [09-web.md](learning/interview/09-web.md) | Vue、TypeScript 与浏览器 · 面试题 |
| [10-ai-quality.md](learning/interview/10-ai-quality.md) | AI 搭子、测试与可靠性 · 面试题 |
| [11-mock.md](learning/interview/11-mock.md) | 全栈项目模拟 · 面试题 |
| [README.md](learning/interview/README.md) | 好巧项目面试题库 · 510 道问答 |

### `docs/ops/`(18 份)

| 文档 | 标题 |
|---|---|
| [README.md](ops/README.md) | docs/ops/ — 运维手册(常驻) |
| [bot-knowledge.md](ops/bot-knowledge.md) | 搭子帮助知识库(可引用的帮助)运维手册 |
| [bot-model.md](ops/bot-model.md) | 感情 bot 的模型配置:权限点、出站白名单与审计 |
| [bot-tools.md](ops/bot-tools.md) | 搭子工具与 MCP 服务运维手册 |
| [bot-vector-deploy.md](ops/bot-vector-deploy.md) | 4C8G 向量平面运维手册(Qdrant + TEI bge-m3) |
| [capacity-and-reliability.md](ops/capacity-and-reliability.md) | 容量与可靠性:一页讲清楚(2026-11-04) |
| [certificates.md](ops/certificates.md) | 证书与续期（生产） |
| [dual-server-vs-upgrade-2026-11-04.md](ops/dual-server-vs-upgrade-2026-11-04.md) | 双机负载均衡 vs 只升配:决策记录(2026-11-04) |
| [imserver.md](ops/imserver.md) | 自建 IM 运维手册 |
| [mail.md](ops/mail.md) | 邮件:主题规范与发信点 |
| [nginx-security.md](ops/nginx-security.md) | nginx 安全基线(HTTPS + 安全头 + 后台白名单) |
| [observability.md](ops/observability.md) | 可观测性:指标、看板与告警 |
| [push.md](ops/push.md) | 推送(C-1):链路、开关与验证 |
| [release.md](ops/release.md) | 发版与远端 Release |
| [runbook.md](ops/runbook.md) | 运维手册:告警处置与故障恢复 |
| [security-review-onsite-checklist.md](ops/security-review-onsite-checklist.md) | 安全审查的现场核验清单（给人执行，只读优先） |
| [superagent.md](ops/superagent.md) | superagent 运维手册(WSL) |
| [voice-call.md](ops/voice-call.md) | 语音通话（TURN/coturn）运维手册 |

### `docs/pitfalls/`(8 份)

| 文档 | 标题 |
|---|---|
| [README.md](pitfalls/README.md) | 踩坑手册(索引) |
| [android-emulator.md](pitfalls/android-emulator.md) | 踩坑手册 · 模拟器与 Android 构建 |
| [backend.md](pitfalls/backend.md) | 踩坑手册 · 后端(Django / 接口 / 数据) |
| [flow.md](pitfalls/flow.md) | 踩坑手册 · flow(CI workflow / 工程脚本) |
| [frontend.md](pitfalls/frontend.md) | 踩坑手册 · 前端(Flutter / Riverpod) |
| [im.md](pitfalls/im.md) | 踩坑手册 · IM 与聊天 |
| [testing.md](pitfalls/testing.md) | 踩坑手册 · 测试 |
| [web.md](pitfalls/web.md) | 踩坑手册 · Web 端(Vue 网页端、构建与部署) |

### `docs/reports/`(18 份)

| 文档 | 标题 |
|---|---|
| [2026-12-10-code-security-architecture-review.md](reports/2026-12-10-code-security-architecture-review.md) | Chat App 代码安全与架构审查 2026-12-10 |
| [2026-12-12-code-security-review-remediation-status.md](reports/2026-12-12-code-security-review-remediation-status.md) | 代码安全与架构审查的整改台账（2026-12-10 报告 → 逐条状态） |
| [2026-12-14-personalized-recommendation-analysis.md](reports/2026-12-14-personalized-recommendation-analysis.md) | ChatApp 个性化推荐可行性分析（2026-12-14） |
| [2026-12-24-recommendation-habits.md](reports/2026-12-24-recommendation-habits.md) | 好巧的匹配与广场推荐，怎样从行为里学到喜好 |
| [2026-12-29-p0-p1-traffic-validation.md](reports/2026-12-29-p0-p1-traffic-validation.md) | 2026-12-29 P0/P1 持续流量验收异常报告 |
| [2027-01-01-voice-call-batch0-feasibility.md](reports/2027-01-01-voice-call-batch0-feasibility.md) | 2027-01-01 语音通话批次 0 可行性验证记录（生产 2C2G coturn + 强制 relay） |
| [4c8g-chaos-2026-12-14.md](reports/4c8g-chaos-2026-12-14.md) | 2026-12-14 4C8G 新机打崩演练 |
| [4c8g-full-api-2026-12-19.md](reports/4c8g-full-api-2026-12-19.md) | 2026-12-19 4C8G 全接口(/api/v1)压测 |
| [4c8g-fullapi-soak-2026-12-21.md](reports/4c8g-fullapi-soak-2026-12-21.md) | 2026-12-21 4C8G 全接口并发长稳(60 job 同时并发,31.5 小时后护栏终止) |
| [4c8g-soak-2026-12-19.md](reports/4c8g-soak-2026-12-19.md) | 2026-12-19 4C8G 72 小时烤机(长稳) |
| [README.md](reports/README.md) | docs/reports/ — 一次性测量报告 |
| [cache-win-2026-11-05.md](reports/cache-win-2026-11-05.md) | 候选池缓存的真实收益:开/关对比实测(2026-11-05,E-7) |
| [imserver-throughput.md](reports/imserver-throughput.md) | 自建 IM 吞吐优化记录(2026-10-22) |
| [peak-shaving.md](reports/peak-shaving.md) | 削峰:配对通知的队列分级与限速(2026-11-03) |
| [read-baseline-2026-11-04.md](reports/read-baseline-2026-11-04.md) | 读基线重跑 + `candidates` 归因 + 场景矩阵补齐（2026-11-04） |
| [scale-report.md](reports/scale-report.md) | 规模数据报告:10 万用户量级下的查询表现(2026-11-03) |
| [stress-test-2026-11-01.md](reports/stress-test-2026-11-01.md) | 2026-11-01 高并发压测与「打崩自愈」演练 |
| [write-baseline-2026-11-03.md](reports/write-baseline-2026-11-03.md) | 2026-11-03 写路径容量基线（swipe） |

### `docs/reviews/`(1 份)

| 文档 | 标题 |
|---|---|
| [2026-11-03-fullstack-review.md](reviews/2026-11-03-fullstack-review.md) | chatapp 全栈工程审查报告 |

### `docs/security/`(6 份)

| 文档 | 标题 |
|---|---|
| [2026-10-27-api-security-audit.md](security/2026-10-27-api-security-audit.md) | chat_app 接口安全审计报告 |
| [2026-10-28-api-security-audit-round2.md](security/2026-10-28-api-security-audit-round2.md) | chat_app 第二轮安全审计（2026-10-28） |
| [2026-11-01-api-security-audit-round3.md](security/2026-11-01-api-security-audit-round3.md) | chat_app 第三轮安全审计（2026-11-01） |
| [2026-11-08-api-security-audit-round4.md](security/2026-11-08-api-security-audit-round4.md) | chat_app 第四轮安全审计（2026-11-08） |
| [2026-11-16-api-security-audit-round5.md](security/2026-11-16-api-security-audit-round5.md) | chat_app 第五轮安全审计（2026-11-16） |
| [README.md](security/README.md) | docs/security/ — 安全审计报告(只增不改) |

### `docs/standards/`(6 份)

| 文档 | 标题 |
|---|---|
| [README.md](standards/README.md) | 编码规范与开发手册 |
| [cpp.md](standards/cpp.md) | C++ 注释规范 |
| [dev-commands.md](standards/dev-commands.md) | 开发命令手册 |
| [python.md](standards/python.md) | Python 注释规范 |
| [sources-of-truth.md](standards/sources-of-truth.md) | 唯一事实来源(口径地图) |
| [writing.md](standards/writing.md) | 写作规范(文档怎么写、怎么归档、怎么被机械判定) |

### `docs/superpowers/`(1 份)

| 文档 | 标题 |
|---|---|
| [README.md](superpowers/README.md) | docs/superpowers/ — 设计 spec 与实施计划 |

### `docs/superpowers/plans/`(4 份)

| 文档 | 标题 |
|---|---|
| [2026-11-23-ui-redesign-ember.md](superpowers/plans/2026-11-23-ui-redesign-ember.md) | 实施计划：「余烬 Ember」接线与页面迁移 |
| [2026-12-14-nickname-unique-and-qr-friend.md](superpowers/plans/2026-12-14-nickname-unique-and-qr-friend.md) | 昵称唯一与二维码互加好友 — 实施计划 |
| [2026-12-28-bot-tool-registry.md](superpowers/plans/2026-12-28-bot-tool-registry.md) | 搭子工具注册表与 MCP 架构重构实施计划 |
| [2026-12-31-voice-call.md](superpowers/plans/2026-12-31-voice-call.md) | 语音通话 MVP 实施计划（分批） |

### `docs/superpowers/specs/`(10 份)

| 文档 | 标题 |
|---|---|
| [2026-11-07-superagent-dev-workflow-design.md](superpowers/specs/2026-11-07-superagent-dev-workflow-design.md) | Superagent 本地开发流程设计(v1) |
| [2026-11-08-superagent-automation-ladder-design.md](superpowers/specs/2026-11-08-superagent-automation-ladder-design.md) | Superagent 自动化阶梯设计(L0–L4) |
| [2026-11-13-aws-distributed-deployment-design.md](superpowers/specs/2026-11-13-aws-distributed-deployment-design.md) | AWS 两台悉尼机的分布式部署设计 |
| [2026-11-23-ui-redesign-ember-design.md](superpowers/specs/2026-11-23-ui-redesign-ember-design.md) | UI 设计语言「余烬 Ember」— 从零重建的设计规范 |
| [2026-12-14-nickname-unique-and-qr-friend-design.md](superpowers/specs/2026-12-14-nickname-unique-and-qr-friend-design.md) | 昵称唯一(布隆过滤器实时预检)与二维码互加好友 — 设计 |
| [2026-12-17-product-rename-heychance-design.md](superpowers/specs/2026-12-17-product-rename-heychance-design.md) | 产品更名「好巧 / HeyChance」— 修改方案 |
| [2026-12-22-1000qps-capacity-design.md](superpowers/specs/2026-12-22-1000qps-capacity-design.md) | 1000 QPS 容量目标 — 方案设计（2026-12-22） |
| [2026-12-22-bot-agent-design.md](superpowers/specs/2026-12-22-bot-agent-design.md) | 好巧 AI 搭子扩展设计（RAG、记忆、工具调用、MCP 与安全沙箱） |
| [2026-12-28-bot-tool-registry-design.md](superpowers/specs/2026-12-28-bot-tool-registry-design.md) | 搭子工具注册表与 MCP 架构重构设计 |
| [2026-12-31-voice-call-design.md](superpowers/specs/2026-12-31-voice-call-design.md) | 语音通话 MVP 设计（1 对 1 语音 · App 与网页互通 · TURN 中继） |

## 2. 归档

`docs/superpowers/archive/` 共 **136** 份 = **69** spec + **67** plan。

逐份清单(日期 / 主题 / plan ↔ spec 对照)见 **[superpowers/archive/INDEX.md](superpowers/archive/INDEX.md)**。

> 这里只报数、不重复列表:同一份清单两处手写,正是本方案要消灭的那类漂移。
> 「哪天交付了什么、结论是什么」看 [milestones.md](milestones.md)。
