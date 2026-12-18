<script setup lang="ts">
import { computed, markRaw, type Component } from 'vue'
import EmberBadge from './EmberBadge.vue'

/**
 * 侧栏导航行(W-5.0 page spec §3.2 / §3.3 / §4):图标 + 标签 + 未读角标 + 选中态。
 * 供侧栏四个一级入口、底部「设置」与「我」复用;后续二级页的返回邻居
 * (`PhCaretLeft`)走同一个组件。
 *
 * 规范 §8.3 只给了「底栏胶囊」一种导航选中态,Web 侧栏按**最接近的语义复用同一组 token**
 * (page spec §3.3 的派生口径,不新增 token):
 * default 透明底 + `text.primary` 字 + `text.secondary` 图标 → hover `surface.sunken` →
 * active `brand.default` 12% 淡底 + 字 w600 `brand.default` + **Fill 图标**。
 *
 * 两处对 spec 的补充(都在实现里注明,不新增视觉取值):
 * 1. 图标字重:`@phosphor-icons/vue` 的同一枚组件用 `weight` prop 切 Regular / Fill,
 *    所以 `icon` 一个 prop 就够了,选中态由 `active` 自动换 `weight="fill"`。
 *    图标是装饰,统一 `aria-hidden="true"`(语义由行内文字 / `aria-label` 承担,§8.4)。
 * 2. 名为 `icon` 的插槽:底部「我」行要放 `EmberAvatar`(spec §4:头像 28 + 昵称),
 *    不是为了再造一个头像组件。
 */

const props = withDefaults(
  defineProps<{
    /** 路由 `name`(spec §2:路由表不动,一律传 name) */
    to: string
    /** 图标组件(`@phosphor-icons/vue` 的 `Ph*`;选中时自动换 `weight="fill"`) */
    icon?: Component
    /** 文案;图标-only 模式下不渲染,改由 `aria-label` / `title` 承担 */
    label: string
    active?: boolean
    /** 未读数:0 不渲染,`≥100` 显示「99+」 */
    badge?: number
    /** 与侧栏 `iconOnly` 同义:只渲染图标 + 角标圆点 */
    iconOnly?: boolean
  }>(),
  { icon: undefined, active: false, badge: 0, iconOnly: false },
)

// `markRaw`:组件对象不许被 Vue 包成响应式(否则 dev 会警告,且渲染开销变大)
const iconComponent = computed<Component | undefined>(() => {
  return props.icon ? markRaw(props.icon) : undefined
})

/**
 * 图标-only 模式下的可访问名:`title` 与 `aria-label` 同文案(spec §4),
 * 未读数以文字进入名字 —— 角标缩成圆点后没有数字了,读屏仍要听得到(spec §8.4
 * 「颜色不是唯一线索 / 未读带数字」)。
 */
const screenLabel = computed(() =>
  props.badge > 0 ? `${props.label},${props.badge} 条未读` : props.label,
)
</script>

<template>
  <RouterLink
    class="ember-nav-item"
    :class="{
      'ember-nav-item--active': props.active,
      'ember-nav-item--icon-only': props.iconOnly,
    }"
    :to="{ name: props.to }"
    :aria-current="props.active ? 'page' : undefined"
    :aria-label="props.iconOnly ? screenLabel : undefined"
    :title="props.iconOnly ? screenLabel : undefined"
  >
    <slot name="icon">
      <component
        :is="iconComponent"
        v-if="iconComponent"
        class="ember-nav-item__icon"
        :size="24"
        :weight="props.active ? 'fill' : 'regular'"
        aria-hidden="true"
      />
    </slot>
    <span v-if="!props.iconOnly" class="ember-nav-item__label">{{ props.label }}</span>
    <EmberBadge v-if="props.badge > 0" :count="props.badge" :dot="props.iconOnly" />
  </RouterLink>
</template>
