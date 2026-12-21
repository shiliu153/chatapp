"""``bot_memory_purge_pending``:把还留在 ``pending`` 的记忆清空待办再执行一遍。

什么时候用它:``bot_memory_purge`` 任务重试穷尽(max_retries 用完)之后,待办行会停在
``pending`` 并带着 ``last_error`` —— 本命令是人工兜底;备份恢复演练之后也要跑一次,
把「恢复出来的库里记着已确认删除、但 Qdrant 快照里还有」的点重放掉。

设计要点:
    1. **按 id 取、按 id 执行**:与任务同一条路径(``purge.execute``),不存在「命令删得掉、
       任务删不掉」两套实现;
    2. **一次一批**:``--limit`` 控制单次处理量,避免一口气把几千条待办全压在一台 worker 上;
    3. **失败的继续留在 ``pending``**:命令不吞异常也不回滚别人的成果,处理完打印汇总,
       有失败就非零退出 —— 定时任务静默失败等于从来没跑过。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-11-s4-ai-memory-deletion-design.md(§2.4)
    - 运维手册:docs/ops/runbook.md(恢复演练后重放)

文件信息:
    文件名称          bot/management/commands/bot_memory_purge_pending.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-11        shiliu153          清空待办兜底命令(--limit)
"""

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from bot import memory, purge
from bot.models import BotMemoryPurge


class Command(BaseCommand):
    """重跑 ``pending`` 状态的记忆清空待办。"""

    help = "执行 bot_memory_purge 待办表里仍为 pending 的行(重试穷尽后的兜底)"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_memory_purge_pending --limit 50``

        备注信息:
            ``--limit`` 只影响「本次最多处理多少行」,不删待办行:成功置 ``done``(保留审计),
            失败留在 ``pending`` 等下一次。
        """
        parser.add_argument("--limit", type=int, default=50,
                            help="本次最多处理多少条待办(默认 50)")

    def handle(self, *args, **options):
        """取最早的一批 ``pending`` 逐条执行,打印汇总。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项,用到 ``limit``。

        返回参数:
            无返回值;有失败时抛 ``CommandError``(命令退出码非零)。

        使用示例:
            ``python manage.py bot_memory_purge_pending``

        备注信息:
            只挑 ``pending``:``done`` 的行是审计记录,重跑没有意义,还会掩盖「其实没删」的
            历史。按 ``created_at`` 升序:先积压的先做,新待办等下一轮。
        """
        limit = max(1, int(options.get("limit") or 50))
        rows = list(BotMemoryPurge.objects
                    .filter(state=BotMemoryPurge.State.PENDING)
                    .order_by("created_at", "pk")[:limit])
        if not rows:
            self.stdout.write(self.style.SUCCESS("没有待清空的记忆待办"))
            return

        done = 0
        failed: list[tuple[int, str]] = []
        for row in rows:
            try:
                purge.execute(row)
            except memory.MemoryUnavailable as exc:
                failed.append((row.pk, str(exc)))
                continue
            done += 1

        finished_at = timezone.now().strftime("%Y-%m-%d %H:%M:%S")
        self.stdout.write(
            f"[{finished_at}] 处理 {len(rows)} 条:成功 {done},失败 {len(failed)}")
        for purge_id, reason in failed:
            self.stdout.write(self.style.WARNING(f"  purge#{purge_id} 失败:{reason}"))
        if failed:
            raise CommandError(
                f"{len(failed)} 条待清空仍然失败(仍在 pending,可稍后重跑):"
                f"最可能的原因是 Qdrant 不可用")
        self.stdout.write(self.style.SUCCESS(f"已清空 {done} 条待办"))
