"""`POST /im/api/messages/delete`(多选删除,批次 T)的 HTTP 集成测试。

覆盖验收口径(设计见 `docs/superpowers/archive/plans/2026-11-10-batch-t-chat-polish.md` Task 1):
    1. 删后**我的**历史不含、**对端历史仍含**(单方语义);
    2. 删未读 → 未读减少;删已读 → 未读**不变**;
    3. 删掉最后一条后**我的** `last_message` 落到上一条可见、对端不变、`last_seq` 不变;
    4. 搜索不再命中(对端仍能搜到);
    5. 超限:51 条 / 空数组 / 元素非法 → `400` + `42201`;
    6. 幂等:同一批删两次,第一次 `deleted=N`、第二次 `deleted=0`,历史条数不变;
    7. 别人的 `msg_id` 混在批量里 → 不报错、不计入 `deleted`、那条消息对谁都还在;
    8. 无 token → `401` + `40101`;`GET` → `405` + `40501`。

设计要点:每个场景用**独立账号对**,因为该接口按账号限流(令牌桶 1/s、突发 10),
一组用例连打十几次会被自己的限流挡成 `429`(那不是被测行为)。

读回断言(历史 / 未读 / 会话摘要 / 搜索命中)全部经过 `_support.wait_until`(#785):
发送与删除都是**写**,换一条连接读回来有可见性窗口 —— 轮询有上限(默认 5s)、超时把
最后一次观察值一起抛出来,所以慢机器上不会再表现成「未读数算错了」。
"""

import asyncio
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

import websockets

# JWT 签发与写入可见性轮询都走 `_support` 那一份(#785),本文件不再自带副本。
from _support import call, ensure, pair, token, wait_until

WS = os.environ.get("IM_TEST_WS", "ws://127.0.0.1:19100/im/ws")
HTTP = os.environ.get("IM_TEST_HTTP", "http://127.0.0.1:19101/im/api")


def request(uid, path: str, payload=None, method: str = "GET"):
    """发一次 HTTP 请求并返回 `(状态码, JSON)`,4xx/5xx 不抛异常。

    Args:
        uid: 账号 id;`None` 表示不带令牌(用来验证 401)。
        path: 相对 `http_url` 的路径,如 `/messages/delete`。
        payload: JSON 请求体;`None` 表示不带 body。
        method: HTTP 方法。

    Returns:
        `(状态码, 解析后的 JSON)`。
    """
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if uid is not None:
        headers["Authorization"] = f"Bearer {token(uid)}"
    req = urllib.request.Request(HTTP + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=3) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        body = error.read()
        return error.code, json.loads(body) if body else {}


def delete(uid, ids):
    """调用多选删除接口。

    Args:
        uid: 账号 id。
        ids: 消息 id 列表(字符串或整数混着传,接口两种都收)。

    Returns:
        `(状态码, JSON)`。
    """
    return request(uid, "/messages/delete", {"ids": ids}, "POST")


def history(uid: int, peer: int):
    """取我和某人的历史消息(旧 → 新)。

    Args:
        uid: 请求者账号 id。
        peer: 对端账号 id。

    Returns:
        `items` 列表。
    """
    status, body = request(uid, f"/messages?peer=u{peer}&limit=50")
    assert status == 200, body
    return body["items"]


def conversation_of(uid: int, peer: int):
    """取会话列表里与某人对谈的那一项。

    Args:
        uid: 请求者账号 id。
        peer: 对端账号 id。

    Returns:
        列表项(含 `unread` / `last_message` / `last_seq`);列表里还没有这一项时返回 `None`。

    备注信息:
        返回 `None` 而不是直接抛,是为了能放进 `wait_until` 里轮询(#785):刚落库的会话
        在别的连接上可能还看不到,那时该等而不是当场失败。
    """
    status, body = request(uid, "/conversations")
    assert status == 200, body
    for item in body["items"]:
        if item["peer"]["id"] == f"u{peer}":
            return item
    return None


def unread(uid: int, peer: int) -> int:
    """取我对某人的未读数。

    Args:
        uid: 请求者账号 id。
        peer: 对端账号 id。

    Returns:
        未读条数。
    """
    item = conversation_of(uid, peer)
    assert item is not None, f"会话列表里没有 u{peer}"
    return item["unread"]


