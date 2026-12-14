"""昵称布隆过滤器:注册页「这个昵称能不能用」的快速预检。

定位(别写反):**它不是真源**。真源是 ``users_profile`` 上 ``NULLIF(nickname,'')``
的唯一索引。本模块只回答一个问题——「这个昵称**一定**没被占用吗」:

- 返回 ``False``:一定没被占用(前提是写入路径每次都 ``add`` 过,见设计文档 §3.2 第 1 条);
- 返回 ``True``:可能被占用 —— 调用方**必须**回查数据库才能下结论。

为什么允许「残留」:布隆过滤器不能删除元素,用户改名后旧昵称会永远留在里面。这就是
设计文档里说的假阳性,代价只是一次多余的 DB 查询,不会误判「可用」。

关联文档:
    - 设计与参数:docs/superpowers/specs/2026-12-14-nickname-unique-and-qr-friend-design.md §3.2–§3.3
    - 运维(上线后必跑重建):docs/ops/runbook.md
"""

from __future__ import annotations

import hashlib
import logging
import math
from collections.abc import Iterable

from django.conf import settings
from django_redis import get_redis_connection

logger = logging.getLogger(__name__)

KEY = "users:nickname:bloom:v1"
READY_KEY = f"{KEY}:ready"
COUNT_KEY = f"{KEY}:count"

CAPACITY = int(getattr(settings, "NICKNAME_BLOOM_CAPACITY", 200_000))
ERROR_RATE = 1e-4
BATCH = 500


def shape() -> tuple[int, int]:
    """按容量与误判率算出位数组长度与哈希个数。

    参数说明:
        无(参数来自模块常量与 settings)。

    返回参数:
        ``(m, k)``:``m`` 是位数组长度(bit),``k`` 是哈希函数个数。

    使用示例:
        ``bits, hashes = shape()``(见 ``users/test_nickname_bloom.py``)

    备注信息:
        标准最优公式 ``m = -n·ln p / (ln2)²``、``k = (m/n)·ln2``;
        ``n`` 取 ``NICKNAME_BLOOM_CAPACITY``,``p`` 固定 1e-4(≈0.46 MB / 13 次哈希)。
    """
    m = int(-(CAPACITY * math.log(ERROR_RATE)) / (math.log(2) ** 2))
    k = max(1, int(round((m / CAPACITY) * math.log(2))))
    return m, k


def _indexes(nickname: str, m: int, k: int) -> list[int]:
    """算出昵称的 ``k`` 个位下标(双哈希)。

    参数说明:
        nickname: 昵称原文(调用方已 strip)。
        m: 位数组长度。
        k: 哈希个数。

    返回参数:
        长度 ``k`` 的下标列表。

    使用示例:
        ``_indexes("小明", 3831261, 13)``

    备注信息:
        双哈希 ``h1 + i·h2`` 是 Kirsch-Mitzenmacher 的经典做法,一次计算得到 k 个独立哈希,
        比调 k 次 ``hashlib`` 便宜;``h2`` 强制为奇数,避免步长与 m 有公因子时下标退化。
    """
    raw = nickname.encode("utf-8")
    h1 = int.from_bytes(hashlib.blake2b(raw, digest_size=8, person=b"nick-1").digest(), "big")
    h2 = int.from_bytes(hashlib.blake2b(raw, digest_size=8, person=b"nick-2").digest(), "big") | 1
    return [(h1 + i * h2) % m for i in range(k)]


def _client():
    """拿原始 Redis 连接(``SETBIT``/``GETBIT`` 不走 Django cache 的序列化)。

    参数说明:
        无。

    返回参数:
        ``redis.Redis`` 连接对象(由 ``django_redis`` 按 ``settings.CACHES`` 复用连接池)。

    使用示例:
        ``_client().getbit(KEY, 0)``(见本模块 ``exists``)

    备注信息:
        ``get_redis_connection`` 拿到的连接**不带** cache 的 ``KEY_PREFIX``,键名就是
        本模块常量,与 ``redis-cli`` 里看到的一致(排障时可以直接数位)。
    """
    return get_redis_connection("default")


def add(nickname: str) -> None:
    """把一个昵称写入过滤器(必须在昵称真实落库之后调用)。

    参数说明:
        nickname: 昵称原文;空串直接忽略(空昵称映射 NULL,不参与唯一性)。

    返回参数:
        无返回值。

    使用示例:
        ``transaction.on_commit(lambda: nickname_bloom.add(profile.nickname), robust=True)``

    备注信息:
        **每次昵称写入成功都必须调它**,漏一次就产生假阴性;写失败只记日志,
        由 ``nickname_bloom_rebuild`` 自愈,绝不能让 Redis 抖动拖垮改名接口。
        写入条数超过 ``NICKNAME_BLOOM_CAPACITY`` 时打 warning:误判率会开始变差,
        该换 ``v2`` 键了(见设计文档 §3.3 末)。
    """
    nickname = (nickname or "").strip()
    if not nickname:
        return
    m, k = shape()
    client = _client()
    pipe = client.pipeline(transaction=False)
    for index in _indexes(nickname, m, k):
        pipe.setbit(KEY, index, 1)
    pipe.incr(COUNT_KEY)
    counts = pipe.execute()
    total = counts[-1]
    if isinstance(total, int) and total > CAPACITY:
        logger.warning("昵称布隆过滤器写入数 %s 已超容量 %s,该换 v2 键了", total, CAPACITY)


