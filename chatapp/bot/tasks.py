"""bot 的 Celery 任务入口。

设计要点:
    1. **所有第三方调用都在这里**(模型、以后的 Qdrant):响应路径只入队,不等结果;
    2. 任务参数只传 id(``binding_id`` / ``config_id`` / ``turn_id``),任务体内自己查库 ——
       与 ``im/tasks.py`` 同一条纪律;
    3. 队列归属由 ``CELERY_TASK_ROUTES`` 的 ``bot.tasks.*`` 通配决定(``bot`` 队列),
       新增任务不必回去改路由表。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§8.3)

文件信息:
    文件名称          bot/tasks.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:模型健康探针
    2026-12-06        shiliu153          感情 bot P1:记忆抽取、会话摘要与空闲会话
    2026-12-06        shiliu153          感情 bot P3:主动消息(扫描 / 生成 / 发送)
    2026-12-06        shiliu153          回填 BotTurn.bot_msg_id(发送响应里取消息 id)
    2026-12-06        shiliu153          对话原文保留期:过期打码(prune_turns)
    2026-12-11        shiliu153          记忆清空待办任务(bot_memory_purge)
    2026-12-12        shiliu153          记忆开关覆盖跨会话摘要:关掉就不生成、不注入(S9)
    2026-12-22        shiliu153          搭子扩展 P0:生成部分交给轮次编排器、记忆版本复查与预算
    2026-12-22        shiliu153          搭子扩展 P1:知识版本快照、发送前复查与索引清理任务
    2026-12-22        shiliu153          搭子扩展 P2:工具运行记录保留期清理(prune_tool_runs)
    2026-12-22        shiliu153          LangGraph 迁移 Task 9:生成交给 run_turn,抽取 / 摘要 / 主动消息改结构化链
"""

import hashlib
import logging
import time
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.db.models.functions import Now
from django.utils import timezone

from config import metrics
from im import tasks as im_tasks

from . import (delivery, knowledge, memory, preferences, purge, recovery, revisions,
               routing, safety, selection, services, trace as turn_trace)
from .agent import chains
from .agent import prompts as agent_prompts
from .agent import tools as agent_tools
from .agent.graph import run_turn
from .agent.models import probe_chat_model
from .agent.nodes.context import recent_summaries
from .agent.nodes.finalize import commit_check
from .agent.prompts import parse_bubbles as _parse_bubbles
from .agent.state import DEFERRED, FAILED, FINAL, TurnBudget
from .failures import FailureCode, TRANSIENT_CODES
from .models import (BotBinding, BotCrisisEvent, BotEmbeddingConfig, BotInboundEvent,
                     BotMemoryPurge, BotModelConfig, BotSession, BotToolRegistryState,
                     BotToolRun, BotTurn, BotTurnDelivery)

logger = logging.getLogger(__name__)

# 绑定/解绑这类「必须做成」的副作用:失败就退避重试,别让用户看到「绑定成功但发不出消息」
RETRY_POLICY = dict(autoretry_for=(Exception,), retry_backoff=True, retry_jitter=True,
                    max_retries=3)


@shared_task
def probe_llm(config_id: int | None = None) -> str:
    """探一次模型健康,写 Redis 并刷新「在线」集合。

    参数说明:
        config_id: 要探测的 ``BotModelConfig`` 主键;为空时取默认配置。

    返回参数:
        ``ok``(可用)/ ``down``(不可用)/ ``no-config``(库里还没有模型配置)。

    使用示例:
        ``probe_llm.delay()``(见 ``CELERY_BEAT_SCHEDULE`` 与 ``bot_probe_llm`` 命令)

    备注信息:
        探针**不消耗对话额度**;连续失败 3 次才判不可用(见 ``services.record_probe``)。
        无论结果如何都会重算 ``bot:online``,否则模型恢复后 bot 仍然显示离线。
    """
    if config_id is None:
        targets = routing.probe_targets()
    else:
        config = BotModelConfig.objects.filter(pk=config_id).first()
        targets = [config] if config is not None else []
    if not targets:
        logger.info("模型健康探针跳过:还没有 BotModelConfig")
        return "no-config"
    recovered = False
    for config in targets:
        was_available = services.llm_available(config)
        ok, reason = probe_chat_model(config)
        metrics.BOT_PROBE.labels(result="ok" if ok else "fail").inc()
        available = services.record_probe(config.pk, ok)
        if available and not was_available:
            recovered = True
        if not ok:
            logger.warning("模型探针失败 config=%s model=%s reason=%s",
                           config.pk, config.chat_model, reason)
    services.refresh_online()
    if recovered:
        # 0 → 1:模型刚恢复只提早唤醒到期轮次;不早于 next_retry_at / Retry-After。
        for bot_uid in services.bot_uids():
            try:
                resume_deferred.apply_async(args=[bot_uid])
            except Exception:  # noqa: BLE001  周期扫描仍会接管
                logger.warning("模型恢复唤醒入队失败 bot=%s", bot_uid, exc_info=True)
    return "ok" if services.llm_available(targets[0]) else "down"


@shared_task
def probe_embedding(config_id: int | None = None) -> str:
    """探一次 embedding 服务是否可用(运营页「测试连接」的实现)。

    参数说明:
        config_id: ``BotEmbeddingConfig`` 主键;为空时取默认且启用的那条。

    返回参数:
        ``ok`` / ``down`` / ``no-config`` / ``dim-mismatch``。

    使用示例:
        ``probe_embedding.delay(config.pk)``(见 ``bot/ops_views.py`` 的
        ``bot_embedding_test``)

    备注信息:
        embedding 调用只发生在 Celery 任务里(响应路径不碰第三方);返回向量长度与
        ``dimensions`` 不符判 ``dim-mismatch`` —— 维度配错会让后续集合与检索全部失败。
    """
    config = (BotEmbeddingConfig.objects.filter(pk=config_id).first() if config_id
              else BotEmbeddingConfig.objects.filter(is_default=True, enabled=True).first())
    if config is None:
        return "no-config"
    try:
        from .agent.models import build_embeddings

        vector = build_embeddings(config).embed_query("ping")
    except Exception as exc:  # noqa: BLE001  探针失败只记类型,不把密钥/地址打进日志
        logger.warning("embedding 探针失败 config=%s err=%s", config.pk, type(exc).__name__)
        return "down"
    got = len(vector or [])
    want = int(config.dimensions or 0)
    if got != want:
        logger.warning("embedding 探针维度不符 config=%s got=%s want=%s", config.pk, got, want)
        return "dim-mismatch"
    return "ok"


@shared_task(**RETRY_POLICY)
def open_binding(binding_id: int) -> str:
    """绑定后的兜底:确保 IM 账号与配对,开第一段会话,发开场白。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        ``ok``(已完成)/ ``skipped``(绑定不存在或已结束)。

    使用示例:
        ``open_binding.delay(binding.id)``(见 ``bot/views.py`` 的 ``bind`` 的 ``on_commit``)

    备注信息:
        ``/bind`` 已经**同步**做完 ``ensure_account`` 与 ``pair_add``(失败要回滚),
        这里只兜底重试 + 发开场白,所以重复执行是安全的:开场白只在
        ``last_bot_msg_at`` 为空时发一次。开场白不写 ``BotTurn`` —— 它不是用户触发的一轮,
        硬塞一个假 ``user_msg_id`` 会撞上唯一约束。
    """
    binding = (BotBinding.objects.select_related("instance__user", "instance__persona", "user")
               .filter(pk=binding_id, status=BotBinding.Status.ACTIVE).first())
    if binding is None:
        return "skipped"

    bot_user_id = binding.instance.user_id
    if not im_tasks.ensure_account_now(bot_user_id):
        raise RuntimeError("IM 账号创建失败")
    if not im_tasks.pair_add_now(binding.user_id, bot_user_id):
        raise RuntimeError("IM 配对失败")

    session = (BotSession.objects.filter(binding=binding, seq=1).first()
               or BotSession.objects.create(binding=binding, seq=1))
    if binding.last_bot_msg_at is not None:
        return "ok"

    persona = binding.instance.persona
    greetings = [str(item) for item in (persona.first_mes or []) if str(item).strip()]
    if not greetings:
        return "ok"
    created = binding.created_at or timezone.now()
    seed = selection.seed_for(binding.user_id, timezone.localdate(created), persona.slug)
    text = greetings[seed % len(greetings)]
    if im_tasks.send_text_to_user_now(bot_user_id, binding.user_id, text):
        binding.last_bot_msg_at = timezone.now()
        binding.save(update_fields=["last_bot_msg_at", "updated_at"])
        session.turn_count = session.turn_count + 1
        session.save(update_fields=["turn_count"])
        return "ok"
    raise RuntimeError("开场白发送失败")


@shared_task(**RETRY_POLICY)
def close_binding(binding_id: int) -> str:
    """解绑后的清理:移除 IM 配对(幂等)。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        ``ok``(已处理)/ ``skipped``(绑定不存在)。

    使用示例:
        ``close_binding.delay(binding.id)``(见 ``bot/views.py`` 的 ``unbind``)

    备注信息:
        只动 IM 侧的 ``im_pair``;绑定行本身由调用方在事务里改状态,两者分开是因为
        IM 调用可能重试,而数据库状态必须当场落定(用户点了「结束」就该立刻结束)。
    """
    binding = BotBinding.objects.select_related("instance").filter(pk=binding_id).first()
    if binding is None:
        return "skipped"
    if not im_tasks.pair_remove_now(binding.user_id, binding.instance.user_id):
        raise RuntimeError("IM 解除配对失败")
    return "ok"


MAX_TURNS_PER_SESSION = 40   # 一段会话最多多少轮,超了开新的(避免上下文无限长)
# 打字延迟:首条前 min(4s, 25ms × 字数 + 300ms),后续气泡间隔 400–1000ms(设计稿 §5.6)
FIRST_BUBBLE_BASE = 0.3
FIRST_BUBBLE_PER_CHAR = 0.025
FIRST_BUBBLE_CAP = 4.0
BUBBLE_GAP_STEPS = (0.4, 0.6, 0.8, 1.0)
SEND_ATTEMPTS = 3            # 发送失败在任务内重试 3 次(指数退避),仍失败记 failed
# 非文本消息的兜底提示(每 binding 6 小时一条,限频在 services.should_send_hint)
NON_TEXT_HINT = "我这边暂时看不了图片和语音,你打字跟我说说?"
# 恢复补发时的延迟措辞(设计稿 §5.8):说得越久没回,越要交代一句
LATE_NOTES = ((30, ""), (6 * 60, "刚在忙,现在才看到。"), (24 * 60, "刚看到,不好意思。"))

# --- 记忆抽取(设计稿 §6.3):一次独立的低温度调用,输出严格 JSON ---
EXTRACT_MAX_ITEMS = 3           # 单轮最多收几条
EXTRACT_MIN_CONFIDENCE = 0.6    # 低于它就当模型在猜
EXTRACT_MIN_SALIENCE = 2        # 1 分的记忆活不过一周,不值得占 prompt
EXTRACT_MIN_PINNED_SALIENCE = 5 # 用户明确说「记住」时强制拉满
# 明确要求记住 / 忘掉的措辞:只认这两种,避免「你还记得我名字吗」把无关记忆置顶
REMEMBER_CUES = ("记住", "别忘")
FORGET_CUES = ("忘掉", "忘记", "别记着", "不要记")

# --- 会话摘要(设计稿 §6.5)---
SUMMARY_MAX_CHARS = 400         # 目标 120–200 字,留余量给模型的「话多」
SUMMARY_TRANSCRIPT_CHARS = 6000 # 太长的会话只喂前 6000 字(摘要不是全文压缩)


def _sleep(seconds: float) -> None:
    """睡一会儿(打字延迟与退避都走它)。

    参数说明:
        seconds: 秒数;负数按 0 处理。

    返回参数:
        无返回值。

    使用示例:
        ``_sleep(_typing_delay(text))``(见 ``_send_bubbles``)

    备注信息:
        单独包一层是为了让用例把 ``bot.tasks._sleep`` 换掉 —— 否则每条用例都要真等几秒,
        而「等几秒」本身不是被测对象。
    """
    time.sleep(max(0.0, float(seconds)))


def _typing_delay(text: str) -> float:
    """按字数算首条气泡前的「正在打字」时长。

    参数说明:
        text: 气泡正文。

    返回参数:
        秒数,上限 ``FIRST_BUBBLE_CAP``。

    使用示例:
        ``_sleep(_typing_delay(bubble))``

    备注信息:
        25ms/字近似「手打」的节奏;封顶 4 秒是因为再久就像卡住了。
    """
    return min(FIRST_BUBBLE_CAP, FIRST_BUBBLE_BASE + FIRST_BUBBLE_PER_CHAR * len(text))


def _bubble_gap(index: int) -> float:
    """第 ``index`` 条气泡之后的间隔。

    参数说明:
        index: 气泡序号(从 0 开始)。

    返回参数:
        秒数。

    使用示例:
        ``_sleep(_bubble_gap(0))``(见 ``_send_bubbles``)

    备注信息:
        固定档位而不是随机数:同一段回复在用例里可复现,排障时也解释得清。
    """
    return BUBBLE_GAP_STEPS[index % len(BUBBLE_GAP_STEPS)]


def _typing_refresh_due(started: float) -> bool:
    """判断「正在输入」是否已经过期,需要在首条气泡前补打一次。

    参数说明:
        started: 上一次打 typing 的 ``time.monotonic()`` 时刻。

    返回参数:
        True 表示该补打一次。

    使用示例:
        ``if _typing_refresh_due(typing_started): ...``(见 ``_respond``)

    备注信息:
        判据取 ``BOT_DEBOUNCE_MS``:连发本来就在这个窗口里并成一轮,生成也按同一量级估。
        单独包一层是为了让用例直接把「生成很慢」stub 出来,不必真等几秒。
    """
    window = float(getattr(settings, "BOT_DEBOUNCE_MS", 1200)) / 1000.0
    return (time.monotonic() - started) > window


def _open_session(binding) -> BotSession:
    """取当前会话,必要时开一段新的。

    参数说明:
        binding: ``BotBinding`` 实例。

    返回参数:
        可以继续追加轮次的 ``BotSession``。

    备注信息:
        两个切换条件:距上一轮超过 ``BOT_SESSION_GAP_MIN`` 分钟,或本段已经
        ``MAX_TURNS_PER_SESSION`` 轮。旧会话打上 ``ended_at``(摘要由 P1 的
        ``summarize_session`` 补),新会话 ``seq`` 递增。
    """
    last = BotSession.objects.filter(binding=binding).order_by("-seq").first()
    now = timezone.now()
    if last is None:
        return BotSession.objects.create(binding=binding, seq=1)
    gap = timedelta(minutes=int(getattr(settings, "BOT_SESSION_GAP_MIN", 360)))
    last_turn = BotTurn.objects.filter(binding=binding).order_by("-created_at").first()
    too_old = last_turn is not None and (now - last_turn.created_at) > gap
    if last.ended_at is None and not too_old and last.turn_count < MAX_TURNS_PER_SESSION:
        return last
    if last.ended_at is None:
        last.ended_at = now
        last.save(update_fields=["ended_at"])
        # 会话关掉就排摘要:下一次开场要带上「之前聊过什么」(设计稿 §6.5)
        summarize_session.apply_async(args=[last.pk])
    return BotSession.objects.create(binding=binding, seq=last.seq + 1)


