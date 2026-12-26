"""方案 C 复合任务(产品帮助 + 日期差)测试:本地路由、隔离、汇合、预算与分项失败口径。"""

import dataclasses
import time
from datetime import datetime, timezone as dt_timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from langchain_core.messages import AIMessage, ToolMessage

from accounts.models import User

from . import knowledge, safety
from .agent import compound as compound_rules
from .agent import tools as agent_tools
from .agent.graph import build_graph, run_turn
from .agent.nodes import compound as compound_nodes
from .agent.state import TurnBudget
from .agent.tools import date_diff as date_diff_module
from .models import (BotBinding, BotInstance, BotModelConfig, BotPersona, BotSession,
                     BotToolRun, BotTurn)

SECRET = "unit-test-compound-key-0123456789abcdef"
HELP_Q = "关闭记忆会删聊天记录吗"
COMPOUND_TEXT = "关闭记忆会删聊天记录吗？顺便算下 2026-12-24 到 2027-01-01 差几天。"
HELP_CONTENT = "关闭记忆后聊天记录仍然保留。"
HELP_ANSWER = '{"bubbles": ["关闭记忆不会删除聊天记录。"], "mood": 4, "source_ids": ["1"]}'
DATE_ANSWER = "从 2026 年 12 月 24 日到 2027 年 1 月 1 日，相差 8 天。"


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
        user=User.objects.create_user(phone=f"bot-cm-{user.pk:04d}-{tag}"),
        persona=_persona(), display_name=f"林夏-{user.pk}-{tag}", city="绍兴",
        occupation="插画师",
    )
    return BotBinding.objects.create(user=user, instance=instance, agent_enabled=True)


def _config(tools_verified=True):
    """建一条模型配置(测试里模型被注入,配置只提供开关)。"""
    return BotModelConfig.objects.create(
        chat_base_url="https://api.example.com/v1", chat_model="fake-model",
        is_default=True, tools_verified=tools_verified)


def _tool_call(arguments=None, call_id="call_c1"):
    """构造一条 LangChain ``AIMessage.tool_calls`` 形状的调用。"""
    return {"name": "date_diff",
            "args": arguments if arguments is not None else {
                "start": "2026-12-24", "end": "2027-01-01"},
            "id": call_id, "type": "tool_call"}


def _ai_tool_message(tool_calls):
    """构造一条带 ``tool_calls`` 的 ``AIMessage``。"""
    return AIMessage(content="", tool_calls=list(tool_calls),
                     usage_metadata={"input_tokens": 10, "output_tokens": 5,
                                     "total_tokens": 15})


def _evidence_retrieval(text=HELP_CONTENT, *, version_key="v1"):
    """构造一条有证据的帮助检索结果(短编号 ``1``)。"""
    chunks = [knowledge.EvidenceChunk(
        short_id="1", chunk_id=101, article_id=7, slug="memory-settings",
        title="记忆设置", version=1, seq=1, section_path="关闭与清空",
        content=text, content_digest="digest-1", score=0.9,
        citation=knowledge._citation_for("记忆设置", "关闭与清空"))]
    return knowledge.Retrieval(kind=knowledge.KIND_EVIDENCE, query="记忆设置关闭清空",
                               version_key=version_key, chunks=chunks, elapsed_ms=1)


class FakeToolChatModel:
    """支持 ``bind_tools`` 的假 LangChain 模型:按脚本返回文本或原生工具调用。"""

    def __init__(self, *responses, on_call=None):
        """构造假模型。

        参数说明:
            responses: 依次返回的文本或 ``AIMessage``;用完后重复最后一条。
            on_call: 每次调用前的回调 ``on_call(index, model)``。

        返回参数:
            无返回值(构造函数)。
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
        """返回一条 ``AIMessage`` 并记录收到的消息。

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


