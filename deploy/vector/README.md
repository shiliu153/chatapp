# 4C8G 向量平面部署(Qdrant + TEI bge-m3 + TLS)

4C8G 服务器(`47.120.53.113`,4 vCPU / 7.4GB)只承载两件事:

| 服务 | 目录 | 容器 | 本机端口 | 公网入口 |
|---|---|---|---|---|
| Qdrant(向量库) | `/opt/vector/qdrant_storage` | `vector-qdrant-1` | `127.0.0.1:6333` | `https://vector.shiliu153.cn`(带 `api-key`) |
| TEI embedding(bge-m3,1024 维) | `/opt/vector/models` | `vector-embeddings-1` | `127.0.0.1:8100` | `https://embed.shiliu153.cn/v1/embeddings`(OpenAI 兼容) |

- 完整运维手册(验收记录、续证、回滚)见 [docs/ops/bot-vector-deploy.md](../../docs/ops/bot-vector-deploy.md)。
- 旧 `/opt/chatapp` 压测栈已 `docker compose down`(**保留卷**),宝塔 nginx 不停。

## 1. 部署步骤(已在 4C8G 上执行过,重装/迁移照此做)

```bash
# 1) 目录与密钥(权限 700;QDRANT_API_KEY 只写服务端 .env,不进仓库)
install -d -m 700 /opt/vector /opt/vector/qdrant_storage /opt/vector/models
test -f /opt/vector/.env || (umask 077; printf 'QDRANT_API_KEY=%s\n' "$(openssl rand -hex 24)" > /opt/vector/.env)

# 2) 拉镜像并记录 digest(compose 里不写裸 tag)
docker pull qdrant/qdrant:latest
docker pull ghcr.io/huggingface/text-embeddings-inference:cpu-latest
docker inspect --format '{{index .RepoDigests 0}}' qdrant/qdrant:latest ghcr.io/huggingface/text-embeddings-inference:cpu-latest

# 3) 把 digest 与模型名写进 /opt/vector/.env
#    QDRANT_IMAGE=qdrant/qdrant@sha256:...
#    EMBEDDING_IMAGE=ghcr.io/huggingface/text-embeddings-inference@sha256:...
#    EMBEDDING_MODEL=BAAI/bge-m3

# 4) 复制本目录 docker-compose.yml 到 /opt/vector/ 并起容器
scp deploy/vector/docker-compose.yml root@47.120.53.113:/opt/vector/docker-compose.yml
ssh 47.120.53.113 'cd /opt/vector && docker compose --env-file .env up -d'
```

### 模型文件(hf-mirror 下载注意事项)

TEI 自己从 `HF_ENDPOINT` 下载模型时会遇到 hf-mirror 的 307 + 缺 `Content-Range` 报错
(`Header content-range is missing`),导致启动失败。做法是先把 bge-m3 灌进 TEI 的缓存目录
(`/opt/vector/models`,即 compose 里的 `/data`):

1. 用 `huggingface_hub.snapshot_download("BAAI/bge-m3", cache_dir="/data")`(容器里跑,python 3.11)
   拉 `models--BAAI--bge-m3/snapshots/<rev>/` 与 `blobs/`;
2. 再对 `tokenizer_config.json` / `sentence_bert_config.json` / `modules.json` /
   `sentencepiece.bpe.model` / `special_tokens_map.json` 与 `onnx/*` 的对应文件用
   `curl -L https://hf-mirror.com/BAAI/bge-m3/resolve/main/<file>` 补齐到同一个 snapshot 目录;
3. 重启 `vector-embeddings-1`,日志出现 `Warming up model` 并稳定后才对外。

### 内存口径(与原设计稿的偏差)

bge-m3 是 fp32 ONNX 权重 ~2.2GB 的 XLM-R 大模型,TEI ONNX Runtime 的 arena 会把 RSS 推到
~4–5GB:设计稿里的 `mem_limit: 2560m` 实测会被 cgroup OOM-kill(容器 12 秒重启一次),
5g 也不够。最终:停掉旧压测栈后整机可用 ~6GB,`mem_limit: 5800m`,并给 TEI 加
`--max-batch-tokens 2048 --max-client-batch-size 16` 收住激活内存(稳态约 2.5GB)。

## 2. TLS 反代(宝塔 nginx,80/443)

1. 云安全组(`sg-f8ze21kxuabt1tpvplv0`,`cn-heyuan`)放行 TCP 80 / 443(源 `0.0.0.0/0`);
2. DNS A 记录:`embed.shiliu153.cn`、`vector.shiliu153.cn` → `47.120.53.113`;
3. 80 端口先只服务 ACME webroot(`/www/wwwroot/acme`),用 certbot 容器签发两张证:
   `docker run --rm --network host -v /www/wwwroot/acme:/var/www/acme -v /etc/letsencrypt:/etc/letsencrypt \
   certbot/certbot certonly --webroot -w /var/www/acme -d <domain> --non-interactive --agree-tos --register-unsafely-without-email`;
4. 证书复制到宝塔口径 `/www/server/panel/vhost/cert/<domain>/{fullchain,privkey}.pem`;
5. 站点文件 `/www/server/panel/vhost/nginx/embed-vector.conf`(80 → ACME + 301;443 → 反代
   `127.0.0.1:8100` / `127.0.0.1:6333`),`nginx -t && nginx -s reload`。

```nginx
server {
    listen 80;
    server_name embed.shiliu153.cn vector.shiliu153.cn;
    location ^~ /.well-known/acme-challenge/ { root /www/wwwroot/acme; }
    location / { return 301 https://$host$request_uri; }
}
server {
    listen 443 ssl; http2 on;
    server_name embed.shiliu153.cn;
    ssl_certificate     /www/server/panel/vhost/cert/embed.shiliu153.cn/fullchain.pem;
    ssl_certificate_key /www/server/panel/vhost/cert/embed.shiliu153.cn/privkey.pem;
    client_max_body_size 2m;
    location / { proxy_pass http://127.0.0.1:8100; proxy_set_header Host $host; proxy_read_timeout 60s; }
}
server {
    listen 443 ssl; http2 on;
    server_name vector.shiliu153.cn;
    ssl_certificate     /www/server/panel/vhost/cert/vector.shiliu153.cn/fullchain.pem;
    ssl_certificate_key /www/server/panel/vhost/cert/vector.shiliu153.cn/privkey.pem;
    location / { proxy_pass http://127.0.0.1:6333; proxy_set_header Host $host; proxy_read_timeout 60s; }
}
```

6333 / 8100 只绑 `127.0.0.1`,不对外开放。

## 3. 验收

```bash
# 向量服务(公网 HTTPS)
curl -s -X POST https://embed.shiliu153.cn/v1/embeddings \
  -H 'Content-Type: application/json' -d '{"model":"bge-m3","input":"测试"}'
curl -s -H "api-key: $QDRANT_API_KEY" https://vector.shiliu153.cn/collections
```
