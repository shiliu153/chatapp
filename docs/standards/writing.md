---
状态: 常驻
复核: 每节治理落地后
---

# 写作规范(文档怎么写、怎么归档、怎么被机械判定)

> **立项**:2026-11-14(治理方案第 6 节)· **owner**:本文件
>
> 本文回答一个问题:**一份文档长什么样才算合规**。它是
> [`sources-of-truth.md`](sources-of-truth.md) §2.5「写作规范」那行的 owner;
> 其中能被机械判定的那几条,各自对应 `python scripts/docs_lint.py` 里的一条规则 ——
> 没有门禁的规范会在三轮迭代内退化成「历史遗留风格 + 新代码各写各的」
> (见本目录 [README](README.md) 原则三)。

---

## 1. 命名

| 对象 | 规则 | 谁判 |
|---|---|---|
| 设计 spec | `YYYY-MM-DD-<主题>-design.md`,放 `docs/superpowers/specs/` | 人工(立项时) |
| 实施 plan | 与 spec **同名**去掉 `-design`,放 `docs/superpowers/plans/` | 人工(立项时) |
| 一次性报告 | `<主题>-YYYY-MM-DD.md` 或 `YYYY-MM-DD-<主题>.md`,放 `docs/reports/` | 人工 |
| 常驻手册 | `<主题>.md`(**不带日期**),放 `docs/ops/`、`docs/pitfalls/` | 人工 |
| 归档 | `git mv` 进 `docs/superpowers/archive/{specs,plans}/`,**文件名不改** | `docs_index --check` |

- 文件名用**立项日期**,不是交付日期;spec 与 plan 成对时两者日期必须一致。
- 一个文件只属于一个状态(进行中 / 常驻 / 一次性 / 已归档),不混写。

---

## 2. 头部元信息(front-matter)—— **2026-12-14 起不再强制**

原先要求非归档文档在开头写 `状态` / `复核` 两个字段,由 `docs_lint` 的 `metadata`
规则机械判定。**该规则已删除**(流程减法批次 2,见
[设计](../superpowers/archive/specs/2026-12-14-dev-process-slimming-design.md))。

理由:它判的是**文档内部一致性**,而这类不一致的代价只是「读到一句措辞旧的话」,不是
「线上故障」;更直接的是,这两个字段**至今没有被真正消费过** —— 没有人按 `复核` 去复核过
任何文档。有机械校验的四条规则(`structure` / `broken-link` / `unindexed` / `number`)
留下的理由见 §6。

**存量文档里的字段不必删**(留着无害,不再检查);新文档写不写随意。真要表达「这份文档
还有效 / 多久该复核」,写在正文第一段里比两个没人读的字段更有用。

生成物(`docs/README.md`)的元信息由 `scripts/docs_index.py` 输出,**不手改**。

---

## 3. 状态与归档

- **进行中**:`docs/superpowers/{specs,plans}/` 里的文档。目录即工作面,不另写一份「进行中清单」。
- **常驻**:`specs/` 里标注「常驻 / 永不归档」的文档(如 UI 设计规则、superagent 流程)。
- **一次性**:`docs/reports/`、`docs/security/`、`docs/reviews/`。**只增不改** ——
  报告写的是「当时测到/审到什么」,改它等于改写证据。
- **已归档**:交付即归档。动作固定三步,顺序不能反:

  1. `git mv <文件> docs/superpowers/archive/{specs,plans}/`(**文件名不改、内容不改写**);
  2. 改 `docs/superpowers/README.md` §2 的工作面行(删掉这一行 / 改状态);
  3. `python scripts/docs_index.py --write` 重生成 `docs/README.md` 与 `archive/INDEX.md`,
     再在 [`docs/milestones.md`](../milestones.md) 留一行交付记录。

> 归档后**不要**回头补勾旧 checkbox、不要改历史文档里的数字与术语 ——
> 历史价值与审计价值都在原文里(spec §6 红线)。

---

## 4. 「口径页」怎么写

「口径页」= 回答「同一条事实谁说了算」的页面,样板是
[`sources-of-truth.md`](sources-of-truth.md)。写它的三条硬要求:

1. **一行一事实,一行一 owner。** owner 是**载体**(文件 / 目录 / 脚本),不是人 —— 人不进版本库。
2. **每个 owner 必须配校验手段。** 机械校验要给出**可复制的命令**;人工校验要写清**周期**
   (「每次发版前」「每轮压测后」),否则那条事实只是「某处写着」,不算有 owner。
3. **同一事实的第二处出现,只能是生成物或指针。** 需要两处显示时加生成器
   (`docs_index.py` / `openapi.yml` 模式),不加手写副本。

配套的三张表(缺一不可):

- **禁用表**:禁用写法 → 为什么 → 替代写法。这张表**已降级为写作建议**(见 §5.2):
  原先由 `term` 规则机械拦截,该规则已于 2026-12-14 删除。
- **裁决表**:冲突编号 / 证据 / 谁说了算 / 在哪一节修。裁决**不等于本次就修**,
  但必须写明归属,不允许「两处都改一遍」。
- **待修清单**:登记了但本次不改的欠账,必须带归属与理由,不留在对话里。

---

## 5. 数字与术语

### 5.1 数字

**手写计数必然过期** —— 本仓库已经过期过五次(接口数在 5 个地方各写一个版本),
而且同一份活文档里出现过两个互相矛盾的告警条数(证据见
[数字机械化设计](../../docs/superpowers/archive/specs/2026-11-16-facts-numbers-design.md) §1)。所以数字分四类处置,
判据**只有一条**:这个数字能不能被机器数出来(同上 §2)。

