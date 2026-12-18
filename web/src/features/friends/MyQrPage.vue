<script setup lang="ts">
import EmberButton from '@/components/ember/EmberButton.vue'
import { PhCaretLeft } from '@phosphor-icons/vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import MyQrCard from './MyQrCard.vue'

/**
 * 「我的二维码」页(W1 / 计划 Task 17):二级页 shell(返回 + 标题 17/w600)+ `MyQrCard`。
 *
 * 单独一页而不是塞进设置:二维码是「让对面扫我」的主路径,入口在好友申请页右上角
 * 与侧栏「好友」行,二级页只是它的容器。
 */
const scrolled = usePageScrolled()
</script>

<template>
  <section class="my-qr-page">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <RouterLink class="ember-page-header__back" :to="{ name: 'friends-requests' }" aria-label="返回">
        <PhCaretLeft :size="22" aria-hidden="true" />
      </RouterLink>
      <h1 class="ember-page-header__title">我的二维码</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="my-qr-page__body">
      <MyQrCard />
      <RouterLink :to="{ name: 'friends-requests' }">
        <EmberButton variant="text" block>去看好友申请</EmberButton>
      </RouterLink>
    </div>
  </section>
</template>

<style scoped>
.my-qr-page__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
  width: clamp(360px, 40%, 520px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-20);
}
</style>
