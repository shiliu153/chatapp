"""昵称唯一约束与存量清洗的用例。

覆盖三件事:非空昵称严格唯一、空昵称可以多行、迁移会把存量重名改成 -2/-3 后缀。

为什么存量清洗用 ``TransactionTestCase`` + ``MigrationExecutor``:唯一索引一旦存在,
库里就再也插不进第二条重名 —— 想在「约束已建好」的状态下造现场是不可能的
(``SET UNIQUE_CHECKS=0`` 也绕不过函数索引,2026-12-14 实测)。所以先退回 ``0010``
造重名,再正向跑 ``0011`` 看清洗结果,这才是迁移真实发生的那条路径。
"""

from io import StringIO

from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase

from accounts.models import User
from users.models import Profile
from users.nickname_dedupe import apply_renames, plan_renames

BEFORE_UNIQUE = ("users", "0010_profilevoice_pending_token")
WITH_UNIQUE = ("users", "0011_profile_nickname_unique")


def make_user(phone: str) -> User:
    """建一个最小账号。

    参数说明:
        phone: 手机号,同库内唯一。

    返回参数:
        新建的 ``User``。
    """
    return User.objects.create_user(phone=phone)


def migrate_to(target: tuple[str, str]) -> None:
    """把数据库迁到指定节点(测试里用来来回切换「约束前 / 约束后」)。

    参数说明:
        target: ``(app_label, migration_name)``。

    返回参数:
        无返回值。

    使用示例:
        ``migrate_to(BEFORE_UNIQUE)``(见 ``NicknameDedupeMigrationTests.setUp``)

    备注信息:
        每次都新建 ``MigrationExecutor``:它缓存迁移图,复用旧实例会把「已经迁过」的
        判断用错(反向再正向跑同一实例是经典坑)。
    """
    MigrationExecutor(connection).migrate([target])


def migrate_to_latest() -> None:
    """迁回全部应用的最新节点,把测试库恢复成正常状态。

    参数说明:
        无。

    返回参数:
        无返回值。

    使用示例:
        ``self.addCleanup(migrate_to_latest)``(见 ``NicknameDedupeMigrationTests``)

    备注信息:
        必须放在 ``addCleanup`` 里:断言失败时也要把库迁回来,否则后续用例会在
        「还没建唯一索引」的库上跑,红成一片假故障。
    """
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(executor.loader.graph.leaf_nodes())


class NicknameUniqueTests(TestCase):
    """唯一索引本身的行为。"""

    def test_same_nickname_rejected(self):
        """两个不同账号不能拥有同一个昵称。"""
        a, b = make_user("13900000001"), make_user("13900000002")
        Profile.objects.create(user=a, nickname="小明")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Profile.objects.create(user=b, nickname="小明")

    def test_empty_nickname_allowed_many(self):
        """空昵称映射成 NULL,允许多行(资料没填完的账号)。"""
        for phone in ("13900000011", "13900000012", "13900000013"):
            user = make_user(phone)
            Profile.objects.create(user=user, nickname="")

    def test_case_and_width_are_distinct(self):
        """原样严格唯一:大小写与全半角视为不同昵称。"""
        a, b = make_user("13900000021"), make_user("13900000022")
        Profile.objects.create(user=a, nickname="ｍing")
        Profile.objects.create(user=b, nickname="Ming")


class NicknameDedupeMigrationTests(TransactionTestCase):
    """存量重名清洗规则,以及把它接进迁移的那一步。"""

    def setUp(self):
        """退回「还没有唯一索引」的 0010,并登记收尾时迁回最新。"""
        self.addCleanup(migrate_to_latest)
        migrate_to(BEFORE_UNIQUE)

    def _seed(self, nickname: str, phones: tuple[str, ...]) -> list[Profile]:
        """在 0010 状态造一组同昵称资料。

        参数说明:
            nickname: 这组资料共用的昵称。
            phones: 依次对应每行资料的手机号(顺序即 ``user_id`` 升序)。

        返回参数:
            新建的 ``Profile`` 列表,顺序与 ``phones`` 一致。

        使用示例:
            ``self._seed("小明", ("13900000031", "13900000032"))``
        """
        return [Profile.objects.create(user=make_user(phone), nickname=nickname)
                for phone in phones]

    def test_plan_keeps_oldest(self):
        """计划保留 id 最小的那个,其余加 -2 / -3。"""
        self._seed("小明", ("13900000031", "13900000032", "13900000033"))
        self.assertEqual(plan_renames(), [("小明", "小明-2"), ("小明", "小明-3")])

    def test_apply_renames_and_idempotent(self):
        """执行后昵称互不相同,再跑一次不再改动。"""
        self._seed("小明", ("13900000041", "13900000042", "13900000043"))
        apply_renames()
        names = list(Profile.objects.values_list("nickname", flat=True).order_by("user_id"))
        self.assertEqual(names, ["小明", "小明-2", "小明-3"])
        self.assertEqual(apply_renames(), [])

    def test_migration_cleans_duplicates_before_adding_constraint(self):
        """迁移自己会把重名改成 -2 / -3,改完唯一索引建得上。"""
        self._seed("小明", ("13900000051", "13900000052", "13900000053"))
        migrate_to(WITH_UNIQUE)
        names = list(Profile.objects.values_list("nickname", flat=True).order_by("user_id"))
        self.assertEqual(names, ["小明", "小明-2", "小明-3"])
        # 约束真的生效了:再插一条「小明」必须失败。
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Profile.objects.create(user=make_user("13900000054"), nickname="小明")

    def test_dedupe_command_dry_run_does_not_write(self):
        """命令不带 ``--apply`` 时只打印清单,不改库。"""
        self._seed("小红", ("13900000061", "13900000062"))
        out = StringIO()
        call_command("nickname_dedupe", "--dry-run", stdout=out)
        self.assertEqual(sorted(Profile.objects.values_list("nickname", flat=True)),
                         ["小红", "小红"])
        self.assertIn("小红-2", out.getvalue())
