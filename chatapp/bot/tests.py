"""bot 应用的模型层与数据文件测试:默认值、幂等约束、人设 linter 与 bot_seed 幂等。

设计要点:
    1. 这里只钉**可机械判定**的东西(默认值、``unique`` 约束、可读表示、lint 规则、
       种子命令的幂等),「聊得好不好」不在这里;
    2. 「一个用户只有一个 active binding」在 MySQL 上**没有库约束兜底**,
       本文件用一个显式用例把这条事实固定下来,避免后来者以为库会拦;
    3. 种子用例用 ``self.settings(MEDIA_ROOT=临时目录)`` 兜住头像复制,不往仓库里写文件。

文件信息:
    文件名称          bot/tests.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:模型层与数据文件用例
"""

import json
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from django.core.cache import cache
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from notifications.internal import INTERNAL_PATH, signature_for
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import User
from config import error_codes
from users import presence

from . import crypto, personas as persona_data, services
from .models import BotBinding, BotInstance, BotModelConfig, BotPersona, BotSession, BotTurn
from .tasks import probe_llm


def _make_persona(slug="xiaoman"):
    """造一个最小可用的原型。"""
    return BotPersona.objects.create(
        slug=slug, gender=BotPersona.Gender.FEMALE, age=25,
        occupations=["插画师"], avatar_pool=["xiaoman-1.webp"],
        tagline="一个愿意听你说话的树洞",
    )


def _make_bot_user(phone):
    """造一个 bot 账号(``create_user`` 自带不可用密码,永不被登录)。"""
    return User.objects.create_user(phone=phone)


def _make_binding(user, persona, tag="a", **extra):
    """给某个用户与某个原型建立一条绑定。

    参数说明:
        user: 绑定 bot 的那个真实用户。
        persona: 原型模板。
        tag: 同一用例里要造多条绑定时用来区分 bot 账号(手机号唯一)。
        **extra: 透传给 ``BotBinding`` 的额外字段。

    返回参数:
        新建的 ``BotBinding``。

    备注信息:
        bot 账号的手机号用保留前缀 ``bot-`` + 原型代号 + 用户 id + 序号拼成,
        长度控制在 ``User.phone`` 的 20 字以内。
    """
    instance = BotInstance.objects.create(
        user=_make_bot_user(f"bot-{persona.slug}-{user.pk:04d}-{tag}"),
        persona=persona, display_name=f"{persona.slug}-{user.pk}-{tag}",
        city="绍兴", occupation="插画师",
    )
    return BotBinding.objects.create(user=user, instance=instance, **extra)


class BotBindingDefaultTests(TestCase):
    """绑定行的默认值:新建即 active、情绪值居中、两个开关都开。"""

    def test_defaults(self):
        """新绑定默认 active / mood=5 / 记忆与主动消息都开。"""
        user = User.objects.create_user(phone="13900000101")
        binding = _make_binding(user, _make_persona())
        self.assertEqual(binding.status, BotBinding.Status.ACTIVE)
        self.assertEqual(binding.mood, 5)
        self.assertFalse(binding.memory_opt_out)
        self.assertFalse(binding.proactive_opt_out)
        self.assertEqual(binding.risk_level, BotBinding.RiskLevel.NONE)
        self.assertIn("binding#", str(binding))


