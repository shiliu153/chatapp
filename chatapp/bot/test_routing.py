"""搭子 P1-E 主备模型路由测试。

设计要点:
    1. 用真实 ``handle_turn`` / 模拟 IM / 按配置分发的假模型验证:可恢复故障切换一次、
       主备双失败、429、鉴权失败不切换、仅记录模式、熔断后直接切备用、关闭开关恢复原路径;
    2. 校验候选资格(启用、出站、数据范围、真实评测及版本锁定、工具能力)与每配置熔断
       (连续 3 次 / 60 秒 / 半开单探测);
    3. 校验 Ops 页面权限、保存预检、一键停用与模型数据处理范围保存。

文件信息:
    文件名称          bot/test_routing.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-E 主备路由、候选资格、熔断与 Ops 测试
"""

import ipaddress
import time
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User

from . import crypto, eval_snapshot, revisions, routing, services, tasks
from .agent import replay
from .agent.fakes import ScriptedChatModel
from .agent.nodes import generation
from .agent.state import TurnBudget
from .models import (BotBinding, BotEvalRun, BotInboundEvent, BotInstance,
                     BotModelConfig, BotModelRoute, BotPersona, BotSession,
                     BotTurn, BotTurnTrace, BotUsageDaily)

SECRET = "routing-test-secret-0123456789abcdef-ok"
REPLY_OK = '{"bubbles": ["我在"], "mood": 4}'


class _HttpFailure(Exception):
    """带状态码的假上游异常。"""

    def __init__(self, status_code=500):
        """记录状态码。"""
        super().__init__(f"http {status_code}")
        self.status_code = status_code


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


def _public_dns():
    """把主机名解析成固定公网地址(不依赖真实 DNS)。"""
    return [ipaddress.ip_address("93.184.216.34")]


class RoutingFlowMixin:
    """主备路由测试公共夹具:两个模型配置、合格评测、绑定与模拟 IM。"""

    def setUp(self):
        """建用户、bot、绑定、主备配置、合格评测与路由相关 patch。"""
        cache.clear()
        self.user = User.objects.create_user(phone="13900008501")
        self.bot_user = User.objects.create_user(phone="13900008502")
        persona, _ = BotPersona.objects.get_or_create(
            slug="xiaoman", version=1,
            defaults={"gender": BotPersona.Gender.FEMALE, "age": 25,
                      "occupations": ["插画师"], "avatar_pool": ["a.webp"],
                      "tagline": "树洞"})
        self.instance = BotInstance.objects.create(
            user=self.bot_user, persona=persona, display_name="林夏-路由",
            city="绍兴", occupation="插画师")
        self.binding = BotBinding.objects.create(
            user=self.user, instance=self.instance, agent_enabled=True)
        self.primary = BotModelConfig.objects.create(
            chat_base_url="https://api.example.com/v1", chat_model="primary-model",
            chat_api_key_cipher=crypto.encrypt_secret("sk-primary"), is_default=True,
            tools_verified=True)
        self.backup = BotModelConfig.objects.create(
            chat_base_url="https://api.example.com/v1", chat_model="backup-model",
            chat_api_key_cipher=crypto.encrypt_secret("sk-backup"),
            is_default=False, tools_verified=True)
        services.record_probe(self.primary.pk, True)
        services.record_probe(self.backup.pk, True)
        services.rebuild_uids()
        self.session = BotSession.objects.create(binding=self.binding, seq=1)
        self.sent = []
        self.send_calls = []
        self.msg_seq = 860000
        self.arrival = 0
        self._patch("bot.tasks.handle_turn.apply_async")
        self._patch("im.tasks.typing_now", return_value=True)
        self._patch("im.tasks.mark_read_now", return_value=True)
        self._patch("bot.tasks._sleep")
        self._patch("bot.tasks._schedule_memory")
        self._patch("bot.tasks._send_exhausted_hint", return_value=False)
        self._patch("im.tasks.send_text_to_user_now_with_id", side_effect=self._im_send)
        self._patch("bot.outbound.resolve_host", return_value=_public_dns())
        self._make_eval(self.backup)

    def _patch(self, target, **kwargs):
        """启动一个测试内 patch 并登记清理。"""
        patcher = patch(target, **kwargs)
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def _im_send(self, bot_user_id, user_id, text, client_msg_id=None):
        """模拟 IM 发送并返回确认 id。"""
        self.send_calls.append({"text": text, "client_msg_id": client_msg_id})
        self.sent.append(text)
        return True, 870000 + len(self.sent)

    def _next_msg_id(self):
        """生成递增的合成消息 id。"""
        self.msg_seq += 1
        return self.msg_seq

    def _inbound(self, text="在吗"):
        """落一条待处理入站事件。"""
        self.arrival += 1
        return BotInboundEvent.objects.create(
            im_msg_id=str(self._next_msg_id()), binding=self.binding,
            from_user_id=self.user.pk, arrival_seq=self.arrival, kind="text",
            text=text, status=BotInboundEvent.Status.PENDING)

    def _make_eval(self, config, *, total=4, passed=4, failed=0, untested=0):
        """为模型配置建一条已完成的真实对话评测运行。"""
        snapshot = eval_snapshot.build_snapshot(model_mode="real", config=config)
        return BotEvalRun.objects.create(
            mode=BotEvalRun.Mode.REAL, kind=BotEvalRun.Kind.CHAT,
            status=BotEvalRun.Status.COMPLETED, model_config=config,
            snapshot=snapshot, snapshot_digest=snapshot.get("snapshot_digest") or "",
            summary={"total": total, "passed": passed, "failed": failed,
                     "untested": untested},
            ended_at=timezone.now(), heartbeat_at=timezone.now())

    def _route(self, mode="gray", *, purpose="chat", **fields):
        """建一条路由配置并在灰度模式下加入当前绑定。"""
        values = {"purpose": purpose, "primary": self.primary,
                  "backup": self.backup, "mode": mode}
        values.update(fields)
        route = BotModelRoute.objects.create(**values)
        if purpose == "chat" and mode == "gray":
            route.gray_bindings.add(self.binding)
        return route

    def _run(self, primary_model, backup_model):
        """用按配置分发的假模型跑一轮 ``handle_turn``。"""
        def _build(config, budget=None):
            """按当前配置返回对应的假模型。"""
            if config.pk == self.primary.pk:
                return primary_model
            if config.pk == self.backup.pk:
                return backup_model
            raise AssertionError(f"unexpected config {getattr(config, 'pk', None)}")

        with patch("bot.agent.nodes.generation.build_chat_model", side_effect=_build):
            return tasks.handle_turn(self.binding.pk)

    def _latest_trace(self):
        """取当前绑定最新一条追踪记录。"""
        return BotTurnTrace.objects.filter(turn__binding=self.binding).order_by("-id").first()


