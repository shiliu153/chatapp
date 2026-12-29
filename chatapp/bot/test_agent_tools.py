"""工具迁移到 LangChain ``StructuredTool`` 的测试:date_diff、网关、协议解析与图内工具回路。"""

import dataclasses
import time
from contextlib import contextmanager
from datetime import date, datetime
from datetime import timezone as dt_timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from langchain_core.messages import AIMessage, ToolMessage

from accounts.models import User

from . import knowledge
from .agent import tools as agent_tools
from .agent.graph import build_graph, run_turn
from .agent.state import TurnBudget
from .agent.tools import handlers
from .agent.tools.handlers import date_diff as date_diff_module
from .agent.tools.registry import ToolRegistry
from .models import (BotBinding, BotInstance, BotModelConfig, BotPersona, BotSession,
                     BotTool, BotToolRun, BotTurn)

SECRET = "unit-test-secret-key-0123456789abcdef"
DATE_QUESTION = "2027年5月1日到5月20日相差几天"


def _persona():
    """取或造一个最小可用的原型。"""
    persona, _ = BotPersona.objects.get_or_create(
        slug="xiaoman", version=1,
        defaults={"gender": BotPersona.Gender.FEMALE, "age": 25,
                  "occupations": ["插画师"], "avatar_pool": ["xiaoman-1.webp"],
                  "tagline": "一个愿意听你说话的树洞"},
    )
    return persona


def _binding(user, tag="a"):
    """给某个用户建一条绑定(默认打开增强灰度)。"""
    instance = BotInstance.objects.create(
        user=User.objects.create_user(phone=f"bot-t6-{user.pk:04d}-{tag}"),
        persona=_persona(), display_name=f"林夏-{user.pk}-{tag}", city="绍兴",
        occupation="插画师",
    )
    return BotBinding.objects.create(user=user, instance=instance, agent_enabled=True)


def _config(tools_verified=True):
    """建一条模型配置(测试里模型被注入,配置只提供 tools_verified 等开关)。"""
    return BotModelConfig.objects.create(
        chat_base_url="https://api.example.com/v1", chat_model="fake-model",
        is_default=True, tools_verified=tools_verified)


def _fake_knowledge_module():
    """构造一个返回普通陪聊检索结果的假知识模块。"""
    retrieval = knowledge.Retrieval(kind=knowledge.KIND_CHAT, reason="not_product")
    return SimpleNamespace(
        KIND_CHAT=knowledge.KIND_CHAT,
        KIND_NO_EVIDENCE=knowledge.KIND_NO_EVIDENCE,
        KIND_EVIDENCE=knowledge.KIND_EVIDENCE,
        Retrieval=knowledge.Retrieval,
        retrieve=lambda text: retrieval,
        fallback_reply=knowledge.fallback_reply,
        current_version_key=lambda: "",
    )


def _tool_call(name="date_diff", arguments=None, call_id="call_1"):
    """构造一条 LangChain ``AIMessage.tool_calls`` 形状的调用。"""
    return {"name": name,
            "args": arguments if arguments is not None else {
                "start": "2027-05-01", "end": "2027-05-20"},
            "id": call_id, "type": "tool_call"}


def _counted(result=None, error=None, delay=0.0):
    """返回一个记录调用次数的假执行器与它的调用记录列表(输出带解析后的 start / end)。"""
    calls = []

    def executor(arguments):
        """记录参数并按配置返回 / 抛错 / 延迟。"""
        calls.append(dict(arguments))
        if delay:
            time.sleep(delay)
        if error is not None:
            raise error
        value = {"days": 19, "start": "2027-05-01", "end": "2027-05-20"}
        value.update(result or {})
        return value

    return executor, calls


@contextmanager
def _replace_spec(name="date_diff", executor=None, **changes):
    """在测试内替换工具执行器或更新数据库字段，退出时恢复处理器并清缓存。"""
    row = BotTool.objects.get(name=name)
    model_fields = {key: value for key, value in changes.items() if hasattr(row, key)}
    if model_fields:
        ToolRegistry.update(row.pk, None, **model_fields)
    handler = handlers.get(row.handler_key) if row.executor_type == "local" else None
    old_handler = handler
    if executor is not None and handler is not None:
        handlers._HANDLERS[handler.key] = dataclasses.replace(handler, executor=executor)
    ToolRegistry.reset_cache()
    try:
        yield
    finally:
        if executor is not None and old_handler is not None:
            handlers._HANDLERS[old_handler.key] = old_handler
        ToolRegistry.reset_cache()


class FakeToolChatModel:
    """支持 ``bind_tools`` 的假 LangChain 模型:按脚本返回文本或工具调用。"""

    def __init__(self, *responses, on_call=None):
        """构造假模型。

        参数说明:
            responses: 依次返回的文本或 ``AIMessage``;用完后重复最后一条。
            on_call: 每次调用前的回调 ``on_call(index, model)``。
        """
        self.responses = list(responses) or ['{"bubbles": ["嗯"], "mood": 4}']
        self.on_call = on_call
        self.calls = 0
        self.messages = []
        self.bound_tools = []

    def bind_tools(self, tools_list, *, parallel_tool_calls=False):
        """记录模型看到的工具(返回自己,便于链式调用)。

        参数说明:
            parallel_tool_calls: 是否允许同时提出多个调用。
            tools_list: 绑定给模型的 ``StructuredTool`` 列表。

        返回参数:
            同一个模型对象。
        """
        self.bound_tools.append([str(getattr(item, "name", "")) for item in tools_list])
        return self

    def invoke(self, messages):
        """返回一条 ``AIMessage``,并记录收到的消息。

        参数说明:
            messages: 本次调用收到的 LangChain 消息数组。

        返回参数:
            ``AIMessage``。
        """
        index = self.calls
        self.calls += 1
        self.messages.append(list(messages))
        if self.on_call is not None:
            self.on_call(index, self)
        item = self.responses[min(index, len(self.responses) - 1)]
        if isinstance(item, str):
            return AIMessage(content=item,
                             usage_metadata={"input_tokens": 10, "output_tokens": 5,
                                             "total_tokens": 15})
        return item


