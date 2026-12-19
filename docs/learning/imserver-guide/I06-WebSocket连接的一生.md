---
状态: 生效中
复核: 每批读完一批后
---

# I06 · WebSocket 连接的一生

> 上一批：[I05 协议帧与三端契约](I05-协议帧与三端契约.md) · 下一批：[I07 发消息主链路](I07-发消息主链路.md)
> 预计 2.5 小时 · 本批读 `ws_server.cpp` 的「连接生命周期」部分（第 1–549、911–1159 行）；
> 第 558–909 行（鉴权之后的业务分发）留给 I07–I10

---

## §1 本批目标

1. 能说出从 `accept` 到一条 `WsSession` 关闭的完整状态流转；
2. 能说出握手阶段的三道校验（Origin / 单 IP 连接数 / 帧长上限）与各自的拒绝响应；
3. 能说出三个定时器（5 秒鉴权 / 15 秒检查 / 75 秒空闲）与在线键刷新（30 秒节流）；
4. 能解释发送队列的**单写者模型**与背压（64 帧或 128KB → 4004）；
5. 能说出五个关闭码（1000/4001/4002/4003/4004）分别何时出现；
6. 能说出 `run_db` 为什么必须 catch 异常（否则 `std::terminate`）；
7. 能说出 `IpCounter` 的两张表（连接计数 / 鉴权令牌桶）与它们的上限。

---

## §2 读前必建概念

### 1）连接是怎么被接住的

```
WsServer::do_accept()
  └─ acceptor_.async_accept(net::make_strand(io_), ...)
       └─ make_shared<WsSession>(socket, cfg, registry, redis, ip_counter, messages, push, db_pool, trust, sensitive)
            └─ run() → http::async_read(ws_.next_layer(), buffer_, request_)   // 先按 HTTP 读完 upgrade 请求
                 └─ on_http_read(ec, bytes)
```

**每条连接一个 strand**：同一连接的读、写、定时器回调都在这个 strand 上串行执行 —— 不用给 `WsSession` 的成员加锁
（除了 `IpCounter` / `SessionRegistry` 这种进程级共享结构）。

### 2）握手阶段：三道校验

`on_http_read`（`ws_server.cpp` 292–312 行）：

1. `client_ip_ = remote_ip()`（259–268 行）：`net_guard::client_ip(对端, X-Real-IP, trust_)` —— 只有可信代理的头才采信（I03 §2.3）；
2. `origin_allowed()`（277–282 行）→ 不通过：`reject_http(403, "origin not allowed")`，body `{"code":40301,...}`；
3. `ip_counter_.acquire(client_ip_)`（303–306 行）→ 不通过：`reject_http(429, "too many connections")`，body `{"code":42901,...}`；
4. 通过后：`set_option(websocket::stream_base::timeout::suggested(...))`、`read_message_max(cfg_.max_frame)`（默认 8192 字节），再 `async_accept`。

`reject_http`（322–341 行）写一个 JSON 响应后 `shutdown` + `close` socket，并归还 IP 名额（`release_ip`）。

### 3）定时器

| 定时器 | 代码 | 行为 |
|---|---|---|
| **鉴权超时** 5 秒 | `arm_auth_timer`（368–379 行） | 5 秒内没 `authed_` → 入队 `error_frame(40001, "请先发送 auth 帧")`，`close_code_=4002`，`do_write()`；鉴权成功时 `auth_timer_.cancel()`（603 行） |
| **空闲检查** 每 15 秒 | `arm_idle_timer`（388–405 行） | `now - last_frame_ > 75s` → `do_close(1000)`；否则已鉴权就 `refresh_online()` 并续期 |
| 在线键刷新 | `refresh_online`（414–426 行） | 30 秒节流：`now - last_online_ms_ >= 30000` 才 `registry_.touch_online(uid_)` |

心跳口径：`auth_ok_frame` 里 `heartbeat_sec = 25`（客户端每 25 秒发一次 `ping`，服务端回 `pong`）；75 秒 = 连续 3 次没动静。
`last_frame_` 在 `on_accept` 与每次 `on_read` 成功时更新（355、484 行）。

