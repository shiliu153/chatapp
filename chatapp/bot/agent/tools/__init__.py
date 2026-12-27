"""LangChain ``StructuredTool`` 工具包:注册表、网关校验、本地处理器与执行记录。

设计要点:
    1. **数据库定义 + 代码处理器**:工具定义来自 ``BotTool``（``ToolRegistry`` 快照），
       本地工具按 ``handler_key`` 解析代码内 ``LocalHandler``；
    2. **模型只看到 name / description / 参数 Schema**:执行器、数据范围、超时等内部字段不进定义;
    3. **网关独立校验**:类型、枚举、范围、未知字段、禁用字段与用户原始意图都在 ``validate`` 里判;
    4. **执行前原子认领**:``claim_step`` 靠 ``(turn, step)`` 联合唯一建行;
    5. **日志只留追踪 ID、版本、耗时、原因码**:不记录提示全文、私人记忆、调用参数、密钥与响应体。
"""

from . import handlers as handlers
from .gateway import (PROTOCOL_ARGUMENTS, PROTOCOL_INVALID, PROTOCOL_MISSING_ID,
                      PROTOCOL_MISSING_NAME, PROTOCOL_NESTED, PROTOCOL_PARALLEL,
                      GatewayResult, ToolCall, parse_tool_calls, validate)
from .registry import (ERR_AMBIGUOUS_DATE, ERR_EXECUTION_FAILED, ERR_FORBIDDEN_FIELD,
                       ERR_INTENT_MISMATCH, ERR_INVALID_ARGUMENTS, ERR_INVALID_FORMAT,
                       ERR_INVALID_OUTPUT, ERR_INVALID_TYPE, ERR_INVALID_VALUE,
                       ERR_MISSING_FIELD, ERR_PROTOCOL, ERR_RESULT_TOO_LARGE,
                       ERR_SCENARIO_DENIED, ERR_TIMEOUT, ERR_TOOLS_UNAVAILABLE,
                       ERR_UNKNOWN_FIELD, ERR_UNKNOWN_TOOL, FALLBACK_AMBIGUOUS,
                       FALLBACK_NOT_COMPUTED, FORBIDDEN_FIELDS, POLICY_VERSION, SCENARIO_CHAT,
                       SCENARIO_EVIDENCE, ToolError, ToolRegistry, ToolSpec, all_tools,
                       definition_tokens, get_tool, model_definitions, result_text, scenario_for,
                       validate_schema, visible_specs, visible_tools)
from .runner import (ExecutionResult, claim_step, execute, finish_step, looks_like_tool_call_text,
                     prune)

__all__ = [
    "GatewayResult", "ToolCall", "parse_tool_calls", "validate",
    "ExecutionResult", "claim_step", "execute", "finish_step", "looks_like_tool_call_text",
    "prune", "ToolError", "ToolRegistry", "ToolSpec", "all_tools", "definition_tokens",
    "get_tool", "model_definitions", "result_text", "scenario_for", "validate_schema",
    "visible_specs", "visible_tools", "handlers",
    "SCENARIO_CHAT", "SCENARIO_EVIDENCE", "POLICY_VERSION", "FALLBACK_NOT_COMPUTED",
    "FALLBACK_AMBIGUOUS", "FORBIDDEN_FIELDS", "ERR_UNKNOWN_TOOL", "ERR_SCENARIO_DENIED",
    "ERR_INVALID_ARGUMENTS", "ERR_FORBIDDEN_FIELD", "ERR_UNKNOWN_FIELD", "ERR_MISSING_FIELD",
    "ERR_INVALID_TYPE", "ERR_INVALID_FORMAT", "ERR_INVALID_VALUE", "ERR_INTENT_MISMATCH",
    "ERR_AMBIGUOUS_DATE", "ERR_EXECUTION_FAILED", "ERR_INVALID_OUTPUT", "ERR_TIMEOUT",
    "ERR_RESULT_TOO_LARGE", "ERR_PROTOCOL", "ERR_TOOLS_UNAVAILABLE", "PROTOCOL_PARALLEL",
    "PROTOCOL_NESTED", "PROTOCOL_ARGUMENTS", "PROTOCOL_INVALID", "PROTOCOL_MISSING_ID",
    "PROTOCOL_MISSING_NAME",
]
