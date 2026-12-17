import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { HttpResponse, http as mswHttp } from 'msw'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import PostComposePage from '@/features/square/PostComposePage.vue'
import { dailyQuestion } from '@/features/square/dailyQuestion'
import { readPostDraft, savePostDraft } from '@/features/square/postDraft'
import { useSessionStore } from '@/stores/session'
import { freshPinia } from '../support/pinia'
import { primevuePlugin } from '../support/ember'
import { server } from '../support/server'

async function mountPage() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: PostComposePage },
      { path: '/home/square', name: 'square', component: { template: '<div/>' } },
    ],
  })
  await router.push('/')
  await router.isReady()
  const pinia = freshPinia()
  const session = useSessionStore(pinia)
  session.$patch({ status: 'loggedIn', userId: 7 })
  const w = mount(RouterView, {
    global: { plugins: [pinia, router, primevuePlugin] },
  })
  await flushPromises()
  return { w, router, session }
}

describe('PostComposePage', () => {
  enableAutoUnmount(afterEach)
  afterEach(() => { vi.restoreAllMocks() })

  it('二级页顶栏:标题「发动态」+ 返回按钮;卡片标题不重复', async () => {
    const { w } = await mountPage()
    expect(w.get('.ember-page-header__title').text()).toBe('发动态')
    expect(w.get('.ember-page-header__back').attributes('aria-label')).toBe('返回')
    expect(w.get('.ember-auth-card__title').text()).toBe('动态内容')
  })

  it('今日一问按本地日期轮换，点选才填入，已有正文时不会覆盖', async () => {
    const morning = dailyQuestion(new Date(2026, 11, 15, 1))
    expect(dailyQuestion(new Date(2026, 11, 15, 23))).toBe(morning)
    expect(dailyQuestion(new Date(2026, 11, 16, 1))).not.toBe(morning)
    const { w } = await mountPage()
    const question = w.get('.post-compose__question p').text()
    expect(w.get('textarea').element.value).toBe('')
    expect(readPostDraft(7)).toBe('')
    await w.get('.post-compose__question button').trigger('click')
    expect(w.get('textarea').element.value).toBe(question + '\n')
    expect(w.find('.post-compose__question').exists()).toBe(false)
    expect(readPostDraft(7)).toBe(question + '\n')
  })

  it('离开立即重进恢复草稿，换号隔离，丢弃须确认', async () => {
    const first = await mountPage()
    await first.w.get('textarea').setValue('旧稿\n第二行')
    first.w.unmount()
    const { w, session } = await mountPage()
    expect(w.text()).toContain('已恢复本机文字草稿')
    expect(w.get('textarea').element.value).toBe('旧稿\n第二行')
    session.userId = 8
    await flushPromises()
    expect(w.get('textarea').element.value).toBe('')
    await w.get('textarea').setValue('另一份')
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
    await w.get('.post-compose__draft button').trigger('click')
    expect(readPostDraft(8)).toBe('另一份')
    await w.get('.post-compose__draft button').trigger('click')
    expect(confirm).toHaveBeenCalledTimes(2)
    expect(readPostDraft(8)).toBe('')
    expect(readPostDraft(7)).toBe('旧稿\n第二行')
    session.userId = 7
    await flushPromises()
    session.status = 'loggedOut'
    await flushPromises()
    expect(w.get('textarea').element.value).toBe('')
  })

  it('只在本地预览图文，继续编辑保留原文和图片，离开前提示图片丢失', async () => {
    const { w, router } = await mountPage()
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:local-photo')
    const release = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const preview = w.get('.post-compose__actions button')
    expect(preview.attributes('disabled')).toBeDefined()
    const input = w.get('input[type=file]')
    Object.defineProperty(input.element, 'files', { value: [new File(['x'], 'photo.jpg')] })
    await input.trigger('change')
    await preview.trigger('click')
    expect(w.get('.post-card__image').attributes('src')).toBe('blob:local-photo')
    expect(w.find('.post-card__text').exists()).toBe(false)
    await preview.trigger('click')
    await w.get('textarea').setValue('  周末\n散步  ')
    await preview.trigger('click')
    expect(w.get('.post-card__text').text()).toBe('周末\n散步')
    expect(readPostDraft(7)).toBe('  周末\n散步  ')
    await preview.trigger('click')
    expect(w.get('textarea').element.value).toBe('  周末\n散步  ')
    expect(w.get('.post-compose__img').attributes('src')).toBe('blob:local-photo')
    vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
    await router.push({ name: 'square' })
    expect(router.currentRoute.value.path).toBe('/')
    await router.push({ name: 'square' })
    expect(release).toHaveBeenCalledWith('blob:local-photo')
  })

  it('本机存储失败时提示并保护离开，仍能继续编辑', async () => {
    const { w, router } = await mountPage()
    vi.spyOn(Storage.prototype, 'setItem').mockImplementationOnce(() => {
      throw new Error('quota')
    })
    await w.get('textarea').setValue('第一次')
    expect(w.text()).toContain('无法保存草稿')
    vi.spyOn(window, 'confirm').mockReturnValue(false)
    await router.push({ name: 'square' })
    expect(router.currentRoute.value.path).toBe('/')
    await w.get('textarea').setValue('第二次')
    expect(readPostDraft(7)).toBe('第二次')
    expect(w.text()).not.toContain('无法保存草稿')
  })

  it('最后一次保存失败，发布成功仍能清除本次编辑留下的旧稿', async () => {
    server.use(mswHttp.post('/api/v1/posts', () => HttpResponse.json({ id: 10 })))
    const { w, router } = await mountPage()
    await w.get('textarea').setValue('旧稿')
    vi.spyOn(Storage.prototype, 'setItem').mockImplementationOnce(() => {
      throw new Error('quota')
    })
    await w.get('textarea').setValue('最终稿')
    expect(readPostDraft(7)).toBe('旧稿')
    const leave = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(leave)
    expect(leave.defaultPrevented).toBe(true)
    await w.get('.post-compose__submit').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.name).toBe('square')
    expect(readPostDraft(7)).toBe('')
  })

  it('发布失败保留草稿和预览，重试成功不清掉其他标签页的新内容', async () => {
    let calls = 0
    server.use(mswHttp.post('/api/v1/posts', () => {
      calls++
      return calls === 1
        ? HttpResponse.json({ code: 50002, message: '稍后重试', request_id: 'r' }, { status: 500 })
        : HttpResponse.json({ id: 9 })
    }))
    const { w, router } = await mountPage()
    await w.get('textarea').setValue('保留我')
    await w.get('.post-compose__actions button').trigger('click')
    expect(calls).toBe(0)
    await w.get('.post-compose__submit').trigger('click')
    await flushPromises()
    expect(w.get('.post-card__text').text()).toBe('保留我')
    expect(readPostDraft(7)).toBe('保留我')
    savePostDraft(7, '另一页的新草稿')
    await w.get('.post-compose__submit').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.name).toBe('square')
    expect(readPostDraft(7)).toBe('另一页的新草稿')
  })

  it('正文与图片都为空时不允许提交', async () => {
    const { w } = await mountPage()
    await w.find('.post-compose__submit').trigger('click')
    await flushPromises()

    // 校验失败落字段级 error(spec §5),不弹全局 Toast
    expect(w.find('.ember-field__error').text()).toContain('写点文字或选张图片吧')
  })

  it('正文走 EmberTextarea(maxlength=500)', async () => {
    const { w } = await mountPage()
    const textarea = w.find('textarea')

    expect(textarea.attributes('maxlength')).toBe('500')
    expect(textarea.classes()).toContain('ember-textarea__input')
  })

  it('提交成功跳回广场', async () => {
    server.use(
      mswHttp.post('/api/v1/posts', () =>
        HttpResponse.json({
          id: 9,
          author: { user_id: 3, nickname: '小雨', avatar_url: null },
          text: 'hi',
          images: [],
          like_count: 0,
          comment_count: 0,
          liked_by_me: false,
          created_at: '2026-10-01T10:00:00Z',
        }),
      ),
    )
    const { w, router } = await mountPage()
    await w.find('textarea').setValue('hi')
    await w.find('.post-compose__submit').trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/home/square')
    expect(readPostDraft(7)).toBe('')
  })

  it('单张超过 5MB 被前端拦下', async () => {
    const { w } = await mountPage()
    const big = new File([new Uint8Array(6 * 1024 * 1024)], 'big.jpg', { type: 'image/jpeg' })
    const input = w.find('input[type="file"]')
    Object.defineProperty(input.element, 'files', { value: [big] })
    await input.trigger('change')
    await flushPromises()

    expect(w.text()).toContain('单张图片不能超过 5MB')
  })

  it('超过 9 张被前端拦下', async () => {
    const { w } = await mountPage()
    const files = Array.from(
      { length: 10 },
      (_, i) => new File(['x'], `${i}.jpg`, { type: 'image/jpeg' }),
    )
    const input = w.find('input[type="file"]')
    Object.defineProperty(input.element, 'files', { value: files })
    await input.trigger('change')
    await flushPromises()

    expect(w.text()).toContain('最多 9 张图片')
  })
})
