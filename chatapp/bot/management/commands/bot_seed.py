"""``bot_seed``:把 16 个原型种进 ``BotPersona``,并把头像复制到 ``MEDIA_ROOT``。

**不建用户**:原型只是模板,具体的人是绑定那一刻才实例化出来的(名字/城市/职业/头像
按 ``hash(user_id + 日期 + slug)`` 抽样),所以这里没有「建 bot 账号」这一步。

设计要点:
    1. **幂等**:同内容重复跑不产生新版本,``--dry-run`` 只打印将要做的事;
    2. **改内容才升版本**:``slug`` 相同但字段有变 → 新版本 +1、旧版本 ``is_active=False``,
       保证同一 slug 只有一个在用版本(MySQL 不建条件唯一索引,只能靠这里守);
    3. **linter 先跑**:``personas.lint_all()`` 有问题直接退出非零,坏数据不进库。

关联文档:
    - 实施计划:docs/superpowers/archive/plans/2026-12-03-emotion-bot.md(T2)
    - 人设规范:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§4.4)

文件信息:
    文件名称          bot/management/commands/bot_seed.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:原型与数据文件种子
"""

import shutil
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from bot import personas as persona_data
from bot.models import BotPersona

# 原型 JSON 与模型字段同名的那批字段(一一对应,便于比较「内容有没有变」)
PAYLOAD_FIELDS = (
    "gender", "age", "occupations", "avatar_pool", "tagline", "personality", "speech_style",
    "scenario", "first_mes", "mes_example", "emotion_ladder", "boundaries", "anti_ai_rules",
    "source", "license", "author",
)


def _payload(data: dict) -> dict:
    """从原型 JSON 里抽出要落库的字段。"""
    payload = {field: data.get(field) for field in PAYLOAD_FIELDS}
    payload["source"] = payload["source"] or "self"
    payload["license"] = payload["license"] or "self"
    payload["author"] = payload["author"] or ""
    return payload


def _differs(row: BotPersona, payload: dict) -> bool:
    """判断库里的版本与 JSON 内容是否不同。"""
    return any(getattr(row, field) != value for field, value in payload.items())


class Command(BaseCommand):
    """种原型与数据文件(幂等;不建用户)。"""

    help = "把 bot/data/personas 的原型种进 BotPersona 并把头像复制到 MEDIA_ROOT(不建用户)"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_seed --dry-run``

        备注信息:
            ``--slug`` 可以只种一个原型,便于改完一份人设后快速验证。
        """
        parser.add_argument("--dry-run", action="store_true", help="只打印将要做的事,不写库")
        parser.add_argument("--slug", default="", help="只处理指定原型代号")

    def handle(self, *args, **options):
        """执行种子流程:先 lint,再逐个原型 upsert,最后复制头像。

        参数说明:
            *args: 位置参数(Django 命令框架传入,未使用)。
            **options: 命令行选项,用到 ``dry_run`` 与 ``slug``。

        返回参数:
            无返回值;数据有问题时抛 ``CommandError``(退出码非零)。

        使用示例:
            ``python manage.py bot_seed --slug xiaoman``

        备注信息:
            整个 upsert 在一个事务里,头像复制在事务之外 —— 复制失败不影响人设落库,
            下一次再跑会补上。
        """
        dry_run = bool(options.get("dry_run"))
        only_slug = str(options.get("slug") or "")

        problems = persona_data.lint_all()
        if problems:
            raise CommandError("数据文件自检未通过:\n" + "\n".join(f"  - {item}" for item in problems))

        entries = [data for data in persona_data.load_personas()
                   if not only_slug or data.get("slug") == only_slug]
        if not entries:
            raise CommandError(f"没有匹配的原型:{only_slug or '(全部)'}")

        created = updated = unchanged = 0
        with transaction.atomic():
            for data in entries:
                payload = _payload(data)
                slug = data["slug"]
                current = (BotPersona.objects.filter(slug=slug, is_active=True)
                           .order_by("-version").first())
                if current is not None and not _differs(current, payload):
                    unchanged += 1
                    self.stdout.write(f"  = {slug} v{current.version}(内容未变)")
                    continue
                latest_version = (BotPersona.objects.filter(slug=slug)
                                  .order_by("-version").values_list("version", flat=True).first()) or 0
                version = latest_version + 1
                action = "新建" if latest_version == 0 else f"升级到 v{version}"
                self.stdout.write(f"  + {slug} {action}")
                if dry_run:
                    created += 1
                    continue
                BotPersona.objects.filter(slug=slug, is_active=True).update(is_active=False)
                BotPersona.objects.create(slug=slug, version=version, is_active=True, **payload)
                if latest_version == 0:
                    created += 1
                else:
                    updated += 1

        copied = self._sync_avatars(dry_run)
        prefix = "[dry-run] " if dry_run else ""
        self.stdout.write(self.style.SUCCESS(
            f"{prefix}原型:新建 {created} / 升级 {updated} / 未变 {unchanged};"
            f"头像同步 {copied} 个文件"))

    def _sync_avatars(self, dry_run: bool) -> int:
        """把 ``assets/avatars`` 下的文件复制到 ``MEDIA_ROOT/bot/avatars``。

        参数说明:
            dry_run: 为真时只统计,不落盘。

        返回参数:
            实际复制(或将要复制)的文件数。

        备注信息:
            用「大小相同就跳过」判重:占位图与真图都是静态资源,内容不变时不需要重写。
        """
        source_dir = persona_data.AVATAR_DIR
        target_dir = Path(settings.MEDIA_ROOT) / persona_data.AVATAR_MEDIA_SUBDIR
        if not dry_run:
            target_dir.mkdir(parents=True, exist_ok=True)
        copied = 0
        for path in sorted(source_dir.glob("*")):
            if not path.is_file():
                continue
            target = target_dir / path.name
            if target.is_file() and target.stat().st_size == path.stat().st_size:
                continue
            copied += 1
            if not dry_run:
                shutil.copy2(path, target)
        return copied
