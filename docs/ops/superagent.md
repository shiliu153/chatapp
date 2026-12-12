---
状态: 生效中
复核: 每次派单 / 排障前
---

# superagent 运维手册(WSL)

> 面板:`http://127.0.0.1:3082`(Windows 浏览器直接开)。Overview 只列「需要人」的项;健康时是空的。
> 设计见 [docs/superpowers/specs/2026-11-07-superagent-dev-workflow-design.md](../superpowers/specs/2026-11-07-superagent-dev-workflow-design.md),
> 实施计划见 [docs/superpowers/archive/plans/2026-11-07-superagent-dev-workflow.md](../superpowers/archive/plans/2026-11-07-superagent-dev-workflow.md)(已交付、已归档)。

## 1. 启停与身份

| 事 | 命令 |
|---|---|
| 启动 / 查状态 / 停止 | `wsl -e bash /root/start-superagent.sh start` / `status` / `stop` |
| 状态退出码 | `0` 正常 · `1` 没跑 / 跑了两份 / 不响应(可试重启)· `2` 某部件报错(重启无效)· `3` 等设置 |
| agent 账号 | `~/.local/bin/gh-agent api user --jq .login` → `shiliu655` |
| agent 检出 | `/root/dsh-superagent`(升级就是 `git pull && pnpm install && pnpm build`) |
| 仓库母体 | `/root/src/chatapp`;工单 worktree 在 `/root/.dsh/state/superagent/work/` |
| 数据 | `/root/.dsh/state/superagent/orchestrator.sqlite`(**升级前必须备份**) |
| 模型 | `wb-pool` / `cn:deepseek-v4.1-flash`,经本地兜底代理(`127.0.0.1:8788`,见 §10),密钥在 `/root/.dsh/superagent.env` |
| 代理 | WSL 内自建 **mihomo**(`127.0.0.1:7890`,systemd `superagent-proxy`),宿主 `:7897` 兜底 —— 见 §12 |
| 启动脚本源码 | `scripts/superagent-start/start-superagent.sh`(部署到 `/root/start-superagent.sh`,2026-11-09 前是无版本控制的孤儿文件) |

