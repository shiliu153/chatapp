import { enableAutoUnmount, mount } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { usePageScrolled } from '@/composables/usePageScrolled'

/**
 * `usePageScrolled` 是 `.ember-page-header`「滚动后补下边线」的开关(W-5.5 page spec §4)。
 *
 * 判据两条:首帧按当前滚动位置定性(刷新后停在半页时顶栏不能是 default 态)、
 * 滚过阈值后翻成 true。rAF 在用例里替成手动 flush 的队列 —— 既不等真实帧,
 * 也让「同一帧内的多次 scroll 合并成一次」这条语义可断言。
 */
const Probe = defineComponent({
  setup() {
    const scrolled = usePageScrolled()
    return () => h('div', { class: scrolled.value ? 'scrolled' : 'idle' })
  },
})

/** 待执行的帧回调:stub 只入队,由 `flushFrames()` 决定何时跑。 */
let frames: FrameRequestCallback[] = []

function flushFrames(): void {
  const queued = frames
  frames = []
  queued.forEach((cb) => cb(0))
}

/** jsdom 的 `window.scrollY` 是只读 getter,直接改写要重新定义属性。 */
function setScrollY(value: number): void {
  Object.defineProperty(window, 'scrollY', { configurable: true, value })
}

// 每个用例结束都卸载:监听是挂在 window 上的,残留实例会让「同一帧只读一次」那条数出别人的帧
enableAutoUnmount(afterEach)

describe('usePageScrolled', () => {
  beforeEach(() => {
    frames = []
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
      frames.push(cb)
      return frames.length
    })
    vi.stubGlobal('cancelAnimationFrame', () => {})
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    setScrollY(0)
  })

  it('首帧停在页顶 → 未滚动', async () => {
    setScrollY(0)
    const w = mount(Probe)
    await w.vm.$nextTick()

    expect(w.classes()).toContain('idle')
  })

  it('挂载时已经在半页 → 直接是「已滚动」(不等第一次 scroll 事件)', async () => {
    setScrollY(240)
    const w = mount(Probe)
    await w.vm.$nextTick()

    expect(w.classes()).toContain('scrolled')
  })

  it('滚过阈值后翻成已滚动,滚回页顶再翻回来', async () => {
    setScrollY(0)
    const w = mount(Probe)
    await w.vm.$nextTick()
    expect(w.classes()).toContain('idle')

    setScrollY(80)
    window.dispatchEvent(new Event('scroll'))
    flushFrames()
    await w.vm.$nextTick()
    expect(w.classes()).toContain('scrolled')

    setScrollY(0)
    window.dispatchEvent(new Event('scroll'))
    flushFrames()
    await w.vm.$nextTick()
    expect(w.classes()).toContain('idle')
  })

  it('同一帧内的多次 scroll 只读一次(排队期间不再入队)', async () => {
    setScrollY(0)
    mount(Probe)

    window.dispatchEvent(new Event('scroll'))
    window.dispatchEvent(new Event('scroll'))
    window.dispatchEvent(new Event('scroll'))

    expect(frames).toHaveLength(1)
  })

  it('卸载后不再监听(否则离开页面后还在算)', () => {
    setScrollY(0)
    const remove = vi.spyOn(window, 'removeEventListener')
    const w = mount(Probe)
    w.unmount()

    expect(remove).toHaveBeenCalledWith('scroll', expect.any(Function))
  })
})
