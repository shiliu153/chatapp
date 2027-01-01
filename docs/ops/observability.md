---
状态: 生效中
复核: 每次改告警 / 看板时
---

# 可观测性:指标、看板与告警

> 目标:回答「系统现在好不好」——不靠登录服务器 `curl readyz`,而是看板 + 推送告警。
> 配套:[runbook.md](runbook.md)(告警处置)、[stress-test-2026-11-01.md](../reports/stress-test-2026-11-01.md)(容量基线)。

## 1. 架构

**2026-12-30 起:观测核心栈在 4C8G(`47.120.53.113`),采集端与告警发信留在 2C2G。**

| 机器 | 跑什么 | 为什么在这一台 |
|---|---|---|
| **2C2G 生产机** | 容器:`node-exporter` :9105 / `mysqld-exporter` :9104 / `redis-exporter` :9121(`docker-compose.agents.yml`)、`promtail`(`--profile logs`,已常驻);systemd:`chatapp-celery-exporter` :9808、`chatapp-alert-relay` :9099 | 要读本机 `/proc`、本机 MySQL/Redis、本机日志;告警发信要读写 `/opt/notify` 与 notify 去重状态库 |
| **4C8G** | 容器:`prometheus` :9090 / `grafana` :3000 / `alertmanager` :9093 / `loki` :3100(`docker-compose.yml`) | 内存/CPU 宽裕(迁移时 available ≈3.4GB),把 TSDB、看板与 Web 界面从 2G 机器搬走 |

跨机只走一条 **SSH 隧道**`chatapp-monitoring-tunnel.service`(4C8G → 2C2G 的受限账号 `monitoring-tunnel`):

```
2C2G 采集端/应用                           4C8G 观测核心栈
gunicorn :8000 /metrics ─┐                Prometheus :9090 ──> Grafana :3000(仅回环)
imserver :9101 /metrics ──┤                   │
node_exporter :9105 ──────┤                   ├─> Alertmanager :9093
mysqld_exporter :9104 ────┤   SSH 隧道        │        │ POST /alert
redis_exporter :9121 ─────┤   -L 同端口映射   │        ▼
celery_exporter :9808 ────┤   127.0.0.1:9099 ─┘  2C2G alert-relay :9099
alert-relay :9099 ────────┘                          │
promtail(2C2G) ────────────(-R 13100)───────────> 4C8G Loki :3100
```

- 隧道把 2C2G 的 7 个回环端口 **原样映射到 4C8G 的同端口**:`8000`(api)、`9101`(im)、`9105`(node)、`9808`(celery)、`9104`(mysql)、`9121`(redis)、`9099`(alert-relay)。所以 `prometheus.yml` 的 target、`alertmanager.yml` 的 webhook、看板与告警规则里的 `instance` 标签**与迁移前完全一致**。
- 2C2G 的 `monitoring-tunnel` 账号不能登录 shell;公钥限制为 `from="47.120.53.113",command="/bin/false",restrict,port-forwarding,permitopen=...`,并允许 `permitlisten="127.0.0.1:13100"`(promtail → Loki)与 `permitlisten="127.0.0.1:13090"`(OPS 后端读 Prometheus)。部署与验证见 §2.5。
- 反向转发:`127.0.0.1:13100`(2C2G 回环)→ 4C8G Loki:3100,`127.0.0.1:13090`(2C2G 回环)→ 4C8G Prometheus:9090;后者供站点 `/ops/monitoring/` 页面服务端查询。两个端口都只绑 2C2G 回环。
- 不新开公网端口:Prometheus/Grafana/Alertmanager/Loki 仍只绑回环;日常看系统监控和日志用 OPS 端 `/ops/monitoring/`、`/ops/run-logs/`(见 §6),Grafana 隧道只在临时排查时使用(见 §2)。
- 抓取全部走 127.0.0.1,不经过 nginx;`/metrics` 在 nginx 上被显式 `return 404`。
- Django 的 `/metrics` 需要 `METRICS_TOKEN`(nginx 反代后 `REMOTE_ADDR` 恒为 127.0.0.1,回环判断挡不住公网);imserver 的 `/metrics` 与 `/internal/*` 同为只认回环。
- **api job 单独用 20s 抓取间隔 / 20s 超时**(2C2G 换页/定时任务高峰时 `/metrics` 渲染 4–12s,默认 10s 超时会周期性误判 `up=0` 并误发 `ApiDown` 邮件;迁移前 14:31/15:01 已有同样抖动)。其余 job 仍 15s/10s。
- 告警通道未变(2026-11-05 起不再接群机器人):`Alertmanager(4C8G) → 隧道 127.0.0.1:9099 → 2C2G alert_relay.py(systemd) → /opt/notify/bin/notify → 邮件`。因为发信要读 `/opt/notify`、`/etc/notify/alerts.ini` 与 notify 去重状态库,relay 不搬;celery-exporter 同理(连本机 Redis broker)。
- 资源(2026-12-30 迁移+日志启用读数):2C2G 采集端 3 个 exporter 容器实测约 33MB(上限 88MB)+ celery-exporter ~23MB + alert-relay ~3MB + Promtail 实测 ~20-38MB(上限 64MB);4C8G 核心栈 Prometheus ~39-56MB/160MB、Grafana ~57-89MB/192MB、Alertmanager ~14-24MB/64MB、Loki 实测 ~70-165MB(上限 384MB;128m 与 256m 都曾逼近上限,容量按实测留足)。迁移前 2C2G 6 个容器实测约 140MB,迁走核心栈释放约 90MB 实际内存 / 256MB 容器上限。2G 机器经不起任何一项偷偷膨胀,所以**实测涨到上限一半以上就去 runbook §3 找它**。

## 2. 部署与验证(2026-12-30 双机版)

**4C8G 核心栈(`/www/server/observability`)**:

```bash
# 1) 从仓库 deploy/observability 拷:docker-compose.yml / prometheus.yml / alerts.yml /
#    alertmanager.yml / loki.yml / grafana/;metrics_token 与 2C2G 的
#    /www/server/observability/metrics_token 是同一个文件(48 字节,不进仓库)
mkdir -p /www/server/observability
install -m 600 /path/to/metrics_token /www/server/observability/metrics_token
chown 65534:65534 /www/server/observability/metrics_token
chmod -R a+rX /www/server/observability/grafana   # 否则 Grafana 读不到 provisioning
# 2) 拉起(4C8G 的 Docker 已配 registry-mirrors,直接拉官方镜像;无 mirror 的机器再
#    用 cp docker-compose.mirror.yml docker-compose.override.yml)
cd /www/server/observability && docker compose --profile logs up -d
```

**2C2G 采集端(`/www/server/observability`)**:

