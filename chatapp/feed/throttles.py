"""广场接口的限流:发布动态、发表评论、举报动态、关注、点赞列表、收藏与我的收藏。

设计要点:
    读写共用一个视图时(GET/POST 同路径),限流只应作用于写操作 ——
    因此 ``allow_request`` 里对非 POST 直接放行,看列表不受额度影响。
    关注接口的 POST/DELETE **都是写**,共用同一个额度(关注又取消地刷也会被压住);
    收藏同理(POST/DELETE 共用 ``post_favorite`` 一个额度)。
"""

from rest_framework.throttling import SimpleRateThrottle

from config.throttling import UserScopedThrottle


class FollowThrottle(UserScopedThrottle):
    """按用户限流关注/取消关注;额度见 ``settings.DEFAULT_THROTTLE_RATES["follow"]``。"""

    scope = "follow"


class PostLikeThrottle(UserScopedThrottle):
    """按用户限流点赞/取消点赞;额度见 ``settings.DEFAULT_THROTTLE_RATES["post_like"]``。"""

    scope = "post_like"


class PostCreateThrottle(SimpleRateThrottle):
    """按用户限流发布动态;额度在 settings.DEFAULT_THROTTLE_RATES["post_create"]。"""

    scope = "post_create"

    def get_cache_key(self, request, view):
        """按用户 id 生成限流缓存键。

        参数说明:
            request: 当前请求。
            view: 当前视图;DRF 接口要求,此处未使用。

        返回参数:
            该用户在 ``post_create`` 作用域下的缓存键。

        使用示例:
            ``self.client.post(self.URL, {"text": "只发文字"}, format="multipart")``(见 ``feed/tests.py`` 的 ``PostCreateTests``)

        备注信息:
            键里的 ``ident`` 恒为 ``request.user.id``;未登录请求在权限检查阶段就返回 401,
            不会走到本方法。额度读 ``settings.DEFAULT_THROTTLE_RATES["post_create"]``。
        """
        return self.cache_format % {"scope": self.scope, "ident": request.user.id}

    def allow_request(self, request, view):
        """只对 POST 计数,读列表不限流。

        参数说明:
            request: 当前请求。
            view: 当前视图。

        返回参数:
            非 POST 时恒为 ``True``,否则走父类的额度判定。

        使用示例:
            ``self.client.get("/api/v1/posts")``(见 ``feed/tests.py`` 的 ``FeedFlowTests``)

        备注信息:
            GET 与 POST 共用 ``/api/v1/posts`` 一个视图,看列表不应消耗发布额度;
            超限时由父类返回 ``False``,接口按 DRF 口径回 429。
        """
        if request.method != "POST":
            return True
        return super().allow_request(request, view)


class PostCommentThrottle(SimpleRateThrottle):
    """按用户限流发评论;只限 POST(看评论列表不限)。"""

    scope = "post_comment"

    def get_cache_key(self, request, view):
        """按用户 id 生成限流缓存键。

        参数说明:
            request: 当前请求。
            view: 当前视图;DRF 接口要求,此处未使用。

        返回参数:
            该用户在 ``post_comment`` 作用域下的缓存键。

        使用示例:
            ``self.client.post(f"/api/v1/posts/{self.post.id}/comments", {"text": "好漂亮"}, format="json")``(见 ``feed/tests.py`` 的 ``PostCommentTests``)

        备注信息:
            键里的 ``ident`` 恒为 ``request.user.id``;未登录请求在权限检查阶段就返回 401,
            不会走到本方法。额度读 ``settings.DEFAULT_THROTTLE_RATES["post_comment"]``。
        """
        return self.cache_format % {"scope": self.scope, "ident": request.user.id}

    def allow_request(self, request, view):
        """只对 POST 计数,读评论不限流。

        参数说明:
            request: 当前请求。
            view: 当前视图。

        返回参数:
            非 POST 时恒为 ``True``,否则走父类的额度判定。

        使用示例:
            ``self.client.get(f"/api/v1/posts/{self.post.id}/comments")``(见 ``feed/tests.py`` 的 ``PostCommentTests``)

        备注信息:
            GET 与 POST 共用 ``/api/v1/posts/{post_id}/comments`` 一个视图,看评论列表不应
            消耗发表额度;超限时由父类返回 ``False``,接口按 DRF 口径回 429。
        """
        if request.method != "POST":
            return True
        return super().allow_request(request, view)


