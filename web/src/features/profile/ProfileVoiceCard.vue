<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { parseApiError } from '@/api/error'
import EmberActionButton from '@/components/ember/EmberActionButton.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import { PhMicrophone } from '@phosphor-icons/vue'
import MessageVoice from '@/features/chat/MessageVoice.vue'
import { VOICE_TEXT, useVoiceRecorder } from '@/features/chat/useVoiceRecorder'
import { canRecordVoice } from '@/im/self/voice'
import { useProfileStore } from '@/stores/profile'
import { PROFILE_VOICE_MAX_MS, PROFILE_VOICE_MAX_SECONDS } from './voiceIntro'

/**
 * 编辑资料页的「语音自我介绍」卡(批次 R-3 · Web;W-5.5a 换 Ember 皮肤)。
 *
 * 交互与上传口径**一行未改**:点麦克风录音(最长 30 秒自动停)→ 本地试听 / 重录 /
 * 保存语音 → 存好后变成「已保存」(试听 / 重录 / 删除)。录音状态机仍复用
 * `useVoiceRecorder`(资料侧只改上限参数),播放条仍是 `MessageVoice` —— 不复制第二份。
 *
 * 转码(M-3):保存时服务端可能回 202 受理(转码槽被占),这段时间旧语音已经下线,
 * 卡片显示「正在转码」并锁住按钮;`ready` 才变成播放条,`failed` 提示原因并**保留本地
 * 草稿**(再点一次「保存语音」= 重试)。服务端回 404 表示没有语音,按「未录制」渲染。
 *
 * W-5.5a 的视觉改动(page spec §3.3「语音自我介绍」那格):
 * - 卡壳 `.ember-card`;
 * - 录制入口换 `EmberActionButton`(primary 圆钮 + Phosphor `microphone`;迁移前这里是
 *   🎙 emoji,§6 不许页面里写 emoji 图标),**录制中切成 `status.danger`**,倒计时写在
 *   旁边 —— 颜色之外还有「还剩 N 秒」这句文案,不靠颜色单独表达状态(§8.4);
 * - 试听 / 重录 = 文字按钮,删除 = 危险按钮。
 *
 * 数据只经由 store(`uploadVoice` / `removeVoice`),本组件不直接调 http。
 */
const store = useProfileStore()

/** 已录好但还没上传的本地音频(object URL 只在本组件生命周期内有效) */
const localBlob = ref<Blob | null>(null)
const localDurationMs = ref(0)
const localUrl = ref('')
/** 上传/删除进行中:期间锁住所有按钮,避免重复提交 */
const busy = ref(false)
const hint = ref('')

/** 服务端已有的语音(没录过是 null) */
const saved = computed(() => store.profile?.voice ?? null)

const recorder = useVoiceRecorder({
  maxDurationMs: PROFILE_VOICE_MAX_MS,
  enabled: () => canRecordVoice() && !busy.value && !store.voiceProcessing,
  // 资料侧的「发送」= 先留在本地试听,用户确认后再上传(server 只收 file)
  onSend: async (blob, durationMs) => {
    setLocal(blob, durationMs)
  },
  onNotice: (text) => {
    hint.value = text
  },
})

/** 录制中(含请求权限那一小段):圆钮切 danger、露出倒计时与「取消」 */
const recording = computed(
  () => recorder.phase.value === 'recording' || recorder.phase.value === 'requesting',
)
/** 还剩几秒(30 - 已录秒数),只在录制中有意义 */
const remainingSeconds = computed(() =>
  Math.max(0, PROFILE_VOICE_MAX_SECONDS - recorder.seconds.value),
)

/** jsdom 里没有 createObjectURL,测试会打桩;拿不到就退回不可播放的占位。 */
function createPreviewUrl(blob: Blob): string {
  const create = (URL as unknown as { createObjectURL?: (target: Blob) => string })
    .createObjectURL
  return typeof create === 'function' ? create(blob) : ''
}

