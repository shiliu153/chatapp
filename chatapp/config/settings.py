"""Django 项目配置:敏感项一律从 ``chatapp/.env`` 读取,代码内不留真实凭据。

设计要点:
    1. **测试隔离**:``TESTING`` 在模块早期定义,后面多处据此切到独立 Redis DB
       (cache 15 / broker 14)与独立数据库,保证 ``manage.py test`` 绝不写开发数据;
    2. **Celery broker 的环境变量必须叫 ``BROKER_URL``**,不能叫 ``CELERY_BROKER_URL``
       —— 原因见下方 ``CELERY_BROKER_URL`` 处的说明;
    3. **共享状态一律走 Redis**:缓存、验证码、限流计数、Celery broker 都不用 LocMem,
       避免多进程部署后各进程看到不一致的状态。

注意事项:
    ``SMS_DEV_MODE=1`` 时验证码固定为 ``123456`` 且只打日志,上线前必须置 0。
"""

from datetime import timedelta
from pathlib import Path
import os
import re
import sys

from dotenv import load_dotenv

from django.core.exceptions import ImproperlyConfigured

# 项目根目录,即仓库的 chatapp/(settings.py 位于 config/ 下一级)
BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")


def _read_app_version() -> str:
    """读取 App 版本号,作为 OpenAPI 文档的版本(D-5)。

    设计要点:
        ``app/pubspec.yaml`` 是发版版本号的唯一来源(见 AGENTS.md §二)。
        直接读它,OpenAPI 文档就不会再手写一份版本号而漂移;真正的三端一致性校验由
        ``scripts/sync_version.py`` 负责。

    返回参数:
        形如 ``1.0.4`` 的版本号;文件缺失或解析失败时返回 ``0.0.0``(宁可有值,不让生成失败)。

    使用示例:
        ``"VERSION": _read_app_version()``(见本文件 ``SPECTACULAR_SETTINGS``)

    备注信息:
        只读文件、不写回:版本号仍只由 ``app/pubspec.yaml`` 决定;
        正则只取 ``version:`` 后第一段数字,忽略 ``+build`` 后缀。
    """
    pubspec = BASE_DIR.parent / "app" / "pubspec.yaml"
    try:
        text = pubspec.read_text(encoding="utf-8")
    except OSError:
        return "0.0.0"
    match = re.search(r"^version:\s*([0-9][^\s+]*)", text, re.MULTILINE)
    return match.group(1) if match else "0.0.0"


# --- 基础开关(以下默认值仅供本地开发,生产一律用 .env 覆盖) ---

# 生产必须从 .env 注入 SECRET_KEY;此处的默认值仅为让本地起得来。
# 它同时是 JWT(HS256)、验证码 HMAC 与 session 签名的密钥 —— 生产漏配等于全站可伪造,
# 因此下面在 DEBUG=0 时直接拒绝启动(H-2)。
_DEV_SECRET_KEY = "dev-insecure-change-me"
SECRET_KEY = os.getenv("SECRET_KEY", _DEV_SECRET_KEY)

# 生产必须置 DEBUG=0,否则异常页会泄漏源码与配置
DEBUG = os.getenv("DEBUG", "1") == "1"

ALLOWED_HOSTS = os.getenv("ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")


def assert_production_secret_key(secret: str, debug: bool) -> None:
    """生产环境拒绝使用开发默认密钥。

    参数说明:
        secret: 当前生效的 ``SECRET_KEY``。
        debug: 当前 ``DEBUG`` 开关。

    返回参数:
        无返回值;配置安全时静默通过。

    使用示例:
        ``assert_production_secret_key(SECRET_KEY, DEBUG)``(本文件模块级调用)

    备注信息:
        ``DEBUG`` 关闭且仍在使用开发默认密钥时抛 ``ImproperlyConfigured``,
        让进程起不来 —— 该密钥同时用于 JWT、验证码 HMAC 与 session 签名,
        生产漏配等于全站可伪造。
    """
    if not debug and secret == _DEV_SECRET_KEY:
        raise ImproperlyConfigured(
            "生产必须配置 SECRET_KEY(不能沿用开发默认值):JWT/验证码/HMAC 都依赖它")


assert_production_secret_key(SECRET_KEY, DEBUG)


# --- 应用注册 ---

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # 第三方
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "drf_spectacular",   # D-5:OpenAPI 导出
    # 业务 app
    "accounts",
    "users",
    "discovery",
    "im",
    "moderation",
    "ops",
    "notifications",
    "feed",
    "feedback",
    "appconfig",
    "telemetry",
    "stats",
    # 感情 bot(P0):原型、实例、绑定、轮次、用量与模型配置。
    # 依赖方向是 bot → im / users / notifications(IM 副作用仍只走 im/tasks.py 的 helper),
    # 反向 import 一律不允许 —— 否则 im 的测试会连带拉起 bot 的第三方依赖。
    "bot",
]

MIDDLEWARE = [
    "config.middleware.RequestIdMiddleware",
    "config.middleware.MetricsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "ops.middleware.StaffSecurityMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "ops.context_processors.ops_badges",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# 「跑测试」开关:提前定义,DATABASES 等后面几处都要用它区分测试/生产行为
TESTING = sys.argv[1:2] == ["test"]


# --- 数据库 ---

_db_options = {"charset": "utf8mb4"}
if os.getenv("DB_SSL_DISABLED", "1") == "1":
    # 本地 MySQL 的 TLS 握手 ~250ms(2026-09-11 实测:每请求 ~280ms → ~22ms)。
    # dev 默认关;远程库/生产上置 DB_SSL_DISABLED=0。
    _db_options["ssl_disabled"] = True

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": os.getenv("DB_NAME", "chatapp_dev"),
        "USER": os.getenv("DB_USER", "chatapp"),
        # 口令一律来自 .env,代码里不留兜底值(避免把它当成"默认可用"的弱口令)
        "PASSWORD": os.getenv("DB_PASSWORD", ""),
        "HOST": os.getenv("DB_HOST", "127.0.0.1"),
        "PORT": os.getenv("DB_PORT", "3306"),
        "OPTIONS": _db_options,
        # 持久连接:省掉每请求的 MySQL 建连/认证开销;测试期关闭以保持用例隔离
        "CONN_MAX_AGE": 0 if TESTING else 60,
        "CONN_HEALTH_CHECKS": True,   # 复用前 SELECT 1 探活,防 MySQL 重启后的坏连接
        # 显式钉住测试库的字符集/排序规则:否则取 MySQL 服务器默认值
        # (MySQL 8 是 utf8mb4_0900_ai_ci,与 db_setup.sql 建的 utf8mb4_unicode_ci 不一致,
        #  会让"本地全绿、CI 红"这类环境差异变得难以复现)
        "TEST": {
            "CHARSET": "utf8mb4",
            "COLLATION": "utf8mb4_unicode_ci",
        },
    }
}


# --- Redis / 缓存 / Celery(共享状态一律走 Redis,不用 LocMem) ---
REDIS_URL = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
# 注意:环境变量必须叫 BROKER_URL。celery/app/utils.py 的 broker_url 属性会优先读
# os.environ["CELERY_BROKER_URL"],若改用该名字,.env 里的值将永远压过下面的 TESTING
# 覆盖,导致测试任务漏进开发 broker(DB1)。
CELERY_BROKER_URL = os.getenv("BROKER_URL", "redis://127.0.0.1:6379/1")
if TESTING:
    # 测试用独立 DB 序号:清库不误伤开发数据;任务只入队不执行(无 worker)
    # 端口/主机同样允许覆盖:CI 或本机 6379 被占用时,用 TEST_REDIS_HOST/PORT 指到别处
    _test_host = os.getenv("TEST_REDIS_HOST", "127.0.0.1")
    _test_port = os.getenv("TEST_REDIS_PORT", "6379")
    REDIS_URL = f"redis://{_test_host}:{_test_port}/15"
    CELERY_BROKER_URL = f"redis://{_test_host}:{_test_port}/14"

CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": REDIS_URL,
        "KEY_PREFIX": "chatapp",
        # 版本号参与键名(实际键形如 ``chatapp:2:sms:allowlist:snapshot``)。
        # 切 JSON 序列化器时**必须**一起提版本:旧键里存的是 pickle 字节,JSON 解析会抛
        # 异常,不提版本就等着上线后第一批请求 500。提上去旧键自然不可达、到点自己过期。
        "VERSION": 2,
        "OPTIONS": {
            "CONNECTION_POOL_KWARGS": {"max_connections": 50},
            # **不要**换回默认的 pickle 序列化器:生产 Redis 无口令且与业务容器同网,
            # 「能写 Redis」就等于「能在 web/worker 进程里执行任意代码」(R4-A1)。
            # JSON 只认 dict/list/str/int/float/bool/None,往缓存里塞别的类型会直接报错 ——
            # 这正是我们要的:宁可写失败,也不要留下反序列化面。改 SERIALIZER 必须同时提 VERSION。
            "SERIALIZER": "django_redis.serializers.json.JSONSerializer",
        },
    }
}

