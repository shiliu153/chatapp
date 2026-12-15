"""给准入名单里还没有 PIN 的号码批量生成凭证,并导出一份一次性明文清单。

用法::

    python manage.py allowlist_pins_issue --dry-run              # 只看规模(已脱敏)
    python manage.py allowlist_pins_issue                        # 真跑,明文打到 stdout
    python manage.py allowlist_pins_issue --output /root/pins.txt # 真跑,明文写文件(0600)

为什么需要这个命令(报告 S1):
    准入凭证从「固定验证码 + 名单」换成「每账号独立 6 位 PIN」之后,存量号码得一次性
    迁移;而 PIN 只能由人交到人手上(本项目不接短信商),所以命令的责任是
    「生成 + 落哈希 + 导出一份**一次性**明文清单」,剩下的靠人。

设计要点:
    1. **明文只存在于这一次输出里**:stdout 或 ``--output`` 指定的文件,不落库、不落日志
       (``logger`` 一行都不写号码与 PIN),也不进仓库;``--output`` 建文件用 ``O_EXCL`` +
       ``0600``,已存在就报错停下 —— 免得把上一份还没交付的清单冲掉;
    2. **幂等**:只处理 ``pin_hash`` 为空的号码,已有 PIN 的一律跳过(重复执行不会换掉
       别人的凭证,也不会把谁踢下线);
    3. **每条都留流水**:``action=pin_issue``,``operator`` 为空(命令没有操作人),
       与 ``/ops/allowlist/`` 上的「生成 PIN」同一口径;
    4. **不动会话**:首次生成 PIN 不是「凭证泄露」,不踢在线设备(重置才踢,见
       ``accounts.pins.reset_pin``);
    5. 默认连**已停用**的号码一起生成:它们以后被重新启用时就不用再补一次,而停用状态
       本身仍然挡住登录。

关联文档:
    - 运维手册:docs/ops/runbook.md「准入名单的日常运维」
    - 拍板契约:docs/superpowers/archive/specs/2026-12-11-s1-admission-credential-options.md §0.5
"""

import os

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts import pins
from accounts.models import PhoneAllowlist, PhoneAllowlistAction, PhoneAllowlistEvent
from accounts.validators import mask_phone

#: 明文清单的表头;``#`` 开头的行是给人看的,不要抄进交付内容。
_HEADER = (
    "# 准入 PIN 一次性清单 —— 交付完请立刻删除本文件,不要提交进仓库、不要贴进聊天群。\n"
    "# 每行格式:<手机号>\\t<6 位 PIN>。丢失只能重置(重置会让该账号所有端下线)。\n"
    "# 生成时间:{stamp}\n"
)


