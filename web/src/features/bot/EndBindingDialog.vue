<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import Dialog from 'primevue/dialog'
import type { DialogPassThroughOptions } from 'primevue/dialog'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberCheckbox from '@/components/ember/EmberCheckbox.vue'
import { PhWarning } from '@phosphor-icons/vue'

/**
 * 「结束这段会话」的二次确认(设置页;page spec `2026-12-06-bot-pages-spec.md` §5)。
 *
 * 破坏性确认按 Ember §9.3 走「Dialog + 图标 + 明确动词」,默认焦点在取消。
 * 勾选项「同时清空 Ta 的记忆」就是 `DELETE /bots/bind?purge=1`:
 *
 * - **默认不勾**:结束会话本身不该顺手删掉记忆(下次还能接着聊);
 * - 每次打开都重置回不勾 —— 上一次勾过就记住,下次很容易误删;
 * - 关闭 / 成功后由父级卸载,这里只管把「勾没勾」随 `confirm` 事件带出去。
 */
const props = withDefaults(
  defineProps<{ open: boolean; busy?: boolean; error?: string; botName?: string }>(),
  { busy: false, error: '', botName: 'Ta' },
)
const emit = defineEmits<{ close: []; confirm: [purge: boolean] }>()

const uid = useId()
const dialogId = `bot-end-${uid}`
const cancelId = `${dialogId}-cancel`

/** 勾选项:纯本地状态(勾选本身不发请求) */
const purge = ref(false)

/** 每次打开都从头开始(见文件头「默认不勾」) */
watch(
  () => props.open,
  (open) => {
    if (open) purge.value = false
  },
)

/** 同 `UnmatchDialog`:只桥「关闭」这一个方向,打开由父级决定 */
const visible = computed({
  get: () => props.open,
  set: (value: boolean) => {
    if (!value) emit('close')
  },
})

const pt: DialogPassThroughOptions = {
  root: { class: 'ember-dialog-panel bot-end-dialog', style: {} },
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
    <div class="bot-end-dialog__card">
      <span class="bot-end-dialog__icon" aria-hidden="true"><PhWarning :size="24" aria-hidden="true" /></span>
      <h2 :id="`${dialogId}_header`" class="bot-end-dialog__title">结束这段会话?</h2>
      <p class="bot-end-dialog__body">
        结束后 {{ props.botName }} 不会再回复你。之后再点发现页的卡片,可以重新开始。
      </p>
      <EmberCheckbox
        v-model="purge"
        data-test="bot-end-dialog-purge"
        label="同时清空 Ta 的记忆"
      />
      <p v-if="props.error" class="bot-end-dialog__error" role="alert">{{ props.error }}</p>
      <div class="bot-end-dialog__actions">
        <EmberButton
          :id="cancelId"
          class="bot-end-dialog__cancel"
          variant="secondary"
          block
          @click="emit('close')"
        >
          取消
        </EmberButton>
        <EmberButton
          class="bot-end-dialog__confirm"
          variant="danger"
          block
          :loading="props.busy"
          @click="emit('confirm', purge)"
        >
          结束会话
        </EmberButton>
      </div>
    </div>
  </Dialog>
</template>

<style scoped>
.bot-end-dialog__card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-12);
  text-align: center;
}
.bot-end-dialog__icon {
  display: inline-flex;
  color: var(--color-status-danger);
}
.bot-end-dialog__title {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.bot-end-dialog__body {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.bot-end-dialog__error {
  margin: 0;
  padding: var(--space-8) var(--space-12);
  border-radius: var(--radius-xs);
  background-color: var(--ember-danger-tint);
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.bot-end-dialog__actions {
  display: flex;
  gap: var(--space-12);
  width: 100%;
  margin-top: var(--space-4);
}
.bot-end-dialog__actions > * {
  flex: 1;
}
</style>
