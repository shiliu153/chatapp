<script setup lang="ts"></script>

<template>
  <section class="page">
    <h1 class="page__title">账号已被封禁</h1>
    <p class="page__hint">你的账号因违反社区规范已被限制使用。如有疑问请联系客服。</p>
  </section>
</template>

<style scoped>
.page {
  padding: var(--space-24);
}
.page__title {
  margin: 0 0 var(--space-4);
  font-size: var(--font-size-display);
  font-weight: var(--font-weight-bold); /* Ember 顶层字重只到 700 */
}
.page__hint {
  margin: 0;
  font-size: var(--font-size-caption);
  color: var(--color-text-secondary);
}
</style>
