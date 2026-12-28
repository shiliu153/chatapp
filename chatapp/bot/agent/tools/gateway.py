"""工具网关:独立校验(类型 / 枚举 / 范围 / 未知字段 / 禁用字段 / 用户原话意图)与协议解析。

设计要点:
    1. 网关在**任何执行之前**运行:校验不通过,执行器一次都不会被调用;
    2. 只认原生 ``tool_calls``(LangChain ``AIMessage.tool_calls``):每次响应最多一个调用;
       并行 / 多个 / 嵌套 / 参数不是合法 JSON 一律判协议错误,不给出可执行的调用;
    3. 校验顺序固定:未登记 → 场景 → 结构 → 禁用字段 → 必填 / 未知字段 / 类型 / 格式 /
       范围 → 意图;每步失败只返回短码,不回显参数值。
    4. 远程 MCP 工具只做基础校验:工具存在(登记/启用/场景)、必填字段齐全与敏感字段拦截;
       参数类型 / 枚举 / 格式等对错由 MCP 服务器判定并返回。
"""

import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import NamedTuple

from .registry import (ERR_AMBIGUOUS_DATE, ERR_FORBIDDEN_FIELD, ERR_INTENT_MISMATCH,
                       ERR_INVALID_ARGUMENTS, ERR_INVALID_FORMAT, ERR_INVALID_TYPE,
                       ERR_INVALID_VALUE, ERR_MISSING_FIELD, ERR_SCENARIO_DENIED,
                       ERR_UNKNOWN_FIELD, ERR_UNKNOWN_TOOL, FORBIDDEN_FIELDS, MAX_TOOL_DATE,
                       MIN_TOOL_DATE, ToolError, get_tool)

#: ``format`` 取这两种值的字符串按日期校验;``date_or_month_day`` 还接受缺年份的 ``MM-DD``
_DATE_FORMATS = ("date", "date_or_month_day")
_MONTH_DAY_RE = re.compile(r"^(\d{2})-(\d{2})$")

#: 协议错误短码:并行 / 多个调用、嵌套调用、参数不是合法 JSON 对象、结构不合法 / 缺 id / 缺 name
PROTOCOL_PARALLEL = "parallel_tool_calls"
PROTOCOL_NESTED = "nested_tool_call"
PROTOCOL_ARGUMENTS = "invalid_arguments"
PROTOCOL_INVALID = "invalid_tool_calls"
PROTOCOL_MISSING_ID = "missing_call_id"
PROTOCOL_MISSING_NAME = "missing_tool_name"


@dataclass(frozen=True)
class GatewayResult:
    """网关校验结果:通过时带登记项与归一后的参数,不通过时只带错误类别。

    Attributes:
        ok: 是否通过。
        error_category: 不通过时的类别短码。
        spec: 通过时的 ``ToolSpec``。
        arguments: 通过时的参数副本。
    """

    ok: bool
    error_category: str = ""
    spec: object = None
    arguments: dict = field(default_factory=dict)


class ToolCall(NamedTuple):
    """模型通过原生 ``tool_calls`` 提出的一个结构化工具请求。

    Attributes:
        call_id: 供应商给的调用 id(结果回填时按它关联)。
        name: 工具名(网关还要判断它是否已登记)。
        arguments: **已经严格解析**成字典的参数;解析失败时不会构造出本对象。
    """

    call_id: str
    name: str
    arguments: dict


def _type_ok(expected: str, value) -> bool:
    """JSON Schema 的基本类型判断(``bool`` 不算整数)。

    参数说明:
        expected: Schema 里的 ``type``(string / integer / number / boolean / object / array)。
        value: 待判定的值。

    返回参数:
        True 表示类型匹配。

    使用示例:
        ``_type_ok("integer", 3)``
    """
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    return False


