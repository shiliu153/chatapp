<script setup lang="ts">
import { computed, useId } from 'vue'
import InputText from 'primevue/inputtext'
import type { InputTextPassThroughOptions } from 'primevue/inputtext'

/**
 * 准入页的输入框:实现基座 `primevue/inputtext`(无样式),视觉在
 * `src/styles/ember-components.css`(spec §8.3「输入框」四格 + §8.4 无障碍口径)。
 *
 * 三条口径写在 props 里而不是页面里:
 * - `type`:text / tel / date 原样落地;`numeric` 不是合法 HTML 类型,落成
 *   `type=text` + `inputmode=numeric`(spec §3.3 对验证码的写法);
 * - `label`:视觉上仍是「占位符即标签」的旧形态,但读屏与 axe 需要真 label,
 *   所以渲染一个视觉隐藏的 `<label for>`(文案缺省取 placeholder);
 * - `error`:除了渲染 13 号红字,还把 `aria-invalid` 与 `aria-describedby` 指到那段文案
 *   —— 「颜色不是唯一线索」是 §8.4 的硬要求。
 *
 * `#prefix` 槽(W-5.4a 起):搜索框的放大镜前缀图标。槽内容按**装饰**处理(`aria-hidden`),
 * 语义仍由 `label` 承担;图标只占左侧、不参与 Tab 顺序,所以不会把焦点拐走。
 */
const props = withDefaults(
  defineProps<{
    modelValue: string
    type?: 'text' | 'tel' | 'date' | 'numeric'
    label?: string
    placeholder?: string
    /** 与 DOM 的 inputmode 一致;type=numeric 时自动是 numeric */
    inputmode?: 'text' | 'numeric' | 'tel'
    maxlength?: number
    error?: string
    disabled?: boolean
    autocomplete?: string
  }>(),
  {
    type: 'text',
    label: '',
    placeholder: '',
    inputmode: undefined,
    maxlength: undefined,
    error: '',
    disabled: false,
    autocomplete: undefined,
  },
)

const emit = defineEmits<{ 'update:modelValue': [string]; enter: [] }>()

const uid = useId()
const inputId = `ember-field-${uid}`
const errorId = `${inputId}-error`

/** 无障碍名:label 优先,没有就退回 placeholder(两者都没有时页面该补 label)。 */
const accessibleLabel = computed(() => props.label || props.placeholder)
const resolvedType = computed(() => (props.type === 'numeric' ? 'text' : props.type))
const resolvedInputmode = computed(() =>
  props.inputmode ?? (props.type === 'numeric' ? 'numeric' : undefined),
)

/** 只带 class 的本地 pt:让全局内联常态值退位,交给 CSS(理由见 ember-components.css 头部)。 */
const pt: InputTextPassThroughOptions = {
  root: { class: 'ember-field__input', style: {} },
}
</script>

<template>
  <div
    class="ember-field"
    :class="{ 'ember-field--error': !!error, 'ember-field--disabled': disabled }"
    @keyup.enter="emit('enter')"
  >
    <label v-if="accessibleLabel" class="ember-field__label" :for="inputId">
      {{ accessibleLabel }}
    </label>
    <div class="ember-field__control">
      <span v-if="$slots.prefix" class="ember-field__prefix" aria-hidden="true">
        <slot name="prefix" />
      </span>
      <InputText
        :id="inputId"
        unstyled
        :pt="pt"
        :model-value="modelValue"
        :type="resolvedType"
        :inputmode="resolvedInputmode"
        :placeholder="placeholder"
        :maxlength="maxlength"
        :disabled="disabled"
        :autocomplete="autocomplete"
        :invalid="!!error"
        :aria-describedby="error ? errorId : undefined"
        @update:model-value="emit('update:modelValue', $event as string)"
      />
    </div>
    <p v-if="error" :id="errorId" class="ember-field__error">{{ error }}</p>
  </div>
</template>
