# W-5.3 页面规格：Web「回声」（广场）—— 列表、动态详情、评论与发帖

> **立项**：2026-11-30 · **状态**：page spec，**已确认**（2026-11-30 由 root 会话按主人「修改由 root 会话审核合并、无需经手」的授权代拍，结论见 §7）
> **上游**：[Ember 规范](../../specs/2026-11-23-ui-redesign-ember-design.md) v1.1 §4 / §5 / §6 / §7.4 / §8.2 / §8.3 / §8.4 / §9.1 / §9.3
> **实施计划**：[E-5 逐页迁移](../../plans/2026-11-23-ui-redesign-ember.md) Web 线第 4 个工作面
> **对照物**：[E-5.5 回声页](2026-11-24-e5-5-square-page-spec.md)（App 侧，同一功能）
> **栈**：`web`

---

## 1. 目标

把「回声」这一条线迁到 Ember：**列表（推荐 / 关注两个 tab）+ 动态卡 + 动态详情 + 评论（含楼中楼）+ 发帖**。
业务逻辑零改动：`stores/feed`、`api/feed`、分页游标、点赞/收藏的乐观翻转、9 张图与 5MB 两道护栏全部不动。

| 文件 | 做什么 |
|---|---|
| `square/SquarePage.vue` | 标题「广场」→**「回声」**（§9.1）；tab 换 `EmberChip`；骨架 / 空态 / 错误态换 Ember |
| `square/PostCard.vue` | 卡容器换 Ember 口径；emoji ♥ 💬 🔖 → Phosphor；时间 / 举报换字阶与文字按钮 |
| `square/PostDetailPage.vue` | `AppCard` → `.ember-card`；错误 / 重试换 Ember |
| `square/CommentList.vue` | 头像换 `EmberAvatar`；输入换 `EmberField` + `EmberButton`；删除确认从 `window.confirm` 换 Dialog |
| `square/PostComposePage.vue` | 表单换 `EmberField` / `EmberButton`（卡容器已是 `EmberFormCard`，W-5.1 的连带） |

**明确不在本单**：`FavoritesPage` / `MyPostsPage` / `PostLikesPage`（二级列表页，归 W-5.6）、
`PhotoGrid` / `TagPicker`（W-5.5）、`AppToast`（见 §8）、`stores/**` 与接口。

## 2. 层级形态（§9.1 / §9.3）

- 「回声」是一级页面，渲染在侧栏壳里；**标题改「回声」**与侧栏一致（App E-5.5 已同样处理）。
- 列表与详情是**同级路由**（`square` → `post-detail`），详情页在内容区换路由，侧栏高亮「回声」。
- **发帖** → 独立页面（专注流程，不用 sheet）。
- **删除确认**（动态 / 评论）→ Dialog（§9.3 破坏性确认：图标 + 明确动词），**不用** `window.confirm`。

## 3. 用的组件（§8）

### 3.1 复用（已在 main）

`EmberButton`（主 / 次 / 文字 / 危险）、`EmberField`、`EmberFormCard`、`EmberNavItem`、`EmberBadge`、
`EmberChip`、`EmberAvatar`、`EmberEmpty`（后四个随 W-5.2a 交付）、`components/icons/`、`ember-components.css`
的动效四档 / 焦点环 / `emberGlow` / `.ember-dialog-panel`。

### 3.2 本单新增

| 东西 | 形式 | 取值 |
|---|---|---|
| `.ember-card`（类，不是组件） | `ember-components.css` 里加一条通用卡容器 | `surface.card` + `radius.lg` + `elev.1` + 内边距 20；深色 1px `border.divider`、无阴影 |
| `EmberSegmented.vue`（组件） | 两段式切换（`role="tablist"` + `role="tab"` + `aria-selected`），供「推荐 / 关注」与后续设置页复用 | 未选：`surface.sunken` + `text.secondary`；选中：`brand.default` 12% 底 + `brand.default` 文字 w600；焦点环 2px；切换 `fast` 档 |
| 图标补四个 | `components/icons/`：`bookmark` / `bookmark-fill`（收藏）、`chat-circle` 已有、`heart` 已有、`dots-three`（举报/更多） | 按 README 加，形状不改 |
| `EmberTextarea.vue`（组件） | `primevue/textarea` + `<label>` + error，高度自适应 | 输入框口径（§8.3）但多行；本单用于**发帖正文**（`maxlength=500`），W-5.4b 的聊天输入框复用同一份 |

