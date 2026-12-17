import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { HttpResponse, http } from 'msw'
import { server } from '../support/server'
import { useDiscoveryStore } from '@/stores/discovery'
import ChatsPage from '@/features/chat/ChatsPage.vue'
import { useChatStore, type ChatStatus } from '@/stores/chat'
import { usePresenceStore } from '@/stores/presence'
import { freshPinia } from '../support/pinia'
import { primevuePlugin } from '../support/ember'
import { bindDraftAccount, clearDraft, resetDrafts, saveDraft } from '@/features/chat/draft'
import type { ImConversation } from '@/im/types'

/**
 * 组件测试只验证渲染与交互:两个动作都替换掉,避免真的去连 IM 服务。
 * (预置状态的 pinia 必须与挂载用的是同一个,否则组件读到空 store。)
 */
function stubChatStore(conversations: ImConversation[], status: ChatStatus = 'ready') {
  const pinia = freshPinia()
  const store = useChatStore()
  store.conversations = conversations
  store.status = status
  store.connect = vi.fn(async () => {})
  store.loadConversations = vi.fn(async () => {})
  const presence = usePresenceStore()
  presence.track = vi.fn()
  return { store, pinia, presence }
}

function mountPage(pinia: ReturnType<typeof freshPinia>) {
  // primevuePlugin:W-5.4a 起页面里是 Ember 组件(EmberButton / Dialog 走 PrimeVue 无样式模式)
  return mount(ChatsPage, {
    global: {
      plugins: [pinia, primevuePlugin],
      stubs: { RouterLink: { props: ['to'], template: '<a :data-to="JSON.stringify(to)"><slot /></a>' } },
    },
  })
}

function pickFilter(w: ReturnType<typeof mountPage>, label: string) {
  const button = w.findAll('[aria-pressed]').find((node) => node.text() === label)
  if (!button) throw new Error(`没有找到筛选按钮 ${label}`)
  return button.trigger('click')
}

function names(w: ReturnType<typeof mountPage>) {
  return w.findAll('.chats__name-text').map((node) => node.text())
}

/** 一条带最后消息的会话(草稿前缀只挂在有摘要的行上) */
function conversationWithText(peerId: string, name: string, text: string): ImConversation {
  return {
    peerId,
    unreadCount: 0,
    showName: name,
    faceUrl: null,
    lastMessage: {
      msgId: 'm1',
      peerId,
      isSelf: false,
      seq: 1,
      timestamp: 1_700_000_000_000,
      kind: 'text' as never,
      text,
      senderName: name,
      senderAvatar: null,
      isPending: false,
      isFailed: false,
      imageUrl: null,
      imageLargeUrl: null,
      isRevoked: false,
    },
    peerReadSeq: 0,
    pinned: false,
    muted: false,
  }
}

/** 用例里的「当前账号」(账号 id):草稿按账号分段落盘,没绑定时的写入按契约丢弃。 */
const ACCOUNT = 7

