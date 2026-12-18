<script setup lang="ts">
import { onMounted } from 'vue'
import { useVisitsStore } from '@/stores/visits'
import { PhEye } from '@phosphor-icons/vue'
import TopEntry from './TopEntry.vue'

const store = useVisitsStore()

onMounted(() => {
  store.loadCount().catch(() => {})
})
</script>

<template>
  <TopEntry label="谁看过我" :to="{ name: 'visits' }" :count="store.count">
    <PhEye :size="20" weight="fill" aria-hidden="true" />
  </TopEntry>
</template>
