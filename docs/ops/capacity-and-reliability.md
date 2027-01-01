---
状态: 生效中
复核: 每轮压测后
---

# 容量与可靠性:一页讲清楚(2026-11-04)

> 用途:面试/简历/对外介绍时的**唯一数字来源**。每个数字都能点到证据文档,
> 标注了测量环境;不是「我做过压测」,是「我知道它在什么条件下是什么表现」。

## 1. 30 秒版本

> 一个 Flutter + Django + C++ 自建 IM 的交友应用,跑在 **2C2G 单机**上。
> 我把它压到过崩:极简读接口 **476 rps**(100 并发)、WebSocket **1000 连接 / 2000 条消息 0 失败**,
> 并逐个打崩组件测恢复:gunicorn <1s、imserver 3.2s、MySQL 2.6s。
> 压测里发现的真问题都修了:冷启动建会话死锁(819/1000 失败 → 0)、
> 广场列表 10 万条时 3.3 秒(→77ms)、配对通知突发把 imserver 延迟拖到 228ms(→24ms)。
> 还做了一次**归因式容量实验**:同机裸 WSGI 能跑 2626 rps、Django 只有 478 ——
> 读天花板是「Django 每请求 2.7ms + 2 核 GIL」,不是内存/容器(停掉观测栈只 +3.6%)。
> 另外补了 Prometheus + Grafana 观测和 **<!-- num:alert_rules -->17<!-- /num --> 条告警**(已上线,走邮件),
> 把故障发现从「人肉 curl」压到 **60 秒内**;MySQL 双杀演练实测看门狗 **24.2s** 自动拉起、
> 告警 **25.4s** 到达。

## 2. 数字总表

| 维度 | 指标 | 结果 | 环境 | 证据 |
|---|---|---|---|---|
| HTTP 容量 | 稳定吞吐(极简读接口) | **476 rps @100 并发**(三次 446–496),0 个 5xx | 2C2G | [read-baseline-2026-11-04](../reports/read-baseline-2026-11-04.md) §2 |
| HTTP 天花板归因 | 同机裸 WSGI vs Django | **2626 → 478 rps(5.5×)**;每请求 Django 2.7ms(裸 0.9ms) | 2C2G | 同上 §3.3 |
| HTTP 延迟 | 20 并发 → 400 并发 | p99 **152ms → 5.5s**(线性排队,不崩) | 2C2G | 同上 §2 |
| **写容量** | `POST /discovery/swipe` 20→200 并发 | 饱和 **~40 rps**(33.4→39.2),p50 552ms→4922ms,**0 个 5xx/429** | 2C2G | [write-baseline](../reports/write-baseline-2026-11-03.md) §2 |
| **上传容量** | `POST /im/images`(multipart,400×400) | **26 rps**(成功 523/20s),p50 522ms;p99 4.1s 是整机抖动 | 2C2G | read-baseline §5.1 |
| **鉴权读** | `GET /users/me` / `GET /discovery/candidates` @20 并发 | **52** / **28.5 rps**(后者 p50 624ms、p99 2.35s) | 2C2G | read-baseline §4 |
| **读基线漂移** | `GET /app/config` @100 并发,11-01 vs 11-04 | **608 → 476 rps(−22%)**;停观测栈只 +3.6%(不是容器) | 2C2G | read-baseline §3 |
| **候选池冷/热** | 2 万资料完善账号 | 冷 **115ms**(全表扫+4 反连接+排序)/ 热 0.95ms;热视图仍 20.5ms/4 查询 | 2C2G | read-baseline §4 |
| **候选池缓存收益** | `GET /discovery/candidates`,开/关缓存同负载对比(2 万资料) | 命中率 **97.8%**;吞吐 **14.6 → 5.4 rps(−63%)**、p50 **41.6ms → 1199ms(×29)**;池查询 **171ms** 整段省掉,但**语句数只省 12%** | 2C2G | §3.4 + [cache-win](../reports/cache-win-2026-11-05.md) |
| **0→1000 突发** | 瞬间 1000 并发 vs 30s 爬坡 | 366 / 377 rps,p99 **6.4s / 4.5s**,丢连接 0.16% / 0.10%,**0 个 5xx** | 2C2G | read-baseline §5.4 |
| WS 容量 | 1000 连接 / 2000 条消息 | **0 失败**,RSS ~50MB | 2C2G | stress-test §2.2 |
| **WS 重连风暴** | 重启 imserver,1000 客户端无退避重连 | **1000/1000 恢复**,p50 **1.67s**、max 1.88s | 2C2G | read-baseline §5.3 |
| IM 吞吐 | 热会话 | **215 msg/s**;单机天花板 200–250 | 2C2G | [imserver-throughput](../reports/imserver-throughput.md) |
| IM 延迟 | 稳态 50 msg/s | ack **p99 93ms** | 2C2G | 同上 |
| 故障恢复 | gunicorn / imserver / MySQL | **<1s / 3.2s / 2.6s** | 2C2G | stress §3 |
| 全栈崩溃 | 三个一起 `kill -9` | **111s**(其中 MySQL 靠人工) | 2C2G | stress §3.5 |
| 冷启动死锁 | 500 对全新配对并发首发 | **819/1000 失败 → 0 失败** | 容器 | [bench_cold_start](../../imserver/scripts/bench_cold_start.py) |
| 广场列表 | 10.5 万条动态,offset 0 | **3354ms → 77ms(43×)** | 开发机 | [scale-report](../reports/scale-report.md) §3 |
| 广场列表 | offset 50000 | 3521ms → **163ms** | 开发机 | 同上 |
| 候选池 | 2 万资料完善账号 | **12–22ms**(走 shuffle_key 索引) | 开发机 | 同上 §5 |
| 削峰 | 500 条通知突发 | p50 **227.9ms → 24.1ms**,p99 271→178.6 | 容器 | [peak-shaving](../reports/peak-shaving.md) §2 |
| 可观测 | 告警规则 / 看板 | **<!-- num:alert_rules -->17<!-- /num --> 条规则**(E-4 后),<!-- num:dashboard_panels -->25<!-- /num --> 面板,抓取 15s(api 20s) | — | [observability](observability.md) |
| 查询质量 | 候选池冷/热请求 SQL 条数 | 16 / 7(有门禁,涨了就红) | 测试 | `config/test_query_budget.py` |
| 测试规模 | 后端 / imserver | **679** / **61**(42 unit + 19 db) | — | — |

