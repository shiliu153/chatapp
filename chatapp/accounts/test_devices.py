"""登录设备列表与单端下线(批次 M / T1)。

覆盖工单的六条验收口径:
    1. ``GET /api/v1/devices`` 两端各一行,``current`` 只由请求头 ``X-Client`` 判定,
       从没登录过的端不返回;
    2. ``DELETE /api/v1/devices/{client_type}`` 递增该端版本并经 Celery 踢该端 IM,
       返回 204;另一端不受影响;
    3. 踢 ``web`` 之后:web 的旧 access 返 ``401`` + ``40101``,app 的 access 仍 ``200``;
    4. 重复 ``DELETE`` 同一端仍 204(幂等);非法 ``client_type`` 返 ``400`` + ``40004``;
    5. ``last_active_at`` 在登录签发令牌与 ``/auth/token/refresh`` 成功时更新;
    6. 刷新 / 登录都不会误刷另一端的活跃时间(端维度不串)。

批次 M 补丁(issue #182)再加一组「下线 = 不再出现在列表里」:
    ``DELETE`` 除了版本 +1 还打 ``logged_out_at`` 标记,列表只列未下线的端;该端
    重新登录后标记清空、重新出现,而**下线前的旧令牌仍然 401**(行没被删、版本没回退)。

测试一律把 ``im.tasks`` 的入队打桩:响应路径不许有外部调用,断言只看「是否入队」。

文件信息:
    文件名称          accounts/test_devices.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-11-14        shiliu153          补齐文件头与函数注释
"""

from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts import sms_codes
from accounts.device_session import CLIENT_APP, CLIENT_WEB, version_of
from accounts.models import DeviceSession, User
from accounts.throttles import DevicesReadThrottle, DevicesWriteThrottle
from im.tasks import kick_all_devices, kick_device


class DeviceApiTestCase(APITestCase):
    """公共夹具:一个账号 + 走真实短信登录链路、带端类型取令牌。"""

    def setUp(self):
        """准备干净缓存与一个测试账号,每个用例前重建。"""
        cache.clear()
        self.addCleanup(cache.clear)
        self.phone = "13800000001"
        self.user = User.objects.create_user(phone=self.phone)

    def issue_code(self):
        """直接落一个验证码,绕开 60 秒重发间隔。

        参数说明:
            无。

        返回参数:
            写入的验证码(开发期固定码)。

        使用示例:
            ``self.issue_code()``

        备注信息:
            先删 ``sms:send:{phone}`` 占位键,否则第二次发码会被 60 秒间隔挡下。
        """
        cache.delete(f"sms:send:{self.phone}")
        sms_codes.store(self.phone, settings.SMS_DEV_CODE)
        return settings.SMS_DEV_CODE

    def login(self, client_type=CLIENT_APP):
        """走一次完整的校验登录。

        参数说明:
            client_type: ``app`` / ``web``;``None`` 表示不带 ``X-Client`` 头。

        返回参数:
            DRF 测试客户端的响应对象。

        使用示例:
            ``self.login(CLIENT_WEB)``

        备注信息:
            走真实短信登录链路;``client_type`` 只决定请求头,``None`` 时按 app 兜底。
        """
        headers = {"HTTP_X_CLIENT": client_type} if client_type else {}
        return self.client.post(
            "/api/v1/auth/sms/verify",
            {"phone": self.phone, "code": self.issue_code()}, format="json", **headers)

    def get_devices(self, access, client_type=CLIENT_APP):
        """请求登录设备列表。

        参数说明:
            access: access token 原文。
            client_type: 请求头 ``X-Client`` 的取值;``None`` 表示不带该头。

        返回参数:
            DRF 测试客户端的响应对象。

        使用示例:
            ``self.get_devices(access_web, CLIENT_WEB)``

        备注信息:
            响应里的 ``current`` 由请求头判定,与令牌里的 ``ct`` 无关,故这里单独传头。
        """
        headers = {"HTTP_X_CLIENT": client_type} if client_type else {}
        return self.client.get("/api/v1/devices",
                               HTTP_AUTHORIZATION=f"Bearer {access}", **headers)

    def delete_device(self, access, client_type):
        """下线指定端。

        参数说明:
            access: access token 原文。
            client_type: 路径里的端类型。

        返回参数:
            DRF 测试客户端的响应对象。

        使用示例:
            ``self.delete_device(access_app, CLIENT_WEB)``

        备注信息:
            接口递增该端版本并经 Celery 踢该端 IM,测试里一律把入队打桩。
        """
        return self.client.delete(f"/api/v1/devices/{client_type}",
                                  HTTP_AUTHORIZATION=f"Bearer {access}")

    def get_me(self, access):
        """用给定 access 请求 ``GET /users/me``。

        参数说明:
            access: access token 原文。

        返回参数:
            DRF 测试客户端的响应对象。

        使用示例:
            ``self.get_me(access_web)``

        备注信息:
            用它验证令牌是否还可用:被踢的端应返回 401 + ``40101``。
        """
        return self.client.get("/api/v1/users/me",
                               HTTP_AUTHORIZATION=f"Bearer {access}")


