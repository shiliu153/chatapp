<script setup lang="ts">
/**
 * 聊天记录搜索页(W-5.4a 迁移 Ember)。**搜索逻辑与分页一行未改**:
 * 300ms 防抖、`20` 条一页、用最后一条 `msgId` 作游标、过期响应丢弃(seq)—— 全部原样。
 *
 * Ember 口径(W-5.4 page spec §3.3「搜索页」/ §5):
 * - 顶栏是二级页 shell(§9.4):返回图标 22 + 热区 44,搜索框 `EmberField` + 放大镜前缀;
 * - 结果行与会话行同一口径:头像 48、名字 `body` w600、片段 `caption` 13、时间 `micro` 11;
 * - **命中词高亮 `brand.default`**(不是黄底高亮),`<mark>` 只承载颜色,文本仍先转义(防 XSS);
 * - 空 / 错误 / 骨架:错误态 `EmberEmpty`(`chat_error` 插画 + 重试),骨架形状按结果行。
 */
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import EmberField from '@/components/ember/EmberField.vue'
import IconCaretLeft from '@/components/icons/IconCaretLeft.vue'
import IconMagnifyingGlass from '@/components/icons/IconMagnifyingGlass.vue'
import { useChatStore } from '@/stores/chat'
import type { ImSearchHit } from '@/im/types'

/** 搜索失败用 `chat_error` 插画(与会话列表共用同一张,与 App 侧同批导出物) */
const FAILED_ART = {
  light: '/illustrations/chat_error_light.png',
  dark: '/illustrations/chat_error_dark.png',
}

const router = useRouter()
const store = useChatStore()

const keyword = ref('')
const hits = ref<ImSearchHit[]>([])
const loading = ref(false)
const hasMore = ref(false)
const error = ref('')
const searched = ref(false)

/** 搜索框的组件实例:挂载后把焦点放进真输入框(等价于原来的 `autofocus`) */
const field = ref<{ $el?: HTMLElement } | null>(null)

let debounceTimer: ReturnType<typeof setTimeout> | undefined
let requestSeq = 0

watch(keyword, (value) => {
  clearTimeout(debounceTimer)
  const trimmed = value.trim()
  if (!trimmed) {
    hits.value = []
    error.value = ''
    hasMore.value = false
    loading.value = false
    searched.value = false
    return
  }
  debounceTimer = setTimeout(() => run(trimmed), 300)
})

onMounted(() => {
  // `EmberField` 自己不带 autofocus:输入框是它的子节点,焦点要靠页面在挂载后放进去
  field.value?.$el?.querySelector('input')?.focus()
})

onUnmounted(() => clearTimeout(debounceTimer))

async function run(kw: string, append = false): Promise<void> {
  const seq = ++requestSeq
  loading.value = true
  error.value = ''
  searched.value = true
  try {
    const result = await store.searchMessages(
      kw,
      20,
      append && hits.value.length ? hits.value[hits.value.length - 1].msgId : undefined,
    )
    if (seq !== requestSeq) return // 丢弃过期响应
    hits.value = append ? [...hits.value, ...result.items] : result.items
    hasMore.value = result.hasMore
  } catch (e) {
    if (seq !== requestSeq) return
    error.value = e instanceof Error ? e.message : '搜索失败'
  } finally {
    if (seq === requestSeq) loading.value = false
  }
}

function loadMore(): void {
  if (!loading.value && hasMore.value) void run(keyword.value.trim(), true)
}

function open(hit: ImSearchHit): void {
  void router.push({
    name: 'chat',
    params: { peerId: hit.peerId },
    query: { focus: hit.msgId },
  })
}

/** 返回会话列表(路由 name 不变,不新增历史条目 —— 搜索页是从列表推上来的) */
function goBack(): void {
  void router.push({ name: 'chats' })
}

/** HTML 转义(防 XSS)。 */
function escapeHtml(text: string): string {
  return text
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
}

/** 片段高亮:文本与关键词都先转义 HTML,关键词再转义正则元字符,最后包 <mark>。 */
function highlight(text: string): string {
  const kw = keyword.value.trim()
  const escaped = escapeHtml(text)
  if (!kw) return escaped
  const safeKw = escapeHtml(kw).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return escaped.replace(new RegExp(safeKw, 'gi'), (m) => `<mark>${m}</mark>`)
}

function timeOf(timestamp: number): string {
  const date = new Date(timestamp)
  const now = new Date()
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate()
  if (sameDay) {
    return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
  }
  return `${date.getMonth() + 1}-${date.getDate()}`
}
</script>

