import { flushPromises, mount } from '@vue/test-utils'
import { HttpResponse, http as mswHttp } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import MyQrCard from '@/features/friends/MyQrCard.vue'
import { primevuePlugin } from '../support/ember'
import { freshPinia } from '../support/pinia'
import { server } from '../support/server'

/**
 * 我的二维码(W1 / 计划 Task 17,契约 `users.md` §2.15)。
 *
 * `qrcode` 在 jsdom 里**出不了图**(它要真 canvas),所以这里按模块边界把它换成假实现:
 * 断言的是「拿服务端给的 payload 去调 `toDataURL`、把结果塞进 `<img>`」这条接线,
 * 不是二维码的像素。真实渲染由人验收(PR 正文「留给人验」)。
 */
const { toDataURL } = vi.hoisted(() => ({ toDataURL: vi.fn() }))
vi.mock('qrcode', () => ({ default: { toDataURL } }))

const ENDPOINT = '/api/v1/users/me/qr'

/** 服务端只给字符串(不是图片);`expires_at` 是 Unix 秒。 */
function qrBody(payload = 'chatapp://add/u/9?e=1765000600&k=abcdef', ttl = 600) {
  return { payload, expires_at: Math.floor(Date.now() / 1000) + ttl, ttl }
}

function mountCard() {
  return mount(MyQrCard, { global: { plugins: [freshPinia(), primevuePlugin] } })
}

/** 把 `mm:ss` 读成秒数,便于断言「在减少」。 */
function clockSeconds(w: ReturnType<typeof mountCard>): number {
  const text = w.find('.my-qr__clock').text()
  const [mm, ss] = text.split(':').map(Number)
  return mm * 60 + ss
}

describe('MyQrCard', () => {
  beforeEach(() => {
    toDataURL.mockReset()
    toDataURL.mockImplementation(async (text: string) => `data:image/png;base64,${text}`)
  })

  it('把 payload 渲染成二维码图片,并把 payload 原文印出来(方便 PC 复制)', async () => {
    server.use(mswHttp.get(ENDPOINT, () => HttpResponse.json(qrBody())))
    const w = mountCard()
    await flushPromises()

    expect(toDataURL).toHaveBeenCalledWith(
      'chatapp://add/u/9?e=1765000600&k=abcdef',
      expect.anything(),
    )
    const img = w.find('img.my-qr__image')
    expect(img.attributes('src')).toBe('data:image/png;base64,chatapp://add/u/9?e=1765000600&k=abcdef')
    expect(img.attributes('alt')).toBe('我的邀请二维码')
    expect(w.text()).toContain('chatapp://add/u/9?e=1765000600&k=abcdef')
    // Web 不扫码(设计决策 4):页面上必须说清方向
    expect(w.text()).toContain('扫码请在 App 里操作')
  })

  it('倒计时从 ttl 起算并在减少', async () => {
    server.use(mswHttp.get(ENDPOINT, () => HttpResponse.json(qrBody())))
    const w = mountCard()
    await flushPromises()

    const first = clockSeconds(w)
    expect(first).toBeGreaterThan(590)

    await new Promise((resolve) => setTimeout(resolve, 1200))
    expect(clockSeconds(w)).toBeLessThan(first)
  })

  it('点「换一张」重新签发,并换成新的 payload', async () => {
    let calls = 0
    server.use(
      mswHttp.get(ENDPOINT, () => {
        calls += 1
        return HttpResponse.json(qrBody(calls === 1 ? 'chatapp://add/u/9?e=1&k=one' : 'chatapp://add/u/9?e=2&k=two'))
      }),
    )
    const w = mountCard()
    await flushPromises()
    expect(w.text()).toContain('k=one')

    await w.find('.my-qr__refresh').trigger('click')
    await flushPromises()

    expect(calls).toBe(2)
    expect(w.text()).toContain('k=two')
  })

  it('到期自动重拉一张(600 秒窗口不会让用户举着过期码)', async () => {
    let calls = 0
    server.use(
      mswHttp.get(ENDPOINT, () => {
        calls += 1
        // 第一张只活 1 秒,重拉的那张恢复默认 ttl
        return HttpResponse.json(calls === 1 ? qrBody('chatapp://add/u/9?e=1&k=stale', 1) : qrBody('chatapp://add/u/9?e=2&k=fresh'))
      }),
    )
    const w = mountCard()
    await flushPromises()
    expect(w.text()).toContain('k=stale')

    await vi.waitFor(() => expect(w.text()).toContain('k=fresh'), { timeout: 4000 })
    expect(calls).toBe(2)
    expect(clockSeconds(w)).toBeGreaterThan(590)
  })

  it('签发失败时展示服务端文案', async () => {
    server.use(
      mswHttp.get(ENDPOINT, () =>
        HttpResponse.json(
          { code: 429, message: '签发过于频繁,请稍后再试', request_id: 'r' },
          { status: 429 },
        ),
      ),
    )
    const w = mountCard()
    await flushPromises()

    expect(w.find('.my-qr__error').text()).toContain('签发过于频繁')
    expect(w.find('img.my-qr__image').exists()).toBe(false)
  })
})
