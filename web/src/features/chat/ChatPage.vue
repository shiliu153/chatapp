<script setup lang="ts">
/**
 * 聊天页(会话详情)—— 业务逻辑零改动,W-5.4b 只换视觉与组件。
 *
 * Ember 口径(W-5.4 page spec §3.4 / §4 / §5):
 * - 顶栏 56:`arrow-left` 返回(22)+ `EmberAvatar` 40 + 对方名 `subtitle` 17/w600 +
 *   「对方正在输入…」`caption` 13 `text.tertiary`;底 `surface.page`,**滚动后才补下边线**;
 * - 时间条 `micro` / `text.tertiary` 居中、上下 12(插入规则仍归 `time.ts`);
 * - 气泡走共用的 `.ember-bubble`(自己 `brand.default` + `brand.on`、对方 `surface.card`);
 * - 输入栏:`EmberTextarea`(自动增高 1→4 行)+ 表情 / 语音 / 图片三个图标入口 + 发送主按钮;
 * - 引用条 `surface.sunken` + 左侧 2px `brand.default` 竖线;解除配对提示取 `status.warning`;
 * - 批量选择条 `surface.card` +「已选 N 条」+ 删除(危险)/ 取消(文字);
 * - bot 回复下方一对评价钮(issue 616;`BotFeedbackBar`):**只在 bot 会话里、且这一条拿得到
 *   `turn_id`** 时渲染 —— 真人会话一个像素都不变,拿不到 id 就不显示入口(绝不猜)。
 *
 * **没有动**的是:`stores/chat`、IM 客户端与 WS 帧、草稿(localStorage 防抖)、引用快照、
 * 批量删除的 50 条上限、语音录制状态机、已读回执(`read_seq` / `peer_read_seq`)的判定口径。
 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberTextarea from '@/components/ember/EmberTextarea.vue'
import { PhArrowLeft, PhDotsThree, PhImage, PhMicrophone, PhPhone, PhSmiley } from '@phosphor-icons/vue'
import { useBotStore } from '@/stores/bot'
import { useChatStore } from '@/stores/chat'
import { useCallStore } from '@/call/callStore'
import { CALL_TEXT } from '@/call/types'
import { useDiscoveryStore } from '@/stores/discovery'
import { parseApiError } from '@/api/error'
import ChatMoreMenu from './ChatMoreMenu.vue'
import BotFeedbackBar from './BotFeedbackBar.vue'
import BotFeedbackReasonDialog from './BotFeedbackReasonDialog.vue'
import DeleteMessagesDialog from './DeleteMessagesDialog.vue'
import EmojiPanel from './EmojiPanel.vue'
import ImageViewer from './ImageViewer.vue'
import MessageBubble from './MessageBubble.vue'
import MessageMenu from './MessageMenu.vue'
import UnmatchDialog from './UnmatchDialog.vue'
import EndBindingDialog from '@/features/bot/EndBindingDialog.vue'
import { chatTitleOf } from './conversation'
import { clearDraft, draftEpoch, readDraft, saveDraft } from './draft'
import { composerPlaceholder, isSendKey, loadSendKeyMode } from './send-key'
import { canQuote, quoteSummaryOf } from './quote'
import { canSelectMessage } from './select'
import { formatTime, shouldShowTime } from './time'
import { ChatMessageKind } from '@/im/types'
import type { ChatMessage } from '@/im/types'
import type { BotTurnItem } from '@/api/types'
import { canRecordVoice } from '@/im/self/voice'
import EmberToast from '@/components/ember/EmberToast.vue'
import { useToast } from '@/composables/useToast'
import VoiceRecordBar from './VoiceRecordBar.vue'
import { VOICE_TEXT, useVoiceRecorder } from './useVoiceRecorder'

const props = defineProps<{ peerId: string }>()

const store = useChatStore()
const discovery = useDiscoveryStore()
/**
 * bot store 只用来回答一个问题:「对面这位是不是感情 bot?」—— 是的话「更多」菜单里多一行
 * 「Ta 的记忆」(P2 / T14,page spec 2026-12-06 §5)。`ensureCard()` 会话内只拉一次
 * (发现页进过来时已经有缓存),失败按「不是 bot」处理,不弹任何东西。
 */
const bot = useBotStore()
/** 全局语音通话:输入只读 supported/触发 startCall,通话 UI 由根级 CallOverlay 负责。 */
const call = useCallStore()
const router = useRouter()
const route = useRoute()
/** 搜索命中带过来的定位目标(见 SearchPage) */
const focusId = typeof route.query.focus === 'string' ? route.query.focus : ''
const hitId = ref('')
let highlightTimer: ReturnType<typeof setTimeout> | undefined
/** 定位过程中禁止「自动滚到底」,否则刚滚到的位置会被拉回最新一条 */
let focusing = false
// 能力位取 store(连上之后才有真值);直接读 getImClient().capabilities 会永远是兜底 false
const imageEnabled = computed(() => store.capabilities.image)
/** 语音入口:后端能力 + 浏览器能录音(需 HTTPS 或 localhost) */
const voiceEnabled = computed(() => store.capabilities.voice && canRecordVoice())
/** 已读回执:实现支持才显示 */
const readReceiptEnabled = computed(() => store.capabilities.readReceipt)
/**
 * 这条我方消息是否已被对端读过:`seq <= 对端已读位置`。
 *
 * `seq = 0` 是本地乐观消息(还没拿到服务端序号),不能算已读。
 */
function isReadByPeer(message: ChatMessage): boolean {
  return message.seq > 0 && message.seq <= (store.peerReadSeq[props.peerId] ?? 0)
}
const draft = ref(readDraft(props.peerId))
const sending = ref(false)
const scroller = ref<HTMLElement | null>(null)
const picker = ref<HTMLInputElement | null>(null)
const viewer = ref<{ urls: string[]; index: number } | null>(null)
const menu = ref<{ message: ChatMessage; x: number; y: number } | null>(null)
const showEmoji = ref(false)
const moreOpen = ref(false)
const unmatchOpen = ref(false)
/** bot 会话的「结束这段会话」(P2 / T14):与真人的「解除配对」是两套解绑,互不共用 */
const endBotOpen = ref(false)
const endBotBusy = ref(false)
const endBotError = ref('')
const unmatching = ref(false)
const unmatchError = ref('')
/** 消息区是否已向上滚过:顶栏「滚动后才补下边线」(§3.4) */
const headScrolled = ref(false)