class BotTurnIdempotencyTests(TestCase):
    """同一首条消息只能对应一轮 —— 这是事件重投不会产生两轮的库层保证。"""

    def test_same_user_msg_id_rejected(self):
        """同一个 ``user_msg_id`` 第二次写入必须被唯一约束拒绝。"""
        user = User.objects.create_user(phone="13900000102")
        binding = _make_binding(user, _make_persona())
        session = BotSession.objects.create(binding=binding, seq=1)
        BotTurn.objects.create(
            binding=binding, session=session, user_msg_id=900001, user_text="在吗",
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BotTurn.objects.create(
                    binding=binding, session=session, user_msg_id=900001, user_text="在吗",
                )


class BotPartialConstraintTests(TestCase):
    """MySQL 不建条件唯一索引:库不会拦第二条 active 绑定,服务层必须自己挡。"""

    def test_second_active_binding_is_not_blocked_by_database(self):
        """两条 active 绑定能同时写入 —— 这条用例记录的是 MySQL 的真实行为。"""
        user = User.objects.create_user(phone="13900000103")
        persona = _make_persona()
        _make_binding(user, persona, tag="a")
        # 不抛异常就是预期:MySQL 的 supports_partial_indexes 为 False,
        # 条件唯一约束在 sqlmigrate 里只剩一行注释。
        _make_binding(user, persona, tag="b")
        self.assertEqual(BotBinding.objects.filter(user=user).count(), 2)

    def test_conditional_constraint_is_declared(self):
        """约束声明仍在模型上(换库自动生效),名字不能被人顺手删掉。"""
        names = {constraint.name for constraint in BotBinding._meta.constraints}
        self.assertIn("uniq_active_binding_per_user", names)


class BotModelConfigTests(TestCase):
    """模型配置:密钥默认空,可读表示里绝不出现密钥。"""

    def test_str_hides_cipher(self):
        """可读表示只含模型与地址,不含密文。"""
        config = BotModelConfig.objects.create(
            chat_base_url="https://wb.shiliu153.me/v1", chat_model="cn:hy4flash-free",
            chat_api_key_cipher="cipher-text-should-not-leak", is_default=True,
        )
        text = str(config)
        self.assertIn("cn:hy4flash-free", text)
        self.assertNotIn("cipher-text-should-not-leak", text)


class PersonaLintTests(TestCase):
    """人设 linter:出厂数据必须零问题,坏数据必须被逐条点名。"""

    def test_shipped_personas_pass_lint(self):
        """仓里这 16 份原型与数据文件整体合格。"""
        self.assertEqual(persona_data.lint_all(), [])

    def test_missing_field_is_reported(self):
        """少一个必填字段就报出来,不静默通过。"""
        data = persona_data.load_personas()[0]
        broken = {key: value for key, value in data.items() if key != "boundaries"}
        problems = persona_data.validate_persona(broken)
        self.assertTrue(any("boundaries" in item for item in problems))

    def test_too_few_examples_is_reported(self):
        """示例对话少于 2 组直接判坏数据。"""
        data = dict(persona_data.load_personas()[0])
        data["mes_example"] = [["用户：在吗", "小满：在"]]
        problems = persona_data.validate_persona(data)
        self.assertTrue(any("mes_example" in item for item in problems))

    def test_meta_terms_are_reported(self):
        """人设文本里出现自曝身份的词要拦下来。"""
        data = dict(persona_data.load_personas()[0])
        data["first_mes"] = ["我是一个语言模型"]
        problems = persona_data.validate_persona(data)
        self.assertTrue(any("自曝身份" in item for item in problems))

    def test_missing_avatar_file_is_reported(self):
        """头像文件不在 assets 下时当场报错(否则绑定那一刻拼出 404 地址)。"""
        data = dict(persona_data.load_personas()[0])
        data["avatar_pool"] = ["no-such-avatar.webp"]
        problems = persona_data.validate_persona(data)
        self.assertTrue(any("头像文件不存在" in item for item in problems))

    def test_city_neighbors_are_closed(self):
        """城市表的邻居必须都在表内(抽城市靠这条)。"""
        cities = persona_data.load_cities()
        for name, info in cities.items():
            for neighbor in info["neighbors"]:
                self.assertIn(neighbor, cities, f"{name} 的邻居 {neighbor} 不在表里")


class BotSeedCommandTests(TestCase):
    """bot_seed 幂等:同内容不升版本,内容变了才升版本并停用旧版本。"""

    def test_runs_twice_with_same_result(self):
        """连跑两遍:原型 16 个、版本都是 1、第二遍没有新增。"""
        with tempfile.TemporaryDirectory() as media_root, \
                self.settings(MEDIA_ROOT=media_root):
            call_command("bot_seed", verbosity=0)
            first = BotPersona.objects.count()
            call_command("bot_seed", verbosity=0)
            self.assertEqual(first, 16)
            self.assertEqual(BotPersona.objects.count(), 16)
            self.assertEqual(BotPersona.objects.filter(version=1).count(), 16)
            self.assertEqual(BotPersona.objects.filter(is_active=True).count(), 16)
            # 头像被复制到 MEDIA_ROOT/bot/avatars/
            copied = Path(media_root) / "bot" / "avatars"
            self.assertTrue(copied.is_dir())
            self.assertEqual(len(list(copied.glob("*.webp"))), 32)

    def test_content_change_creates_new_version(self):
        """库里内容与 JSON 不一致时升版本,并把旧版本置为不在用。"""
        with tempfile.TemporaryDirectory() as media_root, \
                self.settings(MEDIA_ROOT=media_root):
            call_command("bot_seed", "--slug", "xiaoman", verbosity=0)
            BotPersona.objects.filter(slug="xiaoman").update(tagline="旧的一句话")
            call_command("bot_seed", "--slug", "xiaoman", verbosity=0)
            rows = BotPersona.objects.filter(slug="xiaoman").order_by("version")
            self.assertEqual([row.version for row in rows], [1, 2])
            self.assertEqual([row.is_active for row in rows], [False, True])


class BotCryptoTests(TestCase):
    """模型密钥加解密:往返一致、缺密钥拒绝、掩码不泄漏明文。"""

    def test_roundtrip_and_mask(self):
        """加密能解回原文,掩码只给指纹不给字符。"""
        with self.settings(BOT_SECRET_KEY="unit-test-secret-key-0123456789abcdef"):
            cipher = crypto.encrypt_secret("sk-very-secret-value")
            self.assertNotIn("sk-very-secret-value", cipher)
            self.assertEqual(crypto.decrypt_secret(cipher), "sk-very-secret-value")
            mask = crypto.mask_secret(cipher)
            self.assertIn("指纹", mask)
            self.assertNotIn("sk-", mask)

    def test_missing_secret_key_is_refused(self):
        """没有 BOT_SECRET_KEY 时拒绝加密(不允许先存明文)。"""
        with self.settings(BOT_SECRET_KEY=""):
            with self.assertRaises(crypto.BotSecretKeyMissing):
                crypto.encrypt_secret("sk-anything")
            self.assertEqual(crypto.mask_secret("garbage"), "已配置(密文)")

    def test_empty_cipher_is_not_configured(self):
        """空密文表示「没配 key」,不产生一个解出空串的密文。"""
        with self.settings(BOT_SECRET_KEY="unit-test-secret-key-0123456789abcdef"):
            self.assertEqual(crypto.encrypt_secret(""), "")
            self.assertEqual(crypto.mask_secret(""), "未配置")

    def test_wrong_key_is_undecryptable(self):
        """换过密钥之后旧密文解不开,掩码明说不可解密。"""
        with self.settings(BOT_SECRET_KEY="first-secret-key-0123456789abcdef"):
            cipher = crypto.encrypt_secret("sk-rotate-me")
        with self.settings(BOT_SECRET_KEY="second-secret-key-0123456789abcde"):
            with self.assertRaises(crypto.BotSecretUndecryptable):
                crypto.decrypt_secret(cipher)
            self.assertIn("不可解密", crypto.mask_secret(cipher))


class BotProbeTests(TestCase):
    """探针与在线状态:连续 3 次失败才判死,在线集合跟着探针走。"""

    def setUp(self):
        cache.clear()

    def _make_config(self):
        """造一条默认模型配置(密钥是测试用明文的密文)。"""
        return BotModelConfig.objects.create(
            chat_base_url="https://wb.shiliu153.me/v1", chat_model="cn:hy4flash-free",
            chat_api_key_cipher=crypto.encrypt_secret("sk-unit-test"), is_default=True,
        )

    def test_probe_success_marks_available_and_online(self):
        """探针成功:llm:ok=1,在线集合里出现已绑定的 bot 账号。"""
        with self.settings(BOT_ENABLED=True, BOT_SECRET_KEY="unit-test-secret-key-0123456789abcdef"):
            config = self._make_config()
            user = User.objects.create_user(phone="13900000201")
            binding = _make_binding(user, _make_persona())
            services.rebuild_uids()
            with patch("bot.llm.probe", return_value=True):
                self.assertEqual(probe_llm(config.pk), "ok")
            self.assertTrue(services.llm_available(config))
            self.assertEqual(services.online_bot_ids(), {binding.instance.user_id})

    def test_three_consecutive_failures_mark_down(self):
        """一次失败不翻脸,连续 3 次才置不可用;之后在线集合为空。"""
        with self.settings(BOT_ENABLED=True, BOT_SECRET_KEY="unit-test-secret-key-0123456789abcdef"):
            config = self._make_config()
            user = User.objects.create_user(phone="13900000202")
            _make_binding(user, _make_persona())
            services.rebuild_uids()
            with patch("bot.llm.probe", return_value=True):
                probe_llm(config.pk)
            with patch("bot.llm.probe", return_value=False):
                self.assertEqual(probe_llm(config.pk), "ok")      # 第 1 次失败:仍可用
                self.assertEqual(probe_llm(config.pk), "ok")      # 第 2 次失败:仍可用
                self.assertEqual(probe_llm(config.pk), "down")    # 第 3 次失败:判死
            self.assertFalse(services.llm_available(config))
            self.assertEqual(services.online_bot_ids(), set())

    def test_disabled_config_is_not_available(self):
        """配置停用后即使探针成功也不算可用。"""
        with self.settings(BOT_ENABLED=True, BOT_SECRET_KEY="unit-test-secret-key-0123456789abcdef"):
            config = self._make_config()
            with patch("bot.llm.probe", return_value=True):
                probe_llm(config.pk)
            config.enabled = False
            config.save(update_fields=["enabled"])
            self.assertFalse(services.llm_available(config))

    def test_presence_overrides_bot_online(self):
        """get_presence 对 bot 覆盖 online,且 last_active_at 恒为 None。"""
        with self.settings(BOT_ENABLED=True, BOT_SECRET_KEY="unit-test-secret-key-0123456789abcdef"):
            config = self._make_config()
            user = User.objects.create_user(phone="13900000203")
            binding = _make_binding(user, _make_persona())
            services.rebuild_uids()
            with patch("bot.llm.probe", return_value=True):
                probe_llm(config.pk)
            bot_uid = binding.instance.user_id
            data = presence.get_presence([bot_uid, user.id])
            self.assertTrue(data[bot_uid]["online"])
            self.assertIsNone(data[bot_uid]["last_active_at"])
            self.assertFalse(data[user.id]["online"])


class BotOpsModelsViewTests(TestCase):
    """运维页 /ops/bots/models/:权限、保存加密、启停与设默认。"""

    def setUp(self):
        cache.clear()
        self.staff = User.objects.create_user(phone="13900000301", is_staff=True)
        self.mortal = User.objects.create_user(phone="13900000302")

    def test_non_staff_is_forbidden(self):
        """非运营账号访问 403。"""
        self.client.force_login(self.mortal)
        self.assertEqual(self.client.get("/ops/bots/models/").status_code, 403)

    def test_staff_sees_page(self):
        """运营账号能打开列表页。"""
        self.client.force_login(self.staff)
        resp = self.client.get("/ops/bots/models/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "模型配置")

    def test_save_encrypts_key(self):
        """保存时 key 以密文入库,页面不回显明文。"""
        self.client.force_login(self.staff)
        with self.settings(BOT_SECRET_KEY="unit-test-secret-key-0123456789abcdef"):
            resp = self.client.post("/ops/bots/models/save", {
                "base_url": "https://wb.shiliu153.me/v1", "model": "cn:hy4flash-free",
                "api_key": "sk-plain-never-in-db",
            })
            self.assertEqual(resp.status_code, 302)
            config = BotModelConfig.objects.get(chat_model="cn:hy4flash-free")
            self.assertNotIn("sk-plain-never-in-db", config.chat_api_key_cipher)
            self.assertEqual(crypto.decrypt_secret(config.chat_api_key_cipher),
                             "sk-plain-never-in-db")
        self.assertEqual(config.updated_by, self.staff)

    def test_default_is_unique(self):
        """设默认时把其他行清掉(库不拦,代码拦)。"""
        first = BotModelConfig.objects.create(chat_base_url="https://a", chat_model="m1",
                                              is_default=True)
        second = BotModelConfig.objects.create(chat_base_url="https://b", chat_model="m2")
        self.client.force_login(self.staff)
        self.client.post(f"/ops/bots/models/{second.pk}/default")
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertFalse(first.is_default)
        self.assertTrue(second.is_default)

    def test_toggle_and_test_enqueue(self):
        """停用即时生效;测试连接只入队,不在请求里调模型。"""
        config = BotModelConfig.objects.create(chat_base_url="https://a", chat_model="m1",
                                              is_default=True)
        self.client.force_login(self.staff)
        self.client.post(f"/ops/bots/models/{config.pk}/toggle")
        config.refresh_from_db()
        self.assertFalse(config.enabled)
        with patch("bot.ops_views.probe_llm.delay") as delayed:
            self.client.post(f"/ops/bots/models/{config.pk}/test")
        delayed.assert_called_once_with(config.pk)


def _persona_row(slug="xiaoman", gender="female", age=25, **extra):
    """直接建一条原型行(不跑 bot_seed,单测只关心选人与绑定)。"""
    payload = {
        "slug": slug, "version": 1, "gender": gender, "age": age,
        "occupations": ["插画师"], "avatar_pool": ["xiaoman-1.webp"],
        "tagline": "一个愿意听你说话的树洞", "personality": ["温和", "慢热"],
        "speech_style": {"length": "short", "particles": ["嗯"], "forbidden": ["作为AI"]},
        "scenario": "在交友软件上认识", "first_mes": ["嗨，今天过得怎么样？"],
        "mes_example": [["用户：今天被骂了", "小满：因为什么事啊"],
                        ["用户：不想说了", "小满：那就不说"]],
        "emotion_ladder": {"0-3": "平静"}, "boundaries": ["不评判用户的选择"],
        "anti_ai_rules": ["不复述用户原话"], "is_active": True,
    }
    payload.update(extra)
    return BotPersona.objects.create(**payload)


class BotRecommendedTests(APITestCase):
    """发现页推荐:预览稳定、「换一个」换人、性别过滤、无原型报 40303。"""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(phone="13900000401")

    def test_preview_is_stable_within_a_day(self):
        """同一天两次请求拿到同一个人(预览与绑定同源的基础)。"""
        _persona_row()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")
        first = self.client.get("/api/v1/bots/recommended").json()
        second = self.client.get("/api/v1/bots/recommended").json()
        self.assertFalse(first["bound"])
        self.assertEqual(first["preview"], second["preview"])

    def test_skip_moves_to_next_persona(self):
        """带 skip 时换成另一个原型。"""
        _persona_row("xiaoman")
        _persona_row("ali")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")
        first = self.client.get("/api/v1/bots/recommended").json()["preview"]["persona_slug"]
        other = self.client.get(f"/api/v1/bots/recommended?skip={first}").json()
        self.assertNotEqual(other["preview"]["persona_slug"], first)

    def test_gender_preference_filters_personas(self):
        """偏好只要男性时,不会推荐女性原型。"""
        from users.models import Preference, Profile

        _persona_row("xiaoman", gender="female", age=25)
        _persona_row("chenxu", gender="male", age=28)
        profile = Profile.objects.create(user=self.user, nickname="小明", gender="female")
        Preference.objects.create(profile=profile, target_gender="male", age_min=18, age_max=99)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")
        preview = self.client.get("/api/v1/bots/recommended").json()["preview"]
        self.assertEqual(preview["persona_slug"], "chenxu")

    def test_no_persona_returns_40303(self):
        """一个可用原型都没有时返回 403 + 40303。"""
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")
        resp = self.client.get("/api/v1/bots/recommended")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()["code"], error_codes.BOT_DISABLED)


class BotBindTests(APITestCase):
    """绑定全流程:实例化一致、幂等、IM 失败回滚、开关与解绑。"""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(phone="13900000501")
        _persona_row("xiaoman")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(self.user).access_token}")

    def test_bind_creates_everything(self):
        """绑定后:实例/绑定/会话都在,预览与绑定逐字段一致,bot:uids 里有它。"""
        with self.settings(BOT_ENABLED=True), \
                patch("bot.views.im_tasks.ensure_account_now", return_value=True), \
                patch("bot.views.im_tasks.pair_add_now", return_value=True), \
                patch("bot.views.open_binding.delay") as opened:
            preview = self.client.get("/api/v1/bots/recommended").json()["preview"]
            with self.captureOnCommitCallbacks(execute=True):
                resp = self.client.post("/api/v1/bots/bind",
                                        {"persona_slug": "xiaoman"}, format="json")
        self.assertEqual(resp.status_code, 201)
        data = resp.json()
        self.assertEqual(data["name"], preview["name"])
        self.assertEqual(data["city"], preview["city"])
        self.assertEqual(data["occupation"], preview["occupation"])
        binding = BotBinding.objects.get(user=self.user)
        self.assertEqual(binding.instance.display_name, preview["name"])
        self.assertTrue(BotSession.objects.filter(binding=binding, seq=1).exists())
        self.assertIn(binding.instance.user_id, services.bot_uids())
        opened.assert_called_once_with(binding.pk)

    def test_bind_is_idempotent(self):
        """重复绑定返回 200 与同一个实例,不会建第二个。"""
        with self.settings(BOT_ENABLED=True), \
                patch("bot.views.im_tasks.ensure_account_now", return_value=True), \
                patch("bot.views.im_tasks.pair_add_now", return_value=True), \
                patch("bot.views.open_binding.delay"):
            first = self.client.post("/api/v1/bots/bind",
                                     {"persona_slug": "xiaoman"}, format="json")
            second = self.client.post("/api/v1/bots/bind",
                                      {"persona_slug": "xiaoman"}, format="json")
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["user_id"], second.json()["user_id"])
        self.assertEqual(BotBinding.objects.filter(user=self.user).count(), 1)

    def test_unknown_slug_returns_40303(self):
        """原型不存在时 403 + 40303。"""
        with self.settings(BOT_ENABLED=True):
            resp = self.client.post("/api/v1/bots/bind", {"persona_slug": "nobody"}, format="json")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()["code"], error_codes.BOT_DISABLED)

    def test_im_failure_rolls_back(self):
        """IM 建号失败时整笔回滚:没有绑定、没有 bot 账号,返回 503。"""
        with self.settings(BOT_ENABLED=True), \
                patch("bot.views.im_tasks.ensure_account_now", return_value=False):
            resp = self.client.post("/api/v1/bots/bind",
                                    {"persona_slug": "xiaoman"}, format="json")
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(BotBinding.objects.filter(user=self.user).count(), 0)
        self.assertEqual(BotInstance.objects.count(), 0)

    def test_status_and_switches_and_unbind(self):
        """未绑定 40304;绑定后能改开关、能解绑,解绑后再查 40304。"""
        resp = self.client.get("/api/v1/bots/status")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()["code"], error_codes.BOT_NOT_BOUND)

        with self.settings(BOT_ENABLED=True), \
                patch("bot.views.im_tasks.ensure_account_now", return_value=True), \
                patch("bot.views.im_tasks.pair_add_now", return_value=True), \
                patch("bot.views.open_binding.delay"), \
                patch("bot.views.close_binding.delay"):
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post("/api/v1/bots/bind", {"persona_slug": "xiaoman"}, format="json")

            status = self.client.get("/api/v1/bots/status").json()
            self.assertTrue(status["bound"])
            self.assertFalse(status["reply_pending"])

            patched = self.client.patch("/api/v1/bots/binding",
                                        {"memory_enabled": False}, format="json")
            self.assertEqual(patched.status_code, 200)
            self.assertFalse(patched.json()["memory_enabled"])
            self.assertTrue(patched.json()["proactive_enabled"])

            with self.captureOnCommitCallbacks(execute=True):
                gone = self.client.delete("/api/v1/bots/bind?retire=1")
            self.assertEqual(gone.status_code, 204)
        self.assertEqual(self.client.get("/api/v1/bots/status").status_code, 403)
        self.assertIsNotNone(BotInstance.objects.get().retired_at)