CELERY_TASK_IGNORE_RESULT = True          # 副作用任务不需要结果
CELERY_TASK_ACKS_LATE = True              # 任务不丢:执行完才 ack
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
# celery-exporter(E-4 ④)靠 Celery 的实时事件流统计「每个任务成功/失败/耗时、worker 是否在」。
# 不开这个开关,导出的是空指标(只有队列长度);开了以后 worker 会额外往 broker 打事件,
# 代价是每个任务多几次 Redis 写入 —— 本项目量级可忽略。**改完必须重启 celery worker**。
CELERY_WORKER_SEND_TASK_EVENTS = True

# --- 队列分级(削峰)---
# 三类任务的延迟容忍度完全不同,挤在一个队列里会让「封禁踢人」排在「配对灰条」后面:
#   critical:封禁/踢下线/聊天权限 —— 必须最快;
#   default :其余 IM 副作用;
#   notify  :配对/评论/举报通知 —— 可以等,是突发流量的主要来源;
#   bulk    :资料同步/账号导入 —— 最不急,可以慢慢跑。
CELERY_TASK_DEFAULT_QUEUE = "default"
CELERY_TASK_ROUTES = {
    "im.tasks.ban_notice": {"queue": "critical"},
    "im.tasks.ban_lifted": {"queue": "critical"},
    "im.tasks.kick_pending": {"queue": "critical"},
    "im.tasks.delete_account": {"queue": "critical"},
    # 关系收敛(配对 / 黑名单):请求路径上的「关系变了」信号,必须最快。
    "im.tasks.im_sync_pair": {"queue": "critical"},
    "im.tasks.im_sync_blacklist": {"queue": "critical"},
    "im.tasks.send_match_notice_one": {"queue": "notify"},
    "im.tasks.post_commented": {"queue": "notify"},
    "im.tasks.post_replied": {"queue": "notify"},
    "im.tasks.report_handled": {"queue": "notify"},
    "im.tasks.sync_profile": {"queue": "bulk"},
    "im.tasks.import_account": {"queue": "bulk"},
    # 关系对账是夜间批处理(每个账号两次内部调用),不急,别和请求路径上的信号抢 critical。
    "im.tasks.reconcile_relations": {"queue": "bulk"},
    # 语音异步转码(M-3):一次 0.2–0.5 秒,但可以等 —— 转码慢一点只是客户端多轮询一次,
    # 不该和封禁踢人抢同一个队列。
    "im.tasks.transcode_chat_voice": {"queue": "bulk"},
    "im.tasks.transcode_profile_voice": {"queue": "bulk"},
    # 感情 bot(P0):一轮对话要等外部模型(秒级),混进 critical 会让「封禁踢人」排队等它。
    # 用通配把 ``bot.tasks.*`` 整族收进来:新增 bot 任务不必回来改这张表,也就不会漏配。
    # 部署侧必须在 worker 启动参数里加 ``-Q bot``(deploy/** 由主人改,见实施计划 §8)。
    "bot.tasks.*": {"queue": "bot"},
    # P1 评测执行器:评测放在专用队列 bot_eval，由独立 worker 以隔离子进程执行，
    # 不与真实对话共进程;初始并发 1(该队列只开一个 worker/并发)。
    "bot.eval_tasks.*": {"queue": "bot_eval"},
}
# notify 队列的消费速率上限(条/秒)。imserver 单机实测天花板 ~215 msg/s,
# 配对高峰(一次活动 500 对)瞬间产生 1000 条灰条,不限速会把 imserver 打满、
# ack p99 从 93ms 涨到秒级。0 = 不限速。
IM_NOTICE_RATE_PER_SEC = int(os.getenv("IM_NOTICE_RATE_PER_SEC", "50"))

# --- 定时任务(Celery beat)---
# 服务器上目前**没有常驻 beat**:定时任务走服务器 crontab 里的 ``manage.py`` 命令
# (见 docs/ops/runbook.md)。所以这张表只有在起了 beat 进程时才生效;没起 beat 时用
# ``manage.py bot_probe_llm`` 挂 cron —— 两者调的是同一个函数,不会出现两套口径。
CELERY_BEAT_SCHEDULE = {
    # 模型健康探针:写 bot:llm:ok:{id},并刷新 bot:online(bot 的在线状态来源)
    "bot-probe-llm": {
        "task": "bot.tasks.probe_llm",
        "schedule": float(os.getenv("BOT_PROBE_INTERVAL", "60")),
    },
    # MCP 服务周期探测 + 工具自动同步:新增/变化的远端工具补进 BotTool,消失的自动停用
    # (没起 beat 时用 ``manage.py bot_probe_mcp`` 挂 cron,两者同一函数)
    "bot-probe-mcp-servers": {
        "task": "bot.tasks.probe_mcp_servers",
        "schedule": float(os.getenv("BOT_MCP_PROBE_INTERVAL", "600")),
    },
    # 关空闲会话并排摘要:用户聊完就走时,会话永远等不到下一次切换
    # (没起 beat 时用 ``manage.py bot_close_idle_sessions`` 挂 cron,两者同一函数)
    "bot-close-idle-sessions": {
        "task": "bot.tasks.close_idle_sessions",
        "schedule": 600.0,
    },
    # P0 恢复扫描:到期 deferred / 租约过期卡死 / 入队失败待处理入站事件。
    "bot-scan-due-turns": {
        "task": "bot.tasks.scan_due_turns",
        "schedule": float(os.getenv("BOT_SCAN_INTERVAL", "30")),
    },
    # 主动消息扫描:每 30 分钟挑一遍「沉默够久」的绑定并逐条排队(设计稿 §5.9);
    # 静默时段整轮跳过,不跨天补发 —— 顺延交给下一次扫描,不排定时器。
    # (没起 beat 时用 ``manage.py bot_proactive_checkin`` 挂 cron,两者同一函数)
    "bot-proactive-checkin": {
        "task": "bot.tasks.proactive_checkin",
        "schedule": 1800.0,
    },
    # P1 评测队列扫描:补投递「已创建但未成功入队」的排队任务，回收心跳失联的运行。
    # 没起 beat 时用 ``manage.py bot_eval_scan`` 挂 cron，两者同一函数。
    "bot-eval-scan-runs": {
        "task": "bot.eval_tasks.scan_eval_runs",
        "schedule": float(os.getenv("BOT_EVAL_SCAN_INTERVAL", "30")),
    },
    # P1-C 运行追踪明细保留 14 天;每小时清一次超过保留期的匿名元数据。
    # 没起 beat 时用 ``manage.py bot_prune_turn_traces`` 挂 cron,两者同一函数。
    "bot-prune-turn-traces": {
        "task": "bot.tasks.prune_turn_traces",
        "schedule": 3600.0,
    },
    # 关系对账(S3):IM 侧的配对 / 黑名单与库双向差集,补缺 + 删多余。每天一次,
    # 差异会打 logger.warning(有差异 = 信号链漏过,需要人看)。
    # (没起 beat 时用 ``manage.py im_reconcile`` 挂 cron,两者调同一个函数)
    "im-reconcile-relations": {
        "task": "im.tasks.reconcile_relations",
        "schedule": 86400.0,
    },
}


# --- 密码校验(Django 内置四条;本项目登录走短信验证码,此处主要约束 admin 账号) ---

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]


# --- 国际化与时区 ---

LANGUAGE_CODE = "zh-hans"

TIME_ZONE = "Asia/Shanghai"

USE_I18N = True

USE_TZ = True


# --- 静态文件 ---

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"   # collectstatic 产物目录;生产由 nginx 直出(.gitignore 已忽略)

# --- 默认主键类型 ---

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_USER_MODEL = "accounts.User"

# 后台登录失败锁定(账号 + IP 双维度);达到上限后锁定 15 分钟
AUTHENTICATION_BACKENDS = ["accounts.backends.ThrottledModelBackend"]
OPS_LOGIN_MAX_ATTEMPTS = int(os.getenv("OPS_LOGIN_MAX_ATTEMPTS", "5"))
OPS_LOGIN_LOCK_SECONDS = int(os.getenv("OPS_LOGIN_LOCK_SECONDS", "900"))

# 运营后台的第二因子与 IP 白名单:
# - OPS_OTP_REQUIRED 生产默认开;DEBUG/测试默认关,避免本地手测被挡
# - OPS_ALLOWED_IPS 为空表示不限制;生产建议填公网出口 IP 或只走 VPN
OPS_OTP_REQUIRED = os.getenv("OPS_OTP_REQUIRED",
                             "0" if (DEBUG or TESTING) else "1") == "1"
OPS_ALLOWED_IPS = os.getenv("OPS_ALLOWED_IPS", "")
# 第二因子的有效期:通过一次后最多复用这么久(默认 12 小时),超时重新要验证码。
OPS_OTP_TTL = int(os.getenv("OPS_OTP_TTL", str(12 * 3600)))

