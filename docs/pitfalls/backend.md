---
状态: 生效中
复核: 每次踩到新坑时
---

# 踩坑手册 · 后端(Django / 接口 / 数据)

> 索引见 [README.md](README.md)。铁律级契约见 [AGENTS.md](../../AGENTS.md) §一·五;部署形态见 [项目 README](../../README.md)「部署」。

## 环境与本地开发

- MySQL 本机 8.0,库 `chatapp_dev`,用户 `chatapp`(口令在 `.env`);建库/授权脚本 `chatapp/db_setup.sql`(可重复执行)。Python 用 anaconda 环境 `Django`(3.10)。
- ⚠️ **DB 每请求新建连接 + 本机 MySQL TLS 握手 ~250ms → 所有接口 ~280ms**。已默认 `DB_SSL_DISABLED=1`(settings 按 env 注入 `ssl_disabled=True`),接口降到 ~30ms。远程库/生产置 0 或改连接池;**接口变慢先量「建连 vs 查询」**,别猜。
- ⚠️ **Docker Hub 国内不可达**:拉 redis 要先从镜像源拉再打标签——
  `docker pull docker.m.daocloud.io/library/redis:7-alpine && docker tag docker.m.daocloud.io/library/redis:7-alpine redis:7-alpine`。
- ⚠️ **Celery worker 不 autoreload**:改 `im/tasks.py` 等任务代码后必须**手动重启 worker**,否则跑旧代码、新任务报 unregistered task(踩过:runserver 自动重载了,worker 还是几小时前的旧进程)。
- ⚠️ **`/dev/shm` 重启即空,而 `PROMETHEUS_MULTIPROC_DIR` 指向它**:`prometheus_client` 在 import 时
  按环境变量定 mmap 实现、构造指标时往目录里建 `*.db`;目录不在就 `FileNotFoundError`,gunicorn
  worker 直接起不来(2026-12-17 事故)。补建在 `config.metrics._ensure_multiproc_dir()`(必须在
  `import prometheus_client` 之前),`gunicorn.conf.py::on_starting` 也自己读 `.env` 再建 —— 别指望
  supervisor 的进程环境里已经有这个变量。

## 接口与契约(细节)

- ⚠️ **`GET /users/me` 响应里 `id` 是 profile 表主键,账号 ID 看 `user_id`**(与公开资料卡同源;我的页 ID 行显示 `u{user_id}`——取错会差一位,u7 显示成 u6,2026-09-12 修)。
- ⚠️ JWT 的 `user_id` claim 是**字符串**(SimpleJWT 行为),前端与自家 id 比对时转 int。
- ⚠️ **Git Bash 里 curl 发中文会 400**:`curl -d '{"昵称":...}'` 按本地 GBK 码页发出,服务端 UTF-8 解析失败(**不是后端 bug**)。冒烟用纯 ASCII,或把 JSON 写成 UTF-8 文件后 `--data-binary @file`。
- ⚠️ **Git Bash 会把 `/xxx` 形式的参数转成 Windows 路径**(MSYS 行为):给脚本传接口路径 `/users/me` 会变成 `C:/Program Files/Git/users/me`,请求全打空。对策:整条 URL 当一个参数传(含 `://` 不转),或前缀 `MSYS_NO_PATHCONV=1`。
- ⚠️ **`CELERY_` 前缀的键千万别放 `.env`**:Celery 配置**环境变量优先**(`celery/app/utils.py`:`os.environ.get('CELERY_BROKER_URL') or 配置值`),`load_dotenv` 一灌进环境就压过 settings 的一切覆盖(踩过:测试任务漏进开发 broker DB1,被 dev worker 真执行)。本项目键名 **`BROKER_URL`**;回归用例 `config.tests.CelerySkeletonTests.test_broker_uses_isolated_db_in_tests` 钉死。
- ⚠️ **`on_commit` 的语义是「DB 提交后」,不是「响应后」**(无 `ATOMIC_REQUESTS` 时不在事务里就立即同步执行)——别再往里塞慢调用。
- 验证码状态机(`accounts/sms_codes.py`):Redis hash `sms:code:{phone}`(`h`=HMAC 码/`n`=错误数/`c`=已消费)+ `sms:lock:`(15min 锁)+ `sms:send:`(60s 重发占位);校验走**单个 Lua 脚本**原子完成;校验成功不删码,TTL 缩短为 `SMS_REPLAY_TTL`(60s)幂等重放窗口。历史坑(已修):LocMem 时代 autoreload 重启验证码「凭空过期」→ 已迁 Redis(2026-09-12)。
- request_id(`config/request_id.py` + `middleware.py`):响应带 `X-Request-Id`;日志每行 `[request_id]`;`chatapp.request` 记录「方法 路径 状态 耗时」(≥`REQUEST_SLOW_MS` 升 WARNING);Celery header 透传;错误体 `{code, message, request_id}`。`LOG_FILE` 置路径则落盘(手测配 `--noreload`,防双进程抢写)。
- 限流维度:号码(60s 重发占位)+ IP(DRF throttling,计数在 Redis);额度 env 可调(DEBUG 放宽 200/600,生产 20/60);429 一律带 `Retry-After`。
- 分页约定:`/matches`、`/blocks` 用 LimitOffset(`{count,next,previous,results}`);前端 `ApiClient.getAllPages()` 跟 `next` 拉全量(匹配缓存要全量才能翻译所有会话名);候选卡不在此列。

## 合规与审核

- 封禁两级:`banned_light` 只禁滑卡(检查在 `discovery/views.py`);`banned_heavy` 全域 403——由全局权限类 `moderation/permissions.py::IsNotHeavyBanned` 拦截,**新增业务接口自动被覆盖**;白名单只有 `GET /users/me` 和 `GET /users/tags`。
- admin 小抄(`/admin/`,登录字段是手机号):照片审核在 users→照片(勾选后选动作,自动重算完善状态,驳回可能掉回未完善);举报队列在 moderation→举报(改「已处理」自动补处理人/时间);封禁在 users→资料(改 `status`+填 `ban_reason` → 自动 BanLog + 踢 IM)。拉黑/封禁日志是**只读对账页**(拉黑必须走 App 接口才会同步 IM)。
- 拉黑链路:双向不可见由 `moderation.services.blocked_user_ids` 统一过滤(候选、`/matches`、`GET /users/{id}` 404 全靠它);IM 黑名单经任务队列同步;拉黑方本机会话由 App 端 `deleteConversation` 删除。
- ⚠️ 前端写操作后要失效相关缓存(黑名单列表 provider 是全局缓存的,拉黑成功必须 `ref.invalidate(blockedUsersProvider)`;M3 手测 bug)。
- 举报:`POST /reports`,同人已有待处理 → 幂等返回已有(201 新建/200 已有);限流 20/天。
- 协议:`app/lib/features/legal/legal_texts.dart` 存文本 + `legalVersion`;**改文案要把 legalVersion +1**(弹窗会重新出现一次);测试脚手架 `pumpApp` 默认「已同意」,协议用例传 `{'legal.agreed_version': 0}`。

## 运营审核台 /ops/

- 独立 Django app `ops`:服务端模板 + HTMX;静态 vendored 在 `ops/static/ops/vendor/`(Pico.css/htmx),**不依赖 CDN,生产需 collectstatic**。
- 判据 `is_staff`(登录页直接拒非 staff;已登录非 staff 访问任何 ops 页面 → 403);建运营账号 = 建一个 is_staff 用户。
- 写操作与 admin 同源:`log_ban_change`(封禁审计+踢 IM)、`users/services.py::review_photos`(审核+资料状态重算+`reviewed_by/at` 审计)。解封走 `refresh_status()` 重算(admin 是手改状态,别混用)。
- 照片任何状态都可再审(已通过可「撤回并驳回」);「已跳过」= 照片已被用户删除的陈旧页面。

## 广场(feed)