### 3.3 页面到组件

| 页面元素 | 用什么 | 取值 |
|---|---|---|
| 页面标题 | `Text` 走 `text-title` 24 **Fraunces** `text.primary` | §4.2 |
| 推荐 / 关注 | `EmberSegmented` | §3.2 |
| 「发动态」 | `EmberButton variant="primary" size="md"` | 44 高（Web 触控下限） |
| 动态卡 | `.ember-card` | 见 §3.2 |
| 卡内作者行 | `EmberAvatar` **40**（原 36，收进 Ember 的 28/32/40/48/56/96 档）+ 昵称 `body` w600 | 头像档位是规范给定的，36 不在其中 |
| 卡内正文 | `text-body` 15 / `line-height` body / `text.primary` | — |
| 图片格 | 1 / 2 / many 三种布局保留；`radius.sm`；点图开大图（沿用现有 image viewer） | §5.1 |
| 点赞 | Phosphor `heart`（未赞 Regular / 已赞 Fill + `brand.default`）+ 数字（0 时不可点，沿用现状语义） | §8.3 图标按钮 |
| 评论 / 收藏 | Phosphor `chat-circle` / `bookmark`(Fill) + 数字；`aria-pressed` 保留 | — |
| 时间 | `text-caption` 13 `text.tertiary` | §4.2 |
| 举报 | `EmberButton variant="text"`（15/w600 `brand.default`） | §8.2 文字按钮 |
| 我的动态「删除」 | `EmberButton variant="danger" size="md"`（描边危险，确认后实底） | §8.3 危险按钮 |
| 评论项 | `EmberAvatar` 32（主）/ **28**（楼中楼回复，原 24 收进档位）+ 昵称 `caption` w600 + 正文 `body` | — |
| 评论输入 | `EmberField`（`maxlength=200`）+ `EmberButton` 发送；错误落字段 error 格 | §8.3 输入框 |
| 发帖正文 | `EmberTextarea`（`maxlength=500`）+ 图片格（`PhotoGrid` 不动）+ `EmberButton` 发布 | 见 §3.2 |
| 「回复 @某人」提示条 | `surface.sunken` 底 + `caption` 13 + 取消按钮（`x` 图标，`aria-label="取消回复"`） | — |
| 删除确认 | `primevue/dialog` + `.ember-dialog-panel` + 说明文案 + 「取消」（次）/「删除」（危险，默认焦点在取消） | §9.3 |
| 空 / 错误 / 骨架 | `EmberEmpty` + `square_empty` / `square_error` 插画；骨架 `radius.lg` + `surface.sunken` | §8.2 |
| Toast | **保持 `AppToast` 现状** | §8 遗留 |

### 3.4 插画

从 `app/assets/illustrations/` 复制 `square_empty_{light,dark}.png`、`square_error_{light,dark}.png` 到
`web/public/illustrations/`，并在该目录 `README.md` 的已搬清单里补一行（沿用 W-5.2a 建的那份）。

## 4. 状态清单

| 元素 | 状态 | 口径 |
|---|---|---|
| tab | 未选 / 选中 / focus-visible | 见 §3.2 |
| 动态卡 | default / hover | `surface.card`；可点区域按下 `scale .98`（仅正文与图片区） |
| 点赞 | 未赞 / 已赞 / 请求中 | 未赞 `text.tertiary` Regular；已赞 `brand.default` Fill；请求中不改图标（保持乐观翻转，失败回滚由 store 负责） |
| 收藏 | 未收 / 已收 | `text.tertiary` / `brand.default` Fill |
| 图片 | 1 / 2 / ≥3 张 | 布局保留；失败时 `surface.sunken` 底占位（不显示破图） |
| 删除按钮 | default / hover / 确认中 | 危险描边 → Dialog 确认后实底 |
| 评论项 | 我方 / 他人 | 我方出现「删除」文字按钮；他人只有「回复」 |
| 楼中楼 | 折叠 / 展开 / 加载中 | 「查看全部 N 条回复」= 文字按钮；加载中禁用 |
| 评论输入 | default / focus / error / 发送中 | `EmberField` 四态 + 主按钮 loading |
| 发帖正文 | default / 校验失败 / 提交中 / 提交失败 | 空正文或超长 → 字段 error；图片超限 → 提示文案（保留 9 张 / 5MB 两道护栏） |
| 空态 | 推荐空 / 关注空 | 两种文案（沿用现状），插画 + 主按钮（关注空 → 「去推荐看看」） |
| 深色 | — | 卡片改 1px 描边、无阴影 |
| reduced-motion | — | 过渡 120ms linear |

