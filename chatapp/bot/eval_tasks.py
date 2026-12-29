"""评测专用队列任务:认领、隔离子进程、父进程持久化与在途监控。

设计要点:
    1. **专用队列**:路由 ``bot.eval_tasks.*`` 到 ``bot_eval`` 队列，不与真实对话共进程;
        同一时刻只允许一个运行中任务，其它任务保持排队;
    2. **隔离子进程**:父进程用 ``manage.py bot_eval_worker <run_id>`` 起子进程，回放夹具在
        子进程事务里建并回滚;子进程只把匿名事件按 ``EVAL_JSON:`` 前缀写到标准输出;
    3. **父进程持久化**:父进程读到 ``result`` 事件立即写 ``BotEvalResult``(独立连接 /
        自动提交)，子进程事务回滚不影响报告;
    4. **心跳 / 取消 / 时限**:父进程持续刷新心跳，看到取消中时写取消标记并在宽限后终止;
        超过时限也终止并把任务标为执行异常，已落库结果仍保留;
    5. **中断不重放**:子进程异常退出而没有 ``done`` 事件时，任务标为执行异常，不自动重跑
        收费请求;数据库扫描负责补投递排队任务与回收心跳失联的运行。

关联文档:
    - P1 方案:agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md(§3.2)

文件信息:
    文件名称          bot/eval_tasks.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-A 评测专用队列、隔离子进程与扫描任务
"""

import collections
import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time

from celery import shared_task
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from . import eval_runs
from .eval_runs import RESULT_PREFIX
from .models import BotEvalRun

logger = logging.getLogger(__name__)

#: 父进程轮询周期(秒;单测可缩短)
POLL_SECONDS = 0.2
#: 父进程心跳刷新周期(秒;单测可缩短)
HEARTBEAT_SECONDS = 2.0
#: 超出子进程时间上限后的额外宽限(秒;留给在途响应收尾)
HARD_GRACE_SECONDS = 90
#: 取消后等待子进程自行收尾的宽限(秒)
CANCEL_GRACE_SECONDS = eval_runs.CANCEL_GRACE_SECONDS


def _child_command(run_id: int) -> list:
    """拼出隔离子进程的命令行(不改当前进程的模型 / 记忆 / Qdrant 注入)。

    参数说明:
        run_id: 评测运行主键。

    返回参数:
        命令行列表(解释器 + ``-u`` + ``manage.py bot_eval_worker <id>``)。
    """
    return [sys.executable, "-u", "manage.py", "bot_eval_worker", str(int(run_id))]


