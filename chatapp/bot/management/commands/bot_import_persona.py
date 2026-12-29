"""``bot_import_persona``:把 Character Card V2(JSON / PNG)导成一条 ``BotPersona`` 版本。

导入器只做三件事:映射(交给 ``bot/ccv2.py``)、比版本、写库;人设语义与运行时一概不动。

设计要点:
    1. **linter 先跑、失败一行都不写库**:映射完成后立刻调 ``personas.validate_persona``,
       有任何问题就 ``CommandError`` 退出非零 —— 坏数据一旦进库,后面每一轮对话都在用坏人设;
    2. **版本化照 ``bot_seed`` 的口径**:同 slug 内容有变 → ``max(version)+1`` 并把旧的
       ``is_active`` 置假;内容一致 → 不写库;``--activate`` 才把新版本设为在用;
    3. **``--dry-run`` / ``--lint-only`` 都不碰库**:审别人的角色卡时只想要结论,不想要副作用。

注意事项:
    ``--activate`` 对 NC 类协议无效(强制 ``is_active=False``),输出里会点名警告;
    同一 slug 只允许一个在用版本这条 MySQL 没有条件索引兜底,所以「先置假再写新」必须同事务。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§4.4)
    - 实施计划:docs/superpowers/archive/plans/2026-12-03-emotion-bot.md(§7 P3)

文件信息:
    文件名称          bot/management/commands/bot_import_persona.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-06        shiliu153          感情 bot P3:CCv2 人设导入器
"""

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from bot import ccv2
from bot.models import BotPersona


