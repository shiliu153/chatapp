<script setup lang="ts">
/**
 * 动态详情(W-5.3 page spec §2 / §3.3 / §5):列表与详情是**同级路由**,
 * 详情在内容区换路由、侧栏仍高亮「回声」。
 *
 * Ember 口径:卡片容器用 `.ember-card`(同一个 `surface.card` + `radius.lg` + `elev.1`
 * + 内边距 20);错误态换 `EmberEmpty` + `square_error` 插画。**404 仍是纯文案、不给重试**
 * ——「动态不存在或不可见」时重试没有意义(沿用原 `fatal` 语义)。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { parseApiError } from '@/api/error'
import * as feedApi from '@/api/feed'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import { PhCaretLeft } from '@phosphor-icons/vue'
import ReportDialog from '@/features/moderation/ReportDialog.vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import { useFeedStore } from '@/stores/feed'
import { useSessionStore } from '@/stores/session'
import type { Comment, Post, ReportType } from '@/api/types'
import CommentList from './CommentList.vue'
import PostCard from './PostCard.vue'

/** 详情加载失败用 `square_error`(与列表页同一张图,同一套明暗) */
const FAILED_ART = {
  light: '/illustrations/square_error_light.png',
  dark: '/illustrations/square_error_dark.png',
}

const props = defineProps<{ id: string }>()

const router = useRouter()
const scrolled = usePageScrolled()
const session = useSessionStore()
const feed = useFeedStore()

const post = ref<Post | null>(null)
const comments = ref<Comment[]>([])
/** 顶层评论总数(接口 count 只数顶层,不含楼中楼回复);只给「加载更多评论」判断还有没有下一页 */
const commentsTotal = ref(0)
const error = ref('')
/** 404 = 不可见,给「重试」没有意义 */
const fatal = ref(false)
/** 删除 / 举报的结果回执(删除失败也落这里,不把整页打成加载失败态) */
const notice = ref('')
const reportTarget = ref<Post | null>(null)
const reportError = ref('')
const reportPending = ref(false)

/** 删除 / 举报按归属二选一(与 App 的 PostCard 口径一致) */
const mine = computed(
  () => post.value !== null && post.value.author.user_id === session.userId,
)

/** 二级页返回:直接打开链接时没有上一页,退回回声 */
function goBack(): void {
  if (window.history.length > 1) void router.back()
  else void router.push({ name: 'square' })
}

function openReport(): void {
  reportError.value = ''
  reportTarget.value = post.value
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

/** 详情页删自己的动态:走 feed store(顺带从广场缓存列表里移除),成功后回回声 */
async function onDelete(): Promise<void> {
  const target = post.value
  if (!target) return
  notice.value = ''
  try {
    await feed.removePost(target.id)
    await router.replace({ name: 'square' })
  } catch (e) {
    notice.value = parseApiError(e).message
  }
}

async function load() {
  error.value = ''
  fatal.value = false
  try {
    const postId = Number(props.id)
    post.value = await feedApi.fetchPost(postId)
    const page = await feedApi.fetchComments(postId)
    comments.value = page.results
    commentsTotal.value = page.count
  } catch (e) {
    const apiError = parseApiError(e)
    error.value = apiError.message
    fatal.value = apiError.status === 404
  }
}

onMounted(load)

function onCommentAdded(comment: Comment) {
  comments.value = [comment, ...comments.value]
  if (post.value) post.value.comment_count += 1
  if (comment.parent_id === null) commentsTotal.value += 1
}

function onCommentDeleted(comment: Comment) {
  if (comment.parent_id === null) {
    comments.value = comments.value.filter((item) => item.id !== comment.id)
    commentsTotal.value = Math.max(0, commentsTotal.value - 1)
  } else {
    comments.value = comments.value.map((item) =>
      item.id === comment.parent_id
        ? {
            ...item,
            replies: item.replies.filter((reply) => reply.id !== comment.id),
            reply_count: Math.max(0, item.reply_count - 1),
          }
        : item,
    )
  }
  if (post.value) {
    const removed = comment.parent_id === null ? 1 + comment.reply_count : 1
    post.value.comment_count = Math.max(0, post.value.comment_count - removed)
  }
}

/**
 * 详情页只有一个 Post 对象(没有列表 store),收藏在这里就地乐观翻转。
 *
 * 收藏接口恒 204(feed.md §5.17/§5.18),失败时把 `is_favorited` 翻回去,
 * 与列表页 `toggleFavoriteIn` 的语义保持一致。
 */
async function onFavorite() {
  const target = post.value
  if (!target) return
  const before = target.is_favorited
  target.is_favorited = !before
  try {
    if (before) await feedApi.unfavoritePost(target.id)
    else await feedApi.favoritePost(target.id)
  } catch {
    target.is_favorited = before
  }
}
</script>

<template>
  <section class="post-detail">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <button
        type="button"
        class="ember-page-header__back"
        aria-label="返回"
        @click="goBack"
      >
        <PhCaretLeft :size="22" aria-hidden="true" />
      </button>
      <h1 class="ember-page-header__title">动态详情</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="post-detail__body">
      <p v-if="notice" class="post-detail__notice">{{ notice }}</p>

      <!-- PostCard 自带卡容器(`.ember-card`),这里不再套一层,否则成为双卡 -->
      <PostCard
        v-if="post"
        :post="post"
        :mine="mine"
        @like="feedApi.likePost(post.id)"
        @favorite="onFavorite"
        @delete="onDelete"
        @report="openReport"
      />

      <p v-if="error && fatal" class="post-detail__fatal">{{ error }}</p>
      <EmberEmpty
        v-else-if="error"
        class="post-detail__failed"
        :illustration="FAILED_ART"
        :title="error"
      >
        <EmberButton class="post-detail__retry" variant="primary" @click="load">重试</EmberButton>
      </EmberEmpty>

      <div v-if="post" class="post-detail__card ember-card">
        <CommentList
          :post-id="Number(props.id)"
          :comments="comments"
          :count="post.comment_count"
          :total="commentsTotal"
          @added="onCommentAdded"
          @deleted="onCommentDeleted"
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
.post-detail {
  display: flex;
  flex-direction: column;
  min-height: 100%;
  background-color: var(--color-surface-page);
}
.post-detail__body {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: var(--space-16);
  width: clamp(560px, 56%, 760px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-16) var(--space-20); /* 页面水平内边距 20(spec §5.2) */
}
.post-detail__notice {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.post-detail__fatal {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
  text-align: center;
}
.post-detail__failed {
  margin-block: auto;
}
</style>
