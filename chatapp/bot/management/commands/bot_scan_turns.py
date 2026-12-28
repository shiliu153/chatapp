"""``bot_scan_turns``:手动触发一轮到期恢复 / 入站找回扫描(与 Celery Beat 共用服务)。"""

from django.core.management.base import BaseCommand

from bot import recovery


class Command(BaseCommand):
    """扫描到期轮次与待处理入站事件,可选只读盘点历史无租约轮次。"""

    help = "扫描到期恢复 / 卡死租约 / 待处理入站事件(按绑定去重后投递)"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 参数解析器。
        """
        parser.add_argument("--bot-user-id", type=int, default=None,
                            help="只扫描某个 bot 账号名下的绑定")
        parser.add_argument("--no-dispatch", action="store_true",
                            help="只列出待处理的绑定主键,不入队")
        parser.add_argument("--audit-legacy", action="store_true",
                            help="只读盘点历史无租约轮次,不做任何写操作")
        parser.add_argument("--limit", type=int, default=None,
                            help="单次最多取多少条候选")

    def handle(self, *args, **options):
        """执行扫描或只读盘点并打印结果。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项。
        """
        if options.get("audit_legacy"):
            self.stdout.write(str(recovery.inventory_legacy_turns()))
            return
        result = recovery.scan_due(
            bot_user_id=options.get("bot_user_id"),
            limit=options.get("limit"),
            dispatch=not options.get("no_dispatch"),
        )
        self.stdout.write(str(result))