def _ai_tool_message(tool_calls):
    """构造一条带 ``tool_calls`` 的 ``AIMessage``。"""
    return AIMessage(content="", tool_calls=list(tool_calls),
                     usage_metadata={"input_tokens": 10, "output_tokens": 5,
                                     "total_tokens": 15})


class DateDiffTests(TestCase):
    """date_diff 纯函数:日期边界、跨年、闰年与按明确时区解析的「今天」。"""

    def test_leap_year_and_cross_year_boundaries(self):
        """闰年 2 月 29 日合法;跨年 12-31 到 01-01 差 1 天;非法日期被执行器拒绝。"""
        self.assertEqual(date_diff_module._date_diff_tool("2028-02-28", "2028-03-01"),
                         {"days": 2, "start": "2028-02-28", "end": "2028-03-01"})
        self.assertEqual(date_diff_module._date_diff_tool("2028-02-29", "2028-03-01"),
                         {"days": 1, "start": "2028-02-29", "end": "2028-03-01"})
        self.assertEqual(date_diff_module._date_diff_tool("2026-12-31", "2027-01-01"),
                         {"days": 1, "start": "2026-12-31", "end": "2027-01-01"})
        spec = agent_tools.get_tool("date_diff")
        bad = agent_tools.execute(spec, {"start": "2027-02-29", "end": "2027-03-01"})
        self.assertFalse(bad.ok)
        self.assertEqual(bad.error_category, agent_tools.ERR_INVALID_FORMAT)

    def test_today_is_resolved_by_explicit_timezone(self):
        """「今天」按 ``BOT_TOOL_TODAY_TIMEZONE`` 解析:同一 UTC 时刻在上海已是第二天。"""
        fixed = datetime(2026, 12, 21, 17, 30, tzinfo=dt_timezone.utc)
        with patch.object(date_diff_module, "_utcnow", return_value=fixed):
            self.assertEqual(date_diff_module.today("Asia/Shanghai"), date(2026, 12, 22))
            self.assertEqual(date_diff_module.today("UTC"), date(2026, 12, 21))
            expected = (date(2027, 5, 20) - date(2026, 12, 22)).days
            self.assertEqual(date_diff_module._date_diff_tool("today", "2027-05-20"),
                             {"days": expected, "start": "2026-12-22",
                              "end": "2027-05-20"})

    def test_detect_date_diff_parses_only_clear_two_date_questions(self):
        """服务端日期守卫:今天/显式日期/缺年份月日算对;歧义与普通聊天不接管。"""
        fixed = datetime(2026, 12, 29, 6, 0, tzinfo=dt_timezone.utc)
        with patch.object(date_diff_module, "_utcnow", return_value=fixed):
            today_task = date_diff_module.detect_date_diff(
                "帮我算一下从今天到 2027 年 5 月 20 日有多少天？")
            self.assertEqual(today_task["kind"], "result")
            self.assertEqual(today_task["result"]["days"], 142)
            self.assertEqual(today_task["result"]["start"], "2026-12-29")
            self.assertEqual(today_task["result"]["end"], "2027-05-20")

            explicit = date_diff_module.detect_date_diff("2026-12-29 到 2027-01-01 相差几天")
            self.assertEqual(explicit["result"]["days"], 3)
            missing_year = date_diff_module.detect_date_diff("2027年5月1日到5月20日相差几天？")
            self.assertEqual(missing_year["result"]["days"], 19)
            self.assertEqual(missing_year["result"]["end"], "2027-05-20")
            tomorrow = date_diff_module.detect_date_diff("明天到 2027 年 1 月 1 日还有几天？")
            self.assertEqual(tomorrow["result"]["days"], 2)
            ambiguous = date_diff_module.detect_date_diff("今年5月1日到5月20日相差几天？")
            self.assertEqual(ambiguous["kind"], "unparseable")
            invalid = date_diff_module.detect_date_diff("2027年2月30日到2027年3月1日相差几天？")
            self.assertEqual(invalid["kind"], "unparseable")
            self.assertEqual(date_diff_module.detect_date_diff("今天好累啊")["kind"], "none")
            self.assertEqual(date_diff_module.detect_date_diff(
                "2027年5月1日到2027年5月20日、2027年6月1日到6月8日各相差几天")["kind"],
                "none")

    def test_no_expression_is_accepted(self):
        """不接受表达式:``today+1`` / 缺零填充 / 斜杠格式都被网关判非法格式。"""
        for bad in ("today+1", "2027-5-1", "2027/05/01", "下个月"):
            checked = agent_tools.validate("date_diff", {"start": bad, "end": "2027-05-20"},
                                           user_text="2027年5月1日到5月20日相差几天",
                                           scenario=agent_tools.SCENARIO_CHAT)
            self.assertFalse(checked.ok, bad)
            self.assertEqual(checked.error_category, agent_tools.ERR_INVALID_FORMAT, bad)

    def test_output_shape(self):
        """成功输出含 ``days`` 与实际解析的 ``start`` / ``end``,并把 N 算对。"""
        result = agent_tools.execute(agent_tools.get_tool("date_diff"),
                                     {"start": "2027-05-01", "end": "2027-05-20"})
        self.assertTrue(result.ok)
        self.assertEqual(result.value, {"days": 19, "start": "2027-05-01",
                                        "end": "2027-05-20"})
        self.assertGreater(result.result_tokens, 0)

    def test_result_too_large_is_rejected(self):
        """结果超过 token 上限:不把大结果发给模型,返回 result_too_large。"""
        spec = dataclasses.replace(
            agent_tools.get_tool("date_diff"),
            output_schema={"type": "object",
                           "properties": {"days": {"type": "integer"},
                                          "note": {"type": "string"}},
                           "required": ["days"], "additionalProperties": False},
            executor=lambda args: {"days": 1, "note": "x" * 5000},
        )
        with self.settings(BOT_TOOL_RESULT_MAX_TOKENS=10):
            result = agent_tools.execute(spec, {"start": "today", "end": "today"})
        self.assertFalse(result.ok)
        self.assertEqual(result.error_category, agent_tools.ERR_RESULT_TOO_LARGE)


