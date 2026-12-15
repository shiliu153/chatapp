/** 与后端接口一一对应的出入参类型;字段以 docs/api/ 为准,不臆造。 */

import type { components } from './schema'

export interface LoginResult {
  access: string
  isNewUser: boolean
  userId: number
}

export type Gender = 'male' | 'female'
export type ProfileStatus = 'incomplete' | 'complete' | 'banned_light' | 'banned_heavy'
export type PhotoStatus = 'pending' | 'approved' | 'rejected'

export interface Tag {
  id: number
  name: string
  icon: string
}

export interface Photo {
  id: number
  url: string
  status: PhotoStatus
  order: number
}

/**
 * 资料语音自我介绍(users.md §2.1 / §2.11)。
 *
 * 直接引用**生成类型**(`npm run gen:api` 的产物),不手写一份同样形状的结构:
 * 后端改字段时前端要么跟着改、要么编译期就红,不会出现「两处声明各说各话」。
 *
 * 语义提醒:`url` 是 **m4a 绝对地址,带限时签名**(`e`/`s`,TTL 与聊天媒体同源,
 * 2026-11-16 起第五轮审计 L-7),原样交给播放器、**不要拼 `API_BASE`**;过期或篡改后 nginx
 * 回 403,重新拉资料接口即可拿到新链接。`duration_ms` 是服务端 ffprobe 实测(≤30000),
 * 客户端不声明。转码进度(`pending` / `failed`)不在本结构里,查 users.md §2.13。
 */
export type ProfileVoice = components['schemas']['ProfileVoice']

/**
 * 语音转码状态(im.md §6.5 / users.md §2.13,M-3)。
 *
 * 聊天语音与资料语音的两个轮询接口**同形状**,所以只留一个类型:`status` 是三态
 * `pending` / `ready` / `failed`,`failed` 的原因在 `code`(业务码,如 `41301`)或 `message`
 * (可直接展示的中文)。同样引用生成类型,后端改字段时编译期就红。
 */
export type VoiceStatus = components['schemas']['VoiceStatus']

/** 上传被转码槽挡住时的 202 受理体(im.md §6.4 / users.md §2.11):只有 id 与轮询建议间隔。 */
export type VoiceQueued = components['schemas']['VoiceQueued']

/** 三态字面量。后端 `status` 是字符串,前端只认这三个值,其余按 `pending`(继续等)处理。 */
export type VoiceStatusCode = 'pending' | 'ready' | 'failed'

/**
 * 昵称预检结果(users.md §2.14)。
 *
 * 引用生成类型而不是手写一份形状:后端改字段(或加 `reason` 取值)时编译期就红。
 * 语义提醒:**输入不合法也返回 200**,用 `available=false` + `reason` 表达;
 * `degraded=true` 表示走了数据库兜底(布隆过滤器不可用),此时不要展示「可用」绿勾。
 */
export type NicknameAvailable = components['schemas']['NicknameAvailable']

/**
 * 我的邀请二维码内容(users.md §2.15)。
 *
 * 服务端**只给字符串**,图片由前端用 `qrcode` 渲染。`expires_at` 是 Unix **秒**级时间戳
 * (不是毫秒,也不是 ISO 串),倒计时要用它减当前秒;`ttl` 是有效期(默认 600 秒)。
 */
export type MyQrPayload = components['schemas']['MyQrPayload']

/**
 * 一条好友申请(discovery.md §3.13–§3.17)。
 *
 * `status` 是 `pending` / `accepted` / `rejected` / `cancelled` 四个字面量,而生成物里是
 * `string`(后端没有用 enum),所以前端按字符串比较并对未知值兜底。
 */
export type FriendRequestEntry = components['schemas']['FriendRequestEntry']

export interface Preference {
  /** null = 不限 */
  target_gender: Gender | null
  age_min: number
  age_max: number
  /** 空字符串 = 不限 */
  city: string
}

