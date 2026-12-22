"""搭子扩展 P2 的用例:模型适配器工具分类、工具网关、date_diff、单次调用与执行记录。

设计要点:
    1. **拒绝项执行次数为零**:网关拒绝 / 协议错误 / 重复投递 / 未向模型提供工具时,
       用计数执行器断言它一次都没被调用;
    2. **只有原生 tool_calls 才认**:正文里的 JSON / Markdown 代码块不算工具调用,也不许当气泡发;
    3. **日期歧义先追问**:缺年份、对不上用户原话的日期由网关拒绝(``ambiguous_date``);
    4. **不存原始参数与结果**:``BotToolRun`` 的字段与日志里都不能出现参数值;
    5. **开关关着与今天等价**:不向模型提供工具定义,消息数组不带工具纪律。

文件信息:
    文件名称          bot/test_agent_p2.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-22        shiliu153          搭子扩展 P2:工具调用 / 网关 / date_diff / 去重与审计用例
"""

import dataclasses
import time
from datetime import date, datetime, timedelta
from datetime import timezone as dt_timezone
from unittest.mock import patch

from django.core.cache import cache
from django.db import IntegrityError
from django.test import TestCase, override_settings
from django.utils import timezone as dj_timezone

from accounts.models import User

from . import llm, memory, orchestrator, services, tasks, tools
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
    """给某个用户建一条绑定。"""
    instance = BotInstance.objects.create(
        user=User.objects.create_user(phone=f"bot-p2-inst-{user.pk:04d}-{tag}"),
        persona=_persona(), display_name=f"林夏-{user.pk}-{tag}", city="绍兴",
        occupation="插画师",
    )
    return BotBinding.objects.create(user=user, instance=instance)


def _config(tools_verified=True):
    """建一个默认模型配置并把探针结果写成可用。"""
    from . import crypto

    config = BotModelConfig.objects.create(
        chat_base_url="https://wb.shiliu153.me/v1", chat_model="cn:hy4flash-free",
        chat_api_key_cipher=crypto.encrypt_secret("sk-unit-test"), is_default=True,
        tools_verified=tools_verified)
    services.record_probe(config.pk, True)
    return config


def _all_content(messages):
    """把一份 messages 数组的全部 content 拼起来。"""
    return "\n".join(str(item.get("content") or "") for item in messages)


def _chat_result(text="", *, tool_calls=(), protocol_error="", prompt_tokens=10,
                 completion_tokens=5):
    """构造一条 ``llm.ChatResult``(模拟模型用)。"""
    return llm.ChatResult(text=text, prompt_tokens=prompt_tokens,
                          completion_tokens=completion_tokens, model="simulated",
                          latency_ms=1, tool_calls=tuple(tool_calls),
                          protocol_error=protocol_error)


def _tool_call(name="date_diff", arguments=None, call_id="call_1"):
    """构造一个原生工具调用。"""
    return llm.ToolCall(call_id=call_id, name=name,
                        arguments=arguments if arguments is not None else {
                            "start": "2027-05-01", "end": "2027-05-20"})


def _counted(result=None, error=None, delay=0.0):
    """返回一个记录调用次数的假执行器与它的调用记录列表。"""
    calls = []

    def executor(arguments):
        calls.append(dict(arguments))
        if delay:
            time.sleep(delay)
        if error is not None:
            raise error
        return dict(result if result is not None else {"days": 19})

    return executor, calls


def _replace_executor(executor, name="date_diff"):
    """把登记表里某个工具的执行器替换成替身(只在本测试内生效)。"""
    spec = tools.get_tool(name)
    return patch.dict(tools._TOOLS, {name: dataclasses.replace(spec, executor=executor)})


class DateDiffTests(TestCase):
    """date_diff 纯函数:日期边界、跨年、闰年与按明确时区解析的「今天」。"""

    def test_leap_year_and_cross_year_boundaries(self):
        """闰年 2 月 29 日合法;跨年 12-31 到 01-01 差 1 天;非法日期被执行器拒绝。"""
        self.assertEqual(tools._date_diff({"start": "2028-02-28", "end": "2028-03-01"}),
                         {"days": 2})
        self.assertEqual(tools._date_diff({"start": "2028-02-29", "end": "2028-03-01"}),
                         {"days": 1})
        self.assertEqual(tools._date_diff({"start": "2026-12-31", "end": "2027-01-01"}),
                         {"days": 1})
        spec = tools.get_tool("date_diff")
        bad = tools.execute(spec, {"start": "2027-02-29", "end": "2027-03-01"})
        self.assertFalse(bad.ok)
        self.assertEqual(bad.error_category, tools.ERR_INVALID_FORMAT)

    def test_today_is_resolved_by_explicit_timezone(self):
        """「今天」按 ``BOT_TOOL_TODAY_TIMEZONE`` 解析:同一 UTC 时刻在上海已是第二天。"""
        fixed = datetime(2026, 12, 21, 17, 30, tzinfo=dt_timezone.utc)
        with patch("bot.tools._utcnow", return_value=fixed):
            self.assertEqual(tools.today("Asia/Shanghai"), date(2026, 12, 22))
            self.assertEqual(tools.today("UTC"), date(2026, 12, 21))
            expected = (date(2027, 5, 20) - date(2026, 12, 22)).days
            self.assertEqual(tools._date_diff({"start": "today", "end": "2027-05-20"}),
                             {"days": expected})

    def test_no_expression_is_accepted(self):
        """不接受表达式:``today+1`` / 缺零填充 / 斜杠格式都被网关判非法格式。"""
        for bad in ("today+1", "2027-5-1", "2027/05/01", "下个月"):
            checked = tools.validate("date_diff", {"start": bad, "end": "2027-05-20"},
                                     user_text="2027年5月1日到5月20日相差几天",
                                     scenario=tools.SCENARIO_CHAT)
            self.assertFalse(checked.ok, bad)
            self.assertEqual(checked.error_category, tools.ERR_INVALID_FORMAT, bad)

    def test_output_shape(self):
        """成功输出就是 ``{"days": N}``,并把 N 算对。"""
        result = tools.execute(tools.get_tool("date_diff"),
                               {"start": "2027-05-01", "end": "2027-05-20"})
        self.assertTrue(result.ok)
        self.assertEqual(result.value, {"days": 19})
        self.assertGreater(result.result_tokens, 0)