describe('ChatsPage', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    // 草稿是模块级镜像 + localStorage,不逐用例清会互相污染
    localStorage.clear()
    resetDrafts()
    bindDraftAccount(ACCOUNT)
  })

  it('没有会话时展示空态', async () => {
    const { pinia } = stubChatStore([])
    const w = mountPage(pinia)
    await flushPromises()
    expect(w.find('.ember-empty').exists()).toBe(true)
    expect(w.find('.chats__tools').exists()).toBe(false)
  })

  it('没有会话也能从配对里搜索到下一页的人,重开会移除失效的配对', async () => {
    const { pinia } = stubChatStore([])
    const before: (string | null)[] = []
    const first = {
      user_id: 1, im_user_id: 'u1', nickname: '小雨', avatar_url: null,
      matched_at: '2026-12-01T08:00:00Z', shared_tags: [],
    }
    const next = { ...first, user_id: 8, im_user_id: 'u8', nickname: '阿泽 Alex' }
    server.use(http.get('/api/v1/matches', ({ request }) => {
      before.push(new URL(request.url).searchParams.get('before'))
      if (before.length > 2) return HttpResponse.json({ count: 0, next_cursor: null, results: [] })
      const more = before.length === 1
      return HttpResponse.json({ count: 2, next_cursor: more ? 'p2' : null, results: [more ? first : next] })
    }))
    const w = mountPage(pinia)
    expect(before).toEqual([])
    await w.get('.chats__matches').trigger('click')
    await flushPromises()
    expect(before).toEqual([null])
    await w.get('input').setValue('  aLeX ')
    await flushPromises()
    expect(before).toEqual([null, 'p2'])
    expect(w.findAll('.directory__row')).toHaveLength(1)
    expect(w.get('.directory__row').text()).toContain('阿泽 Alex')
    expect(JSON.parse(w.get('.directory__row').attributes('data-to')!))
      .toEqual({ name: 'chat', params: { peerId: 'u8' } })
    await w.get('input').setValue('u')
    expect(w.text()).toContain('没找到符合条件的配对')
    await w.get('input').setValue('U8')
    expect(w.get('.directory__row').text()).toContain('阿泽')
    await w.get('.dialog__header button').trigger('click')
    await w.get('.chats__matches').trigger('click')
    await flushPromises()
    expect(w.text()).toContain('还没有配对')
    expect(w.find('.directory__row').exists()).toBe(false)
    w.unmount()
  })

  it('沿用对话关键词,后续页失败可原地重试,不误报未配对', async () => {
    const { pinia } = stubChatStore([conversationWithText('u1', '小雨', '你好')])
    let calls = 0
    server.use(http.get('/api/v1/matches', () => {
      calls++
      if (calls === 2) return HttpResponse.json({ code: 50001, message: '加载失败' }, { status: 500 })
      return HttpResponse.json({
        count: 2, next_cursor: calls === 1 ? 'p2' : null,
        results: [{
          user_id: calls, im_user_id: `u${calls}`, nickname: calls === 1 ? '小雨' : '夏天',
          avatar_url: null, matched_at: '2026-12-01T08:00:00Z', shared_tags: [],
        }],
      })
    }))
    const w = mountPage(pinia)
    await w.get('.chats__query input').setValue('夏天')
    await w.get('.chats__matches').trigger('click')
    await flushPromises()
    expect(w.get('.directory__status').text()).toContain('重试')
    expect(useDiscoveryStore().matchesLoaded).toBe(false)
    await w.get('.directory__status button').trigger('click')
    await flushPromises()
    expect(w.get('.directory__row').text()).toContain('夏天')
    expect(useDiscoveryStore().matchesLoaded).toBe(true)
    expect(useDiscoveryStore().matches).toHaveLength(2)
    w.unmount()
  })

  it('快搜忽略首尾空格和大小写，支持完整聊天 ID，消息正文不参与匹配', async () => {
    const { pinia, store } = stubChatStore([
      conversationWithText('u8', '小雨 Alice', '你好'),
      conversationWithText('u80', '', 'Alice'),
    ])
    const w = mountPage(pinia)
    const input = w.get('input')
    await input.setValue('  aLi  ')
    expect(names(w)).toEqual(['小雨 Alice'])
    expect(w.find('.chats__recent').exists()).toBe(false)
    await input.setValue('U8')
    expect(names(w)).toEqual(['小雨 Alice'])
    await input.setValue('u')
    expect(names(w)).toEqual([])
    await input.trigger('keydown', { key: 'Escape', isComposing: true })
    expect(names(w)).toEqual([])
    await input.trigger('keydown', { key: 'Escape' })
    expect(names(w)).toEqual(['小雨 Alice', 'u80'])
    expect(w.find('.chats__recent').exists()).toBe(true)
    expect(store.loadConversations).toHaveBeenCalledTimes(1)
  })

  it('未读筛选保留置顶顺序和免打扰圆点，读完后同步移除会话和浮层', async () => {
    const { pinia, store } = stubChatStore([
      { ...conversationWithText('system_notice', '系统通知', '欢迎'), unreadCount: 1 },
      { ...conversationWithText('u8', '小雨', '你好'), unreadCount: 4, muted: true },
      conversationWithText('u9', '小雪', '早安'),
      { ...conversationWithText('u10', '小晴', '晚安'), unreadCount: 2, pinned: true },
    ])
    const w = mountPage(pinia)
    await pickFilter(w, '未读')
    expect(w.get('[aria-pressed="true"]').text()).toBe('未读')
    expect(names(w)).toEqual(['系统通知', '小晴', '小雨'])
    expect(w.get('[role="status"]').text()).toBe('3 个对话')
    expect(w.get('.chats__unread-dot').attributes('aria-label')).toContain('未读 4 条')
    await w.get('.chats__more').trigger('click')
    expect(w.find('[role="menu"]').exists()).toBe(true)
    store.conversations[0].unreadCount = 0
    await flushPromises()
    expect(names(w)).toEqual(['小晴', '小雨'])
    expect(w.find('[role="menu"]').exists()).toBe(false)
    expect(store.unreadTotal).toBe(6)
  })

  it('在线与快搜叠加，保留全量在线跟踪，零命中可一键恢复全部', async () => {
    const { pinia, presence } = stubChatStore([
      conversationWithText('system_notice', '系统通知', '欢迎'),
      conversationWithText('u8', '小雨', '你好'),
      conversationWithText('u9', '小雪', '早安'),
    ])
    presence.online.set(8, true)
    const w = mountPage(pinia)
    await pickFilter(w, '在线')
    expect(names(w)).toEqual(['小雨'])
    await w.get('input').setValue('雪')
    expect(w.get('.ember-empty').text()).toContain('没有符合条件的对话')
    expect(w.find('.chats__go-discovery').exists()).toBe(false)
    presence.online.set(9, true)
    await flushPromises()
    expect(names(w)).toEqual(['小雪'])
    expect(w.find('.chats__group-title').exists()).toBe(false)
    expect(presence.track).toHaveBeenCalledTimes(1)
    expect(presence.track).toHaveBeenCalledWith('chats', [8, 9])
    await w.get('.chats__reset').trigger('click')
    expect(w.get('[aria-pressed="true"]').text()).toBe('全部')
    expect(w.get('input').element.value).toBe('')
    expect(names(w)).toEqual(['系统通知', '小雨', '小雪'])
  })

  it('有草稿只列当前账号的非空草稿，保存与清空后立即更新', async () => {
    saveDraft('u8', '未发出的内容')
    const { pinia } = stubChatStore([
      conversationWithText('u8', '小雨', '你好'),
      conversationWithText('u9', '小雪', '早安'),
    ])
    const w = mountPage(pinia)
    await pickFilter(w, '有草稿')
    expect(names(w)).toEqual(['小雨'])
    expect(w.text()).not.toContain('未发出的内容')
    bindDraftAccount(ACCOUNT + 1)
    await flushPromises()
    expect(names(w)).toEqual([])
    saveDraft('u9', '稍后再写')
    await flushPromises()
    expect(names(w)).toEqual(['小雪'])
    saveDraft('u9', '   ')
    await flushPromises()
    expect(names(w)).toEqual([])
  })

  it('标题是「对话」而不是「消息」(§9.1 一级入口统一叫法)', async () => {
    const { pinia } = stubChatStore([])
    const w = mountPage(pinia)
    await flushPromises()

    expect(w.find('.chats__title').text()).toBe('对话')
    expect(w.text()).not.toContain('消息')
  })

  it('空态文案指向「遇见」并给主按钮(W-5.4 page spec §5)', async () => {
    const { pinia } = stubChatStore([])
    const w = mountPage(pinia)
    await flushPromises()

    const empty = w.find('.chats__empty')
    expect(empty.text()).toContain('还没有聊天')
    expect(empty.text()).toContain('去遇见滑一滑')
    expect(empty.text()).not.toContain('发现页')
    expect(empty.find('.chats__go-discovery').text()).toBe('去遇见')
  })

  it('系统通知置顶并显示未读角标', async () => {
    const { pinia } = stubChatStore([
      {
        peerId: 'system_notice',
        unreadCount: 1,
        showName: '系统通知',
        faceUrl: null,
        lastMessage: null,
        peerReadSeq: 0,
        pinned: false,
        muted: false,
      },
      {
        peerId: 'u8',
        unreadCount: 2,
        showName: '小雨',
        faceUrl: null,
        lastMessage: null,
        peerReadSeq: 0,
        pinned: false,
        muted: false,
      },
    ])
    const w = mountPage(pinia)
    await flushPromises()

    const rows = w.findAll('.chats__row')
    expect(rows[0].text()).toContain('系统通知')
    expect(rows[0].find('.ember-badge').text()).toBe('1')
  })

  it('会话行的时间挪到名字行外,是整行(.chats__row)的直接子元素', async () => {
    const { pinia } = stubChatStore([
      { ...conversationWithText('u8', '小雨', '你好'), unreadCount: 2 },
    ])
    const w = mountPage(pinia)
    await flushPromises()

    const row = w.get('.chats__row')
    // 不再贴在名字行(.chats__line 是 baseline 行)里
    expect(row.get('.chats__line').find('.chats__time').exists()).toBe(false)
    // 直接挂到整行上 → 由 `.chats__row` 的 align-items: center 相对整行垂直居中
    expect(w.get('.chats__time').element.parentElement).toBe(row.element)
    // 未读徽标 / 「…」按钮的位置语义没动:徽标仍在行内,按钮仍在行外
    expect(row.find('.ember-badge').exists()).toBe(true)
    expect(w.find('.chats__item > .chats__more').exists()).toBe(true)
  })

  it('连接中展示骨架', async () => {
    // 计划的用例写的是 'loading',但 6.4 定义的状态机里没有这个值 —— 用 'connecting'
    const { pinia } = stubChatStore([], 'connecting')
    const w = mountPage(pinia)
    await flushPromises()
    expect(w.find('.chats__skeleton').exists()).toBe(true)
  })

  it('同端被另一个窗口接管时,提示并提供手动接管', async () => {
    const { store, pinia } = stubChatStore([], 'inactive')
    store.reconnect = vi.fn(async () => {})
    const w = mountPage(pinia)
    await flushPromises()

    expect(w.find('.chats__inactive').exists()).toBe(true)
    expect(w.find('.chats__skeleton').exists()).toBe(false) // 不能一直转圈
    await w.find('.chats__takeover').trigger('click')
    expect(store.reconnect).toHaveBeenCalled()
  })

  it('出错时给出重试入口', async () => {
    const { store, pinia } = stubChatStore([], 'error')
    const w = mountPage(pinia)
    await flushPromises()

    expect(w.find('.chats__error').exists()).toBe(true)
    await w.find('.chats__retry').trigger('click')
    expect(store.loadConversations).toHaveBeenCalled()
  })
  // --- 草稿前缀(批次 T)---

  it('有草稿的会话在摘要前加「[草稿] 」,摘要本身仍然照常显示', async () => {
    saveDraft('u8', '没发完的半句话')
    const { pinia } = stubChatStore([conversationWithText('u8', '小雨', '对方最后一句')])
    const w = mountPage(pinia)
    await flushPromises()

    const draft = w.get('[data-testid="chats-draft"]')
    expect(draft.text()).toContain('[草稿]')
    // 草稿只是前缀,不能把摘要顶掉
    expect(w.text()).toContain('对方最后一句')
  })

  it('草稿存/清是响应式的:会话行跟着出现 / 消失前缀', async () => {
    const { pinia } = stubChatStore([conversationWithText('u8', '小雨', '对方最后一句')])
    const w = mountPage(pinia)
    await flushPromises()
    expect(w.find('[data-testid="chats-draft"]').exists()).toBe(false)

    saveDraft('u8', '打了一句')
    await flushPromises()
    expect(w.find('[data-testid="chats-draft"]').exists()).toBe(true)

    clearDraft('u8')
    await flushPromises()
    expect(w.find('[data-testid="chats-draft"]').exists()).toBe(false)
  })

  it('只是空白内容的草稿不算草稿(不会挂一个点进去什么都没有的前缀)', async () => {
    saveDraft('u8', '   ')
    const { pinia } = stubChatStore([conversationWithText('u8', '小雨', '对方最后一句')])
    const w = mountPage(pinia)
    await flushPromises()
    expect(w.find('[data-testid="chats-draft"]').exists()).toBe(false)
  })
})
