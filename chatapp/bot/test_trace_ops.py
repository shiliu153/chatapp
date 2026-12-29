"""P1-C 运行追踪与异常管理测试。

设计要点:
    1. 用假模型 / 模拟 IM / 模拟投递走真实 ``handle_turn`` 与 ``_respond`` 链路,验证
       追踪事件、阶段耗时、气泡续发与调用计数;
    2. 权限 / 筛选 / 详情 / 异常页只读断言不含原文与正文;
    3. 人工处置只允许重新排队或续发,失效绑定 / 已清空内容 / 工具外呼 / 更新回复均拒绝。

文件信息:
    文件名称          bot/test_trace_ops.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-C 运行追踪、异常巡检与用量分账测试
"""

import json
import os
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import User

from . import anomalies, crypto, services, tasks
from .agent import chains as agent_chains
from .agent.fakes import ScriptedChatModel
from .mcp import resilience
from .models import (BotBinding, BotInboundEvent, BotInstance, BotMcpServer,
                     BotModelConfig, BotPersona, BotSession, BotToolRun, BotTurn,
                     BotTurnDelivery, BotTurnTrace, BotUsageDaily)
from .trace import TraceRecorder

SECRET = "trace-test-secret-0123456789abcdef-ok"
REPLY_OK = '{"bubbles": ["我在"], "mood": 4}'
REPLY_TWO = '{"bubbles": ["第一条", "第二条"], "mood": 4}'


def _grant(user, codename):
    """给员工账号挂一个权限点并清掉 Django 权限缓存。"""
    perm = Permission.objects.get(content_type__app_label="bot", codename=codename)
    user.user_permissions.add(perm)
    for attr in ("_perm_cache", "_user_perm_cache", "_group_perm_cache"):
        if hasattr(user, attr):
            delattr(user, attr)
    return user


def _staff(phone, *codenames):
    """建一个 ``is_staff`` 账号并按需授权。"""
    user = User.objects.create_user(phone=phone, is_staff=True)
    for codename in codenames:
        _grant(user, codename)
    return user


class TraceFlowMixin:
    """用真实 ``handle_turn`` / 模拟 IM / 假模型驱动一条对话的公共夹具。"""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(phone="13900008001")
        self.bot_user = User.objects.create_user(phone="13900008002")
        persona, _ = BotPersona.objects.get_or_create(
            slug="xiaoman", version=1,
            defaults={"gender": BotPersona.Gender.FEMALE, "age": 25,
                      "occupations": ["插画师"], "avatar_pool": ["a.webp"],
                      "tagline": "树洞"})
        self.instance = BotInstance.objects.create(
            user=self.bot_user, persona=persona, display_name="林夏-追踪",
            city="绍兴", occupation="插画师")
        self.binding = BotBinding.objects.create(
            user=self.user, instance=self.instance, agent_enabled=True)
        self.config = BotModelConfig.objects.create(
            chat_base_url="https://api.example.invalid/v1", chat_model="fake-model",
            chat_api_key_cipher=crypto.encrypt_secret("sk-test"), is_default=True,
            tools_verified=True)
        services.record_probe(self.config.pk, True)
        services.rebuild_uids()
        self.session = BotSession.objects.create(binding=self.binding, seq=1)
        self.sent = []
        self.send_calls = []
        self.im_handler = None
        self.msg_seq = 800000
        self.arrival = 0
        self._patch("bot.tasks.handle_turn.apply_async")
        self._patch("im.tasks.typing_now", return_value=True)
        self._patch("im.tasks.mark_read_now", return_value=True)
        self._patch("bot.tasks._sleep")
        self._patch("bot.tasks._schedule_memory")
        self._patch("bot.tasks._send_exhausted_hint", return_value=False)
        self._patch("im.tasks.send_text_to_user_now_with_id", side_effect=self._im_send)

    def _patch(self, target, **kwargs):
        """启动一个测试内 patch 并登记清理。"""
        patcher = patch(target, **kwargs)
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def _im_send(self, bot_user_id, user_id, text, client_msg_id=None):
        """模拟 IM 发送:记录调用,可按测试钩子返回失败或成功。"""
        self.send_calls.append({"text": text, "client_msg_id": client_msg_id})
        if self.im_handler is not None:
            return self.im_handler(bot_user_id, user_id, text, client_msg_id)
        self.sent.append(text)
        return True, 890000 + len(self.sent)

    def _next_msg_id(self):
        """生成递增的合成 IM 消息 id。"""
        self.msg_seq += 1
        return self.msg_seq

    def _turn(self, text="在吗", *, status=BotTurn.Status.PENDING, **fields):
        """直接创建一条轮次。"""
        self.binding.refresh_from_db()
        return BotTurn.objects.create(
            binding=self.binding, session=self.session,
            user_msg_id=fields.pop("user_msg_id", self._next_msg_id()),
            user_text=text, status=status,
            memory_revision=int(self.binding.memory_revision or 0), **fields)

    def _inbound(self, text="在吗"):
        """落一条待处理入站事件(不触发 on_commit 唤醒)。"""
        self.arrival += 1
        msg_id = self._next_msg_id()
        return BotInboundEvent.objects.create(
            im_msg_id=str(msg_id), binding=self.binding, from_user_id=self.user.pk,
            arrival_seq=self.arrival, kind="text", text=text,
            status=BotInboundEvent.Status.PENDING)

    def _run_handle(self, model=None):
        """用假模型跑一次 ``handle_turn``。"""
        model = model or ScriptedChatModel(REPLY_OK)
        with patch("bot.agent.nodes.generation.build_chat_model", return_value=model):
            outcome = tasks.handle_turn(self.binding.pk)
        return outcome, model


