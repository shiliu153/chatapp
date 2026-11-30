<script setup lang="ts">
/**
 * 批量删除聊天记录的二次确认(批次 T;W-5.4b 迁移 Ember)。
 *
 * 删除是**单方**行为(与「撤回」相对):只删自己这一侧的副本,对方仍看得见、
 * 也不会收到任何通知,且不可恢复。文案必须把这一点说清 —— 否则用户会以为
 * 跟撤回一样「双方都没了」。
 *
 * Ember 口径(page spec §3.4「删除消息 / 解除配对 Dialog」+ 规范 §9.3):基座
 * `primevue/dialog`(真焦点陷阱 + `aria-modal`),面板视觉复用 `.ember-dialog-panel`;
 * 「取消」次按钮 + 「删除」危险描边按钮,**默认焦点落在取消**(误按回车不该删东西)。
 */
import { computed, useId } from 'vue'
import Dialog from 'primevue/dialog'
import type { DialogPassThroughOptions } from 'primevue/dialog'
import EmberButton from '@/components/ember/EmberButton.vue'

const props = withDefaults(defineProps<{ open: boolean; count: number; busy?: boolean }>(), {
  busy: false,
})
const emit = defineEmits<{ close: []; confirm: [] }>()

const uid = useId()
const dialogId = `delete-messages-${uid}`
const cancelId = `${dialogId}-cancel`

/** PrimeVue 的 `visible` 是 v-model:只把「关闭」方向桥成 `close`(Esc / 遮罩 / 按钮都汇到这) */
const visible = computed({
  get: () => props.open,
  set: (value: boolean) => {
    if (!value) emit('close')
  },
})

/** part 只带类名、`style: {}`:让全局 pt 的内联常态值退位,交给 Ember 的类 */
const pt: DialogPassThroughOptions = {
  root: { class: 'ember-dialog-panel delete-messages', style: {} },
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
    <div class="delete-messages__card">
      <h2 :id="`${dialogId}_header`" class="delete-messages__title">删除这 {{ props.count }} 条?</h2>
      <p class="delete-messages__body">只在你这边删除,对方仍可见。删除后不可恢复。</p>
      <div class="delete-messages__actions">
        <EmberButton
          :id="cancelId"
          class="delete-messages__cancel"
          variant="secondary"
          block
          @click="emit('close')"
        >
          取消
        </EmberButton>
        <EmberButton
          class="delete-messages__confirm"
          variant="danger"
          block
          :loading="props.busy"
          @click="emit('confirm')"
        >
          删除
        </EmberButton>
      </div>
    </div>
  </Dialog>
</template>

<style scoped>
/* 面板几何由 `.ember-dialog-panel` 提供(480 / radius.lg / 内边距 24 / 深色描边),
   这里只排内容:标题居中、正文 13、动作两列等宽。 */
.delete-messages__card {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  text-align: center;
}
.delete-messages__title {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.delete-messages__body {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.delete-messages__actions {
  display: flex;
  gap: var(--space-12);
  margin-top: var(--space-4);
}
.delete-messages__actions > * {
  flex: 1;
}
</style>
