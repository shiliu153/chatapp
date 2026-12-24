"""长期记忆的存储层:Qdrant 向量库(``bot_memory`` 集合)+ embedding 向量检索。

设计要点:
    1. **MySQL 里没有任何记忆内容**:记忆点(``kind=memory``)与画像点(``kind=card``)
       都只存在 Qdrant,库表里只有 turn / session / 用量 / 审计;
    2. **向量检索**:查询经 ``OpenAIEmbeddings``(4C8G TEI bge-m3)嵌入后,按
       ``binding_id`` + 未过期过滤做 Qdrant 相似度检索,再按显著度 / 时间衰减重排:
       ``score = 0.55·similarity + 0.30·(salience·exp(-days_used/90)/5) + 0.15·exp(-days_created/180)``;
       ``similarity < 0.05`` 视为「没聊到相关的事」,回退「置顶 + 最近 30 天」;
    3. **降级写死**:embedding / Qdrant 挂掉只丢长期记忆 —— ``retrieve`` 返回空上下文,
       ``save_memory`` 返回 ``unavailable``,聊天照常(只带近轮 + 摘要);
    4. **写入去重两层**:``content_hash`` 精确命中同一个点(合并 salience / 计次),
       再加一次余弦相似度 ``> 0.85`` 的模糊合并 —— 同一件事换个说法不会长成两条;
    5. **测试一律用内存假实现**:``InMemoryStore`` 只服务于单测与本地无 Qdrant 环境,
       由 ``set_store`` 注入、``set_embeddings`` 注入假 embedding;生产链路只认 ``QdrantStore``。

注意事项:
    payload 键(``binding_id`` / ``kind`` / ``pinned`` / ``expires_at`` / ``content_hash`` /
    ``tags``)都建了 payload 索引:scroll 与检索的过滤条件全靠它们。
    ``expires_at`` 用 RFC3339 字符串(Qdrant 的 datetime 索引认这个格式),时间戳一律先归一到 UTC。
"""

import base64
import binascii
import hashlib
import json
import logging
import math
import uuid
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from typing import NamedTuple

from django.conf import settings
from django.utils import timezone

from config import metrics

from . import preferences, revisions, safety

logger = logging.getLogger(__name__)

# --- 集合与 payload 契约 ---
COLLECTION = "bot_memory"

#: 点类型:``card`` 是画像点(一个 binding 一个)。**记忆点的 ``kind`` 存的是记忆分类**
#: (``fact`` / ``event`` / …),所以「只取记忆点」= 「kind 不是 card」,而不是「kind 等于 memory」。
KIND_CARD = "card"
#: 「记忆点」的哨兵值:只用于 scroll / 检索的入参,不会写进 payload
KIND_MEMORY = "memory"

#: 记忆分类(写入侧只认这几种;未知种类一律按 ``fact`` 处理)
MEMORY_KINDS = ("fact", "preference", "event", "relation", "boundary", "goal")
#: 画像点的白名单键 —— 抽取侧只能写这几项,别的一律丢弃
CARD_KEYS = ("name", "city", "relationship", "key_people", "concerns", "boundaries",
             "preferences")
#: 列表型画像字段(追加 + 去重),其余按标量处理(只有高置信才覆盖)
CARD_LIST_KEYS = ("key_people", "concerns", "boundaries", "preferences")

#: payload 索引:scroll / 检索的过滤条件全走它,漏建索引小数据量看不出来、大了变全扫
PAYLOAD_INDEXES = {
    "binding_id": "integer",
    "kind": "keyword",
    "pinned": "bool",
    "expires_at": "datetime",
    "content_hash": "keyword",
    "tags": "keyword",
}

#: 单条记忆正文的上限(字):抽出来的往往是一整句,再长就成段了
MAX_CONTENT_CHARS = 100
#: 模糊去重阈值:余弦相似度超过它视为同一条
FUZZY_MERGE_THRESHOLD = 0.85
#: 「忘掉……」时,把余弦相似度超过它的既有记忆标成过期
FORGET_SIMILARITY = 0.6
#: 标量画像字段的覆盖门槛:低于它只记列表类字段,不覆盖姓名 / 城市这类既有值
CARD_SCALAR_OVERWRITE = 0.8
#: 回退口径里的「最近」窗口(天)
RECENT_DAYS = 30
#: 置顶记忆最多进几条 prompt
PINNED_LIMIT = 6
#: Qdrant 的读超时(秒):接口路径会用它,宁可快速降级也不要让用户等到超时
DEFAULT_TIMEOUT = 2.0
#: 一次 scroll 最多取多少点(Qdrant 单次上限是 10k,这里按单 binding 上限再留余量)
SCROLL_HARD_LIMIT = 10000

#: 参与归一化的标点(中英文与常见符号):标点会把「在杭州,做设计」切成两段
_PUNCT = set(
    " \t\r\n\u3000，。、；：？！“”‘’（）()【】[]《》〈〉<>「」『』…—～~"
    ",.!?;:'\"`-–—\\/|·*+=_#@$%^&^{}[]"
)


class MemoryUnavailable(RuntimeError):
    """Qdrant / embedding 不可用(没配地址、连接失败、超时、非 2xx)。

    Attributes:
        status_code: HTTP 状态码;网络层失败时为 ``None``。
    """

    def __init__(self, message: str, status_code: int | None = None):
        """构造异常。

        参数说明:
            message: 人类可读的失败原因(不含密钥与完整 URL 查询串)。
            status_code: Qdrant 返回的 HTTP 状态码;网络层失败时留空。

        返回参数:
            无返回值(构造函数)。

        使用示例:
            ``raise MemoryUnavailable("Qdrant 返回 500", 500)``
        """
        super().__init__(message)
        self.status_code = status_code


class MemoryContext(NamedTuple):
    """一次读路径的结果。

    Attributes:
        card: 画像字典(``kind=card`` 点里的 JSON);没有画像时为 ``None``。
        memories: 记忆正文列表,顺序即优先级(置顶在前);没有可用记忆时为空列表。
        degraded: 是否因为 Qdrant / embedding 不可用而降级(只带近轮 + 摘要)。
    """

    card: dict | None
    memories: list[str]
    degraded: bool
    scoped_topics: tuple[str, ...] = ()


# --- 纯函数:规范化、打分与排序(不依赖网络,单测直接钉) ---

def normalize_content(text: str) -> str:
    """把记忆正文归一成「可比较」的形式(去标点、去空白、转小写)。

    参数说明:
        text: 原始正文。

    返回参数:
        归一后的字符串;空输入返回空串。

    使用示例:
        ``normalize_content("她叫林夏,在杭州做设计")`` 得到 ``"她叫林夏在杭州做设计"``
    """
    return "".join(char for char in str(text or "").strip().lower() if char not in _PUNCT)


def content_hash(text: str) -> str:
    """算一条记忆的去重键。

    参数说明:
        text: 记忆正文。

    返回参数:
        ``sha256(归一化正文)`` 的十六进制串;空正文返回空串。

    使用示例:
        ``payload["content_hash"] = content_hash(content)``
    """
    normalized = normalize_content(text)
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _parse_ts(value) -> datetime | None:
    """把 payload 里的 RFC3339 字符串解析成本地时区的 datetime。"""
    if isinstance(value, datetime):
        return value if value.tzinfo else timezone.make_aware(value)
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = timezone.make_aware(parsed)
    return parsed