@override_settings(BOT_ENABLED=True, BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET,
                   BOT_MEMORY_ENABLED=False,
                   IM_SELF_INTERNAL_SECRET="internal-secret-0123456789abcdef-ok")
class TraceCollectionTests(TraceFlowMixin, TestCase):
    """端到端追踪采集、第二条气泡失败续发与调用计数。"""

    def test_handle_turn_records_trace_without_raw_content(self):
        """正常一轮记录阶段事件 / 耗时 / 计数,事件里不含用户原文与回复正文。"""
        self._inbound("在吗")
        outcome, _model = self._run_handle(ScriptedChatModel(
            REPLY_OK, prompt_tokens=11, completion_tokens=7, model="fake-model"))
        self.assertEqual(outcome, "sent")
        trace = BotTurnTrace.objects.get(turn__binding=self.binding)
        self.assertEqual(trace.outcome, BotTurn.Status.SENT)
        self.assertEqual(trace.model, "fake-model")
        self.assertIsNotNone(trace.started_at)
        self.assertIsNotNone(trace.finished_at)
        self.assertIsNotNone(trace.first_sent_at)
        self.assertIsNotNone(trace.confirmed_at)
        self.assertIsNotNone(trace.lock_wait_ms)
        self.assertEqual((trace.delivery_total, trace.delivery_confirmed), (1, 1))
        self.assertGreaterEqual(trace.model_calls, 1)
        for stage in ("receive", "queue", "lock", "guard", "context", "memory",
                      "knowledge", "model", "generate", "output", "send", "confirm"):
            self.assertIn(f",{stage},", trace.stages, stage)
        events = json.dumps(trace.events, ensure_ascii=False)
        self.assertNotIn("在吗", events)
        self.assertNotIn("我在", events)
        self.assertNotIn("第一条", events)
        self.assertEqual(trace.outcome, BotTurn.Status.SENT)
        usage = BotUsageDaily.objects.get(instance=self.instance)
        self.assertEqual((usage.turns, usage.prompt_tokens, usage.completion_tokens),
                         (1, 11, 7))

    def test_second_bubble_failure_then_operator_resume_sends_only_remainder(self):
        """第二条气泡失败后运营续发:不重调模型、不重发第一条、不重复记账。"""
        self._inbound("今天怎么样")
        calls = {"n": 0}

        def flaky(_bot, _user, _text, _client_id=None):
            """第一次成功,后续(第二条气泡)首次失败。"""
            calls["n"] += 1
            if calls["n"] == 1:
                self.sent.append("第一条")
                return True, 890001
            return False, None

        self.im_handler = flaky
        model = ScriptedChatModel(REPLY_TWO, prompt_tokens=11, completion_tokens=7)
        with patch("bot.agent.nodes.generation.build_chat_model", return_value=model):
            first = tasks.handle_turn(self.binding.pk)
        self.assertEqual(first, "deferred")
        self.assertEqual(model.calls, 1)
        self.assertEqual(self.sent, ["第一条"])
        turn = BotTurn.objects.get(binding=self.binding)
        self.assertEqual(turn.status, BotTurn.Status.DEFERRED)
        rows = list(BotTurnDelivery.objects.filter(turn=turn).order_by("ordinal"))
        self.assertEqual([row.status for row in rows],
                         [BotTurnDelivery.Status.SENT, BotTurnDelivery.Status.FAILED])
        self.assertEqual(rows[0].attempts, 1)
        trace = BotTurnTrace.objects.get(turn=turn)
        self.assertEqual(trace.first_sent_at, rows[0].sent_at)
        self.assertEqual(trace.delivery_confirmed, 1)

        # 运营续发:不需要重新调模型,只补第二条
        self.im_handler = None
        with patch("bot.recovery.dispatch_wakeups", return_value=1) as dispatch:
            result = anomalies.manual_turn_action(turn.pk, "resume")
        self.assertEqual(result["action"], "resume")
        dispatch.assert_called_once_with([self.binding.pk])
        with patch("bot.agent.nodes.generation.build_chat_model", return_value=model):
            second = tasks.handle_turn(self.binding.pk)
        self.assertEqual(second, "sent")
        self.assertEqual(model.calls, 1)
        self.assertEqual(self.sent, ["第一条", "第二条"])
        turn.refresh_from_db()
        self.assertEqual(turn.status, BotTurn.Status.SENT)
        self.assertEqual(turn.bot_text, "第一条\n第二条")
        self.assertEqual(BotTurnDelivery.objects.filter(
            turn=turn, status=BotTurnDelivery.Status.SENT).count(), 2)
        trace.refresh_from_db()
        self.assertEqual(trace.outcome, BotTurn.Status.SENT)
        self.assertIn(",manual,", trace.stages)
        self.assertEqual(trace.model_calls, 1)
        self.assertEqual(trace.delivery_confirmed, 2)
        usage = BotUsageDaily.objects.get(instance=self.instance)
        self.assertEqual((usage.turns, usage.prompt_tokens, usage.completion_tokens),
                         (1, 11, 7))

    def test_missing_upstream_usage_is_counted_once_and_marked(self):
        """上游响应不带 usage_metadata 时标记 usage_known=False 并记一次未知用量。"""
        class _NoUsageModel:
            """返回无 usage_metadata 的假模型。"""

            def invoke(self, messages):
                """返回带正文但无用量元数据的 AIMessage。"""
                from langchain_core.messages import AIMessage

                return AIMessage(content=REPLY_OK,
                                 response_metadata={"model_name": "no-usage"})

        self._inbound("在吗")
        outcome, _ = self._run_handle(_NoUsageModel())
        self.assertEqual(outcome, "sent")
        trace = BotTurnTrace.objects.get(turn__binding=self.binding)
        self.assertEqual(trace.unknown_usage_calls, 1)
        self.assertEqual(trace.model_calls, 1)
        usage = BotUsageDaily.objects.get(instance=self.instance)
        self.assertEqual(usage.unknown_usage_calls, 1)
        meta = [event.get("meta", {}) for event in trace.events
                if event.get("stage") == "model"]
        self.assertTrue(meta)
        self.assertIs(meta[0].get("usage_known"), False)

    def test_failed_model_call_counted_even_when_turn_deferred(self):
        """模型失败导致 deferred 时失败调用仍按尝试记入用量表。"""
        self._inbound("在吗")
        model = ScriptedChatModel(side_effect=TimeoutError())
        outcome, _ = self._run_handle(model)
        self.assertEqual(outcome, "deferred")
        trace = BotTurnTrace.objects.get(turn__binding=self.binding)
        self.assertGreaterEqual(trace.failed_calls, 1)
        self.assertEqual(trace.model_calls, trace.failed_calls)
        usage = BotUsageDaily.objects.get(instance=self.instance)
        self.assertEqual(usage.failed_calls, trace.failed_calls)
        self.assertEqual(usage.turns, 0)