> 口径提醒:2C2G 的数字来自生产同规格机器;标「开发机/容器」的是笔记本 Docker,
> **绝对值不可搬到线上**,可迁移的是「查询形态 + 相对倍数」。
> 读容量判回归**只认 100 并发档**(重复性 ±5%),20 并发档单次噪声 ±15–30%。
> 「476 rps」**只对不碰 DB 的极简接口成立**(`/app/config`);要鉴权、要打库的业务接口
> 在 2C2G 上是 **28–52 rps**,写路径 ~40 rps,上传 ~26 rps —— 别拿极简接口的数字去推业务接口容量。

## 3. 三个能讲的故事

### 3.1 冷启动并发建会话死锁:819/1000 失败

**现象**:500 对全新配对同时发第一条消息,819 条失败,错误码 50001,日志刷 `deadlock retry exhausted`。

**根因**:`lock_pair` 先对「不存在的行」做 `SELECT ... FOR UPDATE`,RR 隔离级别下加的是**间隙锁**;
几百个事务抢同一段唯一键间隙,再各自 INSERT,互相死锁(1213)。重试 3 次、退避 2/4/6ms 扛不住。

**修复**:把 `INSERT ... ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)` 提到事务最前面(此时还没持任何间隙锁),
拿到 id 后按主键 `FOR UPDATE` 读 `last_seq`;重试提到 8 次并加线程本地抖动。

**验证**:先写回归用例,旧实现跑出 24–29/320 失败,新实现 0;再跑 500 冷会话端到端 500/500 ack。

### 3.2 广场列表 3.3 秒:聚合跑在 LIMIT 之前

**现象**:造 10 万条动态后,广场首屏 3354ms,而且 offset 0 和 50000 一样慢。

**根因**:注解里有 `COUNT(DISTINCT)`,MySQL 必须先把**全表**分组完才能 LIMIT。加了 `(created_at,id)` 索引也没用——
`exclude(author__profile__status=...)` 生成的 LEFT JOIN 让优化器放弃了索引,EXPLAIN 仍是 `Table scan + filesort`。

**修复**:两段式分页(先取当页 10 个 id,再只对它们聚合)+ 复合索引 + 把 LEFT JOIN 换成 `NOT IN` 子查询。

**结果**:3354ms → 77ms。剩余 77ms 里 `COUNT(*)` 占 45ms、深翻页 OFFSET 跳读占 106ms,
下一步是 count 缓存或 keyset 分页(要改三端契约,单独立项)。

### 3.3 配对通知突发:不是稳定性问题,是延迟问题

**现象**:500 对同时匹配 → 1000 条灰条瞬间入队。实测 500 条不限速:p50 **227.9ms**、p99 271ms、**0 失败**。

**根因**:20 个并发把 imserver 的 8 条 DB 连接池占满,请求在池上排队;所有人(包括正在聊天的用户)一起变慢。

**修复**:Celery 队列分级(`critical`/`default`/`notify`/`bulk`,**critical 不限速**——封禁不能被通知堵住);
`notify` 任务限速 50/s;队列深度进 `/metrics` 并配积压告警。

**结果**:p50 24.1ms(9 倍),p99 178.6ms;代价是总耗时 5.8s→11s。通知晚 5 秒无所谓,聊天 ack 被拖慢不行。

### 3.4 候选池缓存值多少:把「DB QPS −60%」换成一个站得住的数字

**背景**:缓存上线时写的验收是「命中率 ≥90%、DB QPS −60%」,但**这两个数字一直只是断言,没有实测**
(backlog E-7)。2026-11-05 补做了对比实验:同一台 2C2G、2 万个资料完善账号、10 个连接、
每连接每请求后等 0.6 秒(`--read-interval`,把每账号请求数压在 60/h 配额内),跑 30 秒;
然后把 `CANDIDATE_CACHE_TTL` 设 **0**(新加的显式关缓存开关)重启,同参数再跑一遍。

