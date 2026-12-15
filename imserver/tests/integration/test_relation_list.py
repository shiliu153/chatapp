"""内部接口 `POST /internal/pair_list` 与 `POST /internal/blacklist_list` 的集成测试(S3 第一单)。

背景:`docs/superpowers/archive/specs/2026-12-11-s3-relation-sync-reconcile-design.md` §2 要求 imserver
先提供两个**只读**列举接口,backend 的对账命令才有办法发现「IM 侧多出来的关系」。

- `POST /internal/pair_list` `{"uid","limit","cursor"}` → `{"ok":true,"peers":[...],"next_cursor":N}`
- `POST /internal/blacklist_list` 同上,字段名 `owners`,语义是「**谁把 uid 拉黑了**」

覆盖的判据:

1. 分页**不重不漏**:按 limit=3 一路翻到 `next_cursor=0`,拼起来的序列与期望集合逐一相等;
2. 方向正确:A 拉黑 B ⇒ `blacklist_list(B)` 里有 A、`blacklist_list(A)` 里**没有** B;
3. 空值:从没被配对 / 拉黑过的 uid 回空列表 `next_cursor=0`,**不是**报错(对账要给陌生账号发);
4. `limit` 越界:0 / 省略按缺省 500,超上限按 2000(用 2100 条真实关系量级验证);
5. 只回 id:响应体里没有昵称等资料,键集合是精确的。

量级用例的 2100 条关系用 `pymysql` 一条 `INSERT` 直接造:逐条走 `/internal/pair` 会让这条
用例从毫秒级变成十几秒(每条约一次 TCP + HMAC + INSERT),而本用例验证的是**读**接口。

两处读回断言(配对 / 拉黑刚写完就列举、清理完再列举)走 `_support.wait_until`(#785):
`/internal/*` 没有限流桶,轮询次数不受 read / search 那两张表约束,超时会把最后一次
观察值一起抛出来。
"""

import os
import time
from urllib.parse import urlsplit

import pymysql

from _support import call, ensure, pair, wait_until

LIMIT_DEFAULT = 500
LIMIT_MAX = 2000


def db():
    """连测试容器里的 MySQL(批量造数用)。

    Returns:
        `pymysql` 连接(自动提交)。
    """
    parts = urlsplit(os.environ["IM_MYSQL_DSN"])
    return pymysql.connect(
        host=parts.hostname,
        port=parts.port or 3306,
        user=parts.username,
        password=parts.password,
        database=parts.path.lstrip("/"),
        autocommit=True,
    )


def pair_list(uid: int, **kwargs):
    """调一次 `/internal/pair_list`。

    Args:
        uid: 要列举的账号 id。
        **kwargs: 其余请求字段(`limit` / `cursor`)。

    Returns:
        响应 JSON。
    """
    return call("/internal/pair_list", {"uid": uid, **kwargs})


def blacklist_list(uid: int, **kwargs):
    """调一次 `/internal/blacklist_list`。

    Args:
        uid: 要列举的账号 id。
        **kwargs: 其余请求字段(`limit` / `cursor`)。

    Returns:
        响应 JSON。
    """
    return call("/internal/blacklist_list", {"uid": uid, **kwargs})


def block(owner: int, peer: int) -> None:
    """建立一条拉黑关系(owner 拉黑 peer)。

    Args:
        owner: 拉黑发起方。
        peer: 被拉黑方。
    """
    call("/internal/blacklist", {"owner": owner, "peer": peer, "action": "add"})


def case_pair_list_pages(base: int) -> None:
    """分页不重不漏 + 两侧(我大 / 我对端小)合并后仍升序。

    Args:
        base: 本轮的账号 id 起点。
    """
    uid = base + 100
    # 故意两侧都有:大于 uid 的走 (user_a,user_b),小于 uid 的走 (user_b,user_a)。
    # 只测一侧的话删掉任何一条分支都还能绿 —— 那正是最容易漏的地方。
    peers = [uid - 3, uid - 1, uid + 1, uid + 2, uid + 5, uid + 7, uid + 9]
    ensure(uid)
    for peer in peers:
        pair(uid, peer)
    expected = sorted(peers)

    # 七条配对是**刚写进去**的:先轮询到「一次问全能看到这七条」再走分页断言,
    # 否则分页走到一半读到「少一条」会表现成「分页不重不漏坏了」(#785)。
    # /internal/* 没有限流桶,轮询次数不受 read/search 那两张表约束。
    wait_until(
        lambda: pair_list(uid, limit=100)["peers"],
        lambda peers_now: peers_now == expected,
        what=f"u{uid} 的七条配对进 pair_list",
    )

    walked = []
    cursor = 0
    pages = 0
    while True:
        body = pair_list(uid, limit=3, cursor=cursor)
        assert body["ok"] is True, body
        assert set(body) == {"ok", "peers", "next_cursor"}, body
        assert len(body["peers"]) <= 3, body
        walked.extend(body["peers"])
        pages += 1
        assert pages <= 10, walked
        if body["next_cursor"] == 0:
            break
        # next_cursor 必须是本页最后一个 id(keyset 游标),不是偏移量
        assert body["next_cursor"] == body["peers"][-1], body
        cursor = body["next_cursor"]

    assert walked == expected, (walked, expected)
    assert len(set(walked)) == len(walked), walked

    # 单页取完一次给全:仍是升序、没有下一页
    whole = pair_list(uid, limit=100)
    assert whole["peers"] == expected and whole["next_cursor"] == 0, whole

    # 游标直接给「已有最大值」⇒ 空页;给中间值 ⇒ 只回更大的那些
    assert pair_list(uid, limit=10, cursor=expected[-1])["peers"] == []
    assert pair_list(uid, limit=10, cursor=uid)["peers"] == [uid + 1, uid + 2, uid + 5,
                                                           uid + 7, uid + 9]


