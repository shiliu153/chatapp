<script setup lang="ts">
/**
 * 发动态(W-5.3 page spec §3.3 / §4 / §5):独立页面(专注流程,不用 sheet,§2)。
 *
 * Ember 口径(卡容器 `EmberFormCard` 是 W-5.1 的连带,早已在):
 * - 正文换 `EmberTextarea`(`maxlength` 500、高度自适应、四态齐全);
 * - 发布按钮 `EmberButton` 主按钮 lg;
 * - **校验失败落字段级 error,不弹全局 Toast**(§5):正文为空 / 超长 → 正文框下方;
 *   图片超限(9 张 / 5MB 两道护栏原样保留)→ 图片格旁;接口失败 → 卡片内错误条。
 */
import { computed, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { parseApiError } from '@/api/error'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberFormCard from '@/components/ember/EmberFormCard.vue'
import EmberTextarea from '@/components/ember/EmberTextarea.vue'
import { useFeedStore } from '@/stores/feed'

const MAX_IMAGES = 9
const MAX_BYTES = 5 * 1024 * 1024
const MAX_TEXT = 500

const router = useRouter()
const store = useFeedStore()

const text = ref('')
const images = ref<File[]>([])
const previews = ref<string[]>([])
/** 正文的字段级错误(空 / 超长) */
const textError = ref('')
/** 图片的护栏提示(张数 / 单张体积) */
const imageError = ref('')
/** 接口失败:卡片内错误条(不是字段错误) */
const submitError = ref('')
const submitting = ref(false)

const canSubmit = computed(() => text.value.trim().length > 0 || images.value.length > 0)

function revokeAll() {
  previews.value.forEach((src) => URL.revokeObjectURL(src))
}

function refreshPreviews() {
  revokeAll()
  previews.value = images.value.map((file) => URL.createObjectURL(file))
}

function onPick(event: Event) {
  const input = event.target as HTMLInputElement
  const picked = Array.from(input.files ?? [])
  input.value = '' // 允许重复选同一张
  imageError.value = ''

  // 前端拦截只是省一次往返,后端仍会校验(feed.md),失败文案以后端为准
  if (picked.some((file) => file.size > MAX_BYTES)) {
    imageError.value = '单张图片不能超过 5MB'
    return
  }
  const next = [...images.value, ...picked]
  if (next.length > MAX_IMAGES) {
    imageError.value = '最多 9 张图片'
    return
  }
  images.value = next
  refreshPreviews()
}

function removeImage(index: number) {
  images.value = images.value.filter((_, i) => i !== index)
  refreshPreviews()
}

onUnmounted(revokeAll)

async function onSubmit() {
  textError.value = ''
  submitError.value = ''
  if (text.value.trim().length > MAX_TEXT) {
    textError.value = `正文最多 ${MAX_TEXT} 字`
    return
  }
  if (!canSubmit.value) {
    textError.value = '写点文字或选张图片吧'
    return
  }
  submitting.value = true
  try {
    await store.create(text.value.trim(), images.value)
    await router.push({ name: 'square' })
  } catch (e) {
    submitError.value = parseApiError(e).message
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <EmberFormCard title="发动态" description="正文最多 500 字,图片最多 9 张" :error="submitError">
    <EmberTextarea
      v-model="text"
      class="post-compose__text"
      label="正文"
      placeholder="此刻在想什么?"
      :maxlength="MAX_TEXT"
      :rows="5"
      :error="textError"
    />
    <div class="post-compose__images">
      <figure v-for="(src, i) in previews" :key="src" class="post-compose__item">
        <img :src="src" alt="" class="post-compose__img" />
        <button type="button" class="post-compose__remove" @click="removeImage(i)">×</button>
      </figure>
      <label v-if="images.length < MAX_IMAGES" class="post-compose__add">
        <input
          type="file"
          accept="image/*"
          multiple
          class="post-compose__input"
          @change="onPick"
        />
        <span>+</span>
      </label>
    </div>
    <p v-if="imageError" class="post-compose__error">{{ imageError }}</p>
    <EmberButton
      class="post-compose__submit"
      variant="primary"
      size="md"
      block
      :loading="submitting"
      @click="onSubmit"
    >
      发布
    </EmberButton>
  </EmberFormCard>
</template>

<style scoped>
.post-compose__images {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: var(--space-8);
}
.post-compose__item {
  position: relative;
  margin: 0;
  aspect-ratio: 1;
}
.post-compose__img {
  width: 100%;
  height: 100%;
  border-radius: var(--radius-sm);
  object-fit: cover;
}
/* 删图按钮:压在图片右上角,底色用 overlay.scrim(深色下依然与照片分离) */
.post-compose__remove {
  position: absolute;
  top: var(--space-4);
  right: var(--space-4);
  width: var(--size-icon-24);
  height: var(--size-icon-24);
  border: none;
  border-radius: var(--radius-pill);
  background-color: var(--color-overlay-scrim);
  color: var(--color-overlay-on);
  cursor: pointer;
}
.post-compose__add {
  display: flex;
  align-items: center;
  justify-content: center;
  aspect-ratio: 1;
  border: 1px dashed var(--color-border-strong);
  border-radius: var(--radius-sm);
  color: var(--color-text-tertiary);
  font-size: var(--font-size-title);
  cursor: pointer;
}
.post-compose__input {
  display: none;
}
.post-compose__error {
  margin: 0;
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
</style>
