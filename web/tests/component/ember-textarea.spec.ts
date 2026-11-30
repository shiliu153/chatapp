import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import EmberTextarea from '@/components/ember/EmberTextarea.vue'
import { primevuePlugin } from '../support/ember'

/**
 * `EmberTextarea`(W-5.3 page spec §3.2):多行输入框的**四态**与 `EmberField` 同口径
 * (spec §8.3),差别只在高度按行数自适应。这里判的是可见结构:真 label、error 文案与
 * `aria-describedby`/`aria-invalid` 的挂接(「颜色不是唯一线索」要求文字必须在,§8.4)。
 */
function mountTextarea(props: Record<string, unknown> = {}) {
  return mount(EmberTextarea, {
    props: { modelValue: '', ...props },
    global: { plugins: [primevuePlugin] },
  })
}

describe('EmberTextarea:结构与默认态', () => {
  it('渲染 textarea,默认 5 行、开自适应高度、带 500 上限', () => {
    const w = mountTextarea({ maxlength: 500 })
    const textarea = w.find('textarea')

    expect(textarea.exists()).toBe(true)
    expect(textarea.attributes('rows')).toBe('5')
    expect(textarea.attributes('maxlength')).toBe('500')
    expect(textarea.classes()).toContain('ember-field__input')
    expect(textarea.classes()).toContain('ember-textarea__input')
  })

  it('label 视觉隐藏但真实存在,for 指到输入框', () => {
    const w = mountTextarea({ label: '正文' })
    const label = w.find('label')

    expect(label.text()).toBe('正文')
    expect(label.attributes('for')).toBe(w.find('textarea').attributes('id'))
  })

  it('没有 label 时退回 placeholder 当无障碍名', () => {
    const w = mountTextarea({ placeholder: '此刻在想什么?' })
    expect(w.find('label').text()).toBe('此刻在想什么?')
  })

  it('输入派发 update:modelValue', async () => {
    const w = mountTextarea()
    await w.find('textarea').setValue('hi')

    expect(w.emitted('update:modelValue')?.[0]).toEqual(['hi'])
  })
})

describe('EmberTextarea:error 与 disabled', () => {
  it('error:红框 + 13 号红字 + aria-invalid/aria-describedby 挂在同一段文案上', () => {
    const w = mountTextarea({ error: '写点文字吧' })
    const textarea = w.find('textarea')

    expect(w.classes()).toContain('ember-field--error')
    expect(w.find('.ember-field__error').text()).toBe('写点文字吧')
    expect(textarea.attributes('aria-invalid')).toBe('true')
    expect(textarea.attributes('aria-describedby')).toBe(w.find('.ember-field__error').attributes('id'))
  })

  it('disabled:置灰类 + 原生 disabled', () => {
    const w = mountTextarea({ disabled: true })

    expect(w.classes()).toContain('ember-field--disabled')
    expect(w.find('textarea').attributes('disabled')).toBeDefined()
  })

  it('无 error 时不渲染错误文案、也不挂 aria-invalid', () => {
    const w = mountTextarea()

    expect(w.find('.ember-field__error').exists()).toBe(false)
    expect(w.find('textarea').attributes('aria-invalid')).toBeUndefined()
  })
})
