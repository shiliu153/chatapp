"""bot 的内部事件分支:imserver 的「离线新消息」命中 bot 收件人时该做什么。

为什么走这条路:bot 账号**永远不建立 WS 会话**,所以用户发给 bot 的每条消息都会命中
imserver 的「对端不在线」分支,用现成的 HMAC 内部事件回调 Django。这里只做四件事:
**认出收件人是 bot → 按 msg_id 去重 → 入待处理列表 → 去抖排一轮**,然后立刻 202。

设计要点:
    1. **响应路径零第三方调用**:不调模型、不碰 Qdrant,只写 Redis 与排任务;
    2. **去重两层**:事件层 ``bot:dedupe:{msg_id}``(24h)、轮次层 ``BotTurn.user_msg_id`` 唯一;
    3. **连发合并**:同一 binding 只有抢到 ``bot:tick`` 的那条消息才排任务,其余只入列表;
    4. **非文本也算事件**:图片/语音进来时 imserver 已经把预览替换成 ``[图片]`` / ``[语音]``,
       这里标成 ``non_text`` 入队,由轮次决定「按规则不回 + 频率受限的兜底提示」。

注意事项:
    这个模块由 ``notifications/internal.py`` 调用(不新增路径),所以它**不处理验签** ——
    验签在调用方,失败在那里就 401 了。

关联文档:
    - 事件契约:docs/ops/push.md
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§3.2、§5.1)

文件信息:
    文件名称          bot/internal.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:内部事件分支
"""

import logging

from django.conf import settings
from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone

from config import metrics

from . import services
from .models import BotBinding, BotInboundEvent
from .tasks import handle_turn

logger = logging.getLogger(__name__)

# imserver 把非文本消息的预览替换成这些占位符(见 docs/ops/push.md)
NON_TEXT_MARKERS = ("[图片]", "[语音]", "[视频]", "[文件]", "[位置]", "[表情]")


class InboundStorageError(RuntimeError):
    """入站事件无法写入 MySQL 时抛给入口,由视图返回可识别的 503。"""


def _wake(binding_id: int) -> None:
    """提交后尝试用 Redis 去抖唤醒;失败留给数据库扫描找回。"""
    try:
        if not services.claim_tick(binding_id):
            return
        countdown = max(0.0, float(getattr(settings, "BOT_DEBOUNCE_MS", 1200)) / 1000.0)
        handle_turn.apply_async(args=[binding_id], countdown=countdown)
    except Exception:  # noqa: BLE001  排队失败不影响已落库事件
        logger.warning("bot 入站唤醒失败 binding=%s", binding_id, exc_info=True)


def is_bot_recipient(user_id: int) -> bool:
    """判断收件账号是不是已绑定实例的 bot。

    参数说明:
        user_id: 收件账号 id。

    返回参数:
        True 表示这条事件该走 bot 分支。

    使用示例:
        ``if bot_internal.is_bot_recipient(payload["to_user_id"]): ...``
        (见 ``notifications/internal.py`` 的 ``new_message``)

    备注信息:
        直接复用 ``services.is_bot_user``:先查 ``bot:uids``,缓存为空时回退一次库查询,
        避免「重启后 bot 收不到任何消息」这种静默故障。
    """
    return services.is_bot_user(user_id)


def kind_of(text: str) -> str:
    """判断这条消息是文本还是非文本。

    参数说明:
        text: 事件里的预览文本(imserver 已把非文本替换成占位符)。

    返回参数:
        ``text`` 或 ``non_text``。

    使用示例:
        ``kind = kind_of(payload["preview"])``(见 ``handle_new_message``)

    备注信息:
        事件载荷里没有 ``kind`` 字段(只有预览文本),所以这里按占位符判定;
        整条预览就是一个占位符才算非文本,避免把「他发了一张[图片]给我看」误判。
    """
    return "non_text" if str(text or "").strip() in NON_TEXT_MARKERS else "text"


def handle_new_message(payload: dict) -> str:
    """处理一条命中 bot 收件人的离线事件。

    参数说明:
        payload: ``notifications/internal.py`` 解析出来的事件字典,
            用到 ``to_user_id`` / ``from_user_id`` / ``preview`` / ``dedupe_key``。

    返回参数:
        ``accepted``(已入队)/ ``duplicate``(重复事件)/ ``ignored``(不是可处理的 bot 消息)。

    使用示例:
        ``result = handle_new_message(payload)``(见 ``notifications/internal.py``)

    备注信息:
        202 只代表「入队了」,不代表会回复:模型不可用时轮次会进 deferred,
        bot 在会话列表里显示离线,恢复后不补发。
    """
    to_user_id = int(payload["to_user_id"])
    from_user_id = int(payload["from_user_id"])
    binding = (BotBinding.objects.filter(instance__user_id=to_user_id,
                                         status=BotBinding.Status.ACTIVE)
               .select_related("instance").first())
    if binding is None or not services.globally_enabled():
        metrics.BOT_EVENTS.labels(result="ignored").inc()
        return "ignored"
    raw_key = str(payload.get("dedupe_key") or "").strip()
    if not raw_key or len(raw_key) > 64:
        logger.info("bot 事件丢弃:消息 id 非法 binding=%s", binding.pk)
        metrics.BOT_EVENTS.labels(result="ignored").inc()
        return "ignored"
    im_msg_id = raw_key
    text = str(payload.get("preview") or "")[:int(getattr(settings, "BOT_MAX_INPUT_CHARS", 2000))]
    kind = kind_of(text)
    result = "accepted"
    try:
        with transaction.atomic():
            locked = (BotBinding.objects.select_for_update()
                      .filter(pk=binding.pk, status=BotBinding.Status.ACTIVE).first())
            if locked is None:
                metrics.BOT_EVENTS.labels(result="ignored").inc()
                return "ignored"
            if BotInboundEvent.objects.filter(im_msg_id=im_msg_id).exists():
                metrics.BOT_EVENTS.labels(result="duplicate").inc()
                return "duplicate"
            last = (BotInboundEvent.objects.filter(binding=locked)
                    .aggregate(last=Max("arrival_seq"))["last"] or 0)
            owner_matches = int(locked.user_id) == from_user_id
            event = BotInboundEvent.objects.create(
                im_msg_id=im_msg_id, binding=locked, from_user_id=from_user_id,
                arrival_seq=int(last) + 1, kind=kind,
                text=text if owner_matches else "",
                status=(BotInboundEvent.Status.PENDING if owner_matches
                        else BotInboundEvent.Status.DROPPED),
                drop_reason="" if owner_matches else "sender_mismatch",
            )
            if not owner_matches:
                result = "dropped"
                logger.info("bot 事件丢弃:发送人不属于当前绑定 binding=%s msg_id=%s",
                            locked.pk, im_msg_id)
            else:
                transaction.on_commit(lambda: _wake(locked.pk))
    except IntegrityError:
        metrics.BOT_EVENTS.labels(result="duplicate").inc()
        return "duplicate"
    except DatabaseError as exc:
        logger.error("bot 入站事件落库失败 binding=%s msg_id=%s", binding.pk, im_msg_id,
                     exc_info=True)
        raise InboundStorageError("入站事件落库失败") from exc
    metrics.BOT_EVENTS.labels(result=result).inc()
    return result
