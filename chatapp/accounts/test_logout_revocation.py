"""普通退出撤销整条会话(S10):版本推进 + IM 撤销 + 拉黑本次 refresh。

契约:``docs/superpowers/archive/specs/2026-12-11-s10-s11-session-and-draft-design.md`` §A。
覆盖 issue #712 验收口径的六条:

    1. 单标签页退出:旧 access / 旧 refresh 都失效,IM 该端被撤(任务体带新版本);
    2. **并发刷新 + 退出**:先刷出宽限令牌,再用「已轮换掉的那条」退出 ⇒ 宽限里
       派生出来的 refresh 也 40101(核心用例,见 ``test_concurrent_refresh_*``);
    3. 另一端不受影响:退出 app,web 仍能刷新、access 仍可用;
    4. 幂等:无令牌 / 已拉黑 / 已过期都 204,且过期与伪造的令牌**不动**会话版本;
    5. 口径一致:普通退出与 ``DELETE /devices/{ct}`` 的版本增量都是 +1;
    6. Web 的 Cookie 分支同样覆盖(Cookie 即 refresh 的来源之一)。

测试一律把 ``im.tasks.kick_device.delay`` 打桩:响应路径不许有外部调用,断言只看
「是否入队、带了哪一端」;需要看任务体内的版本时再 ``patch im.client.kick_user``
直接跑 ``kick_device.run(...)``(与 ``accounts/test_devices.py`` 同款做法)。

文件信息:
    文件名称          accounts/test_logout_revocation.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-13        shiliu153          S10 普通退出撤销整条会话
"""

from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.utils import timezone

from accounts.device_session import CLIENT_APP, CLIENT_WEB, version_of
from accounts.test_devices import DeviceApiTestCase
from accounts.tokens import SessionRefreshToken
from im.tasks import kick_device


