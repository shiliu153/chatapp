<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { parseApiError } from '@/api/error'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberChip from '@/components/ember/EmberChip.vue'
import EmberEmpty from '@/components/ember/EmberEmpty.vue'
import EmberSettingsTile from '@/components/ember/EmberSettingsTile.vue'
import EmberSwitch from '@/components/ember/EmberSwitch.vue'
import EmberToast from '@/components/ember/EmberToast.vue'
import { PhCaretLeft } from '@phosphor-icons/vue'
import { useToast } from '@/composables/useToast'
import { usePageScrolled } from '@/composables/usePageScrolled'
import { useBotStore } from '@/stores/bot'
import ClearMemoriesDialog from './ClearMemoriesDialog.vue'
import { formatMemoryDate, memoryKindLabel } from './memory'

/**
 * 「Ta 的记忆」二级页(P2 / T14;page spec `2026-12-06-bot-pages-spec.md` §4)。
 *
 * 结构自上而下(§4.1):开关行「让 Ta 记住我」→ 记忆列表(类型 chip + 正文 + 日期 + 删除)
 * → 底部「清空全部记忆」(Dialog 二次确认)→「加载更多」(游标分页,**不做无限滚动**)。
 *
 * 三条容易做错的地方:
 * 1. **关掉开关不隐藏列表**(设计稿 §6.6):关了只是不再产生新记忆,已有记忆仍可见、仍可删;
 * 2. **删一条不弹 Toast**(§4.2):行淡出消失本身就是反馈,再弹一条是噪音;
 * 3. **加载更多失败不清空已加载的行**:翻页失败只落一行错误,已经看到的内容不该消失。
 *
 * 二级页 shell 走 §9.4:顶栏高 52(返回 22 + 标题 17/w600 居中)、内容水平内边距 20。
 * 页面只碰 store,不直接调 `http`(既有纪律);取值全部来自 token(stylelint 会拦裸值)。
 */
const router = useRouter()
const store = useBotStore()
const scrolled = usePageScrolled()
const toast = useToast(2000)

const clearOpen = ref(false)
const clearError = ref('')
/** 开关 / 删除 / 清空共用一个错误条:它们都是「动作失败」而不是「页面加载失败」 */
const actionError = ref('')

/** 关掉记忆后列表照旧(§4.1 第 1 条),开关的值 `null` 表示还没读回来 */
const memoryEnabled = computed(() => store.memoryEnabled === true)
/** 首屏(含骨架期)之外,列表为空且没有错误 → 空态 */
const showEmpty = computed(
  () => !store.memoriesLoading && !store.memoriesError && store.memories.length === 0,
)
/** 还没绑定时给的是「先去认识 Ta」,不是错误(§4.2 之外的那一格) */
const showNotBound = computed(() => store.notBound)

onMounted(() => {
  void reload()
})

/**
 * 首屏 / 重试:拉记忆列表 + 读开关当前值。
 *
 * 读开关用 `store.loadBindingState()`(只读的 `GET /bots/binding`,见 `api/bots.ts::getBinding`)。
 * 没有绑定时它自己按 `40304` 走未绑定分支(`notBound`),不弹错误;其它失败也不影响列表 ——
 * 开关留在「未知」(`null`),页面按关渲染,用户点一下就会把真值写回去。
 */
async function reload(): Promise<void> {
  actionError.value = ''
  await Promise.all([
    store.loadMemories(true),
    store.loadBindingState().catch(() => {}),
  ])
}

/** 二级页返回:直接打开链接时没有上一页,退回设置。 */
function goBack(): void {
  if (window.history.length > 1) void router.back()
  else void router.push({ name: 'settings' })
}

/** 开关:乐观切态由 store 负责,失败在这里落一行文案(开关自动回滚)。 */
async function onToggleMemory(next: boolean): Promise<void> {
  actionError.value = ''
  try {
    await store.setMemoryEnabled(next)
  } catch (e) {
    actionError.value = parseApiError(e).message
  }
}

/** 删一条:成功后行淡出消失,**不弹 Toast**(§4.2) */
async function onDelete(id: string): Promise<void> {
  actionError.value = ''
  try {
    await store.removeMemory(id)
  } catch (e) {
    actionError.value = parseApiError(e).message
  }
}

async function onClear(): Promise<void> {
  clearError.value = ''
  try {
    await store.clearAllMemories()
  } catch (e) {
    clearError.value = parseApiError(e).message
    return
  }
  clearOpen.value = false
  toast.show('已清空')
}