// --- bot 回复的质量反馈(issue 616:点赞 / 点踩) ---
/** 点踩的原因弹层:存的是「哪一条消息」,关闭即置 null */
const feedbackTarget = ref<string | null>(null)
/** 评价提交在飞(按钮 aria-disabled + 弹层按钮 loading) */
const feedbackBusy = ref(false)
/** 弹层内的错误文案(失败不关框,用户能重试或取消) */
const feedbackError = ref('')

// --- 多选删除(批次 T) ---
/** 多选模式开关:顶栏换成「已选 N 条」+「取消」,点气泡本体 = 切换勾选 */
const selecting = ref(false)
/** 已勾选的消息 id;每次替换成**新 Set**,让模板与 computed 的依赖稳定触发 */
const selected = ref<Set<string>>(new Set())
/** 删除确认框与进行中标志(失败时不关框里的选中,只关框 + toast) */
const bulkDeleteOpen = ref(false)
const bulkDeleting = ref(false)
/** 一次最多删 50 条:服务端上限就是这个数(`docs/ops/imserver.md` §21.6),超了直接 42201 */
const BULK_DELETE_LIMIT = 50
/** 草稿防抖窗口(批次 T):边打字边写 localStorage 没必要,停顿 300ms 落一次 */
const DRAFT_SAVE_DELAY_MS = 300

// --- 录音(状态机见 useVoiceRecorder;手势按 PC 适配为点击式) ---
/** 语音入口:环境不支持时只提示原因(用 aria-disabled 保留 click 告知),不抛未捕获异常。 */
function onCallClick(): void {
  if (!call.supported) {
    toast.show(CALL_TEXT.unsupported)
    return
  }
  void call.startCall(props.peerId)
}

const toast = useToast()

const voice = useVoiceRecorder({
  enabled: () => voiceEnabled.value,
  onSend: (blob, durationMs) => store.sendVoice(props.peerId, blob, durationMs).then(() => {}),
  onNotice: (text) => toast.show(text),
})

/** 麦克风常驻:能力不满足时置灰,点击给出原因,不让入口凭空消失。 */
function onMicClick(): void {
  if (!voiceEnabled.value) {
    toast.show(VOICE_TEXT.unsupported)
    return
  }
  void voice.start()
}

/** 录音中按 Esc 取消(PC 上的肌肉记忆);多选模式下按 Esc 退出多选。 */
function onEscape(event: KeyboardEvent): void {
  if (event.key !== 'Escape') return
  if (voice.phase.value === 'recording') {
    void voice.cancel()
    return
  }
  if (selecting.value) exitMulti()
}

/** 消息区滚动:只切顶栏那条 1px 下边线,不做别的计算 */
function onScrollerScroll(): void {
  headScrolled.value = (scroller.value?.scrollTop ?? 0) > 1
}

function openMenu(message: ChatMessage, event: MouseEvent) {
  // 多选模式下长按/右键菜单一律失效:点消息只切换勾选(与 App 同口径)
  if (selecting.value) return
  menu.value = { message, x: event.clientX, y: event.clientY }
}

async function onMenuAction(
  action: 'copy' | 'delete' | 'multi' | 'retry' | 'recall' | 'quote',
) {
  const target = menu.value?.message
  menu.value = null
  if (!target) return
  if (action === 'multi') {
    enterMulti(target)
    return
  }
  if (action === 'quote') {
    if (canQuote(target)) startQuote(target)
    return
  }
  if (action === 'copy') {
    await navigator.clipboard?.writeText(target.text).catch(() => {})
    toast.show('已复制')
    return
  }
  if (action === 'recall') {
    await store.revokeMessage(target).catch(() => {})
    return
  }
  if (action === 'delete') {
    await store.deleteMessage(target).catch(() => {})
    return
  }
  // 菜单里的「重发」与气泡上的「重发」**必须走同一个入口**:这里原来是一句静默的
  // `.catch(() => {})`,于是从菜单点重发时「本地文件已失效」被吞掉,又变成点了没反应(410 号单)
  await onRetry(target)
}

function pickEmoji(emoji: string) {
  draft.value += emoji
}

const messages = computed(() => store.messagesOf(props.peerId))
const conversation = computed(() =>
  store.conversations.find((item) => item.peerId === props.peerId),
)
// 会话行要等「第一条消息发出去」才由 imserver 建出来,所以刚配对完点进来时这里是空的 ——
// 用配对列表里的昵称与头像兜底,标题才不会落成裸 IM 账号(口径见 `chatTitleOf`)。
const matchedPeer = computed(() =>
  discovery.matches.find((item) => item.im_user_id === props.peerId),
)
const peerName = computed(() => conversation.value?.showName || matchedPeer.value?.nickname || '')
const peerAvatar = computed(
  () => conversation.value?.faceUrl || matchedPeer.value?.avatar_url || null,
)
const title = computed(() =>
  chatTitleOf(props.peerId, conversation.value?.showName ?? '', matchedPeer.value?.nickname ?? ''),
)

let disposed = false

/**
 * 配对列表里还没有这个会话对端时,从首页查到本人或最后一页。
 *
 * 刚在遇见页配对成功、立刻点「聊一聊」进来的这一瞬间,`matches` 还是**上一次**拉取的快照
 * (里面没有新配对)。而「已被解除」的判定与标题/头像的兜底都指着这份数据 —— 不重拉,标题
 * 就会落成裸 IM 账号(`u41`),e2e 的 main-flow 第 4 步也会红。`system_notice` 不是真人,
 * 不在配对列表里,直接跳过以免每次进系统通知都白拉一次。
 */
async function ensureMatchedPeer(): Promise<void> {
  if (disposed || props.peerId === 'system_notice' || botPeer.value) return
  if (discovery.matches.some((item) => item.im_user_id === props.peerId)) return
  const peer = props.peerId
  try {
    await discovery.loadMatches(true)
    while (!disposed && props.peerId === peer && discovery.matchesHasMore && !matchedPeer.value) {
      await discovery.loadMatches()
    }
  } catch {
    // 名单不完整时不能据此判定已解除,实际发送仍由 IM 校验。
  }
}

// --- 多选删除(批次 T)---

