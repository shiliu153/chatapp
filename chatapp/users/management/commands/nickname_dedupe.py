"""``python manage.py nickname_dedupe [--dry-run|--apply]``

迁移(``0011_profile_nickname_unique``)已经会自动清洗,这个命令的作用是**让人在执行
迁移前先看到清单**——存量用户昵称会变,这种事不该只出现在迁移日志里。
"""

from django.core.management.base import BaseCommand

from users.nickname_dedupe import apply_renames, plan_renames


class Command(BaseCommand):
    """打印或执行存量重名昵称的改名计划。"""

    help = "列出(或执行)存量重名昵称的改名计划"

    def add_arguments(self, parser):
        """注册命令行参数。

        参数说明:
            parser: argparse 解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py nickname_dedupe --dry-run``

        备注信息:
            默认 ``--dry-run``;两个开关互斥,同时给会以 ``--apply`` 为准。
        """
        parser.add_argument("--dry-run", action="store_true", help="只打印计划(默认)")
        parser.add_argument("--apply", action="store_true", help="真的改库")

    def handle(self, *args, **options):
        """执行或打印改名计划。

        参数说明:
            *args: 位置参数,未使用。
            **options: 已解析参数;``apply`` 为真才写库。

        返回参数:
            无返回值;清单写到标准输出。

        使用示例:
            ``python manage.py nickname_dedupe --apply``(见设计文档 §3.5)

        备注信息:
            迁移已经会清洗,本命令的价值在「先看清单」:生产上先跑 ``--dry-run`` 确认
            改名方案可接受,再决定是否手工 ``--apply``。
        """
        plan = plan_renames()
        for old, new in plan:
            self.stdout.write(f"{old} -> {new}")
        if not options["apply"]:
            self.stdout.write(self.style.WARNING(f"dry-run:待改名 {len(plan)} 条"))
            return
        applied = apply_renames()
        self.stdout.write(self.style.SUCCESS(f"已改名 {len(applied)} 条"))
