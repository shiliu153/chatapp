<script setup lang="ts">
/**
 * 「对话」一级页。快搜和筛选只作用于当前会话列表,聊天记录搜索仍走独立入口。
 *
 * Ember 口径(W-5.4 page spec §3.3 / §4 / §5):
 * - 标题「消息」→**「对话」**(§9.1 一级入口统一叫法,一屏不能两个名字);
 * - 搜索 / 通知入口换 Phosphor 图标按钮(热区 44,`aria-label` 保留),通知未读换 `EmberBadge`;
 * - 最近联系人:`EmberAvatar` 52 + 名字 `caption` 13;
 * - 空态 / 错误态 `EmberEmpty`(插画 `chat_empty` / `chat_error`,与 App 侧同一批导出物),
 *   骨架行形状按会话行(`radius.md`),断线/被接管是内联提示条而不是空态(§5);
 * - **不动**的是:`stores/chat`、IM 客户端、草稿、置顶/免打扰的写接口、错误码分诊
 *   (40401 / 42901)与接管逻辑 —— 一行未改。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberBadge from '@/components/ember/EmberBadge.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberChip from '@/components/ember/EmberChip.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import EmberField from '@/components/ember/EmberField.vue'
import IconBell from '@/components/icons/IconBell.vue'
import IconMagnifyingGlass from '@/components/icons/IconMagnifyingGlass.vue'
import EmberToast from '@/components/ember/EmberToast.vue'
import { useToast } from '@/composables/useToast'
import { parseApiError } from '@/api/error'
import { useChatStore } from '@/stores/chat'
import { useNotificationsStore } from '@/stores/notifications'
import { usePresenceStore } from '@/stores/presence'
import type { ImConversation } from '@/im/types'
import ConversationMenu from './ConversationMenu.vue'
import ConversationRow from './ConversationRow.vue'
import DeleteConversationDialog from './DeleteConversationDialog.vue'
import { conversationNameOf } from './conversation'
import { hasDraft } from './draft'
import MatchDirectory from './MatchDirectory.vue'

/** 空态用 `chat_empty`,错误态用 `chat_error`(与 App 侧 §E-5.3 同一批 unDraw 导出物) */
const EMPTY_ART = {
  light: '/illustrations/chat_empty_light.png',
  dark: '/illustrations/chat_empty_dark.png',
}
const FAILED_ART = {
  light: '/illustrations/chat_error_light.png',
  dark: '/illustrations/chat_error_dark.png',
}

const store = useChatStore()
const notifications = useNotificationsStore()
const presence = usePresenceStore()
const router = useRouter()
const toast = useToast()

/** 连接中/重连中且还没有内容 → 骨架 */
const loading = computed(
  () => ['idle', 'connecting', 'reconnecting'].includes(store.status) && store.conversations.length === 0,
)
const failed = computed(() => store.status === 'error' && store.conversations.length === 0)
const showEmpty = computed(() => !loading.value && !failed.value && store.conversations.length === 0)
/** 同端另一个窗口接管了连接:只提示 + 手动接管,不自动抢(否则两个窗口互相踢) */
const inactive = computed(() => store.status === 'inactive')

/** 最近联系人:有最后一条消息的前 10 个会话 */
const recent = computed(() => store.conversations.filter((item) => item.lastMessage).slice(0, 10))

/** 打开中的「更多」菜单:记住是哪一行(不靠坐标反查,行更新了也不会认错) */
const menu = ref<{ conversation: ImConversation; x: number; y: number } | null>(null)
/** 删除确认:待删会话 + 进行中/错误态 */
const deleting = ref<{ conversation: ImConversation; busy: boolean; error: string } | null>(null)

onMounted(() => {
  void store.connect()
  void store.loadConversations().catch(() => {})
  // 站内通知角标:失败不影响对话页主流程
  void notifications.loadUnread().catch(() => {})
})

