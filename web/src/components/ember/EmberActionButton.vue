<script setup lang="ts">
/**
 * 圆形动作钮(W-5.2 page spec §3.2 / §4):滑卡的「喜欢 / 跳过」,也可以是任何
 * 「单个动作」的圆钮。W-5.3–5.6 复用。
 *
 * 逐格对齐状态表(视觉在 `src/styles/ember-components.css`,类名 `ember-action-button*`):
 *
 * | 状态 | primary | neutral |
 * |---|---|---|
 * | default | `brand.default` 实底 + `brand.on` 图标 + `emberGlow` | `surface.card` + 1px `border.divider` + `text.tertiary` 图标 |
 * | pressed | `scale .97` + 光晕降至 50% | `surface.sunken` 底 + `scale .97` |
 * | disabled | `surface.sunken` 底 + `text.tertiary` 图标,**无光晕无按压** | 同左 |
 * | loading | 保持底与图标 + 尾随 16 转圈,禁点击 | 同左 |
 *
 * 三条实现纪律:
 * 1. **图标走默认插槽**:Regular / Fill 是两份组件(图标目录 `README.md`),一个 prop 装不下;
 * 2. **`label` 必填**:图标按钮必须有可读名(§8.4「语义标签」),loading 时自动补「处理中」;
 * 3. **不用 PrimeVue**:这里是单个动作的圆钮,没有 label 文本、没有 block/trailing 语义,
 *    原生 `button` 的键盘与 disabled 行为已经够用(与 `EmberButton` 的取舍不同,那边要
 *    PrimeVue 的 loading / aria 派生)。
 */
const props = withDefaults(
  defineProps<{
    /** 直径档位:56(次操作)/ 64(主操作) */
    size?: 56 | 64
    /** 主操作(喜欢)= brand 实底 + 光晕;次操作(跳过)= 卡片底 + 描边 */
    variant?: 'primary' | 'neutral'
    /** 读屏名(必填,§8.4) */
    label: string
    disabled?: boolean
    loading?: boolean
  }>(),
  { size: 56, variant: 'neutral', disabled: false, loading: false },
)

const emit = defineEmits<{ click: [MouseEvent] }>()

function onClick(event: MouseEvent): void {
  // 禁用 / 加载中一律不派发业务事件(与 `EmberButton` 同口径)
  if (props.disabled || props.loading) return
  emit('click', event)
}
</script>

<template>
  <button
    type="button"
    class="ember-action-button"
    :class="[
      `ember-action-button--${variant}`,
      `ember-action-button--${size}`,
      { 'ember-action-button--loading': loading },
    ]"
    :aria-label="loading ? `${label}，处理中` : label"
    :disabled="disabled || loading"
    @click="onClick"
  >
    <span class="ember-action-button__icon"><slot /></span>
    <span v-if="loading" class="ember-action-button__spinner" aria-hidden="true" />
  </button>
</template>
