import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { HttpResponse, http as mswHttp } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ProfileEditPage from '@/features/profile/ProfileEditPage.vue'
import { useProfileStore } from '@/stores/profile'
import { primevuePlugin } from '../support/ember'
import { freshPinia } from '../support/pinia'
import { server } from '../support/server'

const me = {
  id: 11,
  user_id: 9,
  phone: '13800000001',
  nickname: '小雨',
  gender: 'female',
  birthday: '2000-01-01',
  age: 26,
  city: '上海',
  bio: '你好',
  status: 'complete',
  ban_reason: '',
  missing_fields: [],
  tags: [],
  photos: [],
  preference: { target_gender: null, age_min: 18, age_max: 99, city: '' },
}

const tags = [
  { id: 1, name: '旅行', icon: 'plane' },
  { id: 2, name: '电影', icon: 'film' },
]

/** 昵称框是 NicknameField:用户改昵称会打预检接口(users.md §2.14),这里给个「可用」。 */
function nicknameAvailableHandler() {
  return mswHttp.get('/api/v1/users/nickname/available', ({ request }) => {
    const nickname = new URL(request.url).searchParams.get('nickname') ?? ''
    return HttpResponse.json({ nickname, available: true, reason: null, degraded: false })
  })
}

async function mountPage() {
  server.use(
    mswHttp.get('/api/v1/users/me', () => HttpResponse.json(me)),
    // 表单里嵌了 EmberTagPicker,它挂载时自己拉标签池(users.md §2.3)
    mswHttp.get('/api/v1/users/tags', () => HttpResponse.json(tags)),
    nicknameAvailableHandler(),
  )
  const pinia = freshPinia() // 预置状态的 pinia 必须与挂载时用的是同一个
  const store = useProfileStore()
  await store.load()
  const w = mount(ProfileEditPage, {
    global: { plugins: [pinia, primevuePlugin], stubs: { RouterLink: true } },
  })
  await flushPromises()
  return w
}

