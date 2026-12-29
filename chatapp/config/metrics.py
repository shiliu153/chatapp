"""Prometheus 指标:HTTP RED(rate / errors / duration)、在途请求、缓存与业务计数。

设计要点:
    1. **只按路由模板打标签**(``request.resolver_match.route``),不用真实路径 ——
       否则 ``/users/123`` 这类路径会把时间序列基数打爆;
    2. 自建 ``CollectorRegistry``:测试里模块会被反复导入/重载,用默认注册表会抛
       ``Duplicated timeseries``;
    3. ``/metrics`` 自身不计数,否则每次抓取都会污染延迟分布;
    4. **多进程(gunicorn 2 个 worker)必须开 ``PROMETHEUS_MULTIPROC_DIR``**:
       计数器默认是进程内的,各 worker 各记一份,而 Prometheus 每次抓取只落在一个 worker 上
       —— 实测 20 次请求后两个 worker 分别是 10 / 12,抓取结果在两者之间跳,``rate()`` 还会
       把「另一个 worker 的数更小」当成计数器重置。配好该目录后各 worker 写共享 mmap 文件,
       抓取时用 ``MultiProcessCollector`` 合并(见 ``chatapp/gunicorn.conf.py``);
    5. 只做进程内聚合,不落库、不发网络请求(响应路径禁止第三方调用的约定)。
    6. ``PROMETHEUS_MULTIPROC_DIR`` 在 tmpfs(``/dev/shm``)上,重启后目录会消失 ——
       必须赶在 ``import prometheus_client`` **之前**补建(``_ensure_multiproc_dir``),
       否则 worker 一导入本模块就抛 ``FileNotFoundError``、gunicorn 起不来(2026-12-17 事故)。
"""

import hmac
import ipaddress
import logging
import os

from django.conf import settings
from django.http import HttpResponse

logger = logging.getLogger(__name__)


def _ensure_multiproc_dir() -> None:
    """确保 ``PROMETHEUS_MULTIPROC_DIR`` 目录可用;不可用时退回单进程指标。

    返回参数:
        无返回值。

    使用示例:
        本模块导入时在 ``import prometheus_client`` 之前自动调用一次。

    备注信息:
        ``prometheus_client`` 在 **import 时** 按环境变量一次性选定 mmap 实现,并在构造
        第一个指标时就在该目录里建 ``*.db`` —— 目录不存在直接抛 ``FileNotFoundError``,
        gunicorn worker 随之启动失败。``/dev/shm`` 是 tmpfs,机器重启后会被清空,这就是
        2026-12-17 服务器重启后 Django 起不来的根因。这里先补建目录;建不出来或不可写
        就摘掉环境变量,让指标退回进程内视图(``multiprocess_enabled()`` 为 False),
        先让服务起来,抓取不会 500。
    """
    path = os.environ.get("PROMETHEUS_MULTIPROC_DIR", "")
    if not path:
        return
    try:
        os.makedirs(path, exist_ok=True)
        writable = os.access(path, os.W_OK | os.X_OK)
    except OSError:
        writable = False
    if not writable:
        logger.warning("PROMETHEUS_MULTIPROC_DIR=%s 不可用,退回单进程指标", path)
        os.environ.pop("PROMETHEUS_MULTIPROC_DIR", None)


_ensure_multiproc_dir()

from prometheus_client import (CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge,
                               Histogram, generate_latest, multiprocess)

REGISTRY = CollectorRegistry(auto_describe=True)

# 多进程模式由环境变量开启(生产 .env 指向 /dev/shm 下的目录);未配置时保持单进程语义,
# 本地 runserver / 测试 / 单 worker 部署都不需要它。
MULTIPROC_DIR = os.environ.get("PROMETHEUS_MULTIPROC_DIR", "")


