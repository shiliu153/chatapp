import { flushPromises, mount } from '@vue/test-utils'
import { HttpResponse, http as mswHttp } from 'msw'
import { createMemoryHistory, createRouter } from 'vue-router'
import { describe, expect, it } from 'vitest'
import LoginPage from '@/features/auth/LoginPage.vue'
import { tokenStore } from '@/api/token-store'
import { primevuePlugin } from '../support/ember'
import { freshPinia } from '../support/pinia'
import { server } from '../support/server'

/** 挂一个真实的 memory router,这样 useRouter()/router.push 都是真行为。 */
async function mountLogin() {
  const pinia = freshPinia()
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div/>' } },
      { path: '/home', name: 'home', component: { template: '<div/>' } },
      { path: '/onboarding', name: 'onboarding', component: { template: '<div/>' } },
      { path: '/login', name: 'login', component: { template: '<div/>' } },
    ],
  })
  await router.push('/login')
  await router.isReady()

  const w = mount(LoginPage, {
    global: {
      plugins: [pinia, router, primevuePlugin],
      stubs: { RouterLink: { template: '<a><slot /></a>' } },
    },
  })
  await flushPromises()
  return { w, router }
}

/** PIN 输入框:按占位符找,占位符就是新文案本身(顺带把文案钉住)。 */
const PIN_PLACEHOLDER = 'PIN（6 位数字）'

describe('LoginPage', () => {
  it('第二个输入框是 PIN 而不是验证码,并写清 PIN 的来源', async () => {
    const { w } = await mountLogin()

    expect(w.find(`input[placeholder="${PIN_PLACEHOLDER}"]`).exists()).toBe(true)
    // 报告 S1:不能再说「验证码」,也不能暗示「已发送」
    expect(w.text()).not.toContain('验证码')
    expect(w.text()).not.toContain('已发送')
    // 来源提示与 App 侧 issue 740 同一句
    expect(w.text()).toContain('找邀请你的人索取 6 位 PIN（PIN 不会通过短信下发）')
  })

  it('没有「获取验证码 / 重新发送」按钮(PIN 模式下它什么都不做)', async () => {
    const { w } = await mountLogin()

    expect(w.find('.login__send').exists()).toBe(false)
    expect(w.text()).not.toContain('获取验证码')
    expect(w.text()).not.toContain('秒后重发')
  })

  it('手机号格式不合法时不提交并给出提示', async () => {
    const { w } = await mountLogin()
    await w.find('input[type="tel"]').setValue('138')
    await w.find(`input[placeholder="${PIN_PLACEHOLDER}"]`).setValue('123456')
    await w.find('.login__submit').trigger('click')
    await flushPromises()

    expect(w.text()).toContain('请输入 11 位手机号')
    expect(tokenStore.access).toBeNull()
  })

  it('PIN 位数不足时不提交', async () => {
    const { w } = await mountLogin()
    await w.find('input[type="tel"]').setValue('13800000001')
    await w.find(`input[placeholder="${PIN_PLACEHOLDER}"]`).setValue('12')
    await w.find('.login__submit').trigger('click')
    await flushPromises()

    expect(w.text()).toContain('请输入 6 位数字 PIN')
    expect(tokenStore.access).toBeNull()
  })

  it('PIN 含非数字时本地挡下,不发请求', async () => {
    let hits = 0
    server.use(
      mswHttp.post('/api/v1/auth/sms/verify', () => {
        hits += 1
        return HttpResponse.json({ access: 'a1', refresh: 'r1', is_new_user: false, user_id: 9 })
      }),
    )
    const { w } = await mountLogin()
    await w.find('input[type="tel"]').setValue('13800000001')
    await w.find(`input[placeholder="${PIN_PLACEHOLDER}"]`).setValue('12ab56')
    await w.find('.login__submit').trigger('click')
    await flushPromises()

    expect(w.text()).toContain('请输入 6 位数字 PIN')
    expect(hits).toBe(0)
    expect(tokenStore.access).toBeNull()
  })

  it('PIN 错误(40002)时原样展示后端文案', async () => {
    server.use(
      mswHttp.post('/api/v1/auth/sms/verify', () =>
        HttpResponse.json({ code: 40002, message: '验证码错误', request_id: 'r' }, { status: 400 }),
      ),
    )
    const { w } = await mountLogin()
    await w.find('input[type="tel"]').setValue('13800000001')
    await w.find(`input[placeholder="${PIN_PLACEHOLDER}"]`).setValue('000000')
    await w.find('.login__submit').trigger('click')
    await flushPromises()

    expect(w.text()).toContain('验证码错误')
    expect(tokenStore.access).toBeNull()
  })

  it('40006(该号还没开通 PIN)时原样展示后端文案', async () => {
    server.use(
      mswHttp.post('/api/v1/auth/sms/verify', () =>
        HttpResponse.json(
          { code: 40006, message: '该账号尚未开通 PIN,请联系管理员', request_id: 'r' },
          { status: 400 },
        ),
      ),
    )
    const { w } = await mountLogin()
    await w.find('input[type="tel"]').setValue('13800000001')
    await w.find(`input[placeholder="${PIN_PLACEHOLDER}"]`).setValue('123456')
    await w.find('.login__submit').trigger('click')
    await flushPromises()

    expect(w.text()).toContain('该账号尚未开通 PIN')
    expect(tokenStore.access).toBeNull()
  })

  it('登录成功写入令牌并跳转 /home', async () => {
    server.use(
      mswHttp.post('/api/v1/auth/sms/verify', () =>
        HttpResponse.json({ access: 'a1', refresh: 'r1', is_new_user: false, user_id: 9 }),
      ),
    )
    const { w, router } = await mountLogin()
    await w.find('input[type="tel"]').setValue('13800000001')
    await w.find(`input[placeholder="${PIN_PLACEHOLDER}"]`).setValue('123456')
    await w.find('.login__submit').trigger('click')
    await flushPromises()

    expect(tokenStore.access).toBe('a1')
    expect(router.currentRoute.value.path).toBe('/home')
  })

  it('新用户登录后先去 /onboarding 完善资料(与 App 一致)', async () => {
    server.use(
      mswHttp.post('/api/v1/auth/sms/verify', () =>
        HttpResponse.json({ access: 'a1', refresh: 'r1', is_new_user: true, user_id: 9 }),
      ),
    )
    const { w, router } = await mountLogin()
    await w.find('input[type="tel"]').setValue('13800000001')
    await w.find(`input[placeholder="${PIN_PLACEHOLDER}"]`).setValue('123456')
    await w.find('.login__submit').trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/onboarding')
  })

  it('连错锁定(42902)时展示后端文案', async () => {
    server.use(
      mswHttp.post('/api/v1/auth/sms/verify', () =>
        HttpResponse.json(
          { code: 42902, message: '错误次数过多,请 15 分钟后再试', request_id: 'r' },
          { status: 429 },
        ),
      ),
    )
    const { w } = await mountLogin()
    await w.find('input[type="tel"]').setValue('13800000001')
    await w.find(`input[placeholder="${PIN_PLACEHOLDER}"]`).setValue('000000')
    await w.find('.login__submit').trigger('click')
    await flushPromises()

    expect(w.text()).toContain('错误次数过多')
  })
})
