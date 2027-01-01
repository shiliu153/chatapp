#!/usr/bin/env bash
set -euo pipefail
export IM_MEDIA_PREFIX="${IM_MEDIA_PREFIX:-http://cdn/media/chat/}"
# 构建目录与 test.sh 同口径(理由写在那里):默认 /build 在容器内、不在仓库 bind-mount 里,
# 产物不落工作区,而且每次门禁都是干净构建(不复用单元门禁留下的超集)。
BUILD_DIR="${IM_BUILD_DIR:-/build}"
cmake -S /src -B "$BUILD_DIR" -G Ninja -DCMAKE_BUILD_TYPE=Debug
cmake --build "$BUILD_DIR"
export IM_LISTEN_WS="127.0.0.1:19100"
export IM_LISTEN_HTTP="127.0.0.1:19101"
# e2e 用一个 imserver 进程跑完全部用例文件,几十条 WS 握手全部来自回环**同一个 IP**。
# 生产口径的「每 IP 认证 1 次/秒、突发 60」是防暴力破解的 DoS 闸门,不是本套 e2e 的断言对象
# (它的默认值与实现由 tests/config_test.cpp + tests/guard_test.cpp 单测钉住,生产继续用默认值)。
# 不抬高这一组上限,整套用例会因为「认证过于频繁(42901)」在文件之间互相拖累而偶发红 ——
# 2026-12-11 加入会话撤销用例后必现(test_quote 的握手被前面文件的桶吃光)。
export IM_AUTH_RATE="${IM_AUTH_RATE:-1000}"
export IM_AUTH_BURST="${IM_AUTH_BURST:-100000}"
# 语音通话(2026-12-31):响铃超时默认 30 秒,e2e 里调短到 3 秒以便覆盖 timeout 用例
# (默认值 30000 由 tests/config_test.cpp 单测钉住)。
export IM_CALL_RING_TIMEOUT_MS="${IM_CALL_RING_TIMEOUT_MS:-3000}"
"$BUILD_DIR/imserver" --migrate
"$BUILD_DIR/imserver" &
PID=$!
trap 'kill $PID' EXIT
for i in $(seq 1 30); do
  (echo > /dev/tcp/127.0.0.1/19100) >/dev/null 2>&1 && break
  sleep 0.2
done
export IM_TEST_HTTP="http://127.0.0.1:19101/im/api"
python3 /src/tests/integration/test_history.py
python3 /src/tests/integration/test_sticker.py
python3 /src/tests/integration/test_internal.py
# /internal/send 按 client_msg_id 幂等去重(#672):同 key 只落一行 + deduped / 不带 key 每次新行 / 并发只落一行
python3 /src/tests/integration/test_internal_send.py
python3 /src/tests/integration/test_image.py
python3 /src/tests/integration/test_search.py
# 多端在线(K-2):两端并存 / 扇出 / 同类互顶 / 按端版本 / 按端踢 / 在线键
python3 /src/tests/integration/test_multi_device.py
# 多端在线(K-3):跨端已读 self_read / 跨端删除 conversation_deleted
python3 /src/tests/integration/test_self_read.py
# 输入中状态(L-1):只发对端 / 限流静默 / 未配对不发
python3 /src/tests/integration/test_typing.py
# 语音通话(2026-12-31):协议帧 / 状态机 / 多端 / 断线 / 限流 / 超时
python3 /src/tests/integration/test_call.py
# 引用回复(L-2):快照由服务端生成 / 跨会话 42201 / 已撤回标注 / 历史回放
python3 /src/tests/integration/test_quote.py
# 会话置顶 / 免打扰(N):401 / 42201 / 40401 / 置顶优先与组内排序 / 幂等 / 单方
python3 /src/tests/integration/test_flags.py
# 多选删除(T):单方历史 / 未读增减 / last_message / 搜索 / 42201 / 幂等 / 忽略他人 id / 401 / 405
python3 /src/tests/integration/test_delete.py
# 聊天文字敏感词(Q):命中 42201 且不落库不推送 / 不占 seq / 贴纸不受影响 / 内部发的不拦 / 指标
python3 /src/tests/integration/test_sensitive.py
# 内部接口 typing / read(T12):让服务端(如 bot)也能驱动「正在输入」与「已读」
# (typing 只发对端 / 对端离线仍 200 / read 回读实库 GREATEST / 无会话不广播 / 42201 / 401)
python3 /src/tests/integration/test_internal_read_typing.py
# 关系对账只读接口(S3):/internal/pair_list 与 /internal/blacklist_list
# (分页不重不漏 / 两侧合并升序 / 拉黑方向 / 空 uid / limit 缺省 500 上限 2000)
python3 /src/tests/integration/test_relation_list.py
export IM_BASE_WS="ws://127.0.0.1:19100/im/ws"
export IM_BASE_HTTP="http://127.0.0.1:19101/im/api"
python3 /repo/tools/im_e2e.py
# 每 IP 认证桶(429 + 42901)的拦截断言:上面全部用例都跑在**抬高了阈值**的共享实例上
# (见文件顶部),所以「桶会拦」这一格必须另起一个低阈值实例来打。放在最后是刻意的:
# 它只换端口、不碰共享实例,并在结尾顺带断言共享实例仍然放行(低阈值实例没污染它)。
export IM_TEST_WS_SHARED="ws://127.0.0.1:19100/im/ws"
bash /src/scripts/test_auth_rate.sh
