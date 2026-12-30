# 一键从零部署(Docker Compose)

> 目标:一台**全新的 Linux 服务器**,一条命令拉起 chat 服务的全部组件——
> Django(gunicorn)+ Celery + MySQL 8 + Redis 7 + 自建 `imserver` + nginx + Vue 前端,
> 可选自动申请 Let's Encrypt 证书并每日续期。
>
> 这是与现网「宝塔 + supervisor」并行的另一条部署路径,适合新机器、灾备重建、
> 本地/测试环境。**同一台机器上不要和宝塔 nginx 抢 80/443。**

## 1. 架构

```
浏览器 / App
   │  80/443(只有 nginx 发布宿主机端口)
   │  └─ 映射到容器内 8080/8443(nginx 以非 root 运行,E-6①)
   ▼
nginx 容器(固定 172.28.0.10,uid 101)
   ├─ /            → Vue dist(镜像内静态文件)
   ├─ /api /admin /ops → web:8000(gunicorn + Django)
   ├─ /im/ws       → imserver:9100(WebSocket)
   ├─ /im/api/     → imserver:9101(HTTP)
   ├─ /media/chat/ → 先 auth_request 到 Django 验签,再直出
   └─ /media/      → 资料图/广场图直出
        │
        ├─ mysql:3306(仅 backend 网络,不发布宿主机)
        └─ redis:6379(仅 backend 网络,不发布宿主机)
```

- **nginx 非 root(E-6①,2026-11-05)**:镜像基于 `nginxinc/nginx-unprivileged`,
  容器内监听 **8080(http)/8443(https)**,compose 把宿主机 `80/443` 映射进去;
  因此 nginx 进程不需要 root,也不需要 `NET_BIND_SERVICE`(`cap_drop: [ALL]`)。
  改端口时只改宿主机侧(`--http-port` / `--https-port`),容器内端口是固定的。

- 所有容器在两张钉死网段的网络里:`default` = `172.28.0.0/16`(对外),`backend` =
  `172.29.0.0/16`(internal,只放 MySQL/Redis);nginx 固定 `172.28.0.10`,
  Django 与 imserver 的 `TRUSTED_PROXY_IPS` 只信任这一个地址(不再是整个子网),
  其他容器无法伪造 `X-Real-IP`(H-2)。
