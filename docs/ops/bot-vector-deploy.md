---
状态: 生效中
复核: 每次改 4C8G 向量平面(镜像 / 域名 / 证书 / 内存)时
---

# 4C8G 向量平面运维手册(Qdrant + TEI bge-m3)

AI 搭子的**知识库检索**与**长期记忆**改为向量检索后,embedding 与向量库部署在 4C8G
(`47.120.53.113`,4 vCPU / 7.4GB,Alibaba Cloud Linux 3)。2C2G 生产只保存配置与密钥,
所有出站仍走 `bot/outbound.py` 的白名单(HTTPS + 公网地址 + 不跟随重定向)。

部署文件在 `deploy/vector/`(compose + 部署步骤),本手册记录运维口径与验收证据。
设计与计划见 [spec](../superpowers/archive/specs/2026-12-22-bot-langgraph-migration-design.md) §9
与 [plan](../superpowers/archive/plans/2026-12-22-bot-langgraph-migration.md) Task 1。

## 1. 拓扑与入口

| 服务 | 入口 | 本机 | 备注 |
|---|---|---|---|
| Qdrant | `https://vector.shiliu153.cn` | `127.0.0.1:6333` | 需要 `api-key` 请求头;集合 `bot_knowledge_<model>_<dim>` 与 `bot_memory` |
| embedding(TEI) | `https://embed.shiliu153.cn/v1/embeddings` | `127.0.0.1:8100` | OpenAI 兼容;模型 `bge-m3`,1024 维 |

- 4C8G 不再跑 chat_app 应用栈:旧 `/opt/chatapp` 压测栈已 `docker compose down` 并**保留卷**
  (`chatapp_mysql` / `chatapp_redis` / `chatapp_media` / `chatapp_static` / `chatapp_certs` / `chatapp_acme`)。
  宝塔 nginx(80/443)不停。
- 反代站点文件:`/www/server/panel/vhost/nginx/embed-vector.conf`;
  证书:`/www/server/panel/vhost/cert/{embed,vector}.shiliu153.cn/{fullchain,privkey}.pem`。
- 6333 / 8100 只绑 `127.0.0.1`,外部只能经 443 进;云安全组(`cn-heyuan`,
  `sg-f8ze21kxuabt1tpvplv0`)放行 TCP 80 / 443(80 供 ACME 签发与续期)。

## 2. 关键配置(`/opt/vector/.env`,权限 600,不入库)

| 变量 | 值(记录用,密钥不写进文档) |
|---|---|
| `QDRANT_API_KEY` | `openssl rand -hex 24` 生成,2C2G `.env` 的 `BOT_QDRANT_API_KEY` 与它一致 |
| `QDRANT_IMAGE` | `qdrant/qdrant@sha256:2cbc4543e574deb7df55e41eea0acfe577765ed5c3eebd850e9b6000466aeb23` |
| `EMBEDDING_IMAGE` | `ghcr.io/huggingface/text-embeddings-inference@sha256:83cf30c2b32dcea10a2f09f51ee6728c10b7d25195cbe4927b8baa3d50c32024` |
| `EMBEDDING_MODEL` | `BAAI/bge-m3` |

- 镜像引用一律 `@sha256:` digest(与 `scripts/check_image_pins.py` 同口径);`latest` tag 只用来拉,事实是 digest。
- 模型缓存 `/opt/vector/models`(TEI 的 `/data`),通过 `huggingface_hub.snapshot_download` 从
  `hf-mirror.com` 灌入后补齐缺失的小文件(见 `deploy/vector/README.md`)。
- **内存**:bge-m3 fp32 ONNX 权重 ~2.2GB,warmup 时 RSS 会推到 ~4–5GB;设计稿原定
  `mem_limit: 2560m` 实测被 cgroup OOM-kill(容器 ~12s 重启一次),5g 也不够。最终
  `mem_limit: 5800m` + `--max-batch-tokens 2048 --max-client-batch-size 16`,稳态 RSS ~2.5GB。
  停旧压测栈后整机可用 ~6GB,这个上限不要再往下调。
- Qdrant `mem_limit: 1536m`(稳态 < 100MB)。

## 3. 2C2G 生产侧配置(留给人验;本会话不得 ssh 生产)

`.env` 增加:

```
BOT_QDRANT_URL=https://vector.shiliu153.cn
BOT_QDRANT_API_KEY=<4C8G /opt/vector/.env 里的 QDRANT_API_KEY>
BOT_QDRANT_ALLOWED_HOSTS=vector.shiliu153.cn
BOT_EMBEDDING_ALLOWED_HOSTS=embed.shiliu153.cn
```

运营台 `/ops/bots/embedding/` 填 `BotEmbeddingConfig`:`base_url=https://embed.shiliu153.cn/v1`、
`model=bge-m3`、`dimensions=1024`、api_key 留空(该服务不校验 key)或填任意占位值,保存后
「测试连接」应通过。改完 `.env` 需要重启 web / worker。

## 4. 运维命令(4C8G 上)

