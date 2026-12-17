<script setup lang="ts">
/**
 * 动态卡(W-5.3 page spec §3.3 / §4):回声列表与二级列表页共用的那一张卡。
 *
 * Ember 口径:
 * - 卡容器 = `.ember-card`(`surface.card` + `radius.lg` + `elev.1` + 内边距 20,深色改描边);
 * - 作者头像取 28/32/40/48/56/96 六档里的 **40**(原 36 不在档位内,§8.2);
 * - 点赞 / 评论 / 收藏走 Phosphor 图标(`heart` / `chat-circle` / `bookmark`,选中用 Fill),
 *   不再用 emoji —— emoji 的字形、颜色、基线都跟着系统字体跑,与 Ember 无关;
 * - 时间 `caption` 13 `text.tertiary`。
 * - 右上角 `···` 菜单(`.ember-popover`):举报(别人的动态)/ 删除(自己的动态)
 *   按归属二选一,与 App `post_card.dart` 的 `_MoreMenu` 同口径 —— 操作不再摊在
 *   底部操作行里,底部只留点赞 / 评论 / 收藏 / 时间;
 *
 * 删除是**破坏性操作**,改成 Dialog 二次确认(§9.3):点「删除」只开弹层,
 * 取消什么都不发生,确认后才派发 `delete`。弹层用 `primevue/dialog`
 * (真焦点陷阱 + `aria-modal`)套 `.ember-dialog-panel`。
 */
import { computed, onMounted, onUnmounted, ref, useId } from 'vue'
import Dialog from 'primevue/dialog'
import type { DialogPassThroughOptions } from 'primevue/dialog'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import IconBookmark from '@/components/icons/IconBookmark.vue'
import IconBookmarkFill from '@/components/icons/IconBookmarkFill.vue'
import IconChatCircle from '@/components/icons/IconChatCircle.vue'
import IconDotsThree from '@/components/icons/IconDotsThree.vue'
import IconHeart from '@/components/icons/IconHeart.vue'
import IconHeartFill from '@/components/icons/IconHeartFill.vue'
import type { Post } from '@/api/types'
import PostContent from './PostContent.vue'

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

/** 列表里只显示到分钟,避免每张卡都像秒表 */
const createdAtText = computed(() => {
  const date = new Date(props.post.created_at)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
})

/** 删除确认弹层:弹层的 `id` 决定 `aria-labelledby`,下面那个标题必须用同一个值拼 */
const dialogId = `post-card-delete-${useId()}`
const confirmOpen = ref(false)

/**
 * 右上角 `···` 菜单:打开时挂「点外面 / Esc 关闭」。
 *
 * 与 `ChatMoreMenu` 同一套时序:打开菜单的那次点击还在冒泡链上,所以菜单内部点击
 * 一律 `@click.stop`,而外部点击用「目标是否在容器里」判定 —— 不用 `mousedown`,
 * 否则按下那一刻菜单就卸载,随后的 click 落在不存在的节点上。
 */
const menuOpen = ref(false)
const moreWrap = ref<HTMLElement | null>(null)

function onWindowClick(event: MouseEvent): void {
  if (!menuOpen.value) return
  if (moreWrap.value?.contains(event.target as Node)) return
  menuOpen.value = false
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') menuOpen.value = false
}

onMounted(() => {
  window.addEventListener('click', onWindowClick)
  window.addEventListener('keydown', onKeydown)
})

onUnmounted(() => {
  window.removeEventListener('click', onWindowClick)
  window.removeEventListener('keydown', onKeydown)
})

/** 菜单里的「举报」:先收起菜单,再把意图抛给父级(弹举报弹层) */
function onMenuReport(): void {
  menuOpen.value = false
  emit('report')
}

/** 菜单里的「删除」:先收起菜单再走已有的二次确认 */
function onMenuDelete(): void {
  menuOpen.value = false
  askDelete()
}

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
      <!-- 右上角 `···` 菜单:热区 44(§8.4),图标本体 20;菜单浮层走 `.ember-popover` -->
      <div ref="moreWrap" class="post-card__more-wrap">
        <button
          type="button"
          class="post-card__more"
          aria-label="更多"
          aria-haspopup="menu"
          :aria-expanded="menuOpen"
          @click="menuOpen = !menuOpen"
        >
          <IconDotsThree :size="20" />
        </button>
        <div
          v-if="menuOpen"
          class="post-card__menu ember-popover"
          role="menu"
          aria-label="动态操作"
        >
          <!-- 删除 / 举报按归属二选一(与 App post_card 口径一致):自己的动态只给删除 -->
          <button
            v-if="props.mine"
            type="button"
            class="post-card__menu-delete ember-popover__item ember-popover__item--danger"
            role="menuitem"
            @click.stop="onMenuDelete"
          >
            删除
          </button>
          <button
            v-else
            type="button"
            class="post-card__menu-report ember-popover__item"
            role="menuitem"
            @click.stop="onMenuReport"
          >
            举报
          </button>
        </div>
      </div>
    </header>

    <RouterLink
      class="post-card__body"
      :to="{ name: 'post-detail', params: { id: props.post.id } }"
    >
      <PostContent :text="props.post.text" :images="props.post.images" />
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
/* 右上角 `···`:按钮与菜单同一容器,菜单以容器右下角为锚点(不引 primevue/menu) */
.post-card__more-wrap {
  position: relative;
  display: flex;
  flex: none;
}
.post-card__more {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: var(--size-touch-web);
  height: var(--size-touch-web);
  margin-inline-end: calc(var(--space-8) * -1);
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
.post-card__more:hover {
  background-color: var(--color-surface-sunken);
}
.post-card__more:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
/* z-index 130:高于卡片内容、低于 Toast(150)与顶号遮罩(160) */
.post-card__menu {
  position: absolute;
  top: 100%;
  right: 0;
  z-index: 130;
  min-width: 120px;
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