@override_settings(BOT_ENABLED=True, BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET,
                   BOT_MEMORY_ENABLED=False,
                   IM_SELF_INTERNAL_SECRET="internal-secret-0123456789abcdef-ok")
class RoutingFlowTests(RoutingFlowMixin, TestCase):
    """主备切换执行、禁止场景、熔断与评测锁定。"""

    def test_recoverable_timeout_switches_once_to_backup(self):
        """主模型超时后只用备用请求替代重试,同轮最多切换一次并记入追踪与用量。"""
        self._route()
        self._inbound("在吗")
        primary = ScriptedChatModel(side_effect=TimeoutError())
        backup = ScriptedChatModel(REPLY_OK, prompt_tokens=5, completion_tokens=3,
                                   model="backup-model")
        outcome = self._run(primary, backup)
        self.assertEqual(outcome, "sent")
        self.assertEqual(self.sent, ["我在"])
        self.assertEqual((primary.calls, backup.calls), (1, 1))
        turn = BotTurn.objects.get(binding=self.binding)
        self.assertEqual(turn.model, "backup-model")
        self.assertEqual(turn.status, BotTurn.Status.SENT)
        trace = BotTurnTrace.objects.get(turn=turn)
        self.assertEqual(trace.switch_calls, 1)
        self.assertEqual(trace.failed_calls, 1)
        self.assertEqual(trace.model_calls, 2)
        route_events = [event for event in trace.events
                        if event.get("stage") == "route"
                        and event.get("outcome") == "switch"]
        self.assertEqual(len(route_events), 1)
        usage = BotUsageDaily.objects.get(instance=self.instance)
        self.assertEqual(usage.switch_calls, 1)
        self.assertEqual(usage.failed_calls, 1)

    def test_both_primary_and_backup_fail_no_extra_retry(self):
        """主备都超时:只切换一次,不继续重试,进入 P0 deferred 并计两次失败调用。"""
        self._route()
        self._inbound("在吗")
        primary = ScriptedChatModel(side_effect=TimeoutError())
        backup = ScriptedChatModel(side_effect=TimeoutError())
        outcome = self._run(primary, backup)
        self.assertEqual(outcome, "deferred")
        self.assertEqual(self.sent, [])
        self.assertEqual((primary.calls, backup.calls), (1, 1))
        turn = BotTurn.objects.get(binding=self.binding)
        self.assertEqual(turn.status, BotTurn.Status.DEFERRED)
        self.assertEqual(turn.failure_code, "timeout")
        trace = BotTurnTrace.objects.get(turn=turn)
        self.assertEqual(trace.switch_calls, 1)
        self.assertEqual(trace.model_calls, 2)
        self.assertEqual(trace.failed_calls, 2)
        usage = BotUsageDaily.objects.get(instance=self.instance)
        self.assertEqual(usage.switch_calls, 1)
        self.assertEqual(usage.failed_calls, 2)

    def test_rate_limited_429_switches_to_backup(self):
        """429 属于允许恢复故障,由备用请求替代等待。"""
        self._route()
        self._inbound("在吗")
        primary = ScriptedChatModel(side_effect=_HttpFailure(429))
        backup = ScriptedChatModel(REPLY_OK, model="backup-model")
        outcome = self._run(primary, backup)
        self.assertEqual(outcome, "sent")
        self.assertEqual((primary.calls, backup.calls), (1, 1))
        trace = self._latest_trace()
        self.assertEqual(trace.switch_calls, 1)

    def test_auth_error_does_not_switch(self):
        """401 鉴权失败禁止借备用模型绕过,不调用备用。"""
        self._route()
        self._inbound("在吗")
        primary = ScriptedChatModel(side_effect=_HttpFailure(401))
        backup = ScriptedChatModel(REPLY_OK, model="backup-model")
        outcome = self._run(primary, backup)
        self.assertEqual(outcome, "failed")
        self.assertEqual(backup.calls, 0)
        trace = self._latest_trace()
        self.assertEqual(trace.switch_calls, 0)
        self.assertEqual(usage_switches(self.instance), 0)

    def test_observe_mode_records_eligibility_without_backup_call(self):
        """仅记录模式记录符合切换条件,但不发送备用请求,主模型仍走 P0 重试。"""
        self._route(mode="observe")
        self._inbound("在吗")
        primary = ScriptedChatModel(side_effect=TimeoutError())
        backup = ScriptedChatModel(REPLY_OK, model="backup-model")
        outcome = self._run(primary, backup)
        self.assertEqual(outcome, "deferred")
        self.assertEqual(backup.calls, 0)
        self.assertEqual(primary.calls, 2)
        trace = self._latest_trace()
        self.assertEqual(trace.switch_calls, 0)
        observes = [event for event in trace.events
                    if event.get("stage") == "route"
                    and event.get("outcome") == "observe"]
        self.assertTrue(observes)
        self.assertTrue(any(event.get("meta", {}).get("eligible") is True
                            for event in observes))
        self.assertEqual(usage_switches(self.instance), 0)

    def test_observe_mode_records_primary_ok_on_healthy_success(self):
        """仅记录模式主模型健康成功也留一条 route 事件,不发备用请求。"""
        self._route(mode="observe")
        self._inbound("在吗")
        primary = ScriptedChatModel(REPLY_OK, model="primary-model")
        backup = ScriptedChatModel(REPLY_OK, model="backup-model")
        outcome = self._run(primary, backup)
        self.assertEqual(outcome, "sent")
        self.assertEqual((primary.calls, backup.calls), (1, 0))
        trace = self._latest_trace()
        self.assertEqual(trace.switch_calls, 0)
        events = [event for event in trace.events
                  if event.get("stage") == "route"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].get("outcome"), "observe")
        meta = events[0].get("meta", {})
        self.assertEqual(meta.get("reason"), "primary_ok")
        self.assertIs(meta.get("eligible"), False)
        self.assertEqual(meta.get("mode"), "observe")
        self.assertEqual(usage_switches(self.instance), 0)

    def test_route_off_healthy_success_records_no_route_event(self):
        """路由关闭时不写 route 事件,保持无噪音。"""
        self._inbound("在吗")
        primary = ScriptedChatModel(REPLY_OK, model="primary-model")
        backup = ScriptedChatModel(REPLY_OK, model="backup-model")
        outcome = self._run(primary, backup)
        self.assertEqual(outcome, "sent")
        trace = self._latest_trace()
        self.assertFalse([event for event in trace.events
                          if event.get("stage") == "route"])

    def test_breaker_open_switches_without_calling_primary(self):
        """主配置连续三次符合条件失败后熔断,下一轮直接切换备用且不调用主模型。"""
        self._route()
        for _ in range(3):
            routing.record_failure(self.primary, "timeout")
        self.assertEqual(routing.circuit_status(self.primary.pk)["state"], "open")
        self._inbound("在吗")
        primary = ScriptedChatModel(REPLY_OK, model="primary-model")
        backup = ScriptedChatModel(REPLY_OK, model="backup-model")
        outcome = self._run(primary, backup)
        self.assertEqual(outcome, "sent")
        self.assertEqual((primary.calls, backup.calls), (0, 1))
        trace = self._latest_trace()
        self.assertEqual(trace.switch_calls, 1)
        self.assertEqual(trace.model_calls, 1)
        # 备用成功只清零备用自己的熔断;主用保持暂停,待冷却后半开探测成功再清零
        self.assertEqual(routing.circuit_status(self.primary.pk)["state"], "open")
        self.assertEqual(routing.circuit_status(self.backup.pk)["state"], "closed")
        routing.record_success(self.primary)
        self.assertEqual(routing.circuit_status(self.primary.pk)["state"], "closed")

    def test_tools_executed_blocks_switch(self):
        """已有工具执行记录时禁止切换,返回固定兜底且不调用备用。"""
        self._route()
        primary = ScriptedChatModel(side_effect=TimeoutError())
        backup = ScriptedChatModel(REPLY_OK, model="backup-model")
        state = {
            "binding_id": self.binding.pk, "turn_id": None,
            "config": self.primary, "config_id": self.primary.pk,
            "budget": TurnBudget.for_binding(self.binding),
            "messages": [], "usage": {}, "guard": "pass",
            "tool_run": {"name": "date_diff", "status": "succeeded"},
        }
        with patch("bot.agent.nodes.generation.build_chat_model",
                   side_effect=lambda config, budget=None: (
                       primary if config.pk == self.primary.pk else backup)):
            result = generation.call_model(state)
        self.assertEqual(result.get("status"), "final")
        self.assertEqual(result.get("failure_code"), "tool_outcome_unknown")
        self.assertEqual(backup.calls, 0)
        self.assertEqual(primary.calls, 1)

    def test_memory_revision_change_blocks_switch(self):
        """主模型调用期间记忆版本变化时禁止切换,备用不被调用。"""
        self._route()
        self._inbound("在吗")

        def _fail_after_bump(index, _model):
            """首次调用时递增绑定记忆版本再抛超时。"""
            if index == 0:
                revisions.bump(self.binding.pk)
                raise TimeoutError()
            raise TimeoutError()

        primary = ScriptedChatModel(side_effect=_fail_after_bump)
        backup = ScriptedChatModel(REPLY_OK, model="backup-model")
        outcome = self._run(primary, backup)
        self.assertEqual(outcome, "deferred")
        self.assertEqual(backup.calls, 0)
        trace = self._latest_trace()
        self.assertEqual(trace.switch_calls, 0)
        blocked = [event for event in trace.events
                   if event.get("stage") == "route"
                   and event.get("outcome") == "blocked"]
        self.assertTrue(any(event.get("meta", {}).get("reason") == "context_changed"
                            for event in blocked))

    def test_backup_disabled_mid_turn_blocks_switch(self):
        """主模型调用期间备用被停用:重新校验发现后不切换,回 P0 路径。"""
        self._route()
        self._inbound("在吗")

        def _disable_backup_then_fail(index, _model):
            """首次调用时从库里停用备用配置,再抛超时。"""
            if index == 0:
                BotModelConfig.objects.filter(pk=self.backup.pk).update(enabled=False)
            raise TimeoutError()

        primary = ScriptedChatModel(side_effect=_disable_backup_then_fail)
        backup = ScriptedChatModel(REPLY_OK, model="backup-model")
        outcome = self._run(primary, backup)
        self.assertEqual(outcome, "deferred")
        self.assertEqual(backup.calls, 0)
        trace = self._latest_trace()
        self.assertEqual(trace.switch_calls, 0)
        blocked = [event for event in trace.events
                   if event.get("stage") == "route"
                   and event.get("outcome") == "blocked"]
        self.assertTrue(any(event.get("meta", {}).get("reason") == "backup_disabled"
                            for event in blocked))

    def test_half_open_recovery_returns_to_primary(self):
        """冷却结束后的半开探测成功清零熔断,下一轮灰度内重新使用主用。"""
        self._route()
        for _ in range(3):
            routing.record_failure(self.primary, "timeout")
        self.assertEqual(routing.circuit_status(self.primary.pk)["state"], "open")
        cache.set(f"bot:route:pause:{self.primary.pk}", str(time.time() - 1), 60)
        self.assertEqual(routing.circuit_status(self.primary.pk)["state"], "half_open")
        self._inbound("在吗")
        primary = ScriptedChatModel(REPLY_OK, model="primary-model")
        backup = ScriptedChatModel(REPLY_OK, model="backup-model")
        outcome = self._run(primary, backup)
        self.assertEqual(outcome, "sent")
        self.assertEqual((primary.calls, backup.calls), (1, 0))
        self.assertEqual(self._latest_trace().switch_calls, 0)
        self.assertEqual(routing.circuit_status(self.primary.pk)["state"], "closed")

    def test_route_off_restores_primary_path(self):
        """路由关闭时完全走 P0 原路径:主模型重试一次成功,不调用备用。"""
        self._route(mode="off")
        self._inbound("在吗")

        def _flaky(index, _model):
            """首次超时,第二次成功。"""
            if index == 0:
                raise TimeoutError()
            return REPLY_OK

        primary = ScriptedChatModel(side_effect=_flaky, model="primary-model")
        backup = ScriptedChatModel(REPLY_OK, model="backup-model")
        outcome = self._run(primary, backup)
        self.assertEqual(outcome, "sent")
        self.assertEqual((primary.calls, backup.calls), (2, 0))
        self.assertEqual(self._latest_trace().switch_calls, 0)

    def test_budget_exhausted_blocks_switch(self):
        """模型调用次数预算耗尽时不切换备用,直接走 P0 终态。"""
        self._route()
        self._inbound("在吗")
        primary = ScriptedChatModel(side_effect=TimeoutError())
        backup = ScriptedChatModel(REPLY_OK, model="backup-model")
        with self.settings(BOT_TURN_MAX_MODEL_CALLS=1):
            outcome = self._run(primary, backup)
        self.assertEqual(outcome, "deferred")
        self.assertEqual((primary.calls, backup.calls), (1, 0))
        trace = self._latest_trace()
        self.assertEqual(trace.switch_calls, 0)
        blocked = [event for event in trace.events
                   if event.get("stage") == "route"
                   and event.get("outcome") == "blocked"]
        self.assertTrue(any(event.get("meta", {}).get("reason") == "budget_exhausted"
                            for event in blocked))

    def test_cost_cap_exceeded_blocks_switch(self):
        """配置单轮费用上限且估算超限时禁止切换。"""
        self._route(max_turn_cost_micros=1)
        self._inbound("在吗")
        primary = ScriptedChatModel(side_effect=TimeoutError())
        backup = ScriptedChatModel(REPLY_OK, model="backup-model")
        with self.settings(BOT_PRICE_INPUT_PER_1K=1, BOT_PRICE_OUTPUT_PER_1K=1):
            outcome = self._run(primary, backup)
        self.assertEqual(outcome, "deferred")
        self.assertEqual(backup.calls, 0)
        trace = self._latest_trace()
        self.assertEqual(trace.switch_calls, 0)
        blocked = [event for event in trace.events
                   if event.get("stage") == "route"
                   and event.get("outcome") == "blocked"]
        self.assertTrue(any(event.get("meta", {}).get("reason") == "cost_exceeded"
                            for event in blocked))

    def test_circuit_opens_after_three_failures_and_half_open_allows_one_probe(self):
        """连续 3 次失败暂停 60 秒;半开只放行一个探测,失败重开,成功清零。"""
        now = time.time()
        for _ in range(2):
            routing.record_failure(self.primary, "timeout")
        self.assertEqual(routing.circuit_status(self.primary.pk)["state"], "closed")
        routing.record_failure(self.primary, "timeout")
        status = routing.circuit_status(self.primary.pk)
        self.assertEqual(status["state"], "open")
        self.assertGreater(status["retry_after_ms"], 0)
        self.assertEqual(routing.admit_request(self.primary),
                         (False, routing.REASON_CIRCUIT_OPEN))
        with patch("bot.routing.time.time", return_value=now + 61):
            self.assertEqual(routing.circuit_status(self.primary.pk)["state"], "half_open")
            self.assertEqual(routing.admit_request(self.primary), (True, ""))
            self.assertEqual(routing.admit_request(self.primary),
                             (False, routing.REASON_HALF_OPEN_BUSY))
            routing.record_failure(self.primary, "timeout")
            self.assertEqual(routing.circuit_status(self.primary.pk)["state"], "open")
        routing.record_success(self.primary)
        self.assertEqual(routing.circuit_status(self.primary.pk)["state"], "closed")

    def test_evaluation_lock_and_purpose_primary_selection(self):
        """评测锁定下路由不生效;抽取按配置主用选择,路由关闭回退默认配置。"""
        self._route(mode="observe", purpose="extract", primary=self.backup,
                    backup=self.primary)
        self.assertEqual(routing.primary_config(routing.PURPOSE_EXTRACT).pk, self.backup.pk)
        self.assertEqual(routing.primary_config(routing.PURPOSE_SUMMARY).pk, self.primary.pk)
        with routing.evaluation_locked():
            self.assertTrue(routing.is_evaluation_locked())
            self.assertIsNone(routing.active_route(routing.PURPOSE_CHAT))
            self.assertEqual(routing.primary_config(routing.PURPOSE_EXTRACT).pk,
                             self.primary.pk)
        self.assertEqual(routing.primary_config(routing.PURPOSE_EXTRACT).pk, self.backup.pk)

    def test_candidate_qualification_and_version_lock(self):
        """候选校验逐项检查启用、出站、数据范围、真实评测与版本锁定、工具能力。"""
        route = self._route(mode="gray")
        ok = routing.evaluate_backup(route, purpose="chat", require_health=True)
        self.assertTrue(ok["ok"], ok["reasons"])
        self.backup.data_scope = "extract"
        result = routing.evaluate_backup(route, purpose="chat", require_health=True)
        self.assertIn(routing.REASON_DATA_SCOPE, result["reasons"])
        self.backup.data_scope = "chat,extract,summary"
        old_url = self.backup.chat_base_url
        self.backup.chat_base_url = "http://127.0.0.1/v1"
        result = routing.evaluate_backup(route, purpose="chat", require_health=True)
        self.assertIn(routing.REASON_OUTBOUND_BLOCKED, result["reasons"])
        self.backup.chat_base_url = old_url
        self.backup.enabled = False
        result = routing.evaluate_backup(route, purpose="chat", require_health=True)
        self.assertIn(routing.REASON_BACKUP_DISABLED, result["reasons"])
        self.backup.enabled = True
        self.backup.tools_verified = False
        result = routing.evaluate_backup(route, purpose="chat", need_tools=True,
                                         require_health=True)
        self.assertIn(routing.REASON_TOOLS_UNVERIFIED, result["reasons"])
        result = routing.evaluate_backup(route, purpose="chat", need_tools=True,
                                         require_health=True, resolve_outbound=False)
        self.assertTrue(any(item["key"] == "outbound" for item in result["checks"]))
        # 修改配置(更新时间变化)后评测快照版本过期
        self.backup.tools_verified = True
        self.backup.save()
        result = routing.evaluate_backup(route, purpose="chat", require_health=True)
        self.assertIn(routing.REASON_EVAL_STALE, result["reasons"])

    def test_eval_that_is_not_fully_passed_or_has_untested_is_rejected(self):
        """评测有失败项或未测项时不判通过;脚本模式评测不算数。"""
        self.backup.tools_verified = True
        self.backup.save()
        BotEvalRun.objects.filter(model_config=self.backup).delete()
        run = self._make_eval(self.backup, total=3, passed=2, failed=1, untested=0)
        result = routing.qualifying_eval(self.backup)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], routing.REASON_EVAL_NOT_PASSED)
        run.summary = {"total": 3, "passed": 3, "failed": 0, "untested": 1}
        run.save(update_fields=["summary"])
        result = routing.qualifying_eval(self.backup)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], routing.REASON_EVAL_INCOMPLETE)
        BotEvalRun.objects.filter(model_config=self.backup).delete()
        scripted = BotEvalRun.objects.create(
            mode=BotEvalRun.Mode.SCRIPTED, kind=BotEvalRun.Kind.CHAT,
            status=BotEvalRun.Status.COMPLETED, model_config=None,
            summary={"total": 1, "passed": 1, "failed": 0, "untested": 0})
        self.assertEqual(routing.qualifying_eval(self.backup)["reason"],
                         routing.REASON_EVAL_MISSING)
        self.assertEqual(scripted.status, BotEvalRun.Status.COMPLETED)

    def test_normalize_data_scope(self):
        """数据处理范围归一化拒绝未知用途与空值。"""
        self.assertEqual(routing.normalize_data_scope(" summary，chat ")[0],
                         "chat,summary")
        scope, error = routing.normalize_data_scope("chat,unknown")
        self.assertEqual(scope, "")
        self.assertIn("unknown", error)
        self.assertTrue(routing.normalize_data_scope("")[1])

    def test_replay_context_is_locked(self):
        """回放上下文通过 evaluation_locked 关闭路由。"""
        self._route(mode="observe", purpose="chat", primary=self.backup,
                    backup=self.primary)
        with routing.evaluation_locked():
            self.assertTrue(routing.is_evaluation_locked())
            self.assertIsNone(routing.active_route(routing.PURPOSE_CHAT))
        self.assertIsNotNone(replay)
        self.assertEqual(replay.GRADING_VERSION, eval_snapshot.GRADING_VERSION)