| 指标 | 缓存开 | 缓存关(TTL=0) |
|---|---|---|
| 命中率 | **97.8%**(437 命中 / 10 未命中) | — |
| 吞吐 | **14.6 rps** | **5.4–5.5 rps**(−63%) |
| p50 | **41.6ms** | **1164–1199ms**(×28) |
| p99 | 1304ms | 1870–2158ms |
| 每请求 DB 语句(接口内) | **4** | **5** |
| 每请求 DB 语句(整机 `Questions` 口径) | 7.1 | 8.0 |
| 候选池那条查询 | 命中 ≈0ms | **171ms**(中位,2 万资料) |

**结论(三个都能拿去讲)**:

1. **命中率 ≥90% 成立**:97.8%(10 个账号各 1 次冷启动未命中,其余全命中)。
2. **「DB QPS −60%」不成立**:语句数只省 **12%**(接口内 5→4 是 −20%,整机口径 8.0→7.1)。
   缓存省掉的是一条语句,不是六成语句 —— 原来那个数是拍的。
3. **真正的收益在「那条语句有多贵」**:池查询 **171ms**,占整条请求 DB 时间的绝大部分。
   所以关掉缓存后,同样 10 个连接、同样 0.6 秒间隔,服务端只能做到 **5.4 rps**,请求在队列里排队
   (p50 从 42ms 涨到 1.2s,**×28**);DB 语句 QPS 反而**更低**(46.9 vs 105.8)——
   因为吞吐崩了。这正是「瓶颈是 DB 时间,不是语句条数」的直接证据。
   同一吞吐下换算:14.6 rps 时缓存开是 105.8 qps,关掉约 120 qps(**+13%**),
   但那 120 qps 里有 14.6×171ms ≈ **2.5 秒/秒** 的 DB 忙等,2 核根本撑不住。

> 细节与环境见 [cache-win-2026-11-05.md](../reports/cache-win-2026-11-05.md)(含复现命令、关缓存的开关、
> 以及「同机压测器也要吃 CPU」这条口径提醒)。

## 4. 简历口径(可直接用)

- 2C2G 单机支撑 **600 rps / 1000 条 WS 长连接**,定位并修复冷启动建会话死锁(失败率 82% → 0)。
- 主导可观测性建设(Prometheus + Grafana + <!-- num:alert_rules -->17<!-- /num --> 条告警),设计目标把故障发现压到 **60 秒内**;
  全栈崩溃恢复从 111s 收敛到 30s 的路径是「MySQL 看门狗 + 启动重试」,脚本已就绪待上线。
- 广场列表在 10 万条数据下 **3354ms → 77ms**:两段式分页 + 复合索引 + 消除 LEFT JOIN 对索引的抑制。
- 配对通知突发 p50 **228ms → 24ms**:Celery 队列分级 + 消费限速,保护 IM 写路径。
- 候选池缓存**实测**命中率 **97.8%**;关掉缓存后同负载吞吐 −**63%**、p50 **×28**。
  没有停在「加了缓存所以快了」:顺手把上线时那条没实测的「DB QPS −60%」证伪(语句数只省 **12%**),
  真正的收益是省掉那条 **171ms** 的池查询。

> 写简历时**不要**写「日活 X 万」——目前是封闭测试,真实用户个位数。
> 写「合成数据 10 万量级下 p99」比编 DAU 可信,而且经得起追问。

## 5. 追问预案

**Q:为什么不上 K8s / 微服务?**
A:2C2G 单机,拆开只会增加网络跳数和运维面;当前瓶颈是 MySQL 写与慢查询,不是部署形态。
K8s 解决的是「多机器编排」,这里连第二台机器都没有。

**Q:为什么不做分库分表?**
A:10 万用户量级,单表 10 万行。先把索引、分页、聚合形态修对(已经做了 43 倍提升),
比提前分片收益大得多;分片会让事务、唯一约束、跨表查询全部复杂化。

**Q:缓存一致性怎么保证?**
A:不用延迟双删,用**版本号**:键里带用户版本 + 全局版本,写路径只 `INCR`,旧键立即不可达。
避免了「删了又被并发读回填脏数据」的窗口。三防(空值哨兵/单飞锁/TTL 抖动)和 fail-open 都有测试。

**Q:缓存到底带来了多少收益?(2026-11-05 实测,E-7)**
A:命中率 **97.8%**;把 `CANDIDATE_CACHE_TTL` 设 0(显式关缓存)重启后,同样 10 个连接、
同样间隔,吞吐从 **14.6 rps 掉到 5.4 rps**、p50 从 **42ms 涨到 1.2 秒**。
但要讲清楚:DB **语句数只省 12%**,省的是那条 **171ms** 的池查询 —— 原来上线时写的
「DB QPS −60%」是没实测的口径,已经证伪并改成上面这组数字。

**Q:限速是全局的吗?**
A:不是,Celery `rate_limit` 是每 worker 进程一份令牌桶,两个 notify worker 就是 2× 配置值。
要全局精确限速得把令牌桶放 Redis——当前规模不值得,这个取舍写在文档里。

**Q:这些数字能复现吗?**
A:能。`perf/run.py` 一条命令跑场景,输出带机器规格的 JSON;`perf/report.py` 对基线,
RPS −20% / p99 +20% 直接判回归。造数用 `seed_scale_users`,清理用 `--clean`。

