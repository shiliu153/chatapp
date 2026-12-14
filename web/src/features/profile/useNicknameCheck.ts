import { computed, onScopeDispose, ref, type ComputedRef, type Ref } from 'vue'
import { parseApiError } from '@/api/error'
import { checkNickname } from '@/api/users'

/**
 * 昵称实时预检(W1 / 计划 Task 16,口径见 `users.md` §2.14)。
 *
 * 判定链条在服务端(格式校验 → 布隆过滤器 → 数据库),前端只做两件事:
 * **攒输入**(400ms 防抖)与**翻译结果**(六态 + 一句可直接展示的文案)。
 * 状态口径与 App 一致:`idle` / `checking` / `available` / `taken` / `invalid` / `offline`。
 *
 * 三条容易做错的:
 * 1. **不合法不是错误**:接口回 200 + `available=false` + `reason`,按 `reason` 提示,
 *    别抛到错误页去;
 * 2. **`degraded=true` 不展示「可用」**:过滤器不可用时结果来自数据库直查(依然正确,
 *    只是慢),但降级期不给乐观暗示 —— 判据是 `confirmedAvailable`,不是 `state`;
 * 3. **在途请求必须可取消**:输入变了就 `AbortController.abort()`,再加序号兜底
 *    (取消可能晚于响应到达),否则慢的那次会把新结论顶掉。
 */

/** 防抖窗口:400ms(`users.md` §2.14 与 App 侧同一口径)。 */
export const NICKNAME_DEBOUNCE_MS = 400

/** 预检的六个状态。 */
export type NicknameCheckState =
  | 'idle'
  | 'checking'
  | 'available'
  | 'taken'
  | 'invalid'
  | 'offline'

/** `reason` → 提示文案;未知原因回落一句通用话术(服务端新增取值时不会白屏)。 */
const REASON_TEXT: Record<string, string> = {
  taken: '这个昵称已经被占用了,换一个吧',
  blocked_word: '昵称里有不允许的字词',
  too_short: '昵称不能为空',
  too_long: '昵称最多 20 个字',
  invalid_char: '昵称里不能有不可见字符',
}

/** 各状态的提示文案(空串 = 不渲染提示行)。 */
const STATE_TEXT: Record<NicknameCheckState, string> = {
  idle: '',
  checking: '正在检查昵称…',
  available: '这个昵称可以用',
  taken: REASON_TEXT.taken,
  invalid: '这个昵称不可用',
  offline: '检查昵称失败,请稍后重试',
}

/** 降级(过滤器不可用)时的「可用」文案:说明慢但仍可用,不给绿勾。 */
const DEGRADED_TEXT = '实时校验暂不可用,提交时仍会校验'

export interface NicknameCheckOptions {
  /** 防抖窗口(毫秒);测试注入 0 用,生产别改 */
  debounceMs?: number
}

export interface NicknameCheck {
  /** 六态 */
  state: Ref<NicknameCheckState>
  /** 可直接展示的一句提示(空串 = 不渲染) */
  message: ComputedRef<string>
  /** 本次结果是否走了数据库兜底(布隆过滤器不可用) */
  degraded: Ref<boolean>
  /** **可以展示「可用」绿勾**:`available` 且非降级 */
  confirmedAvailable: ComputedRef<boolean>
  /** 输入事件:攒 400ms 后发请求 */
  onInput: (value: string) => void
  /** 跳过防抖立刻检查(提交前复核),返回最终状态 */
  flush: (value?: string) => Promise<NicknameCheckState>
  /** 取消在途请求与待发定时器(离开页面时用) */
  cancel: () => void
}

/**
 * 建一份昵称预检器。
 *
 * 参数说明:
 *   options: `debounceMs` 可覆盖防抖窗口(测试用,生产保持默认 400ms)。
 *
 * 返回参数:
 *   `NicknameCheck`(状态 / 文案 / 降级标记 / 输入回调 / 立即检查 / 取消)。
 *
 * 使用示例:
 *   `const nicknameCheck = useNicknameCheck()`;输入框 `@update:model-value="nicknameCheck.onInput"`,
 *   提交前 `await nicknameCheck.flush(nickname.value)`。
 *
 * 备注信息:
 *   必须在组件 `setup()` 里调用:`onScopeDispose` 负责收尾,裸调用会泄漏定时器。
 */
export function useNicknameCheck(options: NicknameCheckOptions = {}): NicknameCheck {
  const debounceMs = options.debounceMs ?? NICKNAME_DEBOUNCE_MS

  const state = ref<NicknameCheckState>('idle')
  const reason = ref<string | null>(null)
  const degraded = ref(false)
  /** 失败态的具体文案:429(限流)与网络失败不是同一句话 */
  const failureText = ref(STATE_TEXT.offline)
  /** 最近一次输入(strip 后),`flush()` 不带参数时用它 */
  const latest = ref('')

  let timer: ReturnType<typeof setTimeout> | undefined
  let controller: AbortController | undefined
  /** 请求序号:取消可能晚于响应,序号才是最终裁判 */
  let seq = 0

  const message = computed(() => {
    if (state.value === 'available') return degraded.value ? DEGRADED_TEXT : STATE_TEXT.available
    if (state.value === 'invalid') return REASON_TEXT[reason.value ?? ''] ?? STATE_TEXT.invalid
    if (state.value === 'offline') return failureText.value
    return STATE_TEXT[state.value]
  })

  const confirmedAvailable = computed(() => state.value === 'available' && !degraded.value)

  function cancel(): void {
    if (timer) clearTimeout(timer)
    timer = undefined
    controller?.abort()
    controller = undefined
  }

  /** 真正的请求:取消上一轮,按序号决定是否落地结果。 */
  async function run(value: string): Promise<NicknameCheckState> {
    controller?.abort()
    const mine = ++seq
    const local = new AbortController()
    controller = local
    state.value = 'checking'
    try {
      const result = await checkNickname(value, local.signal)
      if (mine !== seq) return state.value
      degraded.value = Boolean(result.degraded)
      reason.value = result.reason ?? null
      state.value = result.available ? 'available' : result.reason === 'taken' ? 'taken' : 'invalid'
    } catch (error) {
      // 被自己取消的那一轮不是失败,别把「检查失败」糊到新结论上
      if (local.signal.aborted || mine !== seq) return state.value
      const apiError = parseApiError(error)
      degraded.value = false
      reason.value = null
      failureText.value =
        apiError.status === 429 ? '检查太频繁,请稍后再试' : STATE_TEXT.offline
      state.value = 'offline'
    } finally {
      if (controller === local) controller = undefined
    }
    return state.value
  }

  function onInput(value: string): void {
    cancel()
    const trimmed = value.trim()
    latest.value = trimmed
    degraded.value = false
    reason.value = null
    if (!trimmed) {
      state.value = 'idle'
      return
    }
    state.value = 'checking'
    timer = setTimeout(() => {
      timer = undefined
      void run(trimmed)
    }, debounceMs)
  }

  async function flush(value?: string): Promise<NicknameCheckState> {
    cancel()
    const trimmed = (value ?? latest.value).trim()
    latest.value = trimmed
    if (!trimmed) {
      degraded.value = false
      reason.value = null
      state.value = 'idle'
      return state.value
    }
    return run(trimmed)
  }

  onScopeDispose(cancel)

  return { state, message, degraded, confirmedAvailable, onInput, flush, cancel }
}
