/**
 * 网页端发送键偏好(功能 29)。
 *
 * 默认仍是 Enter 发送、Shift+Enter 换行(与旧行为一致);切成 `mod-enter` 后
 * Enter 换行、Ctrl(⌘)+Enter 发送,适合写长消息。纯客户端偏好,存 localStorage,
 * 与账号无关(同 `stores/theme.ts` 的口径)。
 *
 * 中文输入法组合输入时(`isComposing` / keyCode 229)一律不发送,避免选字回车误发。
 */
export type SendKeyMode = 'enter' | 'mod-enter'

/** 持久化 key */
export const SEND_KEY_STORAGE_KEY = 'chat_send_key'

const MODES: readonly SendKeyMode[] = ['enter', 'mod-enter']

/** 读本地存的发送键偏好;非法值(手改 localStorage / 老版本残留)一律回落默认 Enter 发送。 */
export function loadSendKeyMode(): SendKeyMode {
  try {
    const raw = localStorage.getItem(SEND_KEY_STORAGE_KEY)
    if (raw && (MODES as readonly string[]).includes(raw)) return raw as SendKeyMode
  } catch {
    // 隐私模式下 localStorage 可能抛异常,发送键偏好不值得因此挂掉聊天页
  }
  return 'enter'
}

/** 写本地存的发送键偏好。 */
export function saveSendKeyMode(mode: SendKeyMode): void {
  try {
    localStorage.setItem(SEND_KEY_STORAGE_KEY, mode)
  } catch {
    // 同上:写失败只影响下次启动的记忆,不影响本次切换
  }
}

/**
 * 这次 Enter 键事件是不是「发送」快捷键。
 *
 * - 默认模式(`enter`):Enter 发送,Shift+Enter 换行(与旧实现一致);
 * - `mod-enter` 模式:Ctrl+Enter / ⌘+Enter 发送,裸 Enter 与 Shift+Enter 都换行;
 * - 输入法组合输入中(`isComposing` 或 keyCode 229)一律不算发送。
 */
export function isSendKey(event: KeyboardEvent, mode: SendKeyMode): boolean {
  if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229) return false
  if (event.shiftKey) return false
  if (mode === 'mod-enter') return event.ctrlKey || event.metaKey
  return true
}

/** 输入框提示:切到修饰键模式后同步说明当前发送方式。 */
export function composerPlaceholder(mode: SendKeyMode): string {
  return mode === 'mod-enter' ? '说点什么…（Ctrl/⌘ + Enter 发送，Enter 换行）' : '说点什么…'
}
