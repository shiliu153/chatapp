"""AI 搭子的轮次编排器(搭子扩展 P0)。

把 ``bot.tasks._respond`` 的「生成部分」抽成可独立测试的一条链:
取近轮对话(``BOT_CONTEXT_TURNS``)+ 可选的私人记忆 → 拼消息 → 模型 → 解析 → 过滤。

设计要点:
    1. **显式状态 + 普通 Python 函数**:不引入新常驻服务,不把副作用藏进类里;
       模型只提议「最终答复」或(P2 起)「一个结构化工具请求」;
    2. **记忆版本复查**(spec §4):读上下文前、模型出站前、模型返回后各比一次
       ``BotTurn.memory_revision``;版本一变就丢弃旧上下文与候选输出,预算允许时按新权限重读重生成;
    3. **预算与时限**(spec §7.2):增强路径(全局 ``BOT_AGENT_ENABLED`` ∧ 绑定 ``agent_enabled``)
       从拿锁时刻起整轮硬限 60 秒、最后 15 秒留给过滤 / 打字 / 发送,每次 I/O 用剩余时间收紧超时,
       不叠加默认重试;单轮生成阶段最多两次模型请求。增强关时保持今天的超时 / 重试口径;
    4. **可注入模型**:``generate(..., model=SimulatedModel(...))`` 让用例不依赖真实网关;
    5. **单调用 + 结果回填**(P2,spec §5):每轮只接受一个原生工具请求(并行 / 多次 / 嵌套
       由适配器判协议错误);网关校验不过的执行次数为 0;结果按原调用 ID 回填后**关闭工具**
       让模型组织最终答复,最终输出仍走原有过滤;工具失败 / 协议错误只回固定兜底文案,
       参数与内部错误永远不当气泡。

关联文档:
    - 设计与决策:docs/superpowers/specs/2026-12-22-bot-agent-design.md(§2、§4、§5、§6.3、§7.1、§7.2、§8)
    - 运维手册:docs/ops/bot-tools.md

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
    2026-12-22        shiliu153          搭子扩展 P2:单调用工具、结果回填与固定兜底
"""

import logging
import time
from dataclasses import dataclass, field

from django.conf import settings
from config import metrics
from . import knowledge, llm, memory, prompt, revisions, safety, services, tools
from .models import BotBinding, BotSession, BotToolRun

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
        tool_run: 本轮工具步骤的摘要(名称 / 状态 / 错误类别 / 耗时),不含参数与结果;
            没走到工具步骤时为 ``None``。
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
    tool_run: dict | None = None


@dataclass
class ToolStep:
    """一次工具步骤的结果(编排器内部用;只带状态与结果值,不落库)。

    Attributes:
        ok: 是否算出结果。
        error_category: 失败 / 拒绝时的类别短码。
        value: 成功时的输出字典(仅在当次任务内回填给模型)。
        result_tokens: 结果估算 token 数。
        summary: 写进 ``Generation.tool_run`` 的摘要(不含参数与结果原文)。
    """

    ok: bool = False
    error_category: str = ""
    value: dict = field(default_factory=dict)
    result_tokens: int = 0
    summary: dict = field(default_factory=dict)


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


def _tool_scenario(retrieval) -> str:
    """本轮允许的工具场景:普通聊天给 ``chat``;用了知识证据的轮次不给工具。

    参数说明:
        retrieval: 本轮的 ``knowledge.Retrieval``;``None`` 表示没走检索。

    返回参数:
        场景短码;空串表示本轮不提供工具。

    使用示例:
        ``scenario = _tool_scenario(retrieval)``

    备注信息:
        spec §5 要求每个工具登记「允许场景」:``date_diff`` 只在正常聊天里出现;
        带引用纪律的知识问答、主动消息、记忆抽取、摘要与输出纠偏都不给工具。
    """
    if retrieval is not None and retrieval.kind != knowledge.KIND_CHAT:
        return ""
    return tools.SCENARIO_CHAT


def _tools_allowed(budget, config, scenario: str) -> bool:
    """工具是否可用:增强开关 ∧ 模型已验证原生工具能力 ∧ 场景允许。

    参数说明:
        budget: ``TurnBudget``(``enhanced`` 是全局开关 ∧ 绑定灰度)。
        config: ``BotModelConfig``(``tools_verified`` 来自 ``manage.py bot_tools verify``)。
        scenario: ``_tool_scenario`` 的结果。

    返回参数:
        True 表示本轮可以向模型提供工具定义。

    使用示例:
        ``if _tools_allowed(budget, config, scenario): ...``

    备注信息:
        验证失败 / 开关关着时保留普通对话与 RAG(spec §5):请求里连 ``tools`` 都不带,
        消息数组与 P1 完全一致。
    """
    if not budget.enhanced or not scenario:
        return False
    if not bool(getattr(config, "tools_verified", False)):
        return False
    return bool(tools.visible_tools(scenario))


