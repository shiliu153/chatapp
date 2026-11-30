<script setup lang="ts">
/**
 * 动态详情(W-5.3 page spec §2 / §3.3 / §5):列表与详情是**同级路由**,
 * 详情在内容区换路由、侧栏仍高亮「回声」。
 *
 * Ember 口径:`AppCard` 换成 `.ember-card`(同一个 `surface.card` + `radius.lg` + `elev.1`
 * + 内边距 20);错误态换 `EmberEmpty` + `square_error` 插画。**404 仍是纯文案、不给重试**
 * ——「动态不存在或不可见」时重试没有意义(沿用原 `fatal` 语义)。
 */
import { onMounted, ref } from 'vue'
import { parseApiError } from '@/api/error'
import * as feedApi from '@/api/feed'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import type { Comment, Post } from '@/api/types'
import CommentList from './CommentList.vue'
import PostCard from './PostCard.vue'

/** 详情加载失败用 `square_error`(与列表页同一张图,同一套明暗) */
const FAILED_ART = {
  light: '/illustrations/square_error_light.png',
  dark: '/illustrations/square_error_dark.png',
}

const props = defineProps<{ id: string }>()

const post = ref<Post | null>(null)
const comments = ref<Comment[]>([])
const error = ref('')
/** 404 = 不可见,给「重试」没有意义 */
const fatal = ref(false)

async function load() {
  error.value = ''
  fatal.value = false
  try {
    const postId = Number(props.id)
    post.value = await feedApi.fetchPost(postId)
    const page = await feedApi.fetchComments(postId)
    comments.value = page.results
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
}

function onCommentDeleted(comment: Comment) {
  if (comment.parent_id === null) {
    comments.value = comments.value.filter((item) => item.id !== comment.id)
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
    <!-- PostCard 自带卡容器(`.ember-card`),这里不再套一层,否则成为双卡 -->
    <PostCard
      v-if="post"
      :post="post"
      @like="feedApi.likePost(post.id)"
      @favorite="onFavorite"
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
        @added="onCommentAdded"
        @deleted="onCommentDeleted"
      />
    </div>
  </section>
</template>

<style scoped>
.post-detail {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
  width: clamp(560px, 56%, 760px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-16) var(--space-20); /* 页面水平内边距 20(spec §5.2) */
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
