---
状态: 生效中
复核: 每批读完一批后
---

# imserver 通读学习路线（新手向）

> 建立于 2026-12-19，按当前 `main`（`918decbb`）的代码与行号编写。
> 目标：**从零读懂 `imserver/`（C++20 自建 IM 服务端）的核心链路** —— 一条 WS 连接怎么鉴权、
> 一条消息怎么落库、已读怎么广播、HTTP 内部接口怎么被 Django 调用。
> 本文件既是路线图，也是进度表——每批完成后勾掉对应 checkbox。
>
> 前置：先读后端通读的 [P09 · IM 抽象层与签名](backend-guide/P09-IM抽象层与签名.md) 与
> [P10 · Celery 异步副作用](backend-guide/P10-Celery异步副作用.md) —— 那是**调用方**（Django 侧）；
> 本路线是**被调用方**（C++ 侧）。两边对读，契约才完整。

---

## 0. 怎么用这份文档

**每一批都有一册配套指导书**（读前必建概念 + 精确行号清单 + 可复制实验与预期结果 + 自查题参考答案），
开工前先打开对应那一册。用法见 [imserver-guide/README.md](imserver-guide/README.md)。

| 批次 | 指导书 | 批次 | 指导书 |
|---|---|---|---|
| I00 | [I00-环境与反馈回路.md](imserver-guide/I00-环境与反馈回路.md) | I07 | [I07-发消息主链路.md](imserver-guide/I07-发消息主链路.md) |
| I01 | [I01-启动与配置.md](imserver-guide/I01-启动与配置.md) | I08 | [I08-历史会话列表与搜索.md](imserver-guide/I08-历史会话列表与搜索.md) |
| I02 | [I02-存储底座.md](imserver-guide/I02-存储底座.md) | I09 | [I09-已读未读与多端同步.md](imserver-guide/I09-已读未读与多端同步.md) |
| I03 | [I03-HTTP入口与守卫.md](imserver-guide/I03-HTTP入口与守卫.md) | I10 | [I10-撤回删除置顶与输入中.md](imserver-guide/I10-撤回删除置顶与输入中.md) |
| I04 | [I04-令牌与多端会话.md](imserver-guide/I04-令牌与多端会话.md) | I11 | [I11-关系合规与内部接口.md](imserver-guide/I11-关系合规与内部接口.md) |
| I05 | [I05-协议帧与三端契约.md](imserver-guide/I05-协议帧与三端契约.md) | I12 | [I12-推送与横切工具.md](imserver-guide/I12-推送与横切工具.md) |
| I06 | [I06-WebSocket连接的一生.md](imserver-guide/I06-WebSocket连接的一生.md) | I13 | [I13-测试门禁与收尾横扫.md](imserver-guide/I13-测试门禁与收尾横扫.md) |

1. 按批次**顺序**推进，不要跳批。I00–I03 是地基（反馈回路 → 启动与配置 → 存储底座 → HTTP 入口），
   跳过后面的批次会变成「看天书」。
2. 每批严格走第 3 节的**五步法**，其中第 4 步（改一行做实验）**不许省**。
3. 每批写一份笔记，模板见第 5 节，存到 `docs/learning/imserver-notes/`。
4. 当场没懂的东西写进笔记的「存疑清单」，**不要停下来死磕**，攒到 I13 集中解决。

> **范围说明**：这 14 册覆盖的是核心链路（启动与配置、连接池、HTTP 入口、令牌与多端、
> 协议帧、WS 连接生命周期、发送主链路、历史/搜索、已读、撤回/删除/置顶、关系与内部接口、
> 推送与工具库、测试与门禁）。`deploy/` 的 nginx / systemd 文件、压测脚本 `scripts/bench_*.py`
> 只在 I13 导读，不逐行。运维口径的 owner 是 [docs/ops/imserver.md](../ops/imserver.md)，
> 踩坑的 owner 是 [docs/pitfalls/im.md](../pitfalls/im.md)，本路线不复制它们的内容。

