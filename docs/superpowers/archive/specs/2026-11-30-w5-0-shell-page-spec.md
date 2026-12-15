# W-5.0 页面规格：Web 壳与侧栏 —— 侧栏 Ember 化、四个一级入口对齐、图标体系落地

> **立项**：2026-11-30 · **状态**：page spec，**已确认**（2026-11-30 由 root 会话按主人「修改由 root 会话审核合并、无需经手」的授权代拍，结论见 §7）
> **上游**：[Ember 规范](../../specs/2026-11-23-ui-redesign-ember-design.md) v1.1 §4 / §5 / §6 / §7.4 / §8.2 / §8.3 / §8.4 / §9.1 / §12
> **实施计划**：[E-5 逐页迁移](../../plans/2026-11-23-ui-redesign-ember.md) Web 线（插在 W-5.1 之后、W-5.2 之前）
> **对照物**：App 侧 E-5.1「底栏 shell + 四个 tab 骨架」（[#476](https://github.com/shiliu153/chatapp/pull/476)）
> **栈**：`web`

---

## 1. 目标

Web 是**单窗口 + 左侧栏**的形态（没有底栏、没有 push 栈），所以「壳」这一单要解决三件事：
**侧栏 Ember 化**、**四个一级入口的名字与图标对齐 §9.1**、**图标体系落地一处**（后续五单全靠它）。

**为什么要单独立一单**：App 线是 E-5.1 先做壳（底栏），W-5.x 原本直接从页面开始 —— 但 Web 的壳
（`layouts/DesktopShell.vue` + `components/AppSidebar.vue`）是**每个页面都在里面渲染**的东西，
不先做它，后面每一单的截图基线都在变。同时它顺带解决一个所有页单都会卡的问题：**Web 没有图标库**。

| 文件 | 现状 | 本单做什么 |
|---|---|---|
| `components/AppSidebar.vue` | emoji 图标（❤️💬🌟🙂⚙️）+ 「发现 / 消息 / 广场 / 我的」 | 换 Phosphor 图标 + 名称对齐 + Ember 选中态与角标；**props / emit API 一行不改** |
| `layouts/DesktopShell.vue` | 壳：侧栏 + 内容区 | 只补内容区背景与溢出规则（`surface.page`） |
| **新增** `components/icons/` | 无图标体系（现用 emoji 与零散内联 SVG） | Phosphor 图标的小型内联组件 + `README.md`（来源 / 许可 / 添加方式） |
| **新增** `components/ember/EmberNavItem.vue` | 无 | 侧栏导航行（图标 + 标签 + 角标 + active），供侧栏与后续页单复用 |

用户可见的变化：

| # | 变化 | 从 → 到 |
|---|---|---|
| 1 | **一级入口名称** | 发现 / 消息 / 广场 / 我的 → **遇见 / 对话 / 回声 / 我**（§9.1；路由 `name` 不变） |
| 2 | **图标** | emoji（❤️💬🌟🙂⚙️）→ **Phosphor**（`heart` / `chat-circle` / `waves` / `user` / `gear`，未选中 Regular → 选中 Fill） |
| 3 | **选中态** | `--tint-brand` 淡底 + 品牌色字（心跳口径）→ **朱砂药丸行**：`color-mix` 12% 底 + 图标 Fill + 文字 w600 `brand.default`（取值见 §3.3） |
| 4 | **未读角标** | `AppBadge` | `EmberBadge`（`brand.default` 底 + `brand.on` 字 11/w700 + `radius.pill`，≥100 显示「99+」） |
| 5 | **品牌行** | 「♥ 心跳」文本 | Phosphor `heart` **Fill + `brand.default`** + 产品名走 `Fraunces` / `text-subtitle` 17 `text.primary`（**产品名不改**，规范 §15 未决） |
| 6 | **拖拽手柄** | hover 一层灰 | 1px `border.divider` 竖线，hover/focus 时 `brand.default` 40%（`color-mix`）；**几何与拖拽行为不变** |
| 7 | **动效** | `--motion-fast` + `ease-out` | §7.4 的 `fast` 档（150ms）；reduced-motion 下 120ms linear |

**明确不在本单**：

- 任何页面内部视觉（W-5.1 起逐页）；
- 侧栏宽度几何（唯一来源是 `web/src/layout.ts` 与 `tests/unit/layout-consistency.spec.ts`，**不动**）；
- 路由表与跳转逻辑（`name` 一律不改，避免破坏 e2e 与既有测试）；
- 移动端（`MobileGuard` 不动）。

## 2. 层级形态（§9 信息架构）

Web 的一级入口就是侧栏四行（+ 底部「设置」与「我」），没有别的层级：

- 侧栏**常驻**，内容区单栏滚动；二级页（动态详情、聊天、设置子页…）在内容区内换路由，**侧栏高亮其所属一级入口**（`currentSection` 逻辑保留）。
- 图标-only 模式（窄窗自动收起，`layout.ts` 决定）保留：只显示图标 + `title`/`aria-label`，角标缩成圆点。
- 不做顶部栏、不做面包屑。

## 3. 用的组件（§8）

### 3.1 新增 `web/src/components/icons/`（图标体系，**不新增 npm 依赖**）

- 形态：每个图标一个极小的函数式组件（`IconHeart.vue` 等），内容是**原始 SVG path** + `currentColor`，
  `width/height` 走 prop（默认 20），`aria-hidden="true"`（图标是装饰，语义由按钮的 `aria-label` 承担）。
- 来源：[Phosphor Icons](https://phosphoricons.com)（MIT），**只搬本单与后续页单实际用到的**，一个图标一个文件。
- `README.md` 必写：来源链接、许可证（MIT 原文要点）、当前已搬的图标清单、怎么加新图标（抄 path 不改形状、`weight` 用 Regular/Fill 两份）、以及「**不要再引 npm 图标包**」的理由（依赖锁变动 + 整包体积）。
- 本单至少需要：`heart`、`chat-circle`、`waves`、`user`、`gear`、`caret-left`（后续二级页返回用）、`funnel`（发现页筛选用）。
  Regular 与 Fill 各一份（Fill 用于选中态）。

### 3.2 新增 `components/ember/EmberNavItem.vue`

| prop | 取值 | 说明 |
|---|---|---|
| `to` | 路由 `name` | 渲染成 `RouterLink` |
| `icon` | 图标组件 | 未选中用 Regular，`active` 时换 Fill |
| `label` | 文案 | 图标-only 模式下不渲染，改 `aria-label` + `title` |
| `active` | boolean | 选中态 |
| `badge` | number \| undefined | `EmberBadge` 包在里面；0 不渲染 |
| `iconOnly` | boolean | 与侧栏 `iconOnly` 同义 |

- 行高 44（≠ 触控下限，热区整行 ≥44 满足 §8.4 Web 口径）、圆角 `radius.md`、内边距 `space-8`、图标与文字间距 `space-8`。
- `active` 时 `aria-current="page"`；图标-only 时整行 `aria-label`。

### 3.3 规范未覆盖的一处取值（§12 的「最接近复用」）

侧栏没有 `bottom nav` 那样的悬浮胶囊，但它是**同一个语义**（一级导航的选中态）。
按 §12 的顺序处理（先挑最接近的 token 复用、实现时注明），取值如下，**不新增 token**：

| 元素 | 取值 |
|---|---|
| 行 default | 底透明、字 `text.primary`、图标 `text.secondary` |
| 行 hover | 底 `surface.sunken` |
| 行 active | 底 `color-mix(in srgb, var(--color-brand-default) 12%, transparent)`、字 `brand.default` w600、图标 **Fill + `brand.default`** |
| 角标 | `EmberBadge`：`brand.default` 底 + `brand.on` 字 11/w700 |
| 侧栏容器 | `surface.card` + 右 1px `border.divider`；**深色无阴影**（§5.3） |
| 品牌行 | 图标 Fill `brand.default` + 产品名 `font-display` 17/1.35 `text.primary` |

> 这条口径在 PR 与代码注释里都要写一句「规范 §8.3 只给了底栏胶囊，Web 侧栏按最接近的语义复用同一组 token」，
> 便于 W-5.6 收尾时回填规范 §18（Web 派生口径）。

## 4. 状态清单

| 元素 | 状态 | 口径 |
|---|---|---|
| 导航行 | default / hover / active | 见 §3.3；切换 `fast` 档 |
| 导航行 | focus-visible | 2px `brand.default` 焦点环 + 2px 间隔（§8.4） |
| 导航行 | icon-only | 只渲染图标并居中；`title` + `aria-label` 同文案；角标缩成 8px 圆点（数量不显示，`aria-label` 里给「N 条未读」） |
| 未读角标 | 0 / 1–99 / ≥100 | 0 不渲染；≥100 显示「99+」；数字不跟随字号缩放（`micro` 档固定） |
| 底部「我」行 | default / hover / active | `EmberAvatar` 28 + 昵称（`text-body`）；`active` 同导航行 |
| 拖拽手柄 | default / hover / dragging | 1px 竖线 `border.divider`；hover 与拖动中 `brand.default` 40%；`aria-label="调整侧栏宽度"` |
| 深色 | — | 侧栏 `surface.card` + 右描边；**不用阴影** |
| reduced-motion | — | 过渡 120ms linear，无位移无缩放 |

## 5. 空态与错误态

侧栏没有数据态，只有两个**降级**：

| 场景 | 形态 |
|---|---|
| 资料未拉到（昵称 / 头像为空） | 底部行显示「我的资料」+ 首字头像（`EmberAvatar` 占位），不报错、不弹 Toast（现状语义保留） |
| 未读数缺失 | 不渲染角标（不显示 0） |

## 6. 验收

### 6.1 worker 自证

1. `scripts/verify.sh web` 末尾输出（`vue-tsc` / `eslint --max-warnings 0` / `stylelint` / `vitest` + 覆盖率门槛）。
2. `tests/component/app-sidebar.spec.ts` 与 `tests/component/mobile-guard.spec.ts`、`tests/unit/layout-consistency.spec.ts` **保留且不放宽**；新增 `tests/component/ember-nav-item.spec.ts`（覆盖 §4 每一格）+ 一个「icon-only 模式仍可被读屏定位」的断言。
3. 无裸值：本单触及文件里
   `grep -nE "#[0-9a-fA-F]{3,8}|rgba?\(|hsla?\(|--motion-|--ease-out|--tint-brand|--hover-overlay|--radius-chip|--color-text[123]|--color-bg-card"` 为空。
4. 图标来源可追溯：`components/icons/README.md` 存在且列出已搬图标；每个图标文件头注释写明「Phosphor / MIT / 形状未改」。
5. `package.json` / `package-lock.json` **零改动**（本单不引依赖）。
6. CI 的 `web` 与 `Web E2E` 两轨绿（`Web E2E` 的 axe 会扫到侧栏所在的四个页面）。
7. PR 写 `Closes #<issue>`，按模板四问写。

### 6.2 合并前由 root 会话做的事

- Windows 侧 `npm run dev`，截图：侧栏 明 / 暗 ×（展开 / 图标-only）+ 选中态 + 未读角标 + 拖拽手柄 hover，共 6 张；
- axe 复跑；逐行审 diff（有没有偷偷改 `layout.ts` 几何、有没有把 e2e 选择器改软、图标 path 是否被改形状）。

## 7. 评审问题与拍板（本会话代拍，2026-11-30）

| # | 问题 | 结论 | 理由 |
|---|---|---|---|
| 1 | 是否单独立「壳」单（而不是塞进 W-5.2 发现页）？ | **单独立 W-5.0** | 侧栏是每页共用的壳；塞进发现页会让那单同时动 shell 与卡面，回滚粒度变粗 |
| 2 | 图标怎么来（npm 包 vs 手搬 SVG）？ | **手搬 Phosphor SVG 成内部组件，零新依赖** | 只用 7 个图标，引包会把几百个图标塞进产物，且依赖锁变动属「永远不算低风险」 |
| 3 | 一级入口是否改名（发现/消息/广场/我的 → 遇见/对话/回声/我）？ | **改名**，路由 `name` 不动 | §9.1 已把四个 tab 定名；App 侧 E-5.1 已按此交付，两端要一致 |
| 4 | 选中态怎么表达（规范只有底栏胶囊）？ | 复用同组 token：药丸行 + 12% 朱砂底 + Fill 图标（§3.3） | §12「先挑最接近的 token 复用 → 实现时注明」，且不新增 token |
| 5 | 侧栏宽度几何是否一起调？ | **不动** | 它由 `layout.ts` + `layout-consistency.spec.ts` 双向锁定，属功能参数不是视觉取值 |
| 6 | 拖拽手柄是否补键盘操作？ | **本单不补**，只加 `aria-label` | 属于交互能力新增，需单独设计与测试；列为遗留 |

## 8. 与后续 Web 单的接口

- **图标体系是公共资产**：W-5.2–W-5.6 一律 `import` `components/icons/`，不得再写 emoji 或散落内联 SVG；
  需要新图标就按 README 加一个文件（形状不改）。
- **`EmberNavItem` 是后续「二级页返回」的邻居**：`caret-left` 图标本单先搬进来，W-5.6 的二级页统一壳直接复用。
- **遗留**：侧栏拖拽手柄的键盘可操作性（ArrowLeft/Right ± 步进 + `aria-valuenow`）另开一单；
  W-5.6 收尾时把 §3.3 的口径回填进 Ember 规范 §18（Web 派生口径），并删除 `ember-compat.css` 里
  `--radius-chip` / `--tint-brand` / `--hover-overlay` 等已无引用的别名。
