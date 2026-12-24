---
状态: 一次性
复核: 无(一次性)
---

# 2026-12-21 4C8G 全接口并发长稳(60 job 同时并发,31.5 小时后护栏终止)

> 目标:把 [4c8g-full-api-2026-12-19.md](4c8g-full-api-2026-12-19.md) 的 60 个接口场景**同时并发**连跑
> (原计划 72 小时),看全接口混合负载下的稳态与资源趋势。
> **实际只跑了 31.54 小时(2026-12-19 20:58:29 → 2026-12-21 04:30:51 +08:00)**,不是 72 小时:04:30:49
> 监控护栏因健康探针连续 3 次 500 写 `STOP` 自动终止(主人 2026-12-24 确认按实际截止时间记录,不补跑)。
> 结论先行:前 31.1 小时 **7,367.7 万次请求里只有 6 个非 2xx**(5×429 + 1×400)、均 ~654 rps、
> 无重启、无 OOM;第 31.1 小时(04:09 起)因 **Redis 达到 `maxmemory 256mb`(noeviction)** 导致 500
> 扩散(22.4 分钟内 6,729/599,645 = 1.12%,峰值 462×500/分钟)、worker 容器 20 分钟重启 26 次。
> 根因是 **4C8G 的 compose 形态 worker 启动命令没带 `-Q`**,`critical`/`notify`/`bulk`/`bot` 四个
> Celery 队列全部积压(停跑后的 Redis 快照:224,023 条、~220MB)把 Redis 写满。

## 0. 结论速览

| 项 | 值 |
|---|---|
| 计划窗口 | 2026-12-19 20:58:06 → 2026-12-22 20:58:06(72h) |
| **实际窗口** | **2026-12-19 20:58:29 → 2026-12-21 04:30:51(31h32m22s,31.54h)**;提前 40h27m 结束 |
| 结束方式 | 护栏 `STOP`:`health probe failed 3 times`(04:30:49);`done.txt` 04:30:51 |
| 场景 | 60 个 job(66 个接口操作 / 55 条路径),3000 个账号令牌轮转 |
| 总请求数 | **74,277,039**(均 ~654 rps;首完整小时 2,633,027 / 末完整小时 2,185,902) |
| 状态码 | 200×72,874,644 · 204×1,347,305 · 201×48,348 · 202×7 · 400×104 · 429×5 · 500×6,608 · 503×18 |
| 非 2xx/3xx | 6,735(0.0091%):**事故前 31.1h 仅 6 个(5×429 + 1×400)**,其余 6,729 全在 04:09–04:30 事故窗 |
| 事故窗 | 04:09:28–04:30:51(22.4 分钟),599,645 请求,1.12% 非 2xx,41/60 个 job 出现 500 |
| 资源 | load1 均 29.4;MemAvailable 均 4,147MB;mem_web 786.7→818.7MB(峰值 893);mem_mysql 1162→1247MB;mem_redis 18→274.8MB(used_memory 7.6→256.1MB 打满);磁盘 54.0%→56.2% |
| 重启 / OOM | worker 容器 26 次重启(04:10:15 起);其余容器 0;**内核无 OOM**(12-21 dmesg 无 OOM 记录) |
| 根因 | compose worker 命令缺 `-Q` → 4 个队列积压 → Redis 256mb 打满 → 写失败 500 |

## 1. 环境与方法

### 1.1 机器与部署

| 项 | 值 |
|---|---|
| 机器 | 4C8G 压测机 47.120.53.113:4 vCPU / 7462MB / 无 swap / 40GB 盘(不承载生产流量) |
| 代码 | `02d473a4`(main,2026-12-19 19:21;与 12-19 全接口基线同一套) |
| 画像 | `CHATAPP_MEM_PROFILE=4c8g`:web `MEM_WEB=1024m` / `GUNICORN_WORKERS=8` / `GUNICORN_THREADS=4` / `MEM_MYSQL=1600m` / `MEM_REDIS=512m` / `MEM_WORKER=768m` / `MEM_IMSERVER=768m` / `MEM_NGINX=128m` |
| Redis | `redis:7.4.12-alpine`,`maxmemory 256mb` / `maxmemory-policy noeviction`(oneclick 渲染的 `/opt/chatapp/redis/redis.conf`) |
| 压测器 | `soak-bench` 容器(python:3.11-slim)与服务器**同机**共享 4 核,直连 `web:8000`(绕 nginx) |
| worker 命令 | `celery -A config worker -l info --concurrency=1` —— **没有 `-Q`**(见 §3.1) |

