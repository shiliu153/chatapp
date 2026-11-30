<script setup lang="ts">
/**
 * Phosphor `user`(Regular 字重)。来源 https://phosphoricons.com,许可证 MIT,
 * **形状未改**:path 原样搬自 phosphor-icons/core 的 `assets/regular/user.svg`。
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
    <path d="M230.92,212c-15.23-26.33-38.7-45.21-66.09-54.16a72,72,0,1,0-73.66,0C63.78,166.78,40.31,185.66,25.08,212a8,8,0,1,0,13.85,8c18.84-32.56,52.14-52,89.07-52s70.23,19.44,89.07,52a8,8,0,1,0,13.85-8ZM72,96a56,56,0,1,1,56,56A56.06,56.06,0,0,1,72,96Z" />
  </svg>
</template>
