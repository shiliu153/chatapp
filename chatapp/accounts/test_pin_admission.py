"""准入凭证改成「每账号独立 PIN」的验收用例(报告 S1,P0)。

覆盖场景(对应工单 #739 的七条验收):
    1. 发码入口在 PIN 形态下不发码、不落 Redis 码、不占重发限流,响应形状不变;
    2. PIN 正确可登录、错误被拒(40002);连错到上限锁定,锁定期内正确 PIN 也拒,解锁后计数清零;
    3. 固定码迁移窗口**自动关闭**:名单里所有号码都有 PIN 之后 ``123456`` 对任何号码都不可登录,
       还没生成 PIN 的号码在窗口内仍可走旧路;
    4. 重置即失效:旧 PIN 立刻不可用,该账号 app 与 web 两端的已签发令牌下一次请求都 401
       (40101),并已入队 IM 撤销(带该账号 id);
    5. 明文不外泄:生成之后库里只有哈希、日志里搜不到明文;
    6. 审计:生成 / 重置 / 停用三条各留一条 ``PhoneAllowlistEvent``;
    7. 批量生成命令:``--dry-run`` 不写库,真跑导出一份一次性明文清单。

测试环境前提:``SMS_DEV_MODE=1`` 且名单为空时固定码窗口按「开」处理(见
``accounts.pins.fixed_code_window_open``),因此本文件里要验证窗口行为的用例都先往
``PhoneAllowlist`` 里放记录。

文件信息:
    文件名称          accounts/test_pin_admission.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-13        shiliu153          新建(报告 S1)
"""

import io
import os
import re
import shutil
import stat
import tempfile
from unittest.mock import patch

from django.contrib.auth.hashers import check_password
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from accounts import pins, sms_codes
from accounts.models import (PhoneAllowlist, PhoneAllowlistAction,
                             PhoneAllowlistEvent, User)

PHONE = "13900139000"
OTHER_PHONE = "13800138000"
SEED_PHONE = "13700137000"
FIXED_CODE = "123456"


def make_staff(phone="13700137001"):
    """造一个运营账号(``is_staff``),用于准入名单后台的写动作。

    参数说明:
        phone: 运营账号的手机号;缺省用本文件专用的一个号,避免和别处的夹具撞号。

    返回参数:
        ``User`` 实例,已设置可登录后台的密码。

    使用示例:
        ``staff = make_staff()``

    备注信息:
        ``create_user`` 不设密码,必须显式 ``set_password`` 才能 ``force_login``。
    """
    staff = User.objects.create_user(phone=phone, is_staff=True)
    staff.set_password("ops-pass-123")
    staff.save(update_fields=["password"])
    return staff


class PinTestBase(TestCase):
    """公共夹具:清缓存、造带 PIN 的名单行、发请求的快捷方法。"""

    def setUp(self):
        """清空缓存,避免上一轮的验证码、失败计数与名单快照串进用例。"""
        cache.clear()
        self.addCleanup(cache.clear)

    def entry_with_pin(self, phone=PHONE, pin="004217"):
        """造一条「已生成 PIN」的名单行。

        参数说明:
            phone: 手机号。
            pin: 已知的 6 位 PIN 明文(用例自己知道,便于断言)。

        返回参数:
            ``PhoneAllowlist`` 实例,``pin_hash`` 已写入。

        使用示例:
            ``entry = self.entry_with_pin()``

        备注信息:
            直接写哈希而不是走 ``pins.issue_pin``:这些用例要的是「已知 PIN」,
            走服务会再随机生成一个,断言就得从返回值里接。
        """
        return PhoneAllowlist.objects.create(
            phone=phone, pin_hash=pins.hash_pin(pin))

    def send(self, phone=PHONE):
        """调用发码入口。

        参数说明:
            phone: 手机号。

        返回参数:
            DRF 测试客户端的响应对象。

        使用示例:
            ``resp = self.send()``

        备注信息:
            不对响应做断言,状态码与响应体由调用方校验。
        """
        return self.client.post("/api/v1/auth/sms/send", {"phone": phone}, format="json")

    def devices(self, access_token):
        """带 access 令牌请求登录设备列表(用来验证令牌还有效 / 已失效)。

        参数说明:
            access_token: 待验证的 access 令牌。

        返回参数:
            DRF 测试客户端的响应对象;令牌已失效时是 401 + 40101。

        使用示例:
            ``resp = self.devices(access)``

        备注信息:
            走 ``/api/v1/devices`` 而不是别的接口:它需要认证、不写库、响应小,
            正好用来观察「会话版本被推进后旧令牌是否还有效」。
        """
        return self.client.get("/api/v1/devices",
                               HTTP_AUTHORIZATION=f"Bearer {access_token}")

    def verify(self, code, phone=PHONE, headers=None):
        """调用校验入口(登录)。

        参数说明:
            code: 提交的 6 位凭证(PIN 或固定码)。
            phone: 手机号。
            headers: 额外的请求头(如 ``{"HTTP_X_CLIENT": "web"}``)。

        返回参数:
            DRF 测试客户端的响应对象。

        使用示例:
            ``resp = self.verify("004217")``

        备注信息:
            ``headers`` 透传给 DRF 测试客户端,用于区分 app / web 两端。
        """
        return self.client.post("/api/v1/auth/sms/verify",
                                {"phone": phone, "code": code}, format="json",
                                **(headers or {}))


