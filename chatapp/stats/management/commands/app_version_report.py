"""活跃客户端版本分布报告:只读 ``stats.DailyMetric``,回答「还有没有 <1.0.4 老客户端」。

给「按客户端退役,等版本分布清零」(广场旧 offset 分页与推送旧适配器退役)当自证工具:
不查 Redis、不查 IM,只汇总已经落库的每日快照。

口径:
    - 版本分布的数一律是 **用户·日**(每日活跃去重用户数之和):同一个人跨天会重复计,
      不是去重人数;``unknown`` = 没带 ``X-App-Version`` 头或头非法(只单列,不忽略);
    - ``< --below`` 用**语义化版本逐段数值比较**(1.0.9 > 1.0.4、1.0.10 > 1.0.9),
      不能按字符串比;
    - 旧 offset 分页逐日列出 ``legacy_offset_users`` 与合计 —— 这是 1.0.4 之前
      不会发版本头的老客户端的直接信号;
    - 退出码 0 只表示报告打印成功,不代表「已清零」,是否清零由人判断。

使用示例::

    python manage.py app_version_report --days 30 --below 1.0.4

关联文档:
    - 运维手册:docs/ops/runbook.md §9「每日运营指标快照」
"""

import re
from datetime import datetime, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from stats.models import DailyMetric

DATE_FORMAT = "%Y-%m-%d"
DEFAULT_DAYS = 30
DEFAULT_BELOW = "1.0.4"
UNKNOWN_VERSION = "unknown"
_VERSION_PATTERN = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


def _parse_version(text) -> tuple | None:
    """把三段数字版本号解析成整数元组。

    参数说明:
        text: 版本字符串,如 ``"1.0.4"``。

    返回参数:
        三段整数元组;不是严格三段数字时返回 ``None``。

    使用示例:
        ``_parse_version("1.0.10") > _parse_version("1.0.9")``(见本文件 ``Command._write_summary``)

    备注信息:
        比较一律用它,不要用字符串比较:``"1.0.10" < "1.0.9"`` 在字典序下为真。
    """
    if not isinstance(text, str) or _VERSION_PATTERN.fullmatch(text) is None:
        return None
    return tuple(int(part) for part in text.split("."))


def _version_order(version: str) -> tuple:
    """版本展示排序键:合法版本按语义降序,``unknown`` 排最后。

    参数说明:
        version: 版本字符串。

    返回参数:
        可比较的元组排序键。

    使用示例:
        ``sorted(versions, key=_version_order)``(见本文件 ``Command._write_distribution``)

    备注信息:
        只影响输出顺序,不参与 ``< --below`` 的阈值判定。
    """
    parsed = _parse_version(version)
    if parsed is not None:
        return (0, tuple(-part for part in parsed), version)
    if version == UNKNOWN_VERSION:
        return (1, (), version)
    return (2, (), version)


def _pct(part: int, total: int) -> str:
    """算占比并格式化成一位小数的百分比。

    参数说明:
        part: 分子。
        total: 分母。

    返回参数:
        如 ``"10.5%"``;分母为 0 时返回 ``"-"``。

    使用示例:
        ``self.stdout.write(f"... ({_pct(count, total)})")``(见本文件 ``Command._write_distribution``)

    备注信息:
        分母包含 ``unknown`` 与所有平台:缺失版本头的人仍是活跃用户,不能悄悄剔出分母。
    """
    if not total:
        return "-"
    return f"{part * 100.0 / total:.1f}%"