@override_settings(BOT_ENABLED=True, BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET,
                   BOT_MEMORY_ENABLED=False,
                   IM_SELF_INTERNAL_SECRET="internal-secret-0123456789abcdef-ok")
class TraceViewTests(TraceFlowMixin, TestCase):
    """追踪列表 / 详情页的权限、筛选、不含正文与 404。"""

    def setUp(self):
        super().setUp()
        self.turn = self._turn("用户原文-隐私标记", status=BotTurn.Status.FAILED,
                               failure_code="timeout", failure_phase="model",
                               bot_text="模型正文-隐私标记")
        self.trace = BotTurnTrace.objects.create(
            trace_id="a" * 24, turn=self.turn, model="fake-model",
            outcome=BotTurn.Status.FAILED, reason="timeout",
            failure_code="timeout", failure_phase="model", queue_ms=1200,
            lock_wait_ms=5, generate_ms=3000, send_ms=0, total_ms=5000,
            model_calls=2, tool_calls=0, failed_calls=1,
            stages=",receive,queue,lock,guard,model,generate,error,",
            events=[
                {"at": "2026-12-29 01:00:00.000", "stage": "queue", "outcome": "ok",
                 "duration_ms": 1200},
                {"at": "2026-12-29 01:00:01.200", "stage": "model", "outcome": "fail",
                 "duration_ms": 3000,
                 "meta": {"node": "call_model", "reason": "timeout",
                          "prompt_tokens": 0, "completion_tokens": 0}},
            ])
        self.viewer = _staff("13900008101", "view_eval")
        self.handler = _staff("13900008102", "view_eval", "handle_eval")
        self.plain_staff = _staff("13900008103")

    def test_list_permissions_and_filters(self):
        """查看需要 bot.view_eval;追踪号 / 阶段 / 模型 / 原因 / 状态可筛。"""
        self.client.force_login(self.plain_staff)
        self.assertEqual(self.client.get("/ops/bots/traces/").status_code, 403)
        self.client.force_login(self.viewer)
        resp = self.client.get("/ops/bots/traces/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["rows"]), 1)
        self.assertEqual(resp.context["rows"][0]["trace_id"], "a" * 24)
        self.assertEqual(self.client.get(
            "/ops/bots/traces/", {"trace_id": "aaaa"}).context["rows"][0]["turn_id"],
            self.turn.pk)
        self.assertEqual(len(self.client.get(
            "/ops/bots/traces/", {"stage": "model"}).context["rows"]), 1)
        self.assertEqual(len(self.client.get(
            "/ops/bots/traces/", {"stage": "extract"}).context["rows"]), 0)
        self.assertEqual(len(self.client.get(
            "/ops/bots/traces/", {"model": "fake"}).context["rows"]), 1)
        self.assertEqual(len(self.client.get(
            "/ops/bots/traces/", {"reason": "timeout"}).context["rows"]), 1)
        self.assertEqual(len(self.client.get(
            "/ops/bots/traces/", {"reason": "none"}).context["rows"]), 0)
        self.assertEqual(len(self.client.get(
            "/ops/bots/traces/", {"status": "failed"}).context["rows"]), 1)
        self.assertEqual(len(self.client.get(
            "/ops/bots/traces/", {"status": "sent"}).context["rows"]), 0)
        self.client.logout()
        self.assertEqual(self.client.get("/ops/bots/traces/").status_code, 302)

    def test_list_uses_local_datetime_range_instead_of_db_date_lookup(self):
        """列表按本地日期换算成 datetime 范围,不依赖 MySQL 时区表(CONVERT_TZ)。"""
        self.client.force_login(self.viewer)
        today = timezone.localdate().isoformat()
        with CaptureQueriesContext(connection) as captured:
            resp = self.client.get("/ops/bots/traces/", {"start": today, "end": today})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["rows"]), 1)
        trace_sql = [query["sql"] for query in captured.captured_queries
                     if "bot_botturntrace" in query["sql"].lower()]
        self.assertTrue(trace_sql)
        self.assertFalse(any("convert_tz" in sql.lower() for sql in trace_sql))

    def test_detail_shows_events_without_raw_content_and_404(self):
        """详情按时间展示受控事件,不含用户原文 / 模型正文;未知追踪号 404。"""
        BotTurnTrace.objects.filter(pk=self.trace.pk).update(
            extract_outcome="failed", extract_ms=30200, extract_reason="timeout",
            extract_at=timezone.now())
        self.client.force_login(self.viewer)
        resp = self.client.get(f"/ops/bots/traces/{self.trace.trace_id}/")
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        self.assertIn(self.trace.trace_id, body)
        self.assertIn("timeout", body)
        self.assertIn("原因 timeout", body)
        self.assertNotIn("用户原文-隐私标记", body)
        self.assertNotIn("模型正文-隐私标记", body)
        self.assertEqual(len(resp.context["events"]), 2)
        self.assertEqual(resp.context["events"][1]["stage_label"], "模型调用")
        self.assertEqual(self.client.get(
            "/ops/bots/traces/" + "b" * 24 + "/").status_code, 404)


