from django.db import migrations, models


class Migration(migrations.Migration):
    """BotTool 增加 remote_missing：区分远端消失触发的自动停用与管理员手动停用。"""

    dependencies = [
        ("bot", "0016_remove_mcp_consent_models"),
    ]

    operations = [
        migrations.AddField(
            model_name="bottool",
            name="remote_missing",
            field=models.BooleanField(default=False, verbose_name="远端已移除（自动停用）"),
        ),
    ]