class FakeKnowledge:
    """可控的假知识模块(实现复合路径用到的知识领域接口)。"""

    def __init__(self, retrieval, *, version_key="v1"):
        """记下固定检索结果与版本指纹。

        参数说明:
            retrieval: ``retrieve`` 每次都返回的 ``Retrieval``。
            version_key: ``current_version_key`` 的返回值。
        """
        self.KIND_CHAT = knowledge.KIND_CHAT
        self.KIND_NO_EVIDENCE = knowledge.KIND_NO_EVIDENCE
        self.KIND_EVIDENCE = knowledge.KIND_EVIDENCE
        self.Retrieval = knowledge.Retrieval
        self.retrieval = retrieval
        self.version_key = version_key
        self.valid = True
        self.queries = []
        self.retrieve_count = 0

    def retrieve(self, text):
        """记录查询并返回固定检索结果。

        参数说明:
            text: 检索查询文本。

        返回参数:
            固定的 ``Retrieval``。
        """
        self.retrieve_count += 1
        self.queries.append(str(text))
        return self.retrieval

    def fallback_reply(self, reason=""):
        """转调真实固定提示映射。

        参数说明:
            reason: 原因短码。

        返回参数:
            一条固定提示文本。
        """
        return knowledge.fallback_reply(reason)

    def valid_sources(self, retrieval, ids):
        """转调真实编号校验。

        参数说明:
            retrieval: 本轮检索结果。
            ids: 模型给的编号列表。

        返回参数:
            校验通过的 ``EvidenceChunk`` 列表。
        """
        return knowledge.valid_sources(retrieval, ids)

    def attach_citations(self, bubbles, chunks):
        """转调真实引用拼接。

        参数说明:
            bubbles: 模型给出的气泡。
            chunks: 校验过的片段。

        返回参数:
            拼好引用的气泡列表。
        """
        return knowledge.attach_citations(bubbles, chunks)

    def contains_url(self, text):
        """转调真实网址判定。

        参数说明:
            text: 待判定文本。

        返回参数:
            True 表示出现网址。
        """
        return knowledge.contains_url(text)

    def evidence_still_valid(self, retrieval):
        """按可控开关返回证据是否仍有效。

        参数说明:
            retrieval: 本轮检索结果。

        返回参数:
            True 表示证据仍有效。
        """
        return self.valid

    def current_version_key(self):
        """返回当前版本指纹。"""
        return self.version_key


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
        value = {"days": 8, "start": "2026-12-24", "end": "2027-01-01"}
        value.update(result or {})
        return value

    return executor, calls


def _replace_spec(name="date_diff", **changes):
    """把登记表里某个工具替换成替身(只在本测试内生效)。"""
    spec = agent_tools.get_tool(name)
    return patch.dict(agent_tools.TOOLS, {name: dataclasses.replace(spec, **changes)})


class CompoundRouterTests(TestCase):
    """本地路由:正例保留原文区间,连接词变体命中;反例一律不拆。"""

    def test_router_positive_example_keeps_original_spans(self):
        """白名单示例句 → help_and_date,两个区间都能在原文里定位。"""
        matched = compound_rules.route(COMPOUND_TEXT)
        self.assertIsNotNone(matched)
        self.assertEqual(matched["route"], "help_and_date")
        self.assertEqual(matched["order"], ["help", "date"])
        h0, h1 = matched["help_span"]
        d0, d1 = matched["date_span"]
        self.assertEqual(COMPOUND_TEXT[h0:h1], matched["help_clause"])
        self.assertEqual(COMPOUND_TEXT[d0:d1], matched["date_clause"])
        self.assertTrue(matched["help_clause"].startswith("关闭记忆"))
        self.assertIn("2026-12-24", matched["date_clause"])
        self.assertEqual(matched["user_text"], COMPOUND_TEXT)

    def test_router_connectives_variants(self):
        """连接词变体(另外 / 还有 / 再帮我)都命中。"""
        cases = (
            "关闭记忆会删聊天记录吗？另外，2026-12-24 到 2027-01-01 差几天？",
            "关闭记忆会删聊天记录吗，还有 2026-12-24 到 2027-01-01 差几天？",
            "关闭记忆会删聊天记录吗？再帮我算下 2026-12-24 到 2027-01-01 差几天。",
        )
        for text in cases:
            matched = compound_rules.route(text)
            self.assertIsNotNone(matched, text)
            self.assertEqual(matched["route"], "help_and_date", text)
            self.assertEqual(matched["order"], ["help", "date"], text)

    def test_router_keeps_reverse_question_order(self):
        """日期问句在前、帮助问句在后:order 按原问题顺序记录。"""
        text = "2026-12-24 到 2027-01-01 差几天？顺便问下关闭记忆会删聊天记录吗。"
        matched = compound_rules.route(text)
        self.assertIsNotNone(matched)
        self.assertEqual(matched["order"], ["date", "help"])

    def test_router_accepts_two_independent_clauses_by_comma(self):
        """两个独立子句用逗号分开(无连接词)也命中;连接词句可省问法。"""
        cases = (
            "关闭记忆会删聊天记录吗，2026-12-24 到 2027-01-01 差几天？",
            "关闭记忆会删聊天记录吗？另外帮我算算 2026-12-24 到 2027-01-01 相差的天数",
        )
        for text in cases:
            matched = compound_rules.route(text)
            self.assertIsNotNone(matched, text)
            self.assertEqual(matched["route"], "help_and_date", text)
            self.assertEqual(matched["order"], ["help", "date"], text)

    def test_router_rejects_product_rule_question(self):
        """「关掉记忆多少天后会自动清空？」是产品规则,不能拆出日期计算。"""
        self.assertIsNone(compound_rules.route("关掉记忆多少天后会自动清空？"))

    def test_router_rejects_account_relative_date(self):
        """「从我注册到今天几天？」缺起始日期,不路由日期工具、不读账号资料。"""
        self.assertIsNone(compound_rules.route("从我注册到今天几天？"))
        self.assertIsNone(compound_rules.route(
            "关闭记忆会删聊天记录吗？另外从我注册到今天几天？"))

    def test_router_rejects_single_intent_chitchat_and_connective_only(self):
        """单项帮助 / 单项日期 / 普通闲聊 / 只有连接词 → 原图。"""
        cases = (
            "2026-12-24 到 2027-01-01 差几天？",
            HELP_Q,
            "今天好累啊",
            "关闭记忆会删聊天记录吗？另外。",
            "关闭记忆会删聊天记录吗？顺便",
        )
        for text in cases:
            self.assertIsNone(compound_rules.route(text), text)

    def test_router_rejects_dependent_clause(self):
        """前后依赖 / 缺必要信息的复合句不路由。"""
        cases = (
            "关闭记忆会删聊天记录吗？如果会的话，2026-12-24 到 2027-01-01 差几天？",
            "关闭记忆后，2026-12-24 到 2027-01-01 差几天？",
        )
        for text in cases:
            self.assertIsNone(compound_rules.route(text), text)


