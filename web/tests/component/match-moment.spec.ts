import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import { PhHeart } from '@phosphor-icons/vue'
import MatchMoment from '@/features/discovery/MatchMoment.vue'
import { REDUCED_MOTION_QUERY } from '@/features/discovery/swipe'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import type { Candidate } from '@/api/types'
import { primevuePlugin } from '../support/ember'

const candidate: Candidate = {
  user_id: 8,
  nickname: '小雨',
  gender: 'female',
  age: 26,
  city: '上海',
  bio: '',
  tags: [],
  photos: [{ id: 1, url: 'https://cdn/a.jpg', status: 'approved', order: 0 }],
}

/** 配对编排现在挂在 `primevue/dialog` 上,组件测试必须装与生产同一份插件。 */
function mountMoment(props: Record<string, unknown> = {}) {
  return mount(MatchMoment, {
    props: { candidate, ...props },
    global: { plugins: [primevuePlugin] },
  })
}

/** 把系统「减弱动态效果」偏好钉成指定值(jsdom 的 matchMedia 一律返回 false)。 */
function stubReducedMotion(reduce: boolean): () => void {
  const original = window.matchMedia
  window.matchMedia = ((query: string) => ({
    matches: reduce && query === REDUCED_MOTION_QUERY,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia
  return () => {
    window.matchMedia = original
  }
}

const SOURCE = readFileSync(
  resolve(process.cwd(), 'src/features/discovery/MatchMoment.vue'),
  'utf8',
)

/** 去掉注释:注释里会引用规范取值(如「960ms」「§7.3」),不能当代码判。 */
const CODE = SOURCE.replace(/\/\*[\s\S]*?\*\//g, '').replace(/<!--[\s\S]*?-->/g, '')

describe('MatchMoment', () => {
  it('展示配对文案与对方昵称', () => {
    const w = mountMoment()
    expect(w.text()).toContain('你们互相喜欢')
    expect(w.text()).toContain('小雨')
  })

  it('是一个真 dialog:role / aria-modal / 标题挂 aria-labelledby', () => {
    const w = mountMoment()
    const dialog = w.find('[role="dialog"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.attributes('aria-modal')).toBe('true')
    const labelledBy = dialog.attributes('aria-labelledby') ?? ''
    expect(labelledBy).not.toBe('')
    // 指向的那个 id 必须真实存在,否则 axe 判 critical(W-5.1 踩过)
    expect(w.find(`#${labelledBy}`).text()).toBe('你们互相喜欢')
  })

  it('「继续滑」派发 close', async () => {
    const w = mountMoment()
    await w.find('.match-moment__close').trigger('click')
    expect(w.emitted('close')).toHaveLength(1)
  })

  it('「去聊天」派发 chat,且不顺带触发 close', async () => {
    const w = mountMoment()
    await w.find('.match-moment__chat').trigger('click')
    expect(w.emitted('chat')).toHaveLength(1)
    expect(w.emitted('close')).toBeUndefined()
  })

  it('点面板任意处跳过(派发 close)', async () => {
    const w = mountMoment()
    await w.find('.match-moment').trigger('click')
    expect(w.emitted('close')).toHaveLength(1)
  })

  it('点遮罩也跳过(派发 close)', async () => {
    const w = mountMoment()
    const mask = w.find('.ember-dialog-panel-mask')
    await mask.trigger('mousedown')
    await mask.trigger('mouseup')
    expect(w.emitted('close')).toHaveLength(1)
  })

  it('双方都是 96 的 EmberAvatar,中间是 brand 色的 heart Fill', () => {
    const w = mountMoment()
    const avatars = w.findAllComponents(EmberAvatar)
    expect(avatars).toHaveLength(2)
    for (const avatar of avatars) {
      expect(avatar.props('size')).toBe(96)
      expect(avatar.props('glow')).toBe(true)
    }
    // 对方头像走 `photos[0]`
    expect(avatars[1].props('src')).toBe('https://cdn/a.jpg')
    const heart = w.findComponent(PhHeart)
    expect(heart.exists()).toBe(true)
    expect(heart.props('weight')).toBe('fill')
  })

  it('默认播放编排:staggered 装饰层在位', () => {
    const w = mountMoment()
    expect(w.find('.match-moment').classes()).toContain('match-moment--animate')
    expect(w.find('.match-moment__glow').exists()).toBe(true)
    expect(w.find('.match-moment__burst').exists()).toBe(true)
    expect(w.findAll('.match-moment__particle')).toHaveLength(10)
  })

  it('有共同标签 → 展示「你们都喜欢 X、Y」', () => {
    const w = mountMoment({
      myCity: '上海',
      sharedTags: [
        { id: 1, name: '运动', icon: 'sports' },
        { id: 3, name: '电影', icon: 'movie' },
        { id: 5, name: '音乐', icon: 'music' },
      ],
    })
    expect(w.find('.match-moment__icebreaker').text()).toBe(
      '你们都喜欢 运动、电影,不如从这儿聊起?',
    )
  })

  it('没有共同标签也不同城 → 整行不展示', () => {
    const w = mountMoment({ candidate: { ...candidate, city: '成都' }, myCity: '杭州' })
    expect(w.find('.match-moment__icebreaker').exists()).toBe(false)
  })

  it('没有共同标签但同城 → 只说城市', () => {
    const w = mountMoment({ candidate: { ...candidate, city: '杭州' }, myCity: '杭州' })
    expect(w.find('.match-moment__icebreaker').text()).toBe('你们都在 杭州')
  })
})

describe('MatchMoment:减弱动态效果(spec §7.3 / §8.4)', () => {
  it('prefers-reduced-motion: reduce → 直接完成帧,不带动画类也不渲染粒子', () => {
    const restore = stubReducedMotion(true)
    try {
      const w = mountMoment()
      const moment = w.find('.match-moment')
      expect(moment.classes()).not.toContain('match-moment--animate')
      // 位移动画只挂在 `--animate` 下;粒子与爆发环整个不渲染
      expect(w.find('.match-moment__particle').exists()).toBe(false)
      expect(w.find('.match-moment__burst').exists()).toBe(false)
      // 完成帧该有的东西一个不少:头像、标题、两个出口
      expect(w.findAllComponents(EmberAvatar)).toHaveLength(2)
      expect(w.text()).toContain('你们互相喜欢')
      expect(w.find('.match-moment__chat').exists()).toBe(true)
    } finally {
      restore()
    }
  })
})

describe('MatchMoment:取值纪律(spec §7.4 / §11.2)', () => {
  it('不写裸色值 / 裸曲线 / 写死时长', () => {
    const offenders = [
      ...CODE.matchAll(/#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?)\([^)]*\)/g),
      ...CODE.matchAll(/cubic-bezier\(|ease-in-out/g),
      ...CODE.matchAll(/\b\d+ms\b/g),
    ].map((m) => m[0])
    expect(offenders, `页面里不许出现这些取值:\n${offenders.join('\n')}`).toEqual([])
  })

  it('光晕只从 brand 派生(color-mix),不自己造颜色', () => {
    expect(CODE).toContain('color-mix(in srgb, var(--color-brand-default)')
    expect(CODE).toContain('radial-gradient(')
  })

  it('不引用任何心跳期别名(page spec §8 第 3 条的 grep 清单)', () => {
    const legacy = /--motion-|--ease-out|--gradient-heart|--text-emoji|--radius-discovery-card|--color-text[123]\b|--color-bg-(?:page|card)\b/.exec(
      CODE,
    )
    expect(legacy?.[0]).toBeUndefined()
  })
})
