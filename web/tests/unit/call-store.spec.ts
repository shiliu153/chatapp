import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  setCallCredentialFetcher,
  setCallMediaFactory,
  useCallStore,
} from '@/call/callStore'
import { CALL_TEXT } from '@/call/types'
import type {
  CallMediaCallbacks,
  CallMediaEngine,
  CallPeerSession,
  TurnCredentials,
} from '@/call/types'
import { setImClientFactory } from '@/im/client'
import type { CallEndReason, ImClient, ImEvent } from '@/im/types'
import { useChatStore } from '@/stores/chat'
import { freshPinia } from '../support/pinia'

const CREDS: TurnCredentials = {
  urls: ['turn:turn.test:3478?transport=udp'],
  username: '1720007200:u7',
  credential: 'base64-secret',
  ttl: 7200,
}

const INCOMING_ID = '0123456789abcdef0123456789abcdef'

class FakePeer implements CallPeerSession {
  createOffer = vi.fn(async (): Promise<string> => 'offer-sdp')
  createAnswer = vi.fn(async (_offerSdp: string): Promise<string> => 'answer-sdp')
  acceptAnswer = vi.fn(async (_answerSdp: string): Promise<void> => {})
  addIceCandidate = vi.fn(async (_candidate: Record<string, unknown>): Promise<void> => {})
  setMuted = vi.fn((muted: boolean): void => {
    this.muted = muted
  })
  dispose = vi.fn((): void => {})
  muted = false
}

class FakeMedia implements CallMediaEngine {
  requestMicrophone = vi.fn(async (): Promise<void> => {
    if (this.micError) throw this.micError
  })
  createPeer = vi.fn(
    (credentials: TurnCredentials, callbacks: CallMediaCallbacks): CallPeerSession => {
      this.credentials = credentials
      this.callbacks = callbacks
      const peer = new FakePeer()
      this.peer = peer
      return peer
    },
  )
  disposeMicrophone = vi.fn((): void => {})
  micError: unknown = null
  credentials: TurnCredentials | null = null
  callbacks: CallMediaCallbacks | null = null
  peer: FakePeer | null = null
}

class FakeImClient {
  listeners: ((event: ImEvent) => void)[] = []
  calls = {
    invite: [] as Array<{ peerId: string; callId: string }>,
    accept: [] as string[],
    reject: [] as string[],
    cancel: [] as string[],
    end: [] as string[],
    signal: [] as Array<{ callId: string; signal: Record<string, unknown> }>,
  }
  inviteImpl: (() => Promise<void> | void) | null = null
  acceptImpl: (() => Promise<void> | void) | null = null
  onEvent(listener: (event: ImEvent) => void): void {
    this.listeners.push(listener)
  }
  emit(event: ImEvent): void {
    for (const listener of [...this.listeners]) listener(event)
  }
  async inviteCall(peerId: string, callId: string): Promise<void> {
    this.calls.invite.push({ peerId, callId })
    if (this.inviteImpl) await this.inviteImpl()
  }
  async acceptCall(callId: string): Promise<void> {
    this.calls.accept.push(callId)
    if (this.acceptImpl) await this.acceptImpl()
  }
  async rejectCall(callId: string): Promise<void> {
    this.calls.reject.push(callId)
  }
  async cancelCall(callId: string): Promise<void> {
    this.calls.cancel.push(callId)
  }
  async endCall(callId: string): Promise<void> {
    this.calls.end.push(callId)
  }
  sendCallSignal(callId: string, signal: Record<string, unknown>): void {
    this.calls.signal.push({ callId, signal })
  }
}

