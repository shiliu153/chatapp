#!/usr/bin/env bash
# 重型 bot 定时任务的统一串行入口（2C2G OOM 治理，2027-01-01）。
#
# 背景：生产 2C2G 上每条 `manage.py bot_*` cron 都会拉起一个约 170–220 MB 的
# Django 进程；每分钟/每 30 秒多条并发 + 常驻 Celery 会把 2 GB 内存顶满并触发
# OOM killer（详见 docs/reports/2027-01-01-voice-call-batch0-feasibility.md §5）。
# 本脚本用同一个全局 flock 把这些重型 bot cron 串行化：抢不到锁的那一轮直接跳过
#（退出 0），下一轮再试；同一时刻最多一个 manage.py 进程。
#
# 部署：install -m 755 scripts/ops/chatapp-bot-cron.sh /www/server/ops/chatapp-bot-cron.sh
# 定时表模板：scripts/ops/chatapp-bot-cron.cron（root crontab 片段，见 docs/ops/runbook.md §11）
# 用法：chatapp-bot-cron.sh <manage.py 子命令> [参数...]
# 退出码：0 = 已执行且成功，或锁被占用跳过；其他 = manage.py / timeout 的退出码。
#
# 可用环境变量覆盖（一般只在自测/排障用）：
#   CHATAPP_BOT_CRON_LOCK     全局锁文件，默认 /tmp/chatapp-bot-heavy.lock
#   CHATAPP_APP_DIR           Django 项目目录，默认 /www/wwwroot/chatapp/chatapp
#   CHATAPP_PYTHON            虚拟环境解释器，默认 /www/wwwroot/chatapp-venv/bin/python
#   CHATAPP_BOT_CRON_TIMEOUT  单条命令超时秒数，默认 300；设为 0 表示不限制
set -euo pipefail

LOCK_FILE="${CHATAPP_BOT_CRON_LOCK:-/tmp/chatapp-bot-heavy.lock}"
APP_DIR="${CHATAPP_APP_DIR:-/www/wwwroot/chatapp/chatapp}"
PYTHON_BIN="${CHATAPP_PYTHON:-/www/wwwroot/chatapp-venv/bin/python}"
TIMEOUT_SECONDS="${CHATAPP_BOT_CRON_TIMEOUT:-300}"

if [ "$#" -lt 1 ]; then
  echo "usage: $0 <manage.py subcommand> [args...]" >&2
  exit 2
fi

# 全局串行锁：fd 9 由本 shell 持有，直到命令结束才释放。
exec 9>"$LOCK_FILE"
if ! flock -xn 9; then
  exit 0
fi

cd "$APP_DIR"

rc=0
if [ "$TIMEOUT_SECONDS" = "0" ]; then
  # 子进程关掉 fd 9：避免下游守护进程继承锁 fd，导致锁永远不释放。
  "$PYTHON_BIN" manage.py "$@" 9>&- || rc=$?
else
  timeout --signal=TERM --kill-after=30 "$TIMEOUT_SECONDS" \
    "$PYTHON_BIN" manage.py "$@" 9>&- || rc=$?
fi
if [ "$rc" -ne 0 ]; then
  if [ "$rc" -eq 124 ]; then
    echo "chatapp-bot-cron: $* 超时（${TIMEOUT_SECONDS}s），已释放锁" >&2
  fi
  exit "$rc"
fi
