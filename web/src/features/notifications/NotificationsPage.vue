<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import IconBell from '@/components/icons/IconBell.vue'
import IconCaretLeft from '@/components/icons/IconCaretLeft.vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import { useFriendsStore } from '@/stores/friends'
import { useNotificationsStore } from '@/stores/notifications'
import type { AppNotification } from '@/api/types'

/**
 * 通知中心(W-5.6b page spec §3.2):**二级页 shell** + 通知列表。
 *
 * Ember 口径:
 * - 顶栏 `.ember-page-header`(返回 / 标题 / 右侧「全部已读」文字按钮,§9.4);
 * - 通知行 = `EmberAvatar` 32 + 标题 `body` w600 + 摘要 `caption` `text.secondary` +
 *   时间 `micro` `text.tertiary`;未读左侧 2px `brand.default` 竖条(§4 状态清单);
 * - 空态 / 错误态 = `EmberEmpty` + unDraw 插画(禁止灰色图标占位,§8.3)。
 *
 * 好友申请和配对成功的目标都是用户,但只有配对后才能进入聊天。
 */
const store = useNotificationsStore()
const friends = useFriendsStore()
const router = useRouter()
const scrolled = usePageScrolled()
const hasMore = computed(() => store.items.length < store.count)
const hasUnread = computed(() => store.items.some((item) => !item.is_read))

/**
 * 空态 / 错误态插画。通知没有自己的一套 unDraw 导出物(新增场景要单独立设计任务,
 * W-5.6 spec §9 遗留 3),这里按「最接近的语义」复用会话页那对:通知与「有人找你」
 * 是同一类事件,明暗两张都已就位。
 */
const EMPTY_ART = {
  light: '/illustrations/chat_empty_light.png',
  dark: '/illustrations/chat_empty_dark.png',
}
const FAILED_ART = {
  light: '/illustrations/chat_error_light.png',
  dark: '/illustrations/chat_error_dark.png',
}

/**
 * 摘要行:取后端 `NotificationKind` 的中文标签(与 `notifications/models.py` 的
 * choices 逐字一致)。为什么不在前端把 `text` 拆成标题 + 摘要:`text` 由服务端生成
 * (双端各写一套文案必然漂移,见该模型 docstring),拆句就又是第二份事实来源。
 */
