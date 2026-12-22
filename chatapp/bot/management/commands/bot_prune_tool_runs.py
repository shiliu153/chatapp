"""``bot_prune_tool_runs``:删除超过保留期的工具执行记录(默认 14 天)。

``BotToolRun`` 只存状态、耗时、错误类别与用量(不存参数与结果),按 spec §7.1
建议保留 14 天。``bot_prune_turns`` 管的是对话原文打码,与这里不是同一件事。

关联文档:
    - 设计与决策:docs/superpowers/specs/2026-12-22-bot-agent-design.md(§7.1)
    - 运维手册:docs/ops/bot-tools.md

文件信息:
    文件名称          bot/management/commands/bot_prune_tool_runs.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-22        shiliu153          搭子扩展 P2:工具运行记录保留期清理命令
"""

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from bot import tasks


class Command(BaseCommand):
    """删除超过 ``BOT_TOOL_RETENTION_DAYS`` 的 ``BotToolRun`` 记录。"""

    help = "删除超过保留期的工具执行记录(默认 14 天,不存参数与结果)"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_prune_tool_runs --dry-run``

        备注信息:
            ``--days`` 只用于排查;``--dry-run`` 只统计不删除。
        """
        parser.add_argument("--dry-run", action="store_true", help="只统计,不删除")
        parser.add_argument("--days", type=int, default=None,
                            help="覆盖 BOT_TOOL_RETENTION_DAYS(天);排查时用")

    def handle(self, *args, **options):
        """执行一次清理并打印一行可贴进运维记录的汇总。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项,用到 ``dry_run`` 与 ``days``。

        返回参数:
            无返回值;输出形如 ``deleted=12 cutoff=2026-12-08``。

        使用示例:
            ``python manage.py bot_prune_tool_runs``(每日定时跑一次)

        备注信息:
            保留期给 0 或负数直接报错,不静默清空整表。
        """
        days = options.get("days")
        if days is not None and days <= 0:
            raise CommandError("--days 必须是正整数(0 天等于清空全部工具记录)")
        dry_run = bool(options.get("dry_run"))
        try:
            stats = tasks.prune_tool_runs(dry_run=dry_run, days=days)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        cutoff = timezone.localtime(stats["cutoff"]).strftime("%Y-%m-%d")
        line = f"deleted={stats['deleted']} cutoff={cutoff}"
        if dry_run:
            self.stdout.write(self.style.WARNING(f"dry-run(未删除):{line}"))
            return
        self.stdout.write(self.style.SUCCESS(f"工具运行记录清理完成:{line}"))