### 1.2 场景(60 个 job)

- `jobs.json` 共 60 个 job,对应 66 个唯一 `(method, path)`、55 条路径:GET 36 / POST 20 / DELETE 7 / PATCH 3。
  不是 94 个 `/api/v1` 操作全量(全量单接口基线见 [4c8g-full-api-2026-12-19.md](4c8g-full-api-2026-12-19.md))。
- 并发配置:50 个 job 各 1 个 asyncio worker、8 个 job 2 个、`app_config` 6 个、`users_me` 3 个(合计约 70 条循环);
  每条循环发一次请求后按 `interval` 睡眠(0 = 背靠背,最大 300s;写接口按配额/低速率)。
- 令牌:`tokens.jsonl` 3000 个账号(offset 12000–14999 的切片),各 job 按 `accounts: [offset, n]` 轮转;
  `refresh_tokens.sh` 每 ~18 分钟用 `manage.py perf_tokens --allow-production` 现签一轮(日志 04:16 最后一次成功)。
- 与 12-19 全接口基线的区别:那次逐条顺序打、每接口一档并发;本轮是 60 个接口**同时**并发。

### 1.3 起停与采样

- 起:`2026-12-19 20:58:29 +08:00`(`start_soak.sh` 写 `stop_at = now + 72h` = 1797944286 = 2026-12-22 20:58:06)。
- `fullapi_soak.py` 每 60s flush 一行 `metrics.jsonl`(1891 条 `minute` + 1 条 `final`,共 1892 行)。
- `monitor.py` 每 30s 采一行 `monitor.jsonl`(3782 行,20:58:28 → 04:30:16),每 300s 附 `db` 子对象。
- 护栏:健康探针连续 3 次非 200 或磁盘 ≥85% → 写 `STOP`。**本次 04:30:49 触发**。
- 结束:`events.log` 记 `2026-12-21T04:30:49+0800 GUARD health probe failed 3 times`;runner 04:30:51 写 `done.txt`
  (最后 flush n=9,258,cum=74,277,039);`refresh_tokens.sh` / `monitor.py` 均因 `STOP` 退出。

## 2. 结果

### 2.1 60 个 job 全程汇总

`n` = 累计请求数;`p50 / p95 / p99` = 各分钟分位的中位数(ms);`codes` = 全程状态码(含事故窗)。

