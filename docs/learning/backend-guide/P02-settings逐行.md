---
状态: 生效中
复核: 每批读完一批后
---

# P02 · settings.py 逐行（915 行，分 4 次读）

> 上一批：[P01 请求怎么进门](P01-请求怎么进门.md) · 下一批：[P03 请求怎么出门](P03-请求怎么出门.md)
> 预计 3 小时 · **本批是新手最容易崩的一批**：915 行配置没有"剧情"，允许分 4 次读，但不许跳过

---

## §1 本批目标

1. 说出这个项目的**配置从哪里来**（代码默认值 / `.env` / 环境变量三者的优先级）；
2. 说出 `TESTING` 开关怎么判定、它改变了哪些行为；
3. 说出 `REST_FRAMEWORK` 那一段为什么能让"每个视图不写鉴权代码也有鉴权"。

---

## §2 读前必建概念

### 1）settings.py 是一个被 import 的普通 Python 模块

没有魔法：`config/settings.py` 里就是普通赋值语句。**任何一行的右侧都可以是函数调用**（本项目大量使用 `os.getenv(...)`）。读法：从左往右读"这个配置项叫什么 → 它的值从哪来 → 谁在用它"。

### 2）三层来源与优先级

```
代码里的默认值（os.getenv 第二参数）  <  .env 文件（python-dotenv 读入 os.environ）  <  真实环境变量
```
- 第 21 行 `from dotenv import load_dotenv`、第 28 行 `load_dotenv(BASE_DIR / ".env")`：**settings 被导入时**把 `.env` 的内容灌进 `os.environ`。
- 因为 `load_dotenv` 默认**不覆盖**已存在的环境变量，所以"真实环境变量优先"这条成立。
- 第 26 行 `BASE_DIR = Path(__file__).resolve().parent.parent` 指向 `chatapp/`。

### 3）"开发兜底"与"故意不留兜底"是两种不同意图

- 有兜底：`SECRET_KEY`（第 63–64 行 `"dev-insecure-change-me"`）、`DEBUG`（第 67 行默认 `"1"`）——为了本地能直接跑。但第 72–95 行的 `assert_production_secret_key` 会在 `DEBUG=0` 且仍用默认密钥时直接拒绝启动。
- **故意无兜底**：第 183 行 `DB_PASSWORD` 的默认值是空字符串，且注释写明"代码里不留兜底值（避免把它当成'默认可用'的弱口令）"。**读配置时要能分辨这两种**：有兜底是便利，无兜底是安全决策。

### 4）`TESTING` 开关：用命令行判断"是不是在跑测试"

第 166 行：
```python
TESTING = sys.argv[1:2] == ["test"]
```
它被用在**多处**（读的时候用编辑器搜一遍 `TESTING`）：
- 第 188 行 `CONN_MAX_AGE`：非测试 60 秒（持久连接，省掉每请求建连开销），测试 0（保持用例隔离）
- 第 207–213 行：把 Redis 地址换成 `/15`（缓存）与 `/14`（broker）
- 第 362–363 行 `OPS_OTP_REQUIRED` 默认值、第 373 行 `_RELAXED` 限流额度、第 698–699 行 `AUTO_APPROVE`
- 第 670 行：测试/开发时不强制校验 `IM_SELF_*` 是否配齐

**实测证据**：把 `sys.argv` 伪装成 `["manage.py","test"]` 后读 settings，得到 `TESTING=True`、`CACHES.default.LOCATION = redis://127.0.0.1:6379/15`、`CELERY_BROKER_URL = redis://127.0.0.1:6379/14`。

---

## §3 精读清单

### 第一次读：第 1–330 行

