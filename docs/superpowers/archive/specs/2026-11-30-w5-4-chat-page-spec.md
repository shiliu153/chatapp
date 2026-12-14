# W-5.4 页面规格：Web「对话」—— 会话列表、聊天页、气泡与搜索

> **立项**：2026-11-30 · **状态**：page spec，**已确认**（2026-11-30 由 root 会话按主人「修改由 root 会话审核合并、无需经手」的授权代拍，结论见 §8）
> **上游**：[Ember 规范](../../specs/2026-11-23-ui-redesign-ember-design.md) v1.1 §4 / §5 / §6 / §7.4 / §8.2 / §8.3 / §8.4 / §9.1 / §9.3
> **实施计划**：[E-5 逐页迁移](../../plans/2026-11-23-ui-redesign-ember.md) Web 线第 5 个工作面
> **对照物**：[E-5.3 对话页](2026-11-24-e5-3-chat-page-spec.md)（App 侧，同一功能）
> **栈**：`web`

---

## 1. 目标

把「对话」这一条线迁到 Ember。业务逻辑**零改动**：`stores/chat`、`im/client`、WS 帧、草稿、引用、批量选择、
语音录制与上传、已读回执的判定口径（`read_seq` / `peer_read_seq`）全部不动 —— 本单只换视觉与组件。

**为什么拆三单**：这条线是 Web 端最大的一块（`ChatPage.vue` 一个文件就 29KB），一单压不住 diff 与手测。

| 单 | 覆盖 |
|---|---|
| **W-5.4a** 会话列表 + 搜索 | `ChatsPage.vue`、`ConversationRow.vue`、`ConversationMenu.vue`、`DeleteConversationDialog.vue`、`SearchPage.vue` |
| **W-5.4b** 聊天页主体 | `ChatPage.vue`、`MessageBubble.vue`、`MessageImage.vue`、`MessageVoice.vue`、`MessageMenu.vue`、`EmojiPanel.vue`、`VoiceRecordBar.vue`、`DeleteMessagesDialog.vue`、`UnmatchDialog.vue`、`ImageViewer.vue` |
| **W-5.4c** 收尾 | 与 W-5.6 合并评估：贴纸面板（`stickers.ts` 的展示层）、以及 a/b 留下的兼容层别名清理。**`ChatMoreMenu.vue` 已在 2026-11-30 挪进 W-5.4b**（它在聊天页头部，留到 c 会让同一屏新旧混排） |

## 2. 层级形态（§9.1 / §9.3）

- 「对话」是一级页面；聊天页是**内容区内的详情**（`chats` → `chat`），侧栏仍高亮「对话」。
- **Web 是宽屏单栏**：不做左右分栏（会话列表 + 聊天同时显示）。理由：现有路由与状态机都是「进聊天页即离开列表」，
  改成分栏是 IA 与状态机改动，不在视觉迁移范围 —— 记为遗留（§9）。
- 菜单（更多 / 消息菜单）→ 浮层 `popover`（保留现有坐标定位逻辑，只换视觉）。
- 删除会话 / 删除消息 / 解除配对 → Dialog（§9.3 破坏性确认：图标 + 明确动词）。

## 3. 用的组件（§8）

### 3.1 复用（已在 main）

`EmberButton`、`EmberField`、`EmberAvatar`、`EmberBadge`、`EmberChip`、`EmberEmpty`、`EmberNavItem`、
`components/icons/`、`ember-components.css`、`.ember-card`、`.ember-dialog-panel`。

### 3.2 本单新增（落在 `web/src/components/ember/` 与 `ember-components.css`）

