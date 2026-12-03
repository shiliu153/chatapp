import { flushPromises, mount } from '@vue/test-utils'
import { HttpResponse, http as mswHttp } from 'msw'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import SettingsPage from '@/features/settings/SettingsPage.vue'
import { tokenStore } from '@/api/token-store'
import { setImClientFactory } from '@/im/client'
import type { ImClient } from '@/im/types'
import { THEME_MODE_KEY } from '@/stores/theme'
import { primevuePlugin } from '../support/ember'
import { server } from '../support/server'

/** 退出登录要先登出 IM,这里给个最小假客户端(否则会去连真 IM 服务)。 */
function stubIm() {
  const logout = vi.fn(async () => {})
  setImClientFactory(
    () =>
      ({
        onEvent: () => {},
        init: () => {},
        login: async () => {},
        logout,
        fetchConversations: async () => [],
        fetchHistory: async () => [],
        sendText: async () => ({}) as never,
        sendImage: async () => ({}) as never,
        deleteMessage: async () => {},
        markConversationRead: async () => {},
        deleteConversation: async () => {},
      }) as unknown as ImClient,
  )
  return { logout }
}

/**
 * 设置页引用的路由名全注册成占位路由。
 *
 * 为什么不能只留 `/`:`EmberSettingsTile` 用 `<component :is="RouterLink">` 渲染链接行,
 * 这种动态组件不会被 `stubs: { RouterLink }` 换掉,于是真的走 vue-router ——
 * 名字解析不出来会刷一屏 warning。占位路由让解析有落点。
 */
const SETTINGS_ROUTE_NAMES = [
  'profile-edit',
  'preference',
  'my-posts',
  'favorites',
  'settings-blocks',
  'settings-devices',
  'stats',
  'settings-notifications',
  'settings-feedback',
  'settings-about',
  'legal-agreement',
  'legal-privacy',
]

async function mountPage() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div/>' } },
      { path: '/login', name: 'login', component: { template: '<div/>' } },
      { path: '/mine', name: 'mine', component: { template: '<div/>' } },
      ...SETTINGS_ROUTE_NAMES.map((name) => ({
        path: `/${name}`,
        name,
        component: { template: '<div/>' },
      })),
    ],
  })
  await router.push('/')
  await router.isReady()
  const w = mount(SettingsPage, {
    global: { plugins: [createPinia(), router, primevuePlugin] },
  })
  await flushPromises()
  return { w, router }
}

/** 完整的 `GET /users/me` 报文(开关读 `visits_hidden`) */
const ME = {
  id: 7,
  user_id: 7,
  phone: '13800138000',
  nickname: '小明',
  gender: 'male',
  birthday: '2000-01-01',
  age: 26,
  city: '上海',
  bio: '你好',
  status: 'complete',
  ban_reason: '',
  missing_fields: [],
  tags: [],
  photos: [],
  preference: { target_gender: null, age_min: 18, age_max: 99, city: '' },
  visits_hidden: false,
}