class PinSendTests(PinTestBase):
    """发码入口在 PIN 形态下的行为(验收 1)。"""

    def test_pin_mode_sends_nothing_and_takes_no_resend_slot(self):
        """有 PIN 的号码:回 ok,但不入队短信、不落 Redis 码、不占 60 秒重发间隔。"""
        self.entry_with_pin()
        with patch("notifications.tasks.send_sms_code.delay") as delay:
            first = self.send()
            second = self.send()      # 连点两次也不会被重发间隔挡住
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json(), {"status": "ok"})
        self.assertEqual(second.status_code, 200)
        delay.assert_not_called()
        self.assertIsNone(cache.get(f"sms:send:{PHONE}"))       # 没占重发限流
        self.assertIs(sms_codes.verify(PHONE, FIXED_CODE),      # 没落码
                      sms_codes.CodeResult.EXPIRED)

    def test_fixed_code_mode_still_issues_code(self):
        """迁移窗口内的号码(``pin_hash`` 为空)照旧发码,行为与改前一致。"""
        PhoneAllowlist.objects.create(phone=PHONE)
        with patch("notifications.tasks.send_sms_code.delay") as delay:
            resp = self.send()
        self.assertEqual(resp.status_code, 200)
        delay.assert_called_once()
        self.assertIs(sms_codes.verify(PHONE, FIXED_CODE), sms_codes.CodeResult.OK)

    @override_settings(SMS_DEV_MODE=False)
    def test_closed_window_without_pin_returns_400_40006(self):
        """没有 PIN 且窗口已关:发码入口 400 + 40006(重发与重试都没用)。"""
        PhoneAllowlist.objects.create(phone=PHONE)
        with patch("notifications.tasks.send_sms_code.delay") as delay:
            resp = self.send()
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["code"], 40006)
        delay.assert_not_called()

    def test_outsider_never_reaches_pin_logic(self):
        """名单外的号码仍在白名单闸门就被拦下,不占限流、不落码。"""
        self.entry_with_pin()
        resp = self.send(OTHER_PHONE)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()["code"], 40301)
        self.assertIsNone(cache.get(f"sms:send:{OTHER_PHONE}"))