| 东西 | 形式 | 取值 |
|---|---|---|
| `EmberTextarea.vue` | `primevue/textarea` + `<label>` + error | 输入框口径（§8.3）但高度自适应；聊天输入（自动增高到 4 行）、发帖正文（maxlength 500）都用它 |
| `.ember-popover`（类） | 浮层容器 | `surface.card` + `radius.md` + `elev.2`；**深色改 1px `border.divider` 无阴影**；最小触控行高 40、行内 `body` 15 |
| `.ember-bubble`（类） | 气泡几何（两向） | 自己：`brand.default` 底 + `brand.on` 字；对方：`surface.card` + `text.primary`；`radius.md` + 靠头像侧上角 6；最大宽 72%；内边距 12/16（§8.2 消息气泡） |
| 图标补四个 | `components/icons/`：`magnifying-glass`、`bell`、`arrow-left`、`smiley` | 按 README 加；`bell` 用于通知入口、`magnifying-glass` 用于搜索 |

> **气泡的文字色**：自己那侧用 `brand.on`（浅色白 / 深色深墨），**不要**写死白色 —— 深色下 `brand.default` 是
> `#FF9370` 亮橙，白字会不过对比度。这条已有 `design_contrast.py` 的双模式配对兜底，但页面里必须走 token。

### 3.3 会话列表（W-5.4a）

| 元素 | 用什么 | 取值 |
|---|---|---|
| 页面标题 | 「消息」→**「对话」**（§9.1），`text-title` 24 Fraunces `text.primary` | — |
| 搜索 / 通知入口 | 图标按钮：`magnifying-glass` / `bell` + `EmberBadge`（通知未读数） | 热区 ≥44；`aria-label` 保留 |
| 最近联系人条 | `EmberAvatar` **56**（头像档位只有 28/32/40/48/56/96，52 不在档内；取 56 比会话行的 48 大一级）+ 名字 `caption` 13 居中截断 | 横滑，不改交互 |
| 分组标题（置顶 / 全部会话） | `caption` 13 `text.tertiary` w600 | — |
| 会话行 | `ConversationRow` 改造：`EmberAvatar` 48 + 名字 `body` w600 + 最后一条 `caption` 13 `text.secondary` 单行截断 + 时间 `micro` 11 `text.tertiary` + `EmberBadge` 未读 + 在线点 | 行高 68–76；分隔线 `border.divider`；按压 `surface.sunken` |
| 免打扰 | 名字右侧 `bell-slash` 类小图标（**16** `text.tertiary`：Phosphor 尺寸档只有 16/20/24，18 不在档内）+ 未读改**圆点**而非数字 | 颜色不是唯一线索（§8.4） |
| 会话菜单 | `.ember-popover` + 行内文字按钮（置顶 / 免打扰 / 删除；删除走危险描边） | 保留坐标定位与 `Esc` 关闭 |
| 删除会话 Dialog | `primevue/dialog` + `.ember-dialog-panel` + 「取消」（次）/「删除」（危险，默认焦点取消） | 保留 busy / error 两态 |
| 断线 / 被接管提示 | 内联提示条：`surface.sunken` 底 + `caption` + 「在此窗口接管」文字按钮 | 只有 `inactive` 时出现 |
| 空 / 错误 / 骨架 | `EmberEmpty`（`chat_empty` 插画）+ 骨架行（`radius.md`） | §8.2 |
| 搜索页 | 搜索框 `EmberField`（`magnifying-glass` 前缀图标）+ 结果行同会话行口径 + 命中词高亮 `brand.default` | 不改搜索逻辑与分页 |

### 3.4 聊天页（W-5.4b）

