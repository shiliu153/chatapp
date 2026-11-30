<script setup lang="ts">
import { computed } from 'vue'
import IconArrowCounterClockwise from '@/components/icons/IconArrowCounterClockwise.vue'

/**
 * 撤销上一次滑卡的圆钮 + 30 秒倒计时环(discovery.md §3.9,W-5.2 page spec §3.5)。
 *
 * 环的长度就是「还剩多久」:满窗为整圈,归零就只剩灰色描边、按钮置灰。
 * 组件本身不碰 store 也不计时 —— 秒数与进度都由发现页从 store 传进来,
 * 这样倒计时状态只有一份,单测也能直接喂值。
 *
 * Ember 取值:直径 48 圆钮;进度环 `brand.default` + 底环 `border.divider`;
 * 字形换 Phosphor `arrow-counter-clockwise` 20(不再是 ↺ 字符)。
 */
const props = withDefaults(
  defineProps<{
    /** 剩余秒数,0 = 窗口已过(置灰) */
    secondsLeft: number
    /** 环的进度,1 = 满 30 秒,0 = 已过期 */
    progress: number
    /** 正在请求撤销:防连点 */
    busy?: boolean
  }>(),
  { busy: false },
)

const emit = defineEmits<{ undo: [] }>()

/** 环的半径与周长(viewBox 40×40,描边 3,留 1px 余量不被裁) */
const RADIUS = 17
const CIRCUMFERENCE = 2 * Math.PI * RADIUS

const disabled = computed(() => props.busy || props.secondsLeft <= 0)
const dashOffset = computed(
  () => CIRCUMFERENCE * (1 - Math.min(1, Math.max(0, props.progress))),
)
const label = computed(() =>
  disabled.value ? '撤销上一次滑卡(已超过 30 秒)' : `撤销上一次滑卡,还剩 ${props.secondsLeft} 秒`,
)

function onClick(): void {
  if (disabled.value) return
  emit('undo')
}
</script>

<template>
  <button
    type="button"
    class="undo-button"
    :class="{ 'undo-button--disabled': disabled }"
    :disabled="disabled"
    :aria-label="label"
    :title="label"
    @click="onClick"
  >
    <svg class="undo-button__ring" viewBox="0 0 40 40" aria-hidden="true">
      <circle
        class="undo-button__track"
        cx="20"
        cy="20"
        :r="RADIUS"
      />
      <circle
        class="undo-button__bar"
        cx="20"
        cy="20"
        :r="RADIUS"
        :stroke-dasharray="CIRCUMFERENCE"
        :stroke-dashoffset="dashOffset"
      />
    </svg>
    <IconArrowCounterClockwise :size="20" />
  </button>
</template>

<style scoped>
.undo-button {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  /* 48 圆钮(spec §3.5);热区即按钮本体,已在 Web 触控下限 44 之上(§8.4) */
  width: 48px;
  height: 48px;
  padding: 0;
  border: none;
  border-radius: var(--radius-pill);
  background-color: var(--color-surface-card);
  color: var(--color-brand-default);
  cursor: pointer;
  transition: color var(--ember-duration-fast) var(--ember-ease-fast);
}
.undo-button:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
.undo-button--disabled {
  color: var(--color-text-tertiary);
  cursor: not-allowed;
}
.undo-button__ring {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  transform: rotate(-90deg);
}
.undo-button__track,
.undo-button__bar {
  fill: none;
  stroke-width: 3;
}
.undo-button__track {
  stroke: var(--color-border-divider);
}
.undo-button__bar {
  stroke: var(--color-brand-default);
  stroke-linecap: round;
  /* 倒计时是「秒级进度」而不是弹性动效:linear 才对得上时间轴(spec §7.4 的 effects 档) */
  transition: stroke-dashoffset var(--ember-duration-gentle) var(--ember-ease-effects);
}
.undo-button--disabled .undo-button__bar {
  stroke: var(--color-border-divider);
}
/* reduced-motion:环不再补间,直接跳到当前进度 */
@media (prefers-reduced-motion: reduce) {
  .undo-button,
  .undo-button__bar {
    transition-duration: var(--ember-duration-effects);
    transition-timing-function: var(--ember-ease-effects);
  }
}
</style>
