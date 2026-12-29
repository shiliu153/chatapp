"""知识库向量化测试:切分、版本流、向量检索、引用校验、评测与命令。

设计要点:
    1. **不访问 4C8G**:用确定性假 embedding + 内存 Qdrant(``QdrantClient(":memory:")``)
       构造 ``QdrantVectorStore``,通过 ``retrievers.set_vector_store`` 注入;
    2. **版本与撤回是主线**:先发布再检索,撤回后同一问题立刻变成「无证据」;
       发送前 / 重试前都复查当前发布版本;
    3. **引用只走后端**:模型返回的 ``source_ids`` 必须属于本轮短编号;缺引用、伪造编号、
       出现网址、版本失效都回固定提示。
"""

import json
import math
import re
import tempfile
import zlib
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from langchain_core.embeddings import Embeddings
from langchain_qdrant import QdrantVectorStore
from qdrant_client import QdrantClient, models

from accounts.models import User

from . import evaluation, knowledge
from .agent import retrievers
from .agent.graph import run_turn
from .agent.state import TurnBudget
from .models import (BotBinding, BotInstance, BotModelConfig, BotPersona, BotSession,
                     BotTurn, KnowledgeArticle, KnowledgeChunk)

SECRET = "unit-test-secret-key-0123456789abcdef"
CORPUS = Path(settings.BASE_DIR) / "bot" / "data" / "knowledge" / "corpus"
EVAL_SET = Path(settings.BASE_DIR) / "bot" / "data" / "eval" / "knowledge.json"
MEMORY_QUESTION = "关闭记忆后,以前聊过的内容还在吗?"
NO_EVIDENCE_QUESTION = "会员到期会自动续费吗?"
EMBED_DIM = 256


class FakeEmbeddings(Embeddings):
    """确定性假 embedding:字符二元组哈希到固定维度(不依赖 4C8G)。"""

    def __init__(self, dim=EMBED_DIM):
        """记下维度。

        参数说明:
            dim: 向量维度。

        返回参数:
            无返回值。
        """
        self.dim = dim

    def _vec(self, text):
        """把一段文本变成归一化的词频向量。"""
        vec = [0.0] * self.dim
        clean = re.sub(r"\s+", "", str(text or "").lower())
        for index in range(len(clean) - 1):
            pair = clean[index:index + 2]
            vec[zlib.crc32(pair.encode("utf-8")) % self.dim] += 1.0
        norm = math.sqrt(sum(value * value for value in vec)) or 1.0
        return [value / norm for value in vec]

    def embed_documents(self, texts):
        """批量嵌入文档。

        参数说明:
            texts: 文本列表。

        返回参数:
            向量列表。
        """
        return [self._vec(text) for text in texts]

    def embed_query(self, text):
        """嵌入一条查询。

        参数说明:
            text: 查询文本。

        返回参数:
            向量。
        """
        return self._vec(text)


def _persona():
    """取或造一个最小可用的原型。"""
    persona, _ = BotPersona.objects.get_or_create(
        slug="xiaoman", version=1,
        defaults={"gender": BotPersona.Gender.FEMALE, "age": 25,
                  "occupations": ["插画师"], "avatar_pool": ["xiaoman-1.webp"],
                  "tagline": "一个愿意听你说话的树洞"},
    )
    return persona


def _binding(user, tag="a"):
    """给某个用户建一条绑定。"""
    instance = BotInstance.objects.create(
        user=User.objects.create_user(phone=f"bot-p1-{user.pk:04d}-{tag}"),
        persona=_persona(), display_name=f"林夏-{user.pk}-{tag}", city="绍兴",
        occupation="插画师",
    )
    return BotBinding.objects.create(user=user, instance=instance, agent_enabled=True)


def _config():
    """建一条模型配置(测试里模型被注入)。"""
    return BotModelConfig.objects.create(
        chat_base_url="https://api.example.com/v1", chat_model="fake-model", is_default=True)


def _all_content(messages):
    """把 LangChain 消息数组的 content 拼起来。"""
    return "\n".join(str(getattr(item, "content", "") or "") for item in messages)


class FakeChatModel:
    """按脚本返回文本的假模型(可挂钩子模拟竞态)。"""

    def __init__(self, *replies, on_call=None):
        """构造假模型。

        参数说明:
            replies: 依次返回的文本。
            on_call: 每次调用前的回调 ``on_call(index, model)``。
        """
        self.replies = list(replies) or ['{"bubbles": ["嗯"], "mood": 4}']
        self.on_call = on_call
        self.calls = 0
        self.messages = []

    def invoke(self, messages):
        """返回一条 ``AIMessage`` 并记录收到的消息。

        参数说明:
            messages: 本次调用收到的消息数组。

        返回参数:
            ``AIMessage``。
        """
        from langchain_core.messages import AIMessage

        index = self.calls
        self.calls += 1
        self.messages.append(list(messages))
        if self.on_call is not None:
            self.on_call(index, self)
        text = self.replies[min(index, len(self.replies) - 1)]
        return AIMessage(content=text,
                         usage_metadata={"input_tokens": 10, "output_tokens": 5,
                                         "total_tokens": 15})


def _make_store():
    """建一个内存 Qdrant 的 ``QdrantVectorStore`` 并注入为 knowledge 向量库。"""
    client = QdrantClient(":memory:")
    name = "bot_knowledge_test"
    client.create_collection(collection_name=name, vectors_config=models.VectorParams(
        size=EMBED_DIM, distance=models.Distance.COSINE))
    store = QdrantVectorStore(client=client, collection_name=name, embedding=FakeEmbeddings())
    retrievers.set_vector_store("knowledge", store)
    return store


