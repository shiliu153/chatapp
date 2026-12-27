import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { http, HttpResponse } from 'msw'
import * as api from '@/api/mcp'
import { ApiError } from '@/api/error'
import { useMcpStore } from '@/stores/mcp'
import McpPanel from '@/features/chat/McpPanel.vue'
import { freshPinia } from '../support/pinia'
import { server } from '../support/server'

const base = '/api/v1/bots/mcp'
const empty: api.McpState = { bot_user_id: 37, enabled: true, requests: [], grants: [], last_call: '' }
const pending = {
  ...empty,
  requests: [{ id: 8, provider: '日历服务', region: 'CN', date: '2027-01-01', expires_at: '2099-01-01T00:00:00Z' }],
}
const active = { ...empty, grants: [{ id: 9, provider: '日历服务', once: false }] }

/** 挂载面板：按钮和弹窗用最小桩，组件逻辑与真实 store 照常运行。 */
function mountPanel(pinia: ReturnType<typeof freshPinia>) {
  return mount(McpPanel, {
    props: { peerId: 'u37' },
    global: {
      plugins: [pinia],
      stubs: {
        EmberButton: { template: '<button><slot /></button>' },
        EmberDialog: { props: ['title'], template: '<div><h2>{{ title }}</h2><slot /></div>' },
      },
    },
  })
}

