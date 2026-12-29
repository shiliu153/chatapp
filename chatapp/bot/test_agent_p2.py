"""工具存储与端到端:``BotToolRun`` 联合唯一 / 保留期清理 / 注销级联,以及任务层走通工具回路。

设计要点:
    1. 工具定义、网关校验与协议解析的用例在 ``test_agent_tools``(Task 6);这里只补
       **存储与任务层**这两块:认领原子性、保留期清理、注销级联与 ``_respond`` 端到端;
    2. 模型用 ``bot.agent.fakes.ScriptedChatModel``(可回 ``AIMessage`` 工具调用);
    3. 执行器用假实现(不真的算日期),断言「执行了几次、落了几行、发了什么」。

文件信息:
    文件名称          bot/test_agent_p2.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-22        shiliu153          搭子扩展 P2:工具登记表 / 网关 / 原生调用用例
    2026-12-22        shiliu153          LangGraph 迁移 Task 9:改测存储与任务层端到端
"""

import dataclasses
from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.db import IntegrityError
from django.test import TestCase, override_settings
from django.utils import timezone as dj_timezone
from langchain_core.messages import AIMessage

from accounts.models import User

from . import memory, services, tasks
from .agent import tools as agent_tools
from .agent.fakes import ScriptedChatModel, all_content
from .agent.graph import run_turn
from .agent.tools import handlers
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


def _binding(user, tag="a", *, agent_enabled=True):
    """给某个用户建一条绑定(默认打开增强灰度)。"""
    instance = BotInstance.objects.create(
        user=User.objects.create_user(phone=f"bot-t2-{user.pk:04d}-{tag}"),
        persona=_persona(), display_name=f"林夏-{user.pk}-{tag}", city="绍兴",
        occupation="插画师",
    )
    return BotBinding.objects.create(user=user, instance=instance, agent_enabled=agent_enabled)


def _config(tools_verified=True):
    """建一条模型配置(测试里模型被注入,配置只提供 tools_verified 等开关)。"""
    config = BotModelConfig.objects.create(
        chat_base_url="https://api.example.com/v1", chat_model="fake-model",
        is_default=True, tools_verified=tools_verified)
    services.record_probe(config.pk, True)
    return config


def _tool_call(name="date_diff", arguments=None, call_id="call_1"):
    """构造一条 LangChain ``AIMessage.tool_calls`` 形状的调用。"""
    return {"name": name,
            "args": arguments if arguments is not None else {
                "start": "2027-05-01", "end": "2027-05-20"},
            "id": call_id, "type": "tool_call"}


def _ai_tool_message(tool_calls):
    """构造一条带 ``tool_calls`` 的 ``AIMessage``。"""
    return AIMessage(content="", tool_calls=list(tool_calls),
                     usage_metadata={"input_tokens": 10, "output_tokens": 5,
                                     "total_tokens": 15})


def _counted(result=None, error=None):
    """返回一个记录调用次数的假执行器与它的调用记录列表(输出带解析后的 start / end)。"""
    calls = []

    def executor(arguments):
        """记录参数并按配置返回 / 抛错。"""
        calls.append(dict(arguments))
        if error is not None:
            raise error
        value = {"days": 19, "start": "2027-05-01", "end": "2027-05-20"}
        value.update(result or {})
        return value

    return executor, calls


@contextmanager
def _replace_executor(executor, name="date_diff"):
    """把数据库工具对应处理器的执行器换成替身(只在本测试内生效)。"""
    row = BotTool.objects.get(name=name)
    handler = handlers.get(row.handler_key)
    handlers._HANDLERS[handler.key] = dataclasses.replace(handler, executor=executor)
    ToolRegistry.reset_cache()
    try:
        yield
    finally:
        handlers._HANDLERS[handler.key] = handler
        ToolRegistry.reset_cache()


