"""Django admin 中的滑卡、配对与好友申请记录管理。

三个模型都只做只读性质的查看:滑卡、配对与好友申请都由业务写入,
后台不提供编辑入口,避免手工改数据破坏唯一约束、``pending_key`` 与幂等语义。
"""

from django.contrib import admin

from .models import FriendRequest, Match, Swipe


@admin.register(Swipe)
class SwipeAdmin(admin.ModelAdmin):
    """滑卡记录的后台管理。"""

    list_display = ("id", "swiper", "target", "action", "created_at")
    list_filter = ("action",)


@admin.register(Match)
class MatchAdmin(admin.ModelAdmin):
    """配对记录的后台管理。"""

    list_display = ("id", "user_a", "user_b", "created_at")


@admin.register(FriendRequest)
class FriendRequestAdmin(admin.ModelAdmin):
    """好友申请记录的后台管理(只读)。

    ``pending_key`` 不进列表:它是 ``save()`` 派生的影子列,手改会直接破坏
    「同一对只有一条待处理」;``handled_at`` 只由 ``mark()`` 写,同样不可编辑。
    """

    list_display = ("id", "from_user", "to_user", "status", "created_at", "handled_at")
    list_filter = ("status",)
