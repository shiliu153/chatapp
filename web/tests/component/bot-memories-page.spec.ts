import { flushPromises, mount } from '@vue/test-utils'
import { HttpResponse, http as mswHttp } from 'msw'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, describe, expect, it } from 'vitest'
import MemoriesPage from '@/features/bot/MemoriesPage.vue'
import { primevuePlugin } from '../support/ember'
import { freshPinia } from '../support/pinia'
import { server } from '../support/server'

/**
 * 记忆管理二级页(P2 / T14;page spec `2026-12-06-bot-pages-spec.md` §4)。
 *
 * 逐条对上规范与 #591 的验收口径:
 * - 列表:六类 chip 中文名 + 正文 + 日期 + 「删除」;
 * - 删一条 → 行消失、**不弹 Toast**(列表本身就是反馈);
 * - 清空 → Dialog 二次确认(明确动词「清空」)→ 切空态 + Toast「已清空」;
 * - 开关关闭后**列表仍在**(设计稿 §6.6:关掉只是不再产生新记忆);
 * - 503 → 「记忆暂时读不到」+ 重试(卡片内错误态,不是整页错误页);
 * - 分页用 next_cursor 的「加载更多」,不做无限滚动。
 */

/** PATCH /bots/binding 的响应形状(写开关之后两个开关的真值) */
const state = (memoryEnabled = true) => ({
  memory_enabled: memoryEnabled,
  proactive_enabled: true,
})

/** GET /bots/binding 的响应形状(读开关:比 PATCH 多一个 `status`) */
const readState = (memoryEnabled = true) => ({ ...state(memoryEnabled), status: 'active' })

const memory = (id: string, kind: string, content: string) => ({
  id,
  kind,
  content,
  salience: 4,
  pinned: false,
  created_at: '2026-12-03T10:00:00+08:00',
})

const ITEMS = [
  memory('m1', 'fact', '她叫林夏,在杭州做设计'),
  memory('m2', 'preference', '喜欢下雨天听老歌'),
  memory('m3', 'event', '上周三聊到搬家'),
  memory('m4', 'relation', '养了一只叫豆豆的猫'),
  memory('m5', 'boundary', '不想聊前任'),
  memory('m6', 'goal', '想在今年学会游泳'),
]

/** 默认把记忆页要用的接口都铺好,各用例只覆盖自己要改的那一条 */
function useDefaultHandlers() {
  server.use(
    mswHttp.get('/api/v1/bots/memories', () =>
      HttpResponse.json({ items: ITEMS, next_cursor: null }),
    ),
    mswHttp.delete('/api/v1/bots/memories/:id', () => new HttpResponse(null, { status: 204 })),
    mswHttp.delete('/api/v1/bots/memories', () => new HttpResponse(null, { status: 204 })),
    mswHttp.get('/api/v1/bots/binding', () => HttpResponse.json(readState())),
    mswHttp.patch('/api/v1/bots/binding', () => HttpResponse.json(state())),
  )
}

async function mountPage() {
  const pinia = freshPinia()
  const blank = { template: '<div/>' }
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'discovery', component: blank },
      { path: '/settings', name: 'settings', component: blank },
      { path: '/bot/memories', name: 'bot-memories', component: blank },
    ],
  })
  await router.push('/bot/memories')
  await router.isReady()
  const w = mount(MemoriesPage, { global: { plugins: [pinia, router, primevuePlugin] } })
  await flushPromises()
  return { w, router }
}

