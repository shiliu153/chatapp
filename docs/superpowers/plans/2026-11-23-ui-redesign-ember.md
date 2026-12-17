# 实施计划：「余烬 Ember」接线与页面迁移

> **Spec**：[2026-11-23-ui-redesign-ember-design.md](../specs/2026-11-23-ui-redesign-ember-design.md)（v0.1，**2026-11-23 评审通过**）
> **Goal**：把已落地的 token 链路（E-1）接到两端，删掉双份手写，再按页迁移。
> **Architecture**：`design/tokens/*.json` → `scripts/design_tokens.py` → Dart / CSS 生成物；
> 页面只消费生成物与组件层，不出现裸值。
> **Global Constraints**：一单一条栈（跨栈回报拆单）；生成物禁手改；推之前该栈门禁必须绿；
> 不碰 `deploy/**`、`.github/**`、版本号、`flutter/`。
> **验收命令**：`scripts/verify.sh contract`（每条都跑）/ `scripts/verify.sh app` / `scripts/verify.sh web`

## 0. 已完成（E-1，2026-11-23）

- [x] `design/tokens/{primitive.color,semantic.light,semantic.dark,scale}.json`（DTCG）
- [x] `scripts/design_tokens.py`（`--write` / `--check`，纯标准库，字节级比对）
- [x] `scripts/design_contrast.py`（阈值从 spec §3.4 解析，双模式 19 对配对）
- [x] `scripts/design_spec_sync.py`（§3.2 / §3.3 的表 ↔ token **双向**比对，含透明度）
- [x] `design/contrast-pairs.toml`（配对映射）
- [x] 六道门禁注册（`contract-design-tokens` / `-tokens-selftest` / `-contrast` / `-contrast-selftest` /
      `-spec-sync` / `-spec-sync-selftest`）
- [x] 生成物已提交：`app/lib/core/theme/tokens.g.dart`、`web/src/styles/tokens.generated.css`、
      `design/tokens.resolved.json`
- [x] `scripts/verify.sh contract` 36 / 36 通过

---

## E-2 · `app` 栈：主题层换生成物 + 组件层重建 —— ✅ 已交付（2026-11-23，PR #470）

