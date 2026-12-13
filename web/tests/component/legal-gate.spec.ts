import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it } from 'vitest'
import LegalGate from '@/features/legal/LegalGate.vue'
import { LEGAL_VERSION, isAgreed, markAgreed } from '@/features/legal/agreed'
import { primevuePlugin } from '../support/ember'

const stubs = { RouterLink: { template: '<a><slot /></a>' } }
const global = { plugins: [primevuePlugin], stubs }

describe('LegalGate', () => {
  beforeEach(() => localStorage.clear())

  it('未同意时展示弹窗,且必须勾选才能继续', async () => {
    const w = mount(LegalGate, { global })
    expect(isAgreed()).toBe(false)
    expect(w.find('.legal-gate').exists()).toBe(true)

    await w.find('.legal-gate__submit').trigger('click')
    expect(isAgreed()).toBe(false)
    expect(w.text()).toContain('请先阅读并同意')
  })

  it('勾选后同意 → 落盘并关闭弹窗', async () => {
    const w = mount(LegalGate, { global })
    await w.find('input[type="checkbox"]').setValue(true)
    await w.find('.legal-gate__submit').trigger('click')

    expect(isAgreed()).toBe(true)
    expect(w.find('.legal-gate').exists()).toBe(false)
  })

  it('已同意当前版本时不再展示', () => {
    markAgreed()
    const w = mount(LegalGate, { global })
    expect(w.find('.legal-gate').exists()).toBe(false)
  })

  it('协议升版后会重新弹一次(与 App 的 legalVersion 语义一致)', () => {
    localStorage.setItem('hb.legalAgreed', String(LEGAL_VERSION - 1))
    expect(isAgreed()).toBe(false)
    expect(mount(LegalGate, { global }).find('.legal-gate').exists()).toBe(true)
  })

  // 报告 S9:隐私正文加了「AI 搭子与模型供应商」一节,已同意旧版正文的人必须再看一遍,
  // 所以版本号跟着 App 的 `legalVersion = 4` 一起抬。这条把「只改正文忘了升版」判红。
  it('同意版本号已随 S9 正文改动抬到 4', () => {
    expect(LEGAL_VERSION).toBe(4)
  })

  it('弹窗里有协议与隐私两个可打开的链接', () => {
    const w = mount(LegalGate, { global })
    expect(w.text()).toContain('《用户协议》')
    expect(w.text()).toContain('《隐私政策》')
  })
})
