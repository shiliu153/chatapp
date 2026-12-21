"""``bot_memory_orphans``:列出「Qdrant 里有点、库里已经没有绑定」的孤儿点(只读)。

为什么要有这个命令:记忆点只在 Qdrant 里,按 ``binding_id`` 过滤读写。绑定行被删掉之后
(账号注销级联、历史绑定清理),那些点既读不到也再没人删 ——
``bot_prune_memory`` 只扫 ``status=active`` 的绑定,它的语义是「控制增长」而不是「回收孤儿」。
本命令补的就是这个缺口:先看得见,再决定删。

设计要点:
    1. **默认只读**:不加 ``--apply`` 时只打印差集与条数,一条都不动 —— 孤儿清单本身是
       「记忆清理有没有漏」的对账证据,误删不可恢复;
    2. **``--apply`` 也不直接删**:按删除待办表的路子走(写 ``bot_memory_purge`` 行 +
       入队 ``bot_memory_purge`` 任务),这样删除一样有重试与审计,不会被一次网络抖动吞掉;
    3. **差集口径**:Qdrant 全集合出现过的 ``binding_id`` 减去 ``BotBinding`` 表里的**全部**
       主键(不分状态 —— ``closed`` 的绑定仍然合法拥有自己的记忆点)。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-11-s4-ai-memory-deletion-design.md(§2.3)
    - 排障手册:docs/pitfalls/backend.md「账号注销」

文件信息:
    文件名称          bot/management/commands/bot_memory_orphans.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-11        shiliu153          孤儿点对账命令(只读差集;--apply 走待办表)
"""

from django.core.management.base import BaseCommand, CommandError

from bot import memory, purge
from bot.models import BotBinding, BotMemoryPurge


class Command(BaseCommand):
    """列出(或登记删除)Qdrant 里没有绑定归属的记忆点。"""

    help = "对账 Qdrant 孤儿记忆点(库表里已无绑定的 binding_id);--apply 才登记删除"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_memory_orphans --apply``

        备注信息:
            ``--apply`` 只**登记**删除(写待办行并入队),不直接调 Qdrant 删除接口:
            删除必须留得下重试依据。``--limit`` 只影响 ``--apply`` 一次处理多少个,
            避免一口气给队列塞几千条。
        """
        parser.add_argument("--apply", action="store_true",
                            help="把孤儿点登记进清空待办表并入队(默认只打印)")
        parser.add_argument("--limit", type=int, default=200,
                            help="--apply 时最多登记多少个(默认 200)")

    def handle(self, *args, **options):
        """扫全集合算差集,打印清单;``--apply`` 时登记删除。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项,用到 ``apply`` 与 ``limit``。

        返回参数:
            无返回值;结果打印为「孤儿 N 个」清单与汇总。

        使用示例:
            ``python manage.py bot_memory_orphans``(定期对账)

        备注信息:
            Qdrant 不可用时**报错退出**,不静默返回「0 个孤儿」—— 那会让人以为对账跑过了。
            库表侧按 ``values_list`` 只取主键,不实例化 ``BotBinding``(绑定可能上万条)。
        """
        apply = bool(options.get("apply"))
        limit = max(1, int(options.get("limit") or 200))

        store = memory.get_store()
        try:
            seen = store.binding_ids()
        except memory.MemoryUnavailable as exc:
            raise CommandError(f"Qdrant 不可用,对账未执行:{exc}") from exc

        known = set(BotBinding.objects.values_list("pk", flat=True))
        orphans = sorted(seen - known)
        if not orphans:
            self.stdout.write(self.style.SUCCESS(
                f"没有孤儿点:集合里有 {len(seen)} 个 binding_id,库表里都在"))
            return

        self.stdout.write(f"孤儿点:{len(orphans)} 个 binding_id(库表里已经没有绑定)")
        for binding_id in orphans:
            self.stdout.write(f"  binding#{binding_id}")

        if not apply:
            self.stdout.write(self.style.WARNING(
                f"只打印未删除:加 --apply 登记进清空待办表(本次会处理前 {limit} 个)"))
            return

        targets = orphans[:limit]
        purge_ids = purge.register(targets, BotMemoryPurge.Reason.ORPHAN_AUDIT)
        for purge_id in purge_ids:
            purge.retry_later(purge_id)
        self.stdout.write(self.style.SUCCESS(
            f"已登记 {len(purge_ids)} 个待清空(binding_id 见上),"
            f"由 bot_memory_purge 任务执行;剩余 {len(orphans) - len(targets)} 个下次再跑"))
