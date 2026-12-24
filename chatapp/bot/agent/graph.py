"""LangGraph 状态图:一轮生成的节点、条件边与 ``run_turn``。

状态图::

    START → precheck
    precheck ── crisis / probe ──► fixed_reply → END
    precheck ── pass ──► route_tasks（只在 BOT_COMPOUND_TASKS 下做本地路由）
    route_tasks ──► load_context → retrieve_memory
    retrieve_memory ── 普通路径 ──► retrieve_knowledge
    retrieve_knowledge ── no_evidence ──► fixed_reply → END
    retrieve_knowledge ── chat / evidence ──► compose → call_model
    call_model ── 最终文本 ──► finalize → output_filter
    call_model ── tool_calls ──► gate_tool ──（通过）──► run_tool → 回填 ToolMessage → call_model
    call_model ── tool_calls ──► gate_tool ──（拒绝 / 协议错误）──► fixed_reply → END
    output_filter ── 命中自曝且预算允许 ──► regenerate → finalize
    output_filter ── 其余 ──► commit_check
    commit_check ── 版本变化且预算允许 ──► load_context
    commit_check ── 通过 / stale / 预算耗尽 ──► END

复合任务分支(``compound_route=help_and_date`` 时;开关关闭时不经过):
    retrieve_memory ──► compound_retrieve(帮助子句检索 + 日期子任务可用性)
    compound_retrieve ──► compound_date_compose → call_model ── tool_calls ──► gate_tool
    gate_tool / run_tool ──成功 / 拒绝 / 失败──► compound_help → call_model(帮助子任务)
    compound_help / compound_date_done ──► compound_merge → output_filter → commit_check

设计要点:
    1. **图按轮执行**,不引入 LangGraph checkpointer:跨轮状态仍以 MySQL ``BotTurn`` /
       ``BotSession`` 为唯一事实来源;
    2. 节点只读 ``TurnState`` 里的 id 与领域对象,内部自己查库;图在 Celery worker 内运行;
    3. ``run_turn`` 把初始状态喂给图,再把最终状态转成 ``TurnResult``。
"""

import logging
import time
from functools import partial

from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph

from .. import knowledge, memory
from .nodes import compound as compound_nodes
from .nodes import context, finalize, gates, generation, retrieval
from .state import FINAL, STALE, TurnBudget, TurnResult, TurnState

logger = logging.getLogger(__name__)

#: 单轮图的最大超步数(一次正常轮次约 12 步;复合任务含一次重读的最坏路径 < 30)
RECURSION_LIMIT = 30