class PinVerifyTests(PinTestBase):
    """校验入口:正确 / 错误 / 锁定 / 解锁(验收 2)与响应形状(验收 5)。"""

    def test_correct_pin_logs_in(self):
        """正确 PIN 签发令牌并建号。"""
        self.entry_with_pin()
        resp = self.verify("004217")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["is_new_user"])
        self.assertTrue(User.objects.filter(phone=PHONE).exists())

    def test_wrong_pin_rejected_and_no_account_created(self):
        """错误 PIN 回 40002,且不建号(知道号码不再等于拿到账号)。"""
        self.entry_with_pin()
        resp = self.verify("999999")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["code"], 40002)
        self.assertFalse(User.objects.filter(phone=PHONE).exists())

    def test_wrong_pin_message_is_pin_worded(self):
        """PIN 输错时 ``message`` 是 PIN 口径,不含「验证码」三个字(#800)。

        为什么断言在这层:App / Web 登录页把后端 ``message`` **原样展示**,页面里
        只叫 PIN、也没有「获取验证码」;文案一旦退回「验证码错误」,用户看到的字
        就跟页面口径打架。断言放在响应体上,别只靠 grep 源码。
        """
        self.entry_with_pin()
        resp = self.verify("999999")
        message = resp.json()["message"]
        self.assertEqual(message, "PIN 不正确,请重新输入")
        self.assertNotIn("验证码", message)
        # 形状不变:仍是 {code, message, request_id} 三段,没有多出字段
        self.assertEqual(set(resp.json()), {"code", "message", "request_id"})

    def test_wrong_fixed_code_message_same_wording(self):
        """迁移窗口内固定码输错看到的是同一条文案(同一个业务码一码一义)。"""
        PhoneAllowlist.objects.create(phone=PHONE)      # 名单内、但还没生成 PIN
        sms_codes.store(PHONE, FIXED_CODE)              # 窗口内该号码照旧发码
        resp = self.verify("000000")
        self.assertEqual(resp.json()["code"], 40002)
        self.assertNotIn("验证码", resp.json()["message"])

    def test_fixed_code_is_useless_once_pin_exists(self):
        """有 PIN 的号码用固定码登录被拒 —— 这就是本单的判据。"""
        self.entry_with_pin()
        resp = self.verify(FIXED_CODE)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["code"], 40002)

    def test_lock_after_max_attempts_blocks_correct_pin_too(self):
        """连错到上限即锁定,锁定期内**正确 PIN 也拒**,并带 ``Retry-After``。"""
        self.entry_with_pin()
        for _ in range(5 - 1):
            self.assertEqual(self.verify("999999").status_code, 400)
        locked = self.verify("999999")          # 第 5 次触发锁定
        self.assertEqual(locked.status_code, 429)
        self.assertEqual(locked.json()["code"], 42902)
        blocked = self.verify("004217")         # 锁定期内正确 PIN 也进不来
        self.assertEqual(blocked.status_code, 429)
        self.assertIsNotNone(blocked.headers.get("Retry-After"))

    def test_success_clears_failure_counter(self):
        """成功登录把连续错误计数清零:之前错几次不算数,不会因此更容易被锁。"""
        self.entry_with_pin()
        for _ in range(4):
            self.assertEqual(self.verify("999999").status_code, 400)
        self.assertEqual(self.verify("004217").status_code, 200)
        for _ in range(4):                      # 若计数没清零,这里第 1 次就该锁
            self.assertEqual(self.verify("999999").status_code, 400)

    def test_response_shape_unchanged(self):
        """成功响应仍是 ``SmsVerifyResult`` 那四个字段,形状与改前一致。"""
        self.entry_with_pin()
        data = self.verify("004217").json()
        self.assertEqual(set(data), {"access", "refresh", "is_new_user", "user_id"})

    @override_settings(SMS_DEV_MODE=False)
    def test_closed_window_without_pin_rejects_login(self):
        """没有 PIN 且窗口已关:校验入口同样 400 + 40006。"""
        PhoneAllowlist.objects.create(phone=PHONE)
        resp = self.verify(FIXED_CODE)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["code"], 40006)


class PinWindowTests(PinTestBase):
    """固定码迁移窗口自动关闭(验收 3 / 契约 §0.5.2)。"""

    def test_window_closes_once_every_number_has_a_pin(self):
        """名单里所有号码都有 PIN ⇒ 固定码对任何号码都不可登录。"""
        self.entry_with_pin()
        self.assertFalse(pins.fixed_code_window_open())
        resp = self.verify(FIXED_CODE)
        self.assertEqual(resp.json()["code"], 40002)

    def test_window_stays_open_for_unmigrated_number(self):
        """只要还有启用中且没生成 PIN 的号码,固定码对它仍然可用(迁移窗口)。"""
        self.entry_with_pin()
        PhoneAllowlist.objects.create(phone=OTHER_PHONE)
        self.assertTrue(pins.fixed_code_window_open())
        sms_codes.store(OTHER_PHONE, FIXED_CODE)     # 迁移窗口内该号码照旧发码
        resp = self.verify(FIXED_CODE, phone=OTHER_PHONE)
        self.assertEqual(resp.status_code, 200)
        # 同一时刻,已迁移的号码仍只认 PIN
        self.assertEqual(self.verify(FIXED_CODE).json()["code"], 40002)

    def test_disabled_unmigrated_number_does_not_hold_the_window_open(self):
        """停用的号码不算「窗口还开着」的理由:它本来就登不进来。"""
        self.entry_with_pin()
        PhoneAllowlist.objects.create(phone=OTHER_PHONE, is_active=False)
        self.assertFalse(pins.fixed_code_window_open())

    def test_window_closed_also_blocks_seed_only_number(self):
        """库内全部迁移后,只在 ``.env`` 种子里的号码也不能用固定码(最容易漏的一条)。"""
        self.entry_with_pin()
        with self.settings(SMS_PHONE_WHITELIST=frozenset({SEED_PHONE})):
            # 白名单闸门按种子放行,但凭证形态是「窗口已关 + 没有 PIN」
            resp = self.verify(FIXED_CODE, phone=SEED_PHONE)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["code"], 40006)

    @override_settings(SMS_DEV_MODE=False)
    def test_dev_mode_off_closes_window_even_with_unmigrated_entries(self):
        """``SMS_DEV_MODE=0`` 时本来就没有固定码这条路(窗口口径的第一条)。"""
        PhoneAllowlist.objects.create(phone=PHONE)
        self.assertFalse(pins.fixed_code_window_open())


