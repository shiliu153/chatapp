import { mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter, type RouteLocationRaw } from 'vue-router'
import { describe, expect, it } from 'vitest'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import AppSidebar from '@/components/AppSidebar.vue'
import { layout } from '@/layout'
import { freshPinia } from '../support/pinia'

const blank = { template: '<div/>' }

async function mountSidebar(width = 240, current: RouteLocationRaw = { name: 'discovery' }) {
  const pinia = freshPinia()
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'login', component: blank },
      { path: '/home/discovery', name: 'discovery', component: blank },
      { path: '/home/chats', name: 'chats', component: blank },
      { path: '/home/square', name: 'square', component: blank },
      { path: '/home/mine', name: 'mine', component: blank },
      { path: '/chat/:peerId', name: 'chat', component: blank },
      { path: '/posts/:id/likes', name: 'post-likes', component: blank },
      { path: '/favorites', name: 'favorites', component: blank },
      { path: '/settings', name: 'settings', component: blank },
      { path: '/friends/requests', name: 'friends-requests', component: blank },
      { path: '/friends/qr', name: 'friends-qr', component: blank },
    ],
  })
  await router.push(current)
  await router.isReady()

  const w = mount(AppSidebar, {
    props: { width, iconOnly: width < layout.sidebar.iconThreshold, unreadTotal: 3 },
    global: { plugins: [pinia, router], stubs: { RouterLink: { template: '<a><slot /></a>' } } },
  })
  return { w, router }
}

describe('AppSidebar', () => {
  it('宽态展示图标与文字,一级入口用 §9.1 的名字', async () => {
    const { w } = await mountSidebar(240)
    expect(w.text()).toContain('遇见')
    expect(w.text()).toContain('对话')
    expect(w.text()).toContain('回声')
    expect(w.text()).toContain('我')
    expect(w.classes()).not.toContain('app-sidebar--icon-only')
  })

  it('品牌行用 App 图标(透明底 brand-mark img),不再是手绘心形', async () => {
    const { w } = await mountSidebar(240)
    const mark = w.get('.app-sidebar__brand-icon')
    expect(mark.element.tagName).toBe('IMG')
    // 宽态旁边就是产品名文本:图标当装饰,alt 留空
    expect(mark.attributes('alt')).toBe('')
    expect(mark.attributes('src')).toBeTruthy()
  })

  it('窄态品牌行只剩 App 图标时,alt 念出产品名', async () => {
    const { w } = await mountSidebar(120)
    expect(w.get('.app-sidebar__brand-icon').attributes('alt')).toBe('好巧')
  })

  it('窄态只显示图标,并给出 tooltip(文案进 aria-label)', async () => {
    const { w } = await mountSidebar(120)
    expect(w.classes()).toContain('app-sidebar--icon-only')
    expect(w.find('[title="遇见"]').exists()).toBe(true)
    expect(w.find('[aria-label="遇见"]').exists()).toBe(true)
  })

  it('选中态跟随当前路由(唯一高音)', async () => {
    const { w } = await mountSidebar(240, { name: 'square' })
    const active = w.findAll('.ember-nav-item--active')
    expect(active).toHaveLength(1)
    expect(active[0].text()).toContain('回声')
    expect(active[0].attributes('aria-current')).toBe('page')
  })

  it('点赞列表与收藏页高亮「回声」(二级页归一级页)', async () => {
    const likes = await mountSidebar(240, { name: 'post-likes', params: { id: '1' } })
    expect(likes.w.find('.ember-nav-item--active').text()).toContain('回声')

    const favorites = await mountSidebar(240, { name: 'favorites' })
    expect(favorites.w.find('.ember-nav-item--active').text()).toContain('回声')
  })

  it('聊天详情页时高亮「对话」', async () => {
    const { w } = await mountSidebar(240, { name: 'chat', params: { peerId: 'u8' } })
    expect(w.find('.ember-nav-item--active').text()).toContain('对话')
  })

  it('设置页高亮底部「设置」行', async () => {
    const { w } = await mountSidebar(240, { name: 'settings' })
    expect(w.find('.ember-nav-item--active').text()).toContain('设置')
  })

  it('好友申请与我的二维码都高亮底部「好友」行(W1 二级页归它)', async () => {
    const requests = await mountSidebar(240, { name: 'friends-requests' })
    expect(requests.w.find('.ember-nav-item--active').text()).toContain('好友')

    const qr = await mountSidebar(240, { name: 'friends-qr' })
    expect(qr.w.find('.ember-nav-item--active').text()).toContain('好友')
  })

  it('宽态展示未读角标', async () => {
    const { w } = await mountSidebar(240)
    expect(w.find('.ember-badge').text()).toBe('3')
  })

  it('窄态把角标缩成圆点,数量进 aria-label(读屏仍听得到)', async () => {
    const { w } = await mountSidebar(120)
    const badge = w.find('.ember-badge')
    expect(badge.classes()).toContain('ember-badge--dot')
    expect(badge.text()).toBe('')
    const chatRow = w
      .findAll('.ember-nav-item')
      .find((row) => (row.attributes('aria-label') ?? '').startsWith('对话'))
    expect(chatRow?.attributes('aria-label')).toBe('对话,3 条未读')
  })

  it('底部「我」行用 EmberAvatar,并显示昵称(资料没拉到时的降级文案)', async () => {
    const { w } = await mountSidebar(240)
    expect(w.findComponent(EmberAvatar).exists()).toBe(true)
    expect(w.text()).toContain('我的资料')
  })

  it('拖拽手柄按下时派发 resize-start', async () => {
    const { w } = await mountSidebar(240)
    await w.find('.app-sidebar__handle').trigger('pointerdown')
    expect(w.emitted('resize-start')).toHaveLength(1)
  })

  it('拖拽手柄带无障碍名(spec §4)', async () => {
    const { w } = await mountSidebar(240)
    expect(w.find('.app-sidebar__handle').attributes('aria-label')).toBe('调整侧栏宽度')
  })

  it('双击手柄复位', async () => {
    const { w } = await mountSidebar(240)
    await w.find('.app-sidebar__handle').trigger('dblclick')
    expect(w.emitted('resize-reset')).toHaveLength(1)
  })
})