---

## 1. 起点与范围（2026-12-19 复核）

| 项目 | 实测值 |
|---|---|
| 已具备 | 任意一门语言的变量/函数/类；用过 HTTP 与 JSON；后端路线 P00/P06 建立过 MySQL / Redis / JWT 的概念 |
| 尚不具备（本路线覆盖） | C++20 惯用法、CMake、Boost.Asio / Beast 异步模型、C++ 多线程与锁、MySQL C API、hiredis、Aho-Corasick、令牌桶、HMAC 签名串 |
| imserver 体量 | `src/` **53 个 `.cpp`/`.h`、13,408 行**；C++ 测试 `tests/*.cpp` **16 个文件、3,461 行**；Python 集成测试 `tests/integration/` **20 个 `.py`、4,204 行**；SQL 迁移 `migrations/` **10 个文件、135 行**（2026-12-19 实测） |
| 运行形态 | 一个进程开两个端口：**WS :9100**（客户端直连）+ **HTTP :9101**（`/internal/*` 给 Django、`/im/api/*` 给客户端读历史）；数据库 `chatapp_im`（MySQL 8）+ Redis DB2 |
| 构建方式 | 本机**不装 C++ 工具链**：一切编译与测试都在 Docker 里（`imserver/Dockerfile.dev`）；生产镜像在本地构建后上传（见 [docs/ops/imserver.md](../ops/imserver.md) §1.2） |
| Docker | 已安装（本机 29.10.1），镜像 `imserver-dev` 已存在；三条门禁统一入口 `bash scripts/verify.sh imserver` |

**结论：imserver 比后端小一个数量级（1.3 万行 vs 4.5 万行），但语言换成了 C++、模型换成了异步事件循环。
别把「通读」想成一次啃完——14 册覆盖核心链路，按批推进即可。**

---

## 2. 三条铁律（决定你会不会半途而废）

1. **只查当前这一个概念。**
   读到 `boost::asio::strand` 不认识 → 只查 `strand`，查完立刻回到原文件。
   一旦顺着 Boost 官方文档跳走，两小时后你会发现自己没在读这个项目的代码。

2. **每批必须改一行代码（或改一个断言）。**
   「看懂了」和「以为看懂了」的分界线，就是你有没有亲眼见过改坏之后测试红什么、日志打什么。

3. **不懂就记账，不糊过去。**
   写进「存疑清单」。攒着不是逃避，是避免在一处卡死整条路线。

---

## 3. 每批的标准动作（五步法，约 2 小时）

| 步 | 时长 | 做什么 |
|---|---|---|
| ① 导读 | 10 min | 只读该批对应的一节 `docs/ops/imserver.md` / `docs/api/im.md`（**不读完整篇**）。 |
| ② 逐行精读 | 60–90 min | 按指导书 §3 的行号区间逐行读，按铁律 1 查概念。边读边在笔记里记行号。 |
| ③ 追一次真实请求 | 20 min | 用 curl / Python 脚本打该批的接口或 WS 帧，对照日志与代码。 |
| ④ 改一行做实验 | 20 min | 按该批「实验」栏操作，看测试红什么 / 日志打什么，**然后改回来**。 |
| ⑤ 写笔记 + 验收 | 20 min | 按第 5 节模板写笔记，跑该批对应测试，对照第 6 节四条定义验收。 |

> 所有命令的 cwd 都是**仓库根目录**（`imserver/` 的上一层）。C++ 实验一律在 Docker 里跑，
> 命令模板见第 7 节与 I00。

---

## 4. 批次表

> 行数为 2026-12-19 的当前值（`read` 工具口径，含空行）；读之前可用
> `(Get-Content <文件>).Count` 或 `wc -l` 复核一次。文件变长是常态，本册标注的是「当时读的是哪一段」。

### 阶段一 · 地基（I00–I03）

