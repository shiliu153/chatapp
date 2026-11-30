import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'

/**
 * `EmberAvatar` 覆盖 spec §8.2 / §8.3「头像」的每一格:
 * default(有图 / 首字兜底)、六档尺寸、selected(在线点 / 新配对环)、
 * 以及 §8.4「图片有替代文字、状态有语义标签」。
 */
describe('EmberAvatar:图与兜底', () => {
  it('有 src 时渲染图片(装饰性 alt,语义由外层承担)', () => {
    const w = mount(EmberAvatar, { props: { src: 'https://cdn/a.jpg', name: '小雨', size: 48 } })
    const img = w.find('.ember-avatar__img')
    expect(img.exists()).toBe(true)
    expect(img.attributes('src')).toBe('https://cdn/a.jpg')
    expect(img.attributes('alt')).toBe('')
  })

  it('无图时用昵称首字,而不是空圈或灰色图标', () => {
    const w = mount(EmberAvatar, { props: { name: '小雨', size: 48 } })
    expect(w.find('.ember-avatar__img').exists()).toBe(false)
    expect(w.find('.ember-avatar__initial').text()).toBe('小')
  })

  it('昵称为空时回落到「?」(emoji 昵称按 code point 取首字,不劈成半个)', () => {
    expect(mount(EmberAvatar, { props: { name: '' } }).find('.ember-avatar__initial').text()).toBe('?')
    expect(mount(EmberAvatar, { props: { name: '🌙月亮' } }).find('.ember-avatar__initial').text()).toBe(
      '🌙',
    )
  })
})

describe('EmberAvatar:尺寸六档', () => {
  it.each([28, 32, 40, 48, 56, 96])('size=%i 落到宽高内联样式与尺寸类', (size) => {
    const w = mount(EmberAvatar, { props: { name: 'A', size: size as 28 } })
    expect(w.attributes('style')).toContain(`width: ${size}px`)
    expect(w.attributes('style')).toContain(`height: ${size}px`)
    expect(w.classes()).toContain(`ember-avatar--${size}`)
  })
})

describe('EmberAvatar:在线与新配对', () => {
  it('online 才渲染在线点;小尺寸档加 small 类(直径 8)', () => {
    expect(mount(EmberAvatar, { props: { name: 'A', size: 48 } }).find('.ember-avatar__online').exists()).toBe(
      false,
    )
    const small = mount(EmberAvatar, { props: { name: 'A', size: 32, online: true } })
    expect(small.find('.ember-avatar__online').exists()).toBe(true)
    expect(small.classes()).toContain('ember-avatar--online-small')
  })

  it('在线状态有可读语义(颜色不是唯一线索,§8.4)', () => {
    expect(mount(EmberAvatar, { props: { name: '小雨', online: true } }).attributes('aria-label')).toBe(
      '小雨，在线',
    )
  })

  it('glow 是新配对环(类上有,视觉在 CSS)', () => {
    const w = mount(EmberAvatar, { props: { name: '小雨', glow: true } })
    expect(w.classes()).toContain('ember-avatar--glow')
    expect(w.attributes('aria-label')).toContain('新配对')
  })
})
