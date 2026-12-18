import { mount } from '@vue/test-utils'
import { h } from 'vue'
import { describe, expect, it } from 'vitest'
import { PhFunnel } from '@phosphor-icons/vue'
import EmberChip from '@/components/ember/EmberChip.vue'

/**
 * `EmberChip` 覆盖 W-5.2 page spec §3.2 与 spec §8.3「Chip」三格:
 * default / selected / disabled,外加 `as` 的两种外壳
 * (`button` = 可点,热区 44;`span` = 配对行的静态小号)。
 */
function mountChip(props: Record<string, unknown> = {}) {
  return mount(EmberChip, {
    props,
    slots: { default: () => [h(PhFunnel, { size: 16, 'aria-hidden': 'true' }), '筛选'] },
  })
}

describe('EmberChip:外壳与选中态', () => {
  it('默认是 <button>,带 md 档与未选中类', () => {
    const w = mountChip()
    expect(w.element.tagName).toBe('BUTTON')
    expect(w.attributes('type')).toBe('button')
    expect(w.classes()).toContain('ember-chip')
    expect(w.classes()).toContain('ember-chip--md')
    expect(w.classes()).not.toContain('ember-chip--selected')
  })

  it('selected 换成选中类(brand 实底 + brand.on 由 CSS 表达)', () => {
    expect(mountChip({ selected: true }).classes()).toContain('ember-chip--selected')
  })

  it('as=span 时是纯展示(不发 click、不带 disabled 属性)', async () => {
    const w = mountChip({ as: 'span', size: 'sm' })
    expect(w.element.tagName).toBe('SPAN')
    expect(w.classes()).toContain('ember-chip--sm')
    expect(w.attributes('disabled')).toBeUndefined()

    await w.trigger('click')

    expect(w.emitted('click')).toBeUndefined()
  })

  it('插槽内容(图标 + 文案)原样渲染', () => {
    const w = mountChip()
    expect(w.text()).toContain('筛选')
    expect(w.find('svg').attributes('aria-hidden')).toBe('true')
  })
})

describe('EmberChip:可点与 disabled', () => {
  it('可点时派发 click(筛选入口)', async () => {
    const w = mountChip()
    await w.trigger('click')
    expect(w.emitted('click')).toHaveLength(1)
  })

  it('disabled:带 disabled 属性、加置灰类、不派发 click', async () => {
    const w = mountChip({ disabled: true })
    expect(w.attributes('disabled')).toBeDefined()
    expect(w.classes()).toContain('ember-chip--disabled')

    await w.trigger('click')

    expect(w.emitted('click')).toBeUndefined()
  })

  it('给 label 时落到 aria-label(图标 + 文字的自定义可读名)', () => {
    expect(mountChip({ label: '筛选,已生效' }).attributes('aria-label')).toBe('筛选,已生效')
  })
})