function deferred<T = void>() {
  let resolve!: (value: T | PromiseLike<T>) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

let media: FakeMedia
let client: FakeImClient
let store: ReturnType<typeof useCallStore>
let credentialFailure: Error | null
let credentialCalls: number
let secureDescriptor: PropertyDescriptor | undefined
let visibilityDescriptor: PropertyDescriptor | undefined

function setVisibility(state: DocumentVisibilityState): void {
  Object.defineProperty(document, 'visibilityState', { value: state, configurable: true })
}

async function flush(rounds = 12): Promise<void> {
  for (let i = 0; i < rounds; i += 1) await Promise.resolve()
}

async function startOutgoing(): Promise<string> {
  await store.startCall('u2')
  await flush()
  expect(store.phase).toBe('ringingOut')
  const last = client.calls.invite[client.calls.invite.length - 1]
  expect(last).toBeTruthy()
  return last.callId
}

async function answerOutgoing(id: string): Promise<void> {
  client.emit({ type: 'callAnswered', callId: id, peer: 'u2' })
  await flush()
}

async function connectOutgoing(): Promise<string> {
  const id = await startOutgoing()
  await answerOutgoing(id)
  expect(store.phase).toBe('connecting')
  media.callbacks?.onConnectionState('connected')
  await flush()
  expect(store.phase).toBe('inCall')
  return id
}

function emitIncoming(id = INCOMING_ID, from = 'u3'): void {
  client.emit({
    type: 'callIncoming',
    callId: id,
    from,
    fromProfile: { nickname: '小九', avatar: 'http://cdn/avatar/u3.jpg' },
    ts: Date.now(),
  })
}

function emitSignal(id: string, signal: Record<string, unknown>): void {
  client.emit({ type: 'callSignal', callId: id, signal })
}

beforeEach(() => {
  vi.useFakeTimers()
  secureDescriptor = Object.getOwnPropertyDescriptor(window, 'isSecureContext')
  Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true })
  visibilityDescriptor = Object.getOwnPropertyDescriptor(document, 'visibilityState')
  setVisibility('visible')
  vi.stubGlobal('RTCPeerConnection', class {})
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: vi.fn() } })
  media = new FakeMedia()
  client = new FakeImClient()
  credentialFailure = null
  credentialCalls = 0
  setCallMediaFactory(() => media)
  setCallCredentialFetcher(async () => {
    credentialCalls += 1
    if (credentialFailure) throw credentialFailure
    return CREDS
  })
  setImClientFactory(() => client as unknown as ImClient)
  freshPinia()
  store = useCallStore()
  store.attach(client as unknown as ImClient)
})

afterEach(() => {
  store.detach()
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  if (secureDescriptor) {
    Object.defineProperty(window, 'isSecureContext', secureDescriptor)
  } else {
    delete (window as unknown as Record<string, unknown>).isSecureContext
  }
  if (visibilityDescriptor) {
    Object.defineProperty(document, 'visibilityState', visibilityDescriptor)
  } else {
    delete (document as unknown as Record<string, unknown>).visibilityState
  }
})

