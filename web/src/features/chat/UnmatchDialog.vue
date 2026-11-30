<script setup lang="ts">
/**
 * 解除配对的二次确认(W-5.4b 迁移 Ember)。
 *
 * 破坏性动作按规范 §9.3 走「Dialog + 明确动词」:标题与确认按钮都写**动词本身**
 * (「解除配对」),不用「确定」;正文保留「不可恢复」的后果说明;
 * **默认焦点落在取消**(误按回车不该把配对拆了)。
 */
import { computed, useId } from 'vue'
import Dialog from 'primevue/dialog'
import type { DialogPassThroughOptions } from 'primevue/dialog'
import EmberButton from '@/components/ember/EmberButton.vue'

const props = withDefaults(defineProps<{ open: boolean; busy?: boolean; error?: string }>(), {
  busy: false,
  error: '',
})
const emit = defineEmits<{ close: []; confirm: [] }>()

const uid = useId()
const dialogId = `unmatch-${uid}`
const cancelId = `${dialogId}-cancel`

/** 同 `DeleteMessagesDialog`:只桥「关闭」这一个方向,打开由父级决定 */
const visible = computed({
  get: () => props.open,
  set: (value: boolean) => {
    if (!value) emit('close')
  },
})

const pt: DialogPassThroughOptions = {
  root: { class: 'ember-dialog-panel unmatch-dialog', style: {} },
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
    <div class="unmatch-dialog__card">
      <h2 :id="`${dialogId}_header`" class="unmatch-dialog__title">解除配对?</h2>
      <p class="unmatch-dialog__body">解除后双方将无法再聊天,且无法恢复。</p>
      <!-- 失败原因留在面板里(13 红字 + 8% 淡底),不另弹 Toast -->
      <p v-if="props.error" class="unmatch-dialog__error" role="alert">{{ props.error }}</p>
      <div class="unmatch-dialog__actions">
        <EmberButton
          :id="cancelId"
          class="unmatch-dialog__cancel"
          variant="secondary"
          block
          @click="emit('close')"
        >
          取消
        </EmberButton>
        <EmberButton
          class="unmatch-dialog__confirm"
          variant="danger"
          block
          :loading="props.busy"
          @click="emit('confirm')"
        >
          解除配对
        </EmberButton>
      </div>
    </div>
  </Dialog>
</template>

<style scoped>
.unmatch-dialog__card {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  text-align: center;
}
.unmatch-dialog__title {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.unmatch-dialog__body {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.unmatch-dialog__error {
  margin: 0;
  padding: var(--space-8) var(--space-12);
  border-radius: var(--radius-xs);
  background-color: var(--ember-danger-tint);
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.unmatch-dialog__actions {
  display: flex;
  gap: var(--space-12);
  margin-top: var(--space-4);
}
.unmatch-dialog__actions > * {
  flex: 1;
}
</style>
