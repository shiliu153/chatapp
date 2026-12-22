"""长期记忆的存储层:Qdrant 文档库(payload-only)+ 字符 bigram 检索,零 embedding 成本。

为什么是「文档库 + Python 打分」而不是向量检索:

    1. 情感记忆的查询几乎都是「她叫什么 / 在哪个城市 / 上次为什么难受」这类**字面重合**
       的问题,字符 bigram 的召回不比向量差多少;
    2. 调 embedding 要给每一轮付一次外部调用,还要为它再管一套密钥与额度;
       字符检索零调用、零依赖,坏天气也不影响聊天;
    3. 因此 Qdrant 只当「带 payload 过滤的文档库」用:集合是 ``payload-only``,
       写入时带一个 1 维占位向量(某些版本不接受空 ``vectors``),检索时**永不**用它。

设计要点:
    1. **MySQL 里没有任何记忆内容**(设计稿 §0.2):记忆点(``kind=memory``)与画像点
       (``kind=card``)都只存在 Qdrant,库表里只有 turn / session / 用量 / 审计;
    2. **打分公式只有一份**:``lexical = 0.7·Dice(bigram) + 0.3·tag_hit``,
       ``score = 0.55·lexical + 0.30·(salience·exp(-days_used/90)/5) + 0.15·exp(-days_created/180)``;
       ``lexical < 0.05`` 视为「没聊到相关的事」,回退「置顶 + 最近 30 天」;
    3. **降级写死**:Qdrant 挂掉只丢长期记忆 —— ``retrieve`` 返回空上下文,``save_memory``
       返回 ``unavailable``,聊天照常(只带近轮 + 摘要);
    4. **写入去重两层**:``content_hash`` 精确命中同一个点(合并 salience / 计次),
       再加一次字符相似度 ``> 0.85`` 的模糊合并 —— 同一件事换个说法不会长成两条;
    5. **测试一律用内存假实现**:``InMemoryStore`` 只服务于单测与本地无 Qdrant 环境,
       由 ``set_store`` 注入;生产链路只认 ``QdrantStore``。

注意事项:
    ``rebuild 的 payload 键``(``binding_id`` / ``kind`` / ``pinned`` / ``expires_at`` /
    ``content_hash`` / ``tags``)都建了 payload 索引:scroll 的过滤条件全靠它们,
    漏建索引在数据量小时看不出问题,大了变成全表扫。

    ``expires_at`` 用 RFC3339 字符串(Qdrant 的 datetime 索引认这个格式),
    时间戳一律先归一到 UTC 再落库 —— 客户端与服务器时区不同也不会把过期算错一小时。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§0.2、§6、§6.7)
    - 实施计划:docs/superpowers/plans/2026-12-03-emotion-bot.md(T9)

文件信息:
    文件名称          bot/memory.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-06        shiliu153          感情 bot P1:Qdrant 文档库与字符检索
    2026-12-11        shiliu153          clear 失败改为抛出;新增全集合 binding_id 扫描(孤儿对账)
    2026-12-22        shiliu153          搭子扩展 P0:memory_revision、待清空读排除与写入串行化
"""

import base64
import binascii
import hashlib
import logging
import math
import uuid
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from typing import NamedTuple

import requests
from django.conf import settings
from django.utils import timezone

from config import metrics

from . import revisions, safety

logger = logging.getLogger(__name__)

# --- 集合与 payload 契约 ---
COLLECTION = "bot_memory_v1"
# 占位向量维度:payload-only 集合在部分 Qdrant 版本上不接受空 vectors,
# 给 1 维占位在**所有**版本上都成立,而且它永不参与检索(打分在 Python 里算)。
PLACEHOLDER_VECTOR_DIM = 1
PLACEHOLDER_VECTOR = [0.0]

#: 点类型:``card`` 是画像点(一个 binding 一个)。**记忆点的 ``kind`` 存的是记忆分类**
#: (``fact`` / ``event`` / …),所以「只取记忆点」= 「kind 不是 card」,而不是「kind 等于 memory」。
KIND_CARD = "card"
#: 「记忆点」的哨兵值:只用于 scroll 的入参,不会写进 payload
KIND_MEMORY = "memory"

#: 记忆分类(写入侧只认这几种;未知种类一律按 ``fact`` 处理)
MEMORY_KINDS = ("fact", "preference", "event", "relation", "boundary", "goal")
#: 画像点的白名单键 —— 抽取侧只能写这几项,别的一律丢弃(设计稿 §6.3)
CARD_KEYS = ("name", "city", "relationship", "key_people", "concerns", "boundaries",
             "preferences")
#: 列表型画像字段(追加 + 去重),其余按标量处理(只有高置信才覆盖)
CARD_LIST_KEYS = ("key_people", "concerns", "boundaries", "preferences")

#: payload 索引:scroll 的过滤条件全走它,漏建索引小数据量看不出来、大了变全扫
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
#: 模糊去重阈值:字符 Dice 系数超过它视为同一条(设计稿 §0.2)
FUZZY_MERGE_THRESHOLD = 0.85
#: 「忘掉……」时,把字符相似度超过它的既有记忆标成过期
FORGET_SIMILARITY = 0.6
#: 标量画像字段的覆盖门槛:低于它只记列表类字段,不覆盖姓名 / 城市这类既有值
CARD_SCALAR_OVERWRITE = 0.8
#: 回退口径里的「最近」窗口(天)
RECENT_DAYS = 30
#: 置顶记忆最多进几条 prompt(设计稿 §6.4:先裁到 6 条)
PINNED_LIMIT = 6
#: Qdrant 的读超时(秒):接口路径会用它,宁可快速降级也不要让用户等到超时
DEFAULT_TIMEOUT = 2.0
#: 一次 scroll 最多取多少点(Qdrant 单次上限是 10k,这里按单 binding 上限再留余量)
SCROLL_HARD_LIMIT = 10000

