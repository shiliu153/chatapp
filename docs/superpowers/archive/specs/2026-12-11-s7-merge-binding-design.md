# S7 合并与部署的提交绑定（设计）

> **上游**：`docs/reports/2026-12-10-code-security-architecture-review.md` §S7（P1）
> **栈**：`flow`（`.github/workflows/auto-merge.yml`、`scripts/deploy_gate.py`）；若需改 job 名还会牵动
> `scripts/apply_ruleset.py` 与 `docs/`
> **状态**：§2 已实现（#751：自动合并带 `sha=<读到的 headRefOid>`，409 记跳过并继续，门禁 `contract-auto-merge-binding*`）；§3 已实现、§4 经实测**无需改名**（#737，见 §7）。**`.github/**` 的 PR 合并由主人拍板**（§五「永远不算低风险」），本会话只做设计、审 diff 与验证。
> **2026-12-15**：L2 自动合并已整体下线（`AUTOMERGE` 长期 off）—— §2 的判据门禁随 `auto-merge.yml` 一并删除；本文留档。

## 1. 现状（代码确认）

| 缺口 | 位置 | 后果 |
|---|---|---|
| 自动合并只带 PR 编号与合并方式，不带被审的头提交 | `.github/workflows/auto-merge.yml:170` | 「读到 checks 全绿」与「真正合并」之间若 PR 被更新，合进去的是**没审过的树** |
| 部署闸门只要求「所有 check 都允许」，没有「必跑集合」 | `scripts/deploy_gate.py::evaluate` | 只跑了一条无关的 check、必跑轨被 skipped，也能通过 —— 覆盖身份不成立 |
| `OK_CONCLUSIONS` 把 `skipped` 当通过 | `scripts/deploy_gate.py` | 与 GitHub required-check 语义一致，**但只有在「该跳过」时才成立**，现在的实现分不清「该跳过」与「整轨没跑」 |
| check run 名称「有重名」（本行原判断：多个工作流的 job 都叫 `test`） | `imserver.yml` / 其它 | 「按名字核对」在当前命名下不可靠，需要先统一 —— **2026-12-12 实测本行不成立**：全部 workflow 的 job 名没有一个撞名，`imserver.yml` 的 `test` 是唯一持有者（实测方法与结论见 §7.2），本轮**不改** job `name` |

## 2. 自动合并：绑定已审头提交

1. `gh pr view --json` 增加 `headRefOid`，在**读筛选条件那一次**取，记进局部变量。
2. 合并调用带上它：

   ```
   gh api -X PUT "repos/$REPO/pulls/$pr/merge" \
     -f sha="$head_oid" -f merge_method=squash -f commit_title="$title (#$pr) [auto]"
   ```

   GitHub 的合并 API 在 `sha` 与当前头不一致时返回 **409**，于是「审的是 A、合的是 A」被机械保证。
3. 409（或任何失败）不改判为「放弃」：记 `跳过：头提交已变（读时 X、现为 Y），下轮重试`，继续下一个 PR。
4. 自动合并的说明评论里写出被绑定的 SHA 前缀，便于事后对账。
5. **dry-run 分支同样要打印将要绑定的 SHA** —— 否则演练看不出这条到底有没有生效。

## 3. 部署闸门：必跑集合按改动面派生

`evaluate()` 改成「先算必跑集合，再逐条核对」，集合来源不另写一份映射：

1. `contract` **恒为必跑**（它是唯一对所有 PR 都触发的轨）。
2. 其余栈按 `scripts/ci-scope.sh <stack>` 判定 —— 该脚本已支持 `FILES_FROM=<文件> bash scripts/ci-scope.sh <stack>`
   的离线用法，配合 GitHub compare API 取合并 SHA 的改动文件清单，逐栈问「这次改动该不该跑」。
3. 规则：
   - 必跑且结论 `success` ⇒ 过；
   - 必跑但结论 `skipped` / `neutral` / 缺失 ⇒ **不通过**，问题写清「<栈> 必跑但被跳过」；
   - 不必跑（scope 说 `run=false`）时，该名字的 `skipped` 视为正常，不计入问题；
   - 任何一条 `failure` / `cancelled` / `timed_out` ⇒ 不通过（不受必跑集合影响）。
4. 判定器自己坏掉时 **fail-closed**：拿不到改动文件清单 ⇒ 按「全部栈必跑」处理（与 `ci-scope.sh` 同口径），
   并在输出里说清「因为取不到改动面，按最严口径判」。

## 4. check 名唯一化（前置条件）

「按名字核对」要求每个必跑轨在 check run 列表里**名字唯一且语义清楚**。原方案假定现状里存在
重名，要在同一次改动内把参与门禁的 job `name` 唯一化（例如 imserver 的 `test` → `imserver`），
并同步 `scripts/apply_ruleset.py` 里写死的 required contexts 与 `docs/standards/sources-of-truth.md`
的门禁清单。**不许只改名字不改规则集** —— 那会让 ruleset 指向一个再也不出现的 context，PR 永久 pending。

