<script setup lang="ts">
/**
 * Phosphor `user`(Fill 字重)。来源 https://phosphoricons.com,许可证 MIT,
 * **形状未改**:path 原样搬自 phosphor-icons/core 的 `assets/fill/user-fill.svg`。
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
    <path d="M230.93,220a8,8,0,0,1-6.93,4H32a8,8,0,0,1-6.92-12c15.23-26.33,38.7-45.21,66.09-54.16a72,72,0,1,1,73.66,0c27.39,8.95,50.86,27.83,66.09,54.16A8,8,0,0,1,230.93,220Z" />
  </svg>
</template>
