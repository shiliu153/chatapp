"""AI 搭子的轮次编排器(搭子扩展 P0)。

把 ``bot.tasks._respond`` 的「生成部分」抽成可独立测试的一条链:
取近轮对话(``BOT_CONTEXT_TURNS``)+ 可选的私人记忆 → 拼消息 → 模型 → 解析 → 过滤。

设计要点:
    1. **显式状态 + 普通 Python 函数**:不引入新常驻服务,不把副作用藏进类里;
       模型只提议「最终答复」,或(P2 才有的)「工具请求」——P0 只有最终答复分支,
       但 ``ToolRequest`` 与 ``Generation.tool_request`` 的形状先留好;
    2. **记忆版本复查**(spec §4):读上下文前、模型出站前、模型返回后各比一次
       ``BotTurn.memory_revision``;版本一变就丢弃旧上下文与候选输出,预算允许时按新权限重读重生成;
    3. **预算与时限**(spec §7.2):增强路径(全局 ``BOT_AGENT_ENABLED`` ∧ 绑定 ``agent_enabled``)
       从拿锁时刻起整轮硬限 60 秒、最后 15 秒留给过滤 / 打字 / 发送,每次 I/O 用剩余时间收紧超时,
       不叠加默认重试;单轮生成阶段最多两次模型请求。增强关时保持今天的超时 / 重试口径;
    4. **可注入模型**:``generate(..., model=SimulatedModel(...))`` 让用例不依赖真实网关。

关联文档:
    - 设计与决策:docs/superpowers/specs/2026-12-22-bot-agent-design.md(§2、§4、§6.3、§7.2、§8)

文件信息:
    文件名称          bot/orchestrator.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-22        shiliu153          搭子扩展 P0:抽出轮次编排器、预算时限与版本复查
"""

import logging
import time
from dataclasses import dataclass, field

from django.conf import settings
from config import metrics
from . import knowledge, llm, memory, prompt, revisions, safety, services
from .models import BotBinding, BotSession

logger = logging.getLogger(__name__)

#: 编排器的显式终态(spec §2):P0 只有最终答复分支
FINAL = "final"
TOOL_REQUEST = "tool_request"
#: 记忆版本已变且预算不允许再生成:丢弃候选输出、不发送
STALE = "stale"
DEFERRED = "deferred"
FAILED = "failed"


@dataclass
class ToolRequest:
    """模型提出的工具请求(P2 才填充;P0 永远不产生)。

    Attributes:
        name: 工具名。
        arguments: 经过网关校验前的参数。
        call_id: 原调用 id(结果回填时关联用)。
    """

    name: str = ""
    arguments: dict = field(default_factory=dict)
    call_id: str = ""


@dataclass
class Generation:
    """一轮生成的结果(显式状态,不靠异常控制流程)。

    Attributes:
        status: ``final`` / ``stale`` / ``deferred`` / ``failed``。
        bubbles: 过滤后的气泡列表。
        mood: 0–10 的情绪值;模型没给时为 ``None``。
        meta_hit: 是否命中「自曝」特征(调用方据此决定是否重生成)。
        prompt_tokens / completion_tokens: 本轮所有模型调用累计用量。
        model: 实际使用的模型 id。
        latency_ms: 从进入编排器到返回的耗时(毫秒)。
        raw: 模型原始输出(日志 / 重试场景用)。
        error: 失败原因(``deferred`` / ``failed`` 时给调用方落库)。
        skip_reason: ``stale`` 时建议的轮次 ``skip_reason``(``memory_changed`` / ``unbound``)。
        stats: 拼装估算字典(与 ``prompt.build_messages`` 同形)。
        messages: 发往模型的完整消息数组(输出纠偏要复用它)。
        revision: 本轮最终依据的记忆版本。
        tool_request: P2 的工具请求;P0 恒为 ``None``。
        knowledge_version: 本轮依据的知识发布版本指纹;没用知识库时为空串。
        knowledge: 本轮的检索结果(``knowledge.Retrieval``);没用知识库时为 ``None`` ——
            输出自曝重生成后还要用它再校验一次 ``source_ids``。
        sources: 已拼好的引用文本(日志 / 排障用,不进模型)。
    """

    status: str = FINAL
    bubbles: list = field(default_factory=list)
    mood: int | None = None
    meta_hit: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model: str = ""
    latency_ms: int = 0
    raw: str = ""
    error: str = ""
    skip_reason: str = ""
    stats: dict = field(default_factory=dict)
    messages: list | None = None
    revision: int = 0
    tool_request: ToolRequest | None = None
    knowledge_version: str = ""
    knowledge: object | None = None
    sources: list = field(default_factory=list)


