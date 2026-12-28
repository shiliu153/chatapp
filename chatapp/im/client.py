"""IM 管理端客户端(唯一后端 = 自建 imserver)。

设计要点:
    1. **业务函数对外永不抛异常**:失败只记日志并返回 ``False``。IM 抖动不应该拖垮
       主流程;把 ``False`` 转成异常、交给 Celery 重试是 ``im/tasks.py`` 的职责;
    2. **这一层只剩「语义与文案」**:消息类型、灰条文案、系统通知身份在这里,
       真正的传输由 ``im/self_client.py`` 用 HMAC 内部 API 完成;
    3. 腾讯云 IM 分支已于 2026-11-08 删除(backlog D-4):不再有 ``IM_BACKEND`` 开关、
       不再有灰度名单,也没有「切回腾讯」的回退路径 —— IM 出问题回退 imserver 镜像。

关联文档:
    - 踩坑记录:docs/pitfalls/im.md
    - 内部 API 契约:docs/ops/imserver.md
"""

import logging

from . import self_client

logger = logging.getLogger(__name__)

MATCH_NOTICE_TEXT = "你们已互相喜欢,开始聊天吧"

SYSTEM_NOTICE_IDENTIFIER = "system_notice"
SYSTEM_NOTICE_NICK = "系统通知"

BAN_REASON_FALLBACK = "违反社区规范"
BAN_LIFTED_TEXT = "您的账号限制已解除,所有功能已恢复。请遵守社区规范。"
REPORT_HANDLED_TEXT = "您提交的举报已处理,感谢您对社区安全的支持。"
POST_COMMENTED_TEMPLATE = "{nickname} 评论了你的动态:{snippet}"
POST_REPLIED_TEMPLATE = "{nickname} 回复了你:{snippet}"


def _ban_notice_text(level: str, reason: str) -> str:
    """生成封禁/限制说明的正文文案。

    参数说明:
        level: ``heavy`` 为全域封禁,其余按轻度限制处理。
        reason: 封禁原因;为空时用 ``BAN_REASON_FALLBACK``。

    返回参数:
        面向用户的中文说明。

    使用示例:
        ``_ban_notice_text(level, reason)``(见本模块 ``send_ban_notice``)

    备注信息:
        两种口径:``heavy`` 告知全部功能暂停,其余告知只限制滑卡;结果作为自定义消息的
        ``desc`` 发出。
    """
    reason = reason or BAN_REASON_FALLBACK
    if level == "heavy":
        return (f"您的账号因「{reason}」已被封禁。"
                "封禁期间所有功能暂停使用,如有疑问请联系客服。")
    return (f"您的账号因「{reason}」被限制。"
            "限制期间无法使用滑卡功能,聊天、资料等其他功能不受影响。如有疑问请联系客服。")


def import_account(identifier: str, nickname: str = "") -> bool:
    """导入(创建)一个 IM 账号。

    参数说明:
        identifier: IM 账号(即 ``u{user_id}``)。
        nickname: 初始昵称,可为空串。

    返回参数:
        建号成功(或账号已存在)返回 ``True``,失败返回 ``False``。

    使用示例:
        ``im_client.import_account(user.im_user_id)``(见 ``im/tasks.py`` 的 ``import_account``)

    备注信息:
        历史语义来自 ``account_import``;自建后端没有独立的「导入」概念,统一走幂等的
        ``ensure_account``(已存在不动它,不存在才建)。失败只记日志,不抛异常 ——
        把 ``False`` 转成异常交给 Celery 重试是 ``im/tasks.py`` 的职责。
    """
    return self_client.ensure_account(identifier, nickname)


def ensure_account(identifier: str, nickname: str = "") -> bool:
    """幂等建号:已存在就**不动它**,不存在才创建。

    参数说明:
        identifier: IM 账号。
        nickname: 仅在需要新建账号时使用的初始昵称。

    返回参数:
        账号已存在或新建成功返回 ``True``;失败返回 ``False``。

    使用示例:
        ``ensure_account(user.im_user_id, nickname)``(见 ``im/views.py`` 的 ``user_sig``)

    备注信息:
        签发 IM 签名前的建号走这里,每次签发调**一次**、带昵称,失败不阻断签发、
        下次调用再试(不记任何状态);``im_setup_system_account`` 命令也用它创建
        「系统通知」账号。失败只记日志。

        **幂等语义是「已存在就不动它」**:账号行已在时这个调用是空操作,``nickname``
        只在**新建**那一行时写入,不会覆盖已经同步好的昵称/头像。这是刻意保留的语义
        (2026-10-12 踩过坑):

        - 若改成「每次都用传入值覆盖昵称/头像」,签发会把 ``set_profile_nick`` /
          ``set_profile_avatar`` 刚同步好的资料清成空串,会话列表退化成显示 ``u<id>``,
          见 ``docs/pitfalls/web.md`` 第 11 条;
        - 真要改资料请走 :func:`set_profile_nick` / :func:`set_profile_avatar`,
          不要在这里「顺手」加覆盖写。
    """
    return self_client.ensure_account(identifier, nickname)


