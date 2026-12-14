import type { ApiError } from '@/api/error'

/**
 * 好友申请相关业务码 → 可直接展示的中文(discovery.md §3.13–§3.17)。
 *
 * 为什么单独一张表:同一条链路上有四个「用户能看懂但前端猜不出」的码,
 * 分散在各页的 `catch` 里会变成四份不一致的文案。口径(issue 820 纪律 4):
 *
 * | 码 | 语义 | 前端动作 |
 * |---|---|---|
 * | `40007` | 邀请码无效 / 过期 / 签名不对 | 让对方刷新二维码,**不重试** |
 * | `40903` | 这一对现在不能加(已配对 / 已有待处理 / 拉黑) | 刷新关系状态,不重试 |
 * | `42905` | 当日申请条数用尽 | 明天再来 |
 * | `42906` | 对方 24 小时内拒绝过你 | 冷却后再试 |
 *
 * 表里没有的码**回落服务端 `message`**(它本来就是给人看的中文),
 * 再没有才用通用话术 —— 未知业务码不该让页面变成一句「未知错误」。
 */
export const FRIEND_ERROR_TEXT: Record<number, string> = {
  40007: '二维码已失效,让对方刷新后再试',
  40903: '这一对现在不能加好友(已配对 / 已有待处理 / 被拉黑),刷新后再看',
  42905: '今天的申请次数用完了,明天再来',
  42906: '对方刚拒绝过你,24 小时后再试',
}

/** 兜底文案:既没有映射也没有服务端 message 时用它。 */
export const FRIEND_ERROR_FALLBACK = '操作没成功,请稍后再试'

/**
 * 把一次好友申请相关的失败翻译成一句人话。
 *
 * 参数说明:
 *   error: `http.ts` 拦截器折好的 `ApiError`(`code` 是业务码,`retryAfter` 是 429 的秒数)。
 *
 * 返回参数:
 *   可直接放进错误条的文案;429 的**倒计时**由调用方按 `retryAfter` 自己走
 *   (这里只给静态那句,避免文案里塞一个会过期的数字)。
 */
export function friendErrorMessage(error: ApiError): string {
  return FRIEND_ERROR_TEXT[error.code] ?? (error.message || FRIEND_ERROR_FALLBACK)
}

/** 429 的默认冷却秒数:服务端没给 `Retry-After` 时的兜底(DRF 限流窗口 1 小时,这里只防连点)。 */
export const FRIEND_COOLDOWN_FALLBACK_SECONDS = 60