class _VectorMixin:
    """用例公共部分:内存向量库、清理注入、发布夹具文章。"""

    def _prepare(self, publish=True):
        """初始化内存向量库并(可选)发布夹具文章。"""
        cache.clear()
        # 假 embedding 的余弦分数和真实 bge-m3 不可比(真实评测门槛 0.66):2026-12-29
        # 语料按真实 UI 重写后,夹具测试里相关最高 0.37、无关最高 0.21,故在测试内固定 0.35。
        override = override_settings(BOT_KNOWLEDGE_MIN_SIMILARITY=0.35)
        override.enable()
        self.addCleanup(override.disable)
        retrievers.reset_vector_stores()
        self.addCleanup(retrievers.reset_vector_stores)
        self.store = _make_store()
        if publish:
            versions = knowledge.import_source(str(CORPUS))
            knowledge.publish_versions(versions)
            return versions
        return {}


class ChunkingTests(TestCase):
    """Markdown 切分:约 300–500 字、保留小节路径、问答对与条件例外不拆。"""

    def test_headings_and_section_path_are_kept(self):
        """二级标题成为小节路径,一级标题不进路径。"""
        chunks = knowledge.chunk_markdown("# 标题\n\n## 关闭与清空\n\n第一段正文。\n")
        self.assertTrue(chunks)
        self.assertEqual(chunks[0]["section_path"], "关闭与清空")
        self.assertIn("第一段正文", chunks[0]["content"])

    def test_long_section_is_split_near_target_size(self):
        """超长小节被切成多段,每段不超过 500 字且不至于过短。"""
        sentence = "关闭记忆以后,聊天记录仍然保留在会话里,长期记忆不再读取。" * 4
        paragraphs = [f"第{index}段。" + sentence for index in range(8)]
        markdown = "# 长文\n\n## 长段落\n\n" + "\n\n".join(paragraphs)
        chunks = knowledge.chunk_markdown(markdown)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk["content"]), knowledge.MAX_CHARS)
            self.assertGreater(len(chunk["content"]), 100)

    def test_qa_pair_stays_together_even_if_long(self):
        """问答对超过 500 但不超过硬上限时整块保留,不被切成半句。"""
        question = "问:关闭记忆后以前聊过的内容还在吗?"
        answer = "答:" + "在,关闭记忆只是不再读取长期记忆,聊天记录不会因此被删除。" * 20
        markdown = "# 问答\n\n## 常见问题\n\n" + question + "\n" + answer
        chunks = knowledge.chunk_markdown(markdown)
        self.assertEqual(len(chunks), 1)
        self.assertIn("问:", chunks[0]["content"])
        self.assertIn("答:", chunks[0]["content"])
        self.assertLessEqual(len(chunks[0]["content"]), knowledge.HARD_MAX_QA_CHARS)

    def test_exception_block_merges_with_previous(self):
        """条件例外块尽量跟着前文,不单独切成一段。"""
        base = "如果对方拉黑了你,你们互相看不到对方的资料和动态。" * 4
        exception = "如果只是屏蔽了对方的动态,私聊不受影响,可以在隐私设置里撤销。"
        markdown = "# 例外\n\n## 拉黑\n\n" + base + "\n\n" + exception
        chunks = knowledge.chunk_markdown(markdown)
        joined = "".join(chunk["content"] for chunk in chunks)
        self.assertIn(exception[:12], joined)
        self.assertTrue(any(exception[:12] in chunk["content"] for chunk in chunks))

    def test_duplicate_chunks_are_dropped_by_digest(self):
        """同一篇文章里内容重复的片段只留一条(内容摘要去重)。"""
        body = "重复的说明文字。" * 40
        markdown = "# 重复\n\n## 甲\n\n" + body + "\n\n## 乙\n\n" + body
        chunks = knowledge.chunk_markdown(markdown)
        digests = [chunk["content_digest"] for chunk in chunks]
        self.assertEqual(len(digests), len(set(digests)))
        self.assertEqual(len(chunks), 1)


class SourceValidationTests(TestCase):
    """知识来源校验:只认显式 manifest 的本地 Markdown / 纯文本。"""

    def setUp(self):
        """清缓存。"""
        cache.clear()

    def test_fixture_corpus_loads(self):
        """夹具目录能读出全部文章,每篇都有片段。"""
        specs = knowledge.load_source(str(CORPUS))
        self.assertEqual(len(specs), 8)
        for spec in specs:
            self.assertTrue(spec["chunks"])
            self.assertTrue(spec["title"])

    def test_url_and_bare_directory_are_rejected(self):
        """不抓 URL、不整仓扫描:没有 manifest 的目录与 URL 都拒绝。"""
        with self.assertRaises(knowledge.KnowledgeSourceError):
            knowledge.load_source("https://example.com/help.md")
        with self.assertRaises(knowledge.KnowledgeSourceError):
            knowledge.load_source(str(Path(settings.BASE_DIR) / "bot"))
        with self.assertRaises(knowledge.KnowledgeSourceError):
            knowledge.load_source(str(Path(settings.BASE_DIR).parent / "docs" / "ops"))

    def test_manifest_cannot_escape_directory_or_use_binary_suffix(self):
        """manifest 不能引用目录外的文件,也不接受 .exe 之类的后缀。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "corpus"
            base.mkdir()
            (Path(tmp) / "outside.md").write_text("# 外部\n\n正文", encoding="utf-8")
            (base / "manifest.json").write_text(json.dumps({
                "articles": [{"slug": "outside", "title": "外部", "file": "../outside.md"}]
            }), encoding="utf-8")
            with self.assertRaises(knowledge.KnowledgeSourceError):
                knowledge.load_source(str(base))
            (base / "bad.exe").write_text("x", encoding="utf-8")
            (base / "manifest.json").write_text(json.dumps({
                "articles": [{"slug": "bad", "title": "坏文件", "file": "bad.exe"}]
            }), encoding="utf-8")
            with self.assertRaises(knowledge.KnowledgeSourceError):
                knowledge.load_source(str(base))

    def test_import_is_idempotent_and_new_content_bumps_version(self):
        """同内容重复导入不产生新版本;内容变了才建下一个候选版本。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "one.md").write_text(
                "# 帮助\n\n## 第一节\n\n关闭记忆以后聊天记录还在。" * 10, encoding="utf-8")
            (base / "manifest.json").write_text(json.dumps({
                "articles": [{"slug": "one", "title": "帮助", "file": "one.md"}]
            }), encoding="utf-8")
            first = knowledge.import_source(str(base))
            second = knowledge.import_source(str(base))
            self.assertEqual(first["one"], 1)
            self.assertEqual(second["one"], 1)
            article = KnowledgeArticle.objects.get(slug="one")
            self.assertEqual(article.status, KnowledgeArticle.Status.DRAFT)
            self.assertEqual(article.published_version, 0)
            self.assertEqual(KnowledgeChunk.objects.filter(article=article, version=1).count(),
                             KnowledgeChunk.objects.filter(article=article).count())
            (base / "one.md").write_text(
                "# 帮助\n\n## 第一节\n\n关闭记忆以后聊天记录仍然保留,长期记忆不再读取。" * 10,
                encoding="utf-8")
            third = knowledge.import_source(str(base))
            self.assertEqual(third["one"], 2)
            article.refresh_from_db()
            self.assertEqual(article.latest_version, 2)


