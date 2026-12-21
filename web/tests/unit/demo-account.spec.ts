import { afterEach, describe, expect, it, vi } from 'vitest'

// 每个用例先改环境变量再重新 import:DEMO_ACCOUNT 是模块加载时算出来的常量
async function loadDemoAccount() {
  vi.resetModules()
  const { DEMO_ACCOUNT } = await import('@/features/auth/demoAccount')
  return DEMO_ACCOUNT
}

describe('演示账号开关', () => {
  afterEach(() => {
    vi.unstubAllEnvs()
  })

  it('两个环境变量都没配(.env.test 默认)→ 演示模式关闭', async () => {
    expect(await loadDemoAccount()).toBeNull()
  })

  it('两个都非空 → 演示模式启用', async () => {
    vi.stubEnv('VITE_DEMO_PHONE', '13800000000')
    vi.stubEnv('VITE_DEMO_PIN', '258369')
    expect(await loadDemoAccount()).toEqual({ phone: '13800000000', pin: '258369' })
  })

  it('只配了手机号 → 仍算未启用', async () => {
    vi.stubEnv('VITE_DEMO_PHONE', '13800000000')
    vi.stubEnv('VITE_DEMO_PIN', '')
    expect(await loadDemoAccount()).toBeNull()
  })
})
