# W-5.6 页面规格：Web 收尾 —— 二级与公共页、Toast 补口、删掉兼容层

> **立项**：2026-11-30 · **状态**：page spec，**已确认**（2026-11-30 由 root 会话按主人「修改由 root 会话审核合并、无需经手」的授权代拍，结论见 §8）
> **上游**：[Ember 规范](../../specs/2026-11-23-ui-redesign-ember-design.md) v1.1 §3.3 / §4 / §5 / §6 / §8.2 / §8.3 / §8.4 / §9.3 / §9.4 / §12
> **实施计划**：[E-5 逐页迁移](../../plans/2026-11-23-ui-redesign-ember.md) Web 线**最后一单**
> **栈**：`flow`（6a）/ `web`（6b、6c）—— **三单三栈，不许混**（AGENTS §二）

---

## 1. 目标

把 Web 线剩下的全部收掉：**通知 / 统计 / 三个二级列表 / 举报弹窗 / 被顶下线遮罩 / 移动端引导 / 组件演示页**，
补齐 `Toast` 缺的那一对 token，最后**删掉 `ember-compat.css` 并退役存量 `AppXxx` 组件** ——
这一步做完，`web/src` 里不应再有任何「心跳」口径的东西。

| 单 | 栈 | 覆盖 |
|---|---|---|
| **W-5.6a** token 口径整改（**已基本完成**） | `docs` | 只补 §8.3 Sheet 行写错的 token 名（`surface.scrim` → `overlay.scrim`）；`overlay.on` 早在 [#475](https://github.com/shiliu153/chatapp/pull/475) 就已落地，无需新增 |
| **W-5.6b** 页面与公共组件 | `web` | `notifications/NotificationsPage`、`stats/StatsPage`、`discovery/{LikesPage,VisitsPage}`、`square/{FavoritesPage,MyPostsPage,PostLikesPage}`、`components/ReportDialog`、`components/AppKickedOverlay`、`components/AppToast`（→ `EmberToast`）、`layouts/MobileGuard`、`features/dev/ComponentsPage` |
| **W-5.6c** 拆脚手架 | `web` | 删 `styles/ember-compat.css`（72 条别名）、删除已被替代的存量组件、把剩余 `--radius-*` / `--space-*` 旧别名引用清零 |

## 2. 层级形态（§9.3 / §9.4）

- 通知 / 统计 / 喜欢我的人 / 谁看过我 / 收藏 / 我的动态 / 点赞列表 → **二级页**，一律走 `.ember-page-header`（W-5.5a 交付）。
- 举报 → Dialog（§9.3：图标 + 明确动词「提交举报」，理由单选 + 补充说明 `EmberTextarea`）。
- 被顶下线 → **全屏遮罩**（`overlay.scrim` + 居中卡片），主按钮「重新登录」，次按钮「知道了」（不可关闭 X —— 必须先重新登录）。
- 移动端引导页（`MobileGuard`）→ 单屏居中：标题 + 说明 + 「在电脑上打开」+ 下载入口（如果有 `download_url`）。

## 3. 各单细则

### 3.1 W-5.6a：token 口径整改（`docs`，**不是新增 token**）

> **2026-11-30 更正**：开单时判断「`design/tokens` 缺 `overlay.on`」是**错的** —— 这一对早在
> [#475](https://github.com/shiliu153/chatapp/pull/475) 就落地了（`--color-overlay-on` 双模式 `#FFFFFF`，
> 规范 §3.3 也有对应两行，`contrast-pairs.toml` 也已配对）。本单真正的缺口是**规范 §8.3 里两处 token 名写错**：
> Toast 行与 Sheet 行都写着 `surface.scrim`，而 `design/tokens/*.json` 里不存在这个名字（真名是 `overlay.scrim`）。
>
> 已由 [#565](https://github.com/shiliu153/chatapp/pull/565) 修掉 Toast 行并补了 v1.2 版本记录；
> **本单剩下的动作只有一条**：把 §8.3 的 Sheet 行 `surface.scrim` 也改成 `overlay.scrim`，
> 顺带清掉 `web/src/styles/primevue-pass-through.ts` 顶部那段「tokens 缺 on-overlay」的过期注释（那条属 `web` 栈，
> 并进 W-5.6b 做）。

- `design/tokens/semantic.{light,dark}.json` 增加 `overlay.on`（浅色 `#FFFFFF`、深色 `#FFFFFF` —— 与 `brand.on` 的深色取值**不同**：Toast 底是
  `overlay.scrim`（两种模式都是近黑），所以两种模式都用白字），并在 §3.3 语义对照表补对应两行。
- `design/contrast-pairs.toml` 增加 `overlay.on` ↔ `overlay.scrim` 一对（双模式），确保 `design_contrast.py --check` 覆盖它。
- 生成物重跑：`python scripts/design_tokens.py --write`；`scripts/verify.sh contract` 必须绿（六道设计门禁）。
- **不改任何 Web 代码**（6b 才用）。

### 3.2 W-5.6b：页面与公共组件（`web`）

新增组件：`EmberToast.vue`（`overlay.scrim` 底 + `overlay.on` 字 13 + `radius.md` + 底栏上方 12 + `spring.effects` 进出 + 2s 自动消失 + **不堆叠**，新的顶替旧的）。

| 页面 / 组件 | 要点 |
|---|---|
| `NotificationsPage` | 二级页 shell；通知行 = `EmberAvatar` 32 + 标题 `body` w600 + 摘要 `caption` `text.secondary` + 时间 `micro` `text.tertiary` + 未读 `brand.default` 左侧 2px 竖条；空态 `EmberEmpty`；「全部已读」= 文字按钮 |
| `StatsPage` | 二级页 shell；指标卡 `.ember-card` + 数值 `title` 24 Fraunces + 标签 `caption`；空值渲染「—」（`text.tertiary`） |
| `LikesPage` / `VisitsPage` | 二级页 shell；卡片网格复用 W-5.2a 的卡面口径（`EmberAvatar` 96 / 卡 `.ember-card`）+ 底部主按钮「喜欢 TA」/「打招呼」；空态 `EmberEmpty` |
| `FavoritesPage` / `MyPostsPage` / `PostLikesPage` | 二级页 shell + 复用 W-5.3 的 `PostCard` 与 `.ember-card`；空态 `EmberEmpty` |
| `ReportDialog` | `primevue/dialog` + `.ember-dialog-panel`；理由单选（`EmberRadioChip`）+ 补充说明 `EmberTextarea`（`maxlength=200`）+ 危险描边主按钮「提交举报」；失败落 Dialog 内错误文案 |
| `AppKickedOverlay` → `EmberKickedOverlay` | 全屏 `overlay.scrim` 遮罩 + 居中 `.ember-card`：标题 17/w600「账号已在其他设备登录」+ 说明 13 `text.secondary` + 主按钮「重新登录」+ 文字按钮「知道了」；**不提供关闭 X**（保留现有语义） |
| `AppToast` → `EmberToast` | 口径见上；调用点（`useToast` 的所有使用方）一次性切换 |
| `MobileGuard` | 单屏居中：标题 `title` 24 Fraunces + 说明 `body` + 主按钮 / 下载入口（`<a>` 主按钮外观）；判定逻辑（UA）不动 |
| `features/dev/ComponentsPage` | 只做「对齐」：把已经存在的 Ember 组件都列进去（含状态矩阵），**不新增视觉取值**；它只在开发期可达 |

### 3.3 W-5.6c：拆脚手架（`web`）

1. **删 `styles/ember-compat.css`**，并在 `main.ts` 去掉引入。前置判据（必须全空）：
   `grep -rnoE "var\(--(color-text[123]|color-bg-(page|card)|color-brand|color-divider|color-danger|color-green|color-amber|space-(xs|sm|md|lg|xl|xxl|section-gap|12|32)|text-(display|title|subtitle|body|caption|micro|badge|emoji)|weight-(medium|semibold|bold|extrabold)|leading-(tight|body)|radius-(card|input|chip|full|image|discovery-card)|shadow-(card|floating-bar|primary-button)|gradient-heart|hover-overlay(-strong)?|tint-brand|glow-online|overlay-on-photo|scrim-strong|focus-glow|font-latin|motion-(fast|base|medium|loop)|ease-out|form-card-(ratio|min|max)|sidebar-|chatlist-|bubble-max-ratio|feed-card-max)" web/src --include=*.vue --include=*.ts --include=*.css`
   必须有输出为空（`tokens.generated.css` 与 `ember-compat.css` 自身除外）。
2. **退役存量组件**：`AppButton` / `AppInput` / `AppCard` / `AppEmpty` / `AppErrorView` / `AppSkeleton` / `AppSegmented` /
   `AppBadge` / `AppAvatar` / `AppToast` / `OnlineDot` —— 逐个确认零引用后删除；`AppSidebar` 保留（已 Ember 化，文件名叫 AppXxx 但内容是新口径，
   在文件头注明「名字保留是因为 `DesktopShell` 与 `layout.ts` 的既有契约」）。
3. `tests/component/app-*.spec.ts` 随组件删除一并删除；**先确认**每个被删组件在 `src/` 里确实零引用
   （判据：`grep -rn "AppButton" web/src web/tests | grep -v "components/AppButton.vue"` 为空）。
4. `layout-consistency.spec.ts` 里与 `ember-compat.css` 双侧比对的 9 条**布局几何**（`--sidebar-*` / `--chatlist-*`）必须**搬进
   `ember-components.css`**（它们不是视觉 token，是 `layout.ts` 的 CSS 侧镜像，双向锁不能断）。
5. 收尾后全仓 `grep -rn "心跳" web/src` 只剩产品名（登录标题、协议标题），不该再有别的东西。

## 4. 状态清单（6b）

| 元素 | 状态 | 口径 |
|---|---|---|
| 通知行 | 未读 / 已读 / 点击 | 未读左侧 2px `brand.default` + 标题 w600；已读标题 w500 `text.secondary` |
| 统计卡 | 有值 / 空值 / 加载 | 空值「—」`text.tertiary`；加载骨架 |
| 列表页 | 加载 / 空 / 错误 / 有数据 | `EmberSkeleton`（骨架类）/ `EmberEmpty` / 「重试」 |
| 举报 Dialog | 未选理由 / 已选 / 提交中 / 失败 | 未选时主按钮禁用并给文字说明；失败不清空填写 |
| 被顶遮罩 | 显示 | 全屏遮罩 + 卡片；主按钮「重新登录」 |
| Toast | 显示 / 替换 | 新替旧，不堆叠；2s 消失 |
| 深色 / reduced-motion | — | 描边代替阴影；过渡 120ms linear |

## 5. 验收（每单各自跑）

- **6a**：`python scripts/design_tokens.py --write` 后 `scripts/verify.sh contract` 绿（含 `design_contrast` 新增配对、`design_spec_sync` 双向）。
- **6b**：`scripts/verify.sh web` 绿 + `Web E2E` 绿；新增 `ember-toast` / `ember-kicked-overlay` 测试；
  既有通知 / 统计 / 喜欢 / 访客 / 收藏 / 我的动态 / 点赞 / 举报用例保留不放宽；无裸值 grep 为空。
- **6c**：`scripts/verify.sh web` 与 `scripts/verify.sh contract` 双绿；**全仓零引用判据**（§3.3 第 1 条）为空；
  删文件后 `npm run build` 通过（vue-tsc 会抓到任何漏改的 import）。
- 三单都写 `Closes #<issue>`，按模板四问写。

## 6. 风险与回滚

- **6c 是删代码**：删错了没有单测兜底（`vue-tsc` 只能抓静态引用，抓不到「运行时按字符串动态引用」）。所以 6c 必须**排在 6b 之后**、
  单独一单、单独 PR，且 PR 正文逐个文件列出「确认零引用的命令与输出」。
- 回滚：6c 的 PR 是一次性删除，`git revert` 即恢复；6a 是 token 新增（回滚即删两行 + 重生成生成物）。

## 7. 完成后 Web 线的状态（W-5.x 收口判据）

1. `web/src` 里没有任何手写色值 / 裸字号 / 裸间距 / 裸圆角（`stylelint` + eslint 双门禁绿）。
2. `ember-compat.css` 不存在；`AppXxx` 存量组件只剩 `AppSidebar`（已 Ember 化并注明原因）。
   > **判据口径（2026-12-03 拍板）**：「旧别名清零」的判据是 **`var(--旧别名)` 的使用处为空**，
   > 不是「字面 grep 为空」。Tailwind v4 的 `@theme` 键必须叫 `--text-<档>` / `--shadow-elevation-*`
   > 才能生成 `text-body` / `shadow-elevation-2` 工具类，它们是 Ember 的**新**名字，会被宽泛正则命中；
   > `tokens.generated.css` 是生成物，按 §3.3 第 1 条本就排除。实测见 W-5.6c（[#579](https://github.com/shiliu153/chatapp/pull/579)）。
3. 所有页面走 `components/ember/` + `components/icons/`，无 emoji 充当图标。
4. axe 零 critical（四页冒烟）+ 真浏览器明暗截图（root 会话）。
5. 规范 §18「旧心跳 → 余烬」对照表可整体删除（迁移完成），`design_spec_sync.py` 对该节缺失不判红（已支持）。

## 8. 评审问题与拍板（本会话代拍，2026-11-30）

| # | 问题 | 结论 | 理由 |
|---|---|---|---|
| 1 | 为什么把 token 口径整改单独拆一单？ | **拆**（6a） | 一单一条栈：规范与 token 名属 `docs`，页面属 `web`。**但结论变了**：`overlay.on` 早已存在（#475），6a 缩成「改一个写错的 token 名」 |
| 2 | `EmberToast` 是否等 6a 完成再做？ | **是**，6b 依赖 6a | Toast 的「遮罩底 + 白字」缺 `overlay.on` 就没法合规实现（这是 W-5.2 起一直挂着的账） |
| 3 | 6c 是否与 6b 合并？ | **不合并** | 6c 是纯删除，回滚面与审核方式都不同；合并会让「删错了」和「写错了」混在一个 diff 里 |
| 4 | `AppSidebar` 文件是否改名？ | **不改名**，只在文件头注明 | 改名会牵连 `DesktopShell`、`layout.ts` 与既有测试；收益只是命名整齐 |
| 5 | 布局几何（`--sidebar-*` 等 9 条）怎么办？ | **搬进 `ember-components.css`**，双向锁保留 | 它们不是设计 token，是 `layout.ts` 的 CSS 侧镜像；删兼容层不能把这层约束删掉 |

## 9. 遗留（明确不做）

1. **左右分栏会话视图**（W-5.4 遗留）：属 IA 改动，另立设计。
2. 品牌名与 logo（规范 §15）：仍属独立设计任务。
3. 插画体系扩充（除空 / 错误态之外的新场景）：另立任务。