/**
 * 进多选模式。
 *
 * 从「多选」菜单进,顺手把**触发它的那条**勾上 —— 否则用户点了菜单里那一项之后
 * 还要再点一次同一条,是多余的一步。
 */
function enterMulti(message: ChatMessage): void {
  selecting.value = true
  selected.value = canSelectMessage(message) ? new Set([message.msgId]) : new Set()
  showEmoji.value = false
}

function exitMulti(): void {
  selecting.value = false
  selected.value = new Set()
  bulkDeleteOpen.value = false
}

function isSelected(message: ChatMessage): boolean {
  return selected.value.has(message.msgId)
}

/** 点气泡本体:切换勾选。不可勾的消息(发送中/已撤回/灰条)点了没有任何反应。 */
function toggleSelect(message: ChatMessage): void {
  if (!canSelectMessage(message)) return
  const next = new Set(selected.value)
  if (next.has(message.msgId)) {
    next.delete(message.msgId)
  } else {
    if (next.size >= BULK_DELETE_LIMIT) {
      toast.show(`一次最多删除 ${BULK_DELETE_LIMIT} 条`)
      return
    }
    next.add(message.msgId)
  }
  selected.value = next
}

/**
 * 已选的消息(按会话顺序,只算还在列表里的)。
 *
 * 用「按 id 过滤 messages」而不是直接看 `selected` 集合:消息被删掉/被服务端撤回后
 * 集合里会留下已不存在的 id,直接数 `size` 会让「已选 3 条」与眼前的气泡对不上。
 */
const selectedMessages = computed(() =>
  messages.value.filter((item) => selected.value.has(item.msgId)),
)

/** 复制文本:选中里至少有一条非空文本消息才有内容可复制 */
const copyableText = computed(() =>
  selectedMessages.value
    .filter((item) => item.kind === ChatMessageKind.text && item.text.length > 0)
    .map((item) => item.text)
    .join('\n'),
)

async function onBulkCopy(): Promise<void> {
  if (!copyableText.value) return
  await navigator.clipboard?.writeText(copyableText.value).catch(() => {})
  toast.show('已复制')
}

function openBulkDelete(): void {
  if (!selectedMessages.value.length) return
  bulkDeleteOpen.value = true
}

/**
 * 确认删除:成功 → 退出多选;失败 → **保留选中**并提示。
 *
 * 顺序在 store 里是「先服务端、后本地」,所以失败时列表与选中都还完整,
 * 用户可以原地重试(而不是先看见消息消失、再看见它回来)。
 */
async function confirmBulkDelete(): Promise<void> {
  if (bulkDeleting.value) return
  const ids = selectedMessages.value.map((item) => item.msgId)
  if (!ids.length) {
    bulkDeleteOpen.value = false
    return
  }
  bulkDeleting.value = true
  try {
    await store.deleteMessages(props.peerId, ids)
    bulkDeleteOpen.value = false
    exitMulti()
  } catch (error) {
    bulkDeleteOpen.value = false
    toast.show(parseApiError(error).message || '删除失败,请稍后再试')
  } finally {
    bulkDeleting.value = false
  }
}

// --- 草稿(批次 T)---

let draftTimer: ReturnType<typeof setTimeout> | undefined

function cancelDraftTimer(): void {
  if (draftTimer) clearTimeout(draftTimer)
  draftTimer = undefined
}

/**
 * 防抖落草稿:停顿 300ms 才写一次 `localStorage`。
 *
 * 键绑定的是**排期那一刻**的 peerId(而不是定时器触发时的 `props.peerId`):
 * 否则在 300ms 内切走会话,最后敲的几个字会写到下一个人的草稿里。
 *
 * 同理绑定**排期那一刻**的账号代次(报告 §S11):这 300ms 里要是退出了登录或被顶
 * 下线换了号,落地时账号已经换了人 —— 代次对不上就让 `saveDraft` 丢弃这行字,
 * 绝不写进新账号的键。
 */
function scheduleDraftSave(peerId: string, text: string): void {
  cancelDraftTimer()
  const epoch = draftEpoch()
  draftTimer = setTimeout(() => {
    draftTimer = undefined
    saveDraft(peerId, text, epoch)
  }, DRAFT_SAVE_DELAY_MS)
}

/**
 * 对端是否正在输入(批次 L-1)。
 *
 * 只在 store 为这个会话记着 true 时显示;store 收到 `typing` 帧置真,
 * 5 秒没有新帧自动清掉(typing 是可丢信号,服务端不补发,「停手」只能靠超时)。
 */
const peerTyping = computed(() => store.peerTyping[props.peerId] === true)

// 输入框有变化就按 3 秒节流发一次 typing;清空输入框不发(那意味着「不打了」)。
// 同一处顺手落草稿(防抖 300ms):typing 与草稿都只关心「用户刚敲了什么」。
watch(draft, (value) => {
  if (value) store.notifyTyping(props.peerId)
  scheduleDraftSave(props.peerId, value)
})

/**
 * 当前引用目标(批次 L-2)。只显示「引用谁 + 摘要」;**上行只发 id**,
 * 真正发给对端的快照由服务端回库查后生成。
 */
const quoteTarget = computed(() => store.quoteTarget)
const quoteSender = computed(() => {
  const target = quoteTarget.value
  if (!target) return ''
  return target.from === props.peerId ? peerName.value || '对方' : '我'
})

/** 选中一条消息作为引用目标:输入栏上方出现引用条。 */
function startQuote(message: ChatMessage): void {
  store.setQuoteTarget({
    msgId: Number(message.msgId),
    // 自己的消息用当前登录的 IM id 署名;对端的就是会话对端
    from: message.isSelf ? store.selfImId : props.peerId,
    text: quoteSummaryOf(message),
  })
}

/**
 * 点引用块:跳到被引用的原消息。
 *
 * 原消息不在当前已加载的记录里(翻页翻出去了 / 被删除)时只提示,不假装跳过去。
 */
function jumpToQuote(msgId: number): void {
  // 多选模式下引用块不响应:此时点气泡的任何部位都只切换勾选
  if (selecting.value) return
  const id = String(msgId)
  if (!messages.value.some((item) => item.msgId === id)) {
    toast.show('原消息不在当前记录中')
    return
  }
  void focusMessage(id)
}

