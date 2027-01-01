import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import CallOverlay from '@/components/call/CallOverlay.vue'
import { useCallStore } from '@/call/callStore'
import { setImClientFactory } from '@/im/client'
import type { ImClient, ImEvent } from '@/im/types'
import { useSessionStore } from '@/stores/session'
import { freshPinia } from '../support/pinia'
import { primevuePlugin } from '../support/ember'

const INCOMING_ID = '0123456789abcdef0123456789abcdef'

class FakeImClient {
  listeners: ((event: ImEvent) => void)[] = []
  onEvent(listener: (event: ImEvent) => void): void {
    this.listeners.push(listener)
  }
  emit(event: ImEvent): void {
    for (const listener of [...this.listeners]) listener(event)
  }
}

let client: FakeImClient
let store: ReturnType<typeof useCallStore>
let w: ReturnType<typeof mount>

beforeEach(() => {
  const pinia = freshPinia()
  client = new FakeImClient()
  setImClientFactory(() => client as unknown as ImClient)
  w = mount(CallOverlay, { global: { plugins: [pinia, primevuePlugin] } })
  store = useCallStore()
})

afterEach(() => {
  w.unmount()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('CallOverlay 来电条', () => {
  it('显示 fromProfile 昵称/头像与接听/拒绝中文按钮,点击触发 store', async () => {
    const accept = vi.spyOn(store, 'accept').mockResolvedValue(undefined)
    const reject = vi.spyOn(store, 'reject').mockImplementation(() => {})
    client.emit({
      type: 'callIncoming',
      callId: INCOMING_ID,
      from: 'u3',
      fromProfile: { nickname: '小九', avatar: 'http://cdn/avatar/u3.jpg' },
      ts: 1,
    })
    await flushPromises()

    const bar = w.find('[data-test="call-incoming"]')
    expect(bar.exists()).toBe(true)
    expect(bar.attributes('role')).toBe('dialog')
    expect(bar.text()).toContain('小九')
    expect(bar.text()).toContain('邀请你进行语音通话')
    expect(bar.find('img').attributes('src')).toBe('http://cdn/avatar/u3.jpg')

    const acceptBtn = bar.find('[data-test="call-accept"]')
    const rejectBtn = bar.find('[data-test="call-reject"]')
    expect(acceptBtn.text()).toBe('接听')
    expect(rejectBtn.text()).toBe('拒绝')
    await acceptBtn.trigger('click')
    expect(accept).toHaveBeenCalledTimes(1)
    await rejectBtn.trigger('click')
    expect(reject).toHaveBeenCalledTimes(1)
  })

  it('fromProfile 昵称为空时回落 peerId', async () => {
    client.emit({
      type: 'callIncoming',
      callId: INCOMING_ID,
      from: 'u5',
      fromProfile: { nickname: '', avatar: '' },
      ts: 1,
    })
    await flushPromises()
    const bar = w.find('[data-test="call-incoming"]')
    expect(bar.text()).toContain('u5')
    expect(bar.find('.ember-avatar__initial').exists()).toBe(true)
  })
})

describe('CallOverlay 通话页', () => {
  it('状态文案随 phase 变化: 正在呼叫…/正在连接…/通话中 mm:ss/结束原因', async () => {
    store.phase = 'ringingOut'
    store.peerId = 'u2'
    store.peerProfile = { nickname: '林夏', avatar: 'http://cdn/u2.jpg' }
    store.direction = 'outgoing'
    await flushPromises()

    expect(w.find('[data-test="call-overlay"]').exists()).toBe(true)
    expect(w.find('[data-test="call-incoming"]').exists()).toBe(false)
    expect(w.find('[data-test="call-peer-name"]').text()).toBe('林夏')
    expect(w.find('[data-test="call-status"]').text()).toBe('正在呼叫…')
    expect(w.find('[data-test="call-hangup"]').text()).toBe('取消')
    expect(w.find('[data-test="call-hangup"]').attributes('aria-label')).toBe('取消')
    expect(w.find('[data-test="call-mute"]').exists()).toBe(false)
    expect(w.find('[data-test="call-overlay"] img').attributes('src')).toBe('http://cdn/u2.jpg')

    store.phase = 'connecting'
    await flushPromises()
    expect(w.find('[data-test="call-status"]').text()).toBe('正在连接…')
    expect(w.find('[data-test="call-hangup"]').text()).toBe('挂断')
    expect(w.find('[data-test="call-mute"]').exists()).toBe(true)

    store.phase = 'inCall'
    store.elapsedSeconds = 72
    await flushPromises()
    expect(w.find('[data-test="call-status"]').text()).toBe('通话中 01:12')
    expect(w.find('[data-test="call-mute"]').text()).toContain('静音')

    store.phase = 'ended'
    store.endReason = 'rejected'
    store.errorText = '对方已拒绝'
    await flushPromises()
    expect(w.find('[data-test="call-status"]').text()).toBe('对方已拒绝')
    expect(w.find('[data-test="call-hangup"]').exists()).toBe(false)
    expect(w.find('[data-test="call-mute"]').exists()).toBe(false)
    const dismiss = vi.spyOn(store, 'dismiss')
    const dismissBtn = w.find('[data-test="call-dismiss"]')
    expect(dismissBtn.text()).toBe('知道了')
    await dismissBtn.trigger('click')
    expect(dismiss).toHaveBeenCalledTimes(1)
  })

  it('静音开关与挂断按钮触发 store 动作', async () => {
    store.phase = 'inCall'
    store.peerId = 'u2'
    store.muted = false
    await flushPromises()

    const toggle = vi.spyOn(store, 'toggleMute')
    const input = w.find('[data-test="call-mute"] input[role="switch"]')
    expect(input.exists()).toBe(true)
    await input.setValue(true)
    expect(toggle).toHaveBeenCalledTimes(1)

    const hangUp = vi.spyOn(store, 'hangUp')
    await w.find('[data-test="call-hangup"]').trigger('click')
    expect(hangUp).toHaveBeenCalledTimes(1)
  })

  it('remoteStream 挂到 audio[autoplay playsinline]; 自动播放被拦截时显示播放按钮并可恢复', async () => {
    const play = vi
      .spyOn(HTMLMediaElement.prototype, 'play')
      .mockRejectedValueOnce(new Error('NotAllowedError'))
      .mockResolvedValueOnce(undefined)
    store.phase = 'inCall'
    store.peerId = 'u2'
    await flushPromises()

    const stream = { id: 'remote-stream' } as unknown as MediaStream
    store.remoteStream = stream
    await flushPromises()

    const audio = w.find('[data-test="call-audio"]')
    expect(audio.exists()).toBe(true)
    expect(audio.attributes('autoplay')).toBeDefined()
    expect(audio.attributes('playsinline')).toBeDefined()
    expect((audio.element as HTMLAudioElement & { srcObject?: unknown }).srcObject).toBe(stream)
    expect(play).toHaveBeenCalledTimes(1)
    expect(w.find('[data-test="call-audio-blocked"]').exists()).toBe(true)
    const unblock = w.find('[data-test="call-audio-unblock"]')
    expect(unblock.text()).toContain('播放声音')
    await unblock.trigger('click')
    await flushPromises()
    expect(play).toHaveBeenCalledTimes(2)
    expect(w.find('[data-test="call-audio-blocked"]').exists()).toBe(false)
  })
})

describe('CallOverlay idle 提示与会话退出', () => {
  it('idle 且有 errorText 时显示顶部提示,点知道了清空', async () => {
    store.phase = 'idle'
    store.errorText = '需要麦克风权限'
    await flushPromises()
    expect(w.find('[data-test="call-notice"]').exists()).toBe(true)
    expect(w.find('[data-test="call-notice"]').text()).toContain('需要麦克风权限')
    expect(w.find('[data-test="call-overlay"]').exists()).toBe(false)
    await w.find('[data-test="call-notice-close"]').trigger('click')
    await flushPromises()
    expect(store.errorText).toBe('')
    expect(w.find('[data-test="call-notice"]').exists()).toBe(false)
  })

  it('退出登录(status=loggedOut)时结束本地通话并释放媒体', async () => {
    store.phase = 'inCall'
    store.peerId = 'u2'
    await flushPromises()
    const session = useSessionStore()
    session.status = 'loggedOut'
    await flushPromises()
    expect(store.phase).toBe('idle')
    expect(w.find('[data-test="call-overlay"]').exists()).toBe(false)
  })
})