@override_settings(BOT_ENABLED=True, BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET,
                   BOT_MEMORY_ENABLED=False,
                   IM_SELF_INTERNAL_SECRET="internal-secret-0123456789abcdef-ok")
class ManualActionTests(TraceFlowMixin, TestCase):
    """人工处置的安全边界与 P0 入队。"""

    def _failed_turn(self, **fields):
        """建一条失败待处置轮次。"""
        data = {"status": BotTurn.Status.FAILED, "failure_code": "timeout",
                "failure_phase": "model", "failure_at": timezone.now()}
        data.update(fields)
        return self._turn("在吗", **data)

    def test_requeue_blocks_invalid_binding_memory_changed_masked_and_tool_runs(self):
        """失效绑定、记忆版本变化、已清空原文、已有工具外呼均拒绝。"""
        turn = self._failed_turn()
        self.binding.status = BotBinding.Status.CLOSED
        self.binding.save(update_fields=["status"])
        with self.assertRaises(anomalies.ManualActionError) as ctx:
            anomalies.manual_turn_action(turn.pk, "requeue")
        self.assertIn("绑定已失效", ctx.exception.message)

        self.binding.status = BotBinding.Status.ACTIVE
        self.binding.save(update_fields=["status"])
        BotBinding.objects.filter(pk=self.binding.pk).update(
            memory_revision=int(self.binding.memory_revision or 0) + 1)
        with self.assertRaises(anomalies.ManualActionError) as ctx:
            anomalies.manual_turn_action(turn.pk, "requeue")
        self.assertIn("记忆版本已变化", ctx.exception.message)
        BotBinding.objects.filter(pk=self.binding.pk).update(
            memory_revision=int(turn.memory_revision or 0))

        turn.user_text = tasks.TURN_MASKED_TEXT
        turn.save(update_fields=["user_text"])
        with self.assertRaises(anomalies.ManualActionError) as ctx:
            anomalies.manual_turn_action(turn.pk, "requeue")
        self.assertIn("已清空或已打码", ctx.exception.message)
        turn.user_text = "在吗"
        turn.save(update_fields=["user_text"])

        BotToolRun.objects.create(
            turn=turn, step=1, tool_name="date_diff", tool_version="1",
            policy_version="p4.0", status=BotToolRun.Status.UNKNOWN)
        with self.assertRaises(anomalies.ManualActionError) as ctx:
            anomalies.manual_turn_action(turn.pk, "requeue")
        self.assertIn("工具外呼记录", ctx.exception.message)

    def test_requeue_success_resets_for_p0_and_dispatches_once(self):
        """安全失败轮次可重新排队:状态回 deferred、计数归零、只投递绑定任务。"""
        turn = self._failed_turn(retry_count=3, delivery_retry_count=2)
        with patch("bot.recovery.dispatch_wakeups", return_value=1) as dispatch:
            result = anomalies.manual_turn_action(turn.pk, "requeue")
        self.assertEqual(result["dispatched"], 1)
        dispatch.assert_called_once_with([self.binding.pk])
        turn.refresh_from_db()
        self.assertEqual(turn.status, BotTurn.Status.DEFERRED)
        self.assertIsNotNone(turn.next_retry_at)
        self.assertLessEqual(turn.next_retry_at, timezone.now())
        self.assertEqual((turn.retry_count, turn.delivery_retry_count), (0, 0))
        self.assertIsNone(turn.failure_code)

    def test_resume_requires_pending_delivery_text(self):
        """没有待续发气泡或气泡内容已打码时拒绝续发。"""
        turn = self._failed_turn()
        with self.assertRaises(anomalies.ManualActionError) as ctx:
            anomalies.manual_turn_action(turn.pk, "resume")
        self.assertIn("没有待续发气泡", ctx.exception.message)
        BotTurnDelivery.objects.create(
            turn=turn, ordinal=1, client_msg_id="resume-1", text=tasks.TURN_MASKED_TEXT,
            status=BotTurnDelivery.Status.FAILED, error_code="im", attempts=3,
            memory_revision=int(turn.memory_revision or 0))
        with self.assertRaises(anomalies.ManualActionError) as ctx:
            anomalies.manual_turn_action(turn.pk, "resume")
        self.assertIn("内容已清空或已打码", ctx.exception.message)

    def test_anomaly_post_permission_and_invalid_action(self):
        """POST 需要 bot.handle_eval;无效动作被拒绝并跳回异常页。"""
        turn = self._failed_turn()
        viewer = _staff("13900008201", "view_eval")
        handler = _staff("13900008202", "view_eval", "handle_eval")
        url = f"/ops/bots/anomalies/turn/{turn.pk}/action"
        self.client.force_login(viewer)
        page = self.client.get("/ops/bots/anomalies/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(
            page,
            f"近 {anomalies.ANOMALY_WINDOW_DAYS} 天没有鉴权 / 策略 / 密钥类的失败轮次。")
        self.assertNotContains(page, "{{ overview")
        self.assertEqual(self.client.post(url, {"action": "requeue"}).status_code, 403)
        self.client.force_login(handler)
        resp = self.client.post(url, {"action": "bogus"})
        self.assertEqual(resp.status_code, 302)
        turn.refresh_from_db()
        self.assertEqual(turn.status, BotTurn.Status.FAILED)


