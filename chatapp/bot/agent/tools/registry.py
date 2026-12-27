"""工具注册表：数据库快照、本地处理器解析、网关校验与模型可见定义。

设计要点:
    - 工具定义来自数据库 ``BotTool``，运行时按 ``BotToolRegistryState.revision`` 缓存快照；
    - 本地工具只保留代码内处理器（``handler_key`` → ``LocalHandler``），定义、启停与限额在库；
    - ``visible_specs(scenario)`` 过滤启用、场景、处理器/服务可用性，再交给模型绑定；
    - ``model_definitions`` 只给 ``name`` / ``description`` / 参数 Schema。
"""

import json
import threading
from dataclasses import dataclass, field
from datetime import date, datetime
from datetime import timezone as dt_timezone
from typing import Callable

from django.conf import settings
from django.db import transaction
from django.utils import timezone

#: 普通轮次聊天场景(主动消息 / 记忆抽取 / 摘要 / 输出纠偏都不给工具)
SCENARIO_CHAT = "chat"
#: 有帮助证据的轮次只允许本地计算，保留产品引用校验。
SCENARIO_EVIDENCE = "evidence"
#: 工具策略版本:写进 ``BotToolRun.policy_version``,策略一改就跟着升
POLICY_VERSION = "p4.0"
#: 固定兜底文案:只告诉用户「没算出」,绝不把参数或内部错误当气泡发出去
FALLBACK_NOT_COMPUTED = "这个我这边没算出来,换个说法再问我一次吧。"
FALLBACK_AMBIGUOUS = "这个日子没说是哪一年的,你告诉我具体年份我再算。"
#: 客户端 / 模型传入这些字段一律拒绝(spec §5):账号、绑定、凭据、目的地址等
FORBIDDEN_FIELDS = frozenset({
    "account", "account_id", "user", "user_id", "binding", "binding_id",
    "credential", "credentials", "token", "access_token", "refresh_token",
    "api_key", "apikey", "secret", "password", "cookie", "authorization",
    "url", "uri", "host", "endpoint", "callback", "webhook", "target", "target_url",
    "destination", "phone", "email",
})

#: 网关错误类别(写库与日志用短码,固定枚举)
ERR_UNKNOWN_TOOL = "unknown_tool"
ERR_SCENARIO_DENIED = "scenario_denied"
ERR_INVALID_ARGUMENTS = "invalid_arguments"
ERR_FORBIDDEN_FIELD = "forbidden_field"
ERR_UNKNOWN_FIELD = "unknown_field"
ERR_MISSING_FIELD = "missing_field"
ERR_INVALID_TYPE = "invalid_type"
ERR_INVALID_FORMAT = "invalid_format"
ERR_INVALID_VALUE = "invalid_value"
ERR_INTENT_MISMATCH = "intent_mismatch"
ERR_AMBIGUOUS_DATE = "ambiguous_date"
ERR_EXECUTION_FAILED = "execution_failed"
ERR_INVALID_OUTPUT = "invalid_output"
ERR_TIMEOUT = "timeout"
ERR_RESULT_TOO_LARGE = "result_too_large"
ERR_PROTOCOL = "protocol_error"
ERR_TOOLS_UNAVAILABLE = "tools_unavailable"

#: 工具能处理的日期范围:早于 1900 / 晚于 2100 判非法,避免离谱输入
MIN_TOOL_DATE = date(1900, 1, 1)
MAX_TOOL_DATE = date(2100, 12, 31)

_SCHEMA_TYPES = {"object", "array", "string", "integer", "number", "boolean"}
_SCHEMA_KEYS = {"type", "properties", "required", "additionalProperties", "description", "title",
                "enum", "pattern", "format", "minimum", "maximum", "minLength", "maxLength",
                "maxItems", "items"}

_LOCK = threading.Lock()
_CACHE = {"revision": -1, "registry": None}


class ToolError(Exception):
    """工具执行器抛出的可归类失败(不携带用户可见文案)。"""

    def __init__(self, category: str):
        """构造一条工具失败。

        参数说明:
            category: 错误类别短码(如 ``invalid_format`` / ``invalid_value``)。

        返回参数:
            无返回值(异常对象)。

        使用示例:
            ``raise ToolError(ERR_INVALID_VALUE)``

        备注信息:
            消息文本只给日志分类用,不包含参数值;用户只会看到固定兜底文案。
        """
        super().__init__(category)
        self.category = category