# OPS 端的系统监控(/ops/monitoring/)与运行日志(/ops/run-logs/)读取本机回环上的观测栈:
# - Prometheus 由 4C8G 的监控隧道反向转发到 2C2G 127.0.0.1:13090(见 docs/ops/observability.md §2.5)
# - Loki 同样反向转发到 2C2G 127.0.0.1:13100
# 两者只绑回环,不新增公网端口;测试/调试可用环境变量覆盖。
OPS_MONITORING_PROMETHEUS_URL = os.getenv(
    "OPS_MONITORING_PROMETHEUS_URL", "http://127.0.0.1:13090")
OPS_MONITORING_LOKI_URL = os.getenv(
    "OPS_MONITORING_LOKI_URL", "http://127.0.0.1:13100")
OPS_MONITORING_TIMEOUT = float(os.getenv("OPS_MONITORING_TIMEOUT", "3"))

# --- 限流额度(env 可调;DEBUG 下放宽,免得两台模拟器共享 127.0.0.1 触发 IP 限流) ---
SMS_SEND_IP_RATE = os.getenv("SMS_SEND_IP_RATE", "200/hour" if DEBUG else "20/hour")
SMS_VERIFY_IP_RATE = os.getenv("SMS_VERIFY_IP_RATE", "600/hour" if DEBUG else "60/hour")
# 测试期把「按用户」的读接口额度放宽,避免同一个测试账号跨用例累积触发 429;
# 生产值仍是审计报告要求的严格额度(见各 *_RATE 注释)。
_RELAXED = "100000/hour" if TESTING else None
PRESENCE_RATE = os.getenv("PRESENCE_RATE", _RELAXED or "120/hour")       # 45s 心跳 ≈ 80/h
CANDIDATE_RATE = os.getenv("CANDIDATE_RATE", _RELAXED or "60/hour")      # 候选池随机排序,开销大
USER_SIG_RATE = os.getenv("USER_SIG_RATE", _RELAXED or "30/hour")        # 每次拉签名都可能同步外部 IM
POST_LIKE_RATE = os.getenv("POST_LIKE_RATE", _RELAXED or "120/hour")
BLOCK_RATE = os.getenv("BLOCK_RATE", _RELAXED or "60/hour")
# 解除拉黑与拉黑同额度:同样是关系变更连带 IM 同步,不单独放宽。
UNBLOCK_RATE = os.getenv("UNBLOCK_RATE", _RELAXED or "60/hour")
# 关注/取消关注(批次 I):比点赞更「重」的关系变更,额度取「喜欢我」同档的 120/小时
FOLLOW_RATE = os.getenv("FOLLOW_RATE", _RELAXED or "120/hour")
PHOTO_UPLOAD_RATE = os.getenv("PHOTO_UPLOAD_RATE", _RELAXED or "20/hour")
PUBLIC_PROFILE_RATE = os.getenv("PUBLIC_PROFILE_RATE", _RELAXED or "120/hour")
# 访客列表/人数(M-3):列表要跑三个子查询,人数接口单请求多次聚合
VISITS_RATE = os.getenv("VISITS_RATE", _RELAXED or "120/hour")
VISITS_COUNT_RATE = os.getenv("VISITS_COUNT_RATE", _RELAXED or "240/hour")
PROBE_RATE = os.getenv("PROBE_RATE", _RELAXED or "1200/hour")   # 探针 10s 一次 ≈ 360/h
# 通知列表/未读数(R4-C1):列表每页一次 COUNT + 预取 actor,未读数单请求多次聚合;
# 未读数是铃铛角标接口,调用频率天然比列表高,额度宽一档(480/h)
NOTIFICATIONS_RATE = os.getenv("NOTIFICATIONS_RATE", _RELAXED or "240/hour")
NOTIFICATIONS_UNREAD_RATE = os.getenv("NOTIFICATIONS_UNREAD_RATE", _RELAXED or "480/hour")
# 关注流与回复列表(R4-C1):前者三段 SQL,后者带可见性子查询且展开楼中楼会连发多条
FOLLOWING_READ_RATE = os.getenv("FOLLOWING_READ_RATE", _RELAXED or "240/hour")
COMMENT_REPLIES_RATE = os.getenv("COMMENT_REPLIES_RATE", _RELAXED or "360/hour")
# 广场点赞列表与收藏(批次 U):点赞列表点一次点赞数就请求一次,额度与关注流同档;
# 收藏是私密书签、正常使用会成串点,POST/DELETE 共用一个额度,取点赞的 2.5 倍;
# 我的收藏列表与关注流同为两段式取数,额度也同档。
POST_LIKES_READ_RATE = os.getenv("POST_LIKES_READ_RATE", _RELAXED or "120/hour")
POST_FAVORITE_RATE = os.getenv("POST_FAVORITE_RATE", _RELAXED or "300/hour")
FAVORITES_READ_RATE = os.getenv("FAVORITES_READ_RATE", _RELAXED or "120/hour")
# 我关注的人列表:与点赞列表 / 我的收藏同档(可见总数 COUNT + 当页行 + 头像预取)。
FOLLOWING_USERS_READ_RATE = os.getenv("FOLLOWING_USERS_READ_RATE", _RELAXED or "120/hour")
FEEDBACK_RATE = os.getenv("FEEDBACK_RATE", "50/hour" if DEBUG else "5/hour")
CHAT_IMAGE_RATE = os.getenv("CHAT_IMAGE_RATE", "30/hour")   # 聊天图片上传,按用户计数
CHAT_VOICE_RATE = os.getenv("CHAT_VOICE_RATE", "60/hour")   # 聊天语音上传,按用户计数
# 语音转码状态轮询(第五轮审计 M-3):聊天语音与资料语音两个轮询接口共用一个 scope。
# 一次转码 0.2–0.5 秒,客户端按 ``retry_after``(默认 5 秒)轮询即可,通常 1–2 次就结束;
# 480/h 是「一小时内频繁失败重试也不会被 429 挡住」的档位,与未读数角标同档。
VOICE_STATUS_RATE = os.getenv("VOICE_STATUS_RATE", _RELAXED or "480/hour")
# 资料语音自我介绍(批次 R):一人一条、覆盖式替换,正常使用一小时最多改几次;
# 额度只用来挡住「反复上传大文件」的脚本。
PROFILE_VOICE_RATE = os.getenv("PROFILE_VOICE_RATE", _RELAXED or "10/hour")
# 撤销滑卡(批次 O):30 秒窗口一次一个,正常使用一小时最多几十次;额度只用来挡住
# 「撤销—重滑」脚本,与业务语义无关(见 discovery/quota.py)。
SWIPE_UNDO_RATE = os.getenv("SWIPE_UNDO_RATE", _RELAXED or "120/hour")
# 第五轮审计 M-1:本轮新增的四个入口补上按用户额度(与既有读接口同档)。
# stats:``period=year`` 时七个标量子查询各自扫一整年,单请求最贵,额度取 240/h;
# quota:只读一次 Redis,与未读数角标同档(480/h);
# devices_read:一类端一行、一次库查询,与未读数同档(480/h);
# devices_write:每次写库两处 + 入队一个 Celery 任务,必须比读紧得多(30/h)——
# 正常使用(换设备 / 丢手机下线)一小时远到不了这个量,只有脚本会撞上。
STATS_RATE = os.getenv("STATS_RATE", _RELAXED or "240/hour")
QUOTA_RATE = os.getenv("QUOTA_RATE", _RELAXED or "480/hour")
DEVICES_READ_RATE = os.getenv("DEVICES_READ_RATE", _RELAXED or "480/hour")
DEVICES_WRITE_RATE = os.getenv("DEVICES_WRITE_RATE", _RELAXED or "30/hour")
# 二维码与好友申请(2026-12-14)三个 scope 各自成桶,不互相抢额度:
# qr_invite:打开「我的二维码」页签一次,页面上还要按 TTL 倒计时刷新,60/h 够用;
# friend_request_write:写申请 / 同意 / 拒绝 / 撤回,业务本身另有日额度与冷却兜底,
# 这里只挡脚本,额度与 qr_invite 同档;
# friend_request_read:收件箱与扫码解析,属「列表 + 角标」类读接口,与未读数同档 480/h。
QR_INVITE_RATE = os.getenv("QR_INVITE_RATE", _RELAXED or "60/hour")
FRIEND_REQUEST_WRITE_RATE = os.getenv("FRIEND_REQUEST_WRITE_RATE", _RELAXED or "60/hour")
FRIEND_REQUEST_READ_RATE = os.getenv("FRIEND_REQUEST_READ_RATE", _RELAXED or "480/hour")
# 语音通话 TURN 临时凭证:一次通话两端各取一次,正常使用一小时远到不了 60 次;
# 额度只用来挡住脚本批量刷凭证(响应路径只做本地 HMAC,不调用第三方)。
TURN_CREDENTIAL_RATE = os.getenv("TURN_CREDENTIAL_RATE", _RELAXED or "60/hour")