#: 参与 bigram 计算的标点(中英文与常见符号):标点会把「在杭州,做设计」切成两段,
#: 不剥掉的话「杭州做设计」与「杭州,做设计」会被判成不同
_PUNCT = set(
    " \t\r\n\u3000，。、；：？！“”‘’（）()【】[]《》〈〉<>「」『』…—～~"
    ",.!?;:'\"`-–—\\/|·*+=_#@$%^&^{}[]"
)


class MemoryUnavailable(RuntimeError):
    """Qdrant 不可用(没配地址、连接失败、超时、非 2xx)。

    Attributes:
        status_code: HTTP 状态码;网络层失败时为 ``None``。``ensure`` 靠 404 判断
            「集合还不存在」,这正是它需要状态码的原因。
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

        备注信息:
            只有 ``ensure`` 关心状态码,别的调用方一律当「都不可用」处理。
        """
        super().__init__(message)
        self.status_code = status_code


class MemoryContext(NamedTuple):
    """一次读路径的结果。

    Attributes:
        card: 画像字典(``kind=card`` 点里的 JSON);没有画像时为 ``None``。
        memories: 记忆正文列表,顺序即优先级(置顶在前);没有可用记忆时为空列表。
        degraded: 是否因为 Qdrant 不可用而降级(只带近轮 + 摘要)。
    """

    card: dict | None
    memories: list[str]
    degraded: bool


# --- 纯函数:规范化、相似度与打分(不依赖网络,单测直接钉) ---

def normalize_content(text: str) -> str:
    """把记忆正文归一成「可比较」的形式(去标点、去空白、转小写)。

    参数说明:
        text: 原始正文。

    返回参数:
        归一后的字符串;空输入返回空串。

    使用示例:
        ``normalize_content("她叫林夏,在杭州做设计")`` 得到 ``"她叫林夏在杭州做设计"``

    备注信息:
        归一化同时服务两件事:``content_hash``(精确去重)与 bigram(模糊去重 / 打分)。
        两处必须用同一份归一,否则「哈希不同但相似度 1.0」这种自相矛盾的结果会出现。
    """
    return "".join(char for char in str(text or "").strip().lower() if char not in _PUNCT)


def content_hash(text: str) -> str:
    """算一条记忆的去重键。

    参数说明:
        text: 记忆正文。

    返回参数:
        ``sha256(归一化正文)`` 的十六进制串;空正文返回空串。

    使用示例:
        ``payload["content_hash"] = content_hash(content)``(见 ``save_memory``)

    备注信息:
        用 sha256 而不是 ``hash()``:后者带进程随机盐,重启后同一句话会算出两个键。
    """
    normalized = normalize_content(text)
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def bigrams(text: str) -> set[str]:
    """取一段文字的相邻两字集合(中文不依赖分词)。

    参数说明:
        text: 任意文本;内部先归一化。

    返回参数:
        二元组集合;归一化后不足两个字时返回单字集合(空文本返回空集合)。

    使用示例:
        ``bigrams("杭州")`` 得到 ``{"杭州"}``

    备注信息:
        用集合而不是列表:同一句话里重复出现「杭州」不该把相似度往上抬。
    """
    normalized = normalize_content(text)
    if not normalized:
        return set()
    if len(normalized) == 1:
        return {normalized}
    return {normalized[index:index + 2] for index in range(len(normalized) - 1)}


def dice_similarity(text_a: str, text_b: str) -> float:
    """算两段文字的 Dice 系数(0–1)。

    参数说明:
        text_a: 第一段文字。
        text_b: 第二段文字。

    返回参数:
        ``2·|A∩B| / (|A|+|B|)``;任一侧为空时返回 0。

    使用示例:
        ``dice_similarity("在杭州做设计", "在杭州做设计工作")`` 接近 0.9

    备注信息:
        Dice 而不是 Jaccard:短句对长句时 Dice 更宽容,「她叫林夏」命中
        「她叫林夏,在杭州做设计」正是我们要的效果。
    """
    left, right = bigrams(text_a), bigrams(text_b)
    if not left or not right:
        return 0.0
    return 2 * len(left & right) / (len(left) + len(right))


def tag_hit(query_text: str, tags) -> float:
    """判断当前消息有没有直接命中记忆的标签。

    参数说明:
        query_text: 用户这一轮的输入。
        tags: 记忆的标签列表(如 ``["名字", "城市"]``)。

    返回参数:
        命中返回 1,未命中返回 0。

    使用示例:
        ``tag_hit("你还记得我名字吗", ["名字"])`` 得到 1

    备注信息:
        标签是「同义改写」的兜底:用户问「我住哪儿」时,记忆正文里的城市名不一定重合,
        但标签里的「城市」会命中 —— 这就是不上 embedding 仍能用的原因。
    """
    raw = str(query_text or "")
    if not raw.strip():
        return 0.0
    return 1.0 if any(str(tag).strip() and str(tag) in raw for tag in (tags or [])) else 0.0


