<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { parseApiError } from '@/api/error'
import EmberFormCard from '@/components/ember/EmberFormCard.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberField from '@/components/ember/EmberField.vue'
import { APP_NAME } from '@/constants'
import { useSessionStore } from '@/stores/session'

/**
 * 登录页(W-5.1)。**准入凭证是 PIN,不是短信验证码**(报告 S1 方案 A,2026-12-12 拍板):
 * 每个受邀号码有一份由运营生成、当面向本人交付的 6 位 PIN。接口名 `/auth/sms/*` 与请求体
 * 字段 `code` 都是历史包袱 —— 路径与形状**刻意没变**(见 `docs/api/auth.md` 顶部),所以
 * 内部变量仍叫 `code`,只有界面文案叫 PIN。
 *
 * **本页没有「获取验证码 / 重新发送」按钮**(与 App 侧 issue 740 同口径):PIN 模式下
 * `POST /auth/sms/send` 既不发任何东西、也不占重发间隔,恒回 `{"status": "ok"}`(报告 S1
 * 契约 §0.2)。留着它只有两种下场 —— 文案写着「获取验证码」但那条短信永远不会来(骗人),
 * 或者改成「重试」而它其实什么都不做(白占一步)。它原本能提前暴露的两个错误(40301 不在
 * 受邀名单 / 40006 没开通 PIN)在提交 PIN 时同样会回来,信息一点没少,只是晚一拍。
 *
 * 视觉取值见 page spec §3.3 / §4;错误分两层落位:字段格式错 → 字段自己的 error 格
 * (spec §4);接口/网络错 → 卡片内错误条(spec §5)。
 */
const PHONE_RE = /^\d{11}$/

/** PIN 形态:**正好 6 位数字**。6 位是后端契约,「必须是数字」由本地先挡(省一次往返)。 */
const PIN_RE = /^\d{6}$/
/** PIN 位数;`maxlength` 与校验正则共用这一个常量。 */
const PIN_LENGTH = 6

const router = useRouter()
const session = useSessionStore()

const phone = ref('')
const code = ref('')
const phoneError = ref('')
const codeError = ref('')
const formError = ref('')
const submitting = ref(false)

function clearErrors(): void {
  phoneError.value = ''
  codeError.value = ''
  formError.value = ''
}

/** 手机号格式校验,不合法时落到字段 error 格。 */
function validatePhone(): boolean {
  if (PHONE_RE.test(phone.value)) return true
  phoneError.value = '请输入 11 位手机号'
  return false
}

async function onSubmit(): Promise<void> {
  clearErrors()
  if (!validatePhone()) return
  if (!PIN_RE.test(code.value)) {
    codeError.value = '请输入 6 位数字 PIN'
    return
  }
  submitting.value = true
  try {
    const { isNewUser } = await session.verify(phone.value, code.value)
    // 新号先去完善资料(与 App 一致):资料不全会永远进不了别人的候选卡
    await router.push(isNewUser ? { name: 'onboarding' } : { name: 'home' })
  } catch (e) {
    // 服务端错误(PIN 不对 40002 / 没开通 PIN 40006 / 连错锁定 42902)一律原样展示后端
    // `message`,口径见 `docs/api/auth.md` 1.2;客户端不另造一套文案。
    formError.value = parseApiError(e).message
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <EmberFormCard :title="APP_NAME" description="手机号登录,未注册将自动创建账号" :error="formError">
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
      <div class="login__pin">
        <EmberField
          v-model="code"
          label="PIN（6 位数字）"
          placeholder="PIN（6 位数字）"
          inputmode="numeric"
          :maxlength="PIN_LENGTH"
          :error="codeError"
          autocomplete="off"
          @enter="onSubmit"
        />
        <!-- PIN 的来源必须写清(报告 S1 契约 §0.5.3):它不是短信下发,所以不能写「已发送」,
             只能告诉用户去哪儿要。与 App 侧 issue 740 同一句。 -->
        <p class="login__hint">找邀请你的人索取 6 位 PIN（PIN 不会通过短信下发）</p>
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
.login__pin {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}
.login__hint {
  margin: 0;
  color: var(--color-text-tertiary);
  font-family: var(--font-family-body);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
</style>
