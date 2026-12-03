<script setup lang="ts">
import { computed } from 'vue'

/**
 * 空态 / 错误态(spec §8.3「空态」,W-5.2 page spec §3.2 / §5):插画 + 标题 + 说明 +
 * 可选主按钮插槽。W-5.3–5.6 复用。
 *
 * **禁止灰色图标占位**(§6 / §8.3):所以有插画时收的是 `<img>` 的两个 src
 * (浅 / 深)而不是图标组件 —— 逼调用方拿一张 unDraw 导出物,而不是顺手塞个灰色图标。
 *
 * 明暗两份图由 CSS 切(`.ember-empty__art--light` / `--dark`),两条路径与
 * `tokens.generated.css` 同构:显式 `[data-theme]` 优先,其次系统偏好。
 * 理由见 `public/illustrations/README.md`「页面怎么选图」。
 *
 * **纯文案变体**(`illustration` 省略,W-5.5b page spec §5「黑名单为空」那格):
 * 只出「标题 17/w600 + 说明 13」,不给插画也不给占位图形 —— 手上没有那张导出物时,
 * 硬塞一个灰色图标才是违规;规范也给了这条出口(§8.3「空态」只要求有插画与没有插画
 * 两种形态里,我们选后者并把「禁止灰色图标占位」守住)。判据落在 `.ember-empty--plain`:
 * 这类空态的语义全在文案上,读屏顺序不变。
 */
const props = withDefaults(
  defineProps<{
    /** 插画的两份 src(明 / 暗);省略 = 纯文案变体(不给插画,也不许拿图标顶替) */
    illustration?: { light: string; dark: string }
    /** 标题(17 / w600) */
    title: string
    /** 说明(13 / `text.secondary`) */
    description?: string
  }>(),
  { illustration: undefined, description: '' },
)

/** 有插画才渲染 `<span class="ember-empty__art">`;否则走纯文案变体。 */
const hasArt = computed(() => Boolean(props.illustration))
</script>

<template>
  <div class="ember-empty" :class="{ 'ember-empty--plain': !hasArt }">
    <span v-if="hasArt" class="ember-empty__art">
      <img
        class="ember-empty__art-img ember-empty__art--light"
        :src="props.illustration?.light"
        alt=""
      />
      <img
        class="ember-empty__art-img ember-empty__art--dark"
        :src="props.illustration?.dark"
        alt=""
      />
    </span>
    <p class="ember-empty__title">{{ title }}</p>
    <p v-if="description" class="ember-empty__desc">{{ description }}</p>
    <div v-if="$slots.default" class="ember-empty__action"><slot /></div>
  </div>
</template>
