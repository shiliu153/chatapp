"""好友申请接口的路由(2026-12-14):二维码解析、申请、列表、同意 / 拒绝 / 撤回。

本文件挂载在 ``/api/v1/friends/`` 前缀下(见 ``config/api_urls.py``);接口契约见
docs/api/discovery.md 的「好友申请」一节。

注意事项:
    三条状态迁移接口(``accept`` / ``reject`` / ``cancel``)刻意拆成三个路径而不是一个
    ``PATCH /requests/{id}``:三者的**权限主体不同**(接收者 vs 申请人),拆开才能各自
    用最窄的查询过滤(``to_user=me`` / ``from_user=me``),不依赖视图里的分支判断。
"""

from django.urls import path

from . import friend_views

urlpatterns = [
    path("qr/resolve", friend_views.qr_resolve),
    # GET=收件箱 / 发件箱,POST=发起申请:两个动作共用同一条路径,只能落在一个视图上
    # (Django 按 URL 只解析到第一个匹配的 pattern),方法分流在视图内部。
    path("requests", friend_views.friend_requests),
    path("requests/<int:request_id>/accept", friend_views.friend_request_accept),
    path("requests/<int:request_id>/reject", friend_views.friend_request_reject),
    path("requests/<int:request_id>/cancel", friend_views.friend_request_cancel),
]
