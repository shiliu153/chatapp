"""``FriendRequest`` 的模型级契约:唯一待处理、不能加自己、状态迁移维护 pending_key。

覆盖场景:
    - 同一对用户只能有一条待处理申请(MySQL 没有部分唯一索引,靠可空唯一列);
    - 处理掉之后唯一键被置空,同一对可以再申请;
    - 不能加自己(检查约束);
    - ``mark()`` 同时写 ``handled_at`` 并清空 ``pending_key``。
"""

from django.db import IntegrityError, transaction
from django.test import TestCase

from accounts.models import User
from discovery.models import FriendRequest, FriendRequestStatus


class FriendRequestModelTests(TestCase):
    """模型不变量。"""

    def setUp(self):
        """两个账号。"""
        self.a = User.objects.create_user(phone="13900000301")
        self.b = User.objects.create_user(phone="13900000302")

    def test_pending_key_blocks_second_pending(self):
        """同一对只能有一条待处理申请(MySQL 没有部分唯一索引,靠可空唯一列)。"""
        FriendRequest.objects.create(from_user=self.a, to_user=self.b)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                FriendRequest.objects.create(from_user=self.a, to_user=self.b)

    def test_handled_request_frees_the_slot(self):
        """处理掉之后可以再申请(唯一键被置空)。"""
        first = FriendRequest.objects.create(from_user=self.a, to_user=self.b)
        first.mark(FriendRequestStatus.REJECTED)
        second = FriendRequest.objects.create(from_user=self.a, to_user=self.b)
        self.assertEqual(second.status, FriendRequestStatus.PENDING)

    def test_cannot_request_self(self):
        """不能加自己。"""
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                FriendRequest.objects.create(from_user=self.a, to_user=self.a)

    def test_mark_sets_handled_at(self):
        """处理时间落在 mark 里。"""
        request = FriendRequest.objects.create(from_user=self.a, to_user=self.b)
        request.mark(FriendRequestStatus.ACCEPTED)
        request.refresh_from_db()
        self.assertIsNotNone(request.handled_at)
        self.assertIsNone(request.pending_key)
