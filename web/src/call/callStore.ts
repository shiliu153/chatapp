/**
 * Web 全局语音通话状态机(2026-12-31 计划 Task 7)。
 *
 * 放在根级组件(CallOverlay)订阅的 Pinia store 里:IM 事件、权限、TURN 凭证、
 * 媒体生命周期、超时与隐藏标签页清理都只在这里发生,聊天页只负责触发 startCall。
 * 测试通过 `setCallMediaFactory` / `setCallCredentialFetcher` 注入假实现。
 */
import { defineStore } from 'pinia'
import { ref, shallowRef } from 'vue'
import { fetchTurnCredentials } from '@/api/call'
import { useChatStore } from '@/stores/chat'
import type { CallEndReason, CallPeerProfile, ImClient, ImEvent } from '@/im/types'
import { CallMediaUnsupportedError, isCallSupported, webCallMedia } from './media'
import {
  CALL_TEXT,
  callEndedText,
  normalizeEndReason,
  type CallDirection,
  type CallMediaCallbacks,
  type CallMediaEngine,
  type CallPeerSession,
  type CallPhase,
  type TurnCredentials,
} from './types'

/** 测试可替换依赖:真实默认是 `webCallMedia` 与 `fetchTurnCredentials`。 */
let mediaFactory: () => CallMediaEngine = () => webCallMedia
let credentialFetcher: () => Promise<TurnCredentials> = fetchTurnCredentials

export function setCallMediaFactory(factory: () => CallMediaEngine): void {
  mediaFactory = factory
}

export function setCallCredentialFetcher(fetcher: () => Promise<TurnCredentials>): void {
  credentialFetcher = fetcher
}

/** 控制帧等 ack 的超时(客户端 `SelfImClient` 内也有 5 秒兜底;store 侧再兜一次便于假客户端测试)。 */
const ACK_TIMEOUT_MS = 5000
/** 响铃本地保险(服务端 30 秒超时;客户端多等 5 秒兜底)。 */
const RING_TIMEOUT_MS = 35000
/** 接听后建连超时(20 秒内未 connected 就发 call_end 并结束)。 */
const CONNECT_TIMEOUT_MS = 20000

function withAckTimeout<T>(promise: Promise<T>): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    let settled = false
    const timer = setTimeout(() => {
      if (settled) return
      settled = true
      reject(new Error(CALL_TEXT.actionFailed))
    }, ACK_TIMEOUT_MS)
    promise.then(
      (value) => {
        if (settled) return
        settled = true
        clearTimeout(timer)
        resolve(value)
      },
      (error: unknown) => {
        if (settled) return
        settled = true
        clearTimeout(timer)
        reject(error)
      },
    )
  })
}

function generateCallId(): string {
  const bytes = new Uint8Array(16)
  const api = globalThis.crypto
  if (!api || typeof api.getRandomValues !== 'function') {
    throw new Error('无法生成通话标识')
  }
  api.getRandomValues(bytes)
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
}

interface IncomingInput {
  callId: string
  from: string
  fromProfile?: CallPeerProfile | null
  ts?: number
}

interface AnsweredInput {
  callId: string
  peer?: string
}

interface SignalInput {
  callId: string
  signal: Record<string, unknown>
}

interface EndedInput {
  callId: string
  reason: CallEndReason | string
}

