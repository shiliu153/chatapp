# `components/icons/` —— Web 的图标体系(手搬 Phosphor)

「余烬 Ember」§6 规定图标统一 **Phosphor**,未选中 Regular、选中 **Fill**。本目录是它在 Web 的
唯一落地点:**一个图标一个极小函数式组件**,内容是原始 SVG path,颜色走 `currentColor`。

> 上一级规范 §6 那张表里写的是 `@phosphor-icons/vue`;W-5.0 page spec §7 第 2 条已改判:
> **手搬 SVG、零新依赖**(理由见下「为什么不引 npm 图标包」)。以 page spec 为准。

## 来源与许可

- 站点:<https://phosphoricons.com>
- 源仓库:[`phosphor-icons/core`](https://github.com/phosphor-icons/core)(`assets/<weight>/<name>.svg`)
- 许可证:**MIT**。要点:允许商用、修改、再分发与再许可,条件是**保留版权声明与许可声明**
  (本目录的每个图标文件头都写了来源、许可以及「形状未改」;仓库根 `LICENSE` 之外的这份声明
  就是这条要求的落点)。软件按「原样」提供、无担保。

## 已搬清单(形状一律未改)

| 图标 | 组件 | Phosphor 名 | 用在哪 |
|---|---|---|---|
| 心 | `IconHeart.vue` / `IconHeartFill.vue` | `heart` | 侧栏品牌行、一级入口「遇见」 |
| 对话气泡 | `IconChatCircle.vue` / `IconChatCircleFill.vue` | `chat-circle` | 一级入口「对话」 |
| 波纹 | `IconWaves.vue` / `IconWavesFill.vue` | `waves` | 一级入口「回声」 |
| 人像 | `IconUser.vue` / `IconUserFill.vue` | `user` | 一级入口「我」 |
| 齿轮 | `IconGear.vue` / `IconGearFill.vue` | `gear` | 底部「设置」 |
| 左箭头 | `IconCaretLeft.vue` / `IconCaretLeftFill.vue` | `caret-left` | 二级页返回(W-5.6 起用) |
| 漏斗 | `IconFunnel.vue` / `IconFunnelFill.vue` | `funnel` | 发现页筛选(W-5.2 起用) |
| 跳过(叉) | `IconX.vue` | `x` | 发现页滑卡「跳过」圆钮(W-5.2a) |
| 星芒 | `IconSparkle.vue` | `sparkle` | 发现页「今日精选」区块标题(W-5.2a) |
| 眼睛 | `IconEye.vue` / `IconEyeFill.vue` | `eye` | 发现页「谁看过我」入口用 Fill(W-5.2a);Regular 留给 W-5.6 的列表页 |
| 逆时针箭头 | `IconArrowCounterClockwise.vue` | `arrow-counter-clockwise` | 发现页撤销钮字形(W-5.2a) |
| 顺时针双箭头 | `IconArrowsClockwise.vue` | `arrows-clockwise` | 发现页 bot 卡片的「换一个推荐」图标钮(P2 / T14;纯图标按钮,语义由按钮的 `aria-label` 承担) |
| 书签 | `IconBookmark.vue` / `IconBookmarkFill.vue` | `bookmark` | 回声页动态卡「收藏」(未收 Regular / 已收 Fill,W-5.3) |
| 三点 | `IconDotsThree.vue` | `dots-three` | 回声页「更多」入口(W-5.3,本单未落地按钮,图标先备) |
| 放大镜 | `IconMagnifyingGlass.vue` / `IconMagnifyingGlassFill.vue` | `magnifying-glass` | 对话页搜索入口与搜索框前缀(W-5.4a) |
| 铃铛 | `IconBell.vue` / `IconBellFill.vue` | `bell` | 对话页通知入口(W-5.4a) |
| 铃铛斜杠 | `IconBellSlash.vue` | `bell-slash` | 对话页会话行的「免打扰」标记(W-5.4a;只有 Regular) |
| 右箭头 | `IconCaretRight.vue` | `caret-right` | 设置行 / 列表行尾部「可以进去」的指示(W-5.5a) |
| 铅笔 | `IconPencilSimple.vue` | `pencil-simple` | 「我」页「编辑资料」入口(W-5.5a) |
| 退出 | `IconSignOut.vue` | `sign-out` | 设置页「退出登录」(W-5.5a 搬入、W-5.5b 消费) |
| 警告三角 | `IconWarning.vue` | `warning` | 「我」页资料不完整提示 `status.warning`(W-5.5a) |
| 麦克风 | `IconMicrophone.vue` | `microphone` | 资料语音自我介绍「录制」圆钮(W-5.5a;原先这里是 🎙 emoji,按 §6 纪律换掉) |
| 左箭头(直线) | `IconArrowLeft.vue` | `arrow-left` | 聊天页顶栏「返回」(W-5.4b;与二级页的 `caret-left` 是两枚不同形状:page spec §3.4 指定聊天页用 `arrow-left` 22) |
| 笑脸 | `IconSmiley.vue` | `smiley` | 聊天输入栏「表情」入口(W-5.4b;原先这里是 😊 emoji) |
| 纸飞机 | `IconPaperPlaneRight.vue` | `paper-plane-right` | 聊天页录音条「发送这段语音」(W-5.4b;`EmberActionButton` 只有图标,文案进 `aria-label`) |
| 图片 | `IconImage.vue` | `image` | 聊天输入栏「发送图片」入口(W-5.4b;原先这里是 🖼️ emoji。page spec §3.4 的输入栏清单没列这一项,但发图是已上线功能、e2e 主干流程也在用 `chat__picker`,删掉就是功能回归 —— 图标按 §6 换成 Phosphor) |
| 竖大拇指 | `IconThumbsUp.vue` / `IconThumbsUpFill.vue` | `thumbs-up` | bot 会话「这条回复有帮助」评价钮(#616;未评 Regular / 已评 Fill) |
| 倒大拇指 | `IconThumbsDown.vue` / `IconThumbsDownFill.vue` | `thumbs-down` | bot 会话「这条回复没帮助」评价钮(#616;未评 Regular / 已评 Fill) |
| 三人 | `IconUsersThree.vue` / `IconUsersThreeFill.vue` | `users-three` | 侧栏底部「好友」入口(W1 / #820;好友申请收件箱与我的二维码都归它) |

`*Fill.vue` 是**同一个图标的 Fill 字重**,只用于选中态;两者是两份实物,不是一份加参数,
这样每个组件的 path 都能与上游文件逐字对上(审 diff 时能直接搜)。

> `bell-slash` 只搬 Regular:免打扰是**状态标记**而不是可选中位置,规范 §6 的「选中 = Fill」
> 在这里没有落点,多搬一份没人用的 Fill 只会让清单变长(与 `x` / `sparkle` 同例)。

## 怎么加新图标(三步,形状不许改)

1. 从 `phosphor-icons/core` 取两份原文:`assets/regular/<name>.svg` 与 `assets/fill/<name>-fill.svg`
   (注意 Fill 的文件名带 `-fill` 后缀)。
2. 复制 `IconHeart.vue` 改名为 `Icon<PascalName>.vue`,把 `<path d="…">` 整段替换成上游的 `d`
   —— **一个字符都不要手调**:改形状就等于换了图标,后续页单也没法再拿上游做对照。
   文件头注释里的 Phosphor 名、字重、上游路径三处一起改。
3. 写进上表「已搬清单」,并在用它的地方 `import`。组件 props 只有 `size`(默认 20,§6 的尺寸档
   16 / 20 / 24 都由调用方传),`aria-hidden="true"` 固定:图标是装饰,语义由外层按钮 / 链路的
   `aria-label` 承担(§8.4「语义标签」)。

## 为什么不引 npm 图标包

- **依赖锁变动属「永远不算低风险」**(`AGENTS.md` §五),而 W-5.0 的红线是 `package.json` /
  lock 零改动。
- 整包体积:Phosphor 有数千枚图标、六种字重;我们只用了上面清单里那几枚(份数以本目录文件为准),
  引包会把全部塞进产物或逼着上 tree-shaking 的额外配置。
- 手搬的代价是每枚 6 行(<1000 字节),收益是「用了哪些图标」在仓库里**一眼可数**,升级/替换
  时也只影响被引用的那几个文件。

## 纪律

- 页面里**不许再写 emoji 图标或散落内联 `<svg>`**(W-5.2 起的页单一律从这里 `import`)。
- 不许把图标当色块用(`fill` 恒为 `currentColor`,颜色由外层 `color` 决定,取 §3.3 的语义 token)。
- 禁止灰色图标占位做空态(§6「空态」)。
