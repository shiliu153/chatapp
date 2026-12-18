<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import { PhCaretLeft } from '@phosphor-icons/vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import { useDiscoveryStore } from '@/stores/discovery'
import { useVisitsStore } from '@/stores/visits'
import type { ProfileVisit } from '@/api/types'
import MatchMoment from './MatchMoment.vue'

/**
 * 谁看过我(W-5.6b page spec §3.2):**二级页 shell** + 卡片网格。
 *
 * 卡面复用 W-5.2a 的口径:`EmberAvatar` 96 + `.ember-card`,底部主按钮「打招呼」;空态 / 错误态 = `EmberEmpty`。
 *
 * **业务逻辑零改动**:store(`visits` / `discovery`)、游标分页、配对后的 `dismissMatched`
 * 与跳聊天次序一行未改。
 */
const store = useVisitsStore()
const discovery = useDiscoveryStore()
const router = useRouter()
const scrolled = usePageScrolled()
const hasMore = computed(() => store.items.length < store.count)

/**
 * 空态 / 错误态插画:发现域没有单独的「谁看过我」导出物(新增场景要另立设计任务),
 * 按「最接近的语义」复用发现页那对。
 */
const EMPTY_ART = {
  light: '/illustrations/discovery_empty_light.png',
  dark: '/illustrations/discovery_empty_dark.png',
}
const FAILED_ART = {
  light: '/illustrations/discovery_load_failed_light.png',
  dark: '/illustrations/discovery_load_failed_dark.png',
}

onMounted(() => {
  reload()
})

function reload() {
  store.load(true).catch(() => {})
}

async function loadMore() {
  try {
    await store.load()
  } catch {
    /* store.error 已展示 */
  }
}

async function onAccept(item: ProfileVisit) {
  try {
    await store.accept(item.user_id)
    if (store.matched) await discovery.loadMatches(true)
  } catch {
    /* store.error 已展示 */
  }
}

function onChat() {
  const target = store.matched
  store.dismissMatched()
  if (target) router.push({ name: 'chat', params: { peerId: `u${target.user_id}` } })
}

function subtitle(item: ProfileVisit): string {
  const parts = [
    item.age === null ? '' : `${item.age} 岁`,
    item.city,
    ...item.tags.slice(0, 3).map((tag) => tag.name),
    formatVisitedAt(item.visited_at),
  ]
  return parts.filter(Boolean).join(' · ')
}

function formatVisitedAt(iso: string): string {
  const minutes = Math.floor((Date.now() - new Date(iso).getTime()) / 60000)
  if (minutes < 1) return '刚刚'
  if (minutes < 60) return `${minutes} 分钟前`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} 小时前`
  return `${Math.floor(hours / 24)} 天前`
}
</script>

<template>
  <section class="visits">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <RouterLink class="ember-page-header__back" :to="{ name: 'discovery' }" aria-label="返回">
        <PhCaretLeft :size="22" aria-hidden="true" />
      </RouterLink>
      <h1 class="ember-page-header__title">谁看过我</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="visits__body">
      <p v-if="store.error && store.items.length > 0" class="visits__error">{{ store.error }}</p>

      <div
        v-if="store.loading && store.items.length === 0"
        class="visits__grid"
        aria-hidden="true"
      >
        <div v-for="i in 3" :key="i" class="visits__skeleton ember-skeleton" />
      </div>
      <EmberEmpty
        v-else-if="store.error && store.items.length === 0"
        :illustration="FAILED_ART"
        :title="store.error"
      >
        <EmberButton class="visits__retry" variant="primary" @click="reload">重试</EmberButton>
      </EmberEmpty>
      <EmberEmpty
        v-else-if="!store.loading && store.items.length === 0"
        :illustration="EMPTY_ART"
        title="还没有人看过你"
        description="完善资料、多发动态,被看到的机会更多"
      />

      <ul v-else class="visits__grid">
        <li v-for="item in store.items" :key="item.user_id" class="visits__row ember-card">
          <RouterLink
            class="visits__person"
            :to="{ name: 'user-profile', params: { id: item.user_id } }"
          >
            <EmberAvatar :src="item.photos[0]?.url" :name="item.nickname" :size="96" />
          </RouterLink>
          <span class="visits__meta">
            <span class="visits__name">{{ item.nickname || `用户${item.user_id}` }}</span>
            <span class="visits__sub">{{ subtitle(item) }}</span>
          </span>
          <EmberButton
            class="visits__accept"
            variant="primary"
            block
            :loading="store.busyUserId === item.user_id"
            @click="onAccept(item)"
          >
            打招呼
          </EmberButton>
        </li>
      </ul>

      <EmberButton
        v-if="hasMore"
        class="visits__more"
        variant="text"
        block
        @click="loadMore"
      >
        加载更多
      </EmberButton>
    </div>

    <MatchMoment
      v-if="store.matched"
      :candidate="store.matched"
      @close="store.dismissMatched()"
      @chat="onChat"
    />
  </section>
</template>

<style scoped>
/* 二级页内容区:水平内边距 20(spec §9.4) */
.visits__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
  width: clamp(520px, 56%, 760px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-20);
}
.visits__error {
  margin: 0;
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.visits__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 200px), 1fr));
  gap: var(--space-16);
  margin: 0;
  padding: 0;
  list-style: none;
}
.visits__skeleton {
  height: 232px;
}
.visits__row {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-8);
  text-align: center;
}
.visits__person {
  color: inherit;
  text-decoration: none;
}
.visits__meta {
  display: flex;
  min-width: 0;
  max-width: 100%;
  flex-direction: column;
  gap: var(--space-4);
}
.visits__name {
  overflow: hidden;
  color: var(--color-text-primary);
  font-size: var(--font-size-subtitle);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-subtitle);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.visits__sub {
  overflow: hidden;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.visits__accept {
  margin-top: auto;
}
.visits__more {
  align-self: center;
}
</style>
