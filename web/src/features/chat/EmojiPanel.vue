<script setup lang="ts">
/**
 * 输入框下方的面板(批次 J):两个 tab —— **表情** 与 **贴纸**。
 *
 * - 表情:点选把 emoji 回给页面,由页面插进输入框(纯文本消息,零协议改动);
 * - 贴纸:点选**直接发送**(`kind=custom`,载荷 `{type:'sticker', id}`),
 *   资源是打包进 `public/stickers/` 的 PNG,消息里只传 id。
 *
 * 默认停在表情 tab:表情是高频操作,贴纸是「额外一步」。
 *
 * W-5.4b 只换视觉(page spec §3.4「表情面板」):`surface.card` 底 + `radius.lg` 上圆角
 * (贴着输入栏向上弹出),两个分类用 `EmberChip`(选中 = brand 实底)。表情与贴纸的
 * 数据、默认 tab、`Esc` 关闭全部原样保留。
 */
import { onMounted, onUnmounted, ref } from 'vue'
import EmberChip from '@/components/ember/EmberChip.vue'
import { CHAT_STICKERS } from './stickers'

const emit = defineEmits<{ pick: [string]; sticker: [string]; close: [] }>()

/** 与 App 的表情面板保持同一组,不引第三方库 */
const EMOJIS = [
  '😀', '😄', '😁', '😊', '🥰', '😍', '😘', '😜',
  '🤔', '😅', '😂', '🥲', '😭', '😢', '😳', '😴',
  '👍', '👏', '🙏', '🤝', '💪', '🎉', '❤️', '💔',
  '🌹', '🍀', '☀️', '🌙', '🍜', '☕', '🎬', '🎵',
]

const tab = ref<'emoji' | 'sticker'>('emoji')

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') emit('close')
}

onMounted(() => window.addEventListener('keydown', onKeydown))
onUnmounted(() => window.removeEventListener('keydown', onKeydown))
</script>

<template>
  <div class="emoji-panel">
    <div class="emoji-panel__tabs">
      <EmberChip
        class="emoji-panel__tab"
        :selected="tab === 'emoji'"
        data-testid="panel-tab-emoji"
        @click="tab = 'emoji'"
      >
        表情
      </EmberChip>
      <EmberChip
        class="emoji-panel__tab"
        :selected="tab === 'sticker'"
        data-testid="panel-tab-sticker"
        @click="tab = 'sticker'"
      >
        贴纸
      </EmberChip>
    </div>

    <div v-if="tab === 'emoji'" class="emoji-panel__grid">
      <button
        v-for="emoji in EMOJIS"
        :key="emoji"
        type="button"
        class="emoji-panel__item"
        @click="emit('pick', emoji)"
      >
        {{ emoji }}
      </button>
    </div>

    <div v-else class="emoji-panel__stickers">
      <button
        v-for="sticker in CHAT_STICKERS"
        :key="sticker.id"
        type="button"
        class="emoji-panel__sticker"
        :title="sticker.label"
        :data-testid="`sticker-${sticker.id}`"
        @click="emit('sticker', sticker.id)"
      >
        <img class="emoji-panel__sticker-img" :src="sticker.src" :alt="sticker.label" />
      </button>
    </div>
  </div>
</template>

<style scoped>
/* 面板:贴输入栏向上弹出,所以只有上圆角(radius.lg),底取 surface.card
   (page spec §3.4「表情面板」;不是底部 sheet,不画拖把) */
.emoji-panel {
  border-top: 1px solid var(--color-border-divider);
  border-top-left-radius: var(--radius-lg);
  border-top-right-radius: var(--radius-lg);
  background-color: var(--color-surface-card);
}
.emoji-panel__tabs {
  display: flex;
  gap: var(--space-8);
  padding: var(--space-8) var(--space-12);
  border-bottom: 1px solid var(--color-border-divider);
}
.emoji-panel__grid {
  display: grid;
  grid-template-columns: repeat(8, 1fr);
  gap: var(--space-4);
  padding: var(--space-12);
}
/* 表情格:36×36 的可见块,点按热区靠行高与 gap 撑(表情是纯字符,不画底色) */
.emoji-panel__item {
  height: var(--size-touch-web);
  border: none;
  border-radius: var(--radius-xs);
  background: none;
  font-size: var(--font-size-subtitle);
  line-height: var(--font-line-height-subtitle);
  cursor: pointer;
}
.emoji-panel__item:hover {
  background-color: var(--color-surface-sunken);
}
.emoji-panel__stickers {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: var(--space-8);
  padding: var(--space-12);
}
.emoji-panel__sticker {
  border: none;
  border-radius: var(--radius-sm);
  background: none;
  padding: var(--space-4);
  cursor: pointer;
}
.emoji-panel__sticker:hover {
  background-color: var(--color-surface-sunken);
}
.emoji-panel__sticker-img {
  width: 100%;
  aspect-ratio: 1;
  object-fit: contain;
}
</style>
