import { ApiError } from '@/api/error'
import {
  ChatMessageKind,
  type CallEndReason,
  type ChatMessage,
  type ImBootstrap,
  type ImCapabilities,
  type ImClient,
  type ImConversation,
  type ImConversationFlags,
  type ImConversationFlagsResult,
  type ImEvent,
  type ImSearchResult,
  type SendVoiceOptions,
} from '../types'
import { type UploadedImage, uploadChatImage } from './image'
import { readKickReason } from '../kick-reason'
import { conversationFromJson, messageFromJson } from './map'
import { BrowserWebSocketTransport, type SelfTransport } from './transport'
import { awaitChatVoice, type ChatVoiceUpload, type UploadedVoice, uploadChatVoice } from './voice'

interface PendingSend {
  peerId: string
  text: string
  /** 图片消息才有:上传结果,ack 回来时用它还原 ChatMessage */
  image?: UploadedImage
  /** 语音消息才有:上传结果,ack 回来时用它还原 ChatMessage */
  voice?: UploadedVoice
  /** 贴纸消息才有:贴纸 id,ack 回来时用它还原 ChatMessage */
  stickerId?: string
  resolve: (message: ChatMessage) => void
  reject: (error: Error) => void
}

interface PendingControl {
  resolve: () => void
  reject: (error: Error) => void
  timer: ReturnType<typeof setTimeout>
}

export class SelfImClient implements ImClient {
  constructor(
    private readonly transportFactory: () => SelfTransport =
      () => new BrowserWebSocketTransport(),
    private readonly uploadImage: (file: File) => Promise<UploadedImage> = uploadChatImage,
    /** 上传语音:201 直接给地址,202 给受理体(M-3);测试注入这里 */
    private readonly uploadVoice: (blob: Blob, durationMs: number) => Promise<ChatVoiceUpload> =
      uploadChatVoice,
    /** 202 之后等转码落定(轮询 `GET /im/voices/{id}`);与上传分开注入,便于单测只造假网络 */
    private readonly waitVoice: (
      voiceId: number,
      retryAfterSeconds: number,
    ) => Promise<UploadedVoice> = awaitChatVoice,
  ) {}

  readonly capabilities: ImCapabilities = {
    image: true,
    search: true,
    voice: true,
    readReceipt: true,
  }

  private bootstrap?: ImBootstrap
  private transport?: SelfTransport
  private listeners: ((event: ImEvent) => void)[] = []
  private pending = new Map<string, PendingSend>()
  private ackWaiters = new Map<string, () => void>()
  /** 通话控制请求(call_invite/accept/reject/cancel/end)的等待者:5 秒超时,错误帧按 id 命中 */
  private controlWaiters = new Map<string, PendingControl>()
  private authResolve?: () => void
  private authReject?: (error: Error) => void
  /** 登录超时定时器:auth_ok 到达后必须清掉,否则 5 秒后会对着已完成的 Promise 再 reject */
  private authTimer?: ReturnType<typeof setTimeout>
  /** 25s 业务心跳:与 App 对齐。服务端只认业务帧,WS 层 keep-alive 救不了(审查 N-1) */
  private heartbeat?: ReturnType<typeof setInterval>
  /** 握手是否已完成:未完成的失败由 login() 抛出,不重复报断线 */
  private authed = false
  /** 已被顶号/令牌过期:随后的 onclose 不能再报 disconnected(否则会被自动重连抢回来) */
  private suppressClose = false

  onEvent(listener: (event: ImEvent) => void): void {
    this.listeners.push(listener)
  }

  async init(bootstrap: ImBootstrap): Promise<void> {
    this.bootstrap = bootstrap
  }