def send_custom_elem(from_identifier: str, to_identifier: str, data: dict,
                     desc: str = "", client_msg_id: str | None = None) -> bool:
    """发送一条自定义消息(灰条、系统通知都走它)。

    参数说明:
        from_identifier: 发送方 IM 账号。
        to_identifier: 接收方 IM 账号。
        data: 自定义消息体,会被序列化成 JSON。
        desc: 消息摘要;客户端在会话列表里用它做预览文案。
        client_msg_id: 可选的**稳定**幂等 id,imserver 按 ``(from_id, client_msg_id)``
            去重,重试同一条逻辑消息只会落一行;``None`` 表示不传,每次都是新消息。

    返回参数:
        成功返回 ``True``,失败返回 ``False``。

    使用示例:
        ``send_custom_elem(options["sender"], options["receiver"], {"type": "match_notice"}, MATCH_NOTICE_TEXT)``
        (见 ``im/management/commands/im_send.py`` 的 ``Command.handle``)

    备注信息:
        本模块的灰条与系统通知文案都经它发出;失败只记日志,不抛异常。
        需要重试幂等的调用方(如配对灰条)才传 ``client_msg_id``,其余保持 ``None``,
        请求体逐字不变;合法值只许 ``[A-Za-z0-9_-]``、长度 1~64,否则 imserver 回 42201。
    """
    return self_client.send_custom_elem(from_identifier, to_identifier, data, desc,
                                        client_msg_id=client_msg_id)


def _match_notice_client_msg_id(identifier_from: str, identifier_to: str) -> str:
    """拼配对灰条的稳定幂等 id(同配对同方向恒定,两个方向天然不同)。

    参数说明:
        identifier_from: 这一条灰条方向上的发送方 IM 账号。
        identifier_to: 这一条灰条方向上的接收方 IM 账号。

    返回参数:
        形如 ``match-notice-{a}-{b}-{from}-{to}`` 的字符串;``{a}``/``{b}`` 是这一对账号
        按 id 升序排列的结果(即 ``Match.user_a_id`` / ``Match.user_b_id``),
        ``{from}``/``{to}`` 是本次方向上的发送方 / 接收方。

    使用示例:
        ``_match_notice_client_msg_id("u9", "u7")`` → ``"match-notice-7-9-9-7"``
        (见本模块 ``send_match_notice_one``)

    备注信息:
        为什么带方向:imserver 的去重键是 ``(from_id, client_msg_id)``,**不含会话**;
        同一个 ``from_id`` 拿同一个 key 发给不同的人会被判冲突回 42201,所以 ``{to}`` 必须进 key。
        为什么 ``{a}``/``{b}`` 从这两个账号现算而不是查库:``Match`` 恒按 id 升序存储,
        排序结果与 ``user_a_id``/``user_b_id`` 完全一致,省一次查询也不引入新的任务参数。
        字符集只含字母、数字与 ``-``(长度最长 45),满足 imserver ``valid_client_id`` 的
        ``[A-Za-z0-9_-]`` / 1~64 硬校验,别往里塞昵称或时间戳。
    """
    from_id = int(identifier_from.removeprefix("u"))
    to_id = int(identifier_to.removeprefix("u"))
    a_id, b_id = sorted((from_id, to_id))
    return f"match-notice-{a_id}-{b_id}-{from_id}-{to_id}"


