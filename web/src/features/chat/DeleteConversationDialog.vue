<script setup lang="ts">
/**
 * 删除会话的二次确认(批次 N;W-5.4a 迁移 Ember)。
 *
 * 删除是**单方**行为:只把自己这一侧的会话与本地记录去掉,对端完全不受影响。
 * 文案必须把这一点说清楚,否则用户会以为是「双方都删了」。
 *
 * Ember 口径(W-5.4 page spec §3.3 / §8 第 3 条、规范 §9.3「破坏性确认 = Dialog + 明确动词」):
 * - 基座 `primevue/dialog`(真焦点陷阱 + `aria-modal`),面板视觉复用 `.ember-dialog-panel`;
 * - 「取消」次按钮 + 「删除」**危险描边**按钮(§8.3 危险按钮 default 只描边,实底要等确认;
 *   这里点下去就是确认,所以按压态才转实底);
 * - **默认焦点落在「取消」**:误按回车不该删东西(`initial-focus` 指到取消按钮的 id);
 * - busy(请求在飞,按钮转圈且不可点)与 error(服务端文案留在面板里)两态原样保留。
 */
import { computed, useId } from 'vue'
import Dialog from 'primevue/dialog'
import type { DialogPassThroughOptions } from 'primevue/dialog'
import EmberButton from '@/components/ember/EmberButton.vue'

const props = withDefaults(
  defineProps<{ open: boolean; name?: string; busy?: boolean; error?: string }>(),
  { name: '', busy: false, error: '' },
)
const emit = defineEmits<{ close: []; confirm: [] }>()

const uid = useId()
const dialogId = `delete-conversation-${uid}`
const cancelId = `${dialogId}-cancel`

/**
 * PrimeVue 的 `visible` 是 v-model,父级用 `:open` 驱动挂载 —— 这里只把「关闭」这一个方向
 * 桥成 `close` 事件(Esc / 点遮罩 / 关闭钮都汇到这里),打开由父级自己决定。
 */
const visible = computed({
  get: () => props.open,
  set: (value: boolean) => {
    if (!value) emit('close')
  },
})

/**
 * PrimeVue 的 part 只带类名、`style: {}`(让全局 pt 的内联常态值退位,交给
 * `ember-components.css`;理由见该文件头部)。遮罩同样换成 Ember 的类。
 */
const pt: DialogPassThroughOptions = {
  root: { class: 'ember-dialog-panel delete-conversation', style: {} },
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
    <div class="delete-conversation__card">
      <h2 :id="`${dialogId}_header`" class="delete-conversation__title">删除会话?</h2>
      <p class="delete-conversation__body">
        将与{{ props.name ? `「${props.name}」` : '对方' }}的会话从你的列表中移除,聊天记录不再显示;对方不受影响。
        如果仍有配对，可以在「我的配对」里重新联系。
      </p>
      <p v-if="props.error" class="delete-conversation__error">{{ props.error }}</p>
      <div class="delete-conversation__actions">
        <EmberButton
          :id="cancelId"
          class="delete-conversation__cancel"
          variant="secondary"
          block
          @click="emit('close')"
        >
          取消
        </EmberButton>
        <EmberButton
          class="delete-conversation__confirm"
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
.delete-conversation__card {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  text-align: center;
}
.delete-conversation__title {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.delete-conversation__body {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
/* 错误文案:13 红字 + 8% 淡底(与表单卡内的错误条同口径,§8.4「颜色不是唯一线索」靠文字) */
.delete-conversation__error {
  margin: 0;
  padding: var(--space-8) var(--space-12);
  border-radius: var(--radius-xs);
  background-color: var(--ember-danger-tint);
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.delete-conversation__actions {
  display: flex;
  gap: var(--space-12);
  margin-top: var(--space-4);
}
.delete-conversation__actions > * {
  flex: 1;
}
</style>
