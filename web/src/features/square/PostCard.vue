<script setup lang="ts">
/**
 * 动态卡(W-5.3 page spec §3.3 / §4):回声列表与二级列表页共用的那一张卡。
 *
 * Ember 口径:
 * - 卡容器 = `.ember-card`(`surface.card` + `radius.lg` + `elev.1` + 内边距 20,深色改描边);
 * - 作者头像取 28/32/40/48/56/96 六档里的 **40**(原 36 不在档位内,§8.2);
 * - 点赞 / 评论 / 收藏走 Phosphor 图标(`heart` / `chat-circle` / `bookmark`,选中用 Fill),
 *   不再用 emoji —— emoji 的字形、颜色、基线都跟着系统字体跑,与 Ember 无关;
 * - 时间 `caption` 13 `text.tertiary`;「举报」= 文字按钮(§8.2)。
 *
 * 删除是**破坏性操作**,改成 Dialog 二次确认(§9.3):点「删除」只开弹层,
 * 取消什么都不发生,确认后才派发 `delete`。弹层用 `primevue/dialog`
 * (真焦点陷阱 + `aria-modal`)套 `.ember-dialog-panel`。
 */
import { computed, ref, useId } from 'vue'
import Dialog from 'primevue/dialog'
import type { DialogPassThroughOptions } from 'primevue/dialog'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import IconBookmark from '@/components/icons/IconBookmark.vue'
import IconBookmarkFill from '@/components/icons/IconBookmarkFill.vue'
import IconChatCircle from '@/components/icons/IconChatCircle.vue'
import IconHeart from '@/components/icons/IconHeart.vue'
import IconHeartFill from '@/components/icons/IconHeartFill.vue'
import type { Post } from '@/api/types'

const props = withDefaults(
  defineProps<{
    post: Post
    mine?: boolean
    /**
     * 点「删除」是否由卡片自己弹确认框。
     *
     * 默认为 true(回声列表与详情按 spec §9.3 走 Dialog);二级列表页
     * (`MyPostsPage` 等)还没迁到 Ember、自己已有 `window.confirm` 闸门,
     * 传 false 让它们保持「一次确认」,等 W-5.6 迁完再统一回来。
     */
    confirmDelete?: boolean
  }>(),
  { mine: false, confirmDelete: true },
)
const emit = defineEmits<{ like: []; favorite: []; delete: []; report: [] }>()

const imagesClass = computed(() => {
  const n = props.post.images.length
  if (n === 1) return 'post-card__images--1'
  if (n === 2) return 'post-card__images--2'
  return 'post-card__images--many'
})

/** 列表里只显示到分钟,避免每张卡都像秒表 */
const createdAtText = computed(() => {
  const date = new Date(props.post.created_at)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
})

/** 加载失败的图不显示破图,退成 `surface.sunken` 占位(§4「图片」行) */
const failedImages = ref<Record<number, boolean>>({})

function onImageError(index: number): void {
  failedImages.value = { ...failedImages.value, [index]: true }
}

/** 删除确认弹层:弹层的 `id` 决定 `aria-labelledby`,下面那个标题必须用同一个值拼 */
const dialogId = `post-card-delete-${useId()}`
const confirmOpen = ref(false)

const pt: DialogPassThroughOptions = {
  root: { class: 'ember-dialog-panel post-card__dialog', style: {} },
  mask: { class: 'ember-dialog-panel-mask' },
}

function askDelete(): void {
  // 调用方自己负责确认时,直接把意图抛上去(避免「卡片弹一次、页面再 confirm 一次」)
  if (!props.confirmDelete) {
    emit('delete')
    return
  }
  confirmOpen.value = true
}

function closeConfirm(): void {
  confirmOpen.value = false
}

/** 确认删除:关弹层后把意图抛给父级(真正删谁由 store 决定) */
function onConfirmDelete(): void {
  confirmOpen.value = false
  emit('delete')
}
</script>