describe('useCallStore 主叫 / 被叫主流程', () => {
  it('主叫全流程: 权限→凭证→invite→answered→offer/answer/candidate→inCall→挂断清理', async () => {
    const id = await startOutgoing()
    expect(id).toMatch(/^[0-9a-f]{32}$/)
    expect(store.direction).toBe('outgoing')
    expect(store.peerId).toBe('u2')
    expect(store.callId).toBe(id)
    expect(media.requestMicrophone).toHaveBeenCalledTimes(1)
    expect(credentialCalls).toBe(1)
    expect(client.calls.invite).toEqual([{ peerId: 'u2', callId: id }])
    expect(media.peer).toBeNull()

    await answerOutgoing(id)
    expect(store.phase).toBe('connecting')
    expect(media.peer).not.toBeNull()
    expect(media.credentials).toEqual(CREDS)
    expect(media.peer?.createOffer).toHaveBeenCalledTimes(1)
    expect(client.calls.signal).toContainEqual({
      callId: id,
      signal: { kind: 'offer', sdp: 'offer-sdp' },
    })

    emitSignal(id, { kind: 'answer', sdp: 'peer-answer' })
    await flush()
    expect(media.peer?.acceptAnswer).toHaveBeenCalledWith('peer-answer')

    const remoteCandidate = { candidate: 'candidate:remote', sdpMid: '0', sdpMLineIndex: 0 }
    emitSignal(id, { kind: 'candidate', candidate: remoteCandidate })
    await flush()
    expect(media.peer?.addIceCandidate).toHaveBeenCalledWith(remoteCandidate)

    const localCandidate = { candidate: 'candidate:local', sdpMid: '0', sdpMLineIndex: 0 }
    media.callbacks?.onIceCandidate(localCandidate)
    expect(client.calls.signal).toContainEqual({
      callId: id,
      signal: { kind: 'candidate', candidate: localCandidate },
    })

    const remote = { id: 'remote-stream' } as unknown as MediaStream
    media.callbacks?.onRemoteStream(remote)
    expect(store.remoteStream).toBe(remote)

    const before = Date.now()
    media.callbacks?.onConnectionState('connected')
    await flush()
    expect(store.phase).toBe('inCall')
    expect(store.connectedAt).toBe(before)
    expect(store.elapsedSeconds).toBe(0)
    await vi.advanceTimersByTimeAsync(2500)
    expect(store.elapsedSeconds).toBe(2)

    store.toggleMute()
    expect(store.muted).toBe(true)
    expect(media.peer?.setMuted).toHaveBeenLastCalledWith(true)
    store.toggleMute()
    expect(store.muted).toBe(false)
    expect(media.peer?.setMuted).toHaveBeenLastCalledWith(false)

    store.hangUp()
    await flush()
    expect(store.phase).toBe('ended')
    expect(store.endReason).toBe('hangup')
    expect(store.errorText).toBe(CALL_TEXT.ended)
    expect(client.calls.end).toContain(id)
    expect(media.peer?.dispose).toHaveBeenCalledTimes(1)
    expect(media.disposeMicrophone).toHaveBeenCalledTimes(1)
    expect(store.remoteStream).toBeNull()
    expect(store.muted).toBe(false)
    await vi.advanceTimersByTimeAsync(60_000)
    expect(store.phase).toBe('ended')
    expect(store.elapsedSeconds).toBe(0)

    store.dismiss()
    expect(store.phase).toBe('idle')
    expect(store.callId).toBe('')
    expect(store.errorText).toBe('')
    expect(store.endReason).toBeNull()
  })

  it('被叫接听: offer 早于 accept ack 时缓存, ack 后进入 connecting 并 createAnswer/回 answer', async () => {
    emitIncoming()
    expect(store.phase).toBe('incoming')
    expect(store.callId).toBe(INCOMING_ID)
    expect(store.peerId).toBe('u3')
    expect(store.peerProfile).toEqual({ nickname: '小九', avatar: 'http://cdn/avatar/u3.jpg' })
    expect(store.direction).toBe('incoming')

    const ack = deferred()
    client.acceptImpl = () => ack.promise
    const accepting = store.accept()
    await flush()
    expect(client.calls.accept).toEqual([INCOMING_ID])
    expect(media.requestMicrophone).toHaveBeenCalledTimes(1)
    expect(credentialCalls).toBe(1)
    expect(media.peer).not.toBeNull()
    expect(store.phase).toBe('incoming')

    // offer 与 candidate 都早于 accept ack 到达:先缓存,不得丢帧或提前 createAnswer
    emitSignal(INCOMING_ID, { kind: 'offer', sdp: 'caller-offer' })
    const earlyCandidate = { candidate: 'candidate:early', sdpMid: '0', sdpMLineIndex: 0 }
    emitSignal(INCOMING_ID, { kind: 'candidate', candidate: earlyCandidate })
    await flush()
    expect(media.peer?.createAnswer).not.toHaveBeenCalled()
    expect(media.peer?.addIceCandidate).not.toHaveBeenCalled()

    ack.resolve()
    await accepting
    await flush()
    expect(store.phase).toBe('connecting')
    expect(media.peer?.createAnswer).toHaveBeenCalledWith('caller-offer')
    expect(client.calls.signal).toContainEqual({
      callId: INCOMING_ID,
      signal: { kind: 'answer', sdp: 'answer-sdp' },
    })
    expect(media.peer?.addIceCandidate).toHaveBeenCalledWith(earlyCandidate)

    media.callbacks?.onConnectionState('connected')
    await flush()
    expect(store.phase).toBe('inCall')
  })

  it('被叫拒绝: 发 call_reject, 进入 ended, 之后重复拒绝与定时器均无效', async () => {
    emitIncoming()
    store.reject()
    await flush()
    expect(store.phase).toBe('ended')
    expect(store.endReason).toBe('rejected')
    expect(store.errorText).toBe(CALL_TEXT.rejected)
    expect(client.calls.reject).toEqual([INCOMING_ID])
    await vi.advanceTimersByTimeAsync(60_000)
    expect(store.phase).toBe('ended')
    expect(store.errorText).toBe(CALL_TEXT.rejected)
    store.reject()
    expect(client.calls.reject).toHaveLength(1)
  })

  it('主叫取消: 发 call_cancel、释放麦克风并进入 ended', async () => {
    const id = await startOutgoing()
    expect(media.peer).toBeNull()
    store.cancel()
    await flush()
    expect(store.phase).toBe('ended')
    expect(store.endReason).toBe('cancelled')
    expect(store.errorText).toBe(CALL_TEXT.cancelled)
    expect(client.calls.cancel).toEqual([id])
    expect(media.disposeMicrophone).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(60_000)
    expect(store.phase).toBe('ended')
    expect(store.errorText).toBe(CALL_TEXT.cancelled)
  })
})

