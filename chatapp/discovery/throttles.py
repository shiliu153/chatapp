"""发现页接口的限流:滑卡、撤销滑卡、访客列表 / 人数、每日喜欢额度查询。

额度见 ``settings.DEFAULT_THROTTLE_RATES["swipe"]``(300/小时)——
正常手速远达不到,主要用于挡住脚本刷卡。撤销单独占一个 scope(``swipe_undo``):
它不该和「正常滑卡」抢同一份额度,否则划得多的人会先被撤销卡住。
额度查询单独占 ``quota``:它只读一次 Redis,不该和滑卡抢额度(第五轮 M-1)。
"""

from rest_framework.throttling import SimpleRateThrottle

from config.throttling import UserScopedThrottle


class CandidateThrottle(UserScopedThrottle):
    """按用户限流候选池;额度见 ``settings.DEFAULT_THROTTLE_RATES["candidates"]``。"""

    scope = "candidates"


class SwipeThrottle(SimpleRateThrottle):
    """按用户限流滑卡;额度在 settings.DEFAULT_THROTTLE_RATES["swipe"]。"""

    scope = "swipe"

    def get_cache_key(self, request, view):
        """按用户 id 生成限流缓存键。

        参数说明:
            request: 当前请求。
            view: 当前视图;DRF 接口要求,此处未使用。

        返回参数:
            该用户在 ``swipe`` 作用域下的缓存键。

        使用示例:
            ``self.client.post("/api/v1/discovery/swipe", {...}, format="json")``(见 ``discovery/tests.py`` 的 ``SwipeApiTests.test_throttled``)

        备注信息:
            额度按账号计而不是按 IP:同一出口 IP 下可能有多台设备,按 IP 会让正常用户互相牵连。
        """
        return self.cache_format % {"scope": self.scope, "ident": request.user.id}


class SwipeUndoThrottle(UserScopedThrottle):
    """按用户限流撤销滑卡;额度见 ``settings.DEFAULT_THROTTLE_RATES["swipe_undo"]``。

    撤销本身只删一行,但它会「让卡片复活」,配合重新滑卡可以无限刷候选池 ——
    所以单独给一份额度,挡住「撤销—重滑」循环。
    """

    scope = "swipe_undo"


class VisitsThrottle(UserScopedThrottle):
    """按用户限流访客列表;额度见 ``settings.DEFAULT_THROTTLE_RATES["visits"]``。

    ``visits`` 每次要跑 Swipe/Photo/Block 三个子查询,单账号高频调用即可持续打库(M-3)。
    """

    scope = "visits"


class VisitsCountThrottle(UserScopedThrottle):
    """按用户限流访客人数;额度见 ``settings.DEFAULT_THROTTLE_RATES["visits_count"]``。

    计数接口比列表更便宜,额度给到列表的两倍,足够入口角标刷新。
    """

    scope = "visits_count"


class QuotaThrottle(UserScopedThrottle):
    """按用户限流每日喜欢额度查询;额度见 ``settings.DEFAULT_THROTTLE_RATES["quota"]``。

    ``GET /api/v1/discovery/quota`` 只读一次 Redis,是四个新入口里最便宜的,但同属
    「新接口必须与既有读接口同档限流」这一类(第五轮 M-1);额度取 480 次/小时 ——
    与未读数角标同档,足够滑卡过程中反复刷新剩余次数。
    """

    scope = "quota"


class FriendRequestReadThrottle(UserScopedThrottle):
    """按用户限流好友申请读取(收件箱 / 发件箱 / 扫码解析);额度见 ``friend_request_read``。

    收件箱是「列表 + 入口角标」类读接口,与未读数同档(480 次/小时);
    扫码解析每次要算一次 HMAC 加一次摘要查询,但同属读路径,共用一个桶即可。
    """

    scope = "friend_request_read"


class FriendRequestWriteThrottle(UserScopedThrottle):
    """按用户限流好友申请写入(发起 / 同意 / 拒绝 / 撤回);额度见 ``friend_request_write``。

    业务本身另有日额度(``FRIEND_REQUEST_DAILY_LIMIT``)与冷却窗口兜底,
    这条按用户限流只用来挡脚本,额度取 60 次/小时。
    """

    scope = "friend_request_write"


class FriendRequestsThrottle(UserScopedThrottle):
    """``/friends/requests`` 一个入口两个动作:GET 记读额度,POST 记写额度。

    为什么需要它:``GET`` 与 ``POST`` 共用同一条路径,只能落在一个视图上
    (见 ``friend_views.friend_requests`` 的注释)。若把两个 scope 都挂上去,读接口的轮询
    会吃掉写额度 —— 收件箱一刷新就是一次请求,60 次/小时的写额度撑不住一上午。

    Attributes:
        scope: 当前请求实际使用的 scope;``allow_request`` 按方法改写后重算额度。
    """

    scope = "friend_request_read"

    def allow_request(self, request, view):
        """按请求方法选 scope 后交给基类判定。

        参数说明:
            request: 当前请求。
            view: 当前视图;DRF 接口要求,此处未使用。

        返回参数:
            未超限返回 ``True``;超限返回 ``False``(DRF 转成 429)。

        使用示例:
            ``DRF 每次限流检查时调用 throttle.allow_request(request, view)``

        备注信息:
            基类在 ``__init__`` 里按 ``self.scope`` 算好 ``num_requests`` / ``duration``,
            所以改完 scope 必须重算这两个值,否则额度仍是读接口那一档。
        """
        self.scope = ("friend_request_write" if request.method == "POST"
                      else "friend_request_read")
        self.rate = self.get_rate()
        self.num_requests, self.duration = self.parse_rate(self.rate)
        return super().allow_request(request, view)
