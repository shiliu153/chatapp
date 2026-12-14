---
状态: 进行中(批次 1 已落地)
复核: 每批次落地后
---

# 开发流程精简设计(2026-12-14)

> **立项**:2026-12-14(主人:「感觉现有的开发流程有点过于琐碎」)
> **性质**:减法设计。本文只回答一个问题 —— **哪一步可以删,删了会失去什么**。
> **纪律**:一单一条栈;批次 1 属 `flow` 栈(`scripts/**` + 附带 `docs/**`,按 `AGENTS.md` §五
> 「`flow` 栈的脚本改动」自合口径)。批次 2–4 触及纪律文件与政策口径,**需主人逐批放行**。

---

## 0. 结论摘要

| 批次 | 改什么 | 条目 / 行数变化 | 收益性质 | 风险 | 本轮 |
|---|---|---|---|---|---|
| **1** | 门禁自测从「注册制」改「发现制」 | `contract` 组 51 → **22** 道,注册表 67 → **38** 条 | **结构性**:新增门禁不再需要动 `gates.toml` | 极低 | ✅ 已执行 |
| 2 | 删 `docs_lint` 的 `metadata` / `term` 两条规则 | 规则 6 → 4 条,`docs_lint.py` 782 → 554 行 | 每份新文档少两个字段 | 低(只失去「文档内部一致性」) | ✅ 已执行 |
| 3 | `CLAUDE.md` / `AGENTS.md` 只留「门禁抓不到的」 | 282 → **232** 行 | **每次会话**少注入 18% | 中(改的是纪律文件) | ✅ 已执行 |
| 4 | 自合判定由两套条件表合成一条 | §五 3 段 → 1 条 + 1 张黑名单 | 判定成本 | 中(判错会合错 PR) | ✅ 已执行 |
| **5** | 摘掉 L2 自动合并(`AUTOMERGE` 长期 off;`L4_INTAKE` 开着,保留) | 删 3 个文件 + 1 道门禁;`contract` 22 → 21,注册表 38 → 37 | 死重量清零 | 低(机制从未启用) | ✅ 已执行 |

---

## 1. 诊断:琐碎感来自四处,不是「门禁多」

改动前实测(2026-12-14,本仓库):

| 指标 | 实测 | 含义 |
|---|---|---|
| 门禁总数 / 其中 `*-selftest` | 67 / **33** | 一半门禁在测门禁自己 |
| `contract` 组 | **51** 道,每 PR 恒跑 | 其中 **32** 道是自测 |
| 提交总数 / 动过 `docs/` 的 | 997 / **549(55%)** | 一半以上提交在维护文档 |
| 动过 `scripts/` 的 | 86(8.6%) | 工具链本身改动远少于描述它的文档 |
| `docs/` 下 `.md` | 228 份(108 归档 + 30 工作面) | 工作面 30 份未归档 |
| `docs/ops/superagent.md` | **1248 行** | 派单前要读的量 |
| `docs/ops/release.md` | 988 行 | 发版前要读的量 |
| `CLAUDE.md` + `AGENTS.md` | 133 + 149 行 | **每次会话**注入 |

四处根因,按「删了几乎不损失」排序:

1. **注册制**:每加一道门禁要在 `gates.toml` 加一行 + 写一个 `test_*.py` + 再加一行 `*-selftest` 注册。
   于是 51 道里 32 道在测「门禁自己判得对不对」。这 32 道本身有价值(每道 `reason` 都写了
   它防的具体失效形态),但**它们不该是 32 个条目**。
2. **文档治理自指**:`docs_lint` 六条规则 + `facts` 13 个哨兵 + `docs_index` 生成 + 每份文档
   `状态/复核` front matter。它们守的是「文档内部一致性」,而文档的读者只有主人与 AI。
   代价是每次改代码都连带一次「修文档数字」的提交(最近 40 条提交里至少 6 条)。
3. **规则写两遍**:`CLAUDE.md` 里大量条目**已被机械门禁覆盖**(接口要改分册、openapi 要重生成、
   版本三处一致、`.py` 要有 docstring、WS 帧四处同改)。这违反
   [`sources-of-truth.md`](../../../standards/sources-of-truth.md) §1 自己的判据 ——
   有机械校验 = 有 owner,第二处手写就是漂移源,而且**人还要记**。
