"""滑卡与配对的数据模型。

设计要点:
    1. ``Swipe`` 对 ``(swiper, target)`` 有唯一约束 —— 同一个「我 → 他」只能有一条,
       这是接口幂等的基础(重复提交保留第一次的动作);
    2. ``Match`` 一律按 **id 升序**存储(``pair_kwargs``),并配 ``user_a < user_b`` 的
       检查约束,保证 (1,2) 与 (2,1) 是同一行,不会出现重复配对;
    3. 配对不是「谁喜欢了谁」的记录,而是「互喜」的结果,查询时要同时看两个方向;
    4. **解除配对是软删除**:``unmatched_at`` 非空即失效,行保留用于审计与防复活
       (已解除的配对不会被再次滑卡复活);
    5. ``FriendRequest``(2026-12-14)是扫码加好友的申请单:关系的语义本来就归本 app
       (``Match`` 在这儿),所以不另开 app;「同一对只有一条待处理」用可空唯一列
       ``pending_key`` 表达(MySQL 没有部分唯一索引),状态迁移只走 ``mark()``。
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


class SwipeAction(models.TextChoices):
    """滑卡动作。"""

    LIKE = "like", "喜欢"
    PASS = "pass", "跳过"


class Swipe(models.Model):
    """一次滑卡记录。"""

    swiper = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="swipes_made")
    target = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="swipes_received")
    action = models.CharField("动作", max_length=10, choices=SwipeAction.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["swiper", "target"], name="uniq_swipe_swiper_target"),
        ]
        indexes = [
            # 「喜欢我的人」:filter(target=me, action=like).order_by("-created_at", "-id")。
            # 唯一约束 (swiper, target) 的 target 不是前导列,不加这条就是全表扫(审查 N-3)。
            # 把排序键一并放进去,顺带消掉 filesort(MySQL 8 支持降序索引)。
            models.Index(fields=["target", "action", "-created_at", "-id"],
                         name="idx_swipe_target_action"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        参数说明:
            无。

        返回参数:
            ``发起者->目标:动作``。

        使用示例:
            ``str(swipe)``

        备注信息:
            两个 id 都是账号 id,``action`` 是 ``SwipeAction`` 的原始值(``like`` / ``pass``)。
        """
        return f"{self.swiper_id}->{self.target_id}:{self.action}"


class Match(models.Model):
    """一对互相喜欢的用户。

    Attributes:
        user_a: 恒为 id 较小的一方(由检查约束强制)。
        user_b: 恒为 id 较大的一方。
        unmatched_at: 解除配对时间;``None`` 表示配对仍然有效。
        unmatched_by: 发起解除的一方;账号注销后置空。
    """

    user_a = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="matches_as_a")
    user_b = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="matches_as_b")
    created_at = models.DateTimeField(auto_now_add=True)
    unmatched_at = models.DateTimeField("解除配对时间", null=True, blank=True, db_index=True)
    unmatched_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="matches_unmatched",
        verbose_name="解除操作人",
    )

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["user_a", "user_b"], name="uniq_match_pair"),
            models.CheckConstraint(condition=Q(user_a__lt=F("user_b")), name="match_user_a_before_b"),
        ]
        indexes = [
            # 配对列表是 Q(user_a=me) | Q(user_b=me):唯一约束只给 user_a 建了前导列,
            # 缺 user_b 这条索引时 OR 只能全表扫 + filesort(审查 N-2)。
            # 带上 unmatched_at:过滤未解除的配对也在索引里完成。
            models.Index(fields=["user_b", "unmatched_at"], name="idx_match_user_b"),
        ]

    @classmethod
    def pair_kwargs(cls, user1, user2):
        """配对一律按 id 排序存储,保证 (1,2) 与 (2,1) 是同一行。

        参数说明:
            user1: 配对中的一方。
            user2: 配对中的另一方。

        返回参数:
            ``get_or_create`` 用的关键字参数,``user_a`` 恒为 id 较小的一方。

        使用示例:
            ``match, created = Match.objects.get_or_create(**Match.pair_kwargs(me, target))``(见 ``discovery/views.py`` 的 ``swipe``)

        备注信息:
            与 ``match_user_a_before_b`` 检查约束配套:约束保证「没有反序行」,本方法保证写入前
            就按升序摆好,不靠捕获 IntegrityError 兜底。
        """
        a, b = (user1, user2) if user1.id < user2.id else (user2, user1)
        return {"user_a": a, "user_b": b}

    @property
    def is_active(self) -> bool:
        """配对是否仍然有效(未解除)。

        参数说明:
            无。

        返回参数:
            ``True`` 表示正常配对;``False`` 表示已被任一方解除。

        使用示例:
            ``self.assertTrue(match.is_active)``(见 ``discovery/tests.py`` 的 ``test_new_match_is_active``)

        备注信息:
            只判 ``unmatched_at`` 是否为空,不查库;列表查询另有 ``unmatched_at__isnull=True`` 过滤。
        """
        return self.unmatched_at is None

    def other_user(self, user):
        """取配对中的另一方。

        参数说明:
            user: 配对中的任意一方。

        返回参数:
            另一方用户实例。

        使用示例:
            ``other = match.other_user(me)``(见 ``discovery/views.py`` 的 ``unmatch``)

        备注信息:
            只比较 ``user_a_id``:不属于这一对的 ``user`` 会被当成 ``user_a``,返回 ``user_b`` ——
            调用方必须传配对中的一方。
        """
        return self.user_b if self.user_a_id == user.id else self.user_a

    def __str__(self):
        """后台与日志中的可读表示。

        参数说明:
            无。

        返回参数:
            ``match(较小 id,较大 id)``。

        使用示例:
            ``str(match)``

        备注信息:
            两个 id 都是账号 id,顺序恒为升序(由 ``pair_kwargs`` 与检查约束保证)。
        """
        return f"match({self.user_a_id},{self.user_b_id})"