export interface Profile {
  /** 资料表主键(不是账号 ID,跨接口引用用户一律用 user_id) */
  id: number
  user_id: number
  phone: string
  nickname: string
  gender: Gender | ''
  /** YYYY-MM-DD */
  birthday: string | null
  age: number | null
  city: string
  bio: string
  status: ProfileStatus
  ban_reason: string
  /** nickname / gender / birthday / city / bio / photos */
  missing_fields: string[]
  tags: Tag[]
  photos: Photo[]
  preference: Preference
  /** 隐身浏览:开启后自己的访问不写进他人访客列表 */
  visits_hidden: boolean
  /** 语音自我介绍;没录过为 null(users.md §2.1,上传/删除见 §2.6) */
  voice: ProfileVoice | null
}

export interface PublicProfile {
  user_id: number
  nickname: string
  gender: Gender | ''
  age: number | null
  city: string
  bio: string
  tags: Tag[]
  /** 与当前用户的标签交集(users.md §2.8);无交集为空数组 */
  shared_tags: Tag[]
  photos: Photo[]
  /** 对方的语音自我介绍;**公开**(能看资料的人都能听),没录过为 null(users.md §2.8) */
  voice: ProfileVoice | null
  /** 当前用户是否已关注对方(批次 I;关注接口见 feed.md §5.13/§5.14) */
  is_followed: boolean
  /** 对方的粉丝数(多少人关注了对方) */
  follower_count: number
  /** 对方的关注数(对方关注了多少人) */
  following_count: number
}

/** offset 分页信封(评论、回复、拉黑名单等旧接口,conventions.md) */
export interface Page<T> {
  count: number
  next: string | null
  previous: string | null
  results: T[]
}

/**
 * 游标分页信封(动态流 / 配对 / 喜欢我的人 / 访客)。
 *
 * 这几类列表头部会持续插入新行,offset 翻页会重复/漏读,后端已改成复合游标
 * (backlog D-1):请求带 `?before=`,响应给 `next_cursor`。游标是不透明字符串,
 * 客户端只负责原样回传,不要解析。
 */
export interface CursorPage<T> {
  count: number
  next_cursor: string | null
  has_more: boolean
  results: T[]
}

export interface Candidate {
  user_id: number
  nickname: string
  gender: Gender | ''
  age: number | null
  city: string
  bio: string
  tags: Tag[]
  /** 只含已过审(discovery.md §3.1) */
  photos: Photo[]
}

/**
 * 发现页的**临时筛选**(discovery.md §3.1「请求参数」,批次 S)。
 *
 * 语义是**覆盖**而不是替换:字段缺省 = 该字段没改过,后端继续沿用「想找的人」偏好
 * (设置页仍是偏好的唯一持久化入口)。所以「只填城市」的对象里不能出现
 * `age_min` / `age_max` —— 否则年龄区间会被钉死成面板里的默认值。
 */
export interface DiscoveryFilters {
  /** 年龄下限(含),`18`–`99`;缺省沿用偏好 */
  age_min?: number
  /** 年龄上限(含),`18`–`99`;缺省沿用偏好 */
  age_max?: number
  /** 只看这个城市;缺省 / 空串 = 沿用偏好 */
  city?: string
  /** 标签 ID,**命中其一即可**;空数组 / 缺省 = 不筛标签 */
  tag_ids?: number[]
}

/**
 * 「今日精选」(discovery.md §3.11)。
 *
 * ⚠️ 响应是**包装对象** `{date, candidates}`,不是裸数组 —— 别按 `GET /discovery/candidates`
 * 的形状解析。`date` 是服务端算种子用的日期(`YYYY-MM-DD`),本期只展示,不做「今天已看过」。
 */
export interface DailyCandidates {
  date: string
  candidates: Candidate[]
}

export interface MatchSummary {
  user_id: number
  /** 形如 u9,聊天时用它 */
  im_user_id: string
  nickname: string
  avatar_url: string | null
  /** ISO 8601 */
  matched_at: string
  /** 共同标签(discovery.md §3.3);无交集为空数组 */
  shared_tags: Tag[]
}