@override_settings(BOT_ENABLED=True, BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET,
                   BOT_MEMORY_ENABLED=False,
                   IM_SELF_INTERNAL_SECRET="internal-secret-0123456789abcdef-ok")
class AnomalyOverviewTests(TraceFlowMixin, TestCase):
    """异常总览分类、不可重试原因与连续扫描无进展告警。"""

    def setUp(self):
        super().setUp()
        self.db = resilience._pool(settings.REDIS_URL)
        self.addCleanup(self._clear_keys)
        self._clear_keys()

    def _clear_keys(self):
        """清理本测试用到的扫描状态与 MCP Redis 键。"""
        for key in self.db.scan_iter("bot:mcp:*"):
            self.db.delete(key)

    def test_categories_next_action_block_reason_and_stalled_alert(self):
        """覆盖待恢复 / 过期租约 / 部分投递 / 配置故障 / MCP 熔断与连续无进展。"""
        now = timezone.now()
        deferred = self._turn("等恢复", status=BotTurn.Status.DEFERRED,
                              failure_code="timeout", failure_phase="model",
                              next_retry_at=now + timedelta(seconds=120),
                              retry_count=1)
        expired = self._turn("锁过期", status=BotTurn.Status.GENERATING,
                             lease_until=now - timedelta(seconds=10),
                             claim_token="tok-expired")
        partial = self._turn("部分送出", status=BotTurn.Status.FAILED,
                             partial_sent=True, partial_reason="im",
                             failure_code="retry_exhausted", failure_phase="delivery")
        BotTurnDelivery.objects.create(
            turn=partial, ordinal=1, client_msg_id="partial-1", text="第一条",
            status=BotTurnDelivery.Status.SENT, attempts=1, sent_at=now,
            memory_revision=int(partial.memory_revision or 0))
        BotTurnDelivery.objects.create(
            turn=partial, ordinal=2, client_msg_id="partial-2", text="第二条",
            status=BotTurnDelivery.Status.FAILED, error_code="im", attempts=3,
            memory_revision=int(partial.memory_revision or 0))
        config_turn = self._turn("鉴权失败", status=BotTurn.Status.FAILED,
                                 failure_code="auth_failed", failure_phase="model",
                                 failure_at=now)
        trace = BotTurnTrace.objects.create(
            trace_id="c" * 24, turn=deferred, outcome=BotTurn.Status.DEFERRED,
            reason="timeout")
        # 让待恢复轮次成为该绑定最新的一轮,避免被「已有更新回复」规则挡住
        BotTurn.objects.filter(pk=deferred.pk).update(
            created_at=now + timedelta(seconds=2))
        deferred.refresh_from_db()
        server = BotMcpServer.objects.create(
            key="calendar", name="日历服务", endpoint="https://calendar.example.org/mcp",
            definition_hash="hash", status="active", health="ok")
        self.db.set("bot:mcp:calendar:open", str(int(now.timestamp()) + 60), ex=120)
        self.db.set("bot:mcp:calendar:failures", "3", ex=120)
        anomalies.note_scan([self.binding.pk], now=now)
        anomalies.note_scan([self.binding.pk], now=now + timedelta(seconds=30))

        overview = anomalies.anomaly_overview(now=now + timedelta(seconds=31))
        summary = overview["summary"]
        self.assertEqual(summary["deferred"], 1)
        self.assertEqual(summary["expired_leases"], 1)
        self.assertEqual(summary["pending_recovery"], 2)
        self.assertGreaterEqual(summary["partial_delivery"], 1)
        self.assertGreaterEqual(summary["config_faults"], 1)
        self.assertEqual(summary["mcp_open"], 1)
        self.assertTrue(summary["stalled"])
        self.assertIsNotNone(overview["stalled_alert"])
        self.assertIn("无进展", overview["stalled_alert"]["blocked_reason"])
        pending = {item["turn_id"]: item for item in overview["pending"]}
        self.assertIn(deferred.pk, pending)
        self.assertEqual(pending[deferred.pk]["trace_id"], "c" * 24)
        self.assertIn("自动恢复", pending[deferred.pk]["next_action"])
        self.assertIn("尚未到自动重试窗口", pending[deferred.pk]["blocked_reason"])
        partial_row = next(item for item in overview["partial"]
                           if item["turn_id"] == partial.pk)
        self.assertEqual(partial_row["action"], "resume")
        self.assertEqual(partial_row["action_label"], "续发剩余气泡")
        self.assertEqual(partial_row["next_action"], "运营可续发剩余气泡（不重新调用模型）")
        config_row = next(item for item in overview["config_turns"]
                          if item["turn_id"] == config_turn.pk)
        self.assertEqual(config_row["action"], "requeue")
        self.assertEqual(overview["mcp_circuits"][0]["server_key"], "calendar")
        self.assertEqual(overview["mcp_circuits"][0]["failures"], 3)
        self.assertIn("熔断", overview["mcp_circuits"][0]["blocked_reason"])
        # 扫描有进展时告警清零
        anomalies.note_scan([], now=now + timedelta(seconds=60))
        self.assertFalse(anomalies.anomaly_overview(
            now=now + timedelta(seconds=61))["summary"]["stalled"])

    def test_scan_state_threshold_and_reset(self):
        """连续两次相同到期绑定集合才告警,集合变化或清空重新计数。"""
        first = anomalies.note_scan([1, 2])
        self.assertEqual(first["stalled_scans"], 1)
        second = anomalies.note_scan([1, 2])
        self.assertEqual(second["stalled_scans"], 2)
        self.assertTrue(anomalies.anomaly_overview()["summary"]["stalled"])
        third = anomalies.note_scan([1])
        self.assertEqual(third["stalled_scans"], 1)
        cleared = anomalies.note_scan([])
        self.assertEqual(cleared["stalled_scans"], 0)

    def test_extract_failures_are_summarized_and_listed(self):
        """异常页统计近窗口抽取失败并给出原因;不影响待恢复/部分投递口径。"""
        now = timezone.now()
        traces = []
        for index in range(3):
            turn = self._turn(f"记忆{index}", status=BotTurn.Status.SENT)
            trace = BotTurnTrace.objects.create(
                trace_id=f"e{index}" * 12, turn=turn, outcome=BotTurn.Status.SENT,
                extract_at=now, extract_ms=30200, extract_outcome="failed",
                extract_reason="timeout")
            traces.append(trace)
        ok_turn = self._turn("成功", status=BotTurn.Status.SENT)
        BotTurnTrace.objects.create(
            trace_id="f" * 24, turn=ok_turn, outcome=BotTurn.Status.SENT,
            extract_at=now, extract_ms=1200, extract_outcome="ok")
        old_turn = self._turn("过期", status=BotTurn.Status.SENT)
        BotTurnTrace.objects.create(
            trace_id="d" * 24, turn=old_turn, outcome=BotTurn.Status.SENT,
            extract_at=now - timedelta(days=30), extract_ms=30200,
            extract_outcome="failed", extract_reason="timeout")
        overview = anomalies.anomaly_overview(now=now + timedelta(seconds=1))
        summary = overview["summary"]
        self.assertEqual(summary["extract_failures"], 3)
        self.assertEqual(summary["extract_attempts"], 4)
        self.assertEqual(summary["extract_failed_percent"], 75)
        self.assertTrue(summary["extract_alert"])
        rows = overview["extract_failure_rows"]
        self.assertEqual(len(rows), 3)
        self.assertEqual({row["trace_id"] for row in rows},
                         {f"e{index}" * 12 for index in range(3)})
        self.assertTrue(all(row["extract_reason"] == "timeout" for row in rows))
        self.assertTrue(all(row["extract_ms"] == 30200 for row in rows))


