<script setup lang="ts">
/**
 * 对话页的一行会话(批次 N 从 `ChatsPage` 抽出来;W-5.4a 迁移 Ember)。
 *
 * 抽成组件的原因:置顶后同一行的结构要在「置顶」与「全部会话」两个分组里各渲染一次,
 * 复制两遍模板迟早会改一处忘一处。行内还要放「更多」入口(`⋯` 按钮 + 右键),
 * 与整行跳转的 `RouterLink` 是两个不同的交互目标 —— 按钮必须放在链接**外面**,
 * 不能把 `<button>` 套进 `<a>` 里。
 *
 * Ember 口径(W-5.4 page spec §3.3「会话行」/ §4 状态清单):
 * - 头像 `EmberAvatar` 48(在线点由头像自己画:11px `status.success` + 2px `surface.card` 描边);
 * - 名字 `body` 15/w600、最后一条 `caption` 13 `text.secondary` 单行截断、时间 `micro` 11 `text.tertiary`;
 * - 未读 `EmberBadge`;**免打扰行改 8px 圆点**(不出数字 —— 数字会读成「有东西必须马上处理」),
 *   圆点的 `aria-label` 必须念出条数(§7.2 第 2 条 / §8.4「颜色不是唯一线索」);
 * - 行高 = 头像 48 + 上下 12 = 72(§3.3 的 68–76 区间),行间分隔线 `border.divider`,
 *   按压/悬停 `surface.sunken`。
 */
import { computed } from 'vue'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberBadge from '@/components/ember/EmberBadge.vue'
import IconBellSlash from '@/components/icons/IconBellSlash.vue'
import IconDotsThree from '@/components/icons/IconDotsThree.vue'
import type { ImConversation } from '@/im/types'
import { conversationNameOf, conversationSummaryOf, conversationTimeOf } from './conversation'
import { hasDraft } from './draft'

const props = defineProps<{ conversation: ImConversation; online: boolean }>()
/** 菜单锚点(视口坐标):右键取鼠标位置,`⋯` 按钮取按钮下沿 */
const emit = defineEmits<{ more: [anchor: { x: number; y: number }] }>()

const name = computed(() => conversationNameOf(props.conversation))
const summary = computed(() => conversationSummaryOf(props.conversation.lastMessage))
const time = computed(() => conversationTimeOf(props.conversation))
/**
 * 有草稿 → 摘要前挂「[草稿] 」(批次 T,微信口径)。
 *
 * 草稿与摘要**并列展示**,不覆盖摘要:用户既要知道自己没发出去什么,
 * 也要知道对方最后说了什么。
 */
const drafted = computed(() => hasDraft(props.conversation.peerId))
const target = computed(() => ({
  name: 'chat',
  params: { peerId: props.conversation.peerId },
}))

/** 免打扰 + 有未读 → 出圆点(0 条时只留静音图标,不挂一个空心点) */
const mutedUnread = computed(() => props.conversation.muted && props.conversation.unreadCount > 0)
/**
 * 免打扰圆点的读屏文案(W-5.4 page spec §7.2 第 2 条):
 * 圆点只有颜色与形状,**条数必须说出来** —— 「免打扰,未读 5 条」。
 */
const mutedDotLabel = computed(() => `免打扰,未读 ${props.conversation.unreadCount} 条`)

/**
 * `⋯` 按钮点击:锚到按钮自身的下沿,而不是鼠标坐标。
 *
 * 键盘回车/空格触发的 click 在部分浏览器里 `clientX/clientY` 是 0,照鼠标坐标定位
 * 会把菜单甩到窗口左上角 —— 用元素矩形定位才对键盘和触屏都成立。
 */
function onMoreClick(event: MouseEvent): void {
  const rect = (event.currentTarget as HTMLElement | null)?.getBoundingClientRect()
  emit('more', rect ? { x: rect.left, y: rect.bottom + 4 } : { x: 0, y: 0 })
}

/** 右键整行:菜单出现在鼠标位置(PC 的肌肉记忆) */
function onContextMenu(event: MouseEvent): void {
  emit('more', { x: event.clientX, y: event.clientY })
}
</script>

