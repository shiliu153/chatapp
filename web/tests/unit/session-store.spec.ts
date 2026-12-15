import { createPinia, setActivePinia } from 'pinia'
import { HttpResponse, http as mswHttp } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'
import { sessionEvents } from '@/api/session-events'
import { tokenStore } from '@/api/token-store'
import {
  draftAccountId,
  draftKey,
  migratedKey,
  readDraft,
  resetDrafts,
  saveDraft,
} from '@/features/chat/draft'
import { readPostDraft, savePostDraft } from '@/features/square/postDraft'
import { useSessionStore } from '@/stores/session'
import { server } from '../support/server'

const meHandler = () =>
  mswHttp.get('/api/v1/users/me', () => HttpResponse.json({ id: 1, user_id: 5 }))

const unauthorized = () =>
  HttpResponse.json({ code: 40100, message: '未认证', request_id: 'r' }, { status: 401 })

const logoutHandler = () =>
  mswHttp.post('/api/v1/auth/logout', () => new HttpResponse(null, { status: 204 }))

/** 造一次验证码登录成功:`accountId` 就是 `/auth/sms/verify` 的 `user_id`(账号 id)。 */
const verifyAs = (accountId: number) =>
  mswHttp.post('/api/v1/auth/sms/verify', () =>
    HttpResponse.json({ access: 'a1', is_new_user: false, user_id: accountId }),
  )

/** 静默登录:/users/me 的 `user_id` 才是账号 id(`id` 是资料主键,不是它)。 */
const meAs = (accountId: number) =>
  mswHttp.get('/api/v1/users/me', () => HttpResponse.json({ id: 1, user_id: accountId }))

