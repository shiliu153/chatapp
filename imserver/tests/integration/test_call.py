"""语音通话信令集成测试(2026-12-31 语音通话):真实 WS 帧 + 真库。

覆盖:
    1. 正常流程:邀请 → 来电(资料由服务端查库填充) → 接听 → answered → 绑定连接间
       call_signal(含 >8192 的合法 SDP 与 >16384 的超限静默丢弃);
    2. 被叫拒绝 / 主叫取消 / 挂断 / 响铃超时;
    3. 未配对 / 拉黑 / 自己 / 不存在账号 / 离线 / 不支持能力;
    4. 非法 call_id、缺少 id、非参与方与另一设备的操作、重复接听;
    5. 多端:被叫 App+Web 都响铃,一端接听后另一端 answered_elsewhere;
    6. 断线:绑定连接断开 / 响铃时被叫最后一个支持通话连接断开 / 非绑定连接断开无影响 /
       同端新连接顶号不误伤已绑定的通话;
    7. 限流:每账号邀请 5 次/分钟 与每连接控制帧 5/s 突发 10。
"""

import asyncio
import json
import os
import time

import jwt
import websockets

from _support import call, ensure, pair

SECRET = os.environ["IM_JWT_SECRET"]
WS = os.environ.get("IM_TEST_WS", "ws://127.0.0.1:19100/im/ws")
RING_TIMEOUT_MS = int(os.environ.get("IM_CALL_RING_TIMEOUT_MS", "30000"))

_id_seq = 0
_call_seq = 0


def new_call_id() -> str:
    """生成 32 位小写十六进制通话 id(同一进程内唯一)。"""
    global _call_seq
    _call_seq += 1
    millis = int(time.time() * 1000) & 0xFFFFFFFFFFFFFFFF
    return f"{millis:016x}{os.getpid() & 0xFFFFFFFF:08x}{_call_seq:08x}"


def new_req_id(prefix: str) -> str:
    """生成控制请求 id。"""
    global _id_seq
    _id_seq += 1
    return f"{prefix}-{_id_seq}"


def make_token(uid: int, client_type: str = "app") -> str:
    """签一个测试用 IM JWT(与 Django 侧 mint_im_token 同口径)。"""
    now = int(time.time())
    return jwt.encode(
        {"sub": f"u{uid}", "uid": uid, "iat": now, "exp": now + 3600,
         "jti": "test", "ct": client_type},
        SECRET,
        algorithm="HS256",
    )


async def connect(uid: int, client_type: str = "app", capabilities=("call_audio",)):
    """连 WS 并鉴权;capabilities=None 表示不声明能力(老版本客户端)。"""
    ws = await websockets.connect(WS, max_size=262144)
    data = {"token": make_token(uid, client_type)}
    if capabilities is not None:
        data["capabilities"] = list(capabilities)
    await ws.send(json.dumps({"v": 1, "type": "auth", "data": data}))
    while True:
        raw = await asyncio.wait_for(ws.recv(), 3)
        msg = json.loads(raw)
        if msg.get("type") == "auth_ok":
            return ws
        if msg.get("type") == "error":
            raise AssertionError(f"鉴权失败: {msg}")


async def recv_frame(ws, timeout: float = 3.0) -> dict:
    """读到下一帧。"""
    return json.loads(await asyncio.wait_for(ws.recv(), timeout))


async def recv_pred(ws, predicate, timeout: float = 3.0, what: str = "帧") -> dict:
    """读帧直到 predicate 命中(不匹配的帧被丢弃)。"""
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError(f"等待{what}超时")
        msg = await recv_frame(ws, remaining)
        if predicate(msg):
            return msg


async def recv_type(ws, wanted: str, timeout: float = 3.0) -> dict:
    """读帧直到 type 命中。"""
    return await recv_pred(ws, lambda m: m.get("type") == wanted, timeout, wanted)


async def recv_all(ws, predicates, timeout: float = 3.0) -> list:
    """读帧直到每个 predicate 各命中一次;返回按 predicates 顺序的命中帧列表。"""
    matched = [None] * len(predicates)
    deadline = time.monotonic() + timeout
    while any(item is None for item in matched):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError(f"等待多帧超时: {matched!r}")
        msg = await recv_frame(ws, remaining)
        for index, predicate in enumerate(predicates):
            if matched[index] is None and predicate(msg):
                matched[index] = msg
                break
    return matched


async def recv_control(ws, req_id: str, timeout: float = 3.0) -> dict:
    """等带同一 id 的 ack 或 error。"""
    return await recv_pred(
        ws,
        lambda m: m.get("id") == req_id and m.get("type") in ("ack", "error"),
        timeout,
        f"id={req_id} 的控制回执",
    )


