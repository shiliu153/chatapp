"""把现有 MCP 服务 enabled 映射到 status；种子 date_diff / holiday_lookup；建 bot.manage_tools 权限。"""

from django.db import migrations


def seed(apps, schema_editor):
    """映射服务状态、写入现有两个工具并建权限点。"""
    BotMcpServer = apps.get_model("bot", "BotMcpServer")
    BotTool = apps.get_model("bot", "BotTool")
    Permission = apps.get_model("auth", "Permission")
    ContentType = apps.get_model("contenttypes", "ContentType")
    for server in BotMcpServer.objects.all():
        server.status = "active" if (server.enabled and server.definition_hash
                                     and server.last_verified_at) else "disabled"
        if server.status == "active":
            server.candidate_digest = server.definition_hash
        server.save(update_fields=["status", "candidate_digest"])
    BotTool.objects.create(
        name="date_diff", display_name="日期差", version=2,
        description=("计算两个日期相差的天数(end - start)。start / end 用 YYYY-MM-DD 的合法日期;"
                     "说到今天时参数写 today,由服务端按固定时区解析;原话只说了月日、没提年份时"
                     "就照原话写 MM-DD(如 05-20),不要自己补年份;服务端按原话里的年份或今天"
                     "之后最近的该月日解析。不接受表达式。结果含 days 与实际使用的 start / end。"),
        input_schema={"type": "object", "properties": {
            "start": {"type": "string", "pattern": r"^(?:\d{4}-\d{2}-\d{2}|\d{2}-\d{2}|today)$",
                      "format": "date_or_month_day"},
            "end": {"type": "string", "pattern": r"^(?:\d{4}-\d{2}-\d{2}|\d{2}-\d{2}|today)$",
                    "format": "date_or_month_day"}},
            "required": ["start", "end"], "additionalProperties": False},
        output_schema={"type": "object",
                       "properties": {"days": {"type": "integer"}, "start": {"type": "string"},
                                      "end": {"type": "string"}},
                       "required": ["days", "start", "end"], "additionalProperties": False},
        scenarios=["chat", "evidence"], data_scope="public_dates_only",
        executor_type="local", handler_key="date_diff", timeout_seconds=1.0,
        max_result_tokens=64, status="active",
    )
    calendar = BotMcpServer.objects.filter(key="calendar").first()
    BotTool.objects.create(
        name="holiday_lookup", display_name="节假日查询", version=1,
        description="仅查询中国大陆某个完整日期是否为法定节假日。日期格式 YYYY-MM-DD。",
        input_schema={"type": "object", "properties": {
            "region": {"type": "string", "enum": ["CN"]},
            "date": {"type": "string", "pattern": r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
                     "format": "date"}},
            "required": ["region", "date"], "additionalProperties": False},
        output_schema={"type": "object", "properties": {
            "region": {"type": "string", "enum": ["CN"]},
            "date": {"type": "string", "pattern": r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
                     "format": "date"},
            "is_holiday": {"type": "boolean"}},
            "required": ["region", "date", "is_holiday"], "additionalProperties": False},
        scenarios=["chat"], data_scope="public_calendar:region,date:v1",
        executor_type="mcp", server=calendar, remote_tool="holiday_lookup",
        timeout_seconds=3.0, max_result_tokens=128, cache_ttl=86400, stale_seconds=86400,
        status="active" if (calendar is not None and calendar.status == "active") else "draft",
    )
    content_type, _ = ContentType.objects.get_or_create(app_label="bot", model="bottool")
    Permission.objects.get_or_create(content_type=content_type, codename="manage_tools",
                                     defaults={"name": "可管理搭子工具与 MCP 服务"})


def unseed(apps, schema_editor):
    """反向：删权限点与种子工具（表由 0014 反向迁移删除）。"""
    BotTool = apps.get_model("bot", "BotTool")
    Permission = apps.get_model("auth", "Permission")
    BotTool.objects.filter(name__in=["date_diff", "holiday_lookup"]).delete()
    Permission.objects.filter(content_type__app_label="bot", codename="manage_tools").delete()


class Migration(migrations.Migration):
    """数据迁移 + 权限点。"""

    dependencies = [
        ("bot", "0014_bot_tool_registry"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]
    operations = [migrations.RunPython(seed, unseed)]