def _record_rejection(turn, *, tool_name: str, error_category: str,
                      tool_version: str = "unknown", definition_tokens: int = 0) -> ToolStep:
    """认领步骤并记为拒绝(不执行任何工具)。

    参数说明:
        turn: ``BotTurn``。
        tool_name: 模型提出的工具名(截断保存,不存参数)。
        error_category: 拒绝类别短码。
        tool_version: 已知工具版本;未登记 / 协议错误时写 ``unknown``。
        definition_tokens: 本轮工具定义估算 token 数。

    返回参数:
        ``ToolStep``(``ok=False``),``summary`` 写进 ``Generation.tool_run``。

    使用示例:
        ``step = _record_rejection(turn, tool_name="date_diff",
        error_category="invalid_format")``

    备注信息:
        即便拒绝也占住 ``(turn, step)``:同一轮重复投递不会换着参数再试一次。
    """
    claimed, _state = tools.claim_step(turn, step=1, tool_name=tool_name,
                                       tool_version=tool_version,
                                       definition_tokens=definition_tokens)
    if claimed is not None:
        tools.finish_step(claimed, status=BotToolRun.Status.REJECTED,
                          error_category=error_category)
    return ToolStep(error_category=error_category,
                    summary={"name": str(tool_name or "unknown")[:64],
                             "status": str(BotToolRun.Status.REJECTED),
                             "error_category": error_category})


def _tool_failure_bubble(error_category: str) -> str:
    """把工具失败类别映射成固定兜底文案(不暴露参数与内部错误)。

    参数说明:
        error_category: 网关 / 执行器的错误类别。

    返回参数:
        一条用户可见的固定气泡。

    使用示例:
        ``bubble = _tool_failure_bubble(step.error_category)``

    备注信息:
        日期歧义先追问;其余一律「没算出来」—— 不编造成功,也不提工具名或错误细节。
    """
    if error_category == tools.ERR_AMBIGUOUS_DATE:
        return tools.FALLBACK_AMBIGUOUS
    return tools.FALLBACK_NOT_COMPUTED


