---
状态: 一次性
复核: 无(一次性)
---

# Chat App 代码安全与架构审查 2026-12-10

**优先修复登录凭证和 IM 撤销，再闭环 AI 数据删除与原始语音隔离。** Django、独立 IM 服务、Celery 都有明确职责。精简时先消除重复调用、未接通配置和部署漂移，再决定是否迁移 AI 记忆存储。

| 项目 | 审查口径 |
|---|---|
| 基线 | 本地 `release/1.0.16`，提交 `2ce12e1f1d6956c245f641e48b93a8f8269b917a`。本地 `origin/main` 指向 `9271f132`。差异集中在发版版本、生成契约和关于页测试 |
| 方法 | 静态追踪 Django、imserver、Flutter、Vue、部署模板及 CI，从入口追到身份校验、数据写入、任务投递、撤销与删除 |
| 证据边界 | **代码确认**表示相关分支和状态变化可从基线代码核对。**条件风险**依赖功能开关、部署模板、并发或远端规则。生产进程、真实配置、备份内容、GitHub 规则和外部依赖公告状态均需另外核验 |
| 优先级 | P0 为应先处理的账号接管风险。P1 为安全、隐私或生产恢复缺口。P2 为影响范围较窄、依赖前置条件或可分批处置的问题 |

与 [第五轮安全审计](../security/2026-11-16-api-security-audit-round5.md) 一起阅读时，以历史报告后续状态注记为准。Redis 认证和正式资料语音验签已有整改记录。本次关注的是仍存在的撤销、原始暂存文件和 AI 数据生命周期问题。

## 系统边界

```mermaid
flowchart LR
    U["Flutter App / Vue Web"] --> N["nginx"]
    N --> D["Django HTTP API"]
    N --> I["C++ IM 服务"]
    N --> M["媒体文件"]
    D --> A["应用 MySQL"]
    I --> B["IM MySQL"]
    D --> R["Redis / Celery broker"]
    I --> R
    R --> W["Celery worker"]
    W --> I
    W --> L["模型供应商"]
    D --> Q["Qdrant"]
    W --> Q
    I -->|"内部消息回调"| D
```

