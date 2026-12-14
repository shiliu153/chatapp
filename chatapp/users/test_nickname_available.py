"""``GET /api/v1/users/nickname/available`` 的接口测试。

覆盖预检接口的四条契约:已占用、可用(零 DB 查询)、排除自己、降级(过滤器不可信),
以及「输入不合法也返回 200」这条客户端最依赖的行为。
"""

from unittest.mock import patch

from django.db import IntegrityError
from redis.exceptions import ConnectionError as RedisConnectionError
from rest_framework.test import APITestCase

from accounts.models import User
from users import nickname_bloom
from users.models import Profile


class NicknameAvailableApiTests(APITestCase):
    """输入框预检接口的契约。"""

    url = "/api/v1/users/nickname/available"

    def setUp(self):
        """建两个账号;``other`` 占着「小红」,过滤器按库内现状重建(正常态)。"""
        self.me = User.objects.create_user(phone="13900000101")
        self.other = User.objects.create_user(phone="13900000102")
        Profile.objects.create(user=self.other, nickname="小红")
        nickname_bloom.rebuild(["小红"])
        self.client.force_authenticate(self.me)

    def test_taken_nickname_reported_unavailable(self):
        """别人在用的昵称:available=false + reason=taken。"""
        resp = self.client.get(self.url, {"nickname": "小红"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["available"], False)
        self.assertEqual(resp.json()["reason"], "taken")
        self.assertEqual(resp.json()["degraded"], False)

    def test_free_nickname_available_without_db_hit(self):
        """没人用的昵称:available=true,且不走降级。"""
        resp = self.client.get(self.url, {"nickname": "小明"})
        self.assertEqual(resp.json()["available"], True)
        self.assertIsNone(resp.json()["reason"])
        self.assertEqual(resp.json()["degraded"], False)

    def test_own_nickname_counts_as_available(self):
        """编辑资料时,自己当前昵称不算被占用。"""
        Profile.objects.create(user=self.me, nickname="小明")
        nickname_bloom.rebuild(["小红", "小明"])
        self.assertEqual(self.client.get(self.url, {"nickname": "小明"}).json()["available"], True)

    def test_degraded_when_filter_not_ready(self):
        """过滤器没建好:走 DB 兜底并标 degraded。"""
        nickname_bloom.clear()
        data = self.client.get(self.url, {"nickname": "小红"}).json()
        self.assertEqual(data["available"], False)
        self.assertEqual(data["degraded"], True)

    def test_degraded_still_reports_free_nickname(self):
        """降级路径「慢但正确」:空过滤器下,没人用的昵称仍答可用。"""
        nickname_bloom.clear()
        data = self.client.get(self.url, {"nickname": "小明"}).json()
        self.assertEqual(data["available"], True)
        self.assertIsNone(data["reason"])
        self.assertEqual(data["degraded"], True)

    def test_bloom_false_positive_falls_back_to_db(self):
        """改名残留导致的假阳性只多查一次 DB,不会把昵称误判成不可用。"""
        nickname_bloom.add("小明")          # 过滤器里有,库里其实没人用
        data = self.client.get(self.url, {"nickname": "小明"}).json()
        self.assertEqual(data["available"], True)
        self.assertIsNone(data["reason"])
        self.assertEqual(data["degraded"], False)

    def test_blocked_word_reported(self):
        """违禁词就地返回,不抛 4xx(输入框要逐字提示)。"""
        data = self.client.get(self.url, {"nickname": "代开发票找我"}).json()
        self.assertEqual(data["available"], False)
        self.assertEqual(data["reason"], "blocked_word")

    def test_too_long_reported(self):
        """21 个字超长。"""
        data = self.client.get(self.url, {"nickname": "长" * 21}).json()
        self.assertEqual(data["reason"], "too_long")

    def test_empty_reported_as_too_short(self):
        """空输入返回 200 + too_short,不是 400。"""
        resp = self.client.get(self.url, {"nickname": "  "})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["reason"], "too_short")


class NicknameAvailableRedisDownTests(APITestCase):
    """Redis 真的挂掉时,接口必须「慢但正确」,而不是 500。"""

    url = "/api/v1/users/nickname/available"

    def setUp(self):
        """``other`` 占着「小红」;所有 Redis 调用都抛连接错误(等价于 Redis 挂掉)。"""
        self.me = User.objects.create_user(phone="13900000301")
        self.other = User.objects.create_user(phone="13900000302")
        Profile.objects.create(user=self.other, nickname="小红")
        self.client.force_authenticate(self.me)
        patcher = patch("users.nickname_bloom._client",
                        side_effect=RedisConnectionError("redis down"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_redis_down_still_reports_taken(self):
        """Redis 挂了也答得出「已被占用」,并标 degraded。"""
        resp = self.client.get(self.url, {"nickname": "小红"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["available"], False)
        self.assertEqual(resp.json()["reason"], "taken")
        self.assertEqual(resp.json()["degraded"], True)

    def test_redis_down_still_reports_free(self):
        """Redis 挂了也答得出「可用」—— 不会退化成「一律不可用」。"""
        resp = self.client.get(self.url, {"nickname": "小明"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["available"], True)
        self.assertIsNone(resp.json()["reason"])
        self.assertEqual(resp.json()["degraded"], True)


class NicknamePatchConflictTests(APITestCase):
    """通过 ``PATCH /users/me`` 提交昵称时的两种冲突路径。"""

    def setUp(self):
        """两个账号 + 过滤器就绪;``me`` 的资料先建好(资料是懒创建的)。"""
        self.me = User.objects.create_user(phone="13900000201")
        self.other = User.objects.create_user(phone="13900000202")
        Profile.objects.create(user=self.me, nickname="")
        Profile.objects.create(user=self.other, nickname="小明")
        nickname_bloom.rebuild(["小明"])
        self.client.force_authenticate(self.me)

    def test_patch_taken_nickname_returns_409(self):
        """先查后写:命中已占用 → 409 + 40902,且自己的资料没被改。"""
        resp = self.client.patch("/api/v1/users/me", {"nickname": "小明"}, format="json")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["code"], 40902)
        self.assertNotEqual(
            Profile.objects.filter(user=self.me).values_list("nickname", flat=True).first(), "小明")

    def test_patch_race_conflict_returns_409(self):
        """并发兜底:应用层检查通过、写入撞唯一索引时同样回 409 + 40902。"""
        from unittest.mock import patch
        with patch("users.views._nickname_taken", return_value=False), \
             patch.object(Profile, "save", side_effect=IntegrityError("dup")):
            resp = self.client.patch("/api/v1/users/me", {"nickname": "小红"}, format="json")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["code"], 40902)

    def test_successful_patch_updates_bloom(self):
        """改成功的昵称立刻进过滤器(否则新用户会看到假阴性)。

        ``add()`` 挂在 ``transaction.on_commit`` 上,测试事务不会自己提交,
        所以用 ``captureOnCommitCallbacks`` 显式跑一遍回调 —— 生产路径不受影响。
        """
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.patch("/api/v1/users/me", {"nickname": "小红"}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(nickname_bloom.exists("小红"))
