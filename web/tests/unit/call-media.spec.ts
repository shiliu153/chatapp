import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { webCallMedia, isCallSupported, CallMediaUnsupportedError } from '@/call/media'
import type { TurnCredentials } from '@/call/types'
import { fetchTurnCredentials } from '@/api/call'
import { http } from '@/api/http'
import { ApiError } from '@/api/error'

const CREDS: TurnCredentials = {
  urls: ['turn:turn.test:3478?transport=udp', 'turns:turn.test:5349'],
  username: '1720007200:u7',
  credential: 'base64-secret',
  ttl: 7200,
}

class FakeTrack {
  kind = 'audio'
  enabled = true
  readyState = 'live'
  private listeners = new Map<string, Set<() => void>>()
  stop = vi.fn(() => {
    this.readyState = 'ended'
  })
  addEventListener(type: string, callback: () => void): void {
    const set = this.listeners.get(type) ?? new Set<() => void>()
    set.add(callback)
    this.listeners.set(type, set)
  }
  removeEventListener(type: string, callback: () => void): void {
    this.listeners.get(type)?.delete(callback)
  }
  emit(type: string): void {
    for (const listener of this.listeners.get(type) ?? []) listener()
  }
}

class FakeStream {
  constructor(readonly tracks: FakeTrack[]) {}
  getTracks(): FakeTrack[] {
    return this.tracks
  }
  getAudioTracks(): FakeTrack[] {
    return this.tracks.filter((track) => track.kind === 'audio')
  }
}

class FakePC {
  static instances: FakePC[] = []
  onicecandidate: ((event: { candidate: RTCIceCandidate | null }) => void) | null = null
  onconnectionstatechange: (() => void) | null = null
  ontrack: ((event: { streams: MediaStream[]; track: MediaStreamTrack }) => void) | null = null
  connectionState: RTCPeerConnectionState = 'new'
  localDescription: RTCSessionDescriptionInit | null = null
  remoteDescription: RTCSessionDescriptionInit | null = null
  addedTracks: Array<{ track: FakeTrack; stream: FakeStream }> = []
  addedCandidates: RTCIceCandidateInit[] = []
  addIceCandidate = vi.fn(async (candidate: RTCIceCandidateInit) => {
    this.addedCandidates.push(candidate)
  })
  createOffer = vi.fn(async () => ({ type: 'offer' as const, sdp: 'offer-sdp' }))
  createAnswer = vi.fn(async () => ({ type: 'answer' as const, sdp: 'answer-sdp' }))
  setLocalDescription = vi.fn(async (description: RTCSessionDescriptionInit) => {
    this.localDescription = description
  })
  setRemoteDescription = vi.fn(async (description: RTCSessionDescriptionInit) => {
    this.remoteDescription = description
  })
  close = vi.fn(() => {
    this.connectionState = 'closed'
  })
  constructor(readonly config: RTCConfiguration) {
    FakePC.instances.push(this)
  }
  addTrack(track: FakeTrack, stream: FakeStream): void {
    this.addedTracks.push({ track, stream })
  }
}

let localTracks: FakeTrack[]
let localStream: FakeStream
let getUserMedia: ReturnType<typeof vi.fn>
let secureDescriptor: PropertyDescriptor | undefined

function setSecureContext(value: boolean | undefined): void {
  if (value === undefined) {
    delete (window as unknown as Record<string, unknown>).isSecureContext
    return
  }
  Object.defineProperty(window, 'isSecureContext', {
    value,
    configurable: true,
    writable: true,
  })
}

function makeCallbacks() {
  return {
    onIceCandidate: vi.fn((_candidate: Record<string, unknown>) => {}),
    onConnectionState: vi.fn((_state: RTCPeerConnectionState) => {}),
    onRemoteStream: vi.fn((_stream: MediaStream) => {}),
    onAudioInterrupted: vi.fn(() => {}),
  }
}