- 五表 Post/PostImage/PostLike/PostComment/PostReport;限流 scope:`post_create 20/day`、`post_comment 60/day`、`post_report 20/day`(throttle 类对非 POST 放行)。
- ⚠️ **`visible_posts` 必须显式 `order_by`**:annotate 触发 GROUP BY 时 Django 会丢弃 Meta.ordering(SQL 里没 ORDER BY,顺序随数据库);流/我的动态两个查询都踩过。
- 删除收口 `feed/services.py::delete_post`:先关闭该动态全部 pending 举报(标 handled「动态已删除」+ 通知举报者),再删图片文件与行;**作者自删(DELETE /posts/{id})与 ops「删除动态」共用**。`PostReport.post` 是 **SET_NULL**(动态删除后举报行留档)。
- 评论通知链:评论创建 → `feed/services.py::notify_post_commented`(作者本人不通知)→ `im/tasks.py::post_commented` → 系统通知灰条。
- ops 两菜单:动态管理 `/ops/posts/`、动态举报 `/ops/post-reports/`(处理后给举报者发 `report_handled`;待处理 badge 在 `ops/context_processors.py`)。

## 在线状态(presence)

- 写入点唯一:`accounts/authentication.py::SessionJwtAuthentication.get_user()` 校验通过后 `users/presence.py::touch()`(**被顶号旧令牌 401 时不写**);Redis 键 `presence:{user_id}` = 最后活跃秒(TTL 7 天)。**前端零上报**(45s 心跳 + 日常请求天然在线)。
- 「在线」判据:最近 120 秒内有认证请求(`ONLINE_WINDOW_SECONDS`);App 被杀 → ≤2 分钟转离线。
- 接口 `GET /api/v1/presence?user_ids=`(逗号分隔,去重后 ≤100;`users/presence.py::PRESENCE_MAX_IDS`);省略:被拉黑(双向)/不存在/自己/重封禁;Redis 挂 → 全 null 不 500;限流 scope `presence`。
- ⚠️ 单次上限 100 个 id,**`PresenceController.refresh` 内部分片**——新增「随翻页增长的登记源」不用再操心上限(2026-09-13 起)。
- 在线状态是**公开信息**,不依赖配对;IM id → 账号 id 用 `u{id}` 约定(`accounts/models.py::im_user_id`),**不用 matchCache 翻译**(配对被清时旧实现会瞎)。

## 管理命令(补漏)

- `im_setup_system_account`(建「系统通知」账号,新环境跑一次,幂等);`im_sync_nicknames`(昵称全量同步,幂等);`seed_fake_users --count N`(造数,幂等、直调 IM 不必等 worker)。

## 账号注销(T-17)

- **`user.delete()` 之后 `user.id` 会变成 `None`** —— Django 的 Collector 会把被删实例的主键置空。所有要在 `transaction.on_commit` 里用到的值(`user_id`、`user.im_user_id`)必须在 `delete()` **之前**取好,否则会拼出 `uNone`,而且**不报错、静默错**。`users/services.py::delete_account` 里 `user_id` / `im_user_id` 都在删行前取。
- **`on_commit` 回调在 `APITestCase` 里默认不执行**(整个用例包在事务里且最终回滚)。要测副作用必须 `with self.captureOnCommitCallbacks(execute=True):` 包住请求。
- **IM 删号任务的参数是 `im_user_id` 而不是 `user_id`** —— 全项目唯一一处例外。原因:该任务在用户行删除**之后**入队,任务内查库必然拿到 `None`,沿用 `_user()` 兜底会静默跳过、删号永不发生。`im/tasks.py::delete_account` 的 docstring 有完整说明。
- **重封禁用户的注销天然被 403 挡住** —— `moderation/permissions.py::BAN_EXEMPT` 白名单只含 `("GET", "/api/v1/users/me")` 与 `("GET", "/api/v1/users/tags")`,`DELETE` 不在内。这是「防注销洗白」的屏障,**不要**为了「让被封禁的人也能注销」把 DELETE 加进白名单。
- **`feed.PostReport` 是 `post=SET_NULL`**:注销用户时,「别人举报他动态」的那些举报行会保留(`post` 置 NULL,运营留档),而「他举报别人」的行随 `reporter` 级联删除。这是既有模型行为,不是 bug。
- **给 `@api_view` 加方法会让文档门禁立刻变红** —— `ApiDocsCoverageTests` 双向比对 URLconf 与 `docs/api/*.md` 的信息行,新增 `DELETE /api/v1/users/me` 必须在同一次改动内写进 `docs/api/users.md`(分册首段的「含 N 个接口」计数也要改)。
- **DRF 的权限检查在方法分发之前**:给 `me` 加 DELETE 后,匿名请求拿 401、重封禁拿 403,都不会落到 405 —— 所以 `test_requires_auth` / 重封禁用例在实现前就是绿的,别被「实现前只有 7 例红」误导。
- **测试里别断言 refresh token 的具体值**:App 启动 `bootstrap()` 会静默刷新一次令牌,存的 refresh 已经不是登录时那个了。要断言「凭证没被清」就用 `isNotNull`。
- **Qdrant 里的记忆点不会随 `User` 级联消失** —— 记忆只存在 Qdrant,按 `BotBinding` 主键过滤;用户注销后绑定行没了,点就永久留在那里,谁都查不到。所以注销时必须**在删行的同一事务里**把该用户**所有状态**(含 `closed`)的绑定主键写进 `bot_memory_purge` 待办表,`User` 删成功后再逐个入队 `bot_memory_purge` 去删。待办表的 `binding_id` / `user_id`**故意不设外键**:设了就跟着级联删,待办表等于没写。
- **`memory.clear()` 失败要抛,不能返回 0** —— 返回 0 的语义是「本来就一条都没有」,和「存储坏了」混在一起会让接口把失败回成 204,用户以为删干净了(这正是 S4 之前的实际行为)。现在抛 `MemoryUnavailable`:用户侧接口变 503,任务 / 命令交给待办表重试,没有第三条路。

## 安全加固(2026-10-28)