> **提交身份(2026-11-12 补,有实测事故)**:worker 的 `user.name` / `user.email` 必须是
> `shiliu655` / **`341319034+shiliu655@users.noreply.github.com`**(即 `<账号ID>+<login>`,ID 前缀不能省)。
> 旧格式 `shiliu655@users.noreply.github.com` 目前也能解析对,但**用显示名拼就一定会错**:
> 2026-11-10 的 `ef96a09`(U-2,21 文件 +1087 −65)被写成 `chenfu@users.noreply.github.com`,
> GitHub 按用户名解析到了**另一个同名的 2010 年老账号**(Fu Chen / London UK),
> 于是仓库侧栏 Contributors 凭空多出一个陌生人、记着「1 个 commit」——排查了整整一轮才定位。
> 该 commit 现在只挂在 `refs/pull/226/head` 上(分支已删、内容已随 PR #226 squash 进默认分支),
> 所以**不影响代码**,但这条归因撤不掉(GitHub 永久保留已合并 PR 的 head ref)。
> 母体 `/root/src/chatapp` 的 `.git/config` 已按 ID 前缀设好;worker 若显式传
> `-c user.email=…` 或 `GIT_AUTHOR_EMAIL`,也必须照这条写。

**面板当前设置**(2026-11-07):`maxWorkers=2`、`blockedCommands=[ssh, scp, rsync]`、
`prepare` 只做 `git fetch` + `git worktree add`(代理不写在这里)、
prompt `scope`/`delivery` 追加了本项目条款(一单一条栈、verify 唯一入口、app UI 必须 draft)、
eval 模式 `observe`、允许清单只有 `shiliu153`。

## 2. 本地验证环境(worker 靠它自证)

| 组件 | 位置 / 版本 | 说明 |
|---|---|---|
| MySQL + Redis | `docker compose -f docker-compose.ci.yml up -d --wait` | 母体检出是 MySQL `127.0.0.1:13306`、Redis `127.0.0.1:16379`(端口刻意避开 Windows 本机 3306/6379);**工单目录不起在母体这套上**,`scripts/verify.sh backend` 会按目录派生自己的栈(见 [dev-commands.md](../standards/dev-commands.md)「并发跑后端验证」) |
| 后端解释器 | `~/venvs/chatapp`(3.12) | `scripts/verify.sh bootstrap` 建;CI 用 3.11,差异见 §6 |
| Node | `~/node22`(22.x,与 `web.yml` 一致) | Node 24 会让 web 一条 jsdom 用例失败 |
| Flutter | `~/flutter`(3.47.2,与 `app.yml` 一致) | **不要**用 `/mnt/d/.../flutter`(Windows SDK) |

一条命令跑全部五栈:`cd <工单目录> && scripts/verify.sh all`。
**web / app 必须在 Linux 文件系统上跑**——`/mnt/*` 是 9p,慢到 vitest/flutter 超时(脚本会拒绝)。

新增 WSL 发行版或换机器时的依赖清单:`docker`(Docker Desktop 的 WSL 集成)、
`python3.12-venv`、`unzip`、`xz-utils`、`git`、`tmux`。

## 3. Ticket 卡住了怎么处理

| 现象 | 处置 |
|---|---|
| **派单后一直没动静**(面板 Overview 无 Working、`work/` 下没有新目录) | **先看 `setup.code`**(2026-12-07 起):`bash /root/start-superagent.sh status` 里 `setup` 非 null(`setup.code=agentCliSignedOut`,output 形如 `Get https://api.github.com/user: EOF`)时 worker 一个评论都不读,**修法是 `systemctl restart superagent-proxy` + 重启 worker**,不要去查网络或轮询。巡检第七项会自动把这一条报出来(§15)。**再确认「是否入队」**,不要先怀疑 worker / Docker / 模型 —— 见 §4 的「入队三连」。`status` 全绿也不能证明评论已进队列。**最后看游标新鲜度(巡检第四项,§15)**:`github-cursor:*` 落在几小时前而通知里躺着未读 ⇒ 是通知轮询停摆,不是评论没发出来 |
| `person / blocked`、`person / failed` | 在面板上直接回一句让它继续;或 **Retry**(新 Assignment,同 Session / 同目录 / 同分支) |
| `person / delivery` | Input 没送达,重试是唯一解法,**不要**删工单 |
| `The prepare command failed` | 输出里写着原因(克隆路径、代理、ref 冲突)。修好后 Retry |
| 工单跑到一半不动 | 先看面板 `load` 与 `worker` 健康位;进程在就 Retry,进程没了按 §1 重启 |
| `verify.sh` 报「没有可用的 venv」 | 跑 `scripts/verify.sh bootstrap` |
| 面板 `github` 亮红、报 `N consecutive failed polls … EOF` | 网络层断连(不是 token、不是限流),**新评论/派工不会被读到**。先按 §11 的探针确认,再重打补丁 |
| **工单静默死掉**(issue 里没有回执、`work/` 里有半成品改动、却一直没 PR) | 先看工单记录:`sqlite3 -readonly /root/.dsh/state/superagent/orchestrator.sqlite "select value from ticket where id like '<前 12 位>%'"`,读 `assignments[-1].report`。若形如 `{"state":"failed","summary":"LlmError: Provider finish_reason: error"}` ⇒ **模型网关侧的瞬时错误**:worker 连续试三次就结束这一单,**并且不会在 issue 里留言**,于是看起来像「派了没动静」。修法是**在原 issue 里重新 `@` 派一次**(并要它丢掉上一轮的半成品旧 worktree),既不用重启 worker 也不用查代码。2026-12-11 在 #699 上实测过一次(第一次跑 6 分钟就死,LlmError 连击三次;重新派单后正常)。若同时 `github: error`,先按上一条处理网络 |

## 4. 一次工单的完整闭环(人工部分)

**第 0 步(强制):派单前确认 WSL 与 superagent 在跑。**

派单动作是「在 issue 里评论 `@shiliu655`」,而读评论的 superagent 跑在 WSL 里。
WSL 没起来时那条评论**不会有人读** —— 单子看起来派了、实际在空转,和下面 §4.1
记的「静默丢单」长得一模一样。所以每次派单前先跑:

```powershell
pwsh -File scripts\superagent-start\ensure-running.ps1
```

退出码 `0` = 可以派单;`1` = 拉不起来,别派。它会自动拉起 WSL(冷启动实测 ~20s)、
清掉 WSL 被强杀留下的 stale 锁、等到 superagent 能接单,并顺带报告出口代理 /
模型兜底 / docker 是否就绪。细节与实测见 §13(含**为什么必须是 `pwsh` 而不是 `powershell`**)。

然后才是:

1. 面板 / issue 收到「PR #N 就绪」→ 评审 diff(它只是「就绪」,不等于可合)。
2. 碰 `app/` 的:PR 应为 draft → 拉分支到 Windows → 装模拟器 → 逐页手测截图 → 贴进 PR → 勾模板第 4 项。
3. 门禁轨全绿 → **squash 合并** → 删分支。
   必需检查只有 `contract` / `backend` / `web` 三条(2026-11-12 起);其余轨按改动面触发,`app/` 相关要等 `app` / `app-ui` 绿。
   **别在母体里 `git push origin --delete`**:母体没有 credential helper,https remote 会**静默挂住**
   等输入(不是报错)。删已合并分支用页面,或 REST
   `DELETE /repos/shiliu153/chatapp/git/refs/heads/<branch>`(token 用 `~/.dsh/github-mcp-token.txt`)。
4. **合并后立刻收尾:一条命令(L1)**
   ```bash
   wsl -e bash -c 'bash /root/src/chatapp/scripts/superagent-closeout.sh --apply'
   ```
   它依次做:探测并导出代理 → `fetch origin`(默认 refspec,拉全部 head;不写死 ref 名) → 母体 `pull --ff-only`
   (**脏工作区 / 有本地提交时拒绝并退出 2**,绝不猜测)→ `superagent-prune.sh --apply` →
   报告 Windows 仓库是否跟上。末尾给一行机器可读状态:

   ```
   CLOSEOUT ok mother=<sha> windows=<sha> same=yes|no pulled=0|1 prune=ok(n)|warn|skipped mode=apply
   ```

   - **Windows 仓库不由它改动**:WSL 的 git 在 `/mnt/*` 上会把 CRLF 工作区搞乱。`same=no` 时自己在 Windows 侧跑
     `git -C D:\pycharmproject\chat_app pull --ff-only`(或交给每小时定时任务)。
   - **fetch 失败不算失败**(issue #108 那一类):退回本地记录的 `origin/<默认分支>` 判定 + 打警告;
     只有「落后又拉不动」才退出 2。
   - `--check` 只报告不动手;`--quiet` 只在有动作/异常时说话(定时任务用)。
   - **快进不发第二次网络请求**:fetch 成功后只用 `git merge --ff-only origin/<默认分支>` 做纯本地快进。
     旧版这一步是 `git pull`,而 `pull` 内部会**再 fetch 一次** —— 于是刚被上面容错掉的抖动会在这里变成
     `die`,收尾停在进行到一半(决定同步之后、prune 之前)。2026-11-07 实测踩到过一次
     「fetch 成功了、紧接着 pull 报 gnutls 握手失败、收尾退出 1」。
   - 自测:`bash scripts/test_superagent_closeout.sh`(11 条,纯本地 git 仓库,不联网)。
   - ⚠️ **鸡生蛋**:脚本自己也在母体里,所以「脚本刚上线 / 刚更新」时要先手动引导一次
     `git -C /root/src/chatapp pull --ff-only`(带代理),之后才能用它。
   - 母体不自动跟随 `origin/<默认分支>`,而 prune 脚本就住在母体里 —— **先 pull 再 prune** 的顺序不能反。

   **`prune` 的判定值(看 closeout 输出或单独跑时)**:

   | 值 | 含义 | 会不会清 |
   |---|---|---|
   | `merged=yes` | `git cherry` 按 patch-id 认出来了(**单提交**分支 + squash 时成立) | 会 |
   | `merged=yes-pr` | patch-id 认不出(分支有多个提交,被 squash 成一条),改问 GitHub「这个 head 有过已合并的 PR 吗」 | 会 |
   | `merged=no` | 两条都不成立(或网络不通、`GH_CLI` 不可用) | **不会**,只报告 |
   | `merged=empty` | 分支上**一个提交都没有**(`ahead=0`)—— 工单刚建 worktree / 正在写第一个文件 | **不会**,只报告(2026-11-08 补) |
   | `dirty≠0` | worktree 有未提交/未跟踪文件(常见:`app/macos/Flutter/` 这类生成物) | **不会**,先自己清干净 |
   | `merged=…(skip:assignment 在跑)` | 分支合没合并都不重要:**编排器里这条工单还有 `running` / `pending` 的 assignment**,目录正在被用 | **不会**,等它结束再收(2026-12-07 补) |

   **`skip:assignment 在跑` 是给「合并后立刻收尾」这条常规动作补的护栏(2026-12-07)**:
   那天合并 PR #627 后马上跑 `closeout --apply`,prune 只看了「分支已合并 + 工作区干净」,
   把 worker 正在用的 `app-bot-feedback-…` 目录抽走,assignment `9d6ece52` 随即报
   `working-directory: directory does not exist` 后重建重跑,白烧一轮。现在 prune 会以
   **只读**方式查 `~/.dsh/state/superagent/orchestrator.sqlite`,凡有 `running` / `pending`
   assignment 的工单(目录名与分支名的后缀就是工单 id 的前 12 位)一律跳过;拿不到库
   (不在 worker 宿主上 / 没装 `python3`)则**退回旧行为**并打一行说明 —— 这脚本也会在别人
   机器上跑,不能因为读不到库就一个都不清。自测见 `scripts/test_superagent_closeout.sh` 的 I 段
   (在跑 → 保留;同一目录把状态改成 `ended` → 照常清理;库不存在 → 照常清理)。

   **`merged=empty` 为什么必须单独一档**:空分支在 `git cherry` 下没有任何 `+` 行,
   旧版会因此判成 `merged=yes` —— 干净的空 worktree 会被 `worktree remove --force` 删掉,
   而它很可能正在干活。2026-11-08 实测时 #125 的 worktree 是靠 `dirty=3` 才没被删的。
   判不出来时唯一安全的动作是保留;真的废弃了,人手 `git worktree remove` 收尾。

   **`refs/dsh-superagent/*` 的清理(2026-11-08 补)**:这些临时引用**无法反查属于哪个工单**,
   所以只在「本轮一个 worktree 都没保留」时才删;只要还有在飞 / 未合并 / 有改动的 worktree,
   就打印「本次不动 refs/dsh-superagent/*」并原封不动(旧版一刀切删,会把在飞工单的引用一起删掉)。

   **退出码(2026-11-07 #108 修复后的行为)**:`0` = 正常,含「无可清理」的空转 —— 此时
   **根本不联网**(不 fetch、不动 `refs/dsh-superagent/*`);`2` = 确实有工单 worktree 但 fetch 不通
   (或判定 / 清理出错),**一个 worktree 都没删**,修好网络或代理再跑。

   网络兜底用的是 `/root/.local/bin/gh-agent`(可用 `GH_CLI=...` 覆盖,置空即关掉)。
5. 纯文档 PR(只动 `docs/**`):**2026-11-12 起也有 check** —— `contract` 必跑,`backend` / `web` 通常被
   `scope` 判定为 `skipped`(required 语义里视为满足)。本地 `scripts/verify.sh contract` 绿 + `contract` 轨绿
   即可 squash 合并,不必再单独占一轮确认。
   2026-11-08 起这一步在**白名单内**(`docs/api/`、`docs/milestones.md`)已由
   `.github/workflows/auto-merge.yml` 自动完成(见 §8);`docs/superpowers/`、`docs/ops/`、`docs/pitfalls/`
   等仍在 `DENY_PREFIXES`,必须人合。

**派工与关单的两条硬规矩(2026-11-07 补,两条都是「不报错、只沉默」的坑)**:

- **派工后约 2.5 分钟核回执,「3 分钟仍为空再补发」,而且要用「入队三连」核,不能只看游标**。
  见下面 §4.1(2026-11-08 实测:正常轮询延迟就有 2.5 分钟,2 分钟窗口会误判成丢单)。
- **PR 正文必须有 `Closes #<编号>`**。GitHub 只认 `Closes` / `Fixes` / `Resolves`,
  正文别处提到编号不算,squash 提交信息里带编号也不算。漏写 = 合并后 issue 一直悬着
  (#102 就这么悬了两小时)。实测记录见计划文档 §10.1。

### 4.1 派单后必须做「入队三连」(2026-11-08 补,踩过一次真的丢单)

`@shiliu655` 的评论**不等于**工单已入队。2026-11-08 实测:#129 / #130 两台单在 19:02 派发,
13 分钟后 `work/` 仍然空、issue 里连回执都没有,而 `status` 全部 `ready`、模型兜底代理也 `ok` ——
最后查明是**评论压根没进队列**。

**三件都要真、缺一就是没入队**(把 `<n>` 换成 issue 号):

```bash
# 1) 线程是否建立 + 是否真的产生了 trigger
wsl -e bash -c 'python3 - <<PY
import sqlite3
db=sqlite3.connect("file:/root/.dsh/state/superagent/orchestrator.sqlite?mode=ro",uri=True);c=db.cursor()
n="<n>"
print("thread        :", c.execute("select count(*) from thread where key=?",(f"github:{n}",)).fetchone()[0])
print("trigger_thread:", c.execute("select count(*) from trigger_thread where thread=?",(f"github:{n}",)).fetchone()[0])
print("cursor        :", c.execute("select value from kv where key=?",(f"github-cursor:{n}",)).fetchone())
print("tickets       :", c.execute("select count(*) from ticket where value like ?",(f"%github%{n}%",)).fetchone()[0])
PY'
# 2) 有没有真的开了 worktree(目录名带 ticket id)
wsl -e bash -c 'ls -1 /root/.dsh/state/superagent/work/'
# 3) issue 里有没有回执评论(面板 Overview 有没有 Working)
```

**⚠️ 最容易误判的一点:游标前移 ≠ 入队。** `github-cursor:<n>` 在读取该线程后**无论有没有产出
trigger 都会前移**;真正的判据是 `thread` / `trigger_thread` / `ticket` 三张表有没有记录。
今天的现象正是「`github-cursor:129` 已推进到 19:04:55,而 `trigger` / `thread` / `ticket` 全空」。

**机制**(`src/sources/github.ts::pollNotifications` + `readThread`):读线程评论的取数起点是
`max(该线程自己的游标, 全局通知游标)`,再对每条评论做 `fresh()` 过滤。于是「评论早于上一轮通知
游标」时会被结构性过滤掉,而游标照常前移 —— 这条评论就**永久丢失**,且**没有任何错误日志**
(所以 `status` 不会报错)。新建 issue 60 秒内派单是高发场景,但 2026-11-08 证实在
**已存在的 issue 上、合并后紧接派单**时同样会发生。

**判据窗口:派工后等约 2.5 分钟,「3 分钟仍为空再补发」——别用 2 分钟。**
2026-11-08 派发 #131 时实测:正常轮询延迟本身就约 **2.5 分钟**(派发后 **95 秒**三张表
仍然全空,**170 秒**时 `thread` / `trigger_thread` / `ticket` 齐全)。所以「2 分钟内确认」
这个窗口会把**正常入队**误判成丢单:**重复派发**——多开一个 worktree、多占一个 worker
位,两单改同一批文件还会在合并时打架。看到空不等于丢了,先到 3 分钟。

**处置:3 分钟仍为空,补发一条新评论,不要改 issue 正文。** 正文触发只认 opening
(`issueTrigger` 取 `created_at`),后改正文不会被读;而新评论的时间戳一定晚于旧游标,
能被正常收进来。重发同一条指令是无害的(trigger id 幂等),**漏发才是时间损失**。
2026-11-08 首例补发后 2 分钟内 `thread` / `ticket` / `worktree` 三样齐全,worker 也立刻
回了认领评论(那是补发的响应速度,不是正常入队的延迟 —— 别拿它当基准定窗口)。

**顺带记住**:`work/` 长时间为空 + `status` 全绿 = 先查入队,再查 worker。排查顺序反了会白等十几分钟。

实测记录:计划文档 §10.2(2026-11-07 首例,新建 issue 60 秒内派工)、§10.3(2026-11-08 复发,
已存在的 issue + 合并后紧接派单,证明旧经验「≥90 秒再核」不够)、本节(2026-11-08 派发 #131,
正常轮询约 2.5 分钟 → 核验窗口定在「3 分钟仍为空再补发」)—— 判据只能看 `thread` /
`trigger_thread` / `ticket` / `work/` 四样,不能看游标。

### 4.2 三张表都有、就是不开单:去读 `decision`

2026-11-13 补。`thread` 有、`trigger_thread` 有、`ticket` **没有** 时,说明「读到了,但没判成工单」。
这时 `thread` / `trigger` 两张表已经帮不上忙,要看判定表:

```bash
wsl -e bash -c 'python3 - <<PY
import json, sqlite3
db = sqlite3.connect("file:/root/.dsh/state/superagent/orchestrator.sqlite?mode=ro", uri=True)
n = "285"   # ← 你的 issue 号
for tid, val in db.execute("select id, value from decision where thread=?", ("github:" + n,)):
    d = json.loads(val)
    print(tid[:8], d.get("kind"), d.get("reason"))
PY'
```

`reason[].code` 是最有用的那一格,已知三种(2026-11-13 实测):

| `kind` / `code` | 含义 | 去查什么 |
|---|---|---|
| `ignore` / `no_mention` | 评论里的 `@<agent>` 没被认成「在叫我」 | 评论是否在**开头**、有没有被 Markdown 包裹;补发一条新评论(§4.1) |
| `unavailable` / `timeout` | **模型调用超时**(判定那一步没跑完) | `journalctl -u superagent-failover -n 30`:有没有 `ETIMEDOUT` / `network:…`;WSL 出网是否被 VPN 拦(§12.0) |
| `unavailable` / 其它 | 判定器自身报错 | 面板 `errors` 与 `/root/dsh-superagent/.artifacts/*.log` |

**这一层原来完全不可观测**:`unavailable` 只在库里留一行,issue 里没有任何痕迹,面板上也只是
「评论发出去了、没动静」。`scripts/superagent-health`(§15)能事后发现「thread 有、ticket 没有」,
但**为什么**只能按上面这张表查。


## 5. 升级与回滚

```bash
# 1) 确认没有 Executor 正在跑(面板 Overview 无 Working)
cp /root/.dsh/state/superagent/orchestrator.sqlite /root/.dsh/state/superagent/orchestrator.sqlite.bak-$(date +%F)
cd /root/dsh-superagent && git pull && pnpm install && pnpm build
wsl -e bash /root/start-superagent.sh restart   # 从 Windows 侧执行
wsl -e bash /root/start-superagent.sh status
```

新版迁移过的库**旧版打不开**:回滚必须用上面那份备份。升级后检查面板 Prompts 里标注 `Default updated` 的段。

## 6. 已知偏差(出现「本地绿 CI 红」时先看这里)

| 偏差 | 影响 | 处理 |
|---|---|---|
| 本地 Python 3.12 / CI 3.11 | Django 5.2 两边都支持;极少数库行为不同 | 优先怀疑版本差异;必要时给 compose 加 `python:3.11` 服务 |
| 生成物校验忽略行尾 | Windows 检出是 CRLF,WSL 的 git 会把全仓算成改动 | 脚本用「比内容」而不是 `git diff --exit-code` |
| WSL 用 Docker Desktop 的引擎 | 容器端口发布在 Windows 宿主上 | 所以 13306/16379 避让本机 3306/6379 |

## 7. 授权与边界(改之前想清楚)

- 允许清单只有 `shiliu153`;bots 仅 `dependabot[bot]`;eval 模式 `observe`(proactive 只记录不执行)。
  **L4 不依赖 `eval.mode`**:需求自动入队是确定性 workflow,不是 LLM proactive —— 见 §14。
- `blockedCommands` 只是按命令名拦的 shim,**不是安全边界**;真正的边界是
  `/root/.ssh` 保持为空 + 人合 PR + 面板不配 merge CLI。
- agent 以自己的账号(`shiliu655`)提交与评论,所有动作都在仓库可见。

## 8. 自动合并(L2,2026-11-08 起)

> 设计见 [自动化阶梯 spec](../superpowers/specs/2026-11-08-superagent-automation-ladder-design.md) §4。
> 一句话:**worker 没有「被授予」合并能力**;合并由 GitHub Actions 里的**确定性脚本**按白名单执行。
> 注意口径(2026-11-12 P0 审计后修正):worker 的 PAT 有 `repo` 权限,`gh-guard` 只是
> 按命令名拦的 shim —— 技术上它仍能绕过(见 §9)。真正的边界是 **ruleset(禁直推 + 必须走 PR)
> + required status checks + 每天的对账/告警**,不是「worker 不会」。

| 事 | 命令 / 位置 |
|---|---|
| 开关(唯一总闸) | `gh variable set AUTOMERGE --body on\|off --repo shiliu153/chatapp` |
| 白名单(唯一事实来源) | `.github/workflows/auto-merge.yml` 里的 `WHITELIST_PREFIXES`,当前是 `docs/api/`、`docs/milestones.md`(2026-11-12 再收窄:移除了 `docs/security/` 与 `docs/reviews/`,它们的审计报告里有「验收/建议批次」这类强指令语义);`docs/superpowers/`、`docs/pitfalls/`、`docs/ops/`、`docs/security/`、`docs/reviews/` 都在 `DENY_PREFIXES` 里 |
| 手动跑一轮(不合并) | `gh workflow run auto-merge.yml -f dry_run=true --repo shiliu153/chatapp` |
| 看日报 | Actions → `自动合并（白名单）` → 每次运行的 **Summary**(合并了谁 / 跳过了谁 / 为什么) |
| 看审计痕迹 | 被合并的 PR 上有一条评论(命中白名单、checks 结论、revert 命令) |
| 紧急停 | 把 `AUTOMERGE` 设为 `off`;下一轮扫描直接退出 0,不合并任何东西 |
| 回滚一次自动合并 | `git revert --no-edit <sha> && git push origin main`(人做) |

**启用记录**:2026-11-08 `AUTOMERGE=on` 并当场验证两件事 —— ①`workflow_dispatch` 干跑一轮(exit 0,无 PR 时只写「没有开着的 PR」);
②首个真实样本就是本文这次改动所在的 PR:它只动 `docs/`,在 checks 通过后被 workflow 自己合并,PR 上留下了
「自动合并(L2)」审计评论与合并 SHA。此后 `docs/**` 的 PR 不需要人点合并。

**合并条件**(全部满足才合):开关开 · base=<默认分支,当前 `main`> · 非 draft · 作者是 `shiliu655` · 1–20 个文件**全部**命中白名单 ·
无 `no-auto-merge`/`blocked`/`needs-human` 标签 · checks 无未完成且无失败 · **至少有 1 个 check 结论是 SUCCESS**(2026-11-12 起:
旧版把「0 个 check」当成通过,于是 workflow 没触发 / paths 不匹配 / GitHub 抖动时,PR 会在零验证下被合进默认分支)·
`mergeable=MERGEABLE` · 近 24h 的 `[auto]` 合并数 < 8。

> **为什么现在纯文档 PR 也有 check**:contract / backend / web 三条轨已在 2026-11-12 去掉
> `paths` 过滤并被设为默认分支的 required status checks(见 §8.1),所以任何 PR 都会产生它们。

**头提交绑定**(2026-12-12,报告 S7 §2):合并调用带 `sha=`,值是**读筛选条件那一次**
`gh pr view --json` 响应的 `headRefOid`。GitHub 在它跟当前头不一致时回 **409**(「审的是 A、
合的是 B」的那段空窗由 API 关掉);
409 记一行「跳过:头提交已变(读时 X、现为 Y),下轮重试」并**继续下一个 PR**,不是放弃整轮,
下一轮重新读 checks 再判。审计评论与 `dry_run=true` 的扫描表里都写着被绑定的 SHA 前缀,事后可对账。
判据由门禁 `contract-auto-merge-binding`(`scripts/test_auto_merge.py`)兜住 —— 删掉 `-f sha=` 即红。

**人的否决票**:给 PR 打 `no-auto-merge` 标签即可永久拦住它(比关总闸精确)。

**已知偏差(出现异常先看这里)**:
- 用 `GITHUB_TOKEN` 合并**不会**触发默认分支上的 `push` 轨。仓库里**没有** `AUTOMERGE_TOKEN`
  secret(2026-11-12 核对),所以这条偏差现在**一直成立**。补偿是 PR 轨本身已经全量跑过
  (contract/backend/web 不再按 paths 跳过),且 worker 巡检每 15 分钟兜底检查默认分支的 CI 红轨
  (§15 的第五项;2026-11-16 之前这件事由 `main-health.yml` 建 issue 承担)。
  **补法**(2026-11-12):建 fine-grained PAT(只对 `shiliu153/chatapp`,Contents 读写 +
  Pull requests 读写,90 天过期),然后:

  ```powershell
  $env:AUTOMERGE_TOKEN = "github_pat_..."
  python scripts/set_automerge_token.py --dry-run   # 只验证 admin 权限
  python scripts/set_automerge_token.py             # 真写(sealed box 加密)
  ```

  不要复用 `~/.dsh/github-mcp-token.txt` 那个 classic PAT(`repo` 全权限):把它放进
  Actions secret 等于给每条 workflow 发「能改 workflow / 能发 Release」的凭据。
- 纯文档 PR 现在**也有 check**(三条必跑轨),「没有 check」不再是正常形态。
- `gh` 在 worker 的 PATH 里,shim 只按命令名拦 ⇒ **技术上**它能绕过。2026-11-08 起有
  `scripts/gh-guard`(见 §9),2026-11-12 补上了 `gh api` 的 REST 合并 / Release 端点;
  但它**不是安全边界**,真正的边界见 §8.1。
- ~~默认分支目前没有任何分支保护~~ → **2026-11-08 已开 ruleset**(`默认分支(main): 必须走 PR + 禁强推`):禁删除、禁强推、
  必须走 PR(0 个 approval 即可合,以兼容自动合并);`shiliu153` 在 bypass 名单里,worker 账号不在。
  实测:worker 账号直推默认分支被拒(`push declined due to repository rule violations`),推特性分支照常。
  **2026-11-11 默认分支由 `master` 改名成 `main`,而 ruleset 的 include 仍写着 `refs/heads/master`**
  —— 规则对 `main` 不生效,等于裸奔了约 20 小时。2026-11-12 已把 include 改成
  `refs/heads/main` + `refs/heads/master`(过渡期两个都保)。**改名后必须同步检查 ruleset 的 ref_name。**

### 8.1 默认分支的 required status checks(2026-11-12,P0 审计)

审计发现 ruleset 里**没有任何 required status check** —— GitHub 层面允许合并红 CI 的 PR,
「CI 全绿才合并」纯靠人;`required_approving_review_count` 也是 0,作者可自审自合。
2026-11-12 起:

- `contract`、`backend`、`web` 三条设为必需检查。**context 名 = check run 的 name =
  job 的 `name:` 字段**(不是 `workflow / job` 拼接),所以三个 job 已显式命名为
  `contract` / `backend` / `web` —— 用默认的 `test` / `check` 会与 imserver 等同名 job 产生歧义;
- 对应三条 workflow **去掉 `paths` 过滤**。required check 必须「每次 PR 都出现」:
  按 paths 跳过会让 PR 永久 pending,或者(更糟)让「没有 check」被当成绿;
- **重活按改动面跑**(2026-11-12 二次修正,开发频率高的项目必须这样):三条轨的 job
  总是出现(required check 必须如此),但 backend / web 先跑一个秒级的 `scope` job
  判本次改动是否触及该栈([scripts/ci-scope.sh](../../scripts/ci-scope.sh));
  无关时 `test` / `check` job 被跳过 —— check 结论是 `skipped`,required 语义里视为满足。
  只有真碰 `chatapp/**`、`perf/**`、`docs/api/**`、`app/pubspec.yaml` 才跑后端全量;
  真碰 `web/**`、`imserver/tests/fixtures/**` 才跑网页端。**判定失败一律按「要跑」处理**
  (fail-closed):宁可多跑一次,也不能让判定器坏了把门禁静默跳过。
  `scope` 自己坏掉也有兜底:`test` 的 `if` 是 `always() && (run==true || scope!=success)`。

设置脚本(幂等,默认 dry-run):

```bash
python scripts/apply_ruleset.py --dry-run
python scripts/apply_ruleset.py --apply
```

> **顺序要求**:先去 paths(随 PR 合并),再 `--apply`。反过来会让所有在飞 PR 卡在 pending。
>
> **合并后的第一个纯文档 PR 是这套机制的验证点**:它的 `backend` / `web` 应该是
> `skipped`(秒级,不装依赖、不起 MySQL),而 PR 仍可合并。如果它被 blocked,
> 说明 skipped 没被 required 接受 —— 立刻
> `python scripts/apply_ruleset.py --remove --apply` 回滚,再改方案
> (退回「job 内 step 级 if」而不是 job 级 skip)。

**默认分支红轨的兜底在 2026-11-16 换了地方**:原先是一个 workflow(`main-health.yml`,每天
09:00 北京时间建/更新一条 issue,全绿自动关),现在并入 §15 的 worker 巡检(第五项 `ci-red`,
随巡检邮件报)。换的理由:issue 是**待办**不是**告警** —— 没人订阅就没人看见,还得人手动关;
而红轨与「worker 还能不能干活」本来就该一起看。判据没变:任何 workflow 的**最新一次 push run**
是红的就报,解析仍由 `scripts/l4_intake.py` 一处负责,与 L4(§14)共用**同一个**函数。
代价是已知偏差:**WSL 关机期间没人报红轨**,开机后第一轮(`OnBootSec`)补报。

## 9. worker 侧硬拦:gh 包装器(gh-guard,2026-11-08 起)

面板的 `blockedCommands` 只按**命令名**拦(`ssh`/`scp`/`rsync`),而 `gh` 在 worker 的 PATH 里 ——
所以「agent 不自合、不发版」原先只是 `AGENTS.md` 的自律。`scripts/gh-guard/gh` 把它变成机械拦截。

| 事 | 命令 |
|---|---|
| 安装(一次性) | `wsl -e bash -c 'bash /path/to/repo/scripts/gh-guard/install.sh'` → 装到 `/usr/local/bin/gh` |
| 自测(不联网) | `wsl -e bash -c 'sh scripts/gh-guard/selftest.sh'` → 13 条,含 5 条拒绝 / 8 条放行 |
| 卸载 | `rm /usr/local/bin/gh`(真 gh 在 `/usr/bin/gh`,不受影响) |
| 被拒记账 | `/tmp/gh-guard.log`(每行 `时间 DENY 动作 :: 完整命令`) |

**拦什么**:`gh pr merge`、`gh release create|edit|delete|upload`、`gh repo delete|edit|archive`、
`gh api` 里改 `refs/heads/master|main` 的写操作、graphql `mergePullRequest`。

**放什么**:`pr create/view/list/checks/diff`、`api` 只读、`auth git-credential`、`release list` 等 ——
拦太宽 worker 就干不了活,然后它会去找绕过的办法。

**为什么 PATH 生效**:`/root/start-superagent.sh` 里 `export PATH="/usr/local/bin:$HOME/.local/bin:$PATH"`,
`/usr/local/bin` 在 `/usr/bin` 之前,所以 worker 与人的 `gh` 都会走 shim。

⚠️ **这不是安全边界**:任何进程都能 `exec /usr/bin/gh`。真正的边界是 §8 的 ruleset(禁直推、必须走 PR)
与「WSL 里没有生产密钥」。shim 的作用是**把误操作变成一条明确的拒绝信息**,而不是拦住有意的绕过。

## 10. 模型兜底(cn → global → global-sg,2026-11-08 起)

**为什么**:DSH 没有模型回退链 —— `@deepseek-ai/dsh-agent-default-model` 与 `@deepseek-ai/dsh-llm-pi-ai`
都只认「一个 provider + 一个模型 id」。cn 线路一挂(`model_unavailable` / `no_healthy_account` / 直接超时),
所有工单会在同一条错误上一起停摆。而 wb-pool 网关下同一份 key 本来就有三条线路。

**做法**:`scripts/superagent-failover/`(源码在仓库,运行副本在 `/usr/local/lib/superagent-failover/`)
是一个只听 `127.0.0.1:8788` 的小代理,挡在 DSH 与网关之间,把请求体里的 `model` 依次换成回退链上的
下一个,直到某次真的成功。除 `model`(与随之变化的 `content-length`)外字节原样转发,不需要密钥 ——
`Authorization` 由 DSH 自己带上。profile 里的 `baseURL` 因此指向它(见 `/root/.dsh/profiles/superagent/cordis.patch.yml`)。

| 事 | 命令 |
|---|---|
| 装 / 升级(幂等) | `wsl -e bash -c 'bash /root/src/chatapp/scripts/superagent-failover/install.sh'` |
| 状态 | `systemctl status superagent-failover --no-pager` |
| 日志 | `journalctl -u superagent-failover -n 50 --no-pager`(`served model=…` 每请求一行,`failover A -> B(code)` 只在切换时) |
| 看了算数的实时状态 | `curl -s http://127.0.0.1:8788/__failover/status`(每条线路的 served/failed/冷却剩余) |
| 自测(不联网) | `cd /root/src/chatapp && node --test scripts/superagent-failover/selftest.mjs`(12 条) |
| 回退到直连 | `systemctl disable --now superagent-failover`,再把 profile 的 `baseURL` 改回 `https://wb.shiliu153.me/v1`,重启 superagent |

**回退链**:`cn:deepseek-v4.1-flash` → `global:deepseek-v4.1-flash` → `global:deepseek-v4.1-flash-sg`。
一条线路失败后进冷却 30s,期间直接跳过;冷却一过下一次请求重新试它 —— **cn 恢复后会自动切回,不用人管**。

**什么时候换、什么时候不换**(判错方向比不换更糟,所以口径写死):

| 触发 | 结果 |
|---|---|
| 网关线路类错误码(`model_unavailable` / `no_healthy_account` 等)、5xx、402、连接失败/等头超时 | 换下一条 |
| SSE 已回 200 但**首帧**就是 `error` 事件(客户端还没收到任何字节) | 换下一条 |
| 400 参数错、401/403 鉴权 | **不换**,原样返回 —— 换了也是同样报错,只会把真 bug 藏进噪声 |
| 请求的模型不在链上(有人把模型换成了别的) | **不换**,原样单发 |
| 流已经开始往客户端写字节之后才失败 | **救不回来**(会串话),交给 DSH 自己的 `llm-retry`;下一次请求会因冷却落在更好的线路上 |

**验收证据(2026-11-08,真网关 + 真 DSH)**:
① `node --test selftest.mjs` 12/12 绿(假上游,覆盖换/不换、SSE 首帧、冷却、恢复);
② `dsh headless --patch <走代理> "用三个字回答"` → 代理日志 `served model=cn:deepseek-v4.1-flash status=200 attempts=1`;
③ 演练:把主线路换成 `cn:no-such-model`,同一条命令仍答出结果,代理日志
`failover cn:no-such-model -> global:deepseek-v4.1-flash(http_503)` → `served model=global:deepseek-v4.1-flash attempts=2`。

**已知偏差 / 排障**:
- **代理是单点**:它挂了 = superagent 的模型调用全挂(表现为 `failover_upstream_unreachable` 或直接 ECONNREFUSED)。
  所以它是自己的 systemd 服务(`Restart=always`),不挂在 DSH 的进程树里;`start-superagent.sh` 在
  `start|restart|status` 时会顺手探一下它,探不到就在 stderr 上喊一声。
- 面板与 session 日志里显示的模型仍是**请求方写的那条**(通常是 cn),不代表实际服务的线路 ——
  真实线路只看代理日志或 `/__failover/status`。
- 代理强制 `accept-encoding: identity`:它要读响应体才能识破「200 其实是错误」,让上游压缩就换掉了这个判断能力。
- 代理**不是**安全边界也不记账:不鉴权、不校验、不做额度控制,额度仍由网关按账号算。

## 11. GitHub 轮询断连重试(2026-11-09 本地补丁)

**症状**:面板 Overview 的 `github` 亮红,`status` 退出码 `2`,报错形如

```
31 consecutive failed polls; last: Error: 28 GitHub reads failed:
github:139: Error: Get "https://api.github.com/repos/shiliu153/chatapp/pulls/139": EOF; …
```

轮询本身没停(游标照旧推进),但**每一轮都至少有一个读失败**,而 `failuresBeforeError=3` 数的是「轮」——
于是三轮之后健康位就一直挂着 error:PR 评论、`@` 派工、CI 变化都读不进来。

**根因(2026-11-09 实测)**:这台机器到 `api.github.com` / `github.com` 的**新建 TLS 连接会被间歇重置**。
不是 token、不是限流、也不是代理没开:

| 探针(各 30 次,同一时段交错跑) | 结果 |
|---|---|
| `curl https://api.github.com/rate_limit` 直连 | ok 21 / fail 9(`SSL_ERROR_SYSCALL`,握手阶段就被断) |
| 同上,走宿主代理 `172.26.240.1:7897` | ok 21 / fail 9 —— **和直连一样差**,代理救不了 |
| `curl https://www.baidu.com/`(对照) | ok 30 / fail 0 |
| `gh-agent api rate_limit` | `remaining` 4400+/5000,**不是限流** |
| DNS / MTU | 稳定单值 `20.205.243.168`;`eth0` MTU 已是 1400 |

`gh` 侧的表现是 `Get "https://…": EOF`(Go 的 `url.Error`):**请求还没拿到任何 HTTP 状态**,连接就没了。
一轮轮询有 60~100 个这样的读,单请求 15~30% 的失败率 ⇒ 整轮必然踩雷。

**修法**:在 `/root/dsh-superagent` 打本地补丁,把「网络层失败」和「GitHub 给了 HTTP 应答」分开:

- `src/infra/commands.ts` 新增 `retried()`:只读的 GitHub 调用失败后最多重试 **3 次**(等 0.4s / 1.2s / 3s,
  可被 abort 打断),即共 4 次尝试。退避跨到秒级,因为重置是**成串**出现的,毫秒级重试会撞进同一串。
- **只重试只读调用**:`api()` / `pages()` 里带 `-X` `--method` `-f` `--field` `-F` `--raw-field` `--input` `--upload-file`
  的一律不重试 —— 重发一条评论会变成两条。
- **只重试传输层错误**(`error.code === undefined` 且消息命中 `EOF` / `connection reset` / `i/o timeout` /
  `TLS handshake timeout` / `proxyconnect` / `no such host` / `GOAWAY` / `stream error` …):
  404 / 410 / 403 / 500 这些 HTTP 应答原样上抛,`failuresBeforeError` 的判定语义不变。

补丁全文(含 2 条新用例):[`scripts/patches/2026-11-09-dsh-superagent-github-poll-retry.patch`](../../scripts/patches/2026-11-09-dsh-superagent-github-poll-retry.patch)。

**应用 / 升级后重打**(`lib/` 才是运行产物,不重建等于没打)。补丁文件住在仓库里,
母体要先 `git -C /root/src/chatapp pull --ff-only` 拿到它;临时也放了一份在 `/root/dsh-superagent/.local-patches/`:

```bash
cd /root/dsh-superagent
git apply --3way /root/src/chatapp/scripts/patches/2026-11-09-dsh-superagent-github-poll-retry.patch
export PATH=/usr/local/bin:$PATH
npx vitest run tests/commands.spec.ts   # 21 passed
npx tsc --noEmit && npx tsdown
bash /root/start-superagent.sh restart
```

**验收(2026-11-09 15:14)**:重启后第一轮(67 个订阅 Thread、100+ 次读)**零失败**跑完,
`status` 给出 `github: ready`、退出码 `0`;此前是 `error` + 连续 32 轮失败。

**已知偏差**:

- 这是**本地补丁**,不是上游改动。`git pull` 升级 dsh-superagent 后要按上面重打;
  打完必须 `npx tsdown` 重建 `lib/`,否则跑的还是旧的。
- 它只让「偶发断连」不再毁掉整轮。**链路整体断掉时仍然会报 error** —— 这是有意的:那时重试也救不回来,该报。
- 同一台机器上 `tests/sources.spec.ts` 里那条 Feishu 用例(「takes in the event lines …」)本来就红,
  **打补丁前后都红**,与本补丁无关,别当回归。

## 12. 出口代理:WSL 内自建 mihomo(2026-11-09 起)

### 12.0 网络模式怎么定:先看直连是否真通(mirrored / NAT 都会变)

> **2026-11-28 改口径**:本节原来写死「前提:WSL 必须是 mirrored」,那条结论**只对 2026-11-13
> 的那套宿主成立**。2026-11-24 宿主换成 Vortex(`com.vortex.helper`,vgate0 Rust Wintun TUN)
> 之后,`mirrored` 反而**全断** —— 判据没变(还是「直连到底通不通」),但答案反了过来。
> 现在这台机器的答案是 **NAT**。

**当前实况(2026-11-28 复测,`%USERPROFILE%\\.wslconfig`)**:`networkingMode=NAT` +
`dnsTunneling=true` + `autoProxy=false`,`wsl --shutdown` 后生效。特征:`ip -4 addr` 的 eth0 是
**NAT 网段**(实测 `172.26.240.64/20`,不是 mirrored 的 `2.0.0.1/24`);WSL 直连
`api.github.com` **5/5 拿到 200,0.33~0.41s**;宿主 Clash 的 `127.0.0.1:7897` 在 WSL 里**不再**
直接可达(要改用宿主网关 IP,当前 `172.26.240.1`)。

**判据(一句话)**:宿主连得通、WSL 连不通 + UDP DNS 正常 = 先量一次**直连**:

```bash
wsl -e bash -lc 'for i in 1 2 3 4 5; do curl -s -o /dev/null -w "%{http_code} %{time_total}\\n" --max-time 10 --noproxy "*" https://api.github.com/rate_limit; done'
```

全 200 → 当前模式可用,**不要为了「按文档」去切 mirrored**;全 `000` / 超时 → 换模式再量一次。
两种模式的症状对照:

| | mirrored(2026-11-13 那套宿主) | NAT(2026-11-24 起,现用) |
|---|---|---|
| 直连 TCP | 被 aTrust 的 WFP 过滤器整体拦掉 | 通(5/5,~0.35s) |
| UDP DNS | 正常(所以「网是好的」的错觉特别强) | 正常 |
| WSL 回环 `127.0.0.1` | 正常(是当时的卖点) | 正常 |
| 宿主 Clash `127.0.0.1:7897` | WSL 里直接可达 | **不可达**,要走宿主网关 IP |
| 换成 Vortex TUN 之后 | **全断**:回环 relay 坏(127.0.0.1 全超时)+ 对外 TCP 全断 | 可用 |
| `autoProxy` 副作用 | 默认**开**,把 Windows 系统代理导进 WSL 每个进程 | 已显式关掉 |

**结论:答案不写在文档里,写在探针里。** Vortex / aTrust 这类 TUN / WFP 一动,答案就可能翻面。
切模式前先备份 `.wslconfig`(本机备份是 `.wslconfig.bak-mirrored`),切完按上表复量。

**要不要切回 mirrored(2026-11-28 评估结论:暂不切)**。回切的前提是**宿主那个拦 WSL TCP 的东西没了**
(Vortex / aTrust 卸载或改了策略,且 mirrored 下直连也是 200)。真回切时这三件事逐条验,任一不过就
回滚到 NAT:

1. WSL 回环能连本地服务 —— mirrored 曾出现 `127.0.0.1` 路由被指到 `loopback0` 导致全部超时,
   修法是 `ip route del 127.0.0.1 via 169.254.x.x dev loopback0 table 127`;
2. WSL 内的 mihomo(`7890`)与 failover(`8788`)都能出网;
3. `bash /root/start-superagent.sh status` 全部 `ready`。

**为什么现在不切**:好处只有一个(宿主 Clash 的 7897 少一跳可达),而 NAT 下这一跳本来就用不上
—— worker 走 WSL 内 mihomo,NAT 还顺带堵掉了 `autoProxy` 那条继承链(§12.6 最后一条)。
换模式是**有风险的净收益为负**的动作,留到宿主 TUN 变化时再评估。

---

**以下是 2026-11-13 那次血案的原始记录**(为什么当时得出 mirrored,留作证据):

**装 Sangfor aTrust 之类会装 WFP 过滤器的企业 VPN 之后,WSL 的直连 TCP 会被整体拦掉**
(2026-11-13 实测:UDP DNS 照常通 —— `dig @223.5.5.5` 有应答、`getent hosts` 也正常 —— 所以
「网是好的」的错觉特别强)。后果不是「慢」,而是**全断**:

| 现象 | 实测 |
|---|---|
| WSL 直连任意公网 443 | `Connection timed out`(api.github.com / github.com / wb.shiliu153.me 全超时) |
| 同一地址从 Windows 宿主 | `Test-NetConnection -Port 443` = **True**,`curl` 正常 |
| mihomo 机场节点 | 全部 `dial … dns resolve failed` / timeout(mihomo 连节点也要直连 TCP) |
| 模型网关 `superagent-failover` | 每次调用 `connect ETIMEDOUT 47.116.114.110:443` |

连带后果最隐蔽:模型调用卡到 header timeout → 派工评论被读到但评估判 `unavailable/timeout`
→ **工单不生成**;跑到一半断流 → assignment 卡在 `running` 几个小时,而所有健康位都是 `ready`。
`scripts/superagent-health`(§15)能事后发现,但根因要在这一层修。

**修法(一次性):**

```ini
# C:\Users\<你>\.wslconfig
[wsl2]
networkingMode=mirrored
dnsTunneling=true
```

然后 `wsl --shutdown`。切完的特征:`ip -4 addr` 里 eth0 变成 `2.0.0.1/24`(mirrored 的合成网段),
宿主的 `127.0.0.1:7897` 在 WSL 里直接可达(不再需要「宿主网关 IP」那一跳)。
实测切换后:WSL 直连 `api.github.com` 200/0.3s、机场节点 9/9 活着(~740ms)、failover 401/0.2s。

> **判据先收敛到一句话**:宿主连得通、WSL 连不通 + UDP 正常 = 先去查 `.wslconfig` 的
> `networkingMode`,别在 mihomo 的规则和节点上耗时间。

> **mirrored 还有第二件事**:`autoProxy` 默认**开**,它把 Windows 的系统代理导进 WSL 派生的
> **每一个进程**(`wsl -e bash -c '…'` 也有,`http://127.0.0.1:7897`)—— Clash 一关就变成
> 死端口,联网命令静默挂住。它与选路无关,但排查时极容易混淆;现象、判据与修法见 §12.6 最后
> 一条与 §15 第六项。

### 12.1 为什么要换掉宿主代理

改造前 worker 的出口是 `WSL → 宿主 NAT → 宿主 Clash(:7897) → 境外`。§11 排查时就已经发现
「走宿主代理和直连一样差」,2026-11-09 用并发探针把这件事量了出来(`scripts/superagent-proxy/probe.sh`):

| 轮次(20 路并发,目标 `api.github.com/rate_limit`) | 直连 | 宿主 Clash :7897 | WSL mihomo :7890 |
|---|---|---|---|
| 1 | 20/20 | 19/20 | 20/20 |
| 2 | 20/20 | **16/20** | 20/20 |
| 3 | 20/20 | **16/20** | 20/20 |

宿主代理在并发下**掉 8%**(55/60),而这正是 worker 一轮轮询的样子(60~100 次读)。掉的那几个
就是 §11 里把健康位打成 `error` 的来源。换掉宿主那一跳之后 60/60 全通。

**为什么不是「干脆不用代理、全直连」**:worker 还要 `npm ci` / `pub get` / 拉 Flutter 依赖,
那些国内不可达。所以代理要留,只是不该留在宿主那一跳上。

**GitHub 那一组域 2026-11-28 起改为走代理**(此前 2026-11-25 起的口径是「走直连」,
理由是直连比机场快一倍:NAT 下直连 20/20、0.39s,经机场 0.85~1.7s 且偶发失败)。
翻转的原因:2026-11-28 实测 WSL 内直连已不通 —— `github.com:443` 连不上,
`git fetch` 报 `Failed to connect to github.com port 443`,129s 超时;同一时刻经 mihomo
一次就过。而「GitHub 优先直连」这条口径的代价是**全押**:worker 的轮询、`gh`、`git fetch`、
release 附件全在那一组域上,直连一断就一起断。现在 GitHub 与其余外网同路:

| 流量 | 走哪条腿 | 在 no_proxy 里 |
|---|---|---|
| 模型网关 `wb.shiliu153.me`(经 8788 兜底代理) | 直连 | ✅ |
| 本地服务 `localhost` / `127.0.0.1` / `::1` / 宿主网关 | 直连 | ✅ |
| **GitHub 各域 + npm / pub / pypi 等其余外网** | mihomo `127.0.0.1:7890`(兜底宿主 Clash) | ❌ |

**回滚点**:某天直连恢复且确实更快时,把那五个域加回 `start-superagent.sh` 的 `no_proxy`
—— 但必须同改 `scripts/superagent_health.py::WORKER_NO_PROXY` 与本节,
否则门禁 `contract-worker-no-proxy-selftest` 会红(它钉「两份相等」**且**「GitHub 域必须不在清单里」,
让翻转永远是一次显式决定)。
口径只有这一份,巡检侧靠 `worker_gh_env()` 与它对齐(§15)。

> **2026-12-09 复测(别把它读成「直连 443 不通」)**:当天经 mihomo 读 GitHub **全 200**
> (3 个 endpoint 各一次,单次 `gh api` **1.7–1.8 s**),「GitHub 走代理」这条口径仍然成立。
> 但「直连不通」**不是常量**:2026-11-28 那天量到的直连是「`api.github.com` 5/5 `200` / 0.33–0.41 s、
> `github.com` 首页 `000`、git 协议端点 `200` / 1.07 s」—— 不通过的只是**首页那条路**与 **git 长连接**
> (所以 §12.9 给仓库挂 `http.proxy`),不是「WSL 到 GitHub 的 443 全不通」。两天的数字都写在
> 各自日期下,别混用;要判断「今天走哪条腿」按 §12.0 的探针现量。

### 12.2 拓扑

```
DSH worker(WSL,继承 /root/start-superagent.sh 导出的环境)
 ├─ 模型流量 → 127.0.0.1:8788(superagent-failover)→ wb.shiliu153.me   ← 在 no_proxy 内,不进机场
 └─ 其余外网(含 GitHub)→ 127.0.0.1:7890(mihomo,systemd)→ 机场节点
                └─ 兜底:172.26.240.1:7897(宿主 Clash)
```

`no_proxy` 里每一项都不能删:`localhost` / `127.0.0.1`(本地服务含 8788)、`wb.shiliu153.me`
(模型网关在国内,送进机场等于绕出国再绕回来)、宿主网关本身。**GitHub 各域不在其中**
(2026-11-28 起),理由见上一小节。

### 12.3 组件与命令

源码在 `scripts/superagent-proxy/`(运行副本在 `/root/.dsh/proxy/`,配置与密钥都在那里,**不在仓库**)。

| 事 | 命令 |
|---|---|
| 安装 / 升级(幂等) | `wsl -e bash -c 'SUB_URL="https://…" bash /root/src/chatapp/scripts/superagent-proxy/install.sh'`(首次要带 `SUB_URL`,之后读 `$DIR/subscription.url`) |
| 三路对比探针 | `bash /root/.dsh/proxy/bin/probe.sh`(默认各 30 次;`--count 20` 快跑;`--allow-fail 1` 放宽到允许 1 次失败) |
| 看当前出口组 | `bash /root/.dsh/proxy/bin/probe.sh --count 1` 末尾那张表(每组 `now` + 最近一次健康检查 `delay`);也可直接查控制器,见 §12.7 |
| 手动刷订阅 | `bash /root/.dsh/proxy/bin/refresh.sh`(`--dry-run` 只报差异;正常跑完会把主组对齐到 `github-fallback`) |
| 状态 / 日志 | `systemctl status superagent-proxy` · `journalctl -u superagent-proxy -n 50 --no-pager` |
| 当前选中节点 | `curl -H "Authorization: Bearer $(cat /root/.dsh/proxy/controller.secret)" http://127.0.0.1:9091/proxies/github` |
| 定时刷新 | `systemctl list-timers superagent-proxy-refresh`(每 6 小时 `:20`,随机延迟 ≤10min) |
| 自测(不联网) | `bash scripts/superagent-proxy/selftest.sh` → 17 条 |
| 切换 worker 出口 | `wsl -e bash -c 'bash /root/src/chatapp/scripts/superagent-start/install.sh'` 然后 `start-superagent.sh restart` |

订阅地址只存在 `/root/.dsh/proxy/subscription.url`(600),**绝不入库**;`config.yaml` 含全部节点凭据,
权限 600,同样不入库。

### 12.4 五个关键设计决策

| 决策 | 为什么 |
|---|---|
| 端口 `7890`(mixed)/ `9091`(controller) | 机场下发的是 `9090`,而 Windows 侧 Clash 客户端的 controller 惯例也占 9090;WSL 的 localhostForwarding 会把 WSL 端口映射到 Windows localhost,两者必然打架。7890 在 Windows 侧是空的(现有客户端用 7897),可以并存 |
| 强制 `allow-lan: false` + `bind-address: 127.0.0.1` | 机场默认 `allow-lan: true` + `bind-address: '*'`,在无人值守的 WSL 里等于给局域网开了一个免认证开放代理。`render-config.py` 在覆写之后再强制写一遍,override 写错也翻不了车 |
| 另建 `github` 测速组 | 机场的「自动选择」测的是 `http://cp.cloudflare.com`,选出的是「连 cloudflare 最快」,不等于「能稳定拉 GitHub」。新组直接拿 `https://api.github.com/rate_limit` 当测速 URL,只收名字含 `IEPL` 的专线节点(≤12 个),并插到「节点选择」首位当默认出口 —— 不动 rules,机场自带的「国际媒体」「电报代理」等分流组照旧 |
| 预下 `geoip.metadb` | 订阅里有 `GEOIP,CN` / `GEOIP,NETFLIX`,mihomo 首次启动要这份数据;而那时代理还没起来,直连 GitHub release 实测 504。`install.sh` 会先试三个源;全失败也**不算致命** —— mihomo 启动时会用自己的 CDN 补上(实测 3s) |
| 刷新用热重载而非重启 | `PUT /configs` 不断已建立的连接;内容没变时连重载都不做。订阅的端口每次都在变(见 12.6),所以实际每轮都会重载一次,影响 <1s |
| **健康检查窗口 60 秒 + 组级 fallback**(2026-11-15) | url-test 组只在**测速那一刻**知道节点死没死,窗口多长故障就能持续多长:300s 的旧值意味着「节点刚测完就挂掉」时最长 5 分钟每条请求都往死节点上撞 —— 2026-11-14 21:28 实测的那个 2 分钟窗(经 7890 连续 4 次 000、同一时刻直连连续 4 次 200、21:29:33 自己恢复)就是它的形状。现在 `github` 组 `interval=60 / timeout=3000ms / max-failed-times=1`,外面再套一层 `github-fallback`(fallback: `github` → 机场全量池 `自动选择`),整池 IEPL 一起抽风时还有路可走 |
| **关掉 `profile.store-selected`**(2026-11-15) | select 组会记住「上次被手动选中的那个」,优先级**高于**配置里的 `proxies[0]`。2026-11-15 实测:`节点选择` 被钉在 `🇸🇬\|新加坡-IEPL 02` 这个**单个节点**上,而精心配的 `github` / `github-fallback` 两个组根本不在出口链路上 —— 健康检查全白做,面板上看还一切正常。现在配置关掉选择记忆,且 `refresh.sh` 每次跑完都会把主组对齐到配置首位成员(幂等) |

### 12.5 为什么这些脚本在仓库里而不是工单里

它们是**流程自身的引导** —— worker 赖以存在的东西(`AGENTS.md` 例外条款),而且涉及 WSL 系统级改动
与订阅密钥,worker 既没该有的权限也不该碰。所以 2026-11-09 这一批是在主会话内联做的,没开工单。

启动脚本此前只存在于 `/root/start-superagent.sh`(无版本控制),换机器/重装就丢 —— 现在源码在
`scripts/superagent-start/`,`install.sh` 会先备份旧的再原子替换,`bash -n` 检查语法。

### 12.6 已知偏差

- **网络模式不是常量,是探针的结果**(2026-11-28 改)。2026-11-13 的结论是「必须 mirrored」
  (aTrust 的 WFP 过滤器拦直连 TCP 而 UDP DNS 照通,表现是「代理端口在听、节点全 timeout、
  模型网关 ETIMEDOUT」);2026-11-24 宿主换成 Vortex TUN 之后**答案翻面**,现用 **NAT**
  (`dnsTunneling=true` + `autoProxy=false`)。判据、对照表与回切条件见 §12.0 ——
  **别再照抄「必须 mirrored」**。NAT 下 `start-superagent.sh` 里「mihomo 不可用就回退宿主
  `${HOSTIP}:7897`」那一跳仍保留(宿主网关是 `172.26.240.1`),但同样别当成主路径依赖。

- **一轮轮询的成本 = 订阅 Thread 数 × 每 Thread 调用数 × 单次 `gh` 延迟 ÷ 并发数**(2026-12-09 改口径)。
  旧版这里写的「重启后首轮要 ~20 分钟」与「稳态是增量轮询」**两句话都已作废**:
  `pollThreads` **每一轮都全量扫订阅 Thread**(issue 读 2 次、PR 读 4 次),不会因为不是首轮就少读 ——
  首轮和后续轮次的成本**相同**;这是本节最容易误判的一点。2026-11-14 记的「一轮 15~25 分钟」是
  当时(116 个 thread、每次 `gh api` 约 10 s)的数字,同样只作历史证据。

  **实测(2026-12-09,WSL,代理 `127.0.0.1:7890`)**:

  | 项 | 数值 |
  |---|---|
  | 订阅 Thread 数(`orchestrator.sqlite` 的 `thread` 表) | **317** |
  | 单次 `gh api` 经代理(3 个不同 endpoint 各测一次) | **1.7–1.8 s** |
  | 每个 Thread 的调用数 | issue **2** 次(`issues/<n>` + `comments`)/ PR **4** 次(`pull` + 3 类评论) |
  | 串行一轮(改前) | 317 × ~2.3 次 × 1.75 s ≈ **21 分钟起**;叠加代理抖动与重试就是旧文档里记的 **40+ 分钟** |
  | 并发 6 一轮(改后) | `github` 健康位相邻两次 `ready` 的时间戳间隔 **3:07 → 3:23**(含 60 s 轮询间隔)⇒ 一轮约 **2 分钟** |

  改的是 worker 自己的代码(`/root/dsh-superagent` 提交 `c0225c4`,**不在本仓库**):
  ① `src/sources/poll.ts::pollThreads` 从逐个 `await` 改成每批 `THREAD_CONCURRENCY = 6` 并发
  (`Promise.all`,`stopped()` 每批检查一次;单个 Thread 的失败仍记在它自己的 `pollError` 上);
  ② `src/infra/commands.ts` 的 `gh` 读调用对瞬时网络错误(`unexpected EOF` / `connection reset` /
  `TLS handshake timeout` 等)按 400 / 1200 / 3000 ms 退避重试,写调用(带 `-X` / `-f` / `--input`)
  **不重试**(重发一条评论会变成两条)。单次调用本来就有 **90 s 超时**(`TIMEOUT_MS`),所以
  「永久卡死」的准确说法是**「一轮可能长达几十分钟、期间看起来像断流」**。

  **判据:`github` 长时间 `starting` 是否正常 —— 先算账,再怀疑网络**(2026-12-09 起):

  1. **数订阅 Thread**:`python3 -c "import sqlite3;print(sqlite3.connect('file:/root/.dsh/state/superagent/orchestrator.sqlite?mode=ro',uri=True).execute('select count(*) from thread').fetchone()[0])"`
     —— 这个数 × 每 Thread 调用数 × 单次延迟 ÷ 6 ≈ 一轮的量级(317 个 Thread 就是约 2 分钟)。
  2. **量单次延迟**:`gh-agent api rate_limit` 经代理正常应当是 **1.7–1.8 s**。单次秒级 ⇒ 链路正常,
     `starting` 只是**本轮还没跑完**(`ctx.report("github", …)` 只在一轮跑完时才写健康位,见 §15.1);
     单次就 10 s+ 或大量 `000` ⇒ 出网真有问题,按 §12.7 / §12.9 分诊。
  3. **对照实验**:同一时刻 `curl -s -o /dev/null -w "%{http_code} %{time_total}\n" -x http://127.0.0.1:7890 https://api.github.com/rate_limit`
     返回 **200** 且 1~2 s,说明 GitHub 那条腿是好的 —— **健康位 `starting` 不等于「读不到」**。
  4. **只有两种情况算异常**:一轮耗时远超第 1 步算出来的量级;或 `github` 已经 `ready` 过、又掉回
     `starting` 且迟迟不回来。**重启后不要以为「派单丢了」**:`work/` 空 + `github: starting` 时先等
     (现在是分钟级,不是二十分钟),别按 §4.1 去补发评论(会多开 worktree);判断丢单仍**只看
     §4.1 的三张表,不看时间**。

- **节点级瞬时失效是本机常态**(2026-11-15 复盘)。机场是共享出口,单节点会在几十秒尺度上
  抽风,而命中它的请求一律 `000`(连接建立后上游无响应),mihomo 的 journal 里**只留一行
  `match … using 节点选择[…]`,没有任何错误行** —— 所以「当时是不是节点坏了」在日志里查不出来。
  现在靠三件事兜住:① 健康窗口 60s(见 §12.4);② `probe.sh` 默认**零容忍**并打印出口组的
  `now` 与最近 `delay`;③ `scripts/superagent-health` 每 15 分钟验一次出网(§15)。

- **`probe.sh` 的「成功」口径是 HTTP 2xx,不是 curl 退出码**(2026-11-15 起)。旧判据把
  「通是通了、但返回 403」算成成功(机场错误页、GitHub 的 403 都长这样),于是探针会给出
  「20/20,可以用」的虚假安全感。同时旧判据允许「偶发 000」混过去 —— 而 worker 一轮要读
  60~100 次 GitHub,几个百分点的失败率就足够让整轮踩雷。现在默认 `--allow-fail 0`,
  要放宽必须显式写出来(排障时才这么做)。
- **机场端口是端口池随机分配**:每次拉订阅返回的端口都不一样(实测两次差 27 个节点),
  多端口并存、旧端口短期内仍可用。所以刷新定在每 6 小时:万一某天旧端口被回收,
  最长 6 小时能自愈。`refresh.sh` 的差异报告会把「端口/地址变化」单独归一类,不混进节点增减。
- **代理是单点**:mihomo 挂了 → worker 外网全断。缓解:`Restart=always` + `StartLimitBurst=5`
  (配置坏了会停下来而不是刷爆 journal)+ `start-superagent.sh` 判 mihomo 不可用(端口没在听,
  或**端口在听但出网不通**)时自动回退宿主 7897,
  两条都不通时**大声警告但仍启动**(不因为网络暂时不通就把整个 superagent 拦下)。
- **选路判据 = 端口活「且」出网真通**(2026-11-13 起)。此前只看「端口在听」,
  理由是宿主那条路有 ~8% 抖动,怕探针把 worker 切到更差的一条;但 2026-11-13 的事故证明这个
  盲区代价更大:**7890 在听、出网 0%** → 永不回退 → worker 全断而所有健康位都是 ready。
  现在补一次真实探测(`EGRESS_PROBE_URL`,默认 `https://api.github.com/rate_limit`,非 2xx 算不通),
  且**连续失败 `EGRESS_FAIL_THRESHOLD`(默认 3)次才切**,单次抖动不会切路。
  探测可关(`EGRESS_PROBE=off`)、可替换(`EGRESS_PROBE_CMD`,拿到代理 URL 作 `$1`),
  离线自测见 `scripts/test_start_superagent.sh`(由 `superagent-proxy/selftest.sh` 带进 contract 轨)。
  兜底那一跳仍只看端口 —— 它已经是最差的一条路,再否掉就没有路可走了。
- **出网失败在 stderr 上一定有一行**:选路每条分支都打 `[select] …`,出网不通时是
  `[select] egress-bad → fallback host` / `[select] egress-bad → no fallback`,
  排障时直接 `bash /root/start-superagent.sh status 2>&1 | grep '\[select\]'`。
- `start-superagent.sh` 的探测给启动加的时间:一切正常约 1~3s;mihomo 端口在听但出网不通时
  最坏约 `EGRESS_FAIL_THRESHOLD × (EGRESS_PROBE_TIMEOUT + EGRESS_PROBE_BACKOFF)` ≈ 18s
  (3 × (5s + 1s)),这是「真的断了要先确认三次」的代价。`status` 也会探一次,输出里会多两行
  stderr(`出口代理:…` / `出网探针:…`),不影响 JSON 与退出码。
- **WSL 会把 Windows 的系统代理导进每一个进程**(2026-11-17 实测)。mirrored 模式下
  `autoProxy` 默认开,`wsl -e bash -c 'echo $https_proxy'` 就有值(`http://127.0.0.1:7897`,
  即宿主 Clash),**登录 shell 与非登录 shell 都一样** —— 旧文档里「`wsl -e bash -c` 起的非登录
  shell 不带 `https_proxy`」是 NAT 时代的观察,**已作废**(`scripts/superagent-prune.sh` 头注释
  同批改过)。它是**潜伏**故障:Clash 开着时一切正常,Clash 一关,所有没显式 export 代理的
  `wsl -e bash -c '…'` 联网命令就静默挂住 —— git 自己不设代理超时,实测白卡约 130s 再抛 fatal。
  根治在 **Windows 侧**:`%USERPROFILE%\.wslconfig` 的 `[wsl2]` 段加 `autoProxy=false`,再
  `wsl --shutdown`;worker 自身不受影响(`start-superagent.sh` 无条件把四个变量覆盖成自己的出口)。
  可见性由巡检第六项负责(§15):继承值指向死端口 = 红,活着 = 绿但文案写明潜伏态。
- **本机已落地(2026-11-21)**:宿主的 `%USERPROFILE%\.wslconfig` 的 `[wsl2]` 段已加
  `autoProxy=false`(`networkingMode=mirrored` / `dnsTunneling=true` 原样保留),`wsl --shutdown`
  后实测:重启前 `echo $https_proxy` = `http://127.0.0.1:7897`,重启后为空;`git ls-remote --heads
  origin main` 不显式带代理即可成功;巡检第六项文案为「未继承 http(s)_proxy」。**换机器 / 重装 WSL
  要重做这一步** —— 它落在宿主配置里,不在仓库里,新环境默认仍是开着的。

### 12.7 排障

| 现象 | 先看 |
|---|---|
| `start-superagent.sh` 报「没有任何代理在听」 | `systemctl status superagent-proxy`;没装就按 12.3 装 |
| 冒烟失败但服务 active | 刚启动要 3s 加载 867 条规则;`install.sh` 已改成轮询等端口,还失败就 `journalctl` |
| `probe.sh` 判 mihomo 比直连差 | 换线路:`/root/.dsh/proxy/bin/override.yaml` 的 `include_pattern`(默认只收 IEPL);改完跑 `refresh.sh` |
| 某天突然全部超时 | 端口可能被回收:先 `refresh.sh`,再看 `journalctl` |
| 想确认到底走没走代理 | `curl -x http://127.0.0.1:7890 https://api.ipify.org` 看出口 IP |
| **想知道「现在走哪个节点、健康检查挂没挂」** | `bash /root/.dsh/proxy/bin/probe.sh --count 1` 末尾那张表(三组各一行);或直接查控制器:`curl -s -H "Authorization: Bearer $(cat /root/.dsh/proxy/controller.secret)" http://127.0.0.1:9091/proxies/github`(`now` = 选中的节点,`history[-1].delay` = 最近一次测速毫秒数)。若 `节点选择.now` 是**具体节点名**而不是 `github-fallback`,说明选择记忆被打开了或被手动钉过:跑一次 `refresh.sh` 对齐 |
| 出网时好时坏(间歇 `000` / `http=403`) | ① 先看上面那条的出口组表,某节点 `delay` 特别大就当它坏了;② `probe.sh --count 30` 看失败率(默认零容忍,有失败即不健康);③ 换一批线路:调 `override.yaml` 的 `include_pattern` 再 `refresh.sh`;④ 根路径 `https://api.github.com/` 经机场出口**恒 403**(#303),别拿它当探针目标 —— 三处探测(`start-superagent.sh`、`ensure-running.ps1`、`superagent_health.py`)都用 `/rate_limit` |
| 启动/`status` 输出里有 `[select] egress-bad` | 7890 在听但经它出网不通(2026-11-13 的形态):看 `journalctl -u superagent-proxy -n 50 --no-pager`;若宿主也连不通,WSL 的 `networkingMode` 是不是不是 mirrored(§12.0) |

### 12.8 回退

```bash
systemctl disable --now superagent-proxy superagent-proxy-refresh.timer
```

`start-superagent.sh` 判 mihomo 不可用(端口没在听,或端口在听但出网不通)会自动回退宿主 7897,等于回到改造前,**不用改脚本、不用重启**。
要连启动脚本一起回退:`ls -1 /root/start-superagent.sh.bak-*` 找最近那份 `cp -a` 回去。

### 12.9 WSL 里 `git fetch` 到 GitHub 站不住(2026-11-24 起有处置;2026-11-28 复现并锁定处置)

**现象**:superagent 的 ticket prepare(内部就是一次 `git fetch`)失败,错误文案**不止一种**:

```
fatal: unable to access 'https://github.com/shiliu153/chatapp.git/': Failure when receiving data from the peer
error: RPC failed; curl 56 GnuTLS recv error (-110): The TLS connection was non-properly terminated.
fatal: unable to access '…': Empty reply from server
fatal: unable to access '…': Failed to connect to github.com port 443 after 124855 ms: Couldn't connect to server
fatal: expected flush after ref listing
```

历史上四次(#332 / #396 / #474,以及 2026-11-24 的 ticket prepare 连挂两次)。**同一个仓库、同一时刻**,
Windows 宿主上的 `git fetch` 正常,`gh api` 也正常 —— 所以不是凭据、不是仓库、也不是「网全断」。

#### 先分诊,别一头扎进 TLS

2026-11-28 实测到**两种完全不同的**原因都会走到上面这些文案,处置相反,所以先跑这三条:

```bash
# ① 直连到底通不通(用 --noproxy "*" 强制不走代理;2026-11-28 起 GitHub 已改走代理,
#    所以「能走代理」已经不够,这一条量的是「直连这条路本身还通不通」= 回滚可行性)
curl -s -o /dev/null -w "%{http_code} %{time_total}\n" --max-time 10 --noproxy "*" https://api.github.com/rate_limit
# ② 代理那条腿活不活
curl -s -o /dev/null -w "%{http_code} %{time_total}\n" --max-time 10 -x http://127.0.0.1:7890 https://api.github.com/rate_limit
# ③ git 协议端点本身通不通(比首页更能代表 git)
curl -s -o /dev/null -w "%{http_code} %{time_total}\n" --max-time 20 --noproxy "*" "https://github.com/shiliu153/chatapp.git/info/refs?service=git-upload-pack"
```

| 结果 | 结论 | 处置 |
|---|---|---|
| ② 是 `000` | **机场节点死了**(典型是端口池轮换),不是 TLS | 跑 `bash scripts/superagent-proxy/refresh.sh`,再跑一遍 ② 直到 200 |
| ①③ 都 200,只有 `git` 挂 | 直连那条腿对 **git 的长连接**不可靠 | 给仓库挂上代理(下面那条),别再去调 `http.*` 参数 |
| ① 也挂 + 文案是 `GnuTLS` / `peer` | 才是经典 TLS 截断 | 见「已做的处置」,并按顺序加备选 |

#### 已做的处置(P1,2026-11-24)

写进 WSL 的 `~/.gitconfig`:

```bash
git config --global http.version HTTP/1.1       # 躲开 HTTP/2 多路复用在劣质链路上的 reset
git config --global http.postBuffer 524288000   # 500MB;小 buffer 在大 pack 上会触发分块失败
git config --global http.lowSpeedLimit 200      # 低于 200B/s
git config --global http.lowSpeedTime 60        # 持续 60s 才判失败(默认太急)
```

> **`lowSpeedLimit` 从 1000 调到 200 是 2026-11-28 的实测修正**:1000 会在「慢但仍在传」时直接判死。
> 当天同一分钟内对同一仓库连试:
>
> ```bash
> git -C /root/src/chatapp fetch --dry-run                        # fatal: Operation too slow. Less than 1000 bytes/sec …
> git -C /root/src/chatapp -c http.lowSpeedLimit=200 fetch --dry-run   # 一次通过
> ```
>
> 放宽不等于关掉(0 才是关):200B/s 仍能在真卡住时于 60 秒内报出来。

**这四条不是解药**。2026-11-28 它们全都在,`git fetch` 仍然连挂三次(`expected flush after ref listing` /
`Empty reply from server` / `Couldn't connect … after 124855 ms`),`git ls-remote origin HEAD` 挂满 60s
超时。同一时刻:直连 `api.github.com` 5/5 `200`、`~0.35s`;`github.com:443` TCP 通;
**直连 git 协议端点 `200 / 1.07s`**;直连 `https://github.com/` 首页 **`000`**;经 mihomo 端点 `200 / 1.00s`。

#### 真正生效的那一刀(P2,2026-11-28 起)

```bash
git -C /root/src/chatapp config http.proxy http://127.0.0.1:7890
```

加上之后 `git ls-remote` 与 `git fetch` **立刻恢复**(实测 `e34e04c…` 一次拿到)。为什么是**仓库级**而不是全局:
全局会把 `npm` / `pub` / 镜像站的 git 流量也送进机场,而那些本来直连更快;而仓库级对
`git worktree add` 出来的每个 worker worktree 同样生效(worktree 共用主仓的 `.git/config`)。

> **但 P2 有一个坑:`no_proxy` 会把它顶掉。** libcurl 先看 `no_proxy`,命中就**绕过**显式配置的
> `http.proxy` —— 而 2026-11-28 之前的 worker `no_proxy` 里正含着 `github.com`。
> **(2026-11-28 口径翻转后这个坑不再触发**:GitHub 各域已从 `no_proxy` 摘掉,仓库级
> `http.proxy` 现在真的生效;下面这段留作历史证据,以及「为什么口径必须收敛到一份」的教训。)2026-11-28 worker 侧的一次
> `git push` 就是这么挂的:仓库级 `http.proxy` 设着,但请求被 `no_proxy` 顶回直连,而那一刻直连的
> `github.com:443`(含 `info/refs` 端点)是死路(`curl` 两种走法都 `000/20s`,而 `api.github.com`
> 两种走法都 `200`)。处置两步:① `bash scripts/superagent-proxy/refresh.sh`(节点端口池轮换,
> 27 个节点变了)让代理侧 `info/refs` 回到 `200/0.7s`;② `env -u no_proxy -u NO_PROXY git -c
> http.proxy=http://127.0.0.1:7890 push`,一次成功。
>
> 所以验 P2 是否真生效,不能只看 `git config --get http.proxy` 有值,要看**这一条过不过**:
>
> ```bash
> git -C /root/src/chatapp -c http.proxy=http://127.0.0.1:7890 ls-remote origin HEAD >/dev/null && echo P2-OK
> ```
>
> 不过就先跑 `refresh.sh` 再试;仍不过就临时 `env -u no_proxy` 跑那一次(别把 `no_proxy` 永久删掉
> —— 它守着「GitHub 走直连」这条主路径,见 §12.1 与门禁 `contract-worker-no-proxy-selftest`)。
>
> 这条同时解释了 2026-11-24 那次「配完就再没复现」的错觉:那几天机场线路恰好稳。
> **判断标准只有一个:能不能连续 3 次 `git -C /root/src/chatapp fetch --dry-run` 全过。**

#### 若再复现,按顺序加

1. 先确认 ② 不是 `000`(机场死了先 `refresh.sh`,与 git 无关);
2. 上面那条 P2 是否还在(`git -C /root/src/chatapp config --get http.proxy`);
3. `git config --global http.sslVerify true` 显式写死(排除残余的 false);
4. **加重试**:这是最稳的一刀,但 2026-11-28 查清了它**不在 superagent 的可配置面里** ——
   `settings-version:*` 里的 `prepare` 现在是**空串**(默认不走自定义命令),也就是说那次 `git fetch`
   发生在 **DSH worker 内置的工作区准备**里。要加就得改 DSH 运行时本身,成本高于「仓库级
   `http.proxy`」那一刀,所以**暂不做**,先靠上面 P2 兜着。若哪天连 P2 也压不住,更便宜的绕法是
   在 `start-superagent.sh` 里 worker 起来前**先跑一次 `git fetch`**(把 refs 拉新),失败才退出。

## 13. 派单前守门:WSL 没起来先拉起(2026-11-09 起)

### 13.1 为什么要有这一步

派工单 = 在 issue 里评论 `@shiliu655`。**评论是发到 GitHub 上的,不需要 WSL 在跑;
但读评论的 superagent 跑在 WSL 里。** 于是 WSL 没起来时会出现最坏的组合:

- issue 里评论正常发出去,看起来一切正常;
- 没人读它,`work/` 一直空;
- `status` 也查不了(它本身就在 WSL 里);
- 等 WSL 起来后,那条评论还可能因为「早于上一轮通知游标」被 `fresh()` 过滤掉(§4.1),
  **永久丢失且没有任何错误日志**。

所以规矩是:**派单前先确认这一环**,一条命令:

```powershell
pwsh -File scripts\superagent-start\ensure-running.ps1
# 退出码 0 = 可以派单;1 = 别派
```

**用 `pwsh`(PowerShell 7)**,与上面的调用一致。该脚本正文含中文,历史教训是:2026-11-11 时
它还是 **UTF-8 无 BOM**,Windows PowerShell 5.1 按 ANSI 解码 → 整片 `ParserError`(同文件
`pwsh -File` 正常,退出 0)。2026-12-09 起文件已存成 **UTF-8 with BOM**(#678),5.1 不会再
解析失败;BOM 由门禁 `scripts/check_ps1_encoding.py`(`contract` 轨)钉住 —— 用别的编辑器
「另存为 UTF-8」时别把它弄丢(丢了门禁就红)。

它做三件事:探测 WSL(短超时)→ 冷状态就显式拉起 → 调 WSL 里的
`/root/ensure-superagent.sh`(没跑就 `start`,并等到能接单),最后报告出口代理 /
模型兜底 / docker 是否就绪(缺了只警告不拦)。

**出网探测用 `/rate_limit`,不是根路径**(2026-11-15 修正)。旧版探的是
`https://api.github.com/`,而机场出口 IP 对该路径**恒 403**(#303 记录过,当时只修了
`start-superagent.sh`),于是守门脚本每次都判「不能派单」—— 一个自身错误的闸门把派单
彻底堵死,而 worker 其实完全正常。现在三处探测(`start-superagent.sh` 的
`EGRESS_PROBE_URL`、本脚本、`scripts/superagent_health.py` 的 `EGRESS_URL`)**同一个口径**:
`https://api.github.com/rate_limit` + 2xx 才算通。改任何一处之前先看 §12.7 最后一行。

WSL 侧也可以直接跑:`bash /root/ensure-superagent.sh`。

### 13.2 冷启动实测(2026-11-09,`wsl --shutdown` 后)

| 阶段 | 耗时 | 说明 |
|---|---|---|
| WSL 起来 | ~10s | `wsl -e /bin/true` 返回 |
| systemd 就绪 | 秒级 | `systemctl is-system-running` = running |
| mihomo / failover | 秒级 | 两个都是 `enabled`,`Restart=always` 自己回来 |
| DSH 初始化 | ~10s | 到 `/orchestrator/api/state` 可用 |
| **总计到「可以派单」** | **19.6s** | 含清 stale 锁 |

### 13.3 两个只在冷启动才出现的坑

**坑 1:`Lock file is already being held` —— 必须清 stale 锁。**

`wsl --shutdown` 是 SIGKILL,DSH 来不及释放 `proper-lockfile` 的锁
(`src/app/runtime.ts` 锁的是**整个 state 目录**,锁目录是 `/root/.dsh/state/superagent.lock`)。
WSL 再起来时新实例看到锁目录还在就报:

```
dsh-superagent (dsh-superagent): Error: Lock file is already being held
dsh-superagent-github (dsh-superagent/github-watch): pending (waiting for service: orchestrator)
```

现象是**最容易被误判的那种**:`wsl` 能进、mihomo 正常、DSH 进程也在,
但 `status` 一直返回 `1`、`health` 是 `null`、管理 API 一直 404。
`start` 重跑不管用(锁还在),看起来像「superagent 坏了」。

`ensure-superagent.sh` 的处理:**只有在「没有任何 dsh 进程」且「锁目录存在」时才删锁** ——
有进程却抢不到锁说明是真并发,清了会打架。这个判据是安全的:锁的持有者如果活着,
`pgrep -f 'node /usr/local/bin/dsh'` 一定看得到。

**坑 2:容器 `restart=no`,不会自己回来 —— 但它已不再是必需项。**

`chatapp-ci-mysql` / `chatapp-ci-redis` 的 restart 策略是 `no`(实测 2026-11-09),
WSL 一重启就全部 `Exited (255)`。**2026-11-15 起这不再影响派单**:每个工单目录按路径派生
自己那套依赖栈,`verify.sh backend` 自起自拆(见
[dev-commands.md](../standards/dev-commands.md)「并发跑后端验证」)。母体这套只剩
「可选缓存:起了能省一次 `docker up`」的价值,守门脚本对它只报 info
(`docker:母体依赖栈未起(可选缓存…)`),**不再报 warn** —— 此前那句「worker 的验证环境没起」
会把「一切正常」读成「环境坏了」。要手动补缓存(可选):

```bash
cd <任一检出目录> && bash scripts/verify.sh deps   # 只起依赖;要拆掉用 bash scripts/stacks/deps.sh down
```

(其余 `dev374-*` / `im-lead` / `chatapp-iso-*` / `imserver-*` 属于别的活儿,不在此列。)

### 13.4 「能接单」的判据为什么不等 `github: ready`

`github` 的轮询要读完**订阅 Thread 全量**(每轮都全量,不是只有首轮,见 §12.6):按 2026-12-09 的实测口径
是 **317 个 Thread / 并发 6 / 一轮约 2 分钟**(旧口径「首轮约 20 分钟」已作废)。
守门脚本仍然不等 `ready`:等它没有意义(冷启动干等一整轮),而且 `github: starting` **本身就代表
「已在轮询、游标会推进」**,用一个还没跑完的健康位当闸门只是把等待前移。

所以判据是:**`status` 退出码 0**,或 **`health` 里除 `github` 外全部 `ready` 且 `github` 为 `starting`**。
后者意味着 orchestrator 已在轮询,现在派单不会被漏掉(游标会推进),只是按 §4.1 核回执时
`thread` / `ticket` 三张表可能要等首轮结束。脚本会把这件事在 stderr 上说明。

### 13.5 排障

| 现象 | 处理 |
|---|---|
| `[gate] WSL 未运行`,然后拉不起来 | 手动 `wsl -d Ubuntu-24.04 -e /bin/true` 看报什么;必要时 `wsl --update` |
| 脚本报「等了 150s 仍不能接单」 | `bash /root/start-superagent.sh status`;`journalctl -u superagent-proxy`;面板 Overview |
| 反复出现 `Lock file is already being held` | 确认 `pgrep -f 'node /usr/local/bin/dsh'` 为空后 `rm -rf /root/.dsh/state/superagent.lock`,再 start |
| 守门通过但派单后 `work/` 一直空 | 那是 §4.1 的丢单问题(游标前移 ≠ 入队),按那里的「3 分钟仍为空再补发」处理 |

## 14. L4 需求自动入队:怎么开、怎么停、怎么回退、误开单怎么撤(2026-11-13 起)

> 设计见 [自动化阶梯 spec](../superpowers/specs/2026-11-08-superagent-automation-ladder-design.md) §6。
> 一句话:**把「人写 issue」换成确定性判定** —— 但只开「口径天然机器可判」的单,而且**派单仍是人**。

**它是整条阶梯里唯一会替人决定「做什么」的一级**,所以读这一节时记住三条边界:
① 只开机器判据成立的单(判不出来就不开);② 正文不含任何需求设想;③ 自动开单**不会**自动派工。

| 事 | 命令 / 位置 |
|---|---|
| **开关(唯一总闸)** | `gh variable set L4_INTAKE --body on\|off --repo shiliu153/chatapp` —— **默认 `off`**,首次启用要人显式打开 |
| 判定器(可离线单跑) | `python scripts/l4_intake.py plan --runs runs.json --alerts alerts.json --existing issues.json --root .` |
| 手动跑一轮(只看不做) | `gh workflow run l4-intake.yml -f dry_run=true --repo shiliu153/chatapp` |
| 手动跑一轮(真的落单) | `gh workflow run l4-intake.yml -f dry_run=false --repo shiliu153/chatapp` |
| 看日报 | Actions → `L4 需求自动入队` → 每次运行的 **Summary**(判了哪些信号 / 开了谁 / 跳过谁 / 哪项判不出来) |
| 看这一轮凭什么开单 | 同一次运行的 artifact **`l4-plan`**(事实快照 + 计划 JSON,留 14 天) |
| 看自动开的单 | `gh issue list --label l4-auto --repo shiliu153/chatapp`(正文第一行是指纹) |
| 改每日上限 / 严重度阈值 | `gh variable set L4_MAX_PER_DAY --body 5` · `gh variable set L4_MIN_SEVERITY --body high` |
| 跑的时间 | `.github/workflows/l4-intake.yml` 的 `cron`(默认 09:20 北京,排在默认分支健康之后) |

### 14.1 它到底判什么(三条,封闭枚举)

| 信号 | 开单条件 | 明确不开单 |
|---|---|---|
| `ci-red` | 默认分支上某条 workflow 的**最新一次 push run** 是红的,且该栈在 `scripts/verify.sh` 里有子命令(`Backend (Django)` / `Web (Vue)` / `imserver` / `App (Flutter)`) | `跨栈契约`(横跨四栈 + 多为升版本号,属人)、`App UI` / `Web E2E`(worker 无法自证)、三条流程轨自身 |
| `dep-advisory` | `npm audit`（读 `web/package-lock.json`）命中且 severity ≥ `high` 且**有修复版本**且**锁文件里实际装的版本仍落在受影响区间内** | 低/中危、无修复版本、**pip / docker / actions 生态**(没有等价的本地扫描器,见 §14.4)、已经修好的 |
| `mech-docs-links` | `docs/` 里有相对链接指向不存在的路径 | 版本号/生成物不一致 —— 已被默认分支 push 轨覆盖,由 `ci-red` 负责 |

三条都过了还有第四道:一天最多 **5 张**(`L4_MAX_PER_DAY`)。

### 14.2 怎么停 / 怎么回退

| 想要 | 命令 | 结果 |
|---|---|---|
| **回退到「人写 issue」** | `gh variable set L4_INTAKE --body off --repo shiliu153/chatapp` | 下一轮直接退出 0:不开单、不评论、不重开。**已开的单原样留着**(它们是事实,不是脏数据) |
| 今天一张都不许新建 | `gh variable set L4_MAX_PER_DAY --body 0` | 去重类动作(评论 / 重开)仍发生,不增加待办条目 |
| 连判定都不想让它跑 | 把 `.github/workflows/l4-intake.yml` 的 `schedule` 注释掉(走 PR) | 只能手动 `workflow_dispatch` |
| 判定器坏了(整轮 run 红) | 按 `::error::` 提示修 `scripts/l4_intake.py`;它的自测在 `contract` 轨 | 修好前**不会开任何单**(fail-closed),run 会一直红 |

> 为什么不是 `eval.mode=observe`:那是 worker 的 **LLM proactive** 设置,打开 `active` 等于让模型
> 自己决定开什么单 —— 恰好是 L4 唯一要防的事。L4 的总闸是仓库 variable `L4_INTAKE`,
> 与 L2 的 `AUTOMERGE` 同构。详见 spec §6.2。

### 14.3 误开单怎么撤

1. 先看它凭什么开的:artifact `l4-plan` 里的 `decisions[].reason` + issue 正文的「事实」表。
2. 关掉它(别删 —— 指纹要留着,否则同一失败下次会新开一条):
   ```bash
   gh issue close <n> --reason not_planned \
     --comment "L4 误开单:<原因>;机制已收紧(#<PR>)" --repo shiliu153/chatapp
   ```
3. 收紧判据(改哪个文件见 spec §6.7 的表),PR 里同时补一条自测用例 —— **先红再修**。
4. 如果误开的是「同一件事开了多张」,说明指纹口径坏了(混进了时间/SHA):按 spec §6.4 改指纹,
   并注意**改口径后旧单的指纹会对不上**,那些旧单要人手关。

### 14.4 已知偏差

- **依赖侧只覆盖 npm(web 栈)。** 事实源是 `npm audit --json` —— 同一套公告库、直接读
  `web/package-lock.json`、任何 token 都能跑。**pip / docker / github-actions 明确留给人**:
  私有仓库上 `GITHUB_TOKEN` 读 `/repos/{o}/{r}/dependabot/alerts` 返回
  **403 `Resource not accessible by integration`**(2026-11-12 首轮真跑实测,`security-events: read`
  授到也一样),而这三类没有等价的本地扫描器。**假覆盖比不覆盖更糟** —— 宁可让人知道
  「这一段没人看着」,也不要让人以为有人看着。恢复条件:接口对 `GITHUB_TOKEN` 可用,
  或引入 `pip-audit` 之类的本地扫描。
- **`npm audit` 失败时整轮会红。** 这不是 bug 而是 fail-closed:读不到就无法判断有没有漏洞,
  静默当成「没有」会变成假绿。`npm audit` 的原始报错会进 `::warning::` 那行与 `.l4/npm-audit.err`
  (artifact 里)。注意:**有漏洞时 `npm audit` 的退出码本来就是非 0**,不算失败 ——
  判定只看产出是不是合法 JSON。
- **日报里的「扫描面」那一行不要忽略。** 它写的是「扫了多少」:`workflow N 条(红 M)` /
  `公告 N 条` / `docs/ 下 N 个 .md(断链 N 处)`. 判定器「没命中」与判定器「根本没扫到」
  在结论行里长得一样(都是「没有命中任何白名单信号」),区别只在这一行。
  2026-11-12 首轮真跑就出过这个歧义,所以它现在是必看的。
- **`ci-red` 只认「最新一次 push run」。** 一条 workflow 红了、随后又被人手动重跑成绿,就不算红
  —— 与 §15 第五项同一个函数(`scripts/l4_intake.py::red_runs`),不各写一份判据。
- **自动单不会自己进队列。** 正文里刻意不含任何 `@`,派工仍要人在评论里做(§4.1)。
- **首次启用是人的动作。** `L4_INTAKE` 默认 `off`:机制上线不等于开始开单,开不开由人决定。

## 15. worker 健康巡检(superagent-health,2026-11-13 起;第四项 / 第五项 2026-11-16 补;第六项 2026-11-17 补;第七项 2026-12-07 补)

**它补的是「绿着但不动」这一类故障** —— 面板每个健康位都 `ready`、其实早就不干活。三次实测:

| 故障 | 表现 | 面板/文档 |
|---|---|---|
| mihomo 解析不到机场节点域名 | 106 个节点全 timeout、出网 0%,worker 的 git 与轮询全断 | 7890 端口在听 ⇒ §12.6 的选路不回退宿主,`status` 全绿 |
| 模型流 `stream idle timeout` | assignment 卡在 `running` **6 小时**,worktree 0 提交 | `errors: {}`,没有任何一层会报错 |
| 通知轮询停摆(2026-11-16 一天两次) | `github-cursor:*` 停在几小时前,派工评论没人读,`thread` / `ticket` 全空 | `status` 全绿、出网正常、限流没打满,`errors: {}` |

它由 **systemd timer 每 15 分钟**跑一轮(开机 3 分钟后先补一轮),**不依赖任何交互式会话**:
这台机器会关机,关机期间没有 worker 也就没有可巡检的对象,恢复开机后第一轮立刻告诉你
「现在能不能干活」。

查七项(第六项 2026-11-17 补;第七项 2026-12-07 补;出网 2026-11-28 拆成代理 / 直连两条腿):

| 检查 | 判据 |
|---|---|
| 出网(经 mihomo) | **经 mihomo** `GET https://api.github.com/rate_limit` 必须 2xx(探针期间临时摘掉 `no_proxy` 兜底,防止口径又被改回直连时量错对象) |
| 入队三连 | `thread` / `trigger_thread` / `ticket` 三张表都要有该 issue(`@SUPERAGENT_HEALTH_ISSUES`) |
| 僵尸 assignment | `state ∈ {running, pending}` 且超过 45 分钟没结束(**自动扫全表**,不用配置) |
| 游标新鲜度 | `kv` 里 `github-cursor:*` 的最新时间落后超过 10 分钟(`SUPERAGENT_CURSOR_STALE_MINUTES`),**且** GitHub 通知里有「未读且 `updated_at` 晚于游标」的条目 |
| CI 红轨(**默认关**) | 默认分支上每条 workflow 的**最新一次 push run** 都不能是红的(`SUPERAGENT_HEALTH_CI_RED=1` 才查;判据 = `scripts/l4_intake.py::red_runs`) |
| WSL 继承代理(第六项) | 进程环境里的 `http(s)_proxy` 排除 worker 自 export 的 `--proxy` 之后,对剩下的值做一次 3 秒 TCP 建连;**不通才算红** |
| runtime 启动门禁(第七项,2026-12-07 补) | **只在游标已判成停摆时**才跑一次 `bash /root/start-superagent.sh status`:`setup.code` 非空、健康位出现 `paused`/`failed`、或 `pids` 为空且 `health` 为 null(worker 没在跑)⇒ 红,并把修法写进正文 |

**第七项为什么要有(2026-12-07 现场)**:游标停在 13:55Z,三次重启都不读新评论,而巡检只报
「游标新鲜度落后」—— 人会顺着去查网络与轮询,实际是 `setup.code=agentCliSignedOut`
(output `Get https://api.github.com/user: EOF`)、`runtime` 与 `github` 两个健康位都是 `paused`。
`systemctl restart superagent-proxy` + 重启 worker 后 `setup=null`、游标立刻推进。
所以判据是「先看 setup.code,再怀疑网络或轮询」,**这一项只在游标停摆时才跑**(游标正常时多花
一次子进程没有意义,而且刚重启的头几分钟里健康位本来就是 `starting` —— 判红只会制造噪音)。
(一轮约 2 分钟、317 个 Thread,见 §12.6;「`starting` 多久算正常」的算法也写在那里。)
没有 worker 的机器(CI / Windows 检出)上读不到 status 就跳过,不判红;离线自测用
`--status-file` 注入快照,单独关掉用 `--skip-setup`。

**出网这一项为什么只剩代理一条腿(2026-11-28,同一天改了两次)**:先说前半段 ——
worker 的出口口径当时是「GitHub 各域走**直连**,其余走 mihomo」,而 `urllib` 的
`ProxyHandler` 会照 `no_proxy` 把请求改成直连,探针主机又正是 `api.github.com`,于是
「经代理」那一项**一直在探直连**,真正的直连断开反而没有观测点(2026-11-25 的盲区:
worker 拉不到通知,巡检全绿);反方向是机场抽风时误报红(同日 16:15 / 16:30 各一次)。
当时把出网拆成「经代理 / 直连」两腿来治。

后半段(同日):口径翻转成「GitHub 也走 mihomo」之后,**直连那条腿不再进报告** ——
它不是 worker 的路径,而当天的直连对 worker 要用的那条路确实是死的(2026-11-28 实测:`github.com`
首页 `000`、`git fetch` 连挂三次;注意 `api.github.com` 直连同日 5/5 `200`,别把「直连不通」读成全断,
见 §12.1 的日期注),当必检项就是永久假红(假红的下场是人把巡检关掉)。
函数 `check_egress_direct()` 保留,供人工排障时回答「直连那条路回来了没有」:

```bash
python -c "from scripts import superagent_health as h; print(h.check_egress_direct(None))"
```

现在:经代理那一支仍在探针期间临时摘掉 `no_proxy`(`_proxy_bypass_disabled`)——
它防的是「口径某天又被改回直连,探针静默量错对象」;巡检里所有 `gh` 子进程统一走
`worker_gh_env()`,`no_proxy` 显式写成 worker 那一份,不再继承「巡检自己是怎么被拉起来的」。
判据与自测口径见 `scripts/superagent-health/README.md`。

第五项是 2026-11-16 从 `main-health.yml` 并过来的,理由与代价见 §8.1 上方那段。它**每条红轨
一个检查名**(`CI 红轨 <workflow>`),这样指纹能把「web 红了」与「imserver 红了」分开 ——
否则新红一条会被旧红那 6 小时去重吞掉。

**第六项(2026-11-17)判的是「WSL 继承到的代理指向死端口」**:mirrored 模式下 WSL 的 `autoProxy`
(默认开)把 Windows 的系统代理导进**它派生的每一个进程**的环境 —— 包括 `wsl -e bash -c '…'`
起的非登录 shell(2026-11-17 实测 `echo $https_proxy` → `http://127.0.0.1:7897`)。Clash 开着时
一切正常,Clash 一关那些命令就**静默挂住**:没有报错、没有退出码,看起来像卡死。判据两层:
① 先排除 **worker 自己 export 的那个值**(`start-superagent.sh` 的 `--proxy`,默认
`127.0.0.1:7890`)—— 不排除就会在一切正常时天天报红;② 对剩下的值做一次 TCP 建连(3 秒),
**通 = 绿但文案写明「潜伏态」,不通 = 红**,文案直接指向根治动作(`.wslconfig` 加
`autoProxy=false` 后 `wsl --shutdown`,Windows 侧动作,仓库里改不了;本机已于 2026-11-21 做完,
见 §12.6 最后一条)。
单独跳过用 `--skip-proxy-inherit`,`--skip-egress` 也会一并跳过(离线自测只写后者)。
已知局限:systemd 拉起的巡检进程通常**看不到**注入值(注入发生在 `wsl.exe` 派生的进程环境里,
`/proc/1/environ` 与 `systemctl show-environment` 都是干净的),那时判绿 —— 它主要在人 / agent
用 `wsl -e bash -c` 跑巡检、以及 worker 会话里生效,恰好就是会被继承代理坑到的那两个场景。

**游标新鲜度的判据是「有未读但游标没动」,不是「游标没动」**:闲置时段没有新评论,游标本来
就不动,只判时间会天天误报。所以先看是否落后阈值,再取 `gh api notifications` 判断有没有比
游标更新的未读:有 → 异常(打印游标时间、落后分钟数、未读条数与前 3 条标题);没有 → 闲置,
跳过。游标新鲜时**完全不联网**,也就不会因为一次网络抖动误报。

告警里同时带「轮询心跳 `github-since`」作旁证:它每轮结束都会前进,**停在很久以前** ⇒
轮询 loop 自己停了;**新鲜而游标不动** ⇒ 本来就是闲置。心跳不参与判定。

**巡检默认只告警,不重启 orchestrator**(重启会杀掉正在跑的会话)。2026-11-16 加了「安全自愈」
但总闸默认关:`SUPERAGENT_AUTOREHEAL=1` 且第四项判成停摆时,才按下面四道闸决定要不要跑
`bash /root/start-superagent.sh restart` —— **顺序是安全契约,别优化掉**:

| 顺序 | 闸门 | 不过时 |
|---|---|---|
| ① | 状态库里**没有** `state ∈ {running, pending}` 的 assignment | 只告警:重启会杀掉正在跑的会话 |
| ② | `work/` 下每个 worktree 都没有未提交改动(`git status --porcelain` 为空) | 只告警:那是还没落地的活;**确认不了干净也按脏处理**(fail-closed) |
| ③ | 距上一次自愈尝试 ≥ `SUPERAGENT_AUTOREHEAL_MIN_MINUTES`(默认 20 分钟) | 只告警:防抖,避免每 15 分钟重启一次 |
| ④ | 以上全过 → 调重启回调(自测注入假回调,生产才真跑 `start-superagent.sh`) | 成功:告警写「已自动重启」+ 前后游标;非零退出:告警带原因、按未自愈处理(退出码仍 1) |

每次尝试 (含失败) 追加一行到 `/root/.dsh/state/superagent-health/autoreheal.log`(时间 /
触发原因 / 前后游标 / 退出码):告警有 6 小时去重,「自愈了几次、结果如何」只能靠它看。
**开关默认关**(与 `L4_INTAKE` 同一口径:机制上线不等于开始执行),不写 `SUPERAGENT_AUTOREHEAL`
时巡检行为与加它之前完全一致,§15.1 的人工拍板流程照旧。真停摆时的取证顺序与根因见 §15.1。

### 15.1 游标停摆怎么取证(2026-11-16 实测)

```bash
# ① 进程还在、跑了多久(重启过的话 etime 会很小)
ps -o pid,etime,stat,cmd -p $(pgrep -f "dsh --profile superagent")
# ② 游标停在什么时候 —— 只看不动的那几个 key,别拿 github-since 当进度
python3 -c "import sqlite3;c=sqlite3.connect('file:/root/.dsh/state/superagent/orchestrator.sqlite?mode=ro',uri=True).cursor();print(c.execute(\"select max(value),count(*) from kv where key like 'github-cursor:%'\").fetchall())"
# ③ 有没有备份可以对比(重启前的那份最能说明「停摆早于这次重启」)
ls -lt /root/.dsh/state/superagent/orchestrator.sqlite.bak-*
```

三条实测结论(写给下一次排障的人):

- **`kill -USR1 <orchestrator>` 当前不能用**:这个 DSH 版本(以及 `/root/dsh-superagent/lib`
  里的 GitHub source)没有任何 `SIGUSR*` 处理器(Node 对 `SIGUSR1` 的默认动作是**终止进程**),
  发过去等于把 orchestrator 杀掉 —— **别发**。要看 poll loop 卡在哪,只能靠日志 + 代码定位。
- **日志里没有每轮 poll 的痕迹**:`.artifacts/*.log` 只有启动两行(200 字节级),所以「挂在哪
  一次 fetch」从日志里读不出来;`ctx.report("github", …)` 也只在**一轮跑完**时才写健康位,
  于是一轮卡住时面板永远停在上一轮的 `ready` —— 这正是「绿着但不动」的来源。
- **轮询 round 没有整轮看门狗**:单条 `gh` 子进程有 90s 超时,但 `watch()` 的 `while` 里没有任何
  针对「一整轮」的定时器;任一处 `await` 永久挂住,循环就再也不回来,而 `SIGUSR1` 又不可用。
  这需要上游(DEPLOY 那套 `/root/dsh-superagent`)修,本地巡检只能**发现**它。

**所以第四项巡检是目前唯一能在面板全绿时发现它的手段**:发现 → 按上面三条取证 →
人工决定是否 `start-superagent.sh restart`(会杀掉正在跑的会话,必须人来拍板)。

异常走 `/root/.dsh/superagent-health.env` 里配的通道(优先级:`NOTIFY_CMD` → SMTP →
GitHub issue 评论 → 仅落盘),**同一种异常 6 小时只发一次**;发送失败不记指纹(记了就等于
静默丢 6 小时)。

```bash
sudo bash scripts/superagent-health/install.sh          # 装 + 立刻跑一轮
bash /root/.dsh/healthcheck/run.sh                      # 手动跑一轮(带去重)
systemctl list-timers superagent-health.timer
journalctl -u superagent-health -n 50 --no-pager
```

细节、通道配法与自测见 [`scripts/superagent-health/README.md`](../../scripts/superagent-health/README.md)。

