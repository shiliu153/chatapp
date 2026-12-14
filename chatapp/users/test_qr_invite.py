"""邀请码签名与 ``GET /users/me/qr`` 的用例。

覆盖场景:
    - 签名自洽:签发后能解析回同一个 ``user_id``;
    - 过期、篡改 ``user_id``、乱码一律返回 ``None``(不抛异常、不 500);
    - 接口返回 ``payload`` / ``expires_at`` / ``ttl``,且能被自家解析器解回。
"""

from django.test import TestCase, override_settings
from rest_framework.test import APITestCase

from accounts.models import User
from users import qr_invite


class QrInviteSignTests(TestCase):
    """签名本身:自洽、过期、被篡改、乱码。"""

    def test_roundtrip(self):
        """签发后解析回同一个 user_id。"""
        payload = qr_invite.issue(42)["payload"]
        self.assertEqual(qr_invite.parse(payload), 42)

    def test_expired_rejected(self):
        """过期后解析为 None。"""
        issued = qr_invite.issue(42)
        self.assertIsNone(qr_invite.parse(issued["payload"], now=issued["expires_at"] + 1))

    def test_tampered_user_id_rejected(self):
        """改 user_id 但沿用旧签名 → 无效。"""
        payload = qr_invite.issue(42)["payload"]
        self.assertIsNone(qr_invite.parse(payload.replace("/u/42", "/u/43")))

    def test_garbage_rejected(self):
        """乱码不抛异常,只返回 None。"""
        for bad in ("", "hello", "chatapp://add/u/x?e=1&k=2", "chatapp://other/u/1?e=9&k=1"):
            self.assertIsNone(qr_invite.parse(bad))


@override_settings(QR_INVITE_TTL=600)
class MyQrApiTests(APITestCase):
    """``GET /api/v1/users/me/qr`` 的契约。"""

    def setUp(self):
        """登录一个用户。"""
        self.me = User.objects.create_user(phone="13900000401")
        self.client.force_authenticate(self.me)

    def test_returns_payload_with_ttl(self):
        """返回 payload / expires_at / ttl,并且可以被自己的解析器解回。"""
        data = self.client.get("/api/v1/users/me/qr").json()
        self.assertEqual(data["ttl"], 600)
        self.assertEqual(qr_invite.parse(data["payload"]), self.me.id)
