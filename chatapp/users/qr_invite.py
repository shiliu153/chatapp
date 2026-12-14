"""好友邀请二维码的内容:签名 + 过期时间。

格式:``chatapp://add/u/<user_id>?e=<过期时间戳>&k=<签名前 32 位 hex>``
签名:``HMAC-SHA256(secret, f"{user_id}|{expires_at}")`` 的前 32 位。

为什么签名而不加密:``user_id`` 本来就不是秘密(``GET /users/<id>`` 就是公开资料卡),
签名要解决的是「不能伪造一张指向任意账号的有效码」和「不能把 id 改大改小去试探」。
为什么 TTL 只有 10 分钟:二维码会被截图外泄,短 TTL 把窗口压到可接受范围;
刷新对用户是零成本的(打开页面就换一张)。

关联文档:
    - 设计与取舍:docs/superpowers/specs/2026-12-14-nickname-unique-and-qr-friend-design.md §4.3
    - 接口契约:docs/api/users.md(我的二维码)、docs/api/discovery.md(解析邀请码)
"""

import hashlib
import hmac
import logging
import time
from urllib.parse import parse_qs, urlparse

from django.conf import settings

logger = logging.getLogger(__name__)

PREFIX = "chatapp://add"
SIG_LEN = 32


def _secret() -> bytes:
    """取签名密钥。

    参数说明:
        无。

    返回参数:
        密钥字节串(``QR_INVITE_SECRET`` 优先,未配置回落 ``SECRET_KEY``)。

    使用示例:
        ``hmac.new(_secret(), message, hashlib.sha256)``(见本模块 ``_sign``)

    备注信息:
        不新增「缺失即拒绝启动」的硬检查:二维码是非核心路径,不值得为它增加一次
        部署事故面。轮换 ``SECRET_KEY`` 会让在途二维码全部失效,这是可接受的。
    """
    return (getattr(settings, "QR_INVITE_SECRET", "") or settings.SECRET_KEY).encode()


def _sign(user_id: int, expires_at: int) -> str:
    """算签名。

    参数说明:
        user_id: 账号 id。
        expires_at: 过期时间戳(秒)。

    返回参数:
        32 位十六进制签名片段。

    使用示例:
        ``_sign(42, 1765000000)``(见本模块 ``issue``)

    备注信息:
        参与签名的只有 ``user_id`` 与过期时间:格式里其余部分是常量前缀,
        改它等于换协议版本,不需要签名兜底。
    """
    message = f"{user_id}|{expires_at}".encode()
    return hmac.new(_secret(), message, hashlib.sha256).hexdigest()[:SIG_LEN]


def issue(user_id: int, *, now: int | None = None) -> dict:
    """签发一张邀请码。

    参数说明:
        user_id: 账号 id。
        now: 当前时间戳(秒),测试可注入。

    返回参数:
        ``{"payload", "expires_at", "ttl"}``。

    使用示例:
        ``payload = issue(request.user.id)["payload"]``(见 ``users/views.py`` 的 ``my_qr``)

    备注信息:
        TTL 取 ``settings.QR_INVITE_TTL``(默认 600 秒)。每次调用都重新签名,
        所以同一用户短时间内多次请求会得到不同 payload —— 客户端只需用最新那张。
    """
    ttl = int(getattr(settings, "QR_INVITE_TTL", 600))
    current = int(now if now is not None else time.time())
    expires_at = current + ttl
    payload = f"{PREFIX}/u/{user_id}?e={expires_at}&k={_sign(user_id, expires_at)}"
    return {"payload": payload, "expires_at": expires_at, "ttl": ttl}


def parse(payload: str, *, now: int | None = None) -> int | None:
    """解析并校验邀请码。

    参数说明:
        payload: 二维码内容。
        now: 当前时间戳(秒),测试可注入。

    返回参数:
        有效时返回被邀请人的 ``user_id``;格式不认识、签名不符、已过期的统一返回 ``None``。

    使用示例:
        ``target_id = parse(body["payload"])``(见 ``discovery/friend_views.py`` 的 ``qr_resolve``)

    备注信息:
        **三种失败不区分**:调用方一律回 ``400 + 40007``,否则等于告诉扫描方
        「这个 user_id 是真的,只是签名错了」。任何解析异常都吞成 ``None``,绝不 500。
    """
    try:
        parsed = urlparse((payload or "").strip())
        if f"{parsed.scheme}://{parsed.netloc}" != PREFIX:
            return None
        segments = [part for part in parsed.path.split("/") if part]
        if len(segments) != 2 or segments[0] != "u":
            return None
        user_id = int(segments[1])
        query = parse_qs(parsed.query)
        expires_at = int(query["e"][0])
        signature = query["k"][0]
    except (ValueError, KeyError, IndexError):
        return None
    current = int(now if now is not None else time.time())
    if expires_at <= current:
        return None
    if not hmac.compare_digest(signature, _sign(user_id, expires_at)):
        return None
    return user_id
