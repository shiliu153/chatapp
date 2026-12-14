---
状态: 生效中
复核: 每次命令变更时
---

# 开发命令手册

> 从 `CLAUDE.md`「常用命令」与 `README.md` §6「快速开始」搬来(2026-11-14 治理第 6 节:
> 根文档只留导航与指针)。**这里是「怎么把项目跑起来、怎么跑测试」的唯一 owner**;
> 推之前必须跑什么见 [`AGENTS.md`](../../AGENTS.md) §三,门禁清单见
> [`scripts/gates.toml`](../../scripts/gates.toml),发版清单见
> [`docs/ops/release.md`](../ops/release.md)。

## 0. 前置要求

| 依赖 | 版本 | 说明 |
|---|---|---|
| Python | 3.11+ | 后端(本机用 anaconda 环境 `Django`) |
| MySQL | 8.0+ | 业务库(聊天需另建 `chatapp_im`) |
| Redis | 7.x | 验证码 / 限流 / 缓存 / broker,**跑测试与接口前必须先启动** |
| Flutter | 3.47.x | 客户端 |
| imserver | 随仓库构建 | 自建 C++ IM(WS :9100 / HTTP :9101),聊天功能依赖它 |

## 1. 后端首次跑起来(cwd = `chatapp/`)

```bash
# 1. 建库与账号(先把脚本里的 <YOUR_DB_PASSWORD> 换成自己的口令)
mysql -u root -p < chatapp/db_setup.sql

# 2. 环境变量
cd chatapp
cp .env.example .env
#    至少填 SECRET_KEY / DB_PASSWORD / IM_SELF_SECRET / IM_SELF_INTERNAL_SECRET / IM_MEDIA_PREFIX
#    SECRET_KEY 可用: python -c "import secrets;print(secrets.token_urlsafe(50))"

# 3. 依赖(生产与 CI 一律用锁定文件)
pip install -r requirements.lock

# 4. Redis
docker compose -f docker-compose.dev.yml up -d

# 5. 迁移与管理员
python manage.py migrate
python manage.py createsuperuser

# 6. 启动
python manage.py runserver          # http://127.0.0.1:8000
```

需要真实收发消息时,另起 Celery worker(Windows 仅支持 `solo` 池):

```bash
python -m celery -A config worker -Q critical,default,notify,bulk -l info --pool=solo
```

> **`-Q` 不能省。** `config/settings.py::CELERY_TASK_ROUTES` 把 IM 副作用拆到 `critical` / `notify` /
> `bulk` 三个队列(例如 `im.tasks.im_sync_pair` → `critical`),而 worker 不带 `-Q` 时**只订阅 `default`**。
> 症状很好认:配对、评论通知这类任务静静躺在 Redis 里没人消费,登录/验证码那些「没有路由」的任务
> 却照常跑 —— 于是 worker 看着活着,但 `chatapp_im.im_pair` 没有新行、发消息报 `40302`(网页端
> 「发送失败,请重试」)。2026-12-08 在本地全栈 e2e 上就是这么卡住的;
> 启动后看日志的 `[queues]` 段有没有四行,是最快的自查(生产侧同一口径见
> [runbook §10](../ops/runbook.md))。

> 开发期 `SMS_DEV_MODE=1`,**本地不接短信服务商**:准入凭证是每账号 PIN,而本地名单为空时固定码 `123456` 仍可用(迁移窗口口径,见 `accounts.pins.fixed_code_window_open`);`AUTO_APPROVE=1` 时上传照片自动过审。
> 生产环境二者必须关闭,准入由 `accounts.PhoneAllowlist`(运营入口 `/ops/allowlist/`)收口。

## 2. 后端日常命令(cwd = `chatapp/`)