class DateRenderTests(TestCase):
    """日期渲染:服务端确定性、正负方向与 today 时区口径。"""

    def test_render_positive_sample_is_exact(self):
        """合成样例:days=8 → 固定一句。"""
        self.assertEqual(
            compound_rules.render_date_answer("2026-12-24", "2027-01-01", 8), DATE_ANSWER)

    def test_render_negative_days_keeps_sign(self):
        """反向日期:负天数照实写,不取绝对值。"""
        text = compound_rules.render_date_answer("2027-01-01", "2026-12-24", -8)
        self.assertIn("从 2027 年 1 月 1 日到 2026 年 12 月 24 日", text)
        self.assertIn("相差 -8 天", text)

    def test_render_today_uses_tool_timezone(self):
        """``today`` 按 ``BOT_TOOL_TODAY_TIMEZONE`` 解析:同一 UTC 时刻在上海已是第二天。"""
        fixed = datetime(2026, 12, 24, 17, 30, tzinfo=dt_timezone.utc)
        with patch.object(date_diff_module, "_utcnow", return_value=fixed):
            item = compound_rules.date_ok_from_tool(
                {"start": "2026-12-24", "end": "today"}, {"days": 1})
        self.assertEqual(item["end"], "2026-12-25")
        self.assertEqual(
            item["bubbles"],
            ["从 2026 年 12 月 24 日到 2026 年 12 月 25 日，相差 1 天。"])

    def test_render_missing_year_uses_tool_resolution(self):
        """缺年份参数(结果里没有 start / end 时):按同一口径解析后再渲染。"""
        fixed = datetime(2026, 12, 26, 4, 0, tzinfo=dt_timezone.utc)
        with patch.object(date_diff_module, "_utcnow", return_value=fixed):
            item = compound_rules.date_ok_from_tool(
                {"start": "today", "end": "05-20"}, {"days": 145})
        self.assertEqual(item["start"], "2026-12-26")
        self.assertEqual(item["end"], "2027-05-20")
        self.assertEqual(
            item["bubbles"],
            ["从 2026 年 12 月 26 日到 2027 年 5 月 20 日，相差 145 天。"])


class DateClauseRuleTests(TestCase):
    """日期子句澄清判据:缺年份不再澄清,缺顺序线索 / 日期不足两个仍澄清。"""

    def test_missing_year_is_not_a_clarification_reason(self):
        """「今天到 5 月 20 日还差几天」缺年份:不澄清(交给 date_diff 按今天解析)。"""
        self.assertFalse(compound_rules.date_clause_needs_clarification("今天到5月20日还差几天"))

    def test_missing_order_cue_still_clarifies(self):
        """缺「到 / 至」顺序线索:仍要求澄清。"""
        self.assertTrue(compound_rules.date_clause_needs_clarification("5月20日和今天差几天"))

    def test_fewer_than_two_dates_still_clarifies(self):
        """日期不足两个:仍要求澄清。"""
        self.assertTrue(compound_rules.date_clause_needs_clarification("到今天差几天"))


