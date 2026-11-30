<script setup lang="ts">
import { computed } from 'vue'

/**
 * 可点胶囊(spec §8.3「Chip」行,W-5.2 page spec §3.2):发现页的筛选入口、
 * 配对行的共同标签(W-5.3–5.6 复用)。
 *
 * 三态取值只按 §8.3 给:
 *
 * | 状态 | 取值 |
 * |---|---|
 * | 未选中 | 底 `surface.sunken` / 字 `text.secondary` |
 * | 选中 | 底 `brand.default` / 字 `brand.on`(外加 w600 一档,「颜色不是唯一线索」§8.4) |
 * | disabled | 底 `surface.sunken` / 字 `text.tertiary` |
 *
 * **不画描边**:§8.3 的 Chip 行只给底色与字色两种变化,选中靠实底表达。
 *
 * `as` 决定外壳:`button` = 可点(`disabled` 生效,热区 44 = Web 触控下限 §8.4);
 * `span` = 纯展示(配对行的共同标签,不可点也不参加 Tab 序)。
 */
const props = withDefaults(
  defineProps<{
    /** 可点外壳 或 纯展示外壳 */
    as?: 'button' | 'span'
    /** 选中态(筛选「已生效」、标签「已选」) */
    selected?: boolean
    /** 尺寸档:md = 44(热区下限);sm = 静态小号(配对行的共同标签) */
    size?: 'md' | 'sm'
    /** 覆盖读屏名;不给时按选中态自动补「已选中」 */
    label?: string
    disabled?: boolean
  }>(),
  { as: 'button', selected: false, size: 'md', label: '', disabled: false },
)

const emit = defineEmits<{ click: [MouseEvent] }>()

/** 可点态才派发;`as="span"` 与 disabled 都不响。 */
const interactive = computed(() => props.as === 'button' && !props.disabled)

function onClick(event: MouseEvent): void {
  if (!interactive.value) return
  emit('click', event)
}
</script>

<template>
  <component
    :is="props.as === 'button' ? 'button' : 'span'"
    class="ember-chip"
    :class="[
      `ember-chip--${props.size}`,
      { 'ember-chip--selected': props.selected, 'ember-chip--disabled': props.as === 'button' && props.disabled },
    ]"
    :type="props.as === 'button' ? 'button' : undefined"
    :disabled="props.as === 'button' ? props.disabled : undefined"
    :aria-label="props.as === 'button' ? props.label || undefined : undefined"
    @click="onClick"
  >
    <slot />
  </component>
</template>
