"""结构化输出链:记忆抽取、会话摘要与主动消息(全部不带工具)。

设计要点:
    1. 每条链只做一件事:输入是 ``BotModelConfig`` 与已经拼好的消息,输出是纯数据;
       链本身**不抛异常**(失败返回 ``None``),调用方按原有失败分支处理;
    2. 记忆抽取优先 ``with_structured_output(ExtractionResult)``;模型不支持结构化输出
       或解析失败时回退「纯文本 + ``prompts.parse_json_object`` 宽容解析」,
       与迁移前 ``parse_json_object`` 的语义一致;
    3. 摘要与主动消息是纯文本链:system 文案沿用迁移前的原文,结果带用量(``TextReply``);
    4. 所有链都**不提供工具**(不 ``bind_tools``):它们不是对话轮次,不该带工具定义。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-22-bot-langgraph-migration-design.md §5.3
"""

import logging
from contextvars import ContextVar
from typing import NamedTuple

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.output_parsers import JsonOutputParser
from openai import BadRequestError
from pydantic import BaseModel

from .. import failures as failure_codes
from . import prompts
from .models import build_chat_model

logger = logging.getLogger(__name__)

#: 抽取要的是「照着原文抄」,不是发挥
EXTRACT_TEMPERATURE = 0.2
#: 摘要同样要低温度(要的是压缩,不是创作)
SUMMARY_TEMPERATURE = 0.2
#: 最近一次链调用的用量与结果(P1-C 辅助成本记账用;同线程 / 同任务上下文)
_LAST_USAGE: ContextVar = ContextVar("bot_chain_last_usage", default=None)


def _failure_usage(reason: str = "unknown") -> dict:
    """记一次链调用的失败用量与原因码(只存短码,不存异常正文)。

    参数说明:
        reason: 失败原因短码(如 ``timeout`` / ``invalid_json``)。

    返回参数:
        写入 ``_LAST_USAGE`` 的用量字典。
    """
    return {"prompt_tokens": 0, "completion_tokens": 0, "model": "",
            "usage_known": False, "failed": True,
            "failed_reason": str(reason or "unknown")[:24]}


def _failure_reason(exc: BaseException) -> str:
    """把链调用异常归一成有限失败原因短码。

    参数说明:
        exc: 捕获到的异常。

    返回参数:
        失败原因短码;分类本身出错时返回 ``unknown``。
    """
    try:
        return failure_codes.classify_exception(exc, phase="extract").code
    except Exception:  # noqa: BLE001 分类失败不能影响链失败分支
        return "unknown"


def _mark_failed_reason(reason: str) -> None:
    """把最近一次用量上下文标为失败并补上原因码。

    参数说明:
        reason: 失败原因短码(如解析失败 ``invalid_json``)。

    返回参数:
        无返回值。
    """
    current = _LAST_USAGE.get()
    payload = dict(current) if isinstance(current, dict) else {
        "prompt_tokens": 0, "completion_tokens": 0, "model": "",
        "usage_known": False}
    payload["failed"] = True
    payload["failed_reason"] = str(reason or "unknown")[:24]
    _LAST_USAGE.set(payload)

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
- 假设、举例、小说台词或他人引语里的「我」不能当成用户本人。不要把这些内容写入 memories 或
  card_patch。若同时有真实自述，只提取独立的自述。例如「假如我叫小明」不能更新姓名。
- content 用第三人称陈述(「她叫林夏,在杭州做设计」),不要写「对方说」;
- salience:5 = 身份级(名字、核心边界),3 = 普通偏好,1 = 可能很快失效;
- confidence 是「确实说过」的把握;模型自己推出来的低于 0.5;
- 最多 3 条;没有值得记的就给空数组;
- 本人长期喜好必须用 preference。引语、代他人提出的需求和今天的临时选择不要存为本人偏好。
- 「我妹妹喜欢咖啡」的主体是妹妹。「我喜欢咖啡吗」是提问。两者都不能写成本人事实或画像。
  多人同句只取本人明确陈述的完整分句，不拼接不同人的喜好，不从他人的转述截取证据。
