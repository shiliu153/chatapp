<script setup lang="ts">
import { computed, useId } from 'vue'

/**
 * 单选胶囊(准入页的「女生 / 男生」)。基座是**原生** `input[type=radio]`:
 * Web 的 radio 本来就是原生语义,focus / 键盘 / 读屏全都不用自己实现,
 * 视觉隐藏后用 `<label>` 画胶囊(spec §3.3「性别二选一」+ §8.3「Chip」)。
 */
const props = withDefaults(
  defineProps<{
    modelValue: string
    options: { value: string; label: string }[]
    /** 同一页面多组时用它区分原生 name;实际 name 会再拼一个实例唯一后缀 */
    name?: string
    /** 组的无障碍名(例如「性别」) */
    label?: string
    /** 等分铺满一行(准入页的性别二选一用它) */
    block?: boolean
    disabled?: boolean
  }>(),
  { name: 'ember-radio-chip', label: '', block: false, disabled: false },
)

const emit = defineEmits<{ 'update:modelValue': [string] }>()

const uid = useId()
const groupName = computed(() => `${props.name}-${uid}`)
</script>

<template>
  <div
    class="ember-radio-chip"
    :class="{ 'ember-radio-chip--block': block }"
    role="radiogroup"
    :aria-label="label || undefined"
  >
    <div v-for="option in options" :key="option.value" class="ember-radio-chip__option">
      <input
        :id="`${groupName}-${option.value}`"
        class="ember-radio-chip__input"
        type="radio"
        :name="groupName"
        :value="option.value"
        :checked="modelValue === option.value"
        :disabled="disabled"
        @change="emit('update:modelValue', option.value)"
      />
      <label class="ember-radio-chip__label" :for="`${groupName}-${option.value}`">
        {{ option.label }}
      </label>
    </div>
  </div>
</template>
