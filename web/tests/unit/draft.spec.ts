/**
 * 会话草稿(批次 T + 账号隔离 §S11)的存储口径。
 *
 * 重点不是「能存能取」,而是几件容易漏的:
 *
 * - **空文本 = 没有草稿**(否则列表会挂一个点进去什么都没有的「[草稿] 」);
 * - **镜像优先**(清过的键不能再去存储里捞回旧值);
 * - **`localStorage` 抛异常**时不能把聊天页搞崩;
 * - 以及本单(报告 §S11)新增的账号隔离:**共用浏览器换号看不到上一个人的草稿**、
 *   **回到原账号草稿还在**、**旧格式键登录时清一次**、**被顶下线清镜像**、
 *   **多标签页同账号仍能读到**。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  bindDraftAccount,
  clearDraft,
  draftAccountId,
  draftEpoch,
  draftKey,
  hasDraft,
  migratedKey,
  readDraft,
  resetDrafts,
  saveDraft,
} from '@/features/chat/draft'

/** 用例里的「账号 A / 账号 B」(账号 id,即 `/auth/sms/verify` 的 `user_id`)。 */
const A = 7
const B = 9

/** 直接读磁盘:断言「写没写进去」而不经过镜像。 */
const stored = (account: number, peerId: string) => localStorage.getItem(draftKey(account, peerId))

