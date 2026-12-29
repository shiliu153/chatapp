"""LangGraph 轮次状态类型与预算(TurnState / TurnBudget / TurnResult)。

设计要点:
    1. ``TurnState`` 是图内节点之间传递的显式状态(``TypedDict(total=False)``):
       节点只放 id 与领域对象,节点内部自己查库;不要求 JSON 可序列化;
    2. ``TurnBudget`` 从旧编排器原样搬来:增强路径(全局开关 ∧ 绑定灰度)整轮硬限
       ``BOT_TURN_DEADLINE_SECONDS``(60 秒)、最后 ``BOT_TURN_SEND_RESERVE_SECONDS``(15 秒)
       留给过滤 / 打字 / 发送,单轮最多 ``BOT_TURN_MAX_MODEL_CALLS``(默认 4)次模型请求;
       增强关时不设硬时限、保持旧口径;
    3. ``TurnResult`` 是图跑完后交给任务层的显式结果(与旧 ``Generation`` 同义):
       ``final`` / ``stale`` / ``deferred`` / ``failed`` 四态,不靠异常控制流程。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-22-bot-langgraph-migration-design.md §4.1、§4.3
"""

import time
from dataclasses import dataclass, field
from typing import TypedDict

from django.conf import settings
from django.utils import timezone

from .. import services

#: 终态(与旧编排器同名)
FINAL = "final"
STALE = "stale"
DEFERRED = "deferred"
FAILED = "failed"


class TurnState(TypedDict, total=False):
    """一轮生成的状态图状态(字段见 spec §4.1)。

    字段说明(全部可缺省:节点只读自己关心的字段、只写自己负责的字段):
        binding_id / turn_id / config_id: 内部 id;节点内部按 id 查库。
        enhanced: 是否走增强路径(全局 ``BOT_AGENT_ENABLED`` ∧ 绑定 ``agent_enabled``)。
        model_ready: 任务层给出的「模型现在可用」结论(``services.llm_available``);
            ``False`` 时 precheck 放行后直接 ``deferred``,一次模型都不调。
        typed: 本轮是否已经替 bot 打过「正在输入」(整轮只打一次)。
        deadline_at / max_model_calls / model_calls: 单轮预算(与 ``TurnBudget`` 同步)。
        guard / guard_reply / guard_event: 安全前置结论(``pass`` / ``crisis`` / ``probe``)。
        context: 近轮对话、跨会话摘要与画像。
        memory_hits: 长期记忆检索结果。
        retrieval: 知识检索结果(``chat`` / ``no_evidence`` / ``evidence``)。
        messages: 发往模型的 LangChain 消息数组。
        tool_step: 当前网关已批准的请求。
        tool_history: 已执行步骤的调用 ID、名称和归一参数，仅在本次生成内用于去重。
        mcp_step: 已用远程工具的步骤号，用于后续回填和服务状态复核。
        tool_registry: 本轮开始时取到的工具注册表快照（同一轮内不切换）。
        bubbles / mood / meta_hit: 解析后的候选输出与自曝命中标记。
        status / reason: 终态与原因。
        usage: ``prompt_tokens`` / ``completion_tokens`` / ``model`` / ``latency_ms``。
        knowledge_version / sources / tool_run: 快照与审计信息。
    """

    binding_id: int
    turn_id: int
    config_id: int
    config: object
    enhanced: bool
    model_ready: bool
    typed: bool
    deadline_at: float
    max_model_calls: int
    model_calls: int
    budget: object
    guard: str
    guard_reply: list
    guard_event: dict
    context: dict
    memory_hits: list
    retrieval: object
    messages: list
    tool_step: dict
    tool_defs: list
    tool_registry: object
    tool_exchange: list
    tool_calls_raw: list
    tool_history: list[tuple[str, str, dict]]
    mcp_step: int
    tool_run: dict | None
    bubbles: list
    mood: int | None
    meta_hit: bool
    status: str
    reason: str
    skip_reason: str
    raw: str
    error: str
    regenerated: bool
    route: str
    scenario: str
    stats: dict
    usage: dict
    revision: int
    knowledge_version: str
    sources: list
    claim_token: str
    failure_code: str
    failure_status: int | None
    failure_phase: str
    retry_after: float | None
    degraded: bool
    degraded_code: str
    lost_ownership: bool
    model_retry_used: bool
    route_switch_used: bool
    date_results: list
    date_failures: list
    citation_retried: bool
    structured_retried: bool
    structured_error: str
    regenerate_note: str
    trace: object