def lexical_score(query_text: str, payload: dict) -> float:
    """记忆与当前消息的字面相关度。

    参数说明:
        query_text: 用户这一轮的输入。
        payload: 记忆点 payload(取 ``content`` 与 ``tags``)。

    返回参数:
        0–1 的分数;``0.7·Dice`` + ``0.3·tag_hit``。

    使用示例:
        ``lexical = lexical_score(text, point["payload"])``(见 ``rank``)

    备注信息:
        权重写在函数里而不是配置:0.7 / 0.3 是设计稿 §0.2 定死的一条口径,
        「可调」会让两个环境下的召回不可比。
    """
    content = str(payload.get("content") or "")
    return 0.7 * dice_similarity(query_text, content) + 0.3 * tag_hit(
        query_text, payload.get("tags") or [])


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


def effective_score(payload: dict, query_text: str, now: datetime) -> float:
    """算一条记忆的综合分(设计稿 §0.2 的公式,一字不差)。

    参数说明:
        payload: 记忆点 payload(``content`` / ``tags`` / ``salience`` /
            ``created_at`` / ``last_used_at``)。
        query_text: 用户这一轮的输入。
        now: 当前时间(用例可注入,保证结果可复现)。

    返回参数:
        0–1 之间的综合分。

    使用示例:
        ``score = effective_score(payload, "我叫什么", timezone.now())``

    备注信息:
        衰减**不写库**,读时才算:少一次定时任务,也不会因为任务没跑就让记忆
        「永远年轻」。三个权重(0.55 / 0.30 / 0.15)同样是设计稿口径。
    """
    lexical = lexical_score(query_text, payload)
    salience = float(payload.get("salience") or 0)
    used_days = _days_since(_parse_ts(payload.get("last_used_at"))
                            or _parse_ts(payload.get("created_at")), now)
    created_days = _days_since(_parse_ts(payload.get("created_at")), now)
    return (0.55 * lexical
            + 0.30 * (salience * math.exp(-used_days / 90.0) / 5.0)
            + 0.15 * math.exp(-created_days / 180.0))


def rank(points: list[dict], query_text: str, now: datetime,
         top_k: int) -> list[dict]:
    """把记忆点按相关度排序,并在「没聊到相关的事」时回退。

    参数说明:
        points: 该 binding 的候选记忆点(``{"id", "payload", ...}``)。
        query_text: 用户这一轮的输入。
        now: 当前时间。
        top_k: 最多取几条(``BOT_MEMORY_TOP_K``)。

    返回参数:
        排序后的点列表(最多 ``top_k`` 条);候选为空时返回空列表。

    使用示例:
        ``picked = rank(points, turn.user_text, timezone.now(), 8)``

    备注信息:
        回退条件是 ``lexical < 0.05``(全部候选都不相关),此时按「置顶 + 最近 30 天」
        取 —— 「今天心情不好」这种没有任何字面线索的输入仍然能带上几条最近的事,
        比什么都不带更像记得住人。
    """
    candidates = [point for point in points if isinstance(point.get("payload"), dict)]
    if not candidates:
        return []
    limit = max(1, int(top_k))
    scored = []
    for point in candidates:
        payload = point["payload"]
        lexical = lexical_score(query_text, payload)
        scored.append((lexical, effective_score(payload, query_text, now), point))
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
    """记忆存储的接口(五个原语,读写路径与清空对账都建在它们之上)。

    设计要点:
        1. **原语尽量少**:``ensure`` / ``scroll`` / ``upsert`` / ``delete`` /
           ``binding_ids`` 五个就够支撑读路径、写路径、裁剪与孤儿对账 —— 抽象越小,
           内存假实现越不容易和生产实现分叉;
        2. **失败一律抛 ``MemoryUnavailable``**:调用方据此降级,不需要辨认底层异常;
        3. 画像点不需要单独的原语:它就是 ``kind=card`` 的一个点,复用同一组读写。
    """

    def ensure(self) -> bool:
        """确保集合与 payload 索引存在(幂等)。

        返回参数:
            True 表示这次真的建了集合;False 表示本来就有。

        使用示例:
            ``store.ensure()``(见 ``bot_seed`` / 首次写入)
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
            ``points = store.scroll(binding.pk, now=now)``(见 ``retrieve``)
        """
        raise NotImplementedError

    def upsert(self, point_id: str, payload: dict) -> None:
        """写入或覆盖一个点(``point_id`` 相同即覆盖)。

        参数说明:
            point_id: 点 id(Qdrant 要求 UUID 字符串)。
            payload: 完整 payload(覆盖语义,不是局部更新)。

        返回参数:
            无返回值。

        使用示例:
            ``store.upsert(point_id, payload)``(见 ``save_memory``)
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
            ``store.delete(binding.pk)``(见 ``clear``)
        """
        raise NotImplementedError

    def binding_ids(self, *, max_points: int | None = None) -> set[int]:
        """扫全集合取出出现过的 ``binding_id``(只读;孤儿对账用)。

        参数说明:
            max_points: 最多扫多少个点;``None`` 时扫到底(受 ``SCROLL_HARD_LIMIT`` 的页大小
                约束,页数不设上限)。

        返回参数:
            出现过的 ``binding_id`` 集合;点里没有该键时跳过。

        使用示例:
            ``seen = store.binding_ids()``(见 ``bot_memory_orphans`` 命令)

        备注信息:
            这是**唯一**一个不按 binding 过滤的读原语,只给「Qdrant 里有、库里没有」的差集
            对账用;业务读路径永远按 binding 过滤,不会拿整个集合去打分。
            集合大时它是一次全量 scroll(每页 ``SCROLL_HARD_LIMIT`` 条,只取 payload 的
            ``binding_id`` 一列),所以它只出现在命令里,不进接口与任务。
        """
        raise NotImplementedError


