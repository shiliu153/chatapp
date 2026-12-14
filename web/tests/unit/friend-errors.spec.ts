import { describe, expect, it } from 'vitest'
import { ApiError } from '@/api/error'
import {
  FRIEND_ERROR_FALLBACK,
  FRIEND_ERROR_TEXT,
  friendErrorMessage,
} from '@/features/friends/errors'

/**
 * 好友申请的业务码文案映射(issue #820 纪律 4)。
 *
 * 这张表存在的理由:四个码里有三个的「下一步动作」是**不重试**(换码 / 刷新关系 / 明天再来),
 * 而服务端 `message` 只描述现象。前端必须把动作说清楚,否则用户只会反复点同一个按钮。
 */
describe('friendErrorMessage', () => {
  it.each([
    [40007, '二维码已失效'],
    [40903, '这一对现在不能加好友'],
    [42905, '今天的申请次数用完了'],
    [42906, '对方刚拒绝过你'],
  ])('业务码 %i 有专门的文案', (code, text) => {
    const message = friendErrorMessage(new ApiError(code, '服务端原文', 'r', 400))
    expect(message).toBe(FRIEND_ERROR_TEXT[code])
    expect(message).toContain(text)
  })

  it('未知业务码回落服务端 message(它本来就是给人看的中文)', () => {
    expect(friendErrorMessage(new ApiError(50002, '服务器开小差了', 'r', 500))).toBe('服务器开小差了')
  })

  it('既没映射也没 message 时用兜底文案,不把空串渲染给用户', () => {
    expect(friendErrorMessage(new ApiError(12345, '', 'r', 400))).toBe(FRIEND_ERROR_FALLBACK)
  })
})
