"""活跃客户端版本分布与旧 offset 分页使用计数:按自然日去重的 Redis 集合。

``stats.DailyMetric`` 的 ``app_versions`` / ``legacy_offset_users`` 两个字段的数据源。
``X-App-Version`` 请求头在认证成功时记进当日 ``(platform, version)`` 集合;1.0.4 之前的
老客户端不会发版本头,它们改用「仍命中旧 offset 分页分支的账号数」来观测。

设计要点:
    1. 一律用 ``get_redis_connection("default")`` 直连,**不要**混用 ``cache`` ——
       后者会套缓存前缀与 JSON 序列化器,写读的不是同一个键(见 ``users/activity.py``);
    2. 键形如 ``activity:ver:{YYYYMMDD}:{platform}:{version}``,当日出现过的
       ``platform|version`` 另记进 ``activity:ver:{YYYYMMDD}:dims`` 供读取侧枚举;
       旧分页用户数记 ``activity:legacy_offset:{YYYYMMDD}``;三者都是 45 天 TTL;
    3. 「一天」= ``settings.TIME_ZONE``(``Asia/Shanghai``)自然日,不按 UTC 切日;
    4. ``version`` 只接受严格的三段数字(≤32 字符),其余(含缺失头 / 空串)一律记成
       字面量 ``unknown`` —— 任意字符串都不能拼进键名。

注意事项:
    ``touch()`` 与 ``touch_legacy_offset()`` 挂在认证 / 分页热路径上,所有 Redis 异常
    都吞掉只记 warning —— 版本统计是点缀,绝不能拖累业务请求。
    45 天 TTL 之后更早的日期读不到数据(返回 ``None``)。

关联文档:
    - 运维手册:docs/ops/runbook.md §9「每日运营指标快照」
    - 接口约定:docs/api/conventions.md 「请求约定」的 ``X-App-Version``
"""

import logging
import re
from datetime import date, datetime

from django.utils import timezone as dj_timezone
from django_redis import get_redis_connection

from .activity import ACTIVITY_TTL_SECONDS

logger = logging.getLogger(__name__)

UNKNOWN_VERSION = "unknown"
PLATFORMS = ("app", "web")
VERSION_MAX_LENGTH = 32
_VERSION_PATTERN = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


def _client():
    """取默认 Redis 连接(与缓存共用一个 DB,但键名不带缓存前缀)。

    返回参数:
        django_redis 的连接对象。

    使用示例:
        ``pipe = _client().pipeline()``(见本模块 ``touch``)

    备注信息:
        与 ``django.core.cache`` 共用一个 DB,但键名不带缓存前缀;改用 ``cache`` 会因为
        前缀与序列化器对不上而写读的不是同一个键。
    """
    return get_redis_connection("default")


def _local(at: datetime | None) -> datetime:
    """把时刻换算成 ``Asia/Shanghai`` 本地时间。

    参数说明:
        at: 目标时刻;``None`` 表示「现在」。naive 值按当前时区补齐。

    返回参数:
        带时区的本地时刻。

    使用示例:
        ``local = _local(at)``(见本模块 ``touch``)

    备注信息:
        切日之前必须先过本函数:版本集合按本地自然日分桶,按 UTC 切日会错。
    """
    if at is None:
        return dj_timezone.localtime()
    if dj_timezone.is_naive(at):
        at = dj_timezone.make_aware(at, dj_timezone.get_current_timezone())
    return dj_timezone.localtime(at)


def _text(value) -> str:
    """把 Redis 返回的成员统一成字符串。

    参数说明:
        value: Redis 原始成员(``bytes`` 或 ``str``)。

    返回参数:
        UTF-8 解码后的字符串。

    使用示例:
        ``platform, _, version = _text(member).partition("|")``(见本模块 ``daily_distribution``)

    备注信息:
        ``django_redis`` 默认解码器返回 ``bytes``;无法解码的字节用替换符兜底,
        不让一条坏成员拖垮整个读取。
    """
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def normalize_version(version) -> str:
    """把版本号规范成可安全拼进 Redis 键的字符串。

    参数说明:
        version: 原始版本字符串(通常来自 ``X-App-Version`` 请求头);缺失 / ``None`` /
            非字符串都算缺失。

    返回参数:
        合法的三段数字原样返回;其余一律返回字面量 ``unknown``。

    使用示例:
        ``version = normalize_version(request.headers.get("X-App-Version", ""))``

    备注信息:
        判据是严格的三段数字且总长 ≤ ``VERSION_MAX_LENGTH``;带冒号、空格、超长或
        非 ASCII 数字的值都会被归到 ``unknown``,因此任意客户端输入都进不了键名。
    """
    if not isinstance(version, str) or len(version) > VERSION_MAX_LENGTH:
        return UNKNOWN_VERSION
    if _VERSION_PATTERN.fullmatch(version) is None:
        return UNKNOWN_VERSION
    return version


