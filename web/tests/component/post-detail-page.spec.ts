import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { HttpResponse, http as mswHttp } from 'msw'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, describe, expect, it } from 'vitest'
import PostDetailPage from '@/features/square/PostDetailPage.vue'
import { useSessionStore } from '@/stores/session'
import { freshPinia } from '../support/pinia'
import { primevuePlugin } from '../support/ember'
import { server } from '../support/server'

const post = {
  id: 5,
  author: { user_id: 3, nickname: '小雨', avatar_url: null },
  text: '正文',
  images: [],
  like_count: 0,
  comment_count: 1,
  liked_by_me: false,
  created_at: '2026-10-01T10:00:00Z',
}
const comment = {
  id: 1,
  author: { user_id: 4, nickname: '阿哲', avatar_url: null },
  text: '不错',
  parent_id: null,
  reply_to: null,
  reply_count: 0,
  replies: [],
  created_at: '2026-10-01T11:00:00Z',
}
const paged = (results: unknown[]) => ({
  count: results.length,
  next: null,
  previous: null,
  results,
})

function mountPage(id = '5') {
  return mount(PostDetailPage, {
    props: { id },
    global: {
      plugins: [createPinia(), primevuePlugin],
      stubs: { RouterLink: { template: '<a><slot /></a>' } },
    },
  })
}

/** 带 router 的挂载:顶栏返回、删除后回回声都走 router */
async function mountPageWithRouter(id = '5') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div/>' } },
      { path: '/home/square', name: 'square', component: { template: '<div/>' } },
    ],
  })
  await router.push('/')
  await router.isReady()
  const pinia = freshPinia()
  const w = mount(PostDetailPage, {
    props: { id },
    global: {
      plugins: [pinia, primevuePlugin, router],
      stubs: { RouterLink: { template: '<a><slot /></a>' } },
    },
  })
  return { w, router, pinia }
}

describe('PostDetailPage', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('渲染正文与评论', async () => {
    server.use(
      mswHttp.get('/api/v1/posts/5', () => HttpResponse.json(post)),
      mswHttp.get('/api/v1/posts/5/comments', () => HttpResponse.json(paged([comment]))),
    )
    const w = mountPage()
    await flushPromises()

    expect(w.text()).toContain('正文')
    expect(w.text()).toContain('不错')
    // 卡片容器是 .ember-card(AppCard 已随 Ember 迁移下线)
    expect(w.findAll('.ember-card').length).toBe(2)
  })

  it('没有评论时展示空态', async () => {
    server.use(
      mswHttp.get('/api/v1/posts/5', () => HttpResponse.json(post)),
      mswHttp.get('/api/v1/posts/5/comments', () => HttpResponse.json(paged([]))),
    )
    const w = mountPage()
    await flushPromises()

    expect(w.text()).toContain('还没有评论')
  })

  it('发表评论后出现在列表最前', async () => {
    server.use(
      mswHttp.get('/api/v1/posts/5', () => HttpResponse.json(post)),
      mswHttp.get('/api/v1/posts/5/comments', () => HttpResponse.json(paged([comment]))),
      mswHttp.post('/api/v1/posts/5/comments', () =>
        HttpResponse.json({
          id: 2,
          author: { user_id: 9, nickname: '我', avatar_url: null },
          text: '沙发',
          parent_id: null,
          reply_to: null,
          reply_count: 0,
          replies: [],
          created_at: '2026-10-01T12:00:00Z',
        }),
      ),
    )
    const w = mountPage()
    await flushPromises()

    await w.find('input[type="text"]').setValue('沙发')
    await w.find('.comment-list__submit').trigger('click')
    await flushPromises()

    expect(w.findAll('.comment-list__item')[0].text()).toContain('沙发')
  })

  it('含楼中楼回复时,顶层评论已取完就不显示「加载更多评论」', async () => {
    const withReply = {
      ...comment,
      reply_count: 1,
      replies: [
        {
          ...comment,
          id: 2,
          parent_id: 1,
          reply_to: { user_id: 4, nickname: '阿哲' },
          text: '回复一',
        },
      ],
    }
    server.use(
      mswHttp.get('/api/v1/posts/5', () => HttpResponse.json({ ...post, comment_count: 2 })),
      mswHttp.get('/api/v1/posts/5/comments', () =>
        HttpResponse.json({ count: 1, next: null, previous: null, results: [withReply] }),
      ),
    )
    const w = mountPage()
    await flushPromises()

    expect(w.text()).toContain('评论 2')
    expect(w.find('.comment-list__load-more').exists()).toBe(false)
  })

  it('二级页顶栏:返回按钮 + 标题「动态详情」', async () => {
    server.use(
      mswHttp.get('/api/v1/posts/5', () => HttpResponse.json(post)),
      mswHttp.get('/api/v1/posts/5/comments', () => HttpResponse.json(paged([comment]))),
    )
    const { w } = await mountPageWithRouter()
    await flushPromises()

    expect(w.find('.ember-page-header__title').text()).toBe('动态详情')
    expect(w.find('.ember-page-header__back').attributes('aria-label')).toBe('返回')
  })

  it('自己的动态在详情页只给删除:确认后 DELETE 并回回声', async () => {
    let deleted = false
    server.use(
      mswHttp.get('/api/v1/posts/5', () => HttpResponse.json(post)),
      mswHttp.get('/api/v1/posts/5/comments', () => HttpResponse.json(paged([comment]))),
      mswHttp.delete('/api/v1/posts/5', () => {
        deleted = true
        return new HttpResponse(null, { status: 204 })
      }),
    )
    const { w, router, pinia } = await mountPageWithRouter()
    useSessionStore(pinia).$patch({ userId: 3 }) // post.author.user_id
    await flushPromises()

    await w.find('.post-card__more').trigger('click')
    expect(w.find('.post-card__menu-report').exists()).toBe(false)
    await w.find('.post-card__menu-delete').trigger('click')
    await flushPromises()
    await w.find('.post-card__dialog-confirm').trigger('click')
    await flushPromises()

    expect(deleted).toBe(true)
    expect(router.currentRoute.value.name).toBe('square')
  })

  it('点举报打开举报弹窗并提交', async () => {
    let body: unknown = null
    server.use(
      mswHttp.get('/api/v1/posts/5', () => HttpResponse.json(post)),
      mswHttp.get('/api/v1/posts/5/comments', () => HttpResponse.json(paged([comment]))),
      mswHttp.post('/api/v1/posts/5/report', async ({ request }) => {
        body = await request.json()
        return HttpResponse.json({}, { status: 201 })
      }),
    )
    const { w } = await mountPageWithRouter()
    await flushPromises()

    await w.find('.post-card__more').trigger('click')
    await w.find('.post-card__menu-report').trigger('click')
    await flushPromises()
    await w.find('input[value="harassment"]').setValue(true)
    await w.find('.report-dialog__submit').trigger('click')
    await flushPromises()

    expect(body).toMatchObject({ type: 'harassment' })
    expect(w.find('.post-detail__notice').text()).toContain('已收到举报')
  })

  it('动态 404 时展示提示,不重试', async () => {
    server.use(
      mswHttp.get('/api/v1/posts/5', () =>
        HttpResponse.json(
          { code: 40404, message: '动态不存在或不可见', request_id: 'r' },
          { status: 404 },
        ),
      ),
    )
    const w = mountPage()
    await flushPromises()

    expect(w.text()).toContain('动态不存在或不可见')
  })
})