describe('ProfileEditPage', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('用现有资料预填表单', async () => {
    const w = await mountPage()
    expect((w.find('input[type="text"]').element as HTMLInputElement).value).toBe('小雨')
  })

  it('二级页顶栏:标题「编辑资料」+ 返回按钮,卡片标题不再重复', async () => {
    const w = await mountPage()
    expect(w.find('.ember-page-header__title').text()).toBe('编辑资料')
    expect(w.find('.ember-page-header__back').attributes('aria-label')).toBe('返回')
    expect(w.find('.ember-auth-card__title').text()).toBe('资料')
  })

  it('预览使用未保存的表单,只展示公开资料和过审照片,关闭后仍可继续编辑', async () => {
    const w = await mountPage()
    const store = useProfileStore()
    const save = vi.spyOn(store, 'save')
    const visit = vi.fn()
    server.use(mswHttp.get('/api/v1/users/9', () => {
      visit()
      return HttpResponse.json({})
    }))
    store.profile!.preference.city = '私密偏好城市'
    store.profile!.photos = [
      { id: 1, order: 0, status: 'pending', url: '/pending.jpg' },
      { id: 2, order: 1, status: 'approved', url: '/approved.jpg' },
      { id: 3, order: 2, status: 'rejected', url: '/rejected.jpg' },
    ]
    store.profile!.voice = { url: '/intro.m4a', status: 'ready', duration_ms: 12000 }
    await w.get('textarea').setValue('周末去露营')
    await w.get('.ember-tag-picker button').trigger('click')
    await w.get('.profile-edit__preview').trigger('click')
    await flushPromises()
    const dialog = w.get('[role="dialog"]')
    expect(dialog.text()).toContain('26 岁 · 上海')
    expect(dialog.text()).toContain('周末去露营')
    expect(dialog.text()).toContain('旅行')
    expect(dialog.find('.user-profile__voice').exists()).toBe(true)
    expect(dialog.get('.user-profile__photos img').attributes('src')).toBe('/approved.jpg')
    for (const value of [me.phone, me.birthday, '私密偏好城市', '/pending.jpg', '/rejected.jpg', '关注', '举报']) {
      expect(dialog.html()).not.toContain(value)
    }
    await dialog.get('.dialog__header button').trigger('click')
    expect(w.find('[role="dialog"]').exists()).toBe(false)
    expect((w.get('textarea').element as HTMLTextAreaElement).value).toBe('周末去露营')
    expect(store.profile!.bio).toBe('你好')
    expect(save).not.toHaveBeenCalled()
    expect(visit).not.toHaveBeenCalled()
    w.unmount()
  })

  it('改生日按上海日期显示周岁,没有过审照片不展示相册', async () => {
    // 在挂载前固定日期,避免 Vue 的事件时间戳落在模拟点击之后。
    vi.useFakeTimers({ toFake: ['Date'] })
    try {
      vi.setSystemTime(new Date('2026-12-14T16:01:00Z'))
      const w = await mountPage()
      for (const [day, age] of [['15', '24'], ['16', '23']]) {
        await w.get('input[type="date"]').setValue(`2002-12-${day}`)
        await w.get('.profile-edit__preview').trigger('click')
        await flushPromises()
        const dialog = w.get('[role="dialog"]')
        expect(dialog.text()).toContain(`${age} 岁`)
        expect(dialog.find('img').exists()).toBe(false)
        await dialog.get('.dialog__header button').trigger('click')
      }
      w.unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('提交后调用 PATCH 并展示成功反馈', async () => {
    let body: Record<string, unknown> | null = null
    server.use(
      mswHttp.get('/api/v1/users/me', () => HttpResponse.json(me)),
      mswHttp.get('/api/v1/users/tags', () => HttpResponse.json(tags)),
      nicknameAvailableHandler(),
      mswHttp.patch('/api/v1/users/me', async ({ request }) => {
        body = (await request.json()) as Record<string, unknown>
        return HttpResponse.json({ ...me, nickname: '阿泽' })
      }),
    )
    const pinia = freshPinia()
    const store = useProfileStore()
    await store.load()
    const w = mount(ProfileEditPage, { global: { plugins: [pinia, primevuePlugin], stubs: { RouterLink: true } } })
    await flushPromises()

    await w.find('input[type="text"]').setValue('阿泽')
    await w.find('.profile-edit__submit').trigger('click')
    await flushPromises()

    expect(body).toMatchObject({ nickname: '阿泽' })
    expect(w.text()).toContain('已保存')
  })

  it('未满 18 岁时展示后端文案', async () => {
    server.use(
      mswHttp.get('/api/v1/users/me', () => HttpResponse.json(me)),
      mswHttp.get('/api/v1/users/tags', () => HttpResponse.json(tags)),
      mswHttp.patch('/api/v1/users/me', () =>
        HttpResponse.json(
          { code: 40001, message: '未满 18 周岁不能使用本服务', request_id: 'r' },
          { status: 400 },
        ),
      ),
    )
    const pinia = freshPinia()
    const store = useProfileStore()
    await store.load()
    const w = mount(ProfileEditPage, { global: { plugins: [pinia, primevuePlugin], stubs: { RouterLink: true } } })
    await flushPromises()

    await w.find('.profile-edit__submit').trigger('click')
    await flushPromises()

    expect(w.text()).toContain('未满 18 周岁不能使用本服务')
  })

  it('改简介后可恢复上次保存的简介,只还原简介一栏(功能 09)', async () => {
    const w = await mountPage()
    // 没改过简介 → 不显示恢复入口
    expect(w.find('[data-test="profile-edit-bio-restore"]').exists()).toBe(false)

    await w.find('input[type="text"]').setValue('阿泽')
    await w.get('textarea').setValue('改坏了')
    const restore = w.find('[data-test="profile-edit-bio-restore"]')
    expect(restore.exists()).toBe(true)
    await restore.trigger('click')

    expect((w.get('textarea').element as HTMLTextAreaElement).value).toBe('你好')
    expect((w.find('input[type="text"]').element as HTMLInputElement).value).toBe('阿泽')
    // 恢复只改表单,不发请求
    expect(w.find('[data-test="profile-edit-bio-restore"]').exists()).toBe(false)
  })

  it('保存成功后基线同步:恢复到刚保存的简介(功能 09)', async () => {
    server.use(
      mswHttp.get('/api/v1/users/me', () => HttpResponse.json(me)),
      mswHttp.get('/api/v1/users/tags', () => HttpResponse.json(tags)),
      nicknameAvailableHandler(),
      mswHttp.patch('/api/v1/users/me', async ({ request }) => {
        const body = (await request.json()) as Record<string, unknown>
        return HttpResponse.json({ ...me, bio: body.bio })
      }),
    )
    const pinia = freshPinia()
    const store = useProfileStore()
    await store.load()
    const w = mount(ProfileEditPage, { global: { plugins: [pinia, primevuePlugin], stubs: { RouterLink: true } } })
    await flushPromises()

    await w.get('textarea').setValue('新简介')
    await w.find('.profile-edit__submit').trigger('click')
    await flushPromises()

    await w.get('textarea').setValue('又改坏了')
    await w.get('[data-test="profile-edit-bio-restore"]').trigger('click')
    expect((w.get('textarea').element as HTMLTextAreaElement).value).toBe('新简介')
  })
})