<template>
  <section class="search">
    <header class="search__head">
      <button
        type="button"
        class="search__back"
        aria-label="返回对话"
        title="返回对话"
        @click="goBack"
      >
        <IconCaretLeft :size="22" />
      </button>
      <EmberField
        ref="field"
        v-model="keyword"
        class="search__field"
        type="text"
        label="搜索聊天记录"
        placeholder="搜索聊天记录"
      >
        <template #prefix><IconMagnifyingGlass :size="20" /></template>
      </EmberField>
    </header>

    <!-- 骨架:形状按结果行(圆头像 + 名字 + 片段) -->
    <div v-if="loading && hits.length === 0" class="search__loading" aria-hidden="true">
      <div v-for="n in 3" :key="n" class="search__skeleton ember-skeleton">
        <span class="search__skeleton-avatar" />
        <span class="search__skeleton-lines">
          <span class="search__skeleton-line search__skeleton-line--short" />
          <span class="search__skeleton-line" />
        </span>
      </div>
    </div>

    <EmberEmpty
      v-else-if="error && hits.length === 0"
      class="search__error"
      :illustration="FAILED_ART"
      :title="error"
    >
      <EmberButton class="search__retry" variant="primary" @click="run(keyword.trim())">
        重试
      </EmberButton>
    </EmberEmpty>

    <!-- 无结果只给一句话(spec §5:这里不用插画,结果是「查过了、没有」而不是空场景) -->
    <p v-else-if="searched && hits.length === 0" class="search__nothing">没有找到相关消息</p>

    <template v-else-if="hits.length">
      <ul class="search__list">
        <li v-for="hit in hits" :key="hit.msgId">
          <button
            type="button"
            class="search__hit"
            :data-msg-id="hit.msgId"
            @click="open(hit)"
          >
            <EmberAvatar :src="hit.peerAvatar" :name="hit.peerName || hit.peerId" :size="48" />
            <span class="search__main">
              <span class="search__name">{{ hit.peerName || hit.peerId }}</span>
              <!-- eslint-disable-next-line vue/no-v-html -- 内容已先转义,只包 <mark> -->
              <span class="search__snippet" v-html="highlight(hit.text)" />
            </span>
            <span class="search__time">{{ timeOf(hit.timestamp) }}</span>
          </button>
        </li>
      </ul>
      <div class="search__footer">
        <EmberButton
          v-if="hasMore"
          class="search__more"
          variant="secondary"
          :loading="loading"
          @click="loadMore"
        >
          加载更多
        </EmberButton>
      </div>
    </template>

    <p v-else class="search__hint">输入关键词,找回你们聊过的内容</p>
  </section>
</template>

<style scoped>
.search {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
  height: 100vh;
  min-height: 0;
  padding: var(--space-16) var(--space-20); /* 二级页:水平内边距 20(spec §9.4) */
}
/* 顶栏:返回 22 + 搜索框(§9.4 二级页 shell) */
.search__head {
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--space-8);
}
.search__back {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: var(--size-touch-web);
  height: var(--size-touch-web);
  padding: 0;
  border: none;
  border-radius: var(--radius-pill);
  background-color: transparent;
  color: var(--color-text-secondary);
  cursor: pointer;
  transition:
    background-color var(--ember-duration-fast) var(--ember-ease-fast),
    color var(--ember-duration-fast) var(--ember-ease-fast);
}
.search__back:hover {
  background-color: var(--color-surface-sunken);
  color: var(--color-text-primary);
}
.search__back:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
.search__field {
  flex: 1;
  min-width: 0;
}
.search__loading {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}
.search__skeleton {
  display: flex;
  align-items: center;
  gap: var(--space-12);
  padding: var(--space-12);
  border-radius: var(--radius-md);
  background-color: var(--color-surface-card);
}
.search__skeleton-avatar {
  flex: none;
  width: var(--space-40);
  height: var(--space-40);
  border-radius: var(--radius-pill);
  background-color: var(--color-surface-sunken);
}
.search__skeleton-lines {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: var(--space-8);
}
.search__skeleton-line {
  height: var(--space-12);
  border-radius: var(--radius-xs);
  background-color: var(--color-surface-sunken);
}
.search__skeleton-line--short {
  width: 40%;
}
.search__nothing,
.search__hint {
  margin: 0;
  padding: var(--space-24);
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  text-align: center;
}
.search__list {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  margin: 0;
  padding: 0;
  overflow-y: auto;
  border-radius: var(--radius-lg);
  background-color: var(--color-surface-card);
  list-style: none;
}
/* 结果行与会话行同一口径:行间 `border.divider` 分隔线,按压 `surface.sunken` */
.search__list > li + li {
  border-top: 1px solid var(--color-border-divider);
}
.search__hit {
  display: flex;
  align-items: center;
  gap: var(--space-12);
  width: 100%;
  padding: var(--space-12);
  border: none;
  background-color: transparent;
  color: inherit;
  text-align: left;
  cursor: pointer;
  transition: background-color var(--ember-duration-fast) var(--ember-ease-fast);
}
.search__hit:hover {
  background-color: var(--color-surface-sunken);
}
.search__hit:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: calc(-1 * (var(--ember-focus-ring-width) + var(--space-4)));
}
.search__main {
  display: flex;
  flex: 1;
  min-width: 0;
  flex-direction: column;
  gap: var(--space-4);
}
.search__name {
  overflow: hidden;
  color: var(--color-text-primary);
  font-size: var(--font-size-body);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-body);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.search__snippet {
  overflow: hidden;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 命中词:brand.default 加粗,**不铺黄底**(§3.3「命中词高亮 brand.default」) */
.search__snippet :deep(mark) {
  background: transparent;
  color: var(--color-brand-default);
  font-weight: var(--font-weight-semibold);
}
.search__time {
  flex: none;
  color: var(--color-text-tertiary);
  font-size: var(--font-size-micro);
  line-height: var(--font-line-height-micro);
}
.search__footer {
  display: flex;
  justify-content: center;
}
</style>