async def expect_ack(ws, req_id: str, timeout: float = 3.0) -> dict:
    """断言指定 id 的请求得到 ack(ok=true)。"""
    msg = await recv_control(ws, req_id, timeout)
    assert msg["type"] == "ack" and msg["data"].get("ok") is True, msg
    return msg


async def expect_error(ws, req_id: str, code: int, message: str = "", timeout: float = 3.0) -> dict:
    """断言指定 id 的请求得到 error,并校验 code 与可选文案。"""
    msg = await recv_control(ws, req_id, timeout)
    assert msg["type"] == "error", msg
    assert msg["data"].get("code") == code, msg
    if message:
        assert msg["data"].get("message") == message, msg
    return msg


async def expect_silence(ws, seconds: float = 0.5) -> None:
    """断言这段时间内没有收到任何帧。"""
    try:
        msg = await recv_frame(ws, seconds)
    except asyncio.TimeoutError:
        return
    raise AssertionError(f"不该收到帧,却收到: {msg}")


async def send_frame(ws, frame_type: str, data: dict, req_id=None) -> None:
    """发一帧;req_id 为 None 时不带 id。"""
    frame = {"v": 1, "type": frame_type, "data": data}
    if req_id is not None:
        frame["id"] = req_id
    await ws.send(json.dumps(frame))


async def send_control(ws, frame_type: str, data: dict, req_id=None) -> str:
    """发一条带 id 的控制帧并返回 id。"""
    rid = req_id or new_req_id(frame_type)
    await send_frame(ws, frame_type, data, rid)
    return rid


async def expect_incoming(ws, call_id: str, from_uid: int, timeout: float = 3.0) -> dict:
    """断言收到某通来电,并校验 from 与服务端填充的 from_profile。"""
    msg = await recv_pred(
        ws,
        lambda m: m.get("type") == "call_incoming"
        and m.get("data", {}).get("call_id") == call_id,
        timeout,
        "call_incoming",
    )
    data = msg["data"]
    assert data["from"] == f"u{from_uid}", data
    assert data["ts"] > 0, data
    return msg


async def close_all(*sockets) -> None:
    """关闭若干连接,忽略已关闭错误。"""
    for ws in sockets:
        try:
            await ws.close()
        except Exception:
            pass


def prepare_pair(a: int, b: int, nick_a: str = "Alice", nick_b: str = "Bob") -> None:
    """建号并建立配对关系。"""
    ensure(a, nick_a)
    ensure(b, nick_b)
    pair(a, b)


class UidPool:
    """每个用例独立取号,避免占用/限流互相污染。"""

    def __init__(self, base: int):
        self._next = base

    def take(self) -> int:
        value = self._next
        self._next += 1
        return value


async def case_normal_flow(uids: UidPool) -> None:
    """1. 正常流程:资料来自服务端、接听、信令透传、合法大 SDP 与超限静默。"""
    a, b = uids.take(), uids.take()
    prepare_pair(a, b, "Alice", "Bob")
    aw = await connect(a)
    bw = await connect(b)
    try:
        cid = new_call_id()
        rid = await send_control(aw, "call_invite", {
            "call_id": cid,
            "to": f"u{b}",
            "from_profile": {"nickname": "spoofed", "avatar": "spoofed"},
        })
        await expect_ack(aw, rid)
        inc = await expect_incoming(bw, cid, a)
        profile = inc["data"]["from_profile"]
        assert profile.get("nickname") == "Alice", profile
        assert profile.get("nickname") != "spoofed", profile
        assert isinstance(profile.get("avatar"), str), profile

        rid_accept = await send_control(bw, "call_accept", {"call_id": cid})
        await expect_ack(bw, rid_accept)
        answered = await recv_type(aw, "call_answered")
        assert answered["data"] == {"call_id": cid, "peer": f"u{b}"}, answered

        offer = {"kind": "offer", "sdp": "v=0..."}
        await send_frame(aw, "call_signal", {"call_id": cid, "signal": offer})
        got = await recv_type(bw, "call_signal")
        assert got["data"] == {"call_id": cid, "signal": offer}, got

        answer = {"kind": "answer", "sdp": "v=0..."}
        await send_frame(bw, "call_signal", {"call_id": cid, "signal": answer})
        got = await recv_type(aw, "call_signal")
        assert got["data"] == {"call_id": cid, "signal": answer}, got

        candidate = {
            "kind": "candidate",
            "candidate": {"candidate": "candidate:1 1 udp 1 1.2.3.4 1 typ relay",
                          "sdpMid": "0", "sdpMLineIndex": 0},
        }
        await send_frame(aw, "call_signal", {"call_id": cid, "signal": candidate})
        got = await recv_type(bw, "call_signal")
        assert got["data"]["signal"] == candidate, got

        # > 8192 但 <= 16384 的合法 SDP 必须透传(IM_MAX_FRAME 提升到 65536 的意义)
        big_offer = {"kind": "offer", "sdp": "x" * 9000}
        assert len(json.dumps(big_offer, separators=(",", ":"))) <= 16384
        await send_frame(aw, "call_signal", {"call_id": cid, "signal": big_offer})
        got = await recv_type(bw, "call_signal")
        assert got["data"]["signal"] == big_offer, "大 SDP 未完整透传"

        # > 16384 的超限 signal 与非法 signal 静默丢弃,不崩溃也不回错误
        huge = {"kind": "offer", "sdp": "x" * 20000}
        await send_frame(aw, "call_signal", {"call_id": cid, "signal": huge})
        await send_frame(aw, "call_signal", {"call_id": cid, "signal": "not-an-object"})
        await expect_silence(bw, 0.5)
        await expect_silence(aw, 0.2)
        # 之后链路仍可用
        small = {"kind": "offer", "sdp": "v=0tiny"}
        await send_frame(aw, "call_signal", {"call_id": cid, "signal": small})
        got = await recv_type(bw, "call_signal")
        assert got["data"]["signal"] == small, got
    finally:
        await close_all(aw, bw)


