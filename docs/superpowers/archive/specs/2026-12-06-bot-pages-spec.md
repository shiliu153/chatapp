# 感情 bot 的入口与记忆页（P2 页面规范）

> **上游**：`2026-12-03-emotion-bot-design.md`（§8.1 用户侧接口、§6.6 用户可见与可删）
> **视觉**：`2026-11-23-ui-redesign-ember-design.md`（唯一在用的 UI 规范，取值只认它）
> **计划**：`../plans/2026-12-03-emotion-bot.md` §6（P2，T13 = `app`、T14 = `web`）
> **状态**：待实现（两端各一单）。**本页只做入口与记忆页，不加任何后端接口。**

## 1. 目标

让已经能聊的 bot 有入口、让记忆可看可删。三个页面（两端同款）：

1. 发现页的 **bot 卡片**（推荐预览 / 继续聊 / 离线）；
2. **记忆管理二级页**（列表 / 删一条 / 清空 / 记忆开关）；
3. 聊天页与设置页的**两个入口**。

用到的接口全部已在 P0/P1 交付，**不需要动 `chatapp/**`**：

| 用途 | 接口 |
|---|---|
| 推荐预览（含「换一个」） | `GET /api/v1/bots/recommended?skip=a,b` |
| 绑定 / 结束会话 | `POST /api/v1/bots/bind`、`DELETE /api/v1/bots/bind[?purge=1]` |
| 记忆开关 | `PATCH /api/v1/bots/binding {memory_enabled}` |
| 记忆列表 / 删一条 / 清空 | `GET /api/v1/bots/memories`、`DELETE /api/v1/bots/memories/{id}`、`DELETE /api/v1/bots/memories` |

## 2. 一条决定：卡片放发现页顶部，**不进滑卡 deck**

- bot **不是候选**：deck 的两个动作（喜欢 / 跳过）对它有语义冲突，而 `/bind` 是 **tap** 不是 swipe。
- deck 的数据来自 `/discovery/*`，把 bot 塞进去会污染「候选」语义，还会连带已经做好的配额、回退与撤销逻辑。
- 因此：**发现页顶部独立一行卡片**，放在现有「喜欢我的人 / 谁看过我」那一行**之上**。
  理由：它是唯一带头像与一句话的主动入口，放在最上面才有人点。

## 3. 页面 A：发现页 bot 卡片（`app` / `web` 同款）

### 3.1 三种状态

| 状态 | 触发 | 视觉 |
|---|---|---|
| 未绑定（推荐） | `bound: false` | 头像 56 + 名字（`title` 15/w600）+ tagline（13 / `text.secondary`，**1 行 ellipsis**）+ 在线点；右侧文字按钮「开始聊天」 |
| 已绑定 | `bound: true` | 同上；tagline 换成「继续你们的话题」，右侧文字按钮「继续聊」 |
| 离线 | `online: false` | 在线点换成 `text.tertiary` 小圆点，右侧按钮文案「Ta 现在不在」且**禁用**（底 `surface.sunken`、字 `text.tertiary`、无光晕、无按压反馈） |

### 3.2 取值（只引用 Ember §3 / §5 / §8 的 token）

- 卡片：`surface.card` + `radius.lg` + `elev.1` + 内边距 16；整宽一行、高 76；pressed `scale .98`
- 头像：圆形 56；无照片走「首字 + 柔色底」
- 在线点：`status.success`，直径 11，2px 卡片底色描边 + 呼吸
- 名字：`title` 档 15/w600 / `text.primary`；tagline：13 / `text.secondary`
- 「换一个」：`Phosphor` `arrows-clockwise` 20 / `text.tertiary`，热区 44（App）/ 44（Web）

### 3.3 交互

| 动作 | 行为 |
|---|---|
| 点卡片或「开始聊天」 | 未绑定：`POST /bots/bind {persona_slug}` → 成功 `context.push('/chat/<user_id>')`（Web：`router.push({name:'chat', params:{id}})`）；失败 503 → Toast「Ta 现在有点忙，稍后再试」，卡片保持原样 |
| 点卡片或「继续聊」 | 已绑定：直接进会话，不发请求 |
| 点「换一个」 | 把当前 `persona_slug` 追加进 `skip` → `GET /bots/recommended?skip=a,b` → 原位替换卡片，**不建绑定**；`skip` 攒到接口上限（32 个）后按钮禁用 |
| 加载 | 骨架：`surface.sunken` 块，透明度 .5↔1，1.2s 循环 |
| 错误 | **只在卡片位置**显示一行 `status.danger` 文案 + 「重试」文字按钮 —— 发现页主体还能用，不要整页错误页 |
| 空（`40303`，原型没种） | **整行不渲染**，不显示空卡片 |

