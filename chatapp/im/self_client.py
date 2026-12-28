"""自建 IM 的管理端客户端:HMAC 内部 API。

设计要点:
    1. 对外函数**永不抛异常**,失败只记日志并返回 ``False``(与已删除的腾讯客户端保持同一契约);
    2. 标识符仍是 ``u<id>``,``system_notice`` 映射为 ``uid=0``;
    3. 不 import ``client.py``,避免循环依赖;文案常量在本文件本地定义。
"""

import hashlib
import hmac
import json
import logging
import time

import requests
from django.conf import settings

from config import metrics

logger = logging.getLogger(__name__)

SYSTEM_NOTICE_IDENTIFIER = "system_notice"
BAN_LIFTED_TEXT = "您的账号限制已解除,所有功能已恢复。请遵守社区规范。"
REPORT_HANDLED_TEXT = "您提交的举报已处理,感谢您对社区安全的支持。"


def _uid(identifier: str) -> int:
    """把 IM 账号转成用户 id。

    参数说明:
        identifier: ``u9`` 或 ``system_notice``。

    返回参数:
        用户 id;系统通知为 0。

    使用示例:
        ``body = {"uid": _uid(identifier), "block": block}``(见本模块 ``kick_user``)

    备注信息:
        除 ``system_notice`` 外的标识符必须是 ``u`` + 数字,否则 ``int`` 转换抛 ``ValueError``。
    """
    if identifier == SYSTEM_NOTICE_IDENTIFIER:
        return 0
    return int(identifier.removeprefix("u"))


def _post_json(path: str, payload: dict) -> dict | None:
    """调用一次内部 API 并解析响应体。

    参数说明:
        path: 以 ``/internal/`` 开头的路径。
        payload: JSON 请求体。

    返回参数:
        2xx 且响应体是 JSON 对象时返回该字典;网络/HTTP/解析错误返回 ``None``。

    使用示例:
        ``body = _post_json("/internal/read", {"uid": 9, "peer": 7, "seq": 0})``
        (见本模块 ``mark_read``)

    备注信息:
        ``/internal/read`` 要读响应里的 ``read_seq``,所以除了成败还得拿到响应体;
        HMAC、超时、``im_calls_total`` 口径与 ``_post`` 完全同一份(``_post`` 就是本函数的
        ``is not None`` 包装),不是第二条通道。任何异常只记日志并返回 ``None``。
    """
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    timestamp = str(int(time.time()))
    signing = f"{timestamp}\nPOST\n{path}\n{body}".encode()
    signature = hmac.new(
        settings.IM_SELF_INTERNAL_SECRET.encode(), signing, hashlib.sha256
    ).hexdigest()
    try:
        response = requests.post(
            settings.IM_SELF_URL + path,
            data=body.encode(),
            headers={
                "Content-Type": "application/json",
                "X-IM-Timestamp": timestamp,
                "X-IM-Signature": signature,
            },
            timeout=5,
        )
        response.raise_for_status()
        metrics.im_call(path, True)
        return response.json()
    except Exception:
        metrics.im_call(path, False)
        logger.exception("自建 IM 调用失败 path=%s", path)
        return None


def _post(path: str, payload: dict) -> bool:
    """调用一次内部 API,只要成败。

    参数说明:
        path: 以 ``/internal/`` 开头的路径。
        payload: JSON 请求体。

    返回参数:
        2xx 返回 ``True``;网络/HTTP 错误返回 ``False``。

    使用示例:
        ``self.assertTrue(self_client._post(path, {"uid": 1}))``(见 ``config/tests.py`` 的 ``test_im_call_success_and_failure_are_counted``)

    备注信息:
        请求体按固定分隔符序列化后与时间戳一起做 HMAC-SHA256,交给 imserver 校验;超时 5 秒。
        任何异常都只记日志并返回 ``False``(对外函数永不抛异常),同时按结果给
        ``im_calls_total`` 计数。
    """
    return _post_json(path, payload) is not None


