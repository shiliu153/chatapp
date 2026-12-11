# S5/S6 语音管线：暂存隔离与并发覆盖（设计）

> **上游**：`docs/reports/2026-12-10-code-security-architecture-review.md` §S5、§S6（均为 P1）
> **栈**：`backend`（两件事同属语音管线，但**验收独立**，拆两张单更利于判回归；
> 若合成一张，必须在 PR 正文里分开自证）
> **状态**：待实现。S5 里涉及 nginx 的那一半**只能由主人做**（`deploy/**` 禁改）。

## 1. 现状（代码确认，2026-12-11 复核）

### S5 暂存暴露

| 事实 | 位置 |
|---|---|
| 原始语音暂存在 `MEDIA_ROOT/tmp/voice/<uuid>.<ext>` | `im/transcode_queue.py::staged_name`（`TMP_PREFIX = "tmp/voice"`） |
| 授权期只有「转码中」这一个窗口，但残留（失败 / 超时 / worker 崩）可能长期躺着 | `im/management/commands/voice_transcode_cleanup.py`（`STALE_HOURS = 24`） |
| nginx 对 `/media/chat/` 与 `/media/voices/` 验签，**其余 `/media/` 走通用静态映射** | `deploy/nginx/https.conf.tmpl`、`http.conf.tmpl` |

结论：按仓库模板部署、且知道暂存路径时，`/media/tmp/voice/<uuid>.webm` 在清理前可能被**直接读取**。文件名是随机 uuid，且 pending 响应只回行 id 与状态 —— 所以这是「知道路径才打得开」的暴露，不是可枚举的泄漏。但一条未发表的语音被未授权读到，本身就够。

### S6 并发覆盖

| 事实 | 位置 |
|---|---|
| 资料语音**一人一行复用**，受理时直接把 `file` 换成新的暂存路径、状态置 `pending` | `users/views.py::my_voice` |
| worker 启动时读 `row.file.name` 作为 `staged`，转码完成后**按主键回写**，只校验「状态仍是 pending」 | `im/tasks.py::transcode_profile_voice` |

结论：上传 B 覆盖了正在转码的 A 之后，A 的任务照样通过「状态是 pending」这一关，把**旧音频**写成用户的新介绍（`row.save(...)` 还会把状态推成 `ready`）。用户看到的是「我传了新的，怎么还是旧的」。

## 2. 契约 S5：暂存区移出可公开映射的目录

1. 新增私有存储：`settings.MEDIA_PRIVATE_ROOT`（默认 `MEDIA_ROOT/../media-private`，可被 `.env` 覆盖），用一个独立 `FileSystemStorage` 实例承载。
2. `transcode_queue` 的四个入口（`stage` / `read` / `discard` / `is_staged`）全部改走这个私有存储，相对路径前缀仍是 `tmp/voice/`。**对外行为不变**：pending 期间行上的 `file` 仍是相对名，只是它不再落在可被 `/media/` 命中的树里。
3. 清理命令按私有存储定位；`STALE_HOURS` 语义不变。
4. 迁移期兼容：读取时若私有存储里没有、而旧 `MEDIA_ROOT/tmp/voice/` 里有，**一次性捞过来**（不搬也行：直接读旧位置一次，随后删除）。给一条命令 `voice_staging_migrate`（`--dry-run`）把遗留文件搬走，跑完就不再需要兼容分支。
5. **部署侧（主人）**：nginx 明确 `location ^~ /media/tmp/ { deny all; }` 作为纵深防御；本单只在 `docs/ops/nginx-security.md` 里写明「需要主人加这条」，不碰 `deploy/**`。

## 3. 契约 S6：发布前校验归属

1. 表上新增 `pending_token`（`uuid4` 字符串，受理时写入）——它标识「这份 pending 是哪一次上传」，**不用时间戳猜**。
2. worker 在**两个时刻**校验归属：
   - 开始（已读 `staged` 后）：`row.pending_token != token` ⇒ 直接退出，不动行；
   - 发布前（转码成功、落正式文件之前，重读一次行）：`pending_token` 或 `file` 已变 ⇒ **不写行**，删掉自己产出的正式文件与暂存文件，退出。
3. 失败 / 超时 / 重试路径同样按 token 判断：别把「别人的新上传」标成 `failed`。
4. 淘汰的输家要清理自己产生的文件（正式文件 + 暂存），不许留无引用媒体；配额统计只认行上的 `bytes`，所以**只清理自己的文件，不动行的字节数**。
5. 聊天语音（`ChatVoice`）每次上传都是新行，本就不存在复用；为统一口径也写 `pending_token`，但不改变其行为。

## 4. 验收（机械自证）

| 项 | 判据 |
|---|---|
| S5 暂存不可公开命中 | 用私有存储断言：`stage()` 返回的相对名**不在** `MEDIA_ROOT` 之下；`default_storage.path(name)` 在私有根下；`/media/<name>` 式静态查找取不到该文件（用一个 `find`/`path` 断言代替起 nginx） |
| S5 兼容迁移 | 造一个「旧位置有暂存文件」的状态：worker 仍能读到；跑 `voice_staging_migrate` 后旧位置为空、私有位置有文件 |
| S5 清理 | 超过 `STALE_HOURS` 的暂存文件被清理命令删掉，正在转码的（同进程持有）不被误删（沿用现有判据） |
| S6 旧任务晚到 | 上传 A → 让 worker 卡在转码中 → 上传 B → 放行 A：行上最终是 **B** 的内容，A 的正式文件与暂存都被删，`bytes` 等于 B 的 |
| S6 删除中执行 | 正在转码时删除语音：worker 不把该行标成 `failed`、不复活文件；残留文件被清理 |
| S6 重复投递 | 同一 token 的任务投两次：第二次直接退出，不重复落盘、不多写文件 |
| S6 正常路径 | 单次上传端到端仍 `pending → ready`，时长与字节数正确 |

## 5. 不做

- 不改同步转码路径（`im/views.py` 抢到槽后当场转码那条）——它是 S12 的题，第三批处理。
- 不改语音的业务上限（30 秒 / 配额）与格式白名单。
- 不动 `deploy/**`；nginx 那条由主人加。

## 6. 与其它发现的关系

- **S12**（同步转码的 `preexec_fn`）第三批处理；本单只碰异步路径。
- 报告「尚需现场核验」里那条「比对生效的 nginx 私有媒体规则」与本单 S5 的部署侧是对同一件事的两面。