describe('useCallStore 失败路径', () => {
  it('权限失败: 主叫回 idle 并提示需要麦克风权限, 不取凭证/不邀请', async () => {
    media.micError = new Error('NotAllowedError')
    await store.startCall('u2')
    await flush()
    expect(store.phase).toBe('idle')
    expect(store.errorText).toBe(CALL_TEXT.micPermission)
    expect(store.callId).toBe('')
    expect(credentialCalls).toBe(0)
    expect(client.calls.invite).toHaveLength(0)
    expect(media.disposeMicrophone).toHaveBeenCalled()
  })

  it('权限失败: 被叫发 call_reject 并回 idle', async () => {
    emitIncoming()
    media.micError = new Error('NotAllowedError')
    await store.accept()
    await flush()
    expect(store.phase).toBe('idle')
    expect(store.errorText).toBe(CALL_TEXT.micPermissionForAccept)
    expect(client.calls.accept).toHaveLength(0)
    expect(client.calls.reject).toEqual([INCOMING_ID])
    expect(media.peer).toBeNull()
    expect(media.disposeMicrophone).toHaveBeenCalled()
  })

  it('凭证失败: 主叫回 idle 并释放麦克风; 被叫发 reject 并回 idle', async () => {
    credentialFailure = new Error('turn 503')
    await store.startCall('u2')
    await flush()
    expect(store.phase).toBe('idle')
    expect(store.errorText).toBe(CALL_TEXT.connectFailed)
    expect(client.calls.invite).toHaveLength(0)
    expect(media.disposeMicrophone).toHaveBeenCalledTimes(1)

    credentialFailure = null
    emitIncoming()
    credentialFailure = new Error('turn 503')
    await store.accept()
    await flush()
    expect(store.phase).toBe('idle')
    expect(store.errorText).toBe(CALL_TEXT.connectFailed)
    expect(client.calls.accept).toHaveLength(0)
    expect(client.calls.reject).toEqual([INCOMING_ID])
    expect(media.peer).toBeNull()
  })

  it('环境不支持或目标是自己时不申请麦克风也不发 invite', async () => {
    store.supported = false
    await store.startCall('u2')
    expect(store.errorText).toBe(CALL_TEXT.unsupported)
    expect(media.requestMicrophone).not.toHaveBeenCalled()
    expect(client.calls.invite).toHaveLength(0)

    store.supported = true
    useChatStore().selfImId = 'u7'
    await store.startCall('u7')
    expect(store.errorText).toBe('不能呼叫自己')
    expect(media.requestMicrophone).not.toHaveBeenCalled()
  })

  it('邀请 ack 5 秒超时: 显示操作失败并清理本地状态', async () => {
    client.inviteImpl = () => new Promise<void>(() => {})
    const pending = store.startCall('u2')
    await flush()
    expect(store.phase).toBe('inviting')
    expect(client.calls.invite).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(5000)
    await pending
    await flush()
    expect(store.phase).toBe('idle')
    expect(store.errorText).toBe(CALL_TEXT.actionFailed)
    expect(store.callId).toBe('')
    expect(media.disposeMicrophone).toHaveBeenCalled()
  })

  it('接听 ack 5 秒超时: 发 rejectCall 并回 idle', async () => {
    emitIncoming()
    client.acceptImpl = () => new Promise<void>(() => {})
    const pending = store.accept()
    await flush()
    expect(store.phase).toBe('incoming')
    await vi.advanceTimersByTimeAsync(5000)
    await pending
    await flush()
    expect(store.phase).toBe('idle')
    expect(store.errorText).toBe(CALL_TEXT.actionFailed)
    expect(client.calls.reject).toEqual([INCOMING_ID])
    expect(media.disposeMicrophone).toHaveBeenCalled()
  })

  it('connecting 20 秒未 connected: 发 call_end、释放媒体并进入 ended', async () => {
    const id = await startOutgoing()
    await answerOutgoing(id)
    expect(store.phase).toBe('connecting')
    await vi.advanceTimersByTimeAsync(19_999)
    expect(store.phase).toBe('connecting')
    await vi.advanceTimersByTimeAsync(1)
    await flush()
    expect(store.phase).toBe('ended')
    expect(store.endReason).toBe('timeout')
    expect(store.errorText).toBe(CALL_TEXT.connectFailed)
    expect(client.calls.end).toEqual([id])
    expect(media.peer?.dispose).toHaveBeenCalledTimes(1)
    expect(media.disposeMicrophone).toHaveBeenCalledTimes(1)
  })

  it('connectionState failed: 建连中/通话中分别按建连失败/连接断开结束并发 call_end', async () => {
    const id = await startOutgoing()
    await answerOutgoing(id)
    media.callbacks?.onConnectionState('failed')
    await flush()
    expect(store.phase).toBe('ended')
    expect(store.errorText).toBe(CALL_TEXT.connectFailed)
    expect(client.calls.end).toEqual([id])

    // 新的一通已接听后连接失败
    store.dismiss()
    const second = await connectOutgoing()
    media.callbacks?.onConnectionState('failed')
    await flush()
    expect(store.phase).toBe('ended')
    expect(store.endReason).toBe('peer_disconnected')
    expect(store.errorText).toBe(CALL_TEXT.peerDisconnected)
    expect(client.calls.end).toContain(second)
  })
})

