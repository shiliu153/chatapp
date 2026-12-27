# AI 搭子迁移到 LangGraph + LangChain — 实施计划

> **给实现者（新会话）：** 本计划是单栈 `backend` 的全面重写，另含一项由主人明确授权的 4C8G 部署。按 Task 顺序执行，每个 Task 结束跑该 Task 的验证命令并提交，再进下一个。不要保留旧自研模块的兼容层。

**Spec:** [2026-12-22-bot-langgraph-migration-design.md](../specs/2026-12-22-bot-langgraph-migration-design.md)

**Goal:** 用 LangGraph `StateGraph` + LangChain 组件替换 AI 搭子的自研编排 / 提示 / 模型 / 检索 / 工具实现；知识库与长期记忆改为向量检索（4C8G 上的 embedding 服务 + Qdrant）；保留全部安全边界、开关、审计与门禁。

**Architecture:** Django + Celery 继续做外壳（去重、去抖、锁、`BotTurn` 状态机、发送）；内层 `bot/agent/` 用 LangGraph 编译每轮一张状态图，节点化安全前置、上下文、向量检索、提示拼装、`ChatOpenAI` 调用、`StructuredTool` 工具步骤、输出过滤与版本复查。4C8G 仅承载 Qdrant 与 TEI embedding 服务。

**Tech Stack:** Django 5.2 LTS + DRF + Celery + Redis + MySQL 8 + `langgraph` + `langchain-core` + `langchain-openai` + `langchain-qdrant` + `langchain-text-splitters` + `qdrant-client` + Pydantic + httpx + Docker（4C8G：Qdrant + `text-embeddings-inference` CPU `BAAI/bge-m3`）。

**验收命令（每 Task 结束前至少跑与改动相关的一条）：**

```bash
cd chatapp && python manage.py test bot --noinput
cd chatapp && python manage.py test --noinput
scripts/verify.sh backend
scripts/verify.sh contract
python scripts/docs_lint.py
python scripts/facts.py --check
python scripts/docs_index.py --check
python scripts/check_image_pins.py --check
```

## Global Constraints

- 一单一条栈：除 Task 1 的 4C8G 部署（主人明确授权）与 `deploy/vector/**` 外，只改 `chatapp/`（backend）与 `docs/`。
- 推之前跑 `scripts/verify.sh backend` 并全绿；不能碰 `deploy/**`（Task 1 的 `deploy/vector/` 例外）；不得 `ssh` 2C2G 生产机。
- 响应路径禁止任何第三方调用；模型 / embedding / Qdrant 只在 Celery `bot` 队列任务里调用。
- 所有出站（模型、embedding、Qdrant）过 `bot/outbound.py`：只允许 HTTPS、主机在对应白名单、解析为公网地址、不跟随重定向；白名单为空 fail-closed。
- 新增 `.py` 必须有模块与函数 docstring；公开函数带参数必须写 `参数说明:`（`docs/standards/python.md`）。
- 不新增/修改 `/api/v1` 接口；`/ops/` 不受 OpenAPI 门禁。改 `/api/v1` 才需要同步分册与生成物。
- 正文不写 A 类裸统计数字；改文档后跑 `python scripts/docs_index.py --write` 与 `python scripts/facts.py --write`。
- 版本号、tag、Release 不动；不碰 `deploy/**`（`deploy/vector/**` 例外）、`flutter/`、`.remember/`、`.env` 真实文件。
- 不引入 LangSmith 或任何外部 tracing；测试用假模型 / 假 embedding / Qdrant 内存模式，不依赖 4C8G。
- 中间结果与临时文件放仓库内 `.tmp/` 或工作区内，不放仓库外。

---

## Task 1: 4C8G 向量平面部署（Qdrant + embedding + TLS）

**Files:**
- Create: `deploy/vector/docker-compose.yml`
- Create: `deploy/vector/README.md`
- Create: `docs/ops/bot-vector-deploy.md`
- Create（在 4C8G 上，不入库）: `/opt/vector/.env`、nginx 站点配置

**Interfaces:**
- Produces: `https://embed.shiliu153.cn/v1/embeddings`（OpenAI 兼容；模型 `bge-m3`，1024 维）；`https://vector.shiliu153.cn`（Qdrant，带 `api-key`）。
- Produces: 4C8G 上 `/opt/vector/.env` 含 `QDRANT_API_KEY`、`QDRANT_IMAGE`、`EMBEDDING_IMAGE`、`EMBEDDING_MODEL`。

- [ ] **Step 1: 盘点 4C8G 主机**

```bash
ssh 47.120.53.113 "hostname; docker --version; docker compose version; free -m | head -2; df -h /; docker ps -a --format '{{.Names}}\t{{.Status}}' | head -20; ss -ltnp | grep -E ':80 |:443 |:6333 |:8100 ' || true"
```

Expected：Docker 26 / compose v2；4C8G 规格 4 vCPU / ~7.4GB；旧 `chatapp-*` 容器存在；80/443 由宝塔 nginx 占用。记下实际输出。

- [ ] **Step 2: 停旧压测栈（保留卷），释放资源**

```bash
ssh 47.120.53.113 "cd /opt/chatapp && docker compose down; docker ps -a --format '{{.Names}}\t{{.Status}}'"
```

Expected：不再有 `chatapp-*` 运行容器；`/opt/chatapp` 数据卷保留。**不要 `down -v`**。确认没有误停宝塔 nginx。

- [ ] **Step 3: 建目录与密钥，拉镜像并记录 digest**

```bash
ssh 47.120.53.113 "install -d -m 700 /opt/vector /opt/vector/qdrant_storage /opt/vector/models"
ssh 47.120.53.113 "test -f /opt/vector/.env || (umask 077; printf 'QDRANT_API_KEY=%s\n' \$(openssl rand -hex 24) > /opt/vector/.env)"
ssh 47.120.53.113 "docker pull qdrant/qdrant:latest && docker pull ghcr.io/huggingface/text-embeddings-inference:cpu-latest && docker inspect --format '{{index .RepoDigests 0}}' qdrant/qdrant:latest ghcr.io/huggingface/text-embeddings-inference:cpu-latest"
```

把两个 digest 写入 `/opt/vector/.env`（`QDRANT_IMAGE=qdrant/qdrant@sha256:...`、`EMBEDDING_IMAGE=ghcr.io/huggingface/text-embeddings-inference:cpu-...@sha256:...`、`EMBEDDING_MODEL=BAAI/bge-m3`）；**compose 里不写裸 tag**（`scripts/check_image_pins.py --check` 会拦）。若 `docker pull` 因境内网络失败，先配置 `/etc/docker/daemon.json` 的 `registry-mirrors` 再重试。

- [ ] **Step 4: 写 `deploy/vector/docker-compose.yml`**