def send_match_notice_one(identifier_from: str, identifier_to: str) -> bool:
    """按**一个方向**发一条配对灰条(渲染成会话里的居中灰条)。

    参数说明:
        identifier_from: 发送方 IM 账号。
        identifier_to: 接收方 IM 账号。

    返回参数:
        这一条发出返回 ``True``;失败返回 ``False``。

    使用示例:
        ``im_client.send_match_notice_one(a.im_user_id, b.im_user_id)``
        (见 ``im/tasks.py`` 的 ``send_match_notice_one``)

    备注信息:
        两个方向各一条灰条,两条都发才能让双方会话里都出现它;但**方向之间不聚合**:调用方
        按方向各入队一个独立任务,一条失败只重试它自己。历史实现把两次 ``/internal/send``
        放在同一个函数里、由一个任务调用,任一条失败就整任务重试,已成功的那条被重发,
        用户看到重复灰条。消息体固定为 ``{"type": "match_notice"}``,摘要固定为
        ``MATCH_NOTICE_TEXT``;失败只记日志,不抛异常。
        为什么还传 ``client_msg_id``(``match-notice-{a}-{b}-{from}-{to}``,见
        ``_match_notice_client_msg_id``):任务重试时 imserver 按
        ``(from_id, client_msg_id)`` 去重,命中已有行就回原 ``msg_id`` 且不再下行,
        于是「配对已成功但任务因别的原因重试」也不会多出一条灰条;key 带方向是因为去重键
        不含会话,同一发送方用同一个 key 发给不同的人会被判冲突。
    """
    return send_custom_elem(identifier_from, identifier_to,
                            {"type": "match_notice"}, MATCH_NOTICE_TEXT,
                            client_msg_id=_match_notice_client_msg_id(identifier_from,
                                                                      identifier_to))


def black_list_add(owner_identifier: str, other_identifier: str) -> bool:
    """把对方加入自己的 IM 黑名单(拉黑时调用)。

    参数说明:
        owner_identifier: 拉黑发起方 IM 账号。
        other_identifier: 被拉黑方 IM 账号。

    返回参数:
        成功返回 ``True``,失败返回 ``False``。

    使用示例:
        ``im_client.black_list_add(owner.im_user_id, other.im_user_id)``
        (见 ``im/tasks.py`` 的 ``sync_blacklist_now``)

    备注信息:
        只处理一个方向;「解除配对 = 双向拉黑」由 ``im/tasks.py`` 的 ``im_sync_blacklist``
        按 DB 真相对两个方向各发一次信号。失败只记日志,不抛异常。
    """
    return self_client.black_list_add(owner_identifier, other_identifier)


def black_list_delete(owner_identifier: str, other_identifier: str) -> bool:
    """把对方从自己的 IM 黑名单移除(解除拉黑时调用)。

    参数说明:
        owner_identifier: 解除拉黑的操作方 IM 账号。
        other_identifier: 被解除拉黑方 IM 账号。

    返回参数:
        成功返回 ``True``,失败返回 ``False``。

    使用示例:
        ``im_client.black_list_delete(owner.im_user_id, other.im_user_id)``
        (见 ``im/tasks.py`` 的 ``sync_blacklist_now``)

    备注信息:
        只处理一个方向;UI 侧还有双向不可见兜底。失败只记日志,不抛异常。
    """
    return self_client.black_list_delete(owner_identifier, other_identifier)


def kick_user(identifier: str, block: bool = False,
              client_type: str | None = None,
              version: int | None = None,
              reason: str | None = None) -> bool:
    """把账号的在线 IM 会话踢下线(重封禁/同类端顶号/退出所有设备)。

    参数说明:
        identifier: 目标 IM 账号。
        block: 是否同时写封禁键(重封禁时为 True)。
        client_type: ``app`` / ``web`` 时只踢该端(同类互顶);``None`` = **踢全部**
            端,封禁与注销走这个语义,不要改成按端。
        version: 可选的撤销边界(该端刚递增后的会话版本)。给定时 imserver 先单调
            写入该版本再断连接,旧令牌重连会被 40101 拒绝;``None`` = 只断连接、
            不碰版本(封禁 / 注销走这个语义)。
        reason: 可选的下线原因,进 kicked 帧给客户端出文案。只有「用户自己退出所有
            设备」传 ``revoked``;``None`` = 让 imserver 按缺省推导(有 ``client_type``
            → ``multi_device``,无 → ``banned``),封禁与注销都走这个缺省。

    返回参数:
        成功返回 ``True``,失败返回 ``False``。

    使用示例:
        ``im_client.kick_user(user.im_user_id, client_type=client_type, version=version)``
        (见 ``im/tasks.py`` 的 ``kick_device``)

    备注信息:
        ``client_type=None`` 是「踢全部端」:封禁、注销都走这个语义;
        传端则只踢该端,另一端的在线会话必须留着。失败只记日志,不抛异常。
        全端撤销不要用「``client_type=None`` + 单个 ``version``」:imserver 会把同一个
        版本写给两端,而两端的 ``DeviceSession.version`` 各自独立递增、通常并不相等,
        写高了会让那一端下次登录签出对不上的 ``sv``(自己被 40101 挡住)。所以
        ``kick_all_devices`` 按端各踢一次、各带自己的版本。
        ``reason`` 合法值只有 ``multi_device`` / ``banned`` / ``deleted`` / ``revoked``
        (imserver 对其它值回 422),别顺手把封禁 / 注销合并成 ``revoked``。
    """
    return self_client.kick_user(identifier, block, client_type, version, reason)


