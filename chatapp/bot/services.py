"""bot 的服务层:Redis 键、模型健康判定与「在线」集合。

这一层是**唯一**读写 bot 那几个 Redis 键的地方(键名见设计稿 §7.3)。别处(``users.presence``)
只按名字读 ``bot:online``,不 import 本模块 —— 依赖方向是 ``bot → users``,反过来不允许。

设计要点:
    1. **在线 = 模型可用**(v2 决策):``online = BOT_ENABLED ∧ 配置启用 ∧ 探针 ok ∧ 熔断未打开``,
       再由探针任务把「当前在线的 bot 账号 id」写进 ``bot:online``;``users.presence`` 只做
       集合成员判断,App / Web 零改动;
    2. **抗抖动**:探针失败**连续 3 次**才把 ``bot:llm:ok`` 置 0(单次抖动不该让 bot 闪下线);
    3. **一律吞异常**:Redis 抖动只记日志并返回保守值(不可用 / 空集合),不让 bot 的
       状态把业务请求拖垮;
    4. ``bot:uids`` 用**整体重建**而不是增量增删:绑定与退休都很低频,重建一次一条查询,
       比读-改-写更不容易丢数据。

注意事项:
    ``bot:uids`` / ``bot:online`` 存的是**bot 账号 id**(``u{id}`` 里的 id),不是 binding id。
    键名是跨模块契约:``users.presence`` 里有一份同名常量,改名字要两处一起改。

关联文档:
    - 设计与决策:docs/superpowers/specs/2026-12-03-emotion-bot-design.md(§0.1、§7.3)

文件信息:
    文件名称          bot/services.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:模型健康与在线集合
"""

import logging

from django.conf import settings
from django.core.cache import cache

from config import metrics

from .models import BotBinding, BotModelConfig

logger = logging.getLogger(__name__)

# --- Redis 键(跨模块契约,改名字要同步 users/presence.py 的 BOT_ONLINE_KEY)---
BOT_UIDS_KEY = "bot:uids"
BOT_ENABLED_KEY = "bot:enabled"
BOT_ONLINE_KEY = "bot:online"

# 探针结果 TTL 与「连续失败几次才判死」
PROBE_OK_TTL = 180
PROBE_FAIL_TTL = 600
PROBE_FAIL_THRESHOLD = 3
# 熔断时长(秒):打开期间不回复、bot 显示离线
BREAKER_TTL = 300
# 在线集合的 TTL:探针每 60 秒刷新一次,给 3 倍余量
ONLINE_TTL = 180


def probe_ok_key(config_id: int) -> str:
    """探针成功标记的键。

    参数说明:
        config_id: ``BotModelConfig`` 主键。

    返回参数:
        形如 ``bot:llm:ok:3`` 的键名。

    使用示例:
        ``cache.get(probe_ok_key(config.pk))``(见本模块 ``llm_available``)

    备注信息:
        值是 ``1`` / ``0``;键不存在等同于「还没探过」,按不可用处理。
    """
    return f"bot:llm:ok:{config_id}"


def probe_fail_key(config_id: int) -> str:
    """探针连续失败计数的键。

    参数说明:
        config_id: ``BotModelConfig`` 主键。

    返回参数:
        形如 ``bot:llm:fail:3`` 的键名。

    使用示例:
        ``cache.incr(probe_fail_key(config.pk))``(见本模块 ``record_probe``)

    备注信息:
        成功一次就清零 —— 抗抖动要的是「连续」失败,不是「累计」失败。
    """
    return f"bot:llm:fail:{config_id}"


def breaker_key(config_id: int) -> str:
    """熔断标记的键。

    参数说明:
        config_id: ``BotModelConfig`` 主键。

    返回参数:
        形如 ``bot:cb:3`` 的键名。

    使用示例:
        ``cache.get(breaker_key(config.pk))``(见本模块 ``breaker_open``)

    备注信息:
        值存在即表示熔断打开(5 分钟自动过期,不需要显式关闭)。
    """
    return f"bot:cb:{config_id}"


def globally_enabled() -> bool:
    """判断 bot 总开关是否打开(配置与环境变量取与)。

    返回参数:
        True 表示允许触发任何轮次。

    使用示例:
        ``if not globally_enabled(): return``(见 ``handle_turn`` 入口)

    备注信息:
        ``BOT_ENABLED=1`` 是发版级开关;Redis ``bot:enabled=0`` 是**不用发版的止血**,
        两者都开才算开。Redis 读失败时按「配置说什么就是什么」处理,不因抖动停服。
    """
    if not getattr(settings, "BOT_ENABLED", False):
        return False
    try:
        value = cache.get(BOT_ENABLED_KEY)
    except Exception:  # noqa: BLE001  Redis 抖动不能把 bot 判死
        logger.warning("读取 bot:enabled 失败,按配置值继续", exc_info=True)
        return True
    return str(value) != "0"


