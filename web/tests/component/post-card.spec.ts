import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import PostCard from '@/features/square/PostCard.vue'
import type { Post } from '@/api/types'
import { primevuePlugin } from '../support/ember'

const base: Post = {
  id: 1,
  author: { user_id: 3, nickname: '小雨', avatar_url: null },
  text: '今天天气不错',
  images: [],
  like_count: 2,
  comment_count: 1,
  liked_by_me: false,
  is_favorited: false,
  created_at: '2026-10-01T10:00:00Z',
}

/** RouterLink 桩:保留 `to`,好断言「数字指向哪条路由」。 */
const RouterLinkStub = {
  props: ['to'],
  template: '<a :data-to="JSON.stringify(to)"><slot /></a>',
}

function mountCard(overrides: Partial<Post> = {}, mine = false) {
  return mount(PostCard, {
    props: { post: { ...base, ...overrides }, mine },
    global: { plugins: [primevuePlugin], stubs: { RouterLink: RouterLinkStub } },
  })
}

describe('PostCard', () => {
  it('展示作者、正文、点赞与评论数', () => {
    const w = mountCard()
    expect(w.text()).toContain('小雨')
    expect(w.text()).toContain('今天天气不错')
    // 点赞 / 评论 / 收藏是 Phosphor 图标 + 数字(emoji 已随 Ember 迁移下线)
    expect(w.find('.post-card__like svg').exists()).toBe(true)
    expect(w.find('.post-card__like-count').text()).toBe('2')
    expect(w.find('.post-card__comment').text()).toContain('1')
    expect(w.find('.post-card__comment svg').exists()).toBe(true)
    expect(w.find('.post-card__favorite svg').exists()).toBe(true)
  })

  it('卡容器走 .ember-card,作者头像取 40 档(spec §8.2 的六档之内)', () => {
    const w = mountCard()
    expect(w.classes()).toContain('ember-card')
    expect(w.find('.ember-avatar').classes()).toContain('ember-avatar--40')
  })

  it('已点赞时按钮为选中态', () => {
    const w = mountCard({ liked_by_me: true })
    expect(w.find('.post-card__like').classes()).toContain('post-card__like--active')
    expect(w.find('.post-card__like').attributes('aria-pressed')).toBe('true')
  })

  it('点击点赞按钮派发 like 事件', async () => {
    const w = mountCard()
    await w.find('.post-card__like').trigger('click')
    expect(w.emitted('like')).toHaveLength(1)
  })

  it('点赞数是独立入口:指向 /posts/{id}/likes,点它不触发 like', async () => {
    const w = mountCard()
    const count = w.find('a.post-card__like-count')

    expect(count.exists()).toBe(true)
    expect(count.attributes('data-to')).toContain('"name":"post-likes"')
    expect(count.attributes('data-to')).toContain('"id":1')

    await count.trigger('click')
    expect(w.emitted('like')).toBeUndefined()
  })

  it('0 赞时数字退化成纯文本,不可点', () => {
    const w = mountCard({ like_count: 0 })
    const count = w.find('.post-card__like-count')

    expect(count.text()).toBe('0')
    expect(count.element.tagName).toBe('SPAN')
    expect(count.classes()).toContain('post-card__like-count--zero')
    expect(w.find('a.post-card__like-count').exists()).toBe(false)
  })

  it('收藏按钮默认为未收藏,点击派发 favorite', async () => {
    const w = mountCard()
    expect(w.find('.post-card__favorite').classes()).not.toContain(
      'post-card__favorite--active',
    )
    expect(w.find('.post-card__favorite').attributes('aria-pressed')).toBe('false')

    await w.find('.post-card__favorite').trigger('click')
    expect(w.emitted('favorite')).toHaveLength(1)
  })

  it('已收藏时书签为高亮态', () => {
    const w = mountCard({ is_favorited: true })
    expect(w.find('.post-card__favorite').classes()).toContain('post-card__favorite--active')
    expect(w.find('.post-card__favorite').attributes('aria-pressed')).toBe('true')
  })

  it('图片数量决定网格类名', () => {
    expect(mountCard({ images: ['a'] }).find('.post-card__images--1').exists()).toBe(true)
    expect(mountCard({ images: ['a', 'b'] }).find('.post-card__images--2').exists()).toBe(true)
    expect(mountCard({ images: ['a', 'b', 'c'] }).find('.post-card__images--many').exists()).toBe(true)
  })

  it('右上角有更多按钮,菜单默认收起,点开才出现', async () => {
    const w = mountCard()
    const more = w.find('.post-card__more')
    expect(more.exists()).toBe(true)
    expect(more.attributes('aria-haspopup')).toBe('menu')
    expect(more.attributes('aria-expanded')).toBe('false')
    expect(w.find('.post-card__menu').exists()).toBe(false)

    await more.trigger('click')
    expect(w.find('.post-card__more').attributes('aria-expanded')).toBe('true')
    expect(w.find('.post-card__menu').exists()).toBe(true)
  })

  it('右上角菜单按 Esc 或点外面关闭', async () => {
    const w = mountCard()
    await w.find('.post-card__more').trigger('click')
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await w.vm.$nextTick()
    expect(w.find('.post-card__menu').exists()).toBe(false)

    await w.find('.post-card__more').trigger('click')
    document.body.click()
    await w.vm.$nextTick()
    expect(w.find('.post-card__menu').exists()).toBe(false)
  })

  it('删除 / 举报按归属二选一:自己的菜单只给删除,别人的只给举报', async () => {
    const mine = mountCard({}, true)
    await mine.find('.post-card__more').trigger('click')
    expect(mine.find('.post-card__menu-delete').exists()).toBe(true)
    expect(mine.find('.post-card__menu-report').exists()).toBe(false)

    const other = mountCard({}, false)
    await other.find('.post-card__more').trigger('click')
    expect(other.find('.post-card__menu-delete').exists()).toBe(false)
    const report = other.find('.post-card__menu-report')
    expect(report.exists()).toBe(true)
    await report.trigger('click')
    expect(other.emitted('report')).toHaveLength(1)
    // 点完菜单收起,不把弹层留在原地
    expect(other.find('.post-card__menu').exists()).toBe(false)
  })

  it('删除要过确认:取消则不删除', async () => {
    const w = mountCard({}, true)
    await w.find('.post-card__more').trigger('click')
    await w.find('.post-card__menu-delete').trigger('click')

    expect(w.find('.post-card__dialog').exists()).toBe(true)
    await w.find('.post-card__dialog-cancel').trigger('click')

    expect(w.emitted('delete')).toBeUndefined()
    expect(w.find('.post-card__dialog').exists()).toBe(false)
  })

  it('删除要过确认:确认才删除', async () => {
    const w = mountCard({}, true)
    await w.find('.post-card__more').trigger('click')
    await w.find('.post-card__menu-delete').trigger('click')
    await w.find('.post-card__dialog-confirm').trigger('click')

    expect(w.emitted('delete')).toHaveLength(1)
  })

  it('图片加载失败时退成占位,不显示破图', async () => {
    const w = mountCard({ images: ['/broken.png'] })
    await w.find('.post-card__image').trigger('error')

    expect(w.find('.post-card__image').exists()).toBe(false)
    expect(w.find('.post-card__image-fallback').exists()).toBe(true)
  })
})
