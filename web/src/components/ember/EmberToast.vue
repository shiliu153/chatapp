<script setup lang="ts">
/**
 * 轻量结果提示(W-5.6b page spec §3.2;spec §8.2 / §8.3「Toast」)。
 *
 * 取值全部落在 `.ember-toast`(`ember-components.css`):`overlay.scrim` 底 +
 * `overlay.on` 字 13 + `radius.md` + 底栏上方 12 + `spring.effects` 进出。
 *
 * **纯展示**:显不显示、显示多久都由 `useToast` 决定(`text` 空串即不渲染),所以
 * 「不堆叠」这条不需要组件自己维护队列 —— 一个调用点只有一份 `text`,新的 `show`
 * 直接顶替旧的。组件只负责「长什么样 + 怎么进出」。
 *
 * 读屏:`role="status"`(礼貌播报),文案就是全部内容,不加装饰性图标。
 */
defineProps<{
  /** 提示文案;空串 = 不渲染(淡出结束后 DOM 里不留节点) */
  text: string
}>()
</script>

<template>
  <Transition name="ember-toast">
    <p v-if="text" class="ember-toast" role="status">{{ text }}</p>
  </Transition>
</template>