async def case_reject(uids: UidPool) -> None:
    """2. 被叫拒绝:主叫与被叫其它支持通话连接收到 rejected,拒绝设备只收 ack。"""
    a, b = uids.take(), uids.take()
    prepare_pair(a, b)
    aw = await connect(a)
    b_app = await connect(b, "app")
    b_web = await connect(b, "web")
    try:
        cid = new_call_id()
        rid = await send_control(aw, "call_invite", {"call_id": cid, "to": f"u{b}"})
        await expect_ack(aw, rid)
        await expect_incoming(b_app, cid, a)
        await expect_incoming(b_web, cid, a)

        rid_reject = await send_control(b_app, "call_reject", {"call_id": cid})
        await expect_ack(b_app, rid_reject)
        caller_ended = await recv_type(aw, "call_ended")
        assert caller_ended["data"] == {"call_id": cid, "reason": "rejected"}, caller_ended
        other_ended = await recv_type(b_web, "call_ended")
        assert other_ended["data"] == {"call_id": cid, "reason": "rejected"}, other_ended
        await expect_silence(b_app, 0.3)
    finally:
        await close_all(aw, b_app, b_web)


async def case_cancel(uids: UidPool) -> None:
    """3. 主叫取消:只有发起连接可取消;被叫所有支持通话连接收 cancelled。"""
    a, b = uids.take(), uids.take()
    prepare_pair(a, b)
    aw = await connect(a, "app")
    aw_web = await connect(a, "web")
    bw = await connect(b)
    try:
        cid = new_call_id()
        rid = await send_control(aw, "call_invite", {"call_id": cid, "to": f"u{b}"})
        await expect_ack(aw, rid)
        await expect_incoming(bw, cid, a)
        await expect_silence(aw_web, 0.5)

        rid_wrong = await send_control(aw_web, "call_cancel", {"call_id": cid})
        await expect_error(aw_web, rid_wrong, 42201, "只能在发起设备操作")

        rid_cancel = await send_control(aw, "call_cancel", {"call_id": cid})
        await expect_ack(aw, rid_cancel)
        ended = await recv_type(bw, "call_ended")
        assert ended["data"] == {"call_id": cid, "reason": "cancelled"}, ended

        rid_again = await send_control(aw, "call_cancel", {"call_id": cid})
        await expect_error(aw, rid_again, 42201, "通话已结束")
    finally:
        await close_all(aw, aw_web, bw)


