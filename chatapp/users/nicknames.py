"""昵称可用性判定:格式校验 + 布隆预检 + 数据库兜底。

三层顺序不能换:
1. 格式(``nickname_problem``)——纯内存,最便宜;
2. 布隆过滤器 —— 一次 Redis 往返,能回答「一定没人用」;
3. 数据库 —— 只有前两层都不能下结论时才查,且**唯一的真源**。

关联文档:
    - 设计与降级口径:docs/superpowers/specs/2026-12-14-nickname-unique-and-qr-friend-design.md §3.2–§3.4
    - 接口契约:docs/api/users.md(昵称可用性)
"""

import logging

from redis.exceptions import RedisError

from moderation.text_check import find_blocked_word

from . import nickname_bloom
from .models import Profile

MAX_LENGTH = 20

logger = logging.getLogger(__name__)


def nickname_problem(value: str) -> str | None:
    """检查昵称格式,返回原因码。

    参数说明:
        value: 已 strip 的昵称。

    返回参数:
        ``too_short`` / ``too_long`` / ``invalid_char`` / ``blocked_word`` / ``None``。

    使用示例:
        ``nickname_problem("小明") is None``(见 ``users/nicknames.py::availability``)

    备注信息:
        只做「格式」判断,不查库;违禁词表来自 ``moderation.text_check``,
        与 ``ProfileUpdateSerializer.validate_nickname`` 共用同一份。
    """
    if not value:
        return "too_short"
    if len(value) > MAX_LENGTH:
        return "too_long"
    if any(ord(ch) < 32 for ch in value):
        return "invalid_char"
    if find_blocked_word(value):
        return "blocked_word"
    return None


def availability(nickname: str, *, viewer) -> dict:
    """判定一个昵称对 ``viewer`` 是否可用。

    参数说明:
        nickname: 用户输入的昵称(可能带首尾空白)。
        viewer: 当前登录用户;自己的当前昵称不算被占用。

    返回参数:
        ``{"nickname", "available", "reason", "degraded"}``,字段口径见
        ``docs/api/users.md`` 的昵称可用性一节。

    使用示例:
        ``availability("小明", viewer=request.user)``(见 ``users/views.py`` 的
        ``nickname_available``)

    备注信息:
        ``degraded=True`` 表示布隆过滤器不可信、结果来自数据库直查 —— 结果仍然正确,
        但客户端不应展示「可用」绿勾(降级期不做乐观暗示)。
        **过滤器说「有」时一律回查数据库**:假阳性只允许表现为「多查一次 DB」,
        绝不允许表现为「昵称被误判为不可用」。
        Redis 抛 ``RedisError``(挂掉 / 超时 / 连不上)与哨兵键缺失同一条降级路径:
        回查 DB 并标 ``degraded=True``,绝不 500。
    """
    value = (nickname or "").strip()
    problem = nickname_problem(value)
    if problem is not None:
        return {"nickname": value, "available": False, "reason": problem, "degraded": False}

    occupancy = Profile.objects.filter(nickname=value).exclude(user=viewer)

    # Redis 挂掉 / 连接超时也必须走 DB 兜底(降级是「慢但正确」,不是 500)。
    # 过滤器说「一定没被占用」才允许跳过 DB;其余一切情况(含 Redis 异常)都回查。
    bloom_ready = False
    bloom_miss = False
    try:
        bloom_ready = nickname_bloom.is_ready()
        if bloom_ready:
            bloom_miss = not nickname_bloom.exists(value)
    except RedisError:
        logger.warning("昵称布隆过滤器不可用,本次走数据库兜底 nickname=%s", value)
        bloom_ready = False
        bloom_miss = False

    if not bloom_ready:
        taken = occupancy.exists()
        return {"nickname": value, "available": not taken,
                "reason": "taken" if taken else None, "degraded": True}

    if bloom_miss:
        # 无假阴性 ⇒ 一定没人用,连 DB 都不用查
        return {"nickname": value, "available": True, "reason": None, "degraded": False}

    taken = occupancy.exists()
    return {"nickname": value, "available": not taken,
            "reason": "taken" if taken else None, "degraded": False}