class Command(BaseCommand):
    """给名单里 ``pin_hash`` 为空的号码批量生成 PIN,并导出一次性明文清单。

    参数说明:
        无。

    返回参数:
        无返回值。

    使用示例:
        ``python manage.py allowlist_pins_issue --dry-run``

    备注信息:
        ``help`` 的语义是「批量生成准入 PIN 并导出一次性明文」;已有 PIN 的号码跳过,
        每生成一条写一条 ``PhoneAllowlistEvent``(``action=pin_issue``,无操作人)。
    """

    help = "给名单里还没有 PIN 的号码批量生成准入 PIN,并导出一份一次性明文清单"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: Django 的参数解析器。

        返回参数:
            无返回值。

        使用示例:
            ``self.add_arguments(parser)``

        备注信息:
            声明 ``--dry-run``(只看规模,不生成也不输出明文)与 ``--output``
            (把明文写进指定文件,权限 0600,已存在则报错)。
        """
        parser.add_argument(
            "--dry-run", action="store_true",
            help="只统计有多少号码还没有 PIN,不生成、不写库、不输出明文",
        )
        parser.add_argument(
            "--output", default="",
            help="把一次性明文清单写进这个文件(权限 0600);缺省打到 stdout",
        )

    def handle(self, *args, **options):
        """执行批量生成。

        参数说明:
            *args: 位置参数(管理命令框架会传,这里不用)。
            **options: 已解析的命令行选项(``dry_run`` / ``output``)。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py allowlist_pins_issue --output /root/pins.txt``

        备注信息:
            待生成的集合一次查出来就固定住:命令执行期间新加进来的号码下一轮再处理。
            全部号码的「改哈希 + 写流水」在**一个**事务里:要么整批生成,要么一条也没
            生成 —— 半批成功会让那份一次性清单与现实对不上(清单里有的没生效、
            没生效的又没出现在清单里),比失败更难收拾。
        """
        pending = list(PhoneAllowlist.objects.filter(pin_hash="").order_by("phone"))
        total = PhoneAllowlist.objects.count()
        self.stdout.write(
            f"名单共 {total} 个 / 还没有 PIN {len(pending)} 个")
        if not pending:
            self.stdout.write("没有需要生成 PIN 的号码。")
            return
        for entry in pending:
            state = "启用" if entry.is_active else "已停用"
            self.stdout.write(f"  + {mask_phone(entry.phone)}({state})")
        if options["dry_run"]:
            self.stdout.write("--dry-run:未生成、未写库、未输出明文。")
            return

        # 先把输出文件抢下来(O_EXCL):路径已存在就立刻停,不生成、不写库 ——
        # 免得把上一份还没交付的清单冲掉,也免得生成了却无处交付。
        handle = self._open_private_file(options["output"]) if options["output"] else None
        rows = []
        try:
            rows = self._generate(pending)
            payload = _HEADER.format(stamp=timezone.now().strftime("%Y-%m-%d %H:%M:%S"))
            payload += "".join(f"{phone}\t{pin}\n" for phone, pin in rows)
            if handle is not None:
                handle.write(payload)
        except Exception:
            # 半途失败:不留下空文件(它看起来像「清单已生成」)
            if handle is not None:
                handle.close()
                os.remove(handle.name)
            raise
        finally:
            if handle is not None and not handle.closed:
                handle.close()
        if handle is not None:
            self.stdout.write(self.style.SUCCESS(
                f"已生成 {len(rows)} 个 PIN,明文写在 {handle.name}(权限 0600);"
                "交付完请立刻删除这份文件。"))
        else:
            self.stdout.write(self.style.WARNING(
                f"已生成 {len(rows)} 个 PIN,明文清单如下(仅此一次,抄完请不要留在任何记录里):"))
            self.stdout.write(payload)

    def _generate(self, pending):
        """给待迁移的号码逐个生成 PIN 并落库,返回 ``(手机号, 明文)`` 列表。

        参数说明:
            pending: 待生成的 ``PhoneAllowlist`` 列表(调用方已按 ``pin_hash=""`` 查出)。

        返回参数:
            ``[(phone, pin), ...]``,顺序与入参一致。

        使用示例:
            ``rows = self._generate(pending)``

        备注信息:
            全部号码在**一个**事务里:要么整批生成,要么一条也没生成 —— 半批成功会让
            那份一次性清单与现实对不上,比直接失败更难收拾。
        """
        rows = []
        with transaction.atomic():
            for entry in pending:
                pin = pins.generate_pin()
                entry.pin_hash = pins.hash_pin(pin)
                entry.pin_updated_at = timezone.now()
                entry.pin_set_by = None
                entry.save(update_fields=["pin_hash", "pin_updated_at",
                                          "pin_set_by", "updated_at"])
                PhoneAllowlistEvent.objects.create(
                    phone=entry.phone, action=PhoneAllowlistAction.PIN_ISSUE,
                    note="命令批量生成 PIN")
                rows.append((entry.phone, pin))
        return rows

    @staticmethod
    def _open_private_file(path: str):
        """以「独占 + 0600」建出清单文件并返回可写的句柄。

        参数说明:
            path: 目标文件路径。

        返回参数:
            文本模式的写句柄(``encoding="utf-8"``)。

        使用示例:
            ``handle = Command._open_private_file("/root/pins.txt")``

        备注信息:
            用 ``O_EXCL`` 建文件:路径已存在就抛 ``CommandError`` 停下,不去覆盖上一份
            可能还没交付的清单。权限位 0600(``os.open`` 的第三个参数)保证同机其他账号
            读不到明文;建文件失败同样抛 ``CommandError``。
        """
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        try:
            fd = os.open(path, flags, 0o600)
        except FileExistsError as exc:
            raise CommandError(
                f"{path} 已存在:先确认上一份清单是否已交付并删除,再重跑") from exc
        except OSError as exc:
            raise CommandError(f"无法创建 {path}:{exc}") from exc
        return os.fdopen(fd, "w", encoding="utf-8")
