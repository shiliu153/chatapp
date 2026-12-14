"""贴纸消息(kind=2 custom)集成测试 —— 批次 J 的 J-1 闸门落地版。

覆盖四件事:
    1. 上行 ``kind=custom`` 且 ``type=sticker`` 能被接受(落库为 kind=2);
    2. 下行实时帧与 ``GET /im/api/messages`` 的历史都能带回 ``custom``;
    3. 客户端伪造系统灰条(``type=match_notice``)被 42201 拒绝;
    4. 贴纸 id 形状不合法被 42201 拒绝。

为什么要有这条测试:``custom`` 原本是服务端专用消息类型(灰条/系统通知只走
``/internal/send``),批次 J 为了贴纸把上行放开了。放开的边界必须被测试钉住,
否则以后有人把白名单改成「照单全收」时没人会发现。

两处历史读回走 `_support.wait_until`(#785):ack 只说明落库了,换一条连接读历史有
可见性窗口。
"""

import asyncio
import json
import os
import time

import websockets

# JWT 签发与写入可见性轮询都走 `_support` 那一份(#785),本文件不再自带副本。
from _support import ensure, http_get, pair, token, wait_until

WS = os.environ.get("IM_TEST_WS", "ws://127.0.0.1:19100/im/ws")


def history(uid: int, peer: int):
    """取我和某人的历史消息(旧 → 新)。

    Args:
        uid: 请求者账号 id。
        peer: 对端账号 id。

    Returns:
        `items` 列表。
    """
    return http_get(f"/messages?peer=u{peer}&limit=50", uid)["items"]


async def auth(uid: int):
    ws = await websockets.connect(WS)
    await ws.send(json.dumps({"v": 1, "type": "auth", "data": {"token": token(uid)}}))
    while True:
        message = json.loads(await asyncio.wait_for(ws.recv(), 3))
        if message["type"] == "auth_ok":
            return ws


async def recv(ws, type_):
    while True:
        message = json.loads(await asyncio.wait_for(ws.recv(), 3))
        if message["type"] == type_:
            return message


def send_frame(client_msg_id: str, to_uid: int, custom: dict) -> dict:
    """拼一帧上行 send(kind=custom)。"""
    return {
        "v": 1,
        "type": "send",
        "id": client_msg_id,
        "data": {
            "client_msg_id": client_msg_id,
            "to": f"u{to_uid}",
            "kind": "custom",
            "custom": custom,
        },
    }


async def main():
    base = 500000 + (int(time.time() * 1000) + os.getpid()) % 100000
    sender_uid, receiver_uid = base, base + 1
    ensure(sender_uid, "A")
    ensure(receiver_uid, "B")
    pair(sender_uid, receiver_uid)

    sender = await auth(sender_uid)
    receiver = await auth(receiver_uid)

    # 1) 合法贴纸:发送成功,对端收到实时下行帧
    await sender.send(json.dumps(send_frame("st-1", receiver_uid,
                                            {"type": "sticker", "id": "sticker_01"})))
    ack = await recv(sender, "ack")
    assert ack["data"]["seq"] == 1, ack
    pushed = await recv(receiver, "message")
    assert pushed["data"]["kind"] == "custom", pushed
    assert pushed["data"]["custom"] == {"type": "sticker", "id": "sticker_01"}, pushed

    # 2) 历史接口同样带回 custom(离线补拉路径)
    # 读回断言:ack 只说明落库了,换一条连接读历史仍要经过轮询(#785)。
    items = wait_until(
        lambda: history(receiver_uid, sender_uid),
        lambda got: len(got) == 1,
        what="贴纸消息进 receiver 的历史(离线补拉路径)",
    )
    assert items[0]["kind"] == "custom", items
    assert items[0]["custom"] == {"type": "sticker", "id": "sticker_01"}, items

    # 3) 伪造系统灰条:必须被拒(否则任何账号都能冒充系统通知)
    await sender.send(json.dumps(send_frame(
        "st-2", receiver_uid, {"type": "match_notice", "desc": "你们已互相喜欢"})))
    forged = await recv(sender, "error")
    assert forged["data"]["code"] == 42201, forged

    # 4) 贴纸 id 形状不合法:必须被拒
    await sender.send(json.dumps(send_frame(
        "st-3", receiver_uid, {"type": "sticker", "id": "sticker_1"})))
    bad_id = await recv(sender, "error")
    assert bad_id["data"]["code"] == 42201, bad_id

    # 5) 白名单外的多余字段不落库:只保留 type/id
    await sender.send(json.dumps(send_frame(
        "st-4", receiver_uid,
        {"type": "sticker", "id": "sticker_12", "desc": "夹带", "data": {"x": 1}})))
    await recv(sender, "ack")
    await recv(receiver, "message")
    items = wait_until(
        lambda: history(receiver_uid, sender_uid),
        lambda got: len(got) == 2,
        what="第二条贴纸(带夹带字段)进历史",
    )
    latest = items[-1]
    assert latest["custom"] == {"type": "sticker", "id": "sticker_12"}, latest

    await sender.close()
    await receiver.close()


asyncio.run(main())
