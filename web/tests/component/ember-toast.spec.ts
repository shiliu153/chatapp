import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import EmberToast from '@/components/ember/EmberToast.vue'

/**
 * Toast 的两条硬要求(W-5.6b page spec §3.2;spec §8.3「Toast」):
 *
 * 1. **底 `overlay.scrim` + 字 `overlay.on`**,13 号、`radius.md` —— 这一对是 W-5.6a
 *    才补齐的配对色。写死白字会绕过对比度门禁,也让 App / Web 两侧取值分叉,所以
 *    判据只能读 CSS 源(jsdom 没有真实层叠)。
 * 2. **不堆叠**:`useToast` 一个调用点只有一份 `text`,新的顶替旧的 —— 组件侧的表现就是
 *    「同一时刻最多一个 `.ember-toast` 节点」,空文案连节点都不留。
 */
/** 去掉注释再匹配:注释里也会引类名与取值,不当代码判。 */
const CSS = readFileSync(resolve(process.cwd(), 'src/styles/ember-components.css'), 'utf8').replace(
  /\/\*[\s\S]*?\*\//g,
  '',
)

/**
 * 取一条类规则体(本文件没有嵌套块,按 `}` 切够用)。
 * 选择器列表(`A,\nB {`)也算命中:从该类名起抓到下一个 `{` 即可。
 */
function rule(selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return new RegExp(`${escaped}[^{]*\\{([^}]*)\\}`).exec(CSS)?.[1] ?? ''
}

describe('EmberToast', () => {
  it('有文案时渲染一条 role="status"', () => {
    const w = mount(EmberToast, { props: { text: '已复制' } })
    const toast = w.find('.ember-toast')
    expect(toast.exists()).toBe(true)
    expect(toast.attributes('role')).toBe('status')
    expect(toast.text()).toBe('已复制')
  })

  it('空文案不渲染节点(2s 到点后不留空壳)', () => {
    const w = mount(EmberToast, { props: { text: '' } })
    expect(w.find('.ember-toast').exists()).toBe(false)
  })

  it('换文案是替换同一处,不是叠出第二条', async () => {
    const w = mount(EmberToast, { props: { text: '第一条' } })
    await w.setProps({ text: '第二条' })

    expect(w.findAll('.ember-toast')).toHaveLength(1)
    expect(w.text()).toBe('第二条')
  })

  it('底色取 overlay.scrim、字色取 overlay.on(不写死白字)', () => {
    const base = rule('.ember-toast')

    expect(base).toContain('background-color: var(--color-overlay-scrim)')
    expect(base).toContain('color: var(--color-overlay-on)')
    expect(base).toContain('font-size: var(--font-size-caption)')
    expect(base).toContain('border-radius: var(--radius-md)')
    // 写死白/黑等于把暗色模式那条腿锯掉
    expect(base).not.toMatch(/#fff|#ffffff|white|rgb\(/i)
  })

  it('进出只做淡入 + 上移 8,时长取 spring.effects(120ms linear)', () => {
    const enter = rule('.ember-toast-enter-from')

    expect(enter).toContain('opacity: 0')
    expect(enter).toContain('var(--space-8)')
    expect(rule('.ember-toast-enter-active')).toContain('var(--ember-duration-effects)')
    expect(rule('.ember-toast-enter-active')).toContain('var(--ember-ease-effects)')
  })
})