```bash
# .env:REDIS_ADDR 含 Redis 口令(权限 600,不进仓库;口令来源 /root/.chatapp/redis-password,
# 见 runbook §10.4)。compose 会自动加载本目录 .env。
#   REDIS_ADDR=redis://:<password>@127.0.0.1:6379
cd /www/server/observability
docker compose -f docker-compose.agents.yml -f docker-compose.agents.mirror.yml --profile logs up -d
# chatapp-alert-relay / chatapp-celery-exporter 仍是本机 systemd(见 §2.1 / §2.2)
```

**2C2G 侧生成/配置 `METRICS_TOKEN`**(生产必须;不配则 `/metrics` 只对回环开放):

```bash
# Token 原本就在 2C2G 的 chatapp/.env 里;新增或轮换时:
TOKEN=$(openssl rand -hex 24)
echo "METRICS_TOKEN=$TOKEN" >> /www/wwwroot/chatapp/chatapp/.env
/www/server/panel/pyenv/bin/supervisorctl -c /etc/supervisor/supervisord.conf \
  restart "chatapp-web:*" "chatapp-celery:*"      # 让 METRICS_TOKEN 生效
printf '%s' "$TOKEN" > /www/server/observability/metrics_token
chown 65534:65534 /www/server/observability/metrics_token && chmod 640 /www/server/observability/metrics_token
# 然后把同一份 metrics_token 同步到 4C8G 的同名文件(不要换行,Prometheus 会原样当 token)
```

**验证(4C8G 上)**:

```bash
curl -s http://127.0.0.1:9090/api/v1/targets | python3 -m json.tool | grep health   # 6 个 target 全 up
curl -s http://127.0.0.1:3000/api/health                                            # database ok
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:9093/-/ready              # 200
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:3100/ready                # 200(Loki)
```

**2C2G 本机应用 `/metrics` 自检**(仍需 `METRICS_TOKEN`,与迁移前一样):

```bash
curl -s -H "X-Metrics-Token: $(cat /www/server/observability/metrics_token)" \
  http://127.0.0.1:8000/metrics | head -5
curl -s http://127.0.0.1:9101/metrics | head -5
curl -s -o /dev/null -w '%{http_code}\n' https://<DOMAIN>/metrics   # 期望 404
```

Grafana 只监听回环,看板用 SSH 隧道到 **4C8G**:

```bash
ssh -N -L 18080:127.0.0.1:3000 root@47.120.53.113   # 浏览器打开 http://127.0.0.1:18080
```

本机 Windows 的 3000 可能落在 Hyper-V 保留端口段(`netsh interface ipv4 show excludedportrange protocol=tcp` 可查),不能绑定时换 18080 这类端口即可。日志看板:`http://127.0.0.1:18080/d/chatapp-logs`(见 §6)。
首次登录 `admin/admin`,登录后请立即改密码;数据源与看板由 `grafana/provisioning` 自动加载。
迁移时 `observability_grafana_data` 数据卷从 2C2G 原样拷贝,原有管理员口令与看板数据保留。

**日常看监控和日志不需要本机隧道**:登录站点 OPS 端即可访问原生页面
`/ops/monitoring/`(系统监控,Prometheus 指标与 SVG 趋势图)与 `/ops/run-logs/`(运行日志,支持来源/级别/状态/耗时/`request_id`/关键词筛选)。
页面由 2C2G 的 Django 服务端经回环反向隧道直接读 Prometheus(:13090)与 Loki(:13100),浏览器不直连监控端口;访问控制沿用 `@staff_required`(与其它 `/ops/` 页面一致)。

**4C8G 主机上的 Docker 镜像出口**:4C8G 的 `/etc/docker/daemon.json` 已配
`registry-mirrors`(daocloud / 1ms),所以 `docker compose` 直接写官方镜像名即可;2C2G
没有配 mirror,采集端用 `docker-compose.agents.mirror.yml`。

**上线时踩到的坑(历史,均已修在仓库里)**:

1. `/metrics` 被 `SecurityMiddleware` 301 到 https,Prometheus 跟随重定向后对 8000 做 TLS 握手失败
   → Django 侧加 `SECURE_REDIRECT_EXEMPT = [r"^metrics$"]`(`scrape_config` 不支持自定义 headers)。
2. Prometheus 容器以 `nobody` 读令牌 → `chown 65534:65534 && chmod 640`。
3. Grafana 读不到 provisioning 目录 → `chmod -R a+rX grafana`,否则看板列表为空。

### 2.5 观测隧道 `chatapp-monitoring-tunnel`(4C8G → 2C2G,2026-12-30)

**4C8G(常驻端)**:

```bash
install -d -m 700 /etc/monitoring-tunnel
ssh-keygen -q -t ed25519 -N '' -C 'monitoring-tunnel@4c8g' -f /etc/monitoring-tunnel/id_ed25519
chmod 600 /etc/monitoring-tunnel/id_ed25519
# known_hosts 填 2C2G 的 /etc/ssh/ssh_host_ed25519_key.pub(形如
# "47.116.114.110 ssh-ed25519 AAAA..."),不要靠 TOFU
printf '47.116.114.110 ssh-ed25519 AAAA...\n' > /etc/monitoring-tunnel/known_hosts
chmod 600 /etc/monitoring-tunnel/known_hosts
install -m 644 deploy/observability/monitoring-tunnel.service \
  /etc/systemd/system/chatapp-monitoring-tunnel.service
systemctl daemon-reload && systemctl enable --now chatapp-monitoring-tunnel
```

**2C2G(只允许转发的账号)**:

```bash
useradd --system --create-home --home-dir /var/lib/monitoring-tunnel \
  --shell /usr/sbin/nologin monitoring-tunnel
install -d -m 700 -o monitoring-tunnel -g monitoring-tunnel /var/lib/monitoring-tunnel/.ssh
cat > /var/lib/monitoring-tunnel/.ssh/authorized_keys <<'EOF'
from="47.120.53.113",command="/bin/false",restrict,port-forwarding,permitopen="127.0.0.1:8000",permitopen="127.0.0.1:9101",permitopen="127.0.0.1:9105",permitopen="127.0.0.1:9808",permitopen="127.0.0.1:9104",permitopen="127.0.0.1:9121",permitopen="127.0.0.1:9099",permitlisten="127.0.0.1:13100",permitlisten="127.0.0.1:13090" ssh-ed25519 <4C8G 的公钥> monitoring-tunnel@4c8g
EOF
chown -R monitoring-tunnel:monitoring-tunnel /var/lib/monitoring-tunnel/.ssh
chmod 600 /var/lib/monitoring-tunnel/.ssh/authorized_keys
```

**验证**:

```bash
# 4C8G
systemctl is-active chatapp-monitoring-tunnel
ss -ltn | grep -E ':(8000|9101|9105|9808|9104|9121|9099) '   # 都是 127.0.0.1 监听
for u in 9101/metrics 9105/metrics 9104/metrics 9121/metrics 9808/metrics 9099/healthz; do
  curl -s -o /dev/null -w "$u %{http_code}\n" http://127.0.0.1:$u        # 全 200
done
# 2C2G(反向转发:13100 给 promtail→Loki,13090 给 OPS 后端→Prometheus)
ss -ltn | grep -E ':(13090|13100) '
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:13090/-/ready   # 期望 200
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:13100/ready     # 期望 200
```

