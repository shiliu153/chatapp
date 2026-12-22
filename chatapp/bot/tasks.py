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

from . import knowledge, llm, memory, orchestrator, prompt, purge, revisions, safety, selection, services, tools
from .models import (BotBinding, BotCrisisEvent, BotEmbeddingConfig, BotMemoryPurge,
                     BotModelConfig, BotSession, BotTurn)
from .orchestrator import parse_bubbles as _parse_bubbles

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
EXTRACT_TEMPERATURE = 0.2       # 抽取要的是「照着原文抄」,不是发挥
EXTRACT_MAX_ITEMS = 3           # 单轮最多收几条
EXTRACT_MIN_CONFIDENCE = 0.6    # 低于它就当模型在猜
EXTRACT_MIN_SALIENCE = 2        # 1 分的记忆活不过一周,不值得占 prompt
EXTRACT_MIN_PINNED_SALIENCE = 5 # 用户明确说「记住」时强制拉满
# 明确要求记住 / 忘掉的措辞:只认这两种,避免「你还记得我名字吗」把无关记忆置顶
REMEMBER_CUES = ("记住", "别忘")
FORGET_CUES = ("忘掉", "忘记", "别记着", "不要记")

# --- 会话摘要(设计稿 §6.5)---
SUMMARY_TEMPERATURE = 0.2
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


