import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import LegalGate from '@/features/legal/LegalGate.vue'
import { isAgreed } from '@/features/legal/agreed'
import { primevuePlugin } from '../support/ember'

// 演示模式启用:组件挂载时读到非空 DEMO_ACCOUNT
vi.mock('@/features/auth/demoAccount', () => ({
  DEMO_ACCOUNT: { phone: '13800000000', pin: '258369' },
}))

const global = {
  plugins: [primevuePlugin],
  stubs: { RouterLink: { template: '<a><slot /></a>' } },
}

describe('LegalGate(演示模式)', () => {
  beforeEach(() => localStorage.clear())

  it('演示模式启用时首访不弹协议窗,也不改本地同意状态', () => {
    const w = mount(LegalGate, { global })
    expect(isAgreed()).toBe(false)
    expect(w.find('.legal-gate').exists()).toBe(false)
  })
})