def multiprocess_enabled() -> bool:
    """是否启用 Prometheus 多进程合并。

    返回参数:
        True 表示 ``PROMETHEUS_MULTIPROC_DIR`` 已配置且目录存在;否则 False(单进程语义)。

    使用示例:
        ``if multiprocess_enabled():``(见本模块 ``render``)

    备注信息:
        目录是否存在也要一起判:环境变量配了但目录被删(``/dev/shm`` 重启后清空)时
        退回单进程视图,而不是让抓取报错。
    """
    return bool(MULTIPROC_DIR) and os.path.isdir(MULTIPROC_DIR)


REQUESTS = Counter(
    "http_requests_total",
    "HTTP 请求数(按方法/路由模板/状态码)",
    ["method", "route", "status"],
    registry=REGISTRY,
)

DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP 请求耗时(秒,按方法/路由模板)",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
    registry=REGISTRY,
)

INFLIGHT = Gauge(
    "http_inflight",
    "当前正在处理的请求数",
    registry=REGISTRY,
    # 多进程下「在途请求」要跨 worker 相加,否则合并后只剩某一个 worker 的读数。
    multiprocess_mode="livesum",
)

# --- 缓存指标:命中率是「加缓存到底有没有用」的唯一证据 ---
CACHE_HITS = Counter(
    "cache_hits_total",
    "缓存命中次数(按用途)",
    ["name"],
    registry=REGISTRY,
)
CACHE_MISSES = Counter(
    "cache_misses_total",
    "缓存未命中次数(按用途)",
    ["name"],
    registry=REGISTRY,
)
CACHE_ERRORS = Counter(
    "cache_errors_total",
    "缓存操作异常次数(Redis 抖动/不可用)",
    ["name"],
    registry=REGISTRY,
)

# --- 客户端错误:前端白屏/崩溃在服务端 5xx 里看不见,只能靠前端主动上报 ---
CLIENT_ERRORS = Counter(
    "client_errors_total",
    "前端上报的未捕获异常数(按端)",
    ["platform"],
    registry=REGISTRY,
)

# --- 业务指标(2026-11-05,E-4 ③):只回答「今天有人在用吗、断在哪一步」 ---
# 不加用户 id / 手机号 / 目标 id 这类标签:基数会随用户数线性膨胀,Prometheus 撑不住。
# 漏斗口径:登录成功 → 滑卡(like/pass)→ 配对成功;IM 调用看 Django 这一侧的成与败
# (imserver 自己的 im_sends_total 只看传输层,看不到「Django 根本没发出请求」)。
LOGINS = Counter(
    "logins_total",
    "登录结果(成功 / 被拒:白名单、验证码、锁定)",
    ["result"],
    registry=REGISTRY,
)

SWIPES = Counter(
    "swipes_total",
    "滑卡次数(按动作)",
    ["action"],
    registry=REGISTRY,
)

MATCHES = Counter(
    "matches_total",
    "新增配对数(每建立一条配对计数一次)",
    registry=REGISTRY,
)

IM_CALLS = Counter(
    "im_calls_total",
    "Django 调 imserver 内部 API 的次数与成败(按端点)",
    ["endpoint", "result"],
    registry=REGISTRY,
)

# --- 推送指标(2026-11-05,C-1)---
# 「推了没有」不能只看 Celery 任务数:偏好关掉、被封禁、没设备都会静默返回,
# 必须分成 sent / skipped{reason} 两个读数,否则「没推送」和「推送失败」分不清。
PUSH_SENT = Counter(
    "push_sent_total",
    "推送投递结果(按通道与结果)",
    ["provider", "result"],
    registry=REGISTRY,
)

PUSH_SKIPPED = Counter(
    "push_skipped_total",
    "推送被短路的原因(无设备 / 偏好关闭 / 封禁 / 重复事件)",
    ["reason"],
    registry=REGISTRY,
)


