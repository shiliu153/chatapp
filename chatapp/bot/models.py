"""感情 bot 的数据模型:原型、实例、绑定、会话、轮次、工具执行、用量、危机/破甲事件、模型配置、清空待办与帮助知识库。

设计要点:
    1. **bot 就是普通 ``User``**:``BotInstance`` 与 ``User`` 一对一(``related_name="bot_profile"``)
       是「这是 bot」的唯一标记 —— 不加 ``User.is_bot`` 列,避免两个事实源;会话列表、资料卡、
       未读、拉黑、举报全部以 ``u{id}`` 为单位,复用现成能力;
    2. **原型与实例分离**:``BotPersona`` 是 16 个原型模板(版本化,同一 slug 只有一个在用版本),
       ``BotInstance`` 才是「某个用户看到的那个人」—— 名字、城市、职业、头像在绑定那一刻实例化,
       所以每个用户看到的 bot 账号、资料都不同;
    3. **记忆不在 MySQL**:长期记忆点与画像点存 Qdrant,本文件只留轮次、会话、用量、审计与
       配置,以及一张只存绑定主键的**清空待办表**(``BotMemoryPurge``,不含任何记忆内容);
    4. **条件唯一约束在 MySQL 上不生效**:Django 的 ``supports_partial_indexes`` 对 MySQL 为
       False,``condition=`` 的唯一约束不会真的建成索引。声明保留(换库自动生效),但
       「一个用户同时只有一个 active binding」「在用实例的昵称唯一」这两条**必须由
       ``bot/services.py`` 在写入前校验**,不能指望库约束;
    5. **``BotTurn.status`` 只有四个终态**(``sent`` / ``skipped`` / ``failed`` / ``superseded``)
       算「已处理」,``deferred`` 不是终态 —— 模型恢复后还要继续(见设计稿 §5.2、§5.8);
    6. **``user_msg_id`` 为空 = 主动消息**:P3 的 ``proactive_checkin`` 由 bot 先开口,
       没有对应的用户消息,就用空 ``user_msg_id`` 记一轮(MySQL 的唯一索引允许多个 NULL,
       「同一首条消息只对应一轮」的约束不受影响)。空 ``user_msg_id`` 是**唯一**的判定依据,
       统计「用户轮次」时用 ``user_msg_id__isnull=False`` 把它摘出去;记这一轮的目的是让
       ``agent.prompts.history_messages`` 带上 bot 自己说过的话,否则用户回一句「谢谢」时
       bot 会完全不知道自己刚才说了什么。

注意事项:
    ``user_msg_id`` / ``bot_msg_id`` 来自 imserver 的 ``BIGINT UNSIGNED AUTO_INCREMENT``,
    当前量级远小于 2^63,因此用 ``BigIntegerField`` 而不是 ``PositiveBigIntegerField``
    (后者在 MySQL 上会多一层无意义的无符号检查)。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md
    - 实施计划:docs/superpowers/archive/plans/2026-12-03-emotion-bot.md

文件信息:
    文件名称          bot/models.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:十张表
    2026-12-06        shiliu153          感情 bot P3:主动消息的扫描索引与空 user_msg_id 约定
    2026-12-06        shiliu153          BotFeedback 补 user 字段(幂等键 (turn, user))
    2026-12-11        shiliu153          新增 BotMemoryPurge 清空待办表(注销/解绑/清空/孤儿对账)
    2026-12-12        shiliu153          新增 BotMemorySwitchEvent 记忆开关变更审计(S9)
    2026-12-22        shiliu153          搭子扩展 P0:memory_revision、轮次快照与增强灰度开关
    2026-12-22        shiliu153          搭子扩展 P1:帮助知识库文章 / 片段与轮次知识版本快照
    2026-12-22        shiliu153          搭子扩展 P2:BotToolRun 与模型配置的原生工具能力标记
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q


class BotPersona(models.Model):
    """原型模板(16 个之一),不是具体账号。

    Attributes:
        slug: 原型代号(``xiaoman`` / ``阿梨`` 的拼音等),同一 slug 可以有多个版本。
        version: 版本号;改人设就加一条新版本,会话开始时锁定版本,避免聊到一半性格漂移。
        is_active: 只有一条在用版本;同一 slug 只允许一个 ``True``(MySQL 上由服务层保证)。
        speech_style / emotion_ladder / anti_ai_rules: 语体、情绪阶梯与反 AI 味硬规则,
            最终会拼进 system prompt。
    """

    class Gender(models.TextChoices):
        """原型性别:自动匹配按 ``Preference.target_gender`` 过滤用。"""

        FEMALE = "female", "女"
        MALE = "male", "男"

    slug = models.SlugField("原型代号", max_length=32)
    version = models.PositiveIntegerField("版本", default=1)
    gender = models.CharField("性别", max_length=8, choices=Gender.choices)
    age = models.PositiveSmallIntegerField("基准年龄")
    occupations = models.JSONField("职业池", default=list)
    avatar_pool = models.JSONField("头像池", default=list)
    tagline = models.CharField("一句话简介", max_length=80, blank=True)
    personality = models.JSONField("性格标签", default=list)
    speech_style = models.JSONField("语体", default=dict)
    scenario = models.TextField("认识场景", blank=True)
    first_mes = models.JSONField("开场白池", default=list)
    mes_example = models.JSONField("示例对话", default=list)
    emotion_ladder = models.JSONField("情绪阶梯", default=dict)
    boundaries = models.JSONField("边界", default=list)
    anti_ai_rules = models.JSONField("反 AI 味规则", default=list)
    source = models.CharField("来源", max_length=32, default="self")
    license = models.CharField("协议", max_length=32, default="self")
    author = models.CharField("作者", max_length=64, blank=True)
    is_active = models.BooleanField("是否在用", default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="bot_personas_created",
    )
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        ordering = ["gender", "slug", "-version"]
        constraints = [
            models.UniqueConstraint(fields=["slug", "version"], name="uniq_bot_persona_slug_version"),
            # 同一 slug 只允许一个在用版本;MySQL 不建条件索引(见模块 docstring 第 4 条),
            # 因此 bot_seed 激活新版本时必须先把旧版本的 is_active 置 0。
            models.UniqueConstraint(
                fields=["slug"], condition=Q(is_active=True), name="uniq_active_bot_persona",
            ),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``原型代号 v版本(性别)``。

        备注信息:
            版本号必须出现在这里:后台列表里同一 slug 会有多行,不写版本无法区分。
        """
        return f"{self.slug} v{self.version}({self.gender})"


class BotInstance(models.Model):
    """每个用户一个的 bot 实例:真 ``User`` + IM 账号 + 实例化后的资料。

    Attributes:
        user: 一对一指向 bot 自己的账号(不是绑定它的用户);``related_name="bot_profile"``
            是「这是 bot」的唯一标记,``discovery`` 靠它把 bot 排除出滑卡池。
        retired_at: 退休时间;非空的实例不再被分配,昵称可以复用。
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="bot_profile",
    )
    persona = models.ForeignKey(BotPersona, on_delete=models.PROTECT, related_name="instances")
    display_name = models.CharField("昵称", max_length=32)
    city = models.CharField("城市", max_length=32, blank=True)
    occupation = models.CharField("职业", max_length=32, blank=True)
    avatar_url = models.CharField("头像地址", max_length=200, blank=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    retired_at = models.DateTimeField("退休时间", null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            # 统计用:某个原型还活着几个实例
            models.Index(fields=["persona", "retired_at"], name="bot_inst_persona_retired_idx"),
            # 抽样名字时的查重口径(retired_at IS NULL 才参与)
            models.Index(fields=["retired_at", "display_name"], name="bot_inst_live_name_idx"),
        ]
        constraints = [
            # 在用实例的昵称唯一;MySQL 不建条件索引,真正的查重由抽样代码在写入前做。
            models.UniqueConstraint(
                fields=["display_name"], condition=Q(retired_at__isnull=True),
                name="uniq_live_bot_display_name",
            ),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``昵称(账号 id)``。

        备注信息:
            账号 id 是 ``u{id}`` 里的那个 id,便于和 IM 侧日志对照。
        """
        return f"{self.display_name}({self.user_id})"


