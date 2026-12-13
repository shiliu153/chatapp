"""会话版本下限:存量抬版迁移与运维自检(#744)。

覆盖工单验收的后两条:

1. 数据迁移 ``0010_session_version_floor``:``User.session_version`` 与
   ``DeviceSession.version`` 的 0 行抬到 1,其它行与其它列不动,重复执行幂等;
2. 运维自检 ``session_version_audit``:有 0 值时退出码非 0,全为 0 时退出码 0。

迁移用例为什么直接调迁移函数:本仓库没有 ``MigrationExecutor`` 那套「回滚到历史状态再
前滚」的夹具,而在 MySQL 测试库上真回滚一次代价高、还容易把整个 ``TestCase`` 库带到
半迁移状态。``lift_to_floor(apps, schema_editor)`` 只用 ``apps`` 取模型、只用
``.update()`` 写库,把它当成一个普通函数用真实表验证「抬 0 / 不动 5 / 幂等」是等价的;
真正的 ``RunPython`` 注册由迁移文件本身保证(``migrate`` 会跑它)。

文件信息:
    文件名称          accounts/test_session_version_floor.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-13        shiliu655          新建(工单 #744)
"""

import importlib
from io import StringIO

from django.apps import apps as django_apps
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from accounts.models import DeviceSession, User

#: 迁移模块名以数字开头,写不出正常的 ``import`` 语句,只能走 ``importlib``。
FLOOR_MIGRATION = importlib.import_module(
    "accounts.migrations.0010_session_version_floor")


class SessionVersionFloorMigrationTests(TestCase):
    """迁移 ``0010`` 的数据部分:抬 0、不动正常行、可重复执行。"""

    def test_lifts_zero_rows_and_keeps_others(self):
        """0 值行抬到 1,正常行与其它列原样保留,行数不变。

        参数说明:
            无。

        备注信息:
            ``PositiveIntegerField`` 允许 0,历史库与造数脚本都可能写出 0;这里同时
            覆盖两张表(``User.session_version`` 与 ``DeviceSession.version``)。
        """
        zero_user = User.objects.create_user(phone="13800000201")
        User.objects.filter(pk=zero_user.pk).update(session_version=0)
        zero_session = DeviceSession.objects.create(
            user=zero_user, client_type="app", version=0)

        normal_user = User.objects.create_user(phone="13800000202")
        User.objects.filter(pk=normal_user.pk).update(session_version=5)
        normal_session = DeviceSession.objects.create(
            user=normal_user, client_type="web", version=5)
        rows_before = DeviceSession.objects.count()

        FLOOR_MIGRATION.lift_to_floor(django_apps, None)

        zero_user.refresh_from_db()
        self.assertEqual(zero_user.session_version, 1)
        zero_session.refresh_from_db()
        self.assertEqual(zero_session.version, 1)
        # 只动 version 列:端类型、所属账号、创建时间都不该被写一遍
        self.assertEqual(zero_session.client_type, "app")
        self.assertEqual(zero_session.user_id, zero_user.id)
        self.assertIsNotNone(zero_session.created_at)

        normal_user.refresh_from_db()
        self.assertEqual(normal_user.session_version, 5)
        normal_session.refresh_from_db()
        self.assertEqual(normal_session.version, 5)
        self.assertEqual(DeviceSession.objects.count(), rows_before)

    def test_rerun_is_idempotent(self):
        """重复执行不再改任何值(``WHERE ... <= 0`` 第二次匹配 0 行)。

        参数说明:
            无。
        """
        user = User.objects.create_user(phone="13800000203")
        User.objects.filter(pk=user.pk).update(session_version=0)
        DeviceSession.objects.create(user=user, client_type="web", version=0)

        FLOOR_MIGRATION.lift_to_floor(django_apps, None)
        FLOOR_MIGRATION.lift_to_floor(django_apps, None)

        user.refresh_from_db()
        self.assertEqual(user.session_version, 1)
        self.assertEqual(
            list(DeviceSession.objects.filter(user=user).values_list("version", flat=True)),
            [1],
        )


class SessionVersionAuditCommandTests(TestCase):
    """管理命令 ``session_version_audit``:两向退出码与计数文本。"""

    def test_passes_when_no_zero_versions(self):
        """没有 0 值时不报错(退出码 0),并明确说「可以收紧」。

        参数说明:
            无。
        """
        User.objects.create_user(phone="13800000211")
        out = StringIO()

        call_command("session_version_audit", stdout=out)

        self.assertIn("0 个", out.getvalue())
        self.assertIn("0 行", out.getvalue())
        self.assertIn("可以收紧 imserver", out.getvalue())

    def test_fails_on_zero_user_column(self):
        """``User.session_version = 0`` 时报出数量并以退出码 1 结束。

        参数说明:
            无。
        """
        user = User.objects.create_user(phone="13800000212")
        User.objects.filter(pk=user.pk).update(session_version=0)
        out = StringIO()

        with self.assertRaises(CommandError) as ctx:
            call_command("session_version_audit", stdout=out)

        self.assertEqual(ctx.exception.returncode, 1)
        self.assertIn("1 个", out.getvalue())

    def test_fails_on_zero_session_row(self):
        """``DeviceSession.version = 0`` 时报出数量并以退出码 1 结束。

        参数说明:
            无。
        """
        user = User.objects.create_user(phone="13800000213")
        DeviceSession.objects.create(user=user, client_type="web", version=0)
        out = StringIO()

        with self.assertRaises(CommandError) as ctx:
            call_command("session_version_audit", stdout=out)

        self.assertEqual(ctx.exception.returncode, 1)
        self.assertIn("1 行", out.getvalue())

    def test_limit_zero_reports_counts_without_samples(self):
        """``--limit 0`` 只报计数,不列样本 id(日志短、采样可关)。

        参数说明:
            无。
        """
        user = User.objects.create_user(phone="13800000214")
        User.objects.filter(pk=user.pk).update(session_version=0)
        out = StringIO()

        with self.assertRaises(CommandError):
            call_command("session_version_audit", limit=0, stdout=out)

        self.assertIn("1 个", out.getvalue())
        self.assertNotIn("样本", out.getvalue())
