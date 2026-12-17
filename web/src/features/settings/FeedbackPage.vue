<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { parseApiError } from '@/api/error'
import { submitFeedback, type FeedbackType } from '@/api/settings'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberField from '@/components/ember/EmberField.vue'
import EmberFormCard from '@/components/ember/EmberFormCard.vue'
import EmberRadioChip from '@/components/ember/EmberRadioChip.vue'
import EmberTextarea from '@/components/ember/EmberTextarea.vue'
import IconCaretLeft from '@/components/icons/IconCaretLeft.vue'
import IconSparkle from '@/components/icons/IconSparkle.vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import { APP_NAME } from '@/constants'

/**
 * 意见反馈(W-5.5b page spec §3.4「反馈页」):`EmberFormCard` + `EmberTextarea` + 主按钮。
 *
 * 提交口径未改:`POST /feedback` 的 `type` / `content` / `contact`(选填不填就不带)、
 * 内容不足 10 字时按钮禁用、失败显示后端文案并保留输入。
 *
 * 三类控件都换成 Ember 组件:类型四选一用 `EmberRadioChip`(原生 radio,键盘与读屏
 * 自带语义),正文用 `EmberTextarea`(与 `EmberField` 同一套四态取值),联系方式用
 * `EmberField`。卡片标题写「反馈内容」而不是「意见反馈」——页面名已经在顶栏,
 * 再写一遍就是同一句话出现两次(§9.4 的 shell 负责标题)。
 */
const router = useRouter()
const scrolled = usePageScrolled()

const TYPES: { value: FeedbackType; label: string }[] = [
  { value: 'feature', label: '功能建议' },
  { value: 'bug', label: '问题反馈' },
  { value: 'account', label: '账号问题' },
  { value: 'other', label: '其他' },
]

const type = ref<FeedbackType>('feature')
const content = ref('')
const contact = ref('')
const submitting = ref(false)
const error = ref('')
const submitted = ref(false)

const canSubmit = computed(() => !submitting.value && content.value.trim().length >= 10)

/** 二级页返回:直接打开链接时没有上一页,退回设置。 */
function goBack(): void {
  if (window.history.length > 1) void router.back()
  else void router.push({ name: 'settings' })
}

async function onSubmit() {
  if (!canSubmit.value) return
  submitting.value = true
  error.value = ''
  try {
    await submitFeedback({
      type: type.value,
      content: content.value.trim(),
      ...(contact.value.trim() ? { contact: contact.value.trim() } : {}),
    })
    submitted.value = true
  } catch (e) {
    error.value = parseApiError(e).message
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="feedback">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <button
        type="button"
        class="ember-page-header__back"
        aria-label="返回"
        @click="goBack"
      >
        <IconCaretLeft :size="22" />
      </button>
      <h1 class="ember-page-header__title">意见反馈</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="feedback__body">
      <!-- 提交成功:一条确认 + 回设置(轻量结果反馈,不打断流程) -->
      <div v-if="submitted" class="ember-card feedback--done">
        <span class="feedback__check" aria-hidden="true"><IconSparkle :size="28" /></span>
        <h2 class="feedback__done-title">已收到你的反馈</h2>
        <p class="feedback__done-desc">我们会认真看每一条建议,感谢你帮助{{ APP_NAME }}变得更好。</p>
        <EmberButton block size="lg" @click="router.push({ name: 'settings' })">
          返回设置
        </EmberButton>
      </div>

      <EmberFormCard
        v-else
        title="反馈内容"
        description="说说遇到了什么,或希望我们做什么(至少 10 字)"
        :error="error"
      >
        <div class="feedback__types">
          <span class="feedback__label">反馈类型</span>
          <EmberRadioChip
            v-model="type"
            :options="TYPES"
            label="反馈类型"
            block
          />
        </div>

        <div class="feedback__field">
          <EmberTextarea
            v-model="content"
            class="feedback__content"
            label="反馈内容"
            placeholder="说说遇到了什么,或希望我们做什么(至少 10 字)"
            :rows="6"
            :maxlength="500"
            :disabled="submitting"
          />
          <span class="feedback__count">{{ content.length }}/500</span>
        </div>

        <EmberField
          v-model="contact"
          class="feedback__contact"
          label="联系方式(选填)"
          placeholder="手机号 / 邮箱 / 微信,方便我们回复你"
          :maxlength="64"
          :disabled="submitting"
        />

        <EmberButton
          class="feedback__submit"
          block
          size="lg"
          :disabled="!canSubmit"
          :loading="submitting"
          @click="onSubmit"
        >
          提交反馈
        </EmberButton>
      </EmberFormCard>
    </div>
  </div>
</template>

<style scoped>
.feedback {
  display: flex;
  flex-direction: column;
  min-height: 100%;
  background-color: var(--color-surface-page);
}
/* 二级页内容区:水平内边距 20(规范 §9.4) */
.feedback__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
  width: clamp(480px, 48%, 640px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-20);
}
/* `EmberFormCard` 自带的外壳是按「整页准入表单」写的(100vh + 居中 + 页面底色),
   这里是带顶栏的二级页,外壳的三件事都已经由页面与顶栏承担 —— 就地退掉,
   否则会多出一屏高、卡片被垂直居中 */
.feedback__body :deep(.ember-auth-card-wrap) {
  display: block;
  min-height: 0;
  padding: 0;
  background-color: transparent;
}
.feedback__body :deep(.ember-auth-card) {
  width: 100%;
  max-width: 100%;
}
.feedback--done {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-16);
  text-align: center;
}
.feedback__check {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 64px;
  height: 64px;
  border-radius: var(--radius-pill);
  background-color: var(--color-surface-sunken);
  color: var(--color-brand-default);
}
.feedback__done-title {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.feedback__done-desc {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
}
.feedback__types {
  display: flex;
  flex-direction: column;
  gap: var(--space-8);
}
.feedback__label {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.feedback__field {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}
.feedback__count {
  align-self: flex-end;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-micro);
  line-height: var(--font-line-height-micro);
}
</style>
