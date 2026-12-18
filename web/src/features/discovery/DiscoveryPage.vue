<script setup lang="ts">
/**
 * 「遇见」(发现)页 —— 一级页面,渲染在侧栏壳里(W-5.0)。
 *
 * Ember 口径(W-5.2 page spec §3.5 / §5):筛选入口 = `EmberChip` + `funnel`;
 * 加载 = 卡面形骨架;空态 / 错误态 = `EmberEmpty` + unDraw 插画(明暗各一份);
 * 区块间距 24、页面水平内边距 20(spec §5.2)。
 *
 * 空态仅列出本次临时筛选。恢复偏好复用筛选面板的重置操作。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberChip from '@/components/ember/EmberChip.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import { PhFunnel } from '@phosphor-icons/vue'
import EmberToast from '@/components/ember/EmberToast.vue'
import { useToast } from '@/composables/useToast'
import type { DiscoveryFilters, Preference } from '@/api/types'
import { useDiscoveryStore } from '@/stores/discovery'
import { usePresenceStore } from '@/stores/presence'
import { useProfileStore } from '@/stores/profile'
import BotCard from './BotCard.vue'
import DailyStrip from './DailyStrip.vue'
import DiscoveryFilterPanel from './DiscoveryFilterPanel.vue'
import LikesEntry from './LikesEntry.vue'
import MatchesList from './MatchesList.vue'
import MatchMoment from './MatchMoment.vue'
import SwipeDeck from './SwipeDeck.vue'
import UndoButton from './UndoButton.vue'
import VisitsEntry from './VisitsEntry.vue'

/**
 * 偏好还没拉回来时的占位默认值:与后端 `Preference` 的默认一致(不限性别 / 18–99 / 不限城市)。
 * 守卫进发现页前一般已经 `GET /users/me` 过,这里只是兜底,不会把默认值当成用户偏好写回去。
 */
const DEFAULT_PREFERENCE: Preference = { target_gender: null, age_min: 18, age_max: 99, city: '' }

/** 空态 / 错误态的插画:与 App 侧同一批 unDraw 导出物(`public/illustrations/`) */
const EMPTY_ART = {
  light: '/illustrations/discovery_empty_light.png',
  dark: '/illustrations/discovery_empty_dark.png',
}
const FAILED_ART = {
  light: '/illustrations/discovery_load_failed_light.png',
  dark: '/illustrations/discovery_load_failed_dark.png',
}

const store = useDiscoveryStore()
const presence = usePresenceStore()
const profileStore = useProfileStore()
const router = useRouter()
/** 撤销/划卡的结果提示(「已撤销」),2 秒后自动消失 */
const toast = useToast(2000)

/** 筛选面板开关:面板用 `v-if` 挂载,每次打开都按「当前筛选 → 偏好」重新取默认值 */
const filterOpen = ref(false)
const filterPreference = computed<Preference>(
  () => profileStore.profile?.preference ?? DEFAULT_PREFERENCE,
)

const showEmpty = computed(() => !store.loading && !store.error && store.exhausted)
const filterSummary = computed(() => {
  const { age_min, age_max, city, tag_ids } = store.filters
  const parts: string[] = []
  if (age_min !== undefined || age_max !== undefined) {
    const pref = filterPreference.value
    parts.push(`${age_min ?? pref.age_min}–${age_max ?? pref.age_max} 岁`)
  }
  if (city?.trim()) parts.push(city.trim())
  if (tag_ids?.length) {
    const names = profileStore.tags.filter((tag) => tag_ids.includes(tag.id)).map((tag) => tag.name)
    parts.push(names.length === tag_ids.length ? names.join(' 或 ') : `${tag_ids.length} 个兴趣标签`)
  }
  return parts.join(' · ')
})
const currentOnline = computed(() => {
  const id = store.current?.user_id
  return id ? presence.isOnline(id) : false
})

/** 我自己的标签 id(功能 03):候选卡据此标出共同兴趣,不做额外请求 */
const myTagIds = computed(() => (profileStore.profile?.tags ?? []).map((tag) => tag.id))

// 只关心当前这张卡:在线状态每 45 秒由 presence store 自己刷新
watch(
  () => store.current?.user_id,
  (id) => {
    if (id) presence.track('candidates', [id])
  },
  { immediate: true },
)

onMounted(() => {
  store.loadCandidates()
  // 额度只在挂载时对一次账:之后成功 like 本地递减、撤销退回,不必每滑一次多打一个请求
  store.loadQuota()
  // 今日精选每天固定一批(discovery.md §3.11);失败就整块不渲染,不当错误抛给用户
  store.loadDaily()
  // 筛选面板的默认值来自偏好;正常由路由守卫拉过,兜底再拉一次
  if (!profileStore.profile) profileStore.load().catch(() => {})
})

/** 应用筛选:面板已经把「没改过的字段」减掉了,这里只负责换筛选态并重拉候选池 */
async function onApplyFilters(next: DiscoveryFilters) {
  filterOpen.value = false
  await store.applyFilters(next)
}

/** 重置 = 回到完全按偏好(请求里不带任何筛选参数) */
async function onResetFilters() {
  filterOpen.value = false
  await store.resetFilters()
}

async function onDecide(action: 'like' | 'pass') {
  await store.decide(action)
}

