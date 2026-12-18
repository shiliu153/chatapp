<script setup lang="ts">
import { ref } from 'vue'
import Dialog from 'primevue/dialog'
import type { DialogPassThroughOptions } from 'primevue/dialog'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberField from '@/components/ember/EmberField.vue'
import { PhX } from '@phosphor-icons/vue'
import EmberTagPicker from '@/components/ember/EmberTagPicker.vue'
import type { DiscoveryFilters, Preference } from '@/api/types'

/**
 * 发现页筛选面板(批次 S,discovery.md §3.1;Ember 形态见 W-5.2 page spec §2 / §3.5)。
 *
 * 传进来的 `initial` 是**当前已生效的筛选**(空对象 = 完全按偏好),面板打开时
 * 的默认值 = `initial` 覆盖 `preference` —— 也就是「现在实际在用的范围」。
 *
 * 语义要点(与迁移前一行未改):面板上的值**减去偏好默认值**才是要发出去的筛选对象。
 * 改过的字段才发,没改的一个参数都不发(后端对缺省字段继续沿用偏好)。所以「只改城市」时
 * `age_min` / `age_max` 必须缺席,不能把面板里的默认年龄区间当成筛选条件发出去。
 *
 * 形态:Web 没有底部 sheet(spec §2),所以是**居中弹层** —— `primevue/dialog` 提供真焦点陷阱
 * 与 `aria-modal`,面板视觉复用 `.ember-dialog-panel`(480 / `radius.lg` / 内边距 24 / 深色描边,
 * 与协议闸门同一组口径)。与闸门不同的是:筛选是**可取消**的操作,Esc 与点遮罩都关。
 */
const props = defineProps<{
  /** 当前「想找的人」偏好:面板默认值的来源(设置页仍是偏好的唯一持久化入口) */
  preference: Preference
  /** 已经生效的筛选;空对象 = 完全按偏好 */
  initial: DiscoveryFilters
}>()

const emit = defineEmits<{ close: []; apply: [DiscoveryFilters]; reset: [] }>()

/** 后端口径:年龄筛选只接受 18–99 的整数(discovery.md §3.1) */
const AGE_MIN = 18
const AGE_MAX = 99

const PANEL_ID = 'discovery-filter'

/** 面板由父级 `v-if` 挂载,所以这里恒为打开;关闭只走 `close` 事件(父级负责卸载)。 */
const open = ref(true)

function clampAge(age: number): number {
  return Math.min(AGE_MAX, Math.max(AGE_MIN, age))
}

const ageMin = ref(String(props.initial.age_min ?? clampAge(props.preference.age_min)))
const ageMax = ref(String(props.initial.age_max ?? clampAge(props.preference.age_max)))
const city = ref(props.initial.city ?? props.preference.city)
const tagIds = ref<number[]>([...(props.initial.tag_ids ?? [])])
const error = ref('')

/**
 * PrimeVue 的 part 只带类名、`style: {}`(让全局 pt 的内联常态值退位,交给
 * `ember-components.css`;理由见该文件头部)。遮罩同样换成 Ember 的类。
 */
const pt: DialogPassThroughOptions = {
  root: { class: 'ember-dialog-panel filter-panel', style: {} },
  mask: { class: 'ember-dialog-panel-mask' },
}

/** Esc / 点遮罩 / 关闭钮都汇到这一处:只发 close,不改筛选。 */
function onVisibleChange(visible: boolean): void {
  if (!visible) emit('close')
}

/**
 * 把面板上的值**减去偏好**得到筛选对象。
 *
 * 三个「不发」的情形:
 * 1. 年龄区间 == 偏好区间 → 不发 `age_min`/`age_max`(等价,少发更清楚);
 * 2. 城市留空或与偏好相同 → 不发 `city`(空串后端也当没传,这里干脆不发);
 * 3. 没选标签 → 不发 `tag_ids`(偏好里没有标签项,不选就是「不筛」)。
 */
function compose(): DiscoveryFilters {
  const min = clampAge(Number(ageMin.value))
  const max = clampAge(Number(ageMax.value))
  const ageChanged = min !== clampAge(props.preference.age_min) || max !== clampAge(props.preference.age_max)
  const cityText = city.value.trim()
  const next: DiscoveryFilters = {}
  if (ageChanged) {
    next.age_min = min
    next.age_max = max
  }
  if (cityText && cityText !== props.preference.city) next.city = cityText
  if (tagIds.value.length > 0) next.tag_ids = [...tagIds.value].sort((a, b) => a - b)
  return next
}