class GatewayTests(TestCase):
    """网关独立校验:未知字段、禁用字段、类型、场景与用户原始意图。"""

    def _validate(self, arguments, user_text=DATE_QUESTION,
                  scenario=agent_tools.SCENARIO_CHAT, name="date_diff"):
        """用默认原话与场景走一次网关校验。"""
        return agent_tools.validate(name, arguments, user_text=user_text, scenario=scenario)

    def test_valid_call_passes(self):
        """合法日期 + 原话有年份:通过校验。"""
        checked = self._validate({"start": "2027-05-01", "end": "2027-05-20"})
        self.assertTrue(checked.ok)
        self.assertEqual(checked.spec.name, "date_diff")

    def test_missing_field_is_rejected(self):
        """缺 ``end`` 字段:missing_field,不执行。"""
        self.assertEqual(self._validate({"start": "2027-05-01"}).error_category,
                         agent_tools.ERR_MISSING_FIELD)

    def test_unknown_field_is_rejected(self):
        """多给一个 Schema 里没有的字段:unknown_field。"""
        checked = self._validate({"start": "2027-05-01", "end": "2027-05-20",
                                  "timezone": "UTC"})
        self.assertEqual(checked.error_category, agent_tools.ERR_UNKNOWN_FIELD)

    def test_forbidden_fields_are_rejected(self):
        """账号 / 绑定 / 凭据 / 目的地址 / 手机号 / 邮箱类字段一律拒绝。"""
        for field in ("user_id", "binding_id", "token", "target_url", "phone", "email"):
            checked = self._validate({"start": "2027-05-01", "end": "2027-05-20",
                                      field: "x"})
            self.assertEqual(checked.error_category, agent_tools.ERR_FORBIDDEN_FIELD, field)

    def test_wrong_type_is_rejected(self):
        """类型不对(整数日期):invalid_type。"""
        checked = self._validate({"start": 20270501, "end": "2027-05-20"})
        self.assertEqual(checked.error_category, agent_tools.ERR_INVALID_TYPE)

    def test_unknown_tool_and_scenario_are_rejected(self):
        """未登记工具 / 非允许场景都拒绝。"""
        self.assertEqual(self._validate({"start": "today", "end": "today"},
                                        name="shell").error_category,
                         agent_tools.ERR_UNKNOWN_TOOL)
        checked = self._validate({"start": "2027-05-01", "end": "2027-05-20"},
                                 scenario="proactive")
        self.assertEqual(checked.error_category, agent_tools.ERR_SCENARIO_DENIED)

    def test_chitchat_cannot_call_date_tool(self):
        """普通闲聊里模型硬要调日期工具:意图校验拒绝(intent_mismatch)。"""
        checked = self._validate({"start": "2027-05-01", "end": "2027-05-20"},
                                 user_text="今天好累啊,差点迟到")
        self.assertEqual(checked.error_category, agent_tools.ERR_INTENT_MISMATCH)

    def test_missing_year_month_day_is_resolved_after_today(self):
        """「今天到 5 月 20 日」传缺年份的 05-20:通过,按今天之后最近的该月日解析。"""
        fixed = datetime(2026, 12, 26, 4, 0, tzinfo=dt_timezone.utc)
        with patch.object(date_diff_module, "_utcnow", return_value=fixed):
            checked = self._validate({"start": "today", "end": "05-20"},
                                     user_text="今天到5月20日还差几天")
        self.assertTrue(checked.ok)
        self.assertEqual(checked.arguments, {"start": "today", "end": "2027-05-20"})

    def test_missing_year_month_day_inherits_year_from_user_text(self):
        """「2027年5月1日到5月20日」:缺年份的 05-20 沿用原话里的年份 2027。"""
        checked = self._validate({"start": "2027-05-01", "end": "05-20"})
        self.assertTrue(checked.ok)
        self.assertEqual(checked.arguments, {"start": "2027-05-01", "end": "2027-05-20"})

    def test_missing_year_today_counts_as_today_when_month_day_matches(self):
        """原话没年份、今天正是该月日:按今天算(天数可为 0)。"""
        fixed = datetime(2026, 5, 20, 4, 0, tzinfo=dt_timezone.utc)
        with patch.object(date_diff_module, "_utcnow", return_value=fixed):
            checked = self._validate({"start": "today", "end": "05-20"},
                                     user_text="今天到5月20日还差几天")
        self.assertEqual(checked.arguments, {"start": "today", "end": "2026-05-20"})

    def test_missing_year_with_relative_year_word_is_rejected(self):
        """原话有「去年 / 明年」等相对年份词而参数没给年份:保持拒绝。"""
        for word in ("去年", "今年", "明年", "前年", "后年"):
            checked = self._validate({"start": "today", "end": "05-20"},
                                     user_text=f"{word}5月20日到今天还差几天")
            self.assertEqual(checked.error_category, agent_tools.ERR_AMBIGUOUS_DATE, word)

    def test_missing_year_month_day_must_be_grounded_in_user_text(self):
        """原话只说 5 月 20 日、模型给 06-20:缺年份参数也要有月日依据。"""
        checked = self._validate({"start": "today", "end": "06-20"},
                                 user_text="今天到5月20日还差几天")
        self.assertEqual(checked.error_category, agent_tools.ERR_AMBIGUOUS_DATE)

    def test_invalid_month_day_is_invalid_value(self):
        """非法月日(02-30):invalid_value,不执行。"""
        checked = self._validate({"start": "today", "end": "02-30"},
                                 user_text="今天到2月30日还差几天")
        self.assertEqual(checked.error_category, agent_tools.ERR_INVALID_VALUE)

    def test_guessed_year_for_missing_year_question_is_rejected(self):
        """原话没年份、模型自己填 2023-05-20:仍然拒绝(防猜年份的闸门不放开)。"""
        checked = self._validate({"start": "today", "end": "2023-05-20"},
                                 user_text="今天到5月20日还差几天")
        self.assertEqual(checked.error_category, agent_tools.ERR_AMBIGUOUS_DATE)

    def test_shared_year_in_user_text_is_enough(self):
        """「2027年5月1日到5月20日」:后一个日期沿用原话里的年份,算有依据。"""
        checked = self._validate({"start": "2027-05-01", "end": "2027-05-20"},
                                 user_text="2027年5月1日到5月20日相差几天")
        self.assertTrue(checked.ok)

    def test_hallucinated_year_is_rejected(self):
        """用户只说 2027,模型却填 2028:找不到依据,拒绝。"""
        checked = self._validate({"start": "2028-05-01", "end": "2028-05-20"},
                                 user_text="2027年5月1日到5月20日相差几天")
        self.assertEqual(checked.error_category, agent_tools.ERR_AMBIGUOUS_DATE)