async def case_end_and_invalid(uids: UidPool) -> None:
    """4. 挂断/重复接听/非绑定与第三方操作/非法信号发送者。"""
    a, b, c = uids.take(), uids.take(), uids.take()
    prepare_pair(a, b)
    ensure(c)
    aw = await connect(a, "app")
    aw_web = await connect(a, "web")
    bw = await connect(b, "app")
    bw_web = await connect(b, "web")
    cw = await connect(c)
    try:
        cid = new_call_id()
        rid = await send_control(aw, "call_invite", {"call_id": cid, "to": f"u{b}"})
        await expect_ack(aw, rid)
        await expect_incoming(bw, cid, a)
        await expect_incoming(bw_web, cid, a)

        rid_accept = await send_control(bw, "call_accept", {"call_id": cid})
        await expect_ack(bw, rid_accept)
        answered = await recv_type(aw, "call_answered")
        assert answered["data"]["call_id"] == cid, answered
        ended_else = await recv_type(bw_web, "call_ended")
        assert ended_else["data"]["reason"] == "answered_elsewhere", ended_else

        # 另一台被叫设备再接听失败
        rid_accept2 = await send_control(bw_web, "call_accept", {"call_id": cid})
        await expect_error(bw_web, rid_accept2, 42201, "通话已在其他设备接听")

        # 同一绑定设备重复接听幂等成功且不重发 answered
        rid_again = await send_control(bw, "call_accept", {"call_id": cid})
        await expect_ack(bw, rid_again)
        await expect_silence(aw, 0.4)

        # 非绑定连接 / 第三方 end 失败;signal 静默丢弃
        rid_end_other = await send_control(aw_web, "call_end", {"call_id": cid})
        await expect_error(aw_web, rid_end_other, 42201, "通话已结束")
        rid_end_c = await send_control(cw, "call_end", {"call_id": cid})
        await expect_error(cw, rid_end_c, 42201, "通话已结束")
        await send_frame(cw, "call_signal", {"call_id": cid, "signal": {"kind": "x"}})
        await send_frame(aw_web, "call_signal", {"call_id": cid, "signal": {"kind": "x"}})
        await expect_silence(bw, 0.4)
        await expect_silence(aw, 0.4)

        offer = {"kind": "offer", "sdp": "v=0ok"}
        await send_frame(aw, "call_signal", {"call_id": cid, "signal": offer})
        got = await recv_type(bw, "call_signal")
        assert got["data"]["signal"] == offer, got

        # 挂断:发起者收到 ack + call_ended(hangup),对端绑定连接收到 hangup,非绑定连接不收
        rid_end = await send_control(aw, "call_end", {"call_id": cid})
        ack_msg, ended_msg = await recv_all(aw, [
            lambda m: m.get("type") == "ack" and m.get("id") == rid_end,
            lambda m: m.get("type") == "call_ended"
            and m.get("data", {}).get("call_id") == cid,
        ])
        assert ack_msg["data"].get("ok") is True, ack_msg
        assert ended_msg["data"]["reason"] == "hangup", ended_msg
        b_ended = await recv_type(bw, "call_ended")
        assert b_ended["data"]["reason"] == "hangup", b_ended
        await expect_silence(bw_web, 0.3)
        await expect_silence(aw_web, 0.3)
    finally:
        await close_all(aw, aw_web, bw, bw_web, cw)


async def case_relational_errors(uids: UidPool) -> None:
    """5. 关系与能力校验:未配对/拉黑/自己/不存在/离线/不支持能力/非法 id。"""
    # 未配对
    a, b = uids.take(), uids.take()
    ensure(a)
    ensure(b)
    aw, bw = await connect(a), await connect(b)
    try:
        cid = new_call_id()
        rid = await send_control(aw, "call_invite", {"call_id": cid, "to": f"u{b}"})
        await expect_error(aw, rid, 40302, "尚未配对或已被拉黑")
        await expect_silence(bw, 0.3)
        # 非法 call_id(带 id 的错误)
        rid_bad = await send_control(aw, "call_invite", {"call_id": "not-hex", "to": f"u{b}"})
        await expect_error(aw, rid_bad, 42201, "call_id 不合法")
        # 缺少 id:错误帧不带 id
        await send_frame(aw, "call_invite", {"call_id": cid, "to": f"u{b}"})
        err = await recv_type(aw, "error")
        assert err.get("id") is None and err["data"] == {
            "code": 42201, "message": "缺少请求 id"}, err
        # 呼叫自己
        rid_self = await send_control(aw, "call_invite", {"call_id": cid, "to": f"u{a}"})
        await expect_error(aw, rid_self, 42201, "不能呼叫自己")
    finally:
        await close_all(aw, bw)

    # 呼叫方自己不支持通话能力
    a2, b2 = uids.take(), uids.take()
    prepare_pair(a2, b2)
    old_a = await connect(a2, capabilities=None)
    bw2 = await connect(b2)
    try:
        rid = await send_control(old_a, "call_invite", {"call_id": new_call_id(), "to": f"u{b2}"})
        await expect_error(old_a, rid, 42201, "当前客户端不支持语音通话")
        await expect_silence(bw2, 0.3)
    finally:
        await close_all(old_a, bw2)

    # 双向拉黑(任一方向)
    a3, b3 = uids.take(), uids.take()
    prepare_pair(a3, b3)
    aw3, bw3 = await connect(a3), await connect(b3)
    try:
        call("/internal/blacklist", {"owner": b3, "peer": a3, "action": "add"})
        rid = await send_control(aw3, "call_invite", {"call_id": new_call_id(), "to": f"u{b3}"})
        await expect_error(aw3, rid, 40302, "尚未配对或已被拉黑")
        await expect_silence(bw3, 0.3)
        call("/internal/blacklist", {"owner": b3, "peer": a3, "action": "remove"})
    finally:
        await close_all(aw3, bw3)

    # 不存在账号 → 40302;离线 → 42201;只连老版本 → 42201
    a4 = uids.take()
    ensure(a4)
    aw4 = await connect(a4)
    try:
        ghost = uids.take()
        rid = await send_control(aw4, "call_invite", {"call_id": new_call_id(), "to": f"u{ghost}"})
        await expect_error(aw4, rid, 40302, "尚未配对或已被拉黑")
        offline = uids.take()
        prepare_pair(a4, offline)
        rid = await send_control(aw4, "call_invite", {"call_id": new_call_id(), "to": f"u{offline}"})
        await expect_error(aw4, rid, 42201, "对方不在线或版本不支持语音通话")
    finally:
        await close_all(aw4)

    a5, b5 = uids.take(), uids.take()
    prepare_pair(a5, b5)
    aw5 = await connect(a5)
    old_b = await connect(b5, capabilities=None)
    try:
        rid = await send_control(aw5, "call_invite", {"call_id": new_call_id(), "to": f"u{b5}"})
        await expect_error(aw5, rid, 42201, "对方不在线或版本不支持语音通话")
        await expect_silence(old_b, 0.3)
    finally:
        await close_all(aw5, old_b)


