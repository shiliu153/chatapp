import { mount } from '@vue/test-utils'
import { h } from 'vue'
import { describe, expect, it } from 'vitest'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import { primevuePlugin } from '../support/ember'

/**
 * `EmberEmpty` 覆盖 W-5.2 page spec §3.2 / §5 与 spec §8.3「空态」:
 * 插画(明暗两份)+ 标题 + 说明 + 可选主按钮;且**不接受灰色图标**做占位。
 */
const ART = {
  light: '/illustrations/discovery_empty_light.png',
  dark: '/illustrations/discovery_empty_dark.png',
}

function mountEmpty(props: Record<string, unknown> = {}, withAction = false) {
  return mount(EmberEmpty, {
    props: { illustration: ART, title: '附近的卡都滑完了', description: '过一会儿再来看看', ...props },
    slots: withAction
      ? { default: () => h(EmberButton, { variant: 'primary' }, () => '重置筛选') }
      : {},
    global: { plugins: [primevuePlugin] },
  })
}

describe('EmberEmpty:内容', () => {
  it('标题与说明都渲染(标题 17/w600、说明 13 text.secondary 由 CSS 表达)', () => {
    const w = mountEmpty()
    expect(w.find('.ember-empty__title').text()).toBe('附近的卡都滑完了')
    expect(w.find('.ember-empty__desc').text()).toBe('过一会儿再来看看')
  })

  it('说明可省略', () => {
    expect(mountEmpty({ description: '' }).find('.ember-empty__desc').exists()).toBe(false)
  })

  it('插画渲染明暗两份 img(选图交给 CSS 的两条主题路径)', () => {
    const w = mountEmpty()
    expect(w.find('.ember-empty__art--light').attributes('src')).toBe(ART.light)
    expect(w.find('.ember-empty__art--dark').attributes('src')).toBe(ART.dark)
    // 插画是装饰:标题与说明已经承担了语义,读屏不重复念图
    expect(w.find('.ember-empty__art--light').attributes('alt')).toBe('')
  })
})

describe('EmberEmpty:主按钮插槽', () => {
  it('给插槽才渲染主按钮(空态出口:重置筛选 / 重试)', async () => {
    const w = mountEmpty({}, true)
    expect(w.find('.ember-empty__action').exists()).toBe(true)
    expect(w.find('.ember-empty__action button').text()).toBe('重置筛选')
  })

  it('不给插槽时整块按钮区不渲染', () => {
    expect(mountEmpty().find('.ember-empty__action').exists()).toBe(false)
  })
})

/**
 * 纯文案变体(W-5.5b page spec §5「黑名单为空」):手上没有那张插画时,
 * 只给标题 + 说明 —— 而不是硬塞一个灰色图标顶替(§8.3 明令禁止)。
 */
describe('EmberEmpty:纯文案变体', () => {
  it('不给 illustration:不渲染插画块,也不留任何占位图形', () => {
    const w = mountEmpty({ illustration: undefined })
    expect(w.find('.ember-empty__art').exists()).toBe(false)
    expect(w.find('img').exists()).toBe(false)
    expect(w.find('svg').exists()).toBe(false)
  })

  it('带 --plain 类,标题与说明照旧', () => {
    const w = mountEmpty({ illustration: undefined, title: '黑名单是空的' })
    expect(w.classes()).toContain('ember-empty--plain')
    expect(w.find('.ember-empty__title').text()).toBe('黑名单是空的')
    expect(w.find('.ember-empty__desc').text()).toBe('过一会儿再来看看')
  })

  it('给了 illustration 就不带 --plain(两种形态互斥)', () => {
    expect(mountEmpty().classes()).not.toContain('ember-empty--plain')
  })
})
