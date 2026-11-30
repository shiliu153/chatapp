<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberChip from '@/components/ember/EmberChip.vue'
import { useDiscoveryStore } from '@/stores/discovery'

/**
 * 「我的配对」横向列表(W-5.2 page spec §3.5)。
 *
 * Ember 取值:标题 `subtitle` 17/w600;行内 `EmberAvatar` 48 + 昵称 `caption`;
 * 共同标签 = `EmberChip`(静态小号,不可点 —— 它是「我们有共同爱好」的线索,不是筛选器);
 * 「加载更多」= `EmberButton variant="text"`。
 *
 * 业务语义不动:peerId 用 `im_user_id`(`u9` 形式),分页走 `before` 游标。
 */
const store = useDiscoveryStore()
const busy = ref(false)

const hasMore = computed(() => store.matches.length < store.matchesCount)

onMounted(() => {
  store.loadMatches().catch(() => {})
})

async function loadMore() {
  busy.value = true
  try {
    await store.loadMatches()
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section v-if="store.matches.length" class="matches-list">
    <h2 class="matches-list__title">我的配对 · {{ store.matchesCount }}</h2>
    <div class="matches-list__row">
      <!-- peerId 用 im_user_id(u9 形式),与 App 的会话主键一致 -->
      <RouterLink
        v-for="match in store.matches"
        :key="match.user_id"
        class="matches-list__item"
        :to="{ name: 'chat', params: { peerId: match.im_user_id } }"
      >
        <EmberAvatar :src="match.avatar_url" :name="match.nickname" :size="48" />
        <span class="matches-list__name">{{ match.nickname || '神秘人' }}</span>
        <!-- 共同标签:最多 2 个 chip(discovery.md §3.3),没有就不占位 -->
        <span
          v-if="(match.shared_tags ?? []).length"
          class="matches-list__tags"
          :title="(match.shared_tags ?? []).map((tag) => tag.name).join('、')"
        >
          <EmberChip
            v-for="tag in (match.shared_tags ?? []).slice(0, 2)"
            :key="tag.id"
            class="matches-list__tag"
            as="span"
            size="sm"
          >
            {{ tag.name }}
          </EmberChip>
        </span>
      </RouterLink>
      <EmberButton
        v-if="hasMore"
        class="matches-list__more"
        variant="text"
        :loading="busy"
        @click="loadMore"
      >
        加载更多
      </EmberButton>
    </div>
  </section>
</template>

<style scoped>
.matches-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
}
.matches-list__title {
  margin: 0;
  color: var(--color-text-primary);
  font-size: var(--font-size-subtitle);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-subtitle);
}
.matches-list__row {
  display: flex;
  gap: var(--space-12);
  overflow-x: auto;
  padding-bottom: var(--space-4);
}
.matches-list__item {
  display: flex;
  flex: none;
  flex-direction: column;
  align-items: center;
  gap: var(--space-8);
  width: 72px;
}
.matches-list__name {
  max-width: 72px;
  overflow: hidden;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.matches-list__tags {
  display: flex;
  gap: var(--space-4);
  max-width: 72px;
  overflow: hidden;
}
.matches-list__tag {
  flex: none;
  white-space: nowrap;
}
/* 「加载更多」是文字按钮,纵向居中对齐到头像行的高度中点 */
.matches-list__more {
  flex: none;
  align-self: center;
}
</style>
