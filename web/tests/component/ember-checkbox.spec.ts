import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import EmberCheckbox from '@/components/ember/EmberCheckbox.vue'
import { primevuePlugin } from '../support/ember'

/**
 * EmberCheckbox 覆盖 page spec §4 的复选框四格(未选 / 选中 / focus-visible / disabled)
 * 与 §3.1 的 API(v-model / label / error)。focus-visible 的视觉在 CSS(见
 * tests/unit/ember-components.spec.ts),这里钉住原生 checkbox 与文案语义。
 */
function mountCheckbox(props: Record<string, unknown> = {}) {
  return mount(EmberCheckbox, {
    props: { modelValue: false, ...props },
    global: { plugins: [primevuePlugin] },
    attachTo: document.body,
  })
}

/**
 * 未选中方块的描边取值:直接从 `ember-components.css` 读那条规则。
 *
 * 为什么这条要有:深色下 `border.divider` 落在 `surface.card` 上只有约 1.15:1,
 * 而它是协议闸门唯一的阻断开关 —— 2026-11-30 主人用真浏览器截图发现「方框几乎看不见」
 * 才改成 `text.tertiary`(深色 ≈4.5:1 / 浅色 ≈4.3:1)。jsdom 没有真实层叠,
 * 所以这里读文件判,防止以后被谁顺手改回 divider。
 */
function baseBoxRule(): string {
  const css = readFileSync(resolve(process.cwd(), 'src/styles/ember-components.css'), 'utf8')
  const rule = /\.ember-checkbox__box \{([^}]*)\}/.exec(css)?.[1] ?? ''
  expect(rule, '找不到 .ember-checkbox__box 的基础规则').not.toBe('')
  return rule
}

describe('EmberCheckbox', () => {
  it('未选:原生 checkbox 存在且未勾选,label 与 input 用 for/id 绑定', () => {
    const w = mountCheckbox({ label: '我已阅读并同意上述文件' })
    const input = w.find('input[type="checkbox"]')
    const label = w.find('label.ember-checkbox__label')

    expect((input.element as HTMLInputElement).checked).toBe(false)
    expect(label.text()).toBe('我已阅读并同意上述文件')
    expect(label.attributes('for')).toBe(input.attributes('id'))
    expect(w.find('.ember-checkbox__control').attributes('data-p-checked')).toBe('false')
  })

  it('未选中描边取 text.tertiary(深色下才看得见;不是 border.divider)', () => {
    const rule = baseBoxRule()
    expect(rule).toContain('border: 1px solid var(--color-text-tertiary);')
    expect(rule).not.toContain('var(--color-border-divider)')
  })

  it('选中:modelValue=true 时 input 勾选,方块进入选中态', () => {
    const w = mountCheckbox({ modelValue: true, label: '同意' })
    expect((w.find('input[type="checkbox"]').element as HTMLInputElement).checked).toBe(true)
    expect(w.find('.ember-checkbox__control').attributes('data-p-checked')).toBe('true')
  })

  it('点选派发 update:modelValue(true)', async () => {
    const w = mountCheckbox({ label: '同意' })
    await w.find('input[type="checkbox"]').setValue(true)
    expect(w.emitted('update:modelValue')?.[0]).toEqual([true])
  })

  it('error:文字提示 + aria-invalid + aria-describedby 指到文案', () => {
    const w = mountCheckbox({ label: '同意', error: '请先阅读并同意以下文件' })
    const input = w.find('input[type="checkbox"]')
    const error = w.find('.ember-checkbox__error')

    expect(error.text()).toBe('请先阅读并同意以下文件')
    expect(w.find('.ember-checkbox').classes()).toContain('ember-checkbox--error')
    expect(input.attributes('aria-invalid')).toBe('true')
    expect(input.attributes('aria-describedby')).toBe(error.attributes('id'))
  })

  it('disabled:原生 disabled + 禁用态类', () => {
    const w = mountCheckbox({ label: '同意', disabled: true })
    expect(w.find('input[type="checkbox"]').attributes('disabled')).toBeDefined()
    expect(w.find('.ember-checkbox').classes()).toContain('ember-checkbox--disabled')
  })

  it('focus():把焦点送回原生 input(page spec §4「未勾选点击」)', () => {
    const w = mountCheckbox({ label: '同意' })
    ;(w.vm as unknown as { focus: () => void }).focus()
    expect(document.activeElement).toBe(w.find('input[type="checkbox"]').element)
    w.unmount()
  })
})
