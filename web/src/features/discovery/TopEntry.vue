<script setup lang="ts">
import type { RouteLocationRaw } from 'vue-router'
import EmberBadge from '@/components/ember/EmberBadge.vue'

/**
 * 发现页顶部的二级入口胶囊(W-5.2 page spec §3.5):Phosphor 图标 20 + 文案 `caption` 13 +
 * `EmberBadge` 数量角标。
 *
 * 图标走默认插槽而不是 `icon: string`:图标是**各自一份组件**(`components/icons/`),
 * 一个 prop 装不下 Regular / Fill 两种;文案仍是文字,所以图标自身 `aria-hidden`,
 * 可读名由文案承担(§8.4)。
 *
 * 热区:`min-height` 取 Web 触控下限 44(§8.4「图标本体可以小,热区不能缩」)。
 */
defineProps<{
  label: string
  to: RouteLocationRaw
  count: number
}>()
</script>

<template>
  <RouterLink class="top-entry" :to="to">
    <span class="top-entry__icon"><slot /></span>
    <span class="top-entry__label">{{ label }}</span>
    <EmberBadge v-if="count > 0" :count="count" />
  </RouterLink>
</template>

<style scoped>
.top-entry {
  display: inline-flex;
  align-items: center;
  gap: var(--space-8);
  align-self: flex-start;
  min-height: var(--size-touch-web); /* 44:Web 触控下限 */
  padding-inline: var(--space-12);
  border: 1px solid var(--color-border-divider);
  border-radius: var(--radius-pill);
  background-color: var(--color-surface-card);
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  text-decoration: none;
  transition: background-color var(--ember-duration-fast) var(--ember-ease-fast);
}
.top-entry:hover {
  background-color: var(--color-surface-sunken);
}
.top-entry:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
.top-entry__icon {
  display: inline-flex;
  flex: none;
  color: var(--color-brand-default);
}
</style>
