import { describe, expect, it } from 'vitest'
import { chatTitleOf } from '@/features/chat/conversation'

/**
 * 聊天页标题的三档兜底。
 *
 * 会话行(`im_conversation`)由 imserver 在**第一条消息落库时**才建出来,而 e2e 的
 * main-flow 第 4 步恰好落在「配对成功 → 点进聊天 → 还没发消息」这个窗口里:只认会话行的话,
 * clean DB 下标题必然拿到裸 peerId(`u6` / `u8`)。所以第三档要用配对列表的昵称兜底 ——
 * 这份用例就是把三档优先级钉住,免得以后有人把兜底删掉、又让 e2e 红一次。
 */
describe('chatTitleOf:会话行缺失时用配对昵称兜底', () => {
  it('有会话行时用会话行上的名字', () => {
    expect(chatTitleOf('u8', '小雨', '另一个名字')).toBe('小雨')
  })

  it('没有会话行时落到配对列表的昵称,而不是裸 peerId', () => {
    expect(chatTitleOf('u8', '', '小雨')).toBe('小雨')
  })

  it('配对列表也没有时回落到裸 peerId —— 不能留空标题', () => {
    expect(chatTitleOf('u8', '', '')).toBe('u8')
  })

  it('系统通知是固定文案', () => {
    expect(chatTitleOf('system_notice', '', '')).toBe('系统通知')
    expect(chatTitleOf('system_notice', '系统通知', '')).toBe('系统通知')
  })
})
