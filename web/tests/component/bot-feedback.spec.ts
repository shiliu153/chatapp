import { flushPromises, mount } from '@vue/test-utils'
import { HttpResponse, http as mswHttp } from 'msw'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import ChatPage from '@/features/chat/ChatPage.vue'
import { useBotStore } from '@/stores/bot'
import { useChatStore } from '@/stores/chat'
import { useDiscoveryStore } from '@/stores/discovery'
import { ChatMessageKind } from '@/im/types'
import type { ChatMessage } from '@/im/types'
import type { BotTurnItem } from '@/api/types'
import { resetDrafts } from '@/features/chat/draft'
import { freshPinia } from '../support/pinia'
import { primevuePlugin } from '../support/ember'
import { server } from '../support/server'

/**
 * bot 会话的点赞点踩(#616;后端 `POST /bots/feedback` 已在 `main`,轮次读接口由 #618 落地)。
 *
 * 逐条对上验收口径:
 * - **bot 会话才有**:真人会话一个评价钮都不渲染,也不去拉轮次;
 * - **拿不到 turn_id 就不显示**:映射(`bot_msg_id → 轮次`)里没有那条消息就没有入口,绝不猜;
 * - **已评价要有选中态**:首屏来自服务端 `rating`,`aria-pressed` 不能只靠颜色;
 * - **同一轮再点一次是更新**:后端覆盖语义,所以是再发一次同样的 `turn_id`、只改 `rating`;
 * - **失败必须可见**:`422` / `404` 各自的 Toast,网络 / 5xx 也有话;**拉轮次失败则静默降级**
 *   (评价是锦上添花,不能因为拉不到映射就让聊天页报错)。
 */

const BOT_PEER_ID = 'u8'
/** bot 回复的 imserver 消息 id(数字形态;`ChatMessage.msgId` 是它的字符串形态) */
const BOT_MSG_ID = 900124

function msg(overrides: Partial<ChatMessage> = {}): ChatMessage {
  return {
    msgId: String(BOT_MSG_ID),
    peerId: BOT_PEER_ID,
    isSelf: false,
    seq: 0,
    timestamp: 1_700_000_000_000,
    kind: ChatMessageKind.text,
    text: '我在呢,今天想聊点什么?',
    senderName: '林夏',
    senderAvatar: null,
    isPending: false,
    isFailed: false,
    imageUrl: null,
    imageLargeUrl: null,
    isRevoked: false,
    ...overrides,
  }
}

function turn(overrides: Partial<BotTurnItem> = {}): BotTurnItem {
  return { turn_id: 12, bot_msg_id: BOT_MSG_ID, rating: null, status: 'sent', ...overrides }
}

/** 捕获到的评价请求体(按发送顺序) */
type FeedbackBody = { turn_id: number; rating: string; reason?: string }

interface MountOptions {
  messages?: ChatMessage[]
  /** `/bots/turns` 的响应;`null` = 这一页一个轮次都没有 */
  turns?: BotTurnItem[] | null
  /** 让 `/bots/turns` 直接失败(静默降级用例) */
  turnsStatus?: number
  /** 让 `/bots/feedback` 失败 */
  feedbackStatus?: { status: number; code: number }
  /** 预置「对面是 bot」;`false` = 真人会话 */
  botPeer?: boolean
}

/**
 * 挂载聊天页。
 *
 * 默认对面是当前绑定的那位 bot(`user_id` 8 == `peerId`),并让 `/bots/turns` 回一条轮次 ——
 * 评价入口的唯一数据来源就是这个映射。
 */