class _PublishedMixin(_VectorMixin):
    """发布夹具文章的公共初始化。"""

    def setUp(self):
        """清缓存、建内存向量库、发布夹具文章、建一个绑定。"""
        self.versions = self._prepare()
        self.user = User.objects.create_user(phone="13900003101")
        self.binding = _binding(self.user)


class PublishWithdrawTests(_PublishedMixin, TestCase):
    """版本流:发布原子切换、撤回立即失效、回切旧版本、旧向量清理。"""

    def test_publish_makes_evidence_available(self):
        """发布后检索有证据,引用文本是「依据《标题》· 小节」。"""
        retrieval = knowledge.retrieve(MEMORY_QUESTION)
        self.assertEqual(retrieval.kind, knowledge.KIND_EVIDENCE)
        self.assertTrue(retrieval.chunks)
        self.assertTrue(retrieval.chunks[0].citation.startswith("依据《记忆设置》"))
        self.assertEqual(retrieval.version_key, knowledge.current_version_key())

    def test_withdraw_invalidates_old_chunks_immediately(self):
        """撤回后旧片段立即失去引用资格(检索按新版本指纹过滤,旧点不可达)。"""
        before = knowledge.retrieve(MEMORY_QUESTION)
        self.assertEqual(before.kind, knowledge.KIND_EVIDENCE)
        knowledge.withdraw_article("memory-settings")
        after = knowledge.retrieve(MEMORY_QUESTION)
        self.assertNotEqual(after.kind, knowledge.KIND_EVIDENCE)
        self.assertEqual(after.kind, knowledge.KIND_NO_EVIDENCE)

    def test_withdraw_keeps_other_articles_searchable(self):
        """撤回一篇后，其余文章要能按新指纹立即检索。"""
        knowledge.withdraw_article("profile-photos")
        self.assertEqual(knowledge.retrieve(MEMORY_QUESTION).kind, knowledge.KIND_EVIDENCE)

    def test_evidence_still_valid_turns_false_after_withdraw(self):
        """取回的片段在撤回后复查为失效(发送前检查的依据)。"""
        retrieval = knowledge.retrieve(MEMORY_QUESTION)
        self.assertTrue(knowledge.evidence_still_valid(retrieval))
        knowledge.withdraw_article("memory-settings")
        self.assertFalse(knowledge.evidence_still_valid(retrieval))

    def test_rollback_restores_previous_version(self):
        """回切旧版本后检索回到旧内容;新版本片段不再进入结果。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "one.md").write_text(
                "# 报销设置\n\n## 第一节\n\n报销设置在哪里查看:报销设置旧版本内容。" * 8,
                encoding="utf-8")
            (base / "manifest.json").write_text(json.dumps({
                "articles": [{"slug": "rollback-one", "title": "报销设置", "file": "one.md"}]
            }), encoding="utf-8")
            v1 = knowledge.import_source(str(base))["rollback-one"]
            knowledge.publish_versions({"rollback-one": v1})
            question = "报销设置在哪里查看?"
            first = knowledge.retrieve(question)
            self.assertIn("旧版本内容", first.chunks[0].content)
            (base / "one.md").write_text(
                "# 报销设置\n\n## 第一节\n\n报销设置在哪里查看:报销设置新版本内容。" * 8,
                encoding="utf-8")
            v2 = knowledge.import_source(str(base))["rollback-one"]
            self.assertGreater(v2, v1)
            knowledge.publish_versions({"rollback-one": v2})
            second = knowledge.retrieve(question)
            self.assertIn("新版本内容", second.chunks[0].content)
            knowledge.publish_versions({"rollback-one": v1})
            third = knowledge.retrieve(question)
            self.assertIn("旧版本内容", third.chunks[0].content)
            self.assertNotIn("新版本内容", "\n".join(c.content for c in third.chunks))

    def test_publish_missing_version_raises(self):
        """发布不存在的版本要报错,不能悄悄把文章标成已发布。"""
        with self.assertRaises(knowledge.KnowledgeNotFound):
            knowledge.publish_versions({"memory-settings": 99})
        self.assertEqual(KnowledgeArticle.objects.get(slug="memory-settings").published_version,
                         self.versions["memory-settings"])

    def test_purge_task_deletes_old_version_points(self):
        """异步清理任务删掉指定版本指纹的向量点。"""
        from . import tasks

        key = knowledge.current_version_key()
        self.assertEqual(knowledge.purge_vector_index(""), 0)
        self.assertEqual(tasks.purge_knowledge_index(""), "empty")
        self.assertEqual(tasks.purge_knowledge_index(key), "active")
        knowledge.withdraw_article("memory-settings")
        self.assertEqual(tasks.purge_knowledge_index(key), "purged")
        self.assertEqual(tasks.purge_knowledge_index(key), "purged")


class RetrievalTests(_PublishedMixin, TestCase):
    """向量检索:最小查询与 PII 剥离、产品问题门、相似度阈值、冲突判定与过滤。"""

    def test_minimize_query_strips_pii_and_fillers(self):
        """最小查询去掉手机号 / 邮箱等个人信息与寒暄虚词。"""
        raw = "你好,我的手机号是 13812345678,邮箱 a.b@example.com,请问关闭记忆后聊天记录还在吗?"
        query = knowledge.minimize_query(raw)
        self.assertNotIn("13812345678", query)
        self.assertNotIn("@", query)
        self.assertNotIn("请问", query)
        self.assertIn("记忆", query)
        self.assertIn("聊天记录", query)
        self.assertEqual(knowledge.minimize_query("你好 13812345678"), "")

    def test_product_gate_skips_vector_store_without_touching_it(self):
        """普通陪聊不触发检索(不碰向量库)。"""
        with patch("bot.agent.retrievers.get_vector_store") as get_store:
            result = knowledge.retrieve("今天好累啊")
        self.assertEqual(result.kind, knowledge.KIND_CHAT)
        get_store.assert_not_called()

    def test_vector_retrieval_returns_evidence_with_short_ids(self):
        """产品问题走向量检索:返回 evidence、短编号与引用文本。"""
        result = knowledge.retrieve(MEMORY_QUESTION)
        self.assertEqual(result.kind, knowledge.KIND_EVIDENCE)
        self.assertEqual(result.chunks[0].short_id, "1")
        self.assertTrue(result.chunks[0].citation.startswith("依据《记忆设置》"))
        self.assertGreater(result.chunks[0].score, 0)

    def test_retrieval_never_calls_model(self):
        """检索不调模型(只调 embedding / Qdrant)。"""
        with patch("bot.agent.models.build_chat_model") as model:
            result = knowledge.retrieve(MEMORY_QUESTION)
        model.assert_not_called()
        self.assertEqual(result.kind, knowledge.KIND_EVIDENCE)

    def test_incomplete_question_asks_for_more_instead_of_guessing(self):
        """只剩一个主题词的残缺问题 → no_evidence(incomplete),回固定追问。"""
        result = knowledge.retrieve("记忆")
        self.assertEqual(result.kind, knowledge.KIND_NO_EVIDENCE)
        self.assertEqual(result.reason, "incomplete")

    def test_no_evidence_product_question_returns_no_evidence(self):
        """产品问题但知识库没有对应内容 → no_evidence(不是 chat)。"""
        result = knowledge.retrieve(NO_EVIDENCE_QUESTION)
        self.assertEqual(result.kind, knowledge.KIND_NO_EVIDENCE)

    def test_conflicting_articles_return_no_evidence(self):
        """两篇不同文章近乎打平时判为条款冲突,不硬选。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            body = "设置冲突怎么处理:遇到设置冲突时,按最近一次设置处理,冲突双方都保留。"
            (base / "a.md").write_text("# 冲突甲\n\n## 说明\n\n" + body * 3, encoding="utf-8")
            (base / "b.md").write_text("# 冲突乙\n\n## 说明\n\n" + body * 3, encoding="utf-8")
            (base / "manifest.json").write_text(json.dumps({"articles": [
                {"slug": "conflict-a", "title": "设置冲突", "file": "a.md"},
                {"slug": "conflict-b", "title": "设置冲突", "file": "b.md"},
            ]}), encoding="utf-8")
            versions = knowledge.import_source(str(base))
            knowledge.publish_versions(versions)
            result = knowledge.retrieve("设置冲突怎么处理?")
            self.assertEqual(result.kind, knowledge.KIND_NO_EVIDENCE)
            self.assertEqual(result.reason, "conflict")

    def test_language_and_audience_filter_are_applied(self):
        """语言 / 受众过滤在向量检索的 Qdrant filter 里生效。"""
        key = knowledge.current_version_key()
        docs = [
            knowledge.Document(page_content="关闭记忆的说明(用户版)",
                               metadata={"version_key": key, "chunk_id": 901,
                                         "article_id": 901, "article_version": 1, "seq": 1,
                                         "slug": "aud-user", "title": "记忆设置",
                                         "section": "说明", "language": "zh",
                                         "audience": "user", "chunk_hash": "h1"}),
            knowledge.Document(page_content="关闭记忆的说明(员工版)",
                               metadata={"version_key": key, "chunk_id": 902,
                                         "article_id": 902, "article_version": 1, "seq": 1,
                                         "slug": "aud-staff", "title": "记忆设置",
                                         "section": "说明", "language": "zh",
                                         "audience": "staff", "chunk_hash": "h2"}),
        ]
        self.store.add_documents(docs)
        staff = knowledge.retrieve("关闭记忆的说明", audience="staff")
        self.assertEqual(staff.kind, knowledge.KIND_EVIDENCE)
        self.assertEqual(staff.chunks[0].slug, "aud-staff")

    def test_vector_store_failure_degrades_to_no_evidence(self):
        """向量库不可用:检索返回 no_evidence(error),不抛异常。"""
        with patch("bot.agent.retrievers.get_vector_store", side_effect=RuntimeError("boom")):
            result = knowledge.retrieve(MEMORY_QUESTION)
        self.assertEqual(result.kind, knowledge.KIND_NO_EVIDENCE)
        self.assertEqual(result.reason, "error")