def _parse_peer_page(body: dict | None, field: str) -> tuple[list[int], int] | None:
    """解析关系列举接口的一页响应。

    参数说明:
        body: ``_post_json`` 的响应体;调用失败时为 ``None``。
        field: 列表字段名 —— ``peers``(配对对手)或 ``owners``(拉黑发起方)。

    返回参数:
        ``(本页 id 升序列表, next_cursor)``;``next_cursor`` 为 ``0`` 表示没有下一页。
        响应不可用(不是对象 / 字段类型不对)时返回 ``None``。

    使用示例:
        ``page = _parse_peer_page(body, "peers")``(见本模块 ``pair_list``)

    备注信息:
        只做形状校验与类型归一(JSON 数字转 ``int``),不猜业务含义:字段名按接口固定,
        猜错会让对账比错集合。失败回 ``None`` 而不是空列表,原因见 ``pair_list``。
    """
    if not isinstance(body, dict):
        return None
    ids = body.get(field)
    if not isinstance(ids, list):
        return None
    try:
        return [int(value) for value in ids], int(body.get("next_cursor") or 0)
    except (TypeError, ValueError):
        logger.exception("自建 IM 关系列举响应不可解析 field=%s", field)
        return None


def ensure_account(identifier: str, nickname: str = "") -> bool:
    """幂等建号。

    参数说明:
        identifier: IM 账号(即 ``u{账号 id}``)。
        nickname: 仅在需要新建账号时使用的初始昵称,可为空串。

    返回参数:
        账号已存在或新建成功返回 ``True``;失败返回 ``False``。

    备注信息:
        幂等由 imserver 侧保证(``UserRepo::ensure``):已知账号直接返回,未知账号先
        ``SELECT 1`` 再按需 ``INSERT ... ON DUPLICATE KEY UPDATE user_id=user_id``;
        也就是说**已存在的行一个字段都不改**,``nickname`` 只写进新建行。
        别在这里改成「先 profile 再 ensure」之类的覆盖写,理由见
        ``im/client.py`` 的 :func:`im.client.ensure_account`。
    """
    return _post("/internal/accounts/ensure",
                 {"uid": _uid(identifier), "nickname": nickname})


def set_profile_nick(identifier: str, nickname: str) -> bool:
    """同步昵称。

    参数说明:
        identifier: IM 账号。
        nickname: 要写入 IM 资料的昵称。

    返回参数:
        同步成功返回 ``True``;失败返回 ``False``。
    """
    return _post("/internal/profile", {"uid": _uid(identifier), "nickname": nickname})


def set_profile_avatar(identifier: str, avatar_url: str) -> bool:
    """同步头像。

    参数说明:
        identifier: IM 账号。
        avatar_url: 头像的绝对 URL。

    返回参数:
        同步成功返回 ``True``;失败返回 ``False``。
    """
    return _post("/internal/profile", {"uid": _uid(identifier), "avatar": avatar_url})


def send_custom_elem(from_identifier: str, to_identifier: str, data: dict,
                     desc: str = "", client_msg_id: str | None = None) -> bool:
    """发送自定义消息(灰条/系统通知)。

    参数说明:
        from_identifier: 发送方 IM 账号。
        to_identifier: 接收方 IM 账号。
        data: 自定义消息体,会被序列化成 JSON;``type`` 键缺省为 ``other``。
        desc: 消息摘要,客户端在会话列表里用它做预览文案。
        client_msg_id: 可选的稳定幂等 id,非 ``None`` 时放进请求体,imserver 按
            ``(from_id, client_msg_id)`` 并发安全去重(命中回原 ``msg_id``/``seq``
            且不重复下行);``None`` 时请求体逐字不变,由 imserver 生成一次性的
            ``sys-<uuid>``。

    返回参数:
        发送成功返回 ``True``;失败返回 ``False``。

    使用示例:
        ``send_custom_elem("u1", "u2", {"type": "match_notice"}, MATCH_NOTICE_TEXT,
        client_msg_id="match-notice-1-2-1-2")``
        (见 ``im/client.py`` 的 ``send_match_notice_one``)

    备注信息:
        ``client_msg_id`` 只做透传,不在这里校验:合法值由 imserver 的
        ``valid_client_id`` 判定(长度 1~64、只含 ``[A-Za-z0-9_-]``),不合规回
        ``422 + 42201``,本函数照旧按失败返回 ``False`` 交给 Celery 重试。
    """
    payload = {
        "from": _uid(from_identifier),
        "to": _uid(to_identifier),
        "kind": "custom",
        "custom": {"type": data.get("type", "other"), "desc": desc, "data": data},
    }
    if client_msg_id is not None:
        payload["client_msg_id"] = client_msg_id
    return _post("/internal/send", payload)


