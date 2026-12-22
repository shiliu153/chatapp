# 1000 QPS 容量目标 — 方案设计（2026-12-22）

> 状态：**待拍板**（无实施计划，未改任何代码）。
> 输入：主人 2026-12-22 提出「现在 QPS 只有几十，需要提高到至少 1000，先出方案」。
> 依据：[容量与可靠性](../../ops/capacity-and-reliability.md)、
> [读基线 2026-11-04](../../reports/read-baseline-2026-11-04.md)、
> [写基线 2026-11-03](../../reports/write-baseline-2026-11-03.md)、
> [4C8G 打崩演练 2026-12-14](../../reports/4c8g-chaos-2026-12-14.md)、
> [4C8G 72h 烤机 2026-12-19](../../reports/4c8g-soak-2026-12-19.md)、
> [4C8G 全接口压测 2026-12-19](../../reports/4c8g-full-api-2026-12-19.md)。

## 0. 先给结论

1. 「几十」对应的是**业务接口**：2C2G 上 `GET /users/me` 52 rps、`GET /discovery/candidates`
   28.5 rps、`POST /discovery/swipe` 40 rps、上传 26 rps（2026-11-04 / 11-03 实测）。
   同一台机器的极简公开读 `GET /api/v1/app/config` 是 476 rps —— 如果「几十」说的是它，
   口径对不上，方案侧重点会完全不同（§2）。
2. **2C2G 直接到 1000 没有任何捷径**；升到 4C8G 也不是一升就到：4C8G 上极简读 2627 rps，
   但鉴权读 `users/me` 只到 221 rps、写饱和 ~220 rps（2026-12-14 / 12-19 实测）。
3. 推荐路线（§4 的 S2）：**先定口径 → 升到 4C8G → 把每请求的热路径做薄**
   （热点读缓存 + 合并鉴权 / 会话 / 限流 / 在线的依赖调用）→ 仍不达标再上 8C16G 或第二台 4C8G。
   只升配不改代码，业务鉴权读大约 200 rps 量级，离 1000 差 4–5 倍。
4. 需要主人拍板 3 件事：口径（§2）、硬件预算（§4）、是否允许改热路径（§5）。

## 1. 现状：数字与出处

| 环境 | 路径 | 实测 | 日期 / 出处 |
|---|---|---|---|
| 2C2G 生产 | 公开极简读 `GET /app/config` @100 并发 | 476 rps / p99 443ms | 2026-11-04 read-baseline §2 |
| 2C2G 生产 | 鉴权读 `GET /users/me` @20 并发 | 52 rps / p50 372ms | 2026-11-03 write-baseline §2 |
| 2C2G 生产 | `GET /discovery/candidates` @20 并发 | 28.5 rps / p99 2.35s | 2026-11-04 read-baseline §4 |
| 2C2G 生产 | 写 `POST /discovery/swipe` 真饱和 | ~40 rps | 2026-11-03 write-baseline §2 |
| 2C2G 生产 | 70/30 混合、30 分钟持续 | 166 rps | 2026-11-04 read-baseline §5.2 |
| 4C8G 压测机 | `GET /app/config` @100，`-w 2 --threads 4` | 1450 rps | 2026-12-14 chaos §2.1 |
| 4C8G 压测机 | `GET /app/config` @100，`-w 8 --threads 4` | 2627 rps | 2026-12-14 chaos §2.1 |
| 4C8G 压测机 | `GET /users/me` @20 并发 | 221 rps / p99 182ms | 2026-12-19 full-api |
| 4C8G 压测机 | `GET /users/tags` / `GET /users/me/preference` @20 | 491 / 450 rps | 2026-12-19 full-api |
| 4C8G 压测机 | 写 `POST /discovery/swipe` 真饱和（400 账号） | ~220 rps | 2026-12-14 chaos §9 |
| 4C8G 压测机 | 72h 混合稳态（80 并发读 + 低速写 + 1000 WS） | 读 2348 rps / 0 错误 | 2026-12-19 soak §0 |

## 2.「1000 QPS」必须先写死口径

同一台 4C8G 上 `app/config` 2627 rps、`users/me` 221 rps、写 220 rps —— 差 10 倍。
不先把下面 5 个量定下来，「到 1000」既不能验收也不能复现：

