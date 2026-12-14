"""内部接口 `POST /internal/typing` 与 `POST /internal/read` 的集成测试(T12)。

为什么需要这两个接口:bot 的回复是**服务端发起**的(Django 经 `/internal/send` 发),
没有 WS 上行帧,所以「正在输入」与「已读」这两件事原本做不到 —— 用户会一直看到
自己发的消息没有已读、bot 回复前毫无动静。

覆盖 #584 的六条验收:

1. `typing` 正常 → `200 {"ok": true}`,**对端**收到与真人打字**同一份** `typing` 帧
   (`data.peer` = 发起方),发起方自己收不到任何回执;
2. `typing` 对端离线 → 仍然 `200`(`send_to` 返回 false 是可丢信号,不是错误);
3. `typing` 参数非法 / 缺字段 → `422` + `42201`;HMAC 错 → `401` + `40101`;
4. `read` 正常 → `200` 且 `read_seq` 等于请求 seq;对端在线时收到下行 `read` 帧,
   并用 `GET /im/api/conversations` 的 `peer_read_seq` / `unread` 交叉验证**确实落了库**;
5. **`GREATEST` 语义**(本单最容易写错的地方):seq 比库里小时,`read_seq` 必须回
   **库里的真实值**、推给对端的帧也必须是库里的值 —— 回显请求 seq 会把对端的
   「已读」推回去,是假已读;
6. 会话不存在 → `read_seq` 为 `null` 且**不广播**;参数非法 → `422` + `42201`;
   HMAC 错 → `401` + `40101`。

`typing` / `read` 都**不新增鉴权**:沿用 `/internal/*` 的「先判来源网段、再验 HMAC」。

第 4 条的交叉验证(会话列表里的 `peer_read_seq` / `unread`)走 `_support.wait_until`(#785):
内部接口刚写完库,换一条连接读会话列表有可见性窗口;轮询有上限、超时把最后一次观察值
一起抛出来,而且不会因为「列表里还没有这一项」就抛 `StopIteration`(见 `conversation_with`)。
"""

import asyncio
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request

import websockets

from _support import call as signed_call
from _support import ensure, http_get, pair, token, wait_until

SECRET = os.environ["IM_INTERNAL_SECRET"]
BASE = os.environ.get("IM_INTERNAL_BASE", "http://127.0.0.1:19101")
WS = os.environ.get("IM_TEST_WS", "ws://127.0.0.1:19100/im/ws")


