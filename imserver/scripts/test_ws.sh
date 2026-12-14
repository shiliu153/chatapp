#!/usr/bin/env bash
set -euo pipefail
# 构建目录与 test.sh 同口径(理由写在那里):默认 /build 在容器内、不在仓库 bind-mount 里,
# 产物不落工作区,而且每次跑都是干净构建。
BUILD_DIR="${IM_BUILD_DIR:-/build}"
cmake -S /src -B "$BUILD_DIR" -G Ninja -DCMAKE_BUILD_TYPE=Debug
cmake --build "$BUILD_DIR"
export IM_LISTEN_WS="127.0.0.1:19100"
export IM_LISTEN_HTTP="127.0.0.1:19101"
"$BUILD_DIR/imserver" --migrate
"$BUILD_DIR/imserver" &
PID=$!
trap 'kill $PID' EXIT
for i in $(seq 1 30); do
  (echo > /dev/tcp/127.0.0.1/19100) >/dev/null 2>&1 && break
  sleep 0.2
done
python3 /src/tests/integration/test_ws.py
python3 /src/tests/integration/test_send.py
export IM_TEST_HTTP="http://127.0.0.1:19101/im/api"
python3 /src/tests/integration/test_read.py