def default_config():
    """取默认的模型配置。

    返回参数:
        ``BotModelConfig`` 实例;没有默认配置时返回 ``None``。

    使用示例:
        ``config = default_config(); if config is None: ...``(见 ``probe_llm``)

    备注信息:
        优先 ``is_default=True``;一条都没有默认时退而取最近更新且启用的一条,
        避免「忘了点设默认」导致 bot 直接不可用。
    """
    config = BotModelConfig.objects.filter(is_default=True).order_by("-updated_at").first()
    if config is not None:
        return config
    return BotModelConfig.objects.filter(enabled=True).order_by("-updated_at").first()


def record_probe(config_id: int, ok: bool) -> bool:
    """记一次探针结果,并返回「现在算不算可用」。

    参数说明:
        config_id: ``BotModelConfig`` 主键。
        ok: 本次探测是否成功。

    返回参数:
        True 表示模型现在可用(``bot:llm:ok`` 为 1 且熔断未打开)。

    使用示例:
        ``available = record_probe(config.pk, ok)``(见 ``bot/tasks.py``)

    备注信息:
        失败要**连续** ``PROBE_FAIL_THRESHOLD`` 次才置 0:免费代理偶发超时不该让 bot
        闪一下线。Redis 不可用时返回 False(宁可显示离线,也不假装能回消息)。
    """
    try:
        if ok:
            cache.set(probe_ok_key(config_id), 1, PROBE_OK_TTL)
            cache.delete(probe_fail_key(config_id))
            return not breaker_open(config_id)
        fails = cache.get(probe_fail_key(config_id)) or 0
        fails = int(fails) + 1
        cache.set(probe_fail_key(config_id), fails, PROBE_FAIL_TTL)
        if fails >= PROBE_FAIL_THRESHOLD:
            cache.set(probe_ok_key(config_id), 0, PROBE_OK_TTL)
            return False
        # 还没到阈值:保持上一次的结论,不因为一次失败就翻脸
        return str(cache.get(probe_ok_key(config_id))) == "1"
    except Exception:  # noqa: BLE001
        logger.warning("记录探针结果失败 config=%s", config_id, exc_info=True)
        return False


def llm_available(config) -> bool:
    """判断某个模型配置现在是否可用。

    参数说明:
        config: ``BotModelConfig`` 实例;传 ``None`` 时返回 False。

    返回参数:
        True 表示可以调模型。

    使用示例:
        ``if not llm_available(config): turn.status = "deferred"``(见 ``handle_turn``)

    备注信息:
        条件与设计稿 §0.1 一致:总开关打开、配置启用、探针 ok、熔断未打开。
        Redis 读失败按不可用处理。
    """
    if config is None or not getattr(config, "enabled", False):
        return False
    if not globally_enabled():
        return False
    try:
        if breaker_open(config.pk):
            return False
        return str(cache.get(probe_ok_key(config.pk))) == "1"
    except Exception:  # noqa: BLE001
        logger.warning("读取模型健康状态失败 config=%s", getattr(config, "pk", None), exc_info=True)
        return False


def open_breaker(config_id: int) -> None:
    """打开熔断(默认 5 分钟)。

    参数说明:
        config_id: ``BotModelConfig`` 主键。

    返回参数:
        无返回值。

    使用示例:
        ``open_breaker(config.pk)``(见失败率判定处)

    备注信息:
        熔断期间 ``llm_available`` 为 False,轮次进 deferred、bot 显示离线;
        键过期即自动恢复,不需要人工解除。
    """
    try:
        cache.set(breaker_key(config_id), 1, BREAKER_TTL)
    except Exception:  # noqa: BLE001
        logger.warning("打开熔断失败 config=%s", config_id, exc_info=True)


def breaker_open(config_id: int) -> bool:
    """判断熔断是否打开。

    参数说明:
        config_id: ``BotModelConfig`` 主键。

    返回参数:
        True 表示熔断中。

    使用示例:
        ``if breaker_open(config.pk): ...``(见本模块 ``llm_available``)

    备注信息:
        Redis 读失败按「未熔断」处理:熔断是保护,不该因为读不到状态而无限期不回复。
    """
    try:
        return bool(cache.get(breaker_key(config_id)))
    except Exception:  # noqa: BLE001
        logger.warning("读取熔断状态失败 config=%s", config_id, exc_info=True)
        return False


