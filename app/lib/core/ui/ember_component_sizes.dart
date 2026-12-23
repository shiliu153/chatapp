/// spec §8.3 里那些**组件级尺寸**:token 只覆盖到字体 / 间距 / 圆角 / 控件高度 /
/// 图标档,剩下这些(角标最小 18、头像档位、在线点直径、sheet 拖把……)还没有
/// `design/tokens/scale.json` 的对应项。
///
/// 为什么集中放一处:散进 9 个组件各写一个裸数字,下次改口径就要翻 9 个文件,
/// 而且「哪些数是规范给的、哪些是随手编的」就分不清了。集中之后:
/// 1. 每个值都标了它来自规范哪一句,评审可以逐格对照;
/// 2. 补 token(flow 栈)时只改这里一处,组件不用动。
///
/// 已记入 PR「遗留」的 token 缺口:角标 min 18 / dot 8、头像六档 28–96、
/// 在线点 11 与 8、sheet 拖把 36×4、空态插画 72–96、按压缩放 .97/.98。
abstract final class EmberComponentSizes {
  /// 角标最小边长(spec §8.3「min 18×18」)。
  static const badgeMin = 18.0;

  /// 纯圆点角标的直径(spec §8.3 未给,取角标最小边的一半,视觉上与数字角标等高)。
  static const badgeDot = 8.0;

  /// 角标左右内边距(spec §8.3 未给;数字角标要能容下两位数字)。
  static const badgePadding = 4.0;

  /// 头像尺寸档(spec §8.2「尺寸 28/32/40/48/56/96」)。
  static const avatarXs = 28.0;

  /// 头像 32 档。
  static const avatarSm = 32.0;

  /// 头像 40 档(列表默认)。
  static const avatarMd = 40.0;

  /// 头像 48 档。
  static const avatarLg = 48.0;

  /// 头像 56 档。
  static const avatarXl = 56.0;

  /// 头像 96 档(资料页大头像)。
  static const avatarHero = 96.0;

  /// 在线点直径,常规场景(spec §8.3「直径 11(小场景 8)」)。
  static const onlineDot = 11.0;

  /// 在线点直径,小场景(32 及以下头像)。
  static const onlineDotSmall = 8.0;

  /// 在线点外描边宽度(§8.3「2px 背景色描边」)。
  static const onlineDotStroke = 2.0;

  /// 「新配对」头像环宽度(spec §8.3「`emberGlow` 环 2.5px」)。
  static const newMatchRing = 2.5;

  /// 底部弹层拖把宽度(spec §8.3「顶部拖把 36×4」)。
  static const sheetHandleWidth = 36.0;

  /// 底部弹层拖把高度。
  static const sheetHandleHeight = 4.0;

  /// 可点卡片按压缩放(spec §8.3「pressed: scale .98」)。
  static const cardPressedScale = 0.98;

  /// 胶囊按钮的可视高度(2026-12-18 主人走查:原 52 高 + `radius.pill` 过于圆润、
  /// 太高,和 15 号字搭配不上)。44 + `radius.md`(16) 与正文 15 号字成比例。
  ///
  /// 可点热区仍补到 token `size.touch.app`(48):可视胶囊 44、可点区域不小于 48(§8.4)。
  /// 不出新 token —— 与 [chipHeight] 同属「规范没给的组件级尺寸」。
  static const buttonHeight = 44.0;

  /// Chip 胶囊的可视高度(2026-12-18 主人走查随按钮一起收紧:原 36 高 + `radius.pill`
  /// 同样过于圆润、偏高)。32 + `radius.sm`(12) 配 `caption` 13×1.45 ≈ 18.85 的正文字。
  ///
  /// 热区仍是 token `size.touch.app`(48):胶囊视觉小、可点区域不小(§8.4)。
  static const chipHeight = 32.0;

