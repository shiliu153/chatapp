"""好友申请的业务规则:关系判定、额度、冷却、建申请与状态迁移。

视图只负责解析请求与拼响应,判定集中在这里,便于单独测。

四条不变式:
    1. **状态迁移只走** ``FriendRequest.mark()``:``pending_key`` 与 ``handled_at`` 只由它维护;
    2. **同一对只有一条待处理**:应用层先查(快),并发窗口由 ``pending_key`` 唯一索引兜底;
    3. **同意即建配对**:复用 ``Match`` 与 ``services.notify_match``(灰条 + 站内通知 + 聊天权限
       全在它内部挂 ``on_commit``),本模块**不再自己发**任何 IM 副作用;
    4. **拉黑优先**:建申请与同意都先查双向拉黑,命中即 ``409`` + ``40903``。

关联文档:
    - 设计与状态机:docs/superpowers/specs/2026-12-14-nickname-unique-and-qr-friend-design.md §4.4–§4.7
    - 接口契约:docs/api/discovery.md(好友申请)
"""

import datetime
import logging

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import NotFound

from config import metrics
from feed.serializers import author_brief
from moderation.models import Block
from notifications.models import NotificationKind, NotificationTarget
from notifications.services import display_name, notify_on_commit

from .cache_keys import invalidate_candidates
from .exceptions import (FriendRequestConflict, FriendRequestCooldown,
                         FriendRequestQuotaExceeded, InvalidFriendRequest)
from .models import FriendRequest, FriendRequestStatus, Match
from .services import notify_match

logger = logging.getLogger(__name__)


def relation_of(me, other) -> str:
    """两人现在是什么关系。

    参数说明:
        me: 当前用户。
        other: 对方。

    返回参数:
        ``self`` / ``matched`` / ``pending_out``(我申请过) / ``pending_in``(他申请过我) / ``none``。

    使用示例:
        ``relation_of(request.user, target)``(见 ``discovery/friend_views.py`` 的 ``qr_resolve``)

    备注信息:
        ``matched`` 只看**有效**配对(``unmatched_at IS NULL``);解除过配对的两人
        重新扫码要走申请流程,所以这里回 ``none``。
    """
    if me.id == other.id:
        return "self"
    if Match.objects.filter(Q(unmatched_at__isnull=True),
                            **Match.pair_kwargs(me, other)).exists():
        return "matched"
    pending = FriendRequest.objects.filter(status=FriendRequestStatus.PENDING)
    if pending.filter(from_user=me, to_user=other).exists():
        return "pending_out"
    if pending.filter(from_user=other, to_user=me).exists():
        return "pending_in"
    return "none"


def blocked_either_way(me, other) -> bool:
    """两人之间是否有任一方拉黑。

    参数说明:
        me: 当前用户。
        other: 对方。

    返回参数:
        ``True`` 表示存在拉黑关系。

    使用示例:
        ``if blocked_either_way(me, target): raise FriendRequestConflict()``(见本模块 ``create_request``)

    备注信息:
        与 ``discovery/views.py::swipe`` 的口径一致(``blocked_user_ids`` 也是双向并集):
        双向都查,任一方向命中即视为不可加。这里直接查 ``Block`` 而不走 ``blocked_user_ids`` ——
        后者会把「我拉黑的所有人」全拉进 Python,只为判断一个人不值当。
    """
    return Block.objects.filter(
        Q(blocker=me, blocked=other) | Q(blocker=other, blocked=me)).exists()


def _today_start():
    """今天 0 点(用于日额度的窗口起点)。

    参数说明:
        无。

    返回参数:
        带时区的当日零点。

    使用示例:
        ``FriendRequest.objects.filter(created_at__gte=_today_start())``(见本模块 ``daily_quota_left``)

    备注信息:
        取 ``timezone.localtime()`` 再归零:额度语义是「本地时区的今天」,
        与 ``discovery/quota.py`` 的 ``swipe_like:{yyyymmdd}`` 同口径。
    """
    now = timezone.localtime()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _seconds_until_tomorrow() -> int:
    """距本地时区次日 0 点还有几秒(日额度重置的 ``Retry-After``)。

    参数说明:
        无。

    返回参数:
        秒数,至少 1。

    使用示例:
        ``raise FriendRequestQuotaExceeded(wait=_seconds_until_tomorrow())``(见本模块 ``create_request``)

    备注信息:
        与 ``_today_start`` 同一口径(本地时区),不按「滚动 24 小时」算 —— 额度本身
        就是按自然日重置的。
    """
    now = timezone.localtime()
    tomorrow = (now + datetime.timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((tomorrow - now).total_seconds()))


def daily_quota_left(me) -> int:
    """今天我还能发几条申请。

    参数说明:
        me: 当前用户。

    返回参数:
        剩余条数(可能为 0)。

    使用示例:
        ``if daily_quota_left(request.user) <= 0: raise FriendRequestQuotaExceeded()``(见本模块 ``create_request``)

    备注信息:
        按 ``created_at`` 当日起算,不做「滚动 24 小时」——额度语义是「每天能加多少人」。
        只数**我发出的**申请(含被拒 / 撤回的):额度是防骚扰闸,不是「成功数」。
    """
    limit = int(getattr(settings, "FRIEND_REQUEST_DAILY_LIMIT", 20))
    used = FriendRequest.objects.filter(from_user=me, created_at__gte=_today_start()).count()
    return max(0, limit - used)