| 行区间 | 内容 | 读的时候要抓的点 |
|---|---|---|
| 15–28 | imports、`BASE_DIR`、`load_dotenv` | `.env` 的加载时机（import 时） |
| 31–55 | `_read_app_version()` | 从 `app/pubspec.yaml` 读版本号给 OpenAPI 用（D-5），不手写第二份 |
| 58–69 | `SECRET_KEY` / `DEBUG` / `ALLOWED_HOSTS` | `ALLOWED_HOSTS` 用 `.split(",")` 从字符串变列表；P01 实验里那个 `DisallowedHost` 400 就是它拦的 |
| 72–95 | `assert_production_secret_key` | 生产用开发默认密钥直接起不来；同时是 JWT、验证码 HMAC、session 签名的密钥 |
| 100–129 | `INSTALLED_APPS` | 分三段：Django 内置 6 个 / 第三方 4 个（`rest_framework`、`rest_framework_simplejwt.token_blacklist`、`corsheaders`、`drf_spectacular`）/ **业务 13 个**（accounts users discovery im moderation ops notifications feed feedback appconfig telemetry stats bot）。第 109 行的 `token_blacklist` 是 P05「刷新即轮换 + 旧 refresh 拉黑」的表来源；第 126–128 行写明了 bot 的依赖方向 |
| 131–143 | `MIDDLEWARE` | **顺序即洋葱层序**。第 132 行 `RequestIdMiddleware` 故意放第 1 位（最外层）→ P03 详解；第 133 行 `MetricsMiddleware` 紧跟其后；第 141 行 `ops.middleware.StaffSecurityMiddleware` 在消息中间件之后、XFrame 之前；第 137 行 `CommonMiddleware` 就是 P01 的尾斜杠行为来源 |
| 145–163 | `ROOT_URLCONF` / `TEMPLATES` / `WSGI_APPLICATION` | `APP_DIRS: True`（各 app 的 `templates/` 自动生效）；第 157 行多注册了一个 `ops.context_processors.ops_badges`（P13 用，给运营台页脚塞角标）；第 163 行只启用了 WSGI |
| 166 | `TESTING` | 见 §2 第 4 点 |
| 171–198 | `DATABASES` | 171 行 `utf8mb4`；**172–175 行是性能决策**：本地 MySQL 的 TLS 握手约 250ms，实测每请求 ~280ms 降到 ~22ms，所以 dev 默认 `ssl_disabled=True`，生产置 `DB_SSL_DISABLED=0`；188–189 行持久连接 + 复用前 `SELECT 1` 探活；**193–196 行是环境一致性决策**：显式钉住测试库的字符集/排序规则，否则取 MySQL 8 服务器默认 `utf8mb4_0900_ai_ci`，与 `db_setup.sql` 建的 `utf8mb4_unicode_ci` 不一致，会造成"本地全绿、CI 红" |
| 202–213 | Redis / Celery | 202 行 `REDIS_URL` 默认 `/0`；206 行 `CELERY_BROKER_URL` 默认 `/1`；**203–205 行是本文件最值钱的一条注释**（见 §5 Q1）；207–213 行测试覆盖 |
| 215–233 | `CACHES` | `django_redis` 后端、`KEY_PREFIX="chatapp"`、**`VERSION=2`**、**JSON 序列化器（禁用 pickle）**、连接池 50。注释写明：改 `SERIALIZER` 必须同时提 `VERSION` |
| 235–242 | Celery 五项 | `IGNORE_RESULT`（副作用任务不存结果）、`ACKS_LATE`（执行完才 ack，任务不丢）、`PREFETCH_MULTIPLIER=1`、启动时重试连 broker、`WORKER_SEND_TASK_EVENTS`（celery-exporter 靠事件流统计，改完要重启 worker） |
| 244–279 | 队列分级 | 五个队列：`critical`（封禁/踢人/关系收敛）、`default`、`notify`（配对灰条/评论/举报通知）、`bulk`（资料同步/账号导入/语音转码/对账）、`bot`（`bot.tasks.*` 通配）。`CELERY_TASK_ROUTES` 决定任务进哪个队列；第 279 行 `IM_NOTICE_RATE_PER_SEC` 给 notify 队列限速 |
| 281–311 | `CELERY_BEAT_SCHEDULE` | 四个定时任务：bot 模型探针、关空闲会话、主动消息扫描、关系对账（`im.tasks.reconcile_relations`）。注释写明**服务器上没有常驻 beat**，定时任务走 crontab 的 `manage.py` 命令（P10 回看） |

### 第二次读：第 331–660 行

