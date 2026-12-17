#!/usr/bin/env bash
# deploy/ops/sysctl-swappiness.sh 的自测:全在临时目录里跑,不碰宿主 /etc/sysctl.conf 与 /proc。
# 覆盖:替换已有的 0 / 折叠重复行 / 追加缺失行 / 幂等(不重复备份、不改字节)/
#       --check 的通过与失败 / 配置文件不存在时报错。
set -uo pipefail
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
S="$ROOT/deploy/ops/sysctl-swappiness.sh"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
fail=0
ok() { printf 'ok   %s\n' "$*"; }
bad() { printf 'FAIL %s\n' "$*"; fail=1; }
expect_rc() { # expect_rc <描述> <期望退出码> <命令...>
  local desc=$1 want=$2; shift 2
  "$@" >/dev/null 2>&1; local got=$?
  if [ "$got" = "$want" ]; then ok "$desc"; else bad "$desc(期望退出 $want,实际 $got)"; fi
}

CONF="$TMP/sysctl.conf"
PROC="$TMP/proc"
LOG="$TMP/sysctl.log"
export FAKE_PROC="$PROC"
export FAKE_LOG="$LOG"
cat > "$TMP/fake-sysctl" <<'EOF'
#!/bin/sh
# 假 sysctl:记下参数再把「运行时值」写成 10(自测不碰真 /proc)
printf '%s\n' "$*" >> "$FAKE_LOG"
printf '10\n' > "$FAKE_PROC"
EOF
chmod +x "$TMP/fake-sysctl"
run() { SYSCTL_CONF="$CONF" SWAPPINESS_PROC="$PROC" SYSCTL_BIN="$TMP/fake-sysctl" bash "$S" "$@"; }
swappiness_lines() { grep -c '^[[:space:]]*vm\.swappiness[[:space:]]*=' "$CONF" || true; }

# 1) 把 vm.swappiness = 0 改成 10,其他行原样保留,改前留备份,运行时立即生效
printf 'net.ipv4.ip_forward = 1\nvm.swappiness = 0\nkernel.randomize_va_space = 2\n' > "$CONF"
printf '0\n' > "$PROC"
expect_rc "把 vm.swappiness=0 改成 10:退出 0" 0 run
if grep -qx 'vm.swappiness = 10' "$CONF"; then ok "配置文件写成 vm.swappiness = 10"; else bad "配置文件没有 vm.swappiness = 10"; fi
if [ "$(swappiness_lines)" = 1 ]; then ok "只剩一行 vm.swappiness"; else bad "vm.swappiness 行数不是 1"; fi
if grep -qx 'net.ipv4.ip_forward = 1' "$CONF" && grep -qx 'kernel.randomize_va_space = 2' "$CONF"; then
  ok "其他行原样保留"
else
  bad "其他行被改动或丢失"
fi
bak=$(ls "$CONF".bak.* 2>/dev/null | head -n1)
if [ -n "$bak" ] && grep -qx 'vm.swappiness = 0' "$bak"; then ok "改前有备份且内容是旧的 0"; else bad "改前备份缺失或内容不对"; fi
if grep -q -- '-w vm.swappiness=10' "$LOG"; then ok "调用了 sysctl -w vm.swappiness=10"; else bad "没有调用 sysctl -w vm.swappiness=10"; fi
if [ "$(cat "$PROC")" = 10 ]; then ok "运行时值回读为 10"; else bad "运行时值不是 10"; fi

# 2) 幂等:再跑一次不改文件、不新增备份
before=$(cat "$CONF")
backups_before=$(ls "$CONF".bak.* 2>/dev/null | wc -l | tr -d ' ')
expect_rc "重跑仍退出 0" 0 run
backups_after=$(ls "$CONF".bak.* 2>/dev/null | wc -l | tr -d ' ')
if [ "$before" = "$(cat "$CONF")" ]; then ok "重跑不改配置文件一个字节"; else bad "重跑改了配置文件"; fi
if [ "$backups_before" = "$backups_after" ]; then ok "重跑不新增备份"; else bad "重跑新增了备份"; fi

# 3) 多行重复(0 / 5)折叠成唯一的一行 10
printf 'vm.swappiness = 0\nvm.swappiness=5\nfoo = 1\n' > "$CONF"
expect_rc "重复行折叠:退出 0" 0 run
if [ "$(swappiness_lines)" = 1 ] && grep -qx 'vm.swappiness = 10' "$CONF"; then ok "重复行折叠成一行 10"; else bad "重复行未折叠成一行 10"; fi

# 4) 配置里完全没有 vm.swappiness → 追加
printf 'foo = 1\n' > "$CONF"
expect_rc "缺失时追加:退出 0" 0 run
if grep -qx 'vm.swappiness = 10' "$CONF"; then ok "缺失时追加了 vm.swappiness = 10"; else bad "缺失时没追加 vm.swappiness = 10"; fi

# 5) --check:配置与运行时都是 10 → 0;任一处不是 10 → 1
expect_rc "--check 两处都为 10:退出 0" 0 run --check
printf '0\n' > "$PROC"
expect_rc "--check 运行时为 0:退出 1" 1 run --check
printf '10\n' > "$PROC"
printf 'foo = 1\n' > "$CONF"
expect_rc "--check 配置缺 vm.swappiness:退出 1" 1 run --check
if [ "$(cat "$CONF")" = 'foo = 1' ]; then ok "--check 只读,不改配置"; else bad "--check 改了配置"; fi

# 6) 配置文件不存在 → 非 0 退出(不能静默当没这回事)
expect_rc "配置文件不存在:退出非 0" 1 env SYSCTL_CONF="$TMP/nope.conf" SWAPPINESS_PROC="$PROC" \
  SYSCTL_BIN="$TMP/fake-sysctl" bash "$S"

exit "$fail"