describe('MemoriesPage:列表', () => {
  beforeEach(useDefaultHandlers)

  it('六类记忆各给中文 chip,正文与日期都在', async () => {
    const { w } = await mountPage()
    const rows = w.findAll('[data-test="memories-row"]')

    expect(rows).toHaveLength(6)
    expect(rows.map((row) => row.find('.ember-chip').text())).toEqual([
      '事实',
      '偏好',
      '事件',
      '关系',
      '边界',
      '目标',
    ])
    expect(rows[0].text()).toContain('她叫林夏,在杭州做设计')
    expect(rows[0].text()).toContain('2026-12-03')
  })

  it('删一条:该行消失,不弹 Toast', async () => {
    const { w } = await mountPage()

    await w.findAll('[data-test="memories-delete"]')[0].trigger('click')
    await flushPromises()

    const rows = w.findAll('[data-test="memories-row"]')
    expect(rows).toHaveLength(5)
    expect(w.text()).not.toContain('她叫林夏,在杭州做设计')
    // 列表本身就是反馈:删一条不弹 Toast(§4.2)
    expect(w.find('.ember-toast').exists()).toBe(false)
  })

  it('删除中:该行换转圈', async () => {
    server.use(
      mswHttp.delete('/api/v1/bots/memories/:id', async () => {
        await new Promise((resolve) => setTimeout(resolve, 20))
        return new HttpResponse(null, { status: 204 })
      }),
    )
    const { w } = await mountPage()

    await w.findAll('[data-test="memories-delete"]')[0].trigger('click')
    // 请求还在飞:该行右侧换成 16 转圈(§4.2「删除中」)
    expect(w.find('[data-test="memories-row-busy"]').exists()).toBe(true)

    // 假网络里那条 DELETE 故意拖了 20ms,等它回来再看
    await new Promise((resolve) => setTimeout(resolve, 40))
    await flushPromises()
    expect(w.find('[data-test="memories-row-busy"]').exists()).toBe(false)
  })

  it('清空:Dialog 二次确认 → 空态 + Toast「已清空」', async () => {
    let cleared = 0
    server.use(
      mswHttp.delete('/api/v1/bots/memories', () => {
        cleared += 1
        return new HttpResponse(null, { status: 204 })
      }),
    )
    const { w } = await mountPage()

    await w.find('[data-test="memories-clear"]').trigger('click')
    await flushPromises()
    // 破坏性确认必须写动词本身,不是「确定」;且带图标(§9.3)
    expect(w.find('.bot-clear-dialog__confirm').text()).toBe('清空')
    expect(w.find('.bot-clear-dialog__icon').exists()).toBe(true)

    await w.find('.bot-clear-dialog__confirm').trigger('click')
    await flushPromises()

    expect(cleared).toBe(1)
    expect(w.findAll('[data-test="memories-row"]')).toHaveLength(0)
    expect(w.text()).toContain('还没有记住什么')
    expect(w.find('.ember-toast').text()).toBe('已清空')
  })

  it('加载更多:按 next_cursor 追加,不替换已有行', async () => {
    const cursors: (string | null)[] = []
    server.use(
      mswHttp.get('/api/v1/bots/memories', ({ request }) => {
        const cursor = new URL(request.url).searchParams.get('cursor')
        cursors.push(cursor)
        return cursor
          ? HttpResponse.json({ items: [memory('m7', 'goal', '想养一只狗')], next_cursor: null })
          : HttpResponse.json({ items: ITEMS, next_cursor: 'c1' })
      }),
    )
    const { w } = await mountPage()

    expect(w.findAll('[data-test="memories-row"]')).toHaveLength(6)
    await w.find('[data-test="memories-more"]').trigger('click')
    await flushPromises()

    expect(cursors).toEqual([null, 'c1'])
    expect(w.findAll('[data-test="memories-row"]')).toHaveLength(7)
    expect(w.find('[data-test="memories-more"]').exists()).toBe(false)
  })
})