async function mountChat(options: MountOptions = {}) {
  const {
    messages = [msg()],
    turns = [turn()],
    turnsStatus,
    feedbackStatus,
    botPeer = true,
  } = options

  const pinia = freshPinia()
  const sent: FeedbackBody[] = []
  /** `/bots/turns` 被调了几次(真人会话必须一次都不调) */
  let turnCalls = 0

  server.use(
    mswHttp.get('/api/v1/bots/recommended', () =>
      botPeer
        ? HttpResponse.json({
            bound: true,
            instance: {
              user_id: 8,
              name: '林夏',
              city: '绍兴',
              occupation: '绘本作者',
              avatar_url: '',
              session_id: 9,
            },
          })
        : HttpResponse.json(
            { code: 40303, message: '暂时没有可用的推荐', request_id: 'r' },
            { status: 403 },
          ),
    ),
    mswHttp.get('/api/v1/bots/mcp', () => HttpResponse.json({
      bot_user_id: 8, enabled: false, requests: [], grants: [], last_call: '',
    })),
    mswHttp.get('/api/v1/bots/turns', () => {
      turnCalls += 1
      if (turnsStatus) {
        return HttpResponse.json(
          { code: turnsStatus, message: '暂时读不到', request_id: 'r' },
          { status: turnsStatus },
        )
      }
      return HttpResponse.json({ items: turns ?? [], next_cursor: null })
    }),
    mswHttp.post('/api/v1/bots/feedback', async ({ request }) => {
      const body = (await request.json()) as FeedbackBody
      sent.push(body)
      if (feedbackStatus) {
        return HttpResponse.json(
          { code: feedbackStatus.code, message: '不行', request_id: 'r' },
          { status: feedbackStatus.status },
        )
      }
      return HttpResponse.json({ ok: true, rating: body.rating })
    }),
  )

  const store = useChatStore()
  const discovery = useDiscoveryStore()
  const bot = useBotStore()
  store.messages = { [BOT_PEER_ID]: messages }
  store.connect = vi.fn(async () => {})
  store.loadConversations = vi.fn(async () => {})
  store.openConversation = vi.fn(async () => messages)
  store.loadOlder = vi.fn(async () => {})
  store.deleteConversation = vi.fn(async () => {})
  discovery.loadMatches = vi.fn(async () => {})
  discovery.matchesLoaded = true
  discovery.matches = [
    {
      user_id: 8,
      im_user_id: BOT_PEER_ID,
      nickname: '林夏',
      avatar_url: null,
      matched_at: '',
      shared_tags: [],
    },
  ]
  // 挂载时会 `ensureCard()`:置位 `cardLoaded` 免得它再打一次推荐接口(对面是不是 bot 由用例决定)
  bot.cardLoaded = true
  bot.card = botPeer
    ? {
        bound: true,
        instance: {
          user_id: 8,
          name: '林夏',
          city: '绍兴',
          occupation: '绘本作者',
          avatar_url: '',
          session_id: 9,
        },
      }
    : { bound: false }

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', redirect: '/chats' },
      { path: '/chats', name: 'chats', component: { template: '<div>消息</div>' } },
      { path: '/chat/:peerId', name: 'chat', component: { template: '<div />' } },
      { path: '/bot/memories', name: 'bot-memories', component: { template: '<div />' } },
    ],
  })
  await router.push({ name: 'chat', params: { peerId: BOT_PEER_ID } })

  const w = mount(ChatPage, {
    props: { peerId: BOT_PEER_ID },
    global: {
      plugins: [pinia, router, primevuePlugin],
      stubs: { RouterLink: { template: '<a><slot /></a>' } },
    },
  })
  await flushPromises()
  return { w, bot, sent, turnCalls: () => turnCalls }
}

/** 点某条消息下方的点赞 / 点踩钮 */
async function clickRating(w: Awaited<ReturnType<typeof mountChat>>['w'], which: 'up' | 'down') {
  await w.find(`[data-test="bot-feedback-${which}"]`).trigger('click')
  await flushPromises()
}

