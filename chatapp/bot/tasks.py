"""bot 的 Celery 任务入口。

设计要点:
    1. **所有第三方调用都在这里**(模型、以后的 Qdrant):响应路径只入队,不等结果;
    2. 任务参数只传 id(``binding_id`` / ``config_id`` / ``turn_id``),任务体内自己查库 ——
       与 ``im/tasks.py`` 同一条纪律;
    3. 队列归属由 ``CELERY_TASK_ROUTES`` 的 ``bot.tasks.*`` 通配决定(``bot`` 队列),
       新增任务不必回去改路由表。

关联文档:
    - 设计与决策:docs/superpowers/specs/2026-12-03-emotion-bot-design.md(§8.3)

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
"""

import logging
import time
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from config import metrics
from im import tasks as im_tasks

from . import llm, prompt, safety, selection, services
from .models import (BotBinding, BotCrisisEvent, BotModelConfig, BotSession, BotTurn)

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
        config = services.default_config()
    else:
        config = BotModelConfig.objects.filter(pk=config_id).first()
    if config is None:
        logger.info("模型健康探针跳过:还没有 BotModelConfig")
        return "no-config"
    was_available = services.llm_available(config)
    ok = llm.probe(config)
    metrics.BOT_PROBE.labels(result="ok" if ok else "fail").inc()
    available = services.record_probe(config.pk, ok)
    services.refresh_online()
    if available and not was_available:
        # 0 → 1:模型刚恢复,把积压的 deferred 轮次按 binding 合并补发(设计稿 §5.8)
        for bot_uid in services.bot_uids():
            resume_deferred.apply_async(args=[bot_uid])
    if not ok:
        logger.warning("模型探针失败 config=%s model=%s", config.pk, config.chat_model)
    return "ok" if available else "down"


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


def _send_bubbles(binding, bubbles: list[str]) -> tuple[bool, str]:
    """按打字节奏把气泡一条条发出去,失败在任务内重试。

    参数说明:
        binding: ``BotBinding`` 实例(取两端账号 id)。
        bubbles: 要发的气泡列表(已过滤、已截断)。

    返回参数:
        ``(是否全部发出, 失败原因)``;原因是 ``unbound``(已解除绑定)/ ``im``(IM 侧故障)
        或空串(成功)。

    使用示例:
        ``ok, reason = _send_bubbles(binding, parsed)``(见 ``_respond``)

    备注信息:
        失败分两类:重试后仍失败时**回读库**看绑定是否已结束 —— 结束了就是「用户解绑/拉黑」
        (不重试、置 ``unbound``),没结束就是 IM 侧故障。之所以回读库而不是解析 imserver 的
        40302:im 侧的 helper 对外只回 ``True`` / ``False``(对外永不抛异常那条纪律)。
    """
    bot_user_id = binding.instance.user_id
    for index, bubble in enumerate(bubbles):
        _sleep(_typing_delay(bubble) if index == 0 else _bubble_gap(index - 1))
        for attempt in range(1, SEND_ATTEMPTS + 1):
            if im_tasks.send_text_to_user_now(bot_user_id, binding.user_id, bubble):
                break
            logger.warning("bot 回复发送失败 binding=%s attempt=%s", binding.pk, attempt)
            if attempt < SEND_ATTEMPTS:
                _sleep(2.0 ** (attempt - 1))
        else:
            fresh = BotBinding.objects.filter(pk=binding.pk).select_related("instance").first()
            if fresh is None or fresh.status != BotBinding.Status.ACTIVE:
                return False, "unbound"
            return False, "im"
    return True, ""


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
    """回复发出后把「记忆抽取」排进队列(P1 接 Qdrant 后真正落库)。

    参数说明:
        turn: 刚发出去的 ``BotTurn``。

    返回参数:
        无返回值。

    使用示例:
        ``_schedule_memory(turn)``(见 ``_respond``)

    备注信息:
        记忆存在 Qdrant(设计稿 §0.2),P0 还没有那一层,所以这里只做开关判断 + debug 日志。
        调用点先摆好,是为了让 P1 只改本函数、不动轮次主流程;``memory_opt_out`` 与
        ``BOT_MEMORY_ENABLED`` 任一关着就一次抽取都不排。
    """
    if turn.binding.memory_opt_out or not bool(getattr(settings, "BOT_MEMORY_ENABLED", True)):
        return
    logger.debug("记忆抽取待接入(P1):turn=%s", turn.pk)


