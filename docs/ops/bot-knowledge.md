---
状态: 生效中
复核: 每次改帮助知识库命令 / 检索阈值 / 评测集时
---

# 搭子帮助知识库(可引用的帮助)运维手册

审核过的帮助文章按版本切分，用 `OpenAIEmbeddings` 编码后写入 Qdrant。
LangGraph 只在有证据时生成回答，后端校验并附上「依据《标题》· 小节」。
配置见[向量服务手册](bot-vector-deploy.md)，设计见[迁移方案](../superpowers/archive/specs/2026-12-22-bot-langgraph-migration-design.md)。

## 1. 数据与版本

| 对象 | 说明 |
|---|---|
| `KnowledgeArticle` | 文章级状态:`draft` / `published` / `withdrawn`,`published_version` 是当前生效版本,`latest_version` 是已构建的最大版本(含候选) |
| `KnowledgeChunk` | 片段:以 `(article, version, seq)` 唯一定位;`section_path` 是小节路径,`content_digest` 用于去重 |
| `BotTurn.knowledge_version` | 这一轮回答依据的发布版本指纹(空串 = 没用知识库);发送前与重试前都拿它跟当前版本比对 |

- 检索只认 `status=published` 且 `chunk.version == article.published_version` 的片段。
- 发布、撤回和回切后，按全库指纹 `current_version_key()` 重建仍在发布的片段。
  旧版本失去引用资格，旧向量由 `bot.tasks.purge_knowledge_index` 清理。回切后若清理任务迟到，会跳过当前指纹。
- 若日志提示建索引失败，恢复向量服务后在 `chatapp/` 执行 `python manage.py bot_knowledge index`，再复查检索。
  点 ID 由指纹和片段派生，可以重复执行。

## 2. 后台管理命令

以下命令在 `chatapp/` 下执行。

```bash
# 看全部文章的状态与版本
python manage.py bot_knowledge list

# 只导入候选版本(不切换生效版本);同内容重复导入不会新建版本
python manage.py bot_knowledge import --source bot/data/knowledge/corpus

# 评当前发布版本(或 --candidate 评最新候选版本);不达标返回非 0
python manage.py bot_knowledge eval --eval-set bot/data/eval/knowledge.json

# 导入 → 跑固定评测集 → 达标才原子切换生效版本(评测不过就只留候选)
python manage.py bot_knowledge publish \
    --source <审核过的帮助文档目录> --eval-set <评测集 JSON>

# 立即撤回一篇文章(异步清旧索引)
python manage.py bot_knowledge withdraw --slug memory-settings

# 回切到旧的已审核版本
python manage.py bot_knowledge rollback --slug memory-settings --article-version 1
```

**来源约束**(命令里写死,别绕过):

- 只接受显式 `manifest.json` 列出的本地 `.md` / `.txt`(单文件 ≤ 200 KB);
  拒绝 URL、拒绝没有 manifest 的目录(不整仓扫描)、拒绝仓库根与 `docs/ops`、拒绝目录外路径。
- manifest 每条需要 `slug` / `title` / `file`,可选 `aliases` / `language` / `audience`。
- 仓库 `bot/data/knowledge/corpus/` 放经审核的帮助语料(2026-12-29 已按 App/Web 真实界面复核更新);
  生产发布仍必须走 `import → eval → publish` 门禁,不得绕过评测直接写库。
- 只对已审核语料建索引，不导入聊天记录、记忆或运维手册。

## 3. 切分与检索口径

- 切分:约 300–500 汉字一段(Markdown 二级标题作为小节路径;一级标题是文章标题);
  问答对整块保留,超过硬上限(800 字)才在「答:」处断开;条件例外块尽量跟紧前文;
  同内容片段按 `content_digest` 去重。
- 检索前:先判「是不是产品知识问题」(词表命中),再生成最小查询并去掉手机号 / 邮箱 /
  证件号 / 链接等可识别个人信息。
- `QdrantVectorStore` 在 `bot_knowledge_<模型名>_<维度>` 中按发布指纹、语言和受众过滤。
  默认返回前三段（`BOT_KNOWLEDGE_TOP_K`），余弦相似度低于 `BOT_KNOWLEDGE_MIN_SIMILARITY`（默认 0.66，2026-12-22 真实 bge-m3 评测校准）就丢弃。
- 前两段来自不同文章且分差不超过首名的 5% 时判冲突。无证据、异常或耗时超过
  `BOT_KNOWLEDGE_RETRIEVAL_MS`（默认 3000 毫秒；真实检索单次 0.7–2.0 秒随网络抖动、进程冷启动首查约 3 秒，800 毫秒会大量误判超时）时返回固定提示。检索使用嵌入服务，跳过对话模型。

## 4. 引用与固定提示

- 送模型的片段带本轮短编号 `[1]` / `[2]`;模型返回 `bubbles`、`mood` 与可选 `source_ids`。
- 后端校验 `source_ids` 必须属于本轮有效片段,再拼「依据《标题》· 小节」;模型输出任何网址都作废。
- 固定提示(不引用、不猜、不含网址):
  - 无证据:`knowledge.FALLBACK_NO_EVIDENCE`
  - 条款冲突:`knowledge.FALLBACK_CONFLICT`
  - 缺引用 / 伪造编号 / 出现网址:`knowledge.FALLBACK_NO_CITATION`
  - 生成期间发布版本变了:`knowledge.FALLBACK_STALE`