1. **流量构成**。按生产 Prometheus `http_requests_total{route}` 最近 7 天的 Top 路由占比加权；
   没有可用数据时用下面这个**默认权重（假定，待确认）**：
   - 60% 轻读：`GET /api/v1/app/config`、`GET /api/v1/im/images/auth`、`GET /api/v1/users/tags`；
   - 30% 鉴权读：`GET /api/v1/users/me`、`/users/me/preference`、`/notifications/unread_count`、`/matches` 等；
   - 10% 写：`POST /api/v1/discovery/swipe`（少量其它写）。
2. **SLO**：0 个 5xx、0 个非预期 429；p95 ≤ 300ms、p99 ≤ 1s（以实测报告写出为准，不达标就标不达标）。
3. **时长**：**30 分钟持续**（2026-11-04 的 2C2G 长跑从 476 掉到 166 rps 的教训：30 秒短测会盖住换页/长跑塌陷）。
4. **链路与位置**：走 nginx → gunicorn 全链路（至少补测一次；不能只测直连）；
   **压测器必须独立机器**（[perf/README](../../../perf/README.md) 铁律；4C8G 上 4000 并发是被同机压测器 CPU 拖垮的假象）。
5. **不算进 QPS 的**：`/api/v1/health`、`/api/v1/readyz`（`ProbeThrottle` 按 IP 限流，2026-12-19 已实测会 429）、
   `/ops/**`、`/admin`、上传类（`POST /im/images` 等单独测）、WebSocket（单独口径）。

> 按 2026-11-04 决策记录的口径「1–2 rps/在线用户」，1000 QPS 约等于 500–1000 个同时在线用户 ——
> 这远高于当前个位数真实用户，是一次**容量目标/演练**，不是当前业务需要。数字要能对得上真实口径。

## 3. 瓶颈：为什么现在只有几十

1. **每请求 CPU 是主因**：2C2G 同机裸 WSGI 2626 rps vs Django 478 rps（5.5×），单请求 Django 2.7ms
   （2026-11-04 read-baseline §3.3）；2 核 GIL 理论天花板约 740 rps，实测 476。
   4C8G 上 `-w 8 --threads 4` 到 2627 rps 后，天花板变成 gunicorn 并发位而不是核数（chaos §9.3）。
2. **鉴权读为什么只有 52 rps（2C2G）/ 221 rps（4C8G）**：一次 `GET /users/me` 路径上至少叠了
   - JWT 校验 + `User` 查库 + `accounts.device_session.current_version()` 每请求再查一次 `DeviceSession`；
   - `get_profile()` 的 `Profile` / `Preference` 两次 get_or_create、`tags`、`photos`、`voice`；
   - `presence.touch`（Redis 写）+ `activity.touch`（Redis pipeline）+ 按用户限流（Redis get/set）；
   - `DATABASES["default"]["CONN_HEALTH_CHECKS"] = True`：复用连接的每请求多一条 `SELECT 1`。
   折算下来 ~18ms CPU/请求（4 核 ÷ 221 rps）。
3. **写为什么 40 rps**：事务 + 限流 + 配对判定；4C8G 饱和时 web 吃满 2 个核而 MySQL 只有 <1% CPU（chaos §2.2）——
   瓶颈也在 Django 不在数据库。
4. **高成本端点**：`candidates` / `daily` 冷池全表扫 115ms、热视图仍 20.5ms / 4 条 SQL（2026-11-04 §4）；
   2026-12-19 60 并发 p99 ~9.3s。它们会把 1000 QPS 的混合场景拖垮，需要单独处理。

### 3.1 CPU 预算（量级估算，用来判断「要不要改代码」）

按 4C8G 的实测吞吐折算「每 rps 占几核」（4 核满载口径）：

| 路径 | 4C8G 实测 rps | 折合核 / rps |
|---|---|---|
| `app/config` | 2627 | ≈ 0.0015 |
| `users/me` | 221 | ≈ 0.018 |
| `swipe` 写 | 220 | ≈ 0.018 |

按默认 60/30/10 的混合：`600×0.0015 + 300×0.018 + 100×0.018 ≈ 8.2 核`。
**4C8G 满打满算也差 2 倍，8C16G 也几乎没有余量** —— 只能把每请求做便宜，或接受更高规格。
（这是按已测吞吐折算的量级，不是 profiler 数据；Phase 0/2 要用 `perf` 复测。）

## 4. 候选路线