- 7 个 `-L` 目标端口必须与 2C2G 上实际在跑的服务一致;`ExitOnForwardFailure=yes` 让任一转发失败的 ssh 直接退出、由 systemd 拉起,`journalctl -u chatapp-monitoring-tunnel` 能看到原因。
- `-R 127.0.0.1:13100:127.0.0.1:3100` 是给 logs profile 的:2C2G 的 promtail 往 `127.0.0.1:13100` 推,流量到 4C8G 的 Loki:3100(2026-12-30 起常驻)。
- `-R 127.0.0.1:13090:127.0.0.1:9090` 供 2C2G 的 Django OPS 页面(`/ops/monitoring/`)读取 Prometheus;2C2G 的 `monitoring-tunnel` 公钥里必须同时有 `permitlisten="127.0.0.1:13090"`,否则 `ExitOnForwardFailure=yes` 会让隧道启动失败。
- 公钥限制:`from="47.120.53.113"`(只允许 4C8G 公网 IP)、`restrict` + `port-forwarding`(只留端口转发)、`permitopen` 白名单 + `command="/bin/false"` + nologin(不能开 shell);实测 `ssh ... monitoring-tunnel@2C2G id` 被拒。
- 别在 4C8G 上起同端口的本地服务(8000/9101/9105/9808/9104/9121/9099 均为隧道占用)。

### 2.1 告警邮件通道(2026-11-05,E-4 ①)

2026-12-30 起 Alertmanager 在 4C8G,alert-relay 与 notify 配置留在 2C2G:下面 1)/2) 在
2C2G 上执行,3) 在 4C8G 上执行。

告警不再走群机器人,复用每天 22:00 服务器日报那条邮件链路(主题按 [mail.md](mail.md) 的
`[chatapp·告警] 对象 — 结论` 规范)。要装三样东西:

```bash
# 1) 告警专用 notify 配置(与日报/会话共用发信账号/配额/去重库,只是主题前缀不同)
#    先把模板里的 <收件邮箱>/<发信地址> 换成其它几份的值。四份配置的分工与仓库模板见
#    docs/ops/mail.md §4:notify-alerts.ini.tmpl / notify-daily.ini.tmpl / notify-session.ini.tmpl
install -m 600 deploy/observability/notify-alerts.ini.tmpl /etc/notify/alerts.ini

# 2) 中转脚本 + systemd 单元(不再用容器,理由见文件头注释)
install -m 755 deploy/observability/alert_relay.py /www/server/observability/alert_relay.py
install -m 644 deploy/observability/alert-relay.service /etc/systemd/system/chatapp-alert-relay.service
systemctl daemon-reload && systemctl enable --now chatapp-alert-relay
systemctl status chatapp-alert-relay --no-pager    # 期望 active (running)

# 3) 告警配置改指新 receiver 后在 4C8G 重启 Alertmanager(2C2G 上已不再跑它)
ssh root@47.120.53.113 'cd /www/server/observability && docker compose restart alertmanager'
```

验证(不制造真实宕机)——往 Alertmanager 打一条合成告警,几十秒内应收到邮件:

```bash
# 在 4C8G 上打合成告警:
curl -s -XPOST 127.0.0.1:9093/api/v2/alerts -H 'Content-Type: application/json' -d '[{
  "labels": {"alertname": "SyntheticProbe", "severity": "warning"},
  "annotations": {"summary": "链路自检", "description": "来自 runbook 的合成告警"}}]'
# 在 2C2G 上确认 relay / notify 的记录:
journalctl -u chatapp-alert-relay -n 20 --no-pager   # 或 tail /www/wwwlogs/alert-relay.log
/opt/notify/bin/notify log -n 5                      # notify 自己的发送记录
```

要点与边界:

- **去重与限流归 notify**:`--dedup-key` = Alertmanager 的 `groupKey + status`,同一组告警触发只发
  一封、恢复再发一封;`--dedup-window 60` 分钟兜住「同组反复进出」。配额是四份配置共用的
  **5 封/分钟、200 封/天**(仓库侧权威值是 `deploy/observability/notify-alerts.ini.tmpl` /
  `notify-daily.ini.tmpl` / `notify-session.ini.tmpl` 三份的 `[limits]`;线上
  `/etc/notify/alerts.ini`、`/etc/notify/daily.ini`、`/root/.config/notify/config.ini` 的
  `[limits]` 与 `[state] path` 必须逐字一致,它们共用同一个 state.db 计数),
  告警风暴仍会撞上限(那时优先级判断交给人,不要调大配额掩盖问题)。
  再往上是**服务商**的天花板:阿里云邮件推送每个主账户初始日额度 2000 封,其中**每天最多免费发
  200 封**,超出按量计费(约 0.01 元/封);控制台不能设「每日上限」,只能设信誉等级上限防超额消费。
- **发信失败返回 500**,Alertmanager 按自己的指数退避重试;不要在这个脚本里再写一套重试。
- **邮件不等于手机推送**:邮件到手机最坏延迟取决于邮箱客户端;这是「不接群机器人」的既定代价。
- 探针(`probe-readyz.sh`)走同一条邮件链路,见 §2.2。

### 2.2 三个 exporter 与探针 30s(2026-11-05,E-4 ②④)

```bash
# 1) MySQL:用应用账号跑(exporter 只读)。口令文件 640 且属组 65534,容器内以 nobody 读。
cd /www/server/observability
U=$(grep '^DB_USER=' /www/wwwroot/chatapp/chatapp/.env | cut -d= -f2)
P=$(grep '^DB_PASSWORD=' /www/wwwroot/chatapp/chatapp/.env | cut -d= -f2)
printf '[client]\nuser=%s\npassword=%s\nhost=127.0.0.1\nport=3306\n' "$U" "$P" > mysqld_exporter.cnf
chown root:65534 mysqld_exporter.cnf && chmod 640 mysqld_exporter.cnf

# 2) 两个容器 exporter(2C2G 采集端;2026-12-30 起用 agents compose + mirror 覆盖)
docker compose -f docker-compose.agents.yml -f docker-compose.agents.mirror.yml \
  up -d mysqld-exporter redis-exporter

# 3) Celery exporter 走 PyPI 包 + systemd(镜像拉不动,原因见文件头)
python3.11 -m venv /opt/celery-exporter-venv
/opt/celery-exporter-venv/bin/pip install prometheus-exporter-celery "redis>=6.1.0" packaging
install -m 644 deploy/observability/celery_exporter_run.py /www/server/observability/
install -m 644 deploy/observability/celery-exporter.service /etc/systemd/system/chatapp-celery-exporter.service
systemctl daemon-reload && systemctl enable --now chatapp-celery-exporter

# 4) Celery 事件开关:settings.py 里 CELERY_WORKER_SEND_TASK_EVENTS=True 之后必须重启 worker,
#    否则 exporter 只能给出队列长度,任务级指标全空。
supervisorctl -c /etc/supervisor/supervisord.conf restart "chatapp-celery:*"

# 5) 探针改 30s 粒度 + 邮件通知
install -m 755 imserver/deploy/probe-readyz.sh /www/server/imserver/probe-readyz.sh
# 宝塔计划任务仍是「每分钟」调用;脚本内部先查所有目标、失败隔 30s 再复测一次,
# 因此单次故障 30~35 秒内就能发信。目标清单默认 imserver readyz + Django health。
```