  async login(userId: string, token: string): Promise<void> {
    void userId
    const bootstrap = this.bootstrap
    if (!bootstrap) throw new Error('IM 未初始化')
    // 重连时先关掉上一条连接,别让旧连接的定时器与 onclose 继续影响新连接。
    // 不 await:close() 只是发起关闭,等它会白白多一个微任务(旧连接通常已经断了)。
    const previous = this.transport
    this.transport = undefined
    void previous?.close().catch(() => {})
    this.stopHeartbeat()
    const transport = this.transportFactory()
    this.transport = transport
    this.authed = false
    this.suppressClose = false
    let closeHandled = false
    transport.onFrame((raw) => this.onFrame(raw))
    transport.onClose((info) => {
      if (closeHandled) return
      closeHandled = true
      this.onTransportClosed(info)
    })
    await transport.connect(bootstrap.wsUrl)

    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.authTimer = undefined
        reject(new Error('IM 登录超时'))
      }, 5000)
      this.authTimer = timer
      this.authResolve = () => {
        this.clearAuthTimer()
        resolve()
      }
      this.authReject = (error: Error) => {
        this.clearAuthTimer()
        reject(error)
      }
      // 语音通话能力声明(2026-12-31):服务端据此决定是否投递来电。
      transport.send(
        JSON.stringify({ v: 1, type: 'auth', data: { token, capabilities: ['call_audio'] } }),
      )
    })
  }

  private clearAuthTimer(): void {
    if (this.authTimer) clearTimeout(this.authTimer)
    this.authTimer = undefined
  }

  private emit(event: ImEvent): void {
    for (const listener of this.listeners) listener(event)
  }

  /**
   * 连接被关闭(非本端主动):停心跳、让挂起的发送立刻失败,并上报 `disconnected`。
   *
   * 未完成握手时不上报 —— 那种失败由 `login()` 的 Promise 抛出,重连由调用方处理。
   */
  private onTransportClosed(info: { code: number; reason: string }): void {
    this.stopHeartbeat()
    if (this.suppressClose) {
      this.suppressClose = false
      return
    }
    const wasAuthed = this.authed
    this.authed = false
    if (!wasAuthed) return
    // 连接没了,挂起的发送永远等不到 ack:立刻失败,让 UI 出「重发」而不是干等 30 秒
    this.failPending(new Error('IM 连接已断开'))
    this.emit({ type: 'disconnected', code: info.code, reason: info.reason })
  }

  private failPending(error: Error): void {
    for (const pending of this.pending.values()) pending.reject(error)
    this.pending.clear()
    this.ackWaiters.clear()
    for (const waiter of this.controlWaiters.values()) {
      clearTimeout(waiter.timer)
      waiter.reject(error)
    }
    this.controlWaiters.clear()
  }

  private startHeartbeat(): void {
    this.stopHeartbeat()
    this.heartbeat = setInterval(() => {
      this.sendFrame(JSON.stringify({ v: 1, type: 'ping', data: {} }))
    }, 25_000)
  }

  private stopHeartbeat(): void {
    if (this.heartbeat) clearInterval(this.heartbeat)
    this.heartbeat = undefined
  }

  /** 发帧永不上抛:连接已断时静默丢弃,交给心跳/重连与发送超时兜底。 */
  private sendFrame(raw: string): void {
    try {
      this.transport?.send(raw)
    } catch {
      // 已关闭的 WebSocket 调 send 会抛 InvalidStateError,不能冒到 UI 层
    }
  }

  private onFrame(raw: string): void {
    let frame: Record<string, unknown>
    try {
      frame = JSON.parse(raw) as Record<string, unknown>
    } catch {
      return
    }
    const type = String(frame.type ?? '')
    const data = (frame.data ?? {}) as Record<string, unknown>
    if (type === 'auth_ok') {
      this.authed = true
      this.startHeartbeat()
      this.authResolve?.()
      this.authResolve = undefined
      return
    }
    if (type === 'kicked') {
      // 服务端随后会用 4001 关连接:那是被顶号,不是断线,不能让 store 自动重连
      this.suppressClose = true
      this.stopHeartbeat()
      // reason 一律读帧里的值(issue 789):别再写死 —— 封禁 / 注销 / 退出所有设备 / 同端互顶
      // 是四种不同的事,文案与「要不要清凭证」都由 store 按它分流。
      // 认识不了的值归一成 unknown(文案回落通用那句,行为按真踢处理)。
      this.emit({ type: 'kickedOffline', reason: readKickReason(data.reason) })
      return
    }
    if (type === 'error') {
      const code = Number(data.code ?? 0)
      if (code === 40101) {
        this.suppressClose = true
        this.stopHeartbeat()
        this.authReject?.(new Error('IM 登录已过期'))
        this.emit({ type: 'kickedOffline', reason: 'sigExpired' })
        return
      }
      // 带 id 的错误只失败对应的通话控制请求(2026-12-31);没有 id 的旧错误帧维持原行为。
      const id = typeof frame.id === 'string' ? frame.id : undefined
      if (id !== undefined) {
        const waiter = this.controlWaiters.get(id)
        if (waiter) {
          clearTimeout(waiter.timer)
          this.controlWaiters.delete(id)
          waiter.reject(new Error(String(data.message ?? 'IM 错误')))
        }
        return
      }
      for (const pending of this.pending.values()) {
        pending.reject(new Error(String(data.message ?? 'IM 错误')))
      }
      this.pending.clear()
      return
    }
    if (type === 'ack') {
      const id = String(frame.id ?? '')
      const control = this.controlWaiters.get(id)
      if (control) {
        clearTimeout(control.timer)
        this.controlWaiters.delete(id)
        control.resolve()
      }
      const waiter = this.ackWaiters.get(id)
      if (waiter) {
        this.ackWaiters.delete(id)
        waiter()
      }
      const pending = this.pending.get(id)
      if (!pending) return
      this.pending.delete(id)
      const image = pending.image
      const voice = pending.voice
      const stickerId = pending.stickerId
      pending.resolve({
        msgId: String(data.msg_id ?? ''),
        peerId: pending.peerId,
        isSelf: true,
        seq: Number(data.seq ?? 0),
        timestamp: Number(data.ts ?? Date.now()),
        kind: stickerId
          ? ChatMessageKind.sticker
          : voice
            ? ChatMessageKind.voice
            : image
              ? ChatMessageKind.image
              : ChatMessageKind.text,
        text: pending.text,
        senderName: '',
        senderAvatar: null,
        isPending: false,
        isFailed: false,
        imageUrl: image ? image.thumb_url : null,
        imageLargeUrl: image ? image.url : null,
        voiceUrl: voice ? voice.url : null,
        voiceDurationMs: voice ? voice.duration_ms : 0,
        stickerId: stickerId ?? null,
        isRevoked: false,
      })
      return
    }
    if (type === 'message') {
      const message = messageFromJson(data, this.bootstrap?.imUserId ?? '')
      this.emit({ type: 'newMessage', message })
      this.emit({ type: 'conversationsChanged' })
      return
    }
    if (type === 'revoked') {
      this.emit({ type: 'messageRevoked', msgId: String(data.msg_id ?? '') })
      return
    }
    if (type === 'read') {
      // 对端读到哪(已读回执)。服务端主动推,不要求 ack。
      this.emit({
        type: 'peerRead',
        peerId: String(data.peer ?? ''),
        seq: Number(data.seq ?? 0),
      })
      return
    }
    if (type === 'self_read') {
      // **我**在另一台设备上读到哪(多端在线 K-3)。别和上面的 read 混:
      // 那个是「对端读我」,这个只清我这边的未读。
      this.emit({
        type: 'selfRead',
        peerId: String(data.peer ?? ''),
        seq: Number(data.seq ?? 0),
      })
      return
    }
    if (type === 'conversation_deleted') {
      // **我**在另一台设备上删了与 peer 的会话(K-3)。只发给本人的其他端。
      this.emit({ type: 'conversationDeleted', peerId: String(data.peer ?? '') })
      return
    }
    if (type === 'typing') {
      // 对端正在输入(批次 L-1)。可丢信号:没有 id、不用 ack、服务端不补发。
      this.emit({ type: 'typing', peerId: String(data.peer ?? '') })
      return
    }
    if (type === 'call_incoming') {
      const profile = (data.from_profile ?? {}) as Record<string, unknown>
      this.emit({
        type: 'callIncoming',
        callId: String(data.call_id ?? ''),
        from: String(data.from ?? ''),
        fromProfile: {
          nickname: String(profile.nickname ?? ''),
          avatar: String(profile.avatar ?? ''),
        },
        ts: Number(data.ts ?? 0),
      })
      return
    }
    if (type === 'call_answered') {
      this.emit({
        type: 'callAnswered',
        callId: String(data.call_id ?? ''),
        peer: String(data.peer ?? ''),
      })
      return
    }
    if (type === 'call_signal') {
      const signal = (data.signal && typeof data.signal === 'object'
        ? data.signal
        : {}) as Record<string, unknown>
      this.emit({
        type: 'callSignal',
        callId: String(data.call_id ?? ''),
        signal,
      })
      return
    }
    if (type === 'call_ended') {
      // reason 原样保留字符串;未知值由通话 store 按 hangup 映射文案。
      this.emit({
        type: 'callEnded',
        callId: String(data.call_id ?? ''),
        reason: String(data.reason ?? 'hangup') as CallEndReason,
      })
    }
  }

  async logout(): Promise<void> {
    this.suppressClose = true
    this.authed = false
    this.stopHeartbeat()
    await this.transport?.close().catch(() => {})
    this.transport = undefined
  }

  async fetchConversations(): Promise<ImConversation[]> {
    const data = await this.get('/conversations', { limit: '100' })
    const items = (data.items ?? []) as Record<string, unknown>[]
    return items.map((item) => conversationFromJson(item, this.bootstrap?.imUserId ?? ''))
  }

  async fetchHistory(peerId: string, count = 50, beforeSeq?: number): Promise<ChatMessage[]> {
    const query: Record<string, string> = { peer: peerId, limit: String(count) }
    if (beforeSeq != null && beforeSeq > 0) query.before_seq = String(beforeSeq)
    const data = await this.get('/messages', query)
    const items = (data.items ?? []) as Record<string, unknown>[]
    return items.map((item) => messageFromJson(item, this.bootstrap?.imUserId ?? ''))
  }

  async searchMessages(keyword: string, limit = 20, beforeId?: string): Promise<ImSearchResult> {
    const query: Record<string, string> = { q: keyword, limit: String(limit) }
    if (beforeId) query.before_id = beforeId
    const data = await this.get('/search', query)
    const items = ((data.items ?? []) as Record<string, unknown>[]).map((item) => {
      const peer = (item.peer ?? {}) as Record<string, unknown>
      return {
        msgId: String(item.msg_id ?? ''),
        seq: Number(item.seq ?? 0),
        peerId: String(peer.id ?? ''),
        peerName: String(peer.nickname ?? ''),
        peerAvatar: (peer.avatar as string | null) ?? null,
        text: String(item.text ?? ''),
        timestamp: Number(item.ts ?? 0),
      }
    })
    return { items, hasMore: data.has_more === true }
  }

  async sendText(peerId: string, text: string, refMsgId?: number): Promise<ChatMessage> {
    const id = `local-${Date.now()}${Math.floor(Math.random() * 1000)}`
    for (let attempt = 0; attempt < 3; attempt++) {
      const promise = new Promise<ChatMessage>((resolve, reject) => {
        this.pending.set(id, { peerId, text, resolve, reject })
      })
      this.sendFrame(JSON.stringify({
        v: 1,
        type: 'send',
        id,
        // 引用(批次 L-2):**只上行 id**,被引用内容由服务端回库查后生成快照。
        data: { client_msg_id: id, to: peerId, kind: 'text', text, ...refField(refMsgId) },
      }))
      try {
        return await Promise.race([
          promise,
          new Promise<ChatMessage>((_, reject) =>
            setTimeout(() => reject(new Error('发送超时')), 10000)),
        ])
      } catch (error) {
        this.pending.delete(id)
        // 连接已断:再重试也发不出去,立刻把失败交给 UI(否则要连等 3 × 10 秒)
        if (!this.authed) throw error instanceof Error ? error : new Error('IM 连接已断开')
      }
    }
    throw new Error('发送失败,请重试')
  }

  async sendImage(peerId: string, file: File, refMsgId?: number): Promise<ChatMessage> {
    // 先上传到 Django 拿 URL,再发 WS 帧:帧里要带服务端校验过的地址
    const image = await this.uploadImage(file)
    const id = `local-${Date.now()}${Math.floor(Math.random() * 1000)}`
    for (let attempt = 0; attempt < 3; attempt++) {
      const promise = new Promise<ChatMessage>((resolve, reject) => {
        this.pending.set(id, { peerId, text: '', image, resolve, reject })
      })
      this.sendFrame(JSON.stringify({
        v: 1,
        type: 'send',
        id,
        data: {
          client_msg_id: id,
          to: peerId,
          kind: 'image',
          image: {
            url: image.url,
            thumb_url: image.thumb_url,
            width: image.width,
            height: image.height,
            size: image.size,
          },
          ...refField(refMsgId),
        },
      }))
      try {
        return await Promise.race([
          promise,
          new Promise<ChatMessage>((_, reject) =>
            setTimeout(() => reject(new Error('发送超时')), 10000)),
        ])
      } catch (error) {
        this.pending.delete(id)
        // 连接已断:再重试也发不出去,立刻把失败交给 UI(否则要连等 3 × 10 秒)
        if (!this.authed) throw error instanceof Error ? error : new Error('IM 连接已断开')
      }
    }
    throw new Error('发送失败,请重试')
  }

  async sendVoice(
    peerId: string,
    blob: Blob,
    durationMs: number,
    refMsgId?: number,
    options?: SendVoiceOptions,
  ): Promise<ChatMessage> {
    // 先上传(Django 统一转 m4a 并校验时长),再发 WS 帧
    const uploaded = await this.uploadVoice(blob, durationMs)
    let voice: UploadedVoice
    if (uploaded.queued) {
      // 202:转码槽被占,文件已排队。**必须先轮询到 url** 才能发帧 ——
      // 服务端受理时还没有可播放地址,拿空 url 发出去的语音对方只会看到占位。
      options?.onTranscoding?.()
      voice = await this.waitVoice(uploaded.id, uploaded.retryAfterSeconds)
    } else {
      voice = uploaded.voice
    }
    const id = `local-${Date.now()}${Math.floor(Math.random() * 1000)}`
    for (let attempt = 0; attempt < 3; attempt++) {
      const promise = new Promise<ChatMessage>((resolve, reject) => {
        this.pending.set(id, { peerId, text: '', voice, resolve, reject })
      })
      this.sendFrame(JSON.stringify({
        v: 1,
        type: 'send',
        id,
        data: {
          client_msg_id: id,
          to: peerId,
          kind: 'voice',
          voice: {
            url: voice.url,
            duration_ms: voice.duration_ms,
            size: voice.size,
          },
          ...refField(refMsgId),
        },
      }))
      try {
        return await Promise.race([
          promise,
          new Promise<ChatMessage>((_, reject) =>
            setTimeout(() => reject(new Error('发送超时')), 10000)),
        ])
      } catch (error) {
        this.pending.delete(id)
        // 连接已断:再重试也发不出去,立刻把失败交给 UI(否则要连等 3 × 10 秒)
        if (!this.authed) throw error instanceof Error ? error : new Error('IM 连接已断开')
      }
    }
    throw new Error('发送失败,请重试')
  }

  /**
   * 发贴纸(批次 J):复用 `kind=custom`,载荷只有 `{type:'sticker', id}`。
   *
   * 资源在客户端本地(`public/stickers/`),消息里不传图;服务端会校验 id 形状,
   * 不合法回 42201。
   */
  async sendSticker(peerId: string, stickerId: string, refMsgId?: number):
    Promise<ChatMessage> {
    const id = `local-${Date.now()}${Math.floor(Math.random() * 1000)}`
    for (let attempt = 0; attempt < 3; attempt++) {
      const promise = new Promise<ChatMessage>((resolve, reject) => {
        this.pending.set(id, { peerId, text: '', stickerId, resolve, reject })
      })
      this.sendFrame(JSON.stringify({
        v: 1,
        type: 'send',
        id,
        data: {
          client_msg_id: id,
          to: peerId,
          kind: 'custom',
          custom: { type: 'sticker', id: stickerId },
          ...refField(refMsgId),
        },
      }))
      try {
        return await Promise.race([
          promise,
          new Promise<ChatMessage>((_, reject) =>
            setTimeout(() => reject(new Error('发送超时')), 10000)),
        ])
      } catch (error) {
        this.pending.delete(id)
        // 连接已断:再重试也发不出去,立刻把失败交给 UI(否则要连等 3 × 10 秒)
        if (!this.authed) throw error instanceof Error ? error : new Error('IM 连接已断开')
      }
    }
    throw new Error('发送失败,请重试')
  }

  /**
   * 批量删除聊天记录(批次 T):`POST /im/api/messages/delete`,单方删除。
   *
   * 空列表直接返回 0 不发请求:服务端把空数组判 `42201`,而「什么都没选」不是错误。
   * 这里**不拆批** —— 50 条上限由 UI 侧的选择上限兜住,拆批会让「部分成功」
   * 与「失败保留选中」两个口径打架(见 `chat.ts::deleteMessages`)。
   *
   * Args:
   *   ids: 消息 id 列表(≤ 50 条)。
   *
   * Returns:
   *   本次新隐藏的条数。
   *
   * Raises:
   *   ApiError: 鉴权失败 `40101` / 参数不合法 `42201` / 限流 `42901`。
   */
  async deleteMessages(ids: string[]): Promise<number> {
    if (ids.length === 0) return 0
    const data = await this.post('/messages/delete', { ids })
    return Number(data.deleted ?? 0)
  }

  /** 删一条:走同一个批量接口,避免两条路径的服务端口径日后走样。 */
  async deleteMessage(msgId: string): Promise<void> {
    await this.deleteMessages([msgId])
  }

  async revokeMessage(msgId: string): Promise<void> {
    const id = `revoke-${Date.now()}`
    const waiter = new Promise<void>((resolve) => this.ackWaiters.set(id, resolve))
    this.sendFrame(JSON.stringify({
      v: 1,
      type: 'revoke',
      id,
      data: { msg_id: msgId },
    }))
    await Promise.race([
      waiter,
      new Promise<void>((_, reject) =>
        setTimeout(() => reject(new Error('撤回失败')), 5000)),
    ])
  }

  async markConversationRead(peerId: string): Promise<void> {
    this.sendFrame(JSON.stringify({
      v: 1,
      type: 'read',
      id: `read-${Date.now()}`,
      data: { peer: peerId, seq: 0 },
    }))
  }

  async sendTyping(peerId: string): Promise<void> {
    // 上行 `typing`(批次 L-1):**没有 id、不等 ack**。服务端超限 / 未配对时静默
    // 丢弃,所以这里不登记 ackWaiter —— 登记了就会永远等不到回执。
    this.sendFrame(JSON.stringify({
      v: 1,
      type: 'typing',
      data: { to: peerId },
    }))
  }

  /**
   * 发一条带唯一 `id` 的通话控制帧并等 ack;5 秒未回按失败抛出。
   *
   * 错误帧带同一个 `id` 时只会 reject 这一条请求(见 `onFrame` 的 error 分支)。
   */
  private async sendCallControl(
    type: 'call_invite' | 'call_accept' | 'call_reject' | 'call_cancel' | 'call_end',
    idPrefix: string,
    data: Record<string, unknown>,
  ): Promise<void> {
    const id = `${idPrefix}-${Date.now()}-${Math.floor(Math.random() * 1_000_000)}`
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.controlWaiters.delete(id)
        reject(new Error('操作失败,请重试'))
      }, 5000)
      this.controlWaiters.set(id, { resolve, reject, timer })
      this.sendFrame(JSON.stringify({ v: 1, type, id, data }))
    })
  }

  async inviteCall(peerId: string, callId: string): Promise<void> {
    await this.sendCallControl('call_invite', 'call-invite', { call_id: callId, to: peerId })
  }

  async acceptCall(callId: string): Promise<void> {
    await this.sendCallControl('call_accept', 'call-accept', { call_id: callId })
  }

  async rejectCall(callId: string): Promise<void> {
    await this.sendCallControl('call_reject', 'call-reject', { call_id: callId })
  }

  async cancelCall(callId: string): Promise<void> {
    await this.sendCallControl('call_cancel', 'call-cancel', { call_id: callId })
  }

  async endCall(callId: string): Promise<void> {
    await this.sendCallControl('call_end', 'call-end', { call_id: callId })
  }

  sendCallSignal(callId: string, signal: Record<string, unknown>): void {
    // 可丢信号(2026-12-31 语音通话):没有 id、不等 ack、不抛错。
    this.sendFrame(
      JSON.stringify({ v: 1, type: 'call_signal', data: { call_id: callId, signal } }),
    )
  }

  async deleteConversation(peerId: string): Promise<void> {
    this.sendFrame(JSON.stringify({
      v: 1,
      type: 'conversation_delete',
      id: `delete-${Date.now()}`,
      data: { peer: peerId },
    }))
  }

  /**
   * 写会话偏好(批次 N):`POST /im/api/conversations/flags`。
   *
   * **没传的那一项不上行** —— 服务端语义是「缺省 = 这一项不改」,传 `muted: undefined`
   * 会被 `JSON.stringify` 丢掉、传 `muted: false` 则是「取消免打扰」,两者不能混。
   */
  async setConversationFlags(
    peerId: string,
    flags: ImConversationFlags,
  ): Promise<ImConversationFlagsResult> {
    const body: Record<string, unknown> = { peer: peerId }
    if (flags.pinned !== undefined) body.pinned = flags.pinned
    if (flags.muted !== undefined) body.muted = flags.muted
    const data = await this.post('/conversations/flags', body)
    return { pinned: data.pinned === true, muted: data.muted === true }
  }

  private async get(path: string, query: Record<string, string>):
      Promise<Record<string, unknown>> {
    const bootstrap = this.bootstrap
    if (!bootstrap) throw new Error('IM 未初始化')
    const url = new URL(`${bootstrap.httpUrl}${path}`)
    for (const [key, value] of Object.entries(query)) {
      url.searchParams.set(key, value)
    }
    const response = await fetch(url.toString(), {
      headers: { Authorization: `Bearer ${bootstrap.token}` },
    })
    return await this.decode(response)
  }

  /**
   * POST 一个 JSON body(`/im/api/*` 的写路径)。
   *
   * Args:
   *   path: 相对 `http_url` 的路径,如 `/conversations/flags`。
   *   body: 请求体(会被 `JSON.stringify`)。
   *
   * Returns:
   *   响应 JSON 对象。
   */
  private async post(
    path: string,
    body: Record<string, unknown>,
  ): Promise<Record<string, unknown>> {
    const bootstrap = this.bootstrap
    if (!bootstrap) throw new Error('IM 未初始化')
    const response = await fetch(`${bootstrap.httpUrl}${path}`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${bootstrap.token}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(body),
    })
    return await this.decode(response)
  }

  /**
   * 把 `/im/api/*` 的响应解成 JSON;非 2xx 时抛**统一** `ApiError`。
   *
   * 为什么不再抛 `new Error('IM HTTP 500')`:imserver 的错误体本来就是
   * `{"code":<业务码>,"message":"<中文>"}`,把业务码丢掉的话调用方没法分流
   * (`40401` 会话不存在要刷新列表、`42901` 要提示限流)。`ApiError` 是前端唯一的
   * 错误类型,`parseApiError` 遇到它原样透传,所以 UI 侧照旧只认一种错误。
   *
   * Args:
   *   response: `fetch` 的响应。
   *
   * Returns:
   *   解析后的 JSON 对象。
   *
   * Raises:
   *   ApiError: HTTP 非 2xx;`code` 取错误体里的业务码,缺失时退回 HTTP 状态码。
   */
  private async decode(response: Response): Promise<Record<string, unknown>> {
    if (!response.ok) throw await imHttpError(response)
    return (await response.json()) as Record<string, unknown>
  }
}

