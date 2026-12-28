"""BotTool / BotToolRegistryState / bot.manage_tools 的模型与种子测试。"""

from django.db import IntegrityError
from django.apps import apps
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import User

from .models import BotMcpServer, BotTool, BotToolRegistryState, BotTurn
from .agent.tools import handlers
from .agent.tools.registry import ToolRegistry


class BotToolModelTests(TestCase):
    """工具表字段、约束与种子数据。"""

    def test_revision_bump(self):
        """单行版本号每次 bump 递增。"""
        self.assertEqual(BotToolRegistryState.current_revision(), 0)
        self.assertEqual(BotToolRegistryState.bump(), 1)
        self.assertEqual(BotToolRegistryState.bump(), 2)

    def test_seed_date_diff_and_holiday(self):
        """迁移后存在 date_diff(active) 与 holiday_lookup(draft/mcp)。"""
        self.assertEqual(BotTool.objects.get(name="date_diff").status, "active")
        holiday = BotTool.objects.get(name="holiday_lookup")
        self.assertEqual(holiday.executor_type, "mcp")
        self.assertEqual(holiday.remote_tool, "holiday_lookup")

    def test_mcp_unique_server_remote_tool(self):
        """同一服务同一远端工具只能导入一次。"""
        server = BotMcpServer.objects.create(key="weather", name="天气",
                                             endpoint="https://w.example.org/mcp")
        fields = dict(executor_type="mcp", server=server, remote_tool="weather_query",
                      description="d", input_schema={"type": "object", "properties": {}},
                      output_schema={"type": "object", "properties": {}},
                      scenarios=["chat"], data_scope="public_weather:city:v1",
                      timeout_seconds=3, max_result_tokens=100)
        BotTool.objects.create(name="weather_a", **fields)
        with self.assertRaises(IntegrityError):
            BotTool.objects.create(name="weather_b", **fields)

    def test_manage_tools_permission_exists_and_superuser_only(self):
        """bot.manage_tools 权限点存在；普通 staff 无该权限，superuser 有。"""
        staff = User.objects.create_user(phone="13900007771", is_staff=True)
        admin = User.objects.create_superuser(phone="13900007772", password="Admin-pass-123")
        self.assertFalse(staff.has_perm("bot.manage_tools"))
        self.assertTrue(admin.has_perm("bot.manage_tools"))


class ToolRegistryTests(TestCase):
    """注册表运行时快照与写入封装。"""

    def setUp(self):
        """清空快照缓存，避免用例互相影响。"""
        ToolRegistry.reset_cache()

    def test_snapshot_compiles_seeded_date_diff(self):
        """迁移种子编译出 date_diff：本地处理器、场景与结构化工具。"""
        spec = ToolRegistry.snapshot().get_tool("date_diff")
        self.assertEqual(spec.executor_type, "local")
        self.assertIn("chat", spec.scenarios)
        self.assertEqual(spec.executor, handlers.get("date_diff").executor)

    def test_create_update_delete_and_revision(self):
        """增删改都会 bump revision 并在下一次 snapshot 生效。"""
        admin = User.objects.create_superuser(phone="13900007773", password="Admin-pass-123")
        before = BotToolRegistryState.current_revision()
        tool = ToolRegistry.create(admin, name="demo_local", display_name="演示",
            description="演示工具", input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            output_schema={"type": "object", "properties": {}}, scenarios=["chat"],
            data_scope="user_provided_numbers_only", executor_type="local",
            handler_key="date_diff", timeout_seconds=1, max_result_tokens=32)
        self.assertEqual(tool.status, "draft")
        self.assertIsNone(ToolRegistry.snapshot().get_tool("demo_local"))
        ToolRegistry.set_status(tool.pk, "active", admin)
        self.assertIsNotNone(ToolRegistry.snapshot().get_tool("demo_local"))
        updated = ToolRegistry.update(tool.pk, admin, description="新说明")
        self.assertEqual(updated.version, 2)
        ToolRegistry.delete(tool.pk, admin)
        self.assertIsNone(ToolRegistry.snapshot().get_tool("demo_local"))
        self.assertGreater(BotToolRegistryState.current_revision(), before)

    def test_unknown_handler_cannot_be_activated(self):
        """本地工具引用不存在的处理器不得启用。"""
        admin = User.objects.create_superuser(phone="13900007774", password="Admin-pass-123")
        tool = ToolRegistry.create(admin, name="bad_handler", description="x",
            input_schema={"type": "object", "properties": {}}, output_schema={"type": "object", "properties": {}},
            scenarios=["chat"], data_scope="d", executor_type="local", handler_key="nope",
            timeout_seconds=1, max_result_tokens=10)
        with self.assertRaises(Exception):
            ToolRegistry.set_status(tool.pk, "active", admin)