/** 同上,revoke 也要守卫:jsdom 里同样不存在。 */
function revokePreviewUrl(url: string): void {
  if (!url) return
  const revoke = (URL as unknown as { revokeObjectURL?: (target: string) => void })
    .revokeObjectURL
  if (typeof revoke === 'function') revoke(url)
}

function setLocal(blob: Blob, durationMs: number): void {
  revokePreviewUrl(localUrl.value)
  localBlob.value = blob
  localDurationMs.value = durationMs
  localUrl.value = createPreviewUrl(blob)
}

function clearLocal(): void {
  revokePreviewUrl(localUrl.value)
  localBlob.value = null
  localDurationMs.value = 0
  localUrl.value = ''
}

/**
 * 录音入口。能力不满足时**不能置 `disabled`**(那样点击收不到,用户不知道为什么),
 * 用 `aria-disabled` + 点击给出原因(坑灵手册 web.md「置灰别用 disabled」)。
 */
function onStartRecording(): void {
  hint.value = ''
  if (!canRecordVoice()) {
    hint.value = VOICE_TEXT.unsupported
    return
  }
  void recorder.start()
}

function onCancelRecording(): void {
  void recorder.cancel()
}

/** 停止录音:圆钮点第二下 / 到 30 秒自动停都会走到这里 */
function onStopRecording(): void {
  void recorder.stopAndSend()
}

/** 「重录」:丢掉本地草稿(已保存的语音不动)后重新开始 */
function onRerecord(): void {
  clearLocal()
  onStartRecording()
}

async function onSave(): Promise<void> {
  const blob = localBlob.value
  if (!blob || busy.value) return
  busy.value = true
  hint.value = ''
  try {
    // 202 时这里会一直等到转码落定(store 内部轮询),期间 store.voiceProcessing 为 true
    const outcome = await store.uploadVoice(blob)
    if (outcome === 'ready') {
      clearLocal()
      hint.value = '语音已保存'
      return
    }
    // 轮询回 404:服务端查不到这段语音,不能谎报「已保存」;草稿留着可再存一次
    hint.value = '没有查到这段语音，请重新保存或重录'
  } catch (e) {
    // 失败保留本地录音,原地点「保存语音」可重试(不必重录)
    hint.value = parseApiError(e).message
  } finally {
    busy.value = false
  }
}

async function onDelete(): Promise<void> {
  if (busy.value) return
  if (!window.confirm('删除后别人就听不到这段语音了,可以重新录。')) return
  busy.value = true
  hint.value = ''
  try {
    await store.removeVoice()
    hint.value = '已删除'
  } catch (e) {
    hint.value = parseApiError(e).message
  } finally {
    busy.value = false
  }
}

onBeforeUnmount(() => {
  // 语义固定是「取消」:离开页面绝不把没确认的录音发出去
  recorder.dispose()
  revokePreviewUrl(localUrl.value)
})
</script>