class RegistryTests(TestCase):
    """工具登记与模型可见定义:只给名称、说明、参数定义。"""

    def test_date_diff_spec_has_every_required_field(self):
        """登记项带版本、说明、输入输出 Schema、场景、范围、超时与限额。"""
        spec = agent_tools.get_tool("date_diff")
        self.assertEqual(spec.version, "2")
        self.assertEqual(set(spec.output_schema["required"]), {"days", "start", "end"})
        self.assertTrue(spec.description)
        self.assertEqual(spec.scenarios, (agent_tools.SCENARIO_CHAT,
                                          agent_tools.SCENARIO_EVIDENCE))
        self.assertTrue(spec.data_scope)
        self.assertGreater(spec.timeout_seconds, 0)
        self.assertGreater(spec.max_result_tokens, 0)
        self.assertIn("required", spec.input_schema)
        self.assertIs(spec.input_schema["additionalProperties"], False)

    def test_model_only_sees_name_description_and_parameters(self):
        """visible_tools 返回 StructuredTool;定义里只有 name / description / parameters。"""
        tools_list = agent_tools.visible_tools(agent_tools.SCENARIO_CHAT)
        self.assertEqual([tool.name for tool in tools_list], ["date_diff"])
        definitions = agent_tools.model_definitions(tools_list)
        self.assertEqual(len(definitions), 1)
        function = definitions[0]["function"]
        self.assertEqual(set(function), {"name", "description", "parameters"})
        blob = str(definitions)
        self.assertNotIn("executor", blob)
        self.assertNotIn("data_scope", blob)

    def test_disallowed_scenario_sees_nothing(self):
        """非允许场景(主动消息 / 空场景)看不到任何工具定义。"""
        self.assertEqual(agent_tools.visible_tools("proactive"), [])
        self.assertEqual(agent_tools.visible_tools(""), [])

    def test_scenario_resolution_has_single_entry(self):
        """检索结论只在一处映射成工具场景。"""
        module = _fake_knowledge_module()
        self.assertEqual(agent_tools.scenario_for(None, module), agent_tools.SCENARIO_CHAT)
        self.assertEqual(
            agent_tools.scenario_for(SimpleNamespace(kind=knowledge.KIND_CHAT), module),
            agent_tools.SCENARIO_CHAT)
        self.assertEqual(
            agent_tools.scenario_for(SimpleNamespace(kind=knowledge.KIND_EVIDENCE), module),
            agent_tools.SCENARIO_EVIDENCE)
        self.assertEqual(agent_tools.scenario_for(SimpleNamespace(kind="unknown"), module), "")
        self.assertEqual(agent_tools.visible_specs(agent_tools.SCENARIO_EVIDENCE, executor_type="mcp"), [])

    def test_structured_tool_uses_db_schema(self):
        """StructuredTool 的名称与 args_schema 来自数据库里的工具定义。"""
        spec = agent_tools.get_tool("date_diff")
        self.assertEqual(spec.tool.name, "date_diff")
        self.assertEqual(spec.tool.args_schema, spec.input_schema)
        schema = spec.tool.args_schema
        self.assertEqual(set(schema["properties"]), {"start", "end"})
        self.assertEqual(schema["additionalProperties"], False)


class ProtocolTests(TestCase):
    """原生 ``tool_calls`` 解析:单调用合法;并行 / 嵌套 / 非法 JSON 判协议错误。"""

    def test_plain_text_has_no_tool_calls(self):
        """没有 tool_calls:空元组、无协议错误。"""
        self.assertEqual(agent_tools.parse_tool_calls([]), ((), ""))
        self.assertEqual(agent_tools.parse_tool_calls(None), ((), ""))

    def test_single_native_tool_call_is_parsed(self):
        """一个合法原生 tool_call:严格解析 args 成字典。"""
        calls, error = agent_tools.parse_tool_calls([_tool_call()])
        self.assertEqual(error, "")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].call_id, "call_1")
        self.assertEqual(calls[0].name, "date_diff")
        self.assertEqual(calls[0].arguments, {"start": "2027-05-01", "end": "2027-05-20"})

    def test_parallel_tool_calls_are_protocol_error(self):
        """并行 / 多个调用:协议错误,不给出可执行的 tool_calls。"""
        calls, error = agent_tools.parse_tool_calls([_tool_call(), _tool_call(call_id="c2")])
        self.assertEqual(error, agent_tools.PROTOCOL_PARALLEL)
        self.assertEqual(calls, ())

    def test_invalid_arguments_json_is_protocol_error(self):
        """args 不是合法 JSON:协议错误(不用宽松解析)。"""
        bad = {"name": "date_diff", "args": "{start: 2027-05-01}", "id": "c1",
               "type": "tool_call"}
        calls, error = agent_tools.parse_tool_calls([bad])
        self.assertEqual(error, agent_tools.PROTOCOL_ARGUMENTS)
        self.assertEqual(calls, ())

    def test_nested_tool_call_is_protocol_error(self):
        """args 里再套一个调用形状:协议错误(拒绝嵌套)。"""
        nested = {"name": "date_diff", "args": {"tool_calls": [{"id": "c2"}]},
                  "id": "c1", "type": "tool_call"}
        calls, error = agent_tools.parse_tool_calls([nested])
        self.assertEqual(error, agent_tools.PROTOCOL_NESTED)
        self.assertEqual(calls, ())

    def test_missing_id_and_non_function_type_are_protocol_errors(self):
        """缺 id / 缺 name / 类型不是 function:协议错误。"""
        no_id = {"name": "date_diff", "args": {}, "type": "tool_call"}
        self.assertEqual(agent_tools.parse_tool_calls([no_id])[1],
                         agent_tools.PROTOCOL_MISSING_ID)
        no_name = {"args": {}, "id": "c1", "type": "tool_call"}
        self.assertEqual(agent_tools.parse_tool_calls([no_name])[1],
                         agent_tools.PROTOCOL_MISSING_NAME)
        wrong_type = {"name": "date_diff", "args": {}, "id": "c1", "type": "code"}
        self.assertEqual(agent_tools.parse_tool_calls([wrong_type])[1],
                         agent_tools.PROTOCOL_INVALID)


