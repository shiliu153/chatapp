<script setup lang="ts">
/**
 * 一条 bot 回复下方的评价钮(点赞 / 点踩,issue 616)。
 *
 * 只出现在 **bot 会话里、且这一条能拿到 `turn_id`** 的时候 —— 判定在 `ChatPage`
 * (`feedbackFor`),本组件不自己找轮次:拿不到 id 就不渲染,绝不猜。
 *
 * 视觉按 Ember:
 * - 图标 Phosphor 16(`§6` 的 16 / 20 / 24 三档里最小的一档:它挂在气泡下面,不该抢正文视线),
 *   **未评 Regular / 已评 Fill**;
 * - 选中态取 `brand.default`,未评取 `text.tertiary`(两级中性色阶);
 * - 热区 `--size-touch-web`(44,§8.4 Web 最小触控),与输入栏三个图标入口同口径。
 *
 * 无障碍(issue 616 验收口径):
 * - 两个按钮都有 `aria-label`(「这条回复有帮助」/「这条回复没帮助」);
 * - 选中态**不能只靠颜色**:同时给 `aria-pressed`(读屏可读)、Fill 图标(形状不同)与
 *   `brand.default`(颜色)—— 三条线索,缺一条都还有人分辨不出来(§8.4);
 * - 提交中不用 `disabled`(那会吞掉点击,用户点了没反应):用 `aria-disabled` + 事件里早退,
 *   与踩坑手册「置灰别用 disabled」同口径。
 */
import IconThumbsDown from '@/components/icons/IconThumbsDown.vue'
import IconThumbsDownFill from '@/components/icons/IconThumbsDownFill.vue'
import IconThumbsUp from '@/components/icons/IconThumbsUp.vue'
import IconThumbsUpFill from '@/components/icons/IconThumbsUpFill.vue'

const props = withDefaults(
  defineProps<{
    /** 我给的评价;`null` = 还没评过 */
    rating?: 'up' | 'down' | null
    /** 提交中(按钮不再响应点击,但不置 `disabled`) */
    busy?: boolean
  }>(),
  { rating: null, busy: false },
)
const emit = defineEmits<{ rate: [rating: 'up' | 'down'] }>()

function onClick(next: 'up' | 'down'): void {
  if (props.busy) return
  emit('rate', next)
}
</script>

<template>
  <div
    class="bot-feedback"
    :class="{ 'bot-feedback--busy': props.busy }"
    role="group"
    aria-label="这条回复有帮助吗"
  >
    <button
      type="button"
      class="bot-feedback__btn"
      :class="{ 'bot-feedback__btn--on': props.rating === 'up' }"
      aria-label="这条回复有帮助"
      :aria-pressed="props.rating === 'up'"
      :aria-disabled="props.busy"
      data-test="bot-feedback-up"
      @click="onClick('up')"
    >
      <IconThumbsUpFill v-if="props.rating === 'up'" :size="16" />
      <IconThumbsUp v-else :size="16" />
    </button>
    <button
      type="button"
      class="bot-feedback__btn"
      :class="{ 'bot-feedback__btn--on': props.rating === 'down' }"
      aria-label="这条回复没帮助"
      :aria-pressed="props.rating === 'down'"
      :aria-disabled="props.busy"
      data-test="bot-feedback-down"
      @click="onClick('down')"
    >
      <IconThumbsDownFill v-if="props.rating === 'down'" :size="16" />
      <IconThumbsDown v-else :size="16" />
    </button>
  </div>
</template>

<style scoped>
.bot-feedback {
  display: inline-flex;
  align-items: center;
  gap: var(--space-4);
}
/* 热区 44(§8.4),图标本体 16;上下各留一点负外边距,免得把会话的行距撑开一整格 */
.bot-feedback__btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: var(--size-touch-web);
  height: var(--size-touch-web);
  margin-block: calc(var(--space-8) * -1);
  padding: 0;
  border: none;
  border-radius: var(--radius-pill);
  background: none;
  color: var(--color-text-tertiary);
  cursor: pointer;
  transition: color var(--ember-duration-fast) var(--ember-ease-fast);
}
.bot-feedback__btn:hover {
  color: var(--color-text-secondary);
}
/* 选中:颜色 + Fill 图标 + aria-pressed 三条线索一起给(§8.4) */
.bot-feedback__btn--on,
.bot-feedback__btn--on:hover {
  color: var(--color-brand-default);
}
.bot-feedback__btn:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
.bot-feedback--busy .bot-feedback__btn {
  cursor: default;
  opacity: 0.6;
}
</style>