def _respond(binding, turn: BotTurn, prefix: str = "") -> str:
    """一轮的核心:危机 → 健康 → 生成 → 过滤 → 分条发送 → 记账。

    参数说明:
        binding: ``BotBinding`` 实例。
        turn: 已落库的 ``BotTurn``(``status=pending``)。
        prefix: 要拼在第一条气泡前的交代(恢复补发时用「刚在忙」这类措辞);正常轮次传空。

    返回参数:
        ``sent`` / ``skipped`` / ``deferred`` / ``failed``(与轮次终态同名,便于日志与指标对齐)。

    使用示例:
        ``_respond(binding, turn)``(见 ``handle_turn`` 与 ``resume_deferred``)

    备注信息:
        **危机判定在模型健康检查之前**:模型挂了也要先把安全回复发出去 —— 固定文案不需要模型。
        模型不可用时进 ``deferred`` 而不是 ``failed``:它不是这一轮的问题,恢复后要补。
    """
    hit = safety.detect_crisis(turn.user_text)
    if hit is not None:
        metrics.BOT_CRISIS.inc()
        bubbles = safety.crisis_bubbles(hit["level"])
        _record_crisis(binding, turn, hit)
        ok, reason = _send_bubbles(binding, bubbles)
        _finish(turn, BotTurn.Status.SKIPPED, bot_text="\n".join(bubbles),
                skip_reason="crisis", error="" if ok else reason)
        services.observe_turn("skipped")
        return "skipped"

    config = services.default_config()
    probe = safety.classify_probe(turn.user_text)
    if probe is not None:
        attempt = services.bump_probe_count(binding.pk)
        action = safety.probe_action(probe["category"], attempt)
        safety.note_probe(binding, turn, probe, action)
        if action in ("deny", "degrade"):
            # 不交给模型自由发挥:固定模板短句否认 + 转移(设计稿 §5.7)
            bubbles = safety.probe_reply(probe["category"], attempt)
            ok, reason = _send_bubbles(binding, bubbles)
            _finish(turn, BotTurn.Status.SKIPPED, bot_text="\n".join(bubbles),
                    skip_reason="probe", error="" if ok else reason)
            services.observe_turn("skipped")
            return "skipped"

    if not services.llm_available(config):
        _finish(turn, BotTurn.Status.DEFERRED, error="model unavailable")
        metrics.BOT_DEFERRED.labels(result="deferred").inc()
        services.observe_turn("deferred")
        return "deferred"

    messages = None
    if not str(turn.bot_text or "").strip():
        started = time.monotonic()
        _finish(turn, BotTurn.Status.GENERATING)
        messages, stats = prompt.build_messages(binding, turn.user_text)
        try:
            result = llm.chat_complete(config, messages)
        except llm.LlmUnavailable as exc:
            logger.warning("模型不可用,binding=%s 进 deferred:%s", binding.pk, exc)
            _finish(turn, BotTurn.Status.DEFERRED, error=str(exc)[:200])
            metrics.BOT_DEFERRED.labels(result="deferred").inc()
            services.observe_turn("deferred")
            return "deferred"
        except crypto_error() as exc:      # 密钥解不开:配置问题,不是抖动,不重试
            logger.error("模型密钥不可用,binding=%s", binding.pk)
            _finish(turn, BotTurn.Status.FAILED, error=str(exc)[:200])
            services.observe_turn("failed")
            return "failed"
        latency_ms = int((time.monotonic() - started) * 1000)
        turn.model = result.model
        turn.prompt_tokens = result.prompt_tokens
        turn.completion_tokens = result.completion_tokens
        turn.latency_ms = latency_ms
        raw = result.text
        logger.info("模型返回 binding=%s tokens=%s/%s latency=%sms stats=%s",
                    binding.pk, result.prompt_tokens, result.completion_tokens,
                    latency_ms, stats)
    else:
        # 重试场景:已经有正文(上次发送失败),不再花一次模型调用
        raw = turn.bot_text
        turn.bot_text = ""

    bubbles, mood, meta_hit = _parse_bubbles(raw)
    if meta_hit and messages:
        # 输出自曝:先重生成一次(设计稿 §5.7),仍命中就换安全句
        metrics.BOT_JAILBREAK.labels(action="refuse").inc()
        logger.warning("输出命中自曝,重生成一次 binding=%s", binding.pk)
        retry = _regenerate(config, messages)
        if retry is not None:
            turn.prompt_tokens += retry.prompt_tokens
            turn.completion_tokens += retry.completion_tokens
            bubbles, retry_mood, meta_hit = _parse_bubbles(retry.text)
            mood = retry_mood if retry_mood is not None else mood
    if meta_hit or not bubbles:
        bubbles = [safety.SAFE_FALLBACK]
    if prefix:
        # 延迟措辞拼进第一条:先说「刚在忙」,再回内容 —— 单独多发一条会像机器人报时
        bubbles = [prefix, *bubbles[:2]]

    ok, reason = _send_bubbles(binding, bubbles)
    joined = "\n".join(bubbles)
    if not ok:
        _finish(turn, BotTurn.Status.FAILED, bot_text=joined, error=reason,
                skip_reason="unbound" if reason == "unbound" else "")
        services.observe_turn("failed")
        if reason == "unbound":
            # 用户已经解绑 / 拉黑:结束这段关系,后续事件不再生成
            binding.status = BotBinding.Status.CLOSED
            binding.save(update_fields=["status", "updated_at"])
        return "failed"

    _finish(turn, BotTurn.Status.SENT, bot_text=joined, error="")
    if mood is not None:
        services.store_mood(binding, mood)
    binding.last_bot_msg_at = timezone.now()
    binding.save(update_fields=["last_bot_msg_at", "updated_at"])
    services.record_usage(binding.instance, turn.prompt_tokens, turn.completion_tokens)
    services.observe_turn("sent")
    _schedule_memory(turn)
    return "sent"