async def case_busy(uids: UidPool) -> None:
    """6. 忙线:自己正在通话中 / 对方正在通话中。"""
    a, b, c = uids.take(), uids.take(), uids.take()
    prepare_pair(a, b)
    prepare_pair(a, c)
    prepare_pair(b, c)
    aw, bw, cw = await connect(a), await connect(b), await connect(c)
    try:
        cid = new_call_id()
        rid = await send_control(aw, "call_invite", {"call_id": cid, "to": f"u{b}"})
        await expect_ack(aw, rid)
        await expect_incoming(bw, cid, a)
        first_call = cid

        rid_c_to_b = await send_control(cw, "call_invite", {"call_id": new_call_id(), "to": f"u{b}"})
        await expect_error(cw, rid_c_to_b, 42201, "对方正在通话中")
        rid_a_to_c = await send_control(aw, "call_invite", {"call_id": new_call_id(), "to": f"u{c}"})
        await expect_error(aw, rid_a_to_c, 42201, "你正在通话中")

        rid_cancel = await send_control(aw, "call_cancel", {"call_id": first_call})
        await expect_ack(aw, rid_cancel)
        ended = await recv_type(bw, "call_ended")
        assert ended["data"]["reason"] == "cancelled", ended
    finally:
        await close_all(aw, bw, cw)


async def case_multi_device(uids: UidPool) -> None:
    """7. 多端:来电双响、先接者胜、其余设备 answered_elsewhere、主叫另一设备不参与。"""
    a, b = uids.take(), uids.take()
    prepare_pair(a, b)
    a_app = await connect(a, "app")
    a_web = await connect(a, "web")
    b_app = await connect(b, "app")
    b_web = await connect(b, "web")
    try:
        cid = new_call_id()
        rid = await send_control(a_app, "call_invite", {"call_id": cid, "to": f"u{b}"})
        await expect_ack(a_app, rid)
        await expect_incoming(b_app, cid, a)
        await expect_incoming(b_web, cid, a)
        await expect_silence(a_web, 0.5)

        rid_accept = await send_control(b_app, "call_accept", {"call_id": cid})
        await expect_ack(b_app, rid_accept)
        answered = await recv_type(a_app, "call_answered")
        assert answered["data"] == {"call_id": cid, "peer": f"u{b}"}, answered
        other = await recv_type(b_web, "call_ended")
        assert other["data"] == {"call_id": cid, "reason": "answered_elsewhere"}, other

        rid_accept2 = await send_control(b_web, "call_accept", {"call_id": cid})
        await expect_error(b_web, rid_accept2, 42201, "通话已在其他设备接听")
        await send_frame(b_web, "call_signal", {"call_id": cid, "signal": {"kind": "x"}})
        await expect_silence(a_app, 0.4)

        offer = {"kind": "offer", "sdp": "v=0..."}
        await send_frame(a_app, "call_signal", {"call_id": cid, "signal": offer})
        got = await recv_type(b_app, "call_signal")
        assert got["data"]["signal"] == offer, got
        await expect_silence(b_web, 0.3)

        rid_bad = await send_control(a_web, "call_end", {"call_id": cid})
        await expect_error(a_web, rid_bad, 42201, "通话已结束")

        rid_end = await send_control(b_app, "call_end", {"call_id": cid})
        ack_msg, ended_msg = await recv_all(b_app, [
            lambda m: m.get("type") == "ack" and m.get("id") == rid_end,
            lambda m: m.get("type") == "call_ended",
        ])
        assert ack_msg["data"].get("ok") is True and ended_msg["data"]["reason"] == "hangup"
        a_ended = await recv_type(a_app, "call_ended")
        assert a_ended["data"]["reason"] == "hangup", a_ended
        await expect_silence(b_web, 0.3)
    finally:
        await close_all(a_app, a_web, b_app, b_web)


