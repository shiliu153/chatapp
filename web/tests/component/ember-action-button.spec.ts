import { mount } from '@vue/test-utils'
import { h } from 'vue'
import { describe, expect, it } from 'vitest'
import { PhHeart } from '@phosphor-icons/vue'
import EmberActionButton from '@/components/ember/EmberActionButton.vue'

/**
 * `EmberActionButton` 覆盖 W-5.2 page spec §3.2 与 §4 里与圆钮有关的每一格:
 * default(primary / neutral)、pressed(CSS,这里钉住 variant 类)、
 * disabled(额度用完 / submitting)、loading(保持底与图标 + 转圈,且禁点击)、
 * 以及 §8.4「图标按钮必须有可读名」。
 */
function mountButton(props: Record<string, unknown> = {}) {
  return mount(EmberActionButton, {
    props: { label: '喜欢', ...props },
    slots: { default: () => h(PhHeart, { size: 24, weight: 'fill', 'aria-hidden': 'true' }) },
  })
}

describe('EmberActionButton:几何与语义', () => {
  it('渲染真实 <button>,默认 56 / neutral,可读名来自 label', () => {
    const w = mountButton()
    expect(w.element.tagName).toBe('BUTTON')
    expect(w.attributes('type')).toBe('button')
    expect(w.classes()).toContain('ember-action-button')
    expect(w.classes()).toContain('ember-action-button--neutral')
    expect(w.classes()).toContain('ember-action-button--56')
    expect(w.attributes('aria-label')).toBe('喜欢')
    expect(w.attributes('disabled')).toBeUndefined()
  })

  it('size=64 与 variant=primary 换类(直径与实底由 CSS 表达)', () => {
    const w = mountButton({ size: 64, variant: 'primary' })
    expect(w.classes()).toContain('ember-action-button--64')
    expect(w.classes()).toContain('ember-action-button--primary')
  })

  it('默认插槽里的图标被渲染(Phosphor,装饰性)', () => {
    const w = mountButton()
    const icon = w.find('svg')
    expect(icon.exists()).toBe(true)
    expect(icon.attributes('aria-hidden')).toBe('true')
  })
})

describe('EmberActionButton:disabled 与 click', () => {
  it('disabled 时带 disabled 属性且不派发 click', async () => {
    const w = mountButton({ disabled: true })
    expect(w.attributes('disabled')).toBeDefined()

    await w.trigger('click')

    expect(w.emitted('click')).toBeUndefined()
  })

  it('可点时派发一次 click', async () => {
    const w = mountButton()
    await w.trigger('click')
    expect(w.emitted('click')).toHaveLength(1)
  })
})

describe('EmberActionButton:loading', () => {
  it('loading 保持底与图标:带 loading 类、转圈渲染、且禁点击', async () => {
    const w = mountButton({ loading: true, variant: 'primary' })

    expect(w.classes()).toContain('ember-action-button--loading')
    expect(w.classes()).toContain('ember-action-button--primary')
    expect(w.find('.ember-action-button__spinner').exists()).toBe(true)
    // 图标还在(「保持底与图标」不等于换成转圈)
    expect(w.find('svg').exists()).toBe(true)
    expect(w.attributes('disabled')).toBeDefined()

    await w.trigger('click')

    expect(w.emitted('click')).toBeUndefined()
  })

  it('loading 时可读名补「处理中」(读屏能听出为什么点不动)', () => {
    expect(mountButton({ loading: true }).attributes('aria-label')).toBe('喜欢，处理中')
  })

  it('非 loading 时不渲染转圈', () => {
    expect(mountButton().find('.ember-action-button__spinner').exists()).toBe(false)
  })
})
