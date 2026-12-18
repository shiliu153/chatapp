<script setup lang="ts">
import { computed, onMounted } from 'vue'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import { PhCaretLeft } from '@phosphor-icons/vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import { usePostLikesStore } from '@/stores/feed'

/**
 * 点赞列表(W-5.6b page spec §3.2):**二级页 shell** + 一行一个点赞者。
 *
 * Ember 口径:顶栏 `.ember-page-header`(返回动态详情);行 = `EmberAvatar` 40 +
 * 昵称 `body` + 时间 `caption` `text.tertiary`;空态 / 错误态 = `EmberEmpty`。
 *
 * **业务逻辑零改动**:store(`postLikes`)、游标分页、「count 是过滤后可见人数」的口径
 * (双向拉黑 / 重封禁不计)一行未改。
 */
const props = defineProps<{ id: string }>()

const store = usePostLikesStore()
const scrolled = usePageScrolled()
const postId = computed(() => Number(props.id))

const showEmpty = computed(() => !store.loading && !store.error && store.items.length === 0)

/** 空态 / 错误态插画:与回声页同一对(点赞列表是回声的子集,不新增导出物) */
const EMPTY_ART = {
  light: '/illustrations/square_empty_light.png',
  dark: '/illustrations/square_empty_dark.png',
}
const FAILED_ART = {
  light: '/illustrations/square_error_light.png',
  dark: '/illustrations/square_error_dark.png',
}

onMounted(reload)

function reload(): void {
  store.load(postId.value, true)
}

function loadMore(): void {
  store.loadMore()
}

/** 相对时间:刚刚 / x 分钟前 / x 小时前 / x 天前(与「喜欢我的人」页同口径)。 */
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
  <section class="post-likes">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <RouterLink
        class="ember-page-header__back"
        :to="{ name: 'post-detail', params: { id: props.id } }"
        aria-label="返回"
      >
        <PhCaretLeft :size="22" aria-hidden="true" />
      </RouterLink>
      <h1 class="ember-page-header__title">点赞的人</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="post-likes__body">
      <!-- count 是**过滤后**的可见人数(双向拉黑 / 重封禁账号不计),不保证等于卡片上的赞数 -->
      <p v-if="!store.loading && !store.error" class="post-likes__count">
        共 {{ store.count }} 人点赞
      </p>

      <div
        v-if="store.loading && store.items.length === 0"
        class="post-likes__list"
        aria-hidden="true"
      >
        <div v-for="i in 3" :key="i" class="post-likes__skeleton ember-skeleton" />
      </div>

      <EmberEmpty
        v-else-if="store.error && store.items.length === 0"
        :illustration="FAILED_ART"
        :title="store.error"
      >
        <EmberButton class="post-likes__retry" variant="primary" @click="reload">
          重试
        </EmberButton>
      </EmberEmpty>

      <EmberEmpty
        v-else-if="showEmpty"
        :illustration="EMPTY_ART"
        title="还没有人点赞"
        description="把这条动态分享出去,或者再等等"
      />

      <ul v-else class="post-likes__list">
        <li v-for="liker in store.items" :key="liker.user_id" class="post-likes__row ember-card">
          <RouterLink
            class="post-likes__person"
            :to="{ name: 'user-profile', params: { id: liker.user_id } }"
          >
            <EmberAvatar :src="liker.avatar_url" :name="liker.nickname" :size="40" />
            <span class="post-likes__meta">
              <span class="post-likes__name">
                {{ liker.nickname || `用户${liker.user_id}` }}
              </span>
              <span class="post-likes__time">{{ formatLikedAt(liker.liked_at) }}</span>
            </span>
          </RouterLink>
        </li>
      </ul>

      <EmberButton
        v-if="store.hasMore"
        class="post-likes__more"
        variant="text"
        block
        @click="loadMore"
      >
        加载更多
      </EmberButton>
    </div>
  </section>
</template>

<style scoped>
/* 二级页内容区:水平内边距 20(spec §9.4) */
.post-likes__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  width: clamp(480px, 52%, 720px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-20);
}
.post-likes__count {
  margin: 0;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.post-likes__list {
  display: flex;
  flex-direction: column;
  gap: var(--space-8);
  margin: 0;
  padding: 0;
  list-style: none;
}
.post-likes__skeleton {
  height: 64px;
}
.post-likes__row {
  display: flex;
  align-items: center;
  padding: var(--space-12) var(--space-16);
}
.post-likes__person {
  display: flex;
  flex: 1;
  align-items: center;
  gap: var(--space-12);
  min-width: 0;
  color: inherit;
  text-decoration: none;
}
.post-likes__meta {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
  min-width: 0;
}
.post-likes__name {
  overflow: hidden;
  color: var(--color-text-primary);
  font-size: var(--font-size-body);
  font-weight: var(--font-weight-medium);
  line-height: var(--font-line-height-body);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.post-likes__time {
  color: var(--color-text-tertiary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.post-likes__more {
  align-self: center;
}
</style>