def set_session_version(identifier: str, version: int,
                        client_type: str = "app") -> bool:
    """把账号在某一端上的会话版本同步给 imserver。

    参数说明:
        identifier: IM 账号。
        version: 该端当前的会话版本(``accounts.DeviceSession.version``)。
        client_type: ``app`` 或 ``web``;imserver 按 ``(uid, ct)`` 落库。

    返回参数:
        同步结果;失败返回 ``False``(调用方按 fail-closed 处理)。

    使用示例:
        ``set_session_version(user.im_user_id, version, client_type=client_type)``
        (见 ``im/views.py`` 的 ``user_sig``)

    备注信息:
        版本不符的旧 token 会被 imserver 以 40101 拒绝;签名前同步失败则拒绝签发。
        失败只记日志,不抛异常。
    """
    return self_client.set_session_version(identifier, version, client_type)


def pair_add(identifier_a: str, identifier_b: str) -> bool:
    """建立聊天权限(配对成功)。

    参数说明:
        identifier_a: 一方 IM 账号。
        identifier_b: 另一方 IM 账号。

    返回参数:
        同步结果。

    使用示例:
        ``im_client.pair_add(a.im_user_id, b.im_user_id)``
        (见 ``im/tasks.py`` 的 ``sync_pair_now``)

    备注信息:
        imserver 只允许有配对关系的两人互发消息,历史配对由 ``im_sync_pairs`` 命令回填;
        失败只记日志,不抛异常。
    """
    return self_client.pair_add(identifier_a, identifier_b)


def pair_remove(identifier_a: str, identifier_b: str) -> bool:
    """移除聊天权限(解除配对/拉黑)。

    参数说明:
        identifier_a: 一方 IM 账号。
        identifier_b: 另一方 IM 账号。

    返回参数:
        同步结果。

    使用示例:
        ``im_client.pair_remove(a.im_user_id, b.im_user_id)``
        (见 ``im/tasks.py`` 的 ``sync_pair_now``)

    备注信息:
        解除配对与拉黑都会移除权限;失败只记日志,不抛异常。
    """
    return self_client.pair_remove(identifier_a, identifier_b)


def pair_list(identifier: str, cursor: int = 0, limit: int = 0) -> tuple[list[int], int] | None:
    """列举某账号在 IM 侧的配对对手(只读,``im_reconcile`` 对账用)。

    参数说明:
        identifier: 要列举的 IM 账号。
        cursor: keyset 游标 —— 上一页最后一个对手 id,第一页传 ``0``。
        limit: 本页最多几条;``0`` 表示用 imserver 的缺省值(500,上限 2000)。

    返回参数:
        ``(本页对手 id 升序列表, next_cursor)``;``next_cursor`` 为 ``0`` 表示没有下一页;
        调用失败返回 ``None``。

    使用示例:
        ``page = im_client.pair_list(user.im_user_id)``(见 ``im/reconcile.py``)

    备注信息:
        只读接口,不产生副作用;失败只记日志、返回 ``None``,不抛异常。
    """
    return self_client.pair_list(identifier, cursor, limit)


def blacklist_list(identifier: str, cursor: int = 0,
                   limit: int = 0) -> tuple[list[int], int] | None:
    """列举「谁把某账号拉黑了」(只读,``im_reconcile`` 对账用)。

    参数说明:
        identifier: 被拉黑的 IM 账号。
        cursor: keyset 游标 —— 上一页最后一个发起方 id,第一页传 ``0``。
        limit: 本页最多几条;``0`` 表示用 imserver 的缺省值(500,上限 2000)。

    返回参数:
        ``(本页拉黑发起方 id 升序列表, next_cursor)``;``next_cursor`` 为 ``0`` 表示没有下一页;
        调用失败返回 ``None``。

    使用示例:
        ``page = im_client.blacklist_list(user.im_user_id)``(见 ``im/reconcile.py``)

    备注信息:
        方向是「谁把 uid 拉黑了」,与 imserver 发送判定同向;反向(uid 拉黑了谁)是另一回事。
        只读、无副作用;失败只记日志、返回 ``None``,不抛异常。
    """
    return self_client.blacklist_list(identifier, cursor, limit)