def _iso(moment: datetime) -> str:
    """把 datetime 写成 Qdrant datetime 索引认的 RFC3339(UTC,带毫秒与 Z)。"""
    return moment.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _days_since(moment: datetime | None, now: datetime) -> float:
    """算「距今多少天」,负数按 0 处理(时钟回拨不该让记忆变得更新鲜)。"""
    if moment is None:
        return 0.0
    return max(0.0, (now - moment).total_seconds() / 86400.0)


def effective_score(payload: dict, similarity: float, now: datetime) -> float:
    """算一条记忆的综合分(向量相似度 + 显著度 + 新近度)。

    参数说明:
        payload: 记忆点 payload(``salience`` / ``created_at`` / ``last_used_at``)。
        similarity: 查询向量与该点的余弦相似度(0–1)。
        now: 当前时间(用例可注入,保证结果可复现)。

    返回参数:
        0–1 之间的综合分。

    使用示例:
        ``score = effective_score(payload, 0.7, timezone.now())``

    备注信息:
        衰减**不写库**,读时才算;权重(0.55 / 0.30 / 0.15)沿用原口径。
    """
    salience = float(payload.get("salience") or 0)
    used_days = _days_since(_parse_ts(payload.get("last_used_at"))
                            or _parse_ts(payload.get("created_at")), now)
    created_days = _days_since(_parse_ts(payload.get("created_at")), now)
    return (0.55 * float(similarity)
            + 0.30 * (salience * math.exp(-used_days / 90.0) / 5.0)
            + 0.15 * math.exp(-created_days / 180.0))


def rank(points: list[dict], now: datetime, top_k: int) -> list[dict]:
    """把向量检索候选按综合分排序,并在「没聊到相关的事」时回退。

    参数说明:
        points: 候选记忆点(``{"id", "payload", "score"}``;``score`` 是余弦相似度)。
        now: 当前时间。
        top_k: 最多取几条(``BOT_MEMORY_TOP_K``)。

    返回参数:
        排序后的点列表(最多 ``top_k`` 条);候选为空时返回空列表。

    使用示例:
        ``picked = rank(candidates, timezone.now(), 8)``

    备注信息:
        回退条件是 ``similarity < 0.05``(全部候选都不相关),此时按「置顶 + 最近 30 天」
        取 —— 「今天心情不好」这种没有任何字面线索的输入仍然能带上几条最近的事。
    """
    candidates = [point for point in points if isinstance(point.get("payload"), dict)]
    if not candidates:
        return []
    limit = max(1, int(top_k))
    scored = []
    for point in candidates:
        similarity = float(point.get("score") or 0.0)
        scored.append((similarity, effective_score(point["payload"], similarity, now), point))
    relevant = [item for item in scored if item[0] >= 0.05]
    if relevant:
        relevant.sort(key=lambda item: (-item[1], str(item[2].get("id") or "")))
        return [item[2] for item in relevant[:limit]]
    recent_after = now - timedelta(days=RECENT_DAYS)
    fallback = [
        item for item in scored
        if (_parse_ts(item[2]["payload"].get("created_at")) or now) >= recent_after
    ]
    fallback.sort(key=lambda item: (
        -float(item[2]["payload"].get("salience") or 0),
        -(_parse_ts(item[2]["payload"].get("created_at")) or now).timestamp(),
    ))
    return [item[2] for item in fallback[:limit]]


# --- 存储抽象:生产走 Qdrant,单测走内存假实现 ---

class MemoryStore:
    """记忆存储的接口(读写路径与清空对账都建在它们之上)。

    设计要点:
        1. **原语尽量少**:``ensure`` / ``scroll`` / ``search`` / ``upsert`` / ``set_payload`` /
           ``delete`` / ``binding_ids`` / ``scroll_all`` 支撑读、写、裁剪与重嵌入;
        2. **失败一律抛 ``MemoryUnavailable``**:调用方据此降级,不需要辨认底层异常;
        3. 画像点不需要单独的原语:它就是 ``kind=card`` 的一个点,复用同一组读写。
    """

    def ensure(self) -> bool:
        """确保集合与 payload 索引存在(幂等)。

        返回参数:
            True 表示这次真的建了集合;False 表示本来就有。

        使用示例:
            ``store.ensure()``
        """
        raise NotImplementedError

    def scroll(self, binding_id: int, *, kind: str = KIND_MEMORY,
               now: datetime | None = None, pinned: bool | None = None,
               limit: int | None = None, expired_ok: bool = False) -> list[dict]:
        """按 binding 过滤取点(默认不返回过期点)。

        参数说明:
            binding_id: ``BotBinding`` 主键。
            kind: ``memory`` 或 ``card``。
            now: 当前时间;为 ``None`` 时取 ``timezone.now()``。
            pinned: ``True`` 只取置顶、``False`` 只取非置顶、``None`` 不限。
            limit: 最多取多少点;``None`` 时取 ``BOT_MEMORY_MAX_PER_USER``。
            expired_ok: True 时连过期点一起返回(裁剪命令要先把它们找出来删掉)。

        返回参数:
            ``[{"id": ..., "payload": {...}}, ...]``。

        使用示例:
            ``points = store.scroll(binding.pk, now=now)``
        """
        raise NotImplementedError

    def search(self, binding_id: int, query_vector: list[float], *,
               kind: str = KIND_MEMORY, now: datetime | None = None,
               limit: int = 10) -> list[dict]:
        """按查询向量做相似度检索(按 binding / 未过期 / 点类型过滤)。

        参数说明:
            binding_id: ``BotBinding`` 主键。
            query_vector: 查询向量。
            kind: ``memory`` 或 ``card``。
            now: 当前时间;为 ``None`` 时取 ``timezone.now()``。
            limit: 最多返回几条候选。

        返回参数:
            ``[{"id", "payload", "score"}, ...]``,按相似度降序;``score`` 是余弦相似度。

        使用示例:
            ``hits = store.search(binding.pk, vector, now=now, limit=20)``
        """
        raise NotImplementedError

    def upsert(self, point_id: str, payload: dict, vector: list[float] | None = None) -> None:
        """写入或覆盖一个点(``point_id`` 相同即覆盖;带向量)。

        参数说明:
            point_id: 点 id(Qdrant 要求 UUID 字符串)。
            payload: 完整 payload(覆盖语义,不是局部更新)。
            vector: 该点的向量。

        返回参数:
            无返回值。

        使用示例:
            ``store.upsert(point_id, payload, vector=vector)``
        """
        raise NotImplementedError

    def set_payload(self, point_id: str, payload: dict) -> None:
        """局部更新一个点的 payload(不改向量)。

        参数说明:
            point_id: 点 id。
            payload: 要写入的 payload 字段(合并语义)。

        返回参数:
            无返回值。

        使用示例:
            ``store.set_payload(point_id, {"expires_at": _iso(now)})``
        """
        raise NotImplementedError

    def delete(self, binding_id: int, point_id: str | None = None) -> int:
        """删点:给 ``point_id`` 删一条,否则删该 binding 的全部。

        参数说明:
            binding_id: ``BotBinding`` 主键。
            point_id: 要删的点 id;``None`` 表示清空该 binding。

        返回参数:
            删掉的条数(Qdrant 不回报条数时按 0 处理,调用方只做日志)。

        使用示例:
            ``store.delete(binding.pk)``
        """
        raise NotImplementedError

    def binding_ids(self, *, max_points: int | None = None) -> set[int]:
        """扫全集合取出出现过的 ``binding_id``(只读;孤儿对账用)。

        参数说明:
            max_points: 最多扫多少个点;``None`` 时扫到底。

        返回参数:
            出现过的 ``binding_id`` 集合;点里没有该键时跳过。

        使用示例:
            ``seen = store.binding_ids()``
        """
        raise NotImplementedError

    def scroll_all(self, *, max_points: int | None = None) -> list[dict]:
        """扫全集合取出全部点(含向量;``bot_memory_reembed`` 用)。

        参数说明:
            max_points: 最多扫多少个点;``None`` 时扫到底。

        返回参数:
            ``[{"id", "payload", "vector"}, ...]``。

        使用示例:
            ``points = store.scroll_all()``
        """
        raise NotImplementedError