@dataclass(frozen=True)
class ToolSpec:
    """一个工具的运行时登记项(由数据库行 + 本地处理器编译而来)。

    Attributes:
        name: 模型看到的工具名(也是网关查找键)。
        version: 工具版本;模型可见定义变化时升版本(写进 ``BotToolRun``)。
        description: 给模型看的说明(受控文本,由仓库审核)。
        input_schema: 输入 JSON Schema(网关独立校验;``additionalProperties: false``)。
        output_schema: 输出 JSON Schema(执行后复查)。
        scenarios: 允许的场景(``chat`` / ``evidence``)。
        data_scope: 数据范围说明。
        timeout_seconds: 单次执行超时(秒)。
        max_result_tokens: 结果 token 上限(与全局 ``BOT_TOOL_RESULT_MAX_TOKENS`` 取小)。
        executor: ``executor(arguments: dict) -> dict`` 的纯函数(本地工具)。
        intent: ``intent(user_text: str, arguments: dict) -> str``;返回空串表示通过。
        normalize: ``normalize(arguments: dict, text: str) -> dict``;归一参数。
        extract: 兼容字段(已不再使用)。
        guidance: 模型使用该工具时的补充纪律,只在向模型提供该工具时注入 system。
        tool: 暴露给模型的 LangChain ``StructuredTool``。
    """

    name: str
    version: str
    description: str
    input_schema: dict
    output_schema: dict
    scenarios: tuple
    data_scope: str
    timeout_seconds: float
    max_result_tokens: int
    executor: object
    intent: object = None
    normalize: object = None
    extract: object = None
    guidance: str = ""
    tool: object = field(default=None)
    executor_type: str = "local"
    server_key: str = ""
    remote_tool: str = ""
    cache_ttl: int = 0
    stale_seconds: int = 0
    render_cached: object = None
    status: str = "active"
    server: object = None
    handler_key: str = ""


def validate_schema(schema) -> None:
    """校验 JSON Schema 属于网关支持的子集；不合法抛 ToolError(ERR_INVALID_ARGUMENTS)。

    参数说明:
        schema: 待校验的 JSON Schema 字典。
    """

    def walk(node):
        """递归检查一个 schema 节点。"""
        if (not isinstance(node, dict) or set(node) - _SCHEMA_KEYS
                or node.get("type") not in _SCHEMA_TYPES):
            raise ToolError(ERR_INVALID_ARGUMENTS)
        if node.get("type") == "object":
            props = node.get("properties")
            required = node.get("required", [])
            if (not isinstance(props, dict) or not isinstance(required, list)
                    or any(key not in props for key in required)
                    or node.get("additionalProperties") not in (None, False)):
                raise ToolError(ERR_INVALID_ARGUMENTS)
            for value in props.values():
                walk(value)
        if node.get("type") == "array":
            walk(node.get("items"))
        if node.get("type") == "string":
            if "enum" in node and not isinstance(node["enum"], list):
                raise ToolError(ERR_INVALID_ARGUMENTS)
            if "pattern" in node:
                try:
                    import re

                    re.compile(str(node["pattern"]))
                except re.error as exc:
                    raise ToolError(ERR_INVALID_ARGUMENTS) from exc
        if node.get("type") in ("integer", "number"):
            for key in ("minimum", "maximum"):
                if key in node and not isinstance(node[key], (int, float)):
                    raise ToolError(ERR_INVALID_ARGUMENTS)
        if node.get("type") in ("string", "array"):
            for key in ("minLength", "maxLength", "maxItems"):
                if key in node and (not isinstance(node[key], int) or node[key] < 0):
                    raise ToolError(ERR_INVALID_ARGUMENTS)

    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ToolError(ERR_INVALID_ARGUMENTS)
    walk(schema)