async function onLoadMore(): Promise<void> {
  actionError.value = ''
  await store.loadMoreMemories()
  if (store.memoriesError) actionError.value = store.memoriesError
}
</script>

<template>
  <div class="memories">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <button
        type="button"
        class="ember-page-header__back"
        aria-label="返回"
        @click="goBack"
      >
        <PhCaretLeft :size="22" aria-hidden="true" />
      </button>
      <h1 class="ember-page-header__title">Ta 的记忆</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="memories__body">
      <!-- 开关行:行内控件是开关 → 外壳 static(否则 button 套 input),标签由行标题承担 -->
      <nav v-if="!showNotBound" class="ember-card memories__switch-card" aria-label="记忆开关">
        <EmberSettingsTile
          static
          title="让 Ta 记住我"
          subtitle="关掉后不再记住新的事,已有的记忆还在"
        >
          <EmberSwitch
            class="memories__switch"
            data-test="memories-switch"
            :model-value="memoryEnabled"
            label="让 Ta 记住我"
            hide-label
            :busy="store.memorySaving"
            @update:model-value="onToggleMemory"
          />
        </EmberSettingsTile>
      </nav>

      <!-- 动作失败(开关 / 删除 / 清空):行还在,文案就近提示 -->
      <p v-if="actionError" class="memories__error" role="alert">{{ actionError }}</p>

      <!-- 首屏加载:3 行骨架(surface.sunken + 呼吸,§4.2) -->
      <div v-if="store.memoriesLoading" class="ember-card memories__skeleton-card" aria-hidden="true">
        <span
          v-for="index in 3"
          :key="index"
          class="memories__skeleton-row ember-skeleton"
        />
      </div>

      <!-- 还没有绑定(40304):给一句话 + 回发现页,不是错误态 -->
      <EmberEmpty
        v-else-if="showNotBound"
        class="memories__empty"
        title="还没有和 Ta 开始聊"
        description="去「遇见」点一下卡片,就能认识一位愿意听你说话的人"
      >
        <EmberButton
          variant="primary"
          @click="router.push({ name: 'discovery' })"
        >
          去遇见
        </EmberButton>
      </EmberEmpty>

      <!-- 错误 / 503:卡片内错误态 + 重试(§4.2) -->
      <div v-else-if="store.memoriesError && store.memories.length === 0" class="ember-card memories__load-error">
        <p class="memories__error">{{ store.memoriesError }}</p>
        <EmberButton variant="text" data-test="memories-retry" @click="reload">重试</EmberButton>
      </div>

      <!-- 空态(§4.2):纯文案变体 —— 手上没有「记忆空」的插画,规范禁止灰色图标占位 -->
      <EmberEmpty
        v-else-if="showEmpty"
        class="memories__empty"
        title="还没有记住什么"
        description="多聊几句,Ta 会慢慢记住你在意的事"
      />

      <template v-else>
        <!-- 列表:删一条时该行按 spring.fast 淡出(§4.2);列表本身就是反馈,不弹 Toast -->
        <TransitionGroup tag="ul" name="memories-row" class="ember-card memories__list">
          <li
            v-for="item in store.memories"
            :key="item.id"
            class="memories__row"
            data-test="memories-row"
          >
            <div class="memories__row-head">
              <EmberChip as="span" size="sm">{{ memoryKindLabel(item.kind) }}</EmberChip>
              <span v-if="formatMemoryDate(item.created_at)" class="memories__date">
                {{ formatMemoryDate(item.created_at) }}
              </span>
            </div>
            <p class="memories__content">{{ item.content }}</p>
            <div class="memories__row-actions">
              <!-- 删除中:该行右侧换 16 转圈,行不可点(§4.2) -->
              <span
                v-if="store.busyMemoryId === item.id"
                class="memories__spinner"
                data-test="memories-row-busy"
                aria-hidden="true"
              />
              <button
                v-else
                type="button"
                class="memories__delete"
                data-test="memories-delete"
                :aria-label="`删除这条记忆:${item.content}`"
                @click="onDelete(item.id)"
              >
                删除
              </button>
            </div>
          </li>
        </TransitionGroup>

        <!-- 分页:底部「加载更多」,用 next_cursor;不做无限滚动(§4.1 第 4 条) -->
        <div v-if="store.hasMoreMemories" class="memories__footer">
          <EmberButton
            variant="secondary"
            block
            :loading="store.memoriesLoadingMore"
            data-test="memories-more"
            @click="onLoadMore"
          >
            加载更多
          </EmberButton>
        </div>

        <!-- 清空:危险文字按钮 + Dialog 二次确认(带图标 + 明确动词「清空」) -->
        <div class="memories__danger">
          <EmberButton
            variant="text"
            class="memories__clear"
            data-test="memories-clear"
            @click="clearOpen = true"
          >
            清空全部记忆
          </EmberButton>
        </div>
      </template>
    </div>

    <ClearMemoriesDialog
      :open="clearOpen"
      :busy="store.clearing"
      :error="clearError"
      @close="clearOpen = false"
      @confirm="onClear"
    />

    <EmberToast :text="toast.text.value" />
  </div>
