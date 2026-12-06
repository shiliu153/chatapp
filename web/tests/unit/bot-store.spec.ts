import { createPinia, setActivePinia } from 'pinia'
import { HttpResponse, http as mswHttp } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'
import { BOT_SKIP_MAX } from '@/api/bots'
import { ApiError } from '@/api/error'
import { useBotStore } from '@/stores/bot'
import { server } from '../support/server'

/**
 * 感情 bot 的 store(P2 / T14):发现页那张卡片的状态机 + 绑定 + 记忆列表。
 *
 * 钉住的是 issue #591 验收口径里「会判红」的几条:
 * 「换一个」累积 `skip` 且**不建绑定**、`skip` 攒到 32 个后不再发请求、
 * `40303` 整行不渲染(不是错误态)、绑定 503 时错误原样上抛(页面只弹 Toast)、
 * 记忆列表分页 / 删一条 / 清空 / 开关回滚。
 */

const preview = (slug = 'xiaoman', online = true) => ({
  persona_slug: slug,
  name: '林夏',
  gender: 'female',
  age: 25,
  city: '绍兴',
  occupation: '绘本作者',
  avatar_url: 'https://cdn/a.webp',
  tagline: '一个愿意听你说话的树洞',
  online,
})

const instance = (userId = 37) => ({
  user_id: userId,
  name: '林夏',
  city: '绍兴',
  occupation: '绘本作者',
  avatar_url: 'https://cdn/a.webp',
  session_id: 9,
})

const memory = (id: string, kind = 'fact', content = '她叫林夏,在杭州做设计') => ({
  id,
  kind,
  content,
  salience: 4,
  pinned: false,
  created_at: '2026-12-03T10:00:00+08:00',
})

const page403 = () =>
  HttpResponse.json({ code: 40303, message: '暂时没有可用的推荐', request_id: 'r' }, { status: 403 })

describe('bot store:发现页卡片', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('未绑定:落一张预览卡', async () => {
    server.use(
      mswHttp.get('/api/v1/bots/recommended', () =>
        HttpResponse.json({ bound: false, preview: preview() }),
      ),
    )
    const store = useBotStore()

    await store.loadCard()

    expect(store.card?.bound).toBe(false)
    expect(store.preview?.persona_slug).toBe('xiaoman')
    expect(store.face?.name).toBe('林夏')
    expect(store.cardHidden).toBe(false)
    expect(store.cardLoaded).toBe(true)
  })

  it('已绑定:直接给当前实例,没有预览', async () => {
    server.use(
      mswHttp.get('/api/v1/bots/recommended', () =>
        HttpResponse.json({ bound: true, instance: instance() }),
      ),
    )
    const store = useBotStore()

    await store.loadCard()

    expect(store.bound).toBe(true)
    expect(store.preview).toBeNull()
    expect(store.botUserId).toBe(37)
  })

  it('40303(原型没种):整行不渲染,不算错误', async () => {
    server.use(mswHttp.get('/api/v1/bots/recommended', page403))
    const store = useBotStore()

    await store.loadCard()

    expect(store.cardHidden).toBe(true)
    expect(store.cardError).toBe('')
    expect(store.card).toBeNull()
  })

  it('其它失败:卡片位置给一行文案,发现页主体照常(不抛)', async () => {
    server.use(
      mswHttp.get('/api/v1/bots/recommended', () =>
        HttpResponse.json({ code: 50002, message: '服务器开小差了', request_id: 'r' }, { status: 500 }),
      ),
    )
    const store = useBotStore()

    await store.loadCard()

    expect(store.cardError).toBe('服务器开小差了')
    expect(store.cardHidden).toBe(false)
  })

  it('已经拉过就不再重拉(ensureCard 是会话内一次)', async () => {
    let calls = 0
    server.use(
      mswHttp.get('/api/v1/bots/recommended', () => {
        calls += 1
        return HttpResponse.json({ bound: false, preview: preview() })
      }),
    )
    const store = useBotStore()

    await store.ensureCard()
    await store.ensureCard()

    expect(calls).toBe(1)
  })
})

