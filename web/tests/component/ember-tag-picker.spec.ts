import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { HttpResponse, http as mswHttp } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'
import EmberTagPicker from '@/components/ember/EmberTagPicker.vue'
import { useProfileStore } from '@/stores/profile'
import { freshPinia } from '../support/pinia'
import { server } from '../support/server'

const tags = [
  { id: 1, name: '旅行', icon: 'plane' },
  { id: 2, name: '电影', icon: 'film' },
]

/**
 * `EmberTagPicker` 覆盖 W-5.5 page spec §4「标签选择」两格:未选 / 已选。
 * (第三格「超上限」在现有口径里不存在:后端对标签数量没有上限,`validate_tag_ids`
 * 只校验 id 存在 —— 见组件头注释第 2 条,等后端真加上限那一单再补这一格。)
 *
 * 组件是纯展示替换:pts / emits 与旧 `TagPicker` 一一对应(`v-model` 直挂),
 * 选中态换成 `EmberChip` 的 `brand.default` 实底(spec §8.3「Chip」)。
 */
async function mountPicker(modelValue: number[]) {
  server.use(mswHttp.get('/api/v1/users/tags', () => HttpResponse.json(tags)))
  const pinia = freshPinia()
  const store = useProfileStore()
  await store.loadTags()
  const w = mount(EmberTagPicker, { props: { modelValue }, global: { plugins: [pinia] } })
  await flushPromises()
  return w
}

describe('EmberTagPicker', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('渲染标签池并展示已选项(选中 = EmberChip 的 selected 态)', async () => {
    const w = await mountPicker([2])

    expect(w.findAll('.ember-chip')).toHaveLength(2)
    expect(w.findAll('.ember-chip')[1].classes()).toContain('ember-chip--selected')
    expect(w.findAll('.ember-chip')[0].classes()).not.toContain('ember-chip--selected')
  })

  it('是一组控件:role=group + 可读组名(§8.4)', async () => {
    server.use(mswHttp.get('/api/v1/users/tags', () => HttpResponse.json(tags)))
    const picker = mount(EmberTagPicker, { props: { modelValue: [] }, global: { plugins: [freshPinia()] } })
    await flushPromises()
    expect(picker.attributes('role')).toBe('group')
    expect(picker.attributes('aria-label')).toBe('兴趣标签')
  })

  it('点击未选项 → 追加到 modelValue', async () => {
    const w = await mountPicker([])

    await w.findAll('.ember-chip')[0].trigger('click')

    expect(w.emitted('update:modelValue')?.[0]).toEqual([[1]])
  })

  it('点击已选项 → 从 modelValue 移除', async () => {
    const w = await mountPicker([1, 2])

    await w.findAll('.ember-chip')[0].trigger('click')

    expect(w.emitted('update:modelValue')?.[0]).toEqual([[2]])
  })

  it('标签池拉取失败:说明原因,而不是静默空着', async () => {
    server.use(
      mswHttp.get('/api/v1/users/tags', () =>
        HttpResponse.json(
          { code: 500, message: '服务器开小差了', request_id: 'r' },
          { status: 500 },
        ),
      ),
    )
    const w = mount(EmberTagPicker, { props: { modelValue: [] }, global: { plugins: [freshPinia()] } })
    await flushPromises()

    expect(w.findAll('.ember-chip')).toHaveLength(0)
    expect(w.find('.ember-tag-picker__error').text()).toContain('服务器开小差了')
  })
})
