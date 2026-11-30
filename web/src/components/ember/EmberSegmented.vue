<script setup lang="ts" generic="T extends string">
/**
 * 两段式切换(W-5.3 page spec §3.2;回声页「推荐 / 关注」,后续设置页复用)。
 *
 * 与 `AppSegmented`(「心跳」期的 `role="group"` + `aria-pressed`)不是同一套语义:
 * 这里表达的是**视图切换**(同一块内容换一份数据),所以按 WAI-ARIA 的 tabs 模式给
 * `role="tablist"` + `role="tab"` + `aria-selected`(`AppSegmented` 留给真正的
 * 「多选一设置项」用)。
 *
 * 取值(spec §3.2,全部由 `ember-components.css` 的 `.ember-segmented*` 落地):
 * 未选 `surface.sunken` + `text.secondary`;选中 `brand.default` 12% 底 + `brand.default`
 * 字 w600;焦点环 2px `brand.default` + 2px 间隙;切换走 `spring.fast`(150ms)。
 *
 * 热区:每段 44 高 = Web 触控下限(§8.4);点已选中的段不发事件(免得父级拿同值重拉一次)。
 */
const props = defineProps<{
  /** 选项;`value` 回传给父组件,`label` 是展示文案 */
  options: readonly { value: T; label: string }[]
  /** 当前选中值(受控) */
  modelValue: T
  /** 无可见标题时的分组名,给读屏与 axe 用(`role="tablist"` 需要可访问名) */
  label: string
}>()

const emit = defineEmits<{ 'update:modelValue': [value: T] }>()

function pick(value: T): void {
  if (value === props.modelValue) return
  emit('update:modelValue', value)
}
</script>

<template>
  <div class="ember-segmented" role="tablist" :aria-label="props.label">
    <button
      v-for="option in props.options"
      :key="option.value"
      type="button"
      role="tab"
      class="ember-segmented__tab"
      :class="{ 'ember-segmented__tab--active': props.modelValue === option.value }"
      :aria-selected="props.modelValue === option.value"
      @click="pick(option.value)"
    >
      {{ option.label }}
    </button>
  </div>
</template>