def build_graph(*, retriever=None, memory_fn=None, model=None, knowledge_module=None,
                on_model_start=None):
    """构建一轮生成用的 LangGraph StateGraph。

    参数说明:
        retriever: 知识检索可调用对象 ``retrieve(text) -> Retrieval``;为空用
            ``knowledge_module.retrieve``。
        memory_fn: 记忆检索可调用对象 ``memory_fn(binding, query) -> MemoryContext``;
            为空用 ``memory.retrieve``。
        model: 可注入的模型对象(测试用);为空时节点内 ``build_chat_model``。
        on_model_start: 首次调用对话模型前由任务层发送输入状态的回调。
        knowledge_module: 知识领域模块;为空用 ``bot.knowledge``。

    返回参数:
        编译好的图(``CompiledStateGraph``)。

    使用示例:
        ``graph = build_graph(); graph.invoke(state, config={"recursion_limit": 30})``
    """
    knowledge_module = knowledge_module or knowledge
    if retriever is None:
        retriever = knowledge_module.retrieve
    if memory_fn is None:
        memory_fn = memory.retrieve
    graph = StateGraph(TurnState)
    graph.add_node("precheck", gates.precheck)
    graph.add_node("load_context", context.load_context)
    graph.add_node("retrieve_memory",
                   partial(retrieval.retrieve_memory, memory_fn=memory_fn))
    graph.add_node("retrieve_knowledge",
                   partial(retrieval.retrieve_knowledge, retriever=retriever,
                           knowledge_module=knowledge_module))
    graph.add_node("compose",
                   partial(generation.compose, knowledge_module=knowledge_module))
    graph.add_node("route_tasks", compound_nodes.route_tasks)
    graph.add_node("compound_retrieve",
                   partial(compound_nodes.compound_retrieve, retriever=retriever,
                           knowledge_module=knowledge_module))
    graph.add_node("compound_date_compose", compound_nodes.date_compose)
    graph.add_node("compound_date_done", compound_nodes.date_done)
    graph.add_node("compound_help",
                   partial(compound_nodes.compound_help, knowledge_module=knowledge_module))
    graph.add_node("compound_merge",
                   partial(compound_nodes.compound_merge, knowledge_module=knowledge_module))
    graph.add_node("call_model", partial(generation.call_model, model=model, on_model_start=on_model_start))
    graph.add_node("gate_tool", generation.gate_tool)
    graph.add_node("run_tool", generation.run_tool)
    graph.add_node("regenerate", partial(generation.regenerate, model=model))
    graph.add_node("finalize",
                   partial(finalize.finalize, knowledge_module=knowledge_module))
    graph.add_node("output_filter", finalize.output_filter)
    graph.add_node("commit_check",
                   partial(finalize.commit_check, knowledge_module=knowledge_module))
    graph.add_node("fixed_reply", finalize.fixed_reply)

    graph.add_edge(START, "precheck")
    graph.add_conditional_edges("precheck", gates.route_after_precheck,
                                {"fixed": "fixed_reply", "deferred": END,
                                 "continue": "route_tasks"})
    graph.add_edge("route_tasks", "load_context")
    graph.add_edge("fixed_reply", END)
    graph.add_conditional_edges("load_context", context.route_after_load_context,
                                {"continue": "retrieve_memory", "end": END})
    graph.add_conditional_edges("retrieve_memory", retrieval.route_after_retrieve_memory,
                                {"continue": "retrieve_knowledge", "end": END,
                                 "compound": "compound_retrieve"})
    graph.add_conditional_edges("retrieve_knowledge",
                                retrieval.route_after_retrieve_knowledge,
                                {"fixed": "fixed_reply", "continue": "compose"})
    graph.add_conditional_edges("compound_retrieve", compound_nodes.route_after_compound_retrieve,
                                {"date": "compound_date_compose", "help": "compound_help",
                                 "merge": "compound_merge"})
    graph.add_conditional_edges("compound_date_compose",
                                compound_nodes.route_after_date_compose,
                                {"call_model": "call_model", "reload": "load_context",
                                 "end": END})
    graph.add_edge("compound_date_done", "compound_help")
    graph.add_conditional_edges("compound_help", compound_nodes.route_after_compound_help,
                                {"call_model": "call_model", "reload": "load_context",
                                 "end": END, "merge": "compound_merge"})
    graph.add_conditional_edges("compound_merge",
                                compound_nodes.route_after_compound_merge,
                                {"output_filter": "output_filter", "reload": "load_context"})
    graph.add_conditional_edges("compose", generation.route_after_compose,
                                {"reload": "load_context", "call_model": "call_model",
                                 "end": END})
    graph.add_conditional_edges("call_model", generation.route_after_call_model,
                                {"finalize": "finalize", "reload": "load_context",
                                 "gate_tool": "gate_tool", "end": END,
                                 "compound_date_done": "compound_date_done",
                                 "compound_merge": "compound_merge"})
    graph.add_conditional_edges("gate_tool", generation.route_after_gate_tool,
                                {"run_tool": "run_tool", "fixed": "fixed_reply",
                                 "compound_help": "compound_help"})
    graph.add_conditional_edges("run_tool", generation.route_after_run_tool,
                                {"call_model": "call_model", "fixed": "fixed_reply",
                                 "compound_help": "compound_help"})
    graph.add_conditional_edges("finalize", finalize.route_after_finalize,
                                {"output_filter": "output_filter", "reload": "load_context"})
    graph.add_conditional_edges("output_filter", finalize.route_after_output_filter,
                                {"regenerate": "regenerate", "commit_check": "commit_check"})
    graph.add_edge("regenerate", "finalize")
    graph.add_conditional_edges("commit_check", finalize.route_after_commit_check,
                                {"reload": "load_context", "end": END})
    return graph.compile()


def _initial_state(binding, turn, config, budget: TurnBudget,
                   model_ready: bool | None = None) -> dict:
    """构造进入图之前的初始状态。

    参数说明:
        binding: ``BotBinding`` 实例。
        turn: ``BotTurn`` 实例。
        config: ``BotModelConfig`` 实例。
        budget: ``TurnBudget`` 实例。
        model_ready: 任务层给出的模型可用性结论;``None`` 表示不判(图内直接生成)。

    返回参数:
        初始 ``TurnState`` 字典。

    使用示例:
        ``state = _initial_state(binding, turn, config, budget)``
    """
    return {
        "binding_id": int(binding.pk),
        "turn_id": int(turn.pk),
        "config_id": int(config.pk) if getattr(config, "pk", None) else None,
        "config": config,
        "enhanced": bool(budget.enhanced),
        "model_ready": model_ready,
        "budget": budget,
        "max_model_calls": int(budget.max_model_calls),
        "model_calls": int(budget.model_calls),
        "revision": int(getattr(turn, "memory_revision", 0) or 0),
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "model": "", "latency_ms": 0},
        "context": {},
        "compound_route": "",
        "compound_phase": "",
        "compound": {},
        "bubbles": [],
        "sources": [],
    }