@dataclass
class TurnBudget:
    """一轮的预算与时限:增强路径收紧超时与模型调用次数。

    Attributes:
        started_at: 起点(拿锁时刻,``time.monotonic()``)。
        enhanced: 是否增强路径(全局开关 ∧ 绑定灰度)。
        deadline_seconds: 整轮硬时限(秒);增强路径默认 60。
        reserve_seconds: 留给过滤 / 打字 / 发送的尾巴(秒);默认 15。
        max_model_calls: 单轮生成阶段最多模型请求次数(含纠偏与重试);增强默认 4。
        model_calls: 已消耗的模型请求次数。
    """

    started_at: float
    enhanced: bool = False
    deadline_seconds: float = 60.0
    reserve_seconds: float = 15.0
    max_model_calls: int = 4
    model_calls: int = 0
    enforce_deadline: bool = False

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
            增强关时不设硬时限、保持默认重试(与旧基础路径等价);增强开时才启用 60 / 15 秒与单次尝试。
        """
        enhanced = services.agent_enabled(binding)
        cap = int(settings.BOT_TURN_MAX_MODEL_CALLS)
        return cls(
            started_at=time.monotonic() if started_at is None else float(started_at),
            enhanced=enhanced,
            deadline_seconds=float(getattr(settings, "BOT_TURN_DEADLINE_SECONDS", 60)),
            reserve_seconds=float(getattr(settings, "BOT_TURN_SEND_RESERVE_SECONDS", 15)),
            max_model_calls=max(1, min(cap, 8 if enhanced else 2)),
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
        if not self.enhanced and not self.enforce_deadline:
            return None
        return self.started_at + max(0.0, self.deadline_seconds - self.reserve_seconds)

    @classmethod
    def for_recovery(cls, binding, *, expires_at=None,
                     started_at: float | None = None) -> "TurnBudget":
        """构造一次恢复生成的预算:即使基础路径也必须有明确时限与调用上限。

        参数说明:
            binding: ``BotBinding`` 实例。
            expires_at: 逻辑轮的原始到期时刻;为空不额外收紧。
            started_at: 本次恢复拿锁时刻(``time.monotonic()``)。

        返回参数:
            带硬时限的 ``TurnBudget``(不改变工具灰度开关)。
        """
        budget = cls.for_binding(binding, started_at=started_at)
        deadline = float(getattr(settings, "BOT_TURN_DEADLINE_SECONDS", 60))
        if expires_at is not None:
            remaining = (expires_at - timezone.now()).total_seconds()
            deadline = min(deadline, max(0.0, remaining))
        budget.deadline_seconds = deadline
        budget.enforce_deadline = True
        cap = int(settings.BOT_TURN_MAX_MODEL_CALLS)
        budget.max_model_calls = max(1, min(cap, 4))
        return budget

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
            ``attempts = budget.attempts()``

        备注信息:
            重试预算由整轮模型请求上限统一管,不再让每次调用各自重试。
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


@dataclass
class TurnResult:
    """一轮生成的最终结果(显式状态,不靠异常控制流程)。

    Attributes:
        status: ``final`` / ``stale`` / ``deferred`` / ``failed``。
        bubbles: 过滤后的气泡列表。
        mood: 0–10 的情绪值;模型没给时为 ``None``。
        meta_hit: 是否命中「自曝」特征。
        prompt_tokens / completion_tokens: 本轮所有模型调用累计用量。
        model: 实际使用的模型 id。
        latency_ms: 从进入图到返回的耗时(毫秒)。
        raw: 模型原始输出(日志 / 重试场景用)。
        error: 失败原因(``deferred`` / ``failed`` 时给调用方落库)。
        skip_reason: ``stale`` 时建议的轮次 ``skip_reason``(``memory_changed`` / ``unbound``)。
        stats: 拼装估算字典。
        messages: 发往模型的完整消息数组(输出纠偏要复用它)。
        revision: 本轮最终依据的记忆版本。
        knowledge_version: 本轮依据的知识发布版本指纹;没用知识库时为空串。
        knowledge: 本轮的检索结果(``knowledge.Retrieval``);没用知识库时为 ``None``。
        sources: 已拼好的引用文本。
        used_mcp: 任一步是否使用过远程结果，发送前据此复核授权。
        tool_run: 最后一次工具步骤的摘要(名称 / 状态 / 错误类别 / 耗时),不含参数与结果。
        guard: 安全前置结论(``crisis`` / ``probe`` / 空串);任务层据此把轮次记 ``skipped``。
        guard_event: 安全前置的事件摘要(危机分级 / 破甲类别与处置)。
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
    knowledge_version: str = ""
    knowledge: object | None = None
    sources: list = field(default_factory=list)
    tool_run: dict | None = None
    used_mcp: bool = False
    guard: str = ""
    guard_event: dict | None = None
    failure_code: str = ""
    failure_status: int | None = None
    failure_phase: str = ""
    retry_after: float | None = None
    degraded: bool = False
    degraded_code: str = ""
    lost_ownership: bool = False
