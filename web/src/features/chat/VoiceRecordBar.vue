<script setup lang="ts">
/**
 * 录音时替换整个输入栏的三段式:计时 | 波形 | 取消 / 发送。
 *
 * 聊天页用默认文案(取消 / 发送);资料页「语音自我介绍」传入自己的上限与文案
 * (30 秒 / 停止 / 处理中…),不复制一份布局。
 *
 * Ember 口径(W-5.4 page spec §3.4「语音录制条」):`surface.sunken` 底 + 计时 `body`,
 * 取消 / 发送是两枚 `EmberActionButton`(取消 neutral、发送 primary)。这两个圆钮**只有图标**,
 * 所以文案走 `aria-label`(§8.4「图标按钮必须有可读名」):
 * 取消 → 「取消」,发送 → `confirmLabel`(聊天是「发送」、资料页是「停止」)。
 * 权限申请失败、上传失败的提示不在这里(在 `useVoiceRecorder` 的 `onNotice` 里),
 * 本单只换视觉,一行提示逻辑都没动。
 */
import EmberActionButton from '@/components/ember/EmberActionButton.vue'
import IconPaperPlaneRight from '@/components/icons/IconPaperPlaneRight.vue'
import IconX from '@/components/icons/IconX.vue'
import type { VoicePhase } from './useVoiceRecorder'

const props = withDefaults(
  defineProps<{
    phase: VoicePhase
    seconds: number
    /** 计时上限(秒):只影响显示,真正的自动停由 useVoiceRecorder 的 maxDurationMs 决定 */
    maxSeconds?: number
    cancelLabel?: string
    confirmLabel?: string
    sendingLabel?: string
  }>(),
  {
    maxSeconds: 60,
    cancelLabel: '取消',
    confirmLabel: '发送',
    sendingLabel: '发送中…',
  },
)
defineEmits<{ cancel: []; send: [] }>()

function clock(total: number): string {
  const safe = Math.max(0, Math.min(props.maxSeconds, total))
  return `${String(Math.floor(safe / 60)).padStart(2, '0')}:${String(safe % 60).padStart(2, '0')}`
}
</script>

<template>
  <div class="voice-bar" role="group" aria-label="录音中">
    <span class="voice-bar__clock">
      <!-- 计时是主信息:body 档;「录音中 / 发送中…」是状态说明(caption,弱化) -->
      <span class="voice-bar__seconds">{{ clock(props.seconds) }}</span>
      <span class="voice-bar__status" aria-live="polite">
        {{ props.phase === 'sending' ? props.sendingLabel : '录音中' }}
      </span>
    </span>

    <!-- 波形:纯装饰(真实波形要看 MediaRecorder 的采样,现有实现拿不到),所以画等宽条纹 -->
    <span class="voice-bar__wave" aria-hidden="true">
      <span
        v-for="bar in 5"
        :key="bar"
        class="voice-bar__wave-bar"
        :class="{ 'voice-bar__wave-bar--still': props.phase === 'sending' }"
      />
    </span>

    <span class="voice-bar__actions">
      <EmberActionButton
        class="voice-bar__cancel"
        variant="neutral"
        :label="props.cancelLabel"
        :disabled="props.phase === 'sending'"
        @click="$emit('cancel')"
      >
        <IconX :size="24" />
      </EmberActionButton>
      <EmberActionButton
        class="voice-bar__send"
        variant="primary"
        :label="props.confirmLabel"
        :loading="props.phase === 'sending'"
        @click="$emit('send')"
      >
        <IconPaperPlaneRight :size="24" />
      </EmberActionButton>
    </span>
  </div>
</template>

<style scoped>
/* 整条与输入栏同高、同内边距:它**替换**输入栏,不是叠在上面(切换时不跳高度) */
.voice-bar {
  display: flex;
  flex: 1;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-12);
  min-height: var(--size-touch-web);
  padding-inline: var(--space-16);
  border-radius: var(--radius-md);
  background-color: var(--color-surface-sunken);
}
.voice-bar__clock {
  display: flex;
  align-items: baseline;
  gap: var(--space-8);
  color: var(--color-text-primary);
}
.voice-bar__seconds {
  font-size: var(--font-size-body);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-body);
  /* 等宽数字:秒数跳动时整条不抖 */
  font-variant-numeric: tabular-nums;
}
.voice-bar__status {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
/* 波形:五根 3px 宽的小条,只在录音中呼吸(§7.3 允许的循环动画);发送中静止 */
.voice-bar__wave {
  display: flex;
  flex: 1;
  align-items: center;
  justify-content: center;
  gap: var(--space-4);
  min-width: 0;
}
.voice-bar__wave-bar {
  width: 3px;
  height: var(--space-24);
  border-radius: var(--radius-pill);
  background-color: var(--color-brand-default);
  animation: voice-bar-wave var(--ember-breathe-cycle) var(--ember-ease-effects) infinite;
}
.voice-bar__wave-bar:nth-child(2) {
  animation-delay: 120ms;
}
.voice-bar__wave-bar:nth-child(3) {
  animation-delay: 240ms;
}
.voice-bar__wave-bar:nth-child(4) {
  animation-delay: 360ms;
}
.voice-bar__wave-bar:nth-child(5) {
  animation-delay: 480ms;
}
.voice-bar__wave-bar--still {
  animation: none;
  opacity: 0.6;
}
@keyframes voice-bar-wave {
  50% {
    transform: scaleY(0.45);
  }
}
.voice-bar__actions {
  display: inline-flex;
  flex: none;
  gap: var(--space-8);
}
@media (prefers-reduced-motion: reduce) {
  .voice-bar__wave-bar {
    animation: none;
  }
}
</style>
