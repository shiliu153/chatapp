"""工具登记表:ToolSpec、登记 / 查找、模型可见定义与 token 估算。

设计要点:
    - 登记表在进程内(模块导入时登记内置工具,测试用 ``patch.dict`` 注入替身);
    - ``visible_tools(scenario)`` 返回 LangChain ``StructuredTool`` 列表,供 ``bind_tools`` 使用;
    - ``model_definitions`` 只给 ``name`` / ``description`` / 参数 Schema(执行器与内部字段不外泄)。
"""

from dataclasses import dataclass, field
from datetime import date

#: 普通轮次聊天场景(主动消息 / 记忆抽取 / 摘要 / 输出纠偏都不给工具)
SCENARIO_CHAT = "chat"
#: 复合任务的独立日期子任务场景(只暴露给隔离的日期子任务,不能拿 chat 绕过)
SCENARIO_DATE_SUBTASK = "date_subtask"
#: 工具策略版本:写进 ``BotToolRun.policy_version``,策略一改就跟着升
POLICY_VERSION = "p3.1"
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
    """一个工具的登记项(名称、版本、说明、Schema、场景、范围、授权、超时、限额、执行器)。

    Attributes:
        name: 模型看到的工具名(也是网关查找键)。
        version: 工具版本;定义一改必须升版本(写进 ``BotToolRun``)。
        description: 给模型看的说明(受控文本,由仓库审核)。
        input_schema: 输入 JSON Schema(网关独立校验;``additionalProperties: false``)。
        output_schema: 输出 JSON Schema(执行后复查)。
        scenarios: 允许的场景(``chat`` / ``date_subtask``)。
        data_scope: 数据范围说明(纯函数不读任何外部数据)。
        timeout_seconds: 单次执行超时(秒)。
        max_result_tokens: 结果 token 上限(与全局 ``BOT_TOOL_RESULT_MAX_TOKENS`` 取小)。
        executor: ``executor(arguments: dict) -> dict`` 的纯函数。
        intent: ``intent(user_text: str, arguments: dict) -> str``;返回空串表示意图校验通过。
        clause_check: ``clause_check(clause: str, arguments: dict) -> str``;复合日期子任务
            额外校验(参数还必须匹配已验证的日期子句,有歧义就拒绝)。
        normalize: ``normalize(arguments: dict, text: str) -> dict``;网关在意图 / 子句校验
            通过后调用,把参数归一成执行器能直接用的形式(如缺年份月日解析成完整日期);
            抛 ``ToolError`` 时按该错误类别拒绝,不执行。
        extract: ``extract(user_text: str) -> dict | None``;从用户原话提取唯一合法参数,
            供授权卡片与意图校验共用同一份解析口径;没有或不唯一时返回 ``None``。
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
    clause_check: object = None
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


_TOOLS: dict[str, ToolSpec] = {}
#: 登记表本体(测试用 ``patch.dict(TOOLS, ...)`` 注入替身)
TOOLS = _TOOLS


def register(spec: ToolSpec) -> ToolSpec:
    """登记一个工具(同名覆盖:测试可临时替换执行器)。

    参数说明:
        spec: 工具登记项。

    返回参数:
        同一个 ``ToolSpec``(便于链式引用)。

    使用示例:
        ``register(ToolSpec(name="date_diff", ...))``
    """
    _TOOLS[str(spec.name)] = spec
    return spec


def all_tools() -> list[ToolSpec]:
    """按名称排序列出全部已登记工具。

    返回参数:
        ``ToolSpec`` 列表。

    使用示例:
        ``for spec in all_tools(): ...``
    """
    return sorted(_TOOLS.values(), key=lambda item: item.name)


def get_tool(name: str) -> ToolSpec | None:
    """按名称查已登记工具。

    参数说明:
        name: 工具名。

    返回参数:
        登记项;未登记返回 ``None``。

    使用示例:
        ``spec = get_tool("date_diff")``
    """
    return _TOOLS.get(str(name or "").strip())


def visible_specs(scenario: str, *, executor_type: str = "local") -> list[ToolSpec]:
    """取某个场景下允许暴露给模型的工具登记项。

    参数说明:
        scenario: 场景短码(``chat`` / ``date_subtask``;空串表示不给)。
        executor_type: 执行器类型(``local`` 或 ``mcp``)。

    返回参数:
        ``ToolSpec`` 列表(可能为空)。

    使用示例:
        ``specs = visible_specs(SCENARIO_CHAT)``
    """
    if not scenario:
        return []
    # MCP 另由授权层逐轮添加，单凭场景不能获得远程工具。
    return [spec for spec in all_tools()
            if spec.executor_type == executor_type and scenario in spec.scenarios]


def scenario_for(retrieval, knowledge_module=None, *, compound_phase: str = "") -> str:
    """由检索结论或图的子任务阶段决定本轮工具场景(场景解析唯一入口)。

    参数说明:
        retrieval: 知识检索结果;没有检索时为 ``None``。
        knowledge_module: 知识模块(提供 ``KIND_CHAT``);为空表示非普通检索路径。
        compound_phase: 复合任务阶段(``date`` 表示独立日期子任务)。

    返回参数:
        场景短码;空串表示本轮不向模型提供工具。

    使用示例:
        ``scenario = scenario_for(state.get("retrieval"), knowledge_module)``
    """
    if str(compound_phase or "") == "date":
        return SCENARIO_DATE_SUBTASK
    if knowledge_module is None:
        return ""
    kind = getattr(retrieval, "kind", "") if retrieval is not None else ""
    if not kind or kind == knowledge_module.KIND_CHAT:
        return SCENARIO_CHAT
    return ""


def visible_tools(scenario: str) -> list:
    """取某个场景下允许暴露给模型的 LangChain ``StructuredTool`` 列表。

    参数说明:
        scenario: 场景短码(``chat`` / ``date_subtask``;空串表示不给)。

    返回参数:
        ``StructuredTool`` 列表(可能为空);给 ``model.bind_tools(...)`` 用。

    使用示例:
        ``tools_list = visible_tools(SCENARIO_CHAT)``
    """
    return [spec.tool for spec in visible_specs(scenario) if spec.tool is not None]


def model_definitions(tools_list) -> list[dict]:
    """把 ``StructuredTool`` 列表转成 OpenAI 兼容的 ``tools`` 数组(只给名称、说明、参数定义)。

    参数说明:
        tools_list: ``visible_tools`` 的结果。

    返回参数:
        工具定义列表;空列表返回空列表。

    使用示例:
        ``defs = model_definitions(visible_tools(SCENARIO_CHAT))``

    备注信息:
        只保留 ``name`` / ``description`` / ``parameters``:执行器、数据范围、超时都不进定义。
    """
    definitions: list[dict] = []
    for tool in tools_list or []:
        definitions.append({
            "type": "function",
            "function": {
                "name": str(getattr(tool, "name", "") or ""),
                "description": str(getattr(tool, "description", "") or ""),
                "parameters": dict(getattr(tool, "args", None) or {}),
            },
        })
    return definitions


def definition_tokens(definitions) -> int:
    """估算工具定义的 token 数(计入本轮用量与预算)。

    参数说明:
        definitions: ``model_definitions`` 的结果(或 ``StructuredTool`` 列表)。

    返回参数:
        估算 token 数;空列表为 0。

    使用示例:
        ``stats["tool_definition_tokens"] = definition_tokens(defs)``
    """
    if not definitions:
        return 0
    import json

    from ..prompts import estimate_tokens

    items = list(definitions)
    if items and not isinstance(items[0], dict):
        items = model_definitions(items)
    payload = json.dumps(items, ensure_ascii=False, sort_keys=True)
    return estimate_tokens(payload)


def result_text(value: dict) -> str:
    """把工具输出序列化成回填给模型的结果文本(确定性排序)。

    参数说明:
        value: 执行器的输出字典。

    返回参数:
        JSON 文本。

    使用示例:
        ``content = result_text({"days": 19})``
    """
    import json

    return json.dumps(value, ensure_ascii=False, sort_keys=True)