def _memory_filter(binding_id: int, kind: str, now: datetime | None,
                   pinned: bool | None, expired_ok: bool = False):
    """拼 Qdrant 的过滤条件(binding ∧ 点类型 ∧ 未过期 ∧ 可选置顶)。

    参数说明:
        binding_id: ``BotBinding`` 主键。
        kind: ``memory`` 或 ``card``。
        now: 当前时间(非 card 时用)。
        pinned: 只取置顶 / 只取非置顶 / 不限。
        expired_ok: True 时连过期点一起返回。

    返回参数:
        ``qdrant_client.models.Filter``。

    使用示例:
        ``flt = _memory_filter(binding.pk, KIND_MEMORY, now, None)``
    """
    from qdrant_client import models

    must = [models.FieldCondition(key="binding_id",
                                  match=models.MatchValue(value=int(binding_id)))]
    must_not = []
    if kind == KIND_CARD:
        must.append(models.FieldCondition(key="kind", match=models.MatchValue(value=KIND_CARD)))
    else:
        must_not.append(models.FieldCondition(key="kind",
                                              match=models.MatchValue(value=KIND_CARD)))
        if now is not None and not expired_ok:
            must.append(models.FieldCondition(key="expires_at",
                                              range=models.DatetimeRange(gt=_iso(now))))
    if pinned is not None:
        must.append(models.FieldCondition(key="pinned",
                                          match=models.MatchValue(value=bool(pinned))))
    return models.Filter(must=must, must_not=must_not or None)


class QdrantStore(MemoryStore):
    """Qdrant 客户端实现(经 ``bot/agent/retrievers.py`` 的出站守卫)。

    设计要点:
        客户端由 ``retrievers.get_qdrant_client()`` 构造(``BOT_QDRANT_ALLOWED_HOSTS`` 白名单 +
        https + 公网地址);集合名固定 ``bot_memory``,维度取默认 ``BotEmbeddingConfig``。
    """

    def __init__(self, client=None, collection: str = COLLECTION):
        """记下连接参数(不发起任何请求)。

        参数说明:
            client: ``QdrantClient``;为空时用 ``retrievers.get_qdrant_client()``。
            collection: 集合名,默认 ``bot_memory``。

        返回参数:
            无返回值(构造函数)。

        使用示例:
            ``QdrantStore()``(见 ``get_store``)
        """
        self._client = client
        self.collection = collection

    @property
    def client(self):
        """懒加载的 ``QdrantClient``(首次访问才构造)。"""
        if self._client is None:
            from .agent import retrievers

            self._client = retrievers.get_qdrant_client()
        return self._client

    def _guard(self, func, *args, **kwargs):
        """调用底层客户端并把异常统一转成 ``MemoryUnavailable``。"""
        try:
            return func(*args, **kwargs)
        except MemoryUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001  网络 / 协议错误统一降级
            raise MemoryUnavailable(f"Qdrant 调用失败:{type(exc).__name__}") from exc

    def ensure(self) -> bool:
        """建集合与 payload 索引(已存在就什么都不做)。

        返回参数:
            True 表示这次建了集合;False 表示本来就有。

        使用示例:
            ``created = QdrantStore().ensure()``
        """
        from .agent import retrievers
        from .models import BotEmbeddingConfig

        cfg = BotEmbeddingConfig.objects.filter(is_default=True, enabled=True).first()
        dims = int(cfg.dimensions) if cfg is not None else 1024
        return bool(retrievers.ensure_collection(self.client, self.collection, dims,
                                                 indexes=PAYLOAD_INDEXES))

    def scroll(self, binding_id: int, *, kind: str = KIND_MEMORY,
               now: datetime | None = None, pinned: bool | None = None,
               limit: int | None = None, expired_ok: bool = False) -> list[dict]:
        """按 binding / kind / 过期时间过滤取点(分页 scroll)。

        参数说明:
            binding_id: ``BotBinding`` 主键。
            kind: ``memory`` 或 ``card``。
            now: 当前时间;``None`` 取 ``timezone.now()``。
            pinned: 只取置顶 / 只取非置顶 / 不限。
            limit: 最多取多少点。
            expired_ok: True 时连过期点一起返回。

        返回参数:
            ``[{"id", "payload"}, ...]``;Qdrant 不可用时抛 ``MemoryUnavailable``。
        """
        if kind != KIND_CARD and now is None:
            now = timezone.now()
        max_per_user = int(getattr(settings, "BOT_MEMORY_MAX_PER_USER", 2000))
        limit_val = min(SCROLL_HARD_LIMIT, int(limit or max_per_user))
        flt = _memory_filter(binding_id, kind, now, pinned, expired_ok)
        rows: list[dict] = []
        offset = None
        while len(rows) < limit_val:
            page, offset = self._guard(
                self.client.scroll, collection_name=self.collection, scroll_filter=flt,
                limit=min(1000, limit_val - len(rows)), offset=offset,
                with_payload=True, with_vectors=False)
            for point in page:
                rows.append({"id": str(point.id), "payload": point.payload or {}})
            if not page or offset is None:
                break
        return rows[:limit_val]

    def search(self, binding_id: int, query_vector: list[float], *,
               kind: str = KIND_MEMORY, now: datetime | None = None,
               limit: int = 10) -> list[dict]:
        """按查询向量做相似度检索(按 binding / 未过期 / 点类型过滤)。

        参数说明:
            binding_id: ``BotBinding`` 主键。
            query_vector: 查询向量。
            kind: ``memory`` 或 ``card``。
            now: 当前时间;``None`` 取 ``timezone.now()``。
            limit: 最多返回几条候选。

        返回参数:
            ``[{"id", "payload", "score"}, ...]``,按相似度降序。
        """
        if kind != KIND_CARD and now is None:
            now = timezone.now()
        flt = _memory_filter(binding_id, kind, now, None)
        result = self._guard(
            self.client.query_points, collection_name=self.collection,
            query=list(query_vector), query_filter=flt, limit=max(1, int(limit)),
            with_payload=True)
        return [{"id": str(point.id), "payload": point.payload or {},
                 "score": float(point.score)} for point in result.points]

    def upsert(self, point_id: str, payload: dict, vector: list[float] | None = None) -> None:
        """写入或覆盖一个点(带向量,``wait=true``)。

        参数说明:
            point_id: 点 id(UUID 字符串)。
            payload: 完整 payload(覆盖语义)。
            vector: 该点的向量。

        返回参数:
            无返回值;失败抛 ``MemoryUnavailable``。
        """
        from qdrant_client import models

        if vector is None:
            raise MemoryUnavailable("写入记忆点需要向量")
        self._guard(
            self.client.upsert, collection_name=self.collection,
            points=[models.PointStruct(id=str(point_id), vector=list(vector),
                                       payload=dict(payload))], wait=True)

    def set_payload(self, point_id: str, payload: dict) -> None:
        """局部更新一个点的 payload(不改向量)。

        参数说明:
            point_id: 点 id。
            payload: 要写入的 payload 字段。

        返回参数:
            无返回值;失败抛 ``MemoryUnavailable``。
        """
        self._guard(self.client.set_payload, collection_name=self.collection,
                    payload=dict(payload), points=[str(point_id)], wait=True)

    def delete(self, binding_id: int, point_id: str | None = None) -> int:
        """删一条点或清空该 binding。

        参数说明:
            binding_id: ``BotBinding`` 主键。
            point_id: 要删的点 id;``None`` 表示按 binding 过滤删除。

        返回参数:
            删掉的条数;按 filter 删除时 Qdrant 不回报条数,统一返回 0。
        """
        from qdrant_client import models

        if point_id is None:
            flt = models.Filter(must=[models.FieldCondition(
                key="binding_id", match=models.MatchValue(value=int(binding_id)))])
            self._guard(self.client.delete, collection_name=self.collection,
                        points_selector=models.FilterSelector(filter=flt), wait=True)
            return 0
        self._guard(self.client.delete, collection_name=self.collection,
                    points_selector=models.PointIdsList(points=[str(point_id)]), wait=True)
        return 1

    def binding_ids(self, *, max_points: int | None = None) -> set[int]:
        """扫全集合取出出现过的 ``binding_id``(分页 scroll,只取 payload 的一列)。

        参数说明:
            max_points: 最多扫多少个点;``None`` 时扫到底。

        返回参数:
            出现过的 ``binding_id`` 集合;Qdrant 不可用时抛 ``MemoryUnavailable``。
        """
        found: set[int] = set()
        scanned = 0
        offset = None
        while True:
            page, offset = self._guard(
                self.client.scroll, collection_name=self.collection, limit=1000,
                offset=offset, with_payload=["binding_id"], with_vectors=False)
            for point in page:
                value = (point.payload or {}).get("binding_id")
                if value is not None:
                    found.add(int(value))
            scanned += len(page)
            if not page or offset is None:
                break
            if max_points is not None and scanned >= int(max_points):
                break
        return found

    def scroll_all(self, *, max_points: int | None = None) -> list[dict]:
        """扫全集合取出全部点(含向量;``bot_memory_reembed`` 用)。

        参数说明:
            max_points: 最多扫多少个点;``None`` 时扫到底。

        返回参数:
            ``[{"id", "payload", "vector"}, ...]``。
        """
        rows: list[dict] = []
        offset = None
        while True:
            page, offset = self._guard(
                self.client.scroll, collection_name=self.collection, limit=500,
                offset=offset, with_payload=True, with_vectors=True)
            for point in page:
                vector = point.vector
                if isinstance(vector, dict):
                    vector = next(iter(vector.values()), None)
                rows.append({"id": str(point.id), "payload": point.payload or {},
                             "vector": list(vector) if vector is not None else None})
            if max_points is not None and len(rows) >= int(max_points):
                break
            if not page or offset is None:
                break
        return rows[:int(max_points)] if max_points is not None else rows