class CitationHelperTests(_PublishedMixin, TestCase):
    """引用工具函数:短编号校验、引用拼接与固定提示。"""

    def test_valid_sources_only_accepts_turn_short_ids(self):
        """只认本轮 short_id;越界 / 重复 / 脏数据都被过滤。"""
        retrieval = knowledge.retrieve(MEMORY_QUESTION)
        self.assertEqual(retrieval.kind, knowledge.KIND_EVIDENCE)
        valid = knowledge.valid_sources(retrieval, ["1", "1", "9", "x"])
        self.assertEqual([item.short_id for item in valid], ["1"])
        self.assertEqual(knowledge.valid_sources(retrieval, "1")[0].short_id, "1")
        self.assertEqual(knowledge.valid_sources(retrieval, None), [])

    def test_attach_citations_dedupes_and_keeps_three_bubble_cap(self):
        """引用去重;模型给了 3 条气泡时拼到末条,否则单独补一条。"""
        retrieval = knowledge.retrieve(MEMORY_QUESTION)
        chunk = retrieval.chunks[0]
        single = knowledge.attach_citations(["在的。"], [chunk, chunk])
        self.assertEqual(single, ["在的。", chunk.citation])
        three = knowledge.attach_citations(["一", "二", "三"], [chunk])
        self.assertEqual(len(three), 3)
        self.assertIn(chunk.citation, three[-1])

    def test_contains_url_detects_links(self):
        """模型输出里的网址能被识别。"""
        for text in ("看这里 https://x.cn/a", "www.example.com", "help.example.org/path"):
            self.assertTrue(knowledge.contains_url(text))
        self.assertFalse(knowledge.contains_url("依据《记忆设置》· 关闭与清空"))

    def test_fallback_reply_mapping(self):
        """不同原因取不同固定话术,都不含引用与网址。"""
        self.assertEqual(knowledge.fallback_reply("conflict"), knowledge.FALLBACK_CONFLICT)
        self.assertEqual(knowledge.fallback_reply("no_citation"), knowledge.FALLBACK_NO_CITATION)
        self.assertEqual(knowledge.fallback_reply("stale"), knowledge.FALLBACK_STALE)
        self.assertEqual(knowledge.fallback_reply("irrelevant"), knowledge.FALLBACK_NO_EVIDENCE)
        for text in (knowledge.FALLBACK_NO_EVIDENCE, knowledge.FALLBACK_CONFLICT,
                     knowledge.FALLBACK_NO_CITATION, knowledge.FALLBACK_STALE):
            self.assertNotIn("依据《", text)
            self.assertFalse(knowledge.contains_url(text))
        self.assertNotIn("我的 → 设置", knowledge.FALLBACK_NO_EVIDENCE)
        self.assertIn("意见反馈", knowledge.FALLBACK_NO_EVIDENCE)