class CompoundGatewayTests(TestCase):
    """日期子任务专用场景与「整句 + 日期子句」双重网关校验。"""

    def test_date_subtask_scenario_is_registered_for_date_diff(self):
        """专用场景短码不是 chat;只给 date_diff,普通 chat 行为不变。"""
        self.assertNotEqual(agent_tools.SCENARIO_DATE_SUBTASK, agent_tools.SCENARIO_CHAT)
        spec = agent_tools.get_tool("date_diff")
        self.assertIn(agent_tools.SCENARIO_DATE_SUBTASK, spec.scenarios)
        self.assertIn(agent_tools.SCENARIO_CHAT, spec.scenarios)
        self.assertEqual(
            [tool.name for tool in agent_tools.visible_tools(
                agent_tools.SCENARIO_DATE_SUBTASK)], ["date_diff"])

    def test_clause_check_rejects_date_borrowed_from_help_clause(self):
        """整句里有日期也不够:参数还要匹配已验证的日期子句。"""
        text = ("2025年3月3日 关闭记忆会删聊天记录吗？"
                "顺便算下 2026-12-24 到 2027-01-01 差几天。")
        clause = "顺便算下 2026-12-24 到 2027-01-01 差几天。"
        args = {"start": "2025-03-03", "end": "2027-01-01"}
        full = agent_tools.validate("date_diff", args, user_text=text,
                                    scenario=agent_tools.SCENARIO_CHAT)
        self.assertTrue(full.ok)
        checked = agent_tools.validate(
            "date_diff", args, user_text=text,
            scenario=agent_tools.SCENARIO_DATE_SUBTASK, clause_text=clause)
        self.assertFalse(checked.ok)
        self.assertEqual(checked.error_category, agent_tools.ERR_AMBIGUOUS_DATE)

    def test_clause_check_accepts_grounded_clause_dates(self):
        """参数两个日期都出自日期子句 → 通过。"""
        checked = agent_tools.validate(
            "date_diff", {"start": "2026-12-24", "end": "2027-01-01"},
            user_text=COMPOUND_TEXT, scenario=agent_tools.SCENARIO_DATE_SUBTASK,
            clause_text="顺便算下 2026-12-24 到 2027-01-01 差几天。")
        self.assertTrue(checked.ok)

    def test_clause_check_rejects_unclear_endpoint_order(self):
        """端点顺序不明(没有「到 / 至」):拒绝执行,不猜值。"""
        clause = "2026-12-24 和 2027-01-01 差几天"
        checked = agent_tools.validate(
            "date_diff", {"start": "2026-12-24", "end": "2027-01-01"},
            user_text=f"{HELP_Q}？{clause}", scenario=agent_tools.SCENARIO_DATE_SUBTASK,
            clause_text=clause)
        self.assertFalse(checked.ok)
        self.assertEqual(checked.error_category, agent_tools.ERR_AMBIGUOUS_DATE)

    def test_clause_check_rejects_missing_year_without_order_cue(self):
        """无年份 + 缺「到 / 至」顺序线索:仍判 ambiguous_date,不执行(缺年份本身不再是理由)。"""
        clause = "5月20日 和 今天 差几天"
        checked = agent_tools.validate(
            "date_diff", {"start": "05-20", "end": "today"},
            user_text=f"{HELP_Q}？{clause}", scenario=agent_tools.SCENARIO_DATE_SUBTASK,
            clause_text=clause)
        self.assertFalse(checked.ok)
        self.assertEqual(checked.error_category, agent_tools.ERR_AMBIGUOUS_DATE)


@override_settings(BOT_AGENT_ENABLED=True, BOT_COMPOUND_TASKS=True, BOT_SECRET_KEY=SECRET,
                   BOT_ENABLED=True)