def _send_bubbles(binding, bubbles: list[str]) -> tuple[bool, str, list[int]]:
    """按打字节奏把气泡一条条发出去,失败在任务内重试,顺带收集每条的消息 id。

    参数说明:
        binding: ``BotBinding`` 实例(取两端账号 id)。
        bubbles: 要发的气泡列表(已过滤、已截断)。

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


def _respond(binding, turn: BotTurn, prefix: str = "",
             started_at: float | None = None) -> str:
    """一轮的核心:危机 → 试探 → 健康 → 生成 → 过滤 → 分条发送 → 记账。

    参数说明:
        binding: ``BotBinding`` 实例。
        turn: 已落库的 ``BotTurn``(``status=pending``)。
        prefix: 要拼在第一条气泡前的交代(恢复补发时用「刚在忙」这类措辞);正常轮次传空。
        started_at: 拿锁时刻(``time.monotonic()``);增强路径的整轮硬时限从它起算。

    返回参数:
        ``sent`` / ``skipped`` / ``deferred`` / ``failed``(与轮次终态同名,便于日志与指标对齐)。

    使用示例:
        ``_respond(binding, turn)``(见 ``handle_turn`` 与 ``resume_deferred``)

    备注信息:
        **危机判定在模型健康检查之前**:模型挂了也要先把安全回复发出去 —— 固定文案不需要模型。
        生成部分交给 ``orchestrator.generate``;这里保留危机、试探、健康检查、输出纠偏、发送、
        ``_finish`` 与记账。每次拿到候选输出后都复查绑定状态与 ``memory_revision``:版本变了就
        丢弃旧上下文与候选输出(预算允许按新权限重生成,否则 ``skipped`` 且不发送)。
    """
    hit = safety.detect_crisis(turn.user_text)
    if hit is not None:
        metrics.BOT_CRISIS.inc()
        bubbles = safety.crisis_bubbles(hit["level"])
        _record_crisis(binding, turn, hit)
        ok, reason, msg_ids = _send_bubbles(binding, bubbles)
        _finish(turn, BotTurn.Status.SKIPPED, bot_text="\n".join(bubbles),
                skip_reason="crisis", error="" if ok else reason,
                bot_msg_id=_last_msg_id(msg_ids))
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
            ok, reason, msg_ids = _send_bubbles(binding, bubbles)
            _finish(turn, BotTurn.Status.SKIPPED, bot_text="\n".join(bubbles),
                    skip_reason="probe", error="" if ok else reason,
                    bot_msg_id=_last_msg_id(msg_ids))
            services.observe_turn("skipped")
            return "skipped"

    if not services.llm_available(config):
        _finish(turn, BotTurn.Status.DEFERRED, error="model unavailable")
        metrics.BOT_DEFERRED.labels(result="deferred").inc()
        services.observe_turn("deferred")
        return "deferred"

    budget = orchestrator.TurnBudget.for_binding(binding, started_at=started_at)
    bubbles: list[str] = []
    mood: int | None = None
    meta_hit = False
    typing_started: float | None = None
    generation_started = time.monotonic()
    if str(turn.bot_text or "").strip() and not orchestrator.revision_matches(turn):
        logger.info("重试正文因记忆版本变化作废 binding=%s turn=%s", binding.pk, turn.pk)
        turn.bot_text = ""

    while True:
        if not str(turn.bot_text or "").strip():
            _finish(turn, BotTurn.Status.GENERATING)
            if typing_started is None:
                # 「正在输入」在调模型之前亮起:bot 账号永远没有 WS 连接,发不出上行 typing 帧,
                # 只能由这里替它走 imserver 的内部接口(设计稿 §5.6)。可丢信号 —— 返回 False
                # 不改轮次状态、不重试;危机与防破甲分支不生成回复,所以不走这段。
                im_tasks.typing_now(binding.instance.user_id, binding.user_id)
                typing_started = time.monotonic()
            generation = orchestrator.generate(binding, turn, config=config, budget=budget)
            if generation.status == orchestrator.FINAL:
                _record_knowledge_snapshot(turn, generation.knowledge_version)
            if generation.status == orchestrator.DEFERRED:
                _finish(turn, BotTurn.Status.DEFERRED, error=generation.error[:200])
                metrics.BOT_DEFERRED.labels(result="deferred").inc()
                services.observe_turn("deferred")
                return "deferred"
            if generation.status == orchestrator.FAILED:
                _finish(turn, BotTurn.Status.FAILED, error=generation.error[:200])
                services.observe_turn("failed")
                return "failed"
            if generation.status != orchestrator.FINAL:
                reason = generation.skip_reason or "memory_changed"
                logger.info("轮次作废:记忆权限变化 binding=%s turn=%s reason=%s",
                            binding.pk, turn.pk, reason)
                _finish(turn, BotTurn.Status.SKIPPED, skip_reason=reason)
                services.observe_turn("skipped")
                return "skipped"
            turn.model = generation.model
            turn.prompt_tokens += generation.prompt_tokens
            turn.completion_tokens += generation.completion_tokens
            turn.latency_ms = int((time.monotonic() - generation_started) * 1000)
            bubbles, mood, meta_hit = generation.bubbles, generation.mood, generation.meta_hit
            messages = generation.messages
            logger.info("模型返回 binding=%s tokens=%s/%s latency=%sms stats=%s",
                        binding.pk, turn.prompt_tokens, turn.completion_tokens,
                        turn.latency_ms, generation.stats)
            if meta_hit and messages:
                # 输出自曝:先重生成一次(设计稿 §5.7),仍命中就换安全句
                metrics.BOT_JAILBREAK.labels(action="refuse").inc()
                logger.warning("输出命中自曝,重生成一次 binding=%s", binding.pk)
                retry = _regenerate(config, messages, budget=budget)
                if retry is not None:
                    turn.prompt_tokens += retry.prompt_tokens
                    turn.completion_tokens += retry.completion_tokens
                    if generation.knowledge is not None:
                        # 带帮助资料的重生成同样要校验 source_ids 与引用,不能丢了引用就发
                        bubbles, retry_mood, meta_hit = orchestrator.finalize_knowledge_reply(
                            retry.text, generation.knowledge)
                    else:
                        bubbles, retry_mood, meta_hit = orchestrator.parse_bubbles(retry.text)
                    mood = retry_mood if retry_mood is not None else mood
        else:
            # 重试场景:已经有正文(上次发送失败),不再花一次模型调用
            raw = turn.bot_text
            turn.bot_text = ""
            bubbles, mood, meta_hit = orchestrator.parse_bubbles(raw)

        checked = _check_before_send(binding, turn)
        if checked == "unbound":
            _finish(turn, BotTurn.Status.SKIPPED, skip_reason="unbound")
            services.observe_turn("skipped")
            return "skipped"
        if checked == "changed":
            if budget.can_call_model():
                continue
            _finish(turn, BotTurn.Status.SKIPPED, skip_reason="memory_changed")
            services.observe_turn("skipped")
            return "skipped"
        if checked == "knowledge_changed":
            # 生成后 / 发送前知识发布版本变了(撤回、回切):旧正文与旧引用一起作废
            if budget.can_call_model():
                turn.bot_text = ""
                continue
            bubbles, mood, meta_hit = [knowledge.fallback_reply("stale")], None, False
            _record_knowledge_snapshot(turn, "")
            break
        break

    if meta_hit or not bubbles:
        bubbles = [safety.SAFE_FALLBACK]
    if prefix:
        # 延迟措辞拼进第一条:先说「刚在忙」,再回内容 —— 单独多发一条会像机器人报时
        bubbles = [prefix, *bubbles[:2]]

    if typing_started is not None and _typing_refresh_due(typing_started):
        # 生成耗时超过一个去抖窗口,首条气泡前再补一次「正在输入」——
        # imserver 侧不落库,重复发无害(设计稿 §5.6)。
        im_tasks.typing_now(binding.instance.user_id, binding.user_id)

    ok, reason, msg_ids = _send_bubbles(binding, bubbles)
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

    _finish(turn, BotTurn.Status.SENT, bot_text=joined, error="",
            bot_msg_id=_last_msg_id(msg_ids))
    if mood is not None:
        services.store_mood(binding, mood)
    binding.last_bot_msg_at = timezone.now()
    binding.save(update_fields=["last_bot_msg_at", "updated_at"])
    services.record_usage(binding.instance, turn.prompt_tokens, turn.completion_tokens)
    services.observe_turn("sent")
    _schedule_memory(turn)
    return "sent"


def _record_knowledge_snapshot(turn: BotTurn, version_key: str) -> None:
    """把本轮依据的知识发布版本指纹写到轮次上(只写这一列,变化时才写)。

    参数说明:
        turn: 当前 ``BotTurn``。
        version_key: 本轮检索时的发布版本指纹;空串表示这一轮没用知识库。

    返回参数:
        无返回值。

    使用示例:
        ``_record_knowledge_snapshot(turn, generation.knowledge_version)``

    备注信息:
        发送前与发送失败重试时都用它跟当前发布版本比对(spec §3.1、§7.1):
        撤回后旧正文不许再发,缓存里的旧索引也不会被取回。
    """
    value = str(version_key or "")
    if str(getattr(turn, "knowledge_version", "") or "") == value:
        return
    turn.knowledge_version = value
    turn.save(update_fields=["knowledge_version"])


def _check_before_send(binding, turn: BotTurn) -> str:
    """发送前复查绑定状态与记忆版本(候选输出有没有作废)。

    参数说明:
        binding: ``BotBinding`` 实例(只取主键)。
        turn: 当前 ``BotTurn``(``memory_revision`` 是上下文依据的版本快照)。

    返回参数:
        ``""`` 表示可以发;``"unbound"`` 表示绑定已结束;``"changed"`` 表示记忆版本已变;
        ``"knowledge_changed"`` 表示本轮引用的知识发布版本已变(撤回 / 回切)。

    使用示例:
        ``checked = _check_before_send(binding, turn)``(见 ``_respond``)

    备注信息:
        只查两列,不加载整行。绑定已结束时**不发送**:用户已经解绑的回复发出去只会更奇怪。
    """
    fresh = (BotBinding.objects.filter(pk=binding.pk)
             .values_list("status", "memory_revision").first())
    if fresh is None or fresh[0] != BotBinding.Status.ACTIVE:
        return "unbound"
    if int(fresh[1] or 0) != int(getattr(turn, "memory_revision", 0) or 0):
        return "changed"
    snapshot = str(getattr(turn, "knowledge_version", "") or "").strip()
    if snapshot and knowledge.current_version_key() != snapshot:
        return "knowledge_changed"
    return ""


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


def _regenerate(config, messages: list[dict], budget=None):
    """带着一句追加约束再问一次模型(输出自曝时用)。

    参数说明:
        config: ``BotModelConfig`` 实例。
        messages: 本轮已经拼好的消息数组。
        budget: ``TurnBudget``;给了就共用「单轮最多两次模型请求」的额度与收紧后的超时。

    返回参数:
        ``ChatResult``;再问一次也失败或额度已用尽时返回 ``None``(调用方按「仍命中」处理)。

    使用示例:
        ``retry = _regenerate(config, messages)``(见 ``_respond``)

    备注信息:
        只重生成**一次**:第二次还自曝说明这个模型在这条 prompt 上不可靠,继续重试只会
        烧钱并拖长延迟,不如直接换安全句。增强路径下它也要先申请模型调用额度。
    """
    nudge = ("刚才那句话里提到了不该提的东西。现在只以当事人的口吻重说一句口语化的回应,"
             "不要提任何技术词、不要解释、不要道歉。")
    if budget is not None and not budget.take_model_call():
        return None
    kwargs = {}
    if budget is not None:
        kwargs["timeout"] = budget.io_timeout()
        kwargs["attempts"] = budget.attempts()
    try:
        return llm.chat_complete(config, [*messages, {"role": "system", "content": nudge}], **kwargs)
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
    _raise_risk(binding, safety.RISK_OF_LEVEL.get(hit.get("level", ""),
                                                  BotBinding.RiskLevel.WATCH))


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
        锁在 ``finally`` 里释放,崩溃时靠 90 秒 TTL 自愈;收尾只在这轮跑的时候**真的又来了
        消息**(``pending_count`` 非空)时才补排一轮,不能把它们卡在列表里。
        **判据不能是「抢得到 tick」**:本轮开头刚 ``release_tick`` 删掉那个键,收尾再抢必然
        成功 —— 那样每 ``BOT_DEBOUNCE_MS`` 空排一轮、永不停止(2026-12-07 联调实测)。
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
    started_at = time.monotonic()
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
                    memory_revision=int(binding.memory_revision or 0),
                )
                session.turn_count = session.turn_count + 1
                session.save(update_fields=["turn_count"])
        except IntegrityError:
            # 同一首条消息已经对应过一轮(事件重投 / 人工重放),不再生成第二份回复
            metrics.BOT_TURNS.labels(status="duplicate").inc()
            return "duplicate"
        binding.last_user_msg_at = timezone.now()
        binding.save(update_fields=["last_user_msg_at", "updated_at"])

        # 拿到本轮消息就先替 bot 标已读(seq 缺省 0 = 读到最新):否则用户发给 bot 的消息
        # 永远停在「未读」(设计稿 §5.6)。可丢信号 —— 失败不改轮次状态、不重试;
        # 危机与防破甲分支同样先标已读,因为那些消息 bot 确实收到了。
        im_tasks.mark_read_now(binding.instance.user_id, binding.user_id)

        if all(str(item.get("kind") or "text") == "non_text" for item in items):
            # 只有图片 / 语音:按规则不回,但给一次限频的兜底提示
            _finish(turn, BotTurn.Status.SKIPPED, skip_reason="non_text")
            services.observe_turn("skipped")
            if services.should_send_hint(binding.pk):
                _send_bubbles(binding, [NON_TEXT_HINT])
            return "non_text"

        metrics.BOT_TURNS.labels(status="pending").inc()
        return _respond(binding, turn, started_at=started_at)
    finally:
        services.release_lock(binding_id, token)
        # 这期间又来了消息(或者积压超过一轮的合并上限):补排一轮,别让它们卡在列表里。
        # 先问「真的还有积压」再抢 tick:本轮开头刚 release_tick,单抢 tick 必然成功,
        # 空闲会话会因此每 BOT_DEBOUNCE_MS 自旋一轮、永不停止(#634)。
        # 两条一起判也顺手去重:入队侧(``bot/internal.py``)已经抢到 tick 排过的那条,
        # 这里抢不到 tick,不会重复排。
        if services.pending_count(binding_id) and services.claim_tick(binding_id):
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


# --- 记忆抽取、画像与摘要(设计稿 §6.3 / §6.5)---

EXTRACT_SYSTEM_PROMPT = """你在做「对话记忆抽取」。从下面这一轮对话里挑出**值得长期记住**的东西,
以及需要更新的画像字段。

