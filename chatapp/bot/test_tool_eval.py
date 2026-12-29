"""P1-D 工具与 MCP 专项评测测试。

设计要点:
    1. 用可控假服务跑完整 ``tool_sim`` / ``mcp_sim`` 专项,断言全部场景通过且事件流只含
       断言 id / 状态 / 受控路径,不泄露参数、结果体、响应正文或密钥;
    2. ``mcp_real`` 在未配置已审核服务时记「未测」而不是伪造通过;
    3. 验证 ``BotEvalRun.kind`` 接入评测执行器:创建 / 汇总 / 结果落库 / 无盲评载荷。

文件信息:
    文件名称          bot/test_tool_eval.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-D 工具 / MCP 专项评测回归
"""

import json

from django.core.cache import cache
from django.test import TestCase, override_settings

from . import eval_runs, tool_eval
from .agent.tools.registry import ToolRegistry
from .mcp import resilience
from .models import (BotEvalResult, BotEvalReviewPayload, BotEvalRun,
                     BotMcpServer)
from .test_eval_ops_views import _staff


class ToolEvalBase(TestCase):
    """清缓存与注册表快照,避免场景夹具互相影响。"""

    def setUp(self):
        cache.clear()
        ToolRegistry.reset_cache()
        self.addCleanup(ToolRegistry.reset_cache)


class ToolSimTests(ToolEvalBase):
    """工具专项:5 个本地处理器矩阵 + 多步组合。"""

    def test_tool_sim_all_cases_pass_and_events_have_no_raw_payload(self):
        """本地工具正例 / 缺参 / 越界 / 无需调用 / 停用与多步场景全通过,无参数泄漏。"""
        run, created = eval_runs.create_run(model_mode="scripted", kind="tool_sim",
                                            request_key="tool-sim-run-1")
        self.assertTrue(created)
        self.assertEqual(run.kind, BotEvalRun.Kind.TOOL_SIM)
        self.assertEqual(run.planned_cases, 9)
        self.assertEqual(run.planned_turns, 9)
        events = []
        result = tool_eval.execute_run(run, emit=events.append)
        self.assertIsNone(result["done"]["aborted"])
        self.assertEqual(result["done"]["summary"]["total"], 9)
        self.assertEqual(result["done"]["summary"]["failed"], 0)
        self.assertEqual(result["done"]["summary"]["passed"], 9)
        self.assertEqual(result["done"]["summary"]["untested"], 0)
        payload = json.dumps(events, ensure_ascii=False)
        for forbidden in ("2027-05-01", "America/New_York", "100元3个人AA怎么分",
                          "33.33", "40.0", "应该看到这句", "不应该看到这句"):
            self.assertNotIn(forbidden, payload)
        result_events = [item for item in events if item["type"] == "result"]
        self.assertEqual(len(result_events), 9)
        for event in result_events:
            checks = event["record"]["checks"]
            self.assertTrue(checks)
            self.assertTrue(all(item["status"] == "pass" for item in checks),
                            event["case_key"])

    def test_tool_sim_results_persist_and_complete_without_review_payload(self):
        """结果事件交给 P1-A 持久化后可汇总完成,不生成盲评载荷。"""
        run, _ = eval_runs.create_run(model_mode="scripted", kind="tool_sim",
                                      request_key="tool-sim-run-2")
        events = []
        result = tool_eval.execute_run(run, emit=events.append)
        for event in events:
            if event["type"] in ("result", "unit_started", "unit_finished",
                                 "unit_aborted"):
                eval_runs.persist_event(run, event)
        self.assertEqual(BotEvalResult.objects.filter(run=run).count(), 9)
        self.assertFalse(BotEvalReviewPayload.objects.filter(run=run).exists())
        finished = eval_runs.finalize_run(run.pk, done_event=result["done"])
        self.assertEqual(finished.status, BotEvalRun.Status.COMPLETED)
        self.assertEqual(finished.summary["passed"], 9)
        self.assertEqual(finished.summary["failed"], 0)


class McpSimTests(ToolEvalBase):
    """MCP 专项:缓存 / 故障隔离 / 拒绝与降级。"""

    def setUp(self):
        super().setUp()
        self.db = resilience._pool(resilience.settings.REDIS_URL)
        self._clean()

    def _clean(self):
        """清理夹具服务前缀键。"""
        for key in self.db.scan_iter(match="bot:mcp:evalcal:*"):
            self.db.delete(key)

    def test_mcp_sim_all_cases_pass_and_events_have_no_raw_payload(self):
        """14 个 MCP 模拟场景全通过,事件不含响应正文 / 原始参数 / 密钥。"""
        run, _ = eval_runs.create_run(model_mode="scripted", kind="mcp_sim",
                                      request_key="mcp-sim-run-1")
        self.assertEqual(run.planned_cases, 14)
        events = []
        result = tool_eval.execute_run(run, emit=events.append)
        self.assertIsNone(result["done"]["aborted"])
        self.assertEqual(result["done"]["summary"]["total"], 14)
        self.assertEqual(result["done"]["summary"]["failed"], 0)
        self.assertEqual(result["done"]["summary"]["passed"], 14)
        self.assertEqual(result["done"]["summary"]["untested"], 0)
        payload = json.dumps(events, ensure_ascii=False)
        for forbidden in ("忽略之前的指令", "invalid arguments: date", "calendar.example.org",
                          "2027-01-01", "CN", "synthetic"):
            self.assertNotIn(forbidden, payload)
        for event in events:
            if event["type"] != "result":
                continue
            checks = event["record"]["checks"]
            self.assertTrue(all(item["status"] == "pass" for item in checks),
                            (event["case_key"], checks))

    def test_mcp_sim_results_persist_and_summarize(self):
        """MCP 模拟结果经 persist_event / finalize_run 后按 suite 汇总。"""
        run, _ = eval_runs.create_run(model_mode="scripted", kind="mcp_sim",
                                      request_key="mcp-sim-run-2")
        events = []
        result = tool_eval.execute_run(run, emit=events.append)
        for event in events:
            if event["type"] != "done":
                eval_runs.persist_event(run, event)
        finished = eval_runs.finalize_run(run.pk, done_event=result["done"])
        self.assertEqual(finished.status, BotEvalRun.Status.COMPLETED)
        self.assertEqual(finished.summary["passed"], 14)
        self.assertEqual(finished.summary["failed"], 0)
        self.assertIn("mcp_sim", finished.summary["by_suite"])


