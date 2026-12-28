"""``bot_eval_scan``:评测队列扫描命令(未起 Celery Beat 时的 cron 兜底入口)。

与 ``bot.eval_tasks.scan_eval_runs`` 调同一个 ``eval_runs.scan_and_dispatch``:
补投递“已创建但未成功入队”的排队任务，把心跳失联的运行标为执行异常并保留已落库结果。

关联文档:
    - P1 方案:agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md(§3.2)

文件信息:
    文件名称          bot/management/commands/bot_eval_scan.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-A 评测队列扫描命令
"""

import json

from django.core.management.base import BaseCommand

from bot import eval_runs


class Command(BaseCommand):
    """执行一次评测队列扫描并输出统计。"""

    help = "扫描评测队列:补投递排队任务、回收心跳失联运行与超时取消"

    def handle(self, *args, **options):
        """执行扫描并打印统计 JSON。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项(未使用)。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_eval_scan``
        """
        stats = eval_runs.scan_and_dispatch()
        self.stdout.write(json.dumps(stats, ensure_ascii=False))