beforeEach(() => {
  secureDescriptor = Object.getOwnPropertyDescriptor(window, 'isSecureContext')
  setSecureContext(true)
  localTracks = [new FakeTrack()]
  localStream = new FakeStream(localTracks)
  getUserMedia = vi.fn(async () => localStream)
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } })
  vi.stubGlobal('RTCPeerConnection', FakePC)
  FakePC.instances = []
})

afterEach(() => {
  webCallMedia.disposeMicrophone()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  if (secureDescriptor) {
    Object.defineProperty(window, 'isSecureContext', secureDescriptor)
  } else {
    delete (window as unknown as Record<string, unknown>).isSecureContext
  }
})

describe('webCallMedia.requestMicrophone', () => {
  it('只申请音频并关闭视频,保留回声消除/降噪/自动增益约束', async () => {
    await webCallMedia.requestMicrophone()
    expect(getUserMedia).toHaveBeenCalledTimes(1)
    expect(getUserMedia).toHaveBeenCalledWith({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      video: false,
    })
  })

  it('缺少 getUserMedia 时抛出可识别的不支持错误', async () => {
    vi.stubGlobal('navigator', {})
    await expect(webCallMedia.requestMicrophone()).rejects.toBeInstanceOf(
      CallMediaUnsupportedError,
    )
    expect(isCallSupported()).toBe(false)
  })

  it('非安全上下文拒绝采集', async () => {
    setSecureContext(false)
    await expect(webCallMedia.requestMicrophone()).rejects.toBeInstanceOf(
      CallMediaUnsupportedError,
    )
    expect(getUserMedia).not.toHaveBeenCalled()
    expect(isCallSupported()).toBe(false)
  })
})