- **图片必须先看 `size` 再解码**:`config/images.py::open_checked()` 只 `Image.open` 读文件头,检查 `width*height <= 2000 万` 后才允许 `exif_transpose`/`load`。反过来写(先转置再检查)等于让解压炸弹先分配几百 MB;测试用 `patch("config.images.MAX_IMAGE_PIXELS", 100)` + 20×20 图就能覆盖,不必真的造 1.4 亿像素。
- **重编码才等于剥离 EXIF**:只做 `exif_transpose` 不重编码,原始字节里的 GPS 仍在。三个入口(资料图/广场图/聊天图)统一 `normalize()` → 新 PIL 对象 → `save()`,并清空 `info`;测试用 `Image.Exif()` 写入 `0x010F`/`0x8825` 再读回断言不存在。
- **测试环境的 `DEBUG` 是 `False`**:Django 测试运行器会把 `DEBUG` 置 False,所以「空密钥放行」的旧用例会突然变红。媒体签名现在的规则是「未配密钥时只有 `DEBUG` 放行」,相关测试要显式 `@override_settings(DEBUG=True)`,验签类测试则统一给类加 `@override_settings(IM_MEDIA_SIGN_SECRET="s")`(签名与验签必须用同一个 secret,别在 `with` 里签、`with` 外验)。
- **媒体签名密钥的启动校验藏在 `DEBUG` 后面**:`config/settings.py::assert_production_media_sign_secret` 只在 `DEBUG=0` 且密钥为空时抛 `ImproperlyConfigured`,而验签侧 `im/media_sign.py::verify` 的空密钥放行判据也是 `DEBUG`。两者同口径是**有意的**(本地 `runserver` 要能起得来),但代价是:生产误开 `DEBUG=1` 时,「缺密钥」既不会挡住启动、也不会挡住验签,`/media/chat/` 等于不设防。所以部署核对单里的 `DEBUG=0` 是这条策略的另一半 —— 别把它当纯粹的开发便利开关。改这段判定时用 `config/tests.py::MediaSignSecretGuardTests` 的三条用例(生产空密钥 / 生产有密钥 / DEBUG 空密钥)双向覆盖,别只测一半。
- **`OPS_OTP_REQUIRED` 在测试里默认 0**:`DEBUG or TESTING` 时默认关闭,否则所有 ops 用例都会被 302 到 `/ops/otp/`。要测门禁必须 `@override_settings(OPS_OTP_REQUIRED=True)`;`force_login()` 只绕过密码,不绕过中间件,所以「已登录未验证」的状态正好可测。
- **TOTP 绑定是「先放 session,确认后才写库」**:首次进入 `/ops/otp/` 生成 `otp_pending_secret` 放 session,用户输入 App 上的码校验通过才写 `User.totp_secret`。不要一生成就写库——用户没绑成功就退出的话,下次登录会拿着一个自己不知道的密钥被锁死。
- **登录锁定用自定义后端,不是中间件**:`accounts/backends.py::ThrottledModelBackend` 在 `authenticate()` 前后计数,`/admin/` 与 `/ops/` 共用;锁定期间直接返回 `None`(与密码错误同表现,不泄漏状态)。测试要 `cache.clear()`,否则上一个用例的失败计数会串。
- **举报去重键在 `save()` 里维护**:`Report.dedupe_key` 是唯一约束,`save()` 会在 `status != pending` 时清空,并把 `dedupe_key` 补进 `update_fields`(只改 `status` 时也能清掉)。并发创建靠唯一约束 + `get_or_create` 回查,不要只在视图里 `filter().exists()` 判重。
- **`NUM_PROXIES=1` 的语义**:DRF 取 XFF 的**最后一段**作为客户端 IP。nginx 必须用 `proxy_set_header X-Forwarded-For $remote_addr;` 覆盖客户端传入值;若继续用 `$proxy_add_x_forwarded_for`,最后一段仍是真实 IP,但前面会保留伪造值,日志里别拿整条 XFF 当可信来源。
- **依赖锁定用 `requirements.lock`,不要直接 `pip install -r requirements.txt`**:`requirements.txt` 只表达区间,lock 是依赖闭包的精确版本(含 gunicorn 与传递依赖)。生成方式:在通过全量测试的环境里,从 `requirements.txt` 的直接依赖出发,用 `importlib.metadata` 递归 `requires`,按 `default_environment()` 合并 `sys_platform=linux` 求值 marker,输出 `名字==版本`。**换 Python 大版本必须重新生成**——celery/redis 的条件依赖(`async-timeout`/`exceptiongroup`)是按 Python 版本挂的。`config/tests.py::DependencyLockTests` 会拦住「加了直接依赖却没进 lock」和「lock 里出现区间」两种情况。
- **ffmpeg 处理上传音频必须给协议白名单**:只加超时不够 —— HLS/concat 这类 playlist 会让 ffmpeg 去拉 http 或读任意本地文件。现在统一 `-protocol_whitelist file,pipe`(输入是临时目录里的文件、输出是本机文件),再加 `-nostdin` + `stdin=DEVNULL` 防交互、`-map_metadata -1 -sn -dn` 丢弃元数据与字幕/数据流、`-threads 1` 限并发。资源上限(CPU / 地址空间 / 输出文件大小)由**子进程自己**设:argv 先过 `im/voice.py::_wrap_limits`,包成 `bash -c 'ulimit -t …; ulimit -v …; ulimit -f …; exec "$@"'`。**不要用 `preexec_fn`** —— 生产 gunicorn `gthread` 是多线程进程,`preexec_fn` 可能在子进程执行前死锁;`exec` 让 bash 原地换成 ffmpeg(pid 不变),所以墙钟 `timeout` 杀到的仍是 ffmpeg、不留中间进程。参数经 `"$@"` 原样传递、不拼字符串;`bash` 因此和 ffmpeg 一样被 `ffmpeg_available()` 当部署依赖查,Windows 上按 `os.name == "posix"` 跳过包装、只留墙钟兜底。
- **ops 抽审私聊媒体要留审计**:`ops.MediaAccessLog` 每次打开聊天图片/语音列表写一条(操作人/类型/筛选/条数/IP);列表的 `?reported=1` 只显示「最近 7 天被举报过的发送者」,与举报详情页的证据窗口一致。**审计写失败只能告警,不能 500**——否则 Redis/DB 抖一下运营就看不了队列。
- **抓取监控用 `cache.add` 去重,不要用自增计数**:同一小时内重复看同一个人不该累加,`cache.add(per_target_key)` 返回 False 就跳过;计数 key 首次 `incr` 会抛 `ValueError`(key 不存在),要捕获后 `set(1)`。整段包 `try/except` 静默降级:监控代码永远不能影响资料接口。

## 存储配额与候选池(M7,2026-10-28)

- **配额按库内 `bytes` 求和,不要每次上传 stat 磁盘**:`config/storage.py::usage_bytes()` 把四类媒体(`Photo.bytes`/`PostImage.bytes`/`ChatImage.bytes`/`ChatVoice.bytes`)各做一次 `SUM`,都走索引;`Photo`/`PostImage` 原本没有 `bytes`,本批加字段并在上传时写入,存量用 `media_bytes_backfill` 补。**没回填就上线会让老用户看起来零占用**,配额形同虚设。
- **配额检查必须在落盘之前**:聊天图先算「原图 + 缩略图」再 `file.save`;广场图先把所有图 `normalize` 完再统一 `ensure_quota` —— 反过来会在超限时留下已写入的文件,而 `APIException` 回滚事务不会删文件,只能等 `media_cleanup` 扫孤儿。
- **413 不是 400**:配额超限抛 `StorageQuotaExceeded`(`APIException`,`status_code=413`,`detail_code=41301`),由统一异常处理器包成信封;客户端按 `code=41301` 分支提示「删照片/等过期」,不要匹配 message(里面带具体 MB 数)。
- **候选池不能再写 `order_by("?")`**:全表 `ORDER BY RAND()` 会给每行算随机数再排序,数据量一上来就是慢查询。现在按 `Profile.shuffle_key`(带索引)取 `CANDIDATE_POOL_SIZE` 条,再 `random.sample` 出本次要的条数;键由 `refresh_shuffle_keys` 每天轮换,新用户注册时自动生成。
- **删除/过期不扣配额**:用量是实时 `SUM`,删照片、聊天图 30 天过期后自动回落;不要在删除时再 `update` 一个计数列,那样两边一定会漂移。

## 注释规范

- **规则文档**:`docs/standards/python.md` 是 Python 注释的单一事实来源(模块头模板、`Args`/`Returns`/`Raises` 写法、行内注释禁令、豁免清单)。改注释前先看它,不要自创格式。
- **门禁在哪**:`chatapp/config/comment_coverage.py`(纯标准库 AST 检查)+ `config/tests.py::CommentCoverageTests`。`python manage.py test` 会跑,漏写即红;本地秒级自查 `cd chatapp && python config/comment_coverage.py`(不依赖 Django,不必等测试框架启动)。
- **为什么 `test_*` 用例豁免**:用例名本身就是完整句子(`test_testing_uses_isolated_redis_db`),再补一句 docstring 是纯噪音。同理豁免 `setUp`/`tearDown` 等框架生命周期钩子、`Meta` 这类声明式内部类、函数内的闭包与局部类(测试里大量 `fake_request`/`FakeTask` 打桩属于此类)。
- **为什么口语词只提示不拦截**:`--warnings` 的词典必然误报 —— 「兜底」在技术语境里合法,「踩坑记录」更是规范模板自己要求的写法(所以黑名单对「坑」做了 `(?<!踩)` 排除)。做成硬门禁会逼后人写 `# noqa`,反而降低规范权威性。硬拦的只有三项:模块头缺失、函数/类 docstring 缺失、emoji/`⚠` 类装饰符号。
- **豁免规则一律按名称与嵌套形态判定,不按文件路径**。基于文件名的特判(判断 `test*.py` 还是 `*tests.py`、路径分隔符、大小写)是门禁脚本最容易出错的地方,值得为它放弃几十行注释的「整齐」。
- **改写注释时信息只增不减**:本项目大量注释承载踩坑结论(踢人顺序、`BROKER_URL` 前缀、`account_import` 覆盖行为)。清理语气与格式可以,**技术结论一条都不能丢**。
- **验证「只改了注释」的土办法**:用 `ast.dump` 剥离 docstring 后比对改动前后的 AST,两边一致即证明代码零改动。本次规范化全程用它兜底,抓到过一次补 docstring 时误删函数体的事故。