def version_key(day: date, platform: str, version: str) -> str:
    """拼出某天某个平台某个版本的活跃用户集合键。

    参数说明:
        day: 本地自然日。
        platform: ``app`` 或 ``web``。
        version: 已规范化的版本号(或 ``unknown``)。

    返回参数:
        ``activity:ver:{YYYYMMDD}:{platform}:{version}``。

    使用示例:
        ``pipe.sadd(version_key(day, "app", "1.0.17"), user_id)``(见本模块 ``touch``)

    备注信息:
        调用方必须先过 ``normalize_version`` 与平台白名单,否则任意字符串会拼进键名。
    """
    return f"activity:ver:{day:%Y%m%d}:{platform}:{version}"


def dims_key(day: date) -> str:
    """拼出某天「出现过的 平台|版本」枚举集合键。

    参数说明:
        day: 本地自然日。

    返回参数:
        ``activity:ver:{YYYYMMDD}:dims``。

    使用示例:
        ``pipe.sadd(dims_key(day), "app|1.0.17")``(见本模块 ``touch``)

    备注信息:
        Redis 的 Set 不能按模式安全枚举键,所以另存一份 dims;它与各版本集合同 TTL。
    """
    return f"activity:ver:{day:%Y%m%d}:dims"


def legacy_offset_key(day: date) -> str:
    """拼出某天旧 offset 分页用户集合键。

    参数说明:
        day: 本地自然日。

    返回参数:
        ``activity:legacy_offset:{YYYYMMDD}``。

    使用示例:
        ``pipe.sadd(legacy_offset_key(day), user_id)``(见本模块 ``touch_legacy_offset``)

    备注信息:
        语义是「当天命中过 ``wants_legacy_offset`` 旧分页分支的去重账号数」。
    """
    return f"activity:legacy_offset:{day:%Y%m%d}"


def touch(user_id: int, platform: str, version: str, at: datetime | None = None) -> None:
    """记一次认证请求的客户端版本:往当日 ``(platform, version)`` 集合 ``SADD``。

    参数说明:
        user_id: 账号 id。
        platform: 端类型,只接受 ``app`` / ``web``(来自令牌 ``ct``);其它值直接忽略。
        version: 原始版本字符串,由本函数规范化(非法 / 缺失记 ``unknown``)。
        at: 记录用的时刻,``None`` 取现在。**只为测试造历史数据**,生产路径不要传。

    返回参数:
        无返回值。

    使用示例:
        ``app_versions.touch(user.id, platform, version)``(见 ``accounts/authentication.py``)

    备注信息:
        版本集合与 dims 集合的 ``SADD`` / ``EXPIRE`` 压进一个 pipeline;Redis 出错只记
        warning,本函数不抛异常 —— 它挂在认证热路径上,不能拖累业务请求。
    """
    try:
        if platform not in PLATFORMS:
            return
        day = _local(at).date()
        normalized = normalize_version(version)
        vkey = version_key(day, platform, normalized)
        dkey = dims_key(day)
        pipe = _client().pipeline()
        pipe.sadd(vkey, int(user_id))
        pipe.expire(vkey, ACTIVITY_TTL_SECONDS)
        pipe.sadd(dkey, f"{platform}|{normalized}")
        pipe.expire(dkey, ACTIVITY_TTL_SECONDS)
        pipe.execute()
    except Exception:
        logger.warning(
            "app_versions 写入失败 user_id=%s platform=%s", user_id, platform, exc_info=True,
        )


