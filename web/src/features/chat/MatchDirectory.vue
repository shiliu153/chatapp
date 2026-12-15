<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { parseApiError } from '@/api/error'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberDialog from '@/components/ember/EmberDialog.vue'
import EmberField from '@/components/ember/EmberField.vue'
import { useDiscoveryStore } from '@/stores/discovery'

const props = defineProps<{ initialQuery: string }>()
defineEmits<{ close: [] }>()
const store = useDiscoveryStore()
const query = ref(props.initialQuery)
const term = computed(() => query.value.trim().toLowerCase())
const error = ref('')
const loading = ref(false)
const results = computed(() => store.matches.filter((item) =>
  !term.value || item.nickname.toLowerCase().includes(term.value) || item.im_user_id === term.value,
))
const date = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium' })

// 浏览时按需翻页。输入关键词才继续读到末页,搜索词只在本地匹配。
let closed = false
async function load(reset = false) {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    await store.loadMatches(reset)
    while (!closed && term.value && store.matchesHasMore) await store.loadMatches()
  } catch (e) {
    error.value = parseApiError(e).message
  } finally {
    loading.value = false
  }
}

onMounted(() => load(true))
onUnmounted(() => { closed = true })
watch(term, (value) => {
  if (value && store.matchesHasMore && !error.value) void load()
})
</script>

<template>
  <EmberDialog title="我的配对" @close="$emit('close')">
    <EmberField
      v-model="query"
      placeholder="搜索配对昵称或完整聊天 ID"
      autocomplete="off"
    />
    <p v-if="error" class="directory__status" role="alert">
      {{ error }}
      <EmberButton variant="text" @click="load()">重试</EmberButton>
    </p>
    <p v-else class="directory__status" role="status">
      <template v-if="loading">正在查找配对…</template>
      <template v-else-if="!store.matches.length">还没有配对</template>
      <template v-else-if="!results.length">没找到符合条件的配对</template>
      <template v-else>共 {{ term ? results.length : store.matchesCount }} 人</template>
      <EmberButton v-if="query" variant="text" @click="query = ''">清空搜索</EmberButton>
    </p>
    <div class="directory__list">
      <RouterLink
        v-for="item in results"
        :key="item.user_id"
        class="directory__row"
        :to="{ name: 'chat', params: { peerId: item.im_user_id } }"
      >
        <EmberAvatar
          aria-hidden="true"
          :src="item.avatar_url"
          :name="item.nickname"
          :size="48"
        />
        <div>
          <strong>{{ item.nickname || '神秘人' }}</strong>
          <p class="directory__date">{{ date.format(new Date(item.matched_at)) }} 配对</p>
        </div>
      </RouterLink>
    </div>
    <EmberButton v-if="store.matchesHasMore && !loading && !error" variant="text" @click="load()">
      加载更多
    </EmberButton>
  </EmberDialog>
</template>

<style scoped>
.directory__status,
.directory__date {
  margin: 0;
  font-size: var(--font-size-caption);
  color: var(--color-text-secondary);
}
.directory__status {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: var(--size-touch-web);
}
.directory__list {
  overflow-y: auto;
  min-height: 0;
}
.directory__row {
  display: flex;
  align-items: center;
  gap: var(--space-12);
  padding: var(--space-8);
  border-radius: var(--radius-md);
  color: var(--color-text-primary);
  font-size: var(--font-size-body);
  text-decoration: none;
}
.directory__row:hover,
.directory__row:focus-visible {
  background-color: var(--color-surface-sunken);
}
</style>
