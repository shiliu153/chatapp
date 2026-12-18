<script setup lang="ts">
import { onMounted } from 'vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import EmberSegmented from '@/components/ember/EmberSegmented.vue'
import { PhCaretLeft } from '@phosphor-icons/vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import { STATS_PERIODS, useStatsStore } from '@/stores/stats'
import type { StatsPeriod } from '@/api/types'

/**
 * 我的数据(W-5.6b page spec §3.2):**二级页 shell** + 七张指标卡。
 *
 * Ember 口径:顶栏 `.ember-page-header`;周期切换换 `EmberSegmented`(视图切换,
 * 按 tabs 语义);指标卡 = `.ember-card` + 数值 `title` 24 **Fraunces** + 标签 `caption`;
 * **空值渲染「—」**(`text.tertiary`)而不是 0 或空白(§4 状态清单)。
 *
 * **业务逻辑零改动**:store(`stats`)、周期请求序号、同值不重拉的口径一行未改。
 */
const store = useStatsStore()
const scrolled = usePageScrolled()

/** 错误态插画:与回声页列表失败同一张(同一类「拉不到数据」,§8.3 不新增导出物) */
const FAILED_ART = {
  light: '/illustrations/square_error_light.png',
  dark: '/illustrations/square_error_dark.png',
}

onMounted(() => {
  reload()
})

function reload(): void {
  // store.error 已承载失败文案,这里不再重复处理
  store.load().catch(() => {})
}

function onPeriod(next: StatsPeriod): void {
  // 切换即重新请求;失败同样由 store.error 展示
  store.setPeriod(next).catch(() => {})
}

/**
 * 数值展示:有限数字照原样(0 就是 0),拿不到数值时给全角破折号。
 * 为什么不是空串:`—` 明确表达「这一项这次没有数」,空串会被读成「这一格坏了」。
 */
function valueText(value: number): string {
  return Number.isFinite(value) ? String(value) : '—'
}
</script>

<template>
  <section class="stats">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <RouterLink class="ember-page-header__back" :to="{ name: 'settings' }" aria-label="返回">
        <PhCaretLeft :size="22" aria-hidden="true" />
      </RouterLink>
      <h1 class="ember-page-header__title">我的数据</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="stats__body">
      <p class="stats__desc">按自然周 / 月 / 年统计你自己的使用情况</p>

      <EmberSegmented
        :options="STATS_PERIODS"
        :model-value="store.period"
        label="统计周期"
        @update:model-value="onPeriod"
      />

      <!-- 周期标签:让用户知道这些数字的统计范围(含首含尾) -->
      <p v-if="store.rangeText" class="stats__range">{{ store.rangeText }}</p>

      <div
        v-if="store.loading && !store.report"
        class="stats__grid"
        aria-hidden="true"
      >
        <div v-for="i in 7" :key="i" class="stats__skeleton ember-skeleton" />
      </div>

      <EmberEmpty
        v-else-if="store.error && !store.report"
        :illustration="FAILED_ART"
        :title="store.error"
      >
        <EmberButton class="stats__retry" variant="primary" @click="reload">重试</EmberButton>
      </EmberEmpty>

      <template v-else-if="store.report">
        <!-- 周期切换失败但还留着上一份报告的情况:数字不动,只提示错误 -->
        <p v-if="store.error" class="stats__error">{{ store.error }}</p>
        <div class="stats__grid">
          <div v-for="card in store.cards" :key="card.key" class="stats__card ember-card">
            <p
              class="stats__value"
              :class="{ 'stats__value--empty': !Number.isFinite(card.value) }"
            >
              {{ valueText(card.value) }}
            </p>
            <p class="stats__label">{{ card.label }}</p>
          </div>
        </div>
      </template>
    </div>
  </section>
</template>

<style scoped>
/* 二级页内容区:水平内边距 20(spec §9.4) */
.stats__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  width: clamp(480px, 52%, 720px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-20);
}
.stats__desc {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.stats__range {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  font-variant-numeric: tabular-nums;
}
.stats__error {
  margin: 0;
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.stats__grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(132px, 1fr));
  gap: var(--space-12);
}
.stats__skeleton {
  height: 88px;
}
.stats__card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-4);
  text-align: center;
}
/* 数值:24 / Fraunces(spec §8.2「数字」档);等宽数字避免逐卡跳动 */
.stats__value {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
  font-variant-numeric: tabular-nums;
}
/* 空值「—」:退回三级文字色,别让人以为是 0 */
.stats__value--empty {
  color: var(--color-text-tertiary);
}
.stats__label {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
</style>