def send_text_with_id(from_identifier: str, to_identifier: str,
                      text: str, client_msg_id: str | None = None) -> tuple[bool, int | None]:
    """发送文本消息,并把 imserver 落库后的消息 id 一起带回来。

    参数说明:
        from_identifier: 发送方 IM 账号。
        to_identifier: 接收方 IM 账号。
        text: 文本内容。

    返回参数:
        ``(是否发出, 消息 id)``;``(True, None)`` 表示**发出去了但响应里没有可用 id**。

    使用示例:
        ``ok, msg_id = self_client.send_text_with_id("u9", "u7", "我在")``
        (见 ``im/tasks.py`` 的 ``send_text_to_user_now_with_id``)

    备注信息:
        ``/internal/send`` 的 2xx 响应是 ``{"ok": true, "msg_id": "<十进制字符串>", "seq": n}``
        (imserver 侧 ``msg_id`` 是 ``BIGINT UNSIGNED``,一律序列化成字符串),这里转成 ``int``
        交给调用方 —— ``BotTurn.bot_msg_id`` 是 ``BigIntegerField``。
        **缺 id 不是失败**:``ok`` 为真但 ``msg_id`` 缺失或不是数字时返回 ``(True, None)``。
        消息确实已经发出去了,拿不到 id 只影响回填;把它当失败会让调用方重发一次,
        用户就会收到两条一模一样的消息。
        与 ``send_text`` 是同一次请求、同一份 HMAC 与 ``im_calls_total`` 口径,不是第二条通道。
    """
    payload = {"from": _uid(from_identifier), "to": _uid(to_identifier),
               "kind": "text", "text": text}
    if client_msg_id is not None:
        payload["client_msg_id"] = str(client_msg_id)
    body = _post_json("/internal/send", payload)
    if body is None:
        return False, None
    try:
        return True, int(str(body.get("msg_id") or ""))
    except ValueError:
        logger.warning("自建 IM 发送成功但响应缺 msg_id: %s", body)
        return True, None


def send_text(from_identifier: str, to_identifier: str, text: str,
              client_msg_id: str | None = None) -> bool:
    """发送文本消息(手测/联调用)。

    参数说明:
        from_identifier: 发送方 IM 账号。
        to_identifier: 接收方 IM 账号。
        text: 文本内容。

    返回参数:
        发送成功返回 ``True``;失败返回 ``False``。

    使用示例:
        ``self.assertTrue(self_client.send_text("u9", "u7", "hi"))``

    备注信息:
        只要成败的那条路径:``send_text_with_id`` 的「丢掉 id」版本,请求、报文与失败口径
        完全一致(2xx 即成功)。需要消息 id 时用 ``send_text_with_id``,别在这个签名上加
        第二个返回值 —— ``im/client.py``、``im/management/commands/im_send.py`` 与既有用例
        都按 ``bool`` 用它。
    """
    return send_text_with_id(from_identifier, to_identifier, text,
                             client_msg_id=client_msg_id)[0]