describe('useCallStore 权限/邀请阶段竞态', () => {
  it('权限申请期间标签页隐藏: 授权返回后释放旧引擎麦克风且不再 invite/取凭证', async () => {
    const gate = deferred()
    media.requestMicrophone.mockImplementationOnce(async () => {
      await gate.promise
    })
    const pending = store.startCall('u2')
    await flush()
    expect(store.phase).toBe('inviting')
    expect(media.requestMicrophone).toHaveBeenCalledTimes(1)

    setVisibility('hidden')
    document.dispatchEvent(new Event('visibilitychange'))
    await flush()
    expect(store.phase).toBe('idle')
    expect(media.disposeMicrophone).toHaveBeenCalledTimes(1)

    gate.resolve()
    await pending
    await flush()
    expect(media.disposeMicrophone.mock.calls.length).toBeGreaterThanOrEqual(2)
    expect(credentialCalls).toBe(0)
    expect(client.calls.invite).toHaveLength(0)
    expect(store.phase).toBe('idle')
  })

  it('inviting 阶段取消: 发 call_cancel 并进入 ended, 后续 invite ack 不改状态', async () => {
    const ack = deferred()
    client.inviteImpl = () => ack.promise
    const pending = store.startCall('u2')
    await flush()
    expect(store.phase).toBe('inviting')
    expect(store.callId).toMatch(/^[0-9a-f]{32}$/)
    const id = store.callId

    store.hangUp()
    await flush()
    expect(store.phase).toBe('ended')
    expect(store.endReason).toBe('cancelled')
    expect(store.errorText).toBe(CALL_TEXT.cancelled)
    expect(client.calls.cancel).toEqual([id])
    expect(media.disposeMicrophone).toHaveBeenCalled()

    ack.resolve()
    await pending
    await flush()
    expect(store.phase).toBe('ended')
    expect(store.endReason).toBe('cancelled')
    expect(media.peer).toBeNull()
  })
})

