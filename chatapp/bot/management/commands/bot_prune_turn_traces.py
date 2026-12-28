"""``bot_prune_turn_traces``:删除超过保留期的匿名运行追踪(默认 14 天)。

``BotTurnTrace`` 只存匿名追踪号、阶段、耗时、模型版本、调用数、降级与终态等元数据,
不含用户原文 / 模型正文 / 工具参数。``bot_prune_turns`` 管的是对话原文打码,两者不是
同一件事;本命令与 Celery Beat 的 ``bot.tasks.prune_turn_traces`` 调同一个任务。

关联文档:
    - P1 方案:agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md(§3.3、§6)

文件信息:
    文件名称          bot/management/commands/bot_prune_turn_traces.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-C 匿名运行追踪保留期清理命令
"""

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from bot import tasks


class Command(BaseCommand):
    """删除超过 ``BOT_TRACE_RETENTION_DAYS`` 的匿名运行追踪。"""

    help = "删除超过保留期的匿名运行追踪元数据(默认 14 天,不含原文与正文)"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_prune_turn_traces --dry-run``

        备注信息:
            ``--days`` 只用于排查;``--dry-run`` 只统计不删除。
        """
        parser.add_argument("--dry-run", action="store_true", help="只统计,不删除")
        parser.add_argument("--days", type=int, default=None,
                            help="覆盖 BOT_TRACE_RETENTION_DAYS(天);排查时用")

    def handle(self, *args, **options):
        """执行一次清理并打印一行可贴进运维记录的汇总。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项,用到 ``dry_run`` 与 ``days``。

        返回参数:
            无返回值;输出形如 ``deleted=12 cutoff=2026-12-08``。

        使用示例:
            ``python manage.py bot_prune_turn_traces``(每小时定时跑一次)

        备注信息:
            保留期给 0 或负数直接报错,不静默清空整表。
        """
        days = options.get("days")
        if days is not None and days <= 0:
            raise CommandError("--days 必须是正整数(0 天等于清空全部追踪记录)")
        dry_run = bool(options.get("dry_run"))
        try:
            stats = tasks.prune_turn_traces(dry_run=dry_run, days=days)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        cutoff = timezone.localtime(stats["cutoff"]).strftime("%Y-%m-%d")
        line = f"deleted={stats['deleted']} cutoff={cutoff}"
        if dry_run:
            self.stdout.write(self.style.WARNING(f"dry-run(未删除):{line}"))
            return
        self.stdout.write(self.style.SUCCESS(f"运行追踪清理完成:{line}"))
