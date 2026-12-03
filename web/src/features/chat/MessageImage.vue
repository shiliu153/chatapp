<script setup lang="ts">
/**
 * 图片消息的缩略图(W-5.4b 只换视觉,逻辑一行未改)。
 *
 * Ember 口径(page spec §3.4「图片消息」+ spec §8.3「骨架」):
 * - 圆角 `radius.md`,最大宽跟气泡一致(气泡本身已限 72%,这里再兜一层 100%);
 * - 还没拿到地址时画 `surface.sunken` 骨架(呼吸 1.2s),不是「空框」;
 * - 点开交给 `ImageViewer`(事件照旧 `open`);
 * - 本地文件已失效(410 号单)是**静态虚线框 + 原因文字**,不能继续呼吸 —— 等一个
 *   永远不会来的预览比直接说失效更让人困惑。
 */
import { computed, onUnmounted, ref, watch } from 'vue'
import type { ChatMessage } from '@/im/types'

const props = defineProps<{ message: ChatMessage; localFile?: File | null }>()
defineEmits<{ open: [] }>()

const failed = ref(false)
/** 发送中先用本地预览(blob),发送成功后换成服务端 URL */
const objectUrl = ref<string | null>(null)

function revoke() {
  if (objectUrl.value) {
    URL.revokeObjectURL(objectUrl.value)
    objectUrl.value = null
  }
}

watch(
  () => [props.localFile, props.message.imageUrl, props.message.isPending] as const,
  () => {
    revoke()
    if (props.localFile && (props.message.isPending || !props.message.imageUrl)) {
      objectUrl.value = URL.createObjectURL(props.localFile)
    }
  },
  { immediate: true },
)

onUnmounted(revoke)

const src = computed(() => objectUrl.value ?? props.message.imageLargeUrl ?? props.message.imageUrl)
</script>

<template>
  <div
    class="message-image"
    :class="{
      'message-image--pending': props.message.isPending,
      'message-image--gone': props.message.localFileGone,
    }"
  >
    <img
      v-if="src && !failed"
      class="message-image__img"
      :src="src"
      alt="图片消息"
      @error="failed = true"
      @click="$emit('open')"
    />
    <span v-else-if="failed" class="message-image__fallback">图片加载失败</span>
    <!--
      本地文件已失效(410 号单):画静态空框,别再让「呼吸」动画暗示「还在加载」——
      等一个永远不会来的预览,比直接说失效更让人困惑(原因文字写在气泡上)。
    -->
    <span v-else-if="props.message.localFileGone" class="message-image__fallback">图片已失效</span>
    <!-- 还没拿到地址:骨架(§8.3「骨架」),形状按目标图片,呼吸由 `.ember-skeleton` 提供 -->
    <span
      v-else
      class="message-image__placeholder ember-skeleton"
      aria-hidden="true"
    />
  </div>
</template>

<style scoped>
.message-image {
  display: flex;
  align-items: center;
  justify-content: center;
  min-width: 120px;
  min-height: 90px;
  max-width: 100%;
  border-radius: var(--radius-md);
  overflow: hidden;
}
/* 图片本体:气泡内不再限死宽度,由气泡的 72% 兜住;高度上限保证一屏能看几条 */
.message-image__img {
  max-width: 100%;
  max-height: 240px;
  border-radius: var(--radius-md);
  cursor: zoom-in;
}
/* 本地文件已失效:虚线框 + 静态文字,与「加载中」的实底骨架区分开(410 号单) */
.message-image--gone {
  border: 1px dashed var(--color-text-tertiary);
}
.message-image__fallback {
  padding: var(--space-12);
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.message-image__placeholder {
  width: 120px;
  height: 90px;
  border-radius: var(--radius-md);
  background-color: var(--color-surface-sunken);
}
</style>