def rejection_cooldown_left(me, target) -> int:
    """距冷却结束还有几秒(0 表示不在冷却期)。

    参数说明:
        me: 申请人。
        target: 被申请人。

    返回参数:
        剩余秒数;不在冷却期时为 ``0``。

    使用示例:
        ``left = rejection_cooldown_left(me, target)``(见本模块 ``create_request``,
        用于 ``FriendRequestCooldown(wait=left)`` 的 ``Retry-After``)

    备注信息:
        窗口取 ``settings.FRIEND_REQUEST_COOLDOWN_HOURS``(默认 24 小时),起点是**最近一次**
        被拒的 ``handled_at``;只拦「同一对」,不影响加别人。
        取 ``max(1, ...)``:还剩零点几秒时也回 1,避免 ``Retry-After: 0`` 诱导客户端立刻重试。
    """
    hours = int(getattr(settings, "FRIEND_REQUEST_COOLDOWN_HOURS", 24))
    now = timezone.now()
    since = now - datetime.timedelta(hours=hours)
    latest = (FriendRequest.objects
              .filter(from_user=me, to_user=target, status=FriendRequestStatus.REJECTED,
                      handled_at__gte=since)
              .order_by("-handled_at")
              .values_list("handled_at", flat=True)
              .first())
    if latest is None:
        return 0
    return max(1, int((latest + datetime.timedelta(hours=hours) - now).total_seconds()))


def recent_rejection(me, target) -> bool:
    """对方是否在冷却期内拒绝过我。

    参数说明:
        me: 申请人。
        target: 被申请人。

    返回参数:
        ``True`` 表示还在冷却期。

    使用示例:
        ``if recent_rejection(me, target): raise FriendRequestCooldown()``(见本模块 ``create_request``)

    备注信息:
        判定本身在 ``rejection_cooldown_left``;``create_request`` 直接用后者,好把剩余秒数
        放进 ``Retry-After``。这个布尔版本保留给「只关心是与否」的调用方与测试。
    """
    return rejection_cooldown_left(me, target) > 0


def card(user, request) -> dict:
    """把用户整理成「好友卡片」摘要(昵称 + 头像)。

    参数说明:
        user: 目标用户。
        request: 当前请求,用于把头像拼成绝对 URL。

    返回参数:
        ``{user_id, nickname, avatar_url}``。

    使用示例:
        ``card(target, request)``(见 ``discovery/friend_views.py`` 的 ``qr_resolve``)

    备注信息:
        直接复用 ``feed/serializers.py::author_brief``:头像只认第一张**已过审**照片、
        昵称取本地资料 —— 二维码解析返回的摘要与广场动态里的作者摘要因此是同一份口径,
        不另写一套取头像逻辑。
    """
    return author_brief(user, request)


def create_request(*, me, target, message: str = ""):
    """创建一条好友申请。

    参数说明:
        me: 申请人(当前用户)。
        target: 被申请人。
        message: 申请附言(已 strip、已过违禁词校验)。

    返回参数:
        新建的 ``FriendRequest``(状态 ``pending``)。

    使用示例:
        ``create_request(me=request.user, target=target, message="你好")``(见
        ``discovery/friend_views.py`` 的 ``_create_request``)

    备注信息:
        判定顺序固定:**自己 → 拉黑 → 已配对 → 重复待处理 → 冷却 → 日额度 → 写库**,
        每一层对应一个业务码(坏码在视图里先判,见 ``qr_resolve``)。
        顺序不能换:先查「已配对」再查额度,才不会被「已经是好友却被告知额度用完」误导。
        写库时用 ``IntegrityError`` 兜住并发 —— 两个请求同时通过检查时,
        ``pending_key`` 唯一索引只放行一个,另一个拿到 ``409`` 而不是 500。
    """
    if me.id == target.id:
        raise InvalidFriendRequest("不能加自己为好友")
    if blocked_either_way(me, target):
        raise FriendRequestConflict("你们之间现在不能添加好友")
    if Match.objects.filter(Q(unmatched_at__isnull=True),
                            **Match.pair_kwargs(me, target)).exists():
        raise FriendRequestConflict("你们已经是好友了")
    if FriendRequest.objects.filter(from_user=me, to_user=target,
                                    status=FriendRequestStatus.PENDING).exists():
        raise FriendRequestConflict("你已经申请过了,等对方处理吧")
    cooldown_left = rejection_cooldown_left(me, target)
    if cooldown_left > 0:
        raise FriendRequestCooldown(wait=cooldown_left)
    if daily_quota_left(me) <= 0:
        raise FriendRequestQuotaExceeded(wait=_seconds_until_tomorrow())
    try:
        with transaction.atomic():
            friend_request = FriendRequest.objects.create(
                from_user=me, to_user=target, message=message)
    except IntegrityError:
        raise FriendRequestConflict("你已经申请过了,等对方处理吧") from None
    notify_on_commit(target.id, NotificationKind.FRIEND_REQUEST, actor_id=me.id,
                     target_kind=NotificationTarget.USER, target_id=me.id,
                     text=f"{display_name(me)} 申请加你为好友",
                     dedupe_key=f"friend-request:{friend_request.id}")
    return friend_request


