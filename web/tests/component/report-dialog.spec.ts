import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import ReportDialog from '@/features/moderation/ReportDialog.vue'
import { primevuePlugin } from '../support/ember'

/** 弹层里的 `EmberRadioChip` / `EmberTextarea` 基座是 PrimeVue,无样式模式必须装插件。 */
function mountDialog(props: { open: boolean; target: 'user' | 'post' }) {
  return mount(ReportDialog, { props, global: { plugins: [primevuePlugin] } })
}

describe('ReportDialog', () => {
  it('open 为 false 时不渲染', () => {
    expect(
      mountDialog({ open: false, target: 'post' })
        .find('.report-dialog')
        .exists(),
    ).toBe(false)
  })

  it('未选理由时不能提交', async () => {
    const w = mountDialog({ open: true, target: 'post' })
    await w.find('.report-dialog__submit').trigger('click')
    expect(w.text()).toContain('请选择举报理由')
    expect(w.emitted('submitted')).toBeUndefined()
  })

  it('选择理由后派发 submitted 并带上类型', async () => {
    const w = mountDialog({ open: true, target: 'post' })
    await w.find('input[value="porn"]').setValue(true) // porn
    await w.find('.report-dialog__submit').trigger('click')

    expect(w.emitted('submitted')?.[0]).toEqual(['porn', ''])
  })

  it('可以填补充说明', async () => {
    const w = mountDialog({ open: true, target: 'user' })
    await w.find('input[value="harassment"]').setValue(true)
    await w.find('textarea').setValue('一直发广告')
    await w.find('.report-dialog__submit').trigger('click')

    expect(w.emitted('submitted')?.[0]).toEqual(['harassment', '一直发广告'])
  })

  it('点取消派发 close', async () => {
    const w = mountDialog({ open: true, target: 'user' })
    await w.find('.report-dialog__cancel').trigger('click')
    expect(w.emitted('close')).toHaveLength(1)
  })
})
