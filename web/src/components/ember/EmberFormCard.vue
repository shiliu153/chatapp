<script setup lang="ts">
import Card from 'primevue/card'
import type { CardPassThroughOptions } from 'primevue/card'

/**
 * **通用表单卡壳**(登录 / 完善资料 / 想找的人 / 编辑资料 / 发动态共用;W-5.2–5.6 继续复用)。
 * 名字不带 Auth:它承载的是「一屏表单」这个形态,不是准入流程专有 —— 三个二级页
 * (`PreferencePage` / `ProfileEditPage` / `PostComposePage`)在 W-5.1 里就因为旧
 * `FormCard` 被删而直接换挂它(只换壳,内部视觉等各自页单迁)。
 *
 * 实现基座是 `primevue/card` 无样式模式,视觉在 `src/styles/ember-components.css`
 * (page spec §3.3 / §4:surface.card + radius.lg + elev.1 + 内边距 20,
 * 深色改 1px divider 描边、无阴影;卡片内纵向 gap 24)。
 *
 * `title` 走 `font-display`(Fraunces)+ display 字阶,`description` 走 body 15
 * `text.secondary`;`error` 是卡片内错误条(13 status.danger + 8% 淡底),
 * 不弹全局 Toast(spec §4 / §5:避免与表单错误重复播报)。
 */
withDefaults(
  defineProps<{
    title: string
    description?: string
    /** 全局失败文案:卡片内错误条,已填内容保留 */
    error?: string
  }>(),
  { description: '', error: '' },
)

/** 只带 class 的本地 pt:让全局内联常态值退位,交给 CSS(理由见 ember-components.css 头部)。 */
const pt: CardPassThroughOptions = {
  root: { class: 'ember-auth-card', style: {} },
  body: { class: 'ember-auth-card__body' },
  content: { class: 'ember-auth-card__content' },
}
</script>

<template>
  <div class="ember-auth-card-wrap">
    <Card unstyled :pt="pt">
      <template #title>
        <h1 class="ember-auth-card__title">{{ title }}</h1>
      </template>
      <template v-if="description" #subtitle>
        <p class="ember-auth-card__desc">{{ description }}</p>
      </template>
      <template #content>
        <p v-if="error" class="ember-auth-card__error" role="alert">{{ error }}</p>
        <slot />
      </template>
    </Card>
  </div>
</template>