@dataclass
class TurnBudget:
    """一轮的预算与时限(spec §7.2):增强路径收紧超时与模型调用次数。

    Attributes:
        started_at: 起点(拿锁时刻,``time.monotonic()``)。
        enhanced: 是否增强路径(全局开关 ∧ 绑定灰度)。
        deadline_seconds: 整轮硬时限(秒);增强路径默认 60。
        reserve_seconds: 留给过滤 / 打字 / 发送的尾巴(秒);默认 15。
        max_model_calls: 单轮生成阶段最多模型请求次数(含纠偏与重试);默认 2。
        model_calls: 已消耗的模型请求次数。
    """

    started_at: float
    enhanced: bool = False
    deadline_seconds: float = 60.0
    reserve_seconds: float = 15.0
    max_model_calls: int = 2
    model_calls: int = 0

    @classmethod
    def for_binding(cls, binding, *, started_at: float | None = None) -> "TurnBudget":
        """按绑定与全局开关建一份预算。

        参数说明:
            binding: ``BotBinding`` 实例。
            started_at: 拿锁时刻(``time.monotonic()``);为空取当前时刻。

        返回参数:
            新的 ``TurnBudget``。

        使用示例:
            ``budget = TurnBudget.for_binding(binding, started_at=start)``

        备注信息:
            增强关时不设硬时限、保持默认重试(与今天等价);增强开时才启用 60 / 15 秒与单次尝试。
        """
        return cls(
            started_at=time.monotonic() if started_at is None else float(started_at),
            enhanced=services.agent_enabled(binding),
            deadline_seconds=float(getattr(settings, "BOT_TURN_DEADLINE_SECONDS", 60)),
            reserve_seconds=float(getattr(settings, "BOT_TURN_SEND_RESERVE_SECONDS", 15)),
            max_model_calls=int(getattr(settings, "BOT_TURN_MAX_MODEL_CALLS", 2)),
        )

    def generation_deadline(self) -> float | None:
        """生成阶段的截止时刻;增强关时返回 ``None``(不限时)。

        返回参数:
            ``time.monotonic()`` 口径的截止时刻;增强关时为 ``None``。

        使用示例:
            ``deadline = budget.generation_deadline()``

        备注信息:
            整轮硬限减去留给发送的尾巴:超过它就算模型回来了也来不及打完字发出去。
        """
        if not self.enhanced:
            return None
        return self.started_at + max(0.0, self.deadline_seconds - self.reserve_seconds)

    def remaining(self) -> float | None:
        """生成阶段还剩多少秒;增强关时返回 ``None``。

        返回参数:
            剩余秒数(可能为负);增强关时为 ``None``。

        使用示例:
            ``if budget.remaining() is not None and budget.remaining() <= 0: ...``

        备注信息:
            每次 I/O 前现算,不缓存:模型调用本身会吃掉时间。
        """
        deadline = self.generation_deadline()
        if deadline is None:
            return None
        return deadline - time.monotonic()

    def io_timeout(self) -> float | None:
        """本次 I/O 的超时:增强路径取「剩余时间」与配置超时的较小值。

        返回参数:
            秒数;增强关时返回 ``None``(沿用 ``BOT_LLM_TIMEOUT``)。

        使用示例:
            ``timeout = budget.io_timeout()``

        备注信息:
            下限 1 秒,避免剩余时间算成 0 后传出一个立刻超时的超时值。
        """
        remaining = self.remaining()
        if remaining is None:
            return None
        base = float(getattr(settings, "BOT_LLM_TIMEOUT", 30))
        return max(1.0, min(base, remaining))

    def attempts(self) -> int:
        """模型调用最多尝试几次:增强路径禁止叠加默认重试(1 次),关时沿用 2。

        返回参数:
            尝试次数。

        使用示例:
            ``result = llm.chat_complete(..., attempts=budget.attempts())``

        备注信息:
            重试预算由「单轮最多两次模型请求」统一管,不再让每次调用各自重试。
        """
        return 1 if self.enhanced else 2

    def can_call_model(self) -> bool:
        """还有没有额度再调一次模型。

        返回参数:
            True 表示次数与时间都允许。

        使用示例:
            ``if budget.can_call_model(): ...``

        备注信息:
            增强路径同时看剩余时间;关时只看次数(2 次)。
        """
        if self.model_calls >= max(1, self.max_model_calls):
            return False
        remaining = self.remaining()
        return remaining is None or remaining > 0

    def take_model_call(self) -> bool:
        """申请一次模型调用额度(成功就计数加一)。

        返回参数:
            True 表示可以调用;False 表示额度或时间已用完。

        使用示例:
            ``if not budget.take_model_call(): return none``

        备注信息:
            计数在真正出站前扣:被拒绝的调用不该消耗额度,已出站的调用即使结果被丢弃也要计入。
        """
        if not self.can_call_model():
            return False
        self.model_calls += 1
        return True


