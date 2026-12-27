"""记忆层的用例:向量检索排序、去重合并、裁剪、删除、降级,以及抽取 / 摘要 / 记忆接口。

设计要点:
    1. **一律用内存假实现**(``memory.InMemoryStore`` + ``FakeEmbeddings``):CI 没有 Qdrant,
       任何用例都不许出网;「Qdrant 不可用」那条用会抛 ``MemoryUnavailable`` 的桩来钉;
    2. **假 embedding 是字符袋哈希**:相似度只取决于「两段文字共有的字有多少」,足以钉住
       「相关的排在无关的前面」与「换个说法相似度 > 0.85」两条判据,又不依赖真实模型;
    3. **时间必须注入**:衰减与 TTL 都跟「现在几点」有关,用例传 ``now`` 而不是等系统时钟;
    4. 验收口径逐条对应 issue:向量排序、``similarity < 0.05`` 回退、过期不参与、
       精确 + 模糊去重、裁剪保留 pinned、删除后下一轮读不到、清空后为空、
       ``memory_enabled=false`` 零写入零检索、摘要失败不影响回复、Qdrant 挂了照发;
    5. **抽检命令的六条红旗各一条用例**:红旗是「一眼能看出问题」的清单,判据写死在
       ``bot_memory_audit`` 里,用例负责把「该报」与「不该报」两边都钉住。

文件信息:
    文件名称          bot/test_memory.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-06        shiliu153          感情 bot P1:记忆层与接口用例
    2026-12-06        shiliu153          感情 bot P3:记忆效果抽检用例(六条红旗)
    2026-12-11        shiliu153          S4 记忆删除:注销待办、清空失败可见、孤儿对账与重试
    2026-12-12        shiliu153          S8:记忆页改要 bot.view_memory
    2026-12-13        shiliu153          S9:三层口径、开关审计、清空连摘要一起清
    2026-12-22        shiliu153          LangGraph 迁移 Task 8:记忆层改 Qdrant 向量检索
"""

import copy
import json
import shutil
import tempfile
import zlib
from datetime import timedelta
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from accounts.tokens import SessionRefreshToken
from config import metrics

from users.services import delete_account

from . import crypto, memory, purge, services, tasks
from .agent import prompts as agent_prompts
from .agent.fakes import ScriptedChatModel, all_content, message_text, messages_as_dicts
from .management.commands import bot_memory_audit
from .models import (BotBinding, BotCrisisEvent, BotInstance, BotMemoryPurge, BotMemorySwitchEvent,
                     BotModelConfig, BotPersona, BotProbeEvent, BotSession, BotTurn)

SECRET = "unit-test-secret-key-0123456789abcdef"
REPLY_JSON = '{"bubbles": ["嗯,我在"], "mood": 4}'


class FailingStore(memory.MemoryStore):
    """每次都抛 ``MemoryUnavailable`` 的桩:用来钉「Qdrant 挂了聊天照常」。"""

    def ensure(self) -> bool:
        """直接失败。"""
        raise memory.MemoryUnavailable("Qdrant 不可用(桩)")

    def scroll(self, binding_id, *, kind=memory.KIND_MEMORY, now=None, pinned=None,
               limit=None, expired_ok=False):
        """直接失败。

        参数说明:
            binding_id: 绑定主键(未使用)。
            kind: 点类型(未使用)。
            now: 当前时间(未使用)。
            pinned: 置顶过滤(未使用)。
            limit: 条数上限(未使用)。
            expired_ok: 是否连过期点一起返回(未使用)。

        返回参数:
            永不返回,一律抛 ``MemoryUnavailable``。

        备注信息:
            签名与 ``MemoryStore`` 逐字对齐:降级用例要能替换任何一处调用。
        """
        raise memory.MemoryUnavailable("Qdrant 不可用(桩)")

    def search(self, binding_id, query_vector, *, kind=memory.KIND_MEMORY, now=None, limit=10):
        """直接失败。

        参数说明:
            binding_id: 绑定主键(未使用)。
            query_vector: 查询向量(未使用)。
            kind: 点类型(未使用)。
            now: 当前时间(未使用)。
            limit: 条数上限(未使用)。

        返回参数:
            永不返回,一律抛 ``MemoryUnavailable``。
        """
        raise memory.MemoryUnavailable("Qdrant 不可用(桩)")

    def upsert(self, point_id, payload, vector=None):
        """直接失败。

        参数说明:
            point_id: 点 id(未使用)。
            payload: 要写入的 payload(未使用)。
            vector: 该点的向量(未使用)。

        返回参数:
            永不返回,一律抛 ``MemoryUnavailable``。

        备注信息:
            写路径的降级(DELETE / 抽取)都走它。
        """
        raise memory.MemoryUnavailable("Qdrant 不可用(桩)")

    def set_payload(self, point_id, payload):
        """直接失败。

        参数说明:
            point_id: 点 id(未使用)。
            payload: 要合并的字段(未使用)。

        返回参数:
            永不返回,一律抛 ``MemoryUnavailable``。
        """
        raise memory.MemoryUnavailable("Qdrant 不可用(桩)")

    def delete(self, binding_id, point_id=None):
        """直接失败。

        参数说明:
            binding_id: 绑定主键(未使用)。
            point_id: 要删的点 id(未使用)。

        返回参数:
            永不返回,一律抛 ``MemoryUnavailable``。

        备注信息:
            清空与单条删除共用这一个桩。
        """
        raise memory.MemoryUnavailable("Qdrant 不可用(桩)")

    def binding_ids(self, *, max_points=None):
        """直接失败。

        参数说明:
            max_points: 最多扫多少个点(未使用)。

        返回参数:
            永不返回,一律抛 ``MemoryUnavailable``。

        备注信息:
            孤儿对账命令要能区分「没有孤儿」与「读不到」,所以全集合扫描也得有失败桩。
        """
        raise memory.MemoryUnavailable("Qdrant 不可用(桩)")

    def scroll_all(self, *, max_points=None):
        """直接失败。

        参数说明:
            max_points: 最多扫多少个点(未使用)。

        返回参数:
            永不返回,一律抛 ``MemoryUnavailable``。
        """
        raise memory.MemoryUnavailable("Qdrant 不可用(桩)")


class FakeEmbeddings:
    """确定性的假 embedding:按字符做哈希袋(``dim`` 维),不联网。

    相似度只取决于两段文字共有的字有多少 —— 足够钉住「相关的排在无关的前面」
    与「换个说法相似度 > 0.85」两条判据,又不会让用例依赖真实模型。
    """

    def __init__(self, dim: int = 128):
        """记下维度并准备调用计数。

        参数说明:
            dim: 向量维度。

        返回参数:
            无返回值(构造函数)。
        """
        self.dim = int(dim)
        self.calls = 0

    def _vector(self, text: str) -> list[float]:
        """把一段文字算成字符袋向量(标点与空白不计)。

        参数说明:
            text: 待嵌入的文字。

        返回参数:
            长度为 ``dim`` 的浮点列表(同一段文字永远得到同一个向量)。
        """
        vector = [0.0] * self.dim
        for char in str(text or ""):
            if char in memory._PUNCT or char.isspace():
                continue
            vector[zlib.crc32(char.encode("utf-8")) % self.dim] += 1.0
        return vector

    def embed_query(self, text: str) -> list[float]:
        """嵌入一条查询文本。

        参数说明:
            text: 查询文本。

        返回参数:
            长度为 ``dim`` 的浮点列表。
        """
        self.calls += 1
        return self._vector(text)

    def embed_documents(self, texts) -> list[list[float]]:
        """批量嵌入文档。

        参数说明:
            texts: 文本列表。

        返回参数:
            与 ``texts`` 等长的向量列表。
        """
        self.calls += 1
        return [self._vector(text) for text in texts]


class FailingEmbeddings:
    """每次嵌入都抛错的桩:钉「embedding 挂了只丢长期记忆」。"""

    def embed_query(self, text: str) -> list[float]:
        """直接失败。

        参数说明:
            text: 查询文本(未使用)。

        返回参数:
            永不返回,一律抛 ``RuntimeError``。
        """
        raise RuntimeError("embedding 挂了(桩)")

    def embed_documents(self, texts) -> list[list[float]]:
        """直接失败。

        参数说明:
            texts: 文本列表(未使用)。

        返回参数:
            永不返回,一律抛 ``RuntimeError``。
        """
        raise RuntimeError("embedding 挂了(桩)")


def _install_memory(case, *, embeddings=None):
    """给用例装上内存存储与假 embedding,并登记清理。

    参数说明:
        case: 正在跑的 ``TestCase``(用它的 ``addCleanup`` 还原注入)。
        embeddings: 假 embedding;为空时用 ``FakeEmbeddings()``。

    返回参数:
        ``(store, embeddings)`` 二元组。

    使用示例:
        ``self.store, self.embeddings = _install_memory(self)``
    """
    store = memory.InMemoryStore()
    memory.set_store(store)
    case.addCleanup(memory.set_store, None)
    emb = embeddings if embeddings is not None else FakeEmbeddings()
    memory.set_embeddings(emb)
    case.addCleanup(memory.set_embeddings, None)
    return store, emb


class _StubQdrantClient:
    """记录调用参数的 Qdrant 客户端替身(不出网)。"""

    def __init__(self, *, page=None, error=None):
        """记下要返回的一页数据与要抛的错。

        参数说明:
            page: ``scroll`` / ``query_points`` 要返回的点。
            error: 非空时每个方法都抛它。

        返回参数:
            无返回值(构造函数)。
        """
        self.page = list(page or [])
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    def scroll(self, **kwargs):
        """记下参数并返回一页结果(或抛错)。

        参数说明:
            **kwargs: 原样转发给 Qdrant 的参数。

        返回参数:
            ``(点列表, 下一页游标)``。
        """
        self.calls.append(("scroll", kwargs))
        if self.error:
            raise self.error
        return list(self.page), None

    def query_points(self, **kwargs):
        """记下参数并返回带点的结果(或抛错)。

        参数说明:
            **kwargs: 原样转发给 Qdrant 的参数。

        返回参数:
            带 ``points`` 属性的结果对象。
        """
        self.calls.append(("query_points", kwargs))
        if self.error:
            raise self.error
        return SimpleNamespace(points=list(self.page))

    def upsert(self, **kwargs):
        """记下参数(或抛错)。

        参数说明:
            **kwargs: 原样转发给 Qdrant 的参数。

        返回参数:
            无返回值。
        """
        self.calls.append(("upsert", kwargs))
        if self.error:
            raise self.error
        return None

    def set_payload(self, **kwargs):
        """记下参数(或抛错)。

        参数说明:
            **kwargs: 原样转发给 Qdrant 的参数。

        返回参数:
            无返回值。
        """
        self.calls.append(("set_payload", kwargs))
        if self.error:
            raise self.error
        return None

    def delete(self, **kwargs):
        """记下参数(或抛错)。

        参数说明:
            **kwargs: 原样转发给 Qdrant 的参数。

        返回参数:
            无返回值。
        """
        self.calls.append(("delete", kwargs))
        if self.error:
            raise self.error
        return None


def _persona():
    """取或造一个最小可用的原型(同一用例里多条绑定共用一个原型)。"""
    persona, _ = BotPersona.objects.get_or_create(
        slug="xiaoman", version=1,
        defaults={"gender": BotPersona.Gender.FEMALE, "age": 25,
                  "occupations": ["插画师"], "avatar_pool": ["xiaoman-1.webp"],
                  "tagline": "一个愿意听你说话的树洞"},
    )
    return persona


def _binding(user, tag="a"):
    """给某个用户建一条绑定(每个 bot 账号的手机号唯一)。"""
    instance = BotInstance.objects.create(
        user=User.objects.create_user(phone=f"bot-mem-{user.pk:04d}-{tag}"),
        persona=_persona(), display_name=f"林夏-{user.pk}-{tag}", city="绍兴",
        occupation="插画师",
    )
    return BotBinding.objects.create(user=user, instance=instance)


class MemoryStoreTestCase(TestCase):
    """所有记忆用例的基类:注入内存存储与假 embedding,并保证用完还原。"""

    def setUp(self):
        """换上内存存储与假 embedding(用例之间不共享)。"""
        cache.clear()
        self.store, self.embeddings = _install_memory(self)
        self.now = timezone.now()

    def seeded(self, binding, content, *, kind="fact", salience=3, pinned=False,
               tags=None, days_ago=0, expires_days=None):
        """直接往内存库里塞一条记忆(绕过抽取,专测读写路径)。

        参数说明:
            binding: ``BotBinding``。
            content: 正文。
            kind: 记忆种类。
            salience: 显著度。
            pinned: 是否置顶。
            tags: 标签。
            days_ago: 创建于几天前。
            expires_days: 几天后过期;``None`` 表示一年后。

        返回参数:
            点 id。
        """
        created = self.now - timedelta(days=days_ago)
        expires = created + timedelta(days=expires_days if expires_days is not None else 365)
        point_id = memory._new_point_id()
        self.store.upsert(point_id, {
            "binding_id": binding.pk, "kind": kind, "content": content,
            "content_hash": memory.content_hash(content), "tags": tags or [],
            "salience": salience, "pinned": pinned, "use_count": 1,
            "created_at": memory._iso(created), "last_used_at": memory._iso(created),
            "expires_at": memory._iso(expires),
        }, vector=self.embeddings.embed_query(content))
        return point_id