```bash
cd /opt/vector
docker compose --env-file .env ps                 # 看两个容器
docker compose --env-file .env logs --tail 50 embeddings
docker compose --env-file .env restart embeddings
docker stats --no-stream --format '{{.Name}} {{.MemUsage}}'
```

**证书续期**:certbot 用 webroot(`/www/wwwroot/acme`,80 端口的 `/.well-known/acme-challenge/`)
签发,证书在 `/etc/letsencrypt/live/<domain>/`。续期:重跑签发容器 `renew` 后,把新证书复制到
宝塔路径并 `nginx -s reload`:

```bash
docker run --rm --network host -v /www/wwwroot/acme:/var/www/acme \
  -v /etc/letsencrypt:/etc/letsencrypt certbot/certbot renew --quiet
for d in embed.shiliu153.cn vector.shiliu153.cn; do
  cp /etc/letsencrypt/live/$d/fullchain.pem /www/server/panel/vhost/cert/$d/fullchain.pem
  cp /etc/letsencrypt/live/$d/privkey.pem   /www/server/panel/vhost/cert/$d/privkey.pem
done
nginx -t && nginx -s reload
```
(把这条命令挂到 cron 即可自动化续期;证书 90 天有效。)

## 5. 验收记录(2026-12-22,本机执行)

- 4C8G 盘点:Docker 26.1.4 / compose v2.28.1;4 vCPU / 7462MB 内存 / 40G 盘(18G 可用);
  旧 `chatapp-*` 容器全部停止并移除(卷保留),`soak-bench` 也停止;宝塔 nginx 80 端口仍在。
- `GET http://127.0.0.1:6333/collections`(带 api-key)→ `{"result":{"collections":[]},"status":"ok"}`。
- `POST http://127.0.0.1:8100/v1/embeddings`(`bge-m3`)→ 向量长度 **1024**。
- 公网:`POST https://embed.shiliu153.cn/v1/embeddings` → 200,`model=BAAI/bge-m3`,**1024 维**;
  `GET https://vector.shiliu153.cn/collections`(带 `api-key`)→ 200;不带 key → 401;
  `http://embed.shiliu153.cn/...` → 301 到 https。
- DNS:`embed.shiliu153.cn` / `vector.shiliu153.cn` A → `47.120.53.113`(阿里云 alidns,TTL 600)。

### 后端接入复核

使用项目的 `build_embeddings`、出站守卫和合成输入「测试」访问上述 TEI 端点，得到 1024 维向量。
2026-12-22 晚补做真实链路评测：本地评测库导入夹具语料 → `build_embeddings` + `GuardedTransport`
连 4C8G Qdrant 建集合 `bot_knowledge_bge_m3_1024` → `bot_knowledge eval` 真实向量检索：
holdout Recall@3 12/12、拒答 12/12（详见[帮助知识库手册 §6](bot-knowledge.md)）。
过程中发现并修掉：`qdrant-client` 的 URL 不带端口时回落到 6333（4C8G 只开 443）→ `get_qdrant_client`
显式按协议补端口。生产 2C2G 的 `.env` 与 `BotEmbeddingConfig` 仍是留给人验；存量记忆
`--from-legacy` 迁移计数待生产停写窗口核对。评测用的夹具集合 `bot_knowledge_bge_m3_1024`
跑完已删除（Qdrant 当前无集合）。

## 6. 离线迁移旧记忆

旧版 `bot_memory_v1` 使用一维占位向量，新版 `bot_memory` 使用 1024 维余弦向量。
在切换前停写，核对清空待办与快照时间，确保快照没有包含之后应删除的内容。
将旧集合快照按原名恢复到目标 Qdrant，保留独立备份。在已获准处理该数据的环境中，从 `chatapp/` 执行以下命令。

```bash
python manage.py bot_memory_reembed --from-legacy --dry-run
python manage.py bot_memory_reembed --from-legacy --batch-size 64
python manage.py bot_memory_reembed --from-legacy --dry-run
```

- 试跑只读集合，通过合成查询确认嵌入维度。正式执行分页读取旧集合，保留点 ID 和 payload，跳过目标已存在的 ID。
  TEI 单次最多接收 16 条，客户端在批次内拆分请求。
- 核对首轮 `failed=0`、复查 `missing=0` 和两侧点数。未对齐时先排查失败记录，保持停写，在同一快照上重跑。
  恢复业务写入后禁止从旧快照重复导入，以免恢复已删除记忆。
- 全新部署可直接运行 `python manage.py bot_memory_reembed` 建立目标集合。
  不带 `--from-legacy` 时只处理目标集合内的缺失向量。

## 7. 回滚

停 4C8G 两个容器(`cd /opt/vector && docker compose down`,卷保留)即回到「无向量检索」:
长期记忆降级为空、知识问答回固定提示,聊天按近轮 + 摘要继续;恢复后再起容器并重跑
`bot_memory_reembed` 与知识发布。2C2G 侧把 `.env` 的四个 `BOT_*` 变量删掉并重启即可回退到
「白名单为空 fail-closed」的状态(embedding / Qdrant 调用会被守卫拒绝并降级)。
