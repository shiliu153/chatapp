import { mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { describe, expect, it } from 'vitest'
import NotificationSettingsPage from '@/features/settings/NotificationSettingsPage.vue'

/** 页面顶栏的返回走 `useRouter()`,挂载时要给个 router */
async function mountPage() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div/>' } },
      { path: '/settings', name: 'settings', component: { template: '<div/>' } },
    ],
  })
  await router.push('/')
  await router.isReady()
  return mount(NotificationSettingsPage, { global: { plugins: [router] } })
}

describe('NotificationSettingsPage', () => {
  it('两个开关都禁用并标注即将上线', async () => {
    const w = await mountPage()

    expect(w.text()).toContain('新配对提醒')
    expect(w.text()).toContain('新消息提醒')
    expect(w.findAll('.notify__soon')).toHaveLength(2)

    const switches = w.findAll('.notify__switch')
    expect(switches).toHaveLength(2)
    // 开关本体是 EmberSwitch 里的原生 input(PrimeVue ToggleSwitch)
    for (const item of switches) {
      const input = item.find('input')
      expect(input.attributes('disabled')).toBeDefined()
      expect(input.attributes('aria-checked')).toBe('false')
    }
  })

  it('每个开关都有可访问名 = 行标题(行标题是可见文字标签)', async () => {
    const w = await mountPage()

    const titles = w.findAll('.ember-settings-tile__title').map((node) => node.text())
    expect(titles).toEqual(['新配对提醒', '新消息提醒'])

    const switchLabels = w.findAll('.notify__switch .ember-switch__label')
    expect(switchLabels.map((node) => node.text())).toEqual(['新配对提醒', '新消息提醒'])
    // 视觉隐藏(同一句话不在屏幕上出现两遍),语义仍在
    for (const label of switchLabels) {
      expect(label.classes()).toContain('ember-switch__label--hidden')
    }
  })

  it('占位开关不写任何设置:页面仍明说「不会保存任何设置」', async () => {
    const w = await mountPage()
    expect(w.find('.notify__hint').text()).toContain('不会保存任何设置')
  })
})
