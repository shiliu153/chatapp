import { onBeforeUnmount, onMounted, ref } from 'vue'

/**
 * 顶栏「滚动后补下边线」的状态(spec §9.4 + W-5.5 page spec §4「二级页」)。
 *
 * 为什么需要它:CSS 里没有「滚动到某处就给上个兄弟换个颜色」的选择器,而 `.ember-page-header`
 * 是 `position: sticky` 的类(不是组件),它自己不知道页面滚没滚。
 *
 * 只管一个布尔:滚动里不做计算、不读布局,用 `requestAnimationFrame` 把多次 scroll 合成一帧,
 * 监听用 `passive`。二级页都不在 `DesktopShell` 里,滚动发生在窗口上,所以监听 `window`。
 *
 * ```ts
 * const scrolled = usePageScrolled()
 * // <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
 * ```
 *
 * 参数说明:
 *   threshold: 判定「已经滚了」的像素阈值,默认 1(滚过 1px 就算,避免子像素抖动)。
 *
 * 返回参数:
 *   响应式布尔值:页面是否已滚动。
 */
export function usePageScrolled(threshold = 1) {
  const scrolled = ref(false)
  /** 待执行的 rAF 句柄;0 = 没有排队的帧 */
  let frame = 0

  function read(): void {
    frame = 0
    scrolled.value = window.scrollY > threshold
  }

  function onScroll(): void {
    if (frame) return
    frame = requestAnimationFrame(read)
  }

  onMounted(() => {
    read() // 刷新后停在半页时,首帧就要正确
    window.addEventListener('scroll', onScroll, { passive: true })
  })

  onBeforeUnmount(() => {
    window.removeEventListener('scroll', onScroll)
    if (frame) cancelAnimationFrame(frame)
  })

  return scrolled
}
