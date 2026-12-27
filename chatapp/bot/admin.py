"""bot 应用的 Django admin 注册:原型、实例、绑定、轮次、用量、事件与模型配置。

设计要点:
    1. **密钥永不进后台表单**:``BotModelConfig`` 的两个密文字段既不在列表也不在表单里,
       改配置只能走 ``bot_set_model`` 命令与 ``/ops/bots/models/``(T3),admin 只读;
    2. 轮次表是运营抽审的入口,``user_text`` / ``bot_text`` 只在详情页可见,列表页不展示,
       避免截图或日志里成片泄露隐私内容;
    3. 这里只做最小可用登记:人设编辑、启停、危机/破甲看板在 ``/ops/bots/`` 里做,
       不复用 Django admin 的权限模型。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md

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
    2026-12-12        shiliu153          登记记忆开关审计表(只读,S9)
    2026-12-22        shiliu153          登记帮助知识库文章 / 片段(只读,写入走 bot_knowledge)
    2026-12-22        shiliu153          登记工具执行记录 BotToolRun(不含参数与结果)
"""

from django.contrib import admin

from .models import (BotBinding, BotCrisisEvent, BotFeedback, BotInstance, BotMcpServer,
                     BotMemorySwitchEvent, BotModelConfig, BotPersona, BotProbeEvent, BotSession,
                     BotTool, BotToolRun, BotTurn, BotUsageDaily, KnowledgeArticle,
                     KnowledgeChunk)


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


@admin.register(BotToolRun)
class BotToolRunAdmin(admin.ModelAdmin):
    """工具步骤抽审:只看状态 / 耗时 / 用量,本表不存原始参数与结果。"""

    list_display = ("id", "turn", "step", "tool_name", "status", "error_category",
                    "latency_ms", "queue_ms", "created_at")
    list_filter = ("status", "tool_name")
    search_fields = ("tool_name", "error_category")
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
    exclude = ("chat_api_key_cipher",)
    readonly_fields = ("created_at", "updated_at")


@admin.register(BotMemorySwitchEvent)
class BotMemorySwitchEventAdmin(admin.ModelAdmin):
    """记忆开关审计:只读流水 —— 审计行不该被任何人在后台改掉或删掉。"""

    list_display = ("id", "binding_id", "user_id", "enabled", "created_at")
    list_filter = ("enabled",)
    # 「=」前缀走精确匹配:两个字段都是整数,like 匹配在 MySQL 上会退化成全表扫
    search_fields = ("=binding_id", "=user_id")
    readonly_fields = ("user_id", "binding_id", "enabled", "created_at")

    def has_add_permission(self, request):
        """禁止手工新增:审计行只能由 ``PATCH /bots/binding`` 写入。

        参数说明:
            request: Django admin 传入的请求对象。

        返回参数:
            恒为 ``False``。

        使用示例:
            ``model_admin.has_add_permission(request)``(见 ``bot/test_memory.py`` 的
            ``MemorySwitchApiTests``);后台表现是没有「增加」按钮。

        备注信息:
            手工造出来的行没有对应的开关变更,拿它当证据比没有记录更糟;
            要留痕就得走真正的接口,让「谁、何时、改成什么」三者同源。
        """
        return False

    def has_change_permission(self, request, obj=None):
        """禁止编辑:审计是只读流水。

        参数说明:
            request: Django admin 传入的请求对象。
            obj: 目标对象;新增场景为 ``None``。

        返回参数:
            恒为 ``False``。

        使用示例:
            ``model_admin.has_change_permission(request)``(见 ``bot/test_memory.py`` 的
            ``MemorySwitchApiTests``)

        备注信息:
            能改的审计等于没有审计:改开关这件事本身有接口入口,不需要也不允许在后台补。
        """
        return False

    def has_delete_permission(self, request, obj=None):
        """禁止删除:审计行按保留期整体清理,不逐条删。

        参数说明:
            request: Django admin 传入的请求对象。
            obj: 目标对象;列表页批量操作时为 ``None``。

        返回参数:
            恒为 ``False``。

        使用示例:
            ``model_admin.has_delete_permission(request)``(见 ``bot/test_memory.py`` 的
            ``MemorySwitchApiTests``)

        备注信息:
            「他到底关过记忆吗」这类争议要能查回一年前,所以不能让人在界面上把不利的那条删掉。
        """
        return False


@admin.register(KnowledgeArticle)
class KnowledgeArticleAdmin(admin.ModelAdmin):
    """帮助文章:只读浏览发布状态与生效版本(写入走 ``bot_knowledge`` 命令)。"""

    list_display = ("slug", "title", "status", "published_version", "latest_version",
                    "language", "audience", "published_at")
    list_filter = ("status", "language", "audience")
    search_fields = ("slug", "title")
    readonly_fields = ("created_at", "updated_at", "published_at", "withdrawn_at")


@admin.register(KnowledgeChunk)
class KnowledgeChunkAdmin(admin.ModelAdmin):
    """帮助片段:按文章 / 版本 / 序号浏览(只读,正文不进列表页)。"""

    list_display = ("id", "article", "version", "seq", "section_path", "content_digest")
    list_filter = ("version",)
    search_fields = ("article__slug", "section_path")
    readonly_fields = ("created_at",)


@admin.register(BotTool)
class BotToolAdmin(admin.ModelAdmin):
    """工具定义只读浏览：写入走 /ops/bots/tools/。"""

    list_display = ("name", "display_name", "version", "executor_type", "status", "updated_at")
    list_filter = ("executor_type", "status")
    search_fields = ("name", "display_name")
    readonly_fields = tuple(field.name for field in BotTool._meta.fields)

    def has_add_permission(self, request):
        """禁止 Django admin 新增。

        参数说明:
            request: Django admin 请求。
        """
        return False

    def has_change_permission(self, request, obj=None):
        """禁止 Django admin 修改。

        参数说明:
            request: Django admin 请求。
            obj: 待操作对象（可为 None）。
        """
        return False

    def has_delete_permission(self, request, obj=None):
        """禁止 Django admin 删除。

        参数说明:
            request: Django admin 请求。
            obj: 待操作对象（可为 None）。
        """
        return False


@admin.register(BotMcpServer)
class BotMcpServerAdmin(admin.ModelAdmin):
    """MCP 服务只读浏览：写入走 /ops/bots/mcp/。"""

    list_display = ("key", "name", "status", "health", "last_verified_at")
    list_filter = ("status", "health")
    readonly_fields = tuple(field.name for field in BotMcpServer._meta.fields)

    def has_add_permission(self, request):
        """禁止 Django admin 新增。

        参数说明:
            request: Django admin 请求。
        """
        return False

    def has_change_permission(self, request, obj=None):
        """禁止 Django admin 修改。

        参数说明:
            request: Django admin 请求。
            obj: 待操作对象（可为 None）。
        """
        return False

    def has_delete_permission(self, request, obj=None):
        """禁止 Django admin 删除。

        参数说明:
            request: Django admin 请求。
            obj: 待操作对象（可为 None）。
        """
        return False
