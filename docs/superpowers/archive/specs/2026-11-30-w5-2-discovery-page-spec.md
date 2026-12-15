# W-5.2 页面规格：Web「遇见」（发现）页 —— 卡面、滑卡、筛选、今日精选与配对编排

> **立项**：2026-11-30 · **状态**：page spec，**已确认**（2026-11-30 由 root 会话按主人「修改由 root 会话审核合并、无需经手」的授权代拍，结论见 §7）
> **上游**：[Ember 规范](../../specs/2026-11-23-ui-redesign-ember-design.md) v1.1 §4 / §5 / §6 / §7.1–7.4 / §8.2 / §8.3 / §8.4 / §9.1 / §9.2
> **实施计划**：[E-5 逐页迁移](../../plans/2026-11-23-ui-redesign-ember.md) Web 线（第三个工作面）
> **对照物**：[E-5.2 遇见页](2026-11-24-e5-2-discovery-page-spec.md)（App 侧，同一页）
> **栈**：`web`

---

## 1. 目标

把 Web 的「遇见」页从「旧布局 + 新色值」迁到 Ember：**卡面 + 滑卡 + 操作钮 + 筛选 + 今日精选 + 我的配对 + 空态**，
配对编排单独一单（见 §6 的拆单）。业务逻辑零改动：`stores/discovery`、`stores/likes`、`stores/visits`、
`swipe.ts` 的方向判定、额度与撤销窗口的语义一行不动。

| 文件 | 现状 | 做什么 |
|---|---|---|
| `discovery/DiscoveryPage.vue` | 自绘筛选胶囊、`AppSkeleton`、`AppEmpty` + emoji | 换 Ember 组件与空态 |
| `discovery/CandidateCard.vue` | 3:4 卡、`--radius-discovery-card`、`--gradient-heart` 兜底、emoji 无 | 换 token 与取值 |
| `discovery/SwipeDeck.vue` | 拖拽 + ✕ / ♥ emoji 圆钮（56） | 换 `EmberActionButton` + Phosphor |
| `discovery/UndoButton.vue` | 自绘 SVG 倒计时环 + ↺ 字形 | 环色换 `brand.default`，字形换 Phosphor |
| `discovery/DailyStrip.vue` | 6 张迷你卡、`--text-emoji` 兜底 | 迷你卡换 Ember 取值 |
| `discovery/MatchesList.vue` | `AppAvatar` + tag chip + 「加载更多」 | 换 `EmberAvatar` / `EmberChip` / 文字按钮 |
| `discovery/TopEntry.vue`（+ `LikesEntry` / `VisitsEntry`） | emoji ♥ / 👁 + `AppBadge` | 换 Phosphor + `EmberBadge` |
| `discovery/DiscoveryFilterPanel.vue` | 自绘 `div[role=dialog]` + `AppInput`/`AppButton` | 挂 `primevue/dialog` + `EmberField` / `EmberButton` |
| `discovery/MatchMoment.vue` | 居中面板 + ♥ emoji | **W-5.2b** 单独一单（§6） |

用户可见的变化：

