import { flushPromises, mount } from '@vue/test-utils'
import { HttpResponse, http as mswHttp } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import FriendRequestsPage from '@/features/friends/FriendRequestsPage.vue'
import { primevuePlugin } from '../support/ember'
import { freshPinia } from '../support/pinia'
import { server } from '../support/server'

/**
 * 好友申请收件箱(W1 / 计划 Task 17,契约 discovery.md §3.14–§3.17)。
 *
 * 断言的是四件用户能看到的事:列表渲染、同意 / 拒绝 / 撤回后的刷新与跳转、
 * 空态文案、**业务码 → 文案映射**(含 429 的 `Retry-After` 倒计时禁用按钮)。
 */
const { push } = vi.hoisted(() => ({ push: vi.fn() }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))

const ENDPOINT = '/api/v1/friends/requests'

/** 一条申请:`from_user` 是申请人、`to_user` 是被申请人(discovery.md §3.13)。 */
function entry(id: number, patch: Record<string, unknown> = {}) {
  return {
    id,
    status: 'pending',
    message: '你好',
    created_at: new Date(Date.now() - 5 * 60_000).toISOString(),
    from_user: { user_id: 21, nickname: `申请人${id}`, avatar_url: null },
    to_user: { user_id: 9, nickname: '我', avatar_url: null },
    ...patch,
  }
}

function page(results: unknown[]) {
  return { count: results.length, next_cursor: null, has_more: false, results }
}

function mountPage() {
  return mount(FriendRequestsPage, {
    global: {
      plugins: [freshPinia(), primevuePlugin],
      stubs: { RouterLink: { template: '<a><slot /></a>' } },
    },
  })
}