class CompoundFlowTests(TestCase):
    """图内复合回路:隔离、确定性汇合、预算共享与各分项失败口径。"""

    def setUp(self):
        """建用户、绑定、模型配置、会话与默认假知识模块。"""
        cache.clear()
        self.user = User.objects.create_user(phone="13900007001")
        self.binding = _binding(self.user)
        self.config = _config(tools_verified=True)
        self.session = BotSession.objects.create(binding=self.binding, seq=1,
                                                 summary="上次聊过养猫")
        self.knowledge_module = FakeKnowledge(_evidence_retrieval())
        self.msg_id = 97000
        self.turn = None

    def _turn(self, text=COMPOUND_TEXT):
        """建一条待生成轮次(快照取绑定当前版本)。"""
        self.msg_id += 1
        return BotTurn.objects.create(
            binding=self.binding, session=self.session, user_msg_id=self.msg_id,
            user_text=text, status=BotTurn.Status.PENDING,
            memory_revision=int(self.binding.memory_revision or 0))

    def _memory(self, binding, query):
        """固定记忆上下文:画像 + 一条私人记忆(用来断言日期子任务隔离)。"""
        return SimpleNamespace(card={"name": "小满"}, memories=["她喜欢喝乌龙茶"],
                               degraded=False, scoped_topics=())

    def _run(self, model, *, text=COMPOUND_TEXT, budget=None, config=None,
             knowledge_module=None):
        """用假模型 / 假知识跑一轮 ``run_turn``。"""
        self.turn = self._turn(text)
        module = knowledge_module or self.knowledge_module
        return run_turn(self.binding, self.turn, config=config or self.config,
                        budget=budget or TurnBudget.for_binding(self.binding),
                        model=model, retriever=module.retrieve, memory_fn=self._memory,
                        knowledge_module=module)

    def test_happy_path_merges_help_and_date_in_order(self):
        """日期工具成功 + 帮助有引用 → 按原顺序汇合:帮助句、引用、日期句。"""
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]), HELP_ANSWER)
        result = self._run(model)
        self.assertEqual(result.status, "final")
        self.assertEqual(model.calls, 2)
        self.assertEqual(result.bubbles[0], "关闭记忆不会删除聊天记录。")
        self.assertTrue(result.bubbles[1].startswith("依据《记忆设置》"))
        self.assertEqual(result.bubbles[2], DATE_ANSWER)
        self.assertTrue(result.sources)
        self.assertEqual(result.knowledge_version, "v1")
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.SUCCEEDED)
        self.assertEqual(row.tool_name, "date_diff")
        self.assertEqual(result.stats["compound_route"], "help_and_date")
        self.assertEqual(result.stats["compound_help"], "supported")
        self.assertEqual(result.stats["compound_date"], "ok")

    def test_date_subtask_messages_are_isolated(self):
        """日期子任务消息里无帮助片段 / 记忆 / 摘要 / 画像;工具只在这里出现。"""
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]), HELP_ANSWER)
        self._run(model)
        date_joined = "\n".join(str(getattr(item, "content", "")) for item in model.messages[0])
        self.assertIn("【日期子任务】", date_joined)
        self.assertIn("2026-12-24", date_joined)
        self.assertIn("Asia/Shanghai", date_joined)
        self.assertNotIn(HELP_CONTENT, date_joined)
        self.assertNotIn(HELP_Q, date_joined)
        self.assertNotIn("乌龙茶", date_joined)
        self.assertNotIn("上次聊过养猫", date_joined)
        self.assertNotIn("小满", date_joined)
        self.assertNotIn("【帮助资料】", date_joined)
        self.assertEqual(model.bound_tools[0], ["date_diff"])
        self.assertFalse([item for item in model.messages[0]
                          if isinstance(item, ToolMessage)])

    def test_help_subtask_messages_have_no_tools_or_tool_exchange(self):
        """帮助子任务消息数组不带工具定义 / 工具调用消息 / 结果。"""
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]), HELP_ANSWER)
        self._run(model)
        help_messages = model.messages[1]
        help_joined = "\n".join(str(getattr(item, "content", "")) for item in help_messages)
        self.assertIn("【帮助资料】", help_joined)
        self.assertIn(HELP_CONTENT, help_joined)
        self.assertIn("【帮助子任务】", help_joined)
        self.assertNotIn("【日期子任务】", help_joined)
        self.assertFalse([item for item in help_messages if isinstance(item, ToolMessage)])
        self.assertFalse([item for item in help_messages
                          if getattr(item, "tool_calls", None)])
        self.assertEqual(len(model.bound_tools), 1)

    def test_date_subtask_uses_dedicated_scenario_not_chat(self):
        """日期子任务拼装用专用场景短码,禁止把它标成 chat 绕过限制。"""
        self.turn = self._turn()
        state = {"binding_id": self.binding.pk, "turn_id": self.turn.pk,
                 "compound": compound_rules.route(COMPOUND_TEXT)}
        out = compound_nodes.date_compose(state)
        self.assertEqual(out["route"], "call_model")
        self.assertEqual(out["scenario"], agent_tools.SCENARIO_DATE_SUBTASK)
        self.assertNotEqual(out["scenario"], agent_tools.SCENARIO_CHAT)
        self.assertEqual([tool.name for tool in out["tool_defs"]], ["date_diff"])

    def test_help_no_evidence_keeps_date_answer_without_citation(self):
        """帮助无证据 + 日期正确:帮助项固定提示,日期答案保留且不附出处。"""
        module = FakeKnowledge(knowledge.Retrieval(kind=knowledge.KIND_NO_EVIDENCE,
                                                   reason="irrelevant"))
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]))
        result = self._run(model, knowledge_module=module)
        self.assertEqual(result.status, "final")
        self.assertEqual(model.calls, 1)
        self.assertEqual(result.bubbles[0], knowledge.fallback_reply("irrelevant"))
        self.assertEqual(result.bubbles[1], DATE_ANSWER)
        self.assertNotIn("依据《", "\n".join(result.bubbles[1:]))
        self.assertEqual(result.sources, [])
        self.assertEqual(result.knowledge_version, "")

    def test_help_no_evidence_does_not_short_circuit_compound(self):
        """复合路径里帮助无证据不能短路整轮:日期工具照常执行。"""
        module = FakeKnowledge(knowledge.Retrieval(kind=knowledge.KIND_NO_EVIDENCE,
                                                   reason="irrelevant"))
        executor, calls = _counted({"days": 8})
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]))
        with _replace_spec(executor=executor):
            result = self._run(model, knowledge_module=module)
        self.assertEqual(len(calls), 1)
        self.assertIn(DATE_ANSWER, result.bubbles)

    def test_date_missing_year_is_resolved_by_tool_and_executed(self):
        """日期缺年份 + 帮助有效:不再追问,按今天解析后执行 1 次,帮助照答。"""
        text = "关闭记忆会删聊天记录吗？顺便算下今天到5月20日还差几天。"
        fixed = datetime(2026, 12, 26, 4, 0, tzinfo=dt_timezone.utc)
        model = FakeToolChatModel(
            _ai_tool_message([_tool_call({"start": "today", "end": "05-20"})]), HELP_ANSWER)
        with patch.object(date_diff_module, "_utcnow", return_value=fixed):
            result = self._run(model, text=text)
        self.assertEqual(model.calls, 2)
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.SUCCEEDED)
        self.assertEqual(row.tool_version, "2")
        self.assertEqual(result.bubbles[0], "关闭记忆不会删除聊天记录。")
        self.assertIn("从 2026 年 12 月 26 日到 2027 年 5 月 20 日，相差 145 天。", result.bubbles)
        self.assertNotIn(agent_tools.FALLBACK_AMBIGUOUS, result.bubbles)

    def test_date_missing_year_inherits_year_from_clause(self):
        """日期子句里有 4 位年份:缺年份的 05-20 沿用该年(2027),不按今天推。"""
        text = "关闭记忆会删聊天记录吗？顺便算下 2027年5月1日到5月20日差几天。"
        model = FakeToolChatModel(
            _ai_tool_message([_tool_call({"start": "2027-05-01", "end": "05-20"})]),
            HELP_ANSWER)
        result = self._run(model, text=text)
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.SUCCEEDED)
        self.assertIn("从 2027 年 5 月 1 日到 2027 年 5 月 20 日，相差 19 天。", result.bubbles)

    def test_date_missing_year_model_guess_is_rejected_by_gateway(self):
        """模型硬猜年份:网关判 ambiguous_date,执行 0 次,帮助回答保留。"""
        text = "关闭记忆会删聊天记录吗？顺便算下 5月20日到今天差几天。"
        executor, calls = _counted({"days": 8})
        model = FakeToolChatModel(
            _ai_tool_message([_tool_call({"start": "today", "end": "2027-05-20"})]),
            HELP_ANSWER)
        with _replace_spec(executor=executor):
            result = self._run(model, text=text)
        self.assertEqual(len(calls), 0)
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.REJECTED)
        self.assertEqual(row.error_category, agent_tools.ERR_AMBIGUOUS_DATE)
        self.assertIn(agent_tools.FALLBACK_AMBIGUOUS, result.bubbles)
        self.assertEqual(result.bubbles[0], "关闭记忆不会删除聊天记录。")

    def test_tool_unverified_keeps_help_answer(self):
        """模型未验证工具能力:日期项不可用,合格证据时保留帮助回答。"""
        config = _config(tools_verified=False)
        model = FakeToolChatModel(HELP_ANSWER)
        result = self._run(model, config=config)
        self.assertEqual(model.calls, 1)
        self.assertEqual(model.bound_tools, [])
        self.assertEqual(BotToolRun.objects.count(), 0)
        self.assertEqual(result.bubbles[0], "关闭记忆不会删除聊天记录。")
        self.assertIn(agent_tools.FALLBACK_NOT_COMPUTED, result.bubbles)
        self.assertNotIn(DATE_ANSWER, "\n".join(result.bubbles))

    def test_tool_timeout_gives_no_guessed_days_and_keeps_help(self):
        """工具超时:不输出猜测天数,帮助回答保留。"""
        executor, calls = _counted({"days": 8}, delay=0.05)
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]), HELP_ANSWER)
        with self.settings(BOT_TOOL_TIMEOUT_SECONDS=0.01), \
                _replace_spec(executor=executor, timeout_seconds=0.01):
            result = self._run(model)
        self.assertEqual(len(calls), 1)
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.TIMEOUT)
        self.assertIn(agent_tools.FALLBACK_NOT_COMPUTED, result.bubbles)
        self.assertEqual(result.bubbles[0], "关闭记忆不会删除聊天记录。")
        self.assertNotIn(DATE_ANSWER, "\n".join(result.bubbles))

    def test_tool_rejection_keeps_help_answer(self):
        """网关拒绝(参数借用帮助子句的日期):不猜天数,帮助回答保留。"""
        text = ("2025年3月3日 关闭记忆会删聊天记录吗？"
                "顺便算下 2026-12-24 到 2027-01-01 差几天。")
        executor, calls = _counted({"days": 8})
        model = FakeToolChatModel(
            _ai_tool_message([_tool_call({"start": "2025-03-03", "end": "2027-01-01"})]),
            HELP_ANSWER)
        with _replace_spec(executor=executor):
            result = self._run(model, text=text)
        self.assertEqual(len(calls), 0)
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        self.assertEqual(row.status, BotToolRun.Status.REJECTED)
        self.assertIn(agent_tools.FALLBACK_AMBIGUOUS, result.bubbles)
        self.assertEqual(result.bubbles[0], "关闭记忆不会删除聊天记录。")

    def test_budget_is_shared_and_meta_correction_never_calls_third_time(self):
        """复合路径最多 2 次模型请求;帮助自曝命中不再发第三次,保留日期项。"""
        budget = TurnBudget.for_binding(self.binding)
        meta_reply = '{"bubbles": ["作为一个AI我没有感情"], "mood": 4, "source_ids": ["1"]}'
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]), meta_reply)
        result = self._run(model, budget=budget)
        self.assertEqual(model.calls, 2)
        self.assertEqual(budget.model_calls, 2)
        self.assertEqual(result.bubbles[0], safety.SAFE_FALLBACK)
        self.assertIn(DATE_ANSWER, result.bubbles)
        self.assertFalse(result.meta_hit)

    def test_compound_budget_exhausted_skips_help_model_call(self):
        """预算只够日期子任务时:帮助项给固定提示,不再发起第二次模型请求。"""
        budget = TurnBudget.for_binding(self.binding)
        budget.max_model_calls = 1
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]), HELP_ANSWER)
        result = self._run(model, budget=budget)
        self.assertEqual(model.calls, 1)
        self.assertEqual(budget.model_calls, 1)
        self.assertIn(knowledge.fallback_reply(""), result.bubbles)
        self.assertIn(DATE_ANSWER, result.bubbles)

    def test_knowledge_version_change_requeries_without_tool_rerun(self):
        """知识版本变化:丢弃失效帮助并重查(预算允许),工具只执行一行。"""
        budget = TurnBudget.for_binding(self.binding)
        budget.max_model_calls = 3
        module = self.knowledge_module

        def on_call(index, _model):
            """第一次帮助回答后让证据失效,重查那次恢复有效。"""
            if index == 1:
                module.valid = False
            elif index == 2:
                module.valid = True

        model = FakeToolChatModel(_ai_tool_message([_tool_call()]), HELP_ANSWER,
                                  HELP_ANSWER, on_call=on_call)
        result = self._run(model, budget=budget)
        self.assertEqual(model.calls, 3)
        self.assertEqual(module.retrieve_count, 2)
        self.assertEqual(BotToolRun.objects.filter(turn=self.turn).count(), 1)
        self.assertEqual(result.bubbles[0], "关闭记忆不会删除聊天记录。")
        self.assertIn("依据《记忆设置》", "\n".join(result.bubbles))
        self.assertIn(DATE_ANSWER, result.bubbles)

    def test_knowledge_version_change_without_budget_drops_help_keeps_date(self):
        """知识版本变化但预算不足:丢弃失效帮助与引用,日期项保留,工具不再执行。"""
        module = self.knowledge_module

        def on_call(index, _model):
            """帮助回答返回前让证据失效(默认预算 2 次已用尽)。"""
            if index == 1:
                module.valid = False

        model = FakeToolChatModel(_ai_tool_message([_tool_call()]), HELP_ANSWER,
                                  on_call=on_call)
        result = self._run(model)
        self.assertEqual(model.calls, 2)
        self.assertEqual(BotToolRun.objects.filter(turn=self.turn).count(), 1)
        self.assertIn(knowledge.fallback_reply("stale"), result.bubbles)
        self.assertNotIn("依据《", "\n".join(result.bubbles))
        self.assertIn(DATE_ANSWER, result.bubbles)
        self.assertEqual(result.knowledge_version, "")

    def test_unbind_before_commit_goes_stale_without_partial_result(self):
        """解绑后走原 commit_check:整轮 stale,不发送部分结果。"""

        def on_call(index, _model):
            """帮助模型调用前关闭绑定。"""
            if index == 1:
                BotBinding.objects.filter(pk=self.binding.pk).update(
                    status=BotBinding.Status.CLOSED)

        model = FakeToolChatModel(_ai_tool_message([_tool_call()]), HELP_ANSWER,
                                  on_call=on_call)
        result = self._run(model)
        self.assertEqual(result.status, "stale")
        self.assertEqual(result.skip_reason, "unbound")
        self.assertEqual(result.bubbles, [])

    def test_memory_revision_change_discards_partial_result(self):
        """记忆版本变化:丢弃旧候选,整轮 stale,不发日期项或帮助项。"""

        def on_call(index, _model):
            """帮助模型调用前把记忆版本加一。"""
            if index == 1:
                BotBinding.objects.filter(pk=self.binding.pk).update(
                    memory_revision=int(self.binding.memory_revision or 0) + 1)

        model = FakeToolChatModel(_ai_tool_message([_tool_call()]), HELP_ANSWER,
                                  on_call=on_call)
        result = self._run(model)
        self.assertEqual(result.status, "stale")
        self.assertEqual(result.skip_reason, "memory_changed")
        self.assertEqual(result.bubbles, [])

    def test_duplicate_delivery_does_not_reexecute_tool(self):
        """同一 (turn, step) 已有认领行:不再执行,日期项给兜底,帮助照常。"""
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]), HELP_ANSWER)
        turn = self._turn()
        self.turn = turn
        BotToolRun.objects.create(
            turn=turn, step=1, tool_name="date_diff", tool_version="1",
            policy_version=agent_tools.POLICY_VERSION, status=BotToolRun.Status.RUNNING)
        executor, calls = _counted({"days": 8})
        module = self.knowledge_module
        with _replace_spec(executor=executor):
            result = run_turn(self.binding, turn, config=self.config,
                              budget=TurnBudget.for_binding(self.binding), model=model,
                              retriever=module.retrieve, memory_fn=self._memory,
                              knowledge_module=module)
        self.assertEqual(len(calls), 0)
        self.assertEqual(BotToolRun.objects.filter(turn=turn).count(), 1)
        self.assertEqual(BotToolRun.objects.get(turn=turn, step=1).status,
                         BotToolRun.Status.RUNNING)
        self.assertIn(agent_tools.FALLBACK_NOT_COMPUTED, result.bubbles)
        self.assertEqual(result.bubbles[0], "关闭记忆不会删除聊天记录。")

    def test_today_date_answer_uses_tool_timezone(self):
        """有工具成功时,today 的渲染沿用工具时区口径。"""
        text = "关闭记忆会删聊天记录吗？顺便算下 2026-12-24 到今天差几天。"
        fixed = datetime(2026, 12, 24, 17, 30, tzinfo=dt_timezone.utc)
        model = FakeToolChatModel(
            _ai_tool_message([_tool_call({"start": "2026-12-24", "end": "today"})]),
            HELP_ANSWER)
        with patch.object(date_diff_module, "_utcnow", return_value=fixed):
            result = self._run(model, text=text)
        self.assertIn(
            "从 2026 年 12 月 24 日到 2026 年 12 月 25 日，相差 1 天。", result.bubbles)

    def test_logs_hold_no_clauses_dates_help_or_memory(self):
        """日志只留路由枚举 / 原因码:不出现提示全文、日期参数、检索原文与私人记忆。"""
        model = FakeToolChatModel(_ai_tool_message([_tool_call()]), HELP_ANSWER)
        with self.assertLogs("bot", level="INFO") as logs:
            self._run(model)
        joined = "\n".join(logs.output)
        self.assertNotIn("2026-12-24", joined)
        self.assertNotIn("2027-01-01", joined)
        self.assertNotIn(HELP_CONTENT, joined)
        self.assertNotIn(HELP_Q, joined)
        self.assertNotIn("乌龙茶", joined)
        self.assertIn("help_and_date", joined)
        row = BotToolRun.objects.get(turn=self.turn, step=1)
        row_values = " ".join(str(getattr(row, name, "")) for name in (
            "tool_name", "tool_version", "policy_version", "status", "error_category"))
        self.assertNotIn("2026-12-24", row_values)
        self.assertNotIn("2027-01-01", row_values)
        field_names = {field.name for field in BotToolRun._meta.get_fields()}
        self.assertFalse({"arguments", "args", "result", "output", "payload"} & field_names)