## 令牌硬化(2026-10-28)

- **Web 的 refresh 只走 Cookie,App 仍走响应体**:`accounts/cookies.py::wants_cookie()` 只认请求头 `X-Client: web`。不要用 User-Agent 判断 —— UA 可伪造且难测;自定义头跨域会触发预检,而生产 CORS 白名单为空,第三方站点发不出来。
- **Cookie 的 `Path` 是 `/api/v1/auth/`**,只在 refresh/logout 两个请求上携带。改成 `/` 会让每个业务请求都带上这个 30 天凭证,暴露面白白扩大。
- **`Secure` 必须跟 `HTTPS_ENABLED` 联动**:本地 http 调试时加 `Secure` 会被浏览器直接丢弃,表现成「登录成功但刷新立刻掉线」。
- **刷新轮换要留宽限(`REFRESH_REUSE_GRACE`,默认 60 秒)**:`BLACKLIST_AFTER_ROTATION=True` 下,两个标签页同时刷新时先到者会把旧 refresh 拉黑,后到者原本会 401 被踢回登录页。轮换时把「旧 jti → 新 refresh」写缓存,命中就复用同一对新令牌(不再轮换);超过宽限的复用视为泄露重放。**宽限不能绕过单设备登录** —— 命中缓存后仍要校验 `session_version`,否则被顶下线的设备能借宽限续命。
- **读 Cookie 分支时别直接碰 `request.data`**:Web 的刷新请求体是空的,DRF 解析空 JSON 体会抛 `ParseError`(400)。`views._body_refresh()` 把它当「没带」处理,再回落到 Cookie。
- **注销必须幂等**:`POST /auth/logout` 对「没有 token / 已过期 / 已拉黑」一律 204。`blacklist()` 可能因缺 `OutstandingToken` 抛异常,这里只能吞掉 —— 注销的目标是「以后不能用」,不是「本次一定拉黑成功」。
- **`response.delete_cookie()` 没有 `secure` 参数**:Django 5.2 的签名是 `(key, path, domain, samesite)`,传 `secure` 会 `TypeError`。要清 Secure Cookie 靠同名同 Path 即可。

## 第二轮安全整改(2026-10-29)

- **`SECRET_KEY` 断言在模块加载时执行,`override_settings` 改不动**:`config/settings.py` 在 `DEBUG=0` 且密钥仍是 `dev-insecure-change-me` 时直接抛 `ImproperlyConfigured`,进程根本起不来。测试不能靠 `override_settings(SECRET_KEY=...)` 复现,要直接调 `assert_production_secret_key(secret, debug)`。生产漏配的后果是 JWT / 验证码 HMAC / 媒体签名全部可用公开常量伪造,必须让它「启动即失败」而不是静默降级。
- **验证码日志只在开发模式出现**:`accounts/services.issue_code()` 只在 `SMS_DEV_MODE=1` 时打码,且手机号脱敏成 `138****8000`;`notifications/backends.ConsoleSmsBackend` 在 `SMS_DEV_MODE=0` 时**只记 error「未接入真实短信商」,不记验证码**。接真实短信商时替换 backend 即可,不要把码重新加回日志 —— 日志采集、云日志、运维都能读到。
- **固定验证码必须有白名单兜底(B-1 / K-1 / B-1c)**:`sms_send` 与 `sms_verify` 都会先过 `services.ensure_phone_allowed()`;名单外的号码在发码入口就被 403 拦掉,既不落码也不占 60 秒重发间隔。**两个入口都要拦**:只拦 `sms_verify` 会留下「码已下发、名单才收紧」的窗口。**名单的主数据源是数据库**(`accounts.PhoneAllowlist`,运营在 `/ops/allowlist/` 维护),`.env` 的 `SMS_PHONE_WHITELIST` 只是兜底种子 —— 判定顺序是「库内停用 → 拒 / 库内启用 → 放 / 种子里有 → 放 / 库或种子非空 → 拒 / 两边都空 → 按 `SMS_ALLOWLIST_STRICT`(生产 fail-closed 一律拒)」,**2026-11-08 起「库与种子都空」在生产是「全拒」而不再是放行**(表现为「谁都登不进来 + `accounts.E001`」;历史口径「两边都空 = 不限制」见 backlog B-1c,那是 2026-11-04 的事实),它和 `SMS_DEV_MODE=1` 是同一个风险的两半,改其中一个必须同时看另一个。停用必须优先于种子,否则 `.env` 里那些老号永远停不掉。残余风险:名单内号码仍是固定码 `123456`,且 403 与 200 的差异构成一个(受 20 次/小时 IP 限流约束的)号码探测口子。**2026-11-03 已确定本项目不接入短信商** —— 白名单因此是长期准入机制而不是临时止血,所以「名单里有哪些号」本身就是安全边界:一个号泄露 + 固定码 = 该账号被接管。
- **名单快照缓存必须由写路径显式失效(B-1c)**:`ensure_phone_allowed()` 读的是一份 `(启用, 停用)` 快照(`accounts/allowlist.py`,key `sms:allowlist:snapshot`,TTL `SMS_ALLOWLIST_CACHE_TTL` 默认 60 秒)。「改完立刻生效」靠的是写路径调 `invalidate()`,**不是** TTL —— 新增一条写名单的路径(命令、脚本、Django admin)忘了清缓存,就会出现「后台显示已停用、App 还能发码」这种最难查的状态。TTL 只是给「绕过应用直接改库」兜底。另外缓存读失败要退化为直查数据库(不能因为 Redis 抖动就放行或拒绝),这一点在 `snapshot()` 里已经处理。
- **`client_ip()` 只信可信代理转发的头**:`settings.TRUSTED_PROXY_IPS`(默认 `127.0.0.1,::1`,支持 CIDR)命中的直连对端才采信 `X-Real-IP` / XFF 末段,否则一律用 `REMOTE_ADDR`。生产 Django 只监听回环,由本机 nginx 反代;`/admin/`、`/ops/` 的 nginx 片段必须**显式**写 `proxy_set_header X-Real-IP $remote_addr;` 与 `X-Forwarded-For $remote_addr;`,不能只依赖 `include` —— 漏配时后台 IP 白名单与登录锁定会全部挤在 127.0.0.1。
- **`FileField.save(save=False)` 仍然立即写盘**:`save=False` 只跳过模型保存,文件已经进存储。聊天图片的配额检查必须放在**任何一次** `file.save` 之前,否则超配额时 413 已经返回、磁盘上却留下没有数据库行的孤儿文件;测试直接断言 `media/chat/` 下无新增文件。
- **OTP 用时间戳而不是布尔标记**:session 里存 `otp_verified_at`,`ops/otp.is_verified()` 按 `OPS_OTP_TTL`(默认 12 小时)判定;旧的 `otp_verified=True` 一律视为未验证。升级后运营第一次进 `/ops/` 会要求重验一次,这是预期行为。`otp_verify` 通过后同时 `pop` 旧布尔键,避免两套标记并存。
- **`ids` 过滤用 `int()` 不要用 `str.isdigit()`**:`"²".isdigit()` 为真但 `int("²")` 抛 `ValueError`,`pk__in` 求值时就是 500。ops 照片审核的 id 列表逐个 `try: int(value)` 并限制 500 个。
- **动态举报去重键与用户举报同款**:`feed.PostReport.dedupe_key`(`举报人:动态:pending`)是唯一约束,`save()` 在离开 pending 时清空并把字段补进 `update_fields`;并发提交靠唯一约束 + `get_or_create` 回查。MySQL 唯一索引允许多个 `NULL`,所以「处理完可以再举报」不需要额外逻辑。**注意**:`post=SET_NULL` 后旧键仍保留旧 post id,不要改成用 `post_id` 现算。
- **`logout` 限流 + `Origin` 同源校验**:`/auth/logout` 是匿名接口且会写黑名单表,按 IP 限流 60/小时;`same_origin()` 在 `DEBUG` 下直接放行(Vite 代理用 `changeOrigin` 会把 `Host` 改成 127.0.0.1,强校验会误杀本地开发),生产按 `Origin` 与 `Host` 比对,跨站 403。
- **`ALLOWED_HOSTS` 为空时开放重定向会复活**:`url_has_allowed_host_and_scheme(..., allowed_hosts=None)` 会放行任意主机。`ops/otp._safe_redirect()` 在名单为空时退化为「只允许 `/` 开头且不是 `//` 的相对路径」。
## 资料页访问记录 / 谁看过我(2026-11-01)