/**
 * 对面是不是当前绑定的那位 bot(bot 的账号 id 就是 IM 会话对端 `u<id>`)。
 *
 * 用 `card` 判定而不是看用户名 / 简介:bot 账号在资料上与真人没有区别,唯一可靠的口径
 * 就是「当前绑定的是不是对面这位」—— 后端一个用户同时只有一个 active bot。
 */
const botPeer = computed(
  () => bot.botUserId !== null && props.peerId === `u${bot.botUserId}`,
)

/**
 * 配对列表已加载且没有这个人 → 已被对方解除(系统通知不是配对,排除)。
 *
 * bot 会话**永远不算**「已解除」:bot 没有 Match 行(它走的是 `im_pair`),拿配对的
 * 口径去套必然判成「没配对」,结果就是 bot 会话里顶着一条「你们已解除配对」并且输入框
 * 全禁用 —— 那一屏等于不能用。P2 把 bot 会话做成了入口,这里必须显式排除。
 */
const unmatched = computed(
  () =>
    !botPeer.value &&
    props.peerId !== 'system_notice' &&
    discovery.matchesLoaded &&
    !discovery.matches.some((item) => item.im_user_id === props.peerId),
)

/** 顶栏电话入口:只给已配对真人;系统通知与 bot 会话不显示(不可用时置灰提示)。 */
const callVisible = computed(
  () => !unmatched.value && !botPeer.value && props.peerId !== 'system_notice',
)

/** 「Ta 的记忆」:关掉浮层再跳二级页(浮层留着会跟着路由飘走) */
function openMemory(): void {
  moreOpen.value = false
  void router.push({ name: 'bot-memories' })
}

function openUnmatch(): void {
  moreOpen.value = false
  unmatchOpen.value = true
}

/** bot 会话的「结束这段会话」:走 `DELETE /bots/bind`(可带 `?purge=1`),与真人那条无关 */
function openEndBot(): void {
  moreOpen.value = false
  endBotOpen.value = true
}

/**
 * 结束与 bot 的会话。成功后回消息列表 —— 会话历史还在(IM 不动),但对方不会再回复;
 * 留在聊天页会让人以为还能继续聊。失败把文案留在 Dialog 里(spec §5 的口径)。
 */
async function onEndBot(purge: boolean): Promise<void> {
  endBotBusy.value = true
  endBotError.value = ''
  try {
    await bot.endBinding({ purge })
  } catch (e) {
    endBotError.value = parseApiError(e).message
    endBotBusy.value = false
    return
  }
  endBotBusy.value = false
  endBotOpen.value = false
  toast.show('已结束这段会话')
  await router.push({ name: 'chats' })
}

/**
 * 这一条消息能不能评价、对应哪一轮(issue 616)。
 *
 * 四道闸,任何一道不过就**不渲染入口**:
 * 1. 对面得是当前绑定的那位 bot(`botPeer`)—— 真人会话一个像素都不变;
 * 2. 得是 bot 发来的(自己的消息没有可评价的轮次)、且不是撤回 / 发送中 / 发送失败;
 * 3. 系统灰条(配对 / 封禁通知)不参与评价;
 * 4. **映射里得有这一轮**(`turnFor`):拿不到 `turn_id` 就不显示 —— 绝不猜 id。
 */
function feedbackFor(message: ChatMessage): BotTurnItem | null {
  if (!botPeer.value) return null
  if (message.isSelf || message.isPending || message.isFailed || message.isRevoked) return null
  if (
    message.kind === ChatMessageKind.matchNotice ||
    message.kind === ChatMessageKind.banNotice
  ) {
    return null
  }
  return bot.turnFor(message.msgId)
}

/**
 * 收窄成组件认的两种评价。
 *
 * 生成类型里 `rating` 是 `string | null`(契约只说「up / down」,没有做成枚举),所以这里
 * 显式收窄:不认识的取值一律按「没评过」渲染 —— 宁可显示未选中,也不让一个脏值把两个钮
 * 同时点亮。
 */
function feedbackRating(message: ChatMessage): 'up' | 'down' | null {
  const rating = feedbackFor(message)?.rating
  return rating === 'up' || rating === 'down' ? rating : null
}

/** 点 👍:直接提交(不弹框 —— 点踩才需要一句原因) */
function onFeedbackUp(message: ChatMessage): void {
  void submitFeedback(message.msgId, 'up')
}

/** 点 👎:先开原因弹层(原因可选,不写也能提交) */
function onFeedbackDown(message: ChatMessage): void {
  feedbackError.value = ''
  feedbackTarget.value = message.msgId
}

/** 评价钮的唯一入口:点赞直接发,点踩先问一句原因 */
function onFeedback(message: ChatMessage, rating: 'up' | 'down'): void {
  if (rating === 'up') onFeedbackUp(message)
  else onFeedbackDown(message)
}

/**
 * 提交评价:成功就把映射里的 `rating` 换成响应值(选中态随之变化),失败按状态码翻成一句话。
 *
 * 文案口径(issue 616):`422` → 「这条还不能评价」(例如还没回复完 / 状态不对);
 * `404` → 「找不到这一轮」(不存在或不属于我,后端不区分);网络错误 → 原样给
 * `ApiError` 的文案(「网络连接失败,请检查网络后重试」)+ 弹层不关,用户可重试。
 * **一条失败路径都不许静默。**
 */
async function submitFeedback(
  msgId: string,
  rating: 'up' | 'down',
  reason = '',
): Promise<void> {
  if (feedbackBusy.value) return
  feedbackBusy.value = true
  feedbackError.value = ''
  try {
    await bot.rateTurn(msgId, rating, reason)
    feedbackTarget.value = null
  } catch (e) {
    const error = parseApiError(e)
    const text = feedbackFailureText(error)
    feedbackError.value = text
    toast.show(text)
  } finally {
    feedbackBusy.value = false
  }
}

/** 失败文案:业务码优先(42201 / 40404),没有业务码时按 HTTP 状态兜底,再不行用后端给的 message */
function feedbackFailureText(error: ReturnType<typeof parseApiError>): string {
  if (error.code === 42201 || error.status === 422) return '这条还不能评价'
  if (error.code === 40404 || error.status === 404) return '找不到这一轮'
  if (error.code === 40304 || error.status === 403) return '这段会话已经结束了'
  return error.message
}