- [ ] **I00 · 把反馈回路建起来**（不读代码，纯实操）
  - 目标：建立「改一行 → 立刻看到结果」的完整回路。没有这一步，后面全部是纸上谈兵。
  - 步骤：
    1. 确认 Docker Desktop 在跑：`docker version --format '{{.Server.Version}}'`。
    2. 跑一次单元测试：`docker run --rm -v "$PWD/imserver:/src" imserver-dev bash /src/scripts/test.sh`（首次会编译 1–2 分钟）。
    3. 跑一次「真 MySQL + Redis」的集成测试：`docker compose -p imserver-test-learn -f imserver/docker-compose.test.yml run --rm test bash /src/scripts/test_integration.sh`。
    4. 认识三个门禁：`imserver-unit` / `imserver-integration` / `imserver-http-e2e`（定义在 `scripts/gates.toml`）。
    5. 认识几个进程的分工：**imserver**（WS + HTTP）、**MySQL**（`chatapp_im`）、**Redis**（DB2：在线键 / 封禁键 / 发送配额）；Django 不在本路线里。
  - 自查：为什么构建目录默认是容器内的 `/build`，而不是仓库里的 `imserver/build`？（提示：`scripts/test.sh` 顶部注释）

- [ ] **I01 · 启动与配置**（约 1000 行）
  - 文件：`CMakeLists.txt`(60)、`src/main.cpp`(137)、`src/config.h`(109)、`src/config.cpp`(296)、`src/migrate.cpp`(163)、`migrations/001–010`、`docker-entrypoint.sh`
  - 概念：CMake 静态库 `imcore`、`io_context` + `thread_pool`、依赖装配（谁构造谁）、环境变量白名单、启动 fail-closed（非回环监听 / 必填项）、迁移执行器按 `;` 切分
  - 导读：`docs/ops/imserver.md` §1.4（`imserver.env` 每个键）
  - 实验：给 `Config::from_map` 加一个 `IM_` 变量并让 `config_test` 覆盖它；或跑两次 `--migrate` 看 `skipped` 日志。
  - 自查：为什么 `IM_MEDIA_PREFIX` 是必填项，而 `IM_MEDIA_SIGN_SECRET` 缺失只告警？

- [ ] **I02 · 存储底座：连接池、预编译语句、Redis**（约 1500 行）
  - 文件：`src/store/mysql_pool.h`(225)、`mysql_pool.cpp`(406)、`src/store/stmt.h`(164)、`stmt.cpp`(237)、`src/store/redis_client.h`(128)、`redis_client.cpp`(297)、`src/store/models.h`(125)、`migrations/001_init.sql`(53)
  - 概念：RAII `Lease`、连接池空闲 ping（MySQL `wait_timeout` 事故）、2006/2013/2055 丢连接、prepared statement 缓存、`hiredis` 同步客户端 + 互斥锁、表结构（5 张核心表 + 唯一键）
  - 实验：在 `store_test.cpp` 的 `PoolReconnectsAfterServerKill` 前后加一行日志；或在 `mysql_pool.cpp` 的 `acquire()` 里临时把 `idle_ping_ms_` 判定改坏，看连接测试怎么红。
  - 自查：`MysqlPool::Lease::query` 遇到 2006 为什么必须 `discard` 而不是把连接放回池里？

- [ ] **I03 · HTTP 入口与守卫：路由、鉴权、HMAC**（约 1400 行）
  - 文件：`src/net/guard.h`(155)、`guard.cpp`(352)、`src/net/http_api.h`(200)、`http_api.cpp` 第 1–582 行、`src/main.cpp` 第 72–91 行
  - 概念：可信代理与 `X-Real-IP`、Origin 同源兜底、`/metrics` 只许回环、`/internal/*` 来源网段 + HMAC（`ts\nMETHOD\ntarget\nbody`）、`/im/api/*` Bearer JWT、统一错误响应 `{code,message}`（imserver 不带 `request_id`）、按账号限流表
  - 导读：`docs/api/im.md`、`docs/ops/imserver.md` §2（健康检查）
  - 实验：`curl -i http://127.0.0.1:19101/internal/healthz`（200）；`/internal/stats` 不带签名（401 + 40101）；`/im/api/conversations` 不带令牌（401 + 40101）。
  - 自查：为什么「监听 0.0.0.0」会直接启动失败？为什么 `/internal/*` 不能只靠 HMAC 或只靠来源网段？

