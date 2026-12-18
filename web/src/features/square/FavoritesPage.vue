<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { parseApiError } from '@/api/error'
import * as feedApi from '@/api/feed'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import { PhCaretLeft } from '@phosphor-icons/vue'
import ReportDialog from '@/features/moderation/ReportDialog.vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import type { Post, ReportType } from '@/api/types'
import { useFavoritesStore } from '@/stores/feed'
import { useSessionStore } from '@/stores/session'
import PostCard from './PostCard.vue'

/**
 * 我的收藏(W-5.6b page spec §3.2):**二级页 shell** + 复用 W-5.3 的 `PostCard`。
 *
 * Ember 口径:顶栏 `.ember-page-header`;卡片 = `PostCard`(它自己就是 `.ember-card`);
 * 空态 / 错误态 = `EmberEmpty`;加载 = `.ember-skeleton`。
 *
 * **业务逻辑零改动**:store(`favorites`)、游标分页、藏品在页内「取消收藏后仍留在列表」
 * 的语义(可再点回来)一行未改。举报失败改成**落在 Dialog 内**(`reportError`),
 * 而不是关掉弹层再在页面顶上飘一句 —— 失败时填写的内容不该被一起清掉。
 */
const store = useFavoritesStore()
const session = useSessionStore()
const scrolled = usePageScrolled()
const notice = ref('')
const reportTarget = ref<Post | null>(null)
const reportError = ref('')
/** 举报请求在飞:交给弹层把「提交举报」换成转圈并禁用 */
const reportPending = ref(false)

const showEmpty = computed(() => !store.loading && !store.error && store.items.length === 0)

/** 空态 / 错误态插画:与回声页同一对(收藏是回声的内容之一,不新增导出物) */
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
  store.load(true)
}

function loadMore(): void {
  store.load()
}

function openReport(post: Post): void {
  reportError.value = ''
  reportTarget.value = post
}

async function onReport(type: ReportType, detail: string) {
  const target = reportTarget.value
  if (!target) return
  reportPending.value = true
  try {
    await feedApi.reportPost(target.id, type, detail)
    reportTarget.value = null
    reportError.value = ''
    notice.value = '已收到举报,我们会尽快核实'
  } catch (e) {
    // 失败留在弹层里:理由与补充说明都还在,改完能直接再提交
    reportError.value = parseApiError(e).message
  } finally {
    reportPending.value = false
  }
}

/** 收藏里自己的动态也能删(PostCard 的删除确认后派发 delete):删成功即从列表移除 */
async function onDelete(post: Post): Promise<void> {
  notice.value = ''
  try {
    await store.removePost(post.id)
  } catch (e) {
    notice.value = parseApiError(e).message
  }
}
</script>

<template>
  <section class="favorites">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <RouterLink class="ember-page-header__back" :to="{ name: 'settings' }" aria-label="返回">
        <PhCaretLeft :size="22" aria-hidden="true" />
      </RouterLink>
      <h1 class="ember-page-header__title">我的收藏</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="favorites__body">
      <p class="favorites__hint">收藏是私密的书签:作者收不到通知,也不会出现在聊天里。</p>
      <p v-if="notice" class="favorites__notice">{{ notice }}</p>

      <div
        v-if="store.loading && store.items.length === 0"
        class="favorites__grid"
        aria-hidden="true"
      >
        <div v-for="n in 4" :key="n" class="favorites__skeleton ember-skeleton" />
      </div>

      <EmberEmpty
        v-else-if="store.error && store.items.length === 0"
        :illustration="FAILED_ART"
        :title="store.error"
      >
        <EmberButton class="favorites__retry" variant="primary" @click="reload">重试</EmberButton>
      </EmberEmpty>

      <EmberEmpty
        v-else-if="showEmpty"
        :illustration="EMPTY_ART"
        title="还没有收藏"
        description="在回声看到想留着的动态,点右下角的书签就收进来了"
      />

      <div v-else class="favorites__grid">
        <PostCard
          v-for="item in store.items"
          :key="item.id"
          :post="item"
          :mine="item.author.user_id === session.userId"
          @like="store.toggleLike(item)"
          @favorite="store.toggleFavorite(item)"
          @delete="onDelete(item)"
          @report="openReport(item)"
        />
      </div>

      <EmberButton
        v-if="store.hasMore"
        class="favorites__more"
        variant="text"
        block
        :loading="store.loadingMore"
        @click="loadMore"
      >
        加载更多
      </EmberButton>
    </div>

    <ReportDialog
      :open="reportTarget !== null"
      target="post"
      :error="reportError"
      :submitting="reportPending"
      @close="reportTarget = null"
      @submitted="onReport"
    />
  </section>
</template>

<style scoped>
/* 二级页内容区:水平内边距 20(spec §9.4) */
.favorites__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
  width: clamp(520px, 56%, 760px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-20);
}
.favorites__hint {
  margin: 0;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.favorites__notice {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.favorites__grid {
  /* 瀑布流:卡片高度随内容,列内自然流排(同 SquarePage 口径) */
  column-width: 360px;
  column-gap: var(--space-16);
}
.favorites__grid > * {
  break-inside: avoid;
  margin-bottom: var(--space-16);
}
.favorites__skeleton {
  height: 280px;
}
</style>
