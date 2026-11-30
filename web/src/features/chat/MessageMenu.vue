<script setup lang="ts">
import { computed, onMounted, onUnmounted } from 'vue'
import { ChatMessageKind } from '@/im/types'
import type { ChatMessage } from '@/im/types'
import { canQuote } from './quote'
import { canRecall } from './recall'
import { canSelectMessage } from './select'

const props = defineProps<{ message: ChatMessage; x: number; y: number }>()
const emit = defineEmits<{
  close: []
  action: ['copy' | 'delete' | 'multi' | 'retry' | 'recall' | 'quote']
}>()

/** 浮层宽度与最坏高度(六项都出时):够收边用,不参与样式 */
const MENU_WIDTH = 168
const MENU_HEIGHT = 260

/** 靠近右/下边缘时向内收,别让菜单跑出窗口(spec §6.4) */
const style = computed(() => ({
  left: `${Math.min(props.x, Math.max(window.innerWidth - MENU_WIDTH, 0))}px`,
  top: `${Math.min(props.y, Math.max(window.innerHeight - MENU_HEIGHT, 0))}px`,
  width: `${MENU_WIDTH}px`,
}))

const canCopy = computed(
  () => props.message.kind === ChatMessageKind.text && props.message.text.length > 0,
)
/** 多选入口(批次 T):发送中 / 已撤回 / 系统灰条不提供(见 `select.ts`) */
const canSelect = computed(() => canSelectMessage(props.message))

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') emit('close')
}

/** 下一拍挂「点别处关闭」的定时器(卸载时要清掉,否则菜单关掉后它还会跑)。 */
let dismissTimer: ReturnType<typeof setTimeout> | undefined
/** 打开菜单的那次点击还在冒泡链上:挂好监听后先等它过去,再开始响应外部点击。 */
let dismissArmed = false

/**
 * 点菜单**外面**才关闭。
 *
 * ⚠️ 必须监听 `click`,不能监听 `mousedown`(2026-11-08 验收现场抓到的真 bug):
 * 用户点菜单项时事件顺序是 `mousedown → mouseup → click`。用 mousedown 关菜单,
 * 按下那一刻父组件就把 `menu` 置空、组件被卸载,随后的 click 落在已经不存在的
 * 节点上 —— `onMenuAction` 永不执行,表现为「引用 / 复制 / 撤回 / 删除全都点不动」。
 * 菜单内部的点击也不该走到这里:菜单项自带 `@click.stop`。
 */
function onWindowClick(): void {
  if (dismissArmed) emit('close')
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  // 下一拍再挂:打开菜单的那次点击还在冒泡,当场挂上会把自己关掉。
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
  <!-- 浮层视觉在 `.ember-popover`(surface.card + radius.md + elev.2;深色改描边无阴影),
       行内操作行 40 / `body` 15 —— 与 `ConversationMenu` 同一组类(page spec §3.3)。
       定位、`Esc`、点外面关闭的时序仍归本组件(page spec §8 第 3 条:不引 `primevue/menu`)。 -->
  <div
    class="message-menu ember-popover"
    :style="style"
    role="menu"
    aria-label="消息操作"
  >
    <button
      v-if="canQuote(props.message)"
      type="button"
      class="message-menu__quote ember-popover__item"
      role="menuitem"
      data-testid="menu-quote"
      @click.stop="emit('action', 'quote')"
    >
      引用
    </button>
    <button
      v-if="canRecall(props.message)"
      type="button"
      class="message-menu__recall ember-popover__item"
      role="menuitem"
      @click.stop="emit('action', 'recall')"
    >
      撤回
    </button>
    <button
      v-if="canCopy"
      type="button"
      class="message-menu__copy ember-popover__item"
      role="menuitem"
      @click.stop="emit('action', 'copy')"
    >
      复制
    </button>
    <!-- 本地文件已失效(410 号单)时不给「重发」:菜单和气泡按钮必须同一口径,否则用户从
         菜单点下去还是「点了没反应」 -->
    <button
      v-if="props.message.isFailed && !props.message.localFileGone"
      type="button"
      class="message-menu__retry ember-popover__item"
      role="menuitem"
      @click.stop="emit('action', 'retry')"
    >
      重发
    </button>
    <button
      v-if="canSelect"
      type="button"
      class="message-menu__multi ember-popover__item"
      role="menuitem"
      data-testid="menu-multi"
      @click.stop="emit('action', 'multi')"
    >
      多选
    </button>
    <!-- 删除是危险动作:1px status.danger 描边 + 红字(§8.3「危险按钮 default」) -->
    <button
      v-if="props.message.isSelf && !props.message.isPending"
      type="button"
      class="message-menu__delete ember-popover__item ember-popover__item--danger"
      role="menuitem"
      @click.stop="emit('action', 'delete')"
    >
      删除
    </button>
  </div>
</template>

<style scoped>
/* 定位与层级是页面本地的事(浮层视觉在 `.ember-popover`);
   z-index 140:高于内容区,低于 Toast / 顶号遮罩。 */
.message-menu {
  position: fixed;
  z-index: 140;
}
</style>
