/**
 * Web 语音通话的真实媒体引擎(2026-12-31 计划 Task 6)。
 *
 * 硬约束:只用原生 `RTCPeerConnection`,固定 `iceTransportPolicy: "relay"`,只收 `audio`,
 * 不降级到 P2P。所有浏览器 API 都在调用时检查,模块顶层不触碰 `window`/`navigator`,
 * 这样 jsdom 与 SSR 导入本模块不会抛错。
 */
import type {
  CallMediaCallbacks,
  CallMediaEngine,
  CallPeerSession,
  TurnCredentials,
} from './types'

export type {
  CallMediaCallbacks,
  CallMediaEngine,
  CallPeerSession,
  TurnCredentials,
} from './types'

/** 浏览器不支持采集/连接,或页面不在安全上下文。 */
export class CallMediaUnsupportedError extends Error {
  constructor(message = '当前环境不支持语音通话') {
    super(message)
    this.name = 'CallMediaUnsupportedError'
  }
}

/** 当前环境是否满足发起/接听通话的最低条件(API 存在且为安全上下文)。 */
export function isCallSupported(): boolean {
  if (typeof window !== 'undefined' && window.isSecureContext === false) return false
  if (typeof RTCPeerConnection === 'undefined') return false
  return (
    typeof navigator !== 'undefined' &&
    typeof navigator.mediaDevices?.getUserMedia === 'function'
  )
}

function ensureMediaDevices(): MediaDevices {
  if (typeof window !== 'undefined' && window.isSecureContext === false) {
    throw new CallMediaUnsupportedError()
  }
  const devices = typeof navigator !== 'undefined' ? navigator.mediaDevices : undefined
  if (!devices || typeof devices.getUserMedia !== 'function') {
    throw new CallMediaUnsupportedError()
  }
  return devices
}

/** 停掉流里的所有轨道(音频/视频);轨道已停止时重复调用安全。 */
function stopStream(stream: MediaStream | null): void {
  if (!stream) return
  for (const track of stream.getTracks()) {
    try {
      track.stop()
    } catch {
      // 已结束的轨道再 stop 个别浏览器会抛,清理路径一律吞掉
    }
  }
}

/** 把 RTCPeerConnection 的候选对象转成可 JSON 序列化的线上格式。 */
function serializeCandidate(candidate: RTCIceCandidate): Record<string, unknown> {
  if (typeof candidate.toJSON === 'function') {
    return candidate.toJSON() as Record<string, unknown>
  }
  return {
    candidate: candidate.candidate,
    sdpMid: candidate.sdpMid,
    sdpMLineIndex: candidate.sdpMLineIndex,
    usernameFragment: candidate.usernameFragment,
  }
}

let localStream: MediaStream | null = null

async function requestMicrophone(): Promise<void> {
  const devices = ensureMediaDevices()
  if (localStream && localStream.getTracks().some((track) => track.readyState !== 'ended')) {
    return
  }
  const stream = await devices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    video: false,
  })
  if (stream.getAudioTracks().length === 0) {
    stopStream(stream)
    throw new CallMediaUnsupportedError('未检测到可用的麦克风')
  }
  localStream = stream
}

