import { describe, expect, it } from 'vitest'
import {
  composerPlaceholder,
  isSendKey,
  loadSendKeyMode,
  saveSendKeyMode,
  SEND_KEY_STORAGE_KEY,
} from '@/features/chat/send-key'

/** 造一个 Enter 键事件:默认无修饰键、非组合输入。 */
function enter(overrides: Partial<KeyboardEvent> = {}): KeyboardEvent {
  return {
    key: 'Enter',
    isComposing: false,
    keyCode: 13,
    shiftKey: false,
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    ...overrides,
  } as KeyboardEvent
}

describe('send-key(功能 29)', () => {
  it('默认 Enter 发送,Shift+Enter 换行', () => {
    expect(isSendKey(enter(), 'enter')).toBe(true)
    expect(isSendKey(enter({ shiftKey: true }), 'enter')).toBe(false)
    expect(isSendKey(enter({ key: 'a' }), 'enter')).toBe(false)
  })

  it('修饰键模式:Ctrl / ⌘ + Enter 发送,裸 Enter 与 Shift+Enter 换行', () => {
    expect(isSendKey(enter(), 'mod-enter')).toBe(false)
    expect(isSendKey(enter({ shiftKey: true }), 'mod-enter')).toBe(false)
    expect(isSendKey(enter({ ctrlKey: true }), 'mod-enter')).toBe(true)
    expect(isSendKey(enter({ metaKey: true }), 'mod-enter')).toBe(true)
    expect(isSendKey(enter({ ctrlKey: true, shiftKey: true }), 'mod-enter')).toBe(false)
  })

  it('中文输入法组合输入中一律不发送', () => {
    expect(isSendKey(enter({ isComposing: true }), 'enter')).toBe(false)
    expect(isSendKey(enter({ keyCode: 229 }), 'enter')).toBe(false)
    expect(isSendKey(enter({ isComposing: true, ctrlKey: true }), 'mod-enter')).toBe(false)
  })

  it('偏好存取:默认 enter,非法值回落默认', () => {
    localStorage.clear()
    expect(loadSendKeyMode()).toBe('enter')
    saveSendKeyMode('mod-enter')
    expect(localStorage.getItem(SEND_KEY_STORAGE_KEY)).toBe('mod-enter')
    expect(loadSendKeyMode()).toBe('mod-enter')
    localStorage.setItem(SEND_KEY_STORAGE_KEY, 'weird')
    expect(loadSendKeyMode()).toBe('enter')
  })

  it('输入框提示随发送键偏好变化', () => {
    expect(composerPlaceholder('enter')).toBe('说点什么…')
    expect(composerPlaceholder('mod-enter')).toContain('Ctrl/⌘ + Enter')
  })
})
