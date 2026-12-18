<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { parseApiError } from '@/api/error'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberField from '@/components/ember/EmberField.vue'
import EmberFormCard from '@/components/ember/EmberFormCard.vue'
import EmberSegmented from '@/components/ember/EmberSegmented.vue'
import { PhCaretLeft } from '@phosphor-icons/vue'
import { usePageScrolled } from '@/composables/usePageScrolled'
import { useProfileStore } from '@/stores/profile'
import type { Gender } from '@/api/types'

/**
 * 「想找的人」(W-5.5a page spec §3.3):`EmberFormCard` + `EmberSegmented`(性别)
 * + 年龄区间两个 `EmberField` + 城市 `EmberField` + 主按钮。
 *
 * 提交口径**一行未改**:性别「不限」提交 `null`(users.md §2.7),年龄下发数字,
 * 城市留空 = 不限,失败用后端文案。
 *
 * `EmberSegmented` 只接受字符串档位,所以内部用 `'any'` 表示「不限」,提交时翻回 `null`
 * —— 语义仍在提交那一刻落定,不在模板里散着。
 */
const store = useProfileStore()
const router = useRouter()
const scrolled = usePageScrolled()

/** 二级页返回:直接打开链接时没有上一页,退回「我」 */
function goBack(): void {
  if (window.history.length > 1) void router.back()
  else void router.push({ name: 'mine' })
}

const GENDER_OPTIONS = [
  { value: 'any', label: '不限' },
  { value: 'female', label: '女生' },
  { value: 'male', label: '男生' },
] as const

type GenderTab = (typeof GENDER_OPTIONS)[number]['value']

const genderTab = ref<GenderTab>('any')
const ageMin = ref(18)
const ageMax = ref(99)
const city = ref('')
const error = ref('')
const saved = ref(false)

onMounted(async () => {
  if (!store.profile) await store.load()
  const pref = store.profile?.preference
  if (!pref) return
  genderTab.value = pref.target_gender ?? 'any'
  ageMin.value = pref.age_min
  ageMax.value = pref.age_max
  city.value = pref.city
})

async function onSubmit() {
  error.value = ''
  saved.value = false
  try {
    await store.savePreference({
      target_gender: genderTab.value === 'any' ? null : (genderTab.value as Gender), // null = 不限
      age_min: Number(ageMin.value),
      age_max: Number(ageMax.value),
      city: city.value,
    })
    saved.value = true
  } catch (e) {
    error.value = parseApiError(e).message
  }
}
</script>

<template>
  <div class="preference">
    <header class="ember-page-header" :class="{ 'ember-page-header--scrolled': scrolled }">
      <button
        type="button"
        class="ember-page-header__back"
        aria-label="返回"
        @click="goBack"
      >
        <PhCaretLeft :size="22" aria-hidden="true" />
      </button>
      <h1 class="ember-page-header__title">想找的人</h1>
      <div class="ember-page-header__right" />
    </header>

    <div class="preference__body">
      <EmberFormCard
        title="我的偏好"
        description="偏好只影响推荐,随时可以改"
        :error="error"
      >
        <div class="preference__form">
          <div class="preference__gender">
            <EmberSegmented v-model="genderTab" :options="GENDER_OPTIONS" label="想找的性别" />
          </div>

          <div class="preference__ages">
            <EmberField
              :model-value="String(ageMin)"
              class="preference__age"
              type="numeric"
              label="最小年龄"
              placeholder="最小年龄"
              @update:model-value="ageMin = Number($event)"
            />
            <span class="preference__dash" aria-hidden="true">—</span>
            <EmberField
              :model-value="String(ageMax)"
              class="preference__age"
              type="numeric"
              label="最大年龄"
              placeholder="最大年龄"
              @update:model-value="ageMax = Number($event)"
            />
          </div>

          <EmberField
            v-model="city"
            label="城市"
            placeholder="想找的城市(留空=不限)"
            :maxlength="50"
          />
        </div>

        <p v-if="saved" class="preference__saved">已保存</p>
        <EmberButton
          class="preference__submit"
          variant="primary"
          size="lg"
          block
          @click="onSubmit"
        >
          保存
        </EmberButton>
      </EmberFormCard>
    </div>
  </div>
</template>

<style scoped>
.preference {
  display: flex;
  flex-direction: column;
  min-height: 100%;
  background-color: var(--color-surface-page);
}
.preference__body {
  flex: 1;
  padding: var(--space-20);
}
/* `EmberFormCard` 自带的外壳是按「整页准入表单」写的(100vh + 居中 + 页面底色),
   这里是带顶栏的二级页,三件事已由页面与顶栏承担 —— 退掉 100vh/底色,不改卡片宽度 */
.preference__body :deep(.ember-auth-card-wrap) {
  min-height: 0;
  padding: 0;
  background-color: transparent;
}
.preference__form {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
}
.preference__gender {
  display: flex;
}
.preference__ages {
  display: flex;
  align-items: center;
  gap: var(--space-8);
}
.preference__age {
  flex: 1;
}
.preference__dash {
  color: var(--color-text-tertiary);
}
.preference__saved {
  margin: 0;
  color: var(--color-status-success);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
</style>