class Command(BaseCommand):
    """汇总每日快照里的活跃客户端版本分布与旧 offset 分页使用。"""

    help = "汇总 stats.DailyMetric 的活跃客户端版本分布(只读库,不查 Redis / IM)"

    def add_arguments(self, parser):
        """注册命令行参数。

        参数说明:
            parser: argparse 解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py app_version_report --days 30 --below 1.0.4``

        备注信息:
            三个参数:``--days``(窗口天数,缺省 30)、``--below``(阈值版本,缺省
            ``1.0.4``)、``--until``(窗口终点,缺省昨天,格式 ``YYYY-MM-DD``)。
        """
        parser.add_argument(
            "--days", type=int, default=DEFAULT_DAYS,
            help=f"窗口天数(含 --until 当天),缺省 {DEFAULT_DAYS}",
        )
        parser.add_argument(
            "--below", default=DEFAULT_BELOW,
            help=f"低于这个版本计入「老版本」,缺省 {DEFAULT_BELOW}(三段数字)",
        )
        parser.add_argument(
            "--until", default=None,
            help="窗口终点 YYYY-MM-DD;缺省 = 昨天(Asia/Shanghai)",
        )

    def handle(self, *args, **options):
        """读取窗口内的快照并打印版本分布、汇总、旧分页与数据覆盖。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项(``days`` / ``below`` / ``until``)。

        返回参数:
            无返回值;报告全部写进 ``self.stdout``。

        使用示例:
            ``python manage.py app_version_report --days 30 --below 1.0.4``

        备注信息:
            ``--days`` 非正、``--below`` 不是三段数字、``--until`` 解析失败时抛
            ``CommandError``(退出码 1)。只读 ``DailyMetric``,不查 Redis、不查 IM。
        """
        days = self._parse_days(options.get("days"))
        below_text = self._parse_below(options.get("below"))
        until = self._parse_until(options.get("until"))
        start = until - timedelta(days=days - 1)
        window = [start + timedelta(days=offset) for offset in range(days)]
        rows = {
            row.date: row
            for row in DailyMetric.objects.filter(date__gte=start, date__lte=until)
        }
        covered = sum(
            1 for day in window
            if rows.get(day) is not None and rows[day].app_versions is not None
        )

        self.stdout.write(f"窗口 {start:%Y-%m-%d} ~ {until:%Y-%m-%d} ({days} 天)")
        if covered == 0:
            self.stdout.write("暂无版本采集数据")
        else:
            totals = self._collect(rows, window)
            self._write_distribution(totals)
            self._write_summary(totals, below_text)
        self._write_legacy(rows, window)
        self._write_coverage(covered, days)

    def _parse_days(self, raw):
        """校验 ``--days`` 为正整数。

        参数说明:
            raw: argparse 传入的整数值。

        返回参数:
            正整数天数。

        使用示例:
            ``days = self._parse_days(options.get("days"))``(见本文件 ``handle``)

        备注信息:
            非正数抛 ``CommandError``(退出码 1)。
        """
        days = int(raw)
        if days <= 0:
            raise CommandError(f"--days 需要正整数,收到:{raw}")
        return days

    def _parse_below(self, raw):
        """校验 ``--below`` 是严格的三段数字版本号。

        参数说明:
            raw: 命令行传入的版本字符串。

        返回参数:
            原样返回的合法版本字符串。

        使用示例:
            ``below_text = self._parse_below(options.get("below"))``(见本文件 ``handle``)

        备注信息:
            不是三段数字时抛 ``CommandError``(退出码 1)。
        """
        if _parse_version(raw) is None:
            raise CommandError(f"--below 需要三段数字版本号(如 1.0.4),收到:{raw}")
        return raw

    def _parse_until(self, raw):
        """解析 ``--until``;缺省取「昨天」。

        参数说明:
            raw: 命令行传入的 ``YYYY-MM-DD`` 字符串,可能为 ``None``。

        返回参数:
            本地自然日。

        使用示例:
            ``until = self._parse_until(options.get("until"))``(见本文件 ``handle``)

        备注信息:
            ``raw`` 不是 ``YYYY-MM-DD`` 时抛 ``CommandError``(退出码 1)。
        """
        if not raw:
            return timezone.localdate() - timedelta(days=1)
        try:
            return datetime.strptime(raw, DATE_FORMAT).date()
        except ValueError as exc:
            raise CommandError(f"--until 需要 YYYY-MM-DD,收到:{raw}") from exc

    def _collect(self, rows, window):
        """把窗口内每天的 ``app_versions`` 累加成 ``{平台: {版本: 用户·日}}``。

        参数说明:
            rows: ``{date: DailyMetric}`` 映射。
            window: 日期列表(升序)。

        返回参数:
            嵌套字典:平台 → 版本 → 用户·日合计。

        使用示例:
            ``totals = self._collect(rows, window)``(见本文件 ``handle``)

        备注信息:
            累加的是每日去重用户数之和(用户·日),不是跨天去重人数。
        """
        totals = {}
        for day in window:
            row = rows.get(day)
            data = getattr(row, "app_versions", None) if row is not None else None
            if not isinstance(data, dict):
                continue
            for platform, versions in data.items():
                if not isinstance(versions, dict):
                    continue
                bucket = totals.setdefault(str(platform), {})
                for version, count in versions.items():
                    try:
                        number = int(count)
                    except (TypeError, ValueError):
                        continue
                    key = str(version)
                    bucket[key] = bucket.get(key, 0) + number
        return totals

    def _write_distribution(self, totals):
        """打印按平台、按版本的 ``用户·日`` 合计与占比。

        参数说明:
            totals: ``_collect`` 产出的嵌套字典。

        返回参数:
            无返回值。

        使用示例:
            ``self._write_distribution(totals)``(见本文件 ``handle``)

        备注信息:
            占比的分母是该平台的全部 ``用户·日``(含 ``unknown``)。
        """
        self.stdout.write("版本分布(用户·日:每日活跃去重用户数之和,同一人跨天重复计)")
        for platform in sorted(totals):
            versions = totals[platform]
            total = sum(versions.values())
            self.stdout.write(f"  {platform}:")
            for version in sorted(versions, key=_version_order):
                count = versions[version]
                self.stdout.write(f"    {version}: {count} 用户·日 ({_pct(count, total)})")
            self.stdout.write(f"    合计: {total} 用户·日")

    def _write_summary(self, totals, below_text):
        """打印 ``< --below``、``>= --below`` 与 ``unknown`` 的占比汇总。

        参数说明:
            totals: ``_collect`` 产出的嵌套字典。
            below_text: 阈值版本字符串(如 ``1.0.4``)。

        返回参数:
            无返回值。

        使用示例:
            ``self._write_summary(totals, below_text)``(见本文件 ``handle``)

        备注信息:
            版本阈值按语义化版本逐段数值比较;``unknown`` 单列,不并进 ``< --below``,
            也不从分母里忽略。
        """
        below = _parse_version(below_text)
        total = sum(sum(versions.values()) for versions in totals.values())
        below_count = 0
        unknown_count = 0
        for versions in totals.values():
            for version, count in versions.items():
                parsed = None if version == UNKNOWN_VERSION else _parse_version(version)
                if parsed is None:
                    unknown_count += count
                elif parsed < below:
                    below_count += count
        others = total - below_count - unknown_count
        self.stdout.write("汇总")
        self.stdout.write(f"  全部用户·日: {total}")
        self.stdout.write(f"  < {below_text}: {below_count} 用户·日 ({_pct(below_count, total)})")
        self.stdout.write(f"  >= {below_text}: {others} 用户·日 ({_pct(others, total)})")
        self.stdout.write(f"  unknown: {unknown_count} 用户·日 ({_pct(unknown_count, total)})")

    def _write_legacy(self, rows, window):
        """打印逐日 ``legacy_offset_users`` 与合计。

        参数说明:
            rows: ``{date: DailyMetric}`` 映射。
            window: 日期列表(升序)。

        返回参数:
            无返回值。

        使用示例:
            ``self._write_legacy(rows, window)``(见本文件 ``handle``)

        备注信息:
            值为 ``None`` 的日子表示当天没采到,不打印;全部为 ``None`` 时打印「暂无数据」。
        """
        self.stdout.write("旧 offset 分页(legacy_offset_users:当天命中旧分页分支的去重账号数)")
        values = []
        for day in window:
            row = rows.get(day)
            value = getattr(row, "legacy_offset_users", None) if row is not None else None
            if value is None:
                continue
            values.append(int(value))
            self.stdout.write(f"  {day:%Y-%m-%d}: {value}")
        if values:
            self.stdout.write(
                f"  合计: {sum(values)} 用户·日(有数据 {len(values)} / 窗口 {len(window)} 天)"
            )
        else:
            self.stdout.write("  暂无数据")

    def _write_coverage(self, covered, days):
        """打印数据覆盖天数与不足 30 天的提示。

        参数说明:
            covered: 窗口内有 ``app_versions`` 的天数。
            days: 窗口总天数。

        返回参数:
            无返回值。

        使用示例:
            ``self._write_coverage(covered, days)``(见本文件 ``handle``)

        备注信息:
            ``days == 30`` 且覆盖不足 30 天时明确提示「不能据此判定清零」:数据窗口
            不完整时不能拿来当老客户端已退场的证据。
        """
        self.stdout.write(f"有版本采集数据 {covered} / 窗口 {days} 天")
        if days == DEFAULT_DAYS and covered < DEFAULT_DAYS:
            self.stdout.write("提示:有版本采集数据不足 30 天，不能据此判定清零")
