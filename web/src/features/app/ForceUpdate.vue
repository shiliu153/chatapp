<script setup lang="ts">
/**
 * 强制更新页(W-5.1):版本闸门,全窗口居中、**没有任何出口**(没有「跳过」、没有返回)。
 * 视觉取值见 page spec §3.3:标题 24、说明 15 `text.secondary`、版本号 13 `text.tertiary`,
 * 下载入口用「主按钮外观的 `<a>`」(复用 `ember-components.css` 的 `.ember-button` 类);
 * 没有 `download_url` 时只显示文案。
 */
import { APP_NAME } from '@/constants'

defineProps<{ current: string; min: string; downloadUrl: string }>()
</script>

<template>
  <main class="force-update">
    <h1 class="force-update__title">需要更新后才能继续使用</h1>
    <p class="force-update__desc">请下载最新版本后重新打开{{ APP_NAME }}。</p>
    <p class="force-update__version">当前版本 {{ current }} · 最低要求 {{ min }}</p>
    <a
      v-if="downloadUrl"
      class="ember-button ember-button--primary ember-button--lg force-update__link"
      :href="downloadUrl"
    >
      下载新版本
    </a>
  </main>
</template>

<style scoped>
.force-update {
  display: grid;
  place-content: center;
  justify-items: center;
  gap: var(--space-12);
  min-height: 100vh;
  padding: var(--space-32);
  background-color: var(--color-surface-page);
  color: var(--color-text-primary);
  text-align: center;
}
.force-update__title {
  margin: 0;
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.force-update__desc {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
}
.force-update__version {
  margin: 0;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.force-update__link {
  margin-top: var(--space-12);
  text-decoration: none;
}
</style>