def _run_tool_step(turn, call, *, scenario: str, user_text: str,
                   definition_tokens: int, budget) -> ToolStep:
    """认领 → 网关校验 → 执行 → 落 ``BotToolRun``。

    参数说明:
        turn: ``BotTurn``。
        call: ``llm.ToolCall``(原生工具请求)。
        scenario: 当前场景。
        user_text: 用户原话(意图校验只读它,不信模型转述)。
        definition_tokens: 本轮工具定义估算 token 数。
        budget: ``TurnBudget``(剩余时间收紧工具超时)。

    返回参数:
        ``ToolStep``;``ok=False`` 时调用方回固定兜底文案。

    使用示例:
        ``step = _run_tool_step(turn, call, scenario="chat", user_text=turn.user_text,
        definition_tokens=40, budget=budget)``

    备注信息:
        重复投递(认领失败)与网关拒绝的执行次数都是 0;指标标签用登记表里的工具名
        (未登记的写 ``unknown``),不把模型自由生成的名字当标签。
    """
    name = str(getattr(call, "name", "") or "")
    spec = tools.get_tool(name)
    label = spec.name if spec is not None else "unknown"
    queued = time.monotonic()
    claimed, state = tools.claim_step(
        turn, step=1, tool_name=name,
        tool_version=(spec.version if spec is not None else "unknown"),
        definition_tokens=definition_tokens)
    if claimed is None:
        logger.warning("工具步骤已被认领,不再执行 turn=%s step=1 state=%s", turn.pk, state)
        metrics.BOT_TOOL.labels(tool=label, result="duplicate").inc()
        return ToolStep(error_category="duplicate",
                        summary={"name": name[:64], "status": "duplicate",
                                 "error_category": "duplicate"})
    checked = tools.validate(name, getattr(call, "arguments", None),
                             user_text=user_text, scenario=scenario)
    if not checked.ok:
        tools.finish_step(claimed, status=BotToolRun.Status.REJECTED,
                          error_category=checked.error_category)
        metrics.BOT_TOOL.labels(tool=label, result="rejected").inc()
        return ToolStep(error_category=checked.error_category,
                        summary={"name": name[:64], "status": str(BotToolRun.Status.REJECTED),
                                 "error_category": checked.error_category})
    timeout = float(getattr(settings, "BOT_TOOL_TIMEOUT_SECONDS", 5))
    if spec.timeout_seconds:
        timeout = min(timeout, float(spec.timeout_seconds))
    remaining = budget.remaining() if budget is not None else None
    if remaining is not None:
        timeout = min(timeout, max(0.001, float(remaining)))
    queue_seconds = max(0.0, time.monotonic() - queued)
    queue_ms = int(queue_seconds * 1000)
    # 工具**含排队**最多 5 秒:把排队时间从执行预算里先扣掉
    timeout = max(0.001, timeout - queue_seconds)
    result = tools.execute(spec, checked.arguments, timeout_seconds=timeout)
    if not result.ok:
        status = BotToolRun.Status.TIMEOUT if result.timeout else BotToolRun.Status.FAILED
        label_result = "timeout" if result.timeout else "failed"
        tools.finish_step(claimed, status=status, error_category=result.error_category,
                          latency_ms=result.latency_ms, queue_ms=queue_ms,
                          result_tokens=result.result_tokens)
        metrics.BOT_TOOL.labels(tool=label, result=label_result).inc()
        metrics.BOT_TOOL_SECONDS.labels(tool=label, result=label_result).observe(
            result.latency_ms / 1000.0)
        return ToolStep(error_category=result.error_category,
                        summary={"name": spec.name, "version": spec.version,
                                 "status": str(status),
                                 "error_category": result.error_category,
                                 "latency_ms": result.latency_ms})
    tools.finish_step(claimed, status=BotToolRun.Status.SUCCEEDED,
                      latency_ms=result.latency_ms, queue_ms=queue_ms,
                      result_tokens=result.result_tokens)
    metrics.BOT_TOOL.labels(tool=label, result="ok").inc()
    metrics.BOT_TOOL_SECONDS.labels(tool=label, result="ok").observe(result.latency_ms / 1000.0)
    metrics.BOT_TOOL_QUEUE_SECONDS.labels(tool=label).observe(queue_ms / 1000.0)
    return ToolStep(ok=True, value=result.value, result_tokens=result.result_tokens,
                    summary={"name": spec.name, "version": spec.version,
                             "status": str(BotToolRun.Status.SUCCEEDED),
                             "error_category": "", "latency_ms": result.latency_ms})