describe('SettingsPage', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    // 退出/注销都会调一次 /auth/logout 清 HttpOnly Cookie;MSW 未铺的请求会直接抛
    server.use(mswHttp.post('/api/v1/auth/logout', () => new HttpResponse(null, { status: 204 })))
  })

  it('列出全部设置入口', async () => {
    stubIm()
    const { w } = await mountPage()
    for (const label of [
      '编辑资料',
      '想找的人',
      '黑名单',
      '我的动态',
      '我的收藏',
      '通知设置',
      '我的数据',
      '意见反馈',
      '关于',
      '用户协议',
      '隐私政策',
    ]) {
      expect(w.text()).toContain(label)
    }
  })

  it('分组标题 + 二级页顶栏:分组是 caption 三组,顶栏有返回与标题', async () => {
    stubIm()
    const { w } = await mountPage()

    expect(w.findAll('.settings__group-title').map((node) => node.text())).toEqual([
      '账号与隐私',
      '帮助与关于',
      '外观',
    ])
    // e2e 的「深链刷新不 404」按 .settings__title 判可见,它现在挂在顶栏 h1 上
    expect(w.find('.ember-page-header__title.settings__title').text()).toBe('设置')
    expect(w.find('.ember-page-header__back').attributes('aria-label')).toBe('返回')
  })

  it('确认后退出登录:先登出 IM,再清凭证并跳登录页', async () => {
    const im = stubIm()
    tokenStore.access = 'a'
    tokenStore.userId = 9
    vi.spyOn(window, 'confirm').mockReturnValue(true)

    const { w, router } = await mountPage()
    await w.find('.settings__logout').trigger('click')
    await flushPromises()

    expect(im.logout).toHaveBeenCalled()
    expect(tokenStore.access).toBeNull()
    expect(router.currentRoute.value.path).toBe('/login')
  })

  it('取消则不退出', async () => {
    stubIm()
    tokenStore.access = 'a'
    vi.spyOn(window, 'confirm').mockReturnValue(false)

    const { w } = await mountPage()
    await w.find('.settings__logout').trigger('click')
    await flushPromises()

    expect(tokenStore.access).toBe('a')
  })

  it('注销账号:两步确认后清会话并跳登录页', async () => {
    const im = stubIm()
    tokenStore.access = 'a'
    tokenStore.userId = 9
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
    server.use(mswHttp.delete('/api/v1/users/me', () => new HttpResponse(null, { status: 204 })))

    const { w, router } = await mountPage()

    await w.find('.settings__delete').trigger('click')
    await flushPromises()

    // 弹窗:先填错 → 提交按钮禁用;填对 → 可提交
    const input = w.find('.delete-dialog__input input')
    const submit = w.find('.delete-dialog__confirm')
    expect(submit.attributes('disabled')).toBeDefined()

    await input.setValue('138')
    expect(submit.attributes('disabled')).toBeDefined()

    await input.setValue('13800138000')
    expect(submit.attributes('disabled')).toBeUndefined()

    await submit.trigger('click')
    await flushPromises()

    expect(im.logout).toHaveBeenCalled()
    expect(tokenStore.access).toBeNull()
    expect(router.currentRoute.value.path).toBe('/login')
    // 注销确认里的「广场动态」已改「回声动态」(W-5.3 的改名口径)
    expect(confirm.mock.calls[0][0]).toContain('回声动态')
    expect(confirm.mock.calls[0][0]).not.toContain('广场')
  })

  it('注销失败(后端 400)留在弹窗内并显示错误,凭证不清', async () => {
    stubIm()
    tokenStore.access = 'a'
    tokenStore.userId = 9
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    // ⚠️ support/server.ts 是 onUnhandledRequest: 'error',未铺的请求会直接抛,
    // 所以必须显式铺一条 400 的 handler,不能靠「没铺 = 失败」。
    server.use(
      mswHttp.delete('/api/v1/users/me', () =>
        HttpResponse.json(
          { code: 400, message: '手机号与当前账号不一致', request_id: 'r' },
          { status: 400 },
        ),
      ),
    )

    const { w, router } = await mountPage()
    await w.find('.settings__delete').trigger('click')
    await flushPromises()
    await w.find('.delete-dialog__input input').setValue('13900139000')
    await w.find('.delete-dialog__confirm').trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/') // 没跳登录页
    expect(tokenStore.access).toBe('a') // 凭证没被清
    // spec §5「注销失败」:错误文案留在 Dialog 里,弹窗不关
    expect(w.find('.delete-dialog__error').text()).toContain('手机号与当前账号不一致')
    expect(w.find('.delete-dialog__confirm').exists()).toBe(true)
  })

  it('隐身浏览开关 → PATCH visits_hidden', async () => {
    stubIm()
    server.use(
      mswHttp.get('/api/v1/users/me', () => HttpResponse.json(ME)),
      mswHttp.patch('/api/v1/users/me', async ({ request }) => {
        const body = (await request.json()) as { visits_hidden?: boolean }
        expect(body).toEqual({ visits_hidden: true })
        return HttpResponse.json({ visits_hidden: true })
      }),
    )

    const { w } = await mountPage()
    expect(w.find('.settings__switch input').attributes('aria-checked')).toBe('false')

    await w.find('.settings__switch input').setValue(true)
    await flushPromises()

    expect(w.find('.settings__switch input').attributes('aria-checked')).toBe('true')
  })

  it('开关的可见文字标签 = 行标题(§8.4:不许只靠颜色表达状态)', async () => {
    stubIm()
    server.use(mswHttp.get('/api/v1/users/me', () => HttpResponse.json(ME)))

    const { w } = await mountPage()

    const tile = w.find('.settings__switch').element.closest('.ember-settings-tile') as HTMLElement
    expect(tile.querySelector('.ember-settings-tile__title')?.textContent).toBe('隐身浏览')

    // 开关自身仍带着同一句话作可访问名(视觉隐藏,语义不隐藏)
    const label = w.find('.settings__switch .ember-switch__label')
    expect(label.text()).toBe('隐身浏览')
    expect(label.classes()).toContain('ember-switch__label--hidden')
  })

  it('保存中:开关禁用 + aria-busy,行标题照旧可见(页面级用例)', async () => {
    stubIm()
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    server.use(
      mswHttp.get('/api/v1/users/me', () => HttpResponse.json(ME)),
      mswHttp.patch('/api/v1/users/me', async () => {
        await gate // 请求挂在这里,模拟「正在落库」
        return HttpResponse.json({ visits_hidden: true })
      }),
    )

    const { w } = await mountPage()
    await w.find('.settings__switch input').setValue(true)
    await flushPromises()

    const pending = w.find('.settings__switch input')
    expect(pending.attributes('disabled')).toBeDefined()
    expect(pending.attributes('aria-busy')).toBe('true')
    // 「保持视觉」:行标题与开关都还在,不是整块消失
    const tile = w.find('.settings__switch').element.closest('.ember-settings-tile') as HTMLElement
    expect(tile.querySelector('.ember-settings-tile__title')?.textContent).toBe('隐身浏览')

    release()
    await flushPromises()

    const settled = w.find('.settings__switch input')
    expect(settled.attributes('disabled')).toBeUndefined()
    expect(settled.attributes('aria-checked')).toBe('true')
  })

  it('保存失败:开关回滚,错误条显示后端文案(卡片内,不弹全局)', async () => {
    stubIm()
    server.use(
      mswHttp.get('/api/v1/users/me', () => HttpResponse.json(ME)),
      mswHttp.patch('/api/v1/users/me', () =>
        HttpResponse.json(
          { code: 50002, message: '服务器开小差了', request_id: 'r' },
          { status: 500 },
        ),
      ),
    )

    const { w } = await mountPage()
    await w.find('.settings__switch input').setValue(true)
    await flushPromises()

    expect(w.find('.settings__switch input').attributes('aria-checked')).toBe('false')
    expect(w.find('.settings__error').text()).toContain('服务器开小差了')
  })

  it('外观三档:点「深色」写本地偏好,选中态跟着变', async () => {
    stubIm()
    const { w } = await mountPage()

    const tabs = w.findAll('.ember-segmented__tab')
    expect(tabs.map((tab) => tab.text())).toEqual(['跟随系统', '浅色', '深色'])

    await tabs[2].trigger('click')
    await flushPromises()

    expect(localStorage.getItem(THEME_MODE_KEY)).toBe('dark')
    expect(w.findAll('.ember-segmented__tab')[2].attributes('aria-selected')).toBe('true')
  })
})