def send_typing(from_identifier: str, to_identifier: str) -> bool:
    """替某个账号向对端打一次「正在输入」。

    参数说明:
        from_identifier: 正在打字的账号(对端看到的「正在输入」就是它)。
        to_identifier: 收帧的账号,即会话对端。

    返回参数:
        2xx 返回 ``True``;网络/HTTP 错误返回 ``False``。

    使用示例:
        ``self_client.send_typing("u7", "u9")``(见 ``im/tasks.py`` 的 ``typing_now``)

    备注信息:
        语义等于 WS 上行 ``typing`` 帧:只推对端,**不落库、不进未读、没有 id、不回 ack**,
        对端离线时 imserver 仍回 200 —— 这是可丢信号,失败不重试。
        服务端进程(bot)没有 WS 连接,所以走这条内部接口,见 ``docs/ops/imserver.md`` §22。
    """
    return _post("/internal/typing",
                 {"from": _uid(from_identifier), "to": _uid(to_identifier)})


def mark_read(owner_identifier: str, peer_identifier: str, seq: int = 0) -> int | None:
    """替某个账号把「读到哪」推到指定会话序号。

    参数说明:
        owner_identifier: 替谁标已读的账号。
        peer_identifier: 会话对端账号。
        seq: 读到的会话内序号;``0`` 表示「读到该会话最新」,与 WS 上行 ``read`` 帧同口径。

    返回参数:
        imserver 落库后的真实 ``read_seq``;会话不存在或调用失败返回 ``None``。

    使用示例:
        ``read_seq = self_client.mark_read("u9", "u7")``(见 ``im/tasks.py`` 的 ``mark_read_now``)

    备注信息:
        回的是**库里回读的真实值**而不是请求里的 ``seq``:乱序或重复调用时若回显请求值,
        会把对端已经亮起的「已读」推回去(假已读)。``None`` 同时涵盖「会话不存在」
        与「网络失败」两种情形 —— 对外永不抛异常,调用方按可丢信号处理。
    """
    body = _post_json("/internal/read",
                      {"uid": _uid(owner_identifier), "peer": _uid(peer_identifier),
                       "seq": int(seq)})
    if not isinstance(body, dict):
        return None
    value = body.get("read_seq")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def black_list_add(owner_identifier: str, other_identifier: str) -> bool:
    """加入 IM 黑名单。

    参数说明:
        owner_identifier: 发起拉黑的一方 IM 账号。
        other_identifier: 被拉黑的一方 IM 账号。

    返回参数:
        加入成功返回 ``True``;失败返回 ``False``。
    """
    return _post("/internal/blacklist",
                 {"owner": _uid(owner_identifier), "peer": _uid(other_identifier),
                  "action": "add"})


def black_list_delete(owner_identifier: str, other_identifier: str) -> bool:
    """移出 IM 黑名单。

    参数说明:
        owner_identifier: 解除拉黑的一方 IM 账号。
        other_identifier: 被移出黑名单的一方 IM 账号。

    返回参数:
        移出成功返回 ``True``;失败返回 ``False``。
    """
    return _post("/internal/blacklist",
                 {"owner": _uid(owner_identifier), "peer": _uid(other_identifier),
                  "action": "remove"})


def blacklist_list(identifier: str, cursor: int = 0, limit: int = 0) -> tuple[list[int], int] | None:
    """列举「谁把某账号拉黑了」的一页(只读,关系对账用)。

    参数说明:
        identifier: 被拉黑的账号(``u{id}``)。
        cursor: keyset 游标 —— 上一页最后一个发起方 id,第一页传 ``0``。
        limit: 本页最多几条;``0`` 表示用 imserver 的缺省值(500,上限 2000)。

    返回参数:
        ``(本页拉黑发起方 id 升序列表, next_cursor)``;``next_cursor`` 为 ``0`` 表示没有下一页;
        调用失败返回 ``None``。

    使用示例:
        ``page = self_client.blacklist_list(user.im_user_id, cursor=0, limit=500)``
        (见 ``im/reconcile.py``)

    备注信息:
        方向是**谁把 uid 拉黑了**(拉黑发起方 = owner,被拉黑方 = peer),也就是 imserver
        发送判定用的那一个方向;取「uid 拉黑了谁」是另一个方向,对账会比错集合。
        失败必须回 ``None`` 而不是空列表:对账按差集行动,把失败当成「IM 侧什么都没有」
        会让补缺把所有关系重推一遍。对外永不抛异常的口径与其余内部 API 一致。
    """
    body = _post_json("/internal/blacklist_list",
                      {"uid": _uid(identifier), "cursor": int(cursor), "limit": int(limit)})
    return _parse_peer_page(body, "owners")


