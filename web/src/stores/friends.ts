import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import * as discoveryApi from '@/api/discovery'
import { parseApiError } from '@/api/error'
import type { FriendRequestEntry } from '@/api/types'
import {
  FRIEND_COOLDOWN_FALLBACK_SECONDS,
  friendErrorMessage,
} from '@/features/friends/errors'

/** 每页条数(discovery.md §3.14 默认 20,上限 100)。 */
const PAGE_SIZE = 20

/**
 * 好友申请收件箱(W1 / 计划 Task 17,契约 discovery.md §3.14–§3.17)。
 *
 * 页面只碰这个 store:方向(`in` / `out`)与状态(`pending` / `all`)是**同一份查询**,
 * 换方向 / 换状态就重拉第一页 —— 不在页面里拼参数,也不让两段列表各存一份游标。
 *
 * 两条业务口径:
 * - **处理完就刷新**:同意 / 拒绝 / 撤回成功后重拉当前列表,避免「点了没反应」;
 * - **429 有冷却**:服务端 `Retry-After` 秒数落进 `cooldownUntil`,页面据此倒计时并禁用按钮
 *   (连点不会把额度刷光,也不会连发一串必然失败的请求)。
 */
export const useFriendsStore = defineStore('friends', () => {
  const direction = ref<discoveryApi.FriendRequestDirection>('in')
  const status = ref<discoveryApi.FriendRequestStatus>('pending')

  const items = ref<FriendRequestEntry[]>([])
  const count = ref(0)
  const cursor = ref<string | null>(null)
  const loading = ref(false)
  const loadingMore = ref(false)
  // 切换列表时作废上一轮首页和翻页请求,防止晚到的响应覆盖新列表。
  let listVersion = 0
  /** 正在处理的那条申请的 id:按钮 loading / 禁用用它 */
  const busyId = ref<number | null>(null)
  const error = ref('')

  /** 冷却截止时刻(毫秒)与一个秒级「现在」,两者相减就是剩余秒数 */
  const cooldownUntil = ref(0)
  const nowMs = ref(Date.now())
  let ticker: ReturnType<typeof setInterval> | undefined

  /** 429 之后还剩几秒可再操作(0 = 没在冷却) */
  const cooldownLeft = computed(() =>
    Math.max(0, Math.ceil((cooldownUntil.value - nowMs.value) / 1000)),
  )

  /** 首页之后再翻页用的判据(游标 + 已拉条数,不用自己数页) */
  const hasMore = computed(() => cursor.value !== null)

  function stopTicker(): void {
    if (ticker) clearInterval(ticker)
    ticker = undefined
  }

  /** 起一段冷却:倒计时到 0 自动停表(不常驻 interval)。 */
  function startCooldown(seconds: number): void {
    cooldownUntil.value = Date.now() + seconds * 1000
    nowMs.value = Date.now()
    stopTicker()
    ticker = setInterval(() => {
      nowMs.value = Date.now()
      if (cooldownLeft.value <= 0) stopTicker()
    }, 1000)
  }

  /** 统一错误出口:业务码 → 文案,429 顺手起冷却。 */
  function fail(e: unknown): void {
    const apiError = parseApiError(e)
    error.value = friendErrorMessage(apiError)
    if (apiError.isThrottled) {
      startCooldown(apiError.retryAfter ?? FRIEND_COOLDOWN_FALLBACK_SECONDS)
    }
  }

  /**
   * 拉第一页(或 `more=true` 时按游标翻下一页)。
   *
   * 参数说明:
   *   more: `true` = 加载更多(追加);缺省 = 重拉第一页(替换)。
   *
   * 返回参数:
   *   无;结果落在 `items` / `count` / `cursor`,失败落在 `error`。
   */
  async function load(more = false): Promise<void> {
    if (more && (!cursor.value || loadingMore.value)) return
    if (!more && loading.value) return
    const version = listVersion
    if (more) loadingMore.value = true
    else loading.value = true
    error.value = ''
    try {
      const page = await discoveryApi.fetchFriendRequests(
        direction.value,
        status.value,
        PAGE_SIZE,
        more ? cursor.value : null,
      )
      if (version !== listVersion) return
      items.value = more ? [...items.value, ...page.results] : page.results
      count.value = page.count
      cursor.value = page.next_cursor
    } catch (e) {
      if (version === listVersion) fail(e)
    } finally {
      if (version === listVersion) {
        loading.value = false
        loadingMore.value = false
      }
    }
  }

  function resetList(): void {
    listVersion++
    loading.value = false
    loadingMore.value = false
    error.value = ''
    items.value = []
    cursor.value = null
    count.value = 0
  }

  /** 通知入口固定看收到的待处理申请。由申请页挂载时统一拉取第一页。 */
  function prepareInbox(): void {
    direction.value = 'in'
    status.value = 'pending'
    resetList()
  }

  /** 换方向(收到的 / 发出的):清空当前列表再拉第一页。 */
  async function setDirection(next: discoveryApi.FriendRequestDirection): Promise<void> {
    if (direction.value === next) return
    direction.value = next
    resetList()
    await load()
  }

  /** 换状态(待处理 / 全部):同上。 */
  async function setStatus(next: discoveryApi.FriendRequestStatus): Promise<void> {
    if (status.value === next) return
    status.value = next
    resetList()
    await load()
  }

  /** 从列表里摘掉一条(处理成功后本地即时生效,重拉只是对齐服务端)。 */
  function drop(id: number): void {
    const before = items.value.length
    items.value = items.value.filter((item) => item.id !== id)
    if (items.value.length < before) count.value = Math.max(0, count.value - 1)
  }

  /**
   * 同意一条申请(§3.15)。
   *
   * 返回参数:
   *   成功时返回已 `accepted` 的申请体(页面拿 `from_user.user_id` 跳聊天);
   *   失败返回 `null` 并把文案写进 `error`。
   */
  async function accept(id: number): Promise<FriendRequestEntry | null> {
    if (busyId.value !== null) return null
    busyId.value = id
    error.value = ''
    try {
      const entry = await discoveryApi.acceptFriendRequest(id)
      drop(id)
      await load()
      return entry
    } catch (e) {
      fail(e)
      return null
    } finally {
      busyId.value = null
    }
  }

  /** 拒绝一条申请(§3.16):只改状态,不通知申请人。 */
  async function reject(id: number): Promise<boolean> {
    if (busyId.value !== null) return false
    busyId.value = id
    error.value = ''
    try {
      await discoveryApi.rejectFriendRequest(id)
      drop(id)
      await load()
      return true
    } catch (e) {
      fail(e)
      return false
    } finally {
      busyId.value = null
    }
  }

  /** 撤回自己发出的申请(§3.17):只改状态,不触发对方冷却。 */
  async function cancel(id: number): Promise<boolean> {
    if (busyId.value !== null) return false
    busyId.value = id
    error.value = ''
    try {
      await discoveryApi.cancelFriendRequest(id)
      drop(id)
      await load()
      return true
    } catch (e) {
      fail(e)
      return false
    } finally {
      busyId.value = null
    }
  }

  /**
   * 换号 / 退出登录 / 被顶号时清空账号态(issue 965)。
   *
   * 方向 / 状态也回到默认(`in` / `pending`):它们是同一个查询的筛选条件,
   * 留着上一个账号的选择会让新账号先看到错的那一页;冷却倒计时也一并收掉。
   */
  function reset(): void {
    stopTicker()
    direction.value = 'in'
    status.value = 'pending'
    resetList()
    busyId.value = null
    cooldownUntil.value = 0
    nowMs.value = Date.now()
  }

  return {
    direction,
    status,
    items,
    count,
    cursor,
    loading,
    loadingMore,
    busyId,
    error,
    cooldownLeft,
    hasMore,
    load,
    prepareInbox,
    setDirection,
    setStatus,
    accept,
    reject,
    cancel,
    reset,
  }
})