```yaml
services:
  qdrant:
    image: ${QDRANT_IMAGE:?set QDRANT_IMAGE to digest-pinned ref}
    restart: unless-stopped
    environment:
      QDRANT__SERVICE__API_KEY: ${QDRANT_API_KEY:?set QDRANT_API_KEY}
    volumes:
      - /opt/vector/qdrant_storage:/qdrant/storage
    ports:
      - "127.0.0.1:6333:6333"
    mem_limit: 1536m

  embeddings:
    image: ${EMBEDDING_IMAGE:?set EMBEDDING_IMAGE to digest-pinned ref}
    restart: unless-stopped
    environment:
      HF_ENDPOINT: https://hf-mirror.com
    command: ["--model-id", "${EMBEDDING_MODEL:-BAAI/bge-m3}", "--port", "80"]
    volumes:
      - /opt/vector/models:/data
    ports:
      - "127.0.0.1:8100:80"
    mem_limit: 2560m
```

复制到 4C8G `/opt/vector/docker-compose.yml`，然后：

```bash
ssh 47.120.53.113 "cd /opt/vector && docker compose --env-file .env up -d && sleep 30 && docker compose ps"
```

- [ ] **Step 5: 本机验收 Qdrant 与 embedding**

```bash
ssh 47.120.53.113 "curl -s -H \"api-key: \$(grep ^QDRANT_API_KEY /opt/vector/.env | cut -d= -f2)\" http://127.0.0.1:6333/collections"
ssh 47.120.53.113 "curl -s -X POST http://127.0.0.1:8100/v1/embeddings -H 'Content-Type: application/json' -d '{\"model\":\"bge-m3\",\"input\":\"测试\"}' | python3 -c 'import json,sys; d=json.load(sys.stdin); print(len(d[\"data\"][0][\"embedding\"]))'"
```

Expected：Qdrant 返回 `{"result":{"collections":[]}}`；embedding 输出 `1024`。若模型下载慢，查看 `docker compose logs embeddings`。

- [ ] **Step 6: 建 TLS 反代（宝塔 nginx）**

确认 DNS：`dig +short embed.shiliu153.cn` 与 `dig +short vector.shiliu153.cn` 必须都是 `47.120.53.113`；若否，先请主人加 A 记录。写 nginx 站点（宝塔目录 `/www/server/panel/vhost/nginx/`，也可用宝塔面板「反向代理」生成）：

```nginx
# embed.shiliu153.cn → 127.0.0.1:8100
server {
    listen 443 ssl http2;
    server_name embed.shiliu153.cn;
    ssl_certificate     /www/server/panel/vhost/cert/embed.shiliu153.cn/fullchain.pem;
    ssl_certificate_key /www/server/panel/vhost/cert/embed.shiliu153.cn/privkey.pem;
    client_max_body_size 2m;
    location / { proxy_pass http://127.0.0.1:8100; proxy_set_header Host $host; proxy_read_timeout 60s; }
}
# vector.shiliu153.cn → 127.0.0.1:6333
server {
    listen 443 ssl http2;
    server_name vector.shiliu153.cn;
    ssl_certificate     /www/server/panel/vhost/cert/vector.shiliu153.cn/fullchain.pem;
    ssl_certificate_key /www/server/panel/vhost/cert/vector.shiliu153.cn/privkey.pem;
    location / { proxy_pass http://127.0.0.1:6333; proxy_set_header Host $host; proxy_read_timeout 60s; }
}
```

用宝塔 SSL 或 certbot 签发两张证书后 `nginx -t && nginx -s reload`。并确认云安全组放行 443（80 供签发即可），6333/8100 不对外开放。将上面的站点配置与操作步骤写进 `deploy/vector/README.md` 与 `docs/ops/bot-vector-deploy.md`。

- [ ] **Step 7: 从公网验证（开发机执行）**

```bash
curl -s -X POST https://embed.shiliu153.cn/v1/embeddings -H 'Content-Type: application/json' -d '{"model":"bge-m3","input":"测试"}' | python -c "import json,sys; print(len(json.load(sys.stdin)['data'][0]['embedding']))"
curl -s -H "api-key: $QDRANT_API_KEY" https://vector.shiliu153.cn/collections
```

Expected：`1024` 与 Qdrant 200 JSON。把实际 host / 模型 / 维度 / 验收输出写入 `docs/ops/bot-vector-deploy.md`。

- [ ] **Step 8: 提交**

```bash
git add deploy/vector docs/ops/bot-vector-deploy.md
git commit -m "feat(backend): 4C8G 部署向量平面（Qdrant + TEI bge-m3）"
```

---

## Task 2: 依赖、配置与 `BotEmbeddingConfig`

**Files:**
- Modify: `chatapp/requirements.txt`
- Modify: `chatapp/config/settings.py`
- Modify: `chatapp/.env.example`
- Modify: `chatapp/bot/models.py`
- Create: `chatapp/bot/migrations/0011_botembeddingconfig.py`
- Modify: `chatapp/bot/ops_views.py`、`chatapp/ops/urls.py`、`chatapp/ops/templates/ops/`（新增 embedding 配置页）
- Test: `chatapp/bot/test_embedding_config.py`

**Interfaces:**
- Produces: `BotEmbeddingConfig`（单例语义的配置行，字段见下）；`BotEmbeddingConfig.decrypt_key() -> str`。
- Produces: settings `BOT_EMBEDDING_ALLOWED_HOSTS: frozenset[str]`、`BOT_QDRANT_ALLOWED_HOSTS: frozenset[str]`、`BOT_QDRANT_TIMEOUT: float`。
- Produces: ops 路由 `path("bots/embedding/", ...)` 与保存 / 测试连接动作。

- [ ] **Step 1: 加依赖并安装**

在 `chatapp/requirements.txt` 末尾追加（以实际解析到的稳定版写下限与上限）：

```
langgraph>=1.0,<2
langchain-core>=1.0,<2
langchain-openai>=1.0,<2
langchain-qdrant>=1.0,<2
langchain-text-splitters>=1.0,<2
qdrant-client>=1.15,<2
pydantic>=2.7,<3
httpx>=0.27,<1
```

运行 `chatapp/.venv/Scripts/python.exe -m pip install -r chatapp/requirements.txt`，记下实际版本。

- [ ] **Step 2: 写失败测试 `chatapp/bot/test_embedding_config.py`**

至少覆盖：
1. `test_save_encrypts_key_and_never_echoes_plaintext` —— 保存后 `api_key_cipher != 明文`，`str(config)` 不含明文。
2. `test_allowlist_empty_is_fail_closed_in_production` —— `DEBUG=False` 且 `BOT_EMBEDDING_ALLOWED_HOSTS` 空时保存返回 400。
3. `test_private_or_http_base_url_is_rejected` —— `http://...` 与内网地址被拒。
4. `test_single_default_constraint_keeps_one_row` —— 只允许一条默认。
5. `test_ops_permission_reuses_model_admin_policy` —— 非授权员工被拒并审计。

用 `django.test.override_settings` 控制白名单与 `DEBUG`；不联网。

- [ ] **Step 3: 实现模型 + 配置 + 迁移**

