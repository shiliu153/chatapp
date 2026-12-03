<script setup lang="ts">
import { computed, useId } from 'vue'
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
 *
 * `busy` 是 W-5.5b 补的「保存中」一档(page spec §4「开关行」第四格):请求在飞时
 * 禁用 + `aria-busy`,**但保持开关本身的视觉**(不去掉 `disabled` 的置灰就够了吗 ——
 * 不够:置灰会让人以为整行不能用了,而这里只是「正在落库」)。所以 `busy` 单独给一个
 * `ember-switch--busy` 类,CSS 里把轨道与滑块的不透明度留在 1,状态(开/关)照旧看得见。
 * `busy` 蕴含 `disabled`:连点第二下不该再发一次 PATCH。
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
    /** 保存中(禁用 + `aria-busy`,视觉保持开 / 关原样) */
    busy?: boolean
  }>(),
  { hideLabel: false, disabled: false, busy: false },
)

const emit = defineEmits<{ 'update:modelValue': [value: boolean] }>()

const uid = useId()
/** 让原生 input 有 id,便于使用方在需要时用 `for` 关联;label 的隐式关联不依赖它。 */
const inputId = `ember-switch-${uid}`

/** `busy` 蕴含禁用:保存中连点第二下不该再发一次 PATCH。 */
const isDisabled = computed(() => props.disabled || props.busy)

/**
 * 只带 class 的本地 pt:让全局内联常态值退位,交给 CSS(理由见 ember-components.css 头部)。
 *
 * `aria-busy` 必须挂在 **input 上**而不是根节点:根节点只是画轨道的那层 div,
 * 真正带 `role="switch"` 的控件是 input —— 读屏只认后者的状态。挂在外层的话
 * 「保存中」对辅助技术等于不存在(PrimeVue 的透传属性默认落在根节点)。
 */
const pt = computed<ToggleSwitchPassThroughOptions>(() => ({
  root: { class: 'ember-switch__control', style: {} },
  input: { class: 'ember-switch__input', 'aria-busy': props.busy ? 'true' : undefined },
  slider: { class: 'ember-switch__slider' },
  handle: { class: 'ember-switch__handle' },
}))
</script>

<template>
  <label
    class="ember-switch"
    :class="{ 'ember-switch--disabled': props.disabled, 'ember-switch--busy': props.busy }"
  >
    <ToggleSwitch
      unstyled
      :pt="pt"
      :input-id="inputId"
      :model-value="props.modelValue"
      :disabled="isDisabled"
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