def search(uid: int, keyword: str):
    """调用搜索接口,返回命中的文本列表(新 → 旧)。

    Args:
        uid: 请求者账号 id。
        keyword: 关键词。

    Returns:
        `text` 列表。
    """
    query = urllib.parse.urlencode({"q": keyword})
    status, body = request(uid, "/search?" + query)
    assert status == 200, body
    return [item.get("text") for item in body["items"]]


def push(sender: int, receiver: int, texts) -> None:
    """通过内部 HMAC 接口代发若干条文本(只为造数据,不依赖 WS)。

    Args:
        sender: 发送方账号 id。
        receiver: 接收方账号 id。
        texts: 文本列表。
    """
    for text in texts:
        result = call("/internal/send", {"from": sender, "to": receiver, "kind": "text",
                                         "text": text})
        assert result.get("ok") is True, result


def prepare(a: int, b: int) -> None:
    """建号 + 配对(发送前必须有配对关系)。

    Args:
        a: 一方账号 id。
        b: 另一方账号 id。
    """
    ensure(a)
    ensure(b)
    pair(a, b)


def msg_id_of(uid: int, peer: int, text: str) -> str:
    """按正文找我这边历史里的那条消息,返回它的 `msg_id`(等它出现)。

    Args:
        uid: 请求者账号 id。
        peer: 对端账号 id。
        text: 消息正文。

    Returns:
        `msg_id` 字符串。

    备注信息:
        所有调用点都在 ``push()`` 之后,而 push 只是把消息写进库。读历史是另一条连接,
        所以这里轮询到「能读到这条」为止(#785),超时会把最后一次读到的历史条目一起抛出来。
    """
    items = wait_until(
        lambda: history(uid, peer),
        lambda got: any(item.get("text") == text for item in got),
        what=f"「{text}」出现在 u{uid} 的历史里",
    )
    for item in items:
        if item.get("text") == text:
            return item["msg_id"]
    raise AssertionError(f"历史里没有「{text}」: {items}")  # pragma: no cover


async def mark_read(uid: int, peer: int, seq: int) -> None:
    """用 WS `read` 帧把某会话标到已读(删除接口没有「标已读」的 HTTP 入口)。

    Args:
        uid: 读消息的人。
        peer: 会话对端。
        seq: 读到哪。
    """
    async with websockets.connect(WS) as ws:
        await ws.send(json.dumps({"v": 1, "type": "auth", "data": {"token": token(uid)}}))
        while True:
            message = json.loads(await asyncio.wait_for(ws.recv(), 3))
            if message["type"] == "auth_ok":
                break
        await ws.send(
            json.dumps({"v": 1, "type": "read", "id": "r-1",
                        "data": {"peer": f"u{peer}", "seq": seq}})
        )
        while True:
            message = json.loads(await asyncio.wait_for(ws.recv(), 3))
            if message["type"] == "ack" and message.get("id") == "r-1":
                return


def scenario_single_sided(base: int) -> None:
    """① 删后我的历史不含、对端历史仍含(单方语义)。

    Args:
        base: 本场景的账号 id 起点。
    """
    a, b = base, base + 1
    prepare(a, b)
    push(a, b, ["一", "二", "三"])
    wait_until(
        lambda: [item["text"] for item in history(b, a)],
        lambda texts: texts == ["一", "二", "三"],
        what="三条消息进 b 的历史",
    )

    status, body = delete(b, [msg_id_of(b, a, "二")])
    assert status == 200 and body == {"deleted": 1}, (status, body)

    wait_until(
        lambda: [item["text"] for item in history(b, a)],
        lambda texts: texts == ["一", "三"],
        what="删掉「二」之后 b 的历史只剩 一 / 三",
    )
    # 对端历史一个字都不能少:这是「只删我这边」
    assert [item["text"] for item in history(a, b)] == ["一", "二", "三"]


