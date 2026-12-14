"""用户资料、照片与择偶偏好。

设计要点:
    1. **账号与资料分离**:``accounts.User`` 只管登录标识(手机号),本模块的
       ``Profile`` 管对外展示的资料,一对一关联、懒创建(见 ``services.get_profile``);
    2. **「资料完善」的判定口径**在 ``Profile.missing_fields``:昵称、性别、生日、城市、
       简介均非空且至少有一张已过审照片;候选池只收 ``status=COMPLETE`` 的人;
    3. 封禁状态与完善状态共用 ``Profile.status`` 一个字段,``refresh_status`` 会跳过
       封禁状态,避免审核动作把封禁覆盖掉。

关联文档:
    - 接口契约:docs/api/users.md
    - 踩坑记录:docs/pitfalls/backend.md「账号注销」
"""

import secrets

from django.conf import settings
from django.db import models
from django.db.models.functions import NullIf
from django.utils import timezone

from im.models import TranscodeStatus

SHUFFLE_KEY_UPPER = 1_000_000_000


def random_shuffle_key():
    """生成候选池的随机排序键。

    参数说明:
        无。

    返回参数:
        ``[0, 10^9)`` 区间内的整数。

    使用示例:
        ``profile.shuffle_key = users.models.random_shuffle_key()``(见 ``users/migrations/0005_photo_bytes_profile_shuffle_key.py``)
        也直接作为 ``Profile.shuffle_key`` 的字段默认值。

    备注信息:
        用 ``secrets`` 而不是 ``random``:这个值会长期落库并决定「谁先被看到」,
        虽然不涉及资金,但也不该是可预测的伪随机序列。
    """
    return secrets.randbelow(SHUFFLE_KEY_UPPER)


def calculate_age(birthday, today=None):
    """按「今年生日是否已过」计算周岁。

    参数说明:
        birthday: 出生日期。
        today: 参照日期;``None`` 表示取本地时区的今天(便于测试注入)。

    返回参数:
        周岁整数。

    使用示例:
        ``if calculate_age(value) < 18:``(见 ``users/serializers.py`` 的生日校验)
        测试注入参照日期:``calculate_age(date(2008, 9, 10), today)``(见 ``users/tests.py``)

    备注信息:
        不用「天数差 / 365」的近似算法:那种写法在闰年与生日当天都会差一岁,
        而本项目要用年龄做候选过滤与未成年人拦截,差一岁是合规问题。
    """
    today = today or timezone.localdate()
    return today.year - birthday.year - ((today.month, today.day) < (birthday.month, birthday.day))


def shift_years(day, years):
    """把日期往前推 N 年;2 月 29 日退化成 2 月 28 日。

    参数说明:
        day: 起始日期。
        years: 往前推的年数。

    返回参数:
        推后得到的日期。

    使用示例:
        ``return shift_years(today, age_min), shift_years(today, age_max + 1)``(见本模块 ``birthday_bounds``)

    备注信息:
        只有 2 月 29 日会命中 ``ValueError`` 分支:目标年份不是闰年时退到 2 月 28 日,
        保证年龄区间换算不会因为闰年漏掉一天。
    """
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, day=28)


def birthday_bounds(age_min, age_max, today=None):
    """把年龄区间换算成生日区间:birthday <= upper 且 birthday > lower。

    参数说明:
        age_min: 年龄下限(含)。
        age_max: 年龄上限(含)。
        today: 参照日期;``None`` 表示取本地时区的今天。

    返回参数:
        ``(upper, lower)`` 二元组,对应上面两个比较边界。

    使用示例:
        ``return birthday_bounds(age_min, age_max)``(见 ``discovery/services.py`` 的 ``_resolve_age_bounds``)

    备注信息:
        推导:age >= age_min 等价于生日不晚于「今天减 age_min 年」;
        age <= age_max 等价于生日晚于「今天减 (age_max+1) 年」。
        候选池与喜欢列表都用这对边界过滤 ``Profile.birthday``。
    """
    today = today or timezone.localdate()
    return shift_years(today, age_min), shift_years(today, age_max + 1)


class Gender(models.TextChoices):
    """性别取值。"""

    MALE = "male", "男"
    FEMALE = "female", "女"


class ProfileStatus(models.TextChoices):
    """资料状态:完善度与封禁共用同一字段。"""

    INCOMPLETE = "incomplete", "未完善"
    COMPLETE = "complete", "已完善"
    BANNED_LIGHT = "banned_light", "轻度封禁"
    BANNED_HEAVY = "banned_heavy", "重度封禁"