**2026-12-12 实测结论：当前没有重名，本轮不改 job `name`**（方法与证据见 §7.2）。三条必跑轨的
名字 `contract` / `backend` / `web` 各自唯一，与 `apply_ruleset.py::REQUIRED_CONTEXTS` 逐一相等，
且由 `scripts/test_deploy_gate.py::test_check_names_are_registered_contexts` 机械钉住 ——
以后谁改 job 名不同步规则集，contract 轨会红。

## 5. 验收（可自证，全部机械）

| 项 | 判据 |
|---|---|
| 头提交绑定 | `test_auto_merge` 类用例（或 `act`/脚本级）断言：合并调用里出现 `sha=<读到的 headRefOid>`；head 变了的分支不调用合并且记「头提交已变」 |
| 必跑集合 | `scripts/test_deploy_gate.py` 补三类用例：①必跑轨 skipped ⇒ 不通过；②不必跑轨 skipped ⇒ 通过；③只有无关 check 全绿 ⇒ 不通过 |
| 名称唯一 | 同一次改动内 job 名与 `apply_ruleset.py` 的 required contexts 一致；跑该栈门禁（`scripts/verify.sh contract`）绿 |
| fail-closed | 取不到改动文件 ⇒ 报「按最严口径」且不通过（用例里用一个假的失败注入） |

## 6. 不做

- 不开 auto-merge（仓库 `allow_auto_merge=false`，这条纪律不变）；本文只让**已经会跑的**自动合并在「合什么」上不再含糊。
- 不引入第三方 action 做这件事：两步都要能读、能测、能在本地跑。

## 7. 实现记录（#737，部署闸门侧）

### 7.1 §3 落地形态

| 契约要求 | 代码落点 |
|---|---|
| 先算必跑集合，再逐条核对 | `scripts/deploy_gate.py::derive_required`（算集合）→ `evaluate(check_runs, required)`（核对）；`main` 先取改动面再判 |
| `contract` 恒必跑 | `ALWAYS_REQUIRED` |
| 其余栈用 `FILES_FROM=<文件> bash scripts/ci-scope.sh <stack>` 的离线用法 + compare API | `fetch_changed_files`（`/compare/<父>...<目标>`）+ `scope_runs`（写临时清单喂 `FILES_FROM`）；**没有第二份「文件 → 栈」映射** |
| 必跑但 `skipped` / `neutral` / 缺失 ⇒ 不通过 | `evaluate` 的必跑分支（问题文案「必跑但被跳过」/「根本没跑」）与 `REQUIRED_OK = {success}` |
| 不必跑时 `skipped` 正常 | `evaluate` 只对 `required` 里的名字加严；`OK_CONCLUSIONS` 仍是「不判红」集合（与 `l4_intake.py::RED_CONCLUSIONS` 互补，`test_l4_intake.py` 对撞） |
| 任何 `failure` / `cancelled` / `timed_out` ⇒ 不通过（不受必跑集合影响） | `conclusion not in OK_CONCLUSIONS` 分支先判，与 `required` 无关 |
| 拿不到改动面 ⇒ 全部栈必跑 + 说明「按最严口径」 | `derive_required` 对 `None` / 空清单的处理；来源含「父提交取不到」「compare API 报错」「文件数打到 compare 的 300 上限」 |

自测：`scripts/test_deploy_gate.py`（`contract-deploy-gate-selftest`）覆盖 ①必跑轨 skipped 拒
②不必跑轨 skipped 放 ③只有无关 check 全绿拒 ④取不到改动面 ⇒ 全栈必跑且拒，另外把「必跑集合
与 `ci-scope.sh` 用法行」「必跑名字与 `apply_ruleset.REQUIRED_CONTEXTS`」做成对撞用例。

### 7.2 §4 实测：当前没有 check 重名

两条独立证据（2026-12-12，仓库 `shiliu153/chatapp`）：

1. **静态**：把 `.github/workflows/*.yml` 里每个 job 的 check 名（有 `name:` 取 `name`，否则取
   job id）抽出来比对 —— 不重复。`backend.yml` 的 `test` 显式命名为 `backend`、`web.yml` 的
   `check` 命名为 `web`、`contract.yml` 的 `contract` 命名为 `contract`；`imserver.yml` 的 `test`
   是 `test` 这个名字的唯一持有者，其余为 `app-ui` / `analyze-and-test` / `smoke` /
   `release-apk-audit` / `pr-body` / `backend-scope` / `web-scope`。
2. **动态**：对 `origin/main` 上最近 17 个提交逐个拉 `check-runs?filter=latest`，按「同一提交上
   同名 check 是否来自不同 workflow run」判重 —— 只有 `sweep`（`auto-merge.yml` 的定时任务在
   同一提交上跑了两轮）出现过同名单条多 run，它不在任何必跑集合里，且两轮的结论都参与逐条核对。

结论：**不满足「同一 name 在不同 workflow、且同一 PR 都可能触发」**，因此本轮不改 job `name`、
不动 `scripts/apply_ruleset.py`，也不需要在 GitHub 重新应用 ruleset。
