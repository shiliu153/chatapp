<script setup lang="ts">
import { computed } from 'vue'
import EmberField from '@/components/ember/EmberField.vue'
import { useNicknameCheck } from './useNicknameCheck'

/**
 * 昵称输入框 + 实时预检提示(W1 / 计划 Task 16)。
 *
 * 为什么单独一枚组件而不是在两个页面各写一遍:`完善资料` 与 `编辑资料` 的昵称框**行为完全一致**
 * (400ms 防抖、六态文案、降级不显示绿勾),差异只有 label / placeholder 这些展示项。
 * 抽成组件后,「实时预检」的口径只有一处实现,页面只负责 v-model 与提交。
 *
 * 三条口径(来自 `users.md` §2.14,与 App 侧一致):
 * - 提示是**建议**不是拦截:不合法 / 已被占用都照常可提交,最终由后端唯一索引兜底(409 + 40902);
 * - `degraded=true` 时**不显示**绿色「可用」(`confirmedAvailable` 为假),文案改说明降级;
 * - 提示行挂 `aria-live="polite"`:读屏用户听到「这个昵称可以用」,不用去找颜色。
 */
const props = withDefaults(
  defineProps<{
    modelValue: string
    label?: string
    placeholder?: string
    maxlength?: number
    autocomplete?: string
  }>(),
  {
    label: '',
    placeholder: '',
    maxlength: undefined,
    autocomplete: undefined,
  },
)

const emit = defineEmits<{ 'update:modelValue': [string]; enter: [] }>()

const check = useNicknameCheck()

/** 提示行的语义色:可用 = success(降级时不取它);被占用 / 不合法 = danger;其余 = 二级文字。 */
const tone = computed(() => {
  if (check.confirmedAvailable.value) return 'success'
  if (check.state.value === 'taken' || check.state.value === 'invalid') return 'danger'
  return 'muted'
})

/** 用户输入才触发预检:预填(v-model 初始赋值)不该打接口。 */
function onInput(value: string): void {
  emit('update:modelValue', value)
  check.onInput(value)
}
</script>

<template>
  <div class="nickname-field">
    <EmberField
      :model-value="props.modelValue"
      :label="props.label"
      :placeholder="props.placeholder"
      :maxlength="props.maxlength"
      :autocomplete="props.autocomplete"
      @update:model-value="onInput"
      @enter="emit('enter')"
    />
    <p
      v-if="check.message.value"
      class="nickname-field__hint"
      :class="`nickname-field__hint--${tone}`"
      aria-live="polite"
    >
      {{ check.message.value }}
    </p>
  </div>
</template>

<style scoped>
.nickname-field {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}
/* 提示行:caption 13,语义色由 tone 决定(颜色不是唯一线索 —— 文案本身就说清了状态) */
.nickname-field__hint {
  margin: 0;
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.nickname-field__hint--success {
  color: var(--color-status-success);
}
.nickname-field__hint--danger {
  color: var(--color-status-danger);
}
.nickname-field__hint--muted {
  color: var(--color-text-secondary);
}
</style>
