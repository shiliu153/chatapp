import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { HttpResponse, http as mswHttp } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'
import SquarePage from '@/features/square/SquarePage.vue'
import { primevuePlugin } from '../support/ember'
import { freshPinia } from '../support/pinia'
import { server } from '../support/server'
import type { Post } from '@/api/types'

const post = (id: number): Post => ({
  id,
  author: { user_id: 3, nickname: '小雨', avatar_url: null },
  text: `第 ${id} 条`,
  images: [],
  like_count: 0,
  comment_count: 0,
  liked_by_me: false,
  is_favorited: false,
  created_at: '2026-10-01T10:00:00Z',
})

const page = (results: unknown[], overrides = {}) => ({
  count: results.length,
  next_cursor: null,
  has_more: false,
  results,
  ...overrides,
})

function mountPage() {
  return mount(SquarePage, {
    global: {
      plugins: [createPinia(), primevuePlugin],
      stubs: { RouterLink: { template: '<a><slot /></a>' } },
    },
  })
}

describe('SquarePage', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('渲染动态网格', async () => {
    server.use(
      mswHttp.get('/api/v1/posts', () => HttpResponse.json(page([post(1), post(2)]))),
    )
    const w = mountPage()
    await flushPromises()

    expect(w.findAll('.post-card')).toHaveLength(2)
    expect(w.find('.square__grid').exists()).toBe(true)
  })

  it('一级标题是「回声」,不再是「广场」(spec §5:一屏不能两个名字)', async () => {
    server.use(mswHttp.get('/api/v1/posts', () => HttpResponse.json(page([post(1)]))))
    const w = mountPage()
    await flushPromises()

    expect(w.find('.square__title').text()).toBe('回声')
    expect(w.text()).not.toContain('广场')
  })

  it('离开回声再回来,不会把同一条动态显示两次', async () => {
    // store 是全局单例:离开页面后 items 与游标都还在。再次进入时要重新拉第一页(替换),
    // 不能沿用 append 语义把同一页再拼一遍(2026-12-17 线上手测:同一条动态出现了两次)。
    server.use(
      mswHttp.get('/api/v1/posts', () => HttpResponse.json(page([post(1), post(2)]))),
    )
    const pinia = freshPinia()
    const options = {
      global: {
        plugins: [pinia, primevuePlugin],
        stubs: { RouterLink: { template: '<a><slot /></a>' } },
      },
    }

    const first = mount(SquarePage, options)
    await flushPromises()
    expect(first.findAll('.post-card')).toHaveLength(2)
    first.unmount()

    const second = mount(SquarePage, options)
    await flushPromises()

    expect(second.findAll('.post-card')).toHaveLength(2)
  })

  it('没有动态时展示空态', async () => {
    server.use(mswHttp.get('/api/v1/posts', () => HttpResponse.json(page([]))))
    const w = mountPage()
    await flushPromises()

    expect(w.find('.ember-empty').exists()).toBe(true)
    expect(w.find('.ember-empty__title').text()).toBe('回声还很安静')
  })

  it('加载失败展示错误态,重试后恢复', async () => {
    let calls = 0
    server.use(
      mswHttp.get('/api/v1/posts', () => {
        calls += 1
        return calls === 1
          ? HttpResponse.json(
              { code: 50002, message: '服务器开小差了', request_id: 'r' },
              { status: 500 },
            )
          : HttpResponse.json(page([post(1)]))
      }),
    )
    const w = mountPage()
    await flushPromises()
    expect(w.find('.ember-empty').exists()).toBe(true)
    expect(w.text()).toContain('服务器开小差了')

    await w.find('.square__retry').trigger('click')
    await flushPromises()
    expect(w.findAll('.post-card')).toHaveLength(1)
  })

  it('还有下一页时展示「加载更多」', async () => {
    server.use(
      mswHttp.get('/api/v1/posts', () =>
        HttpResponse.json(page([post(1)], { count: 2, next_cursor: 'c2', has_more: true })),
      ),
    )
    const w = mountPage()
    await flushPromises()

    expect(w.find('.square__more').exists()).toBe(true)
  })

  it('切到「关注」tab 走 /feed/following,可切回推荐', async () => {
    server.use(
      mswHttp.get('/api/v1/posts', () => HttpResponse.json(page([post(1)]))),
      mswHttp.get('/api/v1/feed/following', () => HttpResponse.json(page([post(9)]))),
    )
    const w = mountPage()
    await flushPromises()
    expect(w.text()).toContain('第 1 条')

    await w.findAll('.ember-segmented__tab')[1].trigger('click')
    await flushPromises()

    expect(w.find('.ember-segmented__tab--active').text()).toBe('关注')
    expect(w.text()).toContain('第 9 条')
    expect(w.text()).not.toContain('第 1 条')

    await w.findAll('.ember-segmented__tab')[0].trigger('click')
    await flushPromises()
    expect(w.text()).toContain('第 1 条')
  })

  it('点赞数为 0 时点数字不发请求(数字不是入口)', async () => {
    const paths: string[] = []
    server.use(
      mswHttp.get('/api/v1/posts', ({ request }) => {
        paths.push(new URL(request.url).pathname)
        return HttpResponse.json(page([post(1)]))
      }),
    )
    const w = mountPage()
    await flushPromises()

    await w.find('.post-card__like-count').trigger('click')
    await flushPromises()

    // 只有进页面那一次 /posts;点数字不该再打 /posts/1/likes
    expect(paths).toEqual(['/api/v1/posts'])
  })

  it('点收藏按钮打 /posts/{id}/favorite,并把书签点亮', async () => {
    let favorites = 0
    server.use(
      mswHttp.get('/api/v1/posts', () => HttpResponse.json(page([post(1)]))),
      mswHttp.post('/api/v1/posts/1/favorite', () => {
        favorites += 1
        return new HttpResponse(null, { status: 204 })
      }),
    )
    const w = mountPage()
    await flushPromises()

    await w.find('.post-card__favorite').trigger('click')
    await flushPromises()

    expect(favorites).toBe(1)
    expect(w.find('.post-card__favorite').classes()).toContain('post-card__favorite--active')
  })

  it('点举报打开举报弹窗,提交后给出回执', async () => {
    let body: unknown = null
    server.use(
      mswHttp.get('/api/v1/posts', () => HttpResponse.json(page([post(1)]))),
      mswHttp.post('/api/v1/posts/1/report', async ({ request }) => {
        body = await request.json()
        return HttpResponse.json({}, { status: 201 })
      }),
    )
    const w = mountPage()
    await flushPromises()

    await w.find('.post-card__more').trigger('click')
    await w.find('.post-card__menu-report').trigger('click')
    await flushPromises()
    await w.find('input[value="harassment"]').setValue(true)
    await w.find('.report-dialog__submit').trigger('click')
    await flushPromises()

    expect(body).toMatchObject({ type: 'harassment' })
    expect(w.find('.square__notice').text()).toContain('已收到举报')
  })

  it('关注 tab 空态:提示去推荐看看', async () => {
    server.use(
      mswHttp.get('/api/v1/posts', () => HttpResponse.json(page([]))),
      mswHttp.get('/api/v1/feed/following', () => HttpResponse.json(page([]))),
    )
    const w = mountPage()
    await flushPromises()

    await w.findAll('.ember-segmented__tab')[1].trigger('click')
    await flushPromises()

    expect(w.text()).toContain('还没有关注的人')
    expect(w.text()).toContain('去「推荐」看看')
  })
})
