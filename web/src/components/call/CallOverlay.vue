<script setup lang="ts">
/**
 * 全局语音通话界面(2026-12-31 计划 Task 8)。
 *
 * 挂在 App.vue 根级:路由切换不卸载,来电条/通话页因此不会丢。
 * - 来电条:头像/昵称(来自 callIncoming.fromProfile,未知回落 peerId)+ 接听/拒绝;
 * - 通话页:状态文案(正在呼叫…/正在连接…/通话中 mm:ss/结束原因)+ 静音开关 + 取消/挂断;
 * - 远端流挂到隐藏 `<audio autoplay playsinline>`;自动播放被浏览器拦截时给出显式「播放声音」按钮;
 * - 只在 idle 且有 errorText 时以顶部提示条保留失败/隐藏标签页的文案。
 *
 * 不申请浏览器 Notification 权限;视觉全部复用 Ember 组件与 CSS 变量(浅/深色自动适配)。
 */
import { computed, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberSwitch from '@/components/ember/EmberSwitch.vue'
import { getImClient } from '@/im/client'
import { useCallStore } from '@/call/callStore'
import { CALL_TEXT } from '@/call/types'
import { useSessionStore } from '@/stores/session'

const call = useCallStore()
const session = useSessionStore()
const audioEl = ref<HTMLAudioElement | null>(null)
const playBlocked = ref(false)
const activeTitleId = `call-active-title-${useId()}`
const incomingTitleId = `call-incoming-title-${useId()}`

const peerName = computed(() => {
  const nickname = call.peerProfile?.nickname?.trim()
  return nickname || call.peerId || '对方'
})
const peerAvatar = computed(() => call.peerProfile?.avatar?.trim() || null)
const isIncoming = computed(() => call.phase === 'incoming')
const showCallOverlay = computed(
  () =>
    call.phase === 'inviting' ||
    call.phase === 'ringingOut' ||
    call.phase === 'connecting' ||
    call.phase === 'inCall' ||
    call.phase === 'ended',
)
const isEnded = computed(() => call.phase === 'ended')
const showMute = computed(() => call.phase === 'connecting' || call.phase === 'inCall')
const hangupLabel = computed(() =>
  call.phase === 'inviting' || call.phase === 'ringingOut' ? '取消' : '挂断',
)
const statusText = computed(() => {
  switch (call.phase) {
    case 'inviting':
    case 'ringingOut':
      return CALL_TEXT.calling
    case 'connecting':
      return CALL_TEXT.connecting
    case 'inCall':
      return `通话中 ${formatElapsed(call.elapsedSeconds)}`
    case 'ended':
      return call.errorText || CALL_TEXT.ended
    default:
      return ''
  }
})
const idleNotice = computed(() => (call.phase === 'idle' ? call.errorText : ''))

function formatElapsed(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds))
  const minutes = Math.floor(total / 60)
  const secs = total % 60
  return `${String(minutes).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
}

function onMuteToggle(): void {
  call.toggleMute()
}

async function syncRemoteAudio(): Promise<void> {
  const el = audioEl.value
  if (!el) return
  const stream = call.remoteStream
  if (!stream) {
    el.srcObject = null
    playBlocked.value = false
    return
  }
  el.srcObject = stream
  try {
    await el.play()
    playBlocked.value = false
  } catch {
    playBlocked.value = true
  }
}

async function resumeAudio(): Promise<void> {
  const el = audioEl.value
  if (!el) return
  try {
    await el.play()
    playBlocked.value = false
  } catch {
    playBlocked.value = true
  }
}

watch(
  () => call.remoteStream,
  () => {
    void syncRemoteAudio()
  },
  { flush: 'post' },
)

// 退出登录 / 被顶号 / 会话过期时统一清理:否则通话页停在登录页上且麦克风继续占用
watch(
  () => session.status,
  (status) => {
    if (status === 'loggedOut') call.dismiss()
  },
)

onMounted(() => {
  call.attach(getImClient())
  void syncRemoteAudio()
})

onBeforeUnmount(() => {
  if (audioEl.value) audioEl.value.srcObject = null
  call.detach()
})
</script>

<template>
  <audio
    ref="audioEl"
    class="call-audio"
    autoplay
    playsinline
    aria-hidden="true"
    data-test="call-audio"
  />

  <div
    v-if="isIncoming"
    class="call-incoming ember-card"
    data-test="call-incoming"
    role="dialog"
    aria-modal="false"
    :aria-labelledby="incomingTitleId"
  >
    <EmberAvatar :src="peerAvatar" :name="peerName" :size="48" />
    <div class="call-incoming__text">
      <h2 :id="incomingTitleId" class="call-incoming__name">{{ peerName }}</h2>
      <p class="call-incoming__desc">邀请你进行语音通话</p>
    </div>
    <div class="call-incoming__actions">
      <EmberButton variant="secondary" data-test="call-reject" @click="call.reject()">拒绝</EmberButton>
      <EmberButton variant="primary" data-test="call-accept" @click="call.accept()">接听</EmberButton>
    </div>
  </div>

  <div
    v-if="showCallOverlay"
    class="call-overlay"
    data-test="call-overlay"
    role="dialog"
    aria-modal="true"
    :aria-labelledby="activeTitleId"
  >
    <div class="call-panel ember-card">
      <EmberAvatar :src="peerAvatar" :name="peerName" :size="96" />
      <h2 :id="activeTitleId" class="call-panel__name" data-test="call-peer-name">
        {{ peerName }}
      </h2>
      <p
        class="call-panel__status"
        data-test="call-status"
        role="status"
        aria-live="polite"
      >
        {{ statusText }}
      </p>
      <EmberSwitch
        v-if="showMute"
        :model-value="call.muted"
        label="静音"
        data-test="call-mute"
        @update:model-value="onMuteToggle"
      />
      <div v-if="playBlocked && !isEnded" class="call-panel__blocked" data-test="call-audio-blocked">
        <p class="call-panel__hint">浏览器拦截了自动播放，请点击播放通话声音</p>
        <EmberButton
          variant="secondary"
          data-test="call-audio-unblock"
          @click="resumeAudio"
        >
          播放声音
        </EmberButton>
      </div>
      <div v-if="!isEnded" class="call-panel__actions">
        <EmberButton
          variant="danger"
          size="lg"
          data-test="call-hangup"
          :aria-label="hangupLabel"
          @click="call.hangUp()"
        >
          {{ hangupLabel }}
        </EmberButton>
      </div>
      <div v-else class="call-panel__actions">
        <EmberButton
          variant="primary"
          size="lg"
          data-test="call-dismiss"
          @click="call.dismiss()"
        >
          知道了
        </EmberButton>
      </div>
    </div>
  </div>

  <div
    v-if="idleNotice"
    class="call-notice ember-card"
    data-test="call-notice"
    role="status"
    aria-live="polite"
  >
    <span class="call-notice__text">{{ idleNotice }}</span>
    <EmberButton
      variant="text"
      size="md"
      data-test="call-notice-close"
      @click="call.dismiss()"
    >
      知道了
    </EmberButton>
  </div>
</template>

<style scoped>
.call-audio {
  position: absolute;
  width: 0;
  height: 0;
  overflow: hidden;
  pointer-events: none;
}
.call-overlay {
  position: fixed;
  inset: 0;
  z-index: 155;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--space-20);
  background-color: var(--color-overlay-scrim);
}
.call-panel {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-16);
  width: var(--ember-form-card-max);
  max-width: 100%;
  padding: var(--space-32) var(--space-24);
  text-align: center;
}
.call-panel__name {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-body);
  font-size: var(--font-size-subtitle);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-subtitle);
}
.call-panel__status {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
}
.call-panel__blocked {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-8);
}
.call-panel__hint {
  margin: 0;
  color: var(--color-status-warning);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.call-panel__actions {
  display: flex;
  flex-direction: column;
  gap: var(--space-8);
  width: 100%;
  padding-top: var(--space-4);
}
.call-incoming {
  position: fixed;
  left: 50%;
  bottom: var(--space-24);
  z-index: 155;
  display: flex;
  align-items: center;
  gap: var(--space-12);
  width: min(calc(100% - var(--space-32)), var(--ember-form-card-max));
  padding: var(--space-12) var(--space-16);
  transform: translateX(-50%);
}
.call-incoming__text {
  flex: 1;
  min-width: 0;
  text-align: left;
}
.call-incoming__name {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-body);
  font-size: var(--font-size-subtitle);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-subtitle);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.call-incoming__desc {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.call-incoming__actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--space-8);
}
.call-notice {
  position: fixed;
  top: var(--space-24);
  left: 50%;
  z-index: 145;
  display: flex;
  align-items: center;
  gap: var(--space-8);
  transform: translateX(-50%);
  padding: var(--space-8) var(--space-12) var(--space-8) var(--space-16);
}
.call-notice__text {
  color: var(--color-text-primary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
</style>