```bash
python manage.py test              # 全量(前置:Redis 在跑,见下)
python manage.py test accounts     # 单 app
python manage.py runserver         # 开发服务器 :8000
python manage.py makemigrations && python manage.py migrate
python manage.py im_send --from u2 --to u3 --text "你好"   # 手测:代发消息(--notice 发灰条;需先有配对)
python manage.py im_sync_pairs --dry-run                  # 回填现有配对到 imserver(H4 上线必跑)
python manage.py im_reconcile --dry-run                    # 关系对账:配对/黑名单与 imserver 双向差集(只打印差异)
python manage.py dev_reset_pair --a u8 --b u9              # 手测:清滑卡/配对重演(不清聊天记录)
python manage.py seed_fake_users --count 20                # 造数(幂等;直调 IM 同步,不必等 worker)
python manage.py refresh_shuffle_keys [--dry-run]          # 轮换候选池随机键(建议每天低峰)
python manage.py media_bytes_backfill [--dry-run]          # 回填照片/动态图字节数(M7 上线必跑)
python manage.py media_cleanup [--apply]                   # 清资料图/广场图孤儿文件(默认 dry-run)
python manage.py voice_transcode_cleanup [--apply]         # 清语音转码残骸:私有根 tmp/voice 里 24h 前的文件与 pending 行(默认 dry-run)
python manage.py voice_staging_migrate [--dry-run]          # S5 升级必跑一次:把旧 MEDIA_ROOT/tmp/voice 的遗留搬进 MEDIA_PRIVATE_ROOT
python manage.py media_disk_report [--fail-over]           # 媒体磁盘报表;超告警线退出码 1
python manage.py perf_tokens --count 50 --out ../perf/results/headers.jsonl  # 压测:签多账号令牌(写场景用;文件含活令牌,跑完删)
python manage.py allowlist_seed_import [--dry-run]         # 把 .env 的准入名单种子导进库(幂等;不重新启用已停用的号)
python manage.py bot_prune_memory [--dry-run] [--binding N]  # 裁 bot 长期记忆:过期点 + 超额低分点(只扫 active 绑定;置顶不参与)
python manage.py bot_memory_orphans [--apply] [--limit N]    # bot 记忆孤儿点对账(只读差集;--apply 才登记清空待办并入队)
python manage.py bot_memory_purge_pending [--limit N]        # 重跑仍为 pending 的记忆清空待办(重试穷尽后的兜底 / 恢复后重放)
```

> 三个 bot 记忆命令分工不同,别互相替代:`bot_prune_memory` 管**增长**(只扫 active 绑定),
> `bot_memory_orphans` 管**孤儿**(Qdrant 有、库表已无绑定 —— 注销/历史绑定留下的),
> `bot_memory_purge_pending` 管**没删成的**(清空待办表里还 `pending` 的行)。

**两条关系同步命令的分工**(别混用):

| 命令 | 干什么 | 什么时候跑 |
|---|---|---|
| `im_sync_pairs [--dry-run]` | **单向回填**:把 `unmatched_at IS NULL` 的有效配对推给 imserver。不管黑名单,不删多余项 | 一次性 —— imserver 开始校验配对的那次上线(H4)跑一次,跑完即止 |
| `im_reconcile [--dry-run] [--limit N] [--only pairs\|blacklist]` | **双向对账**:DB→IM 补缺 + 拉 `pair_list` / `blacklist_list` 删掉 IM 侧多余项 | 日常 —— 每天一次(`CELERY_BEAT_SCHEDULE` 的 `im-reconcile-relations`,没起 beat 就挂 cron 跑本命令,两者同一个函数) |

`im_reconcile` 每轮把四条腿的差异数打进日志(`logger.warning`,有差异 = 某次关系变更的信号漏过,
需要人看);`--limit` 是**每批账号数**(默认 500),命令会把账号全集分批跑完;`--only` 只跑一条腿。
它一次处理要按「账号数 × 2」次内部调用算,别在高峰期手动跑全量。

**Redis / Celery**(验证码、限流、异步 IM 副作用都靠它们):

```bash
docker compose -f docker-compose.dev.yml up -d             # Redis 容器(redis:7, 6379);跑测试/接口前必须起
python -m celery -A config worker -Q critical,default,notify,bulk -l info --pool=solo  # IM 副作用 worker(Windows 只能 solo);-Q 四个队列缺一不可(见 §1);改了任务代码必须重启它
```

**并发跑后端验证**(多个工单 / 多个 worktree 同时跑 `scripts/verify.sh backend`):

```bash
bash scripts/verify.sh backend                    # 依赖栈按检出目录自动派生,互不拆台
CHATAPP_CI_SLOT=7 bash scripts/verify.sh backend  # 同一目录要临时错开(或端口撞了)时指定槽位 0-99
```

每个检出目录起**自己那套**依赖容器:母体检出(`$HOME/src/chatapp`)保持 `chatapp-ci` + MySQL `13306` /
Redis `16379`(文档通篇按这套写);其余目录按路径哈希派生到 `chatapp-ci-s<槽>` + MySQL `13400`-`13499` /
Redis `13500`-`13599`。`MYSQL_PORT` / `REDIS_PORT` / `COMPOSE_PROJECT_NAME` 一旦由外部给出就照用
(CI 就是这么注入它自己那套 service 的)。派生规则只写在 `scripts/stacks/env.sh` 一处,
`scripts/verify.sh backend` 结束时的 `deps down -v` 只拆本项目 —— 这就是两个工单并跑不再互相拆容器的原因。