### 阶段二 · 身份、会话与协议（I04–I07）

- [ ] **I04 · 令牌与多端会话**（约 1300 行）
  - 文件：`src/auth/token.h`(117)、`token.cpp`(275)、`src/service/session_registry.h`(187)、`session_registry.cpp`(284)、`src/store/user_repo.cpp` 第 216–308 行、`src/net/ws_server.cpp` 第 558–607 / 1010–1021 行、`http_api.cpp` 第 463–491 行
  - 概念：手写 HS256 JWT（base64url / HMAC / 常量时间比较）、claims `sub/uid/iat/exp/jti/sv/ct`、`im_device_session` 按端存版本、同类端互顶（`multi_device`）、`weak_ptr` 会话表、在线键 TTL 90 秒
  - 实验：`ctest -R TokenTest`；用 `test_ws.py` 看同 uid 第二次连接把第一条踢下线（`kicked.reason=multi_device`）。
  - 自查：为什么鉴权只看令牌里的 `ct`，不看请求头？`sv=0` 的旧令牌为什么放行？

- [ ] **I05 · 协议帧与三端契约**（约 700 行）
  - 文件：`src/net/frames.h`(333)、`src/util/im_id.h`(47)、`src/util/message_kind.h`(90)、`tests/fixtures/ws/client_to_server.json`(127)、`server_to_client.json`(190)、`tests/fixtures/ws/README.md`(58)、`tests/frames_fixture_test.cpp`(359)
  - 概念：信封 `{v:1,type,data}`、上行 7 种 / 下行 12 种帧、**唯一序列化入口** `message_json`、`kicked.reason` 四个合法值、媒体 URL 读时现签、`system_notice` 跨栈常量
  - 导读：`imserver/tests/fixtures/ws/README.md`（改协议的正确姿势）
  - 实验：改 `server_to_client.json` 里某个字段名，跑 `frames_fixture_test` 看它怎么红，再改回来。
  - 自查：为什么下行 `message` 帧与 `/im/api/messages` 必须共用 `message_json`？

- [ ] **I06 · WebSocket 连接的一生**（约 1200 行）
  - 文件：`src/net/ws_server.h`(492)、`ws_server.cpp`(1159) —— 本批读连接生命周期部分（第 1–549、911–1159 行）
  - 概念：Beast 握手 → Origin 校验 → 单 IP 连接数 → 升级 → 5 秒鉴权定时器 / 15 秒空闲检查 / 75 秒断线 → 读循环 → 单写者发送队列（64 帧 / 128KB → 4004）→ 关闭码 1000/4001/4002/4003/4004 → `run_db` 捕获异常避免 `std::terminate`
  - 实验：连上 WS 不发 `auth`，5 秒后收到 `40001` 并被 `4002` 关闭；或在 `on_frame` 里临时把 `v` 校验放宽，看 `frames_fixture` 之外哪个用例会红。
  - 自查：为什么所有碰库操作都要 `run_db`，而不是在 IO 线程里直接调？

- [ ] **I07 · 发消息主链路**（约 1600 行）
  - 文件：`ws_server.cpp` 第 616–742 行、`src/service/message_service.h`(427)、`message_service.cpp` 第 781–1009 行、`src/store/conversation_repo.cpp` 第 99–233 行、`src/store/message_repo.cpp` 第 118–175 行
  - 概念：`client_msg_id` 幂等（1062 回查 / `deduped`）、`seq` 按会话单调、`lock_pair` 先 INSERT 再 `FOR UPDATE`（冷启动死锁修复）、事务里做配对/黑名单/收件人存在性校验、1213/1205 重试 8 次、敏感词只在 WS 文本路径、引用快照由服务端生成
  - 导读：`docs/pitfalls/im.md`「seq 语义」「消息类型」
  - 实验：跑 `test_send.py` 看同 `client_msg_id` 重发返回同一 `msg_id/seq`；改 `valid_client_id` 让它接受空串，看哪个测试红。
  - 自查：为什么 `im_pair` 只存 `(小, 大)` 有序对？`lock_pair` 为什么先 INSERT 再 `SELECT ... FOR UPDATE`？