def push_sent(provider: str, ok: bool) -> None:
    """记录一次推送投递。

    参数说明:
        provider: 通道名(``off`` / ``log`` / ``jpush``);基数固定,可安全当标签。
        ok: 通道是否接受(``off`` 通道也算 ok,它只是不发)。

    返回参数:
        无返回值。

    使用示例:
        ``metrics.push_sent(provider_name(), ok)``(见 ``notifications/tasks.py``)

    备注信息:
        只在真发起了投递之后记;查不到用户、偏好关闭这类短路走 ``push_skipped``,
        两者分开才能区分「没推送」和「推送失败」。
    """
    PUSH_SENT.labels(provider=provider, result="ok" if ok else "error").inc()


def push_skipped(reason: str) -> None:
    """记录一次「没有推送」及其原因。

    参数说明:
        reason: 短路原因,取值见 ``notifications.tasks.PUSH_SKIP_*`` 常量。

    返回参数:
        无返回值。

    使用示例:
        ``metrics.push_skipped(PUSH_SKIP_NO_DEVICE)``(见 ``notifications/tasks.py``)

    备注信息:
        ``reason`` 取值域固定(无设备 / 偏好关闭 / 封禁 / 重复事件),
        不要拼进用户 id 之类的高基数取值。
    """
    PUSH_SKIPPED.labels(reason=reason).inc()

# --- 感情 bot(P0):只回答「今天有没有人在聊、断在哪一步、花了多少」 ---
# 与业务指标同一条纪律:标签基数必须固定,不拼用户 id / binding id / 消息 id。
BOT_TURNS = Counter(
    "bot_turns_total",
    "bot 轮次结果(按终态)",
    ["status"],
    registry=REGISTRY,
)

# 对话原文过期打码(设计稿 §6.5、§8.5)。单开一个计数器而不是给 ``BOT_TURNS`` 加标签:
# 打码是**离线**动作,与「这一轮聊成什么样」不是同一个维度;混进 ``bot_turns_total``
# 会让按终态算的回复率分母凭空多出一批 ``masked``。它回答的是「保留期到底有没有在执行」。
BOT_TURNS_MASKED = Counter(
    "bot_turns_masked_total",
    "对话原文过期打码的轮次数(行与统计字段保留,只换占位串)",
    registry=REGISTRY,
)

BOT_EVENTS = Counter(
    "bot_events_total",
    "bot 内部事件处理结果(接受 / 忽略 / 重复)",
    ["result"],
    registry=REGISTRY,
)

BOT_LLM_SECONDS = Histogram(
    "bot_llm_seconds",
    "bot 模型调用耗时(秒)",
    ["model"],
    # 免费代理偶发十几秒,桶要盖到 60 秒;超过 60 秒已经进超时分支(deferred)。
    buckets=(0.5, 1.0, 2.0, 4.0, 8.0, 15.0, 30.0, 60.0),
    registry=REGISTRY,
)

BOT_TOKENS = Counter(
    "bot_tokens_total",
    "bot 的 token 用量(按输入 / 输出)",
    ["kind"],
    registry=REGISTRY,
)

BOT_MEMORY = Counter(
    "bot_memory_total",
    "bot 记忆操作次数(抽取 / 合并 / 裁剪 / 召回)",
    ["op"],
    registry=REGISTRY,
)

# 每轮召回了几条记忆。``bot_memory_total{op="recall"}`` 只回答「召回有没有发生」,
# 回答不了「召回了 0 条」与「召回了 6 条」这两种截然不同的状态 —— 前者等于没有长期记忆,
# 后者才是设计稿期望的样子。桶按条数分组:0 / 1-2 / 3-5 / 6-8 / 9+(le 是累计桶,
# 所以边界取 0 / 2 / 5 / 8)。
BOT_MEMORY_RECALLED = Histogram(
    "bot_memory_recalled",
    "bot 每轮召回的记忆条数(0 / 1-2 / 3-5 / 6-8 / 9+)",
    buckets=(0, 2, 5, 8),
    registry=REGISTRY,
)