def _late_note(minutes: int) -> str:
    """按延迟时长取一句开场交代(恢复补发用)。

    参数说明:
        minutes: 这条轮次等了多久(分钟)。

    返回参数:
        要拼在第一条气泡前的短句;不需要交代时返回空串。

    使用示例:
        ``prefix = _late_note(180)``(见 ``resume_deferred``)

    备注信息:
        超过 ``BOT_DEFER_MAX_HOURS`` 的轮次根本不会走到这里(直接过期),所以只有三档。
    """
    for limit, note in LATE_NOTES:
        if minutes < limit:
            return note
    return ""


def _last_msg_id(msg_ids: list[int]) -> int | None:
    """取一组气泡里**最后一条**的消息 id(轮次要回填的那个)。

    参数说明:
        msg_ids: ``_send_bubbles`` 收集到的 id,按发送顺序排列,可能为空。

    返回参数:
        最后一条气泡的 id;一条 id 都没有(没发出去,或 imserver 没回 id)时返回 ``None``。

    使用示例:
        ``_finish(turn, BotTurn.Status.SENT, bot_text=joined, bot_msg_id=_last_msg_id(msg_ids))``

    备注信息:
        **多条气泡时以最后一条为准**:用户眼里这段回复的落点是最后那句,``BotTurn.bot_text``
        存的也是合并后的全文(``"\\n".join``),两者对齐才不会出现「文本是三条、id 指第一条」。
        缺 id 时留空而不是猜一个:``bot_msg_id`` 只用来把轮次对回 imserver 里真实存在的消息,
        猜错了比空着更糟。
    """
    return msg_ids[-1] if msg_ids else None


def _user_msg_id(value) -> int:
    """把 IM 消息 ID 转成 ``BotTurn.user_msg_id`` 的整数(非数字键稳定哈希)。

    参数说明:
        value: 上游消息 ID(通常为十进制数字字符串)。

    返回参数:
        63 位正整数;同一输入永远得到同一个值。
    """
    text = str(value or "").strip()
    if text.isdigit() and 0 < int(text) < (1 << 63):
        return int(text)
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return (int.from_bytes(digest[:8], "big") & ((1 << 63) - 1)) or 1


#: 恢复次数耗尽且会话仍有效 / 无新回复时的唯一固定提示(按绑定限频一次)。
RETRY_EXHAUSTED_HINT = "刚才这条没处理成功，我还在，你可以再发一次。"


def _confirmed_msg_ids(turn: BotTurn) -> list[int]:
    """返回已确认且有 IM 消息 ID 的气泡 id(按序号)。"""
    return [int(row.im_msg_id) for row in delivery.confirmed_rows(turn)
            if row.im_msg_id is not None]


def _mark_terminal(turn: BotTurn, token: str | None, status: str, **fields) -> bool:
    """条件写终态并同步内存对象;失去所有权返回 False。"""
    if not recovery.mark_terminal(turn.pk, token, status, **fields):
        return False
    turn.status = status
    for key, value in fields.items():
        if not hasattr(value, "resolve_expression"):
            setattr(turn, key, value)
    turn.claim_token = None
    turn.lease_until = None
    if fields.get("next_retry_at") is None:
        turn.next_retry_at = None
    return True


def _record_usage_once(binding, turn: BotTurn) -> None:
    """按轮次去重记一次用量。"""
    if BotTurn.objects.filter(pk=turn.pk, usage_recorded=False).update(usage_recorded=True):
        turn.usage_recorded = True
        services.record_usage(binding.instance, turn.prompt_tokens,
                              turn.completion_tokens)


def _schedule_memory_once(turn: BotTurn) -> None:
    """按轮次去重排一次记忆抽取。"""
    if BotTurn.objects.filter(pk=turn.pk, memory_scheduled=False).update(memory_scheduled=True):
        turn.memory_scheduled = True
        _schedule_memory(turn)


def _finalize_after_delivery(binding, turn: BotTurn, token: str | None, *,
                             mood: int | None = None) -> str:
    """所有气泡确认后写终态并补做尚未完成的统计 / 记忆调度。"""
    confirmed = delivery.confirmed_texts(turn)
    joined = "\n".join(confirmed)
    msg_ids = _confirmed_msg_ids(turn)
    guard_reason = str(turn.skip_reason or "") if str(
        turn.skip_reason or "") in ("crisis", "probe") else ""
    status = BotTurn.Status.SKIPPED if guard_reason else BotTurn.Status.SENT
    fields = {
        "bot_text": joined, "bot_msg_id": _last_msg_id(msg_ids), "error": "",
        "next_retry_at": None, "skip_reason": guard_reason,
    }
    if not guard_reason:
        fields.update(partial_sent=False, partial_reason="")
        if not turn.degraded:
            fields.update(failure_code=None, failure_status=None, failure_phase="",
                          failure_at=None)
    if not _mark_terminal(turn, token, status, **fields):
        return "lost"
    now = timezone.now()
    if mood is not None and not guard_reason:
        services.store_mood(binding, mood)
    BotBinding.objects.filter(pk=binding.pk).update(last_bot_msg_at=now, updated_at=now)
    if guard_reason:
        services.observe_turn("skipped")
        return "skipped"
    _record_usage_once(binding, turn)
    if confirmed:
        _schedule_memory_once(turn)
    services.observe_turn("degraded" if turn.degraded else "sent")
    return "sent"


def _finalize_partial(binding, turn: BotTurn, token: str | None, reason: str) -> str:
    """部分气泡已发送后失效:保留已发事实、取消剩余并标注原因。"""
    rows = delivery.deliveries(turn)
    delivery.cancel_rows([row for row in rows if row.status != BotTurnDelivery.Status.SENT],
                         reason)
    confirmed = delivery.confirmed_texts(turn)
    msg_ids = _confirmed_msg_ids(turn)
    fields = {
        "bot_text": "\n".join(confirmed), "bot_msg_id": _last_msg_id(msg_ids),
        "partial_sent": True, "partial_reason": reason, "skip_reason": reason,
        "failure_code": FailureCode.PARTIAL_DELIVERY.value, "failure_phase": "delivery",
        "failure_status": None, "failure_at": timezone.now(), "error": reason,
        "next_retry_at": None,
    }
    if not _mark_terminal(turn, token, BotTurn.Status.FAILED, **fields):
        return "lost"
    if reason == "unbound":
        BotBinding.objects.filter(pk=binding.pk).update(
            status=BotBinding.Status.CLOSED, updated_at=timezone.now())
    _record_usage_once(binding, turn)
    if confirmed:
        _schedule_memory_once(turn)
    services.observe_turn("partial")
    return "failed"


def _schedule_delivery_retry(binding, turn: BotTurn, token: str | None,
                             reason: str) -> str:
    """IM 投递失败只排投递恢复,不重新调用模型 / 检索 / 工具。"""
    count = int(turn.delivery_retry_count or 0)
    max_deliveries = int(getattr(settings, "BOT_DELIVERY_MAX_RECOVERIES", 3))
    rows = delivery.deliveries(turn)
    texts = [row.text for row in rows
             if row.status != BotTurnDelivery.Status.CANCELLED]
    confirmed = delivery.confirmed_texts(turn)
    guard_reason = str(turn.skip_reason or "") if str(
        turn.skip_reason or "") in ("crisis", "probe") else ""
    if count >= max_deliveries:
        fields = {
            "failure_code": FailureCode.RETRY_EXHAUSTED.value,
            "failure_phase": "delivery", "failure_status": None,
            "failure_at": timezone.now(), "error": str(reason or "im"),
            "next_retry_at": None, "bot_text": "\n".join(confirmed) if confirmed else "\n".join(texts),
        }
        if confirmed:
            fields.update(partial_sent=True, partial_reason=reason)
        if not _mark_terminal(turn, token, BotTurn.Status.FAILED, **fields):
            return "lost"
        services.observe_turn("failed")
        return "failed"
    delay = delivery.retry_delay_for_delivery(count).total_seconds() + recovery._jitter()
    next_at = timezone.now() + timedelta(seconds=delay)
    expiry = recovery.expiry_for(turn)
    if next_at > expiry:
        ok = _mark_terminal(
            turn, token, BotTurn.Status.SKIPPED, skip_reason="expired",
            failure_code=FailureCode.EXPIRED.value, failure_phase="delivery",
            failure_at=timezone.now(), error=str(reason or "im"), next_retry_at=None)
        return "skipped" if ok else "lost"
    fields = {
        "next_retry_at": next_at, "failure_code": FailureCode.DELIVERY_FAILED.value,
        "failure_phase": "delivery", "failure_status": None, "failure_at": timezone.now(),
        "error": str(reason or "im"), "delivery_retry_count": F("delivery_retry_count") + 1,
        "bot_text": ("\n".join(confirmed) if confirmed else "\n".join(texts)),
        "skip_reason": guard_reason,
    }
    if not _mark_terminal(turn, token, BotTurn.Status.DEFERRED, **fields):
        return "lost"
    turn.delivery_retry_count = count + 1
    services.observe_turn("deferred")
    return "deferred"


def _send_exhausted_hint(binding, turn: BotTurn) -> bool:
    """耗尽后仅在仍有效且无新回复的会话发一次固定提示(按绑定限频)。"""
    fresh = BotBinding.objects.filter(pk=binding.pk, status=BotBinding.Status.ACTIVE).first()
    if fresh is None:
        return False
    newer = (BotTurn.objects.filter(binding_id=binding.pk, created_at__gt=turn.created_at)
             .filter(Q(status=BotTurn.Status.SENT) | Q(partial_sent=True)).exists())
    if newer:
        return False
    ttl = int(getattr(settings, "BOT_RETRY_HINT_TTL", 6 * 3600))
    try:
        if not cache.add(f"bot:retry-hint:{binding.pk}", 1, ttl):
            return False
    except Exception:  # noqa: BLE001  缓存不可用时靠投递记录去重
        logger.warning("恢复耗尽提示限频失败 binding=%s", binding.pk)
    client_id = f"bot-hint-{turn.pk}"
    if BotTurnDelivery.objects.filter(client_msg_id=client_id).exists():
        return False
    existing = delivery.deliveries(turn)
    ordinal = max((row.ordinal for row in existing), default=0) + 1
    row = BotTurnDelivery.objects.create(
        turn=turn, ordinal=ordinal, client_msg_id=client_id,
        text=RETRY_EXHAUSTED_HINT, status=BotTurnDelivery.Status.PENDING,
        memory_revision=int(turn.memory_revision or 0),
        knowledge_version=str(turn.knowledge_version or ""),
        tool_revision=0,
    )
    delivery.mark_attempt(row)
    ok, msg_id = im_tasks.send_text_to_user_now_with_id(
        binding.instance.user_id, binding.user_id, RETRY_EXHAUSTED_HINT,
        client_msg_id=client_id)
    if ok:
        delivery.mark_sent(row, msg_id)
    else:
        delivery.mark_failed(row, "im")
    return ok


def _tool_fallback_bubble(turn_id: int) -> str:
    """已有工具外呼记录但缺结果时的固定失败文案。"""
    rows = BotToolRun.objects.filter(turn_id=turn_id)
    if rows.filter(executor_type="mcp").exists():
        return "这次没能查到可靠的信息，稍后再试试吧。"
    return agent_tools.FALLBACK_NOT_COMPUTED


def _send_delivery_rows(binding, turn: BotTurn, rows: list[BotTurnDelivery], *,
                        token: str | None, can_send=None,
                        guard: bool = False) -> tuple[bool, str, list[int]]:
    """按投递记录逐气泡发送;确认过的跳过,失败从同一条稳定 ID 续发。"""
    bot_user_id = binding.instance.user_id
    for row in rows:
        if row.status not in (BotTurnDelivery.Status.PENDING,
                              BotTurnDelivery.Status.FAILED):
            continue
        if can_send is not None and not can_send():
            turn_trace.record_stage("send", "blocked", ordinal=int(row.ordinal),
                                    reason="stale")
            return False, "stale", _confirmed_msg_ids(turn)
        if token and not recovery.renew_claim(turn.pk, token):
            turn_trace.record_stage("send", "blocked", ordinal=int(row.ordinal),
                                    reason="lease_lost")
            return False, "lease_lost", _confirmed_msg_ids(turn)
        reason = delivery.send_validity(binding, turn, row, guard=guard)
        if reason:
            turn_trace.record_stage("send", "blocked", ordinal=int(row.ordinal),
                                    reason=reason)
            fresh_rows = delivery.deliveries(turn)
            delivery.cancel_rows([item for item in fresh_rows
                                  if item.status != BotTurnDelivery.Status.SENT
                                  and item.ordinal >= row.ordinal], reason)
            return False, reason, _confirmed_msg_ids(turn)
        _sleep(_typing_delay(row.text) if row.ordinal == 1
               else _bubble_gap(row.ordinal - 2))
        for attempt in range(1, SEND_ATTEMPTS + 1):
            if token and not recovery.renew_claim(turn.pk, token):
                turn_trace.record_stage("send", "blocked", ordinal=int(row.ordinal),
                                        reason="lease_lost")
                return False, "lease_lost", _confirmed_msg_ids(turn)
            if can_send is not None and not can_send():
                turn_trace.record_stage("send", "blocked", ordinal=int(row.ordinal),
                                        reason="stale")
                return False, "stale", _confirmed_msg_ids(turn)
            reason = delivery.send_validity(binding, turn, row, guard=guard)
            if reason:
                turn_trace.record_stage("send", "blocked", ordinal=int(row.ordinal),
                                        reason=reason)
                fresh_rows = delivery.deliveries(turn)
                delivery.cancel_rows([item for item in fresh_rows
                                      if item.status != BotTurnDelivery.Status.SENT
                                      and item.ordinal >= row.ordinal], reason)
                return False, reason, _confirmed_msg_ids(turn)
            delivery.mark_attempt(row)
            call_started = time.monotonic()
            ok, msg_id = im_tasks.send_text_to_user_now_with_id(
                bot_user_id, binding.user_id, row.text,
                client_msg_id=row.client_msg_id)
            recorder = turn_trace.current()
            if recorder is not None:
                recorder.record(
                    "send", "ok" if ok else "fail",
                    duration_ms=int((time.monotonic() - call_started) * 1000),
                    ordinal=int(row.ordinal), attempt=int(attempt),
                    reason="" if ok else "im")
            if ok:
                delivery.mark_sent(row, msg_id)
                if recorder is not None:
                    recorder.record("confirm", "ok", ordinal=int(row.ordinal))
                    recorder.flush()
                break
            logger.warning("bot 回复发送失败 binding=%s turn=%s ordinal=%s attempt=%s",
                           binding.pk, turn.pk, row.ordinal, attempt)
            if attempt < SEND_ATTEMPTS:
                _sleep(2.0 ** (attempt - 1))
        else:
            fresh = BotBinding.objects.filter(pk=binding.pk).first()
            reason = ("unbound" if fresh is None
                      or fresh.status != BotBinding.Status.ACTIVE else "im")
            delivery.mark_failed(row, reason)
            turn_trace.record_stage("send", "fail", ordinal=int(row.ordinal),
                                    reason=reason)
            return False, reason, _confirmed_msg_ids(turn)
    return True, "", _confirmed_msg_ids(turn)


