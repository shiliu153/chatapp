---
状态: 生效中
复核: 每次改帮助知识库命令 / 检索阈值 / 评测集时
---

# 搭子帮助知识库(可引用的帮助)运维手册

搭子扩展 **P1「可引用的帮助」** 的后台操作手册:把审核过的产品帮助文章导入成版本化片段,
用本地中文二元词组倒排 + BM25 做词面检索,模型只在有证据时回答并附「依据《标题》· 小节」。
设计口径见 [spec §3 与 §8](../superpowers/specs/2026-12-22-bot-agent-design.md)。

> 首期**不做向量化 / Qdrant 公共知识集合**:那是可选增强。本手册只讲词面检索。

## 1. 数据与版本

| 对象 | 说明 |
|---|---|
| `KnowledgeArticle` | 文章级状态:`draft` / `published` / `withdrawn`,`published_version` 是当前生效版本,`latest_version` 是已构建的最大版本(含候选) |
| `KnowledgeChunk` | 片段:以 `(article, version, seq)` 唯一定位;`section_path` 是小节路径,`content_digest` 用于去重 |
| `BotTurn.knowledge_version` | 这一轮回答依据的发布版本指纹(空串 = 没用知识库);发送前与重试前都拿它跟当前版本比对 |

- 检索只认 `status=published` 且 `chunk.version == article.published_version` 的片段。
- **撤回只改状态**:旧片段立即失去引用资格;旧版本片段保留,可回切。
- 索引缓存键 = 前缀 + 发布版本指纹(`current_version_key()`),发布 / 撤回 / 回切都会改变指纹;
  旧缓存不可达,再由 Celery 任务 `bot.tasks.purge_knowledge_index` 异步删除。

## 2. 后台管理命令

```bash
# 看全部文章的状态与版本
python manage.py bot_knowledge list

# 只导入候选版本(不切换生效版本);同内容重复导入不会新建版本
python manage.py bot_knowledge import --source chatapp/bot/data/knowledge/corpus

# 评当前发布版本(或 --candidate 评最新候选版本);不达标返回非 0
python manage.py bot_knowledge eval --eval-set chatapp/bot/data/knowledge/eval_set.json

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
- 真实帮助文章由主人 / 运营提供并审核;仓库里只放测试夹具(`bot/data/knowledge/corpus/`)。
- 不做向量化,不导入聊天记录、记忆或运维手册。

## 3. 切分与检索口径

- 切分:约 300–500 汉字一段(Markdown 二级标题作为小节路径;一级标题是文章标题);
  问答对整块保留,超过硬上限(800 字)才在「答:」处断开;条件例外块尽量跟紧前文;
  同内容片段按 `content_digest` 去重。
- 检索前:先判「是不是产品知识问题」(词表命中),再生成最小查询并去掉手机号 / 邮箱 /
  证件号 / 链接等可识别个人信息。
- 索引:按当前发布版本建本地中文二元词组倒排索引;**标题 / 别名 / 正文分别建 postings**,
  BM25 排序后按 `FIELD_WEIGHTS`(标题 3 / 别名 2 / 正文 1)加权;先按语言、受众过滤再排序。
- 证据线:最高分同时过 `BOT_KNOWLEDGE_MIN_SCORE` 与 `BOT_KNOWLEDGE_MIN_COVERAGE` 才算有证据;
  两篇不同文章的最高分几乎打平判为条款冲突 → 回固定追问。
- 上限:单轮检索 `BOT_KNOWLEDGE_RETRIEVAL_MS`(默认 800ms);送入模型的片段最多
  `BOT_KNOWLEDGE_TOP_K`(默认 3)条、约 1,200 token;检索**不调模型**、不调嵌入。

## 4. 引用与固定提示

- 送模型的片段带本轮短编号 `[1]` / `[2]`;模型返回 `bubbles`、`mood` 与可选 `source_ids`。
- 后端校验 `source_ids` 必须属于本轮有效片段,再拼「依据《标题》· 小节」;模型输出任何网址都作废。
- 固定提示(不引用、不猜、不含网址):
  - 无证据:`knowledge.FALLBACK_NO_EVIDENCE`
  - 条款冲突:`knowledge.FALLBACK_CONFLICT`
  - 缺引用 / 伪造编号 / 出现网址:`knowledge.FALLBACK_NO_CITATION`
  - 生成期间发布版本变了:`knowledge.FALLBACK_STALE`
- 发送前与发送失败重试前都复查 `BotTurn.knowledge_version` 是否等于当前发布版本;不一致就丢弃旧正文。

## 5. 开关与灰度

沿用 P0 的增强总开关与按绑定灰度:全局 `BOT_AGENT_ENABLED=1` 且 `BotBinding.agent_enabled=1`
才进入检索。默认关;关着时不检索、不注入、不改变消息数组(与 P0 之前等价)。

## 6. 固定评测集与放行线

评测集:`chatapp/bot/data/knowledge/eval_set.json`(人工编写的中文问题 + 预期片段 /
必要事实 / 是否应拒答),按原问题分组分 `tune`(调参)与 `holdout`(留出),同组不跨 split。
夹具规模:共 46 题(可回答 24:调参 12 + 留出 12;应拒答 22:调参 10 + 留出 12)。

```bash
python manage.py bot_knowledge eval \
    --source chatapp/bot/data/knowledge/corpus \
    --eval-set chatapp/bot/data/knowledge/eval_set.json
```

自动指标(spec §8 P1 放行线,只看留出集):

- 可回答问题 **Recall@3 ≥ 90%**(前三段至少命中一个标注依据);
- 无依据问题 **正确拒答或追问 ≥ 95%**;
- 另打印必要事实覆盖率与检索最慢耗时(诊断项,不设自动门槛)。

当前夹具的一致结果(2026-12-22,阈值 `MIN_SCORE=10.0` / `MIN_COVERAGE=0.20`):
留出集 Recall@3 = 1.000(12/12),拒答率 = 1.000(12/12),必要事实覆盖 = 1.000;
调参集 Recall@3 = 1.000,拒答率 = 1.000,必要事实覆盖 = 0.917。
> 阈值随语料变化:换真实帮助文章后必须用 `bot_knowledge eval` 在**调参集**上重新校准,
> 留出集只看不调。指标口径与实现见 `bot/knowledge_eval.py`。

### 留给人验(不写成自动验收)

- **人工核对答案忠实度**:「有依据的正确回答占可回答问题 ≥ 85%」要人逐条看答案与证据是否一致。
- 真实帮助文章内容由主人 / 运营提供并审核。

## 7. 观测

- `bot_knowledge_total{result=...}`:检索结果(`evidence` / `no_evidence` / `chat` / `rejected`)。
- `bot_knowledge_retrieval_seconds`:词面检索耗时直方图(桶盖到 1 秒)。
