import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import EmberBadge from '@/components/ember/EmberBadge.vue'

/**
 * `EmberBadge` 覆盖 page spec §4「未读角标 0 / 1–99 / ≥100」与 §4「icon-only 圆点」两格,
 * 外加 §5「未读数缺失 → 不渲染角标(不显示 0)」。
 */
function mountBadge(props: { count: number; max?: number; dot?: boolean }) {
  return mount(EmberBadge, { props })
}

describe('EmberBadge:数字档', () => {
  it('0 与负数都不渲染(未读数缺失 = 不显示角标)', () => {
    expect(mountBadge({ count: 0 }).find('.ember-badge').exists()).toBe(false)
    expect(mountBadge({ count: -1 }).find('.ember-badge').exists()).toBe(false)
  })

  it('1–99 原样显示', () => {
    expect(mountBadge({ count: 1 }).text()).toBe('1')
    expect(mountBadge({ count: 99 }).text()).toBe('99')
  })

  it('≥100 显示「99+」', () => {
    expect(mountBadge({ count: 100 }).text()).toBe('99+')
    expect(mountBadge({ count: 9_999 }).text()).toBe('99+')
  })

  it('max 可改(底栏 / 后续页单复用时不必新造组件)', () => {
    expect(mountBadge({ count: 12, max: 9 }).text()).toBe('9+')
  })

  it('数字档对读屏可见(数量就是线索,§8.4「未读带数字」)', () => {
    const w = mountBadge({ count: 7 })
    expect(w.attributes('aria-hidden')).toBeUndefined()
    expect(w.text()).toBe('7')
  })
})

describe('EmberBadge:圆点档(icon-only 侧栏)', () => {
  it('只画圆点、不显示数字,自身 aria-hidden(数量由外层导航行承担)', () => {
    const w = mountBadge({ count: 7, dot: true })
    const badge = w.find('.ember-badge')
    expect(badge.classes()).toContain('ember-badge--dot')
    expect(badge.text()).toBe('')
    expect(badge.attributes('aria-hidden')).toBe('true')
  })

  it('圆点档同样遵守 0 不渲染', () => {
    expect(mountBadge({ count: 0, dot: true }).find('.ember-badge').exists()).toBe(false)
  })
})
