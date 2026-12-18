<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { parseApiError } from '@/api/error'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import EmberSettingsTile from '@/components/ember/EmberSettingsTile.vue'
import { PhCaretLeft } from '@phosphor-icons/vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import { useBlocksStore } from '@/stores/blocks'

/**
 * 黑名单(W-5.5b page spec §3.4「黑名单」/ §4 / §5)。
 *
 * 请求口径未改:首屏 `load(true)` 重置、翻页 `load()` 追加、「解除」走
 * `store.unblock`(幂等 DELETE)。昵称为空仍用「用户{id}」兜底。
 *
 * Ember 口径:一行一个 `EmberSettingsTile`(**`static`**:行内控件是「解除拉黑」按钮)
 * + `EmberAvatar` 40(§8.2 头像档位)+ 文字按钮「解除拉黑」;
 * 空态用 `EmberEmpty` 的**纯文案变体**(spec §5:手上没有「黑名单空」的插画,
 * 而规范禁止灰色图标占位 —— 所以只给标题 17/w600 + 说明 13)。
 */
const router = useRouter()
const store = useBlocksStore()
const scrolled = usePageScrolled()
const error = ref('')
const busyId = ref<number | null>(null)
const loading = ref(true)

/** 错误态插画:与 App 侧同一批 unDraw 导出物(见 public/illustrations/README.md) */
const ERROR_ART = {
  light: '/illustrations/chat_error_light.png',
  dark: '/illustrations/chat_error_dark.png',
}

const hasMore = computed(() => store.blocks.length < store.count)
/** 首屏失败(一行都没有)= 整块错误态;有行时的失败是「动作失败」,就地提示 */
const loadFailed = computed(() => Boolean(error.value) && store.blocks.length === 0)

onMounted(() => {
  void reload()
})

async function reload(): Promise<void> {
  error.value = ''
  loading.value = true
  try {
    await store.load(true)
  } catch (e) {
    error.value = parseApiError(e).message
  } finally {
    loading.value = false
  }
}

/** 二级页返回:直接打开链接时没有上一页,退回设置。 */
function goBack(): void {
  if (window.history.length > 1) void router.back()
  else void router.push({ name: 'settings' })
}

async function onUnblock(userId: number) {
  error.value = ''
  busyId.value = userId
  try {
    await store.unblock(userId)
  } catch (e) {
    error.value = parseApiError(e).message
  } finally {
    busyId.value = null
  }
}

async function loadMore() {
  try {
    await store.load()
  } catch (e) {
    error.value = parseApiError(e).message
  }
}
</script>

<template>
  <div class="blocks">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <button
        type="button"
        class="ember-page-header__back"
        aria-label="返回"
        @click="goBack"
      >
        <PhCaretLeft :size="22" aria-hidden="true" />
      </button>
      <h1 class="ember-page-header__title">黑名单</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="blocks__body">
      <p class="blocks__desc">被拉黑的人看不到你,也不能给你发消息</p>

      <!-- 首屏失败:错误形态 + 重试(spec §5) -->
      <EmberEmpty
        v-if="loadFailed"
        class="blocks__load-error"
        :illustration="ERROR_ART"
        title="黑名单没能加载出来"
        :description="error"
      >
        <EmberButton variant="primary" size="md" @click="reload">重试</EmberButton>
      </EmberEmpty>

      <!-- 空态:纯文案变体(spec §5;不给插画,也不拿灰色图标占位) -->
      <EmberEmpty
        v-else-if="!loading && store.blocks.length === 0"
        class="blocks__empty"
        title="黑名单是空的"
        description="在对方资料页可以拉黑"
      />

      <template v-else>
        <!-- 动作失败(解除没成功):行还在,后端文案就地提示 -->
        <p v-if="error" class="blocks__error" role="alert">{{ error }}</p>

        <ul class="ember-card blocks__list">
          <li v-for="item in store.blocks" :key="item.user_id" class="blocks__item">
            <EmberSettingsTile
              static
              :title="item.nickname || `用户${item.user_id}`"
            >
              <template #icon>
                <EmberAvatar :src="item.avatar_url" :name="item.nickname" :size="40" />
              </template>
              <EmberButton
                class="blocks__unblock"
                variant="text"
                size="md"
                :loading="busyId === item.user_id"
                @click="onUnblock(item.user_id)"
              >
                解除拉黑
              </EmberButton>
            </EmberSettingsTile>
          </li>
        </ul>

        <div v-if="hasMore" class="blocks__footer">
          <EmberButton
            class="blocks__more"
            variant="secondary"
            block
            @click="loadMore"
          >
            加载更多
          </EmberButton>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.blocks {
  display: flex;
  flex-direction: column;
  min-height: 100%;
  background-color: var(--color-surface-page);
}
/* 二级页内容区:水平内边距 20(规范 §9.4) */
.blocks__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  width: clamp(480px, 48%, 640px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-20);
}
.blocks__desc {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.blocks__error {
  margin: 0;
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
/* 行自带左右内边距,卡只负责圆角与层级 */
.blocks__list {
  display: flex;
  flex-direction: column;
  margin: 0;
  padding: 0;
  list-style: none;
  overflow: hidden;
}
.blocks__item {
  display: flex;
}
.blocks__footer {
  display: flex;
  justify-content: center;
}
</style>
