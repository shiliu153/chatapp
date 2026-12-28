"""``bot_probe_mcp``:同步探测所有已审核启用的 MCP 服务并自动同步工具目录。

为什么要有这个命令:服务器上目前没有常驻 Celery beat，定时任务是 crontab 里的
``manage.py`` 命令；有 beat 时由 ``bot.tasks.probe_mcp_servers`` 按
``BOT_MCP_PROBE_INTERVAL``（默认 600 秒）周期触发，两者调同一个函数。

文件信息:
    文件名称          bot/management/commands/bot_probe_mcp.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-28        周期探测 MCP 服务并自动同步工具
"""

from django.core.management.base import BaseCommand

from bot.tasks import probe_mcp_servers


class Command(BaseCommand):
    """同步探测全部 active MCP 服务，打印每个服务的健康结果。"""

    help = "探测所有已启用的 MCP 服务并自动同步工具目录（给 cron 或排障用）"

    def handle(self, *args, **options):
        """执行一次周期探测并打印结果。

        参数说明:
            *args: 位置参数（未使用）。
            **options: 命令行选项（未使用）。

        返回参数:
            无返回值；逐行输出 ``server_key health``。
        """
        result = probe_mcp_servers()
        for key in sorted(result):
            self.stdout.write(f"{key} {result[key]}")