<template>
  <div class="voice-card ember-card">
    <h2 class="voice-card__title">语音自我介绍</h2>
    <p class="voice-card__desc">
      录一段最长 {{ PROFILE_VOICE_MAX_SECONDS }} 秒的自我介绍,任何能看你资料的人都能听。
    </p>

    <!-- 录制中:圆钮切 danger(第二下=停止),旁边给倒计时与取消 -->
    <div v-if="recording" class="voice-card__row voice-card__recording">
      <EmberActionButton
        class="voice-card__record voice-card__record--recording"
        variant="primary"
        :size="56"
        label="停止录音"
        @click="onStopRecording"
      >
        <PhMicrophone :size="24" aria-hidden="true" />
      </EmberActionButton>
      <span class="voice-card__countdown" role="status">
        还剩 {{ remainingSeconds }} 秒
      </span>
      <EmberButton
        class="voice-card__cancel"
        variant="text"
        size="md"
        @click="onCancelRecording"
      >
        取消
      </EmberButton>
    </div>

    <template v-else>
      <!-- 转码中(202 受理):旧语音已下线、新地址还没出来,这行只表达「在等」 -->
      <div
        v-if="store.voiceProcessing"
        class="voice-card__row voice-card__row--pending"
        data-testid="voice-processing"
        aria-live="polite"
      >
        <span class="voice-card__status">正在转码，大约几秒…</span>
      </div>

      <!-- 刚录好、还没上传:可以试听,再决定保存还是重录 -->
      <div v-else-if="localBlob" class="voice-card__row voice-card__row--local">
        <MessageVoice
          :url="localUrl || null"
          :duration-ms="localDurationMs"
          :max-seconds="PROFILE_VOICE_MAX_SECONDS"
        />
        <EmberButton
          class="voice-card__rerecord"
          variant="text"
          size="md"
          :disabled="busy"
          @click="onRerecord"
        >
          重录
        </EmberButton>
        <EmberButton
          class="voice-card__save"
          variant="primary"
          size="md"
          :loading="busy"
          @click="onSave"
        >
          保存语音
        </EmberButton>
      </div>

      <!-- 已保存:试听 + 重录 / 删除 -->
      <div v-else-if="saved" class="voice-card__row voice-card__row--saved">
        <MessageVoice
          :url="saved.url"
          :duration-ms="saved.duration_ms"
          :max-seconds="PROFILE_VOICE_MAX_SECONDS"
        />
        <EmberButton
          class="voice-card__rerecord"
          variant="text"
          size="md"
          :disabled="busy"
          @click="onStartRecording"
        >
          重录
        </EmberButton>
        <EmberButton
          class="voice-card__delete"
          variant="danger"
          size="md"
          :disabled="busy"
          @click="onDelete"
        >
          删除语音
        </EmberButton>
      </div>

      <!-- 还没录:露出麦克风入口(点一下开录,PC 不是按住) -->
      <div v-else class="voice-card__row">
        <EmberActionButton
          class="voice-card__record"
          variant="primary"
          :size="56"
          label="录制语音自我介绍"
          :aria-disabled="!canRecordVoice() || store.voiceProcessing"
          @click="onStartRecording"
        >
          <PhMicrophone :size="24" aria-hidden="true" />
        </EmberActionButton>
        <span class="voice-card__status">
          点麦克风开始录音,最长 {{ PROFILE_VOICE_MAX_SECONDS }} 秒
        </span>
      </div>
    </template>

    <p v-if="hint" class="voice-card__hint">{{ hint }}</p>
  </div>
</template>

<style scoped>
.voice-card {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
}
.voice-card__title {
  margin: 0;
  color: var(--color-text-primary);
  font-size: var(--font-size-subtitle);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-subtitle);
}
.voice-card__desc {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.voice-card__row {
  display: flex;
  align-items: center;
  gap: var(--space-12);
}
.voice-card__row--local,
.voice-card__row--saved,
.voice-card__row--pending {
  flex-wrap: wrap;
}
/* 录制中:圆钮切 status.danger(spec §8.3 危险实底),去掉光晕 —— 这一屏的主音是「正在录」 */
.voice-card__record--recording,
.voice-card__record--recording:hover,
.voice-card__record--recording:active {
  background-color: var(--color-status-danger);
  color: var(--color-status-on-danger);
  box-shadow: none;
}
.voice-card__countdown {
  color: var(--color-status-danger);
  font-size: var(--font-size-body);
  font-weight: var(--font-weight-semibold);
  font-variant-numeric: tabular-nums;
}
.voice-card__cancel {
  margin-left: auto;
}
/* 能力不满足时置灰但保留点击(点击会说明原因),所以不用 disabled */
.voice-card__record[aria-disabled='true'] {
  background-color: var(--color-surface-sunken);
  color: var(--color-text-tertiary);
  box-shadow: none;
}
.voice-card__status {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.voice-card__hint {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
</style>
