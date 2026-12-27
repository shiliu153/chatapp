"""LangChain ``StructuredTool`` 工具包:登记表、网关校验、date_diff 与执行记录。

设计要点:
    1. **先登记后暴露**:每个工具都有名称、版本、说明、输入 / 输出 Schema、允许场景、
       数据范围、执行器类型、超时、大小限制与执行器(``ToolSpec``),并用 LangChain
       ``StructuredTool`` 暴露给模型(``visible_tools(scenario)`` 返回 ``StructuredTool`` 列表);
    2. **模型只看到 name / description / 参数 Schema**:执行器、数据范围、超时等内部字段不进定义;
    3. **网关独立校验**:类型、枚举、范围、未知字段、禁用字段与用户原始意图都在 ``validate`` 里判,
       不信任模型说过的任何一句;校验不过的执行次数为 0;
    4. **执行前原子认领**:``claim_step`` 靠 ``(turn, step)`` 联合唯一建行;撞约束就是重复投递,
       不再执行;``BotToolRun`` 只存状态、耗时、错误类别与用量,**不存参数与结果**;
    5. **日志只留追踪 ID、版本、耗时、原因码**:不记录提示全文、私人记忆、调用参数、密钥与响应体。
"""

from . import date_diff as date_diff  # noqa: F401  导入即登记内置工具
from . import holiday as holiday  # noqa: F401  仅登记本地契约，实际可见性按授权筛选
from .date_diff import DATE_DIFF, DateDiffArgs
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
                       SCENARIO_DATE_SUBTASK,
                       TOOLS, ToolError, ToolSpec, all_tools, definition_tokens, get_tool,
                       model_definitions, register, result_text, scenario_for, visible_specs,
                       visible_tools)
from .runner import (ExecutionResult, claim_step, execute, finish_step, looks_like_tool_call_text,
                     prune)

__all__ = [
    "DATE_DIFF", "DateDiffArgs", "GatewayResult", "ToolCall", "parse_tool_calls", "validate",
    "ExecutionResult", "claim_step", "execute", "finish_step", "looks_like_tool_call_text",
    "prune", "ToolError", "ToolSpec", "TOOLS", "all_tools", "definition_tokens", "get_tool",
    "model_definitions", "register", "result_text", "scenario_for", "visible_specs",
    "visible_tools",
    "SCENARIO_CHAT", "SCENARIO_DATE_SUBTASK", "POLICY_VERSION", "FALLBACK_NOT_COMPUTED", "FALLBACK_AMBIGUOUS",
    "FORBIDDEN_FIELDS", "ERR_UNKNOWN_TOOL", "ERR_SCENARIO_DENIED", "ERR_INVALID_ARGUMENTS",
    "ERR_FORBIDDEN_FIELD", "ERR_UNKNOWN_FIELD", "ERR_MISSING_FIELD", "ERR_INVALID_TYPE",
    "ERR_INVALID_FORMAT", "ERR_INVALID_VALUE", "ERR_INTENT_MISMATCH", "ERR_AMBIGUOUS_DATE",
    "ERR_EXECUTION_FAILED", "ERR_INVALID_OUTPUT", "ERR_TIMEOUT", "ERR_RESULT_TOO_LARGE",
    "ERR_PROTOCOL", "ERR_TOOLS_UNAVAILABLE", "PROTOCOL_PARALLEL", "PROTOCOL_NESTED",
    "PROTOCOL_ARGUMENTS", "PROTOCOL_INVALID", "PROTOCOL_MISSING_ID", "PROTOCOL_MISSING_NAME",
]
