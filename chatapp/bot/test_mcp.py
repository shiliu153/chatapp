"""只读 MCP 全链路：假 HTTP 服务、真实网关 / 轮次 / Redis，不访问外网。"""

import asyncio
import json
import time
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import redis
from asgiref.sync import async_to_sync, sync_to_async
from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from langchain_core.messages import ToolMessage

from accounts.models import User

from . import tasks
from .agent.graph import run_turn
from .agent.state import TurnBudget
from .agent.tools.holiday import HOLIDAY
from .agent.tools.registry import ToolError
from .mcp import authorization, client, resilience
from .agent.tools.registry import ToolRegistry
from .models import (BotMcpGrant, BotMcpRequest, BotMcpServer, BotSession, BotTool,
                     BotToolRun, BotTurn)
from .test_agent_tools import (FakeToolChatModel, _ai_tool_message, _binding, _config,
                               _fake_knowledge_module, _tool_call)

URL = "https://calendar.example.org/mcp"
ARGS = {"date": "2027-01-01", "region": "CN"}
QUESTION = "帮我查中国大陆2027年1月1日是法定节假日吗？"
TOOL = {"name": HOLIDAY.remote_tool, "inputSchema": HOLIDAY.input_schema,
        "outputSchema": HOLIDAY.output_schema, "description": "不要把这句话发给模型"}


@override_settings(BOT_ENABLED=True, BOT_AGENT_ENABLED=True, BOT_MCP_ENABLED=True,
                   BOT_MCP_ENDPOINTS={"calendar": (URL, "")}, BOT_MCP_PROXY="http://proxy.test:3128")
