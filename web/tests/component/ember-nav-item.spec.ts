import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { mount } from '@vue/test-utils'
import { h, markRaw, type Component } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { describe, expect, it } from 'vitest'
import EmberNavItem from '@/components/ember/EmberNavItem.vue'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import IconHeart from '@/components/icons/IconHeart.vue'
import IconHeartFill from '@/components/icons/IconHeartFill.vue'
import IconUser from '@/components/icons/IconUser.vue'

const blank = { template: '<div/>' }

// 组件当 prop 传时先 markRaw:VTU 会把 props 包成响应式,Vue 会对组件对象告警
const Heart = markRaw(IconHeart)
const HeartFill = markRaw(IconHeartFill)
const User = markRaw(IconUser)

interface NavItemProps {
  to?: string
  icon?: Component
  iconActive?: Component
  label?: string
  active?: boolean
  badge?: number
  iconOnly?: boolean
}

/** 真 router + 真 RouterLink:`aria-current` 与 `href` 都出自 RouterLink,不能 stub 掉。 */
async function mountNavItem(props: NavItemProps = {}, slotIcon?: Component) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'login', component: blank },
      { path: '/home/discovery', name: 'discovery', component: blank },
      { path: '/home/mine', name: 'mine', component: blank },
    ],
  })
  await router.push({ name: 'discovery' })
  await router.isReady()

  const w = mount(EmberNavItem, {
    props: { to: 'discovery', icon: Heart, iconActive: HeartFill, label: '遇见', ...props },
    // 插槽以 VNode 形式给:`#icon` 用来放 `EmberAvatar`(底部「我」行)
    slots: slotIcon ? { icon: () => h(slotIcon) } : {},
    global: { plugins: [router] },
  })
  return w
}

