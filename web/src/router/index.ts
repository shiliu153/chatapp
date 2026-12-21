import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import { DEMO_ACCOUNT } from '@/features/auth/demoAccount'
import { useProfileStore } from '@/stores/profile'
import { useSessionStore } from '@/stores/session'
import { routes } from './routes'

/** 组件目检页只在开发期注册(Task 1.7)。 */
function devRoutes(): RouteRecordRaw[] {
  return import.meta.env.DEV
    ? [{ path: '/dev/components', component: () => import('@/features/dev/ComponentsPage.vue') }]
    : []
}

export function createAppRouter() {
  const router = createRouter({
    history: createWebHistory(),
    routes: [...routes, ...devRoutes()],
  })

  router.beforeEach(async (to) => {
    // 1) 会话态:首次进入先恢复
    const session = useSessionStore()
    if (session.status === 'loading') await session.restore()

    // 2) 公开路由直接放行(协议全文未登录也要能看;`/login` 也不触发演示自动登录)
    if (to.meta.public) {
      // 已登录还停在登录页 → 回家
      if (session.status === 'loggedIn' && to.name === 'login') {
        return { name: 'discovery' }
      }
      return true
    }

    if (session.status !== 'loggedIn') {
      // 演示模式(issue #939):未登录也没有 `DEMO_ACCOUNT` → 照旧回登录页
      if (!DEMO_ACCOUNT) return { name: 'login' }
      try {
        const { isNewUser } = await session.verify(DEMO_ACCOUNT.phone, DEMO_ACCOUNT.pin)
        // 预热过的演示号不会走这里;纯兜底,新号仍先去完善资料
        if (isNewUser) return { name: 'onboarding' }
        // 成功 → 继续原导航(正常落 /home/discovery)
      } catch {
        // 静默回落登录页:不弹 toast,让手动登录入口照常工作
        return { name: 'login' }
      }
    }

    // 3) 封禁:重封禁全域拦截(spec §5.1)。
    //    资料只在首次进入时拉一次,避免每次路由跳转都打接口。
    const profile = useProfileStore()
    if (!profile.profile) {
      await profile.load()
    }
    if (profile.isBannedHeavy && to.name !== 'banned') {
      return { name: 'banned' }
    }
    return true
  })

  return router
}

export const router = createAppRouter()