class PinResetTests(PinTestBase):
    """重置即失效:旧 PIN 立刻不可用 + 全端令牌 401 + IM 撤销入队(验收 4)。"""

    def test_reset_invalidates_old_pin_immediately(self):
        """重置后旧 PIN 立刻被拒,新 PIN 可用 —— 不需要等任何过期时间。"""
        entry = self.entry_with_pin()
        self.assertEqual(self.verify("004217").status_code, 200)
        with patch("im.tasks.kick_all_devices.delay"):
            new_pin = pins.reset_pin(entry, None)
        self.assertNotEqual(new_pin, "004217")
        self.assertEqual(self.verify("004217").json()["code"], 40002)
        self.assertEqual(self.verify(new_pin).status_code, 200)

    def test_reset_revokes_both_client_types_and_kicks_im(self):
        """重置推进该账号**所有端**的会话版本并入队 IM 撤销:两端旧令牌都 401。"""
        entry = self.entry_with_pin()
        app_access = self.verify("004217").json()["access"]
        web_access = self.verify("004217", headers={"HTTP_X_CLIENT": "web"}).json()["access"]
        user = User.objects.get(phone=PHONE)
        self.assertEqual(self.devices(app_access).status_code, 200)

        with patch("im.tasks.kick_all_devices.delay") as kick:
            with self.captureOnCommitCallbacks(execute=True):
                pins.reset_pin(entry, None)

        kick.assert_called_once_with(user.id)     # 按账号 id 入队,任务体内自己查库
        for token in (app_access, web_access):
            resp = self.devices(token)
            self.assertEqual(resp.status_code, 401)
            self.assertEqual(resp.json()["code"], 40101)

    def test_issue_does_not_revoke_sessions(self):
        """首次生成 PIN 不动会话(它不是「凭证可能泄露」的响应动作)。"""
        PhoneAllowlist.objects.create(phone=PHONE)
        sms_codes.store(PHONE, FIXED_CODE)          # 迁移窗口内先按固定码发一次码
        self.assertEqual(self.verify(FIXED_CODE).status_code, 200)   # 先用固定码建号
        access = self.verify(FIXED_CODE).json()["access"]
        entry = PhoneAllowlist.objects.get(phone=PHONE)
        with patch("im.tasks.kick_all_devices.delay") as kick:
            with self.captureOnCommitCallbacks(execute=True):
                pins.issue_pin(entry, None)
        kick.assert_not_called()
        self.assertEqual(self.devices(access).status_code, 200)


class PinSecretTests(PinTestBase):
    """明文只在生成那一刻存在(验收 6)。"""

    def test_only_hash_is_stored_and_plaintext_never_logged(self):
        """生成之后库里只有哈希;日志里搜不到明文。"""
        entry = PhoneAllowlist.objects.create(phone=PHONE)
        with self.assertLogs(level="INFO") as captured:
            pin = pins.issue_pin(entry, None)
        entry.refresh_from_db()
        self.assertNotEqual(entry.pin_hash, pin)
        self.assertNotIn(pin, entry.pin_hash)
        self.assertTrue(check_password(pin, entry.pin_hash))
        self.assertNotIn(pin, "\n".join(captured.output))

    def test_pin_events_carry_no_plaintext(self):
        """流水只记「谁在什么时候发了凭证」,备注里不含 PIN。"""
        entry = PhoneAllowlist.objects.create(phone=PHONE)
        pin = pins.issue_pin(entry, None)
        event = PhoneAllowlistEvent.objects.get(phone=PHONE)
        self.assertEqual(event.action, PhoneAllowlistAction.PIN_ISSUE)
        self.assertNotIn(pin, event.note)