describe('bot store:「换一个」', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('把当前 persona_slug 累进 skip,**不**建绑定', async () => {
    const skips: string[] = []
    let binds = 0
    server.use(
      mswHttp.get('/api/v1/bots/recommended', ({ request }) => {
        const skip = new URL(request.url).searchParams.get('skip') ?? ''
        skips.push(skip)
        return HttpResponse.json({
          bound: false,
          preview: preview(skip.includes('xiaoman') ? 'ayao' : 'xiaoman'),
        })
      }),
      mswHttp.post('/api/v1/bots/bind', () => {
        binds += 1
        return HttpResponse.json({ bound: true, ...instance() })
      }),
    )
    const store = useBotStore()
    await store.loadCard()

    await store.shuffle()

    expect(skips).toEqual(['', 'xiaoman'])
    expect(store.skip).toEqual(['xiaoman'])
    expect(store.preview?.persona_slug).toBe('ayao')
    expect(binds).toBe(0)
  })

  it('连续换到 32 个后 skipBlocked,且不再发请求', async () => {
    const skips: string[] = []
    server.use(
      mswHttp.get('/api/v1/bots/recommended', ({ request }) => {
        const raw = new URL(request.url).searchParams.get('skip') ?? ''
        skips.push(raw)
        const used = raw ? raw.split(',') : []
        // 每换一次就给一个没见过的新原型代号
        return HttpResponse.json({ bound: false, preview: preview(`p${used.length}`) })
      }),
    )
    const store = useBotStore()
    await store.loadCard()

    for (let index = 0; index < BOT_SKIP_MAX + 1; index += 1) {
      await store.shuffle()
    }

    expect(store.skip).toHaveLength(BOT_SKIP_MAX)
    expect(store.skipBlocked).toBe(true)
    // 首屏 1 次 + 换 32 次 = 33;第 33 次「换一个」被闸挡住,不再请求
    expect(skips).toHaveLength(BOT_SKIP_MAX + 1)
  })
})

describe('bot store:绑定', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('未绑定 → POST /bots/bind 带 persona_slug,卡片就地切已绑定', async () => {
    let body: unknown = null
    server.use(
      mswHttp.get('/api/v1/bots/recommended', () =>
        HttpResponse.json({ bound: false, preview: preview() }),
      ),
      mswHttp.post('/api/v1/bots/bind', async ({ request }) => {
        body = await request.json()
        return HttpResponse.json({ bound: true, ...instance(41) }, { status: 201 })
      }),
    )
    const store = useBotStore()
    await store.loadCard()

    const userId = await store.startChat()

    expect(body).toEqual({ persona_slug: 'xiaoman' })
    expect(userId).toBe(41)
    expect(store.bound).toBe(true)
    expect(store.botUserId).toBe(41)
  })

  it('已绑定 → 直接给 user_id,不发请求', async () => {
    let binds = 0
    server.use(
      mswHttp.get('/api/v1/bots/recommended', () =>
        HttpResponse.json({ bound: true, instance: instance(37) }),
      ),
      mswHttp.post('/api/v1/bots/bind', () => {
        binds += 1
        return HttpResponse.json({ bound: true, ...instance() })
      }),
    )
    const store = useBotStore()
    await store.loadCard()

    expect(await store.startChat()).toBe(37)
    expect(binds).toBe(0)
  })

  it('503(IM 不可用)→ 错误上抛给页面,卡片保持原样', async () => {
    server.use(
      mswHttp.get('/api/v1/bots/recommended', () =>
        HttpResponse.json({ bound: false, preview: preview() }),
      ),
      mswHttp.post('/api/v1/bots/bind', () =>
        HttpResponse.json({ code: 503, message: 'IM 服务暂时不可用,请稍后重试' }, { status: 503 }),
      ),
    )
    const store = useBotStore()
    await store.loadCard()

    await expect(store.startChat()).rejects.toBeInstanceOf(ApiError)
    expect(store.bound).toBe(false)
    expect(store.preview?.persona_slug).toBe('xiaoman')
    expect(store.binding).toBe(false)
  })

  it('结束会话:带上 purge 并把绑定态与记忆一起清掉', async () => {
    let purge: string | null = null
    server.use(
      mswHttp.get('/api/v1/bots/recommended', () =>
        HttpResponse.json({ bound: true, instance: instance(37) }),
      ),
      mswHttp.delete('/api/v1/bots/bind', ({ request }) => {
        purge = new URL(request.url).searchParams.get('purge')
        return new HttpResponse(null, { status: 204 })
      }),
    )
    const store = useBotStore()
    await store.loadCard()
    store.memories = [memory('m1')]

    await store.endBinding({ purge: true })

    expect(purge).toBe('1')
    expect(store.bound).toBe(false)
    expect(store.memories).toEqual([])
  })
})

