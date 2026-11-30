<script setup lang="ts">
/**
 * Phosphor `x`(Regular 字重)。来源 https://phosphoricons.com,许可证 MIT,
 * **形状未改**:path 原样搬自 phosphor-icons/core 的 `assets/regular/x.svg`。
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
    <path d="M205.66,194.34a8,8,0,0,1-11.32,11.32L128,139.31,61.66,205.66a8,8,0,0,1-11.32-11.32L116.69,128,50.34,61.66A8,8,0,0,1,61.66,50.34L128,116.69l66.34-66.35a8,8,0,0,1,11.32,11.32L139.31,128Z" />
  </svg>
</template>