const KIND_LABELS: Record<string, string> = {
  post_like: '动态被赞',
  post_comment: '动态被评论',
  comment_reply: '评论被回复',
  match: '配对成功',
  friend_request: '好友申请',
  report_handled: '举报已处理',
  system: '系统通知',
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

async function markAll() {
  try {
    await store.markAll()
  } catch {
    /* 已读是副作用,失败不挡浏览 */
  }
}

/** 先标已读。好友申请进收件箱,其余通知按 target 跳转。 */
async function open(item: AppNotification) {
  try {
    await store.markOne(item)
  } catch {
    /* 标记失败不挡跳转 */
  }
  const target = item.target
  if (item.kind === 'friend_request') {
    friends.prepareInbox()
    router.push({ name: 'friends-requests' })
  } else if (target.kind === 'post' && target.id !== null) {
    router.push({ name: 'post-detail', params: { id: String(target.id) } })
  } else if (target.kind === 'user' && target.id !== null) {
    router.push({ name: 'chat', params: { peerId: `u${target.id}` } })
  }
}

/** 相对时间:刚刚 / x 分钟前 / x 小时前 / x 天前(7 天内)/ M-D。 */
function formatWhen(iso: string): string {
  const minutes = Math.floor((Date.now() - new Date(iso).getTime()) / 60000)
  if (minutes < 1) return '刚刚'
  if (minutes < 60) return `${minutes} 分钟前`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} 小时前`
  const days = Math.floor(hours / 24)
  if (days < 7) return `${days} 天前`
  const date = new Date(iso)
  return `${date.getMonth() + 1}-${date.getDate()}`
}
</script>

<template>
  <section class="notifications">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <RouterLink class="ember-page-header__back" :to="{ name: 'chats' }" aria-label="返回">
        <IconCaretLeft :size="22" />
      </RouterLink>
      <h1 class="ember-page-header__title">通知</h1>
      <div class="ember-page-header__right">
        <EmberButton
          v-if="hasUnread"
          class="notifications__mark-all"
          variant="text"
          @click="markAll"
        >
          全部已读
        </EmberButton>
      </div>
    </header>

    <div class="notifications__body">
      <p v-if="store.error && store.items.length > 0" class="notifications__error">
        {{ store.error }}
      </p>

      <!-- 加载中:行形骨架(radius.lg + surface.sunken,透明度 .5↔1、1.2s) -->
      <div
        v-if="store.loading && store.items.length === 0"
        class="notifications__list"
        aria-hidden="true"
      >
        <div v-for="i in 3" :key="i" class="notifications__skeleton ember-skeleton" />
      </div>
      <EmberEmpty
        v-else-if="store.error && store.items.length === 0"
        :illustration="FAILED_ART"
        :title="store.error"
      >
        <EmberButton class="notifications__retry" variant="primary" @click="reload">
          重试
        </EmberButton>
      </EmberEmpty>
      <EmberEmpty
        v-else-if="!store.loading && store.items.length === 0"
        :illustration="EMPTY_ART"
        title="还没有通知"
        description="有人赞你、评论你,或者配对成功时,会在这里提醒你"
      />

      <ul v-else class="notifications__list">
        <li v-for="item in store.items" :key="item.id">
          <button
            type="button"
            class="notifications__row"
            :class="{ 'notifications__row--unread': !item.is_read }"
            @click="open(item)"
          >
            <EmberAvatar
              v-if="item.actor"
              :src="item.actor.avatar"
              :name="item.actor.nickname"
              :size="32"
            />
            <span v-else class="notifications__system-mark" aria-hidden="true">
              <IconBell :size="20" />
            </span>
            <span class="notifications__main">
              <span class="notifications__text">{{ item.text }}</span>
              <span class="notifications__summary">
                {{ KIND_LABELS[item.kind] ?? '通知' }}
              </span>
            </span>
            <span class="notifications__time">{{ formatWhen(item.created_at) }}</span>
          </button>
        </li>
      </ul>

      <EmberButton
        v-if="hasMore"
        class="notifications__more"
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
.notifications__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  width: clamp(480px, 52%, 720px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-20);
}
.notifications__error {
  margin: 0;
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.notifications__list {
  display: flex;
  flex-direction: column;
  gap: var(--space-8);
  margin: 0;
  padding: 0;
  list-style: none;
}
.notifications__skeleton {
  height: 64px;
}
.notifications__row {
  display: flex;
  width: 100%;
  align-items: center;
  gap: var(--space-12);
  /* 常驻 2px 透明左边线:未读时只切颜色,读到未读不会把整行挤动 2px */
  border: 0;
  border-left: 2px solid transparent;
  border-radius: var(--radius-md);
  padding: var(--space-12) var(--space-16);
  background-color: var(--color-surface-card);
  text-align: left;
  cursor: pointer;
  transition: background-color var(--ember-duration-fast) var(--ember-ease-fast);
}
.notifications__row:hover {
  background-color: var(--color-surface-sunken);
}
.notifications__row:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
/* 未读:左侧 2px brand 竖条 + 标题 w600(§4 状态清单) */
.notifications__row--unread {
  border-left-color: var(--color-brand-default);
}
.notifications__system-mark {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: var(--space-32);
  height: var(--space-32);
  border-radius: var(--radius-pill);
  background-color: var(--color-surface-sunken);
  color: var(--color-text-secondary);
}
.notifications__main {
  display: flex;
  flex: 1;
  min-width: 0;
  flex-direction: column;
  gap: var(--space-4);
}
/* 已读:标题 w500 `text.secondary`;未读:标题回到主文字色 + w600(§4 状态清单) */
.notifications__text {
  overflow: hidden;
  color: var(--color-text-secondary);
  font-size: var(--font-size-body);
  font-weight: var(--font-weight-medium);
  line-height: var(--font-line-height-body);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.notifications__row--unread .notifications__text {
  color: var(--color-text-primary);
  font-weight: var(--font-weight-semibold);
}
.notifications__summary {
  overflow: hidden;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.notifications__time {
  flex: none;
  align-self: flex-start;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-micro);
  line-height: var(--font-line-height-micro);
  font-variant-numeric: tabular-nums;
}
.notifications__more {
  align-self: center;
}
@media (prefers-reduced-motion: reduce) {
  .notifications__row {
    transition-duration: var(--ember-duration-effects);
    transition-timing-function: var(--ember-ease-effects);
  }
}
</style>