<template>
  <article class="post-card ember-card">
    <header class="post-card__head">
      <RouterLink
        class="post-card__author"
        :to="{ name: 'user-profile', params: { id: props.post.author.user_id } }"
      >
        <EmberAvatar
          :src="props.post.author.avatar_url"
          :name="props.post.author.nickname"
          :size="40"
        />
        <span class="post-card__name">{{ props.post.author.nickname || '神秘人' }}</span>
      </RouterLink>
      <EmberButton
        v-if="props.mine"
        class="post-card__delete"
        variant="danger"
        size="md"
        @click="askDelete"
      >
        删除
      </EmberButton>
    </header>

    <RouterLink
      class="post-card__body"
      :to="{ name: 'post-detail', params: { id: props.post.id } }"
    >
      <p v-if="props.post.text" class="post-card__text">{{ props.post.text }}</p>
      <div v-if="props.post.images.length" class="post-card__images" :class="imagesClass">
        <template v-for="(url, i) in props.post.images" :key="i">
          <div v-if="failedImages[i]" class="post-card__image-fallback" aria-hidden="true" />
          <img
            v-else
            :src="url"
            alt=""
            class="post-card__image"
            @error="onImageError(i)"
          />
        </template>
      </div>
    </RouterLink>

    <footer class="post-card__foot">
      <!-- 图标管「点赞」,数字管「看谁点了赞」:两个命中区,0 赞时数字不可点 -->
      <span class="post-card__likes">
        <button
          type="button"
          class="post-card__like"
          :class="{ 'post-card__like--active': props.post.liked_by_me }"
          :aria-pressed="props.post.liked_by_me"
          aria-label="点赞"
          @click="emit('like')"
        >
          <IconHeartFill v-if="props.post.liked_by_me" :size="20" />
          <IconHeart v-else :size="20" />
        </button>
        <RouterLink
          v-if="props.post.like_count > 0"
          class="post-card__like-count"
          :to="{ name: 'post-likes', params: { id: props.post.id } }"
        >
          {{ props.post.like_count }}
        </RouterLink>
        <span v-else class="post-card__like-count post-card__like-count--zero">0</span>
      </span>

      <RouterLink
        class="post-card__comment"
        :to="{ name: 'post-detail', params: { id: props.post.id } }"
      >
        <IconChatCircle :size="20" />
        <span>{{ props.post.comment_count }}</span>
      </RouterLink>

      <button
        type="button"
        class="post-card__favorite"
        :class="{ 'post-card__favorite--active': props.post.is_favorited }"
        :aria-pressed="props.post.is_favorited"
        :aria-label="props.post.is_favorited ? '取消收藏' : '收藏'"
        @click="emit('favorite')"
      >
        <IconBookmarkFill v-if="props.post.is_favorited" :size="20" />
        <IconBookmark v-else :size="20" />
      </button>

      <span class="post-card__time">{{ createdAtText }}</span>

      <EmberButton class="post-card__report" variant="text" @click="emit('report')">
        举报
      </EmberButton>
    </footer>

    <Dialog
      :id="dialogId"
      v-model:visible="confirmOpen"
      :pt="pt"
      :modal="true"
      :show-header="false"
      :draggable="false"
      :close-on-escape="true"
      :dismissable-mask="true"
      append-to="self"
      unstyled
    >
      <h2 :id="`${dialogId}_header`" class="post-card__dialog-title">删除这条动态?</h2>
      <p class="post-card__dialog-body">删除后不可恢复,已收到的点赞与评论也会一起消失。</p>
      <div class="post-card__dialog-actions">
        <EmberButton
          class="post-card__dialog-cancel"
          variant="secondary"
          block
          @click="closeConfirm"
        >
          取消
        </EmberButton>
        <EmberButton
          class="post-card__dialog-confirm"
          variant="danger"
          block
          @click="onConfirmDelete"
        >
          删除
        </EmberButton>
      </div>
    </Dialog>
  </article>
</template>