@override_settings(BOT_ENABLED=True, BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET,
                   BOT_MEMORY_ENABLED=False,
                   IM_SELF_INTERNAL_SECRET="internal-secret-0123456789abcdef-ok")
class TraceCleanupTests(TraceFlowMixin, TestCase):
    """追踪清理:14 天过期删除、dry-run、正数校验与轮次删除级联。"""

    def test_prune_deletes_only_expired_and_cascades_on_turn_delete(self):
        """过期追踪被删、新的保留;dry-run 只计数;删除轮次连带追踪。"""
        old_turn = self._turn("旧的")
        new_turn = self._turn("新的")
        old_trace = BotTurnTrace.objects.create(trace_id="d" * 24, turn=old_turn)
        new_trace = BotTurnTrace.objects.create(trace_id="e" * 24, turn=new_turn)
        BotTurnTrace.objects.filter(pk=old_trace.pk).update(
            created_at=timezone.now() - timedelta(days=20))
        dry = tasks.prune_turn_traces(dry_run=True)
        self.assertEqual(dry["deleted"], 1)
        self.assertTrue(BotTurnTrace.objects.filter(pk=old_trace.pk).exists())
        result = tasks.prune_turn_traces()
        self.assertEqual(result["deleted"], 1)
        self.assertFalse(BotTurnTrace.objects.filter(pk=old_trace.pk).exists())
        self.assertTrue(BotTurnTrace.objects.filter(pk=new_trace.pk).exists())
        with self.assertRaises(ValueError):
            tasks.prune_turn_traces(days=0)
        new_turn.delete()
        self.assertFalse(BotTurnTrace.objects.filter(pk=new_trace.pk).exists())

    def test_recorder_records_attempt_events_for_retry(self):
        """同一轮重试复用追踪号并追加尝试事件。"""
        turn = self._turn("重试")
        first = TraceRecorder(turn)
        first.finish()
        trace_id = first.trace_id
        second = TraceRecorder(turn)
        self.assertEqual(second.trace_id, trace_id)
        second.record("model", "ok", duration_ms=10, model="m")
        second.finish()
        row = BotTurnTrace.objects.get(turn=turn)
        modes = [event["meta"].get("mode") for event in row.events
                 if event.get("stage") == "attempt"]
        self.assertEqual(len(modes), 2)
        self.assertEqual(row.model_calls, 1)
        self.assertEqual(row.events[-1]["meta"].get("model"), "m")


