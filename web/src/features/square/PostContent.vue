<script setup lang="ts">
import { computed, ref } from 'vue'

/** 回声里的动态与发布前预览共用同一份正文和图片布局。 */
const props = defineProps<{ text: string; images: string[] }>()

const imagesClass = computed(() => {
  const n = props.images.length
  if (n === 1) return 'post-card__images--1'
  if (n === 2) return 'post-card__images--2'
  return 'post-card__images--many'
})

/** 加载失败的图不显示破图,退成 `surface.sunken` 占位(§4「图片」行) */
const failedImages = ref<Record<number, boolean>>({})

function onImageError(index: number): void {
  failedImages.value = { ...failedImages.value, [index]: true }
}
</script>

<template>
  <p v-if="props.text" class="post-card__text">{{ props.text }}</p>
  <div v-if="props.images.length" class="post-card__images" :class="imagesClass">
    <template v-for="(url, i) in props.images" :key="i">
      <div v-if="failedImages[i]" class="post-card__image-fallback" aria-hidden="true" />
      <img
        v-else
        :src="url"
        alt=""
        class="post-card__image"
        @error="onImageError(i)"
      />
    </template>
  </div>
</template>

<style scoped>
.post-card__text {
  margin: 0;
  color: var(--color-text-primary);
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.post-card__images {
  display: grid;
  gap: var(--space-4);
}
.post-card__images--1 {
  grid-template-columns: 1fr;
}
.post-card__images--2 {
  grid-template-columns: 1fr 1fr;
}
.post-card__images--many {
  grid-template-columns: repeat(3, 1fr);
}
.post-card__image,
.post-card__image-fallback {
  width: 100%;
  aspect-ratio: 1;
  border-radius: var(--radius-sm);
  object-fit: cover;
}
/* 加载失败:surface.sunken 占位,不显示破图(§4「图片」行) */
.post-card__image-fallback {
  background-color: var(--color-surface-sunken);
}
.post-card__images--1 .post-card__image,
.post-card__images--1 .post-card__image-fallback {
  aspect-ratio: 4 / 3;
}
</style>