def _version_order(version: str) -> tuple:
    """版本展示排序键:合法版本按语义降序,``unknown`` 排最后。

    参数说明:
        version: 版本字符串。

    返回参数:
        可比较的元组排序键。

    使用示例:
        ``sorted(versions, key=_version_order)``(见本模块 ``daily_distribution``)

    备注信息:
        只用于让快照 JSON 与报告输出顺序稳定,不参与任何阈值比较。
    """
    if _VERSION_PATTERN.fullmatch(version):
        parts = tuple(-int(part) for part in version.split("."))
        return (0, parts, version)
    if version == UNKNOWN_VERSION:
        return (1, (), version)
    return (2, (), version)


def daily_distribution(day: date) -> dict | None:
    """取某一天的活跃客户端版本分布。

    参数说明:
        day: 本地自然日。

    返回参数:
        形如 ``{"app": {"1.0.17": 12, "unknown": 3}, "web": {"1.0.17": 4}}``;
        当天没有任何 dims 记录,或 Redis 读取失败时返回 ``None``。

    使用示例:
        ``"app_versions": app_versions.daily_distribution(day)``(见 ``stats/metrics.py``)

    备注信息:
        返回 ``None`` 区分「没采到」与「采到了 0」;Redis 读失败只记 warning。
        每个版本的数是当日去重用户数(集合基数),同一个用户当天重复请求只算 1。
    """
    try:
        client = _client()
        members = client.smembers(dims_key(day))
        if not members:
            return None
        result = {}
        for member in members:
            platform, separator, version = _text(member).partition("|")
            if not separator or platform not in PLATFORMS or not version:
                continue
            count = int(client.scard(version_key(day, platform, version)))
            result.setdefault(platform, {})[version] = count
        if not result:
            return None
        ordered = {}
        for platform in sorted(result):
            versions = result[platform]
            ordered[platform] = {
                version: versions[version]
                for version in sorted(versions, key=_version_order)
            }
        return ordered
    except Exception:
        logger.warning("app_versions 读取失败 day=%s", day, exc_info=True)
        return None


def touch_legacy_offset(user_id: int, at: datetime | None = None) -> None:
    """记一次旧 offset 分页分支的命中:往当日旧分页用户集合 ``SADD``。

    参数说明:
        user_id: 账号 id。
        at: 记录用的时刻,``None`` 取现在。**只为测试造历史数据**,生产路径不要传。

    返回参数:
        无返回值。

    使用示例:
        ``touch_legacy_offset(request.user.id)``(见 ``config/cursor.py`` 的 ``paginated_response``)

    备注信息:
        ``SADD`` 天然幂等:同一个用户当天多次请求只算 1 人。Redis 出错只记 warning,
        本函数不抛异常,不影响分页结果。
    """
    try:
        day = _local(at).date()
        key = legacy_offset_key(day)
        pipe = _client().pipeline()
        pipe.sadd(key, int(user_id))
        pipe.expire(key, ACTIVITY_TTL_SECONDS)
        pipe.execute()
    except Exception:
        logger.warning("legacy_offset 写入失败 user_id=%s", user_id, exc_info=True)


def record_legacy_offset(request) -> None:
    """给「命中旧 offset 分支」的已认证请求记一次旧分页用户数。

    参数说明:
        request: DRF / Django 请求对象(读取 ``request.user``)。

    返回参数:
        无返回值。

    使用示例:
        ``record_legacy_offset(request)``(见 ``config/cursor.py`` 与 ``feed/views.py``)

    备注信息:
        匿名请求或拿不到 ``user`` 的请求直接跳过;记录失败由 ``touch_legacy_offset``
        内部吞掉,本函数不改变任何分页行为。
    """
    user = getattr(request, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return
    touch_legacy_offset(user.id)


def legacy_offset_count(day: date) -> int | None:
    """取某一天命中旧 offset 分页分支的活跃账号数。

    参数说明:
        day: 本地自然日。

    返回参数:
        去重账号数;当天没有记录(或 Redis 不可用)返回 ``None``。

    使用示例:
        ``"legacy_offset_users": app_versions.legacy_offset_count(day)``(见 ``stats/metrics.py``)

    备注信息:
        与 ``users.activity.daily_count`` 同口径:键不存在返回 ``None`` 而不是 ``0``,
        这样看板与快照才能区分「当天没采到」和「采到了 0 人」。
    """
    try:
        count = int(_client().scard(legacy_offset_key(day)))
    except Exception:
        logger.warning("legacy_offset 读取失败 day=%s", day, exc_info=True)
        return None
    return count or None