**Q:怎么知道线上现在没坏?**
A:设计上 `/metrics` 暴露 RED + IM 连接/发送/死锁重试/池等待 + 队列积压 + 业务漏斗(登录/滑卡/配对)
+ 依赖读数(MySQL 连接、Redis 内存);告警经 Alertmanager 推到**邮件**(与 22:00 服务器日报同一条链路;主题规范见 [mail.md](mail.md));
runbook 写清了「哪条告警 → 看哪块板 → 做什么」。**2026-11-03 上线**,**2026-11-05 补齐尾巴(E-4)**:
容器 6 个(prometheus/grafana/alertmanager/node-exporter/mysqld-exporter/redis-exporter)+
2 个 systemd 服务(alert-relay、celery-exporter),<!-- num:alert_targets -->6<!-- /num --> 个 target(api/im/node/celery/mysql/redis)全 `up`;
探针改成 30s 粒度(脚本内复测一次),告警从「只落日志」变成「发到邮箱」。
仍未做的:告警到手机(邮件到手机的延迟取决于邮箱客户端)、tracing、真实 DAU 采集。

## 6. 还没做到的(主动说,比被问出来好)

- **没有真实用户量**:封闭测试个位数用户,所有「规模」都是合成数据;真实 DAU/留存指标还没有采集管道。
- **读基线已重跑(2026-11-04)**:`perf/baseline.json` 的读点已换成 11-04 的量
  (`/app/config` @100 并发 = **476 rps**,三次 446–496)。11-01 的 608 是观测栈上线前量的,
  那 22% 的差**不是容器内存**(停观测栈只 +3.6%),而是 2 核上常驻进程更多、分走了 CPU;
  读的天花板本身是 Django 每请求 2.7ms + 2 核 GIL(同机裸 WSGI 能跑 2626 rps)。
- **写路径天花板低**:2C2G 上 `POST /discovery/swipe` 饱和 **~40 rps**(加并发只涨延迟),
  `GET /discovery/candidates` @20 并发 **28.5 rps / p99 2.35s**(冷池查询 115ms 是全表扫),
  这两处都比「极简读 476 rps」更接近真实体感。11-03 那次 9.5s 的 p99 已归因为整机换页抖动。
- **候选池冷查询已优化一次(2026-11-04,D-3 选项 A)**:`CANDIDATE_CACHE_TTL` 30s → **300s**,
  60 秒同负载下缓存 miss **20 → 13**、miss 率 **3.33% → 1.67%**;试过的 `(status,shuffle_key,id)`
  复合索引反而更慢(冷池 115 → 149ms),已回滚。剩下的两条路(Redis 集合 / 物化 shuffle 序)还没做。
- **`app.log` 轮转已补(2026-11-04)**:此前 `/www/wwwlogs/chatapp/app.log` 不在 logrotate 里,
  每请求一行 JSON、持续高压约 1.4MB/5 分钟;现由 `deploy/ops/chatapp-logrotate.conf` 每天转、留 14 份、
  超 200MB 提前转,用 `copytruncate` 因为 gunicorn/celery 一直开着文件(见 `runbook.md` §7)。
- **观测栈已上线(2026-11-03,2026-11-05 补齐 E-4)**:容器 6 个(prometheus/grafana/alertmanager/
  mysqld-exporter/redis-exporter/node-exporter,均有 mem_limit,合计 ~344MB)+ 2 个 systemd 服务
  (alert-relay、celery-exporter),**<!-- num:alert_targets -->6<!-- /num --> 个 target 全 `up`**(api/im/node/celery/mysql/redis);
  实测代价 **+3.6%**(100 并发 473→490 rps,在噪声内)。
- **MySQL 看门狗已演练(2026-11-05,E-5)**:`kill -9 mysqld + mysqld_safe` 双杀实测两次,
  看门狗 **24.2s / 27.2s** 自动拉起(检测延迟 20s/24s、拉起 2.9–4.2s),告警 **25.4s / 28.4s** 到达,
  33 表行数前后一致。演练还揪出一个 P0:恢复时拉起的守护进程继承了看门狗的锁 fd,
  导致它在**第一次成功恢复后自我关闭**(已修,详见 runbook §2.3/§2.4)。
- **keyset 分页已做(2026-11-04,D-1)**:`/posts`、`/matches`、`/discovery/likes|visits` 已换游标分页,
  offset 只留兼容;深翻页成本与页深无关。
- **图片/语音仍无机器审核**:人工抽审兜底,与容量无关。**注意口径**:它只在「开放注册/上架」前提下是上线阻断项;本项目已定位为**个人项目、不对外发行**,该条已移出批次(backlog §4.1/§4.2),但风险本身仍在 —— 改了定位就要重新评估。

## 7. 感情 bot 的成本:看板与告警建议(2026-12-06)

bot 每回一轮就把 token 与成本累加进 `bot_usagedaily`(一行 = 一个 bot 实例一天)。看板在
`/ops/bots/usage/`(顶部近 7 天汇总 + 区间趋势的每日轮次折线与 token 构成饼图 + 按天明细,
可按 bot 与日期区间筛,每页 50 行;曲线与饼图跟随筛选),
同口径的表格与 CSV 导出走 `python manage.py bot_usage_report`。两条读法必须先说清:

- **成本只在配了单价时才有数**:`BOT_PRICE_INPUT_PER_1K` / `BOT_PRICE_OUTPUT_PER_1K`(单位:分)
  默认都是 0,这时看板与命令一律显示「未配置单价」而不是 0.00 —— 「没算」和「免费」是两件事,
  显示成 0 会被读成后者。
- **成本是记账那一刻的单价算出来的**:先跑了一周(单价还是 0)再填单价,那一周的历史行仍然是 0,
  填单价只影响之后的行。对账时别把这段读成「那周没花钱」。
- **看板只读**:它不写库、不查 IM 库、不碰回复链路(`bot/tasks.py` 的改动与它无关)。

### 7.1 建议的告警规则(**未实现**)

本轮没有落地任何 bot 成本告警:`deploy/observability/alerts.yml` 只能由主人改。建议加两条
(第三条可选),判据取 `bot_usagedaily` 的日聚合(用 `/ops/bots/usage/` 或 `bot_usage_report`
复核),而不是 Prometheus 的即时值:

1. **掉量**:某实例连续两天 `turns` 环比下降 80% 以上,且当天 `turns` 不低于 10 ——
   低于 10 的样本波动太大,报警只会训练人忽略告警。常见原因是绑定被解除、模型不可用
   (`/ops/bots/models/` 的「健康」列)或 kill switch 被打开。
2. **失败率**:某实例当天 `failures / turns > 20%` 且 `turns ≥ 10` —— 与设计稿 §9.3 的熔断
   (连续失败率 > 50% 且样本 ≥ 10)配合看:熔断负责止血,这条负责让人知道发生过。
3. (可选)**花钱**:某实例日成本超过上月日均的 2 倍。只有单价配好之后才有意义,
   单价为 0 时这条恒不触发。

接线位置、阈值与通知渠道由主人定;本文只留口径。

## 8. 2C2G 的内存与 swap(2026-12-10 实测)

**先说结论**:swap 常年在 96% 不是「内存不够」,而是「页被挤进 swap 之后没人把它换回来」。
治法是**不在生产机上编译**(根因) + 把 `vm.swappiness` 从 `0` 调到 `10`(让冷页能回收、热页能回来),
**不需要**加 swap、也不需要迁观测栈。

### 8.1 实测数字(2026-12-10 22:0x)

| 项 | 实测 |
|---|---|
| Mem | total 1870 MB / used ~1180 MB / available ~690 MB |
| Swap | `/www/swap` 1024 MB,已用 ~1000 MB(≈98%) |
| 持续换页速率 | `vmstat 1 5` 的 `si` 只有几十 KB/s、`so` 0,`wa` 0–2%,load 0.17 → **不是持续 thrash** |
| swap 大户 | `mysqld` 481 MB(而 RSS 只有 95 MB)、`python` 92 MB、两个 `celery` 各 72/81 MB、`gunicorn` 41 MB |
| 观测栈 | 6+2 个容器**各自都带 `mem_limit`**(prometheus 160 MiB / grafana 96 / alertmanager 32 / node-exporter 24 / 两个 exporter 各 32 / qdrant 512),实测合计仅 ~215 MB |

### 8.2 根因与判据

1. **根因**:2026-12-10 在生产机上直接 `docker build` 编 imserver,`cc1plus` 被 OOM 杀掉,同时把大量匿名页
   挤进了 `/www/swap`。**生产机只跑不建**,口径见 [imserver.md](imserver.md) §1.2。
2. **为什么之后一直是 98%**:阿里云默认真把 `vm.swappiness` 设成 `0`
   (`/etc/sysctl.d/50-aliyun.conf`)。`swappiness=0` 时内核几乎不主动把匿名页换回,
   于是那批冷页一直躺在 swap 里 —— 计数器高,但**不代表在抖**。
3. **判据**(别拿 `free` 的 swap 数字直接当故障):看 `vmstat` 的 `si/so` 与 `wa`,
   再看 `Mem available`。available 还有 ~690 MB、`wa` 0–2% ⇒ 是冷页滞留,不是内存枯竭。

### 8.3 已落地与待定

- **已落地(2026-12-10 手工改;2026-12-17 收进仓库)**:`/etc/sysctl.conf` 的
  `vm.swappiness=0` 改成 `=10`(生产机那次改前备份为 `/etc/sysctl.conf.bak.20261210`)。
  **仓库事实来源 = [`deploy/ops/sysctl-swappiness.sh`](../../deploy/ops/sysctl-swappiness.sh)**
  (2026-12-17 主人拍板收编:`deploy/oneclick.sh` 正式部署时自动调用;已部署的机器可
  `sudo bash deploy/ops/sysctl-swappiness.sh` 幂等补齐,只读核对加 `--check`;用法见
  [deploy/README.md](../../deploy/README.md) §12.2)。
  **踩坑**:只在 `/etc/sysctl.d/` 里放 `99-*.conf` / `zz-*.conf` **都不生效** ——
  systemd-sysctl 最后才读 `/etc/sysctl.conf`,它会把前面所有同名键盖掉。要改就改 `/etc/sysctl.conf`。