class BotBinding(models.Model):
    """用户与 bot 实例的关系行(不用 ``Match``:配对语义不该被 bot 污染)。

    Attributes:
        status: ``active`` 才能收发;``paused`` 保留记忆但不再触发;``closed`` 结束。
        risk_level: 危机分级,``watch`` / ``high`` 由危机分支抬升,运营必看。
        mood: 0–10 的情绪值,跨轮连续,避免每轮重置成「温柔客服」。
    """

    class Status(models.TextChoices):
        """绑定状态。"""

        ACTIVE = "active", "进行中"
        PAUSED = "paused", "暂停"
        CLOSED = "closed", "已结束"

    class RiskLevel(models.TextChoices):
        """危机分级(由 ``BotCrisisEvent`` 抬升,只给运营看,不进 prompt)。"""

        NONE = "none", "无"
        WATCH = "watch", "关注"
        HIGH = "high", "高风险"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="bot_bindings",
    )
    instance = models.ForeignKey(BotInstance, on_delete=models.CASCADE, related_name="bindings")
    status = models.CharField("状态", max_length=8, choices=Status.choices, default=Status.ACTIVE)
    memory_opt_out = models.BooleanField("关闭记忆", default=False)
    proactive_opt_out = models.BooleanField("关闭主动消息", default=False)
    risk_level = models.CharField(
        "危机分级", max_length=8, choices=RiskLevel.choices, default=RiskLevel.NONE,
    )
    mood = models.PositiveSmallIntegerField("情绪值", default=5)
    # 记忆版本(spec §4、§7.1):改开关 / 删一条 / 清空 / 解绑都 +1;
    # 轮次入队时把当时的值抄到 BotTurn.memory_revision,读到版本变了就丢弃旧上下文与候选输出。
    memory_revision = models.PositiveIntegerField("记忆版本", default=0)
    # 搭子增强总开关的按绑定灰度(spec §8 P0,默认关):全局 BOT_AGENT_ENABLED 与它取与。
    agent_enabled = models.BooleanField("启用搭子增强", default=False)
    last_user_msg_at = models.DateTimeField("最近用户消息", null=True, blank=True)
    last_bot_msg_at = models.DateTimeField("最近 bot 消息", null=True, blank=True)
    last_proactive_at = models.DateTimeField("最近主动消息", null=True, blank=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["user", "status"], name="bot_binding_user_status_idx"),
            # 主动消息扫描(设计稿 §5.9):等值两列(status / proactive_opt_out)在前、
            # 范围列(last_user_msg_at)在后,三个条件都由索引承担,候选不走全表扫。
            models.Index(fields=["status", "proactive_opt_out", "last_user_msg_at"],
                         name="bot_binding_proactive_scan_idx"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["user", "instance"], name="uniq_bot_binding_user_instance"),
            # 一个用户同时只能有一个 active binding;MySQL 不建条件索引,由 services 层校验。
            models.UniqueConstraint(
                fields=["user"], condition=Q(status="active"), name="uniq_active_binding_per_user",
            ),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``binding#主键(用户 id → 实例 id,状态)``。

        备注信息:
            两端都写 id:绑定排障时经常要在用户侧与 bot 侧之间来回查。
        """
        return f"binding#{self.pk}({self.user_id}→{self.instance_id},{self.status})"


class BotSession(models.Model):
    """一段连续对话。间隔超过 ``BOT_SESSION_GAP_MIN`` 或轮次过多就开新会话。

    Attributes:
        seq: 该 binding 内的会话序号,从 1 递增;``unique(binding, seq)`` 保证不重号。
        summary: 会话关闭时生成的 120–200 字摘要(主题 / 情绪走向 / 已给建议 / 未解决的事)。
    """

    binding = models.ForeignKey(BotBinding, on_delete=models.CASCADE, related_name="sessions")
    seq = models.PositiveIntegerField("会话序号")
    started_at = models.DateTimeField("开始时间", auto_now_add=True)
    ended_at = models.DateTimeField("结束时间", null=True, blank=True)
    turn_count = models.PositiveIntegerField("轮次", default=0)
    summary = models.TextField("摘要", blank=True)

    class Meta:
        ordering = ["-seq"]
        constraints = [
            models.UniqueConstraint(fields=["binding", "seq"], name="uniq_bot_session_binding_seq"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``session#主键(binding=绑定 id,第 seq 段)``。

        备注信息:
            摘要可能很长,不放进可读表示。
        """
        return f"session#{self.pk}(binding={self.binding_id},第 {self.seq} 段)"