| job | n | p50 | p95 | p99 | 状态码 |
|---|---:|---:|---:|---:|---|
| `app_config` | 57507795 | 7.4 | 35.1 | 71.0 | 200×57507795 |
| `users_tags` | 2820567 | 74.4 | 147.8 | 193.0 | 200×2820567 |
| `users_me_preference_get` | 2716614 | 78.1 | 149.1 | 193.6 | 200×2716614 |
| `posts_mine` | 2427122 | 86.5 | 174.9 | 226.4 | 200×2427122 |
| `users_me` | 2251353 | 143.4 | 255.9 | 334.8 | 200×2251353 |
| `post_detail` | 1217239 | 182.0 | 296.7 | 374.3 | 200×1217239 |
| `posts_list` | 894287 | 241.5 | 426.9 | 551.8 | 200×894287 |
| `im_images_auth` | 721339 | 30.1 | 179.8 | 293.9 | 204×721339 |
| `post_comments` | 596896 | 372.6 | 572.7 | 688.5 | 200×596896 |
| `users_nickname_available` | 313899 | 153.1 | 234.6 | 291.4 | 200×312835, 500×1064 |
| `push_preferences_get` | 180076 | 114.4 | 241.7 | 354.4 | 200×180076 |
| `discovery_likes_count` | 176255 | 128.6 | 256.4 | 375.6 | 200×176255 |
| `users_photo_avatar` | 171117 | 151.8 | 254.0 | 329.2 | 204×171117 |
| `bots_recommended` | 162844 | 186.8 | 303.2 | 388.4 | 200×162844 |
| `push_devices_create_delete` | 160308 | 195.7 | 342.1 | 459.8 | 200×80154, 204×80154 |
| `discovery_likes` | 147480 | 254.1 | 433.1 | 551.0 | 200×147480 |
| `health` | 106776 | 55.1 | 109.2 | 139.1 | 200×106378, 500×398 |
| `notifications_read` | 101917 | 103.5 | 193.5 | 242.1 | 204×101917 |
| `client_errors` | 101149 | 107.1 | 230.6 | 306.8 | 204×100815, 500×334 |
| `push_preferences_patch` | 97548 | 152.7 | 250.7 | 303.1 | 200×97548 |
| `post_favorite_unfavorite` | 97162 | 162.1 | 255.9 | 304.8 | 204×96789, 500×373 |
| `notifications_unread` | 95745 | 164.0 | 349.1 | 456.0 | 200×95398, 500×347 |
| `comment_replies` | 93186 | 201.9 | 361.4 | 438.4 | 200×92865, 500×321 |
| `discovery_swipe_undo` | 69912 | 237.3 | 384.9 | 435.9 | 200×69459, 500×350, 400×103 |
| `presence` | 53634 | 106.5 | 188.9 | 218.0 | 200×53435, 500×199 |
| `users_me_preference_patch` | 53187 | 122.8 | 211.5 | 243.1 | 200×52991, 500×196 |
| `post_likes_list` | 53106 | 124.4 | 229.6 | 265.5 | 200×52904, 500×202 |
| `discovery_quota` | 53058 | 121.9 | 244.2 | 295.2 | 200×52868, 500×190 |
| `matches_list` | 52595 | 145.1 | 249.7 | 287.8 | 200×52595 |
| `discovery_visits_count` | 52494 | 144.6 | 271.5 | 324.1 | 200×52309, 500×185 |
| `devices_get` | 52288 | 146.4 | 326.1 | 392.1 | 200×52100, 500×188 |
| `blocks_list` | 52164 | 151.1 | 330.9 | 402.9 | 200×52164 |
| `stats_me` | 52059 | 163.5 | 297.9 | 353.2 | 200×51871, 500×188 |
| `readyz` | 52025 | 157.6 | 339.3 | 406.3 | 200×51824, 500×183, 503×18 |
| `discovery_visits` | 51976 | 167.9 | 302.0 | 351.4 | 200×51804, 500×172 |
| `users_me_voice_get` | 51780 | 168.2 | 350.1 | 422.2 | 200×51591, 500×189 |
| `notifications_list` | 51462 | 182.9 | 363.4 | 437.0 | 200×51284, 500×178 |
| `friends_requests_list` | 51408 | 185.1 | 367.1 | 441.5 | 200×51214, 500×194 |
| `users_public_profile` | 50460 | 238.8 | 357.6 | 402.2 | 200×50288, 500×172 |
| `users_user_posts` | 50363 | 242.0 | 359.4 | 404.9 | 200×50209, 500×154 |
| `users_me_patch` | 48632 | 317.3 | 506.2 | 582.3 | 200×48437, 500×195 |
| `follow_unfollow` | 42474 | 168.2 | 248.8 | 279.6 | 204×42295, 500×179 |
| `post_like_unlike` | 40310 | 306.1 | 433.9 | 472.6 | 204×20077, 201×20064, 500×140, 200×29 |
| `blocks_create_delete` | 21948 | 159.7 | 254.4 | 254.4 | 201×10924, 204×10924, 500×84, 200×16 |
| `users_me_following` | 21739 | 195.5 | 392.5 | 392.5 | 200×21660, 500×79 |
| `comment_create` | 7446 | 445.6 | 615.6 | 615.6 | 201×7416, 500×30 |
| `feedback_create` | 5610 | 217.1 | 294.8 | 294.8 | 201×5579, 500×26, 429×5 |
| `discovery_candidates` | 5387 | 1066.8 | 1190.8 | 1190.8 | 200×5368, 500×19 |
| `discovery_daily` | 5385 | 1075.0 | 1189.7 | 1189.7 | 200×5363, 500×22 |
| `users_me_qr` | 3771 | 126.8 | 126.8 | 126.8 | 200×3756, 500×15 |
| `reports_create` | 1888 | 125.9 | 125.9 | 125.9 | 200×1757, 201×123, 500×8 |
| `im_user_sig` | 1886 | 169.4 | 169.4 | 169.4 | 200×1884, 500×2 |
| `post_report` | 1885 | 201.2 | 201.2 | 201.2 | 200×1758, 201×123, 500×4 |
| `posts_create` | 1883 | 267.6 | 267.6 | 267.6 | 201×1881, 500×2 |
| `users_me_voice_delete` | 946 | 109.0 | 109.0 | 109.0 | 204×943, 500×3 |
| `devices_delete` | 945 | 206.3 | 206.3 | 206.3 | 204×935, 500×10 |
| `users_me_voice_post` | 937 | 1233.1 | 1233.1 | 1233.1 | 201×928, 500×8, 202×1 |
| `users_me_photos_upload` | 566 | 765.2 | 765.2 | 765.2 | 201×564, 400×1, 500×1 |
| `im_images_upload` | 378 | 748.0 | 748.0 | 748.0 | 201×376, 500×2 |
| `im_voices_upload` | 378 | 960.8 | 960.8 | 960.8 | 201×370, 202×6, 500×2 |