- **`GET /users/{id}` 带写副作用,这是有意为之**:访问记录的唯一入口是 `users.services.record_profile_view()`,它由 `public_profile` 在返回前调用。好处是 App 与 Web 都走同一个 `GET`,不可能漏报、也没法伪造;代价是 REST 语义不纯。**若将来给这个接口加 CDN 或反向代理缓存,必须改成前端显式上报**,否则缓存命中会漏记、预取会误记。
- **写库必须包在内层 `transaction.atomic()` 里**:`update_or_create` 撞唯一约束(`uniq_visit_viewer_owner`)或外键失败时,如果不回滚到保存点,会毒化外层事务 —— 测试里表现为后续查询抛 `TransactionManagementError`,生产上表现为同一个请求里后续的查询全挂。`except IntegrityError` 之后的 `update()` 重试放在保存点回滚之后,所以是安全的。
- **30 分钟窗口用 Redis `cache.add` 去重,不要每条 GET 都 UPDATE**:同一对 `(viewer, owner)` 半小时内只写一次,`last_at` 的精度就是 30 分钟。这个精度是刻意的:列表只渲染「刚刚 / 3 小时前 / 昨天」,没有人需要毫秒级。
- **访客监控与访客落库是两个独立窗口,不能共用 early return**:抓取监控按「自然小时」分桶(1 小时),访客记录按 30 分钟。重构时如果把 `if not first_time: return` 放在最外层,30 分钟窗口过期后会被 1 小时的 key 挡住,`last_at` 永远停在第一次。
- **没有 Profile 的访问者不落库**(2026-11-03 起):`Profile` 是懒创建的,访客列表又只展示「资料完善 + 有过审照片」的人,所以「没有资料行」等价于「不会展示」,直接跳过;不要为了容错再按「未隐身」写一行。`Profile.objects.filter(...).values(...).first()` 为 `None` 时 return。
- **已配对的人不需要单独过滤**:配对的前提是双方都划过对方,而列表已经排除「我已划过」,所以 `Match` 表一次都不用 join。
- **保留期 90 天靠命令清理**:`purge_profile_visits`(默认 dry-run)。访客记录属于个人信息,不清理就是无限期留存,合规上说不过去。一键部署的 `maintenance.sh` 已包含 `--apply`(M-1)。
- **写库口径必须与展示口径一致**(M-2):只给「`status=complete` 且至少一张已过审照片」的访问者落库。否则批量造号每小时能写百万行,而这些人永远不会出现在列表里。`PROFILE_VISIT_MAX_PER_OWNER`(默认 500)再兜一道:超过上限按 `last_at` 淘汰最旧行。
- **访客接口要按用户限流**(M-3):`visits` 每次跑 Swipe/Photo/Block 三个子查询,`visits/count` 单请求多次聚合。额度 `VISITS_RATE=120/hour`、`VISITS_COUNT_RATE=240/hour`,测试里用 `patch.dict(Throttle.THROTTLE_RATES, {...})` 调小,别循环 120 次。
## 候选池缓存(2026-11-02)

- **失效用版本号,不用延迟双删**:键是 `disc:cand:{uid}:u{用户版本}:g{全局版本}:p{池大小}`。写路径只 `INCR` 版本,旧键立刻不可达,不存在「删了 key 又被并发读回填一份脏数据」的窗口;延迟双删还得赌第二次删除落在回填之后,而多 worker 下这个顺序没有保证。删除只用来回收内存,TTL(默认 30 秒)负责兜底。
- **两级版本**:`disc:ver:{uid}` 只影响自己的池(滑卡、改偏好);`disc:ver:global` 影响所有人(照片过审、资料字段变更、封禁)。**漏掉全局版本的典型症状**:A 换了城市,别人的候选池却还是旧的,直到 30 秒 TTL 到期。
- **`bump_version` 必须先 `cache.add` 再 `incr`**:直接 `incr` 在键不存在时抛 `ValueError`,若回退成 `set(key, 1)`,并发首次写入会把别人已经加上的计数覆盖掉(丢失更新,50 线程压测能稳定复现)。`cache.add` 是原子的,只有第一个线程建成,其余走 INCR。
- **缓存必须 fail-open**:`config/cache_utils.get_or_load` 把 Redis 异常全部吞掉并直接查库。反例:把 `cache.get` 的异常放出去,限流器(也用同一个 cache)会把它变成 500 —— 缓存故障升级成全站故障。
- **三防的落点**:穿透 = 空结果也写 `NULL` 哨兵(短 TTL);击穿 = 回填前抢 `SETNX` 锁,没抢到的等 250ms 再兜底自己查;雪崩 = TTL 加 ±10% 抖动。指标在 `/metrics` 的 `cache_hits_total` / `cache_misses_total` / `cache_errors_total`,命中率是「加缓存到底有没有用」的唯一证据。
- **测试要点**:`discovery/test_cache_consistency.py` 用 `patch.object(services, "_query_pool_ids")` 数查库次数,而不是数 SQL 条数 —— 池子查询是一条 SQL,但带多个子查询,数 SQL 条数会误判。并发用例用 50 线程 × 20 次 bump 验证版本号不丢计数。

## 查询质量与并发写入(2026-11-03)

- **`get_profile` 会做请求内记忆**:结果挂在 `user._profile_cache` 上,一次请求里视图/权限类/序列化器各调一次也只查两次库(候选接口冷请求 19→16 条 SQL)。**代价**:同一个 `user` 实例跨请求复用时,看到的仍是首次加载的 Profile;管理命令里要读最新资料请 `refresh_from_db()` 或重新取实例。
- **列表接口的 N+1 用「页大小不变性」断言,别只写死条数**:`limit 5` 与 `limit 10` 的 SQL 条数必须相等,一旦有人漏写 `prefetch_related`,条数会跟着页大小涨;固定预算反而容易被「加了一条无关查询」掩盖。
- **并发幂等测试必须用 `TransactionTestCase`**:`TestCase` 把用例包在事务里,线程看不到未提交数据,竞态永远复现不出来。用例里每个线程要新建 `APIClient`(连接不能跨线程共享)。
- **没有冗余计数列就不要硬造**:赞数/评数是查询时 `COUNT(DISTINCT)`,不存在「并发自增丢更新」;给它加一列 `like_count` 反而要维护一致性。先确认数据模型,再决定要不要 `F()`。
- **`blocked_user_ids` 一次请求只查一次**:它内部是两条 SQL(我拉黑的 ∪ 拉黑我的)。分页函数里若先 `count()` 再取当页,记得把同一个 `base` 传下去,否则拉黑查询会执行两遍。

## 索引与 `EXISTS` 的反直觉点(2026-11-03,A-2)

- **`exclude(a, b)` 不是「两个都不要」,而是 `NOT (a AND b)`**:想同时排除两件事必须分两次
  `exclude()`。2026-11-03 把拉黑过滤写成 `.exclude(*两条 EXISTS)` 时,单方向拉黑的行全部漏了,
  被 `moderation/tests.py::BlockVisibilityTests` 抓住。列表类查询统一走
  `moderation.services.exclude_blocked(qs, me, "<对方 id 字段>")`,它内部就是逐条 `exclude`。
- **带 `OR` 的 `EXISTS` 会让 MySQL 放弃半连接**:`EXISTS(... blocker=me AND blocked=other
  OR blocked=me AND blocker=other)` 在 2 万访客上实测 **565ms**,拆成两条单列 `EXISTS` 只要
  **103ms**(与完全不加过滤同价)。EXPLAIN 的信号是外层出现 `Start temporary ... End temporary`
  与 `Using join buffer (hash join)`。
