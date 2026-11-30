<script setup lang="ts">
import { onMounted } from 'vue'
import { useLikesStore } from '@/stores/likes'
import IconHeartFill from '@/components/icons/IconHeartFill.vue'
import TopEntry from './TopEntry.vue'

const store = useLikesStore()

onMounted(() => {
  store.loadCount().catch(() => {})
})
</script>

<template>
  <TopEntry label="喜欢我的人" :to="{ name: 'likes' }" :count="store.count">
    <IconHeartFill :size="20" />
  </TopEntry>
</template>