# --- 二维码好友邀请 + 好友申请(2026-12-14)---
# TTL 默认 10 分钟:二维码会被截图外泄,短 TTL 把窗口压到可接受范围,
# 而刷新对用户是零成本的(打开页面就换一张)。
QR_INVITE_TTL = int(os.getenv("QR_INVITE_TTL", "600"))
# 密钥优先用独立 env;未配置时回落 SECRET_KEY(轮换 SECRET_KEY 会让在途二维码失效,可接受)。
# 不新增「缺失即拒绝启动」的硬检查:二维码是非核心路径,不值得为它多一个部署事故面。
QR_INVITE_SECRET = os.getenv("QR_INVITE_SECRET", "")
# 防骚扰的两道闸:每日可发申请数、被拒后的冷却窗口(小时)。
# 两者都只拦「当日总量」与「同一对」,不影响正常加人;超限分别回 429/42905 与 429/42906。
FRIEND_REQUEST_DAILY_LIMIT = int(os.getenv("FRIEND_REQUEST_DAILY_LIMIT", "20"))
FRIEND_REQUEST_COOLDOWN_HOURS = int(os.getenv("FRIEND_REQUEST_COOLDOWN_HOURS", "24"))

# --- 语音通话 TURN 临时凭证(批次 2)---
# TURN 中继地址(逗号分隔,如 stun:turn.example.com:3478,turn:turn.example.com:3478?transport=udp)
# 与 coturn 的 use-auth-secret 共享密钥一起只从服务端 .env 注入;密钥必须是至少 32 字节的
# 随机值,不进客户端包、不进仓库、不打印到日志。任一为空时凭证接口回 503 + 50303,
# 不降级到点对点直连(响应路径不做任何第三方网络调用)。
TURN_URLS = os.getenv("TURN_URLS", "")
TURN_SHARED_SECRET = os.getenv("TURN_SHARED_SECRET", "")
# 临时凭证有效期(秒),默认 2 小时;客户端按 ttl 提前刷新。
TURN_CREDENTIAL_TTL_SECONDS = int(os.getenv("TURN_CREDENTIAL_TTL_SECONDS", "7200"))

# 资料抓取监控(M2):同一账号一小时内浏览「多少个不同的人」超过该值就记 WARNING。
# 限流只能压慢抓取,这个计数是发现「正在被批量爬」的早期信号;只告警不拦截。
PROFILE_SCRAPE_ALERT_PER_HOUR = int(os.getenv("PROFILE_SCRAPE_ALERT_PER_HOUR", "60"))

# 访客记录(M-2):每个被访问者最多保留最近 N 条;<=0 关闭淘汰。
# 访客列表本身只展示「资料完善 + 有过审照片」的访问者,这里再兜一层表膨胀上限。
PROFILE_VISIT_MAX_PER_OWNER = int(os.getenv("PROFILE_VISIT_MAX_PER_OWNER", "500"))

# 可信代理:只有直连对端命中这份名单时,才采信 X-Real-IP / X-Forwarded-For。
# 默认只信回环 —— 生产 Django 只监听 127.0.0.1,由本机 nginx 反代(M-3)。
TRUSTED_PROXY_IPS = os.getenv("TRUSTED_PROXY_IPS", "127.0.0.1,::1")

# C-1:运营账号(staff/superuser)默认不允许走短信登录 —— 固定验证码 + 可猜的
# 管理员手机号等于把最高权限的 API 身份交出去。封闭测试确需用运营账号登 App 时,
# 显式设 SMS_ALLOW_STAFF_LOGIN=1;生产必须保持 0。
SMS_ALLOW_STAFF_LOGIN = os.getenv("SMS_ALLOW_STAFF_LOGIN", "0") == "1"

REST_FRAMEWORK = {
    # 只信任最近一层代理(nginx)追加的 XFF 末位。不设置时 DRF 会把整条
    # X-Forwarded-For 当 ident,客户端随便换一个值就能绕过 IP 限流。
    "NUM_PROXIES": int(os.getenv("NUM_PROXIES", "1")),
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "accounts.authentication.SessionJwtAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
        "moderation.permissions.IsNotHeavyBanned",
    ),
    "EXCEPTION_HANDLER": "config.exceptions.api_exception_handler",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_PAGINATION_CLASS": "config.pagination.DefaultLimitOffsetPagination",
    "DEFAULT_THROTTLE_RATES": {
        "sms_send": SMS_SEND_IP_RATE,
        "sms_verify": SMS_VERIFY_IP_RATE,
        "swipe": "300/hour",
        "swipe_undo": SWIPE_UNDO_RATE,
        "report": "20/day",
        "post_create": "20/day",
        "post_comment": "60/day",
        "post_report": "20/day",
        "presence": PRESENCE_RATE,
        "candidates": CANDIDATE_RATE,
        "user_sig": USER_SIG_RATE,
        "post_like": POST_LIKE_RATE,
        "blocks": BLOCK_RATE,
        "unblock": UNBLOCK_RATE,
        "follow": FOLLOW_RATE,
        "upload_photo": PHOTO_UPLOAD_RATE,
        "public_profile": PUBLIC_PROFILE_RATE,
        "visits": VISITS_RATE,
        "visits_count": VISITS_COUNT_RATE,
        "notifications": NOTIFICATIONS_RATE,
        "notifications_unread": NOTIFICATIONS_UNREAD_RATE,
        "following_read": FOLLOWING_READ_RATE,
        "comment_replies": COMMENT_REPLIES_RATE,
        "post_likes_read": POST_LIKES_READ_RATE,
        "post_favorite": POST_FAVORITE_RATE,
        "favorites_read": FAVORITES_READ_RATE,
        "following_users_read": FOLLOWING_USERS_READ_RATE,
        "stats": STATS_RATE,
        "quota": QUOTA_RATE,
        "devices_read": DEVICES_READ_RATE,
        "devices_write": DEVICES_WRITE_RATE,
        "probe": PROBE_RATE,
        # 昵称预检是输入框逐字触发的接口:一次打字 20 个字符、debounce 400ms,
        # 正常用户 60/min 够够的;脚本刷接口会被这条挡住。
        "nickname_check": os.getenv("NICKNAME_CHECK_RATE", "60/min"),
        "logout": os.getenv("LOGOUT_RATE", "60/hour"),
        "feedback": FEEDBACK_RATE,
        "chat_image": CHAT_IMAGE_RATE,
        "chat_voice": CHAT_VOICE_RATE,
        "profile_voice": PROFILE_VOICE_RATE,
        "voice_status": VOICE_STATUS_RATE,
        "turn_credentials": TURN_CREDENTIAL_RATE,
        # 二维码签发与好友申请读写(2026-12-14):三个 scope 的额度理由见上方 *_RATE 注释。
        "qr_invite": QR_INVITE_RATE,
        "friend_request_write": FRIEND_REQUEST_WRITE_RATE,
        "friend_request_read": FRIEND_REQUEST_READ_RATE,
        "client_error": os.getenv("CLIENT_ERROR_RATE", "120/hour"),
    },
}

# --- OpenAPI schema(D-5)---
# 机器可读契约:``python manage.py spectacular`` 生成 ``docs/api/openapi.yml``。
# 人读文档仍是 ``docs/api/*.md``(两者并存,见 docs/api/README.md)。
SPECTACULAR_SETTINGS = {
    "TITLE": "chat_app API",
    "DESCRIPTION": (
        "交友 App 后端接口(/api/v1)。\n\n"
        "本文件由 `python manage.py spectacular` 从代码生成,请勿手改;"
        "人读文档见仓库 docs/api/。"
    ),
    "VERSION": _read_app_version(),
    # /api/v1 下只放业务接口:schema 不注册成视图,生成物走 CLI 落盘。
    "SERVE_INCLUDE_SCHEMA": False,
    # 只导出 /api/v1;/ops 后台与 /metrics 不属于对外契约(门禁口径同 ApiDocsCoverageTests)。
    "SCHEMA_PATH_PREFIX": r"^/api/v1",
    # 请求体与响应体拆成两个组件:请求只含可写字段、响应含只读字段,
    # 「字段级门禁」才能与 docs/api 的「请求参数 / 响应参数」两张表逐字段对齐。
    "COMPONENT_SPLIT_REQUEST": True,
    # 稳定排序:CI 用 git diff 比对生成物,顺序抖动会变成误报。
    "SORT_OPERATIONS": True,
    # 枚举名覆盖:``type`` / ``gender`` 这类字段在多个组件里出现,不指定名字时库会
    # 生成 ``TypeD40Enum`` 这种带哈希后缀的组件名,客户端类型生成也跟着变丑。
    "ENUM_NAME_OVERRIDES": {
        "ReportTypeEnum": "moderation.models.ReportType",
        "FeedbackTypeEnum": "feedback.models.FeedbackType",
        "GenderEnum": "users.models.Gender",
    },
}

# localhost 只给本地调试用;生产 Web 与 API 同源,不需要 CORS。
CORS_ALLOWED_ORIGIN_REGEXES = []
if DEBUG:
    CORS_ALLOWED_ORIGIN_REGEXES = [
        r"^http://localhost:\d+$",   # Flutter Web / 调试用
        r"^http://127\.0\.0\.1:\d+$",
    ]
