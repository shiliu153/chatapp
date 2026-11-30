<script setup lang="ts">
import { useId } from 'vue'
import ToggleSwitch from 'primevue/toggleswitch'
import type { ToggleSwitchPassThroughOptions } from 'primevue/toggleswitch'

/**
 * 开关(W-5.5a page spec §3.2;W-5.5b 的「隐身浏览」「通知设置」直接消费)。
 *
 * 实现基座是 `primevue/toggleswitch` 的无样式模式:键盘(空格 / 回车)、`role="switch"`、
 * `aria-checked`、`disabled` 都由它负责;视觉全部在 `src/styles/ember-components.css`
 * 的 `.ember-switch*`(开:轨道 `brand.default` + 滑块 `brand.on`;关:轨道
 * `surface.sunken` + 滑块 `text.tertiary`;focus-visible 2px `brand.default` + 2px 间隙)。
 *
 * **`label` 必填**(spec §7 第 2 条 / §8.4):开关不许只靠颜色表达状态,必须有可见的文字
 * 标签。它渲染成 `<label>` 的文案(隐式关联到原生 input,读屏念的是这句话)。
 *
 * `hideLabel` 只给「行标题已经写着同一句话」的场合(设置行的 `EmberSettingsTile` title):
 * 此时标签视觉隐藏、**语义不隐藏** —— 名字仍来自这句文案,而不是让开关变成无名控件。
 * 反过来,页面上必须真的有一句同义的可见文字,否则就是违规用法。
 */
const props = withDefaults(
  defineProps<{
    /** 受控值 */
    modelValue: boolean
    /** 开关的文字标签(可见;`hideLabel` 时只对读屏可见) */
    label: string
    /** 所在行的标题已经写着同一句话时把标签视觉隐藏(语义不移除) */
    hideLabel?: boolean
    disabled?: boolean
  }>(),
  { hideLabel: false, disabled: false },
)

const emit = defineEmits<{ 'update:modelValue': [value: boolean] }>()

const uid = useId()
/** 让原生 input 有 id,便于使用方在需要时用 `for` 关联;label 的隐式关联不依赖它。 */
const inputId = `ember-switch-${uid}`

/** 只带 class 的本地 pt:让全局内联常态值退位,交给 CSS(理由见 ember-components.css 头部)。 */
const pt: ToggleSwitchPassThroughOptions = {
  root: { class: 'ember-switch__control', style: {} },
  input: { class: 'ember-switch__input' },
  slider: { class: 'ember-switch__slider' },
  handle: { class: 'ember-switch__handle' },
}
</script>

<template>
  <label class="ember-switch" :class="{ 'ember-switch--disabled': props.disabled }">
    <ToggleSwitch
      unstyled
      :pt="pt"
      :input-id="inputId"
      :model-value="props.modelValue"
      :disabled="props.disabled"
      @update:model-value="emit('update:modelValue', $event as boolean)"
    />
    <span
      class="ember-switch__label"
      :class="{ 'ember-switch__label--hidden': props.hideLabel }"
    >
      {{ props.label }}
    </span>
  </label>
</template>
