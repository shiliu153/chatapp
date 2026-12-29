"""``bot_eval_worker``:评测隔离子进程入口。

由 ``bot.eval_tasks.run_eval`` 以独立进程启动;本进程只负责在回放事务内执行用例，
把匿名事件按 ``EVAL_JSON:`` 前缀写到标准输出，由父进程在夹具事务外持久化。
进程不直接写业务结果表，也不接收用户请求。

关联文档:
    - P1 方案:agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md(§3.2)

文件信息:
    文件名称          bot/management/commands/bot_eval_worker.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-A 评测隔离子进程命令
"""

import json
import logging
import sys

from django.core.management.base import BaseCommand

from bot import eval_runs
from bot.models import BotEvalRun

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    """在隔离子进程中执行一次已认领的评测，并流式输出匿名事件。"""

    help = "评测隔离子进程入口:按运行主键执行回放并向标准输出写匿名事件流"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_eval_worker 12``
        """
        parser.add_argument("run_id", type=int, help="评测运行主键")

    def _emit(self, event: dict) -> None:
        """把一条匿名事件写成单行 ``EVAL_JSON:`` 前缀输出并立即刷新。

        参数说明:
            event: 匿名事件字典(只含题号、枚举、数值与断言)。

        返回参数:
            无返回值。
        """
        sys.stdout.write(eval_runs.RESULT_PREFIX + json.dumps(
            event, ensure_ascii=False, default=str) + "\n")
        sys.stdout.flush()

    def handle(self, *args, **options):
        """执行评测并输出匿名事件流。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项(``run_id``)。

        返回参数:
            无返回值;执行异常只输出 ``fatal`` 事件，不把异常正文写进报告。

        使用示例:
            ``python manage.py bot_eval_worker 12``
        """
        run_id = int(options.get("run_id") or 0)
        run = BotEvalRun.objects.filter(pk=run_id).first()
        if run is None:
            self._emit({"type": "fatal", "failure_code": "run_missing"})
            return
        try:
            result = eval_runs.execute_run(run, emit=self._emit)
        except Exception:  # noqa: BLE001 子进程异常只留日志，不写原始正文
            logger.exception("评测子进程执行异常 run=%s", run_id)
            self._emit({"type": "fatal", "failure_code": "worker_exception"})
            return
        self._emit(result["done"])