| # | 变化 | 从 → 到 |
|---|---|---|
| 1 | **喜欢钮** | 白底 emoji ♥、hover 变红 → **`brand.default` 实底 + Phosphor `heart` Fill 24 + `emberGlow`**（§8.2 主按钮语义的圆形变体） |
| 2 | **跳过钮** | 白底 emoji ✕ → `surface.card` + 1px `border.divider` + Phosphor `x` 24 `text.tertiary`，按压 `scale .97` |
| 3 | **卡面圆角与层级** | `--radius-discovery-card`（兼容层本地值） → **`radius.xl`(24)** + `overlay.scrim` 底部渐变叠字（§8.2 卡片） |
| 4 | **卡面兜底** | `--gradient-heart` 渐变 + `--text-emoji` 大字符 | `surface.sunken` 底 + 昵称首字 `title` 24 `text.tertiary`（**内容占位**，不是空态插画） |
| 5 | **筛选入口** | 自绘胶囊（兼容层别名一堆） | **`EmberChip`**（未选 `surface.sunken`+`text.secondary`；生效时 `brand.default`+`brand.on`）+ Phosphor `funnel` |
| 6 | **筛选面板** | 自绘遮罩层 + `AppInput`/`AppButton` | `primevue/dialog` + `.ember-dialog-panel`（480 / `radius.lg` / 内边距 24 / 深色描边）+ `EmberField` / `EmberButton` |
| 7 | **空态 / 错误态** | `AppEmpty` + emoji 🫧 / `AppErrorView` | **`EmberEmpty`** + unDraw 插画（明暗各一份，见 §3.3）+ 主按钮 |
| 8 | **骨架** | `AppSkeleton` 520 高 | 卡面形骨架：`radius.xl` + `surface.sunken`，透明度 .5↔1、1.2s |
| 9 | **入口与配对区** | emoji 图标 + `AppBadge` / `AppAvatar` | Phosphor + `EmberBadge` / `EmberAvatar` |
| 10 | **动效** | `--motion-base` + `ease-out` | §7.4 的 `standard`（滑卡回弹）/`fast`（按压）；reduced-motion 降级 |

**明确不在本单**：`PhotoGrid` / `TagPicker`（W-5.5）、`LikesPage` / `VisitsPage`（W-5.6）、`AppToast`（见 §8 遗留）、
配对编排（W-5.2b）、`stores/**` 与接口。

## 2. 层级形态（§9.1 / §9.2 / §9.3）

- 「遇见」是**一级页面**，渲染在侧栏壳里（W-5.0 交付）；本单不动 shell。
- **筛选** → **模态弹层**（Web 无底部 sheet）：`primevue/dialog` + `.ember-dialog-panel`，`:modal`、可 Esc 关闭、遮罩点击关闭（与协议闸门不同 —— 筛选是可取消的操作）。
- **配对成功** → **不是页面**（§9.2），是覆盖层编排（W-5.2b）；结束后落到「我的配对」区与对话页顶部。
- **卡 → 资料页**：现有 `DailyStrip` 与卡面点击都是普通路由跳转，本单不新增 Hero 转场（Web 无共享元素转场的既有实现）。

## 3. 用的组件（§8）

### 3.1 复用 W-5.1 已交付的组件层

`EmberButton`（主 / 次 / 文字 / 危险）、`EmberField`、`EmberFormCard`（本单不用）、`ember-components.css`
的动效四档 / 焦点环 / `emberGlow` / 深色分支 —— **全部直接 import，不许复制粘贴**。

### 3.2 本单新增（五个组件，落在 `web/src/components/ember/`，后续页单复用）

| 组件 | 说明 | 取值 |
|---|---|---|
| `EmberActionButton.vue` | 圆形动作钮（`size: 56 \| 64`），slot 放图标，`variant: 'primary' \| 'neutral'` | primary：`brand.default` 实底 + `brand.on` 图标 + `emberGlow`；neutral：`surface.card` + 1px `border.divider` + `text.tertiary`；pressed `scale .97` + 光晕降至 50%；disabled：`surface.sunken` + `text.tertiary` + 无光晕无按压；loading 保持底与图标 + 16 转圈 |
| `EmberChip.vue` | 可点胶囊（`selected` 决定选中态），`as` 支持 `button`/静态 | 未选 `surface.sunken` + `text.secondary`；选 `brand.default` + `brand.on`；disabled `surface.sunken` + `text.tertiary` |
| `EmberAvatar.vue` | 纯展示头像：`size: 28\|32\|40\|48\|56\|96`、`src`、`name`、`online?`、`glow?` | 圆形；无图用首字 + `surface.sunken` 底 + `text.secondary`；在线点直径 11（小场景 8）+ `status.success` + 2px `surface.card` 描边（呼吸只在 `online` 且 `prefers-reduced-motion: no-preference` 时）；`glow` = 2.5px `brand` 环（新配对） |
| `EmberBadge.vue` | 数字角标 | `brand.default` 底 + `brand.on` 字 11/w700 + `radius.pill` + min 18×18；0 不渲染；≥100「99+」；`micro` 档不跟随字号缩放 |
| `EmberEmpty.vue` | 空态 / 错误态：插画 + 标题 + 说明 + 可选主按钮 slot | 插画 72–96 + 标题 `subtitle` 17/w600 + 说明 13 `text.secondary`；**禁止灰色图标占位** |

