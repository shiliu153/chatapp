<script setup lang="ts">
/**
 * 「回声」(原「广场」)列表页 —— 一级页面,渲染在侧栏壳里(W-5.0)。
 *
 * Ember 口径(W-5.3 page spec §2 / §3.3 / §5):标题改**「回声」**(与侧栏一级入口同名,
 * 一屏不能两个名字,§9.1);推荐 / 关注换 `EmberSegmented`;发帖 = 主按钮;
 * 加载 = 卡面形骨架;空态 / 错误态 = `EmberEmpty` + unDraw 插画(明暗各一份)。
 *
 * **业务逻辑零改动**:两个 store(`feed` / `following`)、分页游标、点赞与收藏的乐观翻转
 * 一行未改;关注流「首次进入才拉」的语义也原样保留。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { parseApiError } from '@/api/error'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import EmberSegmented from '@/components/ember/EmberSegmented.vue'
import ReportDialog from '@/features/moderation/ReportDialog.vue'
import type { Post, ReportType } from '@/api/types'
import { useSessionStore } from '@/stores/session'
import { useFeedStore, useFollowingFeedStore } from '@/stores/feed'
import PostCard from './PostCard.vue'
import * as feedApi from '@/api/feed'

/** 空态用 `square_empty`,错误态用 `square_error`(与 App 侧同一批 unDraw 导出物) */
const EMPTY_ART = {
  light: '/illustrations/square_empty_light.png',
  dark: '/illustrations/square_empty_dark.png',
}
const FAILED_ART = {
  light: '/illustrations/square_error_light.png',
  dark: '/illustrations/square_error_dark.png',
}

const feed = useFeedStore()
const following = useFollowingFeedStore()
const session = useSessionStore()
const router = useRouter()

type Tab = 'recommend' | 'following'
/** 当前 tab:默认「推荐」,与批次 I 之前的行为一致 */
const tab = ref<Tab>('recommend')

/** 两段式切换的选项(顺序 = 视觉顺序,§8.4「Tab 顺序跟随视觉顺序」) */
const TABS = [
  { value: 'recommend', label: '推荐' },
  { value: 'following', label: '关注' },
] as const

/** 当前 tab 的数据源(两个 store 形状一致,模板只认这一份) */
const current = computed(() => (tab.value === 'recommend' ? feed : following))

const showEmpty = computed(
  () => !current.value.loading && !current.value.error && current.value.items.length === 0,
)

function switchTab(next: Tab): void {
  if (tab.value === next) return
  tab.value = next
  // 关注流首次进入才拉;之后切回来复用已加载的列表(下拉/加载更多仍可刷新)
  if (next === 'following' && following.items.length === 0 && !following.loading) {
    following.load().catch(() => {})
  }
}

/** 空态的「发动态」:与右上角同一个去处(发帖是独立页面,§2) */
function goCompose(): void {
  router.push({ name: 'post-compose' })
}

/** 举报弹窗:与 FavoritesPage 同一套(state + 失败文案留在弹层内) */
const notice = ref('')
const reportTarget = ref<Post | null>(null)
const reportError = ref('')
const reportPending = ref(false)

function openReport(post: Post): void {
  reportError.value = ''
  reportTarget.value = post
}

async function onReport(type: ReportType, detail: string): Promise<void> {
  const target = reportTarget.value
  if (!target) return
  reportPending.value = true
  try {
    await feedApi.reportPost(target.id, type, detail)
    reportTarget.value = null
    reportError.value = ''
    notice.value = '已收到举报,我们会尽快核实'
  } catch (e) {
    reportError.value = parseApiError(e).message
  } finally {
    reportPending.value = false
  }
}

onMounted(() => {
  // 每次进入回声都重新拉第一页(`reset=true`):`feed` 是全局 store,离开页面后
  // items 与游标还在;沿用追加语义(`load()`)会把同一页再拼一遍,同一条动态就显示两次。
  feed.load(true).catch(() => {})
})
</script>

<template>
  <section class="square">
    <header class="square__head">
      <h1 class="square__title">回声</h1>
      <EmberButton
        class="square__compose"
        variant="primary"
        size="md"
        @click="goCompose"
      >
        发动态
      </EmberButton>
    </header>

    <!-- 不用 v-model:切 tab 还要按需拉关注流,所以走显式的 update 事件 -->
    <EmberSegmented
      class="square__tabs"
      label="动态流"
      :options="TABS"
      :model-value="tab"
      @update:model-value="switchTab"
    />

    <p v-if="notice" class="square__notice">{{ notice }}</p>

    <!-- 加载中:卡面形骨架(radius.lg + surface.sunken,透明度 .5↔1、1.2s),形状按动态卡 -->
    <div v-if="current.loading" class="square__grid" aria-hidden="true">
      <div v-for="n in 4" :key="n" class="square__skeleton ember-skeleton" />
    </div>

    <EmberEmpty
      v-else-if="current.error && current.items.length === 0"
      class="square__empty"
      :illustration="FAILED_ART"
      :title="current.error"
    >
      <EmberButton class="square__retry" variant="primary" @click="current.load(true)">
        重试
      </EmberButton>
    </EmberEmpty>

    <EmberEmpty
      v-else-if="showEmpty"
      class="square__empty"
      :illustration="EMPTY_ART"
      :title="tab === 'following' ? '还没有关注的人' : '回声还很安静'"
      :description="
        tab === 'following' ? '去「推荐」看看,关注感兴趣的人' : '发第一条动态,让大家认识你'
      "
    >
      <EmberButton
        v-if="tab === 'following'"
        class="square__to-recommend"
        variant="primary"
        @click="switchTab('recommend')"
      >
        去推荐看看
      </EmberButton>
      <EmberButton
        v-else
        class="square__compose-empty"
        variant="primary"
        @click="goCompose"
      >
        发动态
      </EmberButton>
    </EmberEmpty>

    <div v-else class="square__grid">
      <PostCard
        v-for="item in current.items"
        :key="item.id"
        :post="item"
        :mine="item.author.user_id === session.userId"
        @like="current.toggleLike(item)"
        @favorite="current.toggleFavorite(item)"
        @delete="current.removePost(item.id)"
        @report="openReport(item)"
      />
    </div>

    <div v-if="current.hasMore" class="square__footer">
      <EmberButton
        class="square__more"
        variant="secondary"
        :loading="current.loadingMore"
        @click="current.load()"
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
.square {
  display: flex;
  flex-direction: column;
  gap: var(--space-24); /* 区块间距 24(spec §5.2) */
  padding: var(--space-16) var(--space-20); /* 页面水平内边距 20(spec §5.2) */
}
.square__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-12);
}
/* 页面标题:`text-title` 24 Fraunces `text.primary`(spec §3.3 / §4.2) */
.square__title {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.square__grid {
  /* 瀑布流:列数随宽度自适应(单列宽 360),卡片高度随内容多少;按列自然堆叠,不留行内空白 */
  column-width: 360px;
  column-gap: var(--space-16);
}
/* 多列布局里卡片不能跨列折断;列间距用 margin-bottom 补(column-gap 只管横向) */
.square__grid > * {
  break-inside: avoid;
  margin-bottom: var(--space-16);
}
/* 骨架:形状按动态卡(圆角与表面色差取自卡片口径),呼吸由 .ember-skeleton 提供 */
.square__skeleton {
  height: 280px;
  border-radius: var(--radius-lg);
  background-color: var(--color-surface-sunken);
}
.square__empty {
  margin-block: auto;
}
.square__footer {
  display: flex;
  justify-content: center;
}
.square__notice {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
</style>
