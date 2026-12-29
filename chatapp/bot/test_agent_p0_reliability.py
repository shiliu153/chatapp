"""P0 可靠性方案 F01–F10 的故障注入回归测试(租约、入站、投递与事实修正)。"""

import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import cache
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import User
from notifications.internal import INTERNAL_PATH, signature_for

from . import crypto, delivery, internal, knowledge, recovery, services, tasks
from .agent import facts
from .agent.fakes import ScriptedChatModel
from .agent.nodes import finalize as finalize_module
from .agent.state import TurnBudget
from .models import (BotBinding, BotInboundEvent, BotInstance, BotModelConfig,
                     BotPersona, BotSession, BotToolRun, BotTurn, BotTurnDelivery,
                     BotUsageDaily)

SECRET = "p0-reliability-test-secret-0123456789abcdef"
REPLY_OK = '{"bubbles": ["我在"], "mood": 4}'


class _HttpFailure(Exception):
    """带状态码与响应头的假上游异常。"""

    def __init__(self, status_code=500, headers=None):
        """记录状态码与响应头。"""
        super().__init__(f"http {status_code}")
        self.status_code = status_code
        self.headers = dict(headers or {})


@override_settings(BOT_ENABLED=True, BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET,
                   IM_SELF_INTERNAL_SECRET="internal-secret-0123456789abcdef-ok")