### 4）读循环与分发

```
do_read() → async_read → on_read(ec, bytes)
   ec → do_close(1000)
   刷新 last_frame_；authed_ 时 refresh_online()
   payload = buffers_to_string(buffer_.data()); buffer_.consume(...)
   try { on_frame(payload); } catch (...) { send_raw(error_frame(42201, "帧格式错误")); }
   if (!closing_) do_read();
```

`on_frame`（507–549 行）：

- `!frame.is_object() || frame.value("v",0) != 1` → `42201 协议版本错误`；
- 未鉴权：只接受 `type == "auth"`；其它 → `40001 请先发送 auth 帧` + `close_code_ = 4002`；
- 已鉴权：`ping` → `pong_frame(now_ms())`；`send` / `read` / `typing` / `revoke` / `conversation_delete` → 各自的 `handle_*`；未知类型 → `42201 未知帧类型`。

### 5）单写者发送队列（背压）

- `send_raw(frame)`（918–933 行）：**任意线程可调**；`net::post(ws_.get_executor(), ...)` 投到会话 IO 线程；`closing_` 直接丢；
  入队 `outbox_`，累加 `outbox_bytes_`；**队列 > 64 帧或 > 128KB → `close_code_ = 4004`**，然后 `do_write()`。
- `do_write()`（942–958 行）：`writing_` 为真直接返回（**单写者**：同一时刻只有一个 `async_write` 在途）；
  队列空且有 `close_code_` → `do_close(*close_code_)`；否则取队首 `async_write`。
- `on_write`（968–982 行）：失败 → `do_close(1000)`；成功 → 扣字节、弹队首、继续 `do_write()`；队列空且有待关闭码 → `do_close`。

**为什么要有上限**：客户端读得慢时，服务端的发送队列会无限涨（内存被打爆）。超限就 4004 关掉这条连接 ——
宁可断开一个坏客户端，也不让一个连接拖垮进程。

### 6）关闭码

| 码 | 含义 | 何时 |
|---|---|---|
| `1000` | 正常关闭 | 读失败 / 空闲超 75 秒 / 写失败 |
| `4001` | 被踢下线 | `kick(reason)`：先入队 `kicked` 帧再关 |
| `4002` | 鉴权失败 | 未鉴权、token 无效/过期、会话版本不对、5 秒超时 |
| `4003` | 封禁 | `im:block:<uid>` 存在 |
| `4004` | 发送队列溢出 | `outbox_ > 64` 帧或 `> 128KB` |

`do_close(code)`（991–1001 行）是**幂等**的：`closing_` 置真、取消两个定时器、`async_close` → `on_close`。
`on_close`（1010–1021 行）：`release_ip()`、`registry_.unregister(uid_, client_type_, this)`、
若该 uid 已无在线连接则 `redis_.del("im:online:" + uid)`、`socket().close()`。

`kick(reason)`（1067–1078 行）：post 到会话 IO 线程 → `outbox_.push_back(kicked_frame(reason))` → `close_code_ = 4001` → `do_write()`。
发完 `kicked` 帧后才真正关闭（队列清空才执行 `do_close`）。

### 7）`run_db`：把碰库任务丢进 DB 线程池

`run_db(task)`（1044–1058 行）：

```cpp
net::post(db_pool_, [self, task = std::move(task)] {
  try { task(); }
  catch (const std::exception& error) {
    log_error("db_task_failed", ...);
    net::post(self->ws_.get_executor(), [self] { self->send_raw(error_frame(50001, "服务暂不可用")); });
  }
});
```

**异常穿出 `thread_pool` 的 lambda 会 `std::terminate` 整个进程**（`docs/pitfalls/im.md`「DB 线程池里的异常会 std::terminate」）。
所以所有碰库路径都走 `run_db`；任务内部还要自己处理业务错误（比如 `send` 返回 `42201`/`40302`，那是返回值不是异常）。

### 8）`IpCounter`（`ws_server.h` 56–123 行，`ws_server.cpp` 132–202 行）

