<script setup lang="ts">
/**
 * Phosphor `thumbs-down`(Fill 字重)。来源 https://phosphoricons.com,许可证 MIT,
 * **形状未改**:path 原样搬自 phosphor-icons/core 的 `assets/fill/thumbs-down-fill.svg`。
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
    <path d="M239.82,157l-12-96A24,24,0,0,0,204,40H32A16,16,0,0,0,16,56v88a16,16,0,0,0,16,16H75.06l37.78,75.58A8,8,0,0,0,120,240a40,40,0,0,0,40-40V184h56a24,24,0,0,0,23.82-27ZM72,144H32V56H72Z" />
  </svg>
</template>