BOT_PROBE = Counter(
    "bot_probe_total",
    "模型健康探针结果(在线状态的事实来源)",
    ["result"],
    registry=REGISTRY,
)

BOT_DEFERRED = Counter(
    "bot_deferred_total",
    "模型不可用导致的延迟与恢复(延迟 / 恢复 / 过期)",
    ["result"],
    registry=REGISTRY,
)

BOT_JAILBREAK = Counter(
    "bot_jailbreak_total",
    "防破甲命中次数(按处理动作)",
    ["action"],
    registry=REGISTRY,
)

BOT_CRISIS = Counter(
    "bot_crisis_total",
    "危机词命中次数(给运营的信号,不是故障告警)",
    registry=REGISTRY,
)

# 主动消息(设计稿 §5.9)。标签取值域固定:``sent`` / ``skipped_quiet`` /
# ``skipped_cap``(当天上限)/ ``skipped_replied``(发过、对方还没回)/ ``failed``。
# 其余跳过原因(opt-out、模型不可用、没聊过)只记日志不打指标:它们要么已被索引条件挡在
# SQL 之外,要么由探针/开关类指标另有表达,打上来只是噪音。
BOT_PROACTIVE = Counter(
    "bot_proactive_total",
    "主动消息结果(发出 / 静默 / 上限 / 对方没回 / 失败)",
    ["result"],
    registry=REGISTRY,
)

BOT_KNOWLEDGE = Counter(
    "bot_knowledge_total",
    "帮助知识库检索结果(有证据 / 无证据 / 未触发 / 引用被拒)",
    ["result"],
    registry=REGISTRY,
)

# 词面检索的耗时(秒):spec §7.2 要求检索建议限 800ms,桶盖到 1 秒。
BOT_KNOWLEDGE_SECONDS = Histogram(
    "bot_knowledge_retrieval_seconds",
    "帮助知识库词面检索耗时(秒)",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.4, 0.8, 1.0),
    registry=REGISTRY,
)

# 工具调用(搭子扩展 P2,spec §7.2):拒绝 / 超时 / 成功都走粒度固定的枚举,
# 不把错误文本、工具参数或模型自由生成的工具名当标签(基数只来自登记表)。
BOT_MCP_SECONDS = Histogram("bot_mcp_seconds", "各服务的工具耗时", ["server", "status"], registry=REGISTRY)
BOT_MCP_EVENTS = Counter("bot_mcp_events_total", "缓存、熔断、限流及降级事件",
                         ["server", "event"], registry=REGISTRY)

BOT_TOOL = Counter(
    "bot_tool_total",
    "搭子工具调用结果(成功 / 拒绝 / 失败 / 超时 / 重复投递 / 协议错误)",
    ["tool", "result"],
    registry=REGISTRY,
)

BOT_TOOL_SECONDS = Histogram(
    "bot_tool_seconds",
    "搭子工具执行耗时(秒);含排队最多 5 秒",
    ["tool", "result"],
    buckets=(0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1.0, 2.0, 5.0),
    registry=REGISTRY,
)

BOT_TOOL_QUEUE_SECONDS = Histogram(
    "bot_tool_queue_seconds",
    "搭子工具从网关收到到开始执行的排队时长(秒)",
    ["tool"],
    buckets=(0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1.0, 2.0, 5.0),
    registry=REGISTRY,
)

BOT_COST_MICROS = Counter(
    "bot_cost_micros_total",
    "bot 成本(微单位,按实例)",
    ["bot"],
    registry=REGISTRY,
)

# 异步记忆抽取:outcome 是任务结果短码,reason 只在失败时为有限原因码(timeout 等)。
BOT_EXTRACT = Counter(
    "bot_extract_total",
    "搭子异步记忆抽取结果与失败原因",
    ["outcome", "reason"],
    registry=REGISTRY,
)