function createPeer(
  credentials: TurnCredentials,
  callbacks: CallMediaCallbacks,
): CallPeerSession {
  if (typeof RTCPeerConnection === 'undefined') {
    throw new CallMediaUnsupportedError()
  }
  if (typeof window !== 'undefined' && window.isSecureContext === false) {
    throw new CallMediaUnsupportedError()
  }
  if (!localStream) {
    throw new CallMediaUnsupportedError('麦克风未就绪')
  }

  const stream = localStream
  const localTracks = stream.getAudioTracks()
  const pc = new RTCPeerConnection({
    iceServers: [
      {
        urls: credentials.urls,
        username: credentials.username,
        credential: credentials.credential,
      },
    ],
    iceTransportPolicy: 'relay',
    bundlePolicy: 'max-bundle',
  })

  for (const track of localTracks) pc.addTrack(track, stream)

  let disposed = false
  let remoteDescriptionSet = false
  let remoteStream: MediaStream | null = null
  let currentCallbacks: CallMediaCallbacks | null = callbacks
  const pendingRemoteCandidates: RTCIceCandidateInit[] = []
  const endedListeners: Array<{ track: MediaStreamTrack; handler: () => void }> = []

  const handleAudioEnded = (): void => {
    if (disposed) return
    currentCallbacks?.onAudioInterrupted()
  }
  for (const track of localTracks) {
    if (typeof track.addEventListener === 'function') {
      track.addEventListener('ended', handleAudioEnded)
      endedListeners.push({ track, handler: handleAudioEnded })
    }
  }

  pc.onicecandidate = (event) => {
    if (disposed || !event.candidate) return
    currentCallbacks?.onIceCandidate(serializeCandidate(event.candidate))
  }
  pc.onconnectionstatechange = () => {
    if (disposed) return
    currentCallbacks?.onConnectionState(pc.connectionState)
  }
  pc.ontrack = (event) => {
    if (disposed) return
    const next =
      event.streams?.[0] ??
      (typeof MediaStream !== 'undefined' ? new MediaStream([event.track]) : null)
    if (!next) return
    remoteStream = next
    currentCallbacks?.onRemoteStream(next)
  }

  async function flushPendingCandidates(): Promise<void> {
    while (!disposed && pendingRemoteCandidates.length > 0) {
      const next = pendingRemoteCandidates.shift()
      if (next) await pc.addIceCandidate(next)
    }
  }

  async function applyRemoteDescription(description: RTCSessionDescriptionInit): Promise<void> {
    await pc.setRemoteDescription(description)
    remoteDescriptionSet = true
    await flushPendingCandidates()
  }

  const session: CallPeerSession = {
    async createOffer(): Promise<string> {
      const offer = await pc.createOffer()
      await pc.setLocalDescription(offer)
      return pc.localDescription?.sdp ?? offer.sdp ?? ''
    },
    async createAnswer(offerSdp: string): Promise<string> {
      await applyRemoteDescription({ type: 'offer', sdp: offerSdp })
      const answer = await pc.createAnswer()
      await pc.setLocalDescription(answer)
      return pc.localDescription?.sdp ?? answer.sdp ?? ''
    },
    async acceptAnswer(answerSdp: string): Promise<void> {
      await applyRemoteDescription({ type: 'answer', sdp: answerSdp })
    },
    async addIceCandidate(candidate: Record<string, unknown>): Promise<void> {
      if (disposed) return
      const init = candidate as RTCIceCandidateInit
      if (!remoteDescriptionSet) {
        pendingRemoteCandidates.push(init)
        return
      }
      await pc.addIceCandidate(init)
    },
    setMuted(muted: boolean): void {
      if (disposed) return
      for (const track of localTracks) track.enabled = !muted
    },
    dispose(): void {
      if (disposed) return
      disposed = true
      currentCallbacks = null
      for (const { track, handler } of endedListeners) {
        if (typeof track.removeEventListener === 'function') {
          track.removeEventListener('ended', handler)
        }
      }
      endedListeners.length = 0
      pendingRemoteCandidates.length = 0
      pc.onicecandidate = null
      pc.onconnectionstatechange = null
      pc.ontrack = null
      // 挂断即释放麦克风:轨道 stop 后浏览器地址栏的录音标识会消失
      stopStream(stream)
      if (localStream === stream) localStream = null
      if (remoteStream && typeof remoteStream.getTracks === 'function') {
        stopStream(remoteStream)
      }
      remoteStream = null
      try {
        pc.close()
      } catch {
        // 已关闭的连接 close 再抛也不影响本地清理
      }
    },
  }
  return session
}

function disposeMicrophone(): void {
  if (localStream) {
    stopStream(localStream)
    localStream = null
  }
}

/** 生产默认媒体引擎;测试通过 callStore 的 setCallMediaFactory 注入假实现。 */
export const webCallMedia: CallMediaEngine = {
  requestMicrophone,
  createPeer,
  disposeMicrophone,
}
