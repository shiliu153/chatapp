"""IM 应用的测试:客户端门面、Celery 副作用任务、管理命令与接口。

覆盖场景:
    - 客户端门面(``im/client.py``):每个业务函数只转调 ``self_client``,
      配对灰条按单方向发、系统通知用 ``system_notice`` 身份;
    - 发文本带 id(``send_text_with_id`` / ``send_text_to_user_now_with_id``):
      解析 imserver 的 ``msg_id``、缺 id 仍算成功、老签名 ``send_text -> bool`` 不变;
    - 动态评论通知:任务侧收件人、自己评自己不发送、评论已删则静默;
    - 管理命令:``im_send``(文本与灰条互斥)、``im_setup_system_account``、
      ``im_sync_nicknames``(含失败计数)、``im_sync_pairs``(回填配对);
    - IM 凭证接口:签发自建 token、重封禁 403、会话版本同步失败则 fail-closed、
      一次签发只建一次号(带昵称、失败不阻断且下次再试)、踢旧会话必须先于签发;
    - 语音上传:成功返回四元组 + ``status``、时长/格式校验、缺 ffmpeg 回 503+50302、
      抢不到转码槽改走异步(202 + pending,worker 跑完轮询变 ready)、限流;
    - 语音转码状态轮询(``GET /im/voices/{id}``):三态、只给创建者本人看、限流;
    - 语音通话 TURN 临时凭证接口:签发内容与 HMAC 计算、缺配置回 503+50303、限流、不出网;
    - 异步转码残骸兜底清理命令(``voice_transcode_cleanup``);
    - 副作用任务:``False`` 转异常以触发重试、缺用户时静默、注销删号不查库、
      解除配对时双向拉黑。
"""

import io
import base64
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import uuid
from datetime import timedelta
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from django_redis import get_redis_connection
from PIL import Image
from rest_framework.test import APITestCase
from accounts.tokens import SessionRefreshToken
from accounts import device_session

from config import idempotency, transcode_gate
from users.models import Photo, PhotoStatus, Profile, ProfileStatus
from users.services import get_profile

from bot.models import BotBinding, BotInstance, BotPersona
from discovery.models import Match
from moderation.models import Block

from feed.models import Post, PostComment

from . import media_sign, voice
from .reconcile import reconcile
from .client import (MATCH_NOTICE_TEXT,
                     black_list_add, black_list_delete, delete_account,
                     ensure_account, import_account, kick_user, pair_add,
                     send_ban_lifted, send_ban_notice, send_custom_elem,
                     send_match_notice_one, send_post_commented, send_post_replied,
                     send_report_handled, send_text, set_profile_avatar,
                     set_profile_nick, set_session_version)
from . import self_client, transcode_queue
from .models import ChatImage, ChatImageStatus, ChatVoice, ChatVoiceStatus, TranscodeStatus
from .throttles import ChatImageThrottle, TurnCredentialThrottle
from .token import mint_im_token, verify_im_token
from .tasks import (ban_lifted, ban_notice,
                    delete_account as delete_account_task,
                    im_sync_blacklist, im_sync_pair,
                    import_account as import_account_task, kick_all_devices,
                    kick_device, kick_pending, kick_pending_key,
                    post_commented as post_commented_task,
                    report_handled as report_handled_task, sync_profile,
                    reconcile_relations, sync_blacklist_now, sync_pair_now,
                    transcode_chat_voice)
from .tasks import mark_read_now, typing_now
from .tasks import send_text_to_user_now, send_text_to_user_now_with_id
from .tasks import send_match_notice_one as send_match_notice_one_task

User = get_user_model()

# 1×1 透明 PNG:最小合法图片,用于上传类用例
PNG_1PX = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
           b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
           b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82")

# 腾讯云 IM 分支已于 2026-11-08 删除(backlog D-4):客户端层只剩「转调 self_client」,
# 所以这里断言的是**委托关系**而不是 REST 报文。
class ClientFacadeTests(SimpleTestCase):
    """``im/client.py`` 门面:每个业务函数都只转调 ``self_client``。"""

    def test_send_custom_elem_delegates(self):
        """自定义消息(灰条/系统通知)直接转调自建客户端;没给 ``client_msg_id`` 时传 ``None``。"""
        with patch("im.client.self_client.send_custom_elem", return_value=True) as send:
            self.assertTrue(send_custom_elem("u1", "u2", {"type": "x"}, "hi"))
        send.assert_called_once_with("u1", "u2", {"type": "x"}, "hi", client_msg_id=None)

    def test_match_notice_sends_one_direction_per_call(self):
        """配对灰条的客户端原语只发**一个方向**:两个方向由两个独立任务各发一次。"""
        with patch("im.client.self_client.send_custom_elem", return_value=True) as send:
            self.assertTrue(send_match_notice_one("u1", "u2"))
        send.assert_called_once_with("u1", "u2", {"type": "match_notice"}, MATCH_NOTICE_TEXT,
                                     client_msg_id="match-notice-1-2-1-2")

    def test_match_notice_client_msg_id_is_stable_per_direction(self):
        """同一方向重试恒用同一个 ``client_msg_id``(幂等前提),反方向天然不同。"""
        with patch("im.client.self_client.send_custom_elem", return_value=True) as send:
            self.assertTrue(send_match_notice_one("u9", "u7"))
            self.assertTrue(send_match_notice_one("u9", "u7"))
            self.assertTrue(send_match_notice_one("u7", "u9"))
        first, retry, reverse = (call.kwargs["client_msg_id"]
                                 for call in send.call_args_list)
        self.assertEqual(first, "match-notice-7-9-9-7")
        self.assertEqual(retry, first)                       # 同方向重试:同一个 key
        self.assertEqual(reverse, "match-notice-7-9-7-9")    # 反方向:方向段互换
        self.assertNotEqual(reverse, first)

    def test_match_notice_client_msg_id_satisfies_imserver_rule(self):
        """key 必须过 imserver ``valid_client_id``:``[A-Za-z0-9_-]``、长度 1~64。"""
        with patch("im.client.self_client.send_custom_elem", return_value=True) as send:
            self.assertTrue(send_match_notice_one("u1234567", "u7654321"))
        key = send.call_args.kwargs["client_msg_id"]
        self.assertRegex(key, r"^[A-Za-z0-9_-]{1,64}$")
        self.assertLessEqual(len(key), 64)
        # {a}/{b} 恒升序(与 Match.user_a_id/user_b_id 同口径),{from}/{to} 是本方向
        self.assertEqual(key, "match-notice-1234567-7654321-1234567-7654321")

    def test_import_account_is_idempotent_ensure(self):
        """``import_account`` 收敛到幂等建号(自建没有独立「导入」概念)。"""
        with patch("im.client.self_client.ensure_account", return_value=True) as ensure:
            self.assertTrue(import_account("u9", "小明"))
        ensure.assert_called_once_with("u9", "小明")

    def test_profile_and_session_helpers_delegate(self):
        """资料/会话版本/配对/踢人这些辅助函数同样只转调。"""
        with patch("im.client.self_client.set_profile_nick", return_value=True) as nick, \
                patch("im.client.self_client.set_profile_avatar", return_value=True) as avatar, \
                patch("im.client.self_client.set_session_version", return_value=True) as sync, \
                patch("im.client.self_client.pair_add", return_value=True) as pair, \
                patch("im.client.self_client.kick_user", return_value=True) as kick:
            self.assertTrue(set_profile_nick("u9", "小明"))
            self.assertTrue(set_profile_avatar("u9", "https://x/a.png"))
            self.assertTrue(set_session_version("u9", 3, "web"))
            self.assertTrue(pair_add("u1", "u2"))
            self.assertTrue(kick_user("u9", True, "app"))
        nick.assert_called_once_with("u9", "小明")
        avatar.assert_called_once_with("u9", "https://x/a.png")
        sync.assert_called_once_with("u9", 3, "web")
        pair.assert_called_once_with("u1", "u2")
        kick.assert_called_once_with("u9", True, "app", None, None)

    def test_kick_user_serializes_version_only_when_given(self):
        """``/internal/kick`` 的 ``version`` / ``reason`` 只在给定时出现(缺省报文与旧版逐字一致)。

        参数说明:
            无。
        """
        with patch.object(self_client.requests, "post") as post:
            post.return_value.raise_for_status.return_value = None
            post.return_value.json.return_value = {"ok": True}
            self.assertTrue(self_client.kick_user("u9", client_type="web", version=5))
            self.assertTrue(self_client.kick_user("u9"))
            self.assertTrue(self_client.kick_user("u9", client_type="app", reason="revoked"))
        bodies = [json.loads(call.kwargs["data"]) for call in post.call_args_list]
        self.assertEqual(bodies[0], {"uid": 9, "block": False, "client_type": "web",
                                     "version": 5})
        # 封禁 / 注销走这条缺省报文:不带 reason,imserver 按 client_type 推导(multi_device / banned)
        self.assertEqual(bodies[1], {"uid": 9, "block": False})
        self.assertEqual(bodies[2], {"uid": 9, "block": False, "client_type": "app",
                                     "reason": "revoked"})

    def test_system_notices_use_system_identity(self):
        """封禁/举报/评论通知都以 ``system_notice`` 身份发出,文案不变。"""
        with patch("im.client.self_client.send_custom_elem", return_value=True) as send:
            self.assertTrue(send_ban_notice("u9", "light", "违规"))
            self.assertTrue(send_report_handled("u9"))
            self.assertTrue(send_post_commented("u9", "小红", "好漂亮"))
            self.assertTrue(send_post_replied("u9", "小红", "好漂亮"))
        self.assertEqual(send.call_count, 4)
        for call in send.call_args_list:
            self.assertEqual(call[0][0], "system_notice")
            self.assertEqual(call[0][1], "u9")
        self.assertEqual(send.call_args_list[1][0][2], {"type": "report_handled"})
        self.assertEqual(send.call_args_list[2][0][3], "小红 评论了你的动态:好漂亮")


class PostCommentedTaskTests(TestCase):
    """动态评论通知的任务层:收件人是作者,自己评自己不打扰,评论已删则静默。"""

    def setUp(self):
        self.author = User.objects.create_user(phone="13800138000")
        self.commenter = User.objects.create_user(phone="13900139000")
        Profile.objects.create(user=self.commenter, nickname="小红")
        self.post = Post.objects.create(author=self.author, text="动态")

    def test_task_sends_notice_to_author(self):
        comment = PostComment.objects.create(post=self.post, author=self.commenter,
                                             text="好漂亮")
        with patch("im.client.send_post_commented", return_value=True) as send:
            post_commented_task.run(comment.id)
        send.assert_called_once_with(self.author.im_user_id, "小红", "好漂亮")

    def test_self_comment_not_sent(self):
        comment = PostComment.objects.create(post=self.post, author=self.author, text="自评")
        with patch("im.client.send_post_commented") as send:
            post_commented_task.run(comment.id)
        send.assert_not_called()

    def test_missing_comment_is_silent(self):
        post_commented_task.run(999999)   # 不抛异常


class ImSendCommandTests(SimpleTestCase):
    """``im_send`` 命令:文本与灰条互斥,发送失败要抛 CommandError。"""

    def test_text_and_notice_are_mutually_exclusive(self):
        with self.assertRaises(CommandError):
            call_command("im_send", sender="u1", receiver="u2", text="hi", notice=True)
        with self.assertRaises(CommandError):
            call_command("im_send", sender="u1", receiver="u2")

    def test_sends_text(self):
        with patch("im.management.commands.im_send.send_text", return_value=True) as send:
            call_command("im_send", sender="u1", receiver="u2", text="hi")
        send.assert_called_once_with("u1", "u2", "hi")

    def test_sends_match_notice(self):
        with patch("im.management.commands.im_send.send_custom_elem", return_value=True) as send:
            call_command("im_send", sender="u1", receiver="u2", notice=True)
        args = send.call_args[0]
        self.assertEqual(args[:2], ("u1", "u2"))
        self.assertEqual(args[2], {"type": "match_notice"})

    def test_send_failure_raises(self):
        with patch("im.management.commands.im_send.send_text", return_value=False):
            with self.assertRaises(CommandError):
                call_command("im_send", sender="u1", receiver="u2", text="hi")


class ImSetupSystemAccountCommandTests(SimpleTestCase):
    """``im_setup_system_account`` 命令:建「系统通知」账号,失败要抛 CommandError。"""

    def test_command_creates_system_account(self):
        with patch("im.management.commands.im_setup_system_account.ensure_account",
                   return_value=True) as ensure:
            call_command("im_setup_system_account")
        ensure.assert_called_once_with("system_notice", "系统通知")

    def test_command_raises_when_not_ready(self):
        with patch("im.management.commands.im_setup_system_account.ensure_account",
                   return_value=False):
            with self.assertRaises(CommandError):
                call_command("im_setup_system_account")


class ImSyncNicknamesCommandTests(TestCase):
    """``im_sync_nicknames`` 命令:同步全部非空昵称,并汇总失败数。"""

    def test_syncs_all_nicknamed_profiles(self):
        user = User.objects.create_user(phone="13800138000")
        Profile.objects.update_or_create(user=user, defaults={"nickname": "小明"})
        with patch("im.management.commands.im_sync_nicknames.set_profile_nick",
                   return_value=True) as sync:
            call_command("im_sync_nicknames")
        sync.assert_any_call(user.im_user_id, "小明")

    def test_skips_users_without_nickname(self):
        user = User.objects.create_user(phone="13800138001")
        Profile.objects.update_or_create(user=user, defaults={"nickname": ""})
        with patch("im.management.commands.im_sync_nicknames.set_profile_nick",
                   return_value=True) as sync:
            call_command("im_sync_nicknames")
        sync.assert_not_called()

    def test_reports_failure_count(self):
        user = User.objects.create_user(phone="13800138002")
        Profile.objects.update_or_create(user=user, defaults={"nickname": "小红"})
        out = io.StringIO()
        with patch("im.management.commands.im_sync_nicknames.set_profile_nick",
                   return_value=False):
            call_command("im_sync_nicknames", stdout=out)
        self.assertIn("失败 1", out.getvalue())


class ImSyncPairsCommandTests(TestCase):
    """``im_sync_pairs`` 命令:只回填有效配对,先幂等建号(H4 上线必跑)。"""

    def test_backfills_active_matches(self):
        """有效配对:两侧都 ensure,再写 im_pair。"""
        a = User.objects.create_user(phone="13800138010")
        b = User.objects.create_user(phone="13800138011")
        Match.objects.create(**Match.pair_kwargs(a, b))
        with patch("im.management.commands.im_sync_pairs.ensure_account",
                   return_value=True) as ensure, \
                patch("im.management.commands.im_sync_pairs.pair_add",
                      return_value=True) as pair:
            call_command("im_sync_pairs")
        pair.assert_called_once_with(a.im_user_id, b.im_user_id)
        self.assertEqual(ensure.call_count, 2)

    def test_skips_unmatched(self):
        """已解除的配对不回填。"""
        a = User.objects.create_user(phone="13800138012")
        b = User.objects.create_user(phone="13800138013")
        match = Match.objects.create(**Match.pair_kwargs(a, b))
        Match.objects.filter(pk=match.pk).update(unmatched_at=timezone.now())
        with patch("im.management.commands.im_sync_pairs.pair_add",
                   return_value=True) as pair:
            call_command("im_sync_pairs")
        pair.assert_not_called()


