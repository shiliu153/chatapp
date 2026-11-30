import { mount } from '@vue/test-utils'
import { h } from 'vue'
import { describe, expect, it } from 'vitest'
import EmberSettingsTile from '@/components/ember/EmberSettingsTile.vue'
import IconGear from '@/components/icons/IconGear.vue'

/**
 * `EmberSettingsTile` 覆盖 W-5.5 page spec §4「设置行」三格
 * (default / hover / disabled)与 §3.2 的 API(title / subtitle / 右侧 slot / 箭头)。
 *
 * hover 与按压的视觉是 CSS(`.ember-settings-tile:hover { background: surface.sunken }`),
 * jsdom 没有真实层叠,所以那两条由 `tests/unit/ember-components.spec.ts` 读文件判;
 * 这里钉住「外壳是不是真交互元素」「点了发不发事件」「箭头什么时候出现」。
 */

/** RouterLink 的替身:把 `to` 摊成 href,这样能断言「整行是一个链接」。 */
function linkStub() {
  return {
    props: { to: { type: [String, Object], default: null } },
    template: '<a :href="typeof to === \'string\' ? to : JSON.stringify(to)"><slot /></a>',
  }
}

function mountTile(
  props: Record<string, unknown> = {},
  slots: Record<string, () => unknown> = {},
) {
  return mount(EmberSettingsTile, {
    props: { title: '编辑资料', ...props },
    slots,
    global: { stubs: { RouterLink: linkStub() } },
  })
}

describe('EmberSettingsTile:内容与外壳', () => {
  it('标题 / 副标题渲染;没有副标题时不渲染空行', () => {
    const w = mountTile({ subtitle: '昵称、照片、标签' })
    expect(w.find('.ember-settings-tile__title').text()).toBe('编辑资料')
    expect(w.find('.ember-settings-tile__subtitle').text()).toBe('昵称、照片、标签')

    const bare = mountTile()
    expect(bare.find('.ember-settings-tile__subtitle').exists()).toBe(false)
  })

  it('给了 to 就是链接行(整行可点),箭头默认出现', () => {
    const w = mountTile({ to: '/profile/edit' })
    expect(w.element.tagName).toBe('A')
    expect(w.attributes('href')).toBe('/profile/edit')
    expect(w.find('.ember-settings-tile__chevron').exists()).toBe(true)
    // 图标是装饰:语义靠行内文字与 aria(§8.4)
    expect(w.find('.ember-settings-tile__chevron svg').attributes('aria-hidden')).toBe('true')
  })

  it('没有 to 就是页内动作按钮,默认不带箭头', () => {
    const w = mountTile()
    expect(w.element.tagName).toBe('BUTTON')
    expect(w.attributes('type')).toBe('button')
    expect(w.find('.ember-settings-tile__chevron').exists()).toBe(false)
  })

  it('chevron 可以显式打开 / 关掉(开关行的「值 + 开关」不该带箭头)', () => {
    expect(mountTile({ chevron: true }).find('.ember-settings-tile__chevron').exists()).toBe(true)
    expect(
      mountTile({ to: '/settings', chevron: false }).find('.ember-settings-tile__chevron').exists(),
    ).toBe(false)
  })

  it('左侧图标与右侧 slot(值 / 开关)各就各位', () => {
    const w = mountTile(
      { title: '隐身浏览' },
      {
        icon: () => h(IconGear, { size: 20 }),
        default: () => h('span', { class: 'ember-settings-tile__value' }, '开'),
      },
    )
    expect(w.find('.ember-settings-tile__icon svg').exists()).toBe(true)
    expect(w.find('.ember-settings-tile__value').text()).toBe('开')
  })
})

describe('EmberSettingsTile:交互与 disabled', () => {
  it('可点时派发 click(页内动作)', async () => {
    const w = mountTile()
    await w.trigger('click')
    expect(w.emitted('click')).toHaveLength(1)
  })

  it('disabled:原生禁用 + 置灰类,且不派发 click(§4「disabled 文字 text.tertiary」)', async () => {
    const w = mountTile({ disabled: true })
    expect(w.attributes('disabled')).toBeDefined()
    expect(w.attributes('aria-disabled')).toBe('true')
    expect(w.classes()).toContain('ember-settings-tile--disabled')

    await w.trigger('click')

    expect(w.emitted('click')).toBeUndefined()
  })

  it('disabled 优先于 to:降级成禁用的按钮行,不再是链接', () => {
    const w = mountTile({ to: '/profile/edit', disabled: true })
    expect(w.element.tagName).toBe('BUTTON')
    expect(w.find('.ember-settings-tile__chevron').exists()).toBe(false)
  })
})
