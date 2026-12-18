<script setup lang="ts">
import { computed, useId } from 'vue'
import Dialog from 'primevue/dialog'
import type { DialogPassThroughOptions } from 'primevue/dialog'
import EmberButton from '@/components/ember/EmberButton.vue'
import { PhWarning } from '@phosphor-icons/vue'

/**
 * 「清空全部记忆」的二次确认(page spec `2026-12-06-bot-pages-spec.md` §4.1 第 3 条)。
 *
 * 破坏性确认按 Ember §9.3 走「Dialog + **图标** + 明确动词」:
 * 标题与确认按钮都写动词「清空」,不用「确定」;正文说清后果(记忆删了不回来,
 * 但对话记录不受影响 —— 这条正是设计稿 §6.6 的口径,免得用户以为连聊天记录一起没)。
 * **默认焦点落在取消**(误按回车不该把记忆清空)。
 */
const props = withDefaults(defineProps<{ open: boolean; busy?: boolean; error?: string }>(), {
  busy: false,
  error: '',
})
const emit = defineEmits<{ close: []; confirm: [] }>()

const uid = useId()
const dialogId = `bot-memories-clear-${uid}`
const cancelId = `${dialogId}-cancel`

/** 同 `UnmatchDialog`:只桥「关闭」这一个方向,打开由父级决定 */
const visible = computed({
  get: () => props.open,
  set: (value: boolean) => {
    if (!value) emit('close')
  },
})

const pt: DialogPassThroughOptions = {
  root: { class: 'ember-dialog-panel bot-clear-dialog', style: {} },
  mask: { class: 'ember-dialog-panel-mask' },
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
    :dismissable-mask="true"
    :initial-focus="`#${cancelId}`"
    append-to="self"
    unstyled
  >
    <div class="bot-clear-dialog__card">
      <span class="bot-clear-dialog__icon" aria-hidden="true"><PhWarning :size="24" aria-hidden="true" /></span>
      <h2 :id="`${dialogId}_header`" class="bot-clear-dialog__title">清空全部记忆?</h2>
      <p class="bot-clear-dialog__body">
        清空后 Ta 就不记得这些事了,而且找不回来。你们的聊天记录不受影响。
      </p>
      <!-- 失败原因留在面板里(13 红字 + 8% 淡底),不另弹 Toast -->
      <p v-if="props.error" class="bot-clear-dialog__error" role="alert">{{ props.error }}</p>
      <div class="bot-clear-dialog__actions">
        <EmberButton
          :id="cancelId"
          class="bot-clear-dialog__cancel"
          variant="secondary"
          block
          @click="emit('close')"
        >
          取消
        </EmberButton>
        <EmberButton
          class="bot-clear-dialog__confirm"
          variant="danger"
          block
          :loading="props.busy"
          @click="emit('confirm')"
        >
          清空
        </EmberButton>
      </div>
    </div>
  </Dialog>
</template>

<style scoped>
.bot-clear-dialog__card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-12);
  text-align: center;
}
/* 危险动作的图标用 status.danger(§3.5:颜色 + 图标 + 位置三者区分危险与品牌色) */
.bot-clear-dialog__icon {
  display: inline-flex;
  color: var(--color-status-danger);
}
.bot-clear-dialog__title {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.bot-clear-dialog__body {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.bot-clear-dialog__error {
  margin: 0;
  padding: var(--space-8) var(--space-12);
  border-radius: var(--radius-xs);
  background-color: var(--ember-danger-tint);
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.bot-clear-dialog__actions {
  display: flex;
  gap: var(--space-12);
  width: 100%;
  margin-top: var(--space-4);
}
.bot-clear-dialog__actions > * {
  flex: 1;
}
</style>