### 3.3 插画资产（`web/public/illustrations/`）

复用 App 侧同一批 unDraw 导出物（同一张图、同一配色，两端视觉一致），**不要重新导出**：

从 `app/assets/illustrations/` 复制 4 个文件到 `web/public/illustrations/`：
`discovery_empty_light.png`、`discovery_empty_dark.png`、`discovery_load_failed_light.png`、`discovery_load_failed_dark.png`。
同目录加 `README.md`：写明来源（unDraw 免署名）、出处（沿用 `app/assets/illustrations/README.md` 的表格与配色口径）、
以及「明暗各一份，因为 unDraw 默认深墨落在深色底上约 1.6:1」。页面按 `[data-theme]` 与系统偏好两条路径选图（与 `tokens.generated.css` 同构）。

### 3.4 图标（`web/src/components/icons/`，W-5.0 建）

本单需补三个：`sparkle`（今日精选）、`eye`（谁看过我）、`arrow-counter-clockwise`（撤销）。
按该目录 `README.md` 的方式加：只搬 path、不改形状、Regular 与 Fill 按需。已有的 `heart` / `x` / `funnel` 直接用。

### 3.5 页面到组件

| 页面元素 | 用什么 | 取值 |
|---|---|---|
| 卡面 | `CandidateCard`（改造） | 圆角 `radius.xl`；底部 `linear-gradient(transparent → overlay.scrim)`；昵称 `title` 24 **Fraunces** `overlay.on`；年龄 / 城市 `caption` 13 `overlay.on` 90%；简介 `caption` 13 85%；标签 `micro` 11 + `overlay.on` 22% 底 + `radius.pill` |
| 在线点 | 卡面右上角 | 直径 11 + `status.success` + 2px `surface.card` 描边；**必须同时有可读语义**（现成的 `aria-label="在线"`）——颜色不是唯一线索（§8.4） |
| 喜欢 / 跳过 | `EmberActionButton` 56 | 见 §3.2；图标 24 |
| 撤销 | `UndoButton`（改造） | 48 圆钮；倒计时环 `brand.default` 进度 + `border.divider` 底环；字形换 Phosphor `arrow-counter-clockwise` 20；`secondsLeft<=0` 或 `busy` → disabled |
| 筛选入口 | `EmberChip` + `IconFunnel` 16 | 未生效 = 未选中；生效 = 选中（文案仍是「筛选」，`aria-label` 补「已生效」） |
| 筛选面板 | `primevue/dialog` + `.ember-dialog-panel` | 年纪两个 `EmberField`（`type=number`）+ 城市 `EmberField` + `TagPicker`（不动）+ 错误文案 13 `status.danger` + 底部 `EmberButton`（次「重置」/ 主「应用」） |
| 今日精选 | `DailyStrip`（改造） | 区块标题 `subtitle` 17/w600 + `IconSparkle` 16 `brand.default`；迷你卡 `radius.md` + `surface.card` + `elev.1`（深色 1px 描边）+ 底部 scrim 叠字（名称 `caption` 13 白 700） |
| 我的配对 | `MatchesList`（改造） | 标题 `subtitle` 17/w600；行内 `EmberAvatar` 48 + 昵称 `caption`；共同标签 `EmberChip`（静态、小号）；「加载更多」= `EmberButton variant="text"` |
| 顶部入口 | `TopEntry`（改造） | Phosphor 图标 20 + 文案 `caption` 13 + `EmberBadge`；热区 ≥44×44 |
| 空 / 错误 / 骨架 | `EmberEmpty` / 卡面形骨架 | 见 §5 |
| Toast | **保持 `AppToast` 现状** | 见 §8 遗留（tokens 缺 `overlay.on` 配对，不在本单造临时值） |