### 2.2 首小时 vs 末小时(31 小时内有轻度漂移)

| 指标 | 首完整小时(21:00–21:59) | 末完整小时(03:00–03:59) | 变化 |
|---|---:|---:|---:|
| 总请求 / 小时 | 2,633,027 | 2,185,902 | **−17%** |
| `app_config` p99 中位 | 59.8ms | 78.2ms | +31% |
| `users_tags` p99 | 168.4ms | 213.1ms | +27% |
| `users_me` p99 | 295.6ms | 367.1ms | +24% |
| `post_detail` p99 | 310.6ms | 432.8ms | +39% |
| `posts_list` p99 | 487.1ms | 590.1ms | +21% |
| `users_me_preference_get` p99 | 171.9ms | 210.0ms | +22% |
| `posts_mine` p99 | 203.1ms | 247.6ms | +22% |
| `users_nickname_available` p99 | 247.3ms | 331.1ms | +34% |

- 请求量逐小时缓慢下降(2.63M → 2.19M),p99 同步抬升 20–40%;与 Redis `used_memory` 单调上涨
  (7.6MB → 238MB @01:52)同步,但与「队列积压 / 活动集合变大」的相关性只是推断。
- 到 04:09 事故前**没有突变的拐点**;不主张「31 小时零漂移」。

### 2.3 资源(全程 3782 个 30s 采样)

| 指标 | 首 | 末 / 极值 | 判读 |
|---|---|---|---|
| load1 | 13.1(起步) | 均 29.4,min 12.1,max 35.9 | 4 核长期排队(web + 同机压测器) |
| `cpu_web` | 267.5% | 均 263.3%,max 312.1% | 约 2.6 / 4 核 |
| `cpu_mysql` | 108.6% | 均 94.3%,max 226.9% | 事故窗升到 ~2.3 核 |
| MemAvailable | 4503MB | 4072MB(均 4147,min 3832) | 一直 ≥3.8GB 空闲 |
| `mem_web` | 786.7MB | 818.7MB(峰值 893.0,limit 1024m) | 31h +32MB,事故窗内冲到 893 后回落 |
| `mem_mysql` | 1162.2MB | 1247.2MB(峰值 1271.8,limit 1600m) | 缓冲池到顶后走平 |
| `mem_redis` | 18.1MB | 274.8MB(峰值 277.5) | **单调上涨**:7.6→256.1MB used_memory(打满 256mb) |
| `mem_worker` | 105.8MB | 109.0MB(limit 768m) | 04:10 起重启期间 docker stats 采不到(`null`) |
| `disk_used_pct` | 54.0% | 56.2%(free 17.9→17.1GB) | +2.2 个百分点 |
| 健康探针 `probe_ms` | 33.2 | 均 53.0,max 833.8 | `probe_code`:200×3767,500×15 |

### 2.4 数据体量(`db` 子对象,每 5 分钟)

| 项 | 首(20:58) | 末(04:26) | 变化 |
|---|---:|---:|---:|
| MySQL 数据目录 | 7,675MB | 8,202MB | +527MB |
| `chatapp_im.im_message` 行数 | 5,004,268 | 5,004,268 | 0(本轮不打 IM) |
| `discovery_swipe` 行数 | 2,267,090 | 2,267,130 | +40 |
| Redis `used_memory` | 7.6MB | 256.1MB | **+248.5MB(打满)** |

### 2.5 稳定性事件

- **前 31.1 小时**:除 5×429(`feedback_create`,按人限流)与 1×400(`users_me_photos_upload` 单次)外
  全部 2xx/3xx;所有容器 `restarts_*` 为 0;`dmesg` 12-21 无 OOM。
- **事故窗 04:09–04:30**:

| 时间(+08) | 事件 |
|---|---|
| 04:04:44 | `db` 采样 `redis used_memory` 255.4MB(距 `maxmemory 256mb` 只差 0.6MB) |
| 04:09:28 桶 | 首次出现 500:17×500 + 1×503;分钟总量 36,530 → 下分钟 31,731 |
| 04:10:15 | monitor 首次看到 `restarts_worker=1`;journal 04:10:16 起 `chatapp-worker-1` 反复 `shim disconnected` |
| 04:14:45 | 健康探针首次 500(`probe_code=500`) |
| 04:19:28 桶 | 500 峰值 462 次/分钟 |
| 04:30:16 | 最后一次探针 500;`restarts_worker=26` |
| 04:30:49 | monitor 写 `STOP`「health probe failed 3 times」,`events.log` 记 GUARD |
| 04:30:51 | runner 写 `done.txt`;最后 flush n=9,258,cum=74,277,039 |

- 事故窗状态码:500×6,608 · 503×18 · 400×103(`discovery_swipe_undo`,swipe 失败后的 undo 级联)· 其余 2xx/3xx。
- **41/60 个 job 出现 500**;未出现 500 的 19 个:`app_config`、`blocks_list`、`bots_recommended`、
  `discovery_likes`、`discovery_likes_count`、`im_images_auth`、`matches_list`、`notifications_read`、
  `post_comments`、`post_detail`、`posts_list`、`posts_mine`、`push_devices_create_delete`、
  `push_preferences_get`、`push_preferences_patch`、`users_me`、`users_me_preference_get`、
  `users_photo_avatar`、`users_tags`。
- **无内核 OOM**:`dmesg` 12-21 没有任何 OOM kill(仅有 12-14 演练留下的旧记录)。

## 3. 根因

### 3.1 compose 形态的 worker 缺 `-Q`(直接根因)

- 4C8G 的 `/opt/chatapp/docker-compose.yml` 里 worker 命令是
  `["celery", "-A", "config", "worker", "-l", "info", "--concurrency=1"]` —— **没有 `-Q`**。
- `config/settings.py::CELERY_TASK_ROUTES` 把任务分到五个队列:`im.tasks.sync_profile`→`bulk`、
  `im.tasks.im_sync_pair`→`critical`、`im.tasks.post_commented`→`notify`、`bot.tasks.*`→`bot`,
  其余→`default`。**不带 `-Q` 的 worker 只消费 `default`**,于是本轮写接口产生的 4 类任务一条都没消费,
  全部积压在 Redis DB1。
- 停跑后(2026-12-22 14:14 的 `dump.rdb`)快照:DB1 共 11 个 key,队列积压 **bulk 172,410 条(168.7MB)、
  critical 44,005 条(44.7MB)、notify 7,566 条(7.0MB)、bot 42 条、default 0**;合计 224,023 条、约 220MB。
  样本任务:bulk=`im.tasks.sync_profile(23022,'avatar')`、critical=`im.tasks.im_sync_pair(24623,26002)`、
  notify=`im.tasks.post_commented(8176,)`、bot=`bot.tasks.close_binding(12,)`。把该 RDB 只读装载到
  一个临时 redis 后 `used_memory` = 253.33MB。
- 生产宝塔 supervisor 的 worker 已带 `-Q critical,default,notify,bulk,bot`(runbook §10.1,2026-11-21 踩过),
  但 `deploy/docker-compose.yml.tmpl:220` 的 worker 命令**没带** —— 4C8G / oneclick 形态会重现同一个坑。
- 这也解释了 12-19 逐条顺序的全接口基线为什么没暴露:那次只跑 20 分钟、写操作样本小(如
  `users_photo_avatar` 1,780 次、`users_me_patch` 1,457 次),没有把 Redis 打满;本轮把同一批写接口
  放大到 17 万次以上,积压才把 256MB 填满。

### 3.2 Redis `maxmemory 256mb` + `noeviction`(放大器)

- `/opt/chatapp/redis/redis.conf`:`maxmemory 256mb`、`maxmemory-policy noeviction`(oneclick 渲染,
  **不随机器画像变化**,4C8G 也是 256mb)。
- `db` 采样 `redis used_memory`:7.6MB(20:58)→ 238MB(01:52)→ 255.4MB(04:04)→ 256.1MB(04:15);
  **约 04:09–04:10 打满 256mb**。
