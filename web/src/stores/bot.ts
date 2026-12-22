import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import * as botsApi from '@/api/bots'
import { parseApiError } from '@/api/error'
import type { BotMemory, BotRecommended, BotTurnItem } from '@/api/types'

/**
 * 感情 bot 的 store:发现页卡片 + 绑定态 + 记忆列表(P2 / T14)+ 质量反馈映射(issue 616)。
 *
 * 三条硬口径(issue 591 / page spec 2026-12-06 §3.3 / §4.2):
 *
 * 1. **「换一个」只换推荐、不建绑定**:它把当前 `persona_slug` 累进 `skip` 再拉一次
 *    `/bots/recommended`,绑定只发生在用户点卡片或「开始聊天」时;
 * 2. **`skip` 到 32 个就停**(后端 `BIND_SKIP_MAX`),`skipBlocked` 供按钮禁用;
 * 3. **`40303` = 原型池为空 → 整行不渲染**(`cardHidden`),不是错误态 ——
 *    「没种原型」是运营没跑 `bot_seed`,弹一整块红色错误只会让用户以为坏了。
 *
 * 质量反馈(issue 616)多一条:轮次映射拉不到时**静默降级**(评价入口整片不出现),
 * 因为评价是锦上添花,不能让聊天页为它报错。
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

  // ---------- 质量反馈(issue 616:点赞 / 点踩) ----------
  /**
   * `bot_msg_id → 轮次` 的映射。**映射里没有的 bot 消息就不渲染评价入口** ——
   * 拿不到 `turn_id` 时宁可不给入口,也绝不猜 id(猜出来的 id 要么 404、要么评到别人那轮上)。
   */
  const turns = ref<Record<string, BotTurnItem>>({})
  const turnsLoading = ref(false)
  /** 已经拉到过一页(只有成功才置位):失败保持 `false`,下次进会话还能再试一次 */
  const turnsLoaded = ref(false)
  /** 正在提交评价的那条消息 id(按钮转圈 + 防重复点) */
  const ratingMsgId = ref<string | null>(null)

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
    // 换了一段会话,上一段的轮次映射必须作废(否则新 bot 的消息 id 可能撞上旧映射)
    turns.value = {}
    turnsLoaded.value = false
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
   *   走只读的 `GET /bots/binding`(纯读:不写库、不排任务)。没有绑定时后端回 403 + `40304`,
   *   这里按记忆页既有的未绑定分支处理(`notBound = true`),**不弹错误**;其它失败原样上抛,
   *   页面把它降级成「开关留在未知」(`null`,按关渲染)而不是整页错误。
   */
  async function loadBindingState(): Promise<void> {
    try {
      const state = await botsApi.getBinding()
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

  // ---------- 质量反馈(issue 616:点赞 / 点踩) ----------

  /**
   * 这条消息对应哪一轮(`null` = 拿不到 turn id → 不渲染评价入口)。
   *
   * 参数说明:
   *   msgId: IM 消息 id(`ChatMessage.msgId`,字符串)。
   *
   * 返回参数:
   *   映射里的 `{turn_id, bot_msg_id, rating, status}`;不在映射里就是 `null`。
   *
   * 使用示例:
   *   `const turn = bot.turnFor(message.msgId)`(见 `ChatPage` 的 `feedbackFor`)
   *
   * 备注信息:
   *   **只认映射,不做任何推断**:不按「第几条消息」「时间戳最接近」去猜 —— 评错轮次比
   *   没有入口更糟(用户以为在评价 A,数据落到 B 上)。
   */
  function turnFor(msgId: string): BotTurnItem | null {
    return turns.value[msgId] ?? null
  }

  /**
   * 拉一页可评价的轮次,建 `bot_msg_id → 轮次` 的映射(进 bot 会话时调一次)。
   *
   * 参数说明:无。
   *
   * 返回参数:无。
   *
   * 使用示例:`void bot.loadTurns()`(见 `ChatPage` 的 `watch(botPeer)` )
   *
   * 备注信息:
   *   **失败静默降级**:评价是锦上添花,拉不到就整片不渲染入口,绝不让聊天页弹错误或进
   *   错误态。所以这里 `catch` 掉、不置 `turnsLoaded`(下次进会话还会再试一次),也不写
   *   任何 `turnsError` —— 页面没有任何地方需要知道「为什么没有评价按钮」。
   *   只拉一页:能评价的是最近几轮,更早的轮次拿不到 id 就不给入口。
   */
  async function loadTurns(): Promise<void> {
    if (turnsLoaded.value || turnsLoading.value) return
    turnsLoading.value = true
    try {
      const page = await botsApi.fetchTurns()
      const next: Record<string, BotTurnItem> = {}
      for (const item of page.items) next[String(item.bot_msg_id)] = item
      turns.value = next
      turnsLoaded.value = true
    } catch {
      // 静默降级(见备注):不抛、不提示,入口自然不出现
    } finally {
      turnsLoading.value = false
    }
  }

  /**
   * 对某一轮提交评价(点赞 / 点踩,可带一句原因)。
   *
   * 参数说明:
   *   msgId: 这条 bot 消息的 IM 消息 id(映射的键)。
   *   rating: `'up'` 有用 / `'down'` 没用。
   *   reason: 可选原因(≤200 字),通常只在点踩时写。
   *
   * 返回参数:无(成功后把映射里那条的 `rating` 换成**响应回的值**)。
   *
   * 使用示例:`await bot.rateTurn('900124', 'down', '答非所问')`
   *
   * 备注信息:
   *   1. 后端是**覆盖语义**(幂等键 `(turn, user)`),所以「再点一次」就是再发一次同样的
   *      请求、只改 `rating`,不需要先查旧值;
   *   2. 成功后用**响应里的 `rating`** 更新映射,而不是只改按钮的本地状态 —— 否则下次拉
   *      一页时映射与界面会打架;
   *   3. 失败**原样抛出**,由页面翻成用户看得懂的一句 Toast(422「这条还不能评价」/
   *      404「找不到这一轮」/ 网络错误可重试)。**不许静默**。
   */
  async function rateTurn(msgId: string, rating: 'up' | 'down', reason = ''): Promise<void> {
    const item = turns.value[msgId]
    if (!item || ratingMsgId.value) return
    ratingMsgId.value = msgId
    try {
      const text = reason.trim()
      const result = await botsApi.postFeedback({
        turn_id: item.turn_id,
        rating,
        ...(text ? { reason: text } : {}),
      })
      const stored = result.rating === 'down' ? 'down' : 'up'
      turns.value = { ...turns.value, [msgId]: { ...item, rating: stored } }
    } finally {
      ratingMsgId.value = null
    }
  }

  /**
   * 换号 / 退出登录 / 被顶号时清空账号态(issue 965)。
   *
   * `cardLoaded` 必须一并归零:残留为 true 会让 `loadCard()` / `ensureCard()` 直接
   * return,新账号看到的仍是上一个账号的卡片、绑定态、记忆与轮次映射。
   */
  function reset(): void {
    card.value = null
    cardLoading.value = false
    cardError.value = ''
    cardHidden.value = false
    cardLoaded.value = false
    skip.value = []
    skipping.value = false
    binding.value = false
    memoryEnabled.value = UNKNOWN_SWITCH
    memorySaving.value = false
    memories.value = []
    nextCursor.value = null
    memoriesLoading.value = false
    memoriesLoadingMore.value = false
    memoriesError.value = ''
    notBound.value = false
    busyMemoryId.value = null
    clearing.value = false
    turns.value = {}
    turnsLoading.value = false
    turnsLoaded.value = false
    ratingMsgId.value = null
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
    // 质量反馈
    turns,
    turnsLoading,
    turnsLoaded,
    ratingMsgId,
    turnFor,
    loadTurns,
    rateTurn,
    reset,
  }
})