describe('useCallStore 远端结束、超时兜底与幂等', () => {
  const cases: Array<[CallEndReason, 'outgoing' | 'incoming', string]> = [
    ['rejected', 'outgoing', CALL_TEXT.rejectedByPeer],
    ['cancelled', 'outgoing', CALL_TEXT.cancelledByPeer],
    ['answered_elsewhere', 'outgoing', CALL_TEXT.answeredElsewhere],
    ['timeout', 'outgoing', CALL_TEXT.notAnswered],
    ['timeout', 'incoming', CALL_TEXT.missed],
    ['peer_disconnected', 'outgoing', CALL_TEXT.peerDisconnected],
    ['blocked', 'outgoing', CALL_TEXT.blocked],
    ['hangup', 'outgoing', CALL_TEXT.hangup],
  ]

  it.each(cases)('callEnded %s (%s) 映射为「%s」并释放媒体', async (reason, dir, text) => {
    if (dir === 'outgoing') {
      const id = await startOutgoing()
      client.emit({ type: 'callEnded', callId: id, reason })
      await flush()
      expect(client.calls.invite[0].callId).toBe(id)
      expect(media.disposeMicrophone).toHaveBeenCalled()
    } else {
      emitIncoming()
      client.emit({ type: 'callEnded', callId: INCOMING_ID, reason })
      await flush()
    }
    expect(store.phase).toBe('ended')
    expect(store.endReason).toBe(reason)
    expect(store.errorText).toBe(text)
  })

  it('未知 reason 归一成 hangup; 重复 callEnded 幂等; 未知 callId 忽略', async () => {
    const id = await startOutgoing()
    const unknownId = 'f'.repeat(32)
    client.emit({ type: 'callEnded', callId: unknownId, reason: 'rejected' })
    await flush()
    expect(store.phase).toBe('ringingOut')
    expect(media.disposeMicrophone).not.toHaveBeenCalled()

    client.emit({ type: 'callEnded', callId: id, reason: 'rejected' })
    await flush()
    expect(store.phase).toBe('ended')
    expect(store.endReason).toBe('rejected')
    expect(store.errorText).toBe(CALL_TEXT.rejectedByPeer)
    const disposed = media.disposeMicrophone.mock.calls.length
    client.emit({ type: 'callEnded', callId: id, reason: 'hangup' })
    await flush()
    expect(store.endReason).toBe('rejected')
    expect(store.errorText).toBe(CALL_TEXT.rejectedByPeer)
    expect(media.disposeMicrophone.mock.calls.length).toBe(disposed)

    store.dismiss()
    const second = await startOutgoing()
    client.emit({ type: 'callEnded', callId: second, reason: 'weird' as CallEndReason })
    await flush()
    expect(store.phase).toBe('ended')
    expect(store.endReason).toBe('hangup')
    expect(store.errorText).toBe(CALL_TEXT.hangup)
  })

  it('ringingOut 35 秒本地保险计时: 提示对方未接听并清理媒体', async () => {
    const id = await startOutgoing()
    expect(id).toHaveLength(32)
    await vi.advanceTimersByTimeAsync(34_999)
    expect(store.phase).toBe('ringingOut')
    await vi.advanceTimersByTimeAsync(1)
    await flush()
    expect(store.phase).toBe('ended')
    expect(store.endReason).toBe('timeout')
    expect(store.errorText).toBe(CALL_TEXT.notAnswered)
    expect(media.disposeMicrophone).toHaveBeenCalled()
    expect(client.calls.cancel).toHaveLength(0)
    expect(client.calls.end).toHaveLength(0)
  })

  it('incoming 35 秒本地保险计时: 提示未接听并进入 ended', async () => {
    emitIncoming()
    await vi.advanceTimersByTimeAsync(35_000)
    await flush()
    expect(store.phase).toBe('ended')
    expect(store.endReason).toBe('timeout')
    expect(store.errorText).toBe(CALL_TEXT.missed)
  })

  it('ringingOut 静音后再接听: peer 创建时同步 muted 状态', async () => {
    const id = await startOutgoing()
    store.toggleMute()
    expect(store.muted).toBe(true)
    await answerOutgoing(id)
    expect(media.peer?.setMuted).toHaveBeenCalledWith(true)
  })
})