async def case_timeout(uids: UidPool) -> None:
    """8. 响铃超时:双方收 timeout,之后接听失败、占用已释放。"""
    a, b = uids.take(), uids.take()
    prepare_pair(a, b)
    aw, bw = await connect(a), await connect(b)
    wait = max(5.0, RING_TIMEOUT_MS / 1000.0 + 4.0)
    try:
        cid = new_call_id()
        rid = await send_control(aw, "call_invite", {"call_id": cid, "to": f"u{b}"})
        await expect_ack(aw, rid)
        await expect_incoming(bw, cid, a)
        a_ended = await recv_type(aw, "call_ended", wait)
        assert a_ended["data"] == {"call_id": cid, "reason": "timeout"}, a_ended
        b_ended = await recv_type(bw, "call_ended", wait)
        assert b_ended["data"] == {"call_id": cid, "reason": "timeout"}, b_ended

        rid_accept = await send_control(bw, "call_accept", {"call_id": cid})
        await expect_error(bw, rid_accept, 42201, "通话已结束")

        # 占用已释放:可立即再发起并取消
        cid2 = new_call_id()
        rid2 = await send_control(aw, "call_invite", {"call_id": cid2, "to": f"u{b}"})
        await expect_ack(aw, rid2)
        await expect_incoming(bw, cid2, a)
        rid_cancel = await send_control(aw, "call_cancel", {"call_id": cid2})
        await expect_ack(aw, rid_cancel)
        ended = await recv_type(bw, "call_ended")
        assert ended["data"]["reason"] == "cancelled", ended
    finally:
        await close_all(aw, bw)


