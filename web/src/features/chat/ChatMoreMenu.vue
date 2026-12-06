<script setup lang="ts">
/**
 * 聊天页顶栏的「更多」浮层:「Ta 的记忆」(只在 bot 会话里出现)+「解除配对」。
 *
 * 为什么它在 W-5.4b 而不是 c(page spec §9 第 3 条 / PR 567 回填):它长在聊天页头部,
 * 留到收尾单会让同一屏新旧两套浮层混排。
 *
 * 交互口径与 `ConversationMenu` / `MessageMenu` 一致(2026-11-08 验收踩过的坑):
 * 点**外面**才关闭,监听 `click` 而不是 `mousedown` —— 用 mousedown 时按下那一刻父级就把
 * 菜单置空、组件被卸载,随后的 click 落在不存在的节点上,表现为「点了没反应」;
 * 打开的那次点击还在冒泡链上,所以「点外面关闭」要等下一拍再挂。
 *
 * 视觉:复用 `.ember-popover` + `.ember-popover__item--danger`(surface.card + radius.md +
 * elev.2;深色改 1px 描边无阴影;行高 40 / 字 15;危险行是 1px status.danger 描边 + 红字)。
 */
import { onMounted, onUnmounted } from 'vue'

const props = withDefaults(defineProps<{ memoryVisible?: boolean }>(), { memoryVisible: false })
const emit = defineEmits<{ close: []; unmatch: []; memory: [] }>()

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') emit('close')
}

let dismissTimer: ReturnType<typeof setTimeout> | undefined
let dismissArmed = false

/** 同 MessageMenu:开菜单的那次点击还在冒泡,先放它过去再开始响应外部点击 */
function onWindowClick(): void {
  if (dismissArmed) emit('close')
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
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
  <div class="chat-more ember-popover" role="menu" aria-label="聊天操作">
    <!-- 「Ta 的记忆」(P2 / T14):只在对面是 bot 时出现 —— 跟真人说「Ta 的记忆」是错的 -->
    <button
      v-if="props.memoryVisible"
      type="button"
      class="chat-more__memory ember-popover__item"
      role="menuitem"
      data-test="chat-more-memory"
      @click.stop="emit('memory')"
    >
      Ta 的记忆
    </button>
    <button
      type="button"
      class="chat-more__unmatch ember-popover__item ember-popover__item--danger"
      role="menuitem"
      @click.stop="emit('unmatch')"
    >
      解除配对
    </button>
  </div>
</template>

<style scoped>
/* 定位与层级是页面本地的事(浮层视觉在 `.ember-popover`);
   z-index 130:高于内容区、低于消息菜单 / 顶号遮罩。 */
.chat-more {
  position: absolute;
  top: var(--ember-chat-head-height);
  right: var(--space-20);
  z-index: 130;
  min-width: 140px;
}
</style>
