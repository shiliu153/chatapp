import { flushPromises, mount } from '@vue/test-utils'
import { HttpResponse, http as mswHttp } from 'msw'
import { createMemoryHistory, createRouter, type Router } from 'vue-router'
import { beforeEach, describe, expect, it } from 'vitest'
import BotCard from '@/features/discovery/BotCard.vue'
import { BOT_SKIP_MAX } from '@/api/bots'
import { useBotStore } from '@/stores/bot'
import { freshPinia } from '../support/pinia'
import { server } from '../support/server'

/**
 * 发现页 bot 卡片(P2 / T14;page spec `2026-12-06-bot-pages-spec.md` §3)。
 *
 * 逐条对上规范:
 * - 三态:未绑定「开始聊天」/ 已绑定「继续聊」/ 离线「Ta 现在不在」且按钮**禁用**;
 * - 点卡片 = `POST /bots/bind` → 跳 `/chat/u<id>`;已绑定不再发请求;
 * - 「换一个」累积 `skip` 且**不建绑定**;攒满 32 个后禁用;
 * - 503 只弹 Toast、卡片不动;
 * - `40303` 整行不渲染;错误只占卡片位置 + 「重试」。
 */

const blank = { template: '<div/>' }

const preview = (overrides: Record<string, unknown> = {}) => ({
  persona_slug: 'xiaoman',
  name: '林夏',
  gender: 'female',
  age: 25,
  city: '绍兴',
  occupation: '绘本作者',
  avatar_url: 'https://cdn/a.webp',
  tagline: '一个愿意听你说话的树洞',
  online: true,
  ...overrides,
})

const instance = { user_id: 37, name: '林夏', city: '绍兴', occupation: '绘本作者', avatar_url: 'https://cdn/a.webp', session_id: 9 }

/** 预置 store 状态(卡片已经拉过),再挂载:不然挂载会真的去打 `/bots/recommended`。 */
async function mountCard(setup: (store: ReturnType<typeof useBotStore>) => void = () => {}) {
  const pinia = freshPinia()
  const store = useBotStore()
  store.cardLoaded = true
  setup(store)
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'discovery', component: blank },
      { path: '/chat/:peerId', name: 'chat', component: blank },
    ],
  })
  await router.push('/')
  await router.isReady()
  const w = mount(BotCard, { global: { plugins: [pinia, router] } })
  await flushPromises()
  return { w, store, router: router as Router }
}

describe('BotCard:三态', () => {
  beforeEach(() => undefined)

  it('未绑定:名字 + tagline + 在线点 + 「开始聊天」+ 「换一个」', async () => {
    const { w } = await mountCard((store) => {
      store.card = { bound: false, preview: preview() }
    })

    expect(w.find('.bot-card__name').text()).toBe('林夏')
    expect(w.find('.bot-card__tagline').text()).toBe('一个愿意听你说话的树洞')
    expect(w.find('[data-test="bot-card-action"]').text()).toBe('开始聊天')
    expect(w.find('.ember-avatar__online').exists()).toBe(true)
    expect(w.find('[data-test="bot-card-shuffle"]').attributes('aria-label')).toBe('换一个推荐')
  })

  it('已绑定:tagline 换「继续你们的话题」,按钮「继续聊」,没有「换一个」', async () => {
    const { w } = await mountCard((store) => {
      store.card = { bound: true, instance }
    })

    expect(w.find('.bot-card__tagline').text()).toBe('继续你们的话题')
    expect(w.find('[data-test="bot-card-action"]').text()).toBe('继续聊')
    expect(w.find('[data-test="bot-card-shuffle"]').exists()).toBe(false)
  })

  it('离线:文案直说「Ta 现在不在」,按钮与卡片主体都禁用,「换一个」仍可用', async () => {
    const { w } = await mountCard((store) => {
      store.card = { bound: false, preview: preview({ online: false }) }
    })

    const action = w.find('[data-test="bot-card-action"]')
    expect(action.text()).toBe('Ta 现在不在')
    expect(action.attributes('disabled')).toBeDefined()
    expect(w.find('[data-test="bot-card-main"]').attributes('disabled')).toBeDefined()
    // 颜色不是唯一线索:在线点也不渲染成「在线」
    expect(w.find('.ember-avatar__online').exists()).toBe(false)
    // 「换一个」换的是推荐,与这位在不在线无关
    expect(w.find('[data-test="bot-card-shuffle"]').attributes('disabled')).toBeUndefined()
  })

  it('读屏名按 §3.4:名字,tagline,在线', async () => {
    const { w } = await mountCard((store) => {
      store.card = { bound: false, preview: preview() }
    })

    expect(w.find('[data-test="bot-card-main"]').attributes('aria-label')).toBe(
      '林夏，一个愿意听你说话的树洞，在线',
    )
  })
})