| 元素 | 用什么 | 取值 |
|---|---|---|
| 顶栏 | 返回 `arrow-left`（22）+ `EmberAvatar` 36→**40** + 对方名 `subtitle` 17/w600 + 「对方正在输入…」`caption` 13 `text.tertiary` | 高 56，底 `surface.page`，滚动时加下边线 |
| 时间条 | `micro` 12（规范 §8.2「时间条 12 / `text.tertiary` 居中，上下 12；间隔 >5 分钟插入」） | 逻辑沿用 `time.ts` |
| 气泡 | `.ember-bubble`；发送中右下 12 转圈（不显示时间）；失败左侧 `status.danger` 感叹号 + 点按重发 | §8.3 气泡三态 |
| 图片消息 | `MessageImage`：`radius.md` 圆角、最大宽 72%、点开 `ImageViewer` | — |
| 语音消息 | `MessageVoice`：保留波形与时长；波形条自己 `brand.on` / 对方 `brand.default` | 不改播放逻辑 |
| 引用条 | `surface.sunken` 底 + 左侧 2px `brand.default` 竖线 + 「引用 X」`caption` + 摘要 13 单行 + `x` 关闭 | 在输入框上方 |
| 输入栏 | `EmberTextarea`（自动增高 1→4 行）+ 表情 `smiley` + 语音 `microphone` + 发送按钮（有文字时主按钮，空时禁用） | 底 `surface.page` + 上边线 `border.divider` |
| 表情面板 | `surface.card` + `radius.lg` 顶部浮层；分类行用 `EmberChip` | 保留现有数据与交互 |
| 语音录制条 | `surface.sunken` + 计时 `body` + 波形 + 取消 / 发送两枚 `EmberActionButton`（取消 neutral、发送 primary） | 保留权限与失败提示 |
| 批量选择条 | `surface.card` + 「已选 N 条」+ 删除（危险）/ 取消（文字） | 选中态在气泡上加 2px `brand.default` 描边（§8.3 卡片 selected 口径） |
| 消息菜单 | `.ember-popover`：复制 / 引用 / 删除 / 多选 | 保留长按 / 右键触发方式 |
| 删除消息 / 解除配对 Dialog | `primevue/dialog` + `.ember-dialog-panel` + 危险按钮 | 解除配对文案保留「不可恢复」 |
| 已解除配对提示 | 内联 `status.warning` 文本条 | 保留 `unmatched` 语义 |
| 大图查看器 | `ImageViewer` 改造：遮罩 `overlay.scrim` + 关闭按钮 `x`（热区 44）+ 左右切换 `caret-left/right` | 不改手势与索引逻辑 |
| Toast | **保持 `AppToast` 现状** | §9 遗留 |

## 4. 状态清单

| 元素 | 状态 | 口径 |
|---|---|---|
| 会话行 | default / hover / active（当前会话）/ 未读 / 免打扰 | 见 §3.3；未读用 `EmberBadge`，免打扰改圆点 |
| 会话行 | 置顶 | 置于「置顶」分组（组内顺序由服务端给，客户端不重排） |
| 连接态 | loading / reconnecting / error / inactive | 骨架 / 内联提示 / `EmberEmpty` 错误形态 / 接管条 |
| 气泡 | 发送中 / 已发送 / 失败 / 已读 | 转圈、时间、感叹号 + 重发、对方「已读」按现状（`peer_read_seq` 口径不变） |
| 气泡 | 选中（批量） | 2px `brand.default` 描边，不放大 |
| 输入栏 | 空 / 有文字 / 超长 / 发送中 / 断线禁用 | 主按钮按可用性切换；断线时禁用并提示 |
| 语音 | 录制中 / 上滑取消 / 上传中 / 失败 | 录制条三态；失败 `status.danger` + 重试 |
| 图片查看器 | 打开 / 索引切换 / 关闭 | 遮罩 + 关闭热区 ≥44 |
| 深色 | — | 卡片 / 浮层改描边无阴影；气泡对方侧 `surface.card` |
| reduced-motion | — | 面板进出 120ms linear，无位移 |

## 5. 空态与错误态

| 场景 | 形态 |
|---|---|
| 会话列表为空 | `EmberEmpty`：`chat_empty` 插画 + 「还没有聊天」+ 「去遇见滑一滑，互相喜欢就能开始聊天」+ 主按钮「去遇见」 |
| 会话列表加载失败 | `EmberEmpty`：`chat_error` 插画 + 后端文案 + 「重试」 |
| 聊天页历史为空 | 文案「打个招呼吧」居中（不用插画，聊天区空间宝贵） |
| 搜索无结果 | 文案「没有找到相关消息」（与 App `search_page.dart` 及现有 Web 用例一致；本单是视觉迁移，不借机改文案） |
| 断线 / 被接管 | 内联提示条（不是空态），保留「在此窗口接管」 |
| 解除配对 | 输入栏替换为提示条「你们已解除配对」 |

