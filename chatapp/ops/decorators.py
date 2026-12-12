"""审核台的访问控制装饰器。

设计要点:
    审核台不走 DRF 权限体系,而是用装饰器逐个视图保护:
    未登录跳登录页(带 ``next`` 回跳),已登录但非 ``is_staff`` 直接 403。

    ``staff_required`` 是**粗粒度**那道门(运营台整体准入);按职责分离的页面用
    ``staff_permission``:语义是「``is_staff`` **且**拥有这个 Django 权限点」。
    两者互不蕴含 —— 能登录运营台不等于能改模型出站地址,也不等于能读用户的长期记忆。

    拒绝同样留痕:``staff_permission`` 在 403 的同时写一行审计(``ops.audit`` 这条 logger),
    记下操作人、缺哪个权限、路径与原因 —— 「谁试过但被挡」和「谁做成了」是同一条链上的两件事。
"""

import logging
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.http import HttpResponseForbidden
from django.urls import reverse

logger = logging.getLogger("ops.audit")


def _audit_permission(request, perm: str, result: str, reason: str = "") -> None:
    """写一行运营授权审计(通过 / 拒绝都走这里)。

    参数说明:
        request: Django 请求对象(取操作人、路由名、路径与来源 IP)。
        perm: 判定用的权限点,形如 ``bot.manage_model``。
        result: ``granted`` / ``denied``。
        reason: 拒绝原因短码(``anonymous`` / ``not-staff`` / ``missing-permission``),
            通过时留空。

    返回参数:
        无返回值。

    使用示例:
        ``_audit_permission(request, "bot.manage_model", "denied", "missing-permission")``
        (见本模块 ``staff_permission``)

    备注信息:
        不落库(运营台没有独立审计表),靠结构化日志;字段与 ``bot/ops_views.py`` 的
        ``_audit`` 对齐,这样「拒绝」与「办成」能在同一条日志流里按 operator 对照。
    """
    level = logging.INFO if result == "granted" else logging.WARNING
    logger.log(
        level,
        "运营授权 result=%s operator=%s perm=%s reason=%s view=%s path=%s ip=%s",
        result,
        getattr(request.user, "pk", None),
        perm,
        reason or "-",
        getattr(getattr(request, "resolver_match", None), "view_name", "") or "-",
        getattr(request, "path", "") or "-",
        request.META.get("REMOTE_ADDR", "") or "-",
    )


def staff_permission(perm: str):
    """要求当前用户是已登录的 ``is_staff`` **且**拥有权限点 ``perm``。

    参数说明:
        perm: Django 权限字符串,形如 ``"bot.manage_model"``(app_label.codename)。

    返回参数:
        装饰器函数;被装饰视图在权限不足时返回 403(不进入视图体)。

    使用示例:
        ``@staff_permission("bot.manage_model")`` 装饰 ``bot/ops_views.py`` 的
        ``bot_model_save`` / ``bot_model_toggle`` / ``bot_model_default`` /
        ``bot_model_test``;``@staff_permission("bot.view_memory")`` 装饰记忆三个视图。

    备注信息:
        - 未登录:跳登录页(与 ``staff_required`` 一致),审计记 ``anonymous``;
        - 已登录但非 ``is_staff``:403 + 审计 ``not-staff``;
        - ``is_staff`` 但没有该权限:403 + 审计 ``missing-permission``;
        - 超级用户由 Django 的 ``has_perm`` 直接放行(``is_superuser`` 恒为真),所以本单上线
          不会把已有的超级运营锁在门外 —— 但**普通**运营账号需要显式授权,见 docs/ops/bot-model.md。
    """

    def decorator(view):
        """把权限判定包在原视图外。

        参数说明:
            view: 被装饰的视图函数。

        返回参数:
            包装后的视图函数。

        使用示例:
            ``return decorator(bot_model_save)``(``@staff_permission(...)`` 的展开)

        备注信息:
            判定顺序固定:登录 → ``is_staff`` → 权限点。顺序变了会让「没登录」也报 403,
            丢掉 ``next`` 回跳。
        """

        @wraps(view)
        def wrapper(request, *args, **kwargs):
            """逐层判权,全部通过后调用原视图。

            参数说明:
                request: Django 请求对象。
                *args: 透传给原视图的位置参数。
                **kwargs: 透传给原视图的关键字参数。

            返回参数:
                原视图的响应;未登录时为登录页重定向,无权限时为 403 文本。

            使用示例:
                ``return view(request, *args, **kwargs)``(本函数末尾,权限全部通过后)

            备注信息:
                403 的正文只写「缺什么权限」,不带内部路径或账号信息。
            """
            user = request.user
            if not user.is_authenticated:
                _audit_permission(request, perm, "denied", "anonymous")
                return redirect_to_login(request.get_full_path(), reverse("ops:login"))
            if not user.is_staff:
                _audit_permission(request, perm, "denied", "not-staff")
                return HttpResponseForbidden("该账号无运营权限")
            if not user.has_perm(perm):
                _audit_permission(request, perm, "denied", "missing-permission")
                return HttpResponseForbidden(f"该账号缺少权限:{perm}")
            _audit_permission(request, perm, "granted")
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


def staff_required(view):
    """要求当前用户是已登录的 ``is_staff`` 账号。

    参数说明:
        view: 被装饰的视图函数。

    返回参数:
        包装后的视图函数。

    使用示例:
        ``@staff_required`` 装饰在 ``ops/views.py`` 的 ``reports_list``、
        ``photos``、``allowlist_page`` 等视图上(路由见 ``ops/urls.py``)。

    备注信息:
        未登录跳登录页(带 ``next`` 回跳),已登录但非 ``is_staff`` 返回 403。
        需要「按职责分离」的页面改用 ``staff_permission``(本装饰器只判运营台准入)。
    """

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        """检查登录状态与运营权限后调用原视图。

        参数说明:
            request: Django 请求对象。
            *args: 透传给原视图的位置参数。
            **kwargs: 透传给原视图的关键字参数。

        返回参数:
            原视图的响应;未登录时为登录页重定向,无权限时为 403。

        使用示例:
            ``return view(request, *args, **kwargs)``(本函数末尾,权限校验通过后)。

        备注信息:
            无特殊约束。
        """
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path(), reverse("ops:login"))
        if not request.user.is_staff:
            return HttpResponseForbidden("该账号无运营权限")
        return view(request, *args, **kwargs)
    return wrapper