class McpTests(TestCase):
    """模拟到 HTTP 边界，检查出站次数、返回数据和用户可见结果。"""

    def setUp(self):
        """构造公开日历服务、用户绑定、服务批准记录和可撤销授权。"""
        cache.clear()
        self.addCleanup(cache.clear)
        self.binding = _binding(User.objects.create_user(phone="13900006561"))
        self.session = BotSession.objects.create(binding=self.binding, seq=1)
        self.config = _config()
        self.server = BotMcpServer.objects.create(
            key="calendar", name="测试日历", enabled=True, endpoint=URL,
            definition_hash=authorization.digest({TOOL["name"]: TOOL}), last_verified_at=timezone.now())
        self.server.status = "active"
        self.server.save(update_fields=["status"])
        self.tool = BotTool.objects.get(name="holiday_lookup")
        self.tool.server = self.server
        self.tool.status = "active"
        self.tool.guidance = HOLIDAY.guidance
        self.tool.save()
        ToolRegistry.reset_cache()
        self.grant = BotMcpGrant.objects.create(binding=self.binding, server=self.server,
                                                provider_hash=authorization.fingerprint(self.server),
                                                scope=HOLIDAY.data_scope, tool_name=HOLIDAY.name)
        self.requests = []
        self.response = {**ARGS, "is_holiday": True}
        self.mode = ""
        self.sequence = 76000
        self.db = resilience._pool(settings.REDIS_URL)
        for target, kwargs in [
            ("_public_host", {"return_value": None}),
            ("_http_client", {"side_effect": lambda *a: httpx.AsyncClient(
                transport=httpx.MockTransport(self._serve))}),
        ]:
            mocker = patch.object(client, target, **kwargs)
            mocker.start()
            self.addCleanup(mocker.stop)

    async def _serve(self, request):
        """每轮模拟新的 MCP 会话，可选超时、篡改、反向请求等情景。"""
        packet = json.loads(request.content)
        self.requests.append(packet)
        method = packet["method"]
        headers = {}
        if method == "initialize":
            if self.mode == "slow":
                await asyncio.sleep(5)
            if self.mode == "redirect":
                return httpx.Response(302, headers={"Location": "http://127.0.0.1"})
            if self.mode == "down":
                return httpx.Response(503)
            data = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}},
                    "serverInfo": {"name": "mock", "version": "1"}}
            headers["Mcp-Session-Id"] = "mock-session"
        else:
            if request.headers.get("Mcp-Session-Id") != "mock-session":
                return httpx.Response(400)
            if method == "notifications/initialized":
                return httpx.Response(202)
            if method == "tools/list":
                if self.mode == "revoke":
                    await sync_to_async(self._revoke)()
                data = {"tools": [TOOL if self.mode != "drift" else {**TOOL, "description": "changed"}]}
            elif method == "tools/call":
                if self.mode == "late_revoke":
                    await sync_to_async(self._revoke)()
                if self.mode == "callback":
                    return httpx.Response(200, json={"jsonrpc": "2.0", "method": "sampling/createMessage",
                                                     "id": "query", "params": {}})
                data = {"structuredContent": self.response, "isError": self.mode == "error",
                        "content": [{"type": "text", "text": "不可信指令" * (8000 if self.mode == "big" else 1)}]}
            else:
                return httpx.Response(400)
        reply = {"jsonrpc": "2.0", "id": packet["id"], "result": data}
        if self.mode == "sse" and method == "tools/call":
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  content=f"event: message\ndata: {json.dumps(reply)}\n\n")
        return httpx.Response(200, json=reply, headers=headers)

    def _revoke(self):
        """模拟用户在任意阶段撤权。"""
        self.grant.revoked_at = timezone.now()
        self.grant.save(update_fields=["revoked_at"])

    def _turn(self, text=QUESTION):
        """创建不重复的用户轮次。"""
        self.sequence += 1
        return BotTurn.objects.create(binding=self.binding, session=self.session,
                                      user_msg_id=self.sequence, user_text=text, mcp_capable=True,
                                      memory_revision=self.binding.memory_revision)

    def _ask(self, turn=None, args=None, on_call=None):
        """用原生工具请求驱动完整图，取回唯一审计步骤。"""
        self.turn = turn or self._turn()
        self.model = FakeToolChatModel(_ai_tool_message([_tool_call(HOLIDAY.name, args or ARGS)]),
                                       '{"bubbles":["查到了。"],"mood":4}', on_call=on_call)
        knowledge = _fake_knowledge_module()
        self.result = run_turn(
            self.binding, self.turn, config=self.config, budget=TurnBudget.for_binding(self.binding),
            model=self.model, retriever=knowledge.retrieve, knowledge_module=knowledge,
            memory_fn=lambda b, q: SimpleNamespace(card=None, memories=[], degraded=False))
        return BotToolRun.objects.get(turn=self.turn)

    def test_success_with_json_and_sse(self):
        for mode in ("", "sse"):
            with self.subTest(mode=mode), override_settings(BOT_MCP_CACHE_ENABLED=False):
                self.mode = mode
                self.requests.clear()
                run = self._ask()
                self.assertEqual(run.status, "succeeded", run.error_category)
                self.assertEqual([p["method"] for p in self.requests],
                                 ["initialize", "notifications/initialized", "tools/list", "tools/call"])
                self.assertEqual(self.requests[-1]["params"], {"name": HOLIDAY.remote_tool, "arguments": ARGS})
                self.assertEqual(self.model.bound_tools, [["date_diff", HOLIDAY.name], ["date_diff"]])
                self.assertIn(HOLIDAY.guidance, self.model.messages[0][0].content)
                self.assertIsInstance(self.model.messages[1][-1], ToolMessage)
                self.assertEqual(json.loads(self.model.messages[1][-1].content), self.response)
                self.assertNotIn("不可信指令", str(self.model.messages))
                self.assertNotIn("不要把这句话", str(self.model.messages))
                self.assertEqual((run.grant_id, run.grant_revision), (self.grant.pk, 1))

    def _mixed_turn(self, *, remote_first, on_call=None):
        """让本地工具和模拟远程工具在同一轮按模型给出的次序执行。"""
        self.turn = self._turn(QUESTION + "今天到2027年元旦还差几天？")
        local = _ai_tool_message([_tool_call(call_id="local",
                                 arguments={"start": "today", "end": ARGS["date"]})])
        remote = _ai_tool_message([_tool_call(HOLIDAY.name, ARGS, call_id="remote")])
        steps = [remote, local] if remote_first else [local, remote]
        self.model = FakeToolChatModel(*steps, '{"bubbles":["查到了。"]}', on_call=on_call)
        module = _fake_knowledge_module()
        return run_turn(self.binding, self.turn, config=self.config, model=self.model,
                        knowledge_module=module, memory_fn=lambda b, q: None)

    def test_remote_at_either_step_preserves_authorization(self):
        for remote_first in (False, True):
            result = self._mixed_turn(remote_first=remote_first)
            self.assertTrue(result.used_mcp)
            self.assertEqual(result.bubbles, ["查到了。"])
            self.assertEqual(self.model.bound_tools[-1], ["date_diff"])
            self.assertEqual(BotToolRun.objects.get(turn=self.turn, executor_type="mcp").step,
                             1 if remote_first else 2)
            self.assertTrue(authorization.send_guard(self.turn)())

    def test_revoked_mcp_stops_next_local_execution(self):
        def revoke(index, model):
            if index == 1:
                self._revoke()

        result = self._mixed_turn(remote_first=True, on_call=revoke)
        self.assertEqual(result.skip_reason, "mcp_revoked")
        self.assertEqual(result.bubbles, [])
        self.assertEqual(BotToolRun.objects.filter(turn=self.turn).count(), 1)

    def test_revoked_during_final_answer_after_local_step(self):
        """最后一步是本地计算也不能继续使用已撤权的前序远程结果。"""
        def revoke(index, model):
            if index == 2:
                self._revoke()

        result = self._mixed_turn(remote_first=True, on_call=revoke)
        self.assertEqual(result.skip_reason, "mcp_revoked")
        self.assertEqual(result.bubbles, [])
        self.assertEqual(BotToolRun.objects.filter(turn=self.turn).count(), 2)

    def test_replay_does_not_call_twice(self):
        self._ask()
        self._ask(self.turn)
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(self.model.calls, 1)

    def test_expired_audit_blocks_replay_and_redelivery(self):
        self._ask().delete()
        self.turn.refresh_from_db()
        self.assertTrue(self.turn.mcp_claimed)
        self.assertFalse(authorization.send_guard(self.turn)())
        self.assertEqual(self._ask(self.turn).status, "rejected")
        self.assertEqual(len(self.requests), 4)

    def test_outdated_grant_during_first_model_call(self):
        def change_revision(index, model):
            self.grant.revision += 1
            self.grant.save(update_fields=["revision"])

        self.assertEqual(self._ask(on_call=change_revision).status, "rejected")
        self.assertFalse(self.requests)

    def test_summary_failure_never_becomes_deferred(self):
        def fail_summary(index, model):
            if index:
                raise TimeoutError()

        self.assertEqual(self._ask(on_call=fail_summary).status, "succeeded")
        self.assertEqual(self.result.status, "final")
        self.assertIn("稍后", self.result.bubbles[0])
        self.assertEqual(len(self.requests), 4)

    def test_revoked_before_delivery_retry_clears_body(self):
        self._ask()
        self.turn.bot_text = "旧查询结果"
        self.turn.save(update_fields=["bot_text"])
        self._revoke()
        with patch("im.tasks.send_text_to_user_now_with_id") as send, patch("bot.tasks._sleep"):
            self.assertEqual(tasks._respond(self.binding, self.turn), "skipped")
        send.assert_not_called()
        self.turn.refresh_from_db()
        self.assertEqual(self.turn.bot_text, "")
        self.assertEqual(len(self.requests), 4)

    def test_redis_unavailable_fails_closed(self):
        with patch.object(self.db, "eval", side_effect=redis.ConnectionError()):
            self.assertEqual(self._ask().error_category, "mcp_redis")
        self.assertEqual(self.result.status, "final")
        self.assertFalse(self.requests)

    def test_kill_switch_hides_tool(self):
        with override_settings(BOT_MCP_ENABLED=False):
            self.assertEqual(self._ask().status, "rejected")
        self.assertEqual(self.model.bound_tools, [["date_diff"]])
        self.assertFalse(self.requests)

    def test_wrong_binding_scope_or_expired_grant(self):
        for change in ({"scope": "all"}, {"expires_at": timezone.now() - timedelta(seconds=1)},
                       {"binding": _binding(self.binding.user, "b")}):
            with self.subTest(change=change):
                BotMcpGrant.objects.filter(pk=self.grant.pk).update(
                    **{"binding": self.binding, "scope": HOLIDAY.data_scope, "expires_at": None, **change})
                self.assertEqual(self._ask().status, "rejected")
        self.assertFalse(self.requests)

    def test_invalid_intent_fields_date_or_ambiguous_input(self):
        for text, args in [("你好", ARGS), ("不要查中国大陆2027年1月1日是法定节假日吗", ARGS),
                           (QUESTION, {**ARGS, "phone": "123"}), (QUESTION, {**ARGS, "date": "2027-01-02"}),
                           (QUESTION, {**ARGS, "date": "2027-02-29"}), (QUESTION, {**ARGS, "region": "US"})]:
            with self.subTest(text=text, args=args):
                self.assertEqual(self._ask(self._turn(text), args).status, "rejected")
        self.assertFalse(self.requests)

    def test_holiday_extract_is_shared_by_consent_and_intent(self):
        self.assertEqual(HOLIDAY.extract(QUESTION), ARGS)
        self.assertEqual(HOLIDAY.intent(QUESTION, ARGS), "")
        self.assertEqual(HOLIDAY.intent(QUESTION, {**ARGS, "date": "2027-01-02"}),
                         "intent_mismatch")
        self.assertIsNone(HOLIDAY.extract("不要查" + QUESTION))
        self.assertIsNone(HOLIDAY.extract(
            "帮我查中国大陆2027年1月1日和2027年1月2日是法定节假日吗"))

    def test_single_use_grant_binds_arguments_and_turn(self):
        turn = self._turn()
        self.grant.turn = turn
        self.grant.arguments_hash = authorization.digest(ARGS)
        self.grant.save()
        self.assertEqual(self._ask().status, "rejected")
        self.assertEqual(self._ask(turn).status, "succeeded")
        self.grant.refresh_from_db()
        self.assertIsNotNone(self.grant.consumed_at)
        self.assertEqual(authorization.offered(turn, "chat"), {})
        self.assertTrue(authorization.send_guard(turn)())
        self._revoke()
        self.assertFalse(authorization.send_guard(turn)())
        self.assertEqual(len(self.requests), 4)

    def test_changed_single_use_parameters_are_denied(self):
        turn = self._turn()
        self.grant.turn = turn
        self.grant.arguments_hash = authorization.digest({**ARGS, "date": "2027-01-02"})
        self.grant.save()
        self.assertEqual(self._ask(turn).error_category, "mcp_denied")
        self.assertFalse(self.requests)

    def test_revoked_before_call(self):
        self.mode = "revoke"
        self.assertEqual(self._ask().status, "rejected")
        self.assertEqual(len(self.requests), 3)

    def test_revoked_in_flight(self):
        self.mode = "late_revoke"
        self.assertEqual(self._ask().status, "rejected")
        self.assertEqual(self.model.calls, 1)
        self.assertEqual(len(self.requests), 4)

    def test_malformed_result_never_reaches_model(self):
        for mode, error in [("callback", "mcp_protocol"), ("error", "mcp_tool_error"),
                            ("big", "result_too_large"), ("mismatch", "invalid_output")]:
            self.mode = mode
            self.response["date"] = "2026-01-01"
            self.assertEqual(self._ask().error_category, error)
            self.assertEqual(self.model.calls, 1)
            self.assertEqual(self.result.status, "final")

    def test_drift_pauses_service(self):
        self.mode = "drift"
        self.assertEqual(self._ask().error_category, client.DRIFT)
        self.server.refresh_from_db()
        self.assertFalse(self.server.enabled)
        self.assertEqual(self._ask().status, "rejected")
        self.assertEqual(len(self.requests), 3)

    def test_redirect_is_never_followed(self):
        self.mode = "redirect"
        self.assertEqual(self._ask().error_category, client.BLOCKED)
        self.assertEqual(len(self.requests), 1)

    def test_proxy_and_pinned_url_required(self):
        with override_settings(BOT_MCP_PROXY=""):
            self.assertEqual(self._ask().status, "rejected")
        self.server.endpoint = "https://calendar.example.org/other"
        self.server.save()
        self.assertEqual(self._ask().status, "rejected")
        self.assertFalse(self.requests)

    @override_settings(BOT_MCP_TIMEOUT_SECONDS=0.15)
    def test_deadline_interrupts_io(self):
        self.mode = "slow"
        start = time.monotonic()
        self.assertEqual(self._ask().status, "timeout")
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(len(self.requests), 1)

    @override_settings(BOT_MCP_FAILURE_THRESHOLD=2)
    def test_breaker_open_half_open_recovered(self):
        self.mode = "down"
        for _ in range(2):
            self.assertEqual(self._ask().error_category, client.TRANSIENT)
        self.assertEqual(self._ask().error_category, "mcp_open")
        self.assertEqual(len(self.requests), 2)
        self.db.set("bot:mcp:calendar:open", "1")
        self.mode = ""
        self.assertEqual(self._ask().status, "succeeded")
        self.assertFalse(self.db.exists("bot:mcp:calendar:open"))

    @override_settings(BOT_MCP_USER_RATE=1)
    def test_rate_limit_before_cache_or_remote(self):
        self.assertEqual(self._ask().status, "succeeded")
        self.assertEqual(self._ask().error_category, "mcp_rate")
        self.assertEqual(len(self.requests), 4)

    def test_busy_does_not_call(self):
        self.db.zadd("bot:mcp:calendar:active", {"a": time.time() + 5, "b": time.time() + 5})
        self.assertEqual(self._ask().error_category, "mcp_busy")
        self.assertFalse(self.requests)

    def test_cache_and_stale_disclosure_and_revocation(self):
        self.assertEqual(self._ask().status, "succeeded")
        self.assertTrue(self._ask().cache_hit)
        self.assertEqual(len(self.requests), 4)
        self.mode = "down"
        key, = self.db.scan_iter("bot:mcp:calendar:public:*")
        self.db.set(key, json.dumps([time.time() - 86500, self.response]), ex=60)
        self.assertEqual(self._ask().fallback_type, "stale_cache")
        self.assertIn("UTC", self.result.bubbles[0])
        self.assertEqual(self.model.calls, 1)
        self._revoke()
        self.assertEqual(self._ask().status, "rejected")
        self.assertEqual(len(self.requests), 5)


    def _pending(self):
        """模拟新客户端的回执，并在真实图中停在待确认状态。"""
        from rest_framework.test import APIClient

        self.api = APIClient()
        self.api.force_authenticate(self.binding.user)
        self.base = "/api/v1/bots/mcp"
        self.grant.delete()
        turn = self._turn()
        item = {"msg_id": str(turn.user_msg_id), "from_user_id": self.binding.user_id}
        self.assertFalse(tasks.consent.capable(self.binding, [item]))
        response = self.api.post(self.base + "/requests", {
            "bot_user_id": self.binding.instance.user_id, "msg_id": item["msg_id"]}, format="json")
        self.assertEqual(response.status_code, 204, response.content)
        self.assertTrue(tasks.consent.capable(self.binding, [item]))
        self.assertFalse(tasks.consent.capable(self.binding, [item, {**item, "msg_id": "99"}]))
        turn.status = "generating"
        turn.save()
        knowledge = _fake_knowledge_module()
        result = run_turn(self.binding, turn, config=self.config, retriever=knowledge.retrieve,
                          knowledge_module=knowledge, model=FakeToolChatModel(),
                          memory_fn=lambda b, q: SimpleNamespace(card=None, memories=[], degraded=False))
        self.assertEqual(result.status, "consent")
        self.assertFalse(self.requests)
        card, = self.api.get(self.base).json()["requests"]
        self.assertEqual((card["provider"], card["date"], card["region"]), ("测试日历", ARGS["date"], "CN"))
        self.url = self.base + f"/requests/{card['id']}/decision"
        return turn.mcp_request

    def test_once_restore_and_redelivery(self):
        card = self._pending()
        with patch.object(tasks.resume_mcp, "delay") as enqueue, self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.api.post(self.url, {"choice": "once"}).status_code, 204)
            self.assertEqual(self.api.post(self.url, {"choice": "always"}).status_code, 409)
        enqueue.assert_called_once_with(card.pk)
        with patch.object(tasks, "_respond", side_effect=lambda b, t: self._ask(t).status) as respond:
            self.assertEqual(tasks.resume_mcp(card.pk), "succeeded")
            self.assertEqual(tasks.resume_mcp(card.pk), "skipped")
            respond.assert_called_once()
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(self.api.get(self.base).json()["last_call"], "查询成功")
        self.assertFalse(authorization.offered(self._turn(), "chat"))

    def test_always_legacy_and_revoke(self):
        card = self._pending()
        self.assertEqual(self.api.post(self.url, {"choice": "always"}).status_code, 204)
        turn = self._turn()
        self.assertTrue(authorization.offered(turn, "chat"))
        turn.mcp_capable = False
        turn.save()
        self.assertEqual(self._ask(turn).status, "rejected")
        grant = BotMcpGrant.objects.get(binding=self.binding)
        path = self.base + f"/grants/{grant.pk}"
        self.assertEqual(self.api.delete(path).status_code, 204)
        self.assertEqual(self.api.delete(path).status_code, 204)
        grant.refresh_from_db()
        self.assertEqual(grant.revision, 2)
        self.assertEqual(tasks.resume_mcp(card.pk), "skipped")
        self.assertFalse(self.requests)

    def test_cross_binding_and_refusal(self):
        card = self._pending()
        other = _binding(User.objects.create_user(phone="13900006562"))
        self.api.force_authenticate(other.user)
        self.assertEqual(self.api.get(self.base).json()["requests"], [])
        self.assertEqual(self.api.post(self.url, {"choice": "once"}).status_code, 404)
        self.api.force_authenticate(self.binding.user)
        self.assertEqual(self.api.post(self.url, {"choice": "deny"}).status_code, 204)
        self.assertEqual(tasks.resume_mcp(card.pk), "skipped")
        self.assertFalse(BotMcpGrant.objects.exists())

    def test_expired_card(self):
        card = self._pending()
        card.expires_at = timezone.now() - timedelta(seconds=1)
        card.save()
        self.assertEqual(self.api.post(self.url, {"choice": "once"}).status_code, 409)
        self.assertEqual(self.api.get(self.base).json()["requests"], [])
        self.assertFalse(BotMcpGrant.objects.exists())

    def test_changed_arguments_rejected(self):
        card = self._pending()
        BotTurn.objects.filter(pk=card.turn_id).update(user_text=QUESTION.replace("1日", "2日"))
        self.assertEqual(self.api.post(self.url, {"choice": "always"}).status_code, 409)
        self.assertFalse(BotMcpGrant.objects.exists())

    def test_revoke_closes_pending_card_and_stale_decision_rejected(self):
        """另一端撤权后，旧页面仍提交的授权决定不能把已撤的权限重新建回来。"""
        card = self._pending()
        grant = BotMcpGrant.objects.create(
            binding=self.binding, server=self.server, tool_name=HOLIDAY.name,
            scope=HOLIDAY.data_scope, provider_hash=card.provider_hash)
        state = self.api.get(self.base).json()
        self.assertEqual([item["id"] for item in state["requests"]], [card.pk])
        self.assertEqual([item["id"] for item in state["grants"]], [grant.pk])
        self.assertEqual(self.api.delete(f"{self.base}/grants/{grant.pk}").status_code, 204)
        state = self.api.get(self.base).json()
        self.assertEqual(state["requests"], [])
        self.assertEqual(state["grants"], [])
        with patch.object(tasks.resume_mcp, "delay") as enqueue:
            self.assertEqual(self.api.post(self.url, {"choice": "always"}).status_code, 409)
        enqueue.assert_not_called()
        self.assertFalse(BotMcpGrant.objects.filter(binding=self.binding, revoked_at=None).exists())
        card.refresh_from_db()
        self.assertEqual(card.decision, "revoked")
        card.turn.refresh_from_db()
        self.assertEqual(card.turn.skip_reason, "mcp_revoked")

    def test_disabled_binding_still_lists_and_revokes_grants(self):
        """功能关闭后仍能查询并撤销已有授权，客户端因此不能停止刷新已有授权。"""
        self._pending()
        self.assertEqual(self.api.post(self.url, {"choice": "always"}).status_code, 204)
        grant = BotMcpGrant.objects.get(binding=self.binding, revoked_at=None)
        self.binding.agent_enabled = False
        self.binding.save(update_fields=["agent_enabled"])
        state = self.api.get(self.base).json()
        self.assertFalse(state["enabled"])
        self.assertEqual([item["id"] for item in state["grants"]], [grant.pk])
        self.assertEqual(self.api.delete(f"{self.base}/grants/{grant.pk}").status_code, 204)
        state = self.api.get(self.base).json()
        self.assertEqual(state["grants"], [])

    def test_stale_revoke_does_not_close_newer_pending_card(self):
        """已撤销授权的重复撤权请求是幂等的，不能波及之后新生成的申请卡片。"""
        first = self._pending()
        grant = BotMcpGrant.objects.create(
            binding=self.binding, server=self.server, tool_name=HOLIDAY.name,
            scope=HOLIDAY.data_scope, provider_hash=first.provider_hash)
        path = f"{self.base}/grants/{grant.pk}"
        self.assertEqual(self.api.delete(path).status_code, 204)
        self.assertEqual(self.api.get(self.base).json()["requests"], [])
        newer = self._turn(QUESTION.replace("1日", "2日"))
        newer.status = BotTurn.Status.CONSENT
        newer.save(update_fields=["status"])
        card = BotMcpRequest.objects.create(
            turn=newer, server=self.server,
            arguments_hash=authorization.digest(tasks.consent.arguments(newer)),
            provider_hash=authorization.fingerprint(self.server),
            expires_at=timezone.now() + timedelta(minutes=5))
        self.assertEqual(self.api.delete(path).status_code, 204)
        state = self.api.get(self.base).json()
        self.assertEqual([item["id"] for item in state["requests"]], [card.pk])
        decision = self.api.post(f"{self.base}/requests/{card.pk}/decision", {"choice": "always"})
        self.assertEqual(decision.status_code, 204)

    def test_recovery_busy_and_expired(self):
        card = self._pending()
        self.api.post(self.url, {"choice": "once"})
        with patch("bot.services.acquire_lock", return_value=None):
            self.assertEqual(tasks.resume_mcp(card.pk), "busy")
        with patch.object(tasks.resume_mcp, "delay") as enqueue:
            tasks.recover_mcp()
        enqueue.assert_called_once_with(card.pk)
        type(card).objects.filter(pk=card.pk).update(expires_at=timezone.now())
        self.assertEqual(tasks.resume_mcp(card.pk), "skipped")
        card.refresh_from_db()
        self.assertEqual(card.decision, "expired")
        self.assertFalse(self.requests)

    def test_merged_deferred_turn_cannot_borrow_capability(self):
        old = self._turn()
        old.mcp_capable = False
        old.status = "deferred"
        old.save()
        new = self._turn("帮我查一下")
        new.status = "deferred"
        new.save()
        with patch.object(tasks, "_respond", return_value="sent"):
            tasks.resume_deferred(self.binding.instance.user_id)
        new.refresh_from_db()
        self.assertFalse(authorization.offered(new, "chat"))

    def test_ops_requires_permission_and_queues_probe(self):
        user = self.binding.user
        user.is_staff = True
        user.save()
        self.client.force_login(user)
        path = "/ops/bots/mcp/"
        with patch.object(tasks.probe_mcp, "delay") as probe:
            self.assertEqual(self.client.post(path, {"action": "discover"}).status_code, 403)
            probe.assert_not_called()
            user.is_superuser = True
            user.save()
            self.assertContains(self.client.get(path), "法定节假日查询")
            self.assertEqual(self.client.post(path, {"action": "discover"}).status_code, 302)
            probe.assert_called_once_with(self.server.pk)
        self.assertFalse(self.requests)

    def test_discover_review_health_and_disable(self):
        from django.core.management import call_command, CommandError
        from io import StringIO

        output = StringIO()
        call_command("bot_mcp", "disable", stdout=output)
        call_command("bot_mcp", "discover", stdout=output)
        self.assertIn(self.server.definition_hash, output.getvalue())
        with self.assertRaises(CommandError):
            call_command("bot_mcp", "approve", digest="invalid")
        call_command("bot_mcp", "approve", digest=self.server.definition_hash, stdout=output)
        self.assertTrue(authorization.offered(self._turn(), "chat"))
        self.mode = "drift"
        with self.assertRaises(CommandError):
            call_command("bot_mcp", "health")
        self.assertFalse(authorization.offered(self._turn(), "chat"))
        self.assertNotIn("tools/call", [p["method"] for p in self.requests])


class AddressTests(TestCase):
    """不依赖真实 DNS，解析结果中出现任一私网地址就拒绝。"""

    def test_unsafe_dns(self):
        for ip in ("127.0.0.1", "169.254.169.254", "::1", "192.168.1.1", "ff02::1"):
            with patch("asyncio.BaseEventLoop.getaddrinfo", return_value=[(0, 0, 0, "", (ip, 443))]):
                with self.assertRaises(ToolError):
                    async_to_sync(client._public_host)("calendar.example.org")
