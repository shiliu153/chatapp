import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import EmberRadioChip from '@/components/ember/EmberRadioChip.vue'

/**
 * EmberRadioChip 覆盖 page spec §4 的性别 chip 四格(default / selected /
 * focus-visible / disabled)。基座是**原生** radio,所以键盘、读屏与 `role=radio`
 * 都由浏览器给,测试只需钉住语义与选中态。
 */
const OPTIONS = [
  { value: 'female', label: '女生' },
  { value: 'male', label: '男生' },
]

function mountChip(props: Record<string, unknown> = {}) {
  return mount(EmberRadioChip, {
    props: { modelValue: '', options: OPTIONS, name: 'gender', label: '性别', ...props },
  })
}

describe('EmberRadioChip', () => {
  it('默认:一组原生 radio,组有名字,每个选项都有可访问名', () => {
    const w = mountChip()
    const group = w.find('[role="radiogroup"]')
    expect(group.attributes('aria-label')).toBe('性别')
    expect(w.findAll('input[type="radio"]')).toHaveLength(2)
    expect(w.findAll('label').map((l) => l.text())).toEqual(['女生', '男生'])
    // 同组共用一个 name,浏览器才会互斥
    const names = w.findAll('input[type="radio"]').map((i) => i.attributes('name'))
    expect(new Set(names).size).toBe(1)
  })

  it('未选:两个都没勾', () => {
    const inputs = mountChip().findAll('input[type="radio"]')
    expect(inputs.every((i) => !(i.element as HTMLInputElement).checked)).toBe(true)
  })

  it('selected:modelValue 对应的那个被勾选', () => {
    const w = mountChip({ modelValue: 'female' })
    expect((w.find('input[value="female"]').element as HTMLInputElement).checked).toBe(true)
    expect((w.find('input[value="male"]').element as HTMLInputElement).checked).toBe(false)
  })

  it('点选派发 update:modelValue(value)', async () => {
    const w = mountChip()
    await w.find('input[value="male"]').setValue(true)
    expect(w.emitted('update:modelValue')?.[0]).toEqual(['male'])
  })

  it('disabled:两个原生 radio 都禁用', () => {
    const w = mountChip({ disabled: true })
    expect(w.findAll('input[type="radio"]').every((i) => i.attributes('disabled') !== undefined)).toBe(
      true,
    )
  })

  it('block:等分铺满一行(准入页的性别二选一)', () => {
    expect(mountChip({ block: true }).find('.ember-radio-chip').classes()).toContain(
      'ember-radio-chip--block',
    )
  })

  it('没有 label 时不硬塞空的 aria-label', () => {
    expect(mountChip({ label: '' }).find('[role="radiogroup"]').attributes('aria-label')).toBeUndefined()
  })
})
