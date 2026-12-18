<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRouter } from 'vue-router'
import { parseApiError } from '@/api/error'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberFormCard from '@/components/ember/EmberFormCard.vue'
import EmberTextarea from '@/components/ember/EmberTextarea.vue'
import { PhCaretLeft } from '@phosphor-icons/vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import { useFeedStore } from '@/stores/feed'
import { useSessionStore } from '@/stores/session'
import { dailyQuestion } from './dailyQuestion'
import { readPostDraft, savePostDraft } from './postDraft'
import PostContent from './PostContent.vue'

const MAX_IMAGES = 9
const MAX_BYTES = 5 * 1024 * 1024
const MAX_TEXT = 500

const router = useRouter()
const scrolled = usePageScrolled()
const store = useFeedStore()
const session = useSessionStore()
const owner = computed(() => session.status === 'loggedIn' ? session.userId : null)
const editor = ref<HTMLElement>()
const text = ref('')
const images = ref<File[]>([])
const previews = ref<string[]>([])
const textError = ref('')
const imageError = ref('')
const submitError = ref('')
const submitting = ref(false)
const previewing = ref(false)
const saveFailed = ref(false)
const restored = ref(false)
// 上次实际存入的版本可能早于编辑框内容(例如最后一次写入时空间不足)。
let savedText = ''
const question = dailyQuestion()
const canSubmit = computed(() => text.value.trim().length > 0 || images.value.length > 0)

function updateText(value: string) {
  text.value = value
  textError.value = ''
  restored.value = false
  saveFailed.value = owner.value === null || !savePostDraft(owner.value, value)
  if (!saveFailed.value) savedText = value
}

// 换号直接替换编辑态,不把上一位用户的正文、图片或提交结果带到新账号。
watch(owner, (id) => {
  text.value = id === null ? '' : readPostDraft(id)
  savedText = text.value
  restored.value = !!text.value
  saveFailed.value = false
  previewing.value = false
  images.value = []
  refreshPreviews()
  textError.value = imageError.value = submitError.value = ''
}, { immediate: true, flush: 'sync' })

function useQuestion() {
  if (text.value.trim() || submitting.value) return
  updateText(question + '\n')
  nextTick(() => editor.value?.querySelector('textarea')?.focus())
}

function discardText() {
  if (window.confirm('丢弃文字草稿？已选图片会保留。')) updateText('')
}

function revokeAll() {
  previews.value.forEach((src) => URL.revokeObjectURL(src))
}

function refreshPreviews() {
  revokeAll()
  previews.value = images.value.map((file) => URL.createObjectURL(file))
}

