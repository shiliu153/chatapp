import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import EmberButton from '@/components/ember/EmberButton.vue'
import { primevuePlugin } from '../support/ember'

/**
 * EmberButton 覆盖 page spec §4 里与按钮有关的每一格:
 * default(主/次/文字/危险)、pressed(类上由 CSS 表达,这里钉住 variant 类)、
 * focus-visible(CSS)、disabled、loading。
 */
function mountButton(props: Record<string, unknown> = {}, slot = '开始') {
  return mount(EmberButton, {
    props,
    slots: { default: slot },
    global: { plugins: [primevuePlugin] },
  })
}

describe('EmberButton', () => {
  it('默认是主按钮:渲染真实 <button>、主色变体类与插槽文字', () => {
    const w = mountButton()
    expect(w.element.tagName).toBe('BUTTON')
    expect(w.text()).toBe('开始')
    expect(w.classes()).toContain('ember-button')
    expect(w.classes()).toContain('ember-button--primary')
    expect(w.classes()).toContain('ember-button--md')
    expect(w.attributes('disabled')).toBeUndefined()
  })

  it('size=lg + block 走主按钮几何(52 高 / 占满一行)', () => {
    const w = mountButton({ size: 'lg', block: true })
    expect(w.classes()).toContain('ember-button--lg')
    expect(w.classes()).toContain('ember-button--block')
  })

  it('四个 variant 各自给类(次 / 文字 / 危险)', () => {
    expect(mountButton({ variant: 'secondary' }).classes()).toContain('ember-button--secondary')
    expect(mountButton({ variant: 'text' }).classes()).toContain('ember-button--text')
    expect(mountButton({ variant: 'danger' }).classes()).toContain('ember-button--danger')
  })

  it('disabled:落原生 disabled,且不派发 click', async () => {
    const w = mountButton({ disabled: true })
    expect(w.attributes('disabled')).toBeDefined()
    await w.trigger('click')
    expect(w.emitted('click')).toBeUndefined()
  })

  it('loading:尾随转圈 + 禁点击(防重复提交)', async () => {
    const w = mountButton({ loading: true }, '登录')
    expect(w.find('.ember-button__spinner').exists()).toBe(true)
    expect(w.attributes('disabled')).toBeDefined()
    expect(w.text()).toBe('登录')
    await w.trigger('click')
    expect(w.emitted('click')).toBeUndefined()
  })

  it('可用时派发 click', async () => {
    const w = mountButton()
    await w.trigger('click')
    expect(w.emitted('click')).toHaveLength(1)
  })

  it('type 透传到原生按钮(表单里可以当 submit)', () => {
    expect(mountButton({ type: 'submit' }).attributes('type')).toBe('submit')
  })
})
