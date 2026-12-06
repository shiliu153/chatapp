import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import * as botsApi from '@/api/bots'
import { parseApiError } from '@/api/error'
import type { BotMemory, BotRecommended } from '@/api/types'

/**
 * 感情 bot 的 store:发现页卡片 + 绑定态 + 记忆列表(P2 / T14)。
 *
 * 三条硬口径(issue 591 / page spec 2026-12-06 §3.3 / §4.2):
 *
 * 1. **「换一个」只换推荐、不建绑定**:它把当前 `persona_slug` 累进 `skip` 再拉一次
 *    `/bots/recommended`,绑定只发生在用户点卡片或「开始聊天」时;
 * 2. **`skip` 到 32 个就停**(后端 `BIND_SKIP_MAX`),`skipBlocked` 供按钮禁用;
 * 3. **`40303` = 原型池为空 → 整行不渲染**(`cardHidden`),不是错误态 ——
 *    「没种原型」是运营没跑 `bot_seed`,弹一整块红色错误只会让用户以为坏了。
 *
 * 页面只碰这个 store,不直接调 `http`(既有纪律);401 一律由 `api/http.ts` 的刷新通道处理。
 */

/** 记忆开关在「还没读回来」时是 `null`,不是 `false` —— 别把「不知道」渲染成「关着」。 */
const UNKNOWN_SWITCH = null