def usage_switches(instance):
    """读取实例当天用量表的切换调用计数(无记录时为 0)。

    参数说明:
        instance: ``BotInstance`` 实例。

    返回参数:
        切换调用次数整数;没有用量行时为 0。

    使用示例:
        ``usage_switches(self.instance)``
    """
    row = BotUsageDaily.objects.filter(instance=instance).first()
    return int(row.switch_calls) if row is not None else 0


@override_settings(BOT_ENABLED=True, BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET,
                   BOT_MEMORY_ENABLED=False,
                   IM_SELF_INTERNAL_SECRET="internal-secret-0123456789abcdef-ok")
class RoutingOpsTests(RoutingFlowMixin, TestCase):
    """Ops 主备路由页面、权限、保存预检、一键停用与数据处理范围编辑。"""

    def test_routes_page_permissions_and_save_requires_route_eval(self):
        """查看要 view_eval;保存要 route_eval;普通设备账号 403。"""
        viewer = _staff("13900008601", "view_eval")
        low = _staff("13900008602")
        self.client.force_login(low)
        self.assertEqual(self.client.get(reverse("ops:bot_routes")).status_code, 403)
        self.client.force_login(viewer)
        resp = self.client.get(reverse("ops:bot_routes"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "主备路由")
        payload = {"purpose": "chat", "primary_id": self.primary.pk,
                   "backup_id": self.backup.pk, "mode": "gray",
                   "gray_bindings": str(self.binding.pk)}
        self.assertEqual(self.client.post(reverse("ops:bot_routes_save"), payload).status_code,
                         403)
        self.assertFalse(BotModelRoute.objects.exists())

    def test_save_gray_route_validates_and_persists(self):
        """合格候选可保存灰度模式;未通过评测的候选被拒绝且不改库。"""
        router = _staff("13900008603", "view_eval", "route_eval")
        self.client.force_login(router)
        payload = {"purpose": "chat", "primary_id": self.primary.pk,
                   "backup_id": self.backup.pk, "mode": "gray",
                   "gray_bindings": str(self.binding.pk),
                   "max_turn_cost_yuan": "0.50"}
        resp = self.client.post(reverse("ops:bot_routes_save"), payload)
        self.assertEqual(resp.status_code, 302)
        route = BotModelRoute.objects.get(purpose="chat")
        self.assertEqual(route.mode, BotModelRoute.Mode.GRAY)
        self.assertEqual(route.max_turn_cost_micros, 500000)
        self.assertEqual(list(route.gray_bindings.values_list("pk", flat=True)),
                         [self.binding.pk])
        self.assertEqual(route.updated_by_id, router.pk)
        bad = BotModelConfig.objects.create(
            chat_base_url="https://api.example.com/v1", chat_model="no-eval-model",
            chat_api_key_cipher=crypto.encrypt_secret("sk-bad"), tools_verified=True)
        services.record_probe(bad.pk, True)
        rejected = {"purpose": "chat", "primary_id": self.primary.pk,
                    "backup_id": bad.pk, "mode": "gray",
                    "gray_bindings": str(self.binding.pk)}
        resp = self.client.post(reverse("ops:bot_routes_save"), rejected)
        self.assertEqual(resp.status_code, 302)
        route.refresh_from_db()
        self.assertEqual(route.mode, BotModelRoute.Mode.GRAY)
        self.assertEqual(route.backup_id, self.backup.pk)

    def test_save_rejects_non_chat_switch_gray_without_bindings_and_cost(self):
        """首期仅聊天开放实际切换;灰度空名单、主备相同、非法费用均被拒绝。"""
        router = _staff("13900008604", "view_eval", "route_eval")
        self.client.force_login(router)
        resp = self.client.post(reverse("ops:bot_routes_save"), {
            "purpose": "extract", "primary_id": self.primary.pk,
            "backup_id": self.backup.pk, "mode": "all"})
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(BotModelRoute.objects.filter(purpose="extract").exists())
        resp = self.client.post(reverse("ops:bot_routes_save"), {
            "purpose": "chat", "primary_id": self.primary.pk,
            "backup_id": self.backup.pk, "mode": "gray", "gray_bindings": ""})
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(BotModelRoute.objects.filter(purpose="chat").exists())
        resp = self.client.post(reverse("ops:bot_routes_save"), {
            "purpose": "chat", "primary_id": self.primary.pk,
            "backup_id": self.primary.pk, "mode": "all"})
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(BotModelRoute.objects.filter(purpose="chat").exists())
        resp = self.client.post(reverse("ops:bot_routes_save"), {
            "purpose": "extract", "primary_id": self.primary.pk,
            "backup_id": self.backup.pk, "mode": "observe",
            "max_turn_cost_yuan": "not-a-number"})
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(BotModelRoute.objects.filter(purpose="extract").exists())
        # 抽取可以观察模式保存(备用可为空)
        resp = self.client.post(reverse("ops:bot_routes_save"), {
            "purpose": "extract", "primary_id": self.primary.pk,
            "backup_id": "", "mode": "observe"})
        self.assertEqual(resp.status_code, 302)
        route = BotModelRoute.objects.get(purpose="extract")
        self.assertEqual(route.mode, BotModelRoute.Mode.OBSERVE)
        self.assertIsNone(route.backup_id)

    def test_disable_all_restores_default_path_immediately(self):
        """一键停用后下一轮立即回默认配置与 P0 重试,不调用备用并清除熔断状态。"""
        self._route()
        for _ in range(3):
            routing.record_failure(self.primary, "timeout")
        self.assertEqual(routing.circuit_status(self.primary.pk)["state"], "open")
        router = _staff("13900008605", "view_eval", "route_eval")
        self.client.force_login(router)
        resp = self.client.post(reverse("ops:bot_routes_disable_all"))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(BotModelRoute.objects.get(purpose="chat").mode,
                         BotModelRoute.Mode.OFF)
        self.assertEqual(routing.circuit_status(self.primary.pk)["state"], "closed")
        self._inbound("在吗")

        def _flaky(index, _model):
            """首次超时,第二次成功。"""
            if index == 0:
                raise TimeoutError()
            return REPLY_OK

        primary = ScriptedChatModel(side_effect=_flaky, model="primary-model")
        backup = ScriptedChatModel(REPLY_OK, model="backup-model")
        outcome = self._run(primary, backup)
        self.assertEqual(outcome, "sent")
        self.assertEqual((primary.calls, backup.calls), (2, 0))
        self.assertEqual(self._latest_trace().switch_calls, 0)

    def test_disable_single_purpose_and_route_page_contains_no_secrets(self):
        """单用途停用只关闭该用途;页面不回显密钥。"""
        route = self._route(mode="observe", purpose="chat")
        router = _staff("13900008606", "view_eval", "route_eval")
        self.client.force_login(router)
        resp = self.client.post(reverse("ops:bot_route_disable", args=["chat"]))
        self.assertEqual(resp.status_code, 302)
        route.refresh_from_db()
        self.assertEqual(route.mode, BotModelRoute.Mode.OFF)
        resp = self.client.get(reverse("ops:bot_routes"))
        body = resp.content.decode("utf-8")
        self.assertNotIn("sk-primary", body)
        self.assertNotIn("sk-backup", body)
        self.assertNotIn(SECRET, body)

    def test_model_save_accepts_and_validates_data_scope(self):
        """模型配置页可保存数据处理范围,未知用途被拒绝。"""
        manager = _staff("13900008607", "manage_model")
        self.client.force_login(manager)
        resp = self.client.post(reverse("ops:bot_model_save"), {
            "base_url": "https://api.example.com/v1", "model": "scoped-model",
            "api_key": "sk-scope", "data_scope": "chat, extract"})
        self.assertEqual(resp.status_code, 302)
        config = BotModelConfig.objects.get(chat_model="scoped-model")
        self.assertEqual(config.data_scope, "chat,extract")
        resp = self.client.post(reverse("ops:bot_model_save"), {
            "base_url": "https://api.example.com/v1", "model": "bad-scope-model",
            "api_key": "sk-bad", "data_scope": "chat,unknown"})
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(BotModelConfig.objects.filter(chat_model="bad-scope-model").exists())