坑与注意事项:

1. **celery-exporter 没有 Docker 版本可选**:`danihodovic/celery-exporter` 不在 daocloud 的
   公共镜像白名单(`this image is not in the allowlist`),直连 Docker Hub 实测 ~18KB/s。
   改走 PyPI(阿里云镜像)+ systemd;它本身只是个 Flask + waitress 进程,行为一致。
2. **两个 Python 依赖坑**:包元数据写着 `redis<6`,但 celery 5.6 的 kombu 要求
   `redis-py>=6.1`(否则启动即 `VersionMismatch`);另外它没把 `packaging` 写进依赖。
   所以安装命令必须显式带上这两项(见上面第 3 步)。
3. **mysqld_exporter 用应用账号**:没有 `PROCESS` / `REPLICATION CLIENT`,所以关掉了
   `slave_status` 与 `info_schema.processlist` 两个 scraper(否则每次抓取都刷「Access denied」)。
   要开就得建监控账号并授权:`GRANT PROCESS, REPLICATION CLIENT ON *.* TO ...`。
4. 口令文件读不到时 exporter 报 `Error parsing host config ... permission denied` ——
   不是口令错,是权限(容器内 nobody 要能读,`chown root:65534` + `640`)。
5. **celery 的队列长度标签是 `queue_name`**,不是 `queue`(我们自己在 Django 侧抓的
   `celery_queue_depth` 用的是 `queue`)。写告警/看板时别混。
6. **探针请求必须带 `X-Forwarded-Proto: https`**:Django 配了 `SECURE_SSL_REDIRECT`,
   直连 `127.0.0.1:8000` 的 http 请求会被 **301**,探针会把「301」当成不健康(踩过一次)。

### 2.3 gunicorn 多 worker 的指标口径(2026-11-05 复查补的既有缺陷)

现网 gunicorn 是 `-w 2 --threads 4`。`prometheus_client` 的计数器默认**进程内**,
所以每个 worker 各记一份,而 Prometheus 每次抓取只落在其中一个 worker 上 ——
实测打 20 次 `/api/v1/health` 后,两个 worker 分别记到 **10 / 12**,抓取结果在两者之间跳,
`rate()` 还会把「另一个 worker 的数更小」当成计数器重置。业务指标更严重:一半事件根本抓不到。

修法是官方方案(已随 E-4 落地):

```bash
# 1) .env 里开多进程目录(tmpfs,不占磁盘)
echo 'PROMETHEUS_MULTIPROC_DIR=/dev/shm/chatapp-prometheus' >> /www/wwwroot/chatapp/chatapp/.env

# 2) supervisor 的 gunicorn 命令加 -c gunicorn.conf.py(仓库内 chatapp/gunicorn.conf.py)
#    宝塔:面板「进程守护」里改命令,或直接改两处配置文件后 reload:
#    /www/server/panel/plugin/supervisor/profile/chatapp-web.ini
#    /www/server/panel/plugin/supervisor/config.json   (面板 UI 读这份,两份要一起改)
#    command=/www/wwwroot/chatapp-venv/bin/gunicorn config.wsgi:application \
#            -c gunicorn.conf.py -b 127.0.0.1:8000 -w 2 --threads 4 --timeout 120

# 3) 重启后验证:连续打 N 次接口,再连抓两次 /metrics,计数应该一次到位、不再跳
```

- `chatapp/gunicorn.conf.py` 干两件生命周期的事:master 启动前清空残留的 `*.db`
  (被 `kill -9` 过的 worker 会留下文件,不清就一直参与合计),worker 退出时
  `mark_process_dead` 删掉自己的文件。
- 命令行里的 `-b / -w / --threads` 优先级高于配置文件,不会被覆盖。
- 合并失败(目录被删/权限变化)时 `render()` 会**退回本进程视图**并记一次
  `cache_errors_total{name="metrics_multiprocess"}` —— 抓取宁可少几个数,也不能返回 500。
- ⚠️ **重启后 `/dev/shm/chatapp-prometheus` 会被清空**(2026-12-17 事故):`PROMETHEUS_MULTIPROC_DIR`
  指向 tmpfs,而 `gunicorn.conf.py::on_starting` 在 master 里执行、早于 worker 里 Django 的
  `load_dotenv`,读不到 `.env` 里的变量 → 目录一直没人建 → worker 导入 `config.metrics` 时
  `prometheus_client` 往目录建 `*.db` 直接 `FileNotFoundError` → gunicorn 报
  `Worker failed to boot`,supervisor 反复拉起失败(`chatapp-web` / `chatapp-celery` 都起不来)。
  **已修**:`config.metrics._ensure_multiproc_dir()` 在 `import prometheus_client` 之前补建目录
  (建不出来/不可写就摘掉环境变量退回单进程);`on_starting` 自己读 `.env`,并只清理**已死进程**的
  `*.db`(Celery 也共用该目录,不能无脑全删)。回归用例见 `config.tests.MetricsRenderTests`
  与 `GunicornConfTests`。

### 2.4 镜像钉 digest 后拉不到(manifest unknown,2026-11-16)

第五轮 L-3 把观测栈的镜像钉成了「版本 tag + 多架构 index digest」(理由见
[deploy/README.md](../../deploy/README.md) §12.1)。代价是钉 digest 之后多了一种**硬失败形态**:
钉住的那个 digest 一旦在镜像站侧拿不到,`pull` 就直接失败 —— 和网络、令牌、`docker login` 都无关,
**先看这一节,别按「拉不动 = 网络问题」排查**。

**现象**(`docker compose pull` 或 `docker compose up -d` 直接报错退出):

```
manifest unknown
no matching manifest for linux/amd64 in the manifest list entries
```

**原因**,两种,处置方向相反:

1. **digest 在镜像站侧已不提供** —— 镜像站换了重推策略、回收了旧 manifest,或者它自己重推过
   同一个 tag。此时 tag 还是那个 tag,digest 已经不是原来那个了;
2. **钉住的其实是平台子 manifest** —— 抄的是 `Manifests:` 列表里 `linux/amd64` 那一行的
   digest,不是顶部的 `Digest:`(index digest),所以 manifest list 里找不到本机架构那一份。

**处置**:重取 index digest → **两处一起改** → 再 pull。