> **这套派生只覆盖 `docker-compose.ci.yml` 那一套栈。** `COMPOSE_PROJECT_NAME` 是 **export 的**,
> 子进程全看得见,所以 `scripts/gates.toml` 里任何 `docker compose …` 都会继承它 ——
> 跑「另一套 compose」的门禁必须自己 `-p` 钉住项目名,否则会和 backend 依赖栈共用容器与卷
> (2026-12-14 #813:imserver 的两条 compose 门禁就撞成这样,症状是「单独跑绿、合起来跑红、
> 且红在数据相关断言上」)。现在的写法是 `-p "imserver-test-${COMPOSE_PROJECT_NAME:-default}"`;
> 机制、恢复动作与自查见 [pitfalls/flow.md §2](../pitfalls/flow.md)。

**WSL 侧跑不通 `verify.sh backend` 时,先查这三件事**(2026-11-21 一次踩全,逐条有实测):

1. **WSL 太旧 → Docker Desktop 的 WSL 集成 agent 起不来**。Docker Desktop 4.94 + WSL 2.5.7 时,
   DD 自己跑 `wsl.exe -d ubuntu-24.04 -e whoami` 会卡 30 秒超时(`Wsl/Service/0x8007274c`),
   `/var/run/docker.sock` 根本不会被创建;而 `scripts/stacks/env.sh` 的槽位探测里 `docker ps` 失败,
   在 `set -euo pipefail` 下会让 `verify.sh` **一行都不打印就退 1**(看着像脚本坏了)。
   手工跑同一条 `wsl.exe` 命令却是好的 —— 别拿手工结果当没事。
   修:**`wsl --update`(需要一次 UAC)**,本机从 2.5.7 升到 3.0.5 后 DD 的集成自己就通了,
   `/var/run/docker.sock` 变成真 socket(`srw-rw---- root docker`),bind mount 里的文件也能读了。
   ——同一个 WSL 版本问题还会让**任何 bind mount 的普通文件读不出来**(`cat /src/x.sql` → `I/O error`,
   目录能 `ls`、命名卷与 tmpfs 正常),`db_setup_ci.sql` 挂不上就是它。
2. **Windows 的排除端口段可能把文档口径的 13306 吃掉**。`netsh interface ipv4 show excludedportrange protocol=tcp`
   里若有 `13296–13395`,Docker 就无法在宿主机绑 13306:容器照起、`docker ps` 只显示 `3306/tcp`(没有
   `0.0.0.0:13306->3306/tcp`),Django 报 `Can't connect to MySQL server on '127.0.0.1' (timed out)`。

   **排除段会漂移,先查再判断**(winnat 重启 / WSL 与 Docker Desktop 升级 / 系统更新后都会重算)。
   两行就能定性,别凭上次的印象:

   ```powershell
   netsh interface ipv4 show excludedportrange protocol=tcp     # 看 13306 落在哪一段里
   ```
   ```bash
   docker run -d --rm --name portprobe -p 13306:80 alpine sleep 10 && docker ps --filter name=portprobe --format '{{.Ports}}'
   docker rm -f portprobe
   ```

   **2026-11-23 实测:本机已经不用绕了。** 那天 `netsh` 的输出里没有任何段覆盖 13306(排除段变成了
   `1172–1271` / `1410–1709` / `1802–2001` / `7289–7388` / `10212–10418` 等),`docker run -p 13306:80`
   直接绑上 `0.0.0.0:13306->80/tcp`,文档口径的 `13306 / 16379` 可用。2026-11-21 那次是在
   `wsl --update` 之后恢复的(WSL 2.5.7 → 3.0.5),所以「Docker Desktop / WSL 升过级」这件事本身
   就可能把排除段一起改掉。

   真命中时的两条路:① 显式给端口挑一个**两端都不落在排除段**的槽(注意 `13400+槽` 与 `13500+槽`
   都可能命中,槽位由 `scripts/stacks/env.sh` 派生):

   ```bash
   MYSQL_PORT=13396 REDIS_PORT=13397 bash scripts/verify.sh backend
   ```

   ② 让出排除段需管理员跑 `net stop winnat && net start winnat`(排除了就重启后重算,不是永久生效),
   再按上面两行重新确认。这条仍**没在本机做过** —— 现在也不需要(见上一段的实测)。
3. **MySQL 刚起就跑 backend 会被 2013 打断**。官方镜像的 entrypoint 会先起一个临时 server 建库授权、
   再关掉重启(约 30–60 秒),这期间任何连接都是 `Lost connection to MySQL server during query`;
   `mysqladmin ping` 是未认证探测,早期就回 200,别拿它当就绪信号。等 `docker ps` 显示 `(healthy)` 再跑。

> 已知抖动:`discovery.tests.SwipeDailyLikeQuotaTests.test_pass_is_not_limited` 在 1178 例全量里
> 偶发 `401 != 200`(单独跑该类 8 例全绿,重跑一次即绿),2026-11-21 实测两次中一次。