class InMemoryStore(MemoryStore):
    """内存假实现:**只给单测与本地无 Qdrant 环境用**,不持久、不共享。"""

    def __init__(self):
        """建一个空库。"""
        self.points: dict[str, dict] = {}
        self.ensure_calls = 0

    def ensure(self) -> bool:
        """内存实现永远认为集合已就绪(顺便计数,便于断言「调没调过」)。"""
        self.ensure_calls += 1
        return False

    def scroll(self, binding_id: int, *, kind: str = KIND_MEMORY,
               now: datetime | None = None, pinned: bool | None = None,
               limit: int | None = None, expired_ok: bool = False) -> list[dict]:
        """内存版 scroll(过滤语义与 ``QdrantStore`` 对齐)。

        参数说明:
            binding_id: ``BotBinding`` 主键。
            kind: ``memory`` 或 ``card``。
            now: 当前时间;``None`` 取 ``timezone.now()``。
            pinned: 只取置顶 / 只取非置顶 / 不限。
            limit: 最多取多少点。
            expired_ok: True 时连过期点一起返回。

        返回参数:
            ``[{"id", "payload"}, ...]``(按点 id 升序,保证结果可复现)。
        """
        if kind != KIND_CARD and now is None:
            now = timezone.now()
        rows: list[dict] = []
        for point_id, entry in sorted(self.points.items()):
            payload = entry["payload"]
            if int(payload.get("binding_id") or 0) != int(binding_id):
                continue
            stored_kind = str(payload.get("kind") or "")
            if kind == KIND_CARD:
                if stored_kind != KIND_CARD:
                    continue
            elif stored_kind == KIND_CARD:
                continue
            if pinned is not None and bool(payload.get("pinned")) != bool(pinned):
                continue
            if kind != KIND_CARD and not expired_ok:
                expires = _parse_ts(payload.get("expires_at"))
                if expires is not None and expires <= now:
                    continue
            rows.append({"id": point_id, "payload": dict(payload)})
        max_per_user = int(getattr(settings, "BOT_MEMORY_MAX_PER_USER", 2000))
        return rows[:min(SCROLL_HARD_LIMIT, int(limit or max_per_user))]

    def search(self, binding_id: int, query_vector: list[float], *,
               kind: str = KIND_MEMORY, now: datetime | None = None,
               limit: int = 10) -> list[dict]:
        """内存版相似度检索:对候选点算余弦相似度并降序返回。

        参数说明:
            binding_id: ``BotBinding`` 主键。
            query_vector: 查询向量。
            kind: ``memory`` 或 ``card``。
            now: 当前时间;``None`` 取 ``timezone.now()``。
            limit: 最多返回几条候选。

        返回参数:
            ``[{"id", "payload", "score"}, ...]``,按相似度降序。
        """
        hits = []
        for row in self.scroll(binding_id, kind=kind, now=now,
                               limit=SCROLL_HARD_LIMIT):
            vector = self.points.get(row["id"], {}).get("vector")
            score = _cosine(query_vector, vector) if vector else 0.0
            hits.append({"id": row["id"], "payload": row["payload"], "score": score})
        hits.sort(key=lambda item: (-item["score"], item["id"]))
        return hits[:max(1, int(limit))]

    def upsert(self, point_id: str, payload: dict, vector: list[float] | None = None) -> None:
        """内存版 upsert:覆盖同一个 key 的 payload 与向量。

        参数说明:
            point_id: 点 id。
            payload: 完整 payload(拷贝一份,避免用例改到调用方的对象)。
            vector: 该点的向量。

        返回参数:
            无返回值。
        """
        self.points[str(point_id)] = {
            "payload": dict(payload),
            "vector": list(vector) if vector is not None else None,
        }

    def set_payload(self, point_id: str, payload: dict) -> None:
        """内存版局部更新 payload(不改向量)。

        参数说明:
            point_id: 点 id。
            payload: 要合并的字段。

        返回参数:
            无返回值。
        """
        entry = self.points.get(str(point_id))
        if entry is not None:
            entry["payload"].update(dict(payload))

    def binding_ids(self, *, max_points: int | None = None) -> set[int]:
        """内存版全集合扫描:与 Qdrant 实现同语义。

        参数说明:
            max_points: 最多扫多少个点;``None`` 时扫到底。

        返回参数:
            出现过的 ``binding_id`` 集合。
        """
        limit = int(max_points) if max_points is not None else len(self.points)
        found: set[int] = set()
        for index, (_point_id, entry) in enumerate(sorted(self.points.items())):
            if index >= limit:
                break
            value = entry["payload"].get("binding_id")
            if value is not None:
                found.add(int(value))
        return found

    def delete(self, binding_id: int, point_id: str | None = None) -> int:
        """内存版删除,返回真正删掉的条数。

        参数说明:
            binding_id: ``BotBinding`` 主键。
            point_id: 要删的点 id;``None`` 表示清空该 binding 的全部记忆点。

        返回参数:
            删掉的条数。
        """
        if point_id is not None:
            return 1 if self.points.pop(str(point_id), None) is not None else 0
        doomed = [key for key, entry in self.points.items()
                  if int(entry["payload"].get("binding_id") or 0) == int(binding_id)]
        for key in doomed:
            del self.points[key]
        return len(doomed)

    def scroll_all(self, *, max_points: int | None = None) -> list[dict]:
        """内存版全集合扫描(含向量)。

        参数说明:
            max_points: 最多扫多少个点;``None`` 时扫到底。

        返回参数:
            ``[{"id", "payload", "vector"}, ...]``。
        """
        rows = [{"id": point_id, "payload": dict(entry["payload"]),
                 "vector": list(entry["vector"]) if entry.get("vector") is not None else None}
                for point_id, entry in sorted(self.points.items())]
        if max_points is not None:
            rows = rows[:int(max_points)]
        return rows


