<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import { PhCaretLeft } from '@phosphor-icons/vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import { useDiscoveryStore } from '@/stores/discovery'
import { useLikesStore } from '@/stores/likes'
import type { LikeReceived } from '@/api/types'
import MatchMoment from './MatchMoment.vue'

/**
 * 喜欢我的人(W-5.6b page spec §3.2):**二级页 shell** + 卡片网格。
 *
 * 卡面复用 W-5.2a 的口径:`EmberAvatar` 96 + `.ember-card`,底部主按钮「喜欢 TA」
 * (回喜欢 = 滑右,命中就弹 `MatchMoment`);空态 / 错误态 = `EmberEmpty`。
 *
 * **业务逻辑零改动**:store(`likes` / `discovery`)、游标分页、配对后的 `dismissMatched`
 * 与跳聊天次序一行未改。
 */
const store = useLikesStore()
const discovery = useDiscoveryStore()
const router = useRouter()
const scrolled = usePageScrolled()
const hasMore = computed(() => store.items.length < store.count)

/**
 * 空态 / 错误态插画:发现域没有单独的「喜欢你的人」导出物(新增场景要另立设计任务),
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

async function onAccept(item: LikeReceived) {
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

function subtitle(item: LikeReceived): string {
  const parts = [
    item.age === null ? '' : `${item.age} 岁`,
    item.city,
    ...item.tags.slice(0, 3).map((tag) => tag.name),
    formatLikedAt(item.liked_at),
  ]
  return parts.filter(Boolean).join(' · ')
}

function formatLikedAt(iso: string): string {
  const minutes = Math.floor((Date.now() - new Date(iso).getTime()) / 60000)
  if (minutes < 1) return '刚刚'
  if (minutes < 60) return `${minutes} 分钟前`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} 小时前`
  return `${Math.floor(hours / 24)} 天前`
}
</script>

<template>
  <section class="likes">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <RouterLink class="ember-page-header__back" :to="{ name: 'discovery' }" aria-label="返回">
        <PhCaretLeft :size="22" aria-hidden="true" />
      </RouterLink>
      <h1 class="ember-page-header__title">喜欢我的人</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="likes__body">
      <p v-if="store.error && store.items.length > 0" class="likes__error">{{ store.error }}</p>

      <div
        v-if="store.loading && store.items.length === 0"
        class="likes__grid"
        aria-hidden="true"
      >
        <div v-for="i in 3" :key="i" class="likes__skeleton ember-skeleton" />
      </div>
      <EmberEmpty
        v-else-if="store.error && store.items.length === 0"
        :illustration="FAILED_ART"
        :title="store.error"
      >
        <EmberButton class="likes__retry" variant="primary" @click="reload">重试</EmberButton>
      </EmberEmpty>
      <EmberEmpty
        v-else-if="!store.loading && store.items.length === 0"
        :illustration="EMPTY_ART"
        title="还没有人喜欢你"
        description="把资料完善一点,多滑几张卡,缘分快到了"
      />

      <ul v-else class="likes__grid">
        <li v-for="item in store.items" :key="item.user_id" class="likes__row ember-card">
          <RouterLink
            class="likes__person"
            :to="{ name: 'user-profile', params: { id: item.user_id } }"
          >
            <EmberAvatar :src="item.photos[0]?.url" :name="item.nickname" :size="96" />
          </RouterLink>
          <span class="likes__meta">
            <span class="likes__name">{{ item.nickname || `用户${item.user_id}` }}</span>
            <span class="likes__sub">{{ subtitle(item) }}</span>
          </span>
          <EmberButton
            class="likes__accept"
            variant="primary"
            block
            :loading="store.busyUserId === item.user_id"
            @click="onAccept(item)"
          >
            喜欢 TA
          </EmberButton>
        </li>
      </ul>

      <EmberButton
        v-if="hasMore"
        class="likes__more"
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
.likes__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
  width: clamp(520px, 56%, 760px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-20);
}
.likes__error {
  margin: 0;
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.likes__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 200px), 1fr));
  gap: var(--space-16);
  margin: 0;
  padding: 0;
  list-style: none;
}
.likes__skeleton {
  height: 232px;
}
.likes__row {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-8);
  text-align: center;
}
.likes__person {
  color: inherit;
  text-decoration: none;
}
.likes__meta {
  display: flex;
  min-width: 0;
  max-width: 100%;
  flex-direction: column;
  gap: var(--space-4);
}
.likes__name {
  overflow: hidden;
  color: var(--color-text-primary);
  font-size: var(--font-size-subtitle);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-subtitle);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.likes__sub {
  overflow: hidden;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.likes__accept {
  margin-top: auto;
}
.likes__more {
  align-self: center;
}
</style>
