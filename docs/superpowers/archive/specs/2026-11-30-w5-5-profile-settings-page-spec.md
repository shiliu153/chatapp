# W-5.5 页面规格：Web「我」—— 我的资料、资料编辑、照片/标签/语音与设置

> **立项**：2026-11-30 · **状态**：page spec，**已确认**（2026-11-30 由 root 会话按主人「修改由 root 会话审核合并、无需经手」的授权代拍，结论见 §8）
> **上游**：[Ember 规范](../../specs/2026-11-23-ui-redesign-ember-design.md) v1.1 §4 / §5 / §6 / §7.4 / §8.2 / §8.3 / §8.4 / §9.3 / §9.4
> **实施计划**：[E-5 逐页迁移](../../plans/2026-11-23-ui-redesign-ember.md) Web 线第 6 个工作面
> **对照物**：[E-5.4 我的 + 资料页](2026-11-24-e5-4-profile-page-spec.md) / [E-5.6 二级页](2026-11-24-e5-6-secondary-pages-spec.md)（App 侧）
> **栈**：`web`

---

## 1. 目标

把「我」这一条线迁到 Ember，并**了结两笔已知中间态**：`PhotoGrid` 与 `TagPicker`（W-5.1 起就挂着「仍是心跳视觉」的账）。
业务逻辑零改动：`stores/profile`、`api/users`、照片上传（含 9 张 / 5MB 护栏与 `bytes` 配额）、标签选择、
语音自我介绍（录制 30 秒）、主题切换、隐身浏览开关的请求口径全部不动。

**拆两单**（合计 15 个文件，一单审不动）：

| 单 | 覆盖 |
|---|---|
| **W-5.5a** 我 + 资料 | `MyProfilePage.vue`、`UserProfilePage.vue`、`ProfileEditPage.vue`、`PreferencePage.vue`、`PhotoGrid.vue`、`TagPicker.vue`、`ProfileVoiceCard.vue` |
| **W-5.5b** 设置 | `SettingsPage.vue`、`NotificationSettingsPage.vue`、`DevicesPage.vue`、`BlockedUsersPage.vue`、`AboutPage.vue`、`FeedbackPage.vue`、`DeleteAccountDialog.vue` |

## 2. 层级形态（§9.3 / §9.4）

- 「我」是一级页面（侧栏入口「我」）；资料编辑 / 偏好 / 设置各子页是**二级页**。
- **二级页统一 shell**（§9.4）：顶栏高 52、返回 `caret-left` 22、标题 `text-subtitle` 17/w600 **居中**、底 `surface.page`、
  滚动时加 `border.divider` 下边线；内容区水平内边距 20。落成 `.ember-page-header` 类（不是组件：它只有几个 div）。
- 别人的资料页（`UserProfilePage`）同样走二级页 shell，但**右侧多一个举报入口**（文字按钮）。
- 破坏性操作（注销账号）→ Dialog（§9.3 图标 + 明确动词，按钮实底在确认后）。

## 3. 用的组件（§8）

### 3.1 复用（已在 main）

`EmberButton`、`EmberField`、`EmberTextarea`、`EmberAvatar`、`EmberBadge`、`EmberChip`、`EmberEmpty`、
`EmberSegmented`、`EmberFormCard`、`EmberActionButton`、`components/icons/`、`ember-components.css`、`.ember-card`、`.ember-dialog-panel`、`.ember-popover`。

### 3.2 本单新增（W-5.5a 落地，W-5.5b 只消费）

| 东西 | 形式 | 取值 |
|---|---|---|
| `.ember-page-header`（类） | 二级页顶栏 | 高 52；返回图标 22 `text.primary`（热区 44）；标题 `text-subtitle` 17/w600 居中；滚动加下边线 |
| `EmberSettingsTile.vue` | 设置/列表行：`title` + `subtitle?` + 右侧 slot（值 / 开关 / 箭头） | 行高 68–76；按压 `surface.sunken`；disabled 文字 `text.tertiary`；箭头 `caret-right` 18 `text.tertiary` |
| `EmberSwitch.vue` | 开关（`primevue/toggleswitch` unstyled + 类） | 开：`brand.default` 轨道 + `brand.on` 滑块；关：`surface.sunken` 轨道；focus-visible 焦点环；disabled `text.tertiary` |
| `EmberPhotoGrid.vue` | 照片格（替换 `PhotoGrid` 的内部视觉） | 我方卡：3 列、`radius.sm`、`surface.sunken` 空位 + 加号；上传中骨架 + `aria-busy`（`api/users.uploadPhoto` 没有 progress 事件，**不伪造百分比**）；失败 `status.danger` 角标 + 点按重试；第一张标「主图」`micro` 11 |
| `EmberTagPicker.vue` | 标签多选（替换 `TagPicker` 的内部视觉） | 用 `EmberChip`（选中 `brand.default`），**纯流式排布**：标签池是后端给的扁平数据（`GET /users/tags` 只有 `id/name/icon`），App 侧 `TagSelector` 也是流式；**不做分组标题、不做「展开全部」折叠、不做数量上限**（`users/serializers.py::validate_tag_ids` 只校验 id 存在，凭空造上限等于新增业务概念） |
| 图标补三个 | `components/icons/`：`caret-right`、`pencil-simple`、`sign-out` | 按 README 加 |

