"""``bot_usage_report``:打印或导出感情 bot 的用量与成本(只读)。

为什么要有这个命令:``/ops/bots/usage/`` 页面适合「看一眼」,不适合「对账」——
月末要核对花了多少、排查某天为什么突然掉量时,要的是一个能贴进表格、能存成 CSV 的
同一份数字。两处口径必须一样,所以它直接复用 ``bot.ops_views`` 里的取数与成本文案函数
(单价未配置时同样写「未配置单价」,不写 0.00)。

设计要点:
    1. **只读**:只查 ``bot_usagedaily``,不写任何表,不碰回复链路(``bot/tasks.py`` 是别人的工作面);
    2. **CSV 只有表头 + 数据行**:没有合计行,合计行会把「行数 = 记录数 + 1」的对账口径弄成两种;
    3. **合计只打到 stdout**:人看的是区间合计,机器读的是 CSV 明细。

关联文档:
    - 运维口径:docs/ops/capacity-and-reliability.md(成本看板与告警建议)
    - 设计:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§9.3、§10.3)

文件信息:
    文件名称          bot/management/commands/bot_usage_report.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-06        shiliu153          感情 bot P3:用量与成本对账命令
"""

import csv
from datetime import timedelta
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from bot.ops_views import usage_cost_text, usage_queryset, usage_row, usage_totals
from bot.services import timezone_localdate

#: 输出列顺序(表头与 CSV 同一份,改这里就同时改了 stdout 与 CSV)
HEADER = ("日期", "bot", "实例", "轮次", "输入 tokens", "输出 tokens", "失败", "成本(元)",
          "失败调用", "未返回用量", "抽取 tokens", "摘要 tokens", "辅助成本(元)")


def _cells(row: dict) -> list:
    """把一行用量整理成表格 / CSV 的单元格。

    参数说明:
        row: ``bot.ops_views.usage_row`` 返回的字典。

    返回参数:
        与 ``HEADER`` 一一对应的字符串列表。

    使用示例:
        ``_cells(row)``(见本文件 ``Command.handle``)

    备注信息:
        成本列直接用 ``cost_text``:命令行与页面必须给出同一个「未配置单价」口径。
    """
    return [
        row["date"].isoformat(),
        row["instance"].display_name,
        f"#{row['instance_id']}",
        str(row["turns"]),
        str(row["prompt_tokens"]),
        str(row["completion_tokens"]),
        str(row["failures"]),
        row["cost_text"],
        str(row["failed_calls"]),
        str(row["unknown_usage_calls"]),
        f"{row['extract_prompt_tokens']}/{row['extract_completion_tokens']}",
        f"{row['summary_prompt_tokens']}/{row['summary_completion_tokens']}",
        row["aux_cost_text"],
    ]


def _write_csv(path: Path, rows: list) -> None:
    """把明细写成 UTF-8 CSV(表头 + 数据行,不带合计)。

    参数说明:
        path: 目标文件路径,父目录必须已存在。
        rows: ``bot.ops_views.usage_row`` 返回的字典列表。

    返回参数:
        无返回值。

    使用示例:
        ``_write_csv(Path("/tmp/usage.csv"), rows)``

    备注信息:
        ``newline=""`` 是 ``csv`` 模块的要求:不写它,Windows Excel 打开会多空行。
        不用 ``utf-8-sig``:对账脚本按纯 UTF-8 读,带 BOM 会让第一列名变成 ``\\ufeff日期``。
    """
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(HEADER)
        for row in rows:
            writer.writerow(_cells(row))


class Command(BaseCommand):
    """打印 / 导出感情 bot 的按天用量与成本(只读)。"""

    help = "打印 bot 的按天用量与成本(同 /ops/bots/usage/ 口径),可导出 CSV"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_usage_report --days 7 --instance 3 --csv /tmp/usage.csv``

        备注信息:
            ``--days`` 的窗口是「从今天往回数 N 天(含今天)」,与看板主表的默认区间同口径。
        """
        parser.add_argument("--days", type=int, default=30,
                            help="看最近几天(含今天),默认 30")
        parser.add_argument("--instance", type=int, default=None,
                            help="只统计这个 bot 实例(BotInstance 主键);省略为全部")
        parser.add_argument("--csv", default="", help="把明细写到这个路径(UTF-8,带表头)")

    def handle(self, *args, **options):
        """跑查询并打印 / 导出。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项,用到 ``days`` / ``instance`` / ``csv``。

        返回参数:
            无返回值;表格走 stdout,异常以 ``CommandError`` 退出 1。

        使用示例:
            ``python manage.py bot_usage_report --days 7``

        备注信息:
            ``--instance`` 指定的实例不存在时直接报错而不是打印空表:打错 id 得到一张空表,
            会被读成「这一天没有对话」。
        """
        days = options["days"]
        if days < 1:
            raise CommandError("--days 必须 ≥ 1")
        instance_id = options["instance"]
        if instance_id is not None:
            from bot.models import BotInstance

            if not BotInstance.objects.filter(pk=instance_id).exists():
                raise CommandError(f"没有 bot 实例 #{instance_id}")

        end = timezone_localdate()
        start = end - timedelta(days=days - 1)
        queryset = usage_queryset(instance_id, start, end)
        rows = [usage_row(item) for item in queryset]
        totals = usage_totals(queryset)

        self.stdout.write(f"区间 {start.isoformat()} ~ {end.isoformat()}(共 {days} 天),"
                          f"{len(rows)} 行")
        widths = [len(title) for title in HEADER]
        for row in rows:
            for index, cell in enumerate(_cells(row)):
                widths[index] = max(widths[index], len(cell))
        self.stdout.write("  ".join(title.ljust(widths[index])
                                    for index, title in enumerate(HEADER)))
        for row in rows:
            self.stdout.write("  ".join(cell.ljust(widths[index])
                                        for index, cell in enumerate(_cells(row))))
        self.stdout.write(
            f"合计:轮次 {totals['turns']},输入 {totals['prompt_tokens']},"
            f"输出 {totals['completion_tokens']},失败 {totals['failures']},"
            f"成本 {usage_cost_text(totals['cost_micros'])},"
            f"失败调用 {totals['failed_calls']},未返回用量 {totals['unknown_usage_calls']},"
            f"辅助成本 {usage_cost_text(totals['aux_cost_micros'])}")

        csv_path = str(options.get("csv") or "").strip()
        if csv_path:
            path = Path(csv_path)
            try:
                _write_csv(path, rows)
            except OSError as exc:
                raise CommandError(f"写 CSV 失败:{exc}") from exc
            self.stdout.write(f"已写入 {path}({len(rows) + 1} 行,含表头)")
