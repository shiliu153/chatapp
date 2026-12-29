/**
 * 换号回归(issue #965):同一个 SPA 会话里 A 退出 / 被顶号 / 会话过期 → B 登录,
 * 按账号隔离的 Pinia store 必须已经清干净,不能把上一个账号的数据带过去。
 *
 * 重点盯三条「残留就会跳过重新拉取」的开关:
 * - `profile.profile` 残留 → 路由守卫与各页的 `if (!profile.profile)` 跳过 `load()`;
 * - `bot.cardLoaded` 残留 → `loadCard()` / `ensureCard()` 直接 return;
 * - `discovery.filters` / `pendingUndo` 残留 → 带旧筛选发请求、撤掉上一个人的滑卡。
 */
import { createPinia, setActivePinia } from 'pinia'
import { HttpResponse, http as mswHttp } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { sessionEvents } from '@/api/session-events'
import { tokenStore } from '@/api/token-store'
import type { Profile } from '@/api/types'
import { resetDrafts } from '@/features/chat/draft'
import { setImClientFactory } from '@/im/client'
import type { ImClient } from '@/im/types'
import { createAppRouter } from '@/router'
import { useBlocksStore } from '@/stores/blocks'
import { useBotStore } from '@/stores/bot'
import { useChatStore } from '@/stores/chat'
import { useDevicesStore } from '@/stores/devices'
import { useDiscoveryStore } from '@/stores/discovery'
import {
  useFavoritesStore,
  useFeedStore,
  useFollowingFeedStore,
  useMyPostsStore,
  usePostLikesStore,
} from '@/stores/feed'
import { useFriendsStore } from '@/stores/friends'
import { useLikesStore } from '@/stores/likes'
import { useNotificationsStore } from '@/stores/notifications'
import { useProfileStore } from '@/stores/profile'
import { useSessionStore } from '@/stores/session'
import { useStatsStore } from '@/stores/stats'
import { useVisitsStore } from '@/stores/visits'
import { server } from '../support/server'

const verifyAs = (accountId: number) =>
  mswHttp.post('/api/v1/auth/sms/verify', () =>
    HttpResponse.json({ access: 'a1', is_new_user: false, user_id: accountId }),
  )

const logoutOk = () => mswHttp.post('/api/v1/auth/logout', () => new HttpResponse(null, { status: 204 }))

/** 最小假 IM 客户端:`resetSession` 会经 `chat.close()` 调 `logout()`,不能让它去连真服务。 */
function stubIm() {
  const logout = vi.fn(async () => {})
  const client = {
    onEvent: () => {},
    init: vi.fn(async () => {}),
    login: vi.fn(async () => {}),
    logout,
    fetchConversations: vi.fn(async () => []),
    fetchHistory: vi.fn(async () => []),
    searchMessages: vi.fn(async () => ({ items: [], hasMore: false })),
    capabilities: { image: true, search: true, voice: true, readReceipt: true },
    markConversationRead: vi.fn(async () => {}),
    deleteConversation: vi.fn(async () => {}),
  }
  setImClientFactory(() => client as unknown as ImClient)
  return { client, logout }
}