CORS_EXPOSE_HEADERS = ["X-Request-Id"]   # 浏览器端能读到追踪头


# --- 短信验证码(开发期控制台后端;上线接短信商时加 notifications/backends.py 实现) ---
SMS_DEV_MODE = os.getenv("SMS_DEV_MODE", "1") == "1"   # 1=开发模式,验证码固定且只打日志
SMS_DEV_CODE = "123456"
SMS_CODE_TTL = 300          # 验证码有效期(秒)
SMS_RESEND_INTERVAL = 60    # 同一号码重发间隔(秒)
SMS_MAX_ATTEMPTS = 5        # 连续错误次数上限
SMS_LOCK_TTL = 900          # 触发上限后锁定时长(秒)
SMS_REPLAY_TTL = 60         # 校验成功后的幂等重放窗口(秒):响应丢失时同码可再换令牌
# B-1 / B-1c:封闭测试期把注册面关死 —— 只有准入名单内的号码能收发验证码。
# 名单本体已落到数据库(`accounts.PhoneAllowlist`,运营后台 `/ops/allowlist/` 维护,
# 加号/停用**立刻生效、不用重启 web**);这里的 .env 值降级为「兜底种子」:
# 库里还没有这条记录时仍按它放行(冷启动、首次导入前的过渡),但库里显式停用的
# 号码优先被拒。逗号分隔的 11 位手机号;库与种子都留空时的行为由下面的
# SMS_ALLOWLIST_STRICT 决定(开发/测试放行,生产拒绝)。
# 理由:固定验证码 + 任意手机号 = 谁都能接管别人账号;名单把可登录的号码从
# 「全空间」缩到「我们自己人」。**本项目确定不接短信商(2026-11-03),名单是长期机制**,
# 不是过渡方案 —— 日常运维见 docs/ops/runbook.md 与 backlog B-1c。
SMS_PHONE_WHITELIST = frozenset(
    p.strip() for p in os.getenv("SMS_PHONE_WHITELIST", "").split(",") if p.strip()
)
# 名单快照缓存 TTL(秒):写路径(/ops/ 加号、停用、种子导入)会显式清缓存立刻生效,
# 这个 TTL 只决定「绕过 /ops/ 直接改库」时最多多久被发现。
SMS_ALLOWLIST_CACHE_TTL = int(os.getenv("SMS_ALLOWLIST_CACHE_TTL", "60"))
# 名单为空(库与种子都空)时是放行还是拒绝 —— 准入闸门必须 fail-closed(R4 M-1)。
# "" = 按 DEBUG 自动:开发/测试放行、生产拒绝;"1"/"0" 显式覆盖。
# 生产留空即严格:库与种子都空 = 谁都登不进来(403 + 40301),而不是「谁都能登进来」。
# 上线前必须先跑 `manage.py allowlist_seed_import` 或设好 SMS_PHONE_WHITELIST;漏配还有
# accounts.E001 在部署期把 `manage.py check` 变红(见 accounts/checks.py)。
SMS_ALLOWLIST_STRICT = os.getenv("SMS_ALLOWLIST_STRICT", "")

# --- 日志:开发期要能在终端看到验证码;每行带 request_id ---
LOG_FILE = os.getenv("LOG_FILE", "")          # 置为文件路径则额外落盘(手测配 --noreload)
REQUEST_SLOW_MS = int(os.getenv("REQUEST_SLOW_MS", "500"))
# 生产置 json:单行 JSON,Loki/ES 才能按 request_id/user_id/route 检索;
# 开发保持 text(终端可读)。字段白名单见 config/logging.py。
LOG_FORMAT = os.getenv("LOG_FORMAT", "text")

# --- Prometheus 抓取令牌:/metrics 的访问控制 ---
# 生产必须设置:nginx 反代后 REMOTE_ADDR 恒为 127.0.0.1,回环判断挡不住公网。
# 未设置时 /metrics 只对回环直连开放,其余一律 404(不暴露端点存在)。
METRICS_TOKEN = os.getenv("METRICS_TOKEN", "")

# /metrics 豁免 HTTPS 强制跳转:Prometheus 在回环上直接抓 http://127.0.0.1:8000,
# 不豁免会被 301 到 https,跟随重定向后对 8000 做 TLS 握手而失败
# (2026-11-03 上线时实际踩到)。
# /internal 同理:imserver 也是回环直连 http 发内部事件(C-1 离线推送),
# 被 301 的话事件会静默丢掉(客户端不跟随重定向,只看到 301)。
SECURE_REDIRECT_EXEMPT = [r"^metrics$", r"^internal/"]

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"request_id": {"()": "config.request_id.RequestIdFilter"}},
    "formatters": {
        "console": {"format": "%(levelname)s %(asctime)s [%(request_id)s] %(name)s %(message)s"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler",
                    "filters": ["request_id"], "formatter": "console"},
    },
    "loggers": {
        "accounts": {"handlers": ["console"], "level": "INFO"},
        "im": {"handlers": ["console"], "level": "INFO"},
        "chatapp.request": {"handlers": ["console"], "level": "INFO",
                            "filters": ["request_id"]},
    },
}
if LOG_FORMAT == "json":
    LOGGING["formatters"]["console"] = {"()": "config.logging.JsonFormatter"}
if LOG_FILE:
    # 注意:此时手测必须用 runserver --noreload —— autoreload 的两个进程会抢写同一文件
    LOGGING["handlers"]["file"] = {
        "class": "logging.handlers.RotatingFileHandler",
        "filename": LOG_FILE,
        "maxBytes": 5 * 1024 * 1024,
        "backupCount": 3,
        "encoding": "utf-8",
        "filters": ["request_id"],
        "formatter": "console",
    }
    LOGGING["root"] = {"handlers": ["console", "file"], "level": "INFO"}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=30),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=30),
    "ROTATE_REFRESH_TOKENS": True,     # 每次刷新都换新 refresh
    "BLACKLIST_AFTER_ROTATION": True,  # 旧的立即拉黑
}

# --- Web 端的 refresh token 走 HttpOnly Cookie(见 docs/superpowers/archive/specs/2026-10-28-token-hardening-design.md) ---
# 只对带 ``X-Client: web`` 头的请求下发;App 仍走响应体,协议不变。
REFRESH_COOKIE_NAME = os.getenv("REFRESH_COOKIE_NAME", "chatapp_rt")
REFRESH_COOKIE_PATH = "/api/v1/auth/"     # 只在 refresh/logout 两个请求上携带
# 轮换宽限:多标签页同时刷新时,后到者用旧 token 仍能拿到同一对新令牌。
# 超过宽限的复用视为泄露重放,直接 401。默认 60 秒足够覆盖并发刷新。
REFRESH_REUSE_GRACE = int(os.getenv("REFRESH_REUSE_GRACE", "60"))

# --- 自建 IM(唯一后端;腾讯云 IM 分支已于 2026-11-08 删除,backlog D-4) ---
IM_SELF_URL = os.getenv("IM_SELF_URL", "http://127.0.0.1:9101")
IM_SELF_WS_URL = os.getenv("IM_SELF_WS_URL", "")
IM_SELF_HTTP_URL = os.getenv("IM_SELF_HTTP_URL", "")
IM_SELF_SECRET = os.getenv("IM_SELF_SECRET", "")
IM_SELF_INTERNAL_SECRET = os.getenv("IM_SELF_INTERNAL_SECRET", "")
IM_SELF_TOKEN_TTL = int(os.getenv("IM_SELF_TOKEN_TTL", "86400"))

if not (TESTING or DEBUG) and not (IM_SELF_SECRET and IM_SELF_INTERNAL_SECRET
                                   and IM_SELF_WS_URL and IM_SELF_HTTP_URL):
    raise ImproperlyConfigured("自建 IM 需要完整的 IM_SELF_* 配置"
                              "(SECRET / INTERNAL_SECRET / WS_URL / HTTP_URL)")

# --- 推送(C-1)---
# 三态:off / log / jpush。默认 off —— 「看着像推开着、其实只落日志」这种状态不允许
# 出现,所以 off 就是彻底不发;要发就得把 key 配齐(见 notifications/push.py)。
PUSH_PROVIDER = os.getenv("PUSH_PROVIDER", "off")
JPUSH_APP_KEY = os.getenv("JPUSH_APP_KEY", "")
JPUSH_MASTER_SECRET = os.getenv("JPUSH_MASTER_SECRET", "")
# iOS 走 APNs 生产环境;用开发证书联调时置 0
JPUSH_APNS_PRODUCTION = os.getenv("JPUSH_APNS_PRODUCTION", "1") not in ("0", "false", "False")
# 「新的喜欢」推送冷却(秒):同一个人短时间内被连赞只该响一次
PUSH_LIKE_COOLDOWN_SECONDS = int(os.getenv("PUSH_LIKE_COOLDOWN_SECONDS", "600"))
# 同一条消息的推送幂等窗口(秒):imserver 重试/重投都靠它去重
PUSH_DEDUP_TTL = int(os.getenv("PUSH_DEDUP_TTL", "3600"))
# imserver → Django 内部事件允许的时间戳偏移(秒),超了按重放拒绝
PUSH_INTERNAL_MAX_SKEW = int(os.getenv("PUSH_INTERNAL_MAX_SKEW", "300"))

