"""集成测试共用:内部 HMAC API、只读接口,以及「写入可见」轮询。

设计要点:
    ``/internal/*`` 只接受本机回环 + HMAC 签名;测试进程与服务端共享
    ``IM_INTERNAL_SECRET``,签名串为 ``timestamp\\nMETHOD\\npath\\nbody``。

    写入可见性轮询**只在这里维护一份**,不要在用例文件里各复制一份:「发完消息 / 改完
    状态就立刻读回来断言」的地方很多,复制出来的每一份都会各自漂移(超时、上限、报错
    措辞)。WS 的 ack 与 HTTP 的 200 只说明「这次请求处理完了」,不等于「换一条连接、
    另一个检索子系统立刻读得到」,所以读回断言都该经过 :func:`wait_until` 这一层 ——
    它有上限、有超时,超时把**最后一次观察值**一起抛出来,于是真出问题时看到的是一条
    「值不对」的失败,而不是一句随机飘过的断言差异,更不会退化成 `while True` 把真 bug
    盖住。

限流桶(实现见 `src/net/http_api.h`,轮询必须按各桶的余量来写):
    - 会话列表 ``/conversations`` 与历史 ``/messages`` 共用 ``read_table_``:
      2 次/秒补充、突发 40;
    - 搜索 ``/search`` 另有 ``search_table_``:10 次/分钟、突发 5 —— 轮询几乎必然在第 6
      次就撞 429,所以 :func:`wait_until_searchable` 把 429 当「这一轮没就绪」继续等到
      超时,并且要求调用方用**不占关键桶**的账号来轮询;
    - :func:`wait_until` 默认 0.25s 观察一次、5s 上限 = 最多 20 次,小于 read 桶的突发
      40;而且超时即抛,同一份用例里最多只有一个轮询能把自己转满,不会把桶吃穿。
"""

import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

import jwt

SECRET = os.environ["IM_INTERNAL_SECRET"]
BASE = os.environ.get("IM_INTERNAL_BASE", "http://127.0.0.1:19101")
JWT_SECRET = os.environ["IM_JWT_SECRET"]

# 轮询口径:0.25s 观察一次、5s 上限 ⇒ 最多 20 次观察(< read 桶突发 40,见模块 docstring)。
POLL_INTERVAL = 0.25
POLL_TIMEOUT = 5.0


def call(path: str, payload=None, method: str = "POST"):
    """调用一次内部 API。

    Args:
        path: 以 ``/internal/`` 开头的路径。
        payload: JSON 请求体;``None`` 表示空 body。
        method: HTTP 方法。

    Returns:
        解析后的 JSON 响应。
    """
    body = "" if payload is None else json.dumps(
        payload, ensure_ascii=False, separators=(",", ":")
    )
    timestamp = str(int(time.time()))
    signature = hmac.new(
        SECRET.encode(),
        f"{timestamp}\n{method}\n{path}\n{body}".encode(),
        hashlib.sha256,
    ).hexdigest()
    request = urllib.request.Request(
        BASE + path,
        data=body.encode() if method == "POST" else None,
        method=method,
        headers={
            "Content-Type": "application/json",
            "X-IM-Timestamp": timestamp,
            "X-IM-Signature": signature,
        },
    )
    with urllib.request.urlopen(request, timeout=3) as response:
        return json.loads(response.read())


def pair(a: int, b: int) -> None:
    """建立两人的聊天权限(H4 之后发送前必须先配对)。

    Args:
        a: 一方账号 id。
        b: 另一方账号 id。
    """
    call("/internal/pair", {"a": a, "b": b, "action": "add"})


def ensure(uid: int, nickname: str = "T") -> None:
    """幂等建号(H4 要求收件人真实存在,测试里先显式建好双方账号)。

    Args:
        uid: 账号 id。
        nickname: 初始昵称。
    """
    call("/internal/accounts/ensure", {"uid": uid, "nickname": nickname})


def http_base() -> str:
    """``/im/api`` 的基地址。

    Returns:
        形如 ``http://127.0.0.1:19101/im/api`` 的基地址。每次现读环境变量,免得
        ``IM_TEST_HTTP`` 的导出顺序影响 import 时的取值(test_ws.sh 就是后置导出的)。
    """
    return os.environ.get("IM_TEST_HTTP", "http://127.0.0.1:19101/im/api")


def token(uid: int, client_type=None, sv=None) -> str:
    """签一个测试用 IM JWT(与 Django 侧 `mint_im_token` 同口径)。

    Args:
        uid: 账号 id。
        client_type: ``app`` / ``web``;``None`` 表示照旧**不写** ``ct``(服务端按 app 归一)。
        sv: 会话版本;``None`` / 0 表示不写这个 claim(旧令牌形态,跳过版本比对)。

    Returns:
        HS256 JWT 字符串。
    """
    now = int(time.time())
    payload = {
        "sub": f"u{uid}",
        "uid": uid,
        "iat": now,
        "exp": now + 3600,
        "jti": "test",
    }
    if client_type is not None:
        payload["ct"] = client_type
    if sv:
        payload["sv"] = sv
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