`chatapp/bot/models.py` 新增（与 `BotModelConfig` 同风格，`is_default` 唯一由服务层保证）：

```python
class BotEmbeddingConfig(models.Model):
    """向量检索的 embedding 配置（单例语义）：地址、模型、维度与加密密钥。"""

    base_url = models.CharField("embedding base_url", max_length=200)
    api_key_cipher = models.TextField("API key(密文)", blank=True)
    model = models.CharField("模型", max_length=64)
    dimensions = models.PositiveSmallIntegerField("向量维度", default=1024)
    timeout_seconds = models.FloatField("超时(秒)", default=10.0)
    enabled = models.BooleanField("启用", default=True)
    is_default = models.BooleanField("默认配置", default=False)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="bot_embedding_configs_updated")
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        ordering = ["-is_default", "-updated_at"]
        constraints = [models.UniqueConstraint(fields=["is_default"], condition=Q(is_default=True),
                                               name="uniq_default_bot_embedding")]
```

用 `python manage.py makemigrations bot` 生成 `0011_botembeddingconfig.py`；`config/settings.py` 按现有 helper 风格加：

```python
BOT_EMBEDDING_ALLOWED_HOSTS = frozenset(
    h.strip().lower() for h in os.getenv("BOT_EMBEDDING_ALLOWED_HOSTS", "").split(",") if h.strip())
BOT_QDRANT_ALLOWED_HOSTS = frozenset(
    h.strip().lower() for h in os.getenv("BOT_QDRANT_ALLOWED_HOSTS", "").split(",") if h.strip())
BOT_QDRANT_TIMEOUT = float(os.getenv("BOT_QDRANT_TIMEOUT", "10"))
```

`.env.example` 加对应注释与空值。`ops_views.py` 仿 `bot_models` 加 `bot_embedding`、`bot_embedding_save`、`bot_embedding_test` 三个视图与模板；保存前用 `outbound.validate_base_url(base_url, allowed_hosts=settings.BOT_EMBEDDING_ALLOWED_HOSTS)` 校验；测试连接只入队/直接探一次 `/v1/models` 或跳过（实现为可选）。

- [ ] **Step 4: 跑测试并提交**

```bash
cd chatapp && python manage.py test bot.test_embedding_config --noinput
python scripts/verify.sh backend
git add chatapp/requirements.txt chatapp/config/settings.py chatapp/.env.example chatapp/bot/models.py chatapp/bot/migrations/0011_botembeddingconfig.py chatapp/bot/ops_views.py chatapp/ops/urls.py chatapp/ops/templates/ops chatapp/bot/test_embedding_config.py
git commit -m "feat(backend): BotEmbeddingConfig 与向量检索配置"
```

---

## Task 3: 出站守卫泛化 + LangChain 模型 / embedding 工厂

**Files:**
- Modify: `chatapp/bot/outbound.py`
- Create: `chatapp/bot/agent/__init__.py`
- Create: `chatapp/bot/agent/models.py`
- Test: `chatapp/bot/test_agent_models.py`

**Interfaces:**
- Consumes: `BotModelConfig`、`BotEmbeddingConfig`、`outbound`。
- Produces:
  - `outbound.validate_base_url(base_url: str, *, allowed_hosts: frozenset[str]) -> str`（缺省参数保持向后兼容，旧调用继续按 `BOT_LLM_ALLOWED_HOSTS`）。
  - `agent.models.guarded_httpx_client(allowed_hosts: frozenset[str], timeout: float) -> httpx.Client`（不跟随重定向；发请求前按 DNS 解析检查公网地址）。
  - `agent.models.build_chat_model(config, budget=None) -> ChatOpenAI`。
  - `agent.models.build_embeddings(config=None) -> OpenAIEmbeddings`。
  - `agent.models.probe_chat_model(config) -> tuple[bool, str]` 与 `agent.models.verify_native_tools(config) -> bool`。

- [ ] **Step 1: 写失败测试 `chatapp/bot/test_agent_models.py`**

覆盖：
- 白名单为空在生产 fail-closed（保存与请求都被拒）。
- 解析到内网 / 回环 / 元数据地址被拒；`http://` 被拒；主机不在白名单被拒。
- `build_chat_model` 实际构造 `ChatOpenAI`（`model`、`base_url`、`timeout`、`max_retries=0` 来自配置 / 预算；密钥为解密后的值，`str` 不泄露）。
- `build_embeddings` 指向 `BotEmbeddingConfig.base_url` 且 `model`/`dimensions` 正确；`check_embedding_ctx_length=False`。
- 注入的 `httpx.MockTransport` 验证请求不跟随重定向、`Authorization` 头仅在允许主机发出。

- [ ] **Step 2: 泛化 `outbound.py`**

把 `validate_base_url` 改成接受 `allowed_hosts`（默认 `settings.BOT_LLM_ALLOWED_HOSTS`），保留原 `reason` 短码与异常类型；`validate_host` / `validate_ip` 抽成可复用函数。新增 embedding / Qdrant 的白名单调用点，不改变旧函数默认行为。

- [ ] **Step 3: 写 `agent/models.py`**

```python
def build_chat_model(config, budget=None):
    """按 BotModelConfig 构造 ChatOpenAI。超时按预算剩余时间收紧，max_retries=0。"""
    client = guarded_httpx_client(frozenset(settings.BOT_LLM_ALLOWED_HOSTS),
                                  timeout=_timeout_for(config, budget))
    return ChatOpenAI(model=config.chat_model, base_url=config.chat_base_url,
                      api_key=decrypt_secret(config.chat_api_key_cipher),
                      temperature=config.temperature, max_tokens=config.max_output_tokens,
                      timeout=_timeout_for(config, budget), max_retries=0, http_client=client)

def build_embeddings(config=None):
    """按 BotEmbeddingConfig 构造 OpenAIEmbeddings（指向 4C8G /v1/embeddings）。"""
    cfg = config or BotEmbeddingConfig.objects.filter(is_default=True, enabled=True).first()
    if cfg is None:
        raise LlmUnavailable("embedding 未配置")
    return OpenAIEmbeddings(base_url=cfg.base_url, api_key=decrypt_secret(cfg.api_key_cipher) or "not-needed",
                            model=cfg.model, check_embedding_ctx_length=False,
                            timeout=cfg.timeout_seconds,
                            http_client=guarded_httpx_client(frozenset(settings.BOT_EMBEDDING_ALLOWED_HOSTS), cfg.timeout_seconds))
```

`guarded_httpx_client` 使用 `httpx.Client(follow_redirects=False, timeout=..., transport=...)`；在 transport 发送前对目标 URL 调 `outbound.validate_base_url(..., allowed_hosts=...)`，拒绝即抛 `httpx.HTTPError` 或自定义异常，由调用方映射为 `LlmUnavailable`。`probe_chat_model` 可调用 `ChatOpenAI` 的 `invoke([HumanMessage("ping")])` 或 `models.list`；`verify_native_tools` 用一次带 `bind_tools` 的探针并检查返回的 `tool_calls`。