/** 原因弹层点「提交」:带原因再发一次(空原因 = 只发 rating,不硬塞空串) */
async function onFeedbackReason(reason: string): Promise<void> {
  const msgId = feedbackTarget.value
  if (!msgId) return
  await submitFeedback(msgId, 'down', reason)
}

async function onUnmatch(): Promise<void> {  if (unmatching.value) return
  unmatching.value = true
  unmatchError.value = ''
  try {
    await discovery.unmatch(Number(props.peerId.replace('u', '')))
    await store.deleteConversation(props.peerId).catch(() => {})
    unmatchOpen.value = false
    await router.push({ name: 'chats' })
  } catch {
    unmatchError.value = '解除失败,请稍后重试'
  } finally {
    unmatching.value = false
  }
}

/** 时间条:第一条、以及与前一条间隔 > 5 分钟时插 */
const rows = computed(() =>
  messages.value.map((message, index) => ({
    message,
    time:
      shouldShowTime(index === 0 ? null : messages.value[index - 1].timestamp, message.timestamp) &&
      // 系统灰条不单独插时间条,避免刷屏
      message.kind !== 'matchNotice' &&
      message.kind !== 'banNotice'
        ? formatTime(message.timestamp)
        : null,
  })),
)

async function scrollToBottom() {
  await nextTick()
  const element = scroller.value
  if (element) element.scrollTop = element.scrollHeight
}

/** 在已渲染的气泡里按 msgId 找元素(不用 CSS.escape,msgId 里可能有特殊字符)。 */
function messageElement(msgId: string): HTMLElement | null {
  const root = scroller.value
  if (!root) return null
  return (
    Array.from(root.querySelectorAll<HTMLElement>('[data-msg-id]')).find(
      (item) => item.dataset.msgId === msgId,
    ) ?? null
  )
}

/** 从搜索结果进聊天页:往前翻到目标消息 → 滚到中间 → 高亮 1.5s。 */
async function focusMessage(msgId: string): Promise<void> {
  focusing = true
  try {
    await store.loadOlder(props.peerId, msgId).catch(() => {})
    await nextTick()
    const element = messageElement(msgId)
    if (!element) return
    element.scrollIntoView?.({ block: 'center', behavior: 'smooth' })
    hitId.value = msgId
    clearTimeout(highlightTimer)
    highlightTimer = setTimeout(() => (hitId.value = ''), 1500)
  } finally {
    focusing = false
  }
}

onMounted(async () => {
  document.addEventListener('keydown', onEscape)
  // 深链直接进聊天页时,IM 可能还没连(connect 幂等,已在连/已连会直接返回)
  await store.connect().catch(() => {})
  // 配对列表没加载过、或者里面还没有这个人,都拉一次:否则「已被解除」发现不了,
  // 标题/头像也没有兜底(见 `ensureMatchedPeer`)
  await ensureMatchedPeer()
  if (disposed) return
  // 会话列表里没有这个人(例如从配对列表点进来)→ 先拉一次,免得标题只剩 u41
  if (!conversation.value) await store.loadConversations().catch(() => {})
  // 拉列表期间可能已经离开页面:不能再 openConversation,否则会把 activePeerId 又设回去
  if (disposed) return
  await store.openConversation(props.peerId).catch(() => {})
  // 「更多」菜单要不要多一行「Ta 的记忆」取决于对面是不是 bot(会话内只拉一次)
  void bot.ensureCard().catch(() => {})
  // 带 focus 时不滚到底:直接定位到命中的那条
  if (focusId) await focusMessage(focusId)
  else await scrollToBottom()
})

onUnmounted(() => {
  disposed = true
  clearTimeout(highlightTimer)
  document.removeEventListener('keydown', onEscape)
  // 离开聊天页立即清掉「正在输入…」(批次 L-1):不能把上一个人的提示留到下次进来
  store.clearPeerTyping(props.peerId)
  // 离开会话页要清掉 activePeerId:否则「正在看这个会话」在退出后仍为真,
  // 对端随后发的新消息会被自动当成已读,列表就不出未读红点了。
  store.leaveConversation(props.peerId)
  // 草稿:把没落盘的那 300ms 立刻补上,否则「打完最后一个字就走」会丢字
  cancelDraftTimer()
  saveDraft(props.peerId, draft.value)
  // 离开页面一律取消:绝不把没录完的话发出去
  voice.dispose()
})

watch(
  () => props.peerId,
  async (_next, previous) => {
    // 切会话:先把上一个会话的草稿落盘,再把新会话的草稿回填进输入框(批次 T)
    cancelDraftTimer()
    if (previous) saveDraft(previous, draft.value)
    draft.value = readDraft(props.peerId)
    // 多选是当前会话的临时状态:换人必须退出,否则会拿着 A 的勾选去删 B 的消息
    exitMulti()
    await ensureMatchedPeer()
    if (disposed || props.peerId !== _next) return
    if (!conversation.value) await store.loadConversations().catch(() => {})
    // 同上:等列表的间隙里可能已卸载 / 又换了人,不能把旧的值设回 activePeerId
    if (disposed || props.peerId !== _next) return
    await store.openConversation(props.peerId).catch(() => {})
    await scrollToBottom()
  },
)

watch(
  () => messages.value.length,
  () => {
    if (!focusing) void scrollToBottom()
  },
)

/**
 * 对面是 bot 才去拉「轮次 → 可评价」的映射(issue 616)。
 *
 * 放在 `botPeer` 上而不是 `onMounted`:`ensureCard()` 是异步的,挂载那一刻还不知道对面
 * 是不是 bot(深链进来时更是如此)。`loadTurns` 自己静默失败,这里不需要 catch 之外的任何
 * 兜底 —— 拉不到就是整片没有评价入口,聊天页照常可用。
 */
watch(
  botPeer,
  (isBot) => {
    if (isBot) void bot.loadTurns()
  },
  { immediate: true },
)

/**
 * 跨端删除(多端在线 K-3):我在另一台设备上删了这个会话后,store 会把它从列表移除。
 * 正停在这一页就退回会话列表 —— 否则会停在一个已经不存在的会话里继续发消息。
 *
 * `hadConversation` 兜住「深链进来、列表还没拉到」的情况:那种时候 conversation
 * 本来就为空,不是被删了,不能跳走。所以初值要按挂载那一刻的状态取。
 */
let hadConversation = conversation.value !== undefined
watch(conversation, (current) => {
  if (current) {
    hadConversation = true
    return
  }
  if (!hadConversation) return
  hadConversation = false
  void router.push({ name: 'chats' })
})