4. **判定比动作贵**:「这个 PR 我能不能自己合」要读三段(§五 4 条件 + `flow` 栈 4 条件 +
   「永远不算低风险」黑名单),三段的交集才是答案。

---

## 2. 批次 1(本轮执行):门禁自测从「注册制」改「发现制」

### 2.1 改什么

| 文件 | 改动 |
|---|---|
| `scripts/gates.toml` | 删 **31** 条 `*-selftest`;加 **2** 条:`contract-selftests`(python discover)、`contract-shell-selftests`(python 驱动 shell 自测) |
| `scripts/run_shell_selftests.py` | **新增**:shell 自测的发现制执行器(替代内联 bash,见 §2.6) |
| `scripts/test_run_shell_selftests.py` | **新增**:上一行的自测(零命中 / 缺文件 / 有失败 / 传路径而非 `-c`) |
| `scripts/check_web_raw_values.py`、`scripts/test_auto_merge.py` | 两处守卫各自硬编码了「自测必须注册成一条 `[[gate]]`」,改为判发现制入口 |
| `scripts/test_gates.py` | 改 `test_contract_track_absorbed_the_orphans`(它断言的两个 id 已合并);**新增** 3 条断言钉住「发现制」 |
| `docs/standards/sources-of-truth.md` | §2.3 的「新增一道门禁的改动点」改口径;§4 C5 / §7 的「现 51 / 51」改准 |
| `docs/superpowers/README.md` | §2 登记本文 |
| `docs/superpowers/specs/…(本文)` | 新增 |

**保留的两条自测类门禁**(它们测的东西不在 `scripts/` 下,discover 覆盖不到):

- `backend-perf-selftest` —— `python -m unittest perf.test_run`,`perf/` 在仓库根;
- `contract-observability-selftest` —— `discover -s deploy/observability`。

### 2.2 为什么这是结构性的

改完之后,**新增一道门禁自测 = 加一个 `scripts/test_*.py` 文件,`gates.toml` 一个字都不用动**
(文件按 `test_*.py` 命名即自动被 discover 到)。注册制下要改三处。

顺带补上一个空头 owner:`scripts/test_gates.py` 是执行器自己的自测,此前**没有被任何门禁跑**
(`gates.toml` 只在注释里提到它,`sources-of-truth.md` §2.3 却把它写成校验手段)。合并后它自动进组。

### 2.3 不损失什么

- **用例数不变**:合并前这些自测分别跑 ≈ 845 个用例;合并后同一条 discover 跑同样 845 个(实测 38–45s)。
- **失败仍可定位**:`unittest` 的 `FAIL: test_x (scripts.test_y.Class.test_z)` 带模块名。
- **「清单即事实」不变**:`--list` 仍是机器可读的唯一清单,`test_gates` 仍断言它与注册表逐条一致。

### 2.4 验收

```bash
python scripts/run_gates.py --list                       # contract 组 = 22 道(改动前 51)
python -m unittest scripts.test_gates -v                 # 绿(除既有 Windows 环境性红,见 2.5)
python scripts/facts.py --check                          # 哨兵值已重算
python scripts/docs_lint.py                              # docs 侧仍合规
python scripts/docs_index.py --check                     # 索引仍一致
python scripts/run_shell_selftests.py                    # 7 个 shell 自测全绿
```

### 2.5 风险与回滚

- **风险**:合并后单条门禁红时日志粒度变粗(要从 discover 输出里翻到具体模块)。已用
  `-v` 与模块级 `FAIL:` 行缓解。
- **风险(已实测,与本次改动无关)**:本机 Windows 检出上 `contract` 轨**本来就跑不全绿** ——
  单独跑 `test_check_cpp_comments` 18 红、`test_deploy_gate` 4 红、`test_gates` 1 红
  (`subprocess` 用 GBK 解码 UTF-8 输出)、`test_superagent_health` 8 error。这些在改动前后
  完全相同,属「Linux 才成立」的环境性红。**判绿以 CI / WSL 工单目录为准。**
- **回滚**:`git revert` 单个提交即可,注册表与自测断言同一次改动内一起回退。

### 2.6 一个实现上的坑:`kind = "shell"` 在 Windows 检出上不可靠