def fresh_binding(binding_id: int) -> BotBinding | None:
    """从库里重新读绑定(取最新的开关、状态与记忆版本)。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        ``BotBinding`` 实例;行不存在时返回 ``None``。

    使用示例:
        ``fresh = fresh_binding(binding.pk)``(见 ``generate`` 与 ``bot/tasks.py``)

    备注信息:
        不能拿入队时的那份对象判断「版本变没变」:它只在需要时刷新过。
    """
    return (BotBinding.objects.select_related("instance", "instance__persona")
            .filter(pk=int(binding_id)).first())


def revision_matches(turn) -> bool:
    """轮次的记忆版本快照是否仍等于绑定当前版本。

    参数说明:
        turn: ``BotTurn`` 实例(读 ``binding_id`` 与 ``memory_revision``)。

    返回参数:
        True 表示版本未变;绑定行已不存在或版本已变返回 False。

    使用示例:
        ``if not revision_matches(turn): ...``

    备注信息:
        只查一列(``revisions.current``),热路径上开销可控。
    """
    return revisions.current(turn.binding_id) == int(getattr(turn, "memory_revision", 0) or 0)


def _record_snapshot(turn, revision: int) -> None:
    """把轮次的记忆版本快照推进到最新值(只写这一列)。

    参数说明:
        turn: ``BotTurn`` 实例。
        revision: 新的版本号。

    返回参数:
        无返回值。

    使用示例:
        ``_record_snapshot(turn, fresh.memory_revision)``

    备注信息:
        只 ``save(update_fields=["memory_revision"])``,不碰其余列:轮次行是最热的审计记录。
    """
    turn.memory_revision = int(revision or 0)
    turn.save(update_fields=["memory_revision"])


def recent_summaries(binding) -> list[str]:
    """取当前会话与上一条会话的摘要(最新在前);记忆关掉或有待清空时为空。

    参数说明:
        binding: ``BotBinding`` 实例。

    返回参数:
        摘要文本列表(最多两条);没有摘要、记忆关闭或清空待办未完成时为空列表。

    使用示例:
        ``summaries = recent_summaries(binding)``

    备注信息:
        与长期记忆同受一个开关控制(S9 的层 B);清空待办未完成时也返回空 —— 那是
        「读取时排除待删数据」(spec §4)在这一层的落点。
    """
    if not memory.memory_enabled(binding) or revisions.pending_clear(binding.pk):
        return []
    rows = (BotSession.objects.filter(binding=binding).exclude(summary="")
            .order_by("-seq")[:2])
    return [str(row.summary).strip() for row in rows if str(row.summary).strip()]