### 阶段三 · 读写链路与业务面（I08–I12）

- [ ] **I08 · 历史、会话列表与搜索**（约 1500 行）
  - 文件：`http_api.cpp` 第 895–1085 行、`message_service.cpp` 第 324–367 行、`conversation_repo.cpp` 第 543–623 行、`message_repo.cpp` 第 222–327 / 503–559 行、`src/util/fulltext.h`(152)、`src/util/like.h`(72)
  - 概念：`/im/api/conversations` 大 JOIN（对端资料 + 最后一条 + `peer_read_seq` + 置顶/免打扰）、keyset 分页、`apply_visible_last` 摘要修补、`FULLTEXT ngram + LIKE` 双条件、单字关键词退回 `LIKE` 全扫、读接口限流表
  - 导读：`docs/api/im.md` 的会话/历史/搜索段、`docs/ops/imserver.md` §16.4（搜索三条路）
  - 实验：造两条消息后 `GET /im/api/messages?peer=uX`；把搜索关键词改成单个汉字，观察走的是哪条 SQL 分支。
  - 自查：`peer_read_seq` 和 `unread` 为什么不能互推？

- [ ] **I09 · 已读、未读与多端同步**（约 900 行）
  - 文件：`ws_server.cpp` 第 751–792 行、`message_service.cpp` 第 379–390 行、`conversation_repo.cpp` 第 244–389 行、`src/net/frames.h` 第 217–245 行
  - 概念：`read_seq` 是「**我**读到哪」、对端视角叫 `peer_read_seq`、`read` 帧只给对端、`self_read` 帧只给自己的其他端、`GREATEST` 落库 + 回读实库再广播、`unread` 是计数器
  - 导读：`docs/pitfalls/im.md`「已读回执的视角别搞反」「多端在线」
  - 实验：跑 `test_read.py` 与 `test_self_read.py`；把 `mark_read` 的返回值改成直接回传入参 `seq`，看哪个断言红。
  - 自查：为什么 `read` 帧不能复用给本人的其他设备？

- [ ] **I10 · 撤回、删除、置顶与输入中**（约 1300 行）
  - 文件：`ws_server.cpp` 第 801–909 行、`message_service.cpp` 第 403–438 / 450–526 行、`conversation_repo.cpp` 第 349–413 / 455–509 行、`message_repo.cpp` 第 338–438 行、`http_api.cpp` 第 932–1017 行
  - 概念：撤回 120 秒窗口 + 三种失败统一 41001、多选删除（`im_message_hidden`、`INSERT IGNORE` 的 `affected_rows` 判新隐藏、按会话减未读）、会话软删 `deleted=1`、置顶/免打扰（`pinned_at` 时间戳、重复置顶幂等）、`typing` 可丢信号（不回错误帧）
  - 导读：`docs/api/im.md` 对应段、`docs/pitfalls/im.md`
  - 实验：跑 `test_delete.py` / `test_flags.py` / `test_quote.py`；把 `decrement_unread` 的 `CAST(... AS SIGNED)` 去掉看 `unread` 为 0 时是否报 1690。
  - 自查：`conversation_delete` 为什么只通知本人的其他端，绝不通知对方？