def _handle_delivery_result(binding, turn: BotTurn, token: str | None,
                            ok: bool, reason: str, *, mood: int | None = None,
                            guard: bool = False) -> str:
    """统一处理发送结果:成功终态、失效部分发送、IM 失败只续投。"""
    if ok:
        return _finalize_after_delivery(binding, turn, token, mood=mood)
    if reason == "lease_lost":
        return "lost"
    confirmed = delivery.confirmed_rows(turn)
    if reason in ("unbound", "memory_changed", "knowledge_changed", "tools_changed",
                  "stale"):
        if confirmed:
            return _finalize_partial(binding, turn, token, reason)
        rows = delivery.deliveries(turn)
        delivery.cancel_rows([row for row in rows
                              if row.status != BotTurnDelivery.Status.SENT], reason)
        if reason == "unbound":
            guard_reason = str(turn.skip_reason or "")
            if guard and guard_reason in ("crisis", "probe"):
                fields = {
                    "bot_text": "", "error": reason, "skip_reason": guard_reason,
                    "failure_code": FailureCode.UNBOUND.value,
                    "failure_phase": "delivery", "failure_at": timezone.now(),
                    "next_retry_at": None,
                }
                if not _mark_terminal(turn, token, BotTurn.Status.SKIPPED, **fields):
                    return "lost"
                services.observe_turn("skipped")
                return "skipped"
            fields = {
                "bot_text": "", "skip_reason": "unbound", "error": reason,
                "failure_code": FailureCode.UNBOUND.value,
                "failure_phase": "delivery", "failure_at": timezone.now(),
                "next_retry_at": None,
            }
            if not _mark_terminal(turn, token, BotTurn.Status.FAILED, **fields):
                return "lost"
            BotBinding.objects.filter(pk=binding.pk).update(
                status=BotBinding.Status.CLOSED, updated_at=timezone.now())
            services.observe_turn("failed")
            return "failed"
        if reason in ("knowledge_changed",) and not guard:
            # 一条都还没发出时,撤回旧知识后用固定安全回复替代旧正文。
            fallback = knowledge.fallback_reply("stale")
            if not recovery.update_claimed(
                    turn.pk, token, knowledge_version="", bot_text=fallback,
                    degraded=True, failure_code=FailureCode.KNOWLEDGE_CHANGED.value,
                    failure_phase="output", failure_at=timezone.now()):
                return "lost"
            turn.knowledge_version = ""
            turn.degraded = True
            turn.failure_code = FailureCode.KNOWLEDGE_CHANGED.value
            turn.bot_text = fallback
            rows = delivery.append_deliveries(turn, [fallback], binding=binding)
            ok2, reason2, _ids = _send_delivery_rows(binding, turn, rows, token=token)
            if ok2:
                return _finalize_after_delivery(binding, turn, token)
            if reason2 != "knowledge_changed":
                return _handle_delivery_result(binding, turn, token, False, reason2,
                                               guard=guard)
        fields = {
            "bot_text": "", "skip_reason": reason, "error": reason,
            "failure_code": reason, "failure_phase": "delivery",
            "failure_at": timezone.now(), "next_retry_at": None,
        }
        if not _mark_terminal(turn, token, BotTurn.Status.SKIPPED, **fields):
            return "lost"
        services.observe_turn("skipped")
        return "skipped"
    if reason in ("im", "unbound"):
        return _schedule_delivery_retry(binding, turn, token, reason)
    return _schedule_delivery_retry(binding, turn, token, reason or "im")


def _send_bubbles(binding, bubbles: list[str], *, can_send=None) -> tuple[bool, str, list[int]]:
    """按打字节奏把气泡一条条发出去,失败在任务内重试,顺带收集每条的消息 id。

    参数说明:
        binding: ``BotBinding`` 实例(取两端账号 id)。
        bubbles: 要发的气泡列表(已过滤、已截断)。
        can_send: 主动问候在打字等待及每次重试后复核，失效返回 stale。

    返回参数:
        ``(是否全部发出, 失败原因, 消息 id 列表)``;原因是 ``unbound``(已解除绑定)/
        ``im``(IM 侧故障)或空串(成功)。id 列表只含**真的拿到了 id** 的气泡,按发送顺序
        排列(imserver 没回 ``msg_id`` 时那条就不进列表,但发送仍算成功)。

    使用示例:
        ``ok, reason, msg_ids = _send_bubbles(binding, parsed)``(见 ``_respond``)

    备注信息:
        失败分两类:重试后仍失败时**回读库**看绑定是否已结束 —— 结束了就是「用户解绑/拉黑」
        (不重试、置 ``unbound``),没结束就是 IM 侧故障。之所以回读库而不是解析 imserver 的
        40302:im 侧的 helper 对外只回 ``True`` / ``False``(对外永不抛异常那条纪律)。
        id 只来自**发送那一次**的响应,绝不为了拿 id 补发一次(用户会收到两条一样的消息)。
        失败时返回空列表:轮次落 ``failed``,``bot_msg_id`` 按验收口径留空 —— 用户看到的
        「最后一句」根本没送到,记一个已经发出去的 id 只会误导排查。
    """
    bot_user_id = binding.instance.user_id
    msg_ids: list[int] = []
    for index, bubble in enumerate(bubbles):
        _sleep(_typing_delay(bubble) if index == 0 else _bubble_gap(index - 1))
        for attempt in range(1, SEND_ATTEMPTS + 1):
            if can_send is not None and not can_send():
                return False, "stale", []
            ok, msg_id = im_tasks.send_text_to_user_now_with_id(
                bot_user_id, binding.user_id, bubble)
            if ok:
                if msg_id is not None:
                    msg_ids.append(msg_id)
                break
            logger.warning("bot 回复发送失败 binding=%s attempt=%s", binding.pk, attempt)
            if attempt < SEND_ATTEMPTS:
                _sleep(2.0 ** (attempt - 1))
        else:
            fresh = BotBinding.objects.filter(pk=binding.pk).select_related("instance").first()
            if fresh is None or fresh.status != BotBinding.Status.ACTIVE:
                return False, "unbound", []
            return False, "im", []
    return True, "", msg_ids


def _finish(turn: BotTurn, status: str, **fields) -> None:
    """给轮次落终态(顺带刷 ``updated_at``)。

    参数说明:
        turn: 要更新的 ``BotTurn``。
        status: 目标状态(``BotTurn.Status`` 里的值)。
        **fields: 其余要一起写的字段(``bot_text`` / ``skip_reason`` / ``error`` 等)。

    返回参数:
        无返回值。

    使用示例:
        ``_finish(turn, BotTurn.Status.SENT, bot_text="嗯,我在")``

    备注信息:
        只在内存对象上改再 ``save(update_fields=...)``:轮次行是最热的审计记录,
        不做「读-改-写整行」,免得把并发的 token 记账覆盖掉。
    """
    turn.status = status
    for name, value in fields.items():
        setattr(turn, name, value)
    update_fields = ["status", "updated_at", *fields.keys()]
    turn.save(update_fields=update_fields)


def _schedule_memory(turn: BotTurn) -> None:
    """回复发出后把「记忆抽取」排进队列。

    参数说明:
        turn: 刚发出去的 ``BotTurn``。

    返回参数:
        无返回值。

    使用示例:
        ``_schedule_memory(turn)``(见 ``_respond``)

    备注信息:
        ``memory_enabled`` 一次判两个开关(``BOT_MEMORY_ENABLED`` ∧ 用户没关),
        关着时**一次抽取都不排** —— 「零写入零检索」这条口径的写侧入口就是这里。
        抽取是异步的:它要再调一次模型(Qdrant 写入也在这里面),绝不能拖慢回复。
    """
    if not memory.memory_enabled(turn.binding):
        return
    extract_memory.apply_async(args=[turn.pk])


def _handle_deferred_result(turn: BotTurn, token: str, result) -> str:
    """把图层的 deferred 结果转成排期 / 过期 / 耗尽终态。"""
    code = str(getattr(result, "failure_code", "") or FailureCode.MODEL_OFFLINE.value)
    outcome = recovery.schedule_retry(
        turn, token=token, code=code,
        status_code=getattr(result, "failure_status", None),
        phase=str(getattr(result, "failure_phase", "") or "model"),
        retry_after=getattr(result, "retry_after", None),
    )
    if outcome == "retry_exhausted":
        services.observe_turn("failed")
        _send_exhausted_hint(turn.binding, turn)
        return "failed"
    if outcome == "expired":
        services.observe_turn("skipped")
        return "skipped"
    if outcome == "deferred":
        metrics.BOT_DEFERRED.labels(result="deferred").inc()
        services.observe_turn("deferred")
        return "deferred"
    if outcome == "failed":
        services.observe_turn("failed")
    return outcome


def _handle_failed_result(turn: BotTurn, token: str, result) -> str:
    """落永久失败终态(只存原因码/状态码/阶段,不存异常正文)。"""
    code = str(getattr(result, "failure_code", "") or "model_failed")
    fields = {
        "error": code, "failure_code": code,
        "failure_status": getattr(result, "failure_status", None),
        "failure_phase": str(getattr(result, "failure_phase", "") or "model"),
        "failure_at": timezone.now(), "next_retry_at": None, "bot_text": "",
    }
    if not _mark_terminal(turn, token, BotTurn.Status.FAILED, **fields):
        return "lost"
    logger.error("轮次永久失败 turn=%s code=%s status=%s phase=%s",
                 turn.pk, code, fields["failure_status"], fields["failure_phase"])
    services.observe_turn("failed")
    return "failed"


def _respond(binding, turn: BotTurn, prefix: str = "",
             started_at: float | None = None, claim_token: str | None = None,
             recovery_mode: bool = False, lock_wait_ms: int | None = None) -> str:
    """一轮执行的追踪包装:采集阶段事件与耗时,收尾时刷新追踪终态。

    参数说明:
        binding: ``BotBinding`` 实例。
        turn: 目标 ``BotTurn``。
        prefix: 延迟说明(透传给核心流程)。
        started_at: 拿锁时刻(``time.monotonic()``)。
        claim_token: 已认领令牌。
        recovery_mode: 是否到期恢复。
        lock_wait_ms: 本次绑定锁等待毫秒数(可空)。

    返回参数:
        同 ``_respond_core``(``sent`` / ``skipped`` / ``deferred`` / ``failed`` / ``busy`` / ``lost``)。
    """
    recorder = turn_trace.TraceRecorder(turn, lock_wait_ms=lock_wait_ms)
    with turn_trace.using(recorder):
        try:
            return _respond_core(binding, turn, prefix=prefix, started_at=started_at,
                                 claim_token=claim_token, recovery_mode=recovery_mode)
        except Exception:
            recorder.record("error", "fail", error="exception")
            raise
        finally:
            try:
                recorder.finish()
            except Exception:  # noqa: BLE001 追踪收尾失败不影响主流程
                logger.warning("运行追踪收尾失败 turn=%s",
                               getattr(turn, "pk", None), exc_info=True)
            try:
                services.record_call_counters(
                    binding.instance,
                    failed_calls=(recorder.failed_calls
                                  - recorder.initial_failed_calls),
                    unknown_usage_calls=(recorder.unknown_usage_calls
                                         - recorder.initial_unknown_usage_calls),
                    switch_calls=recorder.switch_calls
                    - recorder.initial_switch_calls)
            except Exception:  # noqa: BLE001 记账失败不影响主流程
                logger.warning("调用计数记账失败 turn=%s",
                               getattr(turn, "pk", None), exc_info=True)