@override_settings(
    IM_SELF_WS_URL="wss://im.example/ws",
    IM_SELF_HTTP_URL="https://im.example/api",
    IM_SELF_SECRET="t" * 32,
    IM_SELF_TOKEN_TTL=86400,
)
class UserSigApiTests(APITestCase):
    """``POST /im/user_sig``:签发内容、重封禁 403、一次签发只建一次号、踢旧会话先于签发。"""

    def setUp(self):
        cache.clear()   # 清 im:kick_pending 标记与限流计数,避免上一次跑测试的状态串进来
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(phone="13800138000")
        token = SessionRefreshToken.for_user(self.user).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_returns_token_for_current_user(self):
        """返回自建凭证:backend=self、带 ws_url、token 里带会话版本。"""
        with patch("im.views.ensure_account", return_value=True) as ensure, \
                patch("im.views.set_session_version", return_value=True) as sync, \
                patch("im.views.kick_user") as kick:
            resp = self.client.post("/api/v1/im/user_sig")
        ensure.assert_called_once_with(
            self.user.im_user_id,
            getattr(getattr(self.user, "profile", None), "nickname", ""))
        sync.assert_called_once_with(self.user.im_user_id, self.user.session_version,
                                    client_type="app")
        kick.assert_not_called()   # 没有待踢标记时不踢(否则会把本机会话踢掉)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["backend"], "self")
        self.assertEqual(data["im_user_id"], f"u{self.user.id}")
        self.assertEqual(data["ws_url"], "wss://im.example/ws")
        self.assertEqual(data["expire"], 86400)
        self.assertNotIn("user_sig", data, "腾讯分支已删除,不再返回 user_sig")
        self.assertEqual(verify_im_token(data["token"])["sub"], f"u{self.user.id}")

    def test_one_ensure_per_sig_with_nickname(self):
        """一次签发只建一次号(带昵称);下一次签发**照样**再建一次,不靠缓存标记跳过。
            钉住 #742 的合并结果:签发路径上原来有两次 ``ensure_account``(缓存未命中
            那次不带昵称,签发前那次带昵称),现在只剩一次、带昵称。第二次请求的
            ``call_count`` 必须再 +1 —— 30 天标记已删除,别再把它加回来。
        """
        Profile.objects.create(user=self.user, nickname="小石头")
        with patch("im.views.ensure_account", return_value=True) as ensure, \
                patch("im.views.set_session_version", return_value=True):
            first = self.client.post("/api/v1/im/user_sig")
            self.assertEqual(ensure.call_count, 1, "一次签发只允许一次建号调用")
            second = self.client.post("/api/v1/im/user_sig")
        self.assertEqual((first.status_code, second.status_code), (200, 200))
        self.assertEqual(ensure.call_count, 2, "每次签发各建一次号,失败不留状态、成功也不跳过")
        self.assertEqual(ensure.call_args_list,
                         [call(self.user.im_user_id, "小石头")] * 2)

    def test_ensure_failure_does_not_block_and_retries_next_time(self):
        """建号返回假值仍签发 token,且下一次调用会再试(不记任何状态)。"""
        Profile.objects.create(user=self.user, nickname="小石头")
        with patch("im.views.ensure_account", return_value=False) as ensure, \
                patch("im.views.set_session_version", return_value=True):
            first = self.client.post("/api/v1/im/user_sig")
            second = self.client.post("/api/v1/im/user_sig")
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.json()["token"], "建号失败不阻断签发")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(ensure.call_count, 2, "失败不留状态,下一次签发必须再试")
    def test_never_issues_zero_session_version(self):
        """``session_version=0`` 的账号签发时 ``sv`` 必须 >= 1(#744)。
            判据是「签发永远不带 ``sv=0``」,不是让 imserver 把 0 当 1 放行。造一个
            历史列是 0 且没有端会话行的账号,走完整 ``user_sig`` 链路后,落库版本、
            同步给 imserver 的值、令牌里的 ``sv`` 三处都必须是 1。
        """
        from accounts.device_session import version_of

        user = User.objects.create_user(phone="13800138001")
        User.objects.filter(pk=user.pk).update(session_version=0)
        user.refresh_from_db()
        token = SessionRefreshToken.for_user(user).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        with patch("im.views.ensure_account", return_value=True), \
                patch("im.views.set_session_version", return_value=True) as sync, \
                patch("im.views.kick_user"):
            resp = self.client.post("/api/v1/im/user_sig")
        self.assertEqual(resp.status_code, 200)
        sync.assert_called_once_with(user.im_user_id, 1, client_type="app")
        self.assertEqual(verify_im_token(resp.json()["token"])["sv"], 1)
        self.assertEqual(version_of(user.id, "app"), 1)

    def test_fails_closed_when_session_sync_fails(self):
        """版本没落库就不签发 token,否则连接会被 imserver 拒绝(H3)。"""
        with patch("im.views.ensure_account", return_value=True), \
                patch("im.views.set_session_version", return_value=False):
            resp = self.client.post("/api/v1/im/user_sig")
        self.assertEqual(resp.status_code, 503)
        self.assertNotIn("token", resp.json())

    def test_pending_kick_carries_version_and_runs_before_signing(self):
        """踢旧会话带该端**当前**版本,且发生在签发之前(#783)。

        参数说明:
            无。

        备注信息:
            两件事一起钉住:① ``version`` 必须是该端刚同步给 imserver 的那一版 —— 不带它
            的话 ``/internal/kick`` 只断连接、不碰版本,旧 IM 令牌被踢后还能重新握手;
            ② 踢必须早于 ``mint_im_token``,否则会把本机刚建立的会话一起踢掉(2026-09-12
            手测回归)。这里用同一个 ``order`` 列表记录两次调用的先后,别改成只断言次数。
        """
        version = device_session.login(self.user, "app")   # 登录把 app 版本推到 2
        # 抬版之后再签 JWT:鉴权按令牌的 sv 回查该端当前版本,先签会 401 + 40101。
        token = SessionRefreshToken.for_user(self.user).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        cache.set(kick_pending_key(self.user.id, "app"), 1, 60)
        order = []
        with patch("im.views.ensure_account", return_value=True), \
                patch("im.views.set_session_version", return_value=True), \
                patch("im.views.kick_user",
                      side_effect=lambda *a, **k: order.append("kick") or True) as kick, \
                patch("im.views.mint_im_token",
                      side_effect=lambda *a, **k: order.append("mint") or "tok") as mint:
            resp = self.client.post("/api/v1/im/user_sig")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(version, 2)   # 首登建行 1 → +1
        self.assertEqual(order, ["kick", "mint"], "踢必须在签发之前")
        kick.assert_called_once_with(self.user.im_user_id, client_type="app",
                                     version=version)
        mint.assert_called_once()
        self.assertIsNone(cache.get(kick_pending_key(self.user.id, "app")))

    def test_requires_auth(self):
        self.client.credentials()
        resp = self.client.post("/api/v1/im/user_sig")
        self.assertEqual(resp.status_code, 401)

    def test_client_type_comes_from_token_not_header(self):
        """令牌 ``ct=web`` + 请求头 ``X-Client: app`` ⇒ 落到 **web** 那端。

        参数说明:
            无。

        备注信息:
            这条钉住 S2 的漂移点:签发若读请求头,Web 漏带头(或头被伪造)就会被当成
            app 端,既按 app 版本签发又把手机端的在线会话踢掉;鉴权一律看令牌 ``ct``,
            这里必须同一口径。
        """
        token = SessionRefreshToken.for_user(self.user, client_type="web").access_token
        # 用 credentials 而不是 per-request HTTP_AUTHORIZATION:DRF 的 APIClient 会让
        # credentials 覆盖 per-request 头,setUp 里那条 app 令牌否则会赢。
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        cache.set(kick_pending_key(self.user.id, "web"), 1, 300)
        cache.set(kick_pending_key(self.user.id, "app"), 1, 300)
        with patch("im.views.ensure_account", return_value=True), \
                patch("im.views.set_session_version", return_value=True) as sync, \
                patch("im.views.kick_user") as kick:
            resp = self.client.post("/api/v1/im/user_sig", HTTP_X_CLIENT="app")
        self.assertEqual(resp.status_code, 200)
        sync.assert_called_once_with(self.user.im_user_id, self.user.session_version,
                                     client_type="web")
        # 撤销版本 = 同步给 imserver 的那一版(同一份口径,别在这里另算一个数)
        kick.assert_called_once_with(self.user.im_user_id, client_type="web",
                                     version=sync.call_args.args[1])
        self.assertEqual(verify_im_token(resp.json()["token"])["ct"], "web")
        self.assertIsNone(cache.get(kick_pending_key(self.user.id, "web")))
        self.assertIsNotNone(cache.get(kick_pending_key(self.user.id, "app")))

    def test_user_sig_throttled(self):
        """IM 凭证按用户限流,超限返回 429(M7)。"""
        from .throttles import UserSigThrottle

        cache.clear()
        with patch("im.views.ensure_account", return_value=True), \
                patch("im.views.set_session_version", return_value=True), \
                patch.object(UserSigThrottle, "rate", "2/hour", create=True):
            self.assertEqual(self.client.post("/api/v1/im/user_sig").status_code, 200)
            self.assertEqual(self.client.post("/api/v1/im/user_sig").status_code, 200)
            self.assertEqual(self.client.post("/api/v1/im/user_sig").status_code, 429)

    def test_heavy_banned_rejected(self):
        Profile.objects.create(user=self.user, status=ProfileStatus.BANNED_HEAVY)
        resp = self.client.post("/api/v1/im/user_sig")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()["code"], 403)


class ImTaskTests(TestCase):
    """IM 副作用任务:失败要抛异常(Celery 才会重试),查不到用户则静默跳过。"""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(phone="13800138000")

    def test_import_account_task_calls_client(self):
        with patch("im.client.import_account", return_value=True) as imp:
            import_account_task.run(self.user.id)
        imp.assert_called_once_with(self.user.im_user_id)

    def test_import_failure_raises_so_celery_retries(self):
        with patch("im.client.import_account", return_value=False):
            with self.assertRaises(RuntimeError):
                import_account_task.run(self.user.id)

    def test_kick_pending_noop_without_flag(self):
        with patch("im.client.kick_user") as kick:
            kick_pending.run(self.user.id)
        kick.assert_not_called()

    def test_kick_pending_kicks_and_clears_flag(self):
        """没有端会话行时版本是 ``None``:只断连接、不发明新值(与 ``kick_device`` 同口径)。

        参数说明:
            无。
        """
        cache.set(kick_pending_key(self.user.id, "app"), 1, 60)
        with patch("im.client.kick_user", return_value=True) as kick:
            kick_pending.run(self.user.id)
        kick.assert_called_once_with(self.user.im_user_id, client_type="app",
                                     version=None)
        self.assertIsNone(cache.get(kick_pending_key(self.user.id, "app")))

    def test_kick_pending_carries_version_from_db(self):
        """兜底任务的撤销版本在**任务体里查库**得到,不塞进任务参数(#783)。

        参数说明:
            无。

        备注信息:
            登录已经把该端版本 +1,这里读到的就是撤销边界;断言取库里那个数而不是写死的
            常量 —— 谁把版本改成「任务参数」或写死默认值,这条就红。
        """
        device_session.login(self.user, "app")
        version = device_session.login(self.user, "app")   # app 端到 3
        cache.set(kick_pending_key(self.user.id, "app"), 1, 60)
        with patch("im.client.kick_user", return_value=True) as kick:
            kick_pending.run(self.user.id, "app")
        self.assertEqual(version, 3)
        self.assertEqual(device_session.version_of(self.user.id, "app"), version)
        kick.assert_called_once_with(self.user.im_user_id, client_type="app",
                                     version=version)
        self.assertIsNone(cache.get(kick_pending_key(self.user.id, "app")))

    def test_kick_device_kicks_only_given_client(self):
        """登录设备「下线该端」只踢这一端,并带上该端**刚递增后**的会话版本。

        参数说明:
            无。
        """
        version = device_session.login(self.user, "web")
        with patch("im.client.kick_user", return_value=True) as kick:
            kick_device.run(self.user.id, "web")
        kick.assert_called_once_with(self.user.im_user_id, client_type="web",
                                     version=version)
        self.assertEqual(version, 2)   # 首登建行 1 → +1

    def test_kick_device_without_session_row_sends_no_version(self):
        """该端没有会话行时版本是 ``None``:退化成只断连接,不写版本(不发明新值)。

        参数说明:
            无。
        """
        with patch("im.client.kick_user", return_value=True) as kick:
            kick_device.run(self.user.id, "app")
        kick.assert_called_once_with(self.user.im_user_id, client_type="app", version=None)

    def test_kick_device_failure_raises_so_celery_retries(self):
        """IM 调用失败要抛异常交给重试,不能静默吞掉(用户会以为已经下线)。"""
        with patch("im.client.kick_user", return_value=False):
            with self.assertRaises(RuntimeError):
                kick_device.run(self.user.id, "app")

    def test_kick_all_devices_carries_each_client_version(self):
        """全端下线按端各踢一次、各带**自己**的版本(两端版本通常不相等)。

        参数说明:
            无。
        """
        device_session.login(self.user, "app")
        app_version = device_session.login(self.user, "app")   # app 端到 3
        web_version = device_session.login(self.user, "web")   # web 端到 2
        self.assertNotEqual(app_version, web_version)
        with patch("im.client.kick_user", return_value=True) as kick:
            kick_all_devices.run(self.user.id)
        self.assertEqual(kick.call_count, 2)
        # 下线原因固定 revoked(#789):用户自己退出所有设备,不是被封禁
        kick.assert_any_call(self.user.im_user_id, client_type="app", version=app_version,
                             reason="revoked")
        kick.assert_any_call(self.user.im_user_id, client_type="web", version=web_version,
                             reason="revoked")

    def test_kick_all_devices_failure_raises_so_celery_retries(self):
        """全端下线里任一端失败都要抛异常(Celery 才会重试)。"""
        with patch("im.client.kick_user", return_value=False):
            with self.assertRaises(RuntimeError):
                kick_all_devices.run(self.user.id)

    def test_kick_pending_keeps_flag_and_raises_on_failure(self):
        cache.set(kick_pending_key(self.user.id, "app"), 1, 60)
        with patch("im.client.kick_user", return_value=False):
            with self.assertRaises(RuntimeError):
                kick_pending.run(self.user.id, "app")
        self.assertIsNotNone(cache.get(kick_pending_key(self.user.id, "app")))


class ImBotSignalClientTests(SimpleTestCase):
    """bot 的 typing / 已读 / 发文本带 id:``self_client`` 的报文口径与响应解析。"""

    def test_send_typing_posts_numeric_uids(self):
        """typing 报文是数字 uid(不是 ``u7``),路径仍是同一份 HMAC 内部通道。"""
        with patch.object(self_client.requests, "post") as post:
            post.return_value.raise_for_status.return_value = None
            post.return_value.json.return_value = {"ok": True}
            self.assertTrue(self_client.send_typing("u7", "u9"))
        self.assertEqual(post.call_args.args[0], settings.IM_SELF_URL + "/internal/typing")
        self.assertEqual(json.loads(post.call_args.kwargs["data"]), {"from": 7, "to": 9})

    def test_mark_read_returns_server_read_seq(self):
        """回的是 imserver 落库后的真实 ``read_seq``(请求里的 ``seq`` 只是「读到哪」)。"""
        with patch.object(self_client.requests, "post") as post:
            post.return_value.raise_for_status.return_value = None
            post.return_value.json.return_value = {"ok": True, "read_seq": 42}
            self.assertEqual(self_client.mark_read("u9", "u7", 5), 42)
        self.assertEqual(json.loads(post.call_args.kwargs["data"]),
                         {"uid": 9, "peer": 7, "seq": 5})

    def test_mark_read_null_seq_means_no_conversation(self):
        """会话不存在时 imserver 回 ``read_seq: null``:这里必须是 ``None``,不能当 0。"""
        with patch.object(self_client.requests, "post") as post:
            post.return_value.raise_for_status.return_value = None
            post.return_value.json.return_value = {"ok": True, "read_seq": None}
            self.assertIsNone(self_client.mark_read("u9", "u7"))

    def test_mark_read_failure_returns_none(self):
        """网络失败同样返回 ``None``(对外永不抛异常),调用方按可丢信号处理。"""
        with patch.object(self_client.requests, "post", side_effect=OSError("boom")):
            self.assertIsNone(self_client.mark_read("u9", "u7"))

    def test_send_text_with_id_parses_imserver_msg_id(self):
        """``/internal/send`` 的 ``msg_id`` 是十进制字符串,这里转成 ``int`` 交给调用方。"""
        with patch.object(self_client.requests, "post") as post:
            post.return_value.raise_for_status.return_value = None
            post.return_value.json.return_value = {"ok": True, "msg_id": "9001", "seq": 7}
            self.assertEqual(self_client.send_text_with_id("u9", "u7", "我在"), (True, 9001))
        self.assertEqual(post.call_args.args[0], settings.IM_SELF_URL + "/internal/send")
        self.assertEqual(json.loads(post.call_args.kwargs["data"]),
                         {"from": 9, "to": 7, "kind": "text", "text": "我在"})

    def test_send_text_with_id_without_msg_id_is_still_success(self):
        """回了 ``ok`` 但没带 ``msg_id``:算发出去了(``(True, None)``),不能当失败重发。"""
        with patch.object(self_client.requests, "post") as post:
            post.return_value.raise_for_status.return_value = None
            post.return_value.json.return_value = {"ok": True}
            self.assertEqual(self_client.send_text_with_id("u9", "u7", "我在"), (True, None))

    def test_send_text_with_id_unparsable_msg_id_is_still_success(self):
        """``msg_id`` 不是数字同样只丢 id、不算失败(宁可空着也不猜)。"""
        with patch.object(self_client.requests, "post") as post:
            post.return_value.raise_for_status.return_value = None
            post.return_value.json.return_value = {"ok": True, "msg_id": "not-a-number"}
            self.assertEqual(self_client.send_text_with_id("u9", "u7", "我在"), (True, None))

    def test_send_text_with_id_failure_returns_false(self):
        """网络失败:``(False, None)``,对外仍不抛异常。"""
        with patch.object(self_client.requests, "post", side_effect=OSError("boom")):
            self.assertEqual(self_client.send_text_with_id("u9", "u7", "我在"), (False, None))

    def test_send_text_keeps_bool_signature(self):
        """``send_text`` 仍是 ``bool``:同一次请求,只是丢掉 id(既有调用方不许改)。"""
        with patch.object(self_client.requests, "post") as post:
            post.return_value.raise_for_status.return_value = None
            post.return_value.json.return_value = {"ok": True, "msg_id": "9001", "seq": 7}
            self.assertIs(self_client.send_text("u9", "u7", "我在"), True)
        self.assertEqual(post.call_count, 1)          # 只发一次,不为了拿 id 再发


class SelfClientCustomElemPayloadTests(SimpleTestCase):
    """``self_client.send_custom_elem`` 的请求体口径:``client_msg_id`` 非 ``None`` 才进 payload。"""

    def _post_body(self, **kwargs):
        """发一次自定义消息,返回 ``/internal/send`` 的 JSON 请求体。

        参数说明:
            **kwargs: 原样透传给 ``self_client.send_custom_elem`` 的关键字参数。

        返回参数:
            解析后的请求体字典。

        使用示例:
            ``body = self._post_body(client_msg_id="match-notice-1-2-1-2")``
            (见本类的两个用例)
        """
        with patch.object(self_client.requests, "post") as post:
            post.return_value.raise_for_status.return_value = None
            post.return_value.json.return_value = {"ok": True}
            self.assertTrue(self_client.send_custom_elem(
                "u1", "u2", {"type": "match_notice"}, MATCH_NOTICE_TEXT, **kwargs))
        self.assertEqual(post.call_args.args[0], settings.IM_SELF_URL + "/internal/send")
        return json.loads(post.call_args.kwargs["data"])

    def test_payload_without_client_msg_id_keeps_old_shape(self):
        """不传时请求体逐字不变(``im_send`` 等老调用方行为不受影响)。"""
        body = self._post_body()
        self.assertEqual(body, {
            "from": 1,
            "to": 2,
            "kind": "custom",
            "custom": {"type": "match_notice", "desc": MATCH_NOTICE_TEXT,
                       "data": {"type": "match_notice"}},
        })
        self.assertNotIn("client_msg_id", body)

    def test_payload_carries_client_msg_id_when_given(self):
        """传了就原样放进请求体:imserver 才有 ``(from_id, client_msg_id)`` 去重键。"""
        body = self._post_body(client_msg_id="match-notice-1-2-1-2")
        self.assertEqual(body["client_msg_id"], "match-notice-1-2-1-2")
        self.assertEqual(body["from"], 1)
        self.assertEqual(body["to"], 2)


class ImBotSignalHelperTests(TestCase):
    """``im/tasks.py`` 的 typing / 已读 / 发文本同步 helper:自己查库取 uid,缺人静默返回假值。"""

    def setUp(self):
        self.a = User.objects.create_user(phone="13800138101")
        self.b = User.objects.create_user(phone="13800138102")

    def test_typing_now_uses_im_user_ids(self):
        """两方都在时透传 ``u{id}`` 形式的账号,返回值直接来自 self_client。"""
        with patch("im.self_client.send_typing", return_value=True) as send:
            self.assertTrue(typing_now(self.a.id, self.b.id))
        send.assert_called_once_with(self.a.im_user_id, self.b.im_user_id)

    def test_typing_now_missing_user_is_silent(self):
        """任一方不存在:返回 False 且一次都不出网(账号可能刚注销)。"""
        with patch("im.self_client.send_typing") as send:
            self.assertFalse(typing_now(self.a.id, 99999999))
        send.assert_not_called()

    def test_mark_read_now_defaults_to_latest(self):
        """缺省 ``seq=0`` = 读到最新(bot 侧只拿到 msg_id,没有会话内序号)。"""
        with patch("im.self_client.mark_read", return_value=42) as mark:
            self.assertEqual(mark_read_now(self.a.id, self.b.id), 42)
        mark.assert_called_once_with(self.a.im_user_id, self.b.im_user_id, 0)

    def test_mark_read_now_passes_seq(self):
        """显式给的 ``seq`` 原样透传。"""
        with patch("im.self_client.mark_read", return_value=7) as mark:
            self.assertEqual(mark_read_now(self.a.id, self.b.id, 7), 7)
        mark.assert_called_once_with(self.a.im_user_id, self.b.im_user_id, 7)

    def test_mark_read_now_missing_user_is_none(self):
        """任一方不存在:返回 ``None`` 且不出网。"""
        with patch("im.self_client.mark_read") as mark:
            self.assertIsNone(mark_read_now(99999999, self.b.id))
        mark.assert_not_called()

    def test_send_text_now_with_id_passes_im_user_ids(self):
        """两方都在时透传 ``u{id}`` 账号,并把 id 原样交给调用方。"""
        with patch("im.client.send_text_with_id", return_value=(True, 4321)) as send:
            self.assertEqual(send_text_to_user_now_with_id(self.a.id, self.b.id, "我在"),
                             (True, 4321))
        send.assert_called_once_with(self.a.im_user_id, self.b.im_user_id, "我在")

    def test_send_text_now_with_id_missing_user_is_false(self):
        """任一方不存在:``(False, None)`` 且一次都不出网。"""
        with patch("im.client.send_text_with_id") as send:
            self.assertEqual(send_text_to_user_now_with_id(99999999, self.b.id, "我在"),
                             (False, None))
        send.assert_not_called()

    def test_send_text_now_with_id_empty_text_is_false(self):
        """空正文不发(与既有 helper 同口径),同样不出网。"""
        with patch("im.client.send_text_with_id") as send:
            self.assertEqual(send_text_to_user_now_with_id(self.a.id, self.b.id, "  "),
                             (False, None))
        send.assert_not_called()

    def test_send_text_to_user_now_is_a_bool_wrapper(self):
        """老 helper 保留 ``bool`` 语义:同一次发送,只把 id 丢掉。"""
        with patch("im.client.send_text_with_id", return_value=(True, 4321)) as send:
            self.assertIs(send_text_to_user_now(self.a.id, self.b.id, "我在"), True)
        send.assert_called_once_with(self.a.im_user_id, self.b.im_user_id, "我在")