- [ ] **I11 · 关系、合规与内部接口**（约 1700 行）
  - 文件：`http_api.cpp` 第 559–839 行、`message_service.cpp` 第 536–577 / 614–748 行、`src/store/blacklist_repo.h`(103)、`blacklist_repo.cpp`(152)、`src/store/user_repo.h`(215)、`user_repo.cpp`(356)、`src/service/session_registry.cpp` 第 123–168 行
  - 概念：`/internal/*` 16 个接口（healthz/readyz/stats、accounts/ensure、profile、send、blacklist、kick、unblock、pair、pair_list/blacklist_list、session_version、delete_account、typing、read）、`im_pair` 有序对、关系列举 keyset 分页、`/internal/kick` 的 `version`（先写版本后断连接）+ `reason`、`block` 键 TTL 24h、注销清理顺序
  - 导读：`docs/ops/imserver.md` 的内部接口一节、Django 侧 `chatapp/im/self_client.py`
  - 实验：用 `_support.call()` 调 `/internal/pair_list` 翻页；调 `/internal/kick` 带非法 `reason` 看 422。
  - 自查：`/internal/kick` 的 `version` 为什么必须先写库再断连接？

- [ ] **I12 · 离线推送与横切工具**（约 1300 行）
  - 文件：`src/service/push_notifier.h`(240)、`push_notifier.cpp`(356)、`src/util/ratelimit.h`(134)、`ratelimit.cpp`(126)、`src/util/media_sign.h`(116)、`media_sign.cpp`(147)、`src/util/sensitive.h`(144)、`sensitive.cpp`(219)、`src/util/metrics.h`(75)、`metrics.cpp`(91)、`src/util/log.h`(58)、`log.cpp`(116)、`src/util/hmac.cpp`(55)、`http_api.cpp` 第 857–867 行
  - 概念：离线推送独立线程 + 有界队列（满了丢，绝不反压发送路径）、签名口径与 Django 一致、`kind=2` 灰条不推、`/metrics` Prometheus 文本、令牌桶 `TokenBucket` / `RateTable`（4096 上限、淘汰 10 分钟空闲）、Aho-Corasick 敏感词（UTF-8 字节建树、ASCII 小写折叠）、媒体签名 `path\nexp` HMAC、按整点对齐的 `e`
  - 实验：跑 `push_notifier_test` / `ratelimit_test` / `media_sign_test` / `sensitive_test`；给 `TokenBucket` 临时改 burst，看哪个用例红。
  - 自查：为什么 `PushNotifier::notify_offline_message` 只入队，不直接发 HTTP？

### 阶段四 · 收尾横扫（I13）

- [ ] **I13 · 测试、门禁与收尾横扫**
  - 文件：`tests/CMakeLists.txt`(16)、`scripts/test.sh`、`scripts/test_http.sh`、`scripts/test_integration.sh`、`scripts/test_auth_rate.sh`、`scripts/stacks/imserver.sh`、`scripts/gates.toml`（imserver 三条）、`docs/standards/cpp.md`
  - 概念：三条门禁（unit / integration / http-e2e）与 labels（`unit` / `db`）、fixture 三端契约、集成测试的写入可见性轮询（`_support.wait_until`）、`IM_AUTH_RATE` 在 e2e 里被抬高而低阈值实例单独钉住、C++ 注释门禁
  - 实验：故意把 `token.cpp` 的 `exp <= now_s` 改成 `<`，跑 `test.sh` 看 `TokenTest.RejectsExpiryAtBoundary` 红，再改回来。
  - 横扫动作（B 路线）：
    1. 把 5 张核心表（`im_user` / `im_conversation` / `im_conversation_state` / `im_message` / `im_pair` / `im_blacklist` / `im_message_hidden` / `im_device_session`）画一张关系图，标出唯一键
    2. 翻 `migrations/001–010`，理解「模型改了 → 生成了什么」
    3. 列出全部 Redis 键（`im:online:*` / `im:block:*` / `im:sendq:*:*`）与它们的 TTL、谁写谁删
    4. 读 `docs/pitfalls/im.md` 与 `docs/ops/imserver.md`，与自己笔记的存疑清单对账
    5. **清空存疑清单**——这一批不读完不算结束

---

## 5. 笔记模板

每批新建 `docs/learning/imserver-notes/I{编号}-{主题}.md`：