- preference 额外给 evidence(用户本轮原话中含偏好及对象的最短连续完整短句)、
  operation(新增用 add,明确纠正旧偏好用 correct)、scope(适用条件)。
  例如「我现在不喝咖啡了」的附加字段为
  {"evidence":"我现在不喝咖啡了","operation":"correct",
   "scope":{"target":"self","topic":"咖啡","setting":"unknown","goal":"unknown"}}。
  topic 必须是原话和 content 均有的具体对象词。setting 为 work / home / unknown,
  goal 为 recommend / listen / unknown。没有依据就用 unknown,不补全原因。
  偏好只写 memories,不要再写入画像或作为 fact 重复保存。
- card_patch 只允许 name / city / relationship / key_people / concerns /
  boundaries 这几个键,没提到就整段省略;
- 对方表达自伤、伤人或极端绝望的念头时,crisis 置 true,并照常抽取 memories。"""

SUMMARY_SYSTEM_PROMPT = """你在给一段聊天写摘要,给「下次接着聊」用。

只输出 120–200 字的中文摘要,不要列表、不要标题、不要解释,包含四件事:
1) 聊了什么主题;2) 情绪是怎么走的;3) 你给过什么建议;4) 还有什么没解决。
区分用户说过的事和助手给的建议。不要把偏好写进摘要，尤其不要沿用已经纠正的说法。
假设、举例和小说引语只概括讨论主题，不把其中的人名或经历写成用户信息。
不写评价、不写建议、不重复原话。"""

#: 主动消息输出不合格时的纠偏约束(与迁移前同文)
PROACTIVE_RETRY_NUDGE = ("刚才那句不合格:要么是「在吗」这种空话,要么提到了不该提的东西。"
                         "换一句有具体内容的,只说一句,不要解释。")


class TextReply(NamedTuple):
    """一次纯文本链的结果:正文 + 用量。

    Attributes:
        text: 模型正文(已 strip)。
        prompt_tokens / completion_tokens: 本次调用的用量。
        model: 实际使用的模型 id。
    """

    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model: str = ""
    usage_known: bool = True


def reset_usage() -> None:
    """清空最近一次链调用用量(辅助记账前调用)。

    返回参数:
        无返回值。
    """
    _LAST_USAGE.set(None)


def pop_last_usage() -> dict | None:
    """取出并清空最近一次链调用的用量字典(没有时返回 None)。

    返回参数:
        ``{"prompt_tokens", "completion_tokens", "usage_known", "failed"}`` 或 None。
    """
    value = _LAST_USAGE.get()
    _LAST_USAGE.set(None)
    if isinstance(value, dict):
        return dict(value)
    return None


def _usage_from_response(response, config) -> dict:
    """从模型响应提取用量并标记上游是否返回了 usage。

    参数说明:
        response: LangChain 的 ``AIMessage``(或兼容对象)。
        config: ``BotModelConfig``(模型名兜底)。

    返回参数:
        用量字典(含 ``usage_known`` / ``failed``)。
    """
    prompt_tokens, completion_tokens, model = _reply_usage(response, config)
    usage_meta = getattr(response, "usage_metadata", None)
    known = isinstance(usage_meta, dict) and bool(usage_meta)
    return {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
            "model": model, "usage_known": bool(known), "failed": False}


class PreferenceScope(BaseModel):
    """偏好适用条件，服务端写入前还会按原话复核。"""

    target: str = "unknown"
    topic: str = "unknown"
    setting: str = "unknown"
    goal: str = "unknown"


class ExtractedMemory(BaseModel):
    """抽取出来的一条记忆(结构化输出的元素)。"""

    content: str = ""
    kind: str = "fact"
    confidence: float = 0.0
    salience: int = 0  # 缺少显著度时与纯文本路径一样，不通过任务层写入门槛
    tags: list[str] = []
    scope: PreferenceScope | None = None
    operation: str = "add"
    evidence: str = ""


class ExtractionResult(BaseModel):
    """一轮对话的抽取结果:记忆列表 + 画像补丁 + 危机标记。"""

    memories: list[ExtractedMemory] = []
    card_patch: dict = {}
    crisis: bool = False


def extraction_messages(user_text: str, bot_text: str, card_text: str = "") -> list:
    """拼记忆抽取用的消息数组(system 规则 + 本轮对话 + 现有画像)。

    参数说明:
        user_text: 用户这一轮说的话。
        bot_text: bot 这一轮的回复。
        card_text: 现有画像的纯文本渲染;为空时按「还没有画像」处理。

    返回参数:
        LangChain 消息列表(``SystemMessage`` + ``HumanMessage``)。

    使用示例:
        ``messages = extraction_messages("我叫林夏", "记住了")``
    """
    return [
        SystemMessage(content=EXTRACT_SYSTEM_PROMPT),
        HumanMessage(content=(
            f"【对方这一轮说】\n{user_text}\n\n"
            f"【你的回复】\n{bot_text}\n\n"
            f"【已有画像(可能为空)】\n{card_text or '(还没有画像)'}")),
    ]


def extraction_payload(result: ExtractionResult) -> dict:
    """把结构化抽取结果转成任务层认的字典形状。

    参数说明:
        result: ``ExtractionResult`` 实例。

    返回参数:
        ``{"memories": [...], "card_patch": {...}, "crisis": bool}``(与旧 JSON 输出同形)。

    使用示例:
        ``payload = extraction_payload(result)``
    """
    memories = [{
        "content": str(item.content or ""),
        "kind": str(item.kind or "fact"),
        "confidence": float(item.confidence or 0.0),
        "salience": int(item.salience or 0),
        "tags": [str(tag) for tag in (item.tags or [])],
        "scope": item.scope.model_dump() if item.scope else None,
        "operation": item.operation,
        "evidence": item.evidence,
    } for item in (result.memories or [])]
    return {"memories": memories, "card_patch": dict(result.card_patch or {}),
            "crisis": bool(result.crisis)}


def _reply_text(response) -> str:
    """把一次模型响应的正文取成字符串(``AIMessage`` 或纯字符串)。"""
    content = getattr(response, "content", response)
    if isinstance(content, list):
        content = "".join(str(item.get("text") if isinstance(item, dict) else item)
                          for item in content)
    return str(content or "")


def _reply_usage(response, config) -> tuple[int, int, str]:
    """从一次模型响应里取用量 ``(输入, 输出, 模型名)``。"""
    usage = getattr(response, "usage_metadata", None) or {}
    meta = getattr(response, "response_metadata", None) or {}
    model = str(meta.get("model_name") or meta.get("model") or
                getattr(config, "chat_model", "") or "")
    return (int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0), model)


def complete_text(config, messages, *, temperature: float | None = None,
                  max_tokens: int | None = None,
                  timeout: float | None = None) -> TextReply | None:
    """调一次模型取纯文本(异常只记日志并返回 ``None``)。

    参数说明:
        config: ``BotModelConfig`` 实例。
        messages: LangChain 消息数组。
        temperature: 温度覆盖;为空沿用配置里的温度。
        max_tokens: 输出上限覆盖;为空沿用配置里的上限。
        timeout: 单次调用超时覆盖(秒);为空沿用 ``BOT_LLM_TIMEOUT``。

    返回参数:
        ``TextReply``(正文 + 用量);调用失败时返回 ``None``(不抛异常)。

    使用示例:
        ``reply = complete_text(config, messages)``
    """
    try:
        model = build_chat_model(config, temperature=temperature, max_tokens=max_tokens,
                                 timeout=timeout)
        response = model.invoke(list(messages))
    except Exception as exc:  # noqa: BLE001  链失败不冒泡到轮次
        reason = _failure_reason(exc)
        logger.warning("模型链调用失败:%s reason=%s", type(exc).__name__, reason)
        _LAST_USAGE.set(_failure_usage(reason))
        return None
    info = _usage_from_response(response, config)
    _LAST_USAGE.set(info)
    return TextReply(text=_reply_text(response).strip(),
                     prompt_tokens=info["prompt_tokens"],
                     completion_tokens=info["completion_tokens"],
                     model=info["model"], usage_known=info["usage_known"])


def extract_turn(config, *, user_text: str, bot_text: str,
                 card_text: str = "", timeout: float | None = None) -> dict | None:
    """抽取一轮对话里的记忆、画像补丁与危机标记。

    参数说明:
        config: ``BotModelConfig`` 实例。
        user_text: 用户这一轮说的话。
        bot_text: bot 这一轮的回复。
        card_text: 现有画像的纯文本渲染(可为空)。
        timeout: 单次调用超时覆盖(秒);抽取任务传 ``BOT_EXTRACT_TIMEOUT``,为空沿用
            ``BOT_LLM_TIMEOUT``。

    返回参数:
        ``{"memories", "card_patch", "crisis"}``;模型失败或输出解析不出对象时返回 ``None``。

    使用示例:
        ``payload = extract_turn(config, user_text="我叫林夏", bot_text="记住了")``

    备注信息:
        先试 ``with_structured_output``(模型支持时输出形状由 Pydantic 约束),
        不支持或解析失败再回退「纯文本 + 宽容 JSON 解析」——两条路的结果形状一致。
    """
    messages = extraction_messages(user_text, bot_text, card_text)
    try:
        chain = build_chat_model(
            config, temperature=EXTRACT_TEMPERATURE,
            timeout=timeout).with_structured_output(ExtractionResult, include_raw=True)
        result = chain.invoke(messages)
    except (NotImplementedError, BadRequestError, ValueError, OutputParserException) as exc:
        logger.info("抽取结构化输出不可用,回退纯文本解析:%s", type(exc).__name__)
        result = None
    except Exception as exc:  # 网络故障和出站拒绝不再发送第二个请求
        reason = _failure_reason(exc)
        logger.warning("抽取请求失败:%s reason=%s", type(exc).__name__, reason)
        _LAST_USAGE.set(_failure_usage(reason))
        return None
    raw = None
    if isinstance(result, dict) and ("parsed" in result or "raw" in result):
        raw = result.get("raw")
        result = result.get("parsed")
    if isinstance(result, ExtractionResult):
        if raw is not None:
            _LAST_USAGE.set(_usage_from_response(raw, config))
        else:
            _LAST_USAGE.set({"prompt_tokens": 0, "completion_tokens": 0,
                             "model": str(getattr(config, "chat_model", "") or ""),
                             "usage_known": False, "failed": False})
        return extraction_payload(result)
    reply = complete_text(config, messages, temperature=EXTRACT_TEMPERATURE, timeout=timeout)
    if reply is None:
        return None
    try:
        payload = JsonOutputParser().parse(reply.text)
    except OutputParserException:
        payload = prompts.parse_json_object(reply.text)
    if not isinstance(payload, dict):
        logger.warning("记忆抽取输出不是 JSON 对象")
        _mark_failed_reason("invalid_json")
        return None
    return payload


def summarize_transcript(config, transcript: str) -> TextReply | None:
    """给一段会话原文写摘要(纯文本链)。

    参数说明:
        config: ``BotModelConfig`` 实例。
        transcript: 已经拼好的会话原文(``_transcript`` 的产物)。

    返回参数:
        ``TextReply``;调用失败返回 ``None``。

    使用示例:
        ``reply = summarize_transcript(config, "对方:今天好累\\n你:怎么了")``
    """
    messages = [SystemMessage(content=SUMMARY_SYSTEM_PROMPT),
                HumanMessage(content=str(transcript or ""))]
    return complete_text(config, messages, temperature=SUMMARY_TEMPERATURE, max_tokens=500)


def proactive_message(config, messages) -> TextReply | None:
    """让模型写一条主动消息(纯文本链,不带工具)。

    参数说明:
        config: ``BotModelConfig`` 实例。
        messages: ``prompts.build_proactive_messages`` 拼好的消息数组。

    返回参数:
        ``TextReply``;调用失败返回 ``None``。

    使用示例:
        ``reply = proactive_message(config, messages)``
    """
    return complete_text(config, list(messages))


def proactive_retry(config, messages) -> TextReply | None:
    """带一句纠偏约束再问一次(主动消息输出不合格时用)。

    参数说明:
        config: ``BotModelConfig`` 实例。
        messages: 已经拼好的主动消息消息数组。

    返回参数:
        ``TextReply``;调用失败返回 ``None``。

    使用示例:
        ``reply = proactive_retry(config, messages)``

    备注信息:
        只追加一条 system 纠偏约束,不改前面的消息;是否采用由调用方判。
    """
    return complete_text(config, [*list(messages), SystemMessage(content=PROACTIVE_RETRY_NUDGE)])


__all__ = ["EXTRACT_SYSTEM_PROMPT", "EXTRACT_TEMPERATURE", "ExtractedMemory", "ExtractionResult",
           "PROACTIVE_RETRY_NUDGE", "SUMMARY_SYSTEM_PROMPT", "SUMMARY_TEMPERATURE", "TextReply",
           "complete_text", "extract_turn", "extraction_messages", "extraction_payload",
           "pop_last_usage", "proactive_message", "proactive_retry", "reset_usage",
           "summarize_transcript"]
