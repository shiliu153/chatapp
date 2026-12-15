# W-5.1 页面规格：Web 准入 —— 登录、完善资料、协议闸门、强制更新

> **立项**：2026-11-30 · **状态**：page spec，**已确认**（2026-11-30 由 root 会话按主人「修改由 root 会话审核合并、无需经手」的授权代拍，结论见 §7）
> **上游**：[Ember 规范](../../specs/2026-11-23-ui-redesign-ember-design.md) v1.1 §4 / §5 / §7.3–7.4 / §8.2 / §8.3 / §8.4 / §9.3
> **实施计划**：[E-5 逐页迁移](../../plans/2026-11-23-ui-redesign-ember.md) Web 线第 1 单（W-5.1）
> **模板**：[E-5.6 二级页](2026-11-24-e5-6-secondary-pages-spec.md)（App 侧对照物，本单与它同口径）
> **栈**：`web`

---

## 1. 目标

把 Web 端**准入链路**（第一次看到产品的那四类页面）从「旧布局 + 新色值」迁到 Ember，
并**顺带落地 Web 端的 Ember 组件层**——W-5.2–W-5.6 五单只消费、不再各写一遍。
业务逻辑零改动：接口、store、路由、校验规则全部不动。

| 页面 / 文件 | 现状 | 本单做什么 |
|---|---|---|
| `features/auth/LoginPage.vue` | 手机号 + 验证码单页两步 | 换皮 + 组件化 |
| `features/auth/FormCard.vue` | 心跳期居中卡片（渐变主按钮的宿主） | **改名重写**为 `EmberAuthCard`（`components/ember/`），旧文件删除 |
| `features/onboarding/OnboardingPage.vue` | 完善资料表单 | 本页自带元素换皮；`PhotoGrid` / `TagPicker` **不动**（见 §8） |
| `features/legal/LegalGate.vue` | 自绘 `div[role=dialog]` | 换皮 + 改挂 PrimeVue `Dialog`（真焦点陷阱与 Esc 语义） |
| `features/legal/LegalPage.vue` | 协议 / 隐私正文页 | 换皮（排版页） |
| `features/app/ForceUpdate.vue` | 全屏版本拦截页 | 换皮 |

用户可见的变化（六条，逐条可对照验收）：

| # | 变化 | 从 → 到 |
|---|---|---|
| 1 | **主按钮** | 粉→橙渐变 + `--gradient-heart` → **`brand.default` 实底 + `brand.on` 字 16/w700 + 高 52 + `radius.pill` + `emberGlow`**（§8.2 主按钮）；全站无渐变 |
| 2 | **输入框** | 44 高、心跳描边 → **52 高 + `radius.md` + 1px `border.divider` + 内边距 16**；focus 2px `brand.default` + 2px 外扩 12%（§8.3 输入框） |
| 3 | **卡片** | `--shadow-card` + 20 圆角 → `surface.card` + `radius.lg` + `elev.1` + 内边距 20；**深色改 `border.divider` 描边、无阴影**（§5.3） |
| 4 | **字段错误** | 只有红字（无字段描边） → **2px `status.danger` 描边 + 字段下方 13 `status.danger` 文字**；`aria-invalid` + `aria-describedby` 指到文案 id（§8.3 输入框 error、§8.4「颜色不是唯一线索」） |
| 5 | **协议闸门** | 自绘遮罩层 → `border.divider` 分层的居中 Dialog + 原生复选框语义 + 焦点陷阱 |
| 6 | **动效** | `--motion-*` + `ease-out` → **§7.4 的 Web 映射档**（`fast`/`standard`/`gentle`/`effects`），`prefers-reduced-motion` 一律 120ms linear 淡入、无位移无缩放 |

**明确不在本单**：

- 五个主 tab 页与二级业务页（W-5.2–W-5.6）；
- `features/profile/PhotoGrid.vue` / `TagPicker.vue` 的内部视觉（随 W-5.5「我」迁）；
- 任何接口 / 后端 / token 改动（`design/tokens/*.json` 本单**一行不改**）；
- 移动端形态（仍由 `MobileGuard` 拦到引导页）。