注意：`bot/llm.py` 暂时仍被旧 `tasks.py` 使用，Task 9 删除；本 Task 只新增新模块与测试，不切换 `tasks.py`。

- [ ] **Step 4: 跑测试并提交**

```bash
cd chatapp && python manage.py test bot.test_agent_models --noinput
git add chatapp/bot/outbound.py chatapp/bot/agent chatapp/bot/test_agent_models.py
git commit -m "feat(backend): LangChain 模型与 embedding 工厂及出站守卫"
```

---

## Task 4: `TurnState` + LangChain 提示拼装 + 提示隔离测试

**Files:**
- Create: `chatapp/bot/agent/state.py`
- Create: `chatapp/bot/agent/prompts.py`
- Test: `chatapp/bot/test_agent_prompt.py`

**Interfaces:**
- Produces: `TurnState`（`TypedDict`，字段见 spec §4.1）、`TurnBudget`（`for_binding` / `remaining` / `can_call_model` / `take_model_call` / `io_timeout`）、`TurnResult` 数据类。
- Produces: `agent.prompts.build_messages(...) -> list[BaseMessage]`、`build_proactive_messages(...)`、`parse_reply`、`parse_source_ids`、`parse_bubbles`、`estimate_tokens`、`escape_data`。

- [ ] **Step 1: 写测试（移植并改写 `test_agent_p0.py::PromptIsolationTests`）**

必须验证：
- `SystemMessage` 只含受控策略与审核人设，不含画像 / 记忆 / 摘要 / 用户原话 / 检索片段 / 工具结果。
- 上述用户衍生内容各自作为独立 `HumanMessage` 数据消息，带来源标签与转义；注入的闭合标签被转义。
- 近轮对话历史也转义在数据消息中；主动消息同样隔离。
- 超预算裁剪顺序：先近轮、再检索记忆、摘要；人设与护栏不裁。
- `parse_reply` / `parse_source_ids` / `parse_bubbles` 覆盖正常、空、畸形、含 URLs。

- [ ] **Step 2: 实现 state.py**

`TurnBudget` 从旧 `orchestrator.py` 移植（字段：`started_at`、`enhanced`、`deadline_seconds`、`reserve_seconds`、`max_model_calls`、`model_calls`；方法 `for_binding`、`remaining`、`can_call_model`、`take_model_call`、`io_timeout`、`attempts`）。`TurnState` 与 `TurnResult` 按 spec 表字段定义，类型用 `TypedDict(total=False)` 与 `dataclass`。

- [ ] **Step 3: 实现 prompts.py**

关键约定：

```python
system = SystemMessage(content=_system_prompt(persona, policy, now_line))
data_msgs = [
    HumanMessage(content=_data_message("profile", card_text)),
    HumanMessage(content=_data_message("memory", memory_text)),
    HumanMessage(content=_data_message("summary", summary_text)),
    HumanMessage(content=_data_message("knowledge", knowledge_text)),   # 仅 evidence 时
]
history = [*_history_messages(turns), HumanMessage(content=f"<user_message>{escape_data(user_text)}</user_message>")]
```

`_data_message(kind, text)` 用代码块标签与闭合标签转义；`escape_data` 转义 `</data`、``` 等；`build_messages` 返回完整消息数组并返回估算 token 统计。保持与旧测试同样语义的确定性（同输入相同消息）。

- [ ] **Step 4: 跑测试并提交**

```bash
cd chatapp && python manage.py test bot.test_agent_prompt --noinput
git add chatapp/bot/agent/state.py chatapp/bot/agent/prompts.py chatapp/bot/test_agent_prompt.py
git commit -m "feat(backend): LangGraph 状态类型与 LangChain 提示拼装"
```

---

## Task 5: LangGraph 状态图（无工具路径）与 `run_turn`

**Files:**
- Create: `chatapp/bot/agent/graph.py`
- Create: `chatapp/bot/agent/nodes/__init__.py`、`nodes/gates.py`、`nodes/context.py`、`nodes/retrieval.py`、`nodes/generation.py`、`nodes/finalize.py`
- Test: `chatapp/bot/test_agent_graph.py`

**Interfaces:**
- Consumes: `state.py`、`prompts.py`、`models.build_chat_model`、`safety`、`revisions`、`services`、`knowledge` 的领域函数（Task 7 前先用可注入 fake）。
- Produces: `build_graph(*, retriever=None, memory_fn=None, model=None, knowledge_module=None)` 与 `run_turn(binding, turn, *, config, budget=None, model=None) -> TurnResult`。
- 节点函数签名为 `def node(state: TurnState) -> TurnState`（或返回增量 dict）；边由 `graph.add_conditional_edges` 按状态字段路由。

- [ ] **Step 1: 写失败测试 `chatapp/bot/test_agent_graph.py`**

测试用假模型（`FakeChatModel` 实现 `BaseChatModel` 或注入 `RunnableLambda`）与内存假检索。至少：
1. `test_pass_to_final_and_bubbles` —— 正常一轮：`precheck → load_context → retrieve_memory → retrieve_knowledge(chat) → compose → call_model → finalize → output_filter → commit_check → final`。
2. `test_crisis_skips_model` —— 危机命中时不调用模型，返回固定文案，状态 `final`，并带 guard 事件信息；模型调用计数为 0。
3. `test_no_evidence_skips_model` —— `retrieve_knowledge` 返回 `no_evidence` 时不调模型，回固定提示。
4. `test_meta_hit_regenerates_once_then_safe_fallback` —— 自曝时重生成一次；两次命中用安全句；验证模型调用 ≤ 2。
5. `test_budget_expired_after_crisis_returns_stale_or_failed` —— 预算耗尽节点返回 `stale`/`failed`，不发送。
6. `test_revision_changed_discards_candidate` —— 生成期间 `memory_revision` 加一：返回 `stale`，bubbles 为空。
7. `test_unbind_during_generation_skips` —— 绑定被关闭：`stale` / `skip_reason="unbound"`，不发消息。
8. `test_graph_has_all_expected_nodes` —— `build_graph().get_graph().nodes` 包含 `precheck/load_context/retrieve_memory/retrieve_knowledge/compose/call_model/finalize/output_filter/commit_check`；`recursion_limit` 合理（如 25）。

- [ ] **Step 2: 实现节点**

- `gates.py::precheck`：调用 `safety.detect_crisis` / `safety.classify_probe`（现有规则逻辑保留，只在模块边界调用）；产出 `guard`、`guard_reply`、`guard_event`，走条件边到 `fixed_reply` 或 `load_context`。
- `context.py::load_context`：从 `BotTurn` 取近轮（按 `BOT_CONTEXT_TURNS`）、跨会话摘要（受 `memory` 开关约束），复查 `memory_revision`（`revisions`）。
- `retrieval.py::retrieve_memory` / `retrieve_knowledge`：调用注入的 `memory_fn` / `knowledge_module.retrieve`（Task 7/8 接线真实实现）；异常降级为无结果。
- `generation.py::compose` / `call_model` / `regenerate`：调用 `prompts.build_messages` 与 `ChatOpenAI.invoke`；记录 usage 与模型调用计数；异常转 `deferred`（可用时）或 `failed`；工具调用分支在 Task 6 补上。
- `finalize.py::finalize` / `output_filter` / `commit_check`：解析气泡与 mood、自曝检测与重生成（最多一次）、`knowledge.finalize_knowledge_reply` 等价逻辑、发送前复查 revision/knowledge version/绑定状态。
- `fixed_reply` 节点：设置状态 `final`，`bubbles` 为 guard/固定文案。

- [ ] **Step 3: 实现 `graph.py`**

```python
def build_graph(*, retriever=None, memory_fn=None, model=None, knowledge_module=None):
    """构建一轮生成用的 LangGraph StateGraph。"""
    g = StateGraph(TurnState)
    g.add_node("precheck", ...)
    ...
    g.add_edge(START, "precheck")
    g.add_conditional_edges("precheck", route_after_precheck,
                            {"fixed": "fixed_reply", "continue": "load_context"})
    ...
    return g.compile()
