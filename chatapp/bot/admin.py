"""bot 应用的 Django admin 注册:原型、实例、绑定、轮次、用量、事件与模型配置。

设计要点:
    1. **密钥永不进后台表单**:``BotModelConfig`` 的两个密文字段既不在列表也不在表单里,
       改配置只能走 ``bot_set_model`` 命令与 ``/ops/bots/models/``(T3),admin 只读;
    2. 轮次表是运营抽审的入口,``user_text`` / ``bot_text`` 只在详情页可见,列表页不展示,
       避免截图或日志里成片泄露隐私内容;
    3. 这里只做最小可用登记:人设编辑、启停、危机/破甲看板在 ``/ops/bots/`` 里做,
       不复用 Django admin 的权限模型。

关联文档:
    - 设计与决策:docs/superpowers/specs/2026-12-03-emotion-bot-design.md

文件信息:
    文件名称          bot/admin.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:十张表的后台登记
"""

from django.contrib import admin

from .models import (BotBinding, BotCrisisEvent, BotFeedback, BotInstance, BotModelConfig,
                     BotPersona, BotProbeEvent, BotSession, BotTurn, BotUsageDaily)


@admin.register(BotPersona)
class BotPersonaAdmin(admin.ModelAdmin):
    """原型模板的只读浏览与启停。"""

    list_display = ("slug", "version", "gender", "age", "is_active", "updated_at")
    list_filter = ("gender", "is_active", "source")
    search_fields = ("slug", "tagline")
    readonly_fields = ("created_at", "updated_at")


@admin.register(BotInstance)
class BotInstanceAdmin(admin.ModelAdmin):
    """实例列表:谁被实例化成了什么人。"""

    list_display = ("display_name", "persona", "city", "occupation", "user", "retired_at")
    list_filter = ("persona", "city")
    search_fields = ("display_name", "city", "occupation")
    readonly_fields = ("created_at", "retired_at")


@admin.register(BotBinding)
class BotBindingAdmin(admin.ModelAdmin):
    """绑定关系:状态、情绪值与危机分级。"""

    list_display = ("id", "user", "instance", "status", "mood", "risk_level",
                    "last_user_msg_at", "last_bot_msg_at")
    list_filter = ("status", "risk_level", "memory_opt_out", "proactive_opt_out")
    search_fields = ("user__phone", "instance__display_name")
    readonly_fields = ("created_at", "updated_at")


@admin.register(BotSession)
class BotSessionAdmin(admin.ModelAdmin):
    """会话分段与摘要。"""

    list_display = ("id", "binding", "seq", "turn_count", "started_at", "ended_at")
    list_filter = ("ended_at",)
    readonly_fields = ("started_at",)


@admin.register(BotTurn)
class BotTurnAdmin(admin.ModelAdmin):
    """轮次抽审:列表看状态与耗时,详情看原文。"""

    list_display = ("id", "binding", "status", "skip_reason", "model", "latency_ms", "created_at")
    list_filter = ("status", "skip_reason", "model")
    search_fields = ("user_text", "bot_text")
    readonly_fields = ("created_at", "updated_at")


@admin.register(BotFeedback)
class BotFeedbackAdmin(admin.ModelAdmin):
    """点赞/点踩的质量信号。"""

    list_display = ("id", "user", "turn", "binding", "rating", "created_at")
    list_filter = ("rating",)
    readonly_fields = ("created_at",)


@admin.register(BotUsageDaily)
class BotUsageDailyAdmin(admin.ModelAdmin):
    """按天按实例的用量与成本。"""

    list_display = ("date", "instance", "turns", "prompt_tokens", "completion_tokens",
                    "failures", "cost_micros")
    list_filter = ("date",)
    search_fields = ("instance__display_name",)


@admin.register(BotCrisisEvent)
class BotCrisisEventAdmin(admin.ModelAdmin):
    """危机事件:运营必看,未处理的高亮在列表顶部。"""

    list_display = ("id", "binding", "action", "handled_by", "handled_at", "created_at")
    list_filter = ("action", "handled_at")
    readonly_fields = ("created_at",)


@admin.register(BotProbeEvent)
class BotProbeEventAdmin(admin.ModelAdmin):
    """破甲事件:身份试探与注入的命中记录。"""

    list_display = ("id", "binding", "action", "created_at")
    list_filter = ("action",)
    readonly_fields = ("created_at",)


@admin.register(BotModelConfig)
class BotModelConfigAdmin(admin.ModelAdmin):
    """模型配置:密文字段不在这里出现,改配置走命令与运维页。"""

    list_display = ("id", "chat_model", "chat_base_url", "enabled", "is_default", "updated_at")
    list_filter = ("enabled", "is_default", "provider")
    search_fields = ("chat_model", "chat_base_url")
    exclude = ("chat_api_key_cipher", "embedding_api_key_cipher")
    readonly_fields = ("created_at", "updated_at")
