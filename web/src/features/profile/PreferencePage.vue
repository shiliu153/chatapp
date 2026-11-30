<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { parseApiError } from '@/api/error'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberField from '@/components/ember/EmberField.vue'
import EmberFormCard from '@/components/ember/EmberFormCard.vue'
import EmberSegmented from '@/components/ember/EmberSegmented.vue'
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
  <EmberFormCard
    title="想找的人"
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
</template>

<style scoped>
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
