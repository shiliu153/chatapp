"""他人可见性判断:资料卡、关注与按作者看动态共用同一份「用户不存在」口径。

设计要点:
    1. 三种情况统一按「用户不存在」处理:与我双向拉黑(任一方向)、账号不存在、对方处于
       重封禁状态(轻封禁仍可见,还能聊天),不泄漏账号是否存在;
    2. 单独成模块而不放进 ``users/services.py``:本模块要 import DRF 的异常类,而
       ``users.services`` 会在启动期被 ``moderation.permissions`` 导入,把 DRF 放进
       ``users.services`` 会形成导入环(DRF 读配置 → permissions → users.services)。
"""

from rest_framework.exceptions import NotFound

from moderation.services import exclude_blocked

from .models import Profile, ProfileStatus


def visible_profile_or_404(viewer, user_id: int):
    """按「他人可见」口径取目标用户与资料,不可见时一律 404(不泄漏存在性)。

    参数说明:
        viewer: 当前浏览者。
        user_id: 目标账号 id。

    返回参数:
        ``(target_user, profile)`` 元组。

    使用示例:
        ``target, profile = visible_profile_or_404(request.user, user_id)``(见 ``users/views.py`` 的
        ``public_profile``);``visible_profile_or_404(request.user, user_id)``(见 ``feed/views.py``
        的 ``user_posts``)

    备注信息:
        资料卡、关注与「按作者看动态」共用这一处判断,避免三份口径各自漂移。
        可见性过滤(双向拉黑用 ``NOT EXISTS``、重封禁用排除子查询)与资料/账号取数
        合并成**一条** SQL,不再先查拉黑名单、再分别查 User/Profile。
        不可见时主动抛 ``NotFound``。
    """
    profile = (Profile.objects
               .filter(user_id=user_id)
               .exclude(status=ProfileStatus.BANNED_HEAVY)
               .select_related("user"))
    profile = exclude_blocked(profile, viewer, "user_id").first()
    if profile is None:
        raise NotFound("用户不存在")
    return profile.user, profile
