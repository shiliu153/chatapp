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
> `bulk` 三个队列(例如 `im.tasks.pair_add` → `critical`),而 worker 不带 `-Q` 时**只订阅 `default`**。
> 症状很好认:配对、评论通知这类任务静静躺在 Redis 里没人消费,登录/验证码那些「没有路由」的任务
> 却照常跑 —— 于是 worker 看着活着,但 `chatapp_im.im_pair` 没有新行、发消息报 `40302`(网页端
> 「发送失败,请重试」)。2026-12-08 在本地全栈 e2e 上就是这么卡住的;
> 启动后看日志的 `[queues]` 段有没有四行,是最快的自查(生产侧同一口径见
> [runbook §10](../ops/runbook.md))。

> 开发期 `SMS_DEV_MODE=1`,验证码固定 `123456`,不接短信服务商;`AUTO_APPROVE=1` 时上传照片自动过审。
> 生产环境二者必须关闭,准入由 `accounts.PhoneAllowlist`(运营入口 `/ops/allowlist/`)收口。

## 2. 后端日常命令(cwd = `chatapp/`)

```bash
python manage.py test              # 全量(前置:Redis 在跑,见下)
python manage.py test accounts     # 单 app
python manage.py runserver         # 开发服务器 :8000
python manage.py makemigrations && python manage.py migrate
python manage.py im_send --from u2 --to u3 --text "你好"   # 手测:代发消息(--notice 发灰条;需先有配对)
python manage.py im_sync_pairs --dry-run                  # 回填现有配对到 imserver(H4 上线必跑)
python manage.py dev_reset_pair --a u8 --b u9              # 手测:清滑卡/配对重演(不清聊天记录)
python manage.py seed_fake_users --count 20                # 造数(幂等;直调 IM 同步,不必等 worker)
python manage.py refresh_shuffle_keys [--dry-run]          # 轮换候选池随机键(建议每天低峰)
python manage.py media_bytes_backfill [--dry-run]          # 回填照片/动态图字节数(M7 上线必跑)
python manage.py media_cleanup [--apply]                   # 清资料图/广场图孤儿文件(默认 dry-run)
python manage.py voice_transcode_cleanup [--apply]         # 清语音转码残骸:24h 前的 tmp/voice 文件与 pending 行(默认 dry-run)
python manage.py media_disk_report [--fail-over]           # 媒体磁盘报表;超告警线退出码 1
python manage.py perf_tokens --count 50 --out ../perf/results/headers.jsonl  # 压测:签多账号令牌(写场景用;文件含活令牌,跑完删)
python manage.py allowlist_seed_import [--dry-run]         # 把 .env 的准入名单种子导进库(幂等;不重新启用已停用的号)
```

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
npm run test:run     # 单元/组件测试(vitest)
npm run test:coverage # 带覆盖率门槛(70/60/70/70)
npm run e2e          # 端到端(Playwright;自建 build + preview)
npm run type-check && npm run lint   # 必须零错误 / 零告警
npm run build        # 产物 web/dist
```

## 5. 出签名包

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

## 6. 服务器

`ssh root@<SERVER_IP>`(免密);部署形态与更新流程见
[`docs/ops/runbook.md`](../ops/runbook.md) §10「部署形态与更新流程」。
服务器私有的运维手册(面板口令/路径/端口)不入库,本地保留。