class PostReportThrottle(SimpleRateThrottle):
    """按用户限流举报动态;额度在 settings.DEFAULT_THROTTLE_RATES["post_report"]。"""

    scope = "post_report"

    def get_cache_key(self, request, view):
        """按用户 id 生成限流缓存键。

        参数说明:
            request: 当前请求。
            view: 当前视图;DRF 接口要求,此处未使用。

        返回参数:
            该用户在 ``post_report`` 作用域下的缓存键。

        使用示例:
            ``self.client.post(self.url, {"type": "porn", "detail": "色情图"}, format="json")``(见 ``feed/tests.py`` 的 ``PostReportTests``)

        备注信息:
            键里的 ``ident`` 恒为 ``request.user.id``;未登录请求在权限检查阶段就返回 401,
            不会走到本方法。额度读 ``settings.DEFAULT_THROTTLE_RATES["post_report"]``。
            限流在视图执行前计数,因此幂等命中已有举报(返回 200)的那次请求同样计一次。
        """
        return self.cache_format % {"scope": self.scope, "ident": request.user.id}


class FollowingReadThrottle(UserScopedThrottle):
    """按用户限流关注流;额度见 ``settings.DEFAULT_THROTTLE_RATES["following_read"]``。

    关注流每次请求要跑三段 SQL(总行数 ``COUNT``、当页 id、当页聚合),
    因此按用户限流,防止刷流放大查询成本。
    """

    scope = "following_read"


class CommentRepliesThrottle(UserScopedThrottle):
    """按用户限流回复列表;额度见 ``settings.DEFAULT_THROTTLE_RATES["comment_replies"]``。

    回复列表不是「一页一条 SQL」:可见性过滤会带上拉黑/封禁子查询,
    且展开楼中楼时客户端会连续请求多条顶级评论,额度比关注流略宽。
    """

    scope = "comment_replies"


class PostLikesReadThrottle(UserScopedThrottle):
    """按用户限流点赞列表;额度见 ``settings.DEFAULT_THROTTLE_RATES["post_likes_read"]``。

    点赞列表每页要跑「可见总数 COUNT + 当页点赞行 + 头像预取」三条 SQL,
    且每次点击点赞数都会请求一次,额度与关注流同档(120 次/小时)。
    """

    scope = "post_likes_read"


class FollowingUsersReadThrottle(UserScopedThrottle):
    """按用户限流「我关注的人」;额度见 ``settings.DEFAULT_THROTTLE_RATES["following_users_read"]``。

    与点赞列表同为「可见总数 COUNT + 当页行 + 头像预取」的列表读接口,
    正常使用频率低,额度取 120 次/小时(与点赞列表 / 我的收藏同档)。
    """

    scope = "following_users_read"


class PostFavoriteThrottle(UserScopedThrottle):
    """按用户限流收藏/取消收藏;额度见 ``settings.DEFAULT_THROTTLE_RATES["post_favorite"]``。

    POST 与 DELETE **都是写**,共用同一个额度(收藏又取消地刷同样会被压住),
    与关注接口同口径。额度比点赞宽松:收藏是私密书签,正常使用会成串点。
    """

    scope = "post_favorite"


class FavoritesReadThrottle(UserScopedThrottle):
    """按用户限流「我的收藏」;额度见 ``settings.DEFAULT_THROTTLE_RATES["favorites_read"]``。

    我的收藏是两段式取数(可见帖子集 + 收藏行游标 + 当页聚合),成本与关注流同级。
    """

    scope = "favorites_read"

