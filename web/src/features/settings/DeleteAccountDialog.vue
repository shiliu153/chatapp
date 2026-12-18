<script setup lang="ts">
/**
 * 注销账号的二次确认(W-5.5b;规范 §9.3「破坏性确认 = Dialog + 图标 + 明确动词」)。
 *
 * 基座 `primevue/dialog`(真焦点陷阱 + `aria-modal` + Esc / 点遮罩关闭),面板视觉复用
 * `.ember-dialog-panel`(480 / `radius.lg` / 内边距 24 / 深色描边),按钮 / 输入框换
 * `EmberButton` / `EmberField` —— 与 W-5.1 的协议闸门、W-5.4a 的删会话弹窗同一套。
 *
 * 业务口径一字未改:`DELETE /users/me` 仍由父级发,这里只负责**收集手机号**并把
 * 11 位数字校验做在提交前(与迁移前的正则、禁用逻辑完全一致)。
 *
 * 两处按 spec 补齐的态:
 * - `error`(spec §5「注销失败」):后端文案留在**弹窗内**,不关窗、不清输入,用户可直接重试;
 * - `busy`:请求在飞时确认键转圈并禁用,避免连点发出第二个 DELETE。
 */
import { computed, ref, useId, watch } from 'vue'
import Dialog from 'primevue/dialog'
import type { DialogPassThroughOptions } from 'primevue/dialog'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberField from '@/components/ember/EmberField.vue'
import { PhWarning } from '@phosphor-icons/vue'

const props = withDefaults(
  defineProps<{ open: boolean; busy?: boolean; error?: string }>(),
  { busy: false, error: '' },
)
const emit = defineEmits<{ close: []; submitted: [string] }>()

/** 注销后会被永久删除的内容(与 App 弹窗、隐私政策 §四口径一致)。 */
const CONSEQUENCES = [
  '个人资料、标签与全部照片',
  '配对关系与聊天关系',
  '你发布的动态与评论',
  '拉黑与举报记录',
  '账号本身(手机号将被释放)',
]

const uid = useId()
const dialogId = `delete-account-${uid}`
const cancelId = `${dialogId}-cancel`

const phone = ref('')
/** 本地校验文案(与后端错误分开:后者来自 props.error) */
const fieldError = ref('')

/** 11 位手机号才算填对 —— 原样沿用迁移前的判据 */
const valid = computed(() => /^\d{11}$/.test(phone.value.trim()))

// 每次打开都从干净状态开始(与 ReportDialog 同范式)
watch(
  () => props.open,
  (open) => {
    if (open) {
      phone.value = ''
      fieldError.value = ''
    }
  },
)

/** PrimeVue 的 `visible` 是 v-model:只把「关闭」这一个方向桥成 `close`。 */
const visible = computed({
  get: () => props.open,
  set: (value: boolean) => {
    if (!value) emit('close')
  },
})

/** 只带类名的本地 pt(理由见 `ember-components.css` 头部)。 */
const pt: DialogPassThroughOptions = {
  root: { class: 'ember-dialog-panel delete-dialog', style: {} },
  mask: { class: 'ember-dialog-panel-mask' },
}

function onSubmit(): void {
  if (!valid.value) {
    fieldError.value = '请输入 11 位手机号'
    return
  }
  fieldError.value = ''
  emit('submitted', phone.value.trim())
}
</script>

<template>
  <Dialog
    :id="dialogId"
    v-model:visible="visible"
    :pt="pt"
    :modal="true"
    :show-header="false"
    :draggable="false"
    :close-on-escape="true"
    :dismissable-mask="!props.busy"
    :initial-focus="`#${cancelId}`"
    append-to="self"
    unstyled
  >
    <div class="delete-dialog__card">
      <!-- 破坏性确认必须带图标 + 明确动词(§9.3):红色警示图标,不靠颜色单独表达 -->
      <span class="delete-dialog__icon" aria-hidden="true">
        <PhWarning :size="24" aria-hidden="true" />
      </span>
      <h2 :id="`${dialogId}_header`" class="delete-dialog__title">注销账号</h2>
      <p class="delete-dialog__desc">以下内容将被永久删除,且无法恢复:</p>
      <ul class="delete-dialog__list">
        <li v-for="item in CONSEQUENCES" :key="item">{{ item }}</li>
      </ul>

      <EmberField
        v-model="phone"
        class="delete-dialog__input"
        type="numeric"
        label="手机号"
        placeholder="请输入当前账号的手机号"
        :maxlength="11"
        :error="fieldError"
        :disabled="props.busy"
      />

      <!-- 后端失败:13 红字 + 8% 淡底,留在弹窗里(spec §5「注销失败」) -->
      <p v-if="props.error" class="delete-dialog__error" role="alert">{{ props.error }}</p>

      <div class="delete-dialog__actions">
        <EmberButton
          :id="cancelId"
          class="delete-dialog__cancel"
          variant="secondary"
          block
          :disabled="props.busy"
          @click="emit('close')"
        >
          取消
        </EmberButton>
        <EmberButton
          class="delete-dialog__confirm"
          variant="danger"
          block
          :disabled="!valid"
          :loading="props.busy"
          @click="onSubmit"
        >
          确认注销
        </EmberButton>
      </div>
    </div>
  </Dialog>
</template>

<style scoped>
/* 面板几何由 `.ember-dialog-panel` 提供(480 / radius.lg / 内边距 24 / 深色描边),
   这里只排内容:图标与标题居中、后果清单左对齐、动作两列等宽。 */
.delete-dialog__card {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  text-align: center;
}
.delete-dialog__icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  align-self: center;
  color: var(--color-status-danger);
}
.delete-dialog__title {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.delete-dialog__desc {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.delete-dialog__list {
  margin: 0;
  padding-left: var(--space-20);
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  text-align: left;
}
.delete-dialog__error {
  margin: 0;
  padding: var(--space-8) var(--space-12);
  border-radius: var(--radius-xs);
  background-color: var(--ember-danger-tint);
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.delete-dialog__actions {
  display: flex;
  gap: var(--space-12);
  margin-top: var(--space-4);
}
.delete-dialog__actions > * {
  flex: 1;
}
</style>