def _cosine(left, right) -> float:
    """算两个向量的余弦相似度(长度不等或零向量返回 0)。"""
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(float(a) * float(b) for a, b in zip(left, right))
    norm_left = math.sqrt(sum(float(a) * float(a) for a in left))
    norm_right = math.sqrt(sum(float(b) * float(b) for b in right))
    if not norm_left or not norm_right:
        return 0.0
    return dot / (norm_left * norm_right)


# --- 注入点:生产用一个按 URL 缓存的 QdrantStore,单测用 set_store / set_embeddings 换掉 ---
_STORE_OVERRIDE: MemoryStore | None = None
_EMBEDDINGS_OVERRIDE = None
_QDRANT_CACHE: dict[str, QdrantStore] = {}


def set_store(store: MemoryStore | None) -> None:
    """替换全局存储实现(单测用);传 ``None`` 恢复默认。

    参数说明:
        store: 要注入的存储;``None`` 表示回到「按配置建 QdrantStore」。

    返回参数:
        无返回值。

    使用示例:
        ``set_store(InMemoryStore())``
    """
    global _STORE_OVERRIDE
    _STORE_OVERRIDE = store


def set_embeddings(embeddings) -> None:
    """替换全局 embedding 实现(单测用);传 ``None`` 恢复默认 ``build_embeddings()``。

    参数说明:
        embeddings: ``Embeddings`` 形状的对象(``embed_query`` / ``embed_documents``)。

    返回参数:
        无返回值。

    使用示例:
        ``set_embeddings(FakeEmbeddings())``
    """
    global _EMBEDDINGS_OVERRIDE
    _EMBEDDINGS_OVERRIDE = embeddings


def _embeddings():
    """取当前 embedding 实现(默认 ``bot.agent.models.build_embeddings``)。"""
    if _EMBEDDINGS_OVERRIDE is not None:
        return _EMBEDDINGS_OVERRIDE
    from .agent.models import build_embeddings

    return build_embeddings()


def _embed_query(text: str) -> list[float]:
    """把查询文本嵌入成向量;失败抛 ``MemoryUnavailable``。"""
    try:
        return list(_embeddings().embed_query(str(text or "")))
    except Exception as exc:  # noqa: BLE001  embedding 故障统一降级
        raise MemoryUnavailable(f"embedding 不可用:{type(exc).__name__}") from exc


def _embed_documents(texts: list[str]) -> list[list[float]]:
    """批量嵌入文档;失败抛 ``MemoryUnavailable``。"""
    try:
        return [list(item) for item in _embeddings().embed_documents(list(texts))]
    except Exception as exc:  # noqa: BLE001
        raise MemoryUnavailable(f"embedding 不可用:{type(exc).__name__}") from exc


def get_store() -> MemoryStore:
    """取当前存储实现。

    返回参数:
        ``MemoryStore`` 实例。

    使用示例:
        ``store = get_store()``

    备注信息:
        Qdrant 实例按 URL 缓存:同一进程只解析一次配置。
    """
    if _STORE_OVERRIDE is not None:
        return _STORE_OVERRIDE
    url = str(getattr(settings, "BOT_QDRANT_URL", "") or "").rstrip("/")
    key = f"{url}|{COLLECTION}"
    store = _QDRANT_CACHE.get(key)
    if store is None:
        store = QdrantStore(collection=COLLECTION)
        _QDRANT_CACHE[key] = store
    return store


def memory_enabled(binding) -> bool:
    """判断这个 binding 现在能不能读写记忆。

    参数说明:
        binding: ``BotBinding`` 实例。

    返回参数:
        True 表示允许(总开关开 且 用户没关)。

    使用示例:
        ``if memory_enabled(binding): ...``
    """
    if not bool(getattr(settings, "BOT_MEMORY_ENABLED", True)):
        return False
    return not bool(getattr(binding, "memory_opt_out", False))


# --- 读路径 ---

def _card_payload(point: dict | None) -> dict | None:
    """从画像点里取出画像字典(没有点或为空时返回 ``None``)。"""
    if not point:
        return None
    card = point.get("payload", {}).get("card")
    if not isinstance(card, dict):
        return None
    cleaned = {key: value for key, value in card.items()
               if key in CARD_KEYS and value not in (None, "", [], {})}
    return cleaned or None


def load_card(binding) -> dict | None:
    """单独取该 binding 的画像字典(运营页与抽取提示词用)。

    参数说明:
        binding: ``BotBinding`` 实例。

    返回参数:
        画像字典;没有画像或 Qdrant 不可用时返回 ``None``。

    使用示例:
        ``card = load_card(binding)``
    """
    if revisions.pending_clear(binding.pk):
        return None
    try:
        point = (get_store().scroll(binding.pk, kind=KIND_CARD, limit=1) or [None])[0]
    except MemoryUnavailable as exc:
        logger.warning("画像读取降级 binding=%s:%s", binding.pk, exc)
        return None
    return _card_payload(point)