@override_settings(BOT_AGENT_ENABLED=True, BOT_COMPOUND_TASKS=False, BOT_SECRET_KEY=SECRET,
                   BOT_ENABLED=True)
class CompoundSwitchOffTests(TestCase):
    """开关关闭:与今天所有路径一致(原图检索整句、不给工具、没有复合分项)。"""

    def test_switch_off_runs_original_path(self):
        """``BOT_COMPOUND_TASKS=0`` 时正例句仍走原图:整句检索、1 次模型、无工具。"""
        cache.clear()
        user = User.objects.create_user(phone="13900007002")
        binding = _binding(user)
        config = _config(tools_verified=True)
        session = BotSession.objects.create(binding=binding, seq=1)
        turn = BotTurn.objects.create(
            binding=binding, session=session, user_msg_id=97099, user_text=COMPOUND_TEXT,
            status=BotTurn.Status.PENDING,
            memory_revision=int(binding.memory_revision or 0))
        module = FakeKnowledge(knowledge.Retrieval(
            kind=knowledge.KIND_CHAT, reason="not_product"))
        model = FakeToolChatModel('{"bubbles": ["普通回答"], "mood": 4}')
        result = run_turn(binding, turn, config=config,
                          budget=TurnBudget.for_binding(binding), model=model,
                          retriever=module.retrieve,
                          memory_fn=lambda b, q: SimpleNamespace(
                              card=None, memories=[], degraded=False, scoped_topics=()),
                          knowledge_module=module)
        self.assertEqual(result.status, "final")
        self.assertEqual(model.calls, 1)
        self.assertEqual(model.bound_tools, [["date_diff"]])
        self.assertEqual(module.queries, [COMPOUND_TEXT])
        self.assertEqual(result.bubbles, ["普通回答"])
        self.assertNotIn("compound_route", result.stats)
        normal_joined = "\n".join(
            str(getattr(item, "content", "")) for item in model.messages[0])
        self.assertNotIn("【日期子任务】", normal_joined)
        self.assertNotIn("【帮助子任务】", normal_joined)

    def test_switch_off_keeps_route_tasks_empty(self):
        """开关关闭时本地路由器直接返回空路由(不碰原文)。"""
        state = {"enhanced": True, "turn_id": None}
        with self.settings(BOT_COMPOUND_TASKS=False):
            self.assertEqual(compound_nodes.route_tasks(state)["compound_route"], "")