第一版把 shell 自测写成内联 bash(glob + 循环)。在本机实测:**`bash -c <整段命令>` 里的
`$f` / `${#arr[@]}` 会被外层再解析一次而变空**,于是 glob 永远零命中、`exit "$rc"` 变成
`exit ""`(退出码 2)。同样的问题也打在两道路径未改的老门禁上
(`contract-shell-syntax` 本机退出码 2),说明它是**环境特性而非本次引入**。

所以 shell 侧改成 `kind = "python"` + `scripts/run_shell_selftests.py`:用 `Path.glob` 发现、
用 `bash <相对路径>` 执行(不经过 `-c` 字符串)。实测 7 个 shell 自测全绿,含两个此前
**没人跑**的(`test_superagent_closeout.sh` / `test_superagent_prune.sh` —— glob 顺带补上的)。

---

## 3. 批次 2(已执行):删 `docs_lint` 的 `metadata` / `term` 两条规则

| 删什么 | 现在守什么 | 删了会怎样 |
|---|---|---|
| `metadata` 规则 | 每份非归档文档必须有 `状态:` / `复核:` front matter,取值合法 | 新文档不用再写这两个字段(存量文档的字段**不用删**,留着无害) |
| `term` 规则 | 禁用「六轨」等与事实脱钩的词 | 措辞可能回到「六轨」——但读者只有主人与 AI,且 `facts` 仍管数字 |

保留 `structure` / `broken-link` / `unindexed` / `number` 四条:前三条防「文档放错地方 / 死链 /
孤儿文档」,是**能让人找不到东西**的真问题;`number` 防「文档说谎」,抓到过真漂移
(`capacity-and-reliability.md` 同一份里写着 10 条与 17 条告警)。

**收益**:每份新文档少两个字段 + 少一次「复核值不合法」的红。
**代价**:文档头部元信息失去强制。诚实说:这两个字段**至今没有任何一次被真正消费过** ——
没人按 `复核` 字段去复核过任何文档。

**实际落地(2026-12-14)**:

| 文件 | 改动 |
|---|---|
| `scripts/docs_lint.py` | 782 → 554 行。删 **6** 个函数(`parse_front_matter` / `review_value_ok` / `find_metadata_violations` / `term_scope_files` / `find_term_violations` / `count_workflows`)+ 15 个常量;`lint()` 摘掉两处调用;`main()` 的 description 与模块 docstring 改口径 |
| `scripts/docs_lint.py` | **新增** `live_doc_files()` + `LIVE_DOC_ROOT_FILES` / `LIVE_DOC_DIRS`:number 规则的 B 半原本复用 `term_scope_files` 的「活文档作用域」,`term` 删掉后这个作用域概念仍需要,于是独立成一个函数(不再挂在 term 名下) |
| `scripts/test_docs_lint.py` | 删 `MetadataRuleTests` / `TermRuleTests` 两个类(14 个用例);`CombinedLintTests` 的规则集合断言改为三条;`GOOD_HEADER` 保留(样本文档带 front-matter 更接近真实) |
| `docs/standards/writing.md` | §2(元信息)与 §5.2(术语)改为「已停用」的短说明;§4 的「禁用表必须同时进 lint」一句改口径;§6 机械校验表删两行 |
| `docs/standards/sources-of-truth.md` | §2.4 六条 → 四条;§5 禁用表加「只是建议,已无门禁」的说明 |
| `docs/standards/README.md`、`docs/superpowers/README.md` | 规则数与批次状态同步 |

栈归属 `flow`(`scripts/**` + 附带 `docs/**`)。

---

## 4. 批次 3(已执行):`CLAUDE.md` / `AGENTS.md` 只留「门禁抓不到的」

**原则**(就是 `sources-of-truth.md` §1 自己的判据):一条规矩如果**漏了会红**,它就不该再写进
会话注入的纪律文件 —— 门禁会拦住,人不需要记。文档里只留「门禁抓不到的判断」:为什么这样设计、
口径怎么理解、踩过什么坑(指到 `pitfalls/`)。

拟删(每条都已核到有机械门禁):

| `CLAUDE.md` 里的条目 | 兜它的门禁 |
|---|---|
| 新增 / 改 `/api/v1` 必须同改 `docs/api/` 分册 | `ApiDocsCoverageTests` |
| 对外字段变更必须重生成 `openapi.yml` | `backend-openapi-artifact` + 生成物比对 |
| 版本号三处一致 | `contract-version-check`(`sync_version.py --check`) |
| 新增 / 改 `.py` 必须有 docstring | `CommentCoverageTests` |
| 改 WS 帧必须四处同改 | 三端 fixture 测试 + 三条 CI 轨 |
| 改视觉 token 只改 `design/tokens/*.json` | `contract-design-tokens`(字节比对) |
| 错误响应信封与业务码规则 | `config/tests.py` |