```

`run_turn(binding, turn, *, config, budget=None, model=None)` 构造初始 `TurnState`，`invoke`（带 `config={"recursion_limit": 25}`），把最终 state 转成 `TurnResult`。`model` 可注入（测试用）。

- [ ] **Step 4: 跑测试并提交**

```bash
cd chatapp && python manage.py test bot.test_agent_graph --noinput
git add chatapp/bot/agent chatapp/bot/test_agent_graph.py
git commit -m "feat(backend): LangGraph 轮次状态图与 run_turn"
```

---

## Task 6: 工具迁移为 LangChain `StructuredTool` 与工具节点回路

**Files:**
- Create: `chatapp/bot/agent/tools.py`（或 `agent/tools/` 包：`registry.py`、`gateway.py`、`date_diff.py`、`runner.py`）
- Modify: `chatapp/bot/agent/graph.py`、`nodes/generation.py`
- Test: `chatapp/bot/test_agent_tools.py`

**Interfaces:**
- Produces: `TOOLS` 登记表（`ToolSpec`）、`get_tool(name)`、`visible_tools(scenario)`（返回 LangChain `StructuredTool` 列表）、`validate(name, arguments, *, user_text, scenario)`、`execute(spec, arguments, timeout_seconds)`、`claim_step(turn, step, ...)` / `finish_step(...)`。
- Produces: `agent.tools.date_diff.args_schema`（Pydantic 模型）；工具结果以 `ToolMessage` 回填；`BotToolRun` 行不存参数与结果。

- [ ] **Step 1: 写失败测试（移植并改写 `test_agent_p2.py` 的语义）**

至少覆盖：`date_diff` 闰年 / 跨年 / `today` 时区 / 拒绝表达式 / 输出形状；网关拒绝缺字段、未知字段、禁用字段（账号、绑定、凭据、目的地址、手机号、邮箱）、错误类型、未登记工具、错误场景、歧义日期、幻觉年份；`model` 只看到 name/description/参数 Schema；原生 `tool_calls` 解析与并行/嵌套/无效 JSON 判协议错误；每轮最多一个调用、结果回填后关闭工具、协议错误不执行、重复投递不重跑（`BotToolRun` 原子认领）、工具失败/超时只回固定兜底、日志与记录不含原始参数与结果、预算用尽不再发第二次模型请求、未验证模型 / 开关关 / 场景 chat 外不提供工具。

- [ ] **Step 2: 实现 LangChain 工具**

```python
class DateDiffArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: str
    end: str

def _date_diff_tool(start: str, end: str) -> dict:
    # 解析 YYYY-MM-DD 或 today（按 BOT_TOOL_TODAY_TIMEZONE），返回 {"days": N}
    ...

DATE_DIFF = StructuredTool.from_function(
    func=_date_diff_tool, name="date_diff",
    description="计算两个日期相差的天数；参数为 YYYY-MM-DD 或 today。",
    args_schema=DateDiffArgs, handle_tool_error=False,
)
```

`model.bind_tools([DATE_DIFF])` 由 `call_model` 节点按 `_tools_allowed`（enhanced ∧ `config.tools_verified` ∧ scenario == `chat`）决定是否附带。模型返回的 `AIMessage.tool_calls` 只接受单个朴素调用；多于一个 / 嵌套 / 参数 JSON 无效判协议错误。网关 `validate` 仍独立校验（Pydantic validate 前先检查禁用字段键名与用户意图）。执行走 `claim_step`（`BotToolRun` 联合唯一 `(turn, step)`）→ `execute`（含超时）→ `finish_step`；把 `ToolMessage(content=json.dumps(result), tool_call_id=call.id)` 追加到 `messages` 并置 `tools_closed=True`，条件边回 `call_model`。

- [ ] **Step 3: 跑测试并提交**

```bash
cd chatapp && python manage.py test bot.test_agent_tools --noinput
git add chatapp/bot/agent chatapp/bot/test_agent_tools.py
git commit -m "feat(backend): 搭子工具迁移到 LangChain StructuredTool"
```

---

## Task 7: 知识库向量化（切分 / 索引 / 检索 / 引用 / 评测 / 命令）

**Files:**
- Modify: `chatapp/bot/knowledge.py`（删除 BM25 与倒排索引实现；保留文章 / 版本 / 片段 / 发布 / 撤回 / 引用校验 / 固定文案领域函数）
- Create: `chatapp/bot/agent/retrievers.py`（`KnowledgeRetriever`）
- Modify: `chatapp/bot/knowledge_eval.py`
- Modify: `chatapp/bot/management/commands/bot_knowledge.py`
- Modify: `chatapp/bot/agent/nodes/retrieval.py`、`graph.py`（接真实检索）
- Test: `chatapp/bot/test_agent_p1.py`（重写）

**Interfaces:**
- Produces: `KnowledgeRetriever.retrieve(query, *, now=None) -> Retrieval`（`kind` 为 `chat` / `no_evidence` / `evidence`，`chunks` 为 `EvidenceChunk` 列表，带短编号与 `source` 元数据）。
- Produces: `knowledge.build_vector_index(version_key) -> int`（异步任务或命令调用；批量 embedding + upsert；返回片段数）、`knowledge.ensure_collection()`。
- Produces: 命令扩展 `bot_knowledge index [--version-key ...]`（或发布时自动建索引）；`bot_knowledge eval` 继续可跑。

- [ ] **Step 1: 写失败测试（移植 `test_agent_p1.py` 语义）**

覆盖：切分（标题路径保留、目标大小、问答对不拆、例外块合并、重复片段去重）；来源校验（拒绝 URL / 目录 / 二进制、幂等导入、内容变化升版本）；发布 / 撤回 / 回切（撤回立即失去引用资格、缓存版本键、旧缓存清理任务）；检索（产品问题门、PII 最小化、语言 / 受众过滤、无证据、冲突文章、检索不调用模型）；编排（evidence 注入为数据消息并带短编号、缺引用 / 伪造编号回固定提示、模型 URL 拒绝、普通陪聊不注入、检索异常降级、开关关闭保持旧行为、生成中撤回不生成引用）；评测集与命令（发布前必须过评测，评测失败阻断，`withdraw`/`rollback`）。测试用假 embedding 与内存 Qdrant；不访问 4C8G。

- [ ] **Step 2: 改写 `knowledge.py` 的检索部分**

删除 BM25 / 倒排索引 / `tokenize` 中的词面索引函数。`build_index` / `get_index` / `search` 替换为向量索引流程：

```python
def build_vector_index(version_key: str) -> int:
    """为已发布版本的片段建立向量索引：批量 embedding 后 upsert 到 Qdrant。"""
    chunks = publication_chunks(version_key)
    blocks = [Document(page_content=c.text, metadata={"version_key": version_key, "article_id": c.article_id,
                  "article_version": c.version, "seq": c.seq, "title": c.title, "section": c.section,
                  "chunk_hash": c.digest}) for c in chunks]
    store = get_vector_store("knowledge")
    store.add_documents(blocks, ids=[qdrant_point_id(version_key, c) for c in chunks])
    return len(chunks)
