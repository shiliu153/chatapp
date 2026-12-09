#!/usr/bin/env bash
set -euo pipefail
export IM_MEDIA_PREFIX="${IM_MEDIA_PREFIX:-http://cdn/media/chat/}"
cmake -S /src -B /src/build -G Ninja -DCMAKE_BUILD_TYPE=Debug
cmake --build /src/build
export IM_LISTEN_WS="127.0.0.1:19100"
export IM_LISTEN_HTTP="127.0.0.1:19101"
/src/build/imserver --migrate
/src/build/imserver &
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
export IM_BASE_WS="ws://127.0.0.1:19100/im/ws"
export IM_BASE_HTTP="http://127.0.0.1:19101/im/api"
python3 /repo/tools/im_e2e.py
