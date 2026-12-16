"""活跃客户端版本分布与旧 offset 分页使用计数的测试。

覆盖:
    - ``users.app_versions`` 的日去重、版本号校验(非法 / 缺失 / 超长 → ``unknown``,
      且非法字符不进 Redis 键)、平台白名单、TTL、本地时区切日与 Redis 故障降级;
    - 认证入口只在认证成功时读取 ``X-App-Version``、平台取令牌 ``ct``(不看
      ``X-Client`` 头)、匿名请求不记、Redis 挂了认证照常成功并只记 warning;
    - 命中 ``wants_legacy_offset`` 的请求(旧 offset 分页)记旧分页用户,游标请求不记。
"""

from datetime import date, datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch

from django.test import RequestFactory, TestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from accounts.tokens import SessionAccessToken
from users import activity, app_versions

DAY = date(2026, 12, 1)


def _local(day: date, hour: int = 10, minute: int = 0, second: int = 0) -> datetime:
    """造一个本地时区的时刻。

    参数说明:
        day: 本地自然日。
        hour: 小时。
        minute: 分钟。
        second: 秒。

    返回参数:
        带时区的时刻。

    使用示例:
        ``app_versions.touch(9, "app", "1.0.18", at=_local(DAY))``

    备注信息:
        时区取 ``timezone.get_current_timezone()``,与 ``app_versions`` 的切日口径一致。
    """
    return datetime(day.year, day.month, day.day, hour, minute, second,
                    tzinfo=timezone.get_current_timezone())


def _drop_day(day: date) -> None:
    """删掉某天的版本分布与旧分页集合键,避免用例之间互相污染。

    参数说明:
        day: 本地自然日。

    返回参数:
        无返回值。

    使用示例:
        ``self.addCleanup(_drop_day, DAY)``(见 ``AppVersionsUnitTests.setUp``)

    备注信息:
        版本键按 ``activity:ver:{YYYYMMDD}:*`` 模式扫描,旧分页键是固定单个键。
    """
    client = app_versions._client()
    keys = list(client.keys(f"activity:ver:{day:%Y%m%d}:*"))
    legacy = client.keys(f"activity:legacy_offset:{day:%Y%m%d}")
    keys.extend(legacy)
    if keys:
        client.delete(*keys)


