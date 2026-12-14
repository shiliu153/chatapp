"""发现与配对域的业务异常。

每个异常各带一个专属业务码(定义在 ``config/error_codes.py``),由
``config.exceptions.api_exception_handler`` 统一转成 ``{code, message, request_id}`` 信封:

    - :class:`SwipeUndoUnavailable`:撤销失败,``400`` + ``40003``;
    - :class:`SwipeLikeQuotaExceeded`:当日喜欢额度用完,``429`` + ``42904``,带 ``Retry-After``;
    - :class:`InvalidQrInvite`:邀请码无效 / 过期 / 签名不对,``400`` + ``40007``;
    - :class:`FriendRequestConflict`:这一对现在不能加,``409`` + ``40903``;
    - :class:`FriendRequestQuotaExceeded`:当日申请条数用尽,``429`` + ``42905``;
    - :class:`FriendRequestCooldown`:对方冷却期内拒绝过我,``429`` + ``42906``;
    - :class:`InvalidFriendRequest`:申请参数取值不合法(扫自己的码 / 附言违规),``422`` + ``42201``。

为什么撤销失败不复用重封禁/参数校验那套:客户端需要把「没有可撤销的那一次」
（按钮本该置灰）与「参数错了」区分开,否则只能靠中文文案做分支。
"""

from rest_framework.exceptions import APIException, Throttled

from config import error_codes


class SwipeUndoUnavailable(APIException):
    """没有可撤销的滑卡(超过 30 秒 / 已产生配对 / 本来就没有记录)。"""

    status_code = 400
    default_detail = "没有可撤销的滑卡"
    default_code = "swipe_undo_unavailable"
    detail_code = error_codes.SWIPE_UNDO_UNAVAILABLE


class SwipeLikeQuotaExceeded(Throttled):
    """当日喜欢次数已用完(``429`` + ``42904``)。

    Attributes:
        wait: 距下一个自然日(``Asia/Shanghai``)的秒数;DRF 的异常处理器见到它会给响应
            加 ``Retry-After`` 头,与 ``42901`` / ``42902`` 的处理方式一致。
    """

    default_detail = "今天的喜欢次数已用完,明天再来吧"
    detail_code = error_codes.SWIPE_LIKE_QUOTA_EXCEEDED

    def __init__(self, wait=None):
        """记录恢复所需的秒数。

        参数说明:
            wait: 距额度重置(次日 00:00)的秒数,用于 ``Retry-After``。

        返回参数:
            无返回值。

        使用示例:
            ``raise SwipeLikeQuotaExceeded(wait=ttl)``(见 ``discovery/quota.py`` 的 ``consume_like``)

        备注信息:
            ``self.wait`` 必须在 ``super().__init__()`` **之后**赋值:DRF 的 ``Throttled.__init__``
            会用自己的 ``wait`` 参数(默认 ``None``)覆写这个属性,写在前面会被清掉,响应就丢了
            ``Retry-After``。同理不走 ``wait=`` 形参 —— 那会让 DRF 在中文文案后面追加一句英文
            ``Expected available in N seconds.``,而这里等的是「到明天 0 点」,读起来更像故障而不是配额。
        """
        detail = (f"今天的喜欢次数已用完,预计 {int(wait)} 秒后恢复"
                  if wait else self.default_detail)
        super().__init__(detail=detail)
        self.wait = wait


class InvalidQrInvite(APIException):
    """邀请码无效(``400`` + ``40007``)。

    过期、签名不对、格式不认识三种情况**共用一个码与一句文案**:分开回等于告诉扫描方
    「这个 user_id 是真的,只是签名错了」。
    """

    status_code = 400
    default_detail = "二维码已失效,请让对方刷新后再扫"
    default_code = "qr_invite_invalid"
    detail_code = error_codes.QR_INVITE_INVALID


class FriendRequestConflict(APIException):
    """这一对现在不能加好友(``409`` + ``40903``):已配对 / 已有待处理申请 / 任一方拉黑。"""

    status_code = 409
    default_detail = "你们现在不能添加好友,刷新一下页面看看最新状态"
    default_code = "friend_request_conflict"
    detail_code = error_codes.FRIEND_REQUEST_CONFLICT


class FriendRequestQuotaExceeded(Throttled):
    """当日好友申请条数用尽(``429`` + ``42905``,带 ``Retry-After``)。

    Attributes:
        wait: 距下一个自然日(``Asia/Shanghai``)的秒数;DRF 的异常处理器见到它会给响应
            加 ``Retry-After`` 头,与 ``42901`` / ``42902`` / ``42904`` 的处理方式一致。
    """

    default_detail = "今天的加好友次数已用完,明天再来吧"
    detail_code = error_codes.FRIEND_REQUEST_DAILY_LIMIT

    def __init__(self, wait=None):
        """记录恢复所需的秒数。

        参数说明:
            wait: 距额度重置(次日 00:00)的秒数,用于 ``Retry-After``。

        返回参数:
            无返回值。

        使用示例:
            ``raise FriendRequestQuotaExceeded(wait=seconds)``(见 ``discovery/friend_services.py`` 的 ``create_request``)

        备注信息:
            与 ``SwipeLikeQuotaExceeded`` 同一套写法:``self.wait`` 必须在 ``super().__init__()``
            **之后**赋值(DRF 的 ``Throttled.__init__`` 会用默认 ``wait=None`` 覆写它),
            且不走 ``wait=`` 形参 —— 那会让 DRF 在中文文案后面追加一句英文。
        """
        super().__init__(detail=self.default_detail)
        self.wait = wait


class FriendRequestCooldown(Throttled):
    """对方在冷却期内拒绝过我(``429`` + ``42906``,带 ``Retry-After``)。

    Attributes:
        wait: 距冷却窗口结束的秒数(取「最近一次被拒的时间 + 冷却小时数」);
            DRF 见到它会给响应加 ``Retry-After`` 头。
    """

    default_detail = "对方刚拒绝过你的申请,过一阵再来吧"
    detail_code = error_codes.FRIEND_REQUEST_COOLDOWN

    def __init__(self, wait=None):
        """记录恢复所需的秒数。

        参数说明:
            wait: 距冷却结束的秒数,用于 ``Retry-After``。

        返回参数:
            无返回值。

        使用示例:
            ``raise FriendRequestCooldown(wait=seconds)``(见 ``discovery/friend_services.py`` 的 ``create_request``)

        备注信息:
            ``self.wait`` 同样必须在 ``super().__init__()`` 之后赋值,理由见
            ``FriendRequestQuotaExceeded``。
        """
        super().__init__(detail=self.default_detail)
        self.wait = wait


class InvalidFriendRequest(APIException):
    """申请参数取值不合法(``422`` + ``42201``):扫自己的码 / 附言含违规内容。

    复用通用的 ``42201``(``INVALID_PARAM``)而不是新造码:客户端处理完全一样 ——
    提示「这个操作不成立」,不重试。
    """

    status_code = 422
    default_detail = "这个操作不成立"
    default_code = "invalid_param"
    detail_code = error_codes.INVALID_PARAM
