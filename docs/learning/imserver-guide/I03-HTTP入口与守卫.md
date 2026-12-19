---
状态: 生效中
复核: 每批读完一批后
---

# I03 · HTTP 入口与守卫：路由、鉴权、HMAC

> 上一批：[I02 存储底座](I02-存储底座.md) · 下一批：[I04 令牌与多端会话](I04-令牌与多端会话.md)
> 预计 2.5 小时 · 本批讲清 **:9101 上的一个请求怎么被接住、怎么被拒绝、怎么被放行**

---

## §1 本批目标

1. 能按顺序说出一个 HTTP 请求在 imserver 里的完整路径（`HttpSession` → `handle` → `route` → 分支 → 响应）；
2. 能解释「可信代理 + `X-Real-IP`」：为什么直连 9100 伪造这个头没用；
3. 能解释 Origin 校验的三条规则（无 Origin 放行 / 白名单 / 同源兜底）；
4. 能默写 `/internal/*` 的 HMAC 签名串与时间窗，并说出它和来源网段为什么是**两道闸**；
5. 能说出 `/im/api/*` 的 Bearer 鉴权做了什么（验签、封禁键、会话版本）；
6. 能说出 imserver 的错误响应格式与几个常见业务码（40101 / 40301 / 40401 / 40501 / 42201 / 42901 / 50001）。

---

## §2 读前必建概念

### 1）一个 HTTP 请求的一生

```
accept（每条连接一个 strand）
  └─ HttpSession::run() → async_read 一个请求
       └─ on_read(): 取 socket 的 remote_endpoint 作为 peer_addr（取不到 → 未指定地址 → fail-closed）
            └─ HttpApi::handle(req, peer)
                 ├─ try { route(req, peer) } catch (...) { 500 + 50001 }
                 └─ route():
                      parse_target(req.target())            ← path + 未解码的 query
                      ├─ /metrics            → 只允许回环，否则 403 + 40301
                      ├─ /internal/*         → internal_allow_.trusted(peer)（否则 403 + 40301）
                      │                        → 非 healthz/readyz 必须 verify_internal（否则 401 + 40101）
                      │                        → internal_route(req, target)
                      ├─ 只认五个 /im/api 路径，其余 404 + 40401
                      │     conversations / conversations/flags / messages / messages/delete / search
                      └─ authenticate(req)   → 失败 401 + 40101
                           → 按路径挑限流表（429 + 42901）
                           → 具体处理
```

要点：

- **一条连接只处理一个请求**：响应写完就 `shutdown` + `close`，不做 keep-alive（`HttpSession`，`http_api.cpp` 323–386 行）。
- **异常兜底**：`handle()` 把任何异常变成 `500 {"code":50001,"message":"内部错误"}`，绝不让异常逃回 `io_context`（541–549 行）。
- **路径白名单**：`/im/api/*` 只认五个路径（880–884 行），不在名单里的直接 404 —— 在鉴权之前，避免对未知路径做无谓验签。
- **方法**：`/im/api/conversations/flags` 与 `/im/api/messages/delete` 只接受 POST（405 + 40501）。

### 2）来源地址只看 socket，不看任何请求头

`HttpSession::on_read` 用 `socket_.remote_endpoint()` 取直连对端地址；取不到就用一个「未指定地址」，
它既不是回环也不在任何允许网段里 → 一律 403（**fail-closed**）。
`/internal/*` 的来源判定与 `/metrics` 的回环判定都只看这个 `peer_addr`，**不看 `X-Forwarded-For` / `X-Real-IP`**。

### 3）可信代理与 `X-Real-IP`（`net/guard`）

`X-Real-IP` 只用于**限流 key**（WS 的单 IP 连接数、鉴权令牌桶）。如果谁都能写这个头，绕过 nginx 直连 9100 就能伪造 IP、让限流形同虚设。

`net_guard::client_ip(peer, real_ip_header, trust)`（`guard.cpp` 306–317 行）的规则：

1. 只有直连对端命中 `ProxyTrust` 表（默认 `127.0.0.1`、`::1`；`IM_TRUSTED_PROXIES` 可配 CIDR）时才看头；
2. 头里必须是**一个合法的单个 IP**（`make_address` 能解析）；带逗号（多级代理拼接）、空白、非 IP 文本一律回退到对端地址；
3. 否则一律用对端地址。