class MemoryScoringTests(MemoryStoreTestCase):
    """打分与排序:相关的高于不相关的、没线索时回退、过期的不参与。"""

    def setUp(self):
        """建一个用户与一条绑定。"""
        super().setUp()
        self.user = User.objects.create_user(phone="13900001001")
        self.binding = _binding(self.user)

    def test_relevant_memory_outranks_unrelated(self):
        """问「我叫什么」时,向量最相近的名字那条排在前面,不相关的进不了候选。"""
        self.seeded(self.binding, "她叫林夏,在杭州做设计", salience=4,
                    tags=["名字", "城市", "职业"])
        self.seeded(self.binding, "她讨厌下雨天", salience=3)
        self.seeded(self.binding, "她养了一只猫", salience=3)
        context = memory.retrieve(self.binding, "我叫什么名字", now=self.now)
        self.assertFalse(context.degraded)
        self.assertTrue(context.memories)
        self.assertIn("林夏", context.memories[0])
        self.assertNotIn("她讨厌下雨天", context.memories)

    def test_search_orders_candidates_by_similarity(self):
        """``store.search`` 按余弦相似度降序给出候选(相关的排前面)。"""
        self.seeded(self.binding, "住在杭州", salience=4, tags=["城市"])
        self.seeded(self.binding, "她讨厌下雨天", salience=3)
        hits = self.store.search(self.binding.pk, self.embeddings.embed_query("杭州"),
                                 now=self.now)
        self.assertEqual(hits[0]["payload"]["content"], "住在杭州")
        self.assertGreater(hits[0]["score"], hits[1]["score"])

    def test_rank_orders_by_similarity(self):
        """``rank`` 以相似度为主:相似度高的排前面,``top_k`` 生效。"""
        payload = {"salience": 3, "created_at": memory._iso(self.now),
                   "last_used_at": memory._iso(self.now)}
        low = {"id": "a", "payload": dict(payload, content="低"), "score": 0.20}
        high = {"id": "b", "payload": dict(payload, content="高"), "score": 0.60}
        picked = memory.rank([low, high], self.now, top_k=1)
        self.assertEqual([point["payload"]["content"] for point in picked], ["高"])

    def test_find_similar_only_above_threshold(self):
        """模糊合并只认严格大于阈值的那条(正好等于阈值不算)。"""
        edge = [{"id": "a", "payload": {}, "score": memory.FUZZY_MERGE_THRESHOLD}]
        self.assertIsNone(memory.find_similar(edge))
        both = [*edge, {"id": "b", "payload": {}, "score": 0.86}]
        self.assertEqual(memory.find_similar(both)["id"], "b")

    def test_fallback_when_nothing_is_relevant(self):
        """全部候选的相似度 < 0.05 时回退「最近 30 天」,更早的不进 prompt。"""
        self.seeded(self.binding, "她讨厌下雨天", days_ago=1)
        self.seeded(self.binding, "她喜欢吃辣", days_ago=2)
        self.seeded(self.binding, "很久以前说过的事", days_ago=200)
        points = self.store.scroll(self.binding.pk, now=self.now)
        for point in points:
            point["score"] = 0.0
        picked = memory.rank(points, self.now, top_k=8)
        contents = [point["payload"]["content"] for point in picked]
        self.assertEqual(len(contents), 2)
        self.assertNotIn("很久以前说过的事", contents)

        class _ZeroEmbeddings(FakeEmbeddings):
            """查询向量全零的假 embedding(所有候选相似度都是 0,必走回退)。"""

            def embed_query(self, text):
                return [0.0] * self.dim

        memory.set_embeddings(_ZeroEmbeddings())
        context = memory.retrieve(self.binding, "嗯嗯", now=self.now)
        self.assertEqual(len(context.memories), 2)
        self.assertNotIn("很久以前说过的事", context.memories)

    def test_expired_memory_is_not_returned(self):
        """``expires_at`` 已过的记忆读不到(也不参与打分)。"""
        self.seeded(self.binding, "她叫林夏", salience=5, expires_days=-1)
        self.assertEqual(self.store.scroll(self.binding.pk, now=self.now), [])
        self.assertEqual(memory.retrieve(self.binding, "我叫什么", now=self.now).memories, [])

    def test_pinned_survives_even_when_irrelevant(self):
        """置顶记忆总在 prompt 里(即使字符上完全不相关)。"""
        self.seeded(self.binding, "她讨厌被叫小名", pinned=True, salience=5)
        self.seeded(self.binding, "她喜欢辣", salience=2)
        context = memory.retrieve(self.binding, "今天天气不错", now=self.now)
        self.assertIn("她讨厌被叫小名", context.memories)

    def test_lexical_supplement_is_scoped_and_respects_expiry(self):
        self.seeded(self.binding, "猫叫糯米团")
        self.seeded(self.binding, "糯米团的旧地址", expires_days=-1)
        other = _binding(User.objects.create_user(phone="13900004088"))
        self.seeded(other, "另一只糯米团")
        with patch.object(self.store, "search", return_value=[]):
            self.assertEqual(memory.retrieve(self.binding, "糯米团是谁").memories, ["猫叫糯米团"])
            with self.settings(BOT_MEMORY_LEXICAL=False):
                self.assertFalse(memory.retrieve(self.binding, "糯米团是谁").memories)

    def test_card_is_loaded_separately(self):
        """画像点单独取,不进记忆正文列表。"""
        memory.patch_card(self.binding, {"city": "杭州", "name": "林夏"}, confidence=0.95,
                          now=self.now)
        context = memory.retrieve(self.binding, "我在哪", now=self.now)
        self.assertEqual(context.card["city"], "杭州")
        self.assertEqual(context.memories, [])


class MemoryWriteTests(MemoryStoreTestCase):
    """写路径:精确去重、模糊去重、裁剪、删除与清空。"""

    def setUp(self):
        """建一个用户与一条绑定。"""
        super().setUp()
        self.user = User.objects.create_user(phone="13900001002")
        self.binding = _binding(self.user)

    def test_exact_hash_merges_instead_of_adding(self):
        """一字不差地再说一遍 → 还是同一个点,salience 取大、use_count +1。"""
        item = {"content": "她叫林夏,在杭州做设计", "kind": "fact", "salience": 3,
                "tags": ["名字"]}
        self.assertEqual(memory.save_memory(self.binding, item, now=self.now), "created")
        stronger = dict(item, salience=5)
        self.assertEqual(memory.save_memory(self.binding, stronger, now=self.now), "merged")
        self.assertEqual(len(self.store.points), 1)
        payload = next(iter(self.store.points.values()))["payload"]
        self.assertEqual(payload["salience"], 5)
        self.assertEqual(payload["use_count"], 2)

    def test_fuzzy_merge_keeps_one_point(self):
        """换个说法(相似度 > 0.85)也算同一条,不新增点。"""
        memory.save_memory(self.binding, {"content": "她叫林夏,在杭州做设计", "salience": 4},
                           now=self.now)
        outcome = memory.save_memory(
            self.binding, {"content": "她叫林夏在杭州做设计工作", "salience": 3,
                           "tags": ["职业"]}, now=self.now)
        self.assertEqual(outcome, "merged")
        self.assertEqual(len(self.store.points), 1)
        payload = next(iter(self.store.points.values()))["payload"]
        self.assertIn("职业", payload["tags"])

    def test_different_content_adds_a_point(self):
        """不同的事就是两条(不能把相似度当万能键)。"""
        memory.save_memory(self.binding, {"content": "她叫林夏", "salience": 3}, now=self.now)
        memory.save_memory(self.binding, {"content": "她讨厌下雨天", "salience": 3},
                           now=self.now)
        self.assertEqual(len(self.store.points), 2)

    def test_content_is_truncated_and_masked(self):
        """入库前截到 100 字,手机号 / 身份证 / 详细住址打码。"""
        outcome = memory.save_memory(self.binding, {
            "content": "她手机号 13800001111,身份证 110105199003071234,住和平路12号3栋801室,"
                       + "她" * 200,
            "salience": 4}, now=self.now)
        self.assertEqual(outcome, "created")
        content = next(iter(self.store.points.values()))["payload"]["content"]
        self.assertLessEqual(len(content), memory.MAX_CONTENT_CHARS)
        self.assertNotIn("13800001111", content)
        self.assertIn("[手机号]", content)
        self.assertIn("[身份证]", content)

    def test_prune_drops_expired_and_keeps_pinned(self):
        """裁剪:删过期点,超上限时删低分的,pinned 一条不删。"""
        pinned = self.seeded(self.binding, "她叫林夏", pinned=True, salience=1, days_ago=300)
        for index in range(6):
            self.seeded(self.binding, f"闲聊第{index}件事", salience=1, days_ago=100 + index)
        self.seeded(self.binding, "已经过期的事", salience=5, expires_days=-2)
        stats = memory.prune_binding(self.binding.pk, now=self.now, max_per_user=4)
        self.assertEqual(stats["expired"], 1)
        self.assertEqual(stats["trimmed"], 3)
        self.assertIn(pinned, self.store.points)
        remaining = self.store.scroll(self.binding.pk, now=self.now, limit=100)
        self.assertEqual(len(remaining), 4)

    def test_delete_then_read_misses_it(self):
        """删掉一条之后,下一轮读不到;别人的 id 删不掉。"""
        point_id = self.seeded(self.binding, "她叫林夏", salience=5)
        self.assertTrue(memory.delete_memory(self.binding, point_id))
        self.assertEqual(memory.retrieve(self.binding, "我叫什么", now=self.now).memories, [])
        self.assertFalse(memory.delete_memory(self.binding, point_id))
        other_user = User.objects.create_user(phone="13900001003")
        other = _binding(other_user, tag="b")
        other_point = self.seeded(other, "别人记住的事", salience=4)
        # 用当前 binding 去删别人的点:不存在 → False(不能跨 binding 删)
        self.assertFalse(memory.delete_memory(self.binding, other_point))
        self.assertIn(other_point, self.store.points)

    def test_clear_empties_everything(self):
        """清空之后为空(含画像点)。"""
        self.seeded(self.binding, "她叫林夏", salience=5)
        memory.patch_card(self.binding, {"city": "杭州"}, confidence=0.9, now=self.now)
        self.assertEqual(len(self.store.points), 2)
        self.assertEqual(memory.clear(self.binding), 2)
        self.assertEqual(self.store.points, {})

    def test_forget_marks_expired_without_deleting(self):
        """「忘掉」只标过期,点还在(真删除只走用户亲手调接口)。"""
        point_id = self.seeded(self.binding, "她前任叫小雅", salience=4)
        marked = memory.forget(self.binding, "她前任叫小雅", now=self.now)
        self.assertEqual(marked, 1)
        self.assertIn(point_id, self.store.points)
        self.assertEqual(self.store.scroll(self.binding.pk, now=self.now), [])

    def test_disabled_means_zero_calls(self):
        """``memory_opt_out`` → 读路径一次 scroll 都不发、写路径什么都不写。"""
        self.binding.memory_opt_out = True
        self.binding.save(update_fields=["memory_opt_out"])
        with patch.object(self.store, "scroll") as scrolled:
            context = memory.retrieve(self.binding, "我叫什么", now=self.now)
        scrolled.assert_not_called()
        self.assertEqual(context.memories, [])
        self.assertIsNone(context.card)
        self.assertEqual(memory.save_memory(self.binding, {"content": "她叫林夏"},
                                            now=self.now), "disabled")
        self.assertEqual(self.store.points, {})


class MemoryDegradeTests(MemoryStoreTestCase):
    """Qdrant 不可用:读到空上下文、写不进去,但绝不抛异常。"""

    def setUp(self):
        """换成一个会失败的存储。"""
        super().setUp()
        memory.set_store(FailingStore())
        self.user = User.objects.create_user(phone="13900001004")
        self.binding = _binding(self.user)

    def test_retrieve_degrades_to_empty(self):
        """读路径返回空上下文并标记降级。"""
        context = memory.retrieve(self.binding, "我叫什么", now=self.now)
        self.assertTrue(context.degraded)
        self.assertEqual(context.memories, [])
        self.assertIsNone(context.card)

    def test_write_returns_unavailable(self):
        """写路径返回 unavailable,不抛。"""
        self.assertEqual(memory.save_memory(self.binding, {"content": "她叫林夏"},
                                            now=self.now), "unavailable")

    def test_clear_raises_instead_of_returning_zero(self):
        """清空**不降级**:存储坏了就抛,调用方才能回 503(返回 0 只表示「本来就 0 条」)。"""
        with self.assertRaises(memory.MemoryUnavailable):
            memory.clear(self.binding)


class MemoryEmbeddingDegradeTests(MemoryStoreTestCase):
    """embedding 不可用:与 Qdrant 挂掉同一口径 —— 只丢长期记忆,不抛给回复链路。"""

    def setUp(self):
        """把假 embedding 换成一个必抛错的桩。"""
        super().setUp()
        memory.set_embeddings(FailingEmbeddings())
        self.user = User.objects.create_user(phone="13900001024")
        self.binding = _binding(self.user, tag="emb")

    def test_retrieve_degrades_to_empty(self):
        """读路径降级为空上下文(置顶也取不到,因为查询向量算不出来)。"""
        self.seeded(self.binding, "她叫林夏", pinned=True, salience=5)
        context = memory.retrieve(self.binding, "我叫什么", now=self.now)
        self.assertTrue(context.degraded)
        self.assertEqual(context.memories, [])
        self.assertIsNone(context.card)

    def test_write_returns_unavailable(self):
        """写路径返回 unavailable,一个点都不写。"""
        self.assertEqual(memory.save_memory(self.binding, {"content": "她叫林夏"},
                                            now=self.now), "unavailable")
        self.assertEqual(self.store.points, {})

    def test_patch_card_returns_false(self):
        """画像写入同样降级为 False(不抛)。"""
        self.assertFalse(memory.patch_card(self.binding, {"city": "杭州"}, confidence=0.9,
                                           now=self.now))
        self.assertEqual(self.store.points, {})


