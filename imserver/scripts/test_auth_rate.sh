#!/usr/bin/env bash
# 每 IP 认证桶(WS auth 帧入口,超限 429 + 42901)的端到端断言 —— 独立低阈值实例,跑完即杀。
#
# 为什么单独起一个实例:认证桶按 **IP** 分,而 e2e 里几十条 WS 握手全部来自回环 127.0.0.1。
# 共享实例(#701 起)为了让这些握手互不拖累,把 IM_AUTH_RATE / IM_AUTH_BURST 抬到
# 1000 / 100000(理由写在 test_http.sh 顶部),那个口径下「桶会拦」根本不可能被触发 ——
# 于是这条防暴力破解的闸门在自动化里完全没有断言。这里换端口起**第二个进程**:它有自己的
# IpCounter,阈值调到 4 次握手就能打穿;共享实例一个字节都不改,跑完 kill 掉,不留状态。
#
# 阈值走**独立的环境变量名** IM_AUTH_TEST_RATE / IM_AUTH_TEST_BURST,不读 IM_AUTH_RATE /
# IM_AUTH_BURST:从 test_http.sh 调进来时那两个变量是**共享实例**的 1000 / 100000,而且已经
# export 了 —— 直接 `${IM_AUTH_RATE:-0.2}` 会悄悄继承它们,用例就变成对着 100000 的桶断言
# 「第 4 次被拒」,必假红(2026-12-14 实测踩到)。
#
# 反向验证(必做):把阈值换回生产默认再跑一次,本用例必须**红** ——
#   IM_AUTH_TEST_RATE=1 IM_AUTH_TEST_BURST=60 bash /src/scripts/test_auth_rate.sh
# 期望失败在「第 4 次本应被拒」那条断言上(burst=60 时第 4 次当然放行)。它绿了只能说明
# 用例没在测桶 —— 恒绿的断言比没有断言更坏。
set -euo pipefail
export IM_MEDIA_PREFIX="${IM_MEDIA_PREFIX:-http://cdn/media/chat/}"

# 构建目录与 test.sh / test_http.sh 同口径。从 test_http.sh 调进来时二进制已经在 /build;
# 单独跑(例如上面那条反向验证)时先补一次构建,免得「找不到 imserver」被误读成用例失败。
BUILD_DIR="${IM_BUILD_DIR:-/build}"
if [ ! -x "$BUILD_DIR/imserver" ]; then
  cmake -S /src -B "$BUILD_DIR" -G Ninja -DCMAKE_BUILD_TYPE=Debug
  cmake --build "$BUILD_DIR"
fi

# 阈值:burst 小到第 4 次握手就被拒,rate 慢到「前 3 次握手期间补不回来」
# (0.2/s = 5 秒回一个令牌,而 3 次回环握手是毫秒级;给机器抖动留足余量,别在慢机上假红)。
# 改这里的默认值必须同步改 tests/integration/test_auth_rate.py 的 EXPECTED_BURST。
export IM_AUTH_RATE="${IM_AUTH_TEST_RATE:-0.2}"
export IM_AUTH_BURST="${IM_AUTH_TEST_BURST:-3}"
# 单独端口,避免与共享实例(19100/19101)抢。并发连接上限放宽:本用例只关心认证桶,
# 别让「每 IP 连接数」那条闸(握手期直接回 HTTP 429)抢先把断言带偏。
WS_PORT="${IM_AUTH_TEST_WS_PORT:-19200}"
HTTP_PORT="${IM_AUTH_TEST_HTTP_PORT:-19201}"
export IM_LISTEN_WS="127.0.0.1:$WS_PORT"
export IM_LISTEN_HTTP="127.0.0.1:$HTTP_PORT"
export IM_MAX_CONN_PER_IP="${IM_MAX_CONN_PER_IP:-64}"

# --migrate 幂等(按 im_schema_version 逐版登记);从 test_http.sh 调进来时表已经建好,
# 这里等于空转,单独跑时才真的建表。
"$BUILD_DIR/imserver" --migrate
"$BUILD_DIR/imserver" &
PID=$!
trap 'kill "$PID" 2>/dev/null || true' EXIT

for _ in $(seq 1 50); do
  (echo > "/dev/tcp/127.0.0.1/$WS_PORT") >/dev/null 2>&1 && break
  sleep 0.2
done

echo "低阈值实例:IM_AUTH_RATE=$IM_AUTH_RATE IM_AUTH_BURST=$IM_AUTH_BURST(端口 $WS_PORT/$HTTP_PORT)"
export IM_TEST_WS_AUTH="ws://127.0.0.1:$WS_PORT/im/ws"
# 由 test_http.sh 传进来(共享实例的 WS 地址):用例会顺带断言共享实例没被低阈值实例影响。
# 单独跑时为空 = 跳过那条断言。
export IM_TEST_WS_SHARED="${IM_TEST_WS_SHARED:-}"
python3 /src/tests/integration/test_auth_rate.py