def parse_bubbles(raw: str) -> tuple[list[str], int | None, bool]:
    """解析模型输出并逐条清洗,顺带报告有没有「自曝」命中。

    参数说明:
        raw: 模型返回的正文(约定是 ``{"bubbles": [...], "mood": 4}``)。

    返回参数:
        ``(气泡列表, mood, 是否命中自曝)``;气泡已去 PII、已按 ``BOT_MAX_OUTPUT_CHARS`` 截断。

    使用示例:
        ``bubbles, mood, meta_hit = parse_bubbles(raw)``

    备注信息:
        命中自曝时**不在这里换文案**:调用方要先试一次重生成,这条口径只写在
        ``bot/tasks.py`` 的 ``_respond`` 一处,免得两处各自决定「什么时候放弃」。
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


def _secret_error():
    """返回「密钥解不开」的异常类(局部导入,避免启动期拉起 cryptography)。

    返回参数:
        异常类 ``BotSecretError``。

    使用示例:
        ``except _secret_error() as exc:``(见 ``generate``)

    备注信息:
        与 ``bot.tasks.crypto_error`` 同一手法:依赖方向不变,启动成本也不付。
    """
    from .crypto import BotSecretError

    return BotSecretError


def finalize_knowledge_reply(raw: str, retrieval) -> tuple[list[str], int | None, bool]:
    """把模型原文收成可发送的气泡:校验 ``source_ids`` 后拼「依据《…》」。

    参数说明:
        raw: 模型返回的正文。
        retrieval: 本轮的 ``knowledge.Retrieval``(``kind=evidence``)。

    返回参数:
        ``(气泡列表, mood, 是否命中自曝)``;缺引用 / 编号伪造 / 出现网址 /
        发布版本已变时返回固定提示气泡(``knowledge.fallback_reply``),不让无依据的
        原文发出去。

    使用示例:
        ``bubbles, mood, meta = finalize_knowledge_reply(result.text, retrieval)``
        (见 ``generate`` 与 ``bot/tasks.py`` 的输出自曝重生成)

    备注信息:
        编号正确只证明出处存在(spec §3.3),答案是否忠实仍由人工评测;
        这里只做机械校验:编号属于本轮有效片段、片段仍是当前发布版本、没有网址。
    """
    bubbles, mood, meta_hit = parse_bubbles(raw)
    valid = knowledge.valid_sources(retrieval, prompt.parse_source_ids(raw))
    if not valid or knowledge.contains_url(str(raw or "")):
        metrics.BOT_KNOWLEDGE.labels(result="rejected").inc()
        return [knowledge.fallback_reply("no_citation")], None, False
    if not knowledge.evidence_still_valid(retrieval):
        return [knowledge.fallback_reply("stale")], None, False
    return knowledge.attach_citations(bubbles, valid), mood, meta_hit


def generate(binding, turn, *, config, budget: TurnBudget | None = None,
             model=None) -> Generation:
    """执行一轮生成:取上下文 → 拼消息 → 模型 → 解析 → 过滤。

    参数说明:
        binding: ``BotBinding`` 实例(入队时的那份;版本以库里的最新值为准)。
        turn: 当前 ``BotTurn``(``memory_revision`` 是入队时的版本快照)。
        config: 可用的 ``BotModelConfig``。
        budget: ``TurnBudget``;为空时按绑定新建(增强总开关默认关)。
        model: 可注入的模型可调用对象(如 ``llm.SimulatedModel``);为空走
            ``llm.chat_complete``。

    返回参数:
        ``Generation``:P0 只会得到 ``final`` / ``stale`` / ``deferred`` / ``failed``。

    使用示例:
        ``gen = generate(binding, turn, config=config)``

    备注信息:
        版本复查三处都在:取上下文前、模型出站前、模型返回后。版本一变就丢弃旧上下文与
        候选输出;``TurnBudget`` 还允许时按新权限重读重建再试一次,否则返回 ``stale``
        (由调用方落 ``skipped`` 且不发送)。模型调用不重试到超过预算。
    """
    budget = budget or TurnBudget.for_binding(binding)
    call_model = model or llm.chat_complete
    started = time.monotonic()
    prompt_tokens = 0
    completion_tokens = 0
    model_name = ""
    stats: dict = {}
    messages: list | None = None
    rounds = max(2, int(budget.max_model_calls) + 2)
    for _ in range(rounds):
        fresh = fresh_binding(binding.pk)
        if fresh is None or fresh.status != BotBinding.Status.ACTIVE:
            return Generation(status=STALE, skip_reason="unbound",
                              prompt_tokens=prompt_tokens,
                              completion_tokens=completion_tokens,
                              model=model_name, error="binding closed", stats=stats,
                              messages=messages, revision=int(getattr(turn, "memory_revision", 0) or 0))
        snapshot = int(getattr(turn, "memory_revision", 0) or 0)
        if int(fresh.memory_revision or 0) != snapshot:
            snapshot = int(fresh.memory_revision or 0)
            _record_snapshot(turn, snapshot)
        context = memory.retrieve(fresh, turn.user_text)
        retrieval = None
        if budget.enhanced:
            try:
                retrieval = knowledge.retrieve(turn.user_text)
            except Exception:  # noqa: BLE001  检索故障不能把正常聊天打挂
                logger.warning("知识检索失败,按无证据处理 binding=%s", binding.pk, exc_info=True)
                retrieval = knowledge.Retrieval(kind=knowledge.KIND_NO_EVIDENCE, reason="error")
        if retrieval is not None:
            metrics.BOT_KNOWLEDGE.labels(result=retrieval.kind).inc()
            metrics.BOT_KNOWLEDGE_SECONDS.observe(max(0.0, retrieval.elapsed_ms / 1000.0))
        if retrieval is not None and retrieval.kind == knowledge.KIND_NO_EVIDENCE:
            # 产品问题但没有有效证据 / 条款冲突:不发散、不编,直接回固定提示
            logger.info("知识检索无证据 binding=%s reason=%s", binding.pk, retrieval.reason)
            return Generation(status=FINAL,
                              bubbles=[knowledge.fallback_reply(retrieval.reason)],
                              latency_ms=int((time.monotonic() - started) * 1000),
                              stats=stats, messages=messages, revision=snapshot,
                              knowledge_version=retrieval.version_key,
                              knowledge=retrieval)
        knowledge_payload = (retrieval.prompt_payload()
                             if retrieval is not None
                             and retrieval.kind == knowledge.KIND_EVIDENCE else None)
        messages, stats = prompt.build_messages(
            fresh, turn.user_text, card=context.card, memories=context.memories,
            summaries=recent_summaries(fresh), knowledge=knowledge_payload)
        # 模型出站前复查:拼装期间版本变了就重读,不浪费一次模型调用
        if not revision_matches(turn):
            continue
        if not budget.take_model_call():
            return Generation(status=STALE, skip_reason="memory_changed",
                              prompt_tokens=prompt_tokens,
                              completion_tokens=completion_tokens,
                              model=model_name, stats=stats, messages=messages,
                              revision=snapshot)
        try:
            result = call_model(config, messages, timeout=budget.io_timeout(),
                                attempts=budget.attempts())
        except llm.LlmUnavailable as exc:
            logger.warning("模型不可用,binding=%s 进 deferred:%s", binding.pk, exc)
            return Generation(status=DEFERRED, error=str(exc),
                              prompt_tokens=prompt_tokens,
                              completion_tokens=completion_tokens,
                              model=model_name, stats=stats, messages=messages,
                              revision=snapshot)
        except _secret_error() as exc:
            logger.error("模型密钥不可用,binding=%s", binding.pk)
            return Generation(status=FAILED, error=str(exc),
                              prompt_tokens=prompt_tokens,
                              completion_tokens=completion_tokens,
                              model=model_name, stats=stats, messages=messages,
                              revision=snapshot)
        prompt_tokens += int(result.prompt_tokens or 0)
        completion_tokens += int(result.completion_tokens or 0)
        model_name = str(result.model or model_name)
        latency_ms = int((time.monotonic() - started) * 1000)
        if not revision_matches(turn):
            # 旧上下文与候选输出一律丢弃;下一轮按新权限重读重生成(预算允许才会再调模型)
            logger.info("记忆版本在生成中变化,binding=%s 丢弃候选输出", binding.pk)
            continue
        knowledge_evidence = (retrieval is not None
                              and retrieval.kind == knowledge.KIND_EVIDENCE)
        if knowledge_evidence:
            if not knowledge.evidence_still_valid(retrieval):
                # 生成期间发布版本变了(撤回 / 回切):本轮证据作废,预算允许就重来
                if budget.can_call_model():
                    logger.info("知识版本在生成中变化,binding=%s 重新检索", binding.pk)
                    continue
                bubbles, mood, meta_hit = ([knowledge.fallback_reply("stale")], None, False)
                sources = []
            else:
                bubbles, mood, meta_hit = finalize_knowledge_reply(result.text, retrieval)
                sources = [item.citation for item in knowledge.valid_sources(
                    retrieval, prompt.parse_source_ids(result.text))]
        else:
            bubbles, mood, meta_hit = parse_bubbles(result.text)
            sources = []
        return Generation(status=FINAL, bubbles=bubbles, mood=mood, meta_hit=meta_hit,
                          prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                          model=model_name, latency_ms=latency_ms, raw=result.text,
                          stats=stats, messages=messages, revision=snapshot,
                          knowledge_version=(retrieval.version_key if retrieval else ""),
                          knowledge=retrieval if knowledge_evidence else None,
                          sources=sources)
    return Generation(status=STALE, skip_reason="memory_changed",
                      prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                      model=model_name, error="memory revision kept changing",
                      stats=stats, messages=messages,
                      revision=int(getattr(turn, "memory_revision", 0) or 0))
