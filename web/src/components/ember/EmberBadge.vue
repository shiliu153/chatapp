<script setup lang="ts">
import { computed } from 'vue'

/**
 * 未读角标(W-5.0 page spec §3.3 / §4 / §8.3「角标 default」):
 * `brand.default` 底 + `brand.on` 字 11/w700 + `radius.pill` + 最小 18×18。
 *
 * 取值与 `AppBadge`(「心跳」期)的差别只在语义档位:字号走 `micro` 档且**不跟随缩放**
 * (§4.2 / §8.4「`micro` 档不跟随」—— 数字一缩放就会撑破胶囊),深色下同样成立。
 *
 * 三个变体:
 * - 默认(有空间):显示数字,`0` **不渲染**(spec §5「未读数缺失 = 不渲染角标」),`> max` 显示 `99+`;
 * - `dot`:图标-only 侧栏用,缩成 8px 圆点、不显示数字,数量由外层导航行的
 *   `aria-label`(「N 条未读」)承担,所以圆点自身 `aria-hidden`(spec §4「icon-only」);
 * - `text`(W-5.5b 补,page spec §3.4「设备管理」那格的「当前设备」标记):同一套
 *   `brand.default` 胶囊,但内容是**短文案**而不是计数。为什么复用角标而不是另造一个
 *   「状态标签」组件:两者的视觉就是同一个胶囊(§8.3「角标 default」只规定了底/字/圆角/字号),
 *   多一个组件只会让「品牌色小胶囊」出现两套实现。文本形态不受 `count` 的「0 不渲染」约束。
 */
const props = withDefaults(
  defineProps<{
    /** 计数;`text` 变体下可省略 */
    count?: number
    /** 超过这个数显示「99+」(spec §4:≥100 → 99+) */
    max?: number
    /** 图标-only 模式:8px 圆点,不显示数字 */
    dot?: boolean
    /** 短文案标记(例如「当前设备」);给了就替代数字 */
    text?: string
  }>(),
  { count: 0, max: 99, dot: false, text: '' },
)

/** 有文案 → 文案形态一律渲染;否则按计数判(与迁移前一致:0 不渲染)。 */
const visible = computed(() => (props.text ? true : props.count > 0))
const label = computed(() => (props.count > props.max ? `${props.max}+` : String(props.count)))
</script>

<template>
  <span
    v-if="visible"
    class="ember-badge"
    :class="{ 'ember-badge--dot': props.dot, 'ember-badge--text': Boolean(props.text) }"
    :aria-hidden="props.dot ? 'true' : undefined"
  >
    <template v-if="!props.dot">{{ props.text || label }}</template>
  </span>
</template>