describe('会话草稿', () => {
  beforeEach(() => {
    localStorage.clear()
    resetDrafts()
    vi.restoreAllMocks()
  })

  it('键名固定为 chat_draft:{accountId}:{peerId}', () => {
    expect(draftKey(A, 'u8')).toBe('chat_draft:7:u8')
  })

  it('存了就能读回来,并且按账号写进了 localStorage(刷新后还在)', () => {
    bindDraftAccount(A)
    saveDraft('u8', '在吗')

    expect(readDraft('u8')).toBe('在吗')
    expect(stored(A, 'u8')).toBe('在吗')
    expect(hasDraft('u8')).toBe(true)
  })

  it('没有草稿时读回空串,hasDraft 为 false', () => {
    bindDraftAccount(A)
    expect(readDraft('u9')).toBe('')
    expect(hasDraft('u9')).toBe(false)
  })

  it('存空文本(或纯空白)等价于删除:不留「[草稿] 」前缀', () => {
    bindDraftAccount(A)
    saveDraft('u8', '打了一半')
    saveDraft('u8', '   ')

    expect(readDraft('u8')).toBe('')
    expect(hasDraft('u8')).toBe(false)
    expect(stored(A, 'u8')).toBeNull()
  })

  it('clearDraft 之后不会再从存储里捞回旧值(镜像优先)', () => {
    bindDraftAccount(A)
    saveDraft('u8', '旧草稿')
    clearDraft('u8')

    expect(readDraft('u8')).toBe('')
    expect(hasDraft('u8')).toBe(false)
    expect(stored(A, 'u8')).toBeNull()
  })

  it('镜像清掉后再读仍为空:存储里确实已经不在了', () => {
    bindDraftAccount(A)
    saveDraft('u8', '旧草稿')
    clearDraft('u8')
    resetDrafts()
    bindDraftAccount(A)

    expect(readDraft('u8')).toBe('')
  })

  it('不改用户的内容:前导空格原样保存', () => {
    bindDraftAccount(A)
    saveDraft('u8', '  缩进的一句话')

    expect(stored(A, 'u8')).toBe('  缩进的一句话')
  })

  it('localStorage 抛异常(隐私模式)时不影响调用方', () => {
    bindDraftAccount(A)
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('QuotaExceededError')
    })

    expect(() => saveDraft('u8', '写不进去')).not.toThrow()
    // 内存镜像仍然可用:本次会话里「[草稿] 」照样该出现
    expect(hasDraft('u8')).toBe(true)
  })

  it('不同会话的草稿互不干扰', () => {
    bindDraftAccount(A)
    saveDraft('u8', '给小雨')
    saveDraft('u9', '给小明')
    clearDraft('u8')

    expect(readDraft('u9')).toBe('给小明')
  })

  // --- 账号隔离(报告 §S11 / issue #714 验收 2–6)---

  it('未绑定账号(未登录)时读回空串、写入直接丢弃', () => {
    expect(draftAccountId()).toBeNull()
    expect(readDraft('u8')).toBe('')

    saveDraft('u8', '没登录时的字')

    expect(localStorage.length).toBe(0)
    expect(readDraft('u8')).toBe('')
  })

  it('共用浏览器换号:B 看不到 A 与同一对端的草稿(验收 2)', () => {
    bindDraftAccount(A)
    saveDraft('u8', 'A 没说完的话')

    // 退出登录 → 会话重置(镜像清空、解绑)
    resetDrafts()
    bindDraftAccount(B)

    expect(readDraft('u8')).toBe('')
    expect(hasDraft('u8')).toBe(false)
    // 磁盘上属于 A 的键没被动过
    expect(stored(A, 'u8')).toBe('A 没说完的话')
  })

  it('回到原账号:草稿还在(验收 3)', () => {
    bindDraftAccount(A)
    saveDraft('u8', 'A 没说完的话')

    resetDrafts()
    bindDraftAccount(B)
    saveDraft('u8', 'B 自己写的')

    resetDrafts()
    bindDraftAccount(A)

    expect(readDraft('u8')).toBe('A 没说完的话')
    // B 的草稿也在,两个人各存各的
    expect(stored(B, 'u8')).toBe('B 自己写的')
  })

  it('旧格式键在绑定账号时被删掉,并留下标记位(验收 4)', () => {
    localStorage.setItem('chat_draft:u9', '老格式')
    localStorage.setItem('chat_draft:u8', '另一条老格式')

    bindDraftAccount(A)

    expect(localStorage.getItem('chat_draft:u9')).toBeNull()
    expect(localStorage.getItem('chat_draft:u8')).toBeNull()
    // 标记位:存在即「这个账号已清理过」,值是可排查的 ISO-8601 时间戳
    const marker = localStorage.getItem(migratedKey(A))
    expect(marker).not.toBeNull()
    expect(Number.isNaN(Date.parse(marker as string))).toBe(false)
  })

  it('旧键清理不动新格式键(带账号归属的二段键)', () => {
    localStorage.setItem(draftKey(B, 'u9'), 'B 的草稿')

    bindDraftAccount(A)

    expect(stored(B, 'u9')).toBe('B 的草稿')
  })

  it('每个账号只扫一次:已有标记位就不再清理,也不重复写标记位', () => {
    localStorage.setItem(migratedKey(A), '2026-12-13T00:00:00.000Z')
    localStorage.setItem('chat_draft:u9', '标记位之后才冒出来的老键')

    bindDraftAccount(A)

    expect(localStorage.getItem('chat_draft:u9')).toBe('标记位之后才冒出来的老键')
    expect(localStorage.getItem(migratedKey(A))).toBe('2026-12-13T00:00:00.000Z')
  })

  it('清理标记位按账号各记一份:清了 A 不等于清了 B', () => {
    bindDraftAccount(A)
    localStorage.setItem('chat_draft:u9', '老格式')

    bindDraftAccount(B)

    expect(localStorage.getItem('chat_draft:u9')).toBeNull()
    expect(localStorage.getItem(migratedKey(B))).not.toBeNull()
  })

  it('被顶下线(会话重置)清空镜像,但磁盘上的草稿保留(验收 5)', () => {
    bindDraftAccount(A)
    saveDraft('u8', '被打断的话')

    resetDrafts()

    expect(readDraft('u8')).toBe('')
    expect(draftAccountId()).toBeNull()
    expect(stored(A, 'u8')).toBe('被打断的话')
  })

  it('多标签页同账号:别的窗口写的草稿,镜像里没有也能读到(验收 6)', () => {
    bindDraftAccount(A)
    // 另一个标签页写的就是同一个键(同账号同对端)
    localStorage.setItem(draftKey(A, 'u42'), '别的窗口写的')

    expect(readDraft('u42')).toBe('别的窗口写的')
    expect(hasDraft('u42')).toBe(true)
  })

  it('迟到的防抖写入(换号后才落地)直接丢弃,不写进新账号的键', () => {
    bindDraftAccount(A)
    const epoch = draftEpoch()

    // 排期之后退出并换号
    resetDrafts()
    bindDraftAccount(B)

    saveDraft('u8', 'A 打的字', epoch)

    expect(stored(B, 'u8')).toBeNull()
    expect(stored(A, 'u8')).toBeNull()
    expect(readDraft('u8')).toBe('')
  })

  it('代次没变时带代次的写入照常落盘(不是把所有写入都丢掉)', () => {
    bindDraftAccount(A)
    const epoch = draftEpoch()

    saveDraft('u8', '正常落地', epoch)

    expect(stored(A, 'u8')).toBe('正常落地')
  })

  it('同账号重复绑定是幂等的:不清掉本会话写过的镜像', () => {
    bindDraftAccount(A)
    saveDraft('u8', '静默登录前的字')

    bindDraftAccount(A)

    expect(readDraft('u8')).toBe('静默登录前的字')
  })
})