def rebuild_uids() -> list[int]:
    """按库里 active 绑定重建 ``bot:uids``。

    返回参数:
        重建后的 bot 账号 id 列表(升序)。

    使用示例:
        ``rebuild_uids()``(见绑定/退休流程与 ``bot_sync_pairs``)

    备注信息:
        整体重建而不是增量增删:绑定与退休都很低频,一次查询换「不会丢数据」很划算。
        Redis 写失败只记日志 —— 读侧 ``is_bot_user`` 还有一次库兜底。
    """
    uids = list(BotBinding.objects.filter(status=BotBinding.Status.ACTIVE)
                .values_list("instance__user_id", flat=True).distinct().order_by("instance__user_id"))
    try:
        cache.set(BOT_UIDS_KEY, uids, None)
    except Exception:  # noqa: BLE001
        logger.warning("重建 bot:uids 失败", exc_info=True)
    return uids


def bot_uids() -> list[int]:
    """读 ``bot:uids``(已绑定实例的 bot 账号 id)。

    返回参数:
        bot 账号 id 列表;键不存在或 Redis 不可用时返回空列表。

    使用示例:
        ``uids = bot_uids()``(见 ``is_bot_user``)

    备注信息:
        缓存是**加速手段**,不是事实来源:空列表时调用方应回退查库。
    """
    try:
        return list(cache.get(BOT_UIDS_KEY) or [])
    except Exception:  # noqa: BLE001
        logger.warning("读取 bot:uids 失败", exc_info=True)
        return []


def is_bot_user(user_id: int) -> bool:
    """判断某个账号是不是 bot(内部事件分支用)。

    参数说明:
        user_id: 收件账号 id。

    返回参数:
        True 表示是已绑定实例的 bot 账号。

    使用示例:
        ``if is_bot_user(to_user_id): ...``(见 ``notifications/internal.py``)

    备注信息:
        先查缓存;缓存为空(重启后、Redis 抖动、还没重建)时回退一次库查询,
        避免「重启后所有 bot 消息都不触发」这种静默故障。
    """
    if not user_id:
        return False
    if user_id in set(bot_uids()):
        return True
    from .models import BotInstance  # 局部导入:模块级导入会把 models 拉到服务层之前

    return BotInstance.objects.filter(user_id=user_id, retired_at__isnull=True).exists()


def refresh_online() -> list[int]:
    """重算并写入 ``bot:online``。

    返回参数:
        当前算「在线」的 bot 账号 id 列表(不可用时为空)。

    使用示例:
        ``refresh_online()``(见 ``bot/tasks.py`` 的 ``probe_llm``)

    备注信息:
        在线 = 总开关打开 ∧ 默认配置可用;不满足就写空列表 —— bot 全部显示离线,
        用户再发消息不会得到回复(与「离线」语义一致,恢复后不补发)。
    """
    config = default_config()
    online: list[int] = []
    if llm_available(config):
        online = bot_uids() or rebuild_uids()
    try:
        cache.set(BOT_ONLINE_KEY, list(online), ONLINE_TTL)
    except Exception:  # noqa: BLE001
        logger.warning("写入 bot:online 失败", exc_info=True)
    return online


def online_bot_ids() -> set[int]:
    """读 ``bot:online``(给 ``users.presence`` 用)。

    返回参数:
        在线 bot 账号 id 集合;读不到时返回空集合(等于全部离线)。

    使用示例:
        ``ids = online_bot_ids()``(本模块内部与在线状态相关的地方)

    备注信息:
        ``users.presence`` 不 import 本模块,只按同名键读 —— 见本模块模块头说明。
    """
    try:
        return {int(uid) for uid in (cache.get(BOT_ONLINE_KEY) or [])}
    except Exception:  # noqa: BLE001
        logger.warning("读取 bot:online 失败", exc_info=True)
        return set()


def observe_turn(status: str) -> None:
    """记一次轮次结果(只打指标,不写库)。

    参数说明:
        status: 轮次终态或中间态(``sent`` / ``failed`` / ``skipped`` / ``deferred`` 等)。

    返回参数:
        无返回值。

    使用示例:
        ``observe_turn("deferred")``(见 ``handle_turn`` 的各分支)

    备注信息:
        标签基数固定(状态枚举),不拼 binding id。
    """
    metrics.BOT_TURNS.labels(status=status).inc()