class DeviceListTests(DeviceApiTestCase):
    """列表:只列登录过的端,``current`` 由请求头判定。"""

    def test_lists_both_clients_with_labels(self):
        """App + Web 各一行,标签取自模型 choices,``current`` 只有一行是 true。

        参数说明:
            无。
        """
        self.login(CLIENT_APP)
        access_web = self.login(CLIENT_WEB).data["access"]

        response = self.get_devices(access_web, CLIENT_WEB)
        self.assertEqual(response.status_code, 200)
        rows = response.data["results"]
        self.assertEqual([row["client_type"] for row in rows], [CLIENT_APP, CLIENT_WEB])
        self.assertEqual([row["client_label"] for row in rows], ["App", "网页端"])
        self.assertEqual([row["current"] for row in rows], [False, True])
        for row in rows:
            self.assertIsNotNone(row["created_at"])
            self.assertIsNotNone(row["last_active_at"])

    def test_current_follows_request_header(self):
        """同一个 token 换成 ``X-Client: app`` 时 ``current`` 落在 app 那行。

        参数说明:
            无。
        """
        access_app = self.login(CLIENT_APP).data["access"]
        self.login(CLIENT_WEB)

        rows = self.get_devices(access_app, CLIENT_APP).data["results"]
        currents = {row["client_type"]: row["current"] for row in rows}
        self.assertEqual(currents, {CLIENT_APP: True, CLIENT_WEB: False})

    def test_missing_header_counts_as_app(self):
        """不带 ``X-Client`` 时 ``current`` 按 app 判定(与签发令牌同口径)。

        参数说明:
            无。
        """
        self.login(CLIENT_APP)
        access_web = self.login(CLIENT_WEB).data["access"]

        rows = self.get_devices(access_web, None).data["results"]
        currents = {row["client_type"]: row["current"] for row in rows}
        self.assertEqual(currents, {CLIENT_APP: True, CLIENT_WEB: False})

    def test_unused_client_is_absent(self):
        """只登录过 App 时,Web 那行不存在(最多两行,且不返回空端)。

        参数说明:
            无。
        """
        access = self.login(CLIENT_APP).data["access"]
        rows = self.get_devices(access).data["results"]
        self.assertEqual([row["client_type"] for row in rows], [CLIENT_APP])

    def test_requires_authentication(self):
        """未带令牌 → 401。

        参数说明:
            无。
        """
        self.assertEqual(self.client.get("/api/v1/devices").status_code, 401)

    def test_list_is_throttled_per_user(self):
        """第五轮 M-1:设备列表按用户限流,超限 429(额度 480/hour)。

        参数说明:
            无。
        """
        access = self.login(CLIENT_APP).data["access"]
        with patch.dict(DevicesReadThrottle.THROTTLE_RATES, {"devices_read": "2/hour"}):
            statuses = [self.get_devices(access).status_code for _ in range(3)]
        self.assertEqual(statuses, [200, 200, 429])