def internal(path: str, payload=None, secret: str = SECRET):
    """调一次内部接口并返回 `(状态码, JSON)`,4xx 不抛异常。

    `_support.call` 遇到 4xx 会抛 `HTTPError`,而这里要断言 401 / 422,
    所以用同一套签名逻辑自己发请求。

    Args:
        path: 以 ``/internal/`` 开头的路径。
        payload: JSON 请求体;``None`` 表示空 body。
        secret: 签名密钥;传错值用来验证 401。

    Returns:
        `(状态码, 解析后的 JSON)`。
    """
    body = "" if payload is None else json.dumps(
        payload, ensure_ascii=False, separators=(",", ":")
    )
    timestamp = str(int(time.time()))
    signature = hmac.new(
        secret.encode(),
        f"{timestamp}\nPOST\n{path}\n{body}".encode(),
        hashlib.sha256,
    ).hexdigest()
    request = urllib.request.Request(
        BASE + path,
        data=body.encode(),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-IM-Timestamp": timestamp,
            "X-IM-Signature": signature,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        raw = error.read()
        return error.code, json.loads(raw) if raw else {}


def conversations(uid: int):
    """取某账号的会话列表(已读态 / 未读的交叉验证入口)。

    Args:
        uid: 账号 id。

    Returns:
        `items` 列表。
    """
    return http_get("/conversations", uid)["items"]


def conversation_with(uid: int, peer: int):
    """从会话列表里挑出与某人对谈的那一项。

    Args:
        uid: 请求者账号 id。
        peer: 对端账号 id。

    Returns:
        列表项(`unread` / `peer_read_seq` / `last_seq` …);没有这一项时返回 `None`。

    备注信息:
        写成返回 `None` 而不是直接 `next(...)`,是为了让调用方能放进
        `wait_until` 里轮询 —— 列表还没读到这一项时不该抛 `StopIteration`。
    """
    for item in conversations(uid):
        if item["peer"]["id"] == f"u{peer}":
            return item
    return None


async def connect(uid: int):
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
        if message["type"] == "error":
            raise AssertionError(f"鉴权失败: {message}")


async def recv_until(ws, type_, timeout=3):
    """丢弃无关帧,直到拿到指定类型(遇到 `error` 帧直接判失败)。

    Args:
        ws: 已鉴权的连接。
        type_: 期望的帧类型。
        timeout: 单帧等待上限(秒)。

    Returns:
        命中的帧(dict)。
    """
    while True:
        message = json.loads(await asyncio.wait_for(ws.recv(), timeout))
        if message["type"] == "error":
            raise AssertionError(f"不该收到错误帧: {message}")
        if message["type"] == type_:
            return message


async def expect_silence(ws, seconds=1.0):
    """断言这段时间内**没有任何**帧下发(错误帧也不行)。

    Args:
        ws: 已鉴权的连接。
        seconds: 观察窗口(秒)。
    """
    try:
        frame = json.loads(await asyncio.wait_for(ws.recv(), seconds))
    except asyncio.TimeoutError:
        return
    raise AssertionError(f"不该收到任何帧,却收到: {frame}")


async def case_typing_reaches_peer(base: int) -> None:
    """① `typing`:对端收到与 WS 上行同一份帧,发起方自己收不到任何回执。"""
    me, peer_uid = base, base + 1
    ensure(me)
    ensure(peer_uid)
    pair(me, peer_uid)
    peer_ws = await connect(peer_uid)
    try:
        status, body = internal("/internal/typing", {"from": me, "to": peer_uid})
        assert (status, body) == (200, {"ok": True}), (status, body)
        frame = await recv_until(peer_ws, "typing")
        # 收帧者是「对端」看到的人:正在打字的是 me —— 与 WS 分支逐字段一致
        assert frame == {"v": 1, "type": "typing", "data": {"peer": f"u{me}"}}, frame
    finally:
        await peer_ws.close()


async def case_typing_offline_ok(base: int) -> None:
    """② `typing`:对端离线仍然 200(可丢信号,不是错误)。"""
    me, peer_uid = base + 2, base + 3
    ensure(me)
    ensure(peer_uid)
    pair(me, peer_uid)
    status, body = internal("/internal/typing", {"from": me, "to": peer_uid})
    assert (status, body) == (200, {"ok": True}), (status, body)


async def case_typing_invalid(base: int) -> None:
    """③ `typing`:缺字段 / 自己发给自己 → 422 + 42201;HMAC 错 → 401 + 40101。"""
    me = base + 4
    ensure(me)
    status, body = internal("/internal/typing", {"from": me})
    assert (status, body.get("code")) == (422, 42201), (status, body)
    status, body = internal("/internal/typing", {"from": me, "to": me})
    assert (status, body.get("code")) == (422, 42201), (status, body)
    status, body = internal("/internal/typing", {"from": 0, "to": me})
    assert (status, body.get("code")) == (422, 42201), (status, body)
    status, body = internal("/internal/typing", {"from": me, "to": base + 40}, "wrong-secret")
    assert (status, body.get("code")) == (401, 40101), (status, body)


async def case_read_and_greatest(base: int) -> None:
    """④⑤ `read`:回读实库 + `GREATEST` 语义(seq 变小不回退),对端收到真实值。"""
    bot, user = base + 5, base + 6
    ensure(bot)
    ensure(user)
    pair(bot, user)
    # user 先发两条,会话 last_seq = 2;bot 那行 unread = 2、read_seq = 0
    for text in ("第一条", "第二条"):
        signed_call("/internal/send", {"from": user, "to": bot, "kind": "text", "text": text})
    # 两条消息刚经 /internal/send 落库:换一条连接读会话列表要经过轮询(#785)。
    item = wait_until(
        lambda: conversation_with(bot, user),
        lambda got: got is not None and got["unread"] == 2 and got["last_seq"] == 2,
        what="两条内部代发的消息进 bot 的会话列表(unread=2, last_seq=2)",
    )
    assert item["unread"] == 2 and item["last_seq"] == 2, item

    user_ws = await connect(user)
    try:
        # ④ 正常:read_seq 等于请求 seq,对端收到同一 seq 的下行 read 帧
        status, body = internal("/internal/read", {"uid": bot, "peer": user, "seq": 1})
        assert (status, body) == (200, {"ok": True, "read_seq": 1}), (status, body)
        frame = await recv_until(user_ws, "read")
        assert frame == {"v": 1, "type": "read", "data": {"peer": f"u{bot}", "seq": 1}}, frame

        status, body = internal("/internal/read", {"uid": bot, "peer": user, "seq": 2})
        assert (status, body) == (200, {"ok": True, "read_seq": 2}), (status, body)
        frame = await recv_until(user_ws, "read")
        assert frame["data"] == {"peer": f"u{bot}", "seq": 2}, frame

        # ⑤ GREATEST:库里已经是 2,再传 1 必须回**库里的真实值**,不能回显 1。
        # 回显会让对端把已经亮起的「已读」收回去(假已读),这是本单最容易写错的地方。
        status, body = internal("/internal/read", {"uid": bot, "peer": user, "seq": 1})
        assert (status, body) == (200, {"ok": True, "read_seq": 2}), (status, body)
        frame = await recv_until(user_ws, "read")
        assert frame["data"] == {"peer": f"u{bot}", "seq": 2}, frame
    finally:
        await user_ws.close()

    # 落库交叉验证:对端视角的 peer_read_seq = bot 的 read_seq;bot 自己的未读已清零
    user_item = wait_until(
        lambda: conversation_with(user, bot),
        lambda got: got is not None and got["peer_read_seq"] == 2,
        what="对端视角的 peer_read_seq=2(内部 read 落库)",
    )
    assert user_item["peer_read_seq"] == 2, user_item
    bot_item = wait_until(
        lambda: conversation_with(bot, user),
        lambda got: got is not None and got["unread"] == 0,
        what="bot 自己的未读清零",
    )
    assert bot_item["unread"] == 0, bot_item


async def case_read_without_conversation(base: int) -> None:
    """⑥ `read`:会话不存在 → `read_seq` 为 null,且**不广播**。"""
    bot, user = base + 7, base + 8
    ensure(bot)
    ensure(user)
    # 配对但一条消息都没发过 = 没有 im_conversation 行
    pair(bot, user)
    user_ws = await connect(user)
    try:
        status, body = internal("/internal/read", {"uid": bot, "peer": user, "seq": 5})
        assert (status, body) == (200, {"ok": True, "read_seq": None}), (status, body)
        await expect_silence(user_ws, 1.0)
    finally:
        await user_ws.close()


async def case_read_invalid(base: int) -> None:
    """⑥ `read`:缺字段 / uid == peer / uid 为 0 → 422 + 42201;HMAC 错 → 401 + 40101。"""
    bot, user = base + 9, base + 10
    ensure(bot)
    ensure(user)
    pair(bot, user)
    status, body = internal("/internal/read", {"uid": bot, "seq": 1})
    assert (status, body.get("code")) == (422, 42201), (status, body)
    status, body = internal("/internal/read", {"uid": bot, "peer": bot, "seq": 1})
    assert (status, body.get("code")) == (422, 42201), (status, body)
    status, body = internal("/internal/read", {"uid": 0, "peer": user, "seq": 1})
    assert (status, body.get("code")) == (422, 42201), (status, body)
    status, body = internal(
        "/internal/read", {"uid": bot, "peer": user, "seq": 1}, "wrong-secret"
    )
    assert (status, body.get("code")) == (401, 40101), (status, body)


async def main() -> None:
    """依次跑六条用例(账号 id 按时间 + pid 取号,与其它用例不撞号)。"""
    base = 700000 + (int(time.time() * 1000) + os.getpid()) % 90000
    await case_typing_reaches_peer(base)
    await case_typing_offline_ok(base)
    await case_typing_invalid(base)
    await case_read_and_greatest(base)
    await case_read_without_conversation(base)
    await case_read_invalid(base)
    print(
        "test_internal_read_typing ok: typing 只发对端 / 离线仍 200 / 42201 / 401 / "
        "read 回读实库 GREATEST / 无会话不广播 / 参数校验"
    )


asyncio.run(main())
