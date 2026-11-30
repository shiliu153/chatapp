<script setup lang="ts">
import { computed } from 'vue'
import { agreementText } from './agreement'
import { privacyText } from './privacy'

/**
 * 协议 / 隐私正文页(W-5.1):纯静态排版页,内容仍来自 `agreement.ts` / `privacy.ts`
 * (与 App 的 `legal_texts.dart` 逐字一致,由单测抽查)。视觉取值见 page spec §3.3:
 * title 24 Fraunces + body 15/1.55,单栏阅读宽 `--ember-legal-max`(720)居中。
 */
const props = defineProps<{ kind: 'agreement' | 'privacy' }>()

const title = computed(() => (props.kind === 'agreement' ? '用户协议' : '隐私政策'))
const body = computed(() => (props.kind === 'agreement' ? agreementText : privacyText))
</script>

<template>
  <main class="legal">
    <article class="legal__doc">
      <h1 class="legal__title">{{ title }}</h1>
      <pre class="legal__body">{{ body }}</pre>
    </article>
  </main>
</template>

<style scoped>
.legal {
  display: flex;
  justify-content: center;
  min-height: 100vh;
  padding: var(--space-24) var(--space-20);
  background-color: var(--color-surface-page);
}
.legal__doc {
  width: 100%;
  max-width: var(--ember-legal-max);
  padding: var(--space-24);
  border: 1px solid var(--ember-card-border);
  border-radius: var(--radius-lg);
  background-color: var(--color-surface-card);
  box-shadow: var(--ember-card-shadow);
}
.legal__title {
  margin: 0 0 var(--space-12);
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.legal__body {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-body);
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
  white-space: pre-wrap;
}
</style>