describe('ChatPage:bot 回复的点赞点踩(#616)', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    resetDrafts()
  })

  it('bot 会话:拿得到轮次的回复下面有一对评价钮,语义与选中态都靠 aria', async () => {
    const { w } = await mountChat()

    const up = w.find('[data-test="bot-feedback-up"]')
    const down = w.find('[data-test="bot-feedback-down"]')
    expect(up.exists()).toBe(true)
    expect(down.exists()).toBe(true)
    // 两个纯图标按钮:语义必须由 aria-label 承担(§8.4)
    expect(up.attributes('aria-label')).toBe('这条回复有帮助')
    expect(down.attributes('aria-label')).toBe('这条回复没帮助')
    // 没评过 = 两个都没按下(选中态不能只靠颜色)
    expect(up.attributes('aria-pressed')).toBe('false')
    expect(down.attributes('aria-pressed')).toBe('false')
  })

  it('真人会话:一个评价钮都没有,而且不去拉轮次', async () => {
    const { w, turnCalls } = await mountChat({ botPeer: false })

    expect(w.find('[data-test="bot-feedback-up"]').exists()).toBe(false)
    expect(w.find('[data-test="bot-feedback-down"]').exists()).toBe(false)
    // 真人会话连这一发请求都不该有(不是「拉了但不显示」)
    expect(turnCalls()).toBe(0)
  })

  it('映射里没有这条消息(拿不到 turn_id):不渲染入口,绝不猜 id', async () => {
    // 轮次是**另一条**消息的:这一条没有 id,就不能有按钮
    const { w } = await mountChat({ turns: [turn({ bot_msg_id: 111222, turn_id: 13 })] })

    expect(w.find('[data-test="bot-feedback-up"]').exists()).toBe(false)
    expect(w.find('[data-test="bot-feedback-down"]').exists()).toBe(false)
  })

  it('已评价过的轮次:选中态来自服务端 rating(aria-pressed + Fill 类)', async () => {
    const { w } = await mountChat({ turns: [turn({ rating: 'down' })] })

    const up = w.find('[data-test="bot-feedback-up"]')
    const down = w.find('[data-test="bot-feedback-down"]')
    expect(up.attributes('aria-pressed')).toBe('false')
    expect(down.attributes('aria-pressed')).toBe('true')
    expect(down.classes()).toContain('bot-feedback__btn--on')
    expect(up.classes()).not.toContain('bot-feedback__btn--on')
  })

  it('点 👍:直接提交(不弹框),body 带 turn_id 与 rating', async () => {
    const { w, sent, bot } = await mountChat()

    await clickRating(w, 'up')

    expect(w.find('.bot-feedback-dialog').exists()).toBe(false)
    expect(sent).toEqual([{ turn_id: 12, rating: 'up' }])
    // 映射跟着响应变:按钮的选中态立刻反映落库结果
    expect(w.find('[data-test="bot-feedback-up"]').attributes('aria-pressed')).toBe('true')
    expect(bot.turnFor(String(BOT_MSG_ID))?.rating).toBe('up')
  })

  it('点 👎:先弹原因框,提交时把原因一起发出去', async () => {
    const { w, sent } = await mountChat()

    await clickRating(w, 'down')
    expect(w.find('.bot-feedback-dialog').exists()).toBe(true)

    await w.find('.bot-feedback-dialog textarea').setValue('答非所问')
    await w.find('.bot-feedback-dialog__confirm').trigger('click')
    await flushPromises()

    expect(sent).toEqual([{ turn_id: 12, rating: 'down', reason: '答非所问' }])
    // 成功即关框
    expect(w.find('.bot-feedback-dialog').exists()).toBe(false)
  })

  it('点 👎 不写原因也能提交:reason 字段根本不发(不是空串)', async () => {
    const { w, sent } = await mountChat()

    await clickRating(w, 'down')
    await w.find('.bot-feedback-dialog__confirm').trigger('click')
    await flushPromises()

    expect(sent).toEqual([{ turn_id: 12, rating: 'down' }])
  })

  it('同一轮再点一次是更新:同一个 turn_id、rating 变了,而且每点一次只发一次请求', async () => {
    const { w, sent } = await mountChat()

    await clickRating(w, 'up')
    await clickRating(w, 'down')
    await w.find('.bot-feedback-dialog__confirm').trigger('click')
    await flushPromises()

    // 两次点击 = 两次请求(幂等键是 (turn, user),后端是覆盖,不堆行)
    expect(sent).toEqual([
      { turn_id: 12, rating: 'up' },
      { turn_id: 12, rating: 'down' },
    ])
    expect(w.find('[data-test="bot-feedback-down"]').attributes('aria-pressed')).toBe('true')
    expect(w.find('[data-test="bot-feedback-up"]').attributes('aria-pressed')).toBe('false')
  })

  it('422(这一轮还不能评价):Toast 说出来,弹层不关,用户能重试', async () => {
    const { w } = await mountChat({ feedbackStatus: { status: 422, code: 42201 } })

    await clickRating(w, 'down')
    await w.find('.bot-feedback-dialog textarea').setValue('还没回完')
    await w.find('.bot-feedback-dialog__confirm').trigger('click')
    await flushPromises()

    expect(w.find('.ember-toast').text()).toBe('这条还不能评价')
    // 失败不静默,也不把用户打好的字丢掉
    expect(w.find('.bot-feedback-dialog').exists()).toBe(true)
    expect(w.find('.bot-feedback-dialog__error').text()).toBe('这条还不能评价')
  })

  it('404(找不到这一轮):Toast 说出「找不到这一轮」', async () => {
    const { w } = await mountChat({ feedbackStatus: { status: 404, code: 40404 } })

    await clickRating(w, 'up')

    expect(w.find('.ember-toast').text()).toBe('找不到这一轮')
  })

  it('网络错误(5xx):Toast 有话说,不是静默失败', async () => {
    const { w } = await mountChat({ feedbackStatus: { status: 500, code: 500 } })

    await clickRating(w, 'up')

    expect(w.find('.ember-toast').text()).not.toBe('')
  })

  it('拉轮次失败:静默降级 —— 没有入口,也不弹任何错误(聊天页照常可用)', async () => {
    const { w } = await mountChat({ turnsStatus: 500 })

    expect(w.find('[data-test="bot-feedback-up"]').exists()).toBe(false)
    expect(w.find('.ember-toast').exists()).toBe(false)
    // 消息本体与输入框都在:评价拉不到不影响聊天
    expect(w.find('.message-bubble').exists()).toBe(true)
    expect((w.find('textarea').element as HTMLTextAreaElement).disabled).toBe(false)
  })

  it('自己的消息不参与评价(轮次只属于 bot 的回复)', async () => {
    const { w } = await mountChat({
      messages: [msg({ msgId: String(BOT_MSG_ID), isSelf: true, text: '在吗' })],
    })

    expect(w.find('[data-test="bot-feedback-up"]').exists()).toBe(false)
  })
})