def add_many(nicknames: Iterable[str]) -> int:
    """批量写入,返回实际写入条数。

    参数说明:
        nicknames: 昵称可迭代对象。

    返回参数:
        写入条数(空串被跳过,不计入)。

    使用示例:
        ``add_many(Profile.objects.exclude(nickname="").values_list("nickname", flat=True))``

    备注信息:
        逐条走 :func:`add`(一条一条 pipeline),不追求吞吐:这个入口只服务「小批量补写」,
        全量重建请用 :func:`rebuild`。
    """
    written = 0
    for nickname in nicknames:
        if not (nickname or "").strip():
            continue
        add(nickname)
        written += 1
    return written


def exists(nickname: str) -> bool:
    """问「这个昵称可能被占用吗」。

    参数说明:
        nickname: 昵称原文;空串一律返回 ``False``。

    返回参数:
        ``False`` = **一定没有**人用;``True`` = 可能存在,调用方必须回查数据库。

    使用示例:
        ``if not nickname_bloom.exists(value): return available``

    备注信息:
        全 1 才算命中;任一 bit 为 0 即可断定「没写过」。
        **不要把 ``True`` 当结论**:假阳性率 1e-4,命中只是「多查一次 DB」的信号。
    """
    nickname = (nickname or "").strip()
    if not nickname:
        return False
    m, k = shape()
    pipe = _client().pipeline(transaction=False)
    for index in _indexes(nickname, m, k):
        pipe.getbit(KEY, index)
    return all(bool(value) for value in pipe.execute())


def is_ready() -> bool:
    """过滤器是否已建好(哨兵键存在)。

    参数说明:
        无。

    返回参数:
        ``True`` 表示可信;``False`` 表示调用方应改走数据库兜底。

    使用示例:
        ``if not nickname_bloom.is_ready(): return degraded_path()``

    备注信息:
        新环境 / 重建期间哨兵不存在,此时 ``exists()`` 全返回 ``False`` —— 看起来像
        「全都能用」,这正是必须靠哨兵拦住的原因。
    """
    return bool(_client().exists(READY_KEY))


def clear() -> None:
    """清空过滤器与哨兵(测试与重建前用)。

    参数说明:
        无。

    返回参数:
        无返回值。

    使用示例:
        ``nickname_bloom.clear()``(见 ``users/test_nickname_bloom.py`` 的 ``setUp``)

    备注信息:
        清空后 ``is_ready()`` 变 ``False``,接口会切到 DB 兜底 —— 这正是「降级」的现场。
    """
    _client().delete(KEY, READY_KEY, COUNT_KEY)


def mark_ready() -> None:
    """置就绪哨兵。

    参数说明:
        无。

    返回参数:
        无返回值。

    使用示例:
        ``nickname_bloom.mark_ready()``(见本文件 ``rebuild``)

    备注信息:
        只应在位数组写完**之后**调用;先置哨兵再写位会让查询看到半成品(假阴性)。
    """
    _client().set(READY_KEY, 1)


def rebuild(nicknames: Iterable[str]) -> int:
    """清空后按给定昵称全量重建,并置就绪哨兵。

    参数说明:
        nicknames: 全量昵称(通常是 ``Profile.objects.exclude(nickname="")``)。

    返回参数:
        重建后写入的昵称条数。

    使用示例:
        ``python manage.py nickname_bloom_rebuild``(见 ``docs/ops/runbook.md``)

    备注信息:
        先写临时键再 ``RENAME``:重建过程中进来的查询会看到「旧键仍在」而不是半成品,
        ``RENAME`` 是原子的,切换瞬间完成。昵称为空时直接删键(``RENAME`` 不存在的键会抛错)。
    """
    m, k = shape()
    tmp_key = f"{KEY}:rebuild"
    client = _client()
    client.delete(tmp_key)
    written = 0
    pipe = client.pipeline(transaction=False)
    pending = 0
    for nickname in nicknames:
        nickname = (nickname or "").strip()
        if not nickname:
            continue
        for index in _indexes(nickname, m, k):
            pipe.setbit(tmp_key, index, 1)
        pending += 1
        written += 1
        if pending >= BATCH:
            pipe.execute()
            pipe = client.pipeline(transaction=False)
            pending = 0
    if pending:
        pipe.execute()
    if written:
        client.rename(tmp_key, KEY)
    else:
        client.delete(tmp_key, KEY)
    client.set(COUNT_KEY, written)
    mark_ready()
    logger.info("昵称布隆过滤器重建完成:nicknames=%s", written)
    return written