```bash
# 1) 取 Digest: 那一行(index digest)。不要抄 Manifests: 下面的平台子 digest
docker buildx imagetools inspect prom/prometheus:v2.55.1
#    Digest:    sha256:2659f4...        ← 要的是这一行
#    Manifests: ... Platform: linux/amd64   ← 这些是子 manifest,钉它们会「no matching manifest」

# 2) 同改两处(只换 digest,不动版本 tag):
#    deploy/observability/docker-compose.yml          4C8G 核心栈(官方源镜像)
#    deploy/observability/docker-compose.mirror.yml   4C8G 核心栈镜像站覆盖
#    (2C2G 采集端另有 docker-compose.agents.yml / docker-compose.agents.mirror.yml,
#     改采集端镜像时这两份同样一起改)
#    漏改 mirror 时 override 会把钉住的引用盖回旧 digest,照样拉不到。

# 3) 重新 pull,只重建受影响的那个容器(观测栈全部 host 网络,不必整栈重启)
docker compose pull prometheus && docker compose up -d --no-deps prometheus
```

**一条口径**:官方源与 `docker.m.daocloud.io` 给出的 index digest **应当一致** —— 镜像站是纯代理,
digest 由上游决定。两边不一致说明**这个镜像是镜像站自己重推的**:优先换回官方源,而不是把镜像站
的 digest 钉上去(钉了以后换机器/换镜像站还得再改一次,而且内容已经不是上游那份)。

实测(2026-11-16,本机 amd64,`prom/prometheus:v2.55.1` 两边一致):

```
$ docker buildx imagetools inspect prom/prometheus:v2.55.1 | head -3
Name:      docker.io/prom/prometheus:v2.55.1
MediaType: application/vnd.docker.distribution.manifest.list.v2+json
Digest:    sha256:2659f4c2ebb718e7695cb9b25ffa7d6be64db013daba13e05c875451cf51b0d3

$ docker buildx imagetools inspect docker.m.daocloud.io/prom/prometheus:v2.55.1 | head -3
Name:      docker.m.daocloud.io/prom/prometheus:v2.55.1
MediaType: application/vnd.docker.distribution.manifest.list.v2+json
Digest:    sha256:2659f4c2ebb718e7695cb9b25ffa7d6be64db013daba13e05c875451cf51b0d3
```

- 改完必须让 `docker-compose.yml` 与 `docker-compose.mirror.yml`、以及
  `docker-compose.agents.yml` 与 `docker-compose.agents.mirror.yml` 的 digest **各自完全一致**,
  否则「有没有 override」会决定拉哪一份内容,排查时看起来像灵异事件;
- 镜像站两边都拿不到时,别在 2C2G 机器上边拉边等:在能连 Docker Hub 的机器上
  `docker pull` + `docker save`,再把 tar 搬过去 `docker load`,compose 里继续钉同一个 digest;
- **升级钉住镜像的日常节奏**(什么时候该换版本、compose 与 Dockerfile 的区别、`db-init` 必须与
  `mysql` 同 digest)写在 [deploy/README.md](../../deploy/README.md) §12.1,本节只讲「已经钉住了、
  然后拉不到」怎么办,不重复那套流程;
- 门禁:`deploy/**` 与 `imserver/**` 里任何镜像写成裸 tag(少 `@sha256:`)会被
  `contract-image-pin-gate`(`scripts/check_image_pins.py --check`)判红,它**不联网**、
  只判「有没有写 digest」—— digest 真不真、架构对不对,仍然靠本节的 `imagetools inspect` 与 `pull`。

## 3. 指标清单

| 指标 | 类型 | 含义 / 怎么用 |
|---|---|---|
| `http_requests_total{method,route,status}` | counter | 按**路由模板**聚合(不是真实路径,基数可控);算 QPS 与错误率 |
| `http_request_duration_seconds{method,route}` | histogram | p50/p95/p99;桶 5ms–5s |
| `http_inflight` | gauge | 在途请求;持续 >20 说明 8 个工作位排满 |
| `im_connections` | gauge | 在线 WS 连接数 |
| `im_sends_total{result}` | counter | 发送成功/失败;失败率是 IM 最直接的 SLO |
| `im_call_events_total{event}` | counter | **imserver 语音通话事件**:`invite` / `accept` / `reject` / `cancel` / `answered_elsewhere`(后者按其它被叫设备连接数计)。2026-12-31 新增 |
| `im_call_ended_total{reason}` | counter | **imserver 语音通话结束原因**:`hangup` / `rejected` / `cancelled` / `timeout` / `peer_disconnected` / `blocked`;每通结束按原因计一次。2026-12-31 新增 |
| `im_deadlock_retries_total` | counter | 1213/1205 重试次数;增长说明又出现锁冲突 |
| `im_db_pool_wait_seconds` / `im_db_pool_waits_total` | gauge / counter | 取连接平均等待;DB 瓶颈的早期信号 |
| `celery_queue_depth{queue}` | gauge | 各队列积压;抓取时从 broker 实时读 |
| `client_errors_total{platform}` | counter | **前端上报的未捕获异常**(Web / App);服务端 5xx 看不见白屏与崩溃,这个计数是唯一入口 |
| `logins_total{result}` | counter | 登录成功 / 被拒(白名单、验证码、锁定、运营账号)。**2026-11-05 新增** |
| `swipes_total{action}` | counter | 滑卡 like / pass;按「实际生效的动作」计数,幂等重放不重复算 |
| `matches_total` | counter | 新增配对数(软删除的旧行被复用不算) |
| `im_calls_total{endpoint,result}` | counter | **Django 这一侧**调 imserver 内部 API 的次数与成败。imserver 的 `im_sends_total` 看不到「Django 根本没发出请求」 |
| `cache_hits_total` / `cache_misses_total` / `cache_errors_total{name}` | counter | 候选池缓存命中率,是「加缓存到底有没有用」的唯一证据 |
| `celery_task_{succeeded,failed,retried}_total{name}` / `celery_worker_up` / `celery_queue_length` | counter / gauge | celery-exporter;**空指标**说明 Django 没开 `CELERY_WORKER_SEND_TASK_EVENTS` 或 worker 没重启 |
| `mysql_up` / `mysql_global_status_threads_connected` / `mysql_global_status_queries` / `mysql_global_variables_max_connections` | gauge / counter | mysqld_exporter;连接上限现网 500 |
| `redis_up` / `redis_connected_clients` / `redis_memory_used_bytes` | gauge | redis_exporter |
| `node_*` | — | CPU / 内存 / 磁盘(磁盘告警 >85% 使用) |

> 业务指标一律**不加用户 id / 手机号 / 目标 id**:基数会随用户数线性膨胀。口径固定为
> 「每分钟发生了几次」,人数与留存属于产品分析,不在 Prometheus 里做。

### 3.1 语音通话指标查询(2026-12-31 新增)

`im_call_*` 是 imserver 进程内原子计数(重启归零;标签只有固定枚举,不含用户 id),
`/metrics` 只认回环。本机查看:`curl -s http://127.0.0.1:9101/metrics | grep -E '^im_call_'`;
Prometheus 的 `im` job 已在抓取,无需新增 scrape 配置。常用 PromQL / 看板口径:

- 事件速率(按事件,5 分钟):`sum by (event) (rate(im_call_events_total[5m]))`
- 结束原因分布(近 1 小时):`sum by (reason) (increase(im_call_ended_total[1h]))`
- 接通率估算:`sum(rate(im_call_events_total{event="accept"}[5m])) / sum(rate(im_call_events_total{event="invite"}[5m]))`
- 其它设备接听占比:`sum(rate(im_call_events_total{event="answered_elsewhere"}[5m])) / sum(rate(im_call_events_total{event="accept"}[5m]))`

排障顺序:先看 `im_call_events_total{event="invite"}` 是否增长(邀请被参数/关系/限流
拒绝时只在 WS `error` 帧与客户端日志里,不累加事件数);再看 `im_call_ended_total{reason}`
—— `timeout` 高说明很多邀请无人接,`peer_disconnected` 高说明信令断开(网络或切后台),
`blocked` 是通话中拉黑中断,`hangup` 是正常结束。指标突然归零/跳变时先确认 imserver 是否
刚重启(进程内计数重启即清零)。

## 4. 告警与处置

| 告警 | 阈值 | 先做什么 |
|---|---|---|
| `ApiHighErrorRate` | 5xx >1% 持续 2m | 看 route 标签定位接口 → `request_id` 查日志 |
| `ApiSlowP99` | p99 >500ms 持续 5m | 看「各路由 p99」面板 → MySQL 慢查询 / 连接数 |
| `ApiInflightSaturated` | inflight >20 持续 3m | 是否有慢查询或外部依赖卡住 |
| `ApiDown` | `up{job="api"}=0` 持续 30s | **最急的一条**:`supervisorctl status 'chatapp-web:*'`,supervisor 会拉起,但用户此时看到的是 502 |
| `ImDown` | `up{job="im"}=0` 1m | `curl :9101/internal/readyz`;503=DB/Redis,000=进程 |
| `ImDeadlockRetries` | 10m 内有增长 | 查是否冷启动并发建会话(见 stress 文档 P0-1) |
| `ImSendFailureRate` | >5% 持续 2m | 先看 imserver 日志 `send_failed` 的 error 字段 |
| `ImDbPoolWait` | >50ms 持续 5m | 池打满;查慢 SQL 或调 `IM_DB_POOL` |
| `CeleryQueueBacklog` | notify/bulk 积压 >1000 持续 10m | 先看 worker 是否存活,再看限速是否过低 |
| `CeleryWorkerDown` | 在线 worker <1 持续 5m | `supervisorctl status 'chatapp-celery:*'`;顺带确认事件开关 |
| `CeleryTaskFailures` | 10m 内失败 ≥3 | 按 `name` 定位任务;`im.tasks.*` 失败多半是 imserver 不可达或配对不存在(40302) |
| `MysqlDown` | `mysql_up=0` 持续 1m | `/etc/init.d/mysqld status`、`tail /www/wwwlogs/mysql_watchdog.log` |
| `MysqlConnectionsHigh` | 连接数 >100 持续 5m | 上限 500;先查连接泄漏与慢查询 |
| `RedisDown` | `redis_up=0` 持续 1m | 验证码/限流/缓存/broker 全在 Redis;挂了表现为「收不到码 + 队列不动」 |
| `ExporterDown` | `up{job=~"celery\|mysql\|redis"}=0` 持续 5m | 指标盲区本身也要告警,否则「没告警」会被误读成「没事」 |
| `DiskAlmostFull` | 可用 <15% | `media_cleanup --apply`、`media_disk_report` |
| `MemoryPressure` | 使用 >90% | 2G 机器会触发 OOM Killer;先杀压测/排查泄漏 |

全部告警经 Alertmanager → `alert-relay`(systemd)→ `/opt/notify` → 邮件,见 §2.1。
完整处置顺序见 [runbook.md](runbook.md) §3。


### 前端错误上报(2026-11-03)

白屏、JS 运行时异常、Flutter 崩溃**不会**出现在 `http_requests_total` 里 —— 用户不刷新就没人知道
(审查 N-7)。链路是自建的,零第三方成本:

```
Web: window.onerror / unhandledrejection / Vue errorHandler
App: FlutterError.onError / PlatformDispatcher.onError
        └─→ POST /api/v1/client-errors（匿名可调,120 次/小时/IP）
              ├─→ 单行 JSON 日志 logger=chatapp.client_error,**level=warning**
              │    （request_id / platform / client_route / client_stack / app_version）
              │    **同一 platform+message 60 秒采样**,且**不参与告警**
              └─→ client_errors_total{platform}  ← 告警只看这个
```

- **开关**:Web 构建期 `VITE_ERROR_REPORTING=1`(`web/.env.production` 已开,开发/测试为 `0`);
  App `--dart-define=ERROR_REPORTING=true`。**未开时监听根本不安装**,零开销。
- **查错顺序**:Grafana `client_errors_total` 突增 → 日志看板「前端错误」或 Loki 查 `{job="chatapp", source="app"} | json | logger="chatapp.client_error"`
  按 `client_route` 分组 → 用该条的 `request_id`(或 `client_request_id`)对齐服务端那条请求日志。
- **日志级别是 `warning`,不是 `error`(2026-11-08,R4-E2)**:匿名接口能写 `error` 级日志,
  等于把「日志污染 → 触发告警」的开口直接交给互联网。级别只为在 Loki 里好筛,
  **告警一律不挂在这一行日志上** —— 前端一个渲染循环一秒能刷几十条,接进告警只会制造噪音。
  **若仓库外(服务器上的 `rules/*.yml`)还有按 `level=error` 或 `client_error` 匹配的规则,
  改成 `level=warning`,或者干脆删掉这条规则**;要监控白屏/崩溃,只看下面的指标。
- **日志采样:同一 `platform + message` 60 秒只落一条**(`cache.add` 控制,Redis 挂了则
  fail-open 照常写)。采样**只影响日志**,`client_errors_total{platform}` 仍每次请求都累加 ——
  否则突增告警的数值会随采样率一起失真。查「某个错误到底报了多少次」看指标,不看日志条数。
- **限流与配额**:客户端每页面/进程最多 20 条、同 message 去重;服务端按 IP 120 次/小时
  (`CLIENT_ERROR_RATE`),避免「渲染循环抛异常」把自己打成 DDoS。
- **`client_route` 只含 pathname**(2026-11-08,R4-E3):Web 侧上报前把 `location.search`
  剥掉(`web/src/api/clientErrors.ts`),分享码之类参数不会进日志;App 侧 `route` 由调用方传入,
  **同样只传路由路径、别拼 query**(`ErrorReporter.report(route: ...)`)。


## 5. SLO(先定口径,再谈达标)

