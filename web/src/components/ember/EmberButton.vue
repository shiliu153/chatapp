<script setup lang="ts">
import { computed } from 'vue'
import Button from 'primevue/button'
import type { ButtonPassThroughOptions } from 'primevue/button'

/**
 * 准入页(以及后续 W-5.x)的按钮。实现基座是 `primevue/button` 的无样式模式:
 * 结构、键盘与 `disabled` / `loading` 语义由 PrimeVue 负责,视觉全部来自
 * `src/styles/ember-components.css`(spec §8.2 / §8.3)。
 *
 * `disabled` 由 `disableAttrs` 条件注入(见下):PrimeVue 的禁用态是
 * `$attrs.disabled || loading`,而 attrs 合并是后者覆盖前者,所以「不禁用」时
 * 这个键必须**根本不存在**,否则 loading 派生的禁用会被顶掉。
 *
 * 为什么 pt 里只有 `style: {}`:PrimeVue 的 part 合并是整格替换,本地 pt 的 `style`
 * 会整体顶掉全局那份内联常态值 —— 这里就是要它退位,好让 `:hover` / `:active` /
 * `:disabled` / `[data-theme='dark']` 这些伪类与主题分支接管(理由见该 CSS 头部)。
 */
const props = withDefaults(
  defineProps<{
    /** 主 / 次 / 文字 / 危险(spec §8.2) */
    variant?: 'primary' | 'secondary' | 'text' | 'danger'
    /** md = 44(Web 最小触控),lg = 52(准入页主按钮) */
    size?: 'md' | 'lg'
    block?: boolean
    disabled?: boolean
    loading?: boolean
    type?: 'button' | 'submit'
  }>(),
  {
    variant: 'primary',
    size: 'md',
    block: false,
    disabled: false,
    loading: false,
    type: 'button',
  },
)

const emit = defineEmits<{ click: [MouseEvent] }>()

const pt: ButtonPassThroughOptions = { root: { style: {} } }

/**
 * `disabled` 这个键在「不禁用」时必须**不存在**:传 `false` / `undefined` 都会把
 * PrimeVue 由 `loading` 派生的禁用态顶掉(它的 disabled = `$attrs.disabled || loading`,
 * 而 attrs 合并是后者覆盖前者)。
 */
const disableAttrs = computed<Record<string, unknown>>(() =>
  props.disabled ? { disabled: true } : {},
)

function onClick(event: MouseEvent): void {
  // 禁用 / 加载中一律不派发业务事件(与 AppButton 同口径)
  if (props.disabled || props.loading) return
  emit('click', event)
}
</script>

<template>
  <Button
    unstyled
    :pt="pt"
    :type="type"
    v-bind="disableAttrs"
    :loading="loading"
    :class="[
      'ember-button',
      `ember-button--${variant}`,
      `ember-button--${size}`,
      { 'ember-button--block': block, 'ember-button--loading': loading },
    ]"
    @click="onClick"
  >
    <slot />
    <span v-if="loading" class="ember-button__spinner" aria-hidden="true" />
  </Button>
</template>
