import { HttpResponse, http as mswHttp } from 'msw'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { tokenStore } from '@/api/token-store'
import { createAppRouter } from '@/router'
import { server } from '../support/server'

// 演示账号默认关闭(.env.test 不写 VITE_DEMO_*);演示模式用例用 demo.account 打开。
// 用 getter 而不是静态对象,守卫里每次读 `DEMO_ACCOUNT` 都能拿到当前值。
const demo = vi.hoisted(() => ({
  account: null as { phone: string; pin: string } | null,
}))
vi.mock('@/features/auth/demoAccount', () => ({
  get DEMO_ACCOUNT() {
    return demo.account
  },
}))

const DEMO = { phone: '13800000000', pin: '258369' }

/**
 * `/users/me`:带 Bearer 才算已登录,不带就 401(`session.restore()` 据此判未登录,
 * 守卫才会走演示自动登录那条分支)。
 */
const meHandler = () =>
  mswHttp.get('/api/v1/users/me', ({ request }) => {
    if (!request.headers.get('authorization')) {
      return HttpResponse.json(
        { code: 401, message: '未登录', request_id: 'req-401' },
        { status: 401 },
      )
    }
    return HttpResponse.json({ id: 1, status: 'complete' })
  })

/** 401 之后拦截器会试一次 refresh;这里让它同样失败,落回未登录态。 */
const refreshFails = () =>
  mswHttp.post('/api/v1/auth/token/refresh', () =>
    HttpResponse.json({ code: 401, message: '登录已失效', request_id: 'req-401' }, { status: 401 }),
  )

/** 记录 `POST /auth/sms/verify` 的请求体,供断言「发没发、发了什么」。 */
const verifyRequests: { phone: string; code: string }[] = []

function verifyHandler(mode: 'ok' | 'fail', isNewUser = false) {
  return mswHttp.post('/api/v1/auth/sms/verify', async ({ request }) => {
    const body = (await request.json()) as { phone: string; code: string }
    verifyRequests.push(body)
    if (mode === 'fail') {
      return HttpResponse.json(
        { code: 40002, message: 'PIN 不正确,请重新输入', request_id: 'req-1' },
        { status: 400 },
      )
    }
    return HttpResponse.json({ access: 'demo-access', user_id: 42, is_new_user: isNewUser })
  })
}

function loginLocally() {
  tokenStore.access = 'a'
  tokenStore.userId = 5
}

/** 伪造移动端 UA(判断逻辑已随引导页一起删除,这里只验证它不再影响路由)。 */
function fakeMobileNavigator(): () => void {
  const original = Object.getOwnPropertyDescriptor(window, 'navigator')
  Object.defineProperty(window, 'navigator', {
    configurable: true,
    value: {
      platform: 'iPhone',
      userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)',
      maxTouchPoints: 5,
    },
  })
  return () => {
    if (original) Object.defineProperty(window, 'navigator', original)
  }
}

function resetState(): void {
  setActivePinia(createPinia())
  localStorage.clear()
  localStorage.setItem('hb.legalAgreed', '1')
  verifyRequests.length = 0
}

describe('路由守卫(桌面)', () => {
  beforeEach(() => {
    resetState()
    demo.account = null
  })

  it('演示模式未启用:未登录访问 /home 被送到 /login', async () => {
    server.use(meHandler(), refreshFails())
    const router = createAppRouter()
    await router.push('/home')
    expect(router.currentRoute.value.path).toBe('/login')
  })

  it('未登录可以访问协议全文(公开路由)', async () => {
    server.use(meHandler(), refreshFails())
    const router = createAppRouter()
    await router.push('/legal/privacy')
    expect(router.currentRoute.value.path).toBe('/legal/privacy')
  })

  it('已登录访问 /login 被送回首页发现页', async () => {
    loginLocally()
    server.use(meHandler())
    const router = createAppRouter()
    await router.push('/login')
    expect(router.currentRoute.value.path).toBe('/home/discovery')
  })

  it('已登录访问 /home 落在发现页(默认子路由)', async () => {
    loginLocally()
    server.use(meHandler())
    const router = createAppRouter()
    await router.push('/home')
    expect(router.currentRoute.value.path).toBe('/home/discovery')
  })
})

describe('路由守卫(演示模式)', () => {
  beforeEach(() => {
    resetState()
    demo.account = DEMO
  })

  it('未登录访问 /home 自动用演示账号登录,落在 /home/discovery', async () => {
    server.use(meHandler(), refreshFails(), verifyHandler('ok'))
    const router = createAppRouter()
    await router.push('/home')
    expect(verifyRequests).toEqual([{ phone: DEMO.phone, code: DEMO.pin }])
    expect(router.currentRoute.value.path).toBe('/home/discovery')
  })

  it('自动登录成功但 is_new_user=true → 先去 /onboarding', async () => {
    server.use(meHandler(), refreshFails(), verifyHandler('ok', true))
    const router = createAppRouter()
    await router.push('/home')
    expect(router.currentRoute.value.path).toBe('/onboarding')
  })

  it('verify 失败 → 静默回 /login(不抛错)', async () => {
    server.use(meHandler(), refreshFails(), verifyHandler('fail'))
    const router = createAppRouter()
    await router.push('/home')
    expect(verifyRequests).toEqual([{ phone: DEMO.phone, code: DEMO.pin }])
    expect(router.currentRoute.value.path).toBe('/login')
  })

  it('未登录访问 /login 停在登录页,不触发 verify', async () => {
    server.use(meHandler(), refreshFails(), verifyHandler('ok'))
    const router = createAppRouter()
    await router.push('/login')
    expect(router.currentRoute.value.path).toBe('/login')
    expect(verifyRequests).toEqual([])
  })

  it('已登录时不再触发 verify', async () => {
    loginLocally()
    server.use(meHandler(), verifyHandler('ok'))
    const router = createAppRouter()
    await router.push('/home')
    expect(router.currentRoute.value.path).toBe('/home/discovery')
    expect(verifyRequests).toEqual([])
  })

  it('移动端 UA 不再被送 /mobile-guard,与 PC 走同一套入口', async () => {
    server.use(meHandler(), refreshFails(), verifyHandler('ok'))
    const restore = fakeMobileNavigator()
    try {
      const router = createAppRouter()
      await router.push('/home')
      expect(router.currentRoute.value.path).toBe('/home/discovery')
    } finally {
      restore()
    }
  })

  it('移动端 UA + verify 失败 → 落 /login(不是已删除的引导页)', async () => {
    server.use(meHandler(), refreshFails(), verifyHandler('fail'))
    const restore = fakeMobileNavigator()
    try {
      const router = createAppRouter()
      await router.push('/home')
      expect(router.currentRoute.value.path).toBe('/login')
    } finally {
      restore()
    }
  })
})

afterEach(() => {
  demo.account = null
  verifyRequests.length = 0
})