class _ToolCase(TestCase):
    """公共初始化:增强全开 + 绑定灰度 + 模型已验证 + 一条待生成轮次。"""

    def setUp(self):
        """建绑定、模型配置与一条待生成轮次。"""
        from .test_memory import FakeEmbeddings

        cache.clear()
        self.store = memory.InMemoryStore()
        memory.set_store(self.store)
        self.addCleanup(memory.set_store, None)
        memory.set_embeddings(FakeEmbeddings())
        self.addCleanup(memory.set_embeddings, None)
        self.user = User.objects.create_user(phone="13900005001")
        self.binding = _binding(self.user)
        self.config = _config()
        self.session = BotSession.objects.create(binding=self.binding, seq=1)
        self.turn = self._turn(DATE_QUESTION, 96001)

    def _turn(self, text, msg_id):
        """建一条待生成轮次。"""
        return BotTurn.objects.create(
            binding=self.binding, session=self.session, user_msg_id=msg_id,
            user_text=text, status=BotTurn.Status.PENDING,
            memory_revision=self.binding.memory_revision)


@override_settings(BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class ToolRunStorageTests(_ToolCase):
    """BotToolRun:联合唯一、登记表字段、保留期清理与注销级联。"""

    def test_claim_is_atomic_by_turn_and_step(self):
        """同一 (turn, step) 第二次认领失败(联合唯一约束)。"""
        first, state = agent_tools.claim_step(self.turn, step=1, tool_name="date_diff",
                                              tool_version="1")
        self.assertEqual(state, "claimed")
        self.assertIsNotNone(first)
        second, state2 = agent_tools.claim_step(self.turn, step=1, tool_name="date_diff",
                                                tool_version="1")
        self.assertIsNone(second)
        self.assertEqual(state2, BotToolRun.Status.RUNNING)
        with self.assertRaises(IntegrityError):
            BotToolRun.objects.create(turn=self.turn, step=1, tool_name="date_diff",
                                      tool_version="1", policy_version=agent_tools.POLICY_VERSION)

    def test_prune_deletes_only_expired_rows(self):
        """保留期外删除、期内保留;dry_run 只统计。"""
        old = BotToolRun.objects.create(turn=self.turn, step=1, tool_name="date_diff",
                                        tool_version="1",
                                        policy_version=agent_tools.POLICY_VERSION)
        BotToolRun.objects.filter(pk=old.pk).update(
            created_at=dj_timezone.now() - timedelta(days=15))
        self.assertEqual(tasks.prune_tool_runs(dry_run=True)["deleted"], 1)
        self.assertEqual(BotToolRun.objects.count(), 1)
        self.assertEqual(tasks.prune_tool_runs()["deleted"], 1)
        self.assertEqual(BotToolRun.objects.count(), 0)

    def test_prune_rejects_non_positive_days(self):
        """保留期给 0 直接报错,不静默清空。"""
        with self.assertRaises(ValueError):
            agent_tools.prune(days=0)

    def test_account_deletion_cascades_tool_run(self):
        """注销(删账号 → 删绑定 → 删轮次)级联清理 BotToolRun。"""
        BotToolRun.objects.create(turn=self.turn, step=1, tool_name="date_diff",
                                  tool_version="1", policy_version=agent_tools.POLICY_VERSION)
        self.user.delete()
        self.assertEqual(BotToolRun.objects.count(), 0)

    def test_unique_constraint_separates_steps(self):
        """同一轮的不同步骤号互不冲突。"""
        BotToolRun.objects.create(turn=self.turn, step=1, tool_name="date_diff",
                                  tool_version="1", policy_version=agent_tools.POLICY_VERSION)
        BotToolRun.objects.create(turn=self.turn, step=2, tool_name="date_diff",
                                  tool_version="1", policy_version=agent_tools.POLICY_VERSION)
        self.assertEqual(BotToolRun.objects.filter(turn=self.turn).count(), 2)


@override_settings(BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class ToolRespondIntegrationTests(_ToolCase):
    """端到端:``tasks._respond`` 走通工具路径并发出最终答复。"""

    def _model(self):
        """两步脚本:先请求工具,再给出最终答复。"""
        return ScriptedChatModel(_ai_tool_message([_tool_call()]),
                                 '{"bubbles": ["相差 19 天。"], "mood": 4}')

    def test_respond_sends_tool_assisted_answer(self):
        """工具算完后模型组织答复,任务正常发送 ``sent``。"""
        executor, calls = _counted({"days": 19})
        model = self._model()
        sent = []
        with _replace_executor(executor), \
                patch("bot.agent.nodes.generation.build_chat_model", return_value=model), \
                patch("im.tasks.send_text_to_user_now_with_id",
                      side_effect=lambda *a, **k: (sent.append(a[2]) or (True, 9001))), \
                patch("im.tasks.typing_now", return_value=True), \
                patch("im.tasks.mark_read_now", return_value=True), \
                patch("bot.tasks._sleep"), \
                patch("bot.tasks._schedule_memory"):
            outcome = tasks._respond(self.binding, self.turn)
        self.assertEqual(outcome, "sent")
        self.assertEqual(len(calls), 1)
        self.assertIn("相差 19 天", "\n".join(sent))
        self.assertEqual(BotToolRun.objects.get(turn=self.turn, step=1).status,
                         BotToolRun.Status.SUCCEEDED)
        self.assertEqual(model.calls, 2)
        self.assertTrue(model.bound_tools[0], "第一次请求要带工具定义")
        self.assertIn("【工具】", all_content(model.messages[0]))

    def test_retry_discards_withdrawn_knowledge(self):
        """全部资料撤回后，失败重发只能发送固定提示。"""
        from . import knowledge

        self.turn.bot_text = "已撤回的操作步骤"
        self.turn.knowledge_version = "old"
        with patch("im.tasks.send_text_to_user_now_with_id", return_value=(True, 9002)) as send, \
                patch("bot.tasks._sleep"), patch("bot.tasks._schedule_memory"), \
                patch("bot.tasks.run_turn") as generate:
            self.assertEqual(tasks._respond(self.binding, self.turn), "sent")
        generate.assert_not_called()
        self.assertEqual(send.call_args.args[2], knowledge.fallback_reply("stale"))
        self.turn.refresh_from_db()
        self.assertEqual(self.turn.knowledge_version, "")

    def test_retry_skips_changed_memory(self):
        """重发时已失去记忆权限就丢弃原文，不发送也不重新生成。"""
        self.turn.bot_text = "旧记忆"
        BotBinding.objects.filter(pk=self.binding.pk).update(memory_revision=5)
        with patch("im.tasks.send_text_to_user_now_with_id") as send, \
                patch("bot.tasks.run_turn") as generate:
            self.assertEqual(tasks._respond(self.binding, self.turn), "skipped")
        send.assert_not_called()
        generate.assert_not_called()
        self.turn.refresh_from_db()
        self.assertEqual(self.turn.skip_reason, "memory_changed")
        self.assertEqual(self.turn.bot_text, "")

    def test_send_retry_reuses_filtered_text_without_rerunning_tool(self):
        """发送失败重试复用已过滤正文:不再花模型调用,也绝不重跑工具。"""
        self.turn.status = BotTurn.Status.FAILED
        self.turn.bot_text = "相差 19 天。"
        self.turn.save(update_fields=["status", "bot_text"])
        BotToolRun.objects.create(turn=self.turn, step=1, tool_name="date_diff",
                                  tool_version="1", policy_version=agent_tools.POLICY_VERSION,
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
                patch("bot.agent.nodes.generation.build_chat_model") as builder:
            outcome = tasks._respond(self.binding, self.turn)
        self.assertEqual(outcome, "sent")
        self.assertIn("相差 19 天", "\n".join(sent))
        builder.assert_not_called()
        self.assertEqual(len(calls), 0)
        self.assertEqual(BotToolRun.objects.filter(turn=self.turn).count(), 1)


@override_settings(BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class ToolSwitchTests(_ToolCase):
    """开关口径:绑定灰度关着时不向模型提供工具定义。"""

    def test_binding_rollout_off_offers_no_tools(self):
        """绑定灰度关着:模型看不到工具定义,但日期差仍由服务端守卫核对重建。"""
        BotBinding.objects.filter(pk=self.binding.pk).update(agent_enabled=False)
        self.binding.refresh_from_db()
        model = ScriptedChatModel('{"bubbles": ["旧回答"], "mood": 4}')
        result = run_turn(self.binding, self.turn, config=self.config, model=model)
        self.assertEqual(result.bubbles,
                         ["从 2027 年 5 月 1 日到 2027 年 5 月 20 日，相差 19 天。"])
        self.assertTrue(result.degraded)
        self.assertEqual(model.bound_tools, [])
        self.assertNotIn("【工具】", all_content(model.messages[0]))
        self.assertEqual(BotToolRun.objects.count(), 0)
