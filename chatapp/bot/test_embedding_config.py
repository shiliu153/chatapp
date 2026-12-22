"""``BotEmbeddingConfig`` 与向量检索配置的测试(用运营页保存 / 测试连接走一遍)。"""

import ipaddress
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase

from accounts.models import User

from .models import BotEmbeddingConfig

EMBED_HOST = "embed.example.com"
PUBLIC_IP = "47.120.53.113"


def _grant(user, codename="manage_model"):
    """给账号挂一个运营权限点并清掉 Django 的权限缓存。

    参数说明:
        user: 目标账号(``is_staff``)。
        codename: 权限点短名(默认 ``manage_model``)。

    返回参数:
        同一个账号对象。

    使用示例:
        ``self.staff = _grant(User.objects.create_user(phone=..., is_staff=True))``
    """
    from django.contrib.auth.models import Permission

    perm = Permission.objects.get(content_type__app_label="bot", codename=codename)
    user.user_permissions.add(perm)
    for attr in ("_perm_cache", "_user_perm_cache", "_group_perm_cache"):
        if hasattr(user, attr):
            delattr(user, attr)
    return user


def _public_dns(ip=PUBLIC_IP):
    """把出站守卫的 DNS 解析替换成固定地址(默认公网)。

    参数说明:
        ip: 让 ``resolve_host`` 返回的地址。

    返回参数:
        ``unittest.mock.patch`` 上下文管理器。

    使用示例:
        ``with _public_dns(): outbound.validate_base_url(...)``
    """
    return patch("bot.outbound.resolve_host",
                 side_effect=lambda host: [ipaddress.ip_address(ip)])