```markdown
# I07 · 发消息主链路

## 这条链路
- 输入：
- 处理：
- 副作用：

## 涉及文件与行号
| 文件 | 行号 | 这里在干什么 |
|---|---|---|

## 新学到的概念（≤5 个）
| 概念 | 一句话解释 |
|---|---|

## 我的实验
- 改了什么：
- 结果：
- 我的结论：

## 存疑清单
- [ ] （没懂的，留到 I13）

## 自查题
1. 问题 → 答案
```

---

## 6. 批次完成的定义（4 条全过才算完）

1. **合上代码**能说出这条链路的 输入 → 处理 → 副作用
2. 能回答「要新增一个同类接口 / 同类帧，改哪几个文件」
3. 该批对应的测试跑绿（unit：`bash /src/scripts/test.sh`；需要库的：`test_integration.sh`；e2e：`test_http.sh`）
4. 笔记里**没有整段照抄的代码**（照抄=没消化）

---

## 7. 常用命令速查

> 全部在**仓库根目录**执行，且走 Docker（本机不需要 C++ 工具链）。命令的权威 owner 是
> [docs/standards/dev-commands.md](../standards/dev-commands.md) 与 `scripts/gates.toml`；
> 下面的写法与它们一致，只多了「学习用」的注释。

```powershell
# 0) 镜像：本机已有 imserver-dev；没有时先建一次
docker build -f imserver/Dockerfile.dev -t imserver-dev imserver

# 1) 单元测试（label=unit，85 项，不需要 MySQL/Redis）
docker run --rm -v "$PWD/imserver:/src" imserver-dev bash /src/scripts/test.sh

# 2) 只跑某一类用例：编译一次 + ctest -R（容器内 /build 每次重建）
docker run --rm -v "$PWD/imserver:/src" imserver-dev bash -c "cmake -S /src -B /build -G Ninja -DCMAKE_BUILD_TYPE=Debug >/dev/null && cmake --build /build >/dev/null && ctest --test-dir /build -R TokenTest --output-on-failure"

# 3) 集成测试（真 MySQL + Redis，label=db：store_test + message_service_test）
docker compose -p imserver-test-learn -f imserver/docker-compose.test.yml run --rm test bash /src/scripts/test_integration.sh

# 4) HTTP e2e（真 MySQL + Redis + 真起进程，跑 tests/integration/test_*.py）
docker compose -p imserver-test-learn -f imserver/docker-compose.test.yml run --rm test bash /src/scripts/test_http.sh

# 5) WS 小套件（test_ws.sh：test_ws / test_send / test_read）
docker compose -p imserver-test-learn -f imserver/docker-compose.test.yml run --rm test bash /src/scripts/test_ws.sh

# 6) 三条门禁一起跑（本地与 CI 同一套命令）
bash scripts/verify.sh imserver
```

> 说明：`imserver-test-learn` 是给自己起的 compose 项目名（可换），避免与 CI / 其他工单的
> `imserver-test-*` 容器撞车；`run --rm` 结束即删容器，但 MySQL/Redis 容器会被 compose 保留，
> 下次复用。`-v "$PWD/imserver:/src"` 在 Git Bash / WSL 下可用；PowerShell 里 `$PWD` 会展开成
> Windows 路径，建议用 Git Bash 或把路径写成 `D:/pycharmproject/chat_app/imserver`。

---

## 8. 进度记录

| 批次 | 状态 | 完成日期 | 笔记 |
|---|---|---|---|
| I00 | 环境已就绪（2026-12-19 实测：unit 85 项全绿） | — | |
| I01 | 未开始 | | |
| I02 | 未开始 | | |
| I03 | 未开始 | | |
| I04 | 未开始 | | |
| I05 | 未开始 | | |
| I06 | 未开始 | | |
| I07 | 未开始 | | |
| I08 | 未开始 | | |
| I09 | 未开始 | | |
| I10 | 未开始 | | |
| I11 | 未开始 | | |
| I12 | 未开始 | | |
| I13 | 未开始 | | |
