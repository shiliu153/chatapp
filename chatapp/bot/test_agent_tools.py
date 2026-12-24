"""工具迁移到 LangChain ``StructuredTool`` 的测试:date_diff、网关、协议解析与图内工具回路。"""

import dataclasses
import time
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
from .agent.tools import date_diff as date_diff_module
from .agent.tools.date_diff import DATE_DIFF, DateDiffArgs
from .models import (BotBinding, BotInstance, BotModelConfig, BotPersona, BotSession,
                     BotToolRun, BotTurn)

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
    """返回一个记录调用次数的假执行器与它的调用记录列表。"""
    calls = []

    def executor(arguments):
        """记录参数并按配置返回 / 抛错 / 延迟。"""
        calls.append(dict(arguments))
        if delay:
            time.sleep(delay)
        if error is not None:
            raise error
        return dict(result if result is not None else {"days": 19})

    return executor, calls


def _replace_spec(name="date_diff", **changes):
    """把登记表里某个工具替换成替身(只在本测试内生效)。"""
    spec = agent_tools.get_tool(name)
    return patch.dict(agent_tools.TOOLS, {name: dataclasses.replace(spec, **changes)})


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

    def bind_tools(self, tools_list):
        """记录模型看到的工具(返回自己,便于链式调用)。

        参数说明:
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
                         {"days": 2})
        self.assertEqual(date_diff_module._date_diff_tool("2028-02-29", "2028-03-01"),
                         {"days": 1})
        self.assertEqual(date_diff_module._date_diff_tool("2026-12-31", "2027-01-01"),
                         {"days": 1})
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
                             {"days": expected})

    def test_no_expression_is_accepted(self):
        """不接受表达式:``today+1`` / 缺零填充 / 斜杠格式都被网关判非法格式。"""
        for bad in ("today+1", "2027-5-1", "2027/05/01", "下个月"):
            checked = agent_tools.validate("date_diff", {"start": bad, "end": "2027-05-20"},
                                           user_text="2027年5月1日到5月20日相差几天",
                                           scenario=agent_tools.SCENARIO_CHAT)
            self.assertFalse(checked.ok, bad)
            self.assertEqual(checked.error_category, agent_tools.ERR_INVALID_FORMAT, bad)

    def test_output_shape(self):
        """成功输出就是 ``{"days": N}``,并把 N 算对。"""
        result = agent_tools.execute(agent_tools.get_tool("date_diff"),
                                     {"start": "2027-05-01", "end": "2027-05-20"})
        self.assertTrue(result.ok)
        self.assertEqual(result.value, {"days": 19})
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

    def test_ambiguous_date_without_year_is_rejected(self):
        """「今天到 5 月 20 日」没给年份:拒绝(ambiguous_date),不猜。"""
        checked = self._validate({"start": "today", "end": "2027-05-20"},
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
        """登记项带版本、说明、输入输出 Schema、场景、范围、授权、超时与限额。"""
        spec = agent_tools.get_tool("date_diff")
        self.assertEqual(spec.version, "1")
        self.assertTrue(spec.description)
        self.assertEqual(spec.scenarios, (agent_tools.SCENARIO_CHAT,
                                          agent_tools.SCENARIO_DATE_SUBTASK))
        self.assertTrue(spec.data_scope)
        self.assertEqual(spec.auth, "none")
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

    def test_pydantic_args_schema_is_exposed(self):
        """date_diff 的 Pydantic 参数模型与 StructuredTool 的 args_schema 一致。"""
        self.assertIs(date_diff_module.args_schema, DateDiffArgs)
        self.assertIs(DATE_DIFF.args_schema, DateDiffArgs)
        self.assertEqual(DATE_DIFF.name, "date_diff")
        schema = DateDiffArgs.model_json_schema()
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
    """图内工具回路:单调用 → 网关 → 执行 → 回填 → 关闭工具 → 最终答复。"""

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

    def test_single_call_result_backfill_and_tool_closed(self):
        """正常路径:一次调用 → 执行一次 → 结果按调用 ID 回填 → 第二次请求不带工具。"""
        executor, calls = _counted({"days": 19})
        model = FakeToolChatModel(_ai_tool_message([_tool_call(call_id="call_7")]),
                                  '{"bubbles": ["相差 19 天。"], "mood": 4}')
        with _replace_spec(executor=executor):
            result = self._run(model)
        self.assertEqual(result.status, "final")
        self.assertEqual(result.bubbles, ["相差 19 天。"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(model.calls, 2)
        self.assertEqual(len(model.bound_tools), 1)
        self.assertEqual(model.bound_tools[0], ["date_diff"])
        self.assertIn("【工具】", model.messages[0][0].content)
        tool_messages = [item for item in model.messages[1] if isinstance(item, ToolMessage)]
        self.assertEqual(len(tool_messages), 1)
        self.assertEqual(tool_messages[0].tool_call_id, "call_7")
        self.assertIn('"days": 19', tool_messages[0].content)
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.SUCCEEDED)
        self.assertEqual(row.tool_name, "date_diff")
        self.assertEqual(row.tool_version, "1")
        self.assertEqual(row.policy_version, agent_tools.POLICY_VERSION)
        self.assertGreaterEqual(row.latency_ms, 0)
        self.assertGreater(row.definition_tokens, 0)
        self.assertGreater(row.result_tokens, 0)
        self.assertEqual(result.tool_run["status"], "succeeded")
        self.assertGreater(result.stats["tool_definition_tokens"], 0)
        self.assertGreater(result.stats["tool_result_tokens"], 0)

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

    def test_ambiguous_date_asks_first_without_executing(self):
        """「今天到 5 月 20 日」缺年份:先追问,执行次数 0。"""
        turn = self._turn("今天到5月20日还差几天", 96002)
        executor, calls = _counted({"days": 19})
        model = FakeToolChatModel(_ai_tool_message([
            _tool_call(arguments={"start": "today", "end": "2027-05-20"})]))
        with _replace_spec(executor=executor):
            result = self._run(model, turn=turn)
        self.assertEqual(result.bubbles, [agent_tools.FALLBACK_AMBIGUOUS])
        self.assertEqual(len(calls), 0)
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
        """工具跑完但单轮模型额度已尽:回安全提示,不再调第二次模型。"""
        executor, calls = _counted({"days": 19})
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]),
                                  '{"bubbles": ["不会用到"], "mood": 4}')
        budget = TurnBudget.for_binding(self.binding)
        budget.max_model_calls = 1
        with _replace_spec(executor=executor):
            result = self._run(model, budget=budget)
        self.assertEqual(len(calls), 1)
        self.assertEqual(model.calls, 1)
        self.assertEqual(result.bubbles, [agent_tools.FALLBACK_NOT_COMPUTED])
        self.assertEqual(BotToolRun.objects.get(turn=self.turn, step=1).status,
                         BotToolRun.Status.SUCCEEDED)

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
        """模型未验证原生工具能力:不带 tools 定义,也不带工具纪律。"""
        self.config.tools_verified = False
        self.config.save(update_fields=["tools_verified"])
        executor, calls = _counted({"days": 19})
        model = FakeToolChatModel('{"bubbles": ["普通回答"], "mood": 4}')
        with _replace_spec(executor=executor):
            result = self._run(model)
        self.assertEqual(result.bubbles, ["普通回答"])
        self.assertEqual(model.bound_tools, [])
        self.assertNotIn("【工具】", model.messages[0][0].content)
        self.assertEqual(len(calls), 0)
        self.assertEqual(BotToolRun.objects.count(), 0)

    def test_switch_off_behaves_like_today(self):
        """增强总开关关着:不提供工具,行为与今天等价。"""
        model = FakeToolChatModel('{"bubbles": ["旧回答"], "mood": 4}')
        with self.settings(BOT_AGENT_ENABLED=False):
            budget = TurnBudget.for_binding(self.binding)
            result = self._run(model, budget=budget)
        self.assertEqual(result.bubbles, ["旧回答"])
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