> `EmberPhotoGrid` / `EmberTagPicker` 是**纯展示替换**：props / emits 与现有 `PhotoGrid` / `TagPicker` 一一对应，
> 页面侧只改 import。W-5.3 发帖页与 W-5.2a 筛选面板用的仍是旧组件，本单合并后**同一次改动内**把它们切到新组件
> （两处都是 `v-model` 直挂，切换成本极低）。

### 3.3 我的页（W-5.5a）

| 元素 | 用什么 | 取值 |
|---|---|---|
| 头像 hero | `EmberAvatar` **96** + 在线点 | §8.2 头像档位 |
| 昵称 / 副信息 | `text-title` 24 Fraunces / `caption` 13 `text.secondary`（年龄 · 城市 · 性别） | — |
| 简介 | `text-body` 15 `text.primary`；空时显示「还没写简介」`text.tertiary` | — |
| 资料不完整提示 | `.ember-card` + `status.warning` 图标 + 文案 + 主按钮「去完善」 | 沿用 `isIncomplete` 语义 |
| 我的照片 | 标题 `text-subtitle` 17/w600 + `EmberPhotoGrid` | — |
| 入口三连（编辑资料 / 想看谁 / 设置） | `EmberSettingsTile` ×3 + 图标 | §9.1 的 Hero 三条入口 |
| 资料编辑页 | `EmberFormCard` + `EmberField` ×4 + `EmberTextarea`（简介）+ `EmberPhotoGrid` + `EmberTagPicker` + `ProfileVoiceCard` + 主按钮 | 校验与提交口径不变 |
| 语音自我介绍 | `ProfileVoiceCard` 改造：`.ember-card` + 录制按钮（`EmberActionButton` primary，录制中变 `status.danger`）+ 30 秒倒计时 + 试听 / 删除（文字按钮 / 危险按钮） | 不改录制与上传逻辑 |
| 偏好页 | `EmberFormCard` + `EmberSegmented`（性别）+ 年龄区间两个 `EmberField` + 城市 `EmberField` + 主按钮 | — |
| 别人资料页 | 二级页 shell + `EmberAvatar` 96 + 照片格（只读）+ 标签 `EmberChip` + 举报文字按钮 + 底部主按钮（喜欢 / 打招呼按现状） | — |

### 3.4 设置页（W-5.5b）

| 元素 | 用什么 | 取值 |
|---|---|---|
| 标题 | `text-title` 24 Fraunces + 二级页 shell（返回 `caret-left`） | — |
| 分组标题 | `caption` 13 `text.tertiary` w600 | — |
| 设置行 | `EmberSettingsTile`（图标 + 标题 + 右侧箭头 / 值） | 行高 68–76、分隔线 `border.divider` |
| 隐身浏览开关 | `EmberSettingsTile` + `EmberSwitch` | 开关口径见 §3.2 |
| 外观（明 / 暗 / 跟随系统） | `EmberSegmented`（三档） | — |
| 通知设置 | `EmberSettingsTile` + `EmberSwitch` ×N | — |
| 设备管理 | `EmberSettingsTile`（设备名 + 最后活跃时间 + 「当前设备」标记 `EmberBadge`）+ 底部「一键全端下线」（危险按钮） | 保留 401+40101 语义 |
| 黑名单 | `EmberSettingsTile` + `EmberAvatar` + 「解除拉黑」文字按钮；空态 `EmberEmpty` | — |
| 关于页 | `.ember-card` + 版本号 `caption` + 检查更新 / 协议链接（文字按钮） | 版本号仍读 `appInfo.ts` |
| 反馈页 | `EmberFormCard` + `EmberTextarea` + 主按钮 | — |
| 注销账号 | 危险按钮 → Dialog（说明 + 输入手机号 `EmberField` + 「注销」（危险，确认后实底）/「取消」） | 不改二次校验逻辑 |
| 退出登录 | 危险描边按钮（现状位置） | — |

## 4. 状态清单

| 元素 | 状态 | 口径 |
|---|---|---|
| 设置行 | default / hover / disabled | `surface.sunken` / `text.tertiary` |
| 开关行 | on / off / disabled / 保存中 | 见 §3.2；保存中禁用并保持视觉 |
| 照片格 | 有图 / 上传中 / 失败 / 空位 / 超出上限 | 骨架 + 进度；失败重试；第 10 张时「加号」置灰并给出原因文案 |
| 标签选择 | 未选 / 已选 / 超上限 | 选中 `brand.default`；超上限时未选 chip 禁用并提示 |
| 语音卡 | 未录制 / 录制中 / 已录制 / 上传中 / 失败 | 录制中 `status.danger` 系视觉 + 计时；失败可重录 |
| 表单 | default / focus / error / 提交中 / 提交失败 | `EmberField` / `EmberTextarea` 四态；提交失败落字段或卡片内错误条 |
| 二级页 | default / 滚动 | 顶栏滚动加下边线 |
| 深色 | — | 卡片与行改描边、无阴影 |
| reduced-motion | — | 过渡 120ms linear |