```

`get_vector_store("knowledge")` 在 `agent/retrievers.py` 用 `langchain_qdrant.QdrantVectorStore` 构造，集合名由 `BotEmbeddingConfig.dimensions` 与模型名派生（如 `bot_knowledge_bge_m3_1024`），并确保集合存在；Qdrant 客户端地址来自 `BOT_QDRANT_URL`、`BOT_QDRANT_API_KEY`，出站守卫校验主机（`BOT_QDRANT_ALLOWED_HOSTS`）。

切分改用 `langchain_text_splitters.MarkdownHeaderTextSplitter` 与 `RecursiveCharacterTextSplitter`，保持 `(article, version, seq)` 与 `digest_text` 口径；`import_source` 仍落 MySQL `KnowledgeChunk`。`retrieve` 在向量相似度基础上保留产品问题门、PII 最小化、语言受众过滤、无证据/冲突判定与固定提示；`evidence_still_valid` / `valid_sources` / `attach_citations` / `fallback_reply` 继续在 `knowledge.py`。

- [ ] **Step 3: 改 `knowledge_eval.py` 与命令**

`knowledge_eval` 的自动指标改为调用新的 `retrieve`（向量检索在真实环境跑；测试注入假 store）。命令新增 `index` 动作（为当前发布版本或指定 `--article-version` 建索引）；`publish` 时先建索引再跑评测，评测不达标不切换发布版本。评测阈值：保留 `REQUIRED_RECALL_AT_3 = 0.90`、`REQUIRED_REFUSAL_ACCURACY = 0.95`，在真实 embedding 上复标并记录到 `docs/ops/bot-knowledge.md`。

- [ ] **Step 4: 跑测试并提交**

```bash
cd chatapp && python manage.py test bot.test_agent_p1 --noinput
git add chatapp/bot/knowledge.py chatapp/bot/knowledge_eval.py chatapp/bot/management/commands/bot_knowledge.py chatapp/bot/agent chatapp/bot/test_agent_p1.py
git commit -m "feat(backend): 帮助知识库改为 LangChain 向量 RAG"
```

---

## Task 8: 长期记忆向量化 + `bot_memory_reembed`

**Files:**
- Modify: `chatapp/bot/memory.py`（删除字符 bigram 检索与 payload-only 实现；保留对外函数签名）
- Create: `chatapp/bot/management/commands/bot_memory_reembed.py`
- Modify: `chatapp/bot/purge.py`、`chatapp/bot/ops_views.py`（如引用内部实现）
- Modify: `chatapp/bot/agent/nodes/retrieval.py`
- Test: `chatapp/bot/test_memory.py`（重写）

**Interfaces:**
- Produces: 保留 `memory.memory_enabled`、`memory.retrieve(binding, query, now=None) -> MemoryContext`、`save_memory(binding, item, now=None)`、`patch_card`、`load_card`、`list_memories`、`delete_memory`、`forget`、`clear`、`clear_binding`、`prune_binding`、`find_similar` 等对外名字与返回形状。
- Produces: `bot_memory_reembed` 管理命令：`--dry-run`、`--batch-size`、`--limit`；可重入、输出成功/失败/跳过计数。

- [ ] **Step 1: 写失败测试（基于假 embedding + 内存 Qdrant）**

覆盖：相关记忆排在无关记忆前（向量相似度 + 显著度/时间重排）、`pinned` 置顶、过期过滤、card 单独加载；写入 `content_hash` 精确合并、相似度 > 0.85 模糊合并、内容截断与打码、prune 保留 pinned、delete 后读不到、clear 清空、forget 标记过期；Qdrant 不可用降级（retrieve 返回空、write 返回 unavailable、clear 抛错保留 pending）；开关关闭零调用；记忆抽取、摘要、会话整合、`extract_memory` 对 revision 的复查；记忆 API 分页/删除/清空仍走 `memory` 模块；`bot_memory_reembed` 的 dry-run / 幂等 / 失败计数。

- [ ] **Step 2: 重写 `memory.py`**

- 存储：`QdrantVectorStore`（collection `bot_memory`），向量用 `build_embeddings()`；`QdrantClient` 由 `BOT_QDRANT_URL` / `BOT_QDRANT_API_KEY` 构造，经出站守卫。
- 写入：`mask → truncate → embed → exact hash 去重（payload filter content_hash）→ 向量相似度 > 0.85 模糊合并 → upsert（点 id 保持 UUID 字符串）`。
- 检索：`similarity_search_with_score(query, k=BOT_MEMORY_TOP_K, filter=binding ∧ not expired ∧ kind)` → 用现有显著度/时间公式重排 → `pinned` 与低相似度回退逻辑。
- 降级：捕获 embedding / Qdrant 异常映射为 `MemoryUnavailable` / 空上下文，保留现有异常语义。
- 删除所有 bigram / BM25 / InMemoryStore 打分实现；测试用假 store 通过 `set_store` 注入（保留测试注入口，但生产实现只走 Qdrant）。

- [ ] **Step 3: 写 `bot_memory_reembed` 命令**

```python
class Command(BaseCommand):
    help = "把存量 payload-only 记忆点重新生成向量并写回（幂等、可 dry-run）"
    def handle(self, *args, **opts):
        # scroll 全部 bot_memory 点 → 取 content → build_embeddings().embed_documents([...])
        # → client.update_vectors / upsert（保留 payload 与点 id）