# --- 客户端最小版本(全量切换前必须能挡住旧版本)---
MIN_APP_VERSION = os.getenv("MIN_APP_VERSION", "1.0.0")
LATEST_APP_VERSION = os.getenv("LATEST_APP_VERSION", "1.0.0")
APP_DOWNLOAD_URL = os.getenv("APP_DOWNLOAD_URL", "")

# --- 照片 ---
# 生产默认「先审后发」:新照片进入 pending,由 /ops/photos/ 审核队列处理;
# 本地 DEBUG 与测试默认自动过审,免得每次手测都要点审核(H5)。
AUTO_APPROVE = os.getenv("AUTO_APPROVE",
                         "1" if (DEBUG or TESTING) else "0") == "1"
PHOTO_MAX_COUNT = 6
PHOTO_MAX_BYTES = 5 * 1024 * 1024

# --- 聊天图片(图片二期)---
CHAT_IMAGE_MAX_BYTES = 5 * 1024 * 1024
CHAT_IMAGE_MAX_SIDE = 4096
CHAT_IMAGE_THUMB_SIDE = 240

# --- 聊天图片签名 URL(与 imserver 的 IM_MEDIA_SIGN_* 必须一致)---
IM_MEDIA_SIGN_SECRET = os.getenv("IM_MEDIA_SIGN_SECRET", "")
IM_MEDIA_SIGN_TTL = int(os.getenv("IM_MEDIA_SIGN_TTL", "3600"))


def assert_production_media_sign_secret(secret: str, debug: bool) -> None:
    """生产环境必须配置聊天媒体签名密钥(M6)。

    漏配密钥时 nginx 的 ``auth_request`` 子请求会变成「不签名也放行」,等于私聊媒体公开,
    所以宁可起不来,也不要静默 fail-open。判据与 ``im/media_sign.py::verify`` 一致 ——
    验签侧在密钥为空时**只放行 ``DEBUG``**,因此「漏配」与「生产开着 ``DEBUG``」是同一个
    后果;此处只挡前者,后者由部署核对单的 ``DEBUG=0`` 保证(见 ``docs/ops/runbook.md``)。

    参数说明:
        secret: 当前生效的 ``IM_MEDIA_SIGN_SECRET``。
        debug: 当前 ``DEBUG`` 开关。

    返回参数:
        无返回值;配置安全时静默通过。

    使用示例:
        ``assert_production_media_sign_secret(IM_MEDIA_SIGN_SECRET, DEBUG)``
        (本文件模块级调用)

    备注信息:
        ``DEBUG`` 关闭且密钥为空时抛 ``ImproperlyConfigured``,进程直接起不来:
        漏配密钥时 nginx 的 ``auth_request`` 子请求会变成「不签名也放行」。
        「生产开着 ``DEBUG``」这一半由部署核对单保证,不在本函数判定。
    """
    if not debug and not secret:
        raise ImproperlyConfigured("生产必须配置 IM_MEDIA_SIGN_SECRET(聊天媒体签名)")


assert_production_media_sign_secret(IM_MEDIA_SIGN_SECRET, DEBUG)

# 聊天图片保留期(天);0 表示只清孤儿文件与删除残留
CHAT_IMAGE_RETENTION_DAYS = int(os.getenv("CHAT_IMAGE_RETENTION_DAYS", "30"))

# --- 运营指标的 IM 库只读连接(批次 V-1)---
# 形如 ``mysql://user:pass@host:port/chatapp_im``,与 imserver 的 IM_MYSQL_DSN 同值;
# 该账号**只需要** chatapp_im 的 SELECT 权限。留空 = 每日快照里的消息量显示「无数据」
# (命令仍退出 0),不会挡住 DAU 等其余指标。
IM_MYSQL_DSN = os.getenv("IM_MYSQL_DSN", "")

# --- 聊天语音(ffmpeg 统一转 m4a/AAC)---
CHAT_VOICE_MAX_BYTES = 5 * 1024 * 1024
CHAT_VOICE_MAX_OUT_BYTES = 2 * 1024 * 1024
CHAT_VOICE_MIN_MS = 1000
CHAT_VOICE_MAX_MS = 60000
CHAT_VOICE_DURATION_TOLERANCE_MS = 2000
CHAT_VOICE_SAMPLE_RATE = 16000
CHAT_VOICE_BITRATE = "32k"
CHAT_VOICE_RETENTION_DAYS = int(os.getenv("CHAT_VOICE_RETENTION_DAYS", "30"))

# --- 资料语音自我介绍(批次 R,复用聊天语音的转码链路)---
# 时长上限比聊天语音更严(30 秒):这是「一段自我介绍」而不是一条消息,超限直接 400。
PROFILE_VOICE_MAX_MS = 30000
PROFILE_VOICE_MAX_BYTES = 5 * 1024 * 1024

# --- 语音转码全局并发闸(第五轮审计 M-3,实现见 config/transcode_gate.py)---
# 转码是重 CPU 的子进程(ffprobe + ffmpeg),同一时刻只放一路:抢到槽的请求线程直接转码,
# 抢不到的不再排队等线程,而是落临时区入队交给 Celery worker(见 im/tasks.py)——
# 所以槽现在保护的是「worker 并发」,不是 gunicorn 线程。槽仍然全局一个,聊天语音与
# 资料语音共享。
# 槽 TTL 必须远大于 im/voice.py 的 15 秒子进程上限:它同时是「进程崩溃后的自愈时间」,
# 配小了正常转码还没结束槽就过期,并发上限等于失效。
TRANSCODE_GATE_TTL = int(os.getenv("TRANSCODE_GATE_TTL", "60"))
# 异步路径 202 响应体里的 ``retry_after``(秒):客户端按它轮询转码状态。一次转码通常
# 0.2–0.5 秒,5 秒足够覆盖抖动;抢不到槽时任务也按它退避重试。
TRANSCODE_GATE_RETRY_AFTER = int(os.getenv("TRANSCODE_GATE_RETRY_AFTER", "5"))

# --- 存储配额与磁盘告警(M7)---
# 单账号媒体总量上限(资料图 + 广场图 + 聊天图 + 聊天语音 + 资料语音)。按审计估算,
# 聊天图 30 次/小时 × 5MB 单日可达 3.6GB,200MB 把单个小号的天花板压住;
# 置 0 表示关闭配额(本地手测可关)。
USER_STORAGE_QUOTA_MB = int(os.getenv("USER_STORAGE_QUOTA_MB", "200"))
USER_STORAGE_QUOTA_BYTES = USER_STORAGE_QUOTA_MB * 1024 * 1024
# ``media_disk_report`` 的告警线:媒体目录总占用超过它就算磁盘吃紧
MEDIA_DISK_WARN_MB = int(os.getenv("MEDIA_DISK_WARN_MB", "5000"))

# --- 候选池(M7)---
# 候选接口按 ``Profile.shuffle_key`` 索引取一个池子,再在内存里抽样;
# 池子越大越不容易重复,取 200 对数百人的规模足够。
CANDIDATE_POOL_SIZE = int(os.getenv("CANDIDATE_POOL_SIZE", "200"))
# 候选池缓存 TTL(秒)。写路径会升版本让旧键立即失效,TTL 只决定「无人操作时
# 多久重新查一次库」——所以它只是兜底,拉长不影响正确性(见 config/cache_utils.py)。
# 2026-11-04 实测(D-2):冷池查询在 2 万资料时 **114.6ms**(全表扫 + 4 个反连接 + 排序),
# 热池 0.95ms;30s 时每个活跃用户每 30 秒就吃一次 115ms。拉到 300s 后冷查询频率降 10 倍,
# 而「划走一个人/配对/拉黑」仍然靠版本号立刻失效,不需要靠 TTL。
# **``<= 0`` 表示显式关闭缓存**(直接查库,不读也不写):E-7 的「开/关缓存」对比实验要用它,
# 线上怀疑缓存有问题时也是同一套熔断手段。注意别指望「设 0 就等于 1 秒」——
# ``ttl_with_jitter`` 只兜住非零小值,0 会被 services 判成关闭(2026-11-05)。
CANDIDATE_CACHE_TTL = int(os.getenv("CANDIDATE_CACHE_TTL", "300"))

# --- 每日喜欢额度(批次 O)---
# 一个账号在一个自然日(``Asia/Shanghai``)里最多能「喜欢」多少人;``0``(默认)= 不限。
# 默认不配就等于没有这个功能:计数、查询、拦截全部短路,行为与加额度前完全一致。
# 计数键 ``swipe_like:{user_id}:{yyyymmdd}`` 落在 Redis,过期时间对齐到次日 00:00,
# 不需要定时任务清理(实现见 discovery/quota.py)。
SWIPE_DAILY_LIKE_LIMIT = int(os.getenv("SWIPE_DAILY_LIKE_LIMIT", "0"))

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