class ToolOpsTests(TestCase):
    """工具管理页权限与增删改。"""

    def setUp(self):
        """建超管与普通运营。"""
        self.admin = User.objects.create_superuser(phone="13900007781", password="Admin-pass-123")
        self.staff = User.objects.create_user(phone="13900007782", password="Staff-pass-123",
                                              is_staff=True)
        self.client = Client()

    def test_ordinary_ops_forbidden(self):
        """普通运营访问与提交都 403。"""
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("ops:bot_tools")).status_code, 403)
        self.assertEqual(self.client.post(reverse("ops:bot_tools_save"), {}).status_code, 403)

    def test_superuser_creates_and_deletes_tool(self):
        """超管新建本地工具→启用→删除。"""
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("ops:bot_tools")).status_code, 200)
        payload = {"name": "demo_ops", "display_name": "演示", "description": "演示",
                   "handler_key": "date_diff", "scenarios": ["chat"],
                   "data_scope": "user_provided_numbers_only", "timeout_seconds": "1",
                   "max_result_tokens": "32",
                   "input_schema": '{"type":"object","properties":{},"additionalProperties":false}',
                   "output_schema": '{"type":"object","properties":{}}'}
        resp = self.client.post(reverse("ops:bot_tools_save"), payload)
        self.assertEqual(resp.status_code, 302)
        tool = BotTool.objects.get(name="demo_ops")
        self.assertEqual(tool.status, "draft")
        self.client.post(reverse("ops:bot_tool_status", args=[tool.pk]), {"status": "active"})
        tool.refresh_from_db()
        self.assertEqual(tool.status, "active")
        self.client.post(reverse("ops:bot_tool_delete", args=[tool.pk]))
        self.assertFalse(BotTool.objects.filter(pk=tool.pk).exists())

    def test_invalid_schema_shows_error_without_write(self):
        """非法 Schema 不落库并回显错误。"""
        self.client.force_login(self.admin)
        payload = {"name": "bad_schema", "description": "x", "handler_key": "date_diff",
                   "scenarios": ["chat"], "data_scope": "d", "timeout_seconds": "1",
                   "max_result_tokens": "10", "input_schema": "{", "output_schema": "{}"}
        resp = self.client.post(reverse("ops:bot_tools_save"), payload)
        self.assertEqual(resp.status_code, 400)
        self.assertContains(resp, "输入 Schema 有误", status_code=400)
        self.assertContains(resp, 'value="bad_schema"', status_code=400)
        self.assertContains(resp, 'value="chat" checked', status_code=400)
        self.assertFalse(BotTool.objects.filter(name="bad_schema").exists())

    def test_new_tool_defaults_and_status(self):
        """新建表单给出对象 Schema，列表区分本地与远端并可切换状态。"""
        self.client.force_login(self.admin)
        editor = self.client.get(reverse("ops:bot_tool_new"))
        self.assertContains(editor, '&quot;properties&quot;: {}', count=2)
        self.assertContains(editor, 'value="chat" checked')
        page = self.client.get(reverse("ops:bot_tools"))
        self.assertContains(page, 'data-filter="local"')
        self.assertContains(page, 'data-filter="mcp"')
        tool = BotTool.objects.get(name="date_diff")
        self.assertContains(page, 'aria-label="date_diff 启用状态"')
        self.client.post(reverse("ops:bot_tool_status", args=[tool.pk]), {"status": "disabled"})
        tool.refresh_from_db()
        self.assertEqual(tool.status, "disabled")


class CleanupTests(TestCase):
    """授权表与字段已移除；admin 只读登记存在。"""

    def test_consent_models_removed(self):
        """BotMcpGrant/BotMcpRequest 不再存在。"""
        names = {model.__name__ for model in apps.get_app_config("bot").get_models()}
        self.assertNotIn("BotMcpGrant", names)
        self.assertNotIn("BotMcpRequest", names)
        self.assertNotIn("mcp_capable", {field.name for field in BotTurn._meta.fields})
        self.assertNotIn("enabled", {field.name for field in BotMcpServer._meta.fields})
