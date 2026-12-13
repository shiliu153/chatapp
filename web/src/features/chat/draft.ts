/**
 * 会话草稿(批次 T;账号隔离见报告 §S11):按「账号 + 对端」存 `localStorage`,
 * 键固定 `chat_draft:{accountId}:{peerId}`(`accountId` 是**账号 id**,即
 * `/auth/sms/verify` 的 `user_id`;`peerId` 仍是 IM id 如 `u9`)。
 *
 * 为什么走 localStorage 而不是 Pinia:草稿要求**跨刷新、跨标签页**还在(打了一半
 * 关掉浏览器,回来还得在),Pinia 里的状态一刷新就没了。为什么还要一份内存镜像:
 * `localStorage` 不是响应式的,会话列表的「[草稿] 」前缀必须有个可被 Vue 追踪的
 * 信号才会重渲染 —— 所以写入同时更新镜像,读取则「镜像优先、未命中再懒读存储」。
 *
 * 为什么键里要带账号(报告 §S11):键里不含账号时,同一个浏览器换号后,与同一个
 * 对端的旧草稿会被新人读出来、甚至被误发出去。所以:
 *
 * - 镜像只放**当前账号**的草稿,`bindDraftAccount` 换号时整套换掉;
 * - 磁盘上按账号分段落盘,换号**不动**别人的键(回到原账号还能接着写);
 * - 没绑定账号(未登录 / 刚退出)时**读回空串、写入丢弃** —— 不可归属即丢弃;
 * - 旧格式键(`chat_draft:{peerId}`,不含第二段冒号)登录时一次性删掉,用标记位
 *   `chat_draft.migrated:{accountId}` 保证每个账号只扫一遍。
 *
 * 空(或纯空白)文本一律等于**没有草稿**:不清 key 的话,会话列表会挂着一行
 * 「[草稿] 」却点进去什么都没有。
 */
import { ref } from 'vue'

/** 草稿键前缀(与 App 的 `DraftStore.keyPrefix` 同名同义,排查时两端能对上)。 */
const PREFIX = 'chat_draft:'

/**
 * 旧键清理标记位前缀:`chat_draft.migrated:{accountId}`,**存在即**「这个账号已经
 * 清理过旧格式键」,值是清理时刻的 ISO-8601 时间戳(只作排查)。
 *
 * 用 `.` 而不是 `:` 收尾,这样它既不命中 `PREFIX` 的扫描,也不会被读成一条草稿。
 */
const MIGRATED_PREFIX = 'chat_draft.migrated:'

/** 当前绑定的账号 id;`null` = 还没绑定(未登录 / 已退出),草稿无处归属。 */
let accountId: number | null = null

/**
 * 代次:绑定账号 / 会话重置时 +1。
 *
 * `localStorage` 是同步的,读不会半途被换号打断;真正会跨号的只有**迟到写入** ——
 * 输入框 300ms 防抖在排队时还是账号 A,落地时可能已经换成账号 B(那就是把 A 打的字
 * 写进 B 的键)。所以写接口允许带上排期那一刻的代次,对不上直接丢弃。
 */
let epoch = 0

/**
 * 内存镜像:**当前账号**草稿的响应式替身。
 *
 * 只放本会话写过的键(读不写回)—— 读时写回会让组件的 computed 在求值过程中
 * 改状态,触发递归重算。
 */
const mirror = ref<Record<string, string>>({})

/** 存储键名:`chat_draft:{accountId}:{peerId}`;单列出来是为了测试与清理能引同一处。 */
export function draftKey(account: number, peerId: string): string {
  return `${PREFIX}${account}:${peerId}`
}

/** 旧键清理标记位的键名:`chat_draft.migrated:{accountId}`(与 App 同名同义)。 */
export function migratedKey(account: number): string {
  return `${MIGRATED_PREFIX}${account}`
}

/** 当前绑定的账号 id(`null` = 未绑定;调用方据此判断「读出来的草稿可不可信」)。 */
export function draftAccountId(): number | null {
  return accountId
}

/** 当前代次:排期异步写入时先取一份,落地时交给 `saveDraft` 校验。 */
export function draftEpoch(): number {
  return epoch
}

/**
 * 登录时一次性清理旧格式键(S11 契约 §B.2)。
 *
 * 旧键形如 `chat_draft:{peerId}`,**不含第二段冒号**,没有账号归属,按「不可归属即
 * 丢弃」删掉;新格式 `chat_draft:{accountId}:{peerId}` 第二段带冒号,原样保留。
 *
 * 每个账号只扫一次(标记位),否则每次启动都要把 `localStorage` 全表过一遍。
 * 标记位写在清理**之后**:清理中途页面被关掉,下次会重跑,而重跑是幂等的。
 *
 * 清理失败(隐私模式 / 存储被禁用)不影响正确性:新格式的读只认
 * `chat_draft:{accountId}:{peerId}`,旧键本来就永远不会被读出来。
 *
 * Args:
 *   account: 当前账号 id,只用于标记位,不影响删哪些键。
 */