/** 发送按钮的可用性:断线 / 已解除配对 / 空文本 / 请求在飞时不可点(§4「输入栏」) */
const canSend = computed(() => !unmatched.value && !sending.value && draft.value.trim().length > 0)

/** 发送键偏好(功能 29):默认 Enter 发送,可在设置页切成 Ctrl/⌘+Enter 发送 */
const sendKeyMode = ref(loadSendKeyMode())
const composerHint = computed(() => composerPlaceholder(sendKeyMode.value))

async function onSend() {
  const text = draft.value.trim()
  if (!text || sending.value) return
  sending.value = true
  try {
    await store.sendText(props.peerId, text)
    draft.value = ''
    // 发出去了就不该再有草稿(批次 T):先撤掉排期中的落盘,再清键
    cancelDraftTimer()
    clearDraft(props.peerId)
  } finally {
    sending.value = false
  }
}

/**
 * 输入框回车 = 发送(默认),Shift+回车 = 换行。
 *
 * 原来是单行 `input` 的 `@enter`,换成多行 `textarea` 后必须自己判:文本域里的回车
 * 默认是换行,不拦就会把消息拆成两段。
 *
 * 功能 29:发送键可在设置里切成 Ctrl/⌘+Enter(此时裸 Enter 换行);
 * 中文输入法组合输入中不发送(判据在 `send-key.ts`)。
 */
function onComposerKeydown(event: KeyboardEvent): void {
  if (!isSendKey(event, sendKeyMode.value)) return
  event.preventDefault()
  if (canSend.value) void onSend()
}

async function onRetry(message: ChatMessage) {
  // 图片与语音的重试都是「重新上传本地内容」(语音 M-3 / 图片 410 号单):本地那份已经不在
  // 内存里时 store 会抛出一句可直接展示的话(「图片已失效,请重新选择」/「本地录音已失效,
  // 请重新录制」),这里必须说出来 —— 点了「重发」却什么都不发生,用户只会以为按钮坏了。
  // 其它原因的重发失败(网络、服务端拒绝)同样要说:静默 catch 是同一个坑。
  await store.resend(message).catch((error) => {
    toast.show(parseApiError(error).message)
  })
}

/** 贴纸是**直接发送**(不插输入框):点一下就是一条消息(批次 J)。 */
async function onSendSticker(stickerId: string) {
  await store.sendSticker(props.peerId, stickerId).catch(() => {})
}

function onOpenImage(message: ChatMessage) {
  // 多选模式下点图片 = 勾选,不打开大图
  if (selecting.value) return
  const urls = messages.value
    .filter((item) => item.kind === ChatMessageKind.image)
    .map((item) => item.imageLargeUrl ?? item.imageUrl ?? '')
    .filter(Boolean)
  const target = message.imageLargeUrl ?? message.imageUrl ?? ''
  viewer.value = { urls: urls.length ? urls : [target], index: Math.max(urls.indexOf(target), 0) }
}

/** 选图 → 交给 store 乐观上屏(占位 + 本地预览 + 失败可重发) */
async function onPickImage(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = '' // 允许重复选同一张
  if (!file) return
  await store.sendImage(props.peerId, file).catch(() => {})
}
</script>