只输出一个 JSON 对象,不要解释、不要 markdown:
{"memories": [{"kind": "fact", "content": "一句不超过 100 字的中文陈述",
               "salience": 3, "confidence": 0.9, "tags": ["名字", "城市"]}],
 "card_patch": {"city": "杭州"},
 "crisis": false}

规则:
- kind 只能是 fact(事实)/ preference(偏好)/ event(事件)/ relation(关系)/
  boundary(边界)/ goal(目标);
- 只记对方**明确说过**、以后还有用的事;寒暄、客套、一次性的情绪发泄不要记;
- content 用第三人称陈述(「她叫林夏,在杭州做设计」),不要写「对方说」;
- salience:5 = 身份级(名字、核心边界),3 = 普通偏好,1 = 可能很快失效;
- confidence 是「确实说过」的把握;模型自己推出来的低于 0.5;
- 最多 3 条;没有值得记的就给空数组;
- card_patch 只允许 name / city / relationship / key_people / concerns /
  boundaries / preferences 这几个键,没提到就整段省略;
- 对方表达自伤、伤人或极端绝望的念头时,crisis 置 true,并照常抽取 memories。"""

SUMMARY_SYSTEM_PROMPT = """你在给一段聊天写摘要,给「下次接着聊」用。

只输出 120–200 字的中文摘要,不要列表、不要标题、不要解释,包含四件事:
1) 聊了什么主题;2) 情绪是怎么走的;3) 你给过什么建议;4) 还有什么没解决。
不写评价、不写建议、不重复原话。"""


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
    return orchestrator.recent_summaries(binding)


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
    """调一次低温度模型,拿回抽取结果(失败返回 ``None``)。

    参数说明:
        config: ``BotModelConfig`` 实例。
        turn: 要抽取的 ``BotTurn``。

    返回参数:
        解析出的字典;模型失败或输出不是 JSON 对象时返回 ``None``。

    使用示例:
        ``payload = _request_extraction(config, turn)``(见 ``extract_memory``)

    备注信息:
        ``attempts=1``:抽取是**附加动作**,重试只会在格式问题上多花一次钱;
        失败就当这轮没抽到,下一轮还有机会。
    """
    messages = [
        {"role": "system", "content": EXTRACT_SYSTEM_PROMPT},
        {"role": "user", "content": (
            f"【对方这一轮说】\n{turn.user_text}\n\n"
            f"【你的回复】\n{turn.bot_text}\n\n"
            f"【已有画像(可能为空)】\n{_existing_card_text(turn)}")},
    ]
    try:
        result = llm.chat_complete(config, messages, temperature=EXTRACT_TEMPERATURE,
                                   attempts=1)
    except Exception as exc:  # noqa: BLE001  抽取失败不能冒泡到轮次
        logger.warning("记忆抽取调用失败 turn=%s:%s", turn.pk, exc)
        return None
    payload = prompt.parse_json_object(result.text)
    if payload is None:
        logger.warning("记忆抽取输出不是 JSON 对象 turn=%s", turn.pk)
    return payload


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
    if turn.status != BotTurn.Status.SENT or not str(turn.user_text or "").strip():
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
    config = services.default_config()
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
        if remember:
            item["pinned"] = True
            item["salience"] = EXTRACT_MIN_PINNED_SALIENCE
        outcome = memory.save_memory(binding, item, now=now)
        if outcome == "created":
            created += 1
        elif outcome == "merged":
            merged += 1

    patch = payload.get("card_patch")
    if isinstance(patch, dict) and patch:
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
        if str(turn.bot_text or "").strip():
            lines.append(f"你:{turn.bot_text.strip()}")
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
    turns = list(BotTurn.objects.filter(session=session, status=BotTurn.Status.SENT)
                 .order_by("created_at", "id"))
    if not turns:
        return "empty"
    config = services.default_config()
    if not services.llm_available(config):
        logger.info("会话摘要跳过:模型不可用 session=%s", session_id)
        return "unavailable"
    messages = [
        {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
        {"role": "user", "content": _transcript(turns)},
    ]
    try:
        result = llm.chat_complete(config, messages, temperature=SUMMARY_TEMPERATURE,
                                   max_tokens=500, attempts=1)
    except Exception as exc:  # noqa: BLE001  摘要失败不影响任何回复
        logger.warning("会话摘要调用失败 session=%s:%s", session_id, exc)
        return "failed"
    text = str(result.text or "").strip()[:SUMMARY_MAX_CHARS]
    if not text:
        return "failed"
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
    if config is None:
        config = services.default_config()
    if not services.llm_available(config):
        return "model-down", "模型不可用(主动消息不补发,直接跳过)"
    return "", "可以发"


def _proactive_retry(config, messages: list[dict]):
    """带一句针对性约束再问一次(输出不合格时用)。

    参数说明:
        config: ``BotModelConfig`` 实例。
        messages: 已经拼好的主动消息消息数组。

    返回参数:
        ``ChatResult``;再问一次也失败时返回 ``None``。

    使用示例:
        ``retry = _proactive_retry(config, messages)``(见 ``_generate_proactive``)

    备注信息:
        只重生成**一次**、只针对两种不合格:说了「在吗」这类空话,或自曝了身份。
        不批量重试的理由与正常轮次相同:第二次还不行说明这个 prompt 上模型不可靠,
        继续烧钱不如这次不发 —— 主动消息本来就不是非发不可。
    """
    nudge = ("刚才那句不合格:要么是「在吗」这种空话,要么提到了不该提的东西。"
             "换一句有具体内容的,只说一句,不要解释。")
    try:
        return llm.chat_complete(config, [*messages, {"role": "system", "content": nudge}])
    except (llm.LlmError, crypto_error()) as exc:
        logger.warning("主动消息重生成失败:%s", exc)
        return None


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
        ``prompt.build_proactive_messages`` 拼 prompt、``_parse_bubbles`` 解析并过滤输出 ——
        发送也仍然走 ``_send_bubbles``,不另开一条通道。
        记忆关掉时**完全不检索**(§5.9 沿用 ``memory_enabled`` 的开关语义),摘要段也一并
        不再注入(``_recent_summaries`` 判同一个开关,S9 的层 B)—— 只带人设发,用户关了记忆
        却突然被提一句旧事,是最糟的体验。
        主动消息**不需要**「正在输入」:只有一条气泡,亮一下又不出声比不亮更怪。
    """
    current = now or timezone.now()
    # retrieve 内部也判开关,这里先判一层:关掉记忆的用户连一次函数调用都不该付。
    card, memories = None, []
    if memory.memory_enabled(binding):
        context = memory.retrieve(binding, "", now=current)
        card, memories = context.card, context.memories
    messages, stats = prompt.build_proactive_messages(
        binding, card=card, memories=memories,
        summaries=_recent_summaries(binding), now=current)
    usage = {"text": "", "prompt_tokens": 0, "completion_tokens": 0, "model": "", "error": ""}
    started = time.monotonic()
    try:
        result = llm.chat_complete(config, messages)
    except llm.LlmUnavailable as exc:
        logger.info("主动消息跳过:模型不可用 binding=%s(%s)", binding.pk, exc)
        usage["error"] = str(exc)[:200]
        return usage
    except crypto_error() as exc:
        logger.error("主动消息跳过:模型密钥不可用 binding=%s", binding.pk)
        usage["error"] = str(exc)[:200]
        return usage
    usage["prompt_tokens"] += result.prompt_tokens
    usage["completion_tokens"] += result.completion_tokens
    usage["model"] = result.model
    bubbles, _mood, meta_hit = _parse_bubbles(result.text)
    joined = " ".join(bubbles)
    if meta_hit or not bubbles or safety.proactive_template_in(joined):
        retry = _proactive_retry(config, messages)
        if retry is not None:
            usage["prompt_tokens"] += retry.prompt_tokens
            usage["completion_tokens"] += retry.completion_tokens
            bubbles, _mood, meta_hit = _parse_bubbles(retry.text)
            joined = " ".join(bubbles)
    if meta_hit or not bubbles or safety.proactive_template_in(joined):
        # 重生成一次仍不合格:这次不发 —— 宁可这次沉默,也不要发一句「在吗」
        reason = "meta" if meta_hit else ("template" if joined else "empty")
        logger.info("主动消息放弃:输出不合格(%s) binding=%s", reason, binding.pk)
        usage["error"] = reason
        return usage
    usage["text"] = bubbles[0]
    logger.info("主动消息生成完成 binding=%s latency=%sms stats=%s",
                binding.pk, int((time.monotonic() - started) * 1000), stats)
    return usage