/** 会话对端(`u9`)→ 数字用户 id;系统通知不是真人,不查在线状态 */
function peerUserId(peerId: string): number | null {
  if (peerId === 'system_notice' || !peerId.startsWith('u')) return null
  const id = Number(peerId.slice(1))
  return Number.isFinite(id) ? id : null
}

const peerIds = computed(() =>
  store.conversations.map((item) => peerUserId(item.peerId)).filter((id): id is number => id !== null),
)

watch(peerIds, (ids) => presence.track('chats', ids), { immediate: true, deep: true })

function isOnline(conversation: ImConversation): boolean {
  const id = peerUserId(conversation.peerId)
  return id !== null && presence.isOnline(id)
}

const filters = [
  { value: 'all', label: '全部' },
  { value: 'unread', label: '未读' },
  { value: 'online', label: '在线' },
  { value: 'draft', label: '有草稿' },
] as const
const filter = ref<(typeof filters)[number]['value']>('all')
const query = ref('')
const directoryOpen = ref(false)
const keyword = computed(() => query.value.trim().toLowerCase())
const filtering = computed(() => filter.value !== 'all' || !!keyword.value)

function matches(item: ImConversation): boolean {
  const term = keyword.value
  // 避免输入昵称里的单个 u 时匹配所有人的 IM 账号。
  if (term && !item.showName?.toLowerCase().includes(term) && item.peerId !== term) {
    return false
  }
  switch (filter.value) {
    case 'unread':
      return item.unreadCount > 0
    case 'online':
      return isOnline(item)
    case 'draft':
      return hasDraft(item.peerId)
    case 'all':
      return true
  }
}

// 沿用 store 的置顶归组和排序。在线跟踪仍覆盖全量会话,离线的人上线后能自动进入结果。
function visible(items: ImConversation[]): ImConversation[] {
  return filtering.value ? items.filter(matches) : items
}

const pinned = computed(() => visible(store.pinnedConversations))
const others = computed(() => visible(store.otherConversations))
const resultCount = computed(() => pinned.value.length + others.value.length)

function resetFilters(): void {
  query.value = ''
  filter.value = 'all'
}

function openMenu(conversation: ImConversation, anchor: { x: number; y: number }): void {
  menu.value = { conversation, x: anchor.x, y: anchor.y }
}

/** 跨端删除、读完消息或在线状态变化都可能让菜单对应的行消失。 */
watch([pinned, others], () => {
  const target = menu.value?.conversation
  if (target && !pinned.value.includes(target) && !others.value.includes(target)) menu.value = null
})

/**
 * 统一错误提示(批次 N 的验收口径):
 * - `40401` 会话不存在 → 提示已不存在,并刷新列表(本地那条是过期数据);
 * - `42901`/429 → 限流提示,退避再试;
 * - 其他 → 走统一 `ApiError` 的文案。
 *
 * 返回 true 表示「会话已不存在」,调用方据此决定要不要清掉本地那一行。
 */
function reportError(error: unknown): boolean {
  const apiError = parseApiError(error)
  if (apiError.code === 40401 || apiError.status === 404) {
    toast.show('该会话已不存在,正在刷新列表')
    void store.loadConversations().catch(() => {})
    return true
  }
  if (apiError.isThrottled || apiError.code === 42901) {
    toast.show('操作太频繁,请稍后再试')
    return false
  }
  toast.show(apiError.message || '操作失败,请稍后再试')
  return false
}

