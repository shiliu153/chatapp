"""`GET /im/api/conversations` 与 `GET /im/api/messages` 的读写回环集成测试。

覆盖:会话列表未读数、历史顺序与 seq、已读回执落库后的 `peer_read_seq`、撤回后不可见、
删会话后列表清空。

**每一条断言都在「写完立刻换一条路读回来」的位置上**,所以全部经过
`_support.wait_until`:WS 的 ack 只说明服务端处理完了,读回走的是另一条连接 / 另一个
接口;轮询给这段可见性留窗口,超时则把最后一次观察值一起抛出来(#785)。
桶:会话列表与历史共用 `read_table_`(2 次/秒、突发 40),默认 0.25s×5s ≤ 20 次观察,
撞不到 429。
"""

import asyncio
import json
import os
import time

import websockets

from _support import ensure, http_get, pair, token, wait_until

WS = os.environ.get("IM_TEST_WS", "ws://127.0.0.1:19100/im/ws")


async def auth(uid: int):
    """连 WS 并完成握手。

    Args:
        uid: 账号 id。

    Returns:
        已鉴权的 ws 连接。
    """
    ws = await websockets.connect(WS)
    await ws.send(json.dumps({"v": 1, "type": "auth", "data": {"token": token(uid)}}))
    while True:
        message = json.loads(await asyncio.wait_for(ws.recv(), 3))
        if message["type"] == "auth_ok":
            return ws


async def recv(ws, type_):
    """丢弃无关帧,直到拿到指定类型。

    Args:
        ws: 已鉴权的连接。
        type_: 期望的帧类型。

    Returns:
        命中的帧(dict)。
    """
    while True:
        message = json.loads(await asyncio.wait_for(ws.recv(), 3))
        if message["type"] == type_:
            return message


async def main():
    """跑完整条断言链。"""
    base = 200000 + (int(time.time() * 1000) + os.getpid()) % 100000
    sender_uid, receiver_uid = base, base + 1
    ensure(sender_uid)
    ensure(receiver_uid)
    pair(sender_uid, receiver_uid)
    sender = await auth(sender_uid)
    for index, text in enumerate(["一", "二"]):
        await sender.send(
            json.dumps(
                {
                    "v": 1,
                    "type": "send",
                    "id": f"c-{index}",
                    "data": {"to": f"u{receiver_uid}", "kind": "text", "text": text},
                }
            )
        )
        await recv(sender, "ack")

    # 会话列表的未读数依赖刚落库的两条消息:轮询到 unread=2 再断言(原来这里是直接读,
    # 负载高时「消息已 committed、会话状态还没读得到」会把它误判成「未读数算错了」)。
    conversations = wait_until(
        lambda: http_get("/conversations", receiver_uid)["items"],
        lambda items: bool(items) and items[0]["unread"] == 2,
        what="两条消息进 receiver 的会话列表(unread=2)",
    )
    assert conversations[0]["peer"]["id"] == f"u{sender_uid}"

    history = wait_until(
        lambda: http_get(f"/messages?peer=u{sender_uid}&limit=50", receiver_uid)["items"],
        lambda items: len(items) == 2,
        what="两条消息进 receiver 的历史",
    )
    assert [item["text"] for item in history] == ["一", "二"]
    assert history[0]["seq"] == 1

    receiver = await auth(receiver_uid)
    await receiver.send(
        json.dumps({"v": 1, "type": "read", "id": "r-1", "data": {"peer": f"u{sender_uid}", "seq": 2}})
    )
    await recv(receiver, "ack")
    wait_until(
        lambda: http_get("/conversations", receiver_uid)["items"],
        lambda items: bool(items) and items[0]["unread"] == 0,
        what="读完最新之后 receiver 自己视角的 unread=0",
    )

    # 已读回执(2026-11-04):B 读完后,A 既收到实时下行 `read` 帧,
    # 也能从会话列表的 peer_read_seq 补拉(离线/重连走这条)。
    receipt = await recv(sender, "read")
    assert receipt["data"] == {"peer": f"u{receiver_uid}", "seq": 2}
    sender_view = wait_until(
        lambda: http_get("/conversations", sender_uid)["items"],
        lambda items: bool(items) and items[0]["peer_read_seq"] == 2,
        what="sender 视角的 peer_read_seq=2(已读回执落库)",
    )
    assert sender_view[0]["last_seq"] == 2

    msg_id = history[0]["msg_id"]
    await sender.send(
        json.dumps({"v": 1, "type": "revoke", "id": "v-1", "data": {"msg_id": msg_id}})
    )
    revoked = await recv(receiver, "revoked")
    assert revoked["data"]["msg_id"] == msg_id
    after = wait_until(
        lambda: http_get(f"/messages?peer=u{sender_uid}&limit=50", receiver_uid)["items"],
        lambda items: bool(items) and items[0]["revoked"] is True,
        what="撤回后历史首条标记为 revoked",
    )
    assert "text" not in after[0]

    await receiver.send(
        json.dumps({"v": 1, "type": "conversation_delete", "id": "d-1", "data": {"peer": f"u{sender_uid}"}})
    )
    await recv(receiver, "ack")
    wait_until(
        lambda: http_get("/conversations", receiver_uid)["items"],
        lambda items: items == [],
        what="删会话后 receiver 的会话列表清空",
    )

    await sender.close()
    await receiver.close()


asyncio.run(main())