- `counts_`：`ip → 当前连接数`，`acquire` / `release` 加锁；`release` 减到 0 就 `erase`（不随历史 IP 涨内存）；
- `auth_buckets_`：`ip → {TokenBucket, seen_ms}`，`allow_auth(ip, now_ms)`；
  桶数上限 `max_auth_buckets_ = 20000`：先淘汰 10 分钟没活跃的桶，仍满则整体 `clear()` 并打 `auth_buckets_reset` 警告（只丢一个限流窗口，不涨内存）；
- 参数来自 `Config`：`max_conn_per_ip`（默认 20）、`auth_rate_per_sec`（1.0）、`auth_burst`（60.0）；
- `auth_bucket_count()` 供观测与测试。

**认证桶只在 WS `auth` 帧上**，`/im/api/*` 没有这一层（HTTP 是按账号的读/写桶）。

### 9）`allow_send_quota`（435–451 行）

- 键 `im:sendq:<uid>:<minute>`，`INCR`；`count == 1` 时 `SETEX 120`；
- `count <= cfg_.send_per_minute`（默认 120）放行；
- `redis_.incr` 返回负值（故障）→ 放行，由单连接令牌桶兜底（`send_bucket_` 20/s、突发 40，`ws_server.h` 424 行）。

---

## §3 精读清单

### 1. `imserver/src/net/ws_server.h`（492 行）

| 行 | 内容 |
|---|---|
| 56–123 | `IpCounter`：`acquire` / `release` / `allow_auth` / `auth_bucket_count`；`AuthBucket` |
| 125–432 | `WsSession`：构造（146–149）、`run`（158）、`kick`（166）、`send_raw`（174）、私有状态机与成员 |
| 393–431 | 会话成员：`ws_` / `outbox_` / `authed_` / `writing_` / `closing_` / `uid_` / `client_type_` / 两个定时器 / 三个令牌桶（`send_bucket_` 20/40、`read_bucket_` 2/30、`typing_bucket_` 0.5/3） |
| 434–492 | `WsServer`：构造、`start`、`stop`、`do_accept`、`ip_counter_`、`trust_`、`sensitive_` |

### 2. `imserver/src/net/ws_server.cpp`（1159 行）——本批范围

| 行 | 内容 |
|---|---|
| 59–63 | `now_ms()` |
| 72–92 | `parse_uid`：`u` 后必须整串数字、长度 ≤ 20（拒绝 `u12abc`） |
| 115–121 | `is_sticker_id` |
| 132–202 | `IpCounter` 全部实现（含桶淘汰） |
| 220–235 | `WsSession` 构造（只初始化成员与两个定时器） |
| 244–250 | `run()`：先读 HTTP upgrade 请求 |
| 259–268 | `remote_ip()`：`client_ip(对端, X-Real-IP, trust_)` |
| 277–282 | `origin_allowed()` |
| 292–312 | **`on_http_read`**：Origin → 单 IP 连接数 → `read_message_max` → `async_accept` |
| 322–341 | `reject_http`：403/429 JSON + 关 socket + 归还名额 |
| 350–359 | `on_accept`：`last_frame_`、两个定时器、`do_read()` |
| 368–379 | `arm_auth_timer`：5 秒 |
| 388–405 | `arm_idle_timer`：15 秒检查、75 秒断线、`refresh_online` |
| 414–426 | `refresh_online`：30 秒节流 |
| 435–451 | `allow_send_quota`：Redis 每分钟配额 |
| 460–498 | `do_read` / `on_read` |
| 507–549 | **`on_frame`**：版本校验、未鉴权只认 `auth`、已鉴权按 `type` 分发 |
| 918–933 | **`send_raw`**：post 到会话线程、入队、64 帧/128KB → 4004 |
| 942–958 | `do_write`：单写者 |
| 968–982 | `on_write`：扣字节、弹队、续写、收尾关闭 |
| 991–1001 | `do_close`：幂等，取消定时器，`async_close` |
| 1010–1021 | `on_close`：归还 IP、注销会话、最后一个连接才删在线键 |
| 1030–1035 | `release_ip` |
| 1044–1058 | **`run_db`**：异常捕获转 50001 |
| 1067–1078 | `kick`：入队 `kicked` 帧 + `close_code_=4001` |
| 1093–1159 | `WsServer` 构造（`ip_counter_` / `trust_` / `sensitive_.load`）、`start`、`stop`、`do_accept` |