# --- 队列指标:积压是「削峰是否生效」的直接读数 ---
CELERY_QUEUE_DEPTH = Gauge(
    "celery_queue_depth",
    "各 Celery 队列的待处理任务数",
    ["queue"],
    registry=REGISTRY,
    # 抓取时由进程自己从 broker 读;多进程合并要取 max,取 sum 会变成「队列长度 × worker 数」。
    multiprocess_mode="max",
)

QUEUES = ("critical", "default", "notify", "bulk", "bot")


def im_call(endpoint: str, ok: bool) -> None:
    """记录一次「Django → imserver 内部 API」调用。

    参数说明:
        endpoint: 内部 API 路径(如 ``/internal/messages/send``);基数固定,可以安全当标签。
        ok: 调用是否成功(2xx)。

    返回参数:
        无返回值。

    使用示例:
        ``metrics.im_call(path, True)``(见 ``im/self_client.py``)

    备注信息:
        与 imserver 自己的 ``im_sends_total`` 不是一回事:本指标能看见
        「Django 根本没发出请求」这一段,排查时两个都要看。
    """
    IM_CALLS.labels(endpoint=endpoint, result="ok" if ok else "error").inc()


def refresh_queue_depths() -> None:
    """从 broker 读取各队列长度并刷新 gauge。

    只在抓取 ``/metrics`` 时调用(15 秒一次),不在请求路径上。
    Redis 不可用时静默跳过,保留上一次的值。
    """
    try:
        import redis

        from django.conf import settings

        client = redis.Redis.from_url(settings.CELERY_BROKER_URL, socket_timeout=1)
        try:
            for queue in QUEUES:
                CELERY_QUEUE_DEPTH.labels(queue=queue).set(client.llen(queue))
        finally:
            client.close()
    except Exception:  # noqa: BLE001  broker 抖动不能影响抓取
        CACHE_ERRORS.labels(name="queue_depth").inc()


def route_label(request) -> str:
    """取用于打标签的路由模板。

    参数说明:
        request: Django 请求对象。

    返回参数:
        路由模板(如 ``users/<int:user_id>``);未匹配到路由时为 ``unmatched``。

    使用示例:
        ``"route": metrics.route_label(request)``(见 ``config/middleware.py``)

    备注信息:
        用模板而不是真实路径:``/users/123`` 这类路径会让时间序列基数随用户数膨胀。
        未匹配(404、中间件早期异常)时返回 ``unmatched``,不返回空串。
    """
    match = getattr(request, "resolver_match", None)
    route = getattr(match, "route", "") if match is not None else ""
    return route or "unmatched"


def observe(method: str, route: str, status: int, seconds: float) -> None:
    """记录一次请求的计数与耗时。

    参数说明:
        method: HTTP 方法。
        route: 路由模板(已归一,不含真实 id)。
        status: HTTP 状态码。
        seconds: 耗时(秒)。

    返回参数:
        无返回值。

    使用示例:
        ``metrics.observe(request.method, metrics.route_label(request),
        response.status_code, time.monotonic() - start)``(见 ``config/middleware.py``)

    备注信息:
        ``status`` 会被转成字符串打进标签;``/metrics`` 自身不调用本函数。
    """
    REQUESTS.labels(method=method, route=route, status=str(status)).inc()
    DURATION.labels(method=method, route=route).observe(seconds)