def _memory_filter(binding_id: int, kind: str, now: datetime | None,
                   pinned: bool | None, expired_ok: bool = False) -> dict:
    """拼 Qdrant 的过滤条件(binding ∧ 点类型 ∧ 未过期 ∧ 可选置顶)。

    ``kind=KIND_CARD`` 取画像点,``kind=KIND_MEMORY`` 取记忆点(= kind 不是 card):
    记忆点的 ``kind`` 存的是记忆分类(fact / event / …),不是点类型。
    """
    must: list[dict] = [{"key": "binding_id", "match": {"value": int(binding_id)}}]
    must_not: list[dict] = []
    if kind == KIND_CARD:
        must.append({"key": "kind", "match": {"value": KIND_CARD}})
    else:
        must_not.append({"key": "kind", "match": {"value": KIND_CARD}})
        if now is not None and not expired_ok:
            must.append({"key": "expires_at", "range": {"gt": _iso(now)}})
    if pinned is not None:
        must.append({"key": "pinned", "match": {"value": bool(pinned)}})
    body: dict = {"must": must}
    if must_not:
        body["must_not"] = must_not
    return body


class QdrantStore(MemoryStore):
    """``requests`` 直连 Qdrant REST 的实现(不引入 ``qdrant-client`` 依赖)。

    为什么不用官方客户端:只用到「建集合 / upsert / scroll / delete-by-filter /
    snapshot」五类调用,为它动 ``requirements.txt`` 会连带动 CI 镜像与依赖锁;
    `requests` 本来就在依赖里,五条 URL 比一个 SDK 更好排障。
    """

    def __init__(self, url: str | None = None, api_key: str | None = None,
                 timeout: float | None = None, collection: str = COLLECTION):
        """记下连接参数(不发起任何请求)。

        参数说明:
            url: Qdrant 地址;``None`` 取 ``BOT_QDRANT_URL``。
            api_key: ``api-key`` 头;``None`` 取 ``BOT_QDRANT_API_KEY``(内网无鉴权时为空)。
            timeout: 单次请求超时(秒);``None`` 取 ``DEFAULT_TIMEOUT``。
            collection: 集合名,默认 ``bot_memory_v1``。

        返回参数:
            无返回值(构造函数)。

        使用示例:
            ``QdrantStore()``(见 ``get_store``)

        备注信息:
            构造**不联网**:导入本模块或注入假实现时都不该产生副作用。
        """
        raw_url = str(url if url is not None else getattr(settings, "BOT_QDRANT_URL", ""))
        self.url = raw_url.rstrip("/")
        self.api_key = str(api_key if api_key is not None
                           else getattr(settings, "BOT_QDRANT_API_KEY", "") or "")
        self.timeout = float(timeout if timeout is not None else DEFAULT_TIMEOUT)
        self.collection = collection

    def _request(self, method: str, path: str, *, json_body=None, params=None) -> dict:
        """发一次 REST 调用,失败统一抛 ``MemoryUnavailable``。"""
        if not self.url:
            raise MemoryUnavailable("未配置 BOT_QDRANT_URL")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["api-key"] = self.api_key
        try:
            response = requests.request(
                method, f"{self.url}{path}", json=json_body, params=params,
                headers=headers, timeout=(self.timeout, self.timeout))
        except requests.RequestException as exc:
            logger.warning("Qdrant 请求失败 %s %s:%s", method, path, type(exc).__name__)
            raise MemoryUnavailable(f"Qdrant 请求失败:{type(exc).__name__}") from exc
        if response.status_code >= 400:
            raise MemoryUnavailable(f"Qdrant 返回 {response.status_code}",
                                    status_code=response.status_code)
        try:
            return response.json() if response.content else {}
        except ValueError as exc:
            raise MemoryUnavailable("Qdrant 响应不是合法 JSON") from exc

    def ensure(self) -> bool:
        """建集合与 payload 索引(已存在就什么都不做)。

        返回参数:
            True 表示这次建了集合;False 表示本来就有。

        使用示例:
            ``created = QdrantStore().ensure()``(见 ``bot_prune_memory`` 的兜底)

        备注信息:
            新版本 Qdrant 的建索引接口是 ``PUT /collections/{name}/index``;索引已存在
            时返回 200 而不是报错,所以整段是幂等的,可以每个任务调一次(代价是一次 GET)。
        """
        try:
            self._request("GET", f"/collections/{self.collection}")
            return False
        except MemoryUnavailable as exc:
            if exc.status_code != 404:
                raise
        self._request("PUT", f"/collections/{self.collection}", json_body={
            "vectors": {"size": PLACEHOLDER_VECTOR_DIM, "distance": "Dot"},
        })
        for field, schema in PAYLOAD_INDEXES.items():
            self._request("PUT", f"/collections/{self.collection}/index",
                          json_body={"field_name": field, "field_schema": schema},
                          params={"wait": "true"})
        logger.info("已创建 Qdrant 集合 %s(payload 索引 %s 个)",
                    self.collection, len(PAYLOAD_INDEXES))
        return True

    def scroll(self, binding_id: int, *, kind: str = KIND_MEMORY,
               now: datetime | None = None, pinned: bool | None = None,
               limit: int | None = None, expired_ok: bool = False) -> list[dict]:
        """按 binding / kind / 过期时间过滤取点。

        参数说明:
            binding_id: ``BotBinding`` 主键。
            kind: ``memory`` 或 ``card``。
            now: 当前时间;``None`` 取 ``timezone.now()``。
            pinned: 只取置顶 / 只取非置顶 / 不限。
            limit: 最多取多少点。
            expired_ok: True 时连过期点一起返回。

        返回参数:
            ``[{"id", "payload"}, ...]``;Qdrant 不可用时抛 ``MemoryUnavailable``。

        备注信息:
            复用的是 ``MemoryStore.scroll`` 的语义,这里只负责拼 REST 请求体。
        """
        if kind != KIND_CARD and now is None:
            now = timezone.now()
        max_per_user = int(getattr(settings, "BOT_MEMORY_MAX_PER_USER", 2000))
        body = {
            "filter": _memory_filter(binding_id, kind, now, pinned, expired_ok),
            "limit": min(SCROLL_HARD_LIMIT, int(limit or max_per_user)),
            "with_payload": True,
            "with_vector": False,
        }
        data = self._request("POST", f"/collections/{self.collection}/points/scroll",
                             json_body=body)
        points = ((data.get("result") or {}).get("points") or [])
        return [{"id": str(point.get("id")), "payload": point.get("payload") or {}}
                for point in points]

    def upsert(self, point_id: str, payload: dict) -> None:
        """写入或覆盖一个点(``point_id`` 相同即覆盖)。

        参数说明:
            point_id: 点 id(UUID 字符串)。
            payload: 完整 payload(覆盖语义)。

        返回参数:
            无返回值;失败抛 ``MemoryUnavailable``。

        备注信息:
            带 ``wait=true``:写完立刻可读,下一轮生成时一定看得到刚抽出的记忆。
        """
        self._request("PUT", f"/collections/{self.collection}/points",
                      json_body={"points": [{
                          "id": str(point_id), "vector": PLACEHOLDER_VECTOR,
                          "payload": payload,
                      }]}, params={"wait": "true"})

    def delete(self, binding_id: int, point_id: str | None = None) -> int:
        """删一条点或清空该 binding。

        参数说明:
            binding_id: ``BotBinding`` 主键。
            point_id: 要删的点 id;``None`` 表示按 binding 过滤删除。

        返回参数:
            删掉的条数;按 filter 删除时 Qdrant 不回报条数,统一返回 0。

        备注信息:
            调用方只把返回值写日志,不据此做业务判断。
        """
        if point_id is None:
            body = {"filter": {"must": [
                {"key": "binding_id", "match": {"value": int(binding_id)}}]}}
        else:
            body = {"points": [str(point_id)]}
        self._request("POST", f"/collections/{self.collection}/points/delete",
                      json_body=body, params={"wait": "true"})
        return 1 if point_id is not None else 0

    def binding_ids(self, *, max_points: int | None = None) -> set[int]:
        """扫全集合取出出现过的 ``binding_id``(分页 scroll,只取 payload 的一列)。

        参数说明:
            max_points: 最多扫多少个点;``None`` 时扫到底。

        返回参数:
            出现过的 ``binding_id`` 集合;Qdrant 不可用时抛 ``MemoryUnavailable``。

        使用示例:
            ``seen = QdrantStore().binding_ids()``(见 ``bot_memory_orphans`` 命令)

        备注信息:
            用 ``next_page_offset`` 翻页而不是 facet 接口:后者要求较新的 Qdrant 版本,
            而 scroll 分页在所有版本上语义一致。``with_payload`` 只要 ``binding_id`` 一列,
            避免把记忆正文跟着取回来(对账不需要正文,也不需要为了它多传流量)。
        """
        page = SCROLL_HARD_LIMIT
        found: set[int] = set()
        scanned = 0
        offset = None
        while True:
            body: dict = {"limit": page, "with_payload": ["binding_id"],
                          "with_vector": False}
            if offset is not None:
                body["offset"] = offset
            data = self._request("POST",
                                 f"/collections/{self.collection}/points/scroll",
                                 json_body=body)
            result = data.get("result") or {}
            points = result.get("points") or []
            for point in points:
                value = (point.get("payload") or {}).get("binding_id")
                if value is not None:
                    found.add(int(value))
            scanned += len(points)
            offset = result.get("next_page_offset")
            if not points or offset is None:
                break
            if max_points is not None and scanned >= int(max_points):
                break
        return found

    def create_snapshot(self) -> str:
        """让 Qdrant 打一个集合快照(供备份脚本取走)。

        返回参数:
            快照名(形如 ``bot_memory_v1-2026-12-06-10-00-00.snapshot``);失败抛
            ``MemoryUnavailable``。

        使用示例:
            ``name = QdrantStore().create_snapshot()``(见交接项里的备份接线)

        备注信息:
            本仓库**不**自己写备份:快照文件落在 Qdrant 的数据卷里,由主人把它纳入现有的
            备份链路(设计稿 §0.2「Qdrant 快照纳入现有备份」)。这里只提供一个可调的入口,
            免得将来备份要绕过本模块直接拼 URL。
        """
        data = self._request("POST", f"/collections/{self.collection}/snapshots")
        return str((data.get("result") or {}).get("name") or "")