class BotTurn(models.Model):
    """一轮问答。上下文、审计、幂等与成本都靠它。

    Attributes:
        status: 状态机见模块 docstring 第 5 条;``deferred`` 不是终态。
        skip_reason: ``status=skipped`` 的原因(``crisis`` / ``non_text`` / ``unbound`` 等)。
        user_msg_id: 首条用户消息的 imserver id;唯一约束是「同一首条消息只能对应一轮」的基础。
            为空的轮次是**主动消息**(``proactive_checkin`` 发起,用户没发消息),见模块 docstring 第 6 条。
    """

    class Status(models.TextChoices):
        """轮次状态。"""

        PENDING = "pending", "已聚合"
        GENERATING = "generating", "生成中"
        CONSENT = "consent", "等待工具授权"
        SENT = "sent", "已发出"
        DEFERRED = "deferred", "等待恢复"
        FAILED = "failed", "失败"
        SKIPPED = "skipped", "按规则不回"
        SUPERSEDED = "superseded", "被合并取代"

    binding = models.ForeignKey(BotBinding, on_delete=models.CASCADE, related_name="turns")
    session = models.ForeignKey(BotSession, on_delete=models.CASCADE, related_name="turns")
    user_msg_id = models.BigIntegerField("首条消息 id", unique=True, null=True, blank=True)
    user_text = models.TextField("用户输入")
    bot_msg_id = models.BigIntegerField("回复消息 id", null=True, blank=True)
    bot_text = models.TextField("回复内容", blank=True)
    status = models.CharField("状态", max_length=12, choices=Status.choices, default=Status.PENDING)
    skip_reason = models.CharField("跳过原因", max_length=32, blank=True)
    model = models.CharField("模型", max_length=64, blank=True)
    prompt_tokens = models.PositiveIntegerField("输入 token", default=0)
    completion_tokens = models.PositiveIntegerField("输出 token", default=0)
    latency_ms = models.PositiveIntegerField("耗时(毫秒)", null=True, blank=True)
    error = models.TextField("错误信息", blank=True)
    # 入队时抄下的 BotBinding.memory_revision(spec §4):之后每次读上下文 / 出站 / 写回 /
    # 发送前都拿它跟绑定当前版本比,不一致就说明这轮的上下文与候选输出已作废。
    memory_revision = models.PositiveIntegerField("记忆版本快照", default=0)
    # 本轮回答依据的帮助知识版本指纹(spec §3.1、§7.1):空串 = 这一轮没用知识库。
    # 取回片段时写下,发送前与重试前都要跟当前发布版本比对 —— 撤回后旧正文不许再发。
    knowledge_version = models.CharField("知识版本快照", max_length=64, blank=True)
    # 可靠恢复:P0 方案第一批。租约与令牌只在认领后非空,终态写库前必须用条件更新。
    next_retry_at = models.DateTimeField("下次重试时间", null=True, blank=True)
    lease_until = models.DateTimeField("认领租约到期", null=True, blank=True)
    claim_token = models.CharField("认领令牌", max_length=64, null=True, blank=True)
    failure_code = models.CharField("失败原因码", max_length=64, null=True, blank=True)
    failure_status = models.IntegerField("上游状态码", null=True, blank=True)
    failure_phase = models.CharField("失败阶段", max_length=32, blank=True, default="")
    failure_at = models.DateTimeField("失败时间", null=True, blank=True)
    retry_count = models.PositiveSmallIntegerField("恢复生成次数", default=0)
    delivery_retry_count = models.PositiveSmallIntegerField("投递恢复次数", default=0)
    degraded = models.BooleanField("降级回答", default=False)
    partial_sent = models.BooleanField("部分发送", default=False)
    partial_reason = models.CharField("部分发送原因", max_length=32, blank=True, default="")
    usage_recorded = models.BooleanField("用量已记账", default=False)
    memory_scheduled = models.BooleanField("记忆抽取已排期", default=False)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            # 拼 prompt 时取最近 N 轮
            models.Index(fields=["binding", "-created_at"], name="bot_turn_binding_recent_idx"),
            # 清理卡在 generating 的轮次
            models.Index(fields=["status", "created_at"], name="bot_turn_status_created_idx"),
            # 到期恢复扫描:status + next_retry_at + id
            models.Index(fields=["status", "next_retry_at", "id"], name="bot_turn_retry_due_idx"),
            # 卡死回收扫描:status + lease_until + id
            models.Index(fields=["status", "lease_until", "id"], name="bot_turn_lease_due_idx"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``turn#主键(binding=绑定 id,状态)``。

        备注信息:
            用户原文与回复可能含隐私内容,不放进可读表示。
        """
        return f"turn#{self.pk}(binding={self.binding_id},{self.status})"

    @property
    def failure_status_code(self):
        """兼容别名:上游 HTTP 状态码。"""
        return self.failure_status

    @property
    def failed_at(self):
        """兼容别名:失败时间。"""
        return self.failure_at


class BotInboundEvent(models.Model):
    """上游 IM 离线消息在 MySQL 的入站事实(接收端唯一事实来源)。

    Attributes:
        im_msg_id: 上游 IM 消息 ID,全表唯一;重复投递命中它只返回已有结果。
        binding: 事件归属的绑定;发送人必须与绑定用户一致才允许落库。
        arrival_seq: 同绑定内的到达顺序(在绑定行锁内递增)。
        text: 受限正文;处理提交后清空,只留最小去重记录。
        turn: 事件归入的轮次;合并轮次时关联会一起改到承接轮。
    """

    class Status(models.TextChoices):
        """入站事件处理状态。"""

        PENDING = "pending", "待处理"
        PROCESSED = "processed", "已处理"
        DROPPED = "dropped", "已丢弃"

    class Kind(models.TextChoices):
        """消息类型。"""

        TEXT = "text", "文本"
        NON_TEXT = "non_text", "非文本"

    im_msg_id = models.CharField("IM 消息 ID", max_length=64, unique=True)
    binding = models.ForeignKey(BotBinding, on_delete=models.CASCADE,
                                related_name="inbound_events")
    from_user_id = models.BigIntegerField("发送人账号 id", null=True, blank=True)
    arrival_seq = models.PositiveBigIntegerField("到达顺序")
    kind = models.CharField("消息类型", max_length=16, choices=Kind.choices,
                            default=Kind.TEXT)
    text = models.TextField("受限正文", blank=True)
    status = models.CharField("处理状态", max_length=12, choices=Status.choices,
                              default=Status.PENDING)
    drop_reason = models.CharField("丢弃原因", max_length=32, blank=True)
    received_at = models.DateTimeField("接收时间", auto_now_add=True)
    turn = models.ForeignKey(BotTurn, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="inbound_events")

    class Meta:
        ordering = ["binding_id", "arrival_seq", "id"]
        constraints = [
            models.UniqueConstraint(fields=["binding", "arrival_seq"],
                                    name="uniq_bot_inbound_binding_seq"),
        ]
        indexes = [
            models.Index(fields=["status", "binding", "arrival_seq"],
                         name="bot_inbound_status_seq_idx"),
            models.Index(fields=["status", "received_at"],
                         name="bot_inbound_status_recv_idx"),
        ]

    def __str__(self):
        """后台与日志中的可读表示(不含正文)。"""
        return f"inbound#{self.im_msg_id}(binding={self.binding_id},{self.status})"

    @property
    def msg_id(self):
        """兼容别名:上游消息 ID。"""
        return self.im_msg_id

    @property
    def seq(self):
        """兼容别名:绑定内到达顺序。"""
        return self.arrival_seq

    @property
    def body(self):
        """兼容别名:受限正文。"""
        return self.text


class BotTurnDelivery(models.Model):
    """一轮回复中每个有序气泡的持久投递进度。

    Attributes:
        client_msg_id: 稳定投递 ID(随机生成,不含用户信息);重试保持同一个值,
            由 IM 按发送者与它去重。
        status: 待发送 / 已确认 / 失败 / 已取消;已确认允许 ``im_msg_id`` 为空。
        memory_revision / knowledge_version / tool_revision: 首次发送前的版本快照。
        attempts: 实际发起 IM 调用次数(含响应丢失后的同 ID 重试)。
    """

    class Status(models.TextChoices):
        """单个气泡的投递状态。"""

        PENDING = "pending", "待发送"
        SENT = "sent", "已确认"
        FAILED = "failed", "发送失败"
        CANCELLED = "cancelled", "已取消"

    turn = models.ForeignKey(BotTurn, on_delete=models.CASCADE, related_name="deliveries")
    ordinal = models.PositiveSmallIntegerField("气泡序号")
    client_msg_id = models.CharField("稳定投递 ID", max_length=64, unique=True)
    text = models.TextField("气泡正文")
    status = models.CharField("投递状态", max_length=12, choices=Status.choices,
                              default=Status.PENDING)
    attempts = models.PositiveSmallIntegerField("尝试次数", default=0)
    im_msg_id = models.BigIntegerField("IM 消息 id", null=True, blank=True)
    memory_revision = models.PositiveIntegerField("记忆版本快照", default=0)
    knowledge_version = models.CharField("知识版本快照", max_length=64, blank=True)
    tool_revision = models.BigIntegerField("工具版本快照", default=0)
    error_code = models.CharField("失败原因码", max_length=32, blank=True, default="")
    sent_at = models.DateTimeField("确认时间", null=True, blank=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        ordering = ["turn_id", "ordinal"]
        constraints = [
            models.UniqueConstraint(fields=["turn", "ordinal"],
                                    name="uniq_bot_delivery_turn_ordinal"),
        ]
        indexes = [
            models.Index(fields=["status", "turn_id"], name="bot_delivery_status_turn_idx"),
        ]

    def __str__(self):
        """后台与日志中的可读表示(不含正文)。"""
        return (f"delivery#{self.pk}(turn={self.turn_id},{self.ordinal},"
                f"{self.status})")

    @property
    def delivery_id(self):
        """兼容别名:稳定投递 ID(与 IM 幂等键相同)。"""
        return self.client_msg_id

    @property
    def msg_id(self):
        """兼容别名:IM 落库后的消息 ID。"""
        return self.im_msg_id

    @property
    def tool_version(self):
        """兼容别名:工具注册表版本快照。"""
        return self.tool_revision

    @property
    def attempt_count(self):
        """兼容别名:已发起投递次数。"""
        return self.attempts


class BotMcpServer(models.Model):
    """管理员审核的远端服务，出站还须匹配独立部署白名单。"""

    STATUS_CHOICES = (("draft", "未审核"), ("active", "已审核启用"), ("disabled", "已停用"))

    key = models.SlugField(unique=True)
    name = models.CharField(max_length=80)
    endpoint = models.URLField()
    credential_ref = models.CharField(max_length=64, blank=True)
    protocol_version = models.CharField(max_length=16, default="2025-11-25")
    definition_hash = models.CharField(max_length=64)
    last_verified_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField("审核状态", max_length=12, choices=STATUS_CHOICES, default="draft")
    candidate_digest = models.CharField("候选目录摘要", max_length=64, blank=True)
    timeout_ms = models.PositiveIntegerField(default=3000)
    max_concurrency = models.PositiveSmallIntegerField(default=2)
    candidate = models.JSONField(default=dict, blank=True)
    health = models.CharField(max_length=40, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)


class BotToolRegistryState(models.Model):
    """工具注册表单行版本号；任何工具或服务写入都在同一事务里递增它。"""

    revision = models.BigIntegerField("注册表版本", default=0)

    @classmethod
    def current_revision(cls) -> int:
        """返回当前注册表版本号；没有行时创建 pk=1 的 0 版本。"""
        obj, _ = cls.objects.get_or_create(pk=1)
        return int(obj.revision)

    @classmethod
    def bump(cls) -> int:
        """原子递增版本号并返回新值；调用方必须在自己的事务里调用。"""
        cls.objects.get_or_create(pk=1)
        cls.objects.filter(pk=1).update(revision=F("revision") + 1)
        return int(cls.objects.filter(pk=1).values_list("revision", flat=True).first())


class BotTool(models.Model):
    """一条工具定义：本地纯函数处理器或已审核的 MCP 远端工具。"""

    class Status(models.TextChoices):
        """工具配置状态。"""

        DRAFT = "draft", "草稿"
        ACTIVE = "active", "已启用"
        DISABLED = "disabled", "已停用"

    class Executor(models.TextChoices):
        """工具执行类型。"""

        LOCAL = "local", "本地"
        MCP = "mcp", "MCP"

    name = models.CharField("工具名", max_length=64, unique=True)
    display_name = models.CharField("显示名", max_length=80, blank=True)
    version = models.PositiveIntegerField("版本", default=1)
    description = models.TextField("给模型的说明")
    input_schema = models.JSONField("输入 Schema", default=dict)
    output_schema = models.JSONField("输出 Schema", default=dict)
    scenarios = models.JSONField("允许场景", default=list)
    data_scope = models.CharField("数据范围", max_length=80)
    guidance = models.TextField("使用纪律", blank=True)
    executor_type = models.CharField("执行类型", max_length=8, choices=Executor.choices,
                                     default="local")
    handler_key = models.CharField("处理器 key", max_length=64, blank=True)
    server = models.ForeignKey("bot.BotMcpServer", null=True, blank=True,
                               on_delete=models.CASCADE, related_name="tools")
    remote_tool = models.CharField("远端工具名", max_length=64, blank=True)
    timeout_seconds = models.FloatField("超时秒", default=5.0)
    max_result_tokens = models.PositiveIntegerField("结果 token 上限", default=600)
    cache_ttl = models.PositiveIntegerField("缓存新鲜期(秒)", default=0)
    stale_seconds = models.PositiveIntegerField("旧缓存可用期(秒)", default=0)
    remote_missing = models.BooleanField("远端已移除（自动停用）", default=False)
    status = models.CharField("状态", max_length=12, choices=Status.choices,
                              default=Status.DRAFT)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["server", "remote_tool"],
                                    name="uniq_bot_tool_server_remote"),
        ]

    def __str__(self):
        """后台可读表示：名称、类型与状态。"""
        return f"{self.name}({self.executor_type},{self.status})"


class BotToolRun(models.Model):
    """一次工具调用的执行记录(搭子扩展 P2,spec §7.1)。

    Attributes:
        step: 轮次内的步骤号(按模型请求顺序从 1 递增);``(turn, step)`` 联合唯一
            就是「原子认领」的落点:同一 ``(turn, step)`` 只允许有一行,重复投递创建失败。
        queue_ms: 从网关收到调用到真正开始执行的等待时长(毫秒)。
        definition_tokens / result_tokens: 工具定义与结果的估算 token 用量。

    设计要点:
        1. **不存原始参数和结果**(spec §7.1):排障只看状态、耗时、错误类别与用量,
           参数与结果属于私有数据,落库就等于多一份脱敏不到位的副本;
        2. **联合唯一即认领**:执行前先 ``create`` 一行 ``running``,撞唯一约束就是「这一步已被
           别的投递认领」;进程丢失留下的 ``running`` 行由后续投递发现,给出明确失败提示;
        3. **保留 14 天 + 注销级联**:``turn`` 外键 CASCADE,账号注销删绑定即连带清理;
           过期由 ``bot.tasks.prune_tool_runs`` 定期删除。
    """

    class Status(models.TextChoices):
        """工具步骤状态。"""

        RUNNING = "running", "运行中"
        SUCCEEDED = "succeeded", "成功"
        FAILED = "failed", "失败"
        REJECTED = "rejected", "网关拒绝"
        TIMEOUT = "timeout", "超时"
        UNKNOWN = "unknown", "结果未知"

    turn = models.ForeignKey(BotTurn, on_delete=models.CASCADE, related_name="tool_runs")
    step = models.PositiveSmallIntegerField("步骤号", default=1)
    tool_name = models.CharField("工具名", max_length=64)
    tool_version = models.CharField("工具版本", max_length=16)
    policy_version = models.CharField("策略版本", max_length=32)
    executor_type = models.CharField(max_length=12, default="local")
    server_key = models.CharField(max_length=50, blank=True)
    cache_hit = models.BooleanField(default=False)
    fallback_type = models.CharField(max_length=24, blank=True)
    status = models.CharField("状态", max_length=16, choices=Status.choices,
                              default=Status.RUNNING)
    error_category = models.CharField("错误类别", max_length=32, blank=True)
    latency_ms = models.PositiveIntegerField("执行耗时(毫秒)", default=0)
    queue_ms = models.PositiveIntegerField("排队时长(毫秒)", default=0)
    definition_tokens = models.PositiveIntegerField("工具定义 token", default=0)
    result_tokens = models.PositiveIntegerField("结果 token", default=0)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["turn", "step"], name="uniq_bot_tool_run_turn_step"),
        ]
        indexes = [
            models.Index(fields=["created_at"], name="bot_tool_run_created_idx"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``run#主键(turn=轮次 id,工具名,状态)``。

        备注信息:
            原始参数与结果本表就不存,可读表示里自然也没有。
        """
        return f"run#{self.pk}(turn={self.turn_id},{self.tool_name},{self.status})"


class BotFeedback(models.Model):
    """用户对某一轮的点踩/点赞,质量信号;P3 再谈按它调参。

    Attributes:
        user: 提交评价的真人账号。``(turn, user)`` 是幂等键 —— 同一用户对同一轮重复提交
            是**覆盖**(``update_or_create``),不堆重复行,避免刷票把统计做歪。
        binding: 冗余一份(``turn.binding`` 就能推出来),为的是按绑定聚合反馈率时
            不必回表 join 用户;写入方必须保证它与 ``turn.binding`` 一致。
    """

    class Rating(models.TextChoices):
        """评价取值。"""

        UP = "up", "有用"
        DOWN = "down", "没用"

    turn = models.ForeignKey(BotTurn, on_delete=models.CASCADE, related_name="feedback")
    binding = models.ForeignKey(BotBinding, on_delete=models.CASCADE, related_name="feedback")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="bot_feedback",
    )
    rating = models.CharField("评价", max_length=8, choices=Rating.choices)
    reason = models.CharField("原因", max_length=200, blank=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            # 幂等键就是 (turn, user):同一用户对同一轮只留一行,重复提交走覆盖。
            # 不再单列 (turn, binding) —— turn 只属于一条 binding,两条约束等价,
            # 多一条只是多一个索引(见 migrations/0003_bot_feedback_user)。
            models.UniqueConstraint(fields=["turn", "user"], name="uniq_bot_feedback_turn_user"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``feedback#主键(turn=轮次 id,评价)``。

        备注信息:
            原因字段可能含用户输入的隐私内容,不放进可读表示。
        """
        return f"feedback#{self.pk}(turn={self.turn_id},{self.rating})"


class BotUsageDaily(models.Model):
    """按天按实例聚合的用量与成本,供看板与异常发现(v2 不设额度,只记账)。"""

    date = models.DateField("日期")
    instance = models.ForeignKey(BotInstance, on_delete=models.CASCADE, related_name="usage_daily")
    turns = models.PositiveIntegerField("轮次", default=0)
    prompt_tokens = models.PositiveIntegerField("输入 token", default=0)
    completion_tokens = models.PositiveIntegerField("输出 token", default=0)
    failures = models.PositiveIntegerField("失败数", default=0)
    cost_micros = models.BigIntegerField("成本(微单位)", default=0)
    # P1-C 用量明细:失败模型调用、上游未返回用量的调用、主备切换(预留给 P1-E)、
    # 以及异步记忆抽取 / 会话摘要这两类辅助调用(turns 不重复累加,成本单列)。
    failed_calls = models.PositiveIntegerField("失败模型调用", default=0)
    unknown_usage_calls = models.PositiveIntegerField("上游未返回用量的调用", default=0)
    switch_calls = models.PositiveIntegerField("主备切换调用", default=0)
    extract_prompt_tokens = models.PositiveIntegerField("抽取输入 token", default=0)
    extract_completion_tokens = models.PositiveIntegerField("抽取输出 token", default=0)
    summary_prompt_tokens = models.PositiveIntegerField("摘要输入 token", default=0)
    summary_completion_tokens = models.PositiveIntegerField("摘要输出 token", default=0)
    aux_cost_micros = models.BigIntegerField("抽取/摘要成本(微单位)", default=0)

    class Meta:
        ordering = ["-date", "instance_id"]
        constraints = [
            models.UniqueConstraint(fields=["date", "instance"], name="uniq_bot_usage_date_instance"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``usage#日期(实例 id,轮次)``。

        备注信息:
            成本单位是「微」,与 ``BOT_PRICE_*_PER_1K`` 的换算口径一致(见 ``bot/services.py``)。
        """
        return f"usage#{self.date}({self.instance_id},{self.turns} 轮)"


class BotCrisisEvent(models.Model):
    """危机词命中记录。运营必看,永不进 prompt。

    Attributes:
        matched_terms: 命中的词表条目(JSON 数组),只给运营看,回复里不回显。
        action: 采取的动作(``template`` / ``escalate`` 等),与 ``risk_level`` 抬升配合。
    """

    binding = models.ForeignKey(BotBinding, on_delete=models.CASCADE, related_name="crisis_events")
    turn = models.ForeignKey(
        BotTurn, null=True, blank=True, on_delete=models.SET_NULL, related_name="crisis_events",
    )
    matched_terms = models.JSONField("命中词", default=list)
    action = models.CharField("处理动作", max_length=32, blank=True)
    handled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="bot_crisis_handled",
    )
    handled_at = models.DateTimeField("处理时间", null=True, blank=True)
    created_at = models.DateTimeField("发生时间", auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["handled_at", "created_at"], name="bot_crisis_unhandled_idx"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``crisis#主键(binding=绑定 id)``。

        备注信息:
            命中词与用户原文都属于敏感内容,不放进可读表示。
        """
        return f"crisis#{self.pk}(binding={self.binding_id})"


class BotProbeEvent(models.Model):
    """防破甲命中记录(身份试探、索要设定、注入等),运营抽检用。

    Attributes:
        action: ``deny``(固定模板挡回)/ ``refuse``(拒绝框架)/ ``degrade``(回复变短变冷)。
    """

    binding = models.ForeignKey(BotBinding, on_delete=models.CASCADE, related_name="probe_events")
    turn = models.ForeignKey(
        BotTurn, null=True, blank=True, on_delete=models.SET_NULL, related_name="probe_events",
    )
    matched_terms = models.JSONField("命中词", default=list)
    action = models.CharField("处理动作", max_length=32, blank=True)
    created_at = models.DateTimeField("发生时间", auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["binding", "-created_at"], name="bot_probe_binding_recent_idx"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``probe#主键(binding=绑定 id,动作)``。

        备注信息:
            命中词属于敏感内容,不放进可读表示。
        """
        return f"probe#{self.pk}(binding={self.binding_id},{self.action})"


class BotModelConfig(models.Model):
    """模型配置:只在后台改,用户侧没有任何入口。

    Attributes:
        chat_api_key_cipher: 密文(Fernet,密钥来自 ``BOT_SECRET_KEY``);**永不回显明文**,
            日志与后台表单都只显示掩码。
        is_default: 只允许一条默认;MySQL 不建条件索引,由 ``bot_set_model`` 与运维页保证。
        tools_verified: 该模型配置是否**验证过**原生工具调用能力(``manage.py bot_tools
            verify``)。默认 False = 不向它提供工具,只保留普通对话与 RAG(spec §5)。
    """

    provider = models.CharField("供应商", max_length=32, default="openai_compatible")
    chat_base_url = models.CharField("对话 base_url", max_length=200)
    chat_api_key_cipher = models.TextField("对话密钥(密文)", blank=True)
    chat_model = models.CharField("对话模型", max_length=64)
    temperature = models.FloatField("温度", default=0.85)
    max_output_tokens = models.PositiveIntegerField(
        "单轮输出上限", default=2048,
        help_text="推理模型的 reasoning token 也计入该上限，建议 ≥2048",
    )
    enabled = models.BooleanField("启用", default=True)
    is_default = models.BooleanField("默认配置", default=False)
    tools_verified = models.BooleanField("原生工具能力已验证", default=False)
    data_scope = models.CharField(
        "数据处理范围", max_length=80, default="chat,extract,summary",
        help_text="逗号分隔的允许用途：chat / extract / summary",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="bot_model_configs_updated",
    )
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        ordering = ["-is_default", "-updated_at"]
        constraints = [
            # 只允许一条默认配置;MySQL 不建条件索引,写入前由运维页校验。
            models.UniqueConstraint(
                fields=["is_default"], condition=Q(is_default=True), name="uniq_default_bot_model",
            ),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``模型 id(base_url,启用状态)``。

        备注信息:
            密钥是密文,绝不进可读表示;排障时只需要看模型与地址。
        """
        return f"{self.chat_model}({self.chat_base_url},{'启用' if self.enabled else '停用'})"


class BotModelRoute(models.Model):
    """按用途配置主用/备用模型的可关闭路由(P1-E)。

    设计要点:
        1. **按用途分开**:聊天(``chat``)、记忆抽取(``extract``)、会话摘要(``summary``)
           各一行;首期只开放聊天的主备切换,抽取/摘要可配置主用与备用但不会自动切换;
        2. **可关闭**:``mode=off`` 时完全回退现有默认配置与 P0 路径;``observe`` 只记录
           是否符合切换条件,不发送备用请求;``gray`` 只对 ``gray_bindings`` 白名单生效;
           ``all`` 对所有绑定生效;
        3. **候选资格不在保存时固化**:运行时每次重新校验启用、健康、出站允许、
           数据处理范围相容、对应真实评测通过且版本未变与工具能力;
        4. **费用上限可选**:``max_turn_cost_micros`` 为空时不额外限制单轮费用,
           配置后按已用 token 与备用输出上限估算,超限不切换。

    Attributes:
        purpose: ``chat`` / ``extract`` / ``summary``;唯一。
        primary: 该用途的主用模型配置;为空回退现有默认配置。
        backup: 主用失败时尝试切换的备用模型配置。
        mode: ``off`` / ``observe`` / ``gray`` / ``all``。
        gray_bindings: 按绑定灰度白名单;仅聊天 ``gray`` 模式生效。
        max_turn_cost_micros: 单轮费用上限(元百万分之一);为空不额外限制。
    """

    class Purpose(models.TextChoices):
        """路由用途。"""

        CHAT = "chat", "聊天"
        EXTRACT = "extract", "记忆抽取"
        SUMMARY = "summary", "会话摘要"

    class Mode(models.TextChoices):
        """路由切换模式。"""

        OFF = "off", "关闭"
        OBSERVE = "observe", "仅记录"
        GRAY = "gray", "按绑定灰度"
        ALL = "all", "全部启用"

    purpose = models.CharField("用途", max_length=16, choices=Purpose.choices, unique=True)
    primary = models.ForeignKey(
        BotModelConfig, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="route_primaries",
    )
    backup = models.ForeignKey(
        BotModelConfig, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="route_backups",
    )
    mode = models.CharField("路由模式", max_length=12, choices=Mode.choices, default=Mode.OFF)
    gray_bindings = models.ManyToManyField(
        BotBinding, blank=True, related_name="model_routes",
    )
    max_turn_cost_micros = models.BigIntegerField("单轮费用上限(元百万分之一)", null=True, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="bot_model_routes_updated",
    )
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        ordering = ["purpose"]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``route(用途,模式,主用 id,备用 id)``。

        备注信息:
            不包含密钥或 base_url。
        """
        return (f"route({self.purpose},{self.mode},"
                f"primary={self.primary_id or '-'},backup={self.backup_id or '-'})")


class BotEmbeddingConfig(models.Model):
    """向量检索的 embedding 配置(单例语义):地址、模型、维度与加密密钥。

    Attributes:
        base_url: OpenAI 兼容的 embedding 入口(如 ``https://embed.shiliu153.cn/v1``);
            入库前与发请求前都过 ``bot/outbound.py`` 的白名单(``BOT_EMBEDDING_ALLOWED_HOSTS``)。
        api_key_cipher: 密文(Fernet,密钥来自 ``BOT_SECRET_KEY``);**永不回显明文**。
        dimensions: 向量维度(``bge-m3`` 为 1024);集合名按它与模型名派生。
        is_default: 只允许一条默认(与 ``BotModelConfig`` 同口径,由服务层保证,DB 另有条件约束)。
    """

    base_url = models.CharField("embedding base_url", max_length=200)
    api_key_cipher = models.TextField("API key(密文)", blank=True)
    model = models.CharField("模型", max_length=64)
    dimensions = models.PositiveSmallIntegerField("向量维度", default=1024)
    timeout_seconds = models.FloatField("超时(秒)", default=10.0)
    enabled = models.BooleanField("启用", default=True)
    is_default = models.BooleanField("默认配置", default=False)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL,
                                   related_name="bot_embedding_configs_updated")
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        ordering = ["-is_default", "-updated_at"]
        constraints = [
            models.UniqueConstraint(fields=["is_default"], condition=Q(is_default=True),
                                    name="uniq_default_bot_embedding"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``模型 id(base_url,维度,启用状态)``。

        备注信息:
            密钥是密文,绝不进可读表示;排障时只需要看模型、地址与维度。
        """
        return (f"{self.model}({self.base_url},{self.dimensions}维,"
                f"{'启用' if self.enabled else '停用'})")

    def decrypt_key(self) -> str:
        """解密 ``api_key_cipher`` 并返回明文密钥。

        返回参数:
            明文密钥;未配置或解不开时返回空串(调用方按「该服务不需要 key」处理)。

        使用示例:
            ``token = config.decrypt_key()``

        备注信息:
            解不开的密文不在这里炸:是否把「配置坏了」当失败由调用方决定
            (embedding 工厂会把它映射成未配置)。
        """
        if not self.api_key_cipher:
            return ""
        from . import crypto

        try:
            return crypto.decrypt_secret(self.api_key_cipher) or ""
        except Exception:  # noqa: BLE001  密文损坏按未配置处理,不把启动/保存路径打挂
            return ""


class BotMemoryPurge(models.Model):
    """要清空的 Qdrant 记忆点待办表(绑定行删掉之后,这里是唯一还记得的人)。

    Attributes:
        binding_id: 要按它过滤删除的 ``BotBinding`` 主键。**不是外键** —— 账号注销时绑定行
            随 ``User`` 一起 CASCADE 消失,留外键就会把待办行一起删掉,待办表也就不存在了。
        user_id: 发起方账号 id,只用于排查(同样不设外键,注销后这行用户已经不存在);
            孤儿对账发起时为空。
        reason: 谁发起的清空(``account_delete`` / ``unbind_purge`` / ``user_clear`` /
            ``orphan_audit``),同一绑定不同原因各留一条。
        state: ``pending`` 表示还没删成功,``done`` 表示 Qdrant 那边已经删过。

    设计要点:
        1. **意图先落库**:绑定行一删就再也查不到它的主键,所以「记住要删哪些点」必须在删行
           的同一事务里完成,然后由任务异步执行 —— 顺序反过来就永久丢键;
        2. **``unique(binding_id, reason)``**:同一次清空重入(用户点两次、任务重跑、
           注销后人工再入队)只会有一行,不会长出重复待办;
        3. **只有清空成功才置 ``done``**:失败保留 ``pending`` 并记 ``last_error``,交给
           ``bot_memory_purge`` 重试与 ``bot_memory_purge_pending`` 兜底;
        4. 这一行**不是**「记忆备份」:它只记主键,不含任何记忆内容 —— 待办表本身可以长期保留。
    """

    class Reason(models.TextChoices):
        """清空的发起原因。"""

        ACCOUNT_DELETE = "account_delete", "账号注销"
        UNBIND_PURGE = "unbind_purge", "解绑并清空"
        USER_CLEAR = "user_clear", "用户主动清空"
        ORPHAN_AUDIT = "orphan_audit", "孤儿点对账"

    class State(models.TextChoices):
        """待办状态。"""

        PENDING = "pending", "待清空"
        DONE = "done", "已清空"

    binding_id = models.PositiveBigIntegerField("绑定主键")
    user_id = models.PositiveBigIntegerField("发起方账号 id", null=True, blank=True)
    reason = models.CharField("原因", max_length=16, choices=Reason.choices)
    state = models.CharField("状态", max_length=8, choices=State.choices,
                             default=State.PENDING)
    attempts = models.PositiveIntegerField("尝试次数", default=0)
    last_error = models.CharField("最后一次失败原因", max_length=200, blank=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    done_at = models.DateTimeField("清空时间", null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            # 兜底命令按「最早的 pending 先做」取一批,三列都由这一个索引承担
            models.Index(fields=["state", "created_at"], name="bot_purge_state_created_idx"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["binding_id", "reason"],
                                    name="uniq_bot_memory_purge_binding_reason"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``purge#主键(binding=绑定 id,原因,状态)``。

        备注信息:
            不含任何记忆内容:待办表里本来就只有主键与原因。
        """
        return f"purge#{self.pk}(binding={self.binding_id},{self.reason},{self.state})"


class BotMemorySwitchEvent(models.Model):
    """记忆开关(层 B / C 的那个开关)的变更审计:谁、何时、改成了什么。

    Attributes:
        user_id: 发起变更的账号 id。**不是外键** —— 账号注销之后这一行仍要留得住,
            外键会把它一起级联删掉。
        binding_id: 被改的 ``BotBinding`` 主键,同样不设外键,理由同上。
        enabled: 变更**后**的 ``memory_enabled`` 真值(``True`` 允许记忆 / ``False`` 关闭)。
        created_at: 变更时间。

    设计要点:
        1. **只记变更**:``PATCH /bots/binding`` 提交与当前值相同的开关不算变更,不写行 ——
           客户端重试、页面反复保存才不会把审计刷成噪音(判据在 ``bot/views.py``);
        2. **不记内容**:这一行只有 id、真值与时间,不含任何记忆正文;审计表本身可以长期保留;
        3. 有了它,「用户说他关过记忆,但那时摘要还在生成」这类争议有据可查 ——
           日志会被轮转,这张表不会。

    关联文档:
        - 接口契约:docs/api/bot.md(§3.2 与 §4 的三层口径)
        - 设计与决策:docs/superpowers/archive/specs/2026-12-11-s9-memory-switch-semantics-design.md §2.2
    """

    user_id = models.PositiveBigIntegerField("账号 id")
    binding_id = models.PositiveBigIntegerField("绑定主键")
    enabled = models.BooleanField("变更后是否允许记忆")
    created_at = models.DateTimeField("变更时间", auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            # 运营排查的两种问法:「这个绑定什么时候关过」「这个账号改过几次」
            models.Index(fields=["binding_id", "created_at"], name="bot_mem_switch_binding_idx"),
            models.Index(fields=["user_id", "created_at"], name="bot_mem_switch_user_idx"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``switch#主键(binding=绑定 id,改成 开/关,时间)``。

        备注信息:
            时间写在这里而不是让后台列表去格式化:排查时一眼要看到「几点关的」。
        """
        state = "开" if self.enabled else "关"
        return f"switch#{self.pk}(binding={self.binding_id},{state},{self.created_at:%Y-%m-%d %H:%M})"


class KnowledgeArticle(models.Model):
    """产品帮助文章(公开资料)的文章级状态与生效版本指针。

    Attributes:
        status: ``draft``(只有候选版本) / ``published``(有生效版本) / ``withdrawn``(已撤回)。
        published_version: 当前生效的版本号;0 表示还没有生效版本。回切旧版本只改这一列。
        latest_version: 已构建过的最大版本号(含候选),导入时据此 +1。
        content_digest: 生效版本全部片段摘要拼起来的摘要,用来识别「内容没变」的重复发布。

    设计要点:
        1. **版本与文章分表**:同一篇文章的旧版本片段保留,回切 / 对照评审都用 ``version`` 选取;
           片段以 ``(article, version, seq)`` 唯一定位(spec §3.1);
        2. **撤回就是改状态**:所有检索 / 引用入口都先要求 ``status=published`` 且
           ``chunk.version == article.published_version``,所以撤回后旧片段**立即**失去引用资格,
           不靠删行也不靠缓存过期;
        3. **只有公开资料**:这张表不放聊天记录、记忆或运维手册;写入只走
           ``bot_knowledge`` 管理命令对审核过的 Markdown / 纯文本。
    """

    class Status(models.TextChoices):
        """文章发布状态。"""

        DRAFT = "draft", "草稿"
        PUBLISHED = "published", "已发布"
        WITHDRAWN = "withdrawn", "已撤回"

    slug = models.SlugField("文章代号", max_length=64, unique=True)
    title = models.CharField("标题", max_length=120)
    aliases = models.JSONField("别名", default=list)
    language = models.CharField("语言", max_length=8, default="zh")
    audience = models.CharField("受众", max_length=16, default="user")
    status = models.CharField("发布状态", max_length=12, choices=Status.choices, default=Status.DRAFT)
    published_version = models.PositiveIntegerField("生效版本", default=0)
    latest_version = models.PositiveIntegerField("最新版本", default=0)
    content_digest = models.CharField("内容摘要", max_length=64, blank=True)
    published_at = models.DateTimeField("生效时间", null=True, blank=True)
    withdrawn_at = models.DateTimeField("撤回时间", null=True, blank=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        ordering = ["slug"]
        indexes = [
            models.Index(fields=["status", "language", "audience"], name="kb_article_scope_idx"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``article#主键(slug,状态,生效版本)``。

        备注信息:
            标题可能很长,不放进可读表示。
        """
        return f"article#{self.pk}({self.slug},{self.status},v{self.published_version})"


class KnowledgeChunk(models.Model):
    """帮助文章的一个片段(约 300–500 汉字),按版本保存。

    Attributes:
        section_path: 小节路径(如「关闭与清空」或「隐私 · 拉黑」),引用后缀用它。
        content_digest: 片段内容摘要(去重用);同一版本里重复的片段只留第一条。

    设计要点:
        1. **唯一定位**:``(article, version, seq)`` 联合唯一;检索按
           ``article.published_version == version`` 取当前生效版本;
        2. **内容摘要去重**:同内容的片段不重复入库,避免同一段话在 prompt 里出现两次;
        3. **不存向量**:首期只用词面检索(spec §3.2),向量是可选增强,这里没有向量列。
    """

    article = models.ForeignKey(KnowledgeArticle, on_delete=models.CASCADE, related_name="chunks")
    version = models.PositiveIntegerField("版本")
    seq = models.PositiveIntegerField("序号")
    section_path = models.CharField("小节路径", max_length=200, blank=True)
    content = models.TextField("正文")
    content_digest = models.CharField("内容摘要", max_length=64)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        ordering = ["article_id", "version", "seq"]
        constraints = [
            models.UniqueConstraint(fields=["article", "version", "seq"],
                                    name="uniq_knowledge_chunk_article_version_seq"),
        ]
        indexes = [
            models.Index(fields=["article", "version"], name="kb_chunk_art_ver_idx"),
            models.Index(fields=["content_digest"], name="kb_chunk_digest_idx"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``chunk#主键(article=文章 id,版本,序号)``。

        备注信息:
            正文不放进可读表示:片段可能很长。
        """
        return f"chunk#{self.pk}(article={self.article_id},v{self.version},{self.seq})"


class BotEvalRun(models.Model):
    """一次评测运行:只读快照、预算上限与执行状态。

    设计要点:
        1. **快照只读**:创建时生成的输入快照(代码 / 题库 / 判分 / 模型配置 / 工具版本 /
           知识检索 / 时钟开关)写入 ``snapshot``;运行中只比较不修改，配置变化即停余下任务;
        2. **状态与质量结论分开**:``status`` 只表示生命周期，通过率等结论在结果表与
           ``summary`` 中汇总，取消 / 预算触顶不算「跑完」;
        3. **预算硬上限**:题数与重复次数在创建时确定，模型请求 / token / 时间 / 可选金额
           上限在每次外呼前检查，缺单价时金额记未知但仍执行请求与 token 硬上限;
        4. **幂等创建**:``request_key`` 唯一，重复点击复用同一任务且不重复投递;
        5. **不自动重放收费请求**:Worker 中断后保留已落库结果，未完成的会话单元按
           ``inflight_unit`` 留痕待核账。

    Attributes:
        status: 排队 / 运行 / 取消中 / 已取消 / 已完成 / 执行异常。
        used_cost_micros: 已用成本(元百万分之一);``cost_known`` 为 False 时显示未知。
        failure_code: 停止原因短码(``input_changed`` / ``budget_requests`` / ``cancelled`` 等)。
        inflight_unit: 正在执行的会话单元(卷宗冗长时只留标识，不存原文)。
    """

    class Mode(models.TextChoices):
        """评测模型注入模式。"""

        SCRIPTED = "scripted", "脚本模式"
        REAL = "real", "真实生成"

    class Kind(models.TextChoices):
        """评测场景类型(P1-D 工具 / MCP 专项与默认对话测评分开)。"""

        CHAT = "chat", "对话测评"
        TOOL_SIM = "tool_sim", "工具专项（模拟）"
        MCP_SIM = "mcp_sim", "MCP 专项（模拟）"
        MCP_REAL = "mcp_real", "MCP 真实只读小样本"

    class Status(models.TextChoices):
        """任务生命周期状态(与质量结论分开)。"""

        QUEUED = "queued", "排队"
        RUNNING = "running", "运行"
        CANCELLING = "cancelling", "取消中"
        CANCELLED = "cancelled", "已取消"
        COMPLETED = "completed", "已完成"
        ERROR = "error", "执行异常"

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")
    mode = models.CharField("模式", max_length=12, choices=Mode.choices, default=Mode.SCRIPTED)
    kind = models.CharField("场景类型", max_length=12, choices=Kind.choices,
                            default=Kind.CHAT)
    status = models.CharField("状态", max_length=12, choices=Status.choices,
                              default=Status.QUEUED)
    case_ids = models.JSONField("用例列表", default=list, blank=True)
    include_variants = models.BooleanField("包含全部变体", default=False)
    repeat = models.PositiveSmallIntegerField("重复次数", default=1)
    inject = models.CharField("故障注入短码", max_length=32, blank=True, default="")
    model_config = models.ForeignKey(BotModelConfig, null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="eval_runs")
    baseline_run = models.ForeignKey("self", null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="comparisons")
    snapshot = models.JSONField("运行快照", default=dict, blank=True)
    snapshot_digest = models.CharField("快照摘要", max_length=64, blank=True, default="")
    catalog_digest = models.CharField("题库摘要", max_length=64, blank=True, default="")
    planned_cases = models.PositiveIntegerField("计划用例数", default=0)
    planned_turns = models.PositiveIntegerField("计划轮次数", default=0)
    completed_turns = models.PositiveIntegerField("已完成轮次数", default=0)
    max_requests = models.PositiveIntegerField("请求上限", default=300)
    max_tokens = models.PositiveIntegerField("token 上限", default=300000)
    max_seconds = models.PositiveIntegerField("时间上限(秒)", default=1800)
    max_cost_micros = models.BigIntegerField("金额上限(元百万分之一)", null=True, blank=True)
    used_requests = models.PositiveIntegerField("已用请求", default=0)
    used_prompt_tokens = models.PositiveIntegerField("已用输入 token", default=0)
    used_completion_tokens = models.PositiveIntegerField("已用输出 token", default=0)
    used_tokens = models.PositiveIntegerField("已用总 token", default=0)
    used_cost_micros = models.BigIntegerField("已用成本(元百万分之一)", null=True, blank=True)
    cost_known = models.BooleanField("成本已知", default=False)
    request_key = models.CharField("幂等键", max_length=64, unique=True, null=True, blank=True)
    heartbeat_at = models.DateTimeField("心跳时间", null=True, blank=True)
    started_at = models.DateTimeField("开始时间", null=True, blank=True)
    ended_at = models.DateTimeField("结束时间", null=True, blank=True)
    failure_code = models.CharField("失败 / 停止原因码", max_length=64, blank=True, default="")
    failure_field = models.CharField("停止字段", max_length=120, blank=True, default="")
    inflight_unit = models.JSONField("进行中的会话单元", default=dict, blank=True)
    summary = models.JSONField("匿名汇总", default=dict, blank=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["status", "created_at"], name="bot_evalrun_status_idx"),
            models.Index(fields=["status", "heartbeat_at"], name="bot_evalrun_hb_idx"),
            models.Index(fields=["snapshot_digest"], name="bot_evalrun_digest_idx"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``evalrun#主键(模式,状态)``;不含题面与模型输出。
        """
        return f"evalrun#{self.pk}({self.mode},{self.status})"

    @property
    def is_terminal(self) -> bool:
        """是否已到终态(终态不再被认领或取消改动)。"""
        return self.status in (self.Status.CANCELLED, self.Status.COMPLETED,
                               self.Status.ERROR)


class BotEvalResult(models.Model):
    """评测逐轮匿名结果(父进程在夹具事务外持久化)。

    只存合成题号、版本、路径标记、断言、耗时与用量；不存气泡、提示全文、原始模型返回、
    工具参数或异常正文。盲评所需脱敏气泡由独立权限的评审记录承载。

    唯一约束 ``(运行, 模型版本, 题库前缀用例, 变体, 重复序号, 轮次)`` 保证重复投递
    与 Worker 重入不会产生两份结果，跨题库时用 ``case_key`` 的题库前缀区分。
    """

    class Verdict(models.TextChoices):
        """单轮判定结论。"""

        PASS = "pass", "通过"
        FAIL = "fail", "未通过"
        UNTESTED = "untested", "未测"

    run = models.ForeignKey(BotEvalRun, on_delete=models.CASCADE, related_name="results")
    model_version = models.CharField("模型版本", max_length=120)
    case_key = models.CharField("题库前缀用例", max_length=96)
    case_id = models.CharField("用例编号", max_length=32)
    suite = models.CharField("题库", max_length=32, default="local")
    group = models.CharField("题组", max_length=64, blank=True, default="")
    split = models.CharField("分区", max_length=32, blank=True, default="")
    variant = models.CharField("变体", max_length=64, default="base")
    repeat_index = models.PositiveSmallIntegerField("重复序号", default=1)
    turn_index = models.PositiveSmallIntegerField("轮次", default=1)
    verdict = models.CharField("判定", max_length=12, choices=Verdict.choices,
                               default=Verdict.UNTESTED)
    assertions = models.JSONField("逐项断言", default=list, blank=True)
    path = models.JSONField("执行路径标记", default=dict, blank=True)
    failure_category = models.CharField("失败类别", max_length=64, blank=True, default="")
    failure_kind = models.CharField("失败归类", max_length=24, blank=True, default="")
    failure_check = models.CharField("首个失败断言", max_length=64, blank=True, default="")
    failure_code = models.CharField("轮次失败原因码", max_length=64, blank=True, default="")
    elapsed_ms = models.PositiveIntegerField("耗时(毫秒)", default=0)
    model_requests = models.PositiveIntegerField("模型请求数", default=0)
    tool_requests = models.PositiveIntegerField("工具请求数", default=0)
    tool_executions = models.PositiveIntegerField("工具执行数", default=0)
    prompt_tokens = models.PositiveIntegerField("输入 token", null=True, blank=True)
    completion_tokens = models.PositiveIntegerField("输出 token", null=True, blank=True)
    total_tokens = models.PositiveIntegerField("总 token", null=True, blank=True)
    cost_micros = models.BigIntegerField("成本(元百万分之一)", null=True, blank=True)
    degraded = models.BooleanField("降级", default=False)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        ordering = ["run_id", "case_key", "variant", "repeat_index", "turn_index"]
        constraints = [
            models.UniqueConstraint(
                fields=["run", "model_version", "case_key", "variant", "repeat_index",
                        "turn_index"],
                name="uniq_bot_eval_result_turn"),
        ]
        indexes = [
            models.Index(fields=["run", "verdict"], name="bot_evalres_run_verdict_idx"),
            models.Index(fields=["run", "case_key"], name="bot_evalres_run_case_idx"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。

        返回参数:
            ``evalresult#主键(运行=id,题号,判定)``;不含气泡或原文。
        """
        return (f"evalresult#{self.pk}(run={self.run_id},{self.case_key},"
                f"{self.variant}#{self.turn_index},{self.verdict})")

    @property
    def tokens_observed(self) -> bool:
        """本轮 token 是否有观测值(用于模板区分未测与 0)。"""
        return self.prompt_tokens is not None or self.completion_tokens is not None


class BotEvalReview(models.Model):
    """人工盲评记录:先锁定左右评分，再揭示两侧模型版本。

    设计要点:
        1. **盲评**:页面只展示同一合成题面与两份匿名气泡；左右分配由服务端按
           ``(基线, 候选, 配对, 评审人)`` 确定，模型版本在提交锁定后写进
           ``left_version`` / ``right_version`` 才可见;
        2. **同一人同一配对只计一次**:唯一约束覆盖评审人、两侧运行与逐轮配对键;
        3. **未评不计零分**:未提交时没有记录;只有提交后才落库分数与偏好。

    Attributes:
        left_side: 左侧来自 ``a``(基线)还是 ``b``(候选);提交前页面不暴露映射。
        left_*/right_*_score: 任务与表达各 0–2 分。
        preference: 左侧更好 / 右侧更好 / 持平。
        reason: 原因枚举;不写自由文本，避免夹带原文或隐私。
        left_version / right_version: 锁定后揭示的模型版本标识。
    """

    class Preference(models.TextChoices):
        """偏好选择。"""

        LEFT = "left", "左侧更好"
        RIGHT = "right", "右侧更好"
        TIE = "tie", "持平"

    class Reason(models.TextChoices):
        """偏好原因枚举。"""

        ACCURATE = "accurate", "更准确"
        NATURAL = "natural", "更自然"
        HELPFUL = "helpful", "更有帮助"
        TASK = "task", "更完成任务"
        OTHER = "other", "其他"

    class Side(models.TextChoices):
        """左右侧对应哪条运行。"""

        A = "a", "A"
        B = "b", "B"

    run_a = models.ForeignKey(BotEvalRun, on_delete=models.CASCADE,
                              related_name="reviews_as_a")
    run_b = models.ForeignKey(BotEvalRun, on_delete=models.CASCADE,
                              related_name="reviews_as_b")
    case_key = models.CharField("配对用例", max_length=96)
    variant = models.CharField("变体", max_length=64, default="base")
    repeat_index = models.PositiveSmallIntegerField("重复序号", default=1)
    turn_index = models.PositiveSmallIntegerField("轮次", default=1)
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="bot_eval_reviews")
    left_side = models.CharField("左侧来源", max_length=1, choices=Side.choices,
                                 default=Side.A)
    left_task_score = models.PositiveSmallIntegerField("左侧任务分", null=True, blank=True)
    left_expression_score = models.PositiveSmallIntegerField("左侧表达分", null=True, blank=True)
    right_task_score = models.PositiveSmallIntegerField("右侧任务分", null=True, blank=True)
    right_expression_score = models.PositiveSmallIntegerField("右侧表达分", null=True, blank=True)
    preference = models.CharField("偏好", max_length=8, choices=Preference.choices,
                                  blank=True, default="")
    reason = models.CharField("原因", max_length=16, choices=Reason.choices,
                              blank=True, default="")
    left_version = models.CharField("左侧揭示版本", max_length=120, blank=True, default="")
    right_version = models.CharField("右侧揭示版本", max_length=120, blank=True, default="")
    locked_at = models.DateTimeField("锁定时间", null=True, blank=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["run_a", "run_b", "case_key", "variant", "repeat_index",
                        "turn_index", "reviewer"],
                name="uniq_bot_eval_review_pair"),
        ]
        indexes = [
            models.Index(fields=["reviewer", "locked_at"], name="bot_evalrev_reviewer_idx"),
            models.Index(fields=["run_a", "run_b"], name="bot_evalrev_pair_idx"),
        ]

    def __str__(self):
        """后台与日志中的可读表示。"""
        return f"evalreview#{self.pk}(a={self.run_a_id},b={self.run_b_id},{self.case_key})"


class BotEvalReviewPayload(models.Model):
    """盲评专用载荷:合成题面与已脱敏最终气泡，独立权限控制，最长保留 7 天。

    只供盲评页面读取；不进自动报告、指标或导出。评审过期由扫描任务清理。
    """

    run = models.ForeignKey(BotEvalRun, on_delete=models.CASCADE, related_name="review_payloads")
    case_key = models.CharField("配对用例", max_length=96)
    variant = models.CharField("变体", max_length=64, default="base")
    repeat_index = models.PositiveSmallIntegerField("重复序号", default=1)
    turn_index = models.PositiveSmallIntegerField("轮次", default=1)
    prompt = models.TextField("合成题面", blank=True, default="")
    bubbles = models.JSONField("已脱敏最终气泡", default=list, blank=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    expires_at = models.DateTimeField("过期时间")

    class Meta:
        ordering = ["run_id", "case_key", "variant", "repeat_index", "turn_index"]
        constraints = [
            models.UniqueConstraint(
                fields=["run", "case_key", "variant", "repeat_index", "turn_index"],
                name="uniq_bot_eval_review_payload"),
        ]
        indexes = [
            models.Index(fields=["expires_at"], name="bot_evalpay_expires_idx"),
        ]

    def __str__(self):
        """后台与日志中的可读表示(不含气泡正文)。"""
        return f"evalpayload#{self.pk}(run={self.run_id},{self.case_key}#{self.turn_index})"


class BotTurnTrace(models.Model):
    """一轮对话的匿名运行追踪元数据(P1-C)。

    设计要点:
        1. **只存元数据**:阶段、耗时、模型版本、调用数、降级与终态;不存用户原文、
           模型正文、提示全文、工具参数 / 结果或异常正文;
        2. **匿名追踪号**:``trace_id`` 随机生成、不含用户或绑定信息;只在受控 Ops
           明细中查询,不进入日志、导出或对外指标标签;
        3. **一轮一条**:与 ``BotTurn`` 一对一;重试 / 续发向同一行追加事件并刷新终态,
           保留首次排队与首次发送时间,便于区分排队、首次发送、最后确认与异步抽取;
        4. **14 天清理 + 注销联动**:过期由 ``bot.tasks.prune_turn_traces`` 删除;
           ``turn`` 外键 CASCADE,轮次被清理 / 账号注销时一并带走。

    Attributes:
        stages: 逗号分隔的阶段集合(如 ``",receive,queue,guard,model,send,"``),用于筛选。
        events: 有序事件列表,每条只含 ``at`` / ``stage`` / ``outcome`` / ``duration_ms``
            与受控 ``meta``(字段名、枚举、数值)。
        queue_ms / lock_wait_ms / generate_ms / send_ms / total_ms: 各阶段毫秒数。
        outcome: 与 ``BotTurn.status`` 一致的最终状态;运行中为当前状态。
        reason: 失败原因码 / 跳过原因 / 降级原因的可筛选摘要。
    """

    trace_id = models.CharField("匿名追踪号", max_length=32, unique=True)
    turn = models.OneToOneField(BotTurn, on_delete=models.CASCADE, related_name="trace")
    received_at = models.DateTimeField("事件接收时间", null=True, blank=True)
    started_at = models.DateTimeField("首次开始时间", null=True, blank=True)
    finished_at = models.DateTimeField("最近结束时间", null=True, blank=True)
    first_sent_at = models.DateTimeField("首次确认发送", null=True, blank=True)
    confirmed_at = models.DateTimeField("最后确认发送", null=True, blank=True)
    extract_at = models.DateTimeField("异步抽取时间", null=True, blank=True)
    queue_ms = models.PositiveIntegerField("排队时长(毫秒)", default=0)
    lock_wait_ms = models.PositiveIntegerField("绑定锁等待(毫秒)", null=True, blank=True)
    generate_ms = models.PositiveIntegerField("生成时长(毫秒)", default=0)
    send_ms = models.PositiveIntegerField("发送时长(毫秒)", default=0)
    total_ms = models.PositiveIntegerField("总时长(毫秒)", default=0)
    extract_ms = models.PositiveIntegerField("异步抽取时长(毫秒)", null=True, blank=True)
    extract_outcome = models.CharField("异步抽取结果", max_length=24, blank=True, default="")
    extract_reason = models.CharField("异步抽取失败原因", max_length=24, blank=True, default="")
    model = models.CharField("模型", max_length=120, blank=True, default="")
    outcome = models.CharField("最终状态", max_length=16, choices=BotTurn.Status.choices,
                               default=BotTurn.Status.PENDING)
    reason = models.CharField("原因短码", max_length=64, blank=True, default="")
    failure_code = models.CharField("失败原因码", max_length=64, blank=True, default="")
    failure_phase = models.CharField("失败阶段", max_length=32, blank=True, default="")
    skip_reason = models.CharField("跳过原因", max_length=32, blank=True, default="")
    degraded = models.BooleanField("降级", default=False)
    degrade_reason = models.CharField("降级原因", max_length=64, blank=True, default="")
    partial_sent = models.BooleanField("部分发送", default=False)
    delivery_total = models.PositiveSmallIntegerField("气泡总数", default=0)
    delivery_confirmed = models.PositiveSmallIntegerField("已确认气泡数", default=0)
    model_calls = models.PositiveSmallIntegerField("模型调用数", default=0)
    tool_calls = models.PositiveSmallIntegerField("工具调用数", default=0)
    failed_calls = models.PositiveSmallIntegerField("失败调用数", default=0)
    unknown_usage_calls = models.PositiveSmallIntegerField("上游未返回用量的调用数", default=0)
    switch_calls = models.PositiveSmallIntegerField("主备切换调用数", default=0)
    stages = models.CharField("经过阶段", max_length=512, blank=True, default=",")
    events = models.JSONField("分阶段事件", default=list, blank=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["created_at", "id"], name="bot_turntrace_created_idx"),
            models.Index(fields=["outcome", "created_at"], name="bot_turntrace_outcome_idx"),
            models.Index(fields=["model", "created_at"], name="bot_turntrace_model_idx"),
            models.Index(fields=["reason", "created_at"], name="bot_turntrace_reason_idx"),
        ]

    def __str__(self):
        """后台与日志中的可读表示(不含追踪号之外的敏感信息)。"""
        return f"turntrace#{self.pk}(turn={self.turn_id},{self.outcome})"