def _respond_core(binding, turn: BotTurn, prefix: str = "",
                  started_at: float | None = None, claim_token: str | None = None,
                  recovery_mode: bool = False) -> str:
    """一轮的核心:认领 → 复用正文/恢复投递/生成 → 逐气泡确认发送 → 记账。

    参数说明:
        binding: ``BotBinding`` 实例。
        turn: ``BotTurn``;直接调用(test / 人工重试)时可未认领,这里会先认领。
        prefix: 延迟说明(会作为有序气泡一起持久化,重试不再重新拼接)。
        started_at: 拿锁时刻(``time.monotonic()``)。
        claim_token: 已认领令牌;为空时由本函数认领。
        recovery_mode: 是否到期恢复(强制硬时限与恢复上限)。

    返回参数:
        ``sent`` / ``skipped`` / ``deferred`` / ``failed`` / ``busy`` / ``lost``。
    """
    original_status = turn.status
    provided_text = str(getattr(turn, "bot_text", "") or "")
    provided_kv = str(getattr(turn, "knowledge_version", "") or "")
    token = claim_token
    if not token:
        claimed = recovery.claim_turn(
            turn.pk, allowed_statuses=(BotTurn.Status.PENDING, BotTurn.Status.GENERATING,
                                       BotTurn.Status.DEFERRED, BotTurn.Status.FAILED))
        if claimed is None:
            return "busy"
        turn = claimed
        binding = turn.binding or binding
        token = str(turn.claim_token)
        updates = {}
        if provided_text and not str(turn.bot_text or "").strip():
            turn.bot_text = provided_text
            updates["bot_text"] = provided_text
        if provided_kv and not str(turn.knowledge_version or "").strip():
            turn.knowledge_version = provided_kv
            updates["knowledge_version"] = provided_kv
        if updates and not recovery.update_claimed(turn.pk, token, **updates):
            return "lost"
    else:
        turn.binding = binding
    if not recovery.mark_generating(turn.pk, token):
        return "lost"
    turn.status = BotTurn.Status.GENERATING
    generation_started = time.monotonic()
    is_recovery = bool(
        recovery_mode or original_status in (BotTurn.Status.DEFERRED,
                                             BotTurn.Status.GENERATING)
        or int(turn.retry_count or 0) or int(turn.delivery_retry_count or 0))
    if started_at is None:
        started_at = generation_started
    budget = (TurnBudget.for_recovery(binding, expires_at=recovery.expiry_for(turn),
                                      started_at=started_at)
              if is_recovery
              else TurnBudget.for_binding(binding, started_at=started_at))
    config = routing.primary_config(routing.PURPOSE_CHAT)
    guard_mode = str(turn.skip_reason or "") in ("crisis", "probe")
    rows = delivery.deliveries(turn)
    existing = str(turn.bot_text or "").strip()

    # 恢复入口先做过期 / 解绑 / 记忆版本 / 已有更新回复的无气泡前置排除。
    if is_recovery and not rows and original_status != BotTurn.Status.PENDING:
        terminal = recovery.expire_if_needed(turn, token=token)
        if terminal:
            services.observe_turn("skipped")
            return "superseded" if terminal == "newer_reply" else "skipped"
    if is_recovery and rows and timezone.now() >= recovery.expiry_for(turn):
        delivery.cancel_rows([row for row in rows
                              if row.status != BotTurnDelivery.Status.SENT], "expired")
        fields = {
            "skip_reason": "expired", "failure_code": FailureCode.EXPIRED.value,
            "failure_phase": "recovery", "failure_at": timezone.now(),
            "next_retry_at": None,
        }
        if not _mark_terminal(turn, token, BotTurn.Status.SKIPPED, **fields):
            return "lost"
        services.observe_turn("skipped")
        return "skipped"

    if rows:
        confirmed = delivery.confirmed_rows(turn)
        pending = delivery.pending_rows(turn)
        if not pending:
            if confirmed and delivery.all_confirmed(turn):
                return _finalize_after_delivery(binding, turn, token)
            return "failed" if confirmed else "skipped"
        if not confirmed:
            reason = delivery.send_validity(
                binding, turn, pending[0], guard=guard_mode)
            if reason:
                delivery.cancel_rows(pending, reason)
                if reason == "knowledge_changed" and not guard_mode:
                    fallback = knowledge.fallback_reply("stale")
                    if not recovery.update_claimed(
                            turn.pk, token, knowledge_version="", bot_text=fallback):
                        return "lost"
                    turn.knowledge_version = ""
                    turn.bot_text = fallback
                    delivery.append_deliveries(turn, [fallback], binding=binding)
                    pending = delivery.pending_rows(turn)
                else:
                    return _handle_delivery_result(
                        binding, turn, token, False, reason, guard=guard_mode)
        if pending:
            ok, reason, _ids = _send_delivery_rows(
                binding, turn, delivery.deliveries(turn), token=token, guard=guard_mode)
            return _handle_delivery_result(
                binding, turn, token, ok, reason, guard=guard_mode)

    if existing:
        checked = commit_check({
            "binding_id": binding.pk, "turn_id": turn.pk,
            "revision": turn.memory_revision,
            "knowledge_version": turn.knowledge_version,
            "claim_token": token,
        })
        if checked.get("lost_ownership"):
            return "lost"
        if checked.get("status") != FINAL:
            reason = str(checked.get("skip_reason") or "memory_changed")
            if not _mark_terminal(turn, token, BotTurn.Status.SKIPPED,
                                  skip_reason=reason, bot_text=""):
                return "lost"
            services.observe_turn("skipped")
            return "skipped"
        if "bubbles" in checked:
            bubbles = list(checked["bubbles"])
            mood, meta_hit = None, False
            if str(turn.knowledge_version or "") and not checked.get("knowledge_version"):
                if not recovery.update_claimed(turn.pk, token, knowledge_version=""):
                    return "lost"
                turn.knowledge_version = ""
        else:
            bubbles, mood, meta_hit = _parse_bubbles(existing)
        if meta_hit or not bubbles:
            bubbles = [safety.SAFE_FALLBACK]
        if prefix:
            bubbles = [prefix, *bubbles[:2]]
        rows = delivery.ensure_deliveries(turn, bubbles, binding=binding)
        ok, reason, _ids = _send_delivery_rows(
            binding, turn, delivery.deliveries(turn), token=token)
        return _handle_delivery_result(binding, turn, token, ok, reason, mood=mood)

    # 还没有任何正文,也没有投递记录:走生成或按已有工具记录收尾。
    if is_recovery and int(turn.retry_count or 0) >= recovery.max_retries():
        fields = {
            "error": "retry_exhausted",
            "failure_code": FailureCode.RETRY_EXHAUSTED.value,
            "failure_phase": "recovery", "failure_at": timezone.now(),
            "next_retry_at": None, "bot_text": "",
        }
        if not _mark_terminal(turn, token, BotTurn.Status.FAILED, **fields):
            return "lost"
        services.observe_turn("failed")
        _send_exhausted_hint(binding, turn)
        return "failed"
    if BotToolRun.objects.filter(turn_id=turn.pk).exists():
        bubble = _tool_fallback_bubble(turn.pk)
        if not recovery.update_claimed(
                turn.pk, token, degraded=True,
                failure_code=FailureCode.TOOL_OUTCOME_UNKNOWN.value,
                failure_phase="model", failure_at=timezone.now()):
            return "lost"
        turn.degraded = True
        rows = delivery.ensure_deliveries(turn, [bubble], binding=binding)
        ok, reason, _ids = _send_delivery_rows(
            binding, turn, delivery.deliveries(turn), token=token)
        return _handle_delivery_result(binding, turn, token, ok, reason)

    if is_recovery and not prefix:
        waited_min = int((timezone.now() - turn.created_at).total_seconds() // 60)
        prefix = _late_note(waited_min)
    primary_ready = services.llm_available(config)
    route = routing.active_route(routing.PURPOSE_CHAT)
    backup_ready = False
    observe_ready = False
    if not primary_ready and route is not None:
        if route.mode == "observe":
            observe_ready = True
        elif route.mode in ("gray", "all") and routing.binding_in_gray(route, binding):
            backup_ready = bool(routing.evaluate_backup(
                route, purpose=routing.PURPOSE_CHAT, require_health=True)["ok"])
    model_ready = bool(primary_ready or backup_ready or observe_ready)
    will_generate = bool((primary_ready or backup_ready) and budget.can_call_model())
    if is_recovery and will_generate:
        if not recovery.update_claimed(turn.pk, token, retry_count=F("retry_count") + 1):
            return "lost"
        turn.retry_count = int(turn.retry_count or 0) + 1
    generation_started = time.monotonic()
    try:
        result = run_turn(
            binding, turn, config=config, budget=budget, model_ready=model_ready,
            on_model_start=lambda: im_tasks.typing_now(
                binding.instance.user_id, binding.user_id),
            claim_token=token, trace=turn_trace.current())
    except Exception as exc:
        turn_trace.record_stage(
            "generate", "fail",
            duration_ms=int((time.monotonic() - generation_started) * 1000),
            error=type(exc).__name__)
        raise
    turn_trace.record_stage(
        "generate",
        {"final": "ok", "stale": "skipped", "deferred": "fail",
         "failed": "fail"}.get(result.status, "ok"),
        duration_ms=int((time.monotonic() - generation_started) * 1000),
        status=str(result.status or ""),
        degraded=bool(getattr(result, "degraded", False)),
        reason=str(getattr(result, "failure_code", "")
                   or getattr(result, "skip_reason", "") or ""))
    if result.guard in ("crisis", "probe"):
        return _send_guard_reply(binding, turn, result, token=token)
    if result.status == DEFERRED:
        return _handle_deferred_result(turn, token, result)
    if result.status == FAILED:
        return _handle_failed_result(turn, token, result)
    if result.status != FINAL:
        if result.lost_ownership:
            return "lost"
        reason = str(result.skip_reason or "memory_changed")
        if not _mark_terminal(turn, token, BotTurn.Status.SKIPPED,
                              skip_reason=reason, bot_text=""):
            return "lost"
        services.observe_turn("skipped")
        return "skipped"

    fields = {
        "model": str(result.model or turn.model or ""),
        "prompt_tokens": int(turn.prompt_tokens or 0) + int(result.prompt_tokens or 0),
        "completion_tokens": (int(turn.completion_tokens or 0)
                              + int(result.completion_tokens or 0)),
        "latency_ms": int((time.monotonic() - generation_started) * 1000),
        "knowledge_version": str(result.knowledge_version or ""),
        "memory_revision": int(result.revision or turn.memory_revision or 0),
    }
    degraded = bool(getattr(result, "degraded", False))
    if degraded:
        code = str(getattr(result, "degraded_code", "")
                   or getattr(result, "failure_code", "") or "degraded")
        fields.update(
            degraded=True, failure_code=code,
            failure_status=getattr(result, "failure_status", None),
            failure_phase=str(getattr(result, "failure_phase", "") or "output"),
            failure_at=timezone.now())
    else:
        fields.update(degraded=False, failure_code=None, failure_status=None,
                      failure_phase="", failure_at=None)
    if not recovery.update_claimed(turn.pk, token, **fields):
        return "lost"
    for key, value in fields.items():
        if not hasattr(value, "resolve_expression"):
            setattr(turn, key, value)
    bubbles = list(result.bubbles or [])
    mood, meta_hit = result.mood, result.meta_hit
    logger.info("模型返回 binding=%s tokens=%s/%s latency=%sms stats=%s",
                binding.pk, turn.prompt_tokens, turn.completion_tokens,
                fields["latency_ms"], result.stats)
    if meta_hit or not bubbles:
        bubbles = [safety.SAFE_FALLBACK]
    if prefix:
        bubbles = [prefix, *bubbles[:2]]
    if budget.model_calls and _typing_refresh_due(generation_started):
        im_tasks.typing_now(binding.instance.user_id, binding.user_id)
    rows = delivery.ensure_deliveries(turn, bubbles, binding=binding)
    ok, reason, _ids = _send_delivery_rows(
        binding, turn, delivery.deliveries(turn), token=token)
    return _handle_delivery_result(binding, turn, token, ok, reason, mood=mood)


def _send_guard_reply(binding, turn: BotTurn, result, *, token: str | None = None) -> str:
    """把安全前置(危机 / 破甲硬挡)的固定文案经共享投递入口发出并落 ``skipped``。"""
    bubbles = list(result.bubbles or []) or [safety.SAFE_FALLBACK]
    turn.skip_reason = str(result.guard or "")
    rows = delivery.ensure_deliveries(turn, bubbles, binding=binding)
    ok, reason, _ids = _send_delivery_rows(
        binding, turn, delivery.deliveries(turn), token=token, guard=True)
    if ok:
        return _finalize_after_delivery(binding, turn, token)
    return _handle_delivery_result(binding, turn, token, False, reason, guard=True)


def _record_knowledge_snapshot(turn: BotTurn, version_key: str,
                               token: str | None = None) -> bool:
    """把本轮依据的知识发布版本指纹写到轮次上(条件写入,变化时才写)。"""
    value = str(version_key or "")
    if str(getattr(turn, "knowledge_version", "") or "") == value:
        return True
    if token:
        if not recovery.update_claimed(turn.pk, token, knowledge_version=value):
            return False
    else:
        BotTurn.objects.filter(pk=turn.pk).update(knowledge_version=value)
    turn.knowledge_version = value
    return True


def _raise_risk(binding, level: str) -> None:
    """把绑定的风险等级抬到 ``level``(只升不降)。

    参数说明:
        binding: ``BotBinding`` 实例。
        level: 目标等级(``BotBinding.RiskLevel`` 的取值)。

    返回参数:
        无返回值。

    使用示例:
        ``_raise_risk(binding, BotBinding.RiskLevel.WATCH)``(见 ``_record_crisis``)

    备注信息:
        降级要人来判断:``high`` 不会被后续的 ``watch`` 覆盖,只会被运营在后台手工改。
        「只升不降」写在一处,是因为危机有两个来源(规则命中、抽取模型判定),
        两处各自实现迟早会分叉。
    """
    order = {BotBinding.RiskLevel.NONE: 0, BotBinding.RiskLevel.WATCH: 1,
             BotBinding.RiskLevel.HIGH: 2}
    if order.get(level, 0) > order.get(binding.risk_level, 0):
        binding.risk_level = level
        binding.save(update_fields=["risk_level", "updated_at"])


def _has_pending_for_binding(binding_id: int) -> bool:
    """判断绑定是否还有未消费的入站事件(MySQL 或旧 Redis 队列)。"""
    if BotInboundEvent.objects.filter(binding_id=binding_id, status=BotInboundEvent.Status.PENDING).exists():
        return True
    return services.pending_count(binding_id) > 0


@shared_task
def handle_turn(binding_id: int) -> str:
    """一轮的统一入口:认领新入站 / 到期恢复 → 提交后调用模型或续投。

    参数说明:
        binding_id: ``BotBinding`` 主键(任务只传 binding id)。

    返回参数:
        ``busy`` / ``empty`` / ``duplicate`` / ``non_text`` / ``disabled`` /
        ``sent`` / ``skipped`` / ``deferred`` / ``failed`` / ``lost``。
    """
    task_started = time.monotonic()
    if not services.globally_enabled():
        return "disabled"
    if not BotBinding.objects.filter(pk=binding_id, status=BotBinding.Status.ACTIVE).exists():
        return "empty"
    lock_token = services.acquire_lock(binding_id)
    if not lock_token:
        return "busy"
    lock_wait_ms = int((time.monotonic() - task_started) * 1000)
    try:
        services.release_tick(binding_id)
        now = timezone.now()
        claim_token = recovery.new_claim_token()
        claimed = None
        with transaction.atomic():
            binding = (BotBinding.objects.select_for_update()
                       .select_related("instance", "instance__persona")
                       .filter(pk=binding_id).first())
            if binding is None or binding.status != BotBinding.Status.ACTIVE:
                return "empty"
            if BotTurn.objects.filter(binding_id=binding.pk).filter(
                    recovery.active_lease_q()).exists():
                return "busy"
            events = list(BotInboundEvent.objects.select_for_update()
                          .filter(binding=binding, status=BotInboundEvent.Status.PENDING)
                          .order_by("arrival_seq", "id")[:services.MAX_PENDING_PER_TURN])
            if events and services.pending_count(binding.pk) == 0:
                kept_events = []
                for ev in events:
                    existing_turn = (BotTurn.objects.filter(
                        user_msg_id=_user_msg_id(ev.im_msg_id))
                                     .values_list("pk", flat=True).first())
                    if existing_turn is not None:
                        BotInboundEvent.objects.filter(pk=ev.pk).update(
                            status=BotInboundEvent.Status.PROCESSED,
                            turn_id=existing_turn, text="")
                        continue
                    kept_events.append(ev)
                events = kept_events
            if events:
                all_non_text = all(ev.kind == BotInboundEvent.Kind.NON_TEXT for ev in events)
                session = _open_session(binding)
                max_chars = int(getattr(settings, "BOT_MAX_INPUT_CHARS", 2000))
                merged = "\n".join(str(ev.text or "") for ev in events
                                   if str(ev.text or "").strip())[:max_chars]
                first = events[0]
                try:
                    turn = BotTurn.objects.create(
                        binding=binding, session=session,
                        user_msg_id=_user_msg_id(first.im_msg_id),
                        user_text=merged, status=BotTurn.Status.PENDING,
                        memory_revision=int(binding.memory_revision or 0))
                except IntegrityError:
                    metrics.BOT_TURNS.labels(status="duplicate").inc()
                    return "duplicate"
                session.turn_count = session.turn_count + 1
                session.save(update_fields=["turn_count"])
                event_ids = [ev.pk for ev in events]
                BotInboundEvent.objects.filter(pk__in=event_ids).update(
                    turn=turn, status=BotInboundEvent.Status.PROCESSED)
                candidates = list(BotTurn.objects.select_for_update().filter(
                    binding=binding,
                    status__in=(BotTurn.Status.DEFERRED, BotTurn.Status.PENDING),
                ).exclude(pk=turn.pk))
                recovery.merge_eligible(binding, turn, candidates, now=now)
                binding.last_user_msg_at = now
                binding.save(update_fields=["last_user_msg_at", "updated_at"])
                BotTurn.objects.filter(pk=turn.pk).update(
                    claim_token=claim_token, lease_until=recovery.lease_expr(),
                    updated_at=Now())
                turn.refresh_from_db()
                turn.binding = binding
                claimed = {"mode": "new", "turn": turn, "non_text": all_non_text,
                           "event_ids": event_ids}
            if claimed is None:
                items = services.pop_pending(binding.pk)
                if items:
                    clean_items = []
                    seen_ids = set()
                    for item in items:
                        try:
                            msg_id = _user_msg_id(item.get("msg_id"))
                        except (TypeError, ValueError):
                            continue
                        if (item.get("msg_id") in seen_ids) or msg_id in seen_ids:
                            continue
                        if BotTurn.objects.filter(user_msg_id=msg_id).exists():
                            continue
                        seen_ids.add(msg_id)
                        seen_ids.add(item.get("msg_id"))
                        clean_items.append((msg_id, item))
                    if clean_items:
                        all_non_text = all(
                            str(item.get("kind") or "text") == "non_text"
                            for _mid, item in clean_items)
                        session = _open_session(binding)
                        max_chars = int(getattr(settings, "BOT_MAX_INPUT_CHARS", 2000))
                        merged = "\n".join(str(item.get("text") or "")
                                           for _mid, item in clean_items
                                           if str(item.get("text") or "").strip())[:max_chars]
                        first_id = clean_items[0][0]
                        try:
                            turn = BotTurn.objects.create(
                                binding=binding, session=session, user_msg_id=first_id,
                                user_text=merged, status=BotTurn.Status.PENDING,
                                memory_revision=int(binding.memory_revision or 0))
                        except IntegrityError:
                            metrics.BOT_TURNS.labels(status="duplicate").inc()
                            return "duplicate"
                        session.turn_count = session.turn_count + 1
                        session.save(update_fields=["turn_count"])
                        candidates = list(BotTurn.objects.select_for_update().filter(
                            binding=binding,
                            status__in=(BotTurn.Status.DEFERRED, BotTurn.Status.PENDING),
                        ).exclude(pk=turn.pk))
                        recovery.merge_eligible(binding, turn, candidates, now=now)
                        binding.last_user_msg_at = now
                        binding.save(update_fields=["last_user_msg_at", "updated_at"])
                        BotTurn.objects.filter(pk=turn.pk).update(
                            claim_token=claim_token, lease_until=recovery.lease_expr(),
                            updated_at=Now())
                        turn.refresh_from_db()
                        turn.binding = binding
                        claimed = {"mode": "new", "turn": turn,
                                   "non_text": all_non_text, "event_ids": []}
            if claimed is None:
                due = list(BotTurn.objects.select_for_update().filter(
                    binding=binding).filter(recovery.due_turn_q(now))
                    .order_by("created_at", "id"))
                if due:
                    progress = [
                        item for item in due
                        if BotTurnDelivery.objects.filter(turn=item).exists()
                        or BotToolRun.objects.filter(turn=item).exists()
                        or str(item.bot_text or "").strip()
                    ]
                    if progress:
                        absorbing = progress[0]
                    else:
                        absorbing = due[-1]
                        candidates = [item for item in due
                                      if item.pk != absorbing.pk
                                      and item.created_at <= absorbing.created_at]
                        recovery.merge_eligible(binding, absorbing, candidates, now=now)
                    BotTurn.objects.filter(pk=absorbing.pk).update(
                        claim_token=claim_token, lease_until=recovery.lease_expr(),
                        next_retry_at=None, updated_at=Now())
                    absorbing.refresh_from_db()
                    absorbing.binding = binding
                    claimed = {"mode": "recovery", "turn": absorbing,
                               "non_text": False, "event_ids": []}
            if claimed is None:
                return "empty"
        turn = claimed["turn"]
        binding = (BotBinding.objects.select_related("instance", "instance__persona")
                   .filter(pk=binding_id).first())
        turn.binding = binding
        if claimed["mode"] == "new":
            if claimed["event_ids"]:
                BotInboundEvent.objects.filter(pk__in=claimed["event_ids"]).update(text="")
            if claimed["non_text"]:
                if not _mark_terminal(turn, claim_token, BotTurn.Status.SKIPPED,
                                      skip_reason="non_text"):
                    return "lost"
                services.observe_turn("skipped")
                if services.should_send_hint(binding.pk):
                    _send_bubbles(binding, [NON_TEXT_HINT])
                return "non_text"
            im_tasks.mark_read_now(binding.instance.user_id, binding.user_id)
            metrics.BOT_TURNS.labels(status="pending").inc()
            return _respond(binding, turn, started_at=time.monotonic(),
                            claim_token=claim_token, recovery_mode=False,
                            lock_wait_ms=lock_wait_ms)
        return _respond(binding, turn, started_at=time.monotonic(),
                        claim_token=claim_token, recovery_mode=True,
                        lock_wait_ms=lock_wait_ms)
    finally:
        services.release_lock(binding_id, lock_token)
        if _has_pending_for_binding(binding_id) and services.claim_tick(binding_id):
            delay = max(0.0, float(getattr(settings, "BOT_DEBOUNCE_MS", 1200)) / 1000.0)
            handle_turn.apply_async(args=[binding_id], countdown=delay)


@shared_task
def probe_mcp(server_id):
    """运营后台异步探测 MCP 服务目录并同步工具（新增 / 更新 / 消失停用）。

    参数说明:
        server_id: MCP 服务主键。
    """
    from .mcp.operations import probe

    return probe(server_id)


@shared_task
def probe_mcp_servers():
    """周期探测所有已审核启用的 MCP 服务并自动同步工具目录。

    返回参数:
        ``{server_key: health}`` 字典（由 ``bot.mcp.operations.probe_all`` 返回）。
    """
    from .mcp.operations import probe_all

    return probe_all()


@shared_task
def scan_due_turns(bot_user_id: int | None = None) -> dict:
    """周期扫描到期 / 卡死轮次与待处理入站事件,按绑定去重后只投递绑定 ID。

    参数说明:
        bot_user_id: 可选,只扫描某个 bot 账号名下的绑定(探针提早唤醒用)。

    返回参数:
        ``{"bindings": [...], "dispatched": n}``。

    使用示例:
        Celery Beat 每 30 秒调用;管理命令 ``bot_scan_turns`` 调用同一个服务。
    """
    return recovery.scan_due(bot_user_id=bot_user_id)


@shared_task
def resume_deferred(bot_user_id: int) -> str:
    """兼容入口:模型恢复后提早唤醒该 bot 的到期轮次,不绕过 ``next_retry_at``。

    参数说明:
        bot_user_id: bot 账号 id(``BotInstance.user_id``)。

    返回参数:
        ``resumed`` / ``none``。

    备注信息:
        真正的认领、合并与限流由 ``recovery.scan_due`` / ``handle_turn`` 统一处理。
    """
    started = timezone.now()
    result = recovery.scan_due(bot_user_id=int(bot_user_id), dispatch=False)
    bindings = result.get("bindings") or []
    if not bindings:
        return "none"
    outcomes = [handle_turn(int(binding_id)) for binding_id in bindings]
    if any(item == "sent" for item in outcomes):
        return "resumed"
    expired = (BotTurn.objects.filter(
        binding__instance__user_id=int(bot_user_id),
        status=BotTurn.Status.SKIPPED, skip_reason="expired",
        updated_at__gte=started,
    ).exists())
    if expired:
        return "expired"
    if any(item in ("deferred", "failed") for item in outcomes):
        return "resumed"
    return "none"


@shared_task
def mask_legacy_turns_audit() -> dict:
    """只读盘点历史无租约轮次,供运营核对(不自动重放任何轮次)。"""
    return recovery.inventory_legacy_turns()


# --- 记忆抽取、画像与摘要(设计稿 §6.3 / §6.5)---

def _recent_summaries(binding) -> list[str]:
    """取当前会话与上一条会话的摘要(最新在前);记忆关掉时一条都不取。

    参数说明:
        binding: ``BotBinding`` 实例。

    返回参数:
        摘要文本列表(最多两条);没有摘要、或记忆开关关着时为空列表。

    使用示例:
        ``summaries = _recent_summaries(binding)``(见 ``_respond`` 与 ``_generate_proactive``)

    备注信息:
        按 ``seq`` 倒序只取两条:设计稿 §6.4 的预算是「当前 + 上一条」,
        更早的摘要价值低于它占掉的 token。参数是 binding 而不是 turn:主动消息没有轮次,
        两个入口(回复与主动开口)必须拿到同一份摘要。

        **开关关着就在这里返回空**(S9 的层 B):摘要是「记住你以前说过什么」的那一层,
        跟长期记忆同受一个开关控制 —— 关掉之后 prompt 里不能再出现「【之前聊过什么】」段,
        否则用户关掉的恰恰是真正在起作用的那层。数据本身不删,重新打开就能再读到。
    """
    return recent_summaries(binding)


def _explicit_remember(text: str) -> bool:
    """判断用户这一轮有没有明确要求「记住」。

    参数说明:
        text: 用户输入。

    返回参数:
        True 表示这一轮抽出来的记忆要强制置顶。

    使用示例:
        ``if _explicit_remember(turn.user_text): item["pinned"] = True``

    备注信息:
        只认「记住 / 别忘」两种措辞:识别「你还记得我名字吗」这类**提问**会把无关记忆
        置顶,而置顶的记忆不参与裁剪 —— 一次误判的代价是永久占着 prompt。
    """
    raw = str(text or "")
    return any(cue in raw for cue in REMEMBER_CUES)


def _explicit_forget(text: str) -> bool:
    """判断用户这一轮有没有明确要求「忘掉」。

    参数说明:
        text: 用户输入。

    返回参数:
        True 表示这一轮只做「标过期」,不新增记忆。

    使用示例:
        ``if _explicit_forget(turn.user_text): memory.forget(binding, content)``

    备注信息:
        与「记住」相反的方向:用户说忘掉时,模型这一轮抽出来的正文正好是「要忘掉的是什么」,
        拿它去匹配既有记忆比让模型自己挑安全得多。
    """
    raw = str(text or "")
    return any(cue in raw for cue in FORGET_CUES)


def _clean_item(item) -> dict | None:
    """把模型给的一条记忆清洗成可入库的形状(不合格返回 ``None``)。

    参数说明:
        item: ``memories`` 数组里的一项。

    返回参数:
        ``{"kind", "content", "salience", "tags", "pinned"}``;被门槛挡掉时返回 ``None``。

    使用示例:
        ``cleaned = _clean_item(raw_item)``(见 ``extract_memory``)

    备注信息:
        三条门槛都在这里:``confidence >= 0.6``、``salience >= 2``、``content`` 截到
        100 字并打码。判定与打码放在同一个函数里,是为了不出现「过滤了一份、入库了另一份」。
    """
    if not isinstance(item, dict):
        return None
    content = str(item.get("content") or "").strip()
    if not content:
        return None
    try:
        confidence = float(item.get("confidence") or 0)
        salience = int(item.get("salience") or 0)
    except (TypeError, ValueError):
        return None
    if confidence < EXTRACT_MIN_CONFIDENCE or salience < EXTRACT_MIN_SALIENCE:
        return None
    masked, hits = safety.mask_sensitive(content)
    masked = masked[:memory.MAX_CONTENT_CHARS].strip()
    if not masked:
        return None
    if hits:
        logger.info("记忆正文已打码:%s", ",".join(hits))
    kind = str(item.get("kind") or "fact")
    return {
        "kind": kind if kind in memory.MEMORY_KINDS else "fact",
        "content": masked,
        "salience": min(5, max(1, salience)),
        "tags": item.get("tags") or [],
        "pinned": bool(item.get("pinned")),
    }


def _request_extraction(config, turn: BotTurn) -> dict | None:
    """调一次抽取链,拿回抽取结果(失败返回 ``None``)。

    参数说明:
        config: ``BotModelConfig`` 实例。
        turn: 要抽取的 ``BotTurn``。

    返回参数:
        ``{"memories", "card_patch", "crisis"}``;模型失败或输出不是 JSON 对象时返回 ``None``。

    使用示例:
        ``payload = _request_extraction(config, turn)``(见 ``extract_memory``)

    备注信息:
        链内部先试结构化输出、失败回退纯文本 JSON 解析;失败就当这轮没抽到,下一轮还有机会。
    """
    try:
        return chains.extract_turn(
            config, user_text=str(turn.user_text or ""), bot_text=str(turn.bot_text or ""),
            card_text=_existing_card_text(turn),
            timeout=float(getattr(settings, "BOT_EXTRACT_TIMEOUT", 60)))
    except Exception as exc:  # noqa: BLE001  抽取失败不能冒泡到轮次
        logger.warning("记忆抽取调用失败 turn=%s:%s", turn.pk, exc)
        return None


def _existing_card_text(turn: BotTurn) -> str:
    """把现有画像渲染成一小段文本,喂给抽取模型做增量判断。"""
    try:
        card = memory.retrieve(turn.binding, "").card
    except Exception:  # noqa: BLE001  画像是可选输入
        return "(取不到)"
    if not card:
        return "(还没有画像)"
    return "\n".join(f"{key}:{value}" for key, value in card.items())


@shared_task(**RETRY_POLICY)
def bot_memory_purge(purge_id: int) -> str:
    """执行一条记忆清空待办:删掉该绑定的 Qdrant 点,成功置 ``done``。

    参数说明:
        purge_id: ``BotMemoryPurge`` 主键(任务参数是 id,任务体内自己查库)。

    返回参数:
        ``done``(已清空或本来就完成了)/ ``missing``(待办行不存在)。

    使用示例:
        ``bot_memory_purge.delay(purge_id)``(见 ``bot/purge.py`` 的 ``retry_later``
        与 ``users/services.py`` 的 ``delete_account``)

    备注信息:
        **失败一律抛出让 ``RETRY_POLICY`` 重试**:清空是对外部存储的副作用,静默失败会让
        「用户以为删干净了」重演;重试三次仍失败就留在 ``pending``,由
        ``bot_memory_purge_pending`` 命令兜底。
        幂等:``store.delete`` 对已经不存在的点返回 0,不算失败;同一 ``(binding_id, reason)``
        只有一行待办,重复执行只是再删一次(返回 0),不会堆出第二条。
    """
    row = BotMemoryPurge.objects.filter(pk=purge_id).first()
    if row is None:
        return "missing"
    purge.execute(row)
    return "done"


@shared_task
def extract_memory(turn_id: int) -> str:
    """记忆抽取任务的追踪 / 成本包装:执行核心逻辑并记阶段耗时、token 与失败。

    参数说明:
        turn_id: ``BotTurn`` 主键(任务参数只传 id,任务体内自己查库)。

    返回参数:
        与 ``_extract_memory_core`` 相同的结果短码。
    """
    started = time.monotonic()
    chains.reset_usage()
    outcome = _extract_memory_core(turn_id)
    usage = chains.pop_last_usage() or {}
    elapsed = int((time.monotonic() - started) * 1000)
    extract_reason = str(usage.get("failed_reason") or "")
    if outcome == "failed" and not extract_reason:
        extract_reason = "unknown"
    try:
        metrics.BOT_EXTRACT.labels(outcome=str(outcome or "unknown"),
                                   reason=extract_reason or "none").inc()
    except Exception:  # noqa: BLE001 指标失败不影响抽取任务
        logger.warning("记忆抽取指标记录失败 turn=%s", turn_id)
    if outcome == "failed":
        logger.warning("记忆抽取失败 turn=%s reason=%s", turn_id, extract_reason)
    turn = (BotTurn.objects.select_related("binding__instance")
            .filter(pk=turn_id).first())
    if turn is not None:
        had_call = "failed" in usage
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        usage_known = bool(usage.get("usage_known", True)) if had_call else True
        failed_call = bool(usage.get("failed")) or outcome == "failed"
        try:
            turn_trace.record_extract(
                int(turn_id), outcome, elapsed, prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens, usage_known=usage_known,
                failed=failed_call, reason=extract_reason)
        except Exception:  # noqa: BLE001 追踪写库失败不影响抽取结果
            logger.warning("抽取追踪写库失败 turn=%s", turn_id, exc_info=True)
        if had_call:
            services.record_aux_usage(
                turn.binding.instance, "extract", prompt_tokens,
                completion_tokens, usage_known=usage_known, failed=failed_call)
    return outcome


def _extract_memory_core(turn_id: int) -> str:
    """从一轮对话里抽取记忆与画像更新,写入 Qdrant(设计稿 §6.3)。

    参数说明:
        turn_id: ``BotTurn`` 主键(任务参数只传 id,任务体内自己查库)。

    返回参数:
        ``ok``(写了东西)/ ``empty``(这轮没什么值得记)/ ``merged``(全部合并进已有记忆)
        / ``disabled``(记忆关着)/ ``paused``(清空待办未完成,暂停写入)/ ``stale``(记忆版本
        已变,旧候选作废)/ ``skipped``(轮次不该抽)/ ``unavailable``(模型或 Qdrant
        不可用)/ ``failed``(模型输出不可用)。

    使用示例:
        ``extract_memory.apply_async(args=[turn.pk])``(见 ``_schedule_memory``)

    备注信息:
        **永不抛异常**:它是回复发出之后的附加动作,失败只该少记一条,不该让 Celery
        反复重试同一条(那会把一次格式错误放大成三次模型调用)。
        明确「记住」→ 这一轮的记忆强制置顶、salience 拉满;明确「忘掉」→ 只把对应记忆
        标过期,不新增、不真删(真删除只走用户亲手调接口)。
    """
    turn = (BotTurn.objects.select_related("binding__instance", "binding__instance__persona")
            .filter(pk=turn_id).first())
    if turn is None:
        return "skipped"
    binding = turn.binding
    if (turn.status != BotTurn.Status.SENT and not turn.partial_sent) \
            or not str(turn.user_text or "").strip():
        return "skipped"
    if binding.status != BotBinding.Status.ACTIVE:
        return "skipped"
    if not memory.memory_enabled(binding):
        return "disabled"
    if revisions.pending_clear(binding.pk):
        logger.info("记忆抽取暂停:清空待办未完成 turn=%s", turn.pk)
        return "paused"
    if int(turn.memory_revision or 0) != int(binding.memory_revision or 0):
        logger.info("记忆抽取作废:记忆版本已变 turn=%s", turn.pk)
        return "stale"
    config = routing.primary_config(routing.PURPOSE_EXTRACT)
    if not services.llm_available(config):
        logger.info("记忆抽取跳过:模型不可用 turn=%s", turn.pk)
        return "unavailable"
    payload = _request_extraction(config, turn)
    if payload is None:
        return "failed"
    try:
        return _apply_extraction(binding, turn, payload)
    except Exception:  # noqa: BLE001  写库 / 打码出意外也不该让任务炸掉
        logger.exception("记忆写入异常 turn=%s", turn.pk)
        return "failed"


def _extraction_gate(locked, turn: BotTurn) -> str:
    """写回前复核:绑定状态、记忆开关、清空待办与记忆版本快照。

    参数说明:
        locked: ``revisions.lock_binding`` 产出的、当前事务持有的 ``BotBinding``。
        turn: 本轮 ``BotTurn``(``memory_revision`` 是入队时的版本快照)。

    返回参数:
        ``""`` 表示可以写;否则是应返回给调用方的短码(``skipped`` / ``disabled`` /
        ``paused`` / ``stale``)。

    使用示例:
        ``blocked = _extraction_gate(locked, turn)``(见 ``_apply_extraction``)

    备注信息:
        放到「拿到行锁之后」而不是只放任务入口:模型调用耗时期间用户可能关了记忆、
        清了空或解了绑;只有锁里的这份最新值才算数。
    """
    if locked is None or locked.status != BotBinding.Status.ACTIVE:
        return "skipped"
    if not memory.memory_enabled(locked):
        return "disabled"
    if revisions.pending_clear(locked.pk):
        return "paused"
    if int(locked.memory_revision or 0) != int(getattr(turn, "memory_revision", 0) or 0):
        return "stale"
    return ""


def _apply_extraction(binding, turn: BotTurn, payload: dict) -> str:
    """把一次抽取结果落库(记忆、画像、忘掉与危机标记)。

    参数说明:
        binding: ``BotBinding`` 实例。
        turn: 触发这一轮的 ``BotTurn``(取用户原文判断「记住 / 忘掉」)。
        payload: 模型返回的抽取结果(已解析成字典)。

    返回参数:
        ``ok`` / ``merged`` / ``empty``(与 ``extract_memory`` 的取值同义),或
        ``_extraction_gate`` 拦下的短码。

    使用示例:
        ``return _apply_extraction(binding, turn, payload)``(见 ``extract_memory``)

    备注信息:
        拆出来的目的是让 ``extract_memory`` 能用一层 ``try`` 兜住「不该发生但可能发生」
        的写库异常:任务的结果字符串只用于日志与排障,不能因为一次写入失败把整条
        队列重试三遍。整段写入在绑定行锁里做,与「关 / 删 / 清 / 解绑」的版本递增串行。
    """
    with revisions.lock_binding(binding.pk) as locked:
        blocked = _extraction_gate(locked, turn)
        if blocked:
            logger.info("记忆写回跳过 turn=%s reason=%s", turn.pk, blocked)
            return blocked
        return _apply_extraction_locked(locked, turn, payload)


def _apply_extraction_locked(binding, turn: BotTurn, payload: dict) -> str:
    """在已持有绑定行锁的前提下把抽取结果落库。

    参数说明:
        binding: 已锁定的 ``BotBinding`` 实例。
        turn: 触发这一轮的 ``BotTurn``。
        payload: 模型返回的抽取结果。

    返回参数:
        ``ok`` / ``merged`` / ``empty``。

    使用示例:
        ``return _apply_extraction_locked(locked, turn, payload)``

    备注信息:
        只为把锁的边界写清楚:锁内只做写回,不做模型调用。
    """
    now = timezone.now()
    remember = _explicit_remember(turn.user_text)
    forget = _explicit_forget(turn.user_text)
    created = merged = 0
    for raw_item in (payload.get("memories") or []):
        if created + merged >= EXTRACT_MAX_ITEMS:
            break
        item = _clean_item(raw_item)
        if item is None:
            continue
        if forget:
            # 「忘掉……」:只把对应的既有记忆标过期(设计稿 §6.3),不新增、不真删
            memory.forget(binding, item["content"], now=now)
            continue
        if item["kind"] == "preference":
            if not settings.BOT_MEMORY_SCOPED_WRITES:
                continue
            scope = preferences.validated_scope(raw_item, turn.user_text, item["content"])
            if scope is None:
                continue
            item.update(scope=scope, source_turn_id=turn.pk, operation=raw_item.get("operation", "add"))
        elif not preferences.unscoped_allowed(turn.user_text, item["content"]):
            continue
        if remember:
            item["pinned"] = True
            item["salience"] = EXTRACT_MIN_PINNED_SALIENCE
        outcome = memory.save_memory(binding, item, now=now)
        if outcome == "created":
            created += 1
        elif outcome == "merged":
            merged += 1

    patch = payload.get("card_patch")
    if isinstance(patch, dict) and patch and not forget:
        patch = {key: value for key, value in patch.items()
                 if key != "preferences" and preferences.unscoped_allowed(turn.user_text, str(value))}
        confidence = 0.0
        for raw_item in (payload.get("memories") or []):
            try:
                confidence = max(confidence, float((raw_item or {}).get("confidence") or 0))
            except (TypeError, ValueError):
                continue
        memory.patch_card(binding, patch, confidence=confidence, now=now)

    if payload.get("crisis") is True:
        _note_extract_crisis(binding, turn)

    if created or merged:
        return "ok" if created else "merged"
    return "empty"


def _note_extract_crisis(binding, turn: BotTurn) -> None:
    """记一条「抽取模型判定为危机」的事件并抬升风险等级。

    参数说明:
        binding: ``BotBinding`` 实例。
        turn: 触发这一轮的 ``BotTurn``。

    返回参数:
        无返回值。

    使用示例:
        ``_note_extract_crisis(binding, turn)``(见 ``extract_memory``)

    备注信息:
        规则表(``safety.detect_crisis``)没有命中、模型却觉得不对劲时走这里:
        这种轮次已经正常回复过了,不该再补一条回复,但运营必须看得到。
        同一轮已经有一条规则命中事件时**不重复记**。
    """
    if BotCrisisEvent.objects.filter(turn=turn).exists():
        return
    BotCrisisEvent.objects.create(binding=binding, turn=turn, matched_terms=[],
                                 action="extract")
    metrics.BOT_CRISIS.inc()
    _raise_risk(binding, BotBinding.RiskLevel.WATCH)


def _transcript(turns: list[BotTurn]) -> str:
    """把一段会话的轮次拼成摘要用的纯文本。

    参数说明:
        turns: 按时间正序的 ``BotTurn`` 列表(只含已发出的)。

    返回参数:
        形如 ``对方:…`` / ``你:…`` 的多行文本;超长时截断到 ``SUMMARY_TRANSCRIPT_CHARS``。

    使用示例:
        ``text = _transcript(turns)``(见 ``summarize_session``)

    备注信息:
        截断保留**前面**这段:摘要要的是「主题怎么起来的」,后面几轮的情绪细节
        在下一段会话里还会再出现。
    """
    lines: list[str] = []
    for turn in turns:
        if str(turn.user_text or "").strip():
            lines.append(f"对方:{turn.user_text.strip()}")
        rows = delivery.deliveries(turn)
        bot_text = ("\n".join(delivery.confirmed_texts(turn)) if rows
                    else str(turn.bot_text or ""))
        if str(bot_text or "").strip():
            lines.append(f"你:{bot_text.strip()}")
    return "\n".join(lines)[:SUMMARY_TRANSCRIPT_CHARS]


@shared_task
def summarize_session(session_id: int) -> str:
    """给一段已关闭的会话写 120–200 字摘要(设计稿 §6.5)。

    参数说明:
        session_id: ``BotSession`` 主键。

    返回参数:
        ``ok`` / ``cached``(已有摘要,幂等)/ ``empty``(没有可摘要的轮次)/
        ``disabled``(记忆开关关着,不生成)/ ``unavailable``(模型不可用)/
        ``failed``(模型输出为空)。

    使用示例:
        ``summarize_session.apply_async(args=[session.pk])``(见 ``_open_session``)

    备注信息:
        **失败不阻塞任何东西**:摘要是「下次开场更好」的优化项,写不出来只是下次少一段
        背景。所以这里不抛异常、不重试,连 ``session.summary`` 都保持空。

        **记忆关着就在入口返回**(S9 的层 B):摘要也是「记住你以前说过什么」,开关关掉后
        不能一边说不再用记忆、一边继续把它写进库。这里**不删**已有摘要 —— 关掉开关只影响
        「用不用」,删除只走 ``DELETE /bots/memories`` 与解绑 ``?purge=1``;所以关掉期间
        这一段会话的 ``summary`` 就保持空,重新打开也不会回填(设计稿 §4「不回填历史摘要」)。
    """
    session = BotSession.objects.select_related("binding").filter(pk=session_id).first()
    if session is None:
        return "empty"
    if not memory.memory_enabled(session.binding):
        logger.info("会话摘要跳过:记忆已关闭 session=%s", session_id)
        return "disabled"
    if str(session.summary or "").strip():
        return "cached"
    turns = list(BotTurn.objects.filter(session=session)
                 .filter(Q(status=BotTurn.Status.SENT) | Q(partial_sent=True))
                 .order_by("created_at", "id"))
    if not turns:
        return "empty"
    config = routing.primary_config(routing.PURPOSE_SUMMARY)
    if not services.llm_available(config):
        logger.info("会话摘要跳过:模型不可用 session=%s", session_id)
        return "unavailable"
    chains.reset_usage()
    reply = chains.summarize_transcript(config, _transcript(turns))
    chains.pop_last_usage()
    if reply is None:
        logger.warning("会话摘要调用失败 session=%s", session_id)
        services.record_aux_usage(session.binding.instance, "summary", 0, 0,
                                  usage_known=False, failed=True)
        return "failed"
    text = str(reply.text or "").strip()[:SUMMARY_MAX_CHARS]
    if not text:
        services.record_aux_usage(
            session.binding.instance, "summary", reply.prompt_tokens,
            reply.completion_tokens,
            usage_known=bool(getattr(reply, "usage_known", True)), failed=True)
        return "failed"
    services.record_aux_usage(
        session.binding.instance, "summary", reply.prompt_tokens,
        reply.completion_tokens,
        usage_known=bool(getattr(reply, "usage_known", True)), failed=False)
    session.summary = text
    session.save(update_fields=["summary"])
    return "ok"


@shared_task
def close_idle_sessions() -> int:
    """关闭超时会话并排摘要(GET 之外的唯一入口:``bot_close_idle_sessions`` 与 beat)。

    返回参数:
        本次关掉的会话数。

    使用示例:
        ``close_idle_sessions.delay()``(见 ``bot_close_idle_sessions`` 命令)

    备注信息:
        两个关闭条件(设计稿 §6.5):距最后一轮超过 ``BOT_SESSION_GAP_MIN`` 分钟,
        或本段已累计 ``MAX_TURNS_PER_SESSION`` 轮。只处理 ``active`` 绑定的会话 ——
        解绑之后的会话由解绑流程负责,这里再关一次也没有坏处,只是没有意义。
    """
    now = timezone.now()
    gap = timedelta(minutes=int(getattr(settings, "BOT_SESSION_GAP_MIN", 360)))
    closed = 0
    sessions = (BotSession.objects.filter(ended_at__isnull=True,
                                          binding__status=BotBinding.Status.ACTIVE)
                .select_related("binding"))
    for session in sessions.iterator():
        last = BotTurn.objects.filter(binding=session.binding).order_by("-created_at").first()
        anchor = last.created_at if last is not None else session.started_at
        idle = anchor is not None and (now - anchor) > gap
        if idle or session.turn_count > MAX_TURNS_PER_SESSION:
            session.ended_at = now
            session.save(update_fields=["ended_at"])
            summarize_session.apply_async(args=[session.pk])
            closed += 1
    if closed:
        logger.info("关闭空闲会话 %s 段", closed)
    return closed


# --- 主动消息(设计稿 §5.9)---
# 扫描模式一次最多排多少条:候选是「沉默超过门槛的绑定」,正常只有几十条;
# 给上限是为了某次配置写错(门槛设成 0 分钟)时不会一口气排爆队列。
PROACTIVE_BATCH = 200
# 跳过原因(任务返回值、日志与 bot_proactive_checkin 的清单共用这一份口径)
PROACTIVE_REASONS = {
    "not-active": "绑定不是 active",
    "never-talked": "对方还没发过消息",
    "too-recent": "距最后一条用户消息不足门槛",
    "already-proactive": "这期间已经主动发过、对方还没回",
    "opted-out": "用户关掉了主动消息",
    "daily-cap": "今天已经发到上限",
    "quiet": "静默时段",
    "model-down": "模型不可用",
    "no-topic": "上一轮用户明确取消话题或要求先不打扰",
}
# 只有这几种跳过值得打指标(与 issue 约定的标签域一致);其余原因只记日志
PROACTIVE_SKIP_LABELS = {
    "quiet": "skipped_quiet",
    "daily-cap": "skipped_cap",
    "already-proactive": "skipped_replied",
}


def proactive_candidates(now=None, limit: int = PROACTIVE_BATCH) -> list[BotBinding]:
    """按索引取出「沉默够久、且没关开关」的候选绑定。

    参数说明:
        now: 当前时间(带时区);``None`` 取 ``timezone.now()``。
        limit: 一次最多取多少条。

    返回参数:
        候选 ``BotBinding`` 列表(已 ``select_related`` 实例与原型),按最后用户消息时间升序。

    使用示例:
        ``for binding in proactive_candidates(): ...``(见 ``proactive_checkin``)

    备注信息:
        三个条件全部压在 ``bot_binding_proactive_scan_idx(status, proactive_opt_out,
        last_user_msg_at)`` 上:两个等值列在前、范围列在后,``order_by`` 也顺着索引,
        既不会全表扫、也不会额外排序。
        ``last_proactive_at`` 与当天上限**刻意不放进 SQL**:前者要比两列的大小、后者在 Redis,
        逐条判即可 —— 候选量是「沉默超过 6 小时的绑定」,不是全库。
    """
    current = now or timezone.now()
    cutoff = current - timedelta(hours=int(getattr(settings, "BOT_PROACTIVE_AFTER_HOURS", 6)))
    return list(
        BotBinding.objects.select_related("instance", "instance__persona")
        .filter(status=BotBinding.Status.ACTIVE, proactive_opt_out=False,
                last_user_msg_at__isnull=False, last_user_msg_at__lte=cutoff)
        .order_by("last_user_msg_at")[:max(1, int(limit))]
    )


def evaluate_proactive(binding, *, config=None, now=None) -> tuple[str, str]:
    """判一条绑定此刻能不能发主动消息(纯判定,不发消息、不写库)。

    参数说明:
        binding: ``BotBinding`` 实例。
        config: 默认模型配置;``None`` 时现取一条(判模型是否可用要用它)。
        now: 当前时间(带时区);``None`` 取 ``timezone.now()``。

    返回参数:
        ``(原因键, 说明)``:原因键为空串表示**可以发**;否则是 ``PROACTIVE_REASONS`` 的键,
        说明是给人看的一句话(带小时数 / 剩余额度 / 静默结束时刻)。

    使用示例:
        ``reason, detail = evaluate_proactive(binding, config=config)``
        (见 ``proactive_checkin`` 与 ``bot_proactive_checkin`` 命令)

    备注信息:
        判定顺序从便宜到贵:先看库里那几列,再看 Redis 计数,最后看静默时段与模型健康 ——
        前两条能挡掉绝大多数候选,不必为它们读 Redis 或问模型状态。
        放在独立函数里是为了让「任务怎么判」和「排查命令怎么判」**只有一份实现**:
        两边各写一版,迟早出现「dry-run 说能发、线上不发」。
    """
    current = now or timezone.now()
    if binding.status != BotBinding.Status.ACTIVE:
        return "not-active", f"绑定状态是 {binding.status}"
    if binding.last_user_msg_at is None:
        return "never-talked", "还没有用户消息"
    after_hours = int(getattr(settings, "BOT_PROACTIVE_AFTER_HOURS", 6))
    gap_minutes = int((current - binding.last_user_msg_at).total_seconds() // 60)
    if gap_minutes < after_hours * 60:
        return "too-recent", (f"距最后一条用户消息 {gap_minutes} 分钟,"
                              f"不足 {after_hours} 小时")
    if (binding.last_proactive_at is not None
            and binding.last_proactive_at >= binding.last_user_msg_at):
        # 发完没回就不再发:等对方下一次开口,计时重新开始
        return "already-proactive", f"上次主动消息在 {binding.last_proactive_at:%m-%d %H:%M}"
    if binding.proactive_opt_out:
        return "opted-out", "用户关掉了主动消息"
    cap = int(getattr(settings, "BOT_PROACTIVE_MAX_PER_DAY", 2))
    sent_today = services.proactive_count_today(binding.pk)
    if sent_today >= cap:
        return "daily-cap", f"今天已发 {sent_today} 条(上限 {cap})"
    if services.in_quiet_hours(current):
        resume = services.quiet_resume_at(current)
        stamp = f",{resume:%H:%M} 之后可发" if resume is not None else ""
        return "quiet", f"静默时段{stamp}"
    latest = (BotTurn.objects.filter(binding=binding, user_msg_id__isnull=False)
              .order_by("-pk").values_list("user_text", flat=True).first() or "")
    if any(cue in latest for cue in ("别打扰", "不要打扰", "别再提", "别主动找我", "计划取消了", "先别联系")):
        return "no-topic", PROACTIVE_REASONS["no-topic"]
    if config is None:
        config = routing.primary_config(routing.PURPOSE_CHAT)
    if not services.llm_available(config):
        return "model-down", "模型不可用(主动消息不补发,直接跳过)"
    return "", "可以发"


def _generate_proactive(binding, config, *, now=None) -> dict:
    """让模型写一条主动消息(复用轮次的拼装、解析与输出过滤)。

    参数说明:
        binding: ``BotBinding`` 实例。
        config: 可用的 ``BotModelConfig``。
        now: 当前时间(带时区);``None`` 取 ``timezone.now()``。

    返回参数:
        ``{"text", "prompt_tokens", "completion_tokens", "model", "error"}``;
        ``text`` 为空串表示这一轮放弃(模型不可用 / 输出为空 / 命中模板句或自曝)。

    使用示例:
        ``usage = _generate_proactive(binding, config)``(见 ``proactive_checkin``)

    备注信息:
        **不是** ``_respond`` 的另一个分支:``_respond`` 的一切都围绕「回应用户这句话」,
        而主动消息没有用户输入。这里复用的是它的零件 —— ``memory.retrieve`` 取上下文、
        ``agent.prompts.build_proactive_messages`` 拼 prompt、``chains.proactive_message``
        调模型、``parse_bubbles`` 解析并过滤输出 —— 发送也仍然走 ``_send_bubbles``。
        记忆关掉时**完全不检索**(§5.9 沿用 ``memory_enabled`` 的开关语义),摘要段也一并
        不再注入(``_recent_summaries`` 判同一个开关,S9 的层 B)—— 只带人设发,用户关了记忆
        却突然被提一句旧事,是最糟的体验。
        主动消息**不需要**「正在输入」:只有一条气泡,亮一下又不出声比不亮更怪。
    """
    current = now or timezone.now()
    # retrieve 内部也判开关,这里先判一层:关掉记忆的用户连一次函数调用都不该付。
    card, memories, topics = None, [], ()
    if memory.memory_enabled(binding):
        context = memory.retrieve(binding, "", now=current)
        card, memories = context.card, context.memories
        topics = context.scoped_topics
    messages, stats = agent_prompts.build_proactive_messages(
        binding, card=card, memories=memories,
        summaries=preferences.filter_background("", _recent_summaries(binding), topics), now=current)
    usage = {"text": "", "prompt_tokens": 0, "completion_tokens": 0, "model": "", "error": ""}
    started = time.monotonic()
    reply = chains.proactive_message(config, messages)
    if reply is None:
        logger.info("主动消息跳过:模型不可用 binding=%s", binding.pk)
        usage["error"] = "unavailable"
        return usage
    usage["prompt_tokens"] += reply.prompt_tokens
    usage["completion_tokens"] += reply.completion_tokens
    usage["model"] = reply.model
    bubbles, _mood, meta_hit = _parse_bubbles(reply.text)
    joined = " ".join(bubbles)

    def invalid():
        """首答与重试共用主动气泡边界。"""
        return meta_hit or len(bubbles) != 1 or len(joined) > 25 or safety.proactive_template_in(joined)

    if invalid():
        retry = chains.proactive_retry(config, messages)
        if retry is not None:
            usage["prompt_tokens"] += retry.prompt_tokens
            usage["completion_tokens"] += retry.completion_tokens
            bubbles, _mood, meta_hit = _parse_bubbles(retry.text)
            joined = " ".join(bubbles)
    if invalid():
        # 重生成一次仍不合格:这次不发 —— 宁可这次沉默,也不要发一句「在吗」
        reason = "meta" if meta_hit else ("template" if joined else "empty")
        logger.info("主动消息放弃:输出不合格(%s) binding=%s", reason, binding.pk)
        usage["error"] = reason
        return usage
    usage["text"] = bubbles[0]
    logger.info("主动消息生成完成 binding=%s latency=%sms stats=%s",
                binding.pk, int((time.monotonic() - started) * 1000), stats)
    return usage


def _proactive_current(binding, token: str) -> bool:
    """复查用户发言、开关、静默时段和生成时依赖的绑定快照。"""
    fresh = BotBinding.objects.filter(pk=binding.pk).first()
    if fresh is None or not services.globally_enabled():
        return False
    for field in ("last_user_msg_at", "last_bot_msg_at", "last_proactive_at",
                  "memory_revision", "memory_opt_out", "instance_id"):
        if getattr(binding, field) != getattr(fresh, field):
            return False
    reason, _ = evaluate_proactive(fresh, now=timezone.now())
    return not reason and not revisions.pending_clear(fresh.pk) and services.proactive_idle(fresh.pk, token)


def _send_proactive(binding, text: str, usage: dict, *, token: str) -> str:
    """把一条主动消息发出去,并落一轮 ``BotTurn``(``user_msg_id`` 为空)。

    参数说明:
        binding: ``BotBinding`` 实例。
        text: 要发的那一条气泡。
        token: 生成前获得的绑定轮次锁令牌。
        usage: ``_generate_proactive`` 的返回值(带 token 与模型名)。

    返回参数:
        ``sent`` / ``failed``。

    使用示例:
        ``outcome = _send_proactive(binding, usage["text"], usage, token=token)``

    备注信息:
        为什么要落轮次:``agent.prompts.history_messages`` 只读 ``status=sent`` 的轮次,
        不记的话,用户回一句「谢谢」时 bot 完全不知道自己刚才主动说过什么。
        ``user_msg_id`` 留空是主动消息的唯一标记(详见 ``bot/models.py`` 模块 docstring 第 6 条),
        统计「用户轮次」时按 ``user_msg_id__isnull=False`` 摘出去。
        发送失败**不重试**(沿用 ``_send_bubbles`` 的 3 次任务内重试就够了):下一次扫描
        自然还会再来一次,而且这一步不写 ``last_proactive_at``,对方真没收到还有机会。
        发出后同样回填 ``bot_msg_id``(取最后一条气泡的 id,见 ``_last_msg_id``):
        主动消息也走 ``agent.prompts.history_messages``,有 id 才能和 imserver 里的那条对上。
    """
    session = _open_session(binding)
    with transaction.atomic():
        turn = BotTurn.objects.create(
            binding=binding, session=session, user_msg_id=None, user_text="",
            status=BotTurn.Status.GENERATING, model=usage.get("model", ""),
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            memory_revision=int(binding.memory_revision or 0),
        )
        session.turn_count = session.turn_count + 1
        session.save(update_fields=["turn_count"])

    ok, reason, msg_ids = _send_bubbles(
        binding, [text], can_send=lambda: _proactive_current(binding, token))
    if reason == "stale":
        _finish(turn, BotTurn.Status.SKIPPED, bot_text="", skip_reason="stale")
        return "skipped:stale"
    if not ok:
        _finish(turn, BotTurn.Status.FAILED, bot_text=text, error=reason,
                skip_reason="unbound" if reason == "unbound" else "")
        services.observe_turn("failed")
        if reason == "unbound":
            # 用户已经解绑 / 拉黑:这段关系到此为止,别让下一次扫描再撞上来
            binding.status = BotBinding.Status.CLOSED
            binding.save(update_fields=["status", "updated_at"])
        return "failed"
    _finish(turn, BotTurn.Status.SENT, bot_text=text, error="",
            bot_msg_id=_last_msg_id(msg_ids))
    services.record_usage(binding.instance, turn.prompt_tokens, turn.completion_tokens)
    services.observe_turn("sent")
    return "sent"


@shared_task
def proactive_checkin(binding_id: int | None = None) -> str:
    """主动消息:对方沉默够久时,由 bot 先开口说一句(设计稿 §5.9)。

    参数说明:
        binding_id: ``BotBinding`` 主键;为空时是**扫描模式**(beat / 命令的入口),
            取候选并逐条排队,自己不生成任何内容。

    返回参数:
        单条模式:``sent`` / ``failed`` / ``skipped:<原因>``(原因见 ``PROACTIVE_REASONS``,
        另有 ``busy`` 与 ``generate``);
        扫描模式:``queued:<条数>`` / ``quiet``(整轮静默)/ ``disabled``(总开关关着)。

    使用示例:
        ``proactive_checkin.apply_async()``(见 ``CELERY_BEAT_SCHEDULE`` 与
        ``bot_proactive_checkin`` 命令);单条排查用
        ``proactive_checkin.apply_async(args=[binding_id])``

    备注信息:
        **模型不可用时直接跳过,不落 ``deferred``**:``deferred`` 的语义是「等模型恢复再补发」,
        而主动消息没有补发的意义 —— 三小时前想说的那句关心,现在补发只会更奇怪。
        静默时段同理:这次跳过,下次扫描自然接上(beat 每 30 分钟一次),
        不为「顺延」额外排定时器,否则就要维护第二套待发状态。
        单条模式先抢轮次锁再判定:抢不到说明用户正在聊,这时候插一句主动消息最不合适。
    """
    if not services.globally_enabled():
        return "disabled"
    if binding_id is None:
        return _scan_proactive()
    binding = (BotBinding.objects.select_related("instance", "instance__persona")
               .filter(pk=binding_id).first())
    if binding is None:
        return "skipped:missing"
    now = timezone.now()
    token = services.acquire_lock(binding.pk)
    if not token:
        return "skipped:busy"
    try:
        config = routing.primary_config(routing.PURPOSE_CHAT)
        reason, detail = evaluate_proactive(binding, config=config, now=now)
        if reason:
            label = PROACTIVE_SKIP_LABELS.get(reason)
            if label:
                metrics.BOT_PROACTIVE.labels(result=label).inc()
            logger.info("主动消息跳过 binding=%s 原因=%s(%s)", binding.pk, reason, detail)
            return f"skipped:{reason}"
        if not services.proactive_idle(binding.pk, token) or revisions.pending_clear(binding.pk):
            return "skipped:busy"
        usage = _generate_proactive(binding, config, now=now)
        if not str(usage.get("text") or "").strip():
            metrics.BOT_PROACTIVE.labels(result="failed").inc()
            return "skipped:generate"
        if not _proactive_current(binding, token):
            return "skipped:stale"
        outcome = _send_proactive(binding, usage["text"], usage, token=token)
        if outcome != "sent":
            metrics.BOT_PROACTIVE.labels(result="failed").inc()
            return outcome
        now = timezone.now()
        binding.last_proactive_at = now
        binding.last_bot_msg_at = now
        binding.save(update_fields=["last_proactive_at", "last_bot_msg_at", "updated_at"])
        sent_today = services.bump_proactive_count(binding.pk)
        metrics.BOT_PROACTIVE.labels(result="sent").inc()
        logger.info("主动消息已发出 binding=%s 今天第 %s 条", binding.pk, sent_today)
        return "sent"
    finally:
        services.release_lock(binding.pk, token)


def _scan_proactive() -> str:
    """扫描模式:取候选并逐条排队(静默时段整轮返回,不排任务)。

    返回参数:
        ``queued:<条数>`` / ``quiet``。

    使用示例:
        ``_scan_proactive()``(见 ``proactive_checkin`` 的无参分支)

    备注信息:
        静默时段在这里**整轮短路**:逐条进来再被 ``evaluate_proactive`` 拦下也能得到同样结果,
        但那样每晚会对同一批人各打一次「跳过」指标(30 分钟一次,一夜 16 次),
        把指标变成噪音。整轮跳过一次,日志里留一行就够排查。
    """
    now = timezone.now()
    if services.in_quiet_hours(now):
        logger.info("主动消息整轮跳过:静默时段,%s 之后继续", services.quiet_resume_at(now))
        return "quiet"
    candidates = proactive_candidates(now)
    for binding in candidates:
        proactive_checkin.apply_async(args=[binding.pk])
    if candidates:
        logger.info("主动消息扫描:排入 %s 条候选", len(candidates))
    return f"queued:{len(candidates)}"


# --- 对话原文保留期(设计稿 §6.5、§8.5):过期打码,不删行 ---
# 打码用的固定占位串,同时是「已打码」的唯一判据 —— 本单不动模型、不加 ``masked_at`` 列,
# 所以幂等只能靠「两列都已经等于它」来认。
TURN_MASKED_TEXT = "[已过期]"
# 每批打码多少行:一次 ``update()`` 全表会长时间锁行,也会把整张表读进内存。
TURN_MASK_BATCH = 500


def _mask_turn_batch(turn_ids: list[int]) -> int:
    """把一批轮次的原文换成占位串,返回真正被改动的行数。

    参数说明:
        turn_ids: 本批要打码的 ``BotTurn`` 主键列表。

    返回参数:
        实际被 ``update()`` 的行数(已被别的进程打过码的行不计入)。

    使用示例:
        ``_mask_turn_batch(batch)``(见 ``prune_turns`` 的分批循环)

    备注信息:
        ``update()`` 不走 ``save()``,所以 ``updated_at`` 保持原值 —— 打码不该让轮次看起来
        「刚被重写过」。条件里再排除一次已打码的行:并发跑两份时计数不会重复累加。
    """
    if not turn_ids:
        return 0
    updated = (BotTurn.objects.filter(pk__in=turn_ids)
               .exclude(user_text=TURN_MASKED_TEXT, bot_text=TURN_MASKED_TEXT)
               .update(user_text=TURN_MASKED_TEXT, bot_text=TURN_MASKED_TEXT))
    delivery.mask_turn_deliveries(turn_ids, TURN_MASKED_TEXT)
    BotInboundEvent.objects.filter(turn_id__in=turn_ids).exclude(text="").update(text="")
    return updated


@shared_task
def prune_turns(dry_run: bool = False, days: int | None = None) -> dict:
    """把超过保留期的对话原文打码(行与统计字段全部保留)。

    参数说明:
        dry_run: True 时只统计不写库,便于先确认规模。
        days: 覆盖 ``BOT_TURN_RETENTION_DAYS`` 的保留期(天);为空时读配置。

    返回参数:
        ``{"scanned": 保留期外的轮次总数, "masked": 本次(或将)打码的条数,
        "oldest" / "newest": 待打码轮次的时间范围(无待打码行时为 None),
        "cutoff": 本次使用的分界时刻}``。

    使用示例:
        ``prune_turns.delay()``(见 ``bot_prune_turns`` 命令);排查用
        ``prune_turns.apply(args=[True, 30])`` 只看 30 天的口径。

    备注信息:
        **打码不是删除**:``BotUsageDaily`` 的轮次统计、``BotCrisisEvent`` /
        ``BotProbeEvent`` 的关联、以及「这个用户聊了多久」都靠 ``BotTurn`` 行存在,
        删行会把这些一起带走。所以只把 ``user_text`` / ``bot_text`` 换成
        ``TURN_MASKED_TEXT``,``status`` / token / ``latency_ms`` / ``*_msg_id`` /
        ``created_at`` 原样保留。

        幂等靠占位串判定:两列都已经等于占位串就不再更新,所以连跑两次第二次
        ``masked == 0``;不新增 ``masked_at`` 列。

        主动消息轮次的 ``user_text`` 本来就是空串 —— 判据是「**两列都已打码**」而不是
        「任一列为空」,否则这类轮次的 ``bot_text`` 会永远留着原文。

        按主键升序游标分批(每批 ``TURN_MASK_BATCH`` 行)走 ``update()``,
        既不是逐行 ``save()``,也不是一次 update 全表。
    """
    retention_days = int(days if days is not None
                         else getattr(settings, "BOT_TURN_RETENTION_DAYS", 180))
    if retention_days <= 0:
        # 0 天等于「全部原文立刻打码」,只可能是参数写错:宁可失败,也不静默清空原文。
        raise ValueError(f"保留期必须是正整数天,拿到 {retention_days}")
    cutoff = timezone.now() - timedelta(days=retention_days)
    expired = BotTurn.objects.filter(created_at__lt=cutoff)
    pending = expired.exclude(user_text=TURN_MASKED_TEXT, bot_text=TURN_MASKED_TEXT)
    scanned = expired.count()
    oldest = pending.order_by("created_at").values_list("created_at", flat=True).first()
    newest = pending.order_by("-created_at").values_list("created_at", flat=True).first()
    if dry_run:
        masked = pending.count()
    else:
        masked = 0
        # 主键游标分批:每批是一次独立的 ``LIMIT 500`` 查询 + 一次 ``update()``。
        # 不用 ``iterator()`` —— MySQL 的流式游标在遍历途中再执行 ``update()`` 会撞上
        # 「Commands out of sync」,而这条任务是「边读边写」的。
        cursor = 0
        while True:
            batch = list(pending.filter(pk__gt=cursor).order_by("pk")
                         .values_list("pk", flat=True)[:TURN_MASK_BATCH])
            if not batch:
                break
            masked += _mask_turn_batch(batch)
            cursor = batch[-1]
        if masked:
            metrics.BOT_TURNS_MASKED.inc(masked)
        BotInboundEvent.objects.filter(
            status=BotInboundEvent.Status.PENDING, received_at__lt=cutoff,
        ).update(status=BotInboundEvent.Status.DROPPED, drop_reason="expired", text="")
        BotInboundEvent.objects.filter(received_at__lt=cutoff).exclude(text="").update(text="")
    if masked:
        logger.info("对话原文打码:scanned=%s masked=%s cutoff=%s dry_run=%s",
                    scanned, masked, cutoff.isoformat(), dry_run)
    return {"scanned": scanned, "masked": masked, "oldest": oldest,
            "newest": newest, "cutoff": cutoff}


@shared_task
def prune_tool_runs(dry_run: bool = False, days: int | None = None) -> dict:
    """删除超过保留期的 ``BotToolRun`` 记录(搭子扩展 P2,spec §7.1 建议 14 天)。

    参数说明:
        dry_run: True 时只统计不删除。
        days: 覆盖 ``BOT_TOOL_RETENTION_DAYS`` 的保留期(天);为空时读配置。

    返回参数:
        ``{"deleted": 本次(或将)删除的行数, "cutoff": 分界时刻}``。

    使用示例:
        ``prune_tool_runs.delay()``(见 ``manage.py bot_prune_tool_runs``)

    备注信息:
        只删工具运行记录,不动 ``BotTurn``:轮次另有 180 天原文打码口径。
        保留期必须为正整数天,给 0 直接报错(不静默清空整表)。
        记录本身不含参数与结果,所以删除只影响审计粒度,不涉及隐私内容。
    """
    retention = int(days if days is not None
                    else getattr(settings, "BOT_TOOL_RETENTION_DAYS", 14))
    if retention <= 0:
        raise ValueError(f"保留期必须是正整数天,拿到 {retention}")
    cutoff = timezone.now() - timedelta(days=retention)
    deleted = agent_tools.prune(dry_run=dry_run, days=retention)
    logger.info("工具运行记录清理:deleted=%s cutoff=%s dry_run=%s",
                deleted, cutoff.isoformat(), dry_run)
    return {"deleted": deleted, "cutoff": cutoff}


@shared_task
def prune_turn_traces(dry_run: bool = False, days: int | None = None) -> dict:
    """删除超过保留期的匿名运行追踪(P1-C 建议 14 天)。

    参数说明:
        dry_run: True 时只统计不删除。
        days: 覆盖 ``BOT_TRACE_RETENTION_DAYS`` 的保留期(天);为空时读配置。

    返回参数:
        ``{"deleted": 本次(或将)删除的追踪行数, "cutoff": 分界时刻}``。

    备注信息:
        只删 ``BotTurnTrace`` 元数据,不动 ``BotTurn``;账号注销 / 轮次删除由外键
        CASCADE 一并带走追踪行。保留期必须为正整数天,给 0 直接报错(不静默清空)。
    """
    from .models import BotTurnTrace

    retention = int(days if days is not None
                    else getattr(settings, "BOT_TRACE_RETENTION_DAYS", 14))
    if retention <= 0:
        raise ValueError(f"追踪保留期必须是正整数天,拿到 {retention}")
    cutoff = timezone.now() - timedelta(days=retention)
    queryset = BotTurnTrace.objects.filter(created_at__lt=cutoff)
    if dry_run:
        return {"deleted": queryset.count(), "cutoff": cutoff}
    deleted, _detail = queryset.delete()
    logger.info("运行追踪清理:deleted=%s cutoff=%s", deleted, cutoff.isoformat())
    return {"deleted": int(deleted), "cutoff": cutoff}


@shared_task
def purge_knowledge_index(version_key: str) -> str:
    """删掉某个旧知识发布版本的向量点(撤回 / 切版本后的异步清理)。

    参数说明:
        version_key: 旧发布版本指纹(``knowledge.current_version_key()`` 的结果)。

    返回参数:
        ``purged``(已清理)/ ``empty``(指纹为空)/ ``active``(当前版本)。

    使用示例:
        ``purge_knowledge_index.delay(old_key)``
        (见 ``bot/knowledge.py`` 的 ``schedule_index_purge``)

    备注信息:
        正确性不依赖这个任务:检索按当前版本指纹过滤,旧版本点本来就不可达;
        这里只是尽快把旧版本的向量从 Qdrant 删掉。
    """
    if not str(version_key or "").strip():
        return "empty"
    # 任务等待期间可能已经回切到这个版本。
    if version_key == knowledge.current_version_key():
        return "active"
    knowledge.purge_vector_index(version_key)
    return "purged"