  /// 聊天单行文本气泡的最小高度(2026-12-18 主人走查:头像直径 == 单行气泡高、
  /// 气泡顶边与头像顶边持平)。
  ///
  /// 取 48 = [avatarLg](spec §8.2 头像六档里的合法档,不是新视觉 token);
  /// 正文 15×1.55 ≈ 23.25 + 上下内边距 12×2 ≈ 47.25,补到 48 正好与头像齐平。
  /// 多行气泡高度仍由内容撑开,不受这个下限约束。
  static const chatBubbleMinHeight = 48.0;

  /// 消息行(头像 + 状态字 + 气泡)占**消息区**宽度的上限(spec §8.3「最大宽 72%」)。
  ///
  /// 72% 是相对消息区(屏宽扣掉列表左右 `space12`)而不是整屏:套在气泡自身上会让
  /// 对方的长消息越过屏幕中线、一直伸到「我」那侧的头像列下面(2026-12-23 主人反馈)。
  /// 与 Web 的 `--ember-bubble-max-ratio: 72%` 同口径 —— 记在整行上,气泡拿剩余宽度。
  static const chatBubbleMaxRatio = 0.72;

  /// 聊天输入栏工具图标的字号(2026-12-22 主人走查:44×44 的图标按钮配 24 号图标
  /// 偏小,放大到 28;输入框同步收到 44 与按钮同高)。
  ///
  /// 规范 §4.2 的图标档只有 16 / 20 / 24,没有 28 —— 属「规范没给的组件级尺寸」,
  /// 与 [buttonHeight] / [chipHeight] 同处收口。
  static const chatComposerIcon = 28.0;

  /// 圆形操作钮的小档直径(E-5.2 page spec §3「圆形 56 / 64」)。
  static const actionButtonSmall = 56.0;

  /// 圆形操作钮的大档直径(主操作「喜欢」)。
  static const actionButtonLarge = 64.0;

  /// 空态插画下沿(spec §8.3「插画 72–96」)。
  static const illustrationMin = 72.0;

  /// 空态插画上沿。
  static const illustrationMax = 96.0;

  /// Toast 距底栏上方的距离(spec §8.3「底栏上方 12」)。
  static const toastBottomInset = 12.0;

  /// 悬浮底栏高度 + 底距(spec §8.2「高 64,左右外距 12、底距 10」的常数部分;
  /// 高度本身用 token `size.nav.height`)。
  static const navBottomInset = 10.0;

  /// Toast 淡入时的上移距离(spec §8.2「淡入 + 上移 8」)。
  static const toastRise = 8.0;

  /// Toast 自动消失时长(spec §8.2「2s 自动消失」)。
  static const toastDurationMs = 2000;

  /// 输入框聚焦时的外扩光晕宽度(spec §8.3「2px 外扩 `brand.default` @12%」)。
  static const fieldFocusHalo = 2.0;

  /// 底栏选中胶囊的宽度(spec §8.2 / §8.3 只给「高 40」,宽度规范未定;
  /// 沿用 E-5.1 之前底栏的 68,四等分底栏里左右各留 8 的气口)。
  static const navCapsuleWidth = 68.0;

  /// 底栏选中胶囊的高度(spec §8.2 / §8.3「`brand.default` 胶囊高 40」)。
  static const navCapsuleHeight = 40.0;

  /// 选中时图标弹跳的终止缩放(spec §8.5「切换用 `spring.fast` 弹跳」只给了弹簧,
  /// 没给幅度;1.1 沿用旧底栏手感,减弱动态效果时恒为 1)。
  static const navIconPopScale = 1.1;

  /// 邀请二维码的边长(2026-12-14 二维码互加好友新增,**规范未覆盖**的组件级尺寸)。
  ///
  /// 为什么是 220:360dp 窄屏扣掉页面水平内边距 20×2 与卡片内边距 20×2 后仍能完整
  /// 显示;而 `chatapp://add/u/<id>?e=…&k=…` 这种长度的内容按 M 级纠错约 33×33 模块,
  /// 220 让每个模块落在 6px 以上 —— 相机在 20–30cm 处能稳定识别。
  /// 规范给出二维码档位后改为读 token。
  static const qrCode = 220.0;
}