### 3.4 无障碍

- 卡片整体可点，热区 ≥48；`Semantics(label: '<名字>，<tagline>，在线')`（Web `aria-label` 同口径）。
- **颜色不是唯一线索**：离线态除了小圆点变色，按钮文案本身就要写成「Ta 现在不在」。
- 「换一个」是纯图标按钮，**必须**有 `Semantics` / `aria-label`（如「换一个推荐」）。

## 4. 页面 B：记忆管理二级页

层级：独立二级页（Ember §9.3「需要专注完成的流程」）；顶栏按 §9.4（高 52 / 返回 22 / 标题 17-w600 居中）；内容按卡片组织、水平内边距 20。

### 4.1 结构（自上而下）

1. **开关行**「让 Ta 记住我」→ `PATCH /bots/binding {memory_enabled}`。
   关闭时**下面的列表仍然可见、仍可删**（已有记忆保留，设计稿 §6.6），只是新记忆不再产生。
2. **记忆列表**：每行 = 类型 chip + 正文（15 / `text.primary`，最多 3 行 ellipsis）+ `created_at`（12 / `text.tertiary`）+ 右侧「删除」文字按钮（`status.danger`，热区 ≥48）。
   类型 chip 六种中文名：`fact` 事实 / `preference` 偏好 / `event` 事件 / `relation` 关系 / `boundary` 边界 / `goal` 目标。
3. **底部**「清空全部记忆」危险文字按钮 → Dialog 二次确认（带图标 + 明确动词「清空」）。
4. **分页**：底部「加载更多」按钮，用响应里的 `next_cursor`；**不做无限滚动**。

### 4.2 状态

| 状态 | 取值 |
|---|---|
| 加载 | 3 行骨架 |
| 空 | 空态：插画 72–96 + 标题「还没有记住什么」+ 说明 13 / `text.secondary`（**禁止灰色图标占位**） |
| 错误 / 503 | 卡片内错误态 + 「重试」，文案「记忆暂时读不到」 |
| 删除中 | 该行右侧换 16 转圈，行不可点 |
| 删除成功 | 该行 `spring.fast` 淡出消失；**不弹 Toast**（列表本身就是反馈） |
| 清空成功 | 整列表切到空态，Toast「已清空」 |

## 5. 两个入口

| 位置 | 行为 |
|---|---|
| 聊天页「更多」菜单 | 新增一行「Ta 的记忆」→ 记忆页（App 聊天页已有 more menu，Web 同） |
| 设置页 | 新增一行「感情 bot」→ 记忆页；同页另给「结束这段会话」（`DELETE /bots/bind`，Dialog 确认，勾选项「同时清空 Ta 的记忆」→ `?purge=1`） |

## 6. 明确不做

- bot 出现在滑卡 deck 里；
- 跨 bot 的「换个人聊」市场页（P3 人设 A/B 再说）；
- 记忆的编辑（只读 + 删两条路）；
- 点赞点踩 `POST /bots/feedback`（与情绪阶梯一起放 P3）；
- **任何新的视觉 token**：现有 token 全覆盖；真不够就先改 Ember 规范与 `design/tokens/*.json`，再动页面。

## 7. 验收

| 栈 | 判据 |
|---|---|
| `app` | `scripts/verify.sh app` 绿；golden 新增两处（卡片三态、记忆页空态与有数据）；**开 draft PR 等模拟器手测**，不得声称 ready |
| `web` | `scripts/verify.sh web` 绿（含 axe-core 零 critical）；Vitest 覆盖列表 / 删一条 / 清空 / 开关 / 离线禁用 / 「换一个」累积 `skip` |

两条都要：diff 里不得出现裸 hex / 裸字号 / 裸间距 / 裸圆角（`python scripts/check_app_raw_values.py --check` / `stylelint`）。