export const useCallStore = defineStore('call', () => {
  const phase = ref<CallPhase>('idle')
  const callId = ref('')
  const peerId = ref('')
  const peerProfile = ref<CallPeerProfile | null>(null)
  const direction = ref<CallDirection | null>(null)
  const endReason = ref<CallEndReason | null>(null)
  const errorText = ref('')
  const muted = ref(false)
  const connectedAt = ref<number | null>(null)
  const elapsedSeconds = ref(0)
  // 原生 MediaStream 不能被 Vue 深度代理(方法和内部槽会失效/失去引用同一性)
  const remoteStream = shallowRef<MediaStream | null>(null)
  const supported = ref(isCallSupported())

  let client: ImClient | null = null
  let attachedClient: ImClient | null = null
  let media: CallMediaEngine | null = null
  let peer: CallPeerSession | null = null
  let credentials: TurnCredentials | null = null
  let ringTimer: ReturnType<typeof setTimeout> | null = null
  let connectTimer: ReturnType<typeof setTimeout> | null = null
  let elapsedTimer: ReturnType<typeof setInterval> | null = null
  let starting = false
  let accepting = false
  let listenersBound = false
  /** 递增代际:每次开始/结束/清理都推进,异步回调回来时代际不同就丢弃。 */
  let epoch = 0
  const pendingSignals = new Map<string, Record<string, unknown>[]>()
  let signalDraining = false
  const subscribedClients = new WeakSet<ImClient>()

  function clearRingTimer(): void {
    if (ringTimer) clearTimeout(ringTimer)
    ringTimer = null
  }

  function clearConnectTimer(): void {
    if (connectTimer) clearTimeout(connectTimer)
    connectTimer = null
  }

  function clearElapsedTimer(): void {
    if (elapsedTimer) clearInterval(elapsedTimer)
    elapsedTimer = null
  }

  function clearTimers(): void {
    clearRingTimer()
    clearConnectTimer()
    clearElapsedTimer()
  }

  function disposePeer(): void {
    if (!peer) return
    try {
      peer.dispose()
    } catch {
      // 释放路径吞异常:不能让一个坏掉的 PeerConnection 卡住挂断
    }
    peer = null
  }

  function releaseCallResources(): void {
    clearTimers()
    disposePeer()
    if (media) {
      try {
        media.disposeMicrophone()
      } catch {
        // 同上:清理尽力而为
      }
      media = null
    }
    credentials = null
    pendingSignals.clear()
    muted.value = false
    connectedAt.value = null
    elapsedSeconds.value = 0
    remoteStream.value = null
  }

  function idleState(notice = '', reason: CallEndReason | null = null): void {
    phase.value = 'idle'
    callId.value = ''
    peerId.value = ''
    peerProfile.value = null
    direction.value = null
    endReason.value = reason
    errorText.value = notice
    muted.value = false
    connectedAt.value = null
    elapsedSeconds.value = 0
    remoteStream.value = null
  }

  function ensureMedia(): CallMediaEngine {
    if (!media) media = mediaFactory()
    return media
  }


  function finishCallLocally(
    id: string,
    action: 'end' | 'cancel' | 'reject',
    reason: CallEndReason,
    text: string,
    nextPhase: 'ended' | 'idle',
  ): void {
    if (!id || callId.value !== id) return
    const activeClient = client
    epoch += 1
    releaseCallResources()
    endReason.value = reason
    errorText.value = text
    if (nextPhase === 'idle') {
      phase.value = 'idle'
      callId.value = ''
      peerId.value = ''
      peerProfile.value = null
      direction.value = null
    } else {
      phase.value = 'ended'
    }
    if (activeClient) {
      try {
        const pending =
          action === 'end'
            ? activeClient.endCall(id)
            : action === 'cancel'
              ? activeClient.cancelCall(id)
              : activeClient.rejectCall(id)
        void Promise.resolve(pending).catch(() => {})
      } catch {
        // 同步抛错也不阻塞本地清理
      }
    }
  }

  function startRingTimer(): void {
    clearRingTimer()
    ringTimer = setTimeout(() => {
      ringTimer = null
      if (phase.value !== 'ringingOut' && phase.value !== 'incoming') return
      const dir = direction.value
      epoch += 1
      releaseCallResources()
      phase.value = 'ended'
      endReason.value = 'timeout'
      errorText.value = dir === 'incoming' ? CALL_TEXT.missed : CALL_TEXT.notAnswered
    }, RING_TIMEOUT_MS)
  }

  function startConnectTimer(): void {
    clearConnectTimer()
    connectTimer = setTimeout(() => {
      connectTimer = null
      if (phase.value !== 'connecting' || !callId.value) return
      const id = callId.value
      finishCallLocally(id, 'end', 'timeout', CALL_TEXT.connectFailed, 'ended')
    }, CONNECT_TIMEOUT_MS)
  }

  function startElapsedTimer(): void {
    clearElapsedTimer()
    const tick = (): void => {
      if (phase.value !== 'inCall' || connectedAt.value === null) return
      elapsedSeconds.value = Math.max(0, Math.floor((Date.now() - connectedAt.value) / 1000))
    }
    tick()
    elapsedTimer = setInterval(tick, 1000)
  }

  function isCurrentCall(id: string, activeEpoch: number): boolean {
    return callId.value === id && epoch === activeEpoch
  }

  function ensurePeer(): CallPeerSession {
    if (peer) return peer
    if (!media) throw new CallMediaUnsupportedError()
    if (!credentials) throw new Error(CALL_TEXT.connectFailed)
    const activeId = callId.value
    const activeEpoch = epoch
    const callbacks: CallMediaCallbacks = {
      onIceCandidate: (candidate) => {
        if (!isCurrentCall(activeId, activeEpoch) || !client) return
        if (phase.value !== 'connecting' && phase.value !== 'inCall') return
        if (!candidate || Object.keys(candidate).length === 0) return
        client.sendCallSignal(activeId, { kind: 'candidate', candidate })
      },
      onConnectionState: (state) => {
        handlePeerConnectionState(activeId, activeEpoch, state)
      },
      onRemoteStream: (stream) => {
        if (!isCurrentCall(activeId, activeEpoch)) return
        if (phase.value !== 'connecting' && phase.value !== 'inCall') return
        remoteStream.value = stream
      },
      onAudioInterrupted: () => {
        handleAudioInterrupted(activeId, activeEpoch)
      },
    }
    peer = media.createPeer(credentials, callbacks)
    peer.setMuted(muted.value)
    return peer
  }

  function handlePeerConnectionState(
    id: string,
    activeEpoch: number,
    state: RTCPeerConnectionState,
  ): void {
    if (!isCurrentCall(id, activeEpoch)) return
    if (state === 'connected') {
      if (phase.value !== 'connecting') return
      clearConnectTimer()
      phase.value = 'inCall'
      connectedAt.value = Date.now()
      elapsedSeconds.value = 0
      startElapsedTimer()
      return
    }
    if (state === 'failed') {
      if (phase.value === 'connecting') {
        finishCallLocally(id, 'end', 'timeout', CALL_TEXT.connectFailed, 'ended')
      } else if (phase.value === 'inCall') {
        finishCallLocally(id, 'end', 'peer_disconnected', CALL_TEXT.peerDisconnected, 'ended')
      }
    }
  }

  function handleAudioInterrupted(id: string, activeEpoch: number): void {
    if (!isCurrentCall(id, activeEpoch)) return
    if (phase.value === 'connecting') {
      finishCallLocally(id, 'end', 'timeout', CALL_TEXT.connectFailed, 'ended')
    } else if (phase.value === 'inCall') {
      finishCallLocally(id, 'end', 'peer_disconnected', CALL_TEXT.peerDisconnected, 'ended')
    }
  }

  async function processSignal(id: string, signal: Record<string, unknown>): Promise<void> {
    const activeClient = client
    const session = peer
    if (!activeClient || !session) return
    const activeEpoch = epoch
    const kind = String(signal.kind ?? '')
    if (kind === 'offer') {
      if (direction.value !== 'incoming') return
      const sdp = typeof signal.sdp === 'string' ? signal.sdp : ''
      if (!sdp) return
      try {
        const answer = await session.createAnswer(sdp)
        if (!isCurrentCall(id, activeEpoch)) return
        if (phase.value !== 'connecting' && phase.value !== 'inCall') return
        activeClient.sendCallSignal(id, { kind: 'answer', sdp: answer })
      } catch {
        if (isCurrentCall(id, activeEpoch)) {
          finishCallLocally(id, 'end', 'timeout', CALL_TEXT.connectFailed, 'ended')
        }
      }
      return
    }
    if (kind === 'answer') {
      if (direction.value !== 'outgoing') return
      const sdp = typeof signal.sdp === 'string' ? signal.sdp : ''
      if (!sdp || phase.value !== 'connecting') return
      try {
        await session.acceptAnswer(sdp)
      } catch {
        if (isCurrentCall(id, activeEpoch)) {
          finishCallLocally(id, 'end', 'timeout', CALL_TEXT.connectFailed, 'ended')
        }
      }
      return
    }
    if (kind === 'candidate') {
      const candidate = signal.candidate
      if (!candidate || typeof candidate !== 'object') return
      try {
        await session.addIceCandidate(candidate as Record<string, unknown>)
      } catch {
        // 候选是可丢信号,失败不结束通话
      }
    }
  }

  async function drainSignals(id: string): Promise<void> {
    if (signalDraining) return
    signalDraining = true
    const activeEpoch = epoch
    try {
      while (true) {
        if (!isCurrentCall(id, activeEpoch)) break
        if (phase.value !== 'connecting' && phase.value !== 'inCall') break
        const queue = pendingSignals.get(id)
        if (!queue || queue.length === 0) break
        const next = queue.shift()
        if (!next) continue
        await processSignal(id, next)
      }
    } finally {
      signalDraining = false
      if (
        isCurrentCall(id, activeEpoch) &&
        (phase.value === 'connecting' || phase.value === 'inCall') &&
        (pendingSignals.get(id)?.length ?? 0) > 0
      ) {
        void drainSignals(id)
      }
    }
  }

  function isSelfPeer(target: string): boolean {
    try {
      const chat = useChatStore()
      return chat.selfImId !== '' && chat.selfImId === target
    } catch {
      return false
    }
  }

  async function startCall(target: string): Promise<void> {
    if (!supported.value) {
      errorText.value = CALL_TEXT.unsupported
      return
    }
    if (phase.value !== 'idle' || starting) return
    if (!target || !client) {
      errorText.value = CALL_TEXT.actionFailed
      return
    }
    if (isSelfPeer(target)) {
      errorText.value = '不能呼叫自己'
      return
    }
    starting = true
    const myEpoch = epoch + 1
    epoch = myEpoch
    releaseCallResources()
    phase.value = 'inviting'
    direction.value = 'outgoing'
    peerId.value = target
    peerProfile.value = null
    endReason.value = null
    errorText.value = ''
    callId.value = ''
    muted.value = false
    connectedAt.value = null
    elapsedSeconds.value = 0
    remoteStream.value = null
    let stage: 'mic' | 'cred' | 'invite' = 'mic'
    try {
      const engine = ensureMedia()
      await engine.requestMicrophone()
      if (myEpoch !== epoch || phase.value !== 'inviting') {
        // 等权限期间被取消/隐藏:此时 releaseCallResources 已把 media 置空,旧引擎的流必须自己收掉
        engine.disposeMicrophone()
        return
      }
      stage = 'cred'
      const creds = await credentialFetcher()
      if (myEpoch !== epoch || phase.value !== 'inviting') return
      credentials = creds
      stage = 'invite'
      const id = generateCallId()
      callId.value = id
      await withAckTimeout(client.inviteCall(target, id))
      if (myEpoch !== epoch || phase.value !== 'inviting') return
      phase.value = 'ringingOut'
      startRingTimer()
    } catch (error) {
      if (myEpoch !== epoch) return
      const text =
        error instanceof CallMediaUnsupportedError
          ? CALL_TEXT.unsupported
          : stage === 'mic'
            ? CALL_TEXT.micPermission
            : stage === 'cred'
              ? CALL_TEXT.connectFailed
              : CALL_TEXT.actionFailed
      epoch += 1
      releaseCallResources()
      idleState(text)
    } finally {
      starting = false
    }
  }

  async function accept(): Promise<void> {
    if (phase.value !== 'incoming' || accepting || !client) return
    const id = callId.value
    if (!id) return
    const myEpoch = epoch
    accepting = true
    let stage: 'mic' | 'cred' | 'peer' | 'accept' = 'mic'
    try {
      const engine = ensureMedia()
      await engine.requestMicrophone()
      if (!isCurrentCall(id, myEpoch) || phase.value !== 'incoming') {
        // 同上:被叫在权限弹窗期间通话结束,旧引擎的麦克风流不能泄漏
        engine.disposeMicrophone()
        return
      }
      stage = 'cred'
      const creds = await credentialFetcher()
      if (!isCurrentCall(id, myEpoch) || phase.value !== 'incoming') return
      credentials = creds
      stage = 'peer'
      ensurePeer()
      stage = 'accept'
      await withAckTimeout(client.acceptCall(id))
      if (!isCurrentCall(id, myEpoch) || phase.value !== 'incoming') return
      clearRingTimer()
      phase.value = 'connecting'
      startConnectTimer()
      void drainSignals(id)
    } catch (error) {
      if (!isCurrentCall(id, myEpoch)) return
      const text =
        error instanceof CallMediaUnsupportedError
          ? CALL_TEXT.unsupported
          : stage === 'mic'
            ? CALL_TEXT.micPermissionForAccept
            : stage === 'cred' || stage === 'peer'
              ? CALL_TEXT.connectFailed
              : CALL_TEXT.actionFailed
      const activeClient = client
      epoch += 1
      releaseCallResources()
      idleState(text)
      if (activeClient) {
        try {
          void Promise.resolve(activeClient.rejectCall(id)).catch(() => {})
        } catch {
          // 尽力通知服务端,失败不影响本地回到 idle
        }
      }
    } finally {
      accepting = false
    }
  }

  async function handleAnswered(payload: AnsweredInput): Promise<void> {
    const id = String(payload?.callId ?? '')
    if (!id || id !== callId.value || phase.value !== 'ringingOut') return
    if (!client) return
    const myEpoch = epoch
    clearRingTimer()
    phase.value = 'connecting'
    startConnectTimer()
    try {
      const session = ensurePeer()
      const offerSdp = await session.createOffer()
      if (!isCurrentCall(id, myEpoch) || phase.value !== 'connecting') return
      client.sendCallSignal(id, { kind: 'offer', sdp: offerSdp })
      void drainSignals(id)
    } catch {
      if (isCurrentCall(id, myEpoch)) {
        finishCallLocally(id, 'end', 'timeout', CALL_TEXT.connectFailed, 'ended')
      }
    }
  }

  function handleIncoming(payload: IncomingInput): void {
    const id = String(payload?.callId ?? '')
    if (!id) return
    const activeClient = client
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
      if (activeClient) {
        try {
          void Promise.resolve(activeClient.rejectCall(id)).catch(() => {})
        } catch {
          // 隐藏标签页拒绝失败也不弹任何东西
        }
      }
      return
    }
    if (phase.value !== 'idle') return
    epoch += 1
    releaseCallResources()
    phase.value = 'incoming'
    callId.value = id
    peerId.value = String(payload.from ?? '')
    peerProfile.value = payload.fromProfile
      ? {
          nickname: String(payload.fromProfile.nickname ?? ''),
          avatar: String(payload.fromProfile.avatar ?? ''),
        }
      : null
    direction.value = 'incoming'
    endReason.value = null
    errorText.value = ''
    muted.value = false
    connectedAt.value = null
    elapsedSeconds.value = 0
    remoteStream.value = null
    startRingTimer()
  }

  function handleSignal(payload: SignalInput): void {
    const id = String(payload?.callId ?? '')
    if (!id || id !== callId.value) return
    if (phase.value === 'idle' || phase.value === 'ended') return
    const signal = payload.signal
    if (!signal || typeof signal !== 'object') return
    const queue = pendingSignals.get(id) ?? []
    queue.push(signal)
    pendingSignals.set(id, queue)
    if (phase.value === 'connecting' || phase.value === 'inCall') {
      void drainSignals(id)
    }
  }

  function handleEnded(payload: EndedInput): void {
    const id = String(payload?.callId ?? '')
    if (!id || id !== callId.value) return
    if (phase.value === 'idle' || phase.value === 'ended') return
    const dir = direction.value
    const reason = normalizeEndReason(payload.reason)
    epoch += 1
    releaseCallResources()
    phase.value = 'ended'
    endReason.value = reason
    errorText.value = callEndedText(reason, dir)
  }

  function reject(): void {
    if (phase.value !== 'incoming') return
    finishCallLocally(callId.value, 'reject', 'rejected', CALL_TEXT.rejected, 'ended')
  }

  function cancel(): void {
    if (phase.value !== 'ringingOut') return
    finishCallLocally(callId.value, 'cancel', 'cancelled', CALL_TEXT.cancelled, 'ended')
  }

  function hangUp(): void {
    if (phase.value === 'inviting') {
      const id = callId.value
      if (id) {
        finishCallLocally(id, 'cancel', 'cancelled', CALL_TEXT.cancelled, 'ended')
      } else {
        epoch += 1
        releaseCallResources()
        idleState(CALL_TEXT.cancelled, 'cancelled')
      }
      return
    }
    if (phase.value === 'ringingOut') {
      cancel()
      return
    }
    if (phase.value === 'incoming') {
      reject()
      return
    }
    if (phase.value !== 'connecting' && phase.value !== 'inCall') return
    finishCallLocally(callId.value, 'end', 'hangup', CALL_TEXT.ended, 'ended')
  }

  function toggleMute(): void {
    if (phase.value === 'idle' || phase.value === 'ended') return
    muted.value = !muted.value
    peer?.setMuted(muted.value)
  }

  function dismiss(): void {
    epoch += 1
    releaseCallResources()
    starting = false
    accepting = false
    idleState()
  }

  function handleVisibilityChange(): void {
    if (typeof document === 'undefined' || document.visibilityState !== 'hidden') return
    const currentPhase = phase.value
    if (currentPhase === 'idle' || currentPhase === 'ended') return
    const id = callId.value
    if (!id) {
      epoch += 1
      releaseCallResources()
      idleState('通话已结束', 'hangup')
      return
    }
    if (currentPhase === 'inCall' || currentPhase === 'connecting') {
      finishCallLocally(id, 'end', 'hangup', CALL_TEXT.ended, 'idle')
    } else if (currentPhase === 'ringingOut' || currentPhase === 'inviting') {
      finishCallLocally(id, 'cancel', 'cancelled', CALL_TEXT.cancelled, 'idle')
    } else if (currentPhase === 'incoming') {
      finishCallLocally(id, 'reject', 'rejected', CALL_TEXT.rejected, 'idle')
    }
  }

  function handlePageHide(): void {
    const currentPhase = phase.value
    if (currentPhase === 'idle' || currentPhase === 'ended') return
    const id = callId.value
    if (!id) {
      epoch += 1
      releaseCallResources()
      idleState('通话已结束', 'hangup')
      return
    }
    if (currentPhase === 'inCall' || currentPhase === 'connecting') {
      finishCallLocally(id, 'end', 'hangup', CALL_TEXT.ended, 'idle')
    } else if (currentPhase === 'ringingOut' || currentPhase === 'inviting') {
      finishCallLocally(id, 'cancel', 'cancelled', CALL_TEXT.cancelled, 'idle')
    } else if (currentPhase === 'incoming') {
      finishCallLocally(id, 'reject', 'rejected', CALL_TEXT.rejected, 'idle')
    }
  }

  function handleImEvent(event: ImEvent): void {
    switch (event.type) {
      case 'callIncoming':
        handleIncoming(event)
        break
      case 'callAnswered':
        void handleAnswered(event)
        break
      case 'callSignal':
        handleSignal(event)
        break
      case 'callEnded':
        handleEnded({ callId: event.callId, reason: event.reason })
        break
      default:
        break
    }
  }

  function bindListeners(): void {
    if (listenersBound) return
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', handleVisibilityChange)
    }
    if (typeof window !== 'undefined') {
      window.addEventListener('pagehide', handlePageHide)
      window.addEventListener('beforeunload', handlePageHide)
    }
    listenersBound = true
  }

  function unbindListeners(): void {
    if (!listenersBound) return
    if (typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', handleVisibilityChange)
    }
    if (typeof window !== 'undefined') {
      window.removeEventListener('pagehide', handlePageHide)
      window.removeEventListener('beforeunload', handlePageHide)
    }
    listenersBound = false
  }

  function attach(nextClient: ImClient): void {
    attachedClient = nextClient
    client = nextClient
    supported.value = isCallSupported()
    if (!subscribedClients.has(nextClient)) {
      subscribedClients.add(nextClient)
      nextClient.onEvent((event) => {
        if (attachedClient !== nextClient) return
        handleImEvent(event)
      })
    }
    bindListeners()
  }

  function detach(): void {
    unbindListeners()
    attachedClient = null
    client = null
    epoch += 1
    releaseCallResources()
    starting = false
    accepting = false
    idleState()
  }

  return {
    phase,
    callId,
    peerId,
    peerProfile,
    direction,
    endReason,
    errorText,
    muted,
    connectedAt,
    elapsedSeconds,
    remoteStream,
    supported,
    attach,
    detach,
    startCall,
    accept,
    reject,
    cancel,
    hangUp,
    toggleMute,
    dismiss,
    handleIncoming,
    handleAnswered,
    handleSignal,
    handleEnded,
    handleVisibilityChange,
    handlePageHide,
  }
})