def case_blacklist_direction(base: int) -> None:
    """方向:A 拉黑 B ⇒ `blacklist_list(B)` 有 A,`blacklist_list(A)` 没有 B。

    Args:
        base: 本轮的账号 id 起点。
    """
    a, b, c = base + 200, base + 201, base + 202
    for uid in (a, b, c):
        ensure(uid)
    block(a, b)
    block(c, b)

    owners = wait_until(
        lambda: blacklist_list(b, limit=100),
        lambda body: body.get("owners") == [a, c],
        what=f"两条拉黑关系进 blacklist_list(u{b})",
    )
    assert owners["ok"] is True, owners
    assert set(owners) == {"ok", "owners", "next_cursor"}, owners
    assert owners["owners"] == [a, c], owners
    assert owners["next_cursor"] == 0, owners

    # 反过来问「a 被谁拉黑了」不能看到 b —— 写反方向的实现会在这里红
    assert blacklist_list(a, limit=100)["owners"] == []
    assert blacklist_list(c, limit=100)["owners"] == []

    # 分页在同一方向上也成立
    first = blacklist_list(b, limit=1)
    assert first["owners"] == [a] and first["next_cursor"] == a, first
    rest = blacklist_list(b, limit=1, cursor=first["next_cursor"])
    assert rest["owners"] == [c] and rest["next_cursor"] == 0, rest


def case_empty(base: int) -> None:
    """从没出现过的 uid ⇒ 空列表而不是报错。

    Args:
        base: 本轮的账号 id 起点。
    """
    ghost = base + 300
    for body, key in ((pair_list(ghost), "peers"), (blacklist_list(ghost), "owners")):
        assert body["ok"] is True, body
        assert body[key] == [] and body["next_cursor"] == 0, body


def case_limit_bounds(base: int) -> None:
    """`limit` 缺省 500、上限 2000,越界按上限(用 2100 条真实关系验证)。

    Args:
        base: 本轮的账号 id 起点。
    """
    uid = base + 400
    first_peer = uid + 1000
    total = 2100
    connection = db()
    try:
        with connection.cursor() as cursor:
            values = ",".join(
                f"({uid},{first_peer + offset},0)" for offset in range(total)
            )
            cursor.execute(
                f"INSERT INTO im_pair (user_a,user_b,created_at) VALUES {values}"
            )

        capped = wait_until(
            lambda: pair_list(uid, limit=5000),
            lambda body: len(body["peers"]) == LIMIT_MAX,
            what="2100 条关系进 pair_list(上限收到 2000)",
        )
        assert capped["peers"][0] == first_peer, capped["peers"][:1]
        assert capped["peers"][-1] == first_peer + LIMIT_MAX - 1, capped["peers"][-1:]
        assert capped["next_cursor"] == capped["peers"][-1], capped["next_cursor"]

        # 省略 limit 与显式 0 都按缺省 500 处理(0 在 keyset 分页里没有意义)
        for body in (pair_list(uid), pair_list(uid, limit=0)):
            assert len(body["peers"]) == LIMIT_DEFAULT, len(body["peers"])
            assert body["next_cursor"] == first_peer + LIMIT_DEFAULT - 1, body["next_cursor"]
    finally:
        with connection.cursor() as cursor:
            cursor.execute(f"DELETE FROM im_pair WHERE user_a={uid}")
        connection.close()

    # 造的数据清掉之后回到空页:确认上面吃到的不是别的用例留下的行
    wait_until(
        lambda: pair_list(uid, limit=10)["peers"],
        lambda peers_now: peers_now == [],
        what=f"清理后 u{uid} 的 pair_list 回到空页",
    )


def main() -> None:
    """依次跑四条判据(账号 id 按时间 + pid 取号,与其它用例不撞号)。"""
    base = 800000 + (int(time.time() * 1000) + os.getpid()) % 90000
    case_pair_list_pages(base)
    case_blacklist_direction(base)
    case_empty(base)
    case_limit_bounds(base)
    print(
        "test_relation_list ok: pair_list 分页不重不漏 / 两侧合并升序 / "
        "blacklist_list 方向正确 / 空 uid 回空列表 / limit 缺省 500 上限 2000"
    )


main()