describe('日历授权', () => {
  beforeEach(() => {
    freshPinia()
    useMcpStore().reset('u37')
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('只登记消息编号与搭子账号', async () => {
    let body: unknown
    server.use(http.post(base + '/requests', async ({ request }) => {
      body = await request.json()
      return new HttpResponse(null, { status: 204 })
    }))
    await useMcpStore().register(37, '12345')
    expect(body).toEqual({ bot_user_id: 37, msg_id: '12345' })
  })

  it.each(['once', 'always', 'deny'] as const)('提交 %s 只带决定，刷新以服务端为准', async (choice) => {
    let body: unknown
    server.use(
      http.get(base, () => HttpResponse.json(body ? empty : pending)),
      http.post(base + '/requests/8/decision', async ({ request }) => {
        body = await request.json()
        return new HttpResponse(null, { status: 204 })
      }),
    )
    const store = useMcpStore()
    await store.refresh()
    await store.change(8, choice)
    expect(body).toEqual({ choice })
    expect(store.state?.requests).toEqual([])
  })

  it('另一端抢先处理决定时展示服务端消息并重读状态', async () => {
    const store = useMcpStore()
    store.state = pending
    vi.spyOn(api, 'decide').mockRejectedValueOnce(new ApiError(409, '申请已处理或过期'))
    const fetch = vi.spyOn(api, 'fetchState').mockResolvedValue(empty)
    await store.change(8, 'once')
    expect(store.feedback).toBe('申请已处理或过期')
    expect(fetch).toHaveBeenCalled()
    expect(store.state?.requests).toEqual([])
  })

  it('撤权前发出的读取不能复活旧授权', async () => {
    const store = useMcpStore()
    store.state = active
    let finish!: (state: api.McpState) => void
    const stale = new Promise<api.McpState>((resolve) => { finish = resolve })
    const fetch = vi.spyOn(api, 'fetchState').mockReturnValueOnce(stale).mockResolvedValueOnce(empty)
    const revoke = vi.spyOn(api, 'revoke').mockResolvedValueOnce(undefined)
    const read = store.refresh()
    await store.change(9, 'revoke')
    finish(active)
    await read
    expect(revoke).toHaveBeenCalledWith(9)
    expect(store.state?.grants).toEqual([])
    fetch.mockRestore()
    revoke.mockRestore()
  })

  it('先发出的读取更晚返回时不覆盖较新的状态', async () => {
    const store = useMcpStore()
    store.state = active
    let finishOld!: (state: api.McpState) => void
    const old = new Promise<api.McpState>((resolve) => { finishOld = resolve })
    vi.spyOn(api, 'fetchState').mockReturnValueOnce(old).mockResolvedValueOnce(empty)
    const first = store.refresh()
    const second = store.refresh()
    await second
    expect(store.state?.grants).toEqual([])
    finishOld(active)
    await first
    expect(store.state?.grants).toEqual([])
  })

  it('迟到的失败读取不会清掉较新的状态', async () => {
    const store = useMcpStore()
    store.state = active
    let rejectOld!: (error: unknown) => void
    const old = new Promise<api.McpState>((_, reject) => { rejectOld = reject })
    vi.spyOn(api, 'fetchState').mockReturnValueOnce(old).mockResolvedValueOnce(active)
    const first = store.refresh()
    const second = store.refresh()
    await second
    expect(store.state?.grants).toHaveLength(1)
    rejectOld(new Error('network'))
    await first
    expect(store.state?.grants).toHaveLength(1)
  })

  it('切换搭子后，旧请求的结果和反馈不会写到新状态', async () => {
    const store = useMcpStore()
    store.state = active
    let finishRevoke!: () => void
    const revoke = vi.spyOn(api, 'revoke').mockReturnValueOnce(
      new Promise<void>((resolve) => { finishRevoke = resolve }),
    )
    const changing = store.change(9, 'revoke')
    expect(revoke).toHaveBeenCalledWith(9)
    store.reset('u40')
    const other = { ...active, bot_user_id: 40 }
    const fetch = vi.spyOn(api, 'fetchState').mockResolvedValueOnce(other)
    await store.refresh()
    finishRevoke()
    await changing
    expect(store.state?.bot_user_id).toBe(40)
    expect(store.feedback).toBe('')
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('过期或切换搭子后不提交旧申请', async () => {
    const store = useMcpStore()
    store.state = { ...pending, requests: [{ ...pending.requests[0]!, expires_at: '2000-01-01' }] }
    server.use(http.get(base, () => HttpResponse.json(empty)))
    const decide = vi.spyOn(api, 'decide')
    await store.change(8, 'once')
    expect(decide).not.toHaveBeenCalled()
    decide.mockRestore()
    store.reset('u40')
    await store.refresh()
    expect(store.state).toBeNull()
  })

  it('另一端撤权后，已打开的页面在下一次轮询时隐藏入口', async () => {
    vi.useFakeTimers()
    const pinia = freshPinia()
    vi.spyOn(api, 'fetchState').mockResolvedValueOnce(active).mockResolvedValue(empty)
    const wrapper = mountPanel(pinia)
    await flushPromises()
    expect(wrapper.text()).toContain('管理日历授权')
    await vi.advanceTimersByTimeAsync(5000)
    await flushPromises()
    expect(wrapper.text()).toBe('')
    wrapper.unmount()
  })

  it('功能关闭但仍有授权时继续轮询，另一端撤权后入口消失', async () => {
    vi.useFakeTimers()
    const pinia = freshPinia()
    const disabled = { ...active, enabled: false }
    vi.spyOn(api, 'fetchState').mockResolvedValueOnce(disabled).mockResolvedValue({ ...empty, enabled: false })
    const wrapper = mountPanel(pinia)
    await flushPromises()
    expect(wrapper.text()).toContain('管理日历授权')
    await vi.advanceTimersByTimeAsync(5000)
    await flushPromises()
    expect(wrapper.text()).toBe('')
    wrapper.unmount()
  })

  it('功能关闭且没有可显示内容时停止轮询', async () => {
    vi.useFakeTimers()
    const pinia = freshPinia()
    const fetch = vi.spyOn(api, 'fetchState').mockResolvedValue({ ...empty, enabled: false })
    const wrapper = mountPanel(pinia)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(15000)
    await flushPromises()
    expect(fetch).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('打开面板时立即重读，另一端已撤权的授权不再展示', async () => {
    const pinia = freshPinia()
    vi.spyOn(api, 'fetchState').mockResolvedValueOnce(active).mockResolvedValue(empty)
    const wrapper = mountPanel(pinia)
    await flushPromises()
    expect(wrapper.text()).toContain('管理日历授权')
    await wrapper.find('button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('日历服务 · 持续授权')
    expect(wrapper.text()).toContain('当前没有可用授权')
    wrapper.unmount()
  })

  it('确认撤销弹窗期间另一端撤权，页面撤掉旧确认操作', async () => {
    vi.useFakeTimers()
    const pinia = freshPinia()
    vi.spyOn(api, 'fetchState').mockResolvedValueOnce(active).mockResolvedValueOnce(active).mockResolvedValue(empty)
    const wrapper = mountPanel(pinia)
    await flushPromises()
    await wrapper.find('button').trigger('click')
    await flushPromises()
    const revokeButton = wrapper.findAll('button').find((item) => item.text() === '撤销授权')
    expect(revokeButton).toBeTruthy()
    await revokeButton!.trigger('click')
    expect(wrapper.text()).toContain('撤销日历授权？')
    expect(wrapper.text()).toContain('确认撤销')
    await vi.advanceTimersByTimeAsync(5000)
    await flushPromises()
    expect(wrapper.text()).not.toContain('确认撤销')
    expect(wrapper.text()).not.toContain('撤销日历授权？')
    expect(wrapper.text()).toContain('当前没有可用授权')
    wrapper.unmount()
  })

  it('功能关闭时回到页面仍立即重读，能看到另一端重新开启后的授权', async () => {
    const pinia = freshPinia()
    vi.spyOn(api, 'fetchState').mockResolvedValueOnce({ ...empty, enabled: false }).mockResolvedValueOnce(active)
    const wrapper = mountPanel(pinia)
    await flushPromises()
    expect(wrapper.text()).toBe('')
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(wrapper.text()).toContain('管理日历授权')
    wrapper.unmount()
  })

  it('回到页面同步另一端的撤权，隐藏管理入口', async () => {
    const pinia = freshPinia()
    const fetch = vi.spyOn(api, 'fetchState').mockResolvedValueOnce(active).mockResolvedValue(empty)
    const wrapper = mountPanel(pinia)
    await flushPromises()
    expect(wrapper.text()).toContain('管理日历授权')
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(wrapper.text()).toBe('')
    wrapper.unmount()
    fetch.mockRestore()
  })
})