class InMemoryStore(MemoryStore):
    """内存假实现:**只给单测与本地无 Qdrant 环境用**,不持久、不共享。

    设计要点:
        1. 语义与 ``QdrantStore`` 对齐(过期过滤、pinned 过滤、count),这样
           「打分排序」「去重合并」「裁剪」这些业务规则可以在没有 Qdrant 的 CI 上被钉住;
        2. 数据就是一个 ``dict[point_id, payload]``,用例可以直接断言里面有什么;
        3. 想验证降级路径时,用 ``FailingStore``(本文件末尾)或直接把它换成会抛
           ``MemoryUnavailable`` 的桩。
    """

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
        """内存版 scroll。

        参数说明:
            binding_id: ``BotBinding`` 主键。
            kind: ``memory`` 或 ``card``。
            now: 当前时间;``None`` 取 ``timezone.now()``。
            pinned: 只取置顶 / 只取非置顶 / 不限。
            limit: 最多取多少点。
            expired_ok: True 时连过期点一起返回。

        返回参数:
            ``[{"id", "payload"}, ...]``(按点 id 升序,保证结果可复现)。

        备注信息:
            过期 / kind / pinned 的过滤语义与 ``QdrantStore`` 逐条对齐,否则
            「生产能读到、用例读不到」这类分叉会一直藏着。
        """
        if kind != KIND_CARD and now is None:
            now = timezone.now()
        rows: list[dict] = []
        for point_id, payload in sorted(self.points.items()):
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

    def upsert(self, point_id: str, payload: dict) -> None:
        """内存版 upsert:覆盖同一个 key 的 payload。

        参数说明:
            point_id: 点 id。
            payload: 完整 payload(拷贝一份,避免用例改到调用方的对象)。

        返回参数:
            无返回值。

        备注信息:
            先 ``dict()`` 拷贝:调用方常常在循环里复用同一个 payload 变量。
        """
        self.points[str(point_id)] = dict(payload)

    def binding_ids(self, *, max_points: int | None = None) -> set[int]:
        """内存版全集合扫描:与 Qdrant 实现同语义。

        参数说明:
            max_points: 最多扫多少个点;``None`` 时扫到底。

        返回参数:
            出现过的 ``binding_id`` 集合。

        使用示例:
            ``seen = InMemoryStore.binding_ids()``(见 ``bot_memory_orphans`` 的用例)

        备注信息:
            按点 id 升序扫,``max_points`` 截断在同一个位置,与生产实现的「先扫到的先算」
            口径一致,用例的差集结果才可复现。
        """
        limit = int(max_points) if max_points is not None else len(self.points)
        found: set[int] = set()
        for index, (_point_id, payload) in enumerate(sorted(self.points.items())):
            if index >= limit:
                break
            value = payload.get("binding_id")
            if value is not None:
                found.add(int(value))
        return found

    def delete(self, binding_id: int, point_id: str | None = None) -> int:
        """内存版删除,返回真正删掉的条数。

        参数说明:
            binding_id: ``BotBinding`` 主键。
            point_id: 要删的点 id;``None`` 表示清空该 binding 的全部记忆点。

        返回参数:
            删掉的条数(可以实现「删不存在的点返回 0」这条语义)。

        备注信息:
            有真实条数正是内存实现的价值:用例能直接断言「清空之后确实是 0 条」。
        """
        if point_id is not None:
            return 1 if self.points.pop(str(point_id), None) is not None else 0
        doomed = [key for key, payload in self.points.items()
                  if int(payload.get("binding_id") or 0) == int(binding_id)]
        for key in doomed:
            del self.points[key]
        return len(doomed)