class DeviceLogoutTests(DeviceApiTestCase):
    """单端下线:该端失效、另一端仍可用、幂等、非法端类型。"""

    def test_kick_web_keeps_app_alive(self):
        """踢 web 后 web 的 access 401/40101,app 的 access 仍 200。

        参数说明:
            无。
        """
        access_app = self.login(CLIENT_APP).data["access"]
        access_web = self.login(CLIENT_WEB).data["access"]

        with patch("im.tasks.kick_device.delay") as kick:
            response = self.delete_device(access_app, CLIENT_WEB)
        self.assertEqual(response.status_code, 204)
        kick.assert_called_once_with(self.user.id, CLIENT_WEB)   # 走队列,不直连 IM

        web_after = self.get_me(access_web)
        self.assertEqual(web_after.status_code, 401)
        self.assertEqual(web_after.data["code"], 40101)
        self.assertEqual(self.get_me(access_app).status_code, 200)

    def test_kick_task_carries_the_bumped_version(self):
        """下线后任务体带上该端**刚递增后**的版本(撤销边界,不是只断言任务被调用)。

        参数说明:
            无。

        备注信息:
            S2:连接被断之后旧 IM 令牌还能重新握手,直到下一次登录同步版本;把
            ``version`` 一起发给 imserver(它先单调写版本再断连接)才真正关掉这个窗口。
        """
        access_app = self.login(CLIENT_APP).data["access"]
        with patch("im.tasks.kick_device.delay"):
            self.assertEqual(self.delete_device(access_app, CLIENT_WEB).status_code, 204)
        version = version_of(self.user.id, CLIENT_WEB)
        self.assertEqual(version, 2)   # 该端首次下线:建行 1 → 递增到 2
        with patch("im.client.kick_user", return_value=True) as kick:
            kick_device.run(self.user.id, CLIENT_WEB)
        kick.assert_called_once_with(self.user.im_user_id, client_type=CLIENT_WEB,
                                     version=version)

    def test_kick_current_client_is_allowed(self):
        """踢当前这一端等同注销本端:自己的 access 随即 401。

        参数说明:
            无。
        """
        access_app = self.login(CLIENT_APP).data["access"]
        with patch("im.tasks.kick_device.delay"):
            self.assertEqual(self.delete_device(access_app, CLIENT_APP).status_code, 204)
        self.assertEqual(self.get_me(access_app).status_code, 401)

    def test_repeat_kick_is_idempotent(self):
        """重复踢同一端仍 204(已下线 / 从未登录过都不报错)。

        参数说明:
            无。
        """
        access_app = self.login(CLIENT_APP).data["access"]
        with patch("im.tasks.kick_device.delay") as kick:
            self.assertEqual(self.delete_device(access_app, CLIENT_WEB).status_code, 204)
            self.assertEqual(self.delete_device(access_app, CLIENT_WEB).status_code, 204)
        self.assertEqual(kick.call_count, 2)

    def test_invalid_client_type_is_rejected(self):
        """非法端类型 → 400 + 40004,且不入队踢人。

        参数说明:
            无。
        """
        access = self.login(CLIENT_APP).data["access"]
        with patch("im.tasks.kick_device.delay") as kick:
            response = self.delete_device(access, "pad")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["code"], 40004)
        kick.assert_not_called()

    def test_kick_requires_authentication(self):
        """未带令牌 → 401,不会改任何版本。

        参数说明:
            无。
        """
        with patch("im.tasks.kick_device.delay") as kick:
            response = self.client.delete("/api/v1/devices/web")
        self.assertEqual(response.status_code, 401)
        kick.assert_not_called()

    def test_logout_is_throttled_per_user(self):
        """第五轮 M-1:单端下线按用户限流(30/hour);被限流的那次不进视图、不入队。

        参数说明:
            无。
        """
        access = self.login(CLIENT_APP).data["access"]
        with patch("im.tasks.kick_device.delay") as kick:
            with patch.dict(DevicesWriteThrottle.THROTTLE_RATES, {"devices_write": "1/hour"}):
                first = self.delete_device(access, CLIENT_WEB)
                blocked = self.delete_device(access, CLIENT_WEB)
        self.assertEqual(first.status_code, 204)
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked.data["code"], 429)
        self.assertIn("Retry-After", blocked.headers)
        kick.assert_called_once_with(self.user.id, CLIENT_WEB)   # 429 那次不入队

    def test_write_quota_does_not_block_other_scopes(self):
        """写额度用尽后,同一账号的列表 / 报告 / 额度查询照常可用(scope 互不影响)。

        参数说明:
            无。
        """
        access = self.login(CLIENT_APP).data["access"]
        bearer = {"HTTP_AUTHORIZATION": f"Bearer {access}"}
        with patch("im.tasks.kick_device.delay"):
            with patch.dict(DevicesWriteThrottle.THROTTLE_RATES, {"devices_write": "1/hour"}):
                self.assertEqual(self.delete_device(access, CLIENT_WEB).status_code, 204)
                self.assertEqual(self.delete_device(access, CLIENT_WEB).status_code, 429)
                self.assertEqual(self.get_devices(access).status_code, 200)
                self.assertEqual(self.client.get("/api/v1/stats/me", **bearer).status_code, 200)
                self.assertEqual(
                    self.client.get("/api/v1/discovery/quota", **bearer).status_code, 200)