| | 方案 | 内容 | 业务鉴权读上限（估） | 月成本 | 周期 |
|---|---|---|---|---|---|
| S0 | 不动 | 2C2G 现状 | 52 rps | 0 | — |
| S1 | 只升配 | 4C8G + `gthread -w 8 --threads 4`（oneclick 的 4c8g 画像） | ~220 rps | +¥100–200，**以控制台实价为准** | 当天 |
| S2 | **升配 + 热路径减负（推荐）** | S1 + §5 Phase 2 的七项 | 目标 1000（混合口径，见 §2） | 同 S1 | 1–2 周 |
| S3 | 两节点 | 2×4C8G + nginx upstream，共享 MySQL / Redis / 媒体；沿用双机设计 | S2 的约 2 倍 | +¥200–400 + 改造 | 2–3 周 |
| S4 | 8C16G | 单机更大规格 + 调参 + 热路径 | 约 S2 的 2 倍 | 待控制台 | 当天 |

推荐 S2：先把单机内的便宜收益吃完（4C8G 压测机现成、测量手段现成），
达不到 1000 再按触发条件走 S3/S4；这也符合 2026-11-04 决策记录「先升配，不够再双机」的顺序。

## 5. 推荐路线：四个阶段

### Phase 0 — 口径落地与可复现基线（backend 一单，不动业务代码）

- 取生产 Prometheus `http_requests_total{route}` 近 7 天占比定权重；没有就用 §2 默认权重并标注「假定」。
- 扩 `perf/run.py` 支持多路径加权混合（例如 `--mix-file`），一条命令跑出 §2 口径的 QPS / p99 / 错误率 JSON。
- 在 2C2G 与 4C8G 各跑一次，把「几十」与「4C8G 现状」写进 `docs/reports/`。
- 验收：同一命令、同一机器可复现；`perf.test_run` 自测绿；`scripts/verify.sh backend` 绿。

### Phase 1 — 升到 4C8G（主人操作，不派工单）

- 现网是宝塔 + supervisor 形态；升配后要确认 gunicorn 参数是 `gthread -w 8 --threads 4`
  （2C2G 时是 `-w 2`；compose 形态的 oneclick 已按机器规格选画像，见 [runbook §10.3](../../ops/runbook.md)）。
- 或把生产迁到现成的 4C8G 压测机（compose 形态，`CHATAPP_MEM_PROFILE=4c8g`）。
- 预期：`app/config` ~2600 rps、`users/me` ~220 rps、写 ~220 rps。验收：业务鉴权读 ≥200 rps。

### Phase 2 — 热路径减负（backend，按收益 / 成本排序）

> 每一行都是**待测的假设**，是否做、做几项，以 Phase 0 的基线里 Top 路由的耗时占比为准；
> 每做一项都要有 `scripts/verify.sh backend` 绿 + `perf` 前后对比。

| # | 改什么 | 预期省掉 | 风险 / 约束 |
|---|---|---|---|
| 1 | 鉴权上下文缓存：`DeviceSession` 版本、`User` 行（含封禁态）按用户缓存到 Redis | 每请求少 2 条 SQL | 登录 / 踢下线 / 封禁 / 注销 / 解封必须失效；封禁与单设备语义不得放松（要有逐条失效测试） |
| 2 | `CONN_HEALTH_CHECKS=False`（或降低探活频率） | 每请求少 1 条 `SELECT 1` | MySQL 重启后首个复用连接可能报错一次；需配合重试 / 探活兜底 |
| 3 | 限流合并：同请求多个 throttle 用 Lua / pipeline 一次往返 | 每请求少 2–4 次 Redis 往返 | 额度语义必须与现状一致（429 行为有测试锁住） |
| 4 | 在线 / 活跃合并：`presence.set` 与 `activity` pipeline 合并，或按用户 30s 合并写 | 每请求少 1–2 次 Redis 往返 | 「在线 = 120s 窗口」不受影响 |
| 5 | API 路径中间件瘦身：短路 Session / Messages / CSRF / Authentication 等仅 admin/ops 需要的中间件 | 每请求省 ~0.3–1ms | 必须验证 `/ops`、`/admin` 仍正常；别动请求 ID / metrics 中间件 |
| 6 | 访问日志异步：`QueueHandler` / `QueueListener`（或采样） | 省掉每请求同步写盘与格式化 | 错误日志全量保留；采样比例可调 |
| 7 | 热点读缓存：`/users/me`、`/users/me/preference`、`/users/tags` 按用户版本号缓存响应（复用 `config/cache_utils` 的版本失效） | 命中路径从 ~18ms 降到 ~1–3ms | 所有相关写路径都要 bump 版本；用测试锁住（参照 candidates 缓存的三防与一致性测试） |
| 8 | 候选池 `candidates` / `daily` 继续按 2026-11-04 §4 的备选（Redis 集合 / 物化 shuffle 序） | 避免它们拖垮混合场景 | 改动大，**单开一单** |