export const useBotStore = defineStore('bot', () => {
  // ---------- 发现页卡片(page spec §3) ----------
  const card = ref<BotRecommended | null>(null)
  const cardLoading = ref(false)
  const cardError = ref('')
  /** 后端 40303(一个可用原型都没有):整行不渲染 */
  const cardHidden = ref(false)
  /** 已经拉过一次(成功或空都算):`ensureCard()` 靠它避免每次进页面都重拉 */
  const cardLoaded = ref(false)
  /** 「换一个」累积的已看原型代号,最多 `BOT_SKIP_MAX` 个 */
  const skip = ref<string[]>([])
  /** 「换一个」请求在飞(与 bind 分开:两者的禁用理由不同) */
  const skipping = ref(false)
  /** `POST /bots/bind` 在飞 */
  const binding = ref(false)

  // ---------- 记忆开关与记忆列表(page spec §4) ----------
  const memoryEnabled = ref<boolean | null>(UNKNOWN_SWITCH)
  const memorySaving = ref(false)
  const memories = ref<BotMemory[]>([])
  const nextCursor = ref<string | null>(null)
  const memoriesLoading = ref(false)
  const memoriesLoadingMore = ref(false)
  const memoriesError = ref('')
  /** 40304:当前没有绑定(直接开链接 / 刚结束会话)—— 页面给「先去认识 Ta」那一套文案 */
  const notBound = ref(false)
  /** 正在删除的那一条(行右侧换转圈、行不可点) */
  const busyMemoryId = ref<string | null>(null)
  const clearing = ref(false)

  // ---------- 派生 ----------
  /** 已绑定 */
  const bound = computed(() => card.value?.bound === true)
  /** 已绑定的那个 bot 的账号 id(IM 会话对端是 `u<id>`) */
  const botUserId = computed(() =>
    card.value?.bound ? (card.value.instance?.user_id ?? null) : null,
  )
  /** 未绑定的推荐预览 */
  const preview = computed(() => (card.value?.bound === false ? card.value.preview ?? null : null))
  /** 已绑定的实例 */
  const instance = computed(() => (card.value?.bound ? card.value.instance ?? null : null))
  /** 「换一个」已攒满:按钮禁用(后端只认前 32 个) */
  const skipBlocked = computed(() => skip.value.length >= botsApi.BOT_SKIP_MAX)
  /** 卡片上显示的那张脸(未绑定用预览、已绑定用实例) */
  const face = computed(() => preview.value ?? instance.value ?? null)
  /** 还有下一页记忆 */
  const hasMoreMemories = computed(() => nextCursor.value !== null)

  /** 把响应落进卡片状态。`40303` 之外的失败不在这里处理(调用方决定是卡片内错误还是 Toast)。 */
  function applyCard(next: BotRecommended): void {
    card.value = next
    cardHidden.value = false
    cardError.value = ''
    cardLoaded.value = true
  }

  /**
   * 拉发现页卡片。
   *
   * 参数说明:
   *   force: `true` 时忽略「已经拉过」,强制重拉(错误态的「重试」用)。
   *
   * 返回参数:
   *   无(结果写进 `card` / `cardHidden` / `cardError`)。
   *
   * 使用示例:
   *   `await bot.loadCard()`(发现页挂载);`await bot.loadCard(true)`(重试)
   *
   * 备注信息:
   *   失败**不抛**:卡片是发现页顶部的一行加餐,它挂了不该让整页错误态。
   *   `40303` 单独记成 `cardHidden`(整行不渲染),其余错误落 `cardError`(卡片位置一行红字 + 重试)。
   */
  async function loadCard(force = false): Promise<void> {
    if (cardLoading.value) return
    if (cardLoaded.value && !force) return
    cardLoading.value = true
    cardError.value = ''
    try {
      applyCard(await botsApi.fetchRecommended(skip.value))
    } catch (e) {
      const error = parseApiError(e)
      card.value = null
      cardLoaded.value = true
      if (error.code === 40303) {
        cardHidden.value = true
      } else {
        cardHidden.value = false
        cardError.value = error.message
      }
    } finally {
      cardLoading.value = false
    }
  }

  /**
   * 会话内只拉一次的入口:发现页卡片、聊天页「更多」菜单、设置页都靠它判断「这是不是 bot」。
   *
   * 参数说明:无。
   *
   * 返回参数:无。
   *
   * 使用示例:`await bot.ensureCard()`(见 `DiscoveryPage` / `ChatPage` / `SettingsPage`)
   *
   * 备注信息:
   *   并发安全由 `loadCard` 的 `cardLoading` 早退保证;失败同样静默(入口按「不是 bot」处理)。
   */
  async function ensureCard(): Promise<void> {
    if (cardLoaded.value) return
    await loadCard()
  }

  /**
   * 「换一个」:把当前原型代号累进 `skip` 再拉一次推荐,**不建绑定**。
   *
   * 参数说明:无。
   *
   * 返回参数:无。
   *
   * 使用示例:`await bot.shuffle()`(见 `BotCard.vue`)
   *
   * 备注信息:
   *   失败**抛出**给调用方弹 Toast:这时旧卡片还在,换成卡片内错误态会把「还能用的一行」
   *   变成一行红字;而且用户看到的仍是刚才那个推荐,文案落在 Toast 上才不误导。
   *   `skip` 到 32 个后直接不发请求(按钮此时已禁用,这里是第二道闸)。
   */
  async function shuffle(): Promise<void> {
    const current = preview.value?.persona_slug
    if (!current || skipping.value || skipBlocked.value || bound.value) return
    const next = [...skip.value.filter((slug) => slug !== current), current].slice(
      0,
      botsApi.BOT_SKIP_MAX,
    )
    skipping.value = true
    try {
      const result = await botsApi.fetchRecommended(next)
      skip.value = next
      applyCard(result)
    } finally {
      skipping.value = false
    }
  }

  /**
   * 点卡片 / 「开始聊天」:未绑定 → `POST /bots/bind`,已绑定 → 直接给会话对端。
   *
   * 参数说明:无。
   *
   * 返回参数:
   *   bot 的账号 id(调用方据此跳 `/chat/u<id>`)。
   *
   * 使用示例:
   *   `const userId = await bot.startChat(); router.push({name:'chat', params:{peerId:`u${userId}`}})`
   *
   * 备注信息:
   *   503(IM 不可用)时后端已整笔回滚,这里把错误原样抛给页面 —— 页面只弹 Toast、卡片不动
   *   (page spec §3.3)。成功后卡片就地切成「已绑定」,不用再拉一次。
   */
  async function startChat(): Promise<number> {
    const boundId = botUserId.value
    if (boundId !== null) return boundId
    const slug = preview.value?.persona_slug
    if (!slug) throw new Error('推荐还没加载好')
    binding.value = true
    try {
      const result = await botsApi.bindBot(slug)
      applyCard({
        bound: true,
        instance: {
          user_id: result.user_id,
          name: result.name,
          city: result.city,
          occupation: result.occupation,
          avatar_url: result.avatar_url,
          session_id: result.session_id,
        },
      })
      return result.user_id
    } finally {
      binding.value = false
    }
  }

  /**
   * 结束当前会话(`DELETE /bots/bind`,可同时清记忆)。
   *
   * 参数说明:
   *   purge: `true` = 同时清空 Ta 的记忆(设置页勾选项 → `?purge=1`)。
   *
   * 返回参数:无。
   *
   * 使用示例:`await bot.endBinding({purge: true})`
   *
   * 备注信息:
   *   成功后把绑定态与记忆列表一起清掉:再进记忆页时 `40304` 会给出「先去认识 Ta」的空态,
   *   而不是残留上一个 bot 的记忆。
   */
  async function endBinding(options: { purge?: boolean } = {}): Promise<void> {
    await botsApi.endBinding(options)
    card.value = { bound: false }
    cardLoaded.value = false
    skip.value = []
    memories.value = []
    nextCursor.value = null
    memoryEnabled.value = UNKNOWN_SWITCH
  }

  /**
   * 读两个开关的当前值(记忆页首屏)。
   *
   * 参数说明:无。
   *
   * 返回参数:无(结果写进 `memoryEnabled`)。
   *
   * 使用示例:`await bot.loadBindingState()`
   *
   * 备注信息:
   *   后端**没有** `GET /bots/binding`,而 PATCH 的两个字段都可选、响应就是「当前两个开关」,
   *   所以这里发一个空 body 的 PATCH —— 不改任何值,只把真值读回来。若不这么做,开关首屏只能
   *   假定「开着」,用户上次关过的话会看到与实际相反的开关。后端补 GET 之后换掉这一行。
   */
  async function loadBindingState(): Promise<void> {
    try {
      const state = await botsApi.patchBinding({})
      memoryEnabled.value = state.memory_enabled
    } catch (e) {
      const error = parseApiError(e)
      if (error.code === 40304) {
        notBound.value = true
        memoryEnabled.value = UNKNOWN_SWITCH
        return
      }
      throw e
    }
  }

  /**
   * 记忆开关:先乐观切态,失败回滚并把错误抛给页面。
   *
   * 参数说明:
   *   next: 打开 / 关闭。
   *
   * 返回参数:无。
   *
   * 使用示例:`await bot.setMemoryEnabled(false)`
   *
   * 备注信息:
   *   关掉只是**不再产生新记忆**,已有记忆保留、列表照样能看能删(page spec §4.1 第 1 条),
   *   所以这里既不重拉列表也不清空。
   */
  async function setMemoryEnabled(next: boolean): Promise<void> {
    const previous = memoryEnabled.value
    memoryEnabled.value = next
    memorySaving.value = true
    try {
      const state = await botsApi.patchBinding({ memory_enabled: next })
      memoryEnabled.value = state.memory_enabled
    } catch (e) {
      memoryEnabled.value = previous
      throw e
    } finally {
      memorySaving.value = false
    }
  }

  /**
   * 拉记忆列表(首屏 / 重试)。
   *
   * 参数说明:
   *   reset: `true` 时先清空再拉第一页(首屏与重试用)。
   *
   * 返回参数:无。
   *
   * 使用示例:`await bot.loadMemories(true)`
   *
   * 备注信息:
   *   错误落 `memoriesError`(**不抛**):记忆页自己就是一张「卡片内错误态 + 重试」;
   *   `40304` 单独记成 `notBound`,页面给的是空态文案而不是错误。
   */
  async function loadMemories(reset = false): Promise<void> {
    if (reset) {
      memories.value = []
      nextCursor.value = null
    }
    memoriesError.value = ''
    notBound.value = false
    memoriesLoading.value = true
    try {
      const page = await botsApi.fetchMemories(botsApi.BOT_MEMORY_PAGE_SIZE, null)
      memories.value = page.items
      nextCursor.value = page.next_cursor
    } catch (e) {
      const error = parseApiError(e)
      if (error.code === 40304) {
        notBound.value = true
      } else {
        memoriesError.value = '记忆暂时读不到'
      }
    } finally {
      memoriesLoading.value = false
    }
  }

  /**
   * 加载更多(游标分页,不做无限滚动)。
   *
   * 参数说明:无。
   *
   * 返回参数:无。
   *
   * 使用示例:`await bot.loadMoreMemories()`(底部「加载更多」按钮)
   *
   * 备注信息:
   *   追加而不是替换;失败只落 `memoriesError`,已加载的行**保留**(翻页失败不该清空已看到的内容)。
   */
  async function loadMoreMemories(): Promise<void> {
    const cursor = nextCursor.value
    if (!cursor || memoriesLoadingMore.value) return
    memoriesLoadingMore.value = true
    memoriesError.value = ''
    try {
      const page = await botsApi.fetchMemories(botsApi.BOT_MEMORY_PAGE_SIZE, cursor)
      memories.value = [...memories.value, ...page.items]
      nextCursor.value = page.next_cursor
    } catch {
      memoriesError.value = '记忆暂时读不到'
    } finally {
      memoriesLoadingMore.value = false
    }
  }

  /**
   * 删一条记忆:成功后该行从列表消失(page spec §4.2 要求行淡出,**不弹 Toast** —— 列表本身就是反馈)。
   *
   * 参数说明:
   *   id: 记忆 id(UUID 字符串,原样回传)。
   *
   * 返回参数:无。
   *
   * 使用示例:`await bot.removeMemory(item.id)`
   *
   * 备注信息:
   *   失败把错误抛给页面(行还在,页面就地提示);`busyMemoryId` 由 `finally` 清掉,
   *   所以行上的转圈不会因为异常留下来。
   */
  async function removeMemory(id: string): Promise<void> {
    busyMemoryId.value = id
    try {
      await botsApi.deleteMemory(id)
      memories.value = memories.value.filter((item) => item.id !== id)
    } finally {
      busyMemoryId.value = null
    }
  }

  /**
   * 清空全部记忆:成功后列表切空态(page spec §4.2),并清掉游标。
   *
   * 参数说明:无。
   *
   * 返回参数:无。
   *
   * 使用示例:`await bot.clearAllMemories()`
   *
   * 备注信息:
   *   失败抛出(页面在 Dialog 里给错误文案,不关弹窗),列表保持原样。
   */
  async function clearAllMemories(): Promise<void> {
    clearing.value = true
    try {
      await botsApi.clearMemories()
      memories.value = []
      nextCursor.value = null
    } finally {
      clearing.value = false
    }
  }

  return {
    // 卡片
    card,
    cardLoading,
    cardError,
    cardHidden,
    cardLoaded,
    skip,
    skipping,
    binding,
    bound,
    botUserId,
    preview,
    instance,
    face,
    skipBlocked,
    loadCard,
    ensureCard,
    shuffle,
    startChat,
    endBinding,
    // 记忆
    memoryEnabled,
    memorySaving,
    memories,
    nextCursor,
    memoriesLoading,
    memoriesLoadingMore,
    memoriesError,
    notBound,
    busyMemoryId,
    clearing,
    hasMoreMemories,
    loadBindingState,
    setMemoryEnabled,
    loadMemories,
    loadMoreMemories,
    removeMemory,
    clearAllMemories,
  }
})