describe('session store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    sessionEvents._reset()
    // 草稿的账号绑定是模块级状态:逐用例清,免得上一条用例的账号泄漏到这一条
    localStorage.clear()
    resetDrafts()
  })

  it('初始状态是 loading(与 App 的 SessionLoading 对应)', () => {
    expect(useSessionStore().status).toBe('loading')
  })

  it('verify 成功后把 access 放内存、账号 id 落本地', async () => {
    server.use(
      mswHttp.post('/api/v1/auth/sms/verify', () =>
        HttpResponse.json({ access: 'a1', is_new_user: true, user_id: 9 }),
      ),
    )
    const store = useSessionStore()

    await store.verify('13800000001', '123456')

    expect(store.status).toBe('loggedIn')
    expect(store.userId).toBe(9)
    expect(tokenStore.access).toBe('a1')
    // 长期凭证由 HttpOnly Cookie 承载,JS 侧没有任何持久化令牌
    expect(localStorage.getItem('hb.access')).toBeNull()
    expect(localStorage.getItem('hb.refresh')).toBeNull()
  })

  it('verify 把 isNewUser 交给调用方(新用户要先去完善资料,与 App 一致)', async () => {
    server.use(
      mswHttp.post('/api/v1/auth/sms/verify', () =>
        HttpResponse.json({ access: 'a1', is_new_user: true, user_id: 9 }),
      ),
    )

    const result = await useSessionStore().verify('13800000001', '123456')

    expect(result.isNewUser).toBe(true)
  })

  it('verify 对老用户返回 isNewUser=false(不该被再拉去引导页)', async () => {
    server.use(
      mswHttp.post('/api/v1/auth/sms/verify', () =>
        HttpResponse.json({ access: 'a1', is_new_user: false, user_id: 9 }),
      ),
    )

    const result = await useSessionStore().verify('13800000001', '123456')

    expect(result.isNewUser).toBe(false)
  })

  it('verify 失败时不改变登录态', async () => {
    server.use(
      mswHttp.post('/api/v1/auth/sms/verify', () =>
        HttpResponse.json({ code: 40003, message: '验证码错误', request_id: 'r' }, { status: 400 }),
      ),
    )
    const store = useSessionStore()

    await expect(store.verify('13800000001', '000000')).rejects.toMatchObject({ code: 40003 })

    expect(store.status).toBe('loading')
    expect(tokenStore.access).toBeNull()
  })

  it('restore:没有 Cookie 也没有内存令牌 → loggedOut', async () => {
    server.use(
      mswHttp.get('/api/v1/users/me', unauthorized),
      mswHttp.post('/api/v1/auth/token/refresh', unauthorized),
    )
    const store = useSessionStore()

    await store.restore()

    expect(store.status).toBe('loggedOut')
  })

  it('restore:刷新成功后 /users/me 通 → loggedIn,user_id 取自接口', async () => {
    tokenStore.access = 'a'
    server.use(meHandler())
    const store = useSessionStore()

    await store.restore()

    expect(store.status).toBe('loggedIn')
    expect(store.userId).toBe(5)
  })

  it('logout 调接口清 Cookie 并回到 loggedOut', async () => {
    tokenStore.access = 'a'
    tokenStore.userId = 5
    server.use(meHandler(), logoutHandler())
    const store = useSessionStore()
    await store.restore()

    await store.logout()

    expect(store.status).toBe('loggedOut')
    expect(store.userId).toBeNull()
    expect(tokenStore.access).toBeNull()
  })

  it('logout 接口失败也要清本地,不能把用户卡在已登录态', async () => {
    tokenStore.access = 'a'
    server.use(
      mswHttp.post('/api/v1/auth/logout', () =>
        HttpResponse.json({ code: 500, message: '服务异常', request_id: 'r' }, { status: 500 }),
      ),
    )
    const store = useSessionStore()

    await store.logout()

    expect(store.status).toBe('loggedOut')
    expect(tokenStore.access).toBeNull()
  })

  it('被顶号事件把 kicked 置为 true 并清凭证', async () => {
    tokenStore.access = 'a'
    server.use(meHandler())
    const store = useSessionStore()
    await store.restore()

    sessionEvents.emitKickedOffline()

    expect(store.kicked).toBe(true)
    expect(store.status).toBe('loggedOut')
    expect(tokenStore.access).toBeNull()
  })

  it('被顶下线的遮罩文案按服务端 reason 出(未知值回落通用那句)', async () => {
    tokenStore.access = 'a'
    server.use(meHandler())
    const store = useSessionStore()
    await store.restore()

    // 「退出所有设备」不是被顶号:提示必须是「你已退出所有设备」
    sessionEvents.emitKickedOffline('revoked')
    expect(store.kicked).toBe(true)
    expect(store.kickedNotice.title).toBe('你已退出所有设备')

    // 未知 reason(前向兼容):回落通用文案,不空白
    sessionEvents.emitKickedOffline('unknown')
    expect(store.kickedNotice.title).toBe('账号已在其他设备登录')

    // HTTP 层 401 顶号没有 reason,同样走通用文案
    sessionEvents.emitKickedOffline()
    expect(store.kickedNotice.title).toBe('账号已在其他设备登录')
  })

  it('会话过期(刷新失败)只退出登录,不置 kicked', async () => {
    tokenStore.access = 'a'
    server.use(meHandler())
    const store = useSessionStore()
    await store.restore()

    sessionEvents.emitSessionExpired()

    expect(store.kicked).toBe(false)
    expect(store.status).toBe('loggedOut')
    expect(tokenStore.access).toBeNull()
  })

  it('acknowledgeKicked 关掉全屏提示', async () => {
    const store = useSessionStore()
    sessionEvents.emitKickedOffline()
    expect(store.kicked).toBe(true)

    store.acknowledgeKicked()

    expect(store.kicked).toBe(false)
  })

  it('deleteAccount 只清本账号动态草稿，清会话由页面编排', async () => {
    tokenStore.access = 'a'
    tokenStore.userId = 5
    server.use(
      mswHttp.delete('/api/v1/users/me', () => new HttpResponse(null, { status: 204 })),
      logoutHandler(),
    )
    const store = useSessionStore()

    savePostDraft(5, '待删除')
    savePostDraft(6, '另一个账号')
    await store.deleteAccount('13800138000')
    expect(readPostDraft(5)).toBe('')
    expect(readPostDraft(6)).toBe('另一个账号')

    expect(store.status).toBe('loading') // 未被自己改掉
    expect(tokenStore.access).toBe('a')
  })

  it('deleteAccount 失败向上抛(手机号不匹配)', async () => {
    server.use(
      mswHttp.delete('/api/v1/users/me', () =>
        HttpResponse.json(
          { code: 400, message: '手机号与当前账号不一致', request_id: 'r' },
          { status: 400 },
        ),
      ),
    )

    tokenStore.userId = 5
    savePostDraft(5, '保留')
    await expect(useSessionStore().deleteAccount('13900139000')).rejects.toMatchObject({
      code: 400,
    })
    expect(readPostDraft(5)).toBe('保留')
  })

  // --- 草稿跟随会话(报告 §S11 / issue #714 验收 2–5)---

  it('登录成功后草稿绑到这个账号上(键按账号分段)', async () => {
    server.use(verifyAs(9))

    await useSessionStore().verify('13800000001', '123456')
    saveDraft('u9', '给小明')

    expect(draftAccountId()).toBe(9)
    expect(localStorage.getItem(draftKey(9, 'u9'))).toBe('给小明')
  })

  it('登录时清掉旧格式草稿键并留下标记位(验收 4)', async () => {
    localStorage.setItem('chat_draft:u9', '不可归属的老草稿')
    server.use(verifyAs(9))

    await useSessionStore().verify('13800000001', '123456')

    expect(localStorage.getItem('chat_draft:u9')).toBeNull()
    expect(localStorage.getItem(migratedKey(9))).not.toBeNull()
  })

  it('静默登录(restore)同样绑账号:草稿按 /users/me 的 user_id 读', async () => {
    localStorage.setItem(draftKey(5, 'u9'), '上次没说完')
    tokenStore.access = 'a'
    server.use(meAs(5))

    await useSessionStore().restore()

    expect(draftAccountId()).toBe(5)
    expect(readDraft('u9')).toBe('上次没说完')
  })

  it('共用浏览器换号:A 的草稿不会被 B 读到,回到 A 还在(验收 2、3)', async () => {
    server.use(verifyAs(5), logoutHandler())
    const store = useSessionStore()

    await store.verify('13800000001', '123456')
    saveDraft('u9', 'A 没说完的话')

    await store.logout()
    expect(readDraft('u9')).toBe('')
    expect(draftAccountId()).toBeNull()

    // 同一个浏览器里换 B 登录,聊的也是同一个人
    server.use(verifyAs(8))
    await store.verify('13800000002', '123456')

    expect(readDraft('u9')).toBe('')
    // 磁盘上属于 A 的草稿没被动过
    expect(localStorage.getItem(draftKey(5, 'u9'))).toBe('A 没说完的话')

    // B 退出、A 重新登录:草稿仍在
    await store.logout()
    server.use(verifyAs(5))
    await store.verify('13800000001', '123456')

    expect(readDraft('u9')).toBe('A 没说完的话')
  })

  it('退出登录清空草稿镜像,磁盘保留', async () => {
    server.use(verifyAs(5), logoutHandler())
    const store = useSessionStore()
    await store.verify('13800000001', '123456')
    saveDraft('u9', '退出前的字')

    await store.logout()

    expect(readDraft('u9')).toBe('')
    expect(localStorage.getItem(draftKey(5, 'u9'))).toBe('退出前的字')
  })

  it('被顶下线(401 + 40101)清空草稿镜像(验收 5)', async () => {
    tokenStore.access = 'a'
    server.use(meAs(5))
    const store = useSessionStore()
    await store.restore()
    saveDraft('u9', '被顶下线前打的字')

    sessionEvents.emitKickedOffline()

    expect(store.kicked).toBe(true)
    expect(draftAccountId()).toBeNull()
    expect(readDraft('u9')).toBe('')
    // 磁盘保留:重新登录还接着写
    expect(localStorage.getItem(draftKey(5, 'u9'))).toBe('被顶下线前打的字')
  })

  it('会话过期(刷新失败)也清空草稿镜像', async () => {
    tokenStore.access = 'a'
    server.use(meAs(5))
    const store = useSessionStore()
    await store.restore()
    saveDraft('u9', '过期前打的字')

    sessionEvents.emitSessionExpired()

    expect(store.status).toBe('loggedOut')
    expect(draftAccountId()).toBeNull()
    expect(readDraft('u9')).toBe('')
  })
})
