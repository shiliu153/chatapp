"""bot 应用的 AppConfig。"""

from django.apps import AppConfig


class BotConfig(AppConfig):
    """感情 bot 应用的配置:原型、实例、绑定、轮次、用量与模型配置。"""

    default_auto_field = "django.db.models.BigAutoField"
    name = "bot"
    verbose_name = "感情 bot"
