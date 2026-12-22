"""向量检索器:QdrantVectorStore + OpenAIEmbeddings(知识库与长期记忆共用)。

设计要点:
    1. **集合名由 embedding 配置派生**:知识库集合 ``bot_knowledge_<model>_<dim>``
       (如 ``bot_knowledge_bge_m3_1024``),模型或维度一变就换集合,不会读到旧维度的点;
    2. **出站走守卫**:Qdrant 客户端用 ``GuardedTransport``(白名单 ``BOT_QDRANT_ALLOWED_HOSTS``、
       只允许 https、公网地址、不跟随重定向);embedding 客户端由 ``build_embeddings`` 构造;
    3. **测试注入**:``set_vector_store("knowledge", store)`` 换成内存 Qdrant 的
       ``QdrantVectorStore``;生产实现只走真实 Qdrant;
    4. **知识检索**:产品问题门 → 最小查询(PII 最小化)→ 按 ``version_key`` 过滤的
       向量检索 → 相似度阈值 / 条款冲突判定 → ``Retrieval``(带短编号与引用)。
"""

import logging
import re
import time
from urllib.parse import urlparse

from django.conf import settings
from langchain_qdrant import QdrantVectorStore
from qdrant_client import QdrantClient, models

from ..models import BotEmbeddingConfig
from .models import GuardedTransport, ModelUnavailable, build_embeddings

logger = logging.getLogger(__name__)

#: 知识库集合的 payload 索引(过滤字段)
KNOWLEDGE_PAYLOAD_INDEXES = {
    "metadata.version_key": "keyword",
    "metadata.slug": "keyword",
    "metadata.language": "keyword",
    "metadata.audience": "keyword",
    "metadata.article_id": "integer",
    "metadata.chunk_id": "integer",
    "metadata.chunk_hash": "keyword",
}

_STORES: dict = {}
_CLIENTS: dict = {}
_OVERRIDES: dict = {}


def _model_slug(model: str) -> str:
    """把模型名归一成集合名里可用的片段(``bge-m3`` → ``bge_m3``)。

    参数说明:
        model: 模型 id。

    返回参数:
        小写、下划线分隔的短串。

    使用示例:
        ``_model_slug("BAAI/bge-m3")`` 得到 ``"baai_bge_m3"``
    """
    return re.sub(r"[^a-z0-9]+", "_", str(model or "").lower()).strip("_") or "model"


def knowledge_collection_name(config=None) -> str:
    """知识库向量集合名:由模型名与维度派生。

    参数说明:
        config: ``BotEmbeddingConfig``;为空时取默认且启用的那条。

    返回参数:
        集合名(如 ``bot_knowledge_bge_m3_1024``)。

    使用示例:
        ``name = knowledge_collection_name(cfg)``
    """
    cfg = config or BotEmbeddingConfig.objects.filter(is_default=True, enabled=True).first()
    if cfg is None:
        raise ModelUnavailable("embedding 未配置")
    return f"bot_knowledge_{_model_slug(cfg.model)}_{int(cfg.dimensions)}"


def memory_collection_name(config=None) -> str:
    """长期记忆向量集合名(``bot_memory``)。

    参数说明:
        config: ``BotEmbeddingConfig``(未用,保留统一签名)。

    返回参数:
        集合名。

    使用示例:
        ``name = memory_collection_name(cfg)``
    """
    return "bot_memory"


def set_vector_store(kind: str, store) -> None:
    """替换某类向量库(测试注入内存 Qdrant 用);传 ``None`` 恢复默认。

    参数说明:
        kind: ``knowledge`` 或 ``memory``。
        store: ``QdrantVectorStore`` 形状的向量库(带 ``similarity_search_with_score``)。

    返回参数:
        无返回值。

    使用示例:
        ``retrievers.set_vector_store("knowledge", store)``
    """
    if store is None:
        _OVERRIDES.pop(kind, None)
    else:
        _OVERRIDES[kind] = store


def reset_vector_stores() -> None:
    """清空缓存的向量库、Qdrant 客户端与测试注入(测试清理用)。"""
    _STORES.clear()
    _CLIENTS.clear()
    _OVERRIDES.clear()


def get_qdrant_client() -> QdrantClient:
    """构造(并缓存)带出站守卫的 Qdrant 客户端。

    返回参数:
        ``QdrantClient``(经 ``GuardedTransport``;``check_compatibility=False`` 避免无守卫探测)。

    使用示例:
        ``client = get_qdrant_client()``

    备注信息:
        ``BOT_QDRANT_URL`` 必须是 https 且主机在 ``BOT_QDRANT_ALLOWED_HOSTS`` 内,
        否则任何请求都会在 transport 层被拒(生产 fail-closed)。
    """
    url = str(getattr(settings, "BOT_QDRANT_URL", "") or "").rstrip("/")
    key = str(getattr(settings, "BOT_QDRANT_API_KEY", "") or "")
    timeout = float(getattr(settings, "BOT_QDRANT_TIMEOUT", 10) or 10)
    cache_key = f"{url}|{key[:4]}"
    cached = _CLIENTS.get(cache_key)
    if cached is not None:
        return cached
    allowed = getattr(settings, "BOT_QDRANT_ALLOWED_HOSTS", frozenset())
    transport = GuardedTransport(allowed, env_name="BOT_QDRANT_ALLOWED_HOSTS")
    # qdrant-client 在 url 没写端口时回落到 6333;而 4C8G 只经 443 的 nginx 反代对外,
    # 不显式补端口会连 https://vector.shiliu153.cn:6333 超时(2026-12-22 实测)。
    parsed = urlparse(url)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    client = QdrantClient(url=url, port=port, api_key=key or None,
                          timeout=int(timeout + 0.999),
                          check_compatibility=False, transport=transport)
    _CLIENTS[cache_key] = client
    return client