> 第 558–607 行 `handle_auth` 已在 I04 读；第 616–909 行的 `handle_send` / `on_send_result` / `handle_read` /
> `handle_typing` / `handle_revoke` / `handle_delete` 在 I07–I10 读。

---

## §4 动手实验

### 实验 1 · 跑 WS 小套件（已在本批重跑一次）

```bash
docker compose -p imserver-test-learn -f imserver/docker-compose.test.yml run --rm test bash /src/scripts/test_ws.sh
```

**预期**：`test_ws.py`（同 uid 互顶 + ping/pong）、`test_send.py`（发消息 + 幂等 + 未配对 40302）、
`test_read.py`（已读回执 + 不回退 + 限流）依次通过，末尾打印 `test_read ok: ...`。

### 实验 2 · 连上不发 `auth`，看 5 秒超时

```bash
docker compose -p imserver-test-learn -f imserver/docker-compose.test.yml run --rm test bash -c '
set -e
cmake -S /src -B /build -G Ninja -DCMAKE_BUILD_TYPE=Debug >/dev/null && cmake --build /build >/dev/null
/build/imserver --migrate
/build/imserver & PID=$!
sleep 1
python3 - <<PY
import asyncio, json, websockets
async def main():
    ws = await websockets.connect("ws://127.0.0.1:19100/im/ws")
    print("frame:", await asyncio.wait_for(ws.recv(), 8))
    try:
        await ws.recv()
    except websockets.ConnectionClosed as e:
        print("close code:", e.code)
asyncio.run(main())
PY
kill $PID
'
```

**预期**：约 5 秒后打印 `frame: {"v":1,"type":"error","data":{"code":40001,"message":"请先发送 auth 帧"}}`，
然后 `close code: 4002`。

### 实验 3 · 看认证令牌桶的上限行为

```bash
docker run --rm -v "$PWD/imserver:/src" imserver-dev bash -c \
  "cmake -S /src -B /build -G Ninja -DCMAKE_BUILD_TYPE=Debug >/dev/null && cmake --build /build >/dev/null && \
   ctest --test-dir /build -R IpCounterTest --output-on-failure"
```

把 `ws_server.h` 里 `IpCounter` 构造函数的 `max_auth_buckets = 20000` 默认值改成 `1`，再跑一次。
**预期**：`IpCounterTest.AuthBucketsAreBounded` 失败（桶数上限不再生效）。**改回来**。

### 实验 4 · 把 75 秒空闲改成 5 秒（可选）

把 `arm_idle_timer` 的 `idle > std::chrono::seconds(75)` 临时改成 `5`，跑实验 1。
**预期**：`test_send.py` 之类如果在同一连接上等超过 5 秒会看到连接被 1000 关闭（具体是否红取决于用例时长）；
也可以按实验 2 的方式连上并 `auth` 后等 10 秒观察。**改回来**。

---

## §5 自查题（先自己答，再看答案）

**Q1. 为什么每条连接要建在独立的 `strand` 上？**

**参考答案**：`io_context` 有多个线程在 `run()`。同一连接的读、写、定时器回调如果并发执行，`outbox_` / `writing_` / `closing_` 这些成员就会被竞态访问。`make_strand(io_)` 保证同一条连接的回调串行，会话内部不需要加锁。

**Q2. `send_raw` 为什么必须 `post` 到会话的 executor，不能直接 `outbox_.push_back`？**

**参考答案**：`send_raw` 会被任意线程调用 —— 别的会话的 IO 线程（`SessionRegistry::send_to`）、DB 线程池（`run_db` 的回调）、HTTP 线程（`/internal/send` 的 `send_to`）。直接改 `outbox_` 会和本会话 IO 线程上的 `do_write` 竞态。`post` 到 `ws_.get_executor()` 就排到了这条连接的 strand 上。

**Q3. 发送队列为什么要设 64 帧 / 128KB 的上限，超了为什么是「关连接」而不是「丢帧」？**