class Command(BaseCommand):
    """把一份 CCv2 角色卡导成 ``BotPersona`` 的新版本(先 lint,后写库)。"""

    help = "导入 Character Card V2(JSON/PNG)为 BotPersona 版本;linter 不过一行都不写库"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_import_persona card.json --dry-run``

        备注信息:
            ``--lint-only`` 与 ``--dry-run`` 都不写库:前者只看 linter 结论,后者额外打印
            将要写入的字段差异。``--sidecar`` 是补 CCv2 缺失字段的补丁文件(与本仓 schema 同形)。
        """
        parser.add_argument("path", help="角色卡路径:.json(CCv2 或本仓形状)或 .png")
        parser.add_argument("--slug", default="", help="覆盖从角色名派生的 slug(中文名派生不出好看的)")
        parser.add_argument("--sidecar", default="", help="补丁 JSON 路径:补 CCv2 没有的字段")
        parser.add_argument("--source", default="", help="来源(默认取输入文件或 self)")
        parser.add_argument("--license", default="", help="协议:self / MIT / CC0 / CC-BY;NC 类强制不启用")
        parser.add_argument("--author", default="", help="作者(默认取输入文件)")
        parser.add_argument("--activate", action="store_true", help="写入后把新版本设为在用版本")
        parser.add_argument("--dry-run", action="store_true", help="只打印将要写入的字段差异,不写库")
        parser.add_argument("--lint-only", action="store_true", help="只跑 linter,不导入")

    def handle(self, *args, **options):
        """执行导入:读卡 → 映射并 lint → 比版本 → 写库。

        参数说明:
            *args: 位置参数(Django 命令框架传入,未使用)。
            **options: 命令行选项,见 ``add_arguments``。

        返回参数:
            无返回值;数据不合格或协议不允许时抛 ``CommandError``(退出码非零)。

        使用示例:
            ``python manage.py bot_import_persona card.png --slug xiaoman --activate``

        备注信息:
            写库只发生在最后一步,且「旧版本置假 + 新版本落库」在同一个事务里。
        """
        path = Path(str(options["path"]))
        if not path.is_file():
            raise CommandError(f"找不到角色卡:{path}")
        dry_run = bool(options.get("dry_run"))
        lint_only = bool(options.get("lint_only"))

        try:
            raw = ccv2.read_card(path)
            sidecar = self._read_sidecar(str(options.get("sidecar") or ""))
            result = ccv2.build_persona(
                raw, slug=str(options.get("slug") or ""), sidecar=sidecar,
                source=str(options.get("source") or ""),
                license_=str(options.get("license") or ""),
                author=str(options.get("author") or ""),
            )
        except ccv2.PersonaImportError as exc:
            raise CommandError(str(exc)) from exc

        self._report_source(path, result)
        payload = result.payload
        self.stdout.write(f"映射结果:{self._summary(payload)}")
        self.stdout.write(self.style.SUCCESS("linter:通过"))
        if lint_only:
            self.stdout.write("--lint-only:只校验,没有写库")
            return

        slug = str(payload["slug"])
        latest = BotPersona.objects.filter(slug=slug).order_by("-version").first()
        changes = ccv2.diff_payload(latest, payload)
        if latest is not None and not changes:
            self.stdout.write(f"  = {slug} v{latest.version}(内容未变,不写库)")
            self._maybe_activate(latest, result, bool(options.get("activate")), dry_run)
            return

        version = (latest.version if latest is not None else 0) + 1
        activate = bool(options.get("activate")) and result.can_activate
        if options.get("activate") and not result.can_activate:
            self.stdout.write(self.style.WARNING("协议不允许启用,忽略 --activate"))
        self._print_changes(latest, version, changes)
        if dry_run:
            self.stdout.write("[dry-run] 没有写库;去掉 --dry-run 才会落一条新版本")
            return

        fields = {name: value for name, value in payload.items() if name != "slug"}
        with transaction.atomic():
            BotPersona.objects.filter(slug=slug, is_active=True).update(is_active=False)
            BotPersona.objects.create(slug=slug, version=version, is_active=activate, **fields)
        state = "在用" if activate else "未启用"
        self.stdout.write(self.style.SUCCESS(f"已写入 {slug} v{version}({state})"))

    def _read_sidecar(self, path_text: str) -> dict:
        """读补丁文件。

        参数说明:
            path_text: ``--sidecar`` 的值;为空表示没有补丁。

        返回参数:
            补丁字典;没有给 ``--sidecar`` 时返回空字典。

        使用示例:
            ``sidecar = self._read_sidecar("xiaoman.patch.json")``

        备注信息:
            文件必须是 JSON 对象;读不动就 ``CommandError``,不猜。
        """
        if not path_text:
            return {}
        path = Path(path_text)
        if not path.is_file():
            raise CommandError(f"找不到 sidecar:{path}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise CommandError(f"sidecar 不是合法 JSON:{exc}") from exc
        if not isinstance(data, dict):
            raise CommandError("sidecar 必须是 JSON 对象(与本仓人设 schema 同形)")
        return data

    def _report_source(self, path: Path, result: ccv2.ImportResult) -> None:
        """打印来源、丢弃的键与告警。

        参数说明:
            path: 角色卡路径(只用于展示)。
            result: 映射结果。

        返回参数:
            无返回值。

        使用示例:
            ``self._report_source(path, result)``

        备注信息:
            CCv2 的丢弃清单只在 ``ccv2`` 格式下有意义;本仓形状的输入没有可丢的键。
        """
        label = "CCv2" if result.fmt == "ccv2" else "本仓形状"
        self.stdout.write(f"来源:{path}({label})")
        if result.discarded:
            self.stdout.write("丢弃的键:" + ", ".join(result.discarded))
        for note in result.notes:
            self.stdout.write(f"提示:{note}")
        for warning in result.warnings:
            self.stdout.write(self.style.WARNING(f"警告:{warning}"))

    def _summary(self, payload: dict) -> str:
        """拼一行「映射结果」摘要,便于快速核对。

        参数说明:
            payload: 将要落库的字段字典。

        返回参数:
            形如 ``slug=xiaoman gender=female age=25 …`` 的单行文本。

        使用示例:
            ``self._summary(payload)``

        备注信息:
            列表只报条数不报内容:导入时最需要确认的是「切成了几条」,内容由 diff 展示。
        """
        parts = [f"slug={payload.get('slug', '')}", f"gender={payload.get('gender', '')}",
                 f"age={payload.get('age', '')}", f"license={payload.get('license', '')}"]
        for name in ("occupations", "personality", "first_mes", "mes_example", "boundaries"):
            value = payload.get(name)
            if isinstance(value, list):
                parts.append(f"{name}={len(value)}")
        return " ".join(parts)

    def _print_changes(self, latest, version: int, changes: list[tuple[str, object, object]]) -> None:
        """打印将要写入的字段差异。

        参数说明:
            latest: 该 slug 的最新版本(可为 ``None``)。
            version: 将要写入的版本号。
            changes: ``ccv2.diff_payload`` 的结果。

        返回参数:
            无返回值。

        使用示例:
            ``self._print_changes(latest, 2, changes)``

        备注信息:
            新 slug 时没有旧值,只列字段名;``None`` 用 ``(空)`` 表示,免得和字符串 ``"None"`` 混淆。
        """
        head = f"  ~ {latest.slug} v{latest.version} → v{version}" if latest is not None else f"  + 新建 v{version}"
        self.stdout.write(head)
        for name, old, new in changes:
            if latest is None:
                self.stdout.write(f"      {name}: {_clip(new)}")
            else:
                self.stdout.write(f"      {name}: {_clip(old)} → {_clip(new)}")

    def _maybe_activate(self, latest, result: ccv2.ImportResult, want: bool, dry_run: bool) -> None:
        """内容未变但要求 ``--activate`` 时,把该版本切成在用。

        参数说明:
            latest: 该 slug 的最新版本。
            result: 映射结果(协议不允许启用时跳过)。
            want: 是否传了 ``--activate``。
            dry_run: 为真时只打印,不改库。

        返回参数:
            无返回值。

        使用示例:
            ``self._maybe_activate(latest, result, True, False)``

        备注信息:
            没有这一步,「内容没变但当前没有在用版本」会变成一个死角:重导一遍不会写库,
            也就永远启不起来。
        """
        if not want or latest.is_active:
            return
        if not result.can_activate:
            self.stdout.write(self.style.WARNING("协议不允许启用,忽略 --activate"))
            return
        if dry_run:
            self.stdout.write(f"[dry-run] 会把 v{latest.version} 设为在用")
            return
        with transaction.atomic():
            BotPersona.objects.filter(slug=latest.slug, is_active=True).update(is_active=False)
            BotPersona.objects.filter(pk=latest.pk).update(is_active=True)
        self.stdout.write(self.style.SUCCESS(f"已把 {latest.slug} v{latest.version} 设为在用(内容未变)"))


def _clip(value: object, limit: int = 40) -> str:
    """把字段值压成一行可读文本。

    参数说明:
        value: 任意字段值(字符串 / 列表 / 字典 / ``None``)。
        limit: 单值最大字符数。

    返回参数:
        截断后的展示文本;``None`` 显示为 ``(空)``。

    使用示例:
        ``_clip(["温和", "有边界感"])``

    备注信息:
        只用于输出,不影响落库内容。
    """
    if value is None:
        return "(空)"
    text = json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else str(value)
    text = text.replace("\n", " ")
    return text if len(text) <= limit else f"{text[:limit]}…"