describe('FriendRequestsPage', () => {
  beforeEach(() => push.mockClear())

  it('渲染收到的待处理申请(昵称 + 附言 + 同意 / 拒绝)', async () => {
    server.use(mswHttp.get(ENDPOINT, () => HttpResponse.json(page([entry(1), entry(2)]))))
    const w = mountPage()
    await flushPromises()

    expect(w.findAll('.friend-requests__row')).toHaveLength(2)
    expect(w.text()).toContain('申请人1')
    expect(w.text()).toContain('你好')
    expect(w.text()).toContain('同意')
    expect(w.text()).toContain('拒绝')
    // 页面自带方向说明:Web 不扫码
    expect(w.text()).toContain('扫码请在 App 里操作')
  })

  it('同意后重拉列表并跳到与对方的聊天', async () => {
    let accepted = 0
    let listCalls = 0
    server.use(
      mswHttp.get(ENDPOINT, () => {
        listCalls += 1
        return HttpResponse.json(page(listCalls === 1 ? [entry(1)] : []))
      }),
      mswHttp.post(`${ENDPOINT}/1/accept`, () => {
        accepted += 1
        return HttpResponse.json(entry(1, { status: 'accepted' }))
      }),
    )
    const w = mountPage()
    await flushPromises()

    await w.findAll('.friend-requests__actions button')[1].trigger('click')
    await flushPromises()

    expect(accepted).toBe(1)
    expect(listCalls).toBe(2)
    expect(w.findAll('.friend-requests__row')).toHaveLength(0)
    expect(push).toHaveBeenCalledWith({ name: 'chat', params: { peerId: 'u21' } })
  })

  it('拒绝后从列表里消失(只改状态,不通知申请人)', async () => {
    let rejected = 0
    let listCalls = 0
    server.use(
      mswHttp.get(ENDPOINT, () => {
        listCalls += 1
        return HttpResponse.json(page(listCalls === 1 ? [entry(1), entry(2)] : [entry(2)]))
      }),
      mswHttp.post(`${ENDPOINT}/1/reject`, () => {
        rejected += 1
        return new HttpResponse(null, { status: 204 })
      }),
    )
    const w = mountPage()
    await flushPromises()

    await w.findAll('.friend-requests__actions button')[0].trigger('click')
    await flushPromises()

    expect(rejected).toBe(1)
    expect(w.findAll('.friend-requests__row')).toHaveLength(1)
    expect(w.text()).not.toContain('申请人1')
    expect(push).not.toHaveBeenCalled()
  })

  it('发出的申请可撤回,请求带 direction=out', async () => {
    const seen: string[] = []
    let outCalls = 0
    server.use(
      mswHttp.get(ENDPOINT, ({ request }) => {
        const direction = new URL(request.url).searchParams.get('direction') ?? ''
        seen.push(direction)
        if (direction !== 'out') return HttpResponse.json(page([]))
        outCalls += 1
        return HttpResponse.json(page(outCalls === 1 ? [entry(3)] : []))
      }),
      mswHttp.post(`${ENDPOINT}/3/cancel`, () => new HttpResponse(null, { status: 204 })),
    )
    const w = mountPage()
    await flushPromises()

    // 切到「发出的」段
    const tabs = w.findAll('[role="tab"]')
    await tabs[1].trigger('click')
    await flushPromises()

    expect(seen).toContain('out')
    const cancel = w.find('.friend-requests__actions button')
    expect(cancel.text()).toBe('撤回')

    await cancel.trigger('click')
    await flushPromises()
    expect(w.findAll('.friend-requests__row')).toHaveLength(0)
  })

  it('空态按方向给不同文案', async () => {
    server.use(mswHttp.get(ENDPOINT, () => HttpResponse.json(page([]))))
    const w = mountPage()
    await flushPromises()

    expect(w.find('.ember-empty').exists()).toBe(true)
    expect(w.text()).toContain('还没有人申请加你')
  })

  it('「查看全部历史」把 status 切成 all,再点回待处理', async () => {
    const seen: string[] = []
    server.use(
      mswHttp.get(ENDPOINT, ({ request }) => {
        seen.push(new URL(request.url).searchParams.get('status') ?? '')
        return HttpResponse.json(page([]))
      }),
    )
    const w = mountPage()
    await flushPromises()
    expect(seen).toEqual(['pending'])

    await w.find('.friend-requests__controls .ember-button').trigger('click')
    await flushPromises()
    expect(seen).toContain('all')
    expect(w.text()).toContain('只看待处理')

    await w.find('.friend-requests__controls .ember-button').trigger('click')
    await flushPromises()
    expect(seen[seen.length - 1]).toBe('pending')
  })

  it('有下一页时「加载更多」按游标追加', async () => {
    const cursors: (string | null)[] = []
    server.use(
      mswHttp.get(ENDPOINT, ({ request }) => {
        const before = new URL(request.url).searchParams.get('before')
        cursors.push(before)
        return HttpResponse.json(
          before === 'c1'
            ? { count: 2, next_cursor: null, has_more: false, results: [entry(2)] }
            : { count: 2, next_cursor: 'c1', has_more: true, results: [entry(1)] },
        )
      }),
    )
    const w = mountPage()
    await flushPromises()
    expect(w.findAll('.friend-requests__row')).toHaveLength(1)

    await w.find('.friend-requests__more').trigger('click')
    await flushPromises()

    expect(cursors).toEqual([null, 'c1'])
    expect(w.findAll('.friend-requests__row')).toHaveLength(2)
    expect(w.text()).toContain('申请人2')
  })

  it('40903 翻译成「这一对现在不能加好友」,且不跳转', async () => {
    server.use(
      mswHttp.get(ENDPOINT, () => HttpResponse.json(page([entry(1)]))),
      mswHttp.post(`${ENDPOINT}/1/accept`, () =>
        HttpResponse.json(
          { code: 40903, message: '这一对现在不能加', request_id: 'r' },
          { status: 409 },
        ),
      ),
    )
    const w = mountPage()
    await flushPromises()

    await w.findAll('.friend-requests__actions button')[1].trigger('click')
    await flushPromises()

    expect(w.find('.friend-requests__error').text()).toContain('这一对现在不能加好友')
    expect(push).not.toHaveBeenCalled()
  })

  it('429 带 Retry-After:文案按业务码,按钮进冷却并禁用', async () => {
    server.use(
      mswHttp.get(ENDPOINT, () => HttpResponse.json(page([entry(1)]))),
      mswHttp.post(`${ENDPOINT}/1/reject`, () =>
        HttpResponse.json(
          { code: 42906, message: '对方 24 小时内拒绝过你', request_id: 'r' },
          { status: 429, headers: { 'Retry-After': '30' } },
        ),
      ),
    )
    const w = mountPage()
    await flushPromises()

    await w.findAll('.friend-requests__actions button')[0].trigger('click')
    await flushPromises()

    const error = w.find('.friend-requests__error').text()
    expect(error).toContain('对方刚拒绝过你')
    expect(error).toContain('30 秒后可再试')

    const buttons = w.findAll('.friend-requests__actions button')
    expect(buttons[0].attributes('disabled')).toBeDefined()
    expect(buttons[1].attributes('disabled')).toBeDefined()
  })
})