- 无证据固定回复同时标 `degraded=True` / `degraded_code=knowledge_no_evidence` /
  `failure_phase=knowledge`，在运行追踪与异常页能区分「固定兜底」和正常模型回答。
- 发送前与发送失败重试前都复查 `BotTurn.knowledge_version` 是否等于当前发布版本;不一致就丢弃旧正文。

## 5. 开关与灰度

帮助检索与增强灰度解耦(2026-12-29 起):只要用户问题命中产品词,`retrieve_knowledge`
无论 `BOT_AGENT_ENABLED` / `BotBinding.agent_enabled` 是否开启都会检索;`no_evidence`
直接回固定提示并标降级,不再让模型在无证据时自由发挥。增强开关仍控制工具定义、
记忆增强等其他能力;普通陪聊不命中产品词,仍不触碰向量库、不注入知识段。

## 6. 固定评测集与放行线

评测集:`chatapp/bot/data/eval/knowledge.json`(人工编写的中文问题 + 预期片段 /
必要事实 / 是否应拒答),按原问题分组分 `tune`(调参)与 `holdout`(留出),同组不跨 split。
语料评测规模:共 50 题(可回答 28:调参 14 + 留出 14;应拒答 22:调参 10 + 留出 12)。

```bash
python manage.py bot_knowledge eval \
    --source bot/data/knowledge/corpus \
    --eval-set bot/data/eval/knowledge.json
```

自动指标(spec §8 P1 放行线,只看留出集):

- 可回答问题 **Recall@3 ≥ 90%**(前三段至少命中一个标注依据);
- 无依据问题 **正确拒答或追问 ≥ 95%**;
- 另打印必要事实覆盖率与检索最慢耗时(诊断项,不设自动门槛)。

**真实向量检索评测（2026-12-29，生产 TEI bge-m3 + Qdrant，正式 50 题帮助语料）**：

| split | 可回答 Recall@3 | 应拒答 拒答率 | 必要事实覆盖 | 最慢检索 |
|---|---|---|---|---|
| tune（24 题：可答 14 + 拒答 10） | 14/14 = 1.000 | 10/10 = 1.000 | 1.000 | 178 ms |
| holdout（26 题：可答 14 + 拒答 12） | 14/14 = 1.000 | 12/12 = 1.000 | 1.000 | 162 ms |
| all（50 题） | 28/28 = 1.000 | 22/22 = 1.000 | 1.000 | 178 ms |

- 部署 `6cabf627` 后在生产执行 `bot_knowledge publish --source bot/data/knowledge/corpus --eval-set bot/data/eval/knowledge.json`，放行判定（holdout）通过并原子切换：8 篇文章全部 published（account-login v1、bind-and-unbind v2、companion-interaction v2、memory-settings v2、notifications v2、privacy-block v2、profile-photos v1、square-posts v3）。

**历史夹具语料评测（2026-12-22，4C8G TEI bge-m3 + Qdrant，46 题）**：

| split | 可回答 Recall@3 | 应拒答 拒答率 | 必要事实覆盖 | 最慢检索 |
|---|---|---|---|---|
| tune（22 题） | 11/12 = 0.917 | 10/10 = 1.000 | 0.833 | 1973 ms |
| holdout（24 题） | 12/12 = 1.000 | 12/12 = 1.000 | 1.000 | 2007 ms |

- 放行判定（holdout）：通过。阈值 `BOT_KNOWLEDGE_MIN_SIMILARITY=0.66` 由调参集校准（应拒答最高分 0.628 < 0.66 < 可回答最低分 0.679），留出集只看不调。
- 评测时修了一个真实链路 bug：`qdrant-client` 在 URL 不带端口时默认连 6333，4C8G 只经 443 反代对外 → `get_qdrant_client` 按协议显式补端口（含单测）。
- 评测在本地评测库 + 4C8G 的 `bot_knowledge_bge_m3_1024` 集合上跑，跑完已删掉当时的夹具集合；2026-12-29 起改在
  生产 bge-m3 + Qdrant 上先跑候选版本，达标后再 `publish` 切换真实帮助语料。
- 内存 Qdrant 和假 embedding 仍只用于单测版本切换 / 过滤 / 引用逻辑，不能用于评估线上召回率。

> 阈值随语料变化:换真实帮助文章后必须用 `bot_knowledge eval` 在**调参集**上重新校准,
> 留出集只看不调。统一题库在 `bot/data/eval/`（清单 `manifest.json`），
> 唯一评测入口与指标口径见 `bot/evaluation.py::evaluate()`。

### 留给人验(不写成自动验收)

- **人工核对答案忠实度**:「有依据的正确回答占可回答问题 ≥ 85%」要人逐条看答案与证据是否一致。
- 真实帮助文章内容由主人 / 运营提供并审核。

## 7. 观测

- `bot_knowledge_total{result=...}`:检索结果(`evidence` / `no_evidence` / `chat` / `rejected`)。
- `bot_knowledge_retrieval_seconds`:向量检索耗时直方图(桶盖到 1 秒)。
