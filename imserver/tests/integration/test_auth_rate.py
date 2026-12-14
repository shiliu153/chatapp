"""每 IP 认证桶(WS ``auth`` 帧入口)的端到端断言 —— 超限必须是 42901,不能静默放行。

设计要点:
    ``#701`` 为了让几十条 WS 握手在 e2e 里互不拖累,把共享实例的认证桶抬到
    ``IM_AUTH_RATE=1000`` / ``IM_AUTH_BURST=100000``(见 ``scripts/test_http.sh`` 顶部)。
    代价是「每 IP 认证桶真的会拦」在 e2e 里再也没有断言:单元测试只钉住
    ``IpCounter::allow_auth`` 的令牌账本(``tests/guard_test.cpp`` 的桶数上限 / 淘汰),
    钉不住「超限时 WS 真的回 42901 并断开」这条接线。本文件补的就是这一格。

    所以它**只**对着 ``scripts/test_auth_rate.sh`` 起的那个低阈值实例跑(默认
    ``IM_AUTH_RATE=0.2`` / ``IM_AUTH_BURST=3``,端口 19200/19201)。桶按 IP 分,
    共享实例那一份仍是 1000/100000,本用例一行都不碰它(第 4 条断言反过来确认这一点)。

    入口选择:WS 的 ``auth`` 帧。``/im/api/*`` 那侧**没有**每 IP 认证桶(HTTP 侧只有
    按账号的读写桶 + 每 IP 并发连接上限),认证桶只挂在 ``WsSession::handle_auth`` 上,
    所以「帧」是唯一能打到它的入口。429 也不是 WS 握手的 HTTP 状态(握手早已 101),
    而是业务码 ``42901`` 的 429 前缀 —— 断言就钉在 ``data.code`` 上。

断言口径(``EXPECTED_BURST`` 必须与 ``scripts/test_auth_rate.sh`` 的默认
``IM_AUTH_BURST`` 一致,改一边就要改另一边,不一致时本用例会红):
    1. 前 ``EXPECTED_BURST`` 次鉴权全部 ``auth_ok`` —— 证明桶不是「恒拒」;
    2. 第 ``EXPECTED_BURST + 1`` 次是 ``error`` 且 ``data.code == 42901`` —— 证明桶真的拦;
    3. 桶按 rate 回血:``wait_until`` 等到重新放行一次,紧接着的下一次又被拒 ——
       证明它是令牌桶,不是「拒了就永久拒」;
    4. 共享实例(``IM_TEST_WS_SHARED`` 有值时才查)照旧放行 —— 低阈值实例没有污染共享桶。

反向验证(必做,见 ``scripts/test_auth_rate.sh`` 顶部):把阈值换回生产默认
(``IM_AUTH_TEST_RATE=1`` / ``IM_AUTH_TEST_BURST=60``)再跑一次,本文件必须**红** ——
那时第 4 次握手当然放行,第 2 条断言直接失败。绿了说明用例没在测桶。

    阈值用独立变量名 ``IM_AUTH_TEST_RATE`` / ``IM_AUTH_TEST_BURST``:从 ``test_http.sh``
    调进来时 ``IM_AUTH_RATE`` / ``IM_AUTH_BURST`` 是**共享实例**的 1000 / 100000 且已导出,
    读它们会让用例对着 100000 的桶断言「第 4 次被拒」。
"""

import asyncio
import json
import os

import websockets

from _support import token, wait_until

WS = os.environ.get("IM_TEST_WS_AUTH", "ws://127.0.0.1:19200/im/ws")
SHARED_WS = os.environ.get("IM_TEST_WS_SHARED", "")

# 与 scripts/test_auth_rate.sh 的默认 IM_AUTH_BURST 一致:前 3 次放行,第 4 次被拒。
EXPECTED_BURST = 3
RECV_TIMEOUT = 5.0
# 回血等待:rate=0.2/s ⇒ 约 5s 攒够 1 个令牌;上限给到 12s 留足余量。
REFILL_TIMEOUT = 12.0