# --- 语音暂存区的私有存储根(S5,2026-12-10 审查)---
# 异步转码的原始语音在 ``pending`` 期间落在这里,**不**在 ``MEDIA_ROOT`` 之下:生产 nginx 对
# ``/media/`` 只对 ``/media/chat/`` 与 ``/media/voices/`` 验签,其余走通用静态映射,知道路径
# 就能在清理前直接读到未发表语音。私有根默认与 ``MEDIA_ROOT`` 平级(``BASE_DIR/media-private``),
# 不在任何 HTTP 映射里;部署时可用 ``.env`` 的 ``MEDIA_PRIVATE_ROOT`` 指到 ``MEDIA_ROOT``
# 树之外(例如 ``/www/wwwroot/chatapp/media-private``),并确认它没被 nginx 的 ``alias`` 覆盖。
# 承接方是 ``im/transcode_queue.py`` 里的独立 ``FileSystemStorage``,不是 ``default_storage``。
MEDIA_PRIVATE_ROOT = Path(
    os.getenv("MEDIA_PRIVATE_ROOT") or (MEDIA_ROOT / ".." / "media-private")
).resolve()

# IM 头像同步用:任务里没有 request,拿不到绝对 URL,配域名前缀(生产改成正式域名/CDN)
MEDIA_BASE_URL = os.getenv("MEDIA_BASE_URL", "http://127.0.0.1:8000")

LOGIN_REDIRECT_URL = "/ops/reports/"

