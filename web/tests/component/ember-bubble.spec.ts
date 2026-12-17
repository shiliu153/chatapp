import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import MessageBubble from '@/features/chat/MessageBubble.vue'
import type { ChatMessage } from '@/im/types'

/**
 * 气泡的两条硬要求(W-5.4 page spec §7 第 1 条 / §3.4「气泡」)。
 *
 * 1. **自己那侧的文字必须是 `brand.on`,不是白。** 深色下 `brand.default` 是亮橙
 *    `#FF9370`,白字压上去只有约 2:1 —— 而 `brand.on` 是跟着 brand 走的配对色
 *    (浅色白、深色深墨)。这条**错了单测与肉眼都看不出来**(jsdom 没有真实层叠),
 *    所以判据只能读 CSS 源:`.ember-bubble--self` 里必须 decl 成 `var(--color-brand-on)`,
 *    且不许出现 `surface.card` / `#fff` / `white`。
 * 2. **批量选择只加 2px 描边、不放大。** 放大等于布局跳动,所以 `.ember-bubble--selected`
 *    只允许 `outline`,不许出现 `transform: scale(...)`。
 *
 * 另外判组件层真的用上了这两个类(类名漂了,上面两条读 CSS 的断言会变成「判了个没人用的规则」)。
 */
const CSS = readFileSync(resolve(process.cwd(), 'src/styles/ember-components.css'), 'utf8')
const SFC = readFileSync(resolve(process.cwd(), 'src/features/chat/MessageBubble.vue'), 'utf8')

/** 取一条类规则体(本文件没有嵌套块,按 `}` 切够用)。 */
function rule(selector: string): string {
  return new RegExp(`\\${selector} \\{([^}]*)\\}`).exec(CSS)?.[1] ?? ''
}

/** 从 SFC 源码取一条选择器的规则体(选择器里的 `.` 等要转义)。 */
function sfcRule(selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return new RegExp(`${escaped} \\{([^}]*)\\}`).exec(SFC)?.[1] ?? ''
}

const selfBubble = rule('.ember-bubble--self')
const peerBubble = rule('.ember-bubble--peer')
const baseBubble = rule('.ember-bubble')
const selectedBubble = rule('.ember-bubble--selected')

function message(overrides: Partial<ChatMessage> = {}): ChatMessage {
  return {
    msgId: 'm1',
    peerId: 'u8',
    isSelf: false,
    seq: 1,
    timestamp: 1_700_000_000_000,
    kind: 'text' as never,
    text: '你好',
    senderName: '小雨',
    senderAvatar: null,
    isPending: false,
    isFailed: false,
    imageUrl: null,
    imageLargeUrl: null,
    isRevoked: false,
    ...overrides,
  }
}

describe('.ember-bubble:取值(spec §8.2「消息气泡」/ §8.3「气泡」)', () => {
  it('自己那侧的字取 brand.on —— 不是白、不是 surface.card', () => {
    expect(selfBubble, '找不到 .ember-bubble--self 的规则').not.toBe('')
    expect(selfBubble).toContain('color: var(--color-brand-on);')
    expect(selfBubble).toContain('background-color: var(--color-brand-default);')
    // 写死白色的三条常见写法都要挡:token、字面色名、十六进制
    expect(selfBubble).not.toContain('var(--color-surface-card)')
    expect(selfBubble).not.toContain('#fff')
    expect(selfBubble).not.toMatch(/color:\s*white/)
  })

  it('对方那侧:surface.card 底 + text.primary 字', () => {
    expect(baseBubble).toContain('background-color: var(--color-surface-card);')
    expect(baseBubble).toContain('color: var(--color-text-primary);')
    // 对方侧只收圆角,不改底色/字色(底色与字色走基类)
    expect(peerBubble).not.toContain('color:')
    expect(peerBubble).not.toContain('background-color:')
  })

  it('几何:radius.md + 内边距 12/16,靠头像侧上角收成 6', () => {
    expect(baseBubble).toContain('border-radius: var(--radius-md);')
    expect(baseBubble).toContain('padding: var(--space-12) var(--space-16);')
    // 对方靠左、自己靠右,收口各在「靠头像」的那一侧
    expect(peerBubble).toContain('border-top-left-radius: var(--ember-bubble-tail-radius);')
    expect(selfBubble).toContain('border-top-right-radius: var(--ember-bubble-tail-radius);')
  })

  it('选中(批量):只有 2px 描边,没有任何缩放', () => {
    expect(selectedBubble, '找不到 .ember-bubble--selected 的规则').not.toBe('')
    expect(selectedBubble).toContain('outline: var(--ember-bubble-selected-outline) solid')
    expect(selectedBubble).not.toContain('transform')
    expect(selectedBubble).not.toContain('scale(')
  })
})

