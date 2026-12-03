import { mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { describe, expect, it } from 'vitest'
import AboutPage from '@/features/settings/AboutPage.vue'
import pkg from '../../package.json'

/** 页面顶栏的返回走 `useRouter()`,挂载时要给个 router */
async function mountPage() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div/>' } },
      { path: '/settings', name: 'settings', component: { template: '<div/>' } },
      { path: '/legal/agreement', name: 'legal-agreement', component: { template: '<div/>' } },
      { path: '/legal/privacy', name: 'legal-privacy', component: { template: '<div/>' } },
    ],
  })
  await router.push('/')
  await router.isReady()
  return mount(AboutPage, { global: { plugins: [router] } })
}

describe('AboutPage', () => {
  it('展示应用名、版本与协议入口', async () => {
    const w = await mountPage()

    expect(w.text()).toContain('心跳')
    // 版本号来自 package.json,经 vite.config 的 define 注入成 __APP_VERSION__ ——
    // 断言对着 package.json 读,升版本号时不需要手改本文件。
    expect(w.find('.about__version').text()).toContain(pkg.version)
    expect(w.find('.about__agreement').text()).toContain('用户协议')
    expect(w.find('.about__privacy').text()).toContain('隐私政策')
  })

  it('协议入口整行可点(链接行),箭头由 EmberSettingsTile 给', async () => {
    const w = await mountPage()

    const agreement = w.find('.about__agreement')
    expect(agreement.element.tagName).toBe('A')
    expect(agreement.attributes('href')).toBe('/legal/agreement')
    expect(agreement.find('.ember-settings-tile__chevron').exists()).toBe(true)
  })

  it('品牌标记不再用渐变方块(§3.5 禁用装饰性渐变)', async () => {
    const w = await mountPage()
    const mark = w.find('.about__mark')
    expect(mark.exists()).toBe(true)
    expect(mark.find('svg').exists()).toBe(true)
  })
})