class GatewayTests(TestCase):
    """网关独立校验:未知字段、禁用字段、类型、场景与用户原始意图。"""

    def _validate(self, arguments, user_text=DATE_QUESTION, scenario=tools.SCENARIO_CHAT,
                  name="date_diff"):
        """用默认原话与场景走一次网关校验。"""
        return tools.validate(name, arguments, user_text=user_text, scenario=scenario)

    def test_valid_call_passes(self):
        """合法日期 + 原话有年份:通过校验。"""
        checked = self._validate({"start": "2027-05-01", "end": "2027-05-20"})
        self.assertTrue(checked.ok)
        self.assertEqual(checked.spec.name, "date_diff")

    def test_missing_field_is_rejected(self):
        """缺 ``end`` 字段:missing_field,不执行。"""
        self.assertEqual(self._validate({"start": "2027-05-01"}).error_category,
                         tools.ERR_MISSING_FIELD)

    def test_unknown_field_is_rejected(self):
        """多给一个 Schema 里没有的字段:unknown_field。"""
        checked = self._validate({"start": "2027-05-01", "end": "2027-05-20",
                                  "timezone": "UTC"})
        self.assertEqual(checked.error_category, tools.ERR_UNKNOWN_FIELD)

    def test_forbidden_fields_are_rejected(self):
        """账号 / 绑定 / 凭据 / 目的地址类字段一律拒绝(forbidden_field)。"""
        for field in ("user_id", "binding_id", "token", "target_url", "phone"):
            checked = self._validate({"start": "2027-05-01", "end": "2027-05-20",
                                      field: "x"})
            self.assertEqual(checked.error_category, tools.ERR_FORBIDDEN_FIELD, field)

    def test_wrong_type_is_rejected(self):
        """类型不对(整数日期):invalid_type。"""
        checked = self._validate({"start": 20270501, "end": "2027-05-20"})
        self.assertEqual(checked.error_category, tools.ERR_INVALID_TYPE)

    def test_unknown_tool_and_scenario_are_rejected(self):
        """未登记工具 / 非允许场景都拒绝。"""
        self.assertEqual(self._validate({"start": "today", "end": "today"},
                                        name="shell").error_category,
                         tools.ERR_UNKNOWN_TOOL)
        checked = self._validate({"start": "2027-05-01", "end": "2027-05-20"},
                                 scenario="proactive")
        self.assertEqual(checked.error_category, tools.ERR_SCENARIO_DENIED)

    def test_chitchat_cannot_call_date_tool(self):
        """普通闲聊里模型硬要调日期工具:意图校验拒绝(intent_mismatch)。"""
        checked = self._validate({"start": "2027-05-01", "end": "2027-05-20"},
                                 user_text="今天好累啊,差点迟到")
        self.assertEqual(checked.error_category, tools.ERR_INTENT_MISMATCH)

    def test_ambiguous_date_without_year_is_rejected(self):
        """「今天到 5 月 20 日」没给年份:拒绝(ambiguous_date),不猜。"""
        checked = self._validate({"start": "today", "end": "2027-05-20"},
                                 user_text="今天到5月20日还差几天")
        self.assertEqual(checked.error_category, tools.ERR_AMBIGUOUS_DATE)

    def test_shared_year_in_user_text_is_enough(self):
        """「2027年5月1日到5月20日」:后一个日期沿用原话里的年份,算有依据。"""
        checked = self._validate({"start": "2027-05-01", "end": "2027-05-20"},
                                 user_text="2027年5月1日到5月20日相差几天")
        self.assertTrue(checked.ok)

    def test_today_requires_today_in_user_text(self):
        """原话里没提今天却传了 today:同样算没依据,拒绝。"""
        checked = self._validate({"start": "today", "end": "2027-05-20"},
                                 user_text="2027年5月1日到5月20日相差几天")
        self.assertEqual(checked.error_category, tools.ERR_AMBIGUOUS_DATE)

    def test_hallucinated_year_is_rejected(self):
        """用户只说 2027,模型却填 2028:找不到依据,拒绝。"""
        checked = self._validate({"start": "2028-05-01", "end": "2028-05-20"},
                                 user_text="2027年5月1日到5月20日相差几天")
        self.assertEqual(checked.error_category, tools.ERR_AMBIGUOUS_DATE)