/** 把 A 账号的数据塞进所有按账号隔离的 store(字段都走 store 暴露的响应式状态)。 */
async function seedAccountA() {
  const profile = useProfileStore()
  profile.profile = { user_id: 5, nickname: '甲', status: 'complete' } as never

  const bot = useBotStore()
  bot.card = { bound: true, instance: { user_id: 37, name: '林夏' } } as never
  bot.cardLoaded = true
  bot.skip = ['xiaoman']
  bot.memories = [{ id: 'm1', content: '甲的记忆' }] as never
  bot.memoryEnabled = true
  bot.turns = { '9001': { turn_id: 1 } } as never
  bot.turnsLoaded = true

  const discovery = useDiscoveryStore()
  discovery.candidates = [{ user_id: 11, nickname: '候选甲' }] as never
  discovery.index = 0
  discovery.filters = { city: '上海', age_min: 20 }
  discovery.quota = { like_limit: 10, likes_used: 1, likes_remaining: 9 } as never
  discovery.daily = { date: '2026-12-22', candidates: [] } as never
  server.use(mswHttp.post('/api/v1/discovery/swipe', () => HttpResponse.json({ matched: false })))
  await discovery.decide('pass')
  expect(discovery.undoVisible).toBe(true)

  const notifications = useNotificationsStore()
  notifications.items = [{ id: 1, is_read: false }] as never
  notifications.count = 1
  notifications.unread = 3

  const likes = useLikesStore()
  likes.items = [{ user_id: 11 }] as never
  likes.count = 1
  likes.matched = { user_id: 11 } as never

  const visits = useVisitsStore()
  visits.items = [{ user_id: 12 }] as never
  visits.count = 1

  const feed = useFeedStore()
  feed.items = [{ id: 1 }] as never
  feed.count = 1
  const myPosts = useMyPostsStore()
  myPosts.items = [{ id: 4 }] as never
  myPosts.count = 1
  const following = useFollowingFeedStore()
  following.items = [{ id: 2 }] as never
  const favorites = useFavoritesStore()
  favorites.items = [{ id: 3 }] as never
  const postLikes = usePostLikesStore()
  postLikes.items = [{ user_id: 13 }] as never

  const friends = useFriendsStore()
  friends.items = [{ id: 1 }] as never
  friends.count = 1
  friends.direction = 'out'
  friends.status = 'all'

  const stats = useStatsStore()
  stats.period = 'month'
  stats.report = { start: '2026-12-01', end: '2026-12-31' } as never

  const devices = useDevicesStore()
  devices.devices = [{ clientType: 'app', label: 'App', current: false }] as never

  const blocks = useBlocksStore()
  blocks.blocks = [{ user_id: 14 }] as never
  blocks.count = 1

  const chat = useChatStore()
  chat.conversations = [{ peerId: 'u8' }] as never
  chat.messages = { u8: [] }
  chat.peerReadSeq = { u8: 3 }
  chat.status = 'ready'

  return { profile, bot, discovery, notifications, likes, visits, feed, myPosts, following, favorites, postLikes, friends, stats, devices, blocks, chat }
}

/** 断言 A 的账号数据一个不剩。 */
function expectAllCleared() {
  expect(useProfileStore().profile).toBeNull()
  expect(useProfileStore().error).toBe('')

  const bot = useBotStore()
  expect(bot.card).toBeNull()
  expect(bot.cardLoaded).toBe(false)
  expect(bot.skip).toEqual([])
  expect(bot.memories).toEqual([])
  expect(bot.memoryEnabled).toBeNull()
  expect(bot.turns).toEqual({})
  expect(bot.turnsLoaded).toBe(false)

  const discovery = useDiscoveryStore()
  expect(discovery.candidates).toEqual([])
  expect(discovery.index).toBe(0)
  expect(discovery.matched).toBeNull()
  expect(discovery.filters).toEqual({})
  expect(discovery.quota).toBeNull()
  expect(discovery.daily).toBeNull()
  expect(discovery.undoVisible).toBe(false)
  expect(discovery.canUndo).toBe(false)

  const notifications = useNotificationsStore()
  expect(notifications.items).toEqual([])
  expect(notifications.count).toBe(0)
  expect(notifications.unread).toBe(0)

  const likes = useLikesStore()
  expect(likes.items).toEqual([])
  expect(likes.count).toBe(0)
  expect(likes.matched).toBeNull()

  const visits = useVisitsStore()
  expect(visits.items).toEqual([])
  expect(visits.count).toBe(0)

  expect(useFeedStore().items).toEqual([])
  expect(useFeedStore().count).toBe(0)
  expect(useMyPostsStore().items).toEqual([])
  expect(useMyPostsStore().count).toBe(0)
  expect(useFollowingFeedStore().items).toEqual([])
  expect(useFavoritesStore().items).toEqual([])
  expect(usePostLikesStore().items).toEqual([])

  const friends = useFriendsStore()
  expect(friends.items).toEqual([])
  expect(friends.count).toBe(0)
  expect(friends.direction).toBe('in')
  expect(friends.status).toBe('pending')

  const stats = useStatsStore()
  expect(stats.report).toBeNull()
  expect(stats.period).toBe('week')

  expect(useDevicesStore().devices).toEqual([])

  const blocks = useBlocksStore()
  expect(blocks.blocks).toEqual([])
  expect(blocks.count).toBe(0)

  const chat = useChatStore()
  expect(chat.conversations).toEqual([])
  expect(chat.messages).toEqual({})
  expect(chat.peerReadSeq).toEqual({})
  expect(chat.status).toBe('idle')
}

