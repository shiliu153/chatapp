"""``bot_prune_turns``:把超过保留期的对话原文打码(行与统计字段保留)。

为什么必须有这个命令:``BOT_TURN_RETENTION_DAYS`` 只定义在 ``config/settings.py`` 里,
没人执行它 —— 也就是说用户原话(``BotTurn.user_text`` / ``bot_text``,含家庭、健康、
感情这类最敏感的内容)会永久留在 MySQL。``bot_prune_memory`` 只管 Qdrant 里的记忆点,
管不到 ``BotTurn``。

**打码 ≠ 删除**:行必须留着 —— ``BotUsageDaily`` 的轮次统计、``BotCrisisEvent`` /
``BotProbeEvent`` 的关联、以及「这个用户聊了多久」都靠它。所以这里只把两列原文换成固定
占位串,``status`` / token / ``latency_ms`` / ``*_msg_id`` / ``created_at`` 原样保留。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§6.5、§8.5)

文件信息:
    文件名称          bot/management/commands/bot_prune_turns.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-06        shiliu153          对话原文保留期:过期打码命令
"""

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from bot import tasks


class Command(BaseCommand):
    """把超过 ``BOT_TURN_RETENTION_DAYS`` 的 ``BotTurn`` 原文换成占位串。"""

    help = "把超过保留期的对话原文打码(打码 ≠ 删除:行与统计字段保留)"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_prune_turns --dry-run --days 30``

        备注信息:
            ``--days`` 只用于排查(想立刻验证某段历史数据是否会被打到),日常按配置走;
            ``--dry-run`` 只统计不写库 —— 打码是不可逆的(原文一旦换掉就没有第二份)。
        """
        parser.add_argument("--dry-run", action="store_true", help="只统计,不写库")
        parser.add_argument("--days", type=int, default=None,
                            help="覆盖 BOT_TURN_RETENTION_DAYS(天);排查时用")

    def handle(self, *args, **options):
        """执行一次打码并打印一行可直接贴进运维记录的汇总。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项,用到 ``dry_run`` 与 ``days``。

        返回参数:
            无返回值;输出形如
            ``scanned=1234 masked=1200 range=2026-06-01..2026-06-10 cutoff=2026-06-10``。

        使用示例:
            ``python manage.py bot_prune_turns``(每日定时跑一次)

        备注信息:
            与 beat 里的 ``bot.tasks.prune_turns`` 是**同一个函数**,谁先跑都行:
            重复跑只是「没有可打码的」(``masked=0``),因为已打码的轮次两列都等于占位串。
            ``--days`` 给 0 或负数直接报错,不静默把全部原文清掉。
        """
        days = options.get("days")
        if days is not None and days <= 0:
            raise CommandError("--days 必须是正整数(0 天等于把全部原文立刻打码)")
        dry_run = bool(options.get("dry_run"))
        try:
            stats = tasks.prune_turns(dry_run=dry_run, days=days)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc

        def _day(moment):
            """把时间点格式化成 ``YYYY-MM-DD``,空值写成 ``-``。"""
            return timezone.localtime(moment).strftime("%Y-%m-%d") if moment else "-"

        line = (f"scanned={stats['scanned']} masked={stats['masked']} "
                f"range={_day(stats['oldest'])}..{_day(stats['newest'])} "
                f"cutoff={_day(stats['cutoff'])}")
        if dry_run:
            self.stdout.write(self.style.WARNING(f"dry-run(未写库):{line}"))
            return
        self.stdout.write(self.style.SUCCESS(f"打码完成:{line}"))