## 4. 状态清单

| 元素 | 状态 | 口径 |
|---|---|---|
| 卡面 | default | 照片 cover + 底部 scrim 叠字；`radius.xl` |
| 卡面 | pressed / 拖拽中 | `scale .98`（`fast`）；拖拽中 transform 不接管（见下） |
| 卡面 | 无照片 / 图片失败 | `surface.sunken` + 昵称首字（`title` 24 `text.tertiary`） |
| 卡面 | 在线 | 见 §3.5；呼吸动画只在 `no-preference` 下跑 |
| 滑卡 | 拖拽中 | `translateX + rotate(Δx/24deg)`（保留现有手感），**transition: none** |
| 滑卡 | 松手回弹 / 换卡 | `--ember-duration-standard` + `--ember-ease-standard` |
| 滑卡 | reduced-motion | 不做位移与旋转：松手即判定，卡片直接换下一张（`transform: none`） |
| 喜欢钮 | default / pressed / disabled（额度用完）/ loading | 见 §3.2；`disabled` 时 `aria-label` 补「今日额度已用完」（沿用现状文案） |
| 跳过钮 | default / pressed / disabled（`submitting`） | 同上 |
| 撤销钮 | countdown / busy / expired | 见 §3.5；`aria-label` 带剩余秒数（沿用现状） |
| 筛选入口 | 未生效 / 生效 / focus-visible | `EmberChip` 两态 + 焦点环 |
| 筛选面板 | default / 校验失败 / 关闭 | 年龄区间非整数 / 越界 / 下限>上限 → 面板内 13 `status.danger` 文案，**不发请求**（现状语义） |
| 今日精选 | 有数据 / 空 / 失败 | 空与失败**整块不渲染**（保持现状，它是加餐） |
| 我的配对 | 有数据 / 加载更多中 / 空 | 空整块不渲染（现状） |
| 空态 | 候选耗尽（筛选生效 / 未生效两种文案） | `EmberEmpty` + 插画 + 说明；筛选生效时文案与「重置筛选」出口 |
| 错误态 | 拉取失败 | `EmberEmpty` 错误形态 + 「重试」主按钮（沿用 `apiMessageOf` 文案） |
| 骨架 | 加载中 | 卡面形骨架，不遮住顶部入口与筛选行（现状） |
| 深色 | — | 卡片与迷你卡改 1px 描边、无阴影；操作钮同理 |
| reduced-motion | — | 全部过渡 120ms linear，无位移无缩放 |

## 5. 空态与错误态

| 场景 | 形态 |
|---|---|
| 候选耗尽 + 无筛选 | `EmberEmpty`：`discovery_empty` + 「附近的卡都滑完了」+ 「过一会儿再来看看，或者去广场逛逛」 |
| 候选耗尽 + 有筛选 | `EmberEmpty`：`discovery_empty` + 「这个范围里暂时没人」+ 「把年龄、城市或标签放宽一点」+ 主按钮「重置筛选」 |
| 拉取失败 | `EmberEmpty`：`discovery_load_failed` + 后端文案 + 主按钮「重试」 |
| 今日精选失败 | 整块不渲染（不展示错误） |
| 我的配对为空 | 整块不渲染 |

## 6. 拆单

| 单 | 内容 | 为什么拆 |
|---|---|---|
| **W-5.2a** 发现主流程 | §1 表格里除 `MatchMoment` 的全部文件 + §3.2 五个组件 + §3.3 插画 + §3.4 三个图标 | 组件层补货 + 9 个页内文件，已经是一单的上限 |
| **W-5.2b** 配对编排 | `MatchMoment.vue`：`emberGlow` 径向扩散 + 双方 `EmberAvatar` 96 相向碰撞 + 粒子 + 「去聊天/继续滑」；可点击任意处跳过；reduced-motion 直接呈现完成帧 | 它是唯一的「情感时刻」编排（§7.2 第 3 条），动效用例与验收方式都和主流程不同；混在一单里既压不住 diff 也测不清 |