/**
 * 把 `/im/api/*` 的错误响应变成 `ApiError`。
 *
 * Args:
 *   response: 状态码非 2xx 的响应(imserver 的 body 形如 `{"code":40401,"message":"…"}`)。
 *
 * Returns:
 *   填好 `code` / `status` 的 `ApiError`,由调用方 `throw`。
 */
async function imHttpError(response: Response): Promise<ApiError> {
  const status = response.status
  let code = status
  let message = `IM HTTP ${status}`
  try {
    const body = (await response.json()) as Record<string, unknown>
    if (typeof body.code === 'number') code = body.code
    if (typeof body.message === 'string' && body.message) message = body.message
  } catch {
    // 非 JSON 错误体(nginx 502 之类的 HTML):保留 HTTP 状态码与兜底文案
  }
  return new ApiError(code, message, undefined, status)
}

/**
 * 上行帧里的引用字段(批次 L-2)。
 *
 * 单独抽出来是为了「没有引用时**完全不出现** `ref_msg_id` 键」:写
 * `ref_msg_id: undefined` 会被 `JSON.stringify` 丢掉,但显式展开更不容易看错。
 *
 * Args:
 *   refMsgId: 被引用消息 id;没有引用时是 undefined。
 *
 * Returns:
 *   带 `ref_msg_id` 的对象,或空对象。
 */
function refField(refMsgId?: number): Record<string, number> {
  return refMsgId === undefined ? {} : { ref_msg_id: refMsgId }
}
