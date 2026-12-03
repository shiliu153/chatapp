<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import Dialog from 'primevue/dialog'
import type { DialogPassThroughOptions } from 'primevue/dialog'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberRadioChip from '@/components/ember/EmberRadioChip.vue'
import EmberTextarea from '@/components/ember/EmberTextarea.vue'
import type { ReportType } from '@/api/types'

/**
 * 举报弹层(W-5.6b page spec §3.2;spec §9.3「Dialog」)。
 *
 * 基座是 `primevue/dialog`(真焦点陷阱 + `aria-modal` + Esc / 点遮罩关闭),
 * 视觉全部走 `.ember-dialog-panel`(surface.card + radius.lg + 宽 480 + 内边距 24,
 * 深色改描边)。内容按 §9.3:理由单选 `EmberRadioChip` + 补充说明
 * `EmberTextarea`(`maxlength=200`)+ 危险描边主按钮「提交举报」。
 *
 * 三种「不能提交」分开表达(§4 状态清单):
 * - **未选理由**:主按钮禁用 + 一行文字说明(禁用按钮配一句为什么,而不是点了才报错);
 * - **提交中**:`submitting` 由父级传入,按钮进 loading 且禁用,避免重复提交;
 * - **提交失败**:`error` 由父级传入(父级拿着接口文案),落在弹层内 —— 理由与补充说明
 *   不清空,改完能直接再提交。
 *
 * 提交本身仍由父级执行(`submitted` 事件):这个组件不碰接口,与迁移前的分工一致。
 */
const props = withDefaults(
  defineProps<{
    /** 是否显示弹层 */
    open: boolean
    /** 举报对象类型(**只影响文案**,接口由父级调) */
    target: 'user' | 'post'
    /** 提交失败的后端文案;父级在每次打开前清空 */
    error?: string
    /** 提交中(请求在路上);父级把在飞标志传进来,按钮进 loading 并禁用 */
    submitting?: boolean
  }>(),
  { error: '', submitting: false },
)
const emit = defineEmits<{ close: []; submitted: [ReportType, string] }>()

/** 四类理由与后端枚举一一对应(moderation.md / feed.md)。 */
const REASONS: { value: ReportType; label: string }[] = [
  { value: 'harassment', label: '骚扰' },
  { value: 'porn', label: '色情' },
  { value: 'fraud', label: '诈骗' },
  { value: 'other', label: '其他' },
]

const reason = ref('')
const detail = ref('')

/** 未选理由时主按钮禁用 —— 禁用态下点击不会走到 `onSubmit`,所以说明文字要常驻 */
const canSubmit = computed(() => reason.value !== '')

const uid = useId()
const titleId = `report-dialog-title-${uid}`

// 每次打开都从干净状态开始
watch(
  () => props.open,
  (open) => {
    if (open) {
      reason.value = ''
      detail.value = ''
    }
  },
)

const pt: DialogPassThroughOptions = {
  root: { class: 'ember-dialog-panel report-dialog', style: {} },
  mask: { class: 'ember-dialog-panel-mask' },
}

function onSubmit(): void {
  if (!canSubmit.value || props.submitting) return
  emit('submitted', reason.value as ReportType, detail.value.trim())
}
</script>

<template>
  <Dialog
    :visible="props.open"
    :pt="pt"
    :modal="true"
    :show-header="false"
    :draggable="false"
    :close-on-escape="true"
    :dismissable-mask="true"
    append-to="self"
    unstyled
    :aria-labelledby="titleId"
    @update:visible="emit('close')"
  >
    <h2 :id="titleId" class="report-dialog__title">
      举报{{ props.target === 'post' ? '动态' : '用户' }}
    </h2>
    <p class="report-dialog__desc">我们会尽快核实处理,你的举报是匿名的</p>

    <EmberRadioChip
      v-model="reason"
      class="report-dialog__reasons"
      name="report-reason"
      label="举报理由"
      :options="REASONS"
    />

    <EmberTextarea
      v-model="detail"
      placeholder="补充说明(选填,最多 200 字)"
      label="补充说明"
      :maxlength="200"
      :rows="3"
    />

    <p v-if="!canSubmit" class="report-dialog__hint">请选择举报理由</p>
    <p v-else-if="props.error" class="report-dialog__error">{{ props.error }}</p>

    <div class="report-dialog__actions">
      <EmberButton
        class="report-dialog__cancel"
        variant="secondary"
        block
        @click="emit('close')"
      >
        取消
      </EmberButton>
      <EmberButton
        class="report-dialog__submit"
        variant="danger"
        block
        :disabled="!canSubmit || props.submitting"
        :loading="props.submitting"
        @click="onSubmit"
      >
        提交举报
      </EmberButton>
    </div>
  </Dialog>
</template>

<style scoped>
.report-dialog__title {
  margin: 0;
  color: var(--color-text-primary);
  font-size: var(--font-size-subtitle);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-subtitle);
}
.report-dialog__desc {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.report-dialog__hint {
  margin: 0;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.report-dialog__error {
  margin: 0;
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.report-dialog__actions {
  display: flex;
  gap: var(--space-12);
}
</style>