def _check_date_value(value: str, *, allow_month_day: bool = False) -> str:
    """校验日期字符串:完整日期查合法性与范围,缺年份月日只查月日是否合法。

    参数说明:
        value: 待校验的字符串(已过 ``pattern`` 的字面形状检查)。
        allow_month_day: True 时额外接受 ``MM-DD``(月日不合法算 ``invalid_value``)。

    返回参数:
        错误类别短码或空串。

    使用示例:
        ``error = _check_date_value("05-20", allow_month_day=True)``
    """
    if allow_month_day:
        match = _MONTH_DAY_RE.fullmatch(value)
        if match:
            try:
                date(2000, int(match.group(1)), int(match.group(2)))
            except ValueError:
                return ERR_INVALID_VALUE
            return ""
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return ERR_INVALID_FORMAT
    if not (MIN_TOOL_DATE <= parsed <= MAX_TOOL_DATE):
        return ERR_INVALID_VALUE
    return ""


def _check_value(schema: dict, value) -> str:
    """按一个属性 Schema 校验取值;通过返回空串,否则返回错误类别。

    参数说明:
        schema: 属性 Schema。
        value: 待校验的值。

    返回参数:
        错误类别短码或空串。

    使用示例:
        ``error = _check_value(schema["properties"]["start"], "today")``
    """
    expected = str(schema.get("type") or "")
    if expected and not _type_ok(expected, value):
        return ERR_INVALID_TYPE
    enum = schema.get("enum")
    if enum is not None and value not in enum:
        return ERR_INVALID_VALUE
    if expected == "string":
        pattern = schema.get("pattern")
        if pattern and not re.fullmatch(str(pattern), value):
            return ERR_INVALID_FORMAT
        date_format = str(schema.get("format") or "")
        if date_format in _DATE_FORMATS and value != "today":
            error = _check_date_value(value,
                                      allow_month_day=date_format == "date_or_month_day")
            if error:
                return error
        if "minLength" in schema and len(value) < int(schema["minLength"]):
            return ERR_INVALID_VALUE
        if "maxLength" in schema and len(value) > int(schema["maxLength"]):
            return ERR_INVALID_VALUE
    if expected in ("integer", "number"):
        if "minimum" in schema and value < schema["minimum"]:
            return ERR_INVALID_VALUE
        if "maximum" in schema and value > schema["maximum"]:
            return ERR_INVALID_VALUE
    if expected == "array":
        if "maxItems" in schema and len(value) > int(schema["maxItems"]):
            return ERR_INVALID_VALUE
        items = schema.get("items")
        if isinstance(items, dict):
            for item in value:
                error = _check_value(items, item)
                if error:
                    return error
    if expected == "object":
        return _check_object(schema, value)
    return ""


def _check_object(schema: dict, value) -> str:
    """校验一个对象值:必填、未知字段(``additionalProperties: false``)与各属性。

    参数说明:
        schema: 对象 Schema。
        value: 待校验的值。

    返回参数:
        错误类别短码或空串。

    使用示例:
        ``error = _check_object(spec.input_schema, arguments)``
    """
    if not isinstance(value, dict):
        return ERR_INVALID_TYPE
    properties = schema.get("properties") or {}
    for key in schema.get("required") or []:
        if key not in value:
            return ERR_MISSING_FIELD
    if schema.get("additionalProperties") is False:
        for key in value:
            if key not in properties:
                return ERR_UNKNOWN_FIELD
    for key, item in value.items():
        sub_schema = properties.get(key)
        if not isinstance(sub_schema, dict):
            continue
        error = _check_value(sub_schema, item)
        if error:
            return error
    return ""


def _has_forbidden_field(value) -> bool:
    """递归判断参数里有没有禁用字段(账号 / 绑定 / 凭据 / 目的地址等)。

    参数说明:
        value: 已解析的参数值。

    返回参数:
        True 表示含禁用字段。

    使用示例:
        ``if _has_forbidden_field(arguments): return GatewayResult(False, ...)``
    """
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).strip().lower() in FORBIDDEN_FIELDS:
                return True
            if _has_forbidden_field(item):
                return True
    elif isinstance(value, list):
        return any(_has_forbidden_field(item) for item in value)
    return False


