"""``bot_sync_pairs``:把进行中的 bot 绑定写进 imserver 的 ``im_pair``(幂等)。

为什么需要它:``/bind`` 已经同步建过配对,但 imserver 侧可能因为重启、库回滚、人工清理
而丢掉 ``im_pair`` —— 一旦丢了,用户给 bot 发消息会被 imserver 直接 ``40302`` 挡掉,
表现为「bot 不理我了」。这个命令把库里的 ``BotBinding(active)`` 重新推一遍,
顺便重建 ``bot:uids``(离线事件靠它认出收件人是 bot)。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§3.3)

文件信息:
    文件名称          bot/management/commands/bot_sync_pairs.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:配对回填
"""

from django.core.management.base import BaseCommand

from bot import services
from bot.models import BotBinding
from im import tasks as im_tasks


class Command(BaseCommand):
    """回填 bot 的 im_pair 并重建 bot:uids。"""

    help = "把 BotBinding(active) 回填进 imserver 的 im_pair,并重建 bot:uids(幂等)"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_sync_pairs --dry-run``

        备注信息:
            ``--dry-run`` 只统计不调 IM,便于先确认规模。
        """
        parser.add_argument("--dry-run", action="store_true", help="只统计,不调用 IM")

    def handle(self, *args, **options):
        """逐个绑定回填配对。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项,用到 ``dry_run``。

        返回参数:
            无返回值;结果打印为成功 / 失败条数。

        使用示例:
            ``python manage.py bot_sync_pairs``

        备注信息:
            单个绑定失败不影响其余:IM 抖动时重跑一次即可,命令本身幂等。
        """
        dry_run = bool(options.get("dry_run"))
        bindings = (BotBinding.objects.filter(status=BotBinding.Status.ACTIVE)
                    .select_related("instance").order_by("pk"))
        ok = failed = 0
        for binding in bindings:
            if dry_run:
                self.stdout.write(f"  将回填 binding#{binding.pk}:"
                                  f"{binding.user_id} ↔ {binding.instance.user_id}")
                ok += 1
                continue
            if im_tasks.pair_add_now(binding.user_id, binding.instance.user_id):
                ok += 1
            else:
                failed += 1
                self.stderr.write(f"  失败 binding#{binding.pk}:"
                                  f"{binding.user_id} ↔ {binding.instance.user_id}")

        uids = services.rebuild_uids()
        prefix = "[dry-run] " if dry_run else ""
        self.stdout.write(self.style.SUCCESS(
            f"{prefix}配对回填:成功 {ok} / 失败 {failed};bot:uids 现有 {len(uids)} 个账号"))