class DeviceLoggedOutTests(DeviceApiTestCase):
    """下线 = 打标记(issue #182):从列表消失、重新登录后回来、旧令牌始终无效。"""

    def row_of(self, client_type):
        """取该端的端会话行。

        参数说明:
            client_type: ``app`` / ``web``。

        返回参数:
            ``DeviceSession`` 实例。

        使用示例:
            ``self.row_of(CLIENT_WEB).version``

        备注信息:
            该端从未登录过时抛 ``DeviceSession.DoesNotExist``,用例里都在登录之后才调用。
        """
        return DeviceSession.objects.get(user=self.user, client_type=client_type)

    def listed_clients(self, access, client_type=CLIENT_APP):
        """请求列表并返回其中的端类型序列。

        参数说明:
            access: access token 原文。
            client_type: 请求头 ``X-Client`` 的取值。

        返回参数:
            ``["app", ...]`` 形式的端类型列表。

        使用示例:
            ``self.listed_clients(access_app)``

        备注信息:
            内部先断言响应 200;只比端类型序列,不关心 ``current``。
        """
        response = self.get_devices(access, client_type)
        self.assertEqual(response.status_code, 200)
        return [row["client_type"] for row in response.data["results"]]

    def test_kicked_client_disappears_from_list(self):
        """踢 web 之后列表只剩 app;web 的行还在、版本 +1、只多了下线标记。

        参数说明:
            无。
        """
        access_app = self.login(CLIENT_APP).data["access"]
        self.login(CLIENT_WEB)
        version_before = self.row_of(CLIENT_WEB).version

        with patch("im.tasks.kick_device.delay"):
            self.assertEqual(self.delete_device(access_app, CLIENT_WEB).status_code, 204)

        self.assertEqual(self.listed_clients(access_app), [CLIENT_APP])
        web_row = self.row_of(CLIENT_WEB)
        self.assertIsNotNone(web_row.logged_out_at)             # 下线 = 打标记
        self.assertEqual(web_row.version, version_before + 1)   # 真·删行的反面:版本继续涨
        self.assertIsNone(self.row_of(CLIENT_APP).logged_out_at)  # 另一端不受影响

    def test_relogin_restores_row_and_old_token_stays_dead(self):
        """重新登录后该端回到列表;下线前的旧 access 仍 401/40101(行没删、版本没回退)。

        参数说明:
            无。
        """
        access_app = self.login(CLIENT_APP).data["access"]
        access_web_old = self.login(CLIENT_WEB).data["access"]

        with patch("im.tasks.kick_device.delay"):
            self.delete_device(access_app, CLIENT_WEB)
        version_kicked = self.row_of(CLIENT_WEB).version

        access_web_new = self.login(CLIENT_WEB).data["access"]

        self.assertEqual(self.listed_clients(access_app), [CLIENT_APP, CLIENT_WEB])
        web_row = self.row_of(CLIENT_WEB)
        self.assertIsNone(web_row.logged_out_at)                        # 标记被清空
        self.assertGreater(web_row.version, version_kicked)             # 版本继续单调递增
        self.assertIsNotNone(web_row.last_active_at)

        self.assertEqual(self.get_me(access_web_new).status_code, 200)
        stale = self.get_me(access_web_old)      # 这条最关键:删行方案会让它复活
        self.assertEqual(stale.status_code, 401)
        self.assertEqual(stale.data["code"], 40101)

    def test_repeat_kick_only_refreshes_logged_out_at(self):
        """重复踢同一端仍 204,``logged_out_at`` 刷成最新时间,行数与另一端不变。

        参数说明:
            无。
        """
        access_app = self.login(CLIENT_APP).data["access"]
        self.login(CLIENT_WEB)
        with patch("im.tasks.kick_device.delay"):
            self.delete_device(access_app, CLIENT_WEB)
        stale = timezone.now() - timedelta(days=2)
        DeviceSession.objects.filter(user=self.user, client_type=CLIENT_WEB).update(
            logged_out_at=stale)

        with patch("im.tasks.kick_device.delay"):
            self.assertEqual(self.delete_device(access_app, CLIENT_WEB).status_code, 204)

        self.assertGreater(self.row_of(CLIENT_WEB).logged_out_at, stale)
        self.assertEqual(DeviceSession.objects.filter(user=self.user).count(), 2)
        self.assertEqual(self.listed_clients(access_app), [CLIENT_APP])

    def test_kick_never_logged_in_client_does_not_add_row(self):
        """踢一个从没登录过的端:不报错,也不会因此凭空多出一行。

        参数说明:
            无。
        """
        access_app = self.login(CLIENT_APP).data["access"]
        with patch("im.tasks.kick_device.delay"):
            self.assertEqual(self.delete_device(access_app, CLIENT_WEB).status_code, 204)
        self.assertEqual(self.listed_clients(access_app), [CLIENT_APP])

    def test_logout_all_marks_both_clients(self):
        """退出所有设备同样打标记:两端都从列表消失,重新登录的那一端才回来。

        参数说明:
            无。
        """
        access_app = self.login(CLIENT_APP).data["access"]
        self.login(CLIENT_WEB)

        with patch("im.tasks.kick_all_devices.delay"):
            response = self.client.post("/api/v1/auth/logout/all",
                                       HTTP_AUTHORIZATION=f"Bearer {access_app}")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(
            DeviceSession.objects.filter(user=self.user,
                                         logged_out_at__isnull=False).count(), 2)

        access_app_new = self.login(CLIENT_APP).data["access"]
        self.assertEqual(self.listed_clients(access_app_new), [CLIENT_APP])

    def test_logout_all_task_carries_both_client_versions(self):
        """全端下线的任务带上**两端各自**刚递增后的版本(各踢一次、各带自己的)。

        参数说明:
            无。

        备注信息:
            不能只发一个版本给两端:``DeviceSession.version`` 是**按端**独立递增的
            (这里 app 端 3、web 端 2),同一个值写给两端会让被写高的那一端下次登录
            签出对不上的 ``sv``,自己被 40101 挡住。
        """
        self.login(CLIENT_APP)                                # app 端到 2
        access_app = self.login(CLIENT_APP).data["access"]    # app 端到 3,取这条有效令牌
        self.login(CLIENT_WEB)                                # web 端到 2
        with patch("im.tasks.kick_all_devices.delay"):
            response = self.client.post("/api/v1/auth/logout/all",
                                       HTTP_AUTHORIZATION=f"Bearer {access_app}")
        self.assertEqual(response.status_code, 204)
        app_version = version_of(self.user.id, CLIENT_APP)
        web_version = version_of(self.user.id, CLIENT_WEB)
        self.assertEqual((app_version, web_version), (4, 3))   # 两端各 +1 后再读
        self.assertNotEqual(app_version, web_version)
        with patch("im.client.kick_user", return_value=True) as kick:
            kick_all_devices.run(self.user.id)
        self.assertEqual(kick.call_count, 2)
        # 下线原因固定 revoked(#789):客户端据此出「你已退出所有设备」而不是「已被封禁」
        kick.assert_any_call(self.user.im_user_id, client_type=CLIENT_APP,
                             version=app_version, reason="revoked")
        kick.assert_any_call(self.user.im_user_id, client_type=CLIENT_WEB,
                             version=web_version, reason="revoked")