- **MySQL 8 会把「被新索引左前缀覆盖」的外键索引当冗余删掉**:给 `discovery_swipe` 加了
  `(target_id, action, created_at DESC, id DESC)` 之后,`target_id` 的独立外键索引消失了
  (配对表的 `user_b_id` 同理)。所以「加索引后想回滚」时 `DROP INDEX` 会报 **1553
  (needed in a foreign key constraint)** —— 得先补一条单列索引再删。线上回滚同理。
- **降序索引要和排序键一起写**:`Meta.ordering = ["-created_at"]` 的列表,索引写成
  `(过滤列, 排序列 DESC, id DESC)` 才能把 filesort 一起消掉(MySQL 8 原生支持降序索引;
  MySQL 5.7 忽略 DESC,但反扫仍可用)。

## 第四轮安全整改(2026-11-08,R4-A1 / B2)

- **Redis 缓存不能存 pickle,而且换序列化器必须同时提 `CACHES.VERSION`**:`django_redis` 的默认序列化器是 `PickleSerializer`,每次 `cache.get` 都会 `serializer.loads` ——「能写 Redis」就等于「能在 web/worker 进程里执行代码」(第四轮 H-1,Redis 与业务容器同网且当时无口令)。所以 `CACHES["default"]` 显式写了 `OPTIONS["SERIALIZER"] = "django_redis.serializers.json.JSONSerializer"`。JSON 只认 dict/list/str/int/float/bool/None:仓库里原有的缓存值都满足(int / str / list[int] / `config/cache_utils.NULL` 哨兵串),唯一条目是名单快照的 tuple(frozenset),已改成 JSON 结构。**关键第二步是把 `VERSION` 从 1 提到 2**:旧键里存的仍是 pickle 字节,JSON 解析会抛异常,不提版本 = 上线后第一批请求全线 500;提了版本,新键多一段 `chatapp:2:` 前缀,旧键永不被读取、自然过期。顺带一个反直觉的收益:`cache.incr` 在 pickle 下存的是带长度头的字节串,换 JSON 后是 `b"0"` 这种纯数字串,`INCRBY` 能直接命中,`config/cache_utils.bump_version` 由「Lua 判整数失败后退回 get+set」变成原子路径 —— **但别为了这个去改调用方**。**改 `SERIALIZER` 的检查清单:同一次改动里提 `VERSION`、确认所有缓存值的类型都能 JSON 化、上线后 `redis-cli --scan --pattern 'chatapp:2:*'` 有键而 `chatapp:1:*` 只减不增。**
- **准入名单快照必须自证,验签失败只能「当未命中」**:关掉 pickle 只解决了「反序列化执行代码」,「能写 Redis 的人往快照里塞一个手机号」这条路还在(准入名单本身就是安全边界)。所以 `accounts/allowlist.py` 的缓存值是 `{"active": [...], "disabled": [...], "sig": "<hex>"}`,`sig` = HMAC-SHA256,**key 由 `SECRET_KEY` 派生**(`sha256(f"allowlist:{SECRET_KEY}")`,不直接用 `SECRET_KEY`,让用途之间互不牵连、`SECRET_KEY` 轮换时签名自动跟着变);载荷给每条记录加 `a:` / `d:` 组别前缀再 `\x00` 拼接,否则 `active=["1"],disabled=["23"]` 与 `active=["1","23"],disabled=[]` 会算出同一个签名。读侧结构不对、类型不对或 `hmac.compare_digest` 不过,一律 `logger.warning` 后**当作未命中 → 查库回填**,**绝不能放行未签名内容**(那是把攻破面从「执行代码」换成「直接进名单」);伪造者没有 `SECRET_KEY` 就造不出可用快照。同理,缓存读失败要退化为直查库,不能因为 Redis 抖动就放行或拒绝。
- **`PhoneAllowlist` 若注册进 Django admin,必须同时加 `save_model` 钩子写 `PhoneAllowlistEvent`**:R4-B2 建的审计流水(`add` / `enable` / `disable` / `seed_import`)只有 `/ops/allowlist/` 的视图和 `allowlist_seed_import` 命令会写,目前这张表**没有**注册进 `/admin/`。将来谁为了图方便把它挂进 admin,一次「改 `is_active` + 保存」就会**绕过审计** —— 安全边界的「谁把谁放进来 / 拿掉」查不到了。要挂就同时重写 `ModelAdmin.save_model()`(对比改动前后的 `is_active`,分别落 `enable` / `disable` 流水,带上 `request.user`)与 `delete_model()`(名单是只停用不删除的,真要放开得先想清楚审计怎么留)。另外:**`allowlist.invalidate()` 写在 `transaction.atomic()` 内(commit 前)是安全的,别误挪到 `on_commit`** —— 它与写库在同一处顺序执行、失败必留 warning,挪进 `on_commit` 就多出一条「写库成功但失效回调没跑」的分离路径(回调可能根本不执行,`TestCase` 里默认也不跑,测试会误以为清了);最坏情况(并发读把旧快照回填)无论放前放后都存在,兜底是 TTL 60 秒。顺序也不能反:**先写流水再 `invalidate()`**。

## 多端会话(2026-11-08,批次 K)