describe('MemoriesPage:开关', () => {
  beforeEach(useDefaultHandlers)

  it('关掉记忆:列表仍然可见、仍可删(已有记忆保留)', async () => {
    const bodies: unknown[] = []
    server.use(
      mswHttp.patch('/api/v1/bots/binding', async ({ request }) => {
        const body = (await request.json()) as { memory_enabled?: boolean }
        bodies.push(body)
        return HttpResponse.json(state(body.memory_enabled ?? true))
      }),
    )
    const { w } = await mountPage()

    const input = w.find('[data-test="memories-switch"] input')
    await input.setValue(false)
    await flushPromises()

    // 首屏的读走 GET(见默认处理器),PATCH 只在用户真的拨开关时发一次
    expect(bodies).toEqual([{ memory_enabled: false }])
    expect(w.find('[data-test="memories-switch"] input').attributes('aria-checked')).toBe('false')
    // 关掉只是不再产生新记忆:列表照样在,删除按钮也在
    expect(w.findAll('[data-test="memories-row"]')).toHaveLength(6)
    expect(w.findAll('[data-test="memories-delete"]')).toHaveLength(6)
  })

  it('后端返回 memory_enabled=false 时,开关首屏就是关的', async () => {
    server.use(
      mswHttp.get('/api/v1/bots/binding', () => HttpResponse.json(readState(false))),
    )
    const { w } = await mountPage()

    expect(w.find('[data-test="memories-switch"] input').attributes('aria-checked')).toBe('false')
  })

  it('开关失败:回滚并给一行文案', async () => {
    server.use(
      // 首屏读到「关着」,用户拨到「开着」时后端 503 → 开关回滚成关、页面落一行文案
      mswHttp.get('/api/v1/bots/binding', () => HttpResponse.json(readState(false))),
      mswHttp.patch('/api/v1/bots/binding', () =>
        HttpResponse.json({ code: 503, message: '记忆暂时读不到' }, { status: 503 }),
      ),
    )
    const { w } = await mountPage()

    await w.find('[data-test="memories-switch"] input').setValue(true)
    await flushPromises()

    expect(w.find('.memories__error').text()).toBe('记忆暂时读不到')
    expect(w.find('[data-test="memories-switch"] input').attributes('aria-checked')).toBe('false')
  })
})

describe('MemoriesPage:加载 / 空 / 错误 / 未绑定', () => {
  it('空态:纯文案变体,不拿灰色图标占位', async () => {
    server.use(
      mswHttp.get('/api/v1/bots/memories', () => HttpResponse.json({ items: [], next_cursor: null })),
      mswHttp.get('/api/v1/bots/binding', () => HttpResponse.json(readState())),
    )
    const { w } = await mountPage()

    expect(w.text()).toContain('还没有记住什么')
    expect(w.find('.ember-empty').exists()).toBe(true)
    expect(w.find('.ember-empty img').exists()).toBe(false)
  })

  it('503:卡片内错误态 + 重试', async () => {
    let reads = 0
    server.use(
      mswHttp.get('/api/v1/bots/memories', () => {
        reads += 1
        return reads === 1
          ? HttpResponse.json({ code: 503, message: '记忆存储暂时不可用' }, { status: 503 })
          : HttpResponse.json({ items: ITEMS, next_cursor: null })
      }),
      mswHttp.get('/api/v1/bots/binding', () => HttpResponse.json(readState())),
    )
    const { w } = await mountPage()

    expect(w.text()).toContain('记忆暂时读不到')

    await w.find('[data-test="memories-retry"]').trigger('click')
    await flushPromises()

    expect(w.findAll('[data-test="memories-row"]')).toHaveLength(6)
  })

  it('还没绑定(40304):给「去遇见」的空态,不是错误', async () => {
    server.use(
      mswHttp.get('/api/v1/bots/memories', () =>
        HttpResponse.json({ code: 40304, message: '还没有建立会话' }, { status: 403 }),
      ),
      mswHttp.get('/api/v1/bots/binding', () =>
        HttpResponse.json({ code: 40304, message: '还没有建立会话' }, { status: 403 }),
      ),
    )
    const { w } = await mountPage()

    expect(w.text()).toContain('还没有和 Ta 开始聊')
    // 没有绑定时不摆一个注定 403 的开关
    expect(w.find('[data-test="memories-switch"]').exists()).toBe(false)
  })
})