class LastActiveTests(TestCase):
    """``last_active_at`` 只在登录与刷新成功时更新,且按端各记各的。"""

    def setUp(self):
        """准备干净缓存与一个测试账号,每个用例前重建。"""
        cache.clear()
        self.addCleanup(cache.clear)
        self.phone = "13800000002"
        self.user = User.objects.create_user(phone=self.phone)

    def _login(self, client_type):
        """落码后走一次校验登录。

        参数说明:
            client_type: ``app`` / ``web``。

        返回参数:
            DRF 测试客户端的响应对象。

        使用示例:
            ``self._login(CLIENT_APP)``

        备注信息:
            直接落固定验证码,不复用 ``issue_code``,两个夹具各自独立。
        """
        cache.delete(f"sms:send:{self.phone}")
        sms_codes.store(self.phone, settings.SMS_DEV_CODE)
        return self.client.post(
            "/api/v1/auth/sms/verify",
            {"phone": self.phone, "code": settings.SMS_DEV_CODE}, format="json",
            HTTP_X_CLIENT=client_type)

    def _row(self, client_type):
        """取该端的端会话行。

        参数说明:
            client_type: ``app`` / ``web``。

        返回参数:
            ``DeviceSession`` 实例。

        使用示例:
            ``self._row(CLIENT_APP).last_active_at``

        备注信息:
            该端从未登录过时抛 ``DeviceSession.DoesNotExist``,用例里都在登录之后才调用。
        """
        return DeviceSession.objects.get(user=self.user, client_type=client_type)

    def test_login_stamps_last_active(self):
        """登录成功后该端有 ``last_active_at``。

        参数说明:
            无。
        """
        self._login(CLIENT_APP)
        self.assertIsNotNone(self._row(CLIENT_APP).last_active_at)

    def test_refresh_advances_last_active_only_for_own_client(self):
        """刷新只推进本端时间:web 刷新不动 app 的那一行。

        参数说明:
            无。
        """
        self._login(CLIENT_APP)
        self._login(CLIENT_WEB)
        stale = timezone.now() - timedelta(days=2)
        DeviceSession.objects.filter(user=self.user).update(last_active_at=stale)

        refreshed = self.client.post("/api/v1/auth/token/refresh", {}, format="json")
        self.assertEqual(refreshed.status_code, 200)

        web_row = self._row(CLIENT_WEB)
        app_row = self._row(CLIENT_APP)
        self.assertGreater(web_row.last_active_at, stale)
        self.assertEqual(app_row.last_active_at, stale)   # 端维度不串

    def test_failed_refresh_does_not_touch(self):
        """没有可用 refresh 时不写库(否则「随便点一下」也算活跃)。

        参数说明:
            无。
        """
        self._login(CLIENT_APP)
        stale = timezone.now() - timedelta(days=2)
        DeviceSession.objects.filter(user=self.user).update(last_active_at=stale)

        response = self.client.post("/api/v1/auth/token/refresh", {}, format="json")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self._row(CLIENT_APP).last_active_at, stale)
