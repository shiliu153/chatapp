<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { parseApiError } from '@/api/error'
import EmberFormCard from '@/components/ember/EmberFormCard.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberField from '@/components/ember/EmberField.vue'
import { useSessionStore } from '@/stores/session'

/**
 * 登录页(W-5.1):交互与校验规则**一行没改**,只把外壳换成 Ember 组件层。
 * 视觉取值见 page spec §3.3 / §4;错误分两层落位:
 * 字段格式错 → 字段自己的 error 格(spec §4);接口/网络错 → 卡片内错误条(spec §5)。
 */
const PHONE_RE = /^\d{11}$/

const router = useRouter()
const session = useSessionStore()

const phone = ref('')
const code = ref('')
const phoneError = ref('')
const codeError = ref('')
const formError = ref('')
const sending = ref(false)
const submitting = ref(false)
const countdown = ref(0)
let timer: number | undefined

const canSend = computed(() => countdown.value === 0 && !sending.value)

/** 倒计时只写一处:发码成功 60 秒;42901 后端给多少就按多少。 */
function startCountdown(seconds: number): void {
  countdown.value = seconds
  window.clearInterval(timer)
  timer = window.setInterval(() => {
    countdown.value -= 1
    if (countdown.value <= 0) window.clearInterval(timer)
  }, 1000)
}

onUnmounted(() => window.clearInterval(timer))

function clearErrors(): void {
  phoneError.value = ''
  codeError.value = ''
  formError.value = ''
}

/** 手机号格式校验(发码与登录两个入口共用),不合法时落到字段 error 格。 */
function validatePhone(): boolean {
  if (PHONE_RE.test(phone.value)) return true
  phoneError.value = '请输入 11 位手机号'
  return false
}

async function onSend(): Promise<void> {
  clearErrors()
  if (!validatePhone()) return
  sending.value = true
  try {
    await session.sendCode(phone.value)
    startCountdown(60)
  } catch (e) {
    const apiError = parseApiError(e)
    formError.value = apiError.message
    // 42901:后端带 Retry-After,按它倒计时,而不是硬编码 60 秒
    if (apiError.isThrottled && apiError.retryAfter) startCountdown(apiError.retryAfter)
  } finally {
    sending.value = false
  }
}

async function onSubmit(): Promise<void> {
  clearErrors()
  if (!validatePhone()) return
  if (code.value.length !== 6) {
    codeError.value = '请输入 6 位验证码'
    return
  }
  submitting.value = true
  try {
    const { isNewUser } = await session.verify(phone.value, code.value)
    // 新号先去完善资料(与 App 一致):资料不全会永远进不了别人的候选卡
    await router.push(isNewUser ? { name: 'onboarding' } : { name: 'home' })
  } catch (e) {
    formError.value = parseApiError(e).message
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <EmberFormCard title="心跳" description="手机号登录,未注册将自动创建账号" :error="formError">
    <div class="login__fields">
      <EmberField
        v-model="phone"
        type="tel"
        inputmode="numeric"
        placeholder="手机号"
        :maxlength="11"
        :error="phoneError"
        autocomplete="tel"
        @enter="onSubmit"
      />
      <div class="login__code-row">
        <EmberField
          v-model="code"
          class="login__code-field"
          inputmode="numeric"
          placeholder="6 位验证码"
          :maxlength="6"
          :error="codeError"
          autocomplete="one-time-code"
          @enter="onSubmit"
        />
        <EmberButton
          class="login__send"
          variant="secondary"
          size="lg"
          :disabled="!canSend"
          :loading="sending"
          @click="onSend"
        >
          {{ countdown > 0 ? `${countdown} 秒后重发` : '获取验证码' }}
        </EmberButton>
      </div>
    </div>
    <EmberButton
      class="login__submit"
      variant="primary"
      size="lg"
      block
      :loading="submitting"
      @click="onSubmit"
    >
      登录
    </EmberButton>
  </EmberFormCard>
</template>

<style scoped>
.login__fields {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
}
.login__code-row {
  display: flex;
  align-items: flex-start;
  gap: var(--space-8);
}
.login__code-field {
  flex: 1;
  min-width: 0;
}
.login__send {
  flex: none;
  white-space: nowrap;
}
</style>