/** 置顶 / 取消置顶、免打扰 / 取消免打扰:同一个 HTTP 接口,只是改的字段不同 */
async function onMenuAction(action: 'pin' | 'mute' | 'delete'): Promise<void> {
  const target = menu.value?.conversation
  menu.value = null
  if (!target) return
  if (action === 'delete') {
    deleting.value = { conversation: target, busy: false, error: '' }
    return
  }
  // 先记下「改之前」的状态:store 成功后会**就地**改这个对象,事后再读就成了新值
  const wasPinned = target.pinned
  const wasMuted = target.muted
  const flags = action === 'pin' ? { pinned: !wasPinned } : { muted: !wasMuted }
  try {
    await store.setConversationFlags(target.peerId, flags)
    if (action === 'pin') toast.show(wasPinned ? '已取消置顶' : '已置顶')
    else toast.show(wasMuted ? '已取消免打扰' : '已开启免打扰')
  } catch (error) {
    reportError(error)
  }
}

async function onDeleteConfirm(): Promise<void> {
  const target = deleting.value
  if (!target || target.busy) return
  target.busy = true
  target.error = ''
  try {
    await store.deleteConversation(target.conversation.peerId)
    deleting.value = null
  } catch (error) {
    // 会话本来就不存在(404):删除的目的一样达成了,直接收掉对话框
    const apiError = parseApiError(error)
    if (reportError(error)) {
      deleting.value = null
      return
    }
    target.busy = false
    target.error = apiError.message || '删除失败,请稍后再试'
  }
}

/** 空态的主按钮:去「遇见」滑卡(配对成功后才会出现在这里) */
function goDiscovery(): void {
  router.push({ name: 'discovery' })
}
</script>

