<script setup lang="ts">
/**
 * 会话行「更多」菜单(批次 N):置顶 / 免打扰 / 删除会话。
 *
 * 交互口径与 `MessageMenu` 一致(2026-11-08 验收踩过的坑):
 * - 点菜单**外面**才关闭,必须监听 `click` 而不是 `mousedown` —— 用 mousedown 的话,
 *   按下那一刻父组件就把菜单置空、组件被卸载,随后的 click 落在不存在的节点上,
 *   表现为「三项全都点不动」;
 * - 打开菜单的那次点击还在冒泡链上,所以「点外面关闭」的监听要等下一拍再挂。
 *
 * Ember 口径(W-5.4 page spec §2 / §3.3):浮层 **`surface.card` + `radius.md` + `elev.2`**
 * (深色改 1px 描边无阴影),行内操作行 40/`body` 15,删除走危险描边 —— 这三样全部落在
 * `.ember-popover` / `.ember-popover__item` 两个类里(`ember-components.css`)。
 * **只换视觉**:坐标定位(含视口边界收边)、`Esc` 关闭、焦点进菜单都原样保留,
 * 没有换成 `primevue/menu`(page spec §8 第 3 条)。
 */
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'

const props = defineProps<{ pinned: boolean; muted: boolean; x: number; y: number }>()
const emit = defineEmits<{ close: []; action: ['pin' | 'mute' | 'delete'] }>()

const MENU_WIDTH = 168
const MENU_HEIGHT = 152

/** 靠近右/下边缘时向内收,别让菜单跑出窗口 */
const style = computed(() => ({
  left: `${Math.min(props.x, Math.max(window.innerWidth - MENU_WIDTH, 0))}px`,
  top: `${Math.min(props.y, Math.max(window.innerHeight - MENU_HEIGHT, 0))}px`,
  width: `${MENU_WIDTH}px`,
}))

const firstItem = ref<HTMLButtonElement | null>(null)

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') emit('close')
}

let dismissTimer: ReturnType<typeof setTimeout> | undefined
let dismissArmed = false

function onWindowClick(): void {
  if (dismissArmed) emit('close')
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  // 键盘打开时焦点直接进菜单:Tab 之后能顺着三项走
  void nextTick(() => firstItem.value?.focus())
  dismissTimer = setTimeout(() => {
    dismissArmed = true
    window.addEventListener('click', onWindowClick)
  }, 0)
})

onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown)
  window.removeEventListener('click', onWindowClick)
  if (dismissTimer) clearTimeout(dismissTimer)
})
</script>

<template>
  <div
    class="conversation-menu ember-popover"
    :style="style"
    role="menu"
    aria-label="会话操作"
  >
    <button
      ref="firstItem"
      type="button"
      class="conversation-menu__pin ember-popover__item"
      role="menuitem"
      data-testid="menu-pin"
      @click.stop="emit('action', 'pin')"
    >
      {{ props.pinned ? '取消置顶' : '置顶' }}
    </button>
    <button
      type="button"
      class="conversation-menu__mute ember-popover__item"
      role="menuitem"
      data-testid="menu-mute"
      @click.stop="emit('action', 'mute')"
    >
      {{ props.muted ? '取消免打扰' : '免打扰' }}
    </button>
    <button
      type="button"
      class="conversation-menu__delete ember-popover__item ember-popover__item--danger"
      role="menuitem"
      data-testid="menu-delete"
      @click.stop="emit('action', 'delete')"
    >
      删除会话
    </button>
  </div>
</template>

<style scoped>
/* 定位与层级是页面本地的事(浮层视觉在 `.ember-popover`);
   z-index 140:高于内容区,低于 Toast / 顶号遮罩。 */
.conversation-menu {
  position: fixed;
  z-index: 140;
}
</style>