**母体检出那套常驻栈不是必需项**(2026-11-15 定,原便签「定母体常驻依赖栈去留」):
worker 在自己工单目录里跑 `verify.sh backend` 时自起自拆,与母体的 `chatapp-ci` 无关
(2026-11-15 实测:母体的 `chatapp-ci-mysql` / `chatapp-ci-redis` 两个容器都没起,
而三张工单的 backend 验证全部自给自足跑绿)。所以这两个容器降级为**可选缓存** ——
起了能省一次 `docker up`,没起也照常派单;守门脚本
`scripts/superagent-start/ensure-running.sh` 对它们只报 info,不再报 warn
(此前那句「worker 的验证环境没起」是纯误报)。要手动补缓存(可选):

```bash
cd <任一检出目录> && bash scripts/verify.sh deps        # 只起依赖(不跑门禁)
```

**撞槽兜底与并发上限**(2026-11-15 补):

槽位是「仓库根路径 `cksum % 100`」,两个目录理论上会撞到同一槽(每对约 1%)。撞了不会静默翻车:

- **派生的槽被别的项目占着** → `scripts/stacks/env.sh` 自动顺延到下一个「MySQL / Redis 两个端口
  都空闲」的槽,并在 stderr 打一行
  `[env] 提示:<目录> 派生的槽 9 已被别的项目占用(MySQL 13409 / Redis 13509),顺延到槽 10(…)`;
- **显式 `CHATAPP_CI_SLOT=N` 撞上了** → 不静默改写,直接退出 2 并给出可用槽位(`CHATAPP_CI_SLOT=<空槽>`);
- **本项目自己的栈在跑** → 既不顺延也不报错(那就是复用)。认「自己的栈」按 compose 的
  `project.working_dir` 标签,**不看容器名/项目名前缀**:撞槽的另一个目录起的项目名也叫 `chatapp-ci-s9`;
- 端口探测取两个来源的并集:docker 的已发布宿主端口 + WSL 内 `ss` 的原生监听。**docker 那条不能省**:
  本机 WSL 走 Docker Desktop 的引擎,容器端口发布在 **Windows 宿主** 上,WSL 里的 `ss` 看不到
  (2026-11-15 实测:`chatapp-ci-s9` 明明在跑,WSL 里 13400-13699 的监听列表是空的);
- **野生服务**(宿主上直接装的 MySQL / Redis 占了槽位端口):上面两个探针都看不见,所以再补一次
  「真连一下」(`/dev/tcp`,1s 超时)。连得上但 docker 里没人认领 → **退出 2 并给出空闲槽建议**,
  既不猜着用(可能连到别人的库),也不静默顺延(那会掩盖「段位里有野生服务」这件事)。

顺延出来的栈仍是「同一目录 + 同一规则」算出来的,下次跑还是它。**孤儿栈有机械兜底**(2026-11-15 补):

- `deps.sh up` 成功后会把这个目录起过的**槽**记进状态文件;位置走 `git rev-parse --git-path
  chatapp-ci-slots`(普通检出在 `.git/` 里、worktree 在主仓库 `.git/worktrees/<名>/` 里),
  **不进版本库**,worktree 删掉时一起消失;不在 git 仓库里时退化到 `$TMPDIR`;
- `deps.sh down` 除了拆当前派生的项目,还会把状态里**不是当前槽**的项目一并 `down -v` ——
  前提是该项目的 compose 标签 `project.working_dir` 就是本目录,**别人的栈一律不碰**;
- 所以「占用方消失、派生算回原槽」之后,跑一轮 `bash scripts/verify.sh backend`(收尾会自动 down)
  或 `bash scripts/stacks/deps.sh down`,两套一起收掉,不需要再手记槽位。

**拆除通道**(2026-11-15 补,原来是「拆不掉」的坑):撞槽守卫在 `env.sh` 被 source 的那一刻就跑,
而 `down` 也会 source 它 —— 于是「要拆的栈自己占着那个槽的端口」反而让 `down` 退出 2 并建议换槽,
孤儿栈彻底拆不掉(实测:worker 工单目录被 prune 删掉后留下的 `chatapp-ci-s70`,只能手工
`docker compose -p chatapp-ci-s70 -f docker-compose.ci.yml down -v`)。现在:

- `deps.sh down` 在 source 之前就 `export CHATAPP_CI_NO_COLLISION_GUARD=1`,env.sh 的撞槽判定
  块整块跳过 —— **`down` 不受端口守卫影响**,`CHATAPP_CI_SLOT=N` 撞槽也照拆;