<template>
  <section class="chat">
    <!-- 顶栏 56:返回 / 头像 / 昵称(+「对方正在输入…」)/ 更多。
         多选模式(批次 T)整行让位给「取消」与已选条数。 -->
    <header class="chat__head" :class="{ 'chat__head--scrolled': headScrolled }">
      <template v-if="selecting">
        <EmberButton
          class="chat__cancel"
          variant="text"
          data-test="chat-multi-cancel"
          @click="exitMulti"
        >
          取消
        </EmberButton>
        <h1 class="chat__title" data-test="chat-multi-count">已选 {{ selectedMessages.length }} 条</h1>
      </template>
      <template v-else>
        <RouterLink class="chat__back" :to="{ name: 'chats' }" aria-label="返回">
          <PhArrowLeft :size="22" aria-hidden="true" />
        </RouterLink>
        <EmberAvatar :src="peerAvatar" :name="peerName || title" :size="40" />
        <div class="chat__head-text">
          <h1 class="chat__title">{{ title }}</h1>
          <p v-if="peerTyping" class="chat__typing" data-test="chat-typing">对方正在输入…</p>
        </div>
        <button
          v-if="callVisible"
          type="button"
          class="chat__call"
          :class="{ 'chat__call--disabled': !call.supported }"
          aria-label="语音通话"
          data-test="chat-call"
          :aria-disabled="call.supported ? undefined : 'true'"
          :title="call.supported ? undefined : CALL_TEXT.unsupported"
          @click="onCallClick"
        >
          <PhPhone :size="24" aria-hidden="true" />
        </button>
        <button
          type="button"
          class="chat__more"
          aria-label="更多"
          @click="moreOpen = !moreOpen"
        >
          <PhDotsThree :size="24" aria-hidden="true" />
        </button>
      </template>
    </header>

    <!-- 已解除配对:内联提示条(status.warning + 文字,不靠颜色单独表达 §8.4) -->
    <p v-if="unmatched" class="chat__unmatched">你们已解除配对</p>

    <div ref="scroller" class="chat__scroll" @scroll.passive="onScrollerScroll">
      <!-- 历史为空:一句话居中,不放插画(聊天区空间宝贵,page spec §5) -->
      <p v-if="!rows.length" class="chat__empty">打个招呼吧</p>
      <template v-for="row in rows" :key="row.message.msgId">
        <p v-if="row.time" class="chat__time">{{ row.time }}</p>
        <MessageBubble
          :message="row.message"
          :peer-name="peerName"
          :peer-avatar="peerAvatar"
          :local-file="store.pendingFiles[row.message.msgId] ?? null"
          :hit="row.message.msgId === hitId"
          :read-receipt-enabled="readReceiptEnabled"
          :is-read="isReadByPeer(row.message)"
          :selecting="selecting"
          :selectable="canSelectMessage(row.message)"
          :selected="isSelected(row.message)"
          @retry="onRetry(row.message)"
          @open-image="onOpenImage"
          @menu="openMenu(row.message, $event)"
          @jump-quote="jumpToQuote"
          @select="toggleSelect(row.message)"
        />
        <!-- bot 回复的质量反馈(issue 616):只在 bot 会话、且这一条拿得到 turn_id 时才出现 -->
        <div
          v-if="feedbackFor(row.message)"
          class="chat__feedback"
          :data-feedback-for="row.message.msgId"
        >
          <BotFeedbackBar
            :rating="feedbackRating(row.message)"
            :busy="feedbackBusy"
            @rate="onFeedback(row.message, $event)"
          />
        </div>
      </template>
    </div>

    <!-- 引用条(批次 L-2):长按/右键「引用」后出现在输入栏**上方**,可点 × 取消 -->
    <div v-if="quoteTarget && !selecting" class="chat__quote-bar" data-test="chat-quote-bar">
      <div class="chat__quote-main">
        <span class="chat__quote-name">引用 {{ quoteSender }}</span>
        <span class="chat__quote-text">{{ quoteTarget.text }}</span>
      </div>
      <button
        type="button"
        class="chat__quote-close"
        aria-label="取消引用"
        data-test="chat-quote-close"
        @click="store.clearQuoteTarget()"
      >
        ×
      </button>
    </div>

    <!-- 多选底部操作条(批次 T):`surface.card` 底 + 两个动作。删除是单方删除,
         复制只在有文本消息时可用;「已选 N 条」与「取消」在顶栏(同一屏不放两份同文案) -->
    <footer v-if="selecting" class="chat__bulk" data-test="chat-bulk-bar">
      <span class="chat__bulk-hint">点消息选中,再选择要做的操作</span>
      <EmberButton
        class="chat__bulk-copy"
        variant="text"
        data-test="chat-multi-copy"
        :disabled="!copyableText"
        @click="onBulkCopy"
      >
        复制文本
      </EmberButton>
      <EmberButton
        class="chat__bulk-delete"
        variant="danger"
        data-test="chat-multi-delete"
        :disabled="selectedMessages.length === 0"
        @click="openBulkDelete"
      >
        删除
      </EmberButton>
    </footer>

    <footer v-else class="chat__composer">
      <VoiceRecordBar
        v-if="voice.phase.value !== 'idle'"
        :phase="voice.phase.value"
        :seconds="voice.seconds.value"
        @cancel="voice.cancel()"
        @send="voice.stopAndSend()"
      />
      <template v-else>
        <input
          v-if="imageEnabled"
          ref="picker"
          type="file"
          accept="image/*"
          class="chat__picker"
          @change="onPickImage"
        />
        <!-- 三个图标入口:图标本体 20,热区 44(§8.4);文案进 aria-label -->
        <button
          v-if="imageEnabled"
          type="button"
          class="chat__icon"
          aria-label="发送图片"
          :disabled="unmatched"
          @click="picker?.click()"
        >
          <PhImage :size="20" aria-hidden="true" />
        </button>
        <!-- 置灰但仍可点击:点了要能告诉用户为什么不能用,disabled 会吞掉 click -->
        <button
          type="button"
          class="chat__icon"
          :class="{ 'chat__icon--off': !voiceEnabled }"
          aria-label="语音消息"
          title="点击开始录音"
          :aria-disabled="!voiceEnabled || unmatched"
          :disabled="unmatched"
          @click="onMicClick"
        >
          <PhMicrophone :size="20" aria-hidden="true" />
        </button>
        <button
          type="button"
          class="chat__icon"
          aria-label="表情"
          :disabled="unmatched"
          @click="showEmoji = !showEmoji"
        >
          <PhSmiley :size="20" aria-hidden="true" />
        </button>
        <!-- 输入框:多行自适应 1→4 行(§3.4),回车发送 / Shift+回车换行 -->
        <EmberTextarea
          v-model="draft"
          class="chat__input"
          :rows="1"
          :maxlength="2000"
          :disabled="unmatched"
          :placeholder="composerHint"
          @keydown="onComposerKeydown"
        />
        <EmberButton
          class="chat__send"
          variant="primary"
          :loading="sending"
          :disabled="!canSend"
          @click="onSend"
        >
          发送
        </EmberButton>
      </template>
    </footer>

    <EmojiPanel
      v-if="showEmoji"
      @pick="pickEmoji"
      @sticker="onSendSticker"
      @close="showEmoji = false"
    />

    <EmberToast :text="toast.text.value" />

    <MessageMenu
      v-if="menu"
      :message="menu.message"
      :x="menu.x"
      :y="menu.y"
      @close="menu = null"
      @action="onMenuAction"
    />

    <ImageViewer
      v-if="viewer"
      :urls="viewer.urls"
      :index="viewer.index"
      @close="viewer = null"
    />

    <ChatMoreMenu
      v-if="moreOpen"
      :bot-peer="botPeer"
      @close="moreOpen = false"
      @unmatch="openUnmatch"
      @memory="openMemory"
      @end-bot="openEndBot"
    />

    <DeleteMessagesDialog
      :open="bulkDeleteOpen"
      :count="selectedMessages.length"
      :busy="bulkDeleting"
      @close="bulkDeleteOpen = false"
      @confirm="confirmBulkDelete"
    />

    <EndBindingDialog
      :open="endBotOpen"
      :busy="endBotBusy"
      :error="endBotError"
      :bot-name="peerName || 'Ta'"
      @close="endBotOpen = false"
      @confirm="onEndBot"
    />

    <!-- 点踩原因(issue 616):可选、≤200 字;失败留在框里可重试 -->
    <BotFeedbackReasonDialog
      :open="feedbackTarget !== null"
      :busy="feedbackBusy"
      :error="feedbackError"
      :bot-name="peerName || 'Ta'"
      @close="feedbackTarget = null"
      @confirm="onFeedbackReason"
    />

    <UnmatchDialog
      :open="unmatchOpen"
      :busy="unmatching"
      :error="unmatchError"
      @close="unmatchOpen = false"
      @confirm="onUnmatch"
    />
  </section>
</template>

<style scoped>
.chat {
  display: flex;
  flex-direction: column;
  height: 100vh;
  min-height: 0;
  background-color: var(--color-surface-page);
}
/* 顶栏:底 `surface.page` + **常驻 1px 透明描边、滚动后只切颜色** ——
   从「无」到「有」会顶掉整页 1px,滚动时内容会跳一下(与 `.ember-page-header` 同口径) */
