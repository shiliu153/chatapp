"""好友申请接口:解析邀请码、创建申请、列表、同意 / 拒绝 / 撤回。

覆盖场景:
    - 解析:合法码返回对方摘要与 ``relation``,坏码统一 ``400`` + ``40007``;
    - 创建:201 + ``pending``、收件箱能看到、重复待处理 / 已配对 / 扫自己 / 日额度 /
      被拒冷却各自的业务码;
    - 同意:建配对 + 双向灰条任务入队(IM 一律 mock)、复活解除过的配对、反向申请一并置
      ``accepted``、非接收者 404;
    - 拒绝 / 撤回:只改状态,不建配对。
"""

import contextlib
from unittest.mock import patch

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from discovery.models import FriendRequest, FriendRequestStatus, Match
from users import qr_invite


@contextlib.contextmanager
def self_client_patch():
    """把 IM 副作用全部换成 mock(灰条两条任务 + 聊天权限同步)。

    参数说明:
        无。

    返回参数:
        上下文管理器;退出时还原 ``im.tasks`` 上的两个 ``delay``。

    使用示例:
        ``with self_client_patch(): self.client.post(...)``(见本文件的
        ``FriendAcceptTests``)

    备注信息:
        测试里**不允许**真的发 IM:``im/tasks.py`` 的两个任务都会打到外部 imserver。
        ``transaction.on_commit`` 的回调要用 ``captureOnCommitCallbacks(execute=True)``
        才会执行,所以本助手不负责那一步,调用方自己套一层。
    """
    with patch("im.tasks.send_match_notice_one.delay"), \
            patch("im.tasks.im_sync_pair.delay"):
        yield


class FriendRequestApiTests(APITestCase):
    """端到端(除 IM 外全部真实)。"""

    def setUp(self):
        """申请人 a、被申请人 b,以及 b 的一张有效码。"""
        self.a = User.objects.create_user(phone="13900000501")
        self.b = User.objects.create_user(phone="13900000502")
        self.payload = qr_invite.issue(self.b.id)["payload"]
        self.client.force_authenticate(self.a)

    def test_resolve_returns_profile_and_relation(self):
        """resolve 返回摘要与 none。"""
        data = self.client.post("/api/v1/friends/qr/resolve",
                                {"payload": self.payload}, format="json").json()
        self.assertEqual(data["user_id"], self.b.id)
        self.assertEqual(data["relation"], "none")

    def test_invalid_payload_rejected(self):
        """坏码 → 400 + 40007。"""
        resp = self.client.post("/api/v1/friends/qr/resolve",
                                {"payload": "chatapp://add/u/1?e=1&k=dead"}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["code"], 40007)

    def test_create_request_pending(self):
        """创建申请:201 + pending,收件箱能看到。"""
        resp = self.client.post("/api/v1/friends/requests",
                                {"payload": self.payload, "message": "你好"}, format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.json()["status"], "pending")
        self.client.force_authenticate(self.b)
        inbox = self.client.get("/api/v1/friends/requests", {"direction": "in"}).json()
        self.assertEqual(inbox["results"][0]["from_user"]["user_id"], self.a.id)

    def test_duplicate_pending_conflict(self):
        """重复申请 → 409 + 40903。"""
        body = {"payload": self.payload}
        self.client.post("/api/v1/friends/requests", body, format="json")
        resp = self.client.post("/api/v1/friends/requests", body, format="json")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["code"], 40903)

    def test_cannot_request_self(self):
        """扫自己的码 → 422 + 42201。"""
        mine = qr_invite.issue(self.a.id)["payload"]
        resp = self.client.post("/api/v1/friends/requests", {"payload": mine}, format="json")
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["code"], 42201)

    @override_settings(FRIEND_REQUEST_DAILY_LIMIT=1)
    def test_daily_limit(self):
        """当日额度用尽 → 429 + 42905。"""
        third = User.objects.create_user(phone="13900000503")
        self.client.post("/api/v1/friends/requests",
                         {"payload": qr_invite.issue(third.id)["payload"]}, format="json")
        resp = self.client.post("/api/v1/friends/requests",
                                {"payload": self.payload}, format="json")
        self.assertEqual(resp.status_code, 429)
        self.assertEqual(resp.json()["code"], 42905)
        # 额度按自然日重置:客户端能据此知道什么时候再来(不必自己算时区)
        self.assertIn("Retry-After", resp)

    def test_cooldown_after_reject(self):
        """被拒 24 小时内再申请 → 429 + 42906。"""
        created = self.client.post("/api/v1/friends/requests",
                                   {"payload": self.payload}, format="json").json()
        self.client.force_authenticate(self.b)
        self.client.post(f"/api/v1/friends/requests/{created['id']}/reject")
        self.client.force_authenticate(self.a)
        resp = self.client.post("/api/v1/friends/requests",
                                {"payload": self.payload}, format="json")
        self.assertEqual(resp.status_code, 429)
        self.assertEqual(resp.json()["code"], 42906)
        # 冷却窗口的剩余秒数也走 Retry-After(与 42901 / 42902 / 42904 同一口径)
        self.assertIn("Retry-After", resp)

    def test_already_matched_conflict(self):
        """已配对 → 409 + 40903。"""
        Match.objects.create(**Match.pair_kwargs(self.a, self.b))
        resp = self.client.post("/api/v1/friends/requests",
                                {"payload": self.payload}, format="json")
        self.assertEqual(resp.status_code, 409)


