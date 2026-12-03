import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { layout } from '@/layout'

/**
 * 侧栏 / 两栏的几何参数在 JS(`src/layout.ts`,拖拽数学要用数字)与 CSS
 * (`src/styles/ember-components.css` 的「Web 布局几何」节)各有一份,必须一致。
 *
 * E-3 之前这两份住在 `src/styles/tokens.css`;E-3 之后搬进过渡期兼容层
 * `ember-compat.css`;W-5.6c 删掉兼容层时**搬进了组件层**(page spec §3.3 第 4 条)——
 * 它们不是设计 token,是 `layout.ts` 的 CSS 侧镜像,双向锁不能断。
 */
const css = readFileSync(resolve(process.cwd(), 'src/styles/ember-components.css'), 'utf8')

function cssNumber(name: string): number {
  const m = css.match(new RegExp(`--${name}:\\s*([\\d.]+)(px|%)?;`))
  if (!m) throw new Error(`ember-components.css 缺少 --${name}`)
  return Number(m[1])
}

describe('侧栏几何:JS 与 CSS 必须一致', () => {
  it('比例与上下限', () => {
    expect(cssNumber('ember-sidebar-ratio')).toBe(layout.sidebar.ratio * 100)
    expect(cssNumber('ember-sidebar-min')).toBe(layout.sidebar.min)
    expect(cssNumber('ember-sidebar-max')).toBe(layout.sidebar.max)
  })

  it('拖拽范围与图标阈值', () => {
    expect(cssNumber('ember-sidebar-drag-min')).toBe(layout.sidebar.dragMin)
    expect(cssNumber('ember-sidebar-drag-max')).toBe(layout.sidebar.dragMax)
    expect(cssNumber('ember-sidebar-icon-threshold')).toBe(layout.sidebar.iconThreshold)
  })

  it('会话列表宽度与气泡最大宽', () => {
    expect(cssNumber('ember-chatlist-ratio')).toBe(layout.chatList.ratio * 100)
    expect(cssNumber('ember-chatlist-min')).toBe(layout.chatList.min)
    expect(cssNumber('ember-chatlist-max')).toBe(layout.chatList.max)
    expect(cssNumber('ember-bubble-max-ratio')).toBe(layout.bubbleMaxRatio * 100)
  })
})
