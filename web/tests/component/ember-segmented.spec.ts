import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import EmberSegmented from '@/components/ember/EmberSegmented.vue'

/**
 * `EmberSegmented` 覆盖 W-5.3 page spec §3.2 的**四格**:未选 / 选中 / 焦点环 / 切换动效档。
 *
 * 前三格是语义(谁能被读屏念成 tab、选中态怎么表达),第四格是取值 —— 取值住在
 * `ember-components.css`,jsdom 拿不到真实层叠,所以那一格按文件判(与
 * `ember-components.spec.ts` 同一套理由)。
 */
const OPTIONS = [
  { value: 'recommend', label: '推荐' },
  { value: 'following', label: '关注' },
] as const

function mountSegmented(modelValue: 'recommend' | 'following' = 'recommend') {
  return mount(EmberSegmented, { props: { options: OPTIONS, modelValue, label: '动态流' } })
}

describe('EmberSegmented:未选 / 选中', () => {
  it('外壳是 tablist,带可访问名', () => {
    const w = mountSegmented()
    expect(w.attributes('role')).toBe('tablist')
    expect(w.attributes('aria-label')).toBe('动态流')
  })

  it('未选段:不带选中类,aria-selected=false', () => {
    const w = mountSegmented('recommend')
    const tabs = w.findAll('.ember-segmented__tab')

    expect(tabs).toHaveLength(2)
    expect(tabs[1].classes()).not.toContain('ember-segmented__tab--active')
    expect(tabs[1].attributes('aria-selected')).toBe('false')
  })

  it('选中段:带选中类,aria-selected=true(颜色不是唯一线索)', () => {
    const w = mountSegmented('following')
    const tabs = w.findAll('.ember-segmented__tab')

    expect(tabs[1].classes()).toContain('ember-segmented__tab--active')
    expect(tabs[1].attributes('aria-selected')).toBe('true')
    expect(tabs[0].attributes('aria-selected')).toBe('false')
  })

  it('每个段都是 role=tab 的 button(Tab 顺序跟随视觉顺序)', () => {
    const w = mountSegmented()
    const tabs = w.findAll('.ember-segmented__tab')

    expect(tabs.every((tab) => tab.attributes('role') === 'tab')).toBe(true)
    expect(tabs.every((tab) => tab.element.tagName === 'BUTTON')).toBe(true)
    expect(tabs.map((tab) => tab.text())).toEqual(['推荐', '关注'])
  })
})

describe('EmberSegmented:切换', () => {
  it('点未选中的段派发 update:modelValue', async () => {
    const w = mountSegmented('recommend')
    await w.findAll('.ember-segmented__tab')[1].trigger('click')

    expect(w.emitted('update:modelValue')?.[0]).toEqual(['following'])
  })

  it('点已选中的段不发事件(免得父级拿同值重拉一次)', async () => {
    const w = mountSegmented('recommend')
    await w.findAll('.ember-segmented__tab')[0].trigger('click')

    expect(w.emitted('update:modelValue')).toBeUndefined()
  })
})

describe('EmberSegmented:取值(读数于 ember-components.css)', () => {
  const css = readFileSync(resolve(process.cwd(), 'src/styles/ember-components.css'), 'utf8')

  it('未选 surface.sunken + text.secondary,选中 brand 12% 底 + brand 字 w600', () => {
    const base = /\.ember-segmented__tab \{([\s\S]*?)\n\}/.exec(css)?.[1] ?? ''
    const active = /\.ember-segmented__tab--active \{([\s\S]*?)\n\}/.exec(css)?.[1] ?? ''

    expect(base).toContain('background-color: var(--color-surface-sunken);')
    expect(base).toContain('color: var(--color-text-secondary);')
    expect(active).toContain(
      'background-color: color-mix(in srgb, var(--color-brand-default) 12%, transparent);',
    )
    expect(active).toContain('color: var(--color-brand-default);')
    expect(active).toContain('font-weight: var(--font-weight-semibold);')
  })

  it('焦点环 2px brand + 2px 间隙,切换用 fast 档', () => {
    const focus = /\.ember-segmented__tab:focus-visible \{([\s\S]*?)\n\}/.exec(css)?.[1] ?? ''
    const base = /\.ember-segmented__tab \{([\s\S]*?)\n\}/.exec(css)?.[1] ?? ''

    expect(focus).toContain('outline: var(--ember-focus-ring-width) solid var(--color-brand-default);')
    expect(focus).toContain('outline-offset: var(--ember-focus-ring-width);')
    expect(base).toContain('var(--ember-duration-fast) var(--ember-ease-fast)')
  })

  it('热区 44 = Web 触控下限(§8.4)', () => {
    const base = /\.ember-segmented__tab \{([\s\S]*?)\n\}/.exec(css)?.[1] ?? ''
    expect(base).toContain('height: var(--size-touch-web);')
  })
})