</template>

<style scoped>
.memories {
  display: flex;
  flex-direction: column;
  min-height: 100%;
  background-color: var(--color-surface-page);
}
/* 二级页内容区:水平内边距 20(规范 §9.4) */
.memories__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  width: clamp(480px, 48%, 640px);
  max-width: 100%;
  margin: 0 auto;
  padding: var(--space-20);
}
/* 行自带左右内边距,卡只负责圆角与层级 */
.memories__switch-card {
  padding: 0;
  overflow: hidden;
}
.memories__switch {
  margin-right: var(--space-16);
}
.memories__error {
  margin: 0;
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.memories__load-error {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--space-8);
}
.memories__skeleton-card {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
}
.memories__skeleton-row {
  height: var(--space-40);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface-sunken);
}
.memories__empty {
  margin-block: var(--space-24);
}
.memories__list {
  display: flex;
  flex-direction: column;
  margin: 0;
  padding: 0;
  list-style: none;
}
.memories__row {
  display: flex;
  flex-direction: column;
  gap: var(--space-8);
  padding: var(--space-16) var(--space-20);
  border-bottom: 1px solid var(--color-border-divider);
}
.memories__row:last-child {
  border-bottom: 0;
}
.memories__row-head {
  display: flex;
  align-items: center;
  gap: var(--space-8);
}
.memories__date {
  /* page spec §4.1 写 12:Ember 字阶没有 12 档,时间戳一律取 `micro` 11
     (与聊天时间条 `.chat__time` 同口径,§4.2「最小 11 仅角标 / 时间戳」) */
  color: var(--color-text-tertiary);
  font-size: var(--font-size-micro);
  line-height: var(--font-line-height-micro);
}
/* 正文 15 / text.primary,最多 3 行 ellipsis(§4.1 第 2 条) */
.memories__content {
  display: -webkit-box;
  overflow: hidden;
  margin: 0;
  color: var(--color-text-primary);
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
  line-clamp: 3;
}
.memories__row-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  min-height: var(--size-touch-web); /* 删除按钮热区 ≥48 / Web 44(§4.1) */
}
/* 删除:危险文字按钮(status.danger),无底;热区 44 */
.memories__delete {
  min-width: var(--size-touch-web);
  min-height: var(--size-touch-web);
  padding-inline: var(--space-8);
  border: 0;
  border-radius: var(--radius-pill);
  background: none;
  color: var(--color-status-danger);
  font-size: var(--font-size-body);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-body);
  cursor: pointer;
  transition: background-color var(--ember-duration-fast) var(--ember-ease-fast);
}
.memories__delete:hover {
  background-color: var(--ember-danger-tint);
}
.memories__delete:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-status-danger);
  outline-offset: var(--ember-focus-ring-width);
}
/* 删除中的转圈:16(组件几何,§4.2「16 转圈」),循环动画是规范允许的两处之一 */
.memories__spinner {
  width: var(--ember-spinner-size);
  height: var(--ember-spinner-size);
  border: var(--ember-spinner-width) solid var(--color-border-strong);
  border-top-color: var(--color-brand-default);
  border-radius: var(--radius-pill);
  animation: memories-spin var(--ember-spin-cycle) linear infinite;
}
@keyframes memories-spin {
  to {
    transform: rotate(360deg);
  }
}
.memories__footer {
  display: flex;
  justify-content: center;
}
.memories__danger {
  display: flex;
  justify-content: center;
  padding-top: var(--space-4);
}

/* 空态 / 错误态 / 骨架的位置与间距由上面的 flex 列负责 */
/* 删一条:spring.fast 淡出(spec §7.4 的 150ms 映射),不留位移 */
.memories-row-leave-active {
  transition: opacity var(--ember-duration-fast) var(--ember-ease-fast);
}
.memories-row-leave-to {
  opacity: 0;
}
@media (prefers-reduced-motion: reduce) {
  .memories-row-leave-active {
    transition: opacity var(--motion-reduced-duration-ms) linear;
  }
  .memories__spinner {
    animation: none;
  }
}
</style>
