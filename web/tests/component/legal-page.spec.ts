import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import LegalPage from '@/features/legal/LegalPage.vue'

describe('LegalPage', () => {
  it('用户协议', () => {
    const w = mount(LegalPage, { props: { kind: 'agreement' } })
    expect(w.find('.legal__title').text()).toBe('用户协议')
    expect(w.find('.legal__body').text()).toContain('年满 18 周岁')
  })

  it('隐私政策', () => {
    const w = mount(LegalPage, { props: { kind: 'privacy' } })
    expect(w.find('.legal__title').text()).toBe('隐私政策')
    expect(w.find('.legal__body').text()).toContain('自建的即时通讯服务')
  })

  it('正文与 App 的 legal_texts.dart 逐字一致(抽查关键句)', () => {
    const agreement = mount(LegalPage, { props: { kind: 'agreement' } }).find('.legal__body').text()
    const privacy = mount(LegalPage, { props: { kind: 'privacy' } }).find('.legal__body').text()
    expect(agreement).toContain('本协议为开发阶段草稿,最终版本以正式上架时的文本为准。')
    expect(privacy).toContain('如对本政策有疑问或需要投诉,请通过应用商店页面提供的联系方式与我们联系。')
  })

  it('隐私政策写明账号注销路径(商店与 App 备案材料会比对)', () => {
    const privacy = mount(LegalPage, { props: { kind: 'privacy' } }).find('.legal__body').text()
    expect(privacy).toContain('注销账号')
    expect(privacy).toContain('永久删除')
  })

  // 报告 S9 §3:隐私正文必须写清「模型供应商会处理哪些内容」,三层口径与
  // docs/api/bot.md §4.0 一致。这三条是用户以为自己「关干净了」的那个洞 —— 缺一条就等于
  // 正文又退回「关掉记忆就什么都不发」的一刀切说法。措辞与 App 侧逐字相同(裁决口径见
  // docs/superpowers/archive/specs/2026-12-11-s9-memory-switch-semantics-design.md §3)。
  it('隐私政策写清模型供应商处理的三层内容', () => {
    const privacy = mount(LegalPage, { props: { kind: 'privacy' } }).find('.legal__body').text()
    expect(privacy).toContain('模型供应商')
    expect(privacy).toContain('当前会话上下文')
    expect(privacy).toContain('跨会话摘要')
    expect(privacy).toContain('长期记忆')
  })

  it('隐私政策写清关掉记忆后第 1 层照常发送、第 2/3 层不再使用', () => {
    const privacy = mount(LegalPage, { props: { kind: 'privacy' } }).find('.legal__body').text()
    expect(privacy).toContain('这一层不受「记忆」开关控制')
    expect(privacy).toContain('所以它照常发送')
    expect(privacy).toContain('不再生成、也不再使用')
  })

  it('隐私政策写清关掉开关不等于删除,删除走「清空全部记忆」或解绑', () => {
    const privacy = mount(LegalPage, { props: { kind: 'privacy' } }).find('.legal__body').text()
    expect(privacy).toContain('不等于删除')
    expect(privacy).toContain('清空全部记忆')
    expect(privacy).toContain('同时清空 Ta 的记忆')
  })
})