class ImSideEffectTaskTests(TestCase):
    """第 2 期:配对灰条 / 封禁通知 / 黑名单 / 资料同步的任务体。"""

    def setUp(self):
        self.a = User.objects.create_user(phone="13800138000")
        self.b = User.objects.create_user(phone="13900139000")
        Profile.objects.create(user=self.b, nickname="小红")
        self.match = Match.objects.create(**Match.pair_kwargs(self.a, self.b))

    def _unmatch(self):
        """把这一对标记成已解除(软删除),模拟「配对在灰条任务执行期间被解除」。

        备注信息:
            只改 ``unmatched_at``,与 ``discovery/views.py::unmatch`` 写的是同一列;
            行保留(与生产一致),所以任务里的「配对是否仍有效」判据应当随之翻成假。
        """
        Match.objects.filter(pk=self.match.pk).update(unmatched_at=timezone.now())

    def test_send_match_notice_task_syncs_pair_then_sends_one_direction(self):
        """灰条只在聊天权限同步到 imserver 之后发:任务体内先 pair_add,再发本方向的灰条。"""
        calls = []
        with patch("im.client.pair_add",
                   side_effect=lambda *args: calls.append(("pair_add", args)) or True), \
                patch("im.client.send_match_notice_one",
                      side_effect=lambda *args: calls.append(("notice", args)) or True):
            send_match_notice_one_task.run(self.a.id, self.b.id)
        self.assertEqual(calls, [
            ("pair_add", (self.a.im_user_id, self.b.im_user_id)),
            ("notice", (self.a.im_user_id, self.b.im_user_id)),
        ])

    def test_send_match_notice_task_sends_only_its_own_direction(self):
        """一个任务只发一个方向:反方向是另一个任务,一次失败不会连带重发。"""
        with patch("im.client.pair_add", return_value=True), \
                patch("im.client.send_match_notice_one", return_value=True) as send:
            send_match_notice_one_task.run(self.b.id, self.a.id)
        send.assert_called_once_with(self.b.im_user_id, self.a.im_user_id)

    def test_send_match_notice_failure_retries_only_that_direction(self):
        """发送失败抛错让 Celery 重试,且只重试失败的那一条(另一方向不在本任务里)。"""
        with patch("im.client.pair_add", return_value=True), \
                patch("im.client.send_match_notice_one", return_value=False) as send:
            with self.assertRaises(RuntimeError):
                send_match_notice_one_task.run(self.a.id, self.b.id)
        send.assert_called_once_with(self.a.im_user_id, self.b.im_user_id)

    def test_send_match_notice_after_unmatch_is_not_retried(self):
        """40302 属可预期竞态(配对刚被解除):记 warning 后放弃,不抛错触发重试。"""
        def _unmatch_then_fail(*args):
            self._unmatch()
            return False

        with patch("im.client.pair_add", return_value=True), \
                patch("im.client.send_match_notice_one",
                      side_effect=_unmatch_then_fail) as send:
            with self.assertLogs("im.tasks", level="WARNING"):
                send_match_notice_one_task.run(self.a.id, self.b.id)   # 不抛异常 = 不重试
        send.assert_called_once_with(self.a.im_user_id, self.b.im_user_id)

    def test_send_match_notice_skips_unmatched_pair(self):
        """配对已解除就别再补:连 pair_add 都不调,否则会把刚撤销的聊天权限写回去。"""
        self._unmatch()
        with patch("im.client.pair_add") as pair, \
                patch("im.client.send_match_notice_one") as send:
            send_match_notice_one_task.run(self.a.id, self.b.id)
        pair.assert_not_called()
        send.assert_not_called()

    def test_send_match_notice_skips_blocked_pair(self):
        """任一方拉黑后 imserver 同样回 40302:不必补权限也不必发灰条。"""
        Block.objects.create(blocker=self.b, blocked=self.a)
        with patch("im.client.pair_add") as pair, \
                patch("im.client.send_match_notice_one") as send:
            send_match_notice_one_task.run(self.a.id, self.b.id)
        pair.assert_not_called()
        send.assert_not_called()

    def test_im_sync_blacklist_reads_truth_instead_of_action(self):
        """有 Block 行就加,没有就删 —— 任务不执行调用方预设的动作。"""
        with patch("im.client.black_list_add", return_value=True) as add, \
                patch("im.client.black_list_delete", return_value=True) as delete:
            Block.objects.create(blocker=self.a, blocked=self.b)
            im_sync_blacklist.run(self.a.id, self.b.id)
        add.assert_called_once_with(self.a.im_user_id, self.b.im_user_id)
        delete.assert_not_called()

        Block.objects.all().delete()
        with patch("im.client.black_list_add", return_value=True) as add, \
                patch("im.client.black_list_delete", return_value=True) as delete:
            im_sync_blacklist.run(self.a.id, self.b.id)
        delete.assert_called_once_with(self.a.im_user_id, self.b.im_user_id)
        add.assert_not_called()

    def test_im_sync_blacklist_keeps_pair_final_state(self):
        """解除配对后两个方向都该有黑名单:Block 表里没有行,真相由 Match 行推出。"""
        Match.objects.filter(pk=self.match.pk).update(unmatched_at=timezone.now())
        calls = []
        with patch("im.client.black_list_add",
                   side_effect=lambda *args: calls.append(args) or True), \
                patch("im.client.black_list_delete") as delete:
            im_sync_blacklist.run(self.a.id, self.b.id)
            im_sync_blacklist.run(self.b.id, self.a.id)
        self.assertEqual(calls, [
            (self.a.im_user_id, self.b.im_user_id),
            (self.b.im_user_id, self.a.im_user_id),
        ])
        delete.assert_not_called()

    def test_im_sync_blacklist_failure_raises_so_celery_retries(self):
        Block.objects.create(blocker=self.a, blocked=self.b)
        with patch("im.client.black_list_add", return_value=False):
            with self.assertRaises(RuntimeError):
                im_sync_blacklist.run(self.a.id, self.b.id)

    def test_im_sync_blacklist_missing_user_is_noop(self):
        with patch("im.client.black_list_add") as add, \
                patch("im.client.black_list_delete") as delete:
            im_sync_blacklist.run(self.a.id, 999999)
        add.assert_not_called()
        delete.assert_not_called()

    def test_im_sync_pair_follows_db_truth(self):
        """配对有效 → 加权限;解除配对 / 任一方向拉黑 → 移除权限。"""
        with patch("im.client.pair_add", return_value=True) as add, \
                patch("im.client.pair_remove", return_value=True) as remove:
            im_sync_pair.run(self.a.id, self.b.id)
        add.assert_called_once_with(self.a.im_user_id, self.b.im_user_id)
        remove.assert_not_called()

        Match.objects.filter(pk=self.match.pk).update(unmatched_at=timezone.now())
        with patch("im.client.pair_add") as add, \
                patch("im.client.pair_remove", return_value=True) as remove:
            im_sync_pair.run(self.a.id, self.b.id)
        remove.assert_called_once_with(self.a.im_user_id, self.b.im_user_id)
        add.assert_not_called()

        Match.objects.filter(pk=self.match.pk).update(unmatched_at=None)
        Block.objects.create(blocker=self.b, blocked=self.a)
        with patch("im.client.pair_add") as add, \
                patch("im.client.pair_remove", return_value=True) as remove:
            im_sync_pair.run(self.a.id, self.b.id)
        remove.assert_called_once_with(self.a.im_user_id, self.b.im_user_id)
        add.assert_not_called()

    def test_im_sync_pair_is_idempotent_and_order_free(self):
        """丢投递 / 乱序 / 重复投递:同一信号怎么排,最终都等于按 DB 算出来的那一个。"""
        calls = []
        with patch("im.client.pair_add",
                   side_effect=lambda *args: calls.append(("add", args)) or True), \
                patch("im.client.pair_remove",
                      side_effect=lambda *args: calls.append(("remove", args)) or True):
            # 三次同向重复投递
            for _ in range(3):
                im_sync_pair.run(self.a.id, self.b.id)
            self.assertEqual([name for name, _ in calls], ["add", "add", "add"])
            # 解除配对后,一条迟到的「配对成功」信号也只能收敛成移除
            calls.clear()
            Match.objects.filter(pk=self.match.pk).update(unmatched_at=timezone.now())
            im_sync_pair.run(self.a.id, self.b.id)
            im_sync_pair.run(self.a.id, self.b.id)
            self.assertEqual([name for name, _ in calls], ["remove", "remove"])
            self.assertEqual(calls[0][1], (self.a.im_user_id, self.b.im_user_id))

    def test_sync_pair_now_missing_user_is_none(self):
        self.assertIsNone(sync_pair_now(self.a.id, 999999))

    def test_sync_blacklist_now_failure_is_false(self):
        Block.objects.create(blocker=self.a, blocked=self.b)
        with patch("im.client.black_list_add", return_value=False):
            self.assertFalse(sync_blacklist_now(self.a.id, self.b.id))

    def test_ban_notice_light_only_sends(self):
        with patch("im.client.send_ban_notice", return_value=True) as send, \
                patch("im.client.kick_user") as kick:
            ban_notice.run(self.b.id, "light", "骚扰他人")
        send.assert_called_once_with(self.b.im_user_id, "light", "骚扰他人")
        kick.assert_not_called()

    def test_ban_notice_heavy_sends_then_kicks(self):
        calls = []
        with patch("im.client.send_ban_notice",
                   side_effect=lambda *a: calls.append("send") or True), \
                patch("im.client.kick_user",
                      side_effect=lambda *a, **k: calls.append("kick") or True):
            ban_notice.run(self.b.id, "heavy", "严重违规")
        self.assertEqual(calls, ["send", "kick"])   # 顺序不能反:先说明原因再断线

    def test_ban_notice_heavy_kick_carries_no_version(self):
        """封禁只断连接、**不撤销版本**:``client_type=None`` 那条路不带 ``version``。

        参数说明:
            无。

        备注信息:
            #783 只给登录链路的踢旧会话补撤销版本;封禁有 ``block`` 键这条独立的拒绝
            路径,带上版本反而会让「解封后重新登录」多一次版本碰撞。谁「顺手」把这里
            也改成带版本,这条用例就红。
        """
        with patch("im.client.send_ban_notice", return_value=True), \
                patch("im.client.kick_user", return_value=True) as kick:
            ban_notice.run(self.b.id, "heavy", "严重违规")
        kick.assert_called_once_with(self.b.im_user_id, block=True)
        self.assertNotIn("version", kick.call_args.kwargs)

    def test_ban_notice_failure_raises_so_celery_retries(self):
        with patch("im.client.send_ban_notice", return_value=False):
            with self.assertRaises(RuntimeError):
                ban_notice.run(self.b.id, "light", "骚扰他人")

    def test_ban_lifted_task(self):
        with patch("im.client.send_ban_lifted", return_value=True) as send:
            ban_lifted.run(self.b.id)
        send.assert_called_once_with(self.b.im_user_id)

    def test_sync_profile_nick(self):
        with patch("im.client.set_profile_nick", return_value=True) as sync:
            sync_profile.run(self.b.id, "nick")
        sync.assert_called_once_with(self.b.im_user_id, "小红")

    @override_settings(MEDIA_BASE_URL="http://cdn.test")
    def test_sync_profile_avatar_uses_absolute_url(self):
        Photo.objects.create(user=self.b, file="photos/a.png", status=PhotoStatus.APPROVED)
        with patch("im.client.set_profile_avatar", return_value=True) as sync:
            sync_profile.run(self.b.id, "avatar")
        sync.assert_called_once_with(self.b.im_user_id, "http://cdn.test/media/photos/a.png")

    @override_settings(MEDIA_BASE_URL="http://cdn.test")
    def test_sync_profile_avatar_picks_min_order_approved_photo(self):
        Photo.objects.create(user=self.b, file="photos/second.png", order=2,
                             status=PhotoStatus.APPROVED)
        Photo.objects.create(user=self.b, file="photos/first.png", order=1,
                             status=PhotoStatus.APPROVED)
        Photo.objects.create(user=self.b, file="photos/pending.png", order=0,
                             status=PhotoStatus.PENDING)
        with patch("im.client.set_profile_avatar", return_value=True) as sync:
            sync_profile.run(self.b.id, "avatar")
        sync.assert_called_once_with(self.b.im_user_id, "http://cdn.test/media/photos/first.png")

    def test_sync_profile_avatar_without_approved_photo_clears_to_default(self):
        with patch("im.client.set_profile_avatar", return_value=True) as sync:
            sync_profile.run(self.b.id, "avatar")
        sync.assert_called_once_with(self.b.im_user_id, "")

    def test_report_handled_task(self):
        with patch("im.client.send_report_handled", return_value=True) as send:
            report_handled_task.run(self.a.id)
        send.assert_called_once_with(self.a.im_user_id)

    def test_report_handled_failure_raises_so_celery_retries(self):
        with patch("im.client.send_report_handled", return_value=False):
            with self.assertRaises(RuntimeError):
                report_handled_task.run(self.a.id)

    def test_report_handled_missing_user_is_noop(self):
        report_handled_task.run(999999)   # 不抛异常、不调用

    def test_missing_user_is_noop(self):
        send_match_notice_one_task.run(self.a.id, 999999)   # 不抛异常
        sync_profile.run(999999, "nick")


class ImDeleteAccountTaskTests(TestCase):
    """注销删号:先踢后删;踢失败不阻塞删号;删号失败抛异常让 Celery 重试。

    回归重点:任务**不查库** —— 调用时用户行已经删掉了,参数是 im_user_id。
    """

    def test_kicks_then_deletes(self):
        calls = []
        with patch("im.client.kick_user",
                   side_effect=lambda *a: calls.append("kick") or True), \
                patch("im.client.delete_account",
                      side_effect=lambda *a: calls.append("delete") or True):
            delete_account_task.run("u9")
        self.assertEqual(calls, ["kick", "delete"])   # 顺序不能反:先断在线会话再删号

    def test_kick_carries_no_version(self):
        """注销只断连接、**不撤销版本**(#783 不碰这条路)。

        参数说明:
            无。

        备注信息:
            参数只有 ``im_user_id``:用户行已删除,查不到该端版本,而且注销的拒绝路径
            本来就是「账号不存在」。带上版本会让本任务被迫查库(纪律里唯一的例外),
            所以这里用断言钉住「不带 version、也不带 client_type」。
        """
        with patch("im.client.kick_user", return_value=True) as kick, \
                patch("im.client.delete_account", return_value=True):
            delete_account_task.run("u9")
        self.assertEqual(kick.call_args.args, ("u9",))
        self.assertEqual(kick.call_args.kwargs, {})

    def test_kick_failure_does_not_block_delete(self):
        with patch("im.client.kick_user", return_value=False), \
                patch("im.client.delete_account", return_value=True) as delete:
            delete_account_task.run("u9")   # 不抛异常
        delete.assert_called_once_with("u9")

    def test_delete_failure_raises_so_celery_retries(self):
        with patch("im.client.kick_user", return_value=True), \
                patch("im.client.delete_account", return_value=False):
            with self.assertRaises(RuntimeError):
                delete_account_task.run("u9")

    def test_does_not_touch_database(self):
        with patch("im.client.kick_user", return_value=True), \
                patch("im.client.delete_account", return_value=True), \
                patch("im.tasks._user") as user_lookup:
            delete_account_task.run("u9")
        user_lookup.assert_not_called()


class ImTokenTests(SimpleTestCase):
    """自建 IM token 的签发与校验。"""

    @override_settings(IM_SELF_SECRET="t" * 32)
    def test_mint_and_verify(self):
        token = mint_im_token(9, 3600, session_version=7)
        claims = verify_im_token(token)
        self.assertIsNotNone(claims)
        self.assertEqual(claims["uid"], 9)
        self.assertEqual(claims["sub"], "u9")
        self.assertEqual(claims["sv"], 7)
        self.assertEqual(claims["ct"], "app")   # 缺省端类型;多端在线按 (uid, ct) 查会话

    @override_settings(IM_SELF_SECRET="t" * 32)
    def test_mint_carries_client_type(self):
        claims = verify_im_token(mint_im_token(9, 3600, 4, "web"))
        self.assertEqual(claims["ct"], "web")
        self.assertEqual(claims["sv"], 4)

    @override_settings(IM_SELF_SECRET="t" * 32)
    def test_reject_tampered(self):
        token = mint_im_token(9, 3600)
        # 改 payload 段,而不是签名段的最后一个字符:32 字节签名 base64url 后是 43 字符,
        # 末字符只有 2 位有效 + 4 位填充,改它的低位可能解出完全相同的字节,
        # 验签会「通过」——这是本用例此前偶发变红的原因。
        header, payload, signature = token.split(".")
        tampered = ".".join([header, payload[:-1] + ("A" if payload[-1] != "A" else "B"),
                             signature])
        self.assertIsNone(verify_im_token(tampered))


class SelfNoticeTests(SimpleTestCase):
    """自建后端下的封禁/解封通知。"""

    @patch("im.client.self_client.send_custom_elem", return_value=True)
    @patch("im.client.self_client.kick_user", return_value=True)
    def test_heavy_ban_blocks_and_notifies(self, kick, send):
        with patch("im.tasks._user") as user:
            user.return_value.im_user_id = "u9"
            ban_notice.run(9, "heavy", "违规")
        send.assert_called_once()
        # 第三个 None 是 client_type(封禁 = 踢全部端),第四个 None 是 version(封禁不带
        # 撤销边界:它有独立的拒绝路径,不需要版本);第五个 None 是 reason —— 封禁必须
        # 走 imserver 的缺省推导(banned),不许传 revoked 之类的覆盖值(#789 纪律 1)。
        kick.assert_called_once_with("u9", True, None, None, None)

    @patch("im.client.self_client.send_ban_lifted", return_value=True)
    def test_ban_lifted_unblocks(self, lifted):
        with patch("im.tasks._user") as user:
            user.return_value.im_user_id = "u9"
            ban_lifted.run(9)
        lifted.assert_called_once_with("u9")

class ChatImageModelTests(TestCase):
    """聊天图片元数据:默认状态、可读表示、随用户级联删除。"""

    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        override = self.settings(MEDIA_ROOT=self.media_dir)
        override.enable()
        self.addCleanup(override.disable)
        self.user = User.objects.create_user(phone="13900139001")

    def test_defaults_to_visible_and_str_is_readable(self):
        image = ChatImage.objects.create(
            owner=self.user,
            file=SimpleUploadedFile("a.jpg", PNG_1PX, content_type="image/jpeg"),
            thumb=SimpleUploadedFile("a_thumb.jpg", PNG_1PX, content_type="image/jpeg"),
            width=10, height=20, bytes=len(PNG_1PX))
        self.assertEqual(image.status, ChatImageStatus.VISIBLE)
        self.assertIn("chat_image#", str(image))

    def test_cascade_deletes_rows_with_user(self):
        ChatImage.objects.create(
            owner=self.user,
            file=SimpleUploadedFile("a.jpg", PNG_1PX, content_type="image/jpeg"),
            thumb=SimpleUploadedFile("a_thumb.jpg", PNG_1PX, content_type="image/jpeg"),
            width=10, height=20, bytes=len(PNG_1PX))
        self.user.delete()
        self.assertEqual(ChatImage.objects.count(), 0)

    def test_signed_urls_are_absolute_and_signed(self):
        with override_settings(IM_MEDIA_SIGN_SECRET="s", MEDIA_BASE_URL="http://cdn.test"):
            image = ChatImage.objects.create(
                owner=self.user,
                file=SimpleUploadedFile("a.jpg", PNG_1PX, content_type="image/jpeg"),
                thumb=SimpleUploadedFile("a_thumb.jpg", PNG_1PX, content_type="image/jpeg"),
                width=10, height=20, bytes=len(PNG_1PX))
            self.assertTrue(image.signed_file_url.startswith("http://cdn.test/media/chat/"))
            self.assertIn("?e=", image.signed_file_url)
            self.assertIn("&s=", image.signed_thumb_url)

    def test_expired_status_and_timestamp_exist(self):
        image = ChatImage.objects.create(
            owner=self.user,
            file=SimpleUploadedFile("b.jpg", PNG_1PX, content_type="image/jpeg"),
            thumb=SimpleUploadedFile("b_thumb.jpg", PNG_1PX, content_type="image/jpeg"),
            width=1, height=1, bytes=len(PNG_1PX),
            status=ChatImageStatus.EXPIRED)
        self.assertIsNone(image.expired_at)