## 5. 空态与错误态

| 场景 | 形态 |
|---|---|
| 我的照片为空 | 三个空位 + 「先传一张照片吧」说明（不整屏空态） |
| 黑名单为空 | `EmberEmpty` 的**纯文案变体**（`title` 17/w600 + 说明 13，不给插画）：App 侧没有「黑名单空」的插画，而规范禁止灰色图标占位 |
| 设备列表为空 | 纯文案「只有一个设备在线」或整块不渲染（极少见） |
| 页面加载失败 | `EmberEmpty` 错误形态 + 「重试」 |
| 保存失败 | 卡片内错误条（`status.danger` 13 + 8% 淡底） |
| 注销失败 | Dialog 内错误文案，不关弹窗 |

## 6. 验收（每单各自跑）

1. `bash scripts/verify.sh web`（`vue-tsc` / `eslint --max-warnings 0` / `stylelint` / `vitest` + 覆盖率 70/60/70/70）。
2. 新增 `tests/component/ember-{settings-tile,switch,photo-grid,tag-picker}.spec.ts` 覆盖 §4 对应格；
   `my-profile-page` / `profile-edit-page` / `preference-page` / `settings-page` / `devices-page` / `blocked-users-page` /
   `notification-settings-page` / `about-page` / `feedback-page` 既有用例**保留且不放宽**（只换定位符）。
3. 无裸值：触及文件 `grep -nE "#[0-9a-fA-F]{3,8}|rgba?\(|hsla?\(|--motion-|--ease-out|--color-text[123]|--color-bg-(page|card)|--radius-(card|input|chip)"` 为空。
4. e2e 契约不破：`.photo-grid__input` 与 `.photo-grid__badge` 必须仍然存在（`ci-smoke` 的完善资料流程靠它上传照片并等审）；
   设置页「退出登录」「注销账号」的可访问名保持可用。
5. CI 的 `web` 与 `Web E2E` 两轨绿。
6. PR 写 `Closes #<issue>`，按模板四问写。

## 7. 两处口径提醒

1. **`.photo-grid__input` / `.photo-grid__badge` 必须保留**（`EmberPhotoGrid` 复刻这两个类名）：`ci-smoke` 用它完成照片上传并等过审，
   删了等于把冒烟门槛从 axe 连带砍掉。类名保留不影响视觉重写。
2. **开关的「开」色是 `brand.default`、文字标签不能省**：`EmberSwitch` 必须带 `aria-checked` 与可见文字标签（`EmberSettingsTile` 的 title），
   不靠颜色单独表达状态（§8.4）。

## 8. 评审问题与拍板（本会话代拍，2026-11-30）

| # | 问题 | 结论 | 理由 |
|---|---|---|---|
| 1 | 是否拆 a 我+资料 / b 设置？ | **拆** | 15 个文件；且设置页是「行 + 开关 + 弹窗」的重复形态，与资料页的照片/语音/标签是两类工作 |
| 2 | `PhotoGrid` / `TagPicker` 是否直接改原文件？ | **改名重写**为 `EmberPhotoGrid` / `EmberTagPicker`，旧文件删除 | 与 W-5.1 处理 `FormCard` → `EmberFormCard` 同口径：旧的留在原地会让「哪个是 Ember 口径」永远说不清；重写时保留 `photo-grid__input` / `photo-grid__badge` 类名给 e2e |
| 3 | 二级页 shell 做类还是组件？ | **类**（`.ember-page-header`） | 它只有几个 div；做成组件反而要为「右侧要不要放东西」加一堆 slot |
| 4 | 设置页的开关是否引 `primevue/inputswitch`？ | 用 **`primevue/toggleswitch`**（unstyled）+ 自己的类 | PrimeVue 负责键盘与 `aria-checked`，视觉全走 token |
| 5 | `AppToast` 一起换吗？ | **不换** | 同前三单：tokens 缺 `overlay.on` 配对 |
| 6 | 外观切换是否保留三档？ | **保留**（明 / 暗 / 跟随系统） | 现有 `theme` store 与 `[data-theme]` 链路依赖它 |

## 9. 遗留（不在本单）

1. `AppToast` 与 `overlay.on` token 缺口 → W-5.6 前处理。
2. `AppCard` / `AppSegmented` / `AppAvatar` 等存量组件：本单只替换本线用到的；彻底退役统一在 W-5.6。
3. 头像上传的裁切 / 排序（长按拖动）不在本单：`EmberPhotoGrid` 只做视觉替换，交互与 props 不变。
