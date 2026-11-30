<script setup lang="ts">
import { computed, ref } from 'vue'
import { parseApiError } from '@/api/error'
import IconX from '@/components/icons/IconX.vue'
import { useProfileStore } from '@/stores/profile'

/**
 * 我的照片格(W-5.5a page spec §3.2 / §4 / §5):**props 与旧 `PhotoGrid` 一一对应**
 * (`editable`,默认 true),只换内部视觉 —— 上传、删除、5MB 与 6 张两道护栏、
 * 审核角标全部沿用迁移前的行为与文案。
 *
 * 逐格对齐 page spec §4「照片格」:
 *
 * | 状态 | 形态 |
 * |---|---|
 * | 有图 | 3 列 + `radius.sm` + 审核角标(通过/审核中/驳回各一套「底 + 该底上的字」) |
 * | 上传中 | 骨架块 + 转圈(`aria-busy`);接口没有进度事件,只表达「在等」 |
 * | 失败 | 加号格仍然在(点它=重试),错误文案走 `status.danger` 那一行 |
 * | 空位 | 可编辑 = 加号格;只读 = 三个空位 + 「先传一张照片吧」(§5,不整屏空态) |
 * | 超出上限 | 加号格不渲染,给一句原因(「最多 6 张」) |
 *
 * **e2e 契约不能动**:上传 input 保持类名 `.photo-grid__input`、审核角标保持
 * `.photo-grid__badge` —— `ci-smoke` 的完善资料流程靠它们上传照片并等过审,
 * 改名等于把冒烟门槛一起砍掉(page spec §7 第 1 条)。
 */
const props = withDefaults(defineProps<{ editable?: boolean }>(), { editable: true })

/** 后端口径:每人最多 6 张(users.md §2.4「最多上传 6 张照片」) */
const MAX_COUNT = 6
const MAX_BYTES = 5 * 1024 * 1024
/** 只读空态摆几个空位(page spec §5「三个空位」) */
const EMPTY_SLOTS = 3

const STATUS_LABEL: Record<string, string> = {
  pending: '审核中',
  approved: '已通过',
  rejected: '已驳回',
}

const store = useProfileStore()
/** 最近一次上传 / 删除的失败原因(用后端文案) */
const hint = ref('')
const busy = ref(false)

const photos = computed(() => store.profile?.photos ?? [])
const canUpload = computed(() => props.editable && photos.value.length < MAX_COUNT && !busy.value)
/** 只读且一张都没有:摆空位 + 一句说明,而不是整屏空态 */
const showEmptySlots = computed(() => !props.editable && photos.value.length === 0)
/** 到上限(只在可编辑时有意义) */
const atLimit = computed(() => props.editable && photos.value.length >= MAX_COUNT)

async function onPick(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = '' // 允许重复选择同一文件
  if (!file) return

  hint.value = ''
  // 前端拦截只是省一次往返;后端仍会校验,所以下面 catch 里要用后端文案
  if (file.size > MAX_BYTES) {
    hint.value = '单张照片不能超过 5MB'
    return
  }
  busy.value = true
  try {
    await store.uploadPhoto(file)
  } catch (e) {
    hint.value = parseApiError(e).message
  } finally {
    busy.value = false
  }
}

async function onRemove(id: number) {
  hint.value = ''
  try {
    await store.removePhoto(id)
  } catch (e) {
    hint.value = parseApiError(e).message
  }
}
</script>

<template>
  <div class="ember-photo-grid">
    <figure
      v-for="(photo, index) in photos"
      :key="photo.id"
      class="ember-photo-grid__item"
    >
      <img class="ember-photo-grid__img" :src="photo.url" :alt="`第 ${index + 1} 张照片`" />
      <!-- 类名 `.photo-grid__badge` 是 e2e 契约(见组件头注释),不要跟着前缀改名 -->
      <figcaption class="photo-grid__badge" :class="`photo-grid__badge--${photo.status}`">
        {{ STATUS_LABEL[photo.status] ?? photo.status }}
      </figcaption>
      <button
        v-if="props.editable"
        type="button"
        class="ember-photo-grid__remove"
        :aria-label="`删除第 ${index + 1} 张照片`"
        @click="onRemove(photo.id)"
      >
        <span class="ember-photo-grid__remove-dot"><IconX :size="16" /></span>
      </button>
    </figure>

    <!-- 上传中:骨架块 + 转圈,占掉「正在回来的那一张」的位置 -->
    <div
      v-if="busy"
      class="ember-photo-grid__slot ember-photo-grid__skeleton ember-skeleton"
      aria-busy="true"
      aria-label="照片上传中"
    >
      <span class="ember-photo-grid__spinner" aria-hidden="true" />
    </div>

    <label v-if="canUpload" class="ember-photo-grid__slot ember-photo-grid__add">
      <input
        type="file"
        accept="image/*"
        class="photo-grid__input"
        aria-label="添加照片"
        @change="onPick"
      />
      <span aria-hidden="true">+</span>
    </label>

    <!-- 只读空态:三个空位(page spec §5),不整屏空态 -->
    <div
      v-for="slot in showEmptySlots ? EMPTY_SLOTS : 0"
      :key="`empty-${slot}`"
      class="ember-photo-grid__slot"
      aria-hidden="true"
    />

    <p v-if="showEmptySlots" class="ember-photo-grid__hint">先传一张照片吧</p>
    <p v-else-if="atLimit" class="ember-photo-grid__hint">最多 {{ MAX_COUNT }} 张</p>
    <p v-if="hint" class="ember-photo-grid__hint ember-photo-grid__hint--error">{{ hint }}</p>
  </div>
</template>