.chat__head {
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--space-12);
  height: var(--ember-chat-head-height);
  padding-inline: var(--space-20);
  border-bottom: 1px solid transparent;
  background-color: var(--color-surface-page);
  transition: border-color var(--ember-duration-effects) var(--ember-ease-effects);
}
.chat__head--scrolled {
  border-bottom-color: var(--color-border-divider);
}
/* 返回:图标 22、热区 44(§8.4),两者都不靠字号推 */
.chat__back {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: var(--size-touch-web);
  height: var(--size-touch-web);
  margin-inline-start: calc(var(--space-8) * -1);
  border-radius: var(--radius-pill);
  color: var(--color-text-primary);
}
.chat__back:hover {
  background-color: var(--color-surface-sunken);
}
.chat__back:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
/* 标题块:昵称 17/w600 + 「对方正在输入…」13 三级色,两行紧凑排列,不挤压头像 */
.chat__head-text {
  display: flex;
  flex: 1;
  flex-direction: column;
  justify-content: center;
  min-width: 0;
}
.chat__title {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-body);
  font-size: var(--font-size-subtitle);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-subtitle);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.chat__typing {
  margin: 0;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
/* 更多/语音通话:图标 24、热区 44 */
.chat__more,
.chat__call {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: var(--size-touch-web);
  height: var(--size-touch-web);
  margin-inline-end: calc(var(--space-8) * -1);
  padding: 0;
  border: none;
  border-radius: var(--radius-pill);
  background: none;
  color: var(--color-text-secondary);
  cursor: pointer;
}
.chat__more:hover,
.chat__call:hover {
  background-color: var(--color-surface-sunken);
}
.chat__more:focus-visible,
.chat__call:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
/* 语音入口放在「更多」左侧:不借用更多贴右缘的负边距 */
.chat__call {
  margin-inline-end: 0;
}
.chat__call--disabled {
  color: var(--color-text-tertiary);
  cursor: not-allowed;
}
.chat__call--disabled:hover {
  background-color: transparent;
}
/* 多选模式顶栏的「取消」:文字按钮,与返回箭头同一视觉重量(EmberButton text 自带) */
.chat__cancel {
  flex: none;
}
/* 已解除配对:status.warning 的淡底提示条(文字 + 底,两个线索) */
.chat__unmatched {
  flex: none;
  margin: 0;
  padding: var(--space-8) var(--space-20);
  background-color: color-mix(in srgb, var(--color-status-warning) 12%, transparent);
  color: var(--color-status-warning);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  text-align: center;
}
.chat__scroll {
  display: flex;
  flex: 1;
  min-height: 0;
  flex-direction: column;
  gap: var(--space-8);
  overflow-y: auto;
  padding: var(--space-16) var(--space-20);
}
/* 时间条:`micro` / `text.tertiary` 居中,上下各 12(spec §8.2「时间条」)。
   容器已有 gap 8,所以这里只补 4 —— 8 + 4 = 12,不必为一个边距另立一套排布。
   (token 里 micro 是 11,没有 12 档,与 §8.4「micro 不跟随缩放」同一口径) */
.chat__time {
  align-self: center;
  margin-block: var(--space-4);
  color: var(--color-text-tertiary);
  font-size: var(--font-size-micro);
  line-height: var(--font-line-height-micro);
}
.chat__empty {
  align-self: center;
  margin: var(--space-24) 0;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
/* bot 回复的评价钮(issue 616):贴在这一条气泡的左下方,缩进 = 头像 32 + 间距 8,
   与气泡正文左边缘对齐;上下负外边距吃掉容器 gap 的一半,免得每轮多出一整格行距 */
.chat__feedback {
  align-self: flex-start;
  margin-block: calc(var(--space-8) * -1);
  padding-inline-start: calc(var(--space-32) + var(--space-8));
}
/* 引用条:surface.sunken 底 + 左侧 2px brand 竖线 + 「引用 X」+ 摘要单行 */
.chat__quote-bar {
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--space-8);
  padding: var(--space-8) var(--space-20) 0;
  background-color: var(--color-surface-page);
}
.chat__quote-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: var(--space-4);
  min-width: 0;
  padding: var(--space-8) var(--space-12);
  border-left: 2px solid var(--color-brand-default);
  border-radius: var(--radius-xs);
  background-color: var(--color-surface-sunken);
}
.chat__quote-name {
  color: var(--color-brand-default);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.chat__quote-text {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.chat__quote-close {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: var(--size-touch-web);
  height: var(--size-touch-web);
  border: none;
  border-radius: var(--radius-pill);
  background: none;
  color: var(--color-text-secondary);
  font-size: var(--font-size-subtitle);
  line-height: 1;
  cursor: pointer;
}
.chat__quote-close:hover {
  background-color: var(--color-surface-sunken);
}
/* 批量选择条:surface.card + 已选 N 条 + 复制(文字)/ 删除(危险) */
.chat__bulk {
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--space-12);
  padding: var(--space-12) var(--space-20);
  border-top: 1px solid var(--color-border-divider);
  background-color: var(--color-surface-card);
}
.chat__bulk-hint {
  flex: 1;
  min-width: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.chat__composer {
  display: flex;
  flex: none;
  align-items: flex-end;
  gap: var(--space-8);
  padding: var(--space-12) var(--space-20);
  border-top: 1px solid var(--color-border-divider);
  background-color: var(--color-surface-page);
}
/* 输入栏的图标入口:热区 44、图标本身 20;置灰时仍可点(否则说不清为什么不能用) */
.chat__icon {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: var(--size-touch-web);
  height: var(--size-touch-web);
  margin-block: var(--space-4);
  padding: 0;
  border: none;
  border-radius: var(--radius-pill);
  background: none;
  color: var(--color-text-secondary);
  cursor: pointer;
}
.chat__icon:hover:not(:disabled) {
  background-color: var(--color-surface-sunken);
}
.chat__icon:disabled {
  color: var(--color-text-tertiary);
  cursor: not-allowed;
}
.chat__icon:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
.chat__icon--off {
  color: var(--color-text-tertiary);
  cursor: default;
}
/* 输入框吃掉剩余宽度;行高由 EmberTextarea 自己长(1→4 行) */
.chat__input {
  flex: 1;
  min-width: 0;
}
.chat__send {
  flex: none;
}
.chat__picker {
  display: none;
}
</style>