| 行区间 | 内容 | 读的时候要抓的点 |
|---|---|---|
| 316–329 | `AUTH_PASSWORD_VALIDATORS` | 本项目用短信/PIN 登录，这套主要约束 admin 账号与 `createsuperuser` |
| 334–340 | 语言/时区 | `zh-hans` + `Asia/Shanghai` + `USE_TZ=True`。**这三个一起解释了 `docs/api/conventions.md` §时间格式 里的两种时间渲染**（带 `+08:00` 与 UTC 带 `Z`） |
| 345–350 | 静态文件 / 主键 | `STATIC_ROOT` 是 `collectstatic` 产物目录，生产由 nginx 直出；`DEFAULT_AUTO_FIELD` 是新表的自增主键类型 |
| 352 | `AUTH_USER_MODEL` | **`accounts.User`**——本项目自定义用户模型。这是"必须在首次 migrate 前定好"的配置项 |
| 354–366 | 后台登录与 OTP | 登录失败锁定（`OPS_LOGIN_MAX_ATTEMPTS` / `OPS_LOGIN_LOCK_SECONDS`）；`OPS_OTP_REQUIRED` 生产默认开、DEBUG/测试默认关；`OPS_ALLOWED_IPS` 为空表示不限；`OPS_OTP_TTL` 默认 12 小时 |
| 368–432 | 限流额度 | 每个 `*_RATE` 都是 `os.getenv(名字, 默认)`；`DEBUG` 下放宽（两台模拟器共享 `127.0.0.1`），`TESTING` 下 `_RELAXED = "100000/hour"` 防止跨用例累积触发 429。注意 2026-12 新增的 `QR_INVITE_RATE` / `FRIEND_REQUEST_WRITE_RATE` / `FRIEND_REQUEST_READ_RATE` |
| 434–444 | 二维码好友申请 | `QR_INVITE_TTL=600`、`QR_INVITE_SECRET`（回落 `SECRET_KEY`）、每日申请上限 20、被拒冷却 24h |
| 446–461 | 杂项 | 资料抓取告警线、访客上限、`TRUSTED_PROXY_IPS`（只信回环）、`SMS_ALLOW_STAFF_LOGIN`（运营账号默认禁止走短信登录） |
| 463–524 | `REST_FRAMEWORK` | **本批核心**，逐项读（见下） |
| 526–553 | `SPECTACULAR_SETTINGS` | OpenAPI 导出：`COMPONENT_SPLIT_REQUEST=True`、稳定排序、枚举名覆盖。`python manage.py spectacular` 生成 `docs/api/openapi.yml`（P14） |
| 555–562 | CORS | 只在 `DEBUG` 下允许 `localhost:*` / `127.0.0.1:*`（Flutter Web 调试）；第 562 行把 `X-Request-Id` 暴露给浏览器 |
| 565–593 | 短信常量与准入名单 | `SMS_DEV_MODE`、`SMS_DEV_CODE="123456"`、TTL 300、重发 60、最大尝试 5、锁 900、**重放窗口 60**（P04/P05 逐个用上）。**名单机制已升级**：库表 `accounts.PhoneAllowlist` 为准，`.env` 的 `SMS_PHONE_WHITELIST` 只是兜底种子；`SMS_ALLOWLIST_STRICT` 决定名单为空时是否拒绝（生产 fail-closed） |
| 595–612 | 日志与抓取 | `LOG_FILE`、`REQUEST_SLOW_MS=500`、`LOG_FORMAT`、`METRICS_TOKEN`、`SECURE_REDIRECT_EXEMPT`（`/metrics` 与 `/internal/` 豁免 HTTPS 跳转） |
| 614–645 | `LOGGING` | 第 617 行注册 `RequestIdFilter`；第 619 行 formatter 里的 `%(request_id)s`；第 625–630 行只给 `accounts`/`im`/`chatapp.request` 三个 logger（其余走 root）；第 632–645 行 JSON 模式与 `LOG_FILE` 落盘，**注释警告：手测要配 `--noreload`，否则 autoreload 的两个进程抢写同一文件** |
| 647–660 | `SIMPLE_JWT` 与 Web refresh cookie | access 30 分钟、refresh 30 天、`ROTATE_REFRESH_TOKENS`（刷新即换新）、`BLACKLIST_AFTER_ROTATION`（旧的立即拉黑）。Web 端 refresh 走 HttpOnly Cookie（`REFRESH_COOKIE_NAME`、路径 `/api/v1/auth/`、`REFRESH_REUSE_GRACE=60` 轮换宽限） |

