<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import type { FriendRequestEntry } from '@/api/types'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import EmberSegmented from '@/components/ember/EmberSegmented.vue'
import { PhCaretLeft } from '@phosphor-icons/vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import { useFriendsStore } from '@/stores/friends'

/**
 * 好友申请收件箱(W1 / 计划 Task 17,契约 discovery.md §3.14–§3.17)。
 *
 * 两段:**收到的**(可同意 / 拒绝)与**发出的**(可撤回);同意后直接进聊天
 * (`/chat/u{对方 user_id}`,与配对通知的跳转一致 —— 那时双方已经是配对)。
 *
 * 三条口径:
 * - 页面只碰 `friends` store,不直接打接口(`docs/pitfalls/web.md` 的纪律);
 * - 默认只看**待处理**,想看历史点「查看全部」(`status=all`);
 * - `degraded` 与冷却:429 的 `Retry-After` 由 store 转成秒级倒计时,倒计时里按钮禁用。
 *
 * **不做**摄像头扫码(设计决策 4):页面上给一条「扫码请在 App 里操作」的说明,
 * 并把「我的二维码」入口放在右上角 —— PC 用户把码给手机扫,方向是反的。
 */
const store = useFriendsStore()
const router = useRouter()
const scrolled = usePageScrolled()

const DIRECTION_OPTIONS = [
  { value: 'in' as const, label: '收到的' },
  { value: 'out' as const, label: '发出的' },
]

const STATUS_TEXT: Record<string, string> = {
  accepted: '已同意',
  rejected: '已拒绝',
  cancelled: '已撤回',
}

const isEmpty = computed(() => !store.loading && store.items.length === 0)

const emptyText = computed(() =>
  store.direction === 'in'
    ? { title: '还没有人申请加你', description: '把你的二维码发给朋友,他们扫码就能申请' }
    : { title: '还没有发出过好友申请', description: '在 App 里扫对方的二维码就能发申请' },
)

onMounted(() => {
  void store.load()
})

/** 对方是谁:收件箱看 `from_user`,发件箱看 `to_user`。 */
function peerOf(entry: FriendRequestEntry) {
  return store.direction === 'in' ? entry.from_user : entry.to_user
}

async function onAccept(entry: FriendRequestEntry): Promise<void> {
  const accepted = await store.accept(entry.id)
  if (!accepted) return
  await router.push({ name: 'chat', params: { peerId: `u${accepted.from_user.user_id}` } })
}

async function onReject(entry: FriendRequestEntry): Promise<void> {
  await store.reject(entry.id)
}

async function onCancel(entry: FriendRequestEntry): Promise<void> {
  await store.cancel(entry.id)
}

