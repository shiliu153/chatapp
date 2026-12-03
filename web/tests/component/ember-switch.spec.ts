import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import EmberSwitch from '@/components/ember/EmberSwitch.vue'
import { primevuePlugin } from '../support/ember'

/**
 * `EmberSwitch` 覆盖 W-5.5 page spec §4「开关行」四格(on / off / disabled / 保存中)
 * 与 §3.2 / §7 第 2 条的三条硬要求:
 *
 * 1. 原生 input 带 `role="switch"` + `aria-checked`(由 PrimeVue 给);
 * 2. **必须有可见文字标签**(`label` prop),且标签与开关是同一个 `<label>` 里的隐式关联
 *    —— 读屏念的就是这句话,不是「无名开关」;
 * 3. 不靠颜色单独表达状态(位置 + `aria-checked` + 文案)。
 *
 * 视觉在 CSS(`.ember-switch*`),jsdom 拿不到层叠,所以「开/关两态的取值」这条读文件判。
 */
function mountSwitch(props: Record<string, unknown> = {}) {
  return mount(EmberSwitch, {
    props: { modelValue: false, label: '隐身浏览', ...props },
    global: { plugins: [primevuePlugin] },
    attachTo: document.body,
  })
}

/** 从组件层 CSS 里取某条规则块(只取第一处匹配,够用于下面两条取值断言)。 */
function ruleOf(selector: string): string {
  const css = readFileSync(resolve(process.cwd(), 'src/styles/ember-components.css'), 'utf8')
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const rule = new RegExp(`${escaped} \\{([^}]*)\\}`).exec(css)?.[1] ?? ''
  expect(rule, `找不到 ${selector} 的规则`).not.toBe('')
  return rule
}

describe('EmberSwitch:选中态与语义', () => {
  it('关闭:原生 input 未勾选,role=switch 且 aria-checked=false', () => {
    const input = mountSwitch().find('input[type="checkbox"]')
    expect(input.exists()).toBe(true)
    expect(input.attributes('role')).toBe('switch')
    expect(input.attributes('aria-checked')).toBe('false')
    expect((input.element as HTMLInputElement).checked).toBe(false)
  })

  it('打开:modelValue=true → input 勾选且 aria-checked=true', () => {
    const input = mountSwitch({ modelValue: true }).find('input[type="checkbox"]')
    expect(input.attributes('aria-checked')).toBe('true')
    expect((input.element as HTMLInputElement).checked).toBe(true)
  })

  it('可见文字标签:文案渲染成 label 内的文字(input 在同一个 label 里 → 隐式关联)', () => {
    const w = mountSwitch({ label: '隐身浏览' })
    const label = w.find('label.ember-switch')
    expect(label.exists()).toBe(true)
    expect(label.text()).toContain('隐身浏览')
    expect(label.find('input[role="switch"]').exists()).toBe(true)
    expect(w.find('.ember-switch__label').classes()).not.toContain('ember-switch__label--hidden')
  })

  it('hideLabel 只隐藏视觉、不隐藏语义(设置在行标题已写着同一句话时用)', () => {
    const w = mountSwitch({ hideLabel: true })
    expect(w.find('.ember-switch__label').classes()).toContain('ember-switch__label--hidden')
    expect(w.find('.ember-switch__label').text()).toBe('隐身浏览')
  })

  it('点选派发 update:modelValue(true)', async () => {
    const w = mountSwitch()
    await w.find('input[type="checkbox"]').setValue(true)
    expect(w.emitted('update:modelValue')?.[0]).toEqual([true])
  })
})

describe('EmberSwitch:disabled 与保存中', () => {
  it('disabled:原生禁用、加置灰类,且点不动', async () => {
    const w = mountSwitch({ disabled: true })
    const input = w.find('input[type="checkbox"]')
    expect(input.attributes('disabled')).toBeDefined()
    expect(w.find('.ember-switch').classes()).toContain('ember-switch--disabled')

    await input.setValue(true)

    // 原生 disabled 的 input 在浏览器里不会派发 change;jsdom 里 setValue 也不该产生值更新
    expect(w.emitted('update:modelValue')).toBeUndefined()
  })

  /**
   * 「保存中」(page spec §4「开关行」第四格,**本单首次上页面时补**):
   * 请求在飞时禁用 + `aria-busy`,但**保持视觉** —— 所以是独立的 `busy` 而
   * 不是让页面自己传 `disabled`(那样轨道会被置灰,像是整行失效了)。
   */
  it('busy:禁用 + aria-busy + 自己的类,点不动', async () => {
    const w = mountSwitch({ busy: true })
    const input = w.find('input[type="checkbox"]')
    expect(input.attributes('disabled')).toBeDefined()
    expect(input.attributes('aria-busy')).toBe('true')
    expect(w.find('.ember-switch').classes()).toContain('ember-switch--busy')
    // 不是单纯的 disabled:那一类不该同时出现(busy 负责把置灰收回来)
    expect(w.find('.ember-switch').classes()).not.toContain('ember-switch--disabled')

    await input.setValue(true)
    expect(w.emitted('update:modelValue')).toBeUndefined()
  })

  it('busy 不改变开 / 关的读数(保存中仍看得出当前状态)', () => {
    const input = mountSwitch({ busy: true, modelValue: true }).find('input[type="checkbox"]')
    expect(input.attributes('aria-checked')).toBe('true')
    expect((input.element as HTMLInputElement).checked).toBe(true)
  })

  it('非 busy 时没有 aria-busy(常态不该自称加载中)', () => {
    expect(mountSwitch().find('input[type="checkbox"]').attributes('aria-busy')).toBeUndefined()
  })
})

describe('EmberSwitch:两态取值(spec §3.2「开 brand.default / 关 surface.sunken」)', () => {
  it('关:轨道取 surface.sunken;开:轨道取 brand.default', () => {
    expect(ruleOf('.ember-switch__slider')).toContain(
      'background-color: var(--color-surface-sunken);',
    )
    expect(ruleOf('.ember-switch__input:checked + .ember-switch__slider')).toContain(
      'background-color: var(--color-brand-default);',
    )
  })

  it('滑块:开态取 brand.on,并靠位移再给一条非颜色的线索', () => {
    const checkedHandle = ruleOf(
      '.ember-switch__input:checked + .ember-switch__slider .ember-switch__handle',
    )
    expect(checkedHandle).toContain('background-color: var(--color-brand-on);')
    expect(checkedHandle).toContain('transform: translateX(var(--ember-switch-handle-travel));')
  })

  it('焦点环 2px brand + 2px 间隙(§8.4,禁止只写 outline:none)', () => {
    const focus = ruleOf('.ember-switch__input:focus-visible + .ember-switch__slider')
    expect(focus).toContain('outline: var(--ember-focus-ring-width) solid var(--color-brand-default);')
    expect(focus).toContain('outline-offset: var(--ember-focus-ring-width);')
  })

  it('保存中保持视觉:busy 把 disabled 的不透明度收回到 1(page spec §4「开关行」)', () => {
    expect(
      ruleOf('.ember-switch--busy .ember-switch__input:disabled + .ember-switch__slider'),
    ).toContain('opacity: 1;')
  })
})