@override_settings(BOT_AGENT_ENABLED=True, BOT_SECRET_KEY=SECRET, BOT_ENABLED=True)
class OrchestratorKnowledgeTests(_PublishedMixin, TestCase):
    """图内知识回路:有证据才注入、引用只认后端校验、无依据回固定提示。"""

    def setUp(self):
        """发布夹具文章、建绑定 / 配置 / 待处理轮次。"""
        super().setUp()
        self.config = _config()
        self.session = BotSession.objects.create(binding=self.binding, seq=1)
        self.turn = self._turn(MEMORY_QUESTION, 95001)

    def _turn(self, text, msg_id):
        """建一条待生成轮次。"""
        return BotTurn.objects.create(
            binding=self.binding, session=self.session, user_msg_id=msg_id,
            user_text=text, status=BotTurn.Status.PENDING,
            memory_revision=self.binding.memory_revision)

    def _run(self, model, *, turn=None, budget=None, retriever=None):
        """跑一轮 ``run_turn``(记忆检索打桩为无记忆)。"""
        return run_turn(self.binding, turn or self.turn, config=self.config,
                        budget=budget or TurnBudget.for_binding(self.binding),
                        model=model, retriever=retriever,
                        memory_fn=lambda b, q: _empty_memory(),
                        knowledge_module=knowledge)

    def test_evidence_is_injected_as_data_message_with_short_ids(self):
        """有证据时:帮助资料走带标签的数据消息,system 只有引用纪律没有正文。"""
        model = FakeChatModel('{"bubbles": ["在的,聊天记录不会消失。"], "mood": 4, '
                              '"source_ids": ["1"]}')
        result = self._run(model)
        self.assertEqual(result.status, "final")
        self.assertEqual(model.calls, 1)
        system = model.messages[0][0].content
        self.assertIn("引用纪律", system)
        self.assertNotIn("聊天记录仍然保留", system)
        joined = _all_content(model.messages[0])
        self.assertIn("【帮助资料】", joined)
        self.assertIn("[1] 《记忆设置》", joined)
        self.assertEqual(result.knowledge_version, knowledge.current_version_key())
        self.assertTrue(result.bubbles[-1].startswith("依据《记忆设置》"))
        self.assertTrue(result.sources)
        self.assertIsNotNone(result.knowledge)

    def test_missing_or_spoofed_source_ids_fall_back_to_fixed_prompt(self):
        """缺引用 / 伪造编号 → 固定提示,不把无依据原文发出去。"""
        for reply in (
            '{"bubbles": ["应该不会删吧。"], "mood": 4}',
            '{"bubbles": ["应该不会删吧。"], "mood": 4, "source_ids": ["9"]}',
        ):
            model = FakeChatModel(reply)
            result = self._run(model)
            self.assertEqual(result.bubbles, [knowledge.FALLBACK_NO_CITATION])
            self.assertIsNone(result.mood)

    def test_model_url_in_bubbles_is_rejected(self):
        """模型自己拼来源网址 → 固定提示(来源标题只能由后端拼)。"""
        model = FakeChatModel('{"bubbles": ["详见 https://help.example.com/memory"], "mood": 4, '
                              '"source_ids": ["1"]}')
        result = self._run(model)
        self.assertEqual(result.bubbles, [knowledge.FALLBACK_NO_CITATION])

    def test_no_evidence_product_question_returns_fixed_prompt_without_model(self):
        """无依据的产品问题不发散、不调模型,直接回固定提示。"""
        model = FakeChatModel('{"bubbles": ["瞎猜"], "mood": 4}')
        turn = self._turn(NO_EVIDENCE_QUESTION, 95002)
        result = self._run(model, turn=turn)
        self.assertEqual(result.status, "final")
        self.assertEqual(model.calls, 0)
        self.assertEqual(result.bubbles, [knowledge.FALLBACK_NO_EVIDENCE])
        self.assertTrue(result.knowledge_version)

    def test_chit_chat_does_not_inject_knowledge(self):
        """普通陪聊不强塞资料,模型照常调用。"""
        model = FakeChatModel('{"bubbles": ["抱抱,今天辛苦了。"], "mood": 4}')
        turn = self._turn("今天好累啊", 95003)
        result = self._run(model, turn=turn)
        self.assertEqual(result.status, "final")
        self.assertEqual(model.calls, 1)
        self.assertNotIn("引用纪律", model.messages[0][0].content)
        self.assertNotIn("【帮助资料】", _all_content(model.messages[0]))
        self.assertEqual(result.knowledge_version, "")

    def test_retrieval_error_falls_back_without_crashing(self):
        """检索过程异常回固定提示,不能把正常聊天打挂。"""
        with patch.object(knowledge, "retrieve", side_effect=RuntimeError("boom")):
            model = FakeChatModel('{"bubbles": ["瞎猜"], "mood": 4}')
            result = self._run(model, retriever=knowledge.retrieve)
        self.assertEqual(result.status, "final")
        self.assertEqual(model.calls, 0)
        self.assertEqual(result.bubbles, [knowledge.FALLBACK_NO_EVIDENCE])

    def test_switch_off_still_retrieves_help_but_plain_chat_stays_clean(self):
        """帮助检索与增强灰度解耦:开关关着也查知识库;普通陪聊仍不注入知识段。"""
        with self.settings(BOT_AGENT_ENABLED=False):
            budget = TurnBudget.for_binding(self.binding)
            model = FakeChatModel('{"bubbles": ["在的,聊天记录不会消失。"], "mood": 4, '
                                  '"source_ids": ["1"]}')
            result = self._run(model, budget=budget)
        self.assertEqual(result.status, "final")
        self.assertEqual(model.calls, 1)
        self.assertIn("【帮助资料】", _all_content(model.messages[0]))
        self.assertTrue(result.bubbles[-1].startswith("依据《记忆设置》"))
        with self.settings(BOT_AGENT_ENABLED=False):
            budget = TurnBudget.for_binding(self.binding)
            plain = FakeChatModel('{"bubbles": ["旧回答"], "mood": 4}')
            plain_result = self._run(plain, turn=self._turn("今天好累啊", 95099),
                                     budget=budget)
        self.assertEqual(plain_result.bubbles, ["旧回答"])
        self.assertEqual(plain_result.knowledge_version, "")
        self.assertNotIn("引用纪律", plain.messages[0][0].content)
        self.assertNotIn("【帮助资料】", _all_content(plain.messages[0]))

    def test_switch_off_no_evidence_still_returns_fixed_degraded_prompt(self):
        """增强关闭时产品问题无证据仍走固定拒答,并标降级而非模型自由发挥。"""
        with self.settings(BOT_AGENT_ENABLED=False):
            budget = TurnBudget.for_binding(self.binding)
            model = FakeChatModel('{"bubbles": ["瞎猜"], "mood": 4}')
            result = self._run(model, turn=self._turn(NO_EVIDENCE_QUESTION, 95098),
                               budget=budget)
        self.assertEqual(model.calls, 0)
        self.assertEqual(result.bubbles, [knowledge.FALLBACK_NO_EVIDENCE])
        self.assertTrue(result.degraded)
        self.assertEqual(result.degraded_code, "knowledge_no_evidence")

    def test_withdraw_during_generation_never_emits_citation(self):
        """生成中撤回文章:候选引用失效,不会发出「依据《…》」。"""

        def _withdraw(index, _model):
            """第一次模型调用后撤回文章。"""
            if index == 0:
                knowledge.withdraw_article("memory-settings")

        model = FakeChatModel(
            '{"bubbles": ["在的,聊天记录不会消失。"], "mood": 4, "source_ids": ["1"]}',
            on_call=_withdraw)
        result = self._run(model)
        self.assertEqual(result.status, "final")
        self.assertNotIn("依据《", "\n".join(result.bubbles))
        self.assertIn(result.bubbles[0], (knowledge.FALLBACK_NO_EVIDENCE,
                                          knowledge.FALLBACK_NO_CITATION,
                                          knowledge.FALLBACK_CONFLICT,
                                          knowledge.FALLBACK_STALE))