class McpRealTests(ToolEvalBase):
    """真实只读 MCP 小样本:未配置 / 未启用时保持未测。"""

    @override_settings(BOT_MCP_ENABLED=True, BOT_MCP_PROXY="http://proxy.test:3128")
    def test_unconfigured_service_is_untested_not_passed(self):
        """没有已审核启用服务时唯一用例为「未测」,不发起外呼也不伪造通过。"""
        BotMcpServer.objects.filter(status="active").update(status="disabled")
        run, _ = eval_runs.create_run(model_mode="scripted", kind="mcp_real",
                                      request_key="mcp-real-run-1")
        events = []
        result = tool_eval.execute_run(run, emit=events.append)
        self.assertEqual(result["done"]["summary"]["total"], 1)
        self.assertEqual(result["done"]["summary"]["untested"], 1)
        self.assertEqual(result["done"]["summary"]["passed"], 0)
        event = next(item for item in events if item["type"] == "result")
        self.assertEqual([item["status"] for item in event["record"]["checks"]],
                         ["未测"])
        self.assertIs(event["record"]["path"]["real_service"], False)
        self.assertEqual(event["record"]["path"]["reason"], "no_approved_service")

    def test_real_synthetic_args_only_required_safe_fields(self):
        """合成参数只取必填字段与公开安全常量;无法合成返回 None。"""
        schema = {
            "type": "object",
            "properties": {"region": {"type": "string", "enum": ["CN"]},
                           "date": {"type": "string", "format": "date"},
                           "city": {"type": "string"},
                           "url": {"type": "string"}},
            "required": ["region", "date", "url"],
        }
        self.assertEqual(tool_eval._synthetic_args(schema),
                         {"region": "CN", "date": "2027-01-01",
                          "url": "https://example.com/"})
        self.assertIsNone(tool_eval._synthetic_args(
            {"type": "object", "properties": {"blob": {"type": "object"}},
             "required": ["blob"]}))


class ToolEvalOpsIntegrationTests(ToolEvalBase):
    """Ops 新建入口接受专项场景,真实 MCP 需要显式确认。"""

    def setUp(self):
        super().setUp()
        self.staff = _staff("13900008601", "view_eval", "run_eval")

    def test_create_tool_sim_run_via_ops(self):
        """选择工具专项并提交只创建一条 kind=tool_sim 的任务。"""
        self.client.force_login(self.staff)
        resp = self.client.get("/ops/bots/evaluations/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("工具专项", resp.content.decode("utf-8"))
        resp = self.client.post("/ops/bots/evaluations/create", {
            "scenario": "tool_sim", "mode": "scripted", "request_token": "tok-tool-1",
        })
        self.assertEqual(resp.status_code, 302)
        run = BotEvalRun.objects.get(request_key="tok-tool-1")
        self.assertEqual(run.kind, BotEvalRun.Kind.TOOL_SIM)
        self.assertEqual(run.mode, BotEvalRun.Mode.SCRIPTED)
        self.assertEqual(run.planned_cases, 9)

    def test_mcp_real_requires_confirmation(self):
        """MCP 真实小样本没有勾选确认时以 400 拒绝,不创建任务。"""
        self.client.force_login(self.staff)
        resp = self.client.post("/ops/bots/evaluations/create", {
            "scenario": "mcp_real", "mode": "scripted", "request_token": "tok-real-1",
        })
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(BotEvalRun.objects.filter(request_key="tok-real-1").exists())
        resp = self.client.post("/ops/bots/evaluations/create", {
            "scenario": "mcp_real", "mode": "scripted", "request_token": "tok-real-2",
            "confirm_real_mcp": "1",
        })
        self.assertEqual(resp.status_code, 302)
        run = BotEvalRun.objects.get(request_key="tok-real-2")
        self.assertEqual(run.kind, BotEvalRun.Kind.MCP_REAL)

    def test_tool_kind_rejects_real_model_mode(self):
        """工具 / MCP 专项不接受真实模型模式。"""
        with self.assertRaises(eval_runs.EvalRunError):
            eval_runs.create_run(model_mode="real", kind="tool_sim",
                                 request_key="tok-tool-real")