def crypto_error():
    """返回「密钥解不开」那个异常类(局部导入,避免模块级拉起 cryptography)。

    返回参数:
        异常类 ``BotSecretError``。

    使用示例:
        ``except crypto_error() as exc:``(见 ``_respond``)

    备注信息:
        包一层的理由是依赖方向:``bot.crypto`` 只在真要用的时候再 import,
        启动期不为它付出导入成本(与 ``services._redis_client`` 同一手法)。
    """
    from .crypto import BotSecretError

    return BotSecretError


def _parse_bubbles(raw: str) -> tuple[list[str], int | None, bool]:
    """解析模型输出并逐条清洗,顺带报告有没有「自曝」命中。

    参数说明:
        raw: 模型返回的正文(约定是 ``{"bubbles": [...], "mood": 4}``)。

    返回参数:
        ``(气泡列表, mood, 是否命中自曝)``;气泡已去 PII、已按 ``BOT_MAX_OUTPUT_CHARS`` 截断。

    使用示例:
        ``bubbles, mood, meta_hit = _parse_bubbles(raw)``(见 ``_respond``)

    备注信息:
        命中自曝时**不在这里换文案**:调用方要先试一次重生成,这条口径只写在 ``_respond``
        一处,免得两处各自决定「什么时候放弃」。
    """
    bubbles, mood = prompt.parse_reply(raw)
    limit = int(getattr(settings, "BOT_MAX_OUTPUT_CHARS", 300))
    cleaned: list[str] = []
    meta_hit = False
    for item in bubbles:
        text, problems = safety.filter_output(item)
        if "meta" in problems:
            meta_hit = True
        text = text[:limit].strip()
        if text:
            cleaned.append(text)
    return cleaned, mood, meta_hit