@override_settings(BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class ToolFlowTests(TestCase):
    """图内工具回路:逐步调用、网关校验、回填与最终答复。"""

    def setUp(self):
        """建绑定(灰度打开)、模型配置(已验证)与一条待生成轮次。"""
        cache.clear()
        self.user = User.objects.create_user(phone="13900006001")
        self.binding = _binding(self.user)
        self.config = _config(tools_verified=True)
        self.session = BotSession.objects.create(binding=self.binding, seq=1)
        self.turn = self._turn(DATE_QUESTION, 96001)

    def _turn(self, text, msg_id):
        """建一条待生成轮次。"""
        return BotTurn.objects.create(
            binding=self.binding, session=self.session, user_msg_id=msg_id,
            user_text=text, status=BotTurn.Status.PENDING,
            memory_revision=self.binding.memory_revision)

    def _run(self, model, *, turn=None, budget=None):
        """用假知识模块与给定预算跑一轮 ``run_turn``。"""
        module = _fake_knowledge_module()
        return run_turn(self.binding, turn or self.turn, config=self.config,
                        budget=budget or TurnBudget.for_binding(self.binding),
                        model=model, retriever=module.retrieve,
                        memory_fn=lambda b, q: SimpleNamespace(card=None, memories=[],
                                                               degraded=False),
                        knowledge_module=module)

    def test_model_can_stop_after_one_tool(self):
        """正常路径:一次调用 → 执行一次 → 结果按调用 ID 回填 → 模型收到结果后主动结束。"""
        executor, calls = _counted({"days": 19})
        model = FakeToolChatModel(_ai_tool_message([_tool_call(call_id="call_7")]),
                                  '{"bubbles": ["相差 19 天。"], "mood": 4}')
        with _replace_spec(executor=executor):
            result = self._run(model)
        self.assertEqual(result.status, "final")
        self.assertEqual(result.bubbles, ["相差 19 天。"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(model.calls, 2)
        self.assertEqual(len(model.bound_tools), 2)
        self.assertEqual(model.bound_tools[0], ["date_diff"])
        self.assertIn("【工具】", model.messages[0][0].content)
        tool_messages = [item for item in model.messages[1] if isinstance(item, ToolMessage)]
        self.assertEqual(len(tool_messages), 1)
        self.assertEqual(tool_messages[0].tool_call_id, "call_7")
        self.assertIn('"days": 19', tool_messages[0].content)
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.SUCCEEDED)
        self.assertEqual(row.tool_name, "date_diff")
        self.assertEqual(row.tool_version, "2")
        self.assertEqual(row.policy_version, agent_tools.POLICY_VERSION)
        self.assertGreaterEqual(row.latency_ms, 0)
        self.assertGreater(row.definition_tokens, 0)
        self.assertGreater(row.result_tokens, 0)
        self.assertEqual(result.tool_run["status"], "succeeded")
        self.assertGreater(result.stats["tool_definition_tokens"], 0)
        self.assertGreater(result.stats["tool_result_tokens"], 0)

    def test_three_steps_share_budget_and_keep_ordered_results(self):
        """用完三步后只请求终答，模型收到完整的调用和结果链。"""
        turn = self._turn("2027年5月1日分别到5月2日、5月3日和5月4日相差几天？", 96100)
        calls = [_ai_tool_message([_tool_call(call_id=f"c{day}", arguments={
            "start": "2027-05-01", "end": f"05-0{day}"})]) for day in (2, 3, 4)]
        model = FakeToolChatModel(*calls, '{"bubbles":["1天、2天、3天。"]}')
        result = self._run(model, turn=turn)
        self.assertEqual(result.bubbles, ["1天、2天、3天。"])
        self.assertEqual(model.calls, 4)
        self.assertEqual(model.bound_tools, [["date_diff"]] * 3)
        self.assertEqual([m.tool_call_id for m in model.messages[-1] if isinstance(m, ToolMessage)],
                         ["c2", "c3", "c4"])
        rows = list(BotToolRun.objects.filter(turn=turn).order_by("step"))
        self.assertEqual([row.step for row in rows], [1, 2, 3])
        self.assertEqual(result.stats["tool_result_tokens"], sum(row.result_tokens for row in rows))
        self.assertEqual(result.stats["tool_definition_tokens"], sum(row.definition_tokens for row in rows))
        self.assertEqual(result.prompt_tokens, 40)
        self.assertEqual(result.completion_tokens, 20)

    def test_duplicate_normalized_args_and_reused_ids_are_rejected(self):
        """换调用 ID 重复同一归一参数、复用旧 ID 提新请求都不执行第二步。"""
        for index, (call_id, end) in enumerate([("new", "05-20"), ("call_1", "05-21")]):
            turn = self._turn("2027年5月1日到5月20日和5月21日各相差几天？", 96101 + index)
            executor, calls = _counted()
            model = FakeToolChatModel(_ai_tool_message([_tool_call()]), _ai_tool_message([
                _tool_call(call_id=call_id, arguments={"start": "2027-05-01", "end": end})]))
            with _replace_spec(executor=executor):
                self._run(model, turn=turn)
            self.assertEqual(len(calls), 1)
            self.assertEqual(BotToolRun.objects.get(turn=turn, step=2).error_category, "duplicate")

    def test_later_execution_error_preserves_prior_result_without_retry(self):
        """第二步失败仅传固定失败标记，之前的结果仍可用于总结。"""
        turn = self._turn("2027年5月1日到5月20日和5月21日各相差几天？", 96103)
        first = agent_tools.get_tool("date_diff").executor

        def fail_second(args):
            if args["end"] == "2027-05-21":
                raise ValueError("internal context")
            return first(args)

        model = FakeToolChatModel(_ai_tool_message([_tool_call()]), _ai_tool_message([
            _tool_call(call_id="c2", arguments={"start": "2027-05-01", "end": "05-21"})]),
            '{"bubbles":["第一段19天，第二段没算出来。"]}')
        with _replace_spec(executor=fail_second):
            result = self._run(model, turn=turn)
        self.assertEqual(len(model.bound_tools), 2)
        self.assertEqual(model.messages[-1][-1].content, '{"unavailable": true}')
        self.assertIn('"days": 19', model.messages[-1][-3].content)
        self.assertIn("19天", result.bubbles[0])

    def test_last_request_cannot_force_an_extra_execution(self):
        """显式两次模型预算只允许一步，强行提出第二步也不会执行。"""
        turn = self._turn("2027年5月1日到5月20日和5月21日各相差几天？", 96104)
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]), _ai_tool_message([
            _tool_call(call_id="c2", arguments={"start": "2027-05-01", "end": "05-21"})]))
        budget = TurnBudget.for_binding(self.binding)
        budget.max_model_calls = 2
        executor, calls = _counted()
        with _replace_spec(executor=executor):
            self._run(model, turn=turn, budget=budget)
        self.assertEqual(len(calls), 1)
        self.assertEqual(model.bound_tools, [["date_diff"]])
        self.assertEqual(BotToolRun.objects.get(turn=turn, step=2).status, "rejected")

    def _run_with_evidence(self, model, text):
        """让检索和模型读取同一条原话，保留真实的引用校验和工具网关。"""
        turn = self._turn(text, 96002)
        chunk = knowledge.EvidenceChunk(
            short_id="1", chunk_id=1, article_id=1, slug="memory", title="记忆",
            version=1, seq=1, section_path="设置", content="清空记忆不删除聊天记录。",
            citation="依据《记忆》· 设置")
        evidence = knowledge.Retrieval(kind=knowledge.KIND_EVIDENCE, chunks=[chunk])
        with patch.object(knowledge, "retrieve", return_value=evidence) as retrieve, \
                patch.object(knowledge, "evidence_still_valid", return_value=True):
            result = run_turn(self.binding, turn, config=self.config, model=model,
                              memory_fn=lambda b, q: None)
        retrieve.assert_called_once_with(text)
        self.assertIn(text, model.messages[0][-1].content)
        self.assertIn("【引用纪律】", model.messages[0][0].content)
        self.assertEqual(model.bound_tools, [["date_diff"]] * model.calls)
        return result

    def test_model_can_use_local_tool_with_evidence(self):
        """工具结果回到同一段对话，由模型组织回复并提交有效引用。"""
        model = FakeToolChatModel(
            _ai_tool_message([_tool_call()]),
            '{"bubbles":["清空记忆不删除聊天记录。","这两个日期相差19天。"],"source_ids":["1"]}')
        result = self._run_with_evidence(model, f"清空记忆会删聊天记录吗？{DATE_QUESTION}？")
        self.assertIsInstance(model.messages[1][-1], ToolMessage)
        self.assertIn('"days": 19', model.messages[1][-1].content)
        self.assertIn("这两个日期相差19天。", "".join(result.bubbles))
        self.assertEqual(result.sources, ["依据《记忆》· 设置"])

    def test_model_can_answer_without_tool_with_evidence(self):
        """模型直接回复时不会执行工具，缺少引用仍按知识库规则拒答。"""
        model = FakeToolChatModel('{"bubbles":["未经引用的回答"]}')
        result = self._run_with_evidence(model, "清空记忆会删聊天记录吗？")
        self.assertEqual(model.calls, 2)
        self.assertFalse(BotToolRun.objects.exists())
        self.assertEqual(result.bubbles, [knowledge.fallback_reply("no_citation")])

    def test_invalid_arguments_rejected_with_zero_executions(self):
        """错误参数(多一个账号字段):网关拒绝,执行次数 0,气泡不带参数。"""
        executor, calls = _counted({"days": 19})
        model = FakeToolChatModel(_ai_tool_message([
            _tool_call(arguments={"start": "2027-05-01", "end": "2027-05-20", "user_id": 7})]))
        with _replace_spec(executor=executor):
            result = self._run(model)
        self.assertEqual(result.status, "final")
        self.assertEqual(result.bubbles, [agent_tools.FALLBACK_NOT_COMPUTED])
        self.assertEqual(len(calls), 0)
        self.assertEqual(model.calls, 1)
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.REJECTED)
        self.assertEqual(row.error_category, agent_tools.ERR_FORBIDDEN_FIELD)
        self.assertNotIn("2027-05-01", "\n".join(result.bubbles))
        self.assertNotIn("user_id", "\n".join(result.bubbles))

    def test_missing_field_rejected_with_zero_executions(self):
        """缺字段:同样拒绝且不执行。"""
        executor, calls = _counted({"days": 19})
        model = FakeToolChatModel(_ai_tool_message([
            _tool_call(arguments={"start": "2027-05-01"})]))
        with _replace_spec(executor=executor):
            result = self._run(model)
        self.assertEqual(result.bubbles, [agent_tools.FALLBACK_NOT_COMPUTED])
        self.assertEqual(len(calls), 0)
        self.assertEqual(BotToolRun.objects.get(turn=self.turn, step=1).error_category,
                         agent_tools.ERR_MISSING_FIELD)

    def test_missing_year_is_resolved_and_answered(self):
        """「今天到 5 月 20 日」缺年份:不追问,工具按今天解析执行一次并给出天数。"""
        turn = self._turn("今天到5月20日还差几天", 96002)
        fixed = datetime(2026, 12, 26, 4, 0, tzinfo=dt_timezone.utc)
        model = FakeToolChatModel(
            _ai_tool_message([_tool_call(arguments={"start": "today", "end": "05-20"})]),
            '{"bubbles": ["从 2026 年 12 月 26 日到 2027 年 5 月 20 日，相差 145 天。"], "mood": 4}')
        with patch.object(date_diff_module, "_utcnow", return_value=fixed):
            result = self._run(model, turn=turn)
        self.assertEqual(result.status, "final")
        self.assertEqual(
            result.bubbles, ["从 2026 年 12 月 26 日到 2027 年 5 月 20 日，相差 145 天。"])
        row = BotToolRun.objects.get(turn=turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.SUCCEEDED)
        self.assertEqual(row.tool_version, "2")
        tool_messages = [item for item in model.messages[1] if isinstance(item, ToolMessage)]
        self.assertEqual(len(tool_messages), 1)
        self.assertIn('"days": 145', tool_messages[0].content)
        self.assertIn('"end": "2027-05-20"', tool_messages[0].content)

    def test_missing_year_model_guess_is_rejected_without_executing(self):
        """模型自己猜一个原话里没有的年份:仍然拒绝(ambiguous_date),执行次数 0。"""
        turn = self._turn("今天到5月20日还差几天", 96006)
        executor, calls = _counted({"days": 19})
        model = FakeToolChatModel(_ai_tool_message([
            _tool_call(arguments={"start": "today", "end": "2023-05-20"})]))
        with _replace_spec(executor=executor):
            result = self._run(model, turn=turn)
        self.assertEqual(result.bubbles, [agent_tools.FALLBACK_AMBIGUOUS])
        self.assertEqual(len(calls), 0)
        row = BotToolRun.objects.get(turn=turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.REJECTED)
        self.assertEqual(row.error_category, agent_tools.ERR_AMBIGUOUS_DATE)

    def test_invalid_month_day_is_rejected_with_zero_executions(self):
        """非法月日(02-30):网关判 invalid_value,执行次数 0,只回固定兜底。"""
        turn = self._turn("今天到2月30日还差几天", 96007)
        executor, calls = _counted({"days": 19})
        model = FakeToolChatModel(_ai_tool_message([
            _tool_call(arguments={"start": "today", "end": "02-30"})]))
        with _replace_spec(executor=executor):
            result = self._run(model, turn=turn)
        self.assertEqual(len(calls), 0)
        self.assertEqual(result.bubbles, [agent_tools.FALLBACK_NOT_COMPUTED])
        row = BotToolRun.objects.get(turn=turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.REJECTED)
        self.assertEqual(row.error_category, agent_tools.ERR_INVALID_VALUE)

    def test_relative_year_word_with_missing_year_is_rejected_without_executing(self):
        """原话有「去年」等相对年份词、参数又没给年份:仍拒(ambiguous_date),执行次数 0。"""
        turn = self._turn("去年5月20日到今天还差几天", 96008)
        executor, calls = _counted({"days": 19})
        model = FakeToolChatModel(_ai_tool_message([
            _tool_call(arguments={"start": "05-20", "end": "today"})]))
        with _replace_spec(executor=executor):
            result = self._run(model, turn=turn)
        self.assertEqual(len(calls), 0)
        self.assertEqual(result.bubbles, [agent_tools.FALLBACK_AMBIGUOUS])
        row = BotToolRun.objects.get(turn=turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.REJECTED)
        self.assertEqual(row.error_category, agent_tools.ERR_AMBIGUOUS_DATE)

    def test_fake_tool_call_in_text_is_not_executed_or_spoken(self):
        """伪造调用(正文里的 JSON):不执行,也不把参数当气泡发。"""
        executor, calls = _counted({"days": 19})
        fake = ('```json\n{"name": "date_diff", "arguments": '
                '{"start": "2027-05-01", "end": "2027-05-20"}}\n```')
        model = FakeToolChatModel(fake)
        with _replace_spec(executor=executor):
            result = self._run(model)
        self.assertEqual(len(calls), 0)
        self.assertEqual(BotToolRun.objects.count(), 0)
        self.assertEqual(result.bubbles, [agent_tools.FALLBACK_NOT_COMPUTED])
        self.assertNotIn("2027-05-01", "\n".join(result.bubbles))

    def test_invalid_call_alongside_valid_call_rejects_both(self):
        """原生调用中只有一个解析成功时，也不能执行其中任何一个。"""
        response = _ai_tool_message([_tool_call()])
        response.invalid_tool_calls = [{"id": "c2", "type": "invalid_tool_call",
                                        "name": "date_diff", "args": "{"}]
        executor, calls = _counted()
        with _replace_spec(executor=executor):
            result = self._run(FakeToolChatModel(response))
        self.assertEqual(calls, [])
        self.assertEqual(result.bubbles, [agent_tools.FALLBACK_NOT_COMPUTED])
        self.assertEqual(BotToolRun.objects.get(turn=self.turn).error_category,
                         agent_tools.ERR_PROTOCOL)

    def test_protocol_error_never_executes(self):
        """协议错误(并行调用):不执行,记 rejected + protocol_error,回固定兜底。"""
        executor, calls = _counted({"days": 19})
        model = FakeToolChatModel(_ai_tool_message([_tool_call(), _tool_call(call_id="c2")]))
        with _replace_spec(executor=executor):
            result = self._run(model)
        self.assertEqual(len(calls), 0)
        self.assertEqual(result.bubbles, [agent_tools.FALLBACK_NOT_COMPUTED])
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.REJECTED)
        self.assertEqual(row.error_category, agent_tools.ERR_PROTOCOL)

    def test_duplicate_delivery_does_not_rerun_tool(self):
        """重复投递同一 (turn, step):不再执行,回固定兜底。"""
        BotToolRun.objects.create(
            turn=self.turn, step=1, tool_name="date_diff", tool_version="1",
            policy_version=agent_tools.POLICY_VERSION, status=BotToolRun.Status.RUNNING)
        executor, calls = _counted({"days": 19})
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]))
        with _replace_spec(executor=executor):
            result = self._run(model)
        self.assertEqual(len(calls), 0)
        self.assertEqual(result.bubbles, [agent_tools.FALLBACK_NOT_COMPUTED])
        self.assertEqual(BotToolRun.objects.get(turn=self.turn, step=1).status,
                         BotToolRun.Status.RUNNING)

    def test_tool_failure_says_not_computed_without_fabricating(self):
        """执行器抛错:落 failed,气泡只说没算出来,不编结果。"""
        executor, calls = _counted(error=RuntimeError("boom"))
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]))
        with _replace_spec(executor=executor):
            result = self._run(model)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result.bubbles, [agent_tools.FALLBACK_NOT_COMPUTED])
        self.assertEqual(model.calls, 1)
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.FAILED)
        self.assertEqual(row.error_category, agent_tools.ERR_EXECUTION_FAILED)
        self.assertNotIn("boom", "\n".join(result.bubbles))

    def test_timeout_is_recorded(self):
        """执行超过超时上限:落 timeout,回固定兜底。"""
        executor, calls = _counted({"days": 19}, delay=0.05)
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]))
        with self.settings(BOT_TOOL_TIMEOUT_SECONDS=0.01), \
                _replace_spec(executor=executor, timeout_seconds=0.01):
            result = self._run(model)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result.bubbles, [agent_tools.FALLBACK_NOT_COMPUTED])
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.TIMEOUT)
        self.assertEqual(row.error_category, agent_tools.ERR_TIMEOUT)

    def test_no_second_model_call_when_budget_spent(self):
        """只剩最终回答额度时不提供工具，强行请求也不执行。"""
        executor, calls = _counted({"days": 19})
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]),
                                  '{"bubbles": ["不会用到"], "mood": 4}')
        budget = TurnBudget.for_binding(self.binding)
        budget.max_model_calls = 1
        with _replace_spec(executor=executor):
            result = self._run(model, budget=budget)
        self.assertFalse(calls)
        self.assertFalse(model.bound_tools)
        self.assertEqual(model.calls, 1)
        self.assertEqual(result.bubbles, [agent_tools.FALLBACK_NOT_COMPUTED])
        self.assertEqual(BotToolRun.objects.get(turn=self.turn, step=1).status,
                         BotToolRun.Status.REJECTED)

    def test_logs_and_tool_run_hold_no_raw_arguments_or_result(self):
        """日志与 BotToolRun 里不出现原始参数 / 结果。"""
        turn = self._turn("2031年3月9日到3月19日相差几天", 96003)
        executor, _calls = _counted({"days": 10})
        model = FakeToolChatModel(
            _ai_tool_message([_tool_call(
                arguments={"start": "2031-03-09", "end": "2031-03-19"})]),
            '{"bubbles": ["相差 10 天。"], "mood": 4}')
        with self.assertLogs("bot", level="INFO") as logs, _replace_spec(executor=executor):
            self._run(model, turn=turn)
        joined = "\n".join(logs.output)
        self.assertNotIn("2031-03-09", joined)
        self.assertNotIn("2031-03-19", joined)
        row = BotToolRun.objects.get(turn=turn, step=1)
        values = " ".join(str(value) for value in row.__dict__.values())
        self.assertNotIn("2031-03-09", values)
        self.assertNotIn("2031-03-19", values)
        field_names = {field.name for field in BotToolRun._meta.get_fields()}
        self.assertFalse({"arguments", "args", "result", "output", "payload"} & field_names)

    def test_unverified_model_keeps_plain_chat_and_rag(self):
        """模型未验证原生工具能力:普通闲聊不带 tools 定义,也不带工具纪律。"""
        self.config.tools_verified = False
        self.config.save(update_fields=["tools_verified"])
        executor, calls = _counted({"days": 19})
        model = FakeToolChatModel('{"bubbles": ["普通回答"], "mood": 4}')
        with _replace_spec(executor=executor):
            result = self._run(model, turn=self._turn("今天好累啊", 96099))
        self.assertEqual(result.bubbles, ["普通回答"])
        self.assertEqual(model.bound_tools, [])
        self.assertNotIn("【工具】", model.messages[0][0].content)
        self.assertEqual(len(calls), 0)
        self.assertEqual(BotToolRun.objects.count(), 0)

    def test_switch_off_behaves_like_today(self):
        """增强总开关关着:不提供工具,但日期差仍由服务端守卫核对并重建。"""
        model = FakeToolChatModel('{"bubbles": ["旧回答"], "mood": 4}')
        with self.settings(BOT_AGENT_ENABLED=False):
            budget = TurnBudget.for_binding(self.binding)
            result = self._run(model, budget=budget)
        self.assertEqual(result.bubbles,
                         ["从 2027 年 5 月 1 日到 2027 年 5 月 20 日，相差 19 天。"])
        self.assertTrue(result.degraded)
        self.assertEqual(model.bound_tools, [])
        self.assertNotIn("【工具】", model.messages[0][0].content)
        self.assertEqual(BotToolRun.objects.count(), 0)

    def test_chitchat_does_not_call_tools(self):
        """普通闲聊:模型照常回文本,不产生 BotToolRun,不误触发工具。"""
        turn = self._turn("今天好累啊", 96004)
        executor, calls = _counted({"days": 19})
        model = FakeToolChatModel('{"bubbles": ["抱抱,今天辛苦了。"], "mood": 4}')
        with _replace_spec(executor=executor):
            result = self._run(model, turn=turn)
        self.assertEqual(result.bubbles, ["抱抱,今天辛苦了。"])
        self.assertIsNone(result.tool_run)
        self.assertEqual(len(calls), 0)
        self.assertEqual(model.calls, 1)
        self.assertEqual(BotToolRun.objects.count(), 0)

    def test_tool_call_when_tools_not_offered_is_ignored(self):
        """没向模型提供工具却收到原生调用:拒绝执行,回固定兜底。"""
        turn = self._turn("今天好累啊", 96005)
        self.config.tools_verified = False
        self.config.save(update_fields=["tools_verified"])
        executor, calls = _counted({"days": 19})
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]))
        with _replace_spec(executor=executor):
            result = self._run(model, turn=turn)
        self.assertEqual(len(calls), 0)
        self.assertEqual(result.bubbles, [agent_tools.FALLBACK_NOT_COMPUTED])
        row = BotToolRun.objects.get(turn=turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.REJECTED)
        self.assertEqual(row.error_category, agent_tools.ERR_TOOLS_UNAVAILABLE)

    def test_graph_has_tool_nodes(self):
        """图里包含 gate_tool 与 run_tool 两个工具节点。"""
        nodes = build_graph().get_graph().nodes
        self.assertIn("gate_tool", nodes)
        self.assertIn("run_tool", nodes)