def delete_account(identifier: str) -> bool:
    """删除 IM 账号(注销账号时调用)。

    参数说明:
        identifier: 待删除的 IM 账号。

    返回参数:
        成功返回 ``True``,失败返回 ``False``。

    使用示例:
        ``im_client.delete_account(im_user_id)``(见 ``im/tasks.py`` 的 ``delete_account``)

    备注信息:
        注销流程在用户行删除之后才调用,因此入参是取好的 IM 账号字符串而不是账号 id;
        失败只记日志,不抛异常。
    """
    return self_client.delete_account(identifier)


def send_ban_notice(to_identifier: str, level: str, reason: str) -> bool:
    """封禁说明:以「系统通知」身份发一条自定义消息(level 取 light/heavy)。

    参数说明:
        to_identifier: 被处理用户的 IM 账号。
        level: ``heavy`` 为全域封禁,其余按轻度限制处理。
        reason: 封禁原因;为空时用 ``BAN_REASON_FALLBACK``。

    返回参数:
        成功返回 ``True``,失败返回 ``False``。

    使用示例:
        ``im_client.send_ban_notice(user.im_user_id, level, reason)``
        (见 ``im/tasks.py`` 的 ``ban_notice``)

    备注信息:
        发送方固定为 ``SYSTEM_NOTICE_IDENTIFIER``,正文由 ``_ban_notice_text`` 生成;
        踢下线不由本函数负责,顺序在 ``im/tasks.py`` 的 ``ban_notice`` 里保证。
    """
    data = {"type": "ban_notice", "level": level}
    return send_custom_elem(SYSTEM_NOTICE_IDENTIFIER, to_identifier, data,
                            _ban_notice_text(level, reason))


def send_ban_lifted(to_identifier: str) -> bool:
    """解封通知:以「系统通知」身份发一条自定义消息。

    参数说明:
        to_identifier: 被解封用户的 IM 账号。

    返回参数:
        成功返回 ``True``,失败返回 ``False``。

    使用示例:
        ``im_client.send_ban_lifted(user.im_user_id)``(见 ``im/tasks.py`` 的 ``ban_lifted``)

    备注信息:
        正文固定为 ``BAN_LIFTED_TEXT``,消息体为 ``{"type": "ban_lifted"}``;失败只记日志。
    """
    return self_client.send_ban_lifted(to_identifier)


def send_report_handled(to_identifier: str) -> bool:
    """举报处理结果通知:以「系统通知」身份告知举报者(固定文案,不披露处罚细节)。

    参数说明:
        to_identifier: 举报者的 IM 账号。

    返回参数:
        成功返回 ``True``,失败返回 ``False``。

    使用示例:
        ``im_client.send_report_handled(user.im_user_id)``
        (见 ``im/tasks.py`` 的 ``report_handled``)

    备注信息:
        正文固定为 ``REPORT_HANDLED_TEXT``,不披露处罚细节;失败只记日志。
    """
    return send_custom_elem(SYSTEM_NOTICE_IDENTIFIER, to_identifier,
                            {"type": "report_handled"}, REPORT_HANDLED_TEXT)


def send_post_commented(to_identifier: str, commenter_nickname: str, snippet: str) -> bool:
    """动态被评论通知:以「系统通知」身份发给动态作者。

    参数说明:
        to_identifier: 动态作者的 IM 账号。
        commenter_nickname: 评论者昵称,用于通知正文。
        snippet: 评论内容摘要(由调用方截断)。

    返回参数:
        成功返回 ``True``,失败返回 ``False``。

    使用示例:
        ``im_client.send_post_commented(author.im_user_id, nickname, comment.text[:50])``
        (见 ``im/tasks.py`` 的 ``post_commented``)

    备注信息:
        正文按 ``POST_COMMENTED_TEMPLATE`` 渲染,消息体为 ``{"type": "post_commented"}``;
        失败只记日志,不抛异常。
    """
    desc = POST_COMMENTED_TEMPLATE.format(nickname=commenter_nickname, snippet=snippet)
    return send_custom_elem(SYSTEM_NOTICE_IDENTIFIER, to_identifier,
                            {"type": "post_commented"}, desc)