describe('换号时重置按账号隔离的 store(issue #965)', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    sessionEvents._reset()
    resetDrafts()
    tokenStore.clear()
    localStorage.clear()
  })

  it('退出登录清空全部账号 store,换 B 登录后按接口重新拉取', async () => {
    const im = stubIm()
    server.use(verifyAs(5), logoutOk())
    const session = useSessionStore()
    await session.verify('13800000001', '123456')

    const seeded = await seedAccountA()

    await session.logout()

    expectAllCleared()
    expect(im.logout).toHaveBeenCalled()

    // --- B 登录:旧数据不可见,数据按接口重新拉 ---
    server.use(verifyAs(8))
    await session.verify('13800000002', '123456')

    // profile:守卫的 `if (!profile.profile)` 这次必须成立 → 重新拉 B 的资料
    server.use(
      mswHttp.get('/api/v1/users/me', () =>
        HttpResponse.json({ id: 2, user_id: 8, nickname: '乙', status: 'complete' }),
      ),
    )
    expect(seeded.profile.profile).toBeNull()
    await seeded.profile.load()
    expect(seeded.profile.profile?.user_id).toBe(8)
    expect(seeded.profile.profile?.nickname).toBe('乙')

    // bot:`cardLoaded` 已归零 → `ensureCard()` 会真的再打一次接口
    const recommended = vi.fn(() =>
      HttpResponse.json({ bound: false, preview: { persona_slug: 'xiaoman', name: '林夏' } }),
    )
    server.use(mswHttp.get('/api/v1/bots/recommended', recommended))
    await seeded.bot.ensureCard()
    expect(recommended).toHaveBeenCalledTimes(1)
    expect(seeded.bot.cardLoaded).toBe(true)

    // discovery:旧 filters 不会带进 B 的候选请求,撤销窗口也没了
    const candidateQueries: string[] = []
    server.use(
      mswHttp.get('/api/v1/discovery/candidates', ({ request }) => {
        candidateQueries.push(new URL(request.url).search)
        return HttpResponse.json([
          {
            user_id: 21,
            nickname: '丙',
            gender: '',
            age: 25,
            city: '北京',
            bio: '',
            tags: [],
            photos: [],
          },
        ])
      }),
    )
    await seeded.discovery.loadCandidates()
    expect(candidateQueries).toEqual(['?limit=10'])
    expect(seeded.discovery.filters).toEqual({})
    expect(seeded.discovery.undoVisible).toBe(false)
    expect(seeded.discovery.current?.user_id).toBe(21)
  })

  it('被顶下线同样走这条唯一通道(不是只在设置页退出时清)', async () => {
    const im = stubIm()
    server.use(verifyAs(5))
    const session = useSessionStore()
    await session.verify('13800000001', '123456')

    await seedAccountA()

    sessionEvents.emitKickedOffline('revoked')

    expect(session.kicked).toBe(true)
    expectAllCleared()
    expect(im.logout).toHaveBeenCalled()
  })

  it('会话过期(刷新失败)同样清空', async () => {
    const im = stubIm()
    server.use(verifyAs(5))
    const session = useSessionStore()
    await session.verify('13800000001', '123456')

    await seedAccountA()

    sessionEvents.emitSessionExpired()

    expect(session.status).toBe('loggedOut')
    expectAllCleared()
    expect(im.logout).toHaveBeenCalled()
  })

  it('换号后路由守卫重新拉新账号资料(profile 不再残留导致跳过 load)', async () => {
    const im = stubIm()
    server.use(verifyAs(5))
    const session = useSessionStore()
    await session.verify('13800000001', '123456')

    const profile = useProfileStore()
    profile.profile = { user_id: 5, nickname: '甲', status: 'complete' } as unknown as Profile

    // A 被顶下线 → B 登录
    sessionEvents.emitKickedOffline()
    expect(profile.profile).toBeNull()
    server.use(verifyAs(8))
    await session.verify('13800000002', '123456')

    server.use(
      mswHttp.get('/api/v1/users/me', () =>
        HttpResponse.json({ id: 2, user_id: 8, nickname: '乙', status: 'complete' }),
      ),
    )

    // 进一个受保护路由:守卫看到 profile 为空,必须重新 load 到 B 的资料
    const router = createAppRouter()
    await router.push('/settings/about')

    expect(router.currentRoute.value.path).toBe('/settings/about')
    expect(profile.profile?.user_id).toBe(8)
    expect(profile.profile?.nickname).toBe('乙')
    expect(im.logout).toHaveBeenCalled()
  })
})