async def auth_once(uri: str, uid: int) -> dict:
    """连一次 WS 并只发一个 ``auth`` 帧,返回服务端的第一条终态帧。

    Args:
        uri: WS 地址,如 ``ws://127.0.0.1:19200/im/ws``。
        uid: 用哪个账号签 token(认证桶按 IP 计,与 uid 无关;这里换 uid 只是为了
            不让同账号多端互顶的日志混进断言)。

    Returns:
        已解析的 ``auth_ok`` 或 ``error`` 帧(服务端在这两条之后要么建好会话,
        要么按 4002 关连接)。

    备注信息:
        失败路径(42901)服务端会**主动关连接**,所以先读完帧再关自己这侧;
        关连接本身出错不影响断言,直接忽略 —— 那是服务端的预期收尾,不是被测行为。
    """
    ws = await websockets.connect(uri)
    try:
        await ws.send(
            json.dumps({"v": 1, "type": "auth", "data": {"token": token(uid)}})
        )
        while True:
            frame = json.loads(await asyncio.wait_for(ws.recv(), RECV_TIMEOUT))
            if frame.get("type") in ("auth_ok", "error"):
                return frame
    finally:
        try:
            await ws.close()
        except Exception:  # noqa: BLE001 - 关连接的错误不是被测行为
            pass


def attempt(uri: str, uid: int) -> dict:
    """同步地做一次 :func:`auth_once`(每次新建一个事件循环)。

    Args:
        uri: WS 地址。
        uid: 用哪个账号签 token。

    Returns:
        同 :func:`auth_once`。

    备注信息:
        故意做成同步:``_support.wait_until`` 只接受同步 ``fetch``,在 async main 里
        再 ``asyncio.run`` 会撞「已有运行中的事件循环」。一次握手一个事件循环没有额外
        代价(每条连接本来就要新建),换来的是轮询入口不必再复制一份。
    """
    return asyncio.run(auth_once(uri, uid))


def describe(index: int, frame: dict) -> str:
    """把一次尝试的结果排成一行,便于把原始断言输出原样贴进 PR。

    Args:
        index: 第几次尝试(从 1 开始)。
        frame: :func:`attempt` 的返回值。

    Returns:
        一行人类可读的结果描述。
    """
    data = frame.get("data") or {}
    return (
        f"第 {index} 次连接 → type={frame.get('type')} "
        f"code={data.get('code')} message={data.get('message')!r}"
    )


def main() -> None:
    """按模块 docstring 的四条口径断言,任一条不成立即抛 ``AssertionError``。

    备注信息:
        全程只连 ``scripts/test_auth_rate.sh`` 起的低阈值实例;``IM_TEST_WS_SHARED``
        非空时顺带确认共享实例没被影响。
    """
    for index in range(1, EXPECTED_BURST + 2):
        frame = attempt(WS, 990100 + index)
        print(describe(index, frame))
        if index <= EXPECTED_BURST:
            assert frame.get("type") == "auth_ok", (
                f"第 {index} 次鉴权本应放行(桶容量 {EXPECTED_BURST}),实际 {frame!r}"
                " —— 低阈值实例的 IM_AUTH_BURST 与 EXPECTED_BURST 是否一致?"
            )
        else:
            data = frame.get("data") or {}
            assert frame.get("type") == "error" and data.get("code") == 42901, (
                f"第 {index} 次鉴权本应被认证桶拒绝(429 + 42901),实际 {frame!r}"
            )

    # 回血:被拒的尝试不消耗令牌,所以轮询不会把自己越等越死。
    refill_uid = 990200
    frame = wait_until(
        lambda: attempt(WS, refill_uid),
        lambda f: f.get("type") == "auth_ok",
        timeout=REFILL_TIMEOUT,
        what="认证桶按 IM_AUTH_RATE 回血后重新放行",
    )
    print(f"回血后重新放行:{frame!r}")

    again = attempt(WS, refill_uid + 1)
    print(f"回血后紧接着的连接:{again!r}")
    data = again.get("data") or {}
    assert again.get("type") == "error" and data.get("code") == 42901, (
        f"回血令牌被上一条用掉后,紧接着的连接本应再次被拒(429 + 42901),实际 {again!r}"
    )

    if SHARED_WS:
        shared = attempt(SHARED_WS, 990300)
        print(f"共享实例(1000/100000)仍放行:{shared!r}")
        assert shared.get("type") == "auth_ok", (
            f"低阈值实例不该影响共享实例,但共享实例回了 {shared!r}"
        )

    print(f"test_auth_rate ok:桶容量 {EXPECTED_BURST},第 {EXPECTED_BURST + 1} 次 42901,回血后重新放行")


if __name__ == "__main__":
    main()