class RegistryTests(TestCase):
    """工具登记与模型可见定义:只给名称、说明、参数定义。"""

    def test_date_diff_spec_has_every_required_field(self):
        """登记项带版本、说明、输入输出 Schema、场景、范围、授权、超时与限额。"""
        spec = tools.get_tool("date_diff")
        self.assertEqual(spec.version, "1")
        self.assertTrue(spec.description)
        self.assertEqual(spec.scenarios, (tools.SCENARIO_CHAT,))
        self.assertTrue(spec.data_scope)
        self.assertEqual(spec.auth, "none")
        self.assertGreater(spec.timeout_seconds, 0)
        self.assertGreater(spec.max_result_tokens, 0)
        self.assertIn("required", spec.input_schema)
        self.assertIs(spec.input_schema["additionalProperties"], False)

    def test_model_only_sees_name_description_and_parameters(self):
        """定义里只有 type/function{name,description,parameters},执行器与范围不外泄。"""
        definitions = tools.model_definitions(tools.visible_tools(tools.SCENARIO_CHAT))
        self.assertEqual(len(definitions), 1)
        function = definitions[0]["function"]
        self.assertEqual(set(function), {"name", "description", "parameters"})
        blob = str(definitions)
        self.assertNotIn("executor", blob)
        self.assertNotIn("data_scope", blob)

    def test_disallowed_scenario_sees_nothing(self):
        """非允许场景(主动消息 / 空场景)看不到任何工具定义。"""
        self.assertEqual(tools.visible_tools("proactive"), [])
        self.assertEqual(tools.visible_tools(""), [])


class _FakeResponse:
    """最小化的响应替身:``_parse_response`` 只用到 ``.json()``。"""

    status_code = 200

    def __init__(self, payload):
        """记下要返回的 JSON 载荷。"""
        self._payload = payload

    def json(self):
        """返回构造时给的载荷。"""
        return self._payload


