# S7 合并与部署的提交绑定（设计）

> **上游**：`docs/reports/2026-12-10-code-security-architecture-review.md` §S7（P1）
> **栈**：`flow`（`.github/workflows/auto-merge.yml`、`scripts/deploy_gate.py`）；若需改 job 名还会牵动
> `scripts/apply_ruleset.py` 与 `docs/`
> **状态**：§2 已实现（#751：自动合并带 `sha=<读到的 headRefOid>`，409 记跳过并继续，门禁 `contract-auto-merge-binding*`）；§3 / §4 在实现中（#737：部署闸门必跑集合）。**`.github/**` 的 PR 合并由主人拍板**（§五「永远不算低风险」），本会话只做设计、审 diff 与验证。

## 1. 现状（代码确认）

| 缺口 | 位置 | 后果 |
|---|---|---|
| 自动合并只带 PR 编号与合并方式，不带被审的头提交 | `.github/workflows/auto-merge.yml:170` | 「读到 checks 全绿」与「真正合并」之间若 PR 被更新，合进去的是**没审过的树** |
| 部署闸门只要求「所有 check 都允许」，没有「必跑集合」 | `scripts/deploy_gate.py::evaluate` | 只跑了一条无关的 check、必跑轨被 skipped，也能通过 —— 覆盖身份不成立 |
| `OK_CONCLUSIONS` 把 `skipped` 当通过 | `scripts/deploy_gate.py` | 与 GitHub required-check 语义一致，**但只有在「该跳过」时才成立**，现在的实现分不清「该跳过」与「整轨没跑」 |
| check run 名称有重名（多个工作流的 job 都叫 `test`） | `imserver.yml` / 其它 | 「按名字核对」在当前命名下不可靠，需要先统一 |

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

「按名字核对」要求每个必跑轨在 check run 列表里**名字唯一且语义清楚**。现状里存在重名，
所以在同一次改动内，把参与门禁的 job `name` 唯一化（例如 imserver 的 `test` → `imserver`），
并同步 `scripts/apply_ruleset.py` 里写死的 required contexts 与 `docs/standards/sources-of-truth.md`
的门禁清单。**不许只改名字不改规则集** —— 那会让 ruleset 指向一个再也不出现的 context，PR 永久 pending。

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
