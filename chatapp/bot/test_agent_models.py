"""LangChain 模型 / embedding 工厂与出站守卫的测试(不访问网络与真实模型)。"""

import ipaddress
from unittest.mock import patch

import httpx
from django.test import TestCase

from . import crypto, outbound
from .agent import models as agent_models
from .agent import retrievers
from .agent.models import (GuardedTransport, OutboundGuardError, build_chat_model,
                           build_embeddings, guarded_httpx_client, probe_chat_model,
                           verify_native_tools)
from .models import BotEmbeddingConfig, BotModelConfig

HOST = "api.example.com"
EMBED_HOST = "embed.example.com"
PUBLIC_IP = "47.120.53.113"


def _public_dns(ip=PUBLIC_IP):
    """把出站守卫的 DNS 解析替换成固定地址。

    参数说明:
        ip: 让 ``resolve_host`` 返回的地址。

    返回参数:
        ``unittest.mock.patch`` 上下文管理器。
    """
    return patch("bot.outbound.resolve_host",
                 side_effect=lambda host: [ipaddress.ip_address(ip)])


class OutboundGuardTests(TestCase):
    """出站守卫的泛化:白名单按用途传入、空名单生产 fail-closed、内网与 http 被拒。"""

    def test_allowlist_empty_is_fail_closed_in_production(self):
        """生产环境白名单为空:保存与请求都被拒(REASON_ALLOWLIST_EMPTY)。"""
        with self.settings(DEBUG=False, TESTING=False, BOT_LLM_ALLOWLIST_STRICT=""), \
                _public_dns():
            with self.assertRaises(outbound.OutboundRejected) as ctx:
                outbound.validate_base_url(f"https://{HOST}/v1")
            self.assertEqual(ctx.exception.reason, outbound.REASON_ALLOWLIST_EMPTY)
            with self.assertRaises(outbound.OutboundRejected):
                outbound.validate_base_url(
                    f"https://{EMBED_HOST}/v1",
                    allowed_hosts=outbound.parse_hosts(""),
                    env_name="BOT_EMBEDDING_ALLOWED_HOSTS")

    def test_private_loopback_metadata_and_http_are_rejected(self):
        """解析到内网 / 回环 / 元数据地址与 http:// 一律拒绝。"""
        hosts = frozenset({HOST, "internal.example.com", "metadata.example.com"})
        with _public_dns():
            for url in ("http://" + HOST + "/v1",):
                with self.assertRaises(outbound.OutboundRejected) as ctx:
                    outbound.validate_base_url(url, allowed_hosts=hosts)
                self.assertEqual(ctx.exception.reason, outbound.REASON_SCHEME)
        for ip in ("127.0.0.1", "10.0.0.8", "169.254.169.254", "100.100.100.200"):
            with _public_dns(ip):
                with self.assertRaises(outbound.OutboundRejected) as ctx:
                    outbound.validate_base_url(f"https://{HOST}/v1", allowed_hosts=hosts)
                self.assertEqual(ctx.exception.reason, outbound.REASON_NOT_PUBLIC, ip)

    def test_host_not_in_allowlist_is_rejected(self):
        """主机不在该用途自己的白名单里被拒,提示里带环境变量名。"""
        with _public_dns():
            with self.assertRaises(outbound.OutboundRejected) as ctx:
                outbound.validate_base_url(
                    f"https://{EMBED_HOST}/v1",
                    allowed_hosts=frozenset({HOST}),
                    env_name="BOT_EMBEDDING_ALLOWED_HOSTS")
        self.assertEqual(ctx.exception.reason, outbound.REASON_NOT_ALLOWED)
        self.assertIn("BOT_EMBEDDING_ALLOWED_HOSTS", ctx.exception.message)

    def test_default_allowlist_keeps_old_behaviour(self):
        """不传 allowed_hosts 时仍按 BOT_LLM_ALLOWED_HOSTS 判定(旧调用兼容)。"""
        with self.settings(BOT_LLM_ALLOWED_HOSTS=frozenset({HOST})), _public_dns():
            self.assertEqual(outbound.validate_base_url(f"https://{HOST}/v1"), HOST)
            with self.assertRaises(outbound.OutboundRejected):
                outbound.validate_base_url(f"https://{EMBED_HOST}/v1")

    def test_transport_blocks_unlisted_host_and_redirects(self):
        """GuardedTransport:未授权主机不发请求;3xx 响应判重定向失败。"""
        seen = []

        def handler(request):
            """记录真正发出去的请求。"""
            seen.append(str(request.url))
            return httpx.Response(302, headers={"Location": "https://evil.example.net/"})

        transport = httpx.MockTransport(handler)
        client = guarded_httpx_client(frozenset({HOST}), 5.0, transport=transport)
        self.assertFalse(client.follow_redirects)
        with _public_dns():
            with self.assertRaises(OutboundGuardError):
                client.get(f"https://{EMBED_HOST}/v1/models")
            self.assertEqual(seen, [])
            with self.assertRaises(OutboundGuardError) as ctx:
                client.get(f"https://{HOST}/v1/models")
        self.assertEqual(ctx.exception.reason, outbound.REASON_REDIRECT)
        self.assertEqual(seen, [f"https://{HOST}/v1/models"])

    def test_authorization_header_only_sent_to_allowed_host(self):
        """带 Authorization 的请求只发往白名单主机;被拒的那次没有真正发出。"""
        captured = []

        def handler(request):
            """捕获请求头并返回 200。"""
            captured.append((str(request.url), request.headers.get("authorization")))
            return httpx.Response(200, json={"ok": True})

        client = guarded_httpx_client(frozenset({HOST}), 5.0,
                                      transport=httpx.MockTransport(handler))
        with _public_dns():
            with self.assertRaises(OutboundGuardError):
                client.get(f"https://{EMBED_HOST}/v1/models",
                           headers={"Authorization": "Bearer sk-secret"})
            self.assertEqual(captured, [])
            client.get(f"https://{HOST}/v1/models", headers={"Authorization": "Bearer sk-secret"})
        self.assertEqual(captured, [(f"https://{HOST}/v1/models", "Bearer sk-secret")])

    def test_transport_blocks_in_production_when_allowlist_empty(self):
        """生产环境白名单为空时,transport 直接拒绝(请求不会发出去)。"""
        transport = GuardedTransport(frozenset(), env_name="BOT_LLM_ALLOWED_HOSTS",
                                     transport=httpx.MockTransport(
                                         lambda request: httpx.Response(200)))
        request = httpx.Request("GET", f"https://{HOST}/v1/models")
        with self.settings(DEBUG=False, TESTING=False, BOT_LLM_ALLOWLIST_STRICT=""), \
                _public_dns():
            with self.assertRaises(OutboundGuardError) as ctx:
                transport.handle_request(request)
        self.assertEqual(ctx.exception.reason, outbound.REASON_ALLOWLIST_EMPTY)


