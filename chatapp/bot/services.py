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
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§0.1、§7.3)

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
    2026-12-06        shiliu153          感情 bot P3:主动消息的当天计数与静默时段
    2026-12-22        shiliu153          搭子扩展 P0:增强总开关(全局 ∧ 按绑定灰度)
"""

import json
import logging
import os
import uuid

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


def agent_enabled(binding) -> bool:
    """判断这个绑定的「搭子增强」是否启用(全局总开关 ∧ 按绑定灰度)。

    参数说明:
        binding: ``BotBinding`` 实例(用到 ``agent_enabled`` 字段)。

    返回参数:
        True 表示增强路径启用;默认(全局或绑定任一关)为 False。

    使用示例:
        ``budget = TurnBudget.for_binding(binding)``(见 ``bot/agent/state.py``)

    备注信息:
        两处都必须开才是灰度语义:``BOT_AGENT_ENABLED`` 是发版级总闸(默认关),
        ``BotBinding.agent_enabled`` 是单绑定的灰度旗(默认关)。P0 关着时行为与今天等价,
        以后的检索 / 工具也只在这两处都开时才进入。
    """
    if not bool(getattr(settings, "BOT_AGENT_ENABLED", False)):
        return False
    return bool(getattr(binding, "agent_enabled", False))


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
    try:
        from . import routing

        config = routing.primary_config(routing.PURPOSE_CHAT)
    except Exception:  # noqa: BLE001 服务层不因路由模块异常阻断在线状态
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


# --- 待处理消息与轮次互斥(设计稿 §5.3 / §7.3)---
# 这几样必须用原生 Redis 列表/原子操作:Django 的 cache 抽象没有 RPUSH/LPOP,
# 也不保证 SETNX 语义。DB 序号与 cache 一致(``settings.REDIS_URL``),所以同一个 Redis 实例。
PENDING_TTL = 3600          # 待处理消息最多留 1 小时
DEDUPE_TTL = 24 * 3600      # 事件幂等窗口
TICK_TTL = 10               # 去抖:同一 binding 只排一次轮次
LOCK_TTL = 90               # 轮次串行锁(模型超时 30s + 发送重试余量)
MAX_PENDING_PER_TURN = 20   # 一轮最多合并多少条连发消息


def pending_key(binding_id: int) -> str:
    """待处理消息列表的键。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        形如 ``bot:pending:7`` 的键名。

    使用示例:
        ``push_pending(binding.id, payload)``(本模块)

    备注信息:
        按 binding 分列表而不是按用户:一个用户对多个 bot 是并行的,锁与合并都要按 binding 分。
    """
    return f"bot:pending:{binding_id}"


def dedupe_key(msg_id) -> str:
    """事件幂等键。

    参数说明:
        msg_id: imserver 的消息 id。

    返回参数:
        形如 ``bot:dedupe:12345`` 的键名。

    使用示例:
        ``mark_seen(msg_id)``(本模块)

    备注信息:
        imserver 重投或人工重放同一个 ``msg_id`` 时,这里会挡住第二次。
    """
    return f"bot:dedupe:{msg_id}"


def tick_key(binding_id: int) -> str:
    """去抖键。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        形如 ``bot:tick:7`` 的键名。

    使用示例:
        ``claim_tick(binding.id)``(见 ``bot/internal.py``)

    备注信息:
        只有抢到 tick 的请求才排任务,连发的三条消息因此合成一轮。
    """
    return f"bot:tick:{binding_id}"


def lock_key(binding_id: int) -> str:
    """轮次串行锁的键。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        形如 ``bot:lock:7`` 的键名。

    使用示例:
        ``token = acquire_lock(binding.id)``(见 ``handle_turn``)

    备注信息:
        值是随机 token,释放时比对 —— 防止「锁过期后被别人拿到,自己却把别人的锁删了」。
    """
    return f"bot:lock:{binding_id}"


def _redis_client():
    """建一个原生 Redis 客户端(失败返回 ``None``)。"""
    import redis  # 局部导入:只有列表操作需要它,模块级导入会拖慢冷启动

    try:
        return redis.Redis.from_url(settings.REDIS_URL, socket_timeout=2, decode_responses=True)
    except Exception:  # noqa: BLE001
        logger.warning("连接 Redis 失败(bot 列表操作)", exc_info=True)
        return None


def push_pending(binding_id: int, payload: dict) -> int:
    """把一条用户消息追加到待处理列表。

    参数说明:
        binding_id: ``BotBinding`` 主键。
        payload: 要入队的消息字典(``msg_id`` / ``text`` / ``kind`` / ``at``)。

    返回参数:
        入队后列表长度;Redis 不可用时返回 0。

    使用示例:
        ``push_pending(binding.id, {"msg_id": 1, "text": "在吗", "kind": "text"})``

    备注信息:
        列表带 TTL:worker 挂了也不会留下永久积压,用户再发一条就会重新建列表。
    """
    client = _redis_client()
    if client is None:
        return 0
    try:
        length = client.rpush(pending_key(binding_id), json.dumps(payload, ensure_ascii=False))
        client.expire(pending_key(binding_id), PENDING_TTL)
        return int(length)
    except Exception:  # noqa: BLE001
        logger.warning("入队待处理消息失败 binding=%s", binding_id, exc_info=True)
        return 0
    finally:
        client.close()


def pop_pending(binding_id: int, limit: int = MAX_PENDING_PER_TURN) -> list[dict]:
    """取走该 binding 的待处理消息(最多 ``limit`` 条)。

    参数说明:
        binding_id: ``BotBinding`` 主键。
        limit: 一次最多取多少条。

    返回参数:
        消息字典列表(按入队顺序);Redis 不可用或列表为空时返回空列表。

    使用示例:
        ``items = pop_pending(binding.id)``(见 ``handle_turn``)

    备注信息:
        用 ``LPOP key count`` 一次取走,天然按 FIFO;超过 ``limit`` 的留在列表里,
        由 ``pending_count`` 在 ``handle_turn`` 收尾时发现并补排一轮。
    """
    client = _redis_client()
    if client is None:
        return []
    try:
        raw = client.lpop(pending_key(binding_id), limit)
    except Exception:  # noqa: BLE001
        logger.warning("取出待处理消息失败 binding=%s", binding_id, exc_info=True)
        return []
    finally:
        client.close()
    if not raw:
        return []
    items = raw if isinstance(raw, list) else [raw]
    result = []
    for item in items:
        try:
            result.append(json.loads(item))
        except ValueError:
            logger.warning("待处理消息不是合法 JSON,binding=%s", binding_id)
    return result


def pending_count(binding_id: int, *, on_error: int = 0) -> int:
    """看一眼待处理列表里还剩几条(只数不取)。

    参数说明:
        binding_id: ``BotBinding`` 主键。
        on_error: 读取失败的返回值，主动问候用负数表示无法确认。

    返回参数:
        列表长度，列表不存在时返回 0，Redis 不可用时返回 on_error。

    使用示例:
        ``if pending_count(binding.id) and claim_tick(binding.id): ...``
        (见 ``handle_turn`` 的收尾)

    备注信息:
        ``handle_turn`` 收尾判断「还有没有积压」**只能用这个**,不能拿 ``bot:tick`` 当判据:
        该轮开头刚 ``release_tick`` 把键删掉,收尾再抢必然成功,于是每 1.2 秒空排一轮、
        永不停止(2026-12-07 本机联调实测:20 秒内 ``handle_turn`` 从 80 涨到 112)。
        只数不取:并发轮次可能正往同一个列表里追加,这里不改变任何状态。
        Redis 抖时返回 0 = 不补排:积压留在列表里,用户下一条消息会重新触发一轮。
    """
    client = _redis_client()
    if client is None:
        return on_error
    try:
        return int(client.llen(pending_key(binding_id)) or 0)
    except Exception:  # noqa: BLE001
        logger.warning("统计待处理消息失败 binding=%s", binding_id, exc_info=True)
        return on_error
    finally:
        client.close()


def mark_seen(msg_id) -> bool:
    """标记事件已处理(SETNX 语义)。

    参数说明:
        msg_id: imserver 的消息 id。

    返回参数:
        True 表示第一次见到(可以继续处理);False 表示重复事件。

    使用示例:
        ``if not mark_seen(msg_id): return "duplicate"``(见 ``bot/internal.py``)

    备注信息:
        Redis 不可用时返回 True:宁可多处理一次,也不要因为缓存抖动把所有消息都丢掉。
    """
    try:
        return bool(cache.add(dedupe_key(msg_id), 1, DEDUPE_TTL))
    except Exception:  # noqa: BLE001
        logger.warning("事件去重失败 msg_id=%s", msg_id, exc_info=True)
        return True


def claim_tick(binding_id: int) -> bool:
    """抢去抖标记。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        True 表示抢到(应该排一轮);False 表示已经有人在等。

    使用示例:
        ``if claim_tick(binding.id): handle_turn.delay(binding.id, countdown=...)``

    备注信息:
        键 10 秒过期:即使任务没排上(worker 挂了),10 秒后新的消息还能再触发。
        **它是「已经排了一轮」的标记,不是「还有积压」的信号**:判断积压看 ``pending_count``。
    """
    try:
        return bool(cache.add(tick_key(binding_id), 1, TICK_TTL))
    except Exception:  # noqa: BLE001
        logger.warning("抢去抖标记失败 binding=%s", binding_id, exc_info=True)
        return False


def release_tick(binding_id: int) -> None:
    """释放去抖标记(轮次开始时调用)。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        无返回值。

    使用示例:
        ``release_tick(binding.id)``(见 ``handle_turn``)

    备注信息:
        删掉之后本轮收尾**不能**靠再抢一次来判断「还有没有新消息」:键刚被自己删掉,
        再抢必然成功。收尾要先看 ``pending_count``,见 ``handle_turn``。
    """
    try:
        cache.delete(tick_key(binding_id))
    except Exception:  # noqa: BLE001
        logger.warning("释放去抖标记失败 binding=%s", binding_id, exc_info=True)


def acquire_lock(binding_id: int) -> str:
    """抢轮次串行锁。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        抢到返回 token 字符串;没抢到(有并发轮次)返回空串。

    使用示例:
        ``token = acquire_lock(binding.id); if not token: return "busy"``

    备注信息:
        TTL 90 秒自愈:进程崩溃也不会把某个 binding 永久锁死。
    """
    token = uuid.uuid4().hex
    ttl = max(1, int(getattr(settings, "BOT_TURN_LEASE_SECONDS", LOCK_TTL)))
    try:
        if cache.add(lock_key(binding_id), token, ttl):
            return token
    except Exception:  # noqa: BLE001
        logger.warning("抢轮次锁失败 binding=%s", binding_id, exc_info=True)
    return ""


def proactive_idle(binding_id: int, token: str) -> bool:
    """仅允许还持有轮次锁且能确认没有待处理消息的主动问候。

    参数说明:
        binding_id: 当前绑定主键。
        token: 生成前取得的锁令牌。
    """
    try:
        return bool(token and cache.get(lock_key(binding_id)) == token
                    and pending_count(binding_id, on_error=-1) == 0)
    except Exception:  # noqa: BLE001  无法验证时放弃本次问候
        logger.warning("主动问候无法确认轮次状态 binding=%s", binding_id)
        return False


def release_lock(binding_id: int, token: str) -> None:
    """释放轮次锁(只删自己那把)。

    参数说明:
        binding_id: ``BotBinding`` 主键。
        token: ``acquire_lock`` 返回的 token。

    返回参数:
        无返回值。

    使用示例:
        ``release_lock(binding.id, token)``(见 ``handle_turn`` 的 finally)

    备注信息:
        比对 token 再删:锁过期后可能已被别的轮次拿到,直接 delete 会误删别人的锁。
    """
    try:
        if str(cache.get(lock_key(binding_id)) or "") == token:
            cache.delete(lock_key(binding_id))
    except Exception:  # noqa: BLE001
        logger.warning("释放轮次锁失败 binding=%s", binding_id, exc_info=True)


# --- 情绪阶梯与兜底提示的频率限制(设计稿 §5.6 / §7.3)---
MOOD_TTL = 7 * 24 * 3600        # 情绪值跨会话保留一周:它不是易失状态,而是「这段关系的气压」
HINT_TTL = 6 * 3600             # 非文本兜底提示:同一 binding 6 小时内只发一次


def mood_key(binding_id: int) -> str:
    """情绪值的键。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        形如 ``bot:mood:7`` 的键名。

    使用示例:
        ``cache.get(mood_key(binding.id))``(见本模块 ``load_mood``)

    备注信息:
        Redis 是快路径、库是事实来源:两个都写,读时优先 Redis,Redis 挂了回退库值,
        不至于把情绪打回 5 分(那会让 bot 突然变成「温柔客服」)。
    """
    return f"bot:mood:{binding_id}"


def hint_key(binding_id: int) -> str:
    """非文本兜底提示的限频键。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        形如 ``bot:hint:7`` 的键名。

    使用示例:
        ``if should_send_hint(binding.id): ...``(见 ``bot/tasks.py`` 的 ``handle_turn``)

    备注信息:
        用户连发十张图时只该得到一句「我看不了图片」,而不是十句 —— 限频在这里,不在文案里。
    """
    return f"bot:hint:{binding_id}"


def should_send_hint(binding_id: int) -> bool:
    """判断这次能不能发非文本兜底提示(SETNX 语义)。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        True 表示这个窗口内还没发过,可以发。

    使用示例:
        ``if should_send_hint(binding.pk): send(...)``

    备注信息:
        Redis 不可用时返回 True:宁可多发一句,也不要让用户发了图片之后一点回音都没有。
    """
    try:
        return bool(cache.add(hint_key(binding_id), 1, HINT_TTL))
    except Exception:  # noqa: BLE001
        logger.warning("兜底提示限频失败 binding=%s", binding_id, exc_info=True)
        return True


PROBE_COUNT_TTL = 24 * 3600     # 破甲试探的计数窗口:反复试探才降级


def probe_count_key(binding_id: int) -> str:
    """破甲试探次数的键。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        形如 ``bot:probe:7`` 的键名。

    使用示例:
        ``cache.get(probe_count_key(binding.id))``(见本模块 ``bump_probe_count``)

    备注信息:
        只记次数、不记内容:内容在 ``BotProbeEvent``(运营抽检用),计数只影响回复策略。
    """
    return f"bot:probe:{binding_id}"


def bump_probe_count(binding_id: int) -> int:
    """把该 binding 的试探次数 +1,返回本次是第几次。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        本次的序号(从 1 开始);Redis 不可用时返回 1(按第一次处理,不提前降级)。

    使用示例:
        ``attempt = bump_probe_count(binding.pk)``(见 ``bot/tasks.py`` 的 ``_respond``)

    备注信息:
        24 小时窗口自动过期:昨天试探过的人今天重新问一次,还是按第一次处理。
        用原生 Redis 的 ``INCR`` 而不是 ``cache.incr``:Django 的缓存默认用 pickle 序列化,
        ``incr`` 会在这个值上抛「不是整数」,于是每次都被当成第一次,降级永远不触发。
    """
    client = _redis_client()
    if client is None:
        return 1
    key = probe_count_key(binding_id)
    try:
        value = int(client.incr(key))
        client.expire(key, PROBE_COUNT_TTL)
        return value
    except Exception:  # noqa: BLE001
        logger.warning("破甲计数失败 binding=%s", binding_id, exc_info=True)
        return 1
    finally:
        client.close()


def load_mood(binding) -> int:
    """取当前情绪值(Redis 优先,回退库值)。

    参数说明:
        binding: ``BotBinding`` 实例。

    返回参数:
        0–10 的整数;读不到时用库里那个值。

    使用示例:
        ``mood = load_mood(binding)``(见 ``bot/agent/prompts.py`` 的 ``persona_block``)

    备注信息:
        prompt 里直接读 ``binding.mood``;本函数给「需要先刷新」的地方用(例如写回前的对比)。
    """
    try:
        cached = cache.get(mood_key(binding.pk))
    except Exception:  # noqa: BLE001
        cached = None
    if cached is None:
        return int(binding.mood or 5)
    try:
        return max(0, min(10, int(cached)))
    except (TypeError, ValueError):
        return int(binding.mood or 5)


def store_mood(binding, mood: int) -> None:
    """写回情绪值(Redis + 库),越界值夹到 0–10。

    参数说明:
        binding: ``BotBinding`` 实例。
        mood: 模型给的 0–10 情绪值。

    返回参数:
        无返回值。

    使用示例:
        ``store_mood(binding, parsed_mood)``(见 ``bot/tasks.py`` 的 ``_respond``)

    备注信息:
        库里的那份是给人的(运维抽审能看出这段对话的情绪走向),Redis 那份是给下一轮 prompt 的;
        两者不一致时以 Redis 为准,它更新。
    """
    value = max(0, min(10, int(mood)))
    try:
        cache.set(mood_key(binding.pk), value, MOOD_TTL)
    except Exception:  # noqa: BLE001
        logger.warning("写入情绪值失败 binding=%s", binding.pk, exc_info=True)
    binding.mood = value
    binding.save(update_fields=["mood", "updated_at"])


def timezone_localdate():
    """取本地时区的今天(记账的「天」按用户所在时区算)。

    返回参数:
        ``datetime.date``。

    使用示例:
        ``today = timezone_localdate()``(见本模块 ``record_usage``)

    备注信息:
        独立成函数而不是散落调用 ``timezone.localdate``:换时区口径只改一处。
    """
    from django.utils import timezone

    return timezone.localdate()


def _cost_micros(prompt_tokens: int, completion_tokens: int) -> int:
    """按当前配置的千 token 单价换算成本(元百万分之一)。

    参数说明:
        prompt_tokens: 输入 token 数。
        completion_tokens: 输出 token 数。

    返回参数:
        成本微单位整数;未配置单价时为 0。
    """
    price_in = float(getattr(settings, "BOT_PRICE_INPUT_PER_1K", 0) or 0)
    price_out = float(getattr(settings, "BOT_PRICE_OUTPUT_PER_1K", 0) or 0)
    # 分/千 token → 元的百万分之一:tokens/1000 * price(分) / 100(分→元) * 1e6
    return int((int(prompt_tokens or 0) / 1000.0 * price_in
                + int(completion_tokens or 0) / 1000.0 * price_out) * 10_000)


def _is_eval_child() -> bool:
    """当前是否运行在评测隔离子进程里(评测与用户业务分账,不写用户用量表)。

    返回参数:
        True 表示 ``BOT_EVAL_CHILD=1`` 的评测子进程。
    """
    return os.environ.get("BOT_EVAL_CHILD") == "1"


def record_usage(instance, prompt_tokens: int, completion_tokens: int,
                 failures: int = 0, *, failed_calls: int = 0,
                 unknown_usage_calls: int = 0, switch_calls: int = 0) -> None:
    """按天按实例累加用量与成本(v2 不设额度,只记账)。

    参数说明:
        instance: ``BotInstance`` 实例。
        prompt_tokens: 本轮输入 token。
        completion_tokens: 本轮输出 token。
        failures: 本轮算不算一次失败(0 / 1)。
        failed_calls: 本轮失败的模型调用次数(只计入失败调用列)。
        unknown_usage_calls: 上游未返回用量的调用次数。
        switch_calls: 主备切换调用次数(主备路由上线后使用)。

    返回参数:
        无返回值。

    使用示例:
        ``record_usage(binding.instance, result.prompt_tokens, result.completion_tokens)``

    备注信息:
        成本按 ``BOT_PRICE_*_PER_1K``(单位:分)换算成**元的百万分之一**(``cost_micros``),
        两个价格默认 0 —— 免费模型不记成本,只记 token;要看钱时运营再填单价。
        ``get_or_create`` + ``F()`` 自增:并发两轮同时写同一天不会互相覆盖。
    """
    from django.db.models import F

    from .models import BotUsageDaily

    if _is_eval_child():
        return
    today = timezone_localdate()
    cost_micros = _cost_micros(prompt_tokens, completion_tokens)
    failed_calls = max(0, int(failed_calls or 0))
    unknown_usage_calls = max(0, int(unknown_usage_calls or 0))
    switch_calls = max(0, int(switch_calls or 0))
    try:
        row = BotUsageDaily.objects.filter(date=today, instance=instance).first()
        if row is None:
            row = BotUsageDaily.objects.create(
                date=today, instance=instance, turns=1,
                prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                failures=failures, cost_micros=cost_micros,
                failed_calls=failed_calls, unknown_usage_calls=unknown_usage_calls,
                switch_calls=switch_calls,
            )
            return
        BotUsageDaily.objects.filter(pk=row.pk).update(
            turns=F("turns") + 1,
            prompt_tokens=F("prompt_tokens") + prompt_tokens,
            completion_tokens=F("completion_tokens") + completion_tokens,
            failures=F("failures") + failures,
            failed_calls=F("failed_calls") + failed_calls,
            unknown_usage_calls=F("unknown_usage_calls") + unknown_usage_calls,
            switch_calls=F("switch_calls") + switch_calls,
            cost_micros=F("cost_micros") + cost_micros,
        )
    except Exception:  # noqa: BLE001
        logger.warning("记账失败 instance=%s", getattr(instance, "pk", None), exc_info=True)


def record_aux_usage(instance, kind: str, prompt_tokens: int,
                     completion_tokens: int, *, usage_known: bool = True,
                     failed: bool = False) -> None:
    """记录异步记忆抽取 / 会话摘要的辅助模型用量与成本(不增加 turns)。

    参数说明:
        instance: ``BotInstance`` 实例。
        kind: ``extract``(记忆抽取)或 ``summary``(会话摘要)。
        prompt_tokens: 输入 token 数。
        completion_tokens: 输出 token 数。
        usage_known: 上游是否返回了用量;False 计入「未返回用量调用」。
        failed: 本次辅助调用是否失败。

    返回参数:
        无返回值。
    """
    from django.db.models import F

    from .models import BotUsageDaily

    if kind not in ("extract", "summary") or _is_eval_child():
        return
    today = timezone_localdate()
    prompt_value = int(prompt_tokens or 0)
    completion_value = int(completion_tokens or 0)
    cost_micros = _cost_micros(prompt_value, completion_value)
    failed_value = 1 if failed else 0
    unknown_value = 0 if usage_known else 1
    fields = {
        f"{kind}_prompt_tokens": prompt_value,
        f"{kind}_completion_tokens": completion_value,
    }
    try:
        row = BotUsageDaily.objects.filter(date=today, instance=instance).first()
        if row is None:
            BotUsageDaily.objects.create(
                date=today, instance=instance, turns=0,
                aux_cost_micros=cost_micros, failed_calls=failed_value,
                unknown_usage_calls=unknown_value, **fields)
            return
        update = {"aux_cost_micros": F("aux_cost_micros") + cost_micros,
                  "failed_calls": F("failed_calls") + failed_value,
                  "unknown_usage_calls": F("unknown_usage_calls") + unknown_value}
        for name, value in fields.items():
            update[name] = F(name) + value
        BotUsageDaily.objects.filter(pk=row.pk).update(**update)
    except Exception:  # noqa: BLE001
        logger.warning("辅助记账失败 instance=%s kind=%s",
                       getattr(instance, "pk", None), kind, exc_info=True)


def record_call_counters(instance, *, failed_calls: int = 0,
                         unknown_usage_calls: int = 0, switch_calls: int = 0) -> None:
    """按尝试增量记录失败 / 未返回用量 / 主备切换的模型调用计数(不增加 turns)。

    参数说明:
        instance: ``BotInstance`` 实例。
        failed_calls: 本次尝试新增的失败模型调用数。
        unknown_usage_calls: 本次尝试新增的上游未返回用量的调用数。
        switch_calls: 本次尝试新增的主备切换调用数。

    返回参数:
        无返回值。

    备注信息:
        失败或暂不可用的轮次可能永远到不了发送记账;在每次尝试收尾时按增量写,
        成功发送后的 ``record_usage`` 不再重复传这些计数。
    """
    from django.db.models import F

    from .models import BotUsageDaily

    failed_value = max(0, int(failed_calls or 0))
    unknown_value = max(0, int(unknown_usage_calls or 0))
    switch_value = max(0, int(switch_calls or 0))
    if (failed_value + unknown_value + switch_value) <= 0 or _is_eval_child():
        return
    today = timezone_localdate()
    try:
        row = BotUsageDaily.objects.filter(date=today, instance=instance).first()
        if row is None:
            BotUsageDaily.objects.create(
                date=today, instance=instance, turns=0,
                failed_calls=failed_value, unknown_usage_calls=unknown_value,
                switch_calls=switch_value)
            return
        BotUsageDaily.objects.filter(pk=row.pk).update(
            failed_calls=F("failed_calls") + failed_value,
            unknown_usage_calls=F("unknown_usage_calls") + unknown_value,
            switch_calls=F("switch_calls") + switch_value)
    except Exception:  # noqa: BLE001
        logger.warning("调用计数记账失败 instance=%s",
                       getattr(instance, "pk", None), exc_info=True)


# --- 主动消息:每天上限的计数与静默时段(设计稿 §5.9)---
# 计数放 Redis 而不是新建 MySQL 表:它只服务「今天还能不能发」这一个判断,
# 属于易失状态,丢了最多是多发一条,不值得占一张表与一次迁移。
PROACTIVE_COUNT_TTL = 26 * 3600     # 26 小时:跨过零点后仍能读到「今天已经发过几条」


def proactive_count_key(binding_id: int, day=None) -> str:
    """主动消息当天计数的键。

    参数说明:
        binding_id: ``BotBinding`` 主键。
        day: 记账用的日期;``None`` 取本地时区的今天。

    返回参数:
        形如 ``bot:proactive:7:20261206`` 的键名。

    使用示例:
        ``key = proactive_count_key(binding.pk)``(见本模块 ``proactive_count_today``)

    备注信息:
        按本地时区分天:同一个 binding 的「今天」与用户看到的日期必须一致,
        所以日期一段取 ``timezone_localdate()`` 而不是 UTC。
        这个键走**原生 Redis 客户端**(不经 ``cache``):``cache`` 会给键名加
        ``chatapp:<版本>:`` 前缀,而这里要求键名与设计稿写的一致,
        运维用 ``redis-cli --scan --pattern 'bot:proactive:*'`` 就能直接看到。
    """
    moment = day or timezone_localdate()
    return f"bot:proactive:{binding_id}:{moment.strftime('%Y%m%d')}"


def proactive_count_today(binding_id: int) -> int:
    """读该 binding 今天已经发了几条主动消息(只读)。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        条数;没发过或 Redis 不可用时返回 0。

    使用示例:
        ``sent = proactive_count_today(binding.pk)``(见 ``bot_proactive_checkin --dry-run``)

    备注信息:
        读失败返回 0 而不是「已满」:计数只是限频,读不到时宁可多发一条,
        也不要让排查命令把所有人显示成「已达上限」。
        必须与 ``bump_proactive_count`` 用同一条通道(原生客户端):``cache`` 会加前缀与版本号,
        两条路各写各的键,计数就永远读到 0 —— 上限形同虚设。
    """
    client = _redis_client()
    if client is None:
        return 0
    try:
        return int(client.get(proactive_count_key(binding_id)) or 0)
    except (Exception, ValueError):  # noqa: BLE001  Redis 抖动不影响判断
        logger.warning("读取主动消息计数失败 binding=%s", binding_id, exc_info=True)
        return 0
    finally:
        client.close()


def bump_proactive_count(binding_id: int) -> int:
    """把该 binding 今天的主动消息计数 +1,返回本次是第几条。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        本次的序号(从 1 开始);Redis 不可用时返回 1。

    使用示例:
        ``bump_proactive_count(binding.pk)``(见 ``bot/tasks.py`` 的 ``_send_proactive``)

    备注信息:
        只有**发出去之后**才加一:发送失败不该占掉当天的额度(下一轮扫描还能再试)。
        用原生 Redis 的 ``INCR`` 而不是 ``cache.incr``:Django 缓存默认用 pickle 序列化,
        ``incr`` 会在这个值上抛「不是整数」,于是每次都从 1 开始,上限永远拦不住。
        每次 ``INCR`` 都重设 TTL:当天最后一条发出后仍然留 26 小时,便于次日排障。
    """
    client = _redis_client()
    if client is None:
        return 1
    key = proactive_count_key(binding_id)
    try:
        value = int(client.incr(key))
        client.expire(key, PROACTIVE_COUNT_TTL)
        return value
    except Exception:  # noqa: BLE001
        logger.warning("主动消息计数失败 binding=%s", binding_id, exc_info=True)
        return 1
    finally:
        client.close()


def quiet_hours_window():
    """解析 ``BOT_QUIET_HOURS``(默认留空 = 没有静默时段,即 24 小时在线)成一对时刻。

    返回参数:
        ``(开始, 结束)`` 两个 ``datetime.time``;格式非法、留空或起止相同时返回 ``None``。

    使用示例:
        ``window = quiet_hours_window()``(见本模块 ``in_quiet_hours``)

    备注信息:
        允许跨零点(如 ``23:00-07:00``):解析不假设开始早于结束,
        判断交给 ``in_quiet_hours``。格式不对时按「没有静默时段」处理并记一条警告 ——
        配置写错不该让主动消息整条链路停摆。
    """
    from datetime import datetime

    raw = str(getattr(settings, "BOT_QUIET_HOURS", "") or "").strip()
    if not raw:
        return None
    parts = [item.strip() for item in raw.split("-")]
    if len(parts) != 2:
        logger.warning("BOT_QUIET_HOURS 格式不对(%s),按没有静默时段处理", raw)
        return None
    try:
        start = datetime.strptime(parts[0], "%H:%M").time()
        end = datetime.strptime(parts[1], "%H:%M").time()
    except ValueError:
        logger.warning("BOT_QUIET_HOURS 格式不对(%s),按没有静默时段处理", raw)
        return None
    if start == end:
        return None
    return start, end


def in_quiet_hours(now=None) -> bool:
    """判断某个时刻是否落在静默时段内。

    参数说明:
        now: 要判断的时刻(带时区);``None`` 取 ``timezone.localtime()``。

    返回参数:
        True 表示此刻不该发主动消息。

    使用示例:
        ``if in_quiet_hours(): return "quiet"``(见 ``bot/tasks.py`` 的 ``evaluate_proactive``)

    备注信息:
        小时判定一律走 ``timezone.localtime()``,不用 UTC:静默时段是给人定的,
        用户看到的「凌晨三点」必须是本地时间。
    """
    window = quiet_hours_window()
    if window is None:
        return False
    start, end = window
    from django.utils import timezone

    current = (timezone.localtime(now) if now is not None else timezone.localtime()).time()
    if start < end:
        return start <= current < end
    # 跨零点:23:00-07:00 命中「>= 23:00」或「< 07:00」
    return current >= start or current < end


def quiet_resume_at(now=None):
    """算出「静默结束、可以发了」的那个时刻。

    参数说明:
        now: 要判断的时刻(带时区);``None`` 取 ``timezone.localtime()``。

    返回参数:
        静默结束的带时区 ``datetime``;此刻不在静默时段时返回 ``None``。

    使用示例:
        ``resume = quiet_resume_at()``(见 ``bot_proactive_checkin --dry-run`` 的打印)

    备注信息:
        **只用于打印与日志**:任务本身不按这个时刻排延迟,而是让下一次扫描自然接上 ——
        beat 每 30 分钟扫一次,顺延的语义由「这次跳过、下次再来」实现,
        不额外维护一批定时器(那会让「顺延」变成第二套状态)。
        跨零点窗口的深夜那一半,顺延到的是**次日**结束时刻,与「不跨天补发」不冲突:
        前者说的是这一条什么时候能发,后者说的是不补发积压。
    """
    window = quiet_hours_window()
    if window is None:
        return None
    start, end = window
    from datetime import timedelta

    from django.utils import timezone

    current = timezone.localtime(now) if now is not None else timezone.localtime()
    if not in_quiet_hours(now):
        return None
    resume = current.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
    if start > end and current.time() >= start:
        # 跨零点窗口的深夜那一半:结束时刻在明天
        resume += timedelta(days=1)
    return resume
