<script setup lang="ts">
import { computed, useId } from 'vue'
import Textarea from 'primevue/textarea'
import type { TextareaPassThroughOptions } from 'primevue/textarea'

/**
 * 多行输入框(W-5.3 page spec §3.2;回声页「发帖正文」用,W-5.4b 的聊天输入框复用)。
 *
 * 与 `EmberField` 是**同一套输入框口径**(spec §8.3 的 default / focus / error / disabled 四态),
 * 差别只在:高度按 `rows` 自适应且可纵向拉伸、`label` 与错误文案的结构一致 —— 所以这里
 * 复用 `.ember-field` / `.ember-field__input` 那组类,只多一层 `.ember-textarea__input`
 * 把固定 52 高换成「按行数长」。四态取值因此**只有一处实现**,不会与单行框漂移。
 *
 * `autoResize` 交给 `primevue/textarea` 自己做(输入时按内容重算高度):页面不必监听
 * `input` 手算 `scrollHeight`,也不必在提交后手动复位。
 */
const props = withDefaults(
  defineProps<{
    modelValue: string
    /** 可见行数;`autoResize` 时是**最小**高度 */
    rows?: number
    label?: string
    placeholder?: string
    maxlength?: number
    error?: string
    disabled?: boolean
    /** 输入时按内容自动长高(spec §3.2「高度自适应」) */
    autoResize?: boolean
  }>(),
  {
    rows: 5,
    label: '',
    placeholder: '',
    maxlength: undefined,
    error: '',
    disabled: false,
    autoResize: true,
  },
)

const emit = defineEmits<{ 'update:modelValue': [string] }>()

const uid = useId()
const inputId = `ember-textarea-${uid}`
const errorId = `${inputId}-error`

/** 无障碍名:label 优先,没有就退回 placeholder(两者都没有时页面该补 label)。 */
const accessibleLabel = computed(() => props.label || props.placeholder)

/** 只带 class 的本地 pt:让全局内联常态值退位,交给 CSS(理由见 ember-components.css 头部)。 */
const pt: TextareaPassThroughOptions = {
  root: { class: 'ember-field__input ember-textarea__input', style: {} },
}
</script>

<template>
  <div
    class="ember-field"
    :class="{ 'ember-field--error': !!error, 'ember-field--disabled': disabled }"
  >
    <label v-if="accessibleLabel" class="ember-field__label" :for="inputId">
      {{ accessibleLabel }}
    </label>
    <Textarea
      :id="inputId"
      unstyled
      :pt="pt"
      :model-value="modelValue"
      :rows="rows"
      :placeholder="placeholder"
      :maxlength="maxlength"
      :disabled="disabled"
      :auto-resize="autoResize"
      :invalid="!!error"
      :aria-describedby="error ? errorId : undefined"
      @update:model-value="emit('update:modelValue', $event as string)"
    />
    <p v-if="error" :id="errorId" class="ember-field__error">{{ error }}</p>
  </div>
</template>