class AppVersionsUnitTests(TestCase):
    """版本分布模块:去重、规范化、时区、TTL 与降级。"""

    def setUp(self):
        _drop_day(DAY)
        _drop_day(DAY + timedelta(days=1))
        self.addCleanup(_drop_day, DAY)
        self.addCleanup(_drop_day, DAY + timedelta(days=1))

    def test_touch_records_distribution_and_dims(self):
        """一次 touch 记进当日 (platform, version) 集合与 dims,同一人重复只算 1。"""
        app_versions.touch(1, "app", "1.0.18", at=_local(DAY))
        app_versions.touch(1, "app", "1.0.18", at=_local(DAY, 11))
        app_versions.touch(2, "app", "1.0.18", at=_local(DAY))
        app_versions.touch(3, "app", "1.0.4:evil", at=_local(DAY))
        app_versions.touch(4, "web", "1.0.17", at=_local(DAY))

        self.assertEqual(
            app_versions.daily_distribution(DAY),
            {"app": {"1.0.18": 2, "unknown": 1}, "web": {"1.0.17": 1}},
        )
        dims = app_versions._client().smembers(app_versions.dims_key(DAY))
        self.assertIn(b"app|1.0.18", dims)
        self.assertIn(b"app|unknown", dims)

    def test_invalid_versions_never_enter_redis_keys(self):
        """非法 / 超长 / 空版本一律记 unknown,且原字符串不会拼进键名。"""
        bad_values = ["", "1.0.4:evil", "1.0", "1.0.4 ", "x" * 100,
                      "1.0.4" + "0" * 40, "١.٠.٤"]
        for index, version in enumerate(bad_values, start=1):
            self.assertEqual(app_versions.normalize_version(version), "unknown")
            app_versions.touch(index, "app", version, at=_local(DAY))

        self.assertEqual(app_versions.daily_distribution(DAY), {"app": {"unknown": len(bad_values)}})
        client = app_versions._client()
        keys = [key.decode() for key in client.keys(f"activity:ver:{DAY:%Y%m%d}:*")]
        for key in keys:
            self.assertNotIn("evil", key)
            self.assertRegex(key, rf"^activity:ver:{DAY:%Y%m%d}:(dims|app:(unknown|\d+\.\d+\.\d+))$")

    def test_invalid_platform_is_ignored(self):
        """平台只接受 app / web;其它值不写任何键。"""
        app_versions.touch(1, "ios", "1.0.18", at=_local(DAY))
        self.assertIsNone(app_versions.daily_distribution(DAY))

    def test_day_cut_is_local_timezone(self):
        """按 Asia/Shanghai 切日:本地 23:59:59 归当天、次日 00:00:01 归次日。"""
        next_day = DAY + timedelta(days=1)
        app_versions.touch(1, "app", "1.0.18", at=_local(DAY, 23, 59, 59))
        app_versions.touch(2, "app", "1.0.18", at=_local(next_day, 0, 0, 1))
        # 2026-12-01 16:00 UTC == 2026-12-02 00:00 Asia/Shanghai
        app_versions.touch(3, "app", "1.0.18",
                           at=datetime(2026, 12, 1, 16, 0, tzinfo=dt_timezone.utc))
        self.assertEqual(app_versions.daily_distribution(DAY), {"app": {"1.0.18": 1}})
        self.assertEqual(app_versions.daily_distribution(next_day), {"app": {"1.0.18": 2}})

    def test_ttl_covers_45_days(self):
        """版本集合、dims 与旧分页集合都带 45 天 TTL。"""
        app_versions.touch(9, "app", "1.0.18", at=_local(DAY))
        app_versions.touch_legacy_offset(9, at=_local(DAY))
        client = app_versions._client()
        keys = [
            app_versions.version_key(DAY, "app", "1.0.18"),
            app_versions.dims_key(DAY),
            app_versions.legacy_offset_key(DAY),
        ]
        for key in keys:
            ttl = client.ttl(key)
            self.assertGreater(ttl, 0)
            self.assertLessEqual(ttl, activity.ACTIVITY_TTL_SECONDS)

    def test_missing_day_is_none(self):
        """没采到的日子返回 None(不是空分布),旧分页计数同样 None。"""
        self.assertIsNone(app_versions.daily_distribution(DAY))
        self.assertIsNone(app_versions.legacy_offset_count(DAY))

    def test_legacy_offset_count_dedupes_same_user(self):
        """同一人当天多次命中旧分页只算 1 人,不同人累加。"""
        app_versions.touch_legacy_offset(1, at=_local(DAY))
        app_versions.touch_legacy_offset(1, at=_local(DAY, 11))
        app_versions.touch_legacy_offset(2, at=_local(DAY))
        self.assertEqual(app_versions.legacy_offset_count(DAY), 2)

    @patch("users.app_versions.get_redis_connection", side_effect=RuntimeError("redis down"))
    def test_redis_failure_is_silent_on_write_and_read(self, _):
        """Redis 挂了:写入不抛,读取返回 None,只记 warning。"""
        app_versions.touch(9, "app", "1.0.18", at=_local(DAY))
        app_versions.touch_legacy_offset(9, at=_local(DAY))
        self.assertIsNone(app_versions.daily_distribution(DAY))
        self.assertIsNone(app_versions.legacy_offset_count(DAY))

    def test_record_legacy_offset_skips_anonymous_request(self):
        """匿名请求不写旧分页集合。"""
        request = RequestFactory().get("/api/v1/posts", {"offset": "0"})
        app_versions.record_legacy_offset(request)
        self.assertIsNone(app_versions.legacy_offset_count(timezone.localdate()))


