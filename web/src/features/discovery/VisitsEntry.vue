<script setup lang="ts">
import { onMounted } from 'vue'
import { useVisitsStore } from '@/stores/visits'
import IconEyeFill from '@/components/icons/IconEyeFill.vue'
import TopEntry from './TopEntry.vue'

const store = useVisitsStore()

onMounted(() => {
  store.loadCount().catch(() => {})
})
</script>

<template>
  <TopEntry label="谁看过我" :to="{ name: 'visits' }" :count="store.count">
    <IconEyeFill :size="20" />
  </TopEntry>
</template>