- **swap 计数器不会自己回落**:冷页只有在被访问时才换回。要真正把它清零,只有两条路 ——
  ① 择机重启一次;② 在 `Mem available ≥ 1.2 GB` 时受控 `swapoff -a && swapon -a`
  (available 不够时做会把自己抖进 OOM,**不要**在 690 MB 这个水位上试)。
- **没做的两条及理由**:① 再加 1 GB swapfile —— 要动 `/etc/fstab`,而且当前问题是「滞留」不是「不够」;
  ② 迁走观测栈 —— 实测只占 ~215 MB,收益最小、成本最高。
- **2026-12-30 更新**:观测核心栈(Prometheus / Grafana / Alertmanager)已迁到 4C8G,2C2G 只留
  exporter / celery-exporter / alert-relay(迁移前 2C2G 观测容器实测约 140MB,迁后约 33MB +
  两个 systemd;停旧核心后端可用内存 317→705MB)。见 [observability.md](observability.md) §9。
  这次针对的是 2026-12-29 OOM 后 2GB 的余量,不否定 §8 关于 swappiness/换页的判断;2C2G 仍会被
  `bot_probe_llm` / `bot_eval_scan` / `bot_scan_turns` 等定时任务的瞬时内存峰值顶高。
- **2026-12-29 补充(P1 部署)**:加独立 `bot_eval` worker 后 2C2G 出现实际 OOM(`mysqld` 被
  OOM killer 杀掉；1GB swap 满载，部署前 11:59 / 12:09 已有 dmesg 记录)。当日新增 2GB
  持久 swapfile `/www/swap2` 并写入 `/etc/fstab`(原 fstab 备份
  `/etc/fstab.bak.20261229-122132`)，总 swap 3GB；补后 available 约 700MB–1GB、无新增 OOM。
  是否长期保留待 24h `MemoryPressure` / `vmstat si/so` 观察后评估。

### 8.4 告警与验收

- `MemoryPressure` / `ApiSlowP99` 的阈值在 [deploy/observability/alerts.yml](../../deploy/observability/alerts.yml),
  保留不动:它们是「真的开始抖」的唯一机械信号。
- 验收口径:连续 24 h 无 `MemoryPressure`;`vmstat` 的 `si` 不出现持续 >1 MB/s 的量级。
  **不看**「swap 使用率必须低于某个百分比」—— 那个数字在 swappiness=0 的历史包袱下没有意义。

### 8.5 2027-01-01 OOM 风暴:bot cron 并发峰值与串行化(已落地)

**事故**:2027-01-01 03:34–13:22 生产 2C2G 多次 OOM;16:38 起失联,16:47 重启后 17:00 波峰仍出现
16 个 `manage.py` 进程、RSS 合计约 1.15 GB、`MemAvailable` 最低 116 MB。根因不是静态常驻内存泄漏,
而是 root crontab 中 9 条高频重型 bot 命令(`bot_probe_llm` 每分钟、`bot_scan_turns` ×2 与
`bot_eval_scan` ×2 每 30 秒、`bot_proactive_checkin` 每 30 分钟、`bot_close_idle_sessions` /
`bot_probe_mcp` 每 10 分钟、`bot_prune_turn_traces` 每小时)每个都拉起约 170–220 MB 的 Django
`manage.py` 进程;叠加常驻 Celery(报告记录 OOM 时 4 个进程各约 170 MB、合计约 670 MB;重启后
17:44 实测四个进程 RSS 合计约 200 MB)后,并发峰值顶满 2 GB 内存。完整证据(时间线、历史 OOM 列表、
重启与临时止血读数)见 [2027-01-01 批次 0 可行性报告 §5](../reports/2027-01-01-voice-call-batch0-feasibility.md)。

**临时止血 → 正式方案(2027-01-01 17:02 / 17:51 CST)**:17:02 先在 crontab 用
`/tmp/chatapp-bot-heavy.lock` 全局 `flock -xn` 串行 9 条 cron(17:02:44 `MemAvailable` ≈ 1056 MB,
`manage.py` 仅 1 个);随后主人确认**保留该临时锁并固化为正式方案**:仓库新增
[`scripts/ops/chatapp-bot-cron.sh`](../../scripts/ops/chatapp-bot-cron.sh) 与
[`scripts/ops/chatapp-bot-cron.cron`](../../scripts/ops/chatapp-bot-cron.cron)(含自测
[`scripts/test_chatapp_bot_cron.sh`](../../scripts/test_chatapp_bot_cron.sh)),部署到
`/www/server/ops/chatapp-bot-cron.sh`,生产 crontab 的 9 条 bot 命令全部改走统一入口
(切换前备份 `/root/crontab.bak.oomfix-20270101-175047`,切换后 `crontab -l` 共 36 行,
旧直接 `flock` 命令行清零)。入口脚本内部持有全局 `flock -xn`(抢不到锁直接跳过本轮)、默认 300s
超时、子进程关闭锁 fd;同一时刻最多一个 `manage.py` 进程,任务频率与日志路径不变。运维步骤 / 验证 /
回滚见 [runbook §11](runbook.md)。