class AuthVersionHeaderTests(APITestCase):
    """认证入口读取 X-App-Version:只在认证成功时记,平台取令牌 ct。"""

    def setUp(self):
        self.today = timezone.localdate()
        _drop_day(self.today)
        self.addCleanup(_drop_day, self.today)
        self.user = User.objects.create_user(phone="13800138000")
        self.app_token = str(SessionAccessToken.for_user(self.user, "app"))
        self.web_token = str(SessionAccessToken.for_user(self.user, "web"))

    def _get_me(self, token, header=None, **extra):
        """用指定令牌请求 ``GET /api/v1/users/me``,可选带 ``X-App-Version``。

        参数说明:
            token: access token 原文。
            header: ``X-App-Version`` 头;``None`` 表示不带。
            **extra: 其它要透传给测试客户端的请求头。

        返回参数:
            测试客户端的响应对象。

        使用示例:
            ``self._get_me(self.app_token, "1.0.18")``

        备注信息:
            只用于本测试类:验证认证入口记录版本头且不改变 200 / 401 行为。
        """
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}", **extra}
        if header is not None:
            headers["HTTP_X_APP_VERSION"] = header
        return self.client.get("/api/v1/users/me", **headers)

    def test_authenticated_request_records_version(self):
        """带 X-App-Version 的认证请求记进当日 (app, 1.0.18);重复请求只算 1 人。"""
        self.assertEqual(self._get_me(self.app_token, "1.0.18").status_code, 200)
        self.assertEqual(
            app_versions.daily_distribution(self.today), {"app": {"1.0.18": 1}})
        self.assertEqual(self._get_me(self.app_token, "1.0.18").status_code, 200)
        self.assertEqual(
            app_versions.daily_distribution(self.today), {"app": {"1.0.18": 1}})

    def test_missing_or_invalid_header_records_unknown(self):
        """缺头 / 空串 / 非法值都记 unknown,且非法字符不进键名。"""
        self.assertEqual(self._get_me(self.app_token).status_code, 200)
        self.assertEqual(
            app_versions.daily_distribution(self.today), {"app": {"unknown": 1}})
        self.assertEqual(self._get_me(self.app_token, "").status_code, 200)
        self.assertEqual(self._get_me(self.app_token, "1.0.4:evil").status_code, 200)
        self.assertEqual(
            app_versions.daily_distribution(self.today), {"app": {"unknown": 1}})
        keys = [key.decode() for key in app_versions._client().keys(
            f"activity:ver:{self.today:%Y%m%d}:*")]
        self.assertTrue(all("evil" not in key for key in keys))

    def test_platform_comes_from_token_not_x_client_header(self):
        """令牌 ct=web + 头 X-Client: app,仍记到 web。"""
        resp = self._get_me(self.web_token, "1.0.17", HTTP_X_CLIENT="app")
        self.assertEqual(resp.status_code, 200)
        dist = app_versions.daily_distribution(self.today)
        self.assertEqual(dist, {"web": {"1.0.17": 1}})
        self.assertNotIn("app", dist)

    def test_anonymous_request_is_not_recorded(self):
        """匿名请求(401)不记版本分布。"""
        resp = self.client.get("/api/v1/users/me", HTTP_X_APP_VERSION="1.0.18")
        self.assertEqual(resp.status_code, 401)
        self.assertIsNone(app_versions.daily_distribution(self.today))

    @patch("users.app_versions.get_redis_connection", side_effect=RuntimeError("redis down"))
    def test_redis_failure_keeps_authentication_working(self, _):
        """Redis 抛错时认证照常返回 200,只记 warning。"""
        with self.assertLogs("users.app_versions", level="WARNING"):
            resp = self._get_me(self.app_token, "1.0.18")
        self.assertEqual(resp.status_code, 200)


class LegacyOffsetRecordingTests(APITestCase):
    """旧 offset 分页分支的计数:offset 请求记,游标请求不记,重复只算 1 人。"""

    def setUp(self):
        self.today = timezone.localdate()
        _drop_day(self.today)
        self.addCleanup(_drop_day, self.today)
        self.user = User.objects.create_user(phone="13800138001")
        token = str(SessionAccessToken.for_user(self.user, "app"))
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_offset_request_records_legacy_offset_user(self):
        """GET /api/v1/posts?offset=0 记当天旧分页用户;重复请求只算 1 人。"""
        self.assertEqual(self.client.get("/api/v1/posts", {"offset": 0}).status_code, 200)
        self.assertEqual(app_versions.legacy_offset_count(self.today), 1)
        self.assertEqual(self.client.get("/api/v1/posts", {"offset": 0}).status_code, 200)
        self.assertEqual(app_versions.legacy_offset_count(self.today), 1)

    def test_cursor_request_does_not_record(self):
        """不带 offset 的游标请求与带 before 的坏游标请求都不记旧分页用户。"""
        self.assertEqual(self.client.get("/api/v1/posts").status_code, 200)
        self.assertIsNone(app_versions.legacy_offset_count(self.today))
        self.assertEqual(self.client.get("/api/v1/posts", {"before": "abc"}).status_code, 400)
        self.assertIsNone(app_versions.legacy_offset_count(self.today))

    def test_paginated_response_branch_records_too(self):
        """走 config.cursor.paginated_response 的兼容分支(如 /matches?offset=0)同样记。"""
        self.assertEqual(self.client.get("/api/v1/matches", {"offset": 0}).status_code, 200)
        self.assertEqual(app_versions.legacy_offset_count(self.today), 1)