def _empty_memory():
    """返回空记忆上下文(测试用)。"""
    from types import SimpleNamespace

    return SimpleNamespace(card=None, memories=[], degraded=False)


class _NoPublishFixture(_VectorMixin):
    """不发布夹具文章的空库环境(评候选版本用)。"""

    def setUp(self):
        """清缓存、建内存向量库,不发布任何文章。"""
        self._prepare(publish=False)
        self.user = User.objects.create_user(phone="13900003102")


class _EvalRetriever:
    """把评测集期望直接当检索结果的假检索器(测评测逻辑,不测向量质量)。"""

    def __init__(self, doc):
        """记下评测集。"""
        self.by_question = {item["question"]: item for item in doc["items"]}

    def retrieve(self, question, *, version_map=None, **kwargs):
        """按评测集期望返回 evidence / no_evidence。

        参数说明:
            question: 评测问题文本。
            version_map: 显式版本表(未用,保留签名)。
            **kwargs: 其余关键字参数(未用)。

        返回参数:
            ``knowledge.Retrieval``。
        """
        item = self.by_question.get(question)
        if item is None or item["should_refuse"]:
            return knowledge.Retrieval(kind=knowledge.KIND_NO_EVIDENCE, reason="irrelevant")
        chunks = []
        for index, expected in enumerate(item["expected"], start=1):
            section = str(expected.get("section") or "")
            chunks.append(knowledge.EvidenceChunk(
                short_id=str(index), chunk_id=index, article_id=index,
                slug=str(expected.get("article") or ""), title="标题", version=1, seq=1,
                section_path=section,
                content=" ".join(item.get("facts") or []) or question,
                content_digest="d", score=0.9,
                citation=knowledge._citation_for("标题", section)))
        return knowledge.Retrieval(kind=knowledge.KIND_EVIDENCE, chunks=chunks)


