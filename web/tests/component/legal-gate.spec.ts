import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it } from 'vitest'
import LegalGate from '@/features/legal/LegalGate.vue'
import { LEGAL_VERSION, isAgreed, markAgreed } from '@/features/legal/agreed'
import { agreementText } from '@/features/legal/agreement'
import { privacyText } from '@/features/legal/privacy'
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

  // 2026-12-17:产品更名「好巧 / HeyChance」,两份正文的「交友 Chat」→「好巧」——
  // 这条把「只改正文忘了升版」判红(上一版是 #802 抬到 5)。
  it('同意版本号已随改名正文改动抬到 6', () => {
    expect(LEGAL_VERSION).toBe(6)
    expect(agreementText).toContain('「好巧」')
    expect(privacyText).toContain('「好巧」')
  })

  it('协议与隐私正文是 PIN 口径,不再提验证码(与 App 逐字一致)', () => {
    expect(agreementText).toContain('请妥善保管手机号与 6 位 PIN')
    expect(agreementText).not.toContain('验证码')
    expect(privacyText).not.toContain('验证码')
  })

  it('弹窗里有协议与隐私两个可打开的链接', () => {
    const w = mount(LegalGate, { global })
    expect(w.text()).toContain('《用户协议》')
    expect(w.text()).toContain('《隐私政策》')
  })
})
