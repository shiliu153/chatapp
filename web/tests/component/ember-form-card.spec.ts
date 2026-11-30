import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import EmberFormCard from '@/components/ember/EmberFormCard.vue'
import { primevuePlugin } from '../support/ember'

/**
 * EmberFormCard 覆盖 page spec §3.3(标题 / 说明 / 卡片壳)与 §4「全局失败」那一格:
 * 卡片内错误条(13 status.danger + 8% 淡底),不弹全局 Toast,已填内容保留。
 * default / 深色两种卡片形态是取值问题,由 tests/unit/ember-components.spec.ts 判 CSS。
 */
function mountCard(props: Record<string, unknown> = {}, slot = '<input />') {
  return mount(EmberFormCard, {
    props: { title: '心跳', ...props },
    slots: { default: slot },
    global: { plugins: [primevuePlugin] },
  })
}

describe('EmberFormCard', () => {
  it('标题是一级标题(浏览器与读屏都按 heading 认),卡片壳类齐全', () => {
    const w = mountCard()
    const heading = w.find('h1.ember-auth-card__title')
    expect(heading.text()).toBe('心跳')
    expect(w.find('.ember-auth-card-wrap').exists()).toBe(true)
    expect(w.find('.ember-auth-card').exists()).toBe(true)
  })

  it('说明文案走 description 插槽', () => {
    const w = mountCard({ description: '手机号登录,未注册将自动创建账号' })
    expect(w.find('.ember-auth-card__desc').text()).toBe('手机号登录,未注册将自动创建账号')
  })

  it('不给 description 时不渲染说明节点', () => {
    expect(mountCard().find('.ember-auth-card__desc').exists()).toBe(false)
  })

  it('全局失败:卡片内错误条(role=alert),插槽内容不丢', () => {
    const w = mountCard({ error: '验证码错误' }, '<input placeholder="手机号" />')
    const bar = w.find('.ember-auth-card__error')
    expect(bar.text()).toBe('验证码错误')
    expect(bar.attributes('role')).toBe('alert')
    expect(w.find('input[placeholder="手机号"]').exists()).toBe(true)
  })

  it('无错误时不渲染错误条(避免与表单错误重复播报)', () => {
    expect(mountCard().find('.ember-auth-card__error').exists()).toBe(false)
  })
})