def kick_user(identifier: str, block: bool = False,
              client_type: str | None = None,
              version: int | None = None,
              reason: str | None = None) -> bool:
    """踢下线;``block=True`` 同时写入封禁键,``version`` 给定时顺带撤销旧令牌。

    请求体里的 ``client_type`` 只在按端踢时出现:不带它 = **踢全部端**
    (封禁 / 注销的语义),带上就只踢该端(同类端顶号)。

    参数说明:
        identifier: 目标 IM 账号,如 ``u9``。
        block: 是否同时写入封禁键。
        client_type: ``app`` / ``web``;``None`` 表示踢全部端。
        version: 可选的撤销边界。给定时 imserver **先**把它单调写进
            ``im_device_session``、再断连接,旧令牌随即 40101;``None`` 表示只断连接、
            不碰版本(封禁 / 注销走这个语义)。
        reason: 可选的 kicked 帧下线原因,取值只有 ``multi_device`` / ``banned`` /
            ``deleted`` / ``revoked`` 四个(imserver 对其它值回 422)。``None`` 表示
            沿用 imserver 的缺省推导(有 ``client_type`` → ``multi_device``,无 → ``banned``)。

    返回参数:
        成功返回 ``True``;网络/HTTP 错误返回 ``False``。

    使用示例:
        ``kick_user(user.im_user_id, client_type=client_type, version=version)``
        (见 ``im/tasks.py`` 的 ``kick_device``);
        ``kick_user(user.im_user_id, client_type=client_type, version=version,
        reason="revoked")``(见 ``im/tasks.py`` 的 ``kick_all_devices``)

    备注信息:
        封禁与注销走 ``block=True`` + ``client_type=None``(踢全部端);同类端顶号只传
        ``client_type``,另一端的在线会话必须留着。
        只有下线撤销(``im/tasks.py`` 的 ``kick_device`` / ``kick_all_devices``)带
        ``version``,用来关掉「连接被踢、旧令牌还能重连」的窗口,见
        ``docs/superpowers/archive/specs/2026-12-11-im-session-revocation-design.md`` §1。
        ``reason`` 只在「用户自己退出所有设备」时传 ``revoked``(#789):那条路径以前复用
        ``banned``,客户端会把它报成「账号已被封禁」。封禁 / 注销**不要**传它,让 imserver
        按老规则产出 ``banned`` / ``deleted``,旧的运营语义才不会变。
        不带 ``version`` / ``reason`` 时请求体与加这两个参数之前逐字一致:未知键在旧
        imserver 上按 ``body.value`` 的取法被忽略,滚动升级期间新旧调用方可以并存。
    """
    body = {"uid": _uid(identifier), "block": block}
    if client_type is not None:
        body["client_type"] = client_type
    if version is not None:
        body["version"] = int(version)
    if reason is not None:
        body["reason"] = reason
    return _post("/internal/kick", body)


def set_session_version(identifier: str, version: int,
                        client_type: str = "app") -> bool:
    """把账号在某一端上的会话版本同步给自建 IM。

    imserver 在 WS 鉴权时比对 token 里的 ``sv``;不一致即拒绝旧 token(H3)。

    参数说明:
        identifier: IM 账号,如 ``u9``。
        version: 该端当前的会话版本。
        client_type: ``app`` 或 ``web``;imserver 按 ``(uid, ct)`` 落库。

    返回参数:
        同步成功返回 ``True``;网络/HTTP 错误返回 ``False``。

    使用示例:
        ``set_session_version(user.im_user_id, version, client_type=client_type)``(见 ``im/views.py`` 的 ``user_sig``)

    备注信息:
        必须在签发 token **之前**同步成功:否则新 token 带的是 imserver 还没见过的版本,
        连接会被自己拒绝,调用方因此按 fail-closed 处理(失败返回 503)。
    """
    return _post("/internal/session_version",
                 {"uid": _uid(identifier), "version": int(version),
                  "client_type": client_type})