`ProxyTrust::from_list`（251–280 行）支持 IPv4/IPv6 与 CIDR，**任何一项非法都抛异常**（宁可启动失败也不静默放宽）；
`trusted()` 先把 IPv4-mapped IPv6（`::ffff:127.0.0.1`）归一成 IPv4 再比（`normalize_peer`，136–144 行）。
`IM_TRUSTED_PROXIES` 被显式置空时启动会打 `trusted_proxies_empty` 警告：nginx 反代时全站会挤在 `127.0.0.1` 一个 key 上。

### 4）Origin 校验（浏览器 WS 握手用）

`net_guard::origin_allowed(origin, host, allowed)`（330–350 行）：

| 情况 | 结果 |
|---|---|
| 没有 `Origin` 头（原生 App、压测脚本） | **放行** |
| `IM_ALLOWED_ORIGINS` 非空 | 整串比较（忽略大小写与结尾 `/`），必须命中 |
| 未配置白名单 | **同源兜底**：`Origin` 的 `host[:port]` 必须等于 `Host` 头的 `host[:port]`（`:80`/`:443` 视为未写端口；只比 authority，不比 scheme） |

所以「不配白名单 ≠ 全放行」：跨站页面在 WS 握手阶段就被 `403 40301 origin not allowed` 拒掉。
站点换域名/上 HTTPS 后要同步改 `IM_ALLOWED_ORIGINS`，否则浏览器 WS 直接握手失败（前端表现是「连不上聊天」，不是 401）。

### 5）`/internal/*` 的两道闸

第一道：**来源网段**（`IM_INTERNAL_ALLOW`，默认 `127.0.0.1,::1`，支持 CIDR）。容器部署下 Django 的源地址不是回环（H-1），
所以要显式把 compose 子网写进去；非法条目启动即失败。

第二道：**HMAC 签名**（除 `healthz` / `readyz` 外全部要求）：

```
X-IM-Timestamp: <unix 秒>
X-IM-Signature: hex( HMAC-SHA256( IM_INTERNAL_SECRET,
                                  timestamp + "\n" + METHOD + "\n" + target + "\n" + body ) )
```

- `verify_internal`（`http_api.cpp` 559–582 行）：头缺一不可；时间戳与服务器时间差 > 60 秒即拒；用 `CRYPTO_memcmp` 常量时间比较；
- **body 必须逐字一致**：Django 侧 `self_client.py` 用 `separators=(",",":")`、`ensure_ascii=False` 序列化后同时用于签名和发送（后端 P09 §2.4）；
- `healthz` / `readyz` 免签名（探针）；`/internal/stats` **要**签名（它不在豁免名单里）；
- 来源不合法 → `403 + 40301`；签名错 → `401 + 40101`。两者是不同层，别混。

### 6）`/im/api/*` 的 Bearer 鉴权

`authenticate(req)`（463–491 行）：

1. 从 `Authorization` 取 `Bearer <token>`（前缀不对 → `nullopt`）；
2. `verify_token(token, cfg_.jwt_secret, now_ms)`（I04 细讲）；
3. Redis `im:block:<uid>` 存在 → 拒绝（封禁）；
4. `claims.sv != 0` 时比对 `session_version_matches(sv, users().session_version(uid, ct))` —— 与 WS 握手**同一份判定**（H-1：只修 WS 不修 HTTP 等于没修）。

任何一步失败都是 `401 + 40101 "登录已过期"`（不区分原因，不给探测信息）。

### 7）统一错误响应

```json
{"code": 40101, "message": "登录已过期"}
```

- imserver **不带 `request_id`**（那是 Django 的契约；imserver 的错误体只有两个键，`error_response`，504–512 行）；
- 业务码 = HTTP 前三位 + 两位序号；**`400` 承载 `42201` 是刻意例外**（`/internal/send` 发送失败、`/im/api/conversations/flags` 参数不合法）；
- 常见：`40101` 未授权/签名错、`40301` 禁止（来源/Origin/封禁）、`40401` 找不到、`40501` 方法不对、`42201` 参数不合法、`42901` 限流、`50001` 内部错误。