| 指标 | 目标 | 口径 |
|---|---|---|
| API 可用性 | 99.5%/月 | 非 5xx 请求占比(排除 4xx 客户端错误) |
| API 延迟 | p99 < 300ms @ 100 并发 | 2C2G 基线下 100 并发 p99 329ms,加缓存后应达标 |
| IM ack | p99 < 200ms @ 稳态 50 msg/s | 2026-10-22 实测 93ms,有余量 |
| IM 发送成功率 | >99.9% | `im_sends_total{result="failed"}` 占比 |

> 这些数字来自 `docs/reports/stress-test-2026-11-01.md` 与 `docs/reports/imserver-throughput.md`,
> 改完缓存/削峰后需要重跑基线并回填(见整改方案 B 轨)。

## 6. 日志(Loki + Promtail,2026-12-30 已启用)

**Loki 在 4C8G(:3100),Promtail 在 2C2G,经监控隧道 `127.0.0.1:13100 → 4C8G:3100` 推送。**
生产把日志切成单行 JSON(`LOG_FORMAT=json` + `LOG_FILE=/www/wwwlogs/chatapp/app.log`),Loki 才能按 `request_id` / `route` / `status` 检索。

采集范围(`deploy/observability/promtail.yml`,刻意**不采**大文件):

| job | 来源 | 说明 |
|---|---|---|
| `chatapp` | `/www/wwwlogs/chatapp/app.log` | Django 应用日志(单行 JSON,`ts` 字段作为 Loki 时间戳) |
| `chatapp-celery` | `supervisor/log/chatapp-celery*.err.log` | Celery 输出(纯文本,行首本地时间转 Asia/Shanghai) |
| `chatapp-nginx` | `/www/wwwlogs/chat.shiliu153.cn.error.log` | nginx 站点错误(行首本地时间转 Asia/Shanghai) |

- **不采 `/www/wwwlogs/*.log`**:那里有 nginx 访问日志(实测 868MB/129MB/47MB 级),全量灌入会打爆 4C8G 磁盘与 Loki 内存;也不采 `chatapp-web.err.log`(与 `app.log` 重复,会双份入库)。
- 位置文件在命名卷 `promtail_positions`(容器内 `/promtail/positions.yaml`),**重建容器不丢位点**,不会从头重读整份日志。
- 首次回灌只接收 Loki 允许时间范围内的历史行;过旧行会被 400 拒绝(位点仍前进、不重试),不影响新日志。

启用/重建(现已常驻):

```bash
# 4C8G(Loki)
cd /www/server/observability && docker compose --profile logs up -d loki
# 2C2G(Promtail)
cd /www/server/observability && docker compose -f docker-compose.agents.yml \
  -f docker-compose.agents.mirror.yml --profile logs up -d promtail
```

资源与保留:Loki 上限 **384MB**(4C8G,实测约 70-165MB;128m/256m 余量都偏小)、Promtail 上限 **64MB**(2C2G,实测约 20-38MB);日志保留 7 天(`loki.yml` 的 `retention_period`)。

验证:

```bash
# 4C8G
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:3100/ready      # 200
curl -s http://127.0.0.1:3100/loki/api/v1/label/job/values               # chatapp / chatapp-celery / chatapp-nginx
curl -s -G http://127.0.0.1:3100/loki/api/v1/query_range \
  --data-urlencode 'query={job="chatapp"}' --data-urlencode 'limit=1' --data-urlencode 'direction=backward'
# 2C2G
docker exec observability-promtail-1 cat /promtail/positions.yaml
```

**可视化 — OPS 端原生页面(日常使用)**:登录站点 OPS 端后打开 `/ops/run-logs/`(运行日志)与 `/ops/monitoring/`(系统监控)。
`/ops/run-logs/` 支持来源(应用 / Celery / Nginx)、时间范围(15m/1h/6h/24h/7d)、级别(ERROR / WARNING / INFO)、HTTP 状态(5xx/4xx/3xx/2xx)、耗时(>500ms / >1s / >2s)、`request_id` 与关键词;默认展示最近 200 条并按时间倒序,顶部为所选时间窗口的概览统计。
`/ops/monitoring/` 移植 Grafana 概览看板的 4 个统计卡与 12 组指标趋势(SVG,无第三方 JS):请求速率、5xx 比例、API p99、在途请求,各路由 p99、IM 在线/发送/死锁重试/DB 池等待、主机 CPU/内存/磁盘、业务漏斗、Celery 任务与队列、缓存命中率与 Django→IM 失败率、MySQL/Redis 连接与 Redis 内存。
数据由 Django 服务端经 2C2G 回环 `127.0.0.1:13090`(Prometheus)与 `127.0.0.1:13100`(Loki)读取;观测栈不可用时页面降级为提示,不返回 500。实现见 `chatapp/ops/monitoring.py`、`chatapp/ops/views.py` 与 `chatapp/ops/templates/ops/{monitoring,run_logs}.html`。

**可视化 — Grafana(临时排查/原看板留存)**:Grafana → 文件夹 `chatapp` → 看板「chatapp 日志（Loki）」(uid `chatapp-logs`,13 个面板):
错误日志/5xx/慢请求/日志总量 4 个统计、日志级别/状态码趋势、慢请求 Top 路由,
以及错误/5xx 日志、慢请求日志、应用日志(顶部 `request_id` 输入框可粘贴错误响应里的 id 查整条链路,默认 `.*` 显示全部)、
前端错误(`client_error`)、Celery 错误/失败、Nginx 错误日志。
访问隧道与地址见 §2(`http://127.0.0.1:18080/d/chatapp-logs`)。

Grafana → Explore → 选 Loki,常用查询:

```logql
{job="chatapp", source="app"} | json | request_id="<从错误响应里拿到的 id>"
{job="chatapp", source="app"} | json | level=~"ERROR|CRITICAL" or status >= 500
{job="chatapp", source="app"} | json | duration_ms > 500
{job="chatapp", source="app"} | json | logger="chatapp.client_error"
{job="chatapp-celery"} |~ "(?i)(ERROR|CRITICAL|Traceback|failed|Exception)"
```

> 请求日志自带 `status` / `route` / `duration_ms`(慢请求自动升 WARNING);
> `sql_count` 只在 `DEBUG=1` 下采集,生产不开。

## 7. 本地开发

```bash
cd chatapp && python manage.py runserver 127.0.0.1:8000
curl -s http://127.0.0.1:8000/metrics | head        # 未配 METRICS_TOKEN 时回环可抓
```

测试覆盖:`config.tests.MetricsTests`(路由模板打标签、令牌、回环 404、抓取自身不计数)、
`config.tests.MetricsRenderTests`(多进程开关、合并失败降级)、
`config.tests.BusinessMetricTests`(登录/滑卡/配对/IM 调用的增量)、
`deploy/observability/test_alert_relay.py`(告警载荷渲染、去重键、HTTP 入口、发信失败收敛;CI 的 contract 轨会跑)。

## 8. 上线记录(2026-11-05,E-4)

