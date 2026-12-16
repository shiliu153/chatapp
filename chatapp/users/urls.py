"""用户资料相关接口的路由。

本文件挂载在 ``/api/v1/users/`` 前缀下;``me`` 系列是当前用户自身资源,
``<int:user_id>`` 是他人公开资料卡,``<int:user_id>/follow`` 与 ``me/following`` 是关注关系,
``<int:user_id>/posts`` 是按作者查看公开动态
(后三者视图在 ``feed.views``:语义归 feed,路由仍挂在 users 下)。
接口契约见 docs/api/users.md 与 docs/api/feed.md。

注意事项:
    ``<int:user_id>/follow`` 与 ``<int:user_id>/posts`` 必须排在 ``<int:user_id>``
    **之前**:Django 按顺序匹配,``<int:user_id>`` 匹配不到 ``12/follow`` 这种两段路径,
    但把具体路由放前面可以避免以后有人把 ``user_id`` 改成 ``<str:...>`` 时静默吞掉子路径。
"""

from django.urls import path

from feed import views as feed_views

from . import views

urlpatterns = [
    path("me", views.me),
    # 我关注的人列表:关系语义归 feed,路由挂在 ``me`` 下(只读当前登录用户的关系)。
    path("me/following", feed_views.my_following),
    # 我的好友邀请二维码(2026-12-14):``me/qr`` 与 ``me`` 不冲突 —— Django 按整段匹配。
    path("me/qr", views.my_qr),
    path("nickname/available", views.nickname_available),
    path("me/photos", views.upload_photo),
    path("me/photos/<int:photo_id>", views.delete_photo),
    path("me/photos/<int:photo_id>/avatar", views.set_photo_avatar),
    path("me/voice", views.my_voice),
    path("me/preference", views.my_preference),
    path("tags", views.tag_list),
    path("<int:user_id>/follow", feed_views.follow_user),
    # 按作者查看公开动态(2026-12-16):路由挂在 users 下,视图与可见性口径归 feed
    path("<int:user_id>/posts", feed_views.user_posts),
    path("<int:user_id>", views.public_profile),
]
