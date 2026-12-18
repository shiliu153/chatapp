<script setup lang="ts">
import { computed } from 'vue'
import { useDiscoveryStore } from '@/stores/discovery'
import { PhSparkle } from '@phosphor-icons/vue'
import type { Candidate } from '@/api/types'

/**
 * 「今日精选」区块(批次 S,discovery.md §3.11;Ember 口径见 W-5.2 page spec §3.5)。
 *
 * 横向排列的 6 张迷你卡,点一张进对方资料页。数据来自 store 里已经拉好的
 * `daily`(**包装对象** `{date, candidates}`);为空 / 拉取失败就整块不渲染 ——
 * 它是滑卡主流程之上的加餐,不该抢注意力,也不该把滑卡挡住。
 *
 * Ember 取值:区块标题 `subtitle` 17/w600 + `sparkle` 16 朱砂;迷你卡 `radius.md` +
 * `surface.card` + `elev.1`(深色改 1px 描边)+ 底部 scrim 叠字。
 */
const store = useDiscoveryStore()

const cards = computed<Candidate[]>(() => store.dailyCandidates)

function photoOf(candidate: Candidate): string | null {
  return candidate.photos[0]?.url ?? null
}

/** 「昵称,年龄」;没年龄就只显示昵称(与 App 的精选卡文案一致) */
function titleOf(candidate: Candidate): string {
  return candidate.age === null ? candidate.nickname : `${candidate.nickname},${candidate.age}`
}

/** 无照片时的首字(用 `Array.from` 避免 emoji 昵称被劈成半个代理对)。 */
function initialOf(candidate: Candidate): string {
  return Array.from(candidate.nickname ?? '')[0] ?? '♥'
}
</script>

<template>
  <section v-if="cards.length" class="daily-strip">
    <h2 class="daily-strip__title">
      <span class="daily-strip__icon"><PhSparkle :size="16" aria-hidden="true" /></span>
      今日精选
    </h2>
    <ul class="daily-strip__list">
      <li v-for="card in cards" :key="card.user_id" class="daily-strip__item">
        <RouterLink
          class="daily-strip__card"
          :to="{ name: 'user-profile', params: { id: card.user_id } }"
          :aria-label="`${titleOf(card)},今日精选`"
        >
          <img
            v-if="photoOf(card)"
            class="daily-strip__photo"
            :src="photoOf(card) ?? ''"
            alt=""
          />
          <span v-else class="daily-strip__fallback" aria-hidden="true">{{ initialOf(card) }}</span>
          <span class="daily-strip__scrim">
            <span class="daily-strip__name">{{ titleOf(card) }}</span>
            <span v-if="card.city" class="daily-strip__meta">{{ card.city }}</span>
          </span>
        </RouterLink>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.daily-strip {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
}
.daily-strip__title {
  display: flex;
  align-items: center;
  gap: var(--space-8);
  margin: 0;
  color: var(--color-text-primary);
  font-size: var(--font-size-subtitle);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-subtitle);
}
.daily-strip__icon {
  display: inline-flex;
  color: var(--color-brand-default);
}
.daily-strip__list {
  display: flex;
  gap: var(--space-12);
  margin: 0;
  padding: 0 0 var(--space-4);
  overflow-x: auto;
  list-style: none;
}
.daily-strip__item {
  flex: none;
}
/* 迷你卡:112×156(3:4,与 App 的精选卡同比例) */
.daily-strip__card {
  position: relative;
  display: block;
  width: 112px;
  height: 156px;
  overflow: hidden;
  border: 1px solid var(--ember-card-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface-card);
  box-shadow: var(--ember-card-shadow);
  transition: transform var(--ember-duration-fast) var(--ember-ease-fast);
}
.daily-strip__card:active {
  transform: scale(var(--ember-card-press-scale));
}
.daily-strip__photo {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.daily-strip__fallback {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  height: 100%;
  background-color: var(--color-surface-sunken);
  color: var(--color-text-tertiary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
}
.daily-strip__scrim {
  position: absolute;
  inset: auto 0 0 0;
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
  padding: var(--space-32) var(--space-8) var(--space-8);
  background: linear-gradient(to bottom, transparent, var(--color-overlay-scrim));
  color: var(--color-overlay-on);
}
.daily-strip__name {
  overflow: hidden;
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-bold);
  line-height: var(--font-line-height-caption);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.daily-strip__meta {
  overflow: hidden;
  font-size: var(--font-size-micro);
  line-height: var(--font-line-height-micro);
  opacity: 0.9;
  text-overflow: ellipsis;
  white-space: nowrap;
}
@media (prefers-reduced-motion: reduce) {
  .daily-strip__card {
    transition-duration: var(--ember-duration-effects);
    transition-timing-function: var(--ember-ease-effects);
  }
  .daily-strip__card:active {
    transform: none;
  }
}
</style>