### 8）按账号限流表（`http_api.h` 187–197 行）

| 表 | 覆盖 | 速率 / 突发 |
|---|---|---|
| `read_table_` | `/im/api/conversations`、`/im/api/messages` | 2 次/秒、突发 40（=120 次/分钟） |
| `search_table_` | `/im/api/search` | 10 次/分钟、突发 5（搜索是前导通配全表扫，必须更紧） |
| `flags_table_` | `/im/api/conversations/flags` | 1 次/秒、突发 20 |
| `delete_table_` | `/im/api/messages/delete` | 1 次/秒、突发 10 |

超限统一 `429 + 42901`。`RateTable` 的实现与淘汰策略在 I12。

---

## §3 精读清单

### 1. `imserver/src/net/guard.h`（155 行）与 `guard.cpp`（352 行）

| 行（cpp） | 内容 |
|---|---|
| 44–79 | `lower_ascii` / `trim_ascii` / `strip_trailing_slashes` |
| 82–126 | `Authority` 与 `parse_authority`（去 scheme / userinfo / 路径；`:80`/`:443` 视为未写端口） |
| 136–144 | `normalize_peer`：IPv4-mapped IPv6 → IPv4 |
| 156–182 | `cidr_contains`：IPv4 整型掩码、IPv6 逐字节掩码 |
| 194–218 | `parse_listen`：`host:port`，IPv6 必须 `[::1]:9100` |
| 227 | `is_loopback` |
| 236–241 | `ProxyTrust::loopback_only` |
| 251–280 | `ProxyTrust::from_list`：CIDR / 单 IP，非法抛异常 |
| 289–294 | `ProxyTrust::trusted` |
| 306–317 | **`client_ip`**：可信代理 + 合法单 IP 才采信头 |
| 330–350 | **`origin_allowed`**：无 Origin 放行 / 白名单 / 同源兜底 |

### 2. `imserver/src/net/http_api.h`（200 行）

| 行 | 内容 |
|---|---|
| 43–46 | `Target`（path + 未解码 query） |
| 48–81 | `HttpApi` 公开接口：构造、`start`、`stop`、`handle` |
| 83–173 | 私有：`do_accept`、`route`、`internal_route`、`verify_internal`、`json_response`、`error_response`、`authenticate` |
| 175–199 | 成员：四个 `RateTable` 与 `internal_allow_` |

### 3. `imserver/src/net/http_api.cpp` 第 1–582 行

| 行 | 内容 |
|---|---|
| 64–86 | `parse_target`：按 `?` `&` `=` 切，**不做百分号解码**（需要解码的调用方自己调 `url_decode`） |
| 97–107 | `query_uint`：缺失/非法回退默认值（调用方自己 clamp） |
| 117–129 | `parse_peer`：`u12` → 12；`system_notice` → 0 |
| 163–184 | `url_decode`：`+` 当空格（与 Web 的 `URLSearchParams` 一致），非法 `%` 原样保留 |
| 221–224 | `message_json_of`：转调 `frames.h::message_json`（唯一序列化入口） |
| 247–257 | `read_flag`：`nullopt` = 这一项不改，和 `false` 不同 |
| 280–316 | `parse_msg_id`：允许字符串或整数；0/负数/前缀 0/超过 20 位都拒 |
| 323–386 | **`HttpSession`**：一条连接一个请求；`on_read` 取 `remote_endpoint`，取不到用未指定地址（→ 403） |
| 400–404 | `HttpApi` 构造：解析 `IM_INTERNAL_ALLOW` |
| 414–453 | `start` / `stop` / `do_accept`（每条连接独立 strand） |
| 463–491 | **`authenticate`**：Bearer → `verify_token` → `im:block:` → 会话版本（按 `ct`） |
| 504–531 | `error_response` / `json_response`（固定 `application/json`，`prepare_payload`） |
| 541–549 | `handle`：异常兜成 `500 + 50001` |
| 559–582 | **`verify_internal`**：时间窗 60s + `timestamp\nMETHOD\ntarget\nbody` + 常量时间比较 |

---

