import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

/**
 * `src/styles/ember-components.css` 的机械判据(page spec §3.2 的四条职责)。
 *
 * 为什么要有这一条:那张表里的东西**错了都不报错** —— 变量名敲错只是浏览器静默失效,
 * 动效档写死在页面里只是慢慢散开,深色漏取消光晕只是看起来脏一点。
 * 组件单测跑在 jsdom 里,拿不到真实的层叠与主题,所以 CSS 侧的验收只能读文件判。
 *
 * 判据五条:
 * 1. 不许出现写死的色值(与 `no-raw-color.spec.ts` 同口径,这里只针对本文件);
 * 2. `var(--…)` 引用必须真实存在(生成物里或本文件里);
 * 3. 动效取值只出现一处,且 `cubic-bezier(` 只出现在缓动 token 的声明行(§7.4);
 * 4. `prefers-reduced-motion` 降级块用 120ms + linear(§7.3 / §8.4);
 * 5. 深色的两个入口都取消光晕与卡片阴影(§5.3),`outline: none` 必须同时给替代视觉(§8.4)。
 */
const SRC = readFileSync(resolve(process.cwd(), 'src/styles/ember-components.css'), 'utf8')
const GENERATED = readFileSync(
  resolve(process.cwd(), 'src/styles/tokens.generated.css'),
  'utf8',
)