def http_get(path: str, uid: int, client_type=None, sv=None):
    """带 Bearer 令牌调一次 ``/im/api/*`` 只读接口,返回解析后的 JSON。

    Args:
        path: 以 ``/`` 开头的路径,如 ``/messages?peer=u1&limit=50``。
        uid: 请求者账号 id。
        client_type: 令牌的端类型;``None`` 表示不写 ``ct``。
        sv: 令牌的会话版本;``None`` 表示不写 ``sv``。

    Returns:
        解析后的 JSON。

    备注信息:
        4xx 直接抛 ``urllib.error.HTTPError``(轮询靠它区分 429 与「值还没到位」),要断言
        状态码的用例自己 ``try``。只读接口的限流桶见模块 docstring。
    """
    request = urllib.request.Request(
        http_base() + path,
        headers={"Authorization": f"Bearer {token(uid, client_type, sv)}"},
    )
    with urllib.request.urlopen(request, timeout=3) as response:
        return json.loads(response.read())


def wait_until(fetch, ready, timeout=POLL_TIMEOUT, interval=POLL_INTERVAL, what="条件"):
    """轮询 ``fetch()`` 直到 ``ready(返回值)`` 为真 —— 写入可见性等待的唯一入口。

    Args:
        fetch: 无参可调用对象,做一次观察(通常是只读接口的响应)。
        ready: 接收一次观察值、返回布尔;为真即停止轮询。
        timeout: 最长等待秒数;超时抛 ``AssertionError`` 并带上**最后一次观察值**。
        interval: 两次观察之间的间隔秒数。
        what: 超时消息里的说明,写清「在等什么」,免得失败时还要回头读用例。

    Returns:
        满足 ``ready`` 的那次观察值(调用方可以接着断言细节,不必再读一次)。

    使用示例:
        items = wait_until(lambda: http_get("/conversations", uid)["items"],
                           lambda items: bool(items) and items[0]["unread"] == 2,
                           what="两条消息进会话列表")

    备注信息:
        故意**不吞异常**:``fetch`` 抛什么(401 / 429 / 连接超时)就照原样往上抛,那是被测
        行为;只有「值还没到位」才继续轮询。超时即失败,所以不会退化成掩盖真 bug 的
        ``while True``。
    """
    deadline = time.monotonic() + timeout
    while True:
        observed = fetch()
        if ready(observed):
            return observed
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"轮询超时({timeout}s)仍未满足:{what};最后一次观察值 = {observed!r}"
            )
        time.sleep(interval)


def wait_until_searchable(uid: int, keyword: str, want: int = 2,
                          timeout=POLL_TIMEOUT, interval=POLL_INTERVAL):
    """轮询到「刚写的消息已经可被搜到」至少 ``want`` 条,返回命中的 ``items``。

    Args:
        uid: 用谁的令牌搜(调用方应传**不占关键限流桶**的账号,见各用例 main 里的取号)。
        keyword: 搜索关键词。
        want: 至少几条命中才算就绪。
        timeout: 最长等待秒数;超时抛 ``AssertionError`` 并带上最后一次观察值。
        interval: 两次搜索之间的间隔秒数。

    Returns:
        就绪那次的 ``items`` 列表。

    使用示例:
        items = wait_until_searchable(poller, "火锅", want=2)

    备注信息:
        为什么需要:发消息只等 WS ack,而 ack 不等于「立刻可搜到」—— FULLTEXT(ngram)
        索引的可见性有一个很短的窗口,直接断言会把「还没可见」误判成「排序坏了」
        (2026-12-10 实测:整组跑 `verify.sh imserver` 时偶发红在排序断言,单跑就绿)。
        搜索桶只有 10 次/分钟、突发 5,轮询第 6 次起必然 429:429 在这里算「这一轮没就绪」
        并继续等到超时 —— 它不是被测行为,超时消息里会带上它,不会掩盖真失败。
    """
    deadline = time.monotonic() + timeout
    observed = []
    while True:
        try:
            observed = http_get("/search?" + urllib.parse.urlencode({"q": keyword}), uid)["items"]
        except urllib.error.HTTPError as error:
            if error.code != 429:
                raise
            observed = ["<429 搜索限流:本轮轮询已把桶吃光>"]
        if len(observed) >= want:
            return observed
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"轮询超时({timeout}s):搜「{keyword}」仍不足 {want} 条;"
                f"最后一次观察值 = {observed!r}"
            )
        time.sleep(interval)