class BotEmbeddingConfigTests(TestCase):
    """运营页 /ops/bots/embedding/:密钥加密不回显、白名单 fail-closed、默认唯一与权限。"""

    def setUp(self):
        """建一个授权员工、一个普通账号与一份白名单配置。"""
        cache.clear()
        self.staff = _grant(User.objects.create_user(phone="13900000601", is_staff=True))
        self.mortal = User.objects.create_user(phone="13900000602")
        self.allow_ok = self.settings(
            BOT_SECRET_KEY="unit-test-secret-key-0123456789abcdef",
            BOT_EMBEDDING_ALLOWED_HOSTS=frozenset({EMBED_HOST}),
        )

    def _payload(self, **extra):
        """造一份保存表单的默认字段。"""
        data = {"base_url": f"https://{EMBED_HOST}/v1", "model": "bge-m3",
                "dimensions": "1024"}
        data.update(extra)
        return data

    def test_save_encrypts_key_and_never_echoes_plaintext(self):
        """保存后密钥是密文,任何可读表示与页面都不回显明文。"""
        self.client.force_login(self.staff)
        with self.allow_ok, _public_dns():
            resp = self.client.post("/ops/bots/embedding/save",
                                    self._payload(api_key="sk-plain-never-in-db"))
            self.assertEqual(resp.status_code, 302)
            config = BotEmbeddingConfig.objects.get(model="bge-m3")
            self.assertNotEqual(config.api_key_cipher, "sk-plain-never-in-db")
            self.assertNotIn("sk-plain-never-in-db", config.api_key_cipher)
            self.assertNotIn("sk-plain-never-in-db", str(config))
            self.assertEqual(config.decrypt_key(), "sk-plain-never-in-db")
            self.assertEqual(config.dimensions, 1024)
            self.assertTrue(config.is_default)
            page = self.client.get("/ops/bots/embedding/")
            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, "sk-plain-never-in-db")
            self.assertContains(page, EMBED_HOST)

    def test_allowlist_empty_is_fail_closed_in_production(self):
        """白名单为空 + 生产环境 ⇒ 保存 400,不落库。"""
        self.client.force_login(self.staff)
        with self.settings(BOT_EMBEDDING_ALLOWED_HOSTS=frozenset(),
                           BOT_LLM_ALLOWLIST_STRICT="", DEBUG=False, TESTING=False), \
                _public_dns():
            resp = self.client.post("/ops/bots/embedding/save", self._payload())
        self.assertEqual(resp.status_code, 400)
        self.assertContains(resp, "fail-closed", status_code=400)
        self.assertFalse(BotEmbeddingConfig.objects.exists())

    def test_private_or_http_base_url_is_rejected(self):
        """http:// 与解析到内网的地址都被拒(请求不发出去)。"""
        self.client.force_login(self.staff)
        with self.allow_ok, _public_dns():
            http_resp = self.client.post(
                "/ops/bots/embedding/save",
                self._payload(base_url=f"http://{EMBED_HOST}/v1"))
            self.assertEqual(http_resp.status_code, 400)
            self.assertFalse(BotEmbeddingConfig.objects.exists())
            loop_resp = self.client.post(
                "/ops/bots/embedding/save",
                self._payload(base_url="https://127.0.0.1/v1"))
            self.assertEqual(loop_resp.status_code, 400)
        with self.allow_ok, _public_dns("10.0.0.8"):
            private_resp = self.client.post("/ops/bots/embedding/save", self._payload())
        self.assertEqual(private_resp.status_code, 400)
        self.assertContains(private_resp, "非公网", status_code=400)
        self.assertFalse(BotEmbeddingConfig.objects.exists())

    def test_single_default_constraint_keeps_one_row(self):
        """设默认时把其它行清掉 —— 任何时候只有一条 is_default。"""
        self.client.force_login(self.staff)
        first = BotEmbeddingConfig.objects.create(
            base_url=f"https://{EMBED_HOST}/v1", model="m-a", is_default=True)
        second = BotEmbeddingConfig.objects.create(
            base_url=f"https://{EMBED_HOST}/v1", model="m-b")
        with self.allow_ok, _public_dns():
            resp = self.client.post(f"/ops/bots/embedding/{second.pk}/default")
            self.assertEqual(resp.status_code, 302)
            saved = self.client.post("/ops/bots/embedding/save",
                                     self._payload(model="m-c", is_default="1"))
            self.assertEqual(saved.status_code, 302)
        self.assertEqual(BotEmbeddingConfig.objects.filter(is_default=True).count(), 1)
        third = BotEmbeddingConfig.objects.get(model="m-c")
        self.assertTrue(third.is_default)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertFalse(first.is_default)
        self.assertFalse(second.is_default)

    def test_ops_permission_reuses_model_admin_policy(self):
        """没有 bot.manage_model 的账号保存被拒(403)并留下审计。"""
        self.client.force_login(self.mortal)
        resp = self.client.post("/ops/bots/embedding/save", self._payload())
        self.assertEqual(resp.status_code, 403)
        low = User.objects.create_user(phone="13900000603", is_staff=True)
        self.client.force_login(low)
        with self.assertLogs("ops.audit", level="WARNING") as logs:
            resp = self.client.post("/ops/bots/embedding/save", self._payload())
        self.assertEqual(resp.status_code, 403)
        logged = "\n".join(logs.output)
        self.assertIn("result=denied", logged)
        self.assertIn("bot.manage_model", logged)
        self.assertFalse(BotEmbeddingConfig.objects.exists())

    def test_test_connection_enqueues_probe_without_network(self):
        """「测试连接」只入队探针任务,响应路径不调 embedding。"""
        config = BotEmbeddingConfig.objects.create(
            base_url=f"https://{EMBED_HOST}/v1", model="bge-m3", is_default=True)
        self.client.force_login(self.staff)
        with self.allow_ok, _public_dns(), \
                patch("bot.ops_views.probe_embedding.delay") as delayed:
            resp = self.client.post(f"/ops/bots/embedding/{config.pk}/test")
        self.assertEqual(resp.status_code, 302)
        delayed.assert_called_once_with(config.pk)
