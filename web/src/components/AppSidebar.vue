<script setup lang="ts">
import { computed, onMounted, ref, type Component } from 'vue'
import { useRoute } from 'vue-router'
import EmberAvatar from './ember/EmberAvatar.vue'
import EmberNavItem from './ember/EmberNavItem.vue'
import IconChatCircle from './icons/IconChatCircle.vue'
import IconChatCircleFill from './icons/IconChatCircleFill.vue'
import IconGear from './icons/IconGear.vue'
import IconGearFill from './icons/IconGearFill.vue'
import IconHeart from './icons/IconHeart.vue'
import IconHeartFill from './icons/IconHeartFill.vue'
import IconUser from './icons/IconUser.vue'
import IconUserFill from './icons/IconUserFill.vue'
import IconUsersThree from './icons/IconUsersThree.vue'
import IconUsersThreeFill from './icons/IconUsersThreeFill.vue'
import IconWaves from './icons/IconWaves.vue'
import IconWavesFill from './icons/IconWavesFill.vue'
import { APP_NAME } from '@/constants'
import { useProfileStore } from '@/stores/profile'

/**
 * 侧栏(W-5.0 page spec §1 / §3.2 / §4):**每页都在里面渲染的壳**。
 *
 * **文件名保留 `AppSidebar.vue` 的原因**(W-5.6c 拍板,page spec §3.3 第 2 条 / §8 第 4 条):
 * 内容早已是 Ember 口径(EmberNavItem / EmberAvatar / Phosphor 图标 / brand 药丸行),
 * 名字里那个 `App` 是旧设计体系(`AppXxx` 那批)的前缀,不是兼容层的标记。改名会牵连 `layouts/DesktopShell.vue`
 * 的 import、`src/layout.ts` 的几何契约与 `tests/component/app-sidebar.spec.ts` 的挂载路径,
 * 收益只是命名整齐,所以就地保留、在此注明。它是**壳层**,不是被退役的那批存量组件。
 *
 * 本单只换「皮」,不动「骨」:
 * - 一级入口名称对齐规范 §9.1(发现→遇见、消息→对话、广场→回声、我的→我),
 *   **路由 `name` 一行不改**(`discovery` / `chats` / `square` / `mine`),`currentSection`
 *   的二级页归属逻辑原样保留 —— 它是 e2e 与既有测试的定位依据;
 * - 图标 emoji → Phosphor(`components/icons/`),未选中 Regular、选中 Fill;
 * - 选中态:昔日的淡底 + 品牌色字 → 12% 朱砂药丸行(规范 §8.3 只给了底栏胶囊,Web 侧栏按
 *   最接近的语义复用同一组 token,见 page spec §3.3);
 * - **props / emit API 一行不改**(`width` / `iconOnly` / `unreadTotal` /
 *   `resize-start` / `resize-reset`),几何与拖拽数学仍由 `src/layout.ts` +
 *   `tests/unit/layout-consistency.spec.ts` 双向锁定,这里只负责画。
 */
const props = defineProps<{ width: number; iconOnly: boolean; unreadTotal?: number }>()
const emit = defineEmits<{ 'resize-start': [PointerEvent]; 'resize-reset': [] }>()

const route = useRoute()
const profile = useProfileStore()

// 侧栏底部的「我」显示真实头像与昵称(资料只在首次进入时拉一次)
onMounted(() => {
  if (!profile.profile) profile.load().catch(() => {})
})

const myName = computed(() => profile.profile?.nickname || '我的资料')
const myAvatar = computed(() => profile.profile?.photos[0]?.url ?? null)

type NavName = 'discovery' | 'chats' | 'square' | 'mine'

interface NavEntry {
  name: NavName
  label: string
  icon: Component
  iconActive: Component
  /** 是否挂未读角标(只有「对话」有) */
  unread?: boolean
}

/** 四个一级入口:名称按规范 §9.1,图标按规范 §6(Regular 未选中 → Fill 选中)。 */
const navItems: NavEntry[] = [
  { name: 'discovery', label: '遇见', icon: IconHeart, iconActive: IconHeartFill },
  { name: 'chats', label: '对话', icon: IconChatCircle, iconActive: IconChatCircleFill, unread: true },
  { name: 'square', label: '回声', icon: IconWaves, iconActive: IconWavesFill },
  { name: 'mine', label: '我', icon: IconUser, iconActive: IconUserFill },
]

/** 当前子路由名(用于选中态);二级页高亮其所属一级页。 */
const currentSection = computed(() => {
  const name = String(route.name ?? '')
  if (name === 'chat') return 'chats'
  if (
    name === 'post-detail' ||
    name === 'post-compose' ||
    name === 'post-likes' ||
    name === 'my-posts' ||
    name === 'favorites'
  ) {
    return 'square'
  }
  if (name === 'user-profile' || name === 'profile-edit' || name === 'preference') return 'mine'
  // 好友申请与「我的二维码」同属好友链路:两个二级页都高亮侧栏「好友」这一行(W1)
  if (name === 'friends-requests' || name === 'friends-qr') return 'friends-requests'
  if (name === 'settings' || name === 'settings-blocks') return 'settings'
  return name
})

/**
 * 拖动中:手柄自己要知道 `dragging`(spec §4 三态)。侧栏的 props 是冻结的,
 * 所以这里用本地状态 + `pointerup` 收尾,不向 `DesktopShell` 再要一个 prop。
 */
const dragging = ref(false)