class BuildChatModelTests(TestCase):
    """build_chat_model:参数来自配置与预算,密钥解密后传入且不泄露。"""

    def setUp(self):
        """造一条模型配置(密钥密文)与测试用的白名单。"""
        self.secret = "unit-test-secret-key-0123456789abcdef"
        with self.settings(BOT_SECRET_KEY=self.secret):
            cipher = crypto.encrypt_secret("sk-plain-secret")
        self.config = BotModelConfig.objects.create(
            chat_base_url=f"https://{HOST}/v1", chat_model="m1",
            temperature=0.4, max_output_tokens=321,
            chat_api_key_cipher=cipher,
        )
        self.settings_ctx = self.settings(BOT_SECRET_KEY=self.secret,
                                          BOT_LLM_ALLOWED_HOSTS=frozenset({HOST}),
                                          BOT_LLM_TIMEOUT=30)

    def test_build_chat_model_uses_config_and_decrypted_key(self):
        """model / base_url / temperature / max_tokens / max_retries / timeout 都正确。"""
        with self.settings_ctx:
            model = build_chat_model(self.config)
        self.assertEqual(model.model_name, "m1")
        self.assertEqual(model.openai_api_base, f"https://{HOST}/v1")
        self.assertEqual(model.temperature, 0.4)
        self.assertEqual(model.max_tokens, 321)
        self.assertEqual(model.max_retries, 0)
        self.assertEqual(float(model.request_timeout), 30.0)
        self.assertEqual(model.openai_api_key.get_secret_value(), "sk-plain-secret")
        self.assertNotIn("sk-plain-secret", str(model))
        self.assertNotIn("sk-plain-secret", repr(model))

    def test_build_chat_model_tightens_timeout_from_budget(self):
        """给了预算就按剩余时间收紧超时(增强路径)。"""

        class _Budget:
            """只提供 io_timeout 的最小预算替身。"""

            def io_timeout(self):
                """返回剩余可用的 I/O 超时(秒)。"""
                return 3.0

        with self.settings_ctx:
            model = build_chat_model(self.config, _Budget())
        self.assertEqual(float(model.request_timeout), 3.0)

    def test_build_chat_model_explicit_timeout_override(self):
        """抽取专用 timeout 覆盖默认值;给了预算仍按剩余时间收紧。"""

        class _Budget:
            """只提供 io_timeout 的最小预算替身。"""

            def io_timeout(self):
                """返回剩余可用的 I/O 超时(秒)。"""
                return 3.0

        with self.settings_ctx:
            wide = build_chat_model(self.config, timeout=60)
            tight = build_chat_model(self.config, _Budget(), timeout=60)
        self.assertEqual(float(wide.request_timeout), 60.0)
        self.assertEqual(float(tight.request_timeout), 3.0)

    def test_probe_chat_model_reports_blocked_on_guard_rejection(self):
        """探针:异常链里是出站守卫拒绝时返回 (False, 'blocked'),不抛异常。"""

        class _BlockedModel:
            """调用时抛出「守卫拒绝」异常链的假模型。"""

            def invoke(self, messages):
                """模拟一次被守卫拒绝的模型调用。"""
                raise RuntimeError("boom") from OutboundGuardError(
                    outbound.REASON_NOT_ALLOWED, "x")

        with self.settings_ctx, _public_dns():
            with patch.object(agent_models, "_probe_chat", return_value=_BlockedModel()):
                ok, reason = probe_chat_model(self.config)
        self.assertFalse(ok)
        self.assertEqual(reason, "blocked")

    def test_probe_chat_model_ok_with_mock_transport(self):
        """探针:MockTransport 返回 200 时判可用。"""
        payload = {
            "id": "chatcmpl-1", "object": "chat.completion", "created": 1, "model": "m1",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "pong"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
        with self.settings_ctx, _public_dns():
            with patch.object(agent_models, "_probe_chat",
                              return_value=_mock_chat_with_transport(self.config, transport)):
                ok, reason = probe_chat_model(self.config)
        self.assertTrue(ok)
        self.assertEqual(reason, "")

    def test_verify_native_tools_detects_tool_calls(self):
        """verify_native_tools:模型返回 echo 的 tool_calls 时判通过并写回 tools_verified。"""
        payload = {
            "id": "chatcmpl-1", "object": "chat.completion", "created": 1, "model": "m1",
            "choices": [{"index": 0, "finish_reason": "tool_calls",
                         "message": {"role": "assistant", "content": "",
                                     "tool_calls": [{"id": "call_1", "type": "function",
                                                     "function": {"name": "echo",
                                                                  "arguments": '{"value": 1}'}}]}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
        with self.settings_ctx, _public_dns():
            with patch.object(agent_models, "_probe_chat",
                              return_value=_mock_chat_with_transport(self.config, transport)):
                ok = verify_native_tools(self.config)
        self.assertTrue(ok)
        self.config.refresh_from_db()
        self.assertTrue(self.config.tools_verified)


def _mock_chat_with_transport(config, transport):
    """构造一个走注入 transport 的 ``ChatOpenAI``(与 build_chat_model 同参)。"""
    from langchain_openai import ChatOpenAI

    client = guarded_httpx_client(frozenset({HOST}), 10.0, transport=transport)
    return ChatOpenAI(model=config.chat_model, base_url=config.chat_base_url,
                      api_key=config.chat_api_key_cipher, temperature=0.0, max_tokens=16,
                      timeout=10, max_retries=0, http_client=client)


class BuildEmbeddingsTests(TestCase):
    """build_embeddings:指向 BotEmbeddingConfig 的 base_url,model / dimensions 正确。"""

    def setUp(self):
        """造一条默认启用的 embedding 配置。"""
        self.config = BotEmbeddingConfig.objects.create(
            base_url=f"https://{EMBED_HOST}/v1", model="bge-m3", dimensions=1024,
            timeout_seconds=7.0, is_default=True, enabled=True,
        )
        self.ctx = self.settings(BOT_EMBEDDING_ALLOWED_HOSTS=frozenset({EMBED_HOST}),
                                 BOT_SECRET_KEY="unit-test-secret-key-0123456789abcdef")

    def test_build_embeddings_points_at_config(self):
        """字段来自配置:base_url / model / dimensions / timeout / check_embedding_ctx_length。"""
        with self.ctx:
            embeddings = build_embeddings(self.config)
        self.assertEqual(embeddings.model, "bge-m3")
        self.assertEqual(embeddings.dimensions, 1024)
        self.assertEqual(embeddings.openai_api_base, f"https://{EMBED_HOST}/v1")
        self.assertEqual(float(embeddings.request_timeout), 7.0)
        self.assertIs(embeddings.check_embedding_ctx_length, False)
        self.assertEqual(embeddings.chunk_size, 16)
        self.assertEqual(embeddings.max_retries, 0)
        self.assertIsNotNone(embeddings.http_client)

    def test_build_embeddings_default_row(self):
        """不传 config 时取默认且启用的那条。"""
        with self.ctx:
            embeddings = build_embeddings()
        self.assertEqual(embeddings.model, "bge-m3")

    def test_build_embeddings_without_config_raises(self):
        """没有默认配置时抛 ModelUnavailable。"""
        BotEmbeddingConfig.objects.all().delete()
        with self.assertRaises(agent_models.ModelUnavailable):
            build_embeddings()


class QdrantClientPortTests(TestCase):
    """get_qdrant_client:URL 没写端口时显式补 443,避免 qdrant-client 回落到 6333。"""

    def setUp(self):
        """清空检索器缓存,避免用例间串客户端。"""
        retrievers.reset_vector_stores()
        self.addCleanup(retrievers.reset_vector_stores)

    def test_url_without_port_uses_443(self):
        """https://host 不带端口 → 客户端端口 443(不是 qdrant-client 默认的 6333)。"""
        with self.settings(BOT_QDRANT_URL="https://vector.example.com",
                           BOT_QDRANT_API_KEY="test-key",
                           BOT_QDRANT_ALLOWED_HOSTS=frozenset({"vector.example.com"})):
            client = retrievers.get_qdrant_client()
        self.assertEqual(client._client._port, 443)
        self.assertTrue(client._client._https)

    def test_explicit_port_is_kept(self):
        """URL 写了端口就按写的端口连。"""
        with self.settings(BOT_QDRANT_URL="https://vector.example.com:8443",
                           BOT_QDRANT_API_KEY="test-key",
                           BOT_QDRANT_ALLOWED_HOSTS=frozenset({"vector.example.com"})):
            client = retrievers.get_qdrant_client()
        self.assertEqual(client._client._port, 8443)