async def case_disconnects(uids: UidPool) -> None:
    """9. 断线:发起连接/绑定连接/被叫最后一个支持通话连接/非绑定连接/新会话顶号。"""
    # 9a. ringing 主叫发起连接断开 → 被叫所有支持通话连接收 peer_disconnected
    a, b = uids.take(), uids.take()
    prepare_pair(a, b)
    aw = await connect(a)
    b_app, b_web = await connect(b, "app"), await connect(b, "web")
    try:
        cid = new_call_id()
        rid = await send_control(aw, "call_invite", {"call_id": cid, "to": f"u{b}"})
        await expect_ack(aw, rid)
        await expect_incoming(b_app, cid, a)
        await expect_incoming(b_web, cid, a)
        await aw.close()
        for ws in (b_app, b_web):
            ended = await recv_type(ws, "call_ended")
            assert ended["data"] == {"call_id": cid, "reason": "peer_disconnected"}, ended
    finally:
        await close_all(b_app, b_web, aw)

    # 9b. ringing 被叫一台断开不结束;最后支持通话连接断开才通知主叫
    a2, b2 = uids.take(), uids.take()
    prepare_pair(a2, b2)
    aw2 = await connect(a2)
    b2_app, b2_web = await connect(b2, "app"), await connect(b2, "web")
    try:
        cid = new_call_id()
        rid = await send_control(aw2, "call_invite", {"call_id": cid, "to": f"u{b2}"})
        await expect_ack(aw2, rid)
        await expect_incoming(b2_app, cid, a2)
        await expect_incoming(b2_web, cid, a2)
        await b2_app.close()
        await expect_silence(aw2, 0.6)
        await b2_web.close()
        ended = await recv_type(aw2, "call_ended")
        assert ended["data"] == {"call_id": cid, "reason": "peer_disconnected"}, ended
    finally:
        await close_all(aw2, b2_app, b2_web)

    # 9c. accepted:非绑定连接断开无影响;绑定连接断开通知对端
    a3, b3 = uids.take(), uids.take()
    prepare_pair(a3, b3)
    a3_app, a3_web = await connect(a3, "app"), await connect(a3, "web")
    b3_app, b3_web = await connect(b3, "app"), await connect(b3, "web")
    try:
        cid = new_call_id()
        rid = await send_control(a3_app, "call_invite", {"call_id": cid, "to": f"u{b3}"})
        await expect_ack(a3_app, rid)
        await expect_incoming(b3_app, cid, a3)
        await expect_incoming(b3_web, cid, a3)
        rid_accept = await send_control(b3_app, "call_accept", {"call_id": cid})
        await expect_ack(b3_app, rid_accept)
        await recv_type(a3_app, "call_answered")
        await recv_type(b3_web, "call_ended")  # answered_elsewhere
        await a3_web.close()
        await b3_web.close()
        await expect_silence(a3_app, 0.5)
        await expect_silence(b3_app, 0.5)
        await a3_app.close()
        ended = await recv_type(b3_app, "call_ended")
        assert ended["data"] == {"call_id": cid, "reason": "peer_disconnected"}, ended
    finally:
        await close_all(a3_app, a3_web, b3_app, b3_web)

    # 9d. 被叫绑定连接断开 → 主叫收到 peer_disconnected
    a4, b4 = uids.take(), uids.take()
    prepare_pair(a4, b4)
    a4_app, b4_app = await connect(a4, "app"), await connect(b4, "app")
    try:
        cid = new_call_id()
        rid = await send_control(a4_app, "call_invite", {"call_id": cid, "to": f"u{b4}"})
        await expect_ack(a4_app, rid)
        await expect_incoming(b4_app, cid, a4)
        rid_accept = await send_control(b4_app, "call_accept", {"call_id": cid})
        await expect_ack(b4_app, rid_accept)
        await recv_type(a4_app, "call_answered")
        await b4_app.close()
        ended = await recv_type(a4_app, "call_ended")
        assert ended["data"] == {"call_id": cid, "reason": "peer_disconnected"}, ended
    finally:
        await close_all(a4_app, b4_app)

    # 9e. 同端新连接顶掉非绑定旧连接(late close 带旧 session_id)不误伤已接听通话
    a5, b5 = uids.take(), uids.take()
    prepare_pair(a5, b5)
    a5_app = await connect(a5, "app")
    b5_app = await connect(b5, "app")
    b5_web_old = await connect(b5, "web")
    b5_web_new = None
    try:
        cid = new_call_id()
        rid = await send_control(a5_app, "call_invite", {"call_id": cid, "to": f"u{b5}"})
        await expect_ack(a5_app, rid)
        await expect_incoming(b5_app, cid, a5)
        await expect_incoming(b5_web_old, cid, a5)
        rid_accept = await send_control(b5_app, "call_accept", {"call_id": cid})
        await expect_ack(b5_app, rid_accept)
        await recv_type(a5_app, "call_answered")
        await recv_type(b5_web_old, "call_ended")  # answered_elsewhere

        # 被叫再登录一个 web:顶掉旧的 b5_web_old;旧连接关闭不能误伤 b5_app 绑定的通话
        b5_web_new = await connect(b5, "web")
        kicked = await recv_type(b5_web_old, "kicked")
        assert kicked["data"]["reason"] == "multi_device", kicked
        await expect_silence(a5_app, 0.6)
        await expect_silence(b5_app, 0.3)

        rid_end = await send_control(b5_app, "call_end", {"call_id": cid})
        await expect_ack(b5_app, rid_end)
        ended = await recv_type(a5_app, "call_ended")
        assert ended["data"]["reason"] == "hangup", ended
    finally:
        await close_all(a5_app, b5_app, b5_web_old, b5_web_new)


async def case_rate_limits(uids: UidPool) -> None:
    """10. 限流:每账号每分钟邀请 5 次(42901 邀请过于频繁);控制帧突发 10 后 42901 操作过于频繁。"""
    a, b = uids.take(), uids.take()
    prepare_pair(a, b)
    aw, bw = await connect(a), await connect(b)
    first_cid = None
    try:
        results = []
        for index in range(6):
            cid = new_call_id()
            if index == 0:
                first_cid = cid
            rid = await send_control(aw, "call_invite", {"call_id": cid, "to": f"u{b}"})
            results.append(await recv_control(aw, rid))
        assert results[0]["type"] == "ack", results[0]
        for msg in results[1:5]:
            assert msg["type"] == "error" and msg["data"]["code"] == 42201, msg
        last = results[5]
        assert last["type"] == "error" and last["data"]["code"] == 42901, last
        assert last["data"]["message"] == "邀请过于频繁", last
        # 未读的 call_incoming 对 bw 无碍;取消第一通释放占用
        rid_cancel = await send_control(aw, "call_cancel", {"call_id": first_cid})
        await expect_ack(aw, rid_cancel)
    finally:
        await close_all(aw, bw)

    # 控制帧令牌桶 5/s 突发 10:连续 20 帧里必然出现 42901「操作过于频繁」
    c = uids.take()
    ensure(c)
    cw = await connect(c)
    ghost = uids.take()
    try:
        saw_bucket = False
        for _ in range(20):
            rid = await send_control(cw, "call_invite", {"call_id": new_call_id(), "to": f"u{ghost}"})
            msg = await recv_control(cw, rid)
            if msg["type"] == "error" and msg["data"].get("message") == "操作过于频繁":
                assert msg["data"]["code"] == 42901, msg
                saw_bucket = True
                break
        assert saw_bucket, "连续 20 条控制帧应触发每连接令牌桶限流"
    finally:
        await close_all(cw)