## §4 动手实验

> 镜像里**没有 curl**，用 `python3`（已装）发请求。

### 实验 1 · 三个入口各打一次（健康检查 / 无签名 / 无令牌）

```bash
docker compose -p imserver-test-learn -f imserver/docker-compose.test.yml run --rm test bash -c '
set -e
cmake -S /src -B /build -G Ninja -DCMAKE_BUILD_TYPE=Debug >/dev/null && cmake --build /build >/dev/null
/build/imserver --migrate
/build/imserver & PID=$!
sleep 1
python3 - <<PY
import urllib.request, urllib.error
for path in ["/internal/healthz", "/internal/stats", "/im/api/conversations"]:
    try:
        r = urllib.request.urlopen("http://127.0.0.1:19101" + path, timeout=3)
        print(path, r.status, r.read().decode()[:120])
    except urllib.error.HTTPError as e:
        print(path, e.code, e.read().decode()[:120])
PY
kill $PID
'
```

**预期**：
- `/internal/healthz` → `200 {"ok":true}`（免签名）；
- `/internal/stats` → `401 {"code":40101,"message":"bad signature"}`（来源是回环、过了第一道闸，但缺签名）；
- `/im/api/conversations` → `401 {"code":40101,"message":"登录已过期"}`（缺 Bearer）。

### 实验 2 · 跑守卫的单元测试

```bash
docker run --rm -v "$PWD/imserver:/src" imserver-dev bash -c \
  "cmake -S /src -B /build -G Ninja -DCMAKE_BUILD_TYPE=Debug >/dev/null && cmake --build /build >/dev/null && \
   ctest --test-dir /build -R GuardTest --output-on-failure"
```

对照 `tests/guard_test.cpp`：`ClientIpTrustsHeaderOnlyFromProxy`、`OriginAllowsNativeClients`、`OriginWhitelist`、`OriginFallsBackToSameOrigin`、`AuthBucketsAreBounded` 等。

### 实验 3 · 改坏 `client_ip`，看它红

把 `guard.cpp` 306–317 行的 `client_ip` 临时改成「直接返回 `real_ip_header`（非空时）」，再跑实验 2。
**预期**：`GuardTest.ClientIpTrustsHeaderOnlyFromProxy` 失败（不可信对端的头被采信了）。**改回来**。

### 实验 4 · 改坏 Origin 同源兜底

把 `origin_allowed` 里「未配置白名单」的分支临时改成 `return true;`，再跑实验 2。
**预期**：`GuardTest.OriginFallsBackToSameOrigin` 失败。**改回来**。

### 实验 5 · 看 HMAC 签名怎么算（自己算一遍）

在 compose 的 `test` 容器里（`IM_INTERNAL_SECRET` 已在环境里）：

```bash
docker compose -p imserver-test-learn -f imserver/docker-compose.test.yml run --rm test bash -c '
python3 - <<PY
import hmac, hashlib, time, json, urllib.request, os
secret = os.environ["IM_INTERNAL_SECRET"].encode()
path = "/internal/stats"
body = ""
ts = str(int(time.time()))
sig = hmac.new(secret, f"{ts}\nPOST\n{path}\n{body}".encode(), hashlib.sha256).hexdigest()
req = urllib.request.Request("http://127.0.0.1:19101" + path, data=body.encode(), method="POST",
    headers={"X-IM-Timestamp": ts, "X-IM-Signature": sig})
print(urllib.request.urlopen(req, timeout=3).read().decode())
PY
'
```

（注意：这个实验需要 imserver 在跑。可以先在同一个 `bash -c` 里像实验 1 那样先起服务、`sleep 1`、跑完 `kill`。）
**预期**：`{"online":0}` —— 和实验 1 的 401 对比，差别就在两个头。

---

## §5 自查题（先自己答，再看答案）

**Q1. 为什么 `/internal/*` 的「来源网段」和「HMAC」缺一不可？**

**参考答案**：来源网段只回答「谁可以敲门」，HMAC 回答「是不是 Django 本人」。容器部署下 Django 不在回环上（H-1），只写回环会让 `/internal/*` 全 403；但放开网段后如果没有 HMAC，同网段任何容器都能调 `/internal/kick`、`/internal/send`。所以两道闸都要，且**不能**为了救火删掉任何一道。