**为什么不用常驻 worker/Beat(当前阶段)**:生产目前没有常驻 Celery Beat(见
[config/settings.py](../../chatapp/config/settings.py) 的 `CELERY_BEAT_SCHEDULE` 注释与 runbook §10),
启用 Beat 需要新增一个常驻进程并调整 supervisor;同时现有 `chatapp-celery` 以 `--concurrency=1`
消费 `critical,default,notify,bulk,bot` 五个队列,把周期性 bot 扫描塞进同一 worker 有阻塞
`critical`/`notify` 的风险。串行化 `manage.py` 是改动最小、保持进程隔离的方案;若后续 bot 负载上来,
再按容量测试评估拆 worker + Beat。

**容量口径与验收**:串行化后新增的瞬时内存上限从「最多十余个 `manage.py` 并发」收敛为
「一个 `manage.py` ≈ 170–220 MB」。切换后 17:51 CST 即时采样:`MemAvailable` ≈ 944 MB、
3 GB swap 余量约 1.69 GB、`journalctl -k` 自重启后无 OOM;17:59:57–18:03:32 共 48 次采样
`MemAvailable` 818–1018 MB(单条 bot 命令运行中最低 ≈818 MB,空闲 ≈1.0 GB),python `manage.py`
并发始终 ≤ 1;统一入口 `manage.py check` 正常。**24h 验收**:切换后连续 24h 无新增 OOM、
`MemAvailable` 稳定(不持续下滑;基线约 0.7–1.0 GB)、无 `MemoryPressure` 告警;验收记录回填到
本节与报告 §5。


## 9. 4C8G 参考读数与「暂不迁」决策(2026-12-14)

### 9.1 决策

**暂不把生产迁到 4C8G**(`47.120.53.113`,4 vCPU / 7.4 GB)。2026-12-14 由主人拍板,理由不是
「4C8G 不行」,而是**触发条件还没到** —— [dual-server-vs-upgrade-2026-11-04.md](dual-server-vs-upgrade-2026-11-04.md) §5
写的升配触发条件是「发现页 p50 持续 > 1s」或「同时在线 > 100 人」,两条现在都没出现。

那台机器继续当**压测/演练机**用(不承载生产流量)。

> **2026-12-30 更新**:4C8G 现在承载向量平面(Qdrant + TEI)与观测核心栈(Prometheus / Grafana /
> Alertmanager);生产应用仍留在 2C2G,「不迁生产应用」的结论不变。

### 9.2 参考读数(同一套应用,4C8G vs 2C2G 基线)

完整矩阵见 [4c8g 报告](../reports/4c8g-chaos-2026-12-14.md),机器可读版本另存为
[`perf/baseline-4c8g.json`](../../perf/baseline-4c8g.json)(**参考用,回归判据仍只看 `perf/baseline.json` 那台 2C2G**)。

| 路径 | 2C2G 基线 | 4C8G | 倍数 |
|---|---|---|---|
| 读 `GET /api/v1/app/config` @100 并发(同 gunicorn 配置) | 476 rps / p99 443ms | **1450 rps / p99 120ms** | 3.0× |
| 读 @100 并发(`-w 8 --threads 4` + 1g) | 476 rps | **2627 rps / p99 313ms** | 5.5× |
| 写 `POST /api/v1/discovery/swipe` 真饱和点 | ~40 rps | **~220 rps** | 5.5× |
| WS 稳态 2000 连接(≈100 msg/s) | 1000 连接 0 失败(无延迟数据) | ack p99 **10.3ms** / imserver 28.5 MiB | — |
| WS 重连风暴 1000 客户端 + 重启 imserver | 恢复 p50 1666ms | **全量恢复 8.26s** | — |
| 全栈六组件同时打崩 | 111 秒 + MySQL 需人工拉起 | **6.3 秒全自动** | — |

### 9.3 判读(别把这几条当容量结论)

1. **读路径的天花板是 gunicorn 并发位,不是核数**:`-w 2 --threads 4`(8 位)封在 ~1450 rps,
   `-w 4 --threads 4`(16 位)到 ~2450,`-w 8` 再多线程没有收益。
2. **写路径的 137 rps 是配额墙**:100 账号 × 300/小时在 200 并发档就耗尽;换成 400 账号后
   真饱和点是 **~220 rps**,瓶颈仍是 web 的 worker 并发位(296% CPU ≈ 3 核),MySQL 只吃 0.46 核。
3. **唯一真正的崩溃点是容器内存限额**:出货的 `mem_limit` 是 2C2G 口径,8 个 worker 会被
   memcg 反复 OOM。这条已在 2026-12-14 修掉(oneclick 按机器规格写画像,见 [runbook §10.3](runbook.md))。
4. **4000 并发那档掉到 1417 rps 不是服务端**:压测器自己吃满 CPU(load1 24.9),同机偏置。

### 9.4 什么时候再评估

命中 §5 的任一触发条件(发现页 p50 持续 > 1s / 同时在线 > 100 人)时重开这个话题;
届时的执行清单在 [4c8g 报告](../reports/4c8g-chaos-2026-12-14.md) 与
[dual-server-vs-upgrade-2026-11-04.md](dual-server-vs-upgrade-2026-11-04.md) §5,四个出货缺陷已在 2026-12-14 修完。

### 9.5 72h 烤机参考读数(2026-12-16 → 2026-12-19)