**实际落地(2026-12-15)**:两文件 **282 → 232 行**(AGENTS.md 149 → 127,CLAUDE.md 133 → 105)。
比预估保守 —— 逐条过完之后发现,**真正「有门禁还写一遍」的只有约 50 行**,其余是
「门禁抓不到但高频踩坑」的判断(IM 语义、鉴权细节、发布顺序、模拟器验收),删了会亏。

具体删掉的(每条都核到有门禁兜底):

| 删掉的条目 | 兜它的门禁 |
|---|---|
| 接口改分册 / openapi 重生成 / 派生 `schema.d.ts` 的操作步骤 | `ApiDocsCoverageTests`、生成物比对、`contract-openapi-web-stamp` |
| 版本号三处一致的完整操作说明 | `sync_version.py --check` |
| `.py` 注释规范的五小节细节 | `CommentCoverageTests`(规范正文仍在 `standards/python.md`) |
| WS 帧四处同改的逐文件清单 | 三端 fixture 测试 + 三条 CI 轨 |
| 视觉 token 生成链路、字体两份实物的细节 | 六道 `design_*` 门禁 |
| 网页端测试纪律(`vue-tsc` / eslint / 覆盖率门槛) | `web` 组六道门禁 |
| 图片上传 / 存储配额 / 运营后台安全的配置项 | 代码常量即事实(不是「纪律」) |

同时给两文件加了同一句前言:**只列门禁抓不到的**;§四 门禁表从「12 行带解释」压成
「9 行索引」,并明确标注它是索引而不是待记清单。

---

## 5. 批次 4(已执行):自合判定合成一条

现状要读三段才能回答「这个 PR 我能不能自己合」:`AGENTS.md` §五「低风险合并可以直接合」
(4 条件)、同节「`flow` 栈的脚本改动」(4 条件)、以及「永远不算低风险」黑名单。

**实际落地(2026-12-15)**:改成:

> **默认规则**:单栈 + 该栈门禁绿 + 没碰下面黑名单 → 本机会话自己 squash 合并。
> **黑名单**(命中即人工):`app/` 的 UI 可见行为、`deploy/**`、`.github/**`、生成物、
> 版本号、依赖锁、数据迁移、任何安全策略口径、跨栈。

三段合一,条件数不变但**判定顺序确定**:先看黑名单(命中即停),再看栈数与门禁。
§八 的「纯文档 PR 直接合并」同时收成一句指针(「判定口径与 §五 是同一份」),不再重复条件。

顺带删掉的冗余条件(它们本来就有门禁,写在这里是第二次):
`.sh` 要过 `shellcheck -S error`(`contract-shellcheck` 兜)、改 `gates.toml` 要同步条数
(`facts.py --check` 兜)。

---

## 6. 明确不删的

- **19 道「真判定」门禁**:每道 `reason` 都对应一次真实事故(1.0.1–1.0.14 每版缺
  `INTERNET` 权限、#376 契约漂移、`40301` 漏码、#813 compose 项目名撞车)。删了会流血。
- `deploy_gate.py`(部署只认合并后 SHA)、`gh-guard`(worker 不自合)、`auto-merge` 绑定头提交、
  `pr-body` 的 `Closes #N`:都是**安全 / 一致性边界**,且成本极低(纯判定,秒级)。
- `backend` / `web` / `imserver` / `app` 四组栈门禁:它们跑的是真测试。

---

## 7. 一个待主人回答的问题(已答复)

> **2026-12-15 主人答复**:`AUTOMERGE` **没有开**,`L4_INTAKE` **开着**。
>
> 结论:**L4 整套保留**;L2 自动合并整块摘除(批次 5)—— 删 `.github/workflows/auto-merge.yml`、
> `scripts/test_auto_merge.py`、`scripts/set_automerge_token.py`、门禁 `contract-auto-merge-binding`,
> 并把 `AGENTS.md` / `docs/ops/superagent.md` §8 / `docs/architecture.md` 等处的活口径改掉。
> `§8.1 required status checks` 不随 L2 下线(它与人合 PR 无关,仍在用)。
