<script setup lang="ts">
import { onMounted } from 'vue'
import { useLikesStore } from '@/stores/likes'
import { PhHeart } from '@phosphor-icons/vue'
import TopEntry from './TopEntry.vue'

const store = useLikesStore()

onMounted(() => {
  store.loadCount().catch(() => {})
})
</script>

<template>
  <TopEntry label="喜欢我的人" :to="{ name: 'likes' }" :count="store.count">
    <PhHeart :size="20" weight="fill" aria-hidden="true" />
  </TopEntry>
</template>