### 第三次读：第 661–915 行

| 行区间 | 内容 | 读的时候要抓的点 |
|---|---|---|
| 662–673 | 自建 IM 配置 | `IM_SELF_URL` / `IM_SELF_WS_URL` / `IM_SELF_HTTP_URL` / `IM_SELF_SECRET` / `IM_SELF_INTERNAL_SECRET` / `IM_SELF_TOKEN_TTL`；**第 670–673 行：生产（非 DEBUG、非 TESTING）缺任何一项直接拒绝启动** |
| 675–688 | 推送 | 三态 `off / log / jpush`，默认 `off`（彻底不发）；`JPUSH_*`、冷却 600s、幂等窗口 3600s、内部事件时间戳偏移 300s |
| 690–693 | 客户端版本 | `MIN_APP_VERSION` / `LATEST_APP_VERSION` / `APP_DOWNLOAD_URL` |
| 695–701 | 照片 | `AUTO_APPROVE`（开发/测试默认自动过审，生产默认先审后发）、最多 6 张、单张 ≤5MB |
| 703–710 | 聊天图片与媒体签名 | `CHAT_IMAGE_MAX_BYTES`、`CHAT_IMAGE_MAX_SIDE`、`IM_MEDIA_SIGN_SECRET`（与 imserver 必须一致）、`IM_MEDIA_SIGN_TTL` |
| 713–741 | 媒体签名密钥断言 | 生产缺 `IM_MEDIA_SIGN_SECRET` 拒绝启动（fail-closed，否则 nginx `auth_request` 变成不签名也放行） |
| 743–750 | 保留期与 IM 只读库 | 聊天图片保留 30 天；`IM_MYSQL_DSN` 是运营指标的只读连接（留空则消息量显示无数据） |
| 752–765 | 语音 | 聊天语音（≤5MB、出 ≤2MB、1–60s、16kHz/32k）、资料语音（≤30s、≤5MB） |
| 767–777 | 语音转码闸 | `TRANSCODE_GATE_TTL=60`、`TRANSCODE_GATE_RETRY_AFTER=5`；同一时刻只放一路，抢不到槽的入队给 Celery |
| 779–786 | 存储配额 | `USER_STORAGE_QUOTA_MB=200`、`MEDIA_DISK_WARN_MB=5000` |
| 788–800 | 候选池 | `CANDIDATE_POOL_SIZE=200`、`CANDIDATE_CACHE_TTL=300`（`<=0` 关闭缓存；写路径靠版本号立即失效） |
| 802–807 | 每日喜欢额度 | `SWIPE_DAILY_LIKE_LIMIT`，默认 0 = 不限 |
| 809–826 | 媒体与登录跳转 | `MEDIA_URL` / `MEDIA_ROOT`；**第 812–821 行 `MEDIA_PRIVATE_ROOT`**：异步转码原始语音的私有根，不在任何 HTTP 映射里；第 824 行 `MEDIA_BASE_URL` 的原因写在注释里：**Celery 任务里没有 `request`，拼不出绝对 URL**；第 826 行 `LOGIN_REDIRECT_URL = "/ops/reports/"`（运营台登录后落到举报列表） |
| 828–846 | HTTPS / 安全头 | `HTTPS_ENABLED=1` 时启用 SSL 跳转、Secure Cookie、HSTS；`SECURE_CONTENT_TYPE_NOSNIFF`、`X_FRAME_OPTIONS="DENY"` 与 HTTPS 无关 |
| 849–915 | 感情 bot | 模型地址与 API key 存库（Fernet 密文），这里只有行为开关与预算：`BOT_ENABLED`、`BOT_SECRET_KEY`、`BOT_LLM_ALLOWED_HOSTS`（出站白名单，生产 fail-closed）、超时 30s、上下文 30 轮/12000 token、Qdrant 记忆、会话切分、探针、主动消息、成本换算 |

### `REST_FRAMEWORK`（463–524 行）逐项