describe('bot store:记忆', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('开关:首屏走只读的 GET,拿回真实值', async () => {
    const methods: string[] = []
    server.use(
      mswHttp.get('/api/v1/bots/binding', ({ request }) => {
        methods.push(request.method)
        return HttpResponse.json({
          memory_enabled: false,
          proactive_enabled: true,
          status: 'active',
        })
      }),
    )
    const store = useBotStore()

    await store.loadBindingState()

    // 读开关只能读:`PATCH` 那条路没被碰过(全局假网络未处理请求即报错)
    expect(methods).toEqual(['GET'])
    expect(store.memoryEnabled).toBe(false)
    expect(store.notBound).toBe(false)
  })

  it('开关:没有绑定(40304)→ notBound,不抛错', async () => {
    server.use(
      mswHttp.get('/api/v1/bots/binding', () =>
        HttpResponse.json({ code: 40304, message: '还没有建立会话' }, { status: 403 }),
      ),
    )
    const store = useBotStore()

    await expect(store.loadBindingState()).resolves.toBeUndefined()

    expect(store.notBound).toBe(true)
    expect(store.memoryEnabled).toBeNull()
  })

  it('开关:乐观切态,失败回滚', async () => {
    server.use(
      mswHttp.patch('/api/v1/bots/binding', () =>
        HttpResponse.json({ code: 503, message: '记忆暂时读不到' }, { status: 503 }),
      ),
    )
    const store = useBotStore()
    store.memoryEnabled = true

    await expect(store.setMemoryEnabled(false)).rejects.toBeInstanceOf(ApiError)

    expect(store.memoryEnabled).toBe(true)
    expect(store.memorySaving).toBe(false)
  })

  it('列表:首页 + 加载更多按 next_cursor 追加', async () => {
    const urls: (string | null)[] = []
    server.use(
      mswHttp.get('/api/v1/bots/memories', ({ request }) => {
        const cursor = new URL(request.url).searchParams.get('cursor')
        urls.push(cursor)
        return HttpResponse.json(
          cursor
            ? { items: [memory('m2', 'goal')], next_cursor: null }
            : { items: [memory('m1')], next_cursor: 'c1' },
        )
      }),
    )
    const store = useBotStore()

    await store.loadMemories(true)
    expect(store.memories.map((item) => item.id)).toEqual(['m1'])
    expect(store.hasMoreMemories).toBe(true)

    await store.loadMoreMemories()
    expect(store.memories.map((item) => item.id)).toEqual(['m1', 'm2'])
    expect(store.hasMoreMemories).toBe(false)
    expect(urls).toEqual([null, 'c1'])
  })

  it('列表 40304(没有绑定)→ notBound,不是错误', async () => {
    server.use(
      mswHttp.get('/api/v1/bots/memories', () =>
        HttpResponse.json({ code: 40304, message: '还没有建立会话' }, { status: 403 }),
      ),
    )
    const store = useBotStore()

    await store.loadMemories(true)

    expect(store.notBound).toBe(true)
    expect(store.memoriesError).toBe('')
  })

  it('删一条:成功即从列表移除', async () => {
    let deleted = ''
    server.use(
      mswHttp.get('/api/v1/bots/memories', () =>
        HttpResponse.json({ items: [memory('m1'), memory('m2')], next_cursor: null }),
      ),
      mswHttp.delete('/api/v1/bots/memories/:id', ({ params }) => {
        deleted = String(params.id)
        return new HttpResponse(null, { status: 204 })
      }),
    )
    const store = useBotStore()
    await store.loadMemories(true)

    await store.removeMemory('m1')

    expect(deleted).toBe('m1')
    expect(store.memories.map((item) => item.id)).toEqual(['m2'])
    expect(store.busyMemoryId).toBeNull()
  })

  it('清空:列表与游标一起清掉', async () => {
    server.use(
      mswHttp.get('/api/v1/bots/memories', () =>
        HttpResponse.json({ items: [memory('m1')], next_cursor: 'c1' }),
      ),
      mswHttp.delete('/api/v1/bots/memories', () => new HttpResponse(null, { status: 204 })),
    )
    const store = useBotStore()
    await store.loadMemories(true)

    await store.clearAllMemories()

    expect(store.memories).toEqual([])
    expect(store.nextCursor).toBeNull()
    expect(store.clearing).toBe(false)
  })
})