## 6. 验收（每单各自跑）

1. `bash scripts/verify.sh web`（`vue-tsc` / `eslint --max-warnings 0` / `stylelint` / `vitest` + 覆盖率 70/60/70/70）。
2. 新增 `tests/component/ember-textarea.spec.ts`；`chats-page` / `chat-page` / `message-bubble*` / `emoji-panel` /
   `conversation-menu` / `search-page` 等既有用例**保留且不放宽**（只换定位符）。
3. 无裸值：触及文件 `grep -nE "#[0-9a-fA-F]{3,8}|rgba?\(|hsla?\(|--motion-|--ease-out|--color-text[123]|--color-bg-(page|card)|--radius-chip"` 为空。
4. e2e 契约不破：`tests/e2e/main-flow.spec.ts` 里聊天相关的选择器与可访问名（输入框占位、发送按钮）保持可用。
5. CI 的 `web` 与 `Web E2E` 两轨绿。**注意**：聊天相关的全量 e2e（`npm run e2e`）需要 imserver + Celery，
   CI 冒烟不覆盖 —— worker 只需保证组件测试与冒烟轨绿，聊天真栈手测由 root 会话在合并前做。
6. PR 写 `Closes #<issue>`，按模板四问写；插画来源注明复用 App 资产。

## 7. 配色与对比度的两处硬要求

1. **自己侧气泡的文字必须是 `brand.on`**，不是白：深色下 `brand.default` 是 `#FF9370`，白字不过对比度。
2. **免打扰的「圆点代替数字」必须同时有语义**（`aria-label` 里说「免打扰，未读 N 条」），颜色不是唯一线索（§8.4）。

## 8. 评审问题与拍板（本会话代拍，2026-11-30）

| # | 问题 | 结论 | 理由 |
|---|---|---|---|
| 1 | 是否拆三单？ | **拆 a 列表+搜索 / b 聊天页主体 / c 收尾** | `ChatPage.vue` 单文件 29KB，加上 9 个子组件，一单审不动、回滚粒度太粗 |
| 2 | 是否做「列表 + 聊天」左右分栏？ | **不做** | 属 IA 与状态机改动（路由、已读、草稿、被接管提示全受影响），不是视觉迁移 |
| 3 | 菜单浮层是否引 `primevue/menu`？ | **不引**，保留自绘定位 + `.ember-popover` 类 | 现有坐标定位（含视口边界处理）已经跑通，换组件等于重写定位逻辑 |
| 4 | `EmberTextarea` 放哪一单？ | **W-5.3 先建**（发帖正文要用），W-5.4b 复用 | 避免 W-5.3 用 `EmberField` 硬凑多行输入 |
| 5 | 聊天输入栏的语音与表情是否保留？ | **全部保留**，只换视觉 | 已上线功能，删掉是功能回归 |
| 6 | `AppToast` 是否一起换？ | **不换** | 同 W-5.2 / W-5.3：tokens 缺 `overlay.on` 配对 |

## 9. 遗留（不在本单）

1. **左右分栏的会话视图**（列表 + 聊天同屏）—— 属 IA 改动，需单独设计（含移动端窄窗降级）。
2. `AppToast` 与 `overlay.on` token 缺口 → W-5.6 前处理。
3. 贴纸面板（`stickers.ts` 的展示层）→ W-5.4c / W-5.6 合并评估（`ChatMoreMenu` 已并入 W-5.4b）。
4. 聊天全量 e2e（8 条）在 CI 不跑：本单的聊天真栈手测由 root 会话合并前完成。
