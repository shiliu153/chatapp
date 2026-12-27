"""BotTool / BotToolRegistryState / bot.manage_tools 的模型与种子测试。"""

from django.db import IntegrityError
from django.test import TestCase

from accounts.models import User

from .models import BotMcpServer, BotTool, BotToolRegistryState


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