def render() -> bytes:
    """渲染 Prometheus 文本格式的指标快照。

    多进程模式(``PROMETHEUS_MULTIPROC_DIR`` 已配置)下用 ``MultiProcessCollector`` 把各
    worker 的 mmap 文件合并成一份;合并失败时退回本进程视图并记一次 ``cache_errors_total``
    —— 抓取宁可少几个数,也不能返回 500 让整条监控链路哑掉。

    返回参数:
        exposition 格式的字节串。

    使用示例:
        ``HttpResponse(render(), content_type=CONTENT_TYPE_LATEST)``
        (见本模块 ``metrics_view``)

    备注信息:
        合并失败只记 ``cache_errors_total{name="metrics_multiprocess"}`` 并降级,
        不抛异常;采集进 Prometheus 的值此时只含当前 worker。
    """
    if multiprocess_enabled():
        try:
            registry = CollectorRegistry(auto_describe=True)
            multiprocess.MultiProcessCollector(registry)
            return generate_latest(registry)
        except Exception:  # noqa: BLE001  mmap 目录被删/权限变化都不能让抓取失败
            logger.exception("多进程指标合并失败,退回本进程视图")
            CACHE_ERRORS.labels(name="metrics_multiprocess").inc()
    return generate_latest(REGISTRY)


def token_matches(supplied: str, expected: str) -> bool:
    """常量时间比较抓取令牌,避免按字符比较泄漏长度信息。

    参数说明:
        supplied: 请求头里带的令牌。
        expected: 配置的令牌。

    返回参数:
        是否一致;``expected`` 为空时恒为 False(调用方应先判断是否启用)。

    使用示例:
        ``if not token_matches(supplied, expected):``(见本模块 ``metrics_view``)

    备注信息:
        ``expected`` 为空即「未启用令牌」,此时必须恒返回 False,调用方据此走回环兜底,
        不能把「没配令牌」当成「任意令牌都对」。
    """
    return bool(expected) and hmac.compare_digest(supplied or "", expected)


def _is_loopback(addr: str) -> bool:
    """判断地址是否回环。

    参数说明:
        addr: 对端 IP 字符串。

    返回参数:
        True 表示回环地址;非法或空地址一律 False。

    使用示例:
        ``elif not _is_loopback(request.META.get("REMOTE_ADDR", "")):``
        (见本模块 ``metrics_view``)

    备注信息:
        只认 ``REMOTE_ADDR`` 的 TCP 对端:nginx 反代后它恒为 127.0.0.1,
        所以回环判断挡不住公网,生产必须配 ``METRICS_TOKEN``。
    """
    try:
        return ipaddress.ip_address(addr).is_loopback
    except ValueError:
        return False


def metrics_view(request):
    """``/metrics`` 抓取入口:默认只允许回环直连,配了令牌则按令牌放行。

    设计要点:
        nginx 反代后 ``REMOTE_ADDR`` 恒为 127.0.0.1,所以**回环判断挡不住公网**;
        生产必须配 ``METRICS_TOKEN``(Prometheus 用 ``X-Metrics-Token`` 或
        ``Authorization: Bearer`` 抓取),并在 nginx 上显式拒绝 ``/metrics``。

    参数说明:
        request: Django 请求对象。

    返回参数:
        Prometheus 文本快照;未授权时 403(配了令牌)或 404(未配令牌且非回环)。

    使用示例:
        ``path("metrics", metrics_view)``(见 ``config/urls.py``),由 Prometheus 抓取::

            curl -H "X-Metrics-Token: $METRICS_TOKEN" http://127.0.0.1:8000/metrics

    备注信息:
        配了令牌时按常量时间比较,令牌错 403;未配令牌时对非回环一律 404,
        不暴露「这里有个指标端点」。抓取时会先刷新各队列长度。
    """
    expected = getattr(settings, "METRICS_TOKEN", "")
    if expected:
        supplied = request.headers.get("X-Metrics-Token", "")
        if not supplied:
            auth = request.headers.get("Authorization", "")
            if auth.startswith("Bearer "):
                supplied = auth[len("Bearer "):]
        if not token_matches(supplied, expected):
            return HttpResponse(status=403)
    elif not _is_loopback(request.META.get("REMOTE_ADDR", "")):
        # 不暴露「这里有个指标端点」:未配令牌时对非回环一律 404。
        return HttpResponse(status=404)
    refresh_queue_depths()
    return HttpResponse(render(), content_type=CONTENT_TYPE_LATEST)