```

实现：`--dry-run` 只统计缺向量 / 可处理点数；`--batch-size` 默认 64；异常记录失败数不中断；结束打印 `scanned/updated/skipped/failed`。测试用内存 Qdrant 验证幂等（第二次 updated=0）与 dry-run 不改数据。

- [ ] **Step 4: 接回图并跑测试**

`agent/nodes/retrieval.py` 调用真实 `memory.retrieve`，`services.mark_seen` 等 Redis 逻辑保持。跑 `bot.test_memory` 并提交。

```bash
cd chatapp && python manage.py test bot.test_memory --noinput
git add chatapp/bot/memory.py chatapp/bot/management/commands/bot_memory_reembed.py chatapp/bot/agent chatapp/bot/test_memory.py
git commit -m "feat(backend): 长期记忆改为 LangChain Qdrant 向量检索"
```

---

## Task 9: 任务层切换、结构化输出链与删除旧模块

**Files:**
- Create: `chatapp/bot/agent/chains.py`
- Modify: `chatapp/bot/tasks.py`、`chatapp/bot/ops_views.py`、`chatapp/bot/views.py`、`chatapp/bot/internal.py`（仅 import 与调用适配）
- Delete: `chatapp/bot/orchestrator.py`、`chatapp/bot/prompt.py`、`chatapp/bot/llm.py`、`chatapp/bot/tools.py`
- Rewrite: `chatapp/bot/test_agent_p0.py`、`test_agent_p2.py`、`chatapp/bot/tests.py`（与 bot 相关的类）、`test_import.py`（仅保留不依赖旧模块的用例）

**Interfaces:**
- Consumes: `agent.run_turn`、`agent.chains`、`agent.models.probe_chat_model`、`agent.tools`。
- Produces: `handle_turn` / `_respond` 通过 `run_turn` 获得 `TurnResult`；`probe_llm` 用新模型工厂；`extract_memory` / `summarize_session` / `proactive_checkin` / output 纠偏 / 知识门类改用 `chains.py`。

- [ ] **Step 1: 重写 `agent/chains.py`**

```python
class ExtractedMemory(BaseModel):
    content: str
    kind: str
    confidence: float

class ExtractionResult(BaseModel):
    memories: list[ExtractedMemory] = []
    card: dict = {}
    crisis: bool = False
```

用 `model.with_structured_output(ExtractionResult)`（模型不支持时回退 `JsonOutputParser` + 宽容解析，保持旧 `parse_json_object` 语义）；摘要、主动消息、纠偏同样用 chains 实现，均不提供工具。每个函数保留 docstring 与 `参数说明:`。

- [ ] **Step 2: 改 `tasks.py`**

- `_respond`：安全前置与事件记录仍在任务层还是图内，按 Task 5 实现为准，但对外行为不变；改为调用 `run_turn(binding, turn, config=config, budget=budget)`，把 `TurnResult` 映射到原有发送 / 终态 / 用量 / 情绪 / 记忆抽取流程。
- `probe_llm` 调 `probe_chat_model`，保留 Redis 探针键与 3 次失败判不可用；`bot_tools verify` 调 `verify_native_tools`。
- `extract_memory` / `summarize_session` / `proactive_checkin` 改用 `chains`；记忆版本复查、开关、`purge` 逻辑保持不变。
- 删除 `from . import orchestrator, prompt, llm, tools` 及全部旧调用；检查所有 `views.py` / `ops_views.py` / 管理命令的 import。

- [ ] **Step 3: 删除旧文件并重写测试**

```bash
git rm chatapp/bot/orchestrator.py chatapp/bot/prompt.py chatapp/bot/llm.py chatapp/bot/tools.py
```

重写 `test_agent_p0.py`（安全前置不调模型、提示隔离、预算、记忆版本、抽取 revision）、`test_agent_p2.py`（工具网关与调用，使用 `agent.tools`）、`tests.py` 中 bot 相关类（模型配置、探针、出站守卫、运营台、crypto、persona lint、seed、probe）；确保 `rg "bot\.orchestrator|from \. import .*orchestrator|bot\.llm|bot\.prompt|bot\.tools" chatapp` 无结果。

- [ ] **Step 4: 跑全量 bot 测试并提交**

```bash
cd chatapp && python manage.py test bot --noinput
python scripts/verify.sh backend
git add -A chatapp/bot
git commit -m "refactor(backend): 任务层切换到 LangGraph，删除自研编排模块"
```

---

## Task 10: 4C8G 真实链路验收与数据迁移

**Files:**
- No code changes (except docs/ops updates if values differ)
- Modify: `docs/ops/bot-vector-deploy.md`（补充验收记录）
- 留给人验：2C2G 生产 `.env` 配置与重启

- [ ] **Step 1: 配置测试环境 / 2C2G 生产参数（留给人验的部分照实写）**

在可访问后端的环境（开发机 `.env` 或测试环境）设置：

```
BOT_QDRANT_URL=https://vector.shiliu153.cn
BOT_QDRANT_API_KEY=<4C8G /opt/vector/.env 里的值>
BOT_QDRANT_ALLOWED_HOSTS=vector.shiliu153.cn
BOT_EMBEDDING_ALLOWED_HOSTS=embed.shiliu153.cn
```

运营台创建 `BotEmbeddingConfig`：`base_url=https://embed.shiliu153.cn/v1`、`model=bge-m3`、`dimensions=1024`，测试连接成功。然后运行 `python manage.py shell -c "from bot.agent.models import build_embeddings; print(len(build_embeddings().embed_query('测试')))"`，期望 `1024`。

- [ ] **Step 2: 建集合与知识库发布**

```bash
cd chatapp && python manage.py bot_knowledge list
cd chatapp && python manage.py bot_knowledge publish --source bot/data/knowledge/corpus --eval-set bot/data/knowledge/eval_set.json
```

Expected：创建 Qdrant `bot_knowledge_*` 集合；发布前评测通过（记录 Recall@3 / 拒答率到文档）；检索 smoke：

```bash
cd chatapp && python manage.py shell -c "from bot import knowledge; r = knowledge.retrieve('怎么关闭搭子的记忆'); print(r.kind, len(r.chunks))"
```

- [ ] **Step 3: 存量记忆重嵌入与生产迁移**

若 2C2G 生产 Qdrant 有存量点：由主人先导出快照（`POST /snapshots`）并恢复到 4C8G（或用 `curl -X POST 'https://vector.shiliu153.cn/collections/.../snapshots/upload'` 上传），恢复原名为 `bot_memory_v1` 的快照后，在停写窗口运行：

```bash
cd chatapp && python manage.py bot_memory_reembed --from-legacy --dry-run
cd chatapp && python manage.py bot_memory_reembed --from-legacy --batch-size 64
```

Expected：dry-run 列出待处理点数；正式执行 `failed=0`，重跑 `updated=0`（幂等）。对账点数（Qdrant `points_count` 与迁移前一致）。生产 `BOT_QDRANT_URL` / API key / 白名单改动与 web/worker 重启属于 **留给人验**（生产服务器本会话不得 ssh）。

- [ ] **Step 4: 在 4C8G 记录验收输出并提交**

