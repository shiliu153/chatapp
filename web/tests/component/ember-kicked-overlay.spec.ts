import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import EmberKickedOverlay from '@/components/ember/EmberKickedOverlay.vue'
import { useSessionStore } from '@/stores/session'
import { freshPinia } from '../support/pinia'

/**
 * 被顶下线遮罩(W-5.6b page spec §3.2;spec §3.3 / §9.3)。
 *
 * 三条硬要求:
 * 1. 全屏 `overlay.scrim` + 居中 `.ember-card`(取值读 CSS 源,jsdom 没有真实层叠);
 * 2. 主按钮「重新登录」+ 文字按钮「知道了」,两者都止于「承认」(出口相同);
 * 3. **不提供关闭 X** —— 会话已清空,关掉遮罩只会看到登录页,给 X 等于让人多点一次。
 */
/** 去掉注释再匹配:注释里也会引类名与取值,不当代码判。 */
const CSS = readFileSync(resolve(process.cwd(), 'src/styles/ember-components.css'), 'utf8').replace(
  /\/\*[\s\S]*?\*\//g,
  '',
)

/** 取一条类规则体(选择器列表也算命中:抓到下一个 `{` 即可)。 */
function rule(selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return new RegExp(`${escaped}[^{]*\\{([^}]*)\\}`).exec(CSS)?.[1] ?? ''
}

function mountOverlay() {
  const pinia = freshPinia()
  const store = useSessionStore()
  const w = mount(EmberKickedOverlay, { global: { plugins: [pinia] } })
  return { w, store }
}

describe('EmberKickedOverlay', () => {
  it('未被顶号时不渲染', () => {
    expect(mountOverlay().w.find('.ember-kicked-overlay').exists()).toBe(false)
  })

  it('被顶号时展示全屏提示与重新登录按钮', async () => {
    const { w, store } = mountOverlay()
    store.kicked = true
    await w.vm.$nextTick()

    expect(w.find('.ember-kicked-overlay').exists()).toBe(true)
    expect(w.text()).toContain('账号已在其他设备登录')

    await w.findAll('button')[0].trigger('click')
    expect(store.kicked).toBe(false)
  })

  it('是模态对话框(读屏能识别),标题与说明都已关联', async () => {
    const { w, store } = mountOverlay()
    store.kicked = true
    await w.vm.$nextTick()

    const dialog = w.find('[role="alertdialog"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.attributes('aria-modal')).toBe('true')
    expect(dialog.attributes('aria-labelledby')).toBeTruthy()
    expect(dialog.attributes('aria-describedby')).toBeTruthy()
  })

  it('两个按钮:主按钮「重新登录」+ 文字按钮「知道了」,都止于承认', async () => {
    const { w, store } = mountOverlay()
    store.kicked = true
    await w.vm.$nextTick()

    const buttons = w.findAll('button')
    expect(buttons.map((b) => b.text())).toEqual(['重新登录', '知道了'])
    expect(buttons[0].classes()).toContain('ember-button--primary')
    expect(buttons[1].classes()).toContain('ember-button--text')

    await buttons[1].trigger('click')
    expect(store.kicked).toBe(false)
  })

  it('不提供关闭 X:遮罩里没有任何只有图标的按钮', async () => {
    const { w, store } = mountOverlay()
    store.kicked = true
    await w.vm.$nextTick()

    const iconOnly = w.findAll('button').filter((b) => b.text().trim() === '')
    expect(iconOnly).toHaveLength(0)
  })

  it('取值:全屏 overlay.scrim 底 + 居中卡片(读 CSS 源)', () => {
    const overlay = rule('.ember-kicked-overlay')

    expect(overlay).toContain('background-color: var(--color-overlay-scrim)')
    expect(overlay).toContain('inset: 0')
    expect(overlay).not.toMatch(/#1c1714|rgba?\(/i)
    // 卡片本体复用 .ember-card(surface.card + radius.lg),遮罩内不自造一套卡片样式
    expect(rule('.ember-kicked-overlay__title')).toContain('var(--font-size-subtitle)')
    expect(rule('.ember-kicked-overlay__desc')).toContain('var(--color-text-secondary)')
  })
})