def accept_request(*, request_id: int, me):
    """同意一条待处理申请,返回配对行。

    参数说明:
        request_id: 申请主键。
        me: 当前用户(必须是 ``to_user``)。

    返回参数:
        建立(或复活)的 ``Match``。

    使用示例:
        ``match = accept_request(request_id=pk, me=request.user)``(见
        ``discovery/friend_views.py`` 的 ``friend_request_accept``)

    备注信息:
        三件事必须一起做:① 锁行 + 置 ``accepted``;② 反向 pending 一并置 ``accepted``
        (两人互相申请的场景,否则申请人会看到一条永远处理不掉的申请);
        ③ 建/复活 ``Match`` 并交给 ``notify_match`` 发灰条与站内通知。
        ``Match`` 行已存在但 ``unmatched_at`` 非空时**复活它**,不新建 —— ``uniq_match_pair``
        不允许第二行。
        ``notify_match`` 的调用方式与 ``discovery/views.py::swipe`` 逐字一致(它内部挂
        ``on_commit`` 入队两条灰条 + 同步聊天权限 + 写双方站内通知);本函数**不再自己发**。
    """
    with transaction.atomic():
        pending = (FriendRequest.objects.select_for_update()
                   .filter(id=request_id, to_user=me,
                           status=FriendRequestStatus.PENDING).first())
        if pending is None:
            raise NotFound("这条申请不存在或已处理")
        if blocked_either_way(pending.from_user, pending.to_user):
            raise FriendRequestConflict("你们之间现在不能添加好友")
        match, created = Match.objects.get_or_create(
            **Match.pair_kwargs(pending.from_user, pending.to_user))
        if not created and match.unmatched_at is not None:
            match.unmatched_at = None
            match.unmatched_by = None
            match.save(update_fields=["unmatched_at", "unmatched_by"])
        pending.mark(FriendRequestStatus.ACCEPTED)
        reverse = (FriendRequest.objects
                   .filter(from_user=pending.to_user, to_user=pending.from_user,
                           status=FriendRequestStatus.PENDING).first())
        if reverse is not None:
            reverse.mark(FriendRequestStatus.ACCEPTED)
        if created:
            metrics.MATCHES.inc()
        # 两人都进入「已配对」状态:候选池里不该再出现对方,升版本让旧缓存立刻不可达。
        invalidate_candidates(pending.from_user_id)
        invalidate_candidates(pending.to_user_id)
        notify_match(match)
    logger.info(
        "friend_request_accept request_id=%s by=%s match_id=%s created=%s",
        request_id, me.id, match.pk, created, extra={"user_id": me.id})
    return match


def reject_request(*, request_id: int, me) -> None:
    """拒绝一条待处理申请(只有接收者能拒)。

    参数说明:
        request_id: 申请主键。
        me: 当前用户(必须是 ``to_user``)。

    返回参数:
        无返回值。

    使用示例:
        ``reject_request(request_id=pk, me=request.user)``(见
        ``discovery/friend_views.py`` 的 ``friend_request_reject``)

    备注信息:
        只改状态:不建 ``Match``、不发灰条、不发通知 —— 拒绝是「安静地不回应」,
        给申请人推送「你被拒绝了」只会让骚扰者知道号还在用。
        申请人此后 ``FRIEND_REQUEST_COOLDOWN_HOURS`` 小时内再申请会被 ``429`` + ``42906`` 挡住。
    """
    with transaction.atomic():
        pending = (FriendRequest.objects.select_for_update()
                   .filter(id=request_id, to_user=me,
                           status=FriendRequestStatus.PENDING).first())
        if pending is None:
            raise NotFound("这条申请不存在或已处理")
        pending.mark(FriendRequestStatus.REJECTED)


def cancel_request(*, request_id: int, me) -> None:
    """撤回自己发出的待处理申请。

    参数说明:
        request_id: 申请主键。
        me: 当前用户(必须是 ``from_user``)。

    返回参数:
        无返回值。

    使用示例:
        ``cancel_request(request_id=pk, me=request.user)``(见
        ``discovery/friend_views.py`` 的 ``friend_request_cancel``)

    备注信息:
        只改状态,不建 ``Match``、不发灰条;撤回**不**触发对方的冷却窗口 ——
        冷却只针对「被拒绝」,自己反悔不该被惩罚。
    """
    with transaction.atomic():
        pending = (FriendRequest.objects.select_for_update()
                   .filter(id=request_id, from_user=me,
                           status=FriendRequestStatus.PENDING).first())
        if pending is None:
            raise NotFound("这条申请不存在或已处理")
        pending.mark(FriendRequestStatus.CANCELLED)