def _jpeg_with_orientation(size=(40, 20), orientation=6):
    """生成一张带 EXIF 方向标签的 JPEG(6 = 顺时针 90°,显示时宽高互换)。

    参数说明:
        size: 原始像素尺寸(宽, 高)。
        orientation: EXIF Orientation 值。

    返回参数:
        JPEG 字节内容。

    使用示例:
        ``content = _jpeg_with_orientation()``(见 ``im/tests.py`` 的
        ``ChatImageUploadTests.test_exif_orientation_swaps_dimensions_and_reencodes``)

    备注信息:
        方向标签写在 EXIF 的 ``0x0112`` 上;``orientation=6`` 时图片逻辑宽高与
        ``size`` 相反,用来验证上传接口会先 ``exif_transpose`` 再量尺寸。
    """
    buffer = io.BytesIO()
    image = Image.new("RGB", size, (200, 30, 30))
    exif = image.getexif()
    exif[0x0112] = orientation
    image.save(buffer, "JPEG", exif=exif)
    return buffer.getvalue()


class ChatImageUploadTests(APITestCase):
    """聊天图片上传:成功返回四元组、大小/格式/尺寸校验、限流、重封禁拦截。"""

    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.private_dir = tempfile.mkdtemp()   # S5:暂存区私有根,必须与 MEDIA_ROOT 分开
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.private_dir, ignore_errors=True)
        override = self.settings(MEDIA_ROOT=self.media_dir,
                                 MEDIA_PRIVATE_ROOT=self.private_dir,
                                 MEDIA_BASE_URL="http://cdn.test",
                                 IM_MEDIA_SIGN_SECRET="s", IM_MEDIA_SIGN_TTL=86400)
        override.enable()
        self.addCleanup(override.disable)
        cache.clear()   # 限流计数按用户缓存在 Redis,用例间必须清
        self.user = User.objects.create_user(phone="13900139002")
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {SessionRefreshToken.for_user(self.user).access_token}")
        self.url = "/api/v1/im/images"

    def upload(self, name="a.png", content=PNG_1PX, content_type="image/png"):
        """上传一张图片。

        参数说明:
            name: 文件名。
            content: 文件字节内容。
            content_type: MIME 类型。

        返回参数:
            DRF 测试客户端的响应对象。

        使用示例:
            ``response = self.upload()``(见 ``im/tests.py`` 的
            ``ChatImageUploadTests.test_upload_returns_urls_and_dimensions``)

        备注信息:
            以 multipart 打到 ``/api/v1/im/images``,身份取 ``setUp`` 里装的令牌;
            限流计数留在 Redis,依赖 ``setUp`` 的 ``cache.clear()``。
        """
        return self.client.post(
            self.url, {"file": SimpleUploadedFile(name, content, content_type=content_type)},
            format="multipart")

    def test_upload_returns_urls_and_dimensions(self):
        response = self.upload()
        self.assertEqual(response.status_code, 201, response.data)
        data = response.data
        self.assertTrue(data["url"].startswith("http://cdn.test/media/chat/"))
        self.assertIn("?e=", data["url"])
        self.assertIn("&s=", data["url"])
        self.assertTrue(urlsplit(data["thumb_url"]).path.endswith("_thumb.jpg"))
        self.assertIn("&s=", data["thumb_url"])
        self.assertEqual((data["width"], data["height"]), (1, 1))
        self.assertGreater(data["size"], 0)   # 重编码后的字节数,不再等于原始 PNG
        image = ChatImage.objects.get()
        self.assertEqual(image.owner_id, self.user.id)
        self.assertRegex(image.file.name, r"^chat/\d{4}/\d{2}/\d+-[0-9a-f]{32}\.png$")
        self.assertTrue(image.file.storage.exists(image.file.name))
        self.assertTrue(image.thumb.storage.exists(image.thumb.name))

    def test_uploaded_url_verifies_with_auth_helper(self):
        data = self.upload().data
        parts = urlsplit(data["url"])
        query = parse_qs(parts.query)
        self.assertTrue(media_sign.verify(parts.path, query["e"][0], query["s"][0]))

    def test_rejects_non_image(self):
        response = self.upload(name="a.txt", content=b"not an image", content_type="text/plain")
        self.assertEqual(response.status_code, 400)

    def test_rejects_oversized_file(self):
        with override_settings(CHAT_IMAGE_MAX_BYTES=10):
            response = self.upload()
        self.assertEqual(response.status_code, 400)
        self.assertIn("5MB", str(response.data))

    def test_rejects_too_large_side(self):
        with override_settings(CHAT_IMAGE_MAX_SIDE=0):
            response = self.upload()
        self.assertEqual(response.status_code, 400)

    def test_rejects_format_outside_whitelist(self):
        """GIF 不在 jpg/png/webp 白名单内(L5)。"""
        buffer = io.BytesIO()
        Image.new("RGB", (1, 1), "red").save(buffer, "GIF")
        response = self.upload(name="a.gif", content=buffer.getvalue(),
                               content_type="image/gif")
        self.assertEqual(response.status_code, 400)

    def test_rejects_decompression_bomb(self):
        """像素总数超限时在解码前拒绝(M3)。"""
        buffer = io.BytesIO()
        Image.new("RGB", (20, 20), "red").save(buffer, "PNG")
        with patch("config.images.MAX_IMAGE_PIXELS", 100):
            response = self.upload(content=buffer.getvalue())
        self.assertEqual(response.status_code, 400)

    def test_upload_strips_exif(self):
        """落盘的是重编码图,原始 EXIF 不再存在(M4)。"""
        exif = Image.Exif()
        exif[0x010F] = "TestCamera"
        buffer = io.BytesIO()
        Image.new("RGB", (2, 2), "red").save(buffer, "JPEG", exif=exif)
        response = self.upload(name="a.jpg", content=buffer.getvalue(),
                               content_type="image/jpeg")
        self.assertEqual(response.status_code, 201, response.data)
        image = ChatImage.objects.get()
        with Image.open(image.file.path) as stored:
            self.assertNotIn(0x010F, stored.getexif())

    def test_throttled_after_rate(self):
        # DRF 的 THROTTLE_RATES 是类属性,在 import 时就绑定了;测试只能替换这个属性
        with patch.object(ChatImageThrottle, "THROTTLE_RATES", {"chat_image": "2/hour"}):
            self.assertEqual(self.upload().status_code, 201)
            self.assertEqual(self.upload().status_code, 201)
            self.assertEqual(self.upload().status_code, 429)

    def test_heavy_banned_user_is_forbidden(self):
        profile = get_profile(self.user)          # 资料行是懒创建的,不能直接 user.profile
        profile.status = ProfileStatus.BANNED_HEAVY
        profile.save(update_fields=["status"])
        self.assertEqual(self.upload().status_code, 403)

    def test_exif_orientation_swaps_dimensions_and_reencodes(self):
        content = _jpeg_with_orientation()
        response = self.upload(name="rotated.jpg", content=content, content_type="image/jpeg")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual((response.data["width"], response.data["height"]), (20, 40))
        self.assertTrue(urlsplit(response.data["url"]).path.endswith(".jpg"))

    def test_quota_exceeded_rejects_upload(self):
        """配额不足时 413/41301,不建行,且**磁盘上不留任何文件**(M-1)。"""
        with self.settings(USER_STORAGE_QUOTA_BYTES=1):
            response = self.upload()
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.data["code"], 41301)
        self.assertEqual(ChatImage.objects.count(), 0)
        # 配额校验必须先于落盘:超限后 media/chat 下不能出现孤儿原图/缩略图
        self.assertEqual([p for p in Path(self.media_dir).rglob("*") if p.is_file()], [])


class MediaSignTests(SimpleTestCase):
    """媒体签名:共享向量、过期、篡改、路径白名单(聊天媒体 + 资料语音)、空密钥口径。"""

    def test_shared_vector_matches_imserver(self):
        self.assertEqual(
            media_sign.signature("/media/chat/2026/10/12-abc.jpg", 1761782400,
                                 secret="test-media-secret"),
            "2b46b854b31a88877e318e3d12cb743fe76fccb2977e2d7ced879d7b3547d419")

    def test_expiry_is_bucket_aligned(self):
        # 1761779999 落在 1761778800 这个整点桶里,加 24h
        with override_settings(IM_MEDIA_SIGN_TTL=86400):
            self.assertEqual(media_sign.expires_at(1761779999), 1761865200)

    def test_sign_url_replaces_existing_query(self):
        with override_settings(IM_MEDIA_SIGN_SECRET="s", IM_MEDIA_SIGN_TTL=86400):
            signed = media_sign.sign_url("http://cdn.test/media/chat/a.jpg?e=1&s=old",
                                         now=1761782400)
        self.assertTrue(signed.startswith("http://cdn.test/media/chat/a.jpg?e="))
        self.assertNotIn("s=old", signed)

    def test_verify_accepts_valid_and_rejects_tampered(self):
        with override_settings(IM_MEDIA_SIGN_SECRET="s", IM_MEDIA_SIGN_TTL=86400):
            signed = media_sign.sign_url("/media/chat/a.jpg", now=1761782400)
            query = parse_qs(urlsplit(signed).query)
            self.assertTrue(media_sign.verify("/media/chat/a.jpg", query["e"][0],
                                              query["s"][0], now=1761782400))
            self.assertFalse(media_sign.verify("/media/chat/b.jpg", query["e"][0],
                                               query["s"][0], now=1761782400))
            self.assertFalse(media_sign.verify("/media/chat/a.jpg", query["e"][0],
                                               "0" * 64, now=1761782400))

    def test_verify_rejects_expired_and_foreign_path(self):
        with override_settings(IM_MEDIA_SIGN_SECRET="s", IM_MEDIA_SIGN_TTL=60):
            signed = media_sign.sign_url("/media/chat/a.jpg", now=1761782400)
            query = parse_qs(urlsplit(signed).query)
            self.assertFalse(media_sign.verify("/media/chat/a.jpg", query["e"][0],
                                               query["s"][0], now=1761868800))
            self.assertFalse(media_sign.verify("/media/photos/a.jpg", query["e"][0],
                                               query["s"][0], now=1761782400))

    def test_voice_path_is_signable_and_verifies(self):
        """``/media/voices/``(资料语音)自 L-7 起也能签名,并能验签通过。"""
        with override_settings(IM_MEDIA_SIGN_SECRET="s", IM_MEDIA_SIGN_TTL=86400):
            signed = media_sign.sign_url("/media/voices/2026/11/a.m4a", now=1761782400)
            query = parse_qs(urlsplit(signed).query)
            self.assertTrue(signed.startswith("/media/voices/2026/11/a.m4a?e="))
            self.assertTrue(media_sign.verify("/media/voices/2026/11/a.m4a", query["e"][0],
                                              query["s"][0], now=1761782400))

    def test_signable_path_whitelist_matches_prefixes(self):
        """白名单只有聊天媒体与资料语音;资料图/广场图/近似前缀一律不可签(单一判定)。"""
        for path in ("/media/chat/2026/10/a.jpg", "/media/voices/2026/11/a.m4a"):
            self.assertTrue(media_sign.is_signable_path(path))
        for path in ("/media/photos/a.jpg", "/media/square/a.jpg", "/media/chatx/a.jpg", "/"):
            self.assertFalse(media_sign.is_signable_path(path))

    @override_settings(DEBUG=True)
    def test_disabled_secret_passes_everything(self):
        """仅开发模式(DEBUG=1)允许空密钥放行。"""
        with override_settings(IM_MEDIA_SIGN_SECRET=""):
            self.assertEqual(media_sign.sign_url("/media/chat/a.jpg"), "/media/chat/a.jpg")
            self.assertTrue(media_sign.verify("/media/chat/a.jpg", "0", "bad"))

    @override_settings(DEBUG=False)
    def test_missing_secret_fails_closed_in_production(self):
        """生产漏配密钥时必须拒绝,而不是放行(M6)。"""
        with override_settings(IM_MEDIA_SIGN_SECRET=""):
            self.assertFalse(media_sign.verify("/media/chat/a.jpg", "0", "bad"))


@override_settings(IM_MEDIA_SIGN_SECRET="s")
class ChatImageAuthTests(APITestCase):
    """nginx 子请求验签:有效 204、缺头/过期/篡改 403、无需 JWT。"""

    def setUp(self):
        self.url = "/api/v1/im/images/auth"
        self.media = "/media/chat/2026/10/12-abc.jpg"

    def auth(self, original):
        """带 ``X-Original-URI`` 调验签接口。

        参数说明:
            original: nginx 传入的原始 URI。

        返回参数:
            DRF 响应对象。

        使用示例:
            ``self.auth(self.signed())``(见 ``im/tests.py`` 的
            ``ChatImageAuthTests.test_valid_signature_passes_without_jwt``)

        备注信息:
            模拟 nginx ``auth_request`` 子请求,因此不带 ``Authorization`` 头;
            通过时返回 204,缺头、过期、篡改或非聊天路径返回 403。
        """
        return self.client.get(self.url, HTTP_X_ORIGINAL_URI=original)

    def signed(self):
        """生成一个当前有效的签名 URL。

        参数说明:
            无。

        返回参数:
            带 ``?e=&s=`` 的路径。

        使用示例:
            ``self.assertEqual(self.auth(self.signed()).status_code, 204)``(见
            ``im/tests.py`` 的 ``ChatImageAuthTests.test_valid_signature_passes_without_jwt``)

        备注信息:
            在 ``override_settings`` 里用固定密钥与 ``IM_MEDIA_SIGN_TTL=86400`` 现签,
            保证用例内的 ``?e=`` 未过期;待签路径取 ``setUp`` 里的 ``self.media``。
        """
        with override_settings(IM_MEDIA_SIGN_SECRET="s", IM_MEDIA_SIGN_TTL=86400):
            return media_sign.sign_url(self.media, now=int(time.time()))

    def test_valid_signature_passes_without_jwt(self):
        self.assertEqual(self.auth(self.signed()).status_code, 204)

    def test_missing_header_is_forbidden(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data["code"], 403)

    def test_expired_signature_is_forbidden(self):
        with override_settings(IM_MEDIA_SIGN_SECRET="s", IM_MEDIA_SIGN_TTL=60):
            stale = media_sign.sign_url(self.media, now=1)
            self.assertEqual(self.auth(stale).status_code, 403)

    def test_non_chat_path_is_forbidden(self):
        with override_settings(IM_MEDIA_SIGN_SECRET="s"):
            signed = media_sign.sign_url("/media/photos/a.jpg", now=int(time.time()))
        self.assertEqual(self.auth(signed).status_code, 403)

    def test_non_chat_path_rejected_even_if_verify_passes(self):
        """L-6:路径前缀由视图显式校验,不再依赖 ``media_sign.verify`` 内部兜底。"""
        with patch("im.views.media_sign.verify", return_value=True):
            response = self.auth("/media/photos/a.jpg?e=9999999999&s=x")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data["code"], 403)

    def test_heavy_banned_user_can_still_view(self):
        user = User.objects.create_user(phone="13900139009")
        profile = get_profile(user)
        profile.status = ProfileStatus.BANNED_HEAVY
        profile.save(update_fields=["status"])
        self.assertEqual(self.auth(self.signed()).status_code, 204)


@override_settings(IM_MEDIA_SIGN_SECRET="s")
class VoiceAuthTests(APITestCase):
    """资料语音验签(L-7):``/media/voices/`` 有效 204,无签名/过期/篡改 403,无需 JWT。"""

    def setUp(self):
        self.url = "/api/v1/im/images/auth"
        self.media = "/media/voices/2026/11/7-a1b2c3.m4a"

    def auth(self, original):
        """带 ``X-Original-URI`` 调验签接口。

        参数说明:
            original: nginx 传入的原始 URI(带 ``?e=&s=``)。

        返回参数:
            DRF 响应对象:通过 204,拒绝 403。

        使用示例:
            ``self.assertEqual(self.auth(self.signed()).status_code, 204)``(见
            ``im/tests.py`` 的 ``VoiceAuthTests.test_signed_voice_url_passes``)

        备注信息:
            与 ``ChatImageAuthTests`` 同一接口,只是待签路径换成 ``/media/voices/``;
            该子请求不带 ``Authorization``,断言的纯粹是「签名有效」。
        """
        return self.client.get(self.url, HTTP_X_ORIGINAL_URI=original)

    def signed(self):
        """生成一个当前有效的资料语音签名 URL。

        参数说明:
            无。

        返回参数:
            带 ``?e=&s=`` 的 ``/media/voices/...`` 路径。

        使用示例:
            ``self.auth(self.signed())``(见 ``im/tests.py`` 的 ``VoiceAuthTests``)

        备注信息:
            TTL 固定 86400,保证用例内的 ``e`` 未过期;待签路径取 ``setUp`` 里的 ``self.media``。
        """
        with override_settings(IM_MEDIA_SIGN_SECRET="s", IM_MEDIA_SIGN_TTL=86400):
            return media_sign.sign_url(self.media, now=int(time.time()))

    def test_signed_voice_url_passes(self):
        """``/media/voices/`` 已进白名单:有效签名放行(给 nginx 收口铺路)。"""
        self.assertEqual(self.auth(self.signed()).status_code, 204)

    def test_unsigned_voice_url_is_forbidden(self):
        """缺签名(裸路径)403 —— nginx 收口后这就是「直链失效」的判据。"""
        response = self.auth(self.media)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data["code"], 403)

    def test_expired_voice_signature_is_forbidden(self):
        """过期签名 403。"""
        with override_settings(IM_MEDIA_SIGN_SECRET="s", IM_MEDIA_SIGN_TTL=60):
            stale = media_sign.sign_url(self.media, now=1)
            self.assertEqual(self.auth(stale).status_code, 403)

    def test_tampered_voice_signature_is_forbidden(self):
        """篡改 ``s`` 403:``e`` 合法、签名换成全 0。"""
        parts = urlsplit(self.signed())
        forged = f"{parts.path}?e={parse_qs(parts.query)['e'][0]}&s={'0' * 64}"
        self.assertEqual(self.auth(forged).status_code, 403)