def _child_env(run_id: int) -> dict:
    """构造隔离子进程环境:继承运行环境并标明子进程身份。

    参数说明:
        run_id: 评测运行主键(仅用于调试标记，不写入报告)。

    返回参数:
        环境变量字典。
    """
    env = dict(os.environ)
    env["BOT_EVAL_CHILD"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env["BOT_EVAL_RUN_ID"] = str(int(run_id))
    return env


def _spawn_child(command: list, env: dict):
    """启动隔离子进程(单测可替换此函数以注入假进程)。

    参数说明:
        command: 命令行列表。
        env: 子进程环境变量。

    返回参数:
        ``subprocess.Popen`` 实例(stdout / stderr 为文本管道)。
    """
    return subprocess.Popen(
        command, cwd=str(settings.BASE_DIR), env=env, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True, bufsize=1)


def _handle_event(run: BotEvalRun, event: dict) -> dict | None:
    """处理一条匿名事件;``done`` / ``fatal`` 事件原样返回给监控循环。

    参数说明:
        run: 所属 ``BotEvalRun``。
        event: 已解析的事件字典。

    返回参数:
        ``done`` 事件字典，或 ``None``(普通进度事件已持久化)。
    """
    kind = str(event.get("type") or "")
    if kind == "done":
        return event
    if kind == "fatal":
        return {"type": "done",
                "aborted": {"reason": str(event.get("failure_code") or "worker_exception"),
                            "field": str(event.get("failure_field") or "")},
                "pending_units": [], "summary": {}, "meta": {}, "usage": {}}
    if kind in ("result", "unit_started", "unit_finished", "unit_aborted"):
        eval_runs.persist_event(run, event)
    return None


def _terminate(proc) -> None:
    """先温和终止子进程，超时再强杀。"""
    try:
        proc.terminate()
    except Exception:  # noqa: BLE001 已退出
        return
    try:
        proc.wait(timeout=3)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def _consume_child(run: BotEvalRun, proc) -> dict:
    """监控隔离子进程:读匿名事件、刷新心跳、处理取消与超时。

    参数说明:
        run: 已认领的 ``BotEvalRun``。
        proc: 由 ``_spawn_child`` 返回的进程对象。

    返回参数:
        ``{"done_event": dict|None, "exit_code": int|None, "timed_out": bool,
        "cancel_forced": bool, "stderr": [最近若干行]}``。

    使用示例:
        ``outcome = _consume_child(run, _spawn_child(cmd, env))``
    """
    events: queue.Queue = queue.Queue()
    stderr_lines = collections.deque(maxlen=20)

    def _read_stdout():
        """后台线程逐行读子进程标准输出(只收匿名事件行)。"""
        try:
            for line in proc.stdout:
                events.put(("line", line.rstrip("\r\n")))
        except Exception:  # noqa: BLE001 管道关闭
            pass
        finally:
            events.put(("eof", ""))

    def _read_stderr():
        """后台线程收子进程标准错误末尾若干行(只进日志，不进报告)。"""
        try:
            for line in proc.stderr:
                stderr_lines.append(line.rstrip("\r\n")[-300:])
        except Exception:  # noqa: BLE001
            pass

    threads = []
    for target in (_read_stdout, _read_stderr):
        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        threads.append(thread)

    done_event = None
    eof = False
    canceled = False
    cancel_started = None
    timed_out = False
    started = time.monotonic()
    next_heartbeat = 0.0
    hard_deadline = started + int(run.max_seconds or 0) + HARD_GRACE_SECONDS
    try:
        while True:
            now = time.monotonic()
            while True:
                try:
                    kind, payload = events.get_nowait()
                except queue.Empty:
                    break
                if kind == "eof":
                    eof = True
                    continue
                if not payload.startswith(RESULT_PREFIX):
                    continue
                try:
                    event = json.loads(payload[len(RESULT_PREFIX):])
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                handled = _handle_event(run, event)
                if handled is not None:
                    done_event = handled
            if now >= next_heartbeat:
                next_heartbeat = now + max(HEARTBEAT_SECONDS, 0.05)
                now_dt = timezone.now()
                BotEvalRun.objects.filter(pk=run.pk).update(
                    heartbeat_at=now_dt, updated_at=now_dt)
                status = (BotEvalRun.objects.filter(pk=run.pk)
                          .values_list("status", flat=True).first())
                if status == BotEvalRun.Status.CANCELLING:
                    try:
                        cache.set(eval_runs.cancel_key(run.pk), 1,
                                  eval_runs.CANCEL_TTL_SECONDS)
                    except Exception:  # noqa: BLE001 缓存不可用由状态轮询兜底
                        pass
                    if cancel_started is None:
                        cancel_started = now
                elif status == BotEvalRun.Status.CANCELLED:
                    cancel_started = cancel_started or now
                else:
                    canceled = False
            if cancel_started is not None and now - cancel_started > CANCEL_GRACE_SECONDS:
                _terminate(proc)
                canceled = True
                break
            if now > hard_deadline:
                _terminate(proc)
                timed_out = True
                break
            if proc.poll() is not None and eof:
                break
            time.sleep(max(POLL_SECONDS, 0.01))
    finally:
        for thread in threads:
            thread.join(timeout=1.0)
        try:
            exit_code = proc.wait(timeout=2)
        except Exception:  # noqa: BLE001
            exit_code = proc.poll()
        for stream in (getattr(proc, "stdout", None), getattr(proc, "stderr", None)):
            try:
                if stream is not None:
                    stream.close()
            except Exception:  # noqa: BLE001
                pass
    return {
        "done_event": done_event, "exit_code": exit_code, "timed_out": timed_out,
        "cancel_forced": canceled, "stderr": list(stderr_lines),
    }


def _run_child(run: BotEvalRun) -> dict:
    """启动并监控一次隔离子进程(单测可只替换 ``_spawn_child``)。"""
    command = _child_command(run.pk)
    env = _child_env(run.pk)
    proc = _spawn_child(command, env)
    return _consume_child(run, proc)


@shared_task(name="bot.eval_tasks.run_eval")
def run_eval(run_id: int) -> str:
    """评测专用队列任务:认领排队任务并交给隔离子进程执行。

    参数说明:
        run_id: 评测运行主键。

    返回参数:
        收尾状态短串(``completed`` / ``cancelled`` / ``error`` / ``skipped``)。

    使用示例:
        ``run_eval.delay(run.pk)``(见 ``eval_runs.enqueue_run``)

    备注信息:
        认领校验状态、模型启用状态与快照;父进程持续刷新心跳并处理取消 / 超时;
        结果事件在子进程事务外由父进程写入 ``BotEvalResult``。
    """
    run = eval_runs.claim_run(int(run_id))
    if run is None:
        return "skipped"
    current = (BotEvalRun.objects.filter(pk=run.pk)
               .values_list("status", flat=True).first())
    if current in (BotEvalRun.Status.CANCELLING, BotEvalRun.Status.CANCELLED):
        finished = eval_runs.finalize_run(run.pk, status=BotEvalRun.Status.CANCELLED,
                                          failure_code="cancelled", failure_field="before_start")
        return finished.status if finished else "cancelled"
    try:
        outcome = _run_child(run)
    except Exception:  # noqa: BLE001 启动 / 管道错误只记日志，不把异常正文落报告
        logger.exception("评测子进程启动失败 run=%s", run.pk)
        finished = eval_runs.finalize_run(
            run.pk, status=BotEvalRun.Status.ERROR, failure_code="worker_failed",
            failure_field="spawn")
        return finished.status if finished else "error"
    if outcome["stderr"]:
        logger.warning("评测子进程 stderr(run=%s, exit=%s): %s", run.pk,
                       outcome["exit_code"], " | ".join(outcome["stderr"][-5:]))
    done_event = outcome.get("done_event")
    if done_event is not None:
        finished = eval_runs.finalize_run(run.pk, done_event=done_event)
        return finished.status if finished else "error"
    status_now = (BotEvalRun.objects.filter(pk=run.pk)
                  .values_list("status", flat=True).first())
    if outcome.get("timed_out"):
        finished = eval_runs.finalize_run(
            run.pk, status=BotEvalRun.Status.ERROR, failure_code="budget_time",
            failure_field="worker_timeout")
    elif outcome.get("cancel_forced") or status_now in (BotEvalRun.Status.CANCELLING,
                                                         BotEvalRun.Status.CANCELLED):
        finished = eval_runs.finalize_run(
            run.pk, status=BotEvalRun.Status.CANCELLED, failure_code="cancelled",
            failure_field="forced")
    else:
        finished = eval_runs.finalize_run(
            run.pk, status=BotEvalRun.Status.ERROR, failure_code="worker_failed",
            failure_field=f"exit:{outcome.get('exit_code')}")
    return finished.status if finished else "error"


@shared_task(name="bot.eval_tasks.scan_eval_runs")
def scan_eval_runs() -> dict:
    """Celery Beat 周期任务:补投递排队任务并回收心跳失联的运行。

    返回参数:
        ``eval_runs.scan_and_dispatch()`` 的统计字典。

    使用示例:
        ``scan_eval_runs.delay()``(见 ``CELERY_BEAT_SCHEDULE``)
    """
    return eval_runs.scan_and_dispatch()


__all__ = ["run_eval", "scan_eval_runs"]