- 守卫跳过之后按 compose 的 `project.working_dir` 标签认领:本目录起的照常 `down -v`;
  项目名下**没有容器也没有卷**就静默放过(干净目录跑一次 `down` 不报错);
  有东西但**不是本目录起的**,默认**拒绝**并打印
  `项目 X 不是本目录起的(working_dir=…,本目录 …);确实要拆就加 CHATAPP_CI_FORCE_DOWN=1`;
- `CHATAPP_CI_FORCE_DOWN=1` 是**孤儿清理通道**:工单目录已被删、`working_dir` 指向不存在的路径时
  用它拆:

```bash
CHATAPP_CI_SLOT=70 CHATAPP_CI_FORCE_DOWN=1 bash scripts/stacks/deps.sh down   # 拆孤儿栈
```

**并发上限**(2026-11-15 两轮实测,15.8GiB 的 WSL,不是推算):

- **单套**:MySQL 390-460MiB + Redis 4-5MiB(空库 388MiB / 4MiB;跑满一轮 backend 全量 1119 个用例后
  458MiB / 5MiB)⇒ **≈0.45GiB/套**;
- **五套同时起**(`/root/work/load1`…`load5`,派生槽 19 / 48 / 56 / 62 / 74,并行 `verify.sh deps`):
  五套全成功,合计 **1907MiB(≈1.86GiB)**,机器还剩 11310MiB 可用 —— 五套只吃 12% 内存;
- **其中两套同时跑 `verify.sh backend` 全量**:各自 `Ran 1119 tests in 114.3s / 114.9s`,两套都
  `全部通过`、4 道门禁全绿;`dmesg` 无 OOM、日志里没有 1053 / 1049 / 1044 那种「拆台」报错。
  对照单跑 100.1s → **并发两套各慢约 14%**,但没有互相拆台。

结论:**同时 5 套是安全的**(内存与端口两笔账都够)。真正的上限不是内存,而是
**槽位空间**(0-99 共 100 个,每套占 1 槽)与 **CPU**(并发跑测试时每套慢 ~14%)。
要超过 5 套并跑,先 `docker stats` 与 `nproc` 各看一眼再决定。

## 3. 前端(cwd = `app/`)

```bash
flutter pub get
../flutter/bin/flutter.bat analyze   # 必须零告警
../flutter/bin/flutter.bat test
../flutter/bin/flutter.bat run -d emulator-5554 --dart-define=API_BASE=http://10.0.2.2:8000/api/v1
```

桌面 / 浏览器调试:`flutter run --dart-define=API_BASE=http://127.0.0.1:8000/api/v1`。

## 4. 网页端(cwd = `web/`;端到端需要后端 + Redis + Celery 都在跑)

```bash
npm ci
npm run dev          # 开发(代理到 :8000)
npm run test:run     # 单元/组件测试(vitest;脚本里固定 --maxWorkers=4,与 CI 同口径,见 pitfalls/web.md #18)
npm run test:coverage # 带覆盖率门槛(70/60/70/70;同样固定 4 个 worker)
npm run e2e          # 端到端(Playwright;自建 build + preview)
npm run type-check && npm run lint   # 必须零错误 / 零告警
npm run build        # 产物 web/dist
```

## 5. 本地全栈 e2e(网页端 `main-flow`:Django + Celery + imserver + preview)