function onHandleDown(event: PointerEvent): void {
  dragging.value = true
  const stop = (): void => {
    dragging.value = false
    window.removeEventListener('pointerup', stop)
  }
  window.addEventListener('pointerup', stop)
  emit('resize-start', event)
}
</script>

<template>
  <aside
    class="app-sidebar"
    :class="{ 'app-sidebar--icon-only': props.iconOnly }"
    :style="{ width: `${props.width}px` }"
  >
    <!-- 品牌行:Phosphor heart(Fill)+ 朱砂 + 产品名(Fraunces 17)。产品名读 `APP_NAME`(好巧) -->
    <div class="app-sidebar__brand">
      <IconHeartFill class="app-sidebar__brand-icon" :size="20" />
      <span v-if="!props.iconOnly" class="app-sidebar__brand-name">{{ APP_NAME }}</span>
    </div>

    <nav class="app-sidebar__nav">
      <EmberNavItem
        v-for="item in navItems"
        :key="item.name"
        :to="item.name"
        :icon="item.icon"
        :icon-active="item.iconActive"
        :label="item.label"
        :active="currentSection === item.name"
        :badge="item.unread ? (props.unreadTotal ?? 0) : 0"
        :icon-only="props.iconOnly"
      />
    </nav>

    <div class="app-sidebar__foot">
      <!--
        好友(W1,2026-12-14):二级入口,**不进 §9.1 的四项主轴** —— 主轴是产品主动词
        (遇见 / 对话 / 回声 / 我),好友申请是「有人来敲门」的收件箱,和设置一样放在底部。
        它同时是「我的二维码」的入口(该页右上角再互相跳)。
      -->
      <EmberNavItem
        to="friends-requests"
        :icon="IconUsersThree"
        :icon-active="IconUsersThreeFill"
        label="好友"
        :active="currentSection === 'friends-requests'"
        :icon-only="props.iconOnly"
      />
      <EmberNavItem
        to="settings"
        :icon="IconGear"
        :icon-active="IconGearFill"
        label="设置"
        :active="currentSection === 'settings'"
        :icon-only="props.iconOnly"
      />
      <!--
        底部「我」:头像(EmberAvatar,28)+ 昵称。
        选中态交给上面导航行的「我」—— 两行指向同一路由,同时高亮会在一屏出现两处同义的
        选中态(spec §3.5「一处高音」),所以这行只保留 hover / focus;合并两行属 IA 改动,
        留给 root 会话拍板(page spec §4 的口径见 PR 正文「遗留」)。
      -->
      <EmberNavItem
        to="mine"
        :label="myName"
        :active="false"
        :icon-only="props.iconOnly"
      >
        <template #icon>
          <EmberAvatar :src="myAvatar" :name="myName" :size="28" />
        </template>
      </EmberNavItem>
    </div>

    <!--
      拖拽手柄:1px 竖线(`border.divider`),hover / 拖动中换 `brand.default` 40%;
      双击复位默认宽度。**几何一个字没改**(right: -3 / width: 6 与 layout.ts 是一对)。
      键盘可操作性列为遗留(page spec §7 第 6 条):加 `tabindex` 却不能操作会更糟。
    -->
    <div
      class="app-sidebar__handle"
      :class="{ 'app-sidebar__handle--dragging': dragging }"
      role="separator"
      aria-orientation="vertical"
      aria-label="调整侧栏宽度"
      @pointerdown="onHandleDown"
      @dblclick="emit('resize-reset')"
    />
  </aside>
</template>

<style scoped>
/* 侧栏容器:surface.card + 右 1px 描边;深色不用阴影(规范 §5.3) */
.app-sidebar {
  position: relative;
  display: flex;
  flex-direction: column;
  flex: none;
  height: 100vh;
  padding: var(--space-16) var(--space-12);
  background-color: var(--color-surface-card);
  border-right: 1px solid var(--color-border-divider);
}
.app-sidebar__brand {
  display: flex;
  align-items: center;
  gap: var(--space-8);
  padding: 0 var(--space-8) var(--space-16);
}
.app-sidebar__brand-icon {
  flex: none;
  color: var(--color-brand-default);
}
.app-sidebar__brand-name {
  color: var(--color-text-primary);
  font-family: var(--font-family-display); /* Fraunces(规范 §4.1,page spec §3.3) */
  font-size: var(--font-size-subtitle); /* 17 */
  font-weight: var(--font-weight-bold);
  line-height: var(--font-line-height-subtitle);
}
.app-sidebar__nav {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: var(--space-4);
}
.app-sidebar__foot {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}
/* 图标-only:品牌行与两段导航都居中(角标缩成圆点由 EmberBadge 负责) */
.app-sidebar--icon-only .app-sidebar__brand {
  justify-content: center;
  padding-inline: 0;
}

.app-sidebar__handle {
  position: absolute;
  top: 0;
  right: -3px;
  width: 6px;
  height: 100%;
  cursor: col-resize;
}
/* 手柄正中画 1px 竖线,left: 2px 让它**正好压住**侧栏的 border-right(6 宽、外移 3)
   —— 几何没变,只是把那条描边换成一个可换色的元素 */
.app-sidebar__handle::after {
  content: '';
  position: absolute;
  top: 0;
  left: 2px;
  width: 1px;
  height: 100%;
  background-color: var(--color-border-divider);
  transition: background-color var(--ember-duration-fast) var(--ember-ease-fast);
}
.app-sidebar__handle:hover::after,
.app-sidebar__handle--dragging::after {
  background-color: color-mix(in srgb, var(--color-brand-default) 40%, transparent);
}
</style>
