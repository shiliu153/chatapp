"""通过白名单发现、检查、审核或停用日历服务。

文件信息:
    文件名称          bot/management/commands/bot_mcp.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-27        新增 MCP 授权与运维
"""

from django.core.management.base import BaseCommand, CommandError

from bot.agent.tools.registry import ToolError
from bot.mcp import operations


class Command(BaseCommand):
    """直接在管理进程运行，与后台共享审核及探测规则。"""

    def add_arguments(self, parser):
        """声明允许的操作。

        参数说明:
            parser: 命令参数解析器。
        """
        parser.add_argument("action", choices=["discover", "health", "approve", "disable"])
        parser.add_argument("--digest", default="")

    def handle(self, *args, **options):
        """执行运维操作，不接受任意服务地址。

        参数说明:
            args: 位置参数。
            options: 操作与操作者审核的目录摘要。
        """
        action = options["action"]
        try:
            if action in ("discover", "health"):
                server = operations.configured()
                status = operations.probe(server.pk)
                server.refresh_from_db()
                if status != "ok" and (action == "health" or not server.candidate):
                    raise CommandError(status)
                info = operations.summary(server)
                if action == "discover":
                    self.stdout.write(info["catalog"])
                return f"{server.name} {server.endpoint} {status} {info['checksum']}"
            server = operations.review(action, options["digest"])
            return f"{server.name} enabled={server.enabled}"
        except ToolError as exc:
            raise CommandError(exc.category) from exc