把实际 host、模型、dimension、评测数字、集合名、迁移计数写入 `docs/ops/bot-vector-deploy.md` 与 spec 交付记录；提交。

---

## Task 11: 文档、README 与对外包装

**Files:**
- Modify: `README.md`（§2 改为 LangGraph/LangChain 架构、状态图与节点、向量 RAG、4C8G 部署拓扑；§6 选型表、English Abstract 同步；删除旧 BM25 叙事）
- Modify: `docs/architecture.md`（相应章节：RAG/记忆/编排/工具）
- Modify: `docs/ops/bot-model.md`、`docs/ops/bot-knowledge.md`、`docs/ops/bot-tools.md`（embedding 配置、Qdrant 4C8G、向量索引运维、tools LangChain）
- Modify: `CLAUDE.md`（AI 搭子段落：三层记忆、Qdrant、工具、BOT_AGENT_ENABLED、测试）
- Modify: `docs/superpowers/README.md`（工作面表：新增本 spec / plan 行；旧 bot-agent spec 状态改「被本迁移取代」如需要）
- Generate: `python scripts/docs_index.py --write`、`python scripts/facts.py --write`（如计数变化）

- [ ] **Step 1: 更新 README §2**

用 LangGraph 状态图替换当前「处理链路」图；节点表列出 10 个节点；说明 `ChatOpenAI` / `OpenAIEmbeddings` / `QdrantVectorStore` / `StructuredTool` / `with_structured_output`；给出 4C8G 向量平面部署图（4C8G: TEI bge-m3 + Qdrant；2C2G: Django/Celery）；说明出站守卫与降级。不要写开发阶段 P0/P1/P2 字样，不要写被 `facts.py` 拦的手写统计数字。

- [ ] **Step 2: 更新运维与架构文档**

`docs/ops/bot-knowledge.md` 改为向量检索与评测阈值；`docs/ops/bot-model.md` 增 embedding/Qdrant 配置与 `BotEmbeddingConfig` 运维；`docs/ops/bot-tools.md` 改为 LangChain StructuredTool 口径；`docs/architecture.md` 相应段落与 `CLAUDE.md` 同步；`docs/ops/bot-vector-deploy.md` 保留部署手册。

- [ ] **Step 3: 生成物与门禁**

```bash
python scripts/docs_index.py --write
python scripts/facts.py --write
python scripts/docs_lint.py
python scripts/facts.py --check
python scripts/docs_index.py --check
python scripts/verify.sh contract
git add README.md CLAUDE.md docs
git commit -m "docs: AI 搭子改为 LangGraph + LangChain 向量 RAG 叙事"
```

---

## Task 12: 全量门禁与收口

- [ ] **Step 1: 全量验证**

```bash
cd chatapp && python manage.py test --noinput
scripts/verify.sh backend
scripts/verify.sh contract
python scripts/check_image_pins.py --check
rg -n "orchestrator|bot\.llm|from \. import .*prompt|from \. import .*tools" chatapp/bot || true
```

Expected：后端测试全绿；`contract` 全绿；`rg` 只允许出现文档 / 注释里的历史提及（不得有 import 或调用）；镜像 digest 门禁绿。

- [ ] **Step 2: 写执行记录**

在 spec 末尾追加「交付记录（日期）」（实现 PR、迁移命令、评测数字、4C8G 验收、留给人验项）；在 plan 末尾追加「执行记录 / 与计划的偏差 / 踩到的坑」。归档动作由主人/后续流程按 `docs/superpowers/README.md` 规则做（交付上线后 `git mv` 到 archive + `docs_index.py --write`），不要提前归档。

- [ ] **Step 3: 收口便签**

若存在留给人验（生产 2C8G `.env` 更新与重启、生产 Qdrant 快照迁移、真实 4C8G 知识评测复核），写入工作区便签板（每条带完整可开工提示词）。

---

## 工单切分与派单（建议）

| 工单 | 栈 | Task | 说明 | 验收命令 |
|---|---|---|---|---|
| **V1** 4C8G 向量平面 | flow / 运维（主人授权） | Task 1 | Qdrant + TEI bge-m3 + TLS | 本机 / 公网 curl 验收 |
| **B1** Agent 框架与向量化 | backend | Task 2–9 | 单栈 `chatapp/`；按 Task 顺序提交 | `scripts/verify.sh backend` |
| **B2** 4C8G 链路验收与文档包装 | backend | Task 10–12 | 含生产配置留给人验 | `scripts/verify.sh backend` + `contract` |

**派单口径：** 每张工单先在 GitHub 开 issue（`.github/ISSUE_TEMPLATE/agent-task.yml`），写清背景 / 可执行验收口径 / 影响面 / 禁止事项 / 该跑哪条栈 / 是否碰 app；评论 `@shiliu655`。生产 2C2G 的 `.env` 改动、重启、快照迁移一律写进「留给人验」。

## 执行记录（2026-12-22）

- Task 1–9 的实现已接入任务层，旧编排、提示、模型和工具模块已移除。输入状态由任务层在图首次调用模型前发送。
- Task 10 已验证 TEI 合成查询。真实帮助评测与远端 Qdrant 写入未执行，线上指标待验。
  发现旧库名和维度都不同，新增 `--from-legacy` 分页导入，保留旧集合和已存在的目标点。
- Task 11 更新架构、知识库、工具和向量服务文档。状态图按实际节点列出，包含纠偏与固定回复分支。
- Task 12 在后端提交 `a3f0109c` 对应的代码上运行 `scripts/verify.sh backend --keep-deps` 与 `scripts/verify.sh contract`，两者均通过。
  旧集合导入使用内存 Qdrant 验证试跑、分页、幂等和原始数据保留。
- 待人工验收的工作包括在获准环境完成真实语料评测，核对远端 Qdrant、快照和旧库迁移计数，
确认生产配置与重启窗口，以及检查域名和证书续期任务。操作顺序见[向量服务手册](../../../ops/bot-vector-deploy.md)。

### 2026-12-22 晚 · 补做真实评测（PR #958）

- 分支 rebase 到 `01f27894` 后推远端（`feat/bot-langgraph-migration`），开 PR #958；`scripts/verify.sh backend`
  4/4、`scripts/verify.sh contract` 21/21 绿。
- 真实评测（本地评测库 + 4C8G TEI bge-m3 + Qdrant，夹具语料 46 题）：holdout Recall@3 12/12、
  拒答率 12/12；tune 11/12、10/10。阈值按调参集校准 `MIN_SIMILARITY=0.66`、`RETRIEVAL_MS=3000`
  （评测后已删除 4C8G 上的夹具集合）。
- 修 `get_qdrant_client` 端口：`qdrant-client` URL 无端口默认 6333，4C8G 只开 443；新增单测。
- 仍待人工：2C2G 生产 `.env` / `BotEmbeddingConfig` / 重启；生产 Qdrant 点数与
  `bot_memory_reembed --from-legacy` 迁移计数；人工忠实度；真实帮助文章与阈值重校准。
