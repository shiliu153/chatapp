import { ref } from 'vue'
import type { Ref } from 'vue'

/**
 * 轻量提示:show() 显示文案并在 [durationMs] 后自动清空;连续 show 重置计时。
 *
 * 一个调用点只有**一份** `text`,所以呈现上**天然不堆叠**(spec §8.3「Toast」:
 * 新的顶替旧的)—— 再次 `show` 是替换文案并重置计时,不是排队再叠一条。
 *
 * 参数说明:
 *   durationMs: 自动消失的毫秒数;默认 2000,取 spec §8.3「Toast」行的 2s。
 *
 * 返回参数:
 *   `text`(响应式文案,空串 = 不渲染)、`show`(显示)、`clear`(立即清空)。
 *
 * 使用示例:
 *   `const toast = useToast(); toast.show('已复制')`,模板里配
 *   `<EmberToast :text="toast.text.value" />`。
 *
 * 备注信息:
 *   模板必须配 `EmberToast`(W-5.6b 起;`AppToast` 已退役),组件只负责外观与进出。
 */
export function useToast(durationMs = 2000): {
  text: Ref<string>
  show: (message: string) => void
  clear: () => void
} {
  const text = ref('')
  let timer: ReturnType<typeof setTimeout> | undefined

  function clear(): void {
    if (timer) clearTimeout(timer)
    timer = undefined
    text.value = ''
  }

  function show(message: string): void {
    clear()
    text.value = message
    timer = setTimeout(() => {
      text.value = ''
      timer = undefined
    }, durationMs)
  }

  return { text, show, clear }
}