| 键 | 值 | 作用 |
|---|---|---|
| `NUM_PROXIES` | `int(os.getenv("NUM_PROXIES", "1"))` | 只信任最近一层代理（nginx）追加的 XFF 末位，防客户端伪造 IP 绕过限流 |
| `DEFAULT_AUTHENTICATION_CLASSES` | `accounts.authentication.SessionJwtAuthentication` | 全局默认认证方式；**改写了 simplejwt 的认证类**，加了"会话版本 + 端类型"校验（P05） |
| `DEFAULT_PERMISSION_CLASSES` | `IsAuthenticated` + `moderation.permissions.IsNotHeavyBanned` | 全局默认权限：①必须带有效令牌 ②重封禁用户一律 403（P11） |
| `EXCEPTION_HANDLER` | `config.exceptions.api_exception_handler` | 统一错误契约的注入点（P03） |
| `DEFAULT_SCHEMA_CLASS` | `drf_spectacular.openapi.AutoSchema` | OpenAPI 生成（P14） |
| `DEFAULT_PAGINATION_CLASS` | `config.pagination.DefaultLimitOffsetPagination` | 默认 20 / 上限 100（P03、P12） |
| `DEFAULT_THROTTLE_RATES` | 约 40 个 scope | `sms_send`/`sms_verify`/`swipe`/`report`/`post_create`…/`qr_invite`/`friend_request_*`；具体视图用 `throttle_classes` 引用这些名字 |

> **本批最重要的一句话**：正因为 `DEFAULT_PERMISSION_CLASSES` 是全局默认，**新写的接口会自动获得鉴权与封禁约束**；视图里出现的 `@permission_classes([AllowAny])` 才是"破例"的地方（例：`accounts/views.py` 第 73、139 行探针、第 176 行发码、第 234 行校验）。

---

## §4 动手实验

### 实验 1 · 把配置读出来（不猜，直接打印）

```powershell
cd D:\pycharmproject\chat_app\chatapp
$code = @'
import os, django
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()
from django.conf import settings
print("TESTING   =", settings.TESTING)
print("CACHE     =", settings.CACHES["default"]["LOCATION"])
print("BROKER    =", settings.CELERY_BROKER_URL)
print("PERMS     =", settings.REST_FRAMEWORK["DEFAULT_PERMISSION_CLASSES"])
print("JWT_ACCESS=", settings.SIMPLE_JWT["ACCESS_TOKEN_LIFETIME"])
print("AUTH_USER =", settings.AUTH_USER_MODEL)
'@
$code | python -
```
预期（本机实测）：`TESTING=False`、缓存 `.../0`、broker `.../1`、权限类两项、`0:30:00`、`accounts.User`。

### 实验 2 · 让慢请求告警立刻可复现

把第 597 行临时改成 `REQUEST_SLOW_MS = 0`，起服务器请求任意接口 → 服务器日志级别从 `INFO` 变成 `WARNING`（因为 `config/middleware.py` 第 76 行按阈值选级别）。改回 `500`，`git diff` 应为空。

### 实验 3 · 观察 `DEBUG` 关掉后静态文件失效

临时把第 67 行改成 `DEBUG = False`（或 `.env` 里 `DEBUG=0`）：
- `config/urls.py` 第 32–33 行的 `static(...)` 分支不再挂载 → 上传的图片 URL 返回 404；
- 注意：`DEBUG=0` 时若 `SECRET_KEY` 仍是默认值、`IM_SELF_*` / `IM_MEDIA_SIGN_SECRET` 没配齐，Django 会在启动时直接拒绝（见第 90、670、737 行的断言）。本地做这个实验请保留 `.env` 里的真实密钥。
- 未捕获异常不再返回 HTML 调试页，而是 500（DRF 路径走 JSON 契约，P03）。
改回来，并确认 `git diff chatapp/config/settings.py` 干净。

### 实验 4 · 亲手验证 `.env` 与真实环境变量的优先级

```powershell
$env:SMS_DEV_CODE = "999999"   # 只在本终端生效
# 用实验 1 的脚本打印 settings.SMS_DEV_CODE
```
思考：为什么打印出来仍是 `123456`？（因为 `SMS_DEV_CODE` 是**硬编码**在第 567 行，没有走 `os.getenv`。）要验证优先级请改用走 `os.getenv` 的项（如第 597 行 `REQUEST_SLOW_MS`）。

---

## §5 自查题