class PinOpsPageTests(PinTestBase):
    """``/ops/allowlist/`` 的生成 / 重置 / 停用与一次性明文(验收 6、7)。"""

    PIN_RE = re.compile(r'ops-pin-code">(\d{6})<')

    def setUp(self):
        """登录运营账号,并清缓存(名单快照与失败的 PIN 计数)。"""
        super().setUp()
        self.staff = make_staff()
        self.client.force_login(self.staff)

    def shown_pin(self, response):
        """从后台片段里取出那串一次性明文。

        参数说明:
            response: DRF / Django 测试客户端的响应。

        返回参数:
            HTML 里 ``ops-pin-code`` 元素内的 6 位数字;没有则抛 ``AssertionError``。

        使用示例:
            ``pin = self.shown_pin(resp)``

        备注信息:
            明文只在这一次响应里出现,所以只能从 HTML 抓 —— 这也是断言「页面真的显示了
            一次」的唯一可靠方式。
        """
        match = self.PIN_RE.search(response.content.decode())
        self.assertIsNotNone(match, "页面里没有出现一次性明文块")
        return match.group(1)

    def test_issue_shows_plaintext_once_and_records_event(self):
        """生成 PIN:页面显示一次明文、库里只有哈希、留一条 ``pin_issue`` 流水。"""
        entry = PhoneAllowlist.objects.create(phone=PHONE)
        resp = self.client.post(f"/ops/allowlist/{entry.id}/pin")
        self.assertEqual(resp.status_code, 200)
        pin = self.shown_pin(resp)
        entry.refresh_from_db()
        self.assertTrue(check_password(pin, entry.pin_hash))
        self.assertEqual(entry.pin_set_by, self.staff)
        event = PhoneAllowlistEvent.objects.get(phone=PHONE)
        self.assertEqual(event.action, PhoneAllowlistAction.PIN_ISSUE)
        self.assertEqual(event.operator, self.staff)
        # 再刷新一次列表页:明文不会再出现(上下文只在生成那一次响应里)
        self.assertNotIn(pin, self.client.get("/ops/allowlist/").content.decode())

    def test_reset_rotates_and_shows_plaintext(self):
        """重置 PIN:旧 PIN 立刻失效,新 PIN 显示一次,流水是 ``pin_reset``。"""
        entry = self.entry_with_pin()
        with patch("im.tasks.kick_all_devices.delay"):
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client.post(f"/ops/allowlist/{entry.id}/pin/reset")
        self.assertEqual(resp.status_code, 200)
        pin = self.shown_pin(resp)
        entry.refresh_from_db()
        self.assertTrue(check_password(pin, entry.pin_hash))
        self.assertFalse(check_password("004217", entry.pin_hash))
        self.assertEqual(
            PhoneAllowlistEvent.objects.filter(phone=PHONE).latest("id").action,
            PhoneAllowlistAction.PIN_RESET)

    def test_issue_on_pinned_entry_is_rejected_with_hint(self):
        """已有 PIN 的号码点「生成」会被拒(重置才会连带踢会话,不能静默等同)。"""
        entry = self.entry_with_pin()
        resp = self.client.post(f"/ops/allowlist/{entry.id}/pin")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "请用重置")
        self.assertEqual(PhoneAllowlistEvent.objects.filter(phone=PHONE).count(), 0)

    def test_three_actions_each_leave_one_event(self):
        """生成 / 重置 / 停用三条动作各留一条流水(验收 6)。"""
        entry = PhoneAllowlist.objects.create(phone=PHONE)
        self.client.post(f"/ops/allowlist/{entry.id}/pin")
        with patch("im.tasks.kick_all_devices.delay"):
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(f"/ops/allowlist/{entry.id}/pin/reset")
        self.client.post(f"/ops/allowlist/{entry.id}/toggle")
        actions = list(PhoneAllowlistEvent.objects.filter(phone=PHONE)
                       .order_by("id").values_list("action", flat=True))
        self.assertEqual(actions, [PhoneAllowlistAction.PIN_ISSUE,
                                   PhoneAllowlistAction.PIN_RESET,
                                   PhoneAllowlistAction.DISABLE])

    def test_page_warns_while_window_is_open(self):
        """还有没生成 PIN 的号码时,页面显眼地提示固定码仍可用。"""
        PhoneAllowlist.objects.create(phone=PHONE)
        self.assertContains(self.client.get("/ops/allowlist/"), "迁移窗口")

    def test_non_staff_cannot_touch_pins(self):
        """非运营账号不能生成 PIN(与加号 / 启停同一道门)。"""
        entry = PhoneAllowlist.objects.create(phone=PHONE)
        self.client.force_login(User.objects.create_user(phone=OTHER_PHONE))
        self.assertEqual(self.client.post(f"/ops/allowlist/{entry.id}/pin").status_code, 403)
        entry.refresh_from_db()
        self.assertEqual(entry.pin_hash, "")


