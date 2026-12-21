<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import Dialog from 'primevue/dialog'
import type { DialogPassThroughOptions } from 'primevue/dialog'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberCheckbox from '@/components/ember/EmberCheckbox.vue'
import { APP_NAME } from '@/constants'
import { DEMO_ACCOUNT } from '@/features/auth/demoAccount'
import { isAgreed, markAgreed } from './agreed'

/**
 * 首次进入的协议闸门(W-5.1)。行为与 `agreed.ts` 的语义**一行没改**:
 * 未同意前全站不可用,同意后落盘并关闭,`LEGAL_VERSION` 升版后重新出现。
 *
 * 换的是形态(page spec §3.3 / §4):
 * - 挂 `primevue/dialog` 而不是自绘 `div[role=dialog]` —— 真焦点陷阱、真 `aria-modal`;
 * - `closable=false` / `close-on-escape=false` / `dismissable-mask=false`:同意是阻断性的,Esc 与点遮罩都不关;
 * - 不预先禁用「同意并继续」:键盘与读屏用户点了才拿到「请先阅读并同意」的原因,
 *   并把焦点送回复选框。
 */
const GATE_ID = 'legal-gate'

// 演示模式(issue #939)直接跳过协议闸门:首访者一点站点就要进,不弹窗。
// 演示模式未启用时(DEMO_ACCOUNT === null)行为不变:首次进入仍要勾选同意。
const visible = ref(!isAgreed() && !DEMO_ACCOUNT)
const checked = ref(false)
const hint = ref('')
const checkbox = ref<InstanceType<typeof EmberCheckbox> | null>(null)
let previouslyFocused: HTMLElement | null = null

/**
 * 面板视觉在 ember-components.css(`root` 的 `style: {}` 让全局 pt 的内联常态值退位)。
 * 遮罩保留全局 pt 的 `overlay.scrim`,这里只补个类名给滚动兜底。
 */
const pt: DialogPassThroughOptions = {
  root: { class: 'legal-gate', style: {} },
  mask: { class: 'legal-gate__mask' },
  content: { class: 'legal-gate__content' },
}

function onAgree(): void {
  if (!checked.value) {
    hint.value = '请先阅读并同意以下文件'
    checkbox.value?.focus()
    return
  }
  hint.value = ''
  markAgreed()
  visible.value = false
}

/** 弹层打开时焦点在层内(FocusTrap),关闭后回到打开前的位置(spec §8.4)。 */
onMounted(() => {
  previouslyFocused = document.activeElement as HTMLElement | null
})
watch(visible, (open) => {
  if (!open) previouslyFocused?.focus?.()
})
</script>

<template>
  <Dialog
    v-if="visible"
    :id="GATE_ID"
    :visible="visible"
    :pt="pt"
    :modal="true"
    :closable="false"
    :show-header="false"
    :draggable="false"
    :close-on-escape="false"
    :dismissable-mask="false"
    append-to="self"
    unstyled
  >
    <!-- PrimeVue 用 `${id}_header` 拼 aria-labelledby,这个 id 必须真实存在(否则 axe 判 critical) -->
    <h2 :id="`${GATE_ID}_header`" class="legal-gate__title">欢迎来到{{ APP_NAME }}</h2>
    <p class="legal-gate__desc">开始之前,请阅读并同意以下文件:</p>
    <ul class="legal-gate__list">
      <li>
        <RouterLink to="/legal/agreement" target="_blank">《用户协议》</RouterLink>
      </li>
      <li>
        <RouterLink to="/legal/privacy" target="_blank">《隐私政策》</RouterLink>
      </li>
    </ul>
    <EmberCheckbox
      ref="checkbox"
      v-model="checked"
      label="我已阅读并同意上述文件"
      :error="hint"
    />
    <EmberButton
      class="legal-gate__submit"
      variant="primary"
      size="lg"
      block
      @click="onAgree"
    >
      同意并继续
    </EmberButton>
  </Dialog>
</template>
