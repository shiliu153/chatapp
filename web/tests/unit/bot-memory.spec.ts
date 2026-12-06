import { describe, expect, it } from 'vitest'
import { MEMORY_KIND_LABELS, formatMemoryDate, memoryKindLabel } from '@/features/bot/memory'

/**
 * 记忆页的两条纯函数(P2 / T14,page spec `2026-12-06-bot-pages-spec.md` §4.1):
 *
 * 1. 六类记忆的中文 chip 文案 —— 词表是全端一致的,漏一个就会在列表里露出英文代号;
 * 2. `created_at` → 日期 —— 解析不出来时必须返回空串,而不是 `Invalid Date` 上屏。
 */
describe('memoryKindLabel', () => {
  it('六类逐项给中文名', () => {
    expect(MEMORY_KIND_LABELS).toEqual({
      fact: '事实',
      preference: '偏好',
      event: '事件',
      relation: '关系',
      boundary: '边界',
      goal: '目标',
    })
    expect(memoryKindLabel('fact')).toBe('事实')
    expect(memoryKindLabel('preference')).toBe('偏好')
    expect(memoryKindLabel('event')).toBe('事件')
    expect(memoryKindLabel('relation')).toBe('关系')
    expect(memoryKindLabel('boundary')).toBe('边界')
    expect(memoryKindLabel('goal')).toBe('目标')
  })

  it('大小写与空白不影响', () => {
    expect(memoryKindLabel(' Boundary ')).toBe('边界')
  })

  it('认不出的类型按「事实」显示,不把英文代号甩给用户', () => {
    expect(memoryKindLabel('hobby')).toBe('事实')
    expect(memoryKindLabel('')).toBe('事实')
  })
})

describe('formatMemoryDate', () => {
  it('ISO 8601 → 本地日期', () => {
    expect(formatMemoryDate('2026-12-03T10:00:00+08:00')).toBe('2026-12-03')
  })

  it('解析不出来给空串(页面据此整段不渲染)', () => {
    expect(formatMemoryDate('')).toBe('')
    expect(formatMemoryDate('不是时间')).toBe('')
  })
})