def pair_add(user_a_identifier: str, user_b_identifier: str) -> bool:
    """建立聊天权限(配对成功)。

    参数说明:
        user_a_identifier: 一方 IM 账号。
        user_b_identifier: 另一方 IM 账号。

    返回参数:
        同步成功返回 ``True``;失败返回 ``False``。

    使用示例:
        ``self_client.pair_add(identifier_a, identifier_b)``(见 ``im/client.py`` 的 ``pair_add``)

    备注信息:
        配对成功后调用;失败由调用方的重试策略处理。
    """
    return _post("/internal/pair", {"a": _uid(user_a_identifier),
                                    "b": _uid(user_b_identifier), "action": "add"})


def pair_remove(user_a_identifier: str, user_b_identifier: str) -> bool:
    """移除聊天权限(解除配对/拉黑)。

    参数说明:
        user_a_identifier: 一方 IM 账号。
        user_b_identifier: 另一方 IM 账号。

    返回参数:
        同步成功返回 ``True``;失败返回 ``False``。

    使用示例:
        ``self_client.pair_remove(identifier_a, identifier_b)``(见 ``im/client.py`` 的 ``pair_remove``)

    备注信息:
        解除配对或拉黑时调用;失败由调用方的重试策略处理。
    """
    return _post("/internal/pair", {"a": _uid(user_a_identifier),
                                    "b": _uid(user_b_identifier), "action": "remove"})


def pair_list(identifier: str, cursor: int = 0, limit: int = 0) -> tuple[list[int], int] | None:
    """列举某账号在 IM 侧的配对对手一页(只读,关系对账用)。

    参数说明:
        identifier: 要列举的账号(``u{id}``)。
        cursor: keyset 游标 —— 上一页最后一个对手 id,第一页传 ``0``。
        limit: 本页最多几条;``0`` 表示用 imserver 的缺省值(500,上限 2000)。

    返回参数:
        ``(本页对手 id 升序列表, next_cursor)``;``next_cursor`` 为 ``0`` 表示没有下一页;
        调用失败返回 ``None``。

    使用示例:
        ``page = self_client.pair_list(user.im_user_id, cursor=0, limit=500)``
        (见 ``im/reconcile.py``)

    备注信息:
        ``im_pair`` 只存 (小, 大) 有序对,所以某账号可能落在任意一侧,imserver 两段都查,
        返回的是**对手** id,不含方向。失败回 ``None`` 的理由同 ``blacklist_list``。
    """
    body = _post_json("/internal/pair_list",
                      {"uid": _uid(identifier), "cursor": int(cursor), "limit": int(limit)})
    return _parse_peer_page(body, "peers")


def unblock_user(identifier: str) -> bool:
    """清除封禁键。

    参数说明:
        identifier: 被解除封禁的 IM 账号。

    返回参数:
        清除成功返回 ``True``;失败返回 ``False``。
    """
    return _post("/internal/unblock", {"uid": _uid(identifier)})


def delete_account(identifier: str) -> bool:
    """删除该账号的全部 IM 数据。

    参数说明:
        identifier: 待删除的 IM 账号。

    返回参数:
        删除成功返回 ``True``;失败返回 ``False``。
    """
    return _post("/internal/delete_account", {"uid": _uid(identifier)})


def send_ban_lifted(to_identifier: str) -> bool:
    """解封通知:先发灰条,再清封禁键。

    参数说明:
        to_identifier: 被解封用户的 IM 账号。

    返回参数:
        灰条发送与封禁键清除都成功返回 ``True``;任一失败返回 ``False``。
    """
    sent = send_custom_elem(SYSTEM_NOTICE_IDENTIFIER, to_identifier,
                            {"type": "ban_lifted"}, BAN_LIFTED_TEXT)
    return unblock_user(to_identifier) and sent
