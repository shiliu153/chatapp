import { flushPromises, mount } from '@vue/test-utils'
import { HttpResponse, http as mswHttp } from 'msw'
import { createMemoryHistory, createRouter } from 'vue-router'
import { describe, expect, it } from 'vitest'
import FeedbackPage from '@/features/settings/FeedbackPage.vue'
import { primevuePlugin } from '../support/ember'
import { server } from '../support/server'

async function mountPage() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div/>' } },
      { path: '/settings', name: 'settings', component: { template: '<div/>' } },
    ],
  })
  await router.push('/')
  await router.isReady()
  const w = mount(FeedbackPage, { global: { plugins: [router, primevuePlugin] } })
  await flushPromises()
  return { w, router }
}

describe('FeedbackPage', () => {
  it('内容不足 10 字时提交禁用', async () => {
    const { w } = await mountPage()

    expect(w.find('.feedback__submit').attributes('disabled')).toBeDefined()
    await w.find('.feedback__content textarea').setValue('太短了')
    expect(w.find('.feedback__submit').attributes('disabled')).toBeDefined()
  })

  it('类型四选一是原生 radio 组(键盘与读屏自带语义)', async () => {
    const { w } = await mountPage()

    const radios = w.findAll('input[type="radio"]')
    expect(radios).toHaveLength(4)
    expect(w.findAll('.ember-radio-chip__label').map((node) => node.text())).toEqual([
      '功能建议',
      '问题反馈',
      '账号问题',
      '其他',
    ])
    // 默认选中第一项(功能建议)
    expect((radios[0].element as HTMLInputElement).checked).toBe(true)
  })

  it('选类型 + 填内容 + 提交成功后切成功态', async () => {
    let body: unknown = null
    server.use(
      mswHttp.post('/api/v1/feedback', async ({ request }) => {
        body = await request.json()
        return HttpResponse.json({ id: 1 }, { status: 201 })
      }),
    )
    const { w } = await mountPage()

    // 第二项 = 问题反馈(bug)
    await w.findAll('input[type="radio"]')[1].setValue(true)
    await w.find('.feedback__content textarea').setValue('消息偶尔重复出现两次')
    await w.find('.feedback__contact input').setValue('a@b.com')
    await w.find('.feedback__submit').trigger('click')
    await flushPromises()

    expect(body).toEqual({
      type: 'bug',
      content: '消息偶尔重复出现两次',
      contact: 'a@b.com',
    })
    expect(w.find('.feedback--done').exists()).toBe(true)
    expect(w.text()).toContain('已收到你的反馈')
  })

  it('提交失败展示后端文案并保留输入', async () => {
    server.use(
      mswHttp.post('/api/v1/feedback', () =>
        HttpResponse.json(
          { code: 429, message: '操作太快了', request_id: 'r' },
          { status: 429 },
        ),
      ),
    )
    const { w } = await mountPage()

    await w.find('.feedback__content textarea').setValue('消息偶尔重复出现两次')
    await w.find('.feedback__submit').trigger('click')
    await flushPromises()

    // 卡片内错误条(EmberFormCard 的 error 槽),不弹全局 Toast
    expect(w.find('.ember-auth-card__error').text()).toContain('操作太快了')
    expect((w.find('.feedback__content textarea').element as HTMLTextAreaElement).value).toBe(
      '消息偶尔重复出现两次',
    )
  })
})