- **踢人顺序不能反(老坑),而且多端后「踢谁」必须带端维度**:`/im/user_sig` 里踢旧会话必须发生在**签发新签名之前**,反了会把本机刚建立的连接一起踢掉,客户端收到 KickOffline 会误报「账号已在其他设备登录」(2026-09-12 手测回归)。多端在线后同一个坑多了一层:**「待踢旧会话」标记必须带端维度**(`im:kick_pending:{uid}:{ct}`)。标记不带端时,一个 App + 一个网页共用一个标记,谁先来拉签名谁就把对方的在线会话踢了 —— 表现是「网页一登录,手机的 IM 就掉线」。同理 `im/tasks.sync_session_version` 必须**循环两端**同步版本:只同步登录那一端,另一端在 imserver 侧就永远没有行可比对。
- **判端只在登录签发时看请求头,`user_sig` 与鉴权一律只看令牌**:`X-Client` 只在**登录签发**(`sms_verify` / `token/refresh`)时用来决定写哪一端;`POST /im/user_sig` 及之后所有路径一律用令牌里的 `ct` claim 回查 `(user, ct)` 的会话版本(2026-12-11,S2:此前 `user_sig` 读请求头,「令牌 ct=web + 头 X-Client: app」会被按 app 端签发并顶掉手机端)。反过来做(鉴权 / IM 签发时读请求头)会让「Web 某个请求漏带 `X-Client`」被当成 App,把真 App 顶下线 —— 这正是多端设计(`docs/superpowers/archive/specs/2026-11-08-multi-device-session-design.md` §4.1)与 S2 契约 §3 要避免的漂移。
- **`kick_user` 的 `client_type=None` 是「踢全部」,别改成必填**:封禁(`ban_notice`)、注销(`delete_account`)都走这个语义。改成「按端踢」会让被封禁的账号在另一端继续在线。但**「退出所有设备」(`kick_all_devices`)例外**:它要带撤销版本,而 `version` 是**按端**的,所以它两端各踢一次、各带自己的 `version`(2026-12-11,S2)—— 只发一次「`client_type=None` + 单个 `version`」会让 imserver 把同一个值写给两端,被写高的那一端下次登录签出对不上的 `sv`,自己被 `40101` 挡住。
- **下线撤销必须带版本,否则「踢了等于没踢」**:`/internal/kick` 只断连接不碰版本,旧 IM 令牌在断开之后仍能重新握手、继续读历史,窗口一直到下次登录同步版本才关。**带 `version` 的入口共四条**:`kick_device` / `kick_all_devices` / 登录链路的 `im/views.py::user_sig` / 登录兜底 `im/tasks.py::kick_pending`。后两条是 #783 补的漏网:PR #723(S2)当初只接了前两条,于是「同类端旧连接被踢断后旧令牌还能重新握手」。前三条都在**任务体 / 视图里查**(或复用刚同步的)该端版本;`user_sig` 的顺序固定为「`set_session_version` → 取该端版本 → `kick_user(..., version=...)` → 签发签名」,反了(先踢后同步版本,或踢时不带版本)imserver 收到的还是旧版本,等于没撤销。`kick_pending` 的版本必须**任务体查库**(`device_session.version_of`),别塞进 Celery 参数(任务参数是 id)。imserver 侧「先单调写版本、再断连接」;契约见 `docs/superpowers/archive/specs/2026-12-11-im-session-revocation-design.md` §2–§3(§3.5 是这两处补齐的清单)。
- **封禁 / 注销那条路**继续**不带** `version`(也不带 `client_type`):`ban_notice` 是 `block=True` 踢全部端,`delete_account` 的参数只有 `im_user_id`(用户行已删,查不到版本)。它们只断连接、各有自己的拒绝路径;用例 `test_ban_notice_heavy_kick_carries_no_version` / `test_kick_carries_no_version` 把它钉住了 —— 别因为「顺手把撤销版本补齐」把它们也改了。
- **端会话行缺失时按历史列兜底,不要一律拒绝**:`User.session_version` 停用后,`accounts.device_session.current_version()` 在该端没有行时退回读它 —— 造数脚本、压测账号(`perf_tokens`)以及升级前从没在该端登录过的账号都属于这种情况,直接拒绝会把这些账号的令牌全判成 `40101`。`user_sig` 里用 `ensure_version()` 补建行(不递增),保证签发的 `sv` 一定是 imserver 见过的值。
- **迁移里必须带桥接数据迁移**:`0006_devicesession` 除了建表还要给存量账号按 `User.session_version` 补 `app` + `web` 两行(同值)。漏了这一步,线上老令牌(无 `ct`、`sv` 等于 `User.session_version`)在升级瞬间集体 `401 + 40101`。两行取同一个值是有意的:升级前网页端签的 refresh 同样没有 `ct`。
- **「下线」是打标记,不是删行(2026-11-09,issue #182)**:`DELETE /devices/{ct}` 只 `version + 1` 而不标记时,`GET /devices` 照旧返回那一行 —— 用户眼里「点了没生效」(批次 M 的模拟器验收就是这么发现的),于是 `DeviceSession` 加了 `logged_out_at`。但**别把「从列表消失」实现成删行**:行一删,该端版本号回到默认值,被下线设备手里的旧令牌反而又对得上,等于把下线做成了安全漏洞。正确姿势是版本继续单调递增 + 列表只查 `logged_out_at IS NULL` + 该端登录时清空标记(`device_session.login/logout` 是仅有的两个写入口)。
- **普通退出也走「撤销该端会话」那条路径(2026-12-11,S10)**:`POST /auth/logout` 从 refresh(请求体 / Cookie 任一来处)尽力解析出 `(user_id, ct)`,解析得出就与 `DELETE /devices/{ct}` 共用 `accounts/views.py::_revoke_client_session`(该端版本 +1 + 打下线标记 + 入队 `kick_device`),之后才拉黑本次 refresh;解析不出(缺失 / 过期 / 伪造)只清 Cookie,仍 204。**解析必须用 `token_backend.decode(raw, verify=True)`,不要用 `SessionRefreshToken(raw)`** —— 后者会查黑名单,而并发标签页手里那条「刚被轮换掉」的 refresh 恰恰一定在黑名单里;退出认不出它,宽限缓存里派生的新 refresh 就漏在撤销之外(那正是 S10 要关的口子)。**也绝不能为了「多认几条」把签名校验关掉**:这是匿名接口 + 会推进版本,关掉等于让任何人按任意 `user_id` 顶掉别人的会话。宽限缓存**不需要单独清理**:版本一推进,宽限里派生出来的令牌都带着旧 `sv`,下一次请求即 `40101`,`accounts/test_logout_revocation.py` 有用例钉住这一条(别把它「优化」成只看黑名单)。

## 感情 bot:轮次锁与 `deferred`(2026-12-04,P0)

- **锁的粒度是 binding,不是用户,释放时必须比对 token**:`bot:lock:{binding_id}`(TTL 90 秒)保证「同一段对话一问一答」。按用户加锁会让「一个用户同时和两个 bot 聊」互相堵死;释放时不比对 token 更阴:锁过期后可能已被下一轮拿到,直接 `DEL` 等于把别人的锁删了,于是两轮并发生成、用户收到两份回复。`bot/services.py` 的 `acquire_lock` / `release_lock` 是唯一入口,别在别处再拼一次键名。
- **`deferred` 不是终态,别把它当「已处理」**:`BotTurn.status` 只有 `sent` / `skipped` / `failed` / `superseded` 算终态。模型不可用时整轮落 `deferred`、一条消息都不发,bot 在 presence 里显示离线;探针从 0 翻回 1 时 `probe_llm` 会排 `resume_deferred`。**恢复时按 binding 合并**:只取最近一条 deferred,更早的标 `superseded` 并把文本并进最近那条 —— 逐条补发会让用户在一秒内收到七八条互相矛盾的旧回复。判断「要不要补」用轮次的 `created_at`,不用 `binding.last_bot_msg_at`(那个字段在 deferred 期间压根没动)。
- **危机 / 破甲分支是 `skipped` 但不是「没回」**:两条分支都不调模型、发固定模板,状态写 `skipped`(`skip_reason=crisis` / `probe`),`bot_text` 仍然是发出的那段文案。所以 `skipped` 的语义是「按规则不回模型」,**不是**「用户什么也没收到」;统计「回了多少条」要数 `sent + skipped`。危机事件写在 `BotCrisisEvent`、试探写在 `BotProbeEvent`,命中词只给运营看,永不回显。
- **`bot_msg_id` 来自发送那一次的响应,多条气泡取最后一条**:`im/tasks.send_text_to_user_now_with_id` 把 imserver `/internal/send` 响应里的 `msg_id` 带回来,`_send_bubbles` 收集后由 `_last_msg_id` 取**最后一条**写进 `BotTurn.bot_msg_id`(用户眼里这段回复的落点是最后那句,`bot_text` 也是合并全文,两者要对齐)。两个容易踩的点:① **缺 id 不是失败** —— imserver 回了 `ok` 但没给 `msg_id` 时轮次照旧 `sent`、`bot_msg_id` 留空,把它当失败会让调用方重发、用户收到两条一样的消息;② **id 只能来自发送那一次**,绝不为了拿 id 再发一次。`send_text_to_user_now -> bool` 的签名保留(薄包装),别在别处另拼一条通道。发送幂等本身仍靠锁 + `user_msg_id` 唯一,不靠这个字段。
- **失败分类靠回读库,不靠解析 40302**:im 侧的 helper 对外永不抛异常、也不透出状态码,所以发送三次都失败时回读一次 `BotBinding`:已结束(`closed`)→ 记 `skip_reason=unbound`、把绑定关掉、不再生成;还活着 → 记 `im`(IM 侧故障)。想靠「捕获 40302」实现这条,得先违反「`im/` 对外永不抛异常」。


## 本地全栈的离线推送回调要 `Host: host.docker.internal`(2026-12-09,W-5.4b 真栈验收发现)

按 `docs/standards/dev-commands.md` §5.2 起本地全栈时,imserver 容器会拿 `IM_PUSH_URL=http://host.docker.internal:8000/internal/push/new-message`
回调宿主机的 Django。**如果宿主侧 `ALLOWED_HOSTS` 里没有 `host.docker.internal`**,这次回调会在 Django 这一层被
`DisallowedHost` 打回 **400**(`DEBUG=1` 时响应体是技术页,约 98KB),imserver 侧只留一行
`push_http_non_2xx status=400` —— 而**在线收发一切正常**,于是很容易被当成「推送功能本来就没做」。

- 判据:`docker logs <imserver 容器> | grep push_http_non_2xx` 有 400,并且 Django 访问日志里那条
  `POST /internal/push/new-message` 也是 400(不是 401:401 是 HMAC 签名/时间戳问题,别混);
- 修法:宿主侧 `ALLOWED_HOSTS` 补 `host.docker.internal`(已写进 dev-commands §5.1 的示例);
- 自查(实测有效):给一个**不在线**的账号发一条消息,应看到 `POST /internal/push/new-message -> 202`。
  命令(本机全栈,`u33` / `u34` 换成库里存在且已配对的 im 账号):

  ```
  cd chatapp && python manage.py shell -c "from im import client; print(client.send_text('u33','u34','离线推送回调自查'))"
  grep 'internal/push/new-message' /tmp/e2e-django.log | tail -3   # 期望 202
  ```

## 关系同步与对账(2026-12-11,S3)

- **关系类 IM 任务同步的是「最终状态」,不是「动作」**。`im/tasks.py` 的 `im_sync_pair` / `im_sync_blacklist`
  在任务体里读库算「现在该不该有」再决定加还是删,所以幂等、乱序安全。**不要再加回 `pair_add` /
  `blacklist_remove` 这类执行预设动作的任务**:队列丢投递、worker 停止消费、旧任务重试时,它们会把过时的
  动作再执行一遍,这正是 S3 修掉的问题。契约见 `docs/superpowers/archive/specs/2026-12-11-s3-relation-sync-reconcile-design.md` §3。
- **投递点必须「关系变了就发」,不能只在 `created` 分支里发**。用户重复拉黑、重复解除配对时库里没有新行,
  但 IM 侧可能已经错掉(上一次投递丢了),这两次请求必须照发信号才能自愈 —— 2026-12-11 之前正是
  「只有新建关系才投」,所以已错状态永远不会被拉回来。信号本身幂等,多发没有副作用。
- **配对真相包含 bot 绑定,别只认 `Match`**(2026-12-12 评审发现的洞):`BotBinding` **有意不建 `Match`**
  (`bot/models.py`:「配对语义不该被 bot 污染」),绑定 / 解绑走 `pair_add_now` / `pair_remove_now` 直接建删
  IM 的 `im_pair`。所以 `_pair_expected` 与 `im_reconcile.py::_pair_truth` 都取「`Match` 有效且无拉黑 **或**
  两人之间存在 `status != closed` 的 `BotBinding`」(`active` / `paused` 算该有,`closed` 才算不该有,
  与 `bot/tasks.py::close_binding` 同口径)。只认 `Match` 的话,夜间对账会把每条 active 绑定的 `im_pair`
  当「多余项」删掉 —— AI 搭子的发送权限消失(imserver 回 40302),bot 账号自己那一侧同样被清空。
  **不要**用「把 bot 账号排除出对账遍历」绕过:bot 账号那一侧的残留也得靠对账发现。
- **解除配对的 IM 双向黑名单真相在 `Match.unmatched_at`,不在 `Block` 表**。`Block` 只记用户主动拉黑;
  「解除配对 = 彻底断开」写的是双向 IM 黑名单,库里对应的是软删的 `Match` 行。`im/tasks.py::_blacklist_expected`
  把两者合起来算,`im_reconcile` 也按同一口径;忘了这一条,对账会把解除配对写下的黑名单当成「IM 侧多余项」
  删掉,那层保险就没了。
- **`im_reconcile` 的规模是「账号数 × 2」次内部调用**。它只能按 DB 账号全集枚举才能发现「IM 有、DB 没有」
  的关系,属于夜间批处理,别挂到请求路径或高峰期手动跑;列举接口失败时封装返回 `None`(不是空集合),
  对账据此跳过该账号 —— 把失败当成「IM 侧为空」会让补缺把所有关系重推一遍。

## 语音异步转码的归属校验(`pending_token`,2026-12-12,S6)

资料语音**一人一行**,受理时直接把 `file` 换成新的暂存路径、状态置 `pending`。异步任务只带行
id,所以一个任务醒来时行上可能已经是**另一次上传** —— 只比「状态仍是 `pending`」会让旧任务把
自己转出来的**旧音频**写成用户的新介绍,还顺手把状态推成 `ready`(用户看到的是「我传了新的,
怎么还是旧的」)。聊天语音每次上传都是新行、本不存在复用,但同样写代次戳以统一口径。

- **代次戳受理时写、发布/失败时清空,比对全部交给条件更新**:`pending_token`(`uuid4().hex`)
  在受理入口写入,worker 只在落结果时把它清空,所以「非空 ⟺ 这一行上还有待转码的上传」。
  `im/tasks.py::_owned_update` 用
  `filter(id=…, pending_token=…, file=…, transcode_status=pending).update(…)` 把「重读 + 比对 + 写」
  压成一条 SQL。**别改回「先 `SELECT` 再 `save()`」**:两次调用之间就是被覆盖的窗口。
  发布与失败两条路都必须走它 —— 失败路径不走,就会把用户刚录的新上传标成 `failed`。
- **校验两个时刻,各管一件事**:读到暂存字节后先 `_lost_ownership()` 判一次,已被接管就直接
  退出(不转码、不写行、不标 `failed`);发布前由条件更新兜底。前一次是省 CPU(注定被丢弃的
  文件别转),后一次才是正确性保证。
- **输家只删自己产出的文件**:条件更新没命中时删掉自己刚写进去的正式文件与暂存文件,
  **不动行上的 `bytes`** —— 配额按行求和,改别人的字节数等于替别人算错配额。
- **`pending_token` 用空串默认,不搞 `null`**:存量行、同步路径、已发布的行都是空串。可空写法
  会让条件更新在 `NULL` 上退化成 `IS NULL`,而升级瞬间还在队列里的旧行(`token=''`)照样得被
  自己的任务发布出去 —— 空串默认让这条老路径零改动地继续工作。

## 准入 PIN 的四条纪律(2026-12-12,报告 S1)

准入凭证从「固定码 `123456` + 名单」换成**每账号独立 6 位 PIN**。这件事最容易做错的不是加密,
而是「谁算真相」和「明文去哪了」:

- **明文只在生成那一刻存在**。`accounts/pins.py::generate_pin` 返回的明文只有两个去处:调用方
  那一次回显(`/ops/allowlist/` 的片段、`allowlist_pins_issue` 的 stdout / `--output` 文件),
  和 `hash_pin` 的入参。库里只有 `make_password` 的哈希,**日志、备注、流水、Celery 参数一律
  不带明文** —— 生成命令连 `logger` 都不写号码。想验证:测试里用 `assertLogs` 抓 records 拼串
  搜明文。(同类坑:`/ops/allowlist/` 的一次性明文只活在那一次响应的模板上下文里,别「顺手」写进
  session 或消息提示,否则刷新后还能看到。)
- **校验只有一个入口**:`accounts/services.py::check_code`。发码入口(视图)只回答「要不要发」,
  它调 `services.challenge_mode`(其实是 `pins.resolve`)拿形态,**别在视图里再写一份
  `pin_hash` 判断** —— 两份判断迟早在一个分支上不一致,而那正好是准入判断。
- **固定码窗口自动关闭,不是靠人记得关**。`pins.fixed_code_window_open()`:`SMS_DEV_MODE=1`
  且名单里还有**启用中且 `pin_hash` 为空**的号码时才算开着;名单表为空(本地 / CI 默认态)按
  「开」处理,否则本地与全量用例会因为「没有待迁移的号」而全体登不进来。**别把这条判定缓存**:
  登录是低频路径,而缓存会让固定码多活一个 TTL。
- **重置即全端失效,复用既有那条路**。`pins.reset_pin` → `device_session.logout_all`(两端版本
  各 +1 + 打下线标记)→ `im.tasks.kick_all_devices`(按端各踢一次、各带该端版本)。**不要新写
  第三套「踢全部」**:`im.tasks.kick_all_devices` 里已经处理好「两端版本通常不相等」这件事,
  自己拼一个 `client_type=None` + 单个 version 会把其中一端写高,被写高的那端下次登录 40101。
  「生成」(首次发凭证)刻意**不**踢会话:那是迁移,不是「凭证可能泄露」。
- **加号之后别忘了生成 PIN**。只加号不发凭证,该号码在窗口内仍能用固定码登录 —— 这是设计上的
  兼容窗口,不是漏洞,但页面必须显眼提醒(橙色「未生成」标签 + 页头窗口状态)。