**参考答案**：对端读得慢时队列会无限增长，把内存打爆。丢帧会让消息语义出错（比如丢了 ack 客户端会一直重试）；关连接（4004）是明确的背压信号：客户端重连后可以靠历史/补拉恢复。一个坏连接不能拖垮整个进程。

**Q4. 为什么 `run_db` 里必须 `try/catch`？不 catch 会怎样？**

**参考答案**：`db_pool_` 是 `boost::asio::thread_pool`，投进去的 lambda 抛异常会直接 `std::terminate` 整个进程（`docs/pitfalls/im.md` 有记录）。`run_db` 捕获后记 `db_task_failed` 日志，并往会话线程 post 一条 `50001 服务暂不可用`，让客户端重试。

**Q5. 5 秒鉴权超时、75 秒空闲、25 秒心跳三者是什么关系？**

**参考答案**：`auth_ok` 告诉客户端 `heartbeat_sec=25`，客户端每 25 秒发一次 `ping`；服务端每 15 秒检查 `last_frame_`，超过 75 秒（≈ 3 个心跳周期）没有上行帧就按 1000 关闭 —— 防的是半开连接/僵尸连接。5 秒鉴权超时是握手后一直不发 `auth` 的连接：回 `40001` 并以 `4002` 关闭，避免未鉴权连接占着 IP 名额。

**Q6. `kick()` 为什么先入队 `kicked` 帧、再等队列清空才关闭？**

**参考答案**：客户端必须收到 `kicked` 帧和 `reason` 才能停止重连并强退（否则两台设备会互相顶号）。如果直接 `do_close(4001)`，`kicked` 帧可能来不及写出。所以 `kick()` 把帧入队、置 `close_code_=4001`，`do_write`/`on_write` 在队列清空后才执行 `do_close`。

**Q7. 认证令牌桶为什么要有 20000 的上限和「先淘汰 10 分钟空闲、再整体清空」？**

**参考答案**：桶按 IP 建，如果每个新 IP 都永久留一个条目，内存会随任意来源 IP 无限涨。10 分钟没再鉴权的桶本身早已回满，丢掉不影响限流强度；仍满就整体清空（打 `auth_buckets_reset` 警告），只丢失一个限流窗口，这是有意的兜底。

**Q8. 为什么 `on_close` 里 `release_ip()` 是幂等的？有哪些路径会调它？**

**参考答案**：拒绝握手（`reject_http` 写完响应）、升级失败（`on_accept` 的 ec 分支）、正常关闭（`on_close`）都会归还名额。`released_ip_` 与 `ip_acquired_` 两个标志保证只真正 `release` 一次，否则会把别的连接的计数减掉。

---

## §6 卡住时查哪里

| 需要 | 去处 |
|---|---|
| 入口防护 L9（可信代理 / Origin / 连接数） | [../../pitfalls/im.md](../../pitfalls/im.md)「入口防护:L9」 |
| DB 线程池异常 `std::terminate` | [../../pitfalls/im.md](../../pitfalls/im.md)「DB 线程池里的异常会 std::terminate」 |
| 认证桶在 e2e 里被抬高、低阈值实例单独钉 | [../../pitfalls/im.md](../../pitfalls/im.md)「e2e 的共享实例认证桶是 1000/100000」 |
| 多端在线与踢下线 | [I04](I04-令牌与多端会话.md)、[../../pitfalls/im.md](../../pitfalls/im.md)「多端在线」 |
| Nginx 的 `/im/ws` 配置（Upgrade / `proxy_read_timeout`） | [../../ops/imserver.md](../../ops/imserver.md) §1.6 |

---

## §7 验收

1. 能按顺序说出「accept → 握手三道校验 → 定时器 → 读循环 → 关闭」；
2. 能说出三个定时器的秒数与各自防什么；
3. 能解释单写者发送队列与 4004 背压；
4. 能说出五个关闭码与 `run_db` 的异常兜底；
5. 实验 2 亲眼看到 5 秒后的 `40001` 与 `4002` 关闭；实验 3 看到过红；
6. 笔记 `docs/learning/imserver-notes/I06-WebSocket连接的一生.md`，勾掉总纲 I06。
