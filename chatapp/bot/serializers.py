"""用户侧 bot 接口的请求 / 响应结构(DRF 序列化器,同时供 OpenAPI 导出)。

这些序列化器只描述**形状**,不做业务校验:业务规则(能不能绑、抽到谁)在
``bot/views.py`` 与 ``bot/selection.py`` 里。单独放一份是为了让 ``@extend_schema``
能把字段与说明写进 ``docs/api/openapi.yml``。

注意事项:
    响应里**不出现** bot 标识字段(对外按真人展示),也不回任何模型/密钥信息。

关联文档:
    - 接口契约:docs/api/bot.md

文件信息:
    文件名称          bot/serializers.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:接口结构
    2026-12-06        shiliu153          感情 bot P1:记忆列表与条目结构
    2026-12-06        shiliu153          新增 GET /bots/binding 的读结构
    2026-12-06        shiliu153          感情 bot P3:点赞点踩(/bots/feedback)的请求与响应结构
    2026-12-06        shiliu153          新增 GET /bots/turns 的轮次映射结构
"""

from rest_framework import serializers


class BotPreviewSerializer(serializers.Serializer):
    """发现页卡片:今天推荐的那个人(未绑定时)。"""

    persona_slug = serializers.CharField(help_text="原型代号,绑定时要原样带回")
    name = serializers.CharField(help_text="实例化出来的名字")
    gender = serializers.CharField(help_text="female / male")
    age = serializers.IntegerField()
    city = serializers.CharField()
    occupation = serializers.CharField()
    avatar_url = serializers.CharField(help_text="头像地址(可能为空,客户端用默认头像)")
    tagline = serializers.CharField(help_text="一句话简介")
    online = serializers.BooleanField(help_text="模型可用即在线;不可用时为 false")


class BotInstanceSerializer(serializers.Serializer):
    """已绑定的那个实例(不含 bot 标识)。"""

    user_id = serializers.IntegerField(help_text="bot 的账号 id,同时用于 IM 会话")
    name = serializers.CharField()
    city = serializers.CharField()
    occupation = serializers.CharField()
    avatar_url = serializers.CharField()
    session_id = serializers.IntegerField(allow_null=True)


class BotRecommendedSerializer(serializers.Serializer):
    """``GET /api/v1/bots/recommended`` 的响应。"""

    bound = serializers.BooleanField()
    preview = BotPreviewSerializer(required=False, allow_null=True)
    instance = BotInstanceSerializer(required=False, allow_null=True)


class BotBindRequestSerializer(serializers.Serializer):
    """``POST /api/v1/bots/bind`` 的请求体。"""

    persona_slug = serializers.CharField(help_text="来自 /bots/recommended 的 preview.persona_slug")
    preview_date = serializers.DateField(
        required=False, allow_null=True,
        help_text="预览那天的日期(YYYY-MM-DD);不传按今天,用于跨零点仍绑定同一个人")


class BotBindResponseSerializer(serializers.Serializer):
    """``POST /api/v1/bots/bind`` 的响应。"""

    bound = serializers.BooleanField()
    user_id = serializers.IntegerField()
    name = serializers.CharField()
    city = serializers.CharField()
    occupation = serializers.CharField()
    avatar_url = serializers.CharField()
    session_id = serializers.IntegerField(allow_null=True)


class BotBindingPatchSerializer(serializers.Serializer):
    """``PATCH /api/v1/bots/binding`` 的请求体:只允许两个开关。"""

    memory_enabled = serializers.BooleanField(required=False, help_text="是否允许长期记忆")
    proactive_enabled = serializers.BooleanField(required=False, help_text="是否允许主动消息")


class BotBindingStateSerializer(serializers.Serializer):
    """``PATCH /api/v1/bots/binding`` 的响应:当前两个开关的状态。"""

    memory_enabled = serializers.BooleanField()
    proactive_enabled = serializers.BooleanField()


class BotBindingReadSerializer(serializers.Serializer):
    """``GET /api/v1/bots/binding`` 的响应:两个开关的真值 + 绑定状态。

    注意事项:
        这是**读**用的结构,比 ``PATCH`` 的响应多一个 ``status``。两者刻意分开:写接口的
        响应形状不跟着读接口长大,``PATCH`` 的入参与响应都保持原样。``status`` 取
        ``BotBinding.status`` 的原值(``active`` / ``paused`` / ``closed``)。
    """

    memory_enabled = serializers.BooleanField(help_text="当前是否允许长期记忆")
    proactive_enabled = serializers.BooleanField(help_text="当前是否允许主动消息")
    status = serializers.CharField(help_text="绑定状态:active / paused / closed")