<template>
  <section class="chats">
    <header class="chats__head">
      <h1 class="chats__title">对话</h1>
      <div class="chats__actions">
        <EmberButton class="chats__matches" variant="text" @click="directoryOpen = true">
          我的配对
        </EmberButton>
        <EmberButton
          v-if="filtering && !inactive && store.conversations.length"
          class="chats__reset"
          variant="text"
          @click="resetFilters"
        >
          清除筛选
        </EmberButton>
        <!-- 只有自建 IM 后端支持搜索;能力位在连上之后才为 true(见 store.capabilities) -->
        <button
          v-if="store.capabilities.search"
          type="button"
          class="chats__search"
          aria-label="搜索聊天记录"
          title="搜索聊天记录"
          @click="router.push({ name: 'search' })"
        >
          <IconMagnifyingGlass :size="20" />
        </button>
        <!-- 站内通知入口(批次 H):铃铛 + 未读角标,不加第 5 个底栏 tab -->
        <button
          type="button"
          class="chats__notifications"
          aria-label="通知"
          title="通知"
          @click="router.push({ name: 'notifications' })"
        >
          <IconBell :size="20" />
          <EmberBadge class="chats__notifications-badge" :count="notifications.unread" />
        </button>
      </div>
    </header>

    <!-- 骨架:形状按会话行(头像圆 + 两行字),呼吸由 .ember-skeleton 提供 -->
    <div v-if="loading" class="chats__skeleton-list" aria-hidden="true">
      <div v-for="n in 3" :key="n" class="chats__skeleton ember-skeleton">
        <span class="chats__skeleton-avatar" />
        <span class="chats__skeleton-lines">
          <span class="chats__skeleton-line chats__skeleton-line--short" />
          <span class="chats__skeleton-line" />
        </span>
      </div>
    </div>

    <p v-if="inactive" class="chats__inactive">
      账号已在另一个窗口连接。
      <button type="button" class="chats__takeover" @click="store.reconnect()">在此窗口接管</button>
    </p>

    <EmberEmpty
      v-else-if="failed"
      class="chats__error"
      :illustration="FAILED_ART"
      :title="store.error || '对话加载失败'"
    >
      <EmberButton class="chats__retry" variant="primary" @click="store.loadConversations()">
        重试
      </EmberButton>
    </EmberEmpty>

    <EmberEmpty
      v-else-if="showEmpty"
      class="chats__empty"
      :illustration="EMPTY_ART"
      title="还没有聊天"
      description="去遇见滑一滑,互相喜欢就能开始聊天"
    >
      <EmberButton class="chats__go-discovery" variant="primary" @click="goDiscovery">
        去遇见
      </EmberButton>
    </EmberEmpty>

    <template v-else-if="!loading">
      <div class="chats__tools">
        <EmberField
          v-model="query"
          class="chats__query"
          placeholder="搜索昵称或完整聊天 ID（如 u8）"
          autocomplete="off"
          @keydown.esc="!$event.isComposing && (query = '')"
        >
          <template #prefix><IconMagnifyingGlass :size="20" /></template>
        </EmberField>
        <div class="chats__filters" role="group" aria-label="筛选对话">
          <EmberChip
            v-for="option in filters"
            :key="option.value"
            :selected="filter === option.value"
            :aria-pressed="filter === option.value"
            @click="filter = option.value"
          >
            {{ option.label }}
          </EmberChip>
          <span class="chats__count" role="status">{{ resultCount }} 个对话</span>
        </div>
      </div>

      <EmberEmpty
        v-if="!resultCount"
        :illustration="EMPTY_ART"
        title="没有符合条件的对话"
        description="换个关键词，或清除筛选查看全部对话"
      />

      <!-- 最近联系人横滑条(spec §6.3) -->
      <div v-if="!filtering && recent.length" class="chats__recent">
        <RouterLink
          v-for="item in recent"
          :key="`recent-${item.peerId}`"
          class="chats__recent-item"
          :to="{ name: 'chat', params: { peerId: item.peerId } }"
        >
          <!-- 头像 size:page spec §3.3 写 52,但规范 §8.2 的头像只有
               28/32/40/48/56/96 六档(EmberAvatar 的 prop 就是这六档),52 不在档位内 ——
               取最近的 56 档(比会话行的 48 大一级,横滑条仍然「比列表更醒目」)。 -->
          <EmberAvatar :src="item.faceUrl" :name="conversationNameOf(item)" :size="56" />
          <span class="chats__recent-name">{{ conversationNameOf(item) }}</span>
        </RouterLink>
      </div>

      <!-- 置顶组(批次 N):组内顺序 = 服务端返回顺序,客户端不再排一次 -->
      <section v-if="pinned.length" class="chats__group">
        <h2 class="chats__group-title">置顶</h2>
        <ul class="chats__list">
          <li v-for="item in pinned" :key="item.peerId">
            <ConversationRow
              :conversation="item"
              :online="isOnline(item)"
              @more="openMenu(item, $event)"
            />
          </li>
        </ul>
      </section>

      <section v-if="others.length" class="chats__group">
        <!-- 只有和置顶组并存时才需要标题,否则多一行纯属噪音 -->
        <h2 v-if="pinned.length" class="chats__group-title">{{ filtering ? '其他会话' : '全部会话' }}</h2>
        <ul class="chats__list">
          <li v-for="item in others" :key="item.peerId">
            <ConversationRow
              :conversation="item"
              :online="isOnline(item)"
              @more="openMenu(item, $event)"
            />
          </li>
        </ul>
      </section>
    </template>

    <ConversationMenu
      v-if="menu"
      :pinned="menu.conversation.pinned"
      :muted="menu.conversation.muted"
      :x="menu.x"
      :y="menu.y"
      @close="menu = null"
      @action="onMenuAction"
    />

    <DeleteConversationDialog
      :open="deleting !== null"
      :name="deleting ? conversationNameOf(deleting.conversation) : ''"
      :busy="deleting?.busy ?? false"
      :error="deleting?.error ?? ''"
      @close="deleting = null"
      @confirm="onDeleteConfirm"
    />

    <MatchDirectory v-if="directoryOpen" :initial-query="query" @close="directoryOpen = false" />
    <EmberToast :text="toast.text.value" />
  </section>
</template>

