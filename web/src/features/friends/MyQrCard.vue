<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import QRCode from 'qrcode'
import { parseApiError } from '@/api/error'
import { fetchMyQr } from '@/api/users'
import type { MyQrPayload } from '@/api/types'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import IconArrowsClockwise from '@/components/icons/IconArrowsClockwise.vue'

/**
 * 我的邀请二维码(W1 / 计划 Task 17,契约 `users.md` §2.15)。
 *
 * 服务端**只给字符串**(`payload` + `expires_at` + `ttl`),图片由本组件用 `qrcode` 渲染:
 * `QRCode.toDataURL` 出一张 PNG data URL 塞进 `<img>`。三条口径:
 *
 * 1. **倒计时到期自动换一张**:邀请码默认 600 秒,到期后必须重拉(重拉就会换一张新的),
 *    否则用户举着一张已过期的码让别人扫,对方只会拿到 `40007`;
 * 2. **把 payload 也印出来**:PC 用户可以把这行字符串直接发给朋友,不必用手机拍屏;
 * 3. **不做摄像头扫码**(设计决策 4):页面上明说「扫码请在 App 里操作」,不引扫码库。
 *
 * 配色用 `qrcode` 默认的黑白:朱砂色在低亮度屏上对比度不足会扫不出来(可用性 > 视觉)。
 */
const qr = ref<MyQrPayload | null>(null)
const dataUrl = ref('')
const error = ref('')
const loading = ref(false)
/** 剩余秒数:由 `expires_at` 算起,每秒递减,到 0 自动重拉 */
const left = ref(0)

let ticker: ReturnType<typeof setInterval> | undefined

/** 倒计时展示成 `mm:ss`(600 秒 → 10:00) */
const countdown = computed(() => {
  const total = left.value
  const mm = String(Math.floor(total / 60)).padStart(2, '0')
  const ss = String(total % 60).padStart(2, '0')
  return `${mm}:${ss}`
})

function stopTicker(): void {
  if (ticker) clearInterval(ticker)
  ticker = undefined
}

/** 起倒计时:每减一秒就重算;减到 0 且这张码本来是有期限的,就自动重拉一张。 */
function startCountdown(expiresAt: number): void {
  stopTicker()
  left.value = Math.max(0, Math.floor(expiresAt - Date.now() / 1000))
  ticker = setInterval(() => {
    left.value = Math.max(0, left.value - 1)
    if (left.value === 0) {
      stopTicker()
      // ttl=0 是服务端的异常值:再拉也是 0,别把自己转成死循环
      if ((qr.value?.ttl ?? 0) > 0) void load()
    }
  }, 1000)
}

/** 拉一张新码(进入页面、点刷新、到期自动)。并发只留一次。 */
async function load(): Promise<void> {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    const data = await fetchMyQr()
    const image = await QRCode.toDataURL(data.payload, { margin: 1, width: 240 })
    qr.value = data
    dataUrl.value = image
    startCountdown(data.expires_at)
  } catch (e) {
    error.value = parseApiError(e).message
    stopTicker()
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void load()
})

onBeforeUnmount(stopTicker)
</script>

<template>
  <div class="my-qr ember-card">
    <p v-if="!qr && error" class="my-qr__error">{{ error }}</p>
    <EmberEmpty
      v-else-if="!qr && loading"
      class="my-qr__loading"
      title="正在生成二维码…"
    />

    <template v-else-if="qr">
      <img class="my-qr__image" :src="dataUrl" alt="我的邀请二维码" />
      <p class="my-qr__countdown" :class="{ 'my-qr__countdown--stale': left === 0 }">
        有效期剩余 <span class="my-qr__clock">{{ countdown }}</span>,到期自动换一张
      </p>
      <p class="my-qr__payload-label">也可以把这行发给朋友:</p>
      <code class="my-qr__payload">{{ qr.payload }}</code>
      <p v-if="error" class="my-qr__error">{{ error }}</p>
      <EmberButton
        class="my-qr__refresh"
        variant="secondary"
        :loading="loading"
        @click="load"
      >
        <IconArrowsClockwise :size="16" />
        换一张
      </EmberButton>
      <p class="my-qr__note">扫码请在 App 里操作</p>
    </template>
  </div>
</template>

<style scoped>
.my-qr {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-12);
  text-align: center;
}
.my-qr__image {
  width: 240px;
  height: 240px;
  border-radius: var(--radius-md);
  background-color: var(--color-surface-card);
}
.my-qr__countdown {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
/* 到期那一刻:文案换成警示色(颜色不是唯一线索 —— 上面那句「到期自动换一张」已经在说事) */
.my-qr__countdown--stale {
  color: var(--color-status-warning);
}
.my-qr__clock {
  color: var(--color-text-primary);
  font-weight: var(--font-weight-semibold);
}
.my-qr__payload-label {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
/* 等宽字体:让 payload 的 user_id / 签名一眼能数清(字号仍走 token) */
.my-qr__payload {
  max-width: 100%;
  padding: var(--space-8) var(--space-12);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface-sunken);
  color: var(--color-text-primary);
  font-family: ui-monospace, monospace;
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  overflow-wrap: anywhere;
  user-select: all;
}
.my-qr__error {
  margin: 0;
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.my-qr__refresh {
  display: inline-flex;
  align-items: center;
  gap: var(--space-4);
}
.my-qr__note {
  margin: 0;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.my-qr__loading {
  padding: var(--space-32) 0;
}
</style>