## 2. 层级形态（§9.3）

Web 是**单窗口桌面端**，没有底栏与 push 栈，层级只表达「进不来 / 在流程里 / 进得来」：

| 页面 | 形态 | 依据 |
|---|---|---|
| 登录 | 全窗口居中卡片，`surface.page` 底 | 准入流程要专注，不做两栏 |
| 协议闸门 | **模态层**盖在登录之上（未同意前全站不可用） | 阻断性同意，不是可选步骤 |
| 完善资料 | 全窗口居中卡片（内容比登录长，允许纵向滚动） | 与 App 的「独立二级页」同构 |
| 协议 / 隐私正文 | 独立路由页，单栏阅读宽度 | 从闸门新窗口打开 |
| 强制更新 | 全窗口居中，**无任何出口** | 版本闸门 |

- **不用** sheet、不用侧栏、不做页面切换动画（浏览器导航本身就是切换）。
- 卡片宽度：`clamp(420px, 32%, 520px)`（沿用 Web 布局几何，见 §3 的 `--ember-form-*`）；
  窗口 < 560px 时降级为「左右 20 内边距 + 占满」——**但这不是移动端适配**，只是窄窗兜底。

## 3. 用的组件（§8）

### 3.1 新增：`web/src/components/ember/`（五个组件，W-5.2–5.6 复用）

| 组件 | 实现基座 | 覆盖的 §8.3 格子 |
|---|---|---|
| `EmberButton.vue` | `primevue/button`（unstyled，`pt` 已给常态） | 主 / 次 / 文字 / 危险 × default、pressed、focus-visible、disabled、loading |
| `EmberField.vue` | `primevue/inputtext` + `<label>` + 错误文案 | 输入框 default、focus、error、disabled（含 `aria-*`） |
| `EmberCheckbox.vue` | `primevue/checkbox` + `<label>` | 未选 / 选中 / focus-visible / disabled |
| `EmberRadioChip.vue` | 原生 `input[type=radio]`（视觉隐藏）+ `<label>` 胶囊 | Chip default / selected / disabled |
| `EmberAuthCard.vue` | `primevue/card`（unstyled）包一层准入页壳 | 卡片 default（+ 深色描边变体） |

**API 口径**（与存量 `AppButton` 的 props 对齐，便于后续页单替换）：

- `EmberButton`：`variant: 'primary'|'secondary'|'text'|'danger'`、`size: 'md'|'lg'`、`block`、`disabled`、`loading`、`type`。
- `EmberField`：`v-model`、`type`（`text`/`tel`/`date`/`numeric`）、`label`、`placeholder`、`maxlength`、`error`、`disabled`、`autocomplete`。
- `EmberCheckbox`：`v-model`、`label`、`error`（布尔性质的提示仍走**文字**，不是只变红）。
- `EmberRadioChip`：`v-model`、`name`、`options: {value,label}[]`。

### 3.2 新增：`web/src/styles/ember-components.css`（一张表，四个职责）

1. **动效映射**（§7.4）：`--ember-duration-fast|standard|gentle|effects` + `--ember-ease-*`；外加
   `prefers-reduced-motion` 全局降级块。
2. **焦点环**（§8.4）：`:focus-visible` = `outline: 2px solid var(--color-brand-default)` +
   `outline-offset: 2px`；**禁止** `outline: none` 无替代视觉。
3. **`emberGlow`**：`--ember-glow: 0 10px 24px color-mix(in srgb, var(--color-brand-default) 35%, transparent)`；
   深色模式（`#FF9370` 亮底 + `#1A0F0B` 深字）**取消光晕**，靠实底分层（§5.3「深色不用阴影」）。
