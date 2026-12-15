<script setup lang="ts">
import { onUnmounted, ref, useId } from 'vue'
import Dialog from 'primevue/dialog'
import EmberButton from './EmberButton.vue'

/** 只读弹窗。父组件用 v-if 挂载,关闭后释放搜索词和播放器。 */
defineProps<{ title: string }>()
defineEmits<{ close: [] }>()
const id = `ember-dialog-${useId()}`
const header = ref<HTMLElement | null>(null)
const body = ref<HTMLElement | null>(null)
const opener = document.activeElement

function focusDialog() {
  const target = body.value?.querySelector('input') ?? header.value?.querySelector('button')
  target?.focus()
}

onUnmounted(() => {
  if (opener instanceof HTMLElement && opener.isConnected) opener.focus()
})
</script>

<template>
  <Dialog
    :id="id"
    visible
    modal
    dismissable-mask
    :draggable="false"
    :show-header="false"
    :pt="{
      root: { class: 'ember-dialog-panel', style: {} },
      mask: { class: 'ember-dialog-panel-mask' },
    }"
    append-to="self"
    unstyled
    @show="focusDialog"
    @update:visible="!$event && $emit('close')"
  >
    <header ref="header" class="dialog__header">
      <h2 :id="`${id}_header`">{{ title }}</h2>
      <EmberButton variant="text" @click="$emit('close')">关闭</EmberButton>
    </header>
    <div ref="body" class="dialog__body"><slot /></div>
  </Dialog>
</template>

<style scoped>
.dialog__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--space-12);
}
.dialog__header h2 {
  margin: 0;
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  color: var(--color-text-primary);
}
.dialog__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  max-height: 65vh;
  overflow-y: auto;
  overflow-wrap: anywhere;
}
</style>
