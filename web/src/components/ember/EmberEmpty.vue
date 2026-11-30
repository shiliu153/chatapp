<script setup lang="ts">
/**
 * 空态 / 错误态(spec §8.3「空态」,W-5.2 page spec §3.2 / §5):插画 + 标题 + 说明 +
 * 可选主按钮插槽。W-5.3–5.6 复用。
 *
 * **禁止灰色图标占位**(§6 / §8.3):所以插画是必填项,而且收的是 `<img>` 的两个 src
 * (浅 / 深)而不是图标组件 —— 逼调用方拿一张 unDraw 导出物,而不是顺手塞个灰色图标。
 *
 * 明暗两份图由 CSS 切(`.ember-empty__art--light` / `--dark`),两条路径与
 * `tokens.generated.css` 同构:显式 `[data-theme]` 优先,其次系统偏好。
 * 理由见 `public/illustrations/README.md`「页面怎么选图」。
 */
withDefaults(
  defineProps<{
    /** 插画的两份 src(明 / 暗);见 `web/public/illustrations/` */
    illustration: { light: string; dark: string }
    /** 标题(17 / w600) */
    title: string
    /** 说明(13 / `text.secondary`) */
    description?: string
  }>(),
  { description: '' },
)
</script>

<template>
  <div class="ember-empty">
    <span class="ember-empty__art">
      <img class="ember-empty__art-img ember-empty__art--light" :src="illustration.light" alt="" />
      <img class="ember-empty__art-img ember-empty__art--dark" :src="illustration.dark" alt="" />
    </span>
    <p class="ember-empty__title">{{ title }}</p>
    <p v-if="description" class="ember-empty__desc">{{ description }}</p>
    <div v-if="$slots.default" class="ember-empty__action"><slot /></div>
  </div>
</template>