def _resolve_ref(root, node):
    """解析本地 JSON Pointer ``$ref``（``#/...``）；非 ``$ref`` 原样返回，解析失败返回 None。

    参数说明:
        root: 根 Schema（``$defs`` / ``definitions`` 所在处）。
        node: 待解析的 Schema 节点。

    返回参数:
        解析后的 Schema 字典；非 ``$ref`` 返回原节点；无法解析返回 ``None``。

    使用示例:
        ``_resolve_ref(spec.input_schema, {"$ref": "#/$defs/range"})``
    """
    if not isinstance(node, dict) or not isinstance(node.get("$ref"), str):
        return node
    ref = node["$ref"]
    if not ref.startswith("#/"):
        return None
    current = root
    for part in ref[2:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current if isinstance(current, dict) else None


def _missing_required(schema, value, root, depth: int = 0) -> bool:
    """只按 Schema 的 ``required`` 判断必填字段是否齐全，不校验类型 / 枚举 / 格式。

    参数说明:
        schema: 当前节点的 Schema。
        value: 模型给出的参数值。
        root: 根 Schema（解析 ``$ref`` 用）。
        depth: 递归深度（防止自引用死循环）。

    返回参数:
        True 表示有必填字段缺失。

    使用示例:
        ``if _missing_required(spec.input_schema, arguments, spec.input_schema): ...``
    """
    if depth > 8 or not isinstance(schema, dict):
        return False
    resolved = schema
    hops = 0
    while isinstance(resolved, dict) and isinstance(resolved.get("$ref"), str):
        resolved = _resolve_ref(root, resolved)
        hops += 1
        if resolved is None or hops > 8:
            return False
    branches = resolved.get("allOf")
    if isinstance(branches, list):
        if any(_missing_required(item, value, root, depth + 1) for item in branches):
            return True
    for key in ("anyOf", "oneOf"):
        branches = resolved.get(key)
        if isinstance(branches, list) and branches:
            if all(_missing_required(item, value, root, depth + 1) for item in branches):
                return True
    properties = resolved.get("properties")
    required = resolved.get("required")
    if isinstance(required, list) and isinstance(value, dict):
        for key in required:
            if key not in value:
                return True
    if isinstance(value, dict) and isinstance(properties, dict):
        for key, sub_schema in properties.items():
            if key in value and _missing_required(sub_schema, value[key], root, depth + 1):
                return True
    items = resolved.get("items")
    if isinstance(value, list) and isinstance(items, dict):
        if any(_missing_required(items, item, root, depth + 1) for item in value):
            return True
    return False


def validate(name: str, arguments, *, user_text: str, scenario: str, spec=None) -> GatewayResult:
    """校验登记、场景、禁用字段、Schema 和用户原始意图。

    参数说明:
        name: 模型提出的工具名。
        arguments: 模型给出的参数(必须是 ``dict``)。
        user_text: 用户这一轮的原始输入(意图校验只读它,不信模型转述)。
        scenario: 当前工具场景。
        spec: 本轮快照里的工具登记项;为空时按名称查当前快照。

    返回参数:
        ``GatewayResult``;``ok`` 为 False 时执行器**一次都不会被调用**。

    使用示例:
        ``checked = validate("date_diff", {"start": "today", "end": "2027-05-20"},
        user_text=turn.user_text, scenario="chat")``

    备注信息:
        意图校验通过后,登记了 ``normalize`` 的工具还会把参数归一(例如把缺年份
        月日解析成完整日期);归一抛 ``ToolError`` 时按该错误类别拒绝,同样不执行。
    """
    if spec is None:
        spec = get_tool(str(name or ""))
    if spec is None:
        return GatewayResult(False, ERR_UNKNOWN_TOOL)
    if not scenario or scenario not in spec.scenarios:
        return GatewayResult(False, ERR_SCENARIO_DENIED)
    if not isinstance(arguments, dict):
        return GatewayResult(False, ERR_INVALID_ARGUMENTS)
    if spec.executor_type == "mcp":
        # 远程 MCP 工具只做基础校验：工具存在（上面已判）、必填字段齐全、敏感字段拦截；
        # 参数类型 / 枚举 / 格式等对错由 MCP 服务器判定并返回。
        if _has_forbidden_field(arguments):
            return GatewayResult(False, ERR_FORBIDDEN_FIELD)
        if _missing_required(spec.input_schema, arguments, spec.input_schema):
            return GatewayResult(False, ERR_MISSING_FIELD)
        return GatewayResult(True, "", spec, dict(arguments))
    if _has_forbidden_field(arguments):
        return GatewayResult(False, ERR_FORBIDDEN_FIELD)
    error = _check_object(spec.input_schema, arguments)
    if error:
        return GatewayResult(False, error)
    if spec.intent is not None:
        error = str(spec.intent(str(user_text or ""), arguments) or "")
        if error:
            return GatewayResult(False, error)
    normalize = getattr(spec, "normalize", None)
    if normalize is not None:
        try:
            normalized = normalize(dict(arguments), str(user_text or ""))
        except ToolError as exc:
            return GatewayResult(False, str(exc.category or ERR_INVALID_VALUE))
        if not isinstance(normalized, dict):
            return GatewayResult(False, ERR_INVALID_ARGUMENTS)
        arguments = normalized
    return GatewayResult(True, "", spec, dict(arguments))


def _looks_nested(value) -> bool:
    """判断参数里有没有夹带「调用里再套一个调用」的结构(拒绝嵌套调用)。

    参数说明:
        value: 已经解析成 Python 对象的工具参数。

    返回参数:
        True 表示看着像嵌套调用。

    使用示例:
        ``if _looks_nested(args): return (), PROTOCOL_NESTED``
    """
    if isinstance(value, dict):
        for key, item in value.items():
            lowered = str(key).lower()
            if lowered in ("tool_calls", "tool_call", "function_call"):
                return True
            if (isinstance(item, dict) and "name" in item
                    and ("arguments" in item or "args" in item)):
                return True
            if _looks_nested(item):
                return True
    elif isinstance(value, list):
        return any(_looks_nested(item) for item in value)
    return False


def parse_tool_calls(raw_calls) -> tuple[tuple, str]:
    """把 ``AIMessage.tool_calls`` 分成「一个合法调用」或「协议错误」。

    参数说明:
        raw_calls: LangChain ``AIMessage.tool_calls``(list[dict],可能为空)。

    返回参数:
        ``(ToolCall 元组, protocol_error 短码)``;有协议错误时元组为空。

    使用示例:
        ``calls, error = parse_tool_calls(response.tool_calls)``

    备注信息:
        每次响应只接受一个调用:并行 / 多个一律 ``parallel_tool_calls``;缺 id / 缺 name /
        参数不是 JSON 对象都是协议错误。``arguments`` 必须是严格 JSON,不用宽松解析。
    """
    if raw_calls in (None, []):
        return (), ""
    if not isinstance(raw_calls, list):
        return (), PROTOCOL_INVALID
    if len(raw_calls) > 1:
        return (), PROTOCOL_PARALLEL
    call = raw_calls[0]
    if not isinstance(call, dict):
        return (), PROTOCOL_INVALID
    call_type = str(call.get("type") or "tool_call")
    if call_type not in ("tool_call", "function"):
        return (), PROTOCOL_INVALID
    call_id = str(call.get("id") or "").strip()
    if not call_id:
        return (), PROTOCOL_MISSING_ID
    name = str(call.get("name") or "").strip()
    if not name:
        return (), PROTOCOL_MISSING_NAME
    raw_arguments = call.get("args", call.get("arguments"))
    if isinstance(raw_arguments, dict):
        arguments = raw_arguments
    elif isinstance(raw_arguments, str) and raw_arguments.strip():
        try:
            arguments = json.loads(raw_arguments)
        except ValueError:
            return (), PROTOCOL_ARGUMENTS
    elif raw_arguments in (None, ""):
        arguments = {}
    else:
        return (), PROTOCOL_ARGUMENTS
    if not isinstance(arguments, dict):
        return (), PROTOCOL_ARGUMENTS
    if _looks_nested(arguments):
        return (), PROTOCOL_NESTED
    return (ToolCall(call_id=call_id, name=name, arguments=arguments),), ""