<style scoped>
.post-card {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
}
.post-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-12);
}
.post-card__author {
  display: flex;
  align-items: center;
  gap: var(--space-8);
  min-width: 0;
  color: inherit;
  text-decoration: none;
}
.post-card__name {
  color: var(--color-text-primary);
  font-size: var(--font-size-body);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-body);
}
.post-card__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  color: inherit;
  text-decoration: none;
  transition: transform var(--ember-duration-fast) var(--ember-ease-fast);
}
/* 可点区域(正文 + 图片)按下缩放 .98(§8.3「卡片 pressed」;阴影不变) */
.post-card__body:active {
  transform: scale(var(--ember-card-press-scale));
}
.post-card__body:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
.post-card__text {
  margin: 0;
  color: var(--color-text-primary);
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
  white-space: pre-wrap;
}
.post-card__images {
  display: grid;
  gap: var(--space-4);
}
.post-card__images--1 {
  grid-template-columns: 1fr;
}
.post-card__images--2 {
  grid-template-columns: 1fr 1fr;
}
.post-card__images--many {
  grid-template-columns: repeat(3, 1fr);
}
.post-card__image,
.post-card__image-fallback {
  width: 100%;
  aspect-ratio: 1;
  border-radius: var(--radius-sm);
  object-fit: cover;
}
/* 加载失败:surface.sunken 占位,不显示破图(§4「图片」行) */
.post-card__image-fallback {
  background-color: var(--color-surface-sunken);
}
.post-card__images--1 .post-card__image,
.post-card__images--1 .post-card__image-fallback {
  aspect-ratio: 4 / 3;
}
.post-card__foot {
  display: flex;
  align-items: center;
  gap: var(--space-16);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.post-card__likes {
  display: flex;
  align-items: center;
  gap: var(--space-4);
}
/* 图标按钮:图标本体 20,热区 44(§8.4「热区不能缩」) */
.post-card__like,
.post-card__favorite {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: var(--size-touch-web);
  height: var(--size-touch-web);
  padding: 0;
  border: none;
  border-radius: var(--radius-pill);
  background-color: transparent;
  color: var(--color-text-tertiary);
  cursor: pointer;
  transition:
    color var(--ember-duration-fast) var(--ember-ease-fast),
    background-color var(--ember-duration-fast) var(--ember-ease-fast);
}
.post-card__like:hover,
.post-card__favorite:hover {
  background-color: var(--color-surface-sunken);
}
.post-card__like:focus-visible,
.post-card__favorite:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
/* 已赞 / 已收:brand 实色 Fill 图标(与 Chip selected 同一套 brand 口径) */
.post-card__like--active,
.post-card__favorite--active {
  color: var(--color-brand-default);
}
.post-card__comment {
  display: inline-flex;
  align-items: center;
  gap: var(--space-4);
  min-height: var(--size-touch-web);
  color: var(--color-text-tertiary);
  text-decoration: none;
  transition: color var(--ember-duration-fast) var(--ember-ease-fast);
}
.post-card__comment:hover {
  color: var(--color-text-secondary);
}
.post-card__comment:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
/* 点赞数 = 去「谁点了赞」的入口;0 赞时退化成纯文本,不给指针也不可聚焦 */
.post-card__like-count {
  color: var(--color-text-secondary);
  transition: color var(--ember-duration-fast) var(--ember-ease-fast);
}
a.post-card__like-count:hover {
  color: var(--color-brand-default);
}
.post-card__like-count--zero {
  color: var(--color-text-tertiary);
  cursor: default;
}
.post-card__time {
  margin-left: auto;
  color: var(--color-text-tertiary);
}
/* 确认弹层:标题降一档(subtitle 17,它是确认不是页面标题),正文走 body */
.post-card__dialog-title {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-subtitle);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-subtitle);
}
.post-card__dialog-body {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
}
.post-card__dialog-actions {
  display: flex;
  gap: var(--space-12);
}
.post-card__dialog-actions > * {
  flex: 1;
}
</style>
