import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { HttpResponse, http as mswHttp } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'
import EmberPhotoGrid from '@/components/ember/EmberPhotoGrid.vue'
import { useProfileStore } from '@/stores/profile'
import { freshPinia } from '../support/pinia'
import { server } from '../support/server'

/**
 * `EmberPhotoGrid` 覆盖 W-5.5 page spec §4「照片格」的每一格:
 * 有图 / 上传中 / 失败 / 空位 / 超出上限,外加 §5 的「只读空态 = 三个空位 + 一句说明」。
 *
 * 另外钉住 page spec §7 第 1 条的**硬门槛**:`.photo-grid__input` 与 `.photo-grid__badge`
 * 两个类名必须还在 —— `ci-smoke` 靠它们上传照片并等过审,删了等于把冒烟门槛一起砍掉。
 */
function profileWithPhotos(count: number) {
  return {
    id: 11,
    user_id: 9,
    phone: '13800000001',
    nickname: '小雨',
    gender: 'female',
    birthday: '2000-01-01',
    age: 26,
    city: '上海',
    bio: '',
    status: 'complete',
    ban_reason: '',
    missing_fields: [],
    tags: [],
    photos: Array.from({ length: count }, (_, i) => ({
      id: i + 1,
      url: `https://cdn/${i}.jpg`,
      status: 'approved',
      order: i,
    })),
    preference: { target_gender: null, age_min: 18, age_max: 99, city: '' },
  }
}

/** 预置照片的 pinia 与挂载时传入的必须是同一个,否则组件里读到的是空 store。 */
async function mountGrid(count: number, props: Record<string, unknown> = {}) {
  server.use(mswHttp.get('/api/v1/users/me', () => HttpResponse.json(profileWithPhotos(count))))
  const pinia = freshPinia()
  const store = useProfileStore()
  await store.load()
  const w = mount(EmberPhotoGrid, { props, global: { plugins: [pinia] } })
  await flushPromises()
  return { w, store }
}

describe('EmberPhotoGrid:有图 / 角标 / e2e 契约', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('渲染已有照片与审核角标', async () => {
    const { w } = await mountGrid(2)
    expect(w.findAll('.ember-photo-grid__item')).toHaveLength(2)
    expect(w.findAll('.photo-grid__badge')[0].text()).toBe('已通过')
  })

  it('e2e 契约:上传 input 仍是 `.photo-grid__input`,角标仍是 `.photo-grid__badge`', async () => {
    const { w } = await mountGrid(0)
    expect(w.find('input.photo-grid__input').exists()).toBe(true)
    expect(w.find('.ember-photo-grid__add input.photo-grid__input').exists()).toBe(true)

    const { w: withPhotos } = await mountGrid(1)
    expect(withPhotos.findAll('.photo-grid__badge')).toHaveLength(1)
  })

  it('照片有替代文字,删除钮带位置化的可读名(§8.4)', async () => {
    const { w } = await mountGrid(2)
    expect(w.findAll('.ember-photo-grid__img')[1].attributes('alt')).toBe('第 2 张照片')
    expect(w.findAll('.ember-photo-grid__remove')[1].attributes('aria-label')).toBe('删除第 2 张照片')
  })
})

describe('EmberPhotoGrid:上传护栏与失败态', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('超过 5MB 的文件被前端拦下并给提示', async () => {
    const { w } = await mountGrid(0)
    const big = new File([new Uint8Array(6 * 1024 * 1024)], 'big.jpg', { type: 'image/jpeg' })
    const input = w.find('input[type="file"]')
    Object.defineProperty(input.element, 'files', { value: [big] })
    await input.trigger('change')
    await flushPromises()

    expect(w.text()).toContain('单张照片不能超过 5MB')
  })

  it('上传失败:露出后端文案(danger 行),加号格仍在(点它 = 重试)', async () => {
    server.use(
      mswHttp.get('/api/v1/users/me', () => HttpResponse.json(profileWithPhotos(0))),
      mswHttp.post('/api/v1/users/me/photos', () =>
        HttpResponse.json(
          { code: 41301, message: '存储空间已满,请先删除部分照片', request_id: 'r' },
          { status: 413 },
        ),
      ),
    )
    const pinia = freshPinia()
    const store = useProfileStore()
    await store.load()
    const w = mount(EmberPhotoGrid, { global: { plugins: [pinia] } })
    await flushPromises()

    const file = new File([new Uint8Array(8)], 'a.jpg', { type: 'image/jpeg' })
    const input = w.find('input[type="file"]')
    Object.defineProperty(input.element, 'files', { value: [file] })
    await input.trigger('change')
    await flushPromises()

    expect(w.text()).toContain('存储空间已满')
    expect(w.find('input.photo-grid__input').exists()).toBe(true)
  })

  it('已有 6 张时不再允许上传,并给原因文案', async () => {
    const { w } = await mountGrid(6)
    expect(w.find('input[type="file"]').exists()).toBe(false)
    expect(w.text()).toContain('最多 6 张')
  })

  it('删除调用后端并从网格移除', async () => {
    server.use(
      mswHttp.get('/api/v1/users/me', () => HttpResponse.json(profileWithPhotos(2))),
      mswHttp.delete('/api/v1/users/me/photos/1', () => new HttpResponse(null, { status: 204 })),
    )
    const pinia = freshPinia()
    const store = useProfileStore()
    await store.load()
    const w = mount(EmberPhotoGrid, { global: { plugins: [pinia] } })
    await flushPromises()

    await w.findAll('.ember-photo-grid__remove')[0].trigger('click')
    await flushPromises()

    expect(store.profile?.photos).toHaveLength(1)
  })
})

describe('EmberPhotoGrid:空位(§5「不整屏空态」)', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('只读且一张都没有:三个空位 + 「先传一张照片吧」', async () => {
    const { w } = await mountGrid(0, { editable: false })
    expect(w.findAll('.ember-photo-grid__slot')).toHaveLength(3)
    expect(w.text()).toContain('先传一张照片吧')
    // 只读形态不给删图钮
    expect(w.find('.ember-photo-grid__remove').exists()).toBe(false)
  })

  it('可编辑空:只有一个加号格(上传入口),不铺三个空位', async () => {
    const { w } = await mountGrid(0)
    expect(w.findAll('.ember-photo-grid__slot')).toHaveLength(1)
    expect(w.text()).not.toContain('先传一张照片吧')
  })
})