/** 相对时间:列表里只要「多久之前」,精确到分;超过一天给天数。 */
function relativeTime(iso: string): string {
  const minutes = Math.floor((Date.now() - new Date(iso).getTime()) / 60000)
  if (minutes < 1) return '刚刚'
  if (minutes < 60) return `${minutes} 分钟前`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} 小时前`
  return `${Math.floor(hours / 24)} 天前`
}

/** 冷却中禁用所有操作按钮(429 的 Retry-After 倒计时) */
const cooling = computed(() => store.cooldownLeft > 0)
</script>

<template>
  <section class="friend-requests">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <RouterLink class="ember-page-header__back" :to="{ name: 'mine' }" aria-label="返回">
        <PhCaretLeft :size="22" aria-hidden="true" />
      </RouterLink>
      <h1 class="ember-page-header__title">好友申请</h1>
      <div class="ember-page-header__right">
        <RouterLink class="friend-requests__qr-link" :to="{ name: 'friends-qr' }">
          我的二维码
        </RouterLink>
      </div>
    </header>

    <div class="friend-requests__body">
      <div class="friend-requests__controls">
        <EmberSegmented
          :model-value="store.direction"
          :options="DIRECTION_OPTIONS"
          label="申请方向"
          @update:model-value="store.setDirection"
        />
        <EmberButton
          variant="text"
          @click="store.setStatus(store.status === 'pending' ? 'all' : 'pending')"
        >
          {{ store.status === 'pending' ? '查看全部历史' : '只看待处理' }}
        </EmberButton>
      </div>

      <p v-if="store.error" class="friend-requests__error">
        {{ store.error }}
        <span v-if="cooling">({{ store.cooldownLeft }} 秒后可再试)</span>
      </p>

      <div v-if="store.loading && store.items.length === 0" aria-hidden="true">
        <div v-for="i in 3" :key="i" class="friend-requests__skeleton ember-skeleton" />
      </div>

      <EmberEmpty
        v-else-if="isEmpty"
        :title="emptyText.title"
        :description="emptyText.description"
      />

      <ul v-else class="friend-requests__list">
        <li v-for="entry in store.items" :key="entry.id" class="friend-requests__row ember-card">
          <RouterLink
            class="friend-requests__person"
            :to="{ name: 'user-profile', params: { id: peerOf(entry).user_id } }"
          >
            <EmberAvatar :src="peerOf(entry).avatar_url" :name="peerOf(entry).nickname" :size="48" />
          </RouterLink>
          <span class="friend-requests__meta">
            <span class="friend-requests__name">
              {{ peerOf(entry).nickname || `用户${peerOf(entry).user_id}` }}
            </span>
            <span v-if="entry.message" class="friend-requests__message">{{ entry.message }}</span>
            <span class="friend-requests__time">{{ relativeTime(entry.created_at) }}</span>
          </span>

          <span v-if="entry.status !== 'pending'" class="friend-requests__status">
            {{ STATUS_TEXT[entry.status] ?? entry.status }}
          </span>
          <span v-else class="friend-requests__actions">
            <template v-if="store.direction === 'in'">
              <EmberButton
                variant="secondary"
                :disabled="cooling"
                :loading="store.busyId === entry.id"
                @click="onReject(entry)"
              >
                拒绝
              </EmberButton>
              <EmberButton
                variant="primary"
                :disabled="cooling"
                :loading="store.busyId === entry.id"
                @click="onAccept(entry)"
              >
                同意
              </EmberButton>
            </template>
            <EmberButton
              v-else
              variant="secondary"
              :disabled="cooling"
              :loading="store.busyId === entry.id"
              @click="onCancel(entry)"
            >
              撤回
            </EmberButton>
          </span>
        </li>
      </ul>

      <EmberButton
        v-if="store.hasMore"
        class="friend-requests__more"
        variant="text"
        block
        :loading="store.loadingMore"
        @click="store.load(true)"
      >
        加载更多
      </EmberButton>

      <p class="friend-requests__note">扫码请在 App 里操作</p>
    </div>
  </section>
</template>

<style scoped>
.friend-requests__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
  width: clamp(520px, 56%, 760px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-20);
}
.friend-requests__qr-link {
  color: var(--color-brand-default);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  text-decoration: none;
}
.friend-requests__controls {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-12);
}
.friend-requests__error {
  margin: 0;
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.friend-requests__skeleton {
  height: 84px;
  margin-bottom: var(--space-12);
}
.friend-requests__list {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  margin: 0;
  padding: 0;
  list-style: none;
}
.friend-requests__row {
  display: flex;
  align-items: center;
  gap: var(--space-12);
}
.friend-requests__person {
  flex: none;
  color: inherit;
  text-decoration: none;
}
.friend-requests__meta {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
  gap: var(--space-4);
}
.friend-requests__name {
  overflow: hidden;
  color: var(--color-text-primary);
  font-size: var(--font-size-subtitle);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-subtitle);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.friend-requests__message {
  overflow: hidden;
  color: var(--color-text-primary);
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.friend-requests__time {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.friend-requests__status {
  flex: none;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.friend-requests__actions {
  display: flex;
  flex: none;
  gap: var(--space-8);
}
.friend-requests__more {
  align-self: center;
}
.friend-requests__note {
  margin: 0;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  text-align: center;
}
</style>
