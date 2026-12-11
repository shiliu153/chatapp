"""合规应用的测试:违规词、模型约束、封禁权限、审计、admin 钩子与举报/拉黑接口。

覆盖场景:
    - 违规词:去空格后仍能命中,正常文本与空文本放行;
    - 模型约束:拉黑对唯一、不能拉黑自己、举报默认待处理、审计记录动作;
    - 重封禁权限:业务接口全域 403,白名单只放行读自己的资料与标签池,
      轻封禁只挡滑卡;
    - 封禁审计:重封禁发通知并踢下线、轻封禁只发通知、解封发解封通知、
      非封禁状态变化不写审计;
    - admin 钩子:保存资料时记录审计、举报首次处理补处理人与时间且不重复通知、
      黑名单与审计页只读;
    - 举报接口:建待处理、重复幂等、处理后可再报、不能举报自己、非法类型、限流;
    - 拉黑接口:建行并同步 IM、重复拉黑不重复同步、列表带昵称头像、解除拉黑同步 IM;
    - 拉黑可见性:候选与配对双向剔除,解除后恢复。
"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APITestCase
from accounts.tokens import SessionRefreshToken

from discovery.models import Match
from users.models import Photo, PhotoStatus, Profile, ProfileStatus

from .models import BanAction, BanLog, Block, Report, ReportStatus, ReportType
from .services import log_ban_change
from .text_check import find_blocked_word

User = get_user_model()


class TextCheckTests(SimpleTestCase):
    """违规词匹配:去空白后仍能命中,正常与空文本放行。"""

    def test_detects_blocked_word_even_with_spaces(self):
        self.assertEqual(find_blocked_word("专业代 开发票"), "代开发票")

    def test_normal_text_passes(self):
        self.assertIsNone(find_blocked_word("喜欢音乐和旅行的设计师"))

    def test_empty_text_passes(self):
        self.assertIsNone(find_blocked_word(""))


class ModerationModelTests(TestCase):
    """合规模型约束:拉黑唯一且不能拉黑自己,举报默认待处理,审计记录动作。"""

    def setUp(self):
        self.a = User.objects.create_user(phone="13800138000")
        self.b = User.objects.create_user(phone="13900139000")

    def test_block_pair_is_unique(self):
        Block.objects.create(blocker=self.a, blocked=self.b)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Block.objects.create(blocker=self.a, blocked=self.b)

    def test_block_self_rejected_by_check_constraint(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Block.objects.create(blocker=self.a, blocked=self.a)

    def test_report_defaults_to_pending(self):
        report = Report.objects.create(reporter=self.a, target=self.b, type=ReportType.HARASSMENT)
        self.assertEqual(report.status, ReportStatus.PENDING)
        self.assertIsNone(report.handled_at)

    def test_ban_log_records_action(self):
        log = BanLog.objects.create(user=self.b, action=BanAction.BAN_HEAVY,
                                    reason="骚扰他人", operator=self.a)
        self.assertEqual(log.action, "ban_heavy")
        self.assertEqual(BanLog.objects.filter(user=self.b).count(), 1)

    def test_profile_has_ban_reason_field(self):
        profile = Profile.objects.create(user=self.b, ban_reason="违规")
        profile.refresh_from_db()
        self.assertEqual(profile.ban_reason, "违规")


class IsNotHeavyBannedTests(APITestCase):
    """重封禁 = 全业务 403;白名单(看自己资料/标签池)放行;轻封禁不受影响。"""

    def setUp(self):
        self.me = User.objects.create_user(phone="13800138000")
        Profile.objects.create(user=self.me, nickname="我", gender="male", birthday="2000-01-01",
                               city="上海", bio="你好", status=ProfileStatus.COMPLETE)
        Photo.objects.create(user=self.me, file="photos/x.png", status=PhotoStatus.APPROVED)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {SessionRefreshToken.for_user(self.me).access_token}")

    def _ban(self, status):
        """把当前用户资料直接改成指定状态,模拟已被封禁。

        参数说明:
            status: 目标 ``ProfileStatus`` 取值。

        返回参数:
            无返回值。

        使用示例:
            ``self._ban(ProfileStatus.BANNED_HEAVY)``(见 ``moderation/tests.py`` 的
            ``IsNotHeavyBannedTests.test_heavy_banned_blocked_across_business_endpoints``)

        备注信息:
            用 ``queryset.update`` 绕过 ``Profile.save``,因此不会触发 admin 的封禁审计钩子,
            适合只关心权限判定的用例。
        """
        Profile.objects.filter(user=self.me).update(status=status)

    def test_heavy_banned_blocked_across_business_endpoints(self):
        self._ban(ProfileStatus.BANNED_HEAVY)
        for method, url in [
            ("get", "/api/v1/discovery/candidates"),
            ("get", "/api/v1/matches"),
            ("post", "/api/v1/discovery/swipe"),
            ("post", "/api/v1/users/me/photos"),
            ("patch", "/api/v1/users/me/preference"),
        ]:
            resp = getattr(self.client, method)(url)
            self.assertEqual(resp.status_code, 403, msg=f"{method} {url} 应 403")
            self.assertEqual(resp.json()["message"], "账号已被封禁,如有疑问请联系客服")

    def test_heavy_banned_can_still_read_own_profile_and_tags(self):
        self._ban(ProfileStatus.BANNED_HEAVY)
        self.assertEqual(self.client.get("/api/v1/users/me").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/users/tags").status_code, 200)

    def test_heavy_banned_cannot_patch_own_profile(self):
        self._ban(ProfileStatus.BANNED_HEAVY)
        resp = self.client.patch("/api/v1/users/me", {"city": "北京"}, format="json")
        self.assertEqual(resp.status_code, 403)

    def test_light_banned_only_swipe_blocked(self):
        self._ban(ProfileStatus.BANNED_LIGHT)
        self.assertEqual(self.client.get("/api/v1/discovery/candidates").status_code, 200)
        # swipe 里先过序列化器再查封禁,所以要带合法 body
        resp = self.client.post("/api/v1/discovery/swipe",
                                {"target_user_id": 999999, "action": "like"}, format="json")
        self.assertEqual(resp.status_code, 403)

    def test_me_exposes_ban_reason(self):
        Profile.objects.filter(user=self.me).update(
            status=ProfileStatus.BANNED_HEAVY, ban_reason="骚扰他人")
        data = self.client.get("/api/v1/users/me").json()
        self.assertEqual(data["status"], "banned_heavy")
        self.assertEqual(data["ban_reason"], "骚扰他人")


class BanAuditServiceTests(TestCase):
    """封禁审计服务:跨封禁边界才写审计并入队对应通知。"""

    def setUp(self):
        self.operator = User.objects.create_superuser(phone="13700137000", password="pw")
        self.target = User.objects.create_user(phone="13900139000")

    def test_heavy_ban_enqueues_notice(self):
        with patch("im.tasks.ban_notice.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                log_ban_change(self.target, ProfileStatus.COMPLETE, ProfileStatus.BANNED_HEAVY,
                               "骚扰他人", self.operator)
        log = BanLog.objects.get(user=self.target)
        self.assertEqual(log.action, BanAction.BAN_HEAVY)
        self.assertEqual(log.reason, "骚扰他人")
        self.assertEqual(log.operator, self.operator)
        delay.assert_called_once_with(self.target.id, "heavy", "骚扰他人")

    def test_light_ban_enqueues_notice_without_kick(self):
        with patch("im.tasks.ban_notice.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                log_ban_change(self.target, ProfileStatus.COMPLETE, ProfileStatus.BANNED_LIGHT,
                               "轻度违规", self.operator)
        self.assertEqual(BanLog.objects.get(user=self.target).action, BanAction.BAN_LIGHT)
        delay.assert_called_once_with(self.target.id, "light", "轻度违规")

    def test_unban_enqueues_lifted_notice(self):
        with patch("im.tasks.ban_lifted.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                log_ban_change(self.target, ProfileStatus.BANNED_HEAVY, ProfileStatus.COMPLETE,
                               "申诉通过", self.operator)
        self.assertEqual(BanLog.objects.get(user=self.target).action, BanAction.UNBAN)
        delay.assert_called_once_with(self.target.id)

    def test_non_ban_transition_writes_nothing(self):
        with patch("im.tasks.ban_notice.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                log_ban_change(self.target, ProfileStatus.INCOMPLETE, ProfileStatus.COMPLETE,
                               "", self.operator)
        self.assertFalse(BanLog.objects.exists())
        delay.assert_not_called()


class ProfileAdminHookTests(TestCase):
    """admin 保存 Profile 的钩子:运营只填 状态+原因,审计自动落。"""

    def setUp(self):
        self.operator = User.objects.create_superuser(phone="13700137000", password="pw")
        self.target = User.objects.create_user(phone="13900139000")
        Profile.objects.get_or_create(user=self.target)

    def _save(self, status, reason):
        """模拟在 admin 里保存一次资料(封禁状态由参数指定)。

        参数说明:
            status: 目标 ``ProfileStatus`` 取值。
            reason: 封禁原因。

        返回参数:
            无返回值。

        使用示例:
            ``self._save(ProfileStatus.BANNED_HEAVY, "骚扰他人")``(见 ``moderation/tests.py`` 的
            ``ProfileAdminHookTests.test_heavy_ban_via_admin_writes_audit``)

        备注信息:
            用 ``RequestFactory`` 现造请求并挂上 ``self.operator`` 当操作人,直接调
            ``users.admin.ProfileAdmin.save_model``;两个 IM 任务(``ban_notice`` / ``ban_lifted``)
            在方法内被 patch 掉,用例只断言审计行。
        """
        from django.contrib import admin as django_admin
        from django.test import RequestFactory

        from users.admin import ProfileAdmin

        request = RequestFactory().post("/admin/")
        request.user = self.operator
        model_admin = ProfileAdmin(Profile, django_admin.site)
        obj = Profile.objects.get(user=self.target)
        obj.status = status
        obj.ban_reason = reason
        with patch("im.tasks.ban_notice.delay"), patch("im.tasks.ban_lifted.delay"):
            model_admin.save_model(request, obj, form=None, change=True)

    def test_heavy_ban_via_admin_writes_audit(self):
        self._save(ProfileStatus.BANNED_HEAVY, "骚扰他人")
        log = BanLog.objects.get(user=self.target)
        self.assertEqual(log.action, BanAction.BAN_HEAVY)
        self.assertEqual(log.operator, self.operator)

    def test_unban_via_admin_writes_audit(self):
        Profile.objects.filter(user=self.target).update(
            status=ProfileStatus.BANNED_HEAVY, ban_reason="骚扰他人")
        self._save(ProfileStatus.COMPLETE, "")
        self.assertEqual(BanLog.objects.get(user=self.target).action, BanAction.UNBAN)


class ReportAdminTests(TestCase):
    """举报 admin 钩子:首次处理补处理人与时间且只通知一次;只读页确实只读。"""

    def setUp(self):
        self.staff = User.objects.create_superuser(phone="13700137000", password="pw")
        self.reporter = User.objects.create_user(phone="13800138000")
        self.target = User.objects.create_user(phone="13900139000")
        self.report = Report.objects.create(reporter=self.reporter, target=self.target,
                                            type=ReportType.HARASSMENT, detail="发骚扰消息")

    def test_handling_report_fills_handler_and_time(self):
        from django.contrib import admin as django_admin
        from django.test import RequestFactory

        from .admin import ReportAdmin

        request = RequestFactory().post("/admin/")
        request.user = self.staff
        model_admin = ReportAdmin(Report, django_admin.site)
        obj = Report.objects.get(pk=self.report.pk)
        obj.status = ReportStatus.HANDLED
        obj.handled_note = "已警告"
        with patch("im.tasks.report_handled.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                model_admin.save_model(request, obj, form=None, change=True)
        obj.refresh_from_db()
        self.assertEqual(obj.handled_by, self.staff)
        self.assertIsNotNone(obj.handled_at)
        self.assertEqual(obj.handled_note, "已警告")
        delay.assert_called_once_with(self.reporter.id)

    def test_resaving_handled_report_does_not_notify_again(self):
        from django.contrib import admin as django_admin
        from django.test import RequestFactory

        from .admin import ReportAdmin

        request = RequestFactory().post("/admin/")
        request.user = self.staff
        model_admin = ReportAdmin(Report, django_admin.site)
        with patch("im.tasks.report_handled.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                first = Report.objects.get(pk=self.report.pk)
                first.status = ReportStatus.HANDLED
                model_admin.save_model(request, first, form=None, change=True)
                second = Report.objects.get(pk=self.report.pk)
                model_admin.save_model(request, second, form=None, change=True)
        self.assertEqual(delay.call_count, 1)

    def test_block_and_banlog_admins_are_readonly(self):
        from django.contrib import admin as django_admin
        from django.test import RequestFactory

        from .admin import BanLogAdmin, BlockAdmin

        request = RequestFactory().get("/admin/")
        request.user = self.staff
        for model, admin_cls in [(Block, BlockAdmin), (BanLog, BanLogAdmin)]:
            model_admin = admin_cls(model, django_admin.site)
            self.assertFalse(model_admin.has_add_permission(request))
            self.assertFalse(model_admin.has_change_permission(request))
            self.assertFalse(model_admin.has_delete_permission(request))


class ReportApiTests(APITestCase):
    """举报接口:建待处理、重复幂等、处理后可再报、拒绝自举报、非法类型与限流。"""

    URL = "/api/v1/reports"

    def setUp(self):
        cache.clear()               # 限流计数在缓存里,用例之间必须清
        self.addCleanup(cache.clear)
        self.me = User.objects.create_user(phone="13800138000")
        self.target = User.objects.create_user(phone="13900139000")
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {SessionRefreshToken.for_user(self.me).access_token}")

    def report(self, target_id=None, type_="harassment", detail=""):
        """提交一次举报。

        参数说明:
            target_id: 被举报人账号 id;``None`` 表示用 ``self.target``。
            type_: 举报类型。
            detail: 补充说明。

        返回参数:
            DRF 测试客户端的响应对象。

        使用示例:
            ``resp = self.report(detail="一直发骚扰消息")``(见 ``moderation/tests.py`` 的
            ``ReportApiTests.test_creates_pending_report``)

        备注信息:
            固定 POST 类属性 ``URL``(``/api/v1/reports``),``format="json"``;
            需要断言限流时先 ``cache.clear()``,计数存在缓存里。
        """
        return self.client.post(self.URL, {
            "target_user_id": self.target.id if target_id is None else target_id,
            "type": type_,
            "detail": detail,
        }, format="json")

    def test_creates_pending_report(self):
        resp = self.report(detail="一直发骚扰消息")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.json()["status"], "pending")
        report = Report.objects.get()
        self.assertEqual((report.reporter, report.target), (self.me, self.target))
        self.assertEqual(report.detail, "一直发骚扰消息")

    def test_duplicate_pending_report_is_idempotent(self):
        first = self.report()
        second = self.report(type_="fraud")
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["id"], first.json()["id"])
        self.assertEqual(Report.objects.count(), 1)

    def test_new_report_after_previous_handled(self):
        Report.objects.create(reporter=self.me, target=self.target, type="harassment",
                              status=ReportStatus.HANDLED)
        self.assertEqual(self.report().status_code, 201)
        self.assertEqual(Report.objects.count(), 2)

    def test_dedupe_key_blocks_duplicate_pending(self):
        """并发/重复提交同一对用户的待处理举报,唯一约束只放行一条(M12)。"""
        Report.objects.create(reporter=self.me, target=self.target, type="harassment")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Report.objects.create(reporter=self.me, target=self.target, type="fraud")

    def test_dedupe_key_is_cleared_when_handled(self):
        """处理完成后清空去重键,允许之后再次举报同一人。"""
        report = Report.objects.create(reporter=self.me, target=self.target, type="harassment")
        self.assertIsNotNone(report.dedupe_key)
        report.status = ReportStatus.HANDLED
        report.save(update_fields=["status"])
        report.refresh_from_db()
        self.assertIsNone(report.dedupe_key)

    def test_cannot_report_self(self):
        self.assertEqual(self.report(target_id=self.me.id).status_code, 400)

    def test_unknown_target_returns_404(self):
        self.assertEqual(self.report(target_id=999999).status_code, 404)

    def test_invalid_type_rejected(self):
        self.assertEqual(self.report(type_="spam").status_code, 400)

    def test_requires_auth(self):
        self.client.credentials()
        self.assertEqual(self.report().status_code, 401)

    def test_report_throttled(self):
        from .throttles import ReportThrottle

        other = User.objects.create_user(phone="13900139001")
        with patch.object(ReportThrottle, "rate", "2/day", create=True):
            self.assertEqual(self.report(target_id=other.id).status_code, 201)
            self.assertEqual(self.report().status_code, 201)
            self.assertEqual(self.report(type_="fraud").status_code, 429)


class BlockApiTests(APITestCase):
    """拉黑接口:建行并同步 IM、重复拉黑不重复同步、列表带昵称头像、解除拉黑同步 IM。"""

    URL = "/api/v1/blocks"

    def setUp(self):
        self.me = User.objects.create_user(phone="13800138000")
        self.target = User.objects.create_user(phone="13900139000")
        Profile.objects.create(user=self.target, nickname="小红", gender="female",
                               birthday="2000-01-01", city="上海", bio="你好",
                               status=ProfileStatus.COMPLETE)
        Photo.objects.create(user=self.target, file="photos/x.png", status=PhotoStatus.APPROVED)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {SessionRefreshToken.for_user(self.me).access_token}")

    def test_block_creates_row_and_syncs_im(self):
        with patch("im.tasks.im_sync_blacklist.delay") as blacklist, \
                patch("im.tasks.im_sync_pair.delay") as pair:
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client.post(self.URL, {"target_user_id": self.target.id}, format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertTrue(Block.objects.filter(blocker=self.me, blocked=self.target).exists())
        blacklist.assert_called_once_with(self.me.id, self.target.id)
        pair.assert_called_once_with(self.me.id, self.target.id)

    def test_duplicate_block_still_signals_im(self):
        """重复拉黑必须照发信号:IM 侧已经错掉时,再拉一次黑要能自愈(核心修复)。"""
        Block.objects.create(blocker=self.me, blocked=self.target)
        with patch("im.tasks.im_sync_blacklist.delay") as blacklist, \
                patch("im.tasks.im_sync_pair.delay") as pair:
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client.post(self.URL, {"target_user_id": self.target.id}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Block.objects.count(), 1)
        blacklist.assert_called_once_with(self.me.id, self.target.id)
        pair.assert_called_once_with(self.me.id, self.target.id)

    def test_cannot_block_self(self):
        resp = self.client.post(self.URL, {"target_user_id": self.me.id}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_unknown_target_returns_404(self):
        resp = self.client.post(self.URL, {"target_user_id": 999999}, format="json")
        self.assertEqual(resp.status_code, 404)

    def test_block_write_throttled(self):
        """拉黑写操作按用户限流,超限 429;读列表不计入(M7)。"""
        from .throttles import BlockThrottle

        cache.clear()
        with patch("im.tasks.im_sync_blacklist.delay"), \
                patch("im.tasks.im_sync_pair.delay"), \
                patch.object(BlockThrottle, "rate", "2/hour", create=True):
            self.assertEqual(self.client.post(
                self.URL, {"target_user_id": self.target.id}, format="json").status_code, 201)
            self.assertEqual(self.client.post(
                self.URL, {"target_user_id": self.target.id}, format="json").status_code, 200)
            self.assertEqual(self.client.post(
                self.URL, {"target_user_id": self.target.id}, format="json").status_code, 429)
            self.assertEqual(self.client.get(self.URL).status_code, 200)

    def test_list_shows_nickname_and_avatar(self):
        Block.objects.create(blocker=self.me, blocked=self.target)
        data = self.client.get(self.URL).json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["results"][0]["user_id"], self.target.id)
        self.assertEqual(data["results"][0]["nickname"], "小红")
        self.assertTrue(data["results"][0]["avatar_url"].startswith("http://testserver/media/"))

    def test_list_avatar_null_without_approved_photo(self):
        Photo.objects.update(status=PhotoStatus.PENDING)
        Block.objects.create(blocker=self.me, blocked=self.target)
        self.assertIsNone(self.client.get(self.URL).json()["results"][0]["avatar_url"])

    def test_unblock_removes_and_syncs_im(self):
        Block.objects.create(blocker=self.me, blocked=self.target)
        with patch("im.tasks.im_sync_blacklist.delay") as blacklist, \
                patch("im.tasks.im_sync_pair.delay") as pair:
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client.delete(f"{self.URL}/{self.target.id}")
        self.assertEqual(resp.status_code, 204)
        self.assertFalse(Block.objects.exists())
        blacklist.assert_called_once_with(self.me.id, self.target.id)
        pair.assert_called_once_with(self.me.id, self.target.id)

    def test_unblock_without_row_still_signals_im(self):
        """没有该条拉黑记录时也照发信号:IM 侧残留的黑名单要靠它收敛掉。"""
        with patch("im.tasks.im_sync_blacklist.delay") as blacklist, \
                patch("im.tasks.im_sync_pair.delay") as pair:
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client.delete(f"{self.URL}/{self.target.id}")
        self.assertEqual(resp.status_code, 204)
        blacklist.assert_called_once_with(self.me.id, self.target.id)
        pair.assert_called_once_with(self.me.id, self.target.id)

    def test_unblock_unknown_user_is_idempotent(self):
        with patch("im.tasks.im_sync_blacklist.delay") as blacklist:
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client.delete(f"{self.URL}/999999")
        self.assertEqual(resp.status_code, 204)
        blacklist.assert_not_called()

    def test_unblock_write_throttled(self):
        """解除拉黑按用户限流:超额度返回 429,且不再进入视图逻辑。"""
        from .throttles import UnblockThrottle

        cache.clear()
        Block.objects.create(blocker=self.me, blocked=self.target)
        with patch("im.tasks.im_sync_blacklist.delay") as delay, \
                patch("im.tasks.im_sync_pair.delay"), \
                patch.object(UnblockThrottle, "rate", "1/hour", create=True):
            with self.captureOnCommitCallbacks(execute=True):
                first = self.client.delete(f"{self.URL}/{self.target.id}")
            second = self.client.delete(f"{self.URL}/{self.target.id}")
        self.assertEqual(first.status_code, 204)
        self.assertEqual(second.status_code, 429)
        # 第二次在限流层就被拒,因此只有第一次真正入队了 IM 同步。
        delay.assert_called_once_with(self.me.id, self.target.id)

    def test_requires_auth(self):
        self.client.credentials()
        self.assertEqual(self.client.get(self.URL).status_code, 401)


class BlockVisibilityTests(APITestCase):
    """拉黑双向不可见:候选/配对统一过滤;已有 Match 记录不删(解除后恢复)。"""

    def setUp(self):
        self.me = self._make_user("13800138000")
        self.other = self._make_user("13900139000")
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {SessionRefreshToken.for_user(self.me).access_token}")

    def _make_user(self, phone):
        """造一个资料完善、带已过审照片的用户。

        参数说明:
            phone: 手机号,同时用作昵称。

        返回参数:
            新建的用户实例。

        使用示例:
            ``self.me = self._make_user("13800138000")``(见 ``moderation/tests.py`` 的
            ``BlockVisibilityTests.setUp``)

        备注信息:
            资料置为 ``ProfileStatus.COMPLETE`` 并附一张 ``PhotoStatus.APPROVED`` 照片,
            这样用户才会出现在候选池里,便于断言拉黑后的可见性。
        """
        user = User.objects.create_user(phone=phone)
        Profile.objects.create(user=user, nickname=phone, gender="female", birthday="2000-01-01",
                               city="上海", bio="你好", status=ProfileStatus.COMPLETE)
        Photo.objects.create(user=user, file="photos/x.png", status=PhotoStatus.APPROVED)
        return user

    def test_candidates_exclude_blocked_by_me(self):
        Block.objects.create(blocker=self.me, blocked=self.other)
        self.assertEqual(self.client.get("/api/v1/discovery/candidates").json(), [])

    def test_candidates_exclude_people_who_blocked_me(self):
        Block.objects.create(blocker=self.other, blocked=self.me)
        self.assertEqual(self.client.get("/api/v1/discovery/candidates").json(), [])

    def test_matches_exclude_blocked_pair(self):
        Match.objects.create(**Match.pair_kwargs(self.me, self.other))
        self.assertEqual(len(self.client.get("/api/v1/matches").json()["results"]), 1)
        Block.objects.create(blocker=self.other, blocked=self.me)
        self.assertEqual(self.client.get("/api/v1/matches").json()["results"], [])

    def test_removing_block_restores_visibility(self):
        Block.objects.create(blocker=self.me, blocked=self.other).delete()
        self.assertEqual(len(self.client.get("/api/v1/discovery/candidates").json()), 1)