INTERNAL_SECRET = "bot-internal-secret-32-bytes-minimum"


@override_settings(IM_SELF_INTERNAL_SECRET=INTERNAL_SECRET, BOT_ENABLED=True)
class BotInternalEventTests(TestCase):
    """内部事件分支:命中 bot 收件人只入队一轮;非 bot 仍走推送;验签失败仍 401。

    设计要点:
        1. 这里只钉``通知入口``的四件事(认收件人 / 去重 / 入列表 / 去抖排一轮),
           生成与发送在 ``BotTurnChainTests`` —— 分成两半是因为它们的失败面完全不同;
        2. 「非 bot 不受影响」必须真走一次推送路径:bot 分支在入口中间插了一段,
           把推送侧的 200 字预览或入队弄坏,只有这条用例会红;
        3. 验签发生在 bot 分支**之前**,所以坏签名一个消息都不该入列表。
    """

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(phone="13900000601")
        self.other = User.objects.create_user(phone="13900000602")
        self.binding = _make_binding(self.user, _persona_row())
        self.bot_user_id = self.binding.instance.user_id
        services.rebuild_uids()

    def _body(self, to_user_id=None, from_user_id=None, preview="在吗", msg_id="msg-1"):
        """构造一条 imserver 事件体。

        参数说明:
            to_user_id: 收件账号 id;默认 bot 账号(走 bot 分支)。
            from_user_id: 发件账号 id;默认就是这个真实用户。
            preview: 预览文本;非文本消息在 imserver 侧已被替换成占位符。
            msg_id: 消息 id,同时是幂等键。

        返回参数:
            JSON 字符串(紧凑分隔符,签名按原始 body 计算)。

        使用示例:
            ``body = self._body(preview="[图片]")``(本类各用例)
        """
        data = {
            "to_user_id": self.bot_user_id if to_user_id is None else to_user_id,
            "from_user_id": self.user.id if from_user_id is None else from_user_id,
            "from_nickname": "用户",
            "preview": preview,
            "msg_id": msg_id,
        }
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))

    def _post(self, body, signature=None):
        """按内部签名口径发一次事件。

        参数说明:
            body: 请求体字符串。
            signature: 直接指定签名(默认按真实密钥算)。

        返回参数:
            Django 测试客户端响应。

        使用示例:
            ``resp = self._post(self._body())``(本类各用例)
        """
        ts = str(int(time.time()))
        sig = signature if signature is not None else signature_for(ts, INTERNAL_PATH, body,
                                                                   INTERNAL_SECRET)
        return self.client.post(INTERNAL_PATH, data=body, content_type="application/json",
                                HTTP_X_IM_TIMESTAMP=ts, HTTP_X_IM_SIGNATURE=sig)

    def test_bot_event_is_enqueued_once(self):
        """命中 bot 收件人:202 + accepted,只排一轮,消息进了待处理列表。"""
        with patch("bot.internal.handle_turn.apply_async") as queued:
            resp = self._post(self._body())
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(resp.json()["bot"], "accepted")
        self.assertEqual(queued.call_count, 1)
        items = services.pop_pending(self.binding.pk)
        self.assertEqual([item["text"] for item in items], ["在吗"])

    def test_duplicate_event_is_ignored(self):
        """同一 msg_id 重投:第二次回 duplicate,不重复入列表、不重复排轮次。"""
        body = self._body(msg_id="msg-dup")
        with patch("bot.internal.handle_turn.apply_async") as queued:
            first = self._post(body)
            second = self._post(body)
        self.assertEqual(first.json()["bot"], "accepted")
        self.assertEqual(second.json()["bot"], "duplicate")
        self.assertEqual(queued.call_count, 1)
        self.assertEqual(len(services.pop_pending(self.binding.pk)), 1)

    def test_non_text_marker_is_tagged(self):
        """整条预览就是一个占位符时标记成 non_text(交给轮次决定兜底提示)。"""
        with patch("bot.internal.handle_turn.apply_async"):
            self._post(self._body(preview="[图片]"))
        items = services.pop_pending(self.binding.pk)
        self.assertEqual(items[0]["kind"], "non_text")

    def test_text_mentioning_image_still_counts_as_text(self):
        """正文里提到 [图片] 不算非文本 —— 否则一句正常的话会被当成图片。"""
        with patch("bot.internal.handle_turn.apply_async"):
            self._post(self._body(preview="他发了一张[图片]给我看"))
        items = services.pop_pending(self.binding.pk)
        self.assertEqual(items[0]["kind"], "text")

    def test_bot_preview_keeps_full_input(self):
        """bot 收件人拿到完整输入(放宽到 BOT_MAX_INPUT_CHARS),不被截到 200 字。"""
        long_text = "我很" + "难受" * 250          # 500 字,超过推送路径的 200 字上限
        with patch("bot.internal.handle_turn.apply_async"):
            self._post(self._body(preview=long_text))
        items = services.pop_pending(self.binding.pk)
        self.assertEqual(len(items[0]["text"]), len(long_text))

    def test_non_bot_recipient_still_pushes_with_200_chars(self):
        """非 bot 收件人照旧走推送路径,预览仍截到 200 字,且不碰 bot 的列表。"""
        long_text = "我很" + "难受" * 250
        body = self._body(to_user_id=self.user.id, from_user_id=self.other.id, preview=long_text)
        with patch("notifications.services.enqueue_message_push") as pushed:
            resp = self._post(body)
        self.assertEqual(resp.status_code, 202)
        self.assertNotIn("bot", resp.json())
        self.assertEqual(len(pushed.call_args.kwargs["preview"]), 200)
        self.assertEqual(services.pop_pending(self.binding.pk), [])

    def test_closed_binding_is_ignored(self):
        """绑定已结束时事件记为 ignored:不进列表、不排轮次。"""
        self.binding.status = BotBinding.Status.CLOSED
        self.binding.save(update_fields=["status"])
        with patch("bot.internal.handle_turn.apply_async") as queued:
            resp = self._post(self._body())
        self.assertEqual(resp.json()["bot"], "ignored")
        queued.assert_not_called()
        self.assertEqual(services.pop_pending(self.binding.pk), [])

    def test_bad_signature_is_rejected(self):
        """坏签名在 bot 分支之前就被挡下:401,一个消息都不入列表。"""
        with patch("bot.internal.handle_turn.apply_async") as queued:
            resp = self._post(self._body(), signature="deadbeef")
        self.assertEqual(resp.status_code, 401)
        queued.assert_not_called()
        self.assertEqual(services.pop_pending(self.binding.pk), [])