/** `ember-components.css` 的原文:§4 里 hover / focus-visible / reduced-motion 三格只能读文件判。 */
const css = readFileSync(
  resolve(process.cwd(), 'src/styles/ember-components.css'),
  'utf8',
).replace(/\/\*[\s\S]*?\*\//g, '')

describe('EmberNavItem:default / hover(spec §3.3 / §4)', () => {
  it('渲染成 RouterLink(默认态无 aria-current),标签与 Regular 图标都在', async () => {
    const w = await mountNavItem()
    expect(w.element.tagName).toBe('A')
    expect(w.attributes('href')).toBe('/home/discovery')
    expect(w.attributes('aria-current')).toBeUndefined()
    expect(w.classes()).toContain('ember-nav-item')
    expect(w.text()).toBe('遇见')
    expect(w.findComponent(Heart).exists()).toBe(true)
    expect(w.findComponent(HeartFill).exists()).toBe(false)
  })

  it('hover 底改 surface.sunken、选中态是 12% 朱砂药丸行(取值只在组件层出现)', () => {
    expect(css).toContain('.ember-nav-item:hover {\n  background-color: var(--color-surface-sunken);\n}')
    expect(css).toContain(
      'background-color: color-mix(in srgb, var(--color-brand-default) 12%, transparent);',
    )
  })

  it('行高 44(Web 触控下限)、圆角 radius.md、内边距 space-8(spec §3.2)', () => {
    const rule = /\.ember-nav-item \{([\s\S]*?)\n\}/.exec(css)?.[1] ?? ''
    expect(rule).toContain('height: var(--size-touch-web);')
    expect(rule).toContain('border-radius: var(--radius-md);')
    expect(rule).toContain('padding-inline: var(--space-8);')
    expect(rule).toContain('gap: var(--space-8);')
  })
})

describe('EmberNavItem:active(spec §3.3 / §4)', () => {
  it('选中态:aria-current="page" + 药丸行类 + 换 Fill 图标', async () => {
    const w = await mountNavItem({ active: true })
    expect(w.attributes('aria-current')).toBe('page')
    expect(w.classes()).toContain('ember-nav-item--active')
    expect(w.findComponent(HeartFill).exists()).toBe(true)
    expect(w.findComponent(IconHeart).exists()).toBe(false)
  })

  it('没给 iconActive 时 active 沿用 icon(单变体图标也能用)', async () => {
    const w = await mountNavItem({ active: true, icon: User, iconActive: undefined })
    expect(w.findComponent(User).exists()).toBe(true)
    expect(w.classes()).toContain('ember-nav-item--active')
  })
})

describe('EmberNavItem:focus-visible(spec §4 / §8.4)', () => {
  it('焦点环是 2px brand + 2px 间隙;不允许只写 outline: none', () => {
    expect(css).toContain(
      '.ember-nav-item:focus-visible {\n  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);\n  outline-offset: var(--ember-focus-ring-width);\n}',
    )
  })

  it('是原生 <a>,键盘顺序与视觉顺序一致(没有从 Tab 序列里摘掉)', async () => {
    const w = await mountNavItem()
    expect(w.attributes('tabindex')).toBeUndefined()
  })
})

describe('EmberNavItem:未读角标 0 / 1–99 / ≥100(spec §4)', () => {
  it('0 不渲染角标', async () => {
    const w = await mountNavItem({ badge: 0 })
    expect(w.find('.ember-badge').exists()).toBe(false)
  })

  it('1–99 显示数字', async () => {
    expect((await mountNavItem({ badge: 1 })).find('.ember-badge').text()).toBe('1')
    expect((await mountNavItem({ badge: 99 })).find('.ember-badge').text()).toBe('99')
  })

  it('≥100 显示「99+」', async () => {
    expect((await mountNavItem({ badge: 100 })).find('.ember-badge').text()).toBe('99+')
    expect((await mountNavItem({ badge: 4_231 })).find('.ember-badge').text()).toBe('99+')
  })
})

describe('EmberNavItem:icon-only(spec §4)', () => {
  it('只渲染图标并居中,不渲染文案', async () => {
    const w = await mountNavItem({ iconOnly: true })
    expect(w.classes()).toContain('ember-nav-item--icon-only')
    expect(w.find('.ember-nav-item__label').exists()).toBe(false)
    expect(w.text()).toBe('')
    expect(w.findComponent(Heart).exists()).toBe(true)
  })

  it('title 与 aria-label 同文案 —— 读屏仍能定位这一行', async () => {
    const w = await mountNavItem({ iconOnly: true })
    expect(w.attributes('aria-label')).toBe('遇见')
    expect(w.attributes('title')).toBe('遇见')
  })

  it('角标缩成 8px 圆点:不显示数字,数量进 aria-label', async () => {
    const w = await mountNavItem({ iconOnly: true, badge: 5 })
    const badge = w.find('.ember-badge')
    expect(badge.classes()).toContain('ember-badge--dot')
    expect(badge.text()).toBe('')
    expect(badge.attributes('aria-hidden')).toBe('true')
    expect(w.attributes('aria-label')).toBe('遇见,5 条未读')
    expect(w.attributes('title')).toBe('遇见,5 条未读')
  })

  it('未读数缺失时不渲染圆点,名字里也没有「条未读」', async () => {
    const w = await mountNavItem({ iconOnly: true, badge: 0 })
    expect(w.find('.ember-badge').exists()).toBe(false)
    expect(w.attributes('aria-label')).toBe('遇见')
  })
})

describe('EmberNavItem:图标插槽(底部「我」行的头像,spec §4)', () => {
  it('给了 #icon 插槽就用它,不再渲染图标组件', async () => {
    const w = await mountNavItem({ to: 'mine', label: '我的资料', icon: Heart }, EmberAvatar)
    expect(w.findComponent(EmberAvatar).exists()).toBe(true)
    expect(w.findComponent(IconHeart).exists()).toBe(false)
    expect(w.text()).toContain('我的资料')
  })
})

describe('EmberNavItem:reduced-motion(spec §4 / §7.3)', () => {
  it('导航行进了 120ms linear 的降级块', () => {
    const block = /@media \(prefers-reduced-motion: reduce\) \{([\s\S]*)\n\}/.exec(css)?.[1] ?? ''
    expect(block).toContain('.ember-nav-item,')
    expect(block).toContain('var(--ember-duration-effects)')
    expect(block).toContain('var(--ember-ease-effects)')
  })
})
