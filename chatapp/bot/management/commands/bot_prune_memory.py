"""``bot_prune_memory``:删过期记忆、把超额的低分记忆裁掉(置顶不参与)。

为什么必须有这个命令:记忆点只在 Qdrant 里,而且「衰减」是读时算的 —— 不写库、也
不会自动消失。没有裁剪的话,一个聊了半年的 binding 会攒下几千条只说过一次的话,
每轮读路径都要把它们全取回来打分(单 binding 上限 2000 就是为这件事兜底的)。

与另外两个命令的分工(不要互相替代):

    - ``bot_prune_memory``(**本命令**):只扫 ``status=active`` 的绑定,语义是「控制增长」——
      删过期点与超额的低分点,让在读的会话不越攒越多;
    - ``bot_memory_orphans``:读差集,语义是「回收孤儿」—— Qdrant 里有、``BotBinding`` 表里
      已经没有归属的点(注销 / 历史绑定留下的),它们不会被本命令扫到;
    - ``bot_memory_purge_pending``:执行清空待办表里还 ``pending`` 的行,语义是「把没删成的
      删成」—— 注销 / 解绑 / 用户清空走的那条路径。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§6.5)

文件信息:
    文件名称          bot/management/commands/bot_prune_memory.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-06        shiliu153          感情 bot P1:记忆裁剪命令
    2026-12-11        shiliu153          写清与孤儿对账 / 清空待办两个命令的分工
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from bot import memory
from bot.models import BotBinding


class Command(BaseCommand):
    """裁剪 Qdrant 里的过期与超额记忆。"""

    help = "删过期记忆与超出 BOT_MEMORY_MAX_PER_USER 的低分记忆(pinned 不参与裁剪)"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_prune_memory --dry-run``

        备注信息:
            ``--binding`` 只裁一个绑定(排障用);``--dry-run`` 只统计不删,
            便于先确认规模 —— 删掉记忆是不可恢复的。
        """
        parser.add_argument("--binding", type=int, default=None,
                            help="只裁这一个绑定(BotBinding 主键);默认全部 active 绑定")
        parser.add_argument("--dry-run", action="store_true", help="只统计,不删除")

    def handle(self, *args, **options):
        """逐个绑定裁剪,打印汇总。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项,用到 ``binding`` 与 ``dry_run``。

        返回参数:
            无返回值;结果打印为「过期 N / 超额 M」汇总。

        使用示例:
            ``python manage.py bot_prune_memory``(每日定时跑一次)

        备注信息:
            只处理 ``active`` 绑定的记忆:解绑后记忆不自动清(用户还能回来接着聊),
            但它不再增长,也就没必要每天扫一遍。注销 / 历史绑定留下的孤儿点不在本命令的
            口径里(见 ``bot_memory_orphans``)。Qdrant 不可用时直接报错退出,
            不静默成功 —— 定时任务静默失败等于裁剪从来没有跑过。
        """
        dry_run = bool(options.get("dry_run"))
        binding_id = options.get("binding")
        queryset = BotBinding.objects.filter(status=BotBinding.Status.ACTIVE)
        if binding_id:
            queryset = queryset.filter(pk=binding_id)
        else:
            queryset = queryset.order_by("pk")

        limit = int(getattr(settings, "BOT_MEMORY_MAX_PER_USER", 2000))
        now = timezone.now()
        total_expired = 0
        total_trimmed = 0
        touched = 0
        try:
            if not dry_run:
                # 集合与索引的存在性由这里兜底:上线后第一次定时裁剪就该把集合建好
                memory.get_store().ensure()
            for binding in queryset.iterator():
                if dry_run:
                    points = memory.get_store().scroll(
                        binding.pk, limit=memory.SCROLL_HARD_LIMIT, expired_ok=True)
                    expired = 0
                    alive = 0
                    for point in points:
                        expires = memory._parse_ts(point["payload"].get("expires_at"))
                        if expires is not None and expires <= now:
                            expired += 1
                        else:
                            alive += 1
                    total_expired += expired
                    self.stdout.write(
                        f"binding#{binding.pk}: 共 {len(points)} 条,过期 {expired} 条,"
                        f"存活 {alive} 条(上限 {limit},未删除)")
                    continue
                stats = memory.prune_binding(binding.pk, now=now, max_per_user=limit)
                if stats["expired"] or stats["trimmed"]:
                    touched += 1
                total_expired += stats["expired"]
                total_trimmed += stats["trimmed"]
        except memory.MemoryUnavailable as exc:
            raise CommandError(f"Qdrant 不可用,裁剪未执行:{exc}") from exc

        if dry_run:
            self.stdout.write(self.style.WARNING(f"只统计未删除:过期 {total_expired} 条"))
            return
        self.stdout.write(self.style.SUCCESS(
            f"裁剪完成:过期 {total_expired} 条,超额 {total_trimmed} 条,"
            f"涉及 {touched} 个绑定"))
