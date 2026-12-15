# S8/S12 运营授权与网络出站 / 同步转码进程模型（设计）

> **上游**：`docs/reports/2026-12-10-code-security-architecture-review.md` §S8、§S12
> **栈**：两件都在 `backend`；**验收独立**，拆两张单。
> **状态**：待实现。

## §A S8 运营授权分离与出站收敛（P2）

### A.1 现状（代码确认）

| 事实 | 位置 |
|---|---|
| 模型配置、测试连接、查看 AI 记忆**共用** `staff_required`（只判 `is_staff`） | `ops/decorators.py::staff_required`；`bot/ops_views.py` 的 `bot_model_save` / `bot_model_toggle` / `bot_model_default` / `bot_model_test` / `bot_memories` |
| `base_url` 入库前只判非空 | `bot/ops_views.py::bot_model_save` |
| worker 随后按配置发请求（补全 / 探针） | `bot/tasks.py::probe_llm`、`bot/llm.py` |

后果：任何一个能登录运营台的账号，**同时**拥有「改模型出站地址」与「读用户长期记忆」两项能力。前提是该账号已过运营登录的 IP / TOTP 边界，所以是「权限粒度」问题，不是绕过认证。

### A.2 契约

1. **按职责拆权限点**（Django `Permission`，挂到 `Group`）：
   - `bot.manage_model`：保存 / 启停 / 设默认 / 测试连接；
   - `bot.view_memory`：查看 AI 记忆；
   - 两者**互不蕴含**。新增装饰器 `staff_permission("<app>.<codename>")`，语义是「`is_staff` **且**拥有该权限」，无权限回 403 并写一条审计。
2. **出站目的地白名单**：新增 `BOT_LLM_ALLOWED_HOSTS`（`.env`，逗号分隔主机名）。保存时校验 `base_url` 的主机在其中，否则 **400** 并提示允许的名单；生产**未配置即全拒**（fail-closed，与 `SMS_ALLOWLIST_STRICT` 同口径）。
3. **SSRF 兜底**：入库与真正发请求前都解析主机，拒绝回环 / 私网 / 链路本地 / 元数据地址；HTTP 客户端**不跟随重定向**（或每一跳都重新校验），并保留超时。
4. **审计**：第 1、2 条的所有拒绝与每次保存 / 测试 / 查看记忆都写审计（沿用现有 `_audit` 的口径，补上权限与拒绝原因）。
5. 迁移：现有 `BotModelConfig` 行不动；上线时把白名单配成当前在用的主机，否则保存与探针都会失败 —— 这一步写进部署说明。

### A.3 验收

| 场景 | 判据 |
|---|---|
| 低权限运营 | 只有 `is_staff` 的账号：保存模型、测试连接、查看记忆**都 403**，且各留一条审计 |
| 有权限的运营 | 有 `bot.manage_model` 可保存 / 测试；无 `bot.view_memory` 时看记忆仍 403 |
| 白名单 | 保存不在 `BOT_LLM_ALLOWED_HOSTS` 的主机 ⇒ 400；未配置该变量 ⇒ 保存与探针都拒绝（fail-closed） |
| SSRF | `base_url` 指向 `127.0.0.1` / `10.x` / `169.254.169.254` / `localhost` ⇒ 拒绝；探针阶段同样拒绝（配置被绕过改库也拦住） |
| 重定向 | 探针遇到 302 指向私网 ⇒ 拒绝且不留半截结果 |

## §B S12 同步转码的进程模型（P2）

### B.1 现状（代码确认）

| 事实 | 位置 |
|---|---|
| 抢到转码槽时**在 Web 请求里**直接跑 `ffmpeg` / `ffprobe` | `im/views.py`（同步分支）、`im/voice.py` |
| 子进程用 `subprocess.run(..., preexec_fn=...)` 设资源限制 | `im/voice.py` |
| 生产是 gunicorn `gthread`（线程型） | `docs/ops/runbook.md` |

后果：Python 官方文档指出 `preexec_fn` 在多线程进程里可能在子进程执行前**死锁**（fork 与线程交互）。转码槽限制了并发数，但消除不了这个交互 —— 这是配置组合导致的可用性风险。

### B.2 契约

1. **去掉 `preexec_fn`**：资源限制改由**子进程自己设**——用 `bash -c 'ulimit -v <KB>; ulimit -t <SEC>; exec ffmpeg ...'` 这种包装（或等价的 `nice`/`systemd-run --scope`，按部署形态选一种并写清为什么）。
2. 其余约束不变：`timeout`（墙钟）、输出大小上限、错误分类与既有文案、成功/失败状态写入。
3. **统一评估**（报告要求）：在 PR 正文里给出「保留同步 + 去 `preexec_fn`」与「全量交给 worker」的取舍结论与依据（包括前台延迟实测），**默认走前者**（改动面小、回退容易）。
4. 不改语音格式白名单与 30 秒上限。

### B.3 验收

| 场景 | 判据 |
|---|---|
| 正常短音频 | 同步路径成功，时长与字节数正确 |
| 坏文件 | 分类到既有错误文案，不留残余文件 |
| 超限 | 超过时限 / 输出上限时被中止且报既有业务码 |
| 资源限制真的生效 | 用一个故意吃内存的假 ffmpeg（测试替身）验证 `ulimit -v` 生效（子进程被杀） |
| worker 重启后的 pending 恢复 | 异步路径的 pending 行仍能被兜底清理/重试（与 S6 同口径，不重复实现） |
| 前后台请求延迟 | 记录一次同步转码期间 `GET /app/config` 的 p99（与 `docs/ops/capacity-and-reliability.md` 的判回归口径一致） |

## 不做

- 不改运营登录的 IP / TOTP 边界（那是已落地的一层）。
- 不引入新的 HTTP 客户端库；出站仍走现有实现，只加校验与「不跟随重定向」。
