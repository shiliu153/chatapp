import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import SwipeDeck from '@/features/discovery/SwipeDeck.vue'
import { REDUCED_MOTION_QUERY } from '@/features/discovery/swipe'
import type { Candidate } from '@/api/types'

/** 把系统「减弱动态效果」偏好钉成指定值(jsdom 的 matchMedia 一律返回 false)。 */
function stubReducedMotion(reduce: boolean): () => void {
  const original = window.matchMedia
  window.matchMedia = ((query: string) => ({
    matches: reduce && query === REDUCED_MOTION_QUERY,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia
  return () => {
    window.matchMedia = original
  }
}

const candidate: Candidate = {
  user_id: 8,
  nickname: '小雨',
  gender: 'female',
  age: 26,
  city: '上海',
  bio: '',
  tags: [],
  photos: [{ id: 1, url: 'https://cdn/a.jpg', status: 'approved', order: 0 }],
}

describe('SwipeDeck', () => {
  it('点「喜欢」圆钮派发 decide(like)', async () => {
    const w = mount(SwipeDeck, { props: { candidate } })
    await w.find('.swipe-deck__like').trigger('click')
    expect(w.emitted('decide')?.[0]).toEqual(['like'])
  })

  it('点「不喜欢」圆钮派发 decide(pass)', async () => {
    const w = mount(SwipeDeck, { props: { candidate } })
    await w.find('.swipe-deck__pass').trigger('click')
    expect(w.emitted('decide')?.[0]).toEqual(['pass'])
  })

  it('键盘左右方向键与圆钮走同一处理函数', async () => {
    const w = mount(SwipeDeck, { props: { candidate }, attachTo: document.body })
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }))
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }))
    expect(w.emitted('decide')).toEqual([['like'], ['pass']])
    w.unmount()
  })

  it('没有卡片时不渲染操作区', () => {
    const w = mount(SwipeDeck, { props: { candidate: null } })
    expect(w.find('.swipe-deck__actions').exists()).toBe(false)
  })

  it('submitting 时不重复派发', async () => {
    const w = mount(SwipeDeck, { props: { candidate, submitting: true } })
    await w.find('.swipe-deck__like').trigger('click')
    expect(w.emitted('decide')).toBeUndefined()
  })

  it('额度用完只挡住「喜欢」:「跳过」照常可点', async () => {
    const w = mount(SwipeDeck, { props: { candidate, likeDisabled: true } })

    expect(w.find('.swipe-deck__like').attributes('disabled')).toBeDefined()
    expect(w.find('.swipe-deck__like').attributes('aria-label')).toContain('额度已用完')

    await w.find('.swipe-deck__like').trigger('click')
    expect(w.emitted('decide')).toBeUndefined()

    await w.find('.swipe-deck__pass').trigger('click')
    expect(w.emitted('decide')).toEqual([['pass']])
  })

  it('额度用完时方向键也不触发「喜欢」', async () => {
    const w = mount(SwipeDeck, {
      props: { candidate, likeDisabled: true },
      attachTo: document.body,
    })
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }))
    expect(w.emitted('decide')).toBeUndefined()
    w.unmount()
  })

  it('拖拽时位移跟手(translateX + rotate,transition 关掉)', async () => {
    const w = mount(SwipeDeck, { props: { candidate }, attachTo: document.body })
    const stage = w.find('.swipe-deck__stage')

    // 直接派发原生 PointerEvent:VTU 的 trigger 造的是 MouseEvent,clientX 只有 getter
    stage.element.dispatchEvent(new PointerEvent('pointerdown', { clientX: 100 }))
    window.dispatchEvent(new PointerEvent('pointermove', { clientX: 172 }))
    await w.vm.$nextTick()

    const style = stage.attributes('style') ?? ''
    expect(style).toContain('translateX(72px)')
    expect(style).toContain('rotate(3deg)')
    expect(style).toContain('transition: none')

    window.dispatchEvent(new PointerEvent('pointerup'))
    w.unmount()
  })

  it('reduced-motion 下滑卡不位移也不旋转,松手即判定', async () => {
    const restore = stubReducedMotion(true)
    try {
      const w = mount(SwipeDeck, { props: { candidate }, attachTo: document.body })
      const stage = w.find('.swipe-deck__stage')
      expect(stage.attributes('style')).toContain('transform: none')

      stage.element.dispatchEvent(new PointerEvent('pointerdown', { clientX: 100 }))
      window.dispatchEvent(new PointerEvent('pointermove', { clientX: 400 }))
      await w.vm.$nextTick()

      // 拖多远都一样:没有位移、没有旋转、没有过渡
      const style = stage.attributes('style') ?? ''
      expect(style).toContain('transform: none')
      expect(style).not.toContain('translateX')

      // 松手仍然按阈值判定(位移只是不画出来)
      window.dispatchEvent(new PointerEvent('pointerup'))
      await w.vm.$nextTick()
      expect(w.emitted('decide')).toEqual([['like']])

      w.unmount()
    } finally {
      restore()
    }
  })
})
