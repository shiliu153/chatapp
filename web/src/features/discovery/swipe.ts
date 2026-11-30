/** 拖动多少像素才算一次滑卡(超过即判定,避免误触)。 */
export const SWIPE_THRESHOLD = 120

/** 纯函数:根据水平位移给出动作;未过阈值返回 null。 */
export function swipeDirection(dx: number): 'like' | 'pass' | null {
  if (dx >= SWIPE_THRESHOLD) return 'like'
  if (dx <= -SWIPE_THRESHOLD) return 'pass'
  return null
}

/** 系统「减弱动态效果」偏好的媒体查询串(spec §7.3 / §8.4)。 */
export const REDUCED_MOTION_QUERY = '(prefers-reduced-motion: reduce)'

/**
 * 读一次「减弱动态效果」系统偏好。
 *
 * 参数说明:
 * - 无。
 *
 * 返回参数:
 * - `boolean`:为真时滑卡**不做位移与旋转**(松手即判定,卡片直接换下一张)。
 *
 * 使用示例:
 * - `const style = prefersReducedMotion() ? { transform: 'none' } : cardStyle.value`
 *
 * 备注信息:
 * - 与 `ember-components.css` 的 `@media (prefers-reduced-motion: reduce)` 同口径;这里必须
 *   在 JS 侧再判一次,因为滑卡的位移是**行内 transform**(跟着手指实时算),CSS 媒体查询管不到它;
 * - jsdom / 老浏览器没有 `matchMedia` 时按「不减弱」处理(与 `stores/theme.ts` 同口径)。
 */
export function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false
  return window.matchMedia(REDUCED_MOTION_QUERY).matches
}
