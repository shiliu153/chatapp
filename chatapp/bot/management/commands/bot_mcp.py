"""管理 MCP 服务：列表、新增、探测、审核、健康检查、停用与删除。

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
    2026-12-28        改为通用服务管理命令，主入口在运营台
"""

from django.core.management.base import BaseCommand, CommandError

from bot.agent.tools.registry import ToolError
from bot.mcp import operations
from bot.models import BotMcpServer


class Command(BaseCommand):
    """直接在管理进程运行，与运营台共享探测、审核与服务管理规则。"""

    help = "管理 MCP 服务：list/add/discover/approve/health/disable/delete"

    def add_arguments(self, parser):
        """声明允许的操作与参数。

        参数说明:
            parser: 命令参数解析器。
        """
        parser.add_argument("action", choices=["list", "add", "discover", "approve", "health",
                                               "disable", "delete"])
        parser.add_argument("--server", default="", help="服务 key")
        parser.add_argument("--digest", default="", help="approve 用的候选目录摘要")
        parser.add_argument("--key", default="", help="add 用的服务 slug")
        parser.add_argument("--name", default="", help="add 用的服务显示名")
        parser.add_argument("--endpoint", default="", help="add 用的 HTTPS 地址")
        parser.add_argument("--credential-ref", default="", help="add 用的凭据环境变量名")
        parser.add_argument("--timeout-ms", type=int, default=3000)
        parser.add_argument("--max-concurrency", type=int, default=2)

    def handle(self, *args, **options):
        """执行管理操作并输出结果。

        参数说明:
            args: 位置参数。
            options: 操作与参数。
        """
        action = options["action"]
        try:
            if action == "list":
                for server in BotMcpServer.objects.order_by("key"):
                    self.stdout.write(
                        f"{server.key} {server.name} status={server.status} health={server.health or '-'} "
                        f"endpoint={server.endpoint} tools={server.tools.count()}")
                return None
            if action == "add":
                server = operations.create_server(
                    None, key=options["key"], name=options["name"], endpoint=options["endpoint"],
                    credential_ref=options["credential_ref"],
                    protocol_version="2025-11-25", timeout_ms=options["timeout_ms"],
                    max_concurrency=options["max_concurrency"])
                self.stdout.write(f"{server.key} created status={server.status}")
                return None
            server = BotMcpServer.objects.filter(key=options["server"]).first()
            if server is None:
                raise CommandError("mcp_missing")
            if action in ("discover", "health"):
                status = operations.probe(server.pk)
                server.refresh_from_db()
                if status != "ok" and (action == "health" or not server.candidate):
                    raise CommandError(status)
                info = operations.summary(server)
                if action == "discover":
                    self.stdout.write(info["catalog"])
                self.stdout.write(f"{server.name} {server.endpoint} {status} {info['checksum']}")
                return None
            if action == "approve":
                server = operations.approve(server.pk, options["digest"], None)
                self.stdout.write(f"{server.name} status={server.status}")
                return None
            if action == "disable":
                server = operations.disable(server.pk, None)
                self.stdout.write(f"{server.name} status={server.status}")
                return None
            operations.delete_server(server.pk, None)
            self.stdout.write(f"{server.key} deleted")
            return None
        except ToolError as exc:
            raise CommandError(exc.category) from exc