/** 撤销:成功由 store 把卡放回卡堆,这里只负责提示「已撤销」 */
async function onUndo() {
  if (await store.undo()) toast.show('已撤销')
}

/** 「去聊天」:先关掉情感时刻再跳,避免残留遮罩 */
function onChat() {
  const target = store.matched
  store.dismissMatched()
  if (target) router.push({ name: 'chat', params: { peerId: `u${target.user_id}` } })
}
</script>

<template>
  <section class="discovery">
    <!-- 感情 bot 卡片(P2 / T14):独立一整行,放在「喜欢我的人 / 谁看过我」**之上**。
         不进滑卡 deck(bot 不是候选,tap 才是绑定;page spec 2026-12-06 §2) -->
    <BotCard />

    <div class="discovery__entries">
      <LikesEntry />
      <VisitsEntry />
    </div>
    <MatchesList />

    <div class="discovery__toolbar">
      <EmberChip
        class="discovery__filter"
        :class="{ 'discovery__filter--active': store.filtersActive }"
        :selected="store.filtersActive"
        :label="store.filtersActive ? '筛选,已生效' : '筛选'"
        @click="filterOpen = true"
      >
        <PhFunnel :size="16" aria-hidden="true" />
        筛选
      </EmberChip>
      <p v-if="store.quotaVisible" class="discovery__quota">{{ store.quotaText }}</p>
    </div>

    <DailyStrip />

    <div v-if="store.undoVisible" class="discovery__status">
      <UndoButton
        :seconds-left="store.undoSecondsLeft"
        :progress="store.undoProgress"
        :busy="store.undoing"
        @undo="onUndo"
      />
    </div>

    <p v-if="store.error && store.candidates.length > 0" class="discovery__error">{{ store.error }}</p>

    <!-- 加载中:卡面形骨架(radius.xl + surface.sunken,透明度 .5↔1、1.2s),不遮住顶部入口与筛选行 -->
    <div v-if="store.loading" class="discovery__skeleton ember-skeleton" aria-hidden="true" />

    <EmberEmpty
      v-else-if="store.error && store.candidates.length === 0"
      class="discovery__empty"
      :illustration="FAILED_ART"
      :title="store.error"
    >
      <EmberButton class="discovery__retry" variant="primary" @click="store.loadCandidates()">
        重试
      </EmberButton>
    </EmberEmpty>

    <EmberEmpty
      v-else-if="showEmpty"
      class="discovery__empty"
      :illustration="EMPTY_ART"
      :title="store.filtersActive ? '这个范围里暂时没人' : '附近的卡都滑完了'"
      :description="
        store.filtersActive ? `本次筛选 · ${filterSummary}` : '过一会儿再来看看，或者去回声逛逛'
      "
    >
      <div class="discovery__options">
        <template v-if="store.filtersActive">
          <EmberButton class="discovery__adjust" @click="filterOpen = true">调整筛选</EmberButton>
          <EmberButton class="discovery__reset" variant="secondary" @click="onResetFilters">
            恢复我的偏好
          </EmberButton>
        </template>
        <template v-else>
          <EmberButton class="discovery__refresh" @click="store.loadCandidates()">刷新</EmberButton>
          <EmberButton variant="secondary" @click="router.push({ name: 'square' })">
            去回声看看
          </EmberButton>
        </template>
      </div>
    </EmberEmpty>

    <SwipeDeck
      v-else
      :candidate="store.current"
      :submitting="store.submitting"
      :like-disabled="store.likeBlocked"
      :online="currentOnline"
      :my-tag-ids="myTagIds"
      @decide="onDecide"
    />

    <DiscoveryFilterPanel
      v-if="filterOpen"
      :preference="filterPreference"
      :initial="store.filters"
      @close="filterOpen = false"
      @apply="onApplyFilters"
      @reset="onResetFilters"
    />

    <MatchMoment
      v-if="store.matched"
      :candidate="store.matched"
      :shared-tags="store.matchedSharedTags"
      :my-city="profileStore.profile?.city ?? ''"
      @close="store.dismissMatched()"
      @chat="onChat"
    />

    <EmberToast :text="toast.text.value" />
  </section>
</template>

<style scoped>
.discovery {
  display: flex;
  flex-direction: column;
  gap: var(--space-24); /* 区块间距 24(spec §5.2) */
  height: 100%;
  min-height: 0;
  padding: var(--space-16) var(--space-20); /* 页面水平内边距 20(spec §5.2) */
}
.discovery__entries {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-8);
}
.discovery__toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-12);
}
.discovery__quota {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.discovery__status {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-12);
  min-height: 48px;
}
.discovery__error {
  margin: 0;
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
/* 卡面形骨架:尺寸与滑卡台一致(宽高比 3:4),底板是 surface.sunken(呼吸由 .ember-skeleton 提供) */
.discovery__skeleton {
  flex: 1;
  min-height: 0;
  aspect-ratio: 3 / 4;
  max-width: 100%;
  margin-inline: auto;
  width: 100%;
  border-radius: var(--radius-xl);
  background-color: var(--color-surface-sunken);
}
.discovery__empty {
  margin-block: auto;
  overflow-wrap: anywhere;
}
.discovery__options {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: var(--space-12);
}
</style>