class FriendRequestStatus(models.TextChoices):
    """好友申请的状态。

    状态迁移只走 ``FriendRequest.mark()``:它同时维护 ``pending_key`` 与 ``handled_at``,
    绕过它就等于让「同一对只能有一条待处理」失效。
    """

    PENDING = "pending", "待处理"
    ACCEPTED = "accepted", "已同意"
    REJECTED = "rejected", "已拒绝"
    CANCELLED = "cancelled", "已撤回"


class FriendRequest(models.Model):
    """扫码发起的好友申请(对方同意后才建配对)。

    Attributes:
        from_user: 申请人。
        to_user: 被申请人。
        status: 见 ``FriendRequestStatus``。
        message: 申请附言(≤100 字,过违禁词)。
        pending_key: ``"{from_id}:{to_id}"``,仅 ``pending`` 时有值;
            用可空唯一列表达「同一对只有一条待处理」—— MySQL 不支持部分唯一索引。
        handled_at: 同意/拒绝/撤回的时间。
    """

    from_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                  related_name="friend_requests_sent")
    to_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                related_name="friend_requests_received")
    status = models.CharField("状态", max_length=10, choices=FriendRequestStatus.choices,
                              default=FriendRequestStatus.PENDING)
    message = models.CharField("申请附言", max_length=100, blank=True)
    pending_key = models.CharField("待处理唯一键", max_length=40, null=True, blank=True,
                                   unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    handled_at = models.DateTimeField("处理时间", null=True, blank=True)

    class Meta:
        # 次级排序键必须是 -id:游标分页(keyset)靠 (created_at, id) 定序,
        # 只按 -created_at 排序时同一秒内的多行顺序不稳定,翻页会重复或漏行。
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(condition=~Q(from_user=F("to_user")),
                                   name="friend_request_no_self"),
        ]
        indexes = [
            models.Index(fields=["to_user", "status"], name="idx_friend_req_inbox"),
            models.Index(fields=["from_user", "status"], name="idx_friend_req_outbox"),
        ]

    def save(self, *args, **kwargs):
        """写库前把状态同步到 ``pending_key``。

        参数说明:
            *args: 透传给 ``Model.save``。
            **kwargs: 透传(如 ``update_fields``)。

        返回参数:
            无返回值。

        使用示例:
            ``FriendRequest.objects.create(from_user=a, to_user=b)``(见 ``discovery/friend_services.py``)

        备注信息:
            维护点**只此一处**;任何地方直接 ``queryset.update(status=...)`` 都会让
            ``pending_key`` 过期,必须改用 :meth:`mark`。
        """
        self.pending_key = (
            f"{self.from_user_id}:{self.to_user_id}"
            if self.status == FriendRequestStatus.PENDING else None)
        super().save(*args, **kwargs)

    def mark(self, status: str, *, now=None) -> None:
        """把申请迁移到终态并落库。

        参数说明:
            status: 目标状态(``accepted`` / ``rejected`` / ``cancelled``)。
            now: 处理时间;缺省取 ``timezone.now()``,测试可注入。

        返回参数:
            无返回值。

        使用示例:
            ``request.mark(FriendRequestStatus.ACCEPTED)``(见 ``discovery/friend_services.py`` 的 ``accept_request``)

        备注信息:
            不做状态前置校验(调用方已用 ``select_for_update`` 锁行并过滤 ``pending``);
            这里只负责把 ``handled_at`` 与 ``pending_key`` 写对。
        """
        self.status = status
        self.handled_at = now or timezone.now()
        self.save(update_fields=["status", "handled_at", "pending_key"])

    def __str__(self):
        """后台与日志中的可读表示。

        参数说明:
            无。

        返回参数:
            ``friend_request(申请人->被申请人:状态)``。

        使用示例:
            ``str(friend_request)``(Django 后台列表与日志格式化按 ``str()`` 调用)

        备注信息:
            两个 id 都是账号 id;状态是 ``FriendRequestStatus`` 的原始值。
        """
        return f"friend_request({self.from_user_id}->{self.to_user_id}:{self.status})"