<template>
  <div class="chats__item" @contextmenu.prevent="onContextMenu">
    <RouterLink class="chats__row" :to="target">
      <EmberAvatar
        :src="props.conversation.faceUrl"
        :name="name"
        :size="48"
        :online="props.online"
      />
      <div class="chats__main">
        <div class="chats__line">
          <span class="chats__name">
            <span class="chats__name-text">{{ name }}</span>
            <!-- 免打扰(§3.3):静音铃铛是**形状**线索;未读另给圆点,两者各说一件事。
                 Phosphor 的尺寸档只有 16 / 20 / 24(§6),所以这里是 16 而不是 page spec
                 写的 18 —— 与 App 侧 `sizeIcon16` 同档,图标的形状未改、只是画小一档。 -->
            <span
              v-if="props.conversation.muted"
              class="chats__muted"
              role="img"
              aria-label="消息免打扰"
              title="消息免打扰"
            >
              <IconBellSlash :size="16" />
            </span>
          </span>
        </div>
        <p class="chats__summary">
          <span v-if="drafted" class="chats__draft" data-testid="chats-draft">[草稿] </span>
          {{ summary }}
        </p>
      </div>
      <!-- 时间从名字行(`.chats__line` 是 baseline 行)挪出来,成为整行 `.chats__row`
           (align-items: center)的直接子元素 → 垂直中心与头像 / 未读徽标 / 「…」按钮一致,
           对齐 App `ConversationTile` 把时间放到右侧的口径。 -->
      <span class="chats__time">{{ time }}</span>
      <span
        v-if="mutedUnread"
        class="chats__unread-dot"
        role="img"
        :aria-label="mutedDotLabel"
      />
      <EmberBadge v-else-if="!props.conversation.muted" :count="props.conversation.unreadCount" />
    </RouterLink>
    <button
      type="button"
      class="chats__more"
      aria-label="更多操作"
      title="更多操作"
      @click.stop="onMoreClick"
    >
      <IconDotsThree :size="20" />
    </button>
  </div>
</template>

<style scoped>
.chats__item {
  display: flex;
  align-items: center;
  gap: var(--space-4);
  padding-right: var(--space-8);
  background-color: var(--color-surface-card);
  transition: background-color var(--ember-duration-fast) var(--ember-ease-fast);
}
/* 按压/悬停整行换 surface.sunken(§3.3);键盘焦点在链接或按钮上也一样看得见 */
.chats__item:hover,
.chats__item:focus-within {
  background-color: var(--color-surface-sunken);
}
.chats__row {
  display: flex;
  flex: 1;
  min-width: 0;
  align-items: center;
  gap: var(--space-12);
  /* 头像 48 + 上下 12 = 行高 72(§3.3 的 68–76 区间) */
  padding: var(--space-12);
  color: inherit;
  text-decoration: none;
}
.chats__row:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: calc(-1 * (var(--ember-focus-ring-width) + var(--space-4)));
  border-radius: var(--radius-lg);
}
.chats__main {
  display: flex;
  flex: 1;
  min-width: 0;
  flex-direction: column;
  gap: var(--space-4);
}
.chats__line {
  display: flex;
  align-items: baseline;
  gap: var(--space-8);
}
.chats__name {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: var(--space-4);
  color: var(--color-text-primary);
  font-size: var(--font-size-body);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-body);
}
.chats__name-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.chats__muted {
  display: inline-flex;
  flex: none;
  align-items: center;
  color: var(--color-text-tertiary);
}
.chats__time {
  flex: none;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-micro);
  line-height: var(--font-line-height-micro);
}
.chats__summary {
  margin: 0;
  overflow: hidden;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 草稿前缀:用主色标出「这是你没发出去的话」,与对端的摘要区分开 */
.chats__draft {
  color: var(--color-brand-default);
  font-weight: var(--font-weight-semibold);
}
/* 免打扰的未读:直径 8 `text.tertiary` 实心圆(§8.3「小场景点」同档),不显示数字。
   8 是组件定值而不是间距档 —— 与 `.ember-badge--dot` 同一个口径。 */
.chats__unread-dot {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: var(--radius-pill);
  background-color: var(--color-text-tertiary);
}
/* 「更多」入口:常驻可见(不做 hover 才出现),触屏与键盘都能按到;热区 44(§8.4) */
.chats__more {
  display: inline-flex;
  flex: none;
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
    background-color var(--ember-duration-fast) var(--ember-ease-fast),
    color var(--ember-duration-fast) var(--ember-ease-fast);
}
.chats__more:hover {
  background-color: var(--color-surface-sunken);
  color: var(--color-text-primary);
}
.chats__more:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
</style>
