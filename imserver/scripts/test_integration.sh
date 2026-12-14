#!/usr/bin/env bash
set -euo pipefail
export IM_MEDIA_PREFIX="${IM_MEDIA_PREFIX:-http://cdn/media/chat/}"
# 构建目录与 test.sh 同口径(理由写在那里):默认 /build 是容器内裸路径,不在仓库
# bind-mount 里,所以每次门禁都是干净构建,也不会把上一轮的超集产物带进这一轮。
BUILD_DIR="${IM_BUILD_DIR:-/build}"
cmake -S /src -B "$BUILD_DIR" -G Ninja -DCMAKE_BUILD_TYPE=Debug
cmake --build "$BUILD_DIR"
"$BUILD_DIR/imserver" --migrate
export IM_TEST_MYSQL_DSN="$IM_MYSQL_DSN"
export IM_TEST_REDIS_URL="$IM_REDIS_URL"
ctest --test-dir "$BUILD_DIR" -L db --output-on-failure