4. **Web 布局几何**：`--ember-form-card-min: 420px` / `--ember-form-card-max: 520px` /
   `--ember-form-card-ratio: 32%` / `--ember-legal-max: 720px`（`ember-compat.css` 里同义的那几条随
   本单迁走后删除）。

硬约束（与 `ember-compat.css` 同口径，`stylelint` 的 `color-no-hex` / 单位规则会拦）：
本文件**不许出现写死的色值**（hex / `rgb()` / `hsl()`），只允许 `var(--…)` 与 `color-mix(… var(--…) …)`。

### 3.3 页面到组件的对应

| 页面元素 | 用什么 | 取值 |
|---|---|---|
| 登录标题「心跳」 | `EmberAuthCard` 的 `title` 插槽 | `font-display` (**Fraunces**) + `text-display`(32/1.15) + `text.primary`。**保留产品名不改**（规范 §15「品牌名与 logo 待定」，本单不新造标识、不加图形） |
| 登录说明「手机号登录，未注册将自动创建账号」 | 卡片 `description` 插槽 | `text-body` 15 + `text.secondary` |
| 手机号 / 验证码 | `EmberField` ×2 | §8.3 输入框；手机号 `type=tel inputmode=numeric maxlength=11`，验证码 `inputmode=numeric maxlength=6` |
| 「获取验证码 / N 秒后重发」 | `EmberButton variant=secondary size=lg` + 倒计时禁用态 | 见 §4 |
| 「登录」 | `EmberButton variant=primary size=lg block` | 52 / `radius.pill` / `emberGlow` |
| 协议闸门 | `primevue/dialog`（`:modal`、`:closable=false`、`:draggable=false`）+ `EmberCheckbox` + 主按钮 | 面板：`surface.card` + `radius.lg` + 宽 480 + 内边距 24；遮罩 `overlay.scrim`；标题 `text-title`(24) Fraunces |
| 完善资料字段（昵称 / 生日 / 城市 / 简介） | `EmberField` ×4（简介 `type=text`） | 同 §8.3 输入框 |
| 性别二选一 | `EmberRadioChip`（`role=radio`，原生控件） | Chip selected = `brand.default` + `brand.on` |
| TagPicker / PhotoGrid | **原样挂载**（W-5.5 迁） | 见 §8 已知中间态 |
| 「开始使用」 | `EmberButton variant=primary size=lg block` | 同主按钮 |
| 协议正文页 | 纯排版：`title` 24 Fraunces + `text-body` 15/1.55 + 段落间距 12 | 阅读宽 `--ember-legal-max`(720) 居中 |
| 强制更新页 | `title` 24 + `text-body` 15 `text.secondary` + 版本号 `text-caption` 13 `text.tertiary` + 下载入口 | 下载入口用**主按钮外观的 `<a>`**（`brand.default` 实底、高 52、`radius.pill`）；无 `download_url` 时只显示文案 |

## 4. 状态清单