describe('webCallMedia.createPeer', () => {
  async function createSession() {
    const callbacks = makeCallbacks()
    await webCallMedia.requestMicrophone()
    const session = webCallMedia.createPeer(CREDS, callbacks)
    const pc = FakePC.instances[0]
    return { session, callbacks, pc }
  }

  it('固定 relay-only 且只加音频轨,iceServers 使用传入的 TURN 凭证', async () => {
    const { pc, session } = await createSession()
    expect(pc.config.iceTransportPolicy).toBe('relay')
    expect(pc.config.bundlePolicy).toBe('max-bundle')
    expect(pc.config.iceServers).toEqual([
      {
        urls: CREDS.urls,
        username: CREDS.username,
        credential: CREDS.credential,
      },
    ])
    expect(pc.addedTracks).toHaveLength(1)
    expect(pc.addedTracks[0].track).toBe(localTracks[0])
    expect(pc.addedTracks[0].stream).toBe(localStream)
    session.dispose()
  })

  it('把 offer/answer 与连接状态、远端流、候选回调接到 pc', async () => {
    const { session, callbacks, pc } = await createSession()
    const offer = await session.createOffer()
    expect(offer).toBe('offer-sdp')
    expect(pc.createOffer).toHaveBeenCalledTimes(1)
    expect(pc.setLocalDescription).toHaveBeenCalledWith({ type: 'offer', sdp: 'offer-sdp' })

    const answer = await session.createAnswer('remote-offer-sdp')
    expect(answer).toBe('answer-sdp')
    expect(pc.setRemoteDescription).toHaveBeenCalledWith({
      type: 'offer',
      sdp: 'remote-offer-sdp',
    })
    expect(pc.createAnswer).toHaveBeenCalledTimes(1)
    expect(pc.setLocalDescription).toHaveBeenLastCalledWith({ type: 'answer', sdp: 'answer-sdp' })

    const candidate = {
      candidate: 'candidate:1 1 udp 1 203.0.113.1 5000 typ relay',
      sdpMid: '0',
      sdpMLineIndex: 0,
    }
    pc.onicecandidate?.({ candidate: { ...candidate, toJSON: () => candidate } as unknown as RTCIceCandidate })
    expect(callbacks.onIceCandidate).toHaveBeenCalledWith(candidate)
    pc.onicecandidate?.({ candidate: null })
    expect(callbacks.onIceCandidate).toHaveBeenCalledTimes(1)

    pc.connectionState = 'connected'
    pc.onconnectionstatechange?.()
    expect(callbacks.onConnectionState).toHaveBeenCalledWith('connected')

    const remoteStream = new FakeStream([new FakeTrack()]) as unknown as MediaStream
    const remoteTrack = new FakeTrack() as unknown as MediaStreamTrack
    pc.ontrack?.({ streams: [remoteStream], track: remoteTrack })
    expect(callbacks.onRemoteStream).toHaveBeenCalledWith(remoteStream)
    session.dispose()
  })

  it('远端描述未设好时缓存候选,acceptAnswer 后按序补齐', async () => {
    const { session, pc } = await createSession()
    const first = { candidate: 'candidate:1', sdpMid: '0', sdpMLineIndex: 0 }
    const second = { candidate: 'candidate:2', sdpMid: '0', sdpMLineIndex: 0 }
    await session.addIceCandidate(first)
    await session.addIceCandidate(second)
    expect(pc.addIceCandidate).not.toHaveBeenCalled()
    await session.acceptAnswer('remote-answer')
    expect(pc.setRemoteDescription).toHaveBeenCalledWith({ type: 'answer', sdp: 'remote-answer' })
    expect(pc.addIceCandidate.mock.calls.map(([candidate]) => candidate)).toEqual([first, second])
    const third = { candidate: 'candidate:3', sdpMid: '0', sdpMLineIndex: 0 }
    await session.addIceCandidate(third)
    expect(pc.addIceCandidate).toHaveBeenLastCalledWith(third)
    session.dispose()
  })

  it('setMuted 只切本地音轨 enabled;静音状态下新建的轨也保持 enabled=false 语义由调用方处理', async () => {
    const { session } = await createSession()
    session.setMuted(true)
    expect(localTracks[0].enabled).toBe(false)
    session.setMuted(false)
    expect(localTracks[0].enabled).toBe(true)
    session.dispose()
  })

  it('本地音轨 ended 时通知音频中断;dispose 停轨、清回调并关闭 pc', async () => {
    const { session, callbacks, pc } = await createSession()
    localTracks[0].emit('ended')
    expect(callbacks.onAudioInterrupted).toHaveBeenCalledTimes(1)

    session.dispose()
    expect(localTracks[0].stop).toHaveBeenCalled()
    expect(pc.close).toHaveBeenCalled()
    expect(pc.onicecandidate).toBeNull()
    expect(pc.onconnectionstatechange).toBeNull()
    expect(pc.ontrack).toBeNull()
    const callsBefore = callbacks.onAudioInterrupted.mock.calls.length
    localTracks[0].emit('ended')
    expect(callbacks.onAudioInterrupted).toHaveBeenCalledTimes(callsBefore)

    // 幂等:重复 dispose 不再关一次
    session.dispose()
    expect(pc.close).toHaveBeenCalledTimes(1)
  })

  it('浏览器没有 RTCPeerConnection 时 createPeer 抛出可识别错误', async () => {
    await webCallMedia.requestMicrophone()
    vi.stubGlobal('RTCPeerConnection', undefined)
    expect(() => webCallMedia.createPeer(CREDS, makeCallbacks())).toThrow(
      CallMediaUnsupportedError,
    )
  })
})

describe('fetchTurnCredentials', () => {
  it('返回后端 200 形状并校验缺字段', async () => {
    const post = vi.spyOn(http, 'post').mockResolvedValueOnce({ data: CREDS } as never)
    await expect(fetchTurnCredentials()).resolves.toEqual(CREDS)
    expect(post).toHaveBeenCalledWith('/im/call/turn_credentials')

    post.mockResolvedValueOnce({ data: { urls: [] } } as never)
    await expect(fetchTurnCredentials()).rejects.toBeInstanceOf(ApiError)
    post.mockResolvedValueOnce({ data: { ...CREDS, credential: '' } } as never)
    await expect(fetchTurnCredentials()).rejects.toBeInstanceOf(ApiError)
  })
})