**Q2. 为什么 `X-Real-IP` 只在直连对端可信时才采信？**

**参考答案**：它决定限流 key（单 IP 连接数、鉴权令牌桶）。9100 一旦被绕过 nginx 直连，任何人都能伪造这个头，把限流 key 换成任意值 —— 限流形同虚设。可信代理表默认只有回环（nginx 同机反代），可用 `IM_TRUSTED_PROXIES` 加网段；头里是逗号拼接或非 IP 文本也回退到对端地址。

**Q3. 「`IM_ALLOWED_ORIGINS` 不配」是不是就全放行？**

**参考答案**：不是。不配时按同源兜底：`Origin` 的 host[:port] 必须等于 `Host` 头。跨站页面会被握手阶段 403 拒掉。只有**没有** `Origin` 的客户端（原生 App、压测脚本）直接放行。

**Q4. `verify_internal` 的签名串为什么是 `timestamp\nMETHOD\ntarget\nbody` 四段？**

**参考答案**：它把「时间、方法、路径（含 query）、请求体」都绑进签名 —— 改其中任何一个都会让签名对不上，防止重放/篡改到别的接口或别的 body。`target` 是原始请求目标（`/im/api/search?q=abc` 这种带 query 的整串），Django 侧用同一个 `path` 拼。时间窗 ±60 秒限制了重放窗口；比较用 `CRYPTO_memcmp` 避免时序侧信道。

**Q5. 为什么 `healthz` / `readyz` 免签名，而 `stats` 不免？**

**参考答案**：前两个是探针（容器/负载均衡要能直接打，不带密钥），只回 `{"ok":bool}` 之类不敏感信息；`stats` 暴露在线数，且不是探针必需，所以要求签名。代码里豁免名单是写死的两个路径（874–877 行）。

**Q6. 为什么 `authenticate` 失败统一回 `401 + 40101`，不区分「没带令牌 / 过期 / 被封禁 / 会话版本不对」？**

**参考答案**：不给攻击者探测信息；客户端对 401 的处理都是「重新拉签名/重新登录」。区别只留在服务端日志/指标里。WS 的 `handle_auth` 则会在错误帧里区分文案（`40301 账号已被封禁` 等），因为那是给用户看的。

**Q7. 为什么 `handle()` 要 catch 所有异常并回 500？不 catch 会怎样？**

**参考答案**：`HttpSession::on_read` 跑在 `io_context` 的线程里；异常逃出去会让 `io.run()` 线程退出甚至 `std::terminate`。`handle` 兜成 `500 + 50001` 保证连接总能拿到响应、进程不死。WS 侧对应的兜底是 `WsSession::run_db`（I06）。

---

## §6 卡住时查哪里

| 需要 | 去处 |
|---|---|
| 对外接口契约（`/api/v1/im/*` 与 imserver 的关系） | [../../api/im.md](../../api/im.md) |
| 内部接口清单、`IM_INTERNAL_ALLOW` 写法 | [../../ops/imserver.md](../../ops/imserver.md) §1.4 与内部接口一节 |
| L9 / H-1 入口防护的坑 | [../../pitfalls/im.md](../../pitfalls/im.md)「入口防护:L9」「第二轮安全整改」 |
| `IM_AUTH_RATE` 在 e2e 里被抬高的原因 | [../../pitfalls/im.md](../../pitfalls/im.md)「e2e 的共享实例认证桶是 1000/100000」 |
| nginx 反代配置 | `imserver/deploy/nginx-im.conf` |

---

## §7 验收

1. 能默画 `route()` 的分支顺序，并说出 `/metrics`、`/internal/*`、`/im/api/*` 各自的闸门；
2. 能默写 `/internal/*` 的签名串与时间窗，说清 body 逐字一致的原因；
3. 实验 1 看到过 200 / 401 / 401 三种响应，实验 3、4 看到过改坏后的红；
4. 能回答 §5 的 Q1、Q2、Q4；
5. 笔记 `docs/learning/imserver-notes/I03-HTTP入口与守卫.md`，勾掉总纲 I03。