- Django 管用户、登录、关系、运营与内容。IM 管 WebSocket、消息历史和实时发送权限。现网手册描述的是单机多进程，两套 MySQL schema 各由相应服务管理。 [部署拓扑](../ops/runbook.md#L515)
- Redis 承担缓存、队列和 IM 临时状态。Celery 承担跨服务副作用、转码与模型调用。授权状态从应用库复制到 IM 库，业务写入成功和 IM 执行成功需要独立确认。 [队列路由](../../chatapp/config/settings.py#L245) · [IM 权限写入](../../imserver/src/net/http_api.cpp#L697)
- AI 搭子的内容可能出现在 IM 历史、MySQL 对话轮次与摘要、Qdrant 记忆、模型请求和备份。关闭、清空、注销、备份恢复需要分别说明这些副本的处理口径。 [轮次与摘要模型](../../chatapp/bot/models.py#L235) · [模型调用](../../chatapp/bot/tasks.py#L488) · [记忆存储](../../chatapp/bot/memory.py#L502)

## 安全与正确性发现

| 编号 | 优先级 | 发现 | 证据状态 |
|---|---|---|---|
| S1 | P0 | 白名单配合固定验证码，缺少对手机号持有人的验证 | 代码确认，线上取决于固定码模式 |
| S2 | P1 | 单端及全端下线与 IM 凭证撤销脱节 | 代码确认 |
| S3 | P1 | 拉黑和解除配对依赖可能丢失或乱序的异步同步 | 代码确认，故障后果取决于任务状态 |
| S4 | P1 | AI 注销遗漏长期记忆，清空失败可能被报告为成功 | 代码确认，影响启用记忆的环境 |
| S5 | P1 | 异步语音原始文件落在通用媒体公开目录 | 部署模板确认，线上规则待核 |
| S6 | P1 | 资料语音异步覆盖缺少对当前上传代次的核验 | 并发风险，读写路径已确认 |
| S7 | P1 | 自动合并缺少已审查 PR 提交的绑定 | 工作流确认，触发依赖远端开关与规则 |
| S8 | P2 | 模型出站地址和记忆访问共用宽泛的运营权限 | 代码确认，影响依赖角色及网络 |
| S9 | P2 | 记忆开关的语义未覆盖 MySQL 会话摘要 | 代码确认，产品口径待定 |
| S10 | P2 | 普通退出无法保证与正在轮换的 refresh 同时失效 | 并发风险，读写路径已确认 |
| S11 | P2 | 设备内聊天草稿没有按登录账号隔离 | 代码确认 |
| S12 | P2 | 同步语音转码在线程型 Web 进程中使用 `preexec_fn` | 运行时风险，线程部署下成立 |

### S1 白名单与固定验证码

白名单先判断号码能否进入，固定码模式再为所有允许的号码签发同一个值。这里的身份门槛实质上落在受邀号码的保密性。知道一个已注册普通用户的号码，就具备账号接管的关键条件。IP 限流、短信错误次数限制和关闭空白名单只能限制规模。仓库历史记录已将固定码与白名单列为长期准入设计，生产当前开关需要实机确认。 [白名单与发码](../../chatapp/accounts/services.py#L91) · [登录入口](../../chatapp/accounts/views.py#L221) · [历史决策](../backlog/2026-11-03-todo.md#L144)

**整改与验收**。保留邀请制时，可用一次性随机邀请完成开户和存量迁移，登录改用每个账号独立的凭证。验收应覆盖存量账号迁移、邀请过期和只消费一次、撤销邀请，以及退出后旧凭证的处理。迁移需要明确受邀用户通过什么可信渠道获得凭证。 [部署短信模式](../../deploy/README.md#L136)

### S2 设备下线与 IM 会话版本

单端和全端下线都会推进 Django 会话版本，并排队关闭 IM 连接。两个 IM 踢人任务都只调用 `kick_user`，该内部接口不更新 IM 库会话版本。HTTP 读历史和 WebSocket 握手继续查 IM 库中的版本，因而已签发凭证可能在连接被踢之后继续匹配。另有两处不同步的来源。IM 签发从请求头取端类型，而 Django 鉴权以签名凭证中的端类型为准。IM 库版本 upsert 直接覆盖旧值，并发延迟写入可能让版本回退。 [下线接口](../../chatapp/accounts/views.py#L563) · [IM 任务](../../chatapp/im/tasks.py#L531) · [IM 内部踢人](../../imserver/src/net/http_api.cpp#L697) · [IM 鉴权](../../imserver/src/net/http_api.cpp#L475) · [签发端类型](../../chatapp/im/views.py#L104) · [版本持久化](../../imserver/src/store/user_repo.cpp#L256)

**整改与验收**。统一从已验证令牌取端类型。下线事件应同步撤销该端旧 IM 版本，采用单调更新，并让连接驱逐具有版本边界。验收覆盖单端与全端下线、旧凭证读历史及连接被拒、另一端保持在线、乱序同步、下线与新登录并发。现有设备接口测试主要检查任务被调用，需把 IM 侧实际鉴权纳入验收。 [单设备用例](../../chatapp/accounts/test_devices.py#L231) · [多端 IM 集成用例](../../imserver/tests/integration/test_multi_device.py)

### S3 拉黑与解除配对的可靠执行

Django 成功写入拉黑后，IM 黑名单和配对权限分别入队。`robust=True` 允许回调失败后继续，重复拉黑只有新建关系时才投递。现有加黑、解黑、加配对、删配对任务执行的是预设动作，主要重查用户是否存在，缺少对当前关系状态的校正。队列丢投递、停止消费或旧任务重试都可能造成权限残留或错误拒绝。IM 的发送路径依赖本地配对权限与黑名单，两者应按同一最终状态收敛。 [拉黑与解除](../../chatapp/moderation/views.py#L104) · [提交后投递](../../chatapp/moderation/services.py#L226) · [IM 黑名单任务](../../chatapp/im/tasks.py#L211) · [IM 发送判定](../../imserver/src/service/message_service.cpp#L759)

**整改与验收**。只对安全关键变更采用可追踪的提交后事件或定期对账，任务按当前关系生成预期状态并幂等执行。优先覆盖拉黑、解除配对、重封禁与注销。验收应包含投递失败后恢复、重复调用、相反动作乱序、同步成功前客户端状态以及告警。

### S4 AI 记忆删除与注销

注销删除 `User` 并清理文件、Redis 与 IM，缺少按绑定清除 Qdrant 的动作。默认记忆裁剪只扫描活跃绑定，账号或绑定行消失后，遗留点也会被漏过。另有错误传播问题。`memory.clear()` 遇到存储错误返回零，API 虽设有 503 分支，但这条失败路径实际会继续返回 204。解绑后再执行清空失败时，原绑定也已退出普通用户的活跃入口。 [注销流程](../../chatapp/users/services.py#L251) · [清空函数](../../chatapp/bot/memory.py#L1305) · [用户清空接口](../../chatapp/bot/views.py#L478) · [解绑流程](../../chatapp/bot/views.py#L336) · [裁剪范围](../../chatapp/bot/management/commands/bot_prune_memory.py#L68)

**整改与验收**。注销前持久记录要清理的全部绑定。成功删除后销账，依赖恢复后自动重试。清空接口同步失败应按现有契约报告失败，或正式采用可查询的异步状态。备份恢复流程应能重新执行已确认的数据删除。单独检查 MySQL、IM、Qdrant 和历史备份的保留期限。设计稿要求 Qdrant 快照，当前仓库备份脚本及恢复演练的条目未覆盖这一存储，生产是否另有备份需核实。 [AI 记忆备份设计](../superpowers/archive/specs/2026-12-03-emotion-bot-design.md#L44) · [备份脚本](../../deploy/ops/chatapp-backup.sh#L140) · [已记录的恢复范围](../ops/runbook.md#L236)

### S5 原始语音暂存暴露

转码排队时，原始语音写到 `MEDIA_ROOT/tmp/voice/`。nginx 两套模板分别对 `/media/chat/` 和 `/media/voices/` 验签，然后用通用 `/media/` 静态映射其余内容。按模板部署且知道暂存路径时，文件在清理前可能直接读取。文件采用随机名，正常 pending 响应仅返回行 ID 与状态，静态检查未发现对客户端主动返回暂存路径的入口。 [暂存实现](../../chatapp/im/transcode_queue.py#L52) · [聊天语音受理](../../chatapp/im/views.py#L251) · [HTTPS 媒体映射](../../deploy/nginx/https.conf.tmpl#L75) · [HTTP 媒体映射](../../deploy/nginx/http.conf.tmpl#L44)

**整改与验收**。暂存放在 Web 不可访问的私有存储，或在运行中的反代明确拒绝暂存路径。用合成音频确认 pending 原件始终无法通过 HTTP 读取，正式签名媒体按原有规则访问，失败任务和超时残留按期回收。仓库的 `deploy/` 调整由主人执行。 [暂存清理](../../chatapp/im/management/commands/voice_transcode_cleanup.py#L101)

### S6 资料语音的并发覆盖

资料语音一份档案复用同一行，排队任务只携带该行 ID。worker 读取 pending 行和暂存路径后做转码，完成后按主键回写。此期间再次上传可以更新同一行。旧任务即使仍持有旧文件，也没有检查自己处理的那版仍是当前请求。重试或删除也需要同样的归属判断，否则可能恢复用户刚替换的内容，或产生无引用媒体。转码槽限制处理并行度，但最终文件和状态写入在槽外，且上传入口可以在槽忙时替换 pending 行。 [受理与行复用](../../chatapp/users/views.py#L267) · [转码槽范围](../../chatapp/im/tasks.py#L745) · [资料语音 worker 落盘](../../chatapp/im/tasks.py#L833)

**整改与验收**。使用不可变的上传标识或提交代次，处理前和发布结果前都校验归属，淘汰输掉竞争的文件。验收覆盖旧任务晚于新请求完成、删除中执行、重复投递以及存储清理。现有覆盖式测试验证了入队时替换行为，可补入任务执行阶段。 [现有覆盖用例](../../chatapp/users/tests.py#L708)

### S7 自动合并与部署判定

自动合并按 PR 文件、标签、作者和 check 结果筛选。合并请求只带 PR 编号与合并方式，没有同时绑定读取时审查的头提交。检查到合并之间如果 PR 更新，工作流自身无法保证它合并的是刚审核过的树。GitHub REST 提供可用于拒绝头提交变化的 `sha` 参数。当前风险依赖 `AUTOMERGE` 是否开启，以及远端规则集对执行者的约束。 [自动合并筛选](../../.github/workflows/auto-merge.yml#L104) · [合并调用](../../.github/workflows/auto-merge.yml#L170) · [GitHub 合并 API](https://docs.github.com/en/rest/pulls/pulls#merge-a-pull-request)

部署门禁另有覆盖身份缺口。它校验目标提交属于目标分支，并检查返回的 checks 都是允许状态。评估函数没有断言预期工作流集合出现，只有跳过或无结论影响的 checks 时也有通过路径。应让检查清单明确区分必跑门禁与按范围跳过的任务，再用仓库规则约束合并入口。验收确认检查结束后 PR 更新会拒绝，部署缺失必跑命名检查会失败。 [部署门禁](../../scripts/deploy_gate.py#L179) · [规则集上下文](../../scripts/apply_ruleset.py#L40)

### S8 模型管理权限与服务端出站

模型配置、测试连接和 AI 记忆查看使用通用 `staff_required`。地址入库前只有非空等常规字段检查，worker 随后把配置用于探针或外部补全。普通运营角色由此同时拥有查看敏感记忆和改变模型出站地址的能力。前提是该账号能通过运营登录和现有 IP、TOTP 等边界。私网可达性取决于 worker 所在网络。 [角色判断](../../chatapp/ops/decorators.py#L49) · [模型地址保存](../../chatapp/bot/ops_views.py#L110) · [探针与外发](https://github.com/shiliu153/chatapp/blob/2ce12e1f1d6956c245f641e48b93a8f8269b917a/chatapp/bot/llm.py#L125) · [记忆查看](../../chatapp/bot/ops_views.py#L302)

**整改与验收**。把模型管理、探测和查看记忆分别授权。将可用模型端点限制在明确批准的 HTTPS 目的地，并把重定向和网络出站限制纳入同一控制。保留模型变更与敏感访问的审计，验收低权限运营账号无法执行上述操作。

### S9 AI 记忆选择与数据外发

`memory_enabled=false` 会关掉 Qdrant 长期记忆检索和抽取。正常回复仍读取历史轮次并注入 MySQL 会话摘要，摘要任务也未读取该开关。外发内容包括当前用户输入、历史上下文及摘要，而 App 和 Web 的隐私正文只直接说明自建 IM 的聊天处理和一般第三方条款。用户能否理解“关闭记忆”后还会生成并使用摘要，需要产品口径明确。 [接口记忆约定](../api/bot.md#L320) · [回复上下文](../../chatapp/bot/tasks.py#L488) · [摘要任务](../../chatapp/bot/tasks.py#L1177) · [构建历史](https://github.com/shiliu153/chatapp/blob/2ce12e1f1d6956c245f641e48b93a8f8269b917a/chatapp/bot/prompt.py#L419) · [App 隐私正文](../../app/lib/features/legal/legal_texts.dart#L27) · [Web 隐私正文](../../web/src/features/legal/privacy.ts#L6)

**整改与验收**。区分当前会话所需上下文、跨会话摘要和长期记忆，明确对应开关及保留期限。绑定前说明模型供应商处理范围，使用测试替身检查关闭选项后实际发送给模型的数据。对摘要、抽取与主动消息应用一致的政策。

### S10 普通退出与令牌轮换

普通 Web 退出拉黑请求携带的 refresh 并清 Cookie。轮换会先使旧 refresh 进入黑名单，再缓存新 refresh 用于短时间的并发重用。普通退出没有推进同端会话版本，也没有撤销刚生成但尚未写回浏览器的新 refresh。并发刷新与退出可能使本退出流程无法覆盖同会话派生的全部凭证。App 的普通退出控制器清理本地凭证，独立的全端下线另走后端接口。 [刷新和宽限](../../chatapp/accounts/views.py#L462) · [普通退出后端](../../chatapp/accounts/views.py#L525) · [App 本地退出](../../app/lib/features/auth/session.dart#L153)

**整改与验收**。将轮换、同端退出和 IM 撤销纳入同一会话生命周期。验证两个标签页同时刷新或退出时，属于已退出会话的旧凭证和并发派生凭证均失效。使用设备退出、切号以及登录较晚回包的场景检查客户端只接受当前会话结果。

### S11 草稿跨账号隔离

Flutter 用 SharedPreferences，Web 用 localStorage，两端的草稿键都只有对端 ID。同一设备或浏览器切换登录账号后，如果新账号也与同一个对端聊天，旧草稿仍可能被读出或误发送。Flutter 的用户缓存重置和 Web 的会话重置也未清理草稿镜像。 [Flutter 草稿](../../app/lib/features/chat/draft_store.dart#L16) · [Flutter 用户缓存](../../app/lib/features/auth/session.dart#L119) · [Web 草稿](../../web/src/features/chat/draft.ts#L14) · [Web 会话重置](../../web/src/stores/session.ts#L16)

**整改与验收**。以当前账号和对端共同作为键，并在切换会话时清理内存镜像。历史草稿缺少账号归属，应隔离或清理。验收用合成文本检查共用设备、退出再登录及浏览器多标签页。

### S12 同步转码的进程模型

抢到转码槽时，Web 请求内直接调用 ffmpeg 与 ffprobe。`subprocess.run` 在 POSIX 使用 `preexec_fn` 设置资源限制。生产手册描述 gunicorn `gthread`，Python 官方文档指出线程环境中的该回调可能在子进程执行前死锁。转码全局并发闸能限制音频任务数量，但无法消除同进程其他线程与 fork 的交互。此处是配置组合导致的可用性风险。 [上传同步分支](../../chatapp/im/views.py#L405) · [子进程配置](../../chatapp/im/voice.py#L108) · [现网手册](../ops/runbook.md#L515) · [Python 3.11 subprocess 文档](https://docs.python.org/3.11/library/subprocess.html#subprocess.Popen)

**整改与验收**。优先评估统一交由受限 worker 转码。保留 CPU、内存、时限和协议约束，在受限进程或容器层实现。验收覆盖正常短音频、坏文件、worker 重启后的 pending 恢复和前后台请求延迟。

## 架构复杂度与可删减部分

| 优先次序 | 部分 | 判断与边界 |
|---|---|---|
| 先做 | IM 签发重复建号 | 缓存未命中分支和后续固定调用落到同一个 ensure 内部端点。合并为一次建号决策，保留失败重试和初始化昵称。 [签发实现](../../chatapp/im/views.py#L96) · [客户端语义](../../chatapp/im/client.py#L59) |
| 先做 | 未接通的 embedding 配置 | `BOT_RETRIEVAL` 和 embedding 字段提供了尚未接通的能力入口。实际为 Qdrant 拉取文档后由 Python 做字符相似度。先确认配置和数据无使用者，再从模型字段、配置、后台和文档成套删除。 [配置](../../chatapp/config/settings.py#L829) · [字段](../../chatapp/bot/models.py#L473) · [检索](../../chatapp/bot/memory.py#L890) |
| 优先收敛 | 宝塔、Compose 与任务调度 | 宝塔手册和 Compose 模板各有 worker 命令。Compose 命令未列明路由队列，宝塔手册记录的命令也早于 `bot` 队列。按 Compose 原样运行有任务积压风险，现网实际命令需核验。定时任务同时支持 cron 与 Celery beat，运维应明确每个环境的唯一调度入口。若保留 Compose 作恢复入口，应以实际队列消费和关键任务执行作为验收。 [部署关系](../../deploy/README.md#L372) · [Compose worker](../../deploy/docker-compose.yml.tmpl#L205) · [路由与定时](../../chatapp/config/settings.py#L250) · [宝塔记录](../ops/runbook.md#L570) |
| 按现网使用量决定 | Qdrant 与 AI 存储 | Qdrant 提供单独的存储域和过滤能力，当前没有使用向量评分。若允许回归现有 MySQL，少一套鉴权、监控、快照、保留与恢复流程，需先测每个绑定的记忆规模并规划兼容迁移。若独立存储仍是产品要求，先完善 S4 和真实 Qdrant 恢复验收。 [设计取舍](../superpowers/archive/specs/2026-12-03-emotion-bot-design.md#L44) · [测试替身边界](../../chatapp/bot/test_memory.py#L1) |
| 按客户端与业务退役 | 离线推送旧适配器、广场旧分页 | 手机推送已决定关闭，极光通道可独立盘点。内部消息回调仍支撑 AI 收件，站内通知也有独立接口。广场主列表旧 offset 分支在支持范围内的 APK 全部切换后可下线，评论和回复的分页由各自契约决定。 [推送决策](../backlog/2026-11-03-todo.md#L527) · [回调分流](../../chatapp/notifications/internal.py#L198) · [主列表兼容](../../chatapp/feed/views.py#L123) · [App 游标](../../app/lib/features/square/feed_repository.dart#L15) · [Web 游标](../../web/src/api/feed.ts#L4) |
| 随安全改动退役 | IM 零版本过渡逻辑 | imserver 仍保留签名令牌中 `sv=0` 的过渡放行。当前正常签发带对应设备版本。核对当前签发者、旧客户端支持范围与历史令牌寿命后，可随 S2 收紧校验。该兼容逻辑仍受外层签名校验约束。 [正常签发](../../chatapp/im/views.py#L115) · [过渡规则](../../imserver/src/auth/token.cpp#L260) |
| 保留职责，减少漂移 | Django、C++ IM、Web 和 App 契约 | 保留 Django 业务事务与 IM 实时消息职责，收紧跨服务授权同步即可。Flutter 和 Vue 的双端实现提供客户端功能，应继续共享 OpenAPI、WS fixture、设计 token 等源契约，并通过生成和测试控制重复。 [部署拓扑](../ops/runbook.md#L515) · [契约与生成物口径](../standards/sources-of-truth.md#L38) · [共享 WS fixture](../../imserver/tests/fixtures/ws/README.md) |

## 整改批次与验收

| 批次 | 处理内容 | 可判定的完成条件 |
|---|---|---|
| 第一批 | S1 准入与存量身份，S2 IM 撤销，S7 合并提交绑定 | 存量账号有迁移路径。单端及全端下线撤销旧 IM 凭证。自动合并只能合入已核对的提交 |
| 第二批 | S3 关系同步，S4 AI 删除，S5 暂存隔离，S6 异步覆盖 | 任务故障能自动补偿。删除成功须对应真实存储结果。原始音频在任何待处理状态下不可经 HTTP 读取。过时 worker 无法覆盖用户新内容 |
| 第三批 | S8 运营授权与出站，S9 记忆语义，S10 普通退出，S11 草稿，S12 转码进程 | 权限按职责收口。模型替身记录的数据符合用户选择。普通退出和换号具有统一的客户端与服务端边界。转码异常不拖住 API 进程 |
| 后续精简 | 合并重复建号，收掉未接通的配置，再判断 Qdrant 和双部署 | 其余业务生效。替代路径能通过本地验收和恢复演练。兼容入口下线有明确客户端范围 |

全栈后续修复按仓库单栈规则拆单。涉及 Django 与 IM 的会话协议，先定契约和部署顺序，再各自验证。文中验收条件使用合成账号、合成文本和本地隔离环境，接受生产配置核对后再给出线上风险判断。 [仓库执行约束](../../AGENTS.md)

## 尚需现场核验的事项

- 确认固定验证码开关、受影响账号范围和存量账号迁移渠道。核对时只记录开关与数量，避免把真实手机号或凭证写入报告。
- 比对生效的 nginx 私有媒体规则、Celery 实际消费的队列、定时任务单一入口及 Qdrant 备份恢复。仓库模板和手册可能与生产实例不同。
- 确认仓库的自动合并开关、默认分支的实际保护规则和必跑检查名称。供应链层面，仓库已使用带哈希的 Python 锁文件，并配置 npm 和 pip 的公告采集。基线锁文件的实时依赖公告需要由对应扫描结果提供。 [Python 锁文件](../../chatapp/requirements.lock) · [依赖公告采集](../../.github/workflows/l4-intake.yml#L129)