<style scoped>
.chats {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
  padding: var(--space-16) var(--space-20); /* 页面水平内边距 20(spec §5.2) */
}
.chats__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-12);
}
/* 页面标题:`text-title` 24 Fraunces `text.primary`(§3.3 / §4.2) */
.chats__title {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.chats__actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--space-4);
}
/* 图标按钮:热区 44(§8.4),图标本体 20;未选中 `text.secondary`,悬停 `surface.sunken` */
.chats__search,
.chats__notifications {
  display: inline-flex;
  position: relative;
  flex: none;
  align-items: center;
  justify-content: center;
  width: var(--size-touch-web);
  height: var(--size-touch-web);
  padding: 0;
  border: none;
  border-radius: var(--radius-pill);
  background-color: transparent;
  color: var(--color-text-secondary);
  cursor: pointer;
  transition:
    background-color var(--ember-duration-fast) var(--ember-ease-fast),
    color var(--ember-duration-fast) var(--ember-ease-fast);
}
.chats__search:hover,
.chats__notifications:hover {
  background-color: var(--color-surface-sunken);
  color: var(--color-text-primary);
}
.chats__search:focus-visible,
.chats__notifications:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
.chats__notifications-badge {
  position: absolute;
  top: 0;
  right: 0;
}
/* 骨架:形状按会话行(圆头像 + 两行字),半径取卡片档(spec §5 骨架行) */
.chats__skeleton-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}
.chats__skeleton {
  display: flex;
  align-items: center;
  gap: var(--space-12);
  padding: var(--space-12);
  border-radius: var(--radius-md);
  background-color: var(--color-surface-card);
}
.chats__skeleton-avatar {
  flex: none;
  width: var(--space-40);
  height: var(--space-40);
  border-radius: var(--radius-pill);
  background-color: var(--color-surface-sunken);
}
.chats__skeleton-lines {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: var(--space-8);
}
.chats__skeleton-line {
  height: var(--space-12);
  border-radius: var(--radius-xs);
  background-color: var(--color-surface-sunken);
}
.chats__skeleton-line--short {
  width: 40%;
}
/* 断线 / 被接管:内联提示条(spec §5:不是空态),`surface.sunken` 底 + caption 13 */
.chats__inactive {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-8);
  margin: 0;
  padding: var(--space-12);
  border-radius: var(--radius-md);
  background-color: var(--color-surface-sunken);
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.chats__takeover {
  padding: 0;
  border: none;
  background: none;
  color: var(--color-brand-default);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-caption);
  text-decoration: underline;
  cursor: pointer;
}
.chats__takeover:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
.chats__tools,
.chats__filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-8);
}
.chats__query {
  flex: 1 1 36ch;
  min-width: 0;
}
.chats__count {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.chats__recent {
  display: flex;
  gap: var(--space-12);
  overflow-x: auto;
  padding-bottom: var(--space-4);
}
.chats__recent-item {
  display: flex;
  flex: none;
  flex-direction: column;
  align-items: center;
  gap: var(--space-4);
  /* 52 头像 + 居中名字的固定列宽;Ember 的间距档只到 40,所以这里是组件几何定值 */
  width: 64px;
  color: inherit;
  text-decoration: none;
}
/* 名字 `caption` 13 居中单行截断(§3.3「名字 caption 13 居中截断」) */
.chats__recent-name {
  max-width: 100%;
  overflow: hidden;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  text-align: center;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.chats__group {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}
/* 分组标题:`caption` 13 `text.tertiary` w600(§3.3) */
.chats__group-title {
  margin: 0;
  padding: 0 var(--space-4);
  color: var(--color-text-tertiary);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-caption);
}
/* 一组会话 = 一张卡:行与行之间是 `border.divider` 分隔线(§3.3) */
.chats__list {
  display: flex;
  flex-direction: column;
  margin: 0;
  padding: 0;
  overflow: hidden;
  border-radius: var(--radius-lg);
  background-color: var(--color-surface-card);
  list-style: none;
}
.chats__list > li + li {
  border-top: 1px solid var(--color-border-divider);
}
</style>