# --- HTTPS / 安全头(域名与证书到位后置 HTTPS_ENABLED=1)---
# 说明:nginx 必须先配好 443 与 ``proxy_set_header X-Forwarded-Proto $scheme``;
# 打开后 80 端口的 Django 请求会被 301 到 https,后台 Cookie 也只走 Secure。
HTTPS_ENABLED = os.getenv("HTTPS_ENABLED", "0") == "1"
if HTTPS_ENABLED:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = int(os.getenv("SECURE_HSTS_SECONDS", "3600"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = os.getenv("SECURE_HSTS_PRELOAD", "0") == "1"
    CSRF_TRUSTED_ORIGINS = [item.strip() for item in
                            os.getenv("CSRF_TRUSTED_ORIGINS", "").split(",") if item.strip()]
    SECURE_REFERRER_POLICY = "same-origin"

# 与是否 HTTPS 无关的纵深防御头(nginx 静态页也需同步,见部署核对单)
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"


# --- 感情 bot(P0)---
# 模型地址、模型 id 与 API key **不在这里**:它们只存库(BotModelConfig,key 是 Fernet 密文),
# 由 ``python manage.py bot_set_model`` 写入,后台可换供应商而不用发版。
# 下面这些是行为开关与预算,全部带默认值 —— 不配也能起服务,bot 只是不工作。
#
# 总开关:与 Redis 的 ``bot:enabled`` 取与(kill switch 不需要发版)。
BOT_ENABLED = os.getenv("BOT_ENABLED", "0") == "1"
# 加密 BotModelConfig 密钥的 Fernet 密钥(32+ 字符);缺失时后台与 bot_set_model 拒绝写入。
BOT_SECRET_KEY = os.getenv("BOT_SECRET_KEY", "")

# 出站目的地白名单:逗号分隔的主机名。worker 会把 ``Authorization`` 头带到这个地址上,
# 所以「能不能往这里发」必须是运营写死的名单,而不是「谁在后台填了就发谁」(S8)。
# 入库(运营页保存)与真正发请求前都按它判定,判定实现只有一份(``bot/outbound.py``)。
BOT_LLM_ALLOWED_HOSTS = frozenset(
    host.strip().lower().rstrip(".")
    for host in os.getenv("BOT_LLM_ALLOWED_HOSTS", "").split(",") if host.strip()
)
# 白名单为空时是放行还是全拒 —— 出站闸门必须 fail-closed(与 ``SMS_ALLOWLIST_STRICT`` 同口径)。
# "" = 按 DEBUG / TESTING 自动:开发与测试放行、生产拒绝;"1"/"0" 显式覆盖。
# 生产留空即严格:名单没配 = 保存 400、探针不发请求、bot 一律 deferred。
# 上线前必须在 ``.env`` 里写 ``BOT_LLM_ALLOWED_HOSTS=<当前在用的模型主机>``;
# 口径与上线动作见 docs/ops/bot-model.md。
BOT_LLM_ALLOWLIST_STRICT = os.getenv("BOT_LLM_ALLOWLIST_STRICT", "")

# 模型调用:免费代理偶尔慢,超时给足;超时与 5xx 都进 deferred,不重试到用户看见报错。
BOT_LLM_TIMEOUT = int(os.getenv("BOT_LLM_TIMEOUT", "30"))
# 异步记忆抽取:独立超时,避免被聊天 30 秒截断;是否单次重试按线上失败原因再定。
BOT_EXTRACT_TIMEOUT = int(os.getenv("BOT_EXTRACT_TIMEOUT", "60"))
# 异常页抽取失败提醒阈值:近 ANOMALY_WINDOW_DAYS 天失败次数达到该值即提示。
BOT_EXTRACT_ALERT_FAILURES = int(os.getenv("BOT_EXTRACT_ALERT_FAILURES", "3"))
# 单轮输出上限(防跑飞,不是配额);推理模型的 reasoning token 也计入该上限,默认 ≥2048。
BOT_LLM_MAX_TOKENS = int(os.getenv("BOT_LLM_MAX_TOKENS", "2048"))
BOT_LLM_TEMPERATURE = float(os.getenv("BOT_LLM_TEMPERATURE", "0.85"))

# 输入输出长度:输入与 imserver 的 ``text_max`` 对齐;输出是聊天观感上限(分条后单条更短)。
BOT_MAX_INPUT_CHARS = int(os.getenv("BOT_MAX_INPUT_CHARS", "2000"))
BOT_MAX_OUTPUT_CHARS = int(os.getenv("BOT_MAX_OUTPUT_CHARS", "300"))
# 连发聚合窗口(毫秒):「在吗」「我想说个事」「算了」要被合成一轮,而不是回三条。
BOT_DEBOUNCE_MS = int(os.getenv("BOT_DEBOUNCE_MS", "1200"))

# 上下文:轮数与 token 软预算。预算只影响拼装裁剪,不拒绝请求。
BOT_CONTEXT_TURNS = int(os.getenv("BOT_CONTEXT_TURNS", "30"))
BOT_CONTEXT_TOKEN_BUDGET = int(os.getenv("BOT_CONTEXT_TOKEN_BUDGET", "12000"))

# 搭子扩展增强总开关(spec §8 的 P0):默认关;关着时行为与上线前的今天等价。
# 按绑定灰度由 BotBinding.agent_enabled 控制,两处都开才算启用(增强预算 / 以后的检索与工具)。
BOT_AGENT_ENABLED = os.getenv("BOT_AGENT_ENABLED", "0") == "1"
# 增强路径的整轮硬时限(秒,从拿到绑定锁起算)与留给过滤 / 打字 / 发送的尾巴(秒)。
# 只有增强开时生效;单轮生成默认最多四次模型请求(含纠偏与重试),不叠加默认重试。
BOT_TURN_DEADLINE_SECONDS = float(os.getenv("BOT_TURN_DEADLINE_SECONDS", "60"))
BOT_TURN_SEND_RESERVE_SECONDS = float(os.getenv("BOT_TURN_SEND_RESERVE_SECONDS", "15"))
BOT_TURN_MAX_MODEL_CALLS = int(os.getenv("BOT_TURN_MAX_MODEL_CALLS", "4"))

# 帮助知识库向量检索(4C8G TEI bge-m3 + Qdrant):同样只在增强开关打开时生效。
# 检索按发布版本 / 语言 / 受众过滤后做余弦相似度检索;相似度 >= 门槛才算证据。
# 阈值由固定评测集校准(见 docs/ops/bot-knowledge.md):调参集定阈值,留出集只用来验收。
# 2026-12-22 真实 bge-m3 评测校准(夹具语料,调参集定阈值):应拒答最高 0.628 < 0.66 < 可回答最低 0.679。
BOT_KNOWLEDGE_MIN_SIMILARITY = float(os.getenv("BOT_KNOWLEDGE_MIN_SIMILARITY", "0.66"))
BOT_KNOWLEDGE_TOP_K = int(os.getenv("BOT_KNOWLEDGE_TOP_K", "3"))
# 真实检索单次 0.7–2.0 秒(embedding 约 0.36 秒 + Qdrant 约 0.35 秒,随网络抖动)、进程冷启动首查约 3 秒;
# 800 毫秒会大量误判超时回 no_evidence(2026-12-22 实测)。
BOT_KNOWLEDGE_RETRIEVAL_MS = int(os.getenv("BOT_KNOWLEDGE_RETRIEVAL_MS", "3000"))

# 搭子扩展 P2:内置工具(spec §5 / §7.1)。同样只在增强开关(全局 ∧ 绑定)且模型配置
# 已验证原生工具能力(``BotModelConfig.tools_verified``,由 ``manage.py bot_tools verify``
# 写入)时才向模型提供;默认关,关着时行为与今天等价。
# 工具**含排队**最多 5 秒(spec §7.2);单次结果最多 600 token;运行记录保留 14 天。
BOT_TOOL_TIMEOUT_SECONDS = float(os.getenv("BOT_TOOL_TIMEOUT_SECONDS", "5"))
BOT_TOOL_RESULT_MAX_TOKENS = int(os.getenv("BOT_TOOL_RESULT_MAX_TOKENS", "600"))
BOT_TOOL_RETENTION_DAYS = int(os.getenv("BOT_TOOL_RETENTION_DAYS", "14"))
# P1-C 运行追踪元数据保留天数(建议明细 14 天;0 以下拒绝执行)
BOT_TRACE_RETENTION_DAYS = int(os.getenv("BOT_TRACE_RETENTION_DAYS", "14"))
# P1-D MCP 真实只读专项:单次运行最多向一个已审核工具发起几次小样本外呼
BOT_TOOL_EVAL_REAL_MAX_CALLS = int(os.getenv("BOT_TOOL_EVAL_REAL_MAX_CALLS", "1"))
# 「今天」由服务端按这个时区解析(不读定位、设备时区或日历);date_diff 的 today 用它。
BOT_TOOL_TODAY_TIMEZONE = os.getenv("BOT_TOOL_TODAY_TIMEZONE", "Asia/Shanghai")

# MCP 仅在 worker 中按本地固定契约调用。服务标识、完整 URL 与专用凭据引用需同时匹配。
BOT_MCP_ENABLED = os.getenv("BOT_MCP_ENABLED", "0") == "1"
BOT_MCP_PROXY = os.getenv("BOT_MCP_PROXY", "")
BOT_MCP_TIMEOUT_SECONDS = float(os.getenv("BOT_MCP_TIMEOUT_SECONDS", "3"))
BOT_MCP_MAX_RESPONSE_BYTES = 65536
BOT_MCP_CACHE_ENABLED = os.getenv("BOT_MCP_CACHE_ENABLED", "1") == "1"
BOT_MCP_FAILURE_THRESHOLD = 5
BOT_MCP_COOLDOWN_SECONDS = 60
BOT_MCP_USER_RATE = 10

# 记忆:Qdrant 向量库 + bge-m3 embedding 检索(与知识库共用同一套向量平面)。
# 检索口径写在 ``bot/memory.py``:余弦相似度 + 显著度 / 时间重排,相似度 < 0.05 回退最近 30 天。
# **没有「换回字符打分」的开关**:向量平面挂了只降级为「这次想不起来」。
BOT_QDRANT_URL = os.getenv("BOT_QDRANT_URL", "http://127.0.0.1:6333")
BOT_QDRANT_API_KEY = os.getenv("BOT_QDRANT_API_KEY", "")
# 向量平面(4C8G)的出站白名单:embedding 服务与 Qdrant 各一份,判定口径与
# ``BOT_LLM_ALLOWED_HOSTS`` 相同(只允许 https、解析必须公网、白名单为空时生产 fail-closed)。
# 生产值:``BOT_EMBEDDING_ALLOWED_HOSTS=embed.shiliu153.cn``、
# ``BOT_QDRANT_ALLOWED_HOSTS=vector.shiliu153.cn``。
BOT_EMBEDDING_ALLOWED_HOSTS = frozenset(
    h.strip().lower() for h in os.getenv("BOT_EMBEDDING_ALLOWED_HOSTS", "").split(",") if h.strip())
BOT_QDRANT_ALLOWED_HOSTS = frozenset(
    h.strip().lower() for h in os.getenv("BOT_QDRANT_ALLOWED_HOSTS", "").split(",") if h.strip())
BOT_QDRANT_TIMEOUT = float(os.getenv("BOT_QDRANT_TIMEOUT", "10"))
BOT_MEMORY_ENABLED = os.getenv("BOT_MEMORY_ENABLED", "1") == "1"
BOT_CHAT_SCENES = os.getenv("BOT_CHAT_SCENES", "1") == "1"
BOT_MEMORY_LEXICAL = os.getenv("BOT_MEMORY_LEXICAL", "1") == "1"
BOT_MEMORY_SCOPED_WRITES = os.getenv("BOT_MEMORY_SCOPED_WRITES", "1") == "1"
BOT_MEMORY_TOP_K = int(os.getenv("BOT_MEMORY_TOP_K", "8"))
BOT_MEMORY_MAX_PER_USER = int(os.getenv("BOT_MEMORY_MAX_PER_USER", "2000"))
BOT_MEMORY_TTL_DAYS = int(os.getenv("BOT_MEMORY_TTL_DAYS", "365"))

# 会话切分与保留:间隔超过 gap 或轮次过多就开新会话;原文过期打码,统计保留。
BOT_SESSION_GAP_MIN = int(os.getenv("BOT_SESSION_GAP_MIN", "360"))
BOT_TURN_RETENTION_DAYS = int(os.getenv("BOT_TURN_RETENTION_DAYS", "180"))

# 模型健康:探针结果写 Redis(``bot:llm:ok:{config_id}``),在线状态由它派生。
BOT_PROBE_INTERVAL = int(os.getenv("BOT_PROBE_INTERVAL", "60"))
# 模型恢复后最多补发多久之前的 deferred 轮次;超过就标 expired 不补。
BOT_DEFER_MAX_HOURS = int(os.getenv("BOT_DEFER_MAX_HOURS", "24"))
# P0 可靠恢复:统一认领的租约、恢复次数、退避间隔、扫描批量与离线复查。
BOT_TURN_LEASE_SECONDS = int(os.getenv("BOT_TURN_LEASE_SECONDS", "90"))
BOT_TURN_MAX_RETRIES = int(os.getenv("BOT_TURN_MAX_RETRIES", "3"))
BOT_TURN_RETRY_DELAYS = tuple(
    int(item) for item in os.getenv("BOT_TURN_RETRY_DELAYS", "30,120,600").split(",")
    if item.strip())
BOT_TURN_RETRY_JITTER_SECONDS = float(os.getenv("BOT_TURN_RETRY_JITTER_SECONDS", "2"))
BOT_TURN_OFFLINE_POLL_SECONDS = float(os.getenv("BOT_TURN_OFFLINE_POLL_SECONDS", "30"))
BOT_RATE_LIMIT_DEFAULT_SECONDS = float(os.getenv("BOT_RATE_LIMIT_DEFAULT_SECONDS", "60"))
BOT_SCAN_BATCH = int(os.getenv("BOT_SCAN_BATCH", "50"))
BOT_DELIVERY_MAX_RECOVERIES = int(os.getenv("BOT_DELIVERY_MAX_RECOVERIES", "3"))

# P1-E 主备模型路由:按模型配置分别累计符合条件的失败,连续 3 次暂停 60 秒;
# 冷却结束后的半开期只允许一个探测请求。路由总开关在各用途的 BotModelRoute.mode。
BOT_ROUTE_FAILURE_THRESHOLD = int(os.getenv("BOT_ROUTE_FAILURE_THRESHOLD", "3"))
BOT_ROUTE_COOLDOWN_SECONDS = int(os.getenv("BOT_ROUTE_COOLDOWN_SECONDS", "60"))
BOT_ROUTE_PROBE_LOCK_SECONDS = int(os.getenv("BOT_ROUTE_PROBE_LOCK_SECONDS", "60"))
BOT_ROUTE_FAILURE_TTL_SECONDS = int(os.getenv("BOT_ROUTE_FAILURE_TTL_SECONDS", "86400"))

# 主动消息(P3):多久没聊触发一次、每天上限、静默时段。
# 静默时段默认留空 = 24 小时在线(2026-12-22 主人拍板:搭子全天可发,夜间不再静默);
# 要恢复夜间静默就在 ``.env`` 里写 ``BOT_QUIET_HOURS=00:00-08:00``(``HH:MM-HH:MM``,可跨零点)。
BOT_PROACTIVE_AFTER_HOURS = int(os.getenv("BOT_PROACTIVE_AFTER_HOURS", "6"))
BOT_PROACTIVE_MAX_PER_DAY = int(os.getenv("BOT_PROACTIVE_MAX_PER_DAY", "2"))
BOT_QUIET_HOURS = os.getenv("BOT_QUIET_HOURS", "")

# 成本换算(分/千 token):只用于看板与告警,不参与限额判断。
BOT_PRICE_INPUT_PER_1K = float(os.getenv("BOT_PRICE_INPUT_PER_1K", "0"))
BOT_PRICE_OUTPUT_PER_1K = float(os.getenv("BOT_PRICE_OUTPUT_PER_1K", "0"))