class ChatImageCleanupTests(TestCase):
    """清理命令:保留期删文件并改状态、默认 dry-run、孤儿文件按 mtime、删除残留补删。"""

    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        override = self.settings(MEDIA_ROOT=self.media_dir, CHAT_IMAGE_RETENTION_DAYS=30)
        override.enable()
        self.addCleanup(override.disable)
        self.user = User.objects.create_user(phone="13900139003")

    def make_image(self, name="a.jpg", days_old=0, status=ChatImageStatus.VISIBLE):
        """造一张聊天图片并把 ``created_at`` 往前挪。

        参数说明:
            name: 原图文件名。
            days_old: 创建时间往前挪几天。
            status: 初始状态。

        返回参数:
            刷新后的 ``ChatImage`` 实例。

        使用示例:
            ``image = self.make_image(days_old=31)``(见 ``im/tests.py`` 的
            ``ChatImageCleanupTests.test_retention_removes_files_and_marks_expired``)

        备注信息:
            原图与缩略图都用 ``PNG_1PX`` 落盘(缩略图名由 ``name`` 派生),归属 ``setUp``
            里那个用户;``created_at`` 是 ``auto_now_add``,只能落库后再 ``update``,
            因此末尾 ``refresh_from_db`` 让调用方拿到挪过时间的实例。
        """
        image = ChatImage.objects.create(
            owner=self.user,
            file=SimpleUploadedFile(name, PNG_1PX, content_type="image/jpeg"),
            thumb=SimpleUploadedFile(name.replace(".jpg", "_thumb.jpg"), PNG_1PX,
                                     content_type="image/jpeg"),
            width=1, height=1, bytes=len(PNG_1PX), status=status)
        ChatImage.objects.filter(pk=image.pk).update(
            created_at=timezone.now() - timedelta(days=days_old))
        image.refresh_from_db()
        return image

    def run_cleanup(self, *args):
        """跑一次清理命令并返回标准输出。

        参数说明:
            *args: 透传给命令的参数。

        返回参数:
            命令的标准输出。

        使用示例:
            ``self.run_cleanup("--apply")``(见 ``im/tests.py`` 的
            ``ChatImageCleanupTests.test_retention_removes_files_and_marks_expired``)

        备注信息:
            不带 ``--apply`` 时命令按 dry-run 走,只打印不删;``stdout`` 被重定向到
            ``StringIO``,断言只读返回值,不打进测试日志。
        """
        out = StringIO()
        call_command("im_media_cleanup", *args, stdout=out)
        return out.getvalue()

    def test_retention_removes_files_and_marks_expired(self):
        image = self.make_image(days_old=31)
        names = (image.file.name, image.thumb.name)
        self.run_cleanup("--apply")
        image.refresh_from_db()
        self.assertEqual(image.status, ChatImageStatus.EXPIRED)
        self.assertIsNotNone(image.expired_at)
        for name in names:
            self.assertFalse(default_storage.exists(name))

    def test_dry_run_keeps_files(self):
        image = self.make_image(days_old=31)
        output = self.run_cleanup()
        image.refresh_from_db()
        self.assertEqual(image.status, ChatImageStatus.VISIBLE)
        self.assertTrue(default_storage.exists(image.file.name))
        self.assertIn("dry-run", output)

    def test_fresh_image_is_kept(self):
        image = self.make_image(days_old=1)
        self.run_cleanup("--apply")
        image.refresh_from_db()
        self.assertEqual(image.status, ChatImageStatus.VISIBLE)

    def test_orphan_file_is_deleted_after_grace(self):
        orphan_dir = Path(self.media_dir) / "chat" / "2026" / "10"
        orphan_dir.mkdir(parents=True)
        orphan = orphan_dir / "999-dead.jpg"
        orphan.write_bytes(PNG_1PX)
        old = time.time() - 48 * 3600
        os.utime(orphan, (old, old))
        self.run_cleanup("--apply")
        self.assertFalse(orphan.exists())

    def test_recent_orphan_is_kept(self):
        orphan_dir = Path(self.media_dir) / "chat" / "2026" / "10"
        orphan_dir.mkdir(parents=True)
        orphan = orphan_dir / "999-live.jpg"
        orphan.write_bytes(PNG_1PX)
        self.run_cleanup("--apply")
        self.assertTrue(orphan.exists())

    def test_deleted_row_leftover_file_is_removed(self):
        image = self.make_image(status=ChatImageStatus.DELETED)
        self.run_cleanup("--apply")
        self.assertFalse(default_storage.exists(image.file.name))

    def test_zero_retention_skips_retention_pass(self):
        image = self.make_image(days_old=365)
        self.run_cleanup("--apply", "--retention-days", "0")
        image.refresh_from_db()
        self.assertEqual(image.status, ChatImageStatus.VISIBLE)


class ChatImageStatsTests(TestCase):
    """用量报表:打印各状态条数、字节数与磁盘文件数。"""

    def test_reports_status_counts_and_disk(self):
        media_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media_dir, ignore_errors=True)
        with self.settings(MEDIA_ROOT=media_dir):
            user = User.objects.create_user(phone="13900139004")
            ChatImage.objects.create(
                owner=user,
                file=SimpleUploadedFile("s.jpg", PNG_1PX, content_type="image/jpeg"),
                thumb=SimpleUploadedFile("s_thumb.jpg", PNG_1PX, content_type="image/jpeg"),
                width=1, height=1, bytes=len(PNG_1PX))
            out = StringIO()
            call_command("im_media_stats", stdout=out)
        text = out.getvalue()
        self.assertIn("visible=1", text)
        self.assertIn("磁盘文件=2", text)


class ChatVoiceUploadTests(APITestCase):
    """语音上传:成功返回四元组、时长/大小/格式校验、ffmpeg 缺失 503、限流。"""

    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.private_dir = tempfile.mkdtemp()   # S5:暂存区私有根,必须与 MEDIA_ROOT 分开
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.private_dir, ignore_errors=True)
        override = self.settings(MEDIA_ROOT=self.media_dir,
                                 MEDIA_PRIVATE_ROOT=self.private_dir,
                                 MEDIA_BASE_URL="http://cdn.test",
                                 IM_MEDIA_SIGN_SECRET="s", IM_MEDIA_SIGN_TTL=86400)
        override.enable()
        self.addCleanup(override.disable)
        cache.clear()
        self.user = User.objects.create_user(phone="13900139009")
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {SessionRefreshToken.for_user(self.user).access_token}")
        self.url = "/api/v1/im/voices"

    def upload(self, content=b"fake-m4a", content_type="audio/mp4", duration_ms=12500):
        """上传一段语音。

        参数说明:
            content: 文件字节。
            content_type: MIME 类型。
            duration_ms: 客户端声明时长。

        返回参数:
            DRF 测试客户端响应。

        使用示例:
            ``response = self.upload()``(见 ``im/tests.py`` 的
            ``ChatVoiceUploadTests.test_upload_returns_signed_url``)

        备注信息:
            以 multipart 打到 ``/api/v1/im/voices``,文件名固定 ``a.m4a``;
            服务端缺 ``ffmpeg`` 时返回 503,声明时长与实测偏差过大时返回 400。
        """
        return self.client.post(
            self.url,
            {"file": SimpleUploadedFile("a.m4a", content, content_type=content_type),
             "duration_ms": duration_ms},
            format="multipart")

    @patch("im.voice.ffmpeg_available", return_value=True)
    @patch("im.voice._transcode", side_effect=lambda src, dst: dst.write_bytes(b"transcoded"))
    @patch("im.voice._probe_ms", return_value=12500)
    def test_upload_returns_signed_url(self, _probe, _transcode, _ffmpeg):
        response = self.upload()
        self.assertEqual(response.status_code, 201, response.data)
        data = response.data
        self.assertTrue(data["url"].startswith("http://cdn.test/media/chat/voices/"))
        self.assertIn("?e=", data["url"])
        self.assertEqual(data["duration_ms"], 12500)
        self.assertEqual(data["size"], len(b"transcoded"))
        # 纯加法:原有四个字段一字不差,只多一个 status(值恒为 ready)
        self.assertEqual(set(data.keys()), {"id", "url", "duration_ms", "size", "status"})
        self.assertEqual(data["status"], "ready")
        voice = ChatVoice.objects.get()
        self.assertEqual(voice.transcode_status, TranscodeStatus.READY)
        self.assertEqual(voice.owner_id, self.user.id)
        self.assertRegex(voice.file.name, r"^chat/voices/\d{4}/\d{2}/\d+-[0-9a-f]{32}\.m4a$")
        self.assertTrue(voice.file.storage.exists(voice.file.name))

    @patch("im.voice.ffmpeg_available", return_value=False)
    def test_returns_503_without_ffmpeg(self, _ffmpeg):
        response = self.upload()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data["code"], 50302)

    @patch("im.tasks.transcode_chat_voice.delay")
    @patch("im.voice.ffmpeg_available", return_value=True)
    @patch("im.voice._transcode", side_effect=lambda src, dst: dst.write_bytes(b"transcoded"))
    @patch("im.voice._probe_ms", return_value=12500)
    def test_transcode_busy_queues_pending(self, _probe, _transcode, _ffmpeg, delay):
        """转码槽被占:落临时区 + 入队,回 202 + ``pending`` + ``retry_after``(M-3)。"""
        self.assertTrue(transcode_gate.acquire())
        self.addCleanup(transcode_gate.release)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.upload()
        self.assertEqual(response.status_code, 202, response.data)
        self.assertEqual(response.data["status"], "pending")
        self.assertEqual(response.data["retry_after"], 5)
        self.assertNotIn("url", response.data)      # 还没有正式文件,拿不到地址
        chat_voice = ChatVoice.objects.get()
        self.assertEqual(chat_voice.transcode_status, TranscodeStatus.PENDING)
        self.assertEqual(chat_voice.bytes, 0)       # 临时区不计配额
        self.assertTrue(transcode_queue.is_staged(chat_voice.file.name))
        self.assertTrue(transcode_queue.private_storage().exists(chat_voice.file.name))
        delay.assert_called_once_with(chat_voice.id)

    @patch("im.voice.ffmpeg_available", return_value=True)
    @patch("im.voice._transcode", side_effect=lambda src, dst: dst.write_bytes(b"transcoded"))
    @patch("im.voice._probe_ms", return_value=12500)
    def test_quota_exceeded_rejects_upload(self, _probe, _transcode, _ffmpeg):
        """配额不足时 413/41301,且不建行(M7)。"""
        with self.settings(USER_STORAGE_QUOTA_BYTES=1):
            response = self.upload()
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.data["code"], 41301)
        self.assertEqual(ChatVoice.objects.count(), 0)

    @patch("im.voice.ffmpeg_available", return_value=True)
    @patch("im.voice._probe_ms", return_value=61000)
    def test_rejects_too_long(self, _probe, _ffmpeg):
        response = self.upload(duration_ms=61000)
        self.assertEqual(response.status_code, 400)

    @patch("im.voice.ffmpeg_available", return_value=True)
    @patch("im.voice._probe_ms", return_value=5000)
    def test_rejects_declared_duration_mismatch(self, _probe, _ffmpeg):
        response = self.upload(duration_ms=20000)
        self.assertEqual(response.status_code, 400)

    def test_rejects_non_audio_content_type(self):
        response = self.upload(content_type="image/png")
        self.assertEqual(response.status_code, 400)

    @patch("im.voice.ffmpeg_available", return_value=True)
    @patch("im.voice._transcode", side_effect=voice.VoiceError("音频无法解码,请重新录制"))
    @patch("im.voice._probe_ms", return_value=5000)
    def test_sync_bad_file_returns_400_and_leaves_nothing(self, _probe, _transcode, _ffmpeg):
        """同步路径坏文件:400 + 既有文案,不建行、不落正式文件、临时目录也已清掉(S12 验收 3)。"""
        response = self.upload(duration_ms=5000)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["message"], "音频无法解码,请重新录制")
        self.assertEqual(ChatVoice.objects.count(), 0)
        self.assertEqual(os.listdir(self.media_dir), [])       # MEDIA_ROOT 下一个残留都没有

    @patch("im.voice.ffmpeg_available", return_value=True)
    @patch("im.voice._transcode", side_effect=lambda src, dst: dst.write_bytes(b"x"))
    @patch("im.voice._probe_ms", return_value=5000)
    def test_accepts_codecs_parameter(self, _probe, _transcode, _ffmpeg):
        # 浏览器 Blob.type 会带 ;codecs=opus,不能因此拒收
        response = self.upload(content_type="audio/webm;codecs=opus", duration_ms=5000)
        self.assertEqual(response.status_code, 201, response.data)

    @patch("im.voice.ffmpeg_available", return_value=True)
    @patch("im.voice._transcode", side_effect=lambda src, dst: dst.write_bytes(b"x"))
    @patch("im.voice._probe_ms", return_value=5000)
    def test_signed_url_passes_auth_helper(self, _probe, _transcode, _ffmpeg):
        data = self.upload(duration_ms=5000).data
        parts = urlsplit(data["url"])
        query = parse_qs(parts.query)
        self.assertTrue(media_sign.verify(parts.path, query["e"][0], query["s"][0]))

    @patch("im.throttles.ChatVoiceThrottle.get_rate", return_value="1/hour")
    @patch("im.voice.ffmpeg_available", return_value=True)
    @patch("im.voice._transcode", side_effect=lambda src, dst: dst.write_bytes(b"x"))
    @patch("im.voice._probe_ms", return_value=5000)
    def test_second_upload_is_throttled(self, _rate, _probe, _transcode, _ffmpeg):
        cache.clear()
        self.assertEqual(self.upload(duration_ms=5000).status_code, 201)
        self.assertEqual(self.upload(duration_ms=5000).status_code, 429)


class ChatVoiceAsyncTranscodeTests(APITestCase):
    """语音异步转码全链路:抢不到槽 → 202 pending → worker 跑完 → 轮询 ready / failed(M-3)。"""

    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.private_dir = tempfile.mkdtemp()   # S5:暂存区私有根,必须与 MEDIA_ROOT 分开
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.private_dir, ignore_errors=True)
        override = self.settings(MEDIA_ROOT=self.media_dir,
                                 MEDIA_PRIVATE_ROOT=self.private_dir,
                                 MEDIA_BASE_URL="http://cdn.test",
                                 IM_MEDIA_SIGN_SECRET="s", IM_MEDIA_SIGN_TTL=86400)
        override.enable()
        self.addCleanup(override.disable)
        cache.clear()
        self.user = User.objects.create_user(phone="13900139010")
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {SessionRefreshToken.for_user(self.user).access_token}")
        self.url = "/api/v1/im/voices"

    def upload(self, content=b"fake-m4a", content_type="audio/mp4", duration_ms=12500):
        """上传一段语音(与 ``ChatVoiceUploadTests.upload`` 同口径)。

        参数说明:
            content: 文件字节。
            content_type: MIME 类型。
            duration_ms: 客户端声明时长。

        返回参数:
            DRF 测试客户端响应。

        使用示例:
            ``response = self.upload()``(见本类的 ``queue``)

        备注信息:
            文件名固定 ``a.m4a``,以 multipart 打到 ``/api/v1/im/voices``。
        """
        return self.client.post(
            self.url,
            {"file": SimpleUploadedFile("a.m4a", content, content_type=content_type),
             "duration_ms": duration_ms},
            format="multipart")

    def queue(self):
        """占住转码槽再上传,拿到 202 响应与那条 ``pending`` 行。

        参数说明:
            无。

        返回参数:
            ``(response, chat_voice)``。

        使用示例:
            ``_, chat_voice = self.queue()``(见本类各用例)

        备注信息:
            入队挂在 ``transaction.on_commit`` 上,所以要用 ``captureOnCommitCallbacks``
            执行一次回调,才会真的调用 ``transcode_chat_voice.delay``(用例里已 patch)。
        """
        self.assertTrue(transcode_gate.acquire())
        self.addCleanup(transcode_gate.release)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.upload()
        self.assertEqual(response.status_code, 202, response.data)
        return response, ChatVoice.objects.get()

    def poll(self, voice_id):
        """查一次转码状态并返回响应体。

        参数说明:
            voice_id: 聊天语音主键。

        返回参数:
            轮询接口的 JSON 响应体。

        使用示例:
            ``payload = self.poll(chat_voice.id)``(见本类各用例)

        备注信息:
            非 200 直接断言失败,避免后续读键时报 ``KeyError``。
        """
        response = self.client.get(f"/api/v1/im/voices/{voice_id}")
        self.assertEqual(response.status_code, 200, response.data)
        return response.json()

    @patch("im.tasks.transcode_chat_voice.delay")
    @patch("im.voice.ffmpeg_available", return_value=True)
    @patch("im.voice._transcode", side_effect=lambda src, dst: dst.write_bytes(b"transcoded"))
    @patch("im.voice._probe_ms", return_value=12500)
    def test_worker_turns_pending_into_ready(self, _probe, _transcode, _ffmpeg, _delay):
        """worker 跑完后轮询变 ``ready`` 且带签名 url;临时文件已删。"""
        _, chat_voice = self.queue()
        staged = chat_voice.file.name
        self.assertTrue(chat_voice.pending_token)      # 受理即写上传代次(审查 S6)
        pending = self.poll(chat_voice.id)
        self.assertEqual(pending["status"], "pending")
        self.assertIsNone(pending["url"])
        self.assertIsNone(pending["duration_ms"])

        transcode_gate.release()      # 模拟 worker 抢到槽
        transcode_chat_voice.apply(args=[chat_voice.id])

        chat_voice.refresh_from_db()
        self.assertEqual(chat_voice.transcode_status, TranscodeStatus.READY)
        self.assertEqual(chat_voice.pending_token, "")   # 发布后清空:非空 ⟺ 还有待转码的上传
        self.assertFalse(transcode_queue.is_staged(chat_voice.file.name))
        self.assertFalse(transcode_queue.private_storage().exists(staged))
        payload = self.poll(chat_voice.id)
        self.assertEqual(payload["status"], "ready")
        self.assertTrue(payload["url"].startswith("http://cdn.test/media/chat/voices/"))
        self.assertIn("?e=", payload["url"])
        self.assertEqual(payload["duration_ms"], 12500)
        self.assertEqual(payload["size"], len(b"transcoded"))
        self.assertIsNone(payload["code"])

    @patch("im.tasks.transcode_chat_voice.delay")
    @patch("im.voice.ffmpeg_available", return_value=True)
    @patch("im.voice._probe_ms", side_effect=voice.VoiceError("音频无法解码,请重新录制"))
    def test_bad_file_fails_and_cleans_tmp(self, _probe, _ffmpeg, _delay):
        """坏文件:轮询 ``failed`` + 短文案,临时文件已删、行上没有文件。"""
        _, chat_voice = self.queue()
        staged = chat_voice.file.name

        transcode_gate.release()
        transcode_chat_voice.apply(args=[chat_voice.id])

        chat_voice.refresh_from_db()
        self.assertEqual(chat_voice.transcode_status, TranscodeStatus.FAILED)
        self.assertEqual(chat_voice.file.name, "")
        self.assertFalse(transcode_queue.private_storage().exists(staged))
        payload = self.poll(chat_voice.id)
        self.assertEqual(payload["status"], "failed")
        self.assertIsNone(payload["url"])
        self.assertIsNone(payload["code"])          # 不是业务码,只有文案
        self.assertEqual(payload["message"], "音频无法解码,请重新录制")

    @patch("im.tasks.transcode_chat_voice.delay")
    @patch("im.voice.ffmpeg_available", return_value=True)
    @patch("im.voice._transcode", side_effect=lambda src, dst: dst.write_bytes(b"transcoded"))
    @patch("im.voice._probe_ms", return_value=12500)
    def test_quota_exceeded_fails_with_code(self, _probe, _transcode, _ffmpeg, _delay):
        """配额超限:落正式文件**之前**失败,``transcode_error=41301``,磁盘无正式文件。"""
        _, chat_voice = self.queue()
        staged = chat_voice.file.name

        transcode_gate.release()
        with self.settings(USER_STORAGE_QUOTA_BYTES=1):
            transcode_chat_voice.apply(args=[chat_voice.id])

        chat_voice.refresh_from_db()
        self.assertEqual(chat_voice.transcode_status, TranscodeStatus.FAILED)
        self.assertEqual(chat_voice.transcode_error, "41301")
        self.assertEqual(chat_voice.bytes, 0)
        self.assertFalse(transcode_queue.private_storage().exists(staged))
        chat_dir = Path(self.media_dir, "chat")
        self.assertEqual(list(chat_dir.rglob("*")) if chat_dir.exists() else [], [])
        payload = self.poll(chat_voice.id)
        self.assertEqual(payload["status"], "failed")
        self.assertEqual(payload["code"], "41301")
        self.assertIsNone(payload["url"])

    @patch("im.voice.ffmpeg_available", return_value=True)
    @patch("im.voice._transcode", side_effect=lambda src, dst: dst.write_bytes(b"transcoded"))
    @patch("im.voice._probe_ms", return_value=12500)
    def test_missing_row_is_ignored(self, _probe, _transcode, _ffmpeg):
        """行已被删(兜底清理收走)时任务静默返回,不抛异常。"""
        _, chat_voice = self.queue()
        transcode_gate.release()
        ChatVoice.objects.filter(id=chat_voice.id).delete()
        transcode_chat_voice.apply(args=[chat_voice.id])   # 不抛异常即通过
        self.assertEqual(ChatVoice.objects.count(), 0)

    @patch("im.tasks.transcode_chat_voice.delay")
    @patch("im.voice.ffmpeg_available", return_value=True)
    @patch("im.voice._transcode", side_effect=lambda src, dst: dst.write_bytes(b"transcoded"))
    @patch("im.voice._probe_ms", return_value=12500)
    def test_superseded_while_reading_staged_exits(self, _probe, _transcode, _ffmpeg, _delay):
        """读到暂存字节后才发现行已被接管:不转码、不动行、不标 ``failed``(S6 第一个时刻)。"""
        _, chat_voice = self.queue()
        staged = chat_voice.file.name
        other_token = uuid.uuid4().hex
        real_read = transcode_queue.read

        def read_then_supersede(name):
            """读字节时把行换掉:模拟「另一次上传正好落在 worker 读文件的这一刻」。

            参数说明:
                name: 行上 ``file`` 的存储相对路径。

            返回参数:
                真实的暂存字节。

            使用示例:
                ``patch("im.tasks.transcode_queue.read", side_effect=read_then_supersede)``
                (见本用例)

            备注信息:
                先真读字节,再改写行 —— 这样任务手里的 ``(token, staged)`` 快照就过期了,
                正是 :func:`im.tasks._lost_ownership` 要拦住的竞态。
            """
            raw = real_read(name)
            ChatVoice.objects.filter(id=chat_voice.id).update(
                file="tmp/voice/other.webm", pending_token=other_token)
            return raw

        transcode_gate.release()
        with patch("im.tasks.transcode_queue.read", side_effect=read_then_supersede):
            transcode_chat_voice.apply(args=[chat_voice.id])

        chat_voice.refresh_from_db()
        self.assertEqual(chat_voice.transcode_status, TranscodeStatus.PENDING)
        self.assertEqual(chat_voice.pending_token, other_token)
        self.assertEqual(chat_voice.file.name, "tmp/voice/other.webm")
        self.assertEqual(chat_voice.bytes, 0)
        self.assertEqual(chat_voice.transcode_error, "")     # 没把别人的新上传标成失败
        self.assertFalse(transcode_queue.private_storage().exists(staged))  # 自己那份暂存已删
        self.assertEqual([p for p in Path(self.media_dir, "chat").rglob("*") if p.is_file()], [])

    @patch("im.tasks.transcode_chat_voice.delay")
    @patch("im.voice.ffmpeg_available", return_value=True)
    def test_superseded_before_publish_drops_own_files(self, _ffmpeg, _delay):
        """转码成功但行已被接管:不写行,删掉自己产出的正式文件与暂存(S6 第二个时刻)。"""
        _, chat_voice = self.queue()
        staged = chat_voice.file.name
        other_token = uuid.uuid4().hex

        def normalize_then_supersede(raw, content_type, declared_ms):
            """转码期间把行换掉:模拟覆盖式上传落在「转码完成、还没落盘」的窗口里。

            参数说明:
                raw: 暂存的原始字节。
                content_type: 由扩展名反推的 MIME。
                declared_ms: 客户端声明时长。

            返回参数:
                ``(转码后字节, 实测毫秒)``。

            使用示例:
                ``with patch("im.voice.normalize", side_effect=normalize_then_supersede):``
                (见本用例)

            备注信息:
                改写发生在 ``_normalize_or_fail`` 内部,所以任务读过的那份快照一定过期;
                真正拦住回写的是 ``im.tasks._publish`` 的条件更新。
            """
            ChatVoice.objects.filter(id=chat_voice.id).update(
                file="tmp/voice/other.webm", pending_token=other_token)
            return b"transcoded", 12500

        transcode_gate.release()
        with patch("im.voice.normalize", side_effect=normalize_then_supersede):
            transcode_chat_voice.apply(args=[chat_voice.id])

        chat_voice.refresh_from_db()
        self.assertEqual(chat_voice.transcode_status, TranscodeStatus.PENDING)
        self.assertEqual(chat_voice.pending_token, other_token)
        self.assertEqual(chat_voice.file.name, "tmp/voice/other.webm")
        self.assertEqual(chat_voice.bytes, 0)
        self.assertEqual(chat_voice.duration_ms, 12500)      # 仍是客户端声明值,没被覆写
        self.assertFalse(transcode_queue.private_storage().exists(staged))
        self.assertEqual([p for p in Path(self.media_dir, "chat").rglob("*") if p.is_file()], [])

    @patch("im.tasks.transcode_chat_voice.delay")
    @patch("im.voice.ffmpeg_available", return_value=True)
    @patch("im.voice._transcode", side_effect=lambda src, dst: dst.write_bytes(b"transcoded"))
    @patch("im.voice._probe_ms", return_value=12500)
    def test_duplicate_delivery_writes_once(self, _probe, _transcode, _ffmpeg, _delay):
        """同一行投两次:第二次看到已不是 ``pending`` 直接退出,不重复落盘(审查 S6)。"""
        _, chat_voice = self.queue()
        transcode_gate.release()
        transcode_chat_voice.apply(args=[chat_voice.id])
        chat_voice.refresh_from_db()
        published = chat_voice.file.name
        chat_dir = Path(self.media_dir, "chat")
        before = sorted(p.relative_to(chat_dir).as_posix() for p in chat_dir.rglob("*") if p.is_file())
        self.assertEqual(len(before), 1)

        transcode_chat_voice.apply(args=[chat_voice.id])      # 重复投递

        chat_voice.refresh_from_db()
        self.assertEqual(chat_voice.file.name, published)
        self.assertEqual(chat_voice.transcode_status, TranscodeStatus.READY)
        self.assertEqual(sorted(p.relative_to(chat_dir).as_posix()
                                for p in chat_dir.rglob("*") if p.is_file()), before)

    @patch("im.voice.ffmpeg_available", return_value=False)
    def test_busy_and_missing_ffmpeg_still_returns_503(self, _ffmpeg):
        """缺 ffmpeg 时即使槽被占也回 503:不受理注定失败的转码。"""
        self.assertTrue(transcode_gate.acquire())
        self.addCleanup(transcode_gate.release)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.upload()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data["code"], 50302)
        self.assertEqual(ChatVoice.objects.count(), 0)