| 类型 | 例子 | 处置 |
|---|---|---|
| **A 统计型**(数得出来) | workflow 条数、门禁条数、接口操作数 / 路径数、文档份数、告警规则条数、抓取目标数、看板 panel 数、C++ 注释块数、业务码个数 | **不写**。用 `python scripts/facts.py --write` 生成的哨兵,见下 |
| **B 规格型**(阈值 / 上限 / TTL) | 限流 120 次/小时、单账号 200MB、`ids` ≤ 50 条 | 照抄代码里的值;它跟着代码变,不跟仓库规模变 |
| **C 测量型**(要跑才有) | 476 rps、p99 6.4s、1000 连接 0 失败 | 只出现在一次性报告里,**带上测量日期** |
| **D 叙事型**(要跑全量测试才有) | 测试用例数(「N 条自动化测试」「N 个单元测试」这类写法) | **活文档禁写具体值**(`number` 规则 B 半),改写:给命令或不写数字 |

**A 类:哨兵怎么写。** 数字由脚本计算并写进正文的哨兵区间,人只写句子。源文件里长这样
(下面用 `<事实id>` 占位,免得这段说明本身被判定器扫到):

```markdown
共 <!-- num:<事实id> --><值><!-- /num --> 道门禁
```

- 读者看到的是「共 N 道门禁」的样子 —— HTML 注释不渲染,N 是脚本写的值;
- 值过期、或者你**裸写**了这个数字(哪怕当时是对的),`python scripts/facts.py --check` 都判红;
- 新增一条可统计的事实 = 在 `scripts/facts.py` 的 `FACTS` 里加一项,再跑一次 `--write`;
- 标题里不要放哨兵(会打碎 anchor),改用文字表述;代码围栏里也不要(注释会当字面量显示)。

**唯一保留的手写计数**是分册首句「本分册含 N 个接口」,因为它服务的是**分册自身**的可读性。
它由 `number` 规则 A 半机械核对:必须等于「接口一览表」里指向该分册的行数
(接口数是 15 个不同的值,收进哨兵等于造 15 条事实,反而更糟)。

其余 `N 份` / `N 条` 出现在历史叙事里(里程碑、发版记录、一次性报告、backlog 的完成记录)时
**不强制改** —— 那是「当时的事实」,机械禁会逼人改写历史。确需在活文档里引用一个
不可保真的数字时,在那行行尾加 `<!-- lint:allow:number -->`(只豁免那一行)。

### 5.2 术语 —— **2026-12-14 起只是建议,不再有门禁**

禁用词表仍由 [`sources-of-truth.md`](sources-of-truth.md) §5 维护,但 `term` 规则
(`docs_lint` 里那条机械拦截)**已删除**(流程减法批次 2)。留下两条最常见的建议:

1. **别写「N 轨」形式的轨数词** —— 它和 `.github/workflows/` 的实际文件数脱钩,且那个数会继续变;
   改写:直接点名轨(`contract` / `backend` …),或让 `scripts/facts.py` 的哨兵去写数字;
2. **别写「N 轮安全审计」** —— 轮次会变;改写:「`docs/security/` 下有几份」。

删掉门禁的理由和 §2 同一条:这类措辞不一致的代价只是「读到一句旧话」。历史文档里的
这些词**照旧不改写** —— 那是「当时怎么写就怎么写」的证据。

---

## 6. 机械校验

| 规则 | 判什么 | 命令 |
|---|---|---|
| `structure` | `docs/` 下只放 `.md` / `.yml` / `.json` / 图片 / 仅在 `docs/diagrams/` 下放静态 `.html` 图 | `python scripts/docs_lint.py` |
| `broken-link` | 相对链接 0 条断 | 同上 |
| `unindexed` | 非归档文档被索引覆盖 100% | 同上 |
| `number` | 分册首句的接口数与接口一览表一致(A 半);活文档里没有不可保真的计数(B 半) | 同上 |
| 生成物 | `docs/README.md` / `archive/INDEX.md` / 接口一览计数与事实一致 | `python scripts/docs_index.py --check` |
| 统计数字 | 正文里的 A 类数字(哨兵)与事实一致,且没有裸写 | `python scripts/facts.py --check` |

四条规则各留各的理由:前三条(`structure` / `broken-link` / `unindexed`)防的是
**让人找不到东西**(脚本躺在文档目录、链接点不开、新文档没有入口),`number` 防的是
**文档对数字说谎**。2026-12-14 删掉的 `metadata` / `term` 只防「措辞与内部一致性」,
代价与前三者不同级。

这些都在既有门禁里(`scripts/gates.toml` 的 `contract-docs-lint-run` /
`contract-docs-lint-selftest` / `contract-docs-index-check` / `contract-docs-index-selftest` /
`contract-facts-run` / `contract-facts-selftest`),本地与 CI 跑同一份清单。改完文档先跑

```bash
python scripts/docs_lint.py
python scripts/docs_index.py --check
python scripts/facts.py --check
```

两条都绿再提交;新增 / 搬动 / 归档文档后必须跑 `python scripts/docs_index.py --write`
重生成索引(生成物要一起提交,CI 按字节比对)。

---

## 7. 相关文档

- 口径地图(谁说了算):[`sources-of-truth.md`](sources-of-truth.md)
- Python 注释规范:[`python.md`](python.md)
- spec / plan 的立项与归档流程:[`docs/superpowers/README.md`](../superpowers/README.md) §3
- 文档总索引(生成物):[`docs/README.md`](../README.md)