**Q1. `.env` 里为什么必须用 `BROKER_URL` 而不是 `CELERY_BROKER_URL`？**

**参考答案**：settings 第 203–205 行的注释给了确切原因：Celery 的 `broker_url` 属性实现里 `os.environ["CELERY_BROKER_URL"]` **优先于** Django 设置项。如果 `.env` 里写 `CELERY_BROKER_URL`，它会永久压过第 207–213 行的 `TESTING` 覆盖，导致**测试任务漏进开发 broker（DB1）**——测试就不再隔离。

**Q2. `TESTING` 怎么判定？它改变了哪些行为？**

**参考答案**：第 166 行 `TESTING = sys.argv[1:2] == ["test"]`。影响多处：第 188 行 `CONN_MAX_AGE`（测试关闭持久连接）、第 207–213 行 Redis 地址（缓存 → `/15`、broker → `/14`）、第 362–363 行 OTP 默认关闭、第 373 行限流放宽、第 698–699 行照片自动过审、第 670 行跳过 IM 配置强制校验。用 `TESTING` 搜一遍是读这类"环境分支"的好习惯。

**Q3. 为什么 `DB_PASSWORD` 不给默认值，而 `SECRET_KEY` 给？**

**参考答案**：这是两种不同意图。`SECRET_KEY` 的兜底是为了"本地 clone 下来就能跑"，并且生产用默认值会被第 90 行的断言直接拒绝；数据库口令若给兜底，会诱导把弱口令当成"默认可用"，所以第 183 行明确留空并注释说明。判断一个配置该不该有兜底，看它是"便利"还是"安全边界"。

**Q4. 为什么这个项目能用 `AUTH_USER_MODEL = "accounts.User"`？如果项目已经 migrate 过再改会怎样？**

**参考答案**：自定义用户模型与 Django 内置 auth 的表结构强耦合，必须在**首次 migrate 之前**定好；本项目在 M0 建库时就设定了。已 migrate 后再改需要手工迁移历史、极复杂，属于要避免的操作。

**Q5. 全局 `DEFAULT_PERMISSION_CLASSES` 里两个类各管什么？这带来什么后果？**

**参考答案**：`IsAuthenticated` 管"必须有有效令牌"；`moderation.permissions.IsNotHeavyBanned` 管"重封禁用户全站 403"。后果是**新接口自动继承这两条**，不需要每个视图重复写；只有像短信、探针这类公开接口才用 `@permission_classes([AllowAny])` 显式破例。

**Q6. `USE_TZ=True` + `TIME_ZONE="Asia/Shanghai"` 与接口文档里的两种时间格式有什么关系？**

**参考答案**：数据库统一存 UTC；响应里 DRF 默认按 UTC 带 `Z` 渲染（分页列表的时间字段），而某些字段（如在线状态的 `last_active_at`）在代码里显式转成本地时区渲染成 `+08:00`。二者是同一绝对时刻的两种表示，见 `docs/api/conventions.md` §时间格式。

**Q7. 为什么 `DEBUG=0` 时进程可能直接起不来？**

**参考答案**：因为有几条"生产 fail-closed"断言：第 90–95 行拒绝默认 `SECRET_KEY`、第 670–673 行要求 `IM_SELF_*` 配齐、第 737–741 行要求 `IM_MEDIA_SIGN_SECRET` 非空。它们宁可让进程起不来，也不让安全配置缺失时静默放行。

---

## §6 卡住时查哪里

| 需要 | 去处 |
|---|---|
| 配置项官方语义 | Django `settings` 参考文档（**一次只查一个键**） |
| `.env` 有哪些键 | `chatapp/.env.example`（166 行，逐段读完） |
| 限流额度的对外口径 | [../../api/conventions.md](../../api/conventions.md) §限流总览 |
| 日志相关坑 | [../../pitfalls/backend.md](../../pitfalls/backend.md) |

---

## §7 验收

1. 能说出三层配置来源与优先级；
2. 能默写出 `TESTING` 影响的至少三处；
3. 四个实验做完，`git diff chatapp/config/settings.py` 为空；
4. 笔记 `docs/learning/backend-notes/P02-settings.md`（**建议用"配置项 → 值从哪来 → 谁在用"三列表格**，不许整段照抄），并勾掉总纲 P02。