/** 去掉注释:注释里会引用变量名与取值,不能当代码判。 */
const css = SRC.replace(/\/\*[\s\S]*?\*\//g, '')

/** 生成物里声明过的变量名(带 --)。 */
const generatedNames = new Set([...GENERATED.matchAll(/(--[\w-]+):/g)].map((m) => m[1]))

/** 本文件声明过的变量名(带 --)。 */
const declaredNames = new Set([...css.matchAll(/(--[\w-]+):/g)].map((m) => m[1]))

/** 按 `}` 粗分规则块,够用:本文件没有嵌套块(media query 除外,单独处理)。 */
const blocks = css.split('}')

describe('ember-components.css:取值', () => {
  it('不写裸色值(只能 var() / color-mix(… var() …))', () => {
    const offenders = [...css.matchAll(/#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?)\([^)]*\)/g)].map(
      (m) => m[0],
    )
    expect(offenders, `组件层里不许出现裸色值:\n${offenders.join('\n')}`).toEqual([])
  })

  it('引用的变量都存在(生成物或本文件)', () => {
    const known = new Set([...generatedNames, ...declaredNames])
    const missing = [...css.matchAll(/var\((--[\w-]+)\)/g)]
      .map((m) => m[1])
      .filter((ref) => !known.has(ref))
    expect(missing, `这些变量不存在(错字会静默失效):\n${[...new Set(missing)].join('\n')}`).toEqual(
      [],
    )
  })

  it('不重复声明生成物里的变量名(同名会让生成物失效)', () => {
    const shadowed = [...declaredNames].filter((name) => generatedNames.has(name))
    expect(shadowed, `这些名字生成物里已有,组件层不许重定义:\n${shadowed.join('\n')}`).toEqual([])
  })
})

describe('ember-components.css:动效映射(spec §7.4)', () => {
  it('四档时长 + 四档缓动各声明一次', () => {
    for (const scale of ['fast', 'standard', 'gentle', 'effects']) {
      expect(declaredNames.has(`--ember-duration-${scale}`)).toBe(true)
      expect(declaredNames.has(`--ember-ease-${scale}`)).toBe(true)
    }
  })

  it('cubic-bezier( 只出现在缓动 token 的声明行(页面与组件里不许再写 curve)', () => {
    const offenders = css
      .split('\n')
      .filter((line) => line.includes('cubic-bezier('))
      .filter((line) => !/--ember-ease-[\w-]+:\s*cubic-bezier\(/.test(line))
    expect(offenders, `只有 --ember-ease-* 可以出现 cubic-bezier:\n${offenders.join('\n')}`).toEqual(
      [],
    )
  })

  it('reduced-motion 全局降级块:120ms + linear(取消位移与缩放)', () => {
    const block = /@media \(prefers-reduced-motion: reduce\) \{([\s\S]*)\n\}/.exec(css)?.[1] ?? ''
    expect(block).toContain('var(--ember-duration-effects)')
    expect(block).toContain('var(--ember-ease-effects)')
    expect(block).toContain('transform: none')
    // 120ms:spec §7.3 的降级值,生成物里的 --motion-reduced-duration-ms 也是它
    expect(GENERATED).toContain('--motion-reduced-duration-ms: 120ms;')
    expect(declaredNames.has('--ember-duration-effects')).toBe(true)
    expect(/--ember-duration-effects: 120ms;/.test(css)).toBe(true)
  })
})

describe('ember-components.css:层级与焦点(spec §5.3 / §8.4)', () => {
  it('深色的两个入口都取消光晕与卡片阴影,并改描边', () => {
    const explicit = /\[data-theme='dark'\] \{([\s\S]*?)\n\}/.exec(css)?.[1] ?? ''
    const system =
      /@media \(prefers-color-scheme: dark\) \{([\s\S]*?)\n {2}\}\n\}/.exec(css)?.[1] ?? ''
    for (const [name, block] of [
      ['[data-theme=dark]', explicit],
      ['prefers-color-scheme: dark', system],
    ]) {
      expect(block, `${name} 块缺失`).not.toBe('')
      expect(block, `${name} 没取消主按钮光晕`).toContain('--ember-glow: none;')
      expect(block, `${name} 没取消卡片阴影`).toContain('--ember-card-shadow: none;')
      expect(block, `${name} 没把卡片改成描边`).toContain(
        '--ember-card-border: var(--color-border-divider);',
      )
    }
  })

  it('焦点环用 2px brand + 2px 间隙,且 outline:none 一定配替代视觉', () => {
    expect(css).toContain('outline: var(--ember-focus-ring-width) solid var(--color-brand-default);')
    expect(css).toContain('outline-offset: var(--ember-focus-ring-width);')

    const withoutOutlineOnly = blocks.filter(
      (block) => block.includes('outline: none') && !block.includes('box-shadow'),
    )
    expect(withoutOutlineOnly, '这些规则只去掉了焦点环、没给替代视觉').toEqual([])
  })

  it('`.ember-popover` 按 W-5.4 page spec §3.2 取值(浅色 elev.2 / 深色描边无阴影 / 行高 40 / body 15)', () => {
    const popover = /\.ember-popover \{([\s\S]*?)\n\}/.exec(css)?.[1] ?? ''
    expect(popover, '.ember-popover 缺失').not.toBe('')
    expect(popover).toContain('background-color: var(--color-surface-card);')
    expect(popover).toContain('border-radius: var(--radius-md);')
    expect(popover).toContain('box-shadow: var(--ember-popover-shadow);')

    const explicit = /\[data-theme='dark'\] \{([\s\S]*?)\n\}/.exec(css)?.[1] ?? ''
    const system =
      /@media \(prefers-color-scheme: dark\) \{([\s\S]*?)\n {2}\}\n\}/.exec(css)?.[1] ?? ''
    for (const [name, block] of [
      ['[data-theme=dark]', explicit],
      ['prefers-color-scheme: dark', system],
    ]) {
      expect(block, `${name} 没取消浮层阴影`).toContain('--ember-popover-shadow: none;')
      expect(block, `${name} 没把浮层改成描边`).toContain(
        '--ember-popover-border: var(--color-border-divider);',
      )
    }

    const item = /\.ember-popover__item \{([\s\S]*?)\n\}/.exec(css)?.[1] ?? ''
    expect(item, '.ember-popover__item 缺失').not.toBe('')
    expect(item).toContain('min-height: var(--space-40);') // 行高 40
    expect(item).toContain('font-size: var(--font-size-body);') // 行内 body 15

    // 危险行只描边(§8.3 危险按钮 default),实底留给按压
    const danger = /\.ember-popover__item--danger \{([\s\S]*?)\n\}/.exec(css)?.[1] ?? ''
    expect(danger).toContain('border-color: var(--color-status-danger);')
    expect(danger).toContain('color: var(--color-status-danger);')
  })

  it('Web 布局几何四条齐全(page spec §3.2 第 4 条)', () => {
    for (const name of [
      '--ember-form-card-min',
      '--ember-form-card-max',
      '--ember-form-card-ratio',
      '--ember-legal-max',
    ]) {
      expect(declaredNames.has(name), `缺 ${name}`).toBe(true)
    }
  })
})

describe('ember-components.css:第二批 UI 细节', () => {
  it('禁用按钮有 border.divider 描边(深色 surface.sunken 与 surface.page 同色,否则按钮形状消失)', () => {
    const block = /\.ember-button:disabled \{([\s\S]*?)\n\}/.exec(css)?.[1] ?? ''
    expect(block, '.ember-button:disabled 缺失').not.toBe('')
    expect(block).toContain('border-color: var(--color-border-divider);')
  })

  it('EmberTextarea 不显示浏览器原生拖拽手柄(resize: none)', () => {
    const block = /\.ember-textarea__input \{([\s\S]*?)\n\}/.exec(css)?.[1] ?? ''
    expect(block, '.ember-textarea__input 缺失').not.toBe('')
    expect(block).toContain('resize: none;')
  })
})