def retrieve(binding, query_text: str = "", *, now: datetime | None = None) -> MemoryContext:
    """读路径:取画像、置顶与相关记忆(向量检索 + 显著度 / 时间重排)。

    参数说明:
        binding: ``BotBinding`` 实例。
        query_text: 用户这一轮的输入(用来做向量检索)。
        now: 当前时间;``None`` 取 ``timezone.now()``。

    返回参数:
        ``MemoryContext(card, memories, degraded)``;记忆关掉时为空上下文,
        Qdrant / embedding 不可用时 ``degraded=True`` 且只有空记忆。

    使用示例:
        ``context = retrieve(binding, turn.user_text)``

    备注信息:
        **永不抛异常**:Qdrant / embedding 挂了只是「这次想不起来」,不能让回复跟着失败。
        置顶记忆与画像单独取(它们不该被 top-K 挤掉)。
    """
    if not memory_enabled(binding) or revisions.pending_clear(binding.pk):
        return MemoryContext(card=None, memories=[], degraded=False)
    current = now or timezone.now()
    store = get_store()
    top_k = int(getattr(settings, "BOT_MEMORY_TOP_K", 8))
    try:
        card_point = (store.scroll(binding.pk, kind=KIND_CARD, limit=1) or [None])[0]
        pinned = store.scroll(binding.pk, now=current, pinned=True, limit=PINNED_LIMIT)
        query = str(query_text or "").strip()
        sample = []
        if query:
            vector = _embed_query(query)
            candidates = store.search(binding.pk, vector, now=current,
                                      limit=max(top_k * 3, 20))
            if settings.BOT_MEMORY_LEXICAL and len(query) >= 3:
                sample = store.scroll(binding.pk, now=current, limit=64)
        else:
            candidates = [{"id": row["id"], "payload": row["payload"], "score": 0.0}
                          for row in store.scroll(binding.pk, now=current,
                                                  limit=max(top_k * 3, 20))]
    except MemoryUnavailable as exc:
        logger.warning("记忆检索降级 binding=%s:%s", binding.pk, exc)
        metrics.BOT_MEMORY.labels(op="degraded").inc()
        return MemoryContext(card=None, memories=[], degraded=True)
    topics = tuple(sorted({point["payload"]["scope"]["topic"]
                           for point in [*pinned, *candidates, *sample]
                           if point["payload"].get("scope")}))
    pinned = [p for p in pinned if preferences.applicable(p["payload"], query)]
    candidates = [p for p in candidates if preferences.applicable(p["payload"], query)]
    sample = [p for p in sample if preferences.applicable(p["payload"], query)]
    picked = rank(candidates, current, top_k)
    # 词面只补漏召回，保留向量首选；按点 ID 去重后仍受原有 top_k 约束。
    extra = preferences.supplemental(query, sample) if sample else []
    unique = {}
    for point in [*picked[:1], *extra, *picked[1:]]:
        unique.setdefault(point["id"], point)
    picked = list(unique.values())[:max(1, top_k)]
    rows: list[str] = []
    for point in [*pinned, *picked]:
        content = str(point["payload"].get("content") or "").strip()
        if content and content not in rows:
            rows.append(content)
    metrics.BOT_MEMORY.labels(op="recall").inc()
    metrics.BOT_MEMORY_RECALLED.observe(len(rows))
    card = _card_payload(card_point)
    if card:
        # 兼容旧画像的未分域偏好，遇到已由记忆点管理的主题时整条省略。
        for key in CARD_LIST_KEYS:
            if key in card:
                card[key] = preferences.filter_background(query, _as_list(card[key]), topics)
                if key == "preferences":
                    card[key] = [row for row in card[key] if preferences.applicable(
                        {"kind": "preference", "content": row}, query)]
                if not card[key]:
                    del card[key]
    return MemoryContext(card=card or None, memories=rows, degraded=False, scoped_topics=topics)


def list_memories(binding, *, limit: int = 20, cursor: str | None = None) -> tuple[list[dict], str | None]:
    """按创建时间倒序分页列出记忆(用户侧接口用)。

    参数说明:
        binding: ``BotBinding`` 实例。
        limit: 每页条数(1–100)。
        cursor: 上一页最后一条的不透明游标;首页传 ``None``。

    返回参数:
        ``(条目列表, 下一页游标或 None)``;条目只含对外字段
        (``id`` / ``kind`` / ``content`` / ``salience`` / ``pinned`` / ``created_at``)。

    使用示例:
        ``items, next_cursor = list_memories(binding, limit=20)``

    备注信息:
        Qdrant 不可用时**抛 ``MemoryUnavailable``**(不吞):列表接口要据此回 503。
    """
    if revisions.pending_clear(binding.pk):
        return [], None
    size = max(1, min(100, int(limit or 20)))
    points = get_store().scroll(binding.pk, limit=SCROLL_HARD_LIMIT)
    rows = []
    for point in points:
        payload = point["payload"]
        created = _parse_ts(payload.get("created_at")) or timezone.now()
        rows.append({
            "id": str(point["id"]),
            "kind": str(payload.get("kind") or KIND_MEMORY),
            "content": str(payload.get("content") or ""),
            "salience": int(payload.get("salience") or 0),
            "pinned": bool(payload.get("pinned")),
            "created_at": created,
        })
    rows.sort(key=lambda row: (row["created_at"], row["id"]), reverse=True)
    if cursor:
        mark = _decode_cursor(cursor)
        if mark is not None:
            rows = [row for row in rows if (row["created_at"], row["id"]) < mark]
    page = rows[:size]
    next_cursor = None
    if len(rows) > size and page:
        last = page[-1]
        raw = f"{_iso(last['created_at'])}|{last['id']}"
        next_cursor = base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")
    return page, next_cursor


def _decode_cursor(raw: str) -> tuple[datetime, str] | None:
    """解析 ``list_memories`` 产出的游标;坏游标返回 ``None``(按首页处理)。"""
    text = str(raw or "").strip()
    if not text:
        return None
    padded = text + "=" * (-len(text) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    stamp, _, point_id = decoded.partition("|")
    moment = _parse_ts(stamp)
    if moment is None or not point_id:
        return None
    return moment, point_id


# --- 写路径 ---

def _new_point_id() -> str:
    """新记忆点的 id(用 UUID 字符串:Qdrant 只接受 UUID 或无符号整数)。"""
    return str(uuid.uuid4())


def card_point_id(binding_id: int) -> str:
    """画像点的 id:由 binding 派生,保证「一个 binding 只有一个画像点」。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        UUID v5 字符串。

    使用示例:
        ``store.upsert(card_point_id(binding.pk), payload, vector=vec)``
    """
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"bot-card:{int(binding_id)}"))