# --- 注入点:生产用一个按 URL 缓存的 QdrantStore,单测用 set_store 换掉 ---
_STORE_OVERRIDE: MemoryStore | None = None
_QDRANT_CACHE: dict[str, QdrantStore] = {}


def set_store(store: MemoryStore | None) -> None:
    """替换全局存储实现(单测用);传 ``None`` 恢复默认。

    参数说明:
        store: 要注入的存储;``None`` 表示回到「按配置建 QdrantStore」。

    返回参数:
        无返回值。

    使用示例:
        ``set_store(InMemoryStore())``(见 ``bot/test_memory.py`` 的 ``setUp``)

    备注信息:
        这是**测试专用**的窄接口:生产代码永远不调用它,注入点集中在一个函数里,
        免得每处 ``get_store()`` 各自想办法。
    """
    global _STORE_OVERRIDE
    _STORE_OVERRIDE = store


def get_store() -> MemoryStore:
    """取当前存储实现。

    返回参数:
        ``MemoryStore`` 实例。

    使用示例:
        ``store = get_store()``(见本模块各读写函数)

    备注信息:
        Qdrant 实例按 ``(url, collection)`` 缓存:``QdrantStore`` 自身无连接池,
        但缓存掉对象可以让「同一进程只解析一次配置」这件事成立(也便于打日志比对)。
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
        ``if memory_enabled(binding): ...``(见 ``bot/tasks.py`` 的 ``_respond``)

    备注信息:
        「零写入零检索」的口径就落在这一个函数上:关掉时读路径与写路径**都不碰 Qdrant**,
        连一次 scroll 都不发 —— 关掉记忆的用户不该为它付任何延迟。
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
        ``card = load_card(binding)``(见 ``bot/ops_views.py`` 的记忆页)

    备注信息:
        与 ``retrieve`` 分开是刻意的:运营页只要画像,不该为它跑一遍 2000 条的打分;
        两条路径共用 ``_card_payload`` 的白名单过滤,免得一处显示、一处不显示。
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
    """读路径:取画像、置顶与相关记忆(设计稿 §6.2)。

    参数说明:
        binding: ``BotBinding`` 实例。
        query_text: 用户这一轮的输入(用来算字面相关度)。
        now: 当前时间;``None`` 取 ``timezone.now()``。

    返回参数:
        ``MemoryContext(card, memories, degraded)``;记忆关掉时为空上下文,
        Qdrant 不可用时 ``degraded=True`` 且只有空记忆。

    使用示例:
        ``context = retrieve(binding, turn.user_text)``
        (见 ``bot/tasks.py`` 的 ``_respond``)

    备注信息:
        **永不抛异常**:Qdrant 挂了只是「这次想不起来」,不能让回复跟着失败。
        置顶记忆与画像单独取(它们不该被 2000 条上限和 top-K 挤掉),
        这里用两次 scroll 换「置顶永远在」。
    """
    if not memory_enabled(binding) or revisions.pending_clear(binding.pk):
        return MemoryContext(card=None, memories=[], degraded=False)
    current = now or timezone.now()
    store = get_store()
    top_k = int(getattr(settings, "BOT_MEMORY_TOP_K", 8))
    try:
        card_point = (store.scroll(binding.pk, kind=KIND_CARD, limit=1) or [None])[0]
        pinned = store.scroll(binding.pk, now=current, pinned=True, limit=PINNED_LIMIT)
        candidates = store.scroll(binding.pk, now=current, pinned=False)
    except MemoryUnavailable as exc:
        logger.warning("记忆检索降级 binding=%s:%s", binding.pk, exc)
        metrics.BOT_MEMORY.labels(op="degraded").inc()
        return MemoryContext(card=None, memories=[], degraded=True)
    picked = rank(candidates, query_text, current, top_k)
    rows: list[str] = []
    for point in [*pinned, *picked]:
        content = str(point["payload"].get("content") or "").strip()
        if content and content not in rows:
            rows.append(content)
    metrics.BOT_MEMORY.labels(op="recall").inc()
    metrics.BOT_MEMORY_RECALLED.observe(len(rows))
    return MemoryContext(card=_card_payload(card_point), memories=rows, degraded=False)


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
        (见 ``bot/views.py`` 的 ``memories``)

    备注信息:
        游标是 ``(created_at, id)`` 的 base64 —— Qdrant 的 scroll 只能按点 id 翻,
        「按创建时间倒序」这件事只能取回后在 Python 里排,所以游标也按同一口径编。
        单 binding 上限 2000 条,一次全取再切片是可接受的(与读路径同一份数据量)。

        Qdrant 不可用时**抛 ``MemoryUnavailable``**(不吞):列表接口要据此回 503,
        而不是假装「你没有记忆」—— 那种假象会让用户以为记忆被清空了。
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
        ``store.upsert(card_point_id(binding.pk), payload)``(见 ``patch_card``)

    备注信息:
        用派生 id 而不是「先查再建」:并发两轮同时写画像时,upsert 天然只留一个点,
        不会出现「两个画像点各说各话」。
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
    store.upsert(str(point["id"]), payload)


def find_similar(points: list[dict], content: str,
                 threshold: float = FUZZY_MERGE_THRESHOLD) -> dict | None:
    """在候选点里找「同一件事换个说法」的那一条。

    参数说明:
        points: 候选记忆点(该 binding 未过期的全部记忆)。
        content: 待写入的正文。
        threshold: 相似度阈值,默认 ``FUZZY_MERGE_THRESHOLD``(0.85)。

    返回参数:
        相似度最高且超阈值的点;没有则 ``None``。

    使用示例:
        ``hit = find_similar(points, "她住在杭州")``(见 ``save_memory``)

    备注信息:
        只比正文不比标签:标签相同但内容不同是两件事(「在城市」既能写杭州也能写绍兴)。
    """
    best: dict | None = None
    best_score = 0.0
    for point in points:
        score = dice_similarity(content, str(point["payload"].get("content") or ""))
        if score > best_score:
            best, best_score = point, score
    return best if best and best_score >= threshold else None


def save_memory(binding, item: dict, *, now: datetime | None = None) -> str:
    """写一条记忆(精确 + 模糊两层去重后决定「新增 / 合并」)。

    参数说明:
        binding: ``BotBinding`` 实例。
        item: 抽取结果里的一条,用到 ``content`` / ``kind`` / ``salience`` / ``pinned``
            / ``tags``。
        now: 当前时间;``None`` 取 ``timezone.now()``。

    返回参数:
        ``created``(新增了一个点)/ ``merged``(合并进已有的点)/ ``skipped``(内容为空)
        / ``unavailable``(Qdrant 不可用)/ ``disabled``(记忆关着)。

    使用示例:
        ``outcome = save_memory(binding, {"content": "她叫林夏", "salience": 4})``

    备注信息:
        合并而不是新增,是「同一件事说三遍长成三条」的唯一解药:``content_hash`` 挡住
        一字不差的重复,模糊相似度挡住换了个说法的重复。``salience`` 取大是为了
        「后来又说了一次,权重不该下降」。

        **入库前一律打码**(手机号 / 身份证 / 邮箱 / 链接 / 详细住址):抽取侧
        ``bot/tasks.py::_clean_item`` 已经打过一次,这里再打一次是刻意的 —— 记忆的写入
        入口只有这一个,把「不许把手机号写进库」钉在这一层,将来新增写入方不会漏。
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
        points = store.scroll(binding.pk, now=current, limit=SCROLL_HARD_LIMIT)
        exact = next((point for point in points
                      if point["payload"].get("content_hash") == fresh["content_hash"]), None)
        hit = exact or find_similar(points, content)
        if hit is not None:
            _merge_into(store, hit, fresh, current)
            metrics.BOT_MEMORY.labels(op="merge").inc()
            return "merged"
        store.upsert(_new_point_id(), fresh)
    except MemoryUnavailable as exc:
        logger.warning("记忆写入降级 binding=%s:%s", binding.pk, exc)
        metrics.BOT_MEMORY.labels(op="degraded").inc()
        return "unavailable"
    metrics.BOT_MEMORY.labels(op="extract").inc()
    return "created"