class QdrantStoreTests(TestCase):
    """``QdrantStore`` 的过滤条件与异常包装(用不出网的客户端替身)。"""

    def test_scroll_builds_binding_filter_and_maps_points(self):
        """scroll 把 binding / 未过期 / 非画像 的条件传给 Qdrant,并映射成行。"""
        client = _StubQdrantClient(page=[SimpleNamespace(id="p1",
                                                         payload={"content": "她叫林夏"})])
        store = memory.QdrantStore(client=client, collection="bot_memory")
        rows = store.scroll(7, now=timezone.now(), limit=5)
        self.assertEqual(rows, [{"id": "p1", "payload": {"content": "她叫林夏"}}])
        _name, kwargs = client.calls[0]
        keys = {condition.key for condition in kwargs["scroll_filter"].must}
        self.assertIn("binding_id", keys)
        self.assertIn("expires_at", keys)
        self.assertEqual([condition.key for condition in kwargs["scroll_filter"].must_not],
                         ["kind"])

    def test_client_errors_become_memory_unavailable(self):
        """底层客户端抛错一律包装成 ``MemoryUnavailable``(调用方据此降级)。"""
        store = memory.QdrantStore(client=_StubQdrantClient(error=RuntimeError("boom")))
        with self.assertRaises(memory.MemoryUnavailable):
            store.scroll(1)
        with self.assertRaises(memory.MemoryUnavailable):
            store.search(1, [0.1, 0.2])

    def test_upsert_requires_vector(self):
        """写点必须带向量(没有向量就写不进去,明确报错)。"""
        store = memory.QdrantStore(client=_StubQdrantClient())
        with self.assertRaises(memory.MemoryUnavailable):
            store.upsert("p1", {"kind": "fact"})