class UploadIdempotencyTests(APITestCase):
    """上传幂等键(``Idempotency-Key``):同 key 重放、不同 key 各一份、不带 key 行为不变、
    失败释放 key、并发同 key 只处理一次、异步语音 ``pending`` 期间同 key 拿回同一个 id。

    覆盖验收口径(issue #414「验收口径」第 2 条)的①–⑥,外加「映射指向已被删的行」这条常态:
    运营删图或 30 天回收之后,旧 key 必须能被重新处理,而不是永远回放一个 404 的 id。
    """

    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.private_dir = tempfile.mkdtemp()   # S5:暂存区私有根,必须与 MEDIA_ROOT 分开
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.private_dir, ignore_errors=True)
        override = self.settings(MEDIA_ROOT=self.media_dir,
                                 MEDIA_PRIVATE_ROOT=self.private_dir,
                                 MEDIA_BASE_URL="http://cdn.test",
                                 IM_MEDIA_SIGN_SECRET="s", IM_MEDIA_SIGN_TTL=86400)
        override.enable()
        self.addCleanup(override.disable)
        cache.clear()   # 限流计数与幂等映射都在 Redis,用例之间必须清
        self.user = User.objects.create_user(phone="13900139011")
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {SessionRefreshToken.for_user(self.user).access_token}")
        self.image_url = "/api/v1/im/images"
        self.voice_url = "/api/v1/im/voices"

    def image(self, key=None, name="a.png", content=PNG_1PX, content_type="image/png"):
        """上传一张聊天图片,可选带 ``Idempotency-Key``。

        参数说明:
            key: 幂等键;``None`` 表示不带这个请求头(老客户端行为)。
            name: 文件名。
            content: 文件字节。
            content_type: MIME 类型。

        返回参数:
            DRF 测试客户端的响应对象。

        使用示例:
            ``self.image(key="k-1")``(见本类 ``test_same_key_replays_one_image``)

        备注信息:
            以 multipart 打到 ``/api/v1/im/images``;幂等键走 Django 测试客户端的
            ``HTTP_IDEMPOTENCY_KEY``,等价于真实请求里的 ``Idempotency-Key`` 头。
        """
        extra = {"HTTP_IDEMPOTENCY_KEY": key} if key is not None else {}
        return self.client.post(
            self.image_url,
            {"file": SimpleUploadedFile(name, content, content_type=content_type)},
            format="multipart", **extra)

    def voice(self, key=None, content=b"fake-m4a", content_type="audio/mp4",
              duration_ms=12500):
        """上传一段聊天语音,可选带 ``Idempotency-Key``。

        参数说明:
            key: 幂等键;``None`` 表示不带这个请求头。
            content: 文件字节。
            content_type: MIME 类型。
            duration_ms: 客户端声明时长。

        返回参数:
            DRF 测试客户端的响应对象。

        使用示例:
            ``self.voice(key="k-voice")``(见本类 ``test_pending_voice_replays_same_id``)

        备注信息:
            文件名固定 ``a.m4a``;用例自行 ``patch`` 掉 ffmpeg / ffprobe,
            不需要真 ffmpeg(与 ``ChatVoiceUploadTests.upload`` 同口径)。
        """
        extra = {"HTTP_IDEMPOTENCY_KEY": key} if key is not None else {}
        return self.client.post(
            self.voice_url,
            {"file": SimpleUploadedFile("a.m4a", content, content_type=content_type),
             "duration_ms": duration_ms},
            format="multipart", **extra)

    def idem_keys(self):
        """列出 Redis 里现存的全部幂等键(结果键 + 在途锁)。

        参数说明:
            无。

        返回参数:
            解码后的键名列表(升序);空列表表示「释放干净」。

        使用示例:
            ``self.assertEqual(self.idem_keys(), [])``(见本类 ``test_failed_upload_releases_key``)

        备注信息:
            直接扫真实 Redis(``*upload_idem*`` 已含 django-redis 的 ``KEY_PREFIX:VERSION``
            前缀),比猜键名更硬:漏删的锁与漏删的结果键都会被抓出来。
        """
        connection = get_redis_connection("default")
        return sorted(key.decode() for key in connection.keys("*upload_idem*"))

    def chat_files(self):
        """媒体目录 ``chat/`` 下已落盘的正式文件(原图 / 缩略图 / 语音)。

        参数说明:
            无。

        返回参数:
            ``Path`` 列表(升序);目录不存在时返回空列表。

        使用示例:
            ``self.assertEqual(len(self.chat_files()), 2)``(见本类 ``test_same_key_replays_one_image``)

        备注信息:
            只数 ``chat/`` 子目录:异步语音的临时区在 ``MEDIA_ROOT`` 的另一处,
            而这里要断言的是「正式落盘几份」。
        """
        root = Path(self.media_dir) / "chat"
        return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []

    def test_same_key_replays_one_image(self):
        """① 同 key 连打两次:只有一个文件、一个行,两次响应体相同,映射 TTL ≤ 24 小时。"""
        first = self.image(key="k-1")
        self.assertEqual(first.status_code, 201, first.data)
        second = self.image(key="k-1")
        self.assertEqual(second.status_code, 201, second.data)
        self.assertEqual(first.json(), second.json())
        self.assertEqual(ChatImage.objects.count(), 1)
        self.assertEqual(len(self.chat_files()), 2)   # 原图 + 缩略图,只落过一份
        ttl = cache.ttl(idempotency.RESULT_KEY.format(idempotency.IMAGE, self.user.id, "k-1"))
        self.assertGreater(ttl, 0)
        self.assertLessEqual(ttl, idempotency.TTL)

    def test_different_keys_create_two_images(self):
        """② 不同 key → 两份资源(幂等键不是「一个账号只处理一次」)。"""
        self.assertEqual(self.image(key="k-1").status_code, 201)
        self.assertEqual(self.image(key="k-2").status_code, 201)
        self.assertEqual(ChatImage.objects.count(), 2)
        self.assertEqual(len(self.chat_files()), 4)

    def test_without_key_uploads_every_time(self):
        """③ 不带 key:行为与加幂等之前逐字一致 —— 每次各落一份,Redis 里不留痕迹。"""
        self.assertEqual(self.image().status_code, 201)
        self.assertEqual(self.image().status_code, 201)
        self.assertEqual(ChatImage.objects.count(), 2)
        self.assertEqual(len(self.chat_files()), 4)
        self.assertEqual(self.idem_keys(), [])

    def test_failed_upload_releases_key(self):
        """④ 首次 400 后同 key 重试能成功:失败必须释放 key,否则用户改好文件也传不上。"""
        rejected = self.image(key="k-retry", name="a.txt", content=b"not an image",
                              content_type="text/plain")
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(self.idem_keys(), [])      # 结果键与在途锁都不许残留
        retried = self.image(key="k-retry")
        self.assertEqual(retried.status_code, 201, retried.data)
        self.assertEqual(ChatImage.objects.count(), 1)

    def test_quota_rejection_releases_key(self):
        """413 也走「失败释放」:配额被挤爆之后重试不该被自己的 key 挡住。"""
        with self.settings(USER_STORAGE_QUOTA_BYTES=1):
            rejected = self.image(key="k-quota")
        self.assertEqual(rejected.status_code, 413)
        self.assertEqual(rejected.data["code"], 41301)
        self.assertEqual(self.idem_keys(), [])
        self.assertEqual(self.image(key="k-quota").status_code, 201)

    def test_missing_ffmpeg_releases_key(self):
        """503(缺 ffmpeg)同样释放 key:依赖装好之后同 key 能直接重传。"""
        with patch("im.voice.ffmpeg_available", return_value=False):
            rejected = self.voice(key="k-ffmpeg")
        self.assertEqual(rejected.status_code, 503)
        self.assertEqual(rejected.data["code"], 50302)
        self.assertEqual(self.idem_keys(), [])
        with patch("im.voice.ffmpeg_available", return_value=True), \
                patch("im.voice._transcode",
                      side_effect=lambda src, dst: dst.write_bytes(b"transcoded")), \
                patch("im.voice._probe_ms", return_value=12500):
            self.assertEqual(self.voice(key="k-ffmpeg").status_code, 201)

    def test_concurrent_same_key_returns_409(self):
        """⑤ 并发同 key:后到的那个不处理,回 409 + 40901;锁释放后同 key 恢复正常。"""
        lock = idempotency.LOCK_KEY.format(idempotency.IMAGE, self.user.id, "k-busy")
        # 手工放一把在途锁 = 「另一次同 key 请求正在处理」的那一刻
        self.assertTrue(cache.add(lock, 1, 60))
        busy = self.image(key="k-busy")
        self.assertEqual(busy.status_code, 409)
        self.assertEqual(busy.data["code"], 40901)
        self.assertEqual(ChatImage.objects.count(), 0)   # 第二个请求一行都不建
        self.assertEqual(self.chat_files(), [])

        cache.delete(lock)                               # 上一次请求结束、放锁
        self.assertEqual(self.image(key="k-busy").status_code, 201)

    def test_same_key_replays_one_voice(self):
        """同步路径同上:同 key 两次只转码一次、只建一行、响应体相同。"""
        with patch("im.voice.ffmpeg_available", return_value=True), \
                patch("im.voice._transcode",
                      side_effect=lambda src, dst: dst.write_bytes(b"transcoded")), \
                patch("im.voice._probe_ms", return_value=12500):
            first = self.voice(key="k-v1")
            second = self.voice(key="k-v1")
        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(second.status_code, 201, second.data)
        self.assertEqual(first.json(), second.json())
        self.assertEqual(ChatVoice.objects.count(), 1)
        self.assertEqual(len(self.chat_files()), 1)

    @patch("im.tasks.transcode_chat_voice.delay")
    @patch("im.voice.ffmpeg_available", return_value=True)
    def test_pending_voice_replays_same_id(self, _ffmpeg, delay):
        """⑥ 异步语音:``pending`` 期间同 key 重试回同一个 202、同一个 id,只入队一次。"""
        self.assertTrue(transcode_gate.acquire())
        self.addCleanup(transcode_gate.release)
        with self.captureOnCommitCallbacks(execute=True):
            first = self.voice(key="k-voice")
        self.assertEqual(first.status_code, 202, first.data)
        with self.captureOnCommitCallbacks(execute=True):
            second = self.voice(key="k-voice")
        self.assertEqual(second.status_code, 202, second.data)
        self.assertEqual(second.data["id"], first.data["id"])
        self.assertEqual(ChatVoice.objects.count(), 1)
        delay.assert_called_once_with(first.data["id"])

    def test_stale_mapping_is_reprocessed(self):
        """映射指向的行已被删(运营删除 / 30 天回收):丢掉映射,按首次请求重来。"""
        first = self.image(key="k-stale")
        self.assertEqual(first.status_code, 201, first.data)
        ChatImage.objects.filter(id=first.data["id"]).delete()
        second = self.image(key="k-stale")
        self.assertEqual(second.status_code, 201, second.data)
        self.assertNotEqual(second.data["id"], first.data["id"])
        self.assertEqual(ChatImage.objects.count(), 1)

    def test_invalid_key_is_rejected(self):
        """key 超长或含白名单外字符 → 400,且不建行(忽略它比报错更难查)。"""
        too_long = self.image(key="k" * (idempotency.MAX_KEY_LENGTH + 1))
        self.assertEqual(too_long.status_code, 400)
        self.assertIn("Idempotency-Key", too_long.json()["message"])
        spaced = self.image(key="k 1")
        self.assertEqual(spaced.status_code, 400)
        self.assertEqual(ChatImage.objects.count(), 0)


class ChatVoiceStatusTests(APITestCase):
    """轮询接口 ``GET /im/voices/{id}``:三态、只给创建者本人、限流。"""

    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.private_dir = tempfile.mkdtemp()   # S5:暂存区私有根,必须与 MEDIA_ROOT 分开
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.private_dir, ignore_errors=True)
        override = self.settings(MEDIA_ROOT=self.media_dir,
                                 MEDIA_PRIVATE_ROOT=self.private_dir,
                                 MEDIA_BASE_URL="http://cdn.test",
                                 IM_MEDIA_SIGN_SECRET="s", IM_MEDIA_SIGN_TTL=86400)
        override.enable()
        self.addCleanup(override.disable)
        cache.clear()
        self.user = User.objects.create_user(phone="13900139011")
        self.other = User.objects.create_user(phone="13900139012")
        self.login(self.user)
        self.ready = ChatVoice.objects.create(
            owner=self.user, duration_ms=5000, bytes=1,
            file=SimpleUploadedFile("a.m4a", b"x", content_type="audio/mp4"))

    def login(self, user):
        """把测试客户端切到某个账号。

        参数说明:
            user: 目标账号。

        返回参数:
            无返回值。

        使用示例:
            ``self.login(self.other)``(见本类 ``test_others_voice_is_not_found``)

        备注信息:
            每次调用都覆盖 Authorization 头,不会累积。
        """
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {SessionRefreshToken.for_user(user).access_token}")

    def test_ready_voice_returns_signed_url(self):
        """``ready`` 的语音返回签名 url、实测时长与字节数,``code`` / ``message`` 为 null。"""
        response = self.client.get(f"/api/v1/im/voices/{self.ready.id}")
        self.assertEqual(response.status_code, 200, response.data)
        payload = response.json()
        self.assertEqual(payload["id"], self.ready.id)
        self.assertEqual(payload["status"], "ready")
        self.assertEqual(payload["duration_ms"], 5000)
        self.assertEqual(payload["size"], 1)
        self.assertTrue(payload["url"].startswith("http://cdn.test/media/chat/voices/"))
        self.assertIsNone(payload["code"])
        self.assertIsNone(payload["message"])

    def test_pending_voice_has_no_url(self):
        """``pending`` 时不带 url / 时长 / 字节数。"""
        row = ChatVoice.objects.create(owner=self.user, duration_ms=3000, bytes=0,
                                       transcode_status=TranscodeStatus.PENDING)
        row.file = "tmp/voice/deadbeef.webm"
        row.save()
        payload = self.client.get(f"/api/v1/im/voices/{row.id}").json()
        self.assertEqual(payload["status"], "pending")
        self.assertIsNone(payload["url"])
        self.assertIsNone(payload["duration_ms"])
        self.assertIsNone(payload["size"])

    def test_failed_voice_carries_business_code(self):
        """``failed`` 时业务码进 ``code``、配一句可直接展示的中文。"""
        row = ChatVoice.objects.create(owner=self.user, duration_ms=0, bytes=0,
                                       transcode_status=TranscodeStatus.FAILED,
                                       transcode_error="41301")
        payload = self.client.get(f"/api/v1/im/voices/{row.id}").json()
        self.assertEqual(payload["status"], "failed")
        self.assertEqual(payload["code"], "41301")
        self.assertIn("存储空间已满", payload["message"])

    def test_others_voice_is_not_found(self):
        """别人的语音一律 404(不确认资源是否存在)。"""
        self.login(self.other)
        self.assertEqual(
            self.client.get(f"/api/v1/im/voices/{self.ready.id}").status_code, 404)

    def test_missing_voice_is_404(self):
        """不存在的 id 也是 404,与「不是我的」同一个响应。"""
        self.assertEqual(self.client.get("/api/v1/im/voices/999999").status_code, 404)

    def test_poll_is_throttled_by_voice_status_scope(self):
        """轮询走 ``voice_status`` 额度:超限 429。"""
        with patch("im.throttles.VoiceStatusThrottle.get_rate", return_value="1/hour"):
            cache.clear()
            self.assertEqual(
                self.client.get(f"/api/v1/im/voices/{self.ready.id}").status_code, 200)
            self.assertEqual(
                self.client.get(f"/api/v1/im/voices/{self.ready.id}").status_code, 429)