- 两张网络:`default` 负责对外,`backend`(internal)只放 MySQL/Redis,
  只有 web/worker/imserver 同时接入;nginx 与 certbot 没有到 3306/6379 的路由(M-6)。
  `backend` 的网段**必须钉死**(`BACKEND_SUBNET`,默认 `172.29.0.0/16`):不钉就由 Docker
  自动分配,`MYSQL_ROOT_HOST` 与 `IM_INTERNAL_ALLOW` 会算到错的那张网上(2026-11-17,#445)。
- imserver 的 `/internal/*` 按 `IM_INTERNAL_ALLOW` 放行来源网段(默认两段:
  `default` 与 `backend` 都在内),仍校验 HMAC;不再依赖「源地址是回环」这个在容器里
  不成立的假设(H-1)。
- MySQL root 只允许来自 `backend` 网段(`MYSQL_ROOT_HOST=172.29.0.%`),不是 `%`(L-9)。
- 应用与 imserver 镜像以非 root(`uid 10001`)运行;每个服务都有内存/进程上限(M-5)。
- MySQL 里有两个库:`chatapp`(Django)与 `chatapp_im`(imserver),账号分离。
- 聊天走自建 IM(唯一后端,腾讯云 IM 分支已于 2026-11-08 删除)。

## 2. 前置条件

| 项 | 要求 |
|---|---|
| 系统 | Linux + systemd;阿里云 Linux 3 / RHEL 系 / Ubuntu 均可 |
| 权限 | root(`sudo`) |
| 资源 | 最低 2C2G;建议 2C4G 以上(imserver 首次编译吃内存) |
| 磁盘 | ≥ 10 GB 可用 |
| 网络 | 能访问 Docker Hub / PyPI / npm(脚本默认走阿里云 pip 与 npmmirror) |
| 域名 | 启用 HTTPS 时,`A` 记录已指向本机公网 IP,且 80 端口可从公网访问 |
| 端口 | 80、443 未被占用(宝塔 nginx、其他站点都会冲突) |

> 2C2G 上**不建议在服务器编译 imserver**。可先在本地
> `docker build -t imserver:local imserver && docker save -o imserver.tar imserver:local`,
> 上传后用 `--imserver-image-tar` 直接加载。

## 3. 一条命令

```bash
# 在仓库根目录
sudo bash deploy/oneclick.sh --domain chat.example.com --email ops@example.com \
    --admin-phone 13800138000 --allow-dev-sms --dev-sms-phone 13900000001
```

> 后三个参数不是可选的:公网/TLS 部署必须给 `--admin-phone`;
> 没接真实短信商时还必须显式加 `--allow-dev-sms` 才会写入 `SMS_DEV_MODE=1`;
> 而 `--allow-dev-sms` 又**必须**配至少一个 `--dev-sms-phone <手机号>`(可重复),
> 它会渲染成准入名单种子 `SMS_PHONE_WHITELIST` —— 固定验证码只对这些号码生效。
> 不给号码时脚本直接报错退出,不会渲染出一个注定起不来的栈(见 §4.1)。
> 不加 `--allow-dev-sms` 时 `SMS_DEV_MODE=0`,站点将无法用短信登录(这是有意的默认值)。

脚本会依次完成:

1. 检查系统/端口/域名解析;缺 Docker 则安装 Docker CE + compose 插件;
2. 把宿主机 `vm.swappiness` 设成 `10`(`ops/sysctl-swappiness.sh`,写 `/etc/sysctl.conf`;见 §12.2);
3. 生成密钥(`SECRET_KEY`、数据库口令、IM JWT/HMAC、媒体签名密钥、管理员口令),
   写入 `/opt/chatapp/secrets/`(权限 600);
4. 渲染 `docker-compose.yml`、nginx 配置、应用 `.env`、MySQL 初始化 SQL;
5. 构建后端、Web、imserver 镜像;
6. 启动 MySQL/Redis → 建库 → `migrate` → 启动 web/worker/imserver → 启动 nginx;
7. 创建运营管理员(`/ops/` 用);
8. 启用 HTTPS 时:certbot 签发证书 → 切 nginx 到 443 → 重启 web/worker →
   安装每日续期 systemd timer;
9. 健康检查 `/healthz`、`/api/v1/health`、`/api/v1/readyz`。

只跑 HTTP(IP 或域名):

```bash
sudo bash deploy/oneclick.sh --no-tls
# 或显式指定对外地址
sudo bash deploy/oneclick.sh --no-tls --public-url http://203.0.113.10
```

只生成配置、不装 Docker/不启动(可在本地预演,不需要 root):

```bash
bash deploy/oneclick.sh --render-only --no-tls --app-dir ./deploy-render
```

> 预览目录里有真实密钥(`secrets/values.env`),已加入 `.gitignore`;核对完请
> `rm -rf deploy-render`(L-1)。

## 4. 参数

| 参数 | 说明 |
|---|---|
| `--domain <域名>` | 站点域名;HTTPS 模式必填 |
| `--email <邮箱>` | Let's Encrypt 到期通知;HTTPS 模式必填 |
| `--no-tls` | 只跑 HTTP |
| `--public-url <URL>` | 手动指定对外地址(HTTP 模式) |
| `--app-dir <目录>` | 部署目录,默认 `/opt/chatapp` |
| `--http-port <端口>` | 宿主机 HTTP 端口,默认 80;HTTPS 模式必须是 80 |
| `--https-port <端口>` | 宿主机 HTTPS 端口,默认 443;HTTPS 模式固定 443 |
| `--staging` | 用 Let's Encrypt staging 签证书,避免正式环境限流 |
| `--render-only` | 只渲染配置,不安装/不启动 |
| `--rotate-secrets` | 重新生成应用密钥与数据库口令(会踢下线;root 口令不变) |
| `--skip-docker-install` | 不自动安装 Docker |
| `--no-build` | 跳过镜像构建,直接用现有镜像 |
| `--imserver-image-tar <文件>` | 加载本地 `docker save` 的 imserver 镜像,跳过服务器编译 |
| `--allow-dev-sms` | 允许写入 `SMS_DEV_MODE=1`(固定验证码 `123456`)。**默认不写**;TLS 或非回环地址的部署必须显式加它,否则脚本直接拒绝。**必须同时给至少一个 `--dev-sms-phone`**,否则脚本直接报错退出(见 §4.1) |
| `--dev-sms-phone <手机号>` | 准入名单种子,11 位手机号,可重复给出。渲染成 `chatapp.env` 的 `SMS_PHONE_WHITELIST`:**固定验证码只对这些号码生效**,名单外的一律 `403 + 40301`。只与 `--allow-dev-sms` 同用 |
| `--admin-phone <手机号>` | 运营管理员手机号;公网/TLS 部署**必填**(仅 `--render-only` 本地预览允许占位 `13900000000`) |
| `--admin-password <口令>` | 管理员口令(仅首次创建时生效) |
| `--pip-index-url <URL>` | pip 镜像,默认阿里云 |
| `--npm-registry <URL>` | npm 镜像,默认 npmmirror |
| `--docker-repo-url <URL>` | RHEL 系 Docker CE 仓库,默认阿里云 |

### 4.1 短信与准入名单:封闭测试 / 生产两套口径

`--allow-dev-sms` 和准入名单**不是互斥的**,而是必须并存 —— 这条判断是照代码读出来的,
不是配置口味(2026-11-17 修 `#448`;此前 `--allow-dev-sms` 渲染出的栈会被 `accounts.E001`
挡在 `migrate` 上,从零起不来):

- **部署期**(`chatapp/accounts/checks.py::check_dev_sms_requires_allowlist`):`accounts.E001`
  只在「非 `DEBUG` + `SMS_DEV_MODE=1` + `SMS_PHONE_WHITELIST` 为空 + `SMS_ALLOWLIST_STRICT`
  不是显式 `"0"`」时红,命中则 `manage.py migrate` 直接 `SystemCheckError` 退出 1。
- **运行期**(`chatapp/accounts/services.py::ensure_phone_allowed`):库或种子任一非空 =
  「名单机制已生效」,名单外的号码一律拒;种子里有这个号码就放行。
- **空名单怎么处理**(`accounts/services.py::_strict`):`SMS_ALLOWLIST_STRICT` 留空 = 按
  `DEBUG` 自动;本栈渲染的是 `DEBUG=0`,所以留空即**严格**(库与种子都空 = 谁都进不来)。

所以「固定验证码 + 非空种子」正好是封闭测试要的形态:**只有种子里的号码能用 `123456` 登录**。
脚本因此把两套口径分得很开:

| | 封闭测试(`--allow-dev-sms` + `--dev-sms-phone`) | 生产(不加 `--allow-dev-sms`) |
|---|---|---|
| `SMS_DEV_MODE` | `1`(固定验证码 `123456`) | `0`(未接短信商时无法短信登录,有意如此) |
| `SMS_PHONE_WHITELIST` | `--dev-sms-phone` 给的号码,逗号分隔 | 留空 |
| `SMS_ALLOWLIST_STRICT` | 留空(= `DEBUG=0` 下严格) | 留空(= 严格) |
| 谁能登录 | 只有种子号码(库表 `accounts.PhoneAllowlist` 里的也算) | 只认库表名单;库表也空 = 全拒 |

两条不许走的路(也是本节的由来):

1. **放宽 `accounts.E001`**:准入名单是长期安全边界(一个号泄露 = 账号被接管),
   检查 fail-closed 是对的,不能为了「让 migrate 跑过去」拆掉闸门。
2. **渲染 `SMS_ALLOWLIST_STRICT=0`**:它的语义是「名单为空也放行任意号码」,比不放号更糟 ——
   等于把固定验证码开放给全网。所以脚本永远不写这个值,`--allow-dev-sms` 没给号码时
   **直接报错退出**,而不是渲染出一个注定 `migrate` 失败的栈。

> 库表名单(`accounts.PhoneAllowlist`)仍是主数据源,`/ops/allowlist/` 加号/停用立刻生效;
> `.env` 的 `SMS_PHONE_WHITELIST` 只是冷启动种子 + 兜底安全网(库表被清空时老号还能登)。

## 5. 生成的文件

```
/opt/chatapp/
├── docker-compose.yml          # 由模板渲染,含绝对路径
├── .env                        # compose 插值(600,含数据库口令)
├── secrets/
│   ├── values.env              # 所有密钥的唯一事实来源(600,务必备份)
│   ├── chatapp.env             # Django 环境变量(600)
│   ├── imserver.env            # imserver 环境变量(600)
│   └── admin.txt               # 运营管理员账号口令(600)
├── mysql/init/01-databases.sql # 建 chatapp_im 与 imserver 账号(幂等)
├── nginx/
│   ├── http.conf               # HTTP 模板渲染结果
│   ├── https.conf              # HTTPS 模板渲染结果
│   └── conf.d/default.conf     # 当前生效的配置(挂进 nginx 容器)
├── bin/
│   ├── chatapp                 # 运维命令(软链到 /usr/local/bin/chatapp)
│   ├── maintenance.sh          # 每日维护(systemd timer 04:00)
│   └── certbot-renew.sh        # 证书续期
├── backups/                    # chatapp backup 的默认输出(700/600)
└── logs/                       # 预留
```

数据卷(显式钉住名字,`docker volume ls` 可见):

| 卷 | 内容 |
|---|---|
| `chatapp_mysql` | MySQL 数据(含 `chatapp`、`chatapp_im`) |
| `chatapp_redis` | Redis AOF |
| `chatapp_static` | `collectstatic` 产物(web 写、nginx 读) |
| `chatapp_media` | 资料图/广场图/聊天图/语音 |
| `chatapp_certs` | Let's Encrypt 证书与续期配置 |
| `chatapp_acme` | ACME HTTP-01 webroot |

## 6. 部署后必做

1. **放行端口**:云厂商安全组 + 本机 firewalld 放行 TCP 80/443
   (脚本只会处理 firewalld,安全组要在控制台点)。
2. **登录 `/ops/`**:用 `secrets/admin.txt` 里的账号;首次登录会要求绑定 TOTP。
3. **审核照片**:`AUTO_APPROVE=0`,新上传资料图是 `pending`,去 `/ops/photos/` 审核。
4. **短信**:默认 `SMS_DEV_MODE=0`(未接短信商时无法登录);封闭测试需在部署时
   显式加 `--allow-dev-sms` 加至少一个 `--dev-sms-phone <手机号>`,验证码固定 `123456`,
   **且只有 `SMS_PHONE_WHITELIST` 里那批号码能登录**(口径见 §4.1)。**运营账号(staff/superuser)不能
   走短信登录**(接口返回 403),只能从 `/ops/` 用账号口令 + TOTP 登录;
   封闭测试确需用运营账号登 App 时,在 `chatapp.env` 设 `SMS_ALLOW_STAFF_LOGIN=1`
   并重启 web/worker(生产必须保持 0)。后续加号走 `/ops/allowlist/`(立刻生效,不用重启),
   不必再重跑脚本。
5. **发版**:Web 版本由 `web/package.json` 决定,脚本会把它写进
   `MIN_APP_VERSION`/`LATEST_APP_VERSION`;APK 需另行构建并放到站点可下载路径。
6. **确认定时任务**:`systemctl list-timers 'chatapp-*'` 应看到
   `chatapp-certbot-renew.timer`(仅 HTTPS)与 `chatapp-maintenance.timer`
   (候选池随机键 / **访客记录保留期** / 聊天媒体过期 / 孤儿文件 / 磁盘报表)。
7. **核对 Redis 口令**:`docker compose -f /opt/chatapp/docker-compose.yml exec redis redis-cli ping`
   应回 `NOAUTH Authentication required`(回 `PONG` 说明口令没生效,先看
   `/opt/chatapp/.env` 里有没有 `REDIS_PASSWORD`);带口令
   `... exec redis sh -c 'redis-cli --no-auth-warning -a "$REDIS_PASSWORD" ping'` 应回 `PONG`。
   再确认应用侧没断:`curl -s https://<域名>/api/v1/readyz` 的 `checks.redis` 必须是 `ok`。
8. **核对 `vm.swappiness`**:`cat /proc/sys/vm/swappiness` 应为 `10`(不是就用
   `sudo bash deploy/ops/sysctl-swappiness.sh` 补齐;配方与原因见 §12.2)。

## 7. 日常运维

脚本会安装 `chatapp` 命令(指向 `/opt/chatapp/bin/chatapp`):

```bash
chatapp status                 # docker compose ps
chatapp logs                   # 全部日志;chatapp logs web 只看后端
chatapp restart                # 重启 web/worker/imserver/nginx
chatapp migrate                # 执行迁移
chatapp manage <args...>       # 如 chatapp manage createsuperuser
chatapp shell                  # Django shell
chatapp backup                 # 备份 MySQL(两个库)到 backups/
chatapp restore <文件.sql.gz>  # 恢复(需输入 yes)
chatapp backup-media           # 打包媒体卷
chatapp cert-renew             # 立即续期一次证书
chatapp url                    # 打印站点地址
```

不经过封装也可以直接用 compose:

```bash
cd /opt/chatapp
docker compose ps
docker compose logs -f --tail=200 web
docker compose restart web worker
```

### 更新代码

```bash
cd /path/to/repo
git pull
sudo bash deploy/oneclick.sh --domain chat.example.com --email ops@example.com
```

重跑是幂等的:复用已有密钥与数据卷,只重建镜像、执行迁移、滚动重启。
如果只想更新某一层:

```bash
cd /opt/chatapp
docker compose build web && docker compose up -d --no-deps web
docker compose up -d --no-deps --force-recreate nginx   # 让 nginx 重新解析 web 的 IP
```

> **从 2026-11-03 之前的版本升级**(镜像改为非 root `uid 10001`):已有的
> `chatapp_media` / `chatapp_static` 卷属主还是 root,web 会以
> `Permission denied` 启动失败。先执行一次:
> `docker run --rm -v chatapp_media:/m -v chatapp_static:/s alpine chown -R 10001:10001 /m /s`
> (新建部署不需要,卷会继承镜像里的属主)。

## 8. 备份与恢复

```bash
chatapp backup /root/chatapp-$(date +%F).sql.gz
chatapp backup-media /root/chatapp-media-$(date +%F).tar.gz
```

> 备份含手机号、密码哈希、聊天记录与图片元数据。`chatapp backup` 用 `umask 077`
> 落盘并 `chmod 600`(M-4);仍建议:存到加密卷或 `age`/`gpg` 加密后再离线保存,
> 保留期按合规要求(建议 ≥30 天、≤180 天),不要留在 Web 可访问目录。

恢复前先停应用,避免写入:

```bash
cd /opt/chatapp
docker compose stop web worker
chatapp restore /root/chatapp-2026-10-29.sql.gz
docker compose start web worker
```

`secrets/values.env` 必须单独备份:数据库 root 口令只存在这里,丢了无法从数据卷反推。

## 9. HTTPS 与证书

- 首次签发用 webroot:nginx 的 80 端口先把 `/.well-known/acme-challenge/`
  指向共享卷 `chatapp_acme`,certbot 写入 challenge,再签发。
- 证书在卷 `chatapp_certs` 的 `/etc/letsencrypt/live/<域名>/`。
- 续期:`chatapp-certbot-renew.timer` 每天 03:17(带随机延迟)执行
  `certbot renew` + `nginx -s reload`;日志看 `journalctl -u chatapp-certbot-renew`。
- 手动续期:`chatapp cert-renew`。
- 换域名:用新域名重跑脚本;旧证书目录会保留,不会自动删除。

每日维护由 `chatapp-maintenance.timer`(04:00)执行,内容包括
`refresh_shuffle_keys`、`purge_profile_visits --apply`(访客记录 90 天保留期)、
`im_media_cleanup --apply`、`media_cleanup --apply`、`media_disk_report --fail-over`。
磁盘超 `MEDIA_DISK_WARN_MB` 时服务会以退出码 1 结束(看
`journalctl -u chatapp-maintenance`),但不会自动告警到群机器人。

## 10. 常见问题

| 现象 | 排查 |
|---|---|
| 端口 80/443 被占用 | 先停宝塔 nginx 或其他站点;测试可用 `--http-port 8080 --https-port 8443`(仅 HTTP) |
| certbot 失败 | 域名是否解析到本机、安全组是否放行 80、是否触发 Let's Encrypt 限流;可先加 `--staging` 试 |
| `imserver` 构建 OOM/太慢 | 本地构建后 `docker save`,用 `--imserver-image-tar` 加载 |
| `web` 启动失败 | `chatapp logs web`;常见是 `.env` 缺 `SECRET_KEY`/`IM_MEDIA_SIGN_SECRET`,或 MySQL 口令不一致 |
| 502 | `chatapp status`;web/imserver 是否 healthy;nginx 是否在 web 重建后没重启 |
| 聊天图 403 | 检查 `IM_MEDIA_SIGN_SECRET` 在 Django 与 imserver 是否一致、`IM_MEDIA_PREFIX` 是否等于 `MEDIA_BASE_URL + /media/chat/` |
| 所有请求都像来自 127.0.0.1 | nginx 是否设置 `X-Real-IP`;`TRUSTED_PROXY_IPS` 是否包含 nginx 的固定地址 `172.28.0.10` |
| 聊天全挂 / `user_sig` 503 | 从 web 容器 `curl http://imserver:9101/internal/healthz`:403 说明来源网段不在 `IM_INTERNAL_ALLOW` 里(H-1)—— 正常情况下它同时包含 `default` 与 `backend` 两段;再用 imserver 的 backend 地址测一次(`docker exec <web> curl http://<imserver 的 172.29.x.x>:9101/internal/healthz`);200 再看 HMAC 密钥是否两边一致 |
| 登录一直提示版本过低 | `MIN_APP_VERSION` 与 Web/APK 版本不一致;改 `.env` 后重启 web |
| 首页 404 但 `/healthz` 正常 | nginx 模板缺 `root /usr/share/nginx/html;`(镜像自带的 `default.conf` 被整目录覆盖挂载);E-6① 已补,老配置照抄一行即可 |
| `nginx` 容器 `running` 却一直被标 `unhealthy`,宿主机端口连不上,`docker logs` 里没有任何报错 | 容器里 `docker exec <nginx 容器> ls /etc/nginx/conf.d/`;报 `Permission denied` 就是配置目录权限(旧的整目录挂载 + `oneclick.sh` 的 `umask 077` 建成 700,uid 101 读不到,`include` 展开为空 → 一个端口都不监听)。修:`chmod 755 /opt/chatapp/nginx /opt/chatapp/nginx/conf.d` 后 `docker compose ... restart nginx`;模板已改成只挂单个 `default.conf`(2026-11-17,#445) |
| `db-init` 退出码 1,日志 `ERROR 1045 (28000): Access denied for user 'root'@'172.x.y.z'` | `MYSQL_ROOT_HOST` 与 mysql 实际所在网段对不上。`172.29.0.%` 是 `backend` 网(`BACKEND_SUBNET`)派生出来的;`172.28.0.%` 说明是 2026-11-17 之前渲染的旧配置 —— 重跑 `oneclick.sh` 让 `backend` 的 `ipam` 与 `MYSQL_ROOT_HOST` 一起更新,并 `down -v` 清卷重建(账号只在首次初始化数据卷时创建) |
| `migrate` 退出码 1,`SystemCheckError: (accounts.E001) 生产开启了固定验证码(SMS_DEV_MODE=1),但没有任何准入名单种子` | 栈是 2026-11-17 之前用 `--allow-dev-sms` 渲染的旧产物:有 `SMS_DEV_MODE=1` 却没有 `SMS_PHONE_WHITELIST`。**别加 `--skip-checks`、也别写 `SMS_ALLOWLIST_STRICT=0`**(那等于放行任意号码),按 §4.1 重跑渲染并带上号码:`oneclick.sh ... --allow-dev-sms --dev-sms-phone <号码>`;只想让老号进来的话,也可以保留现有栈、在 `chatapp.env` 补一行 `SMS_PHONE_WHITELIST=13x,13y` 后重启 web/worker |

### 已修(2026-11-17,#448):`--allow-dev-sms` 渲染出注定 `migrate` 失败的栈

- 当时的现象:`oneclick.sh --allow-dev-sms --render-only` 渲染出的 `chatapp.env` 只有
  `SMS_DEV_MODE=1`,没有 `SMS_PHONE_WHITELIST`;用它起栈时 `migrate` 直接
  `SystemCheckError: (accounts.E001)` 退出 1(`web`/`worker`/`imserver`/`nginx` 全停在
  `created`),即「封闭测试实例」这条路完全走不通。
- 原因:准入检查是 **fail-closed** 的(`accounts/checks.py`),而脚本漏渲染了名单种子 ——
  `--allow-dev-sms` 与准入名单本来就该并存,不是互斥(判据见 §4.1)。
- 修法:`oneclick.sh` 新增 `--dev-sms-phone <手机号>`(可重复),渲染成
  `SMS_PHONE_WHITELIST`;`--allow-dev-sms` 没带号码时**直接报错退出**并说明会被
  `accounts.E001` 拦住,不再渲染注定起不来的栈。`accounts.E001` 本身**一个字没改**,
  `SMS_ALLOWLIST_STRICT` 仍渲染为空(= `DEBUG=0` 下严格),没有引入「名单为空也放行」的口子。
- 实测:同一份渲染产物只起 `db-init` + `migrate`,**`migrate` 退出 0**;把种子清空后同一命令
  立刻复现 `accounts.E001`(退出 1);运行期 `ensure_phone_allowed` 对种子号码放行、
  对名单外号码拒绝。

### 已修(2026-11-17,#445):从零 `up` 时 `db-init` 因 root 主机名单不匹配退出 1

- 当时的现象:`docker compose up -d` 停在 `service "db-init" didn't complete successfully: exit 1`,
  日志是 `ERROR 1045 (28000): Access denied for user 'root'@'172.25.0.4'`;
  `migrate` / `web` / `worker` / `imserver` / `nginx` 全部停在 `created`,一个都没起来。
- 原因:mysql 只接在 `backend` 网(`internal`),而这张网原来**没有写 ipam**,子网由 Docker
  从地址池自动分配(实测 `172.25.0.0/16`);`MYSQL_ROOT_HOST`(L-9)却按 `DOCKER_SUBNET`
  派生,算的是 `default` 网那段。`db-init` 从 `backend` 侧以 root 连进来,必然 1045。
- 修法:`oneclick.sh` 新增 `BACKEND_SUBNET="172.29.0.0/16"`,`MYSQL_ROOT_HOST` 改按它派生,
  `IM_INTERNAL_ALLOW` 同时列两段,模板里 `backend` 网络钉 `ipam`。
  **换网段只改 `oneclick.sh` 的 `BACKEND_SUBNET` 一处**,它会同时流到三个地方:
  `docker-compose.yml` 的 `backend.ipam.config[0].subnet`(经 `__BACKEND_SUBNET__` 占位)、
  `MYSQL_ROOT_HOST`(经 `__MYSQL_ROOT_HOST__` 占位)、`secrets/imserver.env` 的 `IM_INTERNAL_ALLOW`。
  改完必须重跑 `oneclick.sh` 重新渲染,并 `docker compose down -v` 清卷(账号只在首次初始化
  数据卷时创建,旧卷不会跟着改)。
- 为什么 `IM_INTERNAL_ALLOW` 要把两段都列上:web/worker/migrate 同时接 `default` 与 `backend`,
  只列 `default` 时能不能通取决于 Docker DNS 先回哪张网的地址(实测先回 default);一旦拿到
  `backend` 地址就是 403,表现为「聊天全挂 / `user_sig` 503」。实测:去掉 `172.29.0.0/16`
  后从 web 直连 imserver 的 `backend` 地址回 403,加回来回 200。

## 11. 与宝塔现网的关系

现网(`https://chat.shiliu153.cn`)是 **宝塔 + supervisor + 本机 MySQL/Redis + imserver 容器**,
本文这套是 **全 Docker Compose**。两者:

- **不要在同一台机器同时占用 80/443**;
- 数据格式相同(MySQL 库名/表结构一致),可以用 `mysqldump` 在两边迁移;
- 密钥变量名一致(`IM_SELF_SECRET` = `IM_JWT_SECRET` 等),但值要各自生成,不要混用;
- 现网升级仍按 `docs/ops/imserver.md` 与 `README.md` 的宝塔流程走,不要直接套用本脚本。

## 12. 安全说明

- MySQL/Redis/Django/imserver 都**没有发布宿主机端口**,只经 nginx 访问;
- 网络分段:`backend`(internal)只承载 MySQL/Redis,nginx/certbot 无法访问它们(M-6);
- 容器权限:web/worker/imserver/nginx 全部以非 root 运行(`cap_drop: ALL` + `no-new-privileges`);
  nginx 用 `nginxinc/nginx-unprivileged`(容器内 8080/8443,宿主机 80/443 映射,E-6①),
  因此不再需要 `NET_BIND_SERVICE`;
  每个服务有 `mem_limit`/`pids_limit`,单服务失控不会拖垮 2C2G 整机(M-5);
- `secrets/` 与 `.env` 均为 600,`values.env` 是唯一需要离线备份的密钥文件;
- Redis 开 `requirepass`(第四轮 A2 / 第五轮 H-1):口令由 `oneclick.sh` 生成写进
  `values.env` 的 `REDIS_PASSWORD`,再渲染进 `$APP_DIR/redis/redis.conf`(目录 700、文件 600,
  以 `:ro` 挂进容器;`appendonly` / `maxmemory*` 也在同一份文件里);Django 缓存(DB0)、
  Celery broker(DB1)与 imserver(DB2)三侧同源。**不带口令连不上**(`redis-cli ping` 回
  `NOAUTH`);需要换口令时重跑脚本加 `--rotate-secrets`(每次重跑都会无条件重写 `redis.conf`);
- 口令在 `docker inspect` 里能看到什么(2026-11-17,`#437` 之后):容器 `command` 只剩
  `[redis-server, /usr/local/etc/redis/redis.conf]`,**`Config.Cmd` 不含口令**;但 `Config.Env`
  里**仍有** `REDIS_PASSWORD`(healthcheck 要用它 `-a` 连自己才判得出 healthy),所以
  「`docker inspect` 里完全没有口令」也不准确 —— `docker inspect` 照样能捞到这一条。
  藏起来的是「命令行长串一眼可见」这条路;能跑 docker 命令的人本来也读得到 `secrets/`。
  核对口令到底生效没有**别靠 `inspect`**,按 §6 第 7 条打一次(`-a` 回 `PONG`、不带 `-a`
  回 `NOAUTH`;要确认口令落在哪,`grep requirepass /opt/chatapp/redis/redis.conf`);
- 生产默认 `DEBUG=0`、`AUTO_APPROVE=0`、`OPS_OTP_REQUIRED=1`、`HTTPS_ENABLED=1`、
  `SMS_DEV_MODE=0`、`SMS_ALLOW_STAFF_LOGIN=0`;准入名单(`SMS_PHONE_WHITELIST` 种子 +
  库表 `accounts.PhoneAllowlist`)是**长期准入机制**,`accounts.E001` 保持 fail-closed,
  脚本也**从不**渲染 `SMS_ALLOWLIST_STRICT=0`(口径见 §4.1);
- 外部镜像钉成「具体版本 tag + digest」(第五轮 L-3):`mysql:8.0.46`、`redis:7.4.12-alpine`、
  `certbot/certbot:v5.10.0` 后面都跟 `@sha256:`,而且取的是**多架构 index digest**
  (amd64 / arm64 都能拉)。这样 registry 上同名 tag 被重推也不影响已部署内容;
  **构建期**的三个 base 同理(`python:3.11.18-slim-bookworm`、`node:22.23.5-alpine`、
  `nginxinc/nginx-unprivileged:1.27.5-alpine`,见 `deploy/docker/*.Dockerfile`);
  **代价是不会自动跟着打补丁** —— 升级要主动做,见下面的 recipe;
- 仍存在的已知风险:
  - 未接真实短信商时,封闭测试必须显式 `--allow-dev-sms` + `--dev-sms-phone <号码>`
    (固定验证码,且只对种子号码生效,见 §4.1);
  - 聊天图片/语音没有机器审核,只有 `/ops/` 人工抽审;
  - 媒体存本地磁盘,未接对象存储/CDN;
  - 备份文件未自动加密,需运维按 §8 自行加密/离线保存。

### 12.1 升级钉住的镜像(L-3 的日常动作)

钉住的是**六个** base/运行时镜像:compose 里的 `mysql` / `redis` / `certbot`,以及两个
Dockerfile 里的 `python` / `node` / `nginx-unprivileged`。改法一样,生效方式不同(见步骤 3)。

> **升级节奏(2026-11-21 主人拍板):每月 1 号检查一次。** 已建每月 1 号 10:00 的定时提醒
> (DSH 定时任务「检查钉住的镜像 digest 是否有更新」),它跑下面这套 `imagetools inspect` 比对,
> 有差异就把「文件 + 行号 + 旧/新 digest」列给你,**改动仍然由主人批**(`deploy/**` 属禁改区)。
> 钉住 digest 的代价就是不自动跟补丁,所以这个月检是它唯一的补偿机制:漏一次就多漂一个月的补丁。
> MySQL / Redis 换小版本前先按 §8 备份,改完按 [`docs/ops/runbook.md`](../docs/ops/runbook.md)
> §10.1 过一遍部署后核对单。

> 拉不到时(`manifest unknown` / `no matching manifest`)见
> [`docs/ops/observability.md`](../docs/ops/observability.md) §2.4。

```bash
# 1) 取新 digest。要看 Digest: 那一行(index digest),不是 Manifests 里某个平台的子 digest
docker buildx imagetools inspect mysql:8.0
docker buildx imagetools inspect redis:7-alpine
docker buildx imagetools inspect certbot/certbot:latest
docker buildx imagetools inspect python:3.11-slim-bookworm
docker buildx imagetools inspect node:22-alpine
docker buildx imagetools inspect nginxinc/nginx-unprivileged:1.27-alpine

# 2) 改对应那一行的「tag@sha256:...」:运行时镜像在 deploy/docker-compose.yml.tmpl,
#    构建期镜像在 deploy/docker/Dockerfile 与 deploy/docker/web.Dockerfile;
#    然后重跑 oneclick.sh 渲染(它会覆盖 /opt/chatapp/docker-compose.yml)

# 3a) 运行时镜像:拉新的、重建对应服务;db-init 与 mysql 必须用同一个 digest
docker compose -f /opt/chatapp/docker-compose.yml pull
docker compose -f /opt/chatapp/docker-compose.yml up -d --no-deps --force-recreate mysql redis

# 3b) 构建期镜像:必须重新构建 web / nginx(compose pull 拉不到它们,它们不是 registry 镜像)
docker compose -f /opt/chatapp/docker-compose.yml build web nginx
docker compose -f /opt/chatapp/docker-compose.yml up -d --no-deps --force-recreate web worker nginx
```

MySQL 与 Redis 换小版本前先按 §8 备份;`db-init` 那行的 digest 必须和 `mysql` 服务一致
(它是 mysql 客户端,版本漂移会让 `ALTER USER ... IDENTIFIED WITH mysql_native_password`
这类语句行为不一致)。`--no-build` 部署方式下(用预构建 tar 包)换了 base 之后必须先在
**构建机**上重建镜像,不能指望服务器自己拉。

本节此前留了两个「要不要做」的尾巴,2026-11-17 拍板,两个都**不做**:

1. **`deploy/observability/docker-compose.mirror.yml` 继续手写 digest,不改成「只写镜像前缀 +
   digest 从 `.env` 插值」。** 理由是门禁口径:`scripts/check_image_pins.py` 对**含 `${...}`
   插值的引用是豁免的**(见该脚本 `verdict()` 的备注信息),改成插值等于让
   `contract-image-pin-gate` 在观测栈这份文件上从「必须带 digest」退化成「静态判不了」;而且 digest
   一旦只活在服务器侧未入库的 `.env` 里,仓库就不再记录实际部署的是哪一份内容。现在两份手写虽然
   啰嗦,但「两份 digest 必须完全一致」正是 §2.4 那条口径要的可见校验点,插值会把它一并取消。
2. **两份升级清单不合并。** 本节这组走「改模板 → 重跑 `oneclick.sh` 渲染 → pull / 重建」,落在
   `/opt/chatapp`;观测栈那组走「核心(4C8G)/采集端(2C2G)各自的 compose + mirror 一起改 →
   只 pull 受影响容器」,落在 `/www/server/observability`,步骤在
   [`docs/ops/observability.md`](../docs/ops/observability.md) §2.4。合并成一份清单只会把两套
   动作、两个目录混在一起,而两边互相指一次就够了。

### 12.2 宿主机内核参数:`vm.swappiness=10`

- **配方 = [`ops/sysctl-swappiness.sh`](ops/sysctl-swappiness.sh)**(2026-12-17 主人授权入仓)。
  出处:2026-12-10 生产机手工把 `/etc/sysctl.conf` 的 `vm.swappiness` 从 `0` 改成 `10`
  (改前备份 `/etc/sysctl.conf.bak.20261210`);为什么这样改见
  [`docs/ops/capacity-and-reliability.md`](../docs/ops/capacity-and-reliability.md) §8。
- **怎么用**:`oneclick.sh` 正式部署时自动调用(幂等);已部署的机器:
  `sudo bash deploy/ops/sysctl-swappiness.sh`;只读核对:
  `bash deploy/ops/sysctl-swappiness.sh --check`(配置文件与运行时都应为 `10`,不符退出 1)。
- **必须写 `/etc/sysctl.conf`,不要在 `/etc/sysctl.d/` 里放 `99-*.conf`**:systemd-sysctl
  最后才读 `/etc/sysctl.conf`,同名键以它为准 —— 阿里云默认的 `vm.swappiness=0` 在
  `/etc/sysctl.d/50-aliyun.conf`,放在 `sysctl.d/` 的覆盖文件会被 `/etc/sysctl.conf` 盖掉
  (2026-12-10 实测)。脚本改之前会把原文件备份成 `/etc/sysctl.conf.bak.<时间戳>`。