describe('useCallStore 隐藏标签页、页面卸载与 detach', () => {
  it('通话中标签页隐藏: 发 call_end、释放麦克风并回到 idle 保留提示文案', async () => {
    const id = await connectOutgoing()
    setVisibility('hidden')
    document.dispatchEvent(new Event('visibilitychange'))
    await flush()
    expect(store.phase).toBe('idle')
    expect(store.errorText).toBe(CALL_TEXT.ended)
    expect(store.callId).toBe('')
    expect(client.calls.end).toContain(id)
    expect(media.peer?.dispose).toHaveBeenCalled()
    expect(media.disposeMicrophone).toHaveBeenCalled()
  })

  it('响铃中/来电中标签页隐藏: 分别 cancelCall / rejectCall 并回到 idle', async () => {
    const id = await startOutgoing()
    setVisibility('hidden')
    document.dispatchEvent(new Event('visibilitychange'))
    await flush()
    expect(store.phase).toBe('idle')
    expect(store.errorText).toBe(CALL_TEXT.cancelled)
    expect(client.calls.cancel).toEqual([id])
    expect(media.disposeMicrophone).toHaveBeenCalled()

    setVisibility('visible')
    emitIncoming()
    expect(store.phase).toBe('incoming')
    setVisibility('hidden')
    document.dispatchEvent(new Event('visibilitychange'))
    await flush()
    expect(store.phase).toBe('idle')
    expect(store.errorText).toBe(CALL_TEXT.rejected)
    expect(client.calls.reject).toContain(INCOMING_ID)
  })

  it('隐藏标签页收到 callIncoming: 立即自动 reject 并忽略(不进入 incoming)', async () => {
    setVisibility('hidden')
    emitIncoming()
    await flush()
    expect(store.phase).toBe('idle')
    expect(client.calls.reject).toEqual([INCOMING_ID])
    await vi.advanceTimersByTimeAsync(60_000)
    expect(store.phase).toBe('idle')

    setVisibility('visible')
    const nextId = 'b'.repeat(32)
    emitIncoming(nextId, 'u4')
    expect(store.phase).toBe('incoming')
    expect(store.callId).toBe(nextId)
  })

  it('pagehide 尽力结束通话并释放媒体', async () => {
    const id = await connectOutgoing()
    window.dispatchEvent(new Event('pagehide'))
    await flush()
    expect(store.phase).toBe('idle')
    expect(client.calls.end).toContain(id)
    expect(media.peer?.dispose).toHaveBeenCalled()
    expect(media.disposeMicrophone).toHaveBeenCalled()
  })

  it('detach 解绑可见性监听并忽略后续事件', async () => {
    store.detach()
    expect(store.phase).toBe('idle')
    emitIncoming()
    await flush()
    expect(store.phase).toBe('idle')
    setVisibility('hidden')
    document.dispatchEvent(new Event('visibilitychange'))
    expect(client.calls.reject).toHaveLength(0)
  })
})