def send_post_replied(to_identifier: str, replier_nickname: str, snippet: str) -> bool:
    """被回复通知:以「系统通知」身份发给被回复者。

    参数说明:
        to_identifier: 被回复者的 IM 账号。
        replier_nickname: 回复者昵称,用于通知正文。
        snippet: 回复内容摘要(由调用方截断)。

    返回参数:
        成功返回 ``True``,失败返回 ``False``。

    使用示例:
        ``im_client.send_post_replied(comment.reply_to.im_user_id, nickname, comment.text[:50])``
        (见 ``im/tasks.py`` 的 ``post_replied``)

    备注信息:
        正文按 ``POST_REPLIED_TEMPLATE`` 渲染,消息体为 ``{"type": "post_replied"}``;
        失败只记日志,不抛异常。
    """
    desc = POST_REPLIED_TEMPLATE.format(nickname=replier_nickname, snippet=snippet)
    return send_custom_elem(SYSTEM_NOTICE_IDENTIFIER, to_identifier,
                            {"type": "post_replied"}, desc)


def send_text(from_identifier: str, to_identifier: str, text: str,
              client_msg_id: str | None = None) -> bool:
    """发一条普通文本消息;手测/联调用(业务消息都从 App 端走 WS)。

    参数说明:
        from_identifier: 发送方 IM 账号。
        to_identifier: 接收方 IM 账号。
        text: 文本内容。

    返回参数:
        成功返回 ``True``,失败返回 ``False``。

    使用示例:
        ``send_text(options["sender"], options["receiver"], text)``
        (见 ``im/management/commands/im_send.py`` 的 ``Command.handle``)

    备注信息:
        业务消息由 App 端经 WS 发送,本函数只供手测与联调;失败只记日志,不抛异常。
    """
    if client_msg_id is None:
        return self_client.send_text(from_identifier, to_identifier, text)
    return self_client.send_text(from_identifier, to_identifier, text,
                                 client_msg_id=client_msg_id)


def send_text_with_id(from_identifier: str, to_identifier: str,
                      text: str, client_msg_id: str | None = None) -> tuple[bool, int | None]:
    """发一条普通文本消息,并把 imserver 的消息 id 一起带回来(bot 回复回填用)。

    参数说明:
        from_identifier: 发送方 IM 账号。
        to_identifier: 接收方 IM 账号。
        text: 文本内容。

    返回参数:
        ``(是否发出, 消息 id)``;``(True, None)`` 表示发出去了但没拿到 id。

    使用示例:
        ``ok, msg_id = send_text_with_id("u9", "u7", "我在")``
        (见 ``im/tasks.py`` 的 ``send_text_to_user_now_with_id``)

    备注信息:
        语义层只做转调,id 来自**这一次**发送的响应 —— 调用方不许为了拿 id 再发一次。
        ``BotTurn.bot_msg_id`` 要落的是 imserver 那条消息的主键,所以这条路径与
        ``send_text`` 是同一份报文,只是多带一个返回值;失败仍只记日志、不抛异常。
    """
    if client_msg_id is None:
        return self_client.send_text_with_id(from_identifier, to_identifier, text)
    return self_client.send_text_with_id(from_identifier, to_identifier, text,
                                         client_msg_id=client_msg_id)


def set_profile_nick(identifier: str, nickname: str) -> bool:
    """把昵称同步到 IM 资料(会话列表 showName 的来源,名字降级兜底的根)。

    参数说明:
        identifier: IM 账号。
        nickname: 要写入的昵称。

    返回参数:
        成功返回 ``True``,失败返回 ``False``。

    使用示例:
        ``im_client.set_profile_nick(user.im_user_id, profile.nickname)``
        (见 ``im/tasks.py`` 的 ``sync_profile``)

    备注信息:
        全量回填用 ``python manage.py im_sync_nicknames``;失败只记日志,不抛异常。
    """
    return self_client.set_profile_nick(identifier, nickname)


def set_profile_avatar(identifier: str, avatar_url: str) -> bool:
    """把头像同步到 IM 资料(会话列表/消息页头像取自 IM 的资料)。

    参数说明:
        identifier: IM 账号。
        avatar_url: 头像的绝对 URL。

    返回参数:
        成功返回 ``True``,失败返回 ``False``。

    使用示例:
        ``im_client.set_profile_avatar(user.im_user_id, url)``(见 ``im/tasks.py`` 的 ``sync_profile``)

    备注信息:
        URL 由调用方用 ``MEDIA_BASE_URL`` 拼成绝对值;失败只记日志,不抛异常。
    """
    return self_client.set_profile_avatar(identifier, avatar_url)