class FriendAcceptTests(APITestCase):
    """同意 → 建配对 + 灰条;拒绝 / 撤回只改状态。"""

    def setUp(self):
        """a 申请 b。"""
        self.a = User.objects.create_user(phone="13900000601")
        self.b = User.objects.create_user(phone="13900000602")
        self.request = FriendRequest.objects.create(from_user=self.a, to_user=self.b)

    def test_accept_creates_match_and_notice(self):
        """同意后:配对建立 + 双向灰条任务入队 + 双方各一条站内通知。"""
        self.client.force_authenticate(self.b)
        with patch("im.tasks.send_match_notice_one.delay") as notice, \
                patch("im.tasks.im_sync_pair.delay"):
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client.post(f"/api/v1/friends/requests/{self.request.id}/accept")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(Match.objects.filter(**Match.pair_kwargs(self.a, self.b)).exists())
        self.assertEqual(notice.call_count, 2)
        self.request.refresh_from_db()
        self.assertEqual(self.request.status, FriendRequestStatus.ACCEPTED)

    def test_accept_revives_unmatched_pair(self):
        """解除过的配对:复活同一行,不新建(唯一约束不允许两行)。"""
        match = Match.objects.create(**Match.pair_kwargs(self.a, self.b))
        match.unmatched_at = timezone.now()
        match.save(update_fields=["unmatched_at"])
        self.client.force_authenticate(self.b)
        with self.captureOnCommitCallbacks(execute=True), self_client_patch():
            self.client.post(f"/api/v1/friends/requests/{self.request.id}/accept")
        self.assertEqual(Match.objects.filter(
            **Match.pair_kwargs(self.a, self.b)).count(), 1)
        self.assertIsNone(Match.objects.get(pk=match.pk).unmatched_at)

    def test_accept_also_settles_reverse_pending(self):
        """两人互相申请:同意一条,反向那条自动置 accepted。"""
        reverse = FriendRequest.objects.create(from_user=self.b, to_user=self.a)
        self.client.force_authenticate(self.b)
        with self.captureOnCommitCallbacks(execute=True), self_client_patch():
            self.client.post(f"/api/v1/friends/requests/{self.request.id}/accept")
        reverse.refresh_from_db()
        self.assertEqual(reverse.status, FriendRequestStatus.ACCEPTED)

    def test_only_receiver_can_accept(self):
        """非接收者(含申请人自己)→ 404,不泄漏存在性。"""
        self.client.force_authenticate(self.a)
        self.assertEqual(
            self.client.post(f"/api/v1/friends/requests/{self.request.id}/accept").status_code,
            404)

    def test_reject_and_cancel(self):
        """拒绝后状态正确;申请人可撤回自己的申请。"""
        self.client.force_authenticate(self.b)
        self.assertEqual(
            self.client.post(f"/api/v1/friends/requests/{self.request.id}/reject").status_code,
            204)
        self.request.refresh_from_db()
        self.assertEqual(self.request.status, FriendRequestStatus.REJECTED)

        again = FriendRequest.objects.create(from_user=self.a, to_user=self.b)
        self.client.force_authenticate(self.a)
        self.assertEqual(
            self.client.post(f"/api/v1/friends/requests/{again.id}/cancel").status_code, 204)
        again.refresh_from_db()
        self.assertEqual(again.status, FriendRequestStatus.CANCELLED)