| 页面 / 元素 | 状态 | 口径 |
|---|---|---|
| 登录卡片 | default | `surface.card` + `radius.lg` + `elev.1` + 内边距 20；卡片内纵向 gap 24 |
| 登录卡片 | 深色 | 无阴影：`surface.card` + 1px `border.divider` |
| 手机号字段 | focus | 2px `brand.default` 描边 + 2px 外扩 12% |
| 手机号字段 | error | 2px `status.danger` + 下方 13 红字（「请输入 11 位手机号」）+ `aria-invalid` |
| 验证码字段 | error | 同上（「请输入 6 位验证码」） |
| 获取验证码 | default / hover | 次按钮常态 / `surface.sunken` 底 |
| 获取验证码 | 倒计时（60s 或 `Retry-After`） | disabled：`surface.sunken` + `text.tertiary`，文案「N 秒后重发」，无光晕无按压 |
| 获取验证码 | sending | loading：尾随 16 转圈（`brand.default`），禁点击 |
| 登录 | submitting | loading：保持底与字 + 白转圈，禁点击（防重复提交） |
| 登录 | 全局失败 | 卡片内错误条：`status.danger` 字 13 + `tint` 底（`color-mix` 8%），**已填内容保留** |
| 完善资料 | loading | 骨架：`surface.sunken` 块，透明度 .5↔1、1.2s 循环（`primevue/skeleton` + pt） |
| 完善资料 | 提交失败 | 同上错误条；字段级校验若后端给到具体字段，落到对应字段的 error 格 |
| 性别 chip | default / selected / focus-visible / disabled | 未选 `surface.sunken` + `text.secondary`；选中 `brand.default` + `brand.on` |
| 协议闸门 | default | 未勾选也可点「同意并继续」——点了才给提示（**不要**把按钮预先禁用，键盘/读屏用户需要得到解释） |
| 协议闸门 | 未勾选点击 | 提示文字「请先阅读并同意以下文件」13 `status.danger`；复选框 `aria-invalid="true"`；焦点回到复选框 |
| 协议闸门 | Esc | **不关闭**（同意是阻断性的）；焦点困在层内，关闭后回到触发元素 |
| 协议闸门 | 已同意（版本内） | 整层不渲染（`isAgreed()` 语义不变，`LEGAL_VERSION` 升级后重新出现） |
| 强制更新 | default / 无下载链接 | 见 §3.3；无出口，不提供「跳过」 |
| 全部页面 | reduced-motion | 所有过渡 → 120ms linear，无位移无缩放 |
| 全部页面 | 明暗双模式 | 逐页各验一遍（`[data-theme='dark']` 与系统偏好两条路径） |

## 5. 空态与错误态

| 场景 | 形态 |
|---|---|
| 登录 / 完善资料 | 无空态（表单页） |
| 完善资料的照片格为空 | **沿用现状**（W-5.5 再迁），本单不做新空态 |
| 协议正文页 | 纯静态，无空态 |
| 网络错误 / 提交失败 | 卡片内错误条（§4），不弹全局 Toast（避免与表单错误重复播报） |
| 页面级异常（路由守卫失败等） | 沿用 `AppErrorView`，本单不改 |

## 6. 验收

### 6.1 worker 自证（必须贴进 PR）

1. `scripts/verify.sh web` 末尾输出（`vue-tsc` 零错误、`eslint --max-warnings 0`、`stylelint` 零告警、
   `vitest` 全绿且覆盖率门槛 70/60/70/70）。
2. **新增单测**（`tests/component/`）覆盖 §4 每一格：`ember-button` / `ember-field` / `ember-checkbox` /
   `ember-radio-chip` / `ember-auth-card` + `login-page` / `onboarding-page` / `legal-gate` / `legal-page` /
   `force-update` 的既有用例**全部保留且不得放宽**。
3. **无裸值**：本单触及的文件里 `grep -nE "#[0-9a-fA-F]{3,8}|rgba?\(|hsla?\(|--motion-|--ease-out|--gradient-heart|--color-text[123]|--color-bg-(page|card)"` 为空
   （`--gradient-heart` 与本单用到的心跳别名必须消失）。
4. **兼容层同步收缩**：本单迁走的旧别名若全仓已无引用，同一次改动内从 `ember-compat.css` 删掉那一行，
   并在 PR 正文列出「删了哪几行 / 为什么计数对得上」（判据：
   `grep -rho "var(--[a-z0-9-]*" web/src --include=*.vue --include=*.css | sort -u`）。**不要**整文件删除
   （W-5.2–5.6 还在用其余别名）。
5. **e2e 契约不破**：`tests/e2e/support/account.ts` 依赖的可访问名与占位文案必须保持可用 ——
   「手机号」「6 位验证码」占位、`获取验证码` / `登录` / `女生` / `开始使用` 的按钮名、`.legal-gate` 与
   `.legal-gate__submit` 选择器、`.photo-grid__input` / `.photo-grid__badge`。若确实要改名，**同一次改动内**
   更新 helper 并保持断言强度；不允许为了让 spec 变绿而删断言。