在 4C8G 用出货画像(`CHATAPP_MEM_PROFILE=4c8g`:web `MEM_WEB=1024m` / `GUNICORN_WORKERS=8` /
`THREADS=4`)连跑 72 小时混合稳态:80 并发读 + 300 账号低速写 + 1000 条 WS 连接同时在线。
全程 8632 次 30s 采样:**零非 200、零重启、零 OOM、护栏未触发**;读 ~2348 rps / p99 中位 170ms、
写 14.8 rps / p99 中位 749ms、WS ack p99 中位 1996ms(与全速读同机争抢核的读数,不能当容量结论);
内存无漂移(web 645→674MB、imserver +1MB、MySQL 缓冲池到顶走平);磁盘 +7.25GB 全部是 MySQL 测试数据
(4.98M 条 IM 消息 + 2.26M 条滑卡)。
完整方法与读法见 [4c8g-soak-2026-12-19.md](../reports/4c8g-soak-2026-12-19.md)。
**决策不变**:4C8G 仍只是压测机,不迁生产(§9.1)。

> 同机 2026-12-19 另做了一轮**全接口(`/api/v1`)单接口基线**(94/94 操作,配额内,不是容量):
> 见 [4c8g-full-api-2026-12-19.md](../reports/4c8g-full-api-2026-12-19.md)。其中
> `candidates` / `daily` 在 60 并发下 p99 ~9.3s 是 [read-baseline-2026-11-04.md](../reports/read-baseline-2026-11-04.md) §4
> 已归因的老瓶颈;`auth/token/refresh` 并发复用同一 refresh 时 2/4438 次 500(黑名单竞态)是新发现(报告 §3.1)。

> 2026-12-19 → 2026-12-21 又跑了一轮**全接口并发长稳**(60 job / 66 个接口操作同时并发,原计划 72h,
> **实际 31.54h** 后 04:30 护栏 STOP):前 31.1h 7,367.7 万请求仅 6 个非 2xx(5×429 + 1×400),均 ~654 rps、
> 无重启 / 无 OOM,但吞吐首小时→末小时 −17%、p99 抬 20–40%;04:09 起 Redis 达到 `maxmemory 256mb`
> (noeviction;根因是 compose 形态 worker 缺 `-Q` → 4 个 Celery 队列积压 224,023 条 ≈ 220MB)导致
> 500 扩散 22.4 分钟(1.12%)、worker 重启 26 次。**不是 72h 结论,也不能当容量读数**;
> 详见 [4c8g-fullapi-soak-2026-12-21.md](../reports/4c8g-fullapi-soak-2026-12-21.md)。

## 10. 语音通话（TURN 中继）容量口径（2027-01-01）

> 证据：[批次 0 可行性报告 §2.3/§4](../reports/2027-01-01-voice-call-batch0-feasibility.md)；
> 运维步骤见 [voice-call.md](voice-call.md)；设计口径见 [语音通话设计 §8.3](../superpowers/specs/2026-12-31-voice-call-design.md)。

| 维度 | 口径 | 依据 / 备注 |
|---|---|---|
| 带宽（2C2G `eth0`，两端 Opus 各约 32.5 kbps） | **约 0.37–0.38 Mbps/通**（双向合计，约 166 MB/h/通） | 2027-01-01 生产实测中位数约 0.376 Mbps，约为原 0.2 Mbps 估算的 1.9 倍；疑同机 relay↔relay 经公网 IP 回环（hairpin，未逐包归因） |
| 5 通 / 20 通带宽 | 5 通 ≈ 1.85 Mbps（约 0.83 GB/h）；20 通 ≈ 7.4 Mbps（约 3.3 GB/h） | 200 Mbps 带宽不是首要限制；流量包与端口占用需关注 |
| relay 端口段 | `min-port=49160`、`max-port=50159`（**1000 个 UDP 端口**） | 2027-01-01 由 49160–49200（41 个）扩大；轻量防火墙与系统防火墙同步放通 UDP 49160–50159 |
| 单通最坏 relay 占用 | 7 网络 ID/端 × 3 个 TURN URL × 两端 = **42 socket/通** | 批次 0 实测 3 URL 单通最坏 19 个（多网卡端 15 + 单网卡端 4）；客户端网络 ID 更多时按比例增加 |
| 并发保护上限 | **20 通** | 20 × 42 = 840 ≤ 1000；只是保护上限，不是容量承诺。实测 19 socket/通时约可撑 50 通，但不作承诺 |
| 端口耗尽 | 新通话拿不到 relay 候选，连接在 20 秒内失败并提示「无法建立语音连接，请检查网络」 | 可预期失败路径；不重试其它 URL、不降级 P2P |
| TURN_URLS | 首版维持 3 个（UDP/TCP 3478 + TLS 5349） | 改 `TURN_URLS` 前须主人确认并同步本节与设计 §8.3；精简为 2 个 URL 需重算保护上限 |

> 说明：`voice-call.md` 与设计只引用本节口径；原始数字、测量方法与偏差见批次 0 报告 §2.3/§4。
> 2027-01-01 新端口段复验：STUN/TURN（UDP/TCP/TLS）Allocate 返回的 relay 端口均落在 49160–50159（服务器侧 49166/49789/49348；本机经公网 50122/49388/49439），Refresh(0) 释放正常。
