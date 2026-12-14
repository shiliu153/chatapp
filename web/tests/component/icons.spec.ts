import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { mount } from '@vue/test-utils'
import type { Component } from 'vue'
import { describe, expect, it } from 'vitest'
import IconArrowCounterClockwise from '@/components/icons/IconArrowCounterClockwise.vue'
import IconArrowsClockwise from '@/components/icons/IconArrowsClockwise.vue'
import IconArrowLeft from '@/components/icons/IconArrowLeft.vue'
import IconBell from '@/components/icons/IconBell.vue'
import IconBellFill from '@/components/icons/IconBellFill.vue'
import IconBellSlash from '@/components/icons/IconBellSlash.vue'
import IconBookmark from '@/components/icons/IconBookmark.vue'
import IconBookmarkFill from '@/components/icons/IconBookmarkFill.vue'
import IconCaretLeft from '@/components/icons/IconCaretLeft.vue'
import IconCaretLeftFill from '@/components/icons/IconCaretLeftFill.vue'
import IconCaretRight from '@/components/icons/IconCaretRight.vue'
import IconChatCircle from '@/components/icons/IconChatCircle.vue'
import IconChatCircleFill from '@/components/icons/IconChatCircleFill.vue'
import IconDotsThree from '@/components/icons/IconDotsThree.vue'
import IconEye from '@/components/icons/IconEye.vue'
import IconEyeFill from '@/components/icons/IconEyeFill.vue'
import IconFunnel from '@/components/icons/IconFunnel.vue'
import IconFunnelFill from '@/components/icons/IconFunnelFill.vue'
import IconGear from '@/components/icons/IconGear.vue'
import IconGearFill from '@/components/icons/IconGearFill.vue'
import IconHeart from '@/components/icons/IconHeart.vue'
import IconHeartFill from '@/components/icons/IconHeartFill.vue'
import IconImage from '@/components/icons/IconImage.vue'
import IconMagnifyingGlass from '@/components/icons/IconMagnifyingGlass.vue'
import IconMagnifyingGlassFill from '@/components/icons/IconMagnifyingGlassFill.vue'
import IconMicrophone from '@/components/icons/IconMicrophone.vue'
import IconPaperPlaneRight from '@/components/icons/IconPaperPlaneRight.vue'
import IconPencilSimple from '@/components/icons/IconPencilSimple.vue'
import IconSignOut from '@/components/icons/IconSignOut.vue'
import IconSmiley from '@/components/icons/IconSmiley.vue'
import IconSparkle from '@/components/icons/IconSparkle.vue'
import IconThumbsDown from '@/components/icons/IconThumbsDown.vue'
import IconThumbsDownFill from '@/components/icons/IconThumbsDownFill.vue'
import IconThumbsUp from '@/components/icons/IconThumbsUp.vue'
import IconThumbsUpFill from '@/components/icons/IconThumbsUpFill.vue'
import IconUser from '@/components/icons/IconUser.vue'
import IconUserFill from '@/components/icons/IconUserFill.vue'
import IconUsersThree from '@/components/icons/IconUsersThree.vue'
import IconUsersThreeFill from '@/components/icons/IconUsersThreeFill.vue'
import IconWaves from '@/components/icons/IconWaves.vue'
import IconWarning from '@/components/icons/IconWarning.vue'
import IconWavesFill from '@/components/icons/IconWavesFill.vue'
import IconX from '@/components/icons/IconX.vue'

/**
 * 图标体系的自证(W-5.0 page spec §3.1 / §6.1 第 4 条):
 *
 * 1. 每枚图标都是「装饰」—— `aria-hidden="true"`、`fill="currentColor"`、默认 20、`size` 可覆盖,
 *    语义由使用方的 `aria-label` 承担(规范 §8.4);
 * 2. **来源可追溯** —— 每个文件头写明 Phosphor / MIT / 形状未改,且 `README.md` 的已搬清单
 *    与本目录的文件一一对上(漏写清单 = 下一单找不到路径,抄错形状 = 换了图标却没人发现)。
 */
