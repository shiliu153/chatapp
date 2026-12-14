---
状态: 生效中
复核: 每次踩到新坑时
---

# 踩坑手册 · flow(CI workflow / 工程脚本)

> 索引见 [README.md](README.md)。这里只放 `.github/workflows/**` 与 `scripts/**` 的坑;
> 业务代码的坑见 [backend.md](backend.md) / [frontend.md](frontend.md) / [im.md](im.md) /
> [web.md](web.md),测试环境的坑见 [testing.md](testing.md)。
> 口径地图见 [../standards/sources-of-truth.md](../standards/sources-of-truth.md)。

## 1. GitHub Actions 的默认 bash 带 `-e`,`set -uo pipefail` 关不掉它(2026-12-14)

### 现象

- step 里明明写好了「非 0 也继续」的逻辑(审计有告警 / `grep` 没匹配 / `curl` 拿 4xx),
  整步却**中途停住**:日志最后一行是上一条**成功**的命令,后面的输出一行都没有,run 直接红。
- 红得「没头没尾」正是 `-e` 的特征:它是**静默**退出,不打印「我在这一句退出了」。
  于是人看到的是「日志停在半路」,而不是「某条命令失败」。
- 本项目实测:`l4-intake` 的「采集事实」步在 2026-12-01~10 的 schedule run 里**八红一绿**
  (9 次 run 只有 12-08 那次绿),日志停在「规整出 0 条公告记录」之后 —— 根因是 `npm audit`
  有漏洞时返回非 0(那是它的**正常输出口径**),`-e` 把它当成了故障(修在 PR #690)。

### 机制

- `.github/workflows/*.yml` 里 `run:` 的默认 shell 是 `bash --noprofile --norc -e -o pipefail {0}`
  (Linux / macOS runner):**`-e` 在你写第一行之前就已经生效**,`pipefail` 也已经开着。
- `set -uo pipefail` 只**打开** `-u` 与 `pipefail`,并不会关掉已经开着的 `-e` ——
  `set` 的语义是「把我提到的选项设成我给的状态」,没提到的保持原样。要关必须显式 `set +e`
  (或 `set +eu` / `set +e -u -o pipefail`,同一行里 `+` 与 `-` 可以混写)。
- `-e` 的豁免只有这几种,而且都靠「位置」:`if` / `while` / `until` 的条件、
  `&&` / `||` 列表里**非最后一条**、`!` 取反、以及 `set +e` 之后的全部。
  例外之外,**「命令非 0」与「步骤失败」在 GHA 里默认是同一件事**。
- 反过来也要记住:关掉 `-e` 之后,**没有任何东西再替你兜错**。所以关 `-e` 的每一步都必须
  自己写清「哪些非 0 是结论、哪些是故障」。

### 正确写法(本项目统一口径)

`l4-intake.yml` 的五步(总闸 / 装外部工具 / 采集事实 / 判定 / 执行)用的是**逐字同一份**前导:

```bash
# ── shell 前导(四步 + 「采集事实」**逐字同一份**;坑的机制见 docs/pitfalls/flow.md)──
# GHA 的默认 bash 是 `bash --noprofile --norc -e -o pipefail`:它自带 `-e`,
# 光写 `set -uo pipefail` **关不掉**它。所以这里显式 `set +e`(关掉 `-e`)、
# 保留 `-u` / `pipefail`;「命令非 0 但业务上正常」由本步自己判,
# 「判不出来 / 本步自己崩了」一律 `exit 1`(不许被吞)。
set +e -u -o pipefail
```

配套三条(缺一条就变成新的坑):

1. **每个预期的非 0 自己兜**:`( cd web && npm audit --json ) > out.json || true`,
   或 `if ! gh api …; then 记成「读不到」; fi`。不要指望上一行的 `set +e` 能说明意图 ——
   下一个人读到的是「这行可能失败,然后呢?」,所以 `|| true` / `if` 本身就是注释。
2. **「判不出来」必须显式红**:`if ! python scripts/l4_intake.py plan …; then echo "::error::…"; exit 1; fi`。
   关掉 `-e` 之后还要**再查一次产出**(`[ -s plan.json ]`、`jq -e '.decisions' plan.json`):
   「判不出来」与「没有命中」在 Summary 里长得一模一样,只有产出检查能分开。
3. **只影响人看的收尾也要兜**:`cat summary.md >> "$GITHUB_STEP_SUMMARY" || echo "::warning::…"`。
   否则「日报没写进 Summary」会以「步骤红」的形式出现,把真正的结论埋掉。

### 写法对照

| 写法 | 结果 |
|---|---|
| `set -uo pipefail`(单独一行) | `-e` **仍在**:任何非 0 = 整步红,且日志停在半路(本条的坑) |
| `set -euo pipefail` | 更糟:白写一遍正生效的东西,还让人以为「这是我开的」 |
| `set +e -u -o pipefail` + 逐处判错 | ✅ 本项目口径(见上) |
| `[ 条件 ] && 做点事` 放在脚本**末尾** | 条件为假时整条列表非 0 → `-e` 下照样红。要写就写 `if`(`scripts/verify.sh` 的 `deps_down` 注释也是这条,别改回去) |

### 本项目踩过 / 仍在用的地方

| 文件 | 步 | 状态 |
|---|---|---|
| `.github/workflows/l4-intake.yml` | 「采集事实」(#690) | **实测踩过**:2026-12-01~10 的红轨(9 次 run 里 8 次红,例:run 48580013684 / 48305602215)。`npm audit` / `pip-audit` 的「有漏洞 ⇒ 非 0」被当成故障,整步静默中止 |
| `.github/workflows/l4-intake.yml` | 「判定」/「执行」/「总闸」/「装外部工具」(#787) | **同一份前导**,旧写法里「判定器崩了就红」这件事**全靠 `-e` 兜着**;关 `-e` 后改成显式 `if ! …; then exit 1`,失败路径仍然红 |
| `.github/workflows/auto-merge.yml` | 「扫描并合并」 | 同形前导(`set -uo pipefail`)**仍未改**:它今天没红,全靠 `if` / `[ … ] && add` / `||` 这些**结构豁免**(逐行核对过,没有第二层兜底)。要动这个文件先按本条读一遍 —— 尤其是别把 `[ 条件 ] && add …` 挪到脚本末尾 |
| `.github/workflows/web.yml` / `backend.yml` | 「判断本次改动是否触及某栈」 | 同形前导,但调用已写成 `run=$(bash scripts/ci-scope.sh web) \|\| run="run=true"`(fail-closed),不踩 |

> 一句话:**在 GHA 里,`set -uo pipefail` 是「打开更多严格开关」,不是「关掉默认的那一个」。**
> 想放行「业务上正常的非 0」,必须显式 `set +e`,并且自己把故障路径用 `exit 1` 写回来。

### 自查

```bash
# 1. 哪些 run 块还写着 set -uo pipefail(逐个确认是不是「靠 -e 兜错」)
git grep -n "set -uo pipefail" -- .github/workflows/
# 2. 把每个 run 块抠出来做语法/shlex 级检查(GHA 用 bash 跑,不是 sh)
python3 - <<'PY'
import yaml, pathlib
for p in pathlib.Path('.github/workflows').glob('*.yml'):
    for s in yaml.safe_load(p.read_text())['jobs'].values():
        for st in s.get('steps', []):
            if st.get('run'):
                head = st['run'].lstrip().splitlines()[0]
                if head.startswith('set ') or head.startswith('#'):
                    print(p.name, '·', st.get('name'), '→', head)
PY
```