def scenario_unread(base: int) -> None:
    """② 删未读 → 未读减少;删已读 → 未读不变。

    Args:
        base: 本场景的账号 id 起点。
    """
    a, b = base, base + 1
    prepare(a, b)
    # 未读数是「刚写进来的三条」算出来的:读回一律经过轮询(#785)。
    push(a, b, ["一", "二", "三"])
    wait_until(lambda: unread(b, a), lambda got: got == 3, what="三条未读进 b 的会话")

    # 标到 seq=2(未读清零、read_seq=2),再让对端发两条 → 未读 2 条(seq 4、5)
    asyncio.run(mark_read(b, a, 2))
    wait_until(lambda: unread(b, a), lambda got: got == 0, what="标记已读后 b 的未读清零")
    push(a, b, ["四", "五"])
    wait_until(lambda: unread(b, a), lambda got: got == 2, what="再来两条后 b 的未读=2")

    # 删**已读**的那条(seq=2):它本来就没算进未读里,减它就是把计数搞坏
    status, body = delete(b, [msg_id_of(b, a, "二")])
    assert status == 200 and body == {"deleted": 1}, (status, body)
    assert unread(b, a) == 2, unread(b, a)

    # 删**未读**的那条(seq=4)→ 未读 2 → 1
    status, body = delete(b, [msg_id_of(b, a, "四")])
    assert status == 200 and body == {"deleted": 1}, (status, body)
    wait_until(lambda: unread(b, a), lambda got: got == 1, what="删掉一条未读后未读=1")

    # 历史口径与未读口径必须一致:剩下的可见消息 = 一 / 三 / 五
    wait_until(
        lambda: [item["text"] for item in history(b, a)],
        lambda texts: texts == ["一", "三", "五"],
        what="删完之后 b 的历史剩 一 / 三 / 五",
    )


def scenario_last_message_and_search(base: int) -> None:
    """③④ 我的 last_message 落到上一条可见(对端不变),搜索不再命中(对端仍能搜到)。

    Args:
        base: 本场景的账号 id 起点。
    """
    a, b = base, base + 1
    prepare(a, b)
    push(a, b, ["火锅一", "火锅二", "火锅三"])

    before = wait_until(
        lambda: conversation_of(b, a),
        lambda item: item is not None and item["last_message"]["text"] == "火锅三",
        what="三条火锅消息进 b 的会话(last_message=火锅三)",
    )
    assert before["last_seq"] == 3, before

    status, body = delete(b, [msg_id_of(b, a, "火锅三")])
    assert status == 200 and body == {"deleted": 1}, (status, body)

    after = wait_until(
        lambda: conversation_of(b, a),
        lambda item: item is not None and item["last_message"]["text"] == "火锅二",
        what="删掉末条后 last_message 落到 火锅二",
    )
    # `last_seq` 是会话全局的语义,删自己的副本不该动它
    assert after["last_seq"] == 3, after
    # 对端看到的摘要仍是原来那条
    peer_view = conversation_of(a, b)
    assert peer_view is not None, "对端 a 的会话列表里没有这个会话"
    assert peer_view["last_message"]["text"] == "火锅三", peer_view
    assert peer_view["last_seq"] == 3, peer_view

    # 搜索口径同历史:删了就不能再被搜到,对端仍能搜到。
    # 这两条是本文件唯一走 *搜索* 的读回:搜索桶只有 10 次/分钟、突发 5,这里的轮询
    # 每个账号只用 1 次正常调用(顶到 429 说明真出问题了,断言会带 429 报出来)。
    assert wait_until(
        lambda: search(b, "火锅"),
        lambda texts: texts == ["火锅二", "火锅一"],
        what="被删的那条不再命中 b 的搜索",
    ) == ["火锅二", "火锅一"]
    assert wait_until(
        lambda: search(a, "火锅"),
        lambda texts: texts == ["火锅三", "火锅二", "火锅一"],
        what="对端 a 仍能搜到三条",
    ) == ["火锅三", "火锅二", "火锅一"]


