<script setup lang="ts">
import EmberButton from '@/components/ember/EmberButton.vue'
import { APP_NAME, DOWNLOADS_ENABLED } from '@/constants'

/**
 * 移动端引导页(W-5.6b page spec §3.2):单屏居中 —— 标题 / 说明 / 主按钮。
 *
 * Ember 口径:标题 `title` 24 **Fraunces**、说明 `body`、主按钮走 `EmberButton`
 * (size `lg` = 52,与准入页主按钮同一档)。**UA 判定逻辑不动**:
 * 这个页面由路由守卫按 UA 送进来,组件自己不做任何识别。
 *
 * 下载入口仍是「命令按钮」而不是 `<a href>`:仓库里没有下载地址常量
 * (`DOWNLOADS_ENABLED` 是开关,商店上架后才补真实链接),先按禁用态呈现
 * 「下载 App · 敬请期待」,别给一个点了没反应的链接。
 */
</script>

<template>
  <main class="guard">
    <section class="guard__panel ember-card">
      <h1 class="guard__title">请在电脑上打开网页版</h1>
      <p class="guard__desc">手机上请使用「{{ APP_NAME }}」App,体验更完整。</p>
      <EmberButton
        class="guard__download"
        block
        size="lg"
        :disabled="!DOWNLOADS_ENABLED"
      >
        {{ DOWNLOADS_ENABLED ? '下载 App' : '下载 App · 敬请期待' }}
      </EmberButton>
    </section>
  </main>
</template>

<style scoped>
.guard {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 100vh;
  padding: var(--space-20);
}
.guard__panel {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  width: clamp(280px, 82%, var(--ember-form-card-max));
  text-align: center;
}
/* 标题:24 / Fraunces(spec §4.1「title 档用可变字体」) */
.guard__title {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.guard__desc {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
}
</style>