class PinCommandTests(PinTestBase):
    """``manage.py allowlist_pins_issue``(验收 7)。"""

    def run_command(self, *args):
        """跑命令并把 stdout 抓下来。

        参数说明:
            *args: 传给命令的参数(如 ``"--dry-run"``)。

        返回参数:
            命令的标准输出文本。

        使用示例:
            ``out = self.run_command("--dry-run")``

        备注信息:
            用 ``call_command`` 而不是起子进程:命令写的是 ``self.stdout``,
            测试里换成 ``StringIO`` 就能拿到那份一次性明文。
        """
        stdout = io.StringIO()
        call_command("allowlist_pins_issue", *args, stdout=stdout)
        return stdout.getvalue()

    def test_dry_run_writes_nothing(self):
        """``--dry-run`` 只报规模:不生成、不写库、不输出明文。"""
        PhoneAllowlist.objects.create(phone=PHONE)
        out = self.run_command("--dry-run")
        self.assertIn("还没有 PIN 1 个", out)
        self.assertIn("--dry-run", out)
        entry = PhoneAllowlist.objects.get(phone=PHONE)
        self.assertEqual(entry.pin_hash, "")
        self.assertFalse(PhoneAllowlistEvent.objects.exists())

    def test_generates_for_every_unmigrated_number_and_prints_once(self):
        """真跑:每个没 PIN 的号码都生成,明文逐行打出来(号码与 PIN 一一对应)。"""
        PhoneAllowlist.objects.create(phone=PHONE)
        PhoneAllowlist.objects.create(phone=OTHER_PHONE, is_active=False)
        out = self.run_command()
        rows = {}
        for line in out.splitlines():
            if "\t" in line and not line.startswith("#"):
                phone, pin = line.split("\t")
                rows[phone] = pin
        self.assertEqual(set(rows), {PHONE, OTHER_PHONE})
        for phone, pin in rows.items():
            entry = PhoneAllowlist.objects.get(phone=phone)
            self.assertTrue(check_password(pin, entry.pin_hash))
            self.assertIsNone(entry.pin_set_by)         # 命令没有操作人
        self.assertEqual(
            PhoneAllowlistEvent.objects.filter(
                action=PhoneAllowlistAction.PIN_ISSUE).count(), 2)

    def test_second_run_is_noop(self):
        """幂等:已有 PIN 的号码跳过,不会换掉别人的凭证。"""
        PhoneAllowlist.objects.create(phone=PHONE)
        self.run_command()
        before = PhoneAllowlist.objects.get(phone=PHONE).pin_hash
        out = self.run_command()
        self.assertIn("没有需要生成 PIN 的号码", out)
        self.assertEqual(PhoneAllowlist.objects.get(phone=PHONE).pin_hash, before)

    def test_output_file_is_private_and_not_printed(self):
        """``--output`` 写 0600 文件,stdout 里不出现明文。"""
        PhoneAllowlist.objects.create(phone=PHONE)
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        path = os.path.join(directory, "pins.txt")
        out = self.run_command("--output", path)
        entry = PhoneAllowlist.objects.get(phone=PHONE)
        with open(path, encoding="utf-8") as handle:
            content = handle.read()
        match = re.search(rf"^{PHONE}\t(\d{{6}})$", content, re.MULTILINE)
        self.assertIsNotNone(match)
        self.assertTrue(check_password(match.group(1), entry.pin_hash))
        self.assertNotIn(match.group(1), out)       # 明文没有同时打到 stdout
        mode = stat.S_IMODE(os.stat(path).st_mode)
        self.assertEqual(mode, 0o600)

    def test_refuses_to_overwrite_existing_list(self):
        """目标文件已存在就停下 —— 不覆盖上一份可能还没交付的清单。"""
        PhoneAllowlist.objects.create(phone=PHONE)
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        path = os.path.join(directory, "pins.txt")
        with open(path, "w", encoding="utf-8"):
            pass
        with self.assertRaises(CommandError):
            self.run_command("--output", path)
        self.assertEqual(PhoneAllowlist.objects.get(phone=PHONE).pin_hash, "")