def _new_payload(binding, content: str, *, kind: str, salience: int, pinned: bool,
                 tags, now: datetime) -> dict:
    """拼一条新记忆的 payload(含 TTL)。"""
    ttl_days = 90 if kind == "event" else int(getattr(settings, "BOT_MEMORY_TTL_DAYS", 365))
    return {
        "binding_id": int(binding.pk),
        "kind": kind,
        "content": content,
        "content_hash": content_hash(content),
        "tags": [str(tag)[:16] for tag in (tags or []) if str(tag).strip()][:8],
        "salience": max(1, min(5, int(salience))),
        "pinned": bool(pinned),
        "use_count": 1,
        "created_at": _iso(now),
        "last_used_at": _iso(now),
        "expires_at": _iso(now + timedelta(days=ttl_days)),
    }


def _merge_into(store: MemoryStore, point: dict, fresh: dict, now: datetime) -> None:
    """把新记忆合并进已有的一条(salience 取大、计次 +1、标签并集)。"""
    payload = dict(point["payload"])
    payload["salience"] = max(int(payload.get("salience") or 0), int(fresh["salience"]))
    payload["pinned"] = bool(payload.get("pinned")) or bool(fresh["pinned"])
    payload["use_count"] = int(payload.get("use_count") or 0) + 1
    payload["last_used_at"] = _iso(now)
    tags = list(payload.get("tags") or [])
    for tag in fresh.get("tags") or []:
        if tag not in tags:
            tags.append(tag)
    payload["tags"] = tags[:8]
    payload["expires_at"] = max(str(payload.get("expires_at") or ""),
                                str(fresh.get("expires_at") or ""))
    store.set_payload(str(point["id"]), payload)


def find_similar(points: list[dict], vector: list[float] | None = None,
                 threshold: float = FUZZY_MERGE_THRESHOLD) -> dict | None:
    """在候选(向量检索结果)里找「同一件事换个说法」的那一条。

    参数说明:
        points: 候选记忆点(``{"id", "payload", "score"}``;``score`` 是余弦相似度)。
        vector: 待写入正文的向量(保留参数;相似度已由 ``score`` 给出)。
        threshold: 相似度阈值,默认 ``FUZZY_MERGE_THRESHOLD``(0.85)。

    返回参数:
        相似度最高且超过阈值的点;没有则 ``None``。

    使用示例:
        ``hit = find_similar(hits, threshold=0.85)``
    """
    best: dict | None = None
    best_score = 0.0
    for point in points:
        score = float(point.get("score") or 0.0)
        if score > best_score:
            best, best_score = point, score
    return best if best is not None and best_score > threshold else None


def _write_preference(store, points, fresh, now):
    """在抽取任务的绑定行锁内更新同一适用范围，过期点保留来源水位防止迟到回写。"""
    same = [p for p in points if preferences.conflicts(p["payload"], fresh["scope"])]
    source = fresh["source_turn_id"]
    for point in same:
        old = point["payload"]
        if int(old.get("source_turn_id", 0)) >= source or int(old.get("replaced_by", 0)) > source:
            return "skipped"
    live = [p for p in same if (_parse_ts(p["payload"].get("expires_at")) or now) > now]
    if len(live) == 1 and live[0]["payload"]["content_hash"] == fresh["content_hash"]:
        point = live[0]
        store.set_payload(point["id"], {"scope": fresh["scope"], "source_turn_id": source})
        _merge_into(store, point, fresh, now)
        metrics.BOT_MEMORY.labels(op="merge").inc()
        return "merged"
    if any(p["payload"]["content_hash"] != fresh["content_hash"] for p in live):
        if fresh["operation"] != "correct":
            return "skipped"
    # 先撤下旧说法。即使嵌入失败也不再使用旧值，同一来源允许重试。
    for point in live:
        store.set_payload(point["id"], {"expires_at": _iso(now), "replaced_by": source})
    vector = _embed_query(fresh["content"])
    store.upsert(_new_point_id(), fresh, vector=vector)
    metrics.BOT_MEMORY.labels(op="extract").inc()
    return "created"


def save_memory(binding, item: dict, *, now: datetime | None = None) -> str:
    """写一条记忆(精确 + 余弦相似度两层去重后决定「新增 / 合并」)。

    参数说明:
        binding: ``BotBinding`` 实例。
        item: 抽取结果里的一条,用到 ``content`` / ``kind`` / ``salience`` / ``pinned`` / ``tags``。
        now: 当前时间;``None`` 取 ``timezone.now()``。

    返回参数:
        ``created`` / ``merged`` / ``skipped``(内容为空)/ ``unavailable``(Qdrant 或
        embedding 不可用)/ ``disabled``(记忆关着)。

    使用示例:
        ``outcome = save_memory(binding, {"content": "她叫林夏", "salience": 4})``

    备注信息:
        入库前一律打码;精确去重按 ``content_hash``,模糊去重按余弦相似度 > 0.85。
    """
    if not memory_enabled(binding) or revisions.pending_clear(binding.pk):
        return "disabled"
    masked, _hits = safety.mask_sensitive(str(item.get("content") or "").strip())
    content = masked[:MAX_CONTENT_CHARS].strip()
    if not content:
        return "skipped"
    current = now or timezone.now()
    kind = str(item.get("kind") or "fact")
    if kind not in MEMORY_KINDS:
        kind = "fact"
    fresh = _new_payload(
        binding, content, kind=kind,
        salience=int(item.get("salience") or 3),
        pinned=bool(item.get("pinned")),
        tags=item.get("tags") or [], now=current,
    )
    store = get_store()
    try:
        if kind == "preference" and item.get("scope"):
            fresh.update(scope=item["scope"], operation=item["operation"],
                         source_turn_id=item["source_turn_id"])
            points = store.scroll(binding.pk, now=current, limit=SCROLL_HARD_LIMIT, expired_ok=True)
            return _write_preference(store, points, fresh, current)
        points = store.scroll(binding.pk, now=current, limit=SCROLL_HARD_LIMIT)
        exact = next((point for point in points
                      if point["payload"].get("content_hash") == fresh["content_hash"]), None)
        if exact is not None:
            _merge_into(store, exact, fresh, current)
            metrics.BOT_MEMORY.labels(op="merge").inc()
            return "merged"
        vector = _embed_query(content)
        hits = store.search(binding.pk, vector, now=current, limit=5)
        hit = find_similar([p for p in hits if p["payload"].get("kind") == kind], vector)
        if kind == "preference":
            hit = None
        if hit is not None:
            _merge_into(store, hit, fresh, current)
            metrics.BOT_MEMORY.labels(op="merge").inc()
            return "merged"
        store.upsert(_new_point_id(), fresh, vector=vector)
    except MemoryUnavailable as exc:
        logger.warning("记忆写入降级 binding=%s:%s", binding.pk, exc)
        metrics.BOT_MEMORY.labels(op="degraded").inc()
        return "unavailable"
    metrics.BOT_MEMORY.labels(op="extract").inc()
    return "created"