class PhotoStatus(models.TextChoices):
    """照片审核状态。"""

    PENDING = "pending", "待审核"
    APPROVED = "approved", "已通过"
    REJECTED = "rejected", "已驳回"


class Tag(models.Model):
    """兴趣标签(标签池由数据迁移写入,共 12 个)。"""

    name = models.CharField("名称", max_length=20, unique=True)
    icon = models.CharField("图标", max_length=50, blank=True)

    def __str__(self):
        """后台与日志中的可读表示。

        参数说明:
            无。

        返回参数:
            标签名称。

        使用示例:
            ``str(tag)``

        备注信息:
            只用于后台列表与日志输出,不参与任何业务判定。
        """
        return self.name


class Profile(models.Model):
    """用户对外展示的资料。

    Attributes:
        status: 完善度与封禁共用;封禁取值见 ``BANNED_STATUSES``。
        ban_reason: 封禁原因,由审核台写入并在封禁提示中展示。
    """

    BANNED_STATUSES = (ProfileStatus.BANNED_LIGHT, ProfileStatus.BANNED_HEAVY)

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    # 列级排序规则固定为 ``utf8mb4_bin``:昵称唯一是「逐字节」口径(设计文档决策 1),
    # 表默认的 ``utf8mb4_unicode_ci`` 会把 ``Ming`` / ``ｍing`` 判成同一个值,
    # 唯一索引与应用层 ``filter(nickname=...)`` 都会跟着放宽 —— 两边必须同口径。
    nickname = models.CharField("昵称", max_length=20, blank=True, db_collation="utf8mb4_bin")
    gender = models.CharField("性别", max_length=10, choices=Gender.choices, blank=True)
    birthday = models.DateField("生日", null=True, blank=True)
    city = models.CharField("城市", max_length=50, blank=True)
    bio = models.CharField("简介", max_length=200, blank=True)
    tags = models.ManyToManyField(Tag, blank=True, related_name="profiles")
    status = models.CharField("状态", max_length=20, choices=ProfileStatus.choices,
                              default=ProfileStatus.INCOMPLETE)
    ban_reason = models.CharField("封禁原因", max_length=200, blank=True)
    # 候选池的预计算随机列:候选接口按它走索引取池,替代全表 ORDER BY RAND()。
    # 由 ``manage.py refresh_shuffle_keys`` 定期轮换(见该命令的 docstring)。
    shuffle_key = models.PositiveIntegerField("随机排序键", default=random_shuffle_key,
                                              db_index=True)
    # 隐身浏览:开启后自己的访问不写进任何人的访客列表(见 services.record_profile_view)
    visits_hidden = models.BooleanField("隐身浏览", default=False)

    class Meta:
        """表级约束:昵称非空时全站唯一。

        Attributes:
            constraints: 昵称唯一约束;空串经 ``NULLIF`` 变 ``NULL`` 后不参与唯一性。
        """

        constraints = [
            # 昵称严格唯一;空串映射 NULL(否则第二个没填昵称的账号插不进去)。
            # MySQL 不支持部分唯一索引,所以用函数索引而不是 condition=(见设计文档 §3.1)。
            models.UniqueConstraint(
                NullIf(models.F("nickname"), models.Value("")),
                name="uniq_profile_nickname",
            ),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        参数说明:
            无。

        返回参数:
            ``昵称(账号 id)``;昵称为空时用 ``?`` 占位。

        使用示例:
            ``str(profile)``

        备注信息:
            括号里是账号 id(``user_id``),不是资料表主键;对外的 ``id`` 才是资料主键。
        """
        return f"{self.nickname or '?'}({self.user_id})"

    @property
    def age(self):
        """由生日换算出的周岁。

        参数说明:
            无。

        返回参数:
            周岁;未填生日时返回 ``None``。

        使用示例:
            ``serializers.IntegerField(source="swiper.profile.age", read_only=True)``(见 ``discovery/serializers.py``)

        备注信息:
            每次访问都现算(见 ``calculate_age``),不落库:周岁跨年就会变,存列必然过期。
        """
        return calculate_age(self.birthday) if self.birthday else None

    def missing_fields(self):
        """列出「资料完善」还缺哪些项。

        参数说明:
            无。

        返回参数:
            缺失字段名列表(``nickname`` / ``gender`` / ``birthday`` / ``city`` /
            ``bio`` / ``photos``);空列表表示资料已完善。

        使用示例:
            ``self.assertIn("nickname", profile.missing_fields())``(见 ``users/tests.py``)

        备注信息:
            判定口径的唯一事实来源,``refresh_status`` 与 ``/users/me`` 的提示都读它。
            至少一张已过审照片才算填了 ``photos``;资料语音刻意不计入。
        """
        missing = []
        if not self.nickname:
            missing.append("nickname")
        if not self.gender:
            missing.append("gender")
        if not self.birthday:
            missing.append("birthday")
        if not self.city:
            missing.append("city")
        if not self.bio:
            missing.append("bio")
        if not self.user.photos.filter(status=PhotoStatus.APPROVED).exists():
            missing.append("photos")
        return missing

    @property
    def is_banned(self):
        """当前是否处于任一封禁状态。

        参数说明:
            无。

        返回参数:
            轻封禁或重封禁时为 ``True``。

        使用示例:
            ``if get_profile(me).is_banned:``(见 ``discovery/views.py`` 的滑卡与撤销)

        备注信息:
            只看 ``status`` 是否落在 ``BANNED_STATUSES``,不查库;权限类里的全域拦截另有入口。
        """
        return self.status in self.BANNED_STATUSES

    def refresh_status(self):
        """在 未完善/已完善 之间流转;封禁状态不被覆盖(M1b/M3 靠它兜底)。"""
        if self.status in self.BANNED_STATUSES:
            return
        new_status = ProfileStatus.COMPLETE if not self.missing_fields() else ProfileStatus.INCOMPLETE
        if new_status != self.status:
            self.status = new_status
            self.save(update_fields=["status"])


class Photo(models.Model):
    """用户相册照片。

    Attributes:
        order: 相册内排序;首张(``order`` 最小)同时用作 IM 头像来源。
        reviewed_by: 审核人;由 admin 或 ops 审核台写入,用于审计。
    """

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="photos")
    file = models.ImageField("图片", upload_to="photos/%Y/%m/")
    # 重编码后的文件字节数:存储配额按它求和,不必每次上传都去 stat 磁盘(M7)
    bytes = models.PositiveIntegerField("字节数", default=0)
    order = models.PositiveSmallIntegerField("排序", default=0)
    status = models.CharField("审核状态", max_length=10, choices=PhotoStatus.choices,
                              default=PhotoStatus.PENDING)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name="photos_reviewed")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["order", "id"]
        indexes = [
            # 「有已过审照片的人」子查询:Photo.objects.filter(status=APPROVED).values("user_id")。
            # 候选池 / 喜欢我的人 / 访客三处共用它,缺索引时每次都是全表扫(审查 N-4)。
            models.Index(fields=["status", "user_id"], name="idx_photo_status_user"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        参数说明:
            无。

        返回参数:
            ``photo#主键(账号 id)``。

        使用示例:
            ``str(photo)``

        备注信息:
            括号里是账号 id(``user_id``),不是照片主键之外的资料 id。
        """
        return f"photo#{self.pk}({self.user_id})"


class Preference(models.Model):
    """择偶偏好(「想找的人」),与资料一对一。"""

    profile = models.OneToOneField(Profile, on_delete=models.CASCADE, related_name="preference")
    target_gender = models.CharField("想找的性别", max_length=10, choices=Gender.choices,
                                     null=True, blank=True)   # 空 = 不限
    age_min = models.PositiveSmallIntegerField("最小年龄", default=18)
    age_max = models.PositiveSmallIntegerField("最大年龄", default=99)
    city = models.CharField("城市", max_length=50, blank=True)

    def __str__(self):
        """后台与日志中的可读表示。

        参数说明:
            无。

        返回参数:
            ``preference(资料 id)``。

        使用示例:
            ``str(preference)``

        备注信息:
            括号里是资料表主键(``profile_id``),不是账号 id。
        """
        return f"preference({self.profile_id})"

class ProfileVoice(models.Model):
    """资料语音自我介绍:一人一条,重复上传即覆盖(批次 R)。

    设计要点:
        1. **不进「资料完善」判定**:``Profile.missing_fields`` 不看它,老用户不会因为
           没录语音就掉回 ``incomplete``;
        2. 时长上限由视图保证(≤30 秒),这里只存 ``ffprobe`` 实测值,不信客户端声明;
        3. 文件与聊天语音同源:``im.voice.normalize`` 统一转成 m4a/AAC,播放兼容性由
           转码层负责,本表不关心原始格式;
        4. ``bytes`` 计入账号存储配额的第五类(见 ``config.storage.usage_bytes``);
        5. **对外地址限时签名**(2026-11-16 起,第五轮审计 L-7):``file`` 落在
           ``/media/voices/`` 下,该前缀已进 ``im.media_sign.SIGN_PATH_PREFIXES``,序列化器
           用 ``media_sign.sign_url`` 给出带 ``e``/``s`` 的绝对地址,过期或篡改由 nginx 的
           ``auth_request`` 子请求(``im/views.py::image_auth``)挡成 403。语音是声纹、属于
           身份特征,泄露后无法更换,所以不再给永久直链。「谁能听」没有变:任何能看这份
           资料卡的人都能听。
        6. **转码可能是异步的**(第五轮审计 M-3):抢不到转码槽时上传先落临时区并入队,
           行以 ``transcode_status=pending`` 存在、``file`` 指向临时区路径、``bytes=0``
           (临时区不计配额),worker 转完才写正式路径。
        7. **异步转码带上传代次**(2026-12-11 审查 S6):一人一行意味着先发起的任务可能
           晚于后一次上传完成,只比对「状态仍是 pending」会把**旧音频**写成用户的新介绍。
           ``pending_token`` 在受理时写入,worker 发布前按「id + 代次 + 暂存路径 + 仍是
           pending」条件更新,输家删掉自己产出的文件就退出(见 ``im/tasks.py``)。

    Attributes:
        duration_ms: ``ffprobe`` 实测时长(毫秒),对外原样返回。
        bytes: 转码后文件字节数,配额按它求和。
        transcode_status: 转码进度(``pending`` / ``ready`` / ``failed``),取值与聊天语音共用
            ``im.models.TranscodeStatus``(只定义一处);存量行默认 ``ready``。
        transcode_error: 转码失败原因:业务码(如 ``41301``)或一句短文案,成功时为空串。
        pending_token: 受理这次上传时写入的 ``uuid4().hex``(上传代次);worker 在发布 / 失败时
            清空它,所以空串表示「这一行上当前没有待转码的上传」(存量行、同步路径与已发布的行)。
    """

    profile = models.OneToOneField(Profile, on_delete=models.CASCADE, related_name="voice")
    file = models.FileField("语音", upload_to="voices/%Y/%m/")
    duration_ms = models.PositiveIntegerField("时长(毫秒)")
    bytes = models.PositiveIntegerField("字节数")
    transcode_status = models.CharField("转码状态", max_length=10,
                                        choices=TranscodeStatus.choices,
                                        default=TranscodeStatus.READY)
    transcode_error = models.CharField("转码失败原因", max_length=64, blank=True, default="")
    pending_token = models.CharField("上传代次", max_length=32, blank=True, default="")
    created_at = models.DateTimeField("首次上传", auto_now_add=True)
    updated_at = models.DateTimeField("最近更新", auto_now=True)

    def __str__(self):
        """后台与日志中的可读表示。

        参数说明:
            无。

        返回参数:
            ``profile_voice#主键(资料 id)``。

        使用示例:
            ``str(voice)``

        备注信息:
            括号里是资料表主键(``profile_id``),不是账号 id。
        """
        return f"profile_voice#{self.pk}(profile={self.profile_id})"


class ProfileVisit(models.Model):
    """一次「谁看过我」的访问记录。

    设计要点:
        1. **每人一行**:``(viewer, owner)`` 唯一,重复访问只刷新 ``last_at``,
           列表因此天然不会出现同一个人的多行;
        2. 写入按 30 分钟窗口节流(见 ``services.record_profile_view``),所以
           ``last_at`` 的精度是 30 分钟,不是「最后一次点击」的精确时刻;
        3. 保留期 90 天,由 ``manage.py purge_profile_visits`` 清理。

    Attributes:
        last_at: 最近一次访问时间;列表按它倒序。
    """

    viewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                               related_name="visits_made")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                              related_name="visits_received")
    first_at = models.DateTimeField("首次访问", auto_now_add=True)
    last_at = models.DateTimeField("最近访问", db_index=True)

    class Meta:
        ordering = ["-last_at"]
        constraints = [
            models.UniqueConstraint(fields=["viewer", "owner"], name="uniq_visit_viewer_owner"),
        ]
        indexes = [
            models.Index(fields=["owner", "-last_at"], name="idx_visit_owner_last"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        参数说明:
            无。

        返回参数:
            ``visit(浏览者 id -> 被访问者 id)``。

        使用示例:
            ``str(visit)``

        备注信息:
            两个 id 都是账号 id(``viewer_id`` / ``owner_id``)。
        """
        return f"visit({self.viewer_id}->{self.owner_id})"