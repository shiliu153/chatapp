"""会话版本下限自检:报出 ``session_version <= 0`` 的账号与端会话行(#744)。

为什么需要它
------------
imserver 收紧 ``sv == 0`` 放行之前,必须先确认库里已经没有 0 版本 —— 否则那些账号在
收紧当天集体 40101。Django 侧的保证分两层:签发兜底
(``accounts/device_session.py::ensure_version``)与一次性数据迁移
(``accounts/migrations/0010_session_version_floor.py``);本命令是**收紧前的核对口**:
两个计数都为 0 才允许动 imserver(那一半是 #745)。

为什么是管理命令而不是 ``checks.py`` 的 check
--------------------------------------------
``check`` 会跟着 ``migrate`` 与部署流水线一起跑。0 值的存在意味着「还没跑 0010」或
「又被造数 / 手改写回来了」,那是一道只该在**收紧 imserver 之前**过关的闸;把它塞进
check 会让日常 ``migrate`` 变红(早期把这类闸放进 check 的代价见
``accounts/checks.py`` 里 ``accounts.E001`` 与 #290 的记录)。要在流水线里卡,直接调本
命令看退出码即可。

用法::

    python manage.py session_version_audit             # 有 0 值 → 退出码 1
    python manage.py session_version_audit --limit 5   # 每类只列前 5 条样本
    python manage.py session_version_audit --limit 0   # 只报计数,不列样本

关联文档
--------
- 工单:#744(签发保证会话版本非 0)
- 运维入口:docs/ops/runbook.md §10.1 部署后核对单
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from accounts.models import DeviceSession

User = get_user_model()


class Command(BaseCommand):
    """统计并报出会话版本 ``<= 0`` 的账号与端会话行,给出可否收紧的结论。

    参数说明:
        无。

    返回参数:
        无返回值。

    使用示例:
        ``python manage.py session_version_audit``

    备注信息:
        只读命令,不写库。两处计数都为 0 时退出码 0(可以收紧 imserver 的 ``sv=0``
        放行),任一非 0 时抛 ``CommandError``(退出码 1),并提示先查 0010 迁移是否
        漏跑。
    """

    help = ("自检会话版本下限:报出 session_version <= 0 的账号与端会话行"
            "(都为 0 才可收紧 imserver 的 sv=0 放行,见 #744 / #745)")

    def add_arguments(self, parser):
        """加 ``--limit``:每类最多列多少条样本。

        参数说明:
            parser: argparse 解析器(``BaseCommand`` 传入)。

        返回参数:
            无返回值;直接在 ``parser`` 上加参数。

        使用示例:
            ``python manage.py session_version_audit --limit 5``

        备注信息:
            默认 20;``0`` 表示只报计数、不列样本(日志里少一行长 id 列表)。
        """
        parser.add_argument(
            "--limit", type=int, default=20,
            help="每类最多列出多少条样本 id,默认 20;0 表示只报计数")

    def handle(self, *args, **options):
        """统计两处 ``<= 0`` 的行数并给出退出码。

        参数说明:
            *args: 透传的位置参数(本命令不使用)。
            **options: 解析后的选项,本命令只读 ``limit``。

        返回参数:
            无返回值;有 0 值时抛 ``CommandError``(退出码 1)。

        使用示例:
            ``call_command("session_version_audit", limit=5)``

        备注信息:
            ``User.session_version`` 是已弃用的历史列(没有端会话行时鉴权与签发按它
            兜底),``DeviceSession.version`` 是按端会话版本 —— 两张表都可能是 0,所以
            两个计数都要看。imserver 库里 ``im_device_session`` 的核对不在本命令范围
            (跨库),写进 PR 的「留给人验」。
        """
        limit = max(0, int(options.get("limit") or 0))
        users = User.objects.filter(session_version__lte=0)
        sessions = DeviceSession.objects.filter(version__lte=0)
        user_count = users.count()
        session_count = sessions.count()

        self.stdout.write("会话版本自检(session_version <= 0):")
        self.stdout.write(f"  accounts.User.session_version   : {user_count} 个")
        if limit and user_count:
            ids = list(users.order_by("id").values_list("id", flat=True)[:limit])
            self.stdout.write(f"    样本 user_id: {', '.join(str(i) for i in ids)}")
        self.stdout.write(f"  accounts.DeviceSession.version  : {session_count} 行")
        if limit and session_count:
            rows = sessions.order_by("id").values_list("user_id", "client_type")[:limit]
            self.stdout.write("    样本 (user_id, client_type): "
                              + ", ".join(f"({uid}, {ct})" for uid, ct in rows))

        if user_count or session_count:
            raise CommandError(
                f"还有 {user_count} 个账号 / {session_count} 行端会话的会话版本 <= 0,"
                "现在不能收紧 imserver 的 sv=0 放行(#745)。先确认 0010 迁移已在本库跑过"
                "(python manage.py showmigrations accounts),再查这些行是哪来的"
                "(造数脚本 / 手改库);新签发的令牌已由 ensure_version 兜到 >= 1。"
            )
        self.stdout.write(self.style.SUCCESS(
            "两处都是 0:可以收紧 imserver 的 sv=0 放行(#745);"
            "动 imserver 前再核一次 imserver 库的 im_device_session。"))