/**
 * 「应用」:先本地挡掉必然 400 的组合(非整数 / 越界 / 下限大于上限),
 * 免得用户点了没反应还得看后端错误文案。
 */
function onApply() {
  error.value = ''
  const min = Number(ageMin.value)
  const max = Number(ageMax.value)
  if (!Number.isInteger(min) || !Number.isInteger(max) || min < AGE_MIN || max > AGE_MAX || min > max) {
    error.value = `年龄区间需为 ${AGE_MIN}–${AGE_MAX} 的整数,且下限不大于上限`
    return
  }
  emit('apply', compose())
}
</script>

<template>
  <Dialog
    :id="PANEL_ID"
    v-model:visible="open"
    :pt="pt"
    :modal="true"
    :show-header="false"
    :draggable="false"
    :close-on-escape="true"
    :dismissable-mask="true"
    append-to="self"
    unstyled
    @update:visible="onVisibleChange"
  >
    <header class="filter-panel__header">
      <div>
        <!-- PrimeVue 用 `${id}_header` 拼 aria-labelledby,这个 id 必须真实存在(否则 axe 判 critical) -->
        <h2 :id="`${PANEL_ID}_header`" class="filter-panel__title">筛选</h2>
        <p class="filter-panel__hint">只影响这一次的候选池,不会改掉「想找的人」设置</p>
      </div>
      <button
        type="button"
        class="filter-panel__close"
        aria-label="关闭"
        @click="emit('close')"
      >
        <PhX :size="20" aria-hidden="true" />
      </button>
    </header>

    <div class="filter-panel__body">
      <p class="filter-panel__label">年龄区间</p>
      <div class="filter-panel__ages">
        <EmberField
          v-model="ageMin"
          class="filter-panel__age"
          type="numeric"
          label="年龄下限"
          placeholder="下限"
        />
        <span class="filter-panel__dash">—</span>
        <EmberField
          v-model="ageMax"
          class="filter-panel__age"
          type="numeric"
          label="年龄上限"
          placeholder="上限"
        />
      </div>

      <p class="filter-panel__label">城市</p>
      <EmberField
        v-model="city"
        label="城市"
        placeholder="留空 = 沿用偏好"
        :maxlength="50"
      />

      <p class="filter-panel__label">兴趣标签(可多选,命中其一即可)</p>
      <EmberTagPicker v-model="tagIds" />

      <p v-if="error" class="filter-panel__error">{{ error }}</p>
    </div>

    <footer class="filter-panel__actions">
      <EmberButton
        class="filter-panel__reset"
        variant="secondary"
        block
        @click="emit('reset')"
      >
        重置
      </EmberButton>
      <EmberButton
        class="filter-panel__apply"
        variant="primary"
        block
        @click="onApply"
      >
        应用
      </EmberButton>
    </footer>
  </Dialog>
</template>

<style scoped>
.filter-panel__header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--space-12);
}
.filter-panel__title {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-title);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-title);
}
.filter-panel__hint {
  margin: var(--space-4) 0 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.filter-panel__close {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: var(--size-touch-web); /* 44:热区不缩,图标本体 20 */
  height: var(--size-touch-web);
  padding: 0;
  border: none;
  border-radius: var(--radius-pill);
  background-color: transparent;
  color: var(--color-text-secondary);
  cursor: pointer;
  transition: background-color var(--ember-duration-fast) var(--ember-ease-fast);
}
.filter-panel__close:hover {
  background-color: var(--color-surface-sunken);
}
/* 内容超高时只有这一块滚动:滚动容器在面板内部,不接管指针事件
   (别在它上面绑 touchmove / preventDefault,否则矮屏上会吞掉控件的点击) */
.filter-panel__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-8);
  min-height: 0;
  overflow-y: auto;
  padding-block: var(--space-4);
}
.filter-panel__label {
  margin: var(--space-8) 0 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-caption);
}
.filter-panel__ages {
  display: flex;
  align-items: center;
  gap: var(--space-8);
}
.filter-panel__age {
  flex: 1;
}
.filter-panel__dash {
  color: var(--color-text-tertiary);
}
.filter-panel__error {
  margin: 0;
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.filter-panel__actions {
  display: flex;
  gap: var(--space-12);
}
.filter-panel__actions > * {
  flex: 1;
}
</style>
