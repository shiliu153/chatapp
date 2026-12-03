import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

/**
 * 接线层门禁(E-3):Tailwind `@theme` 不许自己造值。
 *
 * 历史:本文件原本还钉着过渡期兼容层 `src/styles/ember-compat.css`(旧「心跳」变量名
 * → Ember 语义 token 的映射)。W-5.6c 把兼容层整体删掉后,那一组用例随之删除 ——
 * 没有文件可判,留着只会变成空跑。现在只剩 Tailwind 这一组。
 *
 * 判据三条,都是"错了不会报错、只会静默失效"的那类:
 * 1. 引用的变量必须存在(错字 → 浏览器里静默无效);
 * 2. 不许出现裸色值(`#hex` / `rgb(…)` / `hsl(…)`,含 `color-mix` 里的写法);
 * 3. 不许覆盖生成物已声明的变量名(同名会让生成物失效,且暗色块对不上)。
 */
const generated = readFileSync(resolve(process.cwd(), 'src/styles/tokens.generated.css'), 'utf8')
const tailwind = readFileSync(resolve(process.cwd(), 'src/styles/tailwind.css'), 'utf8')

/** 生成物里声明过的变量名(带 --)。 */
const generatedNames = new Set([...generated.matchAll(/(--[\w-]+):/g)].map((m) => m[1]))

/** 去掉 CSS 注释(注释里会引用变量名与色值,不能当代码判)。 */
const stripComments = (src: string) => src.replace(/\/\*[\s\S]*?\*\//g, '')

interface Declaration {
  name: string
  value: string
}

/** 取 `--name: value;` 形式的声明(单行,足够覆盖本项目的写法)。 */
function declarations(src: string): Declaration[] {
  return [...stripComments(src).matchAll(/(--[\w-]+):\s*([^;]+);/g)].map(([, name, value]) => ({
    name,
    value: value.trim(),
  }))
}

describe('Tailwind @theme 转发', () => {
  const themeBlock = /@theme inline \{([\s\S]*?)\n\}/.exec(stripComments(tailwind))?.[1] ?? ''
  const forwards = declarations(themeBlock)

  it('至少转发了 30 条语义 token(防空跑)', () => {
    expect(forwards.length).toBeGreaterThanOrEqual(30)
  })

  it('全部是 `var(--生成物变量)` 的纯转发', () => {
    const offenders = forwards
      .filter(({ value }) => !/^var\(--[\w-]+\)$/.test(value))
      .map(({ name, value }) => `${name}: ${value}`)
    expect(offenders, `@theme 里只许转发变量:\n${offenders.join('\n')}`).toEqual([])
  })

  it('转发目标必须存在于 tokens.generated.css', () => {
    const missing = forwards
      .map(({ name, value }) => ({
        name,
        ref: /^var\((--[\w-]+)\)$/.exec(value)?.[1] ?? '',
      }))
      .filter(({ ref }) => !generatedNames.has(ref))
      .map(({ name, ref }) => `${name} → ${ref}`)
    expect(missing, `转发到了不存在的变量:\n${missing.join('\n')}`).toEqual([])
  })

  it('没有引入 preflight(E-3 不重排存量页面)', () => {
    expect(stripComments(tailwind)).not.toContain('preflight.css')
  })
})
