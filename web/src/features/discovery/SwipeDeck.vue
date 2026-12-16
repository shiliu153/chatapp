<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import type { Candidate } from '@/api/types'
import EmberActionButton from '@/components/ember/EmberActionButton.vue'
import IconHeartFill from '@/components/icons/IconHeartFill.vue'
import IconX from '@/components/icons/IconX.vue'
import CandidateCard from './CandidateCard.vue'
import { prefersReducedMotion, swipeDirection } from './swipe'

/**
 * 滑卡台(W-5.2 page spec §3.5 / §4):卡面 + 两个圆钮。
 *
 * 手感与业务语义**一行没改**:方向判定仍是 `swipe.ts::swipeDirection`(120 阈值),
 * 额度只挡「喜欢」、`submitting` 时两个钮都停。换的只有两处:
 * 1. 圆钮 = `EmberActionButton` 56(喜欢 = brand 实底 + `heart` Fill;跳过 = 卡片底 + `x`);
 * 2. 动效口径 = `--ember-duration-standard` / `--ember-ease-standard`(spec §7.4 的 spring.standard
 *    等价替身),`prefers-reduced-motion` 下**不做位移与旋转**:松手即判定,卡片直接换下一张。
 *
 * 为什么减弱动态效果要在 JS 里判:位移是跟着手指算的**行内 transform**,媒体查询管不到。
 */
const props = withDefaults(
  defineProps<{
    candidate: Candidate | null
    submitting?: boolean
    /**
     * 「喜欢」被每日额度挡住(discovery.md §3.10:429 + 42904 后按 Retry-After 禁用)。
     * 只挡 like —— 跳过不消耗额度,永远可点。
     */
    likeDisabled?: boolean
    online?: boolean
    /** 我自己的标签 id(共同兴趣标记用,功能 03) */
    myTagIds?: number[]
  }>(),
  { submitting: false, likeDisabled: false, online: false, myTagIds: () => [] },
)
const emit = defineEmits<{ decide: ['like' | 'pass'] }>()

const offsetX = ref(0)
const dragging = ref(false)
let startX = 0

function decide(action: 'like' | 'pass') {
  if (props.submitting) return
  // 额度用完只挡「喜欢」:跳过不受限,别把整块操作区锁死
  if (action === 'like' && props.likeDisabled) return
  emit('decide', action)
}

function onPointerDown(event: PointerEvent) {
  if (props.submitting) return
  dragging.value = true
  startX = event.clientX
  window.addEventListener('pointermove', onPointerMove)
  window.addEventListener('pointerup', onPointerUp)
}

function onPointerMove(event: PointerEvent) {
  if (!dragging.value) return
  offsetX.value = event.clientX - startX
}

function onPointerUp() {
  dragging.value = false
  const action = swipeDirection(offsetX.value)
  offsetX.value = 0
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerup', onPointerUp)
  if (action) decide(action)
}

function onKeydown(event: KeyboardEvent) {
  // 输入框里按方向键不该触发滑卡
  const target = event.target as HTMLElement | null
  if (target && ['INPUT', 'TEXTAREA'].includes(target.tagName)) return
  if (event.key === 'ArrowRight') decide('like')
  if (event.key === 'ArrowLeft') decide('pass')
}

window.addEventListener('keydown', onKeydown)
onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown)
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerup', onPointerUp)
})

// 换卡时复位位移与动画状态
watch(
  () => props.candidate?.user_id,
  () => {
    offsetX.value = 0
  },
)

/**
 * 卡的位移:跟手时 `translateX + rotate(Δx/24deg)`(手感不变),松手回弹走 standard 档;
 * 减弱动态效果时**恒为 none** —— 不位移、不旋转,松手即判定(§4「滑卡 reduced-motion」)。
 */
const cardStyle = computed(() => {
  if (prefersReducedMotion()) return { transform: 'none', transition: 'none' }
  return {
    transform: `translateX(${offsetX.value}px) rotate(${offsetX.value / 24}deg)`,
    transition: dragging.value
      ? 'none'
      : 'transform var(--ember-duration-standard) var(--ember-ease-standard)',
  }
})

/** 「喜欢」的读屏名:额度用完时补原因(§4「disabled 时 aria-label 补『今日额度已用完』」) */
const likeLabel = computed(() => (props.likeDisabled ? '喜欢(今日额度已用完)' : '喜欢'))
</script>

<template>
  <div class="swipe-deck">
    <div
      v-if="props.candidate"
      class="swipe-deck__stage"
      :class="{ 'swipe-deck__stage--dragging': dragging }"
      :style="cardStyle"
      @pointerdown="onPointerDown"
    >
      <CandidateCard :candidate="props.candidate" :online="props.online" :my-tag-ids="props.myTagIds" />
    </div>

    <div v-if="props.candidate" class="swipe-deck__actions">
      <EmberActionButton
        class="swipe-deck__pass"
        variant="neutral"
        :size="56"
        label="不喜欢"
        :disabled="props.submitting"
        @click="decide('pass')"
      >
        <IconX :size="24" />
      </EmberActionButton>
      <EmberActionButton
        class="swipe-deck__like"
        variant="primary"
        :size="56"
        :label="likeLabel"
        :disabled="props.submitting || props.likeDisabled"
        @click="decide('like')"
      >
        <IconHeartFill :size="24" />
      </EmberActionButton>
    </div>
  </div>
</template>

<style scoped>
.swipe-deck {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-16);
  height: 100%;
  min-height: 0;
}
/* 卡片按可用高度定尺:宽高比锁 3:4,窗口矮就整体缩小 */
.swipe-deck__stage {
  flex: 1;
  min-height: 0;
  aspect-ratio: 3 / 4;
  max-width: 100%;
  cursor: grab;
}
.swipe-deck__stage:active {
  cursor: grabbing;
}
/* 拖拽中由行内 transform 接管:卡面自己的按压缩放要让位,否则两个 transform 打架 */
.swipe-deck__stage--dragging :deep(.candidate-card) {
  transform: none;
}
.swipe-deck__actions {
  display: flex;
  gap: var(--space-20);
  flex: none;
}
</style>
