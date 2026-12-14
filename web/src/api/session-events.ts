import type { KickReason } from '@/im/types'

/** 会话级事件:由 http 层触发,由 UI 层监听(避免 http 反向依赖 Pinia / 路由)。 */
type Handler = () => void

/** 被顶下线的监听者:带上下线原因,UI 才能出对文案(缺省 = 未知/HTTP 层 401)。 */
type KickedHandler = (reason: KickReason | undefined) => void

const kickedOfflineHandlers = new Set<KickedHandler>()
const sessionExpiredHandlers = new Set<Handler>()

export const sessionEvents = {
  onKickedOffline(handler: KickedHandler): void {
    kickedOfflineHandlers.add(handler)
  },
  onSessionExpired(handler: Handler): void {
    sessionExpiredHandlers.add(handler)
  },
  emitKickedOffline(reason?: KickReason): void {
    kickedOfflineHandlers.forEach((h) => h(reason))
  },
  emitSessionExpired(): void {
    sessionExpiredHandlers.forEach((h) => h())
  },
  /** 仅供测试重置 */
  _reset(): void {
    kickedOfflineHandlers.clear()
    sessionExpiredHandlers.clear()
  },
}