/** 二级页返回:直接打开链接时没有上一页,退回回声 */
function goBack(): void {
  if (window.history.length > 1) void router.back()
  else void router.push({ name: 'square' })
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

/** 只有图片或未成功保存的文字需要离开提醒。 */
const leaveWarning = computed(() => {
  if (saveFailed.value && text.value.trim()) return '文字未能保存，离开后将丢失未保存的内容。'
  if (images.value.length) return '草稿只保存文字，离开后需要重新选图。'
  return ''
})

onBeforeRouteLeave(() => !leaveWarning.value || window.confirm(leaveWarning.value + '确定离开？'))

function beforeUnload(event: BeforeUnloadEvent) {
  if (!leaveWarning.value) return
  event.preventDefault()
  event.returnValue = true
}

window.addEventListener('beforeunload', beforeUnload)
onUnmounted(() => {
  window.removeEventListener('beforeunload', beforeUnload)
  revokeAll()
})

async function onSubmit() {
  if (submitting.value || owner.value === null) return
  textError.value = ''
  submitError.value = ''
  if (text.value.trim().length > MAX_TEXT) {
    previewing.value = false
    textError.value = `正文最多 ${MAX_TEXT} 字`
    return
  }
  if (!canSubmit.value) {
    textError.value = '写点文字或选张图片吧'
    return
  }
  const author = owner.value
  const submitted = text.value
  const saved = savedText
  submitting.value = true
  try {
    await store.create(submitted.trim(), images.value)
    // 别的标签页可能已经写了新草稿。只清理本次发布对应的文字。
    if (saved && readPostDraft(author) === saved) savePostDraft(author, '')
    if (owner.value !== author) return
    text.value = ''
    images.value = []
    refreshPreviews()
    previewing.value = false
    await router.push({ name: 'square' })
  } catch (e) {
    if (owner.value === author) submitError.value = parseApiError(e).message
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="post-compose">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <button
        type="button"
        class="ember-page-header__back"
        aria-label="返回"
        @click="goBack"
      >
        <PhCaretLeft :size="22" aria-hidden="true" />
      </button>
      <h1 class="ember-page-header__title">发动态</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="post-compose__body">
      <EmberFormCard
        :title="previewing ? '动态预览' : '动态内容'"
        :description="previewing ? '仅你可见，点击发布后才会出现在回声里。' : '正文最多 500 字，图片最多 9 张'"
        :error="submitError"
      >
        <section v-if="previewing" class="post-compose__preview" aria-label="动态预览">
          <PostContent :text="text.trim()" :images="previews" />
        </section>
        <template v-else>
          <div v-if="!text.trim()" class="post-compose__question">
            <div>
              <strong>今日一问</strong>
              <p>{{ question }}</p>
            </div>
            <EmberButton variant="text" :disabled="submitting" @click="useQuestion">
              用这个开头
            </EmberButton>
          </div>

          <div ref="editor">
            <EmberTextarea
              :model-value="text"
              class="post-compose__text"
              label="正文"
              placeholder="此刻在想什么？"
              :maxlength="MAX_TEXT"
              :rows="5"
              :error="textError"
              :disabled="submitting"
              @update:model-value="updateText"
            />
            <div class="post-compose__draft">
              <span role="status" :class="{ 'post-compose__error': saveFailed }">
                <template v-if="saveFailed">无法保存草稿，请勿关闭页面</template>
                <template v-else-if="restored">已恢复本机文字草稿</template>
                <template v-else-if="text.trim()">文字草稿已存到本机</template>
                <template v-else>草稿只在本机保存文字</template>
              </span>
              <EmberButton
                v-if="text.trim()"
                variant="text"
                :disabled="submitting"
                @click="discardText"
              >
                丢弃草稿
              </EmberButton>
            </div>
          </div>

          <div class="post-compose__images">
            <figure v-for="(src, i) in previews" :key="src" class="post-compose__item">
              <img :src="src" :alt="`已选图片 ${i + 1}`" class="post-compose__img" />
              <button
                type="button"
                class="post-compose__remove"
                :aria-label="`移除图片 ${i + 1}`"
                :disabled="submitting"
                @click="removeImage(i)"
              >
                ×
              </button>
            </figure>
            <label v-if="images.length < MAX_IMAGES" class="post-compose__add">
              <input
                type="file"
                accept="image/*"
                aria-label="添加图片"
                multiple
                class="post-compose__input"
                :disabled="submitting"
                @change="onPick"
              />
              <span aria-hidden="true">+</span>
            </label>
          </div>
          <p v-if="imageError" class="post-compose__error" role="alert">{{ imageError }}</p>
          <p v-if="images.length" class="post-compose__hint">图片不会存入草稿，离开后需要重新选择。</p>
        </template>

        <div class="post-compose__actions">
          <EmberButton
            variant="secondary"
            :disabled="submitting || !canSubmit"
            @click="previewing = !previewing"
          >
            {{ previewing ? '继续编辑' : '预览' }}
          </EmberButton>
          <EmberButton
            class="post-compose__submit"
            :loading="submitting"
            :disabled="owner === null"
            @click="onSubmit"
          >
            发布
          </EmberButton>
        </div>
      </EmberFormCard>
    </div>
  </div>
</template>

<style scoped>
.post-compose {
  display: flex;
  flex-direction: column;
  min-height: 100%;
  background-color: var(--color-surface-page);
}
.post-compose__body {
  flex: 1;
  padding: var(--space-20);
}
/* `EmberFormCard` 自带的外壳是按「整页准入表单」写的(100vh + 居中 + 页面底色),
   这里是带顶栏的二级页,三件事已由页面与顶栏承担 —— 退掉 100vh/底色,不改卡片宽度 */
.post-compose__body :deep(.ember-auth-card-wrap) {
  min-height: 0;
  padding: 0;
  background-color: transparent;
}
.post-compose__preview {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
}
.post-compose__question,
.post-compose__draft,
.post-compose__actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-12);
}
.post-compose__question {
  padding: var(--space-12) var(--space-16);
  background: var(--color-surface-sunken);
  border-radius: var(--radius-md);
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
}
.post-compose__question strong {
  color: var(--color-brand-default);
  font-weight: var(--font-weight-semibold);
  font-size: var(--font-size-caption);
}
.post-compose__question p,
.post-compose__hint {
  margin: 0;
  text-wrap: balance;
}
.post-compose__question button,
.post-compose__draft button {
  flex-shrink: 0;
}
.post-compose__draft,
.post-compose__hint {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.post-compose__draft {
  min-height: var(--size-touch-web);
}
.post-compose__submit {
  flex: 1;
}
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
  position: relative;
  align-items: center;
  justify-content: center;
  aspect-ratio: 1;
  border: 1px dashed var(--color-border-strong);
  border-radius: var(--radius-sm);
  color: var(--color-text-tertiary);
  font-size: var(--font-size-title);
  cursor: pointer;
}
.post-compose__add:focus-within {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
}
.post-compose__input {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  opacity: 0;
  cursor: pointer;
}
.post-compose__error {
  margin: 0;
  color: var(--color-status-danger);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
</style>
