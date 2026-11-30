<script setup lang="ts">
/**
 * Phosphor `sign-out`(Regular 字重)。来源 https://phosphoricons.com,许可证 MIT,
 * **形状未改**:path 原样搬自 phosphor-icons/core 的 `assets/regular/sign-out.svg`。
 * 加新图标 / 换字重的做法见同目录 `README.md`;图标是装饰,语义由使用方的 `aria-label` 承担。
 */
const props = withDefaults(defineProps<{ size?: number }>(), { size: 20 })
</script>

<template>
  <svg
    xmlns="http://www.w3.org/2000/svg"
    viewBox="0 0 256 256"
    fill="currentColor"
    :width="props.size"
    :height="props.size"
    focusable="false"
    aria-hidden="true"
  >
    <path d="M120,216a8,8,0,0,1-8,8H48a8,8,0,0,1-8-8V40a8,8,0,0,1,8-8h64a8,8,0,0,1,0,16H56V208h56A8,8,0,0,1,120,216Zm109.66-93.66-40-40a8,8,0,0,0-11.32,11.32L204.69,120H112a8,8,0,0,0,0,16h92.69l-26.35,26.34a8,8,0,0,0,11.32,11.32l40-40A8,8,0,0,0,229.66,122.34Z" />
  </svg>
</template>