def scenario_validation(base: int) -> None:
    """⑤ 参数校验:空数组 / 51 条 / 元素非法 / ids 不是数组 → `400` + `42201`。

    Args:
        base: 本场景的账号 id 起点。
    """
    a, b = base, base + 1
    # 元素级校验单独用一个账号发:该接口按账号限流(突发 10),一个账号连打十几次
    # 会把「参数校验」测成 `429`。
    other = base + 4
    prepare(a, b)
    ensure(other)
    push(a, b, ["甲"])

    status, body = delete(b, [])
    assert status == 400 and body["code"] == 42201, (status, body)
    status, body = delete(b, [str(90_000_000 + i) for i in range(51)])
    assert status == 400 and body["code"] == 42201, (status, body)
    status, body = request(b, "/messages/delete", {"ids": "不是数组"}, "POST")
    assert status == 400 and body["code"] == 42201, (status, body)
    status, body = request(b, "/messages/delete", {"nope": []}, "POST")
    assert status == 400 and body["code"] == 42201, (status, body)
    # 元素级:非数字 / 0 / 负数 / 小数 / 布尔 / 空串
    for bad in (["abc"], [0], [-1], [1.5], [True], [""]):
        status, body = delete(other, bad)
        assert status == 400 and body["code"] == 42201, (bad, status, body)
    # 这些请求一条都不该落隐藏行:历史仍是那一条
    wait_until(
        lambda: [item["text"] for item in history(b, a)],
        lambda texts: texts == ["甲"],
        what="参数被拒的请求没在 b 的历史里留下隐藏行",
    )


def scenario_idempotency_and_foreign(base: int) -> None:
    """⑥⑦ 幂等(第二次 `deleted=0`)与别人的 msg_id 静默忽略。

    Args:
        base: 本场景的账号 id 起点。
    """
    a, b = base, base + 1
    other_a, other_b = base + 2, base + 3
    prepare(a, b)
    prepare(other_a, other_b)
    push(a, b, ["甲", "乙"])
    push(other_a, other_b, ["丙"])

    # ⑥ 同一批删两次:第一次 = 条数,第二次 = 0,历史条数不变
    batch = wait_until(
        lambda: [item["msg_id"] for item in history(b, a)],
        lambda ids: len(ids) == 2,
        what="两条消息进 b 的历史(取 msg_id 批量删除)",
    )
    status, body = delete(b, batch)
    assert status == 200 and body == {"deleted": 2}, (status, body)
    status, body = delete(b, batch)
    assert status == 200 and body == {"deleted": 0}, (status, body)
    wait_until(
        lambda: history(b, a),
        lambda items: items == [],
        what="批量删掉两条之后 b 的历史为空",
    )
    assert [item["text"] for item in history(a, b)] == ["甲", "乙"]

    # ⑦ 别人的 msg_id 混在批量里 → 不报错、不计入、那条消息对谁都还在
    push(a, b, ["丁"])
    foreign = msg_id_of(other_b, other_a, "丙")
    status, body = delete(b, [msg_id_of(b, a, "丁"), foreign])
    assert status == 200 and body == {"deleted": 1}, (status, body)
    wait_until(
        lambda: history(b, a),
        lambda items: items == [],
        what="只删掉自己的「丁」,别人的 id 被静默忽略",
    )
    assert [item["text"] for item in history(other_b, other_a)] == ["丙"]
    assert [item["text"] for item in history(other_a, other_b)] == ["丙"]


def scenario_auth_and_method(base: int) -> None:
    """⑧ 无 token → 401 + 40101;GET → 405 + 40501。

    Args:
        base: 本场景的账号 id 起点。
    """
    uid = base
    ensure(uid)
    status, body = request(None, "/messages/delete", {"ids": ["1"]}, "POST")
    assert status == 401 and body["code"] == 40101, (status, body)
    status, body = request(uid, "/messages/delete")
    assert status == 405 and body["code"] == 40501, (status, body)


def main() -> None:
    """跑完全部场景(每个场景一对独立账号,避免撞自己的限流桶)。"""
    base = 600000 + (int(time.time() * 1000) + os.getpid()) % 200000
    scenario_auth_and_method(base)
    scenario_single_sided(base + 10)
    scenario_unread(base + 20)
    scenario_last_message_and_search(base + 30)
    scenario_validation(base + 40)
    scenario_idempotency_and_foreign(base + 50)
    print("test_delete ok: 单方历史 / 未读增减 / last_message / 搜索 / 42201 / 幂等 / 忽略他人 id / 401 / 405")


main()