def ensure_collection(client, name: str, dimensions: int, *, indexes: dict | None = None) -> bool:
    """确保集合存在(不存在就按维度建 COSINE 集合与 payload 索引)。

    参数说明:
        client: ``QdrantClient``。
        name: 集合名。
        dimensions: 向量维度。
        indexes: payload 索引 ``{字段: 类型}``;为空用知识库的默认索引。

    返回参数:
        True 表示这次新建了集合;False 表示本来就有。

    使用示例:
        ``ensure_collection(client, name, 1024)``
    """
    try:
        if client.collection_exists(name):
            return False
    except Exception:  # noqa: BLE001  老版本客户端没有 collection_exists 时走创建
        pass
    client.create_collection(
        collection_name=name,
        vectors_config=models.VectorParams(size=int(dimensions),
                                           distance=models.Distance.COSINE),
    )
    for field, schema in (indexes if indexes is not None
                          else KNOWLEDGE_PAYLOAD_INDEXES).items():
        try:
            client.create_payload_index(collection_name=name, field_name=field,
                                        field_schema=schema, wait=True)
        except Exception:  # noqa: BLE001  索引创建失败不影响读写正确性
            logger.warning("创建 payload 索引失败 field=%s", field)
    logger.info("已创建 Qdrant 集合 %s(维度 %s)", name, dimensions)
    return True


def get_vector_store(kind: str = "knowledge") -> QdrantVectorStore:
    """取某类向量库(知识库 / 长期记忆):缓存、测试注入或按配置新建。

    参数说明:
        kind: ``knowledge`` 或 ``memory``。

    返回参数:
        ``QdrantVectorStore``(已绑定 ``OpenAIEmbeddings`` 与 Qdrant 客户端)。

    使用示例:
        ``store = get_vector_store("knowledge")``
    """
    if kind in _OVERRIDES:
        return _OVERRIDES[kind]
    if kind in _STORES:
        return _STORES[kind]
    cfg = BotEmbeddingConfig.objects.filter(is_default=True, enabled=True).first()
    if cfg is None:
        raise ModelUnavailable("embedding 未配置")
    embeddings = build_embeddings(cfg)
    client = get_qdrant_client()
    name = (knowledge_collection_name(cfg) if kind == "knowledge"
            else memory_collection_name(cfg))
    ensure_collection(client, name, int(cfg.dimensions))
    store = QdrantVectorStore(client=client, collection_name=name, embedding=embeddings,
                              distance=models.Distance.COSINE)
    _STORES[kind] = store
    return store


def _knowledge_filter(version_key: str, audience: str | None, language: str | None):
    """拼知识检索的 Qdrant 过滤条件(发布版本 ∧ 受众 ∧ 语言)。

    参数说明:
        version_key: 当前发布版本指纹(必须)。
        audience: 受众过滤(可空)。
        language: 语言过滤(可空)。

    返回参数:
        ``qdrant_client.models.Filter``。

    使用示例:
        ``flt = _knowledge_filter(key, "user", "zh")``
    """
    must = [models.FieldCondition(key="metadata.version_key",
                                  match=models.MatchValue(value=str(version_key)))]
    if audience:
        must.append(models.FieldCondition(key="metadata.audience",
                                          match=models.MatchValue(value=str(audience))))
    if language:
        must.append(models.FieldCondition(key="metadata.language",
                                          match=models.MatchValue(value=str(language))))
    return models.Filter(must=must)