@override_settings(BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class LlmToolParsingTests(TestCase):
    """模型适配器:最终文本 / 一个结构化工具请求 / 协议错误。"""

    def setUp(self):
        """准备一个不落库的模型配置(只取模型 id 兜底)。"""
        self.config = BotModelConfig(chat_model="mock-model",
                                     chat_base_url="https://wb.shiliu153.me/v1")

    def _parse(self, message):
        """把一条 ``message`` 包成响应并走 ``_parse_response``。"""
        payload = {"choices": [{"message": message}], "model": "mock-model"}
        return llm._parse_response(_FakeResponse(payload), self.config, 12)

    def test_plain_text_has_no_tool_calls(self):
        """普通文本:tool_calls 为空、protocol_error 为空。"""
        result = self._parse({"role": "assistant", "content": '{"bubbles": ["嗯"]}'})
        self.assertEqual(result.tool_calls, ())
        self.assertEqual(result.protocol_error, "")
        self.assertIn("bubbles", result.text)

    def test_single_native_tool_call_is_parsed(self):
        """一个合法原生 tool_call:严格解析 arguments 成字典。"""
        result = self._parse({"role": "assistant", "content": "", "tool_calls": [{
            "id": "call_1", "type": "function",
            "function": {"name": "date_diff",
                         "arguments": '{"start": "2027-05-01", "end": "2027-05-20"}'}}]})
        self.assertEqual(result.protocol_error, "")
        self.assertEqual(len(result.tool_calls), 1)
        self.assertEqual(result.tool_calls[0].call_id, "call_1")
        self.assertEqual(result.tool_calls[0].name, "date_diff")
        self.assertEqual(result.tool_calls[0].arguments,
                         {"start": "2027-05-01", "end": "2027-05-20"})

    def test_parallel_tool_calls_are_protocol_error(self):
        """并行 / 多个调用:协议错误,不给出可执行的 tool_calls。"""
        call = {"id": "c1", "type": "function",
                "function": {"name": "date_diff", "arguments": "{}"}}
        result = self._parse({"role": "assistant", "content": "", "tool_calls": [call, call]})
        self.assertEqual(result.protocol_error, llm.PROTOCOL_PARALLEL)
        self.assertEqual(result.tool_calls, ())

    def test_invalid_arguments_json_is_protocol_error(self):
        """arguments 不是合法 JSON:协议错误(不用宽松解析)。"""
        result = self._parse({"role": "assistant", "content": "", "tool_calls": [{
            "id": "c1", "type": "function",
            "function": {"name": "date_diff", "arguments": "{start: 2027-05-01}"}}]})
        self.assertEqual(result.protocol_error, llm.PROTOCOL_ARGUMENTS)
        self.assertEqual(result.tool_calls, ())

    def test_nested_tool_call_is_protocol_error(self):
        """arguments 里再套一个调用形状:协议错误(拒绝嵌套)。"""
        result = self._parse({"role": "assistant", "content": "", "tool_calls": [{
            "id": "c1", "type": "function",
            "function": {"name": "date_diff",
                         "arguments": '{"tool_calls": [{"id": "c2"}]}'}}]})
        self.assertEqual(result.protocol_error, llm.PROTOCOL_NESTED)
        self.assertEqual(result.tool_calls, ())

    def test_missing_id_and_non_function_type_are_protocol_errors(self):
        """缺 id / 类型不是 function:协议错误。"""
        missing_id = self._parse({"role": "assistant", "content": "", "tool_calls": [{
            "type": "function",
            "function": {"name": "date_diff", "arguments": "{}"}}]})
        self.assertEqual(missing_id.protocol_error, llm.PROTOCOL_MISSING_ID)
        wrong_type = self._parse({"role": "assistant", "content": "", "tool_calls": [{
            "id": "c1", "type": "code",
            "function": {"name": "date_diff", "arguments": "{}"}}]})
        self.assertEqual(wrong_type.protocol_error, llm.PROTOCOL_INVALID)

    def test_chat_complete_sends_tools_only_when_given(self):
        """带 tools 时请求体才有 ``tools`` 字段;不带时与旧请求一致。"""
        payload = {"choices": [{"message": {"role": "assistant", "content": "ok"}}],
                   "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
        with patch("bot.llm._guarded_base", return_value="https://wb.shiliu153.me/v1"), \
                patch("bot.llm.requests.post", return_value=_FakeResponse(payload)) as poster:
            llm.chat_complete(self.config, [{"role": "user", "content": "hi"}], attempts=1)
            self.assertNotIn("tools", poster.call_args.kwargs["json"])
            llm.chat_complete(self.config, [{"role": "user", "content": "hi"}], attempts=1,
                              tools=[{"type": "function", "function": {"name": "date_diff"}}])
            self.assertIn("tools", poster.call_args.kwargs["json"])


@override_settings(BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class VerifyNativeTests(TestCase):
    """原生工具能力验证:成功写 True,失败写 False(保留普通对话与 RAG)。"""

    def setUp(self):
        """建一个默认模型配置。"""
        cache.clear()
        self.config = _config(tools_verified=False)

    def test_successful_probe_marks_config_verified(self):
        """模型返回 echo 原生调用 → tools_verified=True。"""
        result = _chat_result(tool_calls=[_tool_call(name="echo", arguments={"value": 1})])
        with patch("bot.tools.llm.chat_complete", return_value=result) as caller:
            self.assertTrue(tools.verify_native(self.config))
        caller.assert_called_once()
        self.config.refresh_from_db()
        self.assertTrue(self.config.tools_verified)

    def test_plain_text_or_error_marks_config_unverified(self):
        """只回文本 / 抛 LlmUnavailable → tools_verified=False(保留普通对话与 RAG)。"""
        with patch("bot.tools.llm.chat_complete",
                   return_value=_chat_result('{"bubbles": ["我不调工具"]}')):
            self.assertFalse(tools.verify_native(self.config))
        self.config.refresh_from_db()
        self.assertFalse(self.config.tools_verified)
        with patch("bot.tools.llm.chat_complete", side_effect=llm.LlmUnavailable("boom")):
            self.assertFalse(tools.verify_native(self.config))
        self.config.refresh_from_db()
        self.assertFalse(self.config.tools_verified)


class _ToolCase(TestCase):
    """编排器接工具的公共初始化:增强全开 + 绑定灰度 + 模型已验证。"""

    def setUp(self):
        """建绑定(灰度打开)、模型配置(tools_verified=True)与一条待生成轮次。"""
        cache.clear()
        self.store = memory.InMemoryStore()
        memory.set_store(self.store)
        self.addCleanup(memory.set_store, None)
        self.user = User.objects.create_user(phone="13900005001")
        self.binding = _binding(self.user)
        BotBinding.objects.filter(pk=self.binding.pk).update(agent_enabled=True)
        self.binding.refresh_from_db()
        self.config = _config(tools_verified=True)
        self.session = BotSession.objects.create(binding=self.binding, seq=1)
        self.turn = self._turn(DATE_QUESTION, 96001)

    def _turn(self, text, msg_id):
        """建一条待生成轮次。"""
        return BotTurn.objects.create(
            binding=self.binding, session=self.session, user_msg_id=msg_id,
            user_text=text, status=BotTurn.Status.PENDING,
            memory_revision=self.binding.memory_revision)

    def _generate(self, sim, turn=None):
        """跑一次 ``orchestrator.generate``。"""
        return orchestrator.generate(self.binding, turn or self.turn,
                                     config=self.config, model=sim)


@override_settings(BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class OrchestratorToolTests(_ToolCase):
    """单调用 + 结果回填 + 固定兜底 + 去重。"""

    def test_single_call_result_backfill_and_tool_closed(self):
        """正常路径:一次调用 → 执行一次 → 结果按调用 ID 回填 → 第二次请求不带工具。"""
        executor, calls = _counted({"days": 19})
        sim = llm.SimulatedModel(
            _chat_result(tool_calls=[_tool_call(call_id="call_7")]),
            '{"bubbles": ["相差 19 天。"], "mood": 4}')
        with _replace_executor(executor):
            gen = self._generate(sim)
        self.assertEqual(gen.status, orchestrator.FINAL)
        self.assertEqual(gen.bubbles, ["相差 19 天。"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(sim.calls, 2)
        self.assertIn("tools", sim.kwargs[0])
        self.assertNotIn("tools", sim.kwargs[1])
        self.assertIn("【工具】", sim.messages[0][0]["content"])
        tool_message = [m for m in sim.messages[1] if m.get("role") == "tool"]
        self.assertEqual(len(tool_message), 1)
        self.assertEqual(tool_message[0]["tool_call_id"], "call_7")
        self.assertIn('"days": 19', tool_message[0]["content"])
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.SUCCEEDED)
        self.assertEqual(row.tool_name, "date_diff")
        self.assertEqual(row.tool_version, "1")
        self.assertEqual(row.policy_version, tools.POLICY_VERSION)
        self.assertGreaterEqual(row.latency_ms, 0)
        self.assertGreater(row.definition_tokens, 0)
        self.assertGreater(row.result_tokens, 0)
        self.assertEqual(gen.tool_run["status"], "succeeded")
        self.assertGreater(gen.stats["tool_definition_tokens"], 0)
        self.assertGreater(gen.stats["tool_result_tokens"], 0)

    def test_invalid_arguments_rejected_with_zero_executions(self):
        """错误参数(多一个账号字段):网关拒绝,执行次数 0,气泡不带参数。"""
        executor, calls = _counted({"days": 19})
        sim = llm.SimulatedModel(
            _chat_result(tool_calls=[_tool_call(arguments={
                "start": "2027-05-01", "end": "2027-05-20", "user_id": 7})]))
        with _replace_executor(executor):
            gen = self._generate(sim)
        self.assertEqual(gen.status, orchestrator.FINAL)
        self.assertEqual(gen.bubbles, [tools.FALLBACK_NOT_COMPUTED])
        self.assertEqual(len(calls), 0)
        self.assertEqual(sim.calls, 1)
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.REJECTED)
        self.assertEqual(row.error_category, tools.ERR_FORBIDDEN_FIELD)
        self.assertNotIn("2027-05-01", "\n".join(gen.bubbles))
        self.assertNotIn("user_id", "\n".join(gen.bubbles))

    def test_missing_field_rejected_with_zero_executions(self):
        """缺字段:同样拒绝且不执行。"""
        executor, calls = _counted({"days": 19})
        sim = llm.SimulatedModel(_chat_result(tool_calls=[
            _tool_call(arguments={"start": "2027-05-01"})]))
        with _replace_executor(executor):
            gen = self._generate(sim)
        self.assertEqual(gen.bubbles, [tools.FALLBACK_NOT_COMPUTED])
        self.assertEqual(len(calls), 0)
        self.assertEqual(BotToolRun.objects.get(turn=self.turn, step=1).error_category,
                         tools.ERR_MISSING_FIELD)

    def test_ambiguous_date_asks_first_without_executing(self):
        """「今天到 5 月 20 日」缺年份:先追问,执行次数 0。"""
        turn = self._turn("今天到5月20日还差几天", 96002)
        executor, calls = _counted({"days": 19})
        sim = llm.SimulatedModel(_chat_result(tool_calls=[
            _tool_call(arguments={"start": "today", "end": "2027-05-20"})]))
        with _replace_executor(executor):
            gen = self._generate(sim, turn=turn)
        self.assertEqual(gen.bubbles, [tools.FALLBACK_AMBIGUOUS])
        self.assertEqual(len(calls), 0)
        row = BotToolRun.objects.get(turn=turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.REJECTED)
        self.assertEqual(row.error_category, tools.ERR_AMBIGUOUS_DATE)

    def test_fake_tool_call_in_text_is_not_executed_or_spoken(self):
        """伪造调用(正文 / Markdown 代码块里的 JSON):不执行,也不把参数当气泡发。"""
        executor, calls = _counted({"days": 19})
        fake = ('```json\n{"name": "date_diff", "arguments": '
                '{"start": "2027-05-01", "end": "2027-05-20"}}\n```')
        sim = llm.SimulatedModel(fake)
        with _replace_executor(executor):
            gen = self._generate(sim)
        self.assertEqual(len(calls), 0)
        self.assertEqual(BotToolRun.objects.count(), 0)
        self.assertEqual(gen.bubbles, [tools.FALLBACK_NOT_COMPUTED])
        self.assertNotIn("2027-05-01", "\n".join(gen.bubbles))

    def test_protocol_error_never_executes(self):
        """协议错误(并行调用):不执行,记 rejected + protocol_error,回固定兜底。"""
        executor, calls = _counted({"days": 19})
        sim = llm.SimulatedModel(_chat_result(protocol_error=llm.PROTOCOL_PARALLEL))
        with _replace_executor(executor):
            gen = self._generate(sim)
        self.assertEqual(len(calls), 0)
        self.assertEqual(gen.bubbles, [tools.FALLBACK_NOT_COMPUTED])
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.REJECTED)
        self.assertEqual(row.error_category, tools.ERR_PROTOCOL)

    def test_duplicate_delivery_does_not_rerun_tool(self):
        """重复投递同一 (turn, step):第二次不再执行,回固定兜底。"""
        executor, calls = _counted({"days": 19})
        first = llm.SimulatedModel(_chat_result(tool_calls=[_tool_call()]),
                                   '{"bubbles": ["相差 19 天。"], "mood": 4}')
        second = llm.SimulatedModel(_chat_result(tool_calls=[_tool_call()]),
                                    '{"bubbles": ["又算了一遍"], "mood": 4}')
        with _replace_executor(executor):
            gen1 = self._generate(first)
            gen2 = self._generate(second)
        self.assertEqual(gen1.bubbles, ["相差 19 天。"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(BotToolRun.objects.filter(turn=self.turn, step=1).count(), 1)
        self.assertEqual(gen2.bubbles, [tools.FALLBACK_NOT_COMPUTED])
        self.assertEqual(second.calls, 1)

    def test_running_row_from_lost_process_gives_explicit_failure(self):
        """进程丢失留下的 running 行:重复投递不再执行,给明确失败提示。"""
        BotToolRun.objects.create(
            turn=self.turn, step=1, tool_name="date_diff", tool_version="1",
            policy_version=tools.POLICY_VERSION, status=BotToolRun.Status.RUNNING)
        executor, calls = _counted({"days": 19})
        sim = llm.SimulatedModel(_chat_result(tool_calls=[_tool_call()]))
        with _replace_executor(executor):
            gen = self._generate(sim)
        self.assertEqual(len(calls), 0)
        self.assertEqual(gen.bubbles, [tools.FALLBACK_NOT_COMPUTED])
        self.assertEqual(BotToolRun.objects.get(turn=self.turn, step=1).status,
                         BotToolRun.Status.RUNNING)

    def test_tool_failure_says_not_computed_without_fabricating(self):
        """执行器抛错:落 failed,气泡只说没算出来,不编结果。"""
        executor, calls = _counted(error=RuntimeError("boom"))
        sim = llm.SimulatedModel(_chat_result(tool_calls=[_tool_call()]))
        with _replace_executor(executor):
            gen = self._generate(sim)
        self.assertEqual(len(calls), 1)
        self.assertEqual(gen.bubbles, [tools.FALLBACK_NOT_COMPUTED])
        self.assertEqual(sim.calls, 1)
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.FAILED)
        self.assertEqual(row.error_category, tools.ERR_EXECUTION_FAILED)
        self.assertNotIn("boom", "\n".join(gen.bubbles))

    def test_timeout_is_recorded(self):
        """执行超过超时上限:落 timeout,回固定兜底。"""
        executor, calls = _counted({"days": 19}, delay=0.05)
        slow = tools.ToolSpec(
            name="slow_tool", version="1", description="慢工具",
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            output_schema={"type": "object", "properties": {"days": {"type": "integer"}},
                           "required": ["days"], "additionalProperties": False},
            scenarios=(tools.SCENARIO_CHAT,), data_scope="none", auth="none",
            timeout_seconds=0.01, max_result_tokens=64, executor=executor)
        sim = llm.SimulatedModel(_chat_result(tool_calls=[
            _tool_call(name="slow_tool", arguments={})]))
        with self.settings(BOT_TOOL_TIMEOUT_SECONDS=0.01), \
                patch.dict(tools._TOOLS, {"slow_tool": slow}):
            gen = self._generate(sim)
        self.assertEqual(len(calls), 1)
        self.assertEqual(gen.bubbles, [tools.FALLBACK_NOT_COMPUTED])
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.TIMEOUT)
        self.assertEqual(row.error_category, tools.ERR_TIMEOUT)

    def test_result_too_large_is_rejected(self):
        """结果超过 token 上限:不把大结果发给模型,落 failed + result_too_large。"""
        executor, calls = _counted({"payload": "x" * 5000})
        big = tools.ToolSpec(
            name="big_tool", version="1", description="返回大结果",
            input_schema={"type": "object", "properties": {},
                          "additionalProperties": False},
            output_schema={"type": "object", "properties": {"payload": {"type": "string"}},
                           "required": ["payload"], "additionalProperties": False},
            scenarios=(tools.SCENARIO_CHAT,), data_scope="none", auth="none",
            timeout_seconds=1.0, max_result_tokens=64, executor=executor)
        sim = llm.SimulatedModel(_chat_result(tool_calls=[
            _tool_call(name="big_tool", arguments={})]))
        with self.settings(BOT_TOOL_RESULT_MAX_TOKENS=10), \
                patch.dict(tools._TOOLS, {"big_tool": big}):
            gen = self._generate(sim)
        self.assertEqual(len(calls), 1)
        self.assertEqual(gen.bubbles, [tools.FALLBACK_NOT_COMPUTED])
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.FAILED)
        self.assertEqual(row.error_category, tools.ERR_RESULT_TOO_LARGE)

    def test_meta_hit_after_tool_is_flagged_for_existing_filter(self):
        """工具结果后的最终答复仍走原有输出过滤:自曝照旧被标出来。"""
        executor, _calls = _counted({"days": 19})
        sim = llm.SimulatedModel(
            _chat_result(tool_calls=[_tool_call()]),
            '{"bubbles": ["作为AI我算出来是 19 天"], "mood": 4}')
        with _replace_executor(executor):
            gen = self._generate(sim)
        self.assertTrue(gen.meta_hit)
        self.assertEqual(gen.bubbles, ["作为AI我算出来是 19 天"])

    def test_no_second_model_call_when_budget_spent(self):
        """工具跑完但单轮模型额度已尽:回安全提示,不再调第二次模型。"""
        executor, calls = _counted({"days": 19})
        sim = llm.SimulatedModel(_chat_result(tool_calls=[_tool_call()]))
        budget = orchestrator.TurnBudget.for_binding(self.binding)
        budget.max_model_calls = 1
        with _replace_executor(executor):
            gen = orchestrator.generate(self.binding, self.turn, config=self.config,
                                        model=sim, budget=budget)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sim.calls, 1)
        self.assertEqual(gen.bubbles, [tools.FALLBACK_NOT_COMPUTED])
        self.assertEqual(BotToolRun.objects.get(turn=self.turn, step=1).status,
                         BotToolRun.Status.SUCCEEDED)

    def test_logs_and_tool_run_hold_no_raw_arguments_or_result(self):
        """日志与 BotToolRun 里不出现原始参数 / 结果(断言字段与输出)。"""
        turn = self._turn("2031年3月9日到3月19日相差几天", 96003)
        executor, _calls = _counted({"days": 10})
        sim = llm.SimulatedModel(
            _chat_result(tool_calls=[_tool_call(
                arguments={"start": "2031-03-09", "end": "2031-03-19"})]),
            '{"bubbles": ["相差 10 天。"], "mood": 4}')
        with self.assertLogs("bot", level="INFO") as logs, _replace_executor(executor):
            self._generate(sim, turn=turn)
        joined = "\n".join(logs.output)
        self.assertNotIn("2031-03-09", joined)
        self.assertNotIn("2031-03-19", joined)
        row = BotToolRun.objects.get(turn=turn, step=1)
        values = " ".join(str(value) for value in row.__dict__.values())
        self.assertNotIn("2031-03-09", values)
        self.assertNotIn("2031-03-19", values)
        field_names = {field.name for field in BotToolRun._meta.get_fields()}
        self.assertFalse({"arguments", "args", "result", "output", "payload"} & field_names)


@override_settings(BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class ToolSwitchesTests(_ToolCase):
    """能力 / 场景 / 开关:不该给工具时连定义都不发,普通闲聊不误触发。"""

    def test_unverified_model_keeps_plain_chat_and_rag(self):
        """模型未验证原生工具能力:不带 tools 定义,也不带工具纪律。"""
        self.config.tools_verified = False
        self.config.save(update_fields=["tools_verified"])
        executor, calls = _counted({"days": 19})
        sim = llm.SimulatedModel('{"bubbles": ["普通回答"], "mood": 4}')
        with _replace_executor(executor):
            gen = self._generate(sim)
        self.assertEqual(gen.bubbles, ["普通回答"])
        self.assertNotIn("tools", sim.kwargs[0])
        self.assertNotIn("【工具】", sim.messages[0][0]["content"])
        self.assertEqual(len(calls), 0)
        self.assertEqual(BotToolRun.objects.count(), 0)

    def test_switch_off_behaves_like_today(self):
        """增强总开关关着:不提供工具,行为与今天等价。"""
        sim = llm.SimulatedModel('{"bubbles": ["旧回答"], "mood": 4}')
        with self.settings(BOT_AGENT_ENABLED=False):
            gen = self._generate(sim)
        self.assertEqual(gen.bubbles, ["旧回答"])
        self.assertNotIn("tools", sim.kwargs[0])
        self.assertNotIn("【工具】", sim.messages[0][0]["content"])
        self.assertEqual(BotToolRun.objects.count(), 0)

    def test_binding_rollout_off_behaves_like_today(self):
        """绑定灰度关着:同样不提供工具。"""
        BotBinding.objects.filter(pk=self.binding.pk).update(agent_enabled=False)
        self.binding.refresh_from_db()
        sim = llm.SimulatedModel('{"bubbles": ["旧回答"], "mood": 4}')
        gen = self._generate(sim)
        self.assertEqual(gen.bubbles, ["旧回答"])
        self.assertNotIn("tools", sim.kwargs[0])

    def test_chitchat_does_not_call_tools(self):
        """普通闲聊:模型照常回文本,不产生 BotToolRun,不误触发工具。"""
        turn = self._turn("今天好累啊", 96004)
        executor, calls = _counted({"days": 19})
        sim = llm.SimulatedModel('{"bubbles": ["抱抱,今天辛苦了。"], "mood": 4}')
        with _replace_executor(executor):
            gen = self._generate(sim, turn=turn)
        self.assertEqual(gen.bubbles, ["抱抱,今天辛苦了。"])
        self.assertEqual(gen.tool_run, None)
        self.assertEqual(len(calls), 0)
        self.assertEqual(sim.calls, 1)
        self.assertEqual(BotToolRun.objects.count(), 0)

    def test_tool_call_when_tools_not_offered_is_ignored(self):
        """没向模型提供工具却收到原生调用(伪造 / 异常模型):拒绝执行,回固定兜底。"""
        turn = self._turn("今天好累啊", 96005)
        self.config.tools_verified = False
        self.config.save(update_fields=["tools_verified"])
        executor, calls = _counted({"days": 19})
        sim = llm.SimulatedModel(_chat_result(tool_calls=[_tool_call()]))
        with _replace_executor(executor):
            gen = self._generate(sim, turn=turn)
        self.assertEqual(len(calls), 0)
        self.assertEqual(gen.bubbles, [tools.FALLBACK_NOT_COMPUTED])
        row = BotToolRun.objects.get(turn=turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.REJECTED)
        self.assertEqual(row.error_category, tools.ERR_TOOLS_UNAVAILABLE)


@override_settings(BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class ToolRunStorageTests(_ToolCase):
    """BotToolRun:联合唯一、登记表字段、保留期清理与注销级联。"""

    def test_claim_is_atomic_by_turn_and_step(self):
        """同一 (turn, step) 第二次认领失败(联合唯一约束)。"""
        first, state = tools.claim_step(self.turn, step=1, tool_name="date_diff",
                                        tool_version="1")
        self.assertEqual(state, "claimed")
        self.assertIsNotNone(first)
        second, state2 = tools.claim_step(self.turn, step=1, tool_name="date_diff",
                                          tool_version="1")
        self.assertIsNone(second)
        self.assertEqual(state2, BotToolRun.Status.RUNNING)
        with self.assertRaises(IntegrityError):
            BotToolRun.objects.create(turn=self.turn, step=1, tool_name="date_diff",
                                      tool_version="1", policy_version=tools.POLICY_VERSION)

    def test_prune_deletes_only_expired_rows(self):
        """保留期外删除、期内保留;dry_run 只统计。"""
        old = BotToolRun.objects.create(turn=self.turn, step=1, tool_name="date_diff",
                                        tool_version="1", policy_version=tools.POLICY_VERSION)
        BotToolRun.objects.filter(pk=old.pk).update(
            created_at=dj_timezone.now() - timedelta(days=15))
        self.assertEqual(tasks.prune_tool_runs(dry_run=True)["deleted"], 1)
        self.assertEqual(BotToolRun.objects.count(), 1)
        self.assertEqual(tasks.prune_tool_runs()["deleted"], 1)
        self.assertEqual(BotToolRun.objects.count(), 0)

    def test_prune_rejects_non_positive_days(self):
        """保留期给 0 直接报错,不静默清空。"""
        with self.assertRaises(ValueError):
            tools.prune(days=0)

    def test_account_deletion_cascades_tool_run(self):
        """注销(删账号 → 删绑定 → 删轮次)级联清理 BotToolRun。"""
        BotToolRun.objects.create(turn=self.turn, step=1, tool_name="date_diff",
                                  tool_version="1", policy_version=tools.POLICY_VERSION)
        self.user.delete()
        self.assertEqual(BotToolRun.objects.count(), 0)

    def test_unique_constraint_separates_steps(self):
        """同一轮的不同步骤号互不冲突。"""
        BotToolRun.objects.create(turn=self.turn, step=1, tool_name="date_diff",
                                  tool_version="1", policy_version=tools.POLICY_VERSION)
        BotToolRun.objects.create(turn=self.turn, step=2, tool_name="date_diff",
                                  tool_version="1", policy_version=tools.POLICY_VERSION)
        self.assertEqual(BotToolRun.objects.filter(turn=self.turn).count(), 2)


@override_settings(BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class ToolRespondIntegrationTests(_ToolCase):
    """端到端:``tasks._respond`` 走通工具路径并发出最终答复。"""

    def test_respond_sends_tool_assisted_answer(self):
        """工具算完后模型组织答复,任务正常发送 `sent`。"""
        executor, calls = _counted({"days": 19})
        sim = llm.SimulatedModel(
            _chat_result(tool_calls=[_tool_call()]),
            '{"bubbles": ["相差 19 天。"], "mood": 4}')
        sent = []
        with _replace_executor(executor), \
                patch("im.tasks.send_text_to_user_now_with_id",
                      side_effect=lambda *a, **k: (sent.append(a[2]) or (True, 9001))), \
                patch("im.tasks.typing_now", return_value=True), \
                patch("im.tasks.mark_read_now", return_value=True), \
                patch("bot.tasks._sleep"), \
                patch("bot.tasks._schedule_memory"), \
                patch("bot.llm.chat_complete", side_effect=sim):
            outcome = tasks._respond(self.binding, self.turn)
        self.assertEqual(outcome, "sent")
        self.assertEqual(len(calls), 1)
        self.assertIn("相差 19 天", "\n".join(sent))
        self.assertEqual(BotToolRun.objects.get(turn=self.turn, step=1).status,
                         BotToolRun.Status.SUCCEEDED)

    def test_send_retry_reuses_filtered_text_without_rerunning_tool(self):
        """发送失败重试复用已过滤正文:不再花模型调用,也绝不重跑工具。"""
        self.turn.status = BotTurn.Status.FAILED
        self.turn.bot_text = "相差 19 天。"
        self.turn.save(update_fields=["status", "bot_text"])
        BotToolRun.objects.create(turn=self.turn, step=1, tool_name="date_diff",
                                  tool_version="1", policy_version=tools.POLICY_VERSION,
                                  status=BotToolRun.Status.SUCCEEDED)
        executor, calls = _counted({"days": 19})
        sent = []
        with _replace_executor(executor), \
                patch("im.tasks.send_text_to_user_now_with_id",
                      side_effect=lambda *a, **k: (sent.append(a[2]) or (True, 9002))), \
                patch("im.tasks.typing_now", return_value=True), \
                patch("im.tasks.mark_read_now", return_value=True), \
                patch("bot.tasks._sleep"), \
                patch("bot.tasks._schedule_memory"), \
                patch("bot.llm.chat_complete") as model:
            outcome = tasks._respond(self.binding, self.turn)
        self.assertEqual(outcome, "sent")
        self.assertIn("相差 19 天", "\n".join(sent))
        model.assert_not_called()
        self.assertEqual(len(calls), 0)
        self.assertEqual(BotToolRun.objects.filter(turn=self.turn).count(), 1)