class VoiceTranscodeCleanupTests(TestCase):
    """兜底清理命令 ``voice_transcode_cleanup``:24 小时前的 tmp 文件与 pending 行。"""

    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.private_dir = tempfile.mkdtemp()   # S5:暂存区在私有根,不在 MEDIA_ROOT
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.private_dir, ignore_errors=True)
        override = self.settings(MEDIA_ROOT=self.media_dir,
                                 MEDIA_PRIVATE_ROOT=self.private_dir)
        override.enable()
        self.addCleanup(override.disable)
        self.user = User.objects.create_user(phone="13900139013")

    def make_pending(self, age_hours: int):
        """造一条指定「年龄」的 ``pending`` 行 + 它的临时文件。

        参数说明:
            age_hours: 行与文件分别回拨多少小时(模拟残骸)。

        返回参数:
            ``(行, 临时文件的存储相对路径)``。

        使用示例:
            ``row, name = self.make_pending(48)``(见本类各用例)

        备注信息:
            ``created_at`` 是 ``auto_now_add``,只能靠 ``queryset.update`` 回拨;
            文件按 mtime 判定,所以同时 ``os.utime`` 一次。
        """
        name = transcode_queue.stage(b"raw", transcode_queue.staged_name("audio/mp4"))
        row = ChatVoice(owner=self.user, duration_ms=1000, bytes=0,
                        transcode_status=TranscodeStatus.PENDING)
        row.file = name
        row.save()
        ChatVoice.objects.filter(id=row.id).update(
            created_at=timezone.now() - timedelta(hours=age_hours))
        old = time.time() - age_hours * 3600
        os.utime(transcode_queue.private_storage().path(name), (old, old))
        return row, name

    def test_dry_run_keeps_everything(self):
        """默认 dry-run:只统计,不删行也不删文件。"""
        row, name = self.make_pending(48)
        out = StringIO()
        call_command("voice_transcode_cleanup", stdout=out)
        self.assertIn("mode=dry-run", out.getvalue())
        self.assertTrue(ChatVoice.objects.filter(id=row.id).exists())
        self.assertTrue(transcode_queue.private_storage().exists(name))

    def test_apply_drops_stale_rows_and_files(self):
        """``--apply`` 删掉 48 小时前的行与文件,1 小时前的不动。"""
        stale, stale_name = self.make_pending(48)
        fresh, fresh_name = self.make_pending(1)
        call_command("voice_transcode_cleanup", "--apply", stdout=StringIO())
        self.assertFalse(ChatVoice.objects.filter(id=stale.id).exists())
        self.assertFalse(transcode_queue.private_storage().exists(stale_name))
        self.assertTrue(ChatVoice.objects.filter(id=fresh.id).exists())
        self.assertTrue(transcode_queue.private_storage().exists(fresh_name))

    def test_orphan_tmp_file_is_removed(self):
        """没有行认领的旧临时文件也会被删(行建好之前就崩的情况)。"""
        name = transcode_queue.stage(b"orphan", transcode_queue.staged_name("audio/webm"))
        old = time.time() - 48 * 3600
        os.utime(transcode_queue.private_storage().path(name), (old, old))
        call_command("voice_transcode_cleanup", "--apply", stdout=StringIO())
        self.assertFalse(transcode_queue.private_storage().exists(name))


class VoiceStagingPrivateStorageTests(TestCase):
    """S5:暂存区落私有存储根(不在 ``MEDIA_ROOT`` 下),旧位置只在迁移期兜一次。

    验收口径见 issue #709 第 2 条与设计契约 §4:``stage()`` 返回的相对名经私有存储的
    ``path()`` 落在私有根下、**不**在 ``MEDIA_ROOT`` 下;``/media/<name>`` 式静态查找取不到它。
    """

    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.private_dir = tempfile.mkdtemp()   # 与 MEDIA_ROOT 分开,断言「两棵树」
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.private_dir, ignore_errors=True)
        override = self.settings(MEDIA_ROOT=self.media_dir,
                                 MEDIA_PRIVATE_ROOT=self.private_dir)
        override.enable()
        self.addCleanup(override.disable)

    def test_staged_file_lives_only_under_private_root(self):
        """暂存文件在私有根下,``MEDIA_ROOT`` 里没有同名文件(静态映射取不到)。"""
        name = transcode_queue.stage(b"raw", transcode_queue.staged_name("audio/mp4"))
        self.assertTrue(name.startswith(f"{transcode_queue.TMP_PREFIX}/"))
        private_path = Path(transcode_queue.private_storage().path(name)).resolve()
        self.assertTrue(private_path.is_relative_to(Path(self.private_dir).resolve()))
        self.assertFalse(private_path.is_relative_to(Path(self.media_dir).resolve()))
        self.assertFalse((Path(self.media_dir) / name).exists())
        self.assertEqual(transcode_queue.read(name), b"raw")
        transcode_queue.discard(name)
        self.assertFalse(transcode_queue.private_storage().exists(name))

    def test_read_picks_up_legacy_file_and_rehomes_it(self):
        """迁移期:私有根没有、旧位置有 → 仍能读到,且顺手搬进私有根、删掉旧文件。"""
        name = transcode_queue.staged_name("audio/webm")
        legacy = Path(self.media_dir) / name
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_bytes(b"old-bytes")

        self.assertEqual(transcode_queue.read(name), b"old-bytes")

        self.assertFalse(legacy.exists())
        self.assertEqual(Path(transcode_queue.private_storage().path(name)).read_bytes(),
                         b"old-bytes")

    def test_discard_removes_legacy_copy_too(self):
        """``discard`` 连迁移期旧位置的同名遗留一起删,不留无引用文件。"""
        name = transcode_queue.staged_name("audio/ogg")
        legacy = Path(self.media_dir) / name
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_bytes(b"x")
        transcode_queue.stage(b"y", name)

        transcode_queue.discard(name)

        self.assertFalse(legacy.exists())
        self.assertFalse(transcode_queue.private_storage().exists(name))

    def test_missing_staged_file_raises_oserror(self):
        """两处都没有:抛 ``OSError``(任务据此把行标成「临时文件已丢失」)。"""
        with self.assertRaises(OSError):
            transcode_queue.read("tmp/voice/nothing-here.webm")

    def test_legacy_path_rejects_non_staged_names(self):
        """``legacy_path`` 只认 ``tmp/voice/`` 前缀:正式媒体路径不许被它拼成绝对路径。"""
        with self.assertRaises(ValueError):
            transcode_queue.legacy_path("chat/voices/a.m4a")


class VoiceStagingMigrateTests(TestCase):
    """``voice_staging_migrate``:把旧位置的遗留搬进私有根(``--dry-run`` 只统计)。"""

    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.private_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.private_dir, ignore_errors=True)
        override = self.settings(MEDIA_ROOT=self.media_dir,
                                 MEDIA_PRIVATE_ROOT=self.private_dir)
        override.enable()
        self.addCleanup(override.disable)

    def make_legacy(self, content=b"legacy", age_hours: int = 0):
        """在旧位置(``MEDIA_ROOT/tmp/voice``)造一个遗留暂存文件。

        参数说明:
            content: 文件字节。
            age_hours: 把 mtime 回拨多少小时(0 = 不动)。

        返回参数:
            ``(存储相对路径, 旧位置的绝对路径)``。

        使用示例:
            ``name, path = self.make_legacy(age_hours=48)``(见本类各用例)

        备注信息:
            文件名与 ``staged_name`` 同形状(``uuid.<ext>``),但固定下来便于断言同名冲突。
        """
        name = transcode_queue.staged_name("audio/mp4")
        path = Path(self.media_dir) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        if age_hours:
            old = time.time() - age_hours * 3600
            os.utime(path, (old, old))
        return name, path

    def test_dry_run_reports_without_moving(self):
        """``--dry-run`` 只打印,旧位置不动、私有根里没有文件。"""
        name, path = self.make_legacy()
        out = StringIO()
        call_command("voice_staging_migrate", "--dry-run", stdout=out)
        self.assertIn("mode=dry-run", out.getvalue())
        self.assertIn("搬走:1 个", out.getvalue())
        self.assertTrue(path.exists())
        self.assertFalse(transcode_queue.private_storage().exists(name))

    def test_apply_moves_files_and_keeps_mtime(self):
        """默认真搬:mtime 一起搬过去(清理命令按 mtime 判残骸),旧目录搬空后删掉。"""
        name, path = self.make_legacy(b"old", age_hours=48)
        out = StringIO()
        call_command("voice_staging_migrate", stdout=out)
        self.assertIn("搬走:1 个", out.getvalue())
        self.assertFalse(path.exists())
        moved = Path(transcode_queue.private_storage().path(name))
        self.assertEqual(moved.read_bytes(), b"old")
        # mtime 原样搬过去:清理命令按它判「超过 24 小时」,搬家不许把它刷新成「刚写的」
        self.assertGreater(time.time() - moved.stat().st_mtime, 47 * 3600)
        self.assertFalse((Path(self.media_dir) / transcode_queue.TMP_PREFIX).exists())

    def test_second_run_is_noop(self):
        """幂等:第二次跑 0 个,不报错。"""
        self.make_legacy()
        call_command("voice_staging_migrate", stdout=StringIO())
        out = StringIO()
        call_command("voice_staging_migrate", stdout=out)
        self.assertIn("搬走:0 个", out.getvalue())

    def test_conflict_is_skipped(self):
        """私有根已有同名文件:跳过并保留旧文件(不覆盖,留给人工核对)。"""
        name, path = self.make_legacy()
        transcode_queue.stage(b"newer", name)
        out, err = StringIO(), StringIO()
        call_command("voice_staging_migrate", stdout=out, stderr=err)
        self.assertIn("跳过:1 个", out.getvalue())
        self.assertIn("已存在", err.getvalue())
        self.assertTrue(path.exists())
        self.assertEqual(Path(transcode_queue.private_storage().path(name)).read_bytes(),
                         b"newer")


class VoiceCommandHardeningTests(SimpleTestCase):
    """M5/S12:ffmpeg/ffprobe 以最小权限运行(协议白名单、无交互、子进程自设资源上限、最小环境)。"""

    def inner_command(self, argv):
        """从 ``subprocess.run`` 收到的 argv 里取出真正的 ffmpeg/ffprobe 命令。

        参数说明:
            argv: ``_run`` 传给 ``subprocess.run`` 的完整参数数组。

        返回参数:
            POSIX 上剥掉 ``bash -c <脚本> bash`` 这层包装后的命令;其他平台原样返回。

        使用示例:
            ``args = self.inner_command(run.call_args.args[0])``(见本类各用例)

        备注信息:
            断言一律打在**内层**命令上:包装层只负责设上限,ffmpeg 的参数一条都不能少。
        """
        if argv[0] == voice.LIMIT_SHELL:
            return argv[4:]
        return argv

    def test_probe_uses_protocol_whitelist(self):
        with patch("im.voice.subprocess.run") as run:
            run.return_value = SimpleNamespace(stdout="5.0\n", returncode=0)
            duration = voice._probe_ms(Path("a.m4a"))
        self.assertEqual(duration, 5000)
        args = self.inner_command(run.call_args.args[0])
        self.assertEqual(args[0], "ffprobe")
        self.assertEqual(args[args.index("-protocol_whitelist") + 1], "file,pipe")
        kwargs = run.call_args.kwargs
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertFalse(kwargs.get("shell", False))
        self.assertEqual(kwargs["timeout"], voice.PROCESS_TIMEOUT_SECONDS)
        self.assertEqual(kwargs["env"]["LC_ALL"], "C")

    def test_transcode_args_are_hardened(self):
        with tempfile.TemporaryDirectory() as workdir:
            src = Path(workdir) / "in.webm"
            src.write_bytes(b"x")
            with patch("im.voice.subprocess.run") as run:
                run.return_value = SimpleNamespace(stdout="", returncode=0)
                voice._transcode(src, Path(workdir) / "out.m4a")
        args = self.inner_command(run.call_args.args[0])
        self.assertEqual(args[0], "ffmpeg")
        self.assertIn("-nostdin", args)
        self.assertEqual(args[args.index("-protocol_whitelist") + 1], "file,pipe")
        self.assertEqual(args[args.index("-map_metadata") + 1], "-1")
        self.assertIn("-sn", args)
        self.assertIn("-dn", args)
        self.assertEqual(args[args.index("-threads") + 1], "1")
        self.assertFalse(run.call_args.kwargs.get("shell", False))

    def test_no_preexec_fn_and_limits_come_from_child(self):
        """S12:不再传 ``preexec_fn``(线程型 gunicorn 下会死锁),改由子进程自己 ulimit。"""
        with patch("im.voice.subprocess.run") as run:
            run.return_value = SimpleNamespace(stdout="5.0\n", returncode=0)
            voice._probe_ms(Path("a.m4a"))
        kwargs = run.call_args.kwargs
        self.assertNotIn("preexec_fn", kwargs)
        self.assertFalse(getattr(voice, "_apply_limits", None), "_apply_limits 应当已删除")
        argv = run.call_args.args[0]
        if os.name != "posix":
            self.assertEqual(argv[0], "ffprobe")
            return
        self.assertEqual(argv[:2], [voice.LIMIT_SHELL, "-c"])
        script = argv[2]
        # 三条上限都用 shell 原生单位换算过:KB / CPU 秒 / 1024 字节块(bash 的块是 1024)
        self.assertIn(f"ulimit -v {voice._ADDRESS_SPACE_LIMIT // 1024}", script)
        self.assertIn(f"ulimit -t {voice._CPU_LIMIT_SECONDS}", script)
        self.assertIn(f"ulimit -f {voice._FILE_SIZE_LIMIT // 1024}", script)
        # exec 让 bash 原地换成 ffmpeg:pid 不变,墙钟 timeout 才杀得到 ffmpeg 本身
        self.assertTrue(script.rstrip().endswith('exec "$@"'))
        # 参数经 "$@" 原样传递,不拼字符串
        self.assertEqual(argv[3], voice.LIMIT_SHELL)
        self.assertEqual(argv[4], "ffprobe")

    @patch("im.voice.ffmpeg_available", return_value=True)
    @patch("im.voice._transcode", side_effect=lambda src, dst: dst.write_bytes(b"x" * 64))
    @patch("im.voice._probe_ms", return_value=5000)
    def test_output_size_limit_still_enforced(self, _probe, _transcode, _ffmpeg):
        """输出上限仍是既有文案:转码产物超过 ``CHAT_VOICE_MAX_OUT_BYTES`` 报「语音文件过大」。"""
        with self.settings(CHAT_VOICE_MAX_OUT_BYTES=10):
            with self.assertRaises(voice.VoiceError) as raised:
                voice.normalize(b"fake", "audio/mp4", 5000)
        self.assertEqual(str(raised.exception), "语音文件过大")

    def test_transcode_nonzero_exit_raises_voice_error(self):
        with tempfile.TemporaryDirectory() as workdir:
            with patch("im.voice.subprocess.run") as run:
                run.return_value = SimpleNamespace(stdout="", returncode=1)
                with self.assertRaises(voice.VoiceError):
                    voice._transcode(Path(workdir) / "in.m4a", Path(workdir) / "out.m4a")

    def test_transcode_timeout_raises_voice_error(self):
        with tempfile.TemporaryDirectory() as workdir:
            with patch("im.voice.subprocess.run",
                       side_effect=subprocess.TimeoutExpired("ffmpeg", 15)):
                with self.assertRaises(voice.VoiceError):
                    voice._transcode(Path(workdir) / "in.m4a", Path(workdir) / "out.m4a")

    def test_probe_timeout_raises_voice_error(self):
        with patch("im.voice.subprocess.run",
                   side_effect=subprocess.TimeoutExpired("ffprobe", 15)):
            with self.assertRaises(voice.VoiceError):
                voice._probe_ms(Path("a.m4a"))


@unittest.skipUnless(os.name == "posix" and shutil.which(voice.LIMIT_SHELL),
                     "资源上限只在 POSIX 上由子进程自己设")
class VoiceChildLimitEnforcementTests(SimpleTestCase):
    """S12 验收 5:用一个假 ffmpeg(测试替身)证明 ``ulimit`` 真的落到了子进程上。"""

    def fake_tool(self, body: str) -> str:
        """把一段 Python 代码写成可执行体,充当假的 ffmpeg。

        参数说明:
            body: 脚本正文(会被缩进对齐到模块顶层)。

        返回参数:
            可执行文件的绝对路径,可直接交给 ``voice._run``。

        使用示例:
            ``path = self.fake_tool("print('hi')")``(见本类各用例)

        备注信息:
            用 ``sys.executable`` 做 shebang:测试进程能跑,子进程就一定能跑,
            不依赖 PATH 里有没有 python3;临时目录用完即删。
        """
        workdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, workdir, ignore_errors=True)
        path = Path(workdir) / "fake_ffmpeg"
        path.write_text(f"#!{sys.executable}\n{textwrap.dedent(body)}", encoding="utf-8")
        path.chmod(0o755)
        return str(path)

    def test_child_sees_the_limits(self):
        """子进程自己读到的 rlimit 就是 ``_wrap_limits`` 设定的三个值(bash 软硬一起设)。"""
        tool = self.fake_tool(
            """
            import json, resource

            print(json.dumps({name: resource.getrlimit(getattr(resource, name))
                              for name in ("RLIMIT_CPU", "RLIMIT_AS", "RLIMIT_FSIZE")}))
            """)
        result = voice._run([tool])
        self.assertEqual(result.returncode, 0, result.stderr)
        limits = json.loads(result.stdout)
        self.assertEqual(limits["RLIMIT_CPU"][0], voice._CPU_LIMIT_SECONDS)
        self.assertEqual(limits["RLIMIT_AS"][0], voice._ADDRESS_SPACE_LIMIT)
        self.assertEqual(limits["RLIMIT_FSIZE"][0], voice._FILE_SIZE_LIMIT)

    def test_memory_hog_is_stopped(self):
        """假 ffmpeg 想吃 900MB(超过 512MB 地址空间上限):拿不到内存,子进程非零退出。"""
        tool = self.fake_tool(
            """
            try:
                hog = bytearray(900 * 1024 * 1024)
            except MemoryError:
                print("ALLOC-BLOCKED", flush=True)
                raise SystemExit(3)
            print(f"ALLOC-OK {len(hog)}", flush=True)
            """)
        result = voice._run([tool])
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("ALLOC-BLOCKED", result.stdout)
        self.assertNotIn("ALLOC-OK", result.stdout)

    def test_oversized_output_is_stopped(self):
        """假 ffmpeg 想写 20MB(超过 16MB 文件大小上限):写不完,脚本走不到最后一行。"""
        with tempfile.TemporaryDirectory() as workdir:
            target = Path(workdir) / "out.m4a"
            tool = self.fake_tool(
                """
                import sys

                with open(sys.argv[1], "wb") as handle:
                    for _ in range(20):
                        handle.write(b"\\0" * (1024 * 1024))
                print("WROTE-OK", flush=True)
                """)
            result = voice._run([tool, str(target)])
        self.assertNotIn("WROTE-OK", result.stdout)
        self.assertLessEqual(target.stat().st_size if target.exists() else 0,
                             voice._FILE_SIZE_LIMIT)