6. CI 的 `web` 与 `Web E2E` 两条轨必须绿（`Web E2E` 就是 axe 门禁：登录 / 完善资料 / 发现 / 广场四页零 critical）。
7. PR 描述按 `.github/pull_request_template.md` 四问写，并写 `Closes #<issue>`。

### 6.2 合并前由 root 会话做的事（不是 worker 的活）

- Windows 侧跑 `npm run dev`，用真浏览器按 §4 逐页截图：**4 页 × 明暗**，另加「错误态 / 倒计时 / 未勾选提示」三张；
- 复跑 axe（Playwright + `@axe-core`）确认零 critical；
- 逐行审 diff：组件 API 是否被「顺手扩了」、是否偷偷动了 `PhotoGrid` / `TagPicker` / 接口 / token、
  是否把断言写软了。

### 6.3 不得声称 ready

PR 由 root 会话审核后 squash 合并；worker 只交付「待审」状态。

## 7. 评审问题与拍板（本会话代拍，2026-11-30）

主人本轮授权：「所有的修改由你审核之后合并，无需我经手」。以下七条按规范与既有裁决推出，理由随附：

| # | 问题 | 结论 | 理由 |
|---|---|---|---|
| 1 | 是否新建 `components/ember/` 组件层？ | **新建 5 个**（Button/Field/Checkbox/RadioChip/AuthCard） | 与 App 的 `core/ui` 一一对应；否则 W-5.2–5.6 每页各写一遍 52 高按钮与焦点环。存量 `AppXxx` 保持不动，W-5.6 收尾时统一处置 |
| 2 | 登录页产品名「心跳」是否改？ | **不改**，只换字体与排版 | 规范 §15 明确「品牌名与 logo 另立设计任务」；本单不新造标识 |
| 3 | 是否拆单？ | **不拆**，一单一栈 `web` | 六页合计约 400 行存量代码 + 组件层约 400 行，diff 与审核都压得住；拆开会把「组件层谁先落地」变成新的协作问题 |
| 4 | `PhotoGrid` / `TagPicker` 是否同改？ | **不改**，明确列为已知中间态 | 它们同时服务「我的」页（W-5.5），在此处改等于让两单改同一批文件 |
| 5 | 协议闸门是否保留「点了才提示」而不是预先禁用按钮？ | **保留「点了才提示」** | 预先禁用会让键盘/读屏用户拿不到原因；App 侧 E-5.6 同口径 |
| 6 | Web 动效怎么落地（CSS 没有弹簧）？ | **规范升 v1.1 增 §7.4「Web 实现映射」**：spring 三档 → 时长 + 缓动，取值只在 `ember-components.css` 一处 | 纯 CSS 无法表达 damping/stiffness；不给映射，页面就会各自写 `ease-in-out` 散落一地，且 reduced-motion 无人统一降级 |
| 7 | 登录页是否改交互（拆两步 / 改成手机号+密码）？ | **不改**，只换皮 | 与 App E-5.6 的拍板第 3 条一致；交互改动不在视觉迁移范围 |

## 8. 与后续 Web 单的接口 / 已知中间态

- **组件层是公共资产**：W-5.2–W-5.6 一律 `import` `components/ember/`，不得复制粘贴；发现缺状态就先在本层补，
  再回来改本单的 §4（规范 §11.1 第 4 条：新场景先改文档）。
- **已知中间态（本单交付后仍存在的旧口径）**：
  1. `PhotoGrid` / `TagPicker`（完善资料页里的照片与标签）仍是心跳视觉 —— W-5.5 迁；
  2. `ember-compat.css` 仍在（其余页面的旧别名），随 W-5.x 逐单收缩，W-5.6 收尾时删除；
  3. 存量 `components/AppXxx`（按钮 / 输入 / 卡片…）在未被 W-5.x 替换前继续按旧口径工作。
- Web 线全部交付后，本目录（`specs/`）里 E-5 / W-5 系列与计划一并归档（`docs/superpowers/archive/`）。