@override_settings(BOT_ENABLED=True, BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET,
                   BOT_MEMORY_ENABLED=True,
                   BOT_PRICE_INPUT_PER_1K=0, BOT_PRICE_OUTPUT_PER_1K=0)
class UsageAccountingTests(TestCase):
    """失败调用 / 未知用量 / 抽取摘要成本与评测分账。"""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(phone="13900008301")
        self.bot_user = User.objects.create_user(phone="13900008302")
        persona = BotPersona.objects.create(
            slug="acct", version=1, gender=BotPersona.Gender.FEMALE, age=25,
            occupations=["插画师"], avatar_pool=["a.webp"], tagline="树洞")
        self.instance = BotInstance.objects.create(
            user=self.bot_user, persona=persona, display_name="林夏-记账",
            city="绍兴", occupation="插画师")
        self.binding = BotBinding.objects.create(
            user=self.user, instance=self.instance, agent_enabled=True)
        self.session = BotSession.objects.create(binding=self.binding, seq=1)
        self.config = BotModelConfig.objects.create(
            chat_base_url="https://api.example.invalid/v1", chat_model="fake-model",
            chat_api_key_cipher=crypto.encrypt_secret("sk-test"), is_default=True)
        services.record_probe(self.config.pk, True)

    def test_usage_breakdown_and_eval_child_is_isolated(self):
        """失败 / 未知用量 / 切换 / 抽取摘要分列;评测子进程不写用户用量表。"""
        services.record_usage(self.instance, 100, 50, failed_calls=2,
                              unknown_usage_calls=1, switch_calls=1)
        services.record_aux_usage(self.instance, "extract", 10, 5)
        services.record_aux_usage(self.instance, "summary", 30, 20,
                                  usage_known=False, failed=True)
        row = BotUsageDaily.objects.get(instance=self.instance)
        self.assertEqual((row.turns, row.prompt_tokens, row.completion_tokens),
                         (1, 100, 50))
        self.assertEqual((row.failed_calls, row.unknown_usage_calls,
                          row.switch_calls), (3, 2, 1))
        self.assertEqual((row.extract_prompt_tokens, row.extract_completion_tokens),
                         (10, 5))
        self.assertEqual((row.summary_prompt_tokens, row.summary_completion_tokens),
                         (30, 20))
        with patch.dict(os.environ, {"BOT_EVAL_CHILD": "1"}):
            services.record_usage(self.instance, 999, 999, failed_calls=9,
                                  unknown_usage_calls=9, switch_calls=9)
            services.record_aux_usage(self.instance, "extract", 99, 99)
            services.record_call_counters(self.instance, failed_calls=9,
                                          unknown_usage_calls=9, switch_calls=9)
        row.refresh_from_db()
        self.assertEqual(row.prompt_tokens, 100)
        self.assertEqual(row.failed_calls, 3)
        self.assertEqual(row.extract_prompt_tokens, 10)

    def test_extract_chain_sets_usage_context_and_summary_records_aux(self):
        """抽取链回填用量上下文;摘要任务把 token 与金额写进辅助成本列。"""
        model = ScriptedChatModel(
            '{"memories":[],"card_patch":{},"crisis":false}',
            prompt_tokens=20, completion_tokens=10, model="fake-model")
        with patch("bot.agent.chains.build_chat_model", return_value=model), \
                patch.object(model, "with_structured_output",
                             side_effect=NotImplementedError):
            agent_chains.reset_usage()
            payload = agent_chains.extract_turn(
                self.config, user_text="今天怎么样", bot_text="还不错")
            usage = agent_chains.pop_last_usage()
        self.assertIsInstance(payload, dict)
        self.assertEqual(usage["prompt_tokens"], 20)
        self.assertEqual(usage["completion_tokens"], 10)
        self.assertTrue(usage["usage_known"])

        BotTurn.objects.create(
            binding=self.binding, session=self.session, user_msg_id=830001,
            user_text="最近好累", bot_text="怎么了", status=BotTurn.Status.SENT)
        summary_model = ScriptedChatModel("她最近很累,聊了工作压力。",
                                          prompt_tokens=30, completion_tokens=20)
        with patch("bot.agent.chains.build_chat_model", return_value=summary_model):
            outcome = tasks.summarize_session(self.session.pk)
        self.assertEqual(outcome, "ok")
        row = BotUsageDaily.objects.get(instance=self.instance)
        self.assertEqual((row.summary_prompt_tokens, row.summary_completion_tokens),
                         (30, 20))
        self.assertEqual(row.failed_calls, 0)

    def test_summary_failure_records_failed_unknown_aux_call(self):
        """摘要模型失败记一次失败且未知用量的辅助调用。"""
        BotTurn.objects.create(
            binding=self.binding, session=self.session, user_msg_id=830002,
            user_text="最近好累", bot_text="怎么了", status=BotTurn.Status.SENT)
        with patch("bot.agent.chains.build_chat_model",
                   return_value=ScriptedChatModel(side_effect=RuntimeError("boom"))):
            self.assertEqual(tasks.summarize_session(self.session.pk), "failed")
        row = BotUsageDaily.objects.get(instance=self.instance)
        self.assertEqual((row.failed_calls, row.unknown_usage_calls), (1, 1))
        self.assertEqual((row.summary_prompt_tokens, row.summary_completion_tokens),
                         (0, 0))

    def test_extract_failure_reason_is_classified_and_recorded(self):
        """抽取超时归一为 timeout 原因,并写入追踪供异常页/详情展示。"""
        from . import trace as trace_module

        turn = BotTurn.objects.create(
            binding=self.binding, session=self.session, user_msg_id=830003,
            user_text="最近好累", bot_text="怎么了", status=BotTurn.Status.SENT)
        BotTurnTrace.objects.create(
            trace_id="c" * 24, turn=turn, outcome=BotTurn.Status.SENT)
        model = ScriptedChatModel(side_effect=TimeoutError("slow"))
        with patch("bot.agent.chains.build_chat_model", return_value=model), \
                patch.object(model, "with_structured_output",
                             side_effect=NotImplementedError):
            agent_chains.reset_usage()
            payload = agent_chains.extract_turn(
                self.config, user_text="最近好累", bot_text="怎么了")
            usage = agent_chains.pop_last_usage()
        self.assertIsNone(payload)
        self.assertTrue(usage["failed"])
        self.assertEqual(usage["failed_reason"], "timeout")
        self.assertTrue(trace_module.record_extract(
            turn.pk, "failed", 30200, usage_known=False, failed=True,
            reason=usage["failed_reason"]))
        row = BotTurnTrace.objects.get(turn=turn)
        self.assertEqual(row.extract_outcome, "failed")
        self.assertEqual(row.extract_reason, "timeout")
        self.assertEqual(row.extract_ms, 30200)

    def test_request_extraction_uses_dedicated_timeout(self):
        """抽取请求使用 BOT_EXTRACT_TIMEOUT,不继承聊天 30 秒超时。"""
        turn = BotTurn.objects.create(
            binding=self.binding, session=self.session, user_msg_id=830004,
            user_text="我叫林夏", bot_text="记住了", status=BotTurn.Status.SENT)
        with patch.object(tasks, "_existing_card_text", return_value=""), \
                patch.object(tasks.chains, "extract_turn",
                             return_value={"memories": [], "card_patch": {},
                                           "crisis": False}) as called, \
                self.settings(BOT_EXTRACT_TIMEOUT=55):
            payload = tasks._request_extraction(self.config, turn)
        self.assertIsInstance(payload, dict)
        self.assertEqual(called.call_args.kwargs["timeout"], 55.0)
