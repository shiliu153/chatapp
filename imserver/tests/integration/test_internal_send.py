"""验证 ``/internal/send`` 按 ``client_msg_id`` 幂等去重(#672)。

背景:#662 只修了「两条灰条一起重试」那一半。imserver 的 ``/internal/send`` 原先把
``client_msg_id`` 写死成 ``sys-<随机 uuid>``,调用方重试同一条逻辑消息仍会多插一行
(实测同一会话出现过 3 条 ``match_notice``)。本单让服务端接受**可选**的稳定
``client_msg_id``,按 ``(from_id, client_msg_id)`` 唯一键并发安全去重:命中已有行时
不插新行、返回原 ``msg_id`` / ``seq`` 并带 ``deduped: true``;不传则保持旧行为。

为什么能用 ``from=0``(系统通知):``MessageService::send`` 对 ``from==0`` 跳过配对与
黑名单检查,也不建发送者用户行 —— 这正是系统灰条的发送口径,测试无需先建两人配对。
"""

import hashlib
import hmac
import json
import os
import threading
import time
import urllib.request

SECRET = os.environ["IM_INTERNAL_SECRET"]
BASE = "http://127.0.0.1:19101"


def token_headers(method: str, path: str, body: str) -> dict:
    """构造内部接口所需的 HMAC 头。

    Args:
        method: HTTP 方法(``POST``)。
        path: 以 ``/internal`` 开头的路径。
        body: 请求体原文。

    Returns:
        含 ``X-IM-Timestamp`` 与 ``X-IM-Signature`` 的请求头字典。
    """
    timestamp = str(int(time.time()))
    signature = hmac.new(
        SECRET.encode(),
        f"{timestamp}\n{method}\n{path}\n{body}".encode(),
        hashlib.sha256,
    ).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-IM-Timestamp": timestamp,
        "X-IM-Signature": signature,
    }


def call(path: str, payload=None, method: str = "POST"):
    """调用内部接口并返回响应 JSON(4xx/5xx 交给 urllib 抛,测试里都应是 200)。

    Args:
        path: 以 ``/internal`` 开头的路径。
        payload: 请求体(可序列化为 JSON 的对象);``None`` 表示空体。
        method: HTTP 方法。

    Returns:
        响应反序列化后的 JSON 对象。
    """
    body = "" if payload is None else json.dumps(
        payload, ensure_ascii=False, separators=(",", ":")
    )
    request = urllib.request.Request(
        BASE + path,
        data=body.encode() if method == "POST" else None,
        method=method,
        headers=token_headers(method, path, body),
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read())


def send(target: int, client_msg_id=None, kind="custom", custom=None, text=None) -> dict:
    """向 ``/internal/send`` 发一条系统灰条,可按需带稳定 ``client_msg_id``。

    Args:
        target: 接收方账号。
        client_msg_id: 稳定幂等 id;``None`` 表示不带(走 ``sys-<uuid>`` 旧行为)。
        kind: 消息类型,默认 ``custom``。
        custom: ``kind=custom`` 的载荷;默认给一条 ``match_notice``。

    Returns:
        ``/internal/send`` 的响应 JSON。
    """
    payload = {"from": 0, "to": target, "kind": kind}
    if client_msg_id is not None:
        payload["client_msg_id"] = client_msg_id
    if kind == "custom":
        payload["custom"] = custom or {"type": "match_notice", "desc": "互相喜欢", "data": {}}
    if kind == "text":
        payload["text"] = text or "一条文本"
    return call("/internal/send", payload)


def main() -> None:
    """跑四组用例:custom 幂等 / 不带 key 每次新行 / 并发同 key / text 同 key 幂等。"""
    target = 400000 + (int(time.time() * 1000) + os.getpid()) % 100000
    call("/internal/accounts/ensure", {"uid": target, "nickname": "N"})

    # 1) 同一 client_msg_id 连发两次:不插新行,返回原 msg_id/seq,第二次 deduped=true。
    stable = f"match-notice-{target}-{int(time.time() * 1000)}"
    first = send(target, client_msg_id=stable)
    second = send(target, client_msg_id=stable)
    assert first["msg_id"] == second["msg_id"], (first, second)
    assert first["seq"] == second["seq"], (first, second)
    assert not first.get("deduped"), first
    assert second.get("deduped") is True, second

    # 2) 不传 client_msg_id:两次是两行(保持 sys-<uuid> 旧行为)。
    a = send(target)
    b = send(target)
    assert a["msg_id"] != b["msg_id"], (a, b)

    # 3) 并发:多线程各发一次同一个 key,只落一行,msg_id 全相同。
    key = f"conc-{target}-{int(time.time() * 1000)}"
    results = []
    lock = threading.Lock()

    def worker() -> None:
        response = send(target, client_msg_id=key)
        with lock:
            results.append(response)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(results) == 8, results
    msg_ids = {item["msg_id"] for item in results}
    assert len(msg_ids) == 1, msg_ids

    # 4) 文本消息同样按 (from, client_msg_id) 幂等:HTTP 回包丢失后重试不新增第二行。
    text_key = f"text-{target}-{int(time.time() * 1000)}"
    text_first = send(target, client_msg_id=text_key, kind="text", text="你好")
    text_second = send(target, client_msg_id=text_key, kind="text", text="你好")
    assert text_first["msg_id"] == text_second["msg_id"], (text_first, text_second)
    assert text_second.get("deduped") is True, text_second

    print("test_internal_send: ok")


if __name__ == "__main__":
    main()