function cleanupLegacyDrafts(account: number): void {
  try {
    if (localStorage.getItem(migratedKey(account)) !== null) return
    const doomed: string[] = []
    for (let i = 0; i < localStorage.length; i += 1) {
      const key = localStorage.key(i)
      if (!key || !key.startsWith(PREFIX)) continue
      // 去掉前缀后还剩冒号 = 新格式(带账号归属),不能删
      if (key.slice(PREFIX.length).includes(':')) continue
      doomed.push(key)
    }
    // 先收集再删:边遍历边 removeItem 会挪动 localStorage 的索引
    for (const key of doomed) localStorage.removeItem(key)
    localStorage.setItem(migratedKey(account), new Date().toISOString())
  } catch {
    // 存储不可用:旧键读不出来,删不掉也没有串号风险,静默放过
  }
}

/**
 * 绑定当前账号:镜像整套换成这个账号的草稿,并顺手清一次旧格式键。
 *
 * 同账号重复调用是幂等的(登录 → 静默登录不重复清镜像):镜像本来就是他的。
 *
 * Args:
 *   account: 账号 id(`/auth/sms/verify` 的 `user_id`,不是手机号);`null` 等同重置。
 */
export function bindDraftAccount(account: number | null): void {
  if (account === null) {
    resetDrafts()
    return
  }
  if (accountId === account) return
  accountId = account
  epoch += 1
  mirror.value = {}
  cleanupLegacyDrafts(account)
}

/**
 * 会话重置(退出登录 / 被顶下线 / 换号):清空镜像并解绑账号。
 *
 * 磁盘上属于该账号的草稿**保留** —— 重新登录还能接着写;别的账号的键本来就不在
 * 镜像里,也不去碰。解绑之后读回空串、写入丢弃,这就是「旧账号的读不会回填到新账号」
 * 的那道闸:镜像里已经没有他的东西,存储也只会按当前账号去取。
 */
export function resetDrafts(): void {
  accountId = null
  epoch += 1
  mirror.value = {}
}

/** 读 `localStorage`;隐私模式 / 配额满 / 被禁用时一律当「没有草稿」,不能把聊天页搞崩。 */
function readStored(account: number, peerId: string): string {
  try {
    return localStorage.getItem(draftKey(account, peerId)) ?? ''
  } catch {
    return ''
  }
}

/**
 * 读一条草稿(没有时是空串)。
 *
 * 镜像里有(哪怕是空串)就用镜像 —— 空串代表「本次会话里刚清过」,
 * 此时不该再去存储里捞旧值。没绑定账号时一律空串:不知道是谁的,就不读。
 *
 * Args:
 *   peerId: 会话对端的 IM id,如 `u9`。
 */
export function readDraft(peerId: string): string {
  const account = accountId
  if (account === null || !peerId) return ''
  const local = mirror.value[peerId]
  if (local !== undefined) return local
  return readStored(account, peerId)
}

/** 这个会话有没有草稿(会话列表据此加「[草稿] 」前缀)。 */
export function hasDraft(peerId: string): boolean {
  return readDraft(peerId).trim() !== ''
}

/**
 * 写一条草稿;内容为空(或纯空白)等价于**删掉**。
 *
 * 没绑定账号(未登录 / 已退出)时直接丢弃:宁可丢一条草稿,也不写进别人的键。
 *
 * Args:
 *   peerId: 会话对端的 IM id,如 `u9`。
 *   text: 输入框当前的原文(不清洗、不 trim —— 用户打的前导空格也是他的内容)。
 *   expectedEpoch: 可选。排期写入时用 `draftEpoch()` 取一份、落地时传进来:
 *     期间换过号 / 退出登录(代次变了)就丢弃,避免把这行字写到新账号名下。
 */
export function saveDraft(peerId: string, text: string, expectedEpoch?: number): void {
  const account = accountId
  if (account === null || !peerId) return
  if (expectedEpoch !== undefined && expectedEpoch !== epoch) return
  if (!text.trim()) {
    clearDraft(peerId)
    return
  }
  try {
    localStorage.setItem(draftKey(account, peerId), text)
  } catch {
    // 隐私模式 / 配额满:草稿存不下就不存,绝不让它影响发消息
  }
  mirror.value = { ...mirror.value, [peerId]: text }
}

/**
 * 删掉一条草稿(发送成功 / 输入框清空 / 会话被删除时调)。
 *
 * 没绑定账号时只清镜像(本来就是空的),不猜键名。
 *
 * Args:
 *   peerId: 会话对端的 IM id,如 `u9`。
 */
export function clearDraft(peerId: string): void {
  const account = accountId
  if (account === null || !peerId) return
  try {
    localStorage.removeItem(draftKey(account, peerId))
  } catch {
    // 同 saveDraft:清不掉也没有正确性后果
  }
  if (!(peerId in mirror.value)) return
  const rest = { ...mirror.value }
  delete rest[peerId]
  mirror.value = rest
}