def _to_result(state: dict, started: float) -> TurnResult:
    """把图跑完后的状态转成 ``TurnResult``。

    参数说明:
        state: 图返回的最终 ``TurnState``。
        started: 进入 ``run_turn`` 的时刻(``time.monotonic()``)。

    返回参数:
        ``TurnResult``。

    使用示例:
        ``return _to_result(final, started)``
    """
    usage = state.get("usage") or {}
    retrieval = state.get("retrieval")
    evidence = retrieval is not None and getattr(retrieval, "kind", "") == "evidence"
    return TurnResult(
        status=str(state.get("status") or FINAL),
        bubbles=list(state.get("bubbles") or []),
        mood=state.get("mood"),
        meta_hit=bool(state.get("meta_hit")),
        prompt_tokens=int(usage.get("prompt_tokens") or 0),
        completion_tokens=int(usage.get("completion_tokens") or 0),
        model=str(usage.get("model") or ""),
        latency_ms=int((time.monotonic() - started) * 1000),
        raw=str(state.get("raw") or ""),
        error=str(state.get("error") or ""),
        skip_reason=str(state.get("skip_reason") or ""),
        stats=dict(state.get("stats") or {}),
        messages=state.get("messages"),
        revision=int(state.get("revision") or 0),
        knowledge_version=str(state.get("knowledge_version") or ""),
        knowledge=retrieval if evidence else None,
        sources=list(state.get("sources") or []),
        tool_run=state.get("tool_run"),
        guard=str(state.get("guard") or ""),
        guard_event=state.get("guard_event"),
    )


def run_turn(binding, turn, *, config, budget=None, model=None, retriever=None,
             memory_fn=None, knowledge_module=None,
             model_ready: bool | None = None, on_model_start=None) -> TurnResult:
    """执行一轮生成:构造初始状态 → 编译并运行状态图 → 转成 ``TurnResult``。

    参数说明:
        binding: ``BotBinding`` 实例。
        turn: 当前 ``BotTurn``(``memory_revision`` 是入队时的版本快照)。
        config: 可用的 ``BotModelConfig``。
        budget: ``TurnBudget``;为空时按绑定新建(增强总开关默认关)。
        model: 可注入的模型对象(测试用);为空走 ``build_chat_model``。
        retriever: 可注入的知识检索(测试用);为空用 ``knowledge.retrieve``。
        memory_fn: 可注入的记忆检索(测试用);为空用 ``memory.retrieve``。
        on_model_start: 首次调用对话模型前由任务层发送输入状态的回调。
        knowledge_module: 可注入的知识领域模块(测试用);为空用 ``bot.knowledge``。
        model_ready: 任务层给的模型可用性结论(``services.llm_available``);
            ``False`` 时安全前置放行后直接 ``deferred``(一次模型都不调)。

    返回参数:
        ``TurnResult``:``final`` / ``stale`` / ``deferred`` / ``failed``。

    使用示例:
        ``result = run_turn(binding, turn, config=config, budget=budget)``
    """
    budget = budget or TurnBudget.for_binding(binding)
    started = time.monotonic()
    state = _initial_state(binding, turn, config, budget, model_ready=model_ready)
    graph = build_graph(retriever=retriever, memory_fn=memory_fn, model=model,
                        knowledge_module=knowledge_module, on_model_start=on_model_start)
    try:
        final = graph.invoke(state, config={"recursion_limit": RECURSION_LIMIT})
    except GraphRecursionError:
        logger.warning("状态图超过超步上限 binding=%s limit=%s", binding.pk, RECURSION_LIMIT)
        return TurnResult(status=STALE, skip_reason="memory_changed", bubbles=[],
                          latency_ms=int((time.monotonic() - started) * 1000),
                          revision=int(getattr(turn, "memory_revision", 0) or 0))
    return _to_result(final, started)


__all__ = ["RECURSION_LIMIT", "build_graph", "run_turn"]
