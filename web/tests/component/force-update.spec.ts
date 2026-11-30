import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import ForceUpdate from '@/features/app/ForceUpdate.vue'

/**
 * 强制更新页(page spec §3.3 / §4):文案 + 版本号 + 下载入口。
 * 「无任何出口」这条由结构表达 —— 页面上**没有**按钮、没有跳过、没有返回,这里也一并钉住。
 */
function mountPage(props: Record<string, unknown> = {}) {
  return mount(ForceUpdate, {
    props: { current: '1.0.15', min: '1.0.16', downloadUrl: '', ...props },
  })
}

describe('ForceUpdate', () => {
  it('标题与版本号(当前 / 最低要求都要看得见)', () => {
    const w = mountPage()
    expect(w.find('h1').text()).toBe('需要更新后才能继续使用')
    expect(w.find('.force-update__version').text()).toContain('1.0.15')
    expect(w.find('.force-update__version').text()).toContain('1.0.16')
  })

  it('有 download_url 时给「主按钮外观的 <a>」', () => {
    const w = mountPage({ downloadUrl: 'https://example.com/app.apk' })
    const link = w.find('a.force-update__link')
    expect(link.attributes('href')).toBe('https://example.com/app.apk')
    expect(link.classes()).toContain('ember-button--primary')
    expect(link.text()).toBe('下载新版本')
  })

  it('没有 download_url 时只显示文案,不留死链', () => {
    const w = mountPage({ downloadUrl: '' })
    expect(w.find('a').exists()).toBe(false)
    expect(w.text()).toContain('需要更新后才能继续使用')
  })

  it('没有任何出口(没有跳过 / 返回 / 其他按钮)', () => {
    const w = mountPage({ downloadUrl: 'https://example.com/app.apk' })
    expect(w.findAll('button')).toHaveLength(0)
    expect(w.findAll('a')).toHaveLength(1)
  })
})