class LogoutRevokesSessionTests(DeviceApiTestCase):
    """普通退出 = 撤销该端会话,与单端下线同一条路径、同一份版本增量。"""

    def logout(self, refresh=None, client_type=None):
        """调用 ``POST /api/v1/auth/logout``。

        参数说明:
            refresh: 请求体里的 refresh;``None`` 表示不带(App 已丢弃 / 只靠 Cookie)。
            client_type: 请求头 ``X-Client``;``None`` 表示不带,走 Cookie 或纯空调用。

        返回参数:
            DRF 测试客户端的响应对象。

        使用示例:
            ``self.logout(refresh, CLIENT_APP)``

        备注信息:
            Web 的 refresh 在 Cookie 里,``refresh=None`` 时由测试客户端自动带上。
        """
        headers = {"HTTP_X_CLIENT": client_type} if client_type else {}
        body = {"refresh": refresh} if refresh else {}
        return self.client.post("/api/v1/auth/logout", body, format="json", **headers)

    def refresh_with(self, raw, client_type=CLIENT_APP):
        """用给定 refresh 调一次 ``POST /api/v1/auth/token/refresh``。

        参数说明:
            raw: refresh token 原文。
            client_type: 请求头 ``X-Client``(缺省按 app,响应体里带新 refresh)。

        返回参数:
            DRF 测试客户端的响应对象。

        使用示例:
            ``self.refresh_with(old)``

        备注信息:
            走真实轮换链路:成功时旧 refresh 进黑名单,新 refresh 同时写进宽限缓存。
        """
        return self.client.post("/api/v1/auth/token/refresh", {"refresh": raw},
                                format="json", HTTP_X_CLIENT=client_type)

    def test_logout_revokes_access_refresh_and_im(self):
        """退出后旧 access / 旧 refresh 都失效,IM 该端被撤且任务体带新版本。

        参数说明:
            无。
        """
        data = self.login(CLIENT_APP).data
        with patch("im.tasks.kick_device.delay") as kick:
            self.assertEqual(self.logout(data["refresh"]).status_code, 204)
        kick.assert_called_once_with(self.user.id, CLIENT_APP)   # 只撤这一端,走队列

        me = self.get_me(data["access"])
        self.assertEqual(me.status_code, 401)
        self.assertEqual(me.data["code"], 40101)   # 版本已推进:旧 access 立刻作废
        self.assertEqual(self.refresh_with(data["refresh"]).status_code, 401)

        version = version_of(self.user.id, CLIENT_APP)
        with patch("im.client.kick_user", return_value=True) as im_kick:
            kick_device.run(self.user.id, CLIENT_APP)
        im_kick.assert_called_once_with(self.user.im_user_id, client_type=CLIENT_APP,
                                        version=version)

    def test_concurrent_refresh_then_logout_kills_grace_token(self):
        """并发刷新后退出:宽限缓存里派生出来的 refresh 同样不能用(核心用例)。

        参数说明:
            无。

        备注信息:
            场景是多标签页:标签页 A 用旧 refresh 轮换出新 refresh(旧的那条进黑名单、
            新的进宽限缓存),标签页 B 手里还留着旧的那条,用户从 B 退出。此时 B 提交
            的 refresh 已在本机黑名单里 —— 退出仍必须认它、推进版本,否则 A 手里那条
            「不在本次黑名单里」的新 refresh 会漏在撤销之外。
            宽限缓存**不单独清理**:新 refresh 带的是旧 ``sv``,版本一推进,下一次请求
            就被 ``40101`` 拒掉。这条断言就是用来钉住版本校验的 —— 谁把它「优化」掉,
            退出就又变回半吊子。
        """
        data = self.login(CLIENT_APP).data
        old = data["refresh"]
        rotated = self.refresh_with(old)
        self.assertEqual(rotated.status_code, 200)
        new = rotated.data["refresh"]
        # 第二个标签页落在宽限期内:拿到同一条新 refresh
        self.assertEqual(self.refresh_with(old).data["refresh"], new)
        before = version_of(self.user.id, CLIENT_APP)

        with patch("im.tasks.kick_device.delay") as kick:
            self.assertEqual(self.logout(old).status_code, 204)
        kick.assert_called_once_with(self.user.id, CLIENT_APP)
        self.assertEqual(version_of(self.user.id, CLIENT_APP), before + 1)

        # 宽限里派生的那条:黑名单里没有它,但版本对不上
        derived = self.refresh_with(new)
        self.assertEqual(derived.status_code, 401)
        self.assertEqual(derived.data["code"], 40101)
        # 回头再用旧的那条:宽限缓存仍命中,版本校验同样把它挡掉
        replay = self.refresh_with(old)
        self.assertEqual(replay.status_code, 401)
        self.assertEqual(replay.data["code"], 40101)

    def test_logout_keeps_other_client_alive(self):
        """退出 app 端:该端失效,web 端仍能刷新、access 仍可用。

        参数说明:
            无。
        """
        app = self.login(CLIENT_APP).data
        web = self.login(CLIENT_WEB).data
        web_cookie = self.client.cookies[settings.REFRESH_COOKIE_NAME].value
        with patch("im.tasks.kick_device.delay") as kick:
            self.assertEqual(self.logout(app["refresh"], CLIENT_APP).status_code, 204)
        kick.assert_called_once_with(self.user.id, CLIENT_APP)   # 另一端的 IM 必须留着

        self.assertEqual(self.get_me(web["access"]).status_code, 200)
        # 退出会清 Cookie,把 web 自己的那条放回来,证明它仍然能刷新
        self.client.cookies[settings.REFRESH_COOKIE_NAME] = web_cookie
        again = self.client.post("/api/v1/auth/token/refresh", {}, format="json",
                                 HTTP_X_CLIENT=CLIENT_WEB)
        self.assertEqual(again.status_code, 200)

    def test_logout_without_token_changes_nothing(self):
        """没带令牌的退出仍 204,且不推进版本、不入队踢人(幂等)。

        参数说明:
            无。
        """
        self.login(CLIENT_APP)
        before = version_of(self.user.id, CLIENT_APP)
        with patch("im.tasks.kick_device.delay") as kick:
            response = self.logout()
        self.assertEqual(response.status_code, 204)
        kick.assert_not_called()
        self.assertEqual(version_of(self.user.id, CLIENT_APP), before)

    def test_repeated_logout_is_idempotent(self):
        """同一 refresh 重复退出:第二次仍 204(已拉黑也认,版本继续 +1 无害)。

        参数说明:
            无。
        """
        refresh = self.login(CLIENT_APP).data["refresh"]
        with patch("im.tasks.kick_device.delay"):
            self.assertEqual(self.logout(refresh).status_code, 204)
            self.assertEqual(self.logout(refresh).status_code, 204)

    def test_expired_refresh_keeps_204_and_does_not_revoke(self):
        """已过期的 refresh 退出:204,但不动会话版本(过期令牌派生不出凭证)。

        参数说明:
            无。
        """
        data = self.login(CLIENT_APP).data
        expired = SessionRefreshToken.for_user(self.user, CLIENT_APP)
        expired.set_exp(from_time=timezone.now() - timedelta(days=40))
        before = version_of(self.user.id, CLIENT_APP)
        with patch("im.tasks.kick_device.delay") as kick:
            response = self.logout(str(expired))
        self.assertEqual(response.status_code, 204)
        kick.assert_not_called()
        self.assertEqual(version_of(self.user.id, CLIENT_APP), before)
        self.assertEqual(self.get_me(data["access"]).status_code, 200)   # 会话没被误撤销

    def test_forged_refresh_keeps_204_and_does_not_revoke(self):
        """签名被改过的 refresh 退出:204,但绝不允许按里面的 user_id 撤销会话。

        参数说明:
            无。

        备注信息:
            匿名接口 + 推进版本 = 一条「伪造令牌顶掉别人会话」的路;``_refresh_claims``
            必须留 ``verify=True``,这条用例就是那道闸。
        """
        data = self.login(CLIENT_APP).data
        forged = data["refresh"][:-6] + ("aaaaaa" if not data["refresh"].endswith("aaaaaa")
                                         else "bbbbbb")
        before = version_of(self.user.id, CLIENT_APP)
        with patch("im.tasks.kick_device.delay") as kick:
            response = self.logout(forged)
        self.assertEqual(response.status_code, 204)
        kick.assert_not_called()
        self.assertEqual(version_of(self.user.id, CLIENT_APP), before)
        self.assertEqual(self.get_me(data["access"]).status_code, 200)

    def test_access_token_is_not_treated_as_refresh(self):
        """把 access 当 refresh 提交:204,但不撤销会话(类型不对,不认)。

        参数说明:
            无。
        """
        data = self.login(CLIENT_APP).data
        before = version_of(self.user.id, CLIENT_APP)
        with patch("im.tasks.kick_device.delay") as kick:
            response = self.logout(data["access"])
        self.assertEqual(response.status_code, 204)
        kick.assert_not_called()
        self.assertEqual(version_of(self.user.id, CLIENT_APP), before)
        self.assertEqual(self.get_me(data["access"]).status_code, 200)

    def test_version_increment_matches_device_logout(self):
        """普通退出与 ``DELETE /devices/{ct}`` 的会话版本增量口径一致(都 +1)。

        参数说明:
            无。
        """
        app = self.login(CLIENT_APP).data
        before = version_of(self.user.id, CLIENT_APP)
        with patch("im.tasks.kick_device.delay"):
            self.assertEqual(self.logout(app["refresh"]).status_code, 204)
        self.assertEqual(version_of(self.user.id, CLIENT_APP) - before, 1)

        web_access = self.login(CLIENT_WEB).data["access"]
        before = version_of(self.user.id, CLIENT_WEB)
        with patch("im.tasks.kick_device.delay"):
            self.assertEqual(self.delete_device(web_access, CLIENT_WEB).status_code, 204)
        self.assertEqual(version_of(self.user.id, CLIENT_WEB) - before, 1)

    def test_cookie_logout_revokes_session(self):
        """Web 分支:只带 Cookie(请求体为空)退出同样撤销整条会话。

        参数说明:
            无。

        备注信息:
            Cookie 也是 refresh 的合法来源之一(``Path=/api/v1/auth/``),``logout``
            必须从两处任一来处解析端点类型,不能只看请求体。
        """
        logged_in = self.login(CLIENT_WEB)
        self.assertNotIn("refresh", logged_in.data)   # Web 的 refresh 只进 Cookie
        access = logged_in.data["access"]
        raw = self.client.cookies[settings.REFRESH_COOKIE_NAME].value
        self.assertTrue(raw)

        with patch("im.tasks.kick_device.delay") as kick:
            response = self.logout(client_type=CLIENT_WEB)
        self.assertEqual(response.status_code, 204)
        kick.assert_called_once_with(self.user.id, CLIENT_WEB)

        self.assertEqual(self.get_me(access).status_code, 401)
        self.client.cookies[settings.REFRESH_COOKIE_NAME] = raw
        again = self.client.post("/api/v1/auth/token/refresh", {}, format="json",
                                 HTTP_X_CLIENT=CLIENT_WEB)
        self.assertEqual(again.status_code, 401)
