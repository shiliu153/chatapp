import { existsSync, readFileSync, readdirSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { mount } from '@vue/test-utils'
import { PhHeart } from '@phosphor-icons/vue'
import { describe, expect, it } from 'vitest'

/**
 * 图标体系的自证(2026-12-18 起,Web 图标统一来自 `@phosphor-icons/vue` 官方包):
 *
 * 1. W-5.0 手抄的 `src/components/icons/` 已整目录删除 —— 不再一个图标一份 .vue,
 *    也不再自己复制 SVG path,图标形状由官方包负责;
 * 2. 图标是装饰:`aria-hidden="true"` + `fill="currentColor"` + `viewBox 0 0 256 256`,
 *    语义由使用方的 `aria-label` / 行内文字承担(规范 §8.4);
 * 3. 源码里不许再出现旧图标目录的 import(防回退)。
 */
const SRC = resolve(process.cwd(), 'src')

function sourceFiles(dir: string): string[] {
  const out: string[] = []
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name)
    if (entry.isDirectory()) out.push(...sourceFiles(full))
    else if (/\.(vue|ts)$/.test(entry.name)) out.push(full)
  }
  return out
}

describe('图标体系:手抄目录已退役', () => {
  it('不再维护 src/components/icons/ 手抄 SVG 组件目录', () => {
    expect(existsSync(resolve(SRC, 'components/icons'))).toBe(false)
  })

  it('src 里没有任何旧图标目录的 import', () => {
    const legacy = sourceFiles(SRC).filter((file) =>
      /from\s+['"][^'"]*components\/icons/.test(readFileSync(file, 'utf8')),
    )
    expect(legacy).toEqual([])
  })
})

describe('图标体系:@phosphor-icons/vue 官方组件的口径', () => {
  it('渲染 svg:viewBox 0 0 256 256、fill 走 currentColor、aria-hidden 透传', () => {
    const w = mount(PhHeart, { attrs: { 'aria-hidden': 'true' } })
    expect(w.element.tagName.toLowerCase()).toBe('svg')
    expect(w.attributes('viewBox')).toBe('0 0 256 256')
    expect(w.attributes('fill')).toBe('currentColor')
    expect(w.attributes('aria-hidden')).toBe('true')
    expect(w.find('path').attributes('d') ?? '').not.toBe('')
  })

  it.each([16, 20, 24])('size 档 %i:宽高一致(规范 §6 的 16 / 20 / 24)', (size) => {
    const w = mount(PhHeart, { props: { size } })
    expect(w.attributes('width')).toBe(String(size))
    expect(w.attributes('height')).toBe(String(size))
  })

  it('weight 支持 Regular / Fill 两档(同一组件,选中态换 Fill)', () => {
    expect(mount(PhHeart).find('path').attributes('d')).toBe(
      mount(PhHeart, { props: { weight: 'regular' } }).find('path').attributes('d'),
    )
    expect(mount(PhHeart, { props: { weight: 'fill' } }).find('path').attributes('d')).not.toBe(
      mount(PhHeart, { props: { weight: 'regular' } }).find('path').attributes('d'),
    )
  })
})
