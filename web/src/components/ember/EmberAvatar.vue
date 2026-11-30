<script setup lang="ts">
import { computed } from 'vue'

/**
 * 纯展示头像(spec §8.2 / §8.3「头像」,W-5.2 page spec §3.2):发现页「我的配对」行、
 * W-5.3–5.6 的列表与资料页复用。**不含任何交互**,也不发起请求。
 *
 * 取值:
 * - 一律圆形;尺寸只允许 §8.2 的六档 28/32/40/48/56/96;
 * - 无图 = 昵称首字 + `surface.sunken` 底 + `text.secondary`(字号随尺寸缩放,小图不溢出);
 * - 在线点:`status.success` + 2px `surface.card` 描边,直径 11(32 及以下小场景 8),
 *   呼吸动画**只在 `prefers-reduced-motion: no-preference`** 下跑(§7.3 的循环动画例外);
 * - `glow`(新配对)= 2.5px `brand` 环 —— spec §8.2 明确是**光晕不是渐变环**。
 *
 * 读屏:头像自成一段语义(昵称 + 在线/新配对),首字与图片本身不再念(§8.4)。
 */
const props = withDefaults(
  defineProps<{
    /** 头像图;空 = 首字兜底 */
    src?: string | null
    /** 昵称:取首字,同时用于读屏 */
    name?: string
    /** §8.2 的六档尺寸 */
    size?: 28 | 32 | 40 | 48 | 56 | 96
    /** 显示在线点(§8.3「selected(在线)」) */
    online?: boolean
    /** 新配对环(§8.3「selected(新配对)」) */
    glow?: boolean
  }>(),
  { src: null, name: '', size: 40, online: false, glow: false },
)

/** 首字:用 `Array.from` 而不是 `[0]`,否则 emoji 昵称会被劈成半个代理对。 */
const initial = computed(() => {
  const trimmed = (props.name ?? '').trim()
  return trimmed ? (Array.from(trimmed)[0] ?? '?') : '?'
})

const hasImage = computed(() => typeof props.src === 'string' && props.src.length > 0)

/** 在线点直径:32 及以下是 8,其余 11(§8.3)。 */
const onlineSmall = computed(() => props.size <= 32)

/** 读屏名:昵称 + 状态;整段为空时不给 label(空圈没有可念的内容)。 */
const label = computed(() =>
  [props.name?.trim() ?? '', props.online ? '在线' : '', props.glow ? '新配对' : '']
    .filter(Boolean)
    .join('，'),
)

const style = computed(() => ({
  width: `${props.size}px`,
  height: `${props.size}px`,
}))
</script>

<template>
  <span
    class="ember-avatar"
    :class="[
      `ember-avatar--${props.size}`,
      { 'ember-avatar--online-small': onlineSmall, 'ember-avatar--glow': glow },
    ]"
    :style="style"
    :role="label ? 'img' : undefined"
    :aria-label="label || undefined"
  >
    <img
      v-if="hasImage"
      class="ember-avatar__img"
      :src="props.src as string"
      alt=""
    />
    <span v-else class="ember-avatar__initial" aria-hidden="true">{{ initial }}</span>
    <span v-if="online" class="ember-avatar__online" aria-hidden="true" />
  </span>
</template>
