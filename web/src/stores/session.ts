import { defineStore } from 'pinia'
import { ref } from 'vue'
import * as authApi from '@/api/auth'
import { http } from '@/api/http'
import { sessionEvents } from '@/api/session-events'
import { tokenStore } from '@/api/token-store'
import * as usersApi from '@/api/users'
import { bindDraftAccount, resetDrafts } from '@/features/chat/draft'
import { savePostDraft } from '@/features/square/postDraft'
import { kickNotice } from '@/im/kick-reason'
import type { KickNotice, KickReason } from '@/im/types'
import { useBlocksStore } from './blocks'
import { useBotStore } from './bot'
import { useChatStore } from './chat'
import { useDevicesStore } from './devices'
import { useDiscoveryStore } from './discovery'
import {
  useFavoritesStore,
  useFeedStore,
  useFollowingFeedStore,
  useMyPostsStore,
  usePostLikesStore,
} from './feed'
import { useFriendsStore } from './friends'
import { useLikesStore } from './likes'
import { useNotificationsStore } from './notifications'
import { useProfileStore } from './profile'
import { useStatsStore } from './stats'
import { useVisitsStore } from './visits'

export type SessionStatus = 'loading' | 'loggedOut' | 'loggedIn'

/**
 * 清掉所有**按账号隔离**的 Pinia store(issue 965)。
 *
 * Pinia 实例是模块级的,路由切到 `/login` 不会重建 —— 不清就会把上一个账号的
 * 资料 / 卡片 / 候选 / 筛选 / 撤销窗口 / 未读角标带进下一个账号。
 * 新增按账号隔离的 store 时,必须同时加到这里;`theme`(设备偏好)与
 * `presence`(公开信息)不在此列。
 *
 * `chat` 走它自己的 `close()`:除了清状态还要断开 IM 长连接、收掉重连与输入中定时器。
 */
function resetAccountStores(): void {
  void useChatStore().close().catch(() => {})
  useProfileStore().reset()
  useBotStore().reset()
  useDiscoveryStore().reset()
  useNotificationsStore().reset()
  useLikesStore().reset()
  useVisitsStore().reset()
  useFeedStore().reset()
  useMyPostsStore().reset()
  useFollowingFeedStore().reset()
  useFavoritesStore().reset()
  usePostLikesStore().reset()
  useFriendsStore().reset()
  useStatsStore().reset()
  useDevicesStore().reset()
  useBlocksStore().reset()
}

export const useSessionStore = defineStore('session', () => {
  const status = ref<SessionStatus>('loading')
  const userId = ref<number | null>(tokenStore.userId)
  const kicked = ref(false)
  /** 被顶下线遮罩的文案:按服务端给的 reason 出(issue 789),未知值回落通用文案。 */
  const kickedNotice = ref<KickNotice>(kickNotice(undefined))

  /**
   * 被顶号 / 刷新失败 / 主动退出:清凭证回登录态。kicked 只在被顶号时为 true。
   *
   * 顺带清掉草稿的**内存镜像**(报告 §S11):不清的话,下一个在这个浏览器登录的
   * 账号会在会话列表里看到上一个号的「[草稿] 」。磁盘上属于原账号的草稿保留,
   * 他重新登录还能接着写。
   *
   * 这是**唯一**的会话重置通道:按账号隔离的 Pinia store 也统一在这里清
   * (issue 965),换号 / 被顶号 / 会话过期都不会把旧账号数据带过去。
   */
  function resetSession(isKicked: boolean, reason?: KickReason): void {
    // 先清按账号隔离的 store(含 IM 的 close),再清凭证 —— 顺序与设置页原先
    // 「先登出 IM 再清本地会话」一致(issue 965)。
    resetAccountStores()
    tokenStore.clear()
    resetDrafts()
    userId.value = null
    status.value = 'loggedOut'
    if (isKicked) {
      kicked.value = true
      // 文案在这里定下来交给遮罩渲染:遮罩只是壳,不该自己写死「其他设备登录」
      kickedNotice.value = kickNotice(reason)
    }
  }

  // http 层只发事件,不反向依赖 store
  sessionEvents.onKickedOffline((reason) => resetSession(true, reason))
  sessionEvents.onSessionExpired(() => resetSession(false))

  /**
   * 校验 6 位 PIN 并登录。**返回 `isNewUser`** —— 新用户要先去 `/onboarding` 完善资料
   * (与 App 的 `login_page.dart` 一致:新号不完善资料就永远进不了别人的候选卡)。
   *
   * 这里**没有** `sendCode`:PIN 模式下 `POST /auth/sms/send` 既不发东西也不占重发间隔
   * (恒回 `{"status": "ok"}`,见 `docs/api/auth.md` 1.1),登录页不再调它(与 App 侧 issue 740 同口径);接口本身保留给运维排查。
   */
  async function verify(phone: string, code: string): Promise<{ isNewUser: boolean }> {
    const result = await authApi.verify(phone, code)
    tokenStore.access = result.access
    tokenStore.userId = result.userId
    userId.value = result.userId
    // 草稿按账号隔离(报告 §S11):登录成功就把草稿绑到这个人身上,顺带清一次旧格式键。
    // 绑在这里而不是「进会话才读」:会话列表一进来就要渲染「[草稿] 」前缀。
    bindDraftAccount(result.userId)
    status.value = 'loggedIn'
    return { isNewUser: result.isNewUser }
  }

  /**
   * 退出登录:先让服务端拉黑 refresh 并清 Cookie,再清本地内存。
   * 接口失败也要清本地,否则用户会卡在「退不出去」的状态。
   */
  async function logout(): Promise<void> {
    await authApi.logout().catch(() => {})
    resetSession(false)
  }

  /**
   * 注销成功后删除当前账号的本机动态草稿。接口失败时保留草稿并向上抛。
   * 清会话与跳转留在页面编排(与 onLogout 同一条路径:先断 IM 再清会话)。
   */
  async function deleteAccount(phone: string): Promise<void> {
    const owner = userId.value
    await usersApi.deleteAccount(phone)
    if (owner !== null) savePostDraft(owner, '')
    // 账号行已删,拉黑 refresh 必然失败;这里只为把 HttpOnly Cookie 清掉。
    await authApi.logout().catch(() => {})
  }

  /**
   * 恢复会话:内存里没有 access 时,请求拦截器会用 Cookie 换一个再重试,
   * 所以这里只需照常请求 `/users/me` —— 成功即已登录,失败即未登录。
   */
  async function restore(): Promise<void> {
    try {
      const { data } = await http.get('/users/me')
      tokenStore.userId = Number(data.user_id)
      userId.value = tokenStore.userId
      // 静默登录也是「登录」:草稿要按这个账号重读,否则列表上的「[草稿] 」
      // 要么缺席,要么还是上一个号的(报告 §S11)。
      bindDraftAccount(tokenStore.userId)
      status.value = 'loggedIn'
    } catch {
      // 拦截器已按 401 / 40101 分支清理过凭证;这里只兜底成未登录态
      status.value = 'loggedOut'
    }
  }

  function acknowledgeKicked(): void {
    kicked.value = false
  }

  return {
    status,
    userId,
    kicked,
    kickedNotice,
    verify,
    deleteAccount,
    logout,
    restore,
    acknowledgeKicked,
  }
})