def _regenerate(config, messages: list[dict]):
    """带着一句追加约束再问一次模型(输出自曝时用)。

    参数说明:
        config: ``BotModelConfig`` 实例。
        messages: 本轮已经拼好的消息数组。

    返回参数:
        ``ChatResult``;再问一次也失败时返回 ``None``(调用方按「仍命中」处理)。

    使用示例:
        ``retry = _regenerate(config, messages)``(见 ``_respond``)

    备注信息:
        只重生成**一次**:第二次还自曝说明这个模型在这条 prompt 上不可靠,继续重试只会
        烧钱并拖长延迟,不如直接换安全句。
    """
    nudge = ("刚才那句话里提到了不该提的东西。现在只以当事人的口吻重说一句口语化的回应,"
             "不要提任何技术词、不要解释、不要道歉。")
    try:
        return llm.chat_complete(config, [*messages, {"role": "system", "content": nudge}])
    except (llm.LlmError, crypto_error()) as exc:
        logger.warning("重生成失败,改用安全句:%s", exc)
        return None


def _record_crisis(binding, turn: BotTurn, hit: dict) -> None:
    """写一条危机事件并抬升绑定的风险等级。

    参数说明:
        binding: ``BotBinding`` 实例。
        turn: 触发这一轮的 ``BotTurn``。
        hit: ``safety.detect_crisis`` 的返回值。

    返回参数:
        无返回值。

    使用示例:
        ``_record_crisis(binding, turn, hit)``(见 ``_respond``)

    备注信息:
        命中词只进 ``BotCrisisEvent``(运营必看),不进 prompt、不回显给用户。
        风险等级只升不降:``high`` 不会被后续的 ``watch`` 覆盖 —— 降级要人来判断。
    """
    BotCrisisEvent.objects.create(
        binding=binding, turn=turn, matched_terms=hit.get("terms") or [],
        action=f"template:{hit.get('level', '')}",
    )
    target = safety.RISK_OF_LEVEL.get(hit.get("level", ""), BotBinding.RiskLevel.WATCH)
    rank = {BotBinding.RiskLevel.NONE: 0, BotBinding.RiskLevel.WATCH: 1,
            BotBinding.RiskLevel.HIGH: 2}
    if rank.get(target, 0) > rank.get(binding.risk_level, 0):
        binding.risk_level = target
        binding.save(update_fields=["risk_level", "updated_at"])