**顺序**：W-5.2a → W-5.2b（b 消费 a 交付的 `EmberAvatar` / `EmberActionButton`）。

## 7. 评审问题与拍板（本会话代拍，2026-11-30）

| # | 问题 | 结论 | 理由 |
|---|---|---|---|
| 1 | 是否拆成 a/b 两单？ | **拆** | 见 §6；App 侧 E-5.6 也是这么拆的 |
| 2 | 空态插画：复用 App 的 PNG 还是给 Web 重新导出？ | **复用同一批 PNG** | 两端视觉必须一致；unDraw 免署名，重导出只会漂移配色 |
| 3 | 筛选面板用底部 sheet 还是居中弹层？ | **居中弹层**（480 / `radius.lg`） | Web 是桌面端，没有底部 sheet 的形态；与协议闸门共用 `.ember-dialog-panel` |
| 4 | `AppToast` 是否一起换？ | **不换**，留给 W-5.6 | 规范 §8.3 的 Toast 要「scrim 底 + `overlay.on` 字」，而 `design/tokens` 里没有 `overlay.on` 这一对（passThrough 文件顶部已注明该缺口）；要么先加 token（`flow` 栈），要么继续用现状 —— 本单不造临时值 |
| 5 | 喜欢钮要不要做成 64？ | **56**，与跳过钮同径 | 现状两钮同径；改成一大小会动布局，属视觉重构而非迁移 |
| 6 | 「遇见」这个页面名是否落到 Web 标题？ | **页面内不新增标题** | Web 的一级页在侧栏壳里，页面自身没有 h1（现状）；改名在 W-5.0 的侧栏里已覆盖 |

## 8. 验收（每单各自跑，输出贴 PR 正文）

1. `bash scripts/verify.sh web`（`vue-tsc` / `eslint --max-warnings 0` / `stylelint` / `vitest` + 覆盖率 70/60/70/70）。
2. 新增组件各一份 `tests/component/ember-*.spec.ts`，覆盖 §3.2 与 §4 对应格；`discovery-page` / `candidate-card` /
   `swipe-deck` 等既有用例**保留且不放宽**（只允许跟着新 DOM 换定位符）。
3. 无裸值：本单触及文件里 `grep -nE "#[0-9a-fA-F]{3,8}|rgba?\(|hsla?\(|--motion-|--ease-out|--gradient-heart|--text-emoji|--radius-discovery-card|--color-text[123]|--color-bg-(page|card)"` 为空。
4. e2e 契约不破：`web/tests/e2e/` 依赖的选择器与文案（`.candidate-card`、`.app-empty`、`.photo-grid__input`、
   「喜欢」「不喜欢」的可访问名）保持可用；改 DOM 就同一次改动内改 helper，**不许删断言**。
5. CI 的 `web` 与 `Web E2E` 两轨绿（axe 会扫发现页）。
6. PR 写 `Closes #<本单号>`，按模板四问写；插画文件在 PR 里说明来源（复用 App 资产）。

## 9. 遗留（不在本单）

1. `AppToast`（撤销提示等）仍是心跳视觉 → W-5.6（需先给 `design/tokens` 补 `overlay.on` 配对）。
2. `TagPicker` / `PhotoGrid` 仍是心跳视觉 → W-5.5。
3. `LikesPage` / `VisitsPage` 两个二级列表页 → W-5.6。
4. 卡 → 资料页的 Hero 转场：Web 无共享元素转场实现，暂不做（不计入本批）。
5. `--radius-discovery-card` / `--space-section-gap` / `--overlay-on-photo` 等别名若在本单迁完后全仓零引用，同单从 `ember-compat.css` 删掉并在 PR 里列清单（判据同 W-5.1 §6.1 第 4 条）。