/** 撤销滑卡的结果(discovery.md §3.9);失败走 `400` + `40003` 错误信封,不会是 `undone: false`。 */
export interface SwipeUndoResult {
  undone: boolean
  /** 被撤销的那次滑卡的目标账号 ID:按它把卡放回卡堆 */
  target_user_id: number
}

/**
 * 每日喜欢额度(discovery.md §3.10)。
 *
 * 额度按自然日(`Asia/Shanghai`)算;`like_limit = 0` 表示不限,此时 `likes_used` 恒为 0、
 * `likes_remaining` 为 `null` —— 页面据此**整块不显示**额度文案。
 */
export interface SwipeQuota {
  /** 每日喜欢上限,0 = 不限 */
  like_limit: number
  /** 今天已用掉的喜欢次数(不限时恒为 0) */
  likes_used: number
  /** 今天还剩多少次(不小于 0);不限时为 `null` */
  likes_remaining: number | null
}

/** 「喜欢我的人」列表项:公开资料 + 喜欢时间(discovery.md §3.4)。 */
export interface LikeReceived extends Candidate {
  /** ISO 8601 */
  liked_at: string
}

/** 「谁看过我」列表项:公开资料 + 最近访问时间(discovery.md §3.7)。 */
export interface ProfileVisit extends Candidate {
  /** ISO 8601,精度 30 分钟 */
  visited_at: string
}

export interface PostAuthor {
  user_id: number
  nickname: string
  avatar_url: string | null
}

export interface Post {
  id: number
  author: PostAuthor
  text: string
  /** 完整 URL,最多 9 张 */
  images: string[]
  like_count: number
  comment_count: number
  liked_by_me: boolean
  /** 当前用户是否已收藏(feed.md §5.1;收藏是私密书签,不通知作者) */
  is_favorited: boolean
  /** ISO 8601 */
  created_at: string
}

/**
 * 点赞列表的一行(feed.md §5.16)。
 *
 * 只是「谁点了赞」的摘要,不是完整资料 —— 点行去资料页仍按 `user_id` 拉一次。
 * `avatar_url` 为 null 表示点赞者没有已过审照片。
 */
export interface PostLiker {
  /** 点赞者的账号 ID */
  user_id: number
  nickname: string
  avatar_url: string | null
  /** ISO 8601 */
  liked_at: string
}

export interface ReplyTo {
  user_id: number
  nickname: string
}

export interface Comment {
  id: number
  author: PostAuthor
  text: string
  /** 顶级评论为 null;回复为所属顶级评论 ID */
  parent_id: number | null
  /** 被回复者;顶级评论为 null */
  reply_to: ReplyTo | null
  /** 该楼层的可见回复总数(回复对象恒为 0) */
  reply_count: number
  /** 内嵌的前 2 条回复(回复对象恒为空) */
  replies: Comment[]
  created_at: string
}

export type ReportType = 'harassment' | 'porn' | 'fraud' | 'other'

/** 站内通知的触发者摘要(notifications.md §1.1)。 */
export interface NotificationActor {
  /** 账号 ID(可直接拼 `/chat/u{id}`) */
  id: number
  nickname: string
  /** 首张已过审照片;无照片为 null */
  avatar: string | null
}

/** 通知点击后的跳转目标;`kind=none` 时 `id` 为 null。 */
export interface NotificationTarget {
  kind: 'post' | 'user' | 'none'
  id: number | null
}

/**
 * 一条站内通知(notifications.md §1.1)。
 *
 * `kind` 取值:`post_like` / `post_comment` / `comment_reply` / `match` /
 * `friend_request` / `report_handled` / `system`。正文由服务端生成(`text`),前端直接展示。
 */
export interface AppNotification {
  id: number
  kind: string
  text: string
  is_read: boolean
  /** ISO 8601 */
  created_at: string
  actor: NotificationActor | null
  target: NotificationTarget
}

