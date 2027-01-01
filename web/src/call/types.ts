/**
 * Web 语音通话的领域类型(2026-12-31 计划 Task 6)。
 *
 * 状态机、媒体引擎、TURN 凭证与界面共用这里;不把浏览器实现细节外泄到页面。
 * `CallEndReason` / `CallPeerProfile` 直接复用 IM 契约(`im/types.ts`),避免两处枚举走样。
 */
import type {
  CallEndReason as ImCallEndReason,
  CallPeerProfile as ImCallPeerProfile,
} from '@/im/types'

export type { CallEndReason, CallPeerProfile } from '@/im/types'

/** 客户端通话阶段(计划 §9.2 / Task 7)。 */
export type CallPhase =
  | 'idle'
  | 'inviting'
  | 'ringingOut'
  | 'incoming'
  | 'connecting'
  | 'inCall'
  | 'ended'

export type CallDirection = 'outgoing' | 'incoming'

/** TURN 临时凭证响应(`POST /api/v1/im/call/turn_credentials`)。 */
export interface TurnCredentials {
  urls: string[]
  username: string
  credential: string
  ttl: number
}

/** 来电资料快照:服务端 `call_incoming.from_profile` 的兜底后形状。 */
export interface CallPeerProfileSnapshot {
  nickname: string
  avatar: string
}

/** 传给界面的通话状态快照(Pinia store 的响应式字段)。 */
export interface CallStateSnapshot {
  phase: CallPhase
  callId: string
  peerId: string
  peerProfile: ImCallPeerProfile | null
  direction: CallDirection | null
  endReason: ImCallEndReason | null
  errorText: string
  muted: boolean
  connectedAt: number | null
  elapsedSeconds: number
  remoteStream: MediaStream | null
  supported: boolean
}

/** WebRTC 信令(服务端原样透传,只校验对象与大小)。 */
export interface CallOfferSignal {
  kind: 'offer'
  sdp: string
}

export interface CallAnswerSignal {
  kind: 'answer'
  sdp: string
}

export interface CallCandidateSignal {
  kind: 'candidate'
  candidate: Record<string, unknown>
}

export type CallSignal = CallOfferSignal | CallAnswerSignal | CallCandidateSignal

/** 媒体引擎回调(计划 Task 6 Interfaces)。 */
export interface CallMediaCallbacks {
  onIceCandidate(candidate: Record<string, unknown>): void
  onConnectionState(state: RTCPeerConnectionState): void
  onRemoteStream(stream: MediaStream): void
  onAudioInterrupted(): void
}

/** 单个 RTCPeerConnection 的薄封装;一通话一个,挂断即释放。 */
export interface CallPeerSession {
  createOffer(): Promise<string>
  createAnswer(offerSdp: string): Promise<string>
  acceptAnswer(answerSdp: string): Promise<void>
  addIceCandidate(candidate: Record<string, unknown>): Promise<void>
  setMuted(muted: boolean): void
  dispose(): void
}

export interface CallMediaEngine {
  requestMicrophone(): Promise<void>
  createPeer(credentials: TurnCredentials, callbacks: CallMediaCallbacks): CallPeerSession
  disposeMicrophone(): void
}

/** 通话相关错误文案:集中定义,组件/store 不各自造一套。 */
export const CALL_TEXT = {
  unsupported: '当前环境不支持语音通话',
  micPermission: '需要麦克风权限',
  micPermissionForAccept: '需要麦克风权限才能接听',
  connectFailed: '无法建立语音连接，请检查网络',
  actionFailed: '操作失败，请重试',
  calling: '正在呼叫…',
  connecting: '正在连接…',
  ringingTitle: '语音来电',
  ended: '通话已结束',
  cancelled: '已取消呼叫',
  rejected: '已拒绝来电',
  rejectedByPeer: '对方已拒绝',
  cancelledByPeer: '对方已取消',
  notAnswered: '对方未接听',
  missed: '未接听',
  answeredElsewhere: '已在其他设备接听',
  peerDisconnected: '连接已断开',
  blocked: '通话已中断',
  hangup: '通话已结束',
} as const

/** 结束原因 → 中文文案(主叫/被叫对 timeout 的措辞不同)。 */
export function callEndedText(reason: ImCallEndReason, direction: CallDirection | null): string {
  switch (reason) {
    case 'answered_elsewhere':
      return CALL_TEXT.answeredElsewhere
    case 'rejected':
      return CALL_TEXT.rejectedByPeer
    case 'cancelled':
      return CALL_TEXT.cancelledByPeer
    case 'timeout':
      return direction === 'incoming' ? CALL_TEXT.missed : CALL_TEXT.notAnswered
    case 'peer_disconnected':
      return CALL_TEXT.peerDisconnected
    case 'blocked':
      return CALL_TEXT.blocked
    case 'hangup':
    default:
      return CALL_TEXT.hangup
  }
}

/** 运行时未知 reason 一律归一成 hangup(协议约定)。 */
export function normalizeEndReason(reason: unknown): ImCallEndReason {
  switch (reason) {
    case 'hangup':
    case 'rejected':
    case 'cancelled':
    case 'timeout':
    case 'peer_disconnected':
    case 'blocked':
    case 'answered_elsewhere':
      return reason
    default:
      return 'hangup'
  }
}