class ReliabilityFlowTests(TestCase):
    """统一夹具:真实 MySQL/Redis 隔离数据库 + 模拟 IM + 假模型。"""

    def setUp(self):
        """建用户、bot、绑定、配置并接管 IM 发送与入队。"""
        cache.clear()
        self.user = User.objects.create_user(phone="13900009001")
        self.bot_user = User.objects.create_user(phone="13900009002")
        persona, _ = BotPersona.objects.get_or_create(
            slug="xiaoman", version=1,
            defaults={"gender": BotPersona.Gender.FEMALE, "age": 25,
                      "occupations": ["插画师"], "avatar_pool": ["a.webp"],
                      "tagline": "树洞"})
        self.instance = BotInstance.objects.create(
            user=self.bot_user, persona=persona, display_name="林夏-可靠性",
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
        self.sent: list[str] = []
        self.send_calls: list[dict] = []
        self.im_handler = None
        self.msg_seq = 700000
        self.arrival = 0
        self.dispatch = self._patch("bot.tasks.handle_turn.apply_async")
        self._patch("im.tasks.typing_now", return_value=True)
        self._patch("im.tasks.mark_read_now", return_value=True)
        self._patch("bot.tasks._sleep")
        self.memory_schedule = self._patch("bot.tasks._schedule_memory")
        self._patch("im.tasks.send_text_to_user_now_with_id", side_effect=self._im_send)

    def _patch(self, target, **kwargs):
        """启动一个测试内 patch 并登记清理。"""
        patcher = patch(target, **kwargs)
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def _im_send(self, bot_user_id, user_id, text, client_msg_id=None):
        """模拟 IM 发送:记录每次调用,可按测试钩子返回失败 / 去重。"""
        self.send_calls.append({"bot": bot_user_id, "user": user_id, "text": text,
                                "client_msg_id": client_msg_id})
        if self.im_handler is not None:
            return self.im_handler(bot_user_id, user_id, text, client_msg_id)
        self.sent.append(text)
        return True, 880000 + len(self.sent)

    def _next_msg_id(self):
        """取一个递增的合成消息 id。"""
        self.msg_seq += 1
        return self.msg_seq

    def _turn(self, text="在吗", msg_id=None, status=BotTurn.Status.PENDING, **fields):
        """建一条待处理轮次。"""
        self.binding.refresh_from_db()
        return BotTurn.objects.create(
            binding=self.binding, session=self.session,
            user_msg_id=msg_id or self._next_msg_id(), user_text=text,
            status=status,
            memory_revision=int(self.binding.memory_revision or 0), **fields)

    def _inbound(self, text="在吗", msg_id=None, kind="text", from_user_id=None):
        """直接落一条待处理入站事件(不触发 on_commit 唤醒)。"""
        msg_id = msg_id or self._next_msg_id()
        self.arrival += 1
        return BotInboundEvent.objects.create(
            im_msg_id=str(msg_id), binding=self.binding,
            from_user_id=from_user_id or self.user.pk,
            arrival_seq=self.arrival, kind=kind, text=text,
            status=BotInboundEvent.Status.PENDING)

    def _run_handle(self, model=None):
        """用假模型跑一次 ``handle_turn``。"""
        if model is None:
            model = ScriptedChatModel(REPLY_OK)
        with patch("bot.agent.nodes.generation.build_chat_model", return_value=model):
            outcome = tasks.handle_turn(self.binding.pk)
        return outcome, model

    def _post_internal(self, msg_id, text="在吗", from_user_id=None):
        """按签名发一次 bot 收件人的内部离线事件。"""
        body = json.dumps({
            "to_user_id": self.bot_user.pk,
            "from_user_id": from_user_id or self.user.pk,
            "from_nickname": "对方", "preview": text, "msg_id": msg_id,
        }, ensure_ascii=False, separators=(",", ":"))
        ts = str(int(timezone.now().timestamp()))
        sig = signature_for(ts, INTERNAL_PATH, body, "internal-secret-0123456789abcdef-ok")
        return self.client.post(INTERNAL_PATH, data=body, content_type="application/json",
                                HTTP_X_IM_TIMESTAMP=ts, HTTP_X_IM_SIGNATURE=sig)

    # --- F01 / F04: 失败分类、到期恢复与预算 ---

    def test_f01_timeout_defers_then_due_scan_recovers_once(self):
        """瞬时超时最多立即重试一次,仍失败进 deferred;到期扫描只恢复一次。"""
        self._inbound("你好")

        def _side_effect(index, _model):
            if index < 2:
                raise TimeoutError("timeout")
            return REPLY_OK

        model = ScriptedChatModel(side_effect=_side_effect)
        outcome, _ = self._run_handle(model)
        self.assertEqual(outcome, "deferred")
        turn = BotTurn.objects.get(binding=self.binding)
        self.assertEqual(model.calls, 2)
        self.assertEqual(turn.status, BotTurn.Status.DEFERRED)
        self.assertEqual(turn.failure_code, "timeout")
        self.assertIsNotNone(turn.next_retry_at)
        self.assertEqual(turn.retry_count, 0)
        self.assertEqual(self.sent, [])
        self.dispatch.reset_mock()
        self.assertEqual(tasks.scan_due_turns()["bindings"], [])
        BotTurn.objects.filter(pk=turn.pk).update(next_retry_at=timezone.now() - timedelta(seconds=1))
        scanned = tasks.scan_due_turns()
        self.assertIn(self.binding.pk, scanned["bindings"])
        self.dispatch.assert_called_once_with(args=[self.binding.pk])
        outcome2, _ = self._run_handle(model)
        self.assertEqual(outcome2, "sent")
        turn.refresh_from_db()
        self.assertEqual(turn.status, BotTurn.Status.SENT)
        self.assertEqual(model.calls, 3)
        self.assertEqual(self.sent, ["我在"])
        self.assertEqual(BotTurnDelivery.objects.filter(turn=turn).count(), 1)
        self.assertEqual(turn.retry_count, 1)

    def test_f04_429_waits_retry_after_without_immediate_retry(self):
        """429 不立即重试,next_retry_at 不早于 Retry-After;未到点不扫描。"""
        self._inbound("你好")
        model = ScriptedChatModel(side_effect=lambda index, _m: (_ for _ in ()).throw(
            _HttpFailure(429, {"Retry-After": "120"})))
        before = timezone.now()
        outcome, _ = self._run_handle(model)
        self.assertEqual(outcome, "deferred")
        turn = BotTurn.objects.get(binding=self.binding)
        self.assertEqual(model.calls, 1)
        self.assertEqual(turn.failure_code, "rate_limited")
        self.assertEqual(turn.failure_status, 429)
        self.assertEqual(turn.retry_count, 0)
        self.assertGreaterEqual(turn.next_retry_at, before + timedelta(seconds=119))
        self.assertEqual(tasks.scan_due_turns()["bindings"], [])
        self.assertEqual(self.sent, [])

    def test_f04_permanent_auth_failure_stops_and_records_status(self):
        """401 按鉴权失败停止自动重放,保留原因码与状态码。"""
        self._inbound("你好")
        model = ScriptedChatModel(side_effect=lambda index, _m: (_ for _ in ()).throw(
            _HttpFailure(401)))
        outcome, _ = self._run_handle(model)
        self.assertEqual(outcome, "failed")
        turn = BotTurn.objects.get(binding=self.binding)
        self.assertEqual(turn.status, BotTurn.Status.FAILED)
        self.assertEqual(turn.failure_code, "auth_failed")
        self.assertEqual(turn.failure_status, 401)
        self.assertIsNone(turn.next_retry_at)
        self.assertEqual(turn.retry_count, 0)
        self.assertEqual(model.calls, 1)
        self.assertEqual(tasks.scan_due_turns()["bindings"], [])
        self.assertEqual(tasks.handle_turn(self.binding.pk), "empty")
        self.assertEqual(model.calls, 1)

    def test_f04_5xx_retries_once_in_same_attempt(self):
        """5xx 尚未外呼工具时可立即再试一次,第二次成功直接发出。"""
        self._inbound("你好")

        def _side_effect(index, _model):
            if index == 0:
                raise _HttpFailure(503)
            return REPLY_OK

        model = ScriptedChatModel(side_effect=_side_effect)
        outcome, _ = self._run_handle(model)
        self.assertEqual(outcome, "sent")
        turn = BotTurn.objects.get(binding=self.binding)
        self.assertEqual(turn.status, BotTurn.Status.SENT)
        self.assertEqual(model.calls, 2)
        self.assertEqual(self.sent, ["我在"])

    def test_f04_retry_exhausted_sends_hint_once_after_budget_spent(self):
        """恢复次数耗尽标 failed/retry_exhausted,仅发一次固定提示。"""
        turn = self._turn(status=BotTurn.Status.DEFERRED, retry_count=3,
                          failure_code="timeout", failure_at=timezone.now(),
                          next_retry_at=timezone.now() - timedelta(seconds=1))
        model = ScriptedChatModel(REPLY_OK)
        outcome, _ = self._run_handle(model)
        self.assertEqual(outcome, "failed")
        turn.refresh_from_db()
        self.assertEqual(turn.status, BotTurn.Status.FAILED)
        self.assertEqual(turn.failure_code, "retry_exhausted")
        self.assertEqual(model.calls, 0)
        self.assertEqual(self.sent, [tasks.RETRY_EXHAUSTED_HINT])
        self.assertEqual(tasks.handle_turn(self.binding.pk), "empty")
        self.assertEqual(self.sent.count(tasks.RETRY_EXHAUSTED_HINT), 1)

    def test_f04_offline_checks_do_not_consume_retries_and_expire(self):
        """离线复查不消耗生成次数,超过有效期静默过期且不调模型。"""
        self._inbound("你好")
        model = ScriptedChatModel(REPLY_OK)
        with patch("bot.tasks.services.llm_available", return_value=False):
            outcome, _ = self._run_handle(model)
        self.assertEqual(outcome, "deferred")
        turn = BotTurn.objects.get(binding=self.binding)
        self.assertEqual(turn.status, BotTurn.Status.DEFERRED)
        self.assertEqual(turn.failure_code, "model_offline")
        self.assertEqual(turn.retry_count, 0)
        self.assertEqual(model.calls, 0)
        BotTurn.objects.filter(pk=turn.pk).update(
            created_at=timezone.now() - timedelta(hours=25),
            next_retry_at=timezone.now() - timedelta(seconds=1))
        with patch("bot.tasks.services.llm_available", return_value=False):
            outcome2, _ = self._run_handle(model)
        self.assertEqual(outcome2, "skipped")
        turn.refresh_from_db()
        self.assertEqual(turn.status, BotTurn.Status.SKIPPED)
        self.assertEqual(turn.skip_reason, "expired")
        self.assertEqual(model.calls, 0)
        self.assertEqual(self.sent, [])

    def test_f04_retry_after_beyond_validity_expires_immediately(self):
        """Retry-After 超过原始有效期时直接到期结束,不无限等待。"""
        self._inbound("你好")
        model = ScriptedChatModel(side_effect=lambda index, _m: (_ for _ in ()).throw(
            _HttpFailure(429, {"Retry-After": "172800"})))
        outcome, _ = self._run_handle(model)
        self.assertEqual(outcome, "skipped")
        turn = BotTurn.objects.get(binding=self.binding)
        self.assertEqual(turn.status, BotTurn.Status.SKIPPED)
        self.assertEqual(turn.skip_reason, "expired")
        self.assertEqual(turn.error, "rate_limited")
        self.assertEqual(self.sent, [])

    # --- F02 / F03: 并发认领、合并与旧令牌 ---

    def test_f02_active_lease_blocks_parallel_turn_and_new_message_waits(self):
        """有效租约期间新消息不并行生成;租约过期后才由新认领处理。"""
        old = self._turn("旧心情")
        BotTurn.objects.filter(pk=old.pk).update(
            status=BotTurn.Status.GENERATING, claim_token="old-token",
            lease_until=timezone.now() + timedelta(seconds=60))
        self._inbound("新心情")
        outcome = tasks.handle_turn(self.binding.pk)
        self.assertEqual(outcome, "busy")
        self.assertEqual(BotTurn.objects.filter(binding=self.binding).count(), 1)
        self.assertEqual(self.sent, [])
        BotTurn.objects.filter(pk=old.pk).update(
            lease_until=timezone.now() - timedelta(seconds=1))
        outcome2, _ = self._run_handle(ScriptedChatModel(REPLY_OK))
        self.assertEqual(outcome2, "sent")
        self.assertEqual(self.sent, ["我在"])
        self.assertEqual(BotTurn.objects.filter(binding=self.binding).count(), 2)

    def test_f03_expired_worker_cannot_write_terminal_or_send(self):
        """旧令牌在租约过期后写入影响零行,且不能发送新气泡。"""
        turn = self._turn("在吗")
        BotTurn.objects.filter(pk=turn.pk).update(
            status=BotTurn.Status.GENERATING, claim_token="old",
            lease_until=timezone.now() - timedelta(seconds=1))
        row = BotTurnDelivery.objects.create(
            turn=turn, ordinal=1, client_msg_id="bot-old-1", text="旧气泡",
            memory_revision=turn.memory_revision)
        ok, reason, _ids = tasks._send_delivery_rows(
            self.binding, turn, [row], token="old")
        self.assertFalse(ok)
        self.assertEqual(reason, "lease_lost")
        self.assertEqual(self.sent, [])
        self.assertFalse(recovery.mark_terminal(turn.pk, "old", BotTurn.Status.SENT))
        turn.refresh_from_db()
        self.assertEqual(turn.status, BotTurn.Status.GENERATING)
        self.assertEqual(turn.claim_token, "old")

    def test_f02_merge_older_deferred_text_and_repoint_events(self):
        """新消息到来时合并同绑定同会话的旧 deferred 文本并保持原消息关联。"""
        old_turn = self._turn("旧心情")
        old_msg_id = old_turn.user_msg_id
        old_event = BotInboundEvent.objects.create(
            im_msg_id=old_msg_id, binding=self.binding, from_user_id=self.user.pk,
            arrival_seq=1, kind="text", text="旧心情",
            status=BotInboundEvent.Status.PROCESSED, turn=old_turn)
        BotTurn.objects.filter(pk=old_turn.pk).update(
            status=BotTurn.Status.DEFERRED, failure_code="timeout",
            next_retry_at=timezone.now() + timedelta(seconds=30))
        self.arrival = 1
        new_event = self._inbound("新心情")
        outcome, _ = self._run_handle(ScriptedChatModel(REPLY_OK))
        self.assertEqual(outcome, "sent")
        absorbing = BotTurn.objects.exclude(pk=old_turn.pk).get(binding=self.binding)
        self.assertEqual(absorbing.user_text, "旧心情\n新心情")
        old_turn.refresh_from_db()
        self.assertEqual(old_turn.status, BotTurn.Status.SUPERSEDED)
        old_event.refresh_from_db()
        new_event.refresh_from_db()
        self.assertEqual(old_event.turn_id, absorbing.pk)
        self.assertEqual(new_event.turn_id, absorbing.pk)
        self.assertEqual(self.sent, ["我在"])

    def test_f03_new_claim_invalidates_old_worker_terminal_write(self):
        """新认领拿到租约后,旧进程终态条件更新影响零行。"""
        turn = self._turn("在吗")
        BotTurn.objects.filter(pk=turn.pk).update(
            status=BotTurn.Status.GENERATING, claim_token="old",
            lease_until=timezone.now() - timedelta(seconds=1))
        claimed = recovery.claim_turn(turn.pk)
        self.assertIsNotNone(claimed)
        self.assertNotEqual(claimed.claim_token, "old")
        self.assertFalse(recovery.mark_terminal(turn.pk, "old", BotTurn.Status.SENT))
        self.assertTrue(recovery.mark_terminal(
            turn.pk, claimed.claim_token, BotTurn.Status.SUPERSEDED,
            skip_reason="merged"))
        turn.refresh_from_db()
        self.assertEqual(turn.status, BotTurn.Status.SUPERSEDED)

    # --- F05 / F06: 入站表、事务回滚、重复与顺序 ---

    def test_f05_internal_endpoint_persists_before_commit_and_recovers_after_enqueue_failure(self):
        """入站先落 MySQL,提交后才尝试排队;排队失败仍能由数据库扫描找回。"""
        self.dispatch.side_effect = RuntimeError("broker down")
        with self.captureOnCommitCallbacks(execute=True):
            resp = self._post_internal(810001, "从微信来")
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(resp.json()["bot"], "accepted")
        event = BotInboundEvent.objects.get(im_msg_id=810001)
        self.assertEqual(event.status, BotInboundEvent.Status.PENDING)
        self.assertEqual(event.text, "从微信来")
        self.dispatch.side_effect = None
        scanned = tasks.scan_due_turns()
        self.assertIn(self.binding.pk, scanned["bindings"])
        outcome, _ = self._run_handle(ScriptedChatModel(REPLY_OK))
        self.assertEqual(outcome, "sent")
        event.refresh_from_db()
        turn = BotTurn.objects.get(binding=self.binding)
        self.assertEqual(event.turn_id, turn.pk)
        self.assertEqual(event.status, BotInboundEvent.Status.PROCESSED)
        self.assertEqual(event.text, "")
        self.assertEqual(turn.user_text, "从微信来")
        self.assertEqual(self.sent, ["我在"])

    def test_f05_storage_failure_returns_503_not_false_accept(self):
        """入站事件落库失败时返回可识别的服务错误,不能伪报 202。"""
        with patch("bot.internal.BotInboundEvent.objects.create",
                   side_effect=DatabaseError("insert failed")):
            resp = self._post_internal(810002, "丢了怎么办")
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["code"], 503)
        self.assertFalse(BotInboundEvent.objects.filter(im_msg_id=810002).exists())
        self.assertFalse(self.dispatch.called)

    def test_f05_turn_transaction_rollback_keeps_events_pending_for_single_retry(self):
        """建轮事务回滚后事件仍待处理,重试只建一个轮次并关联每条消息。"""
        self._inbound("第一条", msg_id=820001)
        self.arrival = 1
        self._inbound("第二条", msg_id=820002)
        with patch("bot.tasks.BotTurn.objects.create", side_effect=DatabaseError("boom")):
            with self.assertRaises(DatabaseError):
                tasks.handle_turn(self.binding.pk)
        self.assertEqual(BotTurn.objects.filter(binding=self.binding).count(), 0)
        self.assertEqual(BotInboundEvent.objects.filter(
            binding=self.binding, status=BotInboundEvent.Status.PENDING).count(), 2)
        outcome, _ = self._run_handle(ScriptedChatModel(REPLY_OK))
        self.assertEqual(outcome, "sent")
        self.assertEqual(BotTurn.objects.filter(binding=self.binding).count(), 1)
        turn = BotTurn.objects.get(binding=self.binding)
        events = list(BotInboundEvent.objects.filter(binding=self.binding).order_by("arrival_seq"))
        self.assertEqual([ev.turn_id for ev in events], [turn.pk, turn.pk])
        self.assertEqual(turn.user_text, "第一条\n第二条")
        self.assertEqual(self.sent, ["我在"])

    def test_f06_duplicate_in_batch_only_processes_unseen_in_order(self):
        """批内重复投递只返回 duplicate,不吞掉同批其他新消息,顺序正确。"""
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(internal.handle_new_message({
                "to_user_id": self.bot_user.pk, "from_user_id": self.user.pk,
                "preview": "一", "dedupe_key": "830001"}), "accepted")
            self.assertEqual(internal.handle_new_message({
                "to_user_id": self.bot_user.pk, "from_user_id": self.user.pk,
                "preview": "二", "dedupe_key": "830002"}), "accepted")
            self.assertEqual(internal.handle_new_message({
                "to_user_id": self.bot_user.pk, "from_user_id": self.user.pk,
                "preview": "三", "dedupe_key": "830003"}), "accepted")
            self.assertEqual(internal.handle_new_message({
                "to_user_id": self.bot_user.pk, "from_user_id": self.user.pk,
                "preview": "二-重复", "dedupe_key": "830002"}), "duplicate")
        self.assertEqual(BotInboundEvent.objects.filter(binding=self.binding).count(), 3)
        outcome, _ = self._run_handle(ScriptedChatModel(REPLY_OK))
        self.assertEqual(outcome, "sent")
        turn = BotTurn.objects.get(binding=self.binding)
        self.assertEqual(turn.user_text, "一\n二\n三")
        self.assertEqual(self.sent, ["我在"])
        self.assertFalse(BotInboundEvent.objects.filter(text__contains="重复").exists())

    def test_f06_duplicate_first_message_does_not_swallow_new_following(self):
        """首条消息已有旧轮次时,只跳过它并继续处理同批后面的新消息。"""
        existing = self._turn("已处理过", msg_id=840001)
        BotTurn.objects.filter(pk=existing.pk).update(status=BotTurn.Status.SENT,
                                                      bot_text="旧回复")
        BotInboundEvent.objects.create(
            im_msg_id=840001, binding=self.binding, from_user_id=self.user.pk,
            arrival_seq=1, kind="text", text="已处理过",
            status=BotInboundEvent.Status.PENDING)
        self.arrival = 1
        self._inbound("新的", msg_id=840002)
        outcome, _ = self._run_handle(ScriptedChatModel(REPLY_OK))
        self.assertEqual(outcome, "sent")
        turns = list(BotTurn.objects.filter(binding=self.binding).order_by("pk"))
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[1].user_msg_id, 840002)
        self.assertEqual(turns[1].user_text, "新的")
        old_event = BotInboundEvent.objects.get(im_msg_id=840001)
        self.assertEqual(old_event.status, BotInboundEvent.Status.PROCESSED)
        self.assertEqual(old_event.turn_id, existing.pk)
        self.assertEqual(self.sent, ["我在"])

    # --- F07: 逐气泡投递、幂等重试与中断归并 ---

    def test_f07_second_bubble_failure_resumes_from_second_without_model(self):
        """第一句确认后第二句失败:从第二句续发,模型与工具不增加、第一句不重发。"""
        self._inbound("你好")
        self.im_handler = lambda b, u, t, cid: ((False, None) if t == "第二句" and
                                                len(self.send_calls) == 2 else
                                                (self.sent.append(t) or (True, 9000 + len(self.sent))))
        model = ScriptedChatModel(
            '{"bubbles": ["第一句", "第二句"], "mood": 4}')
        with patch.object(tasks, "SEND_ATTEMPTS", 1):
            outcome, _ = self._run_handle(model)
        self.assertEqual(outcome, "deferred")
        turn = BotTurn.objects.get(binding=self.binding)
        rows = list(BotTurnDelivery.objects.filter(turn=turn).order_by("ordinal"))
        self.assertEqual([row.status for row in rows],
                         [BotTurnDelivery.Status.SENT, BotTurnDelivery.Status.FAILED])
        self.assertEqual(model.calls, 1)
        self.assertEqual(self.sent, ["第一句"])
        first_calls = [c["text"] for c in self.send_calls]
        self.assertEqual(first_calls, ["第一句", "第二句"])
        BotTurn.objects.filter(pk=turn.pk).update(
            next_retry_at=timezone.now() - timedelta(seconds=1))
        self.im_handler = None
        outcome2, _ = self._run_handle(model)
        self.assertEqual(outcome2, "sent")
        turn.refresh_from_db()
        self.assertEqual(turn.status, BotTurn.Status.SENT)
        self.assertEqual(model.calls, 1)
        self.assertEqual(self.sent, ["第一句", "第二句"])
        self.assertEqual(self.send_calls[1]["client_msg_id"],
                         self.send_calls[2]["client_msg_id"])
        self.assertEqual(self.send_calls[2]["text"], "第二句")
        self.assertEqual(rows[1].pk, BotTurnDelivery.objects.get(turn=turn, ordinal=2).pk)

    def test_f07_lost_ack_reuses_same_delivery_id_and_no_duplicate_visible(self):
        """IM 已落库但回包丢失:重试用同一投递 ID,IM 去重不产生第二条。"""
        inbound = self._inbound("你好")
        persisted: dict[str, int] = {}

        def _server(bot_user_id, user_id, text, client_msg_id=None):
            key = client_msg_id or text
            if key in persisted:
                return True, persisted[key]
            persisted[key] = 990001
            return (False, None) if len(persisted) == 1 else (True, persisted[key])

        self.im_handler = _server
        model = ScriptedChatModel(REPLY_OK)
        with patch.object(tasks, "SEND_ATTEMPTS", 1):
            outcome, _ = self._run_handle(model)
        self.assertEqual(outcome, "deferred")
        turn = BotTurn.objects.get(binding=self.binding)
        self.assertEqual(turn.status, BotTurn.Status.DEFERRED)
        BotTurn.objects.filter(pk=turn.pk).update(
            next_retry_at=timezone.now() - timedelta(seconds=1))
        outcome2, _ = self._run_handle(model)
        self.assertEqual(outcome2, "sent")
        self.assertEqual(len(persisted), 1)
        self.assertEqual(len(self.send_calls), 2)
        self.assertEqual(self.send_calls[0]["client_msg_id"],
                         self.send_calls[1]["client_msg_id"])
        self.assertEqual(BotTurnDelivery.objects.get(turn=turn).im_msg_id, 990001)
        self.assertEqual(BotTurnDelivery.objects.get(turn=turn).attempts, 2)
        self.assertEqual(model.calls, 1)
        self.assertEqual(inbound.im_msg_id, BotInboundEvent.objects.get(pk=inbound.pk).im_msg_id)

    def test_f07_success_without_message_id_is_confirmed_and_not_resent(self):
        """IM 成功但未返回消息 ID:记为已确认,不为了补 ID 重发。"""
        self._inbound("你好")
        self.im_handler = lambda b, u, t, cid: (True, None)
        outcome, model = self._run_handle(ScriptedChatModel(REPLY_OK))
        self.assertEqual(outcome, "sent")
        turn = BotTurn.objects.get(binding=self.binding)
        row = BotTurnDelivery.objects.get(turn=turn)
        self.assertEqual(row.status, BotTurnDelivery.Status.SENT)
        self.assertIsNone(row.im_msg_id)
        self.assertIsNone(turn.bot_msg_id)
        self.assertEqual(len(self.send_calls), 1)
        self.assertEqual(model.calls, 1)

    def test_f07_worker_crash_after_final_confirm_reconciles_side_effects_once(self):
        """最终确认后进程退出:扫描归并 sent,只补一次用量与记忆调度。"""
        turn = self._turn("在吗", status=BotTurn.Status.GENERATING)
        turn.prompt_tokens = 12
        turn.completion_tokens = 6
        turn.save(update_fields=["prompt_tokens", "completion_tokens"])
        BotTurnDelivery.objects.create(
            turn=turn, ordinal=1, client_msg_id="bot-crash-1", text="已经确认",
            status=BotTurnDelivery.Status.SENT, attempts=1, im_msg_id=777001,
            memory_revision=turn.memory_revision)
        BotTurn.objects.filter(pk=turn.pk).update(
            claim_token="dead", lease_until=timezone.now() - timedelta(seconds=1),
            usage_recorded=False, memory_scheduled=False)
        before = BotUsageDaily.objects.count()
        outcome, model = self._run_handle(ScriptedChatModel(REPLY_OK))
        self.assertEqual(outcome, "sent")
        turn.refresh_from_db()
        self.assertEqual(turn.status, BotTurn.Status.SENT)
        self.assertEqual(turn.bot_text, "已经确认")
        self.assertEqual(turn.bot_msg_id, 777001)
        self.assertEqual(model.calls, 0)
        self.assertEqual(BotUsageDaily.objects.count(), max(before, 1))
        self.assertEqual(self.memory_schedule.call_count, 1)
        self.assertTrue(turn.usage_recorded)
        self.assertTrue(turn.memory_scheduled)
        self.assertEqual(tasks.handle_turn(self.binding.pk), "empty")
        self.assertEqual(self.memory_schedule.call_count, 1)

    def test_f07_historical_failed_without_deliveries_not_auto_replayed(self):
        """历史 failed 无气泡进度:不进入到期扫描,只读盘点标为重复风险。"""
        turn = self._turn("旧消息", status=BotTurn.Status.FAILED, bot_text="旧正文")
        self.assertEqual(tasks.scan_due_turns()["bindings"], [])
        inventory = recovery.inventory_legacy_turns()
        self.assertIn(turn.pk, inventory["partial_or_unknown"])
        self.assertEqual(BotTurnDelivery.objects.filter(turn=turn).count(), 0)

    # --- F08: 发送期间失效 ---

    def test_f08_unbind_between_bubbles_cancels_remaining_and_marks_partial(self):
        """第一句后解绑:第二句不发,标注部分发送,后续历史只用已确认内容。"""
        self._inbound("你好")

        def _hook(bot_user_id, user_id, text, client_msg_id=None):
            self.sent.append(text)
            if len(self.sent) == 1:
                BotBinding.objects.filter(pk=self.binding.pk).update(
                    status=BotBinding.Status.CLOSED, updated_at=timezone.now())
            return True, 880100

        self.im_handler = _hook
        model = ScriptedChatModel('{"bubbles": ["第一句", "第二句"]}')
        outcome, _ = self._run_handle(model)
        self.assertEqual(outcome, "failed")
        self.assertEqual(self.sent, ["第一句"])
        turn = BotTurn.objects.get(binding=self.binding)
        self.assertEqual(turn.status, BotTurn.Status.FAILED)
        self.assertTrue(turn.partial_sent)
        self.assertEqual(turn.partial_reason, "unbound")
        self.assertEqual(turn.bot_text, "第一句")
        rows = list(BotTurnDelivery.objects.filter(turn=turn).order_by("ordinal"))
        self.assertEqual(rows[0].status, BotTurnDelivery.Status.SENT)
        self.assertEqual(rows[1].status, BotTurnDelivery.Status.CANCELLED)
        self.assertEqual(rows[1].error_code, "unbound")
        from .agent.prompts import history_messages
        history = "\n".join(str(item.content) for item in history_messages(self.binding, 10))
        self.assertIn("第一句", history)
        self.assertNotIn("第二句", history)

    def test_f08_memory_clear_between_bubbles_marks_partial_reason(self):
        """第一句后用户清空记忆(版本递增):取消剩余气泡并保留原因。"""
        self._inbound("你好")

        def _hook(bot_user_id, user_id, text, client_msg_id=None):
            self.sent.append(text)
            if len(self.sent) == 1:
                BotBinding.objects.filter(pk=self.binding.pk).update(
                    memory_revision=self.binding.memory_revision + 1)
            return True, 880101

        self.im_handler = _hook
        outcome, _ = self._run_handle(ScriptedChatModel('{"bubbles": ["一", "二"]}'))
        self.assertEqual(outcome, "failed")
        turn = BotTurn.objects.get(binding=self.binding)
        self.assertTrue(turn.partial_sent)
        self.assertEqual(turn.partial_reason, "memory_changed")
        self.assertEqual(self.sent, ["一"])
        rows = list(BotTurnDelivery.objects.filter(turn=turn).order_by("ordinal"))
        self.assertEqual(rows[1].status, BotTurnDelivery.Status.CANCELLED)
        self.assertEqual(rows[1].error_code, "memory_changed")

    def test_f08_knowledge_withdrawn_between_bubbles_cancels_old_content(self):
        """第一句后知识撤回:下一句不发旧正文,标记 knowledge_changed。"""
        turn = self._turn("清空记忆会删聊天记录吗？")
        BotTurn.objects.filter(pk=turn.pk).update(
            bot_text='{"bubbles": ["第一句", "第二句"], "mood": 4}',
            knowledge_version="v1")
        state = {"version": "v1"}

        def _version():
            return state["version"]

        def _hook(bot_user_id, user_id, text, client_msg_id=None):
            self.sent.append(text)
            if len(self.sent) == 1:
                state["version"] = "v2"
            return True, 880102

        self.im_handler = _hook
        turn.refresh_from_db()
        with patch.object(knowledge, "current_version_key", side_effect=_version):
            outcome = tasks._respond(self.binding, turn)
        self.assertEqual(outcome, "failed")
        turn.refresh_from_db()
        self.assertTrue(turn.partial_sent)
        self.assertEqual(turn.partial_reason, "knowledge_changed")
        self.assertEqual(self.sent, ["第一句"])

    # --- F09 / F10: 工具外呼不重放与日期 / 引用修正 ---

    def test_f09_tool_already_called_recovery_does_not_reinvoke_model(self):
        """存在工具执行记录但缺正文:按固定失败文案收尾,不再调模型/工具。"""
        turn = self._turn("今天到5月20日差几天？", status=BotTurn.Status.DEFERRED,
                          failure_code="timeout", retry_count=1,
                          next_retry_at=timezone.now() - timedelta(seconds=1))
        BotToolRun.objects.create(
            turn=turn, step=1, tool_name="date_diff", tool_version="2",
            policy_version="test", executor_type="mcp", server_key="cal",
            status=BotToolRun.Status.TIMEOUT)
        model = ScriptedChatModel(REPLY_OK)
        outcome, _ = self._run_handle(model)
        self.assertEqual(outcome, "sent")
        self.assertEqual(model.calls, 0)
        self.assertEqual(BotToolRun.objects.filter(turn=turn).count(), 1)
        turn.refresh_from_db()
        self.assertTrue(turn.degraded)
        self.assertEqual(turn.failure_code, "tool_outcome_unknown")
        self.assertEqual(self.sent, ["这次没能查到可靠的信息，稍后再试试吧。"])

    def test_f10_date_rebuild_uses_trusted_result_in_question_order(self):
        """T02 缺起始日期时整句重建;T05 多步按原话顺序核对、负号与 0 保留。"""
        results = [{"start": "2026-12-24", "end": "2027-05-20", "days": 147,
                    "query_start": "today", "query_end": "05-20"}]
        bubbles, code = facts.enforce_date_reply(
            ["从12月24号到2027年5月20号还有147天。"], results, [], "今天到5月20日还差几天？")
        self.assertEqual(code, "date_rebuilt")
        self.assertEqual(
            bubbles, ["从 2026 年 12 月 24 日到 2027 年 5 月 20 日，相差 147 天。"])
        multi = [
            {"start": "2027-06-01", "end": "2027-06-08", "days": 7,
             "query_start": "2027-06-01", "query_end": "2027-06-08"},
            {"start": "2027-05-01", "end": "2027-05-20", "days": 19,
             "query_start": "2027-05-01", "query_end": "2027-05-20"},
        ]
        kept, code2 = facts.enforce_date_reply(
            ["19天、7天。"], multi, [],
            "2027-05-01 到 2027-05-20、2027-06-01 到 2027-06-08 各相差几天？")
        self.assertIsNone(code2)
        self.assertEqual(kept, ["19天、7天。"])
        zero = [{"start": "2027-05-01", "end": "2027-05-01", "days": 0,
                 "query_start": "2027-05-01", "query_end": "2027-05-01"}]
        kept0, code0 = facts.enforce_date_reply(["0天。"], zero, [], "同日相差几天")
        self.assertIsNone(code0)
        self.assertEqual(kept0, ["0天。"])

    def test_date_guard_rebuilds_when_model_skips_date_tool(self):
        """模型漏调 date_diff 时服务端仍核对/重建,不把 507 天发出去。"""
        from datetime import datetime
        from datetime import timezone as dt_timezone
        from .agent.tools.handlers import date_diff as date_diff_module

        fixed = datetime(2026, 12, 29, 6, 0, tzinfo=dt_timezone.utc)
        turn = self._turn("帮我算一下从今天到 2027 年 5 月 20 日有多少天？")
        state = {
            "raw": '{"bubbles": ["从今天到 2027 年 5 月 20 日是 507 天。"], "mood": 4}',
            "turn_id": turn.pk, "binding_id": self.binding.pk, "messages": [],
        }
        with patch.object(date_diff_module, "_utcnow", return_value=fixed):
            out = finalize_module.finalize(state)
        self.assertEqual(out["route"], "output_filter")
        self.assertEqual(
            out["bubbles"],
            ["从 2026 年 12 月 29 日到 2027 年 5 月 20 日，相差 142 天。"])
        self.assertTrue(out["degraded"])
        self.assertEqual(out["degraded_code"], "date_rebuilt")
        self.assertEqual(BotToolRun.objects.filter(turn=turn).count(), 0)

    def test_date_guard_refuses_ambiguous_or_invalid_dates(self):
        """日期有歧义/非法时不猜:回固定拒答并标降级,不采用模型天数。"""
        from datetime import datetime
        from datetime import timezone as dt_timezone
        from .agent.tools.handlers import date_diff as date_diff_module

        fixed = datetime(2026, 12, 29, 6, 0, tzinfo=dt_timezone.utc)
        for text in ("今年5月1日到5月20日相差几天？",
                     "2027年2月30日到2027年3月1日相差几天？"):
            turn = self._turn(text)
            state = {"raw": '{"bubbles": ["19 天"], "mood": 4}',
                     "turn_id": turn.pk, "binding_id": self.binding.pk, "messages": []}
            with patch.object(date_diff_module, "_utcnow", return_value=fixed):
                out = finalize_module.finalize(state)
            self.assertEqual(out["bubbles"], [facts.DATE_FALLBACK])
            self.assertTrue(out["degraded"])
            self.assertEqual(out["degraded_code"], "date_tool_failed")

    def test_date_guard_leaves_ordinary_chat_untouched(self):
        """普通聊天不触发日期守卫,原气泡原样通过。"""
        turn = self._turn("今天好累啊")
        state = {"raw": '{"bubbles": ["抱抱,今天辛苦了。"], "mood": 4}',
                 "turn_id": turn.pk, "binding_id": self.binding.pk, "messages": []}
        out = finalize_module.finalize(state)
        self.assertEqual(out["bubbles"], ["抱抱,今天辛苦了。"])
        self.assertNotIn("degraded", out)
        self.assertEqual(out["route"], "output_filter")

    def test_f10_missing_citation_corrects_once_within_same_evidence(self):
        """缺来源编号只纠偏一次且不重新检索;第二次合法则后端拼引用并记降级。"""
        chunk = knowledge.EvidenceChunk(
            short_id="1", chunk_id=1, article_id=1, slug="memory", title="记忆",
            version=1, seq=1, section_path="设置", content="清空记忆不删除聊天记录。",
            citation="依据《记忆》· 设置")
        retrieval = knowledge.Retrieval(kind=knowledge.KIND_EVIDENCE, chunks=[chunk])
        module = SimpleNamespace(
            KIND_EVIDENCE=knowledge.KIND_EVIDENCE, KIND_CHAT=knowledge.KIND_CHAT,
            KIND_NO_EVIDENCE=knowledge.KIND_NO_EVIDENCE,
            Retrieval=knowledge.Retrieval, retrieve=lambda text: retrieval,
            valid_sources=knowledge.valid_sources,
            attach_citations=knowledge.attach_citations,
            fallback_reply=knowledge.fallback_reply,
            contains_url=knowledge.contains_url,
            evidence_still_valid=lambda value: True,
            current_version_key=lambda: "v1",
        )
        turn = self._turn("清空记忆会删聊天记录吗？")
        budget = TurnBudget(started_at=0.0, enhanced=True, max_model_calls=4)
        budget.started_at = __import__("time").monotonic()
        state = {"raw": '{"bubbles": ["不会删除。"]}', "retrieval": retrieval,
                 "budget": budget, "turn_id": turn.pk, "binding_id": self.binding.pk,
                 "messages": []}
        first = finalize_module.finalize(state, knowledge_module=module)
        self.assertEqual(first["route"], "regenerate")
        self.assertTrue(first["citation_retried"])
        state.update(first)
        state["raw"] = '{"bubbles": ["不会删除。"], "source_ids": ["1"]}'
        second = finalize_module.finalize(state, knowledge_module=module)
        self.assertEqual(second["route"], "output_filter")
        self.assertTrue(second["bubbles"][-1].endswith("依据《记忆》· 设置"))
        self.assertTrue(second["degraded"])
        self.assertEqual(second["failure_code"], "invalid_citation")
        bad_state = dict(state, raw='{"bubbles": ["答"], "source_ids": ["9"]}',
                         citation_retried=False)
        bad = finalize_module.finalize(bad_state, knowledge_module=module)
        self.assertEqual(bad["route"], "output_filter")
        self.assertEqual(bad["bubbles"], [knowledge.FALLBACK_NO_CITATION])
        url_state = dict(state, raw='{"bubbles": ["看 https://example.com"], "source_ids": ["1"]}',
                         citation_retried=False)
        url_bad = finalize_module.finalize(url_state, knowledge_module=module)
        self.assertEqual(url_bad["bubbles"], [knowledge.FALLBACK_NO_CITATION])