async def case_blacklist_interrupt(uids: UidPool) -> None:
    """11. 拉黑中断:ringing/accepted 调用 /internal/blacklist add 相关连接立刻收 blocked;remove 不误伤。"""
    # ringing:主叫 a 拉黑被叫 b → 双方都收到 blocked,之后邀请返回 40302
    a, b = uids.take(), uids.take()
    prepare_pair(a, b)
    aw, bw = await connect(a), await connect(b)
    try:
        cid = new_call_id()
        rid = await send_control(aw, "call_invite", {"call_id": cid, "to": f"u{b}"})
        await expect_ack(aw, rid)
        await expect_incoming(bw, cid, a)
        call("/internal/blacklist", {"owner": a, "peer": b, "action": "add"})
        a_ended = await recv_type(aw, "call_ended")
        assert a_ended["data"] == {"call_id": cid, "reason": "blocked"}, a_ended
        b_ended = await recv_type(bw, "call_ended")
        assert b_ended["data"] == {"call_id": cid, "reason": "blocked"}, b_ended
        rid_again = await send_control(aw, "call_invite", {"call_id": new_call_id(), "to": f"u{b}"})
        await expect_error(aw, rid_again, 40302, "尚未配对或已被拉黑")
    finally:
        await close_all(aw, bw)
        call("/internal/blacklist", {"owner": a, "peer": b, "action": "remove"})

    # accepted:remove 不误伤;被叫反向拉黑主叫 → 两个绑定连接都收 blocked
    a2, b2 = uids.take(), uids.take()
    prepare_pair(a2, b2)
    aw2, bw2 = await connect(a2), await connect(b2)
    try:
        cid = new_call_id()
        rid = await send_control(aw2, "call_invite", {"call_id": cid, "to": f"u{b2}"})
        await expect_ack(aw2, rid)
        await expect_incoming(bw2, cid, a2)
        rid_accept = await send_control(bw2, "call_accept", {"call_id": cid})
        await expect_ack(bw2, rid_accept)
        await recv_type(aw2, "call_answered")
        call("/internal/blacklist", {"owner": b2, "peer": a2, "action": "remove"})
        await expect_silence(aw2, 0.4)
        await expect_silence(bw2, 0.4)
        call("/internal/blacklist", {"owner": b2, "peer": a2, "action": "add"})
        a_ended = await recv_type(aw2, "call_ended")
        assert a_ended["data"] == {"call_id": cid, "reason": "blocked"}, a_ended
        b_ended = await recv_type(bw2, "call_ended")
        assert b_ended["data"] == {"call_id": cid, "reason": "blocked"}, b_ended
    finally:
        await close_all(aw2, bw2)
        call("/internal/blacklist", {"owner": b2, "peer": a2, "action": "remove"})


async def main() -> None:
    """依次跑全部语音通话信号用例(账号 id 取 900000 段,避免与其它集成用例撞号)。"""
    base = 900000 + (int(time.time() * 1000) + os.getpid()) % 90000
    uids = UidPool(base)
    cases = [
        ("正常流程", case_normal_flow),
        ("拒绝", case_reject),
        ("取消", case_cancel),
        ("挂断与非法操作", case_end_and_invalid),
        ("关系与能力校验", case_relational_errors),
        ("忙线", case_busy),
        ("多端", case_multi_device),
        ("响铃超时", case_timeout),
        ("断线", case_disconnects),
        ("限流", case_rate_limits),
        ("拉黑中断", case_blacklist_interrupt),
    ]
    for name, case in cases:
        await case(uids)
        print(f"test_call [{name}] ok")
    print("test_call ok: 语音通话信令用例全部通过")


asyncio.run(main())
