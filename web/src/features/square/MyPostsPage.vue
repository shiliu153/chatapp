<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { parseApiError } from '@/api/error'
import * as feedApi from '@/api/feed'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import IconCaretLeft from '@/components/icons/IconCaretLeft.vue'
import ReportDialog from '@/features/moderation/ReportDialog.vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import type { Post, ReportType } from '@/api/types'
import { useFeedStore } from '@/stores/feed'
import PostCard from './PostCard.vue'

/**
 * 我的动态(W-5.6b page spec §3.2):**二级页 shell** + 复用 W-5.3 的 `PostCard`。
 *
 * Ember 口径:顶栏 `.ember-page-header`;卡片 = `PostCard`;空态 / 错误态 = `EmberEmpty`。
 *
 * **删除确认交给卡片自己**(`PostCard` 的 Dialog,spec §9.3):本页不再传
 * `:confirm-delete="false"`、也不再 `window.confirm` —— 二次确认只有一处实现,
 * 取消什么都不发生,确认后才派发 `delete`。
 *
 * **业务逻辑零改动**:store(`feed` 的 `mine` 流)、举报与删除失败的后端文案照旧展示。
 */
const store = useFeedStore()
const scrolled = usePageScrolled()
const notice = ref('')
const reportTarget = ref<Post | null>(null)
const reportError = ref('')
/** 举报请求在飞:交给弹层把「提交举报」换成转圈并禁用 */
const reportPending = ref(false)

const showEmpty = computed(() => !store.loading && !store.error && store.items.length === 0)

/** 空态 / 错误态插画:与回声页同一对(我的动态就是回声的子集,不新增导出物) */
const EMPTY_ART = {
  light: '/illustrations/square_empty_light.png',
  dark: '/illustrations/square_empty_dark.png',
}
const FAILED_ART = {
  light: '/illustrations/square_error_light.png',
  dark: '/illustrations/square_error_dark.png',
}

onMounted(() => {
  store.loadMine(true).catch(() => {})
})

async function onDelete(post: Post) {
  notice.value = ''
  try {
    await store.removePost(post.id)
  } catch (e) {
    notice.value = parseApiError(e).message
  }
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
</script>

<template>
  <section class="my-posts">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <RouterLink class="ember-page-header__back" :to="{ name: 'settings' }" aria-label="返回">
        <IconCaretLeft :size="22" />
      </RouterLink>
      <h1 class="ember-page-header__title">我的动态</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="my-posts__body">
      <p v-if="notice" class="my-posts__notice">{{ notice }}</p>

      <EmberEmpty
        v-if="showEmpty"
        :illustration="EMPTY_ART"
        title="还没发过动态"
        description="去回声发一条吧"
      />
      <EmberEmpty
        v-else-if="store.error"
        :illustration="FAILED_ART"
        :title="store.error"
      >
        <EmberButton
          class="my-posts__retry"
          variant="primary"
          @click="store.loadMine(true)"
        >
          重试
        </EmberButton>
      </EmberEmpty>

      <div v-else class="my-posts__grid">
        <PostCard
          v-for="item in store.items"
          :key="item.id"
          :post="item"
          mine
          @like="store.toggleLike(item)"
          @favorite="store.toggleFavorite(item)"
          @delete="onDelete(item)"
          @report="openReport(item)"
        />
      </div>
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
.my-posts__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
  width: clamp(520px, 56%, 760px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-20);
}
.my-posts__notice {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.my-posts__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 360px), 1fr));
  justify-content: center;
  gap: var(--space-16);
}
</style>
