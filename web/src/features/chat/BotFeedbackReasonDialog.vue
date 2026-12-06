<script setup lang="ts">
/**
 * 点踩时写一句原因(issue 616;可选,不强制)。
 *
 * 形态按 Ember §9.3 取「单一字段编辑」那一档 —— 但 **Web 没有底部 sheet**(W-5.2 page spec §2
 * 已拍板:`DiscoveryFilterPanel` 同款处理),所以这里是**居中弹层**:`primevue/dialog` 提供真
 * 焦点陷阱与 `aria-modal`,视觉复用 `.ember-dialog-panel`(480 / `radius.lg` / 内边距 24 /
 * 深色描边)。
 *
 * 三条口径:
 * 1. **原因可以不写**:「提交」在空文本时也照发(只带 `rating: 'down'`),不把可选字段做成门槛;
 * 2. **≤200 字**由后端契约(`reason` max_length=200)定,这里 `maxlength` 只是提前拦住;
 * 3. **失败留在框里**:父级把 `error` 传回来,弹层不关 —— 用户重试或取消,都不丢已经打好的字。
 *
 * 无障碍:标题挂在 `aria-labelledby` 指向的 `${id}_header` 上(`:show-header="false"` 时
 * PrimeVue 不会再渲染那个元素,不自己给就是 axe 的 critical,W-5.1 踩过)。
 */
import { computed, ref, useId, watch } from 'vue'
import Dialog from 'primevue/dialog'
import type { DialogPassThroughOptions } from 'primevue/dialog'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberTextarea from '@/components/ember/EmberTextarea.vue'

const props = withDefaults(
  defineProps<{ open: boolean; busy?: boolean; error?: string; botName?: string }>(),
  { busy: false, error: '', botName: 'Ta' },
)
const emit = defineEmits<{ close: []; confirm: [reason: string] }>()

/** 后端 `reason` 的 max_length(见 `docs/api/bot.md` §5.1) */
const REASON_MAX = 200

const uid = useId()
const dialogId = `bot-feedback-${uid}`
const cancelId = `${dialogId}-cancel`

const reason = ref('')

/** 每次打开都从空白开始:上一次的原因留在框里,下次很容易被当成这次的话发出去 */
watch(
  () => props.open,
  (open) => {
    if (open) reason.value = ''
  },
)

const visible = computed({
  get: () => props.open,
  set: (value: boolean) => {
    if (!value) emit('close')
  },
})

const pt: DialogPassThroughOptions = {
  root: { class: 'ember-dialog-panel bot-feedback-dialog', style: {} },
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
    <div class="bot-feedback-dialog__card">
      <h2 :id="`${dialogId}_header`" class="bot-feedback-dialog__title">哪里不太好?</h2>
      <p class="bot-feedback-dialog__body">
        说一句就行,也可以不写。{{ props.botName }}不会看到这条评价。
      </p>
      <EmberTextarea
        v-model="reason"
        class="bot-feedback-dialog__input"
        :rows="3"
        :maxlength="REASON_MAX"
        label="原因(可选)"
        placeholder="例如:答非所问、太长了、没接住我的话"
        data-test="bot-feedback-reason"
      />
      <p class="bot-feedback-dialog__count" data-test="bot-feedback-count">
        {{ reason.length }} / {{ REASON_MAX }}
      </p>
      <p v-if="props.error" class="bot-feedback-dialog__error" role="alert">{{ props.error }}</p>
      <div class="bot-feedback-dialog__actions">
        <EmberButton
          :id="cancelId"
          class="bot-feedback-dialog__cancel"
          variant="secondary"
          block
          @click="emit('close')"
        >
          取消
        </EmberButton>
        <EmberButton
          class="bot-feedback-dialog__confirm"
          variant="primary"
          block
          :loading="props.busy"
          @click="emit('confirm', reason)"
        >
          提交
        </EmberButton>
      </div>
    </div>
  </Dialog>
</template>

<style scoped>
.bot-feedback-dialog__card {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: var(--space-12);
}
.bot-feedback-dialog__title {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
  text-align: center;
}
.bot-feedback-dialog__body {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  text-align: center;
}
/* 字数只在接近上限时才需要被看见:平时 `text.tertiary` 弱化,到 180 字换 `status.warning` */
.bot-feedback-dialog__count {
  margin: 0;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-micro);
  line-height: var(--font-line-height-micro);
  text-align: end;
}
.bot-feedback-dialog__error {
  margin: 0;
  padding: var(--space-8) var(--space-12);
  border-radius: var(--radius-xs);
  background-color: var(--ember-danger-tint);
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.bot-feedback-dialog__actions {
  display: flex;
  gap: var(--space-12);
}
.bot-feedback-dialog__actions > * {
  flex: 1;
}
</style>
