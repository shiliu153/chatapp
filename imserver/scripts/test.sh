#!/usr/bin/env bash
set -euo pipefail
export IM_MEDIA_PREFIX="${IM_MEDIA_PREFIX:-http://cdn/media/chat/}"
# 构建产物**不进仓库工作区**(2026-12-14,#785)。三条 imserver 门禁都把宿主仓库 bind-mount
# 到 /src,所以原来写死的 `cmake -B /src/build` 会往工作区里造一份 ~301 MB 的 imserver/build
# (git status 脏、磁盘被吃),而且这份产物是**增量复用**的:单元门禁编出来的超集会被后面的
# e2e / 集成门禁当缓存捡走,「该干净构建的时候没干净」。
# 默认 /build 是容器内的裸路径(不在任何挂载里):`docker run --rm` 一退产物跟着消失,
# 每次门禁都是全新 configure + 全新编译。要复用就显式覆盖,例如
#   IM_BUILD_DIR=/src/build                                   # 明确接受工作区脏(仅本地调试)
#   -e IM_BUILD_DIR=/build-cache -v im-build:/build-cache     # 用一个卷复用
BUILD_DIR="${IM_BUILD_DIR:-/build}"
cmake -S /src -B "$BUILD_DIR" -G Ninja -DCMAKE_BUILD_TYPE=Debug
cmake --build "$BUILD_DIR"
ctest --test-dir "$BUILD_DIR" -L unit --output-on-failure