/**
 * 一个「登录过的端」(auth.md §1.6)。
 *
 * 一类端一行,最多两行(`app` / `web`);从没登录过的端不会出现。
 * `current` 由**请求头** `X-Client` 判定(不是令牌里的 `ct`),有且只有一项为 `true`。
 */
export interface LoginDevice {
  client_type: string
  /** 端展示名,服务端给的就是「App」/「网页端」,前端不再自己映射 */
  client_label: string
  current: boolean
  /** 该端首次登录时间(ISO 8601) */
  created_at: string
  /** 最近一次登录或刷新令牌的时间;批次 M 之前建的行、或从未刷新过为 null */
  last_active_at: string | null
}

/** 使用报告的统计周期(stats.md §1.1):自然周 / 自然月 / 自然年。 */
export type StatsPeriod = 'week' | 'month' | 'year'

/**
 * 我的使用报告(stats.md §1.1)。
 *
 * 口径是「区间内发生的事件」,不是当前存量;`start` / `end` 是**含首含尾**的日期
 * (`YYYY-MM-DD`),一律按 `Asia/Shanghai` 的自然周期算。
 * 七项计数都是非负整数,**0 也是有效值**,页面必须原样显示 `0`。
 */
export interface MyStats {
  period: StatsPeriod
  /** YYYY-MM-DD */
  start: string
  /** YYYY-MM-DD */
  end: string
  /** 区间内新产生的配对(我参与的,含事后已解除的) */
  matches: number
  likes_given: number
  likes_received: number
  /** 区间内看过我资料的人数(一人一行,按最近访问时间) */
  visits: number
  posts: number
  post_likes: number
  new_followers: number
}

/**
 * 感情 bot 的对外结构(docs/api/bot.md):一律**引用生成类型**,不手写第二份形状。
 *
 * 为什么不再包一层接口:`types.ts` 里的手写类型带业务注释与语义化别名,而 bot 这几张
 * 结构的注释与语义已经全部写在生成物的 JSDoc 里(源自后端 docstring),重抄一遍只会制造
 * 两个事实来源。后端改字段 → `python scripts/gen_web_schema.py` → 这里编译期就红。
 */
export type BotPreview = components['schemas']['BotPreview']
export type BotInstance = components['schemas']['BotInstance']
export type BotRecommended = components['schemas']['BotRecommended']
export type BotBindResponse = components['schemas']['BotBindResponse']
export type BotBindingRead = components['schemas']['BotBindingRead']
export type BotBindingState = components['schemas']['BotBindingState']
export type BotMemory = components['schemas']['BotMemory']
export type BotMemoryList = components['schemas']['BotMemoryList']
/** 质量反馈的入参与响应(`POST /bots/feedback`,契约已在 `main` 上,直接引用生成类型) */
export type BotFeedbackPost = components['schemas']['BotFeedbackPostRequest']
export type BotFeedbackResult = components['schemas']['BotFeedbackResponse']

/**
 * 一条**可评价**的轮次与它的分页壳(`GET /api/v1/bots/turns`,契约见 bot.md §5.2)。
 *
 * 生成类型(issue 618 的契约已在 `main` 上,issue 616 收尾时把临时手写的那两份换成这里)。
 * 语义提醒写在生成物的 JSDoc 里,这里不重抄;要留意的只有两条:
 * `rating` 是**当前用户**给过的评价(没给过为 `null`,首屏选中态直接来自它,别自己再记一份),
 * `bot_msg_id` 与 `ChatMessage.msgId` 是同一个 imserver 消息 id(那边字符串、这里数字)。
 */
export type BotTurnItem = components['schemas']['BotTurnItem']
export type BotTurnList = components['schemas']['BotTurnList']

/**
 * 启动配置(``GET /api/v1/app/config``):App 的版本护栏数据源。
 *
 * `min_app_version` 低于它直接拦住(网页端由后端 403 + `MIN_APP_VERSION` 兜),
 * `latest_version` / `download_url` 用来做关于页的「检查更新」提示。
 */
export interface AppConfig {
  min_app_version: string
  latest_version: string
  download_url: string
}
