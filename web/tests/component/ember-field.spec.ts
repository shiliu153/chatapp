import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import EmberField from '@/components/ember/EmberField.vue'
import { primevuePlugin } from '../support/ember'

/**
 * EmberField 覆盖 page spec §4 的输入框四格:default / focus / error / disabled,
 * 以及 §3.1 的 API 口径(type、label、placeholder、maxlength、error、disabled、autocomplete)。
 * focus 的视觉在 ember-components.css(见 tests/unit/ember-components.spec.ts),
 * 这里钉住「可聚焦的原生输入 + 无障碍名」这条行为面。
 */
function mountField(props: Record<string, unknown> = {}) {
  return mount(EmberField, {
    props: { modelValue: '', ...props },
    global: { plugins: [primevuePlugin] },
  })
}

describe('EmberField', () => {
  it('默认:text 输入 + 占位符 + 视觉隐藏的真 label(读屏与 axe 需要)', () => {
    const w = mountField({ placeholder: '手机号' })
    const input = w.find('input')
    expect(input.attributes('type')).toBe('text')
    expect(input.attributes('placeholder')).toBe('手机号')
    expect(input.classes()).toContain('ember-field__input')

    const label = w.find('label.ember-field__label')
    expect(label.text()).toBe('手机号')
    expect(label.attributes('for')).toBe(input.attributes('id'))
  })

  it('label 显式给时优先于 placeholder', () => {
    const w = mountField({ label: '手机号', placeholder: '请输入' })
    expect(w.find('label.ember-field__label').text()).toBe('手机号')
  })

  it('type=tel / inputmode / maxlength 原样落到原生输入', () => {
    const w = mountField({ type: 'tel', inputmode: 'numeric', maxlength: 11 })
    const input = w.find('input')
    expect(input.attributes('type')).toBe('tel')
    expect(input.attributes('inputmode')).toBe('numeric')
    expect(input.attributes('maxlength')).toBe('11')
  })

  it('type=date(生日)', () => {
    expect(mountField({ type: 'date' }).find('input').attributes('type')).toBe('date')
  })

  it('type=numeric 不是合法 HTML 类型 → text + inputmode=numeric', () => {
    const input = mountField({ type: 'numeric' }).find('input')
    expect(input.attributes('type')).toBe('text')
    expect(input.attributes('inputmode')).toBe('numeric')
  })

  it('error:13 号红字 + aria-invalid + aria-describedby 指到文案 id', () => {
    const w = mountField({ placeholder: '手机号', error: '请输入 11 位手机号' })
    const error = w.find('.ember-field__error')
    const input = w.find('input')

    expect(error.text()).toBe('请输入 11 位手机号')
    expect(w.classes()).toContain('ember-field--error')
    expect(input.attributes('aria-invalid')).toBe('true')
    expect(input.attributes('aria-describedby')).toBe(error.attributes('id'))
  })

  it('无 error 时不留 aria-invalid / 不留空文案节点', () => {
    const w = mountField({ placeholder: '手机号' })
    expect(w.find('input').attributes('aria-invalid')).toBeUndefined()
    expect(w.find('.ember-field__error').exists()).toBe(false)
  })

  it('disabled:原生 disabled + 禁用态类', () => {
    const w = mountField({ placeholder: '城市', disabled: true })
    expect(w.find('input').attributes('disabled')).toBeDefined()
    expect(w.classes()).toContain('ember-field--disabled')
  })

  it('#prefix 槽:前缀图标按装饰处理(aria-hidden),输入框仍是唯一的 Tab 停靠点', () => {
    const w = mount(EmberField, {
      props: { modelValue: '', label: '搜索聊天记录', placeholder: '搜索聊天记录' },
      slots: { prefix: '<svg data-testid="prefix-icon" />' },
      global: { plugins: [primevuePlugin] },
    })

    const prefix = w.find('.ember-field__prefix')
    expect(prefix.exists()).toBe(true)
    expect(prefix.attributes('aria-hidden')).toBe('true')
    expect(prefix.find('[data-testid="prefix-icon"]').exists()).toBe(true)
    // 没有额外的可聚焦元素:输入框仍是唯一停靠点
    expect(w.findAll('input')).toHaveLength(1)
    expect(w.findAll('[tabindex]')).toHaveLength(0)
  })

  it('不给 #prefix 槽时不渲染前缀容器(DOM 与迁移前一致)', () => {
    expect(mountField({ placeholder: '手机号' }).find('.ember-field__prefix').exists()).toBe(false)
  })

  it('autocomplete 透传', () => {
    expect(mountField({ autocomplete: 'tel' }).find('input').attributes('autocomplete')).toBe('tel')
  })

  it('输入时派发 update:modelValue,回车派发 enter', async () => {
    const w = mountField({ placeholder: '手机号' })
    const input = w.find('input')
    await input.setValue('13800000001')
    expect(w.emitted('update:modelValue')?.[0]).toEqual(['13800000001'])

    await input.trigger('keyup.enter')
    expect(w.emitted('enter')).toHaveLength(1)
  })
})