- 达到 `maxmemory` 且 `noeviction` 后 Redis 拒绝写命令(OOM command not allowed):请求路径上的
  限流计数 / 缓存写入 / 活动统计写失败 → 500;健康探针(挂了 `ProbeThrottle`,计数也写 Redis)同样 500
  → 连续 3 次后护栏写 `STOP`。这能解释为什么 19 个以读缓存命中为主的接口(`app_config`、`posts_list`、
  `users_me` 等)零 500,而写接口/带限流桶的接口成片 500(读仍可用,只有写被拒)。
- worker 在 04:10:15 起 20 分钟内重启 26 次:时间与 Redis 打满、500 开始重合;worker 容器日志随 12-22
  的清理已丢失,无法直接取证,「worker 因 Redis 写失败崩溃重启」是时间吻合的推断。
- 旁证:04:05:45 systemd `chatapp-maintenance` 因 `Address already in use` 失败(已知 compose run
  固定 IP 冲突,另有一条便签),与本事故无关。

### 3.3 不是 OOM、不是 2C2G

- `dmesg` 12-21 无 OOM kill;`MemAvailable` 全程 ≥3.8GB;所以不是机器内存不足,而是 Redis 自身
  `maxmemory` 的写拒绝。

## 4. 没测到 / 不能当结论的

- **不是 72h**:实际 31.54h;事故窗 22.4 分钟的数据不代表稳态。不能拿 6,735/74,277,039 = 0.0091%
  当「全接口长稳错误率」。
- **不是饱和点/容量**:并发是 `jobs.json` 的固定档(多数 1 worker + 间隔),不是逐档加压;
  请求量受 3000 账号配额与各 job `interval` 约束。
- 未测 WS、imserver `/im/api/*`、`/ops/**`、`/metrics`、`/admin`。
- 4C8G 是压测机,2C2G 生产未参与;31h 内代码 commit 未变(`02d473a4`)。
- 根因链里 worker 崩溃的直接日志缺失(容器 12-22 已清理),只按重启计数与时间线推断。

## 5. 复现与数据

- 机器 `/opt/chatapp/soak/fullapi_soak/`:`metrics.jsonl`(1892 行)、`monitor.jsonl`(3782 行)、
  `runner.out`、`jobs.json`、`run_meta.json`、`done.txt`、`STOP`、`events.log`、`token_refresh.log`;
  `tokens.jsonl` 已于 2026-12-24 删除(活令牌不留)。
- 汇总:`python3 /opt/chatapp/soak/fullapi_soak/summ.py [行号]`、`python3 /opt/chatapp/soak/fullapi_soak/scan_bad.py`;
  查 Redis 积压:把 `chatapp_redis` 卷只读挂给 `redis:7.4.12-alpine`,看 `INFO memory` / `-n 1 LLEN <queue>`。
- 起停:`bash /opt/chatapp/soak/fullapi_soak/start_soak.sh`(写 `stop_at = now + 72h`,起 `refresh_tokens.sh`、
  `docker exec soak-bench python3 /soak/fullapi_soak/fullapi_soak.py`、`monitor.py`)。
- 复跑前置:① 修 worker `-Q`(§3.1);② 评估 Redis `maxmemory` 与队列容量(§3.2);③ 清 4C8G 残留队列与测试数据(§6)。

## 6. 遗留

1. **`deploy/docker-compose.yml.tmpl` 的 worker 缺 `-Q`**(§3.1):4C8G / oneclick 形态下 `critical`/`notify`/
   `bulk`/`bot` 四队列零消费,已实测把 Redis 打满。需主人改 `deploy/**`(补 `-Q critical,default,notify,bulk,bot`)。
2. **Redis `maxmemory 256mb` 不随机器画像变**(§3.2):4C8G 全接口并发下 7 小时即被队列填满 → `noeviction`
   写拒绝;评估按 `CHATAPP_MEM_PROFILE` 放大或改策略(需主人改 `deploy/oneclick.sh`)。
3. **4C8G 残留**:Redis 卷里仍留着 224,023 条队列积压(约 220MB)+ 全接口压测种子数据 —— 沿用便签
   「清 4C8G 全接口压测种子数据」一起清(清队列前确认 worker 停着)。
4. **压测脚本仍未入库**(`/opt/chatapp/soak/fullapi_soak/` 与 `/opt/chatapp/soak/fullapi/`):沿用便签
   「把全接口压测脚本收进仓库 perf/」。