@shared_task
def handle_turn(binding_id: int) -> str:
    """一轮的总编排:释放去抖 → 抢锁 → 聚合连发 → 落轮次 → 交给 ``_respond``。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        ``busy``(有并发轮次)/ ``empty``(没有待处理消息)/ ``duplicate``(首条消息已处理过)
        / ``non_text``(只有图片语音)/ ``disabled``(全局开关关着)或 ``_respond`` 的结果。

    使用示例:
        ``handle_turn.apply_async(args=[binding.pk], countdown=1.2)``
        (见 ``bot/internal.py`` 的 ``handle_new_message``)

    备注信息:
        锁在 ``finally`` 里释放,崩溃时靠 90 秒 TTL 自愈;收尾会重新抢一次 tick ——
        这一轮跑的时候又来了消息,不能把它们卡在列表里。
    """
    if not services.globally_enabled():
        return "disabled"
    binding = (BotBinding.objects.select_related("instance", "instance__persona")
               .filter(pk=binding_id, status=BotBinding.Status.ACTIVE).first())
    if binding is None:
        return "empty"

    services.release_tick(binding_id)
    token = services.acquire_lock(binding_id)
    if not token:
        # 已经有并发轮次在跑:它会顺手把新来的消息一起处理掉
        return "busy"
    try:
        items = services.pop_pending(binding_id)
        if not items:
            return "empty"
        merged = "\n".join(str(item.get("text") or "") for item in items
                           if str(item.get("text") or "").strip())
        first = items[0]
        session = _open_session(binding)
        try:
            with transaction.atomic():
                turn = BotTurn.objects.create(
                    binding=binding, session=session,
                    user_msg_id=int(first["msg_id"]), user_text=merged,
                    status=BotTurn.Status.PENDING,
                )
                session.turn_count = session.turn_count + 1
                session.save(update_fields=["turn_count"])
        except IntegrityError:
            # 同一首条消息已经对应过一轮(事件重投 / 人工重放),不再生成第二份回复
            metrics.BOT_TURNS.labels(status="duplicate").inc()
            return "duplicate"
        binding.last_user_msg_at = timezone.now()
        binding.save(update_fields=["last_user_msg_at", "updated_at"])

        if all(str(item.get("kind") or "text") == "non_text" for item in items):
            # 只有图片 / 语音:按规则不回,但给一次限频的兜底提示
            _finish(turn, BotTurn.Status.SKIPPED, skip_reason="non_text")
            services.observe_turn("skipped")
            if services.should_send_hint(binding.pk):
                _send_bubbles(binding, [NON_TEXT_HINT])
            return "non_text"

        metrics.BOT_TURNS.labels(status="pending").inc()
        return _respond(binding, turn)
    finally:
        services.release_lock(binding_id, token)
        # 这期间又来了消息:重新排一轮,别让它们卡在列表里
        if services.claim_tick(binding_id):
            delay = max(0.0, float(getattr(settings, "BOT_DEBOUNCE_MS", 1200)) / 1000.0)
            handle_turn.apply_async(args=[binding_id], countdown=delay)


@shared_task
def resume_deferred(bot_user_id: int) -> str:
    """模型恢复后,把该 bot 名下积压的 deferred 轮次合并补发(设计稿 §5.8)。

    参数说明:
        bot_user_id: bot 的账号 id(``BotInstance.user_id``),不是 binding id。

    返回参数:
        ``resumed``(补了几轮)/ ``none``(没有可补的)/ ``expired``(全部超过补发窗口)。

    使用示例:
        ``resume_deferred.delay(bot_user_id)``(见 ``probe_llm`` 的恢复分支)

    备注信息:
        **按 binding 合并而不是逐条补发**:只取最近一条 deferred,更早的标 ``superseded``,
        文本并进最近那条一起回 —— 否则恢复瞬间会喷出十几条互相矛盾的消息。
        距离首条超过 ``BOT_DEFER_MAX_HOURS`` 的直接标 ``expired`` 不补,用户再发新消息按新轮次处理。
    """
    resumed = 0
    expired = 0
    max_hours = int(getattr(settings, "BOT_DEFER_MAX_HOURS", 24))
    bindings = (BotBinding.objects.select_related("instance", "instance__persona")
                .filter(instance__user_id=bot_user_id, status=BotBinding.Status.ACTIVE))
    for binding in bindings:
        turns = list(BotTurn.objects.filter(binding=binding, status=BotTurn.Status.DEFERRED)
                     .order_by("-created_at", "-id"))
        if not turns:
            continue
        newest, older = turns[0], turns[1:]
        waited = timezone.now() - newest.created_at
        if waited > timedelta(hours=max_hours):
            for turn in turns:
                _finish(turn, BotTurn.Status.SKIPPED, skip_reason="expired")
                metrics.BOT_DEFERRED.labels(result="expired").inc()
            expired += 1
            continue
        if older:
            merged = "\n".join(item.user_text for item in list(reversed(older)) + [newest]
                               if str(item.user_text or "").strip())
            for turn in older:
                _finish(turn, BotTurn.Status.SUPERSEDED)
            newest.user_text = merged
            newest.save(update_fields=["user_text", "updated_at"])
        note = _late_note(int(waited.total_seconds() // 60))
        outcome = _respond(binding, newest, prefix=note)
        if outcome == "sent":
            resumed += 1
            metrics.BOT_DEFERRED.labels(result="resumed").inc()
    if resumed:
        return "resumed"
    return "expired" if expired else "none"