> **为什么单列一节**:`npm run e2e`(§4)只负责 Playwright + preview,后端那半边 —— Redis、Celery、
> `chatapp_im` 库、IM 三个密钥两边一致 —— 它一样也不管。凑不齐时的表现是「页面点得动、气泡不出来、
> 提示发送失败」,而根因散在四五个进程里。2026-12-08 排查
> [#650](https://github.com/shiliu153/chatapp/issues/650)(本地全栈里配对了却发不出消息)时整理了这一节。

### 5.1 端口与环境变量

端口刻意避开 3306 / 6379,也避开 `scripts/verify.sh backend` 那套的 `13306`:Windows 宿主会动态保留
一段端口给 Hyper-V(**这台机器上实测是 13042–13341,`13306` 正好落在里面**),docker 往保留段发布端口
会直接报 `forwards/expose 500`,容器起不来。所以本地全栈固定用 MySQL `18306` / Redis `16379`。
保留段是**按机器随机分配**的,换机器先看一眼再定端口:

```bash
netsh interface ipv4 show excludedportrange protocol=tcp   # Windows 管理员终端
```

`COMPOSE_PROJECT_NAME` 必须给:容器名与网络名由它派生,两个工单目录同时起栈时不给就会撞名。

```bash
export COMPOSE_PROJECT_NAME=chatapp-e2e-local     # 任意唯一名;决定容器名(如 ${COMPOSE_PROJECT_NAME}-mysql)
export MYSQL_PORT=18306 REDIS_PORT=16379

# --- Django ---
export DEBUG=1
export SECRET_KEY=e2e-only-not-a-real-secret       # 本地假值;别把生产密钥抄进来
export DB_NAME=chatapp_dev DB_USER=chatapp DB_PASSWORD=chatapp_ci \
       DB_HOST=127.0.0.1 DB_PORT=18306 DB_SSL_DISABLED=0
export BROKER_URL=redis://127.0.0.1:16379/1 REDIS_URL=redis://127.0.0.1:16379/0
export SMS_DEV_MODE=1 SMS_PHONE_WHITELIST= AUTO_APPROVE=1   # 本地名单为空 ⇒ 固定码 123456 可用;照片自动过审
export ALLOWED_HOSTS=127.0.0.1,localhost,host.docker.internal   # host.docker.internal 不能少:imserver 容器的离线推送回调用它当 Host
export MEDIA_BASE_URL=http://127.0.0.1:8000

# --- 自建 IM:Django 与 imserver 必须同值,自己生成,不要复用任何环境里的密钥 ---
export IM_SELF_SECRET=$(python -c 'import secrets;print(secrets.token_urlsafe(50))')
export IM_SELF_INTERNAL_SECRET=$(python -c 'import secrets;print(secrets.token_urlsafe(50))')
export IM_MEDIA_SIGN_SECRET=$(python -c 'import secrets;print(secrets.token_urlsafe(50))')
export IM_SELF_URL=http://127.0.0.1:9101
export IM_SELF_WS_URL=ws://127.0.0.1:9100/im/ws
export IM_SELF_HTTP_URL=http://127.0.0.1:9101/im/api
export IM_MEDIA_SIGN_TTL=3600
export IM_MYSQL_DSN=mysql://imserver:imserver@127.0.0.1:18306/chatapp_im
```

三个 `secrets.token_urlsafe(50)` 是**每次开新 shell 现生成**的一次性值:只要 Django 与 imserver 拿到的是
同一份,就能互认;重新 source 一次等于换密钥,记得两边一起重启。

### 5.2 起栈六步(cwd = 仓库根)

**① 依赖容器(MySQL + Redis)**

```bash
chmod a+r chatapp/db_setup_ci.sql     # 见 5.3 第 1 条:600 权限会让 mysql initdb 直接失败
docker compose -f docker-compose.ci.yml up -d --wait
```

**② 建 `chatapp_im` 库与 imserver 账号**(imserver 有自己的一套库,不是 Django 那个)

```bash
docker exec "${COMPOSE_PROJECT_NAME}-mysql" mysql -uroot -proot -e "
CREATE DATABASE IF NOT EXISTS chatapp_im CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS 'imserver'@'%' IDENTIFIED WITH mysql_native_password BY 'imserver';
ALTER USER 'imserver'@'%' IDENTIFIED WITH mysql_native_password BY 'imserver';
GRANT ALL PRIVILEGES ON chatapp_im.* TO 'imserver'@'%';
FLUSH PRIVILEGES;"
```

**③ Django**

```bash
cd chatapp && python manage.py migrate --noinput
nohup python manage.py runserver 127.0.0.1:8000 --noreload >/tmp/e2e-django.log 2>&1 &
curl -sf http://127.0.0.1:8000/api/v1/readyz && echo ready    # 等到这句再往下
```

可选:要「系统通知」灰条(评论 / 配对通知的发送方)时跑一次 `python manage.py im_setup_system_account`(幂等)。

**④ Celery worker —— `-Q` 四队列缺一不可**

```bash
nohup celery -A config worker -l info -Q critical,default,notify,bulk \
      --concurrency=2 >/tmp/e2e-celery.log 2>&1 &
grep -A6 '\[queues\]' /tmp/e2e-celery.log    # 验收:四行 .> bulk / critical / default / notify
```

不带 `-Q` 会怎样、为什么「worker 看着活着却什么都不做」,判据与症状见 §1,这里不重复。
本节的验收动作只有两条:**启动日志 `[queues]` 段四行**,以及
`redis-cli -n 1 llen <队列名>` 在操作后落回 0。

**⑤ imserver 容器(WS :9100 / HTTP :9101)**

```bash
docker rm -f e2e-imserver
docker run -d --name e2e-imserver -p 9100:9100 -p 9101:9101 \
  --add-host=host.docker.internal:host-gateway \
  -e IM_LISTEN_WS=0.0.0.0:9100 -e IM_LISTEN_HTTP=0.0.0.0:9101 -e IM_ALLOW_PUBLIC_BIND=1 \
  -e IM_MYSQL_DSN="mysql://imserver:imserver@host.docker.internal:${MYSQL_PORT}/chatapp_im" \
  -e IM_REDIS_URL="redis://host.docker.internal:${REDIS_PORT}/2" \
  -e IM_JWT_SECRET="$IM_SELF_SECRET" -e IM_INTERNAL_SECRET="$IM_SELF_INTERNAL_SECRET" \
  -e IM_ALLOWED_ORIGINS="http://127.0.0.1:4173,http://localhost:4173,http://127.0.0.1:8000" \
  -e IM_MEDIA_PREFIX="http://127.0.0.1:8000/media/chat/" \
  -e IM_MEDIA_SIGN_SECRET="$IM_MEDIA_SIGN_SECRET" -e IM_MEDIA_SIGN_TTL=3600 \
  -e IM_INTERNAL_ALLOW=0.0.0.0/0 \
  -e IM_PUSH_URL="http://host.docker.internal:8000/internal/push/new-message" \
  chatapp-imserver:local
```

- 三个密钥(`IM_JWT_SECRET` / `IM_INTERNAL_SECRET` / `IM_MEDIA_SIGN_SECRET`)必须与 Django 侧**同值**,
  否则 WS 握手 `40101`、内部调用全 403,表现成「连上了但发不出去」。
- `IM_MEDIA_PREFIX` = Django 的 `MEDIA_BASE_URL + /media/chat/`,缺失时容器直接起不来。
- `host.docker.internal` 在 Docker Desktop 上是自带的;纯 Linux 引擎靠 `--add-host` 那一行补上。
- `IM_INTERNAL_ALLOW=0.0.0.0/0` 只在这套一次性本地栈里放开:内部接口的调用方是**宿主机上**的 Django,
  容器视角看不见回环地址。生产是按可信网段收口的,别把这一行抄上去。
- `IM_PUSH_URL` 指回宿主机 Django 的离线推送回调(`/internal/push/new-message`);不配只是收不到离线推送,
  在线收发不受影响。**配了它就必须让宿主侧 `ALLOWED_HOSTS` 含 `host.docker.internal`**(见 5.1):容器发出的 `Host` 头就是这个域名,少这一项 Django 抛 `DisallowedHost` 返 400(DEBUG 下响应体是技术页,约 98KB),症状是 imserver 日志 `push_http_non_2xx status=400` 而在线收发**一切正常** —— 很容易被当成「推送功能没做」。
- 容器启动会先跑自己的 schema 迁移(`IM_SKIP_MIGRATE=1` 可跳过),镜像 `chatapp-imserver:local` 的构建见 `imserver/`。

**⑥ Web:build 一次,再用 preview 跑 Playwright**(cwd = `web/`)

```bash
npm ci
npm run build                                        # 先手动构建,失败看得清
PW_SKIP_BUILD=1 npx playwright test tests/e2e/main-flow.spec.ts --reporter=list
# 4173 落在宿主保留段(报 EACCES)时换端口:
# PLAYWRIGHT_PORT=5000 PW_SKIP_BUILD=1 npx playwright test tests/e2e/main-flow.spec.ts
```

`PW_SKIP_BUILD=1` 让 `webServer` 只起 `vite preview`、不再重复构建;`npm run e2e` 跑的是全量用例。

### 5.3 三个容易再踩的点

1. **`chatapp/db_setup_ci.sql` 权限 600 → mysql 容器起不来**。它被挂进 `/docker-entrypoint-initdb.d/`,
   initdb 阶段以 `mysql` 用户读这个文件;权限不够就是一行 `Permission denied`,随后容器 `exited (1)`,
   compose 只报 `container … exited (1)`,看不出原因(`docker logs <容器>` 才看得到)。`chmod a+r` 即可 ——
   某些检出方式(工单 worktree)下文件不是 644,别怀疑是仓库问题。
2. **别把 `python manage.py im_sync_pairs` 当修法**。它只补「当下这几对」,下一次配对照样不同步,
   现象会原样回来(而且会让人误判成「配对逻辑好了」)。正确自查是 5.2 第 ④ 步那两条:
   `[queues]` 四行 + `llen` 落 0。要修「已经漏掉的关系」用 `python manage.py im_reconcile`
   (双向对账,补缺 + 删多余),两条命令分工见 §2 的表。
3. **`bot` 队列什么时候才需要**:情绪 bot 的任务(`bot.tasks.*`)路由到 `bot` 队列,只有要跑 bot 时
   才在 `-Q` 里带上 `bot`;主流程 e2e 用不到它,多带一个队列只是让 worker 多轮询一次空队列。

### 5.4 已知前置:第 4 步的标题断言、第 5 步的气泡断言

`main-flow` 第 4 步断言聊天页标题是配对昵称(`.chat__title` 期望「小雨」)。在 `origin/main` 上,
会话行要等第一条消息落库才由 imserver 建出来,所以「刚配对就点聊一聊」这一瞬间标题会落成裸 IM 账号
(`u14` 这类),该步会红 —— 修法在 `web/`(PR
[#647](https://github.com/shiliu153/chatapp/pull/647):标题第三档用配对昵称兜底 + 本地 dev/preview 补
`/im` 反代)。该 PR 未合入时,后端这半边全绿也只能跑到第 4 步之前,**这不是后端问题**,别去改 IM 侧或放宽断言。

第 4/5 步的气泡断言**按内容找(`.filter({ hasText })`),不要用 `.last()`**:配对灰条
(`match_notice`)由 Celery 任务 `im.tasks.send_match_notice_one`(一个方向一条)异步补写(IM 副作用只能走 `im/tasks.py`,
是纪律),实测 `chatapp_im.im_message` 的落库顺序是「seq 1 文本 → seq 2 灰条 → seq 3 灰条」——
晚到时 `.last()` 拿到的是灰条,用例会假红。第 5 步顺带钉住灰条确实送达
(`.message-bubble--notice` 期望 2 条),别只放宽成「找得到文本」。

### 5.5 拆栈

```bash
pkill -f 'celery -A config worker'
pkill -f 'manage.py runserver'
docker rm -f e2e-imserver
docker compose -f docker-compose.ci.yml down -v     # -v:连库一起删,下次是干净库
```

`pkill -f` 的模式会连「你正在敲它的那条命令行」一起匹配,写成脚本文件跑更稳;拆完用
`ss -lntp | grep -E ':(8000|9100|9101|18306|16379)\b'` 确认端口真的释放了。

## 6. 出签名包

keystore `C:\Users\you\chatapp-release.jks`,口令在 `app/android/key.properties`;
两个文件都不入库,务必备份。

```bash
cd app && ../flutter/bin/flutter.bat build apk --release --dart-define=API_BASE=https://chat.shiliu153.cn/api/v1 --dart-define=ERROR_REPORTING=true
```

产物 `app/build/app/outputs/flutter-apk/app-release.apk`。`--dart-define=ERROR_REPORTING=true`
**必须带**(否则线上崩溃与白屏不会上报,见 backlog A-4);Web 侧对应 `web/.env.production` 的
`VITE_ERROR_REPORTING=1`。

**装到手机之前先跑一条**(2026-11-24 起):

```bash
python scripts/check_release_apk.py app/build/app/outputs/flutter-apk/app-release.apk
```

十秒内查三件事,退出码 0 才算这个包能装:

1. **权限** —— 包里声明了 `android.permission.INTERNET`。Flutter 模板只在 `debug/`、`profile/`
   的清单里声明它,release 构建不合并;缺了整包没网(现象=登录页「网络不给力」而服务端 0 请求),
   1.0.1–1.0.14 全部踩过,详见 [`docs/pitfalls/android-emulator.md`](../pitfalls/android-emulator.md);
2. **内嵌 `API_BASE`** —— 解包 `lib/<abi>/libapp.so` 扫字符串,要求生产基址
   `https://chat.shiliu153.cn/api/v1` 在、且没有 `127.0.0.1` / `10.0.2.2` / 任何裸 IP
   (裸跑 `flutter build apk` 会落回 `http://127.0.0.1:8000/api/v1`);
3. **版本号** —— `versionName` 等于 `app/pubspec.yaml` 的版本名。

它从 `ANDROID_HOME` / `ANDROID_SDK_ROOT` / 常见安装位置 / `PATH` 找 `aapt2`(WSL 里能找到 Windows
那份),也可以 `--aapt2 <路径>` 显式指定;**缺 `aapt2` 时退出码 2 并明说跳过了哪两项**,不会静默通过。

仓库侧另有一条门禁 `contract-app-manifest-internet`(`python scripts/check_app_manifest.py`,
随 `scripts/verify.sh contract` 跑):`main/AndroidManifest.xml` 里缺 `INTERNET` 即红,
`debug/` 与 `profile/` 里有声明也不算数 —— 那两份只服务热重载。门禁只能读**仓库**,
上面这条脚本读的是**装到手机上的那个包**,两者互补。

**升版本号 = 三处版本号 + tag + Release 三件事同时做**,清单与命令见
[`docs/ops/release.md`](../ops/release.md)(发版记录 owner 是
[`docs/releases.yml`](../releases.yml))。

## 7. 服务器

`ssh root@<SERVER_IP>`(免密);部署形态与更新流程见
[`docs/ops/runbook.md`](../ops/runbook.md) §10「部署形态与更新流程」。
服务器私有的运维手册(面板口令/路径/端口)不入库,本地保留。
