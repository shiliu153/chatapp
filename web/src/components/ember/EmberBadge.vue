<script setup lang="ts">
import { computed } from 'vue'

/**
 * 未读角标(W-5.0 page spec §3.3 / §4 / §8.3「角标 default」):
 * `brand.default` 底 + `brand.on` 字 11/w700 + `radius.pill` + 最小 18×18。
 *
 * 取值与 `AppBadge`(「心跳」期)的差别只在语义档位:字号走 `micro` 档且**不跟随缩放**
 * (§4.2 / §8.4「`micro` 档不跟随」—— 数字一缩放就会撑破胶囊),深色下同样成立。
 *
 * 两个变体:
 * - 默认(有空间):显示数字,`0` **不渲染**(spec §5「未读数缺失 = 不渲染角标」),`> max` 显示 `99+`;
 * - `dot`:图标-only 侧栏用,缩成 8px 圆点、不显示数字,数量由外层导航行的
 *   `aria-label`(「N 条未读」)承担,所以圆点自身 `aria-hidden`(spec §4「icon-only」)。
 */
const props = withDefaults(
  defineProps<{
    count: number
    /** 超过这个数显示「99+」(spec §4:≥100 → 99+) */
    max?: number
    /** 图标-only 模式:8px 圆点,不显示数字 */
    dot?: boolean
  }>(),
  { max: 99, dot: false },
)

const visible = computed(() => props.count > 0)
const label = computed(() => (props.count > props.max ? `${props.max}+` : String(props.count)))
</script>

<template>
  <span
    v-if="visible"
    class="ember-badge"
    :class="{ 'ember-badge--dot': props.dot }"
    :aria-hidden="props.dot ? 'true' : undefined"
  >
    <template v-if="!props.dot">{{ label }}</template>
  </span>
</template>