describe('BotCard:交互', () => {
  it('未绑定点卡片 → POST /bots/bind → 跳会话', async () => {
    let body: unknown = null
    server.use(
      mswHttp.post('/api/v1/bots/bind', async ({ request }) => {
        body = await request.json()
        return HttpResponse.json({ bound: true, ...instance }, { status: 201 })
      }),
    )
    const { w, router } = await mountCard((store) => {
      store.card = { bound: false, preview: preview() }
    })

    await w.find('[data-test="bot-card-main"]').trigger('click')
    await flushPromises()

    expect(body).toEqual({ persona_slug: 'xiaoman' })
    expect(router.currentRoute.value.name).toBe('chat')
    expect(router.currentRoute.value.params.peerId).toBe('u37')
  })

  it('已绑定点「继续聊」不发请求,直接进会话', async () => {
    let binds = 0
    server.use(
      mswHttp.post('/api/v1/bots/bind', () => {
        binds += 1
        return HttpResponse.json({ bound: true, ...instance })
      }),
    )
    const { w, router } = await mountCard((store) => {
      store.card = { bound: true, instance }
    })

    await w.find('[data-test="bot-card-action"]').trigger('click')
    await flushPromises()

    expect(binds).toBe(0)
    expect(router.currentRoute.value.params.peerId).toBe('u37')
  })

  it('绑定 503:弹 Toast,Ta 的卡片保持原样', async () => {
    server.use(
      mswHttp.post('/api/v1/bots/bind', () =>
        HttpResponse.json({ code: 503, message: 'IM 服务暂时不可用' }, { status: 503 }),
      ),
    )
    const { w, store } = await mountCard((s) => {
      s.card = { bound: false, preview: preview() }
    })

    await w.find('[data-test="bot-card-main"]').trigger('click')
    await flushPromises()

    expect(w.find('.ember-toast').text()).toBe('Ta 现在有点忙，稍后再试')
    expect(store.bound).toBe(false)
    expect(w.find('[data-test="bot-card"]').exists()).toBe(true)
  })

  it('「换一个」:把当前 persona_slug 带进 skip,且不触发绑定', async () => {
    const skips: (string | null)[] = []
    let binds = 0
    server.use(
      mswHttp.get('/api/v1/bots/recommended', ({ request }) => {
        skips.push(new URL(request.url).searchParams.get('skip'))
        return HttpResponse.json({ bound: false, preview: preview({ persona_slug: 'ayao', name: '阿遥' }) })
      }),
      mswHttp.post('/api/v1/bots/bind', () => {
        binds += 1
        return HttpResponse.json({ bound: true, ...instance })
      }),
    )
    const { w } = await mountCard((store) => {
      store.card = { bound: false, preview: preview() }
    })

    await w.find('[data-test="bot-card-shuffle"]').trigger('click')
    await flushPromises()

    expect(skips).toEqual(['xiaoman'])
    expect(binds).toBe(0)
    expect(w.find('.bot-card__name').text()).toBe('阿遥')
  })

  it('skip 攒满 32 个:「换一个」禁用', async () => {
    const { w } = await mountCard((store) => {
      store.card = { bound: false, preview: preview() }
      store.skip = Array.from({ length: BOT_SKIP_MAX }, (_, index) => `p${index}`)
    })

    expect(w.find('[data-test="bot-card-shuffle"]').attributes('disabled')).toBeDefined()
  })
})

describe('BotCard:加载 / 错误 / 空', () => {
  it('加载中给同形状骨架', async () => {
    const { w } = await mountCard((store) => {
      store.cardLoaded = true
      store.cardLoading = true
    })

    expect(w.find('[data-test="bot-card-skeleton"]').exists()).toBe(true)
  })

  it('错误只占卡片位置:一行文案 + 重试', async () => {
    const { w, store } = await mountCard((s) => {
      s.cardError = '服务器开小差了'
    })

    expect(w.find('.bot-card__error').text()).toBe('服务器开小差了')
    expect(w.find('[data-test="bot-card-retry"]').exists()).toBe(true)

    server.use(
      mswHttp.get('/api/v1/bots/recommended', () =>
        HttpResponse.json({ bound: false, preview: preview() }),
      ),
    )
    await w.find('[data-test="bot-card-retry"]').trigger('click')
    await flushPromises()

    expect(store.card?.bound).toBe(false)
    expect(w.find('[data-test="bot-card"]').exists()).toBe(true)
  })

  it('40303(原型没种):整行不渲染', async () => {
    const { w } = await mountCard((store) => {
      store.cardHidden = true
    })

    expect(w.find('.bot-card-slot').exists()).toBe(false)
    expect(w.find('.bot-card').exists()).toBe(false)
  })
})
