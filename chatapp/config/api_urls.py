"""``/api/v1`` 的路由表:把各业务 app 的 URLconf 挂到对应前缀下。

设计要点:
    ``matches``、``presence``、``devices`` 直接挂在根前缀(即 ``/api/v1/matches``、
    ``/api/v1/presence``、``/api/v1/devices``),其余接口按 app 分组。

注意事项:
    改动本文件的路径会同时影响 ``ApiDocsCoverageTests`` 的双向比对 ——
    新增或删除接口时必须在同一次改动内同步 ``docs/api/`` 对应分册。
"""

from django.urls import include, path

from accounts.views import device_logout, devices, health, readyz
from discovery import views as discovery_views
from notifications import views as notifications_views
from users import views as users_views

urlpatterns = [
    path("health", health),
    path("readyz", readyz),
    path("auth/", include("accounts.urls")),
    path("users/", include("users.urls")),
    path("im/", include("im.urls")),
    path("app/", include("appconfig.urls")),
    path("discovery/", include("discovery.urls")),
    # 二维码好友申请(2026-12-14):解析邀请码 / 申请 / 收件箱 / 同意拒绝撤回。
    # 关系语义归 discovery,但路由按「做什么」分组(``friends/``),与 ``matches`` 同理。
    path("friends/", include("discovery.friend_urls")),
    path("", include("moderation.urls")),
    path("", include("feed.urls")),
    path("", include("feedback.urls")),
    path("", include("telemetry.urls")),
    path("push/", include("notifications.urls")),
    path("stats/", include("stats.urls")),
    # 感情 bot(P0):推荐 / 绑定 / 开关 / 状态。消息不走这里,走 IM WS。
    path("bots/", include("bot.urls")),
    path("notifications", notifications_views.notification_list),
    path("notifications/", include("notifications.notification_urls")),
    path("matches", discovery_views.match_list),
    path("matches/<int:user_id>", discovery_views.unmatch),
    path("presence", users_views.presence_status),
    path("devices", devices),
    path("devices/<str:client_type>", device_logout),
]
