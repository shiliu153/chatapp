"""bot 应用的 AppConfig。"""

from django.apps import AppConfig


class BotConfig(AppConfig):
    """感情 bot 应用的配置:原型、实例、绑定、轮次、用量与模型配置。"""

    default_auto_field = "django.db.models.BigAutoField"
    name = "bot"
    verbose_name = "感情 bot"

    def ready(self):
        """在 Django 启动时导入评测任务模块,确保 Celery 应用完成注册。

        参数说明:
            无。

        返回参数:
            无返回值;副作用是把 ``bot.eval_tasks`` 中的任务注册到 Celery 应用。

        使用示例:
            Django ``Apps.populate()`` 在加载模型后自动调用。

        备注信息:
            评测任务定义在 ``bot/eval_tasks.py``,不符合 ``app.autodiscover_tasks()``
            只寻找 ``tasks.py`` 的约定;漏导入时独立 ``bot_eval`` worker 会收到
            unregistered task,任务停在排队。导入即注册,模块名本身不使用。
        """
        from . import eval_tasks  # noqa: F401  # 导入即注册评测队列任务