## 5. 空态与错误态

| 场景 | 形态 |
|---|---|
| 推荐流为空 | `EmberEmpty`：`square_empty` + 「广场还很安静」→ **改「回声还很安静」** + 「发第一条动态，让大家认识你」+ 主按钮「发动态」 |
| 关注流为空 | `EmberEmpty`：`square_empty` + 「还没有关注的人」+ 主按钮「去推荐看看」 |
| 列表加载失败 | `EmberEmpty` 错误形态（`square_error`）+ 后端文案 + 「重试」 |
| 详情 404 | 纯文案（不可见），**不提供重试**（沿用现状 `fatal` 语义） |
| 评论为空 | 「还没有评论，来说两句」（文本，不用插画 —— 它在卡片里，插画会喧宾夺主） |
| 发帖校验失败 | 字段级 error（不弹全局 Toast） |

## 6. 验收

1. `bash scripts/verify.sh web`（`vue-tsc` / `eslint --max-warnings 0` / `stylelint` / `vitest` + 覆盖率 70/60/70/70）。
2. 新增 `tests/component/ember-segmented.spec.ts` 覆盖 §3.2 四格；`square-page` / `post-card` / `comment-list` /
   `post-detail` / `post-compose` 既有用例**保留且不放宽**（只换定位符；弹窗换 Dialog 后要保留「取消则不删除、确认才删除」两条断言）。
3. 无裸值：本单触及文件 `grep -nE "#[0-9a-fA-F]{3,8}|rgba?\(|hsla?\(|--motion-|--ease-out|--color-text[123]|--color-bg-(page|card)|--radius-card"` 为空。
4. e2e 契约不破：`.post-card`、`.app-empty`、`.photo-grid__input`、发帖页「发布」的可访问名保持可用。
5. CI 的 `web` 与 `Web E2E` 两轨绿（axe 扫广场页）。
6. PR 写 `Closes #<issue>`，按模板四问写；插画来源注明复用 App 资产。

## 7. 评审问题与拍板（本会话代拍，2026-11-30）

| # | 问题 | 结论 | 理由 |
|---|---|---|---|
| 1 | 标题「广场」是否改「回声」？ | **改** | §9.1 统一命名；App E-5.5 已同样处理，两端要一致 |
| 2 | 卡片容器是否新增组件？ | **只加 `.ember-card` 类**，不建 `EmberCard` | 它就是 `EmberFormCard` 去掉标题区；建第二个卡组件会让两边取值漂移。W-5.6 再评估是否合并 |
| 3 | 删除确认是否换掉 `window.confirm`？ | **换**成 Dialog（危险描边 + 明确动词「删除」） | §9.3 明确要求破坏性操作用 Dialog；`window.confirm` 在深色与字号缩放下不可控 |
| 4 | 头像 36 / 24 这两档怎么办？ | 收敛到规范档位：卡内 40、楼中楼 28 | §8.2 头像只有 28/32/40/48/56/96；不在档位上的值属裸值 |
| 5 | `AppToast` 一起换吗？ | **不换**（同 W-5.2） | tokens 缺 `overlay.on` 配对，先加 token 属 `flow` 栈 |
| 6 | 二级列表页（收藏 / 我的动态 / 点赞列表）本单做吗？ | **不做**，归 W-5.6 | 它们是列表页，复用本单的 `PostCard` 与 `.ember-card` 即可，单独一单更好审 |

## 8. 遗留（不在本单）

1. `AppToast` 仍是心跳视觉 → W-5.6（需先给 `design/tokens` 补 `overlay.on`）。
2. `PhotoGrid`（发帖图片格）内部视觉 → W-5.5；本单只保证它周围的表单是 Ember。
3. `FavoritesPage` / `MyPostsPage` / `PostLikesPage` → W-5.6。
4. 举报弹窗（`AppReportDialog` 一类）内部视觉 → W-5.6；本单只把「举报」入口换成文字按钮。
5. 大图查看器（image viewer）的视觉未纳入本单：它是浮层，规范 §8.3 未覆盖 → 记为「W-5.6 与 Toast 一起处理」。