def _send_proactive(binding, text: str, usage: dict) -> str:
    """把一条主动消息发出去,并落一轮 ``BotTurn``(``user_msg_id`` 为空)。

    参数说明:
        binding: ``BotBinding`` 实例。
        text: 要发的那一条气泡。
        usage: ``_generate_proactive`` 的返回值(带 token 与模型名)。

    返回参数:
        ``sent`` / ``failed``。

    使用示例:
        ``outcome = _send_proactive(binding, usage["text"], usage)``

    备注信息:
        为什么要落轮次:``prompt.history_messages`` 只读 ``status=sent`` 的轮次,
        不记的话,用户回一句「谢谢」时 bot 完全不知道自己刚才主动说过什么。
        ``user_msg_id`` 留空是主动消息的唯一标记(详见 ``bot/models.py`` 模块 docstring 第 6 条),
        统计「用户轮次」时按 ``user_msg_id__isnull=False`` 摘出去。
        发送失败**不重试**(沿用 ``_send_bubbles`` 的 3 次任务内重试就够了):下一次扫描
        自然还会再来一次,而且这一步不写 ``last_proactive_at``,对方真没收到还有机会。
        发出后同样回填 ``bot_msg_id``(取最后一条气泡的 id,见 ``_last_msg_id``):
        主动消息也走 ``prompt.history_messages``,有 id 才能和 imserver 里的那条对上。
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

    ok, reason, msg_ids = _send_bubbles(binding, [text])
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
        config = services.default_config()
        reason, detail = evaluate_proactive(binding, config=config, now=now)
        if reason:
            label = PROACTIVE_SKIP_LABELS.get(reason)
            if label:
                metrics.BOT_PROACTIVE.labels(result=label).inc()
            logger.info("主动消息跳过 binding=%s 原因=%s(%s)", binding.pk, reason, detail)
            return f"skipped:{reason}"
        usage = _generate_proactive(binding, config, now=now)
        if not str(usage.get("text") or "").strip():
            metrics.BOT_PROACTIVE.labels(result="failed").inc()
            return "skipped:generate"
        outcome = _send_proactive(binding, usage["text"], usage)
        if outcome != "sent":
            metrics.BOT_PROACTIVE.labels(result="failed").inc()
            return outcome
        binding.last_proactive_at = now
        binding.last_bot_msg_at = now
        binding.save(update_fields=["last_proactive_at", "last_bot_msg_at", "updated_at"])
        sent_today = services.bump_proactive_count(binding.pk)
        metrics.BOT_PROACTIVE.labels(result="sent").inc()
        logger.info("主动消息已发出 binding=%s 今天第 %s 条:%.40s",
                    binding.pk, sent_today, usage["text"])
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
    return (BotTurn.objects.filter(pk__in=turn_ids)
            .exclude(user_text=TURN_MASKED_TEXT, bot_text=TURN_MASKED_TEXT)
            .update(user_text=TURN_MASKED_TEXT, bot_text=TURN_MASKED_TEXT))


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
    deleted = tools.prune(dry_run=dry_run, days=retention)
    logger.info("工具运行记录清理:deleted=%s cutoff=%s dry_run=%s",
                deleted, cutoff.isoformat(), dry_run)
    return {"deleted": deleted, "cutoff": cutoff}


@shared_task
def purge_knowledge_index(version_key: str) -> str:
    """删掉某个旧知识发布版本的索引缓存键(撤回 / 切版本后的异步清理)。

    参数说明:
        version_key: 旧发布版本指纹(``knowledge.current_version_key()`` 的结果)。

    返回参数:
        ``purged``(已清理)/ ``empty``(指纹为空,无需清理)。

    使用示例:
        ``purge_knowledge_index.delay(old_key)``
        (见 ``bot/knowledge.py`` 的 ``schedule_index_purge``)

    备注信息:
        正确性不依赖这个任务:缓存键里含版本指纹,发布版本一变旧键就不可达;
        这里只是尽快把旧索引从 Redis 挪走,失败也只留到 TTL 过期。
    """
    from django.core.cache import cache

    if not str(version_key or "").strip():
        return "empty"
    cache.delete(f"{knowledge.INDEX_CACHE_PREFIX}{version_key}")
    return "purged"