class BotMemorySerializer(serializers.Serializer):
    """一条长期记忆(用户侧可见的字段,设计稿 §6.6)。

    注意事项:
        ``id`` 是 Qdrant 点 id(``UUID`` 字符串),不是整数 —— 客户端只能原样回传,
        **不要**解析成数字,也**不要**按它排序。
    """

    id = serializers.CharField(help_text="记忆 id(Qdrant 点 id,UUID 字符串,原样回传)")
    kind = serializers.CharField(
        help_text="fact / preference / event / relation / boundary / goal")
    content = serializers.CharField(help_text="记忆正文(已打码手机号、身份证、详细住址)")
    salience = serializers.IntegerField(help_text="显著度 1–5,越大越该记住")
    pinned = serializers.BooleanField(help_text="用户明确要求记住的事;不参与裁剪")
    created_at = serializers.DateTimeField(help_text="写入时间(ISO 8601,带时区)")


class BotMemoryListSerializer(serializers.Serializer):
    """``GET /api/v1/bots/memories`` 的响应(游标分页)。

    注意事项:
        ``next_cursor`` 为 ``null`` 表示没有下一页;游标不透明,原样回传给
        ``?cursor=`` 即可。
    """

    items = BotMemorySerializer(many=True, help_text="按写入时间倒序的记忆")
    next_cursor = serializers.CharField(
        allow_null=True, help_text="下一页游标;没有更多时为 null")


class BotStatusSerializer(serializers.Serializer):
    """``GET /api/v1/bots/status`` 的响应。"""

    bound = serializers.BooleanField()
    online = serializers.BooleanField(help_text="模型可用即在线")
    reply_pending = serializers.BooleanField(help_text="是否正在生成回复")
    session_id = serializers.IntegerField(allow_null=True)


class BotFeedbackPostSerializer(serializers.Serializer):
    """``POST /api/v1/bots/feedback`` 的请求体。

    注意事项:
        ``rating`` 只接受 ``up`` / ``down``,其它取值回 ``422`` + ``42201``(不是 DRF 的 400)。
        ``turn_id`` 是「某一轮」的主键,来自 IM 消息的扩展字段,客户端不要自己猜。
    """

    turn_id = serializers.IntegerField(help_text="轮次 id(IM 消息扩展字段里的那一轮)")
    rating = serializers.ChoiceField(
        choices=["up", "down"], help_text="up = 有用 / down = 没用")
    reason = serializers.CharField(
        required=False, allow_blank=True, max_length=200,
        help_text="可选,≤200 字;通常只在点踩时才写")


class BotFeedbackResponseSerializer(serializers.Serializer):
    """``POST /api/v1/bots/feedback`` 的响应(新建与更新同一个形状)。"""

    ok = serializers.BooleanField(help_text="固定 true;客户端不需要判断是不是第一次提交")
    rating = serializers.CharField(help_text="落库后的评价:up / down")


class BotTurnItemSerializer(serializers.Serializer):
    """``GET /api/v1/bots/turns`` 的一条:bot 消息 → 轮次。

    注意事项:
        **只有 id 与状态,没有消息内容** —— 原文已经在 IM 历史里,这里再给一份
        等于多开一条隐私出口。``rating`` 是当前用户对这一轮的评价,没评价过为 ``null``。
    """

    turn_id = serializers.IntegerField(help_text="轮次 id,原样传给 POST /bots/feedback")
    bot_msg_id = serializers.IntegerField(help_text="bot 那条 IM 消息的 id(客户端拿它找气泡)")
    rating = serializers.CharField(
        allow_null=True, help_text="当前用户对这一轮的评价:up / down;没评价过为 null")
    status = serializers.CharField(help_text="轮次状态:sent / skipped(只有这两种会出现在这里)")


class BotTurnListSerializer(serializers.Serializer):
    """``GET /api/v1/bots/turns`` 的响应(游标分页)。

    注意事项:
        ``next_cursor`` 为 ``null`` 表示没有下一页;游标不透明,原样回传给
        ``?cursor=`` 即可。
    """

    items = BotTurnItemSerializer(many=True, help_text="按 created_at 倒序的可评价轮次")
    next_cursor = serializers.CharField(
        allow_null=True, help_text="下一页游标;没有更多时为 null")
