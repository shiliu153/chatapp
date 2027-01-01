#!/usr/bin/env bash
# scripts/ops/chatapp-bot-cron.sh 的自测：临时目录 + 假 python，不碰真实锁与生产。
# 覆盖：锁被占用时跳过 / 运行期间不并发 / 结束后释放锁 / 超时 / 非零退出码透传 / cron 模板完整性。
set -uo pipefail
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
WRAPPER="$ROOT/scripts/ops/chatapp-bot-cron.sh"
CRON_TEMPLATE="$ROOT/scripts/ops/chatapp-bot-cron.cron"
TMP=$(mktemp -d "$ROOT/.tmp-test-bot-cron.XXXXXX")
trap 'rm -rf "$TMP"' EXIT
fail=0
ok() { printf 'ok   %s\n' "$*"; }
bad() { printf 'FAIL %s\n' "$*"; fail=1; }

cat > "$TMP/fake-python" <<'EOF'
#!/usr/bin/env bash
# 假解释器：记录调用参数后按 FAKE_SLEEP/FAKE_RC 行事（不依赖真实 Django）。
printf '%s\n' "$*" >> "$FAKE_CALLS"
sleep "${FAKE_SLEEP:-0}"
exit "${FAKE_RC:-0}"
EOF
chmod +x "$TMP/fake-python"
mkdir -p "$TMP/app"
export FAKE_CALLS="$TMP/calls"
: > "$FAKE_CALLS"

run() {
  CHATAPP_APP_DIR="$TMP/app" CHATAPP_PYTHON="$TMP/fake-python" \
    CHATAPP_BOT_CRON_LOCK="$TMP/lock" CHATAPP_BOT_CRON_TIMEOUT="${TEST_TIMEOUT:-5}" \
    bash "$WRAPPER" "$@"
}

# 1) 缺参数 → 退出 2，不执行任何命令
: > "$FAKE_CALLS"
run >/dev/null 2>&1; rc=$?
[ "$rc" = 2 ] && ok "缺参数退出 2" || bad "缺参数应退出 2，实际 $rc"
[ ! -s "$FAKE_CALLS" ] && ok "缺参数不执行 manage.py" || bad "缺参数仍执行了 manage.py"

# 2) 正常运行：转发子命令并透传输出
: > "$FAKE_CALLS"
out=$(run bot_probe_llm 2>&1); rc=$?
[ "$rc" = 0 ] && ok "正常执行退出 0" || bad "正常执行应退出 0，实际 $rc"
grep -qx 'manage.py bot_probe_llm' "$FAKE_CALLS" && ok "参数原样转给 manage.py" || bad "参数没有转给 manage.py"

# 3) 锁被占用 → 静默跳过（退出 0），不执行 manage.py
: > "$FAKE_CALLS"
exec 8>"$TMP/lock"
flock -xn 8 || bad "自测无法先占住锁"
run bot_probe_llm; rc=$?
[ "$rc" = 0 ] && ok "锁被占用时退出 0（跳过）" || bad "锁被占用应退出 0，实际 $rc"
[ ! -s "$FAKE_CALLS" ] && ok "锁被占用时不执行 manage.py" || bad "锁被占用仍执行了 manage.py"
exec 8>&-

# 4) 运行期间不并发：第一个还在跑时第二个跳过；结束后锁释放，下一次可执行
: > "$FAKE_CALLS"
FAKE_SLEEP=1.5 FAKE_CALLS="$FAKE_CALLS" CHATAPP_APP_DIR="$TMP/app" CHATAPP_PYTHON="$TMP/fake-python" \
  CHATAPP_BOT_CRON_LOCK="$TMP/lock" CHATAPP_BOT_CRON_TIMEOUT=5 \
  bash "$WRAPPER" bot_scan_turns &
pid=$!
sleep 0.3
run bot_eval_scan; rc=$?
[ "$rc" = 0 ] && ok "并发第二个退出 0（跳过）" || bad "并发第二个应退出 0，实际 $rc"
wait "$pid"; rc1=$?
[ "$rc1" = 0 ] && ok "并发第一个正常结束" || bad "并发第一个应退出 0，实际 $rc1"
grep -qx 'manage.py bot_scan_turns' "$FAKE_CALLS" && ok "第一个照常执行" || bad "第一个没有执行"
if grep -q 'bot_eval_scan' "$FAKE_CALLS"; then bad "第二个不应执行（锁未生效）"; else ok "第二个被串行锁挡住"; fi
run bot_probe_llm; rc=$?
[ "$rc" = 0 ] && ok "前一个结束后锁已释放" || bad "结束后锁未释放（退出 $rc）"

# 5) 非零退出码透传
: > "$FAKE_CALLS"
FAKE_RC=3 run bot_probe_llm; rc=$?
[ "$rc" = 3 ] && ok "非零退出码原样透传" || bad "退出码应透传 3，实际 $rc"

# 6) 超时：默认开关生效、返回 124、日志说明超时，并释放锁
: > "$FAKE_CALLS"
err=$(FAKE_SLEEP=5 TEST_TIMEOUT=1 run bot_probe_llm 2>&1); rc=$?
[ "$rc" = 124 ] && ok "超时返回 124" || bad "超时应返回 124，实际 $rc"
case "$err" in *超时*) ok "超时输出提示" ;; *) bad "超时没有提示（$err）" ;; esac
run bot_probe_llm; rc=$?
[ "$rc" = 0 ] && ok "超时后锁已释放" || bad "超时后锁未释放（退出 $rc）"

# 7) cron 模板：9 条重型 bot 命令都走统一入口，且不再直接写 flock 旧行
if [ -f "$CRON_TEMPLATE" ]; then
  for sub in bot_probe_llm bot_proactive_checkin bot_close_idle_sessions bot_probe_mcp bot_scan_turns bot_eval_scan bot_prune_turn_traces; do
    if grep -q "chatapp-bot-cron.sh $sub " "$CRON_TEMPLATE"; then ok "模板含 $sub"; else bad "模板缺 $sub"; fi
  done
  if grep -Eq '^[^#].*manage\.py' "$CRON_TEMPLATE"; then bad "模板仍在 cron 行里直接调 manage.py"; else ok "模板不直接调 manage.py"; fi
  if grep -Eq '^[^#].*flock ' "$CRON_TEMPLATE"; then bad "模板仍在 cron 行里直接写 flock"; else ok "模板锁收进统一入口"; fi
else
  bad "缺 cron 模板 $CRON_TEMPLATE"
fi

[ "$fail" = 0 ] && echo "全部通过" || echo "有失败"
exit "$fail"
