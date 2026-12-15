"""``bot_probe_llm``:同步跑一次模型健康探针(给 cron 用)。

为什么要有这个命令:服务器上目前**没有常驻的 Celery beat**(定时任务是服务器 crontab 里的
``manage.py`` 命令,见 docs/ops/runbook.md)。所以探针既提供 Celery 任务(有 beat 时直接用),
也提供这个同步命令 —— cron 每分钟跑一次即可,不需要为此新增一个进程。

关联文档:
    - 运维口径:docs/ops/runbook.md
    - 设计:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§0.1)

文件信息:
    文件名称          bot/management/commands/bot_probe_llm.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:探针命令
"""

from django.core.management.base import BaseCommand

from bot.tasks import probe_llm


class Command(BaseCommand):
    """同步执行一次模型健康探针。"""

    help = "探一次模型健康(写 bot:llm:ok 与 bot:online),给 cron 每分钟调用"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_probe_llm --config-id 1``

        备注信息:
            不传 ``--config-id`` 时用默认配置(与 Celery 任务同口径)。
        """
        parser.add_argument("--config-id", type=int, default=None,
                            help="只探这个 BotModelConfig 主键;省略则用默认配置")

    def handle(self, *args, **options):
        """跑探针并打印结果。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项,用到 ``config_id``。

        返回参数:
            无返回值;结果以 ``ok`` / ``down`` / ``no-config`` 打到 stdout。

        使用示例:
            ``python manage.py bot_probe_llm``

        备注信息:
            结果同时写进日志与 stdout: cron 的邮件里能直接看到这一次是哪种结果。
        """
        result = probe_llm(config_id=options.get("config_id"))
        self.stdout.write(f"模型探针:{result}")
