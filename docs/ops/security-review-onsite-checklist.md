---
状态: 生效中
复核: 每次现场核验后 / 判据变更时
---

# 安全审查的现场核验清单（给人执行，只读优先）

> **上游**：[`docs/reports/2026-12-10-code-security-architecture-review.md`](../reports/2026-12-10-code-security-architecture-review.md) 的「尚需现场核验的事项」+ 本轮整改（2026-12-11）新产生的部署动作。
> **口径**：本文只列**在服务器上才能判定**的项。仓库内的门禁能判的（`scripts/verify.sh`、各 CI 轨）不在这里重复。
> **纪律**：全部先只读；有写操作的项单独标注，并且要么是主人的动作，要么是「合并之后才允许跑」的命令。
> **记录**：每项后面留一行「实测」，填了才算验过。

## 0. 环境与入口

| 项 | 值 |
|---|---|
| 服务器 | 阿里云轻量 2C2G,TTFB 与端口见 [runbook](runbook.md) §10 |
| 应用目录 | `/www/wwwroot/chatapp` |
| venv | `/www/wwwroot/chatapp-venv` |
| 执行方式 | `ssh` 登录后 `cd /www/wwwroot/chatapp/chatapp && source /www/wwwroot/chatapp-venv/bin/activate` |

> 本清单里所有 `manage.py` 命令默认都在这套 cwd + venv 下跑。

## 1. 准入与身份（报告 §S1，P0）

**1.1 固定验证码开关与受影响面**（只读）

```bash
grep -E '^(SMS_DEV_MODE|SMS_PHONE_WHITELIST|SMS_ALLOWLIST_STRICT)=' /www/wwwroot/chatapp/chatapp/.env
python manage.py shell -c "from accounts.models import PhoneAllowlist as P; print('active', P.objects.filter(is_active=True).count(), 'disabled', P.objects.filter(is_active=False).count())"
```

- 判据：`SMS_DEV_MODE=1` 且名单非空 ⇒ 生产仍处「固定码 + 邀请制」形态（这是已知设计，不是故障），但**名单规模就是账号接管面的大小**。
- **只记录开关与数量**，不要把真实手机号或凭证写进任何报告 / issue。
- 实测：`SMS_DEV_MODE=1  active=30  disabled=0`（2026-12-15，部署 `8e038ae6` 后只读核）

**1.2 存量账号迁移渠道**（决策项，不是命令）

- **已拍板（2026-12-12）：方案 A —— 每账号独立 6 位 PIN**，契约见
  [`docs/superpowers/archive/specs/2026-12-11-s1-admission-credential-options.md`](../superpowers/archive/specs/2026-12-11-s1-admission-credential-options.md) §0。
- 剩下的只有**凭证交付渠道**（当面 / 微信 / Telegram / 其他）：渠道落地前不要真跑 `allowlist_pins_issue`，
  否则一次性明文清单发不出去。
- 迁移窗口 = 从上线到「名单内每个号码都已有 `pin_hash`」；窗口内固定码只对 `pin_hash` 为空的号码有效，
  全部生成完即自动失效，不需要人记得关。
- 实测（填决策）：`方案=A（PIN）  渠道=未定  剩余未生成 pin_hash 的号码数=30`

**1.3 生产 PIN 分发与 `SMS_DEV_MODE` 收尾**（写操作，由主人执行）

- 前置：先在 1.2 选定并落地凭证交付渠道；`allowlist_pins_issue` 只在有渠道时真跑。
- 步骤：生产跑 `python manage.py allowlist_pins_issue --dry-run` 看规模 → 真跑导出一次性明文清单（**不落库、不进仓库、不进日志**）→ 通过可信渠道逐个把 6 位 PIN 交给本人 → 名单内每个号码都有 `pin_hash` 后固定码自动失效。
- 收尾：确认 `SMS_DEV_MODE` 在 `deploy/**` 侧降级为仅本地 / 测试可用（`deploy/**` 归主人改）；把实测结果回填本节与台账 S1 行。
- 实测：`已生成 pin_hash=0  剩余未生成=30  SMS_DEV_MODE=1`（未开始；`allowlist_pins_issue` 等凭证渠道定了再跑）

## 2. 反向代理与媒体（报告 §S5 + 部署侧）

**2.1 生效的 nginx 配置里 `/media/` 的映射**（只读）

```bash
nginx -T 2>/dev/null | grep -nE 'location .*/media/(chat|voices|tmp)?' 
```