def patch_card(binding, patch: dict, *, confidence: float, now: datetime | None = None) -> bool:
    """把 ``card_patch`` 合并进该 binding 的画像点。

    参数说明:
        binding: ``BotBinding`` 实例。
        patch: 抽取结果里的 ``card_patch``(键只认 ``CARD_KEYS``)。
        confidence: 这一轮抽取的整体置信度。
        now: 当前时间;``None`` 取 ``timezone.now()``。

    返回参数:
        True 表示画像有变化并已写入;False 表示没有可写的键 / Qdrant 不可用。

    使用示例:
        ``patch_card(binding, payload["card_patch"], confidence=0.9)``

    备注信息:
        合并规则(设计稿 §6.3):列表字段「追加 + 去重」,标量字段只有
        ``confidence >= 0.8`` 才覆盖 —— 低置信的一句话不该把人家的城市改掉。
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
        })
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
    """「忘掉……」:把相似度够高的既有记忆标成过期(不真删)。

    参数说明:
        binding: ``BotBinding`` 实例。
        hint_text: 用户想忘掉的内容(抽取侧给的那条正文)。
        now: 当前时间;``None`` 取 ``timezone.now()``。

    返回参数:
        标记成过期的条数;记忆关闭或 Qdrant 不可用时为 0。

    使用示例:
        ``expired = forget(binding, "我前任叫小雅")``

    备注信息:
        **只标过期、不删点**:模型误解「忘掉这回事吧」的成本,是下次还记得;
        真删的成本是不可恢复 —— 所以真删除只走用户亲手调 ``DELETE /bots/memories``。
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
        for point in store.scroll(binding.pk, now=current, limit=SCROLL_HARD_LIMIT):
            payload = point["payload"]
            if dice_similarity(hint, str(payload.get("content") or "")) < FORGET_SIMILARITY:
                continue
            payload = dict(payload)
            payload["expires_at"] = _iso(current)
            store.upsert(str(point["id"]), payload)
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
        (见 ``bot/views.py`` 的 ``memory_detail``)

    备注信息:
        「不属于当前用户」与「不存在」**返回同一个结果**:前者若回 403 就成了
        「这个点存在」的信息泄漏。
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
        ``removed = clear(binding)``;生产路径按主键调 ``clear_binding(binding.pk)``
        (见 ``bot/purge.py`` 的 ``execute``)

    备注信息:
        按 ``binding_id`` 过滤删除,不碰别人的点:一个用户同时只有一个 active binding,
        但历史 binding 的点可能还留着(解绑不自动清),用户清空只清当前这个。

        **存储不可用时抛 ``MemoryUnavailable``,不再返回 0**:返回 0 表示「存储是好的、
        本来就一条都没有」,两者混在一起会让接口把「清空失败」回成 204 —— 用户以为删干净了,
        实际一条没删。调用方要么把它变成 503(用户侧接口),要么交给待办表重试(任务 /
        命令),没有第三种处理方式。
    """
    return clear_binding(int(binding.pk))


def clear_binding(binding_id: int) -> int:
    """按绑定主键清空记忆点与画像点(``clear`` 的按 id 版本)。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        删掉的条数;``0`` 只表示「确实一条都没有」。

    使用示例:
        ``removed = clear_binding(purge.binding_id)``(见 ``bot/purge.py`` 的 ``execute``)

    备注信息:
        注销 / 解绑 / 孤儿对账这几条路径**手上只有主键**(绑定行已经删了或本来就没有行),
        拿不到 ``BotBinding`` 实例,所以真正的删除动作落在按 id 的这个函数上;
        ``clear`` 只是它的对象版本,两者共用一份实现,不会出现「接口清得干净、任务清不干净」。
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
        ``stats = prune_binding(binding.pk)``(见 ``bot_prune_memory`` 命令)

    备注信息:
        「置顶不参与裁剪」是硬口径:用户明确让它记住的事不能因为「分数低」被剪掉。
        排序用 ``effective_score`` + 空查询(等价于「按显著度与新近度排」),
        与读路径的打分同一份公式,不会出现「读的时候重要、裁的时候不重要」。
    """
    if revisions.pending_clear(binding_id):
        return {"expired": 0, "trimmed": 0}
    current = now or timezone.now()
    limit = int(max_per_user if max_per_user is not None else
                getattr(settings, "BOT_MEMORY_MAX_PER_USER", 2000))
    store = get_store()
    stats = {"expired": 0, "trimmed": 0}
    # 过期点:read 路径的 scroll 会把它们过滤掉,裁剪要显式把它们取回来删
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
        mutable.sort(key=lambda point: -effective_score(point["payload"], "", current))
        for point in mutable[keep:]:
            store.delete(binding_id, str(point["id"]))
            stats["trimmed"] += 1
    if stats["expired"] or stats["trimmed"]:
        metrics.BOT_MEMORY.labels(op="prune").inc()
    return stats
