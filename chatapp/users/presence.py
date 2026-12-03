"""在线状态(最后活跃):Redis 时间戳,认证请求即刷新。

设计要点:
    不依赖腾讯 IM 的在线状态能力(需付费套餐,且没有「最后活跃时间」)。
    「在线」= 最近 ``ONLINE_WINDOW_SECONDS`` 秒内有过认证请求 —— 客户端 45 秒一次
    心跳,窗口取 2 倍多一点留余量。

    **bot 是例外**:bot 账号永远没有心跳,它的「在线」等于**模型可用**(设计稿 §0.1)。
    bot 的探针任务把当前可用的 bot 账号 id 写进 Redis ``bot:online``,本模块只按名字读
    这个键做集合判断 —— 不 import ``bot``(依赖方向是 bot → users,反过来不允许),
    因此 App / Web 零改动就能看到 bot 的在线点。

注意事项:
    在线状态是**公开信息**,不依赖配对关系,任何登录用户都能查询他人。
    所有读写都吞异常只记日志:presence 是点缀,绝不能拖累业务请求。
"""
import logging
import time
from datetime import datetime, timezone as dt_timezone

from django.core.cache import cache
from django.utils import timezone as dj_timezone

from . import activity

logger = logging.getLogger(__name__)

PRESENCE_TTL_SECONDS = 7 * 24 * 3600   # 最后活跃最多记 7 天,更久视为未知
ONLINE_WINDOW_SECONDS = 120            # 最近 2 分钟内有活动 = 在线(45s 心跳 ×2 + 余量)
PRESENCE_MAX_IDS = 100                 # 单次批量查询上限
# 感情 bot 的在线集合(键名是跨模块契约:与 bot/services.py 的 BOT_ONLINE_KEY 同名)
BOT_ONLINE_KEY = "bot:online"


def _bot_online_ids() -> set[int]:
    """读 bot 的在线集合;读不到就当全部离线。

    返回参数:
        当前算在线的 bot 账号 id 集合。

    使用示例:
        ``bot_ids = _bot_online_ids()``(见本模块 ``get_presence``)

    备注信息:
        值由 ``bot.tasks.probe_llm`` 每 ``BOT_PROBE_INTERVAL`` 秒刷新一次;
        模型不可用时集合为空,于是 bot 显示离线、用户再发消息也不会得到回复。
    """
    try:
        return {int(uid) for uid in (cache.get(BOT_ONLINE_KEY) or [])}
    except Exception:  # noqa: BLE001  presence 不能因为 Redis 抖动报错
        logger.warning("读取 bot:online 失败", exc_info=True)
        return set()


def _key(user_id: int) -> str:
    """拼出该用户的在线状态缓存键。

    参数说明:
        user_id: 账号 id。

    返回参数:
        Redis 键名。

    使用示例:
        ``cache.set(_key(user_id), int(time.time()), timeout=PRESENCE_TTL_SECONDS)``(见本模块 ``touch``)

    备注信息:
        键名不带缓存前缀(直连 ``cache`` 的默认序列化),批量读用 ``cache.get_many``。
    """
    return f"presence:{user_id}"


def touch(user_id: int) -> None:
    """记一次活跃;失败只记日志 —— presence 是点缀,绝不拖累业务请求。

    参数说明:
        user_id: 账号 id。

    返回参数:
        无返回值。

    使用示例:
        ``touch(user.id)``(见 ``accounts/authentication.py`` 的认证钩子)

    备注信息:
        这是全项目**唯一**「有认证请求」的证据点(认证通过即调它),因此日活 / 活跃时段的
        记录也接在这里(见 ``users.activity``):口径天然一致,不必再改 ``authentication.py``。
        Redis 写入失败只记 warning;``activity.touch`` 内部自己吞异常,这里不再包一层。
    """
    try:
        cache.set(_key(user_id), int(time.time()), timeout=PRESENCE_TTL_SECONDS)
    except Exception:
        logger.warning("presence 写入失败 user_id=%s", user_id, exc_info=True)
    # activity.touch 内部自己吞异常,这里不需要再包一层
    activity.touch(user_id)


def clear(user_id: int) -> None:
    """注销账号时抹掉在线痕迹;失败只记日志。

    参数说明:
        user_id: 账号 id。

    返回参数:
        无返回值。

    使用示例:
        ``presence.clear(user_id)``(见 ``users/services.py`` 的 ``delete_account``)

    备注信息:
        在事务提交后的清理回调里调用:删号前先清在线状态,避免「人已注销但仍显示在线」。
    """
    try:
        cache.delete(_key(user_id))
    except Exception:
        logger.warning("presence 清理失败 user_id=%s", user_id, exc_info=True)


def get_presence(user_ids: list[int]) -> dict[int, dict]:
    """批量查:{user_id: {"online": bool, "last_active_at": iso|None}}。

    参数说明:
        user_ids: 待查询的账号 id 列表。

    返回参数:
        以账号 id 为键的在线状态字典;每个 id 都有条目。

    使用示例:
        ``data = get_presence(visible)``(见 ``users/views.py`` 的 ``presence_status``)

    备注信息:
        无记录 / Redis 不可用 → online=False、last_active_at=None(前端不显示)。
        一次 ``cache.get_many`` 读全部键,不做逐条查询。
        bot 账号的 ``online`` 由 ``bot:online`` 集合覆盖(模型可用即在线),且
        ``last_active_at`` 恒为 None —— bot 没有「最后活跃」这回事。
    """
    now_ts = int(time.time())
    result = {uid: {"online": False, "last_active_at": None} for uid in user_ids}
    bot_ids = _bot_online_ids()
    try:
        values = cache.get_many([_key(uid) for uid in user_ids])
    except Exception:
        logger.warning("presence 查询失败", exc_info=True)
        values = {}
    for uid in user_ids:
        if uid in bot_ids:
            # bot 的在线是「模型可用」,与心跳无关,优先于下面的时间戳判断
            result[uid] = {"online": True, "last_active_at": None}
            continue
        ts = values.get(_key(uid))
        if ts is None:
            continue
        ts = int(ts)
        result[uid] = {
            "online": now_ts - ts <= ONLINE_WINDOW_SECONDS,
            "last_active_at": _iso(ts),
        }
    return result


def _iso(ts: int) -> str:
    """本地时区 ISO(+08:00),前端 DateTime.parse 直接可用。"""
    return dj_timezone.localtime(
        datetime.fromtimestamp(ts, tz=dt_timezone.utc)).isoformat()