def generate(binding, turn, *, config, budget: TurnBudget | None = None,
             model=None) -> Generation:
    """执行一轮生成:取上下文 → 拼消息 → 模型 → (可选)工具 → 解析 → 过滤。

    参数说明:
        binding: ``BotBinding`` 实例(入队时的那份;版本以库里的最新值为准)。
        turn: 当前 ``BotTurn``(``memory_revision`` 是入队时的版本快照)。
        config: 可用的 ``BotModelConfig``。
        budget: ``TurnBudget``;为空时按绑定新建(增强总开关默认关)。
        model: 可注入的模型可调用对象(如 ``llm.SimulatedModel``);为空走
            ``llm.chat_complete``。

    返回参数:
        ``Generation``:``final`` / ``stale`` / ``deferred`` / ``failed``;工具被拒 / 失败 /
        协议错误都以 ``final`` + 固定兜底文案返回。

    使用示例:
        ``gen = generate(binding, turn, config=config)``

    备注信息:
        版本复查三处都在:取上下文前、模型出站前、模型返回后。版本一变就丢弃旧上下文与
        候选输出;``TurnBudget`` 还允许时按新权限重读重建再试一次,否则返回 ``stale``
        (由调用方落 ``skipped`` 且不发送)。模型调用不重试到超过预算。

        P2:只有「增强开关 ∧ 模型已验证原生工具能力 ∧ 聊天场景」才向模型提供工具定义;
        每轮最多一个原生调用;结果按原调用 ID 回填后**关闭工具**,第二次模型请求只组织答复;
        总模型请求数仍受 ``TurnBudget.max_model_calls`` 约束。工具步骤在 DB 里原子认领,
        重复投递不会再次执行。
    """
    budget = budget or TurnBudget.for_binding(binding)
    call_model = model or llm.chat_complete
    started = time.monotonic()
    prompt_tokens = 0
    completion_tokens = 0
    model_name = ""
    stats: dict = {}
    messages: list | None = None
    # 工具结果回填消息:只在当次任务内传递;非空即表示工具已关闭(下一次请求不再带 tools)
    tool_exchange: list = []
    tool_used = False
    tool_summary: dict | None = None
    # 工具定义 / 结果的估算 token 跨迭代累计:第二次拼装会重算 stats,这里补回去
    carry_stats: dict = {}
    rounds = max(2, int(budget.max_model_calls) + 2)
    for _ in range(rounds):
        fresh = fresh_binding(binding.pk)
        if fresh is None or fresh.status != BotBinding.Status.ACTIVE:
            return Generation(status=STALE, skip_reason="unbound",
                              prompt_tokens=prompt_tokens,
                              completion_tokens=completion_tokens,
                              model=model_name, error="binding closed", stats=stats,
                              messages=messages, tool_run=tool_summary,
                              revision=int(getattr(turn, "memory_revision", 0) or 0))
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
                              knowledge=retrieval, tool_run=tool_summary)
        knowledge_payload = (retrieval.prompt_payload()
                             if retrieval is not None
                             and retrieval.kind == knowledge.KIND_EVIDENCE else None)
        scenario = _tool_scenario(retrieval)
        offer_tools = (not tool_exchange and not tool_used
                       and _tools_allowed(budget, config, scenario))
        tool_defs = (tools.model_definitions(tools.visible_tools(scenario))
                     if offer_tools else [])
        messages, stats = prompt.build_messages(
            fresh, turn.user_text, card=context.card, memories=context.memories,
            summaries=recent_summaries(fresh), knowledge=knowledge_payload,
            tools=bool(tool_defs))
        if tool_exchange:
            messages = [*messages, *tool_exchange]
        base_total = int(stats.get("total_tokens") or 0)
        if tool_defs:
            carry_stats["tool_definition_tokens"] = tools.definition_tokens(tool_defs)
        if carry_stats:
            stats.update(carry_stats)
            stats["total_tokens"] = base_total + sum(int(value or 0)
                                                     for value in carry_stats.values())
        # 模型出站前复查:拼装期间版本变了就重读,不浪费一次模型调用
        if not revision_matches(turn):
            continue
        if not budget.take_model_call():
            if tool_summary is not None:
                # 工具已跑过但没额度组织答复:回固定提示,不编造、不把结果当气泡
                return Generation(status=FINAL, bubbles=[tools.FALLBACK_NOT_COMPUTED],
                                  prompt_tokens=prompt_tokens,
                                  completion_tokens=completion_tokens,
                                  model=model_name,
                                  latency_ms=int((time.monotonic() - started) * 1000),
                                  stats=stats, messages=messages, revision=snapshot,
                                  tool_run=tool_summary)
            return Generation(status=STALE, skip_reason="memory_changed",
                              prompt_tokens=prompt_tokens,
                              completion_tokens=completion_tokens,
                              model=model_name, stats=stats, messages=messages,
                              revision=snapshot, tool_run=tool_summary)
        call_kwargs = {"timeout": budget.io_timeout(), "attempts": budget.attempts()}
        if tool_defs:
            call_kwargs["tools"] = tool_defs
        try:
            result = call_model(config, messages, **call_kwargs)
        except llm.LlmUnavailable as exc:
            logger.warning("模型不可用,binding=%s 进 deferred:%s", binding.pk, exc)
            return Generation(status=DEFERRED, error=str(exc),
                              prompt_tokens=prompt_tokens,
                              completion_tokens=completion_tokens,
                              model=model_name, stats=stats, messages=messages,
                              revision=snapshot, tool_run=tool_summary)
        except _secret_error() as exc:
            logger.error("模型密钥不可用,binding=%s", binding.pk)
            return Generation(status=FAILED, error=str(exc),
                              prompt_tokens=prompt_tokens,
                              completion_tokens=completion_tokens,
                              model=model_name, stats=stats, messages=messages,
                              revision=snapshot, tool_run=tool_summary)
        prompt_tokens += int(result.prompt_tokens or 0)
        completion_tokens += int(result.completion_tokens or 0)
        model_name = str(result.model or model_name)
        latency_ms = int((time.monotonic() - started) * 1000)
        if not revision_matches(turn):
            # 旧上下文与候选输出一律丢弃;下一轮按新权限重读重生成(预算允许才会再调模型)
            logger.info("记忆版本在生成中变化,binding=%s 丢弃候选输出", binding.pk)
            continue
        # 协议错误:并行 / 多次 / 嵌套 / 参数非法 —— 不执行任何工具
        if result.protocol_error:
            step = _record_rejection(
                turn, tool_name=(result.tool_calls[0].name if result.tool_calls else "unknown"),
                error_category=tools.ERR_PROTOCOL,
                definition_tokens=int(stats.get("tool_definition_tokens") or 0))
            tool_summary = step.summary
            metrics.BOT_TOOL.labels(tool="unknown", result="protocol_error").inc()
            logger.warning("工具协议错误 binding=%s turn=%s reason=%s",
                           binding.pk, turn.pk, result.protocol_error)
            return Generation(status=FINAL, bubbles=[tools.FALLBACK_NOT_COMPUTED],
                              prompt_tokens=prompt_tokens,
                              completion_tokens=completion_tokens, model=model_name,
                              latency_ms=latency_ms, stats=stats, messages=messages,
                              revision=snapshot, tool_run=tool_summary)
        if result.tool_calls:
            if not tool_defs:
                # 本轮没向模型提供工具(开关关 / 未验证 / 非允许场景 / 工具已关闭):拒绝执行
                first = result.tool_calls[0]
                step = _record_rejection(
                    turn, tool_name=str(getattr(first, "name", "") or "unknown"),
                    error_category=tools.ERR_TOOLS_UNAVAILABLE)
                tool_summary = step.summary
                metrics.BOT_TOOL.labels(tool="unknown", result="rejected").inc()
                logger.info("工具未向模型提供,忽略调用 binding=%s turn=%s", binding.pk, turn.pk)
                return Generation(status=FINAL, bubbles=[tools.FALLBACK_NOT_COMPUTED],
                                  prompt_tokens=prompt_tokens,
                                  completion_tokens=completion_tokens, model=model_name,
                                  latency_ms=latency_ms, stats=stats, messages=messages,
                                  revision=snapshot, tool_run=tool_summary)
            call = result.tool_calls[0]
            tool_used = True
            step = _run_tool_step(
                turn, call, scenario=scenario, user_text=turn.user_text,
                definition_tokens=int(stats.get("tool_definition_tokens") or 0),
                budget=budget)
            tool_summary = step.summary
            if not step.ok:
                return Generation(status=FINAL,
                                  bubbles=[_tool_failure_bubble(step.error_category)],
                                  prompt_tokens=prompt_tokens,
                                  completion_tokens=completion_tokens, model=model_name,
                                  latency_ms=latency_ms, stats=stats, messages=messages,
                                  revision=snapshot, tool_run=tool_summary)
            tool_exchange = prompt.tool_result_messages(
                call.call_id, call.name, call.arguments, step.value)
            carry_stats["tool_result_tokens"] = int(step.result_tokens or 0)
            if not budget.can_call_model():
                logger.info("工具已执行但模型额度用尽 binding=%s turn=%s", binding.pk, turn.pk)
                return Generation(status=FINAL, bubbles=[tools.FALLBACK_NOT_COMPUTED],
                                  prompt_tokens=prompt_tokens,
                                  completion_tokens=completion_tokens, model=model_name,
                                  latency_ms=latency_ms, stats=stats, messages=messages,
                                  revision=snapshot, tool_run=tool_summary)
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
        if (tool_defs or tool_exchange) and tools.looks_like_tool_call_text(result.text):
            # 模型把调用写进了正文(伪造调用):不执行,也不把参数当气泡发出去
            logger.info("模型正文出现工具调用形状,按固定兜底处理 binding=%s turn=%s",
                        binding.pk, turn.pk)
            bubbles, mood, meta_hit, sources = [tools.FALLBACK_NOT_COMPUTED], None, False, []
        return Generation(status=FINAL, bubbles=bubbles, mood=mood, meta_hit=meta_hit,
                          prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                          model=model_name, latency_ms=latency_ms, raw=result.text,
                          stats=stats, messages=messages, revision=snapshot,
                          knowledge_version=(retrieval.version_key if retrieval else ""),
                          knowledge=retrieval if knowledge_evidence else None,
                          sources=sources, tool_run=tool_summary)
    return Generation(status=STALE, skip_reason="memory_changed",
                      prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                      model=model_name, error="memory revision kept changing",
                      stats=stats, messages=messages, tool_run=tool_summary,
                      revision=int(getattr(turn, "memory_revision", 0) or 0))