def _render_cached(value, timestamp):
    """通用旧缓存降级文案：只带 UTC 时间，不拼接远端自由文本。"""
    stamp = datetime.fromtimestamp(timestamp, dt_timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return f"暂时查不到最新信息。按 {stamp} 的缓存结果为准，请以最新公告为准。"


def _blocked(**_kwargs):
    """占位执行函数：模型只能经网关执行，StructuredTool 直调一律失败。"""
    raise RuntimeError("gateway_only")


class ToolRegistry:
    """工具注册表：运行时只读快照 + 超级管理员写入接口。"""

    def __init__(self, specs):
        """持有已编译的不可变 ToolSpec 列表。

        参数说明:
            specs: 已编译的 ``ToolSpec`` 序列。
        """
        self._specs = tuple(specs)
        self._by_name = {spec.name: spec for spec in self._specs}

    @classmethod
    def reset_cache(cls) -> None:
        """清空进程内快照（测试与显式刷新用）。"""
        with _LOCK:
            _CACHE["revision"] = -1
            _CACHE["registry"] = None

    @classmethod
    def snapshot(cls) -> "ToolRegistry":
        """按 BotToolRegistryState.revision 缓存并返回只读快照。"""
        from ...models import BotToolRegistryState

        revision = BotToolRegistryState.current_revision()
        with _LOCK:
            if _CACHE["revision"] == revision and _CACHE["registry"] is not None:
                return _CACHE["registry"]
        from ...models import BotTool

        registry = cls([_compile(row) for row in BotTool.objects.select_related("server").order_by("name")])
        with _LOCK:
            _CACHE.update(revision=revision, registry=registry)
        return registry

    def all_tools(self) -> list["ToolSpec"]:
        """全部已编译工具（含草稿/停用；供后台/登记展示）。"""
        return list(self._specs)

    def get_tool(self, name: str) -> "ToolSpec | None":
        """按名称取已编译工具。

        参数说明:
            name: 工具名。
        """
        spec = self._by_name.get(str(name or "").strip())
        return spec if spec is not None and spec.status == "active" else None

    def visible_specs(self, scenario: str, executor_type: str = "") -> list["ToolSpec"]:
        """按场景与执行类型筛选当前可用工具（active + 处理器/服务可用）。

        参数说明:
            scenario: 场景短码（``chat`` / ``evidence``）。
            executor_type: 可选执行类型过滤（``local`` / ``mcp``；空串不过滤）。
        """
        from django.conf import settings

        result = []
        for spec in self._specs:
            if spec.status != "active" or not scenario or scenario not in spec.scenarios:
                continue
            if executor_type and spec.executor_type != executor_type:
                continue
            if spec.executor_type == "local":
                if handlers.get(spec.handler_key) is None:
                    continue
            else:
                if not getattr(settings, "BOT_MCP_ENABLED", False) or spec.server is None:
                    continue
                if (spec.server.status != "active" or not spec.server.definition_hash
                        or spec.server.health in ("mcp_definition_changed", "mcp_unavailable",
                                                  "mcp_timeout", "mcp_target_denied",
                                                  "mcp_credential")):
                    continue
            result.append(spec)
        return result

    def visible_tools(self, scenario: str) -> list:
        """某场景下可给模型绑定的 StructuredTool 列表。

        参数说明:
            scenario: 场景短码。
        """
        return [spec.tool for spec in self.visible_specs(scenario) if spec.tool is not None]

    @classmethod
    def _validate(cls, executor_type, handler_key, input_schema, output_schema, scenarios,
                  data_scope, timeout_seconds, max_result_tokens, server=None, remote_tool="",
                  require_handler: bool = True):
        """保存前校验字段与处理器/服务可用性；失败抛 ToolError。"""
        validate_schema(input_schema)
        validate_schema(output_schema)
        if not scenarios or any(item not in (SCENARIO_CHAT, SCENARIO_EVIDENCE) for item in scenarios):
            raise ToolError(ERR_INVALID_ARGUMENTS)
        if not data_scope or not timeout_seconds or float(timeout_seconds) <= 0 or int(max_result_tokens) <= 0:
            raise ToolError(ERR_INVALID_ARGUMENTS)
        if executor_type not in ("local", "mcp"):
            raise ToolError(ERR_INVALID_ARGUMENTS)
        if executor_type == "local" and require_handler and handlers.get(handler_key) is None:
            raise ToolError(ERR_UNKNOWN_TOOL)
        if executor_type == "mcp" and (server is None or not remote_tool):
            raise ToolError(ERR_INVALID_ARGUMENTS)

    @classmethod
    @transaction.atomic
    def _touch(cls, actor):
        """递增注册表版本并清进程内缓存。"""
        from ...models import BotToolRegistryState

        BotToolRegistryState.bump()
        cls.reset_cache()

    @classmethod
    @transaction.atomic
    def create(cls, actor, **fields) -> "BotTool":
        """新建工具（默认 draft）；写 created_by 并在事务内 bump revision。

        参数说明:
            actor: 操作人（账号对象，可为 None）。
            fields: ``BotTool`` 字段。
        """
        from ...models import BotTool

        executor_type = fields.get("executor_type", "local")
        if executor_type not in ("local", "mcp"):
            raise ToolError(ERR_INVALID_ARGUMENTS)
        fields = dict(fields)
        fields.setdefault("executor_type", "local")
        fields.pop("status", None)
        tool = BotTool.objects.create(status="draft", created_by=actor, updated_by=actor, **fields)
        cls._touch(actor)
        return tool

    @classmethod
    @transaction.atomic
    def update(cls, tool_id: int, actor, **fields) -> "BotTool":
        """更新工具；模型可见字段变化时 version+1（MCP 锁定字段拒绝修改）。

        参数说明:
            tool_id: 工具主键。
            actor: 操作人。
            fields: 要更新的字段。
        """
        from ...models import BotTool

        tool = BotTool.objects.select_for_update().select_related("server").get(pk=tool_id)
        locked = {"server", "remote_tool", "input_schema", "output_schema", "executor_type", "handler_key"}
        if tool.executor_type == "mcp" and locked & set(fields):
            raise ToolError(ERR_INVALID_ARGUMENTS)
        fields.pop("status", None)
        changed = {key: value for key, value in fields.items()
                   if hasattr(tool, key) and getattr(tool, key) != value}
        if not changed:
            return tool
        merged = {name: getattr(tool, name) for name in (
            "executor_type", "handler_key", "input_schema", "output_schema", "scenarios",
            "data_scope", "timeout_seconds", "max_result_tokens", "server", "remote_tool")}
        merged.update({key: value for key, value in changed.items() if key in merged})
        cls._validate(**merged, require_handler=False)
        bump = bool({"description", "input_schema", "output_schema", "guidance",
                     "scenarios", "data_scope"} & set(changed))
        for key, value in changed.items():
            setattr(tool, key, value)
        if bump:
            tool.version += 1
        tool.updated_by = actor
        tool.save()
        cls._touch(actor)
        return tool

    @classmethod
    @transaction.atomic
    def set_status(cls, tool_id: int, status: str, actor) -> "BotTool":
        """启用/停用/退回草稿；启用前校验处理器或服务已审核。

        参数说明:
            tool_id: 工具主键。
            status: 目标状态（``draft`` / ``active`` / ``disabled``）。
            actor: 操作人。
        """
        from ...models import BotTool

        tool = BotTool.objects.select_for_update().select_related("server").get(pk=tool_id)
        if status not in ("draft", "active", "disabled"):
            raise ToolError(ERR_INVALID_ARGUMENTS)
        if status == "active":
            cls._validate(tool.executor_type, tool.handler_key, tool.input_schema, tool.output_schema,
                          tool.scenarios, tool.data_scope, tool.timeout_seconds, tool.max_result_tokens,
                          tool.server, tool.remote_tool)
            if tool.executor_type == "mcp" and (tool.server is None or tool.server.status != "active"):
                raise ToolError(ERR_TOOLS_UNAVAILABLE)
            tool.approved_by, tool.approved_at = actor, timezone.now()
        tool.status = status
        tool.updated_by = actor
        tool.save()
        cls._touch(actor)
        return tool

    @classmethod
    @transaction.atomic
    def delete(cls, tool_id: int, actor) -> None:
        """物理删除工具并递增版本（下一个轮次生效）。

        参数说明:
            tool_id: 工具主键。
            actor: 操作人。
        """
        from ...models import BotTool

        BotTool.objects.filter(pk=tool_id).delete()
        cls._touch(actor)


def _compile(row) -> "ToolSpec":
    """把 BotTool 行 + 本地处理器编译成运行时 ToolSpec。"""
    from langchain_core.tools import StructuredTool

    handler = handlers.get(row.handler_key) if row.executor_type == "local" else None
    intent = handler.intent if handler else None
    extract = None
    if row.executor_type == "mcp" and row.remote_tool == "holiday_lookup":
        # Task 5 前的过渡兼容：旧授权流程仍按原话校验节假日查询意图。
        from .holiday import _extract as holiday_extract
        from .holiday import _intent as holiday_intent

        intent = holiday_intent
        extract = holiday_extract
    tool = StructuredTool.from_function(func=_blocked, name=row.name, description=row.description,
                                        args_schema=row.input_schema)
    return ToolSpec(
        name=row.name, version=str(row.version), description=row.description,
        input_schema=row.input_schema, output_schema=row.output_schema,
        scenarios=tuple(row.scenarios), data_scope=row.data_scope,
        timeout_seconds=row.timeout_seconds, max_result_tokens=row.max_result_tokens,
        executor=handler.executor if handler else None,
        intent=intent,
        normalize=handler.normalize if handler else None,
        extract=extract,
        guidance=row.guidance, tool=tool, executor_type=row.executor_type,
        server_key=row.server.key if row.server_id else "", remote_tool=row.remote_tool,
        cache_ttl=row.cache_ttl, stale_seconds=row.stale_seconds,
        render_cached=_render_cached if row.executor_type == "mcp" else None,
        status=row.status, server=row.server, handler_key=row.handler_key,
    )


def all_tools() -> list["ToolSpec"]:
    """模块级兼容入口：当前快照的全部工具。"""
    return ToolRegistry.snapshot().all_tools()


def get_tool(name: str) -> "ToolSpec | None":
    """模块级兼容入口：按名称取工具。

    参数说明:
        name: 工具名。
    """
    return ToolRegistry.snapshot().get_tool(name)


def visible_specs(scenario: str, *, executor_type: str = "local") -> list["ToolSpec"]:
    """模块级兼容入口：按场景取可见登记项。

    参数说明:
        scenario: 场景短码。
        executor_type: 执行类型过滤（默认 ``local``）。
    """
    return ToolRegistry.snapshot().visible_specs(scenario, executor_type)


def visible_tools(scenario: str) -> list:
    """模块级兼容入口：按场景取 StructuredTool 列表。

    参数说明:
        scenario: 场景短码。
    """
    return ToolRegistry.snapshot().visible_tools(scenario)


def scenario_for(retrieval, knowledge_module) -> str:
    """由检索结论决定本轮工具场景(场景解析唯一入口)。

    参数说明:
        retrieval: 知识检索结果;没有检索时为 ``None``。
        knowledge_module: 知识模块(提供 KIND_CHAT 与 KIND_EVIDENCE);为空表示非普通检索路径。

    返回参数:
        场景短码;空串表示本轮不向模型提供工具。

    使用示例:
        ``scenario = scenario_for(state.get("retrieval"), knowledge_module)``
    """
    if knowledge_module is None:
        return ""
    kind = getattr(retrieval, "kind", "") if retrieval is not None else ""
    if not kind or kind == knowledge_module.KIND_CHAT:
        return SCENARIO_CHAT
    if kind == knowledge_module.KIND_EVIDENCE:
        return SCENARIO_EVIDENCE
    return ""


def model_definitions(tools_list) -> list[dict]:
    """把 StructuredTool 列表转成 OpenAI 兼容的工具定义（只留名称/说明/参数）。

    参数说明:
        tools_list: StructuredTool 列表。
    """
    definitions = []
    for tool in tools_list or []:
        schema = getattr(tool, "args_schema", None)
        parameters = dict(schema) if isinstance(schema, dict) else dict(getattr(tool, "args", None) or {})
        definitions.append({"type": "function", "function": {
            "name": str(getattr(tool, "name", "") or ""),
            "description": str(getattr(tool, "description", "") or ""),
            "parameters": parameters}})
    return definitions


def definition_tokens(definitions) -> int:
    """估算工具定义 token 数；空列表为 0。

    参数说明:
        definitions: 工具定义列表或 StructuredTool 列表。
    """
    if not definitions:
        return 0
    from ..prompts import estimate_tokens

    items = list(definitions)
    if items and not isinstance(items[0], dict):
        items = model_definitions(items)
    return estimate_tokens(json.dumps(items, ensure_ascii=False, sort_keys=True))


def result_text(value: dict) -> str:
    """把工具输出序列化为确定性 JSON 文本。

    参数说明:
        value: 执行器输出字典。
    """
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


from . import handlers  # noqa: E402,F401  放在常量与类定义之后，避免与处理器模块循环导入