describe('MessageBubble:类名真的挂上了', () => {
  it('自己的消息 → ember-bubble + ember-bubble--self', () => {
    const w = mount(MessageBubble, { props: { message: message({ isSelf: true }) } })
    const body = w.get('.message-bubble__body')
    expect(body.classes()).toContain('ember-bubble')
    expect(body.classes()).toContain('ember-bubble--self')
  })

  it('对方的消息 → ember-bubble + ember-bubble--peer', () => {
    const w = mount(MessageBubble, { props: { message: message() } })
    const body = w.get('.message-bubble__body')
    expect(body.classes()).toContain('ember-bubble')
    expect(body.classes()).toContain('ember-bubble--peer')
  })

  it('多选 + 已勾选 → 加 ember-bubble--selected(不外扩、不放大)', () => {
    const w = mount(MessageBubble, {
      props: { message: message(), selecting: true, selectable: true, selected: true },
    })
    expect(w.get('.message-bubble__body').classes()).toContain('ember-bubble--selected')
  })

  it('多选但未勾选 → 不加描边类', () => {
    const w = mount(MessageBubble, {
      props: { message: message(), selecting: true, selectable: true, selected: false },
    })
    expect(w.get('.message-bubble__body').classes()).not.toContain('ember-bubble--selected')
  })
})

describe('MessageBubble:头像 40、⋯ 在气泡右侧、行垂直居中(#902)', () => {
  it('对方消息的头像用 40(对齐 App 的 avatarMd)', () => {
    const w = mount(MessageBubble, { props: { message: message(), peerName: '小雨' } })
    const avatar = w.findComponent(EmberAvatar)
    expect(avatar.exists()).toBe(true)
    expect(avatar.props('size')).toBe(40)
    expect(avatar.classes()).toContain('ember-avatar--40')
  })

  it('对方消息的 ⋯ 紧跟 .message-bubble__stack 之后(在气泡右侧)', () => {
    const w = mount(MessageBubble, { props: { message: message() } })
    const children = Array.from(w.get('.message-bubble').element.children)
    const stackIndex = children.findIndex((el) => el.classList.contains('message-bubble__stack'))
    expect(stackIndex).toBeGreaterThanOrEqual(0)
    expect(children[stackIndex + 1]?.classList.contains('message-bubble__more')).toBe(true)
  })

  it('多选模式不渲染 ⋯', () => {
    const w = mount(MessageBubble, {
      props: { message: message(), selecting: true, selectable: true },
    })
    expect(w.find('.message-bubble__more').exists()).toBe(false)
  })

  it('SFC 源码:行 align-items: center;自己的消息靠 order: -1 把 ⋯ 翻回最右', () => {
    const base = sfcRule('.message-bubble')
    expect(base).toContain('align-items: center;')
    expect(base).not.toContain('align-items: flex-end')
    expect(sfcRule('.message-bubble--self .message-bubble__more')).toContain('order: -1;')
  })
})

describe('MessageBubble:「已读」是气泡外独立一条(#904)', () => {
  const mountRead = () =>
    mount(MessageBubble, {
      props: {
        message: message({ isSelf: true }),
        isRead: true,
        readReceiptEnabled: true,
      },
    })

  it('chat-read 存在,但不在 .message-bubble__body 内', () => {
    const w = mountRead()
    expect(w.find('[data-testid="chat-read"]').exists()).toBe(true)
    expect(w.find('.message-bubble__body [data-testid="chat-read"]').exists()).toBe(false)
  })

  it('chat-read 是 .message-bubble 的直接子项,且 DOM 顺序在 .message-bubble__stack 之后', () => {
    const w = mountRead()
    const children = Array.from(w.get('.message-bubble').element.children)
    const stackIndex = children.findIndex((el) => el.classList.contains('message-bubble__stack'))
    const readIndex = children.findIndex((el) => el.getAttribute('data-testid') === 'chat-read')
    expect(stackIndex).toBeGreaterThanOrEqual(0)
    expect(readIndex).toBeGreaterThan(stackIndex)
    expect(children[readIndex]?.classList.contains('message-bubble__read')).toBe(true)
  })

  it('SFC 源码:.message-bubble__read 单独成条,micro + text.tertiary,不加 order', () => {
    const read = sfcRule('.message-bubble__read')
    expect(read, '找不到 .message-bubble__read 的规则').not.toBe('')
    expect(read).toContain('font-size: var(--font-size-micro);')
    expect(read).toContain('color: var(--color-text-tertiary);')
    // 普通 order(0)才会在 row-reverse 下落到自己气泡左侧;负 order 会跑回右边
    expect(read).not.toContain('order:')
  })

  it('「发送中」仍留在气泡内,规则不受影响', () => {
    const pending = mount(MessageBubble, {
      props: {
        message: message({ isSelf: true, isPending: true }),
        isRead: true,
        readReceiptEnabled: true,
      },
    })
    expect(pending.find('.message-bubble__body .message-bubble__pending').exists()).toBe(true)
    expect(sfcRule('.message-bubble__pending')).toContain('opacity: 0.8;')
  })
})
