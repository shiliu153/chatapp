<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import Checkbox from 'primevue/checkbox'
import type { CheckboxPassThroughOptions } from 'primevue/checkbox'

/**
 * 准入页的复选框:实现基座 `primevue/checkbox`(无样式),视觉在
 * `src/styles/ember-components.css`(spec §8.3 / §8.4)。
 *
 * 输入本体铺满方块、完全透明 —— 热区与键盘焦点仍落在原生 `input` 上,
 * 视觉由 `.ember-checkbox__box` 画(所以 `:focus-visible + .box` 能给出焦点环)。
 * `error` 是**文字**:「颜色不是唯一线索」是 §8.4 的硬要求,只变红不算数;
 * 同时把 `aria-invalid` 落到 input 上、`aria-describedby` 指到那段文案。
 */
const props = withDefaults(
  defineProps<{
    modelValue: boolean
    label?: string
    error?: string
    disabled?: boolean
  }>(),
  { label: '', error: '', disabled: false },
)

const emit = defineEmits<{ 'update:modelValue': [boolean] }>()

const uid = useId()
const inputId = `ember-checkbox-${uid}`
const errorId = `${inputId}-error`

/** 只带 class 的本地 pt:让全局内联常态值退位,交给 CSS(理由见 ember-components.css 头部)。 */
const pt = computed<CheckboxPassThroughOptions>(() => ({
  root: { class: 'ember-checkbox__control', style: {} },
  input: {
    class: 'ember-checkbox__input',
    'aria-describedby': props.error ? errorId : undefined,
  },
  box: { class: 'ember-checkbox__box' },
  icon: { class: 'ember-checkbox__icon' },
}))

const root = ref<HTMLElement | null>(null)

/** 供调用方把焦点送回复选框(page spec §4「未勾选点击」把焦点还回去,不预先禁用按钮)。 */
defineExpose({
  focus: (): void => {
    root.value?.querySelector('input')?.focus()
  },
})
</script>

<template>
  <div
    ref="root"
    class="ember-checkbox"
    :class="{ 'ember-checkbox--error': !!error, 'ember-checkbox--disabled': disabled }"
  >
    <div class="ember-checkbox__row">
      <Checkbox
        unstyled
        binary
        :pt="pt"
        :input-id="inputId"
        :model-value="modelValue"
        :invalid="!!error"
        :disabled="disabled"
        @update:model-value="emit('update:modelValue', $event as boolean)"
      />
      <label v-if="label" class="ember-checkbox__label" :for="inputId">{{ label }}</label>
    </div>
    <p v-if="error" :id="errorId" class="ember-checkbox__error">{{ error }}</p>
  </div>
</template>