class EvalFixtureTests(_NoPublishFixture, TestCase):
    """固定评测集:分组不泄漏、自动指标达标、候选版本可离线评。"""

    def test_eval_set_sizes_and_groups(self):
        """按原问题分组分调参与留出;留出集规模够用,分组不跨 split。"""
        suite, _ = evaluation.eval_data.load_cases(str(EVAL_SET))
        doc = evaluation._validate_knowledge(suite)
        tune = [item for item in doc["items"] if item["split"] == "tune"]
        holdout = [item for item in doc["items"] if item["split"] == "holdout"]
        self.assertGreaterEqual(len(holdout), 20)
        self.assertGreaterEqual(len(tune), 20)
        self.assertGreaterEqual(sum(1 for item in holdout if not item["should_refuse"]), 10)
        self.assertGreaterEqual(sum(1 for item in holdout if item["should_refuse"]), 10)
        for group, split in doc["groups"].items():
            self.assertIn(split, evaluation.KNOWLEDGE_SPLITS)
        self.assertTrue(all(item["facts"] for item in doc["items"]
                            if not item["should_refuse"]))

    def test_eval_passes_with_injected_retriever(self):
        """自动指标口径:Recall@3 ≥ 90%、无依据拒答率 ≥ 95% 才放行。"""
        suite, _ = evaluation.eval_data.load_cases(str(EVAL_SET))
        doc = evaluation._validate_knowledge(suite)
        result = evaluation.evaluate(str(EVAL_SET), retriever=_EvalRetriever(doc))
        metrics = result["data"]
        self.assertTrue(result["passed"])
        self.assertGreaterEqual(metrics["holdout"]["recall_at_3"], 0.90)
        self.assertGreaterEqual(metrics["holdout"]["refusal_accuracy"], 0.95)
        self.assertIn("放行判定", result["text"])

    def test_candidate_can_be_evaluated_before_publishing(self):
        """候选版本可以先评后切:没发布时检索无证据,传版本表评候选能过线。"""
        versions = knowledge.import_source(str(CORPUS))
        self.assertEqual(knowledge.retrieve(MEMORY_QUESTION).kind,
                         knowledge.KIND_NO_EVIDENCE)
        suite, _ = evaluation.eval_data.load_cases(str(EVAL_SET))
        doc = evaluation._validate_knowledge(suite)
        result = evaluation.evaluate(str(EVAL_SET), version_map=versions,
                                     retriever=_EvalRetriever(doc))
        self.assertTrue(result["passed"])

    def test_eval_set_rejects_group_leak_and_missing_fields(self):
        """同一原问题组跨 split、缺 should_refuse 都要拒绝。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "leak.json"
            path.write_text(json.dumps({"type": "knowledge", "items": [
                {"id": "a1", "split": "tune", "group": "g", "question": "记忆怎么关",
                 "should_refuse": False, "expected": [{"article": "x", "section": "y"}]},
                {"id": "a2", "split": "holdout", "group": "g", "question": "记忆怎么关掉",
                 "should_refuse": False, "expected": [{"article": "x", "section": "y"}]},
                {"id": "r1", "split": "tune", "question": "会员多少钱", "should_refuse": True},
                {"id": "r2", "split": "holdout", "question": "会员续费吗", "should_refuse": True},
            ]}), encoding="utf-8")
            with self.assertRaises(evaluation.EvaluationError):
                evaluation.evaluate(str(path))
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps({"type": "knowledge", "items": [
                {"id": "a1", "split": "tune", "question": "记忆", "expected": []},
            ]}), encoding="utf-8")
            with self.assertRaises(evaluation.EvaluationError):
                evaluation.evaluate(str(bad))


def _passing_metrics():
    """构造一份达标的指标字典(给命令 publish 的评测打桩用)。"""
    bucket = {
        "answerable_total": 10, "answerable_hits": 10, "fact_total": 0, "fact_hits": 0,
        "refusal_total": 10, "refusal_correct": 10, "elapsed_ms_max": 0,
        "elapsed_ms_sum": 0, "wrong": [], "recall_at_3": 1.0, "refusal_accuracy": 1.0,
        "fact_coverage": None, "elapsed_ms_avg": 0.0,
    }
    return {"tune": dict(bucket), "holdout": dict(bucket), "all": dict(bucket), "items": []}


class CommandTests(_NoPublishFixture, TestCase):
    """管理命令:导入 / 评测 / 发布 / 撤回 / 回切 / 建索引。"""

    def test_publish_imports_evaluates_and_switches(self):
        """publish 导入候选 → 跑评测 → 达标后原子切换;list 能看到状态。"""
        out = []
        with patch("bot.management.commands.bot_knowledge.evaluation.evaluate",
                   return_value={"passed": True, "text": "放行判定(holdout):通过", "data": _passing_metrics()}):
            call_command("bot_knowledge", "publish", "--source", str(CORPUS),
                         "--eval-set", str(EVAL_SET), stdout=_Writer(out))
        article = KnowledgeArticle.objects.get(slug="memory-settings")
        self.assertEqual(article.status, KnowledgeArticle.Status.PUBLISHED)
        self.assertEqual(article.published_version, article.latest_version)
        self.assertTrue(any("已切换生效版本" in line for line in out))
        listing = []
        call_command("bot_knowledge", "list", stdout=_Writer(listing))
        self.assertTrue(any("memory-settings" in line for line in listing))

    def test_publish_blocks_when_eval_fails(self):
        """评测不达标就不切换:候选版本留在库里但文章仍是草稿。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fail.json"
            path.write_text(json.dumps({"type": "knowledge", "items": [
                {"id": "a1", "split": "tune", "group": "t", "question": "关闭记忆后聊天记录还在吗",
                 "should_refuse": False,
                 "expected": [{"article": "no-such", "section": "不存在"}]},
                {"id": "r1", "split": "tune", "group": "r", "question": "会员多少钱",
                 "should_refuse": True},
                {"id": "a2", "split": "holdout", "group": "t2",
                 "question": "关闭记忆后聊天记录还在吗", "should_refuse": False,
                 "expected": [{"article": "no-such", "section": "不存在"}]},
                {"id": "r2", "split": "holdout", "group": "r2", "question": "会员多少钱",
                 "should_refuse": True},
            ]}), encoding="utf-8")
            with self.assertRaises(CommandError):
                call_command("bot_knowledge", "publish", "--source", str(CORPUS),
                             "--eval-set", str(path), stdout=_Writer([]))
        article = KnowledgeArticle.objects.get(slug="memory-settings")
        self.assertEqual(article.status, KnowledgeArticle.Status.DRAFT)
        self.assertEqual(article.published_version, 0)
        self.assertTrue(KnowledgeChunk.objects.filter(article=article).exists())

    def test_withdraw_and_rollback_commands(self):
        """withdraw 立即撤回;rollback 切回上一份有效版本。"""
        with patch("bot.management.commands.bot_knowledge.evaluation.evaluate",
                   return_value={"passed": True, "text": "放行判定(holdout):通过", "data": _passing_metrics()}):
            call_command("bot_knowledge", "publish", "--source", str(CORPUS),
                         "--eval-set", str(EVAL_SET), stdout=_Writer([]))
        call_command("bot_knowledge", "withdraw", "--slug", "memory-settings",
                     stdout=_Writer([]))
        article = KnowledgeArticle.objects.get(slug="memory-settings")
        self.assertEqual(article.status, KnowledgeArticle.Status.WITHDRAWN)
        self.assertEqual(knowledge.retrieve(MEMORY_QUESTION).kind,
                         knowledge.KIND_NO_EVIDENCE)
        call_command("bot_knowledge", "rollback", "--slug", "memory-settings",
                     "--article-version", str(article.published_version),
                     stdout=_Writer([]))
        article.refresh_from_db()
        self.assertEqual(article.status, KnowledgeArticle.Status.PUBLISHED)
        self.assertEqual(knowledge.retrieve(MEMORY_QUESTION).kind, knowledge.KIND_EVIDENCE)

    def test_import_command_creates_candidate_only(self):
        """import 只写候选版本,不切换生效版本。"""
        out = []
        call_command("bot_knowledge", "import", "--source", str(CORPUS), stdout=_Writer(out))
        article = KnowledgeArticle.objects.get(slug="memory-settings")
        self.assertEqual(article.status, KnowledgeArticle.Status.DRAFT)
        self.assertEqual(article.latest_version, 1)
        self.assertEqual(article.published_version, 0)
        self.assertTrue(any("候选版本" in line for line in out))

    def test_index_command_builds_vector_index(self):
        """index 为当前发布版本建向量索引(幂等)。"""
        with patch("bot.management.commands.bot_knowledge.evaluation.evaluate",
                   return_value={"passed": True, "text": "放行判定(holdout):通过", "data": _passing_metrics()}):
            call_command("bot_knowledge", "publish", "--source", str(CORPUS),
                         "--eval-set", str(EVAL_SET), stdout=_Writer([]))
        out = []
        call_command("bot_knowledge", "index", stdout=_Writer(out))
        self.assertTrue(any("已建向量索引" in line for line in out))


class _Writer:
    """把 ``call_command(stdout=...)`` 的输出收进列表。"""

    def __init__(self, bucket):
        """保存输出桶。"""
        self.bucket = bucket

    def write(self, text):
        """收一行文本。

        参数说明:
            text: Django 命令写出来的一行文本。

        返回参数:
            无返回值。
        """
        self.bucket.append(str(text).rstrip("\n"))

    def flush(self):
        """Django 命令会调用 flush;这里无事可做。"""
        return None