- 判据：`/media/chat/` 与 `/media/voices/` 有验签（`auth_request` 或 `internal`）；**`/media/tmp/` 必须被显式拒绝**（`location ^~ /media/tmp/ { deny all; }` 在通用 `/media/` 之前）。
- 若没有这条 deny：这是 S5 的部署侧，代码侧把暂存区搬出 `MEDIA_ROOT` 之后它是纵深防御，**由主人加**。
- 实测：`chat=有 voices=有 tmp_deny=有`（2026-12-15 加 `location ^~ /media/tmp/ { deny all; }`）

**2.2 暂存路径真的打不开**（只读，合成请求）

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://chat.shiliu153.cn/media/tmp/voice/probe.webm
curl -s -o /dev/null -w '%{http_code}\n' https://chat.shiliu153.cn/media/chat/probe.webm
```

- 判据：第一条 403/404（**不能是 200**）；第二条 401/403（验签挡住，也不能是 200）。
- 实测：`tmp=403  chat=403`

**2.3 遗留暂存文件规模**（只读；命令已随 S5 合并进 `main`（#734））

```bash
python manage.py voice_staging_migrate --dry-run
```

- 判据：列出的是旧位置 `MEDIA_ROOT/tmp/voice/` 的残留数量；**非 0 说明清理曾经漏过**，把数量记下来，
  确认无误后再不带 `--dry-run` 跑一次（会保留 mtime、同名冲突跳过、旧目录搬空后删掉）。
- 迁移完再跑一次 `python manage.py voice_transcode_cleanup`（默认 dry-run）复核残骸为 0。
- 实测：`stale_files=0`（`voice_staging_migrate` 实跑：搬走 0 / 跳过 0 / 失败 0；`voice_transcode_cleanup` 残骸 0）

## 3. 异步工作链（报告 §S3 / §S4 + 运维口径）

**3.1 Celery 实际消费的队列**（只读）

```bash
ps -ef | grep -E 'celery' | grep -v grep
```

- 判据：worker 命令行必须包含 `-Q` 且**覆盖 `critical,default,notify,bulk`**（缺 `bot` 队列会让 AI 搭子的任务积压）。
- 实测：`命令行=celery -A config worker -Q critical,default,notify,bulk,bot -l info --concurrency=1`

**3.2 定时任务的唯一入口**（只读）

```bash
crontab -l | grep -vE '^\s*#' | grep -E 'manage.py|backup'
systemctl list-timers --all | grep -iE 'chatapp|celery'
```

- 判据：同一件事（如裁剪记忆、清理语音、对账）**只能有一个调度入口**；cron 与 Celery beat 并存时，写清哪个是唯一事实来源。
- 实测：`cron 条目=25  beat 条目=0 唯一入口=cron`（`im_reconcile` 已挂每日 04:05；beat 未起，不要再起第二处）

**3.3 关系同步差异规模**（只读；命令随 S3 实现单交付）

```bash
python manage.py im_reconcile --dry-run --only pairs
python manage.py im_reconcile --dry-run --only blacklist
```

- 判据：差异条数即「信号链漏过多少次」。**非 0 不一定要立刻执行**，但要把数字记进本文，作为后续告警阈值的依据。
- 实测：`pairs_diff=0  blacklist_diff=0`（账号 31，2026-12-15 部署后）

**3.4 AI 记忆孤儿点**（只读；命令随 S4 实现单交付）

```bash
python manage.py bot_memory_orphans
python manage.py bot_memory_purge_pending --limit 50 --dry-run 2>/dev/null || true
```

- 判据：孤儿点数量说明「注销 / 解绑时漏清」的历史规模；有孤儿就按 S4 的 `--apply` 路径进待办表，**不要手删**。
- 实测：`orphans=0  pending_purge=0`

## 4. 合并与部署纪律（报告 §S7）

**4.1 自动合并开关与规则集**（只读）

```bash
gh api repos/shiliu153/chatapp --jq '{allow_auto_merge, default_branch}'
gh api repos/shiliu153/chatapp/rulesets --jq '.[] | {name, enforcement}'
gh api repos/shiliu153/chatapp/rulesets/<id> --jq '.rules[] | select(.type=="required_status_checks")'
```

- 判据：`allow_auto_merge=false`（本仓库口径，开了就等于一挂即刻合并）；默认分支上的 required contexts 要与实际 job 名**逐一对应**（S7 实现单会把 job 名唯一化，改完必须回来核一次）。
- 实测：`allow_auto_merge=False  contexts=contract, backend, web`（默认分支 main）

**4.2 部署闸门按新口径判一次**（只读）

```bash
python scripts/deploy_gate.py --sha <当前线上 SHA>
```

- 判据：S7 落地后，缺必跑 check 的提交必须**不通过**；这条要在下一次真部署前跑一次确认。
- 实测：`sha=8e038ae6  结果=通过`（改动面 43 文件；必跑 contract / backend / web 全绿）

## 5. 容量与观测（报告「架构复杂度」+ `capacity-and-reliability.md` §8）

**5.1 swap 是「滞留」还是「在抖」**（只读，24h 观察）

```bash
free -m; vmstat 1 5; cat /proc/sys/vm/swappiness
```

- 判据：**不看 swap 使用率**。看 `si` 是否持续 >1 MB/s、`wa` 是否持续高、`Mem available` 是否够。swappiness 应为 `10`（`/etc/sysctl.conf`，不是 `sysctl.d/`；唯一事实来源 `deploy/ops/sysctl-swappiness.sh`）。
- 实测：`available=330  si=0~91(首采样)  wa=0~1  swappiness=10`（Mem 1870M / Swap 1024M 用 808M；清零见便签「撑一次生产重启把 swap 清零」）

**5.2 观测栈 mem_limit 与仓库是否同值**（只读）

```bash
docker inspect $(docker ps -q --filter name=prometheus) --format '{{.Name}} {{.HostConfig.Memory}}'
```

- 判据：与 `deploy/observability/` 的期望值逐项对上；对不上就把差异记下来（便签板上已有这条遗留）。
- 实测：`差异=无`（在跑 6 个容器与仓库同值：prometheus 160m / alertmanager 32m / grafana 96m / node-exporter 24m / mysqld-exporter 32m / redis-exporter 32m；loki / promtail 未部署）

## 6. AI 记忆与出站（报告 §S4 / §S8 / §S9）

**6.1 Qdrant 快照真的在备份**（只读）

```bash
ls -lt /www/wwwroot/chatapp/backups/qdrant | head -3
tail -3 /www/wwwlogs/chatapp-backup.log
```

- 判据：当天有 `chatapp-qdrant-<时间>.snapshot` 且日志摘要带 `qdrant=`；**树莓派侧是否也拉走了 `qdrant/`** 单独确认（`ls -lt ~/chatapp-backups/qdrant | head -3`，或看 `pull-backup.log` 里的「sha256 校验通过 N 份 qdrant 快照」）。
- 实测：`snapshot=有 chatapp-qdrant-20261215-180327.snapshot(412KB)  日志=qdrant=2.1M(03:20 完成)`（2026-12-15）；**树莓派侧 2026-12-18 已补齐并纳入每日拉取**：10 份快照 sha256 全通过（最新 `chatapp-qdrant-20261218-032001.snapshot`），`pull-backup-pi.sh` 拉取范围已含 `qdrant/`。

**6.2 模型出站白名单与权限点**（随 S8 实现单）

```bash
grep -E '^BOT_LLM_ALLOWED_HOSTS=' /www/wwwroot/chatapp/chatapp/.env
python manage.py shell -c "from bot.models import BotModelConfig as C; print(C.objects.values_list('chat_base_url', flat=True))"
```

- 判据：白名单**非空**且覆盖当前在用的 `chat_base_url`（S8 是 fail-closed，不配就保存与探针都失败）；运营账号按职责分权（`bot.manage_model` / `bot.view_memory` 分开）。
- 实测：`allowed=wb.shiliu153.me  在用=https://wb.shiliu153.me/v1  权限点=manage_model / view_memory 已建`（`BOT_LLM_ALLOWED_HOSTS` 2026-12-15 补进生产 `.env`）

**6.3 记忆开关的真实语义**（随 S9 实现单）

- 判据：关掉「记忆」后，抓一轮 BotTurn 的请求体（测试替身或日志），**不应**出现摘要段与长期记忆段，但仍应有最近轮次。
- 实测：`摘要段=未验  记忆段=未验  轮次=未验`（要抓一轮 BotTurn 请求体，留主人）

## 7. 结论怎么用

- 任何一项「与判据不符」都**不当场改生产**：先在对应实现单 / 便签里记下来，按「仓库先改、再部署」的顺序走（`deploy/**` 只由主人改）。
- 本清单**只增不改**：验完把「实测」填上；判据本身变了（例如 S7 把 job 名唯一化）就在原条目下追一行「2026-XX-XX 口径变更」。
