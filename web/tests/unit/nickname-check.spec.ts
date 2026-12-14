import { effectScope } from 'vue'
import { HttpResponse, delay, http as mswHttp } from 'msw'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  NICKNAME_DEBOUNCE_MS,
  useNicknameCheck,
  type NicknameCheck,
} from '@/features/profile/useNicknameCheck'
import { server } from '../support/server'

/**
 * 昵称实时预检(W1 / 计划 Task 16 Step 1):**先红后绿**的行为面。
 *
 * 钉住四件事,它们都在 `users.md` §2.14 的口径里:
 * 1. **400ms 防抖**:连续输入只发一次请求,且 400ms 内一次都不发;
 * 2. **六态**:`idle` / `checking` / `available` / `taken` / `invalid` / `offline`;
 * 3. **`degraded=true` 不展示「可用」**(降级期不给乐观暗示,但也不阻塞提交);
 * 4. **旧响应不覆盖新结果**(`AbortController` 取消在途请求)。
 */
const ENDPOINT = '/api/v1/users/nickname/available'

/** 预检接口的响应体(字段口径见 `NicknameAvailable`)。 */
function available(nickname: string, patch: Record<string, unknown> = {}) {
  return { nickname, available: true, reason: null, degraded: false, ...patch }
}

const scopes: { stop: () => void }[] = []

/** 在 effect scope 里建一份 composable(`onScopeDispose` 需要作用域才能收尾)。 */
function runCheck(options: Parameters<typeof useNicknameCheck>[0] = {}): NicknameCheck {
  const scope = effectScope()
  const api = scope.run(() => useNicknameCheck(options))!
  scopes.push(scope)
  return api
}

afterEach(() => {
  while (scopes.length > 0) scopes.pop()!.stop()
})

describe('useNicknameCheck', () => {
  it('400ms 防抖:连续输入只发一次,且窗口内一次都不发', async () => {
    const seen: string[] = []
    server.use(
      mswHttp.get(ENDPOINT, ({ request }) => {
        const nickname = new URL(request.url).searchParams.get('nickname') ?? ''
        seen.push(nickname)
        return HttpResponse.json(available(nickname))
      }),
    )

    const check = runCheck()
    check.onInput('小')
    check.onInput('小明')
    expect(check.state.value).toBe('checking')
    expect(seen).toEqual([])

    // 窗口内(< 400ms)一次都不该发
    await new Promise((resolve) => setTimeout(resolve, NICKNAME_DEBOUNCE_MS / 2))
    expect(seen).toEqual([])

    await vi.waitFor(() => expect(seen).toEqual(['小明']))
    expect(check.state.value).toBe('available')
    expect(check.message.value).toContain('可以用')
  })

  it('空串 / 纯空白回到 idle,不发请求', async () => {
    const handler = vi.fn(() => HttpResponse.json(available('x')))
    server.use(mswHttp.get(ENDPOINT, handler))

    const check = runCheck({ debounceMs: 0 })
    check.onInput('   ')
    await check.flush()

    expect(handler).not.toHaveBeenCalled()
    expect(check.state.value).toBe('idle')
    expect(check.message.value).toBe('')
  })

  it('已被占用 → taken', async () => {
    server.use(
      mswHttp.get(ENDPOINT, () =>
        HttpResponse.json({ nickname: '小明', available: false, reason: 'taken', degraded: false }),
      ),
    )

    const check = runCheck({ debounceMs: 0 })
    check.onInput('小明')
    await check.flush()

    expect(check.state.value).toBe('taken')
    expect(check.message.value).toContain('已经被占用')
    expect(check.confirmedAvailable.value).toBe(false)
  })

  it.each([
    ['too_short', '昵称不能为空'],
    ['too_long', '最多 20'],
    ['invalid_char', '不可见'],
    ['blocked_word', '不允许'],
  ])('输入不合法(%s)按 200 + reason 落到 invalid:%s', async (reason, text) => {
    server.use(
      mswHttp.get(ENDPOINT, () =>
        HttpResponse.json({ nickname: 'x', available: false, reason, degraded: false }),
      ),
    )

    const check = runCheck({ debounceMs: 0 })
    check.onInput('x')
    await check.flush()

    expect(check.state.value).toBe('invalid')
    expect(check.message.value).toContain(text)
    expect(check.confirmedAvailable.value).toBe(false)
  })

  it('degraded=true 时不展示「可用」绿勾(但也不阻塞)', async () => {
    server.use(
      mswHttp.get(ENDPOINT, () =>
        HttpResponse.json({ nickname: '小明', available: true, reason: null, degraded: true }),
      ),
    )

    const check = runCheck({ debounceMs: 0 })
    check.onInput('小明')
    await check.flush()

    expect(check.degraded.value).toBe(true)
    expect(check.state.value).toBe('available')
    expect(check.confirmedAvailable.value).toBe(false)
    expect(check.message.value).toContain('暂不可用')
  })

  it('网络失败 → offline(不把旧结论留在界面上)', async () => {
    server.use(mswHttp.get(ENDPOINT, () => HttpResponse.error()))

    const check = runCheck({ debounceMs: 0 })
    check.onInput('小明')
    await check.flush()

    expect(check.state.value).toBe('offline')
    expect(check.confirmedAvailable.value).toBe(false)
    expect(check.message.value).toContain('稍后重试')
  })

  it('旧请求晚回来不覆盖新结果(在途请求被取消)', async () => {
    server.use(
      mswHttp.get(ENDPOINT, async ({ request }) => {
        const nickname = new URL(request.url).searchParams.get('nickname') ?? ''
        // 「小明」故意慢且结论相反:它若覆盖了新结果,state 会变成 taken
        if (nickname === '小明') {
          await delay(80)
          return HttpResponse.json({ nickname, available: false, reason: 'taken', degraded: false })
        }
        return HttpResponse.json(available(nickname))
      }),
    )

    const check = runCheck({ debounceMs: 0 })
    check.onInput('小明')
    const first = check.flush()
    check.onInput('小红')
    const second = check.flush()

    await Promise.all([first, second])
    await new Promise((resolve) => setTimeout(resolve, 120))
    expect(check.state.value).toBe('available')
    expect(check.message.value).toContain('可以用')
  })

  it('flush() 跳过防抖立刻检查(提交前复核用)', async () => {
    const seen: string[] = []
    server.use(
      mswHttp.get(ENDPOINT, ({ request }) => {
        const nickname = new URL(request.url).searchParams.get('nickname') ?? ''
        seen.push(nickname)
        return HttpResponse.json(available(nickname))
      }),
    )

    const check = runCheck()
    check.onInput('小明')
    const state = await check.flush()

    expect(seen).toEqual(['小明'])
    expect(state).toBe('available')
  })
})
