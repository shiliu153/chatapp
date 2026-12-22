"""测试用的假聊天模型与消息工具(bot 各用例共享;生产代码不 import 它)。

设计要点:
    1. ``ScriptedChatModel`` 按脚本返回 ``AIMessage``:可指定多次回复、可抛错、可挂钩子;
       支持 ``with_structured_output``(把脚本里的 JSON 文本按给定 Pydantic 模型校验);
    2. ``messages_as_dicts`` / ``all_content`` 把 LangChain 消息数组转回旧用例熟悉的
       ``{"role", "content"}`` 形状,断言仍按老口径读;
    3. 只服务于用例:不进任何生产路径。
"""

import json

from langchain_core.messages import AIMessage

from . import prompts

#: LangChain 消息类型 → 旧用例的角色名
_ROLE = {"system": "system", "human": "user", "ai": "assistant", "tool": "tool"}

#: 默认的模型回复(与真模型同形的 JSON 正文)
DEFAULT_REPLY = '{"bubbles": ["嗯,我在"], "mood": 4}'


def message_text(message) -> str:
    """把一条 LangChain 消息(或纯字符串 / 字典)的正文取成字符串。

    参数说明:
        message: 消息对象、字典或字符串。

    返回参数:
        正文字符串。

    使用示例:
        ``text = message_text(messages[0])``
    """
    if isinstance(message, str):
        return message
    if isinstance(message, dict):
        return str(message.get("content") or "")
    content = getattr(message, "content", message)
    if isinstance(content, list):
        return "".join(str(item.get("text") if isinstance(item, dict) else item)
                       for item in content)
    return str(content or "")


def message_role(message) -> str:
    """把一条 LangChain 消息的类型映射成旧用例熟悉的角色名。

    参数说明:
        message: 消息对象或字典。

    返回参数:
        ``system`` / ``user`` / ``assistant`` / ``tool``。

    使用示例:
        ``self.assertEqual(message_role(messages[0]), "system")``
    """
    if isinstance(message, dict):
        return str(message.get("role") or "user")
    return _ROLE.get(str(getattr(message, "type", "")), "user")


def messages_as_dicts(messages) -> list[dict]:
    """把 LangChain 消息数组转成 ``{"role", "content"}`` 字典列表(断言用)。

    参数说明:
        messages: 消息数组。

    返回参数:
        等长的字典列表。

    使用示例:
        ``dicts = messages_as_dicts(model.messages[0])``
    """
    return [{"role": message_role(item), "content": message_text(item)} for item in messages]


def all_content(messages) -> str:
    """把一份消息数组的正文全部拼起来(判断「某段内容有没有进 prompt」)。

    参数说明:
        messages: 消息数组。

    返回参数:
        以换行拼接的正文。

    使用示例:
        ``self.assertNotIn("乌龙茶", all_content(messages))``
    """
    return "\n".join(message_text(item) for item in messages)


class _StructuredRunnable:
    """``with_structured_output`` 的返回值:调假模型并按 schema 校验 JSON。"""

    def __init__(self, model, schema):
        """记下底层假模型与目标 schema。

        参数说明:
            model: ``ScriptedChatModel``。
            schema: 目标 Pydantic 模型类。
        """
        self.model = model
        self.schema = schema

    def invoke(self, messages):
        """调底层假模型并把正文解析成 ``schema``(解析不了就抛 ``ValueError``)。

        参数说明:
            messages: 本次调用收到的消息数组。

        返回参数:
            ``schema`` 的实例。
        """
        response = self.model.invoke(messages)
        payload = prompts.parse_json_object(message_text(response))
        if not isinstance(payload, dict):
            raise ValueError("结构化输出不是 JSON 对象")
        return self.schema.model_validate(payload)


class ScriptedChatModel:
    """按脚本返回 ``AIMessage`` 的假聊天模型(可抛错、可挂钩子、可结构化输出)。"""

    def __init__(self, *replies, side_effect=None, on_call=None, prompt_tokens=11,
                 completion_tokens=7, model="fake-model"):
        """构造假模型。

        参数说明:
            *replies: 依次返回的正文;用完后重复最后一条;为空时用默认回复。
            side_effect: 非空时每次调用都按它来:异常实例直接抛,可调用对象
                ``side_effect(index, model)`` 返回正文或抛错。
            on_call: 每次调用前的回调 ``on_call(index, model)``。
            prompt_tokens: 每次调用回报的输入 token 数。
            completion_tokens: 每次调用回报的输出 token 数。
            model: 回报的模型名。

        返回参数:
            无返回值(构造函数)。
        """
        self.replies = list(replies) or [DEFAULT_REPLY]
        self.side_effect = side_effect
        self.on_call = on_call
        self.prompt_tokens = int(prompt_tokens)
        self.completion_tokens = int(completion_tokens)
        self.model = str(model)
        self.calls = 0
        self.messages: list[list] = []
        self.bound_tools: list[list] = []

    def invoke(self, messages):
        """返回一条 ``AIMessage``(带 usage_metadata),并记录收到的消息。

        参数说明:
            messages: 本次调用收到的 LangChain 消息数组。

        返回参数:
            ``AIMessage``。

        使用示例:
            ``model.invoke(messages)``
        """
        index = self.calls
        self.calls += 1
        self.messages.append(list(messages))
        if self.on_call is not None:
            self.on_call(index, self)
        text = None
        if self.side_effect is not None:
            if isinstance(self.side_effect, BaseException):
                raise self.side_effect
            text = self.side_effect(index, self)
        if text is None:
            text = self.replies[min(index, len(self.replies) - 1)]
        if isinstance(text, AIMessage):
            return text
        return AIMessage(
            content=str(text),
            usage_metadata={"input_tokens": self.prompt_tokens,
                            "output_tokens": self.completion_tokens,
                            "total_tokens": self.prompt_tokens + self.completion_tokens},
            response_metadata={"model_name": self.model},
        )

    def with_structured_output(self, schema, **kwargs):
        """返回一个「按 schema 校验」的可调用对象(结构化输出链的假实现)。

        参数说明:
            schema: 目标 Pydantic 模型类。
            **kwargs: LangChain 的其余参数(未用)。

        返回参数:
            ``_StructuredRunnable``。
        """
        return _StructuredRunnable(self, schema)

    def bind_tools(self, tools, **kwargs):
        """返回自己(假模型不真正绑定工具,调用仍走 ``invoke``)。

        参数说明:
            tools: 工具定义列表(未用)。
            **kwargs: 其余参数(未用)。

        返回参数:
            同一个假模型对象。
        """
        self.bound_tools.append([str(getattr(item, "name", "")) for item in tools])
        return self


def json_reply(payload) -> str:
    """把一份字典转成模型回复用的 JSON 文本。

    参数说明:
        payload: 要序列化的字典。

    返回参数:
        JSON 字符串(中文不转义)。

    使用示例:
        ``reply = json_reply({"bubbles": ["嗯"], "mood": 4})``
    """
    return json.dumps(payload, ensure_ascii=False)