def patch_card(binding, patch: dict, *, confidence: float, now: datetime | None = None) -> bool:
    """把 ``card_patch`` 合并进该 binding 的画像点(带向量 upsert)。

    参数说明:
        binding: ``BotBinding`` 实例。
        patch: 抽取结果里的 ``card_patch``(键只认 ``CARD_KEYS``)。
        confidence: 这一轮抽取的整体置信度。
        now: 当前时间;``None`` 取 ``timezone.now()``。

    返回参数:
        True 表示画像有变化并已写入;False 表示没有可写的键 / Qdrant 或 embedding 不可用。

    使用示例:
        ``patch_card(binding, payload["card_patch"], confidence=0.9)``
    """
    if not memory_enabled(binding) or revisions.pending_clear(binding.pk):
        return False
    allowed = {key: value for key, value in (patch or {}).items() if key in CARD_KEYS}
    if not allowed:
        return False
    current = now or timezone.now()
    store = get_store()
    try:
        point = (store.scroll(binding.pk, kind=KIND_CARD, limit=1) or [None])[0]
        card = dict((point or {}).get("payload", {}).get("card") or {})
        changed = False
        for key, value in allowed.items():
            if key in CARD_LIST_KEYS:
                rows = [str(item).strip() for item in _as_list(value) if str(item).strip()]
                merged = list(card.get(key) or [])
                for row in rows:
                    if row not in merged:
                        merged.append(row)
                if merged != (card.get(key) or []):
                    card[key] = merged[:16]
                    changed = True
                continue
            text = str(value or "").strip()
            if not text or confidence < CARD_SCALAR_OVERWRITE:
                continue
            if card.get(key) != text[:64]:
                card[key] = text[:64]
                changed = True
        if not changed:
            return False
        vector = _embed_query(json.dumps(card, ensure_ascii=False, sort_keys=True))
        store.upsert(card_point_id(binding.pk), {
            "binding_id": int(binding.pk),
            "kind": KIND_CARD,
            "card": card,
            "created_at": (point or {}).get("payload", {}).get("created_at") or _iso(current),
            "last_used_at": _iso(current),
            "expires_at": "",
            "content_hash": "",
            "tags": [],
            "salience": 5,
            "pinned": True,
        }, vector=vector)
    except MemoryUnavailable as exc:
        logger.warning("画像写入降级 binding=%s:%s", binding.pk, exc)
        return False
    metrics.BOT_MEMORY.labels(op="card").inc()
    return True


def _as_list(value) -> list:
    """把一个可能是标量的值转成列表(画像的列表字段容错)。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def forget(binding, hint_text: str, *, now: datetime | None = None) -> int:
    """「忘掉……」:把余弦相似度够高的既有记忆标成过期(不真删)。

    参数说明:
        binding: ``BotBinding`` 实例。
        hint_text: 用户想忘掉的内容(抽取侧给的那条正文)。
        now: 当前时间;``None`` 取 ``timezone.now()``。

    返回参数:
        标记成过期的条数;记忆关闭或 Qdrant / embedding 不可用时为 0。

    使用示例:
        ``expired = forget(binding, "我前任叫小雅")``
    """
    if not memory_enabled(binding) or revisions.pending_clear(binding.pk):
        return 0
    hint = str(hint_text or "").strip()
    if not hint:
        return 0
    current = now or timezone.now()
    store = get_store()
    marked = 0
    try:
        vector = _embed_query(hint)
        hits = store.search(binding.pk, vector, now=current, limit=SCROLL_HARD_LIMIT)
        for hit in hits:
            if float(hit.get("score") or 0.0) < FORGET_SIMILARITY:
                continue
            store.set_payload(str(hit["id"]), {"expires_at": _iso(current)})
            marked += 1
    except MemoryUnavailable as exc:
        logger.warning("记忆过期标记降级 binding=%s:%s", binding.pk, exc)
        return 0
    if marked:
        metrics.BOT_MEMORY.labels(op="forget").inc()
    return marked


# --- 删除、清空与裁剪 ---

def delete_memory(binding, memory_id: str) -> bool:
    """删一条记忆(只认属于当前 binding 的点)。

    参数说明:
        binding: ``BotBinding`` 实例。
        memory_id: 点 id(UUID 字符串)。

    返回参数:
        True 表示删掉了;False 表示不存在或不属于当前 binding。

    使用示例:
        ``if not delete_memory(binding, memory_id): return 40404``
    """
    target = str(memory_id or "").strip()
    if not target:
        return False
    store = get_store()
    with revisions.lock_binding(binding.pk) as locked:
        if locked is None:
            return False
        owned = any(str(point["id"]) == target for point in store.scroll(locked.pk))
        if not owned:
            return False
        store.delete(locked.pk, target)
        revisions.bump_locked(locked)
    metrics.BOT_MEMORY.labels(op="delete").inc()
    return True


def clear(binding) -> int:
    """清空该 binding 的全部记忆(含画像点)。

    参数说明:
        binding: ``BotBinding`` 实例。

    返回参数:
        删掉的条数;``0`` 只表示「确实一条都没有」。

    使用示例:
        ``removed = clear(binding)``

    备注信息:
        **存储不可用时抛 ``MemoryUnavailable``,不返回 0**。
    """
    return clear_binding(int(binding.pk))


def clear_binding(binding_id: int) -> int:
    """按绑定主键清空记忆点与画像点(``clear`` 的按 id 版本)。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        删掉的条数;``0`` 只表示「确实一条都没有」。

    使用示例:
        ``removed = clear_binding(purge.binding_id)``
    """
    removed = get_store().delete(int(binding_id))
    revisions.bump(int(binding_id))
    metrics.BOT_MEMORY.labels(op="clear").inc()
    return int(removed)


def prune_binding(binding_id: int, *, now: datetime | None = None,
                  max_per_user: int | None = None) -> dict:
    """裁剪一个 binding 的记忆:删过期点,再删超出上限的低分点(置顶不参与)。

    参数说明:
        binding_id: ``BotBinding`` 主键。
        now: 当前时间;``None`` 取 ``timezone.now()``。
        max_per_user: 上限;``None`` 取 ``BOT_MEMORY_MAX_PER_USER``。

    返回参数:
        ``{"expired": 删掉的过期条数, "trimmed": 因超额删掉的条数}``。

    使用示例:
        ``stats = prune_binding(binding.pk)``
    """
    if revisions.pending_clear(binding_id):
        return {"expired": 0, "trimmed": 0}
    current = now or timezone.now()
    limit = int(max_per_user if max_per_user is not None else
                getattr(settings, "BOT_MEMORY_MAX_PER_USER", 2000))
    store = get_store()
    stats = {"expired": 0, "trimmed": 0}
    points = store.scroll(binding_id, now=current, limit=SCROLL_HARD_LIMIT, expired_ok=True)
    alive: list[dict] = []
    for point in points:
        expires = _parse_ts(point["payload"].get("expires_at"))
        if expires is not None and expires <= current:
            store.delete(binding_id, str(point["id"]))
            stats["expired"] += 1
            continue
        alive.append(point)
    pinned = [point for point in alive if point["payload"].get("pinned")]
    mutable = [point for point in alive if not point["payload"].get("pinned")]
    keep = max(0, limit - len(pinned))
    if len(mutable) > keep:
        mutable.sort(key=lambda point: -effective_score(point["payload"], 0.0, current))
        for point in mutable[keep:]:
            store.delete(binding_id, str(point["id"]))
            stats["trimmed"] += 1
    if stats["expired"] or stats["trimmed"]:
        metrics.BOT_MEMORY.labels(op="prune").inc()
    return stats