预期：`users/me` 从 221 rps 提到 800–1200 rps（**估算，待测**）；混合场景的目标是 4C8G 上
30 分钟稳态 ≥1000 QPS。若做完仍不达标，再按 §4 走 S4（8C16G）或 S3（第二台）。

### Phase 3 — 验收与扩到 1000+

- 30 分钟混合场景，**1000 QPS 持续**（目标设 1100 留 10% 余量），p95/p99 按 §2、0 个 5xx、0 个非预期 429。
- 压测器独立机器、走 nginx 全链路；同时记录 web / MySQL / Redis 的 CPU、内存与队列。
- 写一份 `docs/reports/1000qps-2026-xx-xx.md`，并更新 [容量与可靠性](../../ops/capacity-and-reliability.md) 的数字总表。
- 若 Phase 2 后仍 <1000：S4（8C16G，若控制台可升）或 S3（第二台 4C8G + nginx upstream，需做双机改造）。

### 5.1 单栈拆分（按 AGENTS.md §二）

- `backend`：Phase 0 的 perf 扩展 + Phase 2 的热路径改动（可拆 2–4 张工单，一次只解决一条）。
- `docs`：报告与容量口径更新（随 Phase 3）。
- `deploy/**` / 服务器升配：**主人操作**，不派 worker（§六）。

## 6. 明确不做（边界）

- 不放宽任何按用户限流去刷 QPS（429 是限额，不进容量口径；压测必须多账号并留足额度）。
- 不做「去鉴权 / 跳过权限类 / 跳过封禁检查」这类语义换数字。
- 不改写路径的强一致语义（滑卡 / 配对 / 拉黑事务）。
- 不做 K8s / 微服务 / 跨云（沿用 2026-11-04 决策）。
- 不靠 nginx / Redis 的对外缓存冒充「业务容量」（公共只读可以另算一份口径）。
- 不把观测栈停掉换数字（2026-11-04 实测只差 3.6%，在噪声内）。

## 7. 风险与假设

- **假设**：升配后生产能拿到 4C8G 的 gunicorn 参数（`-w 8 --threads 4`）；宝塔 supervisor 的配置由主人改。
- **假设**：§2 的流量构成权重（60/30/10）是暂定值，真实权重应取生产指标。
- **风险**：热路径缓存带来一致性风险（封禁 / 会话版本 / 资料更新漏失效 = 安全或产品 bug）→ 每项都要求失效测试。
- **风险**：单机仍是单点（升配不解决 HA）；4C8G 是已用的压测机，转生产后失去压测环境。
- **风险**：§3.1 的核数折算基于已测吞吐，不是 profiler；数字要在 Phase 0 重新测量后再承诺。
- **已知边界**：1000 QPS 的写占 10% 时，写侧 100 rps 仍在 4C8G 的 220 rps 饱和点以内；
  但如果口径把「1000 QPS 里写占 30%」算进去，4C8G 不够（需 S3/S4，且 MySQL 要单独看）。

## 8. 待主人拍板

1. **口径**：
   - A（推荐）：§2 的混合口径（60% 轻读 / 30% 鉴权读 / 10% 写，30 分钟，p99 ≤ 1s）→ 走 S2；
   - B：只算公开极简读（`app/config` 级别）→ 4C8G 上已能到 2627 rps，S1 就够，1 天可交；
   - C：只算鉴权读（`users/me` 等）→ 仍需 S2，但目标可达性更高；
   - D：含写 1000 QPS → 需要 S3/S4 或重新评估。
2. **硬件预算**：升 4C8G（+¥100–200/月，推荐）/ 不花钱只做软件优化（2C2G 大概到 100–200 rps 量级，到不了 1000）/
   允许 8C16G 或第二台 / 用现有 4C8G 压测机转生产。
3. **允许改热路径吗**：允许按 §5 Phase 2 改（推荐）/ 只允许配置调优（大概率到不了 1000）/ 只出压测口径不改代码。
4. **时限**：多久要看到 1000 的数字（决定先做 Phase 0 + S1 快验，还是直接上 S2）。
