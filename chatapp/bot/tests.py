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

import tempfile
from pathlib import Path

from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase

from accounts.models import User

from . import personas as persona_data
from .models import BotBinding, BotInstance, BotModelConfig, BotPersona, BotSession, BotTurn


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