> **工单**：[#465](https://github.com/shiliu153/chatapp/issues/465)（会话内联交付后关闭；
> 原计划派给 worker，改为本机做完 —— 规范当时尚未评审，不宜派单）。

**目标**：`app/lib/core/theme/` 不再有手写色值；页面通过 `AppTokens` 取色，通过
`core/ui` 取组件。

### Task E-2.1 主题门面（不改任何页面）

- [x] 新增 `app/lib/core/theme/app_theme.dart`：把 `tokens.g.dart` 的 light / dark 两组
      常量组装成 `ThemeData`（`colorScheme` 手工构造，**不要用 `ColorScheme.fromSeed`** ——
      种子算法会生成规范里没有的颜色）。
- [x] 新增 `app/lib/core/theme/ember_theme_context.dart` + `theme_controller.dart`：
      按明暗模式取 token 与 `ThemeMode`。
- [x] `MaterialApp` 同时挂 `theme` 与 `darkTheme`，`themeMode` 走上面那个。

### Task E-2.2 组件层

- [x] 新增 `app/lib/core/ui/`，按 spec §8 实现：`EmberButton`（主/次/文字/危险 + 五态）、
      `EmberField`、`EmberCard`、`EmberAvatar`（在线点 / 新配对光晕）、`EmberBadge`、
      `EmberSheet`、`EmberToast`、`EmberEmpty`、`EmberSkeleton`，外加 `EmberPressable` /
      `EmberGlow` / `EmberComponentSizes` 等基件。
- [x] 每个组件的每种状态都有 golden 或 Semantics 断言（`app/test/core/ui/`）。

### Task E-2.3 删除手写 token

- [x] 删除 `app/lib/core/theme/app_colors.dart` 等心跳期色值常量文件（保留 `tokens.g.dart`）。
- [x] `grep -rn "0xFF" app/lib --include=*.dart` 除 `tokens.g.dart` 外为空
      （仅剩 `im/upload_idempotency.dart` 的位掩码，非色值）。

> **注意**：E-2 不迁移任何页面视觉 —— 那是 E-5 的事。本单只换了底座，页面此刻处于
> 「旧布局 + 新色值」的中间态。

---

## E-3 · `web` 栈：PrimeVue unstyled 接线 —— ✅ 已交付（2026-11-23，PR #468）

> **工单**：[#466](https://github.com/shiliu153/chatapp/issues/466)（会话内联交付后关闭，原因同 E-2）。

### Task E-3.1 样式入口

- [x] `web/src/main.ts` 引入 `tokens.generated.css`（`ember-compat.css` 承接旧变量名）。
- [x] 删除 `web/src/styles/tokens.css`；`web/tests/unit/tokens.spec.ts` 改为「生成物存在 +
      带 `--color-brand-default` + 明暗键集一致」的轻量断言。

### Task E-3.2 PrimeVue

- [x] 装 `primevue`（unstyled 模式）并在入口 `app.use(PrimeVue, { unstyled: true })`。
- [x] `web/src/styles/primevue-pass-through.ts`：把组件段的 `pt` 映射到
      `tokens.generated.css` 的 CSS 变量（**只引用变量，不写值**）。
- [x] Tailwind v4 `@theme` 转发成语义工具类。

### Task E-3.3 无障碍门禁

- [x] `web` 加 `@axe-core/playwright` 冒烟：主流程页面零 critical。
      **已落地（2026-11-23，随 [#468](https://github.com/shiliu153/chatapp/pull/468)）** ——
      `web/tests/e2e/support/a11y.ts` 提供 `expectNoCriticalA11y`，`ci-smoke.spec.ts` 在
      登录 / 完善资料 / 发现 / 广场四页各扫一次；只卡 `critical` 档，`serious` 里的配色对比度
      归 `scripts/design_contrast.py` 管（避免两份阈值）。

---

## E-4 · `docs` 栈：转正与归档 —— ✅ 已交付（2026-11-23）

- [x] spec 头部 `v0.1 评审通过` → `v1.0 生效`（并补版本变更记录）。
- [x] 旧规范 `git mv docs/superpowers/specs/2026-09-15-ui-design-language-design.md docs/superpowers/archive/specs/`（**文件名与内容不改**，只把顶部作废横幅改成「已归档」）。
- [x] 同一次改动内改引用：`CLAUDE.md` 的 UI 规则段（双轨 → 单轨）、`AGENTS.md` 的 App 行与 §二 token 条目、
      `docs/standards/sources-of-truth.md` §2.5、`docs/pitfalls/README.md` 与 `frontend.md`、`docs/superpowers/README.md`，
      以及三份 archive 文档里指向旧路径的相对链接。
- [x] `python scripts/docs_index.py --write` + `python scripts/facts.py --write`。
- 验收：`scripts/verify.sh contract` 39 / 39 绿。

**前置已满足**：spec §12 的三项 v1.0 生效条件 —— token 链路落地 ✅ + 门禁全绿 ✅ +
首个页面按新规范交付并通过验收 ✅（E-5.1 底栏 shell，[#476](https://github.com/shiliu153/chatapp/pull/476)，2026-11-23 模拟器手测通过）。

---

## E-5+ · 逐页迁移（每页一单，`app` 或 `web`）

两条线分开排：**App 线（E-5.x）与 Web 线（W-5.x）各自一单一栈**，互不阻塞。

### App 线（`app` 栈）

| 单 | 状态 |
|---|---|
| E-5.1 底栏 shell + 四个 Tab 骨架 | ✅ [#476](https://github.com/shiliu153/chatapp/pull/476)（2026-11-23） |
| E-5.2 遇见（发现）页 | ✅ [#495](https://github.com/shiliu153/chatapp/pull/495)（2026-11-24） |
| E-5.3 对话页（会话列表 + 聊天页） | ✅ [#501](https://github.com/shiliu153/chatapp/pull/501)（2026-11-24） |
| E-5.4 我的 + 资料页（含 Hero 三条入口） | ✅ [#510](https://github.com/shiliu153/chatapp/pull/510)（2026-11-24） |
| E-5.5 回声（广场）页 + 动态详情 | ✅ [#511](https://github.com/shiliu153/chatapp/pull/511)（2026-11-24） |
| E-5.6 二级页（拆 a/b/c/d 四单） | ✅ a 准入 [#512](https://github.com/shiliu153/chatapp/pull/512)（2026-11-25）· b 设置 [#516](https://github.com/shiliu153/chatapp/pull/516) · c 表单 [#517](https://github.com/shiliu153/chatapp/pull/517) · d 列表 [#515](https://github.com/shiliu153/chatapp/pull/515)（2026-11-28 合，均过模拟器手测） |

顺序按「用户停留时长 × 改动面」：

1. ~~底栏 shell + 四个 Tab 骨架~~ ✅
2. ~~发现页（滑卡、操作钮、Hero 到资料页）~~ ✅
3. ~~消息页 + 聊天页（气泡、输入栏、时间条）~~ ✅
4. ~~我的 + 资料页~~ ✅
5. ~~回声（广场）页~~ ✅
6. 二级页（登录 / 引导 / 设置 / 编辑资料）—— 拆四单，进行中

### Web 线（`web` 栈）

**现状（2026-12-03 收口：W-5.1–W-5.6c 已全部交付）**：`main` = `ad8a9a4`。过渡期的
`ember-compat.css`（70 条旧别名）与 10 个存量组件（9 个 `App*.vue` + `OnlineDot.vue`）已随 W-5.6c 删除，
`AppSidebar.vue` 按拍板保留（内容早已 Ember 化，只在文件头注明原因）；`var(--旧别名)` 在 `src/**` 里
一条引用都不剩。裸 hex 早在 2026-11-28 的 Web 裸值门禁（[#538](https://github.com/shiliu153/chatapp/pull/538)）清零（`stylelint` 的 `color-no-hex` +
单位规则常驻 `web` 轨）；axe 门禁随 E-3.3 落地。

| 单 | 交付 |
|---|---|
| W-5.1 准入（登录 / 完善资料 / 协议闸门 / 强制更新 + 组件层） | [#545](https://github.com/shiliu153/chatapp/pull/545) |
| W-5.0 壳与侧栏（Phosphor 图标体系 + 四个一级入口对齐） | [#549](https://github.com/shiliu153/chatapp/pull/549) |
| W-5.2a 遇见页主流程 | [#555](https://github.com/shiliu153/chatapp/pull/555) |
| W-5.2b 配对编排 | [#559](https://github.com/shiliu153/chatapp/pull/559) |
| W-5.3 回声（广场） | [#560](https://github.com/shiliu153/chatapp/pull/560) |
| W-5.4a 对话（会话列表 + 搜索） | [#563](https://github.com/shiliu153/chatapp/pull/563) |
| W-5.4b 聊天页主体 | [#571](https://github.com/shiliu153/chatapp/pull/571) |
| W-5.5a 我 + 资料 | [#564](https://github.com/shiliu153/chatapp/pull/564) |
| W-5.5b 设置七页 | [#576](https://github.com/shiliu153/chatapp/pull/576) |
| W-5.6a token 口径整改（`docs`） | [#569](https://github.com/shiliu153/chatapp/pull/569) |
| W-5.6b 二级与公共组件 | [#577](https://github.com/shiliu153/chatapp/pull/577) |
| W-5.6c 拆脚手架 | [#579](https://github.com/shiliu153/chatapp/pull/579) |

**W-5.4c 没有单独成单**：它原本是「贴纸面板 + `ChatMoreMenu`」的收尾，两件事在 W-5.4b 里一起收掉了
（`ChatMoreMenu` 长在聊天页头部，留到 c 会让同一屏新旧两套浮层混排）。

顺序同样按「停留时长 × 改动面」，每单一页 spec 一单工单：

1. **W-5.1 登录 + 引导**：`auth/LoginPage`、`auth/FormCard`、`onboarding/OnboardingPage`、
   `legal/LegalGate`、`legal/LegalPage`、`app/ForceUpdate` —— **page spec 已定稿**（2026-11-30，
   [W-5.1 准入页规格](../archive/specs/2026-11-30-w5-1-auth-page-spec.md)），同单先落地 Web 组件层
   `web/src/components/ember/`（五个组件）+ `ember-components.css`，W-5.2–5.6 只消费
2. **W-5.0 壳与侧栏**（编号先于 5.1，**执行顺序排在 5.1 之后**）：`layouts/DesktopShell`、
   `components/AppSidebar` + 新增 `components/icons/`（Phosphor 内联组件，**零新依赖**）与
   `EmberNavItem`；四个一级入口改名对齐 §9.1（发现/消息/广场/我的 → 遇见/对话/回声/我，路由 `name` 不动）。
   spec：[W-5.0 壳与侧栏规格](../archive/specs/2026-11-30-w5-0-shell-page-spec.md)。**为什么补这一单**：
   App 线是 E-5.1 先做壳，Web 线原本直接从页面开始，而侧栏是每页都在里面渲染的东西 ——
   不做它，后面每单的截图基线都在变；顺带解决「Web 没有图标库」这个所有页单都会卡的问题
3. **W-5.2 发现（遇见）**：`discovery/DiscoveryPage`、`CandidateCard`、`SwipeDeck`、`MatchMoment`、`DailyStrip`、
   `UndoButton`、`MatchesList`、`TopEntry`（+`Likes/VisitsEntry`）、`DiscoveryFilterPanel` —— **page spec 已定稿**
   （2026-11-30，[W-5.2 遇见页规格](../archive/specs/2026-11-30-w5-2-discovery-page-spec.md)），**拆两单**：
   **W-5.2a 主流程**（含新增 `EmberActionButton` / `EmberChip` / `EmberAvatar` / `EmberBadge` / `EmberEmpty`
   + 复用 App 的 unDraw 插画 + 三个 Phosphor 图标）→ **W-5.2b 配对编排**（`MatchMoment` 的 `emberGlow`
   扩散与碰撞，动效验收方式与主流程不同，混一单压不住）。`LikesPage` / `VisitsPage` 两个二级列表页归 W-5.6
   （与 App E-5.2 同口径）
4. **W-5.3 回声（广场）**：`square/SquarePage`、`PostCard`、`PostDetailPage`、`CommentList`、`PostComposePage` ——
   **page spec 已定稿**（2026-11-30，[W-5.3 回声页规格](../archive/specs/2026-11-30-w5-3-square-page-spec.md)）：
   标题改「回声」对齐 §9.1、卡容器只加 `.ember-card` 类（不建第二个卡组件）、删除确认换 Dialog、
   头像 36/24 收敛到规范档位；`Favorites/MyPosts/PostLikes` 三个二级列表页归 W-5.6
5. **W-5.4 对话**：`chat/ChatsPage`、`ConversationRow/Menu`、`SearchPage`、`ChatPage`、气泡 / 输入栏 / 语音 / 弹窗 ——
   **page spec 已定稿**（2026-11-30，[W-5.4 对话页规格](../archive/specs/2026-11-30-w5-4-chat-page-spec.md)），**拆三单**：
   **a 会话列表 + 搜索** → **b 聊天页主体**（气泡 / 输入栏 / 语音 / 表情 / 图片查看器 / 批量选择）→
   **c 收尾**（贴纸面板与 `ChatMoreMenu`，与 W-5.6 合并评估）。**不做左右分栏**（属 IA 与状态机改动，记入遗留）
6. **W-5.5 我**：`profile/MyProfilePage`、`UserProfilePage`、`ProfileEditPage`、`PreferencePage`、`PhotoGrid`、`TagPicker`、
   `ProfileVoiceCard` + `settings/` 七页 —— **page spec 已定稿**（2026-11-30，
   [W-5.5 我页规格](../archive/specs/2026-11-30-w5-5-profile-settings-page-spec.md)），**拆两单**：
   **a 我 + 资料**（含 `PhotoGrid` / `TagPicker` 改名重写为 `EmberPhotoGrid` / `EmberTagPicker`，了结 W-5.1 起的中间态）
   → **b 设置七页**；同批落地 `.ember-page-header`（§9.4 二级页 shell）与 `EmberSettingsTile` / `EmberSwitch`
7. ~~**W-5.6 二级与公共（收尾）**~~ ✅ **三单全部交付**：通知 / 统计 / 喜欢我的人 / 谁看过我 /
   收藏 / 我的动态 / 点赞列表、举报弹窗、被顶下线遮罩、`MobileGuard`、`dev/ComponentsPage`。
   page spec：[W-5.6 收尾规格](../archive/specs/2026-11-30-w5-6-final-cleanup-page-spec.md)。
   **a `docs`** token 口径整改（`overlay.on` 早在 [#475](https://github.com/shiliu153/chatapp/pull/475) 就已存在，只需改 §8.3 里写错的
   `surface.scrim`；[#569](https://github.com/shiliu153/chatapp/pull/569)）→ **b `web`** 页面与公共组件（`EmberToast` / `EmberKickedOverlay`；
   [#577](https://github.com/shiliu153/chatapp/pull/577)）→ **c `web`** 删 `ember-compat.css`（70 条别名）与退役 10 个存量组件（[#579](https://github.com/shiliu153/chatapp/pull/579)）。
   顺序没有反：6c 是纯删除，最后单独一单。收口判据见 spec §7

每单固定验收：`scripts/verify.sh web` 绿（含 `stylelint` 裸值门禁）+ axe 零 critical（`Web E2E` 轨）+
真浏览器明暗截图。**2026-11-30 起 Web 线的审核与合并由 root 会话做**（主人授权「无需经手」）：
worker 只交付待审 PR，不声称 ready。App 侧口径不变（UI 可见改动的 PR 一律 draft，等模拟器验收）。

开工前先按 spec §11.3 写一页纸 page spec（目标 / 层级形态 / 用的组件 / 状态清单 / 空态与错误态），
评审通过再开工单 —— 否则第一单就没有「新规范下的验收基线」。

---

## 执行记录

- 2026-11-23：E-1 按「流程自身的自证手段」例外**在会话内联交付**（worker 没有门禁就无从自证）。
  六道门禁进 `scripts/gates.toml`，`scripts/verify.sh contract` 38 / 38 通过。
- 2026-11-23：E-2 / E-3 开成工单（[#465](https://github.com/shiliu153/chatapp/issues/465) /
  [#466](https://github.com/shiliu153/chatapp/issues/466)）后**改为会话内联交付**（规范当时仍是草案，
  派给 worker 等于按未定稿施工），分别落在 PR [#470](https://github.com/shiliu153/chatapp/pull/470) /
  [#468](https://github.com/shiliu153/chatapp/pull/468)，两条工单随之关闭。
- 2026-11-23：**规范评审通过**（主人审批 v0.1）→ 实施解封：本计划、spec §12 / §14 / §16、
  `docs/superpowers/README.md`、`docs/standards/sources-of-truth.md` §2.5、`CLAUDE.md` 的
  token 规矩段落同步改为「评审通过 / 实施期」。E-4 仍卡在「首个页面验收」，E-5 可开工。
- ~~遗留提醒：字体资产仍是 Space Grotesk 双份（`app/assets/fonts/*` ↔ `web/public/fonts/*`），
  Ember §4 的 Fraunces 标题字体没有落地~~ —— **已解决（2026-11-23 字体单）**：两端换成
  `Fraunces-Variable.ttf`（可变字体，字重走 wght 轴），Space Grotesk 三份静态字重删除，
  `web/tests/unit/fonts.spec.ts` 仍双向比对（现在还会断言旧字体确实没了）。踩坑见 spec §4.1。
- 2026-11-24：**E-5.2 遇见页 page spec 已拍板并合并**（[#486](https://github.com/shiliu153/chatapp/pull/486)），
  实现单 [#487](https://github.com/shiliu153/chatapp/issues/487) 已派给 worker。同一次改动把
  **Web 线（W-5.1–W-5.6）单独排期**（E-3 只接底座，页面仍是「旧布局 + 新色值」），并把 E-3.3 的
  过期勾回填 —— axe 冒烟其实随 [#468](https://github.com/shiliu153/chatapp/pull/468) 已落地
  （`web/tests/e2e/support/a11y.ts`，登录 / 完善资料 / 发现 / 广场四页零 critical），此前标着「未做」。
- 2026-11-24：**App 线五单连交付** —— E-5.2 [#495](https://github.com/shiliu153/chatapp/pull/495)、
  E-5.3 [#501](https://github.com/shiliu153/chatapp/pull/501)、E-5.4 [#510](https://github.com/shiliu153/chatapp/pull/510)、
  E-5.5 [#511](https://github.com/shiliu153/chatapp/pull/511)（E-5.1 已于 11-23 交付）。每单都过
  `verify.sh app` + golden + Semantics + `app-ui`（真模拟器），由本机会话逐单审核 diff 后合并。
  过程中沉淀的三条口径写在这里，后续页单照做：
  ① **临时产物不许进提交**（`tmp_*` / `scratch_*`，E-5.2 与 E-5.3 各出现过一次，靠审核抓）；
  ② **组件级 golden 里带 `Image.asset` 的，`pumpScene` 必须先 `precacheImage`**，否则截到的是「图还没出来」那一帧
     （E-5.5 的空态 golden 就这么漏了插画，返工一次）；
  ③ **跨页 Hero 的骨架也要带同名 tag** —— Hero 只在 push 后下一帧扫一次，资料页首帧是 loading 骨架，
     骨架不带 tag 就「有 tag 但不飞」（E-5.4 发现并写了用例钉住）。
- 2026-11-24：E-5.6 拆四单后，**a 准入**（[#512](https://github.com/shiliu153/chatapp/pull/512)）落地了三个公共组件
  `EmberPageScaffold` / `EmberSettingsTile` / `EmberDialog`，b/c/d 直接复用。同单还修了
  `EmberField` 一个真实缺陷：聚焦时才包一层 `Container` 会让内层 `TextInputConnection` 重建、
  同页第二个字段 `enterText` 静默丢字（真机丢 IME 组字）。另发现 `EmberButton` 读屏标签念两遍
  （`EmberPressable` 的 Semantics 与内层 `Text` 各贡献一份），已开组件单
  [#513](https://github.com/shiliu153/chatapp/issues/513) 单独修。
- 2026-11-28：**App 线 E-5.6 收口** —— b 设置 [#516](https://github.com/shiliu153/chatapp/pull/516)、
  c 表单 [#517](https://github.com/shiliu153/chatapp/pull/517)、d 列表 [#515](https://github.com/shiliu153/chatapp/pull/515)
  三单合并。合并前做了**主人在场的模拟器验收**（`emulator-5554` / Pixel_7 / Android 17）：
  三支本地合成临时分支构建 debug 包、登录真实生产后端逐页手点，覆盖通知 / 收藏 / 我的动态 / 点赞 /
  聊天搜索 / 设置六页 / 编辑资料（含空昵称与未满 18 两条校验的红字 + 描边）/ 偏好 / 深色整轮。
  结论:三单视觉与交互符合 Ember;**未验**的是发帖页与照片格的滚动区（golden 与用例已覆盖取值）。
  同轮还确认了 [#513](https://github.com/shiliu153/chatapp/issues/513) 那条读屏缺陷的真实表现:
  真机上 `全部已读` / `退出登录` 这类 Ember 按钮的标签确实是「动词 + 换行 + 动词」。
- 2026-11-30：**Web 线开工** —— W-5.1 准入页 page spec 定稿（
  [W-5.1 准入页规格](../archive/specs/2026-11-30-w5-1-auth-page-spec.md)），同批把 Ember 规范升到 **v1.1**
  （新增 §7.4「Web 实现映射」：CSS 没有弹簧，spring 三档 → 时长 + 缓动四档，取值收敛到
  `web/src/styles/ember-components.css` 一处，并保留 `prefers-reduced-motion` 降级）。
  口径变更一处：**Web 线的审核与合并改由 root 会话做**（主人当轮授权「修改由你审核后合并、无需经手」），
  worker 仍只交付待审 PR；App 侧「draft + 等模拟器验收」不变。
  同时订正本节 Web 线的过期描述：裸 hex 早在 2026-11-28 的 Web 裸值门禁（[#538](https://github.com/shiliu153/chatapp/pull/538)）
  就清零了，不是「还剩 CandidateCard / DailyStrip 各一处」。
- 2026-12-03：**Web 线收口** —— 五单连交付：W-5.4b [#571](https://github.com/shiliu153/chatapp/pull/571)、W-5.5b [#576](https://github.com/shiliu153/chatapp/pull/576)、
  W-5.6b [#577](https://github.com/shiliu153/chatapp/pull/577)、W-5.6c [#579](https://github.com/shiliu153/chatapp/pull/579)，加之前已完成的 W-5.6a [#569](https://github.com/shiliu153/chatapp/pull/569)。均由 root 会话逐单审 diff 后
  squash 合并（CI 全绿 + 本地 `verify.sh web` 6/6）。W-5.1–W-5.6c 至此全部交付。
  过程中沉淀五条口径，后续页单照做：
  ① **临时产物不许进提交**（`tmp_*` / `scratch_*`）—— W-5.6b 把 `gen_web_schema.py` 中断残留的
  `web/src/api/tmpt54p0x2f.d.ts` 提交了，靠评审抓出来；根因是该脚本用
  `NamedTemporaryFile(delete=False, dir=web/src/api)` + `finally` 删除，SIGTERM 不执行 `finally`。
  ② **worker 的 `git fetch` 可能仍停在旧 `origin/main`**：W-5.5b 因此在 PR 里写下「#571 尚未合并、
  无法消费 `.ember-bubble`」，其实合并时早已可用 —— 派单评论里要点名「先 fetch 再对齐」。
  ③ **worker worktree 的文件权限是 `0600`**（worker 进程 umask 0077）：`docker-compose.ci.yml` 把
  `chatapp/db_setup_ci.sql` 挂进 `docker-entrypoint-initdb.d` 后 mysql 容器读不了、直接 exit 1。
  在 worktree 里跑 `verify.sh backend` 前先 `chmod 644`。
  ④ **全量 vitest 在本机（20 核）会偶发红**，每次换一条不同的 spec（`legal-gate` / `preference-page` /
  `feedback-page` / `chat-page` 的撤回用例）：单文件跑 6/6 全绿、CI 同 SHA 也绿、隔一次重跑全量也绿
  —— 是跨文件时序干扰，不是回归。**判回归的口径是「同一套栈上 `main` 是否同样红」**。
  ⑤ **「旧别名清零」的判据是 `var(--旧别名)` 使用处为空**，不是字面 grep 为空：Tailwind v4 的
  `@theme` 键必须叫 `--text-<档>` / `--shadow-elevation-*` 才能生成工具类，那是 Ember 的**新**名字。
  已写进 W-5.6 spec §7 第 2 条。
- 2026-12-09：**W-5.4b 聊天页真栈验收补齐**(遗留项 494a8b3c)。栈:MySQL `13306` + Redis `16379` +
  Django `:8000` + Celery(`-Q critical,default,notify,bulk`)+ imserver 容器 `:9100/:9101` +
  `vite preview :4173`;两个浏览器上下文各登录一个账号、互滑配对后逐项截图(证据在
  `screenshots/w54b-verify` 分支)。结论:气泡三态(发送中 / 已发送 / 失败 `status.danger` 三角 + `重发`)、
  配对灰条居中、图片气泡 `radius.md` + 最大宽 72%、输入栏(图标 + 自动增高 textarea + 主按钮/空态禁用)、
  深色(对方气泡走 `surface.card`、分层靠描边不是阴影)、`对方正在输入…`(1.2s 内出现、空闲 13s 后消失)
  全部符合 §3.4 / §4。
  **本轮唯一踩坑不在页面里**:本地 `chatapp/.env` 的 `MEDIA_BASE_URL=http://10.0.2.2:8000`(模拟器口径)会让
  网页端把上传后的图片与头像解析成浏览器打不开的地址,图片气泡直接落进失败态;而且 **Django 与 Celery 两处都要
  同口径**(worker 是长跑进程,换口径必须重启)。判据与改法已写进
  `docs/pitfalls/web.md`「本地全栈跑网页端时 `MEDIA_BASE_URL` 必须是回环地址」;失败态那张截图就是被这个错
  地址真实拍到的,不是构造的。
- 2026-12-09：**App 主链路模拟器回归**（便签「模拟器回归：Ember 遇见页/语音/配对 + bot 全链路」的验收部分）。做法：
  `flutter build apk --debug --dart-define=API_BASE=http://10.0.2.2:8000/api/v1`（Windows 侧）→ `adb install -r` →
  `pm clear` 后全新登录（本地 dev 码 `123456`），另用一个种子号在库里「先喜欢我」把配对造出来。逐项截图（证据在
  `screenshots/app-regression` 分支）：
  | 项 | 结论 |
  |---|---|
  | 遇见页 | 今日精选卡 + 主卡（照片/昵称年龄/城市/简介/标签）+ 筛选 chip + 喜欢我的人徽标（1）都正常 |
  | 滑卡与配对 | 点喜欢后出配对情感时刻（双头像 + 「你们已互相喜欢」+ 同一城市），`去聊天` 直达会话 |
  | 聊天页（亮/暗） | 时间条 12 居中、配对灰条 **2 条**（一方向一条，与 #662 修完的口径一致）、自侧朱砂气泡 + 对方白/深卡气泡 + 两侧头像、输入栏图标与占位正常 |
  | 收发 | 自己发出即时上屏；另一侧用 `im/client.py::send_text` 发的消息**实时出现在会话里**（WS 下行通） |
  | 深色 | 遇见页与聊天页都正常：卡片靠描边分层、自侧气泡浅朱砂、无阴影 |

  **未验（如实记）**：① **语音消息** —— 模拟器没有可靠的麦克风输入源，录不到真实波形；② **bot 全链路** ——
  本地 `.env` 只有 `BOT_ENABLED=1` / `BOT_SECRET_KEY` / `BOT_QDRANT_URL`，**没有 LLM key**，模型调用必然失败，
  这一项只能在带凭据的环境（生产或专用本地栈）里验。两项都留在便签板上。
  另记一条环境口径：跑 App 手测时 Django 与 Celery 的 `MEDIA_BASE_URL` 都要切到 `http://10.0.2.2:8000`
  （模拟器访问宿主机的别名），否则 App 里的头像/图片全是裂图 —— 与 `docs/pitfalls/web.md` 那条网页端口径
  正好互为镜像，切换时**两个进程都要重启**。
- 2026-12-09：**bot 头像换图后的落地验收**（承接 #667：32 张占位图 → SFHQ 合成人脸）。做法与结论：
  1. `python manage.py bot_seed`（带 `MEDIA_BASE_URL=http://10.0.2.2:8000`）→ `原型:新建 16 / 头像同步 32 个文件`；
     `MEDIA_ROOT/bot/avatars/` 下 32 个文件确实被新图覆盖（8.2KB 占位图 → 24–48KB、1024×1024 WEBP）；
  2. `GET /api/v1/bots/recommended` 返回 `200`，`preview.avatar_url = http://10.0.2.2:8000/media/bot/avatars/guyan-1.webp`，
     直接 fetch 该地址 `200 / 28KB`（说明清单 → 媒体 → 接口这条链是通的）；
  3. App（Pixel_7 / `emulator-5554`，当前 `main` 的 debug 包）**遇见页确实长出 bot 入口卡**：头像就是新换的 `guyan-1`
     （韩闻笛 /「说话慢，但听得进去」）。截图见 `screenshots/bot-seed-verify` 分支。
  顺带确认一个**既有行为**（不是本轮引入的）:bot 探测不到模型时卡片显示「Ta 现在不在」且 `clickable=false` ——
  本地没有 LLM key，所以绑定→首轮问候这条链在本地走不通（绑定会被离线态拦住），这一步仍需带凭据的环境验。
  另外记一条操作顺序:换图后**先 seed 再进 App**，App 侧 `bots/recommended` 的 403/旧图会被页面状态缓存，
  重进页面不会自己刷新，杀进程重启即可看到新卡（本轮实测过一次）。

- 2026-12-10：**1.0.16 生产包模拟器回归**（便签「人验：真号登录网页端 + 模拟器走 Ember」的 App 半）。
  做法：取线上安装包 `https://chat.shiliu153.cn/chatapp-1.0.16.apk`（62,335,565 B，sha256 `e37e5f1a…`，
  与本机 `app-release.apk` 同尺寸）→ `adb uninstall` 后 `install -r` → `monkey` 启动 →
  用生产白名单里的测试号登录（固定验证码 `123456`）。逐项截图（证据在 `screenshots/app-1.0.16-ember` 分支）：
  | 项 | 结论 |
  |---|---|
  | 启动 → 用户协议与隐私政策 | 深色 Ember 落地：朱砂图标底、圆角卡片、`同意并继续` 朱砂主按钮、`不同意` 走描边次按钮 |
  | 登录页 | 标题走 display 字族；手机号框聚焦态是朱砂描边；点「获取验证码」后变成「57 秒后重发」——**不再报 1.0.14 的「网络不给力」**（缺 INTERNET 权限那处已修） |
  | 遇见 | 今日精选横滑卡 + 主卡（照片 / 昵称年龄 / 城市 / 简介 / 标签 chips）+ 筛选 chip + 喜欢我的人 / 谁看过我 + 底部四页签，选中态是朱砂胶囊 |
  | 回声 | 推荐 / 关注 tabs + 帖子卡（头像 / 昵称 / 日期 / 正文 / 图 / 赞与评论计数）都正常 |
  | 对话 | 会话列表 + 配对快捷条渲染正常；进会话后灰条「你们已解除配对」「你们互相喜欢了」、自侧朱砂气泡、`已读` 标记、**语音气泡**（播放键 + 波形 + 时长 2" + `1.0x`）齐全 |
  | 我 | 昵称 / ID / 性别 / 生日 / 城市 / 简介 / 标签 + 我的动态 / 我的收藏 |

  **语音**：点语音气泡后进度点移到尾端（截图 `07-voice-played.png`），说明播放链路被真实触发；
  **录制四态仍未验** —— 模拟器没有可靠麦克风输入源，需真机。
  **bot 全链路仍未验** —— 本次是生产真实账号，进 App 后没有 bot 会话（未绑定）；绑定 → 首轮问候 →
  多轮回复 → 解除绑定 需要在带 LLM 凭据的环境里做一次专项验证（生产已有 key，但会造真实 bot 会话与计费）。

  **一条待确认的视觉观察**（没改代码，先记下来）：消息页把「配对快捷条」贴在页标题正下方，
  与第一条会话行的间距偏小，于是同一时刻屏上出现两个「Bob」头像（快捷条一个、会话行一个），
  看起来像重复渲染。需要设计侧确认这是不是刻意为之。

- 2026-12-10（晚）：**bot 全链路的生产侧旁证**（补上一条「bot 全链路仍未验」里能只读取证的部分）。
  做法：在服务器上跑只读命令 `python manage.py bot_usage_report --days 30` 与 `bot_memory_audit`
  （cwd `/www/wwwroot/chatapp/chatapp`，venv `/www/wwwroot/chatapp-venv`）。实得：

  ```
  区间 2026-11-11 ~ 2026-12-10(共 30 天),1 行
  日期          bot  实例  轮次  输入 tokens  输出 tokens  失败
  2026-12-10  韩霁月  #1   2     211        411        0
  合计:轮次 2,输入 211,输出 411,失败 0,成本 未配置单价

  记忆抽检:近 7 天有对话的 1 个绑定
  [1/1] binding#1 用户#9 · 韩霁月(active)  最近对话 2026-12-10 22:00,窗口内用户轮次 2
    画像:空(没有任何白名单键) / 置顶 0 / 记忆 0 / 红旗:无
  ```

  **能证明什么**：生产上「绑定存在 → 有多轮往返 → 0 失败」这条链是通的（2 轮用户话
  「你叫啥」「吃了」都拿到了回复，共 411 输出 tokens），且记忆审计没报红旗。
  **不能证明什么**：① 解除绑定（该绑定仍 active，没人解过）；② 「输入中/已读」是否真的推到了客户端 ——
  imserver 的日志不记帧级事件（`docker logs imserver --since 6h | grep -c '"event":"typing"'` 与
  `read` 都是 0，没有可用的旁证），只能真机看；③ 语音消息（模拟器无麦克风）。
  另记一条数：30 天里只有 **1 个用户、2 轮** —— 这个量级不足支撑 P3 的情绪阶梯调优与人设 A/B，
  那两项继续等真实流量。
- 2026-12-16：**手测遗留三条全部通过**（主人手测确认）。① 浏览器手测 #844 网页端四个新交互：对话页
  快搜（昵称 / 完整聊天 ID）+ 未读 / 在线 / 有草稿筛选 + 清除筛选；「我的配对」弹窗搜索、翻页、点行
  进聊天；遇见页无结果空态（本次筛选条件 + 调整筛选 + 恢复我的偏好）；编辑资料页「预览公开资料」
  只显示公开字段与已过审照片 / 已就绪语音。② 网页端真号登录：白名单手机号获取验证码 → 登录 →
  进主界面。③ App 语音消息与 bot 全链路：语音消息录制 / 播放；绑定 → 首轮问候 → 多轮回复 →
  解除绑定。三条便签已勾掉。
- 2026-12-17：**1.0.17 装机手测直接通过**（主人手测确认）。补验 S11 草稿账号隔离（App #753 /
  Web #767）：换账号登录看不到上一账号的草稿、登回原账号草稿还在；旧格式草稿键登录时被清理。
  台账 S11 行转「已验」，便签已勾掉。