const ICONS: { file: string; component: Component }[] = [
  { file: 'IconArrowCounterClockwise', component: IconArrowCounterClockwise },
  { file: 'IconArrowsClockwise', component: IconArrowsClockwise },
  { file: 'IconArrowLeft', component: IconArrowLeft },
  { file: 'IconBell', component: IconBell },
  { file: 'IconBellFill', component: IconBellFill },
  { file: 'IconBellSlash', component: IconBellSlash },
  { file: 'IconBookmark', component: IconBookmark },
  { file: 'IconBookmarkFill', component: IconBookmarkFill },
  { file: 'IconCaretLeft', component: IconCaretLeft },
  { file: 'IconCaretLeftFill', component: IconCaretLeftFill },
  { file: 'IconCaretRight', component: IconCaretRight },
  { file: 'IconChatCircle', component: IconChatCircle },
  { file: 'IconChatCircleFill', component: IconChatCircleFill },
  { file: 'IconDotsThree', component: IconDotsThree },
  { file: 'IconEye', component: IconEye },
  { file: 'IconEyeFill', component: IconEyeFill },
  { file: 'IconFunnel', component: IconFunnel },
  { file: 'IconFunnelFill', component: IconFunnelFill },
  { file: 'IconGear', component: IconGear },
  { file: 'IconGearFill', component: IconGearFill },
  { file: 'IconHeart', component: IconHeart },
  { file: 'IconHeartFill', component: IconHeartFill },
  { file: 'IconImage', component: IconImage },
  { file: 'IconMagnifyingGlass', component: IconMagnifyingGlass },
  { file: 'IconMagnifyingGlassFill', component: IconMagnifyingGlassFill },
  { file: 'IconMicrophone', component: IconMicrophone },
  { file: 'IconPaperPlaneRight', component: IconPaperPlaneRight },
  { file: 'IconPencilSimple', component: IconPencilSimple },
  { file: 'IconSignOut', component: IconSignOut },
  { file: 'IconSmiley', component: IconSmiley },
  { file: 'IconSparkle', component: IconSparkle },
  { file: 'IconThumbsDown', component: IconThumbsDown },
  { file: 'IconThumbsDownFill', component: IconThumbsDownFill },
  { file: 'IconThumbsUp', component: IconThumbsUp },
  { file: 'IconThumbsUpFill', component: IconThumbsUpFill },
  { file: 'IconUser', component: IconUser },
  { file: 'IconUserFill', component: IconUserFill },
  { file: 'IconUsersThree', component: IconUsersThree },
  { file: 'IconUsersThreeFill', component: IconUsersThreeFill },
  { file: 'IconWarning', component: IconWarning },
  { file: 'IconWaves', component: IconWaves },
  { file: 'IconWavesFill', component: IconWavesFill },
  { file: 'IconX', component: IconX },
]

const DIR = resolve(process.cwd(), 'src/components/icons')

describe('图标体系:每个组件的形状与无障碍口径', () => {
  it.each(ICONS)('$file:装饰性 svg + currentColor + 默认 20 + Phosphor 单 path', ({ component }) => {
    const w = mount(component)
    expect(w.element.tagName.toLowerCase()).toBe('svg')
    expect(w.attributes('viewBox')).toBe('0 0 256 256')
    expect(w.attributes('fill')).toBe('currentColor')
    expect(w.attributes('width')).toBe('20')
    expect(w.attributes('height')).toBe('20')
    expect(w.attributes('aria-hidden')).toBe('true')
    expect(w.findAll('path')).toHaveLength(1)
    expect(w.find('path').attributes('d') ?? '').not.toBe('')
  })

  it.each(ICONS)('$file:size 可覆盖(16 / 20 / 24 三档,§6)', ({ component }) => {
    const w = mount(component, { props: { size: 24 } })
    expect(w.attributes('width')).toBe('24')
    expect(w.attributes('height')).toBe('24')
  })
})

describe('图标体系:来源可追溯(§6.1 第 4 条)', () => {
  const readme = readFileSync(resolve(DIR, 'README.md'), 'utf8')

  it('README 写明来源与许可证', () => {
    expect(readme).toContain('phosphoricons.com')
    expect(readme).toContain('github.com/phosphor-icons/core')
    expect(readme).toContain('MIT')
  })

  it.each(ICONS)('$file:文件头写明 Phosphor / MIT / 形状未改', ({ file }) => {
    const src = readFileSync(resolve(DIR, `${file}.vue`), 'utf8')
    expect(src).toContain('Phosphor')
    expect(src).toContain('MIT')
    expect(src).toContain('形状未改')
  })

  it.each(ICONS)('$file:已搬清单里有它(README 与目录双向可查)', ({ file }) => {
    expect(readme).toContain(`${file}.vue`)
  })

  it('清单没有多写(README 提到的组件文件都真的存在)', () => {
    const listed = [...readme.matchAll(/`(Icon[A-Za-z]+)\.vue`/g)].map((m) => m[1])
    expect(new Set(listed).size).toBe(ICONS.length)
    for (const name of new Set(listed)) {
      expect(() => readFileSync(resolve(DIR, `${name}.vue`))).not.toThrow()
    }
  })
})