class KnowledgeRetriever:
    """知识库向量检索器:``retrieve(query) -> knowledge.Retrieval``。"""

    def __init__(self, *, store=None, top_k: int | None = None,
                 min_score: float | None = None):
        """记下可选的注入点与阈值(不发起任何请求)。

        参数说明:
            store: 向量库;为空时用 ``get_vector_store("knowledge")``。
            top_k: 取前几条;为空取 ``BOT_KNOWLEDGE_TOP_K``。
            min_score: 余弦相似度门槛;为空取 ``BOT_KNOWLEDGE_MIN_SIMILARITY``。
        """
        self._store = store
        self._top_k = top_k
        self._min_score = min_score

    def retrieve(self, query: str, *, audience: str | None = None,
                 language: str | None = None,
                 version_map: dict[str, int] | None = None,
                 now=None):
        """查一次帮助知识库:产品问题门 → 最小查询 → 向量检索 → 阈值 / 冲突判定。

        参数说明:
            query: 用户这一轮的原话。
            audience: 受众过滤;为空取 ``knowledge.DEFAULT_AUDIENCE``。
            language: 语言过滤;为空时中文问题用 ``zh``。
            version_map: 显式版本表(评测候选版本用);为空走当前发布版本。
            now: 当前时间(保留参数,未用)。

        返回参数:
            ``knowledge.Retrieval``:``chat`` / ``no_evidence`` / ``evidence`` 三态之一。

        使用示例:
            ``KnowledgeRetriever().retrieve("关闭记忆后聊天记录还在吗")``
        """
        from .. import knowledge

        started = time.monotonic()
        if not knowledge.is_product_question(query):
            return knowledge.Retrieval(kind=knowledge.KIND_CHAT, reason="not_product")
        text = knowledge.minimize_query(query)
        if not text:
            return knowledge.Retrieval(
                kind=knowledge.KIND_NO_EVIDENCE, reason="empty",
                elapsed_ms=int((time.monotonic() - started) * 1000))
        if len(text) < 3:
            return knowledge.Retrieval(
                kind=knowledge.KIND_NO_EVIDENCE, reason="incomplete", query=text,
                elapsed_ms=int((time.monotonic() - started) * 1000))
        if audience is None:
            audience = knowledge.DEFAULT_AUDIENCE
        if language is None and knowledge._CJK_RE.search(str(query or "")):
            language = knowledge.DEFAULT_LANGUAGE
        if version_map is None:
            version_key = knowledge.current_version_key()
        else:
            version_key = knowledge.version_key_for(version_map)
        if not version_key:
            return knowledge.Retrieval(
                kind=knowledge.KIND_NO_EVIDENCE, reason="no_index", query=text,
                elapsed_ms=int((time.monotonic() - started) * 1000))
        deadline = started + float(getattr(settings, "BOT_KNOWLEDGE_RETRIEVAL_MS", 3000)) / 1000.0
        top_k = int(self._top_k or getattr(settings, "BOT_KNOWLEDGE_TOP_K", 3))
        try:
            store = self._store or get_vector_store("knowledge")
            docs = store.similarity_search_with_score(
                text, k=max(1, top_k), filter=_knowledge_filter(version_key, audience, language))
        except Exception:  # noqa: BLE001  向量平面故障按无证据处理
            logger.warning("知识向量检索失败,按无证据处理", exc_info=True)
            return knowledge.Retrieval(
                kind=knowledge.KIND_NO_EVIDENCE, reason="error", query=text,
                version_key=version_key,
                elapsed_ms=int((time.monotonic() - started) * 1000))
        if time.monotonic() > deadline:
            return knowledge.Retrieval(
                kind=knowledge.KIND_NO_EVIDENCE, reason="timeout", query=text,
                version_key=version_key,
                elapsed_ms=int((time.monotonic() - started) * 1000))
        min_score = (float(self._min_score) if self._min_score is not None else
                     float(getattr(settings, "BOT_KNOWLEDGE_MIN_SIMILARITY", 0.66)))
        hits = [(doc, float(score)) for doc, score in docs if float(score) >= min_score]
        if not hits:
            return knowledge.Retrieval(
                kind=knowledge.KIND_NO_EVIDENCE, reason="irrelevant", query=text,
                version_key=version_key,
                elapsed_ms=int((time.monotonic() - started) * 1000))
        if len(hits) >= 2:
            first, second = hits[0], hits[1]
            slug_a = str((first[0].metadata or {}).get("slug") or "")
            slug_b = str((second[0].metadata or {}).get("slug") or "")
            if (slug_a != slug_b
                    and abs(first[1] - second[1]) <= 0.05 * max(first[1], 1e-6)):
                return knowledge.Retrieval(
                    kind=knowledge.KIND_NO_EVIDENCE, reason="conflict", query=text,
                    version_key=version_key,
                    elapsed_ms=int((time.monotonic() - started) * 1000))
        chunks: list = []
        for number, (doc, score) in enumerate(hits[:max(1, top_k)], start=1):
            meta = doc.metadata or {}
            chunks.append(knowledge.EvidenceChunk(
                short_id=str(number),
                chunk_id=int(meta.get("chunk_id") or 0),
                article_id=int(meta.get("article_id") or 0),
                slug=str(meta.get("slug") or ""),
                title=str(meta.get("title") or ""),
                version=int(meta.get("article_version") or 0),
                seq=int(meta.get("seq") or 0),
                section_path=str(meta.get("section") or ""),
                content=str(doc.page_content or ""),
                content_digest=str(meta.get("chunk_hash") or ""),
                score=score,
                citation=knowledge._citation_for(meta.get("title"), meta.get("section") or ""),
            ))
        return knowledge.Retrieval(kind=knowledge.KIND_EVIDENCE, query=text,
                                   version_key=version_key, chunks=chunks,
                                   elapsed_ms=int((time.monotonic() - started) * 1000))


__all__ = ["KnowledgeRetriever", "ensure_collection", "get_qdrant_client",
           "get_vector_store", "knowledge_collection_name", "memory_collection_name",
           "reset_vector_stores", "set_vector_store"]
