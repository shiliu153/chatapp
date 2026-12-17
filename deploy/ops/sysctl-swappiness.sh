#!/bin/bash
# =============================================================================
# 宿主机内核参数配方:vm.swappiness = 10。
#
# 事实来源(2026-12-17 主人授权入仓):生产机(47.116.114.110)2026-12-10 手工把
# /etc/sysctl.conf 的 vm.swappiness 从 0 改成 10(改前备份 /etc/sysctl.conf.bak.20261210)。
# 背景:2C2G 上 swap 常年 ~98% 是冷页滞留,不是内存不够 —— swappiness=0 时内核几乎
# 不主动把匿名页换回;详见 docs/ops/capacity-and-reliability.md §8。
#
# 为什么必须改 /etc/sysctl.conf,而不是在 /etc/sysctl.d/ 里放 99-*.conf:
#   systemd-sysctl 最后才读 /etc/sysctl.conf,同名键以它为准;阿里云默认的
#   vm.swappiness=0 在 /etc/sysctl.d/50-aliyun.conf 里,放在 sysctl.d/ 里的覆盖文件
#   会被 /etc/sysctl.conf 盖掉(2026-12-10 实测)。要改就改 /etc/sysctl.conf。
#
# 用法:
#   sudo bash deploy/ops/sysctl-swappiness.sh        # 写入 /etc/sysctl.conf 并立即生效(幂等)
#   bash deploy/ops/sysctl-swappiness.sh --check    # 只读核对:配置文件与运行时是否都是 10
#   deploy/oneclick.sh 正式部署时会自动调用(幂等)。
#
# 可覆盖的环境变量(自测用,正常部署不要设):
#   SYSCTL_CONF       配置文件,默认 /etc/sysctl.conf
#   SWAPPINESS_PROC   运行时的值,默认 /proc/sys/vm/swappiness
#   SYSCTL_BIN        写运行时值的命令,默认 sysctl
# =============================================================================
set -euo pipefail

CONF=${SYSCTL_CONF:-/etc/sysctl.conf}
PROC=${SWAPPINESS_PROC:-/proc/sys/vm/swappiness}
SYSCTL_BIN=${SYSCTL_BIN:-sysctl}
TARGET=10

die() { printf '✗ %s\n' "$*" >&2; exit 1; }
info() { printf '==> %s\n' "$*"; }
ok() { printf '✓ %s\n' "$*"; }

# 配置里的全部 vm.swappiness 值(去空白;有多行就输出多行,与 TARGET 比较时自然不等)
conf_values() {
    awk -F= '/^[[:space:]]*vm\.swappiness[[:space:]]*=/ {
        v=$2; gsub(/[[:space:]]/, "", v); print v
    }' "$CONF"
}

conf_summary() {
    local out
    out=$(conf_values | tr '\n' ',' | sed 's/,$//')
    printf '%s' "${out:-<未设置>}"
}

runtime_value() {
    tr -d '[:space:]' < "$PROC"
}

check() {
    local rc=0 v
    v=$(conf_summary)
    if [ "$v" = "$TARGET" ]; then
        ok "$CONF 里 vm.swappiness = $TARGET"
    else
        printf '✗ %s 里 vm.swappiness = %s(期望 %s)\n' "$CONF" "$v" "$TARGET" >&2
        rc=1
    fi
    v=$(runtime_value 2>/dev/null || true)
    if [ "$v" = "$TARGET" ]; then
        ok "运行时 $PROC = $TARGET"
    else
        printf '✗ 运行时 %s = %s(期望 %s)\n' "$PROC" "${v:-<读不到>}" "$TARGET" >&2
        rc=1
    fi
    return "$rc"
}

if [ "${1:-}" = "--check" ]; then
    check
    exit $?
fi

[ -f "$CONF" ] || die "找不到 $CONF"
[ -w "$CONF" ] || die "没有写权限:$CONF(需要 root)"

# 1) 配置文件:已经是唯一的一行 vm.swappiness = 10 就一个字节都不动(幂等,也不重复备份)
CUR=$(conf_summary)
if [ "$CUR" = "$TARGET" ]; then
    info "$CONF 里已是 vm.swappiness = $TARGET,不改写"
else
    BAK="${CONF}.bak.$(date +%Y%m%d%H%M%S)"
    [ -e "$BAK" ] && BAK="${BAK}.$$"
    cp -p "$CONF" "$BAK"
    TMP=$(mktemp)
    trap 'rm -f "$TMP"' EXIT
    awk -v t="$TARGET" '
        /^[[:space:]]*vm\.swappiness[[:space:]]*=/ { next }
        { print }
        END { print "vm.swappiness = " t }
    ' "$CONF" > "$TMP"
    cat "$TMP" > "$CONF"
    info "已写 $CONF:vm.swappiness = $TARGET(改前备份 $BAK)"
fi

# 2) 立即生效 + 回读核对(只看 /proc/sys/vm/swappiness 的实际值)
"$SYSCTL_BIN" -q -w "vm.swappiness=$TARGET" || die "$SYSCTL_BIN -w vm.swappiness=$TARGET 失败"
NOW=$(runtime_value 2>/dev/null || true)
[ "$NOW" = "$TARGET" ] || die "运行时 $PROC 仍是 ${NOW:-<读不到>},期望 $TARGET"
ok "vm.swappiness = $TARGET 已生效($CONF 与 $PROC)"