| 步骤 | 结果 |
|---|---|
| 代码 | 服务器 `master` `74f920f1` → **`630cd3ba`**(PR #65/#66/#67) |
| 容器 | 6 个:prometheus / alertmanager / grafana / node-exporter / mysqld-exporter / redis-exporter(**新增 2 个**;旧的 alert-relay 容器已删除) |
| systemd | `chatapp-alert-relay`(≈10MB)、`chatapp-celery-exporter`(≈20MB) |
| 抓取 | <!-- num:alert_targets -->6<!-- /num --> 个 target 全 `up`(api / im / node / celery / mysql / redis) |
| 规则 | **<!-- num:alert_rules -->17<!-- /num --> 条**告警加载,`promtool check rules` SUCCESS |
| 看板 | <!-- num:dashboard_panels -->25<!-- /num --> 块(新增业务漏斗、Celery、缓存命中率与 IM 失败率、MySQL/Redis 读数) |
| 告警链路 | 合成告警 `SyntheticProbe` → relay → 邮件到达(relay 日志 `email:directmail ok`);恢复后再发一封 |
| 探针 | 手动跑 `exit=0`(31ms);上线首小时的 301 假故障已修(见 §2.2 第 6 条) |
| 多进程指标 | `.env` 加 `PROMETHEUS_MULTIPROC_DIR` + supervisor 命令加 `-c gunicorn.conf.py`;实测连打 8 次后连续两次抓取同为 10 |
| 资源 | 容器合计 ≈150MB 实测(上限 376MB);systemd 两个服务 ≈30MB;整机 used 1400MB / available 470MB(swap 570MB,压测遗留) |

上线后复查发现并修掉的两个问题(都记在 backlog E-4 的完成note里):**gunicorn 多 worker 指标分裂**、
**探针把 Django 的 301 当不健康**。两条都是「看着绿的,其实不准」,只有真的去对数字才会发现。

## 9. 2026-12-30 观测核心栈迁到 4C8G

- **起因**:2C2G 内存长期紧张(2026-12-29 OOM 后加到 3GB swap,available 常在 300–700MB 波动),把观测核心栈的内存/CPU 大头挪到闲置内存约 3.4GB 的 4C8G。
- **迁走**:Prometheus(`observability-prometheus-1`)、Grafana(`observability-grafana-1`)、Alertmanager(`observability-alertmanager-1`)三个容器,以及数据卷 `observability_prometheus_data`(241MB)、`observability_grafana_data`(15MB)。停 2C2G 旧核心容器后 tar 流直接拷到 4C8G 同名卷,再启动。
- **留下**:2C2G 的 `node-exporter` / `mysqld-exporter` / `redis-exporter`(改为 `docker-compose.agents.yml` + `docker-compose.agents.mirror.yml`,Redis 口令移到同目录 `.env` 权限 600)、`chatapp-celery-exporter`、`chatapp-alert-relay`;`promtail` 也在 2C2G(2026-12-30 日志栈启用,见 §6/§9.1)。原 `/www/server/observability` 的旧 compose/核心配置备份在 `/www/backup/observability-20261230/`。
- **跨机**:新增 `chatapp-monitoring-tunnel.service`(4C8G→2C2G,7 个同端口本地转发 + 13100 反向转发);2C2G 的 `monitoring-tunnel` 用户公钥带 `from="47.120.53.113",command="/bin/false",restrict,port-forwarding,permitopen=...`,不能开 shell。未新开任何公网端口。
- **验证**:4C8G 的 <!-- num:alert_targets -->6<!-- /num --> 个 target 全 `up`、<!-- num:alert_rules -->17<!-- /num --> 条告警规则加载;Grafana `/api/health` database ok,迁移后的 Grafana DB 仍有用户 1 / 看板 2 / 数据源 2;Prometheus 可查迁移前 14:55 的历史 `up`;合成告警 `SyntheticProbe` 于 15:16:49 触发、15:17:49 恢复,2C2G relay 日志两条 `email:directmail ok`。2C2G 停掉旧核心后 available 317→705MB(约 +388MB 含缓存;稳定后再被业务定时任务占用),容器实测从 ~140MB 降到 ~33MB。
- **api 抓取超时**:迁移后 `/metrics` 经隧道在换页/定时任务高峰仍要 4–12s,原 10s 超时会让 api target 5 分钟内翻转多次(迁移前 14:31/15:01 旧 Prometheus 也误报过 `ApiDown`);api job 改为 `scrape_interval: 20s` / `scrape_timeout: 20s`,其余 job 保持 15s/10s。
- **回滚**:2C2G 旧配置在 `/www/backup/observability-20261230/config.tar.gz` 与 `*.pre-20261230`,旧数据卷 `observability_{prometheus,grafana}_data` 仍保留在 2C2G;如需回滚,先停 4C8G 核心栈,再在 2C2G 用旧 compose 起回旧栈并恢复 `prometheus.yml`/`alertmanager.yml`/`alerts.yml`(注意不要两边同时写同一份抓取目标)。

### 9.1 日志栈启用(2026-12-30)

- **Loki + Promtail 已常驻**:4C8G `docker compose --profile logs up -d loki`;2C2G `docker compose -f docker-compose.agents.yml -f docker-compose.agents.mirror.yml --profile logs up -d promtail`。Promtail 经隧道 `127.0.0.1:13100 → 4C8G:3100` 推送。
- **配置修复**:旧 `promtail.yml` 的 `__path__` 缩进在 `labels` 外,Promtail 3.2 启动即报 `field __path__ not found`;采集范围收敛为 app 日志 / Celery 错误 / nginx 错误(不采 800MB 级 nginx 访问日志,不采与 app.log 重复的 `chatapp-web.err.log`);三类日志加时间戳解析;位置文件挂命名卷 `promtail_positions`。
- **资源调整**:Loki `mem_limit` 128m→256m→384m(实测写入/查询后 ~150-165MiB,128m 会顶满);Grafana 96m→192m(加载看板后 ~89MiB);Alertmanager 32m→64m;Promtail 48m→64m(实测 ~20-38MiB)。
- **可视化**:新增 Grafana 看板 `chatapp-logs`(“chatapp 日志（Loki）”,共 13 个面板);13 条 LogQL 查询与 `request_id` 变量过滤均实测通过;看板面板总数见 §8 的 `dashboard_panels` 哨兵。
- **OPS 端原生页面**:新增 `/ops/monitoring/`(系统监控,4 统计 + 12 组 SVG 趋势)与 `/ops/run-logs/`(运行日志,筛选 + 概览 + 最多 200 条);Django 服务端读 2C2G 回环 `13090`(Prometheus)与 `13100`(Loki),不依赖本机 SSH 隧道;监控隧道新增 `-R 127.0.0.1:13090:127.0.0.1:9090`,2C2G 的 `monitoring-tunnel` 公钥增加 `permitlisten="127.0.0.1:13090"`。
- **首次回灌**:只接收 Loki 允许时间范围内的历史条目,过旧条目被 400 拒绝且位点继续前进(不重复、不影响新日志)。