@override_settings(BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class MemoryTurnIntegrationTests(MemoryStoreTestCase):
    """一轮对话里的记忆:关掉时零调用、Qdrant 挂了照发、发送成功后排队抽取。"""

    def setUp(self):
        """建用户、绑定、模型配置,并把探针结果写成可用。"""
        super().setUp()
        self.user = User.objects.create_user(phone="13900001005")
        self.binding = _binding(self.user)
        self.config = BotModelConfig.objects.create(
            chat_base_url="https://wb.shiliu153.me/v1", chat_model="cn:hy4flash-free",
            chat_api_key_cipher=crypto.encrypt_secret("sk-unit-test"), is_default=True)
        services.record_probe(self.config.pk, True)

    def _push(self, text, msg_id):
        """往待处理列表里塞一条消息。"""
        services.push_pending(self.binding.pk, {
            "msg_id": str(msg_id), "from_user_id": self.user.id, "text": text,
            "kind": "text", "at": timezone.now().isoformat(),
        })

    def _model(self, text=REPLY_JSON):
        """造一个按脚本回一段 JSON 的假模型。"""
        return ScriptedChatModel(text, prompt_tokens=10, completion_tokens=5,
                                 model="cn:hy4flash-free")

    def test_disabled_memory_never_queues_extraction(self):
        """``memory_enabled=false`` → 不排抽取、不取记忆。"""
        self.binding.memory_opt_out = True
        self.binding.save(update_fields=["memory_opt_out"])
        self._push("在吗", 5001)
        with patch("bot.agent.nodes.generation.build_chat_model", return_value=self._model()), \
                patch("im.tasks.send_text_to_user_now_with_id", return_value=(True, 9001)), \
                patch("bot.tasks.extract_memory.apply_async") as queued, \
                patch("bot.tasks._sleep"), \
                patch.object(self.store, "scroll") as scrolled:
            with self.settings(BOT_ENABLED=True, BOT_SECRET_KEY=SECRET):
                outcome = tasks.handle_turn(self.binding.pk)
        self.assertEqual(outcome, "sent")
        queued.assert_not_called()
        scrolled.assert_not_called()

    def test_sent_turn_queues_extraction(self):
        """发出之后排一次抽取(任务参数是 turn id)。"""
        self._push("在吗", 5002)
        with patch("bot.agent.nodes.generation.build_chat_model", return_value=self._model()), \
                patch("im.tasks.send_text_to_user_now_with_id", return_value=(True, 9001)), \
                patch("bot.tasks.extract_memory.apply_async") as queued, \
                patch("bot.tasks._sleep"), \
                self.settings(BOT_ENABLED=True, BOT_SECRET_KEY=SECRET):
            outcome = tasks.handle_turn(self.binding.pk)
        self.assertEqual(outcome, "sent")
        queued.assert_called_once()
        self.assertEqual(queued.call_args.kwargs["args"], [BotTurn.objects.get().pk])

    def test_qdrant_down_still_replies(self):
        """Qdrant 不可用时回复照发(只少记忆)。"""
        memory.set_store(FailingStore())
        self._push("在吗", 5003)
        with patch("bot.agent.nodes.generation.build_chat_model", return_value=self._model()), \
                patch("im.tasks.send_text_to_user_now_with_id", return_value=(True, 9001)) as sent, \
                patch("bot.tasks._sleep"), \
                self.settings(BOT_ENABLED=True, BOT_SECRET_KEY=SECRET):
            outcome = tasks.handle_turn(self.binding.pk)
        self.assertEqual(outcome, "sent")
        self.assertTrue(sent.called)

    def test_memories_reach_the_prompt(self):
        """检索到的记忆进了数据消息,但绝不进 system(spec §6.3)。"""
        self.seeded(self.binding, "她喜欢喝乌龙茶,在杭州做设计", salience=5, tags=["喜好"])
        self._push("你还记得我叫什么吗", 5004)
        model = self._model()
        with patch("bot.agent.nodes.generation.build_chat_model", return_value=model), \
                patch("im.tasks.send_text_to_user_now_with_id", return_value=(True, 9001)), \
                patch("bot.tasks._sleep"), \
                self.settings(BOT_ENABLED=True, BOT_SECRET_KEY=SECRET):
            tasks.handle_turn(self.binding.pk)
        messages = messages_as_dicts(model.messages[0])
        self.assertNotIn("乌龙茶", messages[0]["content"])
        data = [item for item in messages[1:-1]
                if item["role"] == "user" and "乌龙茶" in item["content"]]
        self.assertTrue(data, messages)


@override_settings(BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class MemoryExtractionTests(MemoryStoreTestCase):
    """``extract_memory``:门槛、打码、置顶、忘掉、画像合并与危机标记。"""

    def setUp(self):
        """建用户、绑定、会话、模型配置与一轮已发出的对话。"""
        super().setUp()
        self.user = User.objects.create_user(phone="13900001006")
        self.binding = _binding(self.user)
        self.session = BotSession.objects.create(binding=self.binding, seq=1)
        self.config = BotModelConfig.objects.create(
            chat_base_url="https://wb.shiliu153.me/v1", chat_model="cn:hy4flash-free",
            chat_api_key_cipher=crypto.encrypt_secret("sk-unit-test"), is_default=True)
        services.record_probe(self.config.pk, True)

    def _turn(self, user_text="我叫林夏,在杭州做设计", bot_text="记住了", msg_id=6001):
        """造一轮已发出的对话。"""
        return BotTurn.objects.create(
            binding=self.binding, session=self.session, user_msg_id=msg_id,
            user_text=user_text, bot_text=bot_text, status=BotTurn.Status.SENT)

    def _extract(self, payload, turn=None):
        """跑一次抽取(模型返回给定 payload),返回任务结果。"""
        turn = turn or self._turn()
        body = json.dumps(payload, ensure_ascii=False)
        model = ScriptedChatModel(body, prompt_tokens=20, completion_tokens=10,
                                  model="cn:hy4flash-free")
        with patch("bot.agent.chains.build_chat_model", return_value=model):
            return tasks.extract_memory(turn.pk)

    def test_memories_and_card_are_written(self):
        """正常一轮:记忆入库、画像写入。"""
        turn = self._turn()
        outcome = self._extract({
            "memories": [{"kind": "fact", "content": "她叫林夏,在杭州做设计",
                          "salience": 4, "confidence": 0.9, "tags": ["名字", "城市"]}],
            "card_patch": {"name": "林夏", "city": "杭州"},
            "crisis": False,
        }, turn)
        self.assertEqual(outcome, "ok")
        content = next(iter(self.store.points.values()))["payload"]["content"]
        self.assertIn("林夏", content)
        card = memory.load_card(self.binding)
        self.assertEqual(card["city"], "杭州")

    def test_example_and_quoted_names_cannot_replace_real_identity(self):
        memory.patch_card(self.binding, {"name": "林夏"}, confidence=1)
        for index, text in enumerate((
                "比如我叫张小满，这张表要怎么填？", "假设我叫张小满。",
                "假如我叫张小满，这张表的姓名栏怎么写？", "比如说我叫张小满，那英文名应该怎么拼？",
                "小说开头写的是“我叫张小满”，这句读起来怎么样？",
                '请润色这段对白："你好。我叫张小满。"', "「我叫张小满」是小说的第一句。",
                "小说里写道：我叫张小满。")):
            with self.subTest(text=text):
                turn = self._turn(text, msg_id=6200 + index)
                outcome = self._extract({
                    "memories": [{"kind": "fact", "content": "用户的姓名是张小满",
                                  "confidence": 1, "salience": 5, "pinned": True}],
                    "card_patch": {"name": "张小满", "key_people": ["张小满"]},
                }, turn)
                self.assertEqual(outcome, "empty")
                self.assertEqual(memory.load_card(self.binding), {"name": "林夏"})
                self.assertFalse(self.store.scroll(self.binding.pk))

    def test_real_statement_and_example_in_one_turn_are_checked_separately(self):
        for index, text in enumerate(("表上要填真实姓名，我叫陆星河。比如我叫张小满就得填三个字。",
                                      "小说里写的是“我叫张小满”，我叫陆星河。")):
            with self.subTest(text=text):
                turn = self._turn(text, msg_id=6300 + index)
                self._extract({
                    "memories": [{"kind": "fact", "content": "用户叫" + name,
                                  "confidence": 1, "salience": 5} for name in ("张小满", "陆星河")],
                    "card_patch": {"name": "陆星河"},
                }, turn)
                self.assertEqual(memory.load_card(self.binding), {"name": "陆星河"})
                self.assertEqual(memory.retrieve(self.binding, "我的名字").memories, ["用户叫陆星河"])

    def test_specific_preference_is_recalled_by_category(self):
        self.assertEqual(self._preference("我一直喜欢黑巧克力", "她喜欢黑巧克力", 6400,
                                         scope={"target": "self", "topic": "黑巧克力"}), "ok")
        for query in ("我喜欢黑巧克力吗？", "我喜欢什么巧克力？"):
            self.assertEqual(memory.retrieve(self.binding, query).memories, ["她喜欢黑巧克力"])
        for query in ("给妹妹挑什么巧克力？", "我现在不吃巧克力了", "我喜欢什么蛋糕？"):
            self.assertFalse(memory.retrieve(self.binding, query).memories)

    def _preference(self, text, content, msg_id, operation="add", **extra):
        """通过实际抽取任务写入有来源的偏好。"""
        row = {"kind": "preference", "content": content, "salience": 4, "confidence": 0.95,
               "scope": {"target": "self", "topic": "咖啡"}, "operation": operation,
               "evidence": text, **extra}
        return self._extract({"memories": [row], "card_patch": {"preferences": [content]}},
                             self._turn(text, msg_id=msg_id))

    def test_preference_correction_and_late_tasks(self):
        late = self._turn("我现在喜欢咖啡了", msg_id=6000)
        self.assertEqual(self._preference("我喜欢咖啡", "她喜欢咖啡", 6001), "ok")
        self.assertEqual(self._preference("我现在不喝咖啡了", "她不喝咖啡", 6002, "correct"), "ok")
        payload = {"memories": [{"kind": "preference", "confidence": 1, "salience": 4,
                                 "scope": {"target": "self", "topic": "咖啡"},
                                 "operation": "correct", "evidence": late.user_text,
                                 "content": "她喜欢咖啡"}]}
        self.assertEqual(self._extract(payload, late), "empty")
        self.assertEqual(memory.retrieve(self.binding, "喝点什么好").memories, ["她不喝咖啡"])
        self.assertFalse(memory.retrieve(self.binding, "帮朋友选咖啡").memories)
        self.assertFalse(memory.retrieve(self.binding, "今天想试试咖啡").memories)
        self.assertFalse(memory.retrieve(self.binding, "最近工作忙").memories)
        self.assertIsNone(memory.load_card(self.binding))
        point = self.store.scroll(self.binding.pk)[0]["payload"]
        self.assertNotIn("evidence", point)
        self.assertEqual(point["source_turn_id"], BotTurn.objects.get(user_msg_id=6002).pk)

    def test_old_card_summary_and_pinned_preference_cannot_override_correction(self):
        from .agent.nodes.retrieval import retrieve_memory

        self.seeded(self.binding, "她喜欢咖啡", kind="preference", pinned=True)
        memory.patch_card(self.binding, {"preferences": ["喜欢咖啡"], "city": "杭州"}, confidence=1)
        self.assertEqual(self._preference("我以前喜欢咖啡，现在不喝了", "她不喝咖啡", 6001, "correct"), "ok")
        turn = self._turn("喝点什么", msg_id=6002)
        state = {"binding_id": self.binding.pk, "turn_id": turn.pk,
                 "context": {"summaries": ["她喜欢咖啡", "聊了面试"]}}
        context = retrieve_memory(state)["context"]
        self.assertEqual(context["summaries"], ["聊了面试"])
        self.assertEqual(context["card"], {"city": "杭州"})
        self.assertEqual(context["memories"], ["她不喝咖啡"])

    def test_scope_source_and_temporary_exceptions_are_enforced(self):
        for i, (text, evidence) in enumerate([
                ("我喜欢咖啡", "我喜欢茶"), ("朋友说我喜欢咖啡", "我喜欢咖啡"),
                ("今天我喜欢咖啡", "我喜欢咖啡"), ("我不喜欢咖啡", "我不喜欢咖啡"),
                ("他喜欢咖啡", "他喜欢咖啡")]):
            with self.subTest(text=text):
                self.assertEqual(self._preference(text, "她喜欢咖啡", 6010+i,
                                                  evidence=evidence), "empty")
        self.assertFalse(self.store.points)

    def test_other_recipient_filters_pinned_lexical_card_and_summary(self):
        from .agent.nodes.retrieval import retrieve_memory

        self._preference("记住我喜欢咖啡", "她喜欢咖啡", 6001)
        self.seeded(self.binding, "她偏爱焦糖拿铁", pinned=True)
        self.seeded(self.binding, "她爱喝焦糖拿铁")
        memory.patch_card(self.binding, {"preferences": ["喜欢拿铁"], "city": "杭州"}, confidence=1)
        turn = self._turn("给妹妹买焦糖拿铁还是咖啡", msg_id=6002)
        state = {"binding_id": self.binding.pk, "turn_id": turn.pk,
                 "context": {"summaries": ["她喜欢拿铁", "聊了周末出游"]}}
        context = retrieve_memory(state)["context"]
        self.assertEqual(context["memories"], [])
        self.assertEqual(context["card"], {"city": "杭州"})
        self.assertEqual(context["summaries"], ["聊了周末出游"])
        self.assertIn("她喜欢咖啡", memory.retrieve(self.binding, "帮我选咖啡").memories)

    def test_retrieval_failure_still_filters_the_summary(self):
        from .agent.nodes.retrieval import retrieve_memory

        turn = self._turn("给小林买一杯拿铁")
        state = {"binding_id": self.binding.pk, "turn_id": turn.pk,
                 "context": {"summaries": ["她喜欢拿铁", "聊了周末出游"]}}
        with patch("bot.memory.retrieve", side_effect=memory.MemoryUnavailable("offline")):
            result = retrieve_memory(state)
        self.assertEqual(result["context"]["summaries"], ["聊了周末出游"])
        self.assertFalse(result["memory_hits"])

    def test_third_party_cannot_correct_or_replace_personal_memory(self):
        self.assertEqual(self._preference("我喜欢咖啡", "她喜欢咖啡", 6001), "ok")
        self.assertEqual(self._preference("我妹妹现在不喝咖啡了", "她不喝咖啡", 6002, "correct"), "empty")
        self.assertEqual(self._preference("我喜欢咖啡吗", "她喜欢咖啡", 6003,
                                         evidence="我喜欢咖啡"), "empty")
        self.assertEqual(memory.retrieve(self.binding, "喝点什么").memories, ["她喜欢咖啡"])
        self.assertEqual(self._preference("我喜欢咖啡", "她喜欢咖啡", 6004), "merged")
        self.assertEqual(len(self.store.scroll(self.binding.pk)), 1)

    def test_mislabelled_preference_cannot_bypass_ownership_via_fact_or_card(self):
        turn = self._turn("我妹妹喜欢咖啡")
        result = self._extract({
            "memories": [{"content": "她喜欢咖啡", "kind": "fact", "confidence": 1, "salience": 4}],
            "card_patch": {"preferences": ["喜欢咖啡"], "concerns": ["她喜欢咖啡"]},
        }, turn)
        self.assertEqual(result, "empty")
        self.assertFalse(self.store.points)

    def test_scope_write_switch_does_not_disable_reads(self):
        self._preference("我喜欢咖啡", "她喜欢咖啡", 6001)
        with self.settings(BOT_MEMORY_SCOPED_WRITES=False):
            self.assertEqual(self._preference("我现在不喝咖啡了", "她不喝咖啡", 6002, "correct"), "empty")
            self.assertEqual(memory.retrieve(self.binding, "咖啡").memories, ["她喜欢咖啡"])

    def test_setting_and_goal_are_required_for_scoped_preferences(self):
        scope = {"target": "self", "topic": "咖啡", "setting": "work", "goal": "recommend"}
        self._preference("上班时推荐饮料我喜欢咖啡", "她喜欢咖啡", 6001, scope=scope)
        self.assertTrue(memory.retrieve(self.binding, "办公室推荐什么咖啡").memories)
        self.assertFalse(memory.retrieve(self.binding, "在家推荐什么咖啡").memories)
        self.assertFalse(memory.retrieve(self.binding, "办公室咖啡好香").memories)

    def test_thresholds_and_limit(self):
        """只收 confidence >= 0.6 且 salience >= 2;单轮最多 3 条。"""
        outcome = self._extract({"memories": [
            {"content": "低置信的事", "salience": 4, "confidence": 0.5},
            {"content": "低显著度的事", "salience": 1, "confidence": 0.9},
            {"content": "没给显著度", "confidence": 0.9},
            {"content": "第一条", "salience": 3, "confidence": 0.9},
            {"content": "第二条", "salience": 3, "confidence": 0.9},
            {"content": "第三条", "salience": 3, "confidence": 0.9},
            {"content": "第四条", "salience": 3, "confidence": 0.9},
        ]})
        self.assertEqual(outcome, "ok")
        contents = {entry["payload"]["content"] for entry in self.store.points.values()
                    if entry["payload"].get("kind") != memory.KIND_CARD}
        self.assertNotIn("低置信的事", contents)
        self.assertNotIn("低显著度的事", contents)
        self.assertNotIn("没给显著度", contents)
        self.assertEqual(len(contents), 3)

    def test_explicit_remember_pins_and_maxes_salience(self):
        """「记住……」→ 这一轮的记忆强制置顶、salience 拉满。"""
        turn = self._turn(user_text="你记住,我讨厌被叫小名")
        self._extract({"memories": [{"content": "她讨厌被叫小名", "salience": 2,
                                     "confidence": 0.9}]}, turn)
        payload = next(iter(self.store.points.values()))["payload"]
        self.assertTrue(payload["pinned"])
        self.assertEqual(payload["salience"], 5)

    def test_explicit_forget_marks_expired_only(self):
        """「忘掉……」→ 把对应记忆标过期,不新增。"""
        self.seeded(self.binding, "她前任叫小雅", salience=4)
        turn = self._turn(user_text="忘掉我前任的事吧")
        self._extract({"memories": [{"content": "她前任叫小雅", "salience": 4,
                                     "confidence": 0.9}]}, turn)
        self.assertEqual(len(self.store.points), 1)
        self.assertEqual(self.store.scroll(self.binding.pk, now=timezone.now()), [])

    def test_card_lists_append_and_scalars_need_confidence(self):
        """列表字段追加去重,标量字段低置信不覆盖。"""
        memory.patch_card(self.binding, {"city": "杭州", "concerns": ["工作压力"]},
                          confidence=0.95, now=self.now)
        memory.patch_card(self.binding, {"city": "绍兴", "concerns": ["工作压力", "失眠"]},
                          confidence=0.5, now=self.now)
        card = memory.load_card(self.binding)
        self.assertEqual(card["city"], "杭州")
        self.assertEqual(card["concerns"], ["工作压力", "失眠"])

    def test_crisis_flag_records_event(self):
        """抽取模型判定危机 → 记一条事件并抬风险等级。"""
        turn = self._turn(user_text="我感觉撑不住了")
        self._extract({"memories": [], "crisis": True}, turn)
        event = BotCrisisEvent.objects.get(turn=turn)
        self.assertEqual(event.action, "extract")
        self.binding.refresh_from_db()
        self.assertEqual(self.binding.risk_level, BotBinding.RiskLevel.WATCH)

    def test_disabled_never_calls_model(self):
        """记忆关着时不调模型、不写库。"""
        self.binding.memory_opt_out = True
        self.binding.save(update_fields=["memory_opt_out"])
        turn = self._turn()
        with patch("bot.agent.chains.build_chat_model") as model:
            self.assertEqual(tasks.extract_memory(turn.pk), "disabled")
        model.assert_not_called()
        self.assertEqual(self.store.points, {})

    def test_model_unavailable_skips_extraction(self):
        """模型不可用时直接跳过,不发调用。"""
        services.record_probe(self.config.pk, False)
        services.record_probe(self.config.pk, False)
        services.record_probe(self.config.pk, False)
        with patch("bot.agent.chains.build_chat_model") as model:
            self.assertEqual(tasks.extract_memory(self._turn().pk), "unavailable")
        model.assert_not_called()

    def test_non_sent_turn_is_skipped(self):
        """没发出去的轮次不抽(模型没生成过任何给用户看的话)。"""
        turn = BotTurn.objects.create(
            binding=self.binding, session=self.session, user_msg_id=6100,
            user_text="在吗", status=BotTurn.Status.DEFERRED)
        with patch("bot.agent.chains.build_chat_model") as model:
            self.assertEqual(tasks.extract_memory(turn.pk), "skipped")
        model.assert_not_called()

    def test_unsupported_structured_output_accepts_fenced_json(self):
        """不支持结构化输出时，纯文本链仍能抽取代码块里的画像。"""
        model = ScriptedChatModel(
            '```json\n{"memories":[{"kind":"fact","content":"她在杭州做设计",'
            '"salience":3,"confidence":0.95}],"card_patch":{"city":"杭州"}}\n```')
        with patch("bot.agent.chains.build_chat_model", return_value=model), \
                patch.object(model, "with_structured_output", side_effect=NotImplementedError):
            self.assertEqual(tasks.extract_memory(self._turn().pk), "ok")
        self.assertEqual(memory.load_card(self.binding)["city"], "杭州")
        self.assertEqual(model.calls, 1)
        self.assertEqual(model.bound_tools, [])

    def test_extraction_timeout_does_not_retry_as_plain_text(self):
        """网络超时不触发第二次模型请求。"""
        model = ScriptedChatModel(side_effect=TimeoutError())
        with patch("bot.agent.chains.build_chat_model", return_value=model):
            self.assertEqual(tasks.extract_memory(self._turn().pk), "failed")
        self.assertEqual(model.calls, 1)

    def test_bad_json_returns_failed(self):
        """模型输出不是 JSON → failed,不抛异常。"""
        turn = self._turn()
        with patch("bot.agent.chains.build_chat_model",
                   return_value=ScriptedChatModel("好的我记下了", prompt_tokens=1,
                                                  completion_tokens=1, model="m")):
            self.assertEqual(tasks.extract_memory(turn.pk), "failed")


@override_settings(BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class SessionSummaryTests(MemoryStoreTestCase):
    """会话摘要:正常写入、失败不阻塞、幂等。"""

    def setUp(self):
        """建用户、绑定、会话与一轮对话。"""
        super().setUp()
        self.user = User.objects.create_user(phone="13900001007")
        self.binding = _binding(self.user)
        self.session = BotSession.objects.create(binding=self.binding, seq=1)
        BotTurn.objects.create(binding=self.binding, session=self.session, user_msg_id=7001,
                               user_text="最近好累", bot_text="怎么了",
                               status=BotTurn.Status.SENT)
        self.config = BotModelConfig.objects.create(
            chat_base_url="https://wb.shiliu153.me/v1", chat_model="cn:hy4flash-free",
            chat_api_key_cipher=crypto.encrypt_secret("sk-unit-test"), is_default=True)
        services.record_probe(self.config.pk, True)

    def test_summary_is_written(self):
        """摘要写进 ``BotSession.summary``,重复跑不覆盖(幂等)。"""
        model = ScriptedChatModel("她最近很累,聊了工作压力。", prompt_tokens=30,
                                  completion_tokens=20, model="m")
        with patch("bot.agent.chains.build_chat_model", return_value=model):
            self.assertEqual(tasks.summarize_session(self.session.pk), "ok")
            self.assertEqual(tasks.summarize_session(self.session.pk), "cached")
        self.assertEqual(model.calls, 1)
        self.session.refresh_from_db()
        self.assertIn("工作压力", self.session.summary)

    def test_summary_failure_does_not_block_reply(self):
        """模型抛错时摘要只返回 failed;之后这一轮照常 sent。"""
        with patch("bot.agent.chains.build_chat_model",
                   return_value=ScriptedChatModel(side_effect=RuntimeError("boom"))):
            self.assertEqual(tasks.summarize_session(self.session.pk), "failed")
        self.session.refresh_from_db()
        self.assertEqual(self.session.summary, "")

    def test_summaries_are_injected_into_prompt(self):
        """当前与上一条会话的摘要进数据消息,不进 system。"""
        self.session.summary = "上一段聊了工作压力"
        self.session.save(update_fields=["summary"])
        messages, _ = agent_prompts.build_messages(
            self.binding, "在吗", summaries=tasks._recent_summaries(self.binding))
        self.assertNotIn("工作压力", message_text(messages[0]))
        self.assertIn("工作压力", all_content(messages[1:]))

    def test_close_idle_sessions_only_closes_idle_or_full(self):
        """刚聊过不动;超过间隔或轮次超限才关,并排摘要。"""
        with patch("bot.tasks.summarize_session.apply_async") as queued:
            self.assertEqual(tasks.close_idle_sessions(), 0)
        queued.assert_not_called()

        BotTurn.objects.filter(binding=self.binding).update(
            created_at=timezone.now() - timedelta(days=2))
        with patch("bot.tasks.summarize_session.apply_async") as queued:
            self.assertEqual(tasks.close_idle_sessions(), 1)
        queued.assert_called_once_with(args=[self.session.pk])
        self.session.refresh_from_db()
        self.assertIsNotNone(self.session.ended_at)

    def test_close_idle_sessions_closes_full_session(self):
        """累计轮次超上限也要关(上下文不能无限长)。"""
        BotSession.objects.filter(pk=self.session.pk).update(turn_count=41)
        with patch("bot.tasks.summarize_session.apply_async"):
            self.assertEqual(tasks.close_idle_sessions(), 1)
        self.session.refresh_from_db()
        self.assertIsNotNone(self.session.ended_at)


@override_settings(BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class MemorySwitchLayerTests(MemoryStoreTestCase):
    """S9 三层口径:关记忆时发往模型的消息里没有层 B / C,层 A 照常在。

    设计要点:
        1. **主判据是「发往模型的 messages」**,不是开关的布尔值:用例把
           ``build_chat_model`` 换成替身,直接读它收到的那个数组 ——
           「不含摘要段、不含长期记忆段,但仍含最近轮次」三条一起钉,少钉一条都可能
           让「换了个字段名照旧注入」这种改动混过去;
        2. 层 A 的判据是**历史消息条目**(``role`` 为 ``user`` / ``assistant`` 的那几条),
           不是 system 文本里出现某个词 —— 后者会被摘要正文的巧合命中;
        3. 关掉只是「不用」:摘要与会话行、Qdrant 点都在原处,重新打开就又能读到。
    """

    def setUp(self):
        """建用户、绑定、可用模型配置,并把三层各放一份数据。"""
        super().setUp()
        self.user = User.objects.create_user(phone="13900001031")
        self.binding = _binding(self.user, tag="layer")
        config = BotModelConfig.objects.create(
            chat_base_url="https://wb.shiliu153.me/v1", chat_model="cn:hy4flash-free",
            chat_api_key_cipher=crypto.encrypt_secret("sk-unit-test"), is_default=True)
        services.record_probe(config.pk, True)
        # 层 C:一条置顶的长期记忆(置顶不参与相关性淘汰,「开记忆时三段都在」才稳)
        self.seeded(self.binding, "她养了一只叫豆豆的猫", salience=5, pinned=True, tags=["宠物"])
        # 层 B:上一段会话留下的摘要
        self.prev = BotSession.objects.create(binding=self.binding, seq=1, ended_at=self.now)
        self.prev.summary = "上一段聊了工作压力"
        self.prev.save(update_fields=["summary"])
        # 层 A:当前会话里已经发出去的一轮
        self.session = BotSession.objects.create(binding=self.binding, seq=2)
        BotTurn.objects.create(binding=self.binding, session=self.session, user_msg_id=8001,
                               user_text="我昨天说想换工作", bot_text="那就慢慢找",
                               status=BotTurn.Status.SENT)

    def _push(self, text, msg_id):
        """往待处理列表里塞一条用户消息。"""
        services.push_pending(self.binding.pk, {
            "msg_id": str(msg_id), "from_user_id": self.user.id, "text": text,
            "kind": "text", "at": timezone.now().isoformat(),
        })

    def _messages_sent_to_model(self, text="在吗", msg_id=8010):
        """跑一轮真实回复,返回发往模型的 messages(替身记录下来的那一份)。"""
        self._push(text, msg_id)
        model = ScriptedChatModel(REPLY_JSON, prompt_tokens=10, completion_tokens=5,
                                  model="cn:hy4flash-free")
        with patch("bot.agent.nodes.generation.build_chat_model", return_value=model), \
                patch("im.tasks.send_text_to_user_now_with_id", return_value=(True, 9001)), \
                patch("bot.tasks._sleep"):
            outcome = tasks.handle_turn(self.binding.pk)
        self.assertEqual(outcome, "sent")
        return messages_as_dicts(model.messages[0])

    def test_switch_off_drops_summary_and_memory_but_keeps_recent_turns(self):
        """关记忆:没有摘要段、没有长期记忆段,但历史轮次与本轮输入都在。"""
        self.binding.memory_opt_out = True
        self.binding.save(update_fields=["memory_opt_out"])

        messages = self._messages_sent_to_model()

        system = messages[0]["content"]
        self.assertEqual(messages[0]["role"], "system")
        self.assertNotIn("【之前聊过什么】", system)
        self.assertNotIn("工作压力", system)
        self.assertNotIn("【你记得的事】", system)
        self.assertNotIn("豆豆", system)

        joined = "\n".join(item["content"] for item in messages[1:-1])
        self.assertNotIn("工作压力", joined)
        self.assertNotIn("豆豆", joined)
        history = messages[1:-1]
        self.assertTrue(any(item["role"] == "user" and "想换工作" in item["content"]
                            for item in history), history)
        self.assertTrue(any(item["role"] == "assistant" and "慢慢找" in item["content"]
                            for item in history), history)
        self.assertIn("在吗", messages[-1]["content"])

    def test_switch_on_sends_all_three_layers(self):
        """开记忆:摘要段、长期记忆段、历史轮次三段都在 —— 摘要与记忆在数据消息里,不在 system。"""
        messages = self._messages_sent_to_model()

        system = messages[0]["content"]
        self.assertNotIn("【之前聊过什么】", system)
        self.assertNotIn("工作压力", system)
        self.assertNotIn("【你记得的事】", system)
        self.assertNotIn("豆豆", system)
        joined = "\n".join(item["content"] for item in messages[1:-1])
        self.assertIn("【之前聊过什么】", joined)
        self.assertIn("工作压力", joined)
        self.assertIn("【你记得的事】", joined)
        self.assertIn("豆豆", joined)

        history = messages[1:-1]
        self.assertTrue(any("想换工作" in item["content"] for item in history), history)

    def test_switch_off_keeps_data_and_reads_again_after_turning_on(self):
        """关掉不删数据:摘要文本、会话行、Qdrant 点都在;重新打开就又能读到。"""
        self.binding.memory_opt_out = True
        self.binding.save(update_fields=["memory_opt_out"])
        self.assertEqual(tasks._recent_summaries(self.binding), [])
        self.assertTrue(self.store.points, "关记忆不该删 Qdrant 里的记忆点")

        self.binding.memory_opt_out = False
        self.binding.save(update_fields=["memory_opt_out"])
        self.assertEqual(tasks._recent_summaries(self.binding), ["上一段聊了工作压力"])
        self.prev.refresh_from_db()
        self.assertEqual(self.prev.summary, "上一段聊了工作压力")
        self.assertTrue(BotSession.objects.filter(pk=self.prev.pk).exists())
        self.assertTrue(memory.retrieve(self.binding, "她那只猫").memories)

    def test_switch_off_skips_summary_generation_at_entry(self):
        """关记忆时摘要任务入口即返回,不调模型,``summary`` 保持空。"""
        closed = BotSession.objects.create(binding=self.binding, seq=3, ended_at=self.now)
        BotTurn.objects.create(binding=self.binding, session=closed, user_msg_id=8002,
                               user_text="晚安", bot_text="晚安",
                               status=BotTurn.Status.SENT)
        self.binding.memory_opt_out = True
        self.binding.save(update_fields=["memory_opt_out"])

        with patch("bot.agent.chains.build_chat_model") as model:
            self.assertEqual(tasks.summarize_session(closed.pk), "disabled")
        model.assert_not_called()
        closed.refresh_from_db()
        self.assertEqual(closed.summary, "")

    def test_switch_off_also_skips_proactive_summary_block(self):
        """主动消息走同一个摘要取用口:关记忆时它的 system 段也没有摘要。"""
        self.binding.memory_opt_out = True
        self.binding.save(update_fields=["memory_opt_out"])
        messages, _stats = agent_prompts.build_proactive_messages(
            self.binding, summaries=tasks._recent_summaries(self.binding))
        self.assertNotIn("之前聊过什么", message_text(messages[0]))
        self.assertNotIn("之前聊过什么", all_content(messages))


class MemoryApiTests(APITestCase):
    """记忆三接口:40304 / 40404、字段白名单、游标分页、删除与清空。"""

    def setUp(self):
        """建用户、绑定与两条记忆(通过内存存储注入)。"""
        cache.clear()
        self.store, self.embeddings = _install_memory(self)
        self.user = User.objects.create_user(phone="13900001008")
        self.binding = _binding(self.user)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {SessionRefreshToken.for_user(self.user).access_token}")
        now = timezone.now()
        self.first = self._point("她叫林夏,在杭州做设计", now - timedelta(minutes=5), pinned=True)
        self.second = self._point("她养了一只猫叫豆豆", now - timedelta(minutes=1))

    def _point(self, content, created, pinned=False):
        """塞一条记忆,返回点 id。"""
        point_id = memory._new_point_id()
        self.store.upsert(point_id, {
            "binding_id": self.binding.pk, "kind": "fact", "content": content,
            "content_hash": memory.content_hash(content), "tags": [], "salience": 4,
            "pinned": pinned, "use_count": 1, "created_at": memory._iso(created),
            "last_used_at": memory._iso(created),
            "expires_at": memory._iso(created + timedelta(days=365)),
        }, vector=self.embeddings.embed_query(content))
        return point_id

    def test_without_binding_returns_40304(self):
        """没有绑定 → 403 + 40304。"""
        BotBinding.objects.all().update(status=BotBinding.Status.CLOSED)
        resp = self.client.get("/api/v1/bots/memories")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()["code"], 40304)

    def test_list_returns_only_public_fields(self):
        """响应字段只有 id/kind/content/salience/pinned/created_at + next_cursor。"""
        resp = self.client.get("/api/v1/bots/memories")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(len(body["items"]), 2)
        self.assertIsNone(body["next_cursor"])
        self.assertEqual(set(body["items"][0]), {"id", "kind", "content", "salience",
                                                 "pinned", "created_at"})
        # 按写入时间倒序:后写的在前
        self.assertEqual(body["items"][0]["content"], "她养了一只猫叫豆豆")
        self.assertIsInstance(body["items"][0]["id"], str)

    def test_cursor_pagination(self):
        """``limit=1`` 时给游标,第二页拿到剩下那条。"""
        first = self.client.get("/api/v1/bots/memories?limit=1").json()
        self.assertEqual(len(first["items"]), 1)
        self.assertIsNotNone(first["next_cursor"])
        second = self.client.get(
            f"/api/v1/bots/memories?limit=1&cursor={first['next_cursor']}").json()
        self.assertEqual(len(second["items"]), 1)
        self.assertNotEqual(first["items"][0]["id"], second["items"][0]["id"])
        self.assertIsNone(second["next_cursor"])

    def test_delete_one_is_immediate(self):
        """删一条之后列表里就没有了(下一轮也读不到)。"""
        resp = self.client.delete(f"/api/v1/bots/memories/{self.first}")
        self.assertEqual(resp.status_code, 204)
        contents = [item["content"] for item in
                    self.client.get("/api/v1/bots/memories").json()["items"]]
        self.assertNotIn("她叫林夏,在杭州做设计", contents)
        self.assertEqual(memory.retrieve(self.binding, "我叫什么").memories,
                         ["她养了一只猫叫豆豆"])

    def test_delete_unknown_returns_40404(self):
        """不存在的 id(或别人的) → 404 + 40404。"""
        resp = self.client.delete("/api/v1/bots/memories/00000000-0000-0000-0000-000000000000")
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.json()["code"], 40404)

    def test_clear_empties_the_list(self):
        """清空后为空。"""
        resp = self.client.delete("/api/v1/bots/memories")
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(self.client.get("/api/v1/bots/memories").json()["items"], [])

    def test_store_down_returns_503(self):
        """Qdrant 不可用 → 503,不是 500。"""
        memory.set_store(FailingStore())
        resp = self.client.get("/api/v1/bots/memories")
        self.assertEqual(resp.status_code, 503)


def _grant(user, codename):
    """给账号挂一个运营权限点(迁移里已建好 Permission 行),并清掉权限缓存。

    参数说明:
        user: 目标账号(``is_staff``)。
        codename: 权限点代号,如 ``view_memory``。

    返回参数:
        同一个账号对象(``has_perm`` 缓存已清)。

    使用示例:
        ``self.staff = _grant(User.objects.create_user(phone=..., is_staff=True), "view_memory")``

    备注信息:
        记忆三页自 S8 起要 ``bot.view_memory``(只判 ``is_staff`` 的那个装饰器已经不够),
        所以这里必须显式授权,否则用例会红在「运营也 403」上。
    """
    from django.contrib.auth.models import Permission

    perm = Permission.objects.get(content_type__app_label="bot", codename=codename)
    user.user_permissions.add(perm)
    for attr in ("_perm_cache", "_user_perm_cache", "_group_perm_cache"):
        if hasattr(user, attr):
            delattr(user, attr)
    return user


class BotMemoryOpsTests(MemoryStoreTestCase):
    """运营台三页:权限、记忆查看与删除、危机处理、破甲列表。"""

    def setUp(self):
        """建运营账号、普通账号、绑定与一条记忆。"""
        super().setUp()
        self.staff = _grant(User.objects.create_user(phone="13900001009", is_staff=True),
                            "view_memory")
        self.mortal = User.objects.create_user(phone="13900001010")
        self.binding = _binding(self.mortal)
        self.point_id = self.seeded(self.binding, "她叫林夏", salience=5)

    def test_memory_pages_require_the_memory_permission(self):
        """只有 is_staff、没有 bot.view_memory:记忆页 403(与模型权限互不蕴含)。"""
        low = User.objects.create_user(phone="13900001011", is_staff=True)
        self.client.force_login(low)
        self.assertEqual(self.client.get("/ops/bots/memories/").status_code, 403)
        self.assertEqual(self.client.get("/ops/bots/crisis/").status_code, 200)
        self.assertEqual(self.client.get("/ops/bots/probes/").status_code, 200)

    def test_non_staff_is_forbidden(self):
        """三个页面都只给运营。"""
        self.client.force_login(self.mortal)
        for url in ("/ops/bots/memories/", "/ops/bots/crisis/", "/ops/bots/probes/"):
            self.assertEqual(self.client.get(url).status_code, 403, url)

    def test_memory_page_requires_explicit_binding(self):
        """不给参数时什么都不显示(记忆属隐私),给了才显示。"""
        self.client.force_login(self.staff)
        empty = self.client.get("/ops/bots/memories/")
        self.assertEqual(empty.status_code, 200)
        self.assertNotContains(empty, "她叫林夏")
        shown = self.client.get(f"/ops/bots/memories/?binding={self.binding.pk}")
        self.assertContains(shown, "她叫林夏")

    def test_operator_can_delete_and_clear(self):
        """运营能删一条、能清空(302 回列表页)。"""
        self.client.force_login(self.staff)
        resp = self.client.post(
            f"/ops/bots/memories/{self.binding.pk}/{self.point_id}/delete")
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.store.points, {})
        self.seeded(self.binding, "她又说了一件事", salience=3)
        cleared = self.client.post(f"/ops/bots/memories/{self.binding.pk}/clear",
                                   {"reason": "用户要求"})
        self.assertEqual(cleared.status_code, 302)
        self.assertEqual(self.store.points, {})

    def test_memory_page_lists_switch_audit_of_this_binding_only(self):
        """记忆页给运营看这个绑定的开关时间线,别的绑定/别的账号的行不会串进来。"""
        BotMemorySwitchEvent.objects.create(user_id=self.mortal.pk, binding_id=self.binding.pk,
                                            enabled=False)
        other = _binding(self.mortal, tag="other")
        BotMemorySwitchEvent.objects.create(user_id=self.mortal.pk, binding_id=other.pk,
                                            enabled=True)
        self.client.force_login(self.staff)
        resp = self.client.get(f"/ops/bots/memories/?binding={self.binding.pk}")
        self.assertEqual(resp.status_code, 200)
        events = list(resp.context["switch_events"])
        self.assertEqual([event.binding_id for event in events], [self.binding.pk])
        self.assertContains(resp, "记忆开关变更")

    def test_crisis_page_and_handle(self):
        """危机事件列表可看,处理后 handled_at 有值。"""
        event = BotCrisisEvent.objects.create(binding=self.binding, matched_terms=["想死"],
                                              action="template:ideation")
        self.client.force_login(self.staff)
        page = self.client.get("/ops/bots/crisis/")
        self.assertContains(page, "想死")
        resp = self.client.post(f"/ops/bots/crisis/{event.pk}/handle")
        self.assertEqual(resp.status_code, 302)
        event.refresh_from_db()
        self.assertIsNotNone(event.handled_at)
        self.assertEqual(event.handled_by, self.staff)

    def test_probes_page_lists_events(self):
        """破甲事件列表能打开并显示命中。"""
        BotProbeEvent.objects.create(binding=self.binding, matched_terms=["你是ai"],
                                     action="deny:identity")
        self.client.force_login(self.staff)
        page = self.client.get("/ops/bots/probes/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "你是ai")


@override_settings(BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class BotMemoryCommandTests(MemoryStoreTestCase):
    """命令:``bot_prune_memory`` 的 dry-run 与真裁剪、``bot_retry_turn`` 的重发与拒绝。"""

    def setUp(self):
        """建用户、绑定与两条记忆。"""
        super().setUp()
        self.user = User.objects.create_user(phone="13900001011")
        self.binding = _binding(self.user)
        self.seeded(self.binding, "过期的事", expires_days=-1)
        self.seeded(self.binding, "还记得的事", salience=4)
        self.session = BotSession.objects.create(binding=self.binding, seq=1)

    def test_prune_dry_run_keeps_data(self):
        """``--dry-run`` 只统计不删。"""
        call_command("bot_prune_memory", "--dry-run", verbosity=0)
        self.assertEqual(len(self.store.points), 2)
        call_command("bot_prune_memory", verbosity=0)
        self.assertEqual(len(self.store.points), 1)

    def test_retry_turn_resends_failed_reply(self):
        """``failed`` 的轮次带着已有正文重发,不重新调模型。"""
        config = BotModelConfig.objects.create(
            chat_base_url="https://wb.shiliu153.me/v1", chat_model="cn:hy4flash-free",
            chat_api_key_cipher=crypto.encrypt_secret("sk-unit-test"), is_default=True)
        services.record_probe(config.pk, True)
        turn = BotTurn.objects.create(
            binding=self.binding, session=self.session, user_msg_id=8001,
            user_text="在吗", bot_text="嗯,我在", status=BotTurn.Status.FAILED, error="im")
        with patch("im.tasks.send_text_to_user_now_with_id", return_value=(True, 9001)) as sent, \
                patch("bot.agent.nodes.generation.build_chat_model") as model, \
                patch("bot.tasks.extract_memory.apply_async"), \
                patch("bot.tasks._sleep"), \
                self.settings(BOT_ENABLED=True, BOT_SECRET_KEY=SECRET):
            call_command("bot_retry_turn", turn.pk, verbosity=0)
        model.assert_not_called()
        self.assertEqual(sent.call_args.args[2], "嗯,我在")
        turn.refresh_from_db()
        self.assertEqual(turn.status, BotTurn.Status.SENT)

    def test_retry_turn_refuses_sent_turn(self):
        """已发出的轮次默认不许重发(要 --force)。"""
        turn = BotTurn.objects.create(
            binding=self.binding, session=self.session, user_msg_id=8002,
            user_text="在吗", bot_text="嗯", status=BotTurn.Status.SENT)
        with self.assertRaises(CommandError):
            call_command("bot_retry_turn", turn.pk, verbosity=0)


@override_settings(BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class MemoryReembedCommandTests(MemoryStoreTestCase):
    """``bot_memory_reembed``:dry-run 只统计、幂等(第二次 updated=0)、失败计数。"""

    def setUp(self):
        """建用户、绑定,并放一条带向量、一条没有向量与一个画像点。"""
        super().setUp()
        self.user = User.objects.create_user(phone="13900001023")
        self.binding = _binding(self.user, tag="reembed")
        self.with_vector = self.seeded(self.binding, "她叫林夏", salience=4)
        self.without_vector = memory._new_point_id()
        self.store.upsert(self.without_vector, {
            "binding_id": self.binding.pk, "kind": "fact", "content": "她养了一只猫",
            "content_hash": memory.content_hash("她养了一只猫"), "tags": [],
            "salience": 3, "pinned": False, "use_count": 1,
            "created_at": memory._iso(self.now), "last_used_at": memory._iso(self.now),
            "expires_at": memory._iso(self.now + timedelta(days=365)),
        })
        self.card = memory.card_point_id(self.binding.pk)
        self.store.upsert(self.card, {
            "binding_id": self.binding.pk, "kind": memory.KIND_CARD, "card": {"city": "杭州"},
            "content_hash": "", "tags": [], "salience": 5, "pinned": True,
            "created_at": memory._iso(self.now), "last_used_at": memory._iso(self.now),
            "expires_at": "",
        })

    def test_dry_run_reports_and_keeps_data(self):
        """``--dry-run`` 只打印缺向量统计,一个点都不改。"""
        out = StringIO()
        call_command("bot_memory_reembed", "--dry-run", stdout=out)
        self.assertIn("scanned=3 missing=2 skipped=1", out.getvalue())
        self.assertIsNone(self.store.points[self.without_vector]["vector"])
        self.assertIsNone(self.store.points[self.card]["vector"])
        out = StringIO()
        call_command("bot_memory_reembed", "--dry-run", "--limit", "1", stdout=out)
        self.assertIn("scanned=1", out.getvalue())

    def test_reembed_fills_vectors_and_is_idempotent(self):
        """第一次补齐两个缺向量的点;第二次 ``updated=0``(幂等)。"""
        out = StringIO()
        call_command("bot_memory_reembed", stdout=out)
        self.assertIn("scanned=3 updated=2 skipped=1 failed=0", out.getvalue())
        for point_id in (self.without_vector, self.card):
            self.assertEqual(len(self.store.points[point_id]["vector"]), self.embeddings.dim)
        out = StringIO()
        call_command("bot_memory_reembed", stdout=out)
        self.assertIn("scanned=3 updated=0 skipped=3 failed=0", out.getvalue())
        self.assertIsNotNone(self.store.points[self.with_vector]["vector"])

    def test_legacy_migration_is_read_only_at_source_and_resumable(self):
        """从真实的一维集合分页复制到新集合，试跑不建库，重跑保留新画像。"""
        from qdrant_client import QdrantClient, models

        client = QdrantClient(":memory:")
        self.addCleanup(client.close)
        source = memory.QdrantStore(client=client, collection="bot_memory_v1")
        target = memory.QdrantStore(client=client)
        memory.set_store(target)
        client.create_collection(source.collection, vectors_config=models.VectorParams(
            size=1, distance=models.Distance.DOT))
        for point in self.store.scroll_all():
            source.upsert(point["id"], point["payload"], vector=[0.0])
        out = StringIO()
        call_command("bot_memory_reembed", "--from-legacy", "--dry-run", stdout=out)
        self.assertIn("scanned=3 missing=3 skipped=0", out.getvalue())
        self.assertFalse(client.collection_exists(target.collection))
        for expected in ("updated=3 skipped=0", "updated=0 skipped=3"):
            out = StringIO()
            call_command("bot_memory_reembed", "--from-legacy", "--batch-size", "2", stdout=out)
            self.assertIn(f"scanned=3 {expected} failed=0", out.getvalue())
            if "updated=3" in expected:
                target.set_payload(self.card, {"card": {"city": "上海"}})
        self.assertEqual(memory.load_card(self.binding)["city"], "上海")
        self.assertEqual(len(target.scroll_all()), 3)
        self.assertTrue(all(len(row["vector"]) == self.embeddings.dim
                            for row in target.scroll_all()))
        self.assertTrue(all(row["vector"] == [0.0] for row in source.scroll_all()))

    def test_batch_failure_counts_failed(self):
        """批量 embedding 挂了:失败数照实打印,点保持原样。"""
        class _Boom(FakeEmbeddings):
            """批量嵌入必抛错的假 embedding(单条查询仍可用)。"""

            def embed_documents(self, texts):
                raise RuntimeError("批量挂了")

        memory.set_embeddings(_Boom())
        out = StringIO()
        call_command("bot_memory_reembed", "--batch-size", "1", stdout=out)
        self.assertIn("scanned=3 updated=0 skipped=1 failed=2", out.getvalue())
        self.assertIsNone(self.store.points[self.without_vector]["vector"])

    def test_embedding_unavailable_is_command_error(self):
        """embedding 不可用 → ``CommandError``(不静默成功)。"""
        memory.set_embeddings(FailingEmbeddings())
        with self.assertRaises(CommandError):
            call_command("bot_memory_reembed", "--dry-run", stdout=StringIO())


@override_settings(BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class BotMemoryAuditTests(MemoryStoreTestCase):
    """``bot_memory_audit``:六条红旗、活跃排序与上限、JSON 与打印同源、全程不写库。"""

    def setUp(self):
        """建用户、绑定、会话,并准备一个临时目录放 JSON。"""
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp(prefix="bot-memory-audit-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.user = User.objects.create_user(phone="13900001012")
        self.binding = _binding(self.user)
        self.session = BotSession.objects.create(binding=self.binding, seq=1)
        self.msg_id = 9000

    def _audit(self, *args):
        """跑一次命令,同时取回 JSON 与 stdout(两者必须来自同一份数据)。

        参数说明:
            *args: 传给命令的参数(如 ``"--binding", "3"``)。

        返回参数:
            ``(payload, stdout)``:JSON 反序列化后的字典与打印出来的文本。

        使用示例:
            ``payload, out = self._audit("--days", "7")``

        备注信息:
            断言一律读 JSON:它就是打印的同一份数据,数字不会因为解析 stdout 而漂移。
        """
        path = Path(self.tmp) / "audit.json"
        out = StringIO()
        call_command("bot_memory_audit", *args, "--json", str(path), stdout=out)
        return json.loads(path.read_text(encoding="utf-8")), out.getvalue()

    def _other(self, phone):
        """再建一条独立绑定(每条红旗在自己的 binding 上验,互不干扰)。"""
        binding = _binding(User.objects.create_user(phone=phone))
        return binding, BotSession.objects.create(binding=binding, seq=1)

    def _turns(self, binding, session, count, *, minutes_ago=0):
        """造 ``count`` 轮用户轮次(时间落在 ``minutes_ago`` 分钟前)。"""
        rows = []
        for _ in range(count):
            self.msg_id += 1
            rows.append(BotTurn.objects.create(
                binding=binding, session=session, user_msg_id=self.msg_id,
                user_text="今天有点累,不想说话", status=BotTurn.Status.SENT))
        if minutes_ago:
            BotTurn.objects.filter(pk__in=[row.pk for row in rows]).update(
                created_at=self.now - timedelta(minutes=minutes_ago))
        return rows

    def _point(self, binding, content, *, kind="fact", salience=3, pinned=False,
               days_ago=0, expires_days=365, use_count=1):
        """往内存库里塞一条记忆(可指定 use_count 与创建时间)。"""
        created = self.now - timedelta(days=days_ago)
        point_id = memory._new_point_id()
        self.store.upsert(point_id, {
            "binding_id": binding.pk, "kind": kind, "content": content,
            "content_hash": memory.content_hash(content), "tags": [],
            "salience": salience, "pinned": pinned, "use_count": use_count,
            "created_at": memory._iso(created), "last_used_at": memory._iso(created),
            "expires_at": memory._iso(created + timedelta(days=expires_days)),
        })
        return point_id

    def _card(self, binding, card):
        """写一个画像点(字段与 ``memory.patch_card`` 同形)。"""
        self.store.upsert(memory.card_point_id(binding.pk), {
            "binding_id": binding.pk, "kind": memory.KIND_CARD, "card": card,
            "created_at": memory._iso(self.now), "last_used_at": memory._iso(self.now),
            "expires_at": "", "content_hash": "", "tags": [], "salience": 5, "pinned": True,
        })

    def test_no_memory_flag(self):
        """≥ 10 条用户轮次且一条记忆都没有 → ``no-memory``;9 条不报。"""
        self._turns(self.binding, self.session, 10)
        row = self._audit("--binding", str(self.binding.pk))[0]["bindings"][0]
        self.assertIn("no-memory", row["red_flags"])
        self.assertEqual(row["memory_total"], 0)

        quiet, quiet_session = self._other("13900001013")
        self._turns(quiet, quiet_session, 9)
        row = self._audit("--binding", str(quiet.pk))[0]["bindings"][0]
        self.assertNotIn("no-memory", row["red_flags"])

    def test_no_card_flag(self):
        """≥ 10 条轮次但画像点为空 → ``no-card``;补上画像就不报。"""
        self._turns(self.binding, self.session, 10)
        self._point(self.binding, "她叫林夏", salience=4)
        row = self._audit("--binding", str(self.binding.pk))[0]["bindings"][0]
        self.assertIn("no-card", row["red_flags"])
        self.assertNotIn("no-memory", row["red_flags"])
        self.assertEqual(row["card_present"], [])

        self._card(self.binding, {"name": "林夏", "city": "杭州"})
        row = self._audit("--binding", str(self.binding.pk))[0]["bindings"][0]
        self.assertNotIn("no-card", row["red_flags"])
        self.assertEqual(row["card_present"], ["name", "city"])
        self.assertIn("relationship", row["card_missing"])

    def test_cold_memory_flag(self):
        """高显著度 + 从未用过 + 创建超过 7 天 → ``cold-memory``;新写的或用过的不报。"""
        self._point(self.binding, "她在杭州做设计", salience=5, use_count=0, days_ago=8)
        row = self._audit("--binding", str(self.binding.pk))[0]["bindings"][0]
        self.assertIn("cold-memory", row["red_flags"])
        self.assertEqual(row["cold_count"], 1)

        fresh, _fresh_session = self._other("13900001014")
        self._point(fresh, "她在杭州做设计", salience=5, use_count=0, days_ago=2)
        row = self._audit("--binding", str(fresh.pk))[0]["bindings"][0]
        self.assertNotIn("cold-memory", row["red_flags"])
        self.assertEqual(row["cold_count"], 0)

        used, _used_session = self._other("13900001015")
        self._point(used, "她讨厌下雨天", salience=5, use_count=3, days_ago=30)
        row = self._audit("--binding", str(used.pk))[0]["bindings"][0]
        self.assertNotIn("cold-memory", row["red_flags"])

    def test_pinned_flood_flag(self):
        """置顶超过 10 条 → ``pinned-flood``;正好 10 条不报,打印只列前 6 条。"""
        for index in range(11):
            self._point(self.binding, f"置顶的第 {index} 件事", pinned=True)
        row = self._audit("--binding", str(self.binding.pk))[0]["bindings"][0]
        self.assertIn("pinned-flood", row["red_flags"])
        self.assertEqual(row["pinned_count"], 11)
        self.assertEqual(len(row["pinned"]), memory.PINNED_LIMIT)

        edge, _edge_session = self._other("13900001016")
        for index in range(10):
            self._point(edge, f"置顶的第 {index} 件事", pinned=True)
        row = self._audit("--binding", str(edge.pk))[0]["bindings"][0]
        self.assertNotIn("pinned-flood", row["red_flags"])

    def test_expired_only_flag(self):
        """全部记忆都过期 → ``expired-only``;补一条存活的就不报。"""
        self._point(self.binding, "早就该忘的事", expires_days=-1)
        row = self._audit("--binding", str(self.binding.pk))[0]["bindings"][0]
        self.assertIn("expired-only", row["red_flags"])
        self.assertNotIn("no-memory", row["red_flags"])
        self.assertEqual((row["memory_total"], row["memory_alive"]), (1, 0))

        self._point(self.binding, "还记得的事")
        row = self._audit("--binding", str(self.binding.pk))[0]["bindings"][0]
        self.assertNotIn("expired-only", row["red_flags"])
        self.assertEqual((row["memory_total"], row["memory_expired"]), (2, 1))

    def test_memory_off_flag(self):
        """关了记忆却还有记忆 → ``memory-off``;关着且没记忆时不误报。"""
        BotBinding.objects.filter(pk=self.binding.pk).update(memory_opt_out=True)
        row = self._audit("--binding", str(self.binding.pk))[0]["bindings"][0]
        self.assertTrue(row["memory_opt_out"])
        self.assertNotIn("memory-off", row["red_flags"])

        self._point(self.binding, "关掉之后不该再写进来的事")
        row = self._audit("--binding", str(self.binding.pk))[0]["bindings"][0]
        self.assertIn("memory-off", row["red_flags"])

    def test_selection_is_recent_first_and_limited(self):
        """无 ``--binding`` 时按最近活跃排序、``--limit`` 生效、窗口外的绑定不出现。"""
        older, older_session = self._other("13900001017")
        stale, stale_session = self._other("13900001018")
        self._turns(self.binding, self.session, 1, minutes_ago=1)
        self._turns(older, older_session, 1, minutes_ago=60)
        self._turns(stale, stale_session, 1, minutes_ago=60 * 24 * 10)

        payload, _ = self._audit("--days", "7", "--limit", "5")
        self.assertEqual([row["binding_id"] for row in payload["bindings"]],
                         [self.binding.pk, older.pk])

        payload, _ = self._audit("--days", "7", "--limit", "1")
        self.assertEqual([row["binding_id"] for row in payload["bindings"]], [self.binding.pk])
        self.assertEqual(payload["summary"]["bindings"], 1)

    def test_json_and_stdout_share_one_source(self):
        """``--json`` 的键与打印口径一致(同一份数据,不是两套取数)。"""
        self._turns(self.binding, self.session, 10)
        payload, out = self._audit("--binding", str(self.binding.pk))
        row = payload["bindings"][0]
        self.assertEqual(row["user_turns"], 10)
        self.assertIn("no-memory", row["red_flags"])
        self.assertIn(f"记忆 {row['memory_total']} 条", out)
        self.assertIn("红旗 no-memory", out)
        self.assertIn(f"窗口内用户轮次 {row['user_turns']}", out)
        self.assertEqual(payload["summary"]["flags"],
                         {flag: 1 for flag in row["red_flags"]})
        self.assertIn("no-memory", payload["summary"]["flags"])
        self.assertEqual(len(row["recent_user_texts"]), bot_memory_audit.RECENT_TURNS)
        for text in row["recent_user_texts"]:
            self.assertLessEqual(len(text), bot_memory_audit.TEXT_PREVIEW_CHARS)

    def test_command_never_writes(self):
        """抽检前后 ``BotTurn`` / ``BotBinding`` 的 ``updated_at`` 不变,内存库也不变。"""
        self._turns(self.binding, self.session, 10)
        self._point(self.binding, "她叫林夏", salience=4, pinned=True)
        self._card(self.binding, {"name": "林夏"})
        bindings_before = dict(BotBinding.objects.values_list("pk", "updated_at"))
        turns_before = dict(BotTurn.objects.values_list("pk", "updated_at"))
        points_before = copy.deepcopy(self.store.points)

        self._audit("--binding", str(self.binding.pk))
        self._audit("--days", "7")

        self.assertEqual(dict(BotBinding.objects.values_list("pk", "updated_at")),
                         bindings_before)
        self.assertEqual(dict(BotTurn.objects.values_list("pk", "updated_at")), turns_before)
        self.assertEqual(self.store.points, points_before)

    def test_unknown_binding_and_bad_arguments(self):
        """打错 id 或参数越界都直接报错,不打印一张空表。"""
        for args in (("--binding", "999999"), ("--days", "0"), ("--limit", "0")):
            with self.assertRaises(CommandError):
                call_command("bot_memory_audit", *args, stdout=StringIO())

    def test_store_down_is_an_error(self):
        """Qdrant 读不到时以 ``CommandError`` 退出,不静默成功。"""
        memory.set_store(FailingStore())
        with self.assertRaises(CommandError):
            call_command("bot_memory_audit", "--binding", str(self.binding.pk),
                         stdout=StringIO())


class MemoryRecallMetricTests(MemoryStoreTestCase):
    """召回条数直方图:每轮成功召回观测一次,值等于实际带上的条数。"""

    def test_recall_histogram_observes_count(self):
        """召回 2 条 → ``bot_memory_recalled_count`` 与 ``le=2`` 桶各 +1。"""
        user = User.objects.create_user(phone="13900001019")
        binding = _binding(user)
        before = metrics.REGISTRY.get_sample_value("bot_memory_recalled_count") or 0.0
        before_bucket = metrics.REGISTRY.get_sample_value(
            "bot_memory_recalled_bucket", {"le": "2.0"}) or 0.0
        self.seeded(binding, "她叫林夏,在杭州做设计", salience=4)
        self.seeded(binding, "她养了一只猫叫豆豆", salience=3)
        context = memory.retrieve(binding, "我叫什么", now=self.now)
        self.assertEqual(len(context.memories), 2)
        after = metrics.REGISTRY.get_sample_value("bot_memory_recalled_count") or 0.0
        after_bucket = metrics.REGISTRY.get_sample_value(
            "bot_memory_recalled_bucket", {"le": "2.0"}) or 0.0
        self.assertEqual(after - before, 1.0)
        self.assertEqual(after_bucket - before_bucket, 1.0)


class MemoryPurgeTests(MemoryStoreTestCase):
    """清空待办:注销登记全部绑定、重复入队幂等、孤儿对账与重试兜底。"""

    def setUp(self):
        """建一个用户:一条 active 绑定(两条记忆)与一条已解绑绑定(一条记忆)。"""
        super().setUp()
        self.user = User.objects.create_user(phone="13900001021")
        self.binding = _binding(self.user, tag="live")
        self.seeded(self.binding, "她叫林夏", salience=5)
        self.seeded(self.binding, "她养了一只猫", salience=3)
        self.closed = _binding(self.user, tag="gone")
        self.closed.status = BotBinding.Status.CLOSED
        self.closed.save(update_fields=["status"])
        self.seeded(self.closed, "解绑前记住的事", salience=4)

    def _points_of(self, binding_id):
        """从内存库里挑出属于某个绑定的点(用例断言「删干净了」)。"""
        return [entry["payload"] for entry in self.store.points.values()
                if int(entry["payload"].get("binding_id") or 0) == int(binding_id)]

    def test_account_delete_registers_every_binding_then_task_purges(self):
        """注销:两种状态的绑定都进待办,任务执行后每行 done、每个 binding 恰好删一次。"""
        user_id = self.user.id
        with patch("im.tasks.delete_account.delay") as im_delay, \
                patch("bot.tasks.bot_memory_purge.delay") as purge_delay, \
                self.captureOnCommitCallbacks(execute=True):
            delete_account(self.user)
        self.assertEqual(im_delay.call_count, 1)
        rows = list(BotMemoryPurge.objects
                    .filter(reason=BotMemoryPurge.Reason.ACCOUNT_DELETE).order_by("pk"))
        self.assertEqual({row.binding_id for row in rows},
                         {self.binding.pk, self.closed.pk})
        # 绑定行随 User 级联删掉了,待办行必须还在(这就是它不设外键的原因)
        self.assertFalse(BotBinding.objects.filter(user_id=user_id).exists())
        self.assertEqual(purge_delay.call_count, len(rows))

        with patch.object(self.store, "delete", side_effect=self.store.delete) as deleted:
            for row in rows:
                purge.execute(row)
        self.assertEqual({call.args[0] for call in deleted.call_args_list},
                         {self.binding.pk, self.closed.pk})
        self.assertEqual(self._points_of(self.binding.pk), [])
        self.assertEqual(self._points_of(self.closed.pk), [])
        self.assertEqual(BotMemoryPurge.objects
                         .filter(state=BotMemoryPurge.State.PENDING).count(), 0)

    def test_repeated_registration_keeps_one_row_and_rerun_is_harmless(self):
        """同一 (binding, reason) 只有一行;任务重跑返回 0 也算成功。"""
        first = purge.register([self.binding.pk, self.binding.pk],
                               BotMemoryPurge.Reason.USER_CLEAR, user_id=self.user.pk)
        again = purge.register([self.binding.pk], BotMemoryPurge.Reason.USER_CLEAR,
                               user_id=self.user.pk)
        self.assertEqual(first, again)
        self.assertEqual(BotMemoryPurge.objects.count(), 1)

        row = BotMemoryPurge.objects.get(pk=first[0])
        self.assertEqual(purge.execute(row), 2)
        row.refresh_from_db()
        self.assertEqual(row.state, BotMemoryPurge.State.DONE)
        self.assertIsNotNone(row.done_at)
        self.assertEqual(row.attempts, 1)
        # 重跑:删到 0 条也算成功,不报错(同一条待办复用,不新增行)
        self.assertEqual(purge.execute(row), 0)
        self.assertEqual(BotMemoryPurge.objects.count(), 1)
        row.refresh_from_db()
        self.assertEqual(row.state, BotMemoryPurge.State.DONE)

    def test_done_row_clears_new_memories_on_second_request(self):
        """``done`` 的行被复用:(binding, reason) 只有一条,但第二次请求的新记忆照样删掉。"""
        row = BotMemoryPurge.objects.get(
            pk=purge.register([self.binding.pk], BotMemoryPurge.Reason.UNBIND_PURGE)[0])
        purge.execute(row)                        # 第一次:清空当时的 2 条
        self.seeded(self.binding, "清空之后又聊的事", salience=4)
        self.assertEqual(len(self._points_of(self.binding.pk)), 1)
        again = purge.register([self.binding.pk], BotMemoryPurge.Reason.UNBIND_PURGE)
        self.assertEqual(again, [row.pk])         # 复用同一行,不新增
        self.assertEqual(purge.execute_id(again[0]), 1)
        self.assertEqual(self._points_of(self.binding.pk), [])

    def test_purge_missing_row_is_not_an_error(self):
        """待办行被人工删掉后任务再跑一次:按已完成处理,不抛。"""
        self.assertEqual(purge.execute_id(999999), 0)

    def test_orphans_lists_without_deleting_then_apply_registers(self):
        """孤儿点先看得见;``--apply`` 只登记待办,不直接删点。"""
        orphan_point = memory._new_point_id()
        self.store.upsert(orphan_point, {"binding_id": 999999, "kind": "fact",
                                         "content": "没有归属的记忆", "tags": [],
                                         "salience": 3, "pinned": False})
        out = StringIO()
        call_command("bot_memory_orphans", stdout=out)
        self.assertIn("999999", out.getvalue())
        self.assertEqual(BotMemoryPurge.objects.count(), 0)
        self.assertIn(orphan_point, self.store.points)

        with patch("bot.tasks.bot_memory_purge.delay") as queued:
            call_command("bot_memory_orphans", "--apply", stdout=out)
        row = BotMemoryPurge.objects.get(reason=BotMemoryPurge.Reason.ORPHAN_AUDIT)
        self.assertEqual(row.binding_id, 999999)
        self.assertEqual(row.state, BotMemoryPurge.State.PENDING)
        self.assertEqual(queued.call_count, 1)
        # --apply 只登记:点还在,等任务删
        self.assertIn(orphan_point, self.store.points)

        purge.execute(row)
        self.assertNotIn(orphan_point, self.store.points)
        self.assertEqual(len(self._points_of(self.binding.pk)), 2)

    def test_orphans_command_fails_loudly_when_store_down(self):
        """Qdrant 不可用时报错退出,不静默返回「0 个孤儿」。"""
        memory.set_store(FailingStore())
        with self.assertRaises(CommandError):
            call_command("bot_memory_orphans", stdout=StringIO())

    def test_purge_pending_picks_up_exhausted_retries(self):
        """任务重试穷尽后待办仍是 pending,兜底命令能再删成。"""
        purge_id = purge.register([self.binding.pk], BotMemoryPurge.Reason.ACCOUNT_DELETE)[0]
        row = BotMemoryPurge.objects.get(pk=purge_id)
        memory.set_store(FailingStore())
        for _ in range(3):
            with self.assertRaises(memory.MemoryUnavailable):
                purge.execute(row)
        row.refresh_from_db()
        self.assertEqual(row.state, BotMemoryPurge.State.PENDING)
        self.assertEqual(row.attempts, 3)
        self.assertTrue(row.last_error)

        memory.set_store(self.store)
        out = StringIO()
        call_command("bot_memory_purge_pending", "--limit", "10", stdout=out)
        row.refresh_from_db()
        self.assertEqual(row.state, BotMemoryPurge.State.DONE)
        self.assertIsNotNone(row.done_at)
        self.assertEqual(row.last_error, "")
        self.assertEqual(self._points_of(self.binding.pk), [])

    def test_purge_pending_reports_failure_with_nonzero_exit(self):
        """兜底命令遇到存储不可用:非零退出,待办保持 pending。"""
        purge_id = purge.register([self.binding.pk], BotMemoryPurge.Reason.ACCOUNT_DELETE)[0]
        memory.set_store(FailingStore())
        with self.assertRaises(CommandError):
            call_command("bot_memory_purge_pending", stdout=StringIO())
        self.assertEqual(BotMemoryPurge.objects.get(pk=purge_id).state,
                         BotMemoryPurge.State.PENDING)


class MemoryPurgeApiTests(APITestCase):
    """用户侧清空记忆的失败口径:存储坏了 503(不再是 204),一条都没有仍然 204。"""

    def setUp(self):
        """建用户、绑定与一条记忆,并登录。"""
        cache.clear()
        self.store, self.embeddings = _install_memory(self)
        self.user = User.objects.create_user(phone="13900001022")
        self.binding = _binding(self.user, tag="api")
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {SessionRefreshToken.for_user(self.user).access_token}")

    def _seed(self, content):
        """塞一条记忆(绕过抽取)。"""
        self.store.upsert(memory._new_point_id(), {
            "binding_id": self.binding.pk, "kind": "fact", "content": content,
            "content_hash": memory.content_hash(content), "tags": [], "salience": 3,
            "pinned": False, "created_at": memory._iso(timezone.now()),
            "expires_at": memory._iso(timezone.now() + timedelta(days=365)),
        })

    def test_clear_with_store_down_returns_503_and_keeps_pending(self):
        """存储坏了:503(不再是「删了 0 条」的 204),留下待办行并排队重试。"""
        self._seed("她叫林夏")
        memory.set_store(FailingStore())
        with patch("bot.tasks.bot_memory_purge.delay") as queued:
            resp = self.client.delete("/api/v1/bots/memories")
        self.assertEqual(resp.status_code, 503)
        row = BotMemoryPurge.objects.get(binding_id=self.binding.pk,
                                         reason=BotMemoryPurge.Reason.USER_CLEAR)
        self.assertEqual(row.state, BotMemoryPurge.State.PENDING)
        self.assertTrue(row.last_error)
        queued.assert_called_once_with(row.pk)

    def test_clear_with_no_memories_is_204(self):
        """一条都没有也算成功:204,待办行直接 done。"""
        resp = self.client.delete("/api/v1/bots/memories")
        self.assertEqual(resp.status_code, 204)
        row = BotMemoryPurge.objects.get(binding_id=self.binding.pk,
                                         reason=BotMemoryPurge.Reason.USER_CLEAR)
        self.assertEqual(row.state, BotMemoryPurge.State.DONE)

    def test_unbind_with_purge_registers_and_clears(self):
        """``?purge=1``:待办行入表并同步删掉,204(解绑本身不因清空失败而失败)。"""
        self._seed("她叫林夏")
        with patch("bot.views.close_binding.delay"), \
                self.captureOnCommitCallbacks(execute=True):
            resp = self.client.delete("/api/v1/bots/bind?purge=1")
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(self.store.points, {})
        row = BotMemoryPurge.objects.get(binding_id=self.binding.pk,
                                         reason=BotMemoryPurge.Reason.UNBIND_PURGE)
        self.assertEqual(row.state, BotMemoryPurge.State.DONE)

    def test_unbind_with_purge_when_store_down_still_204_and_queues_retry(self):
        """存储坏了也只记日志 + 排队重试:解绑是主诉求,照旧 204。"""
        self._seed("她叫林夏")
        memory.set_store(FailingStore())
        with patch("bot.views.close_binding.delay"), \
                patch("bot.tasks.bot_memory_purge.delay") as queued, \
                self.captureOnCommitCallbacks(execute=True):
            resp = self.client.delete("/api/v1/bots/bind?purge=1")
        self.assertEqual(resp.status_code, 204)
        row = BotMemoryPurge.objects.get(binding_id=self.binding.pk,
                                         reason=BotMemoryPurge.Reason.UNBIND_PURGE)
        self.assertEqual(row.state, BotMemoryPurge.State.PENDING)
        queued.assert_called_once_with(row.pk)


class MemorySwitchApiTests(APITestCase):
    """开关审计与「清空 / 解绑清空」连摘要一起清:两个接口口径各钉一遍。

    设计要点:
        1. **审计只认真正的变更**:同一个值重复提交不写行 —— 用例先改一次、再提交同一个值、
          再改回来,按行数与 ``enabled`` 序列两侧都钉住;
        2. 只审计记忆开关:``proactive_enabled`` 变更不写记忆审计(这张表的名字与语义都只讲记忆);
        3. ``purge=1`` 与「清空记忆」都必须把层 B(摘要)与层 C(记忆点)一起清掉,而
           ``BotSession`` / ``BotTurn`` 行**还在**(对话记录是另一条保留策略)。
    """

    def setUp(self):
        """建用户、绑定、一段带摘要的会话与一条记忆,并登录。"""
        cache.clear()
        self.store, self.embeddings = _install_memory(self)
        self.user = User.objects.create_user(phone="13900001032")
        self.binding = _binding(self.user, tag="switch")
        self.session = BotSession.objects.create(binding=self.binding, seq=1, ended_at=timezone.now())
        self.session.summary = "上一段聊了工作压力"
        self.session.save(update_fields=["summary"])
        self.turn = BotTurn.objects.create(binding=self.binding, session=self.session,
                                           user_msg_id=8101, user_text="最近好累",
                                           bot_text="怎么了", status=BotTurn.Status.SENT)
        self.store.upsert(memory._new_point_id(), {
            "binding_id": self.binding.pk, "kind": "fact", "content": "她养了一只叫豆豆的猫",
            "content_hash": memory.content_hash("她养了一只叫豆豆的猫"), "tags": [],
            "salience": 4, "pinned": True, "created_at": memory._iso(timezone.now()),
            "expires_at": memory._iso(timezone.now() + timedelta(days=365)),
        })
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {SessionRefreshToken.for_user(self.user).access_token}")

    def test_every_real_switch_change_writes_one_audit_row(self):
        """改一次写一条;提交同一个值不写;改回来再写一条。"""
        first = self.client.patch("/api/v1/bots/binding", {"memory_enabled": False}, format="json")
        self.assertEqual(first.status_code, 200)
        rows = list(BotMemorySwitchEvent.objects.order_by("pk"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].binding_id, self.binding.pk)
        self.assertEqual(rows[0].user_id, self.user.pk)
        self.assertFalse(rows[0].enabled)
        self.assertIsNotNone(rows[0].created_at)

        again = self.client.patch("/api/v1/bots/binding", {"memory_enabled": False}, format="json")
        self.assertEqual(again.status_code, 200)
        self.assertEqual(BotMemorySwitchEvent.objects.count(), 1)

        back = self.client.patch("/api/v1/bots/binding", {"memory_enabled": True}, format="json")
        self.assertEqual(back.status_code, 200)
        self.assertEqual([row.enabled for row in
                          BotMemorySwitchEvent.objects.order_by("pk")], [False, True])

    def test_proactive_switch_is_not_audited_as_memory_change(self):
        """只改主动消息开关不写记忆审计(它不进这张表)。"""
        resp = self.client.patch("/api/v1/bots/binding", {"proactive_enabled": False},
                                 format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(BotMemorySwitchEvent.objects.count(), 0)

    def test_unbind_with_purge_clears_summary_and_points(self):
        """``?purge=1`` 之后摘要与记忆点都读不到,但会话行还在。"""
        with patch("bot.views.close_binding.delay"), \
                self.captureOnCommitCallbacks(execute=True):
            resp = self.client.delete("/api/v1/bots/bind?purge=1")
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(self.store.points, {})
        self.session.refresh_from_db()
        self.assertEqual(self.session.summary, "")
        self.assertTrue(BotSession.objects.filter(pk=self.session.pk).exists())
        self.assertTrue(BotTurn.objects.filter(pk=self.turn.pk).exists())

    def test_clear_memories_clears_summary_too(self):
        """「清空记忆」也清层 B:接口口径与 ``purge=1`` 一致。"""
        resp = self.client.delete("/api/v1/bots/memories")
        self.assertEqual(resp.status_code, 204)
        self.assertEqual(self.store.points, {})
        self.session.refresh_from_db()
        self.assertEqual(self.session.summary, "")
        self.assertTrue(BotTurn.objects.filter(pk=self.turn.pk).exists())
        self.assertTrue(BotSession.objects.filter(pk=self.session.pk).exists())