class ChatVoiceCleanupTests(TestCase):
    """语音清理:30 天过期删文件,孤儿扫描不误删正常语音。"""

    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        override = self.settings(MEDIA_ROOT=self.media_dir)
        override.enable()
        self.addCleanup(override.disable)
        self.user = User.objects.create_user(phone="13900139010")

    def make_voice(self, name="v.m4a", created_days_ago=0):
        """造一条语音行(带真实文件)。

        参数说明:
            name: 文件名。
            created_days_ago: 创建时间距今天数。

        返回参数:
            保存后的 ``ChatVoice``。

        使用示例:
            ``old = self.make_voice("old.m4a", created_days_ago=31)``(见 ``im/tests.py`` 的
            ``ChatVoiceCleanupTests.test_expires_old_voice_and_keeps_fresh``)

        备注信息:
            文件内容固定 3 字节,经 ``ContentFile`` 落到 ``MEDIA_ROOT``(由 ``setUp`` 指向
            临时目录);``created_at`` 是 ``auto_now_add``,改写走 ``update``,
            因此返回对象上的 ``created_at`` 仍是创建时刻。
        """
        voice = ChatVoice(owner=self.user, duration_ms=5000, bytes=3)
        voice.file.save(name, ContentFile(b"abc"), save=False)
        voice.save()
        if created_days_ago:
            ChatVoice.objects.filter(pk=voice.pk).update(
                created_at=timezone.now() - timedelta(days=created_days_ago))
        return voice

    def test_expires_old_voice_and_keeps_fresh(self):
        old = self.make_voice("old.m4a", created_days_ago=31)
        fresh = self.make_voice("fresh.m4a")
        call_command("im_media_cleanup", "--apply")
        old.refresh_from_db()
        fresh.refresh_from_db()
        self.assertEqual(old.status, ChatVoiceStatus.EXPIRED)
        self.assertFalse(old.file.storage.exists(old.file.name))
        self.assertEqual(fresh.status, ChatVoiceStatus.VISIBLE)
        self.assertTrue(fresh.file.storage.exists(fresh.file.name))

    def test_orphan_scan_keeps_known_voice(self):
        voice = self.make_voice()
        path = Path(settings.MEDIA_ROOT) / voice.file.name
        os.utime(path, (time.time() - 48 * 3600, time.time() - 48 * 3600))
        call_command("im_media_cleanup", "--apply", "--orphan-hours", "24")
        self.assertTrue(voice.file.storage.exists(voice.file.name))






class _FakeImRelations:
    """替身 IM 关系库:内存里放配对 / 黑名单,并记录每一次写调用。

    对账用例拿它当 imserver 的替身:``pair_list`` / ``blacklist_list`` 按 keyset 游标分页,
    写接口直接改内存集合,这样断言的是「IM 侧最终长什么样」而不只是「调了哪个函数」。
    """

    def __init__(self):
        """初始化三份内存状态:配对、黑名单与调用流水。"""
        self.pairs = set()
        self.blacklist = set()
        self.calls = []

    @staticmethod
    def _uid(identifier: str) -> int:
        """``u42`` → 42。"""
        return int(identifier.removeprefix("u"))

    @staticmethod
    def _pair(a: int, b: int) -> tuple[int, int]:
        """配对按 (小, 大) 归一,与 imserver 的 ``im_pair`` 主键同口径。"""
        return (min(a, b), max(a, b))

    def _pair_add(self, identifier_a: str, identifier_b: str) -> bool:
        """替身:内存里加一对配对。"""
        a, b = self._uid(identifier_a), self._uid(identifier_b)
        self.calls.append(("pair_add", a, b))
        self.pairs.add(self._pair(a, b))
        return True

    def _pair_remove(self, identifier_a: str, identifier_b: str) -> bool:
        """替身:内存里删一对配对。"""
        a, b = self._uid(identifier_a), self._uid(identifier_b)
        self.calls.append(("pair_remove", a, b))
        self.pairs.discard(self._pair(a, b))
        return True

    def _black_list_add(self, owner_identifier: str, other_identifier: str) -> bool:
        """替身:内存里加一条 owner → peer 黑名单。"""
        owner, peer = self._uid(owner_identifier), self._uid(other_identifier)
        self.calls.append(("black_add", owner, peer))
        self.blacklist.add((owner, peer))
        return True

    def _black_list_delete(self, owner_identifier: str, other_identifier: str) -> bool:
        """替身:内存里删一条 owner → peer 黑名单。"""
        owner, peer = self._uid(owner_identifier), self._uid(other_identifier)
        self.calls.append(("black_del", owner, peer))
        self.blacklist.discard((owner, peer))
        return True

    @staticmethod
    def _page(ids, cursor: int, limit: int):
        """按 keyset 游标切一页,``next_cursor=0`` 表示到底(与 imserver 同口径)。"""
        rest = [value for value in sorted(ids) if value > cursor]
        cap = limit or 500
        page = rest[:cap]
        return page, (page[-1] if len(rest) > cap else 0)

    def _pair_list(self, identifier: str, cursor: int = 0, limit: int = 0):
        """替身:列举某账号的配对对手(两段都要查,与 imserver 一致)。"""
        uid = self._uid(identifier)
        self.calls.append(("pair_list", uid, cursor))
        peers = ([b for a, b in self.pairs if a == uid]
                 + [a for a, b in self.pairs if b == uid])
        return self._page(peers, cursor, limit)

    def _blacklist_list(self, identifier: str, cursor: int = 0, limit: int = 0):
        """替身:列举「谁把 uid 拉黑了」(方向固定,别写反)。"""
        uid = self._uid(identifier)
        self.calls.append(("black_list", uid, cursor))
        owners = [owner for owner, peer in self.blacklist if peer == uid]
        return self._page(owners, cursor, limit)

    def patchers(self):
        """把 ``im/client.py`` 的关系接口换成本替身。"""
        return [patch("im.client.pair_add", side_effect=self._pair_add),
                patch("im.client.pair_remove", side_effect=self._pair_remove),
                patch("im.client.black_list_add", side_effect=self._black_list_add),
                patch("im.client.black_list_delete", side_effect=self._black_list_delete),
                patch("im.client.pair_list", side_effect=self._pair_list),
                patch("im.client.blacklist_list", side_effect=self._blacklist_list)]

    def writes(self):
        """只看写调用,忽略列举。"""
        return [entry for entry in self.calls
                if entry[0] in ("pair_add", "pair_remove", "black_add", "black_del")]


class ImReconcileCommandTests(TestCase):
    """对账命令:丢投递自愈、删多余项、dry-run 不写、--only 分腿、解除配对的双向黑名单。"""

    def setUp(self):
        self.a = User.objects.create_user(phone="13800138000")
        self.b = User.objects.create_user(phone="13900139000")
        self.c = User.objects.create_user(phone="13700137000")
        self.im = _FakeImRelations()

    def _run(self, *args):
        """跑一次 ``im_reconcile``,回 (stdout, 日志行)。"""
        patchers = self.im.patchers()
        for patcher in patchers:
            patcher.start()
        try:
            with self.assertLogs("im.reconcile", level="INFO") as logs:
                out = StringIO()
                call_command("im_reconcile", *args, stdout=out)
        finally:
            for patcher in patchers:
                patcher.stop()
        return out.getvalue(), logs.output

    def _match(self, other=None):
        """建一对有效配对(默认 a-b)。"""
        return Match.objects.create(**Match.pair_kwargs(self.a, other or self.b))

    def _bind_bot(self, user, status=BotBinding.Status.ACTIVE):
        """给用户造一条 bot 绑定(含 bot 自己的账号),返回 ``BotBinding``。

        备注信息:
            与 ``bot/tests.py`` 的 ``_make_binding`` 同口径:bot 账号是真实 ``User`` 行,
            ``BotBinding`` **不建 ``Match``** —— 对账的配对真相必须认得这一条。
        """
        persona = BotPersona.objects.create(
            slug=f"xiaoman{user.pk}{status}", gender=BotPersona.Gender.FEMALE, age=25,
            occupations=["插画师"], avatar_pool=["xiaoman-1.webp"],
            tagline="一个愿意听你说话的树洞")
        instance = BotInstance.objects.create(
            user=User.objects.create_user(phone=f"bot-{user.pk}-{status}"),
            persona=persona, display_name=f"bot-{user.pk}-{status}",
            city="绍兴", occupation="插画师")
        return BotBinding.objects.create(user=user, instance=instance, status=status)

    def test_lost_delivery_is_healed(self):
        """丢投递自愈:不调任务直接跑对账,IM 侧被补到与 DB 一致。"""
        self._match()
        Block.objects.create(blocker=self.c, blocked=self.b)
        out, logs = self._run()
        self.assertEqual(self.im.pairs, {(self.a.id, self.b.id)})
        self.assertEqual(self.im.blacklist, {(self.c.id, self.b.id)})
        # 每个差异只算一次:先处理的那一方补好后,另一方的列举里就已经有了
        self.assertIn("配对 补 1", out)
        self.assertIn("黑名单 补 1", out)
        self.assertTrue(any("关系对账发现差异" in line for line in logs))

    def test_extra_relation_is_removed(self):
        """删多余:IM 有、DB 没有的配对与黑名单都要清掉。"""
        self.im.pairs.add((self.a.id, self.b.id))
        self.im.blacklist.add((self.a.id, self.b.id))
        out, _ = self._run()
        self.assertEqual(self.im.pairs, set())
        self.assertEqual(self.im.blacklist, set())
        self.assertIn("配对 补 0 / 删 1", out)
        self.assertIn("黑名单 补 0 / 删 1", out)

    def test_dry_run_only_reports(self):
        self.im.pairs.add((self.a.id, self.b.id))
        out, logs = self._run("--dry-run")
        self.assertEqual(self.im.pairs, {(self.a.id, self.b.id)})
        self.assertEqual(self.im.writes(), [])
        self.assertIn("对账(dry-run)", out)
        self.assertTrue(any("未写入" in line for line in logs))

    def test_only_limits_the_leg(self):
        self.im.blacklist.add((self.a.id, self.b.id))
        self._run("--only", "pairs")
        self.assertEqual(self.im.blacklist, {(self.a.id, self.b.id)})
        self._run("--only", "blacklist")
        self.assertEqual(self.im.blacklist, set())

    def test_unmatched_pair_keeps_bidirectional_blacklist(self):
        """解除配对留下的双向黑名单不是「多余项」:配对被删,黑名单反向补齐。"""
        match = self._match()
        Match.objects.filter(pk=match.pk).update(unmatched_at=timezone.now())
        self._run()
        self.assertEqual(self.im.pairs, set())
        self.assertEqual(self.im.blacklist, {(self.a.id, self.b.id), (self.b.id, self.a.id)})

    def test_second_run_writes_nothing(self):
        self._match()
        self._run()
        self.im.calls.clear()
        self._run()
        self.assertEqual(self.im.writes(), [])

    def test_list_failure_is_skipped_not_treated_as_empty(self):
        """列举失败只记失败数,不能当成「IM 侧什么都没有」去重推关系。"""
        self._match()
        with patch("im.client.pair_list", return_value=None), \
                patch("im.client.blacklist_list", return_value=None), \
                patch("im.client.pair_add") as add, \
                patch("im.client.black_list_add") as black_add:
            report = reconcile()
        self.assertEqual(report.failed, 6)          # 三个账号、两条腿各失败一次
        self.assertEqual(report.diffs, 0)           # 这一轮没算出差异,也就不会写
        add.assert_not_called()
        black_add.assert_not_called()


    def test_bot_binding_pair_is_kept(self):
        """bot 绑定出来的 im_pair 不是「IM 侧多余项」:active / paused 都该留着(评审 blocking)。

        备注信息:
            bot 绑定有意不建 ``Match``,只认 ``Match`` 的对账会把 AI 搭子的发送权限删掉
            (imserver 随后回 40302),所以这里连同 bot 账号自己那一侧一起断言。
        """
        binding = self._bind_bot(self.a)
        bot_id = binding.instance.user_id
        self.im.pairs.add((self.a.id, bot_id))
        out, _ = self._run()
        self.assertEqual(self.im.pairs, {(self.a.id, bot_id)})
        self.assertIn("配对 补 0 / 删 0", out)

        # paused 仍算「该有」:暂停只停主动消息,会话与发送权限保留
        BotBinding.objects.filter(pk=binding.pk).update(status=BotBinding.Status.PAUSED)
        self.im.calls.clear()
        self._run()
        self.assertEqual(self.im.pairs, {(self.a.id, bot_id)})
        self.assertEqual(self.im.writes(), [])

    def test_closed_bot_binding_pair_is_removed(self):
        """绑定置 closed 之后,对账要把残留的 im_pair 删掉(与 close_binding 同口径)。"""
        binding = self._bind_bot(self.a)
        bot_id = binding.instance.user_id
        self.im.pairs.add((self.a.id, bot_id))
        BotBinding.objects.filter(pk=binding.pk).update(status=BotBinding.Status.CLOSED)
        self._run()
        self.assertEqual(self.im.pairs, set())

    def test_bot_account_side_is_covered(self):
        """bot 账号也在遍历范围里:它那一侧漏掉的绑定会被补上(别用「排除 bot」绕过)。"""
        binding = self._bind_bot(self.a)
        bot_id = binding.instance.user_id
        out, _ = self._run()
        self.assertEqual(self.im.pairs, {(self.a.id, bot_id)})
        self.assertIn("配对 补 1", out)

    def test_im_sync_pair_keeps_bot_pair(self):
        """``im_sync_pair(user, bot)`` 在 active 绑定下必须加回配对,不能删。"""
        binding = self._bind_bot(self.a)
        bot_id = binding.instance.user_id
        with patch("im.client.pair_add", return_value=True) as add, \
                patch("im.client.pair_remove", return_value=True) as remove:
            im_sync_pair.run(self.a.id, bot_id)
        add.assert_called_once_with(self.a.im_user_id, f"u{bot_id}")
        remove.assert_not_called()


class ReconcileTaskTests(TestCase):
    """``reconcile_relations`` 任务与命令走同一个实现。"""

    def test_task_returns_report_dict(self):
        """任务与命令共用 ``im/reconcile.py::reconcile``,返回值是可 JSON 序列化的计数。"""
        user = User.objects.create_user(phone="13800138000")
        self.assertIsNotNone(user.id)
        fake = _FakeImRelations()
        patchers = fake.patchers()
        for patcher in patchers:
            patcher.start()
        try:
            with self.assertLogs("im.reconcile", level="INFO"):
                result = reconcile_relations.run(only="pairs")
        finally:
            for patcher in patchers:
                patcher.stop()
        self.assertEqual(set(result), {"accounts", "pair_missing", "pair_extra",
                                       "blacklist_missing", "blacklist_extra", "diffs",
                                       "failed", "dry_run"})
        self.assertEqual(result["accounts"], get_user_model().objects.count())
        self.assertTrue(result["dry_run"] is False)


@override_settings(
    TURN_URLS="stun:turn.test:3478,turn:turn.test:3478?transport=udp",
    TURN_SHARED_SECRET="s" * 32,
    TURN_CREDENTIAL_TTL_SECONDS=7200,
)
class TurnCredentialsApiTests(APITestCase):
    """``POST /im/call/turn_credentials``:签发内容、配置缺失 503、限流、不出网。"""

    url = "/api/v1/im/call/turn_credentials"

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(phone="13800138099")
        token = SessionRefreshToken.for_user(self.user).access_token
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_returns_turn_credentials(self):
        """200 返回 urls / username / credential / ttl,credential 由 HMAC-SHA1 现算。"""
        with patch("im.views.time.time", return_value=1720000000):
            resp = self.client.post(self.url)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        username = f"1720007200:{self.user.im_user_id}"
        expected = base64.b64encode(hmac.new(
            b"s" * 32, username.encode("utf-8"), hashlib.sha1).digest()).decode("ascii")
        self.assertEqual(data["urls"], ["stun:turn.test:3478",
                                        "turn:turn.test:3478?transport=udp"])
        self.assertEqual(data["username"], username)
        self.assertEqual(data["credential"], expected)
        self.assertEqual(data["ttl"], 7200)

    @override_settings(TURN_URLS=" stun:turn.test:3478 , , turn:turn.test:3478?transport=udp ")
    def test_urls_are_trimmed_and_order_preserved(self):
        """逗号分隔后的非空条目按原顺序返回,空白被去掉。"""
        with patch("im.views.time.time", return_value=1720000000):
            resp = self.client.post(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["urls"], ["stun:turn.test:3478",
                                               "turn:turn.test:3478?transport=udp"])

    def test_requires_auth(self):
        self.client.credentials()
        self.assertEqual(self.client.post(self.url).status_code, 401)

    def test_heavy_banned_user_is_forbidden(self):
        profile = get_profile(self.user)
        profile.status = ProfileStatus.BANNED_HEAVY
        profile.save(update_fields=["status"])
        self.assertEqual(self.client.post(self.url).status_code, 403)

    @override_settings(TURN_URLS="")
    def test_unavailable_when_urls_empty(self):
        resp = self.client.post(self.url)
        self.assertEqual(resp.status_code, 503)
        data = resp.json()
        self.assertEqual(data["code"], 50303)
        self.assertIn("request_id", data)
        self.assertNotIn("credential", data)

    @override_settings(TURN_SHARED_SECRET="")
    def test_unavailable_when_secret_empty(self):
        resp = self.client.post(self.url)
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["code"], 50303)
        self.assertIn("request_id", resp.json())

    @override_settings(TURN_URLS=" ,  , ")
    def test_unavailable_when_urls_only_whitespace(self):
        resp = self.client.post(self.url)
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["code"], 50303)
        self.assertIn("request_id", resp.json())

    def test_throttled_after_rate(self):
        """按用户限流:2/hour 时第 3 次返回 429。"""
        with patch.object(TurnCredentialThrottle, "THROTTLE_RATES",
                          {"turn_credentials": "2/hour"}):
            self.assertEqual(self.client.post(self.url).status_code, 200)
            self.assertEqual(self.client.post(self.url).status_code, 200)
            self.assertEqual(self.client.post(self.url).status_code, 429)

    def test_response_path_never_calls_network(self):
        """响应路径只做本地 HMAC:挡掉 requests / urllib 也必须 200。"""
        def _boom(*args, **kwargs):
            raise AssertionError("响应路径禁止第三方网络调用")
        with patch("requests.sessions.Session.request", side_effect=_boom), \
                patch("urllib.request.urlopen", side_effect=_boom):
            resp = self.client.post(self.url)
        self.assertEqual(resp.status_code, 200)